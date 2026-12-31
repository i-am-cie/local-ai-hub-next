"""Local third-party model discovery scanners.

Scans the machine for models that were deployed outside Local AI Hub:

* Ollama       — running service tags + on-disk manifest store
* ComfyUI      — checkpoints / diffusion model files under detected ComfyUI roots
* HuggingFace  — HF hub cache dirs, diffusers/text model folders, loose GGUF/checkpoint files
* LM Studio    — local LM Studio model folders

Discovered models are upserted into the unified model store (``source="discovered"``)
and never moved or deleted from disk by the hub.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.parse
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.core.store import ModelStore
from local_ai_hub.lifecycle.core.toolchain import find_comfyui_roots
from local_ai_hub.lifecycle.deploy.runner import http_json, http_request, is_comfyui_running
from local_ai_hub.lifecycle.services.settings_service import SettingsService, configured_comfyui_endpoint
from local_ai_hub.model_dir_catalog import (
    AUDIO_HINTS,
    AUTO_MODEL_SUBDIRS,
    COMFY_AUX_SUBFOLDERS,
    HOME_MODEL_ROOTS,
    IMAGE_HINTS,
    TEXT_ARCH_HINTS,
    THREE_D_HINTS,
    VIDEO_HINTS,
    WEIGHT_EXT,
    asset_stats,
    build_category_stats,
    classify_name,
)

SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "site-packages",
    "outputs",
    "input",
    "custom_nodes",
    "temp",
    "tmp",
}
#: 单次磁盘扫描的墙钟上限（秒）；到期即停止遍历并返回截断标记，避免超大目录卡死。
DEFAULT_SCAN_DEADLINE_SECONDS = 20.0
#: Tiny placeholder files below this size are ignored when scanning ComfyUI
#: folders. Kept as a module constant so tests can relax it offline.
COMFY_MIN_BYTES = 1_000_000
#: Weight extensions recognised in ComfyUI folders (onnx excluded upstream).
COMFY_WEIGHT_EXTS = {".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf"}
#: 投影 / 视觉编码器辅助 GGUF：作为组件存在，不作为独立大模型登记。
_PROJECTOR_MARKS = ("mmproj", "projector", "visual projector", "vision projector")
#: 分片文件名，如 ``model-00001-of-00002.gguf``。
_SHARD_RE = re.compile(r"-\d{3,}-of-\d{3,}")
#: 分片 / 分卷后缀（``.part``、``.split``、``.gguf.part``）。
_SHARD_SUFFIXES = (".part", ".split")


def _skip_gguf(name: str) -> str | None:
    """Return the reason a loose GGUF file must be skipped, or ``None`` to keep it."""

    low = name.lower()
    if any(mark in low for mark in _PROJECTOR_MARKS):
        return "projector"
    stem = Path(low).stem
    if _SHARD_RE.search(stem) or low.endswith(_SHARD_SUFFIXES) or any(s in low for s in _SHARD_SUFFIXES):
        return "shard"
    return None
# Auxiliary ComfyUI weight folders: LoRA / VAE / text encoders are support
# components (``component``), upscale + frame interpolation folders are the
# super-resolution category. They are scanned per file so the onboarding wizard
# can explain and count them. Re-exported from the shared catalog for backwards
# compatibility with callers that import the historical module name.
AUX_COMFY_SUBFOLDERS: dict[str, str] = dict(COMFY_AUX_SUBFOLDERS)

#: Author-independent default scan roots. Derived from the shared auto-discovery
#: layout; keep the historical ``(path, origin)`` tuple shape for callers/tests.
DEFAULT_MODEL_ROOTS: list[tuple[str, str]] = [
    (f"{drive}/{rel}", "default") for drive in ("D:",) for rel in AUTO_MODEL_SUBDIRS if not rel.startswith("ComfyUI")
]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _uid(kind: str, key: str) -> str:
    digest = hashlib.sha1(key.lower().encode("utf-8", errors="replace")).hexdigest()[:10]
    return f"local:{kind}:{digest}"


def classify_hf_config(dir_path: Path) -> str | None:
    """Classify a HuggingFace / diffusers model directory from its metadata."""

    index = dir_path / "model_index.json"
    if index.is_file():
        try:
            data = json.loads(index.read_text(encoding="utf-8", errors="replace"))
            text = json.dumps(data, ensure_ascii=False).lower()
        except (OSError, json.JSONDecodeError):
            text = ""
        if any(k in text for k in THREE_D_HINTS):
            return "3d"
        if any(k in text for k in VIDEO_HINTS):
            return "video"
        # Any other diffusers pipeline (StableDiffusionPipeline, FluxPipeline ...)
        if "_class_name" in data or any("pipeline" in text for _ in [0]):
            return "image"
    config = dir_path / "config.json"
    if config.is_file():
        try:
            data = json.loads(config.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            data = {}
        text = json.dumps(data, ensure_ascii=False).lower()
        if any(k in text for k in THREE_D_HINTS):
            return "3d"
        if any(k in text for k in AUDIO_HINTS):
            return "audio"
        if any(k in text for k in VIDEO_HINTS):
            return "video"
        model_type = str(data.get("model_type") or "").lower()
        archs = data.get("architectures") or []
        arch_text = json.dumps(archs).lower()
        if (
            model_type in {"clip_vision", "vae", "unet", "controlnet", "t5", "clip", "text_encoder"}
            and "forcausallm" not in arch_text
        ):
            return "image"
        if any(h in arch_text or h in model_type for h in TEXT_ARCH_HINTS):
            return "text"
        if any(k in text for k in IMAGE_HINTS):
            return "image"
    return None


def _dir_size_gb(path: Path, max_files: int = 4000) -> float:
    total = 0
    count = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for name in files:
            if Path(name).suffix.lower() not in WEIGHT_EXT and not name.endswith(".json"):
                continue
            count += 1
            if count > max_files:
                return round(total / 1e9, 2)
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
    return round(total / 1e9, 2)


class DiscoveryService:
    def __init__(self, paths: AppPaths, store: ModelStore, settings: SettingsService):
        self.paths = paths
        self.store = store
        self.settings = settings
        #: 最近一次扫描是否因墙钟到期而截断（由 scan() 重置）。
        self._scan_truncated = False

    def _hit_deadline(self, deadline: float | None) -> bool:
        """True when the wall-clock deadline has passed; flags the scan truncated."""

        if deadline is not None and time.monotonic() >= deadline:
            self._scan_truncated = True
            return True
        return False

    # ------------------------------------------------------------------ roots
    def _extra_roots_enabled(self) -> bool:
        return bool(self.settings.effective_features().get("custom_scan_roots", False))

    def effective_extra_roots(self) -> list[str]:
        if not self._extra_roots_enabled():
            return []
        roots = (self.settings.get().get("scan") or {}).get("extra_roots") or []
        return [r for r in roots if isinstance(r, str) and r.strip()]

    def roots(self) -> list[dict[str, Any]]:
        """Return the effective scan roots with existence and origin."""

        extra_all = (self.settings.get().get("scan") or {}).get("extra_roots") or []
        custom = set(self.effective_extra_roots())
        home = Path.home()
        candidates: list[tuple[Path, str, str]] = [
            (home / rel, "default", note) for rel, _origin, note in HOME_MODEL_ROOTS
        ]
        env_ollama = os.environ.get("OLLAMA_MODELS")
        if env_ollama:
            candidates.append((Path(env_ollama), "default", "Ollama 本地模型仓库（OLLAMA_MODELS）"))
        env_hf = os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE")
        if env_hf:
            candidates.append((Path(env_hf), "default", "HuggingFace 模型缓存（HF_HUB_CACHE）"))
        for raw, _ in DEFAULT_MODEL_ROOTS:
            candidates.append((Path(raw), "default", "常见本地模型目录"))
        for raw in extra_all:
            if isinstance(raw, str) and raw.strip():
                origin = "custom" if raw in custom else "custom-disabled"
                candidates.append(
                    (Path(raw), origin, "用户自定义扫描目录" + ("" if origin == "custom" else "（简单模式下未启用）"))
                )
        for root in find_comfyui_roots(self.paths, self.effective_extra_roots()):
            candidates.append((root / "models", "comfyui", "ComfyUI 模型目录"))
        if DEFAULT_MODEL_ROOTS and not os.environ.get("LAH_DISABLE_AUTO_DISCOVERY"):
            from local_ai_hub.scanner import discover_model_roots

            for auto_root in discover_model_roots():
                candidates.append((auto_root, "auto", "自动发现的本地模型目录"))

        result: list[dict[str, Any]] = []
        seen: set[str] = set()
        for path, origin, note in candidates:
            key = str(path).lower()
            if key in seen:
                continue
            seen.add(key)
            exists = path.is_dir()
            if origin == "custom-disabled":
                # Still list disabled roots only if they exist; they are not scanned.
                pass
            elif not exists:
                continue
            result.append(
                {
                    "path": str(path),
                    "exists": exists,
                    "origin": origin,
                    "active": origin != "custom-disabled",
                    "note": note,
                }
            )
        return result

    # ---------------------------------------------------------------- scanners
    def _scan_ollama(self, probe_network: bool, endpoint: str = "http://127.0.0.1:11434") -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        service_running = False
        if probe_network:
            try:
                data = http_json(endpoint + "/api/tags", timeout=1.2)
                service_running = True
            except Exception:  # noqa: BLE001
                data = None
            for item in (data or {}).get("models") or []:
                name = item.get("name") or item.get("model")
                if not name:
                    continue
                seen_names.add(name)
                details = item.get("details") or {}
                size_gb = round(float(item.get("size") or 0) / 1e9, 2)
                records.append(
                    {
                        "uid": _uid("ollama", name),
                        "model_id": name,
                        "name": name,
                        "category": "text",
                        "runtime": "ollama",
                        "runtime_model": name,
                        "status": "running" if service_running else "stopped",
                        "endpoint": endpoint,
                        "port": 11434,
                        "install_path": None,
                        "size_gb": size_gb,
                        "metadata": {
                            "scanner": "ollama",
                            "endpoint": endpoint,
                            "digest": item.get("digest"),
                            "family": details.get("family"),
                            "parameter_size": details.get("parameter_size"),
                            "quantization_level": details.get("quantization_level"),
                            "modified_at": item.get("modified_at"),
                        },
                    }
                )

        # On-disk manifests (works even when the Ollama service is not running).
        manifest_roots: list[Path] = []
        env_ollama = os.environ.get("OLLAMA_MODELS")
        if env_ollama:
            manifest_roots.append(Path(env_ollama) / "manifests")
        manifest_roots.append(Path.home() / ".ollama" / "models" / "manifests")
        for manifest_root in manifest_roots:
            if not manifest_root.is_dir():
                continue
            for current, dirs, files in os.walk(manifest_root):
                if len(Path(current).relative_to(manifest_root).parts) >= 4:
                    dirs[:] = []
                for fname in files:
                    rel = Path(current, fname).relative_to(manifest_root)
                    parts = rel.parts
                    if len(parts) < 3:
                        continue
                    # <registry>/<namespace>/<model>/<tag>
                    tag = parts[-1]
                    model = parts[-2]
                    namespace = parts[-3]
                    name = f"{model}:{tag}" if namespace == "library" else f"{namespace}/{model}:{tag}"
                    if name in seen_names:
                        continue
                    seen_names.add(name)
                    records.append(
                        {
                            "uid": _uid("ollama", name),
                            "model_id": name,
                            "name": name,
                            "category": "text",
                            "runtime": "ollama",
                            "runtime_model": name,
                            "status": "stopped",
                            "endpoint": endpoint,
                            "port": 11434,
                            "install_path": str(manifest_root.parent),
                            "size_gb": None,
                            "metadata": {
                                "scanner": "ollama-disk",
                                "endpoint": endpoint,
                                "manifest": str(Path(current, fname)),
                            },
                        }
                    )
        return records

    def _llamacpp_endpoints(self) -> list[str]:
        """OpenAI-compatible text service URLs to probe (coding-tools server URL, default 8081)."""

        try:
            cfg = self.settings.get().get("coding_tools") or {}
            raw = str(cfg.get("server_url") or "").strip().rstrip("/")
        except Exception:  # noqa: BLE001
            raw = ""
        if not raw:
            raw = "http://127.0.0.1:8081"
        if not raw.startswith(("http://", "https://")):
            raw = "http://127.0.0.1:8081"
        return [raw]

    def _scan_llamacpp(self, probe_network: bool) -> list[dict[str, Any]]:
        """Register text models served by a running OpenAI-compatible llama-server (``/v1/models``)."""

        records: list[dict[str, Any]] = []
        if not probe_network:
            return records
        try:
            cfg = self.settings.get().get("coding_tools") or {}
            api_key = str(cfg.get("api_key") or "").strip()
        except Exception:  # noqa: BLE001
            api_key = ""
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
        for endpoint in self._llamacpp_endpoints():
            try:
                status, body = http_request(endpoint + "/v1/models", timeout=1.0, headers=headers)
                if status >= 400:
                    continue
                data = json.loads(body.decode("utf-8", errors="replace"))
            except Exception:  # noqa: BLE001
                continue
            items = data.get("data") if isinstance(data, dict) else None
            if not isinstance(items, list):
                continue
            parsed = urllib.parse.urlparse(endpoint)
            try:
                port: int | None = parsed.port or (443 if parsed.scheme == "https" else 80)
            except ValueError:
                port = None
            for item in items:
                if not isinstance(item, dict):
                    continue
                model_id = str(item.get("id") or "").strip()
                if not model_id:
                    continue
                records.append(
                    {
                        "uid": _uid("llamacpp", model_id),
                        "model_id": model_id,
                        "name": model_id,
                        "category": "text",
                        "runtime": "llamacpp",
                        "runtime_model": model_id,
                        "status": "running",
                        "endpoint": endpoint,
                        "port": port,
                        "install_path": None,
                        "size_gb": None,
                        "metadata": {
                            "scanner": "llamacpp",
                            "endpoint": endpoint,
                            "owned_by": item.get("owned_by"),
                            "protocol": "openai-chat-completions",
                        },
                    }
                )
        return records

    def _scan_comfyui(
        self, probe_network: bool, extra_roots: list[str], deadline: float | None = None
    ) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        port, endpoint = configured_comfyui_endpoint(self.settings.get())
        running = False
        if probe_network:
            running = is_comfyui_running(endpoint, timeout=1.2)
        for root in find_comfyui_roots(self.paths, extra_roots):
            if self._hit_deadline(deadline):
                break
            models_dir = root / "models"
            subfolders: list[tuple[str, str | None]] = [
                ("checkpoints", None),
                ("diffusion_models", None),
                ("unet", None),
            ]
            subfolders.extend(AUX_COMFY_SUBFOLDERS.items())
            for sub, folder_category in subfolders:
                if self._hit_deadline(deadline):
                    break
                folder = models_dir / sub
                if not folder.is_dir():
                    continue
                count = 0
                for current, dirs, files in os.walk(folder):
                    if self._hit_deadline(deadline):
                        break
                    dirs[:] = [d for d in dirs if not d.startswith(".") and d not in {"put_here", "__pycache__"}]
                    for fname in files:
                        path = Path(current, fname)
                        if path.suffix.lower() not in COMFY_WEIGHT_EXTS:
                            continue
                        try:
                            size = path.stat().st_size
                        except OSError:
                            continue
                        if size < COMFY_MIN_BYTES:  # ignore tiny placeholder files
                            continue
                        count += 1
                        if count > 400:
                            break
                        category = folder_category or classify_name(fname) or "image"
                        if sub == "checkpoints":
                            rel = path.relative_to(folder).as_posix()
                            runtime_model = rel
                        else:
                            runtime_model = fname
                        records.append(
                            {
                                "uid": _uid("comfyui", str(path)),
                                "model_id": runtime_model,
                                "name": Path(fname).stem,
                                "category": category,
                                "runtime": "comfyui",
                                "runtime_model": runtime_model,
                                "status": "running" if running else "stopped",
                                "endpoint": endpoint,
                                "port": port,
                                "install_path": str(path),
                                "size_gb": round(size / 1e9, 2),
                                "metadata": {
                                    "scanner": "comfyui",
                                    "comfyui_root": str(root),
                                    "folder": sub,
                                    "checkpoint_name": runtime_model if sub == "checkpoints" else None,
                                    "needs_workflow_template": sub != "checkpoints",
                                },
                            }
                        )
        return records

    def _iter_dirs(self, root: Path, max_depth: int, deadline: float | None = None) -> Iterator[Path]:
        stack: list[tuple[Path, int]] = [(root, 0)]
        while stack:
            if self._hit_deadline(deadline):
                break
            current, depth = stack.pop()
            try:
                entries = list(os.scandir(current))
            except OSError:
                continue
            for entry in entries:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if not is_dir:
                    continue
                name = entry.name
                if name in SKIP_DIRS or name.startswith(".") or name.startswith("models--"):
                    continue
                path = Path(entry.path)
                yield path
                if depth + 1 < max_depth:
                    stack.append((path, depth + 1))

    def _complete_ggufs(self, directory: Path) -> list[Path]:
        """List loose complete GGUF files in ``directory`` (skip projector/shards)."""

        out: list[Path] = []
        try:
            entries = list(os.scandir(directory))
        except OSError:
            return out
        for entry in entries:
            name = entry.name
            if not name.lower().endswith(".gguf"):
                continue
            if _skip_gguf(name) is not None:
                continue
            out.append(Path(entry.path))
        return out

    def _gguf_file_record(
        self, gguf: Path, scanner: str, is_lm_studio: bool
    ) -> dict[str, Any]:
        """Build a per-file discovered record for one loose complete GGUF."""

        try:
            real = str(gguf.resolve())
            size = gguf.stat().st_size
        except OSError:
            real = str(gguf)
            size = 0
        real_path = Path(real)
        return {
            "uid": _uid("gguf", real),
            "model_id": gguf.name,
            "name": gguf.stem,
            "category": "text",
            "runtime": "lmstudio" if is_lm_studio else "gguf",
            "runtime_model": gguf.name,
            "status": "available",
            "endpoint": None,
            "port": None,
            "install_path": str(real_path),
            "size_gb": round(size / 1e9, 2),
            "metadata": {
                "scanner": scanner,
                "path": str(gguf.parent),
                "gguf_path": str(real_path),
                "files": [gguf.name],
            },
        }

    def _hf_record(
        self,
        model_dir: Path,
        scanner: str,
        runtime: str = "huggingface",
        category: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        name = model_dir.name
        if name.startswith("models--"):
            parts = name.split("--")
            display = "/".join(parts[1:]) if len(parts) >= 3 else name
        else:
            display = name
        path_lower = str(model_dir).lower()
        path_audio_hint = any(
            hint in path_lower
            for hint in ("asr_models", "indextts", "cosyvoice", "faster-whisper", "whisper", "/tts", "\\tts")
        )
        cat = (
            category
            or ("audio" if path_audio_hint else None)
            or classify_name(display)
            or classify_hf_config(model_dir)
            or "text"
        )
        size_gb = _dir_size_gb(model_dir)
        meta = {
            "scanner": scanner,
            "path": str(model_dir),
            "workbench_supported": False,
        }
        if extra:
            meta.update(extra)
        return {
            "uid": _uid("hf", str(model_dir)),
            "model_id": name,
            "name": display,
            "category": cat,
            "runtime": runtime,
            "runtime_model": name,
            "status": "available",
            "endpoint": None,
            "port": None,
            "install_path": str(model_dir),
            "size_gb": size_gb,
            "metadata": meta,
        }

    def _scan_model_roots(self, extra_roots: list[str], deadline: float | None = None) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        seen_files: set[str] = set()
        max_depth = int((self.settings.get().get("scan") or {}).get("max_depth") or 3)
        comfy_roots = {str(p.resolve()).lower() for p in find_comfyui_roots(self.paths, extra_roots)}

        def _add_gguf(gguf: Path, scanner: str, is_lm_studio: bool) -> bool:
            """Deduplicate by resolved real path and append a per-file GGUF record."""

            try:
                real_key = str(gguf.resolve()).lower()
            except OSError:
                real_key = str(gguf).lower()
            if real_key in seen_files:
                return False
            seen_files.add(real_key)
            records.append(self._gguf_file_record(gguf, scanner, is_lm_studio))
            return True

        for root_info in self.roots():
            if self._hit_deadline(deadline):
                break
            if not root_info["active"]:
                continue
            origin = root_info["origin"]
            if origin in {"comfyui"}:
                continue
            root = Path(root_info["path"])
            if not root.is_dir():
                continue
            resolved_root = str(root.resolve()).lower()
            if any(resolved_root.startswith(c + os.sep) or resolved_root == c for c in comfy_roots):
                continue
            if resolved_root in seen_paths:
                continue
            seen_paths.add(resolved_root)
            per_root = 0
            if root.name.lower() in {"hub", "hf-cache", "huggingface"} or any(root.glob("models--*")):
                # HuggingFace cache layout: models--org--name folders at the first level.
                try:
                    children = [Path(e.path) for e in os.scandir(root) if e.is_dir() and e.name.startswith("models--")]
                except OSError:
                    children = []
                for child in children:
                    if self._hit_deadline(deadline):
                        break
                    per_root += 1
                    if per_root > 200:
                        break
                    records.append(self._hf_record(child, "huggingface", runtime="huggingface"))
                if root.name.lower() in {"hub", "hf-cache", "huggingface"}:
                    # Dedicated cache roots only hold models--* entries.
                    continue
            is_lm_studio = any(tag in resolved_root for tag in ("lm-studio", "lmstudio", ".lmstudio"))
            scanner = "lmstudio" if is_lm_studio else "gguf-scan"

            # 根目录直属的完整 GGUF（不仅扫描子目录）。
            for gguf in self._complete_ggufs(root):
                if self._hit_deadline(deadline) or per_root > 150:
                    break
                if _add_gguf(gguf, scanner, is_lm_studio):
                    per_root += 1

            for directory in self._iter_dirs(root, max_depth, deadline):
                if per_root > 150:
                    break
                # A custom root may contain a whole ComfyUI tree: its model folders
                # are scanned per file by ``_scan_comfyui``, never as one folder record.
                try:
                    dir_lower = str(directory.resolve()).lower()
                except OSError:
                    continue
                if any(dir_lower == c or dir_lower.startswith(c + os.sep) for c in comfy_roots):
                    continue
                try:
                    names = {e.name for e in os.scandir(directory)}
                except OSError:
                    continue
                # HF / diffusers model directory
                if "model_index.json" in names or "config.json" in names:
                    if any(n.endswith((".safetensors", ".bin")) for n in names) or "model_index.json" in names:
                        per_root += 1
                        runtime = "lmstudio" if is_lm_studio else "huggingface"
                        records.append(
                            self._hf_record(directory, "lmstudio" if is_lm_studio else "huggingface", runtime=runtime)
                        )
                    continue
                # Loose weight files (GGUF / checkpoints) inside this directory
                weight_files = [n for n in names if Path(n).suffix.lower() in WEIGHT_EXT]
                if not weight_files:
                    continue
                complete_ggufs = self._complete_ggufs(directory)
                if complete_ggufs:
                    # 每个独立完整 GGUF 分别登记为独立记录，不只取 top_weights[0]。
                    for gguf in complete_ggufs:
                        if self._hit_deadline(deadline) or per_root > 150:
                            break
                        if _add_gguf(gguf, scanner, is_lm_studio):
                            per_root += 1
                    continue
                category = classify_name(directory.name)
                if category is None:
                    continue
                per_root += 1
                size_gb = 0
                for n in weight_files:
                    try:
                        size_gb += (directory / n).stat().st_size
                    except OSError:
                        pass
                records.append(
                    {
                        "uid": _uid("local", str(directory)),
                        "model_id": directory.name,
                        "name": directory.name,
                        "category": category,
                        "runtime": "local-file",
                        "runtime_model": directory.name,
                        "status": "available",
                        "endpoint": None,
                        "port": None,
                        "install_path": str(directory),
                        "size_gb": round(size_gb / 1e9, 2),
                        "metadata": {
                            "scanner": "local-dir",
                            "path": str(directory),
                            "files": sorted(weight_files)[:50],
                        },
                    }
                )
        return records

    # -------------------------------------------------------------------- scan
    def scan(self) -> dict[str, Any]:
        started = time.perf_counter()
        scan_settings = self.settings.get().get("scan") or {}
        probe_network = bool(scan_settings.get("probe_network", True))
        extra = self.effective_extra_roots()
        try:
            env_deadline = os.environ.get("LAH_SCAN_DEADLINE_SECONDS")
            deadline_seconds = float(env_deadline) if env_deadline else DEFAULT_SCAN_DEADLINE_SECONDS
        except (TypeError, ValueError):
            deadline_seconds = DEFAULT_SCAN_DEADLINE_SECONDS
        deadline = time.monotonic() + max(0.0, deadline_seconds)
        self._scan_truncated = self._hit_deadline(deadline)
        errors: list[str] = []
        records: list[dict[str, Any]] = []

        for name, fn in (
            ("ollama", lambda: self._scan_ollama(probe_network)),
            ("llamacpp", lambda: self._scan_llamacpp(probe_network)),
            ("comfyui", lambda: self._scan_comfyui(probe_network, extra, deadline)),
            ("model_roots", lambda: self._scan_model_roots(extra, deadline)),
        ):
            try:
                records.extend(fn())
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}: {exc}")

        deduped: dict[str, dict[str, Any]] = {}
        for rec in records:
            deduped[rec["uid"]] = rec

        existing = {m["uid"]: m for m in self.store.list_models(source="discovered")}
        now = _now()
        added = updated = 0
        # Per-record flags computed in earlier scans survive a rescan unless the
        # fresh record overrides them; scanner-owned keys are rebuilt every pass.
        preserved_meta_keys = ("workflow_template_ok", "workflow_template_path")
        for uid, rec in deduped.items():
            meta = dict(rec.get("metadata") or {})
            old = existing.get(uid)
            if old:
                old_meta = old.get("metadata") or {}
                meta.setdefault("first_seen", old_meta.get("first_seen") or now)
                for key in preserved_meta_keys:
                    if key not in meta and old_meta.get(key) is not None:
                        meta[key] = old_meta[key]
                updated += 1
            else:
                meta["first_seen"] = now
                added += 1
            meta["last_seen"] = now
            self.store.upsert_model(
                {
                    "uid": uid,
                    "model_id": rec.get("model_id") or rec.get("name"),
                    "name": rec.get("name") or rec.get("model_id"),
                    "category": rec.get("category"),
                    "source": "discovered",
                    "runtime": rec.get("runtime"),
                    "runtime_model": rec.get("runtime_model"),
                    "status": rec.get("status") or "available",
                    "endpoint": rec.get("endpoint"),
                    "port": rec.get("port"),
                    "pid": None,
                    "install_path": rec.get("install_path"),
                    "size_gb": rec.get("size_gb"),
                    "metadata": meta,
                }
            )
        removed = 0
        for uid in existing.keys() - deduped.keys():
            self.store.delete_model(uid)
            removed += 1

        by_category = build_category_stats(deduped.values())
        by_runtime: dict[str, int] = {}
        for rec in deduped.values():
            by_runtime[rec["runtime"]] = by_runtime.get(rec["runtime"], 0) + 1
        duration_ms = round((time.perf_counter() - started) * 1000, 1)
        summary = {
            "scanned_at": now,
            "duration_ms": duration_ms,
            "found": len(deduped),
            "added": added,
            "updated": updated,
            "removed": removed,
            "by_category": by_category,
            "by_runtime": by_runtime,
            "asset_stats": asset_stats(deduped.values()),
            "errors": errors,
            "truncated": self._scan_truncated,
            "roots": self.roots(),
            "items": sorted(deduped.values(), key=lambda r: (r["category"] or "", r["name"] or "")),
        }
        try:
            self.paths.last_scan_file.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
        return summary

    def last_scan(self) -> dict[str, Any] | None:
        try:
            if self.paths.last_scan_file.is_file():
                return json.loads(self.paths.last_scan_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
        return None

    def should_refresh_on_startup(self, max_age_seconds: float = 3600.0) -> bool:
        """Whether the desktop client should run a background discovery scan."""

        if not self.store.list_models(source="discovered"):
            return True
        summary = self.last_scan()
        if not summary or not summary.get("roots"):
            return True
        try:
            age = time.time() - self.paths.last_scan_file.stat().st_mtime
        except OSError:
            return True
        return age > max_age_seconds

    def startup_scan(self, max_age_seconds: float = 3600.0) -> dict[str, Any] | None:
        """Scan during desktop startup when the local inventory is empty or stale.

        Returns the scan summary, or ``None`` when the cached inventory is fresh.
        """

        if not self.should_refresh_on_startup(max_age_seconds=max_age_seconds):
            return None
        return self.scan()
