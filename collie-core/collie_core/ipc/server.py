"""Collie IPC WebSocket server.

Localhost-only JSON protocol between the Electron shell and the Python core.

Client -> server commands (JSON objects; ``type`` + optional ``id``):
- ``ping``                     -> ``pong``
- ``get_status``               -> core status (provider, model, counts)
- ``get_subagent_activity``    -> live + recently settled subagent roster only
- ``transcribe``               -> local English microphone dictation
- ``chat``                     -> start an agent turn; streams events back
- ``stop``                     -> note a stop request for a conversation
- ``new_conversation`` / ``list_conversations`` / ``get_messages`` /
  ``rename_conversation`` / ``delete_conversation`` / ``search_messages``
- ``get_settings`` / ``set_setting``
- ``set_api_key``              -> inject provider secret (memory only)
- ``configure``                -> rebuild the agent with current settings
- ``get_profile`` / ``get_people`` / ``get_dates`` (Settings -> Memory tab)
- ``get_memory_journal`` (recent memory mutations, newest first)
- ``list_connector_catalog`` / ``list_connector_connections`` /
  ``begin_connector_auth`` / ``test_connector`` / ``update_connector`` /
  ``remove_connector`` (consumer connector directory and lifecycle)
- ``list_services`` / ``connect_service`` / ``disconnect_service``
  (temporary compatibility aliases)
- ``list_subagents`` / ``create_subagent`` / ``update_subagent`` /
  ``delete_subagent`` (Settings -> Subagents tab; Collie writes the prompt
  from a plain-English description when none is given)
- ``get_messengers`` / ``set_messenger`` / ``set_messenger_secret`` /
  ``approve_pairing`` / ``deny_pairing`` / ``revoke_messenger_sender``
  (Settings -> Phone tab; Telegram/WhatsApp/Slack/Discord access)

Server -> client events:
- ``ready``    on connect
- ``ok`` / ``error`` command replies (echo ``id``)
- ``thinking`` dog-themed state for the ThinkingBar + pet
- ``delta``    streamed assistant text
- ``message``  persisted message (user echo + final assistant)
- ``messenger_qr`` / ``messenger_status`` / ``messenger_pairing``
  (Phone tab live updates)
- ``automation`` a briefing/reminder fired (name + content for OS notify)
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import inspect
import json
import os
import re
import urllib.parse
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path
from typing import Any, Literal

from loguru import logger
from websockets.asyncio.server import ServerConnection, serve

from collie_core.db import CollieDB, collie_home
from collie_core.engine.attachments import DEFAULT_WEBUI_INGRESS_POLICY, store_inbound_attachments
from collie_core.engine.file_access import (
    WorkspaceScopeError,
    set_live_local_file_scope,
    validate_local_file_access_scope_payload,
)
from collie_core.engine.metadata import engine_info
from collie_core.ipc.command_support import _bounded_list_limit
from collie_core.ipc.commands import (
    AgentCommands,
    BrowserCommands,
    CollaborationCommands,
    ComputerCommands,
    ConnectorCommands,
    CrossSessionCommands,
    FileCommands,
    MemoryCommands,
    MessengerCommands,
    NativeControlCommands,
    ProviderCommands,
    RoutineCommands,
    TemporaryChatCommands,
)
from collie_core.ipc.commands.providers import _OAuthAttemptState
from collie_core.ipc.thinking import phrase_for_state, thinking_state_for_tool
from collie_core.onboarding import (
    capture_starter_name,
    ensure_starter_conversation,
)
from collie_core.permissions.classifier import classify_tool
from collie_core.permissions.models import Risk
from collie_core.providers.storage import legacy_oauth_data_root
from collie_core.session_identity import desktop_session_key
from collie_core.voice import LocalVoiceService, VoiceInputError

__all__ = ["CollieIPCServer"]

_MAX_FRAME_BYTES = DEFAULT_WEBUI_INGRESS_POLICY.minimum_full_policy_frame_bytes()
_GENERIC_ERROR_MESSAGE = "Uh oh. That didn't go as planned. Try again?"

_MAX_PREVIEW_BYTES = 256 * 1024
_SAFE_PREVIEW_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
_PREVIEW_DATA_URL = re.compile(
    r"data:(image/(?:png|jpeg|webp|gif));base64,([A-Za-z0-9+/]*={0,2})",
    re.IGNORECASE,
)

_ATTACHMENT_ERRORS = {
    "too_many_images": "Up to four files at a time, please.",
    "too_many_videos": "One video at a time, please.",
    "too_many_attachments": "Up to four files at a time, please.",
    "total_size": "Those files are too large together. Keep the total under 24 MB.",
    "mime": "I cannot read that file type yet.",
    "size": "That file is too large. Keep each file under 6 MB.",
    "malformed": "That attachment did not arrive correctly. Try choosing it again.",
    "decode": "I could not open that attachment. Try choosing it again.",
}

_TITLE_PREFIX = re.compile(
    r"^(?:please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|"
    r"i\s+(?:want|need)\s+(?:you\s+)?to\s+)",
    re.IGNORECASE,
)

# Keys the shell may set over IPC. Everything else is written only by the
# core itself (defense-in-depth: an attacker who reaches the socket must not
# be able to flip permission or messenger settings).
_IPC_SETTABLE_SETTINGS = {
    "provider.auth",
    "provider.name",
    "provider.model",
    "provider.api_base",
    # Shell-owned account sync opt-in (docs/engineering/architecture/
    # account-cloud-sync.md). A plain boolean preference — deliberately NOT
    # guarded like permission/messenger settings, which stay core-only.
    "account.sync_enabled",
}

_ALLOWED_ORIGIN_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _branchable(message: dict) -> bool:
    return bool(
        message.get("id")
        and message.get("role") == "assistant"
        and (message.get("content") or "").strip()
        and message.get("card_type") is None
        and message.get("card_data") is None
    )


def _public_error_message(
    error: object,
    *,
    fallback: str = _GENERIC_ERROR_MESSAGE,
) -> str:
    """Return only exception text that is explicitly safe for the renderer."""
    if isinstance(error, (ValueError, VoiceInputError)):
        return str(error)
    return fallback


class _ProviderChatError(ValueError):
    """Safe recovery text for an engine turn that ended in provider failure."""


def _fallback_chat_title(content: str) -> str:
    clean = " ".join(content.strip().split())
    clean = _TITLE_PREFIX.sub("", clean).strip(" \t\r\n.,:;!?-")
    if not clean:
        return "New conversation"
    words = clean.split()
    title = " ".join(words[:8])
    if len(words) > 8 or len(title) > 48:
        title = title[:47].rstrip() + "…"
    return title[0].upper() + title[1:]


def _safe_preview_data_url(attachment: dict[str, Any]) -> str | None:
    """Return a bounded raster preview supplied by the shell, or omit it safely."""
    attachment_mime = str(attachment.get("mime") or "").strip().lower()
    if attachment_mime not in _SAFE_PREVIEW_MIMES:
        return None

    preview = attachment.get("preview_data_url")
    if not isinstance(preview, str):
        return None
    match = _PREVIEW_DATA_URL.fullmatch(preview)
    if match is None:
        return None

    encoded = match.group(2)
    max_encoded_length = ((_MAX_PREVIEW_BYTES + 2) // 3) * 4
    if not encoded or len(encoded) > max_encoded_length:
        return None
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return None
    if not decoded or len(decoded) > _MAX_PREVIEW_BYTES:
        return None
    return preview


@dataclass
class _TurnState:
    phase: Literal["queued", "stop_requested", "running", "finishing"] = "queued"
    acknowledged: asyncio.Event | None = None
    user_message: dict[str, Any] | None = None
    superseded_checklist: dict[str, Any] | None = None


class CollieIPCServer(
    CollaborationCommands,
    MemoryCommands,
    RoutineCommands,
    CrossSessionCommands,
    ProviderCommands,
    BrowserCommands,
    ComputerCommands,
    ConnectorCommands,
    FileCommands,
    TemporaryChatCommands,
    AgentCommands,
    NativeControlCommands,
    MessengerCommands,
):
    """WebSocket IPC server bridging the Electron shell to the Collie core.

    Connection handling, frame dispatch and the shared server state live here.
    The ``_cmd_<kind>`` handlers are grouped into the command modules under
    :mod:`collie_core.ipc.commands` and mixed in, so the wire contract and the
    ``getattr(self, f"_cmd_{kind}")`` dispatch are unchanged.
    """

    def __init__(
        self,
        db: CollieDB,
        *,
        host: str = "127.0.0.1",
        port: int = 3818,
        chat_runner: Callable[..., Awaitable[Any]] | None = None,
        on_set_api_key: Callable[[str, str], None] | None = None,
        on_delete_api_key: Callable[[str], None] | None = None,
        on_configure: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        on_configure_provider_candidate: (
            Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None
        ) = None,
        on_finalize_provider_candidate: (Callable[[str], Awaitable[dict[str, Any]]] | None) = None,
        on_rollback_provider_candidate: (Callable[[str], Awaitable[dict[str, Any]]] | None) = None,
        status_provider: Callable[[], dict[str, Any]] | None = None,
        activity_provider: Callable[[], dict[str, Any]] | None = None,
        service_manager: Any = None,
        subagent_loader: Any = None,
        prompt_writer: Callable[[str, str], Awaitable[str]] | None = None,
        title_generator: Callable[[str], Awaitable[str]] | None = None,
        subagents_running: Callable[[str], int] | None = None,
        subagent_canceler: Callable[[str], Awaitable[int]] | None = None,
        conversation_canceler: Callable[[str], Awaitable[int]] | None = None,
        chat_steerer: Callable[[str, str], Awaitable[bool]] | None = None,
        messenger_manager: Any = None,
        skills_workspace: Path | None = None,
        profile_store: Any = None,
        command_runner: Callable[..., Awaitable[dict[str, Any] | None]] | None = None,
        command_catalog: Callable[[], dict[str, Any]] | None = None,
        command_requires_approval: Callable[[str], bool] | None = None,
        session_target: Callable[[str], tuple[str, str]] | None = None,
        conversation_deleter: Callable[[str], Awaitable[None] | None] | None = None,
        clear_engine_history: Callable[..., Awaitable[None]] | None = None,
        profile_owner: Any = None,
        on_set_approval_preset: Callable[[str], None] | None = None,
        legacy_oauth_root: Path | None = None,
        token: str | None = None,
        dream_runner: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        gardener_runner: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        thing_store: Any = None,
        collaboration_store: Any = None,
        archive_manager: Any = None,
        shared_chat_runner: Callable[..., Awaitable[Any]] | None = None,
        collaboration_identity_binder: Callable[[str, str], None] | None = None,
        collaboration_run_controller: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        self.db = db
        self.host = host
        self.port = port
        self._chat_runner = chat_runner
        self._on_set_api_key = on_set_api_key
        self._on_delete_api_key = on_delete_api_key
        self._on_configure = on_configure
        self._on_configure_provider_candidate = on_configure_provider_candidate
        self._on_finalize_provider_candidate = on_finalize_provider_candidate
        self._on_rollback_provider_candidate = on_rollback_provider_candidate
        self._status_provider = status_provider
        self._activity_provider = activity_provider
        self._service_manager = service_manager
        self._subagent_loader = subagent_loader
        self._prompt_writer = prompt_writer
        self._title_generator = title_generator
        self._subagents_running = subagents_running
        self._subagent_canceler = subagent_canceler
        self._conversation_canceler = conversation_canceler
        self._chat_steerer = chat_steerer
        self._messenger_manager = messenger_manager
        self._skills_workspace = skills_workspace
        self._profile_store = profile_store
        self._command_runner = command_runner
        self._command_catalog = command_catalog
        self._command_requires_approval = command_requires_approval
        self._session_target = session_target
        self.native_control = None
        self._conversation_deleter = conversation_deleter
        self._clear_engine_history = clear_engine_history
        self._profile_owner = profile_owner
        self._on_set_approval_preset = on_set_approval_preset
        self._legacy_oauth_root = Path(legacy_oauth_root or legacy_oauth_data_root())
        self._token = token
        self._dream_runner = dream_runner
        self._gardener_runner = gardener_runner
        self._thing_store = thing_store
        self._collaboration_store = collaboration_store
        self._archive_manager = archive_manager
        self._shared_chat_runner = shared_chat_runner
        self._collaboration_identity_binder = collaboration_identity_binder
        self._collaboration_run_controller = collaboration_run_controller
        self._temporary_owners: dict[str, ServerConnection] = {}
        self._temporary_tasks: dict[str, asyncio.Task] = {}
        self._clients: set[ServerConnection] = set()
        self._server: Any = None
        self._branching: dict[str, tuple[str, str, asyncio.Task]] = {}
        self._command_sources: dict[asyncio.Task, str] = {}
        self.session_busy: Callable[[str], bool] | None = None
        self._branch_scopes: dict[str, dict] = {}
        self._chat_tasks: dict[str, asyncio.Task] = {}
        self._chat_commands: dict[asyncio.Task, str] = {}
        self._turns: dict[asyncio.Task, _TurnState] = {}
        self._deleting_conversations: set[str] = set()
        self._clearing_data = False
        self._command_tasks: set[asyncio.Task] = set()
        self._active_material_runs: dict[str, int] = {}
        self._background_tasks: set[asyncio.Task] = set()
        self._oauth_attempts: dict[str, _OAuthAttemptState] = {}
        self._oauth_generations: dict[str, int] = {}
        self._oauth_worker_tasks: set[asyncio.Task] = set()
        self.browser_service = None
        self.computer_service = None
        self.approval_broker: Any = None
        self._voice = LocalVoiceService()
        from collie_core.cross_session import CrossSession

        self.cross_session = CrossSession(
            db,
            self._launch_cross_session,
            lambda: set(self._chat_tasks),
        )

    # -- lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        subprotocols = [f"collie-{self._token}"] if self._token else None
        self._server = await serve(
            self._handle_connection,
            self.host,
            self.port,
            max_size=_MAX_FRAME_BYTES,
            process_request=self._authorize_handshake,
            subprotocols=subprotocols,
        )
        logger.info("Collie IPC listening on ws://{}:{}", self.host, self.port)

    async def stop(self) -> None:
        for key, owner in list(self._temporary_owners.items()):
            await self._cmd_temporary_close(owner, {"session_id": key})
        oauth_attempts = list(self._oauth_attempts.values())
        if self.browser_service is not None:
            await self.browser_service.close()
        if self.computer_service is not None:
            await self.computer_service.close()
        tasks = (
            list(self._chat_tasks.values())
            + list(self._chat_commands)
            + list(self._background_tasks)
            + list(self._command_tasks)
            + [pending[2] for pending in self._branching.values()]
        )
        oauth_tasks = list(self._oauth_worker_tasks)
        self._chat_tasks.clear()
        self._background_tasks.clear()
        self._command_tasks.clear()
        self._oauth_attempts.clear()
        self._oauth_worker_tasks.clear()
        for attempt in oauth_attempts:
            attempt.login.cancel()
        for task in tasks:
            self._cancel_turn(task)
        # A cancellation handler may be waiting to send to a stalled client.
        # Begin disconnecting clients before waiting for those handlers to exit.
        if self._server is not None:
            self._server.close()
        # Drain cancelled tasks before the caller closes the DB: a task's
        # CancelledError handler may still be mid-write.
        if tasks or oauth_tasks:
            await asyncio.gather(*tasks, *oauth_tasks, return_exceptions=True)
        if self._server is not None:
            await self._server.wait_closed()
            self._server = None

    # -- broadcast helpers ------------------------------------------------------

    async def _send(self, connection: ServerConnection, payload: dict[str, Any]) -> None:
        try:
            await connection.send(json.dumps(payload, ensure_ascii=False))
        except Exception:
            logger.debug("IPC send failed; dropping client")

    async def broadcast(self, payload: dict[str, Any]) -> None:
        if (
            payload.get("type") == "message"
            and os.getenv("COLLIE_BRANCHING") == "1"
            and self.db.can_branch(payload.get("conversation_id"))
        ):
            message = payload["message"]
            if _branchable(message):
                payload = {**payload, "message": {**message, "branchable": True}}
        raw = json.dumps(payload, ensure_ascii=False)
        for connection in list(self._clients):
            try:
                await connection.send(raw)
            except Exception:
                self._clients.discard(connection)

    async def send_thinking(self, conversation_id: str, state: str) -> None:
        await self.broadcast(
            {"type": "thinking", "conversation_id": conversation_id, **phrase_for_state(state)}
        )

    @staticmethod
    def _renderer_task(task: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in task.items() if key != "conversation_id"}

    async def _broadcast_task_state(self, task: dict[str, Any] | None) -> None:
        if task is None:
            return
        conversation_id = str(task.get("conversation_id") or "")
        if not conversation_id:
            return
        await self.broadcast(
            {
                "type": "task_state",
                "conversation_id": conversation_id,
                "task": self._renderer_task(task),
            }
        )

    async def _publish_superseded_checklist(self, task: dict[str, Any] | None) -> None:
        if task is None:
            return
        conversation_id = str(task.get("conversation_id") or "")
        message = self.db.add_message(
            conversation_id,
            "assistant",
            "I closed the earlier checklist because the approved plan is starting.",
            task_state=self._renderer_task(task),
        )
        await self.broadcast(
            {
                "type": "message",
                "conversation_id": conversation_id,
                "message": message,
            }
        )
        await self._broadcast_task_state(task)

    async def _finalize_requested_plan_change(self, run_id: str) -> dict[str, Any]:
        result = self.db.finalize_plan_change(run_id)
        if result["changed"]:
            await self.broadcast({"type": "run_failed", "run": result["run"]})
        await self._broadcast_task_state(result["task"])
        conversation_id = str(result["request"]["conversation_id"])
        message = self.db.claim_plan_change_terminal_message(run_id)
        if message is not None:
            await self.broadcast(
                {
                    "type": "message",
                    "conversation_id": conversation_id,
                    "message": message,
                }
            )
        return result

    async def _broadcast_step_update(self, run_id: str, step: dict[str, Any] | None) -> None:
        if step is None:
            return
        run = self.db.get_run(run_id)
        conversation_id = str((run or {}).get("conversation_id") or "")
        await self.broadcast(
            {
                "type": "run_step_updated",
                "conversation_id": conversation_id,
                "step": step,
            }
        )

    async def _broadcast_run_step(self, run_id: str, step: dict[str, Any] | None) -> None:
        await self._broadcast_step_update(run_id, step)
        await self._broadcast_task_state(self.db.get_run_task(run_id))

    # -- connection handling --------------------------------------------------------

    async def _authorize_handshake(self, connection: ServerConnection, request: Any) -> Any:
        """Reject handshakes that lack the per-boot token or send a foreign Origin.

        The Electron shell generates the token and passes it out-of-band via
        ``COLLIE_IPC_TOKEN``; the renderer presents it as the WebSocket
        ``Sec-WebSocket-Protocol`` value ``collie-<token>``. Browsers cannot set
        arbitrary headers, so the subprotocol is the standard channel. Returns
        an HTTP response to reject, or None to proceed.
        """
        if self._token is not None:
            offered = {
                item.strip()
                for item in request.headers.get("Sec-WebSocket-Protocol", "").split(",")
                if item.strip()
            }
            if f"collie-{self._token}" not in offered:
                return connection.respond(401, "unauthorized")
        origin = request.headers.get("Origin", "")
        if origin:
            try:
                parsed = urllib.parse.urlparse(origin)
            except ValueError:
                return connection.respond(403, "forbidden")
            if parsed.scheme in ("http", "https") and (
                str(parsed.hostname or "").lower() not in _ALLOWED_ORIGIN_HOSTS
            ):
                return connection.respond(403, "forbidden")
        return None

    async def _handle_connection(self, connection: ServerConnection) -> None:
        self._clients.add(connection)
        engine = engine_info()
        if self.native_control is not None:
            engine["capabilities"] = [*engine["capabilities"], "native_control"]
        await self._send(
            connection,
            {
                "type": "ready",
                "protocol": 1,
                "engine": engine,
                **phrase_for_state("startup"),
            },
        )
        try:
            async for raw in connection:
                kind = None
                try:
                    decoded = json.loads(raw)
                    kind = decoded.get("type") if isinstance(decoded, dict) else None
                except (TypeError, ValueError):
                    pass
                if kind in {
                    "branch_conversation",
                    "browser_action",
                    "computer_action",
                    "native_control",
                    "prepare_voice",
                    "transcribe",
                    "begin_connector_auth",
                    "begin_definition_auth",
                    "test_connector",
                    "reconnect_connector",
                    "remove_connector",
                }:
                    cid = str(decoded.get("conversation_id") or "")
                    if cid in self._branching:
                        await self._send(
                            connection,
                            {
                                "type": "error",
                                "id": decoded.get("id"),
                                "message": "Wait for the branch to finish.",
                            },
                        )
                        continue
                    task = asyncio.create_task(self._handle_frame(connection, raw))
                    self._command_sources[task] = cid
                    task.add_done_callback(self._command_sources.pop)
                    self._command_tasks.add(task)
                    task.add_done_callback(self._command_tasks.discard)
                else:
                    await self._handle_frame(connection, raw)
        except Exception:
            logger.debug("IPC connection closed")
        finally:
            for key, owner in list(self._temporary_owners.items()):
                if owner is connection:
                    await self._cmd_temporary_close(connection, {"session_id": key})
            self._clients.discard(connection)
            if not self._clients and getattr(self, "native_control", None) is not None:
                self.native_control.stop_all()

    async def _handle_frame(self, connection: ServerConnection, raw: str | bytes) -> None:
        try:
            frame = json.loads(raw)
        except (TypeError, ValueError):
            await self._send(connection, {"type": "error", "message": "invalid JSON"})
            return
        if not isinstance(frame, dict) or not isinstance(frame.get("type"), str):
            await self._send(connection, {"type": "error", "message": "missing type"})
            return

        kind = frame["type"]
        req_id = frame.get("id")
        if kind.startswith("collaboration_"):
            expected = str(os.environ.get("COLLIE_IDENTITY_BIND_TOKEN") or "")
            supplied = str(frame.get("identity_token") or frame.get("bind_token") or "")
            if (
                not expected
                or not supplied
                or not __import__("hmac").compare_digest(expected, supplied)
            ):
                await self._send(
                    connection,
                    {
                        "type": "error",
                        "id": req_id,
                        "message": "Shared-session access was not authorized.",
                    },
                )
                return
        handler = getattr(self, f"_cmd_{kind}", None)
        if handler is None or (kind == "native_control" and self.native_control is None):
            await self._send(
                connection,
                {
                    "type": "error",
                    "id": req_id,
                    "message": f"unknown command: {kind}",
                },
            )
            return
        try:
            result = await handler(connection, frame)
            if result is not None:
                await self._send(connection, {"type": "ok", "id": req_id, "data": result})
        except Exception as e:
            # Never include frame locals in diagnostics: secret-bearing commands
            # carry API keys, OAuth credentials, or Telegram bot tokens.
            logger.error("IPC command failed: {} ({})", kind, type(e).__name__)
            safe_message = _public_error_message(e)
            await self._send(
                connection,
                {
                    "type": "error",
                    "id": req_id,
                    "message": safe_message,
                    "detail": safe_message,
                },
            )

    # -- commands ----------------------------------------------------------------------

    async def _cmd_ping(self, connection: ServerConnection, frame: dict) -> dict:
        return {"pong": True}

    async def _cmd_get_status(self, connection: ServerConnection, frame: dict) -> dict:
        status: dict[str, Any] = {
            "conversations": len(self.db.list_conversations(include_archived=True)),
            "providers": self.db.list_providers(),
            "usage_this_month": self.db.usage_this_month(),
        }
        if self._status_provider is not None:
            status.update(self._status_provider())
        return status

    # -- local shared-session transport -----------------------------------------------

    async def _cmd_list_commands(self, connection: ServerConnection, frame: dict) -> dict:
        if self._command_catalog is None:
            return {"commands": [], "agents": [], "skills": []}
        return self._command_catalog()

    # -- provider catalogue (models.dev snapshot) --------------------------------------

    def _catalogue(self) -> Any:
        from collie_core.catalog import CatalogueStore

        return CatalogueStore(settings=self.db)

    # -- starter conversation -------------------------------------------------------------

    async def _cmd_get_starter_conversation(
        self, connection: ServerConnection, frame: dict
    ) -> dict:
        self._require_open_profile()
        result = ensure_starter_conversation(
            self.db,
            reuse_conversation_id=str(frame.get("conversation_id") or "") or None,
        )
        if result.get("greeting") is not None:
            await self.broadcast(
                {
                    "type": "message",
                    "conversation_id": result["conversation"]["id"],
                    "message": result["greeting"],
                }
            )
        return {"conversation": result["conversation"], "greeted": result["greeted"]}

    async def _cmd_prepare_voice(self, connection: ServerConnection, frame: dict) -> dict:
        """Prepare the reused local model while the user records."""
        await self._voice.prepare()
        return {"ready": True}

    async def _cmd_transcribe(self, connection: ServerConnection, frame: dict) -> dict:
        """Turn a renderer-captured WAV into English text without a cloud service."""
        text = await self._voice.transcribe_data_url(str(frame.get("audio") or ""))
        return {"text": text}

    async def _cmd_new_conversation(self, connection: ServerConnection, frame: dict) -> dict:
        self._require_open_profile()
        conversation = self.db.create_conversation(
            str(frame.get("title") or "New chat"), desktop_origin=True
        )
        self.db.set_conversation_mode(str(conversation["id"]), "execute")
        conversation["execution_mode"] = "execute"
        return conversation

    async def _cmd_branch_conversation(self, connection: ServerConnection, frame: dict) -> dict:
        from collie_core.permissions.broker import PermissionDeniedError
        from collie_core.permissions.models import Effect, ExecutionContext, PermissionRequest, Risk

        fields = {"source_conversation_id", "through_message_id", "request_id"}
        if (
            os.getenv("COLLIE_BRANCHING") != "1"
            or frame.keys() - fields - {"type", "id"}
            or not all(isinstance(frame.get(k), str) and frame[k] for k in fields)
        ):
            raise ValueError("Branching is unavailable.")
        cid = frame["source_conversation_id"]
        anchor, request = frame["through_message_id"], frame["request_id"]
        active = self._branching.get(cid)
        if active and active[:2] == (anchor, request):
            return await asyncio.shield(active[2])
        if (
            active
            or self._turn_busy(cid)
            or cid in self._chat_commands.values()
            or cid in self._command_sources.values()
            or (self.session_busy and self.session_busy(cid))
            or (self._subagents_running and self._subagents_running(cid))
        ):
            raise ValueError("Finish the current work and approvals first.")
        broker = self.approval_broker
        if broker is None:
            raise ValueError("Branch creation requires approval.")

        async def approve_and_copy():
            context = ExecutionContext(conversation_id=cid, origin="desktop")
            permission = PermissionRequest(
                "conversation.branch",
                cid,
                Risk.LOCAL_WRITE,
                "Save a separate local copy of this chat through the selected reply",
                reversible=True,
                redacted_parameters={"through_message_id": anchor},
            )
            try:
                await broker.authorize_request(context, permission, request)
            except PermissionDeniedError as exc:
                raise ValueError(str(exc)) from exc
            if broker.evaluator.evaluate(context, permission).effect == Effect.DENY:
                raise ValueError("Branch creation is no longer allowed.")
            write = asyncio.create_task(
                asyncio.to_thread(self.db.branch_conversation, cid, anchor, request)
            )
            try:
                return await asyncio.shield(write)
            except asyncio.CancelledError:
                await write  # The SQLite worker must finish before shutdown closes the database.
                raise

        task = asyncio.create_task(approve_and_copy())
        self._branching[cid] = (anchor, request, task)
        task.add_done_callback(lambda _: self._branching.pop(cid, None))
        return await asyncio.shield(task)

    async def _cmd_list_conversations(self, connection: ServerConnection, frame: dict) -> dict:
        return {
            "branching_enabled": os.getenv("COLLIE_BRANCHING") == "1",
            "conversations": await asyncio.to_thread(
                self.db.desktop_conversations,
                bool(frame.get("include_archived")),
            ),
        }

    async def _cmd_list_things(self, connection: ServerConnection, frame: dict) -> dict:
        """Hydrate the "Your things" panel for a conversation (read-only)."""
        conv_id = str(frame.get("conversation_id") or "")
        if not conv_id:
            raise ValueError("conversation_id is required")
        # Default root (~/.collie/things) matches the runtime's own ThingStore,
        # so a server-side instance reads the same index files when the
        # runtime hasn't injected its store.
        from collie_core.things.store import ThingStore

        store = self._thing_store if self._thing_store is not None else ThingStore()
        things = await asyncio.to_thread(store.list, conv_id)
        return {"things": things}

    async def _cmd_get_messages(self, connection: ServerConnection, frame: dict) -> dict:
        conv_id = str(frame.get("conversation_id") or "")
        limit = _bounded_list_limit(frame.get("limit"), default=None)
        # Off the event loop: a long conversation loads asynchronously.
        messages = await asyncio.to_thread(
            self.db.get_messages,
            conv_id,
            limit,
        )
        # Cards are snapshots of tool output. Restore checkbox truth from the
        # life-tool store rather than the old message snapshot.
        for message in messages:
            if message.get("card_type") != "shopping_list":
                continue
            card = message.get("card_data")
            if not isinstance(card, dict):
                continue
            categories = card.get("categories")
            if not isinstance(categories, dict):
                continue
            rows = self.db.list_shopping_items(str(card.get("list_name") or "Groceries"))
            checked = {row["id"]: bool(row["checked"]) for row in rows}
            for items in categories.values():
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict) and item.get("id") in checked:
                            item["done"] = checked[item["id"]]
        if os.getenv("COLLIE_BRANCHING") == "1" and self.db.can_branch(conv_id):
            for message in messages:
                if _branchable(message):
                    message["branchable"] = True
        return {"messages": messages}

    async def _cmd_set_shopping_item_checked(
        self, connection: ServerConnection, frame: dict
    ) -> dict:
        item_id = frame.get("item_id")
        checked = frame.get("checked")
        if not isinstance(item_id, str) or not item_id or not isinstance(checked, bool):
            raise ValueError("Choose a shopping item and whether it is checked.")
        if not self.db.set_shopping_item_checked(item_id, checked):
            raise ValueError("That shopping item is no longer on your list.")
        return {"item_id": item_id, "checked": checked}

    async def _cmd_get_usage_dashboard(self, connection: ServerConnection, frame: dict) -> dict:
        """Return local aggregate counts only, independent of install reporting."""
        return await asyncio.to_thread(self.db.usage_dashboard)

    async def _cmd_get_product_metrics(self, connection: ServerConnection, frame: dict) -> dict:
        """Only aggregate counts cross the main-process telemetry boundary."""
        return await asyncio.to_thread(self.db.product_metrics)

    async def _cmd_get_run_records(self, connection: ServerConnection, frame: dict) -> dict:
        """List turn events (most recent first) — read-only telemetry."""
        conv_id = str(frame.get("conversation_id") or "") or None
        session_key = str(frame.get("session_key") or "") or None
        since = str(frame.get("since") or "") or None
        limit = _bounded_list_limit(frame.get("limit"), default=200)
        turns = await asyncio.to_thread(
            self.db.list_turn_events,
            conversation_id=conv_id,
            session_key=session_key,
            since=since,
            limit=limit,
        )
        return {"turns": turns}

    async def _cmd_get_tool_events(self, connection: ServerConnection, frame: dict) -> dict:
        """List tool events (most recent first) — read-only telemetry."""
        turn_id = str(frame.get("turn_id") or "") or None
        tool_name = str(frame.get("tool_name") or "") or None
        limit = _bounded_list_limit(frame.get("limit"), default=500)
        events = await asyncio.to_thread(
            self.db.list_tool_events,
            turn_id=turn_id,
            tool_name=tool_name,
            limit=limit,
        )
        return {"tool_events": events}

    async def _cmd_get_active_task(self, connection: ServerConnection, frame: dict) -> dict:
        conv_id = str(frame.get("conversation_id") or "")
        task = await asyncio.to_thread(self.db.get_active_task, conv_id)
        return {"task": self._renderer_task(task) if task is not None else None}

    async def _cmd_set_execution_mode(self, connection: ServerConnection, frame: dict) -> dict:
        conv_id = str(frame.get("conversation_id") or "")
        mode = str(frame.get("execution_mode") or "")
        self.db.set_conversation_mode(conv_id, mode)
        return {"conversation_id": conv_id, "execution_mode": mode}

    async def _cmd_set_file_access_scope(self, connection: ServerConnection, frame: dict) -> dict:
        """Apply a file-access scope immediately, including to a running turn.

        The renderer fires this when the user changes the Files scope mid-chat;
        local file tools consult the live override so the new folders apply to
        the in-flight turn instead of only the next message.
        """
        conv_id = str(frame.get("conversation_id") or "").strip()
        if not conv_id:
            raise ValueError("A conversation is required to update file access.")
        conversation = await asyncio.to_thread(self.db.get_conversation, conv_id)
        if conversation is None:
            raise ValueError("That conversation no longer exists.")
        selected_folder = str(conversation.get("project_path") or "") or None
        raw = frame.get("file_access_scope")
        if not isinstance(raw, dict):
            raise ValueError("file_access_scope must be an object")
        roots, unrestricted = validate_local_file_access_scope_payload(
            raw, selected_folder=selected_folder
        )
        set_live_local_file_scope(conv_id, roots, unrestricted)
        scope: dict[str, Any] = {"mode": "full_file_access" if unrestricted else str(raw["mode"])}
        if not unrestricted and raw["mode"] == "chosen_folders":
            scope["roots"] = [str(root) for root in roots]
        if await asyncio.to_thread(self.db.branch_history, conv_id):
            self._branch_scopes[conv_id] = scope
        return {"applied": True, "file_access_scope": scope}

    async def _cmd_rename_conversation(self, connection: ServerConnection, frame: dict) -> dict:
        self.db.rename_conversation(str(frame["conversation_id"]), str(frame["title"]))
        return {"renamed": True}

    async def _cmd_delete_conversation(self, connection: ServerConnection, frame: dict) -> dict:
        self._require_open_profile()
        conv_id = str(frame["conversation_id"])
        if conv_id in self._branching:
            raise ValueError("Wait for the branch to finish.")
        if conv_id in self._deleting_conversations:
            raise ValueError("This conversation is already being deleted.")
        self._deleting_conversations.add(conv_id)
        try:
            return await self._delete_conversation(conv_id)
        finally:
            self._deleting_conversations.discard(conv_id)

    async def _delete_conversation(self, conv_id: str) -> dict:
        # Cancel any in-flight turn first: a running task keeps inserting into
        # a deleted conversation (FK violation + ghost replies).
        await self._drain_chat_work(conv_id)
        if self._conversation_canceler is not None:
            try:
                await self._conversation_canceler(conv_id)
            except Exception:
                logger.exception("Failed to cancel work for deleted conversation")
        elif self._subagent_canceler is not None:
            try:
                await self._subagent_canceler(conv_id)
            except Exception:
                logger.exception("Failed to cancel subagents for deleted conversation")
        if self.approval_broker is not None:
            try:
                await self.approval_broker.cancel_conversation(conv_id)
            except Exception:
                logger.exception("Failed to cancel approvals for deleted conversation")
        if self._conversation_deleter is not None:
            try:
                deletion = self._conversation_deleter(conv_id)
                if inspect.isawaitable(deletion):
                    await deletion
            except Exception as exc:
                raise RuntimeError(
                    "I could not clear this engine history for this chat. Please retry."
                ) from exc
        self._prune_conversation_media(conv_id)
        # Drop the "Your things" index for this conversation (metadata only —
        # user deliverables stay on disk). Mirrors the _cmd_list_things fallback
        # so a server without an injected store still cleans up.
        try:
            from collie_core.things.store import ThingStore

            store = self._thing_store if self._thing_store is not None else ThingStore()
            store.delete(conv_id)
        except Exception:
            logger.exception("Failed to delete thing index for {}", conv_id)
        self._branch_scopes.pop(conv_id, None)
        self.db.delete_conversation(conv_id)
        if self._profile_owner is not None:
            self._profile_owner.finish()
        return {"deleted": True}

    def _prune_conversation_media(self, conv_id: str) -> None:
        """Unlink uploads referenced only by the deleted conversation."""
        uploads_root = (collie_home() / "media" / "uploads").resolve()
        for message in self.db.get_messages(conv_id):
            for attachment in message.get("attachments") or []:
                if not isinstance(attachment, dict):
                    continue
                stored = str(attachment.get("path") or "")
                if not stored:
                    continue
                try:
                    path = Path(stored).resolve()
                except (OSError, ValueError):
                    continue
                if path.is_relative_to(uploads_root) and path.exists():
                    with suppress(OSError):
                        path.unlink()

    async def _cmd_search_messages(self, connection: ServerConnection, frame: dict) -> dict:
        query = str(frame.get("query") or "")
        return {"results": await asyncio.to_thread(self.db.search_messages, query)}

    async def _cmd_export_data(self, connection: ServerConnection, frame: dict) -> dict:
        """Write everything to a zip in ~/.collie/exports and return its path."""
        # The export walks the whole database and every workspace file, so it
        # runs on a worker thread like the other heavy IPC reads — a large
        # export must not stall streamed chat events on the event loop.
        return await asyncio.to_thread(self._export_data_now)

    def _export_data_now(self) -> dict[str, str]:
        import zipfile
        from datetime import datetime

        from collie_core.db import collie_home

        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        exports = collie_home() / "exports"
        exports.mkdir(parents=True, exist_ok=True)
        zip_path = exports / f"collie-export-{stamp}.zip"

        data = json.dumps(self.db.export_all(), ensure_ascii=False, indent=2)
        workspace = collie_home() / "workspace"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("collie-data.json", data)
            if workspace.exists():
                for path in sorted(workspace.rglob("*.md")):
                    zf.write(path, f"workspace/{path.relative_to(workspace)}")
        # Rotation: keep the newest ten exports so the folder cannot grow
        # without bound.
        try:
            exports_list = sorted(
                (
                    path
                    for path in exports.iterdir()
                    if path.is_file() and path.name.startswith("collie-export-")
                ),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old in exports_list[10:]:
                with suppress(OSError):
                    old.unlink()
        except OSError:
            logger.warning("Export rotation failed for {}", exports)
        return {"path": str(zip_path)}

    async def _cmd_clear_all_data(self, connection: ServerConnection, frame: dict) -> dict:
        """Delete user data and report any best-effort filesystem gaps.

        The database is cleared first in one SQLite transaction. Files are
        removed only after that succeeds, so a database failure leaves session
        and credential files untouched. Once the database is empty, deletion
        failures are returned as warnings instead of becoming a misleading
        generic IPC error.
        """
        if not frame.get("confirm"):
            raise ValueError("Add confirm=true — this deletes everything I remember!")
        self._require_open_profile()
        if self._branching:
            raise ValueError("Wait for the branch to finish.")
        if self._deleting_conversations:
            raise ValueError("Please wait for the current conversation deletion to finish.")
        # Close admission before taking the snapshot. Other clients can send
        # frames while cancellation drains and while the engine clears history.
        self._clearing_data = True
        try:
            return await self._clear_all_data()
        finally:
            self._clearing_data = False

    async def _drain_chat_work(self, conv_id: str | None = None) -> None:
        # Commands can overlap a turn and one another. Cancel the entire
        # snapshot before yielding so no approval can start a new write.
        active = [
            task
            for owner, task in self._chat_tasks.items()
            if (conv_id is None or owner == conv_id) and not task.done()
        ]
        active.extend(
            task
            for task, owner in self._chat_commands.items()
            if (conv_id is None or owner == conv_id) and not task.done()
        )
        for task in active:
            self._cancel_turn(task)
        if active:
            await asyncio.gather(*active, return_exceptions=True)

    async def _clear_all_data(self) -> dict:
        await self._drain_chat_work()
        committed = False

        def clear_desktop():
            nonlocal committed
            if self._profile_owner is not None:
                self._profile_owner.begin_clear(self.db)
            try:
                self.db.clear_all()
            except Exception:
                if self._profile_owner is not None:
                    self._profile_owner.abort_clear(self.db)
                raise
            committed = True

        warnings = []
        try:
            if self._profile_owner is not None:
                await self._clear_engine_history(clear_desktop)
            else:
                clear_desktop()
                if self._clear_engine_history is not None:
                    await self._clear_engine_history()
        except Exception as error:
            if not committed:
                logger.exception("Clear-all stopped before filesystem deletion")
                return {
                    "cleared": False,
                    "partial": False,
                    "database_cleared": False,
                    "filesystem_cleared": False,
                    "warnings": [
                        {
                            "scope": "database",
                            "target": str(self.db.path),
                            "error": f"{type(error).__name__}: {error}"[:500],
                        }
                    ],
                }
            warnings.append(
                {
                    "scope": "engine",
                    "target": "chat history",
                    "error": "Reopen Collie to finish removing chat history and recovery copies.",
                }
            )
        warnings.extend(self._wipe_stored_credentials())
        filesystem_cleared = not warnings
        return {
            "cleared": filesystem_cleared,
            "partial": not filesystem_cleared,
            "database_cleared": True,
            "filesystem_cleared": filesystem_cleared,
            "warnings": warnings,
        }

    def _wipe_stored_credentials(self) -> list[dict[str, str]]:
        """Best-effort deletion after the transactional database clear."""
        import shutil

        warnings: list[dict[str, str]] = []

        def record(path: Path, error: OSError) -> None:
            warning = {
                "scope": "filesystem",
                "target": str(path),
                "error": f"{type(error).__name__}: {error}"[:500],
            }
            warnings.append(warning)
            logger.warning("Clear-all could not delete {}: {}", path, error)

        home = collie_home()
        for relative in ("credentials", "media", "exports"):
            path = home / relative
            try:
                shutil.rmtree(path)
            except FileNotFoundError:
                pass
            except OSError as error:
                record(path, error)

        pairing_path = home / "pairing.json"
        try:
            pairing_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as error:
            record(pairing_path, error)

        # Engine session history (the agent's working memory of chats).
        sessions_dir = home / "workspace" / "sessions"
        try:
            session_paths = [] if self._profile_owner else list(sessions_dir.glob("*.jsonl*"))
        except OSError as error:
            record(sessions_dir, error)
        else:
            for path in session_paths:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as error:
                    record(path, error)

        # Legacy plaintext oauth_cli_kit tokens (pre-DPAPI); leave other tools'
        # files inside the shared app-data dir alone.
        legacy_auth = self._legacy_oauth_root / "auth"
        for name in ("claude.json", "codex.json", "claude.json.lock", "codex.json.lock"):
            path = legacy_auth / name
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as error:
                record(path, error)
        return warnings

    async def _cmd_get_settings(self, connection: ServerConnection, frame: dict) -> dict:
        return {"settings": self.db.all_settings()}

    async def _cmd_set_setting(self, connection: ServerConnection, frame: dict) -> dict:
        key = str(frame.get("key") or "")
        if not key:
            raise ValueError("set_setting requires 'key'")
        if key not in _IPC_SETTABLE_SETTINGS:
            raise ValueError(f"Setting '{key}' is managed by Collie itself.")
        if key == "provider.model":
            # The active model is two sources in one transaction (setting +
            # default provider row); a bare settings write would let a later
            # provider rebuild revert the choice.
            value = frame.get("value")
            if not isinstance(value, str) or not value.strip():
                raise ValueError("provider.model must be a non-empty model id")
            self.db.set_active_model(value)
        else:
            self.db.set_setting(key, frame.get("value"))
        return {"saved": True}

    def _apply_provider_settings(self, provider: dict[str, Any] | None) -> None:
        if provider is None:
            self.db.set_setting("provider.auth", "")
            self.db.set_setting("provider.name", "")
            self.db.set_setting("provider.model", None)
            self.db.set_setting("provider.api_base", None)
            self.db.set_setting("provider.secret_name", None)
            return
        self.db.set_setting("provider.auth", provider["auth_type"])
        self.db.set_setting("provider.name", provider.get("runtime_name") or provider["name"])
        self.db.set_setting("provider.model", provider.get("model"))
        self.db.set_setting("provider.api_base", provider.get("api_base"))
        self.db.set_setting("provider.secret_name", provider.get("secret_name") or provider["name"])

    async def _cmd_auth_status(self, connection: ServerConnection, frame: dict) -> dict:
        from collie_core.providers import auth as collie_auth

        provider = str(frame.get("provider") or "")
        return await asyncio.to_thread(collie_auth.oauth_status, provider)

    async def _cmd_configure(self, connection: ServerConnection, frame: dict) -> dict:
        if self._on_configure is None:
            raise ValueError("configure is not available")
        return await self._on_configure()

    async def _cmd_run_gardener(self, connection: ServerConnection, frame: dict) -> dict:
        """Manual trigger: run one Gardener pass (evidence → suggestions)."""
        if self._gardener_runner is None:
            raise ValueError("The improvement suggestions aren't available right now.")
        outcome = await self._gardener_runner()
        return dict(outcome or {})

    async def _cmd_apply_gardener_suggestion(
        self, connection: ServerConnection, frame: dict
    ) -> dict:
        """Approve one suggestion: re-validate, apply, version (undoable)."""
        from collie_core.gardener.propose import ProposalValidationError, validate_suggestion
        from collie_core.gardener.runner import apply_suggestion
        from collie_core.versions import VersionStore, artifact_lock

        suggestion = frame.get("suggestion")
        if not isinstance(suggestion, dict):
            raise ValueError("A suggestion is required to approve.")
        try:
            cleaned = validate_suggestion(suggestion)
        except ProposalValidationError as exc:
            raise ValueError(str(exc)) from exc

        def _apply() -> dict:
            # Hold the artifact lock across the read-modify-write so a
            # concurrent rollback (or another apply) on the same artifact
            # can't clobber this edit. Lock + apply run on the worker thread —
            # no await inside the lock, so the event loop never blocks on it.
            with artifact_lock(cleaned["artifact_type"], cleaned["artifact_key"]):
                return apply_suggestion(
                    workspace=collie_home() / "workspace",
                    suggestion=cleaned,
                    version_store=VersionStore(self.db),
                    subagent_loader=self._subagent_loader,
                )

        try:
            result = await asyncio.to_thread(_apply)
        except ProposalValidationError as exc:
            raise ValueError(str(exc)) from exc
        return result

    def _memory(self) -> Any:
        if self._profile_store is None:
            raise ValueError("memory is not available")
        return self._profile_store

    # -- messengers (Settings -> Phone) -------------------------------------------

    def _messengers(self) -> Any:
        if self._messenger_manager is None:
            raise ValueError("messengers are not available")
        return self._messenger_manager

    async def _cmd_approve_pairing(self, connection: ServerConnection, frame: dict) -> dict:
        from collie_core.engine.services import approve_code

        code = str(frame.get("code") or "").strip().upper()
        result = approve_code(code)
        if result is None:
            raise ValueError("That code didn't match — it may have expired. Try again?")
        channel, sender_id = result
        confirmed = await self._messengers().confirm_pairing(channel, sender_id)
        await self.broadcast({"type": "messenger_pairing", "messenger": channel})
        return {
            "approved": True,
            "messenger": channel,
            "sender_id": sender_id,
            "confirmed": confirmed,
        }

    async def _cmd_deny_pairing(self, connection: ServerConnection, frame: dict) -> dict:
        from collie_core.engine.services import deny_code

        code = str(frame.get("code") or "").strip().upper()
        return {"denied": deny_code(code)}

    def _require_open_profile(self) -> None:
        if self._clearing_data:
            raise ValueError("I'm still clearing your data. Please try again in a moment.")

    def _turn_busy(self, conv_id: str) -> bool:
        self._require_open_profile()
        task = self._chat_tasks.get(conv_id)
        return (
            conv_id in self._branching
            or conv_id in self._deleting_conversations
            or (task is not None and not task.done())
        )

    def _track_chat_task(
        self, conv_id: str, task: asyncio.Task, state: _TurnState | None = None
    ) -> None:
        self._chat_tasks[conv_id] = task
        self._turns[task] = state or _TurnState()

        def finished(done: asyncio.Task) -> None:
            self._turns.pop(done, None)
            if self._chat_tasks.get(conv_id) is done:
                self._chat_tasks.pop(conv_id)

        task.add_done_callback(finished)

    def _track_chat_command(self, conv_id: str, task: asyncio.Task) -> None:
        self._chat_commands[task] = conv_id
        task.add_done_callback(self._chat_commands.pop)

    def _cancel_turn(self, task: asyncio.Task) -> bool:
        state = self._turns.get(task)
        if state and state.phase == "finishing":
            # The model has already returned. Finish recording its outcome.
            return False
        if state and state.phase in {"queued", "stop_requested"}:
            # Deliver the committed user echo before Stop, even if the sending
            # client is stalled. Deletion waits for this same tracked task.
            state.phase = "stop_requested"
            if state.acknowledged is not None:
                state.acknowledged.set()
        elif not task.cancelling():
            task.cancel()
        return True

    async def _cmd_stop(self, connection: ServerConnection, frame: dict) -> dict:
        conv_id = str(frame.get("conversation_id") or "")
        if getattr(self, "native_control", None) is not None:
            self.native_control.stop(conv_id)
        task = self._chat_tasks.get(conv_id)
        stopped = False
        turn_will_handle_stop = task is not None and not task.done()
        if turn_will_handle_stop:
            stopped = self._cancel_turn(task)
        cancelled_subagents = 0
        if self._conversation_canceler is not None and conv_id:
            cancelled_subagents = await self._conversation_canceler(conv_id)
        elif self._subagent_canceler is not None and conv_id:
            cancelled_subagents = await self._subagent_canceler(conv_id)
        cancelled_approvals = 0
        if self.approval_broker is not None and conv_id:
            cancelled_approvals = await self.approval_broker.cancel_conversation(conv_id)
        active = self.db.get_active_task(conv_id) if conv_id and not turn_will_handle_stop else None
        if active is not None and active.get("source") == "checklist":
            try:
                cancelled = self.db.cancel_task_checklist(
                    str(active["id"]),
                    expected_revision=int(active["revision"]),
                    reason="Stopped by the user.",
                )
                await self._broadcast_task_state(cancelled)
                stopped = True
            except ValueError:
                # The model may have finished the checklist between the stop
                # request and this compare-and-set read.
                pass
        return {
            "stopped": stopped or cancelled_subagents > 0 or cancelled_approvals > 0,
            "cancelled_subagents": cancelled_subagents,
            "cancelled_approvals": cancelled_approvals,
        }

    async def _cmd_steer(self, connection: ServerConnection, frame: dict) -> dict:
        conv_id = str(frame.get("conversation_id") or "")
        content = str(frame.get("content") or "").strip()
        if not conv_id or not content:
            raise ValueError("conversation_id and content are required")
        if self._chat_steerer is None:
            raise ValueError("mid-turn steering is not available")
        accepted = await self._chat_steerer(conv_id, content)
        if not accepted:
            raise ValueError("That task just finished. Send again to start a new turn.")
        user_message = self.db.add_message(conv_id, "user", content)
        await self.broadcast(
            {
                "type": "message",
                "conversation_id": conv_id,
                "message": user_message,
            }
        )
        return {"accepted": True}

    def _resolve_workspace_path(self, path: str) -> Path:
        """Resolve a client-supplied path strictly inside ~/.collie/workspace.

        On Windows ``Path("/Windows")`` is not absolute, ``Path("C:secret")``
        is drive-relative, and ``Path.resolve()`` on an unreachable UNC share
        blocks on a network lookup — so no ``is_absolute()``/``".."``/``resolve``
        shortcut is safe. Drive/rooted/UNC inputs are rejected outright, the
        rest is normalized as pure strings, and an existing candidate is
        re-checked against its resolved (symlink-following) location.
        """
        if not path:
            raise ValueError("Invalid path")
        raw = Path(path)
        if raw.drive or raw.is_absolute() or path.startswith(("\\\\", "//")):
            raise ValueError("Invalid path")
        # Windows-style separators are literal filename characters on POSIX,
        # so "..\\outside.txt" or "C:\\Windows\\evil.txt" would sail past the
        # relative-path check as harmless in-scope names, and drive-relative
        # spellings ("C:evil.txt", "C:/evil.txt") are ordinary names there
        # too. On POSIX hosts those spellings are never legitimate client
        # paths (the UI sends "/"), so reject them outright; on Windows
        # Path() already interprets them as real separators/drives and the
        # scope checks below catch the escape.
        if os.sep != "\\" and (
            "\\" in path or (len(path) >= 2 and path[0].isalpha() and path[1] == ":")
        ):
            raise ValueError("Invalid path")
        workspace = Path(os.path.normpath(collie_home() / "workspace"))
        candidate = Path(os.path.normpath(workspace / path))
        if not candidate.is_relative_to(workspace):
            raise ValueError("Invalid path")
        if candidate.exists():
            final = candidate.resolve()
            if final.drive != workspace.drive or not final.is_relative_to(workspace):
                raise ValueError("Invalid path")
            return final
        return candidate

    def _classify_workspace_artifact(self, file_path: Path) -> tuple[str, str] | None:
        """Map a workspace file to a versioned artifact type, if it is one."""
        workspace = Path(os.path.normpath(collie_home() / "workspace"))
        try:
            rel = file_path.relative_to(workspace)
        except ValueError:
            return None
        parts = rel.parts
        if parts == ("VISION.md",):
            return ("vision", "VISION.md")
        if parts == ("AGENTS.md",):
            return ("agents", "AGENTS.md")
        if parts == ("MEMORY.md",):
            return ("memory_profile", "MEMORY.md")
        if parts == ("memory", "MEMORY.md"):
            return ("memory_dream", "MEMORY.md")
        if len(parts) == 2 and parts[0] == "subagents" and parts[1].endswith(".md"):
            return ("subagent", parts[1])
        return None

    def _artifact_target(self, artifact_type: str, key: str) -> Path:
        """Resolve an artifact type+key to its workspace path (strict)."""
        if not key or "/" in key or "\\" in key or key in (".", ".."):
            raise ValueError("Invalid artifact key")
        workspace = Path(os.path.normpath(collie_home() / "workspace"))
        if artifact_type == "subagent":
            target = workspace / "subagents" / key
        elif artifact_type == "memory_dream":
            target = workspace / "memory" / key
        elif artifact_type in ("vision", "agents", "memory_profile", "skill"):
            target = workspace / key
        else:
            raise ValueError(f"Unknown artifact type: {artifact_type}")
        if not target.is_relative_to(workspace):
            raise ValueError("Invalid artifact path")
        return target

    # -- routines, plans, runs, and approvals ----------------------------------------

    async def _cmd_create_plan(self, connection: ServerConnection, frame: dict) -> dict:
        from collie_core.plans.models import validate_plan

        plan = validate_plan(frame.get("plan"))
        row = self.db.create_plan(
            title=plan["title"],
            goal=plan["goal"],
            plan=plan,
            conversation_id=str(frame.get("conversation_id") or "") or None,
            routine_id=str(frame.get("routine_id") or "") or None,
            plan_id=str(frame.get("plan_id") or "") or None,
        )
        await self.broadcast({"type": "plan_updated", "plan": row})
        return {"plan": row}

    async def _cmd_get_plan(self, connection: ServerConnection, frame: dict) -> dict:
        version = frame.get("version")
        row = self.db.get_plan(
            str(frame.get("plan_id") or ""),
            int(version) if version is not None else None,
        )
        if row is None:
            raise ValueError("plan not found")
        return {"plan": row}

    def _require_plan_execution_ready(self) -> None:
        if self._chat_runner is None:
            raise ValueError("I'm not hooked up to a model yet. Add a provider in Settings.")
        if self._status_provider is None:
            return
        try:
            status = self._status_provider()
        except Exception as exc:
            raise ValueError("I couldn't verify that the model is ready yet.") from exc
        if status.get("configured") is False:
            raise ValueError("I'm not hooked up to a model yet. Add a provider in Settings.")

    def _validate_plan_execution_request(
        self, plan_id: str, version: int, plan_hash: str
    ) -> dict[str, Any]:
        plan = self.db.get_plan(plan_id, version)
        if plan is None:
            raise ValueError("plan not found")
        if plan.get("plan_hash") != plan_hash:
            raise ValueError("plan changed; review the new version before approving")
        if plan.get("status") == "superseded":
            raise ValueError("this plan version has been superseded")
        if plan.get("status") not in {"draft", "approved"}:
            raise ValueError("this plan version is not reviewable")
        conversation_id = str(plan.get("conversation_id") or "")
        if not conversation_id:
            raise ValueError("This plan has no conversation to run in.")
        if self.db.get_conversation(conversation_id) is None:
            raise ValueError("This plan's conversation no longer exists.")
        return plan

    def _start_plan_execution_task(
        self, conversation_id: str, plan: dict[str, Any], run: dict[str, Any]
    ) -> asyncio.Task:
        coroutine = self._run_chat_turn(
            conversation_id,
            "Execute the following approved, immutable plan sequentially. "
            "Do not take material actions absent from it. Verify each step before "
            "declaring success.\n\n"
            f"{plan['plan_json']}",
            execution_mode="execute",
            run_id=str(run["id"]),
            plan_id=str(plan["id"]),
            plan_version=int(plan["version"]),
        )
        try:
            return asyncio.create_task(coroutine)
        except BaseException:
            coroutine.close()
            raise

    async def _launch_claimed_plan_execution(
        self,
        plan: dict[str, Any],
        run: dict[str, Any],
        superseded_checklist: dict[str, Any] | None = None,
    ) -> None:
        conversation_id = str(run["conversation_id"])
        try:
            task = self._start_plan_execution_task(conversation_id, plan, run)
        except Exception as exc:
            failed = self.db.transition_run(
                str(run["id"]),
                "failed",
                error_code="task_start_failed",
                error_message=str(exc)[:1000],
            )
            await self._publish_superseded_checklist(superseded_checklist)
            await self.broadcast({"type": "run_failed", "run": failed})
            await self._broadcast_task_state(self.db.get_run_task(str(run["id"])))
            raise ValueError("The plan was approved, but its execution couldn't start.") from exc
        self._track_chat_task(
            conversation_id, task, _TurnState(superseded_checklist=superseded_checklist)
        )

    async def _cmd_approve_plan(self, connection: ServerConnection, frame: dict) -> dict:
        self._require_open_profile()
        plan_id = str(frame.get("plan_id") or "")
        version = int(frame.get("version") or 0)
        plan_hash = str(frame.get("plan_hash") or "")
        plan = self._validate_plan_execution_request(plan_id, version, plan_hash)
        self._require_plan_execution_ready()
        conv_id = str(plan["conversation_id"])

        # A duplicate is an idempotent read. Check it before the active-turn
        # guard so the losing half of a rapid double approval receives the
        # original run instead of a misleading busy error.
        key = f"plan:{plan_id}:v{version}"
        existing_run = self.db.get_run_by_idempotency_key(key)
        if existing_run is not None:
            claim = self.db.claim_plan_execution(plan_id, version, plan_hash)
            await self._publish_superseded_checklist(claim.get("superseded_checklist"))
            return {
                "plan": claim["plan"],
                "run": claim["run"],
                "created": False,
            }

        if self._turn_busy(conv_id):
            raise ValueError("Finish the current turn before executing this plan.")
        claim = self.db.claim_plan_execution(plan_id, version, plan_hash)
        plan = claim["plan"]
        run = claim["run"]
        if claim["created"]:
            # Reserve before yielding to any client, including checklist events.
            await self._launch_claimed_plan_execution(plan, run, claim.get("superseded_checklist"))
            await self.broadcast({"type": "plan_updated", "plan": plan})
        else:
            await self._publish_superseded_checklist(claim.get("superseded_checklist"))
        return {"plan": plan, "run": run, "created": bool(claim["created"])}

    async def _cmd_change_plan(self, connection: ServerConnection, frame: dict) -> dict:
        conversation_id = str(frame.get("conversation_id") or "")
        run_id = str(frame.get("run_id") or "")
        if not conversation_id or not run_id:
            raise ValueError("Choose an active plan run to change.")
        request = self.db.request_plan_change(
            run_id,
            conversation_id=conversation_id,
            reason=str(frame.get("reason") or "Plan change requested by the user."),
        )
        self.db.set_conversation_mode(conversation_id, "plan")
        if self._active_material_runs.get(run_id, 0) > 0:
            status = "pending_safe_boundary"
            await self.broadcast(
                {
                    "type": "plan_change_requested",
                    "conversation_id": conversation_id,
                    "run_id": run_id,
                    "status": status,
                }
            )
        else:
            await self._finalize_requested_plan_change(run_id)
            status = "cancelled"
        return {
            "requested": True,
            "conversation_id": conversation_id,
            "run_id": run_id,
            "plan_id": request["plan_id"],
            "version": request["plan_version"],
            "plan_version": request["plan_version"],
            "execution_mode": "plan",
            "status": status,
        }

    async def _cmd_retry_plan_execution(self, connection: ServerConnection, frame: dict) -> dict:
        run_id = str(frame.get("run_id") or "")
        previous = self.db.get_run(run_id)
        if previous is None:
            raise ValueError("run not found")
        plan = self.db.get_plan(
            str(previous.get("plan_id") or ""),
            int(previous.get("plan_version") or 0),
        )
        if plan is None or plan.get("status") != "approved":
            raise ValueError("The plan changed and needs review before retrying.")
        conversation_id = str(previous.get("conversation_id") or "")
        if not conversation_id or self.db.get_conversation(conversation_id) is None:
            raise ValueError("This plan's conversation no longer exists.")
        self._require_plan_execution_ready()
        if self._turn_busy(conversation_id):
            raise ValueError("Finish the current turn before retrying this plan.")

        retry = self.db.requeue_failed_plan_execution(run_id)
        await self._launch_claimed_plan_execution(retry["plan"], retry["run"])
        return {"plan": retry["plan"], "run": retry["run"]}

    async def _cmd_list_pending_approvals(self, connection: ServerConnection, frame: dict) -> dict:
        return {"approvals": self.db.list_pending_approvals()}

    async def _cmd_resolve_approval(self, connection: ServerConnection, frame: dict) -> dict:
        if self.approval_broker is None:
            raise ValueError("approvals are not available")
        self._require_open_profile()
        approval_id = str(frame.get("approval_id") or "")
        if self._deleting_conversations and any(
            row["id"] == approval_id and row["conversation_id"] in self._deleting_conversations
            for row in self.db.list_pending_approvals()
        ):
            raise ValueError("This conversation is being deleted.")
        approval = await self.approval_broker.resolve(
            approval_id,
            str(frame.get("resolution") or ""),
            scope_type=str(frame.get("scope_type") or "") or None,
            scope_value=str(frame.get("scope_value") or "") or None,
        )
        return {"approval": approval}

    async def _cmd_list_approval_rules(self, connection: ServerConnection, frame: dict) -> dict:
        return {"rules": self.db.list_approval_rules()}

    async def _cmd_delete_approval_rule(self, connection: ServerConnection, frame: dict) -> dict:
        self.db.delete_approval_rule(str(frame.get("rule_id") or ""))
        return {"deleted": True}

    async def _cmd_set_approval_preset(self, connection: ServerConnection, frame: dict) -> dict:
        preset = str(frame.get("preset") or "")
        if preset not in {"ask", "allow"}:
            raise ValueError("preset must be 'ask' or 'allow'")
        self.db.set_setting("permissions.local_write_preset", preset)
        if self._on_set_approval_preset is not None:
            self._on_set_approval_preset(preset)
        return {"preset": preset}

    async def _cmd_approve_all_for_run(self, connection: ServerConnection, frame: dict) -> dict:
        run_id = str(frame.get("run_id") or "")
        if not run_id or self.db.get_run(run_id) is None:
            raise ValueError("run not found")
        rule = self.db.add_approval_rule(
            action="*",
            resource_pattern="*",
            effect="allow",
            scope_type="run",
            scope_value=run_id,
        )
        return {"rule": rule}

    # -- services compatibility aliases ------------------------------------

    async def _reconfigure_quietly(self) -> bool:
        """Rebuild the agent after a service change; never fail the command."""
        if self._on_configure is None:
            return False
        try:
            outcome = await self._on_configure()
            return bool(outcome.get("configured"))
        except Exception:
            logger.exception("Reconfigure after service change failed")
            return False

    # -- chat -------------------------------------------------------------------------------

    async def _cmd_chat(self, connection: ServerConnection, frame: dict) -> None:
        conv_id = str(frame.get("conversation_id") or "")
        if conv_id and conv_id in self._branching:
            raise ValueError("Wait for the branch to finish.")
        content = str(frame.get("content") or "").strip()
        raw_attachments = frame.get("attachments") or []
        if not isinstance(raw_attachments, list):
            raw_attachments = []
        if raw_attachments and content.lower().split(maxsplit=1)[:1] == ["/parallel"]:
            await self._send(
                connection,
                {
                    "type": "error",
                    "id": frame.get("id"),
                    "message": "Parallel helpers work with text only. Remove the attachments first.",
                },
            )
            return
        if not content and not raw_attachments:
            await self._send(
                connection,
                {
                    "type": "error",
                    "id": frame.get("id"),
                    "message": "Say something and I'm on it!",
                },
            )
            return
        project_path = str(frame.get("project_path") or "").strip() or None
        if project_path is not None:
            project = Path(project_path).expanduser()
            if (
                not project.is_absolute()
                or not project.is_dir()
                or project_path.startswith(("\\\\", "//"))
            ):
                await self._send(
                    connection,
                    {
                        "type": "error",
                        "id": frame.get("id"),
                        "message": "That project folder is no longer available.",
                    },
                )
                return
            project_path = str(project.resolve())
        conversation = self.db.get_conversation(conv_id) if conv_id else None
        selected_project_path = project_path or (
            conversation.get("project_path") if conversation is not None else None
        )
        file_access_scope: dict[str, Any] | None = None
        if "file_access_scope" in frame:
            raw_file_access_scope = frame.get("file_access_scope")
            try:
                roots, unrestricted = validate_local_file_access_scope_payload(
                    raw_file_access_scope,
                    selected_folder=selected_project_path,
                )
            except WorkspaceScopeError as exc:
                await self._send(
                    connection,
                    {
                        "type": "error",
                        "id": frame.get("id"),
                        "message": f"That file access choice is not available: {exc.message}",
                    },
                )
                return
            if unrestricted:
                file_access_scope = {"mode": "full_file_access"}
            else:
                raw_mode = str(raw_file_access_scope["mode"])
                file_access_scope = {"mode": raw_mode}
                if raw_mode == "chosen_folders":
                    file_access_scope["roots"] = [str(root) for root in roots]
        if conversation and self.db.branch_history(conv_id):
            selected_project_path = None
            if file_access_scope != self._branch_scopes.get(conv_id) or not file_access_scope:
                file_access_scope = {"mode": "selected_folder"}
                set_live_local_file_scope(conv_id, (), False)

        self._require_open_profile()
        if conv_id in self._deleting_conversations:
            raise ValueError("This conversation is being deleted.")

        async def reject_busy_turn() -> bool:
            if not self._turn_busy(conv_id):
                return False
            await self._send(
                connection,
                {
                    "type": "error",
                    "id": frame.get("id"),
                    "message": "One sec — still chewing on the last one!",
                },
            )
            return True

        # Attachments always start a turn. Reject before writing any uploads.
        if raw_attachments and await reject_busy_turn():
            return
        media_paths: list[str] = []
        attachment_meta: list[dict[str, Any]] = []
        if raw_attachments:
            media_dir = collie_home() / "media" / "uploads"
            media_paths, rejection = store_inbound_attachments(
                raw_attachments,
                media_dir=media_dir,
                logger=logger,
            )
            if rejection:
                await self._send(
                    connection,
                    {
                        "type": "error",
                        "id": frame.get("id"),
                        "message": _ATTACHMENT_ERRORS.get(
                            rejection, "I could not attach that file."
                        ),
                    },
                )
                return
            for item, saved_path in zip(raw_attachments, media_paths, strict=False):
                metadata = {
                    "name": str(item.get("name") or Path(saved_path).name),
                    "mime": str(item.get("mime") or "application/octet-stream"),
                    "size": int(item.get("size") or 0),
                    "path": saved_path,
                }
                preview_data_url = _safe_preview_data_url(item)
                if preview_data_url is not None:
                    metadata["preview_data_url"] = preview_data_url
                attachment_meta.append(metadata)

        created_conversation = conversation is None
        if conversation is None:
            conversation = self.db.create_conversation(
                project_path=project_path, desktop_origin=True
            )
            conv_id = conversation["id"]
            self.db.set_conversation_mode(conv_id, "execute")
            conversation["execution_mode"] = "execute"
        else:
            project_path = selected_project_path

        def save_project() -> None:
            if project_path and conversation.get("project_path") != project_path:
                self.db.set_conversation_project(conv_id, project_path)

        def conversation_closed() -> bool:
            return (
                self._clearing_data
                or conv_id in self._deleting_conversations
                or self.db.get_conversation(conv_id) is None
            )

        command_result: dict[str, Any] | None = None
        agent_content = content
        message_metadata: dict[str, Any] | None = None
        session_key, command_origin = (
            self._session_target(conv_id)
            if self._session_target is not None
            else (desktop_session_key(conv_id), "desktop")
        )
        execution_mode = str(conversation.get("execution_mode") or "execute")
        if (
            self._command_runner is not None
            and not raw_attachments
            and self._command_requires_approval is not None
            and self._command_requires_approval(content)
        ):
            save_project()
            # Approval-gated commands (/model switch) await a user approval
            # that resolves over THIS socket. Run them in a background task
            # so the receive loop stays free to process resolve_approval —
            # awaiting inline would deadlock until the approval times out.
            user_msg = self.db.add_message(
                conv_id, "user", content, attachments=attachment_meta or None
            )
            # Register before the first send. Another client can clear or
            # delete the conversation while this acknowledgement is blocked.
            acknowledged = asyncio.Event()
            task = asyncio.create_task(
                self._run_approval_command_task(
                    conv_id,
                    acknowledged=acknowledged,
                    user_message=user_msg,
                    content=content,
                    session_key=session_key,
                    origin=command_origin,
                    execution_mode=execution_mode,
                )
            )
            self._track_chat_command(conv_id, task)
            try:
                await self._send(
                    connection,
                    {
                        "type": "ok",
                        "id": frame.get("id"),
                        "data": {
                            "conversation_id": conv_id,
                            "message": user_msg,
                            "command_handled": False,
                        },
                    },
                )
            except BaseException:
                task.cancel()
                raise
            acknowledged.set()
            return
        if self._command_runner is not None and not raw_attachments:

            async def run_command() -> dict[str, Any] | None:
                return await self._command_runner(
                    content,
                    session_key=session_key,
                    origin=command_origin,
                    conversation_id=conv_id,
                    execution_mode=execution_mode,
                )

            if content.startswith("/"):
                # /compact and other inline commands can suspend. Cancel their
                # work independently of the socket's receive loop.
                task = asyncio.create_task(run_command())
                self._track_chat_command(conv_id, task)
                try:
                    command_result = await task
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                    raise ValueError("This chat was closed before the command finished.") from None
                if conversation_closed():
                    raise ValueError("This chat was closed before the command finished.")
            else:
                command_result = await run_command()
            if command_result and command_result.get("new_conversation"):
                conversation = self.db.create_conversation(
                    title="New chat",
                    desktop_origin=True,
                    project_path=project_path,
                )
                conv_id = str(conversation["id"])
                # Keep the user's message in the fresh conversation (it was
                # sent to a conversation that no longer exists).
                user_echo = self.db.add_message(
                    conv_id, "user", content, attachments=attachment_meta or None
                )
                assistant_msg = self.db.add_message(
                    conv_id,
                    "assistant",
                    str(command_result.get("content") or ""),
                    card_type=command_result.get("card_type"),
                    card_data=command_result.get("card_data"),
                )
                await self._send(
                    connection,
                    {
                        "type": "ok",
                        "id": frame.get("id"),
                        "data": {
                            "conversation_id": conv_id,
                            "command_handled": True,
                        },
                    },
                )
                if conversation_closed():
                    return
                await self.broadcast(
                    {
                        "type": "message",
                        "conversation_id": conv_id,
                        "message": user_echo,
                    }
                )
                if conversation_closed():
                    return
                await self.broadcast(
                    {
                        "type": "message",
                        "conversation_id": conv_id,
                        "message": assistant_msg,
                    }
                )
                return
            if command_result and command_result.get("starter_conversation"):
                # /get-started (and desktop /start): open/seed the starter
                # conversation. An empty conversation created for this frame
                # becomes the starter; the command text is a control
                # instruction and is never persisted as a chat bubble.
                starter = ensure_starter_conversation(
                    self.db,
                    reuse_conversation_id=conv_id if created_conversation else None,
                )
                starter_conv_id = str(starter["conversation"]["id"])
                if starter.get("greeting") is not None:
                    await self.broadcast(
                        {
                            "type": "message",
                            "conversation_id": starter_conv_id,
                            "message": starter["greeting"],
                        }
                    )
                await self._send(
                    connection,
                    {
                        "type": "ok",
                        "id": frame.get("id"),
                        "data": {
                            "conversation_id": starter_conv_id,
                            "command_handled": True,
                            "starter_conversation": True,
                        },
                    },
                )
                return
            if command_result and not command_result.get("handled"):
                agent_content = str(command_result.get("forward_prompt") or content)
                raw_message_metadata = command_result.get("message_metadata")
                if isinstance(raw_message_metadata, dict):
                    message_metadata = dict(raw_message_metadata)

        # Control commands such as /stop must still work during a live turn.
        handled = bool(command_result and command_result.get("handled"))
        if not handled and await reject_busy_turn():
            return
        save_project()

        # First real reply in the starter thread: remember the user's name
        # (approval-free ProfileStore write; whatever they said, or nothing).
        # Commands never count as a name.
        if command_result is None:
            capture_starter_name(self.db, self._profile_store, conv_id, content)

        title_request: tuple[str, str] | None = None
        user_msg = self.db.add_message(
            conv_id,
            "user",
            content,
            attachments=attachment_meta or None,
        )
        message_metadata = {**(message_metadata or {}), "message_id": user_msg["id"]}
        if conversation.get("title") in (None, "", "New chat"):
            title_source = content or attachment_meta[0]["name"]
            title = _fallback_chat_title(title_source)
            self.db.rename_conversation(conv_id, title)
            if (
                content
                and self._title_generator is not None
                and not message_metadata.get("parallel_tasks")
            ):
                title_request = (content, title)

        # Reserve the turn before yielding to a slow client. Another connection
        # can stop it, but the model must wait for the user message broadcast.
        task = None
        acknowledged = asyncio.Event()
        if not handled and self._chat_runner is not None:
            mode = str(
                frame.get("execution_mode")
                or ("execute" if created_conversation else conversation.get("execution_mode"))
                or "execute"
            )
            self.db.set_conversation_mode(conv_id, mode)
            task = asyncio.create_task(
                self._run_chat_turn(
                    conv_id,
                    agent_content,
                    media_paths,
                    execution_mode=mode,
                    project_path=project_path,
                    file_access_scope=file_access_scope,
                    message_metadata=message_metadata,
                    title_request=title_request,
                )
            )
            self._track_chat_task(
                conv_id, task, _TurnState(acknowledged=acknowledged, user_message=user_msg)
            )

        try:
            await self._send(
                connection,
                {
                    "type": "ok",
                    "id": frame.get("id"),
                    "data": {
                        "conversation_id": conv_id,
                        "message": user_msg,
                        "command_handled": handled,
                    },
                },
            )
        except BaseException:
            if task is not None:
                self._cancel_turn(task)
            raise
        if task is not None:
            acknowledged.set()
            return
        if conversation_closed():
            return
        await self.broadcast({"type": "message", "conversation_id": conv_id, "message": user_msg})

        if command_result and command_result.get("handled"):
            if conversation_closed():
                return
            assistant_msg = self.db.add_message(
                conv_id,
                "assistant",
                str(command_result.get("content") or ""),
                card_type=command_result.get("card_type"),
                card_data=command_result.get("card_data"),
            )
            await self.broadcast(
                {
                    "type": "message",
                    "conversation_id": conv_id,
                    "message": assistant_msg,
                }
            )
            return

        if self._chat_runner is None:
            await self.broadcast(
                {
                    "type": "error",
                    "conversation_id": conv_id,
                    "message": "I'm not hooked up to a model yet. Add a provider in Settings.",
                }
            )
            return

    async def _run_approval_command_task(
        self,
        conv_id: str,
        *,
        acknowledged: asyncio.Event,
        user_message: dict[str, Any],
        content: str,
        session_key: str,
        origin: str,
        execution_mode: str,
    ) -> None:
        """Execute an approval-gated command outside the frame handler.

        The command's authorization awaits a user resolution that arrives as
        a frame on the same socket; running it inline would block the
        receive loop until the approval times out.
        """
        if self._command_runner is None:
            return
        try:
            await acknowledged.wait()
            await self.broadcast(
                {"type": "message", "conversation_id": conv_id, "message": user_message}
            )
            result = await self._command_runner(
                content,
                session_key=session_key,
                origin=origin,
                conversation_id=conv_id,
                execution_mode=execution_mode,
            )
        except Exception:
            logger.exception("Approval-gated command failed")
            return
        if not result or not result.get("handled"):
            return
        assistant_msg = self.db.add_message(
            conv_id,
            "assistant",
            str(result.get("content") or ""),
            card_type=result.get("card_type"),
            card_data=result.get("card_data"),
        )
        await self.broadcast(
            {
                "type": "message",
                "conversation_id": conv_id,
                "message": assistant_msg,
            }
        )

    async def _generate_conversation_title(
        self,
        conversation_id: str,
        first_request: str,
        provisional_title: str,
    ) -> None:
        try:
            generated = await self._title_generator(first_request)
            title = " ".join(str(generated or "").strip().strip("\"'`").split())
            title = title[:48].rstrip(" .,:;!?-")
            current = self.db.get_conversation(conversation_id)
            if not title or current is None or current.get("title") != provisional_title:
                return
            self.db.rename_conversation(conversation_id, title)
            updated = self.db.get_conversation(conversation_id)
            await self.broadcast(
                {
                    "type": "conversation_updated",
                    "conversation": updated,
                }
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("Automatic chat title generation failed")

    def _finish_current_step(
        self, run_id: str, *, error: str | None = None
    ) -> dict[str, Any] | None:
        """Settle the step without yielding before its caller closes the run."""
        current = self.db.get_current_run_step(run_id)
        if current is None:
            return None
        self.db.update_run_task_step(
            run_id,
            str(current["step_key"]),
            status="failed" if error is not None else "skipped",
            error_message=error,
            summary="Stopped by the user." if error is None else None,
        )
        return next(
            (
                step
                for step in self.db.list_run_steps(run_id)
                if step["step_key"] == current["step_key"]
            ),
            None,
        )

    async def _finalize_plan_run_task(self, run_id: str) -> dict[str, Any] | None:
        """Finalize a reviewed run from persisted step truth and publish it."""
        task = self.db.get_run_task(run_id)
        if task is None:
            self.db.transition_run(run_id, "completed")
            await self.broadcast({"type": "run_completed", "run": self.db.get_run(run_id)})
            return None

        change = self.db.get_plan_change_request(run_id)
        if change is not None and str(change.get("status") or "") == "requested":
            await self._finalize_requested_plan_change(run_id)
            return None
        if change is not None and str(change.get("status") or "") in {
            "finalized",
            "replanned",
        }:
            await self._finalize_requested_plan_change(run_id)
            return None

        steps = self.db.list_run_steps(run_id)
        statuses = {str(step.get("status") or "") for step in steps}
        if "blocked" in statuses:
            self.db.transition_run(
                run_id,
                "failed",
                error_code="step_blocked",
                error_message="A planned outcome is blocked.",
            )
            await self.broadcast({"type": "run_failed", "run": self.db.get_run(run_id)})
        elif "failed" in statuses:
            self.db.transition_run(
                run_id,
                "failed",
                error_code="step_failed",
                error_message="A planned outcome failed.",
            )
            await self.broadcast({"type": "run_failed", "run": self.db.get_run(run_id)})
        elif steps and all(
            str(step.get("status") or "") in {"completed", "skipped"} for step in steps
        ):
            self.db.transition_run(run_id, "completed")
            await self.broadcast({"type": "run_completed", "run": self.db.get_run(run_id)})
        else:
            failed_step = self._finish_current_step(
                run_id, error="The run ended before this outcome was finished."
            )
            self.db.transition_run(
                run_id,
                "failed",
                error_code="incomplete_plan",
                error_message="The run ended before every planned outcome was finished.",
            )
            await self._broadcast_step_update(run_id, failed_step)
            await self.broadcast({"type": "run_failed", "run": self.db.get_run(run_id)})
        task = self.db.get_run_task(run_id)
        await self._broadcast_task_state(task)
        return task

    async def _run_chat_turn(
        self,
        conv_id: str,
        content: str,
        media: list[str] | None = None,
        *,
        execution_mode: str = "plan",
        run_id: str | None = None,
        plan_id: str | None = None,
        plan_version: int | None = None,
        project_path: str | None = None,
        file_access_scope: dict[str, Any] | None = None,
        message_metadata: dict[str, Any] | None = None,
        title_request: tuple[str, str] | None = None,
    ) -> None:
        streamed = False
        parts: list[str] = []
        tool_results: list[str] = []
        turn_task_snapshot: dict[str, Any] | None = None

        async def on_stream(delta: str) -> None:
            nonlocal streamed
            if not streamed:
                streamed = True
                await self.send_thinking(conv_id, "generating")
            parts.append(delta)
            await self.broadcast({"type": "delta", "conversation_id": conv_id, "text": delta})

        async def on_superseded_response(content: str) -> None:
            """Deliver a complete answer that a mid-turn steer superseded.

            The runner keeps the superseded answer in model history but only
            emits the follow-up response as the turn's outbound; without this,
            the streamed text the user already watched never lands in the
            transcript (it only reappears if the agent re-quotes it later).
            Persist it as its own assistant message right away so it stays
            chronologically before the follow-up answer.
            """
            if not content:
                return
            superseded_msg = self.db.add_message(conv_id, "assistant", content)
            await self.broadcast(
                {
                    "type": "message",
                    "conversation_id": conv_id,
                    "message": superseded_msg,
                }
            )

        def check_plan_startup() -> None:
            # Change plan can finalize while a startup broadcast waits for a client.
            # Use the cancellation path to preserve the terminal message and reason.
            if run_id and (self.db.get_run(run_id) or {}).get("error_code") == "plan_superseded":
                raise asyncio.CancelledError

        async def finish_material_boundary() -> None:
            if not run_id:
                return
            remaining = max(0, self._active_material_runs.get(run_id, 0) - 1)
            if remaining:
                self._active_material_runs[run_id] = remaining
                return
            self._active_material_runs.pop(run_id, None)
            change = self.db.get_plan_change_request(run_id)
            if change is not None and str(change.get("status") or "") == "requested":
                await self._finalize_requested_plan_change(run_id)

        async def on_progress(text: str = "", **kwargs: Any) -> None:
            nonlocal turn_task_snapshot
            if phrase := kwargs.get("parallel_progress"):
                await self.broadcast(
                    {
                        "type": "thinking",
                        "conversation_id": conv_id,
                        **phrase_for_state("processing"),
                        "phrase": phrase,
                    }
                )
                return
            for event in kwargs.get("tool_events") or []:
                if not isinstance(event, dict):
                    continue
                phase = str(event.get("phase") or "")
                tool_name = str(event.get("name") or "")
                is_task_tool = tool_name == "manage_task_checklist"
                arguments = event.get("arguments")
                arguments = arguments if isinstance(arguments, dict) else {}
                permission = classify_tool(None, tool_name, arguments)
                is_material_tool = (
                    run_id is not None
                    and permission.risk != Risk.READ
                    and tool_name not in {"manage_task_checklist", "present_plan"}
                )
                if phase == "start":
                    await self.send_thinking(conv_id, thinking_state_for_tool(tool_name))
                    if is_material_tool and run_id:
                        self._active_material_runs[run_id] = (
                            self._active_material_runs.get(run_id, 0) + 1
                        )
                    if run_id and not is_task_tool:
                        current = self.db.get_current_run_step(run_id)
                        if current is not None:
                            updated = self.db.upsert_run_step(
                                run_id,
                                str(current["step_key"]),
                                ordinal=int(current["ordinal"]),
                                title=str(current["title"]),
                                status=str(current["status"]),
                                tool_name=tool_name,
                            )
                            await self._broadcast_run_step(run_id, updated)
                    continue

                result = event.get("result")
                data: dict[str, Any] | None = None
                if phase == "end" and isinstance(result, str):
                    tool_results.append(result)
                    try:
                        parsed = json.loads(result)
                    except (TypeError, json.JSONDecodeError):
                        parsed = None
                    data = parsed if isinstance(parsed, dict) else None
                    terminal_message = (
                        data.get("plan_change_terminal_message") if data is not None else None
                    )
                    if (
                        isinstance(terminal_message, dict)
                        and terminal_message.get("conversation_id") == conv_id
                    ):
                        terminal_state = terminal_message.get("task_state")
                        if isinstance(terminal_state, dict):
                            await self.broadcast(
                                {
                                    "type": "task_state",
                                    "conversation_id": conv_id,
                                    "task": terminal_state,
                                }
                            )
                        await self.broadcast(
                            {
                                "type": "message",
                                "conversation_id": conv_id,
                                "message": terminal_message,
                            }
                        )
                    if data is not None and data.get("card_type"):
                        preview = dict(data)
                        preview.pop("card_type", None)
                        preview.pop("plan_change_terminal_message", None)
                        await self.broadcast(
                            {
                                "type": "card",
                                "conversation_id": conv_id,
                                "card_type": data["card_type"],
                                "card_data": preview,
                            }
                        )
                    if (
                        is_task_tool
                        and data is not None
                        and data.get("type") == "task_state"
                        and data.get("conversation_id") == conv_id
                        and isinstance(data.get("task"), dict)
                    ):
                        turn_task_snapshot = dict(data["task"])
                        await self.broadcast(data)
                        if run_id and data["task"].get("source") == "plan_run":
                            arguments = event.get("arguments")
                            step_key = str(
                                arguments.get("step_key") or ""
                                if isinstance(arguments, dict)
                                else ""
                            )
                            updated = next(
                                (
                                    step
                                    for step in self.db.list_run_steps(run_id)
                                    if str(step.get("step_key") or "") == step_key
                                ),
                                None,
                            )
                            if updated is not None:
                                run = self.db.get_run(run_id)
                                await self.broadcast(
                                    {
                                        "type": "run_step_updated",
                                        "conversation_id": str(
                                            (run or {}).get("conversation_id") or ""
                                        ),
                                        "step": updated,
                                    }
                                )

                if not run_id or is_task_tool:
                    continue
                current = self.db.get_current_run_step(run_id)
                if current is None:
                    if is_material_tool and phase in {"end", "error"}:
                        await finish_material_boundary()
                    continue
                if phase == "end":
                    safe_tool_name = tool_name.strip()[:100] or "Tool"
                    updated = self.db.upsert_run_step(
                        run_id,
                        str(current["step_key"]),
                        ordinal=int(current["ordinal"]),
                        title=str(current["title"]),
                        status=str(current["status"]),
                        tool_name=tool_name,
                        output_summary=f"{safe_tool_name} finished successfully.",
                    )
                    await self._broadcast_run_step(run_id, updated)
                elif phase == "error":
                    self.db.update_run_task_step(
                        run_id,
                        str(current["step_key"]),
                        status="failed",
                        error_message=_public_error_message(
                            event.get("error"), fallback="Tool execution failed."
                        ),
                    )
                    failed_step = next(
                        (
                            step
                            for step in self.db.list_run_steps(run_id)
                            if step["step_key"] == current["step_key"]
                        ),
                        None,
                    )
                    await self._broadcast_run_step(run_id, failed_step)
                if is_material_tool and phase in {"end", "error"}:
                    await finish_material_boundary()

        turn = self._turns.get(asyncio.current_task()) or _TurnState()
        try:
            if turn.acknowledged is not None:
                await turn.acknowledged.wait()
                await self.broadcast(
                    {"type": "message", "conversation_id": conv_id, "message": turn.user_message}
                )
                turn.user_message = None
            if turn.superseded_checklist is not None:
                await self._publish_superseded_checklist(turn.superseded_checklist)
            if turn.phase == "stop_requested":
                raise asyncio.CancelledError
            turn.phase = "running"
            if run_id:
                check_plan_startup()
                self.db.transition_run(run_id, "running")
                await self.broadcast({"type": "run_started", "run": self.db.get_run(run_id)})
                await self._broadcast_task_state(self.db.get_run_task(run_id))
            await self.send_thinking(conv_id, "processing")
            check_plan_startup()
            chat_kwargs = {
                "conversation_id": conv_id,
                "on_stream": on_stream,
                "on_progress": on_progress,
                "on_superseded_response": on_superseded_response,
                "execution_mode": execution_mode,
                "run_id": run_id,
                "plan_id": plan_id,
                "plan_version": plan_version,
                "project_path": project_path,
                "file_access_scope": file_access_scope,
            }
            if media:
                chat_kwargs["media"] = media
            if message_metadata is not None:
                chat_kwargs["message_metadata"] = dict(message_metadata)
            parameters = inspect.signature(self._chat_runner).parameters
            accepts_extra = any(
                item.kind == inspect.Parameter.VAR_KEYWORD for item in parameters.values()
            )
            if not accepts_extra:
                chat_kwargs = {
                    key: value for key, value in chat_kwargs.items() if key in parameters
                }
            outbound = await self._chat_runner(content, **chat_kwargs)
            if (getattr(outbound, "metadata", None) or {}).get("_stop_reason") == "error":
                raise _ProviderChatError(
                    "I couldn't get a reply from your model provider. Open Settings → Providers "
                    "to check your API key or sign in again, then retry."
                )
        except asyncio.CancelledError:
            turn.phase = "finishing"
            if run_id:
                self._active_material_runs.pop(run_id, None)
                run = self.db.get_run(run_id)
                if str((run or {}).get("error_code") or "") == "plan_superseded":
                    terminal_task = self.db.get_run_task(run_id)
                    await self._broadcast_task_state(terminal_task)
                    message = self.db.claim_plan_change_terminal_message(run_id)
                    if message is not None:
                        await self.broadcast(
                            {
                                "type": "message",
                                "conversation_id": conv_id,
                                "message": message,
                            }
                        )
                    await self.send_thinking(conv_id, "idle")
                    return
            terminal_task: dict[str, Any] | None = None
            if run_id:
                skipped_step = self._finish_current_step(run_id)
                self.db.transition_run(run_id, "cancelled")
                await self._broadcast_step_update(run_id, skipped_step)
                terminal_task = self.db.get_run_task(run_id)
                await self._broadcast_task_state(terminal_task)
            else:
                active = self.db.get_active_task(conv_id)
                if active is not None and active.get("source") == "checklist":
                    terminal_task = self.db.cancel_task_checklist(
                        str(active["id"]),
                        expected_revision=int(active["revision"]),
                        reason="Stopped by the user.",
                    )
                    await self._broadcast_task_state(terminal_task)
                elif (
                    turn_task_snapshot is not None
                    and turn_task_snapshot.get("source") == "checklist"
                    and turn_task_snapshot.get("status") != "active"
                ):
                    terminal_task = turn_task_snapshot
            await self.send_thinking(conv_id, "idle")
            stopped_message = self.db.add_message(
                conv_id,
                "assistant",
                "Stopped.",
                task_state=(
                    self._renderer_task(terminal_task) if terminal_task is not None else None
                ),
            )
            await self.broadcast(
                {
                    "type": "message",
                    "conversation_id": conv_id,
                    "message": stopped_message,
                }
            )
            return
        except Exception as e:
            turn.phase = "finishing"
            safe_error = _public_error_message(e)
            if run_id:
                self._active_material_runs.pop(run_id, None)
            terminal_task: dict[str, Any] | None = None
            plan_superseded = False
            if run_id:
                run = self.db.get_run(run_id)
                plan_superseded = str((run or {}).get("error_code") or "") == "plan_superseded"
                if plan_superseded:
                    terminal_task = self.db.get_run_task(run_id)
                else:
                    failed_step = self._finish_current_step(run_id, error=safe_error)
                    self.db.transition_run(
                        run_id,
                        "failed",
                        error_code="chat_turn_failed",
                        error_message=safe_error,
                    )
                    await self._broadcast_step_update(run_id, failed_step)
                    await self.broadcast({"type": "run_failed", "run": self.db.get_run(run_id)})
                    terminal_task = self.db.get_run_task(run_id)
                    await self._broadcast_task_state(terminal_task)
            else:
                active = self.db.get_active_task(conv_id)
                if active is not None and active.get("source") == "checklist":
                    failing = active.get("current_step_key") or next(
                        (
                            step["key"]
                            for step in active.get("steps", [])
                            if step.get("status") == "pending"
                        ),
                        None,
                    )
                    if failing:
                        terminal_task = self.db.update_task_checklist(
                            str(active["id"]),
                            expected_revision=int(active["revision"]),
                            step_key=str(failing),
                            status="failed",
                            error_message=safe_error,
                        )
                        await self._broadcast_task_state(terminal_task)
                    else:
                        terminal_task = self.db.complete_task_checklist(
                            str(active["id"]),
                            expected_revision=int(active["revision"]),
                        )
                        await self._broadcast_task_state(terminal_task)
                elif (
                    turn_task_snapshot is not None
                    and turn_task_snapshot.get("source") == "checklist"
                    and turn_task_snapshot.get("status") != "active"
                ):
                    terminal_task = turn_task_snapshot
            if plan_superseded and run_id:
                await self._broadcast_task_state(terminal_task)
                message = self.db.claim_plan_change_terminal_message(run_id)
                if message is not None:
                    await self.broadcast(
                        {
                            "type": "message",
                            "conversation_id": conv_id,
                            "message": message,
                        }
                    )
                logger.info("Chat turn stopped for a requested plan change: {}", conv_id)
                await self.send_thinking(conv_id, "idle")
                return
            if isinstance(e, _ProviderChatError) and not tool_results and terminal_task is None:
                logger.warning("Chat turn ended in provider failure")
                await self.send_thinking(conv_id, "error")
                await self.broadcast(
                    {
                        "type": "error",
                        "conversation_id": conv_id,
                        "message": safe_error,
                        "recovery_action": "open_provider_settings",
                    }
                )
                return
            card_type, card_data = self._extract_card(tool_results)
            files_card_type, files_card_data = self._files_changed_card(tool_results, conv_id)
            if files_card_type:
                # The undo surface wins: a turn that changed files shows the
                # files_changed card (with its one-tap undo) over any info card.
                card_type, card_data = files_card_type, files_card_data
            failure_message = self.db.add_message(
                conv_id,
                "assistant",
                "I couldn't finish that task.",
                card_type=card_type,
                card_data=card_data,
                task_state=(
                    self._renderer_task(terminal_task) if terminal_task is not None else None
                ),
            )
            await self.broadcast(
                {
                    "type": "message",
                    "conversation_id": conv_id,
                    "message": failure_message,
                }
            )
            if isinstance(e, _ProviderChatError):
                logger.warning("Chat turn ended in provider failure after tool work")
            else:
                logger.exception("Chat turn failed for {}", conv_id)
            await self.send_thinking(conv_id, "error")
            await self.broadcast(
                {
                    "type": "error",
                    "conversation_id": conv_id,
                    "message": safe_error,
                    "detail": safe_error,
                    **(
                        {"recovery_action": "open_provider_settings"}
                        if isinstance(e, _ProviderChatError)
                        else {}
                    ),
                }
            )
            return

        turn.phase = "finishing"
        if run_id:
            self._active_material_runs.pop(run_id, None)

        still_working = 0
        if self._subagents_running is not None:
            try:
                still_working = self._subagents_running(conv_id)
            except Exception:
                still_working = 0

        terminal_task: dict[str, Any] | None = None
        if run_id:
            terminal_task = await self._finalize_plan_run_task(run_id)
        else:
            active = self.db.get_active_task(conv_id)
            if active is not None and active.get("source") == "checklist" and not still_working:
                failing = active.get("current_step_key") or next(
                    (
                        step["key"]
                        for step in active.get("steps", [])
                        if step.get("status") == "pending"
                    ),
                    None,
                )
                if failing:
                    terminal_task = self.db.update_task_checklist(
                        str(active["id"]),
                        expected_revision=int(active["revision"]),
                        step_key=str(failing),
                        status="failed",
                        error_message="The turn ended before this outcome was finished.",
                    )
                else:
                    terminal_task = self.db.complete_task_checklist(
                        str(active["id"]), expected_revision=int(active["revision"])
                    )
                await self._broadcast_task_state(terminal_task)
            elif (
                turn_task_snapshot is not None
                and turn_task_snapshot.get("source") == "checklist"
                and turn_task_snapshot.get("status") != "active"
            ):
                terminal_task = turn_task_snapshot

        card_type, card_data = self._extract_card(tool_results)
        files_card_type, files_card_data = self._files_changed_card(tool_results, conv_id)
        if files_card_type:
            # The undo surface wins: a turn that changed files shows the
            # files_changed card (with its one-tap undo) over any info card.
            card_type, card_data = files_card_type, files_card_data
        final = getattr(outbound, "content", None) or "".join(parts)
        if title_request and final and self._title_generator is not None:
            first_request, provisional_title = title_request
            transcript = json.dumps(
                {"user_request": first_request[:2000], "assistant_answer": final[:4000]},
                ensure_ascii=False,
            )
            title_task = asyncio.create_task(
                self._generate_conversation_title(conv_id, transcript, provisional_title)
            )
            self._background_tasks.add(title_task)
            title_task.add_done_callback(self._background_tasks.discard)
        message_task = terminal_task
        if run_id:
            change = self.db.get_plan_change_request(run_id)
            if change is not None and change.get("terminal_message_id"):
                message_task = None
        assistant_msg = self.db.add_message(
            conv_id,
            "assistant",
            final or "",
            card_type=card_type,
            card_data=card_data,
            task_state=(self._renderer_task(message_task) if message_task is not None else None),
        )
        # If the turn handed work to a subagent, keep the bar on "buddy" —
        # the runtime's outbound consumer sends "done" when the result lands.
        await self.send_thinking(conv_id, "buddy" if still_working else "done")
        await self.broadcast(
            {
                "type": "message",
                "conversation_id": conv_id,
                "message": assistant_msg,
            }
        )

    @staticmethod
    def _extract_card(tool_results: list[str]) -> tuple[str | None, Any]:
        import json as _json

        for raw in reversed(tool_results):
            try:
                data = _json.loads(raw)
            except (TypeError, _json.JSONDecodeError):
                continue
            if isinstance(data, dict) and data.get("card_type"):
                card_type = data.pop("card_type", None)
                data.pop("plan_change_terminal_message", None)
                return card_type, data
        return None, None

    @staticmethod
    def _files_changed_card(
        tool_results: list[str], conversation_id: str
    ) -> tuple[str | None, Any]:
        """Build a ``files_changed`` card from this turn's undo journal entries.

        LocalFilesTool writes carry ``undo_entry_id`` in their result JSON;
        each becomes one card row the UI can take back with a single tap.
        Returns ``(None, None)`` when the turn changed no local files.
        """
        import json as _json

        write_operations = frozenset({"create", "overwrite", "edit", "save"})
        files: list[dict[str, str]] = []
        seen: set[str] = set()
        for raw in tool_results:
            try:
                data = _json.loads(raw)
            except (TypeError, _json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            entry_id = data.get("undo_entry_id")
            operation = str(data.get("operation") or "")
            path = str(data.get("path") or "")
            if not entry_id or operation not in write_operations or not path:
                continue
            if entry_id in seen:
                continue
            seen.add(str(entry_id))
            files.append(
                {
                    "path": path,
                    "status": "added" if operation == "create" else "modified",
                    "undo_entry_id": str(entry_id),
                }
            )
        if not files:
            return None, None
        return "files_changed", {"files": files, "conversation_id": conversation_id}
