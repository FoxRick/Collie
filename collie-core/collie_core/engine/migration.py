"""Offline JSONL conversion primitives and synthetic copy rehearsal.

The caller supplies a frozen source and an independently reconciled durable key set.
Use an empty private sibling directory for each rehearsal. The atomic journal doubles
as the rehearsal pointer. Only active/dirty select SQLite. No desktop state is touched.
"""

import base64
import io
import json
import os
import re
import runpy
import secrets
import shutil
import sqlite3
import stat
import sys
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from importlib.metadata import distribution
from pathlib import Path


@dataclass
class Inventory:
    files: int = 0
    messages: int = 0
    legacy_names: int = 0
    duplicate_keys: int = 0
    private_sessions: int = 0
    invalid_files: int = 0
    unexpected_entries: int = 0

    @property
    def needs_review(self) -> bool:
        return bool(
            self.invalid_files
            or self.duplicate_keys
            or self.private_sessions
            or self.unexpected_entries
        )


def _check_path(path: Path, *, directory: bool = False) -> None:
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        not expected(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("Expected a local, unlinked entry")
    if not directory and info.st_nlink != 1:
        raise ValueError("Linked file")


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Ambiguous record")
    return fields


def _session(
    path: Path, rows: list | None = None, data: bytes | None = None
) -> tuple[str, int, bool]:
    _check_path(path)
    key = None
    messages = 0
    with path.open(encoding="utf-8") if data is None else io.StringIO(data.decode()) as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line, object_pairs_hook=_unique_fields)
            if rows is not None:
                if not line.endswith("\n"):
                    raise ValueError("Incomplete session")
                rows.append(row)
            if not isinstance(row, dict):
                raise TypeError("Expected object")
            if key is None:
                key = row.get("key")
                if row.get("_type") != "metadata" or not isinstance(key, str) or not key.strip():
                    raise ValueError("Missing identity")
            elif (
                row.get("_type") == "metadata"
                or not isinstance(row.get("role"), str)
                or not row["role"]
            ):
                raise ValueError("Expected message")
            else:
                messages += 1
    if key is None:
        raise ValueError("Missing metadata")
    canonical = base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")
    legacy = re.sub(r'[<>:"/\\|?*]', "_", key).strip()
    if path.stem not in {canonical, legacy}:
        raise ValueError("Identity mismatch")
    return key, messages, path.stem != canonical


def inventory(directory: Path) -> Inventory:
    """Check structure and identity only. Never resolve fallback paths or repair files."""
    _check_path(directory, directory=True)
    result = Inventory()
    seen = set()
    for entry in directory.iterdir():
        if entry.suffix != ".jsonl":
            result.unexpected_entries += 1
            continue
        result.files += 1
        try:
            key, count, legacy = _session(entry)
        except (TypeError, ValueError, OSError, RecursionError):
            result.invalid_files += 1
            continue
        if key.startswith(("ghost:", "shared-private:")):
            result.private_sessions += 1
            continue
        result.legacy_names += int(legacy)
        result.duplicate_keys += int(key in seen)
        seen.add(key)
        result.messages += count
    return result


_SOURCE = "0.2.2"
_SCHEMA = 7
_FIRST_RELEASE = "0.5.1"
_PHASES = ("preparing", "backed_up", "converted", "verified", "active", "dirty", "rolled_back")


class MigrationError(RuntimeError):
    """Content-free refusal. Leave the source and previous pointer alone."""


def _require(ok):
    if not ok:
        raise MigrationError("Offline migration check failed")


@dataclass(frozen=True)
class Generation:
    phase: str
    backup: Path
    workspace: Path
    sessions_root: Path
    database: Path


