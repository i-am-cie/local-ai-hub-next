"""Quickstart: load the built-in catalog and print the four-tier summary.

Runs fully offline: no network, no real-machine probing. The hardware snapshot
below is the fixed 8GB / 16GB reference laptop used across the planner.

Run from the repo root:

    set PYTHONPATH=src
    python examples/quickstart.py
"""

from __future__ import annotations

from local_ai_hub.catalog import ModelCatalog
from local_ai_hub.config import package_root
from local_ai_hub.tiers import build_all_tiers, load_tiers

# Fixed reference machine: RTX 5060 Laptop 8GB · 15.72GB RAM · 83GB free data disk.
REFERENCE_HARDWARE: dict = {
    "hostname": "reference-laptop",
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
            "driver_version": "572.83",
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
        "cuda_version": "12.9",
        "primary_gpu": "NVIDIA GeForce RTX 5060 Laptop GPU",
    },
    "profile": {
        "vram_gb": 8.0,
        "ram_gb": 15.7,
        "label": "8GB 级笔记本",
        "summary": "RTX 5060 Laptop · 8.0 GB 显存 · 15.7 GB 内存",
    },
}


def main() -> None:
    data_dir = package_root() / "data"
    catalog = ModelCatalog(data_dir / "model_catalog.json")
    tiers_data = load_tiers(data_dir / "tiers.json")

    plan = build_all_tiers(tiers_data, REFERENCE_HARDWARE, catalog)

    print(f"目录版本 v{plan['catalog_version']}（{plan['catalog_updated_at']}）")
    print(f"参考机：{plan['hardware_profile'].get('summary') or plan['hardware_profile']}")
    print("-" * 64)

    for tier in plan["tiers"]:
        summary = tier["summary"]
        head = f"【{tier['tier']['name']} · {tier['tier'].get('english')}】{tier['tier'].get('tagline') or ''}"
        print(head)
        print(
            f"  覆盖 {summary['covered_categories']}/{summary['category_count']} 类 · "
            f"合计 {summary['total_model_size_gb']} GB · "
            f"需下载 {summary['estimated_download_gb']} GB · "
            f"本机就绪 {summary['local_ready_count']} 项 · "
            f"SSD 流式: {'是' if summary['has_disk_streaming'] else '否'}"
        )
        for category in tier["categories"]:
            primary = category.get("primary")
            if primary:
                model = primary["model"]
                fit = primary["fit"]
                local = " [本机已有]" if primary["installed"] else ""
                print(
                    f"  - {category['name']}: {model['name']}（{model['quant']}，"
                    f"{model['size_gb']} GB）· {fit['fit_label']}{local}"
                )
            else:
                print(f"  - {category['name']}: 暂无满足条件的模型")
        for warning in summary.get("warnings") or []:
            print(f"  ! {warning}")
        print()


if __name__ == "__main__":
    main()
