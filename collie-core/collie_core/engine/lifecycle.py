"""Scope direct turns to host consent, private state and child lifetimes."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from weakref import WeakValueDictionary

from nanobot.agent.hook import AgentHook
from nanobot.agent.tools.registry import ToolRegistry


class DesktopAdmission:
    """Serialize host-owned grants before upstream takes its own session lock."""

    def __init__(self):
        self._locks = WeakValueDictionary()
        self._pending = {}

    @asynccontextmanager
    async def enter(self, key):
        lock = self._locks.setdefault(key, asyncio.Lock())
        task = asyncio.current_task()
        pending = self._pending.setdefault(key, set())
        pending.add(task)
        try:
            async with lock:
                yield
        finally:
            pending.discard(task)
            if not pending:
                self._pending.pop(key, None)

    def keys(self):
        return self._pending.keys()

    def tasks(self, key):
        return set(self._pending.get(key, ()))


class SteeringWindow(AgentHook):
    """Stop accepting input before the runner takes its final FIFO snapshot."""

    def __init__(self):
        super().__init__()
        self.queue = asyncio.Queue(maxsize=16)
        self.accepting = False

    async def before_model_request(self):
        self.accepting = True

    def finalize_content(self, context, content):
        self.accepting = False
        return content

    async def after_iteration(self, context):
        self.accepting = False

    async def on_error(self, context):
        self.accepting = False


def shared_registry(source, excluded):
    """A filtered view never falls back to the unrestricted default registry."""
    if hasattr(source, "excluding"):
        return source.excluding(frozenset(excluded))
    filtered = ToolRegistry()
    for name in source.tool_names:
        tool = source.get(name)
        if tool is not None and name not in excluded:
            filtered.register(tool)
    return filtered


async def desktop_turn(loop, content, **options):
    from .turns import process_direct

    if not hasattr(loop, "collie_children"):
        return await process_direct(loop, content, **options)
    from .file_access import file_access_turn

    key = options["session_key"]
    permission = options.get("permission_context") or {}
    shared = options.get("channel") == "shared-private"
    async with AsyncExitStack() as stack:
        admission = getattr(loop, "desktop_admission", None)
        if admission is not None:
            await stack.enter_async_context(admission.enter(key))
        if shared:
            if loop.commands.command_name(content.strip()):
                raise ValueError("Commands aren't available in shared chats.")
            await stack.enter_async_context(loop.sessions.shared_private(key))
        elif permission.get("origin") == "chat":
            if key.startswith("collie:") and hasattr(loop, "branch_db"):
                from .branching import branch_turn

                await stack.enter_async_context(branch_turn(loop, content, options))
            scope = options.get("workspace_scope") or {}
            if scope.get("access_mode", "restricted") != "restricted":
                raise ValueError("Desktop workspace access must be restricted")
            stack.enter_context(
                file_access_turn(
                    permission["conversation_id"],
                    project_path=scope.get("project_path") or loop.workspace,
                    file_access_scope=scope.get("file_access_scope"),
                )
            )
        try:
            return await process_direct(loop, content, **options)
        except (asyncio.CancelledError, Exception):
            if not shared:
                await loop.collie_children.cancel_by_session(key)
            raise
        finally:
            if shared:
                await loop.collie_children.cancel_by_session(key)
