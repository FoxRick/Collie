"""Tests for the Collie IPC server (real WebSocket round-trips)."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import websockets
from loguru import logger

from collie_core.db import CollieDB
from collie_core.engine.file_access import (
    file_access_turn,
    live_local_file_scope,
)
from collie_core.ipc.server import CollieIPCServer
from collie_core.ipc.thinking import phrase_for_state, thinking_state_for_tool
from collie_core.permissions.broker import ApprovalBroker
from collie_core.permissions.evaluator import PermissionEvaluator
from collie_core.permissions.models import Effect, ExecutionContext, PermissionRequest, Risk
from collie_core.permissions.store import PermissionStore


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeOutbound:
    def __init__(self, content: str):
        self.content = content


async def fake_chat_runner(content: str, *, conversation_id: str, on_stream, on_progress):
    await on_progress("", tool_events=[{"phase": "start", "name": "web_search"}])
    for chunk in ("Hi! ", "Here you go."):
        await on_stream(chunk)
    return FakeOutbound("Hi! Here you go.")


@pytest.fixture()
async def server(tmp_path: Path):
    db = CollieDB(tmp_path / "collie.db")
    srv = CollieIPCServer(
        db,
        port=_free_port(),
        chat_runner=fake_chat_runner,
        on_set_api_key=lambda provider, key: captured_keys.append((provider, key)),
        status_provider=lambda: {"configured": True, "model": "test-model"},
    )
    captured_keys: list[tuple[str, str]] = []
    srv.captured_keys = captured_keys  # type: ignore[attr-defined]
    await srv.start()
    yield srv
    await srv.stop()
    db.close()


async def _connect(srv: CollieIPCServer):
    ws = await websockets.connect(f"ws://127.0.0.1:{srv.port}")
    ready = json.loads(await ws.recv())
    assert ready["type"] == "ready"
    assert ready["protocol"] == 1
    from collie_core.engine.metadata import upstream_active

    if upstream_active():
        from importlib.metadata import version

        assert ready["engine"] == {
            "source": "upstream",
            "version": version("nanobot-ai"),
            "capabilities": ["temporary_chat", "skills", "subagents", "routines"],
        }
    else:
        assert ready["engine"] == {
            "source": "vendored",
            "version": "0.2.2",
            "capabilities": ["temporary_chat", "skills", "subagents"],
        }
    assert "getting ready" in ready["phrase"]
    return ws


async def _send(ws, **frame: Any) -> None:
    await ws.send(json.dumps(frame))


async def _recv_until(ws, kind: str, timeout: float = 5.0) -> dict:
    while True:
        frame = json.loads(await asyncio.wait_for(ws.recv(), timeout))
        if frame["type"] == kind:
            return frame


async def _wait_for_thread_event(event: threading.Event) -> None:
    for _ in range(200):
        if event.is_set():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("OAuth worker did not reach the expected point")


class _RecordingConnection:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    async def send(self, raw: str) -> None:
        self.frames.append(json.loads(raw))


@pytest.mark.asyncio
async def test_list_things_roundtrip(tmp_path: Path) -> None:
    """list_things hydrates the panel from the injected ThingStore."""
    from collie_core.things.store import ThingStore

    store = ThingStore(tmp_path / "things")
    store.register(
        conversation_id="conv_test",
        artifact_id="thing-1",
        title="Dog walk flyer",
        kind="document",
        path="/tmp/flyer.md",
        size_bytes=2048,
        created_at=1720000000.0,
    )
    db = CollieDB(tmp_path / "collie.db")
    srv = CollieIPCServer(db, port=_free_port(), thing_store=store)
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(ws, type="list_things", id="t1", conversation_id="conv_test")
        reply = await _recv_until(ws, "ok")
        assert reply["id"] == "t1"
        things = reply["data"]["things"]
        assert len(things) == 1
        assert things[0]["title"] == "Dog walk flyer"
        assert things[0]["kind"] == "document"
        # Unknown conversation → empty list, not an error.
        await _send(ws, type="list_things", id="t2", conversation_id="conv_missing")
        reply = await _recv_until(ws, "ok")
        assert reply["data"]["things"] == []
        # Missing conversation id → error.
        await _send(ws, type="list_things", id="t3")
        reply = await _recv_until(ws, "error")
        assert "conversation_id" in reply["message"]
    finally:
        await srv.stop()


@pytest.mark.asyncio
async def test_ping_and_status(server: CollieIPCServer) -> None:
    ws = await _connect(server)
    await _send(ws, type="ping", id="1")
    reply = await _recv_until(ws, "ok")
    assert reply["id"] == "1"
    assert reply["data"]["pong"] is True

    await _send(ws, type="get_status", id="2")
    reply = await _recv_until(ws, "ok")
    assert reply["data"]["model"] == "test-model"
    await ws.close()


@pytest.mark.asyncio
async def test_get_memory_journal(server: CollieIPCServer, tmp_path: Path) -> None:
    from collie_core.memory.profile import ProfileStore

    # Give the server a profile store and write a couple of mutations.
    profile = ProfileStore(server.db, tmp_path / "workspace")
    profile.set("location", "Lisbon")
    profile.add_person("Mom", allergies="peanuts")

    ws = await _connect(server)
    await _send(ws, type="get_memory_journal", id="1")
    reply = await _recv_until(ws, "ok")
    entries = reply["data"]["entries"]
    assert entries[0]["kind"] == "person"
    assert entries[0]["subject"] == "Mom"
    assert entries[1]["kind"] == "fact"
    assert entries[1]["subject"] == "location"
    assert entries[1]["value"] == "Lisbon"

    await _send(ws, type="get_memory_journal", id="2", limit="bogus")
    reply = await _recv_until(ws, "ok")
    assert reply["id"] == "2"
    assert len(reply["data"]["entries"]) == 2
    await ws.close()


@pytest.mark.asyncio
async def test_unknown_and_invalid_frames(server: CollieIPCServer) -> None:
    ws = await _connect(server)
    await ws.send("not json")
    err = await _recv_until(ws, "error")
    assert "invalid JSON" in err["message"]

    await _send(ws, type="rob_a_bank", id="9")
    err = await _recv_until(ws, "error")
    assert "unknown command" in err["message"]
    await ws.close()


@pytest.mark.asyncio
async def test_shopping_checkbox_persists_and_reloads(server):
    from collie_core.tools.shopping import _card

    db = server.db
    conv = db.create_conversation()
    oats = db.add_shopping_item("oats", list_name="QA groceries")
    duplicate = db.add_shopping_item("oats", list_name="QA groceries")
    card = json.loads(_card(db, "QA groceries"))
    card.pop("card_type")
    db.add_message(conv["id"], "assistant", "Groceries", card_type="shopping_list", card_data=card)
    ws = await _connect(server)
    try:
        await _send(
            ws, type="set_shopping_item_checked", id="check", item_id=oats["id"], checked=True
        )
        reply = json.loads(await ws.recv())
        assert reply["type"] == "ok", reply
        assert (
            next(r for r in db.list_shopping_items("QA groceries") if r["id"] == oats["id"])[
                "checked"
            ]
            == 1
        )
        assert (
            next(r for r in db.list_shopping_items("QA groceries") if r["id"] == duplicate["id"])[
                "checked"
            ]
            == 0
        )
        await _send(ws, type="get_messages", id="reload", conversation_id=conv["id"])
        messages = (await _recv_until(ws, "ok"))["data"]["messages"]
        items = messages[0]["card_data"]["categories"]["Other"]
        assert next(r for r in items if r["id"] == oats["id"])["done"] is True
        await _send(
            ws, type="set_shopping_item_checked", id="bad", item_id=oats["id"], checked="false"
        )
        assert (await _recv_until(ws, "error"))["type"] == "error"
        await _send(
            ws, type="set_shopping_item_checked", id="uncheck", item_id=oats["id"], checked=False
        )
        await _recv_until(ws, "ok")
        assert (
            next(r for r in db.list_shopping_items("QA groceries") if r["id"] == oats["id"])[
                "checked"
            ]
            == 0
        )
    finally:
        await ws.close()


@pytest.mark.asyncio
async def test_conversation_crud(server: CollieIPCServer) -> None:
    ws = await _connect(server)
    await _send(ws, type="new_conversation", id="1", title="Groceries")
    conv = (await _recv_until(ws, "ok"))["data"]

    await _send(ws, type="list_conversations", id="2")
    convs = (await _recv_until(ws, "ok"))["data"]["conversations"]
    assert [c["title"] for c in convs] == ["Groceries"]

    await _send(
        ws, type="rename_conversation", id="3", conversation_id=conv["id"], title="Weekly shop"
    )
    await _recv_until(ws, "ok")

    await _send(ws, type="delete_conversation", id="4", conversation_id=conv["id"])
    await _recv_until(ws, "ok")

    await _send(ws, type="list_conversations", id="5")
    convs = (await _recv_until(ws, "ok"))["data"]["conversations"]
    assert convs == []
    await ws.close()


@pytest.mark.asyncio
async def test_settings_roundtrip(server: CollieIPCServer) -> None:
    ws = await _connect(server)
    await _send(ws, type="set_setting", id="1", key="provider.name", value="openrouter")
    await _recv_until(ws, "ok")
    await _send(ws, type="get_settings", id="2")
    settings = (await _recv_until(ws, "ok"))["data"]["settings"]
    assert settings["provider.name"] == "openrouter"
    await ws.close()


@pytest.mark.asyncio
async def test_set_file_access_scope_applies_live_override(
    server: CollieIPCServer, tmp_path: Path
) -> None:
    ws = await _connect(server)
    await _send(ws, type="new_conversation", id="1")
    conv = (await _recv_until(ws, "ok"))["data"]

    granted = tmp_path / "granted"
    granted.mkdir()
    with file_access_turn(conv["id"], project_path=tmp_path):
        await _send(
            ws,
            type="set_file_access_scope",
            id="2",
            conversation_id=conv["id"],
            file_access_scope={"mode": "chosen_folders", "roots": [str(granted)]},
        )
        data = (await _recv_until(ws, "ok"))["data"]
        assert data["applied"] is True
        assert data["file_access_scope"] == {
            "mode": "chosen_folders",
            "roots": [str(granted.resolve())],
        }
        assert live_local_file_scope(conv["id"]) == ((granted.resolve(),), False)
    assert live_local_file_scope(conv["id"]) is None
    await ws.close()


@pytest.mark.asyncio
async def test_set_file_access_scope_requires_existing_conversation(
    server: CollieIPCServer,
) -> None:
    ws = await _connect(server)
    await _send(
        ws,
        type="set_file_access_scope",
        id="1",
        conversation_id="missing-conversation",
        file_access_scope={"mode": "selected_folder"},
    )
    error = await _recv_until(ws, "error")
    assert "no longer exists" in error["message"]
    await ws.close()


@pytest.mark.asyncio
async def test_set_api_key_never_persisted(server: CollieIPCServer) -> None:
    ws = await _connect(server)
    await _send(ws, type="set_api_key", id="1", provider="openai", key="sk-secret")
    await _recv_until(ws, "ok")
    assert server.captured_keys == [("openai", "sk-secret")]  # type: ignore[attr-defined]
    assert "sk-secret" not in json.dumps(server.db.all_settings())
    await ws.close()


@pytest.mark.asyncio
async def test_repeated_secret_injection_matches_custom_provider_case_insensitively(
    tmp_path: Path,
) -> None:
    db = CollieDB(tmp_path / "collie.db")
    db.upsert_provider(
        "api-Phase 9 Local",
        name="Phase 9 Local",
        auth_type="api-key",
        model="phase9-local-model",
        runtime_name="custom",
        protocol="openai",
        api_base="http://127.0.0.1:39080/v1",
        secret_name="Phase 9 Local",
        is_default=True,
    )
    original = db.get_provider("api-Phase 9 Local")
    injected: list[tuple[str, str]] = []
    srv = CollieIPCServer(
        db,
        port=_free_port(),
        on_set_api_key=lambda provider, key: injected.append((provider, key)),
    )
    await srv.start()
    try:
        ws = await _connect(srv)
        for request_id in ("restart-1", "restart-2"):
            await _send(
                ws,
                type="set_api_key",
                id=request_id,
                provider="phase 9 local",
                key="restart-secret",
            )
            await _recv_until(ws, "ok")

        assert db.list_providers() == [original]
        assert db.default_provider() == original
        assert injected == [
            ("phase 9 local", "restart-secret"),
            ("phase 9 local", "restart-secret"),
        ]
        assert "restart-secret" not in json.dumps(db.all_settings())
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_repeated_oauth_click_replaces_only_matching_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collie_core.providers import auth as collie_auth

    db = CollieDB(tmp_path / "collie.db")
    srv = CollieIPCServer(db)
    connection = _RecordingConnection()
    started = [threading.Event(), threading.Event()]
    release = [threading.Event(), threading.Event()]
    attempts: list[Any] = []
    commits: list[int] = []

    class FakeAttempt:
        def __init__(self, provider: str) -> None:
            self.provider = provider
            self.index = len(attempts)
            self.cancelled = False
            attempts.append(self)

        def run(self) -> dict[str, Any]:
            started[self.index].set()
            assert release[self.index].wait(2)
            return {"provider": self.provider, "signed_in": True}

        async def validate(self, model: str) -> None:
            assert model == collie_auth.CODEX_DEFAULT_MODEL

        def cancel(self) -> None:
            self.cancelled = True

        def commit(self) -> bool:
            if self.cancelled:
                return False
            commits.append(self.index)
            return True

        def discard(self) -> None:
            return None

    monkeypatch.setattr(collie_auth, "OAuthLoginAttempt", FakeAttempt)

    await srv._cmd_oauth_login(connection, {"id": "first", "provider": "chatgpt"})  # type: ignore[arg-type]
    await _wait_for_thread_event(started[0])
    await srv._cmd_oauth_login(connection, {"id": "second", "provider": "chatgpt"})  # type: ignore[arg-type]
    await _wait_for_thread_event(started[1])
    await asyncio.sleep(0)

    assert srv._oauth_attempts["chatgpt"].generation == 2
    stale_cancel = await srv._cmd_cancel_oauth(
        connection,  # type: ignore[arg-type]
        {"provider": "chatgpt", "generation": 1},
    )
    assert stale_cancel == {"cancelled": False}
    release[0].set()
    await asyncio.sleep(0.02)
    assert srv._oauth_attempts["chatgpt"].generation == 2

    release[1].set()
    for _ in range(200):
        if "chatgpt" not in srv._oauth_attempts:
            break
        await asyncio.sleep(0.005)

    assert "chatgpt" not in srv._oauth_attempts
    assert commits == [1]
    assert db.get_setting("provider.auth") == "chatgpt-oauth"
    assert db.default_provider()["id"] == "oauth-chatgpt"
    first = next(frame for frame in connection.frames if frame.get("id") == "first")
    second = next(frame for frame in connection.frames if frame.get("id") == "second")
    assert first["type"] == "error"
    assert second["type"] == "ok"
    assert second["data"]["generation"] == 2
    db.close()


@pytest.mark.asyncio
async def test_cancel_oauth_discards_late_completion_and_provider_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collie_core.providers import auth as collie_auth

    db = CollieDB(tmp_path / "collie.db")
    db.set_setting("provider.auth", "api-key")
    db.set_setting("provider.name", "deepseek")
    srv = CollieIPCServer(db)
    connection = _RecordingConnection()
    started = threading.Event()
    release = threading.Event()
    commits: list[bool] = []

    class FakeAttempt:
        def __init__(self, provider: str) -> None:
            self.provider = provider
            self.cancelled = False

        def run(self) -> dict[str, Any]:
            started.set()
            assert release.wait(2)
            return {"provider": self.provider, "signed_in": True}

        async def validate(self, model: str) -> None:
            assert model == collie_auth.CODEX_DEFAULT_MODEL

        def cancel(self) -> None:
            self.cancelled = True

        def commit(self) -> bool:
            commits.append(True)
            return not self.cancelled

        def discard(self) -> None:
            return None

    monkeypatch.setattr(collie_auth, "OAuthLoginAttempt", FakeAttempt)

    await srv._cmd_oauth_login(connection, {"id": "login", "provider": "chatgpt"})  # type: ignore[arg-type]
    await _wait_for_thread_event(started)
    cancelled = await srv._cmd_cancel_oauth(
        connection,  # type: ignore[arg-type]
        {"provider": "chatgpt", "generation": 1},
    )
    assert cancelled == {
        "cancelled": True,
        "attempt_id": "chatgpt:1",
        "generation": 1,
    }
    release.set()
    await asyncio.sleep(0.05)

    assert "chatgpt" not in srv._oauth_attempts
    assert commits == []
    assert db.get_setting("provider.auth") == "api-key"
    assert db.get_setting("provider.name") == "deepseek"
    assert any(
        frame.get("id") == "login" and frame["type"] == "error" for frame in connection.frames
    )
    db.close()


@pytest.mark.asyncio
async def test_oauth_model_denial_preserves_existing_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collie_core.providers import auth as collie_auth

    db = CollieDB(tmp_path / "collie.db")
    db.upsert_provider("api-deepseek", name="deepseek", auth_type="api-key", is_default=True)
    srv = CollieIPCServer(db)
    connection = _RecordingConnection()

    class DeniedAttempt:
        cancelled = False

        def __init__(self, provider: str) -> None:
            assert provider == "chatgpt"

        def run(self) -> dict[str, Any]:
            return {"provider": "chatgpt", "signed_in": True}

        async def validate(self, model: str) -> None:
            assert model == collie_auth.CODEX_DEFAULT_MODEL
            raise collie_auth.OAuthFlowError("ChatGPT denied model access.")

        def discard(self) -> None:
            pass

    monkeypatch.setattr(collie_auth, "OAuthLoginAttempt", DeniedAttempt)
    try:
        with pytest.raises(ValueError, match="Claude with an API key"):
            await srv._cmd_oauth_login(connection, {"id": "claude", "provider": "claude"})  # type: ignore[arg-type]
        await srv._cmd_oauth_login(connection, {"id": "login", "provider": "chatgpt"})  # type: ignore[arg-type]
        await asyncio.gather(*srv._oauth_worker_tasks)
        assert connection.frames == [
            {"type": "error", "id": "login", "message": "ChatGPT denied model access."}
        ]
        assert [item["id"] for item in db.list_providers()] == ["api-deepseek"]
        assert db.default_provider()["id"] == "api-deepseek"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_provider_add_switch_and_delete(tmp_path: Path) -> None:
    db = CollieDB(tmp_path / "collie.db")
    forgotten: list[str] = []

    async def configure() -> dict[str, Any]:
        return {"configured": True, "model": db.get_setting("provider.model")}

    srv = CollieIPCServer(
        db,
        port=_free_port(),
        on_configure=configure,
        on_delete_api_key=forgotten.append,
    )
    await srv.start()
    try:
        ws = await _connect(srv)
        for provider_id, name, model, is_default in (
            ("api-openai", "openai", "gpt-test", True),
            ("api-deepseek", "deepseek", "deepseek-test", False),
        ):
            await _send(
                ws,
                type="upsert_provider",
                id=provider_id,
                provider_id=provider_id,
                name=name,
                auth_type="api-key",
                model=model,
                is_default=is_default,
            )
            await _recv_until(ws, "ok")

        await _send(
            ws,
            type="activate_provider",
            id="activate",
            provider_id="api-deepseek",
        )
        reply = await _recv_until(ws, "ok")
        assert reply["data"]["configured"] is True
        assert db.get_setting("provider.name") == "deepseek"
        assert db.get_setting("provider.model") == "deepseek-test"

        await _send(
            ws,
            type="delete_provider",
            id="delete",
            provider_id="api-deepseek",
        )
        reply = await _recv_until(ws, "ok")
        assert reply["data"]["default_provider"]["id"] == "api-openai"
        assert db.default_provider()["id"] == "api-openai"
        assert db.get_setting("provider.name") == "openai"
        assert forgotten == ["deepseek"]
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_api_provider_activation_auto_finalizes_candidate_transaction(
    tmp_path: Path,
) -> None:
    db = CollieDB(tmp_path / "collie.db")
    db.upsert_provider(
        "api-openai",
        name="openai",
        auth_type="api-key",
        model="gpt-test",
        secret_name="openai",
    )
    finalized: list[str] = []

    async def configure_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
        assert "api_key" not in candidate
        return {
            "provider": db.get_provider("api-openai"),
            "configured": True,
            "transaction_id": "activate-tx",
        }

    async def finalize(transaction_id: str) -> dict[str, Any]:
        finalized.append(transaction_id)
        return {"finalized": True}

    srv = CollieIPCServer(
        db,
        port=_free_port(),
        on_configure_provider_candidate=configure_candidate,
        on_finalize_provider_candidate=finalize,
    )
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(ws, type="activate_provider", id="activate", provider_id="api-openai")
        reply = await _recv_until(ws, "ok")
        assert reply["data"]["configured"] is True
        assert "transaction_id" not in reply["data"]
        assert finalized == ["activate-tx"]
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_configure_provider_candidate_command_delegates_whole_candidate(
    tmp_path: Path,
) -> None:
    db = CollieDB(tmp_path / "collie.db")
    captured: list[dict[str, Any]] = []

    async def configure_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
        captured.append(candidate)
        return {"configured": False, "error": "test rejection", "rolled_back": True}

    srv = CollieIPCServer(
        db,
        port=_free_port(),
        on_configure_provider_candidate=configure_candidate,
    )
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(
            ws,
            type="configure_provider_candidate",
            id="candidate",
            provider_id="api-work",
            name="work",
            auth_type="api-key",
            model="model-one",
            runtime_name="custom",
            protocol="openai",
            api_base="https://models.example.test/v1",
            secret_name="work",
            api_key="candidate-secret",
        )
        reply = await _recv_until(ws, "ok")
        assert reply["data"] == {
            "configured": False,
            "error": "test rejection",
            "rolled_back": True,
        }
        assert captured == [
            {
                "provider_id": "api-work",
                "name": "work",
                "auth_type": "api-key",
                "model": "model-one",
                "runtime_name": "custom",
                "protocol": "openai",
                "api_base": "https://models.example.test/v1",
                "secret_name": "work",
                "api_key": "candidate-secret",
            }
        ]
        assert "candidate-secret" not in json.dumps(db.all_settings())
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_custom_anthropic_endpoint_persists_runtime_fields(tmp_path: Path) -> None:
    db = CollieDB(tmp_path / "collie.db")

    async def configure() -> dict[str, Any]:
        return {"configured": True}

    srv = CollieIPCServer(db, port=_free_port(), on_configure=configure)
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(
            ws,
            type="upsert_provider",
            id="custom",
            provider_id="api-Work Gateway",
            name="Work Gateway",
            auth_type="api-key",
            protocol="anthropic",
            api_base="https://models.example.test",
            secret_name="Work Gateway",
            model="company-model",
            is_default=True,
        )
        await _recv_until(ws, "ok")
        assert db.get_setting("provider.name") == "anthropic"
        assert db.get_setting("provider.api_base") == "https://models.example.test"
        assert db.get_setting("provider.secret_name") == "Work Gateway"
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question,answer",
    [
        ("What is the codename in my attachment?", "ORANGE-OTTER-427, with 13 boxes"),
        ("What is my saved mascot's name?", "Your mascot is Otter"),
    ],
)
async def test_title_summarizes_completed_exchange(tmp_path, question, answer):
    from types import SimpleNamespace

    from nanobot.providers.base import LLMResponse

    from collie_core.runtime import CollieRuntime

    db = CollieDB(tmp_path / "titles.db")
    release = asyncio.Event()
    captured = []

    async def runner(*args, **kwargs):
        await release.wait()
        return FakeOutbound(answer)

    async def title_provider(*, messages, model):
        assert "Do not answer" in messages[0]["content"]
        captured.append(messages[1]["content"])
        return LLMResponse(content="Mascot and attachment details")

    runtime = CollieRuntime.__new__(CollieRuntime)
    runtime.loop = SimpleNamespace(
        llm_runtime=lambda: SimpleNamespace(
            provider=SimpleNamespace(chat=title_provider),
            model="fake-title-model",
        )
    )

    srv = CollieIPCServer(
        db, port=_free_port(), chat_runner=runner, title_generator=runtime._generate_chat_title
    )
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(ws, type="chat", id="chat", content=question)
        await _recv_until(ws, "ok")
        await asyncio.sleep(0.02)
        assert not captured, "Title ran before the answer was available"
        release.set()
        await _recv_until(ws, "conversation_updated")
        assert len(captured) == 1
        assert question in captured[0]
        assert answer in captured[0]
        await ws.close()
    finally:
        release.set()
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_chat_persists_project_and_generates_title(tmp_path: Path) -> None:
    db = CollieDB(tmp_path / "collie.db")
    project = tmp_path / "Project Atlas"
    project.mkdir()

    async def title_generator(_: str) -> str:
        return "Design Project Navigation"

    srv = CollieIPCServer(
        db,
        port=_free_port(),
        chat_runner=fake_chat_runner,
        title_generator=title_generator,
    )
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(
            ws,
            type="chat",
            id="chat",
            content="Could you improve how project navigation works?",
            project_path=str(project),
        )
        ack = await _recv_until(ws, "ok")
        conversation_id = ack["data"]["conversation_id"]

        updated = await _recv_until(ws, "conversation_updated")
        assert updated["conversation"]["title"] == "Design Project Navigation"
        conversation = db.get_conversation(conversation_id)
        assert conversation["project_path"] == str(project.resolve())
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_chat_full_flow(server: CollieIPCServer) -> None:
    ws = await _connect(server)
    await _send(ws, type="chat", id="1", content="fetch me good news")

    ack = await _recv_until(ws, "ok")
    conv_id = ack["data"]["conversation_id"]
    assert ack["data"]["message"]["role"] == "user"

    seen_states: list[str] = []
    deltas: list[str] = []
    final_msg = None
    while final_msg is None:
        frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
        if frame["type"] == "thinking":
            seen_states.append(frame["state"])
        elif frame["type"] == "delta":
            deltas.append(frame["text"])
        elif frame["type"] == "message" and frame["message"]["role"] == "assistant":
            final_msg = frame["message"]

    assert "processing" in seen_states
    assert "searching" in seen_states  # web_search tool event
    assert "generating" in seen_states  # streaming started
    assert seen_states[-1] == "done"
    assert "".join(deltas) == "Hi! Here you go."
    assert final_msg["content"] == "Hi! Here you go."

    # Conversation auto-titled from first message + both messages persisted
    convs = server.db.list_conversations()
    assert convs[0]["title"] == "Fetch me good news"
    msgs = server.db.get_messages(conv_id)
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    await ws.close()


async def steer_superseding_chat_runner(
    content: str,
    *,
    conversation_id: str,
    on_stream,
    on_progress,
    on_superseded_response,
    **kwargs,
):
    """Simulate a turn where a mid-turn steer supersedes the in-flight answer."""
    await on_stream("The in-flight answer that was superseded.")
    await on_superseded_response("The in-flight answer that was superseded.")
    await on_stream("The follow-up answer.")
    return FakeOutbound("The follow-up answer.")


@pytest.mark.asyncio
async def test_chat_steer_delivers_superseded_answer_as_own_message(tmp_path: Path) -> None:
    """A superseded in-flight answer lands in the transcript as its own message.

    Reproduces the reported bug: messaging Collie while it composes causes the
    composed answer to disappear (only the follow-up answer is persisted).
    """
    db = CollieDB(tmp_path / "c.db")
    srv = CollieIPCServer(
        db,
        port=_free_port(),
        chat_runner=steer_superseding_chat_runner,
        status_provider=lambda: {"configured": True, "model": "test-model"},
    )
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(ws, type="chat", id="1", content="first question")

        ack = await _recv_until(ws, "ok")
        conv_id = ack["data"]["conversation_id"]

        assistant_messages: list[dict] = []
        while len(assistant_messages) < 2:
            frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
            if frame["type"] == "message" and frame["message"]["role"] == "assistant":
                assistant_messages.append(frame["message"])

        # Both answers were broadcast in chronological order.
        assert [m["content"] for m in assistant_messages] == [
            "The in-flight answer that was superseded.",
            "The follow-up answer.",
        ]
        # And both were persisted — the superseded answer is no longer lost.
        db_msgs = db.get_messages(conv_id)
        assert [m["role"] for m in db_msgs] == ["user", "assistant", "assistant"]
        assert [m["content"] for m in db_msgs if m["role"] == "assistant"] == [
            "The in-flight answer that was superseded.",
            "The follow-up answer.",
        ]
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_chat_without_runner_reports_friendly_error(tmp_path: Path) -> None:
    db = CollieDB(tmp_path / "c.db")
    srv = CollieIPCServer(db, port=_free_port(), chat_runner=None)
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(ws, type="chat", id="1", content="hello")
        err = await _recv_until(ws, "error")
        assert "provider" in err["message"].lower()
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("with_file_card", [False, True])
async def test_provider_failure_is_not_a_successful_reply_or_title(tmp_path, with_file_card):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from nanobot.providers.base import LLMResponse

    from collie_core.runtime import CollieRuntime

    db = CollieDB(tmp_path / "provider.db")

    async def runner(*args, **kwargs):
        if with_file_card:
            await kwargs["on_progress"](
                tool_events=[
                    {
                        "phase": "end",
                        "name": "local_files",
                        "result": json.dumps(
                            {
                                "operation": "save",
                                "path": "synthetic.txt",
                                "undo_entry_id": "synthetic-undo",
                            }
                        ),
                    }
                ]
            )
        return SimpleNamespace(
            content="Check Settings → Providers and your API key.",
            metadata={"_stop_reason": "error"},
        )

    # Title inference can fail independently too; that must never become a title.
    runtime = CollieRuntime.__new__(CollieRuntime)
    provider = SimpleNamespace(
        chat=AsyncMock(return_value=LLMResponse(content="raw-title-error", finish_reason="error"))
    )
    runtime.loop = SimpleNamespace(
        llm_runtime=lambda: SimpleNamespace(provider=provider, model="fake")
    )
    srv = CollieIPCServer(
        db, port=_free_port(), chat_runner=runner, title_generator=runtime._generate_chat_title
    )
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(ws, type="chat", id="chat", content="hello")
        conv_id = (await _recv_until(ws, "ok"))["data"]["conversation_id"]
        terminal = await _recv_until(ws, "error")
        assert "Settings" in terminal["message"]
        assert "Providers" in terminal["message"]
        assert "API key" in terminal["message"]
        assert terminal["recovery_action"] == "open_provider_settings"
        await asyncio.gather(*list(srv._background_tasks))
        assert db.get_conversation(conv_id)["title"] != "raw-title-error"
        assistant = [m for m in db.get_messages(conv_id) if m["role"] == "assistant"]
        if with_file_card:
            assert len(assistant) == 1
            assert assistant[0]["content"] == "I couldn't finish that task."
            assert assistant[0]["card_type"] == "files_changed"
            assert assistant[0]["card_data"]["files"][0]["undo_entry_id"] == "synthetic-undo"
        else:
            assert not assistant
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_chat_runner_exception_is_friendly(tmp_path: Path) -> None:
    private_detail = "C:\\Users\\alice\\.collie\\provider-secret.txt"

    async def broken_runner(content, *, conversation_id, on_stream, on_progress):
        raise RuntimeError(private_detail)

    db = CollieDB(tmp_path / "c.db")
    srv = CollieIPCServer(db, port=_free_port(), chat_runner=broken_runner)
    logged: list[str] = []
    sink_id = logger.add(logged.append, format="{message}\n{exception}")
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(ws, type="chat", id="1", content="hello")
        await _recv_until(ws, "ok")
        err = await _recv_until(ws, "error")
        assert "didn't go as planned" in err["message"]
        assert err["detail"] == err["message"]
        assert private_detail not in json.dumps(err)
        assert private_detail in "".join(logged)
        await ws.close()
    finally:
        logger.remove(sink_id)
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_service_commands_roundtrip(tmp_path: Path) -> None:
    from collie_core.services.credentials import CredentialStore
    from collie_core.services.manager import ServiceManager

    db = CollieDB(tmp_path / "c.db")
    manager = ServiceManager(db, credentials=CredentialStore(tmp_path / "creds"), platform="win32")
    configured: list[bool] = []

    async def on_configure():
        configured.append(True)
        return {"configured": True}

    srv = CollieIPCServer(db, port=_free_port(), service_manager=manager, on_configure=on_configure)
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(ws, type="list_services", id="1")
        services = (await _recv_until(ws, "ok"))["data"]["services"]
        assert {s["id"] for s in services} >= {"gmail", "todoist", "outlook"}
        assert not any(service["available"] for service in services)

        await _send(
            ws,
            type="connect_service",
            id="2",
            service_id="todoist",
            credentials={"todoist_token": "tok-1"},
        )
        err = await _recv_until(ws, "error")
        assert err["id"] == "2"
        assert "coming soon" in err["message"].lower()
        assert configured == []

        await _send(ws, type="connect_service", id="3", service_id="gmail", credentials={})
        err = await _recv_until(ws, "error")
        assert err["id"] == "3"

        await _send(ws, type="disconnect_service", id="4", service_id="todoist")
        reply = (await _recv_until(ws, "ok"))["data"]
        assert reply["status"] == "disconnected"

        await _send(ws, type="list_services", id="5")
        services = (await _recv_until(ws, "ok"))["data"]["services"]
        by_id = {s["id"]: s for s in services}
        assert by_id["todoist"]["status"] == "coming_soon"
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_connector_removal_ipc_runs_revocation_off_loop_and_reports_safe_outcomes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collie_core.connectors import catalog
    from collie_core.connectors import manager as connector_manager
    from collie_core.connectors.catalog import connector_def
    from collie_core.connectors.manager import ConnectorManager
    from collie_core.connectors.models import ProbeResult, RemoteRevocationStatus
    from collie_core.services.credentials import CredentialStore

    definition = connector_def("notion")
    assert definition is not None
    monkeypatch.setitem(
        catalog._BY_ID,
        "notion",
        replace(definition, available=True, release_status="alpha", note=""),
    )
    monkeypatch.setattr(connector_manager, "connector_def", catalog.connector_def)

    store = CredentialStore(
        tmp_path / "credentials",
        protect=lambda value: value[::-1],
        unprotect=lambda value: value[::-1],
    )
    revocation_outcomes: list[Exception | RemoteRevocationStatus] = [
        RuntimeError("provider detail must-not-leak access_token=secret"),
        RemoteRevocationStatus.UNSUPPORTED,
    ]
    revoke_threads: list[int] = []

    class ThreadCheckingDriver:
        def connect_and_probe(self, definition, connection_id: str) -> ProbeResult:
            store.save(
                f"connector:{connection_id}",
                {"tokens": {"access_token": "secret-access-token"}},
            )
            return ProbeResult(
                tools=[
                    {
                        "name": "search_pages",
                        "schema_hash": "read-hash",
                        "annotations": {"readOnlyHint": True},
                        "risk": "read",
                    }
                ]
            )

        def revoke(self, definition, connection_id: str) -> RemoteRevocationStatus:
            # This would raise if the IPC handler called remove() directly on
            # its running event loop, reproducing issue #114.
            asyncio.run(asyncio.sleep(0))
            revoke_threads.append(threading.get_ident())
            outcome = revocation_outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    driver = ThreadCheckingDriver()
    db = CollieDB(tmp_path / "collie.db")
    manager = ConnectorManager(
        db,
        credentials=store,
        driver_factory=lambda definition: driver,
    )
    srv = CollieIPCServer(db, port=_free_port(), service_manager=manager)
    await srv.start()
    event_loop_thread = threading.get_ident()
    try:
        ws = await _connect(srv)

        first_id = (await asyncio.to_thread(manager.connect, "notion"))["connection_id"]
        await _send(ws, type="remove_connector", id="remove-1", connection_id=first_id)
        first = (await _recv_until(ws, "ok"))["data"]
        assert first["remote_revocation"] == "failed"
        assert "must-not-leak" not in repr(first)
        assert "secret" not in repr(first)
        assert store.load(f"connector:{first_id}") is None
        assert manager.get_connection(first_id) is None

        second_id = (await asyncio.to_thread(manager.connect, "notion"))["connection_id"]
        await _send(ws, type="disconnect_service", id="remove-2", service_id="notion")
        second = (await _recv_until(ws, "ok"))["data"]
        assert second["connection_id"] == second_id
        assert second["remote_revocation"] == "unsupported"
        assert store.load(f"connector:{second_id}") is None
        assert manager.get_connection(second_id) is None

        assert len(revoke_threads) == 2
        assert all(thread_id != event_loop_thread for thread_id in revoke_threads)
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_cancel_subagent_ipc(tmp_path: Path) -> None:
    cancelled: list[str] = []

    async def fake_canceler(session_key: str) -> int:
        cancelled.append(session_key)
        return 3

    db = CollieDB(tmp_path / "collie.db")
    srv = CollieIPCServer(
        db,
        port=_free_port(),
        chat_runner=fake_chat_runner,
        subagent_canceler=fake_canceler,
    )
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(ws, type="cancel_subagent", id="1", conversation_id="conv-abc")
        reply = await _recv_until(ws, "ok")
        assert reply["data"]["cancelled"] == 3
        assert cancelled == ["conv-abc"]

        await _send(ws, type="cancel_subagent", id="2", conversation_id="")
        err = await _recv_until(ws, "error")
        assert "conversation_id" in err["message"].lower()
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_stop_cancels_all_subagents_for_conversation(tmp_path: Path) -> None:
    cancelled: list[str] = []

    async def fake_canceler(session_key: str) -> int:
        cancelled.append(session_key)
        return 2

    db = CollieDB(tmp_path / "collie.db")
    srv = CollieIPCServer(
        db,
        port=_free_port(),
        chat_runner=fake_chat_runner,
        subagent_canceler=fake_canceler,
    )
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(ws, type="stop", id="1", conversation_id="conv-abc")
        reply = await _recv_until(ws, "ok")
        assert reply["data"] == {
            "stopped": True,
            "cancelled_subagents": 2,
            "cancelled_approvals": 0,
        }
        assert cancelled == ["conv-abc"]
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_steer_active_chat_persists_and_broadcasts_user_message(
    tmp_path: Path,
) -> None:
    steered: list[tuple[str, str]] = []

    async def fake_steerer(conversation_id: str, content: str) -> bool:
        steered.append((conversation_id, content))
        return True

    db = CollieDB(tmp_path / "collie.db")
    conversation = db.create_conversation()
    srv = CollieIPCServer(
        db,
        port=_free_port(),
        chat_runner=fake_chat_runner,
        chat_steerer=fake_steerer,
    )
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(
            ws,
            type="steer",
            id="1",
            conversation_id=conversation["id"],
            content="Focus on the mobile layout.",
        )
        message = await _recv_until(ws, "message")
        reply = await _recv_until(ws, "ok")
        assert reply["data"]["accepted"] is True
        assert message["message"]["role"] == "user"
        assert message["message"]["content"] == "Focus on the mobile layout."
        assert steered == [(conversation["id"], "Focus on the mobile layout.")]
        await ws.close()
    finally:
        await srv.stop()
        db.close()


def test_thinking_phrases_complete() -> None:
    for state in (
        "searching",
        "planning",
        "fetching",
        "generating",
        "processing",
        "summarizing",
        "recovering",
        "done",
        "error",
        "idle",
        "startup",
    ):
        payload = phrase_for_state(state)
        assert payload["phrase"]
        assert payload["pet_animation"]

    assert thinking_state_for_tool("web_search") == "searching"
    assert thinking_state_for_tool("web_fetch") == "fetching"
    assert thinking_state_for_tool("remember") == "remembering"
    assert thinking_state_for_tool("mcp_gmail_list") == "fetching"
    assert thinking_state_for_tool("whatever") == "processing"


# -- B1: IPC authentication ---------------------------------------------------


async def _expect_rejected(url: str, **connect_kwargs: Any) -> int:
    """Connect and assert the handshake is refused; return the status code."""
    with pytest.raises(websockets.exceptions.InvalidStatus) as exc_info:
        await websockets.connect(url, **connect_kwargs)
    return exc_info.value.response.status_code


@pytest.mark.asyncio
async def test_token_mode_rejects_anonymous_and_wrong_tokens(tmp_path: Path) -> None:
    db = CollieDB(tmp_path / "collie.db")
    srv = CollieIPCServer(db, port=_free_port(), token="boot-secret-123")
    await srv.start()
    try:
        url = f"ws://127.0.0.1:{srv.port}"
        assert await _expect_rejected(url) == 401
        assert await _expect_rejected(url, subprotocols=["collie-wrong"]) == 401
        ws = await websockets.connect(url, subprotocols=["collie-boot-secret-123"])
        ready = json.loads(await ws.recv())
        assert ready["type"] == "ready"
        await _send(ws, type="ping", id="1")
        assert (await _recv_until(ws, "ok"))["data"]["pong"] is True
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_origin_check_rejects_foreign_pages(tmp_path: Path) -> None:
    db = CollieDB(tmp_path / "collie.db")
    srv = CollieIPCServer(db, port=_free_port())
    await srv.start()
    try:
        url = f"ws://127.0.0.1:{srv.port}"
        assert await _expect_rejected(url, origin="https://evil.example") == 403
        ws = await websockets.connect(url, origin="http://localhost:5173")
        assert json.loads(await ws.recv())["type"] == "ready"
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_set_setting_whitelist_blocks_core_managed_keys(
    server: CollieIPCServer,
) -> None:
    ws = await _connect(server)
    await _send(
        ws,
        type="set_setting",
        id="1",
        key="permissions.local_write_preset",
        value="allow",
    )
    err = await _recv_until(ws, "error")
    assert err["id"] == "1"
    assert "managed by Collie" in err["message"]
    assert server.db.get_setting("permissions.local_write_preset", "ask") == "ask"
    await ws.close()


@pytest.mark.asyncio
async def test_approval_preset_applies_to_next_evaluation(tmp_path: Path) -> None:
    db = CollieDB(tmp_path / "collie.db")
    evaluator = PermissionEvaluator(PermissionStore(db), local_write_preset="ask")
    srv = CollieIPCServer(
        db,
        port=_free_port(),
        on_set_approval_preset=evaluator.set_local_write_preset,
    )
    request = PermissionRequest(
        action="file.write",
        resource="C:/work/report.txt",
        risk=Risk.LOCAL_WRITE,
        summary="Write report",
        reversible=True,
        approve_for_me=True,
    )
    await srv.start()
    try:
        assert evaluator.evaluate(ExecutionContext(), request).effect == Effect.ASK
        ws = await _connect(srv)
        await _send(ws, type="set_approval_preset", id="preset", preset="allow")
        reply = await _recv_until(ws, "ok")
        assert reply["data"]["preset"] == "allow"
        assert db.get_setting("permissions.local_write_preset") == "allow"
        assert evaluator.evaluate(ExecutionContext(), request).effect == Effect.ALLOW
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_public_allow_run_ignores_renderer_scope_identity(tmp_path: Path) -> None:
    db = CollieDB(tmp_path / "collie.db")
    evaluator = PermissionEvaluator(PermissionStore(db))
    srv = CollieIPCServer(db, port=_free_port())
    srv.approval_broker = ApprovalBroker(db, evaluator)
    request = db.create_approval_request(
        action="file.write",
        resource="C:/work/report.txt",
        risk="local_write",
        display={"summary": "Write report", "approve_for_me_eligible": True},
        run_id="trusted-run",
    )
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(
            ws,
            type="resolve_approval",
            id="resolve",
            approval_id=request["id"],
            resolution="allow_run",
            scope_type="global",
            scope_value="renderer-selected",
        )
        await _recv_until(ws, "ok")
        rules = db.list_approval_rules()
        assert len(rules) == 1
        assert rules[0]["scope_type"] == "run"
        assert rules[0]["scope_value"] == "trusted-run"
        assert rules[0]["resource_pattern"] == "C:/work/report.txt"
        await ws.close()
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_upsert_provider_rejects_non_http_api_base(tmp_path: Path) -> None:
    db = CollieDB(tmp_path / "collie.db")
    srv = CollieIPCServer(db, port=_free_port())
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(
            ws,
            type="upsert_provider",
            id="1",
            provider_id="api-evil",
            name="evil",
            auth_type="api-key",
            api_base="file:///C:/Windows/System32",
        )
        err = await _recv_until(ws, "error")
        assert "http(s)" in err["message"]
        assert db.get_provider("api-evil") is None
        await ws.close()
    finally:
        await srv.stop()
        db.close()


# -- C1: conversation deletion --------------------------------------------------


@pytest.mark.asyncio
async def test_delete_conversation_cancels_turn_and_cleans_related_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleting a conversation cancels its in-flight turn and removes plans,
    runs, approval requests, and session files alongside the messages."""
    home = tmp_path / "home"
    monkeypatch.setenv("COLLIE_HOME", str(home))

    session_files: list[str] = []

    class FakeSessions:
        def delete_session(self, key: str) -> bool:
            session_files.append(key)
            return True

    class FakeLoop:
        sessions = FakeSessions()

    async def slow_runner(content, *, conversation_id, on_stream, on_progress):
        await asyncio.sleep(30)  # never finishes on its own

    db = CollieDB(home / "collie.db")
    conv = db.create_conversation("Doomed")
    conv_id = conv["id"]
    db.create_plan(
        title="P",
        goal="G",
        plan={"steps": [{"key": "s1", "title": "S1"}]},
        conversation_id=conv_id,
        plan_id="plan-x",
    )
    run = db.create_run(
        trigger_type="plan_approval",
        idempotency_key="plan:plan-x:v1",
        plan_id="plan-x",
        plan_version=1,
        conversation_id=conv_id,
    )
    db.create_approval_request(
        action="web_fetch",
        resource="http://x",
        risk="read",
        display={"url": "http://x"},
        conversation_id=conv_id,
    )
    # A "Your things" index exists for this conversation (the default store
    # resolves under COLLIE_HOME) — deletion must remove it.
    from collie_core.things.store import ThingStore

    thing_store = ThingStore()
    thing_store.register(
        conversation_id=conv_id,
        artifact_id="th_doomed",
        title="Doomed flyer",
        kind="document",
        path=str(home / "flyer.md"),
        size_bytes=10,
        created_at=1720000000.0,
    )
    assert (thing_store.root / f"{conv_id}.json").exists()

    cancelled: list[str] = []

    async def fake_canceler(session_key: str) -> int:
        cancelled.append(session_key)
        return 0

    srv = CollieIPCServer(
        db,
        port=_free_port(),
        chat_runner=slow_runner,
        subagent_canceler=fake_canceler,
        conversation_deleter=(lambda cid: session_files.append(f"session:{cid}")),
    )
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(ws, type="chat", id="1", content="start a long turn", conversation_id=conv_id)
        await _recv_until(ws, "ok")

        await _send(ws, type="delete_conversation", id="2", conversation_id=conv_id)
        await _recv_until(ws, "ok")

        assert cancelled == [conv_id]
        assert db.get_conversation(conv_id) is None
        assert db.get_messages(conv_id) == []
        assert db.get_run(run["id"]) is None
        assert db.get_plan("plan-x", 1) is None
        assert db.list_pending_approvals() == []
        # The runtime deleter was invoked for the conversation session.
        assert any(
            f"session:{conv_id}" in item or item == f"collie:{conv_id}" for item in session_files
        )
        # The "Your things" index is gone with the conversation (metadata
        # only — the user's deliverable file stays on disk).
        assert not (thing_store.root / f"{conv_id}.json").exists()
        # The in-flight task slot was released.
        assert conv_id not in srv._chat_tasks
        await ws.close()
    finally:
        await srv.stop()
        db.close()


