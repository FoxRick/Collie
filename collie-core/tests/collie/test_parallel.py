"""Desktop command -> real manager runner -> synthetic model -> one chat reply."""

import asyncio
import json
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nanobot.providers.base import LLMResponse, LLMUsage, ToolCallRequest
from nanobot.utils.llm_runtime import LLMRuntime

from collie_core.db import CollieDB
from collie_core.runtime import CollieRuntime


class Model:
    def __init__(self):
        self.calls = []
        self.active = 0
        self.peak = 0
        self.overlap = asyncio.Event()
        self.release = asyncio.Event()
        self.fail_merge = False

    async def chat_stream_with_retry(self, **kwargs):
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        prompt = kwargs["messages"][-1]["content"]
        if prompt.startswith("["):
            if self.fail_merge:
                raise ValueError("synthetic")
            return LLMResponse("combined", usage=LLMUsage.reported(input_tokens=6, output_tokens=4))
        self.active += 1
        self.peak = max(self.active, self.peak)
        if self.active == 3:
            self.overlap.set()
        try:
            await self.release.wait()
            if prompt.startswith("write"):
                return LLMResponse(
                    None,
                    finish_reason="tool_calls",
                    tool_calls=[ToolCallRequest("x", "local_files", {"path": "same.txt"})],
                )
            if prompt == "bad" or (prompt == "flaky" and self.prompts.count(prompt) == 1):
                raise ValueError("private error")
            return LLMResponse(
                "draft " + prompt, usage=LLMUsage.reported(input_tokens=6, output_tokens=4)
            )
        finally:
            self.active -= 1

    @property
    def prompts(self):
        return [call["messages"][-1]["content"] for call in self.calls]


