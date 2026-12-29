"""Bind upstream calls to Collie's live approval policy at the point of use."""

from __future__ import annotations

import asyncio
import json
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import asdict, dataclass, fields, replace
from typing import Any

from nanobot.agent.hook import AgentHook, AgentHookContext, AgentTurnHookContext
from nanobot.agent.tools.base import Tool, ToolResult
from nanobot.agent.tools.context import RequestContext, current_request_context, request_context
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.providers.base import ToolCallRequest

from collie_core.permissions import ApprovalBroker, ExecutionContext, PermissionDeniedError


@dataclass(frozen=True)
class _Invocation:
    task: asyncio.Task
    request: RequestContext
    permission: dict[str, Any]
    tool: GovernedTool
    call: ToolCallRequest
    call_id: str
    params: dict[str, Any]
    arguments: str


_pending: ContextVar[_Invocation | None] = ContextVar("collie_invocation", default=None)


def _snapshot(params: dict[str, Any]) -> str:
    # Keep JSON types distinct (True == 1 in Python).
    return json.dumps(params, sort_keys=True, allow_nan=False)


def _permission(request: RequestContext) -> dict[str, Any] | None:
    # Desktop's process_direct bridge groups trusted values under collie_metadata.
    attributes = request.attributes
    if "permission_context" in attributes:
        return attributes["permission_context"]
    return attributes.get("collie_metadata", {}).get("permission_context")


class GovernanceHook(AgentHook):
    """Capture identity only. Upstream can swallow hook errors, so absence denies."""

    async def before_execute_tool(
        self,
        context: AgentHookContext,
        tool_call: ToolCallRequest,
        tool: Tool | None,
        params: dict[str, Any],
    ) -> None:
        _pending.set(None)
        request = current_request_context()
        task = asyncio.current_task()
        if request is None or task is None or not isinstance(tool, GovernedTool):
            return
        permission = _permission(request)
        if not isinstance(permission, dict) or not tool_call.id or tool.name != tool_call.name:
            return
        _pending.set(
            _Invocation(
                task,
                request,
                deepcopy(permission),
                tool,
                tool_call,
                tool_call.id,
                params,
                _snapshot(params),
            )
        )


def governance_hook(context: AgentTurnHookContext) -> GovernanceHook:
    return GovernanceHook()


def _execution_context(invocation: _Invocation, child: bool) -> ExecutionContext:
    request, data = invocation.request, invocation.permission
    if data.get("execution_mode") not in ("execute", "plan") or not data.get("origin"):
        raise PermissionDeniedError("Missing execution mode or origin.")
    if data.get("origin") == "shared" and not data.get("shared_session_id"):
        raise PermissionDeniedError("Missing shared identity.")
    if data.get("origin") == "routine" and not data.get("routine_id"):
        raise PermissionDeniedError("Missing routine identity.")
    values = {f.name: data[f.name] for f in fields(ExecutionContext) if f.name in data}
    values["conversation_id"] = data.get("conversation_id") or request.chat_id
    project = getattr(request.workspace_scope, "project_path", None) or request.workspace
    if project:
        values["project_path"] = str(project)
    if data.get("execution_posture", "inherit") not in ("read_only", "inherit"):
        raise PermissionDeniedError("Unknown execution posture.")
    for key in ("approve_all_for_run", "publication_authorized"):
        if not isinstance(data.get(key, False), bool):
            raise PermissionDeniedError("Invalid approval flag.")
    if child or data["origin"] == "subagent":
        own_run = data["origin"] == "subagent" and request.turn_id == data.get("run_id")
        values.update(
            origin="subagent",
            execution_posture=data.get("execution_posture", "read_only"),
            approve_all_for_run=False,
            plan_id=None,
            plan_version=None,
            publication_authorized=False,
            run_id=data.get("run_id") if own_run or data.get("shared_session_id") else None,
        )
    return ExecutionContext(**values)


