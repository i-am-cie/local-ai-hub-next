"""Selectable recommendation strategies with explainable weighted scoring.

The tier planner used to sort candidates by the curated ``preferred`` list
before looking at hardware fit or model quality.  This module replaces that
hard-coded ordering with six transparent strategies.  Every candidate receives
a 0-100 score plus a component breakdown so the desktop UI (and API) can
explain *why* a model was selected.

The curated list is still useful as an editorial tie-breaker, but it only
contributes a small ``editorial`` weight instead of dominating the result.
"""

from __future__ import annotations

from typing import Any

STRATEGY_ORDER = ("balanced", "speed", "quality", "low_resource", "installed_first", "extreme")
DEFAULT_STRATEGY = "balanced"

# Weights must sum to 1.0 for every strategy (validated by tests).
RECOMMENDATION_STRATEGIES: dict[str, dict[str, Any]] = {
    "balanced": {
        "id": "balanced",
        "name": "均衡模式",
        "badge": "推荐",
        "description": "硬件适配、模型质量、速度、稳定性与本地可用性加权，适合作为默认方案。",
        "weights": {
            "fit": 0.30,
            "quality": 0.25,
            "speed": 0.20,
            "stability": 0.15,
            "local": 0.05,
            "editorial": 0.05,
        },
    },
    "speed": {
        "id": "speed",
        "name": "极速模式",
        "badge": "快",
        "description": "优先响应速度和低首字延迟，适合日常问答与编程补全。",
        "weights": {
            "fit": 0.22,
            "quality": 0.10,
            "speed": 0.42,
            "stability": 0.12,
            "local": 0.09,
            "editorial": 0.05,
        },
    },
    "quality": {
        "id": "quality",
        "name": "质量优先",
        "badge": "质",
        "description": "在硬件可承载的前提下优先质量分更高的模型，适合复杂推理与创作。",
        "weights": {
            "fit": 0.24,
            "quality": 0.46,
            "speed": 0.06,
            "stability": 0.14,
            "local": 0.05,
            "editorial": 0.05,
        },
    },
    "low_resource": {
        "id": "low_resource",
        "name": "低资源模式",
        "badge": "省",
        "description": "优先体积小、显存/内存占用低的模型，适合后台常驻或边用边省资源。",
        "weights": {
            "fit": 0.24,
            "quality": 0.14,
            "speed": 0.14,
            "stability": 0.12,
            "local": 0.06,
            "editorial": 0.04,
            "resource": 0.26,
        },
    },
    "installed_first": {
        "id": "installed_first",
        "name": "已安装优先",
        "badge": "本机",
        "description": "优先复用本机已扫描/已部署模型，减少下载与等待时间。",
        "weights": {
            "fit": 0.24,
            "quality": 0.16,
            "speed": 0.06,
            "stability": 0.11,
            "local": 0.39,
            "editorial": 0.04,
        },
    },
    "extreme": {
        "id": "extreme",
        "name": "极限榨干",
        "badge": "极限",
        "description": (
            "允许磁盘流式加载候选与高质量大模型同场评分，偏向压榨硬件上限；仅当模型超出显存+内存时才按需使用 SSD 流式。"
        ),
        "weights": {
            "fit": 0.18,
            "quality": 0.36,
            "speed": 0.10,
            "stability": 0.14,
            "local": 0.08,
            "editorial": 0.14,
        },
    },
}

_FIT_SCORE = {"ideal": 1.0, "good": 0.82, "tight": 0.6, "extreme": 0.34, "insufficient": 0.0}
_STABILITY_SCORE = {"ideal": 1.0, "good": 0.9, "tight": 0.66, "extreme": 0.3, "insufficient": 0.0}

# Fit -> coarse compatibility level (supported / degraded / unsupported). The
# recommender owns the authoritative CPU-only vs CUDA distinction; this map is a
# convenience for strategy-level badges and stays backward compatible.
COMPATIBILITY_FOR_FIT = {
    "ideal": "supported",
    "good": "supported",
    "tight": "degraded",
    "extreme": "degraded",
    "insufficient": "unsupported",
}
COMPATIBILITY_LABELS = {
    "supported": "可直接运行",
    "degraded": "可降级运行",
    "unsupported": "当前硬件不满足",
}


def compatibility_for_fit(fit: dict[str, Any] | None) -> str:
    """Return the coarse compatibility level for a fit result dict."""

    fit_key = str((fit or {}).get("fit") or "insufficient")
    return COMPATIBILITY_FOR_FIT.get(fit_key, "unsupported")


def normalize_strategy(strategy: str | None) -> str:
    """Return a valid strategy id, falling back to ``balanced``."""

    key = str(strategy or "").strip().lower()
    return key if key in RECOMMENDATION_STRATEGIES else DEFAULT_STRATEGY


def strategy_info(strategy: str | None) -> dict[str, Any]:
    key = normalize_strategy(strategy)
    return {"id": key, **{k: v for k, v in RECOMMENDATION_STRATEGIES[key].items() if k != "id"}}


def list_strategies() -> list[dict[str, Any]]:
    return [strategy_info(key) for key in STRATEGY_ORDER]


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def score_candidate(
    model: dict[str, Any],
    fit: dict[str, Any],
    installed: bool,
    strategy: str | None,
    preferred_rank: int = 10_000,
) -> dict[str, Any]:
    """Score one candidate under ``strategy`` and return component breakdown."""

    info = RECOMMENDATION_STRATEGIES[normalize_strategy(strategy)]
    weights: dict[str, float] = info["weights"]
    fit_key = str(fit.get("fit") or "insufficient")
    required = float(fit.get("required_gb") or 0.0)
    if required <= 0:
        required = float(model.get("size_gb") or 0.0)
    components: dict[str, float] = {
        "fit": _FIT_SCORE.get(fit_key, 0.0),
        "quality": _clamp(float(model.get("quality_score") or 0.0) / 10.0),
        "speed": _clamp(float(model.get("speed_score") or 0.0) / 10.0),
        "stability": _STABILITY_SCORE.get(fit_key, 0.0),
        "local": 1.0 if installed else 0.0,
        "editorial": _clamp(1.0 - preferred_rank / 4.0) if preferred_rank < 10_000 else 0.0,
        # Smaller footprint -> closer to 1.0.  24 GB is treated as "large".
        "resource": _clamp(1.0 - required / 24.0),
    }
    raw = sum(components[name] * weights.get(name, 0.0) for name in components)
    score = round(raw * 100.0, 2)
    breakdown = {
        name: {
            "score": round(components[name], 3),
            "weight": weights.get(name, 0.0),
            "contribution": round(components[name] * weights.get(name, 0.0) * 100.0, 2),
        }
        for name in ("fit", "quality", "speed", "stability", "local", "editorial", "resource")
        if name in weights
    }
    return {
        "strategy": info["id"],
        "score": score,
        "breakdown": breakdown,
    }


def candidate_sort_key(
    model: dict[str, Any],
    fit: dict[str, Any],
    installed: bool,
    preferred_rank: int,
    strategy: str | None,
    *,
    allow_extreme_first: bool = False,
) -> tuple[Any, ...]:
    """Sort key: residency guard, then weighted score, then tie-breakers."""

    key = normalize_strategy(strategy)
    evaluated = score_candidate(model, fit, installed, key, preferred_rank)
    is_extreme = 0 if (allow_extreme_first or key == "extreme") else (1 if fit.get("fit") == "extreme" else 0)
    return (
        is_extreme,
        -evaluated["score"],
        preferred_rank,
        -_FIT_SCORE.get(str(fit.get("fit") or ""), 0.0),
        str(model.get("id") or ""),
    )
