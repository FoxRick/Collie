"""Desktop continuation contracts exercised through the installed nanobot wheel."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from nanobot.agent.tools.context import current_request_context
from nanobot.providers.base import LLMProvider, LLMResponse, ToolCallRequest
from nanobot.runtime_context import public_history_messages
from nanobot.session.history_visibility import is_hidden_history_message

from collie_core.db import CollieDB
from collie_core.engine.hooks import AgentHook
from collie_core.engine.lifecycle import desktop_turn
from collie_core.engine.metadata import upstream_active
from collie_core.runtime import CollieRuntime

pytestmark = pytest.mark.skipif(not upstream_active(), reason="requires upstream wheel")


class PausedProvider(LLMProvider):
    """Permit deterministic steering while the first model request is outstanding."""

    def __init__(self):
        super().__init__(provider_name="offline")
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.prompts = []
        self.attributes = []

    def get_default_model(self):
        return "synthetic"

    async def chat(self, messages, tools=None, **kwargs):
        self.prompts.append([(m["role"], m["content"]) for m in messages])
        self.attributes.append(current_request_context().attributes)
        sequence = len(self.prompts)
        if sequence == 1:
            self.entered.set()
            await self.release.wait()
        return LLMResponse(content=f"answer-{sequence}")


@pytest.fixture()
async def desktop(tmp_path, monkeypatch):
    for key in ("HOME", "USERPROFILE", "COLLIE_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    db = CollieDB(tmp_path / "collie.db")
    runtime = CollieRuntime(db=db, port=0)
    provider = PausedProvider()
    monkeypatch.setattr(runtime, "_provider_override", lambda: provider)
    try:
        status = await runtime._configure()
        assert status["configured"], status
        yield runtime, provider
    finally:
        provider.release.set()
        await runtime._shutdown_loop()
        db.close()


async def _chat(runtime, text, **kwargs):
    return await runtime._chat(
        text,
        conversation_id="target",
        on_stream=AsyncMock(),
        on_progress=None,
        execution_mode="execute",
        **kwargs,
    )


async def _history(runtime):
    session = await runtime.loop.sessions.state.read_replay("collie:target")
    visible = (m for m in session.messages if not is_hidden_history_message(m))
    return [(m["role"], m["content"]) for m in public_history_messages(visible)]


async def test_steering_keeps_superseded_reply_and_followup_once(desktop):
    runtime, provider = desktop
    superseded = AsyncMock()
    assert not await runtime._steer_chat("target", "no turn")
    task = asyncio.create_task(_chat(runtime, "start", on_superseded_response=superseded))
    await asyncio.wait_for(provider.entered.wait(), 10)
    assert not await runtime._steer_chat("other", "unrelated")
    assert await runtime._steer_chat("target", "correction")
    provider.release.set()
    answer = await asyncio.wait_for(task, 10)
    assert answer.content == "answer-2"
    superseded.assert_awaited_once_with("answer-1")
    assert not await runtime._steer_chat("target", "too late")
    assert await _history(runtime) == [
        ("user", "start"),
        ("assistant", "answer-1"),
        ("user", "correction"),
        ("assistant", "answer-2"),
    ]


async def test_waiting_direct_turn_cannot_steal_active_queue_or_interleave_history(desktop):
    runtime, provider = desktop
    first = asyncio.create_task(_chat(runtime, "first"))
    await asyncio.wait_for(provider.entered.wait(), 10)
    # Churning more than the old 512-key cache must never evict a held lock.
    for i in range(520):
        async with runtime.loop.desktop_admission.enter(f"collie:other-{i}"):
            pass
    second = asyncio.create_task(_chat(runtime, "second"))
    await asyncio.sleep(0)
    assert len(provider.prompts) == 1
    assert await runtime._steer_chat("target", "adjust first")
    provider.release.set()
    replies = await asyncio.wait_for(asyncio.gather(first, second), 10)
    assert [reply.content for reply in replies] == ["answer-2", "answer-3"]
    assert await _history(runtime) == [
        ("user", "first"),
        ("assistant", "answer-1"),
        ("user", "adjust first"),
        ("assistant", "answer-2"),
        ("user", "second"),
        ("assistant", "answer-3"),
    ]


async def test_cancel_releases_session_and_removes_pending_input(desktop):
    runtime, provider = desktop
    task = asyncio.create_task(_chat(runtime, "stop me"))
    await asyncio.wait_for(provider.entered.wait(), 10)
    assert await runtime._steer_chat("target", "discard on cancellation")
    assert await asyncio.wait_for(runtime.loop.cancel_session("collie:target"), 10) == 1
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not await runtime._steer_chat("target", "late")
    assert await runtime.loop.cancel_session("collie:target") == 0
    reply = await asyncio.wait_for(_chat(runtime, "fresh start"), 10)
    assert reply.content == "answer-2"
    assert "discard on cancellation" not in str(provider.prompts[-1])


async def test_shutdown_cancels_active_and_waiting_turns(desktop):
    runtime, provider = desktop
    first = asyncio.create_task(_chat(runtime, "running"))
    await asyncio.wait_for(provider.entered.wait(), 10)
    second = asyncio.create_task(_chat(runtime, "waiting"))
    await asyncio.sleep(0)
    assert await asyncio.wait_for(runtime.loop.cancel_all_sessions(), 10) == 2
    assert first.cancelled() and second.cancelled()
    assert len(provider.prompts) == 1
    assert not await runtime._steer_chat("target", "late")
    assert await runtime.loop.cancel_all_sessions() == 0


async def test_explicit_goal_continues_in_same_permission_scope(desktop, monkeypatch):
    runtime, provider = desktop
    responses = iter(
        [
            LLMResponse(
                content=None,
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCallRequest("create-1", "create_goal", {"objective": "Check work"})
                ],
            ),
            LLMResponse(content="started"),
            LLMResponse(
                content=None,
                finish_reason="tool_calls",
                tool_calls=[ToolCallRequest("update-1", "update_goal", {"action": "complete"})],
            ),
            LLMResponse(content="finished"),
        ]
    )

    async def respond(messages, **kwargs):
        provider.prompts.append(messages[-1]["content"])
        provider.attributes.append(current_request_context().attributes)
        return next(responses)

    monkeypatch.setattr(provider, "chat", respond)
    reply = await asyncio.wait_for(
        _chat(
            runtime,
            "start my goal",
            message_metadata={"goal_requested": True, "original_command": "/goal"},
        ),
        15,
    )
    assert reply.content == "finished", provider.prompts
    assert len(provider.prompts) == 4
    assert "Check work" in provider.prompts[2]
    assert "complete" in provider.prompts[3]
    for attrs in provider.attributes:
        assert attrs["permission_context"]["conversation_id"] == "target"
        assert attrs["permission_context"]["execution_mode"] == "execute"
    assert [text for role, text in await _history(runtime) if role == "user"] == ["start my goal"]


async def test_steering_at_completion_never_acknowledges_a_lost_message(desktop):
    runtime, provider = desktop
    provider.release.set()
    results = []

    class LastMoment(AgentHook):
        async def after_run(self, context):
            if not results:
                results.append(await runtime._steer_chat("target", "late correction"))

    await desktop_turn(
        runtime.loop,
        "wrapping up",
        session_key="collie:target",
        channel="collie",
        chat_id="target",
        hooks=[LastMoment()],
        permission_context={
            "origin": "chat",
            "conversation_id": "target",
            "execution_mode": "execute",
        },
    )
    assert len(results) == 1
    # Returning False lets the composer submit a new turn. A positive status
    # promises that the active turn actually consumed the correction.
    if results[0]:
        assert ("user", "late correction") in await _history(runtime)
        assert any("late correction" in str(prompt) for prompt in provider.prompts[1:])


async def test_direct_metadata_and_hooks_stay_scoped_to_one_turn(desktop):
    runtime, provider = desktop
    provider.release.set()
    seen = []

    class Trace(AgentHook):
        async def before_run(self, context):
            seen.append("started")

        async def after_run(self, context):
            seen.append(context.final_content)

    superseded = AsyncMock()
    await desktop_turn(
        runtime.loop,
        "single turn",
        session_key="collie:target",
        channel="collie",
        chat_id="target",
        hooks=[Trace()],
        on_stream=AsyncMock(),
        on_superseded_response=superseded,
        permission_context={
            "origin": "chat",
            "conversation_id": "target",
            "execution_mode": "plan",
        },
        message_metadata={
            "label": "explicit",
            "workspace_scope": {"access_mode": "full"},
            "permission_context": {"execution_mode": "execute"},
        },
    )
    await _chat(runtime, "ordinary")
    assert seen == ["started", "answer-1"]
    superseded.assert_not_awaited()
    first, second = provider.attributes
    assert first["message_metadata"] == {"label": "explicit"}
    assert first["permission_context"]["execution_mode"] == "plan"
    assert first["workspace_scope"] is None
    assert not second["message_metadata"]


async def test_full_steering_queue_reports_backpressure_and_retains_accepted_input(desktop):
    runtime, provider = desktop
    task = asyncio.create_task(_chat(runtime, "start"))
    await asyncio.wait_for(provider.entered.wait(), 10)
    accepted = [f"followup-{i:02d}" for i in range(16)]
    for text in accepted:
        assert await runtime._steer_chat("target", text)
    assert not await runtime._steer_chat("target", "overflow")
    provider.release.set()
    await asyncio.wait_for(task, 15)
    history = str(await _history(runtime))
    for text in accepted:
        assert history.count(text) == 1
    assert "overflow" not in history
