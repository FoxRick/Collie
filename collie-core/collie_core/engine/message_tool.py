"""Proactive messages from the desktop. Expose only through GovernedRegistry."""

from __future__ import annotations

import json
import re
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from nanobot.agent.tools.base import Tool, ToolResult
from nanobot.agent.tools.context import RequestContext, current_request_context
from nanobot.agent.tools.message import MessageTool

from collie_core.engine.outbound import OutboundMessage, paired_senders
from collie_core.permissions import PermissionDeniedError, PermissionRequest, Risk
from collie_core.tools.local_files import _resolve_local_path


@dataclass(frozen=True)
class _Send:
    request: RequestContext
    channel: str
    chat_id: str
    recipient: object
    attachments: tuple[tuple[Path, bytes], ...]

    def fingerprints(self) -> tuple[tuple[Path, bytes], ...]:
        return tuple((p, sha256(data).digest()) for p, data in self.attachments)


@dataclass(frozen=True)
class _Review:
    request: RequestContext
    recipient: object
    arguments: bytes
    files: tuple[tuple[Path, bytes], ...]

    def matches(self, target: _Send, params: dict) -> bool:
        return (
            self.request is target.request
            and self.recipient is target.recipient
            and self.arguments == _arguments(params)
            and self.files == target.fingerprints()
        )


def _arguments(params):
    return sha256(json.dumps(params, sort_keys=True).encode()).digest()


def _attachments(media: list[str]) -> tuple[tuple[Path, bytes], ...]:
    # Bound reads even when a local file grows during review. Never delegate
    # remote URL fetching or arbitrary filesystem access to the channel.
    remaining = 10 * 1024 * 1024
    attachments = []
    if not isinstance(media, list) or len(media) > 10:
        raise PermissionDeniedError("Attach at most ten files.")
    for raw in media:
        if not isinstance(raw, str) or "://" in raw:
            raise PermissionDeniedError("Only granted local attachments are supported.")
        path, allowed = _resolve_local_path(raw, allow_directory=False)
        if not allowed or not path.is_file() or path.stat().st_nlink != 1:
            raise PermissionDeniedError("Use a regular file in a permitted folder.")
        with path.open("rb") as stream:
            data = stream.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise PermissionDeniedError("Choose smaller attachments.")
        attachments.append((path, data))
    return tuple(attachments)


class DesktopMessageTool(MessageTool):
    """Keep upstream schemas, button validation, reasoning removal and reply receipts."""

    def __init__(self, loop):
        super().__init__(workspace=loop.workspace, restrict_to_workspace=True)
        self._loop = loop
        self._review: ContextVar[_Review | None] = ContextVar("message_review", default=None)

    @property
    def description(self) -> str:
        return (
            "Send a separate message only when explicitly requested. For normal replies "
            "answer directly. Use the current Collie chat for text or a paired private "
            "Telegram chat for text and granted local attachments. Cross-channel sends "
            "require channel and chat_id. Every send requires fresh approval."
        )

    def _target(self, params: dict[str, Any]) -> _Send:
        ctx = current_request_context()
        if (
            not ctx
            or not ctx.persist_session
            or ctx.channel not in {"collie", "telegram"}
            or (ctx.session_key or "").startswith(("ghost:", "shared-private:"))
            or ctx.attributes.get("permission_context", {}).get("shared_session_id")
        ):
            raise PermissionDeniedError("Messaging is unavailable for this conversation.")
        if set(params) - {"content", "channel", "chat_id", "media", "buttons"}:
            raise PermissionDeniedError("Unsupported message options.")
        channel = params.get("channel", ctx.channel)
        chat_id = params.get("chat_id", ctx.chat_id if channel == ctx.channel else None)
        if not isinstance(chat_id, str) or not chat_id:
            raise PermissionDeniedError("Select a destination.")
        if channel == "collie" and ctx.channel == channel and ctx.chat_id == chat_id:
            if params.get("media") or params.get("buttons"):
                raise PermissionDeniedError("Use save_thing to show a file in this chat.")
            return _Send(ctx, channel, chat_id, self._loop.bus, ())
        manager = getattr(self._loop, "collie_messengers", None)
        if (
            channel != "telegram"
            or not re.fullmatch(r"[1-9][0-9]{0,19}", chat_id)
            or manager is None
            or not manager.is_running(channel)
            or chat_id not in paired_senders(channel)
        ):
            raise PermissionDeniedError("Choose a connected, paired Telegram chat.")
        return _Send(
            ctx, channel, chat_id, manager.channels[channel], _attachments(params.get("media", []))
        )

    def permission_request(self, params: dict[str, Any]) -> PermissionRequest:
        target = self._target(params)
        # Never keep draft text, attachment bytes or credentials in the approval log.
        previews = [p.name for p, _ in target.attachments]
        # ApprovalBroker repeats classification after a response. Never overwrite
        # the first snapshot if an attachment or the live channel changed.
        prior = self._review.get()
        if prior is not None and prior.request is target.request:
            if not prior.matches(target, params):
                raise PermissionDeniedError("The destination or files changed during review.")
        else:
            self._review.set(
                _Review(target.request, target.recipient, _arguments(params), target.fingerprints())
            )
        resource = f"{target.channel}:{target.chat_id}"
        return PermissionRequest(
            action="message.send",
            resource=resource,
            risk=Risk.EXTERNAL_WRITE,
            summary=f"Send a message to {resource}",
            reversible=False,
            hard_approval=True,
            data_leaving_device=("message", *previews) if target.channel == "telegram" else (),
            redacted_parameters={
                "destination": resource,
                "attachments": previews,
                "characters": len(params["content"]),
            },
        )

    async def execute(self, **params):
        reviewed = self._review.get()
        self._review.set(None)
        denied = ToolResult.error("The approved message destination or files changed.")
        if reviewed is None or reviewed.request is not current_request_context():
            return denied
        try:
            target = self._target(params)
        except (OSError, ValueError, PermissionDeniedError):
            return denied
        if not reviewed.matches(target, params):
            return denied

        async def send(message: OutboundMessage) -> None:
            # Never carry a previous chat's routing metadata, permissions or
            # thread ID across the desktop/phone boundary.
            if (message.channel, message.chat_id) != (target.channel, target.chat_id):
                raise PermissionDeniedError("Message target changed.")
            outbound = OutboundMessage(
                channel=target.channel,
                chat_id=target.chat_id,
                content=message.content,
                buttons=message.buttons,
            )
            if target.channel == "collie":
                await self._loop.bus.publish_outbound(outbound)
                return
            # Deliver approved bytes, never reopen a source path after handing
            # the message to a queue. Remove private copies even on cancellation.
            with TemporaryDirectory() as folder:
                for index, (path, data) in enumerate(target.attachments):
                    copy = Path(folder) / str(index) / path.name
                    copy.parent.mkdir()
                    copy.write_bytes(data)
                    outbound.media.append(str(copy))
                await self._loop.collie_messengers._deliver_one(
                    "telegram", target.recipient, outbound
                )

        sender = MessageTool(
            send_callback=send, workspace=self._loop.workspace, restrict_to_workspace=True
        )
        result = await sender.execute(
            content=params["content"],
            channel=target.channel,
            chat_id=target.chat_id,
            buttons=params.get("buttons"),
        )
        if getattr(result, "is_error", False):
            return ToolResult.error("Delivery could not be confirmed. Check before retrying.")
        return result


def build_message_tools(loop, config) -> tuple[Tool, ...]:
    """Return raw host tools for the governed registry assembly step only."""
    return (DesktopMessageTool(loop),)
