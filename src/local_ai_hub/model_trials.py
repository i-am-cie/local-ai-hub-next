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
from .h3_reference import H3_NVFP4_DISPLAY_NAME
from .tiers import build_tier_plan, evaluate_model, hardware_metrics

QWEN_IMAGE_DISPLAY_NAME = "Qwen-Image 2.1 INT8（本机）"
TRIAL_STATE_FILENAME = "model_trials.json"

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


def _h3_nvfp4_preferred(hardware: dict[str, Any]) -> bool:
    """Match the onboarding recommendation: 8GB+ CUDA with >=30GB RAM uses H3 NVFP4."""

    metrics = hardware_metrics(hardware)
    return bool(
        float(metrics.get("has_cuda") or 0.0) >= 1.0
        and float(metrics.get("vram_gb") or 0.0) >= 8.0
        and float(metrics.get("ram_gb") or 0.0) >= 30.0
    )


def _bundle_names(
    plan: dict[str, Any], *, prefer_h3_video: bool = False, prefer_qwen_image: bool = False
) -> list[dict[str, str]]:
    names: list[dict[str, str]] = []
    for cat in plan.get("categories") or []:
        category = str(cat.get("category") or "")
        if category not in {"image", "video", "3d"}:
            continue
        primary = cat.get("primary") or {}
        model = primary.get("model") if isinstance(primary, dict) else None
        if isinstance(model, dict) and model.get("name"):
            name = str(model.get("name"))
            if category == "video" and prefer_h3_video:
                name = H3_NVFP4_DISPLAY_NAME
            elif category == "image" and prefer_qwen_image:
                name = QWEN_IMAGE_DISPLAY_NAME
            names.append({"category": category, "name": name})
    return names


def _tier_resource_summary(configs: list[dict[str, Any]]) -> tuple[str, str]:
    if any(c["fit"]["uses_disk_streaming"] for c in configs):
        return "部分配置可能写入磁盘", "amber"
    if any(c["fit"]["needs_offload"] for c in configs):
        return "部分配置走内存卸载（不写盘）", "cyan"
    if any(c["fit"]["fit"] != "ideal" for c in configs):
        return "可运行，部分配置需就近释放资源（不写盘）", "cyan"
    return "全部全量驻留显存", "green"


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
        deduped.append({**card, "configs": configs, "resource_label": label, "resource_tone": tone})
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
    categories = core_catalog.categories()
    community = community_stats or {}
    prefer_h3_video = _h3_nvfp4_preferred(hardware)
    prefer_qwen_image = prefer_h3_video
    tier_cards: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()

    for tier in tiers_data.get("tiers") or []:
        tier_id = str(tier.get("id") or "")
        if not tier_id:
            continue
        plan = build_tier_plan(
            tier,
            hardware,
            core_catalog,
            installed=installed_map,
            categories=categories,
            launch_context=None,
            strategy=None,
        )
        text_cat = next((c for c in plan.get("categories") or [] if c.get("category") == "text"), None)
        if not text_cat:
            continue
        raw_items: list[dict[str, Any]] = []
        if text_cat.get("primary"):
            raw_items.append(text_cat["primary"])
        raw_items.extend(text_cat.get("alternatives") or [])

        configs: list[dict[str, Any]] = []
        for item in raw_items:
            model = item.get("model") or {}
            model_id = str(model.get("id") or "")
            pair = (tier_id, model_id)
            if not model_id or pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            life_model = lifecycle_catalog.get(model_id)
            if not isinstance(life_model, dict):
                continue
            ollama = (life_model.get("deploy") or {}).get("ollama") or {}
            pull = str(ollama.get("pull") or "").strip()
            if not pull:
                continue
            fit = dict(item.get("fit") or {})
            installed = bool(item.get("installed")) or bool((installed_map.get(model_id) or {}).get("installed"))
            record = latest_benchmark(benchmark_records, model_id, fingerprint)
            prediction = estimate_performance(model, hardware, benchmark=record)
            numeric = predict_text_metrics(model, hardware, benchmark=record)
            resource_label, resource_tone = resource_label_for_fit(fit)
            comm = community.get(model_id)
            configs.append(
                {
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
                }
            )
        if not configs:
            continue
        summary = plan.get("summary") or {}
        mode = str(summary.get("resource_mode") or ("empty" if not configs else "resident"))
        tier_resource_label, tier_resource_tone = _tier_resource_summary(configs)
        tier_cards.append(
            {
                "id": tier_id,
                "name": str(tier.get("name") or tier_id),
                "english": str(tier.get("english") or ""),
                "tagline": str(tier.get("tagline") or ""),
                "description": str(tier.get("description") or ""),
                "color": str(tier.get("color") or ""),
                "recommended": tier_id == recommended_tier,
                "resource_mode": mode,
                "resource_label": tier_resource_label,
                "resource_tone": tier_resource_tone,
                "bundles": _bundle_names(plan, prefer_h3_video=prefer_h3_video, prefer_qwen_image=prefer_qwen_image),
                "configs": configs,
            }
        )

    tier_cards = _dedupe_trial_cards(tier_cards)
    metrics = hardware_metrics(hardware)
    return {
        "generated_at": _now(),
        "hardware": {
            "summary": str((hardware.get("profile") or {}).get("summary") or hardware.get("summary") or ""),
            "gpu_name": str((hardware.get("accelerator") or {}).get("primary_gpu") or ""),
            "vram_gb": round(float(metrics["vram_gb"] or 0.0), 1),
            "ram_gb": round(float(metrics["ram_gb"] or 0.0), 1),
            "has_cuda": bool(metrics["has_cuda"] >= 1),
            "fingerprint": fingerprint,
        },
        "recommended_tier": recommended_tier,
        "tiers": tier_cards,
        "last_run": last_run or empty_trial_state()["run"],
    }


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
