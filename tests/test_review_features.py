"""Tests for the v0.5 review-driven features.

Covers: selectable recommendation strategies, dual theoretical/current fit,
hardware multi-GPU/backend summary, benchmark persistence/HTTP timing,
VRAM breakdown, runtime estimates, upgrade simulator and the performance page.
"""

from __future__ import annotations

import copy
import json
import time
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QLabel  # noqa: E402

from local_ai_hub import benchmark as bench
from local_ai_hub import hardware as hw
from local_ai_hub.recommendation_strategy import (
    RECOMMENDATION_STRATEGIES,
    STRATEGY_ORDER,
    candidate_sort_key,
    list_strategies,
    normalize_strategy,
    score_candidate,
    strategy_info,
)
from local_ai_hub.tiers import build_tier_plan, evaluate_model
from local_ai_hub.upgrade_simulator import simulate_hardware_upgrade


def _tier(tiers_data: dict[str, Any], tier_id: str) -> dict[str, Any]:
    return next(t for t in tiers_data["tiers"] if t["id"] == tier_id)


# --------------------------------------------------------------------- strategies
def test_strategy_registry_weights_and_normalization() -> None:
    assert STRATEGY_ORDER == ("balanced", "speed", "quality", "low_resource", "installed_first", "extreme")
    assert len(list_strategies()) == 6
    for key, info in RECOMMENDATION_STRATEGIES.items():
        assert abs(sum(info["weights"].values()) - 1.0) < 1e-9, key
        assert info["description"]
    assert normalize_strategy("QUALITY") == "quality"
    assert normalize_strategy("bogus") == "balanced"
    assert normalize_strategy(None) == "balanced"
    assert strategy_info("speed")["id"] == "speed"


def test_score_candidate_components_and_installed_bonus() -> None:
    model = {"id": "m1", "quality_score": 9.0, "speed_score": 8.0, "size_gb": 4.0}
    fit = {"fit": "ideal", "usable": True, "required_gb": 4.8}
    not_installed = score_candidate(model, fit, False, "balanced", preferred_rank=0)
    installed = score_candidate(model, fit, True, "balanced", preferred_rank=0)
    assert installed["score"] > not_installed["score"]
    assert set(not_installed["breakdown"]) == {"fit", "quality", "speed", "stability", "local", "editorial"}
    assert not_installed["breakdown"]["fit"]["score"] == 1.0
    assert "resource" in score_candidate(model, fit, False, "low_resource")["breakdown"]

    # Curated preferred rank is only a tie-breaker, not the primary key.
    better_fit = {"fit": "ideal", "usable": True, "required_gb": 3.0}
    worse_fit = {"fit": "good", "usable": True, "required_gb": 7.0}
    low_rank = candidate_sort_key({**model, "id": "a", "quality_score": 6.0}, worse_fit, False, 0, "quality")
    high_rank = candidate_sort_key({**model, "id": "b"}, better_fit, False, 99, "quality")
    assert high_rank < low_rank


def test_build_tier_plan_uses_selectable_strategy(
    tiers_data: dict[str, Any], catalog: Any, reference_hardware: dict[str, Any]
) -> None:
    installed = {
        "qwen3.5-4b": {"installed": True, "local_size_gb": 3.5, "paths": [], "matched_files": []},
    }
    plan = build_tier_plan(
        _tier(tiers_data, "balanced"),
        reference_hardware,
        catalog,
        installed=installed,
        strategy="installed_first",
    )
    assert plan["recommendation_strategy"]["id"] == "installed_first"
    text = next(c for c in plan["categories"] if c["category"] == "text")
    assert text["primary"]["model"]["id"] == "qwen3.5-4b"
    assert text["primary"]["recommendation_score"]["strategy"] == "installed_first"
    assert "breakdown" in text["primary"]["recommendation_score"]
    assert "current_runnable_categories" in plan["summary"]
    assert "current_needs_release_categories" in plan["summary"]


