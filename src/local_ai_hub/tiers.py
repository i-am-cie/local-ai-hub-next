"""Four-tier (轻松 / 中等 / 吃力 / 榨干) hardware-aware planning."""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path
from typing import Any

from .catalog import ModelCatalog, is_local_only
from .model_knowledge import (
    enrich_model,
    evidence_overlay_for,
    load_profile_store,
    profile_public_fields,
)
from .recommendation_strategy import (
    DEFAULT_STRATEGY,
    candidate_sort_key,
    normalize_strategy,
    score_candidate,
    strategy_info,
)

TIER_ORDER = ("easy", "balanced", "hard", "extreme")
# Higher is better. "tight" must outrank "extreme" so a hard-tier plan never
# prefers an SSD-streaming model over one that fits in RAM.
FIT_RANK = {"ideal": 5, "good": 4, "tight": 3, "extreme": 2, "insufficient": 0}
FIT_LABELS = {
    "ideal": "全量驻留",
    "good": "可运行 · 需卸载",
    "extreme": "磁盘流式 · 极限",
    "tight": "吃紧",
    "insufficient": "不满足",
}
CUDA_ONLY_CATEGORIES = {"image", "video", "upscale", "3d"}
CPU_ONLY_MAX_TEXT_SIZE_GB = 9.0

# Planning constants (kept named so thresholds are reviewable and testable).
SIZE_OVERHEAD_FACTOR = 1.05
SIZE_OVERHEAD_GB = 0.6
RESIDENT_RATIO = 0.9
VRAM_IDEAL_RATIO = 0.9
# Tier size caps (budgets.max_model_size_gb) express tier intent and are NOT
# scaled by detected VRAM: "easy" stays lightweight even on a 24GB card, while
# large resident models belong to the hard/extreme tiers they are tagged for.
DISK_MODEL_FACTOR = 1.05
DISK_HEADROOM_GB = 8.0
# Desktop compositor/browser/driver overhead that is never available to a
# model process even when the OS reports the full card as free.
VRAM_PLANNING_RESERVE_GB = 0.75
RAM_RESERVE_FLOOR_GB = {"windows": 4.0, "darwin": 3.5, "posix": 3.0}
PRESSURE_BASE = 18
PRESSURE_RAM_FACTOR = 2.6
PRESSURE_DISK_FACTOR = 1.0
REQUIREMENT_TOLERANCE = 0.03
BUDGET_NUMERIC_KEYS = (
    "reference_vram_gb",
    "reference_ram_gb",
    "ram_offload_gb",
    "disk_stream_gb",
    "max_model_size_gb",
    "reserve_ram_gb",
)


def _fit_label(fit: str, needs_offload: bool, cpu_only: bool) -> str:
    if cpu_only:
        if fit == "ideal":
            return "可驻留内存"
        if fit == "tight":
            return "内存吃紧"
    if fit == "good":
        return "可运行 · 需卸载" if needs_offload else "可运行 · 无需卸载"
    return FIT_LABELS[fit]


def ram_reserve_gb(budgets: dict[str, Any], platform: str | None = None) -> float:
    """OS-aware RAM reserve; never lower than the configured tier floor."""

    if platform is None:
        platform = "windows" if os.name == "nt" else ("darwin" if sys.platform == "darwin" else "posix")
    floor = RAM_RESERVE_FLOOR_GB.get(platform, RAM_RESERVE_FLOOR_GB["posix"])
    return max(float(budgets.get("reserve_ram_gb") or 2.0), floor)


class TierConfigError(ValueError):
    """Raised when tiers.json is malformed."""


