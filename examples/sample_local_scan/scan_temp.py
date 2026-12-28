"""Demo: scan a synthetic temporary directory and match against the catalog.

No large model weights are committed or downloaded: placeholder files are
created in a fresh temp dir, the scanner threshold is lowered in-process, and
only directory metadata / filename patterns are read.

Run:

    set PYTHONPATH=src
    python examples/sample_local_scan/scan_temp.py
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from local_ai_hub import scanner
from local_ai_hub.catalog import ModelCatalog
from local_ai_hub.config import package_root

# Lower the 10 MB weight threshold for this offline demo only.
scanner.MIN_WEIGHT_BYTES = 1

LAYOUT: dict[str, list[str]] = {
    "checkpoints": ["ltx-video-2b.safetensors"],
    "diffusion_models": ["qwen-image-edit-2511-Q4_K_M.gguf"],
    "upscale_models": [
        "seedvr2_7b_int8_convrot.safetensors",
        "seedvr2_ema_vae_fp16.safetensors",
        "relayvsr_x2_lightx2v_int8_convrot.safetensors",
    ],
}


def main() -> None:
    data_dir = package_root() / "data"
    catalog = ModelCatalog(data_dir / "model_catalog.json")

    with tempfile.TemporaryDirectory(prefix="lah-scan-") as tmp:
        root = Path(tmp)
        for folder, names in LAYOUT.items():
            d = root / folder
            d.mkdir(parents=True)
            for name in names:
                (d / name).write_bytes(b"placeholder")

        scan = scanner.scan_local(roots=[str(root)])
        matched = scanner.match_catalog(catalog.models(), scan)

        print(f"扫描根目录：{root}")
        print(f"发现模型单元：{scan['count']} 个（合计 {scan['total_size_gb']} GB）")
        print(f"分类：{scan['by_category']}")
        print("-" * 64)

        if matched["installed"]:
            print("命中目录模型：")
            for _model_id, info in matched["installed"].items():
                files = info["matched_files"]
                print(f"  ✓ {info['model_name']}  ({info['local_size_gb']} GB, {len(files)} 个文件)")
                for f in files:
                    print(f"      · {f}")
        else:
            print("没有命中目录模型。")

        if matched["unmatched"]:
            print("-" * 64)
            print("未匹配条目：")
            for item in matched["unmatched"]:
                print(f"  · {item['name']}  {item['size_gb']} GB  [{item['category']}]")


if __name__ == "__main__":
    main()
