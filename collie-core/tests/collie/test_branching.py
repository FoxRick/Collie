import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from collie_core.db import CollieDB
from collie_core.engine.branching import evidence_message
from collie_core.ipc.server import CollieIPCServer
from collie_core.permissions.broker import ApprovalBroker
from collie_core.permissions.evaluator import PermissionEvaluator
from collie_core.permissions.store import PermissionStore


@pytest.fixture
def source(tmp_path):
    db = CollieDB(tmp_path / "branch.db")
    cid = db.create_conversation("Trips", desktop_origin=True, project_path="private")["id"]
    db.set_conversation_mode(cid, "plan")
    db.add_message(cid, "user", "caption", attachments=[{"name": "private"}])
    db.add_message(cid, "assistant", "skip", card_type="shopping_list", card_data={"private": True})
    mid = db.add_message(cid, "assistant", "Stopped.", tool_calls=[{"secret": 1}], token_count=20)[
        "id"
    ]
    db.add_message(cid, "user", "later")
    with db._write() as conn:
        conn.execute("UPDATE messages SET created_at='2020'")
    yield db, cid, mid
    db.close()


def test_copy_and_replay(source):
    db, cid, mid = source
    before = db.get_conversation(cid), db.get_messages(cid)
    rid = str(uuid4())
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(lambda _: db.branch_conversation(cid, mid, rid), range(2))
    assert a == b and a["omitted_count"] == 2
    child = a["conversation"]
    assert child["execution_mode"] == "plan" and not child["project_path"]
    rows = db.get_messages(child["id"])
    assert [m["content"] for m in rows] == ["caption", "Stopped."]
    assert all(not m.get(k) for m in rows for k in ("tool_calls", "attachments", "token_count"))
    assert len(db.search_messages("caption")) == 1
    assert before == (db.get_conversation(cid), db.get_messages(cid))
    with pytest.raises(ValueError):
        db.branch_conversation(cid, rows[-1]["id"], str(uuid4()))
    nested = db.branch_conversation(child["id"], rows[-1]["id"], str(uuid4()))["conversation"]
    assert nested["title"] == "Branch of Trips"
    assert db.branch_conversation(cid, mid, str(uuid4())) != a
    db.set_setting(f"cross_session.private.{cid}", True)
    assert not db.can_branch(cid)
    assert all(not r.get("branch", {}).get("parent_id") == cid for r in db.desktop_conversations())
    db.set_setting(f"cross_session.private.{cid}", False)
    db.delete_conversation(child["id"])
    with pytest.raises(ValueError):
        db.branch_conversation(cid, mid, rid)
    assert len(db.branch_history(nested["id"])) == 2
    with db._write() as conn:
        conn.execute(
            "DELETE FROM messages WHERE conversation_id=? AND copied_ordinal=1", (nested["id"],)
        )
    with pytest.raises(ValueError):
        db.branch_history(nested["id"])
    assert not db._rows("PRAGMA foreign_key_check")


