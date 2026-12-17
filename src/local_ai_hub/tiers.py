"""Four-tier (轻松 / 中等 / 吃力 / 榨干) hardware-aware planning."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .catalog import ModelCatalog

TIER_ORDER = ("easy", "balanced", "hard", "extreme")
FIT_RANK = {"ideal": 5, "good": 4, "extreme": 3, "tight": 2, "insufficient": 0}
FIT_LABELS = {
    "ideal": "全量驻留",
    "good": "可运行 · 需卸载",
    "extreme": "磁盘流式 · 极限",
    "tight": "吃紧",
    "insufficient": "不满足",
}
TIER_ORDER_CHOICES = TIER_ORDER


class TierConfigError(ValueError):
    """Raised when tiers.json is malformed."""


def load_tiers(tiers_file: Path | str) -> dict[str, Any]:
    path = Path(tiers_file)
    if not path.exists():
        raise TierConfigError(f"tiers file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise TierConfigError(f"tiers JSON is invalid: {exc}") from exc
    tiers = data.get("tiers")
    if not isinstance(tiers, list) or not tiers:
        raise TierConfigError("tiers must be a non-empty list")
    ids = [t.get("id") for t in tiers if isinstance(t, dict)]
    if tuple(ids) != TIER_ORDER:
        raise TierConfigError(f"tiers must be ordered as {TIER_ORDER}, got {ids}")
    for tier in tiers:
        for key in ("id", "name", "budgets", "preferred", "description", "strategy", "risk", "latency", "color"):
            if key not in tier:
                raise TierConfigError(f"tier {tier.get('id')} missing '{key}'")
    return data


def hardware_metrics(hardware: dict[str, Any]) -> dict[str, float]:
    accelerator = hardware.get("accelerator") or {}
    memory = hardware.get("memory") or {}
    gpus = hardware.get("gpus") or []
    vram = float(accelerator.get("vram_total_gb") or 0.0)
    if vram <= 0 and gpus:
        vram = max(float(g.get("vram_total_gb") or 0.0) for g in gpus)
    ram = float(memory.get("total_gb") or 0.0)
    disk_free = 0.0
    data_disk = hardware.get("data_disk") or {}
    if data_disk.get("free_gb") is not None:
        disk_free = float(data_disk["free_gb"])
    elif hardware.get("disks"):
        disk_free = max(float(d.get("free_gb") or 0.0) for d in hardware["disks"])
    return {
        "vram_gb": round(vram, 2),
        "ram_gb": round(ram, 2),
        "disk_free_gb": round(disk_free, 2),
        "has_cuda": 1.0 if accelerator.get("has_cuda") else 0.0,
    }


def evaluate_model(
    model: dict[str, Any],
    hardware: dict[str, Any],
    tier: dict[str, Any],
) -> dict[str, Any]:
    """Evaluate whether ``model`` fits the machine under a tier's offload policy."""

    metrics = hardware_metrics(hardware)
    budgets = tier["budgets"]
    vram = metrics["vram_gb"]
    ram = metrics["ram_gb"]
    disk_free = metrics["disk_free_gb"]

    vram_cap = min(vram, float(budgets.get("vram_gb") or vram)) if vram > 0 else 0.0
    reserve = float(budgets.get("reserve_ram_gb") or 2.0)
    ram_offload = min(float(budgets.get("ram_offload_gb") or 0.0), max(0.0, ram - reserve))
    size = float(model.get("size_gb") or 0.0)
    # Weights + KV cache / activations / VAE staging overhead.
    required = round(size * 1.05 + 0.6, 2)

    disk_cap = float(budgets.get("disk_stream_gb") or 0.0)
    disk_ok = disk_free >= size * 1.15 + 8.0 if size else True
    disk_stream = disk_cap if (disk_cap > 0 and disk_ok) else 0.0

    # CPU-only machines can still run small text/audio models from system RAM.
    if vram_cap <= 0:
        usable = max(0.0, ram - reserve) + disk_stream
        vram_ideal = 0.0
    else:
        usable = vram_cap + ram_offload + disk_stream
        vram_ideal = vram_cap * 0.9

    max_size = float(budgets.get("max_model_size_gb") or 999.0)
    too_large_for_tier = size > max_size

    reasons: list[str] = []
    warnings: list[str] = []
    if too_large_for_tier:
        fit = "insufficient"
        reasons.append(f"模型 {size:g} GB 超出「{tier['name']}」档位体积上限 {max_size:g} GB")
    elif required <= vram_ideal:
        fit = "ideal"
        reasons.append(f"工作集约 {required:g} GB，可全量驻留 {vram:g} GB 显存")
    elif required <= vram_cap + ram_offload:
        fit = "good"
        reasons.append(f"工作集约 {required:g} GB，{vram:g} GB 显存 + 最多 {ram_offload:g} GB 内存卸载可承载")
    elif required <= usable and disk_stream > 0:
        fit = "extreme"
        reasons.append(
            f"工作集约 {required:g} GB，超出显存+内存可承载范围，需启用 SSD mmap/页面文件流式加载（余量 {max(0.0, usable - required):.1f} GB）"
        )
    elif not disk_ok and disk_cap > 0:
        fit = "insufficient"
        reasons.append(f"磁盘剩余 {disk_free:.1f} GB，不足以支撑 {size:g} GB 模型流式加载（至少需 {size * 1.15 + 8:.1f} GB）")
    elif required <= usable:
        fit = "tight"
        reasons.append(f"工作集约 {required:g} GB，接近可用上限 {usable:g} GB，需要关闭其他程序")
    else:
        fit = "insufficient"
        reasons.append(f"工作集约 {required:g} GB，超过本档位可用内存上限 {usable:g} GB")

    if fit != "insufficient":
        if model.get("runtime") == "ollama":
            pass
        if metrics["has_cuda"] < 1 and vram <= 0 and model.get("category") in {"image", "video", "upscale", "3d"}:
            fit = "insufficient"
            reasons = ["该品类需要 NVIDIA GPU 加速，当前未检测到可用 CUDA GPU"]
        if fit in {"good", "extreme"} and vram_free_low(hardware):
            warnings.append("当前空闲显存偏低，运行前请关闭浏览器硬件加速、游戏和 ComfyUI 等占用显存的程序")
        if fit == "extreme":
            warnings.append("极限档位依赖 SSD 顺序读取和大页面文件（建议 32–64 GB），单次生成可能数分钟，且有 OOM 风险")
        if model.get("requires_pagefile_gb"):
            warnings.append(f"建议将 Windows 页面文件设置在高速 SSD 且不小于 {model['requires_pagefile_gb']} GB")

    allowed = tier.get("allowed_fits")
    usable_for_tier = fit != "insufficient" and (allowed is None or fit in allowed)
    return {
        "fit": fit,
        "fit_label": FIT_LABELS[fit],
        "usable": bool(usable_for_tier),
        "required_gb": required,
        "usable_memory_gb": round(usable, 2),
        "vram_cap_gb": round(vram_cap, 2),
        "ram_offload_gb": round(ram_offload, 2),
        "disk_stream_gb": round(disk_stream, 2),
        "needs_offload": fit in {"good", "extreme", "tight"},
        "uses_disk_streaming": fit == "extreme",
        "reasons": reasons,
        "warnings": warnings,
    }


