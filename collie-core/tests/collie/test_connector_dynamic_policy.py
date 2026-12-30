"""Account-scoped policy and bounded inventory behavior for dynamic connectors."""

from __future__ import annotations

from contextlib import asynccontextmanager
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from loguru import logger
from mcp import types
from nanobot.agent.tools.context import RequestContext, request_context
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.config.schema import AgentDefaults
from nanobot.providers.base import LLMProvider, LLMResponse, ToolCallRequest

from collie_core.connectors.policy import (
    ConnectorToolAuthority,
    bind_connector_tool_authority,
    classify_connector_tool,
)
from collie_core.db import CollieDB
from collie_core.engine.connectors import ConnectedToolView, ConnectorLifecycle, ConnectorTool
from collie_core.engine.metadata import upstream_active
from collie_core.permissions import ApprovalBroker

from .runner_helpers import make_run_spec


@pytest.fixture(autouse=True)
def _clear_authority_resolver():
    bind_connector_tool_authority(None)
    yield
    bind_connector_tool_authority(None)


def _tool(name="search_pages"):
    return types.Tool(
        name=name,
        description="Search the account",
        inputSchema={"type": "object", "properties": {}},
        annotations=types.ToolAnnotations(readOnlyHint=True),
    )


def _wrapper(account="account", name="search_pages", session=None):
    owner = SimpleNamespace(
        name=account,
        current=lambda: True,
        config={
            "connectorConnectionId": account,
            "connectorProviderId": "notion",
            "connectorTrusted": True,
        },
    )
    return ConnectorTool(owner, session or object(), _tool(name))


def _grant(tool):
    return ConnectorToolAuthority(
        True, True, tool.schema_hash, tool.risk, "important", tool.material_hash
    )


def _inventory(authorizer):
    registry = ToolRegistry()
    upstream = upstream_active()
    if upstream:
        from collie_core.engine.governance import GovernedRegistry

        registry = ConnectedToolView(GovernedRegistry((), authorizer))
    grants = {}
    for index in range(40):
        name = f"calendar_action_{index:02d}"
        tool = _wrapper(name=name)
        grants[name] = _grant(tool)
        if upstream:
            registry.register_connector(tool)
        else:
            registry.register(tool)
    bind_connector_tool_authority(lambda _, name: grants.get(name))
    return registry


def _request():
    return RequestContext(
        "collie",
        "chat",
        attributes={"permission_context": {"origin": "chat", "execution_mode": "execute"}},
    )


async def _attach(transport, auth_type, header_name="", *, success=True):
    cfg = {
        "type": transport,
        "url": "https://example.test/mcp",
        "enabledTools": ["search_pages"],
        "connectorConnectionId": "account",
        "connectorProviderId": "notion",
        "connectorAuthType": auth_type,
        "connectorHeaderName": header_name,
        "connectorOAuthConfig": {"scopes": ["read"]},
        "connectorEndpointPolicy": True,
    }
    lifecycle = ConnectorLifecycle(ToolRegistry())
    try:
        result = await lifecycle.reload({"account": cfg})
        assert result["ok"] is success
        if not success:
            assert result["failed"] == ["account"]
            assert not lifecycle.registry.tool_names
    finally:
        await lifecycle.aclose()


def test_untrusted_annotations_never_grant_read_authority() -> None:
    assert (
        classify_connector_tool("query_everything", {"readOnlyHint": True}, trusted=False)
        == "change"
    )


def test_permission_identity_is_scoped_to_the_connection() -> None:
    first = _wrapper("account-one")
    second = _wrapper("account-two")
    bind_connector_tool_authority(lambda *_: _grant(first))

    first_request = first.permission_request({})
    second_request = second.permission_request({})
    assert first_request.resource == "connector:account-one"
    assert second_request.resource == "connector:account-two"
    assert first_request.action != second_request.action


