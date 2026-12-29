"""v0.11 service-level behavior: purposes, tiers, plan idempotency, completion gate,
plan persistence, verify and tool recheck. All offline with stub hardware / fakes."""

from __future__ import annotations

import json

import pytest

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.services import discovery as disc_mod
from local_ai_hub.lifecycle.services.onboarding import OnboardingError, OnboardingService
from .test_deploy_engine import StubHardwareDetector


@pytest.fixture
def container(app_paths, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    monkeypatch.setattr(OnboardingService, "_detect_extra_tools", lambda self, toolchain: [])
    c = AppContainer(app_paths, hardware=StubHardwareDetector())
    c.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    c.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    yield c
    c.close()


def _seed_deployment(ob: OnboardingService, component_id: str, model_id: str, status: str) -> str:
    dep_id = f"dep-{component_id}-{status}"
    ob.c.store.create_deployment(
        {
            "id": dep_id,
            "model_id": model_id,
            "model_name": model_id,
            "category": "text",
            "runtime": "ollama",
            "status": status,
            "progress": 0,
            "current_stage": None,
            "stages": [],
            "options": {},
            "error": None,
            "result": None,
            "log_path": "",
        }
    )
    state = ob.state()
    state["deployments"] = [
        {"component_id": component_id, "component_title": "文本模型", "model_id": model_id,
         "model_name": model_id, "deployment_id": dep_id}
    ]
    ob.state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return dep_id


# --------------------------------------------------------------- validation
def test_set_purposes_accepts_three_simple_ids_and_builds_plan(
    container: AppContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    ob = container.onboarding
    monkeypatch.setattr(ob, "detect", lambda refresh=False: _CANNED_DETECTED)
    assert set(ob.state()["purposes"]) == set()
    ob.set_purposes(["text_code", "image", "drama"])
    state = ob.state()
    assert set(state["purposes"]) == {"text_code", "image", "drama"}
    assert "all" not in state["purposes"]
    plan = ob.plan()
    assert set(plan["selected_purpose_ids"]) == {"text_code", "image", "drama"}
    assert len(plan["selected_purpose_ids"]) == 3
    purpose_ids = {p["id"] for p in plan["purposes"]}
    assert {"text_code", "image", "drama"} <= purpose_ids
    # 前端口径的三项用途都能在真实引导数据中找到对应组件，没有虚构 id。
    assert {"text", "image", "video"} <= {c["id"] for c in plan["components"]}


def test_unknown_purpose_rejected(container: AppContainer) -> None:
    ob = container.onboarding
    with pytest.raises(OnboardingError, match="未知的用途：hacking"):
        ob.set_purposes(["hacking"])


def test_unknown_tier_rejected(container: AppContainer) -> None:
    ob = container.onboarding
    with pytest.raises(OnboardingError, match="未知的模型档位：bogus"):
        ob.set_tier("bogus")


def test_plan_without_selection_raises(container: AppContainer) -> None:
    ob = container.onboarding
    with pytest.raises(OnboardingError, match="请先选择一条引导路线"):
        ob.plan()


def test_unknown_route_message(container: AppContainer) -> None:
    ob = container.onboarding
    with pytest.raises(OnboardingError, match="未知的引导路线：nope"):
        ob.plan("nope")


# ------------------------------------------------------------- idempotency
def test_set_purposes_idempotent_keeps_choices(container: AppContainer) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])
    ob.set_choice("text", "skip")
    state = ob.state()
    assert state["purposes"] == ["text_code"]
    # Same call again: no reset of choices.
    ob.set_purposes(["text_code"])
    assert ob.state()["choices"] == {"text": "skip"}


def test_set_tier_idempotent(container: AppContainer) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])
    ob.set_tier("light")
    ob.set_choice("text", "skip")
    ob.set_tier("light")
    assert ob.state()["choices"] == {"text": "skip"}
    assert ob.state()["tier"] == "light" and ob.state()["tier_auto"] is False


def test_set_tier_auto_resets_to_recommendation(container: AppContainer) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])
    ob.set_tier("light")
    ob.set_tier("auto")
    state = ob.state()
    assert state["tier_auto"] is True and state["tier_choice"] == ""


