"""Local model discovery and catalog matching.

The scanner never moves or deletes files. It reads directory metadata, builds a
normalised inventory, and matches files against catalog ``local_match``
patterns so existing local weights can be reused by the tier planner.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from fnmatch import translate
from pathlib import Path
from typing import Any

from .config import env_list
from .fsutil import atomic_write_text
from .hardware import disk_usage_for_path

WEIGHT_EXT = {".gguf", ".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".onnx"}
logger = logging.getLogger("local_ai_hub.scanner")
CONFIG_NAMES = {"config.json", "model_index.json", "cosyvoice3.yaml", "configuration.json"}
SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "site-packages",
    "outputs",
    "output",
    "input",
    "custom_nodes",
    "temp",
    "tmp",
    ".cache",
    ".pytest_cache",
    "blobs",  # HF cache blobs are symlinked from snapshots; avoid double counting
}
COMFY_SUBDIRS = (
    "checkpoints",
    "diffusion_models",
    "unet",
    "text_encoders",
    "vae",
    "loras",
    "clip_vision",
    "upscale_models",
    "audio_encoders",
    "frame_interpolation",
)
COMPONENT_DIRS = {"text_encoders", "vae", "loras", "clip_vision", "audio_encoders"}
MIN_WEIGHT_BYTES = 10 * 1024 * 1024
MIN_GENERIC_GB = 0.005
MAX_FILES_PER_DIR = 300
MAX_ITEMS = 800
MAX_SCAN_ROOTS = 16
MAX_SCAN_SECONDS = 20.0
SCAN_CACHE_SCHEMA_VERSION = 1


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def classify_path(text: str) -> str:
    low = text.lower().replace("\\", "/")

    def has(*keys: str) -> bool:
        return any(k in low for k in keys)

    if has("seedvr", "relayvsr", "upscale", "esrgan", "swinir"):
        return "upscale"
    if has("hunyuan_3d", "hunyuan3d", "hunyuan-3d", "trellis", "triposr", "triposg", "shap-e", "shap_e", "instantmesh"):
        return "3d"
    if has("cosyvoice", "indextts", "whisper", "wav2vec", "w2v-bert", "asr", "tts", "qwen0.6bemo"):
        return "audio"
    video_keys = (
        "minimax_h3",
        "minimax-h3",
        "wan2",
        "wan_",
        "wan-",
        "ltx",
        "hunyuanvideo",
        "animatediff",
        "cogvideo",
        "t2v",
        "i2v",
    )
    if has(*video_keys):
        return "video"
    image_keys = (
        "qwen_image",
        "qwen-image",
        "flux",
        "sdxl",
        "sd_xl",
        "sd-xl",
        "stable-diffusion",
        "stable_diffusion",
        "sd15",
        "sd_1",
        "sd3",
        "diffusion",
        "kolors",
    )
    if has(*image_keys):
        return "image"
    text_keys = (
        "qwen4",
        "qwen3",
        "qwen2",
        "deepseek",
        "llama",
        "gemma",
        "mistral",
        "phi-",
        "gguf",
        "causallm",
        "chatglm",
        "yi-",
    )
    if has(*text_keys):
        return "text"
    return "other"


def _folder_category(folder: str, name: str) -> str:
    if folder in COMPONENT_DIRS:
        return "component"
    if folder in {"upscale_models", "frame_interpolation"}:
        return "upscale"
    category = classify_path(name)
    if category == "other" and folder == "diffusion_models":
        return "image"
    return category


def _is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _comfy_models_dir(d: Path) -> bool:
    return any(_is_dir(d / sub) for sub in ("checkpoints", "diffusion_models", "unet"))


def _is_ollama_dir(d: Path) -> bool:
    return _is_dir(d / "manifests") and _is_dir(d / "blobs")


def classify_root(path: Path) -> str:
    """Classify a scan root by directory shape (pure read-only helper).

    A ComfyUI-shaped folder is not exclusive: callers still run the generic
    walker as a fallback over non-ComfyUI subdirectories so an incidental
    ``checkpoints/`` child never hides unrelated models in the same root.
    """

    if _is_ollama_dir(path):
        return "ollama"
    if _comfy_models_dir(path):
        return "comfyui"
    return "generic"


AUTO_MODEL_SUBDIRS: tuple[str, ...] = (
    "llm/models",
    "llm-models",
    "models",
    "hf_models",
    "hf-cache/hub",
    "hf-cache",
    "AItools/models",
    "AItools/HY3D2",
    "asr_models",
    "ComfyUI/ComfyUI_windows_portable/ComfyUI/models",
    "ComfyUI/models",
    "ComfyUI_windows_portable/ComfyUI/models",
)


def _filesystem_drives() -> list[Path]:
    """Return existing filesystem drive roots on Windows (empty elsewhere)."""

    if os.name != "nt":
        return []
    drivers: list[Path] = []
    try:
        listdrives = getattr(os, "listdrives", None)
        raw = list(listdrives()) if callable(listdrives) else [f"{letter}:\\" for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ"]
    except OSError:
        raw = [f"{letter}:\\" for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ"]
    for item in raw:
        p = Path(item)
        if _is_dir(p):
            drivers.append(p)
    return drivers


def discover_model_roots() -> list[Path]:
    """Auto-detect common model directories on all local fixed drives.

    The list is intentionally derived from generic directory conventions
    (``llm/models``, ``models``, ``hf_models``, ``AItools/models``, ComfyUI
    portable layout, ...) instead of author-specific drive letters, so a new
    workstation is picked up without editing local_overrides.json.
    """

    if os.environ.get("LAH_DISABLE_AUTO_DISCOVERY"):
        return []
    candidates: list[Path] = []
    for drive in _filesystem_drives():
        for rel in AUTO_MODEL_SUBDIRS:
            candidates.append(drive / rel)
    if os.name != "nt":
        candidates.extend([Path("/models"), Path("/opt/models"), Path("/data/models")])
    home = Path.home()
    candidates.extend([home / "llm" / "models", home / "llm-models"])
    found: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        try:
            key = str(path.resolve()).lower()
        except OSError:
            key = str(path).lower()
        if key in seen or not _is_dir(path):
            continue
        seen.add(key)
        found.append(path)
    return found


def default_model_roots(overrides: dict[str, Any] | None = None, *, auto_discover: bool = True) -> list[dict[str, str]]:
    """Return existing default roots, driven by env vars, overrides, user dirs and auto discovery.

    Author-specific drive letters never live in source code: set
    ``LAH_MODEL_ROOTS`` / ``COMFYUI_MODELS_DIR`` or list paths under
    ``model_roots`` in ``<data_dir>/local_overrides.json``. Common layouts on
    all local drives are discovered automatically unless
    ``LAH_DISABLE_AUTO_DISCOVERY=1`` (or ``auto_discover=False``) is set.
    """

    overrides = overrides or {}
    candidates: list[tuple[Path, str]] = []
    explicit = env_list("LAH_MODEL_ROOTS")
    if not explicit and isinstance(overrides.get("model_roots"), list):
        explicit = [str(p) for p in overrides["model_roots"] if isinstance(p, str) and p.strip()]
    candidates.extend(
        (Path(p).expanduser(), "env" if env_list("LAH_MODEL_ROOTS") else "override") for p in explicit if p.strip()
    )

    env_comfy = os.environ.get("COMFYUI_MODELS_DIR")
    if env_comfy:
        candidates.append((Path(env_comfy).expanduser(), "comfyui"))
    elif isinstance(overrides.get("comfyui_dir"), str) and overrides["comfyui_dir"].strip():
        comfy = Path(overrides["comfyui_dir"]).expanduser()
        candidates.append((comfy / "models" if (comfy / "models").is_dir() else comfy, "comfyui"))

    home = Path.home()
    candidates.extend(
        [
            (home / ".cache" / "huggingface" / "hub", "huggingface"),
            (home / ".ollama" / "models", "ollama"),
            (home / ".cache" / "lm-studio" / "models", "lmstudio"),
            (home / ".lmstudio" / "models", "lmstudio"),
            (home / "models", "models"),
        ]
    )
    if os.name != "nt":
        candidates.extend([(Path("/opt/models"), "models"), (Path("/models"), "models")])
    if auto_discover and not os.environ.get("LAH_DISABLE_AUTO_DISCOVERY"):
        for path in discover_model_roots():
            candidates.append((path, "auto"))

    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for path, origin in candidates:
        try:
            key = str(path.resolve()).lower()
        except OSError:
            key = str(path).lower()
        if key in seen or not _is_dir(path):
            continue
        # Directory shape determines the scanner; origin is display metadata.
        # Upgrade the semantic origin even when an explicit root appeared first.
        kind = classify_root(path)
        if kind != "generic":
            origin = kind
        seen.add(key)
        result.append({"path": str(path.resolve()), "origin": origin})
    return result


def _iter_comfy(comfy_dir: Path, deadline: float | None = None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for sub in COMFY_SUBDIRS:
        folder = comfy_dir / sub
        if not _is_dir(folder):
            continue
        for current, dirs, files in os.walk(folder, followlinks=False):
            if deadline is not None and time.monotonic() >= deadline:
                return items
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
            for fname in files:
                p = Path(current) / fname
                if p.suffix.lower() not in WEIGHT_EXT:
                    continue
                try:
                    size = p.stat().st_size
                except OSError:
                    continue
                if size < MIN_WEIGHT_BYTES:
                    continue
                category = _folder_category(sub, fname)
                items.append(
                    {
                        "kind": "comfyui",
                        "name": p.stem if sub != "checkpoints" else p.name,
                        "path": str(p),
                        "relative": str(p.relative_to(comfy_dir)).replace("\\", "/"),
                        "size_gb": round(size / 1024**3, 2),
                        "category": category,
                        "runtime": "comfyui",
                        "folder": sub,
                        "files": [str(p)],
                    }
                )
    return items


def _iter_ollama(root: Path, deadline: float | None = None) -> list[dict[str, Any]]:
    """Scan Ollama's manifest tree and map model layers to blob sizes.

    Ollama stores weights as extension-less ``blobs/sha256-*`` files and keeps
    the tag -> digest mapping in ``manifests/<registry>/<namespace>/<model>/<tag>``.
    Walking the manifest tree is the only reliable way to discover local models
    without executing the Ollama CLI.
    """

    manifests_dir = root / "manifests"
    blobs_dir = root / "blobs"
    if not _is_dir(manifests_dir) or not _is_dir(blobs_dir):
        return []
    items: list[dict[str, Any]] = []
    manifest_files: list[Path] = []
    try:
        for current, _dirs, files in os.walk(manifests_dir, followlinks=False):
            if deadline is not None and time.monotonic() >= deadline:
                break
            manifest_files.extend(Path(current) / name for name in files)
    except OSError:
        return []
    for manifest_path in manifest_files:
        if deadline is not None and time.monotonic() >= deadline:
            break
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict):
            continue
        layers = raw.get("layers")
        if not isinstance(layers, list):
            continue
        total_bytes = 0
        weight_files: list[str] = []
        primary = ""
        for layer in layers:
            if not isinstance(layer, dict):
                continue
            media_type = str(layer.get("mediaType") or "")
            if not any(token in media_type for token in ("model", "projector", "adapter", "vae")):
                continue
            digest = str(layer.get("digest") or "")
            if not digest.startswith("sha256:"):
                continue
            blob = blobs_dir / f"sha256-{digest.split(':', 1)[1]}"
            try:
                if not blob.is_file():
                    continue
                blob_size = blob.stat().st_size
            except OSError:
                continue
            total_bytes += blob_size
            weight_files.append(str(blob))
            if not primary and ".model" in media_type:
                primary = str(blob)
        if total_bytes < MIN_WEIGHT_BYTES or not weight_files:
            continue
        size_gb = total_bytes / 1024**3
        if size_gb < MIN_GENERIC_GB:
            continue
        rel_parts = manifest_path.relative_to(manifests_dir).parts
        if len(rel_parts) >= 3:
            tag = rel_parts[-1]
            model_name = rel_parts[-2]
            namespace = rel_parts[-3]
            display = f"{model_name}:{tag}" if namespace == "library" else f"{namespace}/{model_name}:{tag}"
        else:
            display = manifest_path.name
        item_path = primary or weight_files[0]
        # Multiple tags may legally share one weight blob in Ollama's store;
        # keep every tag item so local_match can resolve all installed tags.
        category = classify_path(f"{display}/{manifest_path.parent.name}")
        items.append(
            {
                "kind": "ollama",
                "name": display,
                "path": item_path,
                "relative": str(manifest_path.relative_to(root)).replace("\\", "/"),
                "size_gb": round(size_gb, 2),
                "category": category,
                "runtime": "ollama",
                "folder": None,
                "files": weight_files,
            }
        )
    return items


def _dir_total(directory: Path, max_depth: int = 4, deadline: float | None = None) -> tuple[float, list[str]]:
    total = 0
    files_out: list[str] = []
    base_depth = len(directory.parts)
    for current, dirs, files in os.walk(directory, followlinks=False):
        if deadline is not None and time.monotonic() >= deadline:
            break
        cur = Path(current)
        depth = len(cur.parts) - base_depth
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".") and not d.startswith("run-")]
        if depth >= max_depth:
            dirs[:] = []
        for fname in files:
            p = cur / fname
            ext = p.suffix.lower()
            if ext not in WEIGHT_EXT and fname not in CONFIG_NAMES and fname != "cosyvoice3.yaml":
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            if ext in WEIGHT_EXT and size < MIN_WEIGHT_BYTES:
                continue
            total += size
            if len(files_out) < MAX_FILES_PER_DIR:
                files_out.append(str(p))
    return total / 1024**3, files_out


def _direct_total(directory: Path, filenames: list[str], deadline: float | None = None) -> tuple[float, list[str]]:
    """Aggregate only files directly inside a container directory.

    Used when scattered weights live next to sub-directories that are their
    own models: counting the whole tree would swallow those children.
    """

    total = 0
    files_out: list[str] = []
    for fname in filenames:
        if deadline is not None and time.monotonic() >= deadline:
            break
        p = directory / fname
        ext = p.suffix.lower()
        if ext not in WEIGHT_EXT and fname not in CONFIG_NAMES and fname != "cosyvoice3.yaml":
            continue
        try:
            if p.is_dir():
                continue
            size = p.stat().st_size
        except OSError:
            continue
        if ext in WEIGHT_EXT and size < MIN_WEIGHT_BYTES:
            continue
        total += size
        if len(files_out) < MAX_FILES_PER_DIR:
            files_out.append(str(p))
    return total / 1024**3, files_out


def _hf_snapshot_dir(cache_dir: Path, weight_files: list[str]) -> Path | None:
    """Pick the snapshot directory backing a HuggingFace ``models--*`` cache."""

    snap_root = cache_dir / "snapshots"
    if not snap_root.is_dir():
        return None
    candidates: list[Path] = []
    for weight in weight_files:
        try:
            relative = Path(weight).relative_to(snap_root)
        except ValueError:
            continue
        if len(relative.parts) >= 2:
            candidates.append(snap_root / relative.parts[0])
    if candidates:
        return max(set(candidates), key=lambda path: path.stat().st_mtime if path.exists() else 0.0)
    revs = [path for path in snap_root.iterdir() if path.is_dir()]
    return max(revs, key=lambda path: path.stat().st_mtime) if revs else None


def _iter_generic(
    root: Path,
    origin: str,
    deadline: float | None = None,
    excluded_top_dirs: frozenset[str] | set[str] | None = None,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    root_depth = len(root.parts)
    for current, dirs, files in os.walk(root, followlinks=False):
        if deadline is not None and time.monotonic() >= deadline:
            return items
        cur = Path(current)
        depth = len(cur.parts) - root_depth
        excluded = excluded_top_dirs if (excluded_top_dirs and depth == 0) else ()
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and d not in excluded and not d.startswith(".")]
        if depth > 4:
            dirs[:] = []
            continue

        has_direct_weights = any(Path(f).suffix.lower() in WEIGHT_EXT for f in files)
        is_hf_dir = "model_index.json" in files or ("config.json" in files and has_direct_weights)
        is_model_cache = cur.name.startswith("models--")
        is_tts_dir = any(f in files for f in ("cosyvoice3.yaml", "gpt.pth", "s2mel.pth", "flow.pt"))
        if not (has_direct_weights or is_hf_dir or is_model_cache or is_tts_dir):
            if depth >= 4:
                dirs[:] = []
            continue
        if depth >= 4:
            dirs[:] = []

        # Recognised model layouts (HF/diffusers/TTS caches) aggregate the
        # whole tree. A plain directory with loose weights is different: it
        # may be a container whose sub-directories are separate models, so
        # only its direct files form an item and children keep being walked.
        whole_tree = is_hf_dir or is_model_cache or is_tts_dir
        if whole_tree:
            size_gb, weight_files = _dir_total(cur, deadline=deadline)
        else:
            size_gb, weight_files = _direct_total(cur, files, deadline=deadline)
        if size_gb < MIN_GENERIC_GB:
            continue
        item_path = cur
        model_dir: str | None = None
        if whole_tree:
            # Avoid recording child directories of a directory already aggregated.
            dirs[:] = []
            if is_model_cache:
                snapshot = _hf_snapshot_dir(cur, weight_files)
                if snapshot is not None:
                    model_dir = str(snapshot)
        category = classify_path(f"{cur.name}/{origin}")
        if category == "other" and is_model_cache:
            category = classify_path(cur.name)
        if category == "other":
            has_gguf = cur.suffix.lower() == ".gguf" or any(Path(f).suffix.lower() == ".gguf" for f in weight_files)
            category = "text" if has_gguf else "other"
        item: dict[str, Any] = {
            "kind": "directory",
            "name": cur.name,
            "path": str(item_path),
            "relative": str(cur.relative_to(root)).replace("\\", "/") if cur != root else cur.name,
            "size_gb": round(size_gb, 2),
            "category": category,
            "runtime": "gguf" if any(Path(f).suffix.lower() == ".gguf" for f in weight_files) else "local",
            "folder": None,
            "files": weight_files,
        }
        if model_dir:
            item["model_dir"] = model_dir
        items.append(item)
    return items


def scan_local(
    roots: Sequence[str | dict[str, Any]] | None = None,
    max_items: int = MAX_ITEMS,
    overrides: dict[str, Any] | None = None,
    max_seconds: float = MAX_SCAN_SECONDS,
) -> dict[str, Any]:
    """Scan local model roots and return an inventory summary."""

    started = time.perf_counter()
    logger.info(
        "scanning local roots: custom_roots=%s max_seconds=%s max_items=%s",
        "yes" if roots is not None else "no",
        max_seconds,
        max_items,
    )
    deadline = time.monotonic() + max_seconds if max_seconds and max_seconds > 0 else None
    resolved_roots: list[dict[str, Any]] = []
    if roots is None:
        resolved_roots = default_model_roots(overrides)
    else:
        seen_roots: set[str] = set()
        for raw in roots:
            if isinstance(raw, dict):
                path_str = raw.get("path")
                origin = raw.get("origin") or "custom"
            else:
                path_str = str(raw)
                origin = "custom"
            if not path_str:
                continue
            p = Path(path_str).expanduser()
            if not _is_dir(p):
                continue
            resolved = p.resolve()
            key = str(resolved).lower()
            if key in seen_roots:
                continue
            seen_roots.add(key)
            if _is_ollama_dir(resolved):
                origin = "ollama"
            elif _comfy_models_dir(resolved):
                origin = "comfyui"
            resolved_roots.append({"path": str(resolved), "origin": origin})

    items: list[dict[str, Any]] = []
    errors: list[str] = []
    timed_out = False
    root_limit_exceeded = False
    if len(resolved_roots) > MAX_SCAN_ROOTS:
        errors.append(f"根目录数量超过上限 {MAX_SCAN_ROOTS}，仅扫描前 {MAX_SCAN_ROOTS} 个")
        logger.warning("scan root limit exceeded: %d > %d", len(resolved_roots), MAX_SCAN_ROOTS)
        resolved_roots = resolved_roots[:MAX_SCAN_ROOTS]
        root_limit_exceeded = True
    for root_info in resolved_roots:
        if deadline is not None and time.monotonic() >= deadline:
            timed_out = True
            errors.append(f"扫描达到时间上限 {max_seconds:g}s，结果可能不完整；请缩小根目录范围")
            break
        root = Path(root_info["path"])
        disk = disk_usage_for_path(root)
        if disk:
            root_info["disk"] = disk
        try:
            kind = classify_root(root)
            found: list[dict[str, Any]] = []
            if kind == "ollama":
                # Dispatch by directory shape: explicit model_roots entries
                # pointing at ~/.ollama/models must still use the manifest
                # scanner even when their origin is "env"/"override"/"custom".
                root_info["origin"] = "ollama"
                found.extend(_iter_ollama(root, deadline=deadline))
                found.extend(
                    _iter_generic(
                        root,
                        root_info["origin"],
                        deadline=deadline,
                        excluded_top_dirs=frozenset({"manifests", "blobs"}),
                    )
                )
            elif kind == "comfyui":
                found.extend(_iter_comfy(root, deadline=deadline))
                # Generic fallback always runs; skip only top-level folders
                # already scanned by _iter_comfy so other models are not lost.
                found.extend(
                    _iter_generic(
                        root,
                        root_info["origin"],
                        deadline=deadline,
                        excluded_top_dirs=frozenset(COMFY_SUBDIRS),
                    )
                )
            else:
                found.extend(_iter_generic(root, root_info["origin"], deadline=deadline))
            for item in found:
                item["root"] = str(root)
                if disk:
                    item["disk"] = disk
            items.extend(found)
        except Exception as exc:  # noqa: BLE001 - a single bad root must not kill the scan
            errors.append(f"{root}: {exc}")
            logger.warning("scan root failed: %s: %s", root, exc)

    # Deduplicate by resolved path, keeping the first hit. Ollama items use
    # their manifest relative path because distinct tags can share one blob.
    deduped: dict[Any, dict[str, Any]] = {}
    for item in items:
        if item.get("kind") == "ollama":
            dedup_key: Any = ("ollama", str(item.get("relative") or item.get("name") or item["path"]).lower())
        else:
            dedup_key = item["path"].lower()
        deduped.setdefault(dedup_key, item)
    all_items = sorted(
        deduped.values(),
        key=lambda i: (-float(i.get("size_gb") or 0.0), str(i.get("name") or "").lower()),
    )
    item_limit_exceeded = len(all_items) > max_items
    truncated = item_limit_exceeded or timed_out or root_limit_exceeded
    if deadline is not None and not timed_out and time.monotonic() >= deadline:
        timed_out = True
        truncated = True
        errors.append(f"扫描达到时间上限 {max_seconds:g}s，结果可能不完整；请缩小根目录范围")
    items = all_items[:max_items]

    truncated_reason: str | None = None
    if timed_out:
        truncated_reason = "deadline"
    elif root_limit_exceeded:
        truncated_reason = "root_limit"
    elif item_limit_exceeded:
        truncated_reason = "item_limit"

    by_category: dict[str, int] = {}
    for item in items:
        by_category[item["category"]] = by_category.get(item["category"], 0) + 1
    duration_ms = round((time.perf_counter() - started) * 1000, 1)
    if timed_out:
        logger.warning(
            "scan deadline reached after %.1f ms: roots=%d items=%d truncated=%s",
            duration_ms,
            len(resolved_roots),
            len(items),
            truncated,
        )
    else:
        logger.info(
            "scan completed in %.1f ms: roots=%d items=%d errors=%d truncated=%s reason=%s",
            duration_ms,
            len(resolved_roots),
            len(items),
            len(errors),
            truncated,
            truncated_reason,
        )
    return {
        "scanned_at": _now(),
        "duration_ms": duration_ms,
        "roots": resolved_roots,
        "count": len(items),
        "truncated": truncated,
        "truncated_reason": truncated_reason,
        "timed_out": timed_out,
        "total_size_gb": round(sum(i["size_gb"] for i in items), 2),
        "by_category": by_category,
        "items": items,
        "errors": errors,
    }


_GLOB_CHARS = set("*?[]")


def _norm_path(value: str) -> str:
    return str(value).lower().replace("\\", "/")


def _override_patterns(overrides: dict[str, Any] | None, model_id: str) -> list[str] | None:
    """Return user-supplied local_match patterns that override catalog ones."""

    if not isinstance(overrides, dict):
        return None
    user_match = overrides.get("local_match")
    if not isinstance(user_match, dict):
        return None
    custom = user_match.get(model_id)
    if isinstance(custom, dict):
        custom = custom.get("patterns")
    if not isinstance(custom, list):
        return None
    cleaned = [str(p).strip() for p in custom if isinstance(p, str) and p.strip()]
    return cleaned or None


def match_catalog(
    catalog_models: list[dict[str, Any]],
    scan_result: dict[str, Any],
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Match scanned items against catalog ``local_match.patterns``.

    A model counts as installed when every configured pattern matches at least
    one scanned file. Patterns are precompiled with :func:`fnmatch.translate`
    and exact basenames go through a ``basename -> entries`` index instead of
    scanning every item x file x pattern in Python. Users can override a
    model's patterns in ``local_overrides.json`` under
    ``{"local_match": {"<model-id>": ["pattern", ...]}}`` to match their own
    filenames or quantization variants.
    """

    items = scan_result.get("items") or []
    installed: dict[str, dict[str, Any]] = {}
    matched_item_paths: set[str] = set()

    # basename -> [(original file string, item)], path candidates for patterns with '/'.
    basename_index: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    path_candidates: list[tuple[str, str, str, dict[str, Any]]] = []
    for item in items:
        raw_files = [item.get("path", ""), *(item.get("files") or [item.get("path", "")])]
        seen_item_files: set[str] = set()
        for raw in raw_files:
            if not raw:
                continue
            norm = _norm_path(raw)
            if norm in seen_item_files:
                continue
            seen_item_files.add(norm)
            base = norm.rsplit("/", 1)[-1]
            basename_index.setdefault(base, []).append((str(raw), item))
            path_candidates.append((norm, base, str(raw), item))
        if item.get("kind") == "ollama":
            # Ollama items point at hashed blobs, while users and catalog
            # entries refer to the manifest tag (qwen3.5:4b) and relative
            # manifest path. Index those aliases but keep reporting the blob
            # path as the matched raw path so launch hints stay usable.
            raw_path = str(item.get("path") or "")
            if raw_path:
                for alias in (item.get("name"), item.get("relative")):
                    if not isinstance(alias, str) or not alias.strip():
                        continue
                    norm = _norm_path(alias)
                    if norm in seen_item_files:
                        continue
                    seen_item_files.add(norm)
                    base = norm.rsplit("/", 1)[-1]
                    basename_index.setdefault(base, []).append((raw_path, item))
                    path_candidates.append((norm, base, raw_path, item))

    def hits_for_pattern(pattern: str) -> list[tuple[str, dict[str, Any]]]:
        pat = _norm_path(pattern)
        if not pat:
            return []
        if "/" not in pat and not (_GLOB_CHARS & set(pat)):
            return list(basename_index.get(pat, []))
        regex = re.compile(translate(pat))
        star_regex = re.compile(translate(f"*{pat}"))
        hits: list[tuple[str, dict[str, Any]]] = []
        if "/" not in pat:
            for base, entries in basename_index.items():
                if regex.match(base) or star_regex.match(base):
                    hits.extend(entries)
        else:
            for norm, base, raw, item in path_candidates:
                if regex.match(norm) or regex.match(base) or star_regex.match(norm):
                    hits.append((raw, item))
        return hits

    for model in catalog_models:
        spec = model.get("local_match") or {}
        patterns = _override_patterns(overrides, str(model.get("id") or ""))
        if patterns is None:
            patterns = spec.get("patterns") or []
        if not patterns:
            continue
        matched_items: list[dict[str, Any]] = []
        matched_files: list[str] = []
        missing: list[str] = []
        for pattern in patterns:
            hits = hits_for_pattern(str(pattern))
            if hits:
                matched_files.extend(raw for raw, _ in hits)
                matched_items.extend(item for _, item in hits)
            else:
                missing.append(pattern)
        if missing:
            continue
        unique_items: dict[str, dict[str, Any]] = {}
        for item in matched_items:
            unique_items[item["path"]] = item
        unique_files = list(dict.fromkeys(matched_files))
        local_size = round(sum(i["size_gb"] for i in unique_items.values()), 2)
        matched_item_paths.update(unique_items.keys())
        disk = next((i.get("disk") for i in unique_items.values() if i.get("disk")), None)
        installed[model["id"]] = {
            "installed": True,
            "model_id": model["id"],
            "model_name": model.get("name"),
            "local_size_gb": local_size,
            "paths": unique_files,
            "matched_files": unique_files,
            "matched_items": list(unique_items.values()),
            "missing_patterns": [],
            "disk": disk,
        }

    unmatched = [item for item in items if item["path"] not in matched_item_paths]
    return {"installed": installed, "unmatched": unmatched}