@pytest.fixture
async def desktop(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLIE_HOME", str(tmp_path))
    db = CollieDB(tmp_path / "collie.db")
    db.set_setting("provider.name", "custom")
    db.set_setting("provider.api_base", "http://127.0.0.1:1/v1")
    db.set_setting("provider.model", "synthetic")
    db.upsert_provider("custom", name="Test", auth_type="api_key", is_default=True)
    runtime = CollieRuntime(port=0, db=db)
    model = Model()
    runtime.loop = runtime._build_loop()
    snapshot = LLMRuntime.capture(model, "synthetic", context_window_tokens=32000)
    monkeypatch.setattr(runtime.loop, "llm_runtime", lambda: snapshot)
    events = []

    async def publish(event):
        events.append(event)

    ipc = runtime.ipc
    monkeypatch.setattr(ipc, "broadcast", publish)
    monkeypatch.setattr(ipc, "_send", AsyncMock())
    cid = db.create_conversation(title="Synthetic")["id"]

    async def submit(content, **extra):
        await ipc._cmd_chat(None, {"conversation_id": cid, "content": content, **extra})
        return ipc._chat_tasks.get(cid)

    try:
        yield SimpleNamespace(
            ipc=ipc, model=model, events=events, submit=submit, cid=cid, runtime=runtime
        )
    finally:
        await ipc.stop()
        await runtime.loop.aclose()
        db.close()


async def test_join_overlap_progress_isolation_and_budget(desktop):
    d = desktop
    turn = await d.submit("/parallel one | two | three | four")
    await asyncio.wait_for(d.model.overlap.wait(), 5)
    assert d.model.active == 3
    assert d.model.prompts == ["one", "two", "three"]
    d.model.release.set()
    await asyncio.wait_for(turn, 5)
    assert d.runtime.db.usage_this_month() == {"messages": 1, "tokens": 50}
    assert d.model.peak == 3
    assert len(d.model.calls) == 5
    for call in d.model.calls[:-1]:
        assert [t["function"]["name"] for t in call["tools"]] == ["calculate"]
        assert len(call["messages"]) == 2
    assert [c["max_tokens"] for c in d.model.calls] == [1024] * 4 + [2048]
    assert [item["number"] for item in json.loads(d.model.prompts[-1])] == [1, 2, 3, 4]
    phrases = [e["phrase"] for e in d.events if e["type"] == "thinking"]
    assert any("Task 1: working" in p and "Task 4: queued" in p for p in phrases)
    assert any("Task 4: done" in p for p in phrases)
    assert phrases[-1] and all(
        e["conversation_id"] == d.cid for e in d.events if e["type"] == "thinking"
    )
    assert [
        e["message"]["content"]
        for e in d.events
        if e["type"] == "message" and e["message"]["role"] == "assistant"
    ] == ["combined"]
    session = await d.runtime.loop.sessions.state.get(d.runtime._desktop_session_key(d.cid))
    assert [m["role"] for m in session.messages] == ["user", "assistant"]


@pytest.mark.parametrize("stop", ["button", "shutdown"])
async def test_cancellation_drains_workers_and_queue(desktop, stop):
    d = desktop
    turn = await d.submit("/parallel one | two | three | four")
    await asyncio.wait_for(d.model.overlap.wait(), 5)
    if stop == "button":
        await d.ipc._cmd_stop(None, {"conversation_id": d.cid})
    else:
        await d.ipc.stop()
    await asyncio.gather(turn, return_exceptions=True)
    assert d.model.active == 0
    assert len(d.model.calls) == 3
    assert not d.ipc._chat_tasks
    assert not d.runtime._parallel_slots.locked()


async def test_partial_retry_and_failed_synthesis(desktop):
    d = desktop
    d.model.release.set()
    d.model.fail_merge = True
    await (await d.submit("/parallel ok | bad | flaky"))
    assert Counter(d.model.prompts[:-1]) == {"ok": 1, "bad": 2, "flaky": 2}
    (answer,) = [
        e["message"]["content"]
        for e in d.events
        if e["type"] == "message" and e["message"]["role"] == "assistant"
    ]
    assert "Partial result" in answer and "draft ok" in answer and "draft flaky" in answer
    assert "private error" not in answer
    assert any("Task 2: retrying" in e.get("phrase", "") for e in d.events)


async def test_conflicting_writes_have_no_tool_or_approval_authority(desktop, monkeypatch):
    d = desktop
    d.model.release.set()
    write = AsyncMock()
    monkeypatch.setattr(d.runtime.loop.tools.get("local_files"), "execute", write)
    await (await d.submit("/parallel write A | write B"))
    write.assert_not_awaited()
    assert not any(e["type"] == "approval_requested" for e in d.events)
    assert len(d.model.calls) <= 4
    assert any("couldn't complete" in e.get("message", {}).get("content", "") for e in d.events)


async def test_running_specialist_excludes_batch(desktop, monkeypatch):
    d = desktop
    monkeypatch.setattr(
        d.runtime.loop.collie_children, "get_running_count_by_session", lambda key: 1
    )
    await (await d.submit("/parallel one | two"))
    assert not d.model.calls
    assert any("specialist finish" in e.get("message", {}).get("content", "") for e in d.events)


async def test_shared_capacity_and_independent_cancellation(desktop):
    d = desktop
    first = await d.submit("/parallel first | second")
    other = d.runtime.db.create_conversation(title="Other")["id"]
    await d.ipc._cmd_chat(None, {"conversation_id": other, "content": "/parallel A | B | C"})
    second = d.ipc._chat_tasks[other]
    await asyncio.wait_for(d.model.overlap.wait(), 5)
    await d.ipc._cmd_stop(None, {"conversation_id": d.cid})
    await asyncio.gather(first, return_exceptions=True)
    d.model.release.set()
    await asyncio.wait_for(second, 5)
    assert d.model.peak == 3
    assert [
        e["conversation_id"] for e in d.events if e.get("message", {}).get("content") == "combined"
    ] == [other]


async def test_automatic_plan_and_complete_fallback(desktop):
    d = desktop
    long = "a" * 5300 + "LAST"
    d.model.chat_stream_with_retry = AsyncMock(
        side_effect=[
            LLMResponse('["first","second"]'),
            LLMResponse(long),
            LLMResponse("short"),
            ValueError("merge unavailable"),
        ]
    )
    await (await d.submit("/parallel plan a launch"))
    assert any(long in e.get("message", {}).get("content", "") for e in d.events)
    calls = d.model.chat_stream_with_retry.await_args_list
    assert len(calls) == 4
    assert not calls[0].kwargs["tools"] and not calls[-1].kwargs["tools"]
    assert long in calls[-1].kwargs["messages"][-1]["content"]


async def test_invalid_plan_stops_before_workers(desktop):
    d = desktop
    d.model.chat_stream_with_retry = AsyncMock(return_value=LLMResponse('["same", "same"]'))
    await (await d.submit("/parallel make an outline"))
    assert d.model.chat_stream_with_retry.await_count == 2
    assert any("couldn't split" in e.get("message", {}).get("content", "") for e in d.events)


async def test_repaired_plan_keeps_original_goal(desktop):
    d = desktop
    d.model.chat_stream_with_retry = AsyncMock(
        side_effect=[
            LLMResponse("malformed"),
            LLMResponse('["first","second"]'),
            LLMResponse("one"),
            LLMResponse("two"),
            LLMResponse("both"),
        ]
    )
    await (await d.submit("/parallel two lines only"))
    calls = d.model.chat_stream_with_retry.await_args_list
    assert len(calls) == 5
    assert json.loads(calls[-1].kwargs["messages"][1]["content"])["goal"] == "two lines only"


async def test_calculator_round_trip(desktop):
    d = desktop

    async def respond(**kwargs):
        last = kwargs["messages"][-1]
        if last["role"] == "tool":
            assert "42" in last["content"]
            return LLMResponse("calculated 42")
        if last["content"] == "multiply":
            return LLMResponse(
                None,
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCallRequest(
                        "mul", "calculate", {"left": 6, "right": 7, "operation": "multiply"}
                    )
                ],
            )
        return LLMResponse("draft")

    d.model.chat_stream_with_retry = AsyncMock(side_effect=respond)
    await (await d.submit("/parallel multiply | summarize"))
    assert (
        "calculated 42"
        in d.model.chat_stream_with_retry.await_args_list[-1].kwargs["messages"][1]["content"]
    )


async def test_timeout_has_bounded_retries(desktop, monkeypatch):
    d = desktop
    monkeypatch.setattr("collie_core.engine.parallel.ATTEMPT_SECONDS", 0)
    await asyncio.wait_for(await d.submit("/parallel a | b"), 5)
    assert d.model.active == 0
    assert len(d.model.calls) <= 4
    assert any("couldn't complete" in e.get("message", {}).get("content", "") for e in d.events)


async def test_invalid_input_and_ordinary_turn(desktop, monkeypatch):
    d = desktop
    direct = AsyncMock(return_value=SimpleNamespace(content="ordinary"))
    monkeypatch.setattr(d.runtime.loop, "process_direct", direct)
    for args in ("", "one || two", "1|2|3|4|5", "x" * 6000 + "|y"):
        assert await d.submit("/parallel " + args) is None
    assert await d.submit("/parallel one | two", attachments=[{}]) is None
    direct.assert_not_awaited()
    await (await d.submit("one | two"))
    direct.assert_awaited_once()
    assert not d.model.calls