def _close_interrupted_turn(key, metadata, messages, timestamp, redact):
    """Materialize alpha.7.8's last checkpoint as history, never as work to resume."""
    if "pending_user_turn" not in metadata and "runtime_checkpoint" not in metadata:
        return
    from nanobot.session.manager import Session
    from nanobot.session.recovery import (
        restore_pending_interruption,
        restore_runtime_checkpoint,
        runtime_checkpoint_is_well_formed,
    )

    if "pending_user_turn" in metadata:
        _require(metadata["pending_user_turn"] is True and messages)
    baseline = len(messages)
    session = Session(key=key, metadata=metadata, messages=messages)
    if "runtime_checkpoint" not in metadata:
        _require(restore_pending_interruption(session))
    else:
        checkpoint = metadata["runtime_checkpoint"]
        _require(
            isinstance(checkpoint, dict)
            and set(checkpoint)
            == {
                "phase",
                "iteration",
                "model",
                "assistant_message",
                "completed_tool_results",
                "pending_tool_calls",
            }
        )
        _require(type(checkpoint["iteration"]) is int and checkpoint["iteration"] >= 0)
        _require(
            isinstance(checkpoint["model"], str) and runtime_checkpoint_is_well_formed(checkpoint)
        )
        assistant = checkpoint["assistant_message"]
        _require(
            set(assistant)
            <= {"role", "content", "tool_calls", "reasoning_content", "thinking_blocks"}
        )
        _require(isinstance(assistant["content"], str))
        calls = assistant.get("tool_calls", [])
        for call in calls:
            _require(call["type"] == "function" and isinstance(call["function"]["arguments"], str))
        if checkpoint["phase"] == "awaiting_tools":
            _require(checkpoint["pending_tool_calls"] == calls)
        if checkpoint["phase"] == "tools_completed":
            for call, result in zip(calls, checkpoint["completed_tool_results"], strict=True):
                _require(set(result) == {"role", "name", "tool_call_id", "content"})
                _require(
                    result["tool_call_id"] == call["id"]
                    and result["name"] == call["function"]["name"]
                )
        _require(restore_runtime_checkpoint(session))
    # Recovery assigns wall clock times. Reuse the source timestamp to make
    # snapshot validation and a retry after a crash yield identical histories.
    for row in messages[baseline:]:
        row["timestamp"] = timestamp
    # Only synthesized interruption notices may need computer-specific wording.
    # The source was independently privacy checked before recovery.
    safe = redact({"metadata": metadata, "messages": messages})
    _require(safe["metadata"] == metadata and safe["messages"][:baseline] == messages[:baseline])
    messages[baseline:] = safe["messages"][baseline:]
    _require(not {"pending_user_turn", "runtime_checkpoint"} & metadata.keys())


def _snapshot(source, expected, *, subset=False):
    _check_path(source, directory=True)
    # Use the desktop redactor even in the standalone, isolated migration process.
    privacy = Path(__file__).resolve().parents[1] / "computer/privacy.py"
    redact = runpy.run_path(str(privacy))["redact_computer_history"]
    files, records = {}, {}
    for path in source.iterdir():
        _require(path.suffix == ".jsonl")
        _check_path(path)
        data = path.read_bytes()
        rows = []
        key, count, _ = _session(path, rows, data)
        namespace, _, identity = key.partition(":")
        _require(
            key in expected
            and key not in records
            and identity.strip()
            and namespace in {"collie", "telegram", "discord", "slack", "whatsapp"}
            and key == key.strip()
            and "\x00" not in key
        )
        header, *messages = rows
        _require(
            set(header)
            <= {"_type", "key", "created_at", "updated_at", "metadata", "last_consolidated"}
        )
        cursor = header.get("last_consolidated", 0)
        metadata = header.get("metadata", {})
        _require(type(cursor) is int and 0 <= cursor <= count and isinstance(metadata, dict))
        _require(not {"pending_tool_calls", "pending_user_followups"} & metadata.keys())
        _require(all(m["role"] in {"user", "assistant", "tool", "system"} for m in messages))
        payload = {"metadata": metadata, "messages": messages}
        _require(redact(payload) == payload)
        _close_interrupted_turn(key, metadata, messages, header["updated_at"], redact)
        records[key] = dict(
            key=key,
            **payload,
            last_consolidated=cursor,
            created_at=datetime.fromisoformat(header["created_at"]).isoformat(),
            updated_at=datetime.fromisoformat(header["updated_at"]).isoformat(),
        )
        json.dumps(records[key], allow_nan=False, ensure_ascii=False).encode()
        files[path.name] = data
    if not subset:
        _require(records and records.keys() == expected)
    return files, records


def _sync(directory):
    if os.name != "nt":
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _write(path, data):
    with path.open("xb") as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())


def _patch(release):
    """Only stable releases of the reviewed 0.5 storage line, including post fixes."""
    match = re.fullmatch(r"0[.]5[.]([1-9][0-9]*)(?:[.]post(0|[1-9][0-9]*))?", release)
    _require(match)
    return int(match[1]), int(match[2]) if match[2] is not None else -1


