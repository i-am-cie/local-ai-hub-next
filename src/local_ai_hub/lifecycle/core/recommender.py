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


def _snapshot_hw_dict(hardware: HardwareSnapshot, disk_free_gb: float | None = None) -> dict[str, Any]:
    """Convert a lifecycle HardwareSnapshot to the canonical tiers hardware dict."""

    hw_dict: dict[str, Any] = {
        "accelerator": dict(hardware.accelerator or {}),
        "memory": dict(hardware.memory or {}),
        "gpus": list(hardware.gpus or []),
        "disks": list(hardware.disks or []),
        "cpu": dict(hardware.cpu or {}),
        "os": hardware.os_name,
    }
    if disk_free_gb is not None:
        hw_dict["data_disk"] = {"free_gb": float(disk_free_gb), "name": "lifecycle-disk"}
    elif hardware.disks:
        chosen = max(hardware.disks, key=lambda d: float(d.get("free_gb") or 0.0))
        hw_dict["data_disk"] = dict(chosen)
    return hw_dict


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
        "runtime_status",
        "runtime_ready",
        "generation_summary",
        "generation_characteristics",
        "generation_highlight",
        "profile_confidence",
        "profile_evidence",
        "profile",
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
        """Evaluate via the single canonical tier evaluator (no separate fit math).

        HardwareSnapshot is converted to the same dict shape used by tiers,
        personalized advice, onboarding and model trials; scoring, min-RAM /
        min-VRAM filtering and profile evidence all come from that engine.
        """
        from local_ai_hub.model_knowledge import enrich_model
        from local_ai_hub.tiers import canonical_evaluation_tier
        from local_ai_hub.tiers import evaluate_model as canonical_evaluate_model
        from local_ai_hub.tiers import hardware_metrics as canonical_hardware_metrics

        hw_dict = _snapshot_hw_dict(hardware, disk_free_gb)
        metrics = canonical_hardware_metrics(hw_dict)
        hardware_known = bool((metrics["has_cuda"] >= 1 and metrics["vram_gb"] > 0) or metrics["ram_gb"] > 0)
        enriched = enrich_model(model)
        result = canonical_evaluate_model(enriched, hw_dict, canonical_evaluation_tier(), installed=None)
        fit = str(result.get("fit") or "insufficient")
        bold_attempt = bool(result.get("bold_attempt"))
        if bold_attempt and not allow_bold and fit == "extreme":
            # 非榨干档不启用大胆尝试：调用方要求保守评估时按不满足处理。
            fit = "insufficient"
            bold_attempt = False
            result = dict(result)
            result["fit"] = "insufficient"
            result["usable"] = False
            result["bold_attempt"] = False
            result.setdefault("reasons", [])
            result["reasons"] = list(result.get("reasons") or []) + [
                "当前档位不启用大胆尝试候选；仅在榨干档允许查看带风险的尝试项"
            ]
        runtime = model.get("runtime")
        deploy_spec = (model.get("deploy") or {}).get(runtime or "", {}) or {}
        needs_custom_nodes = bool(deploy_spec.get("custom_nodes"))
        reasons = list(result.get("reasons") or [])
        warnings = list(result.get("warnings") or [])
        acc = hw_dict.get("accelerator") or {}
        vram_total_live = float(acc.get("vram_total_gb") or 0.0)
        vram_free_live = acc.get("vram_free_gb")
        if (
            metrics["has_cuda"] >= 1
            and vram_total_live > 0
            and vram_free_live is not None
            and float(vram_free_live) < max(2.0, vram_total_live * 0.45)
            and not any("空闲显存" in str(w) for w in warnings)
        ):
            warnings.append(
                f"当前空闲显存偏低（空闲 {float(vram_free_live):g} GB / 共 {vram_total_live:g} GB），"
                "运行前请关闭浏览器硬件加速、游戏和 ComfyUI 等占用显存的程序"
            )
        if needs_custom_nodes and fit != "insufficient":
            warnings.append("部署时需要额外安装 ComfyUI 自定义节点（平台会自动处理）")
        quality = float(model.get("quality_score") or 0)
        speed = float(model.get("speed_score") or 0)
        base = quality * 0.72 + speed * 0.18 + (0.1 if model.get("support_level") == "ready" else 0.0)
        score = round(base * FIT_WEIGHTS.get(fit, 0.0), 2)
        if fit == "insufficient":
            compatibility = "unsupported"
            degrade_note = reasons[0] if reasons else "当前硬件不满足最低需求"
        elif fit == "extreme":
            compatibility = "degraded"
            degrade_note = str(result.get("fit_label") or "榨干档大胆尝试：显存/内存吃紧，可能无法运行")
        elif fit == "tight" or metrics["has_cuda"] < 1:
            compatibility = "degraded"
            degrade_note = (
                "无可用 GPU 加速，按 CPU + 内存推理，速度慢于 GPU"
                if metrics["has_cuda"] < 1
                else "显存/内存吃紧，依赖部分卸载运行，速度受限"
            )
        else:
            compatibility = "supported"
            degrade_note = ""
        fit_label = FIT_LABELS.get(fit, "不满足")
        if not hardware_known:
            fit_label = "适配未确认（未检测到硬件）"
        elif fit == "ideal":
            fit_label = str(result.get("fit_label") or "可驻留内存") if metrics["has_cuda"] < 1 else "极佳适配"
        elif fit == "good":
            fit_label = "可用"
        elif fit == "tight":
            fit_label = "吃紧"
        elif fit == "extreme":
            fit_label = str(result.get("fit_reason_label") or "大胆尝试 · 可能无法运行")
        return {
            "fit": fit,
            "fit_label": fit_label,
            "bold_attempt": bold_attempt,
            "score": score,
            "hardware_known": hardware_known,
            "reasons": reasons,
            "warnings": warnings,
            "usable": bool(result.get("usable")) and (fit != "insufficient" or bool(allow_bold and bold_attempt)),
            "needs_custom_nodes": needs_custom_nodes,
            "compatibility": compatibility,
            "compatibility_label": COMPATIBILITY_LABELS[compatibility],
            "degrade_note": degrade_note,
            "canonical_fit": result,
            "profile": {
                "runtime_status": enriched.get("runtime_status"),
                "generation_summary": enriched.get("generation_summary"),
                "generation_characteristics": enriched.get("generation_characteristics"),
                "profile_confidence": enriched.get("profile_confidence"),
            },
        }

    def evaluate_all(self, hardware: HardwareSnapshot, disk_free_gb: float | None = None) -> list[dict[str, Any]]:
        from local_ai_hub.model_knowledge import enrich_model
        from local_ai_hub.tiers import model_is_recommendable

        results = []
        for model in self.catalog.models():
            if not model_is_recommendable(model):
                continue
            enriched = enrich_model(model)
            evaluation = self.evaluate_model(enriched, hardware, disk_free_gb)
            results.append(
                {
                    "model": _model_brief(enriched),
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
            from local_ai_hub.tiers import candidate_priority_key

            hw_dict = _snapshot_hw_dict(hardware, disk_free)

            def _feasible_key(item: dict[str, Any], _cid: str = cid, _hw: dict[str, Any] = hw_dict) -> tuple[Any, ...]:
                fit_dict = item.get("canonical_fit") or {}
                return (
                    1 if item["model"].get("source_type") == "community" else 0,
                    0 if item["usable"] else 1,
                    candidate_priority_key(_cid, item["model"], fit_dict, _hw),
                )

            feasible.sort(key=_feasible_key)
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
