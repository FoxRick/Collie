"""Signed URLs must stay out of telemetry, including response and failure echoes."""

from types import SimpleNamespace

import pytest

from collie_core.db import CollieDB
from collie_core.engine.hooks import AgentHookContext, AgentRunHookContext, ToolCallRequest
from collie_core.permissions.classifier import classify_tool
from collie_core.telemetry.hook import TelemetryHook
from collie_core.telemetry.recorder import RunRecorder


@pytest.mark.asyncio
async def test_fetch_telemetry_retains_action_and_status_without_urls(tmp_path, monkeypatch):
    for key in ("HOME", "USERPROFILE", "COLLIE_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    db = CollieDB(tmp_path / "telemetry.db")
    recorder = RunRecorder.for_db(db)
    try:
        hook = TelemetryHook(recorder, session_key="collie:web")
        run = AgentRunHookContext(messages=[])
        context = AgentHookContext(iteration=1, messages=[])
        await hook.before_run(run)
        url = "https://example.org/private-document?signature=signed-fixture#private-fragment"
        params = {"url": url}
        tool = SimpleNamespace(read_only=True)
        for status in ("ok", "error", "denied"):
            call = ToolCallRequest(status, "web_fetch", params)
            if status == "denied":
                await hook.on_tool_blocked(context, call, tool, params, status, f"Denied {url}")
                continue
            await hook.before_execute_tool(context, call, tool, params)
            if status == "ok":
                response = {"url": url, "finalUrl": "https://example.org/redirect-fixture"}
                await hook.after_execute_tool(context, call, tool, params, response)
            else:
                await hook.on_execute_tool_error(context, call, tool, params, ValueError(url))
        run.error = f"Fetch failed for {url}"
        await hook.on_error(run)
        recorder.flush()
        events = db.list_tool_events()
        assert sorted(row["status"] for row in events) == ["denied", "error", "ok"]
        assert all(row["action"] == "web.read" for row in events)
        assert len(db.list_turn_events()) == 1
        stored = repr(events + db.list_turn_events())
        for text in ("private-document", "signed-fixture", "private-fragment", "redirect-fixture"):
            assert text not in stored
        assert classify_tool(tool, "web_fetch", params).resource == url
    finally:
        recorder.shutdown()
        db.close()
