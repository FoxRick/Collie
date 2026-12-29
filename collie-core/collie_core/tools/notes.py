"""Notes tool: Apple Notes / Notion / Obsidian via MCP (F026).

When no notes service is connected, this tool nudges the user toward
Connections. Once connected, it points the model at the service's
registered MCP tools (``mcp_notion_*`` / ``mcp_apple_notes_*``).
"""

from __future__ import annotations

from typing import Any

from collie_core.engine.tool_api import Tool, tool_parameters
from collie_core.permissions.models import PermissionRequest, Risk
from collie_core.tools.services_bridge import connected_service_id, mcp_tools_hint

__all__ = ["NotesTool"]

_NOTES_SERVICES = ("notion", "apple-notes")


@tool_parameters(
    {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["create", "search", "list_recent"],
                "description": "create a note, search notes, or list recent ones.",
            },
            "title": {
                "type": "string",
                "description": "For action=create: the note's title.",
            },
            "content": {
                "type": "string",
                "description": "For action=create: the note's content.",
            },
            "query": {
                "type": "string",
                "description": "For action=search: what to look for.",
            },
        },
        "required": ["action"],
    }
)
class NotesTool(Tool):
    """Manage notes (Apple Notes / Notion / Obsidian via MCP)."""

    @property
    def name(self) -> str:
        return "notes"

    @property
    def description(self) -> str:
        return "Create, search or list notes with a connected notes app."

    @property
    def read_only(self) -> bool:
        return False

    def permission_request(self, params: dict[str, Any]) -> PermissionRequest:
        action = str(params.get("action") or "").strip().lower()
        return PermissionRequest(
            action=f"notes.{action or 'manage'}",
            resource="local-notes",
            risk=Risk.LOCAL_WRITE,
            summary="Manage your notes",
            reversible=True,
            approval_free=True,
            approve_for_me=True,
        )

    @classmethod
    def enabled(cls, ctx: Any) -> bool:
        return True

    @classmethod
    def create(cls, ctx: Any) -> NotesTool:
        return cls()

    async def execute(self, **kwargs: Any) -> Any:
        action = str(kwargs.get("action") or "").strip().lower()

        connected = connected_service_id(*_NOTES_SERVICES)
        if connected is not None:
            task = {
                "create": "create the note",
                "search": "search the notes",
                "list_recent": "list recent notes",
            }.get(action, "work with notes")
            return mcp_tools_hint(connected, task)

        if action == "create":
            title = str(kwargs.get("title") or "Untitled")
            return (
                f"I couldn’t save ‘{title}’. I can draft the note here for you to copy. "
                "Check **Connections** in the sidebar to see what’s available."
            )

        if action == "search":
            query = str(kwargs.get("query") or "")
            friendly = f' for "{query}"' if query else ""
            return (
                f"I can’t search your notes. Try searching{friendly} in your notes app. "
                "Check **Connections** in the sidebar to see what’s available."
            )

        if action == "list_recent":
            return (
                "I can’t see your recent notes. Paste a note here and I can summarize it. "
                "Check **Connections** in the sidebar to see what’s available."
            )

        return self.error(
            f"Not sure what to do with action '{action}'. Try create, search, or list_recent."
        )