# -------------------------------------------------------------- dual-state fit
def test_evaluate_model_reports_current_resource_gap_on_busy_gpu(
    tiers_data: dict[str, Any], catalog: Any, reference_hardware: dict[str, Any]
) -> None:
    hw_busy = copy.deepcopy(reference_hardware)
    hw_busy["accelerator"]["vram_free_gb"] = 1.0
    hw_busy["memory"]["available_gb"] = 2.0
    model = catalog.get("qwen3.5-9b")
    fit = evaluate_model(model, hw_busy, _tier(tiers_data, "balanced"))
    assert fit["usable"] is True  # theoretical planning (total memory) still fits
    assert fit["theoretical_runnable"] is True
    assert fit["current_runnable"] is False
    assert fit["current_status"] == "needs_release"
    assert fit["current_status_label"] == "当前需释放资源"
    assert fit["current_vram_available_gb"] == 1.0
    assert fit["current_gap_gb"] > 0
    assert fit["current_vram_gap_gb"] > 0
    assert "当前资源不足" in " ".join(fit["warnings"])
    assert "显存" in fit["current_hint"]


def test_evaluate_model_current_runnable_when_gpu_is_idle(
    tiers_data: dict[str, Any], catalog: Any, reference_hardware: dict[str, Any]
) -> None:
    hw_idle = copy.deepcopy(reference_hardware)
    hw_idle["accelerator"]["vram_free_gb"] = 7.0
    hw_idle["gpus"][0]["vram_free_gb"] = 7.0
    hw_idle["memory"]["available_gb"] = 12.0
    model = catalog.get("qwen3.5-4b")
    fit = evaluate_model(model, hw_idle, _tier(tiers_data, "balanced"))
    assert fit["current_runnable"] is True
    assert fit["current_status"] == "runnable"
    assert fit["current_gap_gb"] == 0.0
    assert fit["current_vram_available_gb"] == 7.0


def test_evaluate_model_cpu_only_current_memory_gap(
    tiers_data: dict[str, Any], catalog: Any, reference_hardware: dict[str, Any]
) -> None:
    cpu_hw = copy.deepcopy(reference_hardware)
    cpu_hw["accelerator"] = {"has_cuda": False, "backend": "cpu", "vram_total_gb": 0.0, "vram_free_gb": None}
    cpu_hw["gpus"] = []
    cpu_hw["memory"] = {"total_gb": 16.0, "available_gb": 1.5, "used_percent": 90.0}
    model = catalog.get("gemma4-e2b")
    fit = evaluate_model(model, cpu_hw, _tier(tiers_data, "balanced"))
    assert fit["cpu_only"] is True
    assert fit["current_runnable"] is False
    assert fit["current_status"] in {"needs_release", "blocked"}
    assert fit["current_gap_gb"] > 0
    assert "当前可用内存" in fit["current_hint"]


# ------------------------------------------------------------------ hardware
def test_detect_hardware_multi_gpu_summary_and_free_first_primary(monkeypatch) -> None:
    monkeypatch.setattr(hw, "_detect_cpu", lambda: {"model": "CPU", "physical_cores": 8, "logical_cores": 16})
    monkeypatch.setattr(hw, "_detect_memory", lambda: {"total_gb": 32.0, "available_gb": 20.0, "used_percent": 30.0})
    monkeypatch.setattr(hw, "_detect_disks", lambda: [{"mount": "C:\\", "free_gb": 200.0}])
    gpus = [
        {
            "index": 0,
            "name": "RTX 3090 Busy",
            "vendor": "nvidia",
            "vram_total_gb": 24.0,
            "vram_free_gb": 2.0,
            "driver_version": "600.0",
        },
        {
            "index": 1,
            "name": "RTX 5060 Idle",
            "vendor": "nvidia",
            "vram_total_gb": 16.0,
            "vram_free_gb": 14.0,
            "driver_version": "600.0",
        },
    ]
    monkeypatch.setattr(hw, "_detect_nvidia", lambda: (gpus, "12.9"))
    snap = hw.detect_hardware()
    assert snap["accelerator"]["primary_gpu"] == "RTX 5060 Idle"
    assert snap["accelerator"]["vram_total_gb"] == 16.0
    assert "cuda" in snap["backends"] and "cpu" in snap["backends"]
    multi = snap["multi_gpu"]
    assert multi["count"] == 2
    assert multi["total_vram_gb"] == 40.0
    assert multi["single_gpu_max_vram_gb"] == 24.0
    assert multi["layer_split_available"] is True
    assert multi["tensor_parallel_available"] is False
    assert "不将多卡显存直接相加" in multi["note"]
    assert "多卡显存" in snap["accelerator"]["note"]
    assert all(g["backend"] == "cuda" for g in snap["gpus"])

    # Non-NVIDIA vendor gets a backend tag while planning remains CPU-only.
    amd = {"index": 0, "name": "Radeon", "vendor": "amd", "vram_total_gb": 16.0}
    monkeypatch.setattr(hw, "_detect_nvidia", lambda: ([], None))
    monkeypatch.setattr(hw, "_detect_other_gpus", lambda: [amd])
    snap_amd = hw.detect_hardware()
    assert snap_amd["backends"] == ["rocm", "cpu"]
    assert snap_amd["gpus"][0]["backend"] == "rocm"
    assert snap_amd["multi_gpu"]["layer_split_available"] is False


