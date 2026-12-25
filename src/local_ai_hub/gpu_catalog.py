"""Database-driven GPU identification and hardware summary helpers.

The actual VRAM reading always comes from the probe (``nvidia-smi`` / OS), not
from the catalog.  The catalog only adds model identity, architecture, backend
and form factor so recommendations can be tailored to the real machine.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

GPU_CATALOG_PATH = Path(__file__).with_name("data") / "gpu_catalog.json"

_VENDOR_LABELS = {
    "nvidia": "NVIDIA",
    "amd": "AMD",
    "intel": "Intel",
    "apple": "Apple",
    "other": "其他",
}

_STRIP_TOKENS = {
    "NVIDIA",
    "GEFORCE",
    "AMD",
    "INTEL",
    "APPLE",
    "LAPTOP",
    "NOTEBOOK",
    "MOBILE",
    "GPU",
    "GENERATION",
    "EDITION",
    "MAX-Q",
    "MAX-P",
}

_INTEGRATED_RE = re.compile(
    r"uhd\s*graphics|hd\s*graphics|iris\s*(?:xe|plus|pro)?\s*graphics|iris\s*xe|"
    r"intel\(r\)\s*(?:uhd|hd|iris)|intel\s+(?:uhd|hd|iris)|"
    r"radeon(?:\(tm\))?\s*(?:graphics|vega)|vega\s*\d+\s*graphics|"
    r"ryzen\s+\d+\s+.*\b(?:radeon|vega)\b|"
    r"arc\s*(?:graphics|1[34]0[vt])|intel.*arc\s*(?:graphics|1[34]0[vt])|"
    r"mali|adreno|videocore|qualcomm\s+adreno|microsoft\s+basic\s+display",
    re.IGNORECASE,
)

_LAPTOP_RE = re.compile(r"\b(laptop|notebook|mobile|max-q|max-p)\b", re.IGNORECASE)


def _vendor_from_name(raw: str) -> str:
    low = (raw or "").lower()
    if "nvidia" in low or "geforce" in low or re.search(r"\b(rtx|gtx|quadro|tesla)\b", low):
        return "nvidia"
    if "amd" in low or "radeon" in low or "ryzen" in low:
        return "amd"
    if "intel" in low or re.search(r"\b(iris|uhd|arc)\b", low):
        return "intel"
    if "apple" in low or re.search(r"\bm[1-4]\b", low):
        return "apple"
    return "other"


def normalize_gpu_name(name: str) -> str:
    """Uppercase and strip vendor/form-factor noise for stable matching."""

    text = str(name or "").upper()
    text = text.replace("(R)", " ").replace("(TM)", " ").replace("®", " ").replace("™", " ")
    text = re.sub(r"[^A-Z0-9.\-]+", " ", text)
    text = text.replace("-", " ")
    tokens = [tok for tok in text.split() if tok and tok not in _STRIP_TOKENS]
    return " ".join(tokens)


def is_integrated_gpu_name(name: str) -> bool:
    low = str(name or "").lower()
    if "apple" in low:
        return False
    return bool(_INTEGRATED_RE.search(low))


@lru_cache(maxsize=8)
def _load_catalog_cached(path_str: str) -> dict[str, Any]:
    path = Path(path_str)
    if not path.is_file():
        return {"schema_version": 1, "gpu_count": 0, "gpus": []}
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        return {"schema_version": 1, "gpu_count": 0, "gpus": []}
    return data


def load_gpu_catalog(path: Path | str | None = None) -> dict[str, Any]:
    return _load_catalog_cached(str(Path(path) if path is not None else GPU_CATALOG_PATH))


@lru_cache(maxsize=8)
def _compiled_entries(path_str: str) -> tuple[tuple[dict[str, Any], tuple[re.Pattern[str], ...]], ...]:
    catalog = _load_catalog_cached(path_str)
    result: list[tuple[dict[str, Any], tuple[re.Pattern[str], ...]]] = []
    for item in catalog.get("gpus") or []:
        if not isinstance(item, dict):
            continue
        patterns: list[re.Pattern[str]] = []
        for raw in item.get("patterns") or []:
            try:
                patterns.append(re.compile(str(raw), re.IGNORECASE))
            except re.error:
                continue
        if patterns:
            result.append((item, tuple(patterns)))
    return tuple(result)


def catalog_stats(path: Path | str | None = None) -> dict[str, Any]:
    path_obj = Path(path) if path is not None else GPU_CATALOG_PATH
    catalog = load_gpu_catalog(path_obj)
    gpus = [g for g in (catalog.get("gpus") or []) if isinstance(g, dict)]
    vendors: dict[str, int] = {}
    types: dict[str, int] = {}
    for gpu in gpus:
        vendors[str(gpu.get("vendor") or "other")] = vendors.get(str(gpu.get("vendor") or "other"), 0) + 1
        types[str(gpu.get("type") or "unknown")] = types.get(str(gpu.get("type") or "unknown"), 0) + 1
    return {
        "version": catalog.get("updated_at") or "",
        "schema_version": int(catalog.get("schema_version") or 1),
        "count": len(gpus),
        "vendors": vendors,
        "types": types,
        "path": str(path_obj),
    }


def _fallback(
    raw_name: str,
    vendor: str,
    vram_total_gb: float | None,
    *,
    integrated: bool,
    unified: bool,
    platform_name: str | None,
) -> dict[str, Any]:
    label = _VENDOR_LABELS.get(vendor, "其他")
    if unified or vendor == "apple":
        return {
            "matched": False,
            "fallback": True,
            "id": "apple-unknown",
            "vendor": "apple",
            "name": "Apple Silicon（型号未收录）",
            "model_name": "Apple Silicon（型号未收录）",
            "architecture": "Apple Silicon",
            "backend": "mps",
            "type": "unified",
            "typical_vram_gb": None,
            "vram_variants_gb": [],
            "notes": "Apple 统一内存 GPU：按系统总内存的约 70% 估算可用预算，具体以实际内存为准",
            "match_quality": "fallback",
            "matched_pattern": "",
        }
    if integrated:
        return {
            "matched": False,
            "fallback": True,
            "id": f"{vendor}-unknown-integrated",
            "vendor": vendor,
            "name": f"{label} 核显（未知型号）",
            "model_name": f"{label} 核显（未知型号）",
            "architecture": "Unknown iGPU",
            "backend": "cpu",
            "type": "integrated",
            "typical_vram_gb": None,
            "vram_variants_gb": [],
            "notes": "核显共享系统内存，不作为独立显存；默认按 CPU 兜底给安全建议",
            "match_quality": "fallback",
            "matched_pattern": "",
        }
    if vendor == "nvidia":
        return {
            "matched": False,
            "fallback": True,
            "id": "nvidia-unknown",
            "vendor": "nvidia",
            "name": "NVIDIA 未知型号",
            "model_name": "NVIDIA 未知型号",
            "architecture": "NVIDIA CUDA（型号未收录）",
            "backend": "cuda",
            "type": "desktop",
            "typical_vram_gb": float(vram_total_gb) if vram_total_gb else None,
            "vram_variants_gb": [float(vram_total_gb)] if vram_total_gb else [],
            "notes": "未收录的 NVIDIA 型号：按实际显存安全回退，建议以 nvidia-smi 读数为准",
            "match_quality": "fallback",
            "matched_pattern": "",
        }
    if vendor == "amd":
        return {
            "matched": False,
            "fallback": True,
            "id": "amd-unknown",
            "vendor": "amd",
            "name": "AMD Radeon 未知型号",
            "model_name": "AMD Radeon 未知型号",
            "architecture": "AMD RDNA/GCN（型号未收录）",
            "backend": "rocm",
            "type": "desktop",
            "typical_vram_gb": float(vram_total_gb) if vram_total_gb else None,
            "vram_variants_gb": [float(vram_total_gb)] if vram_total_gb else [],
            "notes": "未收录的 AMD 独显：按实际显存回退；ROCm 可用性取决于系统/PyTorch 版本，Windows 走降级/CPU 兜底",
            "match_quality": "fallback",
            "matched_pattern": "",
        }
    if vendor == "intel":
        return {
            "matched": False,
            "fallback": True,
            "id": "intel-unknown",
            "vendor": "intel",
            "name": "Intel 显卡（未知型号）",
            "model_name": "Intel 显卡（未知型号）",
            "architecture": "Intel Xe（型号未收录）",
            "backend": "vulkan",
            "type": "desktop",
            "typical_vram_gb": float(vram_total_gb) if vram_total_gb else None,
            "vram_variants_gb": [float(vram_total_gb)] if vram_total_gb else [],
            "notes": "未收录的 Intel 独显：可尝试 Vulkan/oneAPI，一键部署仍按 CPU 兜底说明",
            "match_quality": "fallback",
            "matched_pattern": "",
        }
    return {
        "matched": False,
        "fallback": True,
        "id": "unknown-gpu",
        "vendor": "other" if vendor not in _VENDOR_LABELS else vendor,
        "name": f"{label} 显卡（未知型号）",
        "model_name": f"{label} 显卡（未知型号）",
        "architecture": "Unknown",
        "backend": "cpu",
        "type": "integrated" if not vram_total_gb else "desktop",
        "typical_vram_gb": float(vram_total_gb) if vram_total_gb else None,
        "vram_variants_gb": [float(vram_total_gb)] if vram_total_gb else [],
        "notes": "未知显卡：按实际显存/内存给出保守建议" + (f"（系统：{platform_name}）" if platform_name else ""),
        "match_quality": "fallback",
        "matched_pattern": "",
    }


def identify_gpu(
    name: str,
    vendor: str | None = None,
    *,
    vram_total_gb: float | None = None,
    integrated: bool | None = None,
    unified_memory: bool | None = None,
    platform_name: str | None = None,
    catalog_path: Path | str | None = None,
) -> dict[str, Any]:
    """Identify a GPU from its reported name and actual VRAM.

    Matching handles vendor prefixes, laptop suffixes, case/space differences,
    Ti/SUPER/D/XT/XTX/GRE suffixes and multiple VRAM variants.  Unknown models
    fall back on vendor + actual VRAM; integrated adapters are never treated as
    discrete GPUs.
    """

    raw = str(name or "").strip()
    vendor_norm = str(vendor or "").strip().lower()
    if vendor_norm in {"", "unknown", "none"} or vendor_norm not in _VENDOR_LABELS:
        vendor_norm = _vendor_from_name(raw)
    norm = normalize_gpu_name(raw)
    name_says_integrated = is_integrated_gpu_name(raw)
    is_laptop = bool(_LAPTOP_RE.search(raw))
    is_integrated = bool(integrated or name_says_integrated)
    if vendor_norm == "apple":
        is_integrated = False
        unified_memory = True
    is_unified = bool(unified_memory or vendor_norm == "apple")

    path_str = str(Path(catalog_path) if catalog_path is not None else GPU_CATALOG_PATH)
    candidates: list[tuple[dict[str, Any], int, str, str]] = []
    for item, patterns in _compiled_entries(path_str):
        if not norm:
            continue
        for pattern in patterns:
            match = pattern.search(norm)
            if not match:
                continue
            priority = int(item.get("priority") or 0)
            # A vendor mismatch is only allowed when the model line itself
            # matches (e.g. an OEM reports "AMD Radeon RX 7900 XTX" under a
            # generic vendor string).
            if item.get("vendor") != vendor_norm:
                priority -= 500
            candidates.append((item, priority, match.group(0), pattern.pattern))
            break

    if not candidates:
        result = _fallback(
            raw,
            vendor_norm,
            vram_total_gb,
            integrated=is_integrated,
            unified=is_unified,
            platform_name=platform_name,
        )
        result["input_name"] = raw
        result["vendor"] = vendor_norm if vendor_norm in _VENDOR_LABELS else "other"
        return result

    def _rank(cand: tuple[dict[str, Any], int, str, str]) -> tuple[int, int, int, float]:
        item, priority, matched, pat = cand
        item_type = str(item.get("type") or "desktop")
        type_pref = 0
        if is_laptop and item_type == "notebook" or not is_laptop and item_type != "notebook":
            type_pref = 2
        elif is_laptop and item_type == "desktop":
            type_pref = 1
        diff = 0.0
        typical = item.get("typical_vram_gb")
        if vram_total_gb and typical:
            diff = -abs(float(typical) - float(vram_total_gb))
        return (priority, len(pat), type_pref, diff)

    item, _priority, matched, pat_text = max(candidates, key=_rank)
    resolved_type = str(item.get("type") or "desktop")
    if resolved_type == "desktop" and is_laptop:
        resolved_type = "notebook"
    if is_integrated:
        resolved_type = "integrated"
    if is_unified:
        resolved_type = "unified"
    backend = str(item.get("backend") or "cpu")
    if resolved_type == "integrated":
        backend = "cpu"
    result = {
        "matched": True,
        "fallback": False,
        "id": str(item.get("id") or ""),
        "vendor": str(item.get("vendor") or vendor_norm),
        "name": str(item.get("name") or raw),
        "model_name": str(item.get("name") or raw),
        "architecture": str(item.get("architecture") or ""),
        "backend": backend,
        "type": resolved_type,
        "typical_vram_gb": item.get("typical_vram_gb"),
        "vram_variants_gb": list(item.get("vram_variants_gb") or []),
        "notes": str(item.get("notes") or ""),
        "match_quality": "exact" if len(pat_text) <= 40 else "family",
        "matched_pattern": matched,
        "input_name": raw,
        "catalog_id": str(item.get("id") or ""),
    }
    return result


def enrich_gpu(gpu: dict[str, Any], *, platform_name: str | None = None) -> dict[str, Any]:
    """Return a copy of ``gpu`` with catalog identity fields attached."""

    out = dict(gpu)
    vram_raw = out.get("vram_total_gb")
    vram_value = float(vram_raw) if vram_raw is not None else None
    ident = identify_gpu(
        str(out.get("name") or ""),
        str(out.get("vendor") or "") or None,
        vram_total_gb=vram_value,
        integrated=out.get("integrated"),
        unified_memory=out.get("unified_memory"),
        platform_name=platform_name,
    )
    out["integrated"] = bool(out.get("integrated") or ident["type"] == "integrated")
    out["unified_memory"] = bool(out.get("unified_memory") or ident["type"] == "unified")
    out["gpu_catalog"] = ident
    out["model_id"] = ident["id"]
    out["model_name"] = ident["model_name"]
    out["architecture"] = ident["architecture"]
    out["gpu_type"] = ident["type"]
    out["catalog_backend"] = ident["backend"]
    out["vram_typical_gb"] = ident.get("typical_vram_gb")
    out["identification"] = "catalog" if ident["matched"] else "vendor_vram_fallback"
    return out


def vendor_label(vendor: str | None) -> str:
    return _VENDOR_LABELS.get(str(vendor or "").lower(), "其他")


def format_vram(total_gb: float | None) -> str:
    if total_gb is None:
        return "共享内存"
    value = float(total_gb)
    if abs(value - round(value)) < 0.05:
        return f"{int(round(value))} GB"
    return f"{value:.1f} GB"
