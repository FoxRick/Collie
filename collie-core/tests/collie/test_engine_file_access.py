"""Run the same local Files contract with the fork or an isolated upstream wheel."""

from __future__ import annotations

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from nanobot.agent.tools.context import RequestContext, request_context
from nanobot.security.workspace_access import (
    bind_workspace_scope,
    build_workspace_scope,
    current_scope_allows_loopback,
    reset_workspace_scope,
)

from collie_core.engine.file_access import (
    WorkspaceScopeError,
    file_access_turn,
    live_local_file_scope,
    set_live_local_file_scope,
    validate_local_file_access_scope_payload,
)
from collie_core.tools.local_files import LocalFilesTool


class FileGrantTests(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.project = base / "project"
        self.chosen = base / "chosen"
        for folder in (self.project, self.chosen):
            folder.mkdir()
            (folder / "doc.md").write_text("example", encoding="utf-8")
        self.tool = LocalFilesTool()

    def test_invalid_roots_and_invalid_payloads(self):
        for roots in (
            [],
            ["relative"],
            ["."],
            [self.project.anchor],
            [r"\\server\share"],
            [self.project / "doc.md"],
            [self.chosen / "missing"],
            [self.project] * 17,
        ):
            with self.subTest(roots=roots), self.assertRaises(WorkspaceScopeError):
                validate_local_file_access_scope_payload(
                    {"mode": "chosen_folders", "roots": roots}, selected_folder=None
                )
        for mode in ("full_file_access", "selected_folder", "unknown"):
            with self.subTest(mode=mode), self.assertRaises(WorkspaceScopeError):
                validate_local_file_access_scope_payload(
                    {"mode": mode, "roots": [str(self.project)]}, selected_folder=None
                )

    def test_reparse_root_rejected_before_resolution(self):
        with (
            patch("collie_core.engine.file_access.has_reparse_component", return_value=True),
            self.assertRaises(WorkspaceScopeError),
        ):
            validate_local_file_access_scope_payload(
                {"mode": "selected_folder"}, selected_folder=self.project
            )

    async def test_full_then_restricted_preserves_network_boundary(self):
        token = bind_workspace_scope(build_workspace_scope(self.project, "restricted"))
        self.addCleanup(reset_workspace_scope, token)
        outside = str(self.chosen / "doc.md")
        with file_access_turn(
            "one", project_path=self.project, file_access_scope={"mode": "full_file_access"}
        ):
            self.assertFalse(current_scope_allows_loopback(enabled=True))
            self.assertFalse((await self.tool.execute(operation="read", path=outside)).is_error)
            set_live_local_file_scope("one", (), False)
            self.assertTrue((await self.tool.execute(operation="read", path=outside)).is_error)
            self.assertFalse((await self.tool.execute(operation="read", path="doc.md")).is_error)
        self.assertIsNone(live_local_file_scope("one"))

    async def test_active_turn_cannot_be_borrowed_or_expanded_by_a_child(self):
        with file_access_turn("one", project_path=self.project):
            set_live_local_file_scope("one", (self.chosen,), False)
            with (
                self.assertRaises(WorkspaceScopeError),
                file_access_turn(
                    "one", project_path=self.project, file_access_scope={"mode": "full_file_access"}
                ),
            ):
                self.fail("Turn replacement should fail")
            with request_context(
                RequestContext(
                    channel="collie",
                    chat_id="other",
                    metadata={"permission_context": {"conversation_id": "other"}},
                )
            ):
                self.assertTrue((await self.tool.execute(operation="read", path="doc.md")).is_error)
            outside = str(self.project / "doc.md")
            self.assertTrue((await self.tool.execute(operation="read", path=outside)).is_error)
            self.assertFalse((await self.tool.execute(operation="read", path="doc.md")).is_error)

    async def test_detached_child_cannot_reuse_next_turn_grant(self):
        release = asyncio.Event()

        async def delayed_read():
            await release.wait()
            return await self.tool.execute(operation="read", path="doc.md")

        with file_access_turn("one", project_path=self.project):
            child = asyncio.create_task(delayed_read())
        with file_access_turn("one", project_path=self.chosen):
            release.set()
            self.assertTrue((await child).is_error)

    async def test_cancellation_ends_live_consent_before_next_turn(self):
        entered = asyncio.Event()

        async def run_turn():
            with file_access_turn("cancel", project_path=self.project):
                entered.set()
                await asyncio.Event().wait()

        running = asyncio.create_task(run_turn())
        await asyncio.wait_for(entered.wait(), timeout=2)
        set_live_local_file_scope("cancel", (), True)
        self.assertEqual(live_local_file_scope("cancel"), ((), True))
        running.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await running
        self.assertIsNone(live_local_file_scope("cancel"))
        with file_access_turn("cancel", project_path=self.project):
            outside = str(self.chosen / "doc.md")
            self.assertTrue((await self.tool.execute(operation="read", path=outside)).is_error)

    async def test_parallel_turns_receive_only_their_own_live_change(self):
        release = asyncio.Event()

        async def read_after_update(key, ready):
            with file_access_turn(key, project_path=self.project):
                ready.set()
                await release.wait()
                return await self.tool.execute(operation="read", path=str(self.chosen / "doc.md"))

        events = (asyncio.Event(), asyncio.Event())
        tasks = [
            asyncio.create_task(read_after_update(key, event))
            for key, event in zip(("a", "b"), events, strict=True)
        ]
        await asyncio.wait_for(asyncio.gather(*(event.wait() for event in events)), timeout=2)
        set_live_local_file_scope("a", (self.chosen,), False)
        release.set()
        first, second = await asyncio.gather(*tasks)
        self.assertFalse(first.is_error)
        self.assertTrue(second.is_error)

    async def test_disappearing_chosen_root_does_not_fall_back_to_project(self):
        scope = {"mode": "chosen_folders", "roots": [str(self.chosen), str(self.chosen)]}
        self.assertEqual(
            validate_local_file_access_scope_payload(scope, selected_folder=None),
            ((self.chosen,), False),
        )
        with file_access_turn("one", project_path=self.project, file_access_scope=scope):
            self.chosen.rename(self.chosen.with_name("moved"))
            result = await self.tool.execute(operation="read", path="doc.md")
            self.assertTrue(result.is_error)