# ------------------------------------------------------------ benchmark module
def _fake_response(payload: dict[str, Any]):
    raw = json.dumps(payload).encode("utf-8")

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return raw

    return _Response()


def _fake_stream_response(events: list[dict[str, Any]]):
    lines = [json.dumps(e, ensure_ascii=False).encode("utf-8") for e in events]

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def __iter__(self):
            return iter(lines)

    return _Response()


def test_run_ollama_benchmark_parses_timings(monkeypatch) -> None:
    captured: list[dict[str, Any]] = []

    def fake_urlopen(request, timeout=0):
        captured.append(
            {
                "url": request.full_url,
                "payload": json.loads(request.data.decode("utf-8")),
                "timeout": timeout,
            }
        )
        if len(captured) == 1:
            return _fake_stream_response(
                [
                    {"response": "本地部署", "done": False},
                    {
                        "response": "更私密。",
                        "eval_count": 40,
                        "eval_duration": 2_000_000_000,
                        "prompt_eval_count": 20,
                        "prompt_eval_duration": 500_000_000,
                        "load_duration": 250_000_000,
                        "total_duration": 3_000_000_000,
                        "done": True,
                    },
                ]
            )
        return _fake_stream_response([{"response": "好", "done": False}, {"done": True}])

    monkeypatch.setattr(bench.urllib.request, "urlopen", fake_urlopen)
    record = bench.run_ollama_benchmark("qwen3.5-9b", "qwen3.5:9b", timeout=30.0)
    assert captured[0]["url"] == "http://127.0.0.1:11434/api/generate"
    assert captured[0]["payload"]["model"] == "qwen3.5:9b"
    assert captured[0]["payload"]["stream"] is True
    assert captured[0]["timeout"] == 30.0
    assert len(captured) == 2 and captured[1]["payload"]["options"]["num_predict"] == 1
    assert record["tokens_per_sec"] == 20.0
    assert record["ttft_s"] >= 0.0  # wall-clock first token latency
    assert record["cold_start_s"] == 0.25
    assert record["hot_ttft_s"] is not None
    assert record["prompt_eval_tokens_per_sec"] == 40.0
    assert record["total_s"] == 3.0
    assert record["output_tokens"] == 40
    assert record["measurement"] == "streaming"
    assert record["ttft_kind"] == "first_token"
    assert "私密" in record["sample"]


def test_query_ollama_loaded_model_reads_ps(monkeypatch) -> None:
    def fake_urlopen(request, timeout=0):
        assert request.full_url == "http://127.0.0.1:11434/api/ps"
        return _fake_response(
            {
                "models": [
                    {
                        "name": "qwen3.5:9b",
                        "size": 8 * 1024**3,
                        "size_vram": 6 * 1024**3,
                    }
                ]
            }
        )

    monkeypatch.setattr(bench.urllib.request, "urlopen", fake_urlopen)
    load = bench.query_ollama_loaded_model("http://127.0.0.1:11434", "qwen3.5:9b")
    assert load == {"loaded_total_gb": 8.0, "loaded_vram_gb": 6.0, "loaded_ram_gb": 2.0}


