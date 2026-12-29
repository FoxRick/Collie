"""Run with .venv-upstream/Scripts/python.exe -I tools/test_nanobot_profile.py."""

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

if __name__ == "__main__":
    if not sys.flags.isolated or sys.prefix == sys.base_prefix:
        raise SystemExit("Use the isolated upstream venv with -I.")
    # Resolve the wheel first. Never give the fork import precedence.
    sys.path.append(str(Path(__file__).resolve().parents[1] / "collie-core"))
    from collie_core.db import CollieDB
    from collie_core.engine import migration
    from collie_core.engine.profile import ProfileRecoveryError, prepare_profile


# Executed only against the disposable subdirectory created by the matrix above.
CRASH = """
import os, sys
from pathlib import Path
core, path, kind, phase = sys.argv[1:]
sys.path.append(core)
from collie_core.db import CollieDB
from collie_core.engine import profile, migration
home = Path(path)
assert home.name == f"{kind}-{phase}" and home == Path(os.environ["COLLIE_HOME"])
db = CollieDB(home / "collie.db")
owner = profile.prepare_profile(db, home / "workspace")
manager, _ = migration._store(owner.sessions_root.parent, workspace=home / "workspace")

def stop(boundary):
    if phase == boundary:
        os._exit(73)

if kind == "clear":
    owner.begin_clear(db)
    stop("intent")
    db.clear_all()
    stop("committed")
else:
    owner.begin_delete("old", {"collie:old", "telegram:1:topic:2"})
    stop("intent")
for key in ("collie:old", "telegram:1:topic:2", "collie:other"):
    if kind == "clear" or key != "collie:other":
        manager.delete_session(key)
        stop("engine")

remove = profile._remove_tree
def interrupt_remove(path):
    remove(path)
    stop("backup")
profile._remove_tree = interrupt_remove
unlink = Path.unlink
def interrupt_unlink(path, *args, **kwargs):
    unlink(path, *args, **kwargs)
    if path.suffix == ".jsonl":
        stop("first_unlink")
Path.unlink = interrupt_unlink
owner.purge_copies()
stop("fingerprint")
if kind == "delete":
    db.delete_setting("messengers.telegram.session_keys")
    db.delete_setting("messengers.telegram.conversation_id")
    db.delete_conversation("old")
    stop("desktop")
owner.finish()
stop("finished")
"""