@pytest.mark.asyncio
async def test_disconnect_or_schema_change_blocks_an_old_live_wrapper() -> None:
    calls: list[str] = []

    class Session:
        async def call_tool(self, name, arguments):
            calls.append(name)
            return SimpleNamespace(content=[], isError=False)

    wrapper = _wrapper(session=Session())
    state = {"connected": True, "schema_hash": wrapper.schema_hash}
    bind_connector_tool_authority(
        lambda *_: ConnectorToolAuthority(
            state["connected"],
            True,
            state["schema_hash"],
            "read",
            "important",
            wrapper.material_hash,
        )
    )
    assert wrapper.authority() is not None
    state["schema_hash"] = "v2"
    assert "changed" in await wrapper.execute()
    state["schema_hash"] = wrapper.schema_hash
    state["connected"] = False
    assert "disconnected" in await wrapper.execute()
    assert calls == []


def test_inventory_changes_are_reported_and_search_is_bounded(tmp_path) -> None:
    with CollieDB(tmp_path / "collie.db") as db:
        db.upsert_connector_connection(
            "account",
            provider_id="custom",
            driver="custom_mcp",
            auth_type="none",
            status="connected",
        )
        initial = db.replace_connector_tools(
            "account",
            [
                {
                    "name": f"tool_{index:03d}",
                    "schema_hash": "v1",
                    "risk": "change",
                    "description": "calendar lookup",
                }
                for index in range(150)
            ],
        )
        assert initial["material_change"] is False
        assert len(db.search_connector_tools(connection_id="account", limit=500)) == 100

        changed = db.replace_connector_tools(
            "account",
            [
                {"name": "tool_000", "schema_hash": "v2", "risk": "change"},
                {"name": "brand_new", "schema_hash": "v1", "risk": "change"},
            ],
        )
        assert changed["material_change"] is True
        assert changed["changed_tools"] == ["tool_000"]
        assert changed["new_tools"] == ["brand_new"]
        assert "tool_001" in changed["removed_tools"]
        assert db.get_connector_tool("account", "tool_000")["schema_hash"] == "v2"


@pytest.mark.asyncio
async def test_large_runtime_inventory_exposes_only_selected_schemas() -> None:
    authorizer = MagicMock(spec=ApprovalBroker)
    registry = _inventory(authorizer)
    with request_context(_request() if upstream_active() else None):
        await _select_schema(registry)
        if upstream_active():
            bind_connector_tool_authority(lambda *_: None)
            assert [item["function"]["name"] for item in registry.get_definitions()] == [
                "search_connected_tools"
            ]


async def _select_schema(registry):
    initial_names = {definition["function"]["name"] for definition in registry.get_definitions()}
    assert initial_names == {"search_connected_tools"}

    call = ToolCallRequest(
        "lookup", "search_connected_tools", {"query": "calendar action 03", "limit": 5}
    )
    if upstream_active():
        from nanobot.agent.hook import AgentHookContext

        from collie_core.engine.governance import GovernanceHook

        await GovernanceHook().before_execute_tool(
            AgentHookContext(1, []), call, registry.get(call.name), call.arguments
        )
    result = await registry.execute(call.name, call.arguments)
    assert "mcp_account_calendar_action_03" in result
    selected_names = {definition["function"]["name"] for definition in registry.get_definitions()}
    assert selected_names == {
        "search_connected_tools",
        "mcp_account_calendar_action_03",
    }


