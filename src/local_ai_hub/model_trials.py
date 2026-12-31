"""Onboarding model suggestions, local trial prediction and anonymous upload.

The onboarding finish step offers several text-model configurations across the
four hardware tiers.  Each configuration carries a predicted result derived
from the same planner/estimator used by the rest of the app.  Users can opt in
to testing selected configurations: missing models are downloaded through the
existing deployment engine, then measured with a real streaming Ollama
benchmark.  Test data can optionally be uploaded (anonymised and aggregate-only)
to help calibrate recommendations for other users.
"""

from __future__ import annotations

import json
import platform
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .benchmark import (
    estimate_performance,
    hardware_fingerprint,
    latest_benchmark,
)
from .h3_reference import (
    H3_NVFP4_MEASURED_NOTE,
    H3_RAM16_WARNING,
    h3_variant,
)
from .model_knowledge import (
    enrich_model,
    hardware_profile_rule,
    load_profile_store,
    profile_public_fields,
    sanitize_non_cuda_obj,
)
from .tiers import (
    build_all_tiers,
    display_name_for_model,
    evaluate_model,
    hardware_metrics,
    model_is_recommendable,
)

QWEN_IMAGE_DISPLAY_NAME = "Qwen-Image 2.1 INT8"
TRIAL_STATE_FILENAME = "model_trials.json"

# Explicit informed consent for trial configs that may write to disk
# (``fit.uses_disk_streaming``).  Non-spill tiers never see it.  Keep the
# wording short and plain: one note line plus one short checkbox; no stacked
# SSD/pagefile/write-volume jargon, and no claim that the configuration will
# keep writing to disk.
DISK_SPILL_RISK_DETAIL = "该配置可能写入磁盘并变慢，速度以实际运行情况为准。"
DISK_SPILL_CONSENT_TEXT = "我了解可能写入磁盘并变慢"


def config_uses_disk_streaming(config: Any) -> bool:
    """Return True only when a trial config really relies on disk streaming/pagefile."""

    if not isinstance(config, dict):
        return False
    fit = config.get("fit")
    return isinstance(fit, dict) and fit.get("uses_disk_streaming") is True


def selection_uses_disk_streaming(configs: list[dict[str, Any]]) -> bool:
    """Return True when any selected trial config has a real disk-spill risk."""

    return any(config_uses_disk_streaming(cfg) for cfg in configs)


# Coarse hardware buckets are uploaded instead of raw GPU/CPU/hostname details.
# Only measurements and rounded memory capacities leave the machine.
_ANON_ROW_ALLOWED = (
    "report_id",
    "model_id",
    "tier_id",
    "quant",
    "tokens_per_sec",
    "ttft_s",
    "time_512_s",
    "vram_gb",
    "ram_gb",
    "gpu_key",
    "gpu_label",
    "cpu_only",
    "os_name",
    "app_version",
    "created_at",
)


def _safe_gpu_fields(hardware: dict[str, Any]) -> tuple[str, str]:
    """Return canonical GPU key and display label from probed GPU name only.

    Never accepts serial/UUID/hostname/username/path-like text: anything that
    does not look like a hardware model name is dropped to ``unknown``.
    """

    acc = hardware.get("accelerator") or {}
    raw = str(acc.get("primary_gpu") or "").strip()
    if not raw or acc.get("has_cuda") is False and "cpu" in raw.lower():
        return "cpu", "CPU"
    lowered = raw.lower()
    if any(tok in lowered for tok in ("serial", "uuid", "hostname", "users\\", "users/", "c:\\", "/home/")):
        return "unknown", "unknown"
    cleaned = re.sub(r"[^A-Za-z0-9 +._-]", " ", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()[:64]
    if not cleaned:
        return "unknown", "unknown"
    key = re.sub(r"[^a-z0-9]+", "-", cleaned.lower()).strip("-")[:64] or "unknown"
    return key, cleaned


def _safe_quant(item: dict[str, Any], result: dict[str, Any]) -> str:
    raw = str(item.get("quant") or result.get("quant") or "unknown").strip()
    cleaned = re.sub(r"[^A-Za-z0-9_. +-]", "", raw).strip()[:48]
    return cleaned or "unknown"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def empty_trial_state() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "updated_at": None,
        "run": {
            "id": "",
            "status": "idle",
            "started_at": None,
            "finished_at": None,
            "overall_percent": 0,
            "total": 0,
            "completed": 0,
            "current": None,
            "items": [],
        },
        "upload": {
            "asked": False,
            "consent": None,
            "status": "not_uploaded",
            "message": "",
            "uploaded_at": None,
            "rows": 0,
            "outbox": [],
        },
    }


