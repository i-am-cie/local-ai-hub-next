"""Single source of truth for model scan directories and the category taxonomy.

Both the core scanner (:mod:`local_ai_hub.scanner`) and the lifecycle
discovery service (:mod:`local_ai_hub.lifecycle.services.discovery`) derive
their root candidates, ComfyUI auxiliary subfolder mappings and category
classifiers from this module, so the "本机扫描" page and the "模型库" page
report the same inventory for the same file tree.

The module is read-only: it never moves, deletes or writes files. Existing
public names in either scanner are re-exported for backwards compatibility;
only additive helpers live here.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

# --------------------------------------------------------------------- taxonomy
#: Canonical categories shared by both scanners. ``component`` is a ComfyUI
#: auxiliary subtype (LoRA / VAE / encoder / controlnet ...); the lifecycle
#: service keeps it as its own category while the core scanner maps the same
#: folders to ``component`` too.
CATEGORIES: tuple[str, ...] = (
    "text",
    "image",
    "video",
    "audio",
    "upscale",
    "3d",
    "component",
    "other",
)

#: Stable rendering order for per-category summaries.
CATEGORY_ORDER: tuple[str, ...] = (
    "text",
    "image",
    "video",
    "audio",
    "upscale",
    "3d",
    "component",
    "other",
)

#: Weight extensions recognised by both scanners.
WEIGHT_EXT: frozenset[str] = frozenset({".gguf", ".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".onnx"})

# --------------------------------------------------------------------- hints
#: Lowercase substring hints, merged from both scanners. Order matters:
#: upscale -> 3d -> audio -> video -> image -> text -> other.
UPSCALE_HINTS: tuple[str, ...] = (
    "seedvr",
    "relayvsr",
    "upscale",
    "esrgan",
    "swinir",
)

THREE_D_HINTS: tuple[str, ...] = (
    "hunyuan_3d",
    "hunyuan3d",
    "hunyuan-3d",
    "trellis",
    "triposr",
    "triposg",
    "shap-e",
    "shap_e",
    "instantmesh",
    "direct3d",
    "pixal3d",
    "sdforcer",
)

AUDIO_HINTS: tuple[str, ...] = (
    "cosyvoice",
    "indextts",
    "whisper",
    "faster-whisper",
    "wav2vec",
    "w2v-bert",
    "sensevoice",
    "paraformer",
    "funasr",
    "asr",
    "tts",
    "qwen0.6bemo",
    "audio",
)

VIDEO_HINTS: tuple[str, ...] = (
    "minimax_h3",
    "minimax-h3",
    "minimax",
    "h3_",
    "ref2va",
    "wan2",
    "wan_",
    "wan-",
    "ltx",
    "hunyuanvideo",
    "animatediff",
    "cogvideo",
    "mochi",
    "svd",
    "t2v",
    "i2v",
)

IMAGE_HINTS: tuple[str, ...] = (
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
    "sd-v1",
    "sd3",
    "diffusion",
    "kolors",
    "dreamshaper",
    "realistic",
    "anything",
    "juggernaut",
    "pixart",
    "controlnet",
)

TEXT_HINTS: tuple[str, ...] = (
    "qwen4",
    "qwen3",
    "qwen2",
    "qwen",
    "deepseek",
    "llama",
    "gemma",
    "mistral",
    "phi",
    "phi-",
    "gguf",
    "causallm",
    "forcausallm",
    "forconditionalgeneration",
    "lmhead",
    "seq2seq",
    "chatglm",
    "gpt",
    "baichuan",
    "internlm",
    "falcon",
    "bloom",
    "yi",
    "yi-",
    "mixtral",
)

#: Architecture keywords matched against HuggingFace ``config.json`` metadata
#: (architectures / model_type), reused by the lifecycle HF classifier.
TEXT_ARCH_HINTS: tuple[str, ...] = (
    "forcausallm",
    "forconditionalgeneration",
    "lmhead",
    "causallm",
    "seq2seq",
    "qwen",
    "llama",
    "deepseek",
    "gemma",
    "phi",
    "mistral",
    "chatglm",
    "gpt",
    "baichuan",
    "internlm",
    "falcon",
    "bloom",
    "yi",
    "mixtral",
)


def _has(low: str, keys: Sequence[str]) -> bool:
    return any(k in low for k in keys)


def classify_path(text: str) -> str:
    """Classify a file / directory name into a canonical category.

    Returns one of :data:`CATEGORIES`; unmatched names fall back to
    ``"other"``. The classification is pure substring matching on the
    lowercased, slash-normalised text.
    """

    low = text.lower().replace("\\", "/")
    if _has(low, UPSCALE_HINTS):
        return "upscale"
    if _has(low, THREE_D_HINTS):
        return "3d"
    if _has(low, AUDIO_HINTS):
        return "audio"
    if _has(low, VIDEO_HINTS):
        return "video"
    if _has(low, IMAGE_HINTS):
        return "image"
    if _has(low, TEXT_HINTS):
        return "text"
    return "other"


def classify_name(name: str) -> str | None:
    """Lifecycle-friendly classifier: ``None`` when the category is unknown."""

    result = classify_path(name)
    return None if result == "other" else result


# ----------------------------------------------------------------- ComfyUI layout
#: Primary ComfyUI weight folders scanned per-file by both scanners.
COMFY_PRIMARY_SUBFOLDERS: tuple[str, ...] = ("checkpoints", "diffusion_models", "unet")

#: Auxiliary ComfyUI folders: LoRA / VAE / encoders / controlnet are
#: ``component``; super-resolution and frame interpolation are ``upscale``.
COMFY_AUX_SUBFOLDERS: dict[str, str] = {
    "loras": "component",
    "vae": "component",
    "text_encoders": "component",
    "clip": "component",
    "clip_vision": "component",
    "controlnet": "component",
    "embeddings": "component",
    "style_models": "component",
    "model_patches": "component",
    "audio_encoders": "component",
    "upscale_models": "upscale",
    "frame_interpolation": "upscale",
}


def comfy_subfolders() -> tuple[str, ...]:
    """All ComfyUI model subfolders (primary + auxiliary), stable order."""

    return COMFY_PRIMARY_SUBFOLDERS + tuple(COMFY_AUX_SUBFOLDERS)


def component_dirs() -> frozenset[str]:
    """Auxiliary folders whose category is ``component``."""

    return frozenset(name for name, category in COMFY_AUX_SUBFOLDERS.items() if category == "component")


def aux_category(folder: str) -> str | None:
    """Return the fixed category for an auxiliary ComfyUI folder, if any."""

    return COMFY_AUX_SUBFOLDERS.get(folder)


def classify_comfy_folder(folder: str, name: str) -> str:
    """Classify a file inside a ComfyUI models subfolder.

    Auxiliary folders keep their fixed category; primary folders fall back to
    name classification, with ``diffusion_models`` defaulting to ``image``
    when the name is unrecognised.
    """

    fixed = COMFY_AUX_SUBFOLDERS.get(folder)
    if fixed is not None:
        return fixed
    category = classify_path(name)
    if category == "other" and folder == "diffusion_models":
        return "image"
    return category


# ----------------------------------------------------------------- scan roots
#: Relative sub-directories probed under every fixed drive (Windows) / home on
#: auto-discovery. Shared by the core ``discover_model_roots`` helper and the
#: lifecycle root listing so both sides discover the same layouts.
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

#: Default per-user roots, expressed as ``(relative path, origin, note)``.
HOME_MODEL_ROOTS: tuple[tuple[str, str, str], ...] = (
    (".cache/huggingface/hub", "huggingface", "HuggingFace 模型缓存"),
    (".ollama/models", "ollama", "Ollama 本地模型仓库"),
    (".cache/lm-studio/models", "lmstudio", "LM Studio 模型目录"),
    (".lmstudio/models", "lmstudio", "LM Studio 模型目录"),
    ("models", "models", "用户模型目录"),
)

#: Non-Windows fallback roots appended when auto-discovery runs off Windows.
POSIX_FALLBACK_ROOTS: tuple[str, ...] = ("/opt/models", "/models", "/data/models")


# -------------------------------------------------------------------- statistics
def build_category_stats(records: Iterable[dict[str, Any]], *, category_key: str = "category") -> dict[str, int]:
    """Count records per category, with a stable ``CATEGORY_ORDER`` layout.

    Unknown / missing categories collapse to ``other``. The returned dict only
    holds categories actually present, mirroring the historical scan summaries.
    """

    stats: dict[str, int] = {}
    for record in records:
        category = str(record.get(category_key) or "other")
        stats[category] = stats.get(category, 0) + 1
    ordered: dict[str, int] = {}
    for category in CATEGORY_ORDER:
        if category in stats:
            ordered[category] = stats[category]
    for category, count in stats.items():
        if category not in ordered:
            ordered[category] = count
    return ordered


def normalize_category(category: str | None, *, target: str = "core") -> str:
    """Normalize a category between the core and lifecycle taxonomies.

    The two taxonomies already share ``text/image/video/audio/upscale/3d``;
    ``component`` is the lifecycle auxiliary subtype and the core scanner
    reports the same folders as ``component``. Unknown / empty values fall
    back to ``other`` (core) or ``text`` (legacy lifecycle default).
    """

    raw = str(category or "").strip().lower()
    if raw in CATEGORIES:
        return raw
    return "text" if target == "lifecycle" else "other"


def asset_stats(records: Iterable[dict[str, Any]], *, category_key: str = "category") -> dict[str, Any]:
    """Shared summary block: total count plus per-category breakdown."""

    by_category = build_category_stats(records, category_key=category_key)
    return {"total": sum(by_category.values()), "by_category": by_category}
