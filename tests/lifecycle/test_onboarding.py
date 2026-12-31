"""Tests for the first-run onboarding service (detect → route → plan → deploy)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.services import discovery as disc_mod
from local_ai_hub.lifecycle.services.onboarding import (
    ONBOARDING_STEPS,
    OnboardingError,
    OnboardingService,
    load_guide,
)
from .test_deploy_engine import StubHardwareDetector


def _make_blob(path: Path, size: int = 2_100_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\0" * size)


_ORIG_DETECT_EXTRA_TOOLS = OnboardingService._detect_extra_tools


def _detect_without_blender(self, toolchain):
    """Real tool detection minus Blender / blender-mcp (the dev machine has both installed)."""

    return [t for t in _ORIG_DETECT_EXTRA_TOOLS(self, toolchain) if t.get("id") not in {"blender", "blender_mcp"}]


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])
    for env in ("OLLAMA_MODELS", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "LAH_LLAMA_DIR", "LLAMA_CPP_DIR", "BLENDER_MCP_DIR", "LAH_BLENDER_MCP_DIR"):
        monkeypatch.delenv(env, raising=False)
    # Neutralise Blender / blender-mcp on the developer machine while keeping the
# rest of the real tool detection (llama.cpp, FFmpeg ...).
    monkeypatch.setattr(OnboardingService, "_detect_extra_tools", _detect_without_blender)
    return home


def _fake_extra_tools(blender: str = "ready", blender_mcp: str = "ready"):
    """Build a ``_detect_extra_tools`` replacement with controllable Blender / blender-mcp status."""

    def _detect(self, toolchain):
        return [
            {
                "id": "blender",
                "name": "Blender",
                "role": "3D 建模与渲染",
                "description": "开源 3D 创作软件",
                "status": blender,
                "path": "C:/AI/AItools/Blender/blender.exe" if blender == "ready" else None,
                "version": "5.3.0" if blender == "ready" else None,
                "detail": "已检测到 Blender" if blender == "ready" else "未检测到 Blender",
            },
            {
                "id": "blender_mcp",
                "name": "blender-mcp",
                "role": "Blender MCP 桥接",
                "description": "通过 MCP 操作 Blender",
                "status": blender_mcp,
                "path": "C:/AI/AItools/mcp/blender-mcp" if blender_mcp == "ready" else None,
                "version": None,
                "detail": "已检测到 blender-mcp" if blender_mcp == "ready" else "未检测到 blender-mcp",
            },
        ]

    return _detect


def _build_comfy(root: Path) -> Path:
    models = root / "models"
    root.mkdir(parents=True, exist_ok=True)
    (root / "main.py").write_text("# fake comfy\n", encoding="utf-8")
    _make_blob(models / "checkpoints" / "sdxl-base-1.0.safetensors")
    _make_blob(models / "diffusion_models" / "minimax_h3_ref2va_pruned_int8_convrot.safetensors")
    _make_blob(models / "diffusion_models" / "seedvr2_7b_int8_convrot.safetensors")
    _make_blob(models / "diffusion_models" / "qwen-image-edit-2511-Q4_K_M.gguf")
    _make_blob(models / "loras" / "my_style_lora.safetensors")
    _make_blob(models / "vae" / "minimax_h3_video_vae_fp16.safetensors")
    _make_blob(models / "upscale_models" / "RealESRGAN_x4plus.pth")
    _make_blob(models / "frame_interpolation" / "rife47.pth")
    return root


@pytest.fixture
def populated_container(app_paths, tmp_path, fake_home, monkeypatch):
    """Container with a fake ComfyUI tree + GGUF text model + ASR model, no network."""

    comfy = _build_comfy(tmp_path / "ComfyUI")
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [comfy])
    text_dir = tmp_path / "llm" / "models" / "Qwen3-8B-GGUF"
    _make_blob(text_dir / "Qwen3-8B-Q4_K_M.gguf")
    asr_dir = tmp_path / "asr_models" / "faster-whisper-medium"
    asr_dir.mkdir(parents=True)
    (asr_dir / "config.json").write_text("{}", encoding="utf-8")
    _make_blob(asr_dir / "model.bin")

    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    container.settings.update(
        {
            "mode": "complex",
            "features": {"custom_scan_roots": True},
            "scan": {"extra_roots": [str(tmp_path)], "probe_network": False},
        }
    )
    container.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    yield container
    container.close()


@pytest.fixture
def empty_container(app_paths, tmp_path, fake_home, monkeypatch):
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])
    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    container.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    container.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    yield container
    container.close()


def test_detect_uses_configured_comfyui_port(empty_container, monkeypatch):
    from local_ai_hub.lifecycle.deploy import runner as runner_mod

    empty_container.settings.update({"scan": {"probe_network": True}, "workbench": {"comfyui_port": 8199}})
    empty_container.discovery.scan = lambda: {"items": [], "errors": [], "found": 0}  # type: ignore[method-assign]
    empty_container.discovery.last_scan = lambda: {"items": [], "errors": [], "found": 0}  # type: ignore[method-assign]
    empty_container.toolchain = lambda refresh=False: [  # type: ignore[method-assign]
        {
            "id": "comfyui",
            "name": "ComfyUI",
            "status": "missing",
            "version": None,
            "path": None,
            "detail": "未检测到 ComfyUI",
            "install_hint": "",
            "kind": "",
        }
    ]
    monkeypatch.setattr(OnboardingService, "_detect_extra_tools", lambda self, toolchain: [])
    probed: list[str] = []

    def fake_http_ok(url, timeout=0.6):
        probed.append(url)
        return url == "http://127.0.0.1:8199/system_stats"

    def fake_http_json(*args, **kwargs):
        raise OSError("ollama not running")

    monkeypatch.setattr(runner_mod, "http_ok", fake_http_ok)
    monkeypatch.setattr(runner_mod, "http_json", fake_http_json)

    data = empty_container.onboarding.detect(refresh=True)
    assert probed == ["http://127.0.0.1:8199/system_stats"]
    comfy_tool = next(tool for tool in data["tools"] if tool["id"] == "comfyui")
    assert "127.0.0.1:8199" in comfy_tool["detail"]
    assert "8188" not in comfy_tool["detail"]


# --------------------------------------------------------------------- guide
def test_guide_data_is_consistent():
    guide = load_guide()
    route_ids = [r["id"] for r in guide["routes"]]
    assert route_ids == ["drama", "text-coding", "media", "light", "custom"]
    role_ids = [r["id"] for r in guide["roles"]]
    assert len(role_ids) == len(set(role_ids))
    for role in guide["roles"]:
        assert role["keywords"] and role["description"] and role["category"] in guide["category_names"]
    for route in guide["routes"]:
        assert route["components"]
        for comp in route["components"]:
            assert comp["category"] in guide["category_names"]
    assert "tool" in guide["category_names"]
    drama_components = {c["id"]: c for c in next(r for r in guide["routes"] if r["id"] == "drama")["components"]}
    assert drama_components["blender"]["category"] == "tool" and drama_components["blender"]["tool_id"] == "blender"
    assert drama_components["blender_mcp"]["category"] == "tool" and drama_components["blender_mcp"]["tool_id"] == "blender_mcp"
    assert drama_components["blender"]["required"] is False and drama_components["blender_mcp"]["required"] is False
    for tool_id in ("blender", "blender_mcp"):
        assert tool_id in guide["tools"]


# --------------------------------------------------------------------- state
def test_state_persistence_and_lifecycle(empty_container):
    ob = empty_container.onboarding
    state = ob.state()
    assert state["status"] == "not_started"
    assert state["should_auto_start"] is True
    assert len(state["steps"]) == len(ONBOARDING_STEPS) == 6

    ob.start()
    assert ob.state()["status"] == "in_progress"
    assert ob.should_auto_start() is False

    ob.set_step(3)
    assert ob.state()["step"] == 3
    # Reload from disk (new service instance) keeps the step.
    again = AppContainer(empty_container.paths, hardware=StubHardwareDetector())
    try:
        assert again.onboarding.state()["step"] == 3
        assert again.onboarding.state()["status"] == "in_progress"
    finally:
        again.close()

    ob.skip()
    assert ob.status()["status"] == "dismissed"

    ob.complete()
    status = ob.status()
    assert status["status"] == "completed" and status["completed"] is True
    assert ob.state()["completed_at"]
    assert ob.state()["step"] == len(ONBOARDING_STEPS) - 1

    ob.reset()
    assert ob.state()["status"] == "not_started"
    assert ob.should_auto_start() is True


def test_set_route_validates_and_resets_choices(empty_container):
    ob = empty_container.onboarding
    with pytest.raises(OnboardingError):
        ob.set_route("does-not-exist")
    ob.set_route("text-coding")
    ob.set_choice("text", "skip")
    assert ob.state()["choices"] == {"text": "skip"}
    # Switching route clears choices; re-selecting the same route keeps them.
    ob.set_route("text-coding")
    assert ob.state()["choices"] == {"text": "skip"}
    ob.set_route("drama")
    assert ob.state()["choices"] == {}
    assert ob.state()["route_id"] == "drama"


def test_set_choice_validation(empty_container):
    ob = empty_container.onboarding
    with pytest.raises(OnboardingError):
        ob.set_choice("", "skip")
    ob.set_choice("text", "local:abc")
    assert ob.state()["choices"]["text"] == "local:abc"
    ob.set_choice("text", "")
    assert "text" not in ob.state()["choices"]


# -------------------------------------------------------------------- detect
def test_describe_asset_is_shared_between_wizard_and_model_library() -> None:
    from local_ai_hub.lifecycle.services.onboarding import describe_asset

    info = describe_asset("seedvr2_7b_int8_convrot", "C:/AI/ComfyUI/models/upscale_models/seedvr2_7b_int8_convrot.safetensors")
    assert info["category"] == "upscale" and info["role"] and info["description"] and info["standalone"] is True
    lora = describe_asset("my_style_lora", "C:/AI/ComfyUI/models/loras/my_style_lora.safetensors")
    assert lora["category"] == "component" and lora["standalone"] is False
    unknown = describe_asset("totally_unrelated_blob")
    assert unknown["role_id"] == "unknown" and unknown["role"] and unknown["description"]
    assert describe_asset()["role_id"] == "unknown"


def test_detect_annotates_roles_and_categories(populated_container):
    ob = populated_container.onboarding
    detected = ob.detect(refresh=True)
    by_name = {m["name"]: m for m in detected["models"]}

    assert by_name["minimax_h3_ref2va_pruned_int8_convrot"]["category"] == "video"
    assert by_name["minimax_h3_ref2va_pruned_int8_convrot"]["role"] == "视频生成模型"
    assert by_name["seedvr2_7b_int8_convrot"]["category"] == "upscale"
    assert by_name["my_style_lora"]["category"] == "component"
    assert by_name["my_style_lora"]["standalone"] is False
    assert by_name["minimax_h3_video_vae_fp16"]["role"] == "VAE 解码器"
    assert by_name["RealESRGAN_x4plus"]["category"] == "upscale"
    assert by_name["rife47"]["subtype"] == "interp"
    assert by_name["qwen-image-edit-2511-Q4_K_M"]["category"] == "image"
    assert by_name["Qwen3-8B-Q4_K_M"]["category"] == "text"
    assert by_name["Qwen3-8B-Q4_K_M"]["role"] == "本地大语言模型"
    assert by_name["faster-whisper-medium"]["category"] == "audio"
    assert by_name["faster-whisper-medium"]["role"] == "语音识别（ASR）模型"

    # Every model gets a role (no bare "unknown" for these fixtures).
    unknown = [m["name"] for m in detected["models"] if m["role_id"] == "unknown"]
    assert not unknown, unknown
    cube = {c["id"]: c for c in detected["categories"]}
    assert cube["component"]["count"] == 2
    assert cube["upscale"]["count"] == 3
    assert detected["totals"]["models"] == len(detected["models"])
    assert detected["totals"]["standalone_models"] < detected["totals"]["models"]
    assert detected["hardware"]["tier_label"]
    # Tool list is always a list of dicts with id/status even with no toolchain.
    assert all("id" in t and "status" in t for t in detected["tools"])


def test_discovery_deep_scans_comfyui_aux_folders(populated_container):
    scan = populated_container.discovery.scan()
    names = {item["name"]: item for item in scan["items"]}
    assert names["my_style_lora"]["category"] == "component"
    assert names["minimax_h3_video_vae_fp16"]["category"] == "component"
    assert names["RealESRGAN_x4plus"]["category"] == "upscale"
    assert names["minimax_h3_ref2va_pruned_int8_convrot"]["category"] == "video"
    assert names["qwen-image-edit-2511-Q4_K_M"]["category"] == "image"


# -------------------------------------------------------------------- routes
def test_routes_recommend_drama_when_assets_present(populated_container):
    ob = populated_container.onboarding
    routes = {r["id"]: r for r in ob.routes()}
    assert set(routes) == {"drama", "text-coding", "media", "light", "custom"}
    drama = routes["drama"]
    assert drama["recommended"] is True
    cube = {c["id"]: c for c in drama["components"]}
    assert cube["text"]["covered"] and cube["image"]["covered"] and cube["video"]["covered"]
    assert cube["upscale"]["covered"] and cube["audio"]["covered"]
    assert cube["3d"]["covered"] is False
    assert drama["coverage"]["required_ready"] == drama["coverage"]["required_total"] == 3
    assert sum(1 for r in routes.values() if r["recommended"]) == 1


def test_routes_recommend_text_coding_on_empty_machine(empty_container):
    routes = {r["id"]: r for r in empty_container.onboarding.routes()}
    assert routes["text-coding"]["recommended"] is True
    assert routes["drama"]["coverage"]["ready"] == 0
    assert all(c["covered"] is False for c in routes["drama"]["components"])


def test_recommendation_ignores_blender_only_machines(empty_container, monkeypatch):
    """Tools installed on the machine (Blender) must not turn an empty model box into a drama recommendation."""

    monkeypatch.setattr(OnboardingService, "_detect_extra_tools", _fake_extra_tools("ready", "ready"))
    routes = {r["id"]: r for r in empty_container.onboarding.routes()}
    assert routes["text-coding"]["recommended"] is True
    drama_cov = routes["drama"]["coverage"]
    assert drama_cov["ready"] == 2 and drama_cov["required_ready"] == 0
    assert drama_cov["model_ready"] == 0 and drama_cov["model_total"] == 6
    assert sum(1 for r in routes.values() if r["recommended"]) == 1


def test_drama_routes_and_plan_include_blender_tools(populated_container, monkeypatch):
    monkeypatch.setattr(OnboardingService, "_detect_extra_tools", _fake_extra_tools("ready", "ready"))
    ob = populated_container.onboarding
    detected = ob.detect(refresh=True)
    tools = {t["id"]: t for t in detected["tools"]}
    assert tools["blender"]["status"] == "ready" and tools["blender_mcp"]["status"] == "ready"

    routes = {r["id"]: r for r in ob.routes()}
    drama = routes["drama"]
    rcomps = {c["id"]: c for c in drama["components"]}
    assert rcomps["blender"]["category"] == "tool" and rcomps["blender"]["tool_id"] == "blender"
    assert rcomps["blender"]["covered"] is True and rcomps["blender"]["required"] is False
    assert rcomps["blender_mcp"]["covered"] is True and rcomps["blender_mcp"]["tool_id"] == "blender_mcp"
    # Tool components are optional, so the required totals do not change.
    assert drama["coverage"]["required_total"] == 3 and drama["coverage"]["required_ready"] == 3
    # custom route lists the Blender components too (all optional)
    custom = {c["id"]: c for c in routes["custom"]["components"]}
    assert custom["blender"]["category"] == "tool" and custom["blender_mcp"]["category"] == "tool"

    plan = ob.plan("drama")
    pcomps = {c["id"]: c for c in plan["components"]}
    assert pcomps["blender"]["status"] == "ready"
    assert pcomps["blender"]["selected"]["kind"] == "tool"
    assert pcomps["blender"]["selected"]["label"] == "复用本机 · Blender"
    assert pcomps["blender"]["selected"]["tool_id"] == "blender"
    assert pcomps["blender"]["category_name"].startswith("工具软件")
    assert pcomps["blender_mcp"]["status"] == "ready"
    assert pcomps["blender_mcp"]["selected"]["label"] == "复用本机 · blender-mcp"
    assert [o["key"] for o in pcomps["blender"]["options"]] == ["tool:blender"]
    # A skipped tool choice is respected and deploy never submits tool components.
    ob.set_choice("blender", "skip")
    plan2 = ob.plan("drama")
    pcomps2 = {c["id"]: c for c in plan2["components"]}
    assert pcomps2["blender"]["status"] == "skipped" and pcomps2["blender"]["selected"] is None
    result = ob.deploy("drama")
    assert all(item.get("component_id") not in {"blender", "blender_mcp"} for item in result["created"])
    assert all(item.get("component_id") not in {"blender", "blender_mcp"} for item in result["skipped"])


def test_missing_blender_tools_fall_back_to_manual_with_hints(populated_container, monkeypatch):
    monkeypatch.setattr(OnboardingService, "_detect_extra_tools", _fake_extra_tools("missing", "missing"))
    ob = populated_container.onboarding
    detected = ob.detect(refresh=True)
    tools = {t["id"]: t for t in detected["tools"]}
    assert tools["blender"]["status"] == "missing" and tools["blender_mcp"]["status"] == "missing"
    routes = {r["id"]: r for r in ob.routes()}
    rcomps = {c["id"]: c for c in routes["drama"]["components"]}
    assert rcomps["blender"]["covered"] is False and rcomps["blender_mcp"]["covered"] is False

    plan = ob.plan("drama")
    pcomps = {c["id"]: c for c in plan["components"]}
    assert pcomps["blender"]["status"] == "manual" and pcomps["blender"]["selected"] is None
    assert pcomps["blender"]["options"] == []
    assert "blender.org" in pcomps["blender"]["note"]
    assert pcomps["blender_mcp"]["status"] == "manual"
    assert "blender-mcp" in pcomps["blender_mcp"]["note"]
    # manual tool components never become deploy jobs
    assert all(c["status"] == "manual" for c in plan["components"] if c["id"] in {"blender", "blender_mcp"})
    assert all(c["selected"] is None for c in plan["components"] if c["id"] in {"blender", "blender_mcp"})


# --------------------------------------------------------------------- reuse
def test_onboarding_reuses_external_mcp_discovery(app_paths, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    for var in ("LAH_BLENDER_MCP_DIR", "BLENDER_MCP_DIR", "LAH_TOOLS_ROOT"):
        monkeypatch.delenv(var, raising=False)

    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    container.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    # No fixed-drive roots in the test: only the home layout is probed.
    monkeypatch.setattr(container.external_mcp, "_fixed_drive_roots", lambda: [])
    try:
        install = home / "AItools" / "mcp" / "blender-mcp"
        install.mkdir(parents=True)

        detected = container.onboarding._detect_extra_tools([])
        entry = next(t for t in detected if t["id"] == "blender_mcp")
        service_dir = container.external_mcp.blender_mcp_dir()
        assert service_dir is not None
        assert entry["status"] == "ready"
        assert entry["path"] == str(service_dir)
        assert entry["detail"].startswith("已检测到 blender-mcp")

        # Second detection reuses the same candidate; no duplicate / trust / launch.
        again = container.onboarding._detect_extra_tools([])
        again_entry = next(t for t in again if t["id"] == "blender_mcp")
        assert again_entry["path"] == str(service_dir)
    finally:
        container.close()


def test_onboarding_blender_mcp_missing_matches_service(app_paths, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    for var in ("LAH_BLENDER_MCP_DIR", "BLENDER_MCP_DIR", "LAH_TOOLS_ROOT"):
        monkeypatch.delenv(var, raising=False)

    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    container.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    monkeypatch.setattr(container.external_mcp, "_fixed_drive_roots", lambda: [])
    try:
        assert container.external_mcp.blender_mcp_dir() is None
        detected = container.onboarding._detect_extra_tools([])
        entry = next(t for t in detected if t["id"] == "blender_mcp")
        assert entry["status"] == "missing"
        assert entry["path"] is None
    finally:
        container.close()


# --------------------------------------------------------------------- plan
def test_plan_prefers_local_models_when_available(populated_container):
    ob = populated_container.onboarding
    plan = ob.plan("text-coding")
    assert plan["route"]["id"] == "text-coding"
    text = next(c for c in plan["components"] if c["id"] == "text")
    assert text["status"] == "ready"
    assert text["selected"]["kind"] == "local"
    assert text["selected"]["name"] == "Qwen3-8B-Q4_K_M"
    # Catalog options are still offered as alternatives.
    assert any(o["kind"] == "catalog" for o in text["options"])
    assert plan["totals"]["deploy"] == 0
    assert plan["totals"]["download_gb"] == 0.0

    drama = ob.plan("drama")
    comps = {c["id"]: c for c in drama["components"]}
    assert comps["video"]["status"] == "ready"
    assert comps["video"]["selected"]["raw_name"] == "minimax_h3_ref2va_pruned_int8_convrot"
    assert "INT8（旧）" in comps["video"]["selected"]["name"]
    assert comps["upscale"]["status"] == "ready"
    assert comps["audio"]["status"] == "ready"
    # 3D has no local model, so it falls back to a downloadable catalog model.
    assert comps["3d"]["selected"]["kind"] == "catalog"
    assert comps["3d"]["status"] in {"deploy", "unavailable"}
    assert comps["3d"]["options"] and all(o["key"].startswith(("local:", "catalog:")) for o in comps["3d"]["options"])
    assert drama["totals"]["deploy"] >= 1
    assert drama["totals"]["download_gb"] > 0


def test_plan_falls_back_to_catalog_and_respects_choices(empty_container):
    ob = empty_container.onboarding
    plan = ob.plan("text-coding")
    text = plan["components"][0]
    assert text["status"] == "deploy"
    assert text["selected"]["kind"] == "catalog"
    assert text["selected"]["usable"] is True
    assert plan["totals"]["download_gb"] > 0 and plan["totals"]["eta_minutes"] > 0
    catalog_keys = [o["key"] for o in text["options"] if o["kind"] == "catalog"]
    assert text["selected"]["key"] == catalog_keys[0]

    # Pick an alternative catalog model, then skip the component.
    if len(catalog_keys) > 1:
        ob.set_choice("text", catalog_keys[1])
        plan2 = ob.plan("text-coding")
        assert plan2["components"][0]["selected"]["key"] == catalog_keys[1]
    ob.set_choice("text", "skip")
    plan3 = ob.plan("text-coding")
    comp = plan3["components"][0]
    assert comp["status"] == "skipped" and comp["selected"] is None
    assert plan3["totals"]["skipped"] == 1 and plan3["totals"]["deploy"] == 0

    # Restoring the default choice brings the catalog recommendation back.
    ob.set_choice("text", "")
    assert ob.plan("text-coding")["components"][0]["status"] == "deploy"


def test_plan_unknown_route_raises(empty_container):
    ob = empty_container.onboarding
    with pytest.raises(OnboardingError):
        ob.plan("nope")


# ------------------------------------------------------------------- deploy
def test_deploy_creates_jobs_only_for_catalog_choices(populated_container, monkeypatch):
    ob = populated_container.onboarding
    submitted: list[str] = []

    def fake_submit(model_id, runtime=None, options=None):
        submitted.append(model_id)
        return {"id": f"dep-{len(submitted)}", "model_id": model_id, "status": "queued"}

    monkeypatch.setattr(populated_container.engine, "submit", fake_submit)
    result = ob.deploy("text-coding")
    assert submitted == []
    assert result["created"] == []
    assert result["errors"] == []
    assert result["skipped"] and result["skipped"][0]["kind"] == "local"
    assert ob.deployment_status() == []

    # Drama needs 3D from the catalog → one job is created and recorded.
    result2 = ob.deploy("drama")
    assert len(submitted) == 1 and len(result2["created"]) == 1
    created = result2["created"][0]
    assert created["component_id"] == "3d" and created["deployment_id"] == "dep-1"
    statuses = ob.deployment_status()
    assert len(statuses) == 1
    assert statuses[0]["component_id"] == "3d" and statuses[0]["model_id"] == submitted[0]
    # Store has no such deployment → reported as missing (still listed).
    assert statuses[0]["status"] in {"missing", "queued"}


def test_deploy_handles_conflict_and_errors(empty_container, monkeypatch):
    from local_ai_hub.lifecycle.deploy.engine import DeploymentConflict

    ob = empty_container.onboarding
    calls = {"n": 0}

    def conflict(model_id, runtime=None, options=None):
        calls["n"] += 1
        raise DeploymentConflict(f"模型 {model_id} 已存在")

    monkeypatch.setattr(empty_container.engine, "submit", conflict)
    result = ob.deploy("text-coding")
    assert calls["n"] == 1
    assert result["created"] == []
    assert len(result["skipped"]) == 1 and result["skipped"][0]["kind"] == "catalog"
    assert result["errors"] == []
    assert ob.deployment_status() == []

    def boom(model_id, runtime=None, options=None):
        raise RuntimeError("磁盘写入失败")

    monkeypatch.setattr(empty_container.engine, "submit", boom)
    result2 = ob.deploy("text-coding")
    assert result2["created"] == [] and result2["skipped"] == []
    assert len(result2["errors"]) == 1 and "磁盘写入失败" in result2["errors"][0]["error"]
    # 创建失败、无 deployment 记录的组件以 failed 行回传原因与建议，供向导行内展示。
    failed_rows = [r for r in ob.deployment_status() if r["status"] == "failed"]
    assert len(failed_rows) == 1
    failed = failed_rows[0]
    assert failed["deployment_id"] == ""
    assert "磁盘写入失败" in failed["error"]
    assert failed["hint"]


def test_summary_payload(populated_container):
    summary = populated_container.onboarding.summary()
    assert summary["status"] == "not_started"
    assert summary["completed"] is False and summary["should_auto_start"] is True
    assert summary["totals"]["models"] >= 6
    assert len(summary["routes"]) == 5
    assert any(r["recommended"] for r in summary["routes"])
    assert summary["deployments"] == []


def test_state_file_is_valid_json(populated_container):
    ob = populated_container.onboarding
    ob.set_route("text-coding")
    ob.set_step(3)
    data = json.loads(ob.state_file.read_text(encoding="utf-8"))
    assert data["route_id"] == "text-coding" and data["step"] == 3
    assert data["status"] == "in_progress"


def test_mcp_tools_expose_onboarding(populated_container, monkeypatch):
    from local_ai_hub.lifecycle.services.tools import ToolError, ToolRegistry

    registry = populated_container.tools or ToolRegistry(populated_container)
    names = {t["name"] for t in registry.list_tools()}
    assert {"get_onboarding_state", "get_environment_report", "list_onboarding_routes", "deploy_onboarding_route"} <= names
    # The catalog tool description is computed from the catalog itself (not hard-coded).
    catalog_tool = next(t for t in registry.list_tools() if t["name"] == "list_catalog_models")
    assert f"共 {populated_container.catalog.stats()['total']} 个可选模型" in catalog_tool["description"]

    state = registry.execute("get_onboarding_state", {})
    assert state["status"] == "not_started" and len(state["steps"]) == 6

    report = registry.execute("get_environment_report", {})
    assert report["hardware"]["tier"]
    found = {m["name"]: m for m in report["models"]}
    assert found["Qwen3-8B-Q4_K_M"]["description"] and found["Qwen3-8B-Q4_K_M"]["role_id"] == "text-llm"
    assert any(t["id"] == "llama_cpp" for t in report["tools"])

    listing = registry.execute("list_onboarding_routes", {"route_id": "drama"})
    ids = [r["id"] for r in listing["routes"]]
    assert ids == ["drama", "text-coding", "media", "light", "custom"]
    plan_components = listing["plan"]["components"]
    assert plan_components and all("options" in comp for comp in plan_components)
    deploy_components = [comp["id"] for comp in plan_components if comp["status"] == "deploy"]
    assert deploy_components and listing["plan"]["totals"]["deploy"] >= 1

    # deploy_onboarding_route is a write tool and is gated by MCP write access.
    with pytest.raises(ToolError, match="写操作已被禁用"):
        registry.execute("deploy_onboarding_route", {"route_id": "drama"}, allow_write=False)

    submitted: list[str] = []

    def fake_submit(model_id, runtime=None, options=None):
        submitted.append(model_id)
        return {"id": f"dep-{len(submitted)}", "status": "queued"}

    monkeypatch.setattr(populated_container.engine, "submit", fake_submit)
    skip_choices = [{"component": comp_id, "option_key": "skip"} for comp_id in deploy_components]
    skip_choices.append({"component": "text", "option_key": "skip"})
    result = registry.execute("deploy_onboarding_route", {"route_id": "drama", "choices": skip_choices}, allow_write=True)
    assert result["choices"]["text"] == "skip" and result["created"] == []
    state = populated_container.onboarding.state()
    assert state["route_id"] == "drama" and state["choices"]["text"] == "skip"

    # Without skip choices the missing components are submitted as deployment tasks.
    populated_container.onboarding.reset()
    submitted.clear()
    result2 = registry.execute(
        "deploy_onboarding_route",
        {"route_id": "drama", "choices": [{"component": "text", "option_key": "skip"}]},
        allow_write=True,
    )
    assert len(result2["created"]) == 1 and len(submitted) == 1
    assert result2["created"][0]["deployment_id"] == "dep-1"