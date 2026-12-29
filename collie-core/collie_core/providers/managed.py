"""Collie account inference through the authenticated Electron transport.

The bridge resolves a fresh account session on each call. The core never
receives a Supabase refresh token or a supplier credential.
"""

from __future__ import annotations

import os

from collie_core.engine.providers import ManagedProvider

MODEL = "collie-auto"


def managed_transport() -> tuple[str, str]:
    try:
        port = int(os.environ.get("COLLIE_KEYCHAIN_PORT", "0"))
    except ValueError:
        port = 0
    token = os.environ.get("COLLIE_KEYCHAIN_TOKEN", "")
    if not 1 <= port <= 65535 or not token:
        raise ValueError("Collie AI needs the desktop app. Please restart Collie.")
    return f"http://127.0.0.1:{port}/inference/v1", token


def managed_provider() -> ManagedProvider:
    base, token = managed_transport()
    return ManagedProvider(api_key=token, api_base=base, default_model=MODEL)
