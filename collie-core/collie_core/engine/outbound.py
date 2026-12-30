"""Collie's typed outbound events and legacy in-process metadata translation."""

from __future__ import annotations

from dataclasses import dataclass, replace

from nanobot import pairing
from nanobot.bus import outbound_events as events
from nanobot.bus.events import InboundMessage, OutboundMessage
from nanobot.bus.outbound_events import (
    GoalStateSyncEvent,
    GoalStatusEvent,
    ProgressEvent,
    RetryWaitEvent,
    RuntimeModelUpdatedEvent,
    SessionUpdatedEvent,
    StreamDeltaEvent,
    StreamedResponseEvent,
    StreamEndEvent,
    TurnEndEvent,
    outbound_message_for_event,
)
from nanobot.bus.queue import MessageBus
from nanobot.pairing import PAIRING_CODE_META_KEY

__all__ = [
    "PAIRING_CODE_META_KEY",
    "ArtifactEvent",
    "InboundMessage",
    "MessageBus",
    "OutboundMessage",
    "ProgressEvent",
    "RetryWaitEvent",
    "StreamDeltaEvent",
    "StreamEndEvent",
    "StreamedResponseEvent",
    "forget_senders",
    "format_pairing_reply",
    "load_channel_class",
    "outbound_event_from_message",
    "outbound_message_for_event",
    "paired_senders",
    "pending_pairings",
]


def format_pairing_reply(code: str, *, sender_id: str = "") -> str:
    """Point the sender at the actual desktop approval control."""
    sender = f"sender ID {sender_id}" if sender_id else "your Telegram sender ID"
    return (
        f"Your Collie pairing code is {code}.\n\n"
        "On your computer, open Collie and go to Settings → Phone. "
        f"Find {sender} and select Approve. Then message me again."
    )


def load_channel_class(name: str) -> type:
    """Load channel implementations lazily so desktop-only use needs no channel SDK."""
    from nanobot.channels import registry

    channel = registry.load_channel_class(name)
    if name != "telegram":
        return channel

    class DesktopTelegram(channel):
        async def send(self, msg: OutboundMessage) -> None:
            # Telegram's private pairing reply goes directly to send(), bypassing
            # the outbound queue. Keep upstream's code, routing and delivery status.
            code = (msg.metadata or {}).get(PAIRING_CODE_META_KEY)
            if isinstance(code, str) and code:
                msg = replace(msg, content=format_pairing_reply(code, sender_id=msg.chat_id))
            await super().send(msg)

    return DesktopTelegram


def paired_senders(channel: str):
    return pairing.get_approved(channel)


def pending_pairings():
    return pairing.list_pending()


def forget_senders(channel: str) -> None:
    for sender in paired_senders(channel):
        pairing.revoke(channel, sender)


# Preserve isinstance checks for the original fork's existing producers and consumers.
if hasattr(events, "ArtifactEvent"):
    ArtifactEvent = events.ArtifactEvent
    AgentEvent = events.OutboundEvent
else:
    from nanobot.events import AgentEvent

    @dataclass(frozen=True)
    class ArtifactEvent(AgentEvent):
        """A local Your things card. Messenger channels receive the text fallback."""

        artifact_id: str
        title: str
        kind: str
        file_path: str
        size_bytes: int
        created_at: float
        status: str = "new"
        version: int = 1


def outbound_event_from_message(msg: OutboundMessage) -> AgentEvent | None:
    """Prefer explicit events, including future upstream types, over metadata flags."""
    if msg.event is not None:
        return msg.event

    # Legacy plugins can still publish flags. Match the fork's precedence and
    # validation without inferring any file or artifact identity from metadata.
    meta = msg.metadata or {}

    def text(key: str) -> str | None:
        value = meta.get(key)
        return value if isinstance(value, str) and value else None

    if meta.get("_runtime_model_updated"):
        return RuntimeModelUpdatedEvent(model=text("model"), model_preset=text("model_preset"))
    state = meta.get("goal_state")
    if meta.get("_goal_state_sync"):
        return GoalStateSyncEvent(state if isinstance(state, dict) else {"active": False})
    if meta.get("_goal_status"):
        status = text("goal_status")
        if not status:
            return None
        started_at = None
        for key in ("started_at", "goal_started_at"):
            value = meta.get(key)
            if isinstance(value, int | float) and not isinstance(value, bool):
                started_at = float(value)
                break
        return GoalStatusEvent(status=status, started_at=started_at)
    if meta.get("_turn_end"):
        latency = meta.get("latency_ms")
        if isinstance(latency, float) and latency.is_integer():
            latency = int(latency)
        return TurnEndEvent(
            latency_ms=latency if type(latency) is int else None,
            goal_state=state if isinstance(state, dict) else None,
        )
    if meta.get("_session_updated"):
        return SessionUpdatedEvent(scope=text("_session_update_scope"))
    if meta.get("_retry_wait"):
        return RetryWaitEvent(content=msg.content)
    if meta.get("_stream_end"):
        return StreamEndEvent(
            content=msg.content, stream_id=text("_stream_id"), resuming=bool(meta.get("_resuming"))
        )
    if meta.get("_stream_delta"):
        return StreamDeltaEvent(content=msg.content, stream_id=text("_stream_id"))
    if meta.get("_streamed"):
        return StreamedResponseEvent()
    tools = meta.get("_tool_events")
    edits = meta.get("_file_edit_events")
    if (
        tools
        or edits
        or any(
            meta.get(key)
            for key in ("_progress", "_reasoning", "_reasoning_delta", "_reasoning_end")
        )
    ):
        return ProgressEvent(
            content=msg.content,
            tool_hint=bool(meta.get("_tool_hint")),
            reasoning=bool(meta.get("_reasoning")),
            reasoning_delta=bool(meta.get("_reasoning_delta")),
            reasoning_end=bool(meta.get("_reasoning_end")),
            stream_id=text("_stream_id"),
            tool_events=tools if isinstance(tools, list) else None,
            file_edit_events=edits if isinstance(edits, list) else None,
        )
    return None