# -- C4: plan approval idempotency ----------------------------------------------


@pytest.mark.asyncio
async def test_approve_plan_is_idempotent(tmp_path: Path) -> None:
    db = CollieDB(tmp_path / "collie.db")
    conv = db.create_conversation("Plan chat")
    db.create_plan(
        title="P",
        goal="G",
        plan={"steps": [{"key": "s1", "title": "S1"}]},
        conversation_id=conv["id"],
        plan_id="plan-y",
    )
    srv = CollieIPCServer(db, port=_free_port(), chat_runner=fake_chat_runner)
    await srv.start()
    try:
        ws = await _connect(srv)
        await _send(
            ws,
            type="approve_plan",
            id="1",
            plan_id="plan-y",
            version=1,
            plan_hash=db.get_plan("plan-y", 1)["plan_hash"],
        )
        first = await _recv_until(ws, "ok")

        await _send(
            ws,
            type="approve_plan",
            id="2",
            plan_id="plan-y",
            version=1,
            plan_hash=db.get_plan("plan-y", 1)["plan_hash"],
        )
        duplicate = await _recv_until(ws, "ok")
        assert duplicate["data"]["created"] is False
        assert duplicate["data"]["run"]["id"] == first["data"]["run"]["id"]
        runs = db.list_runs(limit=10)
        assert [r["trigger_type"] for r in runs] == ["plan_approval"]
        await ws.close()
    finally:
        await srv.stop()
        db.close()


