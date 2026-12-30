"""Memory-only desktop conversations, composed through supported engine interfaces."""

from __future__ import annotations

from loguru import logger

from collie_core.engine.sessions import DesktopSessionManager as DesktopSessionManager
from collie_core.engine.sessions import NoTemporaryTools


def redact_temporary_logs(record):
    """Keep severity and code location without logging upstream chat payloads."""
    if record["extra"].get("temporary_chat"):
        record["message"] = "Temporary chat diagnostic omitted"
    elif (record.get("name") or "").partition(".")[0] == "nanobot":
        # Upstream logs prompts, responses and pairing codes at INFO. Apply
        # before any sink, including stderr captured by Electron.
        record["message"] = "Engine diagnostic omitted"
    else:
        return
    record["exception"] = None
    record["extra"] = {}


class TemporaryChatService:
    def __init__(self, sessions, loop_provider, configure):
        self.sessions = sessions
        self.loop_provider = loop_provider
        self.configure = configure

    async def turn(self, key, content, on_stream):
        if not key.startswith("ghost:") or key not in self.sessions.temporary:
            raise ValueError("This temporary chat is closed.")
        with logger.contextualize(temporary_chat=True):
            if self.loop_provider() is None:
                result = await self.configure()
                if not result.get("configured"):
                    raise ValueError("Connect a model provider before starting a temporary chat.")
            loop = self.loop_provider()
            if loop.sessions is not self.sessions:
                raise RuntimeError("The model is not using this private session manager.")
            # Upstream command dispatch precedes tools and may mutate durable state.
            if getattr(loop, "commands", None) and loop.commands.command_name(content.strip()):
                raise ValueError("Commands aren't available in temporary chats.")
            await self.sessions.prepare_private(key)
            outbound = await loop.process_direct(
                content,
                session_key=key,
                channel="ghost",
                chat_id=key,
                ephemeral=True,
                tools=NoTemporaryTools(),
                hooks=[],
                hook_factories=[],
                on_stream=on_stream,
            )
            return outbound.content if outbound else ""