def _is_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON number is not allowed: {value}")


def _valid_scan_cache(data: Any) -> bool:
    """Return True only when cached scan data matches the expected schema."""

    if not isinstance(data, dict):
        return False
    if data.get("timed_out") is not None and not isinstance(data.get("timed_out"), bool):
        return False
    truncated_reason = data.get("truncated_reason")
    if truncated_reason is not None and truncated_reason not in {"root_limit", "item_limit", "deadline"}:
        return False
    if data.get("schema_version") != SCAN_CACHE_SCHEMA_VERSION:
        return False
    items = data.get("items")
    if not isinstance(items, list):
        return False
    roots = data.get("roots")
    if not isinstance(roots, list) or any(
        not isinstance(root, dict) or not isinstance(root.get("path"), str) for root in roots
    ):
        return False
    errors = data.get("errors", [])
    if not isinstance(errors, list) or any(not isinstance(error, str) for error in errors):
        return False
    scanned_at = data.get("scanned_at")
    if scanned_at is not None and not isinstance(scanned_at, str):
        return False
    count = data.get("count", len(items))
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        return False
    for item in items:
        if not isinstance(item, dict):
            return False
        for key in ("kind", "name", "path", "category", "runtime"):
            if not isinstance(item.get(key), str):
                return False
        if not _is_number(item.get("size_gb")) or item["size_gb"] < 0:
            return False
        files = item.get("files", [])
        if not isinstance(files, list) or any(not isinstance(path, str) for path in files):
            return False
        folder = item.get("folder")
        if folder is not None and not isinstance(folder, str):
            return False
        model_dir = item.get("model_dir")
        if model_dir is not None and not isinstance(model_dir, str):
            return False
    return True


def save_scan_cache(scan_result: dict[str, Any], scan_file: Path | str) -> None:
    payload = {**scan_result, "schema_version": SCAN_CACHE_SCHEMA_VERSION}
    try:
        atomic_write_text(scan_file, json.dumps(payload, ensure_ascii=False, indent=2))
    except OSError as exc:
        logger.warning("failed to persist scan cache at %s: %s", scan_file, exc)


def load_scan_cache(scan_file: Path | str) -> dict[str, Any] | None:
    """Load the scan cache, returning None for missing, corrupt or outdated files."""

    path = Path(scan_file)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_json_constant)
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return data if _valid_scan_cache(data) else None
