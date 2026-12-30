from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from nanobot.config.loader import set_config_path
from nanobot.config.network import NetworkConfig
from nanobot.config.schema import Config, ImageGenerationToolConfig, ProviderConfig
from nanobot.providers.image_generation import GeneratedImageResponse

from collie_core.db import CollieDB
from collie_core.engine.file_access import file_access_turn, set_live_local_file_scope
from collie_core.engine.image_tool import ImageGenerationTool, build_image_tools
from collie_core.permissions.classifier import classify_tool
from collie_core.permissions.evaluator import PermissionEvaluator
from collie_core.permissions.models import Effect, ExecutionContext, Risk
from collie_core.permissions.store import PermissionStore

PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
    b"\x00\x00\x00\x01\x08\x04\x00\x00\x00\xb5\x1c\x0c\x02"
    b"\x00\x00\x00\x0bIDATx\xdacd\xfc\xff\x1f\x00\x03\x03"
    b"\x02\x00\xef\xbf\xa7\xdb\x00\x00\x00\x00IEND\xaeB`\x82"
)
PNG_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
)


class FakeImageClient:
    instances: list["FakeImageClient"] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.calls: list[dict[str, Any]] = []
        self.instances.append(self)

    async def generate(self, **kwargs: Any) -> GeneratedImageResponse:
        self.calls.append(kwargs)
        return GeneratedImageResponse(images=[PNG_DATA_URL], content="", raw={})


def test_image_generation_requires_fresh_provider_egress_approval(tmp_path: Path) -> None:
    tool = ImageGenerationTool(
        workspace=tmp_path,
        config=ImageGenerationToolConfig(enabled=True, provider="aihubmix"),
    )
    request = classify_tool(
        tool, tool.name, {"prompt": "edit", "reference_images": ["reference.png"]}
    )
    db = CollieDB(tmp_path / "collie.db")
    db.add_approval_rule(
        action="*", resource_pattern="*", effect="allow", scope_type="run", scope_value="run-1"
    )

    assert request.risk == Risk.EXTERNAL_WRITE
    assert request.hard_approval is True
    assert request.approval_free is False
    assert request.approve_for_me is False
    assert request.data_leaving_device == ("aihubmix",)
    assert request.redacted_parameters == {
        "provider": "aihubmix",
        "reference_images": ["reference.png"],
    }
    assert (
        PermissionEvaluator(PermissionStore(db))
        .evaluate(ExecutionContext(run_id="run-1"), request)
        .effect
        == Effect.ASK
    )
    db.close()


