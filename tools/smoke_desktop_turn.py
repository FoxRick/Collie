"""Verify two offline desktop starts with the actual packaged interpreter."""

import asyncio
import json
import os
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


async def exercise():
    from collie_core.runtime import CollieRuntime
    from collie_core.telemetry.recorder import RunRecorder
    from nanobot.providers.base import LLMProvider, LLMResponse

    class OfflineProvider(LLMProvider):
        def __init__(self):
            super().__init__(provider_name="offline")
            self.transcript = ""

        def get_default_model(self):
            return "fixture"

        async def chat(self, messages, tools=None, **kwargs):
            self.transcript = json.dumps(messages)
            return LLMResponse(content="offline-fixture-reply")

    for first in (True, False):
        runtime = CollieRuntime(port=0)
        provider = OfflineProvider()
        runtime._provider_override = lambda provider=provider: provider
        try:
            if first:
                runtime.db.create_conversation(conv_id="fixture")
            if not (await runtime._configure()).get("configured"):
                raise RuntimeError("Packaged loop failed to configure")
            if runtime.loop.tools.authorizer is not runtime.approvals:
                raise RuntimeError("Missing desktop approval broker")
            reply = await runtime._chat(
                "persist-first-prompt" if first else "continue",
                conversation_id="fixture",
                on_stream=None,
                on_progress=None,
                execution_mode="execute",
            )
            if reply.content != "offline-fixture-reply":
                raise RuntimeError("Unexpected offline provider reply")
            if not first and not all(
                marker in provider.transcript
                for marker in ("persist-first-prompt", "offline-fixture-reply")
            ):
                raise RuntimeError("Packaged runtime lost conversation history")
        finally:
            await runtime._shutdown_loop()
            runtime.approvals.cancel_all()
            recorder = RunRecorder.active_for(runtime.db)
            if recorder is not None:
                recorder.shutdown()
            runtime.db.close()
            runtime.collaboration.close()
            runtime._profile_owner.close()


async def offline_turns():
    # Windows asyncio creates its loopback socket pair before entering this task.
    with patch.object(socket.socket, "connect", side_effect=RuntimeError("Offline test")):
        await asyncio.wait_for(exercise(), timeout=75)


if __name__ == "__main__":
    core = Path(sys.prefix).resolve().parent
    if not sys.flags.isolated or not (core / "nanobot-candidate.txt").is_file():
        raise SystemExit("Use the packaged Python with -I -B")
    sys.path.insert(0, str(core))
    with TemporaryDirectory() as directory:
        home = Path(directory).resolve() / "core"
        home.mkdir()
        env = {
            k: os.environ[k]
            for k in ("PATH", "SYSTEMROOT", "WINDIR")
            if k in os.environ
        }
        for key in (
            "HOME",
            "USERPROFILE",
            "COLLIE_HOME",
            "COLLIE_OAUTH_ROOT",
            "APPDATA",
            "LOCALAPPDATA",
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
        ):
            env[key] = str(home)
        env.update(COLLIE_PREVIEW_ROOT=str(home.parent), COLLIE_ACCOUNT_ID="fixture")
        with patch.dict(os.environ, env, clear=True):
            asyncio.run(offline_turns())
    print("Packaged offline chat and history reload passed")
