"""Candidate-only assembly for the isolated upstream compatibility test.

Do not enable for user profiles. Production still needs Collie's authorization,
provider, privacy and session adapters. Tool discovery can construct objects
even when registration is suppressed, so only use a clean probe environment.
"""

from pathlib import Path

from nanobot.agent.context import ContextBuilder
from nanobot.agent.loop import AgentLoop
from nanobot.agent.tools.base import Tool
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.config.schema import Config
from nanobot.providers.base import LLMProvider


class CandidateRegistry(ToolRegistry):
    """Only the explicitly supplied instances may be exposed to the model."""

    def __init__(self, approved: tuple[Tool, ...]):
        super().__init__()
        self.suppressed: set[str] = set()
        for tool in approved:
            if self.get(tool.name) is not None:
                raise ValueError("Duplicate candidate tool")
            super().register(tool)

    def register(self, tool: Tool) -> None:
        # Ignore discovery, including a plugin with the same name as our tool.
        self.suppressed.add(tool.name)


async def build_candidate_loop(
    root: Path, provider: LLMProvider, approved: tuple[Tool, ...]
) -> AgentLoop:
    workspace = root / "workspace"
    workspace.mkdir(exist_ok=True)
    config = Config.for_new_profile()
    config.bind_source_path(root / "config.json")
    config.agents.defaults.workspace = str(workspace)
    config.agents.defaults.model = provider.get_default_model()
    registry = CandidateRegistry(approved)
    loop = AgentLoop.from_config(
        config,
        context_builder=ContextBuilder(workspace),
        tool_registry=registry,
        provider=provider,
    )
    if (
        loop.tools is not registry
        or set(registry.tool_names) != {tool.name for tool in approved}
        or any(registry.get(tool.name) is not tool for tool in approved)
    ):
        await loop.aclose()
        raise RuntimeError("Upstream changed the candidate tool registry")
    return loop
