"""Test message tool suppress logic for final replies."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from nanobot.agent.context import ContextBuilder
from nanobot.agent.loop import AgentLoop
from nanobot.agent.tools.message import MessageTool
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.bus.events import InboundMessage, OutboundMessage
from nanobot.bus.queue import MessageBus
from nanobot.config.schema import Config
from nanobot.providers.base import LLMProvider, LLMResponse, ToolCallRequest


class _OfflineProvider(LLMProvider):
    def get_default_model(self):
        return "test-model"

    async def chat(self, *args, **kwargs):
        raise AssertionError("This test supplies the completion sequence")


@pytest.fixture
async def loop(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    config = Config.for_new_profile()
    config.bind_source_path(tmp_path / "config.json")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config.agents.defaults.workspace = str(workspace)
    config.agents.defaults.model = "test-model"
    registry = ToolRegistry()
    engine = AgentLoop.from_config(
        config,
        bus=MessageBus(),
        context_builder=ContextBuilder(workspace),
        tool_registry=registry,
        provider=_OfflineProvider(provider_name="offline"),
    )
    try:
        for name in list(registry.tool_names):
            registry.unregister(name)
        registry.register(MessageTool(workspace=workspace, restrict_to_workspace=True))
        yield engine
    finally:
        await engine.aclose()


class TestMessageToolSuppressLogic:
    """Final reply suppressed only when message tool sends to the same target."""

    @pytest.mark.asyncio
    async def test_suppress_when_sent_to_same_target(self, loop) -> None:
        tool_call = ToolCallRequest(
            id="call1",
            name="message",
            arguments={"content": "Hello", "channel": "feishu", "chat_id": "chat123"},
        )
        calls = iter(
            [
                LLMResponse(content="", tool_calls=[tool_call]),
                LLMResponse(content="Done", tool_calls=[]),
            ]
        )
        loop.llm_runtime().provider.chat = AsyncMock(side_effect=lambda *a, **kw: next(calls))

        sent: list[OutboundMessage] = []
        mt = loop.tools.get("message")
        if isinstance(mt, MessageTool):
            mt.set_send_callback(AsyncMock(side_effect=lambda m: sent.append(m)))

        msg = InboundMessage(channel="feishu", sender_id="user1", chat_id="chat123", content="Send")
        result = await loop._process_message(msg)

        assert len(sent) == 1
        assert result is None  # suppressed

    @pytest.mark.asyncio
    async def test_not_suppress_when_sent_to_different_target(self, loop) -> None:
        tool_call = ToolCallRequest(
            id="call1",
            name="message",
            arguments={
                "content": "Email content",
                "channel": "email",
                "chat_id": "user@example.com",
            },
        )
        calls = iter(
            [
                LLMResponse(content="", tool_calls=[tool_call]),
                LLMResponse(content="I've sent the email.", tool_calls=[]),
            ]
        )
        loop.llm_runtime().provider.chat = AsyncMock(side_effect=lambda *a, **kw: next(calls))

        sent: list[OutboundMessage] = []
        mt = loop.tools.get("message")
        if isinstance(mt, MessageTool):
            mt.set_send_callback(AsyncMock(side_effect=lambda m: sent.append(m)))

        msg = InboundMessage(
            channel="feishu", sender_id="user1", chat_id="chat123", content="Send email"
        )
        result = await loop._process_message(msg)

        assert len(sent) == 1
        assert sent[0].channel == "email"
        assert result is not None  # not suppressed
        assert result.channel == "feishu"

    @pytest.mark.asyncio
    async def test_not_suppress_when_no_message_tool_used(self, loop) -> None:
        loop.llm_runtime().provider.chat = AsyncMock(
            return_value=LLMResponse(content="Hello!", tool_calls=[])
        )

        msg = InboundMessage(channel="feishu", sender_id="user1", chat_id="chat123", content="Hi")
        result = await loop._process_message(msg)

        assert result is not None
        assert "Hello" in result.content

    @pytest.mark.asyncio
    async def test_injected_followup_with_message_tool_does_not_emit_empty_fallback(
        self, loop
    ) -> None:
        tool_call = ToolCallRequest(
            id="call1",
            name="message",
            arguments={"content": "Tool reply", "channel": "feishu", "chat_id": "chat123"},
        )
        calls = iter(
            [
                LLMResponse(content="First answer", tool_calls=[]),
                LLMResponse(content="", tool_calls=[tool_call]),
                LLMResponse(content="", tool_calls=[]),
                LLMResponse(content="", tool_calls=[]),
                LLMResponse(content="", tool_calls=[]),
            ]
        )
        sent: list[OutboundMessage] = []
        mt = loop.tools.get("message")
        assert isinstance(mt, MessageTool)
        mt.set_send_callback(AsyncMock(side_effect=lambda m: sent.append(m)))

        pending_queue = asyncio.Queue()

        async def respond(*args, **kwargs):
            response = next(calls)
            if response.content == "First answer":
                await pending_queue.put(
                    InboundMessage(
                        channel="feishu", sender_id="user1", chat_id="chat123", content="follow-up"
                    )
                )
            return response

        loop.llm_runtime().provider.chat = respond

        msg = InboundMessage(
            channel="feishu", sender_id="user1", chat_id="chat123", content="Start"
        )
        result = await loop._process_message(msg, pending_queue=pending_queue)

        assert len(sent) == 1
        assert sent[0].content == "Tool reply"
        assert result is None

    async def test_progress_hides_internal_reasoning(self, loop) -> None:
        tool_call = ToolCallRequest(id="call1", name="read_file", arguments={"path": "foo.txt"})
        calls = iter(
            [
                LLMResponse(
                    content="Visible<think>hidden</think>",
                    tool_calls=[tool_call],
                    reasoning_content="secret reasoning",
                    thinking_blocks=[{"signature": "sig", "thought": "secret thought"}],
                ),
                LLMResponse(content="Done", tool_calls=[]),
            ]
        )
        loop.llm_runtime().provider.chat = AsyncMock(side_effect=lambda *a, **kw: next(calls))
        loop.tools.execute = AsyncMock(return_value="ok")

        progress: list[tuple[str, bool]] = []

        async def on_progress(content: str, *, tool_hint: bool = False) -> None:
            progress.append((content, tool_hint))

        result = await loop.process_direct("Test progress", on_progress=on_progress)

        assert result.content == "Done"
        assert progress
        assert not any("hidden" in text or "secret" in text for text, _ in progress)


class TestMessageToolTurnTracking:
    async def test_receipt_isolated_across_turns(self):
        from nanobot.agent.tools.message import capture_message_reply

        tool = MessageTool(send_callback=AsyncMock())
        with capture_message_reply(("feishu", "chat1"), ("one",)) as receipt:
            assert not receipt.delivered
            await tool.execute(content="Hello", channel="feishu", chat_id="chat1")
            assert receipt.delivered
        with capture_message_reply(("feishu", "chat1"), ("two",)) as following:
            assert not following.delivered

    def test_schema_discourages_current_chat_replies(self, tmp_path):
        from types import SimpleNamespace

        from collie_core.engine.message_tool import build_message_tools

        (tool,) = build_message_tools(SimpleNamespace(workspace=tmp_path), None)
        assert "For normal replies answer directly" in tool.description
        assert "Every send requires fresh approval" in tool.description
        assert "media" in tool.parameters["properties"]