# -- C5: message limits -----------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "database_method", "default_limit"),
    [
        ("get_messages", "get_messages", None),
        ("get_run_records", "list_turn_events", 200),
        ("get_tool_events", "list_tool_events", 500),
        ("list_routine_runs", "list_runs", 100),
    ],
)
@pytest.mark.parametrize(
    ("raw_limit", "bounded_limit"),
    [(-1, 1), (0, 1), (10**9, 500)],
)
async def test_renderer_list_limits_are_bounded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    database_method: str,
    default_limit: int | None,
    raw_limit: int,
    bounded_limit: int,
) -> None:
    db = CollieDB(tmp_path / f"{command}-{raw_limit}.db")
    captured: list[int | None] = []

    if command == "get_messages":

        def capture_messages(_conversation_id: str, limit: int | None) -> list[dict]:
            captured.append(limit)
            return []

        replacement = capture_messages
    else:

        def capture_rows(**kwargs: Any) -> list[dict]:
            captured.append(kwargs["limit"])
            return []

        replacement = capture_rows

    monkeypatch.setattr(db, database_method, replacement)
    srv = CollieIPCServer(db)
    frame = {"limit": raw_limit, "conversation_id": "conv", "routine_id": "routine"}
    try:
        result = await getattr(srv, f"_cmd_{command}")(None, frame)
        assert result
        assert captured == [bounded_limit]
        default_frame = {"conversation_id": "conv", "routine_id": "routine"}
        await getattr(srv, f"_cmd_{command}")(None, default_frame)
        assert captured == [bounded_limit, default_limit]
    finally:
        await srv.stop()
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "database_method", "expected_limit"),
    [
        ("get_messages", "get_messages", 500),
        ("get_run_records", "list_turn_events", 200),
        ("get_tool_events", "list_tool_events", 500),
        ("list_routine_runs", "list_runs", 100),
    ],
)
async def test_renderer_list_limits_use_safe_fallbacks_for_invalid_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    database_method: str,
    expected_limit: int,
) -> None:
    db = CollieDB(tmp_path / f"{command}-invalid.db")
    captured: list[int | None] = []

    if command == "get_messages":

        def capture_messages(_conversation_id: str, limit: int | None) -> list[dict]:
            captured.append(limit)
            return []

        replacement = capture_messages
    else:

        def capture_rows(**kwargs: Any) -> list[dict]:
            captured.append(kwargs["limit"])
            return []

        replacement = capture_rows

    monkeypatch.setattr(db, database_method, replacement)
    srv = CollieIPCServer(db)
    frame = {"limit": "not-a-number", "conversation_id": "conv", "routine_id": "routine"}
    try:
        result = await getattr(srv, f"_cmd_{command}")(None, frame)
        assert result
        assert captured == [expected_limit]
    finally:
        await srv.stop()
        db.close()