def test_run_ollama_benchmark_error_paths(monkeypatch) -> None:
    def failing_urlopen(request, timeout=0):
        raise TimeoutError("timed out")

    monkeypatch.setattr(bench.urllib.request, "urlopen", failing_urlopen)
    with pytest.raises(RuntimeError, match="无法连接本机 Ollama"):
        bench.run_ollama_benchmark("qwen3.5-9b", "qwen3.5:9b")
    with pytest.raises(RuntimeError, match="无法连接本机 Ollama"):
        bench.run_ollama_benchmark("qwen3.5-9b", "qwen3.5:9b", base_url="127.0.0.1:11434")

    monkeypatch.setattr(bench.urllib.request, "urlopen", lambda request, timeout=0: _fake_response({"response": "x"}))
    with pytest.raises(RuntimeError, match="缺少推理 token"):
        bench.run_ollama_benchmark("qwen3.5-9b", "qwen3.5:9b")

    monkeypatch.setattr(bench.urllib.request, "urlopen", lambda request, timeout=0: _fake_response({}))
    with pytest.raises(RuntimeError, match="缺少推理 token"):
        bench.run_ollama_benchmark("qwen3.5-9b", "qwen3.5:9b")


def test_benchmark_store_roundtrip_and_latest(tmp_path: Path) -> None:
    path = tmp_path / "benchmarks.json"
    assert bench.load_benchmarks(path) == []
    records = [
        {
            "model_id": "a",
            "hardware_fingerprint": "fp",
            "tokens_per_sec": 10.0,
            "created_at": "2026-12-19T00:00:00+00:00",
        },
        {
            "model_id": "a",
            "hardware_fingerprint": "fp",
            "tokens_per_sec": 12.0,
            "created_at": "2026-12-19T01:00:00+00:00",
        },
        {
            "model_id": "a",
            "hardware_fingerprint": "other",
            "tokens_per_sec": 99.0,
            "created_at": "2026-12-19T02:00:00+00:00",
        },
    ]
    bench.save_benchmarks(path, records)
    loaded = bench.load_benchmarks(path)
    assert len(loaded) == 3
    latest = bench.latest_benchmark(loaded, "a", "fp")
    assert latest is not None and latest["tokens_per_sec"] == 12.0
    assert bench.latest_benchmark(loaded, "missing", "fp") is None
    path.write_text("{not json", encoding="utf-8")
    assert bench.load_benchmarks(path) == []


def test_model_specs_and_estimation_confidence(catalog: Any, reference_hardware: dict[str, Any]) -> None:
    qwen = catalog.get("qwen3.5-9b")
    specs = bench.model_specs(qwen)
    assert specs["format"] == "GGUF"
    assert specs["parameters_b"] == 9.0
    assert specs["context_length"] == 16384
    assert specs["benchmark_status"] == "estimated"
    assert "CUDA（NVIDIA）" in specs["supported_backends"]
    verified_specs = bench.model_specs(qwen, {"tokens_per_sec": 30.0})
    assert verified_specs["benchmark_status"] == "local_verified"

    estimated = bench.estimate_performance(qwen, reference_hardware)
    assert estimated["confidence"] == "estimated"
    assert estimated["primary_unit"] == "tokens/s"
    assert estimated["primary_value"] > 0
    assert estimated["hardware_fingerprint"] == bench.hardware_fingerprint(reference_hardware)

    measured = bench.estimate_performance(
        qwen,
        reference_hardware,
        {"tokens_per_sec": 33.5, "ttft_s": 0.4, "created_at": "2026-12-19T10:00:00+00:00"},
    )
    assert measured["confidence"] == "local_verified"
    assert measured["confidence_label"] == "本机实测"
    assert measured["primary_value"] == 33.5
    assert "33.5 tokens/s" in measured["headline"]

    for category, units in (("image", "秒/张"), ("video", "分钟/5秒"), ("audio", "× 实时"), ("3d", "秒/资产")):
        model = {"id": f"{category}-m", "name": category, "category": category, "size_gb": 4.0, "speed_score": 7.5}
        result = bench.estimate_performance(model, reference_hardware)
        assert result["primary_unit"] == units
        assert result["primary_value"] > 0
        assert result["items"]

    cpu_hw = copy.deepcopy(reference_hardware)
    cpu_hw["accelerator"] = {"has_cuda": False, "vram_total_gb": 0.0}
    cpu_hw["gpus"] = []
    cpu_text = bench.estimate_performance(qwen, cpu_hw)
    assert cpu_text["confidence"] == "estimated"
    assert "纯 CPU" in cpu_text["hardware_summary"]


