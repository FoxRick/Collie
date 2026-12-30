"""AgentHook that records every turn + tool call via RunRecorder.

Registered as a per-turn hook factory on the AgentLoop (the same pattern
as ``create_file_edit_activity_hook``) so every turn kind — chat, plan,
routine, cron, automation, subagent — is recorded with zero edits to the
nanobot orchestration core.

All recorder calls are fire-and-forget: they enqueue onto a dedicated
writer thread and return immediately, so SQLite writes (and their
redaction work) never run on — or stall — the event loop.
"""

from __future__ import annotations

import time
from typing import Any

from collie_core.db import CollieDB, new_id
from collie_core.engine.hooks import (
    HAS_MODEL_REQUEST_HOOK,
    AgentHook,
    AgentHookContext,
    AgentRunHookContext,
    AgentTurnHookContext,
    AgentTurnHookFactory,
    ToolCallRequest,
    TurnUsage,
)
from collie_core.permissions.classifier import classify_tool
from collie_core.telemetry.prompt_hashes import (
    current_config_hash,
    current_tool_schema_hash,
    hash_system_prompt,
)
from collie_core.telemetry.recorder import RunRecorder

# Mirrors MemoryStore._INTERNAL_HISTORY_SESSION_PREFIXES (cron:, dream:)
# plus Collie's routine key prefix.
_INTERNAL_TURN_KINDS = (
    ("cron:", "cron"),
    ("dream:", "automation"),
    ("routine:", "routine"),
)

_KNOWN_TURN_KINDS = {"chat", "plan", "routine", "cron", "subagent", "automation"}
_FETCH_REDACTED = "[web fetch details omitted]"


class ChatUsage(AgentHook):
    """Accumulate reported tokens for one personal chat, including continuation runs."""

    def __init__(self) -> None:
        super().__init__()
        self.tokens = 0
        self.incomplete = False

    async def after_run(self, context: AgentRunHookContext) -> None:
        usage = TurnUsage.read(context.usage)
        self.tokens += max(0, usage.reported)
        if usage.reported <= 0 or usage.estimated or context.error:
            self.incomplete = True


def turn_kind_for_session_key(session_key: str | None) -> str:
    """Map an engine session key to a ``turn_events.turn_kind`` value."""
    if session_key:
        for prefix, kind in _INTERNAL_TURN_KINDS:
            if session_key.startswith(prefix):
                return kind
    return "chat"


def conversation_id_for_session_key(session_key: str | None) -> str | None:
    """Desktop conversations use ``collie:<conversation_id>`` engine keys."""
    if session_key and session_key.startswith("collie:"):
        return session_key[len("collie:") :]
    return None


def resolve_turn_kind(session_key: str | None, metadata: dict[str, Any] | None = None) -> str:
    """Resolve the turn kind from metadata first, then the session key.

    Subagents pass an explicit ``turn_kind`` hint; routines dispatch via
    ``permission_context.origin == "routine"`` (their session key is a
    plain ``collie:`` desktop key). Everything else falls back to the
    session-key prefixes.
    """
    hint = (metadata or {}).get("turn_kind")
    if hint in _KNOWN_TURN_KINDS:
        return hint
    permission_context = (metadata or {}).get("permission_context") or {}
    if permission_context.get("origin") == "routine" or permission_context.get("routine_id"):
        return "routine"
    if permission_context.get("execution_mode") == "plan":
        return "plan"
    return turn_kind_for_session_key(session_key)


