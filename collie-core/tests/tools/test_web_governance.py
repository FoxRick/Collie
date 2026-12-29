"""Exercise the Collie approval boundary and the actual upstream web tools offline."""

import json
import socket
from types import SimpleNamespace

import httpx
import pytest
from nanobot.agent.hook import AgentHookContext, AgentTurnHookContext
from nanobot.agent.tools.context import RequestContext, request_context
from nanobot.agent.tools.execution import execute_tool_calls
from nanobot.config.schema import Config
from nanobot.providers.base import ToolCallRequest

from collie_core.db import CollieDB
from collie_core.engine.governance import GovernedRegistry, governance_hook
from collie_core.engine.web_tools import build_web_tools
from collie_core.permissions import ApprovalBroker, PermissionEvaluator
from collie_core.permissions.store import PermissionStore


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    for name in ("USERPROFILE", "HOME", "COLLIE_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    config = Config.for_new_profile()
    loop = SimpleNamespace(tools_config=config.tools, workspace=tmp_path)
    return loop, config


def test_web_config_and_proxy_are_bound_to_desktop(desktop):
    loop, config = desktop
    config.network.proxy = "http://proxy.example:8080"
    config.tools.web.user_agent = "Collie test"
    search, fetch = build_web_tools(loop, config)
    assert search.name == "web_search" and fetch.name == "web_fetch"
    assert search.read_only and fetch.read_only
    assert search.proxy is fetch.proxy is None
    assert not fetch.config.use_jina_reader
    config.tools.web.use_proxy = True
    config.tools.web.fetch.use_jina_reader = True
    search, fetch = build_web_tools(loop, config)
    assert search.proxy == fetch.proxy == config.network.proxy
    assert search.user_agent == fetch.user_agent == "Collie test"
    assert fetch.config.use_jina_reader
    config.tools.web.enable = False
    assert build_web_tools(loop, config) == ()


@pytest.mark.asyncio
async def test_guarded_search_and_fetch_follow_live_web_read_rules(desktop, monkeypatch):
    loop, config = desktop
    requests = []

    class OfflineSearch:
        def __init__(self, **kwargs):
            pass

        def text(self, query, max_results):
            requests.append(query)
            return [{"title": "Found", "href": "https://example.org/news", "body": "content"}]

    async def respond(self, request):
        requests.append(str(request.url))
        return httpx.Response(200, text="fixture article")

    def resolve(*args):
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))]

    monkeypatch.setattr("ddgs.DDGS", OfflineSearch)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr("collie_core.engine.web_tools.httpx_env_proxy_mounts", lambda: {})
    db = CollieDB(loop.workspace / "fixture.db")
    broker = ApprovalBroker(db, PermissionEvaluator(PermissionStore(db)), timeout_seconds=0.2)
    registry = GovernedRegistry(build_web_tools(loop, config), broker)
    request = RequestContext(
        "collie",
        "chat",
        attributes={"permission_context": {"execution_mode": "plan", "origin": "chat"}},
    )
    calls = [
        ToolCallRequest("search", "web_search", {"query": "fixture search"}),
        ToolCallRequest("fetch", "web_fetch", {"url": "https://example.org/news"}),
    ]

    async def dispatch():
        results = []

        async def record(batch):
            results.extend(batch)

        with request_context(request):
            await execute_tool_calls(
                registry,
                calls,
                concurrent=False,
                external_lookup_counts={},
                workspace_violation_counts={},
                hook=governance_hook(AgentTurnHookContext()),
                context=AgentHookContext(1, []),
                on_settled=record,
            )
        return results

    try:
        for call in calls:
            assert (await registry.execute(call.name, call.arguments)).is_error
        assert requests == []
        search, fetch = await dispatch()
        assert search.event["status"] == fetch.event["status"] == "ok"
        assert "Found" in search.result
        assert json.loads(fetch.result)["untrusted"] is True
        assert requests == [
            "fixture search",
            "https://example.org/news",
            "https://example.org/news",
        ]
        db.add_approval_rule(
            action="web.read", resource_pattern="*", effect="deny", scope_type="global"
        )
        requests.clear()
        denied = await dispatch()
        assert len(denied) == 2
        assert all(item.event["error_code"] == "permission_denied" for item in denied)
        assert requests == []
        assert not db.list_pending_approvals()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_signed_url_skips_remote_reader_even_when_enabled(desktop, monkeypatch):
    loop, config = desktop
    config.tools.web.fetch.use_jina_reader = True
    _, fetch = build_web_tools(loop, config)
    destinations = []

    def resolve(*args):
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))]

    async def respond(self, request):
        destinations.append(request.url.host)
        return httpx.Response(200, text="fixture")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    monkeypatch.setattr("collie_core.engine.web_tools.httpx_env_proxy_mounts", lambda: {})
    result = await fetch.execute(url="https://example.org/page?signature=fixture")
    assert json.loads(result)["extractor"] == "raw"
    assert destinations == ["example.org", "example.org"]