def test_vram_breakdown_and_busy_gap(catalog: Any, reference_hardware: dict[str, Any]) -> None:
    model = catalog.get("qwen3.5-9b")
    breakdown = bench.vram_breakdown(model, reference_hardware)
    assert breakdown["total_gb"] == round(5.68 * 1.05 + 0.6, 2)
    assert breakdown["weights_gb"] == 5.68
    assert breakdown["overhead_gb"] > 0
    assert breakdown["available_vram_gb"] == 6.5
    assert len(breakdown["items"]) == 3

    busy = copy.deepcopy(reference_hardware)
    busy["accelerator"]["vram_free_gb"] = 1.0
    busy["gpus"][0]["vram_free_gb"] = 1.0
    busy_breakdown = bench.vram_breakdown(model, busy)
    assert busy_breakdown["vram_gap_gb"] > 0

    cpu_hw = copy.deepcopy(reference_hardware)
    cpu_hw["accelerator"] = {"has_cuda": False, "vram_total_gb": 0.0}
    cpu_hw["gpus"] = []
    cpu_breakdown = bench.vram_breakdown(model, cpu_hw)
    assert cpu_breakdown["vram_gap_gb"] == 0.0
    assert "纯 CPU" in cpu_breakdown["note"]


# ------------------------------------------------------------ upgrade simulator
def test_simulate_hardware_upgrade_compares_capacity(
    tiers_data: dict[str, Any], catalog: Any, reference_hardware: dict[str, Any]
) -> None:
    result = simulate_hardware_upgrade(
        tiers_data,
        reference_hardware,
        catalog,
        installed={},
        vram_gb=24.0,
        ram_gb=64.0,
    )
    assert result["baseline"]["vram_gb"] == 8.0
    assert result["target"]["vram_gb"] == 24.0
    assert result["target"]["ram_gb"] == 64.0
    assert result["target"]["has_cuda"] is True
    assert result["target"]["runnable_count"] >= result["baseline"]["runnable_count"]
    assert result["delta_runnable"] == result["target"]["runnable_count"] - result["baseline"]["runnable_count"]
    assert result["target"]["max_model_gb"] >= result["baseline"]["max_model_gb"]
    assert isinstance(result["newly_runnable"], list)
    assert result["note"]
    # The unified balanced tier already covers all six categories with the
    # same primaries on the 8GB/16GB reference machine, so upgrading to
    # 24GB/64GB changes capacity headroom but not the balanced category picks.
    assert result["category_changes"] == []

    # A constrained CPU-only baseline must report concrete category upgrades.
    cpu_baseline = copy.deepcopy(reference_hardware)
    cpu_baseline["gpus"] = []
    cpu_baseline["accelerator"]["has_cuda"] = False
    cpu_baseline["accelerator"]["vram_total_gb"] = 0.0
    cpu_baseline["accelerator"]["vram_free_gb"] = 0.0
    cpu_baseline["memory"]["total_gb"] = 16.0
    cpu_baseline["memory"]["available_gb"] = 10.0
    upgraded = simulate_hardware_upgrade(tiers_data, cpu_baseline, catalog, installed={}, vram_gb=24.0, ram_gb=64.0)
    changes = {(c["category"], c["before_id"], c["after_id"]) for c in upgraded["category_changes"]}
    assert changes == {
        ("image", None, "sdxl-base-1.0"),
        ("video", None, "ltx-video-2b"),
        ("upscale", None, "realesrgan-x4plus"),
        ("3d", None, "trellis-2"),
    }
    assert upgraded["baseline"]["runnable_count"] == 6
    assert upgraded["target"]["runnable_count"] == 17
    assert upgraded["delta_runnable"] == 11

    cpu_sim = simulate_hardware_upgrade(tiers_data, reference_hardware, catalog, installed={}, vram_gb=0.0, ram_gb=32.0)
    assert cpu_sim["target"]["has_cuda"] is False
    assert cpu_sim["target"]["label"] == "纯 CPU 模拟配置"
    assert cpu_sim["target"]["runnable_count"] <= result["target"]["runnable_count"]


