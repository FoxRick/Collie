"""Collie-owned local Files consent, separate from generic engine access."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nanobot.security import workspace_access as _workspace

WorkspaceScopeError = _workspace.WorkspaceScopeError
_Grant = tuple[tuple[Path, ...], bool]
_MAX_ROOTS = 16
_WINDOWS = os.name == "nt"


def _windows_drive_type(anchor: str) -> int | None:
    try:
        import ctypes

        return int(ctypes.windll.kernel32.GetDriveTypeW(anchor))
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def is_local_filesystem_path(path: Path) -> bool:
    """Only absolute local paths. Unknown and mapped Windows drives fail closed."""
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
        return False
    return not _WINDOWS or _windows_drive_type(path.anchor) in {2, 3, 6}


def has_reparse_component(path: Path) -> bool:
    """Inspect existing ancestors before expanding links or creating a new file."""
    if not is_local_filesystem_path(path):
        return True
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return True
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            return True
    return False


def _root(value: Any) -> Path:
    if not isinstance(value, (str, Path)) or not str(value).strip() or "\0" in str(value):
        raise WorkspaceScopeError("Invalid file access directory")
    if str(value).startswith(("\\\\", "//")):
        raise WorkspaceScopeError("Cannot use a network directory")
    try:
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise WorkspaceScopeError("File access directories must be absolute")
        if not is_local_filesystem_path(path):
            raise WorkspaceScopeError("File access directories must be on a local drive")
        if has_reparse_component(path):
            raise WorkspaceScopeError("Symlink and junction paths are not available")
        resolved = path.resolve(strict=True)
        if resolved == Path(resolved.anchor) or not is_local_filesystem_path(resolved):
            raise WorkspaceScopeError("Choose a local folder below the drive root")
        if not resolved.is_dir():
            raise WorkspaceScopeError("File access directories must exist")
        return resolved
    except (OSError, RuntimeError) as exc:
        raise WorkspaceScopeError("File access directories must exist") from exc


def validate_local_file_access_scope_payload(
    raw: Any, *, selected_folder: str | Path | None
) -> _Grant:
    if not isinstance(raw, dict):
        raise WorkspaceScopeError("file_access_scope must be an object")
    mode, roots = raw.get("mode"), raw.get("roots")
    if mode in ("selected_folder", "full_file_access"):
        if roots not in (None, []):
            raise WorkspaceScopeError(f"{mode} does not accept roots")
        if mode == "full_file_access":
            return (), True
        return ((_root(selected_folder),) if selected_folder is not None else ()), False
    if mode != "chosen_folders":
        raise WorkspaceScopeError(
            "file_access_scope.mode must be selected_folder, chosen_folders, or full_file_access"
        )
    if not isinstance(roots, list) or not roots:
        raise WorkspaceScopeError("chosen_folders requires one or more roots")
    if len(roots) > _MAX_ROOTS:
        raise WorkspaceScopeError(f"chosen_folders supports at most {_MAX_ROOTS} roots")
    return tuple(dict.fromkeys(_root(path) for path in roots)), False


@dataclass
class _FileTurn:
    conversation_id: str
    project: Path
    grant: _Grant
    live: _Grant | None = None


# A copied context must lose its authority even when an async child outlives
# its parent. Require the same object in the active table on every access.
_turn: ContextVar[_FileTurn | None] = ContextVar("collie_file_turn", default=None)
_active: dict[str, _FileTurn] = {}


@contextmanager
def file_access_turn(
    conversation_id: str, *, project_path: str | Path, file_access_scope: dict | None = None
) -> Iterator[None]:
    if not conversation_id or conversation_id in _active:
        raise WorkspaceScopeError("A distinct active conversation is required for file access")
    project = _root(project_path)
    grant = validate_local_file_access_scope_payload(
        {"mode": "selected_folder"} if file_access_scope is None else file_access_scope,
        selected_folder=project,
    )
    turn = _FileTurn(conversation_id, project, grant)
    token = _turn.set(turn)
    _active[conversation_id] = turn
    try:
        yield
    finally:
        _active.pop(conversation_id, None)
        _turn.reset(token)


def set_live_local_file_scope(
    conversation_id: str, roots: tuple[Path, ...], unrestricted: bool
) -> None:
    """The IPC owner supplies validated grants. Never queue one for a future turn."""
    turn = _active.get(conversation_id)
    if turn is not None:
        turn.live = (roots, unrestricted)
    elif legacy_set := getattr(_workspace, "set_live_local_file_scope", None):
        # The fork still binds and clears its own per-turn override.
        legacy_set(conversation_id, roots, unrestricted)


def live_local_file_scope(conversation_id: str) -> _Grant | None:
    turn = _active.get(conversation_id)
    if turn is not None:
        return turn.live
    legacy_get = getattr(_workspace, "live_local_file_scope", None)
    return legacy_get(conversation_id) if legacy_get else None


def file_grant(access: Any, conversation_id: str) -> tuple[list[Path], bool, Path | None]:
    """Return rechecked roots, full local access and the relative path anchor."""
    turn = _turn.get()
    if turn is not None:
        if _active.get(conversation_id or turn.conversation_id) is not turn:
            return [], False, None
        project = turn.project
        roots, unrestricted = turn.live or turn.grant
    else:
        # Only the legacy engine carries product file consent in ToolWorkspace.
        # Generic upstream project access alone is never a desktop file grant.
        if not hasattr(access, "unrestricted_local_files") or conversation_id in _active:
            return [], False, None
        project = access.project_path
        override = live_local_file_scope(conversation_id) if conversation_id else None
        roots, unrestricted = override or (
            access.allowed_local_file_roots,
            access.unrestricted_local_files,
        )
    try:
        if unrestricted:
            return [], True, _root(project)
        # An empty restricted override revokes any earlier full or chosen grant.
        allowed = [_root(path) for path in roots] if roots else [_root(project)]
        return allowed, False, allowed[0]
    except WorkspaceScopeError:
        return [], False, None
