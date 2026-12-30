"""Run with .venv-upstream/Scripts/python.exe -I tools/test_nanobot_migration.py."""

import base64
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve()
ADAPTER = SCRIPT.parents[1] / "collie-core/collie_core/engine/migration.py"
api = runpy.run_path(str(ADAPTER))
migrate = api["migrate_copy"]
Error = api["MigrationError"]
KEYS = {"collie:犬", "telegram:123:topic:4", "telegram:123:topic:5"}


def fixture(source, key, *, legacy=False, cursor=2, tool="lookup"):
    name = (
        key.replace(":", "_")
        if legacy
        else base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")
    )
    path = source / (name + ".jsonl")
    rows = [
        {
            "_type": "metadata",
            "key": key,
            "created_at": "2025-01-02T03:04:05.123456+02:00",
            "updated_at": "2026-02-01T01:23:45",
            "last_consolidated": cursor,
            "metadata": {
                "title": "犬",
                "_last_summary": "summary",
                "nested": [{"a": False}],
            },
        },
        {"role": "user", "content": "ARCHIVED_PREFIX_43"},
        {"role": "assistant", "content": "done"},
        {
            "role": "user",
            "content": key,
            "media": ["uploads/犬.png"],
            "timestamp": "2026-02-01T00:00:00",
        },
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": tool, "arguments": '{"q":"CANARY"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call-1", "content": "CANARY"},
        {"role": "assistant", "content": "done"},
    ]
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )
    return path


def contents(folder):
    return {p.name: p.read_bytes() for p in folder.iterdir()}


def crash(source, root, action, phase):
    scope = migrate.__globals__
    publish = scope["_publish"]

    def interrupt(*args):
        publish(*args)
        if args[-1] == phase:
            os._exit(73)

    scope["_publish"] = interrupt
    migrate(Path(source), Path(root), expected_keys=KEYS, action=action)


