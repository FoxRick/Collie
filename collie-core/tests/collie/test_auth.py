"""Tests for Collie auth: OAuth login/logout/status + provider override wiring."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from collie_core.providers import auth as collie_auth


class FakeToken(SimpleNamespace):
    pass


@pytest.fixture()
def fake_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Point Codex token storage at a temporary file."""

    class _Storage:
        def __init__(self, name: str):
            self._path = tmp_path / name

        def get_token_path(self) -> Path:
            return self._path

        def delete(self) -> None:
            self._path.unlink(missing_ok=True)

    codex = _Storage("codex.json")
    monkeypatch.setattr(
        collie_auth,
        "_codex_provider_and_storage",
        lambda: (SimpleNamespace(token_filename="codex.json"), codex),
    )
    return {"codex": codex}


def test_spec_aliases(fake_storage) -> None:
    assert collie_auth._spec("ChatGPT")[0] == "chatgpt"
    assert collie_auth._spec("openai_codex")[0] == "chatgpt"
    for alias in ("claude", "anthropic", "claude_oauth"):
        with pytest.raises(ValueError, match="Claude Console"):
            collie_auth.OAuthLoginAttempt(alias)
    with pytest.raises(ValueError):
        collie_auth._spec("gemini")


def test_login_uses_cached_token(fake_storage, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"interactive": 0}

    def fake_get_token(provider=None, storage=None, **kwargs):
        return FakeToken(access="tok-cached", account_id="acct-1")

    def fake_interactive(_config, storage, _cancelled):
        calls["interactive"] += 1
        return FakeToken(access="tok-new", account_id="acct-1")

    import oauth_cli_kit

    monkeypatch.setattr(oauth_cli_kit, "get_token", fake_get_token)
    monkeypatch.setattr(collie_auth, "_login_oauth_cancellable", fake_interactive)

    result = collie_auth.login_provider("chatgpt")
    assert result == {"provider": "chatgpt", "signed_in": True, "account_id": "acct-1"}
    assert calls["interactive"] == 0


def test_login_falls_back_to_oauth_flow(fake_storage, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get_token(provider=None, storage=None, **kwargs):
        raise RuntimeError("no token")

    def fake_interactive(_config, storage, _cancelled):
        return FakeToken(access="tok-new", account_id="acct-2")

    import oauth_cli_kit

    monkeypatch.setattr(oauth_cli_kit, "get_token", fake_get_token)
    monkeypatch.setattr(collie_auth, "_login_oauth_cancellable", fake_interactive)

    result = collie_auth.login_provider("chatgpt")
    assert result["provider"] == "chatgpt"
    assert result["signed_in"] is True


def test_login_failure_is_friendly(fake_storage, monkeypatch: pytest.MonkeyPatch) -> None:
    import oauth_cli_kit

    monkeypatch.setattr(
        oauth_cli_kit,
        "get_token",
        lambda **kwargs: None,
    )
    monkeypatch.setattr(
        collie_auth,
        "_login_oauth_cancellable",
        lambda _config, _storage, _cancelled: FakeToken(access=None),
    )
    with pytest.raises(ValueError, match="another go"):
        collie_auth.login_provider("chatgpt")


def test_logout_removes_token_files(fake_storage) -> None:
    path = fake_storage["codex"].get_token_path()
    path.write_text("{}", encoding="utf-8")
    result = collie_auth.logout_provider("chatgpt")
    assert result == {"provider": "chatgpt", "signed_in": False}
    assert not path.exists()


def test_oauth_status(fake_storage, monkeypatch: pytest.MonkeyPatch) -> None:
    import oauth_cli_kit

    monkeypatch.setattr(
        oauth_cli_kit,
        "get_token",
        lambda **kwargs: FakeToken(access="tok", account_id="a-9"),
    )
    status = collie_auth.oauth_status("chatgpt")
    assert status == {"provider": "chatgpt", "signed_in": True, "account_id": "a-9"}

    # A cached Claude token must never be used, even if the helper could read it.
    status = collie_auth.oauth_status("claude")
    assert status["signed_in"] is False


def test_callback_server_derives_from_redirect_uri() -> None:
    import urllib.error
    import urllib.request

    from collie_core.providers.callback_server import start_callback_server

    received: list[str] = []
    server, err = start_callback_server(
        "http://localhost:54545/callback", "st-1", on_code=received.append
    )
    assert server is not None and err is None
    host = str(server.server_address[0])
    port = int(server.server_address[1])
    base = f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"{base}/wrong-path", timeout=5)
        assert exc.value.code == 404

        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"{base}/callback?code=c1&state=bad-state", timeout=5)
        assert exc.value.code == 400

        resp = urllib.request.urlopen(f"{base}/callback?code=c1&state=st-1", timeout=5)
        assert resp.status == 200
        assert received == ["c1"]
    finally:
        server.shutdown()
        server.server_close()


