"""Exercise the desktop engine boundary without credentials or a model endpoint."""

import json
from unittest.mock import Mock

import pytest

from collie_core.db import CollieDB
from collie_core.runtime import CollieRuntime
from nanobot.providers.base import LLMProvider, LLMResponse


class OfflineProvider(LLMProvider):
    def __init__(self):
        super().__init__()
        self.prompts = []

    def get_default_model(self):
        return "adapter-test-model"

    async def chat(self, messages, tools=None, **kwargs):
        self.prompts.append(json.dumps(messages))
        return LLMResponse(content=f"offline-reply-{len(self.prompts)}")


@pytest.mark.parametrize("override", [False, True], ids=["configured", "override"])
async def test_runtime_builds_a_single_governed_loop(tmp_path, monkeypatch, override):
    monkeypatch.setenv("COLLIE_HOME", str(tmp_path))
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
        assert loop.authorizer is loop.subagents.authorizer is runtime.approvals
        assert "remember" in loop.tools.tool_names
        assert runtime.skills.turn_hook in loop.subagents.hook_factories

        disabled = {"disabled-for-this-test"}
        runtime.skills.on_activate(disabled)
        disabled.clear()
        assert loop.context.skills.disabled_skills == {"disabled-for-this-test"}
        assert loop.subagents.disabled_skills == {"disabled-for-this-test"}

        for step in (1, 2):
            reply = await runtime._chat(
                f"offline-step-{step}",
                conversation_id="adapter-test",
                on_stream=None,
                on_progress=None,
            )
            assert reply.content == f"offline-reply-{step}"
        assert "offline-step-1" in provider.prompts[1]
        assert "offline-reply-1" in provider.prompts[1]
        assert f"Current active model for this exact turn: {loop.model}" in provider.prompts[1]
    finally:
        await runtime._shutdown_loop()
        runtime.collaboration.close()
        db.close()
