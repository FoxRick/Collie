"""Run directly with the isolated 0.5.1 wheel interpreter and -I."""

import asyncio
import json
import os
import sys
import unittest
from contextlib import ExitStack, chdir
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


@unittest.skipUnless(sys.flags.isolated, "Requires the isolated wheel interpreter")
class WheelMaintenance(unittest.IsolatedAsyncioTestCase):
    async def test_offline_maintenance(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR") if k in os.environ}
            for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "COLLIE_HOME"):
                env[name] = str(root)
            core = str(Path(__file__).resolve().parents[2])
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(sys, "path", [*sys.path, core]),
                patch("socket.socket.connect", side_effect=RuntimeError("offline")),
                chdir(root),
                ExitStack() as cleanup,
            ):
                await self.exercise(root, cleanup)

    async def exercise(self, root, cleanup):
        from nanobot.providers.base import LLMProvider, LLMResponse

        from collie_core.automations.scheduler import AutomationScheduler
        from collie_core.db import CollieDB
        from collie_core.engine.upstream import build_candidate_loop
        from collie_core.gardener.propose import propose
        from collie_core.memory.dream import dismiss_dream_proposal, run_dream
        from collie_core.skills import SkillManager
        from collie_core.telemetry.hook import create_telemetry_hook_factory
        from collie_core.telemetry.recorder import RunRecorder

        prompts = []

        class Offline(LLMProvider):
            def get_default_model(self):
                return "offline-test"

            async def chat(self, messages, tools=None, **kwargs):
                prompts.append((json.dumps(messages), tools))
                return LLMResponse(content="review" if len(prompts) == 1 else "[]")

        workspace = root / "workspace"
        db = CollieDB(root / "collie.db")
        cleanup.callback(db.close)
        recorder = RunRecorder.for_db(db)
        cleanup.callback(recorder.shutdown)
        for cid in ("personal", "temp-test", "shared-test", "private"):
            db.create_conversation(conv_id=cid)
        db.set_setting("cross_session.private.private", True)
        for source, content in (
            ("skills", "saved"),
            ("bundled", "bundled"),
            (".agents/skills", "external"),
        ):
            path = workspace / source / "example"
            path.mkdir(parents=True)
            (path / "SKILL.md").write_text(
                "---\nname: example\ndescription: Example\n---\n" + content, encoding="utf8"
            )
        manager = SkillManager(workspace, db, builtin=workspace / "bundled")
        self.assertIn("saved", manager.detail("example")["content"])
        self.assertEqual([s.key for s in manager.loader()._sources()], ["workspace", "builtin"])
        hook = manager.turn_hook(None)
        manager.change(
            action="disable", name="example", revision=manager.detail("example")["revision"]
        )
        self.assertTrue(manager.detail("example")["enabled"])
        await hook.on_finally(None)
        self.assertFalse(manager.loader().list_skills(False))

        fired = []

        async def run_job(row):
            fired.append(row["id"])

        db.add_automation(
            "Maintenance",
            schedule="00:00",
            automation_id="synthetic",
            next_run_at=datetime.now(UTC).isoformat(),
        )
        for attempt in range(2):
            scheduler = AutomationScheduler(db, runner=run_job)
            await scheduler._tick()
            await asyncio.gather(*scheduler._run_tasks)
            await scheduler.stop()
            self.assertEqual(fired, ["synthetic"])
            loop = await build_candidate_loop(root, Offline(provider_name="offline"), ())
            try:
                loop._hook_factories = [create_telemetry_hook_factory(db), manager.turn_hook]
                state = loop.sessions.state
                if attempt:
                    self.assertEqual(len(await state.list_sessions()), 11)
                    self.assertIsNotNone(await state.read("collie:personal"))
                    dismiss_dream_proposal(workspace=workspace)
                    outcome = await run_dream(workspace=workspace, db=db, loop=loop)
                    self.assertEqual(outcome["reason"], "no_new_history")
                    self.assertEqual(await propose(loop, workspace, {}), ([], []))
                    break
                await state.open_with_metadata("collie:personal", {})
                for i in range(12):
                    await state.open_with_metadata(f"dream:{i}", {})
                store = loop.context.memory
                for key in (
                    None,
                    "collie:temp-test",
                    "collie:shared-test",
                    "collie:private",
                    "collie:deleted",
                    "dream:1",
                    "routine:x",
                ):
                    store.append_history("excluded-marker", session_key=key)
                store.append_history("included-marker", session_key="collie:personal")
                results = await asyncio.gather(
                    *(run_dream(workspace=workspace, db=db, loop=loop) for _ in range(2))
                )
                self.assertTrue(results[0]["pending"])
                self.assertEqual(manager._runs, 0)
                self.assertEqual(results[1]["reason"], "pending_exists")
                self.assertFalse((workspace / "memory/MEMORY.md").exists())
            finally:
                await loop.aclose()
        recorder.flush()
        self.assertEqual([t["turn_kind"] for t in db.list_turn_events()], ["automation"])
        self.assertEqual(len(prompts), 2)
        self.assertIn("included-marker", prompts[0][0])
        self.assertNotIn("excluded-marker", prompts[0][0])
        self.assertFalse(any(tools for _, tools in prompts))


if __name__ == "__main__":
    unittest.main()
