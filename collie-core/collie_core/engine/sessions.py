"""Collie session ownership for the upstream SQLite engine."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from loguru import logger
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.session.manager import Session, SessionManager

_PRIVATE = ("ghost:", "shared-private:")


class NoTemporaryTools(ToolRegistry):
    # Preserve an explicit empty registry even if a caller tests its truthiness.
    def __bool__(self):
        return True


def _clean_draft(session, checkpoint=None):
    # The privacy module subclasses the agent runner. Opening a profile needs
    # the session store, but only a live draft needs the runner dependency.
    from .privacy import clean_draft

    return clean_draft(session, checkpoint)


def _check_fork(source_key, target_key):
    if source_key.startswith(_PRIVATE) or target_key.startswith(_PRIVATE):
        raise ValueError("Temporary chats cannot be copied into saved history.")


class _DesktopState:
    """Keep closed private keys out of upstream's create-on-read operations."""

    def __init__(self, owner):
        self.owner = owner

    def __getattr__(self, name):
        return getattr(self.owner, name)

    async def _read_private(self, key, read):
        session = await read(key)
        if session is None or session.policy.persist or session.policy.log_content:
            raise ValueError("This temporary chat is closed.")
        return session

    async def get_replay(self, key):
        if key.startswith(_PRIVATE):
            return await self._read_private(key, self.owner.read_replay)
        return await self.owner.get_replay(key)

    async def get(self, key):
        if key.startswith(_PRIVATE):
            return await self._read_private(key, self.owner.read)
        return await self.owner.get(key)

    async def get_header(self, key):
        if key.startswith(_PRIVATE):
            return await self._read_private(key, self.owner.read_header)
        return await self.owner.get_header(key)

    async def prepare_input(self, session):
        _clean_draft(session)
        await self.owner.prepare_input(session)

    async def finish_turn(self, session):
        _clean_draft(session)
        await self.owner.finish_turn(session)

    async def restore_interruption(self, session):
        _clean_draft(session)
        await self.owner.restore_interruption(session)

    async def checkpoint_view(self, draft, payload):
        await self.owner.checkpoint_view(draft, _clean_draft(draft, payload))

    async def import_messages(self, key, messages, *, metadata=None, require_empty=False):
        if key.startswith(_PRIVATE):
            raise ValueError("Private chat IDs cannot be imported.")
        snapshot = Session(key=key, messages=list(messages), metadata=dict(metadata or {}))
        _clean_draft(snapshot)
        return await self.owner.import_messages(
            key, snapshot.messages, metadata=snapshot.metadata, require_empty=require_empty
        )

    async def fork(self, source_key, target_key, *args, **kwargs):
        _check_fork(source_key, target_key)
        identity = self.owner.peek_identity(source_key)
        if identity is not None and not identity.policy.persist:
            raise ValueError("Temporary chats cannot be copied into saved history.")
        return await self.owner.fork(source_key, target_key, *args, **kwargs)


class DesktopSessionManager:
    """Register private keys in RAM before any engine checkpoint can run."""

    def __init__(self, workspace, *, sessions_root=None):
        self.workspace = Path(workspace)
        self.sessions_root = sessions_root or self.workspace.parent / "sessions"
        self.temporary: dict[str, Session] = {}
        self._registration_lock = asyncio.Lock()
        self._init_owner()

    def _init_owner(self):
        self.durable = SessionManager(self.workspace, sessions_root=self.sessions_root)
        self.state = _DesktopState(self.durable.state)

    def after_loop_closed(self):
        """Call after all turns drain and upstream AgentLoop.aclose closes its owner."""
        self.temporary.clear()
        self._init_owner()

    def __getattr__(self, name):
        return getattr(self.durable, name)

    def open(self):
        key = f"ghost:{uuid4().hex}"
        self.temporary[key] = Session(key=key)
        return key

    def get_or_create(self, key):
        if key.startswith(_PRIVATE):
            if key not in self.temporary:
                raise ValueError("This temporary chat is closed.")
            if not self.temporary[key].policy.persist:
                live = self.state.peek(key)
                if live is None or live.policy.persist:
                    raise ValueError("This temporary chat is closed.")
                return live
            return self.temporary[key]
        return self.durable.get_or_create(key)

    async def prepare_private(self, key):
        if not key.startswith(_PRIVATE) or key not in self.temporary:
            raise ValueError("This temporary chat is closed.")
        if not self.temporary[key].policy.persist:
            return
        # A 0.5.1 ephemeral turn alone can still save an early checkpoint.
        # Transient owner state preserves the transcript across turns in RAM.
        async with self._registration_lock:
            session = self.get_or_create(key)
            if not session.policy.persist:
                return
            owner = self.state
            if await owner.read_header(key) is not None:
                raise ValueError("This private session ID is already in use.")
            try:
                transient = await owner.register_transient(key)
                if (
                    self.temporary.get(key) is not session
                    or transient.policy.persist
                    or transient.policy.log_content
                ):
                    raise ValueError("This temporary chat is closed.")
                self.temporary[key] = transient
            except BaseException:
                # Cancellation can be delivered *after* registration committed.
                owner.forget_transient(key)
                raise

    @asynccontextmanager
    async def shared_private(self, key):
        if not key.startswith("shared-private:") or key in self.temporary:
            raise ValueError("Invalid or active shared run.")
        self.temporary[key] = Session(key=key)
        with logger.contextualize(temporary_chat=True):
            try:
                await self.prepare_private(key)
                yield
            finally:
                await self.aclose(key)

    def save(self, session):
        if session.key.startswith(_PRIVATE):
            return
        # Offline only. Live turns commit through the asynchronous owner.
        from .privacy import save_offline

        save_offline(self.durable, session)

    def close(self, key):
        if self.temporary.pop(key, None) is not None:
            self.state.forget_transient(key)

    async def aclose(self, key):
        private = self.temporary.pop(key, None)
        if private is None or private.policy.persist:
            return
        if key.startswith("shared-private:"):
            # Discard alone would leave any transient specialist children in memory.
            await self.state.delete(key, expected_generation=private.generation)
        else:
            await self.state.discard(key)

    def fork_session_before_user_index(self, source_key, target_key, *args, **kwargs):
        _check_fork(source_key, target_key)
        return self.durable.fork_session_before_user_index(source_key, target_key, *args, **kwargs)

    async def fork(self, source_key, target_key, before_user_index):
        return await self.state.fork(source_key, target_key, before_user_index)

    def delete_session(self, key):
        if key.startswith(_PRIVATE):
            existed = key in self.temporary
            self.close(key)
            return existed
        return self.durable.delete_session(key)

    async def delete(self, key):
        if key.startswith(_PRIVATE):
            existed = key in self.temporary
            await self.aclose(key)
            return existed
        return await self.state.delete(key)


async def delete_session(manager, key):
    """Allow legacy command hosts that supply only synchronous deletion."""
    if isinstance(manager, DesktopSessionManager):
        return await manager.delete(key)
    return manager.delete_session(key)
