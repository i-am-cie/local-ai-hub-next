"""v0.30.0 drama stage routing: local/cloud selection per pipeline stage.

All tests run offline: endpoints are registered on a temporary EndpointService,
HTTP seams are mocked, and no real network / subprocess / model download happens.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.drama import adapters, models, routing
from local_ai_hub.drama.models import DramaValidationError
from local_ai_hub.drama.providers import ProviderError
from local_ai_hub.drama.service import DramaService
from local_ai_hub.lifecycle.services.endpoints import EndpointService


# --------------------------------------------------------------------- helpers
@pytest.fixture
def service(tmp_path: Path) -> DramaService:
    return DramaService(data_dir=tmp_path)


def _add_endpoint(
    service: DramaService,
    *,
    endpoint_id: str,
    name: str,
    url: str,
    model: str = "gpt-x",
    api_key: str = "sk-secret-1234",
    allow_remote: bool = True,
    protocol: str = "openai",
) -> dict[str, Any]:
    registry = EndpointService(service.data_dir)
    record = registry.add_endpoint(
        {
            "id": endpoint_id,
            "name": name,
            "base_url": url,
            "protocol": protocol,
            "model": model,
            "api_key": api_key,
            "allow_remote": allow_remote,
        }
    )
    return record


def _cloud_project(service: DramaService, **routes: dict[str, str]) -> dict[str, Any]:
    project = service.create_project({"title": "路由测试", "genre": "urban-reversal", "episodes": 1})
    settings = {"stage_routing": routes}
    return service.update_project(project["id"], {"settings": settings})


def _route(mode: str, endpoint_id: str = "", model: str = "", voice: str = "") -> dict[str, str]:
    return {"mode": mode, "endpoint_id": endpoint_id, "model": model, "voice": voice}


# ----------------------------------------------------------- defaults & options
def test_default_routing_is_all_local(service: DramaService) -> None:
    options = service.routing_options()
    stages = {item["stage"]: item for item in options["stages"]}
    assert set(stages) == set(routing.STAGES)
    for stage, item in stages.items():
        assert item["mode"] == "local", stage
        assert item["endpoint_id"] == ""
        assert item["model"] == ""
        assert item["voice"] == ""
        assert item["cloud_supported"] == (stage in routing.CLOUD_SUPPORTED_STAGES)
    assert options["has_cloud_routes"] is False
    assert options["active_cloud_stages"] == []
    assert options["external_notice"]
    # 端点视图绝不携带密钥。
    assert "api_key" not in json.dumps(options, ensure_ascii=False)


def test_routing_options_cloud_stage_metadata(service: DramaService) -> None:
    options = service.routing_options()
    by_stage = {item["stage"]: item for item in options["stages"]}
    assert by_stage["script"]["kind"] == "llm"
    assert by_stage["assets"]["kind"] == "image"
    assert by_stage["keyframe"]["kind"] == "image"
    assert by_stage["voice"]["kind"] == "voice"
    assert by_stage["whitebox"]["cloud_supported"] is False
    assert by_stage["video"]["cloud_supported"] is False
    assert by_stage["upscale"]["cloud_supported"] is False
    assert by_stage["compose"]["cloud_supported"] is False


def test_endpoint_view_exposes_only_key_hint(service: DramaService) -> None:
    _add_endpoint(service, endpoint_id="cloud-1", name="云端模型", url="https://api.example.com/v1")
    options = service.routing_options()
    assert len(options["endpoints"]) == 1
    view = options["endpoints"][0]
    assert view["id"] == "cloud-1"
    assert view["cloud_eligible"] is True
    assert view["api_key_set"] is True
    assert view["api_key_hint"] == "…1234"
    assert "api_key" not in view
    assert "secret" not in view


# ----------------------------------------------------------- cloud resolution
def test_cloud_script_resolves_to_cloud_text_provider(service: DramaService) -> None:
    _add_endpoint(service, endpoint_id="cloud-llm", name="云端文本", url="https://api.example.com/v1", model="gpt-x")
    project = _cloud_project(service, script=_route("cloud", "cloud-llm", model="gpt-x"))

    provider = service.providers.resolve("llm", project, stage="script")
    assert isinstance(provider, adapters.OpenAICompatibleTextProvider)
    assert provider.provider_id == "cloud-llm:cloud-llm"
    assert provider._cloud is True
    assert provider._record["model"] == "gpt-x"


def test_cloud_assets_and_keyframe_resolve_to_image_provider(service: DramaService) -> None:
    _add_endpoint(
        service, endpoint_id="cloud-img", name="云端图像", url="https://api.example.com/v1", model="gpt-image"
    )
    project = _cloud_project(
        service,
        assets=_route("cloud", "cloud-img", model="gpt-image"),
        keyframe=_route("cloud", "cloud-img", model="gpt-image"),
    )

    assets_provider = service.providers.resolve("image", project, stage="assets")
    keyframe_provider = service.providers.resolve("image", project, stage="keyframe")
    assert isinstance(assets_provider, adapters.OpenAIImageProvider)
    assert isinstance(keyframe_provider, adapters.OpenAIImageProvider)
    assert assets_provider.provider_id == "cloud-image:cloud-img"
    assert keyframe_provider.provider_id == "cloud-image:cloud-img"


def test_cloud_voice_resolves_to_cloud_tts_provider(service: DramaService) -> None:
    _add_endpoint(service, endpoint_id="cloud-tts", name="云端配音", url="https://api.example.com/v1", model="tts-1")
    project = _cloud_project(service, voice=_route("cloud", "cloud-tts", model="tts-1", voice="narrator"))

    provider = service.providers.resolve("voice", project, stage="voice")
    assert isinstance(provider, adapters.OpenAITTSProvider)
    assert provider.provider_id == "cloud-tts:cloud-tts"
    assert provider._cloud is True
    assert provider._cfg["voice"] == "narrator"


def test_cloud_missing_endpoint_raises_provider_error(service: DramaService) -> None:
    project = _cloud_project(service, script=_route("cloud", "does-not-exist", model="gpt-x"))
    with pytest.raises(ProviderError, match="端点不存在或已损坏"):
        service.providers.resolve("llm", project, stage="script")


def test_cloud_private_endpoint_is_rejected(service: DramaService) -> None:
    _add_endpoint(
        service,
        endpoint_id="local-ep",
        name="本机端点",
        url="http://127.0.0.1:8080/v1",
        allow_remote=False,
    )
    project = _cloud_project(service, script=_route("cloud", "local-ep", model="qwen"))
    with pytest.raises(ProviderError, match="内网|局域网|本机"):
        service.providers.resolve("llm", project, stage="script")


def test_cloud_missing_model_raises(service: DramaService) -> None:
    _add_endpoint(service, endpoint_id="cloud-empty", name="空模型", url="https://api.example.com/v1", model="")
    project = _cloud_project(service, script=_route("cloud", "cloud-empty", model=""))
    with pytest.raises(ProviderError, match="模型名"):
        service.providers.resolve("llm", project, stage="script")


def test_cloud_unsupported_stage_raises(service: DramaService) -> None:
    _add_endpoint(service, endpoint_id="cloud-1", name="云端模型", url="https://api.example.com/v1")
    project = _cloud_project(service, whitebox=_route("cloud", "cloud-1"))
    with pytest.raises(ProviderError, match="本机运行"):
        service.providers.resolve("whitebox", project, stage="whitebox")


def test_cloud_disabled_endpoint_raises(service: DramaService) -> None:
    record = _add_endpoint(service, endpoint_id="disabled-ep", name="停用端", url="https://api.example.com/v1")
    EndpointService(service.data_dir).set_enabled(record["id"], False)
    project = _cloud_project(service, script=_route("cloud", "disabled-ep", model="gpt-x"))
    with pytest.raises(ProviderError, match="停用"):
        service.providers.resolve("llm", project, stage="script")


# ------------------------------------------------------------ service layer
def test_update_stage_routing_persists_cloud_route(service: DramaService) -> None:
    _add_endpoint(service, endpoint_id="cloud-llm", name="云端文本", url="https://api.example.com/v1", model="gpt-x")
    project = service.create_project({"title": "设置", "genre": "urban-reversal", "episodes": 1})

    updated = service.update_stage_routing(
        project["id"], "script", {"mode": "cloud", "endpoint_id": "cloud-llm", "model": "gpt-x"}
    )
    route = updated["settings"]["stage_routing"]["script"]
    assert route["mode"] == "cloud"
    assert route["endpoint_id"] == "cloud-llm"
    assert route["model"] == "gpt-x"
    assert route["voice"] == ""

    options = service.routing_options(project["id"])
    active = {item["stage"]: item for item in options["stages"] if item["mode"] == "cloud"}
    assert set(active) == {"script"}


def test_update_stage_routing_rejects_unsupported_stage(service: DramaService) -> None:
    project = service.create_project({"title": "设置", "episodes": 1})
    with pytest.raises(DramaValidationError, match="本机运行"):
        service.update_stage_routing(project["id"], "video", {"mode": "cloud", "endpoint_id": "x"})


def test_update_stage_routing_rejects_private_endpoint(service: DramaService) -> None:
    _add_endpoint(
        service,
        endpoint_id="local-ep",
        name="本机端点",
        url="http://127.0.0.1:8080/v1",
        allow_remote=False,
    )
    project = service.create_project({"title": "设置", "episodes": 1})
    with pytest.raises(DramaValidationError, match="内网|局域网|本机"):
        service.update_stage_routing(project["id"], "script", {"mode": "cloud", "endpoint_id": "local-ep"})


def test_switch_back_local_clears_route_fields(service: DramaService) -> None:
    _add_endpoint(service, endpoint_id="cloud-llm", name="云端文本", url="https://api.example.com/v1", model="gpt-x")
    project = service.create_project({"title": "设置", "episodes": 1})
    service.update_stage_routing(
        project["id"], "script", {"mode": "cloud", "endpoint_id": "cloud-llm", "model": "gpt-x", "voice": "narrator"}
    )
    back = service.update_stage_routing(project["id"], "script", {"mode": "local"})
    route = back["settings"]["stage_routing"]["script"]
    assert route == {"mode": "local", "endpoint_id": "", "model": "", "voice": ""}


def test_update_stage_routing_drops_sensitive_fields(service: DramaService) -> None:
    project = service.create_project({"title": "设置", "episodes": 1})
    updated = service.update_stage_routing(
        project["id"],
        "voice",
        {"mode": "local", "api_key": "sk-leak", "secret": "s", "token": "t", "authorization": "Bearer x"},
    )
    route = updated["settings"]["stage_routing"]["voice"]
    assert "api_key" not in route
    assert "secret" not in route
    assert "token" not in route
    assert "authorization" not in route


# ------------------------------------------------------- persistence / export
def test_saved_project_and_export_contain_no_secret(service: DramaService) -> None:
    project = service.create_project(
        {
            "title": "保密",
            "genre": "urban-reversal",
            "episodes": 1,
            "settings": {
                "providers": {"llm": {"mode": "auto", "api_key": "sk-legacy-9999", "secret": "xyz"}},
                "stage_routing": {"script": {"mode": "cloud", "endpoint_id": "x", "api_key": "sk-leak-7777"}},
            },
        }
    )
    raw = json.loads(service.store.project_file(project["id"]).read_text(encoding="utf-8"))
    blob = json.dumps(raw, ensure_ascii=False)
    assert "api_key" not in blob
    assert "sk-legacy-9999" not in blob
    assert "sk-leak-7777" not in blob
    assert "secret" not in blob.lower()

    exported = service.export_project(project["id"])
    export_blob = json.dumps(exported, ensure_ascii=False)
    assert "api_key" not in export_blob
    assert "sk-legacy-9999" not in export_blob
    assert "sk-leak-7777" not in export_blob


def test_imported_legacy_project_keeps_clean_routing(service: DramaService) -> None:
    legacy = {
        "title": "旧项目",
        "genre": "urban-reversal",
        "episodes": [{"title": "第 1 集"}],
        "settings": {
            "providers": {"llm": {"mode": "auto", "api_key": "sk-legacy-5555"}},
            "stage_routing": {"script": {"mode": "cloud", "endpoint_id": "old", "token": "abc"}},
        },
    }
    imported = service.import_project(legacy)
    blob = json.dumps(imported, ensure_ascii=False)
    assert "api_key" not in blob
    assert "sk-legacy-5555" not in blob
    assert "token" not in blob
    # 非法路由保留清洗后的值，不在导入时崩溃；运行期再按真实端点报错。
    assert imported["settings"]["stage_routing"]["script"]["mode"] == "cloud"
    assert imported["settings"]["stage_routing"]["script"]["endpoint_id"] == "old"


# --------------------------------------------------------- cross-stage isolation
def test_cross_stage_routing_is_independent(service: DramaService) -> None:
    _add_endpoint(service, endpoint_id="cloud-llm", name="云端文本", url="https://api.example.com/v1", model="gpt-x")
    project = _cloud_project(
        service,
        script=_route("cloud", "cloud-llm", model="gpt-x"),
        keyframe=_route("local"),
    )
    script_provider = service.providers.resolve("llm", project, stage="script")
    assert isinstance(script_provider, adapters.OpenAICompatibleTextProvider)

    # keyframe 仍为 local：离线环境下本地检测不可用，解析结果不是云端图像适配器。
    keyframe_provider = service.providers.resolve("image", project, stage="keyframe")
    assert not isinstance(keyframe_provider, adapters.OpenAIImageProvider)


# --------------------------------------------------------- image adapter seams
def test_image_provider_saves_b64_png_response(service: DramaService) -> None:
    png = b"\x89PNG\r\n\x1a\nfake-png"
    record = {"id": "cloud-img", "base_url": "https://api.example.com/v1", "model": "gpt-image"}
    provider = adapters.OpenAIImageProvider(
        service.providers,
        record,
        post_json=lambda url, payload, headers=None, timeout=30.0: {
            "data": [{"b64_json": base64.b64encode(png).decode()}]
        },
    )
    project = service.create_project({"title": "图像", "episodes": 1})
    result = provider.execute(
        {
            "project_id": project["id"],
            "prompt": "一张夜景",
            "width": 960,
            "height": 540,
            "artifact_rel": f"assets/shots/{project['id']}/keyframe.png",
        }
    )
    assert result["status"] == "done"
    assert result["provider"] == "cloud-image:cloud-img"
    artifact = result["artifact"]
    assert artifact["kind"] == "image"
    assert artifact["mime"] == "image/png"
    saved = service.store.resolve_asset(project["id"], artifact["path"])
    assert saved.read_bytes() == png


def test_image_provider_saves_url_jpeg_response(service: DramaService) -> None:
    jpeg = b"\xff\xd8\xff\xe0fake-jpeg"
    record = {"id": "cloud-img", "base_url": "https://api.example.com", "model": "gpt-image"}

    def fake_get_bytes(url: str, headers=None, timeout: float = 30.0) -> bytes:
        return jpeg

    provider = adapters.OpenAIImageProvider(
        service.providers,
        record,
        post_json=lambda url, payload, headers=None, timeout=30.0: {"data": [{"url": "https://cdn.example.com/a.jpg"}]},
        get_bytes=fake_get_bytes,
    )
    project = service.create_project({"title": "图像", "episodes": 1})
    result = provider.execute(
        {
            "project_id": project["id"],
            "prompt": "一张海报",
            "width": 1024,
            "height": 1024,
            "artifact_rel": f"assets/shots/{project['id']}/keyframe",
        }
    )
    artifact = result["artifact"]
    assert artifact["mime"] == "image/jpeg"
    assert artifact["path"].endswith(".jpg")
    saved = service.store.resolve_asset(project["id"], artifact["path"])
    assert saved.read_bytes() == jpeg


# --------------------------------------------------------- TTS secret handling
def test_tts_provider_reads_secret_from_endpoint_service(service: DramaService) -> None:
    _add_endpoint(
        service,
        endpoint_id="cloud-tts",
        name="云端配音",
        url="https://api.example.com/v1",
        model="tts-1",
        api_key="sk-tts-secret-9999",
    )
    provider = adapters.OpenAITTSProvider(
        service.providers,
        {"id": "cloud-tts", "base_url": "https://api.example.com/v1", "model": "tts-1"},
        cloud=True,
    )
    provider._load_secret()
    assert provider._api_key == "sk-tts-secret-9999"
    assert provider.provider_id == "cloud-tts:cloud-tts"

    captured: dict[str, Any] = {}

    def fake_post_bytes(url: str, body: dict[str, Any], headers=None, timeout: float = 60.0) -> bytes:
        captured["url"] = url
        captured["headers"] = headers
        captured["body"] = body
        return b"fake-mp3"

    provider._post_bytes = fake_post_bytes
    project = service.create_project({"title": "配音", "episodes": 1})
    provider.execute(
        {
            "project_id": project["id"],
            "shot": {"id": "shot-1"},
            "lines": [{"text": "你好", "voice_id": "narrator"}],
        }
    )
    assert captured["headers"]["Authorization"] == "Bearer sk-tts-secret-9999"
    assert captured["body"]["model"] == "tts-1"
    # 密钥不得出现在返回结果或适配器配置快照里。
    assert "sk-tts-secret-9999" not in json.dumps(provider._cfg)


# ------------------------------------------------------------- pipeline wiring
def test_pipeline_passes_stage_to_resolve(service: DramaService) -> None:
    calls: list[tuple[str, str | None]] = []
    original = service.providers.resolve

    def spy(kind: str, project: dict[str, Any] | None = None, stage: str | None = None) -> Any:
        calls.append((kind, stage))
        return original(kind, project, stage)

    service.providers.resolve = spy  # type: ignore[method-assign]

    project = service.create_project({"title": "流水线", "genre": "urban-reversal", "episodes": 1})
    task = {"id": "tsk_wire", "project_id": project["id"]}
    service.pipeline._stage_script(project, task, force=True)

    shots = [shot for _ep, _scene, shot in models.iter_shots(project)]
    assert shots
    service.pipeline._run_shot_stage(project, shots[0], "keyframe")

    script_call = next(call for call in calls if call[1] == "script")
    assert script_call[0] == "llm"
    keyframe_call = next(call for call in calls if call[1] == "keyframe")
    assert keyframe_call[0] == "image"


def test_registry_resolve_legacy_kind_without_stage(service: DramaService) -> None:
    # 旧调用 resolve("llm", project) 仍兼容：阶段回落到 script，local 路径不受影响。
    project: dict[str, Any] = {"settings": {"providers": {"llm": {"mode": "placeholder"}}}, "episodes": []}
    assert service.providers.resolve("llm", project) is None


def test_cloud_script_failure_does_not_fall_back_to_template(service: DramaService) -> None:
    _add_endpoint(service, endpoint_id="cloud-llm", name="云端文本", url="https://api.example.com/v1", model="gpt-x")
    project = _cloud_project(service, script=_route("cloud", "cloud-llm", model="gpt-x"))
    provider = service.providers.resolve("llm", project, stage="script")

    def failing_execute(request: dict[str, Any]) -> dict[str, Any]:
        raise ProviderError("模拟云端失败")

    provider.execute = failing_execute  # type: ignore[method-assign]
    service.providers.resolve = lambda *a, **k: provider  # type: ignore[method-assign]
    task = {"id": "tsk_cloud_fail", "project_id": project["id"]}
    before_shots = models.shot_total(project)
    with pytest.raises(ProviderError, match="云端剧本生成失败"):
        service.pipeline._stage_script(project, task, force=True)
    # 失败后项目分镜未被内置题材模板重写，绝不偷偷回退本地生成。
    assert models.shot_total(project) == before_shots


def test_image_provider_rejects_private_download_url(service: DramaService) -> None:
    record = {"id": "cloud-img", "base_url": "https://api.example.com", "model": "gpt-image"}
    called: list[str] = []

    def fake_get_bytes(url: str, headers=None, timeout: float = 30.0) -> bytes:
        called.append(url)
        return b"should-not-download"

    provider = adapters.OpenAIImageProvider(
        service.providers,
        record,
        post_json=lambda url, payload, headers=None, timeout=30.0: {
            "data": [{"url": "http://127.0.0.1:8188/internal.png"}]
        },
        get_bytes=fake_get_bytes,
    )
    project = service.create_project({"title": "图像", "episodes": 1})
    with pytest.raises(ProviderError, match="不是公网"):
        provider.execute(
            {
                "project_id": project["id"],
                "prompt": "一张夜景",
                "width": 960,
                "height": 540,
                "artifact_rel": f"assets/shots/{project['id']}/keyframe.png",
            }
        )
    assert called == []
