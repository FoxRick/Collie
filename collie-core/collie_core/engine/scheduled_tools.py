"""Collie authorization for explicitly owned nanobot cron and goal services.

Permission classifications adapted from Collie's nanobot fork (MIT, see LICENSE).
Copyright (c) 2025-present Xubin Ren and the nanobot contributors.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from nanobot.agent.tools.base import Tool, ToolResult
from nanobot.agent.tools.context import current_request_context
from nanobot.agent.tools.cron import CronTool as _UpstreamCron
from nanobot.bus.events import InboundMessage
from nanobot.goal.runtime import GOAL_GENERATION_VOLATILE_KEYS, GoalExecutionPolicy
from nanobot.goal.tools import CreateGoalTool as _UpstreamCreateGoal
from nanobot.goal.tools import UpdateGoalTool as _UpstreamUpdateGoal
from nanobot.session.goal_state import read_goal_state

from collie_core.permissions.models import PermissionRequest, Risk
from collie_core.session_identity import desktop_session_key


class CronTool(_UpstreamCron):
    """Borrow the host's cron service. Never create or start a scheduler here."""

    def permission_request(self, params: dict[str, Any]) -> PermissionRequest:
        action = str(params.get("action") or "").strip().lower()
        job = str(params.get("job_id") or "scheduled job")
        if action == "remove":
            return PermissionRequest(
                action="delete.destructive",
                resource=job,
                risk=Risk.DESTRUCTIVE,
                summary="Delete this scheduled job",
                reversible=False,
                hard_approval=True,
            )
        if action in {"list", "history"}:
            # Keep the existing ask even when automatic local reads are enabled.
            return PermissionRequest(
                action=f"cron.{action}",
                resource="cron" if action == "list" else job,
                risk=Risk.LOCAL_WRITE,
                summary="List scheduled tasks"
                if action == "list"
                else "Read scheduled task history",
                reversible=True,
            )
        summaries = {
            "add": "Schedule a recurring task",
            "update": "Change this scheduled task",
            "enable": "Enable this scheduled task",
            "disable": "Disable this scheduled task",
        }
        # Treat any new operation as consequential until reviewed.
        return PermissionRequest(
            action=f"cron.{action}" if action in summaries else "cron.unknown",
            resource="cron" if action == "add" else job,
            risk=Risk.LOCAL_WRITE,
            summary=summaries.get(action, "Change scheduled tasks"),
            reversible=False,
            hard_approval=True,
        )


def _goal_change(action: str) -> PermissionRequest:
    # These only maintain the current chat's goal. Every tool used to perform
    # the work still requires a separate decision from the approval broker.
    return PermissionRequest(
        action=f"goal.{action}",
        resource="current-conversation",
        risk=Risk.LOCAL_WRITE,
        summary="Set this one-time goal" if action == "create" else "Update this one-time goal",
        reversible=True,
        approval_free=True,
        approve_for_me=True,
    )


class CreateGoalTool(_UpstreamCreateGoal):
    def permission_request(self, params: dict[str, Any]) -> PermissionRequest:
        return _goal_change("create")


class UpdateGoalTool(_UpstreamUpdateGoal):
    def permission_request(self, params: dict[str, Any]) -> PermissionRequest:
        action = params.get("action")
        if action not in ("replace", "complete", "block"):
            raise ValueError("Unsupported goal operation")
        return _goal_change(action)


class GetGoalTool(Tool):
    """Preserve the read-only desktop query removed from upstream."""

    name = "get_goal"
    description = "Read this chat's current sustained-goal status."
    read_only = True

    def __init__(self, sessions):
        self.sessions = sessions

    @property
    def parameters(self):
        return {"type": "object", "properties": {}, "additionalProperties": False}

    async def execute(self) -> str:
        ctx = current_request_context()
        if not ctx or not ctx.persist_session or not ctx.session_key or not ctx.session_generation:
            return ToolResult.error("Goal status requires an active saved chat.")
        session = await self.sessions.state.read_header(ctx.session_key)
        if (
            session is None
            or session.generation != ctx.session_generation
            or not session.policy.persist
        ):
            return ToolResult.error("This chat changed. Reopen it before checking its goal.")
        goal = read_goal_state(session.metadata) or {"status": "none"}
        return json.dumps({**goal, "active": goal.get("status") == "active"}, ensure_ascii=False)


def install_desktop_goals(sessions, bus, tools, commands) -> GoalExecutionPolicy:
    """Use upstream's generation and execution policy with Collie's own commands.

    The stock assembly installs ungoverned tools. Desktop installs the instances
    below via GovernedRegistry after its own permission broker is ready.
    """
    sessions.exclude_generation_metadata(GOAL_GENERATION_VOLATILE_KEYS)
    return GoalExecutionPolicy(sessions.state)


def bind_goal_input(msg: InboundMessage, options: dict[str, Any]) -> InboundMessage:
    """Transfer only the desktop command controller's explicit goal marker."""
    attributes = options.get("attributes") or {}
    permission = attributes.get("permission_context") or {}
    command = attributes.get("message_metadata") or {}
    metadata = dict(msg.metadata)
    metadata.pop("goal_requested", None)
    if metadata.get("original_command") == "/goal":
        metadata.pop("original_command")
    if (
        command.get("goal_requested") is True
        and command.get("original_command") == "/goal"
        and msg.is_user_input
        and msg.sender_id == "user"
        and msg.channel == "collie"
        and not options.get("ephemeral")
        and permission.get("origin") == "chat"
        and permission.get("execution_mode") == "execute"
        and permission.get("conversation_id") == msg.chat_id
        and options.get("session_key") == desktop_session_key(msg.chat_id)
    ):
        metadata.update(goal_requested=True, original_command="/goal")
    return replace(msg, metadata=metadata) if metadata != msg.metadata else msg


def build_scheduled_tools(loop, config) -> tuple[Tool, ...]:
    """Expose only features whose owners were explicitly supplied to the loop."""
    tools: list[Tool] = []
    cron = getattr(loop, "cron_service", None)
    if cron is not None:
        tools.append(CronTool(cron, default_timezone=config.agents.defaults.timezone or "UTC"))
    sessions = getattr(loop, "sessions", None)
    if sessions is not None and isinstance(
        getattr(loop, "execution_policy", None), GoalExecutionPolicy
    ):
        tools.extend(
            (
                CreateGoalTool(sessions, loop.bus),
                GetGoalTool(sessions),
                UpdateGoalTool(sessions, loop.bus),
            )
        )
    return tuple(tools)
