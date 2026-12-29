"""Real desktop profile lifecycle with synthetic host identity and offline model."""

import asyncio
import json
import secrets
from contextlib import asynccontextmanager, suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from nanobot.providers.base import LLMProvider, LLMResponse

from collie_core.db import CollieDB
from collie_core.engine.metadata import upstream_active
from collie_core.runtime import CollieRuntime

pytestmark = pytest.mark.skipif(
    not upstream_active(), reason="requires the reviewed upstream wheel"
)


def test_profile_failure_reaches_desktop_without_database_details(monkeypatch, capsys):
    from collie_core import runtime
    from collie_core.engine.profile import ProfileRecoveryError

    def fail_open(**kwargs):
        raise ProfileRecoveryError("Close the other Collie window and retry.") from OSError(
            "sensitive-database-path"
        )

    monkeypatch.setattr("collie_core.lifecycle.arm_parent_watchdog", lambda: None)
    monkeypatch.setattr(runtime, "CollieRuntime", fail_open)
    assert runtime.main(["--port", "3818"]) == 1
    output = capsys.readouterr()
    assert output.out.strip() == "COLLIE_FATAL Close the other Collie window and retry."
    assert output.err == ""


class OfflineProvider(LLMProvider):
    def __init__(self):
        super().__init__(provider_name="offline")
        self.prompts = []

    def get_default_model(self):
        return "profile-test"

    async def chat(self, messages, tools=None, **kwargs):
        self.prompts.append(json.dumps(messages))
        return LLMResponse(content="synthetic profile reply")


@asynccontextmanager
async def desktop(monkeypatch):
    # No injected database. This exercises the same profile selection as Electron.
    token = secrets.token_hex(16)
    runtime = CollieRuntime(port=0, ipc_token=token)
    provider = OfflineProvider()
    monkeypatch.setattr(runtime, "_provider_override", lambda: provider)
    monkeypatch.setattr(runtime.ipc, "start", AsyncMock())
    monkeypatch.setattr("collie_core.lifecycle.reclaim_stale_core_port", lambda port: True)
    monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", lambda *args: None)
    task = asyncio.create_task(runtime.run())
    try:
        # The stub IPC start has no suspension points. An early boot failure
        # must surface here instead of being hidden by task cancellation.
        await asyncio.sleep(0)
        if task.done():
            await task
        runtime.ipc.start.assert_awaited_once()
        peer = Mock()
        peer.respond.return_value = 401
        assert await runtime.ipc._authorize_handshake(peer, SimpleNamespace(headers={})) == 401
        request = SimpleNamespace(headers={"Sec-WebSocket-Protocol": f"collie-{token}"})
        assert await runtime.ipc._authorize_handshake(peer, request) is None
        assert runtime._profile_owner.phase == "dirty"
        assert runtime._collaboration_account_id == "synthetic-account"
        assert runtime._session_manager.sessions_root == runtime._profile_owner.sessions_root
        assert (await runtime._configure())["configured"]
        yield runtime, provider
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def turn(runtime, cid, prompt):
    reply = await runtime._chat(
        prompt, conversation_id=cid, on_stream=None, on_progress=None, execution_mode="execute"
    )
    assert reply.content == "synthetic profile reply"


@pytest.mark.asyncio
async def test_authenticated_profile_restart_and_deletion(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLIE_PREVIEW_ROOT", str(tmp_path))
    monkeypatch.setenv("COLLIE_ELECTRON_USER_DATA", str(tmp_path / "electron"))
    tmp_path = tmp_path / "core"
    tmp_path.mkdir()
    for key in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "COLLIE_HOME",
        "COLLIE_OAUTH_ROOT",
    ):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setenv("COLLIE_ACCOUNT_ID", "synthetic-account")
    monkeypatch.setenv("COLLIE_DEVICE_ID", "synthetic-device")
    monkeypatch.setattr("socket.socket.connect", Mock(side_effect=RuntimeError("offline")))
    db = CollieDB()
    try:
        db.create_conversation(conv_id="old")
    finally:
        db.close()
    source = tmp_path / "workspace/sessions"
    source.mkdir(parents=True)
    file = source / "collie_old.jsonl"
    header = {
        "_type": "metadata",
        "key": "collie:old",
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:01:00",
    }
    file.write_text(
        json.dumps(header) + '\n{"role":"user","content":"old profile turn"}\n', encoding="utf-8"
    )

    async with desktop(monkeypatch) as (runtime, provider):
        root = runtime._profile_owner.sessions_root
        await turn(runtime, "old", "continue")
        assert "old profile turn" in provider.prompts[-1]
        runtime.db.create_conversation(conv_id="new")
        await turn(runtime, "new", "fresh profile turn")
        assert "old profile turn" not in provider.prompts[-1]

    async with desktop(monkeypatch) as (runtime, provider):
        assert runtime._profile_owner.sessions_root == root
        await turn(runtime, "new", "continue the new chat")
        assert "fresh profile turn" in provider.prompts[-1]
        assert await runtime.ipc._cmd_delete_conversation(None, {"conversation_id": "old"}) == {
            "deleted": True
        }
        assert runtime.db.get_conversation("old") is None
        assert not file.exists()
        assert not list((tmp_path / ".engine-profile").glob("*/backup"))

    async with desktop(monkeypatch) as (runtime, _):
        assert runtime._profile_owner.sessions_root == root
        assert await runtime._session_manager.state.read("collie:old") is None
        assert await runtime._session_manager.state.read("collie:new") is not None

        # Keep credential files outside the scope of this synthetic store test.
        monkeypatch.setattr(runtime.ipc, "_wipe_stored_credentials", lambda: [])
        result = await runtime.ipc._cmd_clear_all_data(None, {"confirm": True})
        assert result["cleared"], result

    async with desktop(monkeypatch) as (runtime, _):
        assert runtime.db.list_conversations(include_archived=True) == []
        assert await runtime._session_manager.state.list_sessions() == []


def test_development_lock_and_account_guard_before_database_open(tmp_path, monkeypatch):
    from collie_core.engine.profile import ProfileRecoveryError, lock_profile, prepare_profile

    home = tmp_path / "core"
    monkeypatch.setenv("COLLIE_HOME", str(home))
    monkeypatch.setenv("COLLIE_ACCOUNT_ID", "owner")
    monkeypatch.setenv("COLLIE_ELECTRON_USER_DATA", str(tmp_path / "electron"))
    monkeypatch.delenv("COLLIE_PREVIEW_ROOT", raising=False)
    opened = Mock(side_effect=AssertionError("Opened a database before profile checks"))
    monkeypatch.setattr("collie_core.runtime.CollieDB", opened)
    monkeypatch.setattr("collie_core.runtime.CollaborationStore", opened)
    with pytest.raises(ProfileRecoveryError, match="COLLIE_PREVIEW_ROOT"):
        CollieRuntime(port=0)
    assert not home.exists()
    monkeypatch.setenv("COLLIE_PREVIEW_ROOT", str(tmp_path))
    lock = lock_profile(home, desktop=True)
    try:
        with pytest.raises(ProfileRecoveryError, match="already open"):
            CollieRuntime(port=0)
        assert not (home / "collie.db").exists()
        db = CollieDB(home / "collie.db")
        try:
            (home / "workspace").mkdir()
            prepare_profile(db, home / "workspace", lock=lock).close()
        finally:
            db.close()
    finally:
        lock.release()
    monkeypatch.setenv("COLLIE_ACCOUNT_ID", "other")
    with pytest.raises(ProfileRecoveryError):
        CollieRuntime(port=0)
    opened.assert_not_called()
