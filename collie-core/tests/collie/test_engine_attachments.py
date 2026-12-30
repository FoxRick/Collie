"""Desktop attachment policy must not drift with the upstream WebUI transport."""

import base64
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from collie_core.engine import attachments
from collie_core.engine.attachments import (
    DEFAULT_WEBUI_INGRESS_POLICY,
    AttachmentIngressLimits,
    store_inbound_attachments,
)


def _item(mime="text/plain", data=b"abc", **extra):
    payload = base64.b64encode(data).decode("ascii")
    return {"data_url": f"data:{mime};base64,{payload}", **extra}


def _save(root, batch, **options):
    return store_inbound_attachments(batch, media_dir=root, logger=Mock(), **options)


def test_protocol_one_upload_frame_budget():
    assert DEFAULT_WEBUI_INGRESS_POLICY.minimum_full_policy_frame_bytes() == (
        32 * 1024 * 1024 + 4 * 128 + 2 * 64 * 1024
    )


@pytest.mark.parametrize(
    ("batch", "reason"),
    [
        ([None], "malformed"),
        ([{"data_url": "file:///local"}], "decode"),
        ([{"data_url": "data:text/plain;base64,!!"}], "decode"),
        ([_item(data=b"")], "decode"),
        ([_item("image/svg+xml")], "mime"),
        ([_item("application/zip")], "mime"),
        ([_item() | {"mime": "application/pdf"}], "mime"),
        ([_item(size="three")], "malformed"),
        ([_item(size=1)], "malformed"),
        ([_item(name=[])], "malformed"),
        ([_item("image/png")] * 5, "too_many_images"),
        ([_item("video/webm")] * 2, "too_many_videos"),
        ([_item()] * 5, "too_many_attachments"),
    ],
)
def test_rejected_batches_leave_no_files(tmp_path, batch, reason):
    assert _save(tmp_path, batch) == ([], reason)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("sizes", "reason"), [([4], "size"), ([8], "size"), ([3, 2], "total_size")]
)
def test_actual_decoded_bytes_control_limits(tmp_path, sizes, reason):
    limits = AttachmentIngressLimits(max_file_bytes=3, max_total_bytes=4)
    batch = [_item(data=b"x" * n, size=1) for n in sizes]
    # The first item in a cumulative case has valid metadata.
    if len(sizes) > 1:
        batch[0]["size"] = sizes[0]
    assert _save(tmp_path, batch, limits=limits) == ([], reason)
    assert not list(tmp_path.iterdir())


def test_inline_parameterized_mime_and_independent_video_limit(tmp_path, monkeypatch):
    limits = AttachmentIngressLimits(max_count=1, max_file_bytes=3, max_total_bytes=3)
    monkeypatch.setattr(attachments, "_MAX_VIDEO_BYTES", 4)
    batch = [_item("text/plain;charset=UTF-8"), _item("video/mp4", b"1234")]
    paths, reason = _save(tmp_path, batch, limits=limits)
    assert reason is None
    assert [Path(p).read_bytes() for p in paths] == [b"abc", b"1234"]
    assert _save(tmp_path, [_item("video/mp4", b"12345")], limits=limits) == ([], "size")


def test_generated_names_confined_and_never_overwrite(tmp_path):
    root = tmp_path / "media" / "uploads"
    name = r"..\../C:\other\notes.exe"
    paths, reason = _save(root, [_item(name=name), _item(name=name, data=b"xyz")])
    assert reason is None
    assert len(set(paths)) == 2
    for raw, expected in zip(paths, [b"abc", b"xyz"], strict=True):
        path = Path(raw)
        assert path.parent.samefile(root)
        assert path.suffix == ".txt"
        assert path.read_bytes() == expected


def test_io_failure_removes_only_this_batch(tmp_path, monkeypatch):
    original = tmp_path / "prior.txt"
    original.write_bytes(b"keep")
    create_file = attachments.NamedTemporaryFile

    def failing_create(**kwargs):
        if len(list(tmp_path.iterdir())) > 1:
            raise OSError("synthetic full disk")
        return create_file(**kwargs)

    monkeypatch.setattr(attachments, "NamedTemporaryFile", failing_create)
    assert _save(tmp_path, [_item(), _item()]) == ([], "decode")
    assert list(tmp_path.iterdir()) == [original]
    assert original.read_bytes() == b"keep"


def test_redirected_media_root_rejected_before_creating_child(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    lstat = Path.lstat

    def redirected(path):
        if path == media:
            return SimpleNamespace(
                st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
        return lstat(path)

    monkeypatch.setattr(Path, "lstat", redirected)
    assert _save(media / "uploads", [_item()]) == ([], "decode")
    assert not list(media.iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid",
    [{"project_path": "relative-folder"}, {"file_access_scope": {"mode": "unknown"}}],
)
async def test_invalid_project_or_scope_rejects_before_writing_attachments(
    tmp_path, monkeypatch, invalid
):
    from collie_core.ipc.server import CollieIPCServer

    monkeypatch.setenv("COLLIE_HOME", str(tmp_path))
    server = SimpleNamespace(_send=AsyncMock(), db=Mock())
    await CollieIPCServer._cmd_chat(
        server, object(), {"id": "attachments", "attachments": [_item()], **invalid}
    )
    assert server._send.await_args.args[1]["type"] == "error"
    server.db.create_conversation.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_temporary_chat_only_routes_text(tmp_path, monkeypatch):
    from collie_core.ipc.commands.temporary_chat import TemporaryChatCommands

    monkeypatch.setenv("COLLIE_HOME", str(tmp_path))
    owner = object()
    handler = TemporaryChatCommands()
    handler._temporary_tasks = {}
    handler._temporary_owners = {"ghost:test": owner}
    handler.temporary_chat = SimpleNamespace(turn=AsyncMock(return_value="ok"))
    handler._send = AsyncMock()
    await handler._cmd_temporary_turn(
        owner,
        {"session_id": "ghost:test", "content": "test", "attachments": [_item()]},
    )
    await handler._temporary_tasks["ghost:test"]
    call = handler.temporary_chat.turn.await_args
    assert call.args[:2] == ("ghost:test", "test")
    assert len(call.args) == 3 and callable(call.args[2]) and not call.kwargs
    assert not list(tmp_path.iterdir())
