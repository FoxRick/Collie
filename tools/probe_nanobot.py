"""Exercise a separately installed upstream wheel. Run with python -I in a fresh venv."""

import asyncio
import json
import os
import runpy
import sys
from contextlib import chdir
from importlib import import_module
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def report_legacy_imports():
    """List remaining porting work without making legacy APIs a release requirement."""
    baseline = Path(__file__).with_name("engine_boundary.txt")
    symbols = {
        row.split(" -> ")[1]
        for row in baseline.read_text(encoding="utf-8").splitlines()
        if row.startswith("collie_core/")
    }
    missing = []
    for symbol in sorted(symbols):
        module, _, name = symbol.rpartition(".")
        try:
            if not hasattr(import_module(module), name):
                import_module(symbol)
        except ImportError as error:
            missing.append((symbol, error.name))
    print(
        f"Unresolved legacy references: {len(missing)} of {len(symbols)} unique names"
    )
    for symbol, cause in missing:
        print(f"  {symbol} (missing import: {cause})")


async def exercise(root):
    import nanobot
    from nanobot.agent.tools.base import Tool
    from nanobot.providers.base import LLMProvider, LLMResponse, ToolCallRequest

    dist = distribution("nanobot-ai")
    pin = Path(__file__).with_name("nanobot-candidate.txt").read_text(encoding="utf-8")
    require(f"nanobot-ai=={dist.version} " in pin, "Unexpected nanobot release")
    require(
        Path(nanobot.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
        and Path(nanobot.__file__).samefile(dist.locate_file("nanobot/__init__.py")),
        "Expected the upstream wheel inside the isolated environment",
    )
    # Load only this adapter. Adding collie-core to sys.path shadows the wheel.
    adapter = (
        Path(__file__).resolve().parents[1]
        / "collie-core/collie_core/engine/upstream.py"
    )
    build = runpy.run_path(str(adapter))["build_candidate_loop"]
    report_legacy_imports()
    calls = []
    prompts = []

    class Marker(Tool):
        name = "collie_probe"
        description = "Return a fixed synthetic value"

        @property
        def parameters(self):
            return {"type": "object", "properties": {}}

        async def execute(self, **kwargs):
            calls.append(self.name)
            return "synthetic-result-79"

    class OfflineProvider(LLMProvider):
        def get_default_model(self):
            return "offline-test"

        async def chat(self, messages, tools=None, **kwargs):
            prompts.append(json.dumps(messages))
            if len(prompts) == 1:
                return LLMResponse(
                    content=None,
                    tool_calls=[ToolCallRequest("call-1", Marker.name, {})],
                    finish_reason="tool_calls",
                )
            return LLMResponse(content=f"synthetic-reply-{len(prompts)}")

    for i in (1, 2):
        # Rebuild the whole loop so the second turn must read durable history.
        marker = Marker()
        loop = await build(root, OfflineProvider(provider_name="offline"), (marker,))
        try:
            loop.tools.register(Marker())
            require(
                loop.tools.get(Marker.name) is marker, "Tool replaced during discovery"
            )
            require(loop.tools.tool_names == [Marker.name], "Unexpected enabled tool")
            reply = await loop.process_direct(
                f"synthetic-request-{i}", session_key="desktop:probe", channel="desktop"
            )
            require(
                reply and reply.content == f"synthetic-reply-{i + 1}",
                "Wrong turn result",
            )
        finally:
            await loop.aclose()
    require(calls == [Marker.name], "Wrong tool execution count")
    require("synthetic-result-79" in prompts[1], "Missing tool result")
    require(
        "synthetic-request-1" in prompts[2] and "synthetic-reply-2" in prompts[2],
        "Missing history after restarting the loop",
    )
    require(list(root.rglob("sessions.sqlite3")), "Missing local SQLite session store")
    print(
        f"nanobot-ai {dist.version} passed two offline turns, tool execution and SQLite reload"
    )


async def offline(root):
    # Windows asyncio sets up a loopback socket pair during loop construction.
    with patch("socket.socket.connect", side_effect=RuntimeError("Offline probe")):
        await asyncio.wait_for(exercise(root), timeout=60)


def main():
    require(
        sys.flags.isolated and sys.prefix != sys.base_prefix,
        "Use a dedicated venv and python -I",
    )
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        env = {
            k: os.environ[k]
            for k in ("PATH", "SYSTEMROOT", "WINDIR")
            if k in os.environ
        }
        for key in (
            "HOME",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "TEMP",
            "TMP",
            "TMPDIR",
        ):
            env[key] = str(root)
        with patch.dict(os.environ, env, clear=True), chdir(root):
            asyncio.run(offline(root))


if __name__ == "__main__":
    main()
