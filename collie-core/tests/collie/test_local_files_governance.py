"""Exercise the upstream runner, real Files tool and SQLite-backed approvals together."""

from pathlib import Path

import pytest
from nanobot.providers.base import LLMProvider, LLMResponse, ToolCallRequest

from collie_core.db import CollieDB
from collie_core.engine.file_access import live_local_file_scope, set_live_local_file_scope
from collie_core.engine.metadata import upstream_active
from collie_core.runtime import CollieRuntime

pytestmark = pytest.mark.skipif(not upstream_active(), reason="requires upstream wheel")


class FileProvider(LLMProvider):
    def __init__(self):
        super().__init__(provider_name="offline")
        self.calls = []
        self.outputs = []

    def get_default_model(self):
        return "file-fixture"

    async def chat(self, messages, tools=None, **kwargs):
        if self.calls:
            return LLMResponse(
                content=None, tool_calls=[self.calls.pop(0)], finish_reason="tool_calls"
            )
        self.outputs.append([m["content"] for m in messages if m["role"] == "tool"][-1])
        return LLMResponse(content="done")


@pytest.mark.asyncio
async def test_governed_local_files_roundtrip_and_revocation(tmp_path: Path, monkeypatch):
    for variable in ("HOME", "USERPROFILE", "COLLIE_HOME"):
        monkeypatch.setenv(variable, str(tmp_path))
    project = tmp_path / "project"
    chosen = tmp_path / "chosen"
    project.mkdir()
    chosen.mkdir()
    original = chosen / "memo.md"
    other = project / "memo.md"
    original.write_text("granted content", encoding="utf-8")
    other.write_text("ungranted content", encoding="utf-8")
    db = CollieDB(tmp_path / "collie.db")
    provider = FileProvider()
    runtime = CollieRuntime(db=db, port=0)
    monkeypatch.setattr(runtime, "_provider_override", lambda: provider)
    approvals = []

    async def broadcast(event):
        if event["type"] == "approval_requested":
            approval = event["approval"]
            approvals.append(approval)
            if len(approvals) == 1:
                # The user selected the project while a relative overwrite awaited approval.
                set_live_local_file_scope("files", (project,), False)
            await runtime.approvals.resolve(approval["id"], "allow_once")

    runtime.approvals.broadcaster = broadcast

    async def run(*, scope=None, **args):
        call_id = f"file-{len(provider.outputs)}"
        provider.calls.append(ToolCallRequest(call_id, "local_files", args))
        result = await runtime._chat(
            "Use the requested file tool",
            conversation_id="files",
            on_stream=None,
            on_progress=None,
            execution_mode="execute",
            project_path=str(project),
            file_access_scope=scope or {"mode": "chosen_folders", "roots": [str(chosen)]},
        )
        assert result.content == "done"
        assert live_local_file_scope("files") is None

    try:
        status = await runtime._configure()
        assert status["configured"], status
        await run(operation="read", path="memo.md")
        assert "granted content" in provider.outputs[-1]
        await run(operation="read", path=str(other))
        assert "ungranted content" not in provider.outputs[-1]
        assert not approvals

        await run(operation="overwrite", path="memo.md", content="stale authorization")
        assert len(approvals) == 1
        assert approvals[0]["resource"] == str(original.resolve())
        assert original.read_text(encoding="utf-8") == "granted content"
        assert other.read_text(encoding="utf-8") == "ungranted content"

        await run(operation="overwrite", path="memo.md", content="approved")
        assert len(approvals) == 2
        assert original.read_text(encoding="utf-8") == "approved"
        assert other.read_text(encoding="utf-8") == "ungranted content"
        assert not db.list_pending_approvals()

        # A session may remember the earlier answer, but must not retain access
        # to a file whose contents have changed since the broader grant.
        await run(scope={"mode": "full_file_access"}, operation="read", path=str(other))
        assert "ungranted content" in provider.outputs[-1]
        other.write_text("private after restart", encoding="utf-8")
        status = await runtime._configure()
        assert status["configured"], status
        key = runtime._desktop_session_key("files")
        session = await runtime.loop.sessions.state.read(key)
        assert session is not None
        assert "full_file_access" not in str(session.metadata)
        await run(operation="read", path=str(other))
        assert "private after restart" not in provider.outputs[-1]
        assert len(approvals) == 2
    finally:
        await runtime._shutdown_loop()
        db.close()