class TelemetryHook(AgentHook):
    """Record one agent turn and its tool calls (fire-and-forget)."""

    def __init__(
        self,
        recorder: RunRecorder,
        *,
        session_key: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        super().__init__()
        self._recorder = recorder
        self._session_key = session_key
        self._metadata = dict(metadata or {})
        self._turn_id: str | None = None
        self._turn_started: float = 0.0
        self._finished = False
        self._tool_count = 0
        self._model_calls = 0
        self._no_action_turns = 0
        self._tool_ids: dict[str, str] = {}
        self._tool_starts: dict[str, float] = {}
        self._has_web_fetch = False

    # -- run lifecycle ---------------------------------------------------------

    async def before_run(self, context: AgentRunHookContext) -> None:
        self._turn_id = new_id()
        self._turn_started = time.monotonic()
        # Hash what the model actually received: the assembled system-role
        # messages at run start (the rendered prompt), plus the live loop's
        # tool schemas and config. Hashes are stable fingerprints — never
        # secrets — but the rendered prompt they summarize must not be logged.
        system_prompts = [
            str(message.get("content") or "")
            for message in context.messages
            if message.get("role") == "system"
        ]
        self._recorder.start_turn(
            turn_id=self._turn_id,
            session_key=self._session_key,
            conversation_id=conversation_id_for_session_key(self._session_key),
            turn_kind=resolve_turn_kind(self._session_key, self._metadata),
            prompt_hash=hash_system_prompt(system_prompts) if system_prompts else None,
            tool_schema_hash=current_tool_schema_hash(),
            config_hash=current_config_hash(),
        )

    async def after_run(self, context: AgentRunHookContext) -> None:
        await self._finish_turn(context)

    async def on_error(self, context: AgentRunHookContext) -> None:
        await self._finish_turn(context, forced_status="error")

    async def on_finally(self, context: AgentRunHookContext) -> None:
        if self._turn_id is not None and not self._finished:
            status = "cancelled" if context.stop_reason == "cancelled" else "stopped"
            await self._finish_turn(context, forced_status=status)
        # Turns that died mid-tool leave running rows behind — mark them.
        for tool_id in list(self._tool_ids.values()):
            self._recorder.finish_tool(
                tool_id=tool_id,
                turn_id=self._turn_id or "",
                tool_name="unknown",
                status="error",
                error_message="Interrupted before completion.",
            )
        self._tool_ids.clear()

    # -- tool lifecycle ----------------------------------------------------------

    async def before_model_request(self) -> None:
        # Upstream can issue multiple requests within one iteration.
        self._model_calls += 1

    async def before_iteration(self, context: AgentHookContext) -> None:
        if not HAS_MODEL_REQUEST_HOOK:
            self._model_calls += 1

    async def after_iteration(self, context: AgentHookContext) -> None:
        if not context.tool_calls and not context.final_content:
            self._no_action_turns += 1

    async def before_execute_tool(
        self,
        context: AgentHookContext,
        tool_call: ToolCallRequest,
        tool: Any,
        params: Any,
    ) -> None:
        if self._turn_id is None:
            return
        tool_id = new_id()
        self._tool_ids[tool_call.id] = tool_id
        self._tool_starts[tool_call.id] = time.monotonic()
        self._tool_count += 1
        action, resource, params = self._tool_metadata(tool, tool_call, params)
        self._recorder.start_tool(
            tool_id=tool_id,
            turn_id=self._turn_id,
            tool_name=getattr(tool_call, "name", "") or "",
            params=params,
            action=action,
            resource=resource,
        )

    async def after_execute_tool(
        self,
        context: AgentHookContext,
        tool_call: ToolCallRequest,
        tool: Any,
        params: Any,
        result: Any,
    ) -> None:
        await self._finish_tool(tool_call, status="ok", result=result)

    async def on_execute_tool_error(
        self,
        context: AgentHookContext,
        tool_call: ToolCallRequest,
        tool: Any,
        params: Any,
        error: Any,
    ) -> None:
        # Upstream wraps the authorized tool itself, so broker denials reach
        # this hook instead of the fork-specific on_tool_blocked callback.
        status = "denied" if getattr(error, "error_code", None) == "permission_denied" else "error"
        await self._finish_tool(tool_call, status=status, error_message=str(error))

    async def on_tool_blocked(
        self,
        context: AgentHookContext,
        tool_call: ToolCallRequest,
        tool: Any,
        params: Any,
        status: str,
        reason: str,
    ) -> None:
        """Record a tool that never executed (denied / prep / lookup block)."""
        if self._turn_id is None:
            return
        self._tool_count += 1
        action, resource, params = self._tool_metadata(tool, tool_call, params)
        if tool_call.name == "web_fetch":
            reason = _FETCH_REDACTED
        self._recorder.blocked_tool(
            tool_id=new_id(),
            turn_id=self._turn_id,
            tool_name=getattr(tool_call, "name", "") or "",
            status=status,
            reason=reason,
            params=params,
            action=action,
            resource=resource,
        )

    # -- internals -----------------------------------------------------------------

    def _tool_metadata(
        self, tool: Any, tool_call: ToolCallRequest, params: Any
    ) -> tuple[str | None, str | None, Any]:
        """Classify original arguments, then omit sensitive fields before enqueueing."""
        try:
            request = classify_tool(tool, tool_call.name, params or {})
            action, resource = request.action, request.resource
        except Exception:
            action, resource = None, None
        if tool_call.name == "web_fetch":
            self._has_web_fetch = True
            return action, None, _FETCH_REDACTED
        return action, resource, params

    async def _finish_turn(
        self, context: AgentRunHookContext, *, forced_status: str | None = None
    ) -> None:
        if self._turn_id is None or self._finished:
            return
        self._finished = True
        if forced_status is not None:
            status = forced_status
        elif context.error is not None:
            status = "error"
        elif context.stop_reason == "cancelled":
            status = "cancelled"
        elif context.stop_reason in (None, "completed"):
            status = "ok"
        else:
            # Incomplete terminal reasons: max_iterations, tool_error,
            # empty_final_response, ...
            status = "stopped"
        usage = TurnUsage.read(context.usage)
        self._recorder.finish_turn(
            turn_id=self._turn_id,
            status=status,
            error_message=_FETCH_REDACTED
            if self._has_web_fetch and context.error
            else context.error,
            tokens_in=usage.inputs,
            tokens_out=usage.outputs,
            latency_ms=int((time.monotonic() - self._turn_started) * 1000),
            tool_count=self._tool_count,
            model_calls=self._model_calls,
            no_action_turns=self._no_action_turns,
        )

    async def _finish_tool(
        self,
        tool_call: ToolCallRequest,
        *,
        status: str,
        result: Any = None,
        error_message: str | None = None,
    ) -> None:
        tool_id = self._tool_ids.pop(tool_call.id, None)
        if tool_id is None:
            return
        started = self._tool_starts.pop(tool_call.id, time.monotonic())
        # Redirects and diagnostics may echo signed URLs outside the original arguments.
        if tool_call.name == "web_fetch":
            result = _FETCH_REDACTED
            if error_message:
                error_message = _FETCH_REDACTED
        self._recorder.finish_tool(
            tool_id=tool_id,
            turn_id=self._turn_id or "",
            tool_name=getattr(tool_call, "name", "") or "",
            status=status,
            result=result,
            error_message=error_message,
            latency_ms=int((time.monotonic() - started) * 1000),
        )


def create_telemetry_hook_factory(db: CollieDB) -> AgentTurnHookFactory:
    """Build a per-turn TelemetryHook factory bound to one shared recorder."""

    recorder = RunRecorder.for_db(db)

    def factory(context: AgentTurnHookContext) -> AgentHook | None:
        if context.ephemeral or (context.session_key or "").startswith(
            ("ghost:", "shared-private:")
        ):
            return None
        # The upstream direct-turn API carries host metadata as attributes.
        attributes = getattr(context, "attributes", {})
        metadata = dict(context.metadata)
        for key in ("turn_kind", "permission_context"):
            if key in attributes:
                metadata[key] = attributes[key]
        return TelemetryHook(
            recorder,
            session_key=context.session_key,
            metadata=metadata,
        )

    return factory
