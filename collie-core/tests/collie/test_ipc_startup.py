"""The normal startup path should bind immediately without a stale-port probe."""

import errno
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from collie_core import lifecycle
from collie_core.runtime import CollieRuntime


@pytest.fixture
def startup(monkeypatch):
    ipc = SimpleNamespace(start=AsyncMock(), port=3818)
    reclaim = Mock(return_value=True)
    monkeypatch.setattr(lifecycle, "reclaim_stale_core_port", reclaim)
    return SimpleNamespace(ipc=ipc), reclaim


async def test_available_port_skips_reclaim(startup):
    runtime, reclaim = startup
    await CollieRuntime._start_ipc(runtime)
    runtime.ipc.start.assert_awaited_once()
    reclaim.assert_not_called()


@pytest.mark.parametrize("code", [errno.EADDRINUSE, 10048])
async def test_occupied_port_retries_after_recovery(startup, code):
    runtime, reclaim = startup
    runtime.ipc.start.side_effect = [OSError(code, "occupied"), None]
    await CollieRuntime._start_ipc(runtime)
    reclaim.assert_called_once_with(runtime.ipc.port)
    assert runtime.ipc.start.await_count == 2


async def test_unrelated_os_error_does_not_reclaim(startup):
    runtime, reclaim = startup
    runtime.ipc.start.side_effect = PermissionError("denied")
    with pytest.raises(PermissionError):
        await CollieRuntime._start_ipc(runtime)
    reclaim.assert_not_called()


@pytest.mark.parametrize("recovered", [True, False])
async def test_unresolved_collision_stops_after_one_recovery(startup, recovered):
    runtime, reclaim = startup
    reclaim.return_value = recovered
    runtime.ipc.start.side_effect = OSError(errno.EADDRINUSE, "occupied")
    with pytest.raises(OSError, match="occupied"):
        await CollieRuntime._start_ipc(runtime)
    reclaim.assert_called_once_with(runtime.ipc.port)
    assert runtime.ipc.start.await_count == (2 if recovered else 1)


def test_windows_reclaim_excludes_current_python_host(monkeypatch):
    pid = os.getpid()
    result = SimpleNamespace(stdout=f"{pid}\n{pid + 1}\n")
    monkeypatch.setattr(lifecycle.subprocess, "run", Mock(return_value=result))
    assert lifecycle._windows_core_holders(3818) == [pid + 1]


def test_unconfigured_runtime_skips_agent_and_http_stack(tmp_path):
    # A fresh interpreter avoids imports from pytest collection and other tests.
    probe = '''
import sys
from collie_core.engine.metadata import upstream_active
from collie_core.runtime import CollieRuntime

runtime = CollieRuntime(port=0)
assert upstream_active()
assert runtime.loop is None
unexpected = {"nanobot.agent.runner", "httpx"} & sys.modules.keys()
assert not unexpected, unexpected
'''
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "PATH") if key in os.environ}
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMP", "TEMP"):
        env[key] = str(tmp_path)
    env.update(
        COLLIE_PREVIEW_ROOT=str(tmp_path),
        COLLIE_HOME=str(tmp_path / "core"),
        COLLIE_ACCOUNT_ID="startup-test",
    )
    subprocess.run(
        [sys.executable, "-B", "-s", "-c", probe],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        check=True,
        timeout=60,
    )
