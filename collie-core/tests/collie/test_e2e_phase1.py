"""Phase 1 end-to-end: Electron-style client -> IPC -> AgentLoop -> LLM -> SQLite.

Boots the real CollieRuntime against a local fake OpenAI-compatible endpoint
and drives it exactly like the renderer does over the WebSocket protocol.
"""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path

import pytest
import websockets
from aiohttp import web
from loguru import logger

from collie_core.db import CollieDB
from collie_core.runtime import CollieRuntime


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _fake_openai_app(record=None) -> web.Application:
    async def chat_completions(request: web.Request) -> web.StreamResponse:
        body = await request.json()
        if record is not None:
            record.append(body)
        assert body.get("model")
        if body.get("stream"):
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await resp.prepare(request)
            chunks = ["Hi! ", "You said: ", "hello."]
            for i, text in enumerate(chunks):
                payload = {
                    "id": "chatcmpl-fake",
                    "object": "chat.completion.chunk",
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "delta": (
                                {"role": "assistant", "content": text}
                                if i == 0
                                else {"content": text}
                            ),
                            "finish_reason": None,
                        }
                    ],
                }
                await resp.write(f"data: {json.dumps(payload)}\n\n".encode())
            done = {
                "id": "chatcmpl-fake",
                "object": "chat.completion.chunk",
                "model": body["model"],
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 6, "total_tokens": 26},
            }
            await resp.write(f"data: {json.dumps(done)}\n\n".encode())
            await resp.write(b"data: [DONE]\n\n")
            await resp.write_eof()
            return resp
        return web.json_response(
            {
                "id": "chatcmpl-fake",
                "object": "chat.completion",
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Hi! You said: hello."},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 6, "total_tokens": 26},
            }
        )

    app = web.Application()
    app.router.add_post("/v1/chat/completions", chat_completions)
    return app


@pytest.mark.asyncio
async def test_rejected_key_through_runtime_and_ipc(tmp_path, monkeypatch):
    """A real SDK 401 must remain a failure all the way to the desktop client."""
    monkeypatch.setenv("COLLIE_HOME", str(tmp_path / "home"))

    async def reject(request):
        return web.json_response(
            {
                "error": {
                    "type": "authentication_error",
                    "message": "synthetic-secret request-id-123",
                }
            },
            status=401,
        )

    app = web.Application()
    app.router.add_post("/v1/chat/completions", reject)
    endpoint = web.AppRunner(app)
    await endpoint.setup()
    port = _free_port()
    await web.TCPSite(endpoint, "127.0.0.1", port).start()
    db = CollieDB(tmp_path / "home" / "collie.db")
    db.set_setting("provider.name", "custom")
    db.set_setting("provider.api_base", f"http://127.0.0.1:{port}/v1")
    db.set_setting("provider.model", "test-model")
    db.upsert_provider("custom", name="Test", auth_type="api_key", is_default=True)
    runtime = CollieRuntime(port=_free_port(), db=db)
    await runtime.ipc.start()
    diagnostics = []
    sink = logger.add(diagnostics.append, format="{message}")
    try:
        async with websockets.connect(f"ws://127.0.0.1:{runtime.ipc.port}") as ws:
            await ws.recv()
            for frame in [
                {
                    "type": "set_api_key",
                    "id": "key",
                    "provider": "custom",
                    "key": "synthetic-secret",
                },
                {"type": "configure", "id": "configure"},
            ]:
                await ws.send(json.dumps(frame))
                assert json.loads(await ws.recv())["type"] == "ok"
            await ws.send(json.dumps({"type": "chat", "id": "chat", "content": "hello"}))
            conv_id = None
            for _ in range(100):
                event = json.loads(await asyncio.wait_for(ws.recv(), 10))
                assert "synthetic-secret" not in json.dumps(event)
                assert "request-id-123" not in json.dumps(event)
                if event["type"] == "ok" and event.get("id") == "chat":
                    conv_id = event["data"]["conversation_id"]
                if event["type"] == "error":
                    assert "API key" in event["message"]
                    assert event["recovery_action"] == "open_provider_settings"
                    break
            else:
                pytest.fail("Provider failure never reached the client")
            await asyncio.gather(*list(runtime.ipc._background_tasks))
            assert "synthetic-secret" not in "".join(diagnostics)
            assert "request-id-123" not in "".join(diagnostics)
            assert conv_id
            assert db.get_conversation(conv_id)["title"] == "Hello"
            assert [m["role"] for m in db.get_messages(conv_id)] == ["user"]
    finally:
        logger.remove(sink)
        await runtime._shutdown_loop()
        await runtime.ipc.stop()
        db.close()
        await endpoint.cleanup()


