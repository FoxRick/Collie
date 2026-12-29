"""Run with either the Collie fork or the installed upstream wheel first on sys.path."""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from nanobot.agent.hook import AgentHookContext, AgentRunHookContext, AgentTurnHookContext
from nanobot.agent.loop import AgentLoop
from nanobot.agent.tools.base import Tool
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.config.schema import Config
from nanobot.providers import base

from collie_core.db import CollieDB
from collie_core.engine.prompt_hashes import bind_loop_prompt_hashes
from collie_core.telemetry.hook import ChatUsage, create_telemetry_hook_factory
from collie_core.telemetry.prompt_hashes import (
    current_config_hash,
    hash_system_prompt,
    hash_tool_schema,
)
from collie_core.telemetry.recorder import RunRecorder


class SyntheticTool(Tool):
    name = "synthetic_read"
    description = "Return a fixed value"

    @property
    def parameters(self):
        return {"type": "object", "properties": {}}

    async def execute(self, **params):
        return "ok"


class OfflineProvider(base.LLMProvider):
    first_hashes = None

    def get_default_model(self):
        return "synthetic-model"

    async def chat(self, messages, tools=None, **kwargs):
        if self.first_hashes is None:
            self.first_hashes = (
                hash_system_prompt([str(m["content"]) for m in messages if m["role"] == "system"]),
                hash_tool_schema(tools),
            )
        if hasattr(base, "LLMUsage"):
            usage = base.LLMUsage.reported(input_tokens=6, output_tokens=3, total_tokens=12)
        else:
            usage = {"prompt_tokens": 6, "completion_tokens": 3, "total_tokens": 12}
        if any(message.get("role") == "tool" for message in messages):
            return base.LLMResponse(content="finished", usage=usage)
        return base.LLMResponse(
            content=None,
            tool_calls=[base.ToolCallRequest("fake-1", SyntheticTool.name, {})],
            finish_reason="tool_calls",
            usage=usage,
        )


class TelemetryEngineContract(IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.dict(
                os.environ,
                {name: str(self.home) for name in ("COLLIE_HOME", "HOME", "USERPROFILE")},
            )
        )
        self.db = CollieDB(self.home / "collie.db")
        self.addCleanup(self.db.close)
        self.factory = create_telemetry_hook_factory(self.db)
        self.recorder = RunRecorder.for_db(self.db)
        self.addCleanup(self.recorder.shutdown)

    async def test_one_turn_two_requests_and_one_tool(self):
        workspace = self.home / "workspace"
        workspace.mkdir(exist_ok=True)
        config = Config()
        config.agents.defaults.workspace = str(workspace)
        config.agents.defaults.model = "synthetic-model"
        if hasattr(base, "LLMUsage"):
            from nanobot.agent.context import ContextBuilder

            config.bind_source_path(self.home / "config.json")
            provider = OfflineProvider(provider_name="offline")
            loop = AgentLoop.from_config(
                config,
                context_builder=ContextBuilder(workspace),
                tool_registry=ToolRegistry(),
                provider=provider,
                hook_factories=[self.factory],
            )
            self.addAsyncCleanup(loop.aclose)
            options = {"attributes": {"permission_context": {"execution_mode": "plan"}}}
        else:
            provider = OfflineProvider()
            loop = AgentLoop.from_config(config, provider=provider, hook_factories=[self.factory])
            self.addAsyncCleanup(loop.close_mcp)
            options = {"permission_context": {"execution_mode": "plan"}}
        for name in list(loop.tools.tool_names):
            loop.tools.unregister(name)
        loop.tools.register(SyntheticTool())
        bind_loop_prompt_hashes(loop, config)
        expected_config = current_config_hash()
        self.assertIsNotNone(expected_config)
        usage = ChatUsage()
        answer = await loop.process_direct(
            "synthetic",
            session_key="collie:contract",
            channel="collie",
            chat_id="contract",
            hooks=[usage],
            **options,
        )
        self.assertEqual(answer.content, "finished")
        self.recorder.flush()
        (turn,) = self.db.list_turn_events()
        (tool,) = self.db.list_tool_events()
        self.assertEqual(
            (turn["status"], turn["turn_kind"], turn["conversation_id"]), ("ok", "plan", "contract")
        )
        self.assertEqual((turn["tokens_in"], turn["tokens_out"]), (12, 6))
        self.assertEqual((turn["prompt_hash"], turn["tool_schema_hash"]), provider.first_hashes)
        self.assertEqual(turn["config_hash"], expected_config)
        self.assertEqual((tool["status"], tool["tool_name"]), ("ok", SyntheticTool.name))
        self.assertEqual(self.recorder.last_turn_stats["model_calls"], 2)
        self.assertEqual((usage.tokens, usage.incomplete), (24, False))

    async def test_mixed_continuations_count_only_provider_totals(self):
        usage = ChatUsage()
        if hasattr(base, "LLMUsage"):
            measured = base.LLMUsage.reported(input_tokens=6, output_tokens=3, total_tokens=12)
            mixed = measured + base.LLMUsage.estimated(input_tokens=3, output_tokens=2)
        else:
            measured = {"provider_tokens": 12}
            mixed = {"provider_tokens": 12, "estimated_tokens": 5, "total_tokens": 17}
        for counts in (measured, mixed, None):
            await usage.after_run(AgentRunHookContext(messages=[], usage=counts))
        self.assertEqual((usage.tokens, usage.incomplete), (24, True))

    async def test_broker_denial_and_operating_system_failure_stay_distinct(self):
        hook = self.factory(AgentTurnHookContext(session_key="collie:contract"))
        run = AgentRunHookContext(messages=[])
        await hook.before_run(run)
        context = AgentHookContext(iteration=1, messages=[])
        tool = SyntheticTool()
        for index, error in enumerate(
            (SimpleNamespace(error_code="permission_denied"), PermissionError("file locked"))
        ):
            call = base.ToolCallRequest(str(index), tool.name, {})
            await hook.before_execute_tool(context, call, tool, {})
            await hook.on_execute_tool_error(context, call, tool, {}, error)
        run.stop_reason = "cancelled"
        await hook.on_finally(run)
        self.recorder.flush()
        (turn,) = self.db.list_turn_events()
        self.assertEqual((turn["status"], turn["tool_count"]), ("cancelled", 2))
        self.assertCountEqual(
            [row["status"] for row in self.db.list_tool_events()], ["denied", "error"]
        )

    def test_private_turns_cannot_attach_recorder(self):
        for key, ephemeral in (("ghost:x", False), ("shared-private:x", False), ("collie:x", True)):
            self.assertIsNone(
                self.factory(AgentTurnHookContext(session_key=key, ephemeral=ephemeral))
            )
        self.recorder.flush()
        self.assertEqual(self.db.list_turn_events(), [])
