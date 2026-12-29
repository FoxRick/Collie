"""Offline upgrade QA. Run from a full checkout with the packaged Python -I -B."""

import argparse
import ast
import asyncio
import base64
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TAG = "v0.1.0-alpha.7.8"
KEYS = ("collie:personal", "telegram:100:topic:2", "telegram:100:topic:3")


def tagged(path):
    return subprocess.run(
        ["git", "show", f"{TAG}:collie-core/{path}"],
        cwd=ROOT,
        capture_output=True,
        check=True,
        encoding="utf-8",
    ).stdout


def schema():
    # Read the released SQL constants without importing the historical application.
    tree = ast.parse(tagged("collie_core/db.py"))
    constants = {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id.startswith("_SCHEMA_V")
    }
    assert len(constants) == 17
    manager = tagged("nanobot/session/manager.py")
    assert 'base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")' in manager
    assert '"last_consolidated": session.last_consolidated' in manager
    return [constants[f"_SCHEMA_V{n}"] for n in range(1, 18)]


def fixture(home, scripts):
    source = home / "workspace/sessions"
    source.mkdir(parents=True)
    with closing(sqlite3.connect(home / "collie.db")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
        for script in scripts:
            db.executescript(script)
        db.execute("INSERT INTO schema_version VALUES (17)")
        db.executemany(
            "INSERT INTO conversations(id,title,archived) VALUES (?,?,?)",
            [("personal", "犬", 1), ("mirror", "Phone", 0), ("empty", "Empty", 0)],
        )
        db.execute(
            "INSERT INTO messages(id,conversation_id,role,content) VALUES ('m1','personal','user','desktop')"
        )
        db.execute("INSERT INTO providers(id,name) VALUES ('fake','Synthetic')")
        db.execute("INSERT INTO usage VALUES ('u1','fake','2026-01-01',42,111)")
        for field, value in (
            ("conversation_id", "mirror"),
            ("session_keys", KEYS[1:]),
            ("session_key", KEYS[-1]),
        ):
            db.execute(
                "INSERT INTO settings VALUES (?,?)",
                ("messengers.telegram." + field, json.dumps(value)),
            )
        db.commit()
    for key in KEYS:
        rows = [
            {
                "_type": "metadata",
                "key": key,
                "created_at": "2026-01-01T00:00:00",
                "updated_at": "2026-01-01T00:00:01",
                "metadata": {"title": "犬"},
                "last_consolidated": 0,
            },
            {
                "role": "user",
                "content": "fixture " + key,
                "timestamp": "2026-01-01T00:00:00",
            },
            {
                "role": "assistant",
                "content": "synthetic reply",
                "timestamp": "2026-01-01T00:00:01",
            },
        ]
        name = base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")
        (source / f"{name}.jsonl").write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
            encoding="utf-8",
        )


