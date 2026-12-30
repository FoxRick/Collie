"""Offline release proof for the desktop scheduler and authenticated profile."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from collie_core.engine.metadata import upstream_active
from collie_core.memory.dream import dismiss_dream_proposal, get_dream_pending

from .test_engine_profile_runtime import desktop


@pytest.mark.skipif(not upstream_active(), reason="requires the reviewed upstream wheel")
@pytest.mark.asyncio
async def test_scheduled_turn_and_maintenance_survive_profile_restart(tmp_path, monkeypatch):
    home = tmp_path / "core"
    home.mkdir()
    monkeypatch.setenv("COLLIE_PREVIEW_ROOT", str(tmp_path))
    monkeypatch.setenv("COLLIE_ELECTRON_USER_DATA", str(tmp_path / "electron"))
    monkeypatch.setenv("COLLIE_ACCOUNT_ID", "synthetic-account")
    monkeypatch.setenv("COLLIE_DEVICE_ID", "synthetic-device")
    for name in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "COLLIE_HOME",
        "COLLIE_OAUTH_ROOT",
    ):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setattr("socket.socket.connect", Mock(side_effect=RuntimeError("offline")))

    async with desktop(monkeypatch) as (runtime, provider):
        db = runtime.db
        scheduler = runtime._scheduler
        owner_root = runtime._profile_owner.sessions_root
        db.create_conversation(conv_id="personal")
        store = runtime.loop.context.memory
        store.append_history("ignored marker", session_key="routine:synthetic")
        store.append_history("personal marker", session_key="collie:personal")
        due = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        db.add_automation(
            "Synthetic reminder",
            automation_id="synthetic",
            schedule="12:00",
            action_config={"prompt": "synthetic scheduled turn"},
            next_run_at=due,
        )
        db.toggle_automation("collie-memory-maintenance", True)
        db.update_automation("collie-memory-maintenance", next_run_at=due)
        await scheduler._tick()
        await asyncio.gather(*scheduler._run_tasks)
        for job in ("synthetic", "collie-memory-maintenance"):
            assert [r["status"] for r in db.list_runs(routine_id=job)] == ["completed"]
        cid = db.get_setting("automations.synthetic.conversation_id")
        assert cid and db.get_conversation(cid)
        assert len(provider.prompts) == 2
        assert any("personal marker" in p for p in provider.prompts)
        assert not any("ignored marker" in p for p in provider.prompts)
        assert {r["key"] for r in await runtime._session_manager.state.list_sessions()} == {
            f"collie:{cid}"
        }
        # Simulate a crash immediately after claiming another occurrence.
        # Its due time is already advanced and must not be replayed.
        db.add_automation(
            "Interrupted",
            automation_id="interrupted",
            schedule="12:00",
            action_config={"prompt": "do not replay"},
        )
        following = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        interrupted = db.claim_scheduled_run(
            "interrupted", scheduled_for=due, next_run_at=following, plan_id=None, plan_version=None
        )
        assert interrupted
        skill = runtime.workspace / "skills/synthetic-review/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(
            "---\nname: synthetic-review\ndescription: Synthetic test\n---\nReview",
            encoding="utf-8",
        )
        detail = runtime.skills.detail("synthetic-review")
        runtime.skills.turn_hook(None)  # Simulate shutdown before the turn finishes.
        assert runtime.skills.change(
            action="disable", name="synthetic-review", revision=detail["revision"]
        )["pending"]

    async with desktop(monkeypatch) as (runtime, provider):
        assert runtime._profile_owner.sessions_root == owner_root
        assert await runtime._session_manager.state.read(f"collie:{cid}") is not None
        await runtime._scheduler._tick()
        await asyncio.gather(*runtime._scheduler._run_tasks)
        assert runtime.db.get_setting("automations.synthetic.conversation_id") == cid
        assert len(runtime.db.get_messages(cid)) == 1
        assert runtime.db.get_run(interrupted["id"])["status"] == "interrupted"
        assert runtime.db.get_automation("interrupted")["next_run_at"] == following
        for job in ("synthetic", "collie-memory-maintenance"):
            assert len(runtime.db.list_runs(routine_id=job)) == 1
        assert get_dream_pending(workspace=runtime.workspace)["pending"]
        dismiss_dream_proposal(workspace=runtime.workspace)
        assert (await runtime._run_dream_manual())["reason"] == "no_new_history"
        assert not provider.prompts
        assert not runtime.skills.detail("synthetic-review")["enabled"]
        assert runtime.loop.context.skills.load_skill("synthetic-review") is None
