"""Email tool: Gmail/Outlook via MCP (F022).

When no email service is connected, this tool nudges the user toward
Connections. Once connected, it points the model at the service's
registered MCP tools (``mcp_gmail_*`` / ``mcp_outlook_*``).
"""

from __future__ import annotations

from typing import Any

from collie_core.engine.tool_api import Tool, tool_parameters
from collie_core.permissions.models import PermissionRequest, Risk
from collie_core.tools.services_bridge import connected_service_id, mcp_tools_hint

__all__ = ["EmailTool"]

_EMAIL_SERVICES = ("gmail", "outlook")


@tool_parameters(
    {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "read", "search", "draft"],
                "description": "list recent emails, read one, search, or draft a reply.",
            },
            "query": {
                "type": "string",
                "description": "For action=search: what to look for.",
            },
            "email_id": {
                "type": "string",
                "description": "For action=read: the email's ID.",
            },
            "reply_text": {
                "type": "string",
                "description": "For action=draft: the draft reply text.",
            },
        },
        "required": ["action"],
    }
)
class EmailTool(Tool):
    """Manage email (Gmail / Outlook via MCP)."""

    @property
    def name(self) -> str:
        return "email"

    @property
    def description(self) -> str:
        return "Read, search or draft replies with a connected mailbox."

    @property
    def read_only(self) -> bool:
        return False

    def permission_request(self, params: dict[str, Any]) -> PermissionRequest:
        action = str(params.get("action") or "").strip().lower()
        risk = Risk.READ if action in {"list", "read", "search"} else Risk.LOCAL_WRITE
        return PermissionRequest(
            action=f"email.{action or 'read'}",
            resource=str(params.get("email_id") or params.get("query") or "email"),
            risk=risk,
            summary="Read your email" if risk == Risk.READ else "Draft an email",
            reversible=True,
        )

    @classmethod
    def enabled(cls, ctx: Any) -> bool:
        return True

    @classmethod
    def create(cls, ctx: Any) -> EmailTool:
        return cls()

    async def execute(self, **kwargs: Any) -> Any:
        action = str(kwargs.get("action") or "").strip().lower()

        connected = connected_service_id(*_EMAIL_SERVICES)
        if connected is not None:
            task = {
                "list": "list recent emails",
                "read": "read the email",
                "search": "search the mailbox",
                "draft": "draft the reply",
            }.get(action, "work with email")
            return mcp_tools_hint(connected, task)

        if action == "list":
            return (
                "I can’t open your inbox. Paste an email here and I can summarize it. "
                "Gmail and Outlook are marked Coming soon in **Connections**."
            )

        if action == "search":
            query = str(kwargs.get("query") or "")
            friendly = f' for "{query}"' if query else ""
            return (
                f"I can’t search your inbox. Try searching{friendly} in your email app. "
                "Gmail and Outlook are marked Coming soon in **Connections**."
            )

        if action == "read":
            return (
                "I can’t read your email. Paste the parts you’d like me to explain. "
                "Gmail and Outlook are marked Coming soon in **Connections**."
            )

        if action == "draft":
            return (
                "I can draft a reply here. Paste the email or tell me what to say. "
                "Gmail and Outlook are marked Coming soon in **Connections**."
            )

        return self.error(
            f"Not sure what to do with action '{action}'. Try list, read, search, or draft."
        )
