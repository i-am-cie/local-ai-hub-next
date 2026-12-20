"""First-run onboarding: detect local AI assets, pick a route, plan and deploy.

The onboarding service strings together three existing capabilities:

* ``DiscoveryService`` / ``toolchain`` — what is already installed on this machine;
* ``Recommender`` / ``ModelCatalog`` — what is worth downloading for this hardware;
* ``DeploymentEngine`` — deploy the missing pieces with the 7-stage pipeline.

Everything is persisted to ``<data_dir>/onboarding.json`` so the desktop wizard can
resume where the user left off and decide whether to open on first launch.
"""

from __future__ import annotations

import copy
import glob
import json
import os
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GUIDE_FILE = Path(__file__).resolve().parent.parent / "data" / "onboarding_guide.json"

# Download speed assumption kept in sync with the desktop preflight estimate.
ASSUMED_DOWNLOAD_MBPS = 40.0
PER_MODEL_OVERHEAD_MINUTES = 2.0

ONBOARDING_STEPS: list[dict[str, str]] = [
    {"id": "welcome", "title": "硬件体检"},
    {"id": "detect", "title": "本机检测"},
    {"id": "route", "title": "选择路线"},
    {"id": "components", "title": "挑选组件"},
    {"id": "install", "title": "安装部署"},
    {"id": "finish", "title": "完成接入"},
]

TOOLCHAIN_ROLES: dict[str, dict[str, str]] = {
    "cuda": {"role": "GPU 加速驱动", "description": "NVIDIA 显卡驱动与 CUDA 运行库，所有 GPU 推理的基础。"},
    "python": {"role": "Python 运行时", "description": "平台用它创建隔离的模型虚拟环境并安装依赖。"},
    "git": {"role": "版本控制", "description": "拉取需要源码运行的模型仓库（如 3D 生成项目）。"},
    "ollama": {"role": "文本模型运行时", "description": "用一条命令拉取并运行文本模型，默认监听 127.0.0.1:11434。"},
    "comfyui": {"role": "图像 / 视频工作流引擎", "description": "用节点工作流驱动图像、视频、超分等模型，默认监听 127.0.0.1:8188。"},
    "venv": {"role": "模型隔离环境", "description": "3D 等 Python 模型各自使用独立虚拟环境，互不污染。"},
    "llama_cpp": {"role": "本地文本模型服务", "description": "把 GGUF 权重跑成 OpenAI 兼容服务（常见 127.0.0.1:8081）。"},
    "blender": {"role": "3D 建模与渲染", "description": "开源 3D 创作软件，可用 Python / MCP 脚本化驱动。"},
    "blender_mcp": {"role": "Blender MCP 桥接", "description": "让 AI 代理通过 MCP 直接操作 Blender 场景与渲染。"},
    "ffmpeg": {"role": "音视频处理", "description": "视频拼接、转码、抽帧与音频处理的基础工具。"},
    "node": {"role": "前端 / 工具运行时", "description": "运行 MCP 服务端与前端构建工具的 JavaScript 运行时。"},
    "comfyui_nodes": {"role": "ComfyUI 扩展节点", "description": "扩展工作流能力，例如 H3 运动上下文、漫剧三视图与 GGUF 加载。"},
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
}