@pytest.mark.asyncio
async def test_phase1_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLLIE_HOME", str(tmp_path / ".collie"))

    llm_port = _free_port()
    runner = web.AppRunner(await _fake_openai_app())
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", llm_port)
    await site.start()

    ipc_port = _free_port()
    db = CollieDB(tmp_path / ".collie" / "collie.db")
    db.set_setting("provider.name", "custom")
    db.set_setting("provider.api_base", f"http://127.0.0.1:{llm_port}/v1")
    db.set_setting("provider.model", "collie-test-model")
    db.upsert_provider("custom", name="Test", auth_type="api_key", is_default=True)

    runtime = CollieRuntime(port=ipc_port, db=db)
    await runtime.ipc.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{ipc_port}") as ws:
            ready = json.loads(await ws.recv())
            assert ready["type"] == "ready"

            # Welcome flow: inject the API key, then configure
            await ws.send(
                json.dumps(
                    {
                        "type": "set_api_key",
                        "id": "k",
                        "provider": "custom",
                        "key": "sk-fake",
                    }
                )
            )
            assert json.loads(await ws.recv())["type"] == "ok"

            await ws.send(json.dumps({"type": "configure", "id": "c"}))
            reply = json.loads(await ws.recv())
            assert reply["type"] == "ok", reply
            assert reply["data"]["configured"] is True, reply["data"]
            assert reply["data"]["model"] == "collie-test-model"

            # Chat round trip
            await ws.send(
                json.dumps(
                    {
                        "type": "chat",
                        "id": "m1",
                        "content": "hello",
                    }
                )
            )

            states: list[str] = []
            deltas: list[str] = []
            assistant = None
            conv_id = None
            for _ in range(200):
                frame = json.loads(await asyncio.wait_for(ws.recv(), 30))
                if frame["type"] == "ok" and frame.get("id") == "m1":
                    conv_id = frame["data"]["conversation_id"]
                elif frame["type"] == "thinking":
                    states.append(frame["state"])
                elif frame["type"] == "delta":
                    deltas.append(frame["text"])
                elif frame["type"] == "message" and frame["message"]["role"] == "assistant":
                    assistant = frame["message"]
                    break
                elif frame["type"] == "error":
                    pytest.fail(f"IPC error: {frame}")

            assert assistant is not None
            assert "Hi!" in assistant["content"]
            assert "".join(deltas) == "Hi! You said: hello."
            assert "processing" in states
            assert states[-1] == "done"

            # Persistence + usage tracking
            msgs = db.get_messages(conv_id)
            assert [m["role"] for m in msgs] == ["user", "assistant"]
            assert db.usage_this_month()["messages"] == 1
            assert db.usage_this_month()["tokens"] == 26

            # Second turn continues the same conversation with history
            await ws.send(
                json.dumps(
                    {
                        "type": "chat",
                        "id": "m2",
                        "conversation_id": conv_id,
                        "content": "hello",
                    }
                )
            )
            assistant2 = None
            for _ in range(200):
                frame = json.loads(await asyncio.wait_for(ws.recv(), 30))
                if frame["type"] == "message" and frame["message"]["role"] == "assistant":
                    assistant2 = frame["message"]
                    break
                if frame["type"] == "error":
                    pytest.fail(f"IPC error: {frame}")
            assert assistant2 is not None
            assert len(db.get_messages(conv_id)) == 4
    finally:
        await runtime._shutdown_loop()
        await runtime.ipc.stop()
        db.close()
        await runner.cleanup()