def vram_free_low(hardware: dict[str, Any]) -> bool:
    acc = hardware.get("accelerator") or {}
    total = float(acc.get("vram_total_gb") or 0.0)
    free = acc.get("vram_free_gb")
    if total <= 0 or free is None:
        return False
    try:
        return float(free) < total * 0.45
    except (TypeError, ValueError):
        return False


def _candidate_sort_key(
    model: dict[str, Any],
    fit: dict[str, Any],
    preferred_rank: dict[str, int],
) -> tuple[Any, ...]:
    mid = model.get("id", "")
    rank = preferred_rank.get(mid, 10_000)
    return (
        rank,
        -FIT_RANK.get(fit["fit"], 0),
        -float(model.get("quality_score") or 0.0),
        -float(model.get("speed_score") or 0.0),
        mid,
    )


def launch_for_model(model: dict[str, Any], installed: dict[str, Any] | None = None) -> list[str]:
    """Public wrapper returning human-readable launch commands for a model."""

    return _launch_for_model(model, installed)


def _launch_for_model(model: dict[str, Any], installed: dict[str, Any] | None = None) -> list[str]:
    """Human-readable commands to start a model (no shell execution)."""

    deploy = model.get("deploy") or {}
    runtime = model.get("runtime")
    cmds: list[str] = []
    if runtime == "ollama":
        pull = deploy.get("pull") or deploy.get("model")
        if pull:
            cmds.append(f"ollama pull {pull}")
            cmds.append(f"ollama run {pull}")
    elif runtime == "llama.cpp":
        spec = deploy.get("llama_cpp") or {}
        model_path = spec.get("model") or "<path-to-model.gguf>"
        mmproj = spec.get("mmproj")
        if installed and installed.get("paths"):
            paths = installed["paths"]
            ggufs = [p for p in paths if p.lower().endswith(".gguf") and "mmproj" not in p.lower()]
            first = next((p for p in ggufs if "00001-of" in p or len(ggufs) == 1), ggufs[0] if ggufs else None)
            if first:
                model_path = first
            if not mmproj:
                mmproj = next((p for p in paths if "mmproj" in p.lower()), None)
        extra = spec.get("args") or ["--n-gpu-layers", "99", "--n-cpu-moe", "24", "-c", "8192", "--port", "8080"]
        exe = spec.get("exe") or "llama-server"
        parts = [f'"{exe}"' if " " in str(exe) else str(exe), "--model", f'"{model_path}"']
        if mmproj:
            parts += ["--mmproj", f'"{mmproj}"']
        parts += [str(a) for a in extra]
        script = spec.get("script")
        if script:
            cmds.append(f"# 一键脚本（本机调优参数已封装）：{script}")
        cmds.append(" ".join(parts))
    elif runtime == "comfyui":
        spec = deploy.get("comfyui") or {}
        workflow = spec.get("workflow")
        cmds.append("cd <ComfyUI 根目录> && .\\run_nvidia_gpu.bat")
        if workflow:
            cmds.append(f"# 在 ComfyUI 中加载工作流：{workflow}")
        if installed and installed.get("paths"):
            main = next((p for p in installed["paths"] if p.lower().endswith((".safetensors", ".gguf", ".ckpt"))), None)
            if main:
                cmds.append(f"# 本机权重：{main}")
    elif runtime == "python":
        spec = deploy.get("python") or {}
        entry = spec.get("entry")
        if entry:
            cmds.append(entry)
    return cmds


