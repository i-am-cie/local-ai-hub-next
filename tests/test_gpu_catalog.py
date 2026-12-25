"""v0.21.0: mainstream GPU hardware catalog and model identification tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.gpu_catalog import (
    GPU_CATALOG_PATH,
    catalog_stats,
    enrich_gpu,
    format_vram,
    identify_gpu,
    load_gpu_catalog,
    normalize_gpu_name,
    vendor_label,
)


@pytest.fixture(scope="module")
def catalog() -> dict[str, Any]:
    return load_gpu_catalog()


def _all_names(catalog: dict[str, Any]) -> str:
    names: list[str] = []
    for item in catalog.get("gpus") or []:
        names.append(str(item.get("name") or ""))
        names.extend(str(a) for a in item.get("aliases") or [])
    return " | ".join(names)


def test_catalog_schema_and_coverage(catalog: dict[str, Any]) -> None:
    entries = catalog.get("gpus") or []
    stats = catalog_stats()
    assert stats["schema_version"] == 1
    assert stats["count"] == len(entries) >= 240
    assert stats["vendors"]["nvidia"] >= 100
    assert stats["vendors"]["amd"] >= 60
    assert stats["vendors"]["intel"] >= 25
    assert stats["vendors"]["apple"] >= 10
    for gpu_type in ("desktop", "notebook", "workstation", "data_center", "integrated", "unified"):
        assert stats["types"].get(gpu_type, 0) > 0, gpu_type
    required = {
        "id",
        "vendor",
        "name",
        "aliases",
        "patterns",
        "typical_vram_gb",
        "vram_variants_gb",
        "architecture",
        "backend",
        "type",
        "notes",
    }
    ids = set()
    for item in entries:
        assert required <= set(item), item.get("id")
        assert item["vendor"] in {"nvidia", "amd", "intel", "apple"}
        assert item["backend"] in {"cuda", "rocm", "mps", "cpu", "vulkan"}
        assert item["patterns"], item["id"]
        assert item["id"] not in ids
        ids.add(item["id"])
    assert GPU_CATALOG_PATH.is_file()
    assert isinstance(Path(GPU_CATALOG_PATH).read_text(encoding="utf-8"), str)


def test_catalog_covers_mainstream_families(catalog: dict[str, Any]) -> None:
    names = _all_names(catalog)
    for needle in (
        "RTX 5090",
        "RTX 5080",
        "RTX 4090",
        "RTX 4080",
        "RTX 4070 Ti SUPER",
        "RTX 3090",
        "RTX 3080",
        "RTX 3060",
        "RTX 2080 Ti",
        "RTX 2060",
        "GTX 1660 SUPER",
        "GTX 1060",
        "GTX 1080 Ti",
        "RTX 6000 Ada",
        "RTX PRO 6000 Blackwell",
        "RTX A6000",
        "RTX A5000",
        "RTX A4000",
        "RTX A2000",
        "RTX 5880 Ada",
        "L40S",
        "L4",
        "A100",
        "A800",
        "H100",
        "H200",
        "V100",
        "T4",
        "RX 9070 XT",
        "RX 7900 XTX",
        "RX 7800 XT",
        "RX 6800 XT",
        "RX 5700 XT",
        "Radeon PRO W7900",
        "Arc A770",
        "Arc B580",
        "UHD Graphics 630",
        "Iris Xe",
        "Apple M1",
        "Apple M2 Pro",
        "Apple M3 Max",
        "Apple M4",
    ):
        assert needle.lower() in names.lower(), needle


@pytest.mark.parametrize(
    ("name", "vendor", "vram", "expected"),
    [
        (
            "NVIDIA GeForce RTX 5060 Laptop GPU",
            "nvidia",
            8,
            {"id": "nvidia-rtx-5060-notebook", "architecture": "Blackwell", "backend": "cuda", "type": "notebook"},
        ),
        (
            "NVIDIA GeForce RTX 5090",
            "nvidia",
            32,
            {"id": "nvidia-rtx-5090", "architecture": "Blackwell", "backend": "cuda", "type": "desktop"},
        ),
        (
            "NVIDIA GeForce RTX 5090 D",
            "nvidia",
            32,
            {"id": "nvidia-rtx-5090-d", "architecture": "Blackwell", "type": "desktop"},
        ),
        (
            "NVIDIA GeForce RTX 4070 Ti SUPER",
            "nvidia",
            16,
            {"id": "nvidia-rtx-4070-ti-super", "architecture": "Ada Lovelace", "type": "desktop"},
        ),
        (
            "NVIDIA GeForce RTX 4070 Ti",
            "nvidia",
            12,
            {"id": "nvidia-rtx-4070-ti", "architecture": "Ada Lovelace", "type": "desktop"},
        ),
        (
            "NVIDIA GeForce RTX 4090",
            "nvidia",
            24,
            {"id": "nvidia-rtx-4090", "architecture": "Ada Lovelace", "backend": "cuda"},
        ),
        (
            "NVIDIA GeForce RTX 3090",
            "nvidia",
            24,
            {"id": "nvidia-rtx-3090", "architecture": "Ampere"},
        ),
        (
            "NVIDIA GeForce RTX 2080 Ti",
            "nvidia",
            11,
            {"id": "nvidia-rtx-2080-ti", "architecture": "Turing"},
        ),
        (
            "NVIDIA GeForce GTX 1660 SUPER",
            "nvidia",
            6,
            {"id": "nvidia-gtx-1660-super", "architecture": "Turing"},
        ),
        (
            "NVIDIA GeForce GTX 1060",
            "nvidia",
            6,
            {"id": "nvidia-gtx-1060-6gb", "architecture": "Pascal"},
        ),
        (
            "NVIDIA GeForce GTX 1060",
            "nvidia",
            3,
            {"id": "nvidia-gtx-1060-3gb", "architecture": "Pascal"},
        ),
        (
            "nvidia geforce rtx 3060 laptop gpu",
            "nvidia",
            6,
            {"id": "nvidia-rtx-3060-notebook", "type": "notebook", "architecture": "Ampere"},
        ),
        (
            "NVIDIA RTX 6000 Ada Generation",
            "nvidia",
            48,
            {"id": "nvidia-rtx-6000-ada", "architecture": "Ada Lovelace", "type": "workstation"},
        ),
        (
            "NVIDIA RTX PRO 6000 Blackwell",
            "nvidia",
            96,
            {"id": "nvidia-rtx-6000-blackwell", "architecture": "Blackwell", "type": "workstation"},
        ),
        (
            "NVIDIA RTX A6000",
            "nvidia",
            48,
            {"id": "nvidia-rtx-a6000", "architecture": "Ampere", "type": "workstation"},
        ),
        (
            "NVIDIA RTX A5000",
            "nvidia",
            24,
            {"id": "nvidia-rtx-a5000", "type": "workstation"},
        ),
        (
            "NVIDIA L40S",
            "nvidia",
            48,
            {"id": "nvidia-l40s", "type": "data_center"},
        ),
        (
            "NVIDIA A100-SXM4-80GB",
            "nvidia",
            80,
            {"id": "nvidia-a100-80", "type": "data_center", "vram": 80.0},
        ),
        (
            "NVIDIA H100 80GB HBM3",
            "nvidia",
            80,
            {"type": "data_center", "backend": "cuda"},
        ),
        (
            "NVIDIA H200",
            "nvidia",
            141,
            {"id": "nvidia-h200-141", "type": "data_center", "vram": 141.0},
        ),
        (
            "AMD Radeon RX 7900 XTX",
            "amd",
            24,
            {"id": "amd-rx-7900-xtx", "backend": "rocm", "type": "desktop", "architecture": "RDNA 3"},
        ),
        (
            "AMD Radeon RX 9070 XT",
            "amd",
            16,
            {"id": "amd-rx-9070-xt", "backend": "rocm", "type": "desktop", "architecture": "RDNA 4"},
        ),
        (
            "AMD Radeon PRO W7900",
            "amd",
            48,
            {"id": "amd-radeon-pro-w7900", "backend": "rocm", "type": "workstation"},
        ),
        (
            "AMD Radeon(TM) Graphics",
            "amd",
            None,
            {"backend": "cpu", "type": "integrated", "vram": None},
        ),
        (
            "Intel(R) Arc(TM) A770 Graphics",
            "intel",
            16,
            {"id": "intel-arc-a770-16gb", "backend": "vulkan", "type": "desktop"},
        ),
        (
            "Intel(R) Arc(TM) B580 Graphics",
            "intel",
            12,
            {"id": "intel-arc-b580", "backend": "vulkan", "type": "desktop"},
        ),
        (
            "Intel(R) UHD Graphics 630",
            "intel",
            None,
            {"backend": "cpu", "type": "integrated", "vram": None},
        ),
        (
            "Intel(R) Iris(R) Xe Graphics",
            "intel",
            None,
            {"backend": "cpu", "type": "integrated", "vram": None},
        ),
        (
            "Apple M2 Pro",
            "apple",
            None,
            {"id": "apple-m2-pro", "backend": "mps", "type": "unified", "architecture": "Apple Silicon (M2)"},
        ),
        (
            "Apple M4 Max",
            "apple",
            None,
            {"id": "apple-m4-max", "backend": "mps", "type": "unified"},
        ),
        (
            "NVIDIA GeForce RTX 3050 Laptop GPU",
            "nvidia",
            4,
            {"id": "nvidia-rtx-3050-4gb-notebook", "type": "notebook"},
        ),
        (
            "NVIDIA GeForce RTX 3050 Laptop GPU",
            "nvidia",
            6,
            {"id": "nvidia-rtx-3050-6gb-notebook", "type": "notebook"},
        ),
    ],
)
def test_identify_gpu_cases(name: str, vendor: str, vram: float | None, expected: dict[str, Any]) -> None:
    result = identify_gpu(name, vendor, vram_total_gb=vram)
    assert result["fallback"] is False, result
    assert result["matched"] is True
    for key, value in expected.items():
        actual_key = "typical_vram_gb" if key == "vram" else key
        assert result[actual_key] == value, (name, key, result)


def test_identify_handles_noise_aliases_and_case() -> None:
    noisy = [
        "  NVIDIA   GeForce   RTX   3060   Laptop GPU ",
        "NVIDIA GeForce RTX 3060 Laptop GPU",
        "nvidia geforce rtx 3060 laptop gpu",
        "RTX 3060 Laptop GPU",
    ]
    ids = {identify_gpu(n, "nvidia", vram_total_gb=6)["id"] for n in noisy}
    assert ids == {"nvidia-rtx-3060-notebook"}

    assert normalize_gpu_name("NVIDIA GeForce RTX 4070 Ti SUPER") == "RTX 4070 TI SUPER"
    assert identify_gpu("GeForce RTX 4070 Ti SUPER", "nvidia", vram_total_gb=16)["id"] == "nvidia-rtx-4070-ti-super"
    assert identify_gpu("Radeon RX 7800 XT", "amd", vram_total_gb=16)["id"] == "amd-rx-7800-xt"


def test_integrated_adapters_never_become_discrete() -> None:
    for name, vendor in (
        ("AMD Radeon(TM) Graphics", "amd"),
        ("Intel(R) UHD Graphics 630", "intel"),
        ("Intel(R) Iris(R) Xe Graphics", "intel"),
        ("Intel(R) Arc(TM) Graphics", "intel"),
    ):
        result = identify_gpu(name, vendor)
        assert result["type"] == "integrated", (name, result)
        assert result["backend"] == "cpu"
        assert result["fallback"] is False
    # Intel Arc discrete cards must not be mistaken for integrated graphics.
    for name in ("Intel(R) Arc(TM) A770 Graphics", "Intel(R) Arc(TM) B580 Graphics"):
        result = identify_gpu(name, "intel", vram_total_gb=16)
        assert result["type"] == "desktop", (name, result)
        assert result["backend"] == "vulkan"


def test_unknown_gpu_falls_back_by_vendor_and_actual_vram() -> None:
    nvidia_unknown = identify_gpu("NVIDIA GeForce RTX 9999 Ti", "nvidia", vram_total_gb=8)
    assert nvidia_unknown["fallback"] is True
    assert nvidia_unknown["vendor"] == "nvidia"
    assert nvidia_unknown["backend"] == "cuda"
    assert nvidia_unknown["typical_vram_gb"] == 8.0

    other_unknown = identify_gpu("Mystery Graphics", "other", vram_total_gb=8)
    assert other_unknown["fallback"] is True
    assert other_unknown["vendor"] == "other"
    assert other_unknown["backend"] == "cpu"
    assert other_unknown["typical_vram_gb"] == 8.0

    amd_unknown = identify_gpu("AMD Radeon RX 1234 XT", "amd", vram_total_gb=12)
    assert amd_unknown["fallback"] is True
    assert amd_unknown["vendor"] == "amd"
    assert amd_unknown["backend"] in {"rocm", "vulkan", "cpu"}


def test_apple_unified_memory_and_integrated_empty_vram() -> None:
    apple = identify_gpu("Apple M3 Max", "apple")
    assert apple["type"] == "unified"
    assert apple["backend"] == "mps"
    assert apple["vendor"] == "apple"
    assert "Apple Silicon" in apple["architecture"]
    # Integrated results must not report a fake dedicated VRAM size.
    uhd = identify_gpu("Intel(R) UHD Graphics 630", "intel", vram_total_gb=128)
    assert uhd["type"] == "integrated"
    assert uhd["typical_vram_gb"] is None


def test_enrich_gpu_and_labels() -> None:
    gpu = {
        "name": "NVIDIA GeForce RTX 4070 SUPER",
        "vendor": "nvidia",
        "vram_total_gb": 12.0,
        "vram_free_gb": 11.0,
        "integrated": False,
    }
    enriched = enrich_gpu(gpu)
    assert enriched["model_id"] == "nvidia-rtx-4070-super"
    assert enriched["model_name"] == "NVIDIA GeForce RTX 4070 SUPER"
    assert enriched["gpu_type"] == "desktop"
    assert enriched["catalog_backend"] == "cuda"
    assert enriched["gpu_catalog"]["architecture"] == "Ada Lovelace"
    assert gpu.get("model_name") is None  # input not mutated

    igpu = enrich_gpu({"name": "AMD Radeon(TM) Graphics", "vendor": "amd"})
    assert igpu["integrated"] is True
    assert igpu["gpu_type"] == "integrated"
    assert igpu["catalog_backend"] == "cpu"

    assert vendor_label("nvidia") == "NVIDIA"
    assert vendor_label("") == "其他"
    assert format_vram(8) == "8 GB"
    assert format_vram(15.7) == "15.7 GB"
    assert format_vram(None) == "共享内存"
