"""Offscreen tests for the first-run onboarding wizard page (PySide6).

All tests are offline: the real :class:`AppContainer` is used, but discovery
roots are emptied, the toolchain is stubbed and the onboarding service is
replaced by an in-memory contract-shaped stub (``StubOnboarding``) unless a
test explicitly drives the real lifecycle service. No model is downloaded and
no process is killed.
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from typing import Any

import pytest

os_environ = __import__("os").environ
os_environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os_environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402
from local_ai_hub.desktop.pages.onboarding import OnboardingPage  # noqa: E402
from local_ai_hub.desktop.theme import apply_theme  # noqa: E402
from local_ai_hub.lifecycle.container import AppContainer  # noqa: E402
from local_ai_hub.lifecycle.services import discovery as disc_mod  # noqa: E402
from local_ai_hub.service import HubService  # noqa: E402
from tests.lifecycle.test_deploy_engine import StubHardwareDetector  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-onboarding-tests"])
    apply_theme(app)
    return app


def wait_until(qapp: QApplication, predicate, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


class FakeCtx:
    """Minimal page context the wizard talks to."""

    def __init__(self) -> None:
        self.navigated: list[str] = []
        self.toasts: list[tuple[str, str]] = []
        self.stale: list[str] = []
        self.confirmed = True

    def navigate(self, key: str, params: dict | None = None) -> None:
        self.navigated.append(key)

    def toast(self, message: str, tone: str = "info", ms: int = 2400) -> None:
        self.toasts.append((message, tone))

    def confirm(self, title: str, text: str, ok: str = "确定") -> bool:
        return self.confirmed

    def mark_stale(self, *keys: str) -> None:
        self.stale.extend(keys)

    def refresh_chrome(self) -> None:
        pass


# --------------------------------------------------------------------------- fixtures
@pytest.fixture
def life_paths(tmp_path):
    from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths

    return LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle")


@pytest.fixture
def offline(tmp_path, monkeypatch):
    """Keep detection off the developer machine: fake home, no roots, no network."""

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    return home


def _offline_container(app_paths) -> AppContainer:
    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    container.settings.update({"mode": "complex", "scan": {"extra_roots": [], "probe_network": False}})
    container.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    return container


# --------------------------------------------------------------------------- contract-shaped fixtures
_FIXTURE_TOOL_ROWS: dict[str, dict[str, Any]] = {
    "comfyui": {
        "id": "comfyui",
        "name": "ComfyUI",
        "status": "ready",
        "path": "D:\\ComfyUI\\ComfyUI_windows_portable\\ComfyUI",
        "version": "",
        "detail": "已检测到 ComfyUI",
        "install": {},
    },
    "ffmpeg": {
        "id": "ffmpeg",
        "name": "FFmpeg",
        "status": "ready",
        "path": "C:\\ffmpeg\\bin\\ffmpeg.exe",
        "version": "7.1",
        "detail": "已检测到 FFmpeg 7.1",
        "install": {},
    },
    "python": {
        "id": "python",
        "name": "Python",
        "status": "ready",
        "path": "C:\\Python312\\python.exe",
        "version": "3.12",
        "detail": "已检测到 Python 3.12",
        "install": {},
    },
    "ollama": {
        "id": "ollama",
        "name": "Ollama",
        "status": "missing",
        "path": "",
        "version": "",
        "detail": "未检测到 Ollama",
        "install": {
            "auto": False,
            "requires_admin": True,
            "command": "winget install --id Ollama.Ollama -e",
            "url": "https://ollama.com/download/windows",
            "note": "装完点「重新检测本机」",
        },
    },
    "git": {
        "id": "git",
        "name": "Git",
        "status": "missing",
        "path": "",
        "version": "",
        "detail": "未检测到 Git",
        "install": {
            "auto": False,
            "requires_admin": True,
            "command": "winget install --id Git.Git -e",
            "url": "https://git-scm.com/download/win",
            "note": "装完点「重新检测本机」",
        },
    },
    "blender": {
        "id": "blender",
        "name": "Blender",
        "status": "missing",
        "path": "",
        "version": "",
        "detail": "未检测到 Blender",
        "install": {
            "auto": False,
            "requires_admin": False,
            "command": "",
            "url": "https://www.blender.org/download/",
            "note": "安装后点「重新检测本机」",
        },
    },
}

_FIXTURE_COMPONENT_STATE: dict[str, dict[str, Any]] = {
    "text": {
        "status": "ready",
        "ready": True,
        "reuse": True,
        "reuse_name": "Qwen4-35B",
        "state_label": "本机已就绪（复用本机）",
        "detail": "复用本机 · Qwen4-35B · 31.99 GB · E:\\llm",
        "size_gb": 31.99,
    },
    "image": {
        "status": "deploy",
        "ready": False,
        "reuse": False,
        "model_name": "SDXL Base",
        "model_id": "sdxl-base",
        "size_gb": 6.0,
        "fit": "good",
        "fit_label": "可运行 · 需卸载",
        "state_label": "待一键部署",
        "detail": "将按所选档位下载：SDXL Base",
    },
    "video": {
        "status": "deploy",
        "ready": False,
        "reuse": False,
        "model_name": "Wan2.2 TI2V 5B",
        "model_id": "wan2.2-5b",
        "size_gb": 5.0,
        "fit": "good",
        "fit_label": "可运行 · 需卸载",
        "state_label": "待一键部署",
        "detail": "将按所选档位下载：Wan2.2 TI2V 5B",
    },
    "audio": {
        "status": "deploy",
        "ready": False,
        "reuse": False,
        "model_name": "IndexTTS",
        "model_id": "indextts",
        "size_gb": 1.2,
        "fit": "ideal",
        "fit_label": "全量驻留",
        "state_label": "待一键部署",
        "detail": "将按所选档位下载：IndexTTS",
    },
    "3d": {
        "status": "manual",
        "ready": False,
        "reuse": False,
        "state_label": "需手动安装",
        "detail": "3D 生成暂无自动部署源，可手动放入模型目录后重新检测",
    },
    "blender": {
        "status": "missing_tool",
        "ready": False,
        "reuse": False,
        "tool_id": "blender",
        "state_label": "未安装",
        "detail": "未检测到 Blender",
        "install": _FIXTURE_TOOL_ROWS["blender"]["install"],
    },
}


def _purpose_defs(selected: list[str]) -> list[dict[str, Any]]:
    import copy

    raw = [
        (
            "drama",
            "AI 漫剧全套",
            "剧本 → 分镜 → 出图 → 视频 → 配音字幕",
            ["ollama", "comfyui", "ffmpeg", "python"],
            [("text", "文本大模型", True), ("image", "图像生成 / 编辑", True), ("audio", "音频模型", False)],
        ),
        ("text_code", "文本对话与编程", "对话、编程助手与本地文本模型", ["python"], [("text", "文本大模型", True)]),
        ("image", "图像生成与编辑", "文生图、图生图与局部编辑", ["comfyui", "python"], [("image", "图像模型", True)]),
        ("video", "视频生成", "图生视频与视频片段生成", ["comfyui", "ffmpeg", "python"], [("video", "视频模型", True)]),
        ("audio", "配音与字幕", "语音合成与字幕对齐", ["ffmpeg", "python"], [("audio", "音频模型", True)]),
        (
            "3d",
            "3D 生成",
            "建模、渲染与 3D 资产",
            ["python", "git", "blender"],
            [("3d", "3D 模型", True), ("blender", "Blender", False)],
        ),
        ("light", "轻量体验（低配友好）", "低配机器上的轻量文本与图像体验", ["ollama"], [("text", "文本大模型", True)]),
    ]
    defs: list[dict[str, Any]] = []
    for pid, name, tagline, tools, comps in raw:
        components: list[dict[str, Any]] = []
        for cid, title, req in comps:
            components.append(
                {"id": cid, "title": title, "required": req, **copy.deepcopy(_FIXTURE_COMPONENT_STATE.get(cid, {}))}
            )
        tool_status = [copy.deepcopy(_FIXTURE_TOOL_ROWS[t]) for t in tools if t in _FIXTURE_TOOL_ROWS]
        ready = [c for c in components if c.get("ready")]
        deploy_rows = [c for c in components if c.get("status") == "deploy"]
        defs.append(
            {
                "id": pid,
                "name": name,
                "icon": "play",
                "tagline": tagline,
                "description": f"{name}：{tagline}。",
                "entry": {"key": pid if pid != "text_code" else "coding_tools", "label": name},
                "tools": tools,
                "tool_status": tool_status,
                "components": components,
                "selected": pid in selected,
                "reuse_count": len(ready),
                "deploy_count": len(deploy_rows),
                "summary": {
                    "components_total": len(components),
                    "components_ready": len(ready),
                    "reuse_count": len(ready),
                    "deploy_count": len(deploy_rows),
                    "download_gb": round(sum(float(c.get("size_gb") or 0.0) for c in deploy_rows), 2),
                    "tools_total": len(tool_status),
                    "tools_ready": sum(1 for t in tool_status if t.get("status") == "ready"),
                    "missing_tools": [t["id"] for t in tool_status if t.get("status") != "ready"],
                    "ready_titles": [c["title"] for c in ready],
                    "pending_titles": [c["title"] for c in components if not c.get("ready") and c.get("required")],
                },
            }
        )
    return defs


def make_detection_summary() -> dict[str, Any]:
    return {
        "detected_at": "2026-12-21T00:00:00+00:00",
        "models_categories": [{"id": "text", "name": "文本大模型", "count": 1, "size_gb": 31.99}],
        "models_categories_ready": 1,
        "models_count": 1,
        "models_size_gb": 31.99,
        "tools_ready": 3,
        "tools_total": 5,
        "missing_tools": [
            {
                "id": "ollama",
                "name": "Ollama",
                "status": "missing",
                "detail": "未检测到 Ollama",
                "install": _FIXTURE_TOOL_ROWS["ollama"]["install"],
            },
            {
                "id": "git",
                "name": "Git",
                "status": "missing",
                "detail": "未检测到 Git",
                "install": _FIXTURE_TOOL_ROWS["git"]["install"],
            },
        ],
    }


def _tier_defs() -> list[dict[str, Any]]:
    return [
        {
            "id": "reuse",
            "name": "仅复用本机已有",
            "tagline": "不下载新模型",
            "description": "只使用本机已扫描到的模型。",
            "policy": {"prefer": "reuse", "allow_download": False},
        },
        {
            "id": "light",
            "name": "轻量省资源",
            "tagline": "画质与速度兼顾，体积小",
            "description": "优先小体积、低显存模型。",
            "policy": {"prefer": "compact", "allow_download": True, "max_size_gb": 8},
        },
        {
            "id": "balanced",
            "name": "均衡推荐",
            "tagline": "画质与速度平衡（默认）",
            "description": "综合性价比最优。",
            "policy": {"prefer": "balanced", "allow_download": True},
        },
        {
            "id": "high",
            "name": "高性能",
            "tagline": "偏向画质",
            "description": "优先高质量模型。",
            "policy": {"prefer": "quality", "allow_download": True},
        },
        {
            "id": "max",
            "name": "极致榨干",
            "tagline": "顶配优先",
            "description": "不限制体积与显存占用。",
            "policy": {"prefer": "max", "allow_download": True},
        },
    ]


def make_plan(*, purposes: list[str] | None = None, tier_id: str = "balanced") -> dict[str, Any]:
    purposes = purposes or ["drama"]
    models = [
        {
            "component_id": "text",
            "title": "文本模型",
            "required": True,
            "kind": "catalog",
            "name": "Qwen3 0.6B",
            "model_id": "qwen3-0.6b",
            "status": "deploy",
            "size_gb": 0.6,
            "fit": "good",
            "fit_label": "可运行 · 需卸载",
            "compatibility": {"status": "supported", "label": "兼容", "note": ""},
            "reasons": [],
            "warnings": [],
            "eta_minutes": 3,
            "options": [
                {
                    "key": "qwen3-0.6b",
                    "label": "Qwen3 0.6B",
                    "kind": "catalog",
                    "size_gb": 0.6,
                    "fit": "good",
                    "fit_label": "可运行 · 需卸载",
                }
            ],
            "alternatives": [],
            "note": "",
            "purpose_ids": purposes,
        },
        {
            "component_id": "image",
            "title": "图像模型",
            "required": True,
            "kind": "local",
            "name": "本机 SDXL",
            "status": "ready",
            "size_gb": 6.0,
            "compatibility": {"status": "local", "label": "本机已有", "note": ""},
            "reasons": [],
            "warnings": [],
            "options": [],
            "alternatives": [],
            "note": "",
            "purpose_ids": purposes,
        },
    ]
    tools = [
        {
            "id": "git",
            "name": "Git",
            "role": "版本控制",
            "description": "克隆源码型模型仓库。",
            "status": "missing",
            "required": True,
            "optional": False,
            "path": None,
            "version": None,
            "detail": "未检测到 Git。",
            "install": {
                "auto": False,
                "requires_admin": True,
                "command": "winget install --id Git.Git -e",
                "url": "https://git-scm.com/download/win",
                "note": "装完点「我已安装，重新检测」",
            },
        },
        {
            "id": "ffmpeg",
            "name": "FFmpeg",
            "role": "音视频处理",
            "description": "视频拼接、转码与抽帧。",
            "status": "missing",
            "required": False,
            "optional": True,
            "path": None,
            "version": None,
            "detail": "未检测到 FFmpeg。",
            "install": {
                "auto": False,
                "requires_admin": False,
                "command": "winget install --id Gyan.FFmpeg",
                "url": "https://www.gyan.dev/ffmpeg/builds/",
                "note": "",
            },
        },
        {
            "id": "python",
            "name": "Python",
            "role": "Python 运行时",
            "description": "平台隔离环境所用。",
            "status": "ready",
            "required": True,
            "optional": False,
            "path": "C:\\Python312\\python.exe",
            "version": "3.12",
            "detail": "已检测到 Python 3.12。",
            "install": {},
        },
    ]
    deps = [
        {
            "id": "python",
            "kind": "python",
            "name": "Python 3.12",
            "requirement": "Python >= 3.11",
            "status": "ready",
            "related": ["text"],
            "note": "",
        },
    ]
    reuse = [
        {
            "component_id": "image",
            "kind": "model",
            "name": "本机 SDXL",
            "path": "D:\\models\\sdxl",
            "size_gb": 6.0,
            "note": "本机已有，直接复用",
        },
    ]
    steps = [
        {"id": "welcome", "title": "硬件体检"},
        {"id": "detect", "title": "本机检测"},
        {"id": "purpose", "title": "用途与档位"},
        {"id": "plan", "title": "推荐清单"},
        {"id": "install", "title": "一键安装"},
        {"id": "finish", "title": "开始使用"},
    ]
    next_steps = [
        {
            "key": "drama",
            "label": "打开 AI 漫剧",
            "page": "drama",
            "reason": "AI 漫剧全部所需模型已就绪",
            "ready": True,
        },
        {
            "key": "workbench",
            "label": "打开工作台",
            "page": "workbench",
            "reason": "还有 1 项模型未就绪",
            "ready": False,
        },
    ]
    return {
        "plan_id": "plan-abc123",
        "generated_at": "2026-12-21T00:00:00+00:00",
        "purposes": _purpose_defs(purposes),
        "detection": make_detection_summary(),
        "selected_purposes": purposes,
        "selected_purpose_ids": purposes,
        "tier": {"id": tier_id, "name": "均衡推荐", "selected": True},
        "tiers": _tier_defs(),
        "recommended_tier": {
            "id": "light",
            "name": "轻量省资源",
            "reason": "未检测到可用 CUDA GPU，推荐先用轻量省资源档（显存 0.0 GB / 内存 15.7 GB）",
        },
        "tier_auto": True,
        "hardware": {
            "gpu_name": "CPU",
            "vram_total_gb": 0.0,
            "ram_total_gb": 15.72,
            "has_cuda": False,
            "tier_label": "cpu-only",
            "disk_free_gb": 83.0,
            "disk_mount": "E:\\",
        },
        "recommendations": {"models": models, "tools": tools, "dependencies": deps, "reuse": reuse, "skipped": []},
        "steps": steps,
        "verified": False,
        "can_complete": False,
        "blocking": [{"component_id": "text", "title": "文本模型", "reason": "未部署"}],
        "next_steps": next_steps,
        "saved": {"saved_at": None, "plan_id": None, "in_sync": False},
        "totals": {
            "download_gb": 0.6,
            "eta_minutes": 3,
            "ready": 1,
            "deploy": 1,
            "skipped": 0,
            "manual": 0,
            "unavailable": 0,
            "disk_free_gb": 83.0,
            "disk_mount": "E:\\",
        },
        "warnings": [],
        "route": {"id": "custom", "name": "自定义组合"},
        "components": models,
    }


def make_detected(tools: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "detected_at": "2026-12-21T00:00:00+00:00",
        "hardware": {
            "tier": "cpu-only",
            "tier_label": "cpu-only",
            "summary": "纯 CPU 推理环境",
            "gpu_name": "CPU",
            "vram_total_gb": 0.0,
            "vram_free_gb": 0.0,
            "has_cuda": False,
            "ram_total_gb": 15.72,
            "ram_available_gb": 9.0,
            "data_disk": {"mount": "E:\\", "free_gb": 83.0, "total_gb": 500.0},
        },
        "tools": tools or [],
        "models": [],
        "categories": [],
        "totals": {"models": 0, "standalone_models": 0, "size_gb": 0.0, "tools_ready": 1, "tools_total": 3},
        "compatibility": {"level": "degraded", "label": "CPU 推理", "notes": []},
    }


def make_deploy_status(entry: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    base = {
        "component_id": "text",
        "component_title": "文本模型",
        "deployment_id": "d1",
        "model_id": "qwen3-0.6b",
        "model_name": "Qwen3 0.6B",
        "status": "running",
        "progress": 42,
        "current_stage": "download",
        "error": None,
        "hint": "",
        "logs": "",
        "resumed_from": "",
        "paused": False,
    }
    if entry:
        base.update(entry)
    return [base]


class StubOnboarding:
    """In-memory stand-in for the OnboardingService, shaped to the v0.11 contract."""

    def __init__(
        self,
        *,
        plan: dict[str, Any] | None = None,
        deploy_status: list[dict[str, Any]] | None = None,
        detected: dict[str, Any] | None = None,
        state: dict[str, Any] | None = None,
    ) -> None:
        self._state: dict[str, Any] = {
            "status": "not_started",
            "route_id": "",
            "step": 0,
            "choices": {},
            "deployments": [],
            "purposes": [],
            "tier": "",
            "tier_auto": True,
            "tier_choice": "",
            "recommended_tier": {"id": "light", "name": "轻量省资源", "reason": "未检测到可用 CUDA GPU"},
            "next_steps": [],
            "steps": make_plan()["steps"],
        }
        if state:
            self._state.update(state)
        self._plan = plan or make_plan()
        self.deploy_status = deploy_status or []
        self.detected = detected or make_detected()
        self.calls: dict[str, list[Any]] = defaultdict(list)

    # ------------------------------------------------------------------ state
    def state(self) -> dict[str, Any]:
        return dict(self._state)

    def status(self) -> dict[str, Any]:
        return {"status": self._state["status"], "step": self._state["step"]}

    def should_auto_start(self) -> bool:
        return self._state["status"] == "not_started"

    def should_resume(self) -> bool:
        return self._state["status"] == "in_progress"

    def resume_deployments(self, component_id: str | None = None) -> dict[str, Any]:
        self.calls["resume"].append(component_id)
        return {"resumed": [], "errors": []}

    def start(self, route_id: str | None = None) -> dict[str, Any]:
        self._state["status"] = "in_progress"
        return self.state()

    def set_step(self, step: int) -> dict[str, Any]:
        self._state["step"] = max(0, min(5, int(step)))
        return self.state()

    def skip(self) -> dict[str, Any]:
        self._state["status"] = "dismissed"
        return self.state()

    def reset(self) -> dict[str, Any]:
        self._state = {k: ("" if k in {"route_id", "tier", "tier_choice"} else v) for k, v in self._state.items()}
        self._state["status"] = "not_started"
        self._state["step"] = 0
        self._state["purposes"] = []
        self._state["choices"] = {}
        self._state["deployments"] = []
        return self.state()

    # ------------------------------------------------------------------ detection / plan
    def detect(self, refresh: bool = False) -> dict[str, Any]:
        return self.detected

    def routes(self, detected: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return []

    def plan(
        self,
        route_id: str | None = None,
        *,
        detected: dict[str, Any] | None = None,
        purpose_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        self.calls["plan"].append({"route_id": route_id, "purpose_ids": purpose_ids})
        return self._plan

    # ------------------------------------------------------------------ preferences
    def set_purposes(self, purpose_ids: list[str], tier: str | None = None) -> dict[str, Any]:
        self.calls["set_purposes"].append(list(purpose_ids))
        self._state["purposes"] = list(purpose_ids)
        self._plan = make_plan(purposes=list(purpose_ids), tier_id=self._state.get("tier") or "balanced")
        return self.state()

    def set_tier(self, tier: str | None) -> dict[str, Any]:
        self.calls["set_tier"].append(tier)
        if tier in (None, "", "auto"):
            self._state["tier"] = ""
            self._state["tier_auto"] = True
            self._state["tier_choice"] = ""
        else:
            self._state["tier"] = tier
            self._state["tier_auto"] = False
            self._state["tier_choice"] = tier
        return self.state()

    def set_route(self, route_id: str) -> dict[str, Any]:
        self.calls["set_route"].append(route_id)
        self._state["route_id"] = route_id
        return self.state()

    def set_choice(self, component_id: str, option_key: str | None) -> dict[str, Any]:
        self.calls["set_choice"].append((component_id, option_key))
        if option_key:
            self._state["choices"][component_id] = option_key
        else:
            self._state["choices"].pop(component_id, None)
        return self.state()

    # ------------------------------------------------------------------ deploy
    def deploy(self, route_id: str | None = None, *, component_id: str | None = None) -> dict[str, Any]:
        self.calls["deploy"].append({"route_id": route_id, "component_id": component_id})
        created = [{"component_id": component_id or "text", "model_id": "qwen3-0.6b", "name": "Qwen3 0.6B"}]
        return {"created": created, "skipped": [], "errors": [], "plan_id": self._plan.get("plan_id")}

    def cancel_deployments(self, component_id: str | None = None) -> dict[str, Any]:
        self.calls["cancel"].append(component_id)
        return {"cancelled": [], "errors": []}

    def pause_deployments(self, component_id: str | None = None) -> dict[str, Any]:
        self.calls["pause"].append(component_id)
        return {"paused": [], "errors": []}

    def deployment_status(self) -> list[dict[str, Any]]:
        return self.deploy_status

    def recheck_tools(self, tool_id: str | None = None) -> dict[str, Any]:
        self.calls["recheck"].append(tool_id)
        tools = self._plan["recommendations"]["tools"]
        return {"resolved": [tool_id] if tool_id else [], "still_missing": [], "tools": tools, "plan": self._plan}

    def verify(self) -> dict[str, Any]:
        self.calls["verify"].append({})
        return {
            "verified": True,
            "items": [
                {"component_id": "text", "title": "文本模型", "ok": True, "status": "ready", "reason": "已就绪"},
            ],
            "blocking": [],
            "plan_id": self._plan.get("plan_id"),
        }

    # ------------------------------------------------------------------ completion
    def complete(self, route_id: str | None = None, *, force: bool = False) -> dict[str, Any]:
        self.calls["complete"].append({"route_id": route_id, "force": force})
        self._state["status"] = "completed"
        return self.state()

    # ------------------------------------------------------------------ plan persistence
    def save_plan(self) -> dict[str, Any]:
        self.calls["save_plan"].append({})
        return {"saved_at": "2026-12-21T00:00:00+00:00", "plan_id": self._plan.get("plan_id")}

    def export_plan(self) -> dict[str, Any]:
        self.calls["export_plan"].append({})
        return {
            "schema_version": 1,
            "purposes": self._state["purposes"],
            "tier": self._state["tier"],
            "choices": self._state["choices"],
            "plan": self._plan,
        }

    def import_plan(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls["import_plan"].append(payload)
        if isinstance(payload, dict) and "purposes" in payload:
            self._state["purposes"] = list(payload["purposes"])
        return self.state()

    def restore_plan(self) -> dict[str, Any]:
        self.calls["restore_plan"].append({})
        return self.state()

    # ------------------------------------------------------------------ model trials
    def start_model_trials(self, candidate_ids: list[str], *, disk_write_ack: bool = False) -> dict[str, Any]:
        self.calls["start_model_trials"].append(
            {"candidate_ids": list(candidate_ids), "disk_write_ack": bool(disk_write_ack)}
        )
        return {"run": {"status": "running", "items": []}, "upload": {}}

    def saved_plan(self) -> dict[str, Any] | None:
        return None


def _make_page(container: AppContainer, stub: StubOnboarding | None = None) -> tuple[OnboardingPage, FakeCtx]:
    if stub is None:
        stub = StubOnboarding()
    container.onboarding = stub  # type: ignore[method-assign]
    ctx = FakeCtx()
    page = OnboardingPage(container, ctx)
    return page, ctx


# --------------------------------------------------------------------------- tests
def test_main_window_auto_opens_wizard_on_first_launch(qapp, tmp_paths, offline, monkeypatch):
    from local_ai_hub.lifecycle_bridge import build_lifecycle_container

    monkeypatch.delenv("LAH_SKIP_ONBOARDING", raising=False)
    lifecycle = build_lifecycle_container(tmp_paths)
    lifecycle.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    lifecycle.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    service = HubService(paths=tmp_paths)

    window = MainWindow(service, lifecycle=lifecycle)
    try:
        window.show()
        qapp.processEvents()
        assert window.current_key == "onboarding"
        assert window.top_title.text() == "环境引导"
        # Onboarding is no longer a sidebar entry; internal route still works.
        assert "onboarding" not in window.nav_buttons
        # 向导刚自动打开、用户尚未明确跳过/完成：首启标记不落库，否则中途关窗后不再续走。
        assert window.lifecycle.settings.onboarding_first_run_done() is False
        if "onboarding" in window.pages:
            wait_until(qapp, lambda: window.pages["onboarding"]._loaded)

        # After completion a new launch lands on the workbench.
        # 离线桩硬件下计划存在未就绪项，按契约走「跳过未完成项，仍然完成」的强制路径。
        lifecycle.onboarding.complete("text-coding", force=True)
        # 明确完成后才把首启“已展示”标记落库。
        assert lifecycle.settings.onboarding_first_run_done() is True
        second = MainWindow(service, lifecycle=lifecycle)
        try:
            second.show()
            qapp.processEvents()
            assert second.current_key == "dashboard"
        finally:
            second.close()
            qapp.processEvents()

        # The escape hatch env var keeps the wizard from auto-opening even after reset.
        monkeypatch.setenv("LAH_SKIP_ONBOARDING", "1")
        lifecycle.onboarding.reset()
        third = MainWindow(service, lifecycle=lifecycle)
        try:
            third.show()
            qapp.processEvents()
            assert third.current_key == "dashboard"
        finally:
            third.close()
            qapp.processEvents()
    finally:
        window.close()
        qapp.processEvents()
        lifecycle.close()


def test_first_launch_skip_persists_and_settings_entry_reopens(qapp, tmp_paths, offline, monkeypatch):
    from local_ai_hub.lifecycle_bridge import build_lifecycle_container

    monkeypatch.delenv("LAH_SKIP_ONBOARDING", raising=False)
    lifecycle = build_lifecycle_container(tmp_paths)
    lifecycle.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    service = HubService(paths=tmp_paths)
    window = MainWindow(service, lifecycle=lifecycle)
    try:
        window.show()
        qapp.processEvents()
        assert window.current_key == "onboarding"
        assert "onboarding" not in window.nav_buttons
        page = window.pages["onboarding"]
        wait_until(qapp, lambda: page._loaded)

        # Skipping from the first-run wizard dismisses it, returns to the main
        # UI and persists the dismissed state so later launches stay off it.
        monkeypatch.setattr(window, "confirm", lambda *args, **kwargs: True)
        page._skip()
        qapp.processEvents()
        assert window.current_key == "dashboard"
        assert lifecycle.onboarding.state()["status"] == "dismissed"
    finally:
        window.close()
        qapp.processEvents()

    second = MainWindow(service, lifecycle=lifecycle)
    try:
        second.show()
        qapp.processEvents()
        assert second.current_key == "dashboard"
        second.navigate("settings")
        settings_page = second.pages["settings"]
        qapp.processEvents()
        btn = settings_page.onboarding_open_btn
        assert btn.text() == "重新打开新手引导"
        btn.click()
        qapp.processEvents()
        assert second.current_key == "onboarding"
        assert second.top_title.text() == "环境引导"
        assert "onboarding" not in second.nav_buttons
    finally:
        second.close()
        qapp.processEvents()
        lifecycle.close()


def test_legacy_settings_user_does_not_get_auto_wizard(qapp, tmp_paths, offline, monkeypatch):
    import json

    from local_ai_hub.lifecycle_bridge import build_lifecycle_container

    monkeypatch.delenv("LAH_SKIP_ONBOARDING", raising=False)
    legacy_settings = tmp_paths.data_dir / "lifecycle" / "settings.json"
    legacy_settings.parent.mkdir(parents=True, exist_ok=True)
    # Simulates a <=0.12.7 user: settings exist but have no onboarding section.
    legacy_settings.write_text(
        json.dumps({"mode": "simple", "scan": {"extra_roots": [], "probe_network": False}}),
        encoding="utf-8",
    )
    lifecycle = build_lifecycle_container(tmp_paths)
    lifecycle.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    service = HubService(paths=tmp_paths)
    window = MainWindow(service, lifecycle=lifecycle)
    try:
        window.show()
        qapp.processEvents()
        assert window.current_key == "dashboard"
        assert lifecycle.settings.onboarding_first_run_done() is True
        assert "onboarding" not in window.pages
    finally:
        window.close()
        qapp.processEvents()
        lifecycle.close()


def test_interrupted_wizard_resumes_on_relaunch(qapp, tmp_paths, offline, monkeypatch):
    from local_ai_hub.lifecycle_bridge import build_lifecycle_container

    monkeypatch.delenv("LAH_SKIP_ONBOARDING", raising=False)
    lifecycle = build_lifecycle_container(tmp_paths)
    lifecycle.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    lifecycle.toolchain = lambda refresh=False: []  # type: ignore[method-assign]

    ob = lifecycle.onboarding
    ob.start()
    ob.set_purposes(["drama", "image"])
    ob.set_tier("balanced")
    ob.set_choice("text", "local")
    ob.set_step(2)
    # 中途关窗：尚未跳过/完成，首启标记仍未落库。
    assert lifecycle.settings.onboarding_first_run_done() is False
    lifecycle.close()

    # 模拟重启：同一数据目录新建容器，应回到中断步骤并保留之前的选择。
    lifecycle2 = build_lifecycle_container(tmp_paths)
    lifecycle2.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    service2 = HubService(paths=tmp_paths)
    second = MainWindow(service2, lifecycle=lifecycle2)
    try:
        second.show()
        qapp.processEvents()
        assert second.current_key == "onboarding"
        page = second.pages["onboarding"]
        wait_until(qapp, lambda: page._loaded)
        assert page._step == 2
        assert page._state.get("purposes") == ["drama", "image"]
        assert page._state.get("choices") == {"text": "local"}
    finally:
        second.close()
        qapp.processEvents()
        lifecycle2.close()


def test_page_resumes_in_progress_purpose_and_tier_on_reopen(qapp, life_paths, offline):
    container = _offline_container(life_paths)
    state = {
        "status": "in_progress",
        "step": 2,
        "purposes": ["drama", "image"],
        "tier": "balanced",
        "tier_auto": False,
        "tier_choice": "balanced",
    }
    stub = StubOnboarding(state=state)
    page, ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        # 断点续跑：恢复到第 3 步（用途与档位），用途与档位从状态读回。
        assert page._step == 2
        assert page._state.get("purposes") == ["drama", "image"]
        assert not page._tier_auto()
        assert page._tier_choice() == "balanced"
        # 重新构造页面（模拟关闭后再次进入向导）。
        page.deleteLater()
        qapp.processEvents()
        page2, ctx2 = _make_page(container, stub)
        page2._load()
        wait_until(qapp, lambda: page2._loaded and not page2._loading)
        assert page2._step == 2
        assert page2._state.get("purposes") == ["drama", "image"]
    finally:
        page2.deleteLater()
        qapp.processEvents()
        container.close()


def test_six_step_full_flow_purpose_tier_plan_install_finish(qapp, life_paths, offline):
    container = _offline_container(life_paths)
    stub = StubOnboarding()
    page, ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        assert page._step == 0

        # Step 0 → 1: begin detection.
        page._begin()
        wait_until(qapp, lambda: page._step == 1 and not page._loading)
        assert stub.state()["status"] == "in_progress"

        # Step 1 → 2: purpose + tier.
        page._on_next()
        wait_until(qapp, lambda: page._step == 2 and not page._loading)

        # Multi-select purpose.
        page._toggle_purpose("drama")
        wait_until(qapp, lambda: not page._loading)
        assert stub.calls["set_purposes"][-1] == ["drama"]

        # Single-select tier.
        page._select_tier("balanced")
        wait_until(qapp, lambda: not page._loading)
        assert stub.calls["set_tier"][-1] == "balanced"

        # Step 2 → 3: plan list.
        page._on_next()
        wait_until(qapp, lambda: page._step == 3 and page._plan is not None and not page._loading)
        models = page._plan_models()
        assert any(m["component_id"] == "text" for m in models)

        # Step 3 → 4: one-click install (stub engine, no real download).
        page._start_install()
        wait_until(qapp, lambda: page._step == 4 and not page._loading)
        assert stub.calls["deploy"][-1]["component_id"] is None

        # Deployment finishes → auto advance to the finish page.
        stub.deploy_status = make_deploy_status({"status": "succeeded", "progress": 100, "error": None})
        page._poll_deployments()
        wait_until(qapp, lambda: page._step == 5 and not page._loading)

        # Finish page: immediate-use entry navigates and marks pages stale.
        steps = page._next_steps()
        assert steps and steps[0]["key"] == "drama"
        page._start_using("drama")
        assert ctx.navigated[-1] == "drama"
        assert "drama" in ctx.stale and "models" in ctx.stale

        # Complete (non-forced) calls the service.
        page._finish()
        assert stub.calls["complete"][-1]["force"] is False
        assert stub.state()["status"] == "completed"
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_switching_purpose_and_tier_refreshes_plan(qapp, life_paths, offline):
    container = _offline_container(life_paths)
    stub = StubOnboarding()
    page, ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._go_step(2)
        wait_until(qapp, lambda: page._step == 2 and not page._loading)

        plan_calls_before = len(stub.calls["plan"])
        page._toggle_purpose("image")
        wait_until(qapp, lambda: not page._loading)
        assert stub.calls["set_purposes"][-1] == ["image"]
        page._select_tier("high")
        wait_until(qapp, lambda: not page._loading)
        assert stub.calls["set_tier"][-1] == "high"
        # 计划在用途/档位切换后被重新计算。
        assert len(stub.calls["plan"]) > plan_calls_before
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


class _ZeroPurposesStub(StubOnboarding):
    """Test stub whose plan reflects an explicitly empty purpose selection."""

    def set_purposes(self, purpose_ids: list[str], tier: str | None = None) -> dict[str, Any]:
        self.calls["set_purposes"].append(list(purpose_ids))
        self._state["purposes"] = list(purpose_ids)
        plan_purposes = list(purpose_ids) if purpose_ids else ["__none__"]
        self._plan = make_plan(purposes=plan_purposes, tier_id=self._state.get("tier") or "balanced")
        return self.state()


def test_select_all_professional_purposes_excludes_light(qapp, life_paths, offline):
    container = _offline_container(life_paths)
    stub = _ZeroPurposesStub()
    page, _ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._go_step(2)
        wait_until(qapp, lambda: page._step == 2 and not page._loading)

        from PySide6.QtWidgets import QLabel

        btn = page.findChild(QPushButton, "selectAllProfessionalButton")
        assert btn is not None and btn.text() == "全选所有用途" and btn.isEnabled()
        btn.click()
        expected = ["drama", "text_code", "image", "video", "audio", "3d"]
        wait_until(
            qapp,
            lambda: not page._loading and stub.calls["set_purposes"] == [expected],
        )
        assert stub.calls["set_purposes"][-1] == ["drama", "text_code", "image", "video", "audio", "3d"]
        assert "light" not in stub.calls["set_purposes"][-1]
        btn = page.findChild(QPushButton, "selectAllProfessionalButton")
        assert btn is not None and btn.text() == "已全选所有用途" and not btn.isEnabled()
        labels = [label.text() for label in page.findChildren(QLabel)]
        assert "当前已选 6/6 项" in labels
        # 说明文案点明轻量体验是重复组合，不重复勾选。
        assert any("轻量体验" in text and "不重复" in text for text in labels)
        # 全选后仍有清空入口，不是死路。
        clear_btn = page.findChild(QPushButton, "clearAllProfessionalButton")
        assert clear_btn is not None and clear_btn.isEnabled()
        clear_btn.click()
        wait_until(
            qapp,
            lambda: (
                not page._loading
                and stub.calls["set_purposes"][-1] == []
                and "当前已选 0/6 项" in [label.text() for label in page.findChildren(QLabel)]
            ),
        )
        assert stub.calls["set_purposes"][-1] == []
        assert "当前已选 0/6 项" in [label.text() for label in page.findChildren(QLabel)]
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_selected_professional_purpose_can_be_cancelled_and_zero_blocks_next(qapp, life_paths, offline):
    container = _offline_container(life_paths)
    stub = _ZeroPurposesStub()
    page, ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._go_step(2)
        wait_until(qapp, lambda: page._step == 2 and not page._loading)

        page._toggle_purpose("image")
        wait_until(qapp, lambda: not page._loading and stub.calls["set_purposes"][-1] == ["image"])
        # 选中后用途卡按钮仍可点，文案提示可取消，不再把用户锁死。
        btn = page.findChild(QPushButton, "purposeToggleButton_image")
        assert btn is not None and btn.isEnabled() and "已选择" in btn.text()
        assert btn.toolTip()
        btn.click()

        # 取消到 0 项时显示说明并拦截下一步，不跳步。
        from PySide6.QtWidgets import QLabel

        wait_until(
            qapp,
            lambda: (
                not page._loading
                and stub.calls["set_purposes"][-1] == []
                and any("至少" in label.text() for label in page.findChildren(QLabel))
            ),
        )
        labels = [label.text() for label in page.findChildren(QLabel)]
        assert any("至少" in text and "选" in text for text in labels)
        page._on_next()
        qapp.processEvents()
        assert page._step == 2
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_trial_wizard_orders_choices_before_start_and_ready_models_first(qapp, life_paths, offline):
    container = _offline_container(life_paths)
    stub = StubOnboarding()
    page, _ctx = _make_page(container, stub)
    try:
        from PySide6.QtWidgets import QLabel, QWidget

        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        container.settings.update({"mode": "simple"})
        page._plan = make_plan()
        page._plan["models"] = list((page._plan.get("recommendations") or {}).get("models") or [])
        page._simple_phase = "done"
        page._trial_options = {
            "hardware": {"summary": "8GB 显存 · 32GB 内存"},
            "tiers": [
                {
                    "name": "轻松",
                    "recommended": True,
                    "configs": [
                        {
                            "id": "cfg-ready",
                            "name": "Qwen3-8B-GGUF",
                            "installed": True,
                            "size_gb": 5.0,
                            "predicted": {"tokens_per_sec": 30, "ttft_s": 1.2, "time_512_s": 17},
                        }
                    ],
                }
            ],
        }
        page._trial_state = {"run": {}, "upload": {}}
        page._render()
        qapp.processEvents()

        texts = [label.text() for label in page.findChildren(QLabel)]
        joined = "\n".join(texts)
        assert "先测再决定" not in joined
        assert "可选：实测多种文本模型" in joined
        assert "本次已选 / 已就绪模型" in joined

        # 按钮位于模型/档位勾选列表之后，且在结果/上传之前。
        def index_of_text(needle: str) -> int:
            for i in range(page.body.count()):
                w = page.body.itemAt(i).widget()
                if isinstance(w, QWidget) and any(lab.text() == needle for lab in w.findChildren(QLabel)):
                    return i
            return -1

        def index_of_start_button() -> int:
            btn = page.findChild(QPushButton, "trialStartButton")
            assert btn is not None
            for i in range(page.body.count()):
                w = page.body.itemAt(i).widget()
                if isinstance(w, QWidget) and btn in w.findChildren(QPushButton):
                    return i
            return -1

        ready_idx = index_of_text("本次已选 / 已就绪模型")
        tier_idx = index_of_text("轻松档")
        action_idx = index_of_start_button()
        header_idx = index_of_text("可选：实测多种文本模型")
        assert -1 not in (ready_idx, tier_idx, action_idx, header_idx)
        assert ready_idx < header_idx < tier_idx < action_idx
        assert page._trial_start_btn is not None and page._trial_start_btn.isEnabled()
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_simple_mode_trial_wizard_only_shows_problems_not_positive_status(qapp, life_paths, offline):
    container = _offline_container(life_paths)
    stub = StubOnboarding()
    page, _ctx = _make_page(container, stub)
    try:
        from PySide6.QtWidgets import QLabel

        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        container.settings.update({"mode": "simple"})
        page._plan = make_plan()
        page._plan["models"] = list((page._plan.get("recommendations") or {}).get("models") or [])
        page._simple_phase = "done"
        easy_tier = {
            "id": "easy",
            "name": "轻松",
            "recommended": True,
            "resource_label": "全量驻留显存",
            "resource_tone": "green",
            "tagline": "轻量日常，即开即用",
            "configs": [
                {
                    "id": "cfg-easy",
                    "name": "Qwen3.5 4B",
                    "quant": "Q4_K_M",
                    "installed": True,
                    "size_gb": 2.9,
                    "fit": {"resource_label": "全量驻留显存", "resource_tone": "green"},
                    "predicted": {"tokens_per_sec": 30, "ttft_s": 1.2, "time_512_s": 17},
                    "prediction": {"confidence": "estimated"},
                    "generation_summary": "轻量日常",
                    "community": {"samples": 5, "avg_tokens_per_sec": 28, "avg_ttft_s": 1.0},
                }
            ],
            "bundles": [
                {
                    "category": "image",
                    "name": "Stable Diffusion XL Base 1.0",
                    "resource_label": "内存卸载 · 不写盘",
                    "generation_summary": "图像生成特点",
                }
            ],
        }
        warning_tier = {
            "id": "extreme",
            "name": "榨干",
            "resource_label": "可能写入磁盘（SSD 流式）",
            "resource_tone": "amber",
            "configs": [
                {
                    "id": "cfg-extreme",
                    "name": "Qwen4 35B",
                    "installed": False,
                    "size_gb": 20.0,
                    "fit": {"resource_label": "可能写入磁盘（SSD 流式）", "resource_tone": "amber"},
                    "predicted": {"tokens_per_sec": 5, "ttft_s": 1.5, "time_512_s": 80},
                }
            ],
        }
        page._trial_options = {"hardware": {"summary": "8GB 显存 · 32GB 内存"}, "tiers": [easy_tier, warning_tier]}
        page._trial_state = {"run": {}, "upload": {}}
        page._render()
        qapp.processEvents()

        joined = "\n".join(label.text() for label in page.findChildren(QLabel))
        # 简单模式：没问题的正向状态/配套明细/生成特点全部不显示。
        assert "全量驻留显存" not in joined
        assert "内存卸载 · 不写盘" not in joined
        assert "Stable Diffusion XL" not in joined
        assert "生成特点" not in joined
        assert "轻量日常，即开即用" not in joined
        assert "预测 = 基于当前硬件" not in joined
        assert "社区实测均值" not in joined
        assert "首 token" not in joined
        # 仍保留选择所需的最短信息与真正的风险提示。
        assert "可选：实测多种文本模型" in joined
        assert "Qwen3.5 4B" in joined
        assert "预计约 30 tokens/s" in joined
        assert "Qwen4 35B" in joined
        assert "需下载 20 GB" in joined
        # 简单模式只保留人话风险提示，去掉 SSD 流式等术语。
        assert "可能写入磁盘" in joined
        assert "SSD 流式" not in joined

        # 专业模式保留完整档位徽标、配套模型与生成特点。
        card = page._trial_tier_card(easy_tier, {}, running=False, simple=False)
        pro_texts = "\n".join(label.text() for label in card.findChildren(QLabel))
        assert "全量驻留显存" in pro_texts
        assert "内存卸载 · 不写盘" in pro_texts
        assert "配套模型" in pro_texts
        assert "生成特点" in pro_texts
        card.deleteLater()
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_personalized_advice_card_shows_h3_nvfp4_zero_write_on_8_32_and_spill_on_8_16(qapp):
    from PySide6.QtWidgets import QLabel

    from local_ai_hub.desktop.hardware_advice import PersonalizedAdviceCard
    from local_ai_hub.personalized import build_personal_recommendation
    from tests.test_personalized import _gpu, _hw

    def card_text(ram: float) -> str:
        hw = _hw([_gpu("NVIDIA GeForce RTX 5060 Laptop GPU", "nvidia", 8.0)], ram=ram, disk=300.0)
        card = PersonalizedAdviceCard(build_personal_recommendation(hw), simple=False)
        try:
            return "\n".join(lab.text() for lab in card.findChildren(QLabel))
        finally:
            card.deleteLater()

    text32 = card_text(31.4)
    assert "MiniMax H3 Ref2VA 33B NVFP4" in text32
    assert "NVFP4 + turbo LoRA + tela" in text32
    assert "零写盘" in text32 and "tela" in text32
    text16 = card_text(16.0)
    assert "MiniMax H3 Ref2VA 33B NVFP4" in text16
    assert "每镜约 6GB 写盘" in text16
    assert "LTX-Video 2B（草稿备选）" in text16


def test_select_all_professional_falls_back_to_light_when_only_option(qapp, life_paths, offline):
    container = _offline_container(life_paths)
    stub = StubOnboarding()
    page, _ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._plan = {"purposes": [{"id": "light", "name": "轻量体验（低配友好）"}]}
        assert page._professional_bulk_purpose_ids() == ["light"]
        page._select_all_professional_purposes()
        wait_until(qapp, lambda: not page._loading and stub.calls["set_purposes"] == [["light"]])
        assert stub.calls["set_purposes"][-1] == ["light"]
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_failed_component_retry_only_reruns_failed(qapp, life_paths, offline):
    status = [
        {
            "component_id": "text",
            "component_title": "文本模型",
            "deployment_id": "d1",
            "model_id": "qwen3-0.6b",
            "model_name": "Qwen3 0.6B",
            "status": "failed",
            "progress": 60,
            "current_stage": "download",
            "error": "network reset",
            "hint": "网络超时，建议换镜像/代理后重试",
            "logs": "download timed out",
            "resumed_from": "",
            "paused": False,
        },
        {
            "component_id": "image",
            "component_title": "图像模型",
            "deployment_id": "d2",
            "model_id": "sdxl-local",
            "model_name": "本机 SDXL",
            "status": "succeeded",
            "progress": 100,
            "current_stage": "verify",
            "error": None,
            "hint": "",
            "logs": "",
            "resumed_from": "",
            "paused": False,
        },
    ]
    container = _offline_container(life_paths)
    stub = StubOnboarding(deploy_status=status)
    page, ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._go_step(4)
        wait_until(qapp, lambda: page._step == 4 and not page._loading)

        retry_buttons = [b for b in page.findChildren(QPushButton) if b.text() == "重试"]
        assert len(retry_buttons) == 1, "only the failed component offers a retry button"
        retry_buttons[0].click()
        wait_until(qapp, lambda: not page._loading)
        retry_call = stub.calls["deploy"][-1]
        assert retry_call["component_id"] == "text"
        # 已成功的图像组件没有被重新提交。
        assert all(c["component_id"] != "image" for c in stub.calls["deploy"])
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_pause_and_cancel_call_service(qapp, life_paths, offline):
    status = [
        {
            "component_id": "text",
            "component_title": "文本模型",
            "deployment_id": "d1",
            "model_id": "qwen3-0.6b",
            "model_name": "Qwen3 0.6B",
            "status": "running",
            "progress": 30,
            "current_stage": "download",
            "error": None,
            "hint": "",
            "logs": "",
            "resumed_from": "",
            "paused": False,
        },
    ]
    container = _offline_container(life_paths)
    stub = StubOnboarding(deploy_status=status)
    page, ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._go_step(4)
        wait_until(qapp, lambda: page._step == 4 and not page._loading)

        pause_btn = next(b for b in page.findChildren(QPushButton) if b.text() == "暂停")
        pause_btn.click()
        wait_until(qapp, lambda: not page._loading)
        assert stub.calls["pause"][-1] == "text"

        cancel_btn = next(b for b in page.findChildren(QPushButton) if b.text() == "取消")
        cancel_btn.click()
        wait_until(qapp, lambda: not page._loading)
        assert stub.calls["cancel"][-1] == "text"
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_paused_component_offers_resume(qapp, life_paths, offline):
    status = [
        {
            "component_id": "text",
            "component_title": "文本模型",
            "deployment_id": "d1",
            "model_id": "qwen3-0.6b",
            "model_name": "Qwen3 0.6B",
            "status": "paused",
            "progress": 45,
            "current_stage": "download",
            "error": None,
            "hint": "",
            "logs": "",
            "resumed_from": "",
            "paused": True,
        },
    ]
    container = _offline_container(life_paths)
    stub = StubOnboarding(deploy_status=status)
    page, _ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._go_step(4)
        wait_until(qapp, lambda: page._step == 4 and not page._loading)

        resume_btn = next(b for b in page.findChildren(QPushButton) if b.text() == "继续")
        resume_btn.click()
        wait_until(qapp, lambda: not page._loading)
        # 暂停任务走 engine.resume 续跑，不重复提交新任务。
        assert stub.calls["resume"][-1] == "text"
        assert all(c["component_id"] != "text" for c in stub.calls["deploy"])
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_cancelled_component_offers_restart(qapp, life_paths, offline):
    status = [
        {
            "component_id": "image",
            "component_title": "图像模型",
            "deployment_id": "d2",
            "model_id": "sdxl-local",
            "model_name": "本机 SDXL",
            "status": "cancelled",
            "progress": 20,
            "current_stage": "download",
            "error": None,
            "hint": "",
            "logs": "",
            "resumed_from": "",
            "paused": False,
        },
    ]
    container = _offline_container(life_paths)
    stub = StubOnboarding(deploy_status=status)
    page, _ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._go_step(4)
        wait_until(qapp, lambda: page._step == 4 and not page._loading)

        restart_btn = next(b for b in page.findChildren(QPushButton) if b.text() == "重新开始")
        restart_btn.click()
        wait_until(qapp, lambda: not page._loading)
        # 取消后重新开始复用 deploy(component_id=...)，不调 resume。
        assert stub.calls["deploy"][-1]["component_id"] == "image"
        assert "resume" not in stub.calls
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_failed_component_row_shows_error_hint_and_retry(qapp, life_paths, offline):
    # 创建失败、没有 deployment 记录的组件：服务侧以 failed 行回传原因与建议。
    status = [
        {
            "component_id": "text",
            "component_title": "文本模型",
            "deployment_id": "",
            "model_id": "qwen3-0.6b",
            "model_name": "Qwen3 0.6B",
            "status": "failed",
            "progress": 0,
            "current_stage": None,
            "error": "network reset",
            "hint": "网络超时，建议换镜像/代理后重试",
            "logs": "",
            "resumed_from": "",
            "paused": False,
        },
    ]
    container = _offline_container(life_paths)
    stub = StubOnboarding(deploy_status=status)
    page, _ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._go_step(4)
        wait_until(qapp, lambda: page._step == 4 and not page._loading)

        from PySide6.QtWidgets import QLabel

        joined = "\n".join(lab.text() for lab in page.findChildren(QLabel))
        # 失败行内必须展示具体组件名、失败原因与下一步建议，不能只给 toast 失败条数。
        assert "Qwen3 0.6B" in joined
        assert "network reset" in joined
        assert "网络超时，建议换镜像/代理后重试" in joined

        retry_btn = next(b for b in page.findChildren(QPushButton) if b.text() == "重试")
        retry_btn.click()
        wait_until(qapp, lambda: not page._loading)
        assert stub.calls["deploy"][-1]["component_id"] == "text"
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_missing_tool_shows_install_info_and_recheck_loop(qapp, life_paths, offline):
    container = _offline_container(life_paths)
    stub = StubOnboarding()
    page, ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._go_step(3)
        wait_until(qapp, lambda: page._step == 3 and not page._loading)

        texts = [b.text() for b in page.findChildren(QPushButton)]
        assert "我已安装，重新检测" in texts
        # 安装命令 / 官网 / 需管理员提示都渲染在工具卡片上。
        from PySide6.QtWidgets import QLabel

        rendered = " ".join(lbl.text() for lbl in page.findChildren(QLabel))
        assert "winget install --id Git.Git -e" in rendered
        assert "需管理员权限" in rendered

        recheck_btn = next(b for b in page.findChildren(QPushButton) if b.text() == "我已安装，重新检测")
        recheck_btn.click()
        wait_until(qapp, lambda: not page._loading)
        # 重新检测按工具 id 闭环调用。
        assert stub.calls["recheck"][-1] == "git"
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_plan_save_export_import_restore(qapp, life_paths, offline, monkeypatch, tmp_path):
    export_file = tmp_path / "plan_export.json"
    import_file = tmp_path / "plan_import.json"
    monkeypatch.setattr(
        "PySide6.QtWidgets.QFileDialog.getSaveFileName",
        staticmethod(lambda *a, **k: (str(export_file), "")),
    )
    monkeypatch.setattr(
        "PySide6.QtWidgets.QFileDialog.getOpenFileName",
        staticmethod(lambda *a, **k: (str(import_file), "")),
    )

    container = _offline_container(life_paths)
    stub = StubOnboarding()
    page, ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._go_step(3)
        wait_until(qapp, lambda: page._step == 3 and not page._loading)

        page._save_plan()
        wait_until(qapp, lambda: not page._loading)
        assert stub.calls["save_plan"]

        page._export_plan()
        wait_until(qapp, lambda: not page._loading)
        assert export_file.is_file()
        exported = json.loads(export_file.read_text(encoding="utf-8"))
        assert exported["plan"]["plan_id"] == "plan-abc123"

        import_file.write_text(json.dumps(exported, ensure_ascii=False), encoding="utf-8")
        page._import_plan()
        wait_until(qapp, lambda: not page._loading)
        assert stub.calls["import_plan"][-1]["plan"]["plan_id"] == "plan-abc123"

        page._restore_plan()
        wait_until(qapp, lambda: not page._loading)
        assert stub.calls["restore_plan"]
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_pure_cpu_environment_renders_without_crash(qapp, life_paths, offline):
    from tests.lifecycle.conftest import make_hardware

    cpu_container = AppContainer(life_paths, hardware=StubHardwareDetector(make_hardware(has_cuda=False)))
    cpu_container.settings.update({"mode": "complex", "scan": {"extra_roots": [], "probe_network": False}})
    cpu_container.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    stub = StubOnboarding()
    cpu_container.onboarding = stub  # type: ignore[method-assign]
    ctx = FakeCtx()
    page = OnboardingPage(cpu_container, ctx)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        for step in range(1, 6):
            page._go_step(step)
            wait_until(qapp, lambda s=step: page._step == s and not page._loading)
        # 纯 CPU 场景：兼容徽标应落 degraded/unsupported/local 之一，且不抛异常。
        compat = (page._detected or {}).get("compatibility") or {}
        assert compat.get("level") in {"degraded", "unsupported", "local", None}
    finally:
        page.deleteLater()
        qapp.processEvents()
        cpu_container.close()


def test_chinese_data_dir_renders_without_crash(qapp, tmp_path, offline, monkeypatch):
    from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths

    chinese_dir = tmp_path / "中文目录"
    paths = LifecyclePaths.resolve(data_dir=chinese_dir)
    container = AppContainer(paths, hardware=StubHardwareDetector())
    container.settings.update({"mode": "complex", "scan": {"extra_roots": [], "probe_network": False}})
    container.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    stub = StubOnboarding()
    container.onboarding = stub  # type: ignore[method-assign]
    ctx = FakeCtx()
    page = OnboardingPage(container, ctx)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        for step in range(1, 6):
            page._go_step(step)
            wait_until(qapp, lambda s=step: page._step == s and not page._loading)
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


# ---------------------------------------------------- real-service integration
def test_real_service_plan_renders_model_name_and_choices(qapp, life_paths, offline, monkeypatch):
    """Exercise the real OnboardingService (not the stub) through purpose → plan rendering.

    Guards the contract between the service's ``recommendations.models`` payload
    and the page's model card: the selected model name/size/fit and the option
    rows must actually render, not just exist in the dict.
    """

    from PySide6.QtWidgets import QLabel

    from local_ai_hub.lifecycle.services.onboarding import OnboardingService

    monkeypatch.setattr(OnboardingService, "_detect_extra_tools", lambda self, toolchain: [])
    container = _offline_container(life_paths)
    ctx = FakeCtx()
    page = OnboardingPage(container, ctx)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._begin()
        wait_until(qapp, lambda: page._step == 1 and not page._loading)

        page._go_step(2)
        wait_until(qapp, lambda: page._step == 2 and not page._loading)
        page._toggle_purpose("text_code")
        wait_until(qapp, lambda: not page._loading and container.onboarding.state()["purposes"] == ["text_code"])

        page._go_step(3)
        wait_until(qapp, lambda: page._step == 3 and page._plan is not None and not page._loading)
        recs = page._plan_models()
        assert recs, "recommendations.models should not be empty"
        text_rec = next(r for r in recs if r["component_id"] == "text")
        assert text_rec["status"] == "deploy"
        assert text_rec["selected"] and text_rec["selected"].get("name")
        assert text_rec["options"], "option rows need full options so the user can adjust/skip"
        assert text_rec["compat"]["status"] in {"supported", "degraded", "unsupported"}

        texts = [w.text() for w in page.findChildren(QLabel)]
        joined = "\n".join(texts)
        assert str(text_rec["selected"]["name"]) in joined
        buttons = [b.text() for b in page.findChildren(QPushButton)]
        assert any("已选择" in t for t in buttons)
        assert any("选择" in t and "已选择" not in t for t in buttons)
        assert any("暂时跳过" in t for t in buttons)
        # 切换档位后页面拿到新计划（真实服务重算，plan_id 变化）。
        plan_before = page._plan.get("plan_id")
        page._select_tier("reuse")
        wait_until(qapp, lambda: not page._loading and container.onboarding.state()["tier_choice"] == "reuse")
        page._go_step(3)
        wait_until(qapp, lambda: page._step == 3 and page._plan is not None and not page._loading)
        assert page._plan.get("plan_id") != plan_before
        reuse_rec = next(r for r in page._plan_models() if r["component_id"] == "text")
        assert reuse_rec["selected"] is None and reuse_rec["status"] in {"manual", "unavailable"}
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


# ------------------------------------------- purpose cards: real detection states
def _badge_texts(page) -> list[str]:
    from PySide6.QtWidgets import QLabel

    return [w.text() for w in page.findChildren(QLabel) if w.property("role") == "badge"]


def test_purpose_cards_show_real_detection_states(qapp, life_paths, offline):
    """本机已就绪的模型必须标绿「复用本机」；缺失工具标「未安装」；不再用 ○ 暗示未检测。"""

    from PySide6.QtWidgets import QLabel

    container = _offline_container(life_paths)
    stub = StubOnboarding()
    page, ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._go_step(2)
        wait_until(qapp, lambda: page._step == 2 and not page._loading)

        badges = _badge_texts(page)
        texts = [w.text() for w in page.findChildren(QLabel)]
        joined = "\n".join(texts)

        # 本机已有的模型 → 绿色「本机已就绪（复用本机）」
        assert any(t == "✓ 文本大模型 · 本机已就绪（复用本机）" for t in badges), badges
        # 待下载 → 明确 ↓ 待一键部署，可选组件带（可选）
        assert any(t == "↓ 图像生成 / 编辑 · 待一键部署" for t in badges), badges
        assert any(t == "↓ 音频模型 · 待一键部署（可选）" for t in badges), badges
        # 工具显示真实检测态
        assert any(t == "✓ comfyui 已检测" for t in badges), badges
        assert any(t == "✓ ffmpeg 已检测" for t in badges), badges
        assert any(t == "! ollama 未安装" for t in badges), badges
        # 可选且未安装的工具组件
        assert any(t == "! Blender · 未安装（可选）" for t in badges), badges
        # 3D 组件需手动安装
        assert any(t == "! 3D 模型 · 需手动安装" for t in badges), badges
        # 旧版误导性的 ○（把 optional 当未检测）必须消失
        assert not any(t.startswith("○ ") for t in badges)

        # 顶部图例 + 本机检测摘要 + 未安装工具 + 重新检测按钮
        assert "图例：" in joined
        assert "本机已就绪 / 已安装（直接复用，不下载）" in joined
        assert "模型类 1 类已就绪" in joined and "工具 3/5 就绪" in joined
        assert "未安装工具：ollama、git" in joined
        assert any(b.text() == "重新检测本机" for b in page.findChildren(QPushButton))
        # 已就绪的用途卡提示将复用本机已有资产，无需下载
        assert any("将复用本机已有 1 项，无需下载" in t for t in texts), texts[:20]

        # tooltip 带真实路径 / 安装命令
        comfy = next(w for w in page.findChildren(QLabel) if w.text() == "✓ comfyui 已检测")
        assert "D:\\ComfyUI" in comfy.toolTip()
        ollama = next(w for w in page.findChildren(QLabel) if w.text() == "! ollama 未安装")
        assert "winget install --id Ollama.Ollama -e" in ollama.toolTip()

        # 选中 drama 后，顶部出现「将复用本机已有 N 项，无需下载」徽标
        page._toggle_purpose("drama")
        wait_until(qapp, lambda: not page._loading and stub.state()["purposes"] == ["drama"])
        assert any(t == "✓ 将复用本机已有 1 项，无需下载" for t in _badge_texts(page))
        assert any(t == "↓ 待一键部署 2 项" for t in _badge_texts(page))
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_purpose_step_recheck_button_refreshes_detection(qapp, life_paths, offline):
    container = _offline_container(life_paths)
    stub = StubOnboarding()
    page, ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._go_step(2)
        wait_until(qapp, lambda: page._step == 2 and not page._loading)

        calls: list[bool] = []
        orig_detect = stub.detect

        def _detect(refresh: bool = False) -> dict[str, Any]:
            calls.append(bool(refresh))
            if refresh:
                # 模拟用户装好 Ollama 后点「重新检测本机」
                stub._plan["detection"] = {
                    **stub._plan["detection"],
                    "tools_ready": 4,
                    "missing_tools": [{"id": "git", "name": "Git", "status": "missing"}],
                }
            return orig_detect(refresh=refresh)

        stub.detect = _detect  # type: ignore[method-assign]
        btn = next(b for b in page.findChildren(QPushButton) if b.text() == "重新检测本机")
        btn.click()
        wait_until(qapp, lambda: not page._loading and page._step == 2 and any("检测完成" in m for m, _ in ctx.toasts))
        assert calls and calls[-1] is True
        assert any("工具 4/5 就绪" in m for m, _ in ctx.toasts)
        from PySide6.QtWidgets import QLabel

        texts = [w.text() for w in page.findChildren(QLabel)]
        assert any("工具 4/5 就绪" in t for t in texts)
        assert not any("未安装工具：ollama、git" in t for t in texts)
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_purpose_badges_fallback_use_live_detection_not_required_flag(qapp, life_paths, offline):
    """旧服务/旧桩只给 id/title/required 时，页面按实时检测推断，不再把 optional 当「未检测」。"""

    legacy_plan = make_plan()
    legacy_plan["detection"] = {}
    legacy_plan["purposes"] = [
        {
            "id": "drama",
            "name": "AI 漫剧全套",
            "tagline": "t",
            "description": "d",
            "entry": {"key": "drama", "label": "打开 AI 漫剧"},
            "tools": ["ollama", "comfyui"],
            "components": [
                {"id": "text", "title": "文本大模型", "required": True},
                {"id": "audio", "title": "配音与字幕", "required": False},
                {"id": "blender", "title": "Blender", "required": False, "tool_id": "blender"},
            ],
            "selected": False,
        }
    ]
    detected = make_detected(
        tools=[
            {
                "id": "comfyui",
                "name": "ComfyUI",
                "status": "ready",
                "path": "D:\\ComfyUI",
                "detail": "已检测到 ComfyUI",
            },
            {"id": "ollama", "name": "Ollama", "status": "missing", "detail": "未检测到 Ollama"},
        ]
    )
    detected["models"] = [{"category": "text", "name": "Qwen3-8B-GGUF", "standalone": True, "size_gb": 5.0}]
    container = _offline_container(life_paths)
    stub = StubOnboarding(plan=legacy_plan, detected=detected)
    page, ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._go_step(2)
        wait_until(qapp, lambda: page._step == 2 and not page._loading)
        badges = _badge_texts(page)
        # 本机检测到 GGUF 文本模型 → 本机已就绪复用
        assert any(t == "✓ 文本大模型 · 本机已就绪（复用本机）" for t in badges), badges
        # 检测不到音频模型 → 待检测（不是 ○ 也不是 ✓）
        assert any(t == "? 配音与字幕 · 待检测（可选）" for t in badges), badges
        # 工具按 detected 实时推断
        assert any(t == "✓ comfyui 已检测" for t in badges), badges
        assert any(t == "! ollama 未安装" for t in badges), badges
        assert any(t == "! Blender · 未安装（可选）" for t in badges), badges
        assert not any(t.startswith("○ ") for t in badges)
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_real_service_purpose_cards_with_local_gguf_and_missing_ollama(qapp, life_paths, offline, monkeypatch):
    """真实服务 + 真检测结构：本机 GGUF 文本模型标「已就绪（复用本机）」，缺 Ollama 标「未安装」但不影响复用。"""

    from local_ai_hub.lifecycle.services.onboarding import OnboardingService

    monkeypatch.setattr(OnboardingService, "_detect_extra_tools", lambda self, toolchain: [])
    container = _offline_container(life_paths)
    canned = {
        "detected_at": "2026-12-21T00:00:00+00:00",
        "hardware": {},
        "tools": [
            {
                "id": "comfyui",
                "name": "ComfyUI",
                "status": "ready",
                "path": "D:\\ComfyUI",
                "version": "",
                "detail": "已检测到 ComfyUI",
                "install_hint": "",
            },
            {
                "id": "ffmpeg",
                "name": "FFmpeg",
                "status": "ready",
                "path": "C:\\ffmpeg\\bin\\ffmpeg.exe",
                "version": "7.1",
                "detail": "已检测到 FFmpeg",
                "install_hint": "",
            },
            {
                "id": "python",
                "name": "Python",
                "status": "ready",
                "path": "C:\\Python312\\python.exe",
                "version": "3.12",
                "detail": "",
                "install_hint": "",
            },
            {
                "id": "ollama",
                "name": "Ollama",
                "status": "missing",
                "path": None,
                "version": None,
                "detail": "未检测到 Ollama",
                "install_hint": "winget install --id Ollama.Ollama -e",
            },
        ],
        "models": [
            {
                "category": "text",
                "name": "Qwen3-8B-GGUF",
                "standalone": True,
                "size_gb": 5.2,
                "install_path": "E:\\llm\\Qwen3-8B-Q4_K_M.gguf",
            },
        ],
        "categories": [{"id": "text", "name": "文本大模型", "count": 1, "size_gb": 5.2}],
    }
    monkeypatch.setattr(container.onboarding, "detect", lambda refresh=False: canned)
    ctx = FakeCtx()
    page = OnboardingPage(container, ctx)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._go_step(2)
        wait_until(qapp, lambda: page._step == 2 and not page._loading)

        badges = _badge_texts(page)
        assert "✓ 文本大模型 · 本机已就绪（复用本机）" in badges, badges
        assert "✓ comfyui 已检测" in badges and "✓ ffmpeg 已检测" in badges, badges
        assert "! ollama 未安装" in badges, badges
        from PySide6.QtWidgets import QLabel

        joined = "\n".join(w.text() for w in page.findChildren(QLabel))
        assert "模型类 1 类已就绪" in joined and "工具 3/4 就绪" in joined
        assert "未安装工具：ollama" in joined
        assert "将复用本机已有 1 项，无需下载" in joined
        assert not any(t.startswith("○ ") for t in badges)
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


# ------------------------------------------- v0.30.5 disk-spill trial consent
def _trial_options_with_spill() -> dict[str, Any]:
    return {
        "hardware": {"summary": "8GB 显存 · 16GB 内存"},
        "tiers": [
            {
                "id": "easy",
                "name": "轻松",
                "recommended": True,
                "resource_label": "全量驻留显存",
                "resource_tone": "green",
                "configs": [
                    {
                        "id": "easy-safe",
                        "name": "Qwen3.5 4B",
                        "installed": True,
                        "size_gb": 2.9,
                        "fit": {
                            "resource_label": "全量驻留显存",
                            "resource_tone": "green",
                            "uses_disk_streaming": False,
                        },
                        "predicted": {"tokens_per_sec": 30, "ttft_s": 1.2, "time_512_s": 17},
                        "prediction": {"confidence": "estimated"},
                    }
                ],
            },
            {
                "id": "extreme",
                "name": "榨干",
                "resource_label": "可能写入磁盘（SSD 流式）",
                "resource_tone": "amber",
                "configs": [
                    {
                        "id": "extreme-spill",
                        "name": "Qwen4 35B",
                        "installed": True,
                        "size_gb": 20.0,
                        "fit": {
                            "resource_label": "可能写入磁盘（SSD 流式）",
                            "resource_tone": "amber",
                            "uses_disk_streaming": True,
                        },
                        "predicted": {"tokens_per_sec": 5, "ttft_s": 1.5, "time_512_s": 80},
                        "prediction": {"confidence": "estimated"},
                    }
                ],
            },
        ],
    }


def _render_trial_wizard(qapp, container, page, options):
    page._load()
    wait_until(qapp, lambda: page._loaded and not page._loading)
    container.settings.update({"mode": "simple"})
    page._plan = make_plan()
    page._plan["models"] = list((page._plan.get("recommendations") or {}).get("models") or [])
    page._simple_phase = "done"
    page._trial_options = options
    page._trial_state = {"run": {}, "upload": {}}
    page._render()
    qapp.processEvents()


def _trial_options_without_spill() -> dict[str, Any]:
    opts = _trial_options_with_spill()
    opts["tiers"] = [t for t in opts["tiers"] if t["id"] == "easy"]
    return opts


def test_trial_disk_spill_requires_explicit_ack_before_start(qapp, life_paths, offline):
    from PySide6.QtWidgets import QLabel

    container = _offline_container(life_paths)
    stub = StubOnboarding()
    page, ctx = _make_page(container, stub)
    try:
        _render_trial_wizard(qapp, container, page, _trial_options_with_spill())

        # 默认选中轻松档（不写盘）：没有任何额外交互，开始按钮可用。
        assert page._trial_checks.get("easy-safe") is True
        assert page._trial_disk_ack_cb is not None and page._trial_disk_ack_cb.isHidden()
        assert page._trial_start_btn is not None and page._trial_start_btn.isEnabled()

        # 勾选榨干档（真实 uses_disk_streaming=True）：状态徽标 + 一个短勾选框，无重复长说明。
        page._trial_toggle("extreme-spill", True)
        qapp.processEvents()
        labels = [lab.text() for lab in page.findChildren(QLabel)]
        # 除规划器状态徽标外，不出现额外的长风险说明；术语只出现在既有徽标里。
        for jargon in ("页面文件", "写入量", "持续写入"):
            assert all(jargon not in text for text in labels)
        # 勾选框本身是一句短白话，不堆术语。
        assert page._trial_disk_ack_cb is not None and not page._trial_disk_ack_cb.isHidden()
        assert page._trial_disk_ack_cb.text() == "我了解可能写入磁盘并变慢"
        for jargon in ("页面文件", "写入量", "持续写入"):
            assert jargon not in page._trial_disk_ack_cb.text()
        assert not page._trial_disk_ack_cb.isChecked()
        assert page._trial_start_btn is not None and not page._trial_start_btn.isEnabled()

        # 未确认时即使绕过禁用按钮直接触发开始，也必须阻止并提示。
        page._trial_start()
        qapp.processEvents()
        assert stub.calls["start_model_trials"] == []
        assert any("知情确认" in message for message, _tone in ctx.toasts)

        # 勾选确认后才能开始；调用后端时必须显式带 disk_write_ack=True。
        page._trial_disk_ack_cb.setChecked(True)
        qapp.processEvents()
        assert page._trial_start_btn.isEnabled()
        page._trial_start()
        wait_until(qapp, lambda: len(stub.calls["start_model_trials"]) == 1)
        call = stub.calls["start_model_trials"][0]
        assert "extreme-spill" in call["candidate_ids"]
        assert call["disk_write_ack"] is True
        assert page._trial_disk_ack is False
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_trial_without_disk_spill_keeps_original_flow_and_reset_on_change(qapp, life_paths, offline):
    from PySide6.QtWidgets import QLabel

    container = _offline_container(life_paths)
    stub = StubOnboarding()
    page, ctx = _make_page(container, stub)
    try:
        _render_trial_wizard(qapp, container, page, _trial_options_without_spill())

        # 只选不写盘的轻松档：无风险说明、无确认框，点击开始保持原有行为。
        joined = "\n".join(lab.text() for lab in page.findChildren(QLabel) if lab.isVisible())
        assert "可能写入磁盘" not in joined
        assert page._trial_disk_ack_cb is not None and page._trial_disk_ack_cb.isHidden()
        page._trial_start()
        wait_until(qapp, lambda: len(stub.calls["start_model_trials"]) == 1)
        wait_until(qapp, lambda: str((page._trial_state or {}).get("run", {}).get("status")) == "running")
        call = stub.calls["start_model_trials"][0]
        assert call["candidate_ids"] == ["easy-safe"]
        assert call["disk_write_ack"] is False
        assert not any("知情确认" in message for message, _tone in ctx.toasts)

        # 选择变化后旧确认不沿用：拒绝榨干档再重新勾选，必须重新确认。
        page._trial_options = _trial_options_with_spill()
        page._trial_state = {"run": {}, "upload": {}}
        page._render()
        qapp.processEvents()
        page._trial_toggle("extreme-spill", True)
        page._trial_disk_ack_cb.setChecked(True)
        qapp.processEvents()
        assert page._trial_disk_ack is True and page._trial_start_btn.isEnabled()
        page._trial_toggle("extreme-spill", False)
        qapp.processEvents()
        assert page._trial_disk_ack is False
        assert page._trial_disk_ack_cb.isHidden()
        assert page._trial_start_btn.isEnabled()
        page._trial_toggle("extreme-spill", True)
        qapp.processEvents()
        assert not page._trial_disk_ack_cb.isChecked()
        assert not page._trial_start_btn.isEnabled()
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_finish_page_keeps_actions_and_star_after_them(qapp, life_paths, offline):
    from PySide6.QtWidgets import QLabel, QWidget

    container = _offline_container(life_paths)
    stub = StubOnboarding()
    page, ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        container.settings.update({"mode": "complex"})
        page._step = 5
        page._render()
        qapp.processEvents()

        joined = "\n".join(lab.text() for lab in page.findChildren(QLabel))
        # 完成页不再出现与下方推荐/实测卡片自相矛盾的“0 个模型”空计数。
        assert "已检测模型 0 个" not in joined
        assert "0 个模型" not in joined

        texts = [b.text() for b in page.findChildren(QPushButton)]
        # 完成 / 打开模型库 / 回到总览 / 上一步功能都保留。
        assert "完成引导" in texts
        assert "打开模型库" in texts
        assert "回到总览" in texts
        assert any("上一步" in t for t in texts)

        def card_index(btn: QPushButton) -> int:
            for i in range(page.body.count()):
                w = page.body.itemAt(i).widget()
                if isinstance(w, QWidget) and btn in w.findChildren(QPushButton):
                    return i
            return -1

        finish = next(b for b in page.findChildren(QPushButton) if b.text() == "完成引导")
        star = page.findChild(QPushButton, "onboardingStarBtn")
        assert star is not None
        # Star 是次要可选项，排在完成动作之后，不抢完成按钮位置。
        assert card_index(finish) < card_index(star)
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_finish_page_has_single_primary_finish_entry(qapp, life_paths, offline):
    container = _offline_container(life_paths)
    stub = StubOnboarding()
    page, _ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)
        page._step = 5
        page._render()
        qapp.processEvents()

        finish_buttons = [b for b in page.findChildren(QPushButton) if b.text() == "完成引导"]
        # 完成页动作卡与 footer 不得重复渲染“完成引导”主入口，全局只能有一个。
        assert len(finish_buttons) == 1
        # footer 第 5 步不再渲染下一步主按钮。
        footer_texts = [b.text() for b in page.findChildren(QPushButton)]
        assert footer_texts.count("完成引导") == 1
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_stepper_hidden_when_steps_missing(qapp, life_paths, offline):
    from PySide6.QtWidgets import QFrame

    container = _offline_container(life_paths)
    stub = StubOnboarding()
    page, _ctx = _make_page(container, stub)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded and not page._loading)

        # 正常步骤清单：步骤条存在 chip。
        normal = page._build_stepper()
        qapp.processEvents()
        assert len(normal.findChildren(QFrame)) > 0

        # 步骤清单为空/缺失：不渲染空 Card，避免留下 22px 空色带。
        page._state["steps"] = []
        empty = page._build_stepper()
        qapp.processEvents()
        assert empty.findChildren(QFrame) == []
        assert empty.findChildren(QPushButton) == []
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()
