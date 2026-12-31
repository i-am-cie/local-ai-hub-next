"""First-run onboarding: detect local AI assets, pick a route, plan and deploy.

The onboarding service strings together three existing capabilities:

* ``DiscoveryService`` / ``toolchain`` — what is already installed on this machine;
* ``Recommender`` / ``ModelCatalog`` — what is worth downloading for this hardware;
* ``DeploymentEngine`` — deploy the missing pieces with the 7-stage pipeline.

Everything is persisted to ``<data_dir>/onboarding.json`` so the desktop wizard can
resume where the user left off and decide whether to open on first launch.
"""

from __future__ import annotations

import contextlib
import copy
import glob
import hashlib
import json
import os
import shutil
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from local_ai_hub import benchmark as bench
from local_ai_hub import model_trials as trials
from local_ai_hub.config import APP_VERSION
from local_ai_hub.h3_reference import (
    H3_INT8_LEGACY_NOTE,
    H3_NVFP4_MEASURED_NOTE,
    H3_NVFP4_QUANT,
    H3_RAM16_WARNING,
    h3_display_name,
    h3_local_note,
    h3_variant,
)
from local_ai_hub.lifecycle.core.toolchain import find_ffmpeg
from local_ai_hub.lifecycle.services.onboarding_advisor import OnboardingAdvisor
from local_ai_hub.lifecycle.services.settings_service import configured_comfyui_endpoint

GUIDE_FILE = Path(__file__).resolve().parent.parent / "data" / "onboarding_guide.json"

# Download speed assumption kept in sync with the desktop preflight estimate.
ASSUMED_DOWNLOAD_MBPS = 40.0
PER_MODEL_OVERHEAD_MINUTES = 2.0

ONBOARDING_STEPS: list[dict[str, str]] = [
    {"id": "welcome", "title": "硬件体检"},
    {"id": "detect", "title": "本机检测"},
    {"id": "purpose", "title": "用途与档位"},
    {"id": "plan", "title": "推荐清单"},
    {"id": "install", "title": "一键安装"},
    {"id": "finish", "title": "开始使用"},
]

#: Sentinel meaning "the tier argument was not supplied" (distinct from None/auto).
_UNSET = object()

#: Legacy route -> fallback entry used when no purpose is selected.
FALLBACK_ROUTE_ENTRY: dict[str, tuple[str, str]] = {
    "drama": ("drama", "打开 AI 漫剧"),
    "text-coding": ("coding_tools", "接入编程工具"),
    "media": ("workbench", "打开工作台"),
    "light": ("assistant", "打开智能管家"),
    "custom": ("models", "打开模型库"),
}

TOOLCHAIN_ROLES: dict[str, dict[str, str]] = {
    "cuda": {"role": "GPU 加速驱动", "description": "NVIDIA 显卡驱动与 CUDA 运行库，所有 GPU 推理的基础。"},
    "python": {"role": "Python 运行时", "description": "平台用它创建隔离的模型虚拟环境并安装依赖。"},
    "git": {"role": "版本控制", "description": "拉取需要源码运行的模型仓库（如 3D 生成项目）。"},
    "ollama": {"role": "文本模型运行时", "description": "用一条命令拉取并运行文本模型，默认监听 127.0.0.1:11434。"},
    "comfyui": {
        "role": "图像 / 视频工作流引擎",
        "description": (
            "用节点工作流驱动图像、视频、超分等模型，默认监听 127.0.0.1:8188"
            "（可在「模式与开关 → 工作台配置」修改端口）。"
        ),
    },
    "venv": {"role": "模型隔离环境", "description": "3D 等 Python 模型各自使用独立虚拟环境，互不污染。"},
    "llama_cpp": {
        "role": "本地文本模型服务",
        "description": "把 GGUF 权重跑成 OpenAI 兼容服务（常见 127.0.0.1:8081）。",
    },
    "blender": {"role": "3D 建模与渲染", "description": "开源 3D 创作软件，可用 Python / MCP 脚本化驱动。"},
    "blender_mcp": {"role": "Blender MCP 桥接", "description": "让 AI 代理通过 MCP 直接操作 Blender 场景与渲染。"},
    "ffmpeg": {"role": "音视频处理", "description": "视频拼接、转码、抽帧与音频处理的基础工具。"},
    "node": {"role": "前端 / 工具运行时", "description": "运行 MCP 服务端与前端构建工具的 JavaScript 运行时。"},
    "comfyui_nodes": {
        "role": "ComfyUI 扩展节点",
        "description": "扩展工作流能力，例如 H3 运动上下文、漫剧三视图与 GGUF 加载。",
    },
}

DEFAULT_STATE: dict[str, Any] = {
    "status": "not_started",  # not_started | in_progress | completed | dismissed
    "route_id": "",
    "step": 0,
    "choices": {},
    "deployments": [],
    "started_at": None,
    "updated_at": None,
    "completed_at": None,
    "purposes": [],
    "tier": "",
    "tier_auto": True,
    "plan_saved_at": None,
    "plan_snapshot": None,
    "completed_forced": False,
    # 最近一次一键安装中创建失败（无 deployment 记录）的组件尝试；保留原因与
    # 修复建议，供向导组件行展示。重试成功后对应条目清除。
    "deploy_errors": [],
}


