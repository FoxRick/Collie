"""Engine adapters for review-only maintenance and Collie skill discovery."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nanobot.agent.hook import AgentHook, AgentTurnHookContext, CompositeHook
from nanobot.agent.skills import BUILTIN_SKILLS_DIR as BUILTIN_SKILLS_DIR
from nanobot.agent.skills import SkillsLoader as BaseSkillsLoader
from nanobot.agent.tools.registry import ToolRegistry


class SkillsLoader(BaseSkillsLoader):
    """Only allow sources managed by the desktop, including inside project snapshots."""

    def _sources(self):
        return (s for s in super()._sources() if s.key in {"workspace", "builtin"})

    def _skill_aliases(self) -> dict[str, str]:
        return {}


def skill_boundary_hook(finish: Any) -> AgentHook:
    class SkillBoundaryHook(AgentHook):
        async def on_finally(self, context: Any) -> None:
            finish()

    return SkillBoundaryHook()


def pending_history(loop: Any) -> list[dict[str, Any]]:
    store = loop.context.memory
    return store.read_unprocessed_history(store.get_last_dream_cursor())


def advance_history(loop: Any, cursor: int) -> None:
    loop.context.memory.set_last_dream_cursor(cursor)


def dream_key() -> str:
    from nanobot.agent.memory import MemoryStore

    return MemoryStore.dream_session_key()


def review_hook(loop: Any, session_key: str) -> AgentHook | None:
    factories = (
        getattr(loop, "_hook_factories", None)
        or getattr(loop.subagents, "hook_factories", ())
        or ()
    )
    context = AgentTurnHookContext(
        workspace=Path(loop.workspace or "."),
        channel="collie",
        chat_id="dream",
        session_key=session_key,
        metadata={"turn_kind": "automation"},
    )
    hooks = [hook for factory in factories if (hook := factory(context)) is not None]
    return CompositeHook(hooks) if hooks else None


async def _deny_compaction(*args: Any, **kwargs: Any) -> None:
    # Reviews must never create new history or schedule a summarization call.
    raise ValueError("Maintenance input exceeds the single-turn budget")


async def review_turn(
    loop: Any,
    workspace: Path,
    session_key: str,
    system: str,
    prompt: str,
    *,
    hook: AgentHook | None = None,
) -> Any:
    from nanobot.agent.runner import AgentRunSpec

    # The wheel removed execution_posture. Neither engine gets any tool,
    # session writer, continuation or extra finalization round.
    options = (
        {"execution_posture": "read_only"}
        if hasattr(AgentRunSpec, "execution_posture")
        else {"consolidate_history": _deny_compaction}
    )
    spec = AgentRunSpec(
        initial_messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        tools=ToolRegistry(),
        runtime=loop.llm_runtime(),
        max_iterations=1,
        max_tool_result_chars=4000,
        finalize_on_max_iterations=False,
        hook=hook,
        session_key=session_key,
        workspace=workspace,
        **options,
    )
    runner = getattr(loop, "runner", None) or loop.subagents.runner
    return await runner.run(spec)


async def prune_dream_sessions(loop: Any, workspace: Path) -> None:
    from nanobot.agent.memory import MemoryStore

    if hasattr(MemoryStore, "prune_dream_sessions"):
        MemoryStore.prune_dream_sessions(workspace / "sessions", keep=10)
    else:
        await loop.sessions.state.prune_dream_sessions(keep=10)
