"""Calendar tool: Google/Apple Calendar via MCP (F021).

When no calendar service is connected, this tool nudges the user toward
Connections. Once connected, it points the model at the service's
registered MCP tools (``mcp_google_calendar_*``).
"""

from __future__ import annotations

from typing import Any

from collie_core.engine.tool_api import Tool, tool_parameters
from collie_core.permissions.models import PermissionRequest, Risk
from collie_core.tools.services_bridge import connected_service_id, mcp_tools_hint

__all__ = ["CalendarTool"]

_CALENDAR_SERVICES = ("google-calendar", "outlook")


@tool_parameters(
    {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "create", "find_free"],
                "description": "list events, create a new event, or find free time slots.",
            },
            "date_range": {
                "type": "string",
                "description": "Date range like 'today', 'this week', or '2026-07-18..2026-07-25'.",
            },
            "title": {
                "type": "string",
                "description": "For action=create: the event title.",
            },
            "start": {
                "type": "string",
                "description": "For action=create: ISO start datetime.",
            },
            "end": {
                "type": "string",
                "description": "For action=create: ISO end datetime.",
            },
            "duration_minutes": {
                "type": "integer",
                "description": "For action=find_free: minimum slot in minutes (default 30).",
            },
        },
        "required": ["action"],
    }
)
class CalendarTool(Tool):
    """Manage calendar events (GCal / Apple Calendar via MCP)."""

    @property
    def name(self) -> str:
        return "calendar"

    @property
    def description(self) -> str:
        return "Check events, create events or find free time with a connected calendar."

    @property
    def read_only(self) -> bool:
        return False

    def permission_request(self, params: dict[str, Any]) -> PermissionRequest:
        action = str(params.get("action") or "").strip().lower()
        if action in {"list", "find_free"}:
            return PermissionRequest(
                action=f"calendar.{action}",
                resource="calendar",
                risk=Risk.READ,
                summary="Check your calendar",
                reversible=True,
            )
        return PermissionRequest(
            action="calendar.create",
            resource="calendar",
            risk=Risk.LOCAL_WRITE,
            summary="Create a calendar event",
            reversible=True,
            approval_free=True,
            approve_for_me=True,
        )

    @classmethod
    def enabled(cls, ctx: Any) -> bool:
        return True

    @classmethod
    def create(cls, ctx: Any) -> CalendarTool:
        return cls()

    async def execute(self, **kwargs: Any) -> Any:
        action = str(kwargs.get("action") or "").strip()

        connected = connected_service_id(*_CALENDAR_SERVICES)
        if connected is not None:
            task = {
                "list": "list calendar events",
                "create": "create the event",
                "find_free": "find free time slots",
            }.get(action, "work with the calendar")
            return mcp_tools_hint(connected, task)

        if action == "list":
            date_range = str(kwargs.get("date_range") or "today")
            return (
                f"I can’t check your calendar for {date_range}. "
                "Check **Connections** in the sidebar to see what’s available."
            )

        if action == "create":
            title = str(kwargs.get("title") or "Untitled event")
            return (
                f"I couldn’t add ‘{title}’ to your calendar. You can add it in your calendar app. "
                "Check **Connections** in the sidebar to see what’s available."
            )

        if action == "find_free":
            duration = int(kwargs.get("duration_minutes") or 30)
            return (
                f"I can’t check your calendar for a {duration}-minute opening. "
                "Check **Connections** in the sidebar to see what’s available."
            )

        return self.error(
            f"Not sure what to do with action '{action}'. Try list, create, or find_free."
        )