def interrupted_writes(home, stage):
    """Exercise the release's save and checkpoint methods, then exit without cleanup."""
    revision = subprocess.check_output(
        ["git", "rev-parse", TAG + "^{commit}"], cwd=ROOT, text=True
    ).strip()
    if revision != "f4e553e238fbc3a5bb7c0815ee246296b91d0175":
        raise RuntimeError("Unexpected alpha.7.8 tag revision")

    def methods(path, names):
        tree = ast.parse(tagged(path))
        selected = [
            node
            for cls in tree.body
            if isinstance(cls, ast.ClassDef)
            for node in cls.body
            if isinstance(node, ast.FunctionDef) and (cls.name, node.name) in names
        ]
        assert len(selected) == len(names)
        return "\n".join(
            "    " + line
            for method in selected
            for line in ast.unparse(method).splitlines()
        )

    store = methods(
        "nanobot/session/manager.py",
        {
            ("SessionManager", "save"),
            ("SessionManager", "_get_session_path"),
            ("SessionManager", "_storage_key"),
            ("Session", "add_message"),
        },
    )
    loop = methods(
        "nanobot/agent/loop.py",
        {
            ("AgentLoop", "_mark_pending_user_turn"),
            ("AgentLoop", "_set_runtime_checkpoint"),
        },
    )
    runner = tagged("nanobot/agent/runner.py")
    assert all(
        f'"phase": "{phase}"' in runner
        for phase in ("awaiting_tools", "tools_completed", "final_response")
    )
    program = (
        """
from __future__ import annotations
import os, sys, base64, json
from pathlib import Path
from datetime import datetime
from contextlib import suppress
stage, key, phase = sys.argv[1:]
sys.path.insert(0,stage)
class Release:
    _PENDING_USER_TURN_KEY = "pending_user_turn"
    _RUNTIME_CHECKPOINT_KEY = "runtime_checkpoint"
    def _cache_put(self, key, session):
        pass
"""
        + store
        + "\n"
        + loop
        + """
session = Release()
session.sessions = session
session.key = key
session.sessions_dir = Path.home()/".collie/workspace/sessions"
rows = [json.loads(line) for line in session._get_session_path(key).read_text(encoding="utf-8").splitlines()]
session.created_at = datetime.fromisoformat(rows[0]["created_at"])
session.metadata = rows[0]["metadata"]
session.last_consolidated = 0
session.messages = rows[1:]
session.add_message("user", "interrupted request")
session._mark_pending_user_turn(session)
session.save(session)
if phase == "pending":
    os._exit(73)
call = {"type":"function","id":"call-77","function":{"name":"synthetic_effect","arguments":"{}"}}
result = {"role":"tool","name":"synthetic_effect","tool_call_id":"call-77","content":"already finished"}
session._set_runtime_checkpoint(session, {
    "phase": phase, "iteration": 0, "model": "offline",
    "assistant_message": {"role":"assistant","content":"","tool_calls":[call]},
    "pending_tool_calls": [call] if phase == "awaiting_tools" else [],
    "completed_tool_results": [result] if phase == "tools_completed" else [],
})
os._exit(73)
"""
    )
    assert Path.home() / ".collie" == home
    for key, phase in zip(
        KEYS, ("pending", "awaiting_tools", "tools_completed"), strict=True
    ):
        child = subprocess.run(
            [sys.executable, "-I", "-B", "-", stage, key, phase],
            input=program,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert child.returncode == 73, child.stderr


def verify(path, version):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("SELECT version FROM schema_version").fetchone() == (version,)
        assert db.execute(
            "SELECT title, archived FROM conversations WHERE id='personal'"
        ).fetchone() == ("犬", 1)
        assert db.execute("SELECT content FROM messages WHERE id='m1'").fetchone() == (
            "desktop",
        )
        assert db.execute(
            "SELECT message_count,token_count FROM usage WHERE id='u1'"
        ).fetchone() == (42, 111)


async def exercise(home, scripts, stage):
    from collie_core.db import CollieDB
    from collie_core.db_primitives import collie_home
    from collie_core.engine.profile import (
        ProfileRecoveryError,
        lock_profile,
        prepare_profile,
    )
    from collie_core.runtime import CollieRuntime
    from collie_core.telemetry.recorder import RunRecorder

    assert collie_home().resolve() == home
    fixture(home, scripts)
    interrupted_writes(home, stage)
    before = {
        path.name: path.read_bytes() for path in (home / "workspace/sessions").iterdir()
    }
    for _ in range(2):
        runtime = CollieRuntime(port=0)
        try:
            owner = runtime._profile_owner
            assert owner.phase == "dirty"
            verify(home / "collie.db", 18)
            verify(owner._folder / "backup/collie.db", 17)
            sessions = runtime._session_manager
            assert {row["key"] for row in sessions.list_sessions()} == set(KEYS)
            for key in KEYS:
                assert (
                    sessions.get_existing(key).messages[0]["content"]
                    == "fixture " + key
                )
                session = sessions.get_existing(key)
                assert session.metadata == {"title": "犬"}
                assert session.messages[2]["content"] == "interrupted request"
                assert session.messages[1]["content"] == "synthetic reply"
                if key == KEYS[0]:
                    assert (
                        len(session.messages) == 4
                        and session.messages[-1]["_recovery_interrupted"]
                    )
                else:
                    assert len(session.messages) == 5
                    assert session.messages[-1]["tool_call_id"] == "call-77"
                    if key == KEYS[1]:
                        assert session.messages[-1]["_recovery_interrupted"]
                        assert "unknown" in session.messages[-1]["content"]
                    else:
                        assert session.messages[-1]["content"] == "already finished"
            assert {
                path.name: path.read_bytes()
                for path in (home / "workspace/sessions").iterdir()
            } == before
        finally:
            await runtime._shutdown_loop()
            await runtime._session_manager.state.aclose()
            runtime.approvals.cancel_all()
            if recorder := RunRecorder.active_for(runtime.db):
                recorder.shutdown()
            runtime.db.close()
            runtime.collaboration.close()
            runtime._profile_owner.close()

    with closing(CollieDB(home / "collie.db")) as db:
        try:
            prepare_profile(db, home / "workspace", action="rollback")
        except ProfileRecoveryError as error:
            assert "forward" in str(error)
        else:
            raise AssertionError("Dirty downgrade was admitted")

    damaged = home.parent / "damaged"
    fixture(damaged, scripts)
    next((damaged / "workspace/sessions").iterdir()).write_bytes(b"truncated")
    try:
        lock_profile(damaged, desktop=True)
    except ProfileRecoveryError:
        verify(damaged / "collie.db", 17)
        assert not list((damaged / ".engine-profile").glob("*/backup"))
    else:
        raise AssertionError("Malformed legacy source admitted")

    clean = home.parent / "clean"
    fixture(clean, scripts)
    with closing(sqlite3.connect(clean / "collie.db")) as sender:
        sender.execute("PRAGMA wal_autocheckpoint=0")
        sender.execute("INSERT INTO settings VALUES ('fixture.wal', 'true')")
        sender.commit()
        assert (clean / "collie.db-wal").stat().st_size > 0
        lock = lock_profile(clean, desktop=True)
    try:
        verify(clean / "collie.db", 17)
        with (
            closing(CollieDB(clean / "collie.db")) as db,
            closing(
                prepare_profile(db, clean / "workspace", action="rollback", lock=lock)
            ) as owner,
        ):
            assert owner.phase == "rolled_back"
    finally:
        lock.release()
    verify(clean / "collie.db", 17)
    with closing(sqlite3.connect(clean / "collie.db")) as restored:
        assert restored.execute(
            "SELECT value FROM settings WHERE key='fixture.wal'"
        ).fetchone() == ("true",)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--overlay",
        action="store_true",
        help="Test a temporary stage with the worktree profile adapter.",
    )
    args = parser.parse_args()
    packaged = Path(sys.prefix).resolve().parent
    if (
        not sys.flags.isolated
        or not sys.flags.dont_write_bytecode
        or not (packaged / "nanobot-candidate.txt").is_file()
    ):
        raise SystemExit("Use the packaged Python with -I -B")
    scripts = schema()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        home = root / ".collie"
        stage = packaged
        if args.overlay:
            stage = root / "stage"
            shutil.copytree(packaged / "collie_core", stage / "collie_core")
            shutil.copyfile(
                packaged / "nanobot-candidate.txt", stage / "nanobot-candidate.txt"
            )
            for name in ("profile.py", "migration.py"):
                module = Path("collie_core/engine") / name
                shutil.copyfile(ROOT / "collie-core" / module, stage / module)
        sys.path.insert(0, str(stage))
        env = {
            key: os.environ[key]
            for key in ("PATH", "SYSTEMROOT", "WINDIR")
            if key in os.environ
        }
        env.update(
            dict.fromkeys(
                (
                    "HOME",
                    "USERPROFILE",
                    "APPDATA",
                    "LOCALAPPDATA",
                    "XDG_CONFIG_HOME",
                    "XDG_DATA_HOME",
                    "COLLIE_OAUTH_ROOT",
                    "TMP",
                    "TEMP",
                    "TMPDIR",
                ),
                # Windows runners can expose a short (8.3) temp alias. Use
                # the same canonical directory as the synthetic profile.
                str(root),
            )
        )
        env.update(COLLIE_ACCOUNT_ID="synthetic-owner")
        with patch.dict(os.environ, env, clear=True):

            async def offline():
                with patch.object(
                    socket.socket, "connect", side_effect=RuntimeError("offline")
                ):
                    await exercise(home, scripts, stage)

            asyncio.run(offline())
    print(
        f"{TAG} packed profile upgrade, restart and rollback passed (overlay={args.overlay})"
    )


if __name__ == "__main__":
    main()
