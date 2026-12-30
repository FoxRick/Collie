"""Conversation and message storage.

Split out of :mod:`collie_core.db` so that one storage domain lives in one
module. The methods are mixed into :class:`collie_core.db.CollieDB`, which stays
the single public interface for storage, so call sites keep using
``db.<method>``. They depend only on the ``CollieDB`` plumbing (``_write``,
``_write_immediate``, ``_row``, ``_rows``, ``_local_today``) and never on another
domain.

Tables owned here: conversations, messages, conversation_branches and branch_request_tombstones.

Known reach outside this domain: ``delete_conversation`` cascades into plans,
runs, run_steps, plan_change_requests, task_checklists, task_checklist_steps,
conversation_review_gates and approval_requests. That cascade is declared in
``tests/collie/test_db_domain_split.py`` and is why the run/plan split will have
to touch this module too.
"""

from __future__ import annotations

import json
from contextlib import suppress
from typing import Any
from uuid import UUID

from collie_core.db_primitives import new_id, utc_now

UNAVAILABLE = "That reply is unavailable. Check Recents for existing copies."
TOO_LARGE = "This chat is too long to copy. Choose an earlier reply."


def _personal(conn, cid):
    from collie_core.cross_session import personal_record

    if not cid or cid.startswith("handoff-"):
        return None
    row = conn.execute(
        "SELECT * FROM conversations WHERE id=? AND desktop_origin=1 AND archived=0",
        (cid,),
    ).fetchone()
    if not row:
        return None
    private = None
    for key, raw in conn.execute(
        "SELECT key,value FROM settings WHERE key IN (?,?) OR key LIKE 'messengers.%.conversation_id'",
        (f"cross_session.private.{cid}", f"cross_session.child.{cid}"),
    ):
        try:
            value = json.loads(raw)
        except (ValueError, TypeError):
            value = raw
        if key.startswith("cross_session.private."):
            private = value
        elif (key.startswith("messengers.") and value == cid) or (
            key.startswith("cross_session.child.") and value not in (False, None, "false")
        ):
            return None
    return dict(row) if personal_record(dict(row), private) else None


def _anchor(conn, cid, mid):
    row = conn.execute(
        "SELECT created_at,rowid,CASE WHEN length(CAST(content AS BLOB))<=1048576 THEN content ELSE 1 END FROM messages "
        "WHERE conversation_id=? AND id=? AND role='assistant' AND card_type IS NULL AND card_data IS NULL",
        (cid, mid),
    ).fetchone()
    if row and row[2] == 1:
        raise ValueError(TOO_LARGE)
    if not row or not row[0] or not (row[2] or "").strip():
        raise ValueError(UNAVAILABLE)
    return row[:2]


