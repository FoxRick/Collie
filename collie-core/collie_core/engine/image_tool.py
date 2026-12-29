"""Attach Collie's per-request approval policy to upstream image generation."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from typing import Any

from nanobot.agent.tools.image_generation import ImageGenerationTool as _ImageGenerationTool
from nanobot.providers.image_generation import (
    ImageGenerationError,
    ImageGenerationProvider,
    image_gen_provider_configs,
)
from nanobot.utils.helpers import detect_image_mime

from collie_core.permissions.models import PermissionRequest, Risk
from collie_core.tools.local_files import _resolve_local_path


def _local_reference(value: str) -> bool:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        return False
    path = Path(value)
    return (
        not value.startswith(("//", "\\\\"))
        and "://" not in value
        and not any(ord(char) < 32 for char in value)
        and not (path.anchor and not path.is_absolute())
        and ":" not in value[len(path.drive) :]
    )


def _granted_image(value: str) -> Path:
    if not _local_reference(value):
        raise ImageGenerationError("reference_images must be local image paths")
    try:
        path, _ = _resolve_local_path(value, allow_directory=False)
        info = path.stat()
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            return path
    except (ValueError, RuntimeError, OSError):
        pass
    raise ImageGenerationError("reference_images must be inside the workspace or granted folders")


class _ScopedProvider:
    def __init__(self, client: ImageGenerationProvider):
        self.client = client

    async def generate(self, *, reference_images: list[str], **kwargs):
        if not reference_images:
            return await self.client.generate(reference_images=[], **kwargs)
        # Providers open paths themselves. Recheck live consent for every send
        # and give them only temporary snapshots of the validated files.
        with TemporaryDirectory() as directory:
            snapshots = []
            for index, value in enumerate(reference_images):
                path = _granted_image(value)
                with path.open("rb") as source:
                    if not os.path.samestat(
                        os.fstat(source.fileno()), _granted_image(value).stat()
                    ):
                        raise ImageGenerationError("Reference image changed during validation")
                    header = source.read(12)
                    mime = detect_image_mime(header)
                    if not mime:
                        raise ImageGenerationError("Unsupported reference image")
                    snapshot = Path(directory) / f"{index}.{mime.split('/')[-1]}"
                    with snapshot.open("xb") as output:
                        output.write(header)
                        copyfileobj(source, output)
                snapshots.append(str(snapshot))
            return await self.client.generate(reference_images=snapshots, **kwargs)


class ImageGenerationTool(_ImageGenerationTool):
    def _provider_client(self):
        client = super()._provider_client()
        return _ScopedProvider(client) if client is not None else None

    def _resolve_reference_image(self, value: str) -> str:
        # Upstream also accepts its shared media directory, which is outside
        # Collie's per-conversation Files grant unless explicitly selected.
        return str(_granted_image(value))

    def permission_request(self, params: dict[str, Any]) -> PermissionRequest:
        provider = self.config.provider
        references = [
            value if _local_reference(value) else "[invalid reference]"
            for value in params.get("reference_images") or ()
            if isinstance(value, str) and value.strip()
        ]
        return PermissionRequest(
            action="image.generate",
            resource=provider,
            risk=Risk.EXTERNAL_WRITE,
            summary=f"Send an image generation request to {provider}",
            reversible=True,
            data_leaving_device=(provider,),
            redacted_parameters={"provider": provider, "reference_images": references},
            hard_approval=True,
        )


def build_image_tools(loop, config) -> tuple[ImageGenerationTool, ...]:
    """Return one selected tool for the governed registry, or none by default."""
    image = config.tools.image_generation
    if not image.enabled or "provider" not in image.model_fields_set or not image.model.strip():
        return ()
    provider = image.provider
    connection = image_gen_provider_configs(config.providers).get(provider)
    if connection is None or provider == "openai_codex":
        # The 0.5.1 Codex image client reads ambient CLI credentials rather
        # than Collie's protected sign-in. Wait for an injectable token loader.
        return ()
    if (
        provider == "ollama"
        or provider == "custom"
        or provider in (config.providers.model_extra or {})
    ):
        if not (connection.api_base or "").strip():
            return ()
    elif not (connection.api_key or "").strip():
        return ()
    # An in-flight approval must stay bound to the selected connection.
    # Rebuilding the registry on reconfiguration retires old wrappers.
    return (
        ImageGenerationTool(
            workspace=loop.workspace,
            config=image.model_copy(deep=True),
            provider_configs={provider: connection.model_copy(deep=True)},
            network=config.network.model_copy(deep=True),
        ),
    )
