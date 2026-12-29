"""Run unchanged with the fork or with only the candidate wheel on the import path."""

from __future__ import annotations

import unittest

from nanobot.bus import outbound_events as events

from collie_core.engine.outbound import (
    ArtifactEvent,
    OutboundMessage,
    outbound_event_from_message,
    outbound_message_for_event,
)


class OutboundCompatibilityTests(unittest.TestCase):
    def test_artifact_preserves_card_identity_and_channel_fallback(self):
        event = ArtifactEvent("th_1", "Flyer", "image", "local-only.png", 512, 1.0)
        for channel in ("collie", "telegram"):
            message = outbound_message_for_event(
                channel=channel,
                chat_id="chat",
                event=event,
                content="📎 Made: Flyer · Open",
                metadata={"_progress": True},
            )
            self.assertIs(outbound_event_from_message(message), event)
            self.assertEqual((event.status, event.version), ("new", 1))
            self.assertEqual(message.content, "📎 Made: Flyer · Open")
            self.assertNotIn(event.file_path, str(message.metadata))
            self.assertEqual(message.media, [])
            self.assertEqual((message.channel, message.chat_id), (channel, "chat"))

    def test_explicit_stream_event_wins_over_legacy_flags(self):
        event = events.StreamDeltaEvent("chunk", "s1")
        msg = OutboundMessage(
            "collie", "chat", "other", event=event, metadata={"_stream_end": True}
        )
        self.assertIs(outbound_event_from_message(msg), event)

    def test_legacy_projections(self):
        state = {"active": True}
        tools = [{"name": "read"}]
        edits = [{"path": "demo.txt"}]
        cases = [
            ({"_artifact": True, "file_path": "private.txt"}, None),
            ({"_runtime_model_updated": 1, "model": "m"}, events.RuntimeModelUpdatedEvent("m")),
            ({"_goal_state_sync": True, "goal_state": state}, events.GoalStateSyncEvent(state)),
            ({"_goal_state_sync": 1}, events.GoalStateSyncEvent({"active": False})),
            ({"_goal_status": 1, "goal_status": ""}, None),
            (
                {"_goal_status": 1, "goal_status": "ok", "started_at": True, "goal_started_at": 4},
                events.GoalStatusEvent("ok", 4.0),
            ),
            ({"_turn_end": True, "latency_ms": True}, events.TurnEndEvent()),
            ({"_turn_end": True, "latency_ms": 12.0}, events.TurnEndEvent(latency_ms=12)),
            (
                {"_session_updated": True, "_session_update_scope": "a"},
                events.SessionUpdatedEvent("a"),
            ),
            ({"_retry_wait": True}, events.RetryWaitEvent("text")),
            (
                {"_stream_end": True, "_stream_delta": True, "_resuming": True},
                events.StreamEndEvent("text", resuming=True),
            ),
            ({"_stream_delta": 1, "_stream_id": "s"}, events.StreamDeltaEvent("text", "s")),
            ({"_streamed": True}, events.StreamedResponseEvent()),
            (
                {"_reasoning_delta": 1, "_tool_events": tools, "_file_edit_events": edits},
                events.ProgressEvent(
                    "text", reasoning_delta=True, tool_events=tools, file_edit_events=edits
                ),
            ),
            ({"_progress": True, "_tool_events": "bad"}, events.ProgressEvent("text")),
        ]
        for metadata, expected in cases:
            with self.subTest(metadata=metadata):
                msg = OutboundMessage("collie", "chat", "text", metadata=metadata)
                self.assertEqual(outbound_event_from_message(msg), expected)
                if hasattr(events, "outbound_event_from_message"):
                    self.assertEqual(
                        outbound_event_from_message(msg), events.outbound_event_from_message(msg)
                    )


if __name__ == "__main__":
    unittest.main()
