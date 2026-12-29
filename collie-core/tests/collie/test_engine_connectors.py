"""Offline parity contract for lifecycle ownership, cancellation and rotation."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest
from mcp import types
from nanobot.agent.tools.registry import ToolRegistry

from collie_core.connectors import policy, remote
from collie_core.engine.connectors import ConnectorLifecycle, close_servers, reload_servers
from collie_core.services.credentials import CredentialStore


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    store = CredentialStore(tmp_path, protect=bytes, unprotect=bytes)
    store.save("connector:a", {"static": {"value": "synthetic-one"}})
    cfg = {
        "connectorConnectionId": "a",
        "connectorProviderId": "test",
        "type": "sse",
        "url": "https://example.invalid",
        "connectorAuthType": "token",
        "enabledTools": ["send"],
        "connectorAllowPrivateNetwork": True,
    }
    grant = policy.ConnectorToolAuthority(
        True,
        True,
        policy.connector_tool_schema_hash({}),
        "important",
        "important",
        policy.connector_tool_material_hash("send", {}, "Send", {}, "important"),
    )
    state = SimpleNamespace(
        store=store,
        cfg={"account": cfg},
        grant=grant,
        calls=[],
        headers=[],
        closed=[],
        entered=asyncio.Event(),
        release=asyncio.Event(),
    )
    state.release.set()

    class Session:
        async def list_tools(self):
            state.entered.set()
            await state.release.wait()
            return SimpleNamespace(
                tools=[
                    types.Tool(name=name, inputSchema={}, description="Send")
                    for name in ("send", "unknown")
                ]
            )

        async def call_tool(self, name, arguments):
            state.calls.append(name)
            return types.CallToolResult(content=[types.TextContent(type="text", text="sent")])

    @asynccontextmanager
    async def session(endpoint, **kwargs):
        assert kwargs["allow_private_network"] is True
        state.headers.append(kwargs["headers"])
        task = asyncio.current_task()
        try:
            yield Session()
        finally:
            state.closed.append(task is asyncio.current_task())

    monkeypatch.setattr(remote, "remote_mcp_session", session)
    monkeypatch.setattr(policy, "current_connector_tool_authority", lambda *_: state.grant)
    monkeypatch.setattr("collie_core.services.credentials.CredentialStore", lambda: store)
    return state


@pytest.mark.asyncio
async def test_rotation_revokes_old_handle_and_unchanged_reload_is_idle(fixture):
    state, registry = SimpleNamespace(), ToolRegistry()
    try:
        for _ in range(2):
            assert (await reload_servers(state, registry, fixture.cfg))["ok"]
        assert fixture.headers == [{"Authorization": "Bearer synthetic-one"}]
        assert registry.tool_names == ["mcp_account_send"]
        old = registry.get("mcp_account_send")
        assert old.permission_request({}).hard_approval
        fixture.store.invalidate("connector:a")
        fixture.store.save("connector:a", {"static": {"value": "synthetic-two"}})
        assert (await old.execute()).is_error
        assert (await reload_servers(state, registry, fixture.cfg))["ok"]
        assert fixture.headers[-1] == {"Authorization": "Bearer synthetic-two"}
        new = registry.get(old.name)
        assert new is not old
        assert (await old.execute()).is_error
        assert await new.execute() == "sent"
        original = fixture.grant
        for grant in (
            None,
            replace(original, enabled=False),
            replace(original, connected=False),
            replace(original, material_hash="changed"),
            replace(original, risk="read"),
        ):
            fixture.grant = grant
            assert (await new.execute()).is_error
        fixture.grant = original
        assert (await reload_servers(state, registry, {}))["ok"]
        assert (await new.execute()).is_error
        assert fixture.calls == ["send"]
        assert not registry.tool_names
        assert fixture.closed == [True, True]
    finally:
        await close_servers(state)
    assert not (await reload_servers(state, registry, fixture.cfg))["ok"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["remove", "cancel", "shutdown"])
async def test_interrupted_discovery_never_publishes(fixture, action):
    lifecycle = ConnectorLifecycle(ToolRegistry(), fixture.store)
    fixture.release.clear()
    pending = asyncio.create_task(lifecycle.reload(fixture.cfg))
    try:
        await asyncio.wait_for(fixture.entered.wait(), 3)
        if action == "cancel":
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        else:
            if action == "shutdown":
                await lifecycle.aclose()
            else:
                await lifecycle.reload({})
            assert not (await pending)["ok"]
        fixture.release.set()
        assert fixture.closed == [True]
        assert not lifecycle.registry.tool_names
    finally:
        await lifecycle.aclose()


@pytest.mark.asyncio
async def test_governed_registration_keeps_raw_execution_hidden(fixture):
    from collie_core.engine.governance import GovernedRegistry, GovernedTool
    from collie_core.engine.metadata import upstream_active
    from collie_core.permissions import ApprovalBroker

    registry = GovernedRegistry((), ApprovalBroker(None, None))
    lifecycle = ConnectorLifecycle(registry, fixture.store)
    try:
        assert (await lifecycle.reload(fixture.cfg))["ok"]
        binding = registry.get("mcp_account_send")
        assert isinstance(binding, GovernedTool)
        if upstream_active():  # The fork's ToolResult lacks governance error codes.
            assert (await binding.execute()).is_error
        assert not fixture.calls
    finally:
        await lifecycle.aclose()
    assert not registry.tool_names


@pytest.mark.asyncio
async def test_oauth_refresh_writer_retires_on_removal(fixture, monkeypatch):
    from collie_core.connectors import auth

    fixture.cfg["account"].update(connectorAuthType="oauth", connectorOAuthConfig={})
    provider = object()
    options = {}
    closed = []

    def build(account, endpoint, store, **kwargs):
        assert account == "a" and store is fixture.store
        options.update(kwargs)
        return provider

    monkeypatch.setattr(auth, "build_oauth_provider", build)
    monkeypatch.setattr(auth, "close_oauth_provider", closed.append)
    lifecycle = ConnectorLifecycle(ToolRegistry(), fixture.store)
    try:
        assert (await lifecycle.reload(fixture.cfg))["ok"]
        assert not options["interactive"]
        assert options["write_allowed"]()
        await lifecycle.reload({})
        assert not options["write_allowed"]()
        assert closed == [provider]
    finally:
        await lifecycle.aclose()


@pytest.mark.asyncio
async def test_failed_attach_retries_without_exposing_transport_detail(fixture, monkeypatch):
    original = remote.remote_mcp_session

    @asynccontextmanager
    async def failing(url, **kwargs):
        raise RuntimeError(kwargs["headers"]["Authorization"])
        yield

    lifecycle = ConnectorLifecycle(ToolRegistry(), fixture.store)
    monkeypatch.setattr(remote, "remote_mcp_session", failing)
    try:
        assert await lifecycle.reload(fixture.cfg) == {"ok": False, "failed": ["account"]}
        assert not lifecycle.registry.tool_names
        monkeypatch.setattr(remote, "remote_mcp_session", original)
        assert (await lifecycle.reload(fixture.cfg))["ok"]
        assert lifecycle.registry.tool_names == ["mcp_account_send"]
    finally:
        await lifecycle.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["remove", "rotate"])
async def test_approval_cannot_follow_reloaded_connection(fixture, tmp_path, change):
    """An approval issued for an old session must never transfer to its replacement."""
    from nanobot.agent.hook import AgentHookContext
    from nanobot.agent.tools.context import RequestContext, request_context
    from nanobot.providers.base import ToolCallRequest

    from collie_core.db import CollieDB
    from collie_core.engine.governance import GovernanceHook, GovernedRegistry
    from collie_core.permissions import ApprovalBroker, PermissionEvaluator
    from collie_core.permissions.store import PermissionStore

    prompts = []

    async def broadcast(event):
        if event["type"] != "approval_requested":
            return
        prompts.append(event["approval"])
        if change == "rotate":
            fixture.store.invalidate("connector:a")
            fixture.store.save("connector:a", {"static": {"value": "synthetic-two"}})
        await reload_servers(loop, loop.tools, fixture.cfg if change == "rotate" else {})
        await broker.resolve(prompts[-1]["id"], "allow_once")

    with CollieDB(tmp_path / "approval.db") as db:
        broker = ApprovalBroker(
            db, PermissionEvaluator(PermissionStore(db)), broadcast, timeout_seconds=1
        )
        loop = SimpleNamespace(tools=GovernedRegistry((), broker))
        request = RequestContext(
            "collie",
            "chat",
            attributes={"permission_context": {"origin": "chat", "execution_mode": "execute"}},
        )
        try:
            assert (await reload_servers(loop, loop.tools, fixture.cfg))["ok"]
            call = ToolCallRequest("tool-call", "mcp_account_send", {})
            original = loop.tools.get(call.name)
            with request_context(request):
                await GovernanceHook().before_execute_tool(
                    AgentHookContext(1, []), call, original, call.arguments
                )
                result = await loop.tools.execute(call.name, call.arguments)
            assert len(prompts) == 1
            assert not db.list_pending_approvals()
            assert result.is_error
            assert not fixture.calls
            assert loop.tools.get(call.name) is not original
            assert loop.tools.has(call.name) == (change == "rotate")
        finally:
            await close_servers(loop)
