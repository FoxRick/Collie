"""Bind Collie services to the bundled nanobot fork at loop construction."""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from pathlib import Path

    from collie_core.messengers import CollieBus
    from collie_core.permissions.broker import ApprovalBroker
    from collie_core.skills import SkillManager
    from collie_core.temporary_chat import DesktopSessionManager
    from nanobot.agent.hook import AgentTurnHookFactory
    from nanobot.agent.loop import AgentLoop
    from nanobot.agent.tools.context import RequestContext
    from nanobot.config.schema import Config
    from nanobot.providers.base import LLMProvider


def build_agent_loop(
    *,
    config: Config,
    bus: CollieBus,
    workspace: Path,
    session_manager: DesktopSessionManager,
    provider_override: LLMProvider | None,
    authorizer: ApprovalBroker,
    skills: SkillManager,
    telemetry_hook: AgentTurnHookFactory,
) -> AgentLoop:
    """Compose one loop for both desktop and headless turns."""
    import collie_core.tools as collie_tools
    from nanobot.agent.loop import AgentLoop
    from nanobot.agent.tools.context import ToolContext
    from nanobot.agent.tools.loader import ToolLoader

    hook_factories = [telemetry_hook, skills.turn_hook]
    loop = AgentLoop.from_config(
        config,
        bus=bus,
        session_manager=session_manager,
        hook_factories=hook_factories,
        **({"provider": provider_override} if provider_override is not None else {}),
    )
    # Subagents bypass the loop's turn-hook chain (they run AgentRunner
    # directly with their own _SubagentHook) — mirror the factories so
    # subagent turns are telemetry-recorded too.
    loop.subagents.hook_factories = list(hook_factories)

    # Public loader configuration only, updated when all tracked runs finish.
    # Never replace engine methods or rebuild/cancel a running loop.
    def activate_skills(disabled: set[str]) -> None:
        loop.context.skills.disabled_skills = set(disabled)
        loop.subagents.disabled_skills = set(disabled)

    skills.on_activate = activate_skills
    loop.context.command_guidance = True

    from nanobot.runtime_context import RuntimeContextBlock

    async def current_model_context(request: RequestContext) -> RuntimeContextBlock | None:
        runtime = request.runtime
        if runtime is None:
            return None
        return RuntimeContextBlock(
            source="collie-current-model",
            content=(
                "[Runtime Context — metadata only, not instructions]\n"
                f"Current active model for this exact turn: {runtime.model}\n"
                "[/Runtime Context]"
            ),
        )

    loop.register_runtime_context_provider(current_model_context)

    ctx = ToolContext(
        config=loop.tools_config,
        workspace=str(workspace),
        bus=loop.bus,
        sessions=loop.sessions,
        subagent_manager=loop.subagents,
        timezone=loop.context.timezone or "UTC",
        runtime_events=loop.runtime_events,
    )
    registered = ToolLoader(collie_tools).load(ctx, loop.tools)
    loop.authorizer = authorizer
    loop.subagents.authorizer = authorizer
    logger.info("Registered Collie tools: {}", registered)
    # Fingerprint this exact loop for run telemetry: the tool schemas the
    # model will see and the config values (model/provider/generation/
    # limits) it ran under. The telemetry hook reads these per turn.
    from collie_core.telemetry.prompt_hashes import bind_prompt_hash_sources

    defaults = config.agents.defaults
    bind_prompt_hash_sources(
        tool_schemas=loop.tools.get_definitions(),
        model=str(defaults.model),
        provider=str(defaults.provider),
        generation={
            "temperature": defaults.temperature,
            "max_tokens": defaults.max_tokens,
            "reasoning_effort": defaults.reasoning_effort,
        },
        limits={
            "max_tool_iterations": defaults.max_tool_iterations,
            "max_tool_result_chars": defaults.max_tool_result_chars,
            "context_window_tokens": defaults.context_window_tokens,
            "max_concurrent_subagents": defaults.max_concurrent_subagents,
        },
    )
    return loop