@pytest.mark.parametrize("table", ["messages", "conversation_branches", "conversations"])
def test_rollback(source, table):
    db, cid, mid = source
    db._conn.execute(
        f"CREATE TRIGGER fail BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT,'failed'); END"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.branch_conversation(cid, mid, str(uuid4()))
    assert len(db.list_conversations()) == 1


@pytest.mark.parametrize("count,size", [(501, 1), (1, 1048577)])
def test_limits(source, count, size):
    db, cid, mid = source
    for _ in range(count):
        mid = db.add_message(cid, "assistant", "x" * size)["id"]
    with pytest.raises(ValueError, match="earlier"):
        db.branch_conversation(cid, mid, str(uuid4()))
    assert len(db.list_conversations()) == 1


async def test_admission(source, monkeypatch):
    db, cid, mid = source
    server = CollieIPCServer(db)
    frame = dict(source_conversation_id=cid, through_message_id=mid, request_id=str(uuid4()))
    monkeypatch.delenv("COLLIE_BRANCHING", raising=False)
    with pytest.raises(ValueError):
        await server._cmd_branch_conversation(None, frame)
    monkeypatch.setenv("COLLIE_BRANCHING", "1")
    with pytest.raises(ValueError):
        await server._cmd_branch_conversation(None, dict(frame, origin="desktop"))
    server._deleting_conversations.add(cid)
    with pytest.raises(ValueError, match="Finish the current work"):
        await server._cmd_branch_conversation(None, frame)
    server._deleting_conversations.clear()
    server._clearing_data = True
    with pytest.raises(ValueError, match="clearing your data"):
        await server._cmd_branch_conversation(None, frame)
    server._clearing_data = False
    with pytest.raises(ValueError, match="requires approval"):
        await server._cmd_branch_conversation(None, frame)
    assert len(db.list_conversations()) == 1
    server.approval_broker = ApprovalBroker(
        db, PermissionEvaluator(PermissionStore(db), local_write_preset="deny")
    )
    with pytest.raises(ValueError):
        await server._cmd_branch_conversation(None, frame)
    assert not db.can_branch(db.create_conversation()["id"])
    db.set_setting("messengers.telegram.conversation_id", cid)
    assert not db.can_branch(cid)


async def test_rejected_branch_approval_never_copies(source, monkeypatch):
    db, cid, mid = source
    monkeypatch.setenv("COLLIE_BRANCHING", "1")
    ipc = CollieIPCServer(db)
    request = str(uuid4())

    async def reject(event):
        if event["type"] == "approval_requested":
            row = event["approval"]
            assert row["conversation_id"] == cid and row["tool_call_id"] == request
            assert json.loads(row["display_json"])["parameters"]["through_message_id"] == mid
            await ipc.approval_broker.resolve(row["id"], "reject")

    ipc.approval_broker = ApprovalBroker(db, PermissionEvaluator(PermissionStore(db)), reject)
    with pytest.raises(ValueError, match="rejected"):
        await ipc._cmd_branch_conversation(
            None,
            dict(
                source_conversation_id=cid,
                through_message_id=mid,
                request_id=request,
            ),
        )
    assert not db.list_pending_approvals()
    assert len(db.list_conversations()) == 1


def test_context_limit():
    rows = [dict(role="user", content="word " * 5000), dict(role="assistant", content="reply")]
    assert evidence_message(rows, 200)[1] == 1
    with pytest.raises(ValueError):
        evidence_message(rows, 1)


def test_approval_private_and_detached_replay(source):
    db, cid, mid = source
    rid = str(uuid4())
    child = db.branch_conversation(cid, mid, rid)["conversation"]["id"]
    db.create_approval_request(
        action="file.write", resource="sample", risk="local_write", display={}, conversation_id=cid
    )
    with pytest.raises(ValueError, match="approvals"):
        db.branch_conversation(cid, mid, str(uuid4()))
    assert db.branch_conversation(cid, mid, rid)["conversation"]["id"] == child
    db.set_setting(f"cross_session.private.{cid}", True)
    with pytest.raises(ValueError, match="unavailable"):
        db.branch_conversation(cid, mid, rid)
    db.delete_conversation(cid)
    with pytest.raises(ValueError, match="unavailable"):
        db.branch_conversation(cid, mid, rid)
    assert db.desktop_conversations()[0]["branch"] == {"copied_count": 2, "omitted_count": 2}
    assert db.branch_history(child)[-1]["content"] == "Stopped."
    db.clear_all()
    assert not db.list_conversations()


async def test_admission_holds_until_worker_commits(source, monkeypatch):
    import asyncio
    import threading

    db, cid, mid = source
    ipc = CollieIPCServer(db)
    monkeypatch.setenv("COLLIE_BRANCHING", "1")
    frame = dict(source_conversation_id=cid, through_message_id=mid, request_id=str(uuid4()))

    async def allow(event):
        if event["type"] == "approval_requested":
            await ipc.approval_broker.resolve(event["approval"]["id"], "allow_once")

    ipc.approval_broker = ApprovalBroker(db, PermissionEvaluator(PermissionStore(db)), allow)
    started, release = threading.Event(), threading.Event()
    copy = db.branch_conversation

    def delayed(*args):
        started.set()
        assert release.wait(5)
        return copy(*args)

    monkeypatch.setattr(db, "branch_conversation", delayed)
    task = asyncio.create_task(ipc._cmd_branch_conversation(None, frame))
    assert await asyncio.to_thread(started.wait, 3)
    try:
        for command in [ipc._cmd_chat, ipc._cmd_delete_conversation]:
            with pytest.raises(ValueError, match="Wait"):
                await command(None, {"conversation_id": cid})
    finally:
        release.set()
    result = await task
    assert await ipc._cmd_branch_conversation(None, frame) == result


async def test_branch_scope_requires_fresh_selection(source):
    import asyncio
    from unittest.mock import AsyncMock

    db, cid, mid = source
    child = db.branch_conversation(cid, mid, str(uuid4()))["conversation"]["id"]
    runner = AsyncMock(return_value=None)
    ipc = CollieIPCServer(db, chat_runner=runner)
    scope = {"mode": "full_file_access"}
    payload = {"conversation_id": child, "file_access_scope": scope, "content": "Follow up"}
    for expected in ({"mode": "selected_folder"}, scope):
        if expected == scope:
            await ipc._cmd_set_file_access_scope(None, payload)
        await ipc._cmd_chat(AsyncMock(), payload)
        await asyncio.gather(*ipc._chat_tasks.values())
        assert runner.await_args.kwargs["file_access_scope"] == expected
        assert runner.await_args.kwargs["project_path"] is None
    await ipc._cmd_set_file_access_scope(
        None, {**payload, "file_access_scope": {"mode": "selected_folder"}}
    )


def test_reject_card_foreign_and_archived(source):
    db, cid, mid = source
    card = db.get_messages(cid)[1]["id"]
    other = db.create_conversation(desktop_origin=True)["id"]
    rid = str(uuid4())
    for parent, anchor in ((cid, card), (other, mid)):
        with pytest.raises(ValueError, match="unavailable"):
            db.branch_conversation(parent, anchor, rid)
    with db._write() as conn:
        conn.execute("UPDATE conversations SET archived=1 WHERE id=?", (cid,))
    assert not db.can_branch(cid)
    with pytest.raises(ValueError, match="unavailable"):
        db.branch_conversation(cid, mid, rid)