class GovernedTool(Tool):
    """Expose the original schema but never the unguarded execution entry point."""

    def __init__(self, tool: Tool, registry: GovernedRegistry):
        self._tool = tool
        self._name = tool.name
        self._registry = registry

    @property
    def name(self) -> str:
        return self._name

    def runtime_context_provider(self):
        provider = getattr(self._tool, "runtime_context_provider", None)
        return provider() if provider else None

    @property
    def description(self) -> str:
        return self._tool.description

    @property
    def parameters(self) -> dict[str, Any]:
        return self._tool.parameters

    @property
    def read_only(self) -> bool:
        return self._tool.read_only

    @property
    def concurrency_safe(self) -> bool:
        return self._tool.concurrency_safe

    @property
    def exclusive(self) -> bool:
        return self._tool.exclusive

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        return self._tool.validate_params(params)

    async def execute(self, **kwargs: Any) -> Any:
        invocation = _pending.get()
        _pending.set(None)
        denied = ToolResult.error("This action was not authorized.", error_code="permission_denied")
        if (
            invocation is None
            or invocation.tool is not self
            or invocation.task is not asyncio.current_task()
        ):
            return denied

        def current() -> bool:
            return (
                self._registry.get(self.name) is self
                and self._tool.name == self.name == invocation.call.name
                and invocation.call.id == invocation.call_id
                and current_request_context() is invocation.request
                and _permission(invocation.request) == invocation.permission
                and _snapshot(invocation.params) == invocation.arguments
                and _snapshot(kwargs) == invocation.arguments
            )

        try:
            if not current():
                return denied
            context = _execution_context(invocation, self._registry.child)
            broker = self._registry.authorizer
            if context.shared_session_id and broker.context_validator is None:
                return denied
            params = deepcopy(kwargs)
            call = replace(invocation.call, arguments=params)
            # Older Collie tools read metadata during both classification and execution.
            # Never let inbound message metadata supply any of their authority.
            permission = {**invocation.permission, **asdict(context)}
            request = replace(
                invocation.request,
                metadata={**invocation.request.metadata, "permission_context": permission},
                attributes={**invocation.request.attributes, "permission_context": permission},
            )
            with request_context(request):
                await broker.authorize(context, call, self._tool, params)
            if not current() or _snapshot(params) != invocation.arguments:
                return denied
        except PermissionDeniedError as exc:
            return ToolResult.error(str(exc), error_code="permission_denied")
        except Exception:
            # No exception detail from policy/storage in model-visible results.
            return denied
        with request_context(request):
            try:
                return await self._tool.execute(**params)
            except Exception:
                # Upstream echoes uncaught exception text to both events and the model.
                return ToolResult.error(
                    "I couldn't confirm whether this action finished. Check before retrying."
                )


class GovernedRegistry(ToolRegistry):
    """Construct separately for each allowed tool set, including child runners."""

    def __init__(
        self, approved: tuple[Tool, ...], authorizer: ApprovalBroker, *, child: bool = False
    ):
        super().__init__()
        if not isinstance(authorizer, ApprovalBroker):
            raise TypeError("Governed tools require an ApprovalBroker")
        self.authorizer = authorizer
        self.child = child
        self.suppressed: set[str] = set()
        self.replace_approved(approved)

    def replace_approved(self, approved: tuple[Tool, ...]) -> None:
        """Install a complete host snapshot and retire all outstanding bindings."""
        bindings = {}
        for tool in approved:
            if not tool.name or tool.name in bindings or isinstance(tool, GovernedTool):
                raise ValueError("Invalid or duplicate Collie tool")
            bindings[tool.name] = GovernedTool(tool, self)
        for name in self.tool_names:
            self.unregister(name)
        for binding in bindings.values():
            super().register(binding)

    def register(self, tool: Tool) -> None:
        # Discovery cannot extend the allowlist or replace a governed binding.
        self.suppressed.add(tool.name)

    def register_connector(self, tool: Tool) -> None:
        """Install one explicit, negotiated instance from ConnectorLifecycle."""
        if not tool.name or self.has(tool.name) or isinstance(tool, GovernedTool):
            raise ValueError("Invalid or duplicate connector tool")
        super().register(GovernedTool(tool, self))

    def unregister_connector(self, tool: Tool) -> None:
        """Late teardown of an older session must leave its replacement alone."""
        binding = self.get(tool.name)
        if isinstance(binding, GovernedTool) and binding._tool is tool:
            self.unregister(tool.name)
