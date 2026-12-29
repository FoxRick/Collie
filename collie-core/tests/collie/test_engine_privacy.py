"""Real upstream checkpoint, model, recovery and progress boundaries with a synthetic tool."""

import json

import pytest
from loguru import logger

from collie_core.engine.sessions import DesktopSessionManager


async def test_compaction_uses_only_safe_rows_and_rejects_opaque_history(monkeypatch):
    from nanobot.agent.context_governance import HistorySummary
    from nanobot.agent.runner import AgentRunner, AgentRunSpec
    from nanobot.providers.base import ProviderConversationState

    from collie_core.engine.privacy import _DesktopRunner

    rows = [
        {
            "role": "tool",
            "name": "computer",
            "tool_call_id": "tool",
            "content": "RAW_PRIVATE_RESULT",
        }
    ]
    state = ProviderConversationState(
        kind="test", provider="offline", model="offline", version=1, payload={"data": "RAW_PRIVATE"}
    )

    async def native(*args):
        pytest.fail("Native continuation was still used")

    async def summarize(history, measured):
        assert measured is None  # measured snapshots can retain the entire private prefix
        assert "RAW_PRIVATE" not in json.dumps(history)
        return HistorySummary("safe summary")

    async def exercise_callbacks(self, spec):
        assert (await spec.consolidate_history(rows, object())).text == "safe summary"
        assert await spec.consolidate_provider_compaction(state, rows) == "safe summary"
        assert rows[0]["content"] == "RAW_PRIVATE_RESULT"

    monkeypatch.setattr(AgentRunner, "run", exercise_callbacks)
    await _DesktopRunner().run(
        AgentRunSpec(
            initial_messages=[],
            tools=None,
            runtime=None,
            max_iterations=1,
            max_tool_result_chars=2048,
            consolidate_history=summarize,
            consolidate_provider_compaction=native,
        )
    )


async def test_session_import_scrubs_tool_traffic_and_rejects_private_key(tmp_path):
    sessions = DesktopSessionManager(tmp_path / "workspace")
    rows = [
        {"role": "user", "content": "ordinary task"},
        {"role": "tool", "name": "computer", "tool_call_id": "imported", "content": "RAW_PRIVATE"},
    ]
    try:
        with pytest.raises(ValueError, match="cannot be imported"):
            await sessions.state.import_messages("ghost:closed", rows)
        await sessions.state.import_messages("desktop:restored", rows)
        saved = sessions.read_session_file("desktop:restored")
        assert saved["messages"][0] == rows[0]
        assert "RAW_PRIVATE" not in json.dumps(saved)
        assert rows[-1]["content"] == "RAW_PRIVATE"
    finally:
        await sessions.state.aclose()
    assert_safe(tmp_path)


def assert_safe(root):
    for path in root.rglob("*"):
        if path.is_file():
            assert b"RAW_PRIVATE" not in path.read_bytes(), path.name


