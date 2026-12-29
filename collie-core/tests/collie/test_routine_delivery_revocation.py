"""Recheck the original audience after a routine has awaited its model."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from collie_core.collaboration import CollaborationStore
from collie_core.db import CollieDB
from collie_core.runtime import CollieRuntime


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["revoke", "redirect", "revision", "creator", "disable", "delete", "unchanged"]
)
async def test_running_routine_rechecks_shared_delivery(tmp_path, monkeypatch, change):
    runtime = object.__new__(CollieRuntime)
    runtime.loop = object()
    runtime.ipc = SimpleNamespace(broadcast=AsyncMock())
    runtime.messengers = SimpleNamespace(channels={}, automation_targets=lambda: [])
    runtime.collaboration = CollaborationStore(tmp_path / "collaboration.db")
    runtime.collaboration.bind_account("creator")
    started = asyncio.Event()
    resume = asyncio.Event()

    async def model(*args, **kwargs):
        started.set()
        await resume.wait()
        return SimpleNamespace(content="synthetic result")

    monkeypatch.setattr("collie_core.runtime.desktop_turn", model)
    try:
        with CollieDB(tmp_path / "collie.db") as db:
            runtime.db = db
            rid = "synthetic"
            db.add_automation(
                "Reminder", automation_id=rid, action_config={"prompt": "synthetic prompt"}
            )
            original = {
                "creator_account_id": "creator",
                "session_id": "first",
                "audience_revision": 1,
            }
            routine = db.set_routine_shared_delivery(rid, original)
            task = asyncio.create_task(runtime._run_automation(routine))
            await asyncio.wait_for(started.wait(), timeout=5)
            if change == "revoke":
                db.set_routine_shared_delivery(rid, None)
            elif change == "redirect":
                db.set_routine_shared_delivery(rid, original | {"session_id": "other"})
            elif change == "revision":
                db.set_routine_shared_delivery(rid, original | {"audience_revision": 2})
            elif change == "creator":
                db.set_routine_shared_delivery(rid, original | {"creator_account_id": "other"})
            elif change == "disable":
                db.toggle_automation(rid, False)
            elif change == "delete":
                db.delete_automation(rid)
            resume.set()
            await task
            await asyncio.sleep(0)
            cid = db.get_setting("automations.synthetic.conversation_id")
            assert [m["content"] for m in db.get_messages(cid)] == ["synthetic result"]
            pending = runtime.collaboration.pending()
            notices = [
                call.args[0]
                for call in runtime.ipc.broadcast.await_args_list
                if call.args[0]["type"] == "collaboration_outbox_pending"
            ]
            saved = db.get_automation(rid)
            if change == "unchanged":
                assert len(pending) == len(notices) == 1
                assert pending[0]["session_id"] == "first"
                assert pending[0]["audience_revision"] == 1
                assert saved["shared_delivery_event_id"] == pending[0]["event_id"]
            else:
                assert not pending
                assert not notices
                assert not saved or not saved["shared_delivery_event_id"]
            runtime.collaboration.bind_account("other")
            assert not runtime.collaboration.pending()
    finally:
        runtime.collaboration.close()
