"""Positive authorization for personal maintenance evidence."""

from typing import Any

from collie_core.session_identity import desktop_session_key


def eligible_chat(db: Any, conversation_id: str | None, session_key: str | None) -> bool:
    if not conversation_id or conversation_id.startswith(("temp", "shared", "ghost:")):
        return False
    if session_key != desktop_session_key(conversation_id):
        return False
    row = db.get_conversation(conversation_id)
    return bool(
        row
        and row.get("audience", "personal") == "personal"
        and not any(row.get(k) for k in ("temporary", "is_temporary", "shared_session_id"))
        and db.get_setting(f"cross_session.private.{conversation_id}") not in (True, "true")
    )
