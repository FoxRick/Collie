"""Assemble Collie's desktop runtime against the installed nanobot distribution."""

from __future__ import annotations

import asyncio

from nanobot.agent.loop import AgentLoop
from nanobot.bus.events import InboundMessage

from .children import install_children
from .governance import GovernedRegistry, governance_hook
from .guidance import DesktopContextBuilder, current_model_context
from .image_tool import build_image_tools
from .message_tool import build_message_tools
from .privacy import install_computer_privacy
from .prompt_hashes import bind_loop_prompt_hashes
from .scheduled_tools import bind_goal_input, build_scheduled_tools, install_desktop_goals
from .tool_loader import load_collie_tools
from .web_tools import build_web_tools


class DesktopLoop(AgentLoop):
    """Host control of direct turns, which bypass the upstream bus worker."""

    def __init__(self, **kwargs):
        from .lifecycle import DesktopAdmission

        super().__init__(**kwargs)
        self._desktop_turns = {}
        self.desktop_admission = DesktopAdmission()

    async def _process_message(self, msg, *args, **kwargs):
        msg = bind_goal_input(msg, kwargs)
        key = kwargs.get("session_key")
        if not key or kwargs.get("pending_queue") is not None or key.startswith("ghost:"):
            return await super()._process_message(msg, *args, **kwargs)
        # Upstream holds a per-key dispatch lock across this call.
        from .lifecycle import SteeringWindow

        window = SteeringWindow() if not kwargs.get("ephemeral") else None
        if window is not None:
            kwargs["hooks"] = [window, *(kwargs.get("hooks") or [])]
        self._desktop_turns[key] = (asyncio.current_task(), window)
        try:
            kwargs["pending_queue"] = window.queue if window else None
            return await super()._process_message(msg, *args, **kwargs)
        finally:
            self._desktop_turns.pop(key, None)

    def session_busy(self, key):
        return bool(
            self.desktop_admission.tasks(key)
            or key in self._desktop_turns
            or any(not task.done() for task in self._active_tasks.get(key, ()))
        )

    async def steer_session(self, key, content, *, channel, chat_id):
        turn = self._desktop_turns.get(key)
        if not turn or turn[0].cancelling():
            return False
        window = turn[1]
        if not window or not window.accepting or window.queue.full():
            return False
        window.queue.put_nowait(
            InboundMessage(
                channel=channel,
                chat_id=chat_id,
                sender_id="user",
                content=content,
                session_key_override=key,
            )
        )
        return True

    async def cancel_session(self, key):
        count = 0
        turn = self._desktop_turns.get(key)
        tasks = self.desktop_admission.tasks(key)
        if turn:
            tasks.add(turn[0])
        tasks.discard(asyncio.current_task())
        for task in tasks:
            if not task.cancelling():
                count += int(task.cancel())
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        count += await self.collie_children.cancel_by_session(key)
        if key in self._active_tasks:
            count += await self._cancel_active_tasks(key)
        return count

    async def cancel_all_sessions(self):
        keys = set(self._desktop_turns) | set(self._active_tasks)
        keys.update(self.desktop_admission.keys())
        keys.update(self.collie_children.get_running_sessions())
        cancelled = 0
        for key in sorted(keys):
            cancelled += await self.cancel_session(key)
        return cancelled


def build_desktop_loop(
    *,
    config,
    bus,
    workspace,
    session_manager,
    provider_override,
    authorizer,
    skills,
    telemetry_hook,
):
    """Start with no registered tools. Install only governed host instances."""
    context = DesktopContextBuilder(workspace)
    context.skills = skills.loader()
    registry = GovernedRegistry((), authorizer)
    hooks = [telemetry_hook, skills.turn_hook, governance_hook]
    loop = DesktopLoop.from_config(
        config,
        builtin_assembly=install_desktop_goals,
        bus=bus,
        provider=provider_override,
        context_builder=context,
        tool_registry=registry,
        session_manager=session_manager,
        hook_factories=hooks,
    )
    if loop.tools is not registry or registry.tool_names:
        raise RuntimeError("Unexpected engine tool registrations")
    install_computer_privacy(loop)
    loop.register_runtime_context_provider(current_model_context)

    def child_tools(_execution):
        allowed = tuple(
            tool
            for tool in approved
            if tool.name
            not in {
                "call_subagent",
                "subagent",
                "start_new_chat",
                "computer",
                "native_control",
                "message",
                "cron",
                "get_goal",
                "create_goal",
                "update_goal",
                "image_gen",
                "generate_image",
            }
        )
        return GovernedRegistry(allowed, authorizer, child=True)

    children = install_children(
        loop,
        workspace=workspace,
        settings=config.agents.defaults,
        hook_factories=hooks,
        tool_factory=child_tools,
    )
    raw = load_collie_tools(loop, children=children)
    approved = tuple(raw.get(name) for name in raw.tool_names)
    approved += (
        *build_web_tools(loop, config),
        *build_message_tools(loop, config),
        *build_image_tools(loop, config),
        *build_scheduled_tools(loop, config),
    )
    registry.replace_approved(approved)
    bind_loop_prompt_hashes(loop, config)

    def activate_skills(disabled):
        context.skills.disabled_skills = set(disabled)

    skills.on_activate = activate_skills
    return loop