def test_codex_authorize_url_params(monkeypatch: pytest.MonkeyPatch) -> None:
    import webbrowser

    import oauth_cli_kit.flow as oauth_flow

    import collie_core.providers.callback_server as callback_server_mod

    opened: list[str] = []
    exchanged: list[str] = []
    saved: list[FakeToken] = []

    class FakeServer:
        def __init__(self, redirect_uri, state, on_code=None):
            self.on_code = on_code

        def shutdown(self):
            pass

        def server_close(self):
            pass

    class Storage:
        def save(self, token) -> None:
            saved.append(token)

    def fake_start(redirect_uri, state, on_code=None):
        server = FakeServer(redirect_uri, state, on_code)
        if on_code is not None:
            on_code("srv-code")  # complete the flow immediately
        return server, None

    def fake_exchange(code, verifier, provider):
        exchanged.append(code)

        async def _run():
            return FakeToken(access="tok", refresh="ref", expires=1, account_id="a")

        return _run

    monkeypatch.setattr(callback_server_mod, "start_callback_server", fake_start)
    monkeypatch.setattr(oauth_flow, "_exchange_code_for_token_async", fake_exchange)
    monkeypatch.setattr(oauth_flow, "_should_open_browser", lambda: True)

    def open_browser(url: str) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr(webbrowser, "open", open_browser)

    from oauth_cli_kit.providers import OPENAI_CODEX_PROVIDER

    token = collie_auth._login_oauth_cancellable(
        OPENAI_CODEX_PROVIDER, Storage(), threading.Event()
    )
    assert token.access == "tok"
    assert len(opened) == 1
    assert exchanged == ["srv-code"]
    codex_url = opened[0]
    assert codex_url.startswith("https://auth.openai.com/oauth/authorize?")
    assert "originator=nanobot" in codex_url
    assert "codex_cli_simplified_flow=true" in codex_url


def test_oauth_attempt_stages_token_until_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    persisted: list[FakeToken] = []

    class Storage:
        def get_token_path(self) -> Path:
            return tmp_path / "oauth.bin"

        def load(self):
            return None

        def save(self, token) -> None:
            persisted.append(token)

    config = SimpleNamespace(token_filename="oauth.json")
    monkeypatch.setattr(collie_auth, "_spec", lambda _provider: ("chatgpt", (config, Storage())))

    import oauth_cli_kit

    monkeypatch.setattr(oauth_cli_kit, "get_token", lambda **_kwargs: None)

    def interactive(_config, storage, _cancelled):
        token = FakeToken(access="new-token", account_id="acct")
        storage.save(token)
        return token

    monkeypatch.setattr(collie_auth, "_login_oauth_cancellable", interactive)

    attempt = collie_auth.OAuthLoginAttempt("chatgpt")
    assert attempt.run()["signed_in"] is True
    assert persisted == []
    assert attempt.commit() is True
    assert [token.access for token in persisted] == ["new-token"]


