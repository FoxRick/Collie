"""Bind the loop's registered tools and generation settings to Collie run records."""

from __future__ import annotations

from typing import TYPE_CHECKING

from collie_core.telemetry.prompt_hashes import bind_prompt_hash_sources

if TYPE_CHECKING:
    from nanobot.agent.loop import AgentLoop
    from nanobot.config.schema import Config


def bind_loop_prompt_hashes(loop: AgentLoop, config: Config) -> None:
    """Call after assembling the host registry and after replacing its tools."""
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