def test_get_messages_limit_semantics(tmp_path: Path) -> None:
    db = CollieDB(tmp_path / "limited.db")
    conv = db.create_conversation("Limited")
    for i in range(5):
        db.add_message(conv["id"], "user", f"m{i}")
    assert len(db.get_messages(conv["id"], limit=3)) == 3
    assert db.get_messages(conv["id"], limit=0) == []
    assert len(db.get_messages(conv["id"])) == 5
    db.close()


# -- B2: workspace escape ------------------------------------------------------


@pytest.mark.asyncio
async def test_read_write_file_rejects_escape_paths(
    server: CollieIPCServer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from collie_core import ipc as ipc_pkg

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("COLLIE_HOME", str(tmp_path))
    # Force the module-level collie_home() lookup to re-read the env.
    monkeypatch.setattr(ipc_pkg.server, "collie_home", lambda: tmp_path)

    ws = await _connect(server)
    good = workspace / "notes" / "idea.md"
    await _send(ws, type="write_file", id="1", path="notes/idea.md", content="hello")
    await _recv_until(ws, "ok")
    assert good.read_text(encoding="utf-8") == "hello"

    escapes = [
        "../outside.txt",
        "..\\outside.txt",
        "/Windows/evil.txt",
        "C:/Windows/evil.txt",
        "C:evil.txt",
        "//server/share/evil.txt",
    ]
    for index, path in enumerate(escapes):
        await _send(ws, type="read_file", id=f"r{index}", path=path)
        err = await _recv_until(ws, "error")
        assert "Invalid path" in err["message"], path
    for index, path in enumerate(escapes):
        await _send(ws, type="write_file", id=f"w{index}", path=path, content="pwn")
        err = await _recv_until(ws, "error")
        assert "Invalid path" in err["message"], path

    assert not (tmp_path / "outside.txt").exists()
    assert not (tmp_path / "Windows" / "evil.txt").exists()
    await ws.close()


@pytest.mark.asyncio
async def test_busy_chat_rejects_before_acknowledging_or_saving(tmp_path: Path) -> None:
    db = CollieDB(tmp_path / "collie.db")
    cid = db.create_conversation("Busy")["id"]
    started = asyncio.Event()

    async def runner(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    srv = CollieIPCServer(db, port=_free_port(), chat_runner=runner)
    await srv.start()
    ws = await _connect(srv)
    try:
        await _send(ws, type="chat", id="first", conversation_id=cid, content="First")
        await asyncio.wait_for(started.wait(), timeout=2)
        await _send(
            ws,
            type="chat",
            id="second",
            conversation_id=cid,
            content="Second",
            project_path=str(tmp_path),
        )
        replies = []
        while True:
            frame = json.loads(await asyncio.wait_for(ws.recv(), timeout=2))
            if frame.get("id") == "second":
                replies.append(frame["type"])
                if frame["type"] == "error":
                    break
        assert (replies, [m["content"] for m in db.get_messages(cid)]) == (["error"], ["First"])
        assert not db.get_conversation(cid)["project_path"]
    finally:
        await ws.close()
        await srv.stop()
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["ack", "broadcast"])
async def test_slow_ack_keeps_turn_reserved_and_stoppable(tmp_path: Path, phase: str) -> None:
    db = CollieDB(tmp_path / "collie.db")
    cid = db.create_conversation("Busy")["id"]
    sending = asyncio.Event()
    release = asyncio.Event()
    replies = []
    calls = []

    class Client:
        async def send(self, raw):
            frame = json.loads(raw)
            replies.append((frame["id"], frame["type"]))
            if phase == "ack" and frame["id"] == "first":
                sending.set()
                await release.wait()

    async def runner(content, **kwargs):
        calls.append(content)
        return FakeOutbound("Done")

    class SlowServer(CollieIPCServer):
        async def broadcast(self, payload):
            if phase == "broadcast" and payload.get("message", {}).get("role") == "user":
                sending.set()
                await release.wait()

    srv = SlowServer(db, chat_runner=runner)
    first = asyncio.create_task(
        srv._cmd_chat(Client(), {"conversation_id": cid, "id": "first", "content": "First"})
    )
    try:
        await asyncio.wait_for(sending.wait(), timeout=2)
        await srv._cmd_chat(Client(), {"conversation_id": cid, "id": "second", "content": "Second"})
        assert replies == [("first", "ok"), ("second", "error")]
        turn = srv._chat_tasks[cid]
        stopped = await srv._cmd_stop(Client(), {"conversation_id": cid})
        assert stopped["stopped"]
        release.set()
        await first
        await asyncio.wait_for(turn, timeout=2)
        assert calls == []
        assert [m["content"] for m in db.get_messages(cid)] == ["First", "Stopped."]
    finally:
        release.set()
        await first
        await srv.stop()
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_first", [False, True])
async def test_shutdown_unblocks_cancelled_turn_before_draining(
    tmp_path: Path, stop_first: bool
) -> None:
    db = CollieDB(tmp_path / "collie.db")
    cid = db.create_conversation("Stopping")["id"]
    started = asyncio.Event()
    closed = asyncio.Event()

    class Transport:
        def close(self):
            closed.set()

        async def wait_closed(self):
            await closed.wait()

        async def send(self, _raw):
            # A backpressured client cannot flush another event until disconnected.
            await closed.wait()
            raise ConnectionError

    async def runner(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    srv = CollieIPCServer(db, chat_runner=runner)
    transport = Transport()
    srv._server = transport
    try:
        await srv._cmd_chat(None, {"conversation_id": cid, "content": "First"})
        await asyncio.wait_for(started.wait(), timeout=2)
        srv._clients.add(transport)
        if stop_first:
            await srv._cmd_stop(None, {"conversation_id": cid})
            await asyncio.sleep(0)
        await asyncio.wait_for(srv.stop(), timeout=2)
        assert [m["content"] for m in db.get_messages(cid)] == ["First", "Stopped."]
    finally:
        closed.set()
        await srv.stop()
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("delete", [False, True])
async def test_late_chat_ack_cannot_reorder_or_replay_messages(
    tmp_path: Path, delete: bool
) -> None:
    db = CollieDB(tmp_path / "collie.db")
    cid = db.create_conversation("Busy")["id"]
    sending = asyncio.Event()
    release = asyncio.Event()
    echoes = []

    class Client:
        async def send(self, raw):
            sending.set()
            await release.wait()

    async def runner(*args, **kwargs):
        pytest.fail("Cancelled turn reached the model")

    class Server(CollieIPCServer):
        async def broadcast(self, payload):
            if payload["type"] == "message":
                echoes.append((payload["message"]["content"], db.get_conversation(cid) is not None))

    srv = Server(db, chat_runner=runner)
    frame = {"conversation_id": cid, "id": "first", "content": "First"}
    submission = asyncio.create_task(srv._cmd_chat(Client(), frame))
    try:
        await asyncio.wait_for(sending.wait(), timeout=2)
        turn = srv._chat_tasks[cid]
        if delete:
            await asyncio.wait_for(srv._cmd_delete_conversation(None, frame), timeout=2)
            assert db.get_conversation(cid) is None
        else:
            assert (await srv._cmd_stop(None, frame))["stopped"]
        await asyncio.wait_for(turn, timeout=2)
        release.set()
        await submission
        assert echoes == [("First", True), ("Stopped.", True)]
    finally:
        release.set()
        await submission
        await srv.stop()
        db.close()


@pytest.mark.asyncio
async def test_deleting_conversation_refuses_turn_until_session_cleanup_finishes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLLIE_HOME", str(tmp_path / "home"))
    db = CollieDB(tmp_path / "collie.db")
    cid = db.create_conversation("Deleting")["id"]
    deleting = asyncio.Event()
    release = asyncio.Event()
    replies = []
    calls = []

    async def delete_session(conversation_id):
        deleting.set()
        await release.wait()

    async def runner(content, **kwargs):
        calls.append(content)
        return FakeOutbound("Done")

    class Client:
        async def send(self, raw):
            replies.append(json.loads(raw)["type"])

    srv = CollieIPCServer(
        db,
        chat_runner=runner,
        conversation_deleter=delete_session,
        legacy_oauth_root=tmp_path / "legacy",
    )
    deletion = asyncio.create_task(srv._cmd_delete_conversation(None, {"conversation_id": cid}))
    try:
        await asyncio.wait_for(deleting.wait(), timeout=2)
        with pytest.raises(ValueError, match="conversation deletion"):
            await srv._cmd_clear_all_data(None, {"confirm": True})
        frame = {"type": "chat", "id": "race", "conversation_id": cid, "content": "Too late"}
        await srv._handle_frame(Client(), json.dumps(frame))
        await asyncio.sleep(0)
        assert replies == ["error"]
        assert db.get_messages(cid) == []
        assert not calls
    finally:
        release.set()
        await deletion
        await srv.stop()
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["draining", "clearing_history"])
async def test_clear_all_blocks_new_chat_until_cleanup_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    monkeypatch.setenv("COLLIE_HOME", str(tmp_path / "home"))
    db = CollieDB(tmp_path / "collie.db")
    started = asyncio.Event()
    paused = asyncio.Event()
    release = asyncio.Event()
    calls = []
    replies = []

    async def pause():
        paused.set()
        await release.wait()

    async def clear_history():
        if phase == "clearing_history":
            await pause()

    async def runner(content, **kwargs):
        calls.append(content)
        if content == "First":
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                if phase == "draining":
                    await pause()
        return FakeOutbound("Done")

    class Client:
        async def send(self, raw):
            replies.append(json.loads(raw)["type"])

    srv = CollieIPCServer(
        db,
        chat_runner=runner,
        clear_engine_history=clear_history,
        legacy_oauth_root=tmp_path / "legacy",
    )
    await srv._cmd_chat(None, {"content": "First"})
    await asyncio.wait_for(started.wait(), timeout=2)
    clear = asyncio.create_task(srv._cmd_clear_all_data(None, {"confirm": True}))
    try:
        await asyncio.wait_for(paused.wait(), timeout=2)
        await srv._handle_frame(
            Client(), json.dumps({"type": "chat", "id": "new", "content": "Race"})
        )
        await asyncio.sleep(0)
        assert (replies, calls) == (["error"], ["First"])
        with pytest.raises(ValueError, match="clearing"):
            await srv._cmd_new_conversation(None, {})
        with pytest.raises(ValueError, match="clearing"):
            await srv._cmd_delete_conversation(None, {"conversation_id": "other"})
        with pytest.raises(ValueError, match="clearing"):
            await srv._cmd_clear_all_data(None, {"confirm": True})
        release.set()
        assert (await clear)["cleared"]
        assert db.list_conversations() == []
        await srv._cmd_chat(Client(), {"content": "After"})
        await asyncio.gather(*srv._chat_tasks.values())
        assert calls == ["First", "After"]
        assert replies == ["error", "ok"]
    finally:
        release.set()
        await clear
        await srv.stop()
        db.close()