async def test_branch_cold_start(tmp_path, monkeypatch):
    from uuid import uuid4

    monkeypatch.setenv("COLLIE_HOME", str(tmp_path))
    monkeypatch.setenv("COLLIE_BRANCHING", "1")
    calls = []
    runner = web.AppRunner(await _fake_openai_app(calls))
    await runner.setup()
    port = _free_port()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    db = CollieDB()
    db.set_setting("provider.name", "custom")
    db.set_setting("provider.api_base", f"http://127.0.0.1:{port}/v1")
    db.set_setting("provider.model", "test-model")
    db.upsert_provider("custom", name="Test", auth_type="api_key", is_default=True)
    parent = db.create_conversation("Trips", desktop_origin=True)["id"]
    db.add_message(parent, "user", "BEFORE_ONE")
    mid = db.add_message(parent, "assistant", "ANCHOR_TWO", tool_results=["TOOL_SECRET"])["id"]
    db.add_message(parent, "assistant", "AFTER_THREE")
    request = dict(source_conversation_id=parent, through_message_id=mid, request_id=str(uuid4()))
    try:
        for i in range(3):
            rt = CollieRuntime(port=_free_port(), db=db)
            await rt.ipc.start()
            try:
                async with websockets.connect(f"ws://127.0.0.1:{rt.ipc.port}") as ws:
                    await ws.recv()

                    async def command(kind, **kwargs):
                        await ws.send(json.dumps(dict(type=kind, id=kind, **kwargs)))
                        while True:
                            frame = json.loads(await asyncio.wait_for(ws.recv(), 15))
                            if frame["type"] == "approval_requested":
                                approval = frame["approval"]
                                assert approval["action"] == "conversation.branch"
                                assert approval["conversation_id"] == parent
                                assert len(db.list_conversations()) == 1 or i == 1
                                await ws.send(
                                    json.dumps(
                                        dict(
                                            type="resolve_approval",
                                            approval_id=approval["id"],
                                            resolution="allow_once",
                                            id="approve",
                                        )
                                    )
                                )
                            assert frame["type"] != "error", frame
                            if frame.get("id") == kind:
                                return frame["data"]

                    if not i:
                        child = (await command("branch_conversation", **request))["conversation"][
                            "id"
                        ]
                        assert not calls
                        continue
                    if i == 1:
                        replay = await command("branch_conversation", **request)
                        assert replay["conversation"]["id"] == child
                    if i == 2:
                        monkeypatch.delenv("COLLIE_BRANCHING")
                        await command("delete_conversation", conversation_id=parent)
                    await command("set_api_key", provider="custom", key="synthetic")
                    await command("configure")
                    await command(
                        "chat",
                        conversation_id=child,
                        content=f"FOLLOW_{i}",
                        file_access_scope={"mode": "full_file_access"},
                    )
                    while True:
                        event = json.loads(await asyncio.wait_for(ws.recv(), 15))
                        assert event["type"] != "error", event
                        if event["type"] == "message" and event["message"]["role"] == "assistant":
                            break
                    assert "read_previous_chats" not in json.dumps(calls[-1].get("tools"))
                    assert "ANCHOR_TWO" not in calls[-1]["messages"][0]["content"]
                    prompt = json.dumps(calls[-1]["messages"])
                    assert prompt.count("BEFORE_ONE") == prompt.count("ANCHOR_TWO") == 1
                    assert "TOOL_SECRET" not in prompt and "AFTER_THREE" not in prompt
                    assert "FOLLOW_1" in prompt and f"FOLLOW_{i}" in prompt
                    assert "ANCHOR_TWO" not in str(
                        rt.loop.sessions.get_or_create(f"collie:{child}").messages
                    )
            finally:
                await rt._shutdown_loop()
                await rt.ipc.stop()
                db.close()
                db = CollieDB()
    finally:
        db.close()
        await runner.cleanup()