# ------------------------------------------------------------- stale cancel
def test_switch_purposes_cancels_stale_queued_job(container: AppContainer, monkeypatch: pytest.MonkeyPatch) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])
    plan = ob.plan()
    text = next(c for c in plan["components"] if c["id"] == "text")
    model_id = str(text["selected"]["model_id"])
    dep_id = _seed_deployment(ob, "text", model_id, "queued")

    cancelled: list[str] = []
    monkeypatch.setattr(container.engine, "cancel", lambda dep_id: cancelled.append(dep_id))

    # Switch to a purpose whose plan has no text component -> prior job is stale.
    ob.set_purposes(["audio"])
    assert cancelled == [dep_id]  # queued stale job was cancelled
    assert ob.state()["deployments"] == []


def test_succeeded_stale_job_not_cancelled_but_dropped(container: AppContainer, monkeypatch: pytest.MonkeyPatch) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])
    plan = ob.plan()
    text = next(c for c in plan["components"] if c["id"] == "text")
    model_id = str(text["selected"]["model_id"])
    dep_id = _seed_deployment(ob, "text", model_id, "succeeded")

    cancelled: list[str] = []
    monkeypatch.setattr(container.engine, "cancel", lambda dep_id: cancelled.append(dep_id))

    ob.set_purposes(["audio"])
    assert cancelled == []  # succeeded job is never cancelled
    assert ob.state()["deployments"] == []
    # Store record is retained (installed model kept).
    assert container.store.get_deployment(dep_id) is not None


# ------------------------------------------------------------------ plan v2
def test_plan_purpose_payload_shape(container: AppContainer) -> None:
    ob = container.onboarding
    plan = ob.plan(purpose_ids=["drama"])
    assert plan["selected_purpose_ids"] == ["drama"]
    assert plan["route"]["id"] == "drama"
    assert len(plan["tiers"]) == 5
    assert plan["recommended_tier_id"] in {"reuse", "light", "balanced", "high", "max"}
    assert plan["tier"]["id"] and plan["tier"]["selected"] is True
    for key in ("name", "tagline", "description", "policy"):
        assert key in plan["tier"]
    assert {"vram_total_gb", "ram_total_gb", "has_cuda"} <= set(plan["totals"])
    for tool in plan["recommendations"]["tools"]:
        assert isinstance(tool["optional"], bool)
    assert "hardware" in plan and "recommendations" in plan
    assert {"plan_id", "generated_at", "verified", "can_complete", "blocking", "next_steps", "steps"} <= set(plan)


def test_plan_id_stable_for_same_inputs(container: AppContainer) -> None:
    ob = container.onboarding
    first = ob.plan(purpose_ids=["text_code"])
    second = ob.plan(purpose_ids=["text_code"])
    assert first["plan_id"] == second["plan_id"]
    # Different choice changes the signature.
    ob.set_choice("text", "skip")
    third = ob.plan(purpose_ids=["text_code"])
    assert third["plan_id"] != first["plan_id"]


def test_plan_reuse_tier_no_catalog_default(container: AppContainer) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])
    ob.set_tier("reuse")
    plan = ob.plan()
    text = next(c for c in plan["components"] if c["id"] == "text")
    assert text["selected"] is None
    assert text["status"] in {"manual", "unavailable"}
    assert "仅复用本机已有" in text["note"]


# ---------------------------------------------------------- completion gate
def test_complete_blocks_until_ready(container: AppContainer) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])
    with pytest.raises(OnboardingError) as exc:
        ob.complete()
    assert "项未完成" in str(exc.value)
    state = ob.state()
    assert state["status"] != "completed"


def test_complete_force_writes_completed_forced(container: AppContainer) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])
    state = ob.complete(force=True)
    assert state["status"] == "completed"
    assert state["completed_forced"] is True
    assert state["completed_at"] and state["step"] == 5


def test_reset_clears_forced_flag(container: AppContainer) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])
    ob.complete(force=True)
    state = ob.reset()
    assert state["completed_forced"] is False


# ------------------------------------------------------------------ verify
def test_verify_reports_unready_required(container: AppContainer) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])
    result = ob.verify()
    assert result["verified"] is False
    assert result["blocking"] and result["plan_id"]
    by_id = {i["component_id"]: i for i in result["items"]}
    assert by_id["text"]["ok"] is False


