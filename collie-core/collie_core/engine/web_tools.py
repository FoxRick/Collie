"""Construct Collie's reviewed web tools without enabling engine discovery."""

from __future__ import annotations

from contextlib import asynccontextmanager

import httpx
from nanobot.agent.tools.base import Tool
from nanobot.agent.tools.context import ToolContext
from nanobot.agent.tools.web import WebFetchTool as _UpstreamFetch
from nanobot.agent.tools.web import WebSearchTool
from nanobot.execution.http import open_redirected_get
from nanobot.security.network import PinnedDNSAsyncTransport, httpx_env_proxy_mounts


def _fetch_client_kwargs(proxy: str | None, timeout: float) -> dict:
    """Keep public-only validation on direct and proxy routes at every hop.

    A proxy still controls final DNS resolution and must enforce its own
    egress policy. Require a public local resolution even with a proxy.
    """
    kwargs = {"timeout": timeout, "trust_env": False}
    if proxy:
        inner = httpx.AsyncHTTPTransport(proxy=httpx.Proxy(proxy), trust_env=False)
        kwargs["transport"] = PinnedDNSAsyncTransport(inner=inner, public_only=True)
    else:
        kwargs["transport"] = PinnedDNSAsyncTransport(public_only=True)
        mounts = httpx_env_proxy_mounts()
        if mounts:
            kwargs["mounts"] = {
                pattern: PinnedDNSAsyncTransport(inner=transport, public_only=True)
                if transport is not None
                else None
                for pattern, transport in mounts.items()
            }
    return kwargs


class WebFetchTool(_UpstreamFetch):
    """Reuse upstream extraction and redirect handling with Collie's transport policy."""

    @asynccontextmanager
    async def _open_page(self, url: str, *, timeout: float):
        async with (
            httpx.AsyncClient(
                headers={"User-Agent": self.user_agent},
                **_fetch_client_kwargs(self.proxy, timeout),
            ) as client,
            open_redirected_get(client, url, check_target=self._check_target) as page,
        ):
            yield page


def build_web_tools(loop, config) -> tuple[Tool, ...]:
    """Return raw tools for GovernedRegistry, never a separately executable registry."""
    # Do not load settings from a user's unrelated nanobot home on each call.
    ctx = ToolContext(
        config=loop.tools_config, workspace=str(loop.workspace), network=config.network
    )
    if not ctx.config.web.enable:
        return ()
    search = WebSearchTool.create(ctx)
    fetch = WebFetchTool.create(ctx)
    # A remote reader forwards the URL to another party. Preserve explicit
    # configuration, while a new desktop profile uses local extraction.
    if "use_jina_reader" not in ctx.config.web.fetch.model_fields_set:
        fetch.config = ctx.config.web.fetch.model_copy(update={"use_jina_reader": False})
    return search, fetch