@unittest.skipUnless(__name__ == "__main__", "requires the isolated candidate")
class ProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        env = {
            key: os.environ[key]
            for key in ("PATH", "SYSTEMROOT", "WINDIR")
            if key in os.environ
        }
        env.update(
            dict.fromkeys(
                (
                    "COLLIE_HOME",
                    "HOME",
                    "USERPROFILE",
                    "APPDATA",
                    "LOCALAPPDATA",
                    "TEMP",
                    "TMP",
                    "TMPDIR",
                ),
                temp.name,
            )
        )
        env["COLLIE_ACCOUNT_ID"] = "synthetic-one"
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.runner = self.enterContext(asyncio.Runner())
        self.runner.get_loop()
        self.enterContext(
            patch("socket.socket.connect", side_effect=RuntimeError("offline"))
        )
        self.db = CollieDB(self.home / "collie.db")
        self.addCleanup(self.db.close)
        self.workspace = self.home / "workspace"
        self.source = self.workspace / "sessions"
        self.source.mkdir(parents=True)
        self.root = self.home / ".engine-profile"

    def legacy(self, key="collie:old"):
        path = self.source / (key.replace(":", "_") + ".jsonl")
        header = {
            "_type": "metadata",
            "key": key,
            "created_at": "2020-01-01T00:00:01",
            "updated_at": "2021-01-01T00:00:02",
        }
        path.write_text(
            json.dumps(header) + '\n{"role":"user","content":"PRIVATE_FIXTURE"}\n',
            encoding="utf-8",
        )
        return path

    def start(self, action="start"):
        owner = prepare_profile(self.db, self.workspace, action=action)
        self.addCleanup(owner.close)
        return owner

    def manager(self, owner):
        return migration._store(owner.sessions_root.parent, workspace=self.workspace)[0]

    def test_wal_lock_restart_and_new_chats(self):
        self.db.create_conversation(conv_id="old")
        self.db.set_setting("test-marker", "WAL-only")
        self.legacy()
        owner = self.start()
        self.assertEqual(owner.phase, "dirty")
        with self.assertRaisesRegex(ProfileRecoveryError, "already open"):
            self.start()
        backup = next(self.root.glob("*/backup/collie.db"))
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(
                db.execute(
                    "SELECT value FROM settings WHERE key='test-marker'"
                ).fetchone()[0],
                '"WAL-only"',
            )
        manager = self.manager(owner)
        self.assertEqual(
            manager.get_existing("collie:old").messages[0]["content"], "PRIVATE_FIXTURE"
        )
        self.db.create_conversation(conv_id="new")
        new = manager.get_or_create("collie:new")
        new.add_message("user", "new turn")
        manager.save(new)
        owner.close()
        with self.assertRaisesRegex(ProfileRecoveryError, "forward"):
            self.start("rollback")
        next_owner = self.start()
        self.assertEqual(owner.sessions_root, next_owner.sessions_root)
        self.assertEqual(
            self.manager(next_owner).get_existing("collie:new").messages[0]["content"],
            "new turn",
        )

    def test_account_switch_and_orphans(self):
        self.legacy()
        with self.assertRaises(ProfileRecoveryError):
            self.start()
        self.db.create_conversation(conv_id="old")
        self.start().close()
        with (
            patch.dict(os.environ, COLLIE_ACCOUNT_ID="other"),
            self.assertRaises(ProfileRecoveryError),
        ):
            self.start()
        self.db.delete_conversation("old")
        with self.assertRaises(ProfileRecoveryError):
            self.start()

    def test_private_never_backed_up(self):
        for key in ("ghost:private", "shared-private:x"):
            file = self.legacy(key)
            with self.assertRaises(ProfileRecoveryError) as err:
                self.start()
            self.assertNotIn("PRIVATE_FIXTURE", str(err.exception))
            self.assertFalse(list(self.root.glob("*/backup")))
            file.unlink()

    def test_backup_tampering_and_pre_activation_drift(self):
        self.db.create_conversation(conv_id="old")
        self.legacy()
        self.start("verify").close()
        self.db.rename_conversation("old", "changed")
        with self.assertRaises(ProfileRecoveryError):
            self.start()
        backup = next(self.root.glob("*/backup/collie.db"))
        with closing(sqlite3.connect(backup)) as saved:
            saved.execute("UPDATE conversations SET title = ?", ("wrong",))
            saved.commit()
        with self.assertRaises(ProfileRecoveryError):
            self.start("rollback")

    def test_private_database_identity_stops_before_backup(self):
        with self.db._write() as conn:
            conn.execute(
                "INSERT INTO turn_events(id, session_key, turn_kind, status, started_at) "
                "VALUES (?, ?, ?, ?, ?)",
                ("turn", "ghost:private", "chat", "ok", "2025-01-01"),
            )
        with self.assertRaises(ProfileRecoveryError):
            self.start()
        self.assertFalse(list(self.root.glob("*/backup")))

    def test_patch_pins_and_forward_journal(self):
        # Simulate a later approved build without installing another distribution.
        core = self.home / "collie-core"
        adapter = core / "collie_core/engine/migration.py"
        core.mkdir()
        tools = self.home / "tools"
        tools.mkdir()
        pin = tools / "nanobot-candidate.txt"
        pin.write_text("nanobot-ai==0.5.2\n")
        project = core / "pyproject.toml"
        project.write_text('[project]\ndependencies = ["nanobot-ai==0.5.2"]')
        self.start().close()
        journal = self.root / "journal.json"
        state = json.loads(journal.read_bytes())
        state["target"] = "0.5.1"
        journal.write_text(json.dumps(state))
        with patch.object(migration, "__file__", str(adapter)):
            self.assertEqual(migration._reviewed_release(), "0.5.2")
            self.assertEqual(migration._read_journal(self.root)[1], "dirty")
            # A matching pin alone cannot authorize a different installed release.
            with (
                self.assertRaises(migration.MigrationError),
                patch.object(migration, "_reviewed_release", return_value="0.5.99999"),
            ):
                migration._check_release()
            for target in ("0.5.3", "0.6.0", "0.5.2rc1", "0.5.0"):
                state["target"] = target
                journal.write_text(json.dumps(state))
                with self.assertRaises(migration.MigrationError):
                    migration._read_journal(self.root)
            pin.write_text("nanobot-ai==0.5.3\n")
            with self.assertRaises(migration.MigrationError):
                migration._reviewed_release()
            project.unlink()
            (core / "nanobot-candidate.txt").write_text("nanobot-ai==0.5.2.post1\n")
            self.assertEqual(migration._reviewed_release(), "0.5.2.post1")

    def test_incompatible_schema_stays_untouched(self):
        self.start().close()
        store = next(self.root.rglob("sessions.sqlite3"))
        for version in (6, 8):
            with closing(sqlite3.connect(store)) as db:
                db.execute(f"PRAGMA user_version = {version}")
            with self.assertRaises(ProfileRecoveryError):
                self.start()
            with closing(sqlite3.connect(store)) as db:
                self.assertEqual(
                    db.execute("PRAGMA user_version").fetchone(), (version,)
                )

    def test_deletion_crash_matrix(self):
        for kind in ("delete", "clear"):
            boundaries = [
                "intent",
                "engine",
                "backup",
                "first_unlink",
                "fingerprint",
                "finished",
            ]
            boundaries.append("committed" if kind == "clear" else "desktop")
            for boundary in boundaries:
                with self.subTest(kind=kind, boundary=boundary):
                    home = self.home / f"{kind}-{boundary}"
                    workspace = self.workspace = home / "workspace"
                    self.source = workspace / "sessions"
                    self.source.mkdir(parents=True)
                    with closing(CollieDB(home / "collie.db")) as db:
                        db.create_conversation(conv_id="old")
                        db.create_conversation(conv_id="other")
                        db.set_setting("messengers.telegram.conversation_id", "old")
                        db.set_setting(
                            "messengers.telegram.session_keys", ["telegram:1:topic:2"]
                        )
                        for key in ("collie:old", "telegram:1:topic:2", "collie:other"):
                            self.legacy(key)
                    result = subprocess.run(
                        [
                            sys.executable,
                            "-I",
                            "-c",
                            CRASH,
                            str(Path(__file__).resolve().parents[1] / "collie-core"),
                            str(home),
                            kind,
                            boundary,
                        ],
                        env={**os.environ, "COLLIE_HOME": str(home)},
                        capture_output=True,
                        check=False,
                        timeout=45,
                    )
                    self.assertEqual(result.returncode, 73, result.stderr)
                    self.assertNotIn(b"PRIVATE_FIXTURE", result.stdout + result.stderr)
                    with closing(CollieDB(home / "collie.db")) as db:
                        with closing(prepare_profile(db, workspace)) as owner:
                            remaining = {
                                row["key"]
                                for row in self.manager(owner).list_sessions()
                            }
                            rolled_back = kind == "clear" and boundary == "intent"
                            expected = {"collie:other"} if kind == "delete" else set()
                            if rolled_back:
                                expected = {
                                    "collie:old",
                                    "telegram:1:topic:2",
                                    "collie:other",
                                }
                            self.assertEqual(remaining, expected)
                            self.assertEqual(
                                db.get_conversation("old") is not None, rolled_back
                            )
                            self.assertEqual(
                                db.get_conversation("other") is not None,
                                "collie:other" in expected,
                            )
                            self.assertEqual(
                                len(list(self.source.iterdir())), len(expected)
                            )
                            self.assertEqual(
                                (owner._folder / "backup").exists(), rolled_back
                            )
                            self.assertFalse(owner._pending.exists())
                        with closing(prepare_profile(db, workspace)) as reopened:
                            self.assertEqual(
                                len(self.manager(reopened).list_sessions()),
                                len(expected),
                            )

    def test_clean_rollback(self):
        self.db.create_conversation(conv_id="old")
        file = self.legacy()
        original = file.read_bytes()
        self.start("verify").close()
        owner = self.start("rollback")
        self.assertEqual(owner.phase, "rolled_back")
        owner.close()
        self.assertEqual(file.read_bytes(), original)
        with self.assertRaisesRegex(ProfileRecoveryError, "previous"):
            self.start()

    def test_topics_forget_clear_and_restart(self):
        self.db.create_conversation(conv_id="old")
        self.db.create_conversation(conv_id="mirror")
        self.db.set_setting("messengers.telegram.conversation_id", "mirror")
        topics = ["telegram:1:topic:2", "telegram:1:topic:3"]
        self.db.set_setting("messengers.telegram.session_keys", topics)
        files = {key: self.legacy(key) for key in ["collie:old", *topics]}
        owner = self.start()
        manager = self.manager(owner)
        with self.assertRaises(ProfileRecoveryError):
            owner.forget("collie:old")
        manager.delete_session("collie:old")
        owner.forget("collie:old")
        self.db.delete_conversation("old")
        self.assertFalse(files["collie:old"].exists())
        self.assertFalse(list(self.root.glob("*/backup")))
        self.assertTrue(all(files[key].exists() for key in topics))
        owner.close()
        owner = self.start()
        with self.assertRaises(ProfileRecoveryError):
            owner.clear()
        for key in topics:
            self.manager(owner).delete_session(key)
        self.db.clear_all()
        owner.clear()
        owner.close()
        self.assertEqual(list(self.source.iterdir()), [])
        for path in self.root.rglob("*"):
            if path.is_file() and path.name != ".lock":
                self.assertNotIn(b"PRIVATE_FIXTURE", path.read_bytes())
        self.assertEqual(self.manager(self.start()).list_sessions(), [])

    def test_live_owner_erase_and_new_history(self):

        self.db.create_conversation(conv_id="old")
        self.legacy()
        owner = self.start()
        manager = self.manager(owner)

        async def erase():
            try:
                await manager.state.delete("collie:old")
                owner.forget("collie:old")
                self.assertIsNone(await manager.state.read("collie:old"))
            finally:
                await manager.state.aclose()

        self.runner.run(erase())
        owner.close()
        self.assertFalse(list(self.root.glob("*/backup")))
        self.assertEqual(self.manager(self.start()).list_sessions(), [])

    def test_local_empty_home_and_missing_store(self):
        os.environ.pop("COLLIE_ACCOUNT_ID")
        owner = self.start()
        owner.close()
        self.start().close()
        store = next(self.root.rglob("sessions.sqlite3"))
        store.write_bytes(b"")
        with self.assertRaises(ProfileRecoveryError):
            self.start()
        self.assertFalse(store.read_bytes())
        store.unlink()
        with self.assertRaises(ProfileRecoveryError):
            self.start()

    def test_interrupted_conversion_recovers(self):
        self.db.create_conversation(conv_id="old")
        self.legacy()
        original = migration._publish
        for phase in (
            "preparing",
            "backed_up",
            "converted",
            "verified",
            "active",
            "dirty",
        ):

            def interrupt(root, generation, value, *, stop=phase):
                original(root, generation, value)
                if value == stop:
                    raise OSError

            with (
                patch.object(migration, "_publish", interrupt),
                self.assertRaises(ProfileRecoveryError),
            ):
                self.start()
        self.assertEqual(len(self.manager(self.start()).list_sessions()), 1)


if __name__ == "__main__":
    unittest.main()
