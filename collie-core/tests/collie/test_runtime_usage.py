"""Chat usage belongs to a single direct turn, even on a shared engine."""

import asyncio
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock, call

from nanobot.agent.hook import AgentRunHookContext

from collie_core.runtime import CollieRuntime


async def test_chat_usage_isolated_across_overlapping_turns_and_continuations():
    runtime = CollieRuntime.__new__(CollieRuntime)
    runtime.db = Mock()
    runtime.db.get_setting.return_value = None
    runtime.db.default_provider.return_value = {"id": "collie-managed"}
    runtime._conversation_target = lambda cid: (f"collie:{cid}", "collie", cid)
    started = asyncio.Event()
    resume = asyncio.Event()

    async def process_direct(content, *, hooks, chat_id, **kwargs):
        async def finish_run(**usage):
            for hook in hooks:
                await hook.after_run(AgentRunHookContext(messages=[], usage=usage))

        if chat_id == "first":
            await finish_run(total_tokens=10, provider_tokens=10)
            started.set()
            await resume.wait()
            # One continuation includes both reported and estimated calls.
            await finish_run(total_tokens=20, provider_tokens=12, estimated_tokens=8)
        elif chat_id == "second":
            await finish_run(total_tokens=30, provider_tokens=30)
        elif chat_id == "estimated":
            await finish_run(total_tokens=15, estimated_tokens=15)
        return "done"

    runtime.loop = SimpleNamespace(process_direct=process_direct, _last_usage={"total_tokens": 99})

    async def send(cid):
        return await runtime._chat(
            "private content", conversation_id=cid, on_stream=None, on_progress=None
        )

    first = asyncio.create_task(send("first"))
    await asyncio.wait_for(started.wait(), 5)
    runtime.db.default_provider.return_value = {"id": "custom"}
    await send("second")
    resume.set()
    await first
    await send("estimated")
    await send("no-run")
    assert runtime.db.record_usage.call_args_list == [
        call("custom", messages=1, tokens=30, incomplete=False),
        call("collie-managed", messages=1, tokens=22, incomplete=True),
        call("custom", messages=1, tokens=None, incomplete=True),
        call("custom", messages=1, tokens=None, incomplete=False),
    ]

    runtime.db.default_provider.return_value = None
    assert await send("second") == "done"
    assert runtime.db.record_usage.call_count == 4

    # A provider removed mid-turn must not break delivery or be recreated.
    runtime.db.default_provider.return_value = {"id": "removed"}
    runtime.db.record_usage.side_effect = sqlite3.IntegrityError()
    assert await send("second") == "done"
    assert runtime.db.record_usage.call_count == 5