def test_cancelled_oauth_attempt_discards_late_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started = threading.Event()
    release = threading.Event()
    persisted: list[FakeToken] = []

    class Storage:
        def get_token_path(self) -> Path:
            return tmp_path / "oauth.bin"

        def load(self):
            return None

        def save(self, token) -> None:
            persisted.append(token)

    config = SimpleNamespace(token_filename="oauth.json")
    monkeypatch.setattr(collie_auth, "_spec", lambda _provider: ("chatgpt", (config, Storage())))

    import oauth_cli_kit

    monkeypatch.setattr(oauth_cli_kit, "get_token", lambda **_kwargs: None)

    def interactive(_config, storage, _cancelled):
        started.set()
        assert release.wait(2)
        token = FakeToken(access="late-token", account_id="acct")
        storage.save(token)
        return token

    monkeypatch.setattr(collie_auth, "_login_oauth_cancellable", interactive)

    attempt = collie_auth.OAuthLoginAttempt("chatgpt")
    errors: list[BaseException] = []

    def run() -> None:
        try:
            attempt.run()
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    assert started.wait(2)
    attempt.cancel()
    release.set()
    worker.join(2)

    assert not worker.is_alive()
    assert len(errors) == 1
    assert isinstance(errors[0], collie_auth.OAuthLoginCancelledError)
    assert attempt.commit() is False
    assert persisted == []


def test_cancelled_oauth_attempt_closes_callback_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from oauth_cli_kit import flow as oauth_flow
    from oauth_cli_kit.providers import OPENAI_CODEX_PROVIDER

    import collie_core.providers.callback_server as callback_server_mod

    started = threading.Event()
    closed: list[str] = []

    class Storage:
        def get_token_path(self) -> Path:
            return tmp_path / "oauth.bin"

        def load(self):
            return None

        def save(self, _token) -> None:
            raise AssertionError("cancelled callback must not save a token")

    class Server:
        def shutdown(self) -> None:
            closed.append("shutdown")

        def server_close(self) -> None:
            closed.append("close")

    def start_server(_redirect_uri, _state, on_code=None):
        del on_code
        started.set()
        return Server(), None

    monkeypatch.setattr(
        collie_auth,
        "_spec",
        lambda _provider: ("chatgpt", (OPENAI_CODEX_PROVIDER, Storage())),
    )
    monkeypatch.setattr(callback_server_mod, "start_callback_server", start_server)
    monkeypatch.setattr(oauth_flow, "_should_open_browser", lambda: False)

    import oauth_cli_kit

    monkeypatch.setattr(oauth_cli_kit, "get_token", lambda **_kwargs: None)
    attempt = collie_auth.OAuthLoginAttempt("chatgpt")
    errors: list[BaseException] = []

    def run() -> None:
        try:
            attempt.run()
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    assert started.wait(2)
    attempt.cancel()
    worker.join(2)

    assert not worker.is_alive()
    assert isinstance(errors[0], collie_auth.OAuthLoginCancelledError)
    assert closed == ["shutdown", "close"]


@pytest.mark.asyncio
async def test_runtime_provider_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLLIE_HOME", str(tmp_path / ".collie"))
    from collie_core.db import CollieDB
    from collie_core.runtime import CollieRuntime

    runtime = CollieRuntime(port=0, db=CollieDB(tmp_path / "c.db"))

    assert runtime._provider_override() is None

    runtime.db.set_setting("provider.auth", "claude-oauth")
    with pytest.raises(ValueError, match="Claude Console"):
        runtime._provider_override()

    token = FakeToken(access="synthetic-test-token", account_id="test-account")
    monkeypatch.setattr(collie_auth, "get_chatgpt_token", lambda: token)
    runtime.db.set_setting("provider.auth", "chatgpt-oauth")
    provider = runtime._provider_override()
    from nanobot.providers import openai_codex_provider as codex

    assert isinstance(provider, codex.OpenAICodexProvider)
    calls = []

    async def send(url, headers, body, **kwargs):
        calls.append(headers)
        if hasattr(codex, "ResponsesBackend"):
            return codex.LLMResponse(content="verified")
        return "verified", [], "stop", {}, None

    monkeypatch.setattr(codex, "_request_codex", send)
    monkeypatch.setattr(codex, "get_codex_token", lambda **kwargs: pytest.fail("CLI token read"))
    try:
        response = await provider.chat(messages=[{"role": "user", "content": "fixture"}])
        assert response.content == "verified"
        assert len(calls) == 1
        assert calls[0]["Authorization"] == f"Bearer {token.access}"
        assert calls[0]["chatgpt-account-id"] == token.account_id
    finally:
        if hasattr(provider, "aclose"):
            await provider.aclose()
        runtime.db.close()


# -- B3: OAuth tokens encrypted at rest (DPAPI) ---------------------------------