@unittest.skipUnless(
    __name__ == "__main__" and sys.flags.isolated and sys.prefix != sys.base_prefix,
    "needs isolated candidate",
)
class MigrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.source = self.base / "履歴"
        self.root = self.base / "stage"
        self.source.mkdir()
        self.root.mkdir()
        for key in KEYS:
            fixture(self.source, key, legacy=key.startswith("collie"))
        self.before = contents(self.source)

    def invoke(self, action="stage"):
        return migrate(self.source, self.root, expected_keys=KEYS, action=action)

    def test_roundtrip_and_clean_rollback(self):
        result = self.invoke()
        self.assertEqual(result.phase, "verified")
        self.assertTrue(result.database.is_relative_to(self.root))
        self.assertEqual(self.before, contents(result.backup))
        self.assertEqual(self.invoke(), result)
        self.assertEqual(self.invoke("activate").phase, "active")
        self.assertEqual(self.invoke("rollback").phase, "rolled_back")
        self.assertEqual(self.before, contents(self.source))
        self.assertEqual(self.invoke().phase, "rolled_back")
        with self.assertRaises(Error):
            self.invoke("activate")

    def test_crash_recovery(self):
        for phase, action in (
            ("backed_up", "stage"),
            ("converted", "stage"),
            ("verified", "stage"),
            ("active", "activate"),
            ("dirty", "mark_dirty"),
        ):
            proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    SCRIPT,
                    "crash",
                    self.source,
                    self.root,
                    action,
                    phase,
                ],
                check=False,
                capture_output=True,
                timeout=45,
            )
            self.assertEqual(proc.returncode, 73, proc.stderr)
            self.assertNotIn(b"CANARY", proc.stdout + proc.stderr)
            self.assertEqual(
                json.loads((self.root / "journal.json").read_bytes())["phase"], phase
            )
        for action in ("stage", "rollback", "activate"):
            with self.assertRaises(Error):
                self.invoke(action)
        self.assertEqual(self.before, contents(self.source))

    def test_crash_after_rollback(self):
        self.invoke()
        self.invoke("activate")
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                SCRIPT,
                "crash",
                self.source,
                self.root,
                "rollback",
                "rolled_back",
            ],
            check=False,
            capture_output=True,
            timeout=45,
        )
        self.assertEqual(proc.returncode, 73, proc.stderr)
        self.assertEqual(self.invoke().phase, "rolled_back")

    def test_partial_stage_rebuilt(self):
        original = migrate.__globals__["_store"]

        def fail_after_creation(stage, **kwargs):
            _, db = original(stage, **kwargs)
            db.write_bytes(b"interrupted")
            raise OSError

        with (
            patch.dict(migrate.__globals__, _store=fail_after_creation),
            self.assertRaises(Error),
        ):
            self.invoke()
        self.assertEqual(self.invoke().phase, "verified")

    def test_private_and_malformed_fail_before_backup(self):
        for key, options in (
            ("ghost:CANARY", {}),
            ("shared-private:CANARY", {}),
            ("dream:x", {}),
            ("collie:x", {"cursor": True}),
            ("collie:x", {"cursor": 7}),
            ("collie:x", {"tool": "computer"}),
        ):
            path = fixture(self.source, key, **options)
            with self.assertRaises(Error) as error:
                migrate(self.source, self.root, expected_keys=KEYS | {key})
            self.assertNotIn("CANARY", str(error.exception))
            self.assertLessEqual(set(contents(self.root)), {".lock"})
            path.unlink()
        with self.assertRaises(Error):
            migrate(self.source, self.root, expected_keys=KEYS | {"collie:missing"})
        duplicate = fixture(self.source, "collie:犬")
        with self.assertRaises(Error):
            self.invoke()
        duplicate.unlink()
        path = next(self.source.iterdir())
        path.write_bytes(path.read_bytes().rstrip())
        with self.assertRaises(Error):
            self.invoke()
        self.assertLessEqual(set(contents(self.root)), {".lock"})

    def checkpoint(self, phase, *, tool="lookup", duplicate=False):
        path = fixture(self.source, "collie:犬", legacy=True)
        rows = [
            json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
        ]
        rows = rows[:4]
        assistant = {"role": "assistant", "content": "stored final answer"}
        call = {
            "id": "call",
            "type": "function",
            "function": {
                "name": tool,
                "arguments": '{"operation":"status"}' if tool == "computer" else "{}",
            },
        }
        if phase != "final_response":
            assistant.update(content="", tool_calls=[call])
        if duplicate:
            rows.append(dict(assistant, timestamp="2026-02-01T01:23:45"))
        checkpoint = {
            "phase": phase,
            "model": "fixture",
            "iteration": 0,
            "assistant_message": assistant,
            "completed_tool_results": [],
            "pending_tool_calls": [call] if phase == "awaiting_tools" else [],
        }
        rows[0]["metadata"].update(
            pending_user_turn=True, runtime_checkpoint=checkpoint
        )
        path.write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
        return path

    def test_recovery_final_overlap_is_materialized_exactly_once(self):
        self.checkpoint("final_response", duplicate=True)
        result = self.invoke()
        self.assertEqual(result, self.invoke())
        manager, _ = api["_store"](result.workspace.parent)
        session = manager.get_existing("collie:犬")
        self.assertEqual(len(session.messages), 4)
        self.assertEqual(session.messages[-1]["content"], "stored final answer")
        self.assertEqual(session.last_consolidated, 2)
        self.assertNotIn("pending_user_turn", session.metadata)
        self.assertNotIn("runtime_checkpoint", session.metadata)

    def test_computer_interruption_never_live(self):
        self.checkpoint("awaiting_tools", tool="computer")
        result = self.invoke()
        manager, _ = api["_store"](result.workspace.parent)
        session = manager.get_existing("collie:犬")
        self.assertNotIn("runtime_checkpoint", session.metadata)
        self.assertNotIn("pending_user_turn", session.metadata)
        self.assertTrue(session.messages[-1]["_recovery_interrupted"])
        self.assertEqual(session.messages[-1]["tool_call_id"], "call")
        self.assertIn("Check its effects", session.messages[-1]["content"])

    def test_bad_checkpoint_or_unredacted_computer_fails_before_backup(self):
        for variant in (
            "different_id",
            "different_tool",
            "raw",
            "unknown",
            "bad_pending",
        ):
            with self.subTest(variant=variant):
                path = self.checkpoint("awaiting_tools", tool="computer")
                rows = [
                    json.loads(line)
                    for line in path.read_text(encoding="utf-8").splitlines()
                ]
                metadata = rows[0]["metadata"]
                checkpoint = metadata["runtime_checkpoint"]
                pending = checkpoint["pending_tool_calls"][0]
                if variant == "different_id":
                    pending["id"] = "other"
                elif variant == "different_tool":
                    pending["function"]["name"] = "other"
                elif variant == "raw":
                    pending["function"]["arguments"] = "PRIVATE_CANARY"
                elif variant == "unknown":
                    checkpoint["phase"] = "unknown"
                else:
                    metadata["pending_user_turn"] = "true"
                path.write_text(
                    "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
                )
                with self.assertRaises(Error) as error:
                    self.invoke()
                self.assertNotIn("PRIVATE_CANARY", str(error.exception))
                self.assertLessEqual(set(contents(self.root)), {".lock"})

    def test_pending_calls_and_provider_copies_fail_before_backup(self):
        call = {
            "id": "pending",
            "type": "function",
            "function": {"name": "computer", "arguments": '{"text":"PRIVATE_CANARY"}'},
        }
        for metadata in (
            {"pending_tool_calls": [{"function": {"name": "lookup"}}]},
            {"nested": {"pending_tool_calls": [call]}},
            {
                "nested": {
                    "role": "tool",
                    "name": "computer",
                    "content": "PRIVATE_CANARY",
                }
            },
            {
                "native": [
                    {
                        "type": "function_call",
                        "name": "computer",
                        "call_id": "pending",
                        "arguments": '{"operation":"status"}',
                    },
                    {
                        "type": "function_call_output",
                        "call_id": "pending",
                        "output": "PRIVATE_CANARY",
                    },
                ]
            },
            {
                "tool_calls": [
                    {
                        **call,
                        "function": {
                            "name": "computer",
                            "arguments": '{"operation":"status"}',
                        },
                        "extra": "PRIVATE_CANARY",
                    }
                ]
            },
        ):
            with self.subTest(fields=list(metadata)):
                path = fixture(self.source, "collie:pending")
                rows = [
                    json.loads(line)
                    for line in path.read_text(encoding="utf-8").splitlines()
                ]
                rows[0]["metadata"].update(metadata)
                path.write_text(
                    "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
                )
                before = contents(self.source)
                with self.assertRaises(Error) as error:
                    migrate(
                        self.source, self.root, expected_keys=KEYS | {"collie:pending"}
                    )
                self.assertNotIn("PRIVATE_CANARY", str(error.exception))
                self.assertEqual(contents(self.source), before)
                self.assertLessEqual(set(contents(self.root)), {".lock"})
                path.unlink()

    def test_corruption_and_source_drift(self):
        result = self.invoke()
        for directory in (self.source, result.backup):
            path = next(directory.iterdir())
            path.write_bytes(path.read_bytes().replace(b"done", b"changed"))
            with self.assertRaises(Error):
                self.invoke("activate")
            path.write_bytes(self.before[path.name])
        result.database.write_bytes(b"broken")
        with self.assertRaises(Error):
            self.invoke("activate")
        self.assertEqual(
            json.loads((self.root / "journal.json").read_bytes())["phase"], "verified"
        )

    def test_missing_journal_after_write_admission(self):
        self.invoke()
        self.invoke("activate")
        self.invoke("mark_dirty")
        (self.root / "journal.json").unlink()
        with self.assertRaises(Error):
            self.invoke()

    def test_valid_database_with_changed_history(self):
        result = self.invoke()
        manager, _ = api["_store"](result.workspace.parent)
        session = manager.get_existing("collie:犬")
        session.messages[0]["content"] = "modified"
        manager.save(session)
        with self.assertRaises(Error):
            self.invoke("activate")

    def test_recall_on_disposable_generation(self):
        import asyncio

        from loguru import logger

        logger.disable("nanobot")
        self.addCleanup(logger.enable, "nanobot")

        async def recall():
            from nanobot.providers.base import LLMProvider, LLMResponse

            prompts = []

            class OfflineProvider(LLMProvider):
                def get_default_model(self):
                    return "offline-test"

                async def chat(self, messages, **kwargs):
                    prompts.append(json.dumps(messages, ensure_ascii=False))
                    return LLMResponse(content="offline reply")

            build = runpy.run_path(str(ADAPTER.with_name("upstream.py")))[
                "build_candidate_loop"
            ]
            loop = await build(
                result.workspace.parent, OfflineProvider(provider_name="offline"), ()
            )
            try:
                await loop.process_direct(
                    "continue", session_key="collie:犬", channel="desktop"
                )
            finally:
                await loop.aclose()
            self.assertIn("CANARY", prompts[0])
            self.assertNotIn("ARCHIVED_PREFIX_43", prompts[0])
            self.assertNotIn("telegram:123", prompts[0])

        self.invoke()
        self.invoke("activate")
        result = self.invoke("mark_dirty")

        async def offline():
            with patch(
                "socket.socket.connect", side_effect=RuntimeError("Offline test")
            ):
                await asyncio.wait_for(recall(), timeout=45)

        asyncio.run(offline())
        with self.assertRaises(Error):
            self.invoke("rollback")
        self.assertEqual(self.before, contents(self.source))

    def test_lock_and_capacity(self):
        from types import SimpleNamespace

        from filelock import FileLock

        with FileLock(str(self.root / ".lock")), self.assertRaises(Error):
            self.invoke()
        with (
            patch("shutil.disk_usage", return_value=SimpleNamespace(free=0)),
            self.assertRaises(Error),
        ):
            self.invoke()
        self.assertLessEqual(set(contents(self.root)), {".lock"})


if __name__ == "__main__":
    if sys.argv[1:2] == ["crash"]:
        crash(*sys.argv[2:])
    else:
        with tempfile.TemporaryDirectory() as temp:
            env = {
                k: os.environ[k]
                for k in ("PATH", "SYSTEMROOT", "WINDIR")
                if k in os.environ
            }
            env.update(
                dict.fromkeys(
                    (
                        "HOME",
                        "USERPROFILE",
                        "APPDATA",
                        "LOCALAPPDATA",
                        "TEMP",
                        "TMP",
                        "TMPDIR",
                    ),
                    temp,
                )
            )
            with patch.dict(os.environ, env, clear=True), chdir(temp):
                unittest.main()
