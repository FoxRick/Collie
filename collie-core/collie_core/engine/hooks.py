"""Normalize the engine's run hook contracts at the Collie boundary."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from nanobot.agent.hook import (
    AgentHook,
    AgentHookContext,
    AgentRunHookContext,
    AgentTurnHookContext,
    AgentTurnHookFactory,
)
from nanobot.providers.base import ToolCallRequest

__all__ = [
    "HAS_MODEL_REQUEST_HOOK",
    "AgentHook",
    "AgentHookContext",
    "AgentRunHookContext",
    "AgentTurnHookContext",
    "AgentTurnHookFactory",
    "ToolCallRequest",
    "TurnUsage",
]

HAS_MODEL_REQUEST_HOOK = hasattr(AgentHook, "before_model_request")


@dataclass(frozen=True)
class TurnUsage:
    inputs: int
    outputs: int
    reported: int
    estimated: int

    @classmethod
    def read(cls, usage: Any) -> TurnUsage:
        """Read the fork's counters or upstream LLMUsage, keeping estimates separate."""
        if isinstance(usage, Mapping):
            return cls(
                usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0),
                usage.get("provider_tokens", 0),
                usage.get("estimated_tokens", 0),
            )
        if usage is None:
            return cls(0, 0, 0, 0)
        return cls(
            usage.input_tokens, usage.output_tokens, usage.reported_tokens, usage.estimated_tokens
        )