def build_tier_plan(
    tier: dict[str, Any],
    hardware: dict[str, Any],
    catalog: ModelCatalog,
    installed: dict[str, dict[str, Any]] | None = None,
    categories: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the full category-by-category plan for a single tier."""

    installed = installed or {}
    cats = categories if categories is not None else catalog.categories()
    preferred_cfg: dict[str, list[str]] = tier.get("preferred") or {}
    category_plans: list[dict[str, Any]] = []
    chosen_ids: list[str] = []
    total_size = 0.0
    total_download = 0.0
    local_ready = 0

    for cat in cats:
        cat_id = cat["id"]
        preferred_ids = list(preferred_cfg.get(cat_id) or [])
        preferred_rank = {mid: idx for idx, mid in enumerate(preferred_ids)}
        candidates: list[dict[str, Any]] = []
        for model in catalog.models(category=cat_id):
            if tier["id"] not in (model.get("tier_tags") or []):
                continue
            fit = evaluate_model(model, hardware, tier)
            candidates.append({"model": model, "fit": fit})
        usable = [c for c in candidates if c["fit"]["usable"]]
        usable.sort(key=lambda c: _candidate_sort_key(c["model"], c["fit"], preferred_rank))
        unusable = [c for c in candidates if not c["fit"]["usable"]]

        def decorate(item: dict[str, Any]) -> dict[str, Any]:
            model = item["model"]
            fit = item["fit"]
            local = installed.get(model["id"]) or {}
            is_installed = bool(local.get("installed"))
            return {
                "model": model,
                "fit": fit,
                "installed": is_installed,
                "local_size_gb": local.get("local_size_gb"),
                "local_paths": local.get("paths") or [],
                "matches": local.get("matched_files") or [],
                "launch": _launch_for_model(model, local),
            }

        primary = decorate(usable[0]) if usable else None
        alternatives = [decorate(c) for c in usable[1:3]]
        nearest = []
        for item in sorted(unusable, key=lambda c: (-float(c["model"].get("quality_score") or 0), c["model"]["id"]))[:2]:
            nearest.append(decorate(item))

        if primary:
            chosen_ids.append(primary["model"]["id"])
            total_size += float(primary["model"].get("size_gb") or 0.0)
            if primary["installed"]:
                local_ready += 1
            else:
                total_download += float(primary["model"].get("size_gb") or 0.0)

        category_plans.append(
            {
                "category": cat_id,
                "name": cat.get("name"),
                "name_en": cat.get("name_en"),
                "icon": cat.get("icon"),
                "description": cat.get("description"),
                "primary": primary,
                "alternatives": alternatives,
                "nearest_unusable": nearest,
                "note": None if primary else "该档位下暂无满足条件的模型；可切换到更高档位或查看最接近的候选及原因",
            }
        )

    # Dedupe keeping order so summary numbers stay correct.
    chosen_ids = list(dict.fromkeys(chosen_ids))
    fits = [p["primary"]["fit"]["fit"] for p in category_plans if p["primary"]]
    warnings: list[str] = list(tier.get("warnings") or [])
    if any(p["primary"] and p["primary"]["fit"]["fit"] == "extreme" for p in category_plans):
        if not warnings:
            warnings.append("存在磁盘流式加载模型：请关闭其他程序、确保高速 SSD 空间充足，并设置 32–64 GB 页面文件")
    metrics = hardware_metrics(hardware)
    if metrics["vram_gb"] < 7.5 or metrics["ram_gb"] < 15.0:
        warnings.append(
            f"当前设备为 {metrics['vram_gb']:g} GB 显存 / {metrics['ram_gb']:g} GB 内存；本档位按 8 GB / 16 GB 参考机标定，低配设备可能降级"
        )

    # "榨干"档位不藏私：把所有已命中的本机模型都列入完整资产清单，
    # 而不只展示每个品类的一个首选，便于用户一次看清整套本地栈。
    all_local_roster: list[dict[str, Any]] = []
    if tier.get("include_all_local"):
        for cat in cats:
            for model in catalog.models(category=cat["id"]):
                local = installed.get(model["id"]) or {}
                if not local.get("installed"):
                    continue
                fit = evaluate_model(model, hardware, tier)
                all_local_roster.append(
                    {
                        "category": cat["id"],
                        "category_name": cat.get("name"),
                        "model": model,
                        "fit": fit,
                        "installed": True,
                        "local_size_gb": local.get("local_size_gb"),
                        "local_paths": local.get("paths") or [],
                        "launch": _launch_for_model(model, local),
                    }
                )

    return {
        "tier": {
            "id": tier["id"],
            "name": tier["name"],
            "english": tier.get("english"),
            "tagline": tier.get("tagline"),
            "description": tier.get("description"),
            "strategy": tier.get("strategy"),
            "risk": tier.get("risk"),
            "latency": tier.get("latency"),
            "color": tier.get("color"),
            "budgets": tier.get("budgets"),
        },
        "categories": category_plans,
        "chosen_model_ids": chosen_ids,
        "summary": {
            "category_count": len(category_plans),
            "covered_categories": sum(1 for p in category_plans if p["primary"]),
            "total_model_size_gb": round(total_size, 2),
            "estimated_download_gb": round(total_download, 2),
            "local_ready_count": len(all_local_roster) if all_local_roster else local_ready,
            "all_local_count": len(all_local_roster),
            "all_local_total_gb": round(sum(float(x.get("local_size_gb") or 0) for x in all_local_roster), 2),
            "has_disk_streaming": any(f == "extreme" for f in fits),
            "warnings": list(dict.fromkeys(warnings)),
        },
        "hardware_profile": hardware.get("profile") or {},
        "reference_machine": {"vram_gb": 8, "ram_gb": 16},
        "all_local_roster": all_local_roster,
        "all_local_total_gb": round(sum(float(x.get("local_size_gb") or 0) for x in all_local_roster), 2),
    }


def build_all_tiers(
    tiers_data: dict[str, Any],
    hardware: dict[str, Any],
    catalog: ModelCatalog,
    installed: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    categories = catalog.categories()
    plans = [
        build_tier_plan(tier, hardware, catalog, installed=installed, categories=categories)
        for tier in tiers_data["tiers"]
    ]
    return {
        "reference_machine": tiers_data.get("reference_machine"),
        "hardware_profile": hardware.get("profile") or {},
        "catalog_version": catalog.version,
        "catalog_updated_at": catalog.updated_at,
        "tiers": plans,
    }