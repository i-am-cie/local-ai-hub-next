"""Hardware upgrade simulator: compare current vs hypothetical VRAM / RAM."""

from __future__ import annotations

import copy
from typing import Any

from .catalog import ModelCatalog, is_local_only
from .recommendation_strategy import normalize_strategy
from .tiers import (
    TIER_ORDER,
    build_tier_plan,
    evaluate_model,
    hardware_metrics,
)


def _simulated_hardware(hardware: dict[str, Any], vram_gb: float, ram_gb: float) -> dict[str, Any]:
    sim = copy.deepcopy(hardware)
    acc = sim.setdefault("accelerator", {})
    memory = sim.setdefault("memory", {})
    memory["total_gb"] = round(float(ram_gb), 2)
    # Simulated machine is assumed to be freshly booted: ~80% RAM available.
    memory["available_gb"] = round(float(ram_gb) * 0.8, 2)
    memory["used_percent"] = 20.0
    if vram_gb > 0:
        acc["has_cuda"] = True
        acc["cuda_supported"] = True
        acc["backend"] = "cuda"
        acc["vendor"] = "nvidia"
        acc["vram_total_gb"] = round(float(vram_gb), 2)
        acc["vram_free_gb"] = round(float(vram_gb) * 0.94, 2)
        acc["primary_gpu"] = f"模拟显卡 {float(vram_gb):g} GB"
        acc["note"] = None
        gpus = sim.get("gpus")
        if isinstance(gpus, list) and gpus:
            primary_idx = max(
                range(len(gpus)),
                key=lambda i: (
                    gpus[i].get("vendor") == "nvidia",
                    float(gpus[i].get("vram_total_gb") or 0.0),
                ),
            )
            gpus[primary_idx]["vendor"] = "nvidia"
            gpus[primary_idx]["vram_total_gb"] = round(float(vram_gb), 2)
            gpus[primary_idx]["vram_free_gb"] = round(float(vram_gb) * 0.94, 2)
        else:
            sim["gpus"] = [
                {
                    "index": 0,
                    "name": acc["primary_gpu"],
                    "vendor": "nvidia",
                    "vram_total_gb": round(float(vram_gb), 2),
                    "vram_free_gb": round(float(vram_gb) * 0.94, 2),
                }
            ]
        rounded = int(round(float(vram_gb)))
        acc["multi_gpu"] = {
            "count": 1,
            "vendors": ["nvidia"],
            "total_vram_gb": round(float(vram_gb), 2),
            "single_gpu_max_vram_gb": round(float(vram_gb), 2),
            "layer_split_available": False,
            "tensor_parallel_available": False,
            "note": f"模拟单卡：规划按 {float(vram_gb):g} GB 显存计算",
        }
        sim["backends"] = ["cuda", "cpu"]
        profile_label = f"{rounded}GB 模拟配置"
    else:
        acc["has_cuda"] = False
        acc["cuda_supported"] = False
        acc["backend"] = "cpu"
        acc["vram_total_gb"] = 0.0
        acc["vram_free_gb"] = 0.0
        acc["primary_gpu"] = "模拟纯 CPU"
        acc["note"] = "模拟配置未分配独立显存：按 CPU 模式规划"
        sim["gpus"] = []
        sim["backends"] = ["cpu"]
        acc["multi_gpu"] = {
            "count": 0,
            "vendors": [],
            "total_vram_gb": 0.0,
            "single_gpu_max_vram_gb": 0.0,
            "layer_split_available": False,
            "tensor_parallel_available": False,
            "note": "模拟纯 CPU 配置",
        }
        profile_label = "纯 CPU 模拟配置"
    sim["profile"] = {
        "vram_gb": round(float(vram_gb), 1),
        "ram_gb": round(float(ram_gb), 1),
        "label": profile_label,
        "summary": f"{profile_label} · {float(vram_gb):g} GB 显存 · {float(ram_gb):g} GB 内存",
    }
    return sim