class ConversationsDomain:
    """Conversation and message storage. Mixed into :class:`CollieDB` by composition, never a
    domain to domain call."""

    def create_conversation(
        self,
        title: str = "New chat",
        conv_id: str | None = None,
        project_path: str | None = None,
        *,
        desktop_origin: bool = False,
    ) -> dict[str, Any]:
        cid = conv_id or new_id()
        now = utc_now()
        with self._write() as conn:
            conn.execute(
                "INSERT INTO conversations "
                "(id, title, created_at, updated_at, project_path, desktop_origin) VALUES (?, ?, ?, ?, ?, ?)",
                (cid, title, now, now, project_path, desktop_origin),
            )
        return {
            "id": cid,
            "title": title,
            "created_at": now,
            "updated_at": now,
            "archived": 0,
            "project_path": project_path,
        }

    def branch_conversation(self, source: str, anchor: str, request: str) -> dict:
        try:
            uid = UUID(request)
        except (ValueError, TypeError, AttributeError):
            raise ValueError(UNAVAILABLE) from None
        if str(uid) != request or uid.version != 4:
            raise ValueError(UNAVAILABLE)
        with self._write_immediate() as conn:
            parent = _personal(conn, source)
            if (
                not parent
                or conn.execute(
                    "SELECT 1 FROM branch_request_tombstones WHERE request_id=?", (request,)
                ).fetchone()
            ):
                raise ValueError(UNAVAILABLE)
            cutoff = _anchor(conn, source, anchor)
            self.branch_history(source)  # Never propagate a damaged prefix.
            existing = conn.execute(
                "SELECT * FROM conversation_branches WHERE request_id=?", (request,)
            ).fetchone()
            if existing:
                child = _personal(conn, existing["child_id"])
                if not child or existing["parent_id"] != source or existing["anchor_id"] != anchor:
                    raise ValueError(UNAVAILABLE)
                return dict(
                    conversation=child,
                    copied_count=existing["copied_count"],
                    omitted_count=existing["omitted_count"],
                )
            if conn.execute(
                "SELECT 1 FROM approval_requests WHERE conversation_id=? AND status='pending' "
                "UNION ALL SELECT 1 FROM runs WHERE conversation_id=? AND status IN ('running','queued','waiting','waiting_approval') "
                "UNION ALL SELECT 1 FROM task_checklists WHERE conversation_id=? AND status='active'",
                (source, source, source),
            ).fetchone():
                raise ValueError("Finish the current work and approvals first.")
            cid, now = new_id(), utc_now()
            title = ("Branch of " + (parent["title"] or "New chat").removeprefix("Branch of "))[
                :120
            ]
            mode = "plan" if parent["execution_mode"] == "plan" else "execute"
            conn.execute(
                "INSERT INTO conversations(id,title,created_at,updated_at,execution_mode,desktop_origin) VALUES(?,?,?,?,?,1)",
                (cid, title, now, now, mode),
            )
            copied = omitted = size = 0
            rows = conn.execute(
                "SELECT role,created_at,card_type IS NOT NULL OR card_data IS NOT NULL, "
                "CASE WHEN json_valid(attachments) THEN json_array_length(attachments) ELSE attachments IS NOT NULL END, "
                "length(CAST(content AS BLOB)),CASE WHEN length(CAST(content AS BLOB))<=1048576 THEN content ELSE 1 END FROM messages "
                "WHERE conversation_id=? AND (created_at,rowid)<= (?,?) ORDER BY created_at,rowid LIMIT 501",
                (source, *cutoff),
            )
            for index, (role, stamp, card, files, length, content) in enumerate(rows):
                if index >= 500:
                    raise ValueError(TOO_LARGE)
                omitted += files or 0
                if card or role not in ("assistant", "user"):
                    omitted += 1
                    continue
                size += length or 0
                if size > 1048576:
                    raise ValueError(TOO_LARGE)
                if not (content or "").strip():
                    omitted += int(not files)
                    continue
                copied += 1
                conn.execute(
                    "INSERT INTO messages(id,conversation_id,role,content,created_at,copied_ordinal) VALUES(?,?,?,?,?,?)",
                    (new_id(), cid, role, content, stamp, copied),
                )
            conn.execute(
                "INSERT INTO conversation_branches(child_id,parent_id,anchor_id,copied_count,omitted_count,request_id) VALUES(?,?,?,?,?,?)",
                (cid, source, anchor, copied, omitted, request),
            )
            return dict(
                conversation=_personal(conn, cid), copied_count=copied, omitted_count=omitted
            )

    def branch_history(self, cid: str) -> list[dict] | None:
        with self._lock:
            branch = self._row(
                "SELECT copied_count FROM conversation_branches WHERE child_id=?", (cid,)
            )
            rows = self._rows(
                "SELECT role,content,copied_ordinal FROM messages WHERE conversation_id=? "
                "AND copied_ordinal IS NOT NULL ORDER BY copied_ordinal",
                (cid,),
            )
            if not branch and not rows:
                return None
            if (
                not branch
                or len(rows) != branch["copied_count"]
                or rows[-1]["role"] != "assistant"
                or any(
                    r["copied_ordinal"] != i
                    or r["role"] not in ("user", "assistant")
                    or not r["content"].strip()
                    for i, r in enumerate(rows, 1)
                )
            ):
                raise ValueError(
                    "I can't verify the copied history. Choose another starting point."
                )
            return rows

    def desktop_conversations(self, include_archived=False):
        with self._lock:
            rows = self.list_conversations(include_archived)
            visible = {r["id"]: r for r in rows}
            for b in self._rows(
                "SELECT child_id,parent_id,anchor_id,copied_count,omitted_count FROM conversation_branches"
            ):
                child = visible.get(b["child_id"])
                if not child:
                    continue
                info = child["branch"] = dict(
                    copied_count=b["copied_count"], omitted_count=b["omitted_count"]
                )
                parent = visible.get(b["parent_id"])
                if (
                    parent
                    and _personal(self._conn, parent["id"])
                    and _personal(self._conn, child["id"])
                ):
                    with suppress(ValueError):
                        _anchor(self._conn, parent["id"], b["anchor_id"])
                        info.update(
                            parent_id=parent["id"],
                            anchor_id=b["anchor_id"],
                            parent_title=parent["title"],
                        )
            return rows

    def can_branch(self, cid):
        with self._lock:
            return bool(_personal(self._conn, cid))

    def get_conversation(self, conv_id: str) -> dict[str, Any] | None:
        return self._row("SELECT * FROM conversations WHERE id = ?", (conv_id,))

    def set_conversation_mode(self, conv_id: str, mode: str) -> None:
        if mode not in {"plan", "execute"}:
            raise ValueError("execution mode must be 'plan' or 'execute'")
        with self._write() as conn:
            conn.execute(
                "UPDATE conversations SET execution_mode = ?, updated_at = ? WHERE id = ?",
                (mode, utc_now(), conv_id),
            )

    def set_conversation_project(self, conv_id: str, project_path: str | None) -> None:
        with self._write() as conn:
            conn.execute(
                "UPDATE conversations SET project_path = ?, updated_at = ? WHERE id = ?",
                (project_path, utc_now(), conv_id),
            )

    def list_conversations(self, include_archived: bool = False) -> list[dict[str, Any]]:
        if include_archived:
            return self._rows("SELECT * FROM conversations ORDER BY updated_at DESC")
        return self._rows("SELECT * FROM conversations WHERE archived = 0 ORDER BY updated_at DESC")

    def rename_conversation(self, conv_id: str, title: str) -> None:
        with self._write() as conn:
            conn.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                (title, utc_now(), conv_id),
            )

    def delete_conversation(self, conv_id: str) -> None:
        with self._write() as conn:
            conn.execute(
                "UPDATE conversation_branches SET parent_id=NULL, anchor_id=NULL WHERE parent_id=?",
                (conv_id,),
            )
            conn.execute(
                "INSERT INTO branch_request_tombstones SELECT request_id FROM conversation_branches WHERE child_id=?",
                (conv_id,),
            )
            conn.execute("DELETE FROM conversation_branches WHERE child_id=?", (conv_id,))
            # Children first (messages has an FK to conversations; run_steps
            # cascades from runs, approval_requests is orphaned otherwise).
            conn.execute(
                "DELETE FROM task_checklist_steps WHERE checklist_id IN "
                "(SELECT id FROM task_checklists WHERE conversation_id = ?)",
                (conv_id,),
            )
            conn.execute("DELETE FROM task_checklists WHERE conversation_id = ?", (conv_id,))
            conn.execute(
                "DELETE FROM conversation_review_gates WHERE conversation_id = ?", (conv_id,)
            )
            conn.execute("DELETE FROM plan_change_requests WHERE conversation_id = ?", (conv_id,))
            conn.execute(
                "DELETE FROM run_steps WHERE run_id IN "
                "(SELECT id FROM runs WHERE conversation_id = ?)",
                (conv_id,),
            )
            conn.execute("DELETE FROM runs WHERE conversation_id = ?", (conv_id,))
            conn.execute("DELETE FROM plans WHERE conversation_id = ?", (conv_id,))
            conn.execute("DELETE FROM approval_requests WHERE conversation_id = ?", (conv_id,))
            conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conv_id,))
            conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))

    def add_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        *,
        tool_calls: Any = None,
        tool_results: Any = None,
        card_type: str | None = None,
        card_data: Any = None,
        task_state: dict[str, Any] | None = None,
        attachments: Any = None,
        token_count: int | None = None,
        msg_id: str | None = None,
    ) -> dict[str, Any]:
        mid = msg_id or new_id()
        now = utc_now()
        with self._write() as conn:
            conn.execute(
                "INSERT INTO messages (id, conversation_id, role, content, tool_calls, "
                "tool_results, card_type, card_data, task_state, attachments, token_count, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    mid,
                    conversation_id,
                    role,
                    content,
                    json.dumps(tool_calls) if tool_calls is not None else None,
                    json.dumps(tool_results) if tool_results is not None else None,
                    card_type,
                    json.dumps(card_data) if card_data is not None else None,
                    json.dumps(task_state) if task_state is not None else None,
                    json.dumps(attachments) if attachments is not None else None,
                    token_count,
                    now,
                ),
            )
            conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (now, conversation_id),
            )
        return {
            "id": mid,
            "conversation_id": conversation_id,
            "role": role,
            "content": content,
            "card_type": card_type,
            "card_data": card_data,
            "task_state": task_state,
            "attachments": attachments,
            "created_at": now,
        }

    def get_messages(
        self, conversation_id: str, limit: int | None = None, *, include_copied: bool = True
    ) -> list[dict[str, Any]]:
        where = " WHERE conversation_id = ?"
        if not include_copied:
            where += " AND copied_ordinal IS NULL"
        sql = "SELECT * FROM messages" + where + " ORDER BY created_at, rowid"
        params: tuple = (conversation_id,)
        if limit is not None:
            if limit <= 0:
                return []
            count = self._row(
                "SELECT COUNT(*) AS n FROM messages" + where,
                (conversation_id,),
            )
            offset = max(0, int(count["n"]) - limit)
            sql += " LIMIT ? OFFSET ?"
            params = (conversation_id, limit, offset)
        rows = self._rows(sql, params)
        for r in rows:
            for field in ("tool_calls", "tool_results", "card_data", "task_state", "attachments"):
                if r.get(field):
                    with suppress(TypeError, ValueError):
                        r[field] = json.loads(r[field])
        return rows

    def all_messages_with_attachments(self) -> list[dict[str, Any]]:
        """Every message that references stored media, with attachments parsed."""
        rows = self._rows(
            "SELECT conversation_id, attachments FROM messages WHERE attachments IS NOT NULL"
        )
        for row in rows:
            if row.get("attachments"):
                try:
                    row["attachments"] = json.loads(row["attachments"])
                except (TypeError, ValueError):
                    row["attachments"] = []
        return rows

    def search_messages(self, query: str, limit: int = 50) -> list[dict[str, Any]]:
        like = f"%{query}%"
        return self._rows(
            "SELECT m.*, c.title AS conversation_title FROM messages m "
            "JOIN conversations c ON c.id = m.conversation_id "
            "WHERE m.copied_ordinal IS NULL AND m.content LIKE ? ORDER BY m.created_at DESC LIMIT ?",
            (like, limit),
        )
