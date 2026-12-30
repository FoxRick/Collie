"""Verify the installed distribution before activating desktop capabilities."""

from importlib.metadata import distribution
from pathlib import Path


def upstream_active() -> bool:
    import nanobot

    from .migration import _reviewed_release

    installed = distribution("nanobot-ai")
    if installed.version != _reviewed_release() or nanobot.__version__ != installed.version:
        raise RuntimeError("Installed nanobot version differs from the reviewed release")
    if not Path(installed.locate_file("nanobot/__init__.py")).samefile(nanobot.__file__):
        raise RuntimeError("A local nanobot package shadows the installed engine")
    return True


def engine_info() -> dict[str, object]:
    upstream_active()
    return {
        "source": "upstream",
        "version": distribution("nanobot-ai").version,
        "capabilities": ["temporary_chat", "skills", "subagents", "routines"],
    }
