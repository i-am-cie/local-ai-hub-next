from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from local_ai_hub.lifecycle.config import AppPaths  # noqa: E402
from local_ai_hub.lifecycle.core.catalog import ModelCatalog  # noqa: E402


@pytest.fixture
def app_paths(tmp_path: Path) -> AppPaths:
    """Isolated writable data dir that still points at the real skills/ and web/."""

    paths = AppPaths.resolve(root=ROOT, data_dir=tmp_path / "data")
    paths.ensure_runtime_dirs()
    return paths


@pytest.fixture(scope="session")
def catalog() -> ModelCatalog:
    return ModelCatalog(ROOT / "src" / "local_ai_hub" / "lifecycle" / "data" / "model_catalog.json")


def make_hardware(
    *,
    vram_gb: float = 8.0,
    vram_free_gb: float | None = None,
    ram_gb: float = 16.0,
    disk_free_gb: float = 200.0,
    has_cuda: bool = True,
    gpu_name: str = "Test GPU",
):
    from local_ai_hub.lifecycle.core.hardware import HardwareSnapshot

    if vram_free_gb is None:
        vram_free_gb = vram_gb * 0.8
    gpus = []
    accelerator = {
        "has_cuda": has_cuda,
        "cuda_version": "12.4" if has_cuda else None,
        "driver_version": "560.00" if has_cuda else None,
        "primary_gpu": gpu_name if has_cuda else "未检测到 AI 加速 GPU",
        "vendor": "nvidia" if has_cuda else None,
        "vram_total_gb": vram_gb if has_cuda else 0.0,
        "vram_free_gb": vram_free_gb if has_cuda else 0.0,
        "vram_utilization_percent": round((1 - vram_free_gb / vram_gb) * 100, 1) if has_cuda and vram_gb else 0.0,
        "backend": "cuda" if has_cuda else "cpu",
    }
    if has_cuda:
        gpus.append(
            {
                "index": 0,
                "name": gpu_name,
                "vendor": "nvidia",
                "vram_total_gb": vram_gb,
                "vram_free_gb": vram_free_gb,
                "vram_used_gb": round(vram_gb - vram_free_gb, 2),
                "driver_version": "560.00",
                "temperature_c": 40.0,
                "utilization_percent": 10.0,
                "source": "test",
                "ai_capable": True,
            }
        )
    return HardwareSnapshot(
        captured_at="2026-01-01T00:00:00+00:00",
        hostname="test-host",
        os_name="Windows",
        os_version="10.0",
        architecture="AMD64",
        python_version="3.13.0",
        cpu={"model": "Test CPU", "physical_cores": 8, "logical_cores": 16, "max_clock_mhz": 5000, "usage_percent": 10.0},
        memory={"total_gb": ram_gb, "available_gb": ram_gb * 0.6, "used_percent": 40.0},
        gpus=gpus,
        disks=[{"mount": "C:\\", "device": "/dev/sda", "fstype": "ntfs", "total_gb": 1000.0, "free_gb": disk_free_gb, "used_percent": 50.0}],
        accelerator=accelerator,
        tier="mainstream" if has_cuda else "cpu-only",
        tier_label="主流级",
        summary="test summary",
        max_model_params_b_q4=10.0,
        recommendations_hint=[],
    )