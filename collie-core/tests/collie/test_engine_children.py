"""Exercise host-scoped delegation on both the bundled and upstream runtimes."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from nanobot.agent.runner import AgentRunner, AgentRunResult
from nanobot.agent.tools.base import Tool
from nanobot.agent.tools.context import RequestContext, current_request_context, request_context
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.bus.queue import MessageBus
from nanobot.providers.base import LLMProvider, LLMResponse, ToolCallRequest
from nanobot.utils.llm_runtime import LLMRuntime

from collie_core.cross_session import handoff_tools
from collie_core.engine.children import children_for, install_children
from collie_core.permissions import ApprovalBroker, Effect, PermissionDeniedError

UPSTREAM = hasattr(RequestContext, "session_generation")


def manager(tmp_path, **kwargs):
    loop = SimpleNamespace(bus=MessageBus(), subagents=object(), consolidator=Mock())
    assert children_for(loop) is loop.subagents
    settings = SimpleNamespace(
        max_concurrent_subagents=3, max_tool_iterations=3, max_tool_result_chars=2000
    )
    children = install_children(loop, workspace=tmp_path, settings=settings, **kwargs)
    assert children_for(loop) is children
    return children


async def spawn(children, key="collie:one", *, runtime=None, posture="read_only", **permission):
    permission = {"origin": "chat", "execution_mode": "execute", **permission}
    request = RequestContext(
        channel="collie",
        chat_id="one",
        session_key=key,
        runtime=runtime,
        metadata={"permission_context": permission},
        **({"attributes": {"permission_context": permission}} if UPSTREAM else {}),
    )
    with request_context(request):
        return await children.spawn(
            session_key=key,
            label="Planner",
            task="synthetic",
            origin_channel="collie",
            origin_chat_id="one",
            runtime=runtime,
            execution_posture=posture,
        )


@pytest.mark.asyncio
async def test_parallel_children_keep_constraints_and_dispatch_only_to_owner(tmp_path, monkeypatch):
    observed = []
    pause = asyncio.Event()

    async def run(_runner, spec):
        observed.append(current_request_context().metadata["permission_context"])
        await pause.wait()
        return AgentRunResult(final_content="draft", messages=[], stop_reason="max_iterations")

    monkeypatch.setattr(AgentRunner, "run", run)
    children = manager(tmp_path)
    assert "started" in await spawn(
        children,
        approve_all_for_run=True,
        run_id="privileged",
        plan_id="plan",
        publication_authorized=True,
        routine_id="routine",
        execution_mode="plan",
    )
    assert "started" in await spawn(children)
    assert (await spawn(children, posture="inherit")).is_error
    await asyncio.sleep(0)
    assert children.get_running_count_by_session("collie:one") == 2
    assert len({item["run_id"] for item in observed}) == 2
    first = observed[0]
    assert first["origin"] == "subagent" and first["execution_mode"] == "plan"
    assert first["execution_posture"] == "read_only" and first["routine_id"] == "routine"
    assert first["run_id"] != "privileged" and first["plan_id"] is None
    assert not first["approve_all_for_run"] and not first["publication_authorized"]
    assert await children.cancel_by_session("collie:other") == 0
    pause.set()
    for _ in range(2):
        message = await asyncio.wait_for(children.bus.consume_outbound(), 3)
        assert (
            message.chat_id == "one"
            and "limit" in message.content
            and "draft" not in message.content
        )
    await asyncio.sleep(0)
    assert [row["outcome"] for row in children.get_recent_statuses()] == ["error", "error"]


@pytest.mark.asyncio
async def test_private_denied_and_cancelled_work_never_publishes(tmp_path, monkeypatch):
    async def run(_runner, spec):
        await asyncio.Event().wait()

    monkeypatch.setattr(AgentRunner, "run", run)
    children = manager(tmp_path)
    assert (await spawn(children, key="ghost:one")).is_error
    assert (await spawn(children, key="shared-private:one")).is_error
    assert (await spawn(children, parent_effect=Effect.DENY)).is_error
    assert (await spawn(children, shared_session_id="shared")).is_error
    assert (await spawn(children, origin="subagent")).is_error
    assert children.get_running_count() == 0
    await spawn(children, posture="inherit")
    assert (await spawn(children)).is_error
    assert await children.cancel_by_session("collie:one") == 1
    assert children.get_recent_statuses()[0]["outcome"] == "cancelled"
    await spawn(children)
    await asyncio.sleep(0)
    assert await children.cancel_all() == 1
    assert (await spawn(children)).is_error
    assert children.bus.outbound.empty()


def test_handoff_excludes_recursive_launch_and_preserves_parent():
    registry = ToolRegistry()
    registry.register(SimpleNamespace(name="start_new_chat"))
    view = handoff_tools(registry)
    assert view.get("start_new_chat") is None
    assert registry.get("start_new_chat") is not None
    if UPSTREAM:
        registry.register(SimpleNamespace(name="connector"))
        assert view.get("connector") is not None
        registry.unregister("connector")
        assert view.get("connector") is None
    else:
        assert view


@pytest.mark.skipif(not UPSTREAM, reason="Exercises the upstream tool execution API")
@pytest.mark.asyncio
async def test_specialist_runner_uses_governed_tools_and_denial_stops_effect(tmp_path):
    from collie_core.engine.governance import GovernedRegistry

    effects = []
    approvals = []

    class Marker(Tool):
        name = "marker"
        description = "Synthetic write"

        @property
        def parameters(self):
            return {"type": "object", "properties": {}}

        async def execute(self, **params):
            effects.append("write")
            return "sentinel"

    class Fake(LLMProvider):
        def get_default_model(self):
            return "offline"

        async def chat(self, messages, tools=None, **kwargs):
            if not any(m["role"] == "tool" for m in messages):
                return LLMResponse(
                    content=None,
                    finish_reason="tool_calls",
                    tool_calls=[ToolCallRequest("marker-id", "marker", {})],
                )
            return LLMResponse(content="Done")

    async def authorize(context, *args):
        approvals.append(context)
        if context.execution_posture == "read_only":
            raise PermissionDeniedError("No write")

    broker = Mock(spec=ApprovalBroker)
    broker.authorize = authorize
    children = manager(
        tmp_path, tool_factory=lambda _: GovernedRegistry((Marker(),), broker, child=True)
    )
    runtime = LLMRuntime.capture(
        Fake(provider_name="offline"), "offline", context_window_tokens=128000
    )
    for posture in ("read_only", "inherit"):
        await spawn(children, runtime=runtime, posture=posture, approve_all_for_run=True)
        message = await asyncio.wait_for(children.bus.consume_outbound(), 5)
        await asyncio.sleep(0)
        assert approvals, message.content
        assert approvals[-1].execution_posture == posture
        assert not approvals[-1].approve_all_for_run
        assert approvals[-1].origin == "subagent"
        assert children.get_recent_statuses()[0]["outcome"] == (
            "error" if posture == "read_only" else "ok"
        )
        assert effects == ([] if posture == "read_only" else ["write"])


@pytest.mark.skipif(not UPSTREAM, reason="Exercises the upstream desktop adapter")
@pytest.mark.asyncio
async def test_upstream_desktop_dispatches_specialist_and_routes_result(tmp_path, monkeypatch):
    from collie_core.db import CollieDB
    from collie_core.runtime import CollieRuntime

    monkeypatch.setenv("COLLIE_HOME", str(tmp_path))
    db = CollieDB(tmp_path / "collie.db")
    desktop = CollieRuntime(db=db, port=0)
    delegated = []

    class Provider(LLMProvider):
        def get_default_model(self):
            return "offline"

        async def chat(self, messages, tools=None, **kwargs):
            if "assigned specialist task" in messages[0]["content"]:
                delegated.append([tool["function"]["name"] for tool in tools or []])
                return LLMResponse(content="Synthetic specialist result")
            if any(m["role"] == "tool" for m in messages):
                return LLMResponse(content="Waiting on the specialist")
            return LLMResponse(
                content=None,
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCallRequest(
                        "helper", "call_subagent", {"name": "Probe helper", "task": "Check"}
                    )
                ],
            )

    provider = Provider(provider_name="offline")
    monkeypatch.setattr(desktop, "_provider_override", lambda: provider)
    try:
        desktop.subagents.create("Probe helper", "test", "Check the synthetic task.")
        desktop.loop = desktop._build_loop()
        conv = db.create_conversation("Test")
        reply = await asyncio.wait_for(
            desktop._chat(
                "Ask Probe helper",
                conversation_id=conv["id"],
                on_stream=None,
                on_progress=None,
                execution_mode="execute",
            ),
            8,
        )
        assert reply.content == "Waiting on the specialist"
        async with asyncio.timeout(8):
            # Upstream also emits empty progress frames during the parent turn.
            result = await desktop.loop.bus.consume_outbound()
            while not result.content:
                result = await desktop.loop.bus.consume_outbound()
        assert result.chat_id == conv["id"] and "Synthetic specialist result" in result.content
        assert len(delegated) == 1
        assert not set(delegated[0]).intersection({"subagent", "call_subagent", "start_new_chat"})
    finally:
        await desktop._shutdown_loop()
        desktop.collaboration.close()
        db.close()