def _runnable_models(
    hardware: dict[str, Any],
    tiers_data: dict[str, Any],
    catalog: ModelCatalog,
    installed: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Return models usable in at least one tier they are tagged for."""

    tiers_by_id = {str(t["id"]): t for t in tiers_data.get("tiers") or []}
    result: dict[str, dict[str, Any]] = {}
    for model in catalog.models():
        tags = [tid for tid in TIER_ORDER if tid in (model.get("tier_tags") or [])]
        if not tags:
            tags = ["balanced"]
        local = installed.get(model["id"]) or {}
        if is_local_only(model) and not local.get("installed"):
            continue
        usable = False
        for tid in tags:
            tier_cfg = tiers_by_id.get(tid)
            if tier_cfg is None:
                continue
            fit = evaluate_model(model, hardware, tier_cfg, installed=local)
            if fit.get("usable"):
                usable = True
                break
        if usable:
            result[str(model["id"])] = model
    return result


def _primary_map(
    plan: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    mapping: dict[str, dict[str, Any]] = {}
    for cat in plan.get("categories") or []:
        primary = cat.get("primary")
        model = (primary or {}).get("model") if primary else None
        mapping[str(cat.get("category") or "")] = {
            "category": str(cat.get("category") or ""),
            "name": str(cat.get("name") or cat.get("category") or ""),
            "model_id": str(model.get("id") or "") if model else None,
            "model_name": str(model.get("name") or model.get("id") or "—") if model else None,
            "size_gb": float(model.get("size_gb") or 0.0) if model else None,
        }
    return mapping


def _snapshot(
    hardware: dict[str, Any],
    tiers_data: dict[str, Any],
    catalog: ModelCatalog,
    installed: dict[str, dict[str, Any]],
    launch_context: dict[str, str] | None,
    strategy_id: str,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    metrics = hardware_metrics(hardware)
    runnable = _runnable_models(hardware, tiers_data, catalog, installed)
    balanced_tier = next((t for t in tiers_data["tiers"] if t.get("id") == "balanced"), tiers_data["tiers"][0])
    plan = build_tier_plan(
        balanced_tier,
        hardware,
        catalog,
        installed=installed,
        launch_context=launch_context,
        strategy=strategy_id,
    )
    primaries = _primary_map(plan)
    max_size = max((float(m.get("size_gb") or 0.0) for m in runnable.values()), default=0.0)
    summary = {
        "vram_gb": round(float(metrics["vram_gb"] or 0.0), 2),
        "ram_gb": round(float(metrics["ram_gb"] or 0.0), 2),
        "has_cuda": bool(metrics["has_cuda"] >= 1),
        "runnable_count": len(runnable),
        "max_model_gb": round(max_size, 2),
        "covered_categories": sum(1 for p in plan.get("categories") or [] if p.get("primary")),
        "current_runnable_categories": int((plan.get("summary") or {}).get("current_runnable_categories") or 0),
        "label": str((hardware.get("profile") or {}).get("label") or ""),
    }
    return summary, runnable, primaries


def simulate_hardware_upgrade(
    tiers_data: dict[str, Any],
    hardware: dict[str, Any],
    catalog: ModelCatalog,
    installed: dict[str, dict[str, Any]] | None,
    *,
    vram_gb: float,
    ram_gb: float,
    strategy: str | None = None,
    launch_context: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compare runnable models and category picks before/after an upgrade."""

    installed = installed or {}
    strategy_id = normalize_strategy(strategy)
    sim_hw = _simulated_hardware(hardware, vram_gb, ram_gb)
    before, before_models, before_picks = _snapshot(
        hardware, tiers_data, catalog, installed, launch_context, strategy_id
    )
    after, after_models, after_picks = _snapshot(sim_hw, tiers_data, catalog, installed, launch_context, strategy_id)
    newly_ids = [mid for mid in after_models if mid not in before_models]
    lost_ids = [mid for mid in before_models if mid not in after_models]
    newly: list[dict[str, Any]] = [
        {
            "id": mid,
            "name": str(after_models[mid].get("name") or mid),
            "category": str(after_models[mid].get("category") or ""),
            "size_gb": round(float(after_models[mid].get("size_gb") or 0.0), 2),
        }
        for mid in newly_ids
    ]
    newly.sort(key=lambda item: (-float(item["size_gb"]), str(item["id"])))
    changes: list[dict[str, Any]] = []
    for cat_id, before_pick in before_picks.items():
        after_pick = after_picks.get(cat_id) or {}
        before_id = (before_pick or {}).get("model_id")
        after_id = after_pick.get("model_id")
        if before_id != after_id:
            changes.append(
                {
                    "category": cat_id,
                    "name": (after_pick or before_pick or {}).get("name") or cat_id,
                    "before_id": before_id,
                    "before_name": (before_pick or {}).get("model_name"),
                    "after_id": after_id,
                    "after_name": after_pick.get("model_name"),
                }
            )
    return {
        "baseline": {**before, "model_ids": sorted(before_models)},
        "target": {
            **after,
            "simulated_vram_gb": round(float(vram_gb), 2),
            "simulated_ram_gb": round(float(ram_gb), 2),
        },
        "delta_runnable": after["runnable_count"] - before["runnable_count"],
        "delta_max_model_gb": round(after["max_model_gb"] - before["max_model_gb"], 2),
        "newly_runnable": newly,
        "no_longer_runnable": lost_ids,
        "category_changes": changes,
        "unchanged": not newly and not lost_ids and not changes,
        "note": "模拟结果基于当前模型目录与已安装模型；可用显存/内存按整机总容量重新估算，不代表真实购买建议。",
    }
