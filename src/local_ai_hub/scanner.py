"""Local model discovery and catalog matching.

The scanner never moves or deletes files. It reads directory metadata, builds a
normalised inventory, and matches files against catalog ``local_match``
patterns so existing local weights can be reused by the tier planner.
"""

from __future__ import annotations

import contextlib
import json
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
MAX_FILES_PER_DIR = 300
MAX_ITEMS = 800
# Collect one extra item so callers can tell whether the list was truncated.
_ITER_LIMIT = MAX_ITEMS + 1


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def classify_path(text: str) -> str:
    low = text.lower().replace("\\", "/")

    def has(*keys: str) -> bool:
        return any(k in low for k in keys)

    if has("seedvr", "relayvsr", "upscale", "esrgan", "swinir"):
        return "upscale"
    if has("hunyuan_3d", "hunyuan3d", "hunyuan-3d", "trellis", "triposg", "shap-e", "shap_e", "instantmesh"):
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


def default_model_roots(overrides: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """Return existing default roots, driven by env vars, overrides and user dirs.

    Author-specific drive letters never live in source code: set
    ``LAH_MODEL_ROOTS`` / ``COMFYUI_MODELS_DIR`` or list paths under
    ``model_roots`` in ``<data_dir>/local_overrides.json``.
    """

    overrides = overrides or {}
    candidates: list[tuple[Path, str]] = []
    explicit = env_list("LAH_MODEL_ROOTS")
    if not explicit and isinstance(overrides.get("model_roots"), list):
        explicit = [str(p) for p in overrides["model_roots"] if isinstance(p, str) and p.strip()]
    candidates.extend((Path(p), "env" if env_list("LAH_MODEL_ROOTS") else "override") for p in explicit)

    env_comfy = os.environ.get("COMFYUI_MODELS_DIR")
    if env_comfy:
        candidates.append((Path(env_comfy), "comfyui"))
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

    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for path, origin in candidates:
        try:
            key = str(path.resolve()).lower()
        except OSError:
            key = str(path).lower()
        if key in seen or not _is_dir(path):
            continue
        seen.add(key)
        result.append({"path": str(path.resolve()), "origin": origin})
    return result


def _iter_comfy(comfy_dir: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for sub in COMFY_SUBDIRS:
        folder = comfy_dir / sub
        if not _is_dir(folder):
            continue
        for current, dirs, files in os.walk(folder, followlinks=False):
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
                if len(items) >= _ITER_LIMIT:
                    return items
    return items


def _dir_total(directory: Path, max_depth: int = 4) -> tuple[float, list[str]]:
    total = 0
    files_out: list[str] = []
    base_depth = len(directory.parts)
    for current, dirs, files in os.walk(directory, followlinks=False):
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


def _iter_generic(root: Path, origin: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    root_depth = len(root.parts)
    for current, dirs, files in os.walk(root, followlinks=False):
        if len(items) >= _ITER_LIMIT:
            break
        cur = Path(current)
        depth = len(cur.parts) - root_depth
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        if depth >= 4:
            dirs[:] = []
            continue

        has_direct_weights = any(Path(f).suffix.lower() in WEIGHT_EXT for f in files)
        is_hf_dir = "model_index.json" in files or ("config.json" in files and has_direct_weights)
        is_model_cache = cur.name.startswith("models--")
        is_tts_dir = any(f in files for f in ("cosyvoice3.yaml", "gpt.pth", "s2mel.pth", "flow.pt"))
        if not (has_direct_weights or is_hf_dir or is_model_cache or is_tts_dir):
            continue

        size_gb, weight_files = _dir_total(cur)
        if size_gb < 0.05:
            continue
        # Avoid recording child directories of a directory already aggregated.
        dirs[:] = []
        category = classify_path(f"{cur.name}/{origin}")
        if category == "other" and is_model_cache:
            category = classify_path(cur.name)
        if category == "other":
            has_gguf = cur.suffix.lower() == ".gguf" or any(Path(f).suffix.lower() == ".gguf" for f in weight_files)
            category = "text" if has_gguf else "other"
        items.append(
            {
                "kind": "directory",
                "name": cur.name,
                "path": str(cur),
                "relative": str(cur.relative_to(root)).replace("\\", "/") if cur != root else cur.name,
                "size_gb": round(size_gb, 2),
                "category": category,
                "runtime": "gguf" if any(Path(f).suffix.lower() == ".gguf" for f in weight_files) else "local",
                "folder": None,
                "files": weight_files,
            }
        )
    return items


def scan_local(
    roots: Sequence[str | dict[str, Any]] | None = None,
    max_items: int = MAX_ITEMS,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Scan local model roots and return an inventory summary."""

    started = time.perf_counter()
    resolved_roots: list[dict[str, Any]] = []
    if roots is None:
        resolved_roots = default_model_roots(overrides)
    else:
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
            if _is_dir(p):
                resolved_roots.append({"path": str(p.resolve()), "origin": origin})

    items: list[dict[str, Any]] = []
    errors: list[str] = []
    for root_info in resolved_roots:
        root = Path(root_info["path"])
        disk = disk_usage_for_path(root)
        if disk:
            root_info["disk"] = disk
        try:
            is_comfy = _comfy_models_dir(root)
            found = _iter_comfy(root) if is_comfy else _iter_generic(root, root_info["origin"])
            for item in found:
                item["root"] = str(root)
                if disk:
                    item["disk"] = disk
            items.extend(found)
        except Exception as exc:  # noqa: BLE001 - a single bad root must not kill the scan
            errors.append(f"{root}: {exc}")

    # Deduplicate by resolved path, keeping the first hit.
    deduped: dict[str, dict[str, Any]] = {}
    for item in items:
        deduped.setdefault(item["path"].lower(), item)
    all_items = list(deduped.values())
    truncated = len(all_items) > max_items
    items = all_items[:max_items]

    by_category: dict[str, int] = {}
    for item in items:
        by_category[item["category"]] = by_category.get(item["category"], 0) + 1
    return {
        "scanned_at": _now(),
        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        "roots": resolved_roots,
        "count": len(items),
        "truncated": truncated,
        "total_size_gb": round(sum(i["size_gb"] for i in items), 2),
        "by_category": by_category,
        "items": sorted(items, key=lambda i: (-i["size_gb"], i["name"].lower())),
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


def save_scan_cache(scan_result: dict[str, Any], scan_file: Path | str) -> None:
    with contextlib.suppress(OSError):
        atomic_write_text(scan_file, json.dumps(scan_result, ensure_ascii=False, indent=2))


def load_scan_cache(scan_file: Path | str) -> dict[str, Any] | None:
    path = Path(scan_file)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None
