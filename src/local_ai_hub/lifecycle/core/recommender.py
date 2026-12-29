"""Hardware-aware model evaluation and deployment planning."""

from __future__ import annotations

import contextlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.core.catalog import ModelCatalog
from local_ai_hub.lifecycle.core.hardware import HardwareSnapshot, pick_data_disk

FIT_ORDER = {"ideal": 3, "good": 2, "tight": 1, "extreme": 1, "insufficient": 0}
FIT_LABELS = {
    "ideal": "极佳适配",
    "good": "可用",
    "tight": "吃紧",
    "extreme": "大胆尝试 · 可能无法运行",
    "insufficient": "不满足",
}
FIT_WEIGHTS = {"ideal": 1.0, "good": 0.88, "tight": 0.62, "extreme": 0.4, "insufficient": 0.0}

# Compatibility levels layered on top of fit (additive, old fields unchanged):
# supported = 真支持，可直接走加速路线；degraded = 可降级运行（CPU/部分卸载）；
# unsupported = 当前硬件不满足该品类，不应推荐一键部署。
COMPATIBILITY_LABELS = {
    "supported": "可直接运行",
    "degraded": "可降级运行",
    "unsupported": "当前硬件不满足",
}

# Hardware figures are marketed-class values (16 GB RAM shows as 15.7 GB,
# 8 GB VRAM as 7.96 GB); allow a small tolerance when comparing against spec.
VRAM_TOLERANCE_GB = 0.25
RAM_TOLERANCE_GB = 0.5

# Network throughput assumptions used only for time estimates.
ASSUMED_DOWNLOAD_MBPS = 25.0
PER_MODEL_OVERHEAD_MINUTES = 2.0


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _model_brief(model: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "id",
        "name",
        "category",
        "vendor",
        "params_b",
        "quant",
        "size_gb",
        "min_vram_gb",
        "recommended_vram_gb",
        "min_ram_gb",
        "recommended_ram_gb",
        "min_disk_gb",
        "license",
        "runtime",
        "capabilities",
        "tags",
        "description",
        "highlights",
        "quality_score",
        "speed_score",
        "release",
        "support_level",
        "source_url",
        "source_type",
        "uncensored",
        "community_pick",
        "community_note",
        "community_links",
        "workbench",
    )
    return {k: model.get(k) for k in keys if k in model}