def test_verify_ok_after_succeeded_deployment(container: AppContainer) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])
    plan = ob.plan()
    text = next(c for c in plan["components"] if c["id"] == "text")
    model_id = str(text["selected"]["model_id"])
    _seed_deployment(ob, "text", model_id, "succeeded")
    result = ob.verify()
    assert result["verified"] is True
    assert result["blocking"] == []


# ---------------------------------------------------------- plan persistence
def test_save_export_import_roundtrip(container: AppContainer) -> None:
    ob = container.onboarding
    ob.set_purposes(["image", "video"])
    ob.set_tier("balanced")
    payload = ob.save_plan()
    assert payload["purposes"] == ["image", "video"]
    assert payload["tier"] == "balanced"
    assert payload["plan"]["plan_id"]
    assert ob.saved_plan() is not None

    ob.reset()
    restored = ob.import_plan(payload)
    assert restored["purposes"] == ["image", "video"]
    assert restored["tier"] == "balanced"
    ob.save_plan()
    again = ob.restore_plan()
    assert again["purposes"] == ["image", "video"]


def test_import_plan_rejects_invalid(container: AppContainer) -> None:
    ob = container.onboarding
    with pytest.raises(OnboardingError, match="未知用途"):
        ob.import_plan({"purposes": ["ghost"]})
    with pytest.raises(OnboardingError, match="未知档位"):
        ob.import_plan({"purposes": ["image"], "tier": "nope"})


def test_restore_without_saved_plan_errors(container: AppContainer) -> None:
    ob = container.onboarding
    with pytest.raises(OnboardingError, match="还没有保存过计划"):
        ob.restore_plan()


# -------------------------------------------------------------- tool recheck
def test_recheck_tools_reports_resolved(container: AppContainer, monkeypatch: pytest.MonkeyPatch) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])

    missing = [{"id": "ollama", "status": "missing", "name": "Ollama", "role": "", "description": "",
                 "path": None, "detail": "", "install_hint": ""}]
    ready = [{"id": "ollama", "status": "ready", "name": "Ollama", "role": "", "description": "",
              "path": "/usr/bin/ollama", "detail": "", "install_hint": ""}]
    monkeypatch.setattr(OnboardingService, "_detect_extra_tools", lambda self, toolchain: missing)
    ob.detect(refresh=True)
    monkeypatch.setattr(OnboardingService, "_detect_extra_tools", lambda self, toolchain: ready)
    result = ob.recheck_tools()
    assert result["resolved"] == ["ollama"]
    assert result["still_missing"] == []
    assert result["plan"] is not None


# ------------------------------------------------------------------ MCP
def test_mcp_onboarding_tools_registered(container: AppContainer) -> None:
    tools = container.tools.list_tools()
    names = {t["name"] for t in tools}
    expected_read = ("list_onboarding_purposes", "get_onboarding_plan", "get_saved_onboarding_plan", "verify_onboarding", "recheck_onboarding_tools")
    expected_write = ("set_onboarding_preferences", "set_onboarding_tier", "save_onboarding_plan", "import_onboarding_plan", "restore_onboarding_plan", "cancel_onboarding", "pause_onboarding", "complete_onboarding")
    for name in (*expected_read, *expected_write):
        assert name in names, name
    writes = {t["name"] for t in tools if t["write"]}
    for name in expected_write:
        assert name in writes, name

    listed = container.mcp.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    mcp_names = {t["name"] for t in listed["result"]["tools"]}
    for name in ("get_onboarding_plan", "set_onboarding_preferences", "complete_onboarding"):
        assert name in mcp_names


# ------------------------------------------------------------------ summary
def test_summary_includes_v2_fields(container: AppContainer) -> None:
    ob = container.onboarding
    ob.set_purposes(["light"])
    summary = ob.summary()
    assert summary["purposes"] == ["light"]
    assert summary["tier"]
    assert "next_steps" in summary
    assert "verified" in summary and "can_complete" in summary


# ------------------------------------------------------- resume / edge cases
def test_resume_after_reload_reads_state(container: AppContainer) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])
    ob.set_tier("light")
    ob.set_choice("text", "skip")

    # A fresh service instance on the same data dir must pick up the persisted state.
    reloaded = OnboardingService(container)
    state = reloaded.state()
    assert state["purposes"] == ["text_code"]
    assert state["tier"] == "light"
    assert state["choices"] == {"text": "skip"}
    plan = reloaded.plan()
    assert plan["selected_purpose_ids"] == ["text_code"]


