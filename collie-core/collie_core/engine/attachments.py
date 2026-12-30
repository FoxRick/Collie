"""Collie's inline WebSocket uploads, independent of the nanobot WebUI transport.

Adapted from HKUDS/nanobot ingress_policy, attachment_ingress and media_decode.
Copyright (c) 2025-present Xubin Ren and the nanobot contributors. MIT, see LICENSE.
"""

from __future__ import annotations

import base64
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any


@dataclass(frozen=True)
class AttachmentIngressLimits:
    max_count: int = 4
    max_file_bytes: int = 6 * 1024 * 1024
    max_total_bytes: int = 24 * 1024 * 1024


@dataclass(frozen=True)
class DesktopIngressPolicy:
    attachments: AttachmentIngressLimits = AttachmentIngressLimits()
    max_text_bytes: int = 64 * 1024
    envelope_reserve_bytes: int = 64 * 1024

    def minimum_full_policy_frame_bytes(self) -> int:
        # Upstream 0.5.1 moved uploads to HTTP. Our protocol 1 frames still
        # contain base64 file data, so the smaller WebUI limit drops valid chats.
        encoded = 4 * ((self.attachments.max_total_bytes + 2) // 3)
        headers = self.attachments.max_count * 128
        return encoded + headers + self.max_text_bytes + self.envelope_reserve_bytes


DEFAULT_WEBUI_INGRESS_POLICY = DesktopIngressPolicy()
_MAX_VIDEO_BYTES = 20 * 1024 * 1024
_IMAGES = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}
_VIDEOS = {"video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov"}
_DOCUMENTS = {
    "application/json": ".json",
    "application/pdf": ".pdf",
    "application/toml": ".toml",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/x-yaml": ".yaml",
    "application/xhtml+xml": ".html",
    "application/xml": ".xml",
    "application/yaml": ".yaml",
    "text/csv": ".csv",
    "text/html": ".html",
    "text/markdown": ".md",
    "text/plain": ".txt",
    "text/xml": ".xml",
    "text/yaml": ".yaml",
}
_EXTENSIONS = _IMAGES | _VIDEOS | _DOCUMENTS


def _upload_directory(media_dir: Path) -> None:
    # The caller selects the profile root. Reject redirected media/uploads
    # directories before creating a child or opening any output file.
    for folder in (media_dir.parent, media_dir):
        folder.mkdir(parents=True, exist_ok=True)
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise OSError("Invalid upload directory")


def store_inbound_attachments(
    media: list[Any],
    *,
    media_dir: Path,
    logger: Any,
    limits: AttachmentIngressLimits = DEFAULT_WEBUI_INGRESS_POLICY.attachments,
) -> tuple[list[str], str | None]:
    """Save a validated batch under a host-selected root or return an IPC rejection code."""
    if not isinstance(media, list):
        return [], "malformed"
    if len(media) > limits.max_count + 1:
        return [], "too_many_attachments"

    images = videos = total = 0
    batch: list[tuple[str, bytes]] = []
    for item in media:
        url = item.get("data_url") if isinstance(item, dict) else None
        if not isinstance(url, str) or not url:
            return [], "malformed"
        # Bound parsing to the header. No backtracking over the encoded payload.
        comma = url.find(",", 0, 256)
        if comma < 0 or not url.startswith("data:") or not url.endswith(";base64", 0, comma):
            return [], "decode"
        mime = url[5:comma].partition(";")[0].strip().lower()
        if mime not in _EXTENSIONS or item.get("mime", mime) != mime:
            return [], "mime"
        images += int(mime in _IMAGES)
        videos += int(mime in _VIDEOS)
        if images > limits.max_count:
            return [], "too_many_images"
        if videos > 1:
            return [], "too_many_videos"
        if len(batch) + 1 - videos > limits.max_count:
            return [], "too_many_attachments"

        limit = _MAX_VIDEO_BYTES if mime in _VIDEOS else limits.max_file_bytes
        if len(url) - comma - 1 > 4 * ((limit + 2) // 3):
            return [], "size"
        try:
            raw = base64.b64decode(url[comma + 1 :], validate=True)
        except ValueError:
            return [], "decode"
        if not raw:
            return [], "decode"
        if len(raw) > limit:
            return [], "size"
        if mime not in _VIDEOS:
            total += len(raw)
            if total > limits.max_total_bytes:
                return [], "total_size"
        size = item.get("size", len(raw))
        name = item.get("name", "")
        if isinstance(size, bool) or size != len(raw) or not isinstance(name, str):
            return [], "malformed"

        # Only preserve a bounded display stem. The MIME allowlist controls
        # extensions and the OS exclusively creates a unique path per item.
        stem = ""
        if mime in _DOCUMENTS and name:
            clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name[:128])
            stem = "_" + Path(clean).stem[:40]
        batch.append((stem + _EXTENSIONS[mime], raw))

    paths: list[str] = []
    if not batch:
        return paths, None
    try:
        _upload_directory(media_dir)
        for suffix, raw in batch:
            with NamedTemporaryFile(
                dir=media_dir, prefix="upload-", suffix=suffix, delete=False
            ) as output:
                paths.append(output.name)
                output.write(raw)
    except (OSError, ValueError):
        for path in paths:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove a partial desktop attachment")
        return [], "decode"
    return paths, None