def _reviewed_release():
    """Use the build pin, never infer approval from the installed engine itself."""
    import tomllib

    core = Path(__file__).resolve().parents[2]
    project = core / "pyproject.toml"
    packaged = core / "nanobot-candidate.txt"
    if project.is_file():
        deps = tomllib.loads(project.read_text(encoding="utf-8"))["project"]["dependencies"]
        pin = core.parent / "tools/nanobot-candidate.txt"
    elif packaged.is_file():
        deps = None
        pin = packaged
    elif core.name == "site-packages":
        deps = distribution("collie-core").requires or []
        pin = None
    else:
        # Earlier embedded builds include neither a project file nor Collie wheel
        # metadata. Those builds are approved only for the initial release.
        return _FIRST_RELEASE
    if pin is not None:
        (target,) = re.findall(r"^nanobot-ai==(\S+)", pin.read_text(encoding="utf-8"), re.M)
        _require(deps is None or f"nanobot-ai=={target}" in deps)
    else:
        (target,) = [dep.split("==", 1)[1] for dep in deps if dep.startswith("nanobot-ai==")]
    _patch(target)
    return target


def _check_release():
    import nanobot
    from nanobot.session.sqlite_store import _SCHEMA_MIGRATIONS

    dist = distribution("nanobot-ai")
    _require(dist.version == nanobot.__version__ == _reviewed_release())
    _require(Path(nanobot.__file__).samefile(dist.locate_file("nanobot/__init__.py")))
    # initialize() applies new migrations implicitly. Refuse before opening any store.
    _require(len(_SCHEMA_MIGRATIONS) == _SCHEMA)
    return dist


def _publish(root, generation, phase):
    journal = {
        "source": _SOURCE,
        "target": _reviewed_release(),
        "generation": generation,
        "phase": phase,
    }
    temp = root / (secrets.token_hex(16) + ".tmp")
    _write(temp, json.dumps(journal).encode())
    os.replace(temp, root / "journal.json")
    _sync(root)


def _read_journal(root):
    journal = root / "journal.json"
    _check_path(journal)
    state = json.loads(journal.read_bytes(), object_pairs_hook=_unique_fields)
    generation, phase = state["generation"], state["phase"]
    _require(_patch(state["target"]) <= _patch(_reviewed_release()))
    _require(
        state
        == {"source": _SOURCE, "target": state["target"], "generation": generation, "phase": phase}
    )
    _require(re.fullmatch("[a-f0-9]{32}", generation) and phase in _PHASES)
    _check_path(root / generation, directory=True)
    return generation, phase


def _check_tree(directory):
    _check_path(directory, directory=True)
    for entry in directory.iterdir():
        if stat.S_ISDIR(entry.lstat().st_mode):
            _check_tree(entry)
        else:
            _check_path(entry)