def normalize_trial_state(raw: Any) -> dict[str, Any]:
    state = empty_trial_state()
    if not isinstance(raw, dict):
        return state
    run = raw.get("run")
    if isinstance(run, dict):
        state["run"].update({k: run.get(k) for k in state["run"] if k in run})
        if not isinstance(state["run"].get("items"), list):
            state["run"]["items"] = []
    upload = raw.get("upload")
    if isinstance(upload, dict):
        state["upload"].update({k: upload.get(k) for k in state["upload"] if k in upload})
        if not isinstance(state["upload"].get("outbox"), list):
            state["upload"]["outbox"] = []
    state["updated_at"] = raw.get("updated_at")
    return state


def load_trial_state(path: Path | str) -> dict[str, Any]:
    file_path = Path(path)
    if not file_path.is_file():
        return empty_trial_state()
    try:
        raw = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_trial_state()
    return normalize_trial_state(raw)


def save_trial_state(path: Path | str, state: dict[str, Any]) -> None:
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    payload = normalize_trial_state(state)
    payload["updated_at"] = _now()
    tmp = file_path.with_suffix(file_path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(file_path)


def predict_text_metrics(
    model: dict[str, Any],
    hardware: dict[str, Any],
    benchmark: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return numeric text-model predictions (tokens/s, TTFT, 512-token time)."""

    metrics = hardware_metrics(hardware)
    vram = float(metrics["vram_gb"] or 0.0)
    ram = float(metrics["ram_gb"] or 0.0)
    cpu_only = metrics["has_cuda"] < 1
    size = max(0.8, float(model.get("size_gb") or 1.0))
    speed = max(0.3, min(1.0, float(model.get("speed_score") or 7.0) / 10.0))

    if benchmark and benchmark.get("tokens_per_sec"):
        tok_s = max(0.01, float(benchmark["tokens_per_sec"]))
        ttft = max(0.0, float(benchmark.get("ttft_s") or 0.0))
        return {
            "tokens_per_sec": round(tok_s, 2),
            "ttft_s": round(ttft, 3),
            "time_512_s": round(512.0 / tok_s + ttft, 1),
            "confidence": "local_verified",
            "confidence_label": "本机已有实测",
            "hardware_summary": f"纯 CPU / {ram:g} GB 内存" if cpu_only else f"{vram:g} GB 显存 / {ram:g} GB 内存",
        }

    vscale = 0.2 if cpu_only else max(0.35, min(2.3, (max(vram, 4.0) / 8.0) ** 0.45))
    tok_s = max(0.1, 78.0 * speed * (1.0 / size) ** 0.62 * (0.16 if cpu_only else vscale))
    ttft = (0.45 + size * 0.12 / max(0.3, vscale)) * (3.0 if cpu_only else 1.0)
    return {
        "tokens_per_sec": round(tok_s, 2),
        "ttft_s": round(ttft, 2),
        "time_512_s": round(512.0 / tok_s + ttft, 1),
        "confidence": "estimated",
        "confidence_label": "理论预测",
        "hardware_summary": f"纯 CPU / {ram:g} GB 内存" if cpu_only else f"{vram:g} GB 显存 / {ram:g} GB 内存",
    }


def resource_label_for_fit(fit: dict[str, Any]) -> tuple[str, str]:
    """Human wording + tone for how a configuration uses VRAM/RAM/SSD."""

    if fit.get("uses_disk_streaming"):
        return "可能写入磁盘（SSD 流式）", "amber"
    if fit.get("fit") == "good" and fit.get("needs_offload"):
        return "内存卸载 · 不写盘", "cyan"
    if fit.get("fit") == "good":
        return "可运行 · 无需卸载", "cyan"
    if fit.get("fit") == "ideal":
        return "全量驻留显存" if fit.get("current_runnable", True) else "可驻留内存", "green"
    if fit.get("fit") == "tight":
        return "资源吃紧", "amber"
    return str(fit.get("fit_label") or "可运行"), "gray"


def _bundle_resource(
    category: str,
    model: dict[str, Any],
    fit: dict[str, Any],
    *,
    write_warning: str = "",
    resource_mode: str = "",
) -> tuple[str, str, str]:
    """Resource label + tone + explanation for a recommended companion model."""

    label, tone = resource_label_for_fit(fit)
    note = ""
    if category == "video" and h3_variant(model) == "nvfp4":
        if write_warning or resource_mode == "ram_spill_16gb":
            warning = write_warning or H3_RAM16_WARNING
            label = "可能写入磁盘（16GB 内存 H3 每镜约 6GB 写盘）"
            tone = "amber"
            note = "MiniMax H3 NVFP4：" + warning
        elif fit.get("uses_disk_streaming"):
            label = "可能写入磁盘（H3 每镜约 6GB 写盘）"
            tone = "amber"
            note = "MiniMax H3 NVFP4：" + H3_RAM16_WARNING
        elif resource_mode == "zero_write_32gb" or (fit.get("fit") == "ideal" and not fit.get("needs_offload")):
            note = H3_NVFP4_MEASURED_NOTE
        else:
            note = f"系统内存流式；{H3_NVFP4_MEASURED_NOTE}"
    elif category == "image" and "qwen-image-2.1" in str(model.get("id") or ""):
        note = str(model.get("quant") or "") + "：" + str(model.get("description") or "")
    elif fit.get("reasons"):
        note = str(fit["reasons"][0])
    return label, tone, note


def _bundle_names(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Return companion models straight from the unified tier plan."""

    bundles: list[dict[str, Any]] = []
    for cat in plan.get("categories") or []:
        category = str(cat.get("category") or "")
        if category not in {"image", "video", "3d"}:
            continue
        primary = cat.get("primary") or {}
        model = primary.get("model") if isinstance(primary, dict) else None
        if not (isinstance(model, dict) and (model.get("name") or model.get("id"))):
            continue
        installed = bool(primary.get("installed"))
        fit = primary.get("fit") or {}
        write_warning = str(primary.get("write_warning") or "")
        resource_mode = str(primary.get("resource_mode") or "")
        label, tone, note = _bundle_resource(
            category,
            model,
            fit,
            write_warning=write_warning,
            resource_mode=resource_mode,
        )
        bundles.append(
            {
                "category": category,
                "model_id": str(model.get("id") or ""),
                "name": display_name_for_model(model, installed=installed),
                "installed": installed,
                "available": True,
                "fit": str(fit.get("fit") or ""),
                "fit_label": str(fit.get("fit_label") or ""),
                "needs_offload": bool(fit.get("needs_offload")),
                "ssd_stream": bool(fit.get("uses_disk_streaming")) or bool(write_warning),
                "write_warning": write_warning,
                "resource_mode": resource_mode,
                "resource_label": label,
                "resource_tone": tone,
                "note": note,
                "generation_characteristics": dict(model.get("generation_characteristics") or {}),
                "generation_summary": str(model.get("generation_summary") or ""),
                "generation_highlight": str(model.get("generation_highlight") or ""),
                "profile_confidence": str(model.get("profile_confidence") or ""),
                "profile_evidence": list(model.get("profile_evidence") or []),
                "profile": profile_public_fields(model),
            }
        )
    return bundles


def _bundle_gaps(plan: dict[str, Any]) -> list[dict[str, Any]]:
    gaps: list[dict[str, Any]] = []
    for cat in plan.get("categories") or []:
        category = str(cat.get("category") or "")
        if category not in {"image", "video", "3d"}:
            continue
        if cat.get("primary"):
            continue
        reason = str(cat.get("note") or "本档暂无已适配的可用主选")
        gaps.append(
            {
                "category": category,
                "name": str(cat.get("name") or category),
                "reason": reason,
                "omitted_due_to_cross_tier_dedupe": list(cat.get("omitted_due_to_cross_tier_dedupe") or []),
            }
        )
    return gaps


def _non_cuda_bundles(
    *,
    core_catalog: Any,
    tier_id: str,
    first_bundle_tier: str,
    hardware: dict[str, Any],
) -> list[dict[str, Any]]:
    """Conservative fallback bundles for AMD/Intel/Apple/CPU.

    Never emits CUDA-only model names.  When no adapted one-click recipe exists
    (notably video) an explicit unavailable entry is returned instead of an
    empty, unexplained bundle section.
    """

    conservative = hardware_profile_rule("non_cuda_conservative", {}) or {}
    allowed = {
        "image": [str(x) for x in (conservative.get("image") or [])],
        "upscale": [str(x) for x in (conservative.get("upscale") or [])],
        "3d": [str(x) for x in (conservative.get("3d") or [])],
        "video": [],
    }
    vendor = str((hardware.get("accelerator") or {}).get("vendor") or "non-cuda").lower()
    backend_note = f"非 CUDA（{vendor}）后端一键链路未适配，展示保守回退；需自行配置对应 ROCm/Vulkan/Metal/CPU 运行环境"
    result: list[dict[str, Any]] = []
    store = load_profile_store()
    for category in ("image", "video", "3d"):
        cat_name = {"image": "图像", "video": "视频", "3d": "3D"}[category]
        if category == "video":
            result.append(
                {
                    "category": category,
                    "model_id": "",
                    "name": "暂无已适配的一键方案",
                    "installed": False,
                    "available": False,
                    "fit": "unavailable",
                    "fit_label": "暂无已适配的一键方案",
                    "needs_offload": False,
                    "ssd_stream": False,
                    "resource_label": "暂无已适配的一键方案",
                    "resource_tone": "gray",
                    "note": (
                        f"{cat_name}：非 CUDA 后端暂无已适配的一键方案，不显示 CUDA 专属视频模型，也不作为可部署候选。"
                    ),
                }
            )
            continue
        model = None
        for mid in allowed.get(category) or []:
            candidate = core_catalog.get(mid)
            if not isinstance(candidate, dict):
                continue
            enriched = enrich_model(candidate)
            if model_is_recommendable(enriched):
                model = enriched
                break
        if not isinstance(model, dict):
            result.append(
                {
                    "category": category,
                    "model_id": "",
                    "name": "暂无已适配的一键方案",
                    "installed": False,
                    "available": False,
                    "fit": "unavailable",
                    "fit_label": "暂无已适配的一键方案",
                    "needs_offload": False,
                    "ssd_stream": False,
                    "resource_label": "暂无已适配的一键方案",
                    "resource_tone": "gray",
                    "note": f"{cat_name}：非 CUDA 后端暂无已适配的一键方案。",
                }
            )
            continue
        if tier_id == first_bundle_tier:
            profile = store.profile_for(model.get("id")) or {}
            result.append(
                {
                    "category": category,
                    "model_id": str(model.get("id") or ""),
                    "name": display_name_for_model(model, installed=False),
                    "installed": False,
                    "available": True,
                    "fit": "degrade",
                    "fit_label": "非 CUDA 保守回退",
                    "needs_offload": False,
                    "ssd_stream": False,
                    "resource_label": "保守回退 · 需自配非 CUDA 后端",
                    "resource_tone": "cyan",
                    "note": backend_note,
                    "generation_characteristics": sanitize_non_cuda_obj(
                        dict(model.get("generation_characteristics") or {})
                    ),
                    "generation_summary": sanitize_non_cuda_obj(str(model.get("generation_summary") or "")),
                    "generation_highlight": sanitize_non_cuda_obj(str(model.get("generation_highlight") or "")),
                    "profile_confidence": str(model.get("profile_confidence") or ""),
                    "profile_evidence": sanitize_non_cuda_obj(list(model.get("profile_evidence") or [])),
                    "profile": sanitize_non_cuda_obj(profile_public_fields(model)) if profile else {},
                }
            )
        else:
            result.append(
                {
                    "category": category,
                    "model_id": "",
                    "name": "本档不重复展示保守回退模型",
                    "installed": False,
                    "available": False,
                    "fit": "omitted",
                    "fit_label": "跨档去重",
                    "needs_offload": False,
                    "ssd_stream": False,
                    "resource_label": "非 CUDA 保守回退（已在前档展示）",
                    "resource_tone": "gray",
                    "note": (
                        f"{cat_name}：非 CUDA 保守回退模型已在「{first_bundle_tier}」档展示，"
                        f"本档不重复凑数；{backend_note}"
                    ),
                }
            )
    return result


def _tier_resource_summary(configs: list[dict[str, Any]]) -> tuple[str, str]:
    """Summarize only the text trial configs actually shown in this tier.

    Companion bundles have their own resource labels and must not leak into
    the tier badge: a full-resident text config with an offloading image
    bundle would otherwise be mislabeled as "部分配置走内存卸载".
    """

    if not configs:
        return "暂无测试配置", "gray"
    total = len(configs)
    fits = [c.get("fit") or {} for c in configs]
    disk_count = sum(1 for fit in fits if fit.get("uses_disk_streaming"))
    if disk_count:
        if disk_count == total:
            return ("全部配置可能写入磁盘" if total > 1 else "可能写入磁盘（SSD 流式）"), "amber"
        return "部分配置可能写入磁盘", "amber"
    offload_count = sum(1 for fit in fits if fit.get("needs_offload"))
    if offload_count:
        if offload_count == total:
            return ("全部配置走内存卸载（不写盘）" if total > 1 else "内存卸载 · 不写盘"), "cyan"
        return "部分配置走内存卸载（不写盘）", "cyan"
    if all(str(fit.get("fit") or "") == "ideal" for fit in fits):
        return ("全部配置全量驻留显存" if total > 1 else "全量驻留显存"), "green"
    if all(str(fit.get("fit") or "") == "good" for fit in fits):
        return ("全部配置可运行 · 无需卸载" if total > 1 else "可运行 · 无需卸载"), "cyan"
    if total > 1:
        return "可运行，部分配置需就近释放资源（不写盘）", "cyan"
    return "可运行，需就近释放资源（不写盘）", "cyan"


def _dedupe_trial_cards(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep each model in only one tier so users compare distinct candidates.

    Reserve the first usable model of every tier in tier order, then distribute
    remaining unique alternatives without repeating any model across tiers.
    """

    used: set[str] = set()
    picks: dict[str, list[dict[str, Any]]] = {}
    for card in cards:
        chosen: list[dict[str, Any]] = []
        for cfg in card.get("configs") or []:
            mid = str(cfg.get("model_id") or "")
            if mid and mid not in used:
                used.add(mid)
                chosen.append(cfg)
                break
        picks[str(card.get("id") or "")] = chosen

    for card in cards:
        bucket = picks[str(card.get("id") or "")]
        for cfg in card.get("configs") or []:
            if len(bucket) >= 3:
                break
            mid = str(cfg.get("model_id") or "")
            if mid and mid not in used:
                used.add(mid)
                bucket.append(cfg)

    deduped: list[dict[str, Any]] = []
    for card in cards:
        configs = picks[str(card.get("id") or "")]
        if not configs:
            continue
        label, tone = _tier_resource_summary(configs)
        warnings = list(card.get("bundle_warnings") or [])
        deduped.append(
            {
                **card,
                "configs": configs,
                "resource_label": label,
                "resource_tone": tone,
                "bundle_warnings": warnings,
            }
        )
    return deduped


def build_trial_options(
    *,
    core_catalog: Any,
    lifecycle_catalog: Any,
    hardware: dict[str, Any],
    installed_map: dict[str, dict[str, Any]],
    tiers_data: dict[str, Any],
    benchmark_records: list[dict[str, Any]],
    recommended_tier: str = "",
    community_stats: dict[str, dict[str, Any]] | None = None,
    last_run: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build per-tier text-model configurations with predicted outcomes.

    Uses the full four-tier planner on the core catalog, then keeps only
    configurations whose model can actually be deployed by the lifecycle
    catalog (i.e. has an Ollama pull source).
    """

    if not isinstance(hardware.get("profile"), dict):
        acc = hardware.get("accelerator") or {}
        memory = hardware.get("memory") or {}
        hardware = {
            **hardware,
            "profile": {
                "vram_gb": round(float(acc.get("vram_total_gb") or 0.0), 1),
                "ram_gb": round(float(memory.get("total_gb") or 0.0), 1),
                "summary": str(hardware.get("summary") or ""),
            },
        }
    fingerprint = hardware_fingerprint(hardware)
    community = community_stats or {}
    metrics = hardware_metrics(hardware)
    is_cuda = bool(metrics["has_cuda"] >= 1)

    # One unified multi-tier plan: per-category primaries are already
    # de-duplicated across tiers and limited to runtime_status=supported.
    all_plans = build_all_tiers(
        tiers_data,
        hardware,
        core_catalog,
        installed=installed_map,
        launch_context=None,
        strategy=None,
        benchmark_records=benchmark_records,
        community_stats=community,
    )
    plans_by_id = {str(plan.get("id") or ""): plan for plan in all_plans.get("tiers") or []}
    pending: list[dict[str, Any]] = []
    used_text_ids: set[str] = set()

    for tier in tiers_data.get("tiers") or []:
        tier_id = str(tier.get("id") or "")
        if not tier_id:
            continue
        plan = plans_by_id.get(tier_id)
        if not isinstance(plan, dict):
            continue
        text_cat = next((c for c in plan.get("categories") or [] if c.get("category") == "text"), None)
        if not text_cat:
            continue
        primary = text_cat.get("primary")
        if not isinstance(primary, dict):
            continue
        model = primary.get("model") or {}
        model_id = str(model.get("id") or "")
        if not model_id or model_id in used_text_ids:
            continue
        life_model = lifecycle_catalog.get(model_id)
        if not isinstance(life_model, dict):
            continue
        ollama = (life_model.get("deploy") or {}).get("ollama") or {}
        pull = str(ollama.get("pull") or "").strip()
        if not pull:
            continue
        fit = dict(primary.get("fit") or {})
        if not fit.get("usable") or fit.get("bold_attempt"):
            continue
        used_text_ids.add(model_id)
        installed = bool(primary.get("installed")) or bool((installed_map.get(model_id) or {}).get("installed"))
        record = latest_benchmark(benchmark_records, model_id, fingerprint)
        prediction = estimate_performance(model, hardware, benchmark=record)
        numeric = predict_text_metrics(model, hardware, benchmark=record)
        resource_label, resource_tone = resource_label_for_fit(fit)
        comm = community.get(model_id)
        overlay = primary.get("evidence_overlay") if isinstance(primary.get("evidence_overlay"), dict) else {}
        config = {
            "id": f"{tier_id}:{model_id}",
            "tier_id": tier_id,
            "tier_name": str(tier.get("name") or tier_id),
            "tier_color": str(tier.get("color") or ""),
            "model_id": model_id,
            "name": str(model.get("name") or model_id),
            "quant": str(model.get("quant") or ""),
            "size_gb": round(float(model.get("size_gb") or 0.0), 2),
            "runtime": "ollama",
            "ollama_model": pull,
            "description": str(model.get("description") or ""),
            "quality_score": float(model.get("quality_score") or 0.0),
            "speed_score": float(model.get("speed_score") or 0.0),
            "installed": installed,
            "downloadable": True,
            "testable": True,
            "runtime_status": "supported",
            "fit": {
                "fit": str(fit.get("fit") or ""),
                "fit_label": str(fit.get("fit_label") or ""),
                "usable": bool(fit.get("usable")),
                "needs_offload": bool(fit.get("needs_offload")),
                "uses_disk_streaming": bool(fit.get("uses_disk_streaming")),
                "resource_label": resource_label,
                "resource_tone": resource_tone,
            },
            "prediction": {
                **numeric,
                "headline": str(prediction.get("headline") or ""),
                "source": str(prediction.get("source") or ""),
                "items": list(prediction.get("items") or []),
            },
            "predicted": {
                "tokens_per_sec": numeric["tokens_per_sec"],
                "ttft_s": numeric["ttft_s"],
                "time_512_s": numeric["time_512_s"],
            },
            "community": comm if isinstance(comm, dict) and comm.get("samples") else None,
            "evidence_overlay": overlay,
            "generation_characteristics": dict(model.get("generation_characteristics") or {}),
            "generation_summary": str(model.get("generation_summary") or ""),
            "generation_highlight": str(model.get("generation_highlight") or ""),
            "profile_confidence": str(model.get("profile_confidence") or ""),
            "profile_evidence": list(model.get("profile_evidence") or []),
            "profile": profile_public_fields(model),
        }
        pending.append(
            {
                "tier": tier,
                "tier_id": tier_id,
                "plan": plan,
                "config": config,
            }
        )

    if not pending:
        return {
            "generated_at": _now(),
            "hardware": {
                "summary": str((hardware.get("profile") or {}).get("summary") or hardware.get("summary") or ""),
                "gpu_name": str((hardware.get("accelerator") or {}).get("primary_gpu") or ""),
                "vram_gb": round(float(metrics["vram_gb"] or 0.0), 1),
                "ram_gb": round(float(metrics["ram_gb"] or 0.0), 1),
                "has_cuda": is_cuda,
                "fingerprint": fingerprint,
            },
            "recommended_tier": recommended_tier,
            "tiers": [],
            "tier_shortage": {
                "available_tiers": 0,
                "requested_tiers": len(tiers_data.get("tiers") or []),
                "reason": "当前硬件没有可一键部署/测试且满足最低资源要求的文本模型；未使用未适配模型或重复模型凑数。",
            },
            "last_run": last_run or empty_trial_state()["run"],
        }

    first_bundle_tier = pending[0]["tier_id"]
    pending_ids = {entry["tier_id"] for entry in pending}
    merge_target = pending[-1]["tier_id"]
    merge_bundles: dict[str, dict[str, Any]] = {}
    for omitted_id, omitted_plan in plans_by_id.items():
        if omitted_id in pending_ids:
            continue
        for bundle in _bundle_names(omitted_plan):
            if not bundle.get("model_id"):
                continue
            merge_bundles.setdefault(str(bundle.get("category") or ""), bundle)
    tier_cards: list[dict[str, Any]] = []
    for entry in pending:
        tier = entry["tier"]
        tier_id = entry["tier_id"]
        plan = entry["plan"]
        config = entry["config"]
        summary = plan.get("summary") or {}
        mode = str(summary.get("resource_mode") or "resident")
        if is_cuda:
            bundles = _bundle_names(plan)
            if tier_id == merge_target and merge_bundles:
                present = {str(b.get("category") or "") for b in bundles if b.get("model_id")}
                for cat_id, extra in merge_bundles.items():
                    if cat_id not in present:
                        bundles.append(extra)
                        present.add(cat_id)
            bundle_gaps = _bundle_gaps(plan)
        else:
            bundles = _non_cuda_bundles(
                core_catalog=core_catalog,
                tier_id=tier_id,
                first_bundle_tier=first_bundle_tier,
                hardware=hardware,
            )
            bundle_gaps = []
        tier_resource_label, tier_resource_tone = _tier_resource_summary([config])
        bundle_warnings: list[str] = []
        for bundle in bundles:
            note = str(bundle.get("note") or "")
            if (
                note
                and (bundle.get("ssd_stream") or bundle.get("needs_offload") or bundle.get("write_warning"))
                and note not in bundle_warnings
            ):
                bundle_warnings.append(note)
        tier_cards.append(
            {
                "id": tier_id,
                "name": str(tier.get("name") or tier_id),
                "english": str(tier.get("english") or ""),
                "tagline": str(tier.get("tagline") or ""),
                "description": (
                    str(tier.get("description") or "")
                    if is_cuda
                    else (
                        "非 CUDA 后端按保守回退评估：视频暂无已适配的一键方案，"
                        "其余品类仅展示保守可用选项（详见配套说明），不套用 CUDA 专属档位描述。"
                    )
                ),
                "color": str(tier.get("color") or ""),
                "recommended": tier_id == recommended_tier,
                "resource_mode": mode,
                "resource_label": tier_resource_label,
                "resource_tone": tier_resource_tone,
                "bundles": bundles,
                "bundle_gaps": bundle_gaps,
                "bundle_warnings": bundle_warnings,
                "configs": [config],
            }
        )

    tier_cards = _dedupe_trial_bundles(tier_cards)
    tier_cards = _dedupe_trial_cards(tier_cards)
    shortage = None
    requested = len(tiers_data.get("tiers") or [])
    if len(tier_cards) < requested:
        shortage = {
            "available_tiers": len(tier_cards),
            "requested_tiers": requested,
            "reason": (
                f"当前硬件按真实 fit、质量与可用性自然选出 {len(tier_cards)} 个彼此不重复的可一键部署/测试文本档位；"
                "候选不足或最优模型与其他档位冲突时宁可减少展示并说明，坚决不硬凑四档，不用次优、未适配或重复模型填充。"
            ),
        }
    return {
        "generated_at": _now(),
        "hardware": {
            "summary": str((hardware.get("profile") or {}).get("summary") or hardware.get("summary") or ""),
            "gpu_name": str((hardware.get("accelerator") or {}).get("primary_gpu") or ""),
            "vram_gb": round(float(metrics["vram_gb"] or 0.0), 1),
            "ram_gb": round(float(metrics["ram_gb"] or 0.0), 1),
            "has_cuda": is_cuda,
            "fingerprint": fingerprint,
        },
        "recommended_tier": recommended_tier,
        "tiers": tier_cards,
        "tier_shortage": shortage,
        "tier_deduplication": all_plans.get("tier_deduplication") or {},
        "last_run": last_run or empty_trial_state()["run"],
    }


def _dedupe_trial_bundles(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop duplicate companion models across tiers and record an explicit gap."""

    seen: dict[str, str] = {}
    out: list[dict[str, Any]] = []
    for card in cards:
        kept: list[dict[str, Any]] = []
        gaps = list(card.get("bundle_gaps") or [])
        tier_name = str(card.get("name") or card.get("id") or "")
        for bundle in card.get("bundles") or []:
            mid = str(bundle.get("model_id") or "")
            if not mid:
                kept.append(bundle)
                continue
            category = str(bundle.get("category") or "")
            key = f"{category}:{mid}"
            if key in seen:
                gaps.append(
                    {
                        "category": category,
                        "name": str(bundle.get("name") or category),
                        "reason": f"该模型已在「{seen[key]}」档推荐，本档为避免跨档重复已省略（不重复凑数）。",
                        "omitted_due_to_cross_tier_dedupe": [mid],
                    }
                )
                continue
            seen[key] = tier_name
            kept.append(bundle)
        out.append({**card, "bundles": kept, "bundle_gaps": gaps})
    return out


def anonymized_upload_rows(
    items: list[dict[str, Any]],
    *,
    hardware: dict[str, Any],
    app_version: str,
    os_name: str | None = None,
) -> list[dict[str, Any]]:
    """Turn completed trial items into privacy-safe benchmark rows.

    Never includes hostname, username, paths, prompt text or generated sample.
    """

    acc = hardware.get("accelerator") or {}
    memory = hardware.get("memory") or {}
    vram = round(float(acc.get("vram_total_gb") or 0.0), 1)
    ram = round(float(memory.get("total_gb") or 0.0), 1)
    cpu_only = not bool(acc.get("has_cuda")) or vram <= 0
    platform_name = str(os_name or platform.system() or "unknown").strip().lower()[:24] or "unknown"
    gpu_key, gpu_label = _safe_gpu_fields(hardware)
    rows: list[dict[str, Any]] = []
    for item in items:
        if str(item.get("status") or "") != "done":
            continue
        result = item.get("result")
        if not isinstance(result, dict) or not result.get("tokens_per_sec"):
            continue
        model_id = str(item.get("model_id") or result.get("model_id") or "").strip()
        if not model_id:
            continue
        row = {
            "report_id": uuid.uuid4().hex,
            "model_id": model_id[:120],
            "tier_id": str(item.get("tier_id") or "")[:24],
            "quant": _safe_quant(item, result),
            "tokens_per_sec": round(max(0.0, float(result["tokens_per_sec"])), 2),
            "ttft_s": round(max(0.0, float(result.get("ttft_s") or 0.0)), 3),
            "time_512_s": round(max(0.0, float(result.get("total_s") or result.get("time_512_s") or 0.0)), 2),
            "vram_gb": vram,
            "ram_gb": ram,
            "gpu_key": gpu_key,
            "gpu_label": gpu_label,
            "cpu_only": cpu_only,
            "os_name": platform_name,
            "app_version": str(app_version or "")[:32],
            "created_at": _now(),
        }
        rows.append({key: row[key] for key in _ANON_ROW_ALLOWED})
    return rows


def _headers(anon_key: str) -> dict[str, str]:
    return {
        "apikey": anon_key,
        "Authorization": f"Bearer {anon_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def fetch_community_stats(
    url: str,
    anon_key: str,
    model_ids: list[str],
    *,
    timeout: float = 1.5,
) -> dict[str, dict[str, Any]]:
    """Fetch aggregate community benchmark stats; silently degrades offline."""

    base = str(url or "").strip().rstrip("/")
    key = str(anon_key or "").strip()
    if not base or not key or not model_ids:
        return {}
    try:
        import httpx

        response = httpx.post(
            f"{base}/rest/v1/rpc/model_benchmark_stats",
            headers=_headers(key),
            json={"p_model_ids": [str(m) for m in model_ids]},
            timeout=timeout,
        )
    except Exception:  # noqa: BLE001 - optional evidence must never block onboarding
        return {}
    if response.status_code >= 400:
        return {}
    try:
        rows = response.json()
    except ValueError:
        return {}
    if not isinstance(rows, list):
        return {}
    stats: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        mid = str(row.get("model_id") or "")
        if not mid:
            continue
        try:
            stats[mid] = {
                "samples": int(row.get("samples") or 0),
                "avg_tokens_per_sec": round(float(row.get("avg_tokens_per_sec") or 0.0), 2),
                "avg_ttft_s": round(float(row.get("avg_ttft_s") or 0.0), 3),
            }
        except (TypeError, ValueError):
            continue
    return stats


def fetch_benchmark_rankings(
    url: str,
    anon_key: str,
    model_ids: list[str],
    *,
    gpu_key: str = "",
    min_samples: int = 3,
    timeout: float = 1.5,
) -> list[dict[str, Any]]:
    """Fetch per-(gpu, RAM bucket, quant, model) community rankings.

    Rows below ``min_samples`` are never returned by the server RPC; this
    function also filters defensively in case a mock/misconfigured backend
    returns tiny samples.
    """

    base = str(url or "").strip().rstrip("/")
    key = str(anon_key or "").strip()
    if not base or not key:
        return []
    threshold = max(3, int(min_samples))
    try:
        import httpx

        response = httpx.post(
            f"{base}/rest/v1/rpc/model_benchmark_rankings",
            headers=_headers(key),
            json={
                "p_model_ids": [str(m) for m in model_ids],
                "p_gpu_key": gpu_key or None,
                "p_min_samples": threshold,
            },
            timeout=timeout,
        )
        if response.status_code >= 400:
            return []
        rows = response.json()
    except Exception:  # noqa: BLE001 - optional community data
        return []
    if not isinstance(rows, list):
        return []
    result: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            samples = int(row.get("samples") or 0)
        except (TypeError, ValueError):
            continue
        if samples < threshold:
            continue
        result.append(
            {
                "model_id": str(row.get("model_id") or ""),
                "gpu_key": str(row.get("gpu_key") or "unknown"),
                "gpu_label": str(row.get("gpu_label") or ""),
                "ram_gb": float(row.get("ram_gb") or 0.0),
                "ram_bucket": str(row.get("ram_bucket") or ""),
                "quant": str(row.get("quant") or "unknown"),
                "samples": samples,
                "avg_tokens_per_sec": round(float(row.get("avg_tokens_per_sec") or 0.0), 2),
                "median_tokens_per_sec": round(float(row.get("median_tokens_per_sec") or 0.0), 2),
                "avg_ttft_s": round(float(row.get("avg_ttft_s") or 0.0), 3),
                "median_ttft_s": round(float(row.get("median_ttft_s") or 0.0), 3),
                "avg_time_512_s": round(float(row.get("avg_time_512_s") or 0.0), 2),
            }
        )
    result.sort(key=lambda item: (-item["avg_tokens_per_sec"], item["model_id"]))
    return result


def post_benchmark_upload(
    url: str,
    anon_key: str,
    rows: list[dict[str, Any]],
    *,
    timeout: float = 8.0,
) -> tuple[bool, str]:
    """Insert anonymised benchmark rows through PostgREST (INSERT-only RLS)."""

    base = str(url or "").strip().rstrip("/")
    key = str(anon_key or "").strip()
    if not base or not key:
        return False, "尚未配置上传服务器（Supabase）"
    if not rows:
        return False, "没有可上传的实测结果"
    safe_rows = [{k: row.get(k) for k in _ANON_ROW_ALLOWED} for row in rows if isinstance(row, dict)]
    try:
        import httpx

        response = httpx.post(
            f"{base}/rest/v1/model_benchmarks",
            headers={**_headers(key), "Prefer": "return=minimal"},
            json=safe_rows,
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"上传失败：{str(exc)[:160]}"
    if response.status_code in {200, 201, 204}:
        return True, f"已匿名上传 {len(safe_rows)} 条实测结果，感谢帮助其他用户优化模型选择"
    detail = ""
    try:
        data = response.json()
        if isinstance(data, dict):
            detail = str(data.get("message") or data.get("error") or data.get("code") or "")
    except ValueError:
        detail = response.text[:160]
    return False, f"上传失败（HTTP {response.status_code}）：{detail[:160]}"


def evaluate_config_in_tier(model: dict[str, Any], hardware: dict[str, Any], tier: dict[str, Any]) -> dict[str, Any]:
    """Small convenience wrapper used by tests/diagnostics."""

    return evaluate_model(model, hardware, tier)