class Recommender:
    def __init__(self, catalog: ModelCatalog, paths: AppPaths | None = None):
        self.catalog = catalog
        self.paths = paths

    # ------------------------------------------------------------- evaluation
    def evaluate_model(
        self,
        model: dict[str, Any],
        hardware: HardwareSnapshot,
        disk_free_gb: float | None = None,
        *,
        allow_bold: bool = False,
    ) -> dict[str, Any]:
        vram = float(hardware.accelerator.get("vram_total_gb") or 0.0)
        vram_free = float(hardware.accelerator.get("vram_free_gb") or 0.0)
        has_cuda = bool(hardware.accelerator.get("has_cuda"))
        ram = float(hardware.memory.get("total_gb") or 0.0)
        # When neither GPU nor memory could be probed, any "ideal/good" badge
        # would be a fabricated promise.  Keep the fit key for compatibility
        # but downgrade the human label so the UI never overstates suitability.
        hardware_known = bool((has_cuda and vram > 0) or ram > 0)
        vram_eff = vram + VRAM_TOLERANCE_GB if vram > 0 else 0.0
        ram_eff = ram + RAM_TOLERANCE_GB
        if disk_free_gb is None:
            disks = hardware.disks or []
            if self.paths is not None:
                chosen = pick_data_disk(disks, self.paths.data_dir)
            else:
                chosen = max(disks, key=lambda d: d.get("free_gb", 0)) if disks else None
            disk_free_gb = float((chosen or {}).get("free_gb") or 0.0)

        min_vram = float(model.get("min_vram_gb") or 0)
        rec_vram = float(model.get("recommended_vram_gb") or min_vram)
        min_ram = float(model.get("min_ram_gb") or 0)
        rec_ram = float(model.get("recommended_ram_gb") or min_ram)
        min_disk = float(model.get("min_disk_gb") or model.get("size_gb") or 0)
        runtime = model.get("runtime")
        deploy_spec = (model.get("deploy") or {}).get(runtime or "", {}) or {}
        needs_custom_nodes = bool(deploy_spec.get("custom_nodes"))

        reasons: list[str] = []
        warnings: list[str] = []
        fit = "insufficient"
        bold_attempt = False
        bold_label = ""

        disk_ok = disk_free_gb >= min_disk
        if not disk_ok:
            reasons.append(f"磁盘剩余 {disk_free_gb:.1f} GB，低于最低需求 {min_disk:.1f} GB")
        elif not has_cuda or vram <= 0:
            # CPU-only path: only text models are practical.
            if runtime == "ollama":
                if ram_eff >= rec_ram:
                    fit = "good"
                    reasons.append(f"无可用 GPU，可用 CPU + {ram:.1f} GB 内存推理（速度慢于 GPU）")
                    reasons.append(f"内存 {ram:.1f} GB ≥ 推荐 {rec_ram:g} GB")
                elif ram_eff >= min_ram:
                    fit = "tight"
                    reasons.append(f"内存 {ram:.1f} GB 仅达到最低需求 {min_ram:g} GB，CPU 推理速度较慢")
            else:
                reasons.append("该品类需要 GPU 加速，当前未检测到可用的 CUDA GPU")
        elif vram_eff >= rec_vram and ram_eff >= rec_ram:
            fit = "ideal"
            reasons.append(f"显存 {vram:.1f} GB ≥ 推荐 {rec_vram:g} GB")
            reasons.append(f"内存 {ram:.1f} GB ≥ 推荐 {rec_ram:g} GB")
        elif vram_eff >= min_vram and ram_eff >= min_ram:
            fit = "good"
            reasons.append(f"显存 {vram:.1f} GB 满足最低需求 {min_vram:g} GB（推荐 {rec_vram:g} GB）")
            reasons.append(f"内存 {ram:.1f} GB 满足最低需求 {min_ram:g} GB")
        elif ram_eff >= rec_ram and runtime in {"ollama", "python"}:
            fit = "tight"
            reasons.append(f"显存 {vram:.1f} GB 不足，可依赖 {ram:.1f} GB 内存做部分卸载，速度受限")
        else:
            reasons.append(
                f"显存 {vram:.1f} GB / 内存 {ram:.1f} GB 低于最低需求（显存 {min_vram:g} GB / 内存 {min_ram:g} GB）"
            )

        # 榨干档不因显存/内存紧就直接判不可用：保留“大胆上”的候选，按真实瓶颈标注。
        # 磁盘不足、无 CUDA 的媒体品类仍然如实判不满足，不放行。
        if fit == "insufficient" and allow_bold and has_cuda and vram > 0 and disk_ok:
            bold_attempt = True
            fit = "extreme"
            if ram_eff < min_ram:
                bold_label = "内存不足，可能写入磁盘（大胆尝试，可能无法运行）"
                warnings.append(
                    "榨干档保留大胆尝试候选：内存不足，可能写入磁盘并可能无法运行；请确保页面文件位于高速 SSD 并留足空间"
                )
            else:
                bold_label = "显存不足，可能无法运行（大胆尝试）"
                warnings.append(
                    "榨干档保留大胆尝试候选：显存不足，可能无法运行；请先关闭占用显存/内存的后台程序，失败属预期"
                )
            reasons.append(bold_label)

        if fit not in {"insufficient"} and has_cuda and vram_free and vram_free < min_vram:
            warnings.append(f"当前空闲显存仅 {vram_free:.1f} GB（低于最低需求 {min_vram:g} GB），请先释放显存占用")
        if fit != "insufficient" and disk_free_gb < float(model.get("size_gb") or 0) * 1.5:
            warnings.append(f"磁盘余量偏紧：剩余 {disk_free_gb:.1f} GB，模型约 {model.get('size_gb', 0)} GB")
        if fit != "insufficient" and needs_custom_nodes:
            warnings.append("部署时需要额外安装 ComfyUI 自定义节点（平台会自动处理）")

        quality = float(model.get("quality_score") or 0)
        speed = float(model.get("speed_score") or 0)
        base = quality * 0.72 + speed * 0.18 + (0.1 if model.get("support_level") == "ready" else 0.0)
        score = round(base * FIT_WEIGHTS.get(fit, 0.0), 2)

        # Map fit onto the supported / degraded / unsupported compatibility level.
        # A CUDA card with a workable fit is "supported"; CPU-only or partial
        # offload fits are "degraded"; anything below the minimum is "unsupported".
        if fit == "insufficient":
            compatibility = "unsupported"
            degrade_note = reasons[0] if reasons else "当前硬件不满足最低需求"
        elif fit == "extreme":
            compatibility = "degraded"
            degrade_note = bold_label or "榨干档大胆尝试：显存/内存吃紧，可能无法运行"
        elif fit == "tight" or not has_cuda:
            compatibility = "degraded"
            if not has_cuda:
                degrade_note = "无可用 GPU 加速，按 CPU + 内存推理，速度慢于 GPU"
            else:
                degrade_note = "显存/内存吃紧，依赖部分卸载运行，速度受限"
        else:
            compatibility = "supported"
            degrade_note = ""

        return {
            "fit": fit,
            "fit_label": (
                "适配未确认（未检测到硬件）"
                if not hardware_known
                else (bold_label or FIT_LABELS[fit])
            ),
            "bold_attempt": bold_attempt,
            "score": score,
            "hardware_known": hardware_known,
            "reasons": reasons,
            "warnings": warnings,
            "usable": fit != "insufficient",
            "needs_custom_nodes": needs_custom_nodes,
            # Additive compatibility mapping; existing callers keep the keys above.
            "compatibility": compatibility,
            "compatibility_label": COMPATIBILITY_LABELS[compatibility],
            "degrade_note": degrade_note,
        }

    def evaluate_all(self, hardware: HardwareSnapshot, disk_free_gb: float | None = None) -> list[dict[str, Any]]:
        results = []
        for model in self.catalog.models():
            evaluation = self.evaluate_model(model, hardware, disk_free_gb)
            results.append(
                {
                    "model": _model_brief(model),
                    **evaluation,
                }
            )
        return results

    # ------------------------------------------------------------- build plan
    def build_plan(
        self,
        hardware: HardwareSnapshot,
        toolchain: list[dict[str, Any]] | None = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        disks = hardware.disks or []
        chosen_disk = (
            pick_data_disk(disks, self.paths.data_dir) if self.paths is not None else (disks[0] if disks else None)
        )
        disk_free = float((chosen_disk or {}).get("free_gb") or 0.0)

        evaluations = self.evaluate_all(hardware, disk_free)
        by_category: dict[str, list[dict[str, Any]]] = {}
        for item in evaluations:
            by_category.setdefault(item["model"]["category"], []).append(item)

        category_plans: list[dict[str, Any]] = []
        total_download = 0.0
        chosen_count = 0
        for category in self.catalog.categories():
            cid = category["id"]
            items = by_category.get(cid, [])
            feasible = [i for i in items if i["usable"]]
            # Default recommendations always prefer official models; community
            # uncensored variants remain selectable in the catalog and only become
            # a fallback primary when no official model fits the hardware.
            feasible.sort(
                key=lambda i: (
                    i["model"].get("source_type") != "community",
                    FIT_ORDER[i["fit"]],
                    not i.get("needs_custom_nodes", False),
                    i["score"],
                    i["model"].get("quality_score", 0),
                ),
                reverse=True,
            )
            infeasible = [i for i in items if not i["usable"]]
            infeasible.sort(key=lambda i: (i["score"], i["model"].get("recommended_vram_gb", 0)), reverse=True)
            primary = feasible[0] if feasible else None
            alternatives = feasible[1:4]
            if primary:
                total_download += float(primary["model"].get("size_gb") or 0)
                chosen_count += 1
            category_plans.append(
                {
                    "category": cid,
                    "name": category.get("name"),
                    "name_en": category.get("name_en"),
                    "icon": category.get("icon"),
                    "description": category.get("description"),
                    "primary": primary,
                    "alternatives": alternatives,
                    "nearest_infeasible": infeasible[:2],
                    "note": None if primary else "当前硬件下该品类没有可运行的模型，可查看「不满足」列表了解硬件差距",
                }
            )

        warnings: list[str] = list(hardware.recommendations_hint)
        if hardware.accelerator.get("has_cuda") and (hardware.accelerator.get("vram_utilization_percent") or 0) > 60:
            util = hardware.accelerator.get("vram_utilization_percent")
            warnings.append(f"检测到显存已占用 {util}%，部署与推理前建议关闭占用显存的程序")
        if disk_free and disk_free < 30:
            warnings.append(f"数据盘剩余空间 {disk_free:.1f} GB，部署多个模型前建议清理磁盘")

        est_minutes = 0.0
        if total_download > 0:
            est_minutes = total_download * 1024 / ASSUMED_DOWNLOAD_MBPS / 60 + PER_MODEL_OVERHEAD_MINUTES * chosen_count

        plan = {
            "plan_id": f"plan-{uuid.uuid4().hex[:10]}",
            "generated_at": _now_iso(),
            "hardware": hardware.to_dict(),
            "tier": hardware.tier,
            "tier_label": hardware.tier_label,
            "summary": (
                f"{hardware.tier_label}设备：已为 {chosen_count}/{len(category_plans)} 个模型品类生成适配方案，"
                f"预计下载 {total_download:.1f} GB"
            ),
            "categories": category_plans,
            "toolchain": toolchain or [],
            "toolchain_advice": [
                f"缺少 {t['name']}：{t['install_hint'] or t['detail']}"
                for t in (toolchain or [])
                if t.get("status") == "missing"
            ],
            "warnings": list(dict.fromkeys(warnings)),
            "estimated_total_download_gb": round(total_download, 2),
            "estimated_minutes": round(est_minutes, 1),
            "assumptions": [
                f"下载速度按 {ASSUMED_DOWNLOAD_MBPS:g} MB/s 估算，实际耗时取决于网络与镜像源",
                "显存适配基于显卡总显存；若当前显存被占用，部署前需先释放",
                "标注「实验性」的模型其工作流可能需要额外自定义节点或手动调整",
            ],
            "data_disk": chosen_disk,
        }
        if persist and self.paths is not None:
            with contextlib.suppress(OSError):
                self.paths.last_plan_file.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
        return plan

    # ---------------------------------------------------------- helper: fit map
    def fit_map(self, hardware: HardwareSnapshot, disk_free_gb: float | None = None) -> dict[str, dict[str, Any]]:
        """Map model_id -> short evaluation for catalog badges."""

        result: dict[str, dict[str, Any]] = {}
        for item in self.evaluate_all(hardware, disk_free_gb):
            mid = item["model"]["id"]
            result[mid] = {
                "fit": item["fit"],
                "fit_label": item["fit_label"],
                "hardware_known": item.get("hardware_known", True),
                "score": item["score"],
                "usable": item["usable"],
                "reasons": item["reasons"],
                "warnings": item["warnings"],
                "needs_custom_nodes": item.get("needs_custom_nodes", False),
                "compatibility": item["compatibility"],
                "compatibility_label": item["compatibility_label"],
                "degrade_note": item["degrade_note"],
            }
        return result
