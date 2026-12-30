"""Exercise the desktop engine boundary without credentials or a model endpoint."""

import json
from unittest.mock import Mock

import pytest
from nanobot.providers.base import LLMProvider, LLMResponse

from collie_core.db import CollieDB
from collie_core.engine.children import children_for
from collie_core.engine.metadata import upstream_active
from collie_core.runtime import CollieRuntime


class OfflineProvider(LLMProvider):
    def __init__(self):
        super().__init__(**({"provider_name": "offline"} if upstream_active() else {}))
        self.prompts = []

    def get_default_model(self):
        return "adapter-test-model"

    async def chat(self, messages, tools=None, **kwargs):
        self.prompts.append(json.dumps(messages))
        return LLMResponse(content=f"offline-reply-{len(self.prompts)}")


@pytest.mark.parametrize("override", [False, True], ids=["configured", "override"])
async def test_runtime_builds_a_single_governed_loop(tmp_path, monkeypatch, override):
    for variable in ("HOME", "USERPROFILE", "COLLIE_HOME"):
        monkeypatch.setenv(variable, str(tmp_path))
    db = CollieDB(tmp_path / "collie.db")
    runtime = CollieRuntime(db=db, port=0)
    provider = OfflineProvider()
    factory = Mock(return_value=provider)
    monkeypatch.setattr("nanobot.providers.factory.make_provider", factory)
    monkeypatch.setattr(runtime, "_provider_override", lambda: provider if override else None)
    try:
        runtime.loop = loop = runtime._build_loop()
        if override:
            factory.assert_not_called()
        else:
            factory.assert_called_once()
        assert loop.provider is provider
        assert loop.sessions is runtime._session_manager
        children = children_for(loop)
        if upstream_active():
            from collie_core.engine.governance import GovernedRegistry, GovernedTool
            from collie_core.engine.guidance import DesktopContextBuilder

            assert isinstance(loop.context, DesktopContextBuilder)
            assert isinstance(loop.tools, GovernedRegistry)
            assert loop.tools.authorizer is runtime.approvals
            assert isinstance(loop.tools.get("remember"), GovernedTool)
            assert children is not loop.subagents
            child_tools = children.tool_factory(None)
            assert child_tools.authorizer is runtime.approvals
            assert child_tools.child
            assert not {"exec", "write_file", "subagent", "call_subagent"}.intersection(
                child_tools.tool_names
            )
        else:
            assert loop.authorizer is children.authorizer is runtime.approvals
        assert "remember" in loop.tools.tool_names
        assert "set_model" in loop.tools.tool_names
        assert runtime.skills.turn_hook in children.hook_factories

        disabled = {"disabled-for-this-test"}
        runtime.skills.on_activate(disabled)
        disabled.clear()
        assert loop.context.skills.disabled_skills == {"disabled-for-this-test"}
        child_skills = children.skills if upstream_active() else children
        assert child_skills.disabled_skills == {"disabled-for-this-test"}

        initial_model = loop.model
        for step in (1, 2):
            if step == 2:
                result = await runtime._switch_model("offline-switched")
                assert result["applied"]
                assert loop.model == db.get_setting("provider.model") == "offline-switched"
            reply = await runtime._chat(
                f"offline-step-{step}",
                conversation_id="adapter-test",
                on_stream=None,
                on_progress=None,
                execution_mode="execute",
            )
            assert reply.content == f"offline-reply-{step}"
        assert "offline-step-1" in provider.prompts[1]
        assert "offline-reply-1" in provider.prompts[1]
        assert "/model" in provider.prompts[0] and "set_model" in provider.prompts[0]
        assert f"Current active model for this exact turn: {initial_model}" in provider.prompts[0]
        assert f"Current active model for this exact turn: {loop.model}" in provider.prompts[1]
    finally:
        await runtime._shutdown_loop()
        runtime.collaboration.close()
        db.close()
