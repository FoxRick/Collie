"""Offline desktop core check. Run from the repo with collie-core/.venv/Scripts/python.exe -I -B tools/fast_e2e.py."""

import asyncio
import json
import os
import secrets
import socket
import sqlite3
import sys
import time
from contextlib import closing
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

import websockets
from aiohttp import web

HOST = "127.0.0.1"
PROMPT = "Hello from the offline test"
REPLY = "Hello from the fixture"
MODEL = "offline-model"
TIMEOUT = 45
CORE = Path(__file__).resolve().parents[1] / "collie-core"

# Install the guard before importing the desktop entry point, including on cold starts.
BOOT = """
import runpy, sys
ipc_port = int(sys.argv[-1])
def offline(event, args):
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event == "socket.connect" and isinstance(args[1], tuple):
        host = args[1][0]
        # Never reclaim another running core if the ephemeral port was reused.
        if args[1][1] == ipc_port:
            raise ConnectionRefusedError()
    else:
        return
    if host not in ("127.0.0.1", "::1", None):
        raise OSError("External network disabled in fast_e2e")
sys.addaudithook(offline)
sys.path.insert(0, sys.argv.pop(1))
runpy.run_module("collie_core.runtime", run_name="__main__")
"""


def environment(root, token):
    env = {
        k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR") if k in os.environ
    }
    for key in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "COLLIE_OAUTH_ROOT",
        "TMP",
        "TEMP",
        "TMPDIR",
    ):
        env[key] = str(root)
    return dict(
        env,
        COLLIE_HOME=str(root / "core"),
        COLLIE_PREVIEW_ROOT=str(root),
        COLLIE_ACCOUNT_ID="offline-fixture",
        COLLIE_IPC_TOKEN=token,
        NO_PROXY=HOST,
    )


async def completion(request):
    body = await request.json()
    # The core may also request an automatic title in the background.
    if not body.get("stream"):
        message = {"role": "assistant", "content": "Offline test"}
        return web.json_response(
            {
                "id": "chatcmpl-title",
                "object": "chat.completion",
                "model": MODEL,
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            }
        )
    if body["model"] != MODEL or not any(
        m["role"] == "user" and PROMPT in str(m["content"]) for m in body["messages"]
    ):
        raise web.HTTPBadRequest(reason="Expected the offline streaming prompt")

    def chunk(delta, finish=None):
        data = {
            "id": "chatcmpl-offline",
            "object": "chat.completion.chunk",
            "model": MODEL,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        return f"data: {json.dumps(data)}\n\n"

    stream = (
        chunk({"role": "assistant", "content": REPLY})
        + chunk({}, "stop")
        + "data: [DONE]\n\n"
    )
    return web.Response(text=stream, content_type="text/event-stream")


async def chat(ws, api_base, renderer=None):
    async def receive():
        frame = json.loads(await ws.recv())
        if frame["type"] == "error":
            raise RuntimeError(f"IPC failed during {frame.get('id', 'chat')}")
        return frame

    async def command(kind, **params):
        await ws.send(json.dumps({"type": kind, "id": kind, **params}))
        while True:
            frame = await receive()
            if frame["type"] == "ok" and frame.get("id") == kind:
                return frame.get("data")

    if (await receive())["type"] != "ready":
        raise RuntimeError("Missing ready frame")
    await command(
        "upsert_provider",
        provider_id="custom",
        name="custom",
        auth_type="api-key",
        api_base=api_base,
        model=MODEL,
        is_default=True,
    )
    await command("set_api_key", provider="custom", key="offline-placeholder")
    config = await command("configure")
    if not config["configured"] or config["model"] != MODEL:
        raise RuntimeError("Offline provider configuration failed")
    if renderer:
        await renderer()
        conversations = (await command("list_conversations"))["conversations"]
        if len(conversations) != 1:
            raise RuntimeError("Expected exactly one renderer conversation")
        return conversations[0]["id"]
    conversation = (await command("chat", content=PROMPT))["conversation_id"]
    deltas = []
    while True:
        frame = await receive()
        if frame["type"] == "delta":
            deltas.append(frame["text"])
        if frame["type"] == "message" and frame["message"]["role"] == "assistant":
            if frame["message"]["content"] != REPLY or "".join(deltas) != REPLY:
                raise RuntimeError("Unexpected streamed or final reply")
            return conversation


async def render(root, port, token):
    ui = CORE.parent / "collie-ui"
    process = await asyncio.create_subprocess_exec(
        sys.argv[2],
        "node_modules/vitest/vitest.mjs",
        "run",
        "--maxWorkers=1",
        "--no-cache",
        "scripts/offline-renderer.test.tsx",
        cwd=ui,
        env=dict(
            environment(root, token),
            NODE_OPTIONS=f'--require="{ui.as_posix()}/scripts/offline-network.cjs"',
            COLLIE_TEST_PORT=str(port),
            COLLIE_TEST_PROMPT=PROMPT,
            COLLIE_TEST_REPLY=REPLY,
        ),
    )
    try:
        if await process.wait():
            raise RuntimeError("Renderer chat failed")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def exercise(root, api_base, diagnostics):
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
    token = secrets.token_hex(32)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-B",
        "-c",
        BOOT,
        str(CORE),
        "--port",
        str(port),
        cwd=root,
        env=environment(root, token),
        stdout=asyncio.subprocess.PIPE,
        stderr=diagnostics,
    )
    try:
        async with asyncio.timeout(
            TIMEOUT * 2 if sys.argv[1:2] == ["--renderer"] else TIMEOUT
        ):
            while line := await process.stdout.readline():
                if line.startswith(b"COLLIE_READY "):
                    if json.loads(line.split(maxsplit=1)[1])["port"] != port:
                        raise RuntimeError("Unexpected core port")
                    break
            else:
                raise RuntimeError("Core exited before readiness")
            protocol = f"collie-{token}"
            async with websockets.connect(
                f"ws://{HOST}:{port}",
                subprotocols=[protocol],
                proxy=None,
                close_timeout=1,
            ) as ws:
                if ws.subprotocol != protocol:
                    raise RuntimeError("Missing IPC authentication")
                renderer = None
                if sys.argv[1:2] == ["--renderer"]:
                    renderer = partial(render, root, port, token)
                conversation = await chat(ws, api_base, renderer)
    finally:
        if process.returncode is None:
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 3)
        except TimeoutError:
            process.kill()
            await asyncio.wait_for(process.wait(), 3)

    database = root / "core" / "collie.db"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            "SELECT role, content FROM messages WHERE conversation_id=? ORDER BY rowid",
            (conversation,),
        ).fetchall()
        if rows != [("user", PROMPT), ("assistant", REPLY)]:
            raise RuntimeError("Expected the committed conversation after core exit")


async def main():
    app = web.Application()
    app.router.add_post("/v1/chat/completions", completion)
    runner = web.AppRunner(app, shutdown_timeout=1, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, HOST, 0).start()
        with TemporaryDirectory(prefix="collie-e2e-") as directory:
            root = Path(directory).resolve()
            api_base = f"http://{HOST}:{runner.addresses[0][1]}/v1"
            with (root / "core.log").open("w+b") as diagnostics:
                try:
                    await exercise(root, api_base, diagnostics)
                except Exception:
                    diagnostics.seek(0)
                    print(
                        diagnostics.read()[-4000:].decode(errors="replace"),
                        file=sys.stderr,
                    )
                    raise
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    started = time.perf_counter()
    asyncio.run(main())
    print(
        f"PASS offline core IPC, streaming chat and SQLite persistence ({time.perf_counter() - started:.2f}s)"
    )
