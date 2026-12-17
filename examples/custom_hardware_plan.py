"""Custom hardware planning: hand-build hardware snapshots and export a tier plan.

This example demonstrates two custom machines:
  * ``laptop_8gb_16gb``  — 8GB VRAM / 16GB RAM laptop (the reference calibration)
  * ``desktop_16gb_32gb`` — 16GB VRAM / 32GB RAM desktop

The full four-tier plan for both machines is written to
``examples/output/plan.generated.json`` (gitignored; CI uploads it as an
artifact). Everything stays offline.

Run:

    set PYTHONPATH=src
    python examples/custom_hardware_plan.py
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from local_ai_hub.catalog import ModelCatalog
from local_ai_hub.config import package_root
from local_ai_hub.tiers import build_all_tiers, load_tiers

OUTPUT_FILE = Path(__file__).parent / "output" / "plan.generated.json"


def laptop_8gb_16gb() -> dict:
    return {
        "hostname": "laptop-8gb",
        "os": "Windows",
        "os_version": "11",
        "architecture": "AMD64",
        "cpu": {"model": "Intel Core i7-13700HX", "physical_cores": 16, "logical_cores": 24},
        "memory": {"total_gb": 15.72, "available_gb": 9.0, "used_percent": 42.7},
        "gpus": [
            {
                "index": 0,
                "name": "NVIDIA GeForce RTX 5060 Laptop GPU",
                "vendor": "nvidia",
                "vram_total_gb": 8.0,
                "vram_free_gb": 6.5,
                "source": "nvidia-smi",
            }
        ],
        "disks": [{"mount": "E:\\", "total_gb": 500.0, "free_gb": 83.0, "used_percent": 83.4}],
        "data_disk": {"mount": "E:\\", "total_gb": 500.0, "free_gb": 83.0, "used_percent": 83.4},
        "accelerator": {
            "has_cuda": True,
            "backend": "cuda",
            "vram_total_gb": 8.0,
            "vram_free_gb": 6.5,
            "primary_gpu": "NVIDIA GeForce RTX 5060 Laptop GPU",
        },
        "profile": {
            "vram_gb": 8.0,
            "ram_gb": 15.7,
            "label": "8GB 主流级",
            "summary": "RTX 5060 Laptop · 8.0 GB 显存 · 15.7 GB 内存",
        },
    }


def desktop_16gb_32gb() -> dict:
    return {
        "hostname": "desktop-16gb",
        "os": "Windows",
        "os_version": "11",
        "architecture": "AMD64",
        "cpu": {"model": "Intel Core i7-14700K", "physical_cores": 20, "logical_cores": 28},
        "memory": {"total_gb": 32.0, "available_gb": 22.0, "used_percent": 31.3},
        "gpus": [
            {
                "index": 0,
                "name": "NVIDIA GeForce RTX 4080 SUPER",
                "vendor": "nvidia",
                "vram_total_gb": 16.0,
                "vram_free_gb": 14.0,
                "source": "nvidia-smi",
            }
        ],
        "disks": [{"mount": "D:\\", "total_gb": 1000.0, "free_gb": 420.0, "used_percent": 58.0}],
        "data_disk": {"mount": "D:\\", "total_gb": 1000.0, "free_gb": 420.0, "used_percent": 58.0},
        "accelerator": {
            "has_cuda": True,
            "backend": "cuda",
            "vram_total_gb": 16.0,
            "vram_free_gb": 14.0,
            "primary_gpu": "NVIDIA GeForce RTX 4080 SUPER",
        },
        "profile": {
            "vram_gb": 16.0,
            "ram_gb": 32.0,
            "label": "16GB 高端级",
            "summary": "RTX 4080 SUPER · 16.0 GB 显存 · 32.0 GB 内存",
        },
    }


def main() -> None:
    data_dir = package_root() / "data"
    catalog = ModelCatalog(data_dir / "model_catalog.json")
    tiers_data = load_tiers(data_dir / "tiers.json")

    machines = {
        "laptop_8gb_16gb": laptop_8gb_16gb(),
        "desktop_16gb_32gb": desktop_16gb_32gb(),
    }

    output: dict = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "catalog_version": catalog.version,
        "catalog_updated_at": catalog.updated_at,
        "machines": {},
    }

    for key, hardware in machines.items():
        plan = build_all_tiers(tiers_data, hardware, catalog)
        output["machines"][key] = {
            "hardware_profile": plan["hardware_profile"],
            "tiers": plan["tiers"],
        }
        for tier in plan["tiers"]:
            summary = tier["summary"]
            print(
                f"{key:18s} {tier['tier']['name']:4s} "
                f"覆盖 {summary['covered_categories']}/{summary['category_count']} 类 · "
                f"合计 {summary['total_model_size_gb']} GB · 流式 {'是' if summary['has_disk_streaming'] else '否'}"
            )

    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_FILE.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n已导出：{OUTPUT_FILE}")


if __name__ == "__main__":
    main()