@pytest.mark.asyncio
async def test_generate_image_tool_stores_artifact_and_source_images(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_config_path(tmp_path / "config.json")
    FakeImageClient.instances = []
    monkeypatch.setattr(
        "nanobot.agent.tools.image_generation.get_image_gen_provider",
        lambda name, connection: FakeImageClient if name == "openrouter" else None,
    )
    ref = tmp_path / "ref.png"
    ref.write_bytes(PNG_BYTES)
    tool = ImageGenerationTool(
        workspace=tmp_path,
        config=ImageGenerationToolConfig(enabled=True, max_images_per_turn=2),
        provider_config=ProviderConfig(api_key="sk-or-test"),
    )

    with file_access_turn("images", project_path=tmp_path):
        result = await tool.execute(
            prompt="make this blue",
            reference_images=["ref.png"],
            aspect_ratio="16:9",
            image_size="2K",
            count=2,
        )

    payload = json.loads(result)
    artifacts = payload["artifacts"]
    assert len(artifacts) == 2
    assert Path(artifacts[0]["path"]).is_file()
    assert artifacts[0]["source_images"] == [str(ref.resolve())]
    assert artifacts[0]["model"] == "openai/gpt-5.4-image-2"

    fake = FakeImageClient.instances[0]
    assert fake.kwargs["api_key"] == "sk-or-test"
    assert len(fake.calls) == 2
    assert fake.calls[0]["aspect_ratio"] == "16:9"
    assert fake.calls[0]["image_size"] == "2K"
    for call in fake.calls:
        snapshot = Path(call["reference_images"][0])
        assert snapshot != ref and not snapshot.exists()


@pytest.mark.asyncio
async def test_generate_image_tool_reports_missing_key(tmp_path: Path) -> None:
    tool = ImageGenerationTool(
        workspace=tmp_path,
        config=ImageGenerationToolConfig(enabled=True),
        provider_config=ProviderConfig(),
    )

    result = await tool.execute(prompt="draw")

    assert result.startswith("Error: OpenRouter API key is not configured")


@pytest.mark.asyncio
async def test_generate_image_tool_selects_aihubmix_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_config_path(tmp_path / "config.json")
    FakeImageClient.instances = []
    monkeypatch.setattr(
        "nanobot.agent.tools.image_generation.get_image_gen_provider",
        lambda name, connection: FakeImageClient if name == "aihubmix" else None,
    )
    tool = ImageGenerationTool(
        workspace=tmp_path,
        config=ImageGenerationToolConfig(
            enabled=True,
            provider="aihubmix",
            model="gpt-image-2-free",
        ),
        provider_configs={
            "openrouter": ProviderConfig(api_key="sk-or-test"),
            "aihubmix": ProviderConfig(api_key="sk-ahm-test", extra_body={"quality": "low"}),
        },
    )

    result = await tool.execute(prompt="draw a poster", aspect_ratio="3:4")

    payload = json.loads(result)
    assert len(payload["artifacts"]) == 1
    fake = FakeImageClient.instances[0]
    assert fake.kwargs["api_key"] == "sk-ahm-test"
    assert fake.kwargs["extra_body"] == {"quality": "low"}
    assert fake.calls[0]["model"] == "gpt-image-2-free"
    assert fake.calls[0]["aspect_ratio"] == "3:4"


def test_image_generation_tool_passes_provider_proxy_to_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeImageClient.instances = []
    monkeypatch.setattr(
        "nanobot.agent.tools.image_generation.get_image_gen_provider",
        lambda name, connection: FakeImageClient if name == "openai_codex" else None,
    )
    proxy = "http://127.0.0.1:23458"
    tool = ImageGenerationTool(
        workspace=tmp_path,
        config=ImageGenerationToolConfig(
            enabled=True,
            provider="openai_codex",
            model="openai-codex/gpt-5.4",
        ),
        provider_configs={"openai_codex": ProviderConfig(use_proxy=True)},
        network=NetworkConfig(proxy=proxy),
    )

    client = tool._provider_client()

    assert client is not None
    assert FakeImageClient.instances[0].kwargs["proxy"] == proxy


@pytest.mark.asyncio
async def test_generate_image_tool_reports_missing_aihubmix_key(tmp_path: Path) -> None:
    tool = ImageGenerationTool(
        workspace=tmp_path,
        config=ImageGenerationToolConfig(enabled=True, provider="aihubmix"),
        provider_configs={"aihubmix": ProviderConfig()},
    )

    result = await tool.execute(prompt="draw")

    assert result.startswith("Error: AIHubMix API key is not configured")


@pytest.mark.asyncio
async def test_generate_image_tool_allows_ollama_without_api_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_config_path(tmp_path / "config.json")
    FakeImageClient.instances = []
    monkeypatch.setattr(
        "nanobot.agent.tools.image_generation.get_image_gen_provider",
        lambda name, connection: FakeImageClient if name == "ollama" else None,
    )
    tool = ImageGenerationTool(
        workspace=tmp_path,
        config=ImageGenerationToolConfig(
            enabled=True,
            provider="ollama",
            model="x/z-image-turbo",
        ),
        provider_configs={"ollama": ProviderConfig(api_base="http://localhost:11434/v1")},
    )

    result = await tool.execute(prompt="draw a cat")

    payload = json.loads(result)
    assert len(payload["artifacts"]) == 1

    fake = FakeImageClient.instances[0]
    assert fake.kwargs["api_key"] is None
    assert fake.kwargs["api_base"] == "http://localhost:11434/v1"
    assert fake.calls[0]["aspect_ratio"] == "1:1"
    assert fake.calls[0]["image_size"] == "1K"


@pytest.mark.asyncio
async def test_generate_image_tool_reports_missing_zhipu_key(tmp_path: Path) -> None:
    tool = ImageGenerationTool(
        workspace=tmp_path,
        config=ImageGenerationToolConfig(
            enabled=True,
            provider="zhipu",
            model="glm-image",
        ),
        provider_configs={"zhipu": ProviderConfig(api_base="https://open.bigmodel.cn/api/paas/v4")},
    )

    result = await tool.execute(prompt="draw a cat")

    assert result.startswith("Error: Zhipu API key is not configured")


@pytest.mark.asyncio
async def test_generate_image_tool_rejects_reference_outside_workspace(tmp_path: Path) -> None:
    set_config_path(tmp_path / "config.json")
    outside = tmp_path.parent / "outside.png"
    outside.write_bytes(PNG_BYTES)
    tool = ImageGenerationTool(
        workspace=tmp_path,
        config=ImageGenerationToolConfig(enabled=True),
        provider_config=ProviderConfig(api_key="sk-or-test"),
    )

    with file_access_turn("images", project_path=tmp_path):
        result = await tool.execute(prompt="edit", reference_images=[str(outside)])

    assert "reference_images must be inside the workspace" in result


@pytest.mark.asyncio
async def test_image_references_follow_live_grants(tmp_path, monkeypatch):
    set_config_path(tmp_path / "config.json")
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    ref = chosen / "ref.png"
    ref.write_bytes(PNG_BYTES)
    secret = tmp_path / "secret.png"
    secret.write_bytes(PNG_BYTES)
    alias = chosen / "alias.png"
    alias.write_bytes(PNG_BYTES)
    # Windows sandbox cannot create hard links. Simulate a second link in stat.
    original_stat = Path.stat

    def linked_stat(self, *args, **kwargs):
        info = original_stat(self, *args, **kwargs)
        if self == alias and kwargs.get("follow_symlinks", True):
            return SimpleNamespace(st_mode=info.st_mode, st_nlink=2)
        return info

    monkeypatch.setattr(Path, "stat", linked_stat)
    sends = []

    class RevokingClient(FakeImageClient):
        async def generate(self, **kwargs):
            snapshot = Path(kwargs["reference_images"][0])
            assert snapshot != ref and snapshot.read_bytes() == PNG_BYTES
            sends.append(snapshot)
            set_live_local_file_scope("images", (chosen / "new",), False)
            return await super().generate(**kwargs)

    (chosen / "new").mkdir()
    monkeypatch.setattr(
        "nanobot.agent.tools.image_generation.get_image_gen_provider",
        lambda name, connection: RevokingClient,
    )
    tool = ImageGenerationTool(
        workspace=tmp_path,
        config=ImageGenerationToolConfig(enabled=True, max_images_per_turn=2),
        provider_config=ProviderConfig(api_key="sk-or-test"),
    )
    scope = {"mode": "chosen_folders", "roots": [str(chosen)]}
    with file_access_turn("images", project_path=tmp_path, file_access_scope=scope):
        for path in [str(secret), "../secret.png", "alias.png"]:
            result = await tool.execute(prompt="edit", reference_images=[path])
            assert result.startswith("Error:")
        assert not sends
        result = await tool.execute(prompt="edit", reference_images=["ref.png"], count=2)
        assert result.startswith("Error:")
        assert len(sends) == 1 and not sends[0].exists()
    assert (await tool.execute(prompt="edit", reference_images=[str(ref)])).startswith("Error:")
    assert len(sends) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reference",
    [
        "https://host.example/ref.png?token=secret",
        "file:///private.png",
        "//host/share/image.png",
        r"\\host\share\ref.png",
        PNG_DATA_URL,
        "test.png:hidden",
    ],
)
async def test_nonlocal_references_are_rejected_and_redacted(tmp_path, monkeypatch, reference):
    FakeImageClient.instances = []
    monkeypatch.setattr(
        "nanobot.agent.tools.image_generation.get_image_gen_provider",
        lambda name, connection: FakeImageClient,
    )
    tool = ImageGenerationTool(
        workspace=tmp_path,
        config=ImageGenerationToolConfig(enabled=True),
        provider_config=ProviderConfig(api_key="sk-or-test"),
    )
    params = {"prompt": "edit", "reference_images": [reference]}
    assert reference not in str(tool.permission_request(params).redacted_parameters)
    with file_access_turn(
        "images", project_path=tmp_path, file_access_scope={"mode": "full_file_access"}
    ):
        result = await tool.execute(**params)
    assert result.startswith("Error:") and reference not in result
    assert not FakeImageClient.instances[0].calls