class OnboardingError(ValueError):
    """Invalid onboarding request."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def load_guide(path: Path | None = None) -> dict[str, Any]:
    """Load the curated asset knowledge base and route definitions."""

    target = Path(path) if path is not None else GUIDE_FILE
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("roles", [])
    data.setdefault("tools", {})
    data.setdefault("routes", [])
    data.setdefault("category_names", {})
    return data


UNKNOWN_ASSET_ROLE = "待归类的本地权重"
UNKNOWN_ASSET_DESCRIPTION = "未在内置说明表中匹配到用途，可在「模型库」查看路径与体积。"

_GUIDE_CACHE: dict[str, Any] | None = None


def _default_guide() -> dict[str, Any]:
    global _GUIDE_CACHE
    if _GUIDE_CACHE is None:
        _GUIDE_CACHE = load_guide()
    return _GUIDE_CACHE


def describe_asset(*parts: Any) -> dict[str, Any]:
    """Explain what a local asset (model / weight) is used for.

    Matches ``parts`` (name, model id, install path...) against the keyword
    table in ``onboarding_guide.json``.  Shared by the onboarding wizard, the
    model library page and the scan page so every view explains assets the same
    way.  Never raises; unknown assets get the fallback wording.
    """

    haystack = " ".join(str(p) for p in parts if p).lower()
    if haystack:
        for role in _default_guide().get("roles") or []:
            for keyword in role.get("keywords") or []:
                if keyword and str(keyword).lower() in haystack:
                    return {
                        "role_id": role.get("id") or "unknown",
                        "role": role.get("role") or UNKNOWN_ASSET_ROLE,
                        "subtype": role.get("subtype"),
                        "description": role.get("description") or "",
                        "usage": role.get("usage") or "",
                        "category": str(role.get("category") or ""),
                        "standalone": role.get("category") != "component",
                    }
    return {
        "role_id": "unknown",
        "role": UNKNOWN_ASSET_ROLE,
        "subtype": None,
        "description": UNKNOWN_ASSET_DESCRIPTION,
        "usage": "",
        "category": "",
        "standalone": False,
    }


class OnboardingService:
    """Guided environment setup: detect -> route -> components -> deploy -> finish."""

    CACHE_TTL_SECONDS = 20.0

    def __init__(self, container: Any, guide_path: Path | None = None):
        self.c = container
        self.paths = container.paths
        self.state_file = self.paths.data_dir / "onboarding.json"
        self.plan_file = self.paths.data_dir / "onboarding_plan.json"
        self._guide = load_guide(guide_path)
        self._advisor = OnboardingAdvisor(self._guide)
        self._lock = threading.RLock()
        self._detect_cache: tuple[float, dict[str, Any]] | None = None
        # Onboarding model trials: selected configs download/test sequentially in
        # one background thread and persist progress to disk for resumable UI.
        self._trials_file = self.paths.data_dir / trials.TRIAL_STATE_FILENAME
        self._trial_lock = threading.RLock()
        self._trial_thread: threading.Thread | None = None
        self._trial_cancel = threading.Event()
        self._trial_active_dep: str | None = None
        self._core_catalog: Any | None = None
        self._core_tiers: dict[str, Any] | None = None
        self._community_stats_cache: tuple[float, dict[str, dict[str, Any]]] | None = None
        self._community_rankings_cache: tuple[float, list[dict[str, Any]]] | None = None

    # ------------------------------------------------------------------ guide
    def guide(self) -> dict[str, Any]:
        return copy.deepcopy(self._guide)

    def category_names(self) -> dict[str, str]:
        return dict(self._guide.get("category_names") or {})

    @property
    def advisor(self) -> OnboardingAdvisor:
        return self._advisor

    def _route_def(self, route_id: str) -> dict[str, Any] | None:
        for route in self._guide.get("routes") or []:
            if str(route.get("id")) == str(route_id):
                return route
        return None

    # ------------------------------------------------------------- hardware
    def _hw_dict(self, hw: Any = None) -> dict[str, Any]:
        snap = hw if hw is not None else self.c.snapshot()
        acc = getattr(snap, "accelerator", None) or {}
        mem = getattr(snap, "memory", None) or {}
        gpus = getattr(snap, "gpus", None) or []
        gpu_name = acc.get("primary_gpu") or (gpus[0].get("name") if gpus else None)
        return {
            "has_cuda": bool(acc.get("has_cuda")),
            "vram_total_gb": float(acc.get("vram_total_gb") or 0.0),
            "ram_total_gb": float(mem.get("total_gb") or 0.0),
            "gpu_name": gpu_name,
            "tier_label": getattr(snap, "tier_label", ""),
            "detected_line": getattr(snap, "detected_line", ""),
            "personalized": getattr(snap, "personalized", {}) or {},
        }

    # ------------------------------------------------------------ tier utils
    def _normalize_tier(self, tier: Any) -> tuple[str, bool]:
        value = str(tier or "").strip()
        if value in {"", "auto"}:
            return "", True
        if self._advisor.tier_def(value) is None:
            raise OnboardingError(f"未知的模型档位：{tier}")
        return value, False

    def _route_id_for_purposes(self, purposes: list[str]) -> str:
        mapped: list[str] = []
        for pid in purposes:
            purpose = self._advisor.purpose_def(pid)
            rid = (purpose or {}).get("route_id")
            if rid:
                mapped.append(str(rid))
        return mapped[0] if mapped else "custom"

    def _migrate_in_progress(self, state: dict[str, Any]) -> None:
        if state["status"] in {"not_started", "dismissed", "completed"}:
            state["status"] = "in_progress"
            state["started_at"] = state.get("started_at") or _now()
            state["completed_at"] = None

    def _stale_deployment_keys(self, plan: dict[str, Any]) -> set[tuple[str, str]]:
        valid: set[tuple[str, str]] = set()
        for comp in plan.get("components") or []:
            selected = comp.get("selected") or {}
            model_id = str(selected.get("model_id") or "")
            if model_id:
                valid.add((str(comp.get("id")), model_id))
        return valid

    def _cancel_stale_deployments(self, state: dict[str, Any], purposes: list[str]) -> None:
        """Cancel queued/running/paused jobs no longer in the plan; drop stale records.

        ``state`` carries the *new* purposes/tier/choices, so the plan is
        computed against it (not the stale on-disk copy) to decide which jobs
        remain valid.
        """

        try:
            if purposes:
                plan = self.plan(purpose_ids=purposes, _state=state)
            elif state.get("route_id"):
                plan = self.plan(str(state.get("route_id")), _state=state)
            else:
                plan = None
        except OnboardingError:
            plan = None
        if plan is None:
            # Cannot determine the new selection: never cancel blindly.
            return
        valid = self._stale_deployment_keys(plan)

        kept: list[dict[str, Any]] = []
        for rec in state.get("deployments") or []:
            if not isinstance(rec, dict):
                continue
            cid = str(rec.get("component_id") or "")
            model_id = str(rec.get("model_id") or "")
            dep_id = str(rec.get("deployment_id") or "")
            if (cid, model_id) in valid:
                kept.append(rec)
                continue
            status = None
            try:
                dep = self.c.store.get_deployment(dep_id)
                status = str((dep or {}).get("status") or "")
            except Exception:  # noqa: BLE001 - missing record is treated as terminal
                dep = None
            if status in {"queued", "running", "paused"}:
                with contextlib.suppress(Exception):
                    self.c.engine.cancel(dep_id)
            # succeeded jobs are left installed but removed from the onboarding list.
        state["deployments"] = kept

    # ------------------------------------------------------------------ state
    def _load_state(self) -> dict[str, Any]:
        state = copy.deepcopy(DEFAULT_STATE)
        try:
            if self.state_file.is_file():
                raw = json.loads(self.state_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key in state:
                        if key in raw:
                            state[key] = raw[key]
        except (OSError, json.JSONDecodeError):
            pass
        if state.get("status") not in {"not_started", "in_progress", "completed", "dismissed"}:
            state["status"] = "not_started"
        if not isinstance(state.get("choices"), dict):
            state["choices"] = {}
        if not isinstance(state.get("deployments"), list):
            state["deployments"] = []
        if not isinstance(state.get("deploy_errors"), list):
            state["deploy_errors"] = []
        if not isinstance(state.get("purposes"), list):
            state["purposes"] = []
        state["purposes"] = [str(p) for p in state["purposes"] if p]
        state["tier"] = str(state.get("tier") or "")
        state["tier_auto"] = bool(state.get("tier_auto", True))
        try:
            state["step"] = max(0, min(len(ONBOARDING_STEPS) - 1, int(state.get("step") or 0)))
        except (TypeError, ValueError):
            state["step"] = 0
        return state

    def _save_state(self, state: dict[str, Any]) -> None:
        state["updated_at"] = _now()
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.state_file)

    # -- first-run flag sync -------------------------------------------------
    # 状态源优先级：``onboarding.json``（status/step/choices/purposes...）是唯一
    # 事实源；settings 里的 ``onboarding.first_run_done`` 只是为旧安装保留的“已展示
    # 一次”标记，避免老用户升级后再次弹向导。该标记**只**在用户明确选择（跳过/
    # 完成）时置位，重置时一并清空；首次自动打开向导时不落库。
    def _mark_first_run_done(self, done: bool) -> None:
        settings = getattr(self.c, "settings", None)
        setter = getattr(settings, "set_onboarding_first_run_done", None)
        if callable(setter):
            with contextlib.suppress(Exception):
                setter(done)

    def _next_steps(self, state: dict[str, Any], plan: dict[str, Any] | None) -> list[dict[str, Any]]:
        purposes = (plan or {}).get("selected_purpose_ids") or list(state.get("purposes") or [])
        entries = self._advisor.entries_for(purposes)
        if not entries:
            fb = FALLBACK_ROUTE_ENTRY.get(state.get("route_id") or "")
            if fb:
                entries = [{"key": fb[0], "label": fb[1], "page": fb[0], "reason": ""}]
        if not entries:
            entries = [{"key": "models", "label": "打开模型库", "page": "models", "reason": ""}]

        # Readiness per purpose: required components ready / succeeded / skipped.
        purpose_ready: dict[str, bool] = {}
        if plan:
            for pid in purposes:
                comps = [c for c in plan["components"] if pid in (c.get("purpose_ids") or [])]
                purpose_ready[pid] = (
                    all(c["status"] in {"ready", "skipped"} for c in comps if c.get("required")) if comps else True
                )
        for entry in entries:
            linked = [
                pid
                for pid in purposes
                if (self._advisor.purpose_def(pid) or {}).get("entry", {}).get("key") == entry["key"]
            ]
            if plan:
                entry["ready"] = all(purpose_ready.get(pid, True) for pid in linked) if linked else True
                entry["reason"] = "所需模型已就绪" if entry["ready"] else "还有模型未就绪"
            else:
                entry["ready"] = False
                entry["reason"] = ""
        return entries

    def _state_extras(self, state: dict[str, Any]) -> dict[str, Any]:
        hw_dict = self._hw_dict()
        rec_tier = self._advisor.recommended_tier(hw_dict)
        tier_id = self._advisor.effective_tier(state.get("tier") or "", bool(state.get("tier_auto", True)), hw_dict)
        plan: dict[str, Any] | None = None
        try:
            plan = self.plan()
        except OnboardingError:
            plan = None
        return {
            "purposes": list(state.get("purposes") or []),
            "tier": tier_id,
            "tier_choice": state.get("tier") or "",
            "tier_auto": bool(state.get("tier_auto", True)),
            "recommended_tier": rec_tier,
            "recommended_tier_id": rec_tier["id"],
            "personalized": hw_dict.get("personalized") or {},
            "detected_line": hw_dict.get("detected_line") or "",
            "next_steps": self._next_steps(state, plan),
        }

    def state(self) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
        state["steps"] = copy.deepcopy(ONBOARDING_STEPS)
        state["total_steps"] = len(ONBOARDING_STEPS)
        # should_auto_start：全新安装、向导尚未开始；needs_resume：向导进行中被
        # 中断（关窗/崩溃），下次启动应回到中断步骤续走。跳过/完成后两者均为 False。
        state["should_auto_start"] = state["status"] == "not_started"
        state["needs_resume"] = state["status"] == "in_progress"
        state["deploy_errors"] = list(state.get("deploy_errors") or [])
        state.update(self._state_extras(state))
        return state

    def should_auto_start(self) -> bool:
        """Fresh install, wizard has not started yet."""

        with self._lock:
            return self._load_state()["status"] == "not_started"

    def should_resume(self) -> bool:
        """Wizard was interrupted mid-flow; resume it on next launch."""

        with self._lock:
            return self._load_state()["status"] == "in_progress"

    def status(self) -> dict[str, Any]:
        state = self.state()
        return {
            "status": state["status"],
            "route_id": state["route_id"],
            "step": state["step"],
            "completed": state["status"] == "completed",
            "should_auto_start": state["should_auto_start"],
            "needs_resume": state["needs_resume"],
            "completed_at": state["completed_at"],
            "purposes": state.get("purposes"),
            "tier": state.get("tier"),
            "next_steps": state.get("next_steps"),
        }

    def start(self, route_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
            if state["status"] in {"not_started", "dismissed"}:
                state["status"] = "in_progress"
            if not state.get("started_at"):
                state["started_at"] = _now()
            state["completed_at"] = None
            if route_id is not None:
                self._validate_route(route_id)
                state["route_id"] = route_id
            self._save_state(state)
        return self.state()

    def set_step(self, step: int) -> dict[str, Any]:
        try:
            value = max(0, min(len(ONBOARDING_STEPS) - 1, int(step)))
        except (TypeError, ValueError) as exc:
            raise OnboardingError("步骤编号无效") from exc
        with self._lock:
            state = self._load_state()
            state["step"] = value
            if state["status"] in {"not_started", "dismissed"}:
                state["status"] = "in_progress"
                state["started_at"] = state.get("started_at") or _now()
            self._save_state(state)
        return self.state()

    # ------------------------------------------------------------ purposes
    def _tool_install_meta(self, tool_id: str) -> dict[str, Any]:
        meta = (self._guide.get("tools") or {}).get(tool_id) or {}
        install = meta.get("install") or {}
        return {
            "auto": bool(install.get("auto", False)),
            "requires_admin": bool(install.get("requires_admin", False)),
            "command": str(install.get("command") or ""),
            "url": str(install.get("url") or ""),
            "note": str(install.get("note") or ""),
        }

    def _tool_status_rows(self, detected: dict[str, Any], tool_ids: list[str]) -> list[dict[str, Any]]:
        """Per-tool detection rows for a purpose (status / path / version / install hint)."""

        rows: list[dict[str, Any]] = []
        guide_tools = self._guide.get("tools") or {}
        for tool_id in tool_ids:
            tid = str(tool_id)
            tool = self._tool_entry(detected, tid) or {}
            meta = guide_tools.get(tid) or {}
            status = str(tool.get("status") or "unknown")
            if status not in {"ready", "missing", "warn"}:
                status = "unknown"
            rows.append(
                {
                    "id": tid,
                    "name": str(meta.get("name") or tool.get("name") or tid),
                    "status": status,
                    "path": str(tool.get("path") or ""),
                    "version": str(tool.get("version") or ""),
                    "detail": str(tool.get("detail") or tool.get("install_hint") or meta.get("description") or ""),
                    "install": self._tool_install_meta(tid),
                }
            )
        return rows

    def _purpose_component_state(
        self,
        detected: dict[str, Any],
        hw: Any,
        tier_id: str,
        comp: dict[str, Any],
    ) -> dict[str, Any]:
        """Real detection state for one component of a purpose card (never guesses)."""

        category = str(comp.get("category") or "")
        tool_id = str(comp.get("tool_id") or "")
        title = str(comp.get("title") or comp.get("id") or "")
        required = bool(comp.get("required"))
        base: dict[str, Any] = {
            "id": comp.get("id"),
            "title": title,
            "required": required,
            "category": category,
            "tool_id": tool_id or None,
        }
        if tool_id:
            tool = self._tool_entry(detected, tool_id) or {}
            meta = (self._guide.get("tools") or {}).get(tool_id) or {}
            install = self._tool_install_meta(tool_id)
            if tool.get("status") == "ready":
                name = str(tool.get("name") or meta.get("name") or tool_id)
                bits = [f"复用本机 · {name}"]
                if tool.get("version"):
                    bits.append(f"版本 {tool.get('version')}")
                if tool.get("path"):
                    bits.append(str(tool.get("path")))
                if tool.get("detail"):
                    bits.append(str(tool.get("detail")))
                return {
                    **base,
                    "status": "ready_tool",
                    "ready": True,
                    "reuse": True,
                    "reuse_name": name,
                    "state_label": "本机已安装（复用本机）",
                    "detail": " · ".join(bits),
                    "install": install,
                }
            return {
                **base,
                "status": "missing_tool",
                "ready": False,
                "reuse": False,
                "state_label": "未安装",
                "detail": str(tool.get("detail") or tool.get("install_hint") or meta.get("description") or ""),
                "install": install,
            }

        local = self._local_models_for(detected, category)
        if local:
            best = local[0]
            name = str(best.get("display_name") or best.get("name") or "")
            bits = [f"复用本机 · {name}"]
            if best.get("size_gb"):
                bits.append(f"{float(best.get('size_gb') or 0):g} GB")
            note = str(best.get("recommendation_note") or "")
            if note:
                bits.append(note)
            if best.get("install_path"):
                bits.append(str(best.get("install_path")))
            if len(local) > 1:
                bits.append(f"同类共 {len(local)} 个")
            return {
                **base,
                "status": "ready",
                "ready": True,
                "reuse": True,
                "reuse_name": name,
                "reuse_count": len(local),
                "size_gb": best.get("size_gb"),
                "note": note,
                "warnings": list(best.get("warnings") or []),
                "state_label": "本机已就绪（复用本机）",
                "detail": " · ".join(bits),
            }

        options = self._catalog_options(category, hw, tier_id=tier_id)
        ranked = self._advisor.rank_catalog_options(options, tier_id) if options else []
        pick = self._advisor.pick_default([], ranked, tier_id) if ranked else None
        if pick and pick.get("usable"):
            return {
                **base,
                "status": "deploy",
                "ready": False,
                "reuse": False,
                "model_name": pick.get("name"),
                "model_id": pick.get("model_id"),
                "size_gb": pick.get("size_gb"),
                "fit": pick.get("fit"),
                "fit_label": pick.get("fit_label"),
                "compat_status": pick.get("compatibility") or "supported",
                "state_label": "待一键部署",
                "detail": f"将按所选档位下载：{pick.get('name')}",
            }
        if comp.get("manual_hint"):
            return {
                **base,
                "status": "manual",
                "ready": False,
                "reuse": False,
                "state_label": "需手动安装",
                "detail": str(comp.get("manual_hint") or ""),
            }
        if options:
            return {
                **base,
                "status": "unavailable",
                "ready": False,
                "reuse": False,
                "state_label": "暂无可用方案",
                "detail": str(comp.get("purpose") or "当前硬件/档位下暂无可用模型"),
            }
        return {
            **base,
            "status": "manual",
            "ready": False,
            "reuse": False,
            "state_label": "需手动安装",
            "detail": str(comp.get("purpose") or ""),
        }

    def detect_summary(self, detected: dict[str, Any] | None = None) -> dict[str, Any]:
        """Machine-level detection summary for the purpose step legend (real statuses only)."""

        data = detected or self.detect()
        tools = [t for t in (data.get("tools") or []) if isinstance(t, dict)]
        models = [m for m in (data.get("models") or []) if isinstance(m, dict)]
        cats = [c for c in (data.get("categories") or []) if isinstance(c, dict)]
        if not cats:
            names = self.category_names()
            buckets: dict[str, dict[str, Any]] = {}
            for model in models:
                cid = str(model.get("category") or "")
                bucket = buckets.setdefault(cid, {"id": cid, "name": names.get(cid, cid), "count": 0, "size_gb": 0.0})
                bucket["count"] += 1
                bucket["size_gb"] = round(float(bucket["size_gb"]) + float(model.get("size_gb") or 0.0), 2)
            cats = list(buckets.values())
        guide_tools = self._guide.get("tools") or {}
        missing_tools: list[dict[str, Any]] = []
        for tool in tools:
            if tool.get("status") == "ready":
                continue
            tid = str(tool.get("id") or "")
            meta = guide_tools.get(tid) or {}
            missing_tools.append(
                {
                    "id": tid,
                    "name": str(meta.get("name") or tool.get("name") or tid),
                    "status": str(tool.get("status") or "missing"),
                    "detail": str(tool.get("detail") or ""),
                    "install": self._tool_install_meta(tid),
                }
            )
        ready_tools = sum(1 for t in tools if t.get("status") == "ready")
        return {
            "detected_at": str(data.get("detected_at") or ""),
            "models_categories": [
                {
                    "id": c.get("id"),
                    "name": c.get("name"),
                    "count": int(c.get("count") or 0),
                    "size_gb": round(float(c.get("size_gb") or 0.0), 2),
                }
                for c in cats
            ],
            "models_categories_ready": len(cats),
            "models_count": len(models),
            "models_size_gb": round(sum(float(m.get("size_gb") or 0.0) for m in models), 2),
            "tools_ready": ready_tools,
            "tools_total": len(tools),
            "missing_tools": missing_tools,
            "tool_status": self._tool_status_rows(data, [str(t.get("id")) for t in tools if t.get("id")]),
        }

    def purposes(self) -> list[dict[str, Any]]:
        """List all guide purposes with real detection state per component and tool."""

        state = self._load_state()
        selected = set(state.get("purposes") or [])
        detected = self.detect()
        hw = self.c.snapshot()
        hw_dict = self._hw_dict(hw)
        tier_id = self._advisor.effective_tier(state.get("tier") or "", bool(state.get("tier_auto", True)), hw_dict)
        out: list[dict[str, Any]] = []
        for purpose in self._advisor.purpose_defs():
            tool_ids = [str(t) for t in purpose.get("tools") or []]
            tool_rows = self._tool_status_rows(detected, tool_ids)
            components = [
                self._purpose_component_state(detected, hw, tier_id, comp) for comp in purpose.get("components") or []
            ]
            ready = [c for c in components if c["ready"]]
            deploy_rows = [c for c in components if c["status"] == "deploy"]
            manual_rows = [c for c in components if c["status"] in {"manual", "missing_tool", "unavailable"}]
            download_gb = round(sum(float(c.get("size_gb") or 0.0) for c in deploy_rows), 2)
            out.append(
                {
                    "id": purpose.get("id"),
                    "name": purpose.get("name"),
                    "icon": purpose.get("icon"),
                    "tagline": purpose.get("tagline"),
                    "description": purpose.get("description"),
                    "entry": purpose.get("entry"),
                    "extra_entries": purpose.get("extra_entries") or [],
                    "tools": tool_ids,
                    "tool_status": tool_rows,
                    "components": components,
                    "selected": purpose.get("id") in selected,
                    "reuse_count": len(ready),
                    "deploy_count": len(deploy_rows),
                    "manual_count": len(manual_rows),
                    "summary": {
                        "components_total": len(components),
                        "components_ready": len(ready),
                        "reuse_count": len(ready),
                        "deploy_count": len(deploy_rows),
                        "manual_count": len(manual_rows),
                        "download_gb": download_gb,
                        "tools_total": len(tool_rows),
                        "tools_ready": sum(1 for t in tool_rows if t["status"] == "ready"),
                        "missing_tools": [t["id"] for t in tool_rows if t["status"] != "ready"],
                        "ready_titles": [str(c["title"]) for c in ready],
                        "pending_titles": [str(c["title"]) for c in components if not c["ready"] and c["required"]],
                    },
                }
            )
        return out

    def set_purposes(self, purpose_ids: list[str], tier: Any = _UNSET) -> dict[str, Any]:
        """Select one or more purposes (multi-select); optionally set the tier."""

        raw_ids = [str(p) for p in (purpose_ids or [])]
        for pid in raw_ids:
            if self._advisor.purpose_def(pid) is None:
                raise OnboardingError(f"未知的用途：{pid}")
        ordered = [pid for pid in self._advisor.purpose_ids() if pid in set(raw_ids)]

        with self._lock:
            state = self._load_state()
            tier_auto = bool(state.get("tier_auto", True))
            state_tier = state.get("tier") or ""
            if tier is not _UNSET:
                state_tier, tier_auto = self._normalize_tier(tier)

            same = (
                ordered == list(state.get("purposes") or [])
                and state_tier == (state.get("tier") or "")
                and tier_auto == bool(state.get("tier_auto", True))
            )
            if same:
                return self.state()

            state["purposes"] = ordered
            state["tier"] = state_tier
            state["tier_auto"] = tier_auto
            state["route_id"] = self._route_id_for_purposes(ordered)
            state["choices"] = {}
            self._cancel_stale_deployments(state, ordered)
            self._migrate_in_progress(state)
            self._save_state(state)
        return self.state()

    def set_tier(self, tier: Any) -> dict[str, Any]:
        """Set the model tier; None/"" / "auto" follows the hardware recommendation."""

        new_tier, new_auto = self._normalize_tier(tier)
        with self._lock:
            state = self._load_state()
            same = new_tier == (state.get("tier") or "") and new_auto == bool(state.get("tier_auto", True))
            if same:
                return self.state()
            state["tier"] = new_tier
            state["tier_auto"] = new_auto
            state["choices"] = {}
            self._cancel_stale_deployments(state, state.get("purposes") or [])
            self._migrate_in_progress(state)
            self._save_state(state)
        return self.state()

    def set_route(self, route_id: str) -> dict[str, Any]:
        self._validate_route(route_id)
        with self._lock:
            state = self._load_state()
            purposes = [] if route_id == "custom" else self._advisor.purposes_for_route(route_id)
            changed = route_id != state.get("route_id") or purposes != list(state.get("purposes") or [])
            state["route_id"] = route_id
            state["purposes"] = purposes
            if changed:
                state["choices"] = {}
                self._cancel_stale_deployments(state, purposes)
                state["deployments"] = []
            self._migrate_in_progress(state)
            self._save_state(state)
        return self.state()

    def set_choice(self, component_id: str, option_key: str | None) -> dict[str, Any]:
        component = str(component_id or "").strip()
        if not component:
            raise OnboardingError("缺少组件编号")
        key = str(option_key or "").strip()
        with self._lock:
            state = self._load_state()
            if key:
                state["choices"][component] = key
            else:
                state["choices"].pop(component, None)
            # A choice change can swap the selected model (or skip) for a
            # component: cancel and drop any deployment that no longer matches.
            self._cancel_stale_deployments(state, list(state.get("purposes") or []))
            self._save_state(state)
        return self.state()

    def skip(self) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
            state["status"] = "dismissed"
            self._save_state(state)
        # 用户明确选择跳过：这才把首启“已展示”标记落库。
        self._mark_first_run_done(True)
        return self.state()

    def complete(self, route_id: str | None = None, *, force: bool = False) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
            if route_id:
                self.set_route(route_id)
                state = self._load_state()

            blocking: list[dict[str, Any]] = []
            try:
                plan = self.plan()
                blocking = list(plan.get("blocking") or [])
            except OnboardingError:
                plan = None

            if blocking and not force:
                detail = "；".join(f"{b['title']}（{b['reason']}）" for b in blocking)
                raise OnboardingError(
                    f"还有 {len(blocking)} 项未完成：{detail}；可先完成这些项，或选择「跳过未完成项」强制完成"
                )

            state = self._load_state()
            state["status"] = "completed"
            state["step"] = len(ONBOARDING_STEPS) - 1
            state["completed_at"] = _now()
            state["started_at"] = state.get("started_at") or state["completed_at"]
            if force:
                state["completed_forced"] = True
            else:
                state.pop("completed_forced", None)
            self._save_state(state)
        # 用户明确选择完成：这才把首启“已展示”标记落库。
        self._mark_first_run_done(True)

        # Refresh model registration best-effort after finishing the wizard.
        with contextlib.suppress(Exception):
            self.c.engine.list_models()
        return self.state()

    def reset(self) -> dict[str, Any]:
        with self._lock:
            for path in (self.state_file, self.plan_file):
                if path.exists():
                    with contextlib.suppress(OSError):
                        path.unlink()
            self._save_state(copy.deepcopy(DEFAULT_STATE))
        self._detect_cache = None
        # 重置后两套状态源一起回到“未引导”：settings 标记同步清空，可重新进入引导。
        self._mark_first_run_done(False)
        return self.state()

    def _validate_route(self, route_id: str) -> dict[str, Any]:
        route = self._route_def(str(route_id))
        if route is None:
            raise OnboardingError(f"未知的引导路线：{route_id}")
        return route

    # ---------------------------------------------------------------- detection
    def _match_role(self, haystack: str) -> dict[str, Any] | None:
        for role in self._guide.get("roles") or []:
            for keyword in role.get("keywords") or []:
                if keyword and str(keyword).lower() in haystack:
                    return role
        return None

    def _annotate(self, item: dict[str, Any]) -> dict[str, Any]:
        # Match on the asset name and path only: ``runtime_model`` can be an inner
        # auxiliary file (e.g. ``mmproj-*.gguf``) that would misclassify the record.
        parts = (item.get("name"), item.get("model_id"), item.get("install_path"))
        haystack = " ".join(str(p) for p in parts if p).lower()
        role = self._match_role(haystack)
        info = describe_asset(*parts)
        return {
            "uid": item.get("uid"),
            "name": item.get("name") or item.get("model_id") or "未命名模型",
            "model_id": item.get("model_id"),
            "category": str(role.get("category")) if role else str(item.get("category") or "other"),
            "scanner_category": item.get("category"),
            "role_id": info["role_id"],
            "role": info["role"],
            "subtype": info.get("subtype"),
            "description": info["description"],
            "usage": info.get("usage") or "",
            "runtime": item.get("runtime"),
            "status": item.get("status"),
            "size_gb": float(item.get("size_gb") or 0.0),
            "install_path": item.get("install_path"),
            "standalone": bool(info.get("standalone")),
        }

    def _probe_network_enabled(self) -> bool:
        if os.environ.get("LAH_DISABLE_NETWORK"):
            return False
        try:
            settings = self.c.settings.get()
        except Exception:  # noqa: BLE001
            return False
        return bool((settings.get("scan") or {}).get("probe_network", True))

    def _detect_extra_tools(self, toolchain: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Detect the tools beyond the base toolchain (llama.cpp, Blender, ...)."""

        from local_ai_hub.lifecycle.deploy.runner import http_json

        guide_tools = self._guide.get("tools") or {}
        entries: list[dict[str, Any]] = []
        home = Path.home()
        probe = self._probe_network_enabled()

        def add(
            tool_id: str,
            status: str,
            path: str | None = None,
            detail: str = "",
            version: str | None = None,
            install_hint: str = "",
        ) -> None:
            meta = guide_tools.get(tool_id) or TOOLCHAIN_ROLES.get(tool_id) or {}
            entries.append(
                {
                    "id": tool_id,
                    "name": meta.get("name") or tool_id,
                    "role": meta.get("role") or "",
                    "description": meta.get("description") or "",
                    "status": status,
                    "path": path,
                    "version": version,
                    "detail": detail,
                    "install_hint": install_hint,
                }
            )

        # ---- llama.cpp (llama-server)
        llama_exe = shutil.which("llama-server")
        if not llama_exe:
            candidates: list[Path] = []
            for env_name in ("LAH_LLAMA_DIR", "LLAMA_CPP_DIR"):
                raw = os.environ.get(env_name)
                if raw:
                    candidates.append(Path(raw))
            tools_root = Path(os.environ["LAH_TOOLS_ROOT"]) if os.environ.get("LAH_TOOLS_ROOT") else home / "AItools"
            candidates.extend(
                [
                    tools_root / "llama.cpp",
                    Path.cwd() / "llama.cpp",
                    home / "llama.cpp",
                    home / "llama.cpp" / "build" / "bin",
                ]
            )
            for candidate in candidates:
                for name in ("llama-server.exe", "llama-server"):
                    if (candidate / name).is_file():
                        llama_exe = str(candidate / name)
                        break
                if llama_exe:
                    break

        llama_running = False
        llama_url = ""
        try:
            coding_cfg = (self.c.settings.get().get("coding_tools") or {}) if hasattr(self.c, "settings") else {}
            llama_url = str(coding_cfg.get("server_url") or "http://127.0.0.1:8081").rstrip("/")
        except Exception:  # noqa: BLE001
            llama_url = "http://127.0.0.1:8081"
        if probe and llama_url:
            try:
                data = http_json(llama_url + "/v1/models", timeout=0.8)
                llama_running = bool(data.get("data")) if isinstance(data, dict) else False
            except Exception:  # noqa: BLE001
                llama_running = False

        if llama_exe or llama_running:
            detail = (
                f"已检测到 llama-server：{llama_exe}"
                if llama_exe
                else "检测到正在运行的 llama-server（未找到可执行文件）"
            )
            if llama_running:
                detail += f" · 服务运行中（{llama_url}）"
            add("llama_cpp", "ready", llama_exe, detail)
        else:
            add(
                "llama_cpp",
                "missing",
                None,
                "未检测到 llama-server，可下载 llama.cpp 或用 Ollama 运行 GGUF 模型",
                install_hint="未检测到 llama-server：可装 Ollama 运行 GGUF，或从 github.com/ggml-org/llama.cpp 获取。",
            )

        # ---- Blender
        blender_exe = shutil.which("blender")
        if not blender_exe:
            tools_root = Path(os.environ["LAH_TOOLS_ROOT"]) if os.environ.get("LAH_TOOLS_ROOT") else home / "AItools"
            blender_candidates: list[Path] = []
            for env_name in ("LAH_BLENDER_DIR", "BLENDER_DIR"):
                raw = os.environ.get(env_name)
                if raw:
                    blender_candidates.append(Path(raw) / "blender.exe")
            blender_candidates.extend(
                [
                    tools_root / "Blender" / "blender.exe",
                    home / "Blender" / "blender.exe",
                ]
            )
            blender_candidates.extend(Path(p) for p in glob.glob("C:/Program Files/Blender Foundation/*/blender.exe"))
            for candidate in blender_candidates:
                if candidate.is_file():
                    blender_exe = str(candidate)
                    break
        if blender_exe:
            add("blender", "ready", blender_exe, f"已检测到 Blender：{blender_exe}")
        else:
            add(
                "blender",
                "missing",
                None,
                "未检测到 Blender，可到 blender.org 下载便携版",
                install_hint="未检测到 Blender：访问 blender.org 下载安装包/便携版（可选，不影响文本/图像模型）。",
            )

        # ---- blender-mcp
        # Reuse the same ExternalMcpService discovery as the external MCP page:
        # persisted setting > env > built-in > bounded common / fixed-drive
        # locations. Discovery only inspects directories; it never probes,
        # trusts or launches the install from here.
        mcp_dir = None
        try:
            detected_dir = self.c.external_mcp.blender_mcp_dir()
            if detected_dir is not None:
                mcp_dir = Path(detected_dir)
        except Exception:  # noqa: BLE001 - detection must fall back to missing
            mcp_dir = None
        if mcp_dir is not None:
            detail = f"已检测到 blender-mcp：{mcp_dir}"
            if probe:
                try:
                    ports = self.c.external_mcp.ports()
                    if ports.get("http_bridge"):
                        detail += " · HTTP 桥 127.0.0.1:8765 监听中"
                    if ports.get("blender_socket"):
                        detail += " · Blender addon 9876 监听中"
                except Exception:  # noqa: BLE001 - port probe is best-effort
                    pass
            add("blender_mcp", "ready", str(mcp_dir), detail)
        else:
            add(
                "blender_mcp",
                "missing",
                None,
                "未检测到 blender-mcp；需要让 AI 代理操作 Blender 时安装",
                install_hint="未检测到 blender-mcp：按 github.com/ahujasid/blender-mcp 说明安装桥接（可选）。",
            )

        # ---- ffmpeg / node
        ffmpeg_exe = find_ffmpeg()
        add(
            "ffmpeg",
            "ready" if ffmpeg_exe else "missing",
            ffmpeg_exe,
            f"已检测到 FFmpeg：{ffmpeg_exe}" if ffmpeg_exe else "未检测到 FFmpeg（视频拼接/转码/抽帧会用到）",
            install_hint="未检测到 FFmpeg：winget install -e --id Gyan.FFmpeg，或从 gyan.dev/ffmpeg/builds 下载。",
        )
        node_exe = shutil.which("node")
        if not node_exe:
            local = os.environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
            program_files = os.environ.get("PROGRAMFILES") or r"C:\Program Files"
            node_dirs = (Path(program_files) / "nodejs", Path(local) / "Programs" / "nodejs", home / "scoop" / "shims")
            for directory in node_dirs:
                candidate = directory / ("node.exe" if os.name == "nt" else "node")
                if candidate.is_file():
                    node_exe = str(candidate)
                    break
        add(
            "node",
            "ready" if node_exe else "missing",
            node_exe,
            f"已检测到 Node.js：{node_exe}" if node_exe else "未检测到 Node.js",
            install_hint="未检测到 Node.js：MCP 服务端/前端构建需要，从 nodejs.org 下载 LTS 安装包。",
        )

        # ---- ComfyUI custom nodes
        comfy_root = next(
            (Path(str(t.get("path"))) for t in toolchain if t.get("id") == "comfyui" and t.get("path")),
            None,
        )
        if comfy_root is not None:
            nodes_dir = comfy_root / "custom_nodes"
            node_names: list[str] = []
            if nodes_dir.is_dir():
                try:
                    for entry in sorted(os.scandir(nodes_dir), key=lambda e: e.name.lower()):
                        if entry.is_dir() and not entry.name.startswith((".", "__")):
                            node_names.append(entry.name)
                except OSError:
                    node_names = []
            if node_names:
                add("comfyui_nodes", "ready", str(nodes_dir), "已安装：" + "、".join(node_names))

        return entries

    def detect(self, refresh: bool = False) -> dict[str, Any]:
        """Return the hardware summary and everything already installed on this machine."""

        if not refresh and self._detect_cache is not None:
            cached_at, cached = self._detect_cache
            if time.time() - cached_at < self.CACHE_TTL_SECONDS:
                return copy.deepcopy(cached)

        hw = self.c.snapshot(refresh=refresh)
        try:
            last_scan = self.c.discovery.last_scan()
        except Exception:  # noqa: BLE001
            last_scan = None
        scan_errors: list[str] = []
        if refresh or last_scan is None:
            try:
                last_scan = self.c.discovery.scan()
            except Exception as exc:  # noqa: BLE001
                scan_errors.append(str(exc))
                last_scan = last_scan or {"items": [], "errors": []}
        scan_errors.extend(str(e) for e in (last_scan.get("errors") or []))
        try:
            toolchain = self.c.toolchain(refresh=refresh)
        except Exception:  # noqa: BLE001
            toolchain = []
        extra_tools = self._detect_extra_tools(toolchain)

        models = [self._annotate(item) for item in (last_scan.get("items") or []) if isinstance(item, dict)]
        models.sort(key=lambda m: (m["category"], -m["size_gb"], str(m["name"])))

        category_names = self.category_names()
        by_category: dict[str, dict[str, Any]] = {}
        for model in models:
            bucket = by_category.setdefault(
                model["category"],
                {
                    "id": model["category"],
                    "name": category_names.get(model["category"], model["category"]),
                    "count": 0,
                    "size_gb": 0.0,
                },
            )
            bucket["count"] += 1
            bucket["size_gb"] = round(float(bucket["size_gb"]) + float(model["size_gb"] or 0.0), 2)
        order = ["text", "image", "video", "upscale", "audio", "3d", "component"]
        categories = sorted(
            by_category.values(),
            key=lambda c: (order.index(c["id"]) if c["id"] in order else len(order), -c["count"]),
        )

        tools: list[dict[str, Any]] = []
        for item in toolchain:
            meta = TOOLCHAIN_ROLES.get(str(item.get("id")), {})
            tools.append(
                {
                    "id": item.get("id"),
                    "name": item.get("name"),
                    "role": meta.get("role", ""),
                    "description": meta.get("description", ""),
                    "status": item.get("status"),
                    "version": item.get("version"),
                    "path": item.get("path"),
                    "detail": item.get("detail") or "",
                    "install_hint": item.get("install_hint") or "",
                    "kind": item.get("kind") or "",
                }
            )
        # Service liveness hints (best effort, only when network probing is enabled).
        if self._probe_network_enabled():
            try:
                from local_ai_hub.lifecycle.deploy.runner import http_json, http_ok

                comfy_port, comfy_endpoint = configured_comfyui_endpoint(self.c.settings.get())
                comfy_up = http_ok(comfy_endpoint + "/system_stats", timeout=0.6)
                for tool in tools:
                    if tool["id"] == "comfyui" and comfy_up:
                        tool["detail"] = str(tool.get("detail") or "") + f" · 服务运行中（127.0.0.1:{comfy_port}）"
                try:
                    ollama_data = http_json("http://127.0.0.1:11434/api/tags", timeout=0.6)
                    running_names = [str(m.get("name") or "") for m in (ollama_data or {}).get("models") or []]
                    for tool in tools:
                        if tool["id"] == "ollama":
                            if running_names:
                                tool["status"] = "ready"
                            tool["detail"] = (
                                f"Ollama 服务运行中 · 已有 {len(running_names)} 个模型"
                                if running_names
                                else str(tool.get("detail") or "")
                            )
                except Exception:  # noqa: BLE001
                    pass
            except Exception:  # noqa: BLE001
                pass
        tools.extend(extra_tools)

        # Human-readable environment notes: which critical dependencies are
        # missing, and what the fallback path looks like. Best-effort, never fatal.
        notes: list[str] = []

        def _detected_tool(tool_id: str) -> dict[str, Any] | None:
            return next((t for t in tools if str(t.get("id")) == tool_id), None)

        cuda_entry = _detected_tool("cuda")
        if cuda_entry and cuda_entry.get("status") != "ready":
            notes.append("未检测到 NVIDIA CUDA GPU，将回退 CPU 推理；大模型与视频生成会明显变慢。")
        for tool_id, note_text in (
            ("ollama", "未安装 Ollama：文本模型需先准备运行时，向导会给出安装指引。"),
            ("git", "未安装 Git：源码型模型（如 3D 项目）克隆会失败，请先安装 Git。"),
            ("comfyui", "未检测到 ComfyUI：图像/视频工作流引擎需先安装。"),
            ("ffmpeg", "未检测到 FFmpeg：视频拼接/转码/抽帧需要。"),
        ):
            entry = _detected_tool(tool_id)
            if entry and entry.get("status") == "missing":
                notes.append(note_text)
        python_entry = _detected_tool("python")
        if python_entry and python_entry.get("status") == "warn":
            notes.append(str(python_entry.get("detail") or "Python 运行时不可用，需安装 Python 3.11+。"))

        accelerator = hw.accelerator or {}
        data_disk = None
        try:
            from local_ai_hub.lifecycle.core.hardware import pick_data_disk

            data_disk = pick_data_disk(hw.disks, self.paths.data_dir)
        except Exception:  # noqa: BLE001
            data_disk = hw.disks[0] if hw.disks else None

        # Additive compatibility summary (hardware + Python probe + path notes).
        # Best-effort: any probing/import failure leaves the field empty rather
        # than aborting detection.
        python_entry = _detected_tool("python")
        python_probe: dict[str, Any] | None = None
        if python_entry:
            python_probe = {
                "exe": str(python_entry.get("path") or ""),
                "version": str(python_entry.get("version") or ""),
            }
        compatibility: dict[str, Any] | None = None
        try:
            from local_ai_hub.compat_notes import summarize_compatibility

            compatibility = summarize_compatibility(
                hw.to_dict(),
                python=python_probe,
                env={"data_dir": str(self.paths.data_dir)},
            )
        except Exception:  # noqa: BLE001
            compatibility = None

        payload = {
            "detected_at": _now(),
            "hardware": {
                "tier": hw.tier,
                "tier_label": hw.tier_label,
                "summary": hw.summary,
                "detected_line": hw.detected_line,
                "gpu_name": accelerator.get("primary_gpu") or (hw.gpus[0].get("name") if hw.gpus else None),
                "gpu_model": accelerator.get("gpu_model"),
                "architecture": accelerator.get("architecture"),
                "backend_label": accelerator.get("backend"),
                "vram_total_gb": accelerator.get("vram_total_gb"),
                "vram_free_gb": accelerator.get("vram_free_gb"),
                "has_cuda": bool(accelerator.get("has_cuda")),
                "ram_total_gb": (hw.memory or {}).get("total_gb"),
                "ram_available_gb": (hw.memory or {}).get("available_gb"),
                "data_disk": data_disk,
                "disks": hw.disks,
            },
            "compatibility": compatibility,
            "personalized": hw.personalized,
            "toolchain": toolchain,
            "tools": tools,
            "models": models,
            "categories": categories,
            "environment_notes": notes,
            "totals": {
                "models": len(models),
                "standalone_models": sum(1 for m in models if m["standalone"]),
                "size_gb": round(sum(float(m["size_gb"] or 0.0) for m in models), 2),
                "tools_ready": sum(1 for t in tools if t.get("status") == "ready"),
                "tools_total": len(tools),
            },
            "scanned_at": last_scan.get("scanned_at"),
            "scan_duration_ms": last_scan.get("duration_ms"),
            "errors": scan_errors,
        }
        self._detect_cache = (time.time(), payload)
        return copy.deepcopy(payload)

    # ------------------------------------------------------------------ routes
    def _tool_entry(self, detected: dict[str, Any], tool_id: str) -> dict[str, Any] | None:
        for tool in detected.get("tools") or []:
            if isinstance(tool, dict) and str(tool.get("id") or "") == tool_id:
                return tool
        return None

    def _tool_ready(self, detected: dict[str, Any], tool_id: str) -> bool:
        tool = self._tool_entry(detected, tool_id)
        return bool(tool and tool.get("status") == "ready")

    def _tool_option(self, tool: dict[str, Any]) -> dict[str, Any]:
        """Plan option for a ready tool component (Blender / blender-mcp): reuse the local install."""

        tool_id = str(tool.get("id") or "")
        name = str(tool.get("name") or tool_id)
        return {
            "key": f"tool:{tool_id}",
            "label": f"复用本机 · {name}",
            "kind": "tool",
            "name": name,
            "tool_id": tool_id,
            "version": tool.get("version") or "",
            "path": tool.get("path") or "",
            "size_gb": 0.0,
            "usable": True,
            "installed": True,
        }

    def _local_hardware_ctx(self, detected: dict[str, Any]) -> dict[str, Any]:
        hw = detected.get("hardware") if isinstance(detected.get("hardware"), dict) else {}
        personalized = detected.get("personalized") if isinstance(detected.get("personalized"), dict) else {}
        pdet = personalized.get("detected") if isinstance(personalized.get("detected"), dict) else {}
        vram = hw.get("vram_total_gb", pdet.get("vram_effective_gb"))
        ram = hw.get("ram_total_gb", pdet.get("ram_gb"))
        backend = str(hw.get("backend_label") or pdet.get("backend_label") or "").lower()
        return {
            "vram_total_gb": float(vram or 0.0),
            "ram_total_gb": float(ram or 0.0),
            "has_cuda": bool(hw.get("has_cuda")) or "cuda" in backend,
        }

    def _decorate_local_model(self, model: dict[str, Any], detected: dict[str, Any]) -> dict[str, Any]:
        out = dict(model)
        variant = h3_variant(out)
        if variant is None:
            return out
        hw = self._local_hardware_ctx(detected)
        note = h3_local_note(out, hw)
        out["h3_variant"] = variant
        out["display_name"] = h3_display_name(out)
        out["recommendation_note"] = note
        out["description"] = note
        warnings: list[str] = []
        ram = float(hw.get("ram_total_gb") or 0.0)
        vram = float(hw.get("vram_total_gb") or 0.0)
        if vram and vram < 8.0:
            warnings.append("显存低于 8GB，H3 可能无法运行或严重降速；建议改用 LTX-Video 2B 等更轻模型")
        elif variant == "int8":
            warnings.append(H3_INT8_LEGACY_NOTE)
        elif variant == "nvfp4" and 0.0 < ram < 30.0:
            warnings.append(H3_RAM16_WARNING)
        out["warnings"] = warnings
        return out

    def _local_models_for(self, detected: dict[str, Any], category: str) -> list[dict[str, Any]]:
        items = [
            self._decorate_local_model(m, detected)
            for m in detected.get("models") or []
            if isinstance(m, dict) and m.get("category") == category and m.get("standalone")
        ]
        if category == "video":
            hw = self._local_hardware_ctx(detected)
            h3_capable = hw["vram_total_gb"] >= 8.0

            def _video_key(m: dict[str, Any]) -> tuple[int, float, str]:
                variant = str(m.get("h3_variant") or "")
                if h3_capable and variant == "nvfp4":
                    rank = 0
                elif h3_capable and variant == "int8":
                    rank = 1
                elif variant:
                    # 4/6GB 等不足 8GB 显存的机器不把 H3 推到默认位。
                    rank = 3
                else:
                    rank = 2 if h3_capable else 0
                return (rank, -float(m.get("size_gb") or 0.0), str(m.get("display_name") or m.get("name") or ""))

            items.sort(key=_video_key)
            return items
        items.sort(key=lambda m: (-float(m.get("size_gb") or 0.0), str(m.get("name") or "")))
        return items

    def routes(self, detected: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        data = detected or self.detect()
        summaries: list[dict[str, Any]] = []
        for route in self._guide.get("routes") or []:
            components = []
            ready = 0
            required_total = 0
            required_ready = 0
            model_total = 0
            model_ready = 0
            for comp in route.get("components") or []:
                category = str(comp.get("category"))
                tool_id = str(comp.get("tool_id") or "")
                if tool_id:
                    covered = self._tool_ready(data, tool_id)
                else:
                    covered = bool(self._local_models_for(data, category))
                    model_total += 1
                    if covered:
                        model_ready += 1
                if covered:
                    ready += 1
                if comp.get("required"):
                    required_total += 1
                    if covered:
                        required_ready += 1
                components.append(
                    {
                        "id": comp.get("id"),
                        "category": category,
                        "tool_id": tool_id or None,
                        "title": comp.get("title"),
                        "purpose": comp.get("purpose"),
                        "required": bool(comp.get("required")),
                        "covered": covered,
                    }
                )
            total = len(components)
            summaries.append(
                {
                    "id": route.get("id"),
                    "name": route.get("name"),
                    "icon": route.get("icon"),
                    "tagline": route.get("tagline"),
                    "description": route.get("description"),
                    "components": components,
                    "coverage": {
                        "ready": ready,
                        "total": total,
                        "required_ready": required_ready,
                        "required_total": required_total,
                        "percent": round(ready / total * 100) if total else 0,
                        # Model-asset coverage only: optional tool components (Blender / blender-mcp etc.)
                        # are already installed on many machines and must not sway the route pick.
                        "model_ready": model_ready,
                        "model_total": model_total,
                        "model_percent": round(model_ready / model_total * 100) if model_total else 0,
                    },
                    "recommended": False,
                    "purpose_ids": self._advisor.purposes_for_route(route.get("id")),
                }
            )

        # Recommend the route whose required components are covered by local
        # assets, preferring the richest route (most required components ready);
        # fall back to text-coding on an empty machine.
        candidates = [r for r in summaries if r["id"] != "custom"]
        recommended_id = ""
        if candidates:
            full = [
                r
                for r in candidates
                if r["coverage"]["required_total"]
                and r["coverage"]["required_ready"] == r["coverage"]["required_total"]
            ]
            pool = full or candidates
            best = max(
                pool,
                key=lambda r: (
                    r["coverage"]["required_ready"],
                    r["coverage"]["model_percent"],
                    -candidates.index(r),
                ),
            )
            recommended_id = best["id"]
            if not full and all(r["coverage"]["model_ready"] == 0 for r in candidates):
                recommended_id = "text-coding"
        for item in summaries:
            item["recommended"] = item["id"] == recommended_id
        return summaries

    # -------------------------------------------------------------------- plan
    def _catalog_options(self, category: str, hw: Any, *, tier_id: str | None = None) -> list[dict[str, Any]]:
        from local_ai_hub.lifecycle.core.recommender import FIT_ORDER

        allow_bold = str(tier_id or "") in {"max", "extreme"}
        evaluations: list[dict[str, Any]] = []
        try:
            models = self.c.catalog.models(category=category)
        except Exception:  # noqa: BLE001
            models = []
        for model in models:
            try:
                evaluation = self.c.recommender.evaluate_model(model, hw, allow_bold=allow_bold)
            except Exception:  # noqa: BLE001
                continue
            evaluations.append({"model": model, **evaluation})

        usable = [e for e in evaluations if e.get("usable")]
        hw_ctx = self._hw_dict(hw)

        def _option_rank(e: dict[str, Any]) -> tuple[Any, ...]:
            # Ranking is generic (quality / fit / speed), never a hardware-band
            # special case: H3 NVFP4 wins wherever the fit evaluator marks it
            # usable because it carries the highest catalog quality score.
            quality = float(e["model"].get("quality_score") or 0.0)
            speed = float(e["model"].get("speed_score") or 0.0)
            return (
                str(e["model"].get("source_type") or "official") == "community",
                not bool(e["model"].get("community_pick")),
                -quality,
                -FIT_ORDER.get(str(e.get("fit")), 0),
                -float(e.get("score") or 0.0),
                -speed,
            )

        usable.sort(key=_option_rank)
        pool = usable[:5]
        if not pool:
            infeasible = sorted(
                evaluations,
                key=lambda e: (-float(e.get("score") or 0.0), float(e["model"].get("recommended_vram_gb") or 0.0)),
            )
            pool = infeasible[:2]

        options: list[dict[str, Any]] = []
        for item in pool:
            model = item["model"]
            mid = str(model.get("id"))
            installed = False
            try:
                installed = self.c.store.get_model(f"managed:{mid}") is not None
            except Exception:  # noqa: BLE001
                installed = False
            size_gb = float(model.get("size_gb") or 0.0)
            variant = h3_variant(model)
            h3_note = ""
            h3_warnings: list[str] = []
            if variant == "nvfp4":
                h3_note = H3_NVFP4_MEASURED_NOTE if hw_ctx["ram_total_gb"] >= 30.0 else H3_RAM16_WARNING
                if hw_ctx["ram_total_gb"] < 30.0:
                    h3_warnings.append(H3_RAM16_WARNING)
            option_warnings = list(item.get("warnings") or [])
            for warning in h3_warnings:
                if warning not in option_warnings:
                    option_warnings.append(warning)
            options.append(
                {
                    "key": f"catalog:{mid}",
                    "kind": "catalog",
                    "model_id": mid,
                    "name": model.get("name"),
                    "label": model.get("name"),
                    "size_gb": size_gb,
                    "runtime": model.get("runtime"),
                    "fit": item.get("fit"),
                    "fit_label": item.get("fit_label"),
                    "usable": bool(item.get("usable")),
                    "bold_attempt": bool(item.get("bold_attempt")),
                    "installed": installed,
                    "reasons": list(item.get("reasons") or []),
                    "warnings": option_warnings,
                    "description": h3_note or model.get("description") or "",
                    "note": h3_note,
                    "quant": H3_NVFP4_QUANT if variant == "nvfp4" else model.get("quant") or "",
                    "source_type": model.get("source_type") or "official",
                    "community_pick": bool(model.get("community_pick")),
                    "quality_score": float(model.get("quality_score") or 0.0),
                    "speed_score": float(model.get("speed_score") or 0.0),
                    "compatibility": item.get("compatibility"),
                    "compatibility_label": item.get("compatibility_label"),
                    "degrade_note": item.get("degrade_note") or (h3_note if h3_warnings else ""),
                    "eta_minutes": round(
                        size_gb * 1024.0 / ASSUMED_DOWNLOAD_MBPS / 60.0 + PER_MODEL_OVERHEAD_MINUTES, 1
                    ),
                }
            )
        return options

    def _local_option(self, model: dict[str, Any]) -> dict[str, Any]:
        display_name = str(model.get("display_name") or model.get("name") or "")
        note = str(model.get("recommendation_note") or "")
        return {
            "key": f"local:{model.get('uid')}",
            "kind": "local",
            "uid": model.get("uid"),
            "name": display_name,
            "raw_name": model.get("name"),
            "label": f"复用本机 · {display_name}",
            "size_gb": float(model.get("size_gb") or 0.0),
            "runtime": model.get("runtime"),
            "role": model.get("role"),
            "description": note or model.get("description") or "",
            "note": note,
            "recommendation_note": note,
            "h3_variant": model.get("h3_variant") or "",
            "warnings": list(model.get("warnings") or []),
            "degrade_note": note if model.get("warnings") else "",
            "path": model.get("install_path"),
            "status": "ready",
        }

    def _catalog_model_by_id(self, model_id: str) -> dict[str, Any]:
        try:
            for model in self.c.catalog.models():
                if str(model.get("id")) == str(model_id):
                    return model
        except Exception:  # noqa: BLE001
            pass
        return {}

    def _compat_for(
        self, comp: dict[str, Any], selected: dict[str, Any] | None, tool: dict[str, Any] | None
    ) -> dict[str, Any]:
        if selected is None:
            return {"status": "none", "label": "—", "note": comp.get("manual_hint") or ""}
        kind = selected.get("kind")
        if kind == "tool":
            return {"status": "supported", "label": "本机已安装", "note": ""}
        if kind == "local":
            return {"status": "local", "label": "本机已有", "note": ""}
        return {
            "status": selected.get("compatibility") or "none",
            "label": selected.get("compatibility_label") or selected.get("compatibility") or "—",
            "note": selected.get("degrade_note") or "",
        }

    def _route_object(self, purposes: list[str], rid: str, source: str) -> dict[str, Any]:
        if source == "route" and rid:
            route = self._route_def(rid)
            if route:
                return {
                    "id": route.get("id"),
                    "name": route.get("name"),
                    "icon": route.get("icon"),
                    "tagline": route.get("tagline"),
                    "description": route.get("description"),
                }
        if len(purposes) == 1:
            pdef = self._advisor.purpose_def(purposes[0])
            if pdef:
                if pdef.get("route_id"):
                    route = self._route_def(str(pdef["route_id"]))
                    if route:
                        return {
                            "id": route.get("id"),
                            "name": route.get("name"),
                            "icon": route.get("icon"),
                            "tagline": route.get("tagline"),
                            "description": route.get("description"),
                        }
                return {
                    "id": pdef.get("id"),
                    "name": pdef.get("name"),
                    "icon": pdef.get("icon"),
                    "tagline": pdef.get("tagline"),
                    "description": pdef.get("description"),
                }
        names = "、".join((self._advisor.purpose_def(p) or {}).get("name", "") for p in purposes)
        return {
            "id": "custom",
            "name": "自定义组合",
            "icon": "sparkles",
            "tagline": names,
            "description": "按所选用途组合的推荐清单",
        }

    def plan(
        self,
        route_id: str | None = None,
        *,
        detected: dict[str, Any] | None = None,
        purpose_ids: list[str] | None = None,
        _state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        state = _state if _state is not None else self._load_state()
        rid = str(route_id or "").strip()
        requested = [str(p) for p in (purpose_ids or [])]

        if requested:
            purposes = requested
            legacy = ""
            source = "purpose"
        elif state.get("purposes"):
            purposes = list(state["purposes"])
            legacy = ""
            source = "state"
        elif rid:
            if self._advisor.purpose_def(rid) is not None:
                purposes = [rid]
                legacy = ""
                source = "purpose"
            else:
                route = self._route_def(rid)
                if route is None:
                    raise OnboardingError(f"未知的引导路线：{rid}")
                purposes = self._advisor.purposes_for_route(rid)
                legacy = "custom" if rid == "custom" else ""
                source = "route"
        else:
            raise OnboardingError("请先选择一条引导路线（或先选择用途）")

        for pid in purposes:
            if self._advisor.purpose_def(pid) is None:
                raise OnboardingError(f"未知的用途：{pid}")

        data = detected or self.detect()
        hw = self.c.snapshot()
        hw_dict = self._hw_dict(hw)
        rec_tier = self._advisor.recommended_tier(hw_dict)
        tier_id = self._advisor.effective_tier(state.get("tier") or "", bool(state.get("tier_auto", True)), hw_dict)
        tier_def = self._advisor.tier_def(tier_id) or {}
        tier_policy = tier_def.get("policy") or {}

        comp_defs = self._advisor.components_for(purposes, legacy_route_id=legacy)
        choices = state.get("choices") or {}
        components: list[dict[str, Any]] = []
        totals = {
            "download_gb": 0.0,
            "eta_minutes": 0.0,
            "ready": 0,
            "deploy": 0,
            "skipped": 0,
            "manual": 0,
            "unavailable": 0,
        }
        warnings: list[str] = []

        runtime_tools: list[str] = []
        selected_catalog_models: list[dict[str, Any]] = []
        reuse_items: list[dict[str, Any]] = []
        skipped_items: list[dict[str, Any]] = []

        for comp in comp_defs:
            category = str(comp.get("category"))
            tool_id = str(comp.get("tool_id") or "")
            tool: dict[str, Any] | None = None
            if tool_id:
                tool = self._tool_entry(data, tool_id)
                local_options = [self._tool_option(tool)] if tool and tool.get("status") == "ready" else []
                catalog_options: list[dict[str, Any]] = []
            else:
                local_options = [self._local_option(m) for m in self._local_models_for(data, category)]
                catalog_options = self._catalog_options(category, hw, tier_id=tier_id)
                if tier_policy.get("prefer") == "reuse":
                    catalog_options = []
                catalog_options = self._advisor.rank_catalog_options(catalog_options, tier_id)
            options = local_options + catalog_options
            by_key = {o["key"]: o for o in options}

            choice = choices.get(comp["id"])
            selected: dict[str, Any] | None = None
            if choice == "skip":
                selected = None
            elif choice in by_key:
                selected = by_key[choice]
            else:
                selected = self._advisor.pick_default(local_options, catalog_options, tier_id)

            if choice == "skip":
                status = "skipped"
            elif selected is None:
                if tier_policy.get("prefer") == "reuse":
                    status = "unavailable"
                elif comp.get("manual_hint") or not catalog_options:
                    status = "manual"
                else:
                    status = "unavailable"
            elif selected["kind"] == "local" or selected.get("installed"):
                status = "ready"
            elif selected.get("usable"):
                status = "deploy"
            else:
                status = "unavailable"

            if status == "ready":
                totals["ready"] += 1
            elif status == "deploy":
                totals["deploy"] += 1
                totals["download_gb"] = round(totals["download_gb"] + float(selected.get("size_gb") or 0.0), 2)
                totals["eta_minutes"] = round(totals["eta_minutes"] + float(selected.get("eta_minutes") or 0.0), 1)
            elif status == "skipped":
                totals["skipped"] += 1
            elif status == "manual":
                totals["manual"] += 1
            else:
                totals["unavailable"] += 1

            note = ""
            if status == "manual":
                note = comp.get("manual_hint") or "该品类暂无自动部署源，请按官方文档手动安装。"
            elif status == "unavailable":
                if tier_policy.get("prefer") == "reuse" and not local_options:
                    note = "当前档位为「仅复用本机已有」，本机未发现该品类模型；可切换档位下载推荐模型。"
                elif selected is not None and selected["kind"] == "catalog":
                    note = "当前硬件不满足该模型的最低需求：" + "；".join(selected.get("reasons") or [])
                else:
                    note = "当前硬件与目录里没有可用的该品类模型。"
            elif status == "deploy" and selected is not None and selected.get("warnings"):
                note = "；".join(selected["warnings"])
            elif status == "ready" and selected is not None and selected.get("kind") == "local":
                note = str(selected.get("note") or "")
            if tool_id and tool and tool.get("status") == "missing":
                note = tool.get("install_hint") or note or "该依赖未安装，请按向导指引完成后再部署。"

            compat = self._compat_for(comp, selected, tool)

            if selected and selected["kind"] == "catalog" and selected.get("runtime"):
                # Local assets are already runnable on this machine (their runtime
                # strings such as "gguf" / "local-file" are not installable tools).
                runtime_tools.append(str(selected["runtime"]))
            if selected and selected["kind"] == "catalog" and selected.get("model_id"):
                selected_catalog_models.append(
                    {
                        "component_id": comp["id"],
                        "title": comp.get("title"),
                        "model": self._catalog_model_by_id(selected["model_id"]),
                    }
                )
            if status == "ready" and selected and selected["kind"] in {"local", "tool"}:
                reuse_items.append(
                    {
                        "component_id": comp["id"],
                        "kind": selected["kind"],
                        "name": selected.get("name"),
                        "path": selected.get("path"),
                        "size_gb": selected.get("size_gb"),
                        "note": note,
                    }
                )
            if status == "skipped":
                skipped_items.append(
                    {"component_id": comp["id"], "title": comp.get("title"), "reason": note or "用户选择跳过"}
                )

            alternatives = self._advisor.options_view(options, selected.get("key") if selected else None)
            selected_out = copy.deepcopy(selected) if selected else None
            if selected_out:
                selected_out["compat"] = compat
                selected_out["reasons"] = list(selected_out.get("reasons") or [])
                selected_out["warnings"] = list(selected_out.get("warnings") or [])

            components.append(
                {
                    "id": comp["id"],
                    "category": category,
                    "tool_id": tool_id or None,
                    "category_name": self.category_names().get(category, category),
                    "title": comp.get("title"),
                    "purpose": comp.get("purpose") or "",
                    "required": bool(comp.get("required")),
                    "status": status,
                    "selected": selected_out,
                    "options": options,
                    "note": note,
                    "manual_hint": comp.get("manual_hint") or "",
                    "compat": compat,
                    "purpose_ids": comp.get("purpose_ids") or [],
                    "alternatives": alternatives,
                }
            )

        disk = (data.get("hardware") or {}).get("data_disk") or {}
        disk_free = float(disk.get("free_gb") or 0.0)
        if totals["download_gb"] > 0 and disk_free > 0 and disk_free < totals["download_gb"] + 5.0:
            warnings.append(
                f"下载空间偏紧：需要约 {totals['download_gb']:g} GB，"
                f"目标盘 {disk.get('mount') or ''} 仅剩 {disk_free:.1f} GB"
            )
        hints = (hw.recommendations_hint or []) if hasattr(hw, "recommendations_hint") else []
        for hint in hints:
            if hint and ("建议" in hint or "未检测到" in hint) and hint not in warnings:
                warnings.append(str(hint))

        guide_tools = self._guide.get("tools") or {}
        purpose_tool_set: set[str] = set()
        for pid in purposes:
            pdef = self._advisor.purpose_def(pid)
            purpose_tool_set.update(str(t) for t in (pdef or {}).get("tools") or [])
        tool_ids = self._advisor.tool_ids_for(purposes, runtime_tools=runtime_tools)
        tool_entries: list[dict[str, Any]] = []
        for tid in tool_ids:
            detected_tool = self._tool_entry(data, tid)
            meta = guide_tools.get(tid) or {}
            install = meta.get("install") or {}
            tool_entries.append(
                {
                    "id": tid,
                    "name": meta.get("name") or tid,
                    "role": meta.get("role") or "",
                    "description": meta.get("description") or "",
                    "status": detected_tool.get("status") if detected_tool else "missing",
                    "required": tid in purpose_tool_set,
                    "optional": tid not in purpose_tool_set,
                    "path": detected_tool.get("path") if detected_tool else None,
                    "version": detected_tool.get("version") if detected_tool else None,
                    "detail": detected_tool.get("detail") if detected_tool else "",
                    "note": detected_tool.get("install_hint") if detected_tool else "",
                    "install": {
                        "auto": bool(install.get("auto", False)),
                        "requires_admin": bool(install.get("requires_admin", False)),
                        "command": install.get("command") or "",
                        "url": install.get("url") or "",
                        "note": install.get("note") or "",
                    },
                }
            )

        dependencies = self._advisor.dependency_items(selected_catalog_models, data.get("tools") or [], purposes)

        blocking = [
            {"component_id": c["id"], "title": c["title"], "reason": c["note"] or c["status"]}
            for c in components
            if c["required"] and c["status"] not in {"ready", "skipped"}
        ]
        verified = not blocking
        can_complete = not blocking

        route_obj = self._route_object(purposes, rid, source)

        choice_sig = ",".join(f"{k}={v}" for k, v in sorted(choices.items()))
        selected_sig = ",".join(c["selected"].get("key") for c in components if c.get("selected"))
        sig = "|".join(["|".join(purposes), tier_id, choice_sig, selected_sig])
        plan_id = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:12]

        tier_defs_out: list[dict[str, Any]] = []
        for tier in self._advisor.tier_defs():
            tier_defs_out.append(
                {
                    **tier,
                    "recommended": tier["id"] == rec_tier["id"],
                    "recommended_reason": rec_tier["reason"] if tier["id"] == rec_tier["id"] else "",
                }
            )

        plan_snapshot = state.get("plan_snapshot") or {}
        saved_plan_id = (plan_snapshot.get("plan") or {}).get("plan_id") if isinstance(plan_snapshot, dict) else None

        models_out: list[dict[str, Any]] = []
        for c in components:
            sel = c["selected"] or {}
            models_out.append(
                {
                    "component_id": c["id"],
                    "title": c["title"],
                    "purpose": c.get("purpose") or "",
                    "required": c["required"],
                    "kind": sel.get("kind") or "none",
                    "name": sel.get("name"),
                    "model_id": sel.get("model_id"),
                    "status": c["status"],
                    "size_gb": sel.get("size_gb"),
                    "fit": sel.get("fit"),
                    "fit_label": sel.get("fit_label"),
                    "compat": c["compat"],
                    "compatibility": c["compat"],
                    "coverage": c["compat"],
                    "reasons": list(sel.get("reasons") or []),
                    "warnings": list(sel.get("warnings") or []),
                    "eta_minutes": sel.get("eta_minutes"),
                    "selected": copy.deepcopy(c["selected"]) if c.get("selected") else None,
                    "options": c["options"],
                    "alternatives": c["alternatives"],
                    "note": c["note"],
                    "purpose_ids": c["purpose_ids"],
                }
            )

        plan_like = {"selected_purpose_ids": purposes, "components": components}
        tier_out: dict[str, Any] = {**tier_def, "id": tier_id, "selected": True}
        return {
            "plan_id": plan_id,
            "generated_at": _now(),
            "route": route_obj,
            "purposes": self.purposes(),
            "detection": self.detect_summary(data),
            "selected_purposes": [self._advisor.purpose_def(p) for p in purposes],
            "selected_purpose_ids": purposes,
            "tier": tier_out,
            "tier_id": tier_id,
            "tier_choice": state.get("tier") or "",
            "tier_auto": bool(state.get("tier_auto", True)),
            "tiers": tier_defs_out,
            "recommended_tier": rec_tier,
            "recommended_tier_id": rec_tier["id"],
            "hardware": {
                "gpu_name": hw_dict["gpu_name"],
                "vram_total_gb": hw_dict["vram_total_gb"],
                "ram_total_gb": hw_dict["ram_total_gb"],
                "has_cuda": hw_dict["has_cuda"],
                "tier_label": hw_dict["tier_label"],
                "detected_line": hw_dict.get("detected_line") or "",
                "disk_free_gb": round(disk_free, 1),
                "disk_mount": disk.get("mount") or "",
            },
            "personalized": hw_dict.get("personalized") or {},
            "recommendations": {
                "models": models_out,
                "tools": tool_entries,
                "dependencies": dependencies,
                "reuse": reuse_items,
                "skipped": skipped_items,
            },
            "components": components,
            "totals": {
                **totals,
                "vram_total_gb": hw_dict["vram_total_gb"],
                "ram_total_gb": hw_dict["ram_total_gb"],
                "has_cuda": hw_dict["has_cuda"],
                "disk_free_gb": round(disk_free, 1),
                "disk_mount": disk.get("mount") or "",
            },
            "warnings": warnings,
            "choices": dict(choices),
            "deployments": copy.deepcopy(state.get("deployments") or []),
            "verified": verified,
            "can_complete": can_complete,
            "blocking": blocking,
            "next_steps": self._next_steps(state, plan_like),
            "steps": copy.deepcopy(ONBOARDING_STEPS),
            "saved": {
                "saved_at": state.get("plan_saved_at"),
                "plan_id": saved_plan_id,
                "in_sync": bool(saved_plan_id and saved_plan_id == plan_id),
            },
        }

    # ------------------------------------------------------------------ deploy
    #: Deployment states whose previous job can be resumed instead of submitted
    #: again (matches the engine's resumable set).
    _RESUMABLE_STATUSES = {"paused", "cancelled", "failed"}

    def deploy(
        self,
        route_id: str | None = None,
        *,
        component_id: str | None = None,
        purpose_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create deployment jobs for catalog components selected in the plan.

        A component whose previous job ended in a resumable state is resumed
        through the engine (reusing its retained breakpoints) rather than
        submitting a brand-new duplicate deployment job. Already-installed,
        queued or running jobs are skipped without resubmitting.
        """

        from local_ai_hub.lifecycle.deploy.engine import DeploymentConflict

        plan = self.plan(route_id, purpose_ids=purpose_ids)
        created: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        state = self._load_state()
        prior_by_component = {d.get("component_id"): d for d in state.get("deployments") or [] if isinstance(d, dict)}

        components = plan["components"]
        if component_id:
            components = [c for c in components if c["id"] == component_id]

        for comp in components:
            selected = comp.get("selected")
            if not selected:
                continue
            if comp["status"] == "ready" and selected["kind"] == "local":
                skipped.append(
                    {
                        "component_id": comp["id"],
                        "kind": "local",
                        "name": selected.get("name"),
                        "reason": "本机已安装，直接复用",
                    }
                )
                continue
            if comp["status"] != "deploy":
                continue
            model_id = str(selected.get("model_id") or "")
            prior = prior_by_component.get(comp["id"])
            prior_id = str(prior.get("deployment_id") or "") if prior else ""
            prior_match = bool(prior and str(prior.get("model_id") or "") == model_id)
            prior_dep = None
            if prior_id:
                try:
                    prior_dep = self.c.store.get_deployment(prior_id)
                except Exception:  # noqa: BLE001 - fall back to a fresh submit
                    prior_dep = None
            prior_status = str((prior_dep or {}).get("status") or "")

            installed = False
            try:
                installed = self.c.store.get_model(f"managed:{model_id}") is not None
            except Exception:  # noqa: BLE001
                installed = False

            if prior_match and prior_status in {"queued", "running"}:
                skipped.append(
                    {
                        "component_id": comp["id"],
                        "kind": "catalog",
                        "model_id": model_id,
                        "name": selected.get("name"),
                        "reason": "已在部署中",
                    }
                )
                continue
            if prior_match and (prior_status == "succeeded" or installed):
                skipped.append(
                    {
                        "component_id": comp["id"],
                        "kind": "catalog",
                        "model_id": model_id,
                        "name": selected.get("name"),
                        "reason": "已安装",
                    }
                )
                continue

            dep = None
            resumed_from = ""
            if prior_match and prior_status in self._RESUMABLE_STATUSES:
                try:
                    dep = self.c.engine.resume(prior_id)
                    resumed_from = prior_id
                except DeploymentConflict as exc:
                    skipped.append(
                        {
                            "component_id": comp["id"],
                            "kind": "catalog",
                            "model_id": model_id,
                            "name": selected.get("name"),
                            "reason": str(exc),
                        }
                    )
                    continue
                except Exception as exc:  # noqa: BLE001 - keep submitting the rest
                    errors.append(
                        {
                            "component_id": comp["id"],
                            "model_id": model_id,
                            "name": selected.get("name"),
                            "error": str(exc),
                            "hint": self._advisor.suggest_fix(str(exc)),
                        }
                    )
                    continue
            else:
                try:
                    dep = self.c.engine.submit(model_id, runtime=None, options=None)
                except DeploymentConflict as exc:
                    skipped.append(
                        {
                            "component_id": comp["id"],
                            "kind": "catalog",
                            "model_id": model_id,
                            "name": selected.get("name"),
                            "reason": str(exc),
                        }
                    )
                    continue
                except Exception as exc:  # noqa: BLE001 - keep submitting the rest
                    errors.append(
                        {
                            "component_id": comp["id"],
                            "model_id": model_id,
                            "name": selected.get("name"),
                            "error": str(exc),
                            "hint": self._advisor.suggest_fix(str(exc)),
                        }
                    )
                    continue

            created.append(
                {
                    "component_id": comp["id"],
                    "component_title": comp.get("title"),
                    "model_id": model_id,
                    "model_name": selected.get("name"),
                    "deployment_id": dep.get("id"),
                    "resumed_from": resumed_from,
                }
            )

        handled_ids = {item["component_id"] for item in created}
        handled_ids.update(item["component_id"] for item in skipped)
        with self._lock:
            state = self._load_state()
            if created:
                merged = list(state.get("deployments") or [])
                for item in created:
                    # Drop the stale prior record for this component so a resumed
                    # or repeated deploy does not leave a duplicate entry.
                    merged = [d for d in merged if d.get("component_id") != item["component_id"]]
                    if item.get("deployment_id") not in {d.get("deployment_id") for d in merged}:
                        merged.append({**item, "created_at": _now()})
                state["deployments"] = merged
                if state["status"] in {"not_started", "dismissed"}:
                    state["status"] = "in_progress"
                    state["started_at"] = state.get("started_at") or _now()
            # 失败尝试持久化：已处理（成功/跳过/在途）的组件清除旧失败记录，
            # 本次新失败条目按 component_id 覆盖写入，供向导组件行展示原因与建议。
            prior_errors = [
                e for e in state.get("deploy_errors") or [] if e.get("component_id") not in handled_ids
            ]
            fresh_errors = [
                {
                    "component_id": e.get("component_id"),
                    "component_title": next(
                        (c.get("title") for c in components if c["id"] == e.get("component_id")),
                        "",
                    ),
                    "model_id": e.get("model_id"),
                    "model_name": e.get("name"),
                    "error": e.get("error"),
                    "hint": e.get("hint"),
                    "failed_at": _now(),
                }
                for e in errors
            ]
            known = {e.get("component_id") for e in prior_errors}
            for e in fresh_errors:
                if e["component_id"] not in known:
                    prior_errors.append(e)
            state["deploy_errors"] = prior_errors
            self._save_state(state)

        return {
            "created": created,
            "skipped": skipped,
            "errors": errors,
            "plan_id": plan.get("plan_id"),
            "steps": plan.get("steps"),
            "deployment_status": self.deployment_status(),
        }

    def deployment_status(self) -> list[dict[str, Any]]:
        state = self._load_state()
        result: list[dict[str, Any]] = []
        handled_ids: set[str] = set()
        for rec in state.get("deployments") or []:
            if not isinstance(rec, dict):
                continue
            handled_ids.add(str(rec.get("component_id") or ""))
            dep_id = str(rec.get("deployment_id") or "")
            dep = None
            try:
                dep = self.c.store.get_deployment(dep_id)
            except Exception:  # noqa: BLE001
                dep = None
            status = (dep or {}).get("status") or "missing"
            error = (dep or {}).get("error")
            logs = ""
            try:
                logs = (self.c.engine.get_logs(dep_id, tail=20) or {}).get("content") or ""
            except Exception:  # noqa: BLE001
                logs = ""
            result.append(
                {
                    "component_id": rec.get("component_id"),
                    "component_title": rec.get("component_title"),
                    "deployment_id": dep_id,
                    "model_id": rec.get("model_id"),
                    "model_name": rec.get("model_name"),
                    "status": status,
                    "progress": int((dep or {}).get("progress") or 0),
                    "current_stage": (dep or {}).get("current_stage"),
                    "error": error,
                    "hint": self._advisor.suggest_fix(error, rec.get("resume_hint") or ""),
                    "logs": logs,
                    "paused": status == "paused" or bool(rec.get("paused")),
                    "resumed_from": rec.get("resumed_from") or "",
                }
            )
        # 创建失败、没有 deployment 记录的组件：以 failed 行回传原因与修复建议，
        # 向导可据此展示失败组件并提供单项重试（复用 deploy(component_id=...)）。
        for err in state.get("deploy_errors") or []:
            cid = str(err.get("component_id") or "")
            if not cid or cid in handled_ids:
                continue
            result.append(
                {
                    "component_id": cid,
                    "component_title": err.get("component_title"),
                    "deployment_id": "",
                    "model_id": err.get("model_id"),
                    "model_name": err.get("model_name"),
                    "status": "failed",
                    "progress": 0,
                    "current_stage": None,
                    "error": err.get("error"),
                    "hint": err.get("hint"),
                    "logs": "",
                    "paused": False,
                    "resumed_from": "",
                }
            )
        return result

    # ------------------------------------------------------------ plan lifecycle
    def _verify_component(self, comp: dict[str, Any]) -> tuple[bool, str]:
        status = comp["status"]
        if status == "ready":
            return True, "已就绪"
        if status == "skipped":
            return True, "已跳过"
        if status == "manual":
            return False, comp.get("note") or "需手动安装"
        if status == "unavailable":
            return False, comp.get("note") or "当前硬件与目录里没有可用选项"
        selected = comp.get("selected") or {}
        model_id = str(selected.get("model_id") or "")
        if model_id:
            try:
                if self.c.store.get_model(f"managed:{model_id}") is not None:
                    return True, "模型已安装"
            except Exception:  # noqa: BLE001
                pass
        for dep in self._load_state().get("deployments") or []:
            if str(dep.get("component_id") or "") == comp["id"] and str(dep.get("model_id") or "") == model_id:
                try:
                    rec = self.c.store.get_deployment(str(dep.get("deployment_id") or ""))
                    if (rec or {}).get("status") == "succeeded":
                        return True, "部署已成功"
                except Exception:  # noqa: BLE001
                    pass
        return False, comp.get("note") or "模型尚未就绪"

    def verify(self) -> dict[str, Any]:
        """Re-check readiness of every required component against store / succeeded jobs."""

        plan = self.plan()
        items: list[dict[str, Any]] = []
        blocking: list[dict[str, Any]] = []
        for comp in plan["components"]:
            ok, reason = self._verify_component(comp)
            items.append(
                {
                    "component_id": comp["id"],
                    "title": comp["title"],
                    "ok": ok,
                    "status": comp["status"],
                    "reason": reason,
                }
            )
            if comp["required"] and comp["status"] != "skipped" and not ok:
                blocking.append({"component_id": comp["id"], "title": comp["title"], "reason": reason})
        return {"verified": not blocking, "items": items, "blocking": blocking, "plan_id": plan.get("plan_id")}

    def cancel_deployments(self, component_id: str | None = None) -> dict[str, Any]:
        """Cancel queued / running / paused onboarding deployment jobs."""

        state = self._load_state()
        cancelled: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for rec in state.get("deployments") or []:
            if not isinstance(rec, dict):
                continue
            if component_id and rec.get("component_id") != component_id:
                continue
            dep_id = str(rec.get("deployment_id") or "")
            try:
                dep = self.c.store.get_deployment(dep_id)
                status = str((dep or {}).get("status") or "")
                if status in {"queued", "running", "paused"}:
                    self.c.engine.cancel(dep_id)
                    cancelled.append(
                        {"component_id": rec.get("component_id"), "deployment_id": dep_id, "status": status}
                    )
            except Exception as exc:  # noqa: BLE001
                errors.append({"component_id": rec.get("component_id"), "deployment_id": dep_id, "error": str(exc)})
        return {"cancelled": cancelled, "errors": errors}

    def pause_deployments(self, component_id: str | None = None) -> dict[str, Any]:
        """Pause running / queued onboarding deployment jobs."""

        state = self._load_state()
        paused: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for rec in state.get("deployments") or []:
            if not isinstance(rec, dict):
                continue
            if component_id and rec.get("component_id") != component_id:
                continue
            dep_id = str(rec.get("deployment_id") or "")
            try:
                dep = self.c.store.get_deployment(dep_id)
                status = str((dep or {}).get("status") or "")
                if status in {"queued", "running"}:
                    self.c.engine.pause(dep_id)
                    paused.append({"component_id": rec.get("component_id"), "deployment_id": dep_id, "status": status})
            except Exception as exc:  # noqa: BLE001
                errors.append({"component_id": rec.get("component_id"), "deployment_id": dep_id, "error": str(exc)})
        return {"paused": paused, "errors": errors}

    def resume_deployments(self, component_id: str | None = None) -> dict[str, Any]:
        """Resume paused / cancelled / failed onboarding deployment jobs.

        Reuses the engine resume path (retained breakpoints) instead of
        submitting a brand-new duplicate job.
        """

        state = self._load_state()
        resumed: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for rec in state.get("deployments") or []:
            if not isinstance(rec, dict):
                continue
            if component_id and rec.get("component_id") != component_id:
                continue
            dep_id = str(rec.get("deployment_id") or "")
            try:
                dep = self.c.store.get_deployment(dep_id)
                status = str((dep or {}).get("status") or "")
                if status in {"paused", "cancelled", "failed"}:
                    self.c.engine.resume(dep_id)
                    resumed.append({"component_id": rec.get("component_id"), "deployment_id": dep_id, "status": status})
            except Exception as exc:  # noqa: BLE001
                errors.append({"component_id": rec.get("component_id"), "deployment_id": dep_id, "error": str(exc)})
        return {"resumed": resumed, "errors": errors}

    # ---------------------------------------------------------- plan persistence
    def export_plan(self) -> dict[str, Any]:
        state = self._load_state()
        plan = self.plan()
        return {
            "schema_version": 1,
            "exported_at": _now(),
            "app_version": APP_VERSION,
            "purposes": list(state.get("purposes") or []),
            "tier": state.get("tier") or "",
            "tier_auto": bool(state.get("tier_auto", True)),
            "choices": dict(state.get("choices") or {}),
            "route_id": state.get("route_id") or "",
            "plan": plan,
        }

    def save_plan(self) -> dict[str, Any]:
        payload = self.export_plan()
        self.plan_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.plan_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.plan_file)
        with self._lock:
            state = self._load_state()
            state["plan_saved_at"] = payload["exported_at"]
            state["plan_snapshot"] = payload
            self._save_state(state)
        return payload

    def saved_plan(self) -> dict[str, Any] | None:
        try:
            if self.plan_file.is_file():
                return json.loads(self.plan_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
        return None

    def import_plan(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise OnboardingError("计划文件格式无效：内容不是对象")
        inner = payload.get("plan") if isinstance(payload.get("plan"), dict) else payload
        purposes = [str(p) for p in (payload.get("purposes") or [])]
        if not purposes and isinstance(inner.get("selected_purpose_ids"), list):
            purposes = [str(p) for p in inner["selected_purpose_ids"]]
        for pid in purposes:
            if self._advisor.purpose_def(pid) is None:
                raise OnboardingError(f"计划文件格式无效：未知用途 {pid}")
        tier = str(payload.get("tier") or "")
        tier_auto = bool(payload.get("tier_auto", True))
        if tier and self._advisor.tier_def(tier) is None:
            raise OnboardingError(f"计划文件格式无效：未知档位 {tier}")
        choices = payload.get("choices") or {}
        if not isinstance(choices, dict):
            raise OnboardingError("计划文件格式无效：choices 不是对象")
        route_id = str(payload.get("route_id") or "")

        with self._lock:
            state = self._load_state()
            state["purposes"] = purposes
            state["tier"] = tier
            state["tier_auto"] = tier_auto
            state["choices"] = {str(k): str(v) for k, v in choices.items()}
            state["route_id"] = route_id or self._route_id_for_purposes(purposes)
            self._cancel_stale_deployments(state, purposes)
            self._migrate_in_progress(state)
            self._save_state(state)
        return self.state()

    def restore_plan(self) -> dict[str, Any]:
        saved = self.saved_plan()
        if not saved:
            raise OnboardingError("还没有保存过计划")
        return self.import_plan(saved)

    def recheck_tools(self, tool_id: str | None = None) -> dict[str, Any]:
        """Re-run environment detection and report which missing tools resolved."""

        old = {str(t.get("id")): t.get("status") for t in self.detect().get("tools") or []}
        self._detect_cache = None
        detected = self.detect(refresh=True)
        tools = detected.get("tools") or []
        resolved: list[str] = []
        still_missing: list[str] = []
        for t in tools:
            tid = str(t.get("id"))
            if tool_id and tid != tool_id:
                continue
            if t.get("status") == "ready" and old.get(tid) == "missing":
                resolved.append(tid)
            if t.get("status") == "missing":
                still_missing.append(tid)
        plan: dict[str, Any] | None = None
        try:
            plan = self.plan()
        except OnboardingError:
            plan = None
        return {"resolved": resolved, "still_missing": still_missing, "tools": tools, "plan": plan}

    # ------------------------------------------------------ onboarding trials
    def _full_hw_dict(self) -> dict[str, Any]:
        snap = self.c.snapshot()
        if isinstance(snap, dict):
            return dict(snap)
        if hasattr(snap, "to_dict"):
            return dict(snap.to_dict())
        return {}

    def _core_trial_data(self) -> tuple[Any, dict[str, Any]]:
        """Lazy-load the core catalog + tiers used by the four-tier planner."""

        if self._core_catalog is None or self._core_tiers is None:
            from local_ai_hub.catalog import ModelCatalog as CoreCatalog
            from local_ai_hub.config import get_paths as core_get_paths
            from local_ai_hub.tiers import load_tiers

            core_paths = core_get_paths()
            self._core_catalog = CoreCatalog(core_paths.catalog_file)
            self._core_tiers = load_tiers(core_paths.tiers_file)
        return self._core_catalog, self._core_tiers

    def _trial_installed_map(self) -> dict[str, dict[str, Any]]:
        installed: dict[str, dict[str, Any]] = {}
        try:
            records = self.c.store.list_models()
        except Exception:  # noqa: BLE001
            records = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            mid = str(rec.get("model_id") or "")
            if not mid:
                continue
            size = rec.get("size_gb")
            installed[mid] = {
                "installed": True,
                "local_size_gb": float(size)
                if isinstance(size, (int, float)) and not isinstance(size, bool) and size > 0
                else None,
                "paths": [rec.get("install_path")] if rec.get("install_path") else [],
            }
        return installed

    def _trial_upload_config(self) -> tuple[str, str]:
        """Resolve the public Supabase URL + anon key used for optional upload."""

        try:
            sup = self.c.feedback._supabase_settings()  # noqa: SLF001 - shared project config
            return str(sup.get("url") or "").strip().rstrip("/"), str(sup.get("anon_key") or "").strip()
        except Exception:  # noqa: BLE001
            return "", ""

    def _community_stats_cached(self, model_ids: list[str]) -> dict[str, dict[str, Any]]:
        url, key = self._trial_upload_config()
        if not url or not key or not model_ids:
            return {}
        now = time.monotonic()
        cached = self._community_stats_cache
        if cached and now - cached[0] < 60.0:
            return cached[1]
        stats = trials.fetch_community_stats(url, key, model_ids, timeout=1.2)
        self._community_stats_cache = (now, stats)
        return stats

    def _community_rankings_cached(self, model_ids: list[str], gpu_key: str) -> list[dict[str, Any]]:
        url, key = self._trial_upload_config()
        if not url or not key or not model_ids:
            return []
        now = time.monotonic()
        cached = self._community_rankings_cache
        if cached and now - cached[0] < 60.0:
            return cached[1]
        rankings = trials.fetch_benchmark_rankings(url, key, model_ids, gpu_key=gpu_key, min_samples=3, timeout=1.2)
        self._community_rankings_cache = (now, rankings)
        return rankings

    def _trial_status_locked(self) -> dict[str, Any]:
        state = trials.load_trial_state(self._trials_file)
        run = state["run"]
        if run.get("status") == "running":
            th = self._trial_thread
            if th is None or not th.is_alive():
                run["status"] = "failed"
                run["finished_at"] = _now()
                run["current"] = None
                for item in run.get("items") or []:
                    if item.get("status") in {"queued", "downloading", "testing"}:
                        item["status"] = "failed"
                        item["message"] = "测试被中断，可重新选择后重试"
                        item["error"] = "测试被中断"
                trials.save_trial_state(self._trials_file, state)
        return state

    def model_trial_options(self, *, include_community: bool = True) -> dict[str, Any]:
        """Return per-tier text configs with predicted metrics + trial state."""

        core_catalog, tiers_data = self._core_trial_data()
        hw = self._full_hw_dict()
        state = self.state()
        recommended = str(state.get("recommended_tier_id") or state.get("recommended_tier") or "")
        if not recommended:
            with contextlib.suppress(Exception):
                recommended = str(self._advisor.recommended_tier(self._hw_dict()))
        try:
            records = bench.load_benchmarks(self.paths.data_dir / "benchmarks.json")
        except Exception:  # noqa: BLE001
            records = []
        model_ids: list[str] = []
        for model in core_catalog.models(category="text"):
            mid = str(model.get("id") or "")
            if mid and mid not in model_ids:
                model_ids.append(mid)
        community = self._community_stats_cached(model_ids) if include_community else {}
        with self._trial_lock:
            trial_state = self._trial_status_locked()
        options = trials.build_trial_options(
            core_catalog=core_catalog,
            lifecycle_catalog=self.c.catalog,
            hardware=hw,
            installed_map=self._trial_installed_map(),
            tiers_data=tiers_data,
            benchmark_records=records,
            recommended_tier=recommended,
            community_stats=community,
            last_run=trial_state["run"],
        )
        url, key = self._trial_upload_config()
        options["upload"] = trial_state["upload"]
        options["upload_configured"] = bool(url and key)
        options["trial_state"] = trial_state
        # v0.28.0: same-GPU/RAM/quant community rankings (never fabricated) and
        # verified fresh snapshot recipes merged over local safe defaults.
        from local_ai_hub.model_trials import _safe_gpu_fields
        from local_ai_hub.trust_snapshot import (
            TrustSnapshotClient,
            build_recipes,
            merge_recipes,
        )

        gpu_key, gpu_label = _safe_gpu_fields(hw)
        rankings = self._community_rankings_cached(model_ids, gpu_key) if include_community else []
        try:
            trust_client = TrustSnapshotClient(self.paths.data_dir)
            trust = trust_client.load_offline()
        except Exception:  # noqa: BLE001 - trust data is optional
            trust = {"verified": False, "fresh": False, "payload": {}}
        payload = trust.get("payload") if isinstance(trust.get("payload"), dict) else {}
        if not rankings and isinstance(payload.get("benchmarks"), list):
            for row in payload["benchmarks"]:
                if not isinstance(row, dict):
                    continue
                if str(row.get("gpu_key") or "") != gpu_key:
                    continue
                if model_ids and str(row.get("model_id") or "") not in model_ids:
                    continue
                try:
                    samples = int(row.get("samples") or 0)
                except (TypeError, ValueError):
                    continue
                if samples < 3:
                    continue
                rankings.append(
                    {
                        "model_id": str(row.get("model_id") or ""),
                        "gpu_key": gpu_key,
                        "gpu_label": gpu_label,
                        "ram_bucket": str(row.get("ram_bucket") or ""),
                        "quant": str(row.get("quant") or "unknown"),
                        "samples": samples,
                        "avg_tokens_per_sec": float(row.get("avg_tokens_per_sec") or 0.0),
                        "median_tokens_per_sec": float(row.get("median_tokens_per_sec") or 0.0),
                        "avg_ttft_s": float(row.get("avg_ttft_s") or 0.0),
                    }
                )
            rankings.sort(key=lambda x: (-float(x.get("avg_tokens_per_sec") or 0.0), str(x.get("model_id") or "")))
        merged_recipes, recipe_source = merge_recipes(build_recipes(), trust)
        options["community_rankings"] = rankings[:8]
        ram_total = float((hw.get("memory") or {}).get("total_gb") or 0.0)
        ram_bucket = max(8, int((ram_total + 4.0) // 8.0 * 8.0)) if ram_total > 0 else 0
        options["community_gpu"] = {
            "gpu_key": gpu_key,
            "gpu_label": gpu_label,
            "ram_bucket": f"{ram_bucket}GB" if ram_bucket else "",
        }
        options["trust_recipes"] = merged_recipes
        options["recipe_source"] = recipe_source
        options["trust_snapshot"] = {
            "verified": bool(trust.get("verified")),
            "fresh": bool(trust.get("fresh")),
            "source": str(trust.get("source") or ""),
            "version": int(trust.get("version") or 0),
            "generated_at": trust.get("generated_at"),
            "expires_at": trust.get("expires_at"),
            "note": str(trust.get("note") or ""),
        }
        for tier in options.get("tiers") or []:
            for cfg in tier.get("configs") or []:
                match = next(
                    (
                        r
                        for r in merged_recipes
                        if str(r.get("tier_id")) == str(tier.get("id"))
                        and str(r.get("model_id")) == str(cfg.get("model_id"))
                        and str(r.get("quant")) == str(cfg.get("quant"))
                    ),
                    None,
                )
                if match:
                    cfg["trust_recipe"] = match
        return options

    def trial_status(self) -> dict[str, Any]:
        with self._trial_lock:
            return self._trial_status_locked()

    def start_model_trials(self, candidate_ids: list[str], *, disk_write_ack: bool = False) -> dict[str, Any]:
        """Validate selected configs and start sequential download + benchmark.

        Configs whose ``fit.uses_disk_streaming`` is true may need SSD streaming
        / the Windows pagefile during the test.  Whether disk writes actually
        occur depends on available RAM and the real run; starting them still
        requires an explicit informed acknowledgment from the caller.  Other
        configs keep the old behavior and need no extra confirmation.
        """

        wanted = [str(cid) for cid in (candidate_ids or []) if str(cid).strip()]
        wanted = list(dict.fromkeys(wanted))
        if not wanted:
            raise OnboardingError("请至少选择一个要测试的配置")
        options = self.model_trial_options(include_community=False)
        by_id: dict[str, dict[str, Any]] = {}
        for tier in options.get("tiers") or []:
            for cfg in tier.get("configs") or []:
                by_id[str(cfg.get("id"))] = cfg
        selected = [by_id[cid] for cid in wanted if cid in by_id and by_id[cid].get("testable")]
        if not selected:
            raise OnboardingError("所选配置当前不可测试")
        disk_spill = [cfg for cfg in selected if trials.config_uses_disk_streaming(cfg)]
        if disk_spill and not disk_write_ack:
            names = "、".join(str(cfg.get("name") or cfg.get("model_id") or "") for cfg in disk_spill[:3])
            raise OnboardingError(
                f"所选配置（{names}）可能写入磁盘并变慢，请先勾选知情确认后再开始测试"
            )

        with self._trial_lock:
            current = self._trial_status_locked()
            th = self._trial_thread
            if current["run"].get("status") == "running" and th is not None and th.is_alive():
                raise OnboardingError("已有模型测试正在进行，请等待当前测试完成")
            self._trial_cancel.clear()
            self._trial_active_dep = None
            state = trials.empty_trial_state()
            run = state["run"]
            run["id"] = uuid.uuid4().hex[:12]
            run["status"] = "running"
            run["started_at"] = _now()
            run["total"] = len(selected)
            run["completed"] = 0
            run["overall_percent"] = 0
            run["items"] = [
                {
                    "config_id": cfg["id"],
                    "tier_id": cfg["tier_id"],
                    "tier_name": cfg.get("tier_name") or cfg["tier_id"],
                    "model_id": cfg["model_id"],
                    "name": cfg["name"],
                    "ollama_model": cfg.get("ollama_model") or "",
                    "size_gb": cfg.get("size_gb") or 0.0,
                    "installed": bool(cfg.get("installed")),
                    "predicted": dict(cfg.get("predicted") or {}),
                    "prediction": dict(cfg.get("prediction") or {}),
                    "fit": dict(cfg.get("fit") or {}),
                    "status": "queued",
                    "phase": "queued",
                    "percent": 0,
                    "message": "等待测试",
                    "error": "",
                    "started_at": None,
                    "finished_at": None,
                    "result": None,
                }
                for cfg in selected
            ]
            trials.save_trial_state(self._trials_file, state)
            thread = threading.Thread(
                target=self._run_trial_thread,
                args=(state,),
                daemon=True,
                name="lah-model-trials",
            )
            self._trial_thread = thread
            thread.start()
        return state

    def _persist_trial_progress(
        self, state: dict[str, Any], force: bool = False, last: list[float] | None = None
    ) -> None:
        now = time.monotonic()
        if not force and last is not None and now - last[0] < 0.35:
            return
        if last is not None:
            last[0] = now
        items = state["run"].get("items") or []
        if items:
            state["run"]["overall_percent"] = int(round(sum(float(i.get("percent") or 0) for i in items) / len(items)))
        state["run"]["completed"] = sum(1 for i in items if i.get("status") == "done")
        with self._trial_lock:
            trials.save_trial_state(self._trials_file, state)

    def _ensure_trial_ollama(self, uid: str, managed: dict[str, Any]) -> str:
        endpoint = str(managed.get("endpoint") or "http://127.0.0.1:11434").rstrip("/")
        import urllib.request

        with contextlib.suppress(Exception), urllib.request.urlopen(f"{endpoint}/api/tags", timeout=2.0) as resp:  # noqa: S310 - local endpoint
            if 200 <= int(getattr(resp, "status", 200)) < 400:
                return endpoint
        self.c.engine.start_model(uid)
        with contextlib.suppress(Exception):
            # Unloading is best effort so the benchmark below measures a cold load.
            self.c.engine.stop_model(uid)
        refreshed = self.c.store.get_model(uid) or managed
        return str(refreshed.get("endpoint") or endpoint).rstrip("/")

    def _run_trial_thread(self, state: dict[str, Any]) -> None:
        run = state["run"]
        cancel = self._trial_cancel
        hw = self._full_hw_dict()
        hw_summary = str((hw.get("profile") or {}).get("summary") or hw.get("summary") or "")
        fingerprint = bench.hardware_fingerprint(hw)
        stage_names = {
            "preflight": "环境预检",
            "prepare_runtime": "准备运行时",
            "download": "下载模型",
            "configure": "写入配置",
            "install_deps": "安装依赖",
            "start_service": "启动服务",
            "verify": "验证服务",
        }
        try:
            for item in run.get("items") or []:
                if cancel.is_set():
                    item["status"] = "cancelled"
                    item["message"] = "已取消"
                    item["finished_at"] = _now()
                    continue
                model_id = str(item.get("model_id") or "")
                uid = f"managed:{model_id}"
                item["started_at"] = item.get("started_at") or _now()
                item["error"] = ""
                try:
                    managed = self.c.store.get_model(uid)
                    if not managed or not managed.get("runtime_model"):
                        item["status"] = "downloading"
                        item["phase"] = "download"
                        item["percent"] = 3
                        item["message"] = "正在准备下载模型…"
                        self._persist_trial_progress(state, force=True)
                        try:
                            dep = self.c.engine.submit(model_id, runtime=None, options=None)
                        except Exception as exc:  # noqa: BLE001
                            raise RuntimeError(f"无法提交模型部署：{exc}") from exc
                        dep_id = str(dep.get("id") or dep.get("deployment_id") or "")
                        self._trial_active_dep = dep_id
                        while True:
                            if cancel.is_set():
                                with contextlib.suppress(Exception):
                                    self.c.engine.cancel(dep_id)
                                item["status"] = "cancelled"
                                item["phase"] = "cancelled"
                                item["message"] = "已取消下载"
                                item["finished_at"] = _now()
                                self._persist_trial_progress(state, force=True)
                                break
                            record = self.c.store.get_deployment(dep_id) or {}
                            dep_status = str(record.get("status") or "queued")
                            progress = int(record.get("progress") or 0)
                            stage = stage_names.get(str(record.get("current_stage") or ""), "")
                            item["percent"] = max(3, min(84, 5 + int(progress * 0.78)))
                            if dep_status == "queued":
                                item["message"] = "排队准备部署…"
                            elif dep_status == "paused":
                                item["message"] = f"部署已暂停（{progress}%），请稍候或重新测试"
                            else:
                                suffix = f" · {stage}" if stage else ""
                                item["message"] = f"下载 / 安装模型{suffix}（{progress}%）"
                            self._persist_trial_progress(state)
                            if dep_status == "succeeded":
                                item["percent"] = max(item["percent"], 85)
                                item["message"] = "模型下载并安装完成"
                                self._persist_trial_progress(state, force=True)
                                break
                            if dep_status in {"failed", "cancelled"}:
                                raise RuntimeError(str(record.get("error") or "模型下载失败"))
                            if dep_status == "paused":
                                raise RuntimeError("部署被暂停，请到部署页继续或重新开始测试")
                            time.sleep(0.5)
                        self._trial_active_dep = None
                        if item["status"] == "cancelled":
                            continue
                        managed = self.c.store.get_model(uid)
                        if not managed:
                            raise RuntimeError("模型安装后未找到托管记录")
                    # Download done → measure with a real streaming Ollama benchmark.
                    item["status"] = "testing"
                    item["phase"] = "testing"
                    item["percent"] = 86
                    item["message"] = "启动 Ollama 并加载模型…"
                    self._persist_trial_progress(state, force=True)
                    base_url = self._ensure_trial_ollama(uid, managed)
                    record = self.c.store.get_model(uid) or managed
                    runtime_model = str(record.get("runtime_model") or item.get("ollama_model") or "")
                    if not runtime_model:
                        raise RuntimeError("模型缺少 Ollama 运行标识")

                    def _on_benchmark_progress(event: dict[str, Any], target: dict[str, Any] = item) -> None:
                        if cancel.is_set():
                            return
                        bpercent = float(event.get("percent") or 0.0)
                        target["percent"] = max(86, min(98, 86 + int(bpercent * 0.12)))
                        stage = str(event.get("stage") or "")
                        if stage == "load":
                            target["message"] = "正在加载模型到显存 / 内存…"
                        elif stage == "generate":
                            first_s = event.get("first_token_s")
                            chars = int(event.get("generated_chars") or 0)
                            if isinstance(first_s, (int, float)):
                                target["message"] = f"实测生成中 · 首 token {float(first_s):.2f}s · 已输出 {chars} 字符"
                            else:
                                target["message"] = f"实测生成中 · 已输出 {chars} 字符"
                        elif stage == "verify":
                            target["message"] = "正在整理实测结果…"
                        self._persist_trial_progress(state)

                    benchmark = bench.run_ollama_benchmark(
                        model_id,
                        runtime_model,
                        base_url=base_url,
                        max_tokens=96,
                        timeout=240.0,
                        progress_cb=_on_benchmark_progress,
                    )
                    benchmark.update(bench.query_ollama_loaded_model(base_url, runtime_model))
                    benchmark.update(
                        {
                            "hardware_fingerprint": fingerprint,
                            "hardware_summary": hw_summary,
                            "model_name": item.get("name"),
                            "created_at": _now(),
                            "config_id": item.get("config_id"),
                            "tier_id": item.get("tier_id"),
                            "source": "onboarding_trial",
                        }
                    )
                    with self._lock:
                        records = bench.load_benchmarks(self.paths.data_dir / "benchmarks.json")
                        records.append(benchmark)
                        bench.save_benchmarks(self.paths.data_dir / "benchmarks.json", records[-200:])
                    predicted = dict(item.get("predicted") or {})
                    result = dict(benchmark)
                    result["predicted"] = predicted
                    if predicted.get("tokens_per_sec"):
                        result["delta_percent"] = round(
                            (float(benchmark["tokens_per_sec"]) / float(predicted["tokens_per_sec"]) - 1.0) * 100.0,
                            1,
                        )
                    item["result"] = result
                    item["status"] = "done"
                    item["phase"] = "done"
                    item["percent"] = 100
                    item["message"] = "实测完成"
                    item["finished_at"] = _now()
                    self._persist_trial_progress(state, force=True)
                except Exception as exc:  # noqa: BLE001 - one failed config must not stop the rest
                    if item.get("status") == "cancelled":
                        continue
                    item["status"] = "failed"
                    item["phase"] = "failed"
                    item["error"] = str(exc)[:400]
                    item["message"] = f"测试失败：{str(exc)[:180]}"
                    item["finished_at"] = _now()
                    self._persist_trial_progress(state, force=True)
        finally:
            self._trial_active_dep = None
            items = run.get("items") or []
            statuses = [str(i.get("status") or "") for i in items]
            done = sum(1 for s in statuses if s == "done")
            run["completed"] = done
            run["finished_at"] = _now()
            run["current"] = None
            if cancel.is_set() and done == 0:
                run["status"] = "cancelled"
            elif statuses and all(s == "done" for s in statuses):
                run["status"] = "completed"
            elif done > 0:
                run["status"] = "partial"
            else:
                run["status"] = "failed"
            run["overall_percent"] = (
                int(round(sum(float(i.get("percent") or 0) for i in items) / len(items))) if items else 0
            )
            with self._trial_lock:
                trials.save_trial_state(self._trials_file, state)

    def cancel_model_trials(self) -> dict[str, Any]:
        self._trial_cancel.set()
        dep_id = self._trial_active_dep
        if dep_id:
            with contextlib.suppress(Exception):
                self.c.engine.cancel(dep_id)
        return self.trial_status()

    def set_trial_upload_consent(self, consent: bool) -> dict[str, Any]:
        """Record consent and optionally upload anonymised benchmark rows."""

        with self._trial_lock:
            state = self._trial_status_locked()
            run = state["run"]
            if run.get("status") == "running":
                raise OnboardingError("测试尚未完成，请完成后再决定是否上传")
            upload = state["upload"]
            upload["asked"] = True
            upload["consent"] = bool(consent)
            if not consent:
                upload.update(
                    {
                        "status": "declined",
                        "message": "未上传，测试结果只保存在本机",
                        "uploaded_at": None,
                        "rows": 0,
                    }
                )
                trials.save_trial_state(self._trials_file, state)
                return state
            hw = self._full_hw_dict()
            rows = trials.anonymized_upload_rows(
                list(run.get("items") or []),
                hardware=hw,
                app_version=APP_VERSION,
            )
            if not rows:
                upload.update({"status": "failed", "message": "没有可上传的实测结果", "rows": 0})
                trials.save_trial_state(self._trials_file, state)
                return state
            url, key = self._trial_upload_config()
            if not url or not key:
                upload.update(
                    {
                        "status": "queued_local",
                        "message": "未配置上传服务器，测试数据已暂存在本机",
                        "rows": 0,
                        "outbox": rows,
                    }
                )
                trials.save_trial_state(self._trials_file, state)
                return state
            ok, message = trials.post_benchmark_upload(url, key, rows)
            if ok:
                upload.update(
                    {
                        "status": "uploaded",
                        "message": message,
                        "uploaded_at": _now(),
                        "rows": len(rows),
                        "outbox": [],
                    }
                )
            else:
                upload.update({"status": "failed", "message": message, "rows": 0, "outbox": rows})
            trials.save_trial_state(self._trials_file, state)
            return state

    def summary(self) -> dict[str, Any]:
        """Compact payload for dashboards / MCP / tests."""

        state = self.state()
        detected = self.detect()
        plan: dict[str, Any] | None = None
        try:
            plan = self.plan()
        except OnboardingError:
            plan = None
        return {
            "status": state["status"],
            "route_id": state["route_id"],
            "step": state["step"],
            "completed": state["status"] == "completed",
            "should_auto_start": state["should_auto_start"],
            "completed_at": state["completed_at"],
            "purposes": state.get("purposes"),
            "selected_purpose_ids": state.get("purposes"),
            "tier": state.get("tier"),
            "recommended_tier": state.get("recommended_tier_id"),
            "next_steps": state.get("next_steps"),
            "totals": detected.get("totals"),
            "compatibility": detected.get("compatibility"),
            "routes": [
                {"id": r["id"], "name": r["name"], "recommended": r["recommended"], "coverage": r["coverage"]}
                for r in self.routes(detected)
            ],
            "deployments": self.deployment_status(),
            "verified": bool(plan and plan.get("verified")),
            "can_complete": bool(plan and plan.get("can_complete")),
        }
