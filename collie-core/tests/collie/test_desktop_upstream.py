"""End-to-end loop integration using the installed engine and a synthetic provider."""

import json

import pytest
from loguru import logger
from nanobot.providers.base import LLMProvider, LLMResponse

from collie_core.db import CollieDB
from collie_core.engine.metadata import engine_info, upstream_active
from collie_core.runtime import CollieRuntime

pytestmark = pytest.mark.skipif(not upstream_active(), reason="requires upstream wheel")


class DesktopFixture(LLMProvider):
    def __init__(self):
        super().__init__(provider_name="offline")
        self.prompts = []

    def get_default_model(self):
        return "desktop-fixture"

    async def chat(self, messages, tools=None, **kwargs):
        self.prompts.append(json.dumps(messages))
        return LLMResponse(content=f"desktop-reply-{len(self.prompts)}")


@pytest.mark.asyncio
async def test_upstream_desktop_restart(tmp_path, monkeypatch):
    for variable in ("HOME", "USERPROFILE", "COLLIE_HOME"):
        monkeypatch.setenv(variable, str(tmp_path))
    db = CollieDB(tmp_path / "collie.db")
    provider = DesktopFixture()
    runtime = CollieRuntime(db=db, port=0)
    logs = []
    sink = logger.add(logs.append)
    monkeypatch.setattr(runtime, "_provider_override", lambda: provider)
    try:
        assert engine_info()["source"] == "upstream"
        for step in (1, 2):
            status = await runtime._configure()
            assert status["configured"], status
            assert runtime.loop.tools.authorizer is runtime.approvals
            assert "remember" in runtime.loop.tools.tool_names
            assert not {"exec", "write_file", "subagent"}.intersection(
                runtime.loop.tools.tool_names
            )
            reply = await runtime._chat(
                f"desktop-input-{step}",
                conversation_id="desktop-smoke",
                on_stream=None,
                on_progress=None,
                execution_mode="execute",
            )
            assert reply.content == f"desktop-reply-{step}"
        assert "desktop-input-1" in provider.prompts[1]
        assert "desktop-reply-1" in provider.prompts[1]
        assert "desktop-input-1" not in "".join(logs)
        assert "desktop-reply-1" not in "".join(logs)
        await runtime._delete_live_sessions("desktop-smoke")
    finally:
        logger.remove(sink)
        await runtime._shutdown_loop()
        db.close()
