"""Build ``src/local_ai_hub/data/gpu_catalog.json``.

The catalog is plain data so it can be reviewed, extended and shipped as a
normal package resource.  This builder keeps the source tables compact and
generates the regex patterns used by :mod:`local_ai_hub.gpu_catalog`.

Run::

    python scripts/build_gpu_catalog.py
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

OUT = Path(__file__).resolve().parents[1] / "src" / "local_ai_hub" / "data" / "gpu_catalog.json"


def _pattern(model: str) -> str:
    tokens = [re_escape(tok) for tok in model.lower().split()]
    return r"(?<![a-z0-9])" + r"\s*".join(tokens) + r"(?![a-z0-9])"


def re_escape(token: str) -> str:
    # Model tokens only contain letters, digits, dots and hyphens; escape the
    # regex-significant dot so ``RTX 4.0`` stays literal if it is ever added.
    return token.replace(".", r"\.")


def entry(
    eid: str,
    name: str,
    vendor: str,
    patterns: list[str],
    vram: Sequence[float | int] | float | int | None,
    architecture: str,
    backend: str,
    gpu_type: str,
    *,
    aliases: list[str] | None = None,
    also_laptop: bool = False,
    priority: int = 0,
    notes: str = "",
) -> dict[str, Any]:
    variants = [float(vram)] if isinstance(vram, (int, float)) else [float(v) for v in (vram or [])]
    typical = max(variants) if variants else None
    compiled = []
    for pat in patterns:
        if pat.startswith("re:"):
            compiled.append(r"(?<![a-z0-9])" + pat[3:] + r"(?![a-z0-9])")
        else:
            compiled.append(_pattern(pat))
    return {
        "id": eid,
        "vendor": vendor,
        "name": name,
        "aliases": aliases or [name],
        "patterns": compiled,
        "typical_vram_gb": typical,
        "vram_variants_gb": variants,
        "architecture": architecture,
        "backend": backend,
        "type": gpu_type,
        "also_laptop": also_laptop,
        "priority": priority,
        "notes": notes,
    }


def _slug(text: str) -> str:
    out = "".join(ch.lower() if ch.isalnum() else "-" for ch in text)
    while "--" in out:
        out = out.replace("--", "-")
    return out.strip("-")


def add_nvidia_consumer(
    rows: Sequence[tuple[str, Sequence[float | int], str, bool]],
    arch: str,
    generation: str,
    gpu_type: str,
    dest: list[dict[str, Any]],
) -> None:
    for model, variants, note, also_laptop in rows:
        base = model
        is_generic = model.endswith((" Ti", " SUPER", " Ti SUPER", " XT", " XTX")) or "GB" in model
        priority = 10 if is_generic else 0
        if "D" in model.split():
            priority = 12
        for vram in variants:
            suffix = f"-{int(vram)}gb" if len(variants) > 1 else ""
            eid = f"nvidia-{_slug(model)}{suffix}" + ("-notebook" if gpu_type == "notebook" else "")
            name_prefix = "NVIDIA GeForce"
            aliases = [base]
            if gpu_type == "notebook":
                aliases.append(f"{base} Laptop GPU")
            dest.append(
                entry(
                    eid,
                    f"{name_prefix} {model}" + (" Laptop GPU" if gpu_type == "notebook" else ""),
                    "nvidia",
                    [base],
                    vram,
                    arch,
                    "cuda",
                    gpu_type,
                    aliases=aliases,
                    also_laptop=also_laptop,
                    priority=priority,
                    notes=note,
                )
            )


def _nvidia_consumer(dest: list[dict[str, Any]]) -> None:
    desktop = [
        ("RTX 5090", [32], "Blackwell 旗舰，4K 满血本地推理/生成", True),
        ("RTX 5090 D", [32], "Blackwell 中国特供版，32GB，算力略低于 RTX 5090", True),
        ("RTX 5080", [16], "Blackwell 次旗舰，16GB GDDR7", True),
        ("RTX 5070 Ti", [16], "Blackwell 高端甜点", True),
        ("RTX 5070", [12], "Blackwell 中高端，12GB 适合 2K 游戏与本地创作", True),
        ("RTX 5060 Ti", [16, 8], "Blackwell 主流，注意 8GB/16GB 两个版本", True),
        ("RTX 5060", [8], "Blackwell 入门主力，8GB GDDR7", True),
        ("RTX 5050", [8], "Blackwell 入门亮机/轻创作", True),
    ]
    add_nvidia_consumer(desktop, "Blackwell", "50", "desktop", dest)
    laptop = [
        ("RTX 5090", [24], "Blackwell 笔记本旗舰，24GB GDDR7", True),
        ("RTX 5080", [16], "Blackwell 笔记本次旗舰，16GB", True),
        ("RTX 5070 Ti", [12], "Blackwell 笔记本高端，12GB", True),
        ("RTX 5070", [8], "Blackwell 笔记本中端，8GB", True),
        ("RTX 5060", [8], "Blackwell 笔记本主流，8GB；本机即此类", True),
        ("RTX 5050", [8], "Blackwell 笔记本入门，8GB", True),
    ]
    add_nvidia_consumer(laptop, "Blackwell", "50", "notebook", dest)

    desktop40 = [
        ("RTX 4090", [24], "Ada 旗舰，24GB GDDR6X", True),
        ("RTX 4090 D", [24], "Ada 中国特供版，24GB，规格略低于 4090", True),
        ("RTX 4080 SUPER", [16], "Ada 高端 16GB", True),
        ("RTX 4080", [16], "Ada 高端 16GB", True),
        ("RTX 4070 Ti SUPER", [16], "Ada 16GB 甜点", True),
        ("RTX 4070 Ti", [12], "Ada 12GB", True),
        ("RTX 4070 SUPER", [12], "Ada 12GB", True),
        ("RTX 4070", [12], "Ada 主流 12GB", True),
        ("RTX 4060 Ti", [16, 8], "Ada 主流，8GB/16GB 两版", True),
        ("RTX 4060", [8], "Ada 入门主力 8GB", True),
    ]
    add_nvidia_consumer(desktop40, "Ada Lovelace", "40", "desktop", dest)
    laptop40 = [
        ("RTX 4090", [16], "Ada 笔记本旗舰，16GB（非桌面 24GB）", True),
        ("RTX 4080", [12], "Ada 笔记本高端，12GB", True),
        ("RTX 4070", [8], "Ada 笔记本中端，8GB", True),
        ("RTX 4060", [8], "Ada 笔记本主流，8GB", True),
        ("RTX 4050", [6], "Ada 笔记本入门，6GB", True),
    ]
    add_nvidia_consumer(laptop40, "Ada Lovelace", "40", "notebook", dest)

    desktop30 = [
        ("RTX 3090 Ti", [24], "Ampere 旗舰 24GB", True),
        ("RTX 3090", [24], "Ampere 旗舰 24GB GDDR6X", True),
        ("RTX 3080 Ti", [12], "Ampere 高端 12GB", True),
        ("RTX 3080", [12, 10], "Ampere 高端，10GB/12GB 两版", True),
        ("RTX 3070 Ti", [8], "Ampere 中高端 8GB", True),
        ("RTX 3070", [8], "Ampere 中端 8GB", True),
        ("RTX 3060 Ti", [8], "Ampere 主流 8GB", True),
        ("RTX 3060", [12, 8], "Ampere 主流，12GB/8GB 两版", True),
        ("RTX 3050", [8, 6], "Ampere 入门，6GB/8GB 两版", True),
    ]
    add_nvidia_consumer(desktop30, "Ampere", "30", "desktop", dest)
    laptop30 = [
        ("RTX 3080 Ti", [16], "Ampere 笔记本旗舰 16GB", True),
        ("RTX 3080", [16, 8], "Ampere 笔记本高端，16GB/8GB", True),
        ("RTX 3070 Ti", [8], "Ampere 笔记本高端 8GB", True),
        ("RTX 3070", [8], "Ampere 笔记本中端 8GB", True),
        ("RTX 3060", [6], "Ampere 笔记本主流 6GB", True),
        ("RTX 3050 Ti", [4], "Ampere 笔记本入门 4GB", True),
        ("RTX 3050", [6, 4], "Ampere 笔记本入门 4GB/6GB", True),
    ]
    add_nvidia_consumer(laptop30, "Ampere", "30", "notebook", dest)

    desktop20 = [
        ("RTX 2080 Ti", [11], "Turing 旗舰 11GB", True),
        ("RTX 2080 SUPER", [8], "Turing 高端 8GB", True),
        ("RTX 2080", [8], "Turing 高端 8GB", True),
        ("RTX 2070 SUPER", [8], "Turing 中高端 8GB", True),
        ("RTX 2070", [8], "Turing 中端 8GB", True),
        ("RTX 2060 SUPER", [8], "Turing 主流 8GB", True),
        ("RTX 2060", [12, 6], "Turing 主流，6GB/12GB 两版", True),
        ("RTX 2050", [4], "Turing 入门 4GB", True),
    ]
    add_nvidia_consumer(desktop20, "Turing", "20", "desktop", dest)
    laptop20 = [
        ("RTX 2080 SUPER", [8], "Turing 笔记本高端 8GB", True),
        ("RTX 2070 SUPER", [8], "Turing 笔记本 8GB", True),
        ("RTX 2060", [6], "Turing 笔记本主流 6GB", True),
        ("RTX 2050", [4], "Turing 笔记本入门 4GB", True),
    ]
    add_nvidia_consumer(laptop20, "Turing", "20", "notebook", dest)

    gtx16 = [
        ("GTX 1660 Ti", [6], "Turing 入门 6GB", False),
        ("GTX 1660 SUPER", [6], "Turing 入门 6GB", False),
        ("GTX 1660", [6], "Turing 入门 6GB", False),
        ("GTX 1650 SUPER", [4], "Turing 入门 4GB", False),
        ("GTX 1650", [4], "Turing 入门 4GB", True),
        ("GTX 1630", [4], "Turing 亮机卡 4GB", False),
    ]
    # Pascal/GTX 16 family uses GTX prefix; reuse the same table with explicit models.
    for model, variants, note, also_laptop in gtx16:
        for vram in variants:
            dest.append(
                entry(
                    f"nvidia-{_slug(model)}",
                    f"NVIDIA GeForce {model}",
                    "nvidia",
                    [model],
                    vram,
                    "Turing",
                    "cuda",
                    "desktop",
                    aliases=[model],
                    also_laptop=also_laptop,
                    notes=note,
                )
            )
    # GTX 16 laptop-only cards.
    for model, variants, note in [
        ("GTX 1660 Ti", [6], "Turing 笔记本入门 6GB"),
        ("GTX 1650", [4], "Turing 笔记本入门 4GB"),
    ]:
        dest.append(
            entry(
                f"nvidia-{_slug(model)}-notebook",
                f"NVIDIA GeForce {model} Laptop GPU",
                "nvidia",
                [model],
                variants,
                "Turing",
                "cuda",
                "notebook",
                aliases=[model, f"{model} Laptop GPU"],
                also_laptop=True,
                notes=note,
            )
        )

    gtx10 = [
        ("GTX 1080 Ti", [11], "Pascal 旗舰 11GB", False),
        ("GTX 1080", [8], "Pascal 高端 8GB", False),
        ("GTX 1070 Ti", [8], "Pascal 高端 8GB", False),
        ("GTX 1070", [8], "Pascal 中端 8GB", True),
        ("GTX 1060", [6, 3], "Pascal 主流，6GB/3GB 两版", True),
        ("GTX 1050 Ti", [4], "Pascal 入门 4GB", True),
        ("GTX 1050", [3, 2], "Pascal 入门 2GB/3GB", True),
        ("GT 1030", [2], "Pascal 亮机卡 2GB", False),
    ]
    for model, variants, note, also_laptop in gtx10:
        for vram in variants:
            suffix = f"-{int(vram)}gb" if len(variants) > 1 else ""
            display_model = f"{model} {int(vram)}GB" if len(variants) > 1 else model
            dest.append(
                entry(
                    f"nvidia-{_slug(model)}{suffix}",
                    f"NVIDIA GeForce {display_model}",
                    "nvidia",
                    [model],
                    vram,
                    "Pascal",
                    "cuda",
                    "desktop",
                    aliases=[model],
                    also_laptop=also_laptop,
                    notes=note,
                )
            )


def _nvidia_pro(dest: list[dict[str, Any]]) -> None:
    rows: list[tuple[str, str, list[float], str, str, int]] = [
        # id, display name, variants, arch, type, priority
        ("rtx-6000-blackwell", "NVIDIA RTX PRO 6000 Blackwell", [96], "Blackwell", "workstation", 30),
        ("rtx-6000-ada", "NVIDIA RTX 6000 Ada Generation", [48], "Ada Lovelace", "workstation", 25),
        ("rtx-a6000", "NVIDIA RTX A6000", [48], "Ampere", "workstation", 20),
        ("rtx-a5500", "NVIDIA RTX A5500", [24], "Ampere", "workstation", 20),
        ("rtx-a5000", "NVIDIA RTX A5000", [24], "Ampere", "workstation", 20),
        ("rtx-a4500", "NVIDIA RTX A4500", [20], "Ampere", "workstation", 20),
        ("rtx-a4000", "NVIDIA RTX A4000", [16], "Ampere", "workstation", 20),
        ("rtx-a2000", "NVIDIA RTX A2000", [12, 6], "Ampere", "workstation", 20),
        ("rtx-5880-ada", "NVIDIA RTX 5880 Ada Generation", [48], "Ada Lovelace", "workstation", 30),
        ("rtx-5000-ada", "NVIDIA RTX 5000 Ada Generation", [32], "Ada Lovelace", "workstation", 25),
        ("rtx-4500-ada", "NVIDIA RTX 4500 Ada Generation", [24], "Ada Lovelace", "workstation", 25),
        ("rtx-4000-ada", "NVIDIA RTX 4000 Ada Generation", [20], "Ada Lovelace", "workstation", 25),
        ("rtx-2000-ada", "NVIDIA RTX 2000 Ada Generation", [16], "Ada Lovelace", "workstation", 25),
        ("quadro-rtx-8000", "NVIDIA Quadro RTX 8000", [48], "Turing", "workstation", 30),
        ("quadro-rtx-6000", "NVIDIA Quadro RTX 6000", [24], "Turing", "workstation", 30),
        ("quadro-rtx-5000", "NVIDIA Quadro RTX 5000", [16], "Turing", "workstation", 30),
        ("quadro-rtx-4000", "NVIDIA Quadro RTX 4000", [8], "Turing", "workstation", 30),
        ("quadro-p5000", "NVIDIA Quadro P5000", [16], "Pascal", "workstation", 30),
        ("quadro-p4000", "NVIDIA Quadro P4000", [8], "Pascal", "workstation", 30),
        ("l40s", "NVIDIA L40S", [48], "Ada Lovelace", "data_center", 25),
        ("l40", "NVIDIA L40", [48], "Ada Lovelace", "data_center", 25),
        ("l4", "NVIDIA L4", [24], "Ada Lovelace", "data_center", 25),
        ("a40", "NVIDIA A40", [48], "Ampere", "data_center", 25),
        ("a30", "NVIDIA A30", [24], "Ampere", "data_center", 25),
        ("a10", "NVIDIA A10", [24], "Ampere", "data_center", 25),
        ("a16", "NVIDIA A16", [16], "Ampere", "data_center", 25),
        ("t4", "NVIDIA T4", [16], "Turing", "data_center", 25),
        ("v100-32", "NVIDIA Tesla V100 32GB", [32], "Volta", "data_center", 30),
        ("v100-16", "NVIDIA Tesla V100 16GB", [16], "Volta", "data_center", 25),
        ("a100-80", "NVIDIA A100 80GB", [80], "Ampere", "data_center", 30),
        ("a100-40", "NVIDIA A100 40GB", [40], "Ampere", "data_center", 25),
        ("a800-80", "NVIDIA A800 80GB", [80], "Ampere", "data_center", 30),
        ("a800-40", "NVIDIA A800 40GB", [40], "Ampere", "data_center", 25),
        ("h100-80", "NVIDIA H100 80GB", [80], "Hopper", "data_center", 30),
        ("h800-80", "NVIDIA H800 80GB", [80], "Hopper", "data_center", 30),
        ("h200-141", "NVIDIA H200 141GB", [141], "Hopper", "data_center", 30),
        ("b200-192", "NVIDIA B200 192GB", [192], "Blackwell", "data_center", 30),
        ("t1000", "NVIDIA T1000", [8], "Turing", "workstation", 25),
        ("t600", "NVIDIA T600", [4], "Turing", "workstation", 25),
        ("t400", "NVIDIA T400", [4], "Turing", "workstation", 25),
    ]
    patterns = {
        "rtx-6000-blackwell": ["rtx 6000 blackwell", "rtx pro 6000", "pro 6000 blackwell"],
        "rtx-6000-ada": ["rtx 6000 ada"],
        "a100-80": ["a100 80gb", "a100 sxm4 80gb"],
        "a100-40": ["a100 40gb", "a100"],
        "a800-80": ["a800 80gb"],
        "a800-40": ["a800 40gb", "a800"],
        "h100-80": ["h100 80gb", "h100", "h100 pcie", "h100 sxm5"],
        "h800-80": ["h800"],
        "h200-141": ["h200"],
        "b200-192": ["b200", "gb200"],
        "v100-32": ["v100 32gb", "v100 dx2 32gb"],
        "v100-16": ["v100 16gb", "v100", "tesla v100"],
        "l40s": ["l40s"],
        "l40": ["l40"],
        "l4": ["re:l4(?![a-z0-9])"],
        "a40": ["a40"],
        "a30": ["a30"],
        "a10": ["a10"],
        "a16": ["a16"],
        "t4": ["t4"],
        "t1000": ["t1000"],
        "t600": ["t600"],
        "t400": ["t400"],
        "quadro-rtx-8000": ["quadro rtx 8000"],
        "quadro-rtx-6000": ["quadro rtx 6000"],
        "quadro-rtx-5000": ["quadro rtx 5000"],
        "quadro-rtx-4000": ["quadro rtx 4000"],
        "quadro-p5000": ["quadro p5000"],
        "quadro-p4000": ["quadro p4000"],
        "a2": ["a2"],
    }
    for eid, name, variants, arch, gpu_type, priority in rows:
        model = name.replace("NVIDIA ", "")
        pats = patterns.get(eid, [model])
        note = "工作站/数据中心显卡，典型显存以 nvidia-smi 实际读数为准"
        aliases = [model]
        for vram in variants:
            suffix = f"-{int(vram)}gb" if len(variants) > 1 else ""
            dest.append(
                entry(
                    f"nvidia-{eid}{suffix}",
                    name + (f" {int(vram)}GB" if len(variants) > 1 else ""),
                    "nvidia",
                    pats,
                    vram,
                    arch,
                    "cuda",
                    gpu_type,
                    aliases=aliases,
                    priority=priority,
                    notes=note,
                )
            )


def _amd(dest: list[dict[str, Any]]) -> None:
    rows: list[tuple[str, list[float], str, str, int]] = [
        # model, vram variants, arch, type, priority
        ("RX 9070 XT", [16], "RDNA 4", "desktop", 10),
        ("RX 9070 GRE", [12], "RDNA 4", "desktop", 12),
        ("RX 9070", [16], "RDNA 4", "desktop", 0),
        ("RX 9060 XT", [16, 8], "RDNA 4", "desktop", 10),
        ("RX 9060", [8], "RDNA 4", "desktop", 0),
        ("RX 9050", [8], "RDNA 4", "desktop", 0),
        ("RX 7900 XTX", [24], "RDNA 3", "desktop", 10),
        ("RX 7900 XT", [20], "RDNA 3", "desktop", 0),
        ("RX 7900 GRE", [16], "RDNA 3", "desktop", 10),
        ("RX 7800 XT", [16], "RDNA 3", "desktop", 10),
        ("RX 7700 XT", [12], "RDNA 3", "desktop", 10),
        ("RX 7600 XT", [16], "RDNA 3", "desktop", 10),
        ("RX 7600", [8], "RDNA 3", "desktop", 0),
        ("RX 7500 XT", [8], "RDNA 3", "desktop", 10),
        ("RX 6950 XT", [16], "RDNA 2", "desktop", 10),
        ("RX 6900 XT", [16], "RDNA 2", "desktop", 10),
        ("RX 6800 XT", [16], "RDNA 2", "desktop", 10),
        ("RX 6800", [16], "RDNA 2", "desktop", 0),
        ("RX 6750 XT", [12], "RDNA 2", "desktop", 10),
        ("RX 6700 XT", [12], "RDNA 2", "desktop", 10),
        ("RX 6700", [10], "RDNA 2", "desktop", 0),
        ("RX 6650 XT", [8], "RDNA 2", "desktop", 10),
        ("RX 6600 XT", [8], "RDNA 2", "desktop", 10),
        ("RX 6600", [8], "RDNA 2", "desktop", 0),
        ("RX 6500 XT", [4], "RDNA 2", "desktop", 10),
        ("RX 6400", [4], "RDNA 2", "desktop", 0),
        ("RX 5700 XT", [8], "RDNA", "desktop", 10),
        ("RX 5700", [8], "RDNA", "desktop", 0),
        ("RX 5600 XT", [6], "RDNA", "desktop", 10),
        ("RX 5500 XT", [8, 4], "RDNA", "desktop", 10),
        ("Radeon VII", [16], "Vega II", "desktop", 0),
        ("RX 6850M XT", [12], "RDNA 2", "notebook", 20),
        ("RX 6800M", [12], "RDNA 2", "notebook", 20),
        ("RX 6700M", [10], "RDNA 2", "notebook", 20),
        ("RX 6600M", [8], "RDNA 2", "notebook", 20),
        ("RX 6500M", [4], "RDNA 2", "notebook", 20),
        ("RX 7900M", [16], "RDNA 3", "notebook", 20),
        ("RX 7800M", [12], "RDNA 3", "notebook", 20),
        ("RX 7700S", [8], "RDNA 3", "notebook", 20),
        ("RX 7600M XT", [8], "RDNA 3", "notebook", 20),
        ("RX 7600S", [8], "RDNA 3", "notebook", 20),
        ("RX 5700M", [8], "RDNA", "notebook", 20),
        ("RX 5600M", [8], "RDNA", "notebook", 20),
        ("RX 5500M", [4], "RDNA", "notebook", 20),
    ]
    for model, variants, arch, gpu_type, priority in rows:
        base = model
        if model == "Radeon VII":
            pats = ["radeon vii"]
            canonical = "AMD Radeon VII"
        elif gpu_type == "notebook":
            pats = ["radeon " + model]
            canonical = "AMD Radeon " + model
        else:
            pats = ["radeon " + model]
            canonical = "AMD Radeon " + model
        for vram in variants:
            suffix = f"-{int(vram)}gb" if len(variants) > 1 else ""
            dest.append(
                entry(
                    f"amd-{_slug(model)}{suffix}",
                    canonical,
                    "amd",
                    pats,
                    vram,
                    arch,
                    "rocm",
                    gpu_type,
                    aliases=[base, "AMD " + base],
                    priority=priority,
                    notes="AMD 独显：Linux 可走 ROCm；Windows 无 ROCm 一键链路，助手按降级/CPU 兜底标注",
                )
            )

    pro_rows: list[tuple[str, list[float], str, int]] = [
        ("Radeon PRO W7900", [48], "RDNA 3", 30),
        ("Radeon PRO W7800", [32], "RDNA 3", 30),
        ("Radeon PRO W7700", [16], "RDNA 3", 30),
        ("Radeon PRO W7600", [8], "RDNA 3", 30),
        ("Radeon PRO W7500", [8], "RDNA 3", 30),
        ("Radeon PRO W6900X", [32], "RDNA 2", 30),
        ("Radeon PRO W6800X", [32], "RDNA 2", 30),
        ("Radeon PRO W6800", [32], "RDNA 2", 30),
        ("Radeon PRO W6700", [8], "RDNA 2", 30),
        ("Radeon PRO W6600", [8], "RDNA 2", 30),
        ("Radeon PRO W5700", [8], "RDNA", 30),
        ("Radeon PRO W5500", [8], "RDNA", 30),
        ("Radeon PRO W5100", [8], "RDNA", 30),
        ("Radeon PRO W6400", [4], "RDNA 2", 30),
        ("Radeon PRO V620", [32], "RDNA 2", 30),
        ("Radeon PRO V520", [8], "RDNA", 30),
    ]
    for model, variants, arch, priority in pro_rows:
        for vram in variants:
            dest.append(
                entry(
                    f"amd-{_slug(model)}",
                    "AMD " + model,
                    "amd",
                    [model],
                    vram,
                    arch,
                    "rocm",
                    "workstation",
                    aliases=[model.replace("Radeon ", "")],
                    priority=priority,
                    notes="AMD 专业工作站显卡：ROCm 支持随发行版/版本而异",
                )
            )

    igpu_rows: list[tuple[str, list[str]]] = [
        ("AMD Radeon 890M", ["radeon 890m"]),
        ("AMD Radeon 880M", ["radeon 880m"]),
        ("AMD Radeon 860M", ["radeon 860m"]),
        ("AMD Radeon 840M", ["radeon 840m"]),
        ("AMD Radeon 780M", ["radeon 780m"]),
        ("AMD Radeon 760M", ["radeon 760m"]),
        ("AMD Radeon 740M", ["radeon 740m"]),
        ("AMD Radeon 680M", ["radeon 680m"]),
        ("AMD Radeon 660M", ["radeon 660m"]),
        ("AMD Radeon 610M", ["radeon 610m"]),
        ("AMD Radeon Vega 8", ["radeon vega 8", "vega 8 graphics"]),
        ("AMD Radeon Vega 7", ["radeon vega 7", "vega 7 graphics"]),
        ("AMD Radeon Vega 6", ["radeon vega 6", "vega 6 graphics"]),
        ("AMD Radeon Vega 3", ["radeon vega 3", "vega 3 graphics"]),
        (
            "AMD Radeon Graphics (核显)",
            ["radeon graphics", "radeon vega graphics", "amd radeon graphics"],
        ),
    ]
    for name, pats in igpu_rows:
        dest.append(
            entry(
                f"amd-igpu-{_slug(name)}",
                name,
                "amd",
                ["re:" + p for p in pats],
                [],
                "RDNA / Vega 核显",
                "cpu",
                "integrated",
                aliases=[name.replace("AMD ", "")],
                priority=60,
                notes="AMD 核显：共享系统内存，不当作独立显存；默认走 CPU 兜底，可尝试 Vulkan 实验路径",
            )
        )


def _intel(dest: list[dict[str, Any]]) -> None:
    arc_rows: list[tuple[str, list[float], str, str, int]] = [
        ("Arc A770", [16, 8], "Xe-HPG (Alchemist)", "desktop", 35),
        ("Arc A750", [8], "Xe-HPG (Alchemist)", "desktop", 35),
        ("Arc A580", [8], "Xe-HPG (Alchemist)", "desktop", 35),
        ("Arc A380", [6], "Xe-HPG (Alchemist)", "desktop", 35),
        ("Arc Pro A60", [12], "Xe-HPG (Alchemist)", "workstation", 40),
        ("Arc Pro A50", [6], "Xe-HPG (Alchemist)", "workstation", 40),
        ("Arc Pro A40", [4], "Xe-HPG (Alchemist)", "workstation", 40),
        ("Arc B580", [12], "Xe2 (Battlemage)", "desktop", 35),
        ("Arc B570", [10], "Xe2 (Battlemage)", "desktop", 35),
        ("Arc B770", [16], "Xe2 (Battlemage)", "desktop", 35),
        ("Arc A770M", [16], "Xe-HPG (Alchemist)", "notebook", 40),
        ("Arc A730M", [12], "Xe-HPG (Alchemist)", "notebook", 40),
        ("Arc A550M", [8], "Xe-HPG (Alchemist)", "notebook", 40),
        ("Arc A370M", [4], "Xe-HPG (Alchemist)", "notebook", 40),
        ("Arc A350M", [4], "Xe-HPG (Alchemist)", "notebook", 40),
    ]
    for model, variants, arch, gpu_type, priority in arc_rows:
        for vram in variants:
            suffix = f"-{int(vram)}gb" if len(variants) > 1 else ""
            dest.append(
                entry(
                    f"intel-{_slug(model)}{suffix}",
                    "Intel " + model,
                    "intel",
                    [model],
                    vram,
                    arch,
                    "vulkan",
                    gpu_type,
                    aliases=[model],
                    priority=priority,
                    notes="Intel Arc 独显：可尝试 Vulkan/oneAPI；当前一键部署仍以 CUDA 为主，按降级说明处理",
                )
            )
    igpu_rows: list[tuple[str, list[str]]] = [
        ("Intel Arc Graphics (核显)", ["arc graphics", "arc 140v", "arc 130v", "arc 140t", "arc 130t"]),
        ("Intel Iris Xe Graphics", ["iris xe graphics", "iris xe"]),
        ("Intel Iris Plus Graphics", ["iris plus graphics", "iris plus"]),
        ("Intel UHD Graphics 770", ["uhd graphics 770"]),
        ("Intel UHD Graphics 750", ["uhd graphics 750"]),
        ("Intel UHD Graphics 730", ["uhd graphics 730"]),
        ("Intel UHD Graphics 630", ["uhd graphics 630"]),
        ("Intel UHD Graphics 620", ["uhd graphics 620"]),
        ("Intel UHD Graphics 610", ["uhd graphics 610"]),
        ("Intel UHD Graphics (通用)", ["uhd graphics"]),
        ("Intel HD Graphics 630", ["hd graphics 630"]),
        ("Intel HD Graphics 620", ["hd graphics 620"]),
        ("Intel HD Graphics 530", ["hd graphics 530"]),
        ("Intel HD Graphics 520", ["hd graphics 520"]),
        ("Intel HD Graphics 400", ["hd graphics 400", "hd graphics 500", "hd graphics"]),
        ("Intel Graphics (核显)", ["intel graphics", "re:graphics(?![a-z0-9])"]),
    ]
    for name, pats in igpu_rows:
        dest.append(
            entry(
                f"intel-igpu-{_slug(name)}",
                name,
                "intel",
                ["re:" + p for p in pats],
                [],
                "Xe / Gen 核显",
                "cpu",
                "integrated",
                aliases=[name.replace("Intel ", "")],
                priority=70,
                notes="Intel 核显：共享系统内存，不能当独立 VRAM；适合轻量文本/语音，图像/视频/3D 基本走 CPU 兜底",
            )
        )


def _apple(dest: list[dict[str, Any]]) -> None:
    families: list[tuple[str, list[tuple[str, list[float]]]]] = [
        (
            "M1",
            [
                ("", [8, 16]),
                ("Pro", [16, 32]),
                ("Max", [32, 64]),
                ("Ultra", [64, 128]),
            ],
        ),
        (
            "M2",
            [
                ("", [8, 16, 24]),
                ("Pro", [16, 32]),
                ("Max", [32, 64, 96]),
                ("Ultra", [64, 128, 192]),
            ],
        ),
        (
            "M3",
            [
                ("", [8, 16, 24]),
                ("Pro", [18, 36]),
                ("Max", [36, 48, 64, 128]),
                ("Ultra", [96, 192, 256]),
            ],
        ),
        (
            "M4",
            [
                ("", [16, 24, 32]),
                ("Pro", [24, 48, 64]),
                ("Max", [36, 48, 64, 128]),
                ("Ultra", [96, 192, 256]),
            ],
        ),
    ]
    for base, variants in families:
        for suffix, memory in variants:
            label = f"Apple {base}{(' ' + suffix) if suffix else ''}"
            pats = [f"{base} {suffix}".lower() if suffix else f"re:{base.lower()}(?!\\s*(?:pro|max|ultra)(?![a-z0-9]))"]
            eid = f"apple-{base.lower()}" + (f"-{suffix.lower()}" if suffix else "")
            dest.append(
                entry(
                    eid,
                    label,
                    "apple",
                    pats,
                    memory,
                    f"Apple Silicon ({base})",
                    "mps",
                    "unified",
                    aliases=[f"{base}{(' ' + suffix) if suffix else ''}"],
                    priority=20 if suffix else 0,
                    notes="统一内存：GPU 与 CPU 共用内存，不能按独立显存估算；推荐预算按总内存约 70% 扣系统保留计算",
                )
            )


def main() -> Path:
    gpus: list[dict[str, Any]] = []
    _nvidia_consumer(gpus)
    _nvidia_pro(gpus)
    _amd(gpus)
    _intel(gpus)
    _apple(gpus)
    catalog = {
        "schema_version": 1,
        "updated_at": "2026-12-25",
        "name": "Local AI Hub 主流 GPU 硬件资料库",
        "description": "覆盖 NVIDIA GeForce RTX 50/40/30/20/16/10、NVIDIA 工作站/数据中心、AMD Radeon RX 9000/7000/6000/5000 与 Radeon PRO、Intel Arc A/B 与核显、Apple M1–M4、常见 Intel/AMD 核显。",
        "notes": [
            "典型显存只作匹配与说明；实际可用显存始终以 nvidia-smi / 系统探测读数为准。",
            "多显存版本（如 GTX 1060 3/6GB、RTX 3060 8/12GB、RTX 4060 Ti 8/16GB）按实际显存选最接近的条目。",
            "未知型号按 vendor + 实际显存回退为安全建议，不把核显当作独立显存。",
        ],
        "gpu_count": len(gpus),
        "gpus": gpus,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return OUT


if __name__ == "__main__":
    path = main()
    data = json.loads(path.read_text(encoding="utf-8"))
    print(f"wrote {path} ({data['gpu_count']} entries)")