def test_export_import_roundtrip_with_chinese(container: AppContainer) -> None:
    ob = container.onboarding
    ob.set_purposes(["image", "video"])
    ob.set_tier("balanced")
    exported = ob.export_plan()
    text = json.dumps(exported, ensure_ascii=False)
    restored = ob.import_plan(json.loads(text))
    assert restored["purposes"] == ["image", "video"]
    assert restored["tier"] == "balanced"
    # Persisting after import keeps the snapshot in sync with the exported plan.
    saved = ob.save_plan()
    assert saved["plan"]["plan_id"] == exported["plan"]["plan_id"]


def test_plan_does_not_crash_on_cpu_only_hardware(container: AppContainer) -> None:
    ob = container.onboarding
    plan = ob.plan(purpose_ids=["audio"])
    assert plan["selected_purpose_ids"] == ["audio"]
    totals = plan["totals"]
    assert isinstance(totals["has_cuda"], bool)
    assert totals["vram_total_gb"] >= 0 and totals["ram_total_gb"] > 0


def test_missing_tools_carry_install_command_and_url(container: AppContainer) -> None:
    ob = container.onboarding
    plan = ob.plan(purpose_ids=["3d"])
    tools = {t["id"]: t for t in plan["recommendations"]["tools"]}
    assert "git" in tools and "blender" in tools
    git = tools["git"]
    assert git["status"] == "missing"
    assert git["install"]["url"]
    assert git["install"]["command"]
    # Missing tools are never reported as installed/ready.
    assert git["path"] is None


def test_succeeded_deployment_is_not_resubmitted(container: AppContainer, monkeypatch: pytest.MonkeyPatch) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])
    plan = ob.plan()
    text = next(c for c in plan["components"] if c["id"] == "text")
    model_id = str(text["selected"]["model_id"])
    _seed_deployment(ob, "text", model_id, "succeeded")

    submits: list[str] = []
    resumes: list[str] = []
    monkeypatch.setattr(container.engine, "submit", lambda model_id, runtime=None, options=None: submits.append(model_id))
    monkeypatch.setattr(container.engine, "resume", lambda dep_id: resumes.append(dep_id) or {"id": dep_id})

    first = ob.deploy()
    second = ob.deploy()
    assert submits == []  # already installed -> no duplicate submit
    assert resumes == []
    assert first["skipped"] and second["skipped"]


# ------------------------------------------- stale jobs on tier / choice change
def test_tier_switch_cancels_stale_deployment(container: AppContainer, monkeypatch: pytest.MonkeyPatch) -> None:
    """Changing tier clears choices and may swap the default model: the old queued job must be cancelled."""

    ob = container.onboarding
    ob.set_purposes(["text_code"])
    first = next(c for c in ob.plan()["components"] if c["id"] == "text")
    model0 = str(first["selected"]["model_id"])
    dep_id = _seed_deployment(ob, "text", model0, "queued")

    cancelled: list[str] = []
    monkeypatch.setattr(container.engine, "cancel", lambda d: cancelled.append(d))
    ob.set_tier("max")
    after = next(c for c in ob.plan()["components"] if c["id"] == "text")
    if str(after["selected"]["model_id"]) == model0:
        pytest.skip("current catalog picks the same model for balanced and max")
    assert cancelled == [dep_id]
    assert ob.state()["deployments"] == []


def test_choice_change_cancels_stale_deployment(container: AppContainer, monkeypatch: pytest.MonkeyPatch) -> None:
    """Picking a different model for a component cancels and drops the job for the previous model."""

    ob = container.onboarding
    ob.set_purposes(["text_code"])
    first = next(c for c in ob.plan()["components"] if c["id"] == "text")
    model0 = str(first["selected"]["model_id"])
    alternatives = [
        o for o in first["options"]
        if o.get("model_id") and o.get("key") != first["selected"]["key"] and o.get("usable")
    ]
    if not alternatives:
        pytest.skip("catalog exposes no usable alternative text model")
    dep_id = _seed_deployment(ob, "text", model0, "queued")

    cancelled: list[str] = []
    monkeypatch.setattr(container.engine, "cancel", lambda d: cancelled.append(d))
    ob.set_choice("text", alternatives[0]["key"])
    assert cancelled == [dep_id]
    assert ob.state()["deployments"] == []


