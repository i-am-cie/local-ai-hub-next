"""Shared local ComfyUI model-stack detection and workflow builders.

``diffusion_models`` / ``unet`` weights cannot be loaded with
``CheckpointLoaderSimple``: they need a small loader stack (UNETLoader +
CLIPLoader + VAELoader + ModelSamplingAuraFlow).  This module is the single
place that knows how to recognise a locally installed Qwen-Image 2.1 stack
and how to build its API workflow graph, shared by the AI drama provider and
the unified workbench so both always agree on the same files and nodes.
"""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

#: Same threshold the drama provider has always used to skip placeholder files.
MIN_WEIGHT_BYTES = 16 * 1024 * 1024
WEIGHT_SUFFIXES = frozenset({".safetensors", ".ckpt", ".pt", ".pth", ".gguf", ".bin"})

QWEN_UNET_FOLDERS: tuple[str, ...] = ("diffusion_models", "unet")
QWEN_CLIP_FOLDERS: tuple[str, ...] = ("text_encoders", "clip")
QWEN_VAE_FOLDERS: tuple[str, ...] = ("vae",)

QWEN_UNET_PREFER: tuple[tuple[str, int], ...] = (
    ("image", 10),
    ("2.1", 8),
    ("2_1", 8),
    ("convrot", 2),
    ("int8", 2),
)
QWEN_UNET_EXCLUDE: tuple[str, ...] = ("edit", "minimax", "seedvr", "trellis", "relay", "wan", "ltx", "h3")

QWEN_CLIP_PREFER: tuple[tuple[str, int], ...] = (
    ("qwen3vl_8b", 20),
    ("qwen3.5_9b", 8),
    ("qwen_2.5_vl", 4),
    ("int8", 2),
    ("fp8", 1),
)
QWEN_CLIP_EXCLUDE: tuple[str, ...] = ("minimax", "edit", "pe_i2i", "32b", "h3")

QWEN_VAE_PREFER: tuple[tuple[str, int], ...] = (("image", 10), ("2.1", 8), ("2_1", 8))
QWEN_VAE_EXCLUDE: tuple[str, ...] = ("seedvr", "minimax", "trellis", "relay", "h3")

QWEN_STACK_DEFAULTS: dict[str, Any] = {
    "width": 1024,
    "height": 1024,
    "steps": 30,
    "cfg": 1.0,
    "sampler": "euler",
    "scheduler": "simple",
}


def local_weight_files(models_dir: Path, folders: Sequence[str]) -> list[str]:
    """Relative names of substantial weight files in ComfyUI model subfolders."""

    found: list[str] = []
    base_dir = Path(models_dir)
    for folder in folders:
        base = base_dir / folder
        if not base.is_dir():
            continue
        try:
            for path in base.rglob("*"):
                if not path.is_file() or path.suffix.lower() not in WEIGHT_SUFFIXES:
                    continue
                if path.name.lower().startswith("put_"):
                    continue
                with contextlib.suppress(OSError):
                    if path.stat().st_size < MIN_WEIGHT_BYTES:
                        continue
                    found.append(path.relative_to(base).as_posix())
        except OSError:
            continue
    return sorted(set(found))


def _pick_weight(
    candidates: Sequence[str],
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


def pick_qwen_image_weights(unets: Sequence[str], clips: Sequence[str], vaes: Sequence[str]) -> dict[str, str] | None:
    """Pick the Qwen-Image 2.1 diffusion/clip/vae weights from file lists."""

    unet = _pick_weight(unets, ("qwen",), QWEN_UNET_PREFER, QWEN_UNET_EXCLUDE)
    clip = _pick_weight(clips, ("qwen",), QWEN_CLIP_PREFER, QWEN_CLIP_EXCLUDE)
    vae = _pick_weight(vaes, ("qwen",), QWEN_VAE_PREFER, QWEN_VAE_EXCLUDE)
    if not (unet and clip and vae):
        return None
    return {"unet": unet, "clip": clip, "vae": vae}


def inspect_qwen_image_stack(models_dir: Path) -> dict[str, Any]:
    """Inspect a ComfyUI ``models`` directory for the Qwen-Image 2.1 stack.

    Returns the picked files (``None`` for missing parts), ``ready`` and a
    human-readable ``missing`` list keys (``unet`` / ``clip`` / ``vae``) so
    callers can explain exactly what has to be added.
    """

    unets = local_weight_files(models_dir, QWEN_UNET_FOLDERS)
    clips = local_weight_files(models_dir, QWEN_CLIP_FOLDERS)
    vaes = local_weight_files(models_dir, QWEN_VAE_FOLDERS)
    unet = _pick_weight(unets, ("qwen",), QWEN_UNET_PREFER, QWEN_UNET_EXCLUDE)
    clip = _pick_weight(clips, ("qwen",), QWEN_CLIP_PREFER, QWEN_CLIP_EXCLUDE)
    vae = _pick_weight(vaes, ("qwen",), QWEN_VAE_PREFER, QWEN_VAE_EXCLUDE)
    missing: list[str] = []
    if not unet:
        missing.append("unet")
    if not clip:
        missing.append("clip")
    if not vae:
        missing.append("vae")
    return {
        "unet": unet,
        "clip": clip,
        "vae": vae,
        "ready": bool(unet and clip and vae),
        "missing": missing,
        "unets": unets,
        "clips": clips,
        "vaes": vaes,
    }


def find_qwen_image_stack(models_dir: Path | None) -> dict[str, str] | None:
    """Return ``{"unet", "clip", "vae"}`` when a runnable Qwen stack exists."""

    if models_dir is None:
        return None
    info = inspect_qwen_image_stack(models_dir)
    if not info["ready"]:
        return None
    return {"unet": str(info["unet"]), "clip": str(info["clip"]), "vae": str(info["vae"])}


def build_qwen_image_graph(
    unet: str,
    clip: str,
    vae: str,
    *,
    prompt: Any = "",
    negative_prompt: Any = "",
    width: Any = 1024,
    height: Any = 1024,
    steps: Any = 30,
    cfg: Any = 1.0,
    seed: Any = 0,
    sampler: Any = "euler",
    scheduler: Any = "simple",
    filename_prefix: str = "LocalAIHub",
) -> dict[str, Any]:
    """Build the ComfyUI API graph for Qwen-Image 2.1 text-to-image.

    Values may be concrete numbers/strings (workbench) or ``{{token}}``
    placeholders (drama workflow pack template).
    """

    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip, "type": "qwen_image"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": vae}},
        "4": {"class_type": "ModelSamplingAuraFlow", "inputs": {"shift": 3.1, "model": ["1", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": negative_prompt, "clip": ["2", 0]}},
        "7": {
            "class_type": "EmptySD3LatentImage",
            "inputs": {"width": width, "height": height, "batch_size": 1},
        },
        "8": {
            "class_type": "KSampler",
            "inputs": {
                "seed": seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": sampler,
                "scheduler": scheduler,
                "denoise": 1.0,
                "model": ["4", 0],
                "positive": ["5", 0],
                "negative": ["6", 0],
                "latent_image": ["7", 0],
            },
        },
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"filename_prefix": filename_prefix, "images": ["9", 0]}},
    }
