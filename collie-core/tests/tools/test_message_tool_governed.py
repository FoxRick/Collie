"""Verify messenger sends at the same approval boundary as desktop tools."""

from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

if find_spec("nanobot.agent.tools.execution") is None:
    pytest.skip("Upstream dispatch only", allow_module_level=True)

from nanobot.agent.hook import AgentHookContext, AgentTurnHookContext
from nanobot.agent.tools.context import RequestContext, request_context
from nanobot.agent.tools.execution import execute_tool_calls
from nanobot.providers.base import ToolCallRequest

from collie_core.db import CollieDB
from collie_core.engine.file_access import file_access_turn
from collie_core.engine.governance import GovernedRegistry, governance_hook
from collie_core.engine.message_tool import build_message_tools
from collie_core.permissions import ApprovalBroker, PermissionEvaluator
from collie_core.permissions.store import PermissionStore


@pytest.fixture
def host(tmp_path, monkeypatch):
    db = CollieDB(tmp_path / "test.db")
    manager = SimpleNamespace(
        channels={"telegram": object()}, is_running=lambda name: True, _deliver_one=AsyncMock()
    )
    loop = SimpleNamespace(workspace=tmp_path, bus=AsyncMock(), collie_messengers=manager)
    state = SimpleNamespace(
        recipients=["77"],
        prompts=[],
        resolution="allow_once",
        on_prompt=lambda: None,
        loop=loop,
        manager=manager,
        project=tmp_path,
        session_key="collie:chat",
        mode="execute",
    )
    monkeypatch.setattr(
        "collie_core.engine.message_tool.paired_senders", lambda name: state.recipients
    )

    async def respond(event):
        if event["type"] == "approval_requested":
            state.prompts.append(event["approval"])
            state.on_prompt()
            await broker.resolve(event["approval"]["id"], state.resolution)

    broker = ApprovalBroker(
        db, PermissionEvaluator(PermissionStore(db)), respond, timeout_seconds=0.3
    )
    state.registry = GovernedRegistry(build_message_tools(loop, None), broker)
    try:
        yield state
    finally:
        db.close()


async def dispatch(host, channel="telegram", chat_id="77", **extra):
    results = []

    async def record(batch):
        results.extend(batch)

    request = RequestContext(
        "collie",
        "chat",
        session_key=host.session_key,
        attributes={
            "permission_context": {
                "origin": "chat",
                "execution_mode": host.mode,
                "approve_all_for_run": True,
                "run_id": "run",
                "conversation_id": "chat",
            }
        },
        metadata={"sensitive": "private"},
    )
    params = {"content": "confidential draft", "channel": channel, "chat_id": chat_id, **extra}
    call = ToolCallRequest("c1", "message", params)
    with request_context(request), file_access_turn("chat", project_path=host.project):
        await execute_tool_calls(
            host.registry,
            [call],
            concurrent=True,
            external_lookup_counts={},
            workspace_violation_counts={},
            hook=governance_hook(AgentTurnHookContext()),
            context=AgentHookContext(1, []),
            on_settled=record,
        )
    return results[0].event["status"]


async def test_fresh_approval_and_delivery(host):
    assert await dispatch(host) != "error"
    host.resolution = "reject"
    assert await dispatch(host) == "error"
    assert len(host.prompts) == 2
    assert host.prompts[0]["action"] == "message.send"
    assert host.prompts[0]["resource"] == "telegram:77"
    assert "confidential draft" not in str(host.prompts)
    host.manager._deliver_one.assert_awaited_once()
    channel, _, msg = host.manager._deliver_one.await_args.args
    assert (channel, msg.chat_id, msg.metadata) == ("telegram", "77", {})
    assert msg.content == "confidential draft"
    host.loop.bus.publish_outbound.assert_not_called()


async def test_no_send_for_unsupported_targets_plan_mode_or_raw_call(host):
    assert await dispatch(host, chat_id="123") == "error"
    assert await dispatch(host, channel="collie", chat_id="different") == "error"
    assert await dispatch(host, channel="slack") == "error"
    assert await dispatch(host, media=["https://example.com/picture.png"]) == "error"
    assert await dispatch(host, media=["../outside.txt"]) == "error"
    host.mode = "plan"
    assert await dispatch(host) == "error"
    assert (await host.registry.get("message").execute(content="test")).is_error
    assert not host.prompts
    host.manager._deliver_one.assert_not_called()
    host.loop.bus.publish_outbound.assert_not_called()


@pytest.mark.parametrize("key", ["ghost:private", "shared-private:private"])
async def test_no_send_from_nonpersistent_sessions(host, key):
    host.session_key = key
    assert await dispatch(host) == "error"
    assert not host.prompts
    host.manager._deliver_one.assert_not_called()


async def test_delivery_rechecks_pair_and_connection(host):
    host.on_prompt = host.recipients.clear
    assert await dispatch(host) == "error"
    host.recipients.append("77")
    host.on_prompt = lambda: host.manager.channels.update(telegram=object())
    assert await dispatch(host) == "error"
    assert len(host.prompts) == 2
    host.manager._deliver_one.assert_not_called()


async def test_local_chat_delivery_stays_local(host):
    assert await dispatch(host, "collie", "chat") != "error"
    assert len(host.prompts) == 1
    host.manager._deliver_one.assert_not_called()
    host.loop.bus.publish_outbound.assert_awaited_once()
    assert host.loop.bus.publish_outbound.await_args.args[0].chat_id == "chat"


async def test_send_reviewed_bytes_only(host):
    source = host.project / "attachment.txt"
    source.write_bytes(b"one")
    host.on_prompt = lambda: source.write_bytes(b"two")
    assert await dispatch(host, media=[source.name]) == "error"
    host.manager._deliver_one.assert_not_called()
    host.on_prompt = lambda: None
    copies = []

    async def capture(channel, recipient, msg):
        copies.append(Path(msg.media[0]))
        assert copies[0] != source
        assert copies[0].read_bytes() == b"two"

    host.manager._deliver_one.side_effect = capture
    assert await dispatch(host, media=[source.name]) != "error"
    assert len(copies) == 1 and not copies[0].exists()
    assert source.read_bytes() == b"two"
