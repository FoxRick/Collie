"""Check Collie's explicit ownership of upstream cron and sustained goals."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from nanobot.agent.tools.context import RequestContext, request_context
from nanobot.bus.events import InboundMessage
from nanobot.cron.service import CronService
from nanobot.session.manager import SessionManager

from collie_core.engine.scheduled_tools import (
    bind_goal_input,
    build_scheduled_tools,
    install_desktop_goals,
)
from collie_core.permissions.evaluator import PermissionEvaluator
from collie_core.permissions.models import Effect, ExecutionContext


def _options():
    return {
        "attributes": {
            "permission_context": {
                "origin": "chat",
                "conversation_id": "one",
                "execution_mode": "execute",
            },
            "message_metadata": {"goal_requested": True, "original_command": "/goal"},
        },
        "session_key": "collie:one",
    }


def _message():
    return InboundMessage(channel="collie", sender_id="user", chat_id="one", content="Check work")


def test_no_implicit_schedule_or_goal_owner(tmp_path):
    sessions = SessionManager(tmp_path / "workspace", sessions_root=tmp_path / "sessions")
    loop = SimpleNamespace(sessions=sessions)
    assert build_scheduled_tools(loop, None) == ()
    loop.cron_service = CronService(tmp_path / "cron" / "jobs.json")
    config = SimpleNamespace(
        agents=SimpleNamespace(defaults=SimpleNamespace(timezone="Asia/Tokyo"))
    )
    (first,) = build_scheduled_tools(loop, config)
    (second,) = build_scheduled_tools(loop, config)
    assert first.name == second.name == "cron"
    assert "Asia/Tokyo" in first.description
    assert first._cron is second._cron is loop.cron_service
    assert not (tmp_path / "cron" / "jobs.json").exists()


@pytest.mark.parametrize("invalid", ["routine", "plan", "temporary", "other", "command", "missing"])
def test_untrusted_goal_markers_never_start_work(invalid):
    options = _options()
    permission = options["attributes"]["permission_context"]
    if invalid == "routine":
        permission["origin"] = "routine"
    elif invalid == "plan":
        permission["execution_mode"] = "plan"
    elif invalid == "temporary":
        options["ephemeral"] = True
    elif invalid == "other":
        options["session_key"] = "collie:another"
    elif invalid == "command":
        options["attributes"]["message_metadata"]["original_command"] = "/not-a-goal"
    else:
        options = {}
    message = replace(
        _message(), metadata={"goal_requested": True, "original_command": "/goal", "other": 1}
    )
    assert bind_goal_input(message, options).metadata == {"other": 1}


async def test_explicit_goal_lifecycle_uses_upstream_generation_and_permission(tmp_path):
    sessions = SessionManager(tmp_path / "workspace", sessions_root=tmp_path / "sessions")
    policy = install_desktop_goals(sessions, None, None, None)
    loop = SimpleNamespace(execution_policy=policy, sessions=sessions, bus=None)
    tools = {tool.name: tool for tool in build_scheduled_tools(loop, None)}
    assert set(tools) == {"create_goal", "get_goal", "update_goal"}
    create, get, update = tools["create_goal"], tools["get_goal"], tools["update_goal"]
    request = create.permission_request({"objective": "Check work"})
    assert request.action == "goal.create" and request.approval_free and request.reversible
    assert PermissionEvaluator().evaluate(ExecutionContext(), request).effect == Effect.ALLOW
    assert update.permission_request({"action": "replace"}).action == "goal.replace"
    with pytest.raises(ValueError, match="Unsupported"):
        update.permission_request({"action": "unexpected"})

    try:
        session = await sessions.state.get_header("collie:one")
        context = RequestContext(
            channel="collie",
            chat_id="one",
            session_key=session.key,
            session_generation=session.generation,
        )
        with (
            request_context(context),
            policy.scope(session.key, session.generation, persistent=True) as scope,
        ):
            scope.consume_inputs([_message()])
            assert (await create.execute(objective="ordinary")).is_error
            assert json.loads(await get.execute())["status"] == "none"
            scope.consume_inputs([bind_goal_input(_message(), _options())])
            await create.execute(objective="Check work")
            assert json.loads(await get.execute())["objective"] == "Check work"
            assert "Check work" in await scope.continuation_prompt()
            await update.execute(action="complete")
            assert json.loads(await get.execute())["status"] == "completed"
            assert await scope.continuation_prompt() is None
            assert (await create.execute(objective="second")).is_error
        with request_context(replace(context, session_generation="stale")):
            assert (await get.execute()).is_error
        with request_context(replace(context, persist_session=False)):
            assert (await get.execute()).is_error
    finally:
        await sessions.state.aclose()