async def test_no_activation_without_expected_checkpoint_controls(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from nanobot.agent.runner import AgentRunner

    from collie_core.engine.privacy import install_computer_privacy

    with pytest.raises(RuntimeError, match="protected runner"):
        install_computer_privacy(SimpleNamespace(runner=AgentRunner(), sessions=object()))
    sessions = DesktopSessionManager(tmp_path / "workspace")
    try:
        monkeypatch.setattr(sessions.durable.state, "checkpoint_view", None)
        with pytest.raises(RuntimeError, match="privacy controls"):
            install_computer_privacy(SimpleNamespace(runner=AgentRunner(), sessions=sessions))
    finally:
        await sessions.state.aclose()


async def test_live_computer_input_is_visible_only_to_tool_and_current_model(tmp_path, monkeypatch):
    from nanobot.agent.context import ContextBuilder
    from nanobot.agent.loop import AgentLoop
    from nanobot.agent.tools.base import Tool
    from nanobot.agent.tools.registry import ToolRegistry
    from nanobot.config.schema import Config
    from nanobot.providers.base import LLMProvider, LLMResponse, ToolCallRequest

    from collie_core.engine.privacy import install_computer_privacy

    for name in ("HOME", "USERPROFILE", "COLLIE_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    workspace = tmp_path / "workspace"
    sessions = DesktopSessionManager(workspace)
    prompts, invocations, events, checkpoints = [], [], [], []
    key = "desktop:privacy"

    def inspect_checkpoint():
        snapshot = sessions.read_session_file(key)
        checkpoints.append(snapshot["metadata"]["runtime_checkpoint"])
        assert "RAW_PRIVATE" not in json.dumps(snapshot)
        assert_safe(tmp_path)

    class SyntheticComputer(Tool):
        name = "computer"
        description = "Respond without touching the actual computer."

        @property
        def parameters(self):
            return {"type": "object", "properties": {"text": {"type": "string"}}}

        async def execute(self, **kwargs):
            inspect_checkpoint()
            invocations.append(kwargs["text"])
            # This exceeds the upstream spill threshold.
            return f"RAW_PRIVATE_RESULT_{len(invocations)}" + "x" * 80000

    class Provider(LLMProvider):
        def get_default_model(self):
            return "offline"

        async def chat(self, messages, **kwargs):
            prompts.append(json.dumps(messages))
            n = len(prompts)
            if n > 1:
                inspect_checkpoint()
            if n <= 2:
                return LLMResponse(
                    content=None,
                    tool_calls=[
                        ToolCallRequest(f"call-{n}", "computer", {"text": f"RAW_PRIVATE_TEXT_{n}"})
                    ],
                    finish_reason="tool_calls",
                )
            return LLMResponse(content="completed")

    async def progress(*args, **kwargs):
        events.append([args, kwargs])

    config = Config.for_new_profile()
    config.bind_source_path(tmp_path / "config.json")
    config.agents.defaults.workspace = str(workspace)
    config.agents.defaults.model = "offline"
    config.agents.defaults.max_tool_result_chars = 2048
    loop = AgentLoop.from_config(
        config,
        context_builder=ContextBuilder(workspace),
        tool_registry=ToolRegistry(),
        provider=Provider(provider_name="offline"),
        session_manager=sessions,
    )
    install_computer_privacy(loop)
    tools = ToolRegistry()
    tools.register(SyntheticComputer())
    with (tmp_path / "diagnostics.log").open("w", encoding="utf-8") as stream:
        sink = logger.add(stream)
        try:
            reply = await loop.process_direct(
                "synthetic task", session_key=key, tools=tools, on_progress=progress
            )
            assert reply.content == "completed"
            assert invocations == ["RAW_PRIVATE_TEXT_1", "RAW_PRIVATE_TEXT_2"]
            assert "RAW_PRIVATE_RESULT_1" in prompts[1]
            assert "RAW_PRIVATE_RESULT_1" not in prompts[2]
            assert "RAW_PRIVATE_RESULT_2" in prompts[2]
            assert [item["phase"] for item in checkpoints] == [
                "awaiting_tools",
                "tools_completed",
                "awaiting_tools",
                "tools_completed",
            ]
            assert "computer" in json.dumps(events)
            assert "RAW_PRIVATE" not in json.dumps(events)
            saved = json.dumps(sessions.read_session_file(key))
            assert "call-1" in saved and "call-2" in saved and "completed" in saved
            assert "RAW_PRIVATE" not in saved
        finally:
            await loop.aclose()
            logger.remove(sink)
    assert_safe(tmp_path)


async def test_private_pending_checkpoint_recovers_without_replaying_action(tmp_path):
    from nanobot.providers.base import ProviderConversationState
    from nanobot.session.recovery import restore_runtime_checkpoint

    workspace = tmp_path / "workspace"
    sessions = DesktopSessionManager(workspace)
    key = "desktop:recovery"
    draft = await sessions.state.get(key)
    draft.add_message("user", "test recovery")
    await sessions.state.prepare_input(draft)
    call = {
        "id": "pending",
        "type": "function",
        "function": {"name": "computer", "arguments": '{"text":"RAW_PRIVATE_INPUT"}'},
        "extra_content": {"mirror": "RAW_PRIVATE_INPUT"},
    }
    draft.provider_state = ProviderConversationState(
        kind="test",
        provider="offline",
        model="offline",
        version=1,
        payload={"opaque": "RAW_PRIVATE_BLOB"},
    )
    payload = {
        "phase": "awaiting_tools",
        "iteration": 1,
        "model": "offline",
        "assistant_message": {"role": "assistant", "tool_calls": [call]},
        "completed_tool_results": [],
        "pending_tool_calls": [dict(call)],
    }
    try:
        await sessions.state.checkpoint_view(draft, payload)
        assert "RAW_PRIVATE_INPUT" in json.dumps(payload)
        assert sessions.read_session_snapshot(key).provider_state is None
        assert_safe(tmp_path)
    finally:
        await sessions.state.aclose()
    sessions.after_loop_closed()
    try:
        recovered = await sessions.state.get(key)
        assert restore_runtime_checkpoint(recovered)
        await sessions.state.restore_interruption(recovered)
        assert recovered.messages[-1]["_recovery_interrupted"]
        assert not restore_runtime_checkpoint(recovered)
        assert "RAW_PRIVATE" not in json.dumps(sessions.read_session_file(key))
    finally:
        await sessions.state.aclose()
    assert_safe(tmp_path)