def load_tiers(tiers_file: Path | str) -> dict[str, Any]:
    path = Path(tiers_file)
    if not path.exists():
        raise TierConfigError(f"tiers file not found: {path}")
    try:
        data = json.loads(
            path.read_text(encoding="utf-8"),
            parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"non-finite JSON number: {value}")),
        )
    except (json.JSONDecodeError, ValueError) as exc:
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
        if not isinstance(tier["budgets"], dict):
            raise TierConfigError(f"tier {tier.get('id')} budgets must be an object")
        for key in BUDGET_NUMERIC_KEYS:
            if key not in tier["budgets"]:
                raise TierConfigError(f"tier {tier.get('id')} budgets missing '{key}'")
            value = tier["budgets"][key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise TierConfigError(f"tier {tier.get('id')} budget '{key}' must be a non-negative number")
        preferred = tier["preferred"]
        if not isinstance(preferred, dict):
            raise TierConfigError(f"tier {tier.get('id')} preferred must be an object")
        allowed = tier.get("allowed_fits")
        if allowed is not None and (
            not isinstance(allowed, list) or any(fit not in FIT_RANK or fit == "insufficient" for fit in allowed)
        ):
            raise TierConfigError(f"tier {tier.get('id')} allowed_fits must contain valid fit levels")
    return data


def _comment_text(value: Any) -> str:
    """Collapse free text before embedding it into a shell comment line."""

    return " ".join(str(value).split())


def _effective_disk(hardware: dict[str, Any], installed: dict[str, Any] | None = None) -> dict[str, Any]:
    """Pick the disk that actually holds the model (installed > model root > largest)."""

    if installed and isinstance(installed.get("disk"), dict) and installed["disk"].get("free_gb") is not None:
        return installed["disk"]
    for key in ("model_disk", "data_disk"):
        candidate = hardware.get(key)
        if isinstance(candidate, dict) and candidate.get("free_gb") is not None:
            return candidate
    disks = hardware.get("disks") or []
    if disks:
        return max(disks, key=lambda d: float(d.get("free_gb") or 0.0))
    return {}


def hardware_metrics(
    hardware: dict[str, Any],
    disk: dict[str, Any] | None = None,
) -> dict[str, float]:
    accelerator = hardware.get("accelerator") or {}
    memory = hardware.get("memory") or {}
    gpus = hardware.get("gpus") or []
    vram = float(accelerator.get("vram_total_gb") or 0.0)
    if vram <= 0 and gpus:
        vram = max(float(g.get("vram_total_gb") or 0.0) for g in gpus)
    ram = float(memory.get("total_gb") or 0.0)
    available_raw = memory.get("available_gb")
    available_known = False
    available = ram
    if available_raw is not None and not isinstance(available_raw, bool):
        try:
            parsed = float(available_raw)
        except (TypeError, ValueError):
            parsed = float("nan")
        if math.isfinite(parsed) and parsed >= 0:
            available = parsed
            available_known = True
    available = max(0.0, min(available, ram)) if ram > 0 else max(0.0, available)
    # Planning uses total RAM as a stable basis so results do not drift with
    # whatever apps happen to be open; available RAM only drives live warnings.
    ram_planning = ram if ram > 0 else available
    disk_info = disk or _effective_disk(hardware)
    raw_free = disk_info.get("free_gb") if isinstance(disk_info, dict) else None
    disk_known = False
    disk_free = 0.0
    if raw_free is not None and not isinstance(raw_free, bool):
        try:
            parsed_free = float(raw_free)
        except (TypeError, ValueError):
            parsed_free = float("nan")
        if math.isfinite(parsed_free) and parsed_free >= 0:
            disk_known = True
            disk_free = parsed_free
    return {
        "vram_gb": round(vram, 2),
        "ram_gb": round(ram, 2),
        "ram_available_gb": round(available, 2),
        "ram_available_known": 1.0 if available_known else 0.0,
        "ram_planning_gb": round(ram_planning, 2),
        "disk_free_gb": round(disk_free, 2),
        "disk_known": 1.0 if disk_known else 0.0,
        "has_cuda": 1.0 if accelerator.get("has_cuda") else 0.0,
    }


def _requirement_diagnostics(
    model: dict[str, Any],
    hardware: dict[str, Any],
    metrics: dict[str, float],
    cpu_only: bool,
) -> tuple[dict[str, float], list[str], list[str]]:
    """Expose catalog min/recommended thresholds as advisory diagnostics."""

    def _num(key: str) -> float:
        try:
            return float(model.get(key) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    requirements = {
        "min_vram_gb": _num("min_vram_gb"),
        "recommended_vram_gb": _num("recommended_vram_gb"),
        "min_ram_gb": _num("min_ram_gb"),
        "recommended_ram_gb": _num("recommended_ram_gb"),
        "min_disk_gb": _num("min_disk_gb"),
    }
    vram = metrics["vram_gb"]
    ram = metrics["ram_gb"]
    disk_free = metrics["disk_free_gb"]
    below_min: list[str] = []
    below_recommended: list[str] = []

    def _below(actual: float, required: float) -> bool:
        # Hardware probes report GiB (a 16 GB laptop shows 15.72 GiB), while
        # catalog thresholds use marketed GB. A small tolerance avoids false
        # "below minimum" warnings on the reference machine.
        return required > 0 and actual < required * (1.0 - REQUIREMENT_TOLERANCE)

    if not cpu_only and _below(vram, requirements["min_vram_gb"]):
        below_min.append(f"显存 {vram:g} GB < 最低 {requirements['min_vram_gb']:g} GB")
    if _below(ram, requirements["min_ram_gb"]):
        below_min.append(f"内存 {ram:g} GB < 最低 {requirements['min_ram_gb']:g} GB")
    if bool(metrics.get("disk_known", 1.0)) and _below(disk_free, requirements["min_disk_gb"]):
        below_min.append(f"磁盘剩余 {disk_free:g} GB < 最低 {requirements['min_disk_gb']:g} GB")
    if not cpu_only and _below(vram, requirements["recommended_vram_gb"]):
        below_recommended.append(f"显存建议 {requirements['recommended_vram_gb']:g} GB（当前 {vram:g} GB）")
    if _below(ram, requirements["recommended_ram_gb"]):
        below_recommended.append(f"内存建议 {requirements['recommended_ram_gb']:g} GB（当前 {ram:g} GB）")
    return requirements, below_min, below_recommended


def planning_basis(hardware: dict[str, Any]) -> dict[str, Any]:
    """Stable summary of the assumptions behind a tier plan."""

    metrics = hardware_metrics(hardware)
    disk = _effective_disk(hardware)
    disk_mount = str(disk.get("mount") or "") or None
    disk_known = bool(metrics.get("disk_known"))
    disk_free = round(float(metrics.get("disk_free_gb") or 0.0), 2)
    source = hardware.get("model_disk_source")
    note = hardware.get("model_disk_note")
    if not source:
        if isinstance(hardware.get("model_disk"), dict):
            source = "model_roots"
        elif isinstance(hardware.get("data_disk"), dict):
            source = "data_disk"
        else:
            source = "unknown"
    if not note:
        if not disk_known:
            note = "磁盘容量未知，跳过磁盘余量限制"
        elif source in {"data_disk", "largest_free_fallback"}:
            note = f"未配置模型目录，暂用最大空闲盘（判定基于 {disk_mount or '未知盘'}）"
        else:
            note = f"判定基于 {disk_mount or '未知盘'}"
    return {
        "ram_total_gb": metrics["ram_gb"],
        "ram_available_gb": metrics["ram_available_gb"],
        "ram_planning_gb": metrics["ram_planning_gb"],
        "ram_basis": "total",
        "ram_note": (
            f"按总内存 {metrics['ram_gb']:g} GB 规划；当前可用 {metrics['ram_available_gb']:g} GB 仅用于内存紧张提示"
        ),
        "disk_mount": disk_mount,
        "disk_free_gb": disk_free,
        "disk_known": disk_known,
        "disk_source": source,
        "disk_note": note,
    }


def _assess_current(
    model: dict[str, Any],
    hardware: dict[str, Any],
    tier: dict[str, Any],
    metrics: dict[str, float],
    required: float,
    *,
    cpu_only: bool,
    base_blocked: bool,
    theoretical_fit: str,
    theoretical_fit_label: str,
    theoretical_usable: bool,
    disk_stream: float,
) -> dict[str, Any]:
    """Evaluate whether the model can run *right now* with live free memory.

    Missing live telemetry is reported as ``unknown`` instead of optimistically
    falling back to total VRAM/RAM. On CPU-only machines VRAM fields are never
    consulted, even if an unsupported GPU was detected.
    """

    budgets = tier.get("budgets") or {}
    reserve = ram_reserve_gb(budgets)
    acc = hardware.get("accelerator") or {}
    memory = hardware.get("memory") or {}
    vram_total = 0.0 if cpu_only else float(metrics["vram_gb"] or 0.0)
    ram_total = float(metrics["ram_gb"] or 0.0)

    vram_free_known = False
    vram_free = 0.0
    raw_free = acc.get("vram_free_gb")
    if not cpu_only and vram_total > 0 and raw_free is not None and not isinstance(raw_free, bool):
        try:
            parsed = float(raw_free)
        except (TypeError, ValueError):
            parsed = float("nan")
        if math.isfinite(parsed) and parsed >= 0:
            vram_free = max(0.0, min(parsed, vram_total))
            vram_free_known = True

    ram_available_known = False
    ram_available = 0.0
    raw_ram_available = memory.get("available_gb")
    if raw_ram_available is not None and not isinstance(raw_ram_available, bool):
        try:
            parsed_ram = float(raw_ram_available)
        except (TypeError, ValueError):
            parsed_ram = float("nan")
        if math.isfinite(parsed_ram) and parsed_ram >= 0:
            ram_available = max(0.0, min(parsed_ram, ram_total)) if ram_total > 0 else parsed_ram
            ram_available_known = True

    current_vram_cap = max(0.0, vram_free - min(vram_free, VRAM_PLANNING_RESERVE_GB)) if vram_free_known else 0.0
    current_ram_cap = max(0.0, ram_available - min(ram_available, reserve)) if ram_available_known else 0.0
    ram_offload_budget = float(budgets.get("ram_offload_gb") or 0.0)
    # Single source of truth: evaluate_model uses the full post-reserve system
    # RAM as the offload budget on >=30GB machines when the tier allows disk
    # streaming.  Keep the live "current" assessment on the same rule instead
    # of silently reverting to the 16GB reference cap (12.5GB).
    ram_planning = float(metrics.get("ram_planning_gb") or 0.0)
    disk_cap = float(budgets.get("disk_stream_gb") or 0.0)
    if disk_cap > 0 and ram_planning >= 30.0:
        current_ram_offload = max(0.0, ram_planning - reserve)
    else:
        current_ram_offload = min(ram_offload_budget, current_ram_cap) if ram_available_known else 0.0
    current_disk_stream = min(disk_stream, max(0.0, disk_cap))

    unknown_reasons: list[str] = []
    if cpu_only:
        if not ram_available_known:
            unknown_reasons.append("无法读取当前可用内存")
    else:
        if vram_total <= 0:
            unknown_reasons.append("未读取到显存总量")
        elif not vram_free_known:
            unknown_reasons.append("nvidia-smi 未返回实时显存数据")
        if not ram_available_known:
            unknown_reasons.append("无法读取当前可用内存")
    resource_known = not unknown_reasons

    result: dict[str, Any] = {
        "theoretical_fit": theoretical_fit,
        "theoretical_fit_label": theoretical_fit_label,
        "theoretical_runnable": bool(theoretical_usable),
        "current_fit": theoretical_fit,
        "current_fit_label": theoretical_fit_label,
        "current_runnable": False,
        "current_status": "blocked",
        "current_status_label": "当前不可运行",
        "current_resource_known": resource_known,
        "current_vram_known": True if cpu_only else vram_free_known,
        "current_ram_known": ram_available_known,
        "current_unknown_reason": "；".join(unknown_reasons),
        "current_vram_total_gb": round(vram_total, 2),
        "current_vram_available_gb": (round(vram_free, 2) if vram_free_known else (0.0 if cpu_only else None)),
        "current_vram_cap_gb": round(current_vram_cap, 2),
        "current_ram_total_gb": round(ram_total, 2),
        "current_ram_available_gb": round(ram_available, 2) if ram_available_known else None,
        "current_ram_usable_gb": round(current_ram_cap, 2),
        "current_vram_gap_gb": 0.0,
        "current_ram_gap_gb": 0.0,
        "current_gap_gb": 0.0,
        "current_mode": "blocked",
        "current_hint": "",
    }

    if base_blocked:
        reasons = []
        if cpu_only and model.get("category") in CUDA_ONLY_CATEGORIES:
            reasons.append("该品类需要 NVIDIA GPU 加速")
        result["current_gap_gb"] = 0.0
        result["current_hint"] = reasons[0] if reasons else "当前硬件/档位定位不满足该模型，需调整档位或硬件后再运行"
        return result

    if not resource_known:
        reason_text = "；".join(unknown_reasons)
        result.update(
            {
                "current_fit": "unknown",
                "current_fit_label": "资源未知",
                "current_runnable": False,
                "current_status": "unknown",
                "current_status_label": "当前无法确认",
                "current_mode": "unknown",
                "current_hint": (
                    f"当前实时资源未知（{reason_text}），无法确认是否可立即运行；请点击刷新或检查驱动后重试"
                ),
            }
        )
        return result

    if cpu_only:
        usable = current_ram_cap
        if required <= usable * RESIDENT_RATIO:
            current_fit = "ideal"
            runnable = True
            mode = "resident_ram"
        elif required <= usable:
            current_fit = "tight"
            runnable = True
            mode = "resident_ram"
        else:
            current_fit = "insufficient"
            runnable = False
            mode = "blocked"
        gap = max(0.0, round(required - usable, 2)) if not runnable else 0.0
        label = "可运行 · 内存驻留" if runnable else "当前内存不足"
        hint = (
            ""
            if runnable
            else f"当前可用内存 {ram_available:g} GB，运行约需再释放 {gap:g} GB（关闭浏览器/游戏/其他推理进程）"
        )
        result.update(
            {
                "current_fit": current_fit,
                "current_fit_label": (
                    _fit_label(current_fit, False, cpu_only=True) if current_fit != "insufficient" else "当前内存不足"
                ),
                "current_runnable": runnable,
                "current_status": "runnable" if runnable else ("needs_release" if theoretical_usable else "blocked"),
                "current_status_label": label,
                "current_gap_gb": gap,
                "current_ram_gap_gb": gap,
                "current_mode": mode,
                "current_hint": hint,
            }
        )
        return result

    vram_ideal = current_vram_cap * VRAM_IDEAL_RATIO
    combined = current_vram_cap + current_ram_offload + current_disk_stream
    if required <= vram_ideal:
        current_fit, runnable, mode = "ideal", True, "resident"
    elif required <= current_vram_cap:
        current_fit, runnable, mode = "good", True, "resident"
    elif required <= current_vram_cap + current_ram_offload:
        current_fit, runnable, mode = "good", True, "offload"
    elif required <= combined and current_disk_stream > 0:
        current_fit, runnable, mode = "extreme", True, "disk_stream"
    else:
        current_fit, runnable, mode = "insufficient", False, "blocked"

    vram_gap = max(0.0, round(required - current_vram_cap, 2)) if not runnable else 0.0
    total_gap = max(0.0, round(required - combined, 2)) if not runnable else 0.0
    if not runnable:
        if current_disk_stream > 0:
            hint = (
                f"预计占用 {required:g} GB，当前可用显存 {vram_free:g} GB（可用卸载后合计 {combined:g} GB），"
                f"还差约 {total_gap:g} GB；请关闭占用显存/内存的程序后再试"
            )
            gap_for_display = total_gap
        else:
            hint = (
                f"预计占用 {required:g} GB，当前可用显存 {vram_free:g} GB（扣除系统预留后 {current_vram_cap:g} GB），"
                f"显存缺口约 {vram_gap:g} GB；请关闭浏览器硬件加速/游戏/ComfyUI 等占用显存的程序"
            )
            gap_for_display = vram_gap
        status = "needs_release" if theoretical_usable else "blocked"
        label = "当前需释放资源" if status == "needs_release" else "当前不可运行"
    else:
        gap_for_display = 0.0
        vram_gap = 0.0
        total_gap = 0.0
        hint = ""
        status = "runnable"
        if mode == "resident":
            label = "当前可运行 · 显存驻留"
        elif mode == "offload":
            label = "当前可运行 · 需内存卸载"
        else:
            label = "当前可运行 · 磁盘流式"
    fit_label = (
        _fit_label(current_fit, current_fit not in {"ideal", "insufficient"}, cpu_only=False)
        if current_fit != "insufficient"
        else "当前资源不足"
    )
    result.update(
        {
            "current_fit": current_fit,
            "current_fit_label": fit_label,
            "current_runnable": runnable,
            "current_status": status,
            "current_status_label": label,
            "current_vram_gap_gb": round(vram_gap, 2),
            "current_ram_gap_gb": round(max(0.0, total_gap - vram_gap), 2),
            "current_gap_gb": round(gap_for_display, 2),
            "current_mode": mode,
            "current_hint": hint,
        }
    )
    return result


def _profile_for_model(model: dict[str, Any]) -> dict[str, Any] | None:
    try:
        return load_profile_store().profile_for(model.get("id"))
    except Exception:  # noqa: BLE001 - custom test catalogs may run without bundled profiles
        return None


def model_is_recommendable(model: dict[str, Any]) -> bool:
    """Only catalog/adapted models with runtime_status=supported enter plans."""

    profile = _profile_for_model(model)
    if isinstance(profile, dict):
        return profile.get("runtime_status") == "supported" and profile.get("lifecycle_status") != "retired"
    # Backward compatibility for custom ModelCatalog fixtures: a model with a
    # deploy spec and a non-retired lifecycle remains eligible.
    return str(model.get("lifecycle_status") or "active") != "retired"


def _profile_enriched_models(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for model in models:
        if not model_is_recommendable(model):
            continue
        out.append(enrich_model(model))
    return out


def evaluate_model(
    model: dict[str, Any],
    hardware: dict[str, Any],
    tier: dict[str, Any],
    installed: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate whether ``model`` fits the machine under a tier's offload policy."""

    disk = _effective_disk(hardware, installed)
    metrics = hardware_metrics(hardware, disk=disk)
    budgets = tier["budgets"]
    vram = metrics["vram_gb"]
    ram_planning = metrics["ram_planning_gb"]
    disk_free = metrics["disk_free_gb"]
    disk_known = bool(metrics.get("disk_known"))
    disk_mount = str(disk.get("mount") or "") or None
    has_cuda = metrics["has_cuda"] >= 1
    cpu_only = not has_cuda
    is_installed = bool(installed and installed.get("installed"))
    requirements, below_min, below_recommended = _requirement_diagnostics(model, hardware, metrics, cpu_only)

    # vram_cap always uses every GB the machine actually has. A tier's
    # reference_vram_gb is only a reference-machine figure for low-spec warnings.
    vram_reserved = min(vram, VRAM_PLANNING_RESERVE_GB) if has_cuda and vram > 0 else 0.0
    vram_cap = max(0.0, vram - VRAM_PLANNING_RESERVE_GB) if has_cuda and vram > 0 else 0.0
    reserve = ram_reserve_gb(budgets)
    installed_size = float(installed.get("local_size_gb") or 0.0) if is_installed and installed else 0.0
    size = installed_size if installed_size > 0 else float(model.get("size_gb") or 0.0)
    # Weights + KV cache / activations / VAE staging overhead.
    required = round(size * SIZE_OVERHEAD_FACTOR + SIZE_OVERHEAD_GB, 2)
    category = model.get("category")

    reasons: list[str] = []
    warnings: list[str] = []
    ram_offload = 0.0
    disk_cap = float(budgets.get("disk_stream_gb") or 0.0)
    # Budget against the post-download state: installed weights already sit on
    # disk and only need pagefile/temp headroom; an uninstalled model must
    # first fit its download plus the same headroom. Once present, the weights
    # themselves back the mmap window (never plan to map more bytes than the
    # file actually has).
    download_size = (size * DISK_MODEL_FACTOR) if size and not is_installed else 0.0
    disk_ok = not size or not disk_known or (disk_free - download_size >= DISK_HEADROOM_GB)
    disk_stream = min(disk_cap, size) if disk_cap > 0 and disk_ok else 0.0
    disk_label = (
        f"{disk_mount or '目标盘'}（剩余 {disk_free:.1f} GB）" if disk_known else "磁盘容量未知（跳过磁盘余量限制）"
    )

    if cpu_only:
        # No CUDA: SSD streaming and GPU offload are meaningless. Plan against
        # total system RAM as a stable basis (required <= 90% is "resident").
        usable = max(0.0, ram_planning - reserve)
        max_size = float(budgets.get("max_model_size_gb") or 999.0)
        if category in CUDA_ONLY_CATEGORIES:
            fit = "insufficient"
            fit_reason_code, fit_reason_label = "requires_cuda", "需要 NVIDIA GPU"
            reasons.append("该品类需要 NVIDIA GPU 加速，当前未检测到可用 CUDA GPU（本版仅支持 NVIDIA CUDA）")
        elif size and not disk_ok:
            fit = "insufficient"
            fit_reason_code, fit_reason_label = "insufficient_disk", "磁盘空间不足"
            reasons.append(
                f"模型体积 {size:g} GB，{disk_mount or '目标盘'} 剩余 {disk_free:.1f} GB，"
                f"不足下载并保留 {DISK_HEADROOM_GB:g} GB 余量（判定基于 {disk_label}）"
            )
        elif size > CPU_ONLY_MAX_TEXT_SIZE_GB:
            fit = "insufficient"
            fit_reason_code, fit_reason_label = "cpu_size_limit", "超出纯 CPU 体积上限"
            reasons.append(f"纯 CPU 模式仅建议 ≤{CPU_ONLY_MAX_TEXT_SIZE_GB:g} GB 的模型（当前 {size:g} GB）")
        elif size > max_size:
            fit = "insufficient"
            fit_reason_code, fit_reason_label = "tier_limit", "超出档位体积上限"
            reasons.append(f"模型 {size:g} GB 超出「{tier['name']}」档位体积上限 {max_size:g} GB")
        elif required <= usable * RESIDENT_RATIO:
            fit = "ideal"
            fit_reason_code, fit_reason_label = "resident_ram", "可内存驻留"
            reasons.append(f"工作集约 {required:g} GB，可驻留内存（可用 {usable:g} GB）")
        elif required <= usable:
            fit = "tight"
            fit_reason_code, fit_reason_label = "tight_ram", "内存较紧"
            reasons.append(f"工作集约 {required:g} GB，接近内存可用上限 {usable:g} GB，需要关闭其他程序")
        else:
            fit = "insufficient"
            fit_reason_code, fit_reason_label = "hardware_insufficient", "内存不足"
            reasons.append(f"工作集约 {required:g} GB，超过可用内存上限 {usable:g} GB")
        needs_offload = False
        fit_label = _fit_label(fit, needs_offload, cpu_only=True)
        if fit != "insufficient" and ram_free_low(hardware):
            warnings.append("当前可用内存偏低，纯 CPU 模式依赖系统内存，运行前请关闭其他程序")
        if below_min:
            warnings.insert(0, "低于目录标注的最低配置门槛：" + "；".join(below_min))
        elif below_recommended and fit != "insufficient":
            warnings.append("低于目录推荐配置（仅供参考）：" + "；".join(below_recommended))
        allowed = tier.get("allowed_fits")
        usable_for_tier = fit != "insufficient" and (allowed is None or fit in allowed)
        current = _assess_current(
            model,
            hardware,
            tier,
            metrics,
            required,
            cpu_only=True,
            base_blocked=fit == "insufficient",
            theoretical_fit=fit,
            theoretical_fit_label=fit_label,
            theoretical_usable=usable_for_tier,
            disk_stream=0.0,
        )
        if current.get("current_status") == "unknown":
            warnings.append(f"当前实时资源未知：{current.get('current_unknown_reason') or '无法确认'}")
        return {
            "fit": fit,
            "fit_label": fit_label,
            "fit_reason_code": fit_reason_code,
            "fit_reason_label": fit_reason_label,
            "usable": bool(usable_for_tier),
            "required_gb": required,
            "usable_memory_gb": round(usable, 2),
            "vram_cap_gb": 0.0,
            "vram_reserved_gb": 0.0,
            "ram_reserved_gb": round(reserve, 2),
            "ram_offload_gb": 0.0,
            "disk_stream_gb": 0.0,
            "needs_offload": False,
            "uses_disk_streaming": False,
            "cpu_only": True,
            "installed": is_installed,
            "disk_mount": disk_mount,
            "disk_free_gb": round(disk_free, 2),
            "requirements": requirements,
            "below_min_requirements": below_min,
            "below_recommended_requirements": below_recommended,
            "tier_size_cap_gb": max_size,
            "tier_name": str(tier.get("name") or tier.get("id") or ""),
            "reasons": reasons,
            "warnings": warnings,
            **current,
        }

    ram_available_after_reserve = max(0.0, ram_planning - reserve)
    if disk_cap > 0 and ram_planning >= 30.0:
        # Real-machine 32GB verification (2026-12-28): H3 NVFP4 and Qwen4 both
        # fit through system-RAM offload with zero disk writes.  Let large-RAM
        # machines use their actual RAM instead of the 16GB reference cap.
        ram_offload = ram_available_after_reserve
    else:
        ram_offload = min(float(budgets.get("ram_offload_gb") or 0.0), ram_available_after_reserve)
    if category == "text" and size <= 4.5 and vram >= 3.0 and ram_planning >= 8.0:
        # 4GB/低显存机器保留 4B 级轻量文本兜底：权重略超显存时借用少量系统内存
        # 卸载（不是 SSD 流式），避免整台低配机器没有任何可执行文本方案。
        ram_offload = max(ram_offload, min(size, ram_available_after_reserve))
    usable = vram_cap + ram_offload + disk_stream
    vram_ideal = vram_cap * VRAM_IDEAL_RATIO

    # Hardware capability is expressed by the fit thresholds below; the size cap
    # stays a tier-intent guard so a large GPU does not let an easy-tagged big
    # model into the lightweight tier.
    max_size = float(budgets.get("max_model_size_gb") or 999.0)
    too_large_for_tier = size > max_size
    bold_attempt = False
    min_vram = float(requirements.get("min_vram_gb") or 0.0)
    min_ram = float(requirements.get("min_ram_gb") or 0.0)
    below_min_vram = bool(has_cuda and min_vram > 0 and vram < min_vram * (1.0 - REQUIREMENT_TOLERANCE))
    # Hardware-profile rule min_ram_hard_filter: system RAM below a model's
    # declared minimum is never rescued by disk streaming (e.g. 8GB+8GB H3).
    min_ram_short = bool(min_ram > 0 and metrics["ram_gb"] < min_ram * (1.0 - REQUIREMENT_TOLERANCE))
    # Generic minimum-VRAM guard: text models that do not meet the catalog's
    # minimum VRAM are not normal recommendations, and any large model whose
    # minimum VRAM is unmet is filtered rather than hidden behind disk
    # streaming.  Small fallback models (4B / SDXL / LTX) may still appear as
    # explicitly degraded suggestions when the fit math supports them.
    hard_vram_short = bool(below_min_vram and (category == "text" or size > max(8.0, vram * 1.5)))

    if size and not disk_ok:
        fit = "insufficient"
        fit_reason_code, fit_reason_label = "insufficient_disk", "磁盘空间不足"
        if is_installed:
            reasons.append(
                f"模型已落盘（{size:g} GB），但 {disk_mount or '目标盘'} 剩余 {disk_free:.1f} GB，"
                f"不足 {DISK_HEADROOM_GB:g} GB 页面文件/临时余量（判定基于 {disk_label}）"
            )
        else:
            reasons.append(
                f"模型体积 {size:g} GB，{disk_mount or '目标盘'} 剩余 {disk_free:.1f} GB，"
                f"下载后不足 {DISK_HEADROOM_GB:g} GB 余量（判定基于 {disk_label}）"
            )
    elif min_ram_short and (category == "text" or size > max(8.0, vram * 1.5) or min_ram >= 16.0):
        fit = "insufficient"
        fit_reason_code, fit_reason_label = "below_min_ram", "内存不足（低于最低要求，已过滤）"
        reasons.append(
            f"系统内存 {metrics['ram_gb']:g} GB 低于模型最低要求 {min_ram:g} GB；"
            "内存不足，已从正常推荐过滤（不靠磁盘流式强行放行）"
        )
    elif hard_vram_short:
        fit = "insufficient"
        fit_reason_code, fit_reason_label = "below_min_vram", "显存不足（低于最低要求，可能无法运行）"
        reasons.append(f"显存 {vram:g} GB 低于模型最低要求 {min_vram:g} GB，显存不足，可能无法运行；不作为正常推荐")
    elif too_large_for_tier:
        fit = "insufficient"
        fit_reason_code, fit_reason_label = "tier_limit", "超出档位定位上限"
        reasons.append(
            f"模型 {size:g} GB 超出「{tier['name']}」档位定位上限 {max_size:g} GB（档位意图护栏，不随显存放大）"
        )
    elif required <= vram_ideal:
        fit = "ideal"
        fit_reason_code, fit_reason_label = "resident", "可全量驻留显存"
        reasons.append(f"工作集约 {required:g} GB，可全量驻留 {vram:g} GB 显存")
    elif required <= vram_cap + ram_offload:
        fit = "good"
        if required > vram_cap:
            fit_reason_code, fit_reason_label = "needs_offload", "需要内存卸载"
            reasons.append(f"工作集约 {required:g} GB，{vram:g} GB 显存 + 最多 {ram_offload:g} GB 内存卸载可承载")
        else:
            fit_reason_code, fit_reason_label = "resident", "可显存驻留（余量较紧）"
            reasons.append(f"工作集约 {required:g} GB，{vram:g} GB 显存可承载（余量较紧）")
    elif required <= usable and disk_stream > 0:
        fit = "extreme"
        fit_reason_code, fit_reason_label = "needs_ssd_stream", "需要 SSD 流式"
        reasons.append(
            f"工作集约 {required:g} GB，超出显存+内存可承载范围，需启用 SSD mmap/页面文件流式加载"
            f"（余量 {max(0.0, usable - required):.1f} GB；判定基于 {disk_label}）"
        )
    else:
        bold_attempt = bool(tier.get("id") == "extreme")
        if bold_attempt:
            # 榨干档不因为显存/内存紧就把模型判成不可用或隐藏：保留“大胆上”的候选，
            # 但按真实瓶颈明确标注风险，绝不写成绝对能跑。
            fit = "extreme"
            if disk_cap > 0 and ram_planning < float(model.get("min_ram_gb") or 0.0):
                fit_reason_code, fit_reason_label = "bold_ram_short", "内存不足，可能写入磁盘"
                bold_warning = (
                    "榨干档保留大胆尝试候选：内存不足，可能写入磁盘并可能无法运行；"
                    "请确保页面文件位于高速 SSD 并留足空间，失败属预期"
                )
            else:
                fit_reason_code, fit_reason_label = "bold_vram_short", "显存不足，可能无法运行"
                bold_warning = (
                    "榨干档保留大胆尝试候选：显存不足，可能无法运行；"
                    "请先关闭占用显存/内存的后台程序，失败属预期，可降低档位或换更小模型"
                )
            reasons.append(
                f"工作集约 {required:g} GB，超过本档位显存+内存+流式可承载上限 {usable:g} GB；"
                f"{fit_reason_label}（榨干档保留大胆尝试候选，不保证能跑通）"
            )
        else:
            fit = "insufficient"
            fit_reason_code, fit_reason_label = "hardware_insufficient", "显存与内存不足"
            if disk_cap <= 0:
                reasons.append(
                    f"工作集约 {required:g} GB，超过本档位显存+内存可承载范围 {usable:g} GB"
                    "（本档位不启用 SSD 流式；可考虑更高档位或关闭后台程序）"
                )
            else:
                reasons.append(
                    f"工作集约 {required:g} GB，超过本档位显存+内存+流式可承载上限 {usable:g} GB"
                    f"（磁盘判定基于 {disk_label}）"
                )

    if not any("判定基于" in reason or "跳过磁盘" in reason for reason in reasons):
        if disk_known:
            reasons.append(f"磁盘判定基于 {disk_label}")
        else:
            reasons.append("磁盘容量未知，跳过磁盘余量限制")
    # 极低显存（如 2GB）跑轻量媒体模型：虽然可借系统内存卸载，但显存远低于
    # 最低门槛时应保留为带明确风险的“大胆尝试”，不能标成可正常推荐。
    if (
        fit not in {"insufficient", "ideal"}
        and below_min_vram
        and vram > 0
        and vram < min_vram * 0.5
        and size <= 8.0
        and category in {"video", "image", "3d", "upscale", "audio"}
    ):
        fit = "extreme"
        bold_attempt = True
        fit_reason_code = "bold_vram_short"
        fit_reason_label = "显存不足，可能无法运行"
        bold_warning = (
            f"榨干档保留大胆尝试候选：显存 {vram:g} GB 明显低于最低要求 {min_vram:g} GB，"
            "可能无法运行或极慢；请降低分辨率/帧数，失败属预期"
        )
        reasons.append(f"显存 {vram:g} GB 低于模型最低要求 {min_vram:g} GB；榨干档保留大胆尝试候选，可能无法运行")
    needs_offload = (fit == "extreme" and not bold_attempt) or (fit == "good" and required > vram_cap)
    if fit != "insufficient":
        if fit == "extreme" and not bold_attempt:
            warnings.append(
                "该模型超出显存+内存可承载范围，将使用 SSD 流式/大页面文件，运行时可能写入磁盘"
                "（仅此模型启用）；请放在高速 SSD，单次生成可能数分钟且有 OOM 风险"
            )
            if model.get("requires_pagefile_gb"):
                warnings.append(f"建议将 Windows 页面文件设置在高速 SSD 且不小于 {model['requires_pagefile_gb']} GB")
        if bold_attempt:
            warnings.insert(0, bold_warning)
        if needs_offload and vram_free_low(hardware):
            warnings.append("当前空闲显存偏低，运行前请关闭浏览器硬件加速、游戏和 ComfyUI 等占用显存的程序")
        if needs_offload and ram_free_low(hardware):
            if fit == "extreme":
                warnings.append("当前可用内存偏低，运行前请关闭其他程序并确保页面文件充足，否则可能因内存不足失败")
            else:
                warnings.append(
                    "当前可用内存偏低，运行前请关闭其他程序释放内存；该模型走内存卸载而非 SSD 流式，"
                    "但内存吃紧时可能变慢或失败"
                )
    if below_min:
        warnings.insert(0, "低于目录标注的最低配置门槛：" + "；".join(below_min))
    elif below_recommended and fit != "insufficient":
        warnings.append("低于目录推荐配置（仅供参考）：" + "；".join(below_recommended))

    allowed = tier.get("allowed_fits")
    usable_for_tier = fit != "insufficient" and (allowed is None or fit in allowed)
    current = _assess_current(
        model,
        hardware,
        tier,
        metrics,
        required,
        cpu_only=False,
        base_blocked=fit == "insufficient",
        theoretical_fit=fit,
        theoretical_fit_label=fit_reason_label if bold_attempt else _fit_label(fit, needs_offload, cpu_only=False),
        theoretical_usable=usable_for_tier,
        disk_stream=disk_stream,
    )
    if fit != "insufficient" and current.get("current_status") == "needs_release":
        # A full-resident model can still be blocked by a busy GPU right now.
        # The old warning only fired when ``needs_offload`` was true, which
        # hid this case whenever free VRAM dropped below the model footprint.
        gap = float(current.get("current_gap_gb") or 0.0)
        gap_label = f"约 {gap:g} GB" if gap > 0 else "部分"
        current["current_hint"] = str(current.get("current_hint") or "").replace("{gap}", gap_label)
        warning = f"当前资源不足：{current['current_hint']}"
        if warning not in warnings:
            warnings.append(warning)
    if current.get("current_status") == "unknown":
        warnings.append(f"当前实时资源未知：{current.get('current_unknown_reason') or '无法确认'}")
    return {
        "fit": fit,
        "fit_label": (
            fit_reason_label
            if bold_attempt or fit_reason_code in {"below_min_ram", "below_min_vram"}
            else _fit_label(fit, needs_offload, cpu_only=False)
        ),
        "fit_reason_code": fit_reason_code,
        "fit_reason_label": fit_reason_label,
        "bold_attempt": bold_attempt,
        "usable": bool(usable_for_tier),
        "required_gb": required,
        "usable_memory_gb": round(usable, 2),
        "vram_cap_gb": round(vram_cap, 2),
        "vram_reserved_gb": round(vram_reserved, 2),
        "ram_reserved_gb": round(reserve, 2),
        "ram_offload_gb": round(ram_offload, 2),
        "disk_stream_gb": round(disk_stream, 2),
        "needs_offload": needs_offload,
        "uses_disk_streaming": fit == "extreme" and not bold_attempt,
        "cpu_only": False,
        "installed": is_installed,
        "disk_mount": disk_mount,
        "disk_free_gb": round(disk_free, 2),
        "requirements": requirements,
        "below_min_requirements": below_min,
        "below_recommended_requirements": below_recommended,
        "tier_size_cap_gb": max_size,
        "tier_name": str(tier.get("name") or tier.get("id") or ""),
        "reasons": reasons,
        "warnings": warnings,
        **current,
    }


def classify_tier_outcome(fit: dict[str, Any]) -> dict[str, Any]:
    """Human-readable per-tier result for the performance center.

    Separates hardware limits, tier intent limits, offload/SSD streaming needs
    and live-resource shortages so "not recommended in balanced" is never shown
    as "this computer cannot run it".
    """

    code = str(fit.get("fit_reason_code") or "")
    current_status = str(fit.get("current_status") or "blocked")
    current_label = str(fit.get("current_status_label") or "当前不可运行")
    if not fit.get("usable"):
        if code == "tier_limit":
            return {
                "status": "tier_limit",
                "status_label": "超出档位限制",
                "detail": str(fit.get("fit_reason_label") or "超出档位限制"),
            }
        if code == "insufficient_disk":
            return {
                "status": "insufficient_disk",
                "status_label": "磁盘空间不足",
                "detail": str(fit.get("fit_reason_label") or "磁盘空间不足"),
            }
        label = "硬件不足" if code != "requires_cuda" else "需要 NVIDIA GPU"
        detail = str(fit.get("fit_reason_label") or label)
        if fit.get("reasons"):
            detail = f"{detail}：{fit['reasons'][0]}"
        return {
            "status": "hardware_insufficient",
            "status_label": label,
            "detail": detail,
        }
    if code == "needs_ssd_stream":
        status, label = "runnable_oom", "可以运行（有 OOM 风险）"
    elif code == "bold_vram_short":
        status, label = "bold_attempt", "显存不足，可能无法运行"
    elif code == "bold_ram_short":
        status, label = "bold_attempt", "内存不足，可能写入磁盘"
    elif code == "needs_offload":
        status, label = "runnable_offload", "可以运行（需内存卸载）"
    elif code in {"tight", "tight_ram"}:
        status, label = "runnable_tight", "可以运行（内存较紧）"
    else:
        status, label = "runnable", "可以运行"
    detail = str(fit.get("fit_reason_label") or label)
    if fit.get("bold_attempt"):
        detail = f"{detail} · 榨干档保留的大胆尝试候选，不保证能跑通"
    if current_status in {"needs_release", "blocked", "unknown"}:
        detail = f"{detail} · 当前实时：{current_label}"
    elif current_status == "runnable" and fit.get("current_mode") == "offload":
        detail = f"{detail} · 当前需内存卸载"
    elif current_status == "runnable" and fit.get("current_mode") == "disk_stream":
        detail = f"{detail} · 当前走磁盘流式"
    return {"status": status, "status_label": label, "detail": detail}


VRAM_LOW_WATERMARK = 0.55
RAM_LOW_WATERMARK = 0.55


def vram_free_low(hardware: dict[str, Any]) -> bool:
    acc = hardware.get("accelerator") or {}
    total = float(acc.get("vram_total_gb") or 0.0)
    free = acc.get("vram_free_gb")
    if total <= 0 or free is None:
        return False
    try:
        return float(free) < total * VRAM_LOW_WATERMARK
    except (TypeError, ValueError):
        return False


def ram_free_low(hardware: dict[str, Any]) -> bool:
    memory = hardware.get("memory") or {}
    total = float(memory.get("total_gb") or 0.0)
    available = memory.get("available_gb")
    if total <= 0 or available is None:
        return False
    try:
        return float(available) < total * RAM_LOW_WATERMARK
    except (TypeError, ValueError):
        return False


def _candidate_sort_key(
    model: dict[str, Any],
    fit: dict[str, Any],
    preferred_rank: dict[str, int],
    *,
    allow_extreme_first: bool = False,
    installed: bool = False,
    strategy: str | None = None,
) -> tuple[Any, ...]:
    mid = str(model.get("id") or "")
    rank = preferred_rank.get(mid, 10_000)
    chosen = strategy or DEFAULT_STRATEGY
    if chosen == "balanced" and allow_extreme_first:
        # The default "榨干" tier is a curated streaming bundle: its preferred
        # list intentionally puts the author's local assets / streaming picks
        # first.  Explicit strategies other than ``balanced`` still re-rank it
        # by weighted score.
        return (
            0,
            rank,
            -FIT_RANK.get(fit["fit"], 0),
            -float(model.get("quality_score") or 0.0),
            -float(model.get("speed_score") or 0.0),
            mid,
        )
    # Weighted strategy score comes BEFORE the curated preferred list; the
    # curated list is only a small editorial tie-breaker inside the score.
    # Outside the extreme tier, SSD-streaming ("extreme") candidates still
    # never outrank a model that fits in RAM/VRAM.
    return candidate_sort_key(
        model,
        fit,
        installed,
        rank,
        chosen,
        allow_extreme_first=allow_extreme_first,
    )


def launch_for_model(
    model: dict[str, Any],
    installed: dict[str, Any] | None = None,
    context: dict[str, str] | None = None,
) -> list[str]:
    """Public wrapper returning human-readable launch commands for a model."""

    return _launch_for_model(model, installed, context=context)


def _launch_platform(context: dict[str, str] | None = None) -> str:
    raw = str((context or {}).get("platform") or "").strip().lower()
    if raw in {"windows", "win", "nt"}:
        return "windows"
    if raw in {"posix", "linux", "darwin", "macos", "unix"}:
        return "posix"
    return "windows" if os.name == "nt" else "posix"


_MODEL_WEIGHT_SUFFIXES = {
    ".safetensors",
    ".gguf",
    ".bin",
    ".pth",
    ".pt",
    ".ckpt",
    ".onnx",
    ".h5",
    ".msgpack",
}


def _resolve_model_dir(first: Path) -> Path:
    """Resolve an installed path to the directory a loader should receive.

    HuggingFace hub caches (``models--org--name``) store real files under
    ``snapshots/<rev>/``; passing the outer cache directory to loaders such as
    faster-whisper fails because it has no config.json/model.bin directly.
    """

    if not first.is_dir():
        # Directory names may contain dots (Qwen3.5-9B / Hunyuan3D-2.1), so a
        # non-empty suffix is not enough to call a missing path a weight file.
        looks_like_file = first.suffix.lower() in _MODEL_WEIGHT_SUFFIXES
        if not looks_like_file:
            try:
                looks_like_file = first.is_file()
            except OSError:
                looks_like_file = False
        return first.parent if looks_like_file else first
    if first.name.startswith("models--"):
        snap_root = first / "snapshots"
        if snap_root.is_dir():
            ref = first / "refs" / "main"
            if ref.is_file():
                try:
                    rev = ref.read_text(encoding="utf-8").strip()
                except (OSError, UnicodeDecodeError):
                    rev = ""
                if rev and (snap_root / rev).is_dir():
                    return snap_root / rev
            revs = [path for path in snap_root.iterdir() if path.is_dir()]
            if revs:

                def score(path: Path) -> tuple[int, float]:
                    try:
                        children = list(path.iterdir())
                    except OSError:
                        return (0, 0.0)
                    has_weight = any(
                        child.is_file() and child.suffix.lower() in _MODEL_WEIGHT_SUFFIXES for child in children
                    )
                    try:
                        mtime = path.stat().st_mtime
                    except OSError:
                        mtime = 0.0
                    return (1 if has_weight else 0, mtime)

                return max(revs, key=score)
    return first


def _placeholder_values(
    installed: dict[str, Any] | None,
    context: dict[str, str] | None = None,
    model_id: str | None = None,
) -> dict[str, str]:
    paths = [str(p) for p in (installed or {}).get("paths") or [] if p]
    ctx = context or {}
    platform = _launch_platform(ctx)
    model_dir: str | None = None
    if paths:
        first = Path(paths[0])
        resolved = _resolve_model_dir(first)
        model_dir = str(resolved)
        if first.is_dir() and first.name.startswith("models--") and resolved != first:
            model_root = str(first.parent)
        else:
            model_root = str(resolved.parent)
    else:
        ctx_root = str(ctx.get("model_root") or "").strip()
        target_name = (model_id or "").strip() or "<model-id>"
        if ctx_root:
            model_root = ctx_root
            model_dir = os.path.join(ctx_root, target_name)
        else:
            model_root = "<MODEL_ROOT>"
            model_dir = f"<MODEL_ROOT>/{target_name}"
    comfy_dir = str(ctx.get("comfyui_dir") or "").strip()
    tools_root = str(ctx.get("tools_root") or "").strip()
    if not tools_root:
        tools_root = str(Path(comfy_dir).parent) if comfy_dir else "<TOOLS_ROOT>"
    llama_dir = str(ctx.get("llama_cpp_dir") or "").strip() or "<LLAMA_CPP_DIR>"
    llama_exe = str(ctx.get("llama_exe") or "").strip()
    if not llama_exe:
        suffix = ".exe" if platform == "windows" else ""
        llama_exe = f"{llama_dir}/llama-server{suffix}"
    python_cmd = str(ctx.get("python") or "python").strip() or "python"
    if " " in python_cmd and not python_cmd.startswith('"'):
        python_cmd = f'"{python_cmd}"'
    bat_cmd = str(ctx.get("comfyui_launcher") or "").strip()
    return {
        "{MODEL_ROOT}": model_root,
        "{MODEL_DIR}": model_dir,
        "{TOOLS_ROOT}": tools_root,
        "{LLAMA_CPP_DIR}": llama_dir,
        "{COMFYUI_DIR}": comfy_dir or "<ComfyUI 根目录>",
        "{PYTHON}": python_cmd,
        "{EXE}": llama_exe,
        "{BAT}": bat_cmd or (".\\run_nvidia_gpu.bat" if platform == "windows" else "./run_gpu.sh"),
    }


def _apply_placeholders(text: str, values: dict[str, str]) -> str:
    for key, val in values.items():
        text = text.replace(key, val)
    return text


def _launch_for_model(
    model: dict[str, Any],
    installed: dict[str, Any] | None = None,
    context: dict[str, str] | None = None,
) -> list[str]:
    """Human-readable commands to start a model (no shell execution)."""

    deploy = model.get("deploy") or {}
    runtime = model.get("runtime")
    platform = _launch_platform(context)
    placeholders = _placeholder_values(installed, context, model_id=str(model.get("id") or ""))
    target_dir = placeholders["{MODEL_DIR}"]
    python_cmd = placeholders["{PYTHON}"]
    cmds: list[str] = []
    if runtime == "ollama":
        spec = deploy.get("ollama") or {}
        pull = spec.get("pull") or deploy.get("pull") or deploy.get("model")
        if pull:
            if installed and installed.get("installed"):
                cmds.append("# 本机已存在该 tag，可直接运行")
            else:
                cmds.append(f"ollama pull {pull}")
            hint_bits = []
            if spec.get("port"):
                hint_bits.append(f"服务端口 {spec['port']}")
            if spec.get("context_length"):
                hint_bits.append(f"建议上下文长度 {spec['context_length']}")
            if hint_bits:
                cmds.append("# " + " · ".join(hint_bits))
            cmds.append(f"ollama run {pull}")
    elif runtime == "llama.cpp":
        spec = deploy.get("llama_cpp") or {}
        file_hint = str(spec.get("file") or "").strip()
        if spec.get("model"):
            model_path = _apply_placeholders(str(spec["model"]), placeholders)
        else:
            filename = str(spec.get("filename") or "").strip()
            if filename:
                file_name = filename
            elif file_hint:
                file_name = file_hint if file_hint.lower().endswith(".gguf") else f"{file_hint}.gguf"
            else:
                file_name = "model.gguf"
            model_path = os.path.join(target_dir, file_name)
        mmproj = spec.get("mmproj")
        local_gguf_used = False
        if installed and installed.get("paths"):
            paths = installed["paths"]
            ggufs = [p for p in paths if p.lower().endswith(".gguf") and "mmproj" not in p.lower()]
            first = next((p for p in ggufs if "00001-of" in p or len(ggufs) == 1), ggufs[0] if ggufs else None)
            if first:
                model_path = first
                local_gguf_used = True
            installed_mmproj = next((p for p in paths if "mmproj" in p.lower()), None)
            if installed_mmproj:
                mmproj = installed_mmproj
            elif mmproj:
                mmproj = _apply_placeholders(mmproj, placeholders)
        elif mmproj:
            mmproj = _apply_placeholders(mmproj, placeholders)
        repo = spec.get("repo")
        if not local_gguf_used and repo:
            repo_url = f"https://huggingface.co/{repo}"
            include = f' --include "*{file_hint}*"' if file_hint else ""
            quant_note = f"（量化文件：{file_hint}）" if file_hint else ""
            cmds.append(
                f"# 模型未安装：从 {repo_url} 下载 GGUF{quant_note}"
                f'（例如 huggingface-cli download {repo}{include} --local-dir "{target_dir}"）'
            )
            if not spec.get("model"):
                cmds.append(f"# 下载后若实际文件名不同，请把 --model 指向 {target_dir} 下的 .gguf 文件")
        extra = spec.get("args") or ["--n-gpu-layers", "99", "--n-cpu-moe", "24", "-c", "8192", "--port", "8080"]
        exe = _apply_placeholders(str(spec.get("exe") or "{EXE}"), placeholders)
        if platform != "windows" and exe.lower().endswith(".exe"):
            exe = exe[:-4]
        parts = [f'"{exe}"' if " " in exe else exe, "--model", f'"{model_path}"']
        if mmproj:
            parts += ["--mmproj", f'"{mmproj}"']
        parts += [str(a) for a in extra]
        script = spec.get("script")
        if script and platform == "windows":
            script_text = _apply_placeholders(str(script), placeholders)
            cmds.append(f"# 一键脚本（可选，Windows PowerShell）：{script_text}")
        cmds.append(" ".join(parts))
    elif runtime == "comfyui":
        spec = deploy.get("comfyui") or {}
        workflow = spec.get("workflow")
        note = spec.get("note")
        port = spec.get("port") or 8188
        comfy_root = str((context or {}).get("comfyui_dir") or "").strip()
        # Semicolon works in PowerShell 5.1, POSIX shells and modern cmd wrappers;
        # avoid "&&" which PowerShell 5.1 cannot parse.
        if comfy_root:
            bat_path = Path(comfy_root) / "run_nvidia_gpu.bat"
            if platform == "windows" and bat_path.is_file():
                cmds.append(f'cd "{comfy_root}"; .\\run_nvidia_gpu.bat')
            else:
                cmds.append(f'cd "{comfy_root}"; {python_cmd} main.py --port {port}')
        else:
            cmds.append(f'cd "<ComfyUI 根目录>"; {python_cmd} main.py --port {port}')
        if workflow:
            extras = []
            if note:
                extras.append(_comment_text(note))
            if port:
                extras.append(f"服务端口 {port}")
            suffix = f"（{'；'.join(extras)}）" if extras else ""
            cmds.append(f"# 工作流 {workflow}：需自备工作流（在 ComfyUI 中按模型说明导入或搭建后运行）{suffix}")
        has_local_paths = bool(installed and installed.get("paths"))
        if not has_local_paths:
            download = spec.get("download")
            if isinstance(download, dict) and download.get("repo"):
                repo = str(download["repo"])
                file_hint = str(download.get("file") or "").strip()
                dest = _apply_placeholders(
                    str(download.get("dest") or "{COMFYUI_DIR}/models/checkpoints"),
                    placeholders,
                )
                include = f' --include "*{file_hint}*"' if file_hint else ""
                cmds.append(f'# 模型未安装：huggingface-cli download {repo}{include} --local-dir "{dest}"')
            else:
                source_url = str(model.get("source_url") or "").strip()
                if source_url.startswith(("https://huggingface.co/", "https://github.com/")):
                    note_suffix = f"（工作流说明：{_comment_text(note)}）" if note else ""
                    cmds.append(f"# 模型未安装：从 {source_url} 下载权重并放入 ComfyUI/models 对应子目录{note_suffix}")
        if installed and installed.get("paths"):
            main = next((p for p in installed["paths"] if p.lower().endswith((".safetensors", ".gguf", ".ckpt"))), None)
            if main:
                cmds.append(f"# 本机权重：{main}")
    elif runtime == "python":
        spec = deploy.get("python") or {}
        entry = spec.get("entry")
        download = spec.get("download")
        has_local_paths = bool(installed and installed.get("paths"))
        if not has_local_paths and download:
            if isinstance(download, dict):
                repo = str(download.get("repo") or "")
                file_hint = str(download.get("file") or "").strip()
                include_items = download.get("include")
            else:
                repo = str(download)
                file_hint = ""
                include_items = None
            if repo:
                if isinstance(include_items, list) and include_items:
                    cleaned_include = [str(item).strip() for item in include_items if str(item).strip()]
                    include = "".join(f' --include "{item}"' for item in cleaned_include)
                    quant_note = f"（文件：{', '.join(cleaned_include)}）" if cleaned_include else ""
                else:
                    include = f' --include "*{file_hint}*"' if file_hint else ""
                    quant_note = f"（文件：{file_hint}）" if file_hint else ""
                cmds.append(
                    f'# 模型未安装：huggingface-cli download {repo}{include} --local-dir "{target_dir}"{quant_note}'
                )
        if entry:
            if (context or {}).get("python_missing"):
                cmds.append("# 需要 Python 3.11+：未找到可用解释器，请选择 Python 路径，或安装对应运行环境")
            entry_cmd = _apply_placeholders(str(entry), placeholders)
            cmds.append(entry_cmd)
    return cmds


def canonical_evaluation_tier() -> dict[str, Any]:
    """Return the single hardware-evaluation budget profile.

    The extreme tier has the widest fit envelope (all fits allowed, disk
    streaming permitted).  Hardware capability itself is enforced by
    ``evaluate_model`` (minimum VRAM / disk / CUDA checks) and by the ranking
    helpers below, so non-text recommendations no longer change with the
    selected benchmark tier or a curated per-VRAM preferred list.
    """

    try:
        from .config import get_paths

        data = load_tiers(get_paths().tiers_file)
        for item in data.get("tiers") or []:
            if item.get("id") == "extreme":
                return item
    except Exception:  # noqa: BLE001 - fall back to a conservative built-in envelope
        pass
    return {
        "id": "extreme",
        "name": "榨干",
        "allowed_fits": None,
        "budgets": {
            "max_model_size_gb": 80.0,
            "ram_offload_gb": 12.5,
            "disk_stream_gb": 48.0,
            "reference_vram_gb": 8.0,
            "reference_ram_gb": 16.0,
        },
    }


def _residency_rank(fit: dict[str, Any]) -> int:
    key = str(fit.get("fit") or "")
    if key == "ideal":
        return 0
    if key == "good":
        return 1 if fit.get("needs_offload") else 0
    if key == "tight":
        return 1
    if key == "extreme":
        return 2
    return 3


def candidate_priority_key(
    category: str,
    model: dict[str, Any],
    fit: dict[str, Any],
    hardware: dict[str, Any],
    *,
    installed: bool = False,
    evidence_bonus: float = 0.0,
) -> tuple[Any, ...]:
    """Unified ranking from evaluate_model fit + catalog quality/speed data.

    No VRAM band or model-name special cases live here:

    * video keeps the highest-quality usable recipe first (H3 NVFP4 wins
      whenever it is usable; its fit/resource label still says whether it is
      resident, RAM-offloaded or disk-streaming).  LTX/Wan only lead when the
      higher-quality candidate is genuinely unusable.
    * large image models (>12 GB) are promoted only when the hardware has
      comfort headroom (>=16 GB VRAM or >=32 GB system RAM) or the model is
      fully resident; otherwise a smaller image model leads and the large one
      stays visible as a degraded alternative.
    * text/audio/upscale/3d prefer resident fits, then quality/speed.
    """

    metrics = hardware_metrics(hardware)
    vram = float(metrics.get("vram_gb") or 0.0)
    ram = float(metrics.get("ram_gb") or 0.0)
    size = float(model.get("size_gb") or 0.0)
    quality = float(model.get("quality_score") or 0.0)
    if evidence_bonus:
        quality = min(10.0, quality + max(0.0, float(evidence_bonus)))
    speed = float(model.get("speed_score") or 0.0)
    below_min = 1 if fit.get("below_min_requirements") else 0
    residency = _residency_rank(fit)
    comfort_penalty = 0
    if category == "image" and size > 12.0 and fit.get("fit") != "ideal" and not (vram >= 16.0 or ram >= 30.0):
        comfort_penalty = 1
    if category in {"video", "image"}:
        return (
            comfort_penalty,
            below_min,
            -quality,
            residency,
            -speed,
            0 if installed else 1,
            str(model.get("id") or ""),
        )
    # On very small VRAM (<8GB) keep resident lightweight models ahead of
    # offloaded larger ones; once a model is genuinely usable elsewhere,
    # catalog quality leads and the fit label still reports offload/disk mode.
    low_vram_comfort = 1 if category == "text" and vram < 8.0 and fit.get("fit") != "ideal" else 0
    return (
        comfort_penalty,
        below_min,
        low_vram_comfort,
        -quality,
        residency,
        -speed,
        0 if installed else 1,
        str(model.get("id") or ""),
    )


def evaluate_category_candidates(
    models: list[dict[str, Any]],
    category: str,
    hardware: dict[str, Any],
    *,
    installed_map: dict[str, dict[str, Any]] | None = None,
    eval_tier: dict[str, Any] | None = None,
    benchmark_records: list[dict[str, Any]] | None = None,
    community_stats: dict[str, dict[str, Any]] | None = None,
    reserved_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Evaluate a category with the canonical tier and return (usable, unusable, skipped_local_only)."""

    installed = installed_map or {}
    tier_for_eval = eval_tier or canonical_evaluation_tier()
    reserved = reserved_ids or set()
    candidates: list[dict[str, Any]] = []
    skipped_local = 0
    for raw_model in models:
        model = enrich_model(raw_model)
        if not model_is_recommendable(model):
            continue
        if str(model.get("id") or "") in reserved:
            continue
        local = installed.get(model["id"]) or {}
        if is_local_only(model) and not local.get("installed"):
            skipped_local += 1
            continue
        fit = evaluate_model(model, hardware, tier_for_eval, installed=local)
        candidates.append(
            {
                "model": model,
                "fit": fit,
                "installed": bool(local.get("installed")),
            }
        )
    usable = [item for item in candidates if item["fit"].get("usable") and not item["fit"].get("bold_attempt")]
    for item in usable:
        overlay = evidence_overlay_for(
            str(item["model"].get("id") or ""),
            hardware,
            benchmark_records=benchmark_records,
            community_stats=community_stats,
        )
        item["evidence_overlay"] = overlay
    usable.sort(
        key=lambda item: candidate_priority_key(
            category,
            item["model"],
            item["fit"],
            hardware,
            installed=item["installed"],
            evidence_bonus=float((item.get("evidence_overlay") or {}).get("bonus") or 0.0),
        )
    )
    unusable = [item for item in candidates if not item["fit"].get("usable") and not item["fit"].get("bold_attempt")]
    return usable, unusable, skipped_local


def display_name_for_model(model: dict[str, Any], *, installed: bool = False) -> str:
    """User-facing model name consistent across all recommendation entries.

    Local-only wording such as "（本机）" must never be shown for a model that
    is not actually scanned on this machine.
    """

    from .h3_reference import H3_NVFP4_DISPLAY_NAME, h3_variant

    mid = str(model.get("id") or "")
    variant = h3_variant(model)
    if variant == "nvfp4":
        return H3_NVFP4_DISPLAY_NAME
    if variant == "int8":
        return "MiniMax H3 Ref2VA 33B INT8（旧）"
    raw = str(model.get("name") or mid)
    if mid == "qwen-image-2.1-int8-local" or "qwen-image-2.1" in mid:
        return "Qwen-Image 2.1 INT8（本机）" if installed else "Qwen-Image 2.1 INT8"
    if installed:
        return raw
    import re

    cleaned = re.sub(r"\s*[（(][^（）()]*本机[^（）()]*[）)]", "", raw).strip()
    return cleaned or raw


def choose_text_primary_for_tier(
    tier_id: str,
    hardware: dict[str, Any],
    *,
    catalog: ModelCatalog | None = None,
    tiers_data: dict[str, Any] | None = None,
    installed_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Return the same primary text candidate that build_tier_plan selects."""

    from .config import get_paths

    cat = catalog or ModelCatalog(get_paths().catalog_file)
    data = tiers_data or load_tiers(get_paths().tiers_file)
    tier = next((t for t in data.get("tiers") or [] if t.get("id") == tier_id), None)
    if tier is None:
        tier = canonical_evaluation_tier()
    installed = installed_map or {}
    usable: list[dict[str, Any]] = []
    for raw_model in cat.models(category="text"):
        model = enrich_model(raw_model)
        if not model_is_recommendable(model):
            continue
        if tier["id"] not in (model.get("tier_tags") or []):
            continue
        local = installed.get(model["id"]) or {}
        if is_local_only(model) and not local.get("installed"):
            continue
        fit = evaluate_model(model, hardware, tier, installed=local)
        if not fit.get("usable") or fit.get("bold_attempt"):
            continue
        usable.append({"model": model, "fit": fit, "installed": bool(local.get("installed"))})
    if not usable:
        return None
    usable.sort(
        key=lambda item: candidate_priority_key(
            "text", item["model"], item["fit"], hardware, installed=item["installed"]
        )
    )
    return usable[0]


def build_tier_plan(
    tier: dict[str, Any],
    hardware: dict[str, Any],
    catalog: ModelCatalog,
    installed: dict[str, dict[str, Any]] | None = None,
    categories: list[dict[str, Any]] | None = None,
    launch_context: dict[str, str] | None = None,
    strategy: str | None = None,
    reserved_primary_ids: dict[str, set[str]] | None = None,
    benchmark_records: list[dict[str, Any]] | None = None,
    community_stats: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the full category-by-category plan for a single tier."""

    installed = installed or {}
    strategy_id = normalize_strategy(strategy)
    cats = categories if categories is not None else catalog.categories()
    preferred_cfg: dict[str, list[str]] = tier.get("preferred") or {}
    category_plans: list[dict[str, Any]] = []
    chosen_ids: list[str] = []
    total_size = 0.0
    total_download = 0.0
    local_ready = 0
    canonical_tier = canonical_evaluation_tier()

    def empty_note(
        category_models: list[dict[str, Any]],
        candidates: list[dict[str, Any]],
        local_only_skipped: int,
        unusable: list[dict[str, Any]],
    ) -> str:
        tier_index = TIER_ORDER.index(tier["id"]) if tier["id"] in TIER_ORDER else len(TIER_ORDER) - 1
        higher_tiers = set(TIER_ORDER[tier_index + 1 :])
        has_higher_tier_models = bool(higher_tiers) and any(
            any(str(tag) in higher_tiers for tag in (model.get("tier_tags") or [])) for model in category_models
        )
        if not category_models:
            return "目录中暂无该品类模型"
        if not candidates:
            if local_only_skipped:
                return (
                    "目录中该品类当前只有本机专属条目，未检测到本机权重"
                    "（可在 local_overrides.json 配置 local_match，或等待目录补充可下载条目）"
                )
            if has_higher_tier_models:
                return f"「{tier['name']}」档暂无可选模型；该品类有适用于更高档位的条目"
            return "目录中该品类暂无可用于当前档位的条目"
        reason = ""
        if unusable:
            reasons = unusable[0]["fit"].get("reasons") or []
            if reasons:
                reason = str(reasons[0])
        tail = "可查看最接近候选及原因"
        if has_higher_tier_models:
            tail += "，或切换到更高档位"
        detail = f"：{reason}" if reason else ""
        return f"当前档位有 {len(candidates)} 个候选但均不满足预算/硬件要求{detail}；{tail}"

    def decorate(item: dict[str, Any]) -> dict[str, Any]:
        model = item["model"]
        fit = item["fit"]
        local = installed.get(model["id"]) or {}
        is_installed = bool(local.get("installed"))
        return {
            "model": model,
            "fit": fit,
            "installed": is_installed,
            "downloadable": not is_local_only(model),
            "local_size_gb": local.get("local_size_gb"),
            "local_paths": local.get("paths") or [],
            "matches": local.get("matched_files") or [],
            "launch": _launch_for_model(model, local, launch_context),
            "recommendation_score": item.get("score"),
            "strategy": strategy_id,
            "evidence_overlay": item.get("evidence_overlay") or {},
            "profile": profile_public_fields(model),
        }

    for cat in cats:
        cat_id = cat["id"]
        preferred_ids = list(preferred_cfg.get(cat_id) or [])
        preferred_rank = {mid: idx for idx, mid in enumerate(preferred_ids)}
        category_models = _profile_enriched_models(catalog.models(category=cat_id))
        candidates: list[dict[str, Any]] = []
        local_only_skipped = 0
        for model in category_models:
            # Catalog tier_tags express tier intent (lightweight vs flagship);
            # hardware fit still comes from the single canonical evaluate_model.
            if tier["id"] not in (model.get("tier_tags") or []):
                continue
            local = installed.get(model["id"]) or {}
            # Local-only bundles describe files that only exist on machines where
            # they were scanned. Never make an uninstalled local_match entry a
            # downloadable primary; it re-enters only once actually installed.
            if is_local_only(model) and not local.get("installed"):
                local_only_skipped += 1
                continue
            fit_tier = tier if cat_id == "text" else canonical_tier
            fit = evaluate_model(model, hardware, fit_tier, installed=local)
            candidates.append({"model": model, "fit": fit})
        all_usable = [c for c in candidates if c["fit"]["usable"] and not c["fit"].get("bold_attempt")]
        for item in all_usable:
            mid = str(item["model"].get("id") or "")
            item["evidence_overlay"] = evidence_overlay_for(
                mid,
                hardware,
                benchmark_records=benchmark_records,
                community_stats=community_stats,
            )

        def _candidate_order_key(
            c: dict[str, Any],
            *,
            _cat_id: str = cat_id,
            _preferred_rank: dict[str, int] = preferred_rank,
        ) -> tuple[Any, ...]:
            mid = str(c["model"].get("id") or "")
            is_installed = bool((installed.get(c["model"]["id"]) or {}).get("installed"))
            priority = candidate_priority_key(
                _cat_id,
                c["model"],
                c["fit"],
                hardware,
                installed=is_installed,
                evidence_bonus=float((c.get("evidence_overlay") or {}).get("bonus") or 0.0),
            )
            if _cat_id == "text":
                if strategy_id == DEFAULT_STRATEGY:
                    # Default tier identity keeps the curated text order first,
                    # then the unified fit/quality ranking.
                    return (_preferred_rank.get(mid, 10_000), priority)
                # Explicit strategies (installed_first / speed / quality /
                # low_resource / extreme) must actually change the ranking.
                return (
                    0,
                    _candidate_sort_key(
                        c["model"],
                        c["fit"],
                        _preferred_rank,
                        allow_extreme_first=tier["id"] == "extreme",
                        installed=is_installed,
                        strategy=strategy_id,
                    ),
                )
            return (0, priority)

        all_usable.sort(key=_candidate_order_key)
        reserved_for_cat = set((reserved_primary_ids or {}).get(cat_id) or set())
        omitted_due_to_reserve: list[str] = []
        usable = list(all_usable)
        for item in usable:
            model = item["model"]
            item["score"] = score_candidate(
                model,
                item["fit"],
                bool((installed.get(model["id"]) or {}).get("installed")),
                strategy_id,
                preferred_rank.get(str(model["id"]), 10_000),
            )
        unusable = [c for c in candidates if not c["fit"]["usable"]]

        # 每个档位先独立选出真实 fit/质量/可用性最合适的第一名；若该模型
        # 已在其他档位展示，不为凑四档改推低一名，而是本档留空并说明原因。
        natural_primary = usable[0] if usable else None
        natural_id = str(natural_primary["model"].get("id") or "") if natural_primary else ""
        if natural_id and natural_id in reserved_for_cat:
            omitted_due_to_reserve = [natural_id]
            primary = None
        else:
            primary = decorate(natural_primary) if natural_primary else None
        # 备选只展示未与其他档位主选重复的候选；无主选时列表可为空。
        alternatives = [decorate(c) for c in usable[1:3] if str(c["model"].get("id") or "") not in reserved_for_cat]
        nearest = []
        nearest_sorted = sorted(
            unusable, key=lambda c: (-float(c["model"].get("quality_score") or 0), c["model"]["id"])
        )[:2]
        for item in nearest_sorted:
            nearest.append(decorate(item))

        if primary:
            chosen_ids.append(primary["model"]["id"])
            nominal_size = float(primary["model"].get("size_gb") or 0.0)
            selected_size = (
                float(primary["local_size_gb"])
                if primary["installed"] and primary["local_size_gb"] is not None
                else nominal_size
            )
            total_size += selected_size
            if primary["installed"]:
                local_ready += 1
            else:
                total_download += nominal_size * DISK_MODEL_FACTOR

        if primary is None and omitted_due_to_reserve:
            omitted_name = display_name_for_model(natural_primary["model"], installed=False) if natural_primary else ""
            category_note: str | None = (
                f"本档最合适模型「{omitted_name}」已在其他档位展示；为避免同一模型跨档重复，"
                "本档不展示该品类主选，也不临时改推次优模型凑数"
            )
        else:
            category_note = None if primary else empty_note(category_models, candidates, local_only_skipped, unusable)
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
                "note": category_note,
                "omitted_due_to_cross_tier_dedupe": omitted_due_to_reserve if primary is None else [],
            }
        )

    # Dedupe keeping order so summary numbers stay correct.
    chosen_ids = list(dict.fromkeys(chosen_ids))
    warnings: list[str] = list(tier.get("warnings") or [])
    metrics = hardware_metrics(hardware)

    # H3 resource/write wording follows the model profile's measured RAM
    # threshold: 32GB RAM is the measured zero-write configuration, while
    # 16GB RAM (including 24GB VRAM + 16GB RAM) writes ~6GB per shot.
    from .h3_reference import H3_RAM16_WARNING, H3_ZERO_SPILL_RAM_GB, h3_variant

    ram_total = float(metrics.get("ram_gb") or 0.0)
    for category_plan in category_plans:
        primary_item = category_plan.get("primary")
        if not primary_item or category_plan.get("category") != "video":
            continue
        model = primary_item.get("model") or {}
        if h3_variant(model) != "nvfp4":
            continue
        if ram_total and ram_total < H3_ZERO_SPILL_RAM_GB:
            primary_item["write_warning"] = H3_RAM16_WARNING
            primary_item["resource_mode"] = "ram_spill_16gb"
            if not any("每镜约 6GB 写盘" in warning for warning in warnings):
                warnings.append("MiniMax H3 NVFP4：" + H3_RAM16_WARNING)
        else:
            primary_item["write_warning"] = ""
            primary_item["resource_mode"] = "zero_write_32gb"

    # "榨干"档位不藏私：把所有已命中的本机模型都列入完整资产清单，
    # 而不只展示每个品类的一个首选，便于用户一次看清整套本地栈。
    all_local_roster: list[dict[str, Any]] = []
    if tier.get("include_all_local"):
        for cat in cats:
            for model in _profile_enriched_models(catalog.models(category=cat["id"])):
                local = installed.get(model["id"]) or {}
                if not local.get("installed"):
                    continue
                fit = evaluate_model(model, hardware, tier, installed=local)
                all_local_roster.append(
                    {
                        "category": cat["id"],
                        "category_name": cat.get("name"),
                        "model": model,
                        "fit": fit,
                        "usable": bool(fit["usable"]),
                        "installed": True,
                        "downloadable": not is_local_only(model),
                        "local_size_gb": local.get("local_size_gb"),
                        "local_paths": local.get("paths") or [],
                        "launch": _launch_for_model(model, local, launch_context),
                    }
                )
    reference_vram = float(tier["budgets"].get("reference_vram_gb") or 8.0)
    reference_ram = float(tier["budgets"].get("reference_ram_gb") or 16.0)
    low_vram = metrics["vram_gb"] < reference_vram * 0.94
    low_ram = metrics["ram_gb"] < reference_ram - 1.0
    if metrics["has_cuda"] >= 1 and (low_vram or low_ram):
        warnings.append(
            f"当前设备为 {metrics['vram_gb']:g} GB 显存 / {metrics['ram_gb']:g} GB 内存；本档位按 "
            f"{reference_vram:g} GB / {reference_ram:g} GB 参考机标定，低配设备可能降级"
        )
    if metrics["has_cuda"] < 1:
        warnings.append("未检测到可用 NVIDIA CUDA GPU：本档位按 CPU 模式规划，仅安排可驻留内存的小模型")
    if ram_free_low(hardware):
        warnings.append(
            f"当前可用内存偏低（{metrics['ram_available_gb']:g} / {metrics['ram_gb']:g} GB）；"
            "规划按总内存稳定计算，运行前建议关闭占用内存的程序"
        )
    ram_offload_budget = float(tier["budgets"].get("ram_offload_gb") or 0.0)
    disk_stream_budget = float(tier["budgets"].get("disk_stream_gb") or 0.0)
    pagefile_candidates: list[float] = [
        float(p["primary"]["model"].get("requires_pagefile_gb") or 0.0)
        for p in category_plans
        if p["primary"] and p["primary"]["fit"].get("uses_disk_streaming")
    ]
    pagefile_candidates.extend(
        float(x["model"].get("requires_pagefile_gb") or 0.0)
        for x in all_local_roster
        if x["usable"] and x["fit"].get("uses_disk_streaming")
    )
    pagefile_gb = max(pagefile_candidates, default=0.0)
    if pagefile_gb > 0 and not any("页面文件" in warning for warning in warnings):
        warnings.append(
            f"本档位磁盘流式模型需预留页面文件预算约 {pagefile_gb:g} GB；请将页面文件放在高速 SSD 并留足余量"
        )
    disk_required_total = total_download + pagefile_gb
    disk_free = float(metrics["disk_free_gb"] or 0.0)
    disk_known = bool(metrics.get("disk_known"))
    disk_sufficient = (not disk_known) or disk_free >= disk_required_total
    disk_mount = str((_effective_disk(hardware) or {}).get("mount") or "")
    if disk_known and not disk_sufficient:
        warnings.append(
            f"本档计划下载 {total_download:.1f} GB + 页面文件 {pagefile_gb:.0f} GB，合计 "
            f"{disk_required_total:.1f} GB，超过目标盘剩余 {disk_free:.1f} GB"
            f"{f'（{disk_mount}）' if disk_mount else ''}；请分批下载/清理空间，或降低档位后重试"
        )
    disk_budget = {
        "disk_free_gb": round(disk_free, 2),
        "disk_known": disk_known,
        "estimated_download_gb": round(total_download, 2),
        "pagefile_gb": round(pagefile_gb, 2),
        "required_total_gb": round(disk_required_total, 2),
        "headroom_gb": round(disk_free - disk_required_total, 2) if disk_known else None,
        "sufficient": disk_sufficient,
    }
    pressure_percent = min(
        100,
        round(PRESSURE_BASE + ram_offload_budget * PRESSURE_RAM_FACTOR + disk_stream_budget * PRESSURE_DISK_FACTOR),
    )

    # Resource reminder reflects what this plan will actually do on this machine:
    # VRAM insufficient but RAM sufficient -> memory offload (no SSD streaming);
    # only when a primary or installed-roster model truly needs disk streaming do
    # we show the "may write to disk" warning. All-resident plans stay quiet.
    streaming_primaries = [p for p in category_plans if p["primary"] and p["primary"]["fit"].get("uses_disk_streaming")]
    offload_primaries = [
        p
        for p in category_plans
        if p["primary"] and p["primary"]["fit"].get("fit") == "good" and p["primary"]["fit"].get("needs_offload")
    ]
    streaming_roster = [x for x in all_local_roster if x["usable"] and x["fit"].get("uses_disk_streaming")]
    offload_roster = [
        x for x in all_local_roster if x["usable"] and x["fit"].get("fit") == "good" and x["fit"].get("needs_offload")
    ]
    bold_primaries = [p for p in category_plans if p["primary"] and p["primary"]["fit"].get("bold_attempt")]
    bold_roster = [x for x in all_local_roster if x["fit"].get("bold_attempt")]
    bold_attempt_count = len(bold_primaries) + len({x["model"]["id"] for x in bold_roster})
    primary_streaming_ids = {p["primary"]["model"]["id"] for p in streaming_primaries}
    primary_offload_ids = {p["primary"]["model"]["id"] for p in offload_primaries}
    has_disk_streaming = bool(streaming_primaries or streaming_roster)
    has_memory_offload = bool(offload_primaries or offload_roster)
    streaming_categories = [str(p["category"]) for p in streaming_primaries]
    offload_categories = [str(p["category"]) for p in offload_primaries]

    if has_disk_streaming:
        category_names = [str(p.get("name") or p["category"]) for p in streaming_primaries]
        extra_roster = len({x["model"]["id"] for x in streaming_roster} - primary_streaming_ids)
        if category_names and extra_roster:
            scope_text = f"「{'、'.join(category_names)}」及本机全资产清单中另有 {extra_roster} 项"
        elif category_names:
            scope_text = f"「{'、'.join(category_names)}」"
        else:
            scope_text = f"本机全资产清单中 {extra_roster} 项"
        pagefile_clause = (
            f"（页面文件预算最高约 {pagefile_gb:g} GB，请放在高速 SSD 并留足余量）" if pagefile_gb > 0 else ""
        )
        offload_names = [str(p.get("name") or p["category"]) for p in offload_primaries]
        offload_clause = f"；「{'、'.join(offload_names)}」只走内存卸载，不写盘" if offload_names else ""
        resource_note = (
            f"当前仅{scope_text}会启用 SSD 流式/页面文件——可能写入磁盘，持续读写会增加 SSD 写入量"
            f"{pagefile_clause}{offload_clause}；其余模型驻留显存/内存，无需写盘"
        )
        resource_mode = "disk_streaming"
    elif has_memory_offload:
        category_names = [str(p.get("name") or p["category"]) for p in offload_primaries]
        if category_names:
            scope_text = f"「{'、'.join(category_names)}」"
        else:
            extra_roster = len({x["model"]["id"] for x in offload_roster} - primary_offload_ids)
            scope_text = f"本机全资产清单中 {extra_roster} 项"
        resource_note = (
            f"显存不足但内存可承载：{scope_text}通过内存卸载运行，不写盘；请保持足够空闲内存并关闭占内存的后台程序"
        )
        resource_mode = "memory_offload"
    elif any(p["primary"] for p in category_plans) or any(x["usable"] for x in all_local_roster):
        if bold_attempt_count:
            resource_note = (
                "榨干档保留了显存/内存不足的大胆尝试候选：显存不足时可能无法运行，内存不足可能需要写入磁盘；"
                "不保证能跑通，请关闭后台程序并确保页面文件位于高速 SSD、磁盘余量充足"
            )
            resource_mode = "bold_attempt"
        else:
            resource_note = "当前方案首选模型均可全量驻留显存，无需内存卸载或 SSD 流式写入"
            resource_mode = "resident"
    else:
        resource_note = ""
        resource_mode = "empty"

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
            "may_write_disk": has_disk_streaming,
            "memory_offload": has_memory_offload,
            "pressure_percent": pressure_percent,
            "pressure_label": "档位固有压力",
        },
        "categories": category_plans,
        "chosen_model_ids": chosen_ids,
        "recommendation_strategy": strategy_info(strategy_id),
        "summary": {
            "category_count": len(category_plans),
            "covered_categories": sum(1 for p in category_plans if p["primary"]),
            "current_runnable_categories": sum(
                1 for p in category_plans if p["primary"] and (p["primary"].get("fit") or {}).get("current_runnable")
            ),
            "current_needs_release_categories": sum(
                1
                for p in category_plans
                if p["primary"] and (p["primary"].get("fit") or {}).get("current_status") == "needs_release"
            ),
            "total_model_size_gb": round(total_size, 2),
            "estimated_download_gb": round(total_download, 2),
            "local_ready_count": local_ready,
            "all_local_count": len(all_local_roster),
            "roster_count": len(all_local_roster),
            "all_local_usable_count": sum(1 for x in all_local_roster if x["usable"]),
            "all_local_total_gb": round(sum(float(x.get("local_size_gb") or 0) for x in all_local_roster), 2),
            "has_disk_streaming": has_disk_streaming,
            "has_memory_offload": has_memory_offload,
            "disk_streaming_categories": streaming_categories,
            "memory_offload_categories": offload_categories,
            "resource_mode": resource_mode,
            "resource_note": resource_note,
            "bold_attempt_count": bold_attempt_count,
            "bold_attempt_categories": [str(p["category"]) for p in bold_primaries],
            "pressure_percent": pressure_percent,
            "pressure_label": "档位固有压力",
            "pressure_basis": "tier_budget",
            "warnings": list(dict.fromkeys(warnings)),
            "disk_budget": disk_budget,
            "planning_basis": planning_basis(hardware),
        },
        "hardware_profile": hardware.get("profile") or {},
        "reference_machine": {
            "vram_gb": reference_vram,
            "ram_gb": reference_ram,
            "vram_cap_mode": "detected_vram_minus_reserve",
            "vram_reserve_gb": VRAM_PLANNING_RESERVE_GB,
        },
        "all_local_roster": all_local_roster,
        "all_local_total_gb": round(sum(float(x.get("local_size_gb") or 0) for x in all_local_roster), 2),
    }


def build_all_tiers(
    tiers_data: dict[str, Any],
    hardware: dict[str, Any],
    catalog: ModelCatalog,
    installed: dict[str, dict[str, Any]] | None = None,
    launch_context: dict[str, str] | None = None,
    strategy: str | None = None,
    benchmark_records: list[dict[str, Any]] | None = None,
    community_stats: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build all four tiers with each tier first choosing its natural best pick.

    Every tier independently ranks supported models by real hardware fit,
    quality and availability.  Only afterwards are cross-tier duplicates
    removed: a model stays in the first tier that naturally selected it and
    conflicting later tiers drop that category with an explicit note instead
    of promoting a lower-ranked or unsupported model just to fill four tiers.
    """

    categories = catalog.categories()
    strategy_id = normalize_strategy(strategy)
    tiers = list(tiers_data.get("tiers") or [])
    priority_ids = ("extreme", "easy", "hard", "balanced")
    ordered = sorted(
        tiers,
        key=lambda t: (
            priority_ids.index(str(t.get("id"))) if str(t.get("id")) in priority_ids else len(priority_ids),
            TIER_ORDER.index(str(t.get("id"))) if str(t.get("id")) in TIER_ORDER else len(TIER_ORDER),
        ),
    )
    reserved: dict[str, set[str]] = {str(c.get("id")): set() for c in categories}
    plans_by_id: dict[str, dict[str, Any]] = {}
    for tier in ordered:
        plan = build_tier_plan(
            tier,
            hardware,
            catalog,
            installed=installed,
            categories=categories,
            launch_context=launch_context,
            strategy=strategy_id,
            reserved_primary_ids=reserved,
            benchmark_records=benchmark_records,
            community_stats=community_stats,
        )
        plan = dict(plan)
        plan["id"] = str(tier.get("id") or "")
        plans_by_id[plan["id"]] = plan
        for cat in plan.get("categories") or []:
            primary = cat.get("primary") or {}
            model = primary.get("model") if isinstance(primary, dict) else None
            if isinstance(model, dict) and model.get("id"):
                reserved.setdefault(str(cat.get("category")), set()).add(str(model["id"]))
    plans = [plans_by_id[str(t.get("id"))] for t in tiers if str(t.get("id")) in plans_by_id]
    try:
        store = load_profile_store()
        profile_meta = {
            "profile_db_version": store.version,
            "profile_db_schema_version": store.schema_version,
            "profile_db_sha256": store.content_sha256,
        }
    except Exception:  # noqa: BLE001
        profile_meta = {}
    return {
        "reference_machine": tiers_data.get("reference_machine"),
        "hardware_profile": hardware.get("profile") or {},
        "catalog_version": catalog.version,
        "catalog_updated_at": catalog.updated_at,
        "strategy": strategy_info(strategy_id),
        "tier_deduplication": {
            "cross_tier_unique": True,
            "collision_order": list(priority_ids),
            "pool": "runtime_status=supported only; research/unsupported never used as fallback",
            "selection_policy": (
                "每档先独立选真实 fit/质量/可用性最合适模型；仅做跨档去重，不为了四档不同改推次优或未验证模型"
            ),
            "shortage_policy": "最优模型与其他档位冲突或候选不足时，本档留空并说明，不用次优模型硬凑，也不重复同一模型",
        },
        **profile_meta,
        "tiers": plans,
    }