class OnboardingError(ValueError):
    """Invalid onboarding request."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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
        self._guide = load_guide(guide_path)
        self._lock = threading.RLock()
        self._detect_cache: tuple[float, dict[str, Any]] | None = None

    # ------------------------------------------------------------------ guide
    def guide(self) -> dict[str, Any]:
        return copy.deepcopy(self._guide)

    def category_names(self) -> dict[str, str]:
        return dict(self._guide.get("category_names") or {})

    def _route_def(self, route_id: str) -> dict[str, Any] | None:
        for route in self._guide.get("routes") or []:
            if str(route.get("id")) == str(route_id):
                return route
        return None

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

    def state(self) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
        state["steps"] = copy.deepcopy(ONBOARDING_STEPS)
        state["total_steps"] = len(ONBOARDING_STEPS)
        state["should_auto_start"] = state["status"] == "not_started"
        return state

    def should_auto_start(self) -> bool:
        with self._lock:
            return self._load_state()["status"] == "not_started"

    def status(self) -> dict[str, Any]:
        state = self.state()
        return {
            "status": state["status"],
            "route_id": state["route_id"],
            "step": state["step"],
            "completed": state["status"] == "completed",
            "should_auto_start": state["should_auto_start"],
            "completed_at": state["completed_at"],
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

    def set_route(self, route_id: str) -> dict[str, Any]:
        self._validate_route(route_id)
        with self._lock:
            state = self._load_state()
            if state["route_id"] != route_id:
                state["route_id"] = route_id
                # Route switch resets previous component choices and queued jobs.
                state["choices"] = {}
                state["deployments"] = []
            if state["status"] in {"not_started", "dismissed", "completed"}:
                state["status"] = "in_progress"
                state["started_at"] = state.get("started_at") or _now()
                state["completed_at"] = None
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
            self._save_state(state)
        return self.state()

    def skip(self) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
            state["status"] = "dismissed"
            self._save_state(state)
        return self.state()

    def complete(self, route_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
            if route_id:
                self._validate_route(route_id)
                state["route_id"] = route_id
            state["status"] = "completed"
            state["step"] = len(ONBOARDING_STEPS) - 1
            state["completed_at"] = _now()
            state["started_at"] = state.get("started_at") or state["completed_at"]
            self._save_state(state)
        return self.state()

    def reset(self) -> dict[str, Any]:
        with self._lock:
            if self.state_file.exists():
                try:
                    self.state_file.unlink()
                except OSError:
                    pass
            self._save_state(copy.deepcopy(DEFAULT_STATE))
        self._detect_cache = None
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

        from local_ai_hub.lifecycle.deploy.runner import http_json, http_ok

        guide_tools = self._guide.get("tools") or {}
        entries: list[dict[str, Any]] = []
        home = Path.home()
        probe = self._probe_network_enabled()

        def add(tool_id: str, status: str, path: str | None = None, detail: str = "", version: str | None = None) -> None:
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
                }
            )

        # ---- llama.cpp (llama-server)
        llama_exe = shutil.which("llama-server")
        llama_dir: Path | None = None
        if not llama_exe:
            candidates: list[Path] = []
            for env_name in ("LAH_LLAMA_DIR", "LLAMA_CPP_DIR"):
                raw = os.environ.get(env_name)
                if raw:
                    candidates.append(Path(raw))
            candidates.extend(
                [
                    Path("D:/llm/llama-win"),
                    Path("D:/llama.cpp"),
                    Path("C:/llama.cpp"),
                    Path("D:/AItools/llama.cpp"),
                    home / "llama.cpp",
                    home / "llama.cpp" / "build" / "bin",
                ]
            )
            for candidate in candidates:
                for name in ("llama-server.exe", "llama-server"):
                    if (candidate / name).is_file():
                        llama_exe = str(candidate / name)
                        llama_dir = candidate
                        break
                if llama_exe:
                    break
        else:
            llama_dir = Path(llama_exe).parent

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
            detail = f"已检测到 llama-server：{llama_exe}" if llama_exe else "检测到正在运行的 llama-server（未找到可执行文件）"
            if llama_running:
                detail += f" · 服务运行中（{llama_url}）"
            add("llama_cpp", "ready", llama_exe, detail)
        else:
            add("llama_cpp", "missing", None, "未检测到 llama-server，可下载 llama.cpp 或用 Ollama 运行 GGUF 模型")

        # ---- Blender
        blender_exe = shutil.which("blender")
        if not blender_exe:
            blender_candidates = [Path("D:/AItools/Blender/blender.exe")]
            blender_candidates.extend(Path(p) for p in glob.glob("C:/Program Files/Blender Foundation/*/blender.exe"))
            for candidate in blender_candidates:
                if candidate.is_file():
                    blender_exe = str(candidate)
                    break
        if blender_exe:
            add("blender", "ready", blender_exe, f"已检测到 Blender：{blender_exe}")
        else:
            add("blender", "missing", None, "未检测到 Blender，可到 blender.org 下载便携版")

        # ---- blender-mcp
        mcp_dir = None
        for candidate in (
            Path(os.environ.get("LAH_BLENDER_MCP_DIR", "")) if os.environ.get("LAH_BLENDER_MCP_DIR") else None,
            Path(os.environ.get("BLENDER_MCP_DIR", "")) if os.environ.get("BLENDER_MCP_DIR") else None,
            Path("D:/AItools/mcp/blender-mcp"),
            home / "blender-mcp",
        ):
            if candidate is not None and candidate.is_dir():
                mcp_dir = candidate
                break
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
            add("blender_mcp", "missing", None, "未检测到 blender-mcp；需要让 AI 代理操作 Blender 时安装")

        # ---- ffmpeg / node
        ffmpeg_exe = shutil.which("ffmpeg")
        add(
            "ffmpeg",
            "ready" if ffmpeg_exe else "missing",
            ffmpeg_exe,
            f"已检测到 FFmpeg：{ffmpeg_exe}" if ffmpeg_exe else "未检测到 FFmpeg（视频拼接/转码会用到）",
        )
        node_exe = shutil.which("node")
        add(
            "node",
            "ready" if node_exe else "missing",
            node_exe,
            f"已检测到 Node.js：{node_exe}" if node_exe else "未检测到 Node.js",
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
                {"id": model["category"], "name": category_names.get(model["category"], model["category"]), "count": 0, "size_gb": 0.0},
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

                comfy_up = http_ok("http://127.0.0.1:8188/system_stats", timeout=0.6)
                for tool in tools:
                    if tool["id"] == "comfyui" and comfy_up:
                        tool["detail"] = str(tool.get("detail") or "") + " · 服务运行中（127.0.0.1:8188）"
                try:
                    ollama_data = http_json("http://127.0.0.1:11434/api/tags", timeout=0.6)
                    running_names = [str(m.get("name") or "") for m in (ollama_data or {}).get("models") or []]
                    for tool in tools:
                        if tool["id"] == "ollama":
                            if running_names:
                                tool["status"] = "ready"
                            tool["detail"] = f"Ollama 服务运行中 · 已有 {len(running_names)} 个模型" if running_names else str(tool.get("detail") or "")
                except Exception:  # noqa: BLE001
                    pass
            except Exception:  # noqa: BLE001
                pass
        tools.extend(extra_tools)

        accelerator = hw.accelerator or {}
        data_disk = None
        try:
            from local_ai_hub.lifecycle.core.hardware import pick_data_disk

            data_disk = pick_data_disk(hw.disks, self.paths.data_dir)
        except Exception:  # noqa: BLE001
            data_disk = hw.disks[0] if hw.disks else None

        payload = {
            "detected_at": _now(),
            "hardware": {
                "tier": hw.tier,
                "tier_label": hw.tier_label,
                "summary": hw.summary,
                "gpu_name": accelerator.get("primary_gpu") or (hw.gpus[0].get("name") if hw.gpus else None),
                "vram_total_gb": accelerator.get("vram_total_gb"),
                "vram_free_gb": accelerator.get("vram_free_gb"),
                "has_cuda": bool(accelerator.get("has_cuda")),
                "ram_total_gb": (hw.memory or {}).get("total_gb"),
                "ram_available_gb": (hw.memory or {}).get("available_gb"),
                "data_disk": data_disk,
                "disks": hw.disks,
            },
            "toolchain": toolchain,
            "tools": tools,
            "models": models,
            "categories": categories,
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

    def _local_models_for(self, detected: dict[str, Any], category: str) -> list[dict[str, Any]]:
        items = [m for m in detected.get("models") or [] if m.get("category") == category and m.get("standalone")]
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
                if r["coverage"]["required_total"] and r["coverage"]["required_ready"] == r["coverage"]["required_total"]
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
    def _catalog_options(self, category: str, hw: Any) -> list[dict[str, Any]]:
        from local_ai_hub.lifecycle.core.recommender import FIT_ORDER

        evaluations: list[dict[str, Any]] = []
        try:
            models = self.c.catalog.models(category=category)
        except Exception:  # noqa: BLE001
            models = []
        for model in models:
            try:
                evaluation = self.c.recommender.evaluate_model(model, hw)
            except Exception:  # noqa: BLE001
                continue
            evaluations.append({"model": model, **evaluation})

        usable = [e for e in evaluations if e.get("usable")]
        usable.sort(
            key=lambda e: (
                str(e["model"].get("source_type") or "official") == "community",
                not bool(e["model"].get("community_pick")),
                -FIT_ORDER.get(str(e.get("fit")), 0),
                -float(e.get("score") or 0.0),
                -float(e["model"].get("quality_score") or 0.0),
            )
        )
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
                    "installed": installed,
                    "reasons": list(item.get("reasons") or []),
                    "warnings": list(item.get("warnings") or []),
                    "description": model.get("description") or "",
                    "source_type": model.get("source_type") or "official",
                    "community_pick": bool(model.get("community_pick")),
                    "eta_minutes": round(size_gb * 1024.0 / ASSUMED_DOWNLOAD_MBPS / 60.0 + PER_MODEL_OVERHEAD_MINUTES, 1),
                }
            )
        return options

    def _local_option(self, model: dict[str, Any]) -> dict[str, Any]:
        return {
            "key": f"local:{model.get('uid')}",
            "kind": "local",
            "uid": model.get("uid"),
            "name": model.get("name"),
            "label": f"复用本机 · {model.get('name')}",
            "size_gb": float(model.get("size_gb") or 0.0),
            "runtime": model.get("runtime"),
            "role": model.get("role"),
            "description": model.get("description") or "",
            "path": model.get("install_path"),
            "status": "ready",
        }

    def plan(self, route_id: str | None = None, *, detected: dict[str, Any] | None = None) -> dict[str, Any]:
        state = self._load_state()
        rid = str(route_id or state.get("route_id") or "")
        route = self._route_def(rid)
        if route is None:
            raise OnboardingError("请先选择一条引导路线" if not rid else f"未知的引导路线：{rid}")
        data = detected or self.detect()
        hw = self.c.snapshot()

        choices = state.get("choices") or {}
        components: list[dict[str, Any]] = []
        totals = {"download_gb": 0.0, "eta_minutes": 0.0, "ready": 0, "deploy": 0, "skipped": 0, "manual": 0, "unavailable": 0}
        warnings: list[str] = []

        for comp in route.get("components") or []:
            category = str(comp.get("category"))
            tool_id = str(comp.get("tool_id") or "")
            if tool_id:
                tool = self._tool_entry(data, tool_id)
                local_options = [self._tool_option(tool)] if tool and tool.get("status") == "ready" else []
                catalog_options: list[dict[str, Any]] = []
            else:
                local_options = [self._local_option(m) for m in self._local_models_for(data, category)]
                catalog_options = self._catalog_options(category, hw)
            usable_catalog = [o for o in catalog_options if o.get("usable")]
            options = local_options + catalog_options
            by_key = {o["key"]: o for o in options}

            choice = choices.get(comp["id"])
            selected: dict[str, Any] | None = None
            if choice == "skip":
                selected = None
            elif choice in by_key:
                selected = by_key[choice]
            elif local_options:
                selected = local_options[0]
            elif usable_catalog:
                selected = usable_catalog[0]
            elif catalog_options:
                selected = catalog_options[0]

            if choice == "skip":
                status = "skipped"
            elif selected is None:
                status = "manual" if comp.get("manual_hint") or not catalog_options else "unavailable"
            elif selected["kind"] == "local":
                status = "ready"
            elif selected.get("installed"):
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
                if selected is not None and selected["kind"] == "catalog":
                    note = "当前硬件不满足该模型的最低需求：" + "；".join(selected.get("reasons") or [])
                else:
                    note = "当前硬件与目录里没有可用的该品类模型。"
            elif status == "deploy" and selected is not None and selected.get("warnings"):
                note = "；".join(selected["warnings"])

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
                    "selected": selected,
                    "options": options,
                    "note": note,
                    "manual_hint": comp.get("manual_hint") or "",
                }
            )

        disk = ((data.get("hardware") or {}).get("data_disk") or {})
        disk_free = float(disk.get("free_gb") or 0.0)
        if totals["download_gb"] > 0 and disk_free > 0 and disk_free < totals["download_gb"] + 5.0:
            warnings.append(
                f"下载空间偏紧：需要约 {totals['download_gb']:g} GB，目标盘 {disk.get('mount') or ''} 仅剩 {disk_free:.1f} GB"
            )
        hints = (hw.recommendations_hint or []) if hasattr(hw, "recommendations_hint") else []
        for hint in hints:
            if hint and ("建议" in hint or "未检测到" in hint) and hint not in warnings:
                warnings.append(str(hint))

        return {
            "route": {
                "id": route.get("id"),
                "name": route.get("name"),
                "icon": route.get("icon"),
                "tagline": route.get("tagline"),
                "description": route.get("description"),
            },
            "components": components,
            "totals": {
                **totals,
                "disk_free_gb": round(disk_free, 1),
                "disk_mount": disk.get("mount") or "",
            },
            "warnings": warnings,
            "choices": dict(choices),
            "deployments": copy.deepcopy(state.get("deployments") or []),
        }

    # ------------------------------------------------------------------ deploy
    def deploy(self, route_id: str | None = None) -> dict[str, Any]:
        """Create deployment jobs for every catalog component selected in the plan."""

        from local_ai_hub.lifecycle.deploy.engine import DeploymentConflict

        plan = self.plan(route_id)
        created: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        for comp in plan["components"]:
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
            try:
                dep = self.c.engine.submit(model_id, runtime=None, options=None)
                created.append(
                    {
                        "component_id": comp["id"],
                        "component_title": comp.get("title"),
                        "model_id": model_id,
                        "model_name": selected.get("name"),
                        "deployment_id": dep.get("id"),
                    }
                )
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
            except Exception as exc:  # noqa: BLE001 - keep submitting the rest
                errors.append(
                    {
                        "component_id": comp["id"],
                        "model_id": model_id,
                        "name": selected.get("name"),
                        "error": str(exc),
                    }
                )

        if created:
            with self._lock:
                state = self._load_state()
                existing_ids = {d.get("deployment_id") for d in state.get("deployments") or [] if isinstance(d, dict)}
                merged = list(state.get("deployments") or [])
                for item in created:
                    if item.get("deployment_id") not in existing_ids:
                        merged.append({**item, "created_at": _now()})
                state["deployments"] = merged
                if state["status"] in {"not_started", "dismissed"}:
                    state["status"] = "in_progress"
                    state["started_at"] = state.get("started_at") or _now()
                self._save_state(state)

        return {"created": created, "skipped": skipped, "errors": errors}

    def deployment_status(self) -> list[dict[str, Any]]:
        state = self._load_state()
        result: list[dict[str, Any]] = []
        for rec in state.get("deployments") or []:
            if not isinstance(rec, dict):
                continue
            dep_id = str(rec.get("deployment_id") or "")
            dep = None
            try:
                dep = self.c.store.get_deployment(dep_id)
            except Exception:  # noqa: BLE001
                dep = None
            result.append(
                {
                    "component_id": rec.get("component_id"),
                    "component_title": rec.get("component_title"),
                    "deployment_id": dep_id,
                    "model_id": rec.get("model_id"),
                    "model_name": rec.get("model_name"),
                    "status": (dep or {}).get("status") or "missing",
                    "progress": int((dep or {}).get("progress") or 0),
                    "current_stage": (dep or {}).get("current_stage"),
                    "error": (dep or {}).get("error"),
                }
            )
        return result

    def summary(self) -> dict[str, Any]:
        """Compact payload for dashboards / MCP / tests."""

        state = self.state()
        detected = self.detect()
        return {
            "status": state["status"],
            "route_id": state["route_id"],
            "step": state["step"],
            "completed": state["status"] == "completed",
            "should_auto_start": state["should_auto_start"],
            "completed_at": state["completed_at"],
            "totals": detected.get("totals"),
            "routes": [
                {"id": r["id"], "name": r["name"], "recommended": r["recommended"], "coverage": r["coverage"]}
                for r in self.routes(detected)
            ],
            "deployments": self.deployment_status(),
        }