# -------------------------------------------------------------------- service
def test_service_performance_methods(service: Any, reference_hardware: dict[str, Any], monkeypatch) -> None:
    monkeypatch.setattr(service, "hardware", lambda refresh=False: copy.deepcopy(reference_hardware))
    overview = service.performance_overview()
    assert overview["hardware"]["fingerprint"] == bench.hardware_fingerprint(reference_hardware)
    assert len(overview["models"]) >= 20
    assert overview["benchmark_candidates"]
    assert overview["benchmark_candidates"][0]["ollama_model"]
    assert overview["benchmark_count"] == 0

    detail = service.vram_breakdown_for_model("qwen3.5-9b")
    assert detail["model_id"] == "qwen3.5-9b"
    assert detail["breakdown"]["total_gb"] > 0
    assert detail["fit"]["current_status"] in {"runnable", "needs_release", "blocked"}
    assert detail["specs"]["format"] == "GGUF"
    assert detail["performance"]["primary_unit"] == "tokens/s"
    with pytest.raises(KeyError):
        service.vram_breakdown_for_model("does-not-exist")

    strategies = service.recommendation_strategies()
    assert strategies["default"] == "balanced"
    assert len(strategies["strategies"]) == 6
    assert service.tiers(strategy="speed")["strategy"]["id"] == "speed"
    extreme_fast = service.tier("extreme", strategy="speed")
    assert extreme_fast["recommendation_strategy"]["id"] == "speed"

    measured = service.performance_for_model(service.catalog.get("qwen3.5-9b"))
    assert measured["confidence"] == "estimated"

    sim = service.simulate_upgrade(vram_gb=24, ram_gb=64)
    assert sim["target"]["runnable_count"] >= sim["baseline"]["runnable_count"]
    with pytest.raises(ValueError, match="显存"):
        service.simulate_upgrade(vram_gb=999, ram_gb=32)
    with pytest.raises(ValueError, match="内存"):
        service.simulate_upgrade(vram_gb=8, ram_gb=0)
    with pytest.raises(ValueError, match="数字"):
        service.simulate_upgrade(vram_gb="bad", ram_gb=32)  # type: ignore[arg-type]


def test_service_run_model_benchmark_persists_and_offline_guard(
    service: Any, reference_hardware: dict[str, Any], monkeypatch
) -> None:
    monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)
    monkeypatch.setattr(service, "hardware", lambda refresh=False: copy.deepcopy(reference_hardware))

    def fake_run(model_id: str, ollama_model: str, *, base_url: str = "", max_tokens: int = 96) -> dict[str, Any]:
        assert model_id == "qwen3.5-9b"
        assert ollama_model == "qwen3.5:9b"
        assert max_tokens == 96
        return {
            "model_id": model_id,
            "ollama_model": ollama_model,
            "tokens_per_sec": 28.5,
            "ttft_s": 0.6,
            "total_s": 4.0,
            "prompt_tokens": 18,
            "output_tokens": 96,
            "sample": "ok",
            "base_url": base_url,
        }

    monkeypatch.setattr(bench, "run_ollama_benchmark", fake_run)
    record = service.run_model_benchmark("qwen3.5-9b")
    assert record["tokens_per_sec"] == 28.5
    assert record["hardware_fingerprint"] == bench.hardware_fingerprint(reference_hardware)
    assert record["created_at"]
    stored = service.benchmark_records()
    assert len(stored) == 1
    verified = service.performance_for_model(service.catalog.get("qwen3.5-9b"))
    assert verified["confidence"] == "local_verified"
    assert verified["primary_value"] == 28.5
    overview = service.performance_overview()
    assert overview["benchmark_count"] == 1
    assert overview["benchmark_records"][0]["tokens_per_sec"] == 28.5

    with pytest.raises(KeyError):
        service.run_model_benchmark("does-not-exist")
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    with pytest.raises(RuntimeError, match="离线模式"):
        service.run_model_benchmark("qwen3.5-9b")


