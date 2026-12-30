"""Lifetime exclusion and startup selection for Collie's upstream session store.

Only the desktop's authenticated host may supply COLLIE_ACCOUNT_ID. The profile
binding detects switches, it does not authenticate a caller. Once admitted,
all live writes and deletes belong to DesktopSessionManager on its owner loop.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from filelock import FileLock, Timeout

from . import migration


class ProfileRecoveryError(RuntimeError):
    """Safe to show at startup without including paths, account or session IDs."""


_RECOVERY = (
    "I couldn't verify your chat history. Close Collie and reopen the same profile "
    "with the original account. Keep the profile and its recovery files together. "
    "Don't downgrade or replace the database."
)


def _check(ok):
    if not ok:
        raise ProfileRecoveryError(_RECOVERY)


def _keys(connection):
    ids = {row[0] for row in connection.execute("SELECT id FROM conversations")}
    settings = {
        key: json.loads(value)
        for key, value in connection.execute(
            "SELECT key, value FROM settings WHERE key LIKE 'messengers.%'"
        )
        if key.endswith((".conversation_id", ".session_keys", ".session_key", ".last_chat_id"))
    }
    _check(
        all(
            isinstance(cid, str)
            and cid.strip()
            and not cid.startswith(("ghost:", "shared-private:"))
            for cid in ids
        )
    )
    _check(
        connection.execute(
            "SELECT 1 FROM turn_events WHERE session_key LIKE 'ghost:%' "
            "OR session_key LIKE 'shared-private:%' LIMIT 1"
        ).fetchone()
        is None
    )
    keys = {f"collie:{cid}" for cid in ids}
    for channel in ("telegram", "discord", "whatsapp", "slack"):
        prefix = f"messengers.{channel}."
        if settings.get(prefix + "conversation_id") not in ids:
            continue
        stored = settings.get(prefix + "session_keys", [])
        latest = settings.get(prefix + "session_key")
        _check(isinstance(stored, list))
        mapped = [*stored, *([latest] if latest else [])]
        if not mapped and (chat := settings.get(prefix + "last_chat_id")):
            mapped.append(f"{channel}:{chat}")
        for key in mapped:
            _check(isinstance(key, str) and key.startswith(channel + ":") and key.split(":", 1)[1])
            keys.add(key)
    return keys


def _account():
    account = os.environ.get("COLLIE_ACCOUNT_ID", "").strip()
    if not account:
        return b"local"
    return hashlib.sha256(account.encode()).hexdigest().encode()


def _read(path):
    migration._check_path(path)
    return path.read_bytes()


def _timeline_digest(connection):
    digest = hashlib.sha256()
    for statement in connection.iterdump():
        digest.update(statement.encode())
        digest.update(b"\x00")
    return digest.digest()


def _backup_db(connection, target):
    with closing(sqlite3.connect(target)) as backup:
        _check(not connection.in_transaction)
        connection.backup(backup)
        _check(backup.execute("PRAGMA integrity_check").fetchall() == [("ok",)])
        with closing(sqlite3.connect(":memory:")) as restored:
            backup.backup(restored)
            _check(restored.execute("PRAGMA integrity_check").fetchall() == [("ok",)])
            _check(restored.execute("PRAGMA foreign_key_check").fetchone() is None)
            _check(_timeline_digest(restored) == _timeline_digest(connection))


def _desktop_version(connection):
    (row,) = connection.execute("SELECT version FROM schema_version")
    _check(type(row[0]) is int and 1 <= row[0] <= 19)
    return row[0]


# These three migrations generate a UTC timestamp when old rows have none.
# Replay the original statement's clock only for those fallback expressions.
# Every other value, including non-null legacy timestamps, must still match.
_CLOCK_ROWS = {
    7: "SELECT updated_at FROM connector_connections "
    "WHERE driver='legacy_service' AND connected_at IS NULL LIMIT 1",
    9: "SELECT s.updated_at FROM run_task_state_revisions s JOIN runs r ON r.id=s.run_id "
    "WHERE COALESCE(r.heartbeat_at, r.started_at, r.created_at) IS NULL LIMIT 1",
    16: "SELECT d.created_at FROM connector_definitions d "
    "JOIN connector_connections c ON d.id='def_' || c.id "
    "WHERE c.connected_at IS NULL AND c.updated_at IS NULL LIMIT 1",
}


def _replay_desktop(saved, restored, current=None):
    """Upgrade a verified in-memory copy, including on a mid-upgrade restart."""
    from collie_core.db import _MIGRATIONS

    start = _desktop_version(saved)
    target = len(_MIGRATIONS) if current is None else _desktop_version(current)
    _check(start <= target <= len(_MIGRATIONS) == 19)
    saved.backup(restored)
    restored.execute("PRAGMA foreign_keys=ON")
    _check(restored.execute("PRAGMA integrity_check").fetchall() == [("ok",)])
    _check(_timeline_digest(restored) == _timeline_digest(saved))
    for version in range(start + 1, target + 1):
        if current is not None and version in _CLOCK_ROWS:
            row = current.execute(_CLOCK_ROWS[version]).fetchone()
            if row is not None:
                stamp = row[0]
                _check(
                    isinstance(stamp, str)
                    and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", stamp)
                )
                restored.create_function("current_timestamp", 0, lambda value=stamp: value)
        restored.executescript(
            f"BEGIN IMMEDIATE;\n{_MIGRATIONS[version - 1]}\n"
            "DELETE FROM schema_version;\n"
            f"INSERT INTO schema_version (version) VALUES ({version});\nCOMMIT;"
        )
    _check(_desktop_version(restored) == target)
    _check(restored.execute("PRAGMA foreign_key_check").fetchone() is None)


def _verify_timeline(saved, current):
    with closing(sqlite3.connect(":memory:")) as restored:
        _replay_desktop(saved, restored, current)
        _check(_timeline_digest(restored) == _timeline_digest(current))


def _remove_tree(path):
    if not path.exists() and not path.is_symlink():
        return
    migration._check_tree(path)
    shutil.rmtree(path)
    migration._sync(path.parent)


def _legacy(workspace, keys):
    source = workspace / "sessions"
    if not source.exists() and not source.is_symlink():
        return {}, {}
    return migration._snapshot(source, keys, subset=True)


def _fingerprint(files):
    return json.dumps(sorted(hashlib.sha256(data).hexdigest() for data in files.values())).encode()


def _replace(path, data):
    temp = path.with_name(secrets.token_hex(16) + ".tmp")
    migration._write(temp, data)
    os.replace(temp, path)
    migration._sync(path.parent)


class ProfileOwner:
    """Keep this object alive until all session, scheduler and database writers stop."""

    def __init__(self, lock, folder, workspace, phase):
        self._lock = lock
        self._folder = folder
        self._workspace = workspace
        self.phase = phase
        self.sessions_root = folder / "engine" / "sessions"

    def close(self):
        self._lock.release()

    @property
    def _pending(self):
        return self._folder / "erase.json"

    def _validate(self):
        _check(self._lock.is_locked and self.phase == "dirty")
        _check(migration._read_journal(self._folder.parent) == (self._folder.name, "dirty"))
        _check(_read(self._folder / "owner") == _account())
        _check(_read(self._workspace / ".nanobot/collie-generation") == self._folder.name.encode())

    def _files(self):
        source = self._workspace / "sessions"
        result = {}
        if source.exists() or source.is_symlink():
            migration._check_path(source, directory=True)
            for entry in source.iterdir():
                _check(entry.suffix == ".jsonl")
                identity, _, _ = migration._session(entry)
                result[entry] = (_digest(identity), hashlib.sha256(entry.read_bytes()).hexdigest())
        return result

    def _plan(self, mode, keys, conversation=None):
        self._validate()
        _check(not self._pending.exists())
        targets = sorted(_digest(key) for key in keys)
        files = self._files()
        before = sorted(value for _, value in files.values())
        _check(json.loads(_read(self._folder / "legacy")) == before)
        keep = sorted(
            value for key, value in files.values() if mode != "clear" and key not in targets
        )
        return {
            "generation": self._folder.name,
            "mode": mode,
            "targets": targets,
            "conversation": _digest(conversation) if conversation else None,
            "before": before,
            "keep": keep,
        }

    def _write_plan(self, plan):
        _replace(self._pending, json.dumps(plan, sort_keys=True).encode())

    def _load_plan(self):
        self._validate()
        plan = json.loads(_read(self._pending), object_pairs_hook=migration._unique_fields)
        _check(
            plan["generation"] == self._folder.name
            and plan["mode"] in {"delete", "clear", "forget"}
        )
        _check(set(plan) == {"generation", "mode", "targets", "conversation", "before", "keep"})
        for field in ("targets", "before", "keep"):
            _check(
                isinstance(plan[field], list)
                and all(re.fullmatch("[a-f0-9]{64}", x) for x in plan[field])
            )
        if plan["mode"] == "delete":
            _check(re.fullmatch("[a-f0-9]{64}", plan["conversation"]) and plan["targets"])
        if plan["mode"] == "clear":
            _check(not plan["keep"] and plan["conversation"] is None)
        _check(json.loads(_read(self._folder / "legacy")) in (plan["before"], plan["keep"]))
        return plan

    def begin_delete(self, conversation, keys):
        _check(conversation and f"collie:{conversation}" in keys)
        self._write_plan(self._plan("delete", keys, conversation))

    def begin_clear(self, db):
        with closing(sqlite3.connect(self._database().as_uri() + "?mode=ro", uri=True)) as store:
            keys = [row[0] for row in store.execute("SELECT key FROM sessions")]
        plan = self._plan("clear", keys)
        # The sentinel disappears in exactly the same SQLite transaction as the
        # timeline. Recovery can distinguish a rollback from a committed clear
        # without ever running clear_all() again against later desktop data.
        db.set_setting(_CLEAR_SENTINEL, self._folder.name)
        self._write_plan(plan)

    def abort_clear(self, db):
        _check(self._load_plan()["mode"] == "clear")
        _check(db.get_setting(_CLEAR_SENTINEL) == self._folder.name)
        self.finish()
        db.delete_setting(_CLEAR_SENTINEL)

    def _database(self):
        self._validate()
        identifier = _read(self._workspace / ".nanobot/workspace-id").decode().strip()
        _check(re.fullmatch("[a-f0-9]{32}", identifier))
        migration._check_tree(self.sessions_root)
        database = self.sessions_root / identifier / "sessions.sqlite3"
        migration._check_path(database)
        return database

    def _verify_deleted(self, plan, *, recovering=False):
        with closing(
            sqlite3.connect(self._database().as_uri() + "?mode=rw", uri=True, timeout=2)
        ) as db:
            remaining = {_digest(row[0]) for row in db.execute("SELECT key FROM sessions")}
            _check(remaining.isdisjoint(plan["targets"]))
            if plan["mode"] == "clear" and not recovering:
                _check(not remaining)
            # Windows SQLite can have secure_delete disabled by default.
            db.execute("VACUUM")
            _check(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0)

    def purge_copies(self, *, recovering=False):
        """Idempotent across every unlink and either side of atomic fingerprint replacement."""
        plan = self._load_plan()
        self._verify_deleted(plan, recovering=recovering)
        files = self._files()
        _check({digest for _, digest in files.values()} <= set(plan["before"]))
        keep = sorted(
            value
            for key, value in files.values()
            if plan["mode"] != "clear" and key not in plan["targets"]
        )
        _check(keep == plan["keep"])
        _remove_tree(self._folder / "backup")
        for path, (key, _) in files.items():
            if plan["mode"] == "clear" or key in plan["targets"]:
                path.unlink()
        if files:
            migration._sync(self._workspace / "sessions")
        _replace(self._folder / "legacy", json.dumps(keep).encode())

    def finish(self):
        self._validate()
        self._pending.unlink()
        migration._sync(self._folder)

    def forget(self, key: str):
        """History-only cleanup for administrative callers after live deletion."""
        _check(isinstance(key, str) and key)
        plan = self._plan("forget", [key])
        self._verify_deleted(plan)
        self._write_plan(plan)
        self.purge_copies()
        self.finish()

    def clear(self):
        """After the owner purge, remove all legacy and recovery copies."""
        if not self._pending.exists():
            plan = self._plan("clear", ())
            self._verify_deleted(plan)
            self._write_plan(plan)
        _check(self._load_plan()["mode"] == "clear")
        self.purge_copies()
        self.finish()

    def recover(self, db):
        """Replay only while the profile is locked and no async owner is running."""
        if not self._pending.exists():
            if db.get_setting(_CLEAR_SENTINEL) == self._folder.name:
                db.delete_setting(_CLEAR_SENTINEL)
            return
        plan = self._load_plan()
        clear = plan["mode"] == "clear"
        if clear and db.get_setting(_CLEAR_SENTINEL) is not None:
            self.abort_clear(db)
            return
        manager, _ = migration._store(self._folder / "engine", workspace=self._workspace)
        for row in manager.list_sessions():
            if _digest(row["key"]) in plan["targets"]:
                manager.delete_session(row["key"])
        self.purge_copies(recovering=True)
        if plan["mode"] == "delete":
            for row in db.list_conversations(include_archived=True):
                cid = row["id"]
                if _digest(cid) != plan["conversation"]:
                    continue
                _check(_digest(f"collie:{cid}") in plan["targets"])
                for name in ("telegram", "discord", "whatsapp", "slack"):
                    prefix = f"messengers.{name}."
                    if db.get_setting(prefix + "conversation_id") == cid:
                        for field in (
                            "session_keys",
                            "session_key",
                            "session_chat_id",
                            "conversation_id",
                        ):
                            db.delete_setting(prefix + field)
                db.delete_conversation(cid)
        self.finish()


_CLEAR_SENTINEL = "_collie.clear_pending"


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _new_generation(root, workspace, files, account):
    # Refuse an earlier unmanaged candidate store instead of shadowing its chats.
    previous = workspace.parent / "sessions"
    if previous.exists() or previous.is_symlink():
        migration._check_path(previous, directory=True)
        _check(not any(previous.iterdir()))
    generation = secrets.token_hex(16)
    folder = root / generation
    folder.mkdir(mode=0o700)
    migration._write(folder / "owner", account)
    migration._write(folder / "legacy", _fingerprint(files))
    migration._sync(folder)
    migration._publish(root, generation, "preparing")

    return generation


def _snapshot_generation(root, generation, path, connection, files):
    folder = root / generation
    backup = folder / "backup"
    _remove_tree(backup)
    size = path.stat().st_size + sum(map(len, files.values()))
    wal = path.with_name(path.name + "-wal")
    if wal.exists():
        size += wal.stat().st_size
    _check(shutil.disk_usage(root).free > 5 * size + 2**20)
    backup.mkdir(mode=0o700)
    saved = backup / "sessions"
    saved.mkdir(mode=0o700)
    for name, data in files.items():
        migration._write(saved / name, data)
    _backup_db(connection, backup / "collie.db")
    migration._sync(saved)
    migration._sync(backup)
    migration._sync(folder)
    migration._publish(root, generation, "backed_up")


def _check_legacy_account(home, source):
    """Reject contradictory alpha.7.8 identity evidence before claiming a profile.

    Personal chats had no account column. The verified desktop login supplies
    identity. Connector account IDs and message authors are unrelated to it.
    """
    account = os.environ.get("COLLIE_ACCOUNT_ID", "").strip()
    _check(account)
    for (raw,) in source.execute(
        "SELECT shared_delivery FROM automations WHERE shared_delivery IS NOT NULL"
    ):
        delivery = json.loads(raw, object_pairs_hook=migration._unique_fields)
        _check(isinstance(delivery, dict) and delivery.get("creator_account_id") == account)

    # Shared stores can have several local accounts. Their partitions are
    # evidence of past access, never a way to select or authenticate a user.
    path = home / "collaboration.db"
    if path.exists():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as shared:
            rows = shared.execute(
                """SELECT account_id FROM shared_events
                   UNION SELECT account_id FROM shared_outbox
                   UNION SELECT account_id FROM shared_cursors
                   UNION SELECT account_id FROM shared_session_cache"""
            )
            known = {row[0] for row in rows}
            _check(not known or account in known)


def _before_desktop_migration(home, root):
    """Freeze the original desktop database before CollieDB can migrate it."""
    path = home / "collie.db"
    if not path.exists():
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
        version = _desktop_version(source)
        # v18 and newer already use the upstream session store. In particular,
        # a dirty v18 profile must not be treated as a legacy conversion.
        if version >= 18:
            return
        workspace = home / "workspace"
        # turn_events and shared_delivery first exist in v11 and v17.
        # Check the upgraded copy so missing historical fields are handled by
        # the canonical DDL, never by suppressing errors on the live database.
        with closing(sqlite3.connect(":memory:")) as preview:
            _replay_desktop(source, preview)
            _check_legacy_account(home, preview)
            files, _ = _legacy(workspace, _keys(preview))
        if (root / "journal.json").exists():
            generation, phase = migration._read_journal(root)
            _check(phase in {"preparing", "backed_up", "converted", "verified", "active"})
            _check(_read(root / generation / "legacy") == _fingerprint(files))
            if phase != "preparing":
                saved = root / generation / "backup/collie.db"
                migration._check_path(saved)
                with closing(sqlite3.connect(saved.as_uri() + "?mode=ro", uri=True)) as previous:
                    _verify_timeline(previous, source)
                return
        else:
            generation = _new_generation(root, workspace, files, _account())
        _snapshot_generation(root, generation, path, source, files)


def _select(db, workspace, root, lock, action):
    _check(action in {"start", "verify", "rollback"})
    account = _account()
    if (root / "journal.json").exists():
        generation, phase = migration._read_journal(root)
        _check(_read(root / generation / "owner") == account)
        if phase == "dirty":
            ProfileOwner(lock, root / generation, workspace, phase).recover(db)
    keys = _keys(db._conn)
    files, records = _legacy(workspace, keys)
    state = workspace / ".nanobot"
    if state.exists() or state.is_symlink():
        migration._check_path(state, directory=True)
    marker = state / "collie-generation"
    if not (root / "journal.json").exists():
        _check(action != "rollback" and not marker.exists())
        _check(all(entry.name == ".lock" for entry in root.iterdir()))
        # Never claim existing data for an unauthenticated headless/test run.
        if account == b"local":
            _check(
                not keys
                and not files
                and os.environ.get("COLLIE_HOME")
                and Path(os.environ["COLLIE_HOME"]).resolve() == workspace.parent
            )
        _new_generation(root, workspace, files, account)

    generation, phase = migration._read_journal(root)
    folder = root / generation
    backup, stage = folder / "backup", folder / "engine"
    _check(_read(folder / "owner") == account)
    _check(_read(folder / "legacy") == _fingerprint(files))
    if phase == "rolled_back":
        raise ProfileRecoveryError(
            "This profile was rolled back. Reopen it with its previous Collie build."
        )
    if phase == "dirty":
        if action == "rollback":
            raise ProfileRecoveryError(
                "This profile may contain new chats. Use forward recovery. Don't downgrade."
            )
        _check(_read(marker) == generation.encode())
        manager, _ = migration._store(stage, workspace=workspace)
        actual = {row["key"] for row in manager.list_sessions()}
        _check(records.keys() <= actual <= keys)
        if json.loads(_read(root / "journal.json"))["target"] != migration._reviewed_release():
            migration._publish(root, generation, phase)
        return ProfileOwner(lock, folder, workspace, phase)

    if phase == "preparing":
        _snapshot_generation(root, generation, db.path, db._conn, files)
        phase = "backed_up"

    migration._check_tree(backup)
    restored, baseline = migration._snapshot(backup / "sessions", keys, subset=True)
    _check(restored == files)
    with closing(
        sqlite3.connect((backup / "collie.db").as_uri() + "?mode=ro", uri=True)
    ) as saved_db:
        _check(saved_db.execute("PRAGMA integrity_check").fetchall() == [("ok",)])
        # An intact backup of a different timeline is not a valid rollback point.
        _verify_timeline(saved_db, db._conn)
    if phase == "backed_up":
        _remove_tree(stage)
        migration._convert(stage, baseline, workspace=workspace)
        migration._sync(folder)
        migration._publish(root, generation, "converted")
        phase = "converted"
    migration._verify(stage, baseline, workspace=workspace)
    _check(_legacy(workspace, _keys(db._conn))[0] == files)
    if phase == "converted":
        migration._publish(root, generation, "verified")
        phase = "verified"
    if action == "rollback":
        with closing(
            sqlite3.connect((backup / "collie.db").as_uri() + "?mode=ro", uri=True)
        ) as previous:
            if _desktop_version(previous) < _desktop_version(db._conn):
                previous.backup(db._conn)
                _check(_timeline_digest(previous) == _timeline_digest(db._conn))
        migration._publish(root, generation, "rolled_back")
        phase = "rolled_back"
    elif action == "start":
        if phase == "verified":
            migration._publish(root, generation, "active")
        if not marker.exists():
            migration._write(marker, generation.encode())
            migration._sync(marker.parent)
        _check(_read(marker) == generation.encode())
        # The returned owner admits writers immediately, including background jobs.
        migration._publish(root, generation, "dirty")
        phase = "dirty"
    return ProfileOwner(lock, folder, workspace, phase)


def _require_preview(home):
    """Source builds may only touch the isolated pair selected by Electron."""
    if not (Path(__file__).resolve().parents[2] / "pyproject.toml").is_file():
        return
    raw = os.environ.get("COLLIE_PREVIEW_ROOT", "").strip()
    if not raw or not Path(raw).is_absolute() or not os.environ.get("COLLIE_HOME"):
        raise ProfileRecoveryError(
            "Start the development build with an isolated COLLIE_PREVIEW_ROOT."
        )
    root = Path(raw).resolve()
    _check(home.is_absolute() and home.resolve() == root / "core")
    _check(root.name and not any(part.lower() == ".collie" for part in root.parts))
    ui = os.environ.get("COLLIE_ELECTRON_USER_DATA")
    if ui:
        _check(Path(ui).resolve() == root / "electron")
    _check(_account() != b"local")


def lock_profile(home: Path, *, desktop=False):
    """Acquire BEFORE opening any database or running a schema migration."""
    lock = None
    try:
        if desktop:
            _require_preview(home)
        migration._check_release()
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        migration._check_path(home, directory=True)
        home = home.resolve()
        root = home / ".engine-profile"
        root.mkdir(mode=0o700, exist_ok=True)
        migration._check_path(root, directory=True)
        path = root / ".lock"
        if path.exists() or path.is_symlink():
            migration._check_path(path)
        lock = FileLock(str(path), timeout=0, thread_local=False)
        lock.acquire()
        for name in ("collie.db", "collaboration.db"):
            for suffix in ("", "-wal", "-shm", "-journal"):
                path = home / (name + suffix)
                if path.exists() or path.is_symlink():
                    migration._check_path(path)
        for directory in (home / "workspace", home / "workspace/.nanobot"):
            if directory.exists() or directory.is_symlink():
                migration._check_path(directory, directory=True)
        if (root / "journal.json").exists():
            generation, phase = migration._read_journal(root)
            _check(_read(root / generation / "owner") == _account())
            if phase == "rolled_back":
                raise ProfileRecoveryError(
                    "This profile was rolled back. Reopen it with its previous Collie build."
                )
            _check((home / "collie.db").stat().st_size > 0)
            if phase == "dirty":
                _check(_read(home / "workspace/.nanobot/collie-generation") == generation.encode())
        else:
            _check(all(entry.name == ".lock" for entry in root.iterdir()))
            _check(not (home / "workspace/.nanobot/collie-generation").exists())
            if desktop and _account() == b"local":
                _check(not (home / "collie.db").exists() and os.environ.get("COLLIE_HOME"))
        _before_desktop_migration(home, root)
        return lock
    except Exception as error:
        if lock is not None:
            lock.release()
        if isinstance(error, ProfileRecoveryError):
            raise
        if isinstance(error, Timeout):
            raise ProfileRecoveryError(
                "This profile is already open. Close the other Collie window and retry."
            ) from None
        raise ProfileRecoveryError(_RECOVERY) from None


def prepare_profile(db, workspace: Path, *, action: str = "start", lock=None) -> ProfileOwner:
    """Use the lifetime desktop lock, or acquire one for offline administration."""
    try:
        migration._check_path(db.path)
        migration._check_path(workspace, directory=True)
        workspace = workspace.resolve()
        home = db.path.resolve().parent
        _check(home / "workspace" == workspace)
        root = home / ".engine-profile"
        if lock is None:
            lock = lock_profile(home)
        _check(lock.is_locked and Path(lock.lock_file) == root / ".lock")
        with db._lock:
            return _select(db, workspace, root, lock, action)
    except Exception as error:
        if lock is not None:
            lock.release()
        if isinstance(error, ProfileRecoveryError):
            raise
        raise ProfileRecoveryError(_RECOVERY) from None
