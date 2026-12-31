"""Provider layer for AI comic-drama stages.

Every pipeline stage (script / assets / whitebox / keyframe / video / voice /
upscale / compose) resolves a provider through :class:`ProviderRegistry`.
Real providers are optional: when nothing is configured the registry reports
``available: False`` and the pipeline writes clearly-labelled placeholder
previews (``simulated: True``) instead of pretending a generation succeeded.

Capability detection never blocks on the network in tests / offline mode:
when ``LAH_DISABLE_NETWORK`` is ``1/true/yes/on`` every capability is reported
unavailable, no process is started or killed and no model is downloaded.

Extension points
----------------
* ``register_adapter(kind, name, config)`` persists a custom model / TTS adapter
  under ``<data_dir>/drama/adapters.json``; it is picked via
  ``project.settings.providers[kind] = {"mode": "auto", "adapter": name}``.
* Workflow bindings persist under ``<data_dir>/drama/workflow_bindings.json``:
  a discovered ComfyUI workflow (user / blueprint / subgraph / custom-node)
  can be bound to a drama stage without editing the built-in pack JSON.
* ``override(kind, provider)`` injects a provider instance (tests / plugins).

A provider is any object with ``execute(request: dict) -> dict`` (see
:class:`StageProvider`).  The returned dict carries ``status`` (``done`` /
``preview`` / ``skipped``), an optional ``artifact`` descriptor, ``simulated``,
``provider`` and an optional ``note``.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import ipaddress
import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Protocol

from local_ai_hub.comfy_stacks import (
    build_qwen_image_graph,
    local_weight_files,
    pick_qwen_image_weights,
)

from . import routing, workflow_graph
from .models import PROVIDER_KINDS, STAGE_LABELS, DramaValidationError

PROVIDER_LABELS: dict[str, str] = {
    "llm": "文本模型（剧本 / 对白润色）",
    "image": "图像模型（角色设定 / 关键帧）",
    "whitebox": "白模预演",
    "video": "图生视频",
    "voice": "配音 / 音效",
    "upscale": "超分（让画面更清晰）",
    "compose": "合成导出（ffmpeg）",
}
PROVIDER_HINTS: dict[str, str] = {
    "llm": (
        "启动本机的 Ollama 或 llama.cpp，或在「设置 → 外部模型服务」里添加一个在线模型服务，"
        "就能真正生成剧本；现在先显示占位预览。"
    ),
    "image": "启动本机 ComfyUI，并在「去准备」里选一个出图工作流，就能真正出图；现在先显示占位关键帧。",
    "whitebox": "启动本机 ComfyUI，并在「去准备」里选一个白模工作流，就能生成白模预演；现在先显示占位白模分镜。",
    "video": (
        "启动本机 ComfyUI，并在「去准备」里选一个图生视频工作流（如 MiniMax H3），"
        "就能生成镜头；现在先显示视频计划占位。"
    ),
    "voice": (
        "启动本机 IndexTTS / CosyVoice，或在「去准备」里填一个在线配音服务地址，就能配音；现在先显示配音清单占位。"
    ),
    "upscale": "如果电脑里装了 SeedVR2，启动 ComfyUI 后在「去准备」里选超分工作流即可；现在先显示超分计划占位。",
    "compose": "装好 ffmpeg，并且所有镜头都已有真实视频后，就会自动合成成片；现在先显示成片清单预览。",
}

# Provider kind -> workflow-pack template stage.  ``None`` means no ComfyUI pack.
KIND_STAGE: dict[str, str | None] = {
    "llm": None,
    "image": "keyframe",
    "whitebox": "whitebox",
    "video": "video",
    "voice": "voice",
    "upscale": "upscale",
    "compose": None,
}

# Secondary resource hints per stage: what the missing side needs before a real run.
STAGE_SECONDARY_HINTS: dict[str, str] = {
    "whitebox": "完整白模（方块人 + 运镜箭头）需要 Drama3Panel 自定义节点；未安装时回退到内置 SVG 占位分镜。",
    "video": "图生视频需对应视频模型与自定义节点（如 MiniMax H3 / Wan / LTX），缺模型或节点时无法真实出片。",
    "upscale": "超分需 SeedVR2 权重；未安装时仅生成超分计划占位。",
}

# Local TTS default probe ports per engine (IndexTTS WebUI / CosyVoice WebUI).
TTS_PROBE_PORTS: dict[str, list[int]] = {
    "IndexTTS": [9880, 9881],
    "CosyVoice": [50000, 9880],
}
TTS_START_COMMAND: dict[str, str] = {
    "IndexTTS": "python webui.py --port {port}",
    "CosyVoice": "python webui.py --port {port}",
}
#: Default endpoint shown in the desktop TTS dialog; derived from the same
#: probe table so the placeholder can never drift from the real detected port.
TTS_DEFAULT_ENDPOINT = f"http://127.0.0.1:{TTS_PROBE_PORTS['IndexTTS'][0]}/"

_OFFLINE_TOKENS = {"1", "true", "yes", "on"}
_ADAPTER_URL_MESSAGE = "适配器地址必须以 http:// 或 https:// 开头且指向合法主机（远程地址需使用 https）"


def _adapter_host_is_local(host: str) -> bool:
    lowered = host.lower()
    if lowered in {"localhost", "127.0.0.1", "::1"}:
        return True
    if lowered.endswith((".localhost", ".local", ".lan", ".internal")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else None
    target = mapped if mapped is not None else ip
    return bool(target.is_loopback or target.is_private)


def _validate_adapter_url(config: dict[str, Any], key: str) -> None:
    """Validate a ``base_url`` / ``probe_url`` stored on an adapter config."""

    raw = config.get(key)
    if raw is None or str(raw).strip() == "":
        return
    url = str(raw).strip()
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        raise DramaValidationError(_ADAPTER_URL_MESSAGE) from None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise DramaValidationError(_ADAPTER_URL_MESSAGE)
    if parsed.username or parsed.password:
        raise DramaValidationError("适配器地址不应包含用户名或密码")
    if parsed.scheme == "http" and not _adapter_host_is_local(parsed.hostname):
        raise DramaValidationError("远程适配器地址需使用 https；本机/局域网地址可使用 http://")


class StageProvider(Protocol):
    def execute(self, request: dict[str, Any]) -> dict[str, Any]: ...


class ProviderError(RuntimeError):
    """A real provider failed to produce its artifact."""


# Imported after ``ProviderError`` to break the providers ↔ adapters cycle:
# adapters references only the error class, not the registry.
from . import adapters  # noqa: E402


class ProviderRegistry:
    """Resolves the provider (or placeholder) for every drama stage kind."""

    def __init__(self, service: Any):
        self.service = service
        self._overrides: dict[str, Any] = {}
        self._adapters: dict[str, dict[str, Any]] = {}
        self._bindings: dict[str, dict[str, Any]] = {}
        self._capability_cache: dict[str, Any] | None = None
        self._load_adapters()
        self._load_bindings()

    # ------------------------------------------------------------- adapters
    def _adapters_file(self) -> Any:
        store = getattr(self.service, "store", None)
        return store.root / "adapters.json" if store is not None else None

    def _bindings_file(self) -> Any:
        store = getattr(self.service, "store", None)
        return store.root / "workflow_bindings.json" if store is not None else None

    def _load_adapters(self) -> None:
        path = self._adapters_file()
        if path is None or not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            for key, value in data.items():
                if not isinstance(value, dict):
                    continue
                try:
                    _validate_adapter_url(value, "base_url")
                    _validate_adapter_url(value, "probe_url")
                except DramaValidationError:
                    continue
                self._adapters[str(key)] = dict(value)

    def _load_bindings(self) -> None:
        path = self._bindings_file()
        if path is None or not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            self._bindings = {str(k): dict(v) for k, v in data.items() if isinstance(v, dict)}

    def _save_bindings(self) -> None:
        path = self._bindings_file()
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self._bindings, ensure_ascii=False, indent=2), encoding="utf-8")

    def register_adapter(self, kind: str, name: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
        if kind not in PROVIDER_KINDS:
            raise DramaValidationError(f"未知适配器类型：{kind}；可选：{', '.join(PROVIDER_KINDS)}")
        if not name or not str(name).strip():
            raise DramaValidationError("适配器名称不能为空")
        config = dict(config or {})
        _validate_adapter_url(config, "base_url")
        _validate_adapter_url(config, "probe_url")
        entry = {"kind": kind, "name": str(name).strip(), **config}
        self._adapters[entry["name"]] = entry
        path = self._adapters_file()
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(self._adapters, ensure_ascii=False, indent=2), encoding="utf-8")
        self.invalidate()
        return entry

    def list_adapters(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._adapters.values()]

    def register_local_tts(self, name: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
        """Register a local IndexTTS / CosyVoice project as a voice adapter."""

        config = dict(config or {})
        config.setdefault("kind", "voice")
        config.setdefault("engine", "local_tts")
        return self.register_adapter("voice", name, config)

    def override(self, kind: str, provider: Any) -> None:
        if kind not in PROVIDER_KINDS:
            raise DramaValidationError(f"未知能力类型：{kind}")
        self._overrides[kind] = provider
        self.invalidate()

    def clear_override(self, kind: str | None = None) -> None:
        if kind is None:
            self._overrides.clear()
        else:
            self._overrides.pop(kind, None)
        self.invalidate()

    def invalidate(self) -> None:
        self._capability_cache = None

    # ------------------------------------------------------------- env / refs
    @staticmethod
    def _offline() -> bool:
        return os.environ.get("LAH_DISABLE_NETWORK", "").strip().lower() in _OFFLINE_TOKENS

    def _container(self) -> Any:
        return getattr(self.service, "container", None)

    def _paths(self) -> Any:
        container = self._container()
        paths = getattr(container, "paths", None) if container is not None else None
        return paths or getattr(self.service, "paths", None)

    def _workbench(self) -> Any:
        container = self._container()
        return getattr(container, "workbench", None) if container is not None else None

    def _templates(self) -> Any:
        return getattr(self.service, "templates", None)

    # ------------------------------------------------------------- resolving
    def _endpoint_service(self) -> Any:
        """Open the sealed :class:`EndpointService`; ``None`` when no data dir exists."""

        paths = self._paths()
        if paths is None:
            data_dir = getattr(self.service, "data_dir", None)
            if data_dir is None:
                return None
            paths = data_dir
        try:
            from local_ai_hub.lifecycle.services.endpoints import EndpointService

            return EndpointService(paths)
        except Exception:  # noqa: BLE001 - corrupt / missing registry degrades to unavailable
            return None

    def resolve(
        self,
        kind: str,
        project: dict[str, Any] | None = None,
        stage: str | None = None,
    ) -> Any | None:
        """Return a real provider for ``kind`` / ``stage`` or ``None`` when only preview is possible.

        ``stage`` accepts a drama stage name (``script`` / ``assets`` / ``keyframe`` ...);
        omitted stages keep the legacy ``kind`` mapping.  Cloud routes resolve strictly:
        a misconfigured cloud route raises :class:`ProviderError` and never falls back
        to a local or placeholder provider.
        """

        if kind not in PROVIDER_KINDS:
            raise DramaValidationError(f"未知能力类型：{kind}")
        effective_stage = routing.derive_stage(kind, stage)
        route = routing.route_for(project, effective_stage) if effective_stage else {"mode": "local"}
        if route.get("mode") == "cloud":
            return self._resolve_cloud(effective_stage or kind, route)
        if project is not None:
            cfg = ((project.get("settings") or {}).get("providers") or {}).get(kind) or {}
            if cfg.get("mode") == "placeholder":
                return None
        override = self._overrides.get(kind)
        if override is not None:
            return override
        adapter = self._match_adapter(kind, project)
        if adapter is not None:
            return self._build_adapter(kind, adapter)
        info = self.capabilities().get(kind) or {}
        if not info.get("available"):
            return None
        return self._build_native(kind, project)

    def _resolve_cloud(self, stage: str, route: dict[str, str]) -> Any:
        """Build the strict cloud adapter for ``stage``; failures raise ``ProviderError``."""

        label = routing.STAGE_LABELS.get(stage, stage)
        if stage not in routing.CLOUD_SUPPORTED_STAGES:
            raise ProviderError(f"「{label}」仅支持本机运行，不能切换为云端模型")
        endpoint_id = str(route.get("endpoint_id") or "").strip()
        if not endpoint_id:
            raise ProviderError(f"「{label}」已切换云端，但尚未选择模型服务端点")
        service = self._endpoint_service()
        if service is None:
            raise ProviderError("当前环境缺少本地数据目录，无法读取模型服务端点配置")
        try:
            record = service.get_endpoint(endpoint_id)
        except Exception:  # noqa: BLE001 - missing / corrupt endpoint record
            raise ProviderError(f"云端模型服务端点不存在或已损坏：{endpoint_id}") from None
        ok, reason = routing.cloud_eligible(record)
        if not ok:
            raise ProviderError(reason or "云端模型服务端点不可用")
        model = (
            str(route.get("model") or "").strip()
            or str(record.get("model") or (record.get("models") or [None])[0] or "").strip()
        )
        if not model:
            raise ProviderError("云端模型未指定模型名，请在环节设置中选择模型")
        cloud_record: dict[str, Any] = dict(record)
        cloud_record["model"] = model
        if str(route.get("voice") or "").strip():
            cloud_record["voice"] = str(route["voice"]).strip()
        if stage == "script":
            return adapters.OpenAICompatibleTextProvider(self, cloud_record, cloud=True)
        if stage in {"assets", "keyframe"}:
            return adapters.OpenAIImageProvider(self, cloud_record)
        if stage == "voice":
            return adapters.OpenAITTSProvider(self, cloud_record, cloud=True)
        raise ProviderError(f"「{label}」不支持云端模型")

    def _match_adapter(self, kind: str, project: dict[str, Any] | None) -> dict[str, Any] | None:
        name: Any = None
        if project is not None:
            cfg = ((project.get("settings") or {}).get("providers") or {}).get(kind) or {}
            name = cfg.get("adapter")
        if isinstance(name, str) and name in self._adapters:
            return self._adapters[name]
        if name is None:
            for record in self._adapters.values():
                if record.get("kind") == kind:
                    return record
        return None

    def _build_adapter(self, kind: str, record: dict[str, Any]) -> Any:
        if kind == "llm":
            return adapters.OpenAICompatibleTextProvider(self, record)
        if kind == "voice":
            return adapters.OpenAITTSProvider(self, record)
        pack_id = record.get("workflow_pack")
        pack: dict[str, Any] = {}
        if isinstance(pack_id, str):
            pack = next((p for p in self._workflow_packs() if p.get("id") == pack_id), {})
        return adapters.ComfyUIWorkflowProvider(self, pack, kind=kind)

    def _build_native(self, kind: str, project: dict[str, Any] | None) -> Any:
        if kind == "llm":
            record = self._detect_llm() or {}
            return adapters.OpenAICompatibleTextProvider(self, record)
        if kind == "compose":
            return adapters.FFmpegComposeProvider(self)
        if kind == "video":
            # Mainline video is MiniMax H3 NVFP4 via tela 0.6.1 (never Wan/LTX or PNG fallback).
            return adapters.TelaH3Provider(self)
        pack = self._pack_for(kind, project) or {}
        return adapters.ComfyUIWorkflowProvider(self, pack, kind=kind)

    # ------------------------------------------------------------- detection
    def _detect_llm(self) -> dict[str, Any] | None:
        if self._offline():
            return None
        entry = self._detect_endpoint_llm()
        if entry is not None:
            return entry
        # Prefer the configured local llama.cpp port (carries API key) before
        # falling back to scanned workbench records.
        local = self._probe_local_llm()
        if local is not None:
            return local
        return self._detect_workbench_llm()

    def _detect_endpoint_llm(self) -> dict[str, Any] | None:
        paths = self._paths()
        if paths is None:
            return None
        try:
            from local_ai_hub.lifecycle.services.endpoints import EndpointService

            service = EndpointService(paths)
            entries = service.list_endpoints()
        except Exception:  # noqa: BLE001 - service may be absent / corrupt; degrade to unavailable
            return None

        def online(entry: dict[str, Any]) -> bool:
            if not entry.get("enabled", True):
                return False
            probe = entry.get("last_probe") or {}
            return entry.get("status") == "online" or bool(probe.get("ok"))

        def local_only(entry: dict[str, Any]) -> bool:
            host = routing.parse_host(str(entry.get("base_url") or ""))
            return host is not None and routing.host_is_private(host)

        # Local LLM detection must never pick a public cloud endpoint; only
        # loopback / private LAN / local DNS registrations qualify.
        eligible = [entry for entry in entries if online(entry) and local_only(entry)]
        ordered = sorted(eligible, key=lambda e: 0 if e.get("protocol") == "openai" else 1)
        return ordered[0] if ordered else None

    def _detect_workbench_llm(self) -> dict[str, Any] | None:
        workbench = self._workbench()
        if workbench is None:
            return None
        try:
            models = workbench.list_models()
        except Exception:  # noqa: BLE001
            return None
        for model in models:
            if model.get("workbench_type") != "chat" or not model.get("supported"):
                continue
            if model.get("status") == "running" or model.get("endpoint"):
                return {
                    "id": model.get("uid"),
                    "name": model.get("name"),
                    "model": model.get("model_id") or model.get("runtime_model") or "",
                    "models": [],
                    "protocol": "local",
                    "base_url": model.get("endpoint") or "",
                }
        return None

    def _workflow_packs(self) -> list[dict[str, Any]]:
        templates = self._templates()
        builtin: list[dict[str, Any]] = []
        if templates is not None:
            try:
                builtin = templates.list_kind("workflow_packs")
            except Exception:  # noqa: BLE001
                builtin = []
        # Persisted stage bindings override / augment built-in packs.
        merged: dict[str, dict[str, Any]] = {str(p.get("id")): dict(p) for p in builtin}
        for stage, binding in self._bindings.items():
            entry = dict(binding)
            entry.setdefault("stage", stage)
            merged[str(entry.get("id") or f"binding-{stage}")] = entry
        return list(merged.values())

    @staticmethod
    def _has_workflow(pack: dict[str, Any]) -> bool:
        workflow = pack.get("workflow")
        if isinstance(workflow, dict) and workflow:
            return True
        ref = pack.get("workflow_ref")
        return isinstance(ref, dict) and bool(str(ref.get("path") or ""))

    @staticmethod
    def _local_weight_files(models_dir: Path, folders: tuple[str, ...]) -> list[str]:
        """Relative names of substantial weight files in ComfyUI model subfolders."""

        return local_weight_files(models_dir, folders)

    @staticmethod
    def _pick_local_weight(
        candidates: list[str],
        required: tuple[str, ...],
        prefer: tuple[tuple[str, int], ...],
        exclude: tuple[str, ...] = (),
    ) -> str | None:
        best: str | None = None
        best_score = -(10**9)
        for name in candidates:
            low = name.lower()
            if any(token in low for token in exclude):
                continue
            if not all(token in low for token in required):
                continue
            score = sum(weight for token, weight in prefer if token in low)
            if low.endswith(".safetensors"):
                score += 1
            if best is None or score > best_score:
                best, best_score = name, score
        return best

    @classmethod
    def _local_qwen_image_pack(cls, comfy: dict[str, Any]) -> dict[str, Any] | None:
        """Build a native Qwen-Image 2.1 API workflow from the local ComfyUI files.

        The generic checkpoint template cannot run a ``diffusion_models`` +
        ``text_encoders`` + ``vae`` stack (Qwen-Image 2.1); choosing the right
        loader nodes here lets a real local install generate keyframes without
        any manual model-name wiring.
        """

        root = str(comfy.get("root") or "").strip()
        if not root:
            return None
        models_dir = Path(root) / "models"
        picked = pick_qwen_image_weights(
            cls._local_weight_files(models_dir, ("diffusion_models", "unet")),
            cls._local_weight_files(models_dir, ("text_encoders", "clip")),
            cls._local_weight_files(models_dir, ("vae",)),
        )
        if not picked:
            return None
        unet, clip, vae = picked["unet"], picked["clip"], picked["vae"]
        graph = build_qwen_image_graph(
            unet,
            clip,
            vae,
            prompt="{{prompt}}",
            negative_prompt="{{negative_prompt}}",
            width="{{width}}",
            height="{{height}}",
            seed="{{seed}}",
            steps=30,
            cfg=1.0,
            sampler="euler",
            scheduler="simple",
            filename_prefix="lah-keyframe",
        )
        return {
            "id": "comfyui-qwen-image-2.1",
            "name": "Qwen-Image 2.1 本机文生图（关键帧）",
            "stage": "keyframe",
            "engine": "comfyui",
            "source": "local-detected",
            "description": "按本机已安装的 Qwen-Image 2.1 权重自动组图（UNETLoader + CLIPLoader + VAELoader）。",
            "models": [unet, clip, vae],
            "prompt_tokens": ["prompt", "negative_prompt", "width", "height", "seed"],
            "workflow_format": "api",
            "workflow": graph,
        }

    @staticmethod
    def _checkpoint_models(comfy: dict[str, Any]) -> list[str]:
        raw = comfy.get("checkpoint_models")
        if isinstance(raw, list):
            return [str(x) for x in raw if str(x).strip()]
        return []

    @classmethod
    def _fill_checkpoint_placeholders(cls, graph: dict[str, Any], comfy: dict[str, Any]) -> None:
        checkpoints = cls._checkpoint_models(comfy)
        if not checkpoints or not isinstance(graph, dict):
            return
        for node in graph.values():
            if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
                continue
            for key, value in list(node["inputs"].items()):
                if isinstance(value, str) and value == "__CHECKPOINT__":
                    node["inputs"][key] = checkpoints[0]

    def _pack_for(
        self, kind: str, project: dict[str, Any] | None, comfy: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        stage = KIND_STAGE.get(kind)
        if not stage:
            return None
        packs = self._workflow_packs()
        if project is not None:
            cfg = ((project.get("settings") or {}).get("providers") or {}).get(kind) or {}
            preferred = cfg.get("workflow_pack")
            if isinstance(preferred, str):
                for pack in packs:
                    if pack.get("id") == preferred and pack.get("stage") == stage and self._has_workflow(pack):
                        return pack
        # Stage binding persisted from the discovered-workflow picker wins next.
        binding = self._bindings.get(stage)
        if binding is not None and self._has_workflow(binding):
            return binding
        if kind == "image":
            status = comfy if comfy is not None else self._comfy_status()
            local_pack = self._local_qwen_image_pack(status)
            if local_pack is not None:
                return local_pack
        return next((p for p in packs if p.get("stage") == stage and self._has_workflow(p)), None)

    # --------------------------------------------------- workflow bindings API
    def list_workflow_bindings(self) -> dict[str, dict[str, Any]]:
        return {stage: dict(entry) for stage, entry in self._bindings.items()}

    def _normalize_workflow_ref_path(self, ref: dict[str, Any]) -> str:
        """Normalise a picked workflow path to ComfyUI-root-relative when possible."""

        raw = str(ref.get("path") or "").strip()
        if not raw:
            return ""
        path = Path(raw)
        if path.is_absolute():
            root = str(self._comfy_status().get("root") or "")
            if root:
                try:
                    return path.resolve().relative_to(Path(root).resolve()).as_posix()
                except (OSError, ValueError):
                    return str(path)
            return str(path)
        return raw

    def bind_workflow(self, stage: str, ref: dict[str, Any], *, name: str = "") -> dict[str, Any]:
        """Bind a discovered ComfyUI workflow to a drama stage.

        ``ref`` accepts an absolute path picked from discovery or a ComfyUI-root
        relative path; absolute paths are stored root-relative so moving the
        ComfyUI install keeps resolving the same workflow.
        """

        if stage not in {"keyframe", "whitebox", "video", "voice", "upscale", "assets"}:
            raise DramaValidationError(f"未知阶段：{stage}")
        if not isinstance(ref, dict) or not str(ref.get("path") or "").strip():
            raise DramaValidationError("工作流引用缺少 path")
        rel = self._normalize_workflow_ref_path(ref)
        entry = {
            "id": f"binding-{stage}",
            "name": name or rel,
            "stage": stage,
            "engine": "comfyui",
            "source": "discovered",
            "workflow": None,
            "workflow_ref": {"path": rel, "origin": str(ref.get("origin") or "user")},
        }
        self._bindings[stage] = entry
        self._save_bindings()
        self.invalidate()
        return entry

    def unbind_workflow(self, stage: str) -> None:
        self._bindings.pop(stage, None)
        self._save_bindings()
        self.invalidate()

    def validate_workflow_ref(self, stage: str, ref: dict[str, Any]) -> dict[str, Any]:
        """Dry-run validate a discovered workflow for ``stage`` without binding it.

        Resolves the UI/blueprint workflow into an API graph where possible,
        fills stage model placeholders, and reports real blockers (subgraph
        boundaries, missing model files, unknown nodes).  Never submits a job.
        """

        if stage not in {"keyframe", "whitebox", "video", "voice", "upscale", "assets"}:
            raise DramaValidationError(f"未知阶段：{stage}")
        if not isinstance(ref, dict) or not str(ref.get("path") or "").strip():
            raise DramaValidationError("工作流引用缺少 path")
        rel = self._normalize_workflow_ref_path(ref)
        entry = {
            "id": f"preview-{stage}",
            "name": rel,
            "stage": stage,
            "workflow": None,
            "workflow_ref": {"path": rel, "origin": str(ref.get("origin") or "user")},
        }
        comfy = self._comfy_status()
        root = str(comfy.get("root") or "")
        root_path = Path(root) if root else None
        models_dir = root_path / "models" if root_path else None
        graph, report = workflow_graph.resolve_pack_graph(entry, root_path, models_dir=models_dir)
        self._fill_checkpoint_placeholders(graph, comfy)
        validation = workflow_graph.validate_api_graph(graph, models_dir=models_dir) if graph else report
        report = dict(report)
        report.update(
            {
                "stage": stage,
                "graph_nodes": len(graph),
                "valid": (
                    bool(graph)
                    and bool(validation.get("valid"))
                    and not validation.get("placeholders")
                    and not validation.get("missing_models")
                    and not report.get("boundary")
                ),
                "errors": list(validation.get("errors") or []),
                "warnings": list(validation.get("warnings") or []),
                "missing_models": list(validation.get("missing_models") or []),
                "unknown_nodes": list(validation.get("unknown_nodes") or []),
                "placeholders": list(validation.get("placeholders") or []),
            }
        )
        report["trial"] = workflow_graph.trial_run("", graph) if graph else {}
        return report

    # ------------------------------------------------------------- comfy status
    def _comfy_status(self) -> dict[str, Any]:
        workbench = self._workbench()
        if workbench is None:
            return {"running": False, "url": ""}
        try:
            status = workbench.comfyui_status()
        except Exception:  # noqa: BLE001
            return {"running": False, "url": ""}
        return dict(status)

    @staticmethod
    def _workflow_entries(status: dict[str, Any]) -> list[dict[str, str]]:
        """Normalise discovered workflow entries to ``{rel, origin, path}``."""

        entries = status.get("workflow_entries")
        if isinstance(entries, list):
            out: list[dict[str, str]] = []
            for item in entries:
                if not isinstance(item, dict):
                    continue
                rel = str(item.get("rel") or item.get("path") or "")
                if rel:
                    out.append(
                        {
                            "rel": rel,
                            "origin": str(item.get("origin") or "user"),
                            "path": str(item.get("path") or rel),
                        }
                    )
            return out
        # Backward compat: status.workflows is a list of relative paths.
        root = Path(str(status.get("root") or ""))
        base = root / "user" / "default" / "workflows"
        out = []
        for rel in [str(x) for x in (status.get("workflows") or [])]:
            path = (base / rel).as_posix() if not rel.startswith("custom_nodes/") else (root / rel).as_posix()
            out.append({"rel": rel, "origin": "user", "path": path})
        return out

    @staticmethod
    def _classify_workflow(rel_name: str, payload: Any = None) -> set[str]:
        text = rel_name.lower().replace("\\", "/")
        # Filename wins: H3/MiniMax examples also mention Qwen text encoders inside,
        # which must not misclassify a video workflow as a keyframe workflow.
        if any(k in text for k in ("h3-motion", "minimax", "i2v", "图生视频", "参考视频", "fl2va", "ref2va")):
            return {"video"}
        if any(k in text for k in ("seedvr", "upscale", "超分", "放大", "esrgan")):
            return {"upscale"}
        if any(k in text for k in ("indextts", "index-tts", "cosyvoice", "tts", "配音", "语音", "audio")):
            return {"voice"}
        if any(k in text for k in ("whitebox", "白模", "预演")):
            return {"whitebox"}
        if any(k in text for k in ("qwen", "flux", "生图", "出图", "资产", "keyframe", "关键帧", "post1")):
            return {"keyframe"}
        node_types: list[str] = []
        if isinstance(payload, dict):
            for node in payload.get("nodes") or []:
                if isinstance(node, dict):
                    node_types.append(str(node.get("type") or "").lower())
            for _key, node in payload.items():
                if isinstance(node, dict) and node.get("class_type"):
                    node_types.append(str(node.get("class_type") or "").lower())
        blob = text + " " + " ".join(node_types)
        stages: set[str] = set()
        if any(k in blob for k in ("seedvr", "upscale", "超分", "放大", "esrgan")):
            stages.add("upscale")
        if any(
            k in blob
            for k in (
                "h3-motion",
                "minimax_h3",
                "h3_motion",
                "fl2va",
                "ref2va",
                "i2v",
                "图生视频",
                "参考视频",
                "video",
                "视频",
            )
        ):
            stages.add("video")
        if any(k in blob for k in ("indextts", "index-tts", "cosyvoice", "tts", "配音", "语音", "audio")):
            stages.add("voice")
        if any(k in blob for k in ("whitebox", "白模", "预演")):
            stages.add("whitebox")
        if any(k in blob for k in ("qwen", "flux", "image", "生图", "出图", "资产", "keyframe", "关键帧", "post1")):
            stages.add("keyframe")
        return stages

    def _comfy_workflows_by_stage(self, status: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
        """Discovered ComfyUI workflows classified by drama stage (with origin)."""

        out: dict[str, list[dict[str, str]]] = {
            stage: [] for stage in ("keyframe", "whitebox", "video", "voice", "upscale")
        }
        entries = self._workflow_entries(status)
        for entry in entries:
            rel = entry["rel"]
            payload: Any = None
            try:
                path = Path(entry["path"])
                if path.is_file() and path.stat().st_size <= 4 * 1024 * 1024:
                    payload = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 - unreadable workflow still classified by name
                payload = None
            for stage in self._classify_workflow(rel, payload):
                bucket = out.setdefault(stage, [])
                if not any(item["rel"] == rel for item in bucket):
                    bucket.append(dict(entry))
        return out

    @staticmethod
    def _models_by_stage(status: dict[str, Any]) -> dict[str, list[str]]:
        models = [str(m) for m in (status.get("models") or [])]
        out: dict[str, list[str]] = {"keyframe": [], "video": [], "voice": [], "upscale": [], "whitebox": []}
        for name in models:
            low = name.lower()
            if any(k in low for k in ("seedvr", "upscale", "esrgan")):
                out["upscale"].append(name)
            if any(k in low for k in ("minimax", "h3", "wan", "hunyuan", "ltx", "i2v", "video")):
                out["video"].append(name)
            if any(k in low for k in ("indextts", "cosyvoice", "tts")):
                out["voice"].append(name)
            if any(k in low for k in ("qwen", "flux", "sd", "sdxl", "checkpoint", "unet", "diffusion", "clip")):
                out["keyframe"].append(name)
        return out

    # ------------------------------------------------------------- local TTS
    @staticmethod
    def _discovered_model_roots() -> list[Path]:
        if os.environ.get("LAH_DISABLE_AUTO_DISCOVERY"):
            return []
        try:
            from local_ai_hub.scanner import discover_model_roots

            return list(discover_model_roots())
        except Exception:  # noqa: BLE001 - optional auto discovery
            return []

    @classmethod
    def _tts_base_roots(cls) -> list[Path]:
        roots: list[Path] = []
        env_map = {"INDEXTTS_DIR": Path, "COSYVOICE_DIR": Path}
        for env, ctor in env_map.items():
            val = os.environ.get(env)
            if val:
                roots.append(ctor(val))
        home = Path.home()
        tools_root = Path(os.environ["LAH_TOOLS_ROOT"]) if os.environ.get("LAH_TOOLS_ROOT") else home / "AItools"
        roots.append(tools_root)
        custom_roots = os.environ.get("LAH_TTS_DIRS") or os.environ.get("TTS_DIRS") or ""
        for entry in custom_roots.split(os.pathsep):
            if entry.strip():
                roots.append(Path(entry.strip()))
        # Tools installed on another drive (e.g. D:\AItools\IndexTTS next to
        # D:\AItools\models) are found through the shared model-root discovery.
        for model_root in cls._discovered_model_roots():
            parent = model_root.parent
            roots.append(parent)
            if parent.name.lower() == "models":
                roots.append(parent.parent)
        roots.append(home / "AItools")
        roots.append(home / "IndexTTS")
        roots.append(home / "CosyVoice")
        seen: set[str] = set()
        out: list[Path] = []
        for root in roots:
            key = str(root).lower()
            if key not in seen:
                seen.add(key)
                out.append(root)
        return out

    @classmethod
    def _tts_model_dir(cls, engine: str, root: Path) -> Path | None:
        """Best-effort location of the TTS weights next to a project checkout."""

        candidates: list[Path] = []
        if engine == "IndexTTS":
            candidates.append(root / "checkpoints")
        else:
            candidates.append(root / "pretrained_models" / "CosyVoice2-0.5B")
            candidates.append(root / "pretrained_models" / "CosyVoice3-0.5B-2512")
        token = "indextts" if engine == "IndexTTS" else "cosyvoice"
        for model_root in cls._discovered_model_roots():
            try:
                for child in sorted(model_root.iterdir()):
                    if child.is_dir() and token in child.name.lower():
                        candidates.append(child)
            except OSError:
                continue
            if model_root.parent.name.lower() == "aitools":
                with contextlib.suppress(OSError):
                    for child in sorted((model_root.parent / "models").iterdir()):
                        if child.is_dir() and token in child.name.lower():
                            candidates.append(child)
        for candidate in candidates:
            if candidate.is_dir() and any(candidate.iterdir()):
                return candidate
        return None

    @classmethod
    def _tts_start_argv(cls, engine: str, root: Path, port: int) -> list[str]:
        """Pure argv list for launching the local TTS WebUI (no shell string concatenation)."""

        python_exe = root / ".venv" / "Scripts" / "python.exe"
        if not python_exe.is_file():
            alt_env = root.parent / "env-cosyvoice3" / "Scripts" / "python.exe"
            python_exe = alt_env if alt_env.is_file() else Path("python")
        argv: list[str] = [str(python_exe), "webui.py", "--port", str(port)]
        model_dir = cls._tts_model_dir(engine, root)
        if model_dir is not None:
            argv.extend(["--model_dir", str(model_dir)])
        return argv

    @classmethod
    def _tts_start_command(cls, engine: str, root: Path, port: int) -> str:
        """Human-readable launcher command derived from :meth:`_tts_start_argv` (display only)."""

        return subprocess.list2cmdline(cls._tts_start_argv(engine, root, port))

    @staticmethod
    def _tts_markers(root: Path) -> str | None:
        """Return ``IndexTTS`` / ``CosyVoice`` if ``root`` looks like a TTS project."""

        try:
            if not root.is_dir():
                return None
            names = {p.name.lower() for p in root.iterdir()}
            has_webui = "webui.py" in names
            # Project root: webui.py next to the engine package directory.
            if has_webui and "indextts" in names:
                return "IndexTTS"
            if has_webui and "cosyvoice" in names:
                return "CosyVoice"
            # Engine package dir itself (e.g. <root>/indextts).
            if root.name.lower() == "indextts":
                return "IndexTTS"
            if root.name.lower() == "cosyvoice":
                return "CosyVoice"
        except OSError:
            return None
        return None

    @staticmethod
    def _http_alive(url: str, timeout: float = 0.6) -> bool:
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return int(getattr(resp, "status", 200)) < 400
        except urllib.error.URLError:
            return False
        except Exception:  # noqa: BLE001 - any unexpected transport error = not alive
            return False

    @classmethod
    def _probe_tts_port(cls, engine: str, path: Path) -> dict[str, Any]:
        del path  # kept for API compatibility with callers passing the install root
        ports = TTS_PROBE_PORTS.get(engine, [])
        probes: list[tuple[int, str]] = []
        for port in ports:
            base = f"http://127.0.0.1:{port}"
            probes.append((port, base + "/health"))
            probes.append((port, base + "/"))
        if not probes:
            return {"running": False, "port": None, "probe_url": ""}
        # Windows may let each closed/filtered loopback port hold urllib until the
        # full timeout.  Probe all candidate endpoints in parallel so the first
        # AI drama page load does not sit on placeholders for several seconds.
        alive = [False] * len(probes)

        def _check(url: str) -> bool:
            return bool(cls._http_alive(url))

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(probes))) as pool:
            futures = {pool.submit(_check, url): idx for idx, (_port, url) in enumerate(probes)}
            for future in concurrent.futures.as_completed(futures):
                idx = futures[future]
                with contextlib.suppress(Exception):
                    alive[idx] = bool(future.result())
        for (port, _endpoint), ok in zip(probes, alive, strict=True):
            if ok:
                base = f"http://127.0.0.1:{port}"
                return {"running": True, "port": port, "probe_url": base}
        return {"running": False, "port": None, "probe_url": ""}

    @classmethod
    def _detect_local_tts(cls) -> list[dict[str, str | bool | int | None]]:
        """Find installed local TTS projects without downloading anything."""

        found: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        candidates: list[tuple[str, Path]] = []
        for base in cls._tts_base_roots():
            if not base.is_dir():
                continue
            for child in sorted(base.iterdir()):
                engine = cls._tts_markers(child)
                if engine:
                    candidates.append((engine, child))
            engine_here = cls._tts_markers(base)
            if engine_here:
                candidates.append((engine_here, base))

        for engine, root in candidates:
            key = str(root)
            if key in seen_paths or not root.is_dir():
                continue
            seen_paths.add(key)
            # Weight globs: checkpoints / pretrained_models / models / runtime python / loose weights.
            markers = (
                list(root.glob("checkpoints/*"))
                + list(root.glob("pretrained_models/*"))
                + list(root.glob("models/*"))
                + list(root.glob("runtime/python"))
            )
            models = [m.name for m in markers if m.is_dir()][:3]
            model_dir = cls._tts_model_dir(engine, root)
            if model_dir is not None and model_dir.name not in models:
                models.insert(0, model_dir.name)
            models = models[:3]
            probe = cls._probe_tts_port(engine, root)
            port = int(probe["port"]) if probe["port"] else TTS_PROBE_PORTS[engine][0]
            found.append(
                {
                    "name": engine,
                    "path": str(root),
                    "models": "、".join(models) if models else "权重未确认",
                    "engine": engine,
                    "running": bool(probe["running"]),
                    "port": probe["port"],
                    "probe_url": probe["probe_url"],
                    "start_command": cls._tts_start_command(engine, root, port),
                    "start_argv": cls._tts_start_argv(engine, root, port),
                    "webui": "webui.py",
                }
            )
        return found

    # ------------------------------------------------------------- LLM probe
    @staticmethod
    def _strict_model_ids(data: Any, protocol: str) -> list[str]:
        """Extract non-empty model ids with strict protocol-specific field checks."""

        ids: list[str] = []
        if not isinstance(data, dict):
            return ids
        if protocol == "ollama":
            for item in data.get("models") or []:
                if isinstance(item, dict):
                    mid = str(item.get("name") or item.get("model") or "")
                    if mid:
                        ids.append(mid)
        else:
            for item in data.get("data") or []:
                if isinstance(item, dict):
                    mid = str(item.get("id") or item.get("model") or "")
                    if mid:
                        ids.append(mid)
        return ids

    def _configured_llama_endpoint(self) -> tuple[str, str]:
        """Return ``(openai_v1_base, api_key)`` from coding-tools settings."""

        base = "http://127.0.0.1:8081"
        key = os.environ.get("LLAMA_API_KEY") or ""
        container = self._container()
        settings = getattr(container, "settings", None) if container is not None else None
        if settings is not None:
            with contextlib.suppress(Exception):
                cfg = settings.get().get("coding_tools") or {}
                raw = str(cfg.get("server_url") or "").strip().rstrip("/")
                if raw:
                    base = raw
                configured_key = str(cfg.get("api_key") or "").strip()
                if configured_key:
                    key = configured_key
        if not base.startswith(("http://", "https://")):
            base = "http://127.0.0.1:8081"
        if not base.endswith("/v1"):
            base += "/v1"
        return base, str(key or "").strip()

    def _probe_local_llm(self) -> dict[str, Any] | None:
        """Probe a running Ollama / common local OpenAI-compatible server (read-only)."""

        llama_base, api_key = self._configured_llama_endpoint()
        candidates: list[tuple[str, str, str, str]] = [
            ("Ollama", "http://127.0.0.1:11434/v1", "http://127.0.0.1:11434/api/tags", "ollama"),
            ("LM Studio", "http://127.0.0.1:1234/v1", "http://127.0.0.1:1234/v1/models", "openai"),
            ("llama.cpp", llama_base, llama_base + "/models", "openai"),
            ("llama.cpp", "http://127.0.0.1:8080/v1", "http://127.0.0.1:8080/v1/models", "openai"),
            ("vLLM", "http://127.0.0.1:8000/v1", "http://127.0.0.1:8000/v1/models", "openai"),
        ]
        # De-duplicate while keeping order (configured port may already be 8080).
        unique: list[tuple[str, str, str, str]] = []
        seen_urls: set[str] = set()
        for candidate in candidates:
            if candidate[2] in seen_urls:
                continue
            seen_urls.add(candidate[2])
            unique.append(candidate)
        candidates = unique
        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        def probe(candidate: tuple[str, str, str, str]) -> tuple[tuple[str, str, str, str], dict[str, Any] | None]:
            name, base, probe_url, protocol = candidate
            try:
                req = urllib.request.Request(probe_url, headers=headers)
                with urllib.request.urlopen(req, timeout=0.55) as resp:
                    if int(getattr(resp, "status", 200)) != 200:
                        return candidate, None
                    data = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
            except Exception:  # noqa: BLE001
                return candidate, None
            models = self._strict_model_ids(data, protocol)
            # Strict: a 200 JSON body without a recognised model id list is not an LLM endpoint.
            if not models:
                return candidate, None
            entry: dict[str, Any] = {
                "id": f"local-{name.lower().replace(' ', '-')}",
                "name": name,
                "model": models[0],
                "models": models,
                "protocol": "openai" if protocol == "openai" else "ollama",
                "base_url": base,
            }
            if api_key:
                entry["api_key"] = api_key
            return candidate, entry

        found: dict[int, dict[str, Any] | None] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(candidates)) as pool:
            futures = {pool.submit(probe, candidate): idx for idx, candidate in enumerate(candidates)}
            for future in concurrent.futures.as_completed(futures):
                _candidate, result = future.result()
                found[futures[future]] = result
        for idx in range(len(candidates)):
            if found.get(idx):
                return found[idx]
        return None

    # ------------------------------------------------------------- capabilities
    def _default_capability(self, kind: str) -> dict[str, Any]:
        return {
            "kind": kind,
            "label": PROVIDER_LABELS.get(kind, kind),
            "available": False,
            "provider": "placeholder",
            "provider_label": "占位预览",
            "simulated": True,
            "detail": "尚未配置可用的真实服务，流水线会生成明确标注的占位预览。",
            "hint": PROVIDER_HINTS.get(kind, ""),
        }

    def missing_capabilities(self) -> list[dict[str, Any]]:
        """Capability reports whose real provider is not available (preview-only)."""

        report = self.capabilities()
        return [report[kind] for kind in PROVIDER_KINDS if not report[kind].get("available")]

    def ready(self) -> bool:
        """True when every stage has a real provider; False means preview-only gaps remain."""

        return not self.missing_capabilities()

    def capabilities(self) -> dict[str, Any]:
        """Per-capability availability report (real detection happens here)."""

        if self._capability_cache is not None:
            return self._capability_cache
        offline = self._offline()
        report: dict[str, Any] = {kind: self._default_capability(kind) for kind in PROVIDER_KINDS}

        comfy_cache: dict[str, Any] | None = None
        for kind in PROVIDER_KINDS:
            if offline:
                report[kind]["detail"] = "离线模式（LAH_DISABLE_NETWORK）：未做任何网络探测，流水线仅生成占位预览。"
                continue
            if kind == "llm":
                report[kind] = self._llm_capability()
            elif kind == "video":
                if comfy_cache is None:
                    comfy_cache = self._comfy_status()
                report[kind] = self._tela_video_capability(comfy_cache)
            elif kind in {"image", "whitebox", "upscale"}:
                if comfy_cache is None:
                    comfy_cache = self._comfy_status()
                report[kind] = self._comfy_capability(kind, comfy_cache)
            elif kind == "voice":
                if comfy_cache is None:
                    comfy_cache = self._comfy_status()
                report[kind] = self._voice_capability(comfy_cache)
            elif kind == "compose":
                report[kind] = self._compose_capability()

        # Injected overrides surface as available regardless of local detection.
        for kind, provider in self._overrides.items():
            info = getattr(provider, "info", None)
            detail = info() if callable(info) else {"available": True, "provider": str(getattr(provider, "name", kind))}
            report[kind].update(
                {
                    "available": bool(detail.get("available", True)),
                    "provider": str(detail.get("provider") or getattr(provider, "name", kind)),
                    "provider_label": str(detail.get("provider_label") or getattr(provider, "label", "自定义服务")),
                    "simulated": bool(detail.get("simulated", False)),
                    "detail": str(detail.get("detail") or "已接入自定义服务"),
                    "hint": str(detail.get("hint") or ""),
                }
            )

        report["preview_mode"] = any(not report[kind]["available"] for kind in PROVIDER_KINDS)
        report["offline_mode"] = offline
        report["adapters"] = self.list_adapters()
        report["workflow_bindings"] = self.list_workflow_bindings()
        step_status = comfy_cache if comfy_cache is not None else self._comfy_status()
        report["all_workflows"] = self._workflow_entries(step_status)
        self._capability_cache = report
        return report

    def _llm_capability(self) -> dict[str, Any]:
        capability = self._default_capability("llm")
        entry = self._detect_llm()
        if entry is None:
            local_gguf: list[str] = []
            container = self._container()
            workbench = getattr(container, "workbench", None) if container is not None else None
            if workbench is not None:
                with contextlib.suppress(Exception):
                    for record in workbench.list_models() or []:
                        runtime = str(record.get("runtime") or "").lower()
                        name = str(record.get("name") or record.get("id") or "")
                        if runtime in {"gguf", "llamacpp", "llama.cpp"} or name.lower().endswith(".gguf"):
                            local_gguf.append(name)
            if local_gguf:
                base, _key = self._configured_llama_endpoint()
                capability.update(
                    {
                        "installed": True,
                        "running": False,
                        "models_found": local_gguf[:6],
                        "detail": (
                            f"已找到本机文本模型 {local_gguf[0]}（GGUF），但本机 llama.cpp / Ollama 服务还没启动，"
                            "所以暂时不能生成剧本。"
                        ),
                        "hint": (
                            f"先启动本机 llama.cpp 或 Ollama 服务（例如项目里的 start-llama-server 脚本），"
                            f"再点「刷新」；本应用会自动探测 {base}，无需重新下载。"
                        ),
                    }
                )
            else:
                capability["detail"] = (
                    "还没有在线的文本模型；到「设置 → 外部模型服务」添加并检查通过后，就能真正生成剧本。"
                )
            return capability
        model = entry.get("model") or (entry.get("models") or [None])[0] or "默认模型"
        provider = f"endpoint:{entry.get('id') or 'local'}"
        capability.update(
            {
                "available": True,
                "provider": provider,
                "provider_label": f"{entry.get('name') or '文本模型'}（{model}）",
                "simulated": False,
                "detail": f"已检测到在线文本模型：{entry.get('name') or provider}（{model}）。",
            }
        )
        return capability

    def _tela_video_capability(self, comfy: dict[str, Any] | None = None) -> dict[str, Any]:
        # Keep the shared ComfyUI discovery surface (installed/running/workflows_found)
        # for the preparation card, but the video provider is always tela H3 NVFP4.
        capability = self._comfy_capability("video", comfy)
        info = adapters.TelaH3Provider(self).info()
        capability.update(
            {
                "available": bool(info.get("available")),
                "provider": str(info.get("provider") or "tela:h3-nvfp4"),
                "provider_label": str(info.get("provider_label") or "tela 0.6.1 · MiniMax H3 NVFP4"),
                "simulated": bool(info.get("simulated", not info.get("available"))),
                "detail": str(info.get("detail") or ""),
                "hint": str(info.get("hint") or ""),
                "environment": "tela",
                "recipe": info.get("recipe") or {},
            }
        )
        return capability

    def _comfy_capability(self, kind: str, comfy: dict[str, Any] | None = None) -> dict[str, Any]:
        capability = self._default_capability(kind)
        stage = KIND_STAGE.get(kind) or kind
        if comfy is None:
            comfy = self._comfy_status()
        pack = self._pack_for(kind, None, comfy=comfy)
        installed = bool(comfy.get("installed") or comfy.get("root"))
        running = bool(comfy.get("running"))
        url = str(comfy.get("url") or comfy.get("endpoint") or "")
        root = str(comfy.get("root") or "")
        workflows = self._comfy_workflows_by_stage(comfy)
        models = self._models_by_stage(comfy)
        stage_workflows = workflows.get(stage, [])
        stage_models = models.get(stage, [])
        capability.update(
            {
                "installed": installed,
                "running": running,
                "root": root,
                "url": url,
                "can_autostart": installed and not running,
                "workflows_found": stage_workflows[:6],
                "models_found": stage_models[:8],
                "workflow_bindings": self.list_workflow_bindings(),
                "environment": "comfyui",
            }
        )
        if not installed and not running:
            capability["detail"] = "没有找到本机 ComfyUI；点「去准备」可选择已安装的 ComfyUI 目录，或按引导安装。"
            return capability
        if not running:
            model_note = f"、相关模型 {len(stage_models)} 个" if stage_models else ""
            flow_note = f"、工作流 {len(stage_workflows)} 个" if stage_workflows else ""
            missing_flow = "，但本阶段还没有可用工作流" if not stage_workflows else ""
            capability["detail"] = (
                f"已找到本机 ComfyUI（{root or '已安装'}）{flow_note}{model_note}{missing_flow}，服务还没启动；"
                "点「启动并检测」即可，无需重新下载。"
            )
            capability["hint"] = f"在「模式与开关 → 工作台配置」确认目录 {root}，或直接一键启动。"
            return capability
        if pack is None:
            if stage_workflows:
                capability["detail"] = (
                    f"已检测到运行中的 ComfyUI（{url}），并找到 {len(stage_workflows)} 个相关工作流："
                    f"{stage_workflows[0]['rel']}；还没指定为这个环节的工作流，指定后就能真正生成。"
                )
            else:
                stage_label = STAGE_LABELS.get(stage, stage)
                capability["detail"] = (
                    f"已检测到运行中的 ComfyUI（{url}），但还没给「{stage_label}」指定工作流，"
                    "也没在 ComfyUI 工作流目录里找到对应工作流。"
                )
            secondary = STAGE_SECONDARY_HINTS.get(stage)
            capability["hint"] = "；".join(
                x
                for x in [
                    f"在 ComfyUI 工作流目录放入 {stage} 工作流，或在准备卡给这个环节指定一个工作流。",
                    secondary,
                ]
                if x
            )
            return capability

        # Resolve + dry-run validate the bound graph before claiming availability:
        # unresolved model files / placeholders / structural errors are reported as
        # boundaries instead of a false "available" signal.
        root_path = Path(root) if root else None
        models_dir = root_path / "models" if root_path else None
        graph, report = workflow_graph.resolve_pack_graph(pack, root_path, models_dir=models_dir)
        self._fill_checkpoint_placeholders(graph, comfy)
        validation = workflow_graph.validate_api_graph(graph, models_dir=models_dir)
        blockers = list(validation["errors"]) + list(validation["missing_models"]) + list(validation["placeholders"])
        boundary = report.get("boundary") or ""
        declared_simulated = bool(pack.get("simulated") or report.get("simulated") or report.get("fallback_used"))
        if not graph or blockers or boundary or declared_simulated:
            report_lines = [
                f"已指定工作流：{pack.get('name') or pack.get('id')}",
                "、".join(report.get("errors", []) + validation["warnings"] + ([boundary] if boundary else [])),
            ]
            if stage_workflows:
                report_lines.append("已发现相关工作流：" + "、".join(w["rel"] for w in stage_workflows[:3]))
            capability.update(
                {
                    "available": False,
                    "provider": f"comfyui:{pack.get('id')}",
                    "provider_label": str(pack.get("name") or PROVIDER_LABELS[kind]),
                    "simulated": bool(declared_simulated),
                    "detail": "；".join(x for x in report_lines if x),
                    "hint": "请确认工作流所需模型 / 自定义节点已安装，或在准备卡换绑其他已发现工作流。",
                    "workflow_report": report,
                }
            )
            return capability
        capability.update(
            {
                "available": True,
                "provider": f"comfyui:{pack.get('id')}",
                "provider_label": str(pack.get("name") or PROVIDER_LABELS[kind]),
                "simulated": False,
                "detail": f"ComfyUI 已运行（{url}），已指定并通过试运行检查：{pack.get('name') or pack.get('id')}。",
                "workflow_report": report,
            }
        )
        return capability

    def _voice_capability(self, comfy: dict[str, Any] | None = None) -> dict[str, Any]:
        capability = self._default_capability("voice")
        pack = self._pack_for("voice", None)
        adapter = next(
            (record for record in self._adapters.values() if record.get("kind") == "voice" and record.get("base_url")),
            None,
        )
        if comfy is None:
            comfy = self._comfy_status()
        workflows = self._comfy_workflows_by_stage(comfy) if comfy else {}
        voice_workflows = workflows.get("voice", [])
        models = self._models_by_stage(comfy).get("voice", []) if comfy else []
        local_tts = self._detect_local_tts()
        local_running = any(bool(item.get("running")) for item in local_tts)

        adapter_reachable = False
        if adapter is not None and adapter.get("base_url"):
            adapter_reachable = self._http_alive(str(adapter["base_url"]).rstrip("/") + "/", timeout=1.0)

        capability.update(
            {
                "installed": bool(local_tts or voice_workflows or models or adapter is not None),
                "running": bool(adapter_reachable or local_running),
                "local_projects": local_tts,
                "models_found": models[:8],
                "workflows_found": voice_workflows[:6],
                "environment": "tts",
            }
        )
        if pack is not None:
            capability.update(
                {
                    "available": True,
                    "provider": f"comfyui:{pack.get('id')}",
                    "provider_label": str(pack.get("name") or "ComfyUI 音频工作流"),
                    "simulated": False,
                    "detail": f"已指定 ComfyUI 配音工作流：{pack.get('name') or pack.get('id')}。",
                }
            )
        elif adapter is not None:
            capability.update(
                {
                    "available": bool(adapter_reachable),
                    "running": bool(adapter_reachable),
                    "provider": f"tts:{adapter.get('name')}",
                    "provider_label": str(adapter.get("name") or "配音服务"),
                    "simulated": False,
                    "detail": (
                        f"已登记配音服务：{adapter.get('name')}。"
                        if adapter_reachable
                        else f"已添加配音服务：{adapter.get('name')}，但连不上，请检查服务是否启动。"
                    ),
                }
            )
        elif local_tts:
            names = "、".join(str(item.get("name") or "TTS") for item in local_tts)
            hints: list[str] = []
            for item in local_tts:
                cmd = str(item.get("start_command") or "—")
                hints.append(f"{item.get('name')}：{item.get('path')}（启动命令：{cmd}）")
            capability["detail"] = (
                f"已找到本机配音环境（{names}），服务未启动；在准备卡启动或添加配音服务即可，无需重新下载。"
                if not local_running
                else f"本机配音服务已运行（{names}），可在设置里选择音色和配音服务后真正配音。"
            )
            capability["hint"] = "；".join(hints)
        else:
            capability["detail"] = "没有找到本机配音服务；点「去准备」可登记 TTS 服务，或安装 IndexTTS / CosyVoice。"
        return capability

    def _compose_capability(self) -> dict[str, Any]:
        capability = self._default_capability("compose")
        from local_ai_hub.lifecycle.core.toolchain import find_ffmpeg

        ffmpeg = find_ffmpeg()
        if ffmpeg:
            capability.update(
                {
                    "available": True,
                    "provider": "ffmpeg",
                    "provider_label": "ffmpeg 合成",
                    "simulated": False,
                    "detail": "已检测到 FFmpeg（含内置回退）；全部镜头具备真实视频后可自动合成成片。",
                }
            )
        else:
            capability["detail"] = (
                "未检测到 FFmpeg（PATH 与内置回退均不可用）；安装后可自动合成成片，当前仅生成成片清单预览。"
            )
        return capability


__all__ = ["ProviderError", "ProviderRegistry", "PROVIDER_HINTS", "PROVIDER_LABELS", "StageProvider"]