def test_import_plan_cancels_stale_deployment(container: AppContainer, monkeypatch: pytest.MonkeyPatch) -> None:
    ob = container.onboarding
    ob.set_purposes(["text_code"])
    first = next(c for c in ob.plan()["components"] if c["id"] == "text")
    model0 = str(first["selected"]["model_id"])
    dep_id = _seed_deployment(ob, "text", model0, "queued")
    payload = ob.export_plan()
    payload["purposes"] = ["audio"]
    payload["route_id"] = "custom"

    cancelled: list[str] = []
    monkeypatch.setattr(container.engine, "cancel", lambda d: cancelled.append(d))
    ob.import_plan(payload)
    assert cancelled == [dep_id]
    assert ob.state()["deployments"] == []


# ------------------------------------------- purposes(): real detection state (v0.11.1)
def _h3_local_detected(*, ram: float, vram: float = 8.0, include_int8: bool = True) -> dict:
    models = [
        {
            "uid": "h3-nvfp4",
            "category": "video",
            "name": "minimax_h3_ref2va_nvfp4",
            "standalone": True,
            "size_gb": 11.95,
            "install_path": "D:\\models\\minimax_h3_ref2va_nvfp4.safetensors",
        },
    ]
    if include_int8:
        models.append(
            {
                "uid": "h3-int8",
                "category": "video",
                "name": "minimax_h3_ref2va_pruned_int8_convrot",
                "standalone": True,
                "size_gb": 19.53,
                "install_path": "D:\\models\\minimax_h3_ref2va_pruned_int8_convrot.safetensors",
            }
        )
    return {
        "detected_at": "2026-12-29T00:00:00+00:00",
        "hardware": {
            "has_cuda": True,
            "vram_total_gb": vram,
            "ram_total_gb": ram,
            "backend_label": "CUDA 13.4",
        },
        "tools": [],
        "models": models,
        "categories": [{"id": "video", "name": "视频生成", "count": len(models), "size_gb": 31.48}],
    }