def test_service_run_model_benchmark_rejects_non_ollama(
    service: Any, reference_hardware: dict[str, Any], monkeypatch
) -> None:
    monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)
    model = next(m for m in service.catalog.models() if not (m.get("deploy") or {}).get("ollama"))
    with pytest.raises(ValueError, match="Ollama"):
        service.run_model_benchmark(str(model["id"]))


# ------------------------------------------------------------- performance page
@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    return app


def _wait_until(qapp, predicate, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


def _texts(widget: Any) -> str:
    return " ".join(w.text() for w in widget.findChildren(QLabel))


def test_performance_page_renders_calculates_and_simulates(qapp, service, monkeypatch) -> None:
    from local_ai_hub.desktop.main_window import MainWindow

    window = MainWindow(service)
    window.show()
    qapp.processEvents()
    try:
        window.navigate("performance")
        page = window.pages["performance"]
        _wait_until(qapp, lambda: page.loaded)
        assert window.top_title.text() == "性能中心"
        joined = _texts(page)
        assert "本机 AI 跑分" in joined
        assert "显存计算器与运行时间预测" in joined
        assert "硬件升级模拟器" in joined
        assert page._calc_combo is not None and page._calc_combo.count() >= 20
        assert page._bench_combo is not None and page._bench_combo.count() >= 1

        # VRAM / runtime calculation rebuild should not raise on another model.
        idx = page._calc_combo.findData("qwen3.5-9b")
        assert idx >= 0
        page._calc_combo.setCurrentIndex(idx)
        qapp.processEvents()
        calc_texts = _texts(page._calc_layout.parentWidget())
        assert "显存 / 内存明细" in calc_texts
        assert "运行时间预测" in calc_texts
        assert "GGUF" in calc_texts

        # Simulator preset + async result rendering (stubbed service).
        monkeypatch.setattr(
            service,
            "simulate_upgrade",
            lambda vram_gb, ram_gb, strategy=None: {
                "baseline": {"runnable_count": 10, "max_model_gb": 9.0, "vram_gb": 8.0, "ram_gb": 16.0},
                "target": {
                    "runnable_count": 20,
                    "max_model_gb": 27.0,
                    "vram_gb": float(vram_gb),
                    "ram_gb": float(ram_gb),
                    "label": "24GB 模拟配置",
                },
                "delta_runnable": 10,
                "newly_runnable": [{"id": "x", "name": "Qwen3.5 27B", "category": "text", "size_gb": 17.0}],
                "category_changes": [
                    {"name": "文本", "before_name": "Gemma 4 E4B", "after_name": "Qwen3.5 27B"},
                ],
                "unchanged": False,
                "note": "模拟说明",
            },
        )
        page._set_sim_preset(24, 64)
        page._run_sim()
        _wait_until(
            qapp,
            lambda: "可运行模型：10 → 20" in _texts(page._sim_layout.parentWidget()),
        )
        sim_texts = _texts(page._sim_layout.parentWidget())
        assert "Qwen3.5 27B" in sim_texts
        assert "逐品类首选变化" in sim_texts

        # Benchmark error path shows a readable warning.
        monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
        page._run_benchmark()
        _wait_until(qapp, lambda: "跑分失败" in _texts(page._bench_layout.parentWidget()))
        bench_texts = _texts(page._bench_layout.parentWidget())
        assert "离线模式" in bench_texts
    finally:
        window.close()
        qapp.processEvents()
