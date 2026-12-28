"""v0.21.0 simulated-hardware UI screenshots.

The real machine only has an 8GB RTX 5060 Laptop, so this walk injects
representative hardware profiles into both the core service and lifecycle
container (using a temporary copy of the real data dir) to verify what users
with 8GB / 24GB / 48GB / 96GB / integrated GPUs actually see.  No real data or
model directory is modified.

Usage:
  .venv\\Scripts\\python.exe scripts\\ui_walk_v0210_hardware.py --profile rtx4090 \\
      --mode complex --pages dashboard,tiers,performance --out docs/audit-v0.21.0/screenshots
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

from PySide6.QtWidgets import QApplication  # noqa: E402

import local_ai_hub.service as service_mod  # noqa: E402
from local_ai_hub.config import AppPaths  # noqa: E402
from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402
from local_ai_hub.gpu_catalog import enrich_gpu  # noqa: E402
from local_ai_hub.lifecycle.core.hardware import HardwareSnapshot  # noqa: E402
from local_ai_hub.lifecycle.services.settings_service import SettingsService  # noqa: E402
from local_ai_hub.lifecycle_bridge import build_lifecycle_container  # noqa: E402
from local_ai_hub.personalized import build_personal_recommendation, onboarding_tier_from_advice  # noqa: E402
from local_ai_hub.service import HubService  # noqa: E402

PROFILES: dict[str, dict[str, Any]] = {
    "rtx5060": {
        "gpu": "NVIDIA GeForce RTX 5060 Laptop GPU",
        "vendor": "nvidia",
        "vram": 8.0,
        "vram_free": 5.3,
        "ram": 15.7,
        "cpu": "13th Gen Intel(R) Core(TM) i7-13700HX",
        "cores": 16,
        "threads": 24,
        "disk": 242.0,
    },
    "rtx4090": {
        "gpu": "NVIDIA GeForce RTX 4090",
        "vendor": "nvidia",
        "vram": 24.0,
        "vram_free": 21.0,
        "ram": 64.0,
        "cpu": "AMD Ryzen 9 7950X 16-Core",
        "cores": 16,
        "threads": 32,
        "disk": 620.0,
    },
    "rtx6000ada": {
        "gpu": "NVIDIA RTX 6000 Ada Generation",
        "vendor": "nvidia",
        "vram": 48.0,
        "vram_free": 44.0,
        "ram": 128.0,
        "cpu": "AMD Ryzen Threadripper PRO 5965WX",
        "cores": 24,
        "threads": 48,
        "disk": 1200.0,
    },
    "rtxpro6000": {
        "gpu": "NVIDIA RTX PRO 6000 Blackwell",
        "vendor": "nvidia",
        "vram": 96.0,
        "vram_free": 90.0,
        "ram": 256.0,
        "cpu": "AMD Ryzen Threadripper PRO 7995WX",
        "cores": 64,
        "threads": 128,
        "disk": 2000.0,
    },
    "irisxe": {
        "gpu": "Intel(R) Iris(R) Xe Graphics",
        "vendor": "intel",
        "vram": None,
        "vram_free": None,
        "ram": 16.0,
        "cpu": "11th Gen Intel(R) Core(TM) i5-1135G7",
        "cores": 4,
        "threads": 8,
        "disk": 180.0,
        "integrated": True,
    },
}


def simulated_hardware(profile: str) -> dict[str, Any]:
    spec = PROFILES[profile]
    vendor = str(spec["vendor"])
    vram = spec["vram"]
    vram_free = spec["vram_free"]
    integrated = bool(spec.get("integrated"))
    gpu = enrich_gpu(
        {
            "index": 0,
            "name": spec["gpu"],
            "vendor": vendor,
            "vram_total_gb": vram,
            "vram_free_gb": vram_free,
            "vram_used_gb": (round(float(vram) - float(vram_free), 1) if vram and vram_free else None),
            "integrated": integrated,
            "source": "simulated-ui-walk",
        },
        platform_name="Windows",
    )
    has_cuda = vendor == "nvidia" and not integrated
    accelerator = {
        "has_cuda": has_cuda,
        "cuda_supported": has_cuda,
        "backend": "cuda" if has_cuda else "cpu",
        "backends": ["cuda"] if has_cuda else ["cpu"],
        "primary_gpu": spec["gpu"],
        "vendor": vendor,
        "vram_total_gb": vram,
        "vram_free_gb": vram_free,
        "gpu_id": gpu.get("model_id"),
        "gpu_model": gpu.get("model_name"),
        "architecture": gpu.get("architecture"),
        "gpu_type": gpu.get("gpu_type"),
        "catalog_backend": gpu.get("catalog_backend"),
        "backend_label": "CUDA" if has_cuda else ("CPU 兜底（核显共享内存）" if integrated else "CPU 兜底"),
    }
    disk = {"mount": "F:\\", "total_gb": 1000.0, "free_gb": float(spec["disk"]), "used_percent": 50.0}
    hw: dict[str, Any] = {
        "captured_at": "2026-12-25T10:00:00+00:00",
        "hostname": f"sim-{profile}",
        "os": "Windows",
        "os_version": "11",
        "architecture": "AMD64",
        "python_version": "3.13.16",
        "cpu": {"model": spec["cpu"], "physical_cores": spec["cores"], "logical_cores": spec["threads"]},
        "memory": {
            "total_gb": float(spec["ram"]),
            "available_gb": round(float(spec["ram"]) * 0.68, 2),
            "used_percent": 32.0,
        },
        "gpus": [gpu],
        "disks": [disk, {"mount": "C:\\", "total_gb": 500.0, "free_gb": 120.0, "used_percent": 76.0}],
        "data_disk": disk,
        "accelerator": accelerator,
    }
    advice = build_personal_recommendation(hw)
    mapped = onboarding_tier_from_advice(advice)
    hw["profile"] = {
        "vram_gb": vram or 0.0,
        "ram_gb": float(spec["ram"]),
        "label": advice["tier"]["label"],
        "summary": advice["detected_line"],
        "detected_line": advice["detected_line"],
        "gpu_name": spec["gpu"],
        "gpu_model": gpu.get("model_name"),
        "architecture": gpu.get("architecture"),
        "gpu_type": gpu.get("gpu_type"),
        "backend": accelerator["backend"],
        "catalog_backend": gpu.get("catalog_backend"),
        "backend_label": accelerator["backend_label"],
    }
    hw["personalized"] = advice
    hw["_lifecycle_tier"] = mapped["id"]
    hw["_lifecycle_tier_label"] = mapped["name"]
    return hw


class StubHardwareDetector:
    """Return one fixed HardwareSnapshot so lifecycle pages show simulated hardware."""

    def __init__(self, snapshot: HardwareSnapshot):
        self._snapshot = snapshot

    def detect(self, refresh: bool = False) -> HardwareSnapshot:
        return self._snapshot


def build_lifecycle_snapshot(hw: dict[str, Any]) -> HardwareSnapshot:
    snapshot_dict = {
        "captured_at": hw["captured_at"],
        "hostname": hw["hostname"],
        "os_name": hw["os"],
        "os_version": hw["os_version"],
        "architecture": hw["architecture"],
        "python_version": hw["python_version"],
        "cpu": hw["cpu"],
        "memory": hw["memory"],
        "gpus": hw["gpus"],
        "disks": hw["disks"],
        "accelerator": hw["accelerator"],
        "tier": hw["_lifecycle_tier"],
        "tier_label": hw["_lifecycle_tier_label"],
        "summary": hw["profile"]["detected_line"],
        "max_model_params_b_q4": 0.0,
        "recommendations_hint": [],
        "detected_line": hw["profile"]["detected_line"],
        "personalized": hw["personalized"],
    }
    return HardwareSnapshot.from_dict(snapshot_dict)


def pump(app: QApplication, seconds: float = 0.6) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--profile", choices=sorted(PROFILES), required=True)
    parser.add_argument("--mode", choices=["simple", "complex"], default="complex")
    parser.add_argument("--theme", choices=["dark", "light", "both"], default="dark")
    parser.add_argument("--size", default="1440x900")
    parser.add_argument("--pages", default="dashboard,tiers,performance")
    parser.add_argument("--data-source", default="")
    parser.add_argument("--prefix", default="")
    parser.add_argument("--settle", type=float, default=2.5)
    args = parser.parse_args()

    width, height = (int(v) for v in args.size.lower().split("x"))
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    src_data = Path(args.data_source) if args.data_source else Path(os.environ["LOCALAPPDATA"]) / "LocalAIHub" / "data"
    tmp = Path(tempfile.mkdtemp(prefix="lah_ui_sim_"))
    data_dir = tmp / "data"
    if src_data.exists():
        shutil.copytree(src_data, data_dir, ignore=shutil.ignore_patterns("*.db-wal", "*.db-shm", "updates"))
    else:
        data_dir.mkdir(parents=True, exist_ok=True)
    paths = AppPaths.resolve(data_dir=data_dir)
    settings = SettingsService(paths.data_dir / "lifecycle" / "settings.json")
    settings.set_mode(args.mode)

    hw = simulated_hardware(args.profile)
    service_mod.detect_hardware = lambda: copy.deepcopy(hw)
    service_mod.disk_usage_for_path = lambda path, disks=None: copy.deepcopy(hw["data_disk"])
    service_mod.detect_environment = lambda gpu=None, overrides=None: {
        "accelerator": gpu or hw["accelerator"],
        "tools": [],
        "ready_count": 0,
    }

    def _sim_live() -> dict[str, Any]:
        gpu = copy.deepcopy(hw["gpus"][0])
        gpu["vram_utilization_percent"] = (
            round(
                (1 - float(hw["accelerator"]["vram_free_gb"] or 0) / float(hw["accelerator"]["vram_total_gb"] or 1))
                * 100,
                1,
            )
            if hw["accelerator"].get("vram_total_gb")
            else 0.0
        )
        return {
            "captured_at": hw["captured_at"],
            "memory": copy.deepcopy(hw["memory"]),
            "gpu": gpu,
            "gpus": [gpu],
        }

    service_mod.sample_live_metrics = _sim_live

    existing = QApplication.instance()
    app = existing if isinstance(existing, QApplication) else QApplication(sys.argv[:1])
    svc = HubService(paths=paths)
    lifecycle = build_lifecycle_container(paths, hub=svc)
    lifecycle.hardware = StubHardwareDetector(build_lifecycle_snapshot(hw))
    # Keep lifecycle settings aligned with the requested UI mode.
    with contextlib.suppress(Exception):  # settings schema differs across modes
        lifecycle.settings.set_mode(args.mode)
    win = MainWindow(svc, lifecycle=lifecycle)
    win.set_theme("dark", persist=False)
    win.resize(width, height)
    win.show()
    pump(app, 0.8)

    pages = [p.strip() for p in args.pages.split(",") if p.strip()]
    themes = ["dark", "light"] if args.theme == "both" else [args.theme]
    for theme in themes:
        win.set_theme(theme, persist=False)
        pump(app, 0.2)
        for page in pages:
            win.navigate(page)
            pump(app, args.settle)
            pump(app, 0.6)
            label = args.prefix or f"hw_{args.profile}_{args.mode}"
            target = out_dir / f"{label}_{page}_{args.size}_{theme}.png"
            win.grab().save(str(target))
            print("SHOT", target)
    win.close()
    pump(app, 0.3)
    with contextlib.suppress(Exception):  # best-effort cleanup
        lifecycle.close()
    shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
