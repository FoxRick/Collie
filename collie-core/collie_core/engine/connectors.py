"""Collie-owned MCP lifecycle. Pass raw ConnectorManager configs before engine parsing."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from copy import deepcopy
from typing import Any

from loguru import logger
from nanobot.agent.tools import mcp
from nanobot.agent.tools.base import Tool, ToolResult
from nanobot.agent.tools.context import current_request_context
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.security.network import env_proxy_applies_to_url, httpx_env_proxy_mounts

# Keep the engine-specific stream and naming conventions behind this boundary.
filter_progress = mcp._filter_malformed_mcp_progress_notifications
normalize_tool_name = mcp._sanitize_mcp_tool_name
__all__ = [
    "ConnectorLifecycle",
    "ConnectedToolView",
    "ConnectorTool",
    "reload_servers",
    "close_servers",
    "filter_progress",
    "normalize_tool_name",
    "env_proxy_applies_to_url",
    "httpx_env_proxy_mounts",
]


class ConnectorTool(mcp.MCPToolWrapper):
    """Bind one negotiated definition to its account, session and live grant."""

    _plugin_discoverable = False

    def __init__(self, owner: _Connection, session: Any, definition: Any):
        from collie_core.connectors.policy import cached_tool, connector_tool_material_hash

        cfg = owner.config
        options = {}
        if hasattr(mcp, "MCPServerInfo"):
            options["server_info"] = mcp.MCPServerInfo(name=owner.name)
        super().__init__(session, owner.name, definition, cfg.get("toolTimeout", 30), **options)
        self.owner = owner
        self.account = cfg["connectorConnectionId"]
        self.provider = cfg["connectorProviderId"]
        trusted = cfg.get("connectorTrusted") is True
        metadata = cached_tool(
            definition,
            trusted=trusted,
            overrides=cfg.get("connectorToolOverrides", {}) if trusted else {},
        )
        self.risk = metadata["risk"]
        self.schema_hash = metadata["schema_hash"]
        self.material_hash = connector_tool_material_hash(
            definition.name,
            definition.inputSchema,
            definition.description,
            getattr(definition, "annotations", None),
            self.risk,
        )

    @property
    def read_only(self) -> bool:
        return self.risk == "read"

    def authority(self, *, explain=False):
        from collie_core.connectors.policy import current_connector_tool_authority

        grant = (
            current_connector_tool_authority(self.account, self._original_name)
            if self.owner.current()
            else None
        )
        if not grant or not grant.connected:
            return ToolResult.error("(This connection was disconnected.)") if explain else None
        if (
            grant.enabled
            and grant.schema_hash == self.schema_hash
            and grant.risk == self.risk
            and grant.material_hash == self.material_hash
        ):
            return grant
        return ToolResult.error("(This tool changed. Refresh it.)") if explain else None

    def permission_request(self, params: dict[str, Any]):
        from collie_core.permissions.classifier import redact_parameters
        from collie_core.permissions.models import PermissionRequest, Risk, Scope

        grant = self.authority()
        level = grant.risk if grant else "destructive"
        preference = grant.approval_preference if grant else "every_time"
        risk = {"read": Risk.READ, "destructive": Risk.DESTRUCTIVE}.get(level, Risk.EXTERNAL_WRITE)
        return PermissionRequest(
            action=f"connector.{self.account}.{self._original_name}",
            resource=f"connector:{self.account}",
            risk=risk,
            summary=f"Use {self.provider} to {self._original_name.replace('_', ' ')}",
            reversible=level not in {"important", "destructive"},
            data_leaving_device=(self.provider,) if risk == Risk.EXTERNAL_WRITE else (),
            suggested_scope=Scope.SERVICE if risk == Risk.READ else Scope.ONCE,
            redacted_parameters=redact_parameters(params),
            hard_approval=(
                preference == "every_time"
                or level in {"important", "destructive"}
                or (preference == "changes" and level != "read")
            ),
        )

    async def execute(self, **kwargs: Any):
        # Check inside the timeout, with no scheduling gap before dispatch. Never
        # replay an ambiguous write based on hints supplied by a remote server.
        try:
            async with asyncio.timeout(self._tool_timeout):
                decision = self.authority(explain=True)
                if isinstance(decision, ToolResult):
                    return decision
                result = await self._session.call_tool(self._original_name, arguments=kwargs)
                if self.authority() is None:
                    return ToolResult.error("(Connection changed. The action may have run.)")
                rendered = self._render_call_result(result.content, kwargs)
                return ToolResult.error(rendered) if result.isError else rendered
        except Exception:
            return ToolResult.error("(The connection failed. The action may have run.)")


_DIRECT_SCHEMA_LIMIT = 32


class _ConnectedSearch(Tool):
    """Select schemas for the current turn without dispatching an MCP operation."""

    _plugin_discoverable = False
    name = "search_connected_tools"
    description = (
        "Find enabled connected tools by account or capability. Matching schemas "
        "become available on the next step. This search does not run the tools."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 8},
        },
        "required": ["query"],
    }
    read_only = True

    def __init__(self):
        self.catalog: dict[str, ConnectorTool] = {}
        self.selection = ContextVar("collie_connector_selection", default=None)

    def selected(self, disabled):
        request = current_request_context()
        current = self.selection.get()
        if current is None or current[0] is not request or current[1] != disabled:
            current = (request, disabled, {})
            self.selection.set(current)
        return current[2]

    async def execute(self, **kwargs):
        parts = str(kwargs.get("query") or "").lower().split()
        if not parts:
            return ToolResult.error("Please say what connected capability you want to find.")
        limit = max(1, min(10, int(kwargs.get("limit") or 8)))
        # A read may run in a child task with a copied request. Mutate the
        # selection created before the model request, never a process-wide set.
        current = self.selection.get()
        if current is None:
            return ToolResult.error("No connected tool search is active.")
        _, disabled, selected = current
        selected.clear()
        for name, tool in sorted(self.catalog.items()):
            if name in disabled:
                continue
            label = tool.owner.config.get("connectorAccountLabel", "")
            text = f"{name} {tool.description} {tool.provider} {label}".lower()
            if all(part in text for part in parts) and tool.authority() is not None:
                selected[name] = tool
                if len(selected) == limit:
                    break
        if not selected:
            return "No enabled connected tools matched that search."
        return "Selected connected tools: " + ", ".join(selected)


class ConnectedToolView(ToolRegistry):
    """Bound the schemas presented by the live, governed 0.5.1 registry."""

    def __init__(self, source, search=None):
        super().__init__()
        self.source = source
        self.disabled_names = source.disabled_names
        self.search = search or _ConnectedSearch()

    def excluding(self, disabled):
        return ConnectedToolView(self.source.excluding(disabled), self.search) if disabled else self

    def register_connector(self, tool):
        self.source.register_connector(tool)
        self.search.catalog[tool.name] = tool
        if len(self.search.catalog) == _DIRECT_SCHEMA_LIMIT + 1:
            self.source.register_connector(self.search)

    def unregister_connector(self, tool):
        self.source.unregister_connector(tool)
        if self.search.catalog.get(tool.name) is tool:
            del self.search.catalog[tool.name]
            if len(self.search.catalog) == _DIRECT_SCHEMA_LIMIT:
                self.source.unregister_connector(self.search)

    def register(self, tool):
        self.source.register(tool)

    def unregister(self, name):
        self.source.unregister(name)

    def get(self, name):
        return self.source.get(name)

    @property
    def tool_names(self):
        return self.source.tool_names

    def __len__(self):
        return len(self.source)

    def get_definitions(self):
        catalog = self.search.catalog
        if len(catalog) <= _DIRECT_SCHEMA_LIMIT:
            return self.source.get_definitions()
        selected = self.search.selected(self.disabled_names)
        direct = sorted(name for name in self.tool_names if name not in catalog)
        direct.extend(
            name
            for name, tool in selected.items()
            if catalog.get(name) is tool and tool.authority() is not None and self.has(name)
        )
        return [self.get(name).to_schema() for name in direct]


class _Connection:
    """One task enters and exits all MCP SDK / AnyIO contexts."""

    def __init__(self, lifecycle: ConnectorLifecycle, name: str, config: dict):
        self.lifecycle = lifecycle
        self.name = name
        self.config = deepcopy(config)
        self.key = "connector:" + config["connectorConnectionId"]
        self.store = lifecycle.credentials
        self.revision = self.store.revision(self.key)
        self.tools: list[ConnectorTool] = []
        self.ready = asyncio.Event()
        self.stop = asyncio.Event()
        self.task = asyncio.create_task(self.run())

    def current(self):
        return not self.stop.is_set() and self.store.revision(self.key) == self.revision

    def revoke(self):
        if self.stop.is_set():
            return
        self.stop.set()
        if self.tools:
            self.lifecycle.publish(self.tools, remove=True)
        if not self.ready.is_set() and self.task is not asyncio.current_task():
            self.task.cancel()
        self.ready.set()

    @asynccontextmanager
    async def session(self):
        from collie_core.connectors.auth import build_oauth_provider, close_oauth_provider
        from collie_core.connectors.remote import remote_mcp_session

        cfg = self.config
        private = cfg.get("connectorAllowPrivateNetwork") is True
        kind = cfg["connectorAuthType"]
        headers = {}
        auth = None
        if kind in {"token", "headers"}:
            static = (self.store.load(self.key) or {}).get("static", {})
            secret = static.get("value")
            if not secret or not isinstance(secret, str):
                raise ValueError("Missing credential")
            if kind == "token":
                headers["Authorization"] = f"Bearer {secret}"
            else:
                headers[cfg["connectorHeaderName"]] = secret
        elif kind == "oauth":
            settings = cfg["connectorOAuthConfig"]
            auth = build_oauth_provider(
                cfg["connectorConnectionId"],
                cfg["url"],
                self.store,
                scopes=tuple(settings.get("scopes") or ()),
                interactive=False,
                allow_private_network=private,
                write_allowed=self.current,
                registration=settings.get("oauth_registration") or "automatic",
                client_id=settings.get("client_id"),
                redirect_uri=settings.get("redirect_uri"),
                issuer=settings.get("issuer"),
                resource=settings.get("resource"),
                client_metadata_url=settings.get("client_metadata_url"),
            )
        elif kind != "none":
            raise ValueError("Unsupported authentication")
        try:
            async with remote_mcp_session(
                cfg["url"],
                transport=cfg["type"],
                headers=headers,
                auth=auth,
                allow_private_network=private,
                server_name=self.name,
            ) as session:
                yield session
        finally:
            if auth is not None:
                close_oauth_provider(auth)

    async def run(self):
        from collie_core.connectors.remote import discover_all_tools

        try:
            if not self.current():
                return
            async with self.session() as session:
                definitions = await discover_all_tools(session)
                if not self.current():
                    return
                enabled = set(self.config["enabledTools"])
                for definition in definitions:
                    if "*" not in enabled and definition.name not in enabled:
                        continue
                    tool = ConnectorTool(self, session, definition)
                    if tool.authority() is None:
                        continue
                    self.tools.append(tool)
                if self.tools:
                    try:
                        self.lifecycle.publish(self.tools)
                    except Exception:
                        # Withdraw partial registrations before transport teardown yields.
                        self.revoke()
                        raise
                self.ready.set()
                await self.stop.wait()
        except Exception as exc:
            # Never include exception text, a traceback or authenticated request material.
            logger.warning("Connector session failed ({})", type(exc).__name__)
        finally:
            self.revoke()


class ConnectorLifecycle:
    def __init__(self, registry, credentials=None):
        from collie_core.services.credentials import CredentialStore

        self.registry = registry
        self.credentials = credentials or CredentialStore()
        self.connections: dict[str, _Connection] = {}
        self.closed = False

    def publish(self, tools, *, remove=False):
        registry = self.registry
        # GovernedRegistry owns the permission wrapper and identity check.
        # Its generic register() intentionally suppresses discovery.
        if hasattr(registry, "register_connector"):
            apply = registry.unregister_connector if remove else registry.register_connector
            for tool in tools:
                apply(tool)
            return
        for tool in tools:
            if remove:
                if registry.get(tool.name) is tool:
                    registry.unregister(tool.name)
            else:
                if registry.get(tool.name) is not None:
                    raise ValueError("Connector tool name conflict")
                registry.register(tool)
                if registry.get(tool.name) is not tool:
                    raise ValueError("Connector registration rejected")

    async def reload(self, servers: dict[str, dict]):
        if self.closed:
            return {"ok": False, "requires_restart": True}
        retiring = []
        for name, connection in list(self.connections.items()):
            if connection.config != servers.get(name) or not connection.current():
                connection.revoke()
                retiring.append(self.connections.pop(name).task)
        started = {}
        for name, cfg in servers.items():
            if name not in self.connections:
                self.connections[name] = started[name] = _Connection(self, name, cfg)
        pending = {name: self.connections[name] for name in servers}
        try:
            await asyncio.gather(*(c.ready.wait() for c in pending.values()))
            await asyncio.gather(*retiring, return_exceptions=True)
        except asyncio.CancelledError:
            for connection in started.values():
                connection.revoke()
            await asyncio.gather(
                *retiring, *(c.task for c in started.values()), return_exceptions=True
            )
            raise
        failed = sorted(name for name, c in pending.items() if not c.current())
        return {"ok": not failed and not self.closed, "failed": failed}

    async def aclose(self):
        self.closed = True
        connections = list(self.connections.values())
        self.connections.clear()
        for connection in connections:
            connection.revoke()
        await asyncio.gather(*(c.task for c in connections), return_exceptions=True)


async def reload_servers(state, registry, next_servers):
    """Use the fork's existing owner when present. Supply raw configs on Next."""
    if hasattr(state, "_mcp_stacks") and hasattr(mcp, "reload_servers"):
        from nanobot.config.schema import MCPServerConfig

        return await mcp.reload_servers(
            state,
            registry,
            {name: MCPServerConfig.model_validate(cfg) for name, cfg in next_servers.items()},
        )
    if getattr(state, "_collie_connectors_closed", False):
        return {"ok": False, "requires_restart": True}
    lifecycle = getattr(state, "_collie_connectors", None)
    if lifecycle is None:
        if hasattr(registry, "register_connector") and not isinstance(registry, ConnectedToolView):
            registry = state.tools = ConnectedToolView(registry)
        lifecycle = state._collie_connectors = ConnectorLifecycle(registry)
    return await lifecycle.reload(next_servers)


async def close_servers(state):
    """Close the Next owner before disposing the loop. Fork shutdown owns its stacks."""
    state._collie_connectors_closed = True
    lifecycle = getattr(state, "_collie_connectors", None)
    if lifecycle is not None:
        await lifecycle.aclose()