def _fake_protect(data: bytes) -> bytes:
    return b"FAKE:" + data


def _fake_unprotect(data: bytes) -> bytes:
    assert data.startswith(b"FAKE:")
    return data[len(b"FAKE:") :]


@pytest.fixture()
def fake_dpapi_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Point the provider storage at a temp dir with a reversible fake DPAPI."""
    import collie_core.providers.storage as storage_mod
    import collie_core.services.credentials as credentials_mod

    class FakeCredentialStore(credentials_mod.CredentialStore):
        def __init__(self) -> None:  # type: ignore[override]
            super().__init__(
                tmp_path / "credentials",
                protect=_fake_protect,
                unprotect=_fake_unprotect,
            )

    monkeypatch.setattr(storage_mod, "CredentialStore", FakeCredentialStore)
    return tmp_path


def test_dpapi_token_storage_round_trip(fake_dpapi_store) -> None:
    from collie_core.providers.storage import DpapiTokenStorage

    storage = DpapiTokenStorage(token_filename="claude.json")
    storage.save(FakeToken(access="acc", refresh="ref", expires=1234, account_id="a1"))

    blob = storage.get_token_path()
    assert blob.exists()
    assert blob.read_bytes().startswith(b"COLLIE-DPAPI\x00FAKE:")

    loaded = storage.load()
    assert loaded.access == "acc"
    assert loaded.refresh == "ref"
    assert loaded.expires == 1234
    assert loaded.account_id == "a1"


@pytest.mark.parametrize("error", [RuntimeError("unexpected"), OSError("disk failure")])
def test_dpapi_token_storage_unexpected_save_errors_never_fall_back_to_plaintext(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    from collie_core.providers.storage import DpapiTokenStorage

    home = tmp_path / "home"
    legacy_root = tmp_path / "legacy"
    monkeypatch.setenv("COLLIE_HOME", str(home))
    monkeypatch.setenv("COLLIE_OAUTH_ROOT", str(legacy_root))
    storage = DpapiTokenStorage(token_filename="claude.json")

    def fail_save(*_args) -> None:
        raise error

    monkeypatch.setattr(storage._store, "save", fail_save)

    with pytest.raises(type(error), match=str(error)):
        storage.save(FakeToken(access="acc", refresh="ref", expires=1234))

    assert storage._plain is None
    assert not storage.get_token_path().exists()
    assert not (legacy_root / "auth" / "claude.json").exists()


def test_dpapi_token_storage_falls_back_only_when_dpapi_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import collie_core.services.credentials as credentials_mod
    from collie_core.providers.storage import DpapiTokenStorage
    from collie_core.services.credentials import DpapiUnavailableError

    home = tmp_path / "home"
    legacy_root = tmp_path / "legacy"
    monkeypatch.setenv("COLLIE_HOME", str(home))
    monkeypatch.setenv("COLLIE_OAUTH_ROOT", str(legacy_root))

    with monkeypatch.context() as platform_patch:
        platform_patch.setattr(credentials_mod.sys, "platform", "non-windows-test")
        with pytest.raises(DpapiUnavailableError):
            credentials_mod._dpapi_protect(b"payload")

    storage = DpapiTokenStorage(token_filename="claude.json")

    def unavailable(_data: bytes) -> bytes:
        raise DpapiUnavailableError("DPAPI is unavailable")

    monkeypatch.setattr(storage._store, "_protect", unavailable)
    storage.save(FakeToken(access="acc", refresh="ref", expires=1234, account_id=None))

    assert not storage.get_token_path().exists()
    assert (legacy_root / "auth" / "claude.json").exists()
    assert storage.load().refresh == "ref"


def test_legacy_oauth_root_honors_isolation_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collie_core.providers.storage import legacy_oauth_data_root

    isolated = tmp_path / "oauth-root"
    monkeypatch.setenv("COLLIE_OAUTH_ROOT", str(isolated))
    monkeypatch.setenv("COLLIE_LEGACY_OAUTH_ROOT", str(tmp_path / "ignored-alias"))

    assert legacy_oauth_data_root() == isolated


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows DPAPI")
def test_dpapi_token_storage_real_encryption(tmp_path: Path, monkeypatch) -> None:
    """On Windows the stored blob must never contain the token in plaintext."""
    monkeypatch.setenv("COLLIE_HOME", str(tmp_path))
    from collie_core.providers.storage import DpapiTokenStorage

    storage = DpapiTokenStorage(token_filename="codex.json")
    storage.save(
        FakeToken(
            access="super-secret-access",
            refresh="super-secret-refresh",
            expires=1234,
            account_id="a1",
        )
    )
    blob = storage.get_token_path()
    raw = blob.read_bytes()
    assert raw.startswith(b"COLLIE-DPAPI\x00")
    assert b"super-secret-access" not in raw
    assert b"super-secret-refresh" not in raw
    assert storage.load().access == "super-secret-access"


def test_dpapi_token_storage_migrates_plaintext_legacy(
    fake_dpapi_store, tmp_path, monkeypatch
) -> None:
    from oauth_cli_kit.models import OAuthToken

    from collie_core.providers.storage import DpapiTokenStorage

    legacy_path = tmp_path / "legacy" / "auth" / "codex.json"
    legacy_path.parent.mkdir(parents=True)
    legacy_path.write_text(
        json.dumps({"access": "old", "refresh": "old-refresh", "expires": 99, "account_id": "a9"}),
        encoding="utf-8",
    )

    class LegacyStorage:
        def get_token_path(self) -> Path:
            return legacy_path

        def load(self):
            from oauth_cli_kit.storage import FileTokenStorage

            return FileTokenStorage(
                token_filename="codex.json",
                data_dir=tmp_path / "legacy",
                import_codex_cli=False,
            ).load()

        def save(self, token: OAuthToken) -> None:
            from oauth_cli_kit.storage import FileTokenStorage

            FileTokenStorage(
                token_filename="codex.json",
                data_dir=tmp_path / "legacy",
                import_codex_cli=False,
            ).save(token)

    storage = DpapiTokenStorage(token_filename="codex.json")
    monkeypatch.setattr(storage, "_plain_storage", lambda: LegacyStorage())

    loaded = storage.load()
    assert loaded.access == "old"
    # The legacy token was migrated into the (fake-)encrypted blob.
    blob = storage.get_token_path()
    assert blob.exists()
    assert blob.read_bytes().startswith(b"COLLIE-DPAPI\x00FAKE:")
    assert storage.load().refresh == "old-refresh"


def test_clear_all_wipes_credentials_oauth_and_pairing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """clear_all_data must remove DPAPI blobs, legacy tokens, and pairing."""
    import socket

    import websockets

    from collie_core.db import CollieDB
    from collie_core.ipc.server import CollieIPCServer

    home = tmp_path / "home"
    monkeypatch.setenv("COLLIE_HOME", str(home))
    (home / "credentials").mkdir(parents=True)
    (home / "credentials" / "oauth-claude.bin").write_bytes(b"FAKE:blob")
    (home / "pairing.json").write_text('{"approved": {}}', encoding="utf-8")
    legacy = tmp_path / "appdata" / "oauth-cli-kit" / "auth"
    legacy.mkdir(parents=True)
    (legacy / "claude.json").write_text("{}", encoding="utf-8")

    db = CollieDB(home / "collie.db")
    clear_result: dict = {}

    async def run() -> None:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        srv = CollieIPCServer(
            db,
            port=port,
            legacy_oauth_root=tmp_path / "appdata" / "oauth-cli-kit",
        )
        await srv.start()
        try:
            async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
                ready = json.loads(await ws.recv())
                assert ready["type"] == "ready"
                await ws.send(json.dumps({"type": "clear_all_data", "confirm": True, "id": "1"}))
                while True:
                    frame = json.loads(await ws.recv())
                    if frame.get("type") == "ok":
                        clear_result.update(frame["data"])
                        break
        finally:
            await srv.stop()

    asyncio.run(run())
    db.close()

    assert not (home / "credentials").exists()
    assert not (home / "pairing.json").exists()
    assert not (legacy / "claude.json").exists()
    assert clear_result == {
        "cleared": True,
        "partial": False,
        "database_cleared": True,
        "filesystem_cleared": True,
        "warnings": [],
    }


@pytest.mark.asyncio
async def test_clear_all_reports_permission_error_after_database_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collie_core.db import CollieDB
    from collie_core.ipc.server import CollieIPCServer

    home = tmp_path / "home"
    monkeypatch.setenv("COLLIE_HOME", str(home))
    pairing_path = home / "pairing.json"
    pairing_path.parent.mkdir(parents=True)
    pairing_path.write_text("{}", encoding="utf-8")

    db = CollieDB(home / "collie.db")
    db.create_conversation("must be cleared")
    server = CollieIPCServer(db, legacy_oauth_root=tmp_path / "legacy-oauth")
    original_unlink = Path.unlink

    def guarded_unlink(path: Path, *args, **kwargs) -> None:
        if path == pairing_path:
            raise PermissionError("pairing file is locked")
        original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", guarded_unlink)
    try:
        result = await server._cmd_clear_all_data(None, {"confirm": True})

        assert result["cleared"] is False
        assert result["partial"] is True
        assert result["database_cleared"] is True
        assert result["filesystem_cleared"] is False
        assert result["warnings"] == [
            {
                "scope": "filesystem",
                "target": str(pairing_path),
                "error": "PermissionError: pairing file is locked",
            }
        ]
        assert db.list_conversations(include_archived=True) == []
        assert pairing_path.exists()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_clear_all_database_failure_skips_filesystem_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collie_core.db import CollieDB
    from collie_core.ipc.server import CollieIPCServer

    home = tmp_path / "home"
    monkeypatch.setenv("COLLIE_HOME", str(home))
    credential = home / "credentials" / "oauth-claude.bin"
    credential.parent.mkdir(parents=True)
    credential.write_bytes(b"still-here")
    legacy_root = tmp_path / "legacy-oauth"
    legacy_token = legacy_root / "auth" / "claude.json"
    legacy_token.parent.mkdir(parents=True)
    legacy_token.write_text("{}", encoding="utf-8")

    db = CollieDB(home / "collie.db")
    db.create_conversation("must remain")
    server = CollieIPCServer(db, legacy_oauth_root=legacy_root)

    def fail_clear() -> None:
        raise RuntimeError("database is busy")

    monkeypatch.setattr(db, "clear_all", fail_clear)
    try:
        result = await server._cmd_clear_all_data(None, {"confirm": True})

        assert result["cleared"] is False
        assert result["partial"] is False
        assert result["database_cleared"] is False
        assert result["filesystem_cleared"] is False
        assert result["warnings"] == [
            {
                "scope": "database",
                "target": str(db.path),
                "error": "RuntimeError: database is busy",
            }
        ]
        assert len(db.list_conversations(include_archived=True)) == 1
        assert credential.exists()
        assert legacy_token.exists()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_desktop_oauth_refresh_restart_and_stream_cancel(fake_dpapi_store, monkeypatch):
    """Exercise desktop provider resolution, the OAuth helper and live session owner offline."""
    import socket
    import time

    from nanobot.providers import openai_codex_provider as codex
    from nanobot.providers.base import LLMResponse, LLMUsage
    from oauth_cli_kit import OAuthToken, flow

    from collie_core.db import CollieDB
    from collie_core.runtime import CollieRuntime

    root = fake_dpapi_store
    for name in ("HOME", "USERPROFILE", "COLLIE_HOME", "COLLIE_OAUTH_ROOT"):
        monkeypatch.setenv(name, str(root))
    monkeypatch.setattr(socket.socket, "connect", lambda *args: pytest.fail("external connection"))
    _, storage = collie_auth._codex_provider_and_storage()
    storage.save(OAuthToken("expired", "old-refresh", 1, "fixture"))
    refreshed = OAuthToken("rotated", "new-refresh", int(time.time() * 1000) + 3600000, "fixture")
    refreshes = []

    def refresh(value, provider, proxy):
        refreshes.append(value)
        return refreshed

    monkeypatch.setattr(flow, "_refresh_token", refresh)
    monkeypatch.setattr(codex, "get_codex_token", lambda **kw: pytest.fail("CLI credential"))
    requests = []
    deltas = []
    streaming = asyncio.Event()

    async def send(url, headers, body, **kwargs):
        assert headers["Authorization"] == "Bearer rotated"
        assert headers["chatgpt-account-id"] == "fixture"
        requests.append(json.dumps(body))
        if len(requests) == 2:
            await kwargs["on_content_delta"]("partial")
            streaming.set()
            await asyncio.Event().wait()
        answer = f"answer-{len(requests)}"
        await kwargs["on_content_delta"](answer)
        return LLMResponse(content=answer, usage=LLMUsage.reported(input_tokens=7, output_tokens=4))

    async def stream(delta):
        deltas.append(delta)

    monkeypatch.setattr(codex, "_request_codex", send)
    for step in (1, 2):
        db = CollieDB(root / "collie.db")
        if step == 1:
            db.configure_provider_candidate_record(
                "desktop-oauth",
                name="ChatGPT",
                auth_type="chatgpt-oauth",
                model=collie_auth.CODEX_DEFAULT_MODEL,
                runtime_name="openai_codex",
                protocol="openai",
                api_base=None,
                secret_name="openai_codex",
            )
        runtime = CollieRuntime(db=db, port=0)

        async def chat(text):
            return await runtime._chat(
                text, conversation_id="refresh-fixture", on_stream=stream, on_progress=None
            )

        try:
            assert (await runtime._configure())["configured"]
            if step == 1:
                assert (await chat("initial-marker")).content == "answer-1"
                assert storage.load() == refreshed
                task = asyncio.create_task(chat("cancel-marker"))
                await asyncio.wait_for(streaming.wait(), 10)
                key = runtime._desktop_session_key("refresh-fixture")
                assert await runtime.loop.cancel_session(key) == 1
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert not runtime.loop.desktop_admission.tasks(key)
            else:
                assert (await chat("next-marker")).content == "answer-3"
                assert "initial-marker" in requests[-1] and "answer-1" in requests[-1]
                assert "partial" not in requests[-1]
            assert db.usage_this_month("desktop-oauth") == {"messages": step, "tokens": 11 * step}
        finally:
            await runtime._shutdown_loop()
            db.close()
    assert refreshes == ["old-refresh"]
    assert deltas == ["answer-1", "partial", "answer-3"]


async def test_late_refresh_cannot_restore_signed_out_account(fake_dpapi_store, monkeypatch):
    from oauth_cli_kit import OAuthToken, flow

    monkeypatch.setenv("COLLIE_OAUTH_ROOT", str(fake_dpapi_store))
    _, storage = collie_auth._codex_provider_and_storage()
    storage.save(OAuthToken("expired", "old-refresh", 1, "fixture"))
    started, release = threading.Event(), threading.Event()

    def refresh(*args):
        started.set()
        assert release.wait(5)
        return OAuthToken("late", "late-refresh", 9999999999999, "fixture")

    monkeypatch.setattr(flow, "_refresh_token", refresh)
    task = asyncio.create_task(asyncio.to_thread(collie_auth.oauth_status, "chatgpt"))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        collie_auth.logout_provider("chatgpt")
    finally:
        release.set()
    assert not (await task)["signed_in"]
    assert storage.load() is None


async def test_status_and_chat_share_one_oauth_rotation(fake_dpapi_store, monkeypatch):
    from oauth_cli_kit import OAuthToken, flow

    monkeypatch.setenv("COLLIE_OAUTH_ROOT", str(fake_dpapi_store))
    _, storage = collie_auth._codex_provider_and_storage()
    storage.save(OAuthToken("expired", "old-refresh", 1, "fixture"))
    refreshed = OAuthToken("current", "rotated", 9999999999999, "fixture")
    started, release, chat_started = threading.Event(), threading.Event(), threading.Event()
    refreshes = []

    def refresh(value, *_args):
        refreshes.append(value)
        started.set()
        assert release.wait(5)
        return refreshed

    def chat():
        chat_started.set()
        return collie_auth.get_chatgpt_token()

    monkeypatch.setattr(flow, "_refresh_token", refresh)
    status = asyncio.create_task(asyncio.to_thread(collie_auth.oauth_status, "chatgpt"))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        token = asyncio.create_task(asyncio.to_thread(chat))
        assert await asyncio.to_thread(chat_started.wait, 5)
    finally:
        release.set()
    assert (await status)["signed_in"]
    assert await token == refreshed
    assert storage.load() == refreshed
    assert refreshes == ["old-refresh"]