@pytest.mark.parametrize(
    "image",
    [
        {"enabled": False, "provider": "openrouter"},
        {"enabled": True},
        {"enabled": True, "provider": "openrouter", "model": ""},
        {"enabled": True, "provider": "aihubmix"},
        {"enabled": True, "provider": "unconfigured"},
        {"enabled": True, "provider": "ollama"},
        {"enabled": True, "provider": "openai_codex"},
    ],
)
def test_no_implicit_image_endpoint_or_credentials(tmp_path, image):
    config = Config.model_validate(
        {
            "tools": {"imageGeneration": image},
            "providers": {"openrouter": {"apiKey": "fake"}},
        }
    )
    assert build_image_tools(SimpleNamespace(workspace=tmp_path), config) == ()


def test_image_connection_is_explicit_and_isolated(tmp_path):
    config = Config.model_validate(
        {
            "tools": {"imageGeneration": {"enabled": True, "provider": "openrouter"}},
            "providers": {
                "openrouter": {"apiKey": "fake"},
                "ollama": {"apiBase": "http://localhost:11434/v1"},
            },
        }
    )
    loop = SimpleNamespace(workspace=tmp_path)
    (tool,) = build_image_tools(loop, config)
    config.tools.image_generation.provider = "ollama"
    config.providers.openrouter.api_key = "changed"
    assert tool.provider_configs.keys() == {"openrouter"}
    assert tool.provider_configs["openrouter"].api_key == "fake"
    approval = classify_tool(tool, tool.name, {"prompt": "do not expose me"})
    assert approval.hard_approval and approval.data_leaving_device == ("openrouter",)
    assert "do not expose me" not in repr(approval)
    (local,) = build_image_tools(loop, config)
    assert local.provider_configs.keys() == {"ollama"}