def _store(stage, *, create=False, workspace=None):
    from nanobot.session.location import SessionLocation
    from nanobot.session.manager import SessionManager

    workspace, sessions = workspace or stage / "workspace", stage / "sessions"
    if not create:
        _check_path(workspace, directory=True)
    state = workspace / ".nanobot"
    if state.exists() or state.is_symlink():
        _check_path(state, directory=True)
        identity = state / "workspace-id"
        if identity.exists() or identity.is_symlink():
            _check_path(identity)
    marker = workspace / ".nanobot/workspace-id"
    if create:
        stage.mkdir(mode=0o700)
        location = SessionLocation(workspace, sessions_root=sessions)
        _require(location.sessions_dir.parent == sessions)
    _check_tree(stage)
    identifier = marker.read_text(encoding="utf-8").strip()
    _require(re.fullmatch("[a-f0-9]{32}", identifier))
    folder = sessions / identifier
    _require((folder / ".workspace").read_text(encoding="utf-8").strip() == str(workspace))
    database = folder / "sessions.sqlite3"
    _require(database.resolve() == database)
    if create:
        _require(not database.exists())
    else:
        _check_path(database)
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            _require(db.execute("PRAGMA user_version").fetchone() == (_SCHEMA,))
            _require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)])
            _require(not db.execute("PRAGMA foreign_key_check").fetchall())
            # Empty files also pass integrity_check. Never let initialize() turn a
            # truncated generation into an apparently healthy blank history.
            tables = {
                row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            _require({"sessions", "messages", "storage_meta"} <= tables)
    manager = SessionManager(workspace, sessions_root=sessions)
    _require(manager.sessions_dir == folder)
    return manager, database


def _verify(stage, records, *, workspace=None):
    manager, database = _store(stage, workspace=workspace)
    _require({row["key"] for row in manager.list_sessions()} == records.keys())
    for key, record in records.items():
        session = manager.get_existing(key)
        _require(session is not None)
        actual = {field: getattr(session, field) for field in record}
        for field in ("created_at", "updated_at"):
            actual[field] = actual[field].isoformat()
        _require(json.dumps(actual, sort_keys=True) == json.dumps(record, sort_keys=True))
    return database


def _convert(stage, records, *, workspace=None):
    from nanobot.session.manager import Session

    manager, _ = _store(stage, create=True, workspace=workspace)
    for record in records.values():
        values = json.loads(json.dumps(record))
        for field in ("created_at", "updated_at"):
            values[field] = datetime.fromisoformat(values[field])
        manager.save(Session(**values))


def _run(source, root, expected, action):
    files, records = _snapshot(source, expected)
    if not (root / "journal.json").exists():
        _require(action == "stage")
        # Never treat a lost pointer to a potentially dirty DB as a fresh run.
        for entry in root.iterdir():
            if entry.name == ".lock" or re.fullmatch("[a-f0-9]{32}[.]tmp", entry.name):
                _check_path(entry)
            else:
                _require(re.fullmatch("[a-f0-9]{32}", entry.name))
                _check_path(entry, directory=True)
                _require(all(item.name == "backup" for item in entry.iterdir()))
        _require(shutil.disk_usage(root).free > 5 * sum(map(len, files.values())) + 2**20)
        generation = secrets.token_hex(16)
        folder = root / generation
        folder.mkdir(mode=0o700)
        backup = folder / "backup"
        backup.mkdir(mode=0o700)
        for name, data in files.items():
            _write(backup / name, data)
        _sync(backup)
        _sync(folder)
        _require(_snapshot(backup, expected)[0] == files)
        _publish(root, generation, "backed_up")
    generation, phase = _read_journal(root)
    folder = root / generation
    backup, stage = folder / "backup", folder / "engine"
    restored, records = _snapshot(backup, expected)
    _require(restored == files)
    if phase == "dirty":
        raise MigrationError("Forward recovery required after write admission")
    if phase == "backed_up":
        _require(action == "stage")
        if stage.exists():
            _check_tree(stage)
            stage.rename(folder / ("interrupted-" + secrets.token_hex(16)))
        _convert(stage, records)
        _sync(folder)
        _publish(root, generation, "converted")
        phase = "converted"
    database = _verify(stage, records)
    _require(_snapshot(source, expected)[0] == files == _snapshot(backup, expected)[0])
    if phase == "converted":
        _require(action == "stage")
        _publish(root, generation, "verified")
        phase = "verified"
    if action != "stage":
        previous, target = {
            "activate": ("verified", "active"),
            "mark_dirty": ("active", "dirty"),
            "rollback": ("active", "rolled_back"),
        }[action]
        _require(phase in {previous, target})
        if phase != target:
            _publish(root, generation, target)
            phase = target
    return Generation(phase, backup, stage / "workspace", stage / "sessions", database)


def migrate_copy(
    source: Path, root: Path, *, expected_keys: set[str], action: str = "stage"
) -> Generation:
    """Rehearse stage (also resume), activate, mark_dirty or rollback on synthetic copies.

    Both directories must already exist. Caller owns offline exclusion from all
    non-migration writers. A dirty journal requires separate forward recovery.
    """
    try:
        _require(sys.flags.isolated and sys.prefix != sys.base_prefix)
        import nanobot
        from filelock import FileLock

        dist = _check_release()
        module = Path(nanobot.__file__).resolve()
        _require(
            module.is_relative_to(Path(sys.prefix).resolve())
            and module.samefile(dist.locate_file("nanobot/__init__.py"))
        )
        for path in (source, root):
            _check_path(path, directory=True)
        source, root = source.resolve(), root.resolve()
        _require(not source.is_relative_to(root) and not root.is_relative_to(source))
        lock = root / ".lock"
        if lock.exists() or lock.is_symlink():
            _check_path(lock)
        with FileLock(str(lock), timeout=0):
            return _run(source, root, frozenset(expected_keys), action)
    except MigrationError:
        raise
    except Exception:
        raise MigrationError("Offline conversion refused") from None
