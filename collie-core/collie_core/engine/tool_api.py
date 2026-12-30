"""Engine types and request bindings used by Collie-owned tools.

Keep the engine's tool identity and context variables intact. Both discovery
and per-turn scope checks depend on using the running engine's objects.
"""

from nanobot.agent.tools.base import Tool, ToolResult, tool_parameters
from nanobot.agent.tools.context import current_request_context
from nanobot.config.paths import get_media_dir
from nanobot.runtime_context import RuntimeContextBlock
from nanobot.security.workspace_access import current_tool_workspace, current_workspace_scope
from nanobot.security.workspace_policy import WorkspaceBoundaryError, is_path_within

__all__ = [
    "RuntimeContextBlock",
    "Tool",
    "ToolResult",
    "WorkspaceBoundaryError",
    "current_request_context",
    "current_tool_workspace",
    "current_workspace_scope",
    "get_media_dir",
    "is_path_within",
    "tool_parameters",
]