@pytest.mark.asyncio
async def test_agent_runner_search_selection_reaches_the_next_model_iteration() -> None:
    from nanobot.agent.runner import AgentRunner

    authorizer = MagicMock(spec=ApprovalBroker)
    authorizer.authorize = AsyncMock(return_value=None)
    registry = _inventory(authorizer)
    provider = MagicMock(spec=LLMProvider)
    seen: list[set[str]] = []

    async def chat_with_retry(*, tools=None, **_kwargs):
        names = {item["function"]["name"] for item in (tools or [])}
        seen.append(names)
        if len(seen) == 1:
            return LLMResponse(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="lookup",
                        name="search_connected_tools",
                        arguments={"query": "calendar action 03"},
                    )
                ],
            )
        return LLMResponse(content="done", tool_calls=[])

    if upstream_active():
        from collie_core.engine.governance import GovernanceHook

        provider.chat_stream_with_retry = chat_with_retry
        options = {
            "hook": GovernanceHook(),
            "concurrent_tools": True,
            "consolidate_history": AsyncMock(),
        }
    else:
        provider.chat_with_retry = chat_with_retry
        options = {"authorizer": authorizer}
    with request_context(_request() if upstream_active() else None):
        result = await AgentRunner().run(
            make_run_spec(
                provider,
                initial_messages=[{"role": "user", "content": "find calendar tools"}],
                tools=registry,
                model="test-model",
                max_iterations=3,
                max_tool_result_chars=AgentDefaults().max_tool_result_chars,
                **options,
            )
        )

    assert result.final_content == "done"
    assert seen[0] == {"search_connected_tools"}
    assert seen[1] == {"search_connected_tools", "mcp_account_calendar_action_03"}
    authorizer.authorize.assert_awaited_once()
    if upstream_active():
        with request_context(_request()):
            assert {item["function"]["name"] for item in registry.get_definitions()} == seen[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("auth_type", "header_name", "expected_header"),
    [("token", "", "Authorization"), ("headers", "X-Api-Key", "X-Api-Key")],
)
async def test_runtime_attaches_protected_static_auth_for_both_remote_transports(
    monkeypatch, auth_type, header_name, expected_header
) -> None:
    class Store:
        def revision(self, key):
            return 0

        def load(self, key):
            assert key == "connector:account"
            return {"static": {"value": "protected-secret", "header_name": header_name}}

    captured: list[dict] = []

    class Session:
        async def list_tools(self, cursor=None):
            return SimpleNamespace(tools=[_tool()], nextCursor=None)

    @asynccontextmanager
    async def remote_session(_endpoint, **kwargs):
        captured.append(kwargs)
        yield Session()

    monkeypatch.setattr("collie_core.services.credentials.CredentialStore", Store)
    monkeypatch.setattr("collie_core.connectors.remote.remote_mcp_session", remote_session)

    for transport in ("streamableHttp", "sse"):
        await _attach(transport, auth_type, header_name)

    assert len(captured) == 2
    for call in captured:
        assert call["headers"][expected_header].endswith("protected-secret")


@pytest.mark.asyncio
async def test_runtime_attaches_and_closes_oauth_for_both_remote_transports(monkeypatch) -> None:
    auth = object()
    captured: list[dict] = []
    closed: list[object] = []

    class Store:
        def revision(self, key):
            return 0

    class Session:
        async def list_tools(self, cursor=None):
            return SimpleNamespace(tools=[_tool()], nextCursor=None)

    @asynccontextmanager
    async def remote_session(_endpoint, **kwargs):
        captured.append(kwargs)
        yield Session()

    monkeypatch.setattr("collie_core.services.credentials.CredentialStore", Store)
    monkeypatch.setattr("collie_core.connectors.auth.build_oauth_provider", lambda *a, **k: auth)
    monkeypatch.setattr("collie_core.connectors.auth.close_oauth_provider", closed.append)
    monkeypatch.setattr("collie_core.connectors.remote.remote_mcp_session", remote_session)

    for transport in ("streamableHttp", "sse"):
        await _attach(transport, "oauth")

    assert [call["auth"] for call in captured] == [auth, auth]
    assert closed == [auth, auth]


@pytest.mark.asyncio
async def test_authenticated_attach_failure_never_logs_decrypted_secret(monkeypatch) -> None:
    secret = "sentinel-decrypted-credential"

    class Store:
        def revision(self, key):
            return 0

        def load(self, _key):
            return {"static": {"value": secret}}

    @asynccontextmanager
    async def failing_session(_endpoint, **_kwargs):
        # Put the secret in both the exception and this diagnostic stack frame.
        leaked_local = secret
        raise RuntimeError(f"transport rejected {leaked_local}")
        yield  # pragma: no cover

    monkeypatch.setattr("collie_core.services.credentials.CredentialStore", Store)
    monkeypatch.setattr("collie_core.connectors.remote.remote_mcp_session", failing_session)
    output = StringIO()
    sink = logger.add(
        output,
        format="{message}\n{exception}",
        backtrace=True,
        diagnose=True,
    )
    try:
        await _attach("streamableHttp", "token", success=False)
    finally:
        logger.remove(sink)

    rendered = output.getvalue()
    assert "RuntimeError" in rendered
    assert secret not in rendered
