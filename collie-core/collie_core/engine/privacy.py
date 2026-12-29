"""Protect raw computer tool traffic at nanobot's model, progress and storage seams."""

from __future__ import annotations

from contextlib import nullcontext
from copy import copy
from dataclasses import replace

from nanobot.agent.context_governance import ContextGovernor, HistorySummary
from nanobot.agent.runner import AgentRunner
from nanobot.agent.tools.base import ToolResult
from nanobot.agent.tools.context import current_request_context, request_context

from collie_core.computer.privacy import (
    OMITTED,
    compact_computer_context,
    has_computer,
    redact_computer_history,
)


def _redact(value):
    return redact_computer_history(value) if has_computer(value) else value


def clean_draft(session, checkpoint=None):
    """Replace draft fields only. Never mutate the runner's active messages or owner baseline."""
    if not session.policy.persist:
        return checkpoint
    payload = [session.messages, session.metadata, checkpoint]
    safe = _redact(payload)
    if safe is not payload:
        session.messages, session.metadata, checkpoint = safe
        # Native state is opaque and may retain a second copy of tool traffic.
        session.provider_state = None
    elif session.provider_state and has_computer(session.provider_state.to_private_record()):
        session.provider_state = None
    return checkpoint


def save_offline(manager, session):
    snapshot = copy(session)
    clean_draft(snapshot)
    manager.save(snapshot)
    session.revision, session.persisted = snapshot.revision, snapshot.persisted


def progress_context(context):
    """Keep original arguments for authorization and execution only."""
    if not any(call.name == "computer" for call in context.tool_calls):
        return context
    safe = replace(
        context,
        tool_calls=list(context.tool_calls),
        tool_results=list(context.tool_results),
        tool_events=list(context.tool_events),
    )
    for i, call in enumerate(context.tool_calls):
        if call.name != "computer":
            continue
        safe.tool_calls[i] = replace(call, arguments={})
        if i < len(safe.tool_results):
            safe.tool_results[i] = OMITTED
        if i < len(safe.tool_events):
            safe.tool_events[i] = {**safe.tool_events[i], "detail": OMITTED}
    return safe


class _PrivateProgress:
    def __init__(self, hook):
        self.hook = hook

    def __getattr__(self, name):
        return getattr(self.hook, name)

    async def before_execute_tools(self, context):
        await self.hook.before_execute_tools(progress_context(context))

    async def on_tool_execution_event(self, context):
        await self.hook.on_tool_execution_event(progress_context(context))

    async def on_provider_tool_event(self, context, event):
        if event.get("name") == "computer":
            event = {**event, "arguments": {}, "result": None, "error": None}
        await self.hook.on_provider_tool_event(context, event)

    async def on_execute_tool_error(self, context, tool_call, tool, params, error):
        if tool_call.name == "computer":
            denied = getattr(error, "error_code", None) == "permission_denied"
            params, error = (
                {},
                ToolResult.error(
                    "Computer action failed.", error_code="permission_denied" if denied else None
                ),
            )
        await self.hook.on_execute_tool_error(context, tool_call, tool, params, error)


class _ComputerGovernor(ContextGovernor):
    @staticmethod
    def normalize_tool_result(config, tool_call_id, tool_name, result):
        if tool_name == "computer":
            # Never use the generic large-result path, which writes a spill file.
            return result
        return ContextGovernor.normalize_tool_result(config, tool_call_id, tool_name, result)

    def prepare_for_model(self, config, messages):
        return super().prepare_for_model(config, compact_computer_context(messages))

    async def prepare_request(self, state, messages, *, tool_definitions, transcript=None):
        if has_computer(messages):
            # A cached provider continuation can still include a stale observation.
            state.conversation.replace_transcript(transcript or messages)
        return await super().prepare_request(
            state, messages, tool_definitions=tool_definitions, transcript=transcript
        )


class _DesktopRunner(AgentRunner):
    def __init__(self):
        super().__init__()
        self.context_governor = _ComputerGovernor()

    async def run(self, spec):
        async def summarize(rows, measured):
            safe = _redact(rows)
            return await spec.consolidate_history(safe, measured if safe is rows else None)

        async def summarize_native(state, rows):
            if has_computer(rows) or has_computer(state.to_private_record()):
                # Provider-native summaries are opaque. Rebuild from portable safe rows.
                summary = await summarize(rows, None)
                if isinstance(summary, HistorySummary):
                    # A partial summary cannot replace the full native boundary.
                    return summary.text if not summary.retained else None
                return summary
            return await spec.consolidate_provider_compaction(state, rows)

        protected = replace(
            spec,
            hook=_PrivateProgress(spec.hook) if spec.hook else None,
            consolidate_history=summarize if spec.consolidate_history else None,
            consolidate_provider_compaction=(
                summarize_native if spec.consolidate_provider_compaction else None
            ),
        )
        ctx = current_request_context()
        with request_context(replace(ctx, log_content=False)) if ctx else nullcontext():
            return await super().run(protected)


def install_computer_privacy(loop):
    """Install before accepting turns. Reject an unsupported storage or runner contract."""
    from .sessions import DesktopSessionManager

    if type(loop.runner) is not AgentRunner or not isinstance(loop.sessions, DesktopSessionManager):
        raise RuntimeError("Computer control requires Collie's protected runner and sessions.")
    for owner, methods in (
        (ContextGovernor, ("normalize_tool_result", "prepare_for_model", "prepare_request")),
        (AgentRunner, ("run", "_emit_checkpoint")),
        (
            loop.sessions.durable.state,
            ("checkpoint_view", "finish_turn", "prepare_input", "restore_interruption"),
        ),
    ):
        if any(not callable(getattr(owner, name, None)) for name in methods):
            raise RuntimeError("This engine does not expose the required privacy controls.")
    loop.runner = _DesktopRunner()
