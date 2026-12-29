"""Construct only Collie's tools, before the host wraps them for execution."""

from __future__ import annotations

import pkgutil
from importlib import import_module
from inspect import isabstract
from typing import TYPE_CHECKING

from nanobot.agent.tools.base import Tool
from nanobot.agent.tools.context import ToolContext
from nanobot.agent.tools.registry import ToolRegistry

from collie_core import tools

if TYPE_CHECKING:
    from nanobot.agent.loop import AgentLoop


def _collie_classes() -> list[type[Tool]]:
    # ToolLoader.load also scans nanobot.tools entry points. Only scan the
    # packaged host modules here, and propagate errors instead of silently
    # dropping a feature when an engine upgrade breaks one of its imports.
    found: set[type[Tool]] = set()
    for info in pkgutil.iter_modules(tools.__path__):
        if info.name.startswith("_"):
            continue
        module = import_module(f"{tools.__name__}.{info.name}")
        for name, candidate in vars(module).items():
            if (
                not name.startswith("_")
                and isinstance(candidate, type)
                and candidate.__module__ == module.__name__
                and issubclass(candidate, Tool)
                and not isabstract(candidate)
                and getattr(candidate, "_plugin_discoverable", True)
                and "core" in getattr(candidate, "_scopes", {"core"})
            ):
                found.add(candidate)
    return sorted(found, key=lambda cls: (cls.__name__, cls.__module__))


def load_collie_tools(loop: AgentLoop, *, children: object | None = None) -> ToolRegistry:
    """Return a fresh, ungoverned registry. Only publish governed wrappers.

    No child manager means no delegation. The engine default child registry
    is outside Collie's authorization boundary.
    """
    context = ToolContext(
        config=loop.tools_config,
        workspace=str(loop.workspace),
        bus=loop.bus,
        sessions=loop.sessions,
        subagent_manager=children,
        timezone=loop.context.timezone or "UTC",
    )
    registry = ToolRegistry()
    for cls in _collie_classes():
        if not cls.enabled(context):
            continue
        tool = cls.create(context)
        if not isinstance(tool, cls):
            raise TypeError(f"Unexpected factory result for {cls.__name__}")
        if registry.has(tool.name):
            raise ValueError(f"Duplicate Collie tool: {tool.name}")
        registry.register(tool)
    return registry
