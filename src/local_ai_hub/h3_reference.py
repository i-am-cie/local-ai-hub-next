"""Real-machine reference data for MiniMax H3 on small-VRAM machines.

Source: ``D:\\桌面\\新建文件夹\\ai漫剧\\ai漫剧产线_环境清单.md`` (2026-12-28实测汇总).
Keep recommendation wording, catalog entries and onboarding local-model sorting
aligned with these measured facts instead of older INT8/SSD-streaming guesses.
"""

from __future__ import annotations

from typing import Any

H3_NVFP4_MODEL_FILE = "minimax_h3_ref2va_nvfp4.safetensors"
H3_NVFP4_MODEL_GB = 11.95
H3_NVFP4_LORA_FILE = "minimax_h3_ref2va_turbo_4step_v1.safetensors"
H3_NVFP4_LORA_GB = 1.82
H3_NVFP4_BUNDLE_GB = 31.6

H3_NVFP4_DISPLAY_NAME = "MiniMax H3 Ref2VA 33B NVFP4"
H3_INT8_DISPLAY_NAME = "MiniMax H3 Ref2VA 33B INT8（旧）"
H3_NVFP4_QUANT = "NVFP4 + turbo LoRA + tela 0.6.1"
H3_NVFP4_RECIPE = (
    "tela 0.6.1 + MiniMax H3 Ref2VA 33B NVFP4（11.95GB）+ turbo LoRA（1.82GB，:1:branch）"
    " + --vram-budget 8gb --spark on"
)
H3_NVFP4_MEASURED_NOTE = (
    "32GB 内存实测零写盘（spill 0MB）：960×544 / 107 帧 / 4 步 / CFG1.0 / er_sde，单镜约 67.4–83.8 秒；页面文件保持开启"
)
H3_RAM16_WARNING = "16GB 内存实测每镜约 6GB 写盘（spill）；升级到 32GB 内存后可降到零写盘"
H3_INT8_LEGACY_NOTE = "旧 INT8 + LoRA 实测 108.8–144.6 秒/镜，每镜写盘 10–17GB；已有 NVFP4 时优先复用 NVFP4"
H3_MIN_VRAM_GB = 8.0
H3_ZERO_SPILL_RAM_GB = 30.0


def normalize_model_text(model: dict[str, Any]) -> str:
    parts = [
        str(model.get(key) or "")
        for key in ("name", "model_id", "uid", "install_path", "path", "relative", "description")
    ]
    return " ".join(parts).lower().replace("_", "-").replace(" ", "-")


def h3_variant(model: dict[str, Any]) -> str | None:
    """Return ``"nvfp4"`` / ``"int8"`` for a MiniMax H3 detected model, else ``None``."""

    if not isinstance(model, dict):
        return None
    hay = normalize_model_text(model)
    if "minimax" not in hay or "h3" not in hay:
        return None
    if "nvfp4" in hay:
        return "nvfp4"
    if "int8" in hay or "pruned" in hay:
        return "int8"
    return None


def h3_local_note(model: dict[str, Any], hardware: dict[str, Any] | None = None) -> str:
    """Measured note / memory warning for a locally detected H3 model."""

    variant = h3_variant(model)
    if variant is None:
        return ""
    hw = hardware if isinstance(hardware, dict) else {}
    try:
        ram = float(hw.get("ram_total_gb") or 0.0)
        vram = float(hw.get("vram_total_gb") or 0.0)
    except (TypeError, ValueError):
        ram, vram = 0.0, 0.0
    if vram and vram < H3_MIN_VRAM_GB:
        return "显存低于 8GB，H3 可能无法运行或严重降速；建议改用 LTX-Video 2B 等更轻模型"
    if ram >= H3_ZERO_SPILL_RAM_GB:
        return H3_NVFP4_MEASURED_NOTE if variant == "nvfp4" else f"{H3_INT8_LEGACY_NOTE}；32GB 内存下 NVFP4 可零写盘"
    if ram > 0:
        if variant == "nvfp4":
            return H3_RAM16_WARNING
        return f"{H3_INT8_LEGACY_NOTE}；{H3_RAM16_WARNING}"
    return H3_RAM16_WARNING if variant == "nvfp4" else H3_INT8_LEGACY_NOTE


def h3_display_name(model: dict[str, Any]) -> str:
    variant = h3_variant(model)
    if variant == "nvfp4":
        return H3_NVFP4_DISPLAY_NAME
    if variant == "int8":
        return H3_INT8_DISPLAY_NAME
    return str(model.get("name") or "")


def supports_h3_nvfp4(
    *, has_cuda: bool, vram_total_gb: float, ram_total_gb: float, ram_free_gb: float | None = None
) -> bool:
    """Generic minimum gate for H3 NVFP4 (full fit comes from evaluate_model).

    H3 is a >=8GB-VRAM CUDA recipe.  Smaller cards are not normal
    recommendations; every >=8GB card is evaluated by the same fit math
    (resident / RAM offload / disk streaming) instead of a single 8GB+32GB
    hardware special case.
    """

    _ = ram_free_gb
    return bool(
        has_cuda
        and float(vram_total_gb or 0.0) >= H3_MIN_VRAM_GB * 0.95
        and float(ram_total_gb or 0.0) >= 16.0
    )


def supports_8gb_h3_nvfp4(*, has_cuda: bool, vram_total_gb: float, ram_total_gb: float) -> bool:
    """Deprecated compatibility alias; use ``supports_h3_nvfp4`` + evaluate_model."""

    return supports_h3_nvfp4(has_cuda=has_cuda, vram_total_gb=vram_total_gb, ram_total_gb=ram_total_gb)


def is_8gb_class_cuda(*, has_cuda: bool, vram_total_gb: float) -> bool:
    """Deprecated compatibility alias for the generic >=8GB CUDA gate."""

    return bool(has_cuda and float(vram_total_gb or 0.0) >= H3_MIN_VRAM_GB * 0.95)
