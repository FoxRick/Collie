"""Desktop session contract. Also runnable with the isolated upstream interpreter."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from loguru import logger
from nanobot.session.manager import SessionManager

if __name__ == "__main__":
    # Resolve the candidate wheel before making Collie available to this script.
    if not sys.flags.isolated or not hasattr(SessionManager, "state"):
        raise RuntimeError("Use the standalone upstream venv with python -I")
    sys.path.append(str(Path(__file__).resolve().parents[2]))

from collie_core.engine.sessions import DesktopSessionManager, NoTemporaryTools, delete_session
from collie_core.temporary_chat import TemporaryChatService, redact_temporary_logs


class DesktopSessionContract(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        home = str(self.root)
        self.enterContext(
            patch.dict(
                os.environ,
                {"COLLIE_HOME": home, "HOME": home, "USERPROFILE": home, "APPDATA": home},
            )
        )
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.sessions = DesktopSessionManager(self.workspace)

    async def asyncTearDown(self):
        await self.sessions.state.aclose()

    async def test_private_names_cannot_be_saved_or_forked(self):
        ghost = self.sessions.open()
        shared = "shared-private:private-run"
        with self.assertRaisesRegex(ValueError, "closed"):
            self.sessions.get_or_create(shared)
        async with self.sessions.shared_private(shared):
            for key in (ghost, shared):
                await self.sessions.prepare_private(key)
                private = self.sessions.get_or_create(key)
                private.add_message("user", "private-marker")
                self.sessions.save(private)
                with self.assertRaisesRegex(ValueError, "cannot be copied"):
                    await self.sessions.fork(key, "desktop:copy", 1)
                with self.assertRaisesRegex(ValueError, "cannot be copied"):
                    await self.sessions.fork("desktop:original", key, 0)
                self.assertIsNone(self.sessions.read_session_file(key))
        await self.sessions.aclose(ghost)
        self.assertFalse(self.sessions.temporary)
        self.assertFalse(self.sessions.list_sessions())
        for key in (ghost, shared):
            with self.assertRaisesRegex(ValueError, "closed"):
                self.sessions.get_or_create(key)
            with self.assertRaisesRegex(ValueError, "closed"):
                await self.sessions.state.get_replay(key)
        self.assert_no_private_files()

    def assert_no_private_files(self):
        for path in self.root.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                for marker in (b"private-marker", b"ghost:", b"shared-private:"):
                    self.assertFalse(marker in data, path.name)

    async def test_delete_supports_synchronous_test_hosts(self):
        host = Mock()
        host.delete_session.return_value = True
        self.assertTrue(await delete_session(host, "desktop:one"))
        host.delete_session.assert_called_once_with("desktop:one")

    async def test_shared_children_are_transient_and_discarded_with_parent(self):
        from nanobot.session.manager import SessionPolicy

        key = "shared-private:run"
        child = "child:specialist"
        async with self.sessions.shared_private(key):
            session = await self.sessions.state.create_child(
                key, child, content="private-marker", metadata={}, policy=SessionPolicy()
            )
            self.assertFalse(session.policy.persist)
            self.assertFalse(session.policy.log_content)
            with self.assertRaisesRegex(ValueError, "cannot be copied"):
                await self.sessions.fork(child, "desktop:copy", 1)
        self.assertIsNone(self.sessions.state.peek_header(child))
        self.assertFalse(self.sessions.list_sessions())
        self.assert_no_private_files()

    async def test_upstream_private_turns_and_owner_restart(self):
        from nanobot.agent.context import ContextBuilder
        from nanobot.agent.loop import AgentLoop
        from nanobot.agent.tools.registry import ToolRegistry
        from nanobot.config.schema import Config
        from nanobot.providers.base import LLMProvider, LLMResponse

        class OfflineProvider(LLMProvider):
            def get_default_model(self):
                return "offline"

            async def chat(self, messages, tools=None, **kwargs):
                prompt = json.dumps(messages)
                requests.append((prompt, tools))
                if "private-marker-cancel" in prompt:
                    waiting.set()
                    await asyncio.Event().wait()
                return LLMResponse(content=f"answer-{len(requests)}")

        def build():
            config = Config.for_new_profile()
            config.bind_source_path(self.root / "config.json")
            config.agents.defaults.workspace = str(self.workspace)
            config.agents.defaults.model = "offline"
            return AgentLoop.from_config(
                config,
                context_builder=ContextBuilder(self.workspace),
                tool_registry=ToolRegistry(),
                provider=OfflineProvider(provider_name="offline"),
                session_manager=self.sessions,
            )

        requests = []
        waiting = asyncio.Event()
        key = self.sessions.open()
        logger.configure(patcher=redact_temporary_logs)
        sink = logger.add(self.enterContext((self.root / "probe.log").open("w", encoding="utf-8")))
        self.addCleanup(logger.remove, sink)
        loop = build()
        service = TemporaryChatService(self.sessions, lambda: loop, None)
        try:
            with self.assertRaisesRegex(ValueError, "Commands"):
                await service.turn(key, "/new", None)
            for i in (1, 2):
                reply = await service.turn(key, f"private-marker-{i}", None)
                self.assertEqual(reply, f"answer-{i}")
            self.assertIn("private-marker-1", requests[1][0])
            self.assertIn("answer-1", requests[1][0])
            self.assertIn("answer-2", json.dumps(self.sessions.get_or_create(key).messages))
            self.assertFalse(any(tools for _, tools in requests))
            self.assert_no_private_files()
            task = asyncio.create_task(service.turn(key, "private-marker-cancel", None))
            await asyncio.wait_for(waiting.wait(), 10)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await self.sessions.aclose(key)
            self.assertIsNone(self.sessions.state.peek_header(key))
            with self.assertRaisesRegex(ValueError, "closed"):
                await service.turn(key, "closed", None)
            shared = "shared-private:probe"
            async with self.sessions.shared_private(shared):
                await loop.process_direct(
                    "private-marker-shared",
                    session_key=shared,
                    channel="shared-private",
                    ephemeral=True,
                    tools=NoTemporaryTools(),
                )
                self.assertNotIn("private-marker-1", requests[-1][0])
            self.assertIsNone(self.sessions.state.peek_header(shared))
            self.assertFalse(self.sessions.list_sessions())
            self.assert_no_private_files()
            await loop.process_direct("durable-one", session_key="desktop:regular")
        finally:
            await loop.aclose()

        self.sessions.after_loop_closed()
        loop = build()
        try:
            await loop.process_direct("durable-two", session_key="desktop:regular")
            self.assertIn("durable-one", requests[-1][0])
            self.assertNotIn("private-marker", requests[-1][0])
            self.assertIsNotNone(await self.sessions.fork("desktop:regular", "desktop:copy", 1))
            for durable_key in ("desktop:regular", "desktop:copy"):
                self.assertTrue(await delete_session(self.sessions, durable_key))
        finally:
            await loop.aclose()
        self.assert_no_private_files()


if __name__ == "__main__":
    unittest.main()
