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

import contextlib
import json
import math
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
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
        "release": str(model.get("release") or "—"),
        "benchmark_status": "local_verified" if verified else "estimated",
        "benchmark_status_label": "本机实测" if verified else "理论估算，未在本机验证",
    }


def credibility_for_model(
    model: dict[str, Any],
    hardware: dict[str, Any],
    benchmark: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Unified data-credibility block for model details."""

    specs = model_specs(model, benchmark)
    summary = (hardware.get("profile") or {}).get("summary") or ""
    acc = hardware.get("accelerator") or {}
    if not summary:
        vram = float(acc.get("vram_total_gb") or 0.0)
        ram = float((hardware.get("memory") or {}).get("total_gb") or 0.0)
        summary = (
            f"{acc.get('primary_gpu') or 'CPU'} · {vram:g} GB 显存 / {ram:g} GB 内存"
            if vram > 0
            else f"纯 CPU / {ram:g} GB 内存"
        )
    if benchmark and benchmark.get("tokens_per_sec"):
        created = str(benchmark.get("created_at") or "")
        data_time = created[:10] if created else "—"
        quant = str(model.get("quant") or "—")
        mode = f"Ollama，{quant}" + (
            "（流式实测）" if benchmark.get("ttft_kind") == "first_token" else "（历史估算值）"
        )
        return {
            "conclusion": "local_verified",
            "conclusion_label": "适配结论：本机实测",
            "data_time": data_time,
            "hardware_summary": str(benchmark.get("hardware_summary") or summary),
            "test_mode": mode,
            "confidence": "高",
            "confidence_label": "可信度：高（本机实测）",
            "benchmark_status": "local_verified",
            "benchmark_status_label": "本机实测",
            "estimated": False,
            "note": "数值来自本机实测，可直接作为选型依据。",
        }
    return {
        "conclusion": "estimated",
        "conclusion_label": "适配结论：理论估算，未在本机验证",
        "data_time": str(specs.get("release") or "—"),
        "hardware_summary": summary,
        "test_mode": f"模拟（Ollama，{model.get('quant') or '—'}）",
        "confidence": "低",
        "confidence_label": "可信度：低（理论估算）",
        "benchmark_status": "estimated",
        "benchmark_status_label": "理论估算，未在本机验证",
        "estimated": True,
        "note": "官方最低配置来自模型目录；运行时间为项目估算，未在本机验证。",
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
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Stream a real local text-model generation through Ollama's HTTP API.

    Measures wall-clock first-token latency (cold and hot), cold start, prompt
    processing speed, generation speed and total time from streamed NDJSON.
    Optional ``progress_cb`` receives coarse progress events during the cold
    generation so callers (e.g. onboarding model trials) can render a live bar.
    """

    def _emit(payload: dict[str, Any]) -> None:
        if progress_cb is None:
            return
        with contextlib.suppress(Exception):  # observer must never break measurement
            progress_cb(payload)

    if progress_cb is not None:
        _emit({"stage": "load", "percent": 5, "generated_chars": 0})
    url = base_url.rstrip("/") + "/api/generate"
    headers = {"Content-Type": "application/json"}

    def _open(payload: dict[str, Any]) -> Any:
        request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        try:
            return urllib.request.urlopen(request, timeout=timeout)  # noqa: S310 - local Ollama endpoint
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(
                f"无法连接本机 Ollama（{base_url}）：{exc}。请先在工作台启动 Ollama 并加载模型 {ollama_model}，"
                "或确认 OLLAMA_HOST 地址"
            ) from exc

    def _stream(
        payload: dict[str, Any],
        stop_after_first: bool = False,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        first_token_at: float | None = None
        chunks: list[str] = []
        final: dict[str, Any] = {}
        response = _open(payload)
        try:
            with response:
                lines: Any
                if hasattr(response, "__iter__"):
                    lines = response
                else:
                    lines = response.read().decode("utf-8", errors="replace").splitlines()
                for raw_line in lines:
                    line = raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, bytes) else str(raw_line)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    piece = str(event.get("response") or "")
                    if piece:
                        if first_token_at is None:
                            first_token_at = time.perf_counter() - started
                        if not stop_after_first:
                            chunks.append(piece)
                            if on_progress is not None:
                                with contextlib.suppress(Exception):
                                    on_progress(
                                        {
                                            "stage": "generate",
                                            "percent": min(
                                                95, 8 + int(len("".join(chunks)) * 87 / max(1, max_tokens * 3))
                                            ),
                                            "generated_chars": sum(len(c) for c in chunks),
                                            "first_token_s": first_token_at,
                                        }
                                    )
                        else:
                            break
                    if event.get("error"):
                        raise RuntimeError(f"Ollama 返回错误：{event['error']}")
                    if event.get("done") or any(k in event for k in ("eval_count", "total_duration")):
                        final = event
                    elif event:
                        final.update({k: v for k, v in event.items() if k != "response"})
        except RuntimeError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise RuntimeError(f"读取 Ollama 流式响应失败：{exc}") from exc
        elapsed = time.perf_counter() - started
        return {
            "final": final,
            "sample": "".join(chunks)[:500],
            "first_token_wall_s": first_token_at,
            "elapsed": elapsed,
        }

    cold = _stream(
        {
            "model": ollama_model,
            "prompt": prompt,
            "stream": True,
            "options": {"num_predict": int(max_tokens), "temperature": 0.0},
        },
        on_progress=progress_cb,
    )
    if progress_cb is not None:
        _emit({"stage": "verify", "percent": 96})
    data = cold["final"]
    elapsed = float(cold["elapsed"])
    eval_count = int(data.get("eval_count") or 0)
    eval_duration = float(data.get("eval_duration") or 0.0)
    if eval_count <= 0 or eval_duration <= 0:
        raise RuntimeError("Ollama 返回中缺少推理 token 或耗时数据，无法计算 tokens/s")
    tokens_per_sec = eval_count / (eval_duration / 1e9)
    load_s = float(data.get("load_duration") or 0.0) / 1e9
    prompt_eval_duration = float(data.get("prompt_eval_duration") or 0.0)
    prompt_eval_count = int(data.get("prompt_eval_count") or 0)
    total_duration = float(data.get("total_duration") or 0.0)
    wall_ttft = cold["first_token_wall_s"]
    ttft_s = float(wall_ttft) if wall_ttft is not None else (load_s + prompt_eval_duration / 1e9)
    cold_start_s = load_s if load_s > 0 else ttft_s

    hot_ttft: float | None = None
    try:
        hot = _stream(
            {
                "model": ollama_model,
                "prompt": "你好",
                "stream": True,
                "options": {"num_predict": 1, "temperature": 0.0},
            },
            stop_after_first=True,
        )
        if hot["first_token_wall_s"] is not None:
            hot_ttft = float(hot["first_token_wall_s"])
    except RuntimeError:
        hot_ttft = None

    prompt_tps = (
        prompt_eval_count / (prompt_eval_duration / 1e9) if prompt_eval_count > 0 and prompt_eval_duration > 0 else None
    )
    return {
        "model_id": model_id,
        "ollama_model": ollama_model,
        "tokens_per_sec": round(tokens_per_sec, 2),
        "ttft_s": round(ttft_s, 3),
        "cold_start_s": round(cold_start_s, 3),
        "hot_ttft_s": round(hot_ttft, 3) if hot_ttft is not None else None,
        "prompt_eval_tokens_per_sec": round(prompt_tps, 2) if prompt_tps is not None else None,
        "total_s": round(total_duration / 1e9 if total_duration > 0 else elapsed, 2),
        "prompt_tokens": prompt_eval_count,
        "output_tokens": eval_count,
        "sample": str(cold["sample"] or ""),
        "base_url": base_url,
        "measurement": "streaming",
        "ttft_kind": "first_token",
    }


def query_ollama_loaded_model(
    base_url: str,
    ollama_model: str,
    *,
    timeout: float = 1.5,
) -> dict[str, Any]:
    """Read the loaded model's real memory footprint from Ollama ``/api/ps``."""

    def _matches(candidate: Any) -> bool:
        left = str(candidate or "").strip().lower()
        right = str(ollama_model or "").strip().lower()
        if not left or not right:
            return False
        return left == right or left.split(":", 1)[0] == right.split(":", 1)[0]

    try:
        request = urllib.request.Request(base_url.rstrip("/") + "/api/ps", method="GET")
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - local Ollama endpoint
            data = json.loads(response.read().decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001 - load telemetry is best effort
        return {}
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        return {}
    for item in models:
        if not isinstance(item, dict):
            continue
        if not any(_matches(item.get(key)) for key in ("name", "model")):
            continue
        raw_size = item.get("size")
        raw_vram = item.get("size_vram")
        if not isinstance(raw_size, (int, float)) or isinstance(raw_size, bool) or raw_size <= 0:
            return {}
        total_gb = round(float(raw_size) / (1024**3), 2)
        result: dict[str, Any] = {"loaded_total_gb": total_gb}
        if isinstance(raw_vram, (int, float)) and not isinstance(raw_vram, bool) and raw_vram >= 0:
            vram_gb = round(float(raw_vram) / (1024**3), 2)
            result["loaded_vram_gb"] = vram_gb
            result["loaded_ram_gb"] = round(max(0.0, total_gb - vram_gb), 2)
        return result
    return {}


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
    vram_live_known = False
    vram_free = 0.0
    if has_cuda and vram_total > 0 and raw_free is not None and not isinstance(raw_free, bool):
        try:
            parsed_free = float(raw_free)
        except (TypeError, ValueError):
            parsed_free = float("nan")
        if math.isfinite(parsed_free) and parsed_free >= 0:
            vram_free = max(0.0, min(parsed_free, vram_total))
            vram_live_known = True
    vram_cap = max(0.0, vram_free - min(vram_free, VRAM_PLANNING_RESERVE_GB)) if has_cuda and vram_live_known else 0.0
    category = str(model.get("category") or "")
    if has_cuda:
        gap = max(0.0, round(required - vram_cap, 2)) if vram_live_known else 0.0
        items = [
            {"label": "模型权重（磁盘体积）", "gb": round(size, 2)},
            {"label": "KV 缓存 / 激活 / 系统开销", "gb": overhead},
            {"label": "预计工作集合计", "gb": round(required, 2), "emphasis": True},
        ]
        note = (
            f"按目录 Q4/当前量化体积 × {SIZE_OVERHEAD_FACTOR:g} + {SIZE_OVERHEAD_GB:g} GB 估算；"
            "文本模型实际 KV 缓存会随上下文长度增长，图像/视频会随分辨率与帧数增长。"
        )
        if not vram_live_known:
            note += " 当前实时显存未知（nvidia-smi 未返回数据），不计算实时缺口。"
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
        "vram_live_known": vram_live_known if has_cuda else False,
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
        streaming = benchmark.get("ttft_kind") == "first_token"
        ttft_label = "首 token 延迟" if streaming else "首字延迟（历史估算值）"
        cold = benchmark.get("cold_start_s")
        hot = benchmark.get("hot_ttft_s")
        prompt_tps = benchmark.get("prompt_eval_tokens_per_sec")
        items = [
            {"label": "生成速度", "value": f"{tok_s:g} tokens/s"},
            {"label": ttft_label, "value": f"{ttft:g} s"},
        ]
        if cold is not None:
            items.append({"label": "冷启动", "value": f"{float(cold):g} s"})
        if hot is not None:
            items.append({"label": "热启动首 token", "value": f"{float(hot):g} s"})
        if prompt_tps is not None:
            items.append({"label": "提示词处理速度", "value": f"{float(prompt_tps):g} tokens/s"})
        items.append({"label": "512 tokens 耗时", "value": f"{512 / max(tok_s, 0.01) + ttft:.1f} s"})
        items.append({"label": "总耗时", "value": f"{float(benchmark.get('total_s') or 0.0):g} s"})
        items.append({"label": "输出样本", "value": "已记录在本机跑分库"})
        return {
            **base,
            "confidence": "local_verified",
            "confidence_label": "本机实测",
            "source": f"Ollama 本机实测（{benchmark.get('created_at') or '最近一次'}）",
            "primary_value": round(tok_s, 2),
            "primary_unit": "tokens/s",
            "headline": f"{tok_s:g} tokens/s · {ttft_label} {ttft:g} s",
            "items": items,
            "note": (
                "数值来自本机 Ollama 流式实测（temperature=0，固定提示词），可直接作为选型依据。"
                if streaming
                else "该记录来自旧版非流式跑分，首字延迟为加载+提示词耗时（历史估算值），建议重新跑分。"
            ),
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
