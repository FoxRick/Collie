"""Desktop direct-turn bridge for the bundled loop and the pinned wheel."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from inspect import signature

from nanobot.agent.context import ContextBuilder
from nanobot.agent.hook import AgentHook


class _DesktopResponse(AgentHook):
    """A resumed stream can also mean a retry, length recovery or tool call."""

    def __init__(self, callback):
        super().__init__(reraise=True)
        self.callback = callback

    def finalize_content(self, context, content):
        # The wheel logs the finalized diagnostic on a failed turn. Leave
        # only the separately computed public category, never the HTTP body.
        if context.response is not None and context.response.finish_reason == "error":
            return None
        return content

    async def on_stream_end(self, context, *, resuming):
        response = context.response
        if (
            self.callback is not None
            and resuming
            and not context.stream_continues_current_message
            and response is not None
            and response.finish_reason == "stop"
            and not response.tool_calls
            and response.content
        ):
            await self.callback(response.content)


class CollieContextBuilder(ContextBuilder):
    """Shared model input comes only from the canonical, published conversation."""

    def build_transcript(self, transcript, *, channel=None, **kwargs):
        if channel != "shared-private":
            return super().build_transcript(transcript, channel=channel, **kwargs)

        from nanobot.agent.tools.context import current_request_context

        request = current_request_context()
        metadata = request.attributes["message_metadata"]
        history = [
            {
                "role": item["role"],
                "content": f"[Author: {item.get('author_id') or 'unknown'}]\n{item.get('content') or ''}",
            }
            for item in metadata["published_history"]
            if item.get("role") in {"user", "assistant"} and not item.get("deleted")
        ]
        if metadata["audience_mode"] == "private_result":
            return super().build_transcript(
                replace(transcript, history=history, session_summary=None),
                channel=channel,
                **kwargs,
            )
        messages = [
            {
                "role": "system",
                "content": (
                    "You are Collie, helping in a shared conversation. Use only the published "
                    "conversation content provided in this prompt. Do not infer or reveal personal "
                    "memory, private workspace instructions, credentials, local paths, tool details, "
                    "or private drafts. Publish only a result the requester explicitly authorized "
                    "for this audience."
                ),
            },
            *history,
        ]
        if transcript.current_message:
            messages.append({"role": "user", "content": transcript.current_message})
        return messages


async def process_direct(loop, content: str, **options):
    """Pass desktop options to legacy fixtures or host-only wheel attributes."""
    direct = loop.process_direct
    if "attributes" not in signature(direct).parameters:
        return await direct(content, **options)

    from nanobot.bus.outbound_events import TurnFailureNotice
    from nanobot.session.manager import SessionPolicy

    metadata = deepcopy(options.pop("message_metadata", None) or {})
    permission = deepcopy(options.pop("permission_context", None) or {})
    scope = options.pop("workspace_scope", None)
    metadata.pop("permission_context", None)
    metadata.pop("workspace_scope", None)
    options["attributes"] = {
        "permission_context": permission,
        "message_metadata": metadata,
        "workspace_scope": deepcopy(scope),
    }
    if "turn_kind" in metadata:
        options["attributes"]["turn_kind"] = metadata["turn_kind"]
    if getattr(loop, "commands", None) and loop.commands.command_name(content.strip()):
        raise ValueError("Engine commands aren't available in desktop chats.")
    if options.get("channel") == "shared-private":
        if (
            not isinstance(loop.context, CollieContextBuilder)
            or not options.get("session_key", "").startswith("shared-private:")
            or permission.get("origin") != "shared"
            or metadata.get("audience_mode") not in {"shared", "private_result"}
            or metadata["audience_mode"] != permission.get("audience_mode")
            or not isinstance(metadata.get("published_history"), list)
            or options.get("tools") is None
        ):
            raise ValueError("Shared turns require a private session and canonical history.")
        options["ephemeral"] = True
        options["_run_extra_hooks_for_ephemeral"] = True

    persist = options.pop("persist_user_message", True)
    if options.get("ephemeral") or not persist:
        options["ephemeral"] = True
        # DesktopSessionManager owns multi-turn RAM history. Detached wheel
        # fixtures without that owner must explicitly disable checkpoint writes.
        key = options.get("session_key")
        if key in getattr(loop.sessions, "temporary", {}):
            policy = loop.sessions.temporary[key].policy
            if policy.persist or policy.log_content:
                raise ValueError("Private session is not ready.")
        else:
            options["_session_policy"] = SessionPolicy(persist=False, log_content=False)
    superseded = options.pop("on_superseded_response", None)
    if not options.get("ephemeral"):
        options["hooks"] = [*(options.get("hooks") or []), _DesktopResponse(superseded)]
    outbound = await direct(content, **options)
    # 0.5.1 only supplies the legacy stop metadata for ephemeral turns.
    event = getattr(outbound, "event", None)
    if isinstance(event, TurnFailureNotice) and event.failure_kind == "model":
        outbound.metadata["_stop_reason"] = "error"
    return outbound
