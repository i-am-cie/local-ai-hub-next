"""REST API tests for v0.11 onboarding endpoints: purposes, tier, plan persistence,
verify, cancel/pause, tool recheck and the completion gate. Offline only."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.main import create_app
from local_ai_hub.lifecycle.services import discovery as disc_mod
from local_ai_hub.lifecycle.services.onboarding import OnboardingService
from .test_deploy_engine import FakeOllamaAdapter, StubHardwareDetector
from .test_onboarding import _fake_extra_tools


@pytest.fixture
def container(app_paths, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    monkeypatch.setattr(OnboardingService, "_detect_extra_tools", _fake_extra_tools("ready", "ready"))
    c = AppContainer(app_paths, hardware=StubHardwareDetector(), adapters={"ollama": FakeOllamaAdapter()})
    c.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    c.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    yield c
    c.close()


def _client(container: AppContainer) -> TestClient:
    return TestClient(
        create_app(container), base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}
    )


# --------------------------------------------------------------- purposes
def test_list_purposes(container: AppContainer) -> None:
    with _client(container) as client:
        resp = client.get("/api/onboarding/purposes")
        assert resp.status_code == 200
        body = resp.json()
        purposes = body["purposes"]
        assert [p["id"] for p in purposes] == ["drama", "text_code", "image", "video", "audio", "3d", "light"]
        assert all("entry" in p and "components" in p and "tools" in p for p in purposes)
        assert all(p["selected"] is False for p in purposes)
        assert [t["id"] for t in body["tiers"]] == ["reuse", "light", "balanced", "high", "max"]
        assert body["recommended_tier"]


def test_set_purposes_and_plan(container: AppContainer) -> None:
    with _client(container) as client:
        resp = client.post("/api/onboarding/purposes", json={"purposes": ["drama"], "tier": "light"})
        assert resp.status_code == 200
        state = resp.json()
        assert state["purposes"] == ["drama"]
        assert state["tier"] == "light" and state["tier_auto"] is False

        plan = client.get("/api/onboarding/plan").json()
        assert plan["selected_purpose_ids"] == ["drama"]
        assert plan["route"]["id"] == "drama"
        assert plan["plan_id"]
        assert {"verified", "can_complete", "blocking", "next_steps", "recommendations", "hardware"} <= set(plan)
        # tier is a contract object, not a bare id.
        tier = plan["tier"]
        assert tier["id"] == "light" and tier["selected"] is True
        for key in ("name", "tagline", "description", "policy"):
            assert key in tier
        # totals expose hardware capacity.
        totals = plan["totals"]
        assert {"vram_total_gb", "ram_total_gb", "has_cuda"} <= set(totals)
        # Drama required components are present.
        ids = {c["id"] for c in plan["components"]}
        assert {"text", "image", "video"} <= ids
        for tool in plan["recommendations"]["tools"]:
            assert "optional" in tool and isinstance(tool["optional"], bool)


def test_set_purposes_purpose_ids_fallback(container: AppContainer) -> None:
    with _client(container) as client:
        resp = client.post("/api/onboarding/purposes", json={"purpose_ids": ["drama"]})
        assert resp.status_code == 200
        assert resp.json()["purposes"] == ["drama"]


def test_set_purposes_unknown(container: AppContainer) -> None:
    with _client(container) as client:
        resp = client.post("/api/onboarding/purposes", json={"purposes": ["ghost"]})
        assert resp.status_code == 400
        assert "未知的用途：ghost" in resp.json()["detail"]


# -------------------------------------------------------------------- tier
def test_set_tier(container: AppContainer) -> None:
    with _client(container) as client:
        client.post("/api/onboarding/purposes", json={"purposes": ["light"]})
        resp = client.post("/api/onboarding/tier", json={"tier": "high"})
        assert resp.status_code == 200
        assert resp.json()["tier"] == "high"

        bad = client.post("/api/onboarding/tier", json={"tier": "nope"})
        assert bad.status_code == 400 and "未知的模型档位：nope" in bad.json()["detail"]


# ---------------------------------------------------------- plan persistence
def test_save_saved_import_restore_roundtrip(container: AppContainer) -> None:
    with _client(container) as client:
        client.post("/api/onboarding/purposes", json={"purposes": ["image", "video"], "tier": "balanced"})
        saved = client.post("/api/onboarding/plan/save").json()
        assert saved["purposes"] == ["image", "video"]
        assert saved["plan"]["plan_id"]

        exported = client.get("/api/onboarding/plan/export").json()
        assert exported["plan"]["plan_id"] == saved["plan"]["plan_id"]
        assert exported["plan"]["selected_purpose_ids"] == ["image", "video"]

        fetched = client.get("/api/onboarding/plan/saved").json()
        assert fetched["plan"] is not None
        assert fetched["plan"]["plan"]["plan_id"]

        client.post("/api/onboarding/reset")
        # Body may be the export object directly (contract) or wrapped under "payload".
        restored = client.post("/api/onboarding/plan/import", json=saved)
        assert restored.status_code == 200
        assert restored.json()["purposes"] == ["image", "video"]
        assert restored.json()["tier"] == "balanced"

        client.post("/api/onboarding/reset")
        wrapped = client.post("/api/onboarding/plan/import", json={"payload": saved})
        assert wrapped.status_code == 200
        assert wrapped.json()["purposes"] == ["image", "video"]

        client.post("/api/onboarding/plan/save")
        again = client.post("/api/onboarding/plan/restore")
        assert again.status_code == 200
        assert again.json()["purposes"] == ["image", "video"]


def test_import_plan_invalid(container: AppContainer) -> None:
    with _client(container) as client:
        bad = client.post("/api/onboarding/plan/import", json={"payload": {"purposes": ["ghost"]}})
        assert bad.status_code == 400 and "未知用途" in bad.json()["detail"]


# ------------------------------------------------------------------ verify
def test_verify_endpoint(container: AppContainer) -> None:
    with _client(container) as client:
        client.post("/api/onboarding/purposes", json={"purposes": ["text_code"]})
        for method in ("get", "post"):
            result = getattr(client, method)("/api/onboarding/verify").json()
            assert "verified" in result and "blocking" in result and "items" in result
            assert result["plan_id"]


# ---------------------------------------------------------- cancel / pause
def test_cancel_and_pause_endpoints(container: AppContainer) -> None:
    with _client(container) as client:
        client.post("/api/onboarding/purposes", json={"purposes": ["text_code"]})
        cancel = client.post("/api/onboarding/deploy/cancel", json={"component_id": "text"})
        assert cancel.status_code == 200
        assert "cancelled" in cancel.json() and "errors" in cancel.json()

        pause = client.post("/api/onboarding/deploy/pause", json={"component_id": "text"})
        assert pause.status_code == 200
        assert "paused" in pause.json() and "errors" in pause.json()


# ------------------------------------------------------------ tool recheck
def test_recheck_tools_endpoint(container: AppContainer) -> None:
    with _client(container) as client:
        client.post("/api/onboarding/purposes", json={"purposes": ["text_code"]})
        result = client.post("/api/onboarding/tools/recheck", json={"tool_id": "ollama"})
        assert result.status_code == 200
        body = result.json()
        assert "resolved" in body and "still_missing" in body
        assert body["plan"] is not None


# ---------------------------------------------------------- completion gate
def test_complete_blocks_then_force_passes(container: AppContainer) -> None:
    with _client(container) as client:
        client.post("/api/onboarding/purposes", json={"purposes": ["text_code"]})
        blocked = client.post("/api/onboarding/complete", json={})
        assert blocked.status_code == 400
        assert "项未完成" in blocked.json()["detail"]

        forced = client.post("/api/onboarding/complete", json={"force": True})
        assert forced.status_code == 200
        state = forced.json()
        assert state["status"] == "completed" and state["step"] == 5
        assert state["completed_forced"] is True


# ----------------------------------------------------------------- openapi
def test_v2_paths_registered_in_openapi(container: AppContainer) -> None:
    app = create_app(container)
    paths = set(app.openapi()["paths"])
    for path in (
        "/api/onboarding/purposes",
        "/api/onboarding/tier",
        "/api/onboarding/plan/save",
        "/api/onboarding/plan/saved",
        "/api/onboarding/plan/export",
        "/api/onboarding/plan/import",
        "/api/onboarding/plan/restore",
        "/api/onboarding/verify",
        "/api/onboarding/deploy/cancel",
        "/api/onboarding/deploy/pause",
        "/api/onboarding/tools/recheck",
    ):
        assert path in paths, path


# ------------------------------------------- purposes(): real detection state (v0.11.1)
_CANNED_DETECTED = {
    "detected_at": "2026-12-21T00:00:00+00:00",
    "hardware": {},
    "tools": [
        {"id": "comfyui", "name": "ComfyUI", "status": "ready", "path": "D:\\ComfyUI", "version": "", "detail": "已检测到 ComfyUI", "install_hint": ""},
        {"id": "ffmpeg", "name": "FFmpeg", "status": "ready", "path": "C:\\ffmpeg\\bin\\ffmpeg.exe", "version": "7.1", "detail": "已检测到 FFmpeg", "install_hint": ""},
        {"id": "python", "name": "Python", "status": "ready", "path": "C:\\Python312\\python.exe", "version": "3.12", "detail": "", "install_hint": ""},
        {"id": "ollama", "name": "Ollama", "status": "missing", "path": None, "version": None, "detail": "未检测到 Ollama", "install_hint": "winget install --id Ollama.Ollama -e"},
        {"id": "blender", "name": "Blender", "status": "missing", "path": None, "version": None, "detail": "未检测到 Blender", "install_hint": ""},
    ],
    "models": [
        {"category": "text", "name": "Qwen3-8B-GGUF", "standalone": True, "size_gb": 5.2,
         "install_path": "E:\\llm\\Qwen3-8B-Q4_K_M.gguf"},
    ],
    "categories": [{"id": "text", "name": "文本大模型", "count": 1, "size_gb": 5.2}],
}


def test_purposes_endpoint_exposes_detection_state(container: AppContainer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(container.onboarding, "detect", lambda refresh=False: _CANNED_DETECTED)
    with _client(container) as client:
        resp = client.get("/api/onboarding/purposes")
        assert resp.status_code == 200
        body = resp.json()
        detection = body["detection"]
        assert detection["models_categories_ready"] == 1
        assert detection["tools_ready"] == 3 and detection["tools_total"] == 5
        assert [m["id"] for m in detection["missing_tools"]] == ["ollama", "blender"]

        drama = next(p for p in body["purposes"] if p["id"] == "drama")
        comps = {c["id"]: c for c in drama["components"]}
        assert comps["text"]["status"] == "ready" and comps["text"]["reuse"] is True
        assert comps["text"]["reuse_name"] == "Qwen3-8B-GGUF"
        assert comps["image"]["status"] == "deploy"
        tools = {t["id"]: t for t in drama["tool_status"]}
        assert tools["comfyui"]["status"] == "ready" and tools["comfyui"]["path"] == "D:\\ComfyUI"
        assert tools["ollama"]["status"] == "missing"
        assert tools["ollama"]["install"]["command"] == "winget install --id Ollama.Ollama -e"
        assert drama["summary"]["missing_tools"] == ["ollama"]
        assert drama["summary"]["reuse_count"] == 1

        # 设置用途后拉取 plan，也带 detection 与富化的 purposes（页面用途步骤用 plan 渲染）。
        assert client.post("/api/onboarding/purposes", json={"purposes": ["drama"]}).status_code == 200
        plan = client.get("/api/onboarding/plan").json()
        assert plan["detection"]["tools_total"] == 5
        plan_drama = next(p for p in plan["purposes"] if p["id"] == "drama")
        plan_text = next(c for c in plan_drama["components"] if c["id"] == "text")
        assert plan_text["status"] == "ready" and plan_text["reuse"] is True
