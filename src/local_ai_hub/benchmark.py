"""Performance estimation, VRAM breakdowns and local benchmark records.

The planner answers "will it fit?".  This module answers the follow-up
questions users actually care about:

* How fast will it run (tokens/s, seconds per image, minutes per video)?
* How confident are we?  ``local_verified`` > ``similar_hardware`` > ``estimated``.
* Where does the VRAM estimate come from (weights vs KV/activation overhead)?
* What did the machine really measure (Ollama ``/api/generate`` timings)?

Real measurements are stored in ``<data_dir>/benchmarks.json`` and reused only
when the hardware fingerprint matches, so an old benchmark from another GPU is
never presented as a local fact.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .tiers import SIZE_OVERHEAD_FACTOR, SIZE_OVERHEAD_GB, VRAM_PLANNING_RESERVE_GB, hardware_metrics

BENCHMARK_FILENAME = "benchmarks.json"
_PARAM_RE = re.compile(r"(?<![a-z0-9])(\d+(?:\.\d+)?)\s*b(?![a-z])", re.IGNORECASE)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def hardware_fingerprint(hardware: dict[str, Any]) -> str:
    """Stable short fingerprint used to match benchmark records to hardware."""

    acc = hardware.get("accelerator") or {}
    cpu = hardware.get("cpu") or {}
    gpu = str(acc.get("primary_gpu") or "cpu")[:40]
    vram = float(acc.get("vram_total_gb") or 0.0)
    ram = float((hardware.get("memory") or {}).get("total_gb") or 0.0)
    cpu_model = str(cpu.get("model") or "")[:32]
    return f"{gpu}|{vram:.1f}G-VRAM|{ram:.1f}G-RAM|{cpu_model}"


def _parse_params_b(model: dict[str, Any]) -> float | None:
    raw = model.get("params_b")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        return float(raw)
    text = f"{model.get('id') or ''} {model.get('name') or ''}"
    match = _PARAM_RE.search(text)
    if match:
        try:
            value = float(match.group(1))
        except ValueError:
            return None
        return value if value > 0 else None
    return None


def model_specs(model: dict[str, Any], benchmark: dict[str, Any] | None = None) -> dict[str, Any]:
    """Derive normalized database fields requested by the review document."""

    runtime = str(model.get("runtime") or "")
    deploy = model.get("deploy") or {}
    raw_ollama = deploy.get("ollama")
    ollama: dict[str, Any] = raw_ollama if isinstance(raw_ollama, dict) else {}
    category = str(model.get("category") or "")
    if runtime == "ollama":
        fmt = "GGUF"
        backends = ["CUDA（NVIDIA）", "CPU（降级）"]
    elif runtime == "comfyui":
        fmt = "Safetensors (ComfyUI)"
        backends = ["CUDA（NVIDIA）"]
    elif runtime == "python":
        fmt = "Safetensors / PyTorch"
        backends = ["CUDA（NVIDIA）", "CPU（较慢）"] if category == "text" else ["CUDA（NVIDIA）"]
    else:
        fmt = "Safetensors / GGUF"
        backends = ["CUDA（NVIDIA）"]
    context_length = model.get("context_length") or ollama.get("context_length")
    try:
        context_length = int(context_length) if context_length else None
    except (TypeError, ValueError):
        context_length = None
    params_b = _parse_params_b(model)
    verified = bool(benchmark and benchmark.get("tokens_per_sec"))
    return {
        "model_id": str(model.get("id") or ""),
        "parameters_b": round(params_b, 1) if params_b is not None else None,
        "quantization": str(model.get("quant") or "—"),
        "format": fmt,
        "disk_gb": round(float(model.get("size_gb") or 0.0), 2),
        "min_vram_gb": model.get("min_vram_gb"),
        "recommended_vram_gb": model.get("recommended_vram_gb"),
        "min_ram_gb": model.get("min_ram_gb"),
        "context_length": context_length,
        "supported_backends": backends,
        "benchmark_status": "local_verified" if verified else "estimated",
        "benchmark_status_label": "本机实测" if verified else "理论估算",
    }


def load_benchmarks(path: Path | str) -> list[dict[str, Any]]:
    file_path = Path(path)
    if not file_path.is_file():
        return []
    try:
        raw = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    records = raw.get("records") if isinstance(raw, dict) else raw
    if not isinstance(records, list):
        return []
    return [dict(item) for item in records if isinstance(item, dict)]


def save_benchmarks(path: Path | str, records: list[dict[str, Any]]) -> None:
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema_version": 1, "updated_at": datetime.now(UTC).isoformat(timespec="seconds"), "records": records}
    tmp = file_path.with_suffix(file_path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(file_path)


def latest_benchmark(
    records: list[dict[str, Any]],
    model_id: str,
    fingerprint: str | None = None,
) -> dict[str, Any] | None:
    matches = [
        r
        for r in records
        if str(r.get("model_id") or "") == model_id
        and (fingerprint is None or str(r.get("hardware_fingerprint") or "") == fingerprint)
        and r.get("tokens_per_sec")
    ]
    if not matches:
        return None
    return sorted(matches, key=lambda r: str(r.get("created_at") or ""))[-1]


def run_ollama_benchmark(
    model_id: str,
    ollama_model: str,
    *,
    base_url: str = "http://127.0.0.1:11434",
    prompt: str = "用三句话介绍本地 AI 部署的优势。",
    max_tokens: int = 96,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """Measure a real local text-model generation through Ollama's HTTP API."""

    url = base_url.rstrip("/") + "/api/generate"
    payload = {
        "model": ollama_model,
        "prompt": prompt,
        "stream": False,
        "options": {"num_predict": int(max_tokens), "temperature": 0.0},
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - local Ollama endpoint
            body = response.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(
            f"无法连接本机 Ollama（{base_url}）：{exc}。请先在工作台启动 Ollama 并加载模型 {ollama_model}，"
            "或确认 OLLAMA_HOST 地址"
        ) from exc
    elapsed = time.perf_counter() - started
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise RuntimeError("Ollama 返回了无法解析的响应") from exc

    eval_count = int(data.get("eval_count") or 0)
    eval_duration = float(data.get("eval_duration") or 0.0)
    if eval_count <= 0 or eval_duration <= 0:
        raise RuntimeError("Ollama 返回中缺少推理 token 或耗时数据，无法计算 tokens/s")
    tokens_per_sec = eval_count / (eval_duration / 1e9)
    load_duration = float(data.get("load_duration") or 0.0)
    prompt_eval_duration = float(data.get("prompt_eval_duration") or 0.0)
    total_duration = float(data.get("total_duration") or 0.0)
    return {
        "model_id": model_id,
        "ollama_model": ollama_model,
        "tokens_per_sec": round(tokens_per_sec, 2),
        "ttft_s": round((load_duration + prompt_eval_duration) / 1e9, 3),
        "total_s": round(total_duration / 1e9 if total_duration > 0 else elapsed, 2),
        "prompt_tokens": int(data.get("prompt_eval_count") or 0),
        "output_tokens": eval_count,
        "sample": str(data.get("response") or "")[:500],
        "base_url": base_url,
    }


def vram_breakdown(
    model: dict[str, Any],
    hardware: dict[str, Any],
    installed: dict[str, Any] | None = None,
    fit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Explain the VRAM/RAM estimate: weights + KV/activation overhead."""

    metrics = hardware_metrics(hardware)
    installed_size = float((installed or {}).get("local_size_gb") or 0.0) if (installed or {}).get("installed") else 0.0
    size = installed_size if installed_size > 0 else float(model.get("size_gb") or 0.0)
    computed_required = round(size * SIZE_OVERHEAD_FACTOR + SIZE_OVERHEAD_GB, 2)
    required = float((fit or {}).get("required_gb") or computed_required)
    overhead = round(max(0.0, required - size), 2)
    acc = hardware.get("accelerator") or {}
    vram_total = float(metrics["vram_gb"] or 0.0)
    has_cuda = metrics["has_cuda"] >= 1
    raw_free = acc.get("vram_free_gb")
    try:
        vram_free = float(raw_free) if raw_free is not None else vram_total
    except (TypeError, ValueError):
        vram_free = vram_total
    vram_free = max(0.0, min(vram_free, vram_total)) if vram_total > 0 else 0.0
    vram_cap = max(0.0, vram_free - min(vram_free, VRAM_PLANNING_RESERVE_GB)) if has_cuda else 0.0
    category = str(model.get("category") or "")
    if has_cuda:
        gap = max(0.0, round(required - vram_cap, 2))
        items = [
            {"label": "模型权重（磁盘体积）", "gb": round(size, 2)},
            {"label": "KV 缓存 / 激活 / 系统开销", "gb": overhead},
            {"label": "预计工作集合计", "gb": round(required, 2), "emphasis": True},
        ]
        note = (
            f"按目录 Q4/当前量化体积 × {SIZE_OVERHEAD_FACTOR:g} + {SIZE_OVERHEAD_GB:g} GB 估算；"
            "文本模型实际 KV 缓存会随上下文长度增长，图像/视频会随分辨率与帧数增长。"
        )
    else:
        gap = 0.0
        ram_avail = float(metrics["ram_available_gb"] or 0.0)
        items = [
            {"label": "模型权重（磁盘体积）", "gb": round(size, 2)},
            {"label": "运行时 / 激活开销", "gb": overhead},
            {"label": "预计内存工作集", "gb": round(required, 2), "emphasis": True},
        ]
        note = f"未检测到可用 NVIDIA CUDA，按纯 CPU 内存驻留估算；当前可用内存 {ram_avail:g} GB。"
    return {
        "model_id": str(model.get("id") or ""),
        "name": str(model.get("name") or model.get("id") or ""),
        "category": category,
        "size_gb": round(size, 2),
        "weights_gb": round(size, 2),
        "overhead_gb": overhead,
        "total_gb": round(required, 2),
        "vram_total_gb": round(vram_total, 2),
        "available_vram_gb": round(vram_free, 2),
        "usable_vram_gb": round(vram_cap, 2),
        "vram_gap_gb": round(gap, 2),
        "items": items,
        "note": note,
    }


def estimate_performance(
    model: dict[str, Any],
    hardware: dict[str, Any],
    benchmark: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Estimate runtime metrics, using local measurements when available."""

    fingerprint = hardware_fingerprint(hardware)
    metrics = hardware_metrics(hardware)
    vram = float(metrics["vram_gb"] or 0.0)
    ram = float(metrics["ram_gb"] or 0.0)
    cpu_only = metrics["has_cuda"] < 1
    vscale = 0.2 if cpu_only else _clamp((max(vram, 4.0) / 8.0) ** 0.45, 0.35, 2.3)
    size = max(0.8, float(model.get("size_gb") or 1.0))
    speed = _clamp(float(model.get("speed_score") or 7.0) / 10.0, 0.3, 1.0)
    category = str(model.get("category") or "text")
    base = {
        "model_id": str(model.get("id") or ""),
        "category": category,
        "hardware_fingerprint": fingerprint,
        "hardware_summary": (f"纯 CPU / {ram:g} GB 内存" if cpu_only else f"{vram:g} GB 显存 / {ram:g} GB 内存"),
    }

    if benchmark and benchmark.get("tokens_per_sec"):
        tok_s = float(benchmark["tokens_per_sec"])
        ttft = float(benchmark.get("ttft_s") or 0.0)
        return {
            **base,
            "confidence": "local_verified",
            "confidence_label": "本机实测",
            "source": f"Ollama 本机实测（{benchmark.get('created_at') or '最近一次'}）",
            "primary_value": round(tok_s, 2),
            "primary_unit": "tokens/s",
            "headline": f"{tok_s:g} tokens/s · 首字延迟 {ttft:g} s",
            "items": [
                {"label": "生成速度", "value": f"{tok_s:g} tokens/s"},
                {"label": "首字延迟", "value": f"{ttft:g} s"},
                {"label": "512 tokens 耗时", "value": f"{512 / max(tok_s, 0.01) + ttft:.1f} s"},
                {"label": "输出样本", "value": "已记录在本机跑分库"},
            ],
            "note": "数值来自本机 Ollama 实测（temperature=0，固定提示词），可直接作为选型依据。",
        }

    if category == "image":
        sec = (2.2 + size * 1.65 / (max(0.35, vscale) * (0.6 + speed * 0.6))) * (5.0 if cpu_only else 1.0)
        items = [
            {"label": "1024×1024 单张耗时", "value": f"约 {sec:.1f} 秒"},
            {"label": "连续 4 张", "value": f"约 {sec * 3.4:.0f} 秒"},
            {"label": "峰值显存估算", "value": f"约 {size * SIZE_OVERHEAD_FACTOR + SIZE_OVERHEAD_GB:.1f} GB"},
        ]
        headline = f"约 {sec:.1f} 秒/张（1024²）"
        primary_value, primary_unit = round(sec, 1), "秒/张"
    elif category == "video":
        minutes = (size * 0.55 + 0.4) / (max(0.35, vscale) * (0.5 + speed * 0.7)) * (8.0 if cpu_only else 1.0)
        items = [
            {"label": "5 秒 480p 片段", "value": f"约 {minutes:.1f} 分钟"},
            {"label": "10 秒 720p 片段", "value": f"约 {minutes * 3.2:.0f} 分钟"},
            {
                "label": "峰值显存估算",
                "value": f"约 {size * SIZE_OVERHEAD_FACTOR + SIZE_OVERHEAD_GB:.1f} GB（另需 VAE 余量）",
            },
        ]
        headline = f"约 {minutes:.1f} 分钟/5 秒片段"
        primary_value, primary_unit = round(minutes, 1), "分钟/5秒"
    elif category == "audio":
        rtf = max(1.2, 9.0 * speed * (1.0 / size) ** 0.5 * vscale) if not cpu_only else 1.0
        items = [
            {"label": "实时率", "value": f"约 {rtf:.1f}×（1 分钟音频约 {60 / rtf:.0f} 秒）"},
            {"label": "首包延迟估算", "value": f"约 {0.5 + size * 0.35:.1f} 秒"},
        ]
        headline = f"实时率约 {rtf:.1f}×"
        primary_value, primary_unit = round(rtf, 1), "× 实时"
    elif category == "3d":
        sec = (12.0 + size * 10.0 / max(0.35, vscale) / max(0.5, speed)) * (6.0 if cpu_only else 1.0)
        items = [
            {"label": "单资产生成", "value": f"约 {sec:.0f} 秒"},
            {"label": "内存 / 显存需求", "value": f"约 {size * SIZE_OVERHEAD_FACTOR + SIZE_OVERHEAD_GB:.1f} GB"},
        ]
        headline = f"约 {sec:.0f} 秒/资产"
        primary_value, primary_unit = round(sec, 0), "秒/资产"
    else:
        tok_s = max(0.1, 78.0 * speed * (1.0 / size) ** 0.62 * (0.16 if cpu_only else vscale))
        ttft = (0.45 + size * 0.12 / max(0.3, vscale)) * (3.0 if cpu_only else 1.0)
        items = [
            {"label": "生成速度估算", "value": f"约 {tok_s:.1f} tokens/s"},
            {"label": "首字延迟估算", "value": f"约 {ttft:.1f} 秒"},
            {"label": "512 tokens 耗时", "value": f"约 {512 / tok_s + ttft:.0f} 秒"},
            {"label": "建议上下文", "value": "8K–32K（8GB 显存建议 16K 内）" if vram and vram <= 10 else "32K–128K"},
        ]
        headline = f"约 {tok_s:.1f} tokens/s"
        primary_value, primary_unit = round(tok_s, 1), "tokens/s"

    return {
        **base,
        "confidence": "estimated",
        "confidence_label": "理论估算",
        "source": "基于模型体积、速度分与当前硬件的启发式估算，未在本机实测",
        "primary_value": primary_value,
        "primary_unit": primary_unit,
        "headline": headline,
        "items": items,
        "note": "点击上方「运行本机跑分」后，文本模型会用 Ollama 实测值替换理论估算（可信度：本机实测）。",
    }