def test_h3_local_models_prefer_nvfp4_and_carry_measured_notes(
    container: AppContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    ob = container.onboarding
    detected = _h3_local_detected(ram=31.4)
    monkeypatch.setattr(ob, "detect", lambda refresh=False: detected)
    ob.set_purposes(["drama"])

    ordered = ob._local_models_for(detected, "video")
    assert [m["name"] for m in ordered] == ["minimax_h3_ref2va_nvfp4", "minimax_h3_ref2va_pruned_int8_convrot"]
    nv = ob._local_option(ordered[0])
    assert nv["name"] == "MiniMax H3 Ref2VA 33B NVFP4"
    assert "NVFP4" in nv["label"] and "零写盘" in nv["note"] and "页面文件保持开启" in nv["note"]
    assert nv.get("warnings", []) == []
    legacy = ob._local_option(ordered[1])
    assert "INT8" in legacy["name"] and "10–17GB" in legacy["note"]

    purposes = {p["id"]: p for p in ob.purposes()}
    video_comp = next(c for c in purposes["drama"]["components"] if c["id"] == "video")
    assert video_comp["status"] == "ready" and video_comp["reuse_name"] == "MiniMax H3 Ref2VA 33B NVFP4"
    assert "零写盘" in video_comp["note"] and "960×544" in video_comp["detail"]

    plan = ob.plan()
    plan_video = next(c for c in plan["components"] if c["id"] == "video")
    assert plan_video["selected"]["kind"] == "local"
    assert "NVFP4" in plan_video["selected"]["name"]
    assert "零写盘" in plan_video["note"]
    assert any("NVFP4" in str(item.get("name")) for item in plan["recommendations"]["reuse"])

    # 16GB 内存：仍可复用本机 H3，但必须明确每镜约 6GB 写盘警告。
    detected16 = _h3_local_detected(ram=16.0)
    monkeypatch.setattr(ob, "detect", lambda refresh=False: detected16)
    ordered16 = ob._local_models_for(detected16, "video")
    nv16 = ob._local_option(ordered16[0])
    assert "6GB 写盘" in nv16["note"] and nv16["warnings"] and "6GB" in nv16["warnings"][0]
    purposes16 = {p["id"]: p for p in ob.purposes()}
    video16 = next(c for c in purposes16["drama"]["components"] if c["id"] == "video")
    assert "6GB" in video16["note"] and video16["warnings"]

    # 6GB 显存不把 H3 推到默认位。
    detected6 = _h3_local_detected(ram=32.0, vram=6.0)
    detected6["models"].append(
        {"uid": "ltx", "category": "video", "name": "ltx-video-2b", "standalone": True, "size_gb": 4.2}
    )
    ordered6 = ob._local_models_for(detected6, "video")
    assert ordered6[0]["name"] == "ltx-video-2b"


def test_max_tier_keeps_bold_candidates_with_real_risk_labels(container: AppContainer) -> None:
    """榨干档不应把紧显存/内存模型判成不可用或隐藏，而应保留大胆尝试候选并标真实瓶颈。"""
    from .conftest import make_hardware

    ob = container.onboarding
    low_vram = make_hardware(vram_gb=2.0, ram_gb=32.0, disk_free_gb=500.0)
    bold_options = ob._catalog_options("video", low_vram, tier_id="max")
    assert bold_options, "榨干档应保留可尝试候选"
    bold = [o for o in bold_options if o.get("bold_attempt")]
    assert bold, "2GB 显存下应出现大胆尝试候选"
    assert any("显存不足" in str(o.get("fit_label")) for o in bold)
    assert any("可能无法运行" in str(o.get("fit_label")) for o in bold)
    assert all(o.get("usable") for o in bold_options if o.get("bold_attempt"))

    # 非榨干档不启用大胆尝试：硬件不足时仍如实判不可用，不放进可用池。
    high_options = ob._catalog_options("video", low_vram, tier_id="high")
    assert not any(o.get("bold_attempt") for o in high_options)

    # 磁盘不足时仍不可用（不被大胆尝试放行）。
    low_disk = make_hardware(vram_gb=8.0, ram_gb=32.0, disk_free_gb=1.0)
    disk_options = ob._catalog_options("video", low_disk, tier_id="max")
    assert not any(o.get("bold_attempt") for o in disk_options)


_CANNED_DETECTED = {
    "detected_at": "2026-12-21T00:00:00+00:00",
    "hardware": {},
    "tools": [
        {"id": "comfyui", "name": "ComfyUI", "status": "ready", "path": "D:\\ComfyUI", "version": "", "detail": "已检测到 ComfyUI", "install_hint": ""},
        {"id": "ffmpeg", "name": "FFmpeg", "status": "ready", "path": "C:\\ffmpeg\\bin\\ffmpeg.exe", "version": "7.1", "detail": "已检测到 FFmpeg", "install_hint": ""},
        {"id": "python", "name": "Python", "status": "ready", "path": "C:\\Python312\\python.exe", "version": "3.12", "detail": "", "install_hint": ""},
        {"id": "ollama", "name": "Ollama", "status": "missing", "path": None, "version": None, "detail": "未检测到 Ollama", "install_hint": "winget install --id Ollama.Ollama -e"},
        {"id": "blender", "name": "Blender", "status": "missing", "path": None, "version": None, "detail": "未检测到 Blender", "install_hint": ""},
        {"id": "blender_mcp", "name": "blender-mcp", "status": "missing", "path": None, "version": None, "detail": "", "install_hint": ""},
    ],
    "models": [
        {"category": "text", "name": "Qwen3-8B-GGUF", "standalone": True, "size_gb": 5.2,
         "install_path": "E:\\llm\\Qwen3-8B-Q4_K_M.gguf"},
    ],
    "categories": [{"id": "text", "name": "文本大模型", "count": 1, "size_gb": 5.2}],
}


def test_purposes_report_real_detection_state(container: AppContainer, monkeypatch: pytest.MonkeyPatch) -> None:
    """已有 GGUF 文本模型 → ready/复用本机；缺 Ollama → 未安装但文本仍可复用；缺模型的品类 → 待一键部署。"""

    ob = container.onboarding
    monkeypatch.setattr(ob, "detect", lambda refresh=False: _CANNED_DETECTED)
    purposes = {p["id"]: p for p in ob.purposes()}
    drama = purposes["drama"]
    comps = {c["id"]: c for c in drama["components"]}

    text = comps["text"]
    assert text["status"] == "ready" and text["ready"] is True and text["reuse"] is True
    assert text["reuse_name"] == "Qwen3-8B-GGUF"
    assert text["state_label"] == "本机已就绪（复用本机）"
    assert "复用本机" in text["detail"] and "Qwen3-8B-GGUF" in text["detail"]

    image = comps["image"]
    assert image["status"] == "deploy" and image["ready"] is False
    assert image["model_name"] and image["size_gb"]

    assert comps["blender"]["status"] == "missing_tool" and comps["blender"]["ready"] is False

    tools = {t["id"]: t for t in drama["tool_status"]}
    assert tools["comfyui"]["status"] == "ready" and tools["comfyui"]["path"] == "D:\\ComfyUI"
    assert tools["ffmpeg"]["status"] == "ready" and tools["ffmpeg"]["version"] == "7.1"
    assert tools["ollama"]["status"] == "missing"
    assert tools["ollama"]["install"]["command"] == "winget install --id Ollama.Ollama -e"
    assert tools["ollama"]["install"]["url"].startswith("https://")

    assert drama["reuse_count"] == 1 and drama["deploy_count"] >= 1
    summary = drama["summary"]
    assert summary["components_total"] == len(drama["components"])
    assert summary["components_ready"] == 1 and summary["reuse_count"] == 1
    assert summary["missing_tools"] == ["ollama"]
    assert summary["tools_ready"] == 3 and summary["tools_total"] == 4
    assert summary["download_gb"] > 0
    # 兼容旧字段
    assert drama["tools"][0] == "ollama"
    assert {"id", "title", "required", "status", "ready", "state_label", "detail"} <= set(text)
    # 状态会随用途档位变化：reuse 档不下载 → 缺模型的品类不再是 deploy
    ob.set_purposes(["drama"])
    ob.set_tier("reuse")
    reuse_drama = next(p for p in ob.purposes() if p["id"] == "drama")
    reuse_comps = {c["id"]: c for c in reuse_drama["components"]}
    assert reuse_comps["text"]["status"] == "ready"
    assert reuse_comps["image"]["status"] in {"manual", "unavailable"}
    assert reuse_drama["summary"]["deploy_count"] == 0


def test_detect_summary_reports_models_and_tools(container: AppContainer, monkeypatch: pytest.MonkeyPatch) -> None:
    ob = container.onboarding
    monkeypatch.setattr(ob, "detect", lambda refresh=False: _CANNED_DETECTED)
    summary = ob.detect_summary()
    assert summary["models_categories_ready"] == 1 and summary["models_count"] == 1
    assert summary["models_size_gb"] == pytest.approx(5.2)
    assert summary["tools_ready"] == 3 and summary["tools_total"] == 6
    missing = {m["id"]: m for m in summary["missing_tools"]}
    assert set(missing) == {"ollama", "blender", "blender_mcp"}
    assert missing["ollama"]["install"]["command"].startswith("winget")
    assert [t["id"] for t in summary["tool_status"]] == [
        "comfyui", "ffmpeg", "python", "ollama", "blender", "blender_mcp"
    ]


def test_plan_carries_detection_and_enriched_purposes(container: AppContainer, monkeypatch: pytest.MonkeyPatch) -> None:
    ob = container.onboarding
    monkeypatch.setattr(ob, "detect", lambda refresh=False: _CANNED_DETECTED)
    ob.set_purposes(["text_code"])
    plan = ob.plan()
    assert plan["detection"]["tools_ready"] == 3 and plan["detection"]["tools_total"] == 6
    drama = next(p for p in plan["purposes"] if p["id"] == "drama")
    text = next(c for c in drama["components"] if c["id"] == "text")
    assert text["status"] == "ready" and text["reuse"] is True
    # 切换档位后仍能复用本机 GGUF（不因 Ollama 未安装而不可用）
    ob.set_tier("high")
    high_plan = ob.plan()
    text_comp = next(c for c in high_plan["components"] if c["id"] == "text")
    assert text_comp["status"] == "ready" and text_comp["selected"]["kind"] == "local"
    assert text_comp["selected"]["name"] == "Qwen3-8B-GGUF"
    # 复用本机 GGUF 时不需要 Ollama 运行时（text_code 用途只要求 python）。
    tools = {t["id"]: t for t in high_plan["recommendations"]["tools"]}
    assert "ollama" not in tools
    assert tools["python"]["status"] == "ready"
