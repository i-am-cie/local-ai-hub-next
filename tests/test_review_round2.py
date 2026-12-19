"""Regression tests for the v0.5.1 review round fixes.

Covers: one-click deploy using the displayed strategy/plan, per-tier
performance explanations, unknown live telemetry, CPU-only VRAM isolation,
streaming benchmark labels, frozen-EXE Python interpreter resolution,
deployment confirmation preflight and model-detail credibility.
"""

from __future__ import annotations

import copy
import time
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub import benchmark as bench
from local_ai_hub import config as app_config
from local_ai_hub.tiers import evaluate_model, launch_for_model, load_tiers

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication  # noqa: E402

from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402
from local_ai_hub.desktop.theme import apply_theme  # noqa: E402


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-tests"])
    apply_theme(app)
    return app


def wait_until(qapp: QApplication, predicate, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


def _tier(tiers_data: dict[str, Any], tier_id: str) -> dict[str, Any]:
    return next(t for t in tiers_data["tiers"] if t["id"] == tier_id)


# ----------------------------------------------------- 1. deploy uses current plan


def test_deploy_active_tier_uses_displayed_strategy_and_plan(qapp, service, reference_hardware, tmp_paths) -> None:
    hw = copy.deepcopy(reference_hardware)
    service.hardware = lambda refresh=False: hw  # type: ignore[method-assign]
    window = MainWindow(service)
    window.show()
    qapp.processEvents()
    try:
        window.navigate("tiers")
        page = window.pages["tiers"]
        wait_until(qapp, lambda: page.loaded)
        assert page.active_tier == "balanced"
        assert page.strategy == "balanced"

        texts: list[str] = []
        submitted: list[dict[str, Any]] = []
        window.confirm = lambda title, text, ok="": texts.append(text) or True  # type: ignore[method-assign]
        window.lifecycle.engine.submit = lambda model_id, runtime=None, options=None: (  # type: ignore[assignment]
            submitted.append({"model_id": model_id, "runtime": runtime, "options": options}) or {"id": "dep-test"}
        )

        for strategy in ("low_resource", "speed"):
            page.strategy = strategy
            page.load(force=True)
            wait_until(
                qapp,
                lambda s=strategy: (page.current_plan() or {}).get("recommendation_strategy", {}).get("id") == s,
            )
            plan = page.current_plan()
            expected = [
                str((cat.get("primary") or {}).get("model", {}).get("id") or "")
                for cat in plan.get("categories") or []
                if (cat.get("primary") or {}).get("model")
            ]
            expected_items = window.tier_deploy_items("balanced", strategy=strategy, plan=plan)
            assert expected_items, f"strategy {strategy} should have deployable primaries"
            start = len(submitted)
            page.deploy_active_tier()

            def _more(limit: int = start) -> bool:
                return len(submitted) > limit

            wait_until(qapp, _more)
            got = [row["model_id"] for row in submitted[start:]]
            assert got == [str(item["model"]["id"]) for item in expected_items]
            assert set(got).issubset(set(expected))
            assert texts and "推荐策略：" in texts[-1]
            assert strategy == "low_resource" or "推荐策略：" in texts[-1]
    finally:
        window.close()


def test_tier_deploy_items_never_fall_back_to_balanced(service, reference_hardware) -> None:
    hw = copy.deepcopy(reference_hardware)
    service.hardware = lambda refresh=False: hw  # type: ignore[method-assign]
    window = MainWindow(service)
    try:
        payload = service.tiers(strategy="low_resource")
        plan = next(p for p in payload["tiers"] if p["tier"]["id"] == "balanced")
        items = window.tier_deploy_items(plan["tier"]["id"], strategy="low_resource", plan=plan)
        expected = []
        for cat in plan.get("categories") or []:
            model = (cat.get("primary") or {}).get("model") or {}
            mid = str(model.get("id") or "")
            if not mid:
                continue
            try:
                window.lifecycle.catalog.require(mid)
            except Exception:
                continue
            expected.append(mid)
        assert items
        assert [str(i["model"]["id"]) for i in items] == expected
    finally:
        window.close()


# ------------------------------------------------------- 2. per-tier explanations


def test_performance_tier_results_distinguish_tier_limit_and_offload(service, reference_hardware) -> None:
    hw = copy.deepcopy(reference_hardware)
    hw["gpus"][0]["vram_total_gb"] = 24.0
    hw["gpus"][0]["vram_free_gb"] = 20.0
    hw["memory"]["total_gb"] = 64.0
    hw["memory"]["available_gb"] = 48.0
    hw["accelerator"]["vram_total_gb"] = 24.0
    hw["accelerator"]["vram_free_gb"] = 20.0
    hw["profile"]["vram_gb"] = 24.0
    hw["profile"]["ram_gb"] = 64.0
    hw["data_disk"]["free_gb"] = 300.0
    for disk in hw["disks"]:
        disk["free_gb"] = 300.0
    service.hardware = lambda refresh=False: hw  # type: ignore[method-assign]
    info = service.vram_breakdown_for_model("wan2.2-ti2v-5b")
    rows = {row["tier_id"]: row for row in info["tier_results"]}
    assert set(rows) == {"easy", "balanced", "hard", "extreme"}
    assert rows["balanced"]["status"] == "tier_limit"
    assert rows["balanced"]["status_label"] == "超出档位限制"
    assert rows["balanced"]["usable"] is False
    assert rows["hard"]["status"] in {"runnable", "runnable_offload", "runnable_oom"}
    assert rows["hard"]["status"] != "hardware_insufficient"
    assert any(row["status"] in {"runnable", "runnable_offload", "runnable_oom"} for row in rows.values())


# ------------------------------------------------------ 3. unknown / cpu-only data


def test_missing_live_vram_is_unknown_not_runnable(service, reference_hardware, tmp_paths) -> None:
    hw = copy.deepcopy(reference_hardware)
    hw["accelerator"]["vram_free_gb"] = None
    hw["gpus"][0]["vram_free_gb"] = None
    tiers_data = load_tiers(tmp_paths.tiers_file)
    model = service.catalog.get("qwen3.5-9b")
    fit = evaluate_model(model, hw, _tier(tiers_data, "balanced"), installed={})
    assert fit["current_status"] == "unknown"
    assert fit["current_status_label"] == "当前无法确认"
    assert fit["current_runnable"] is False
    assert fit["current_resource_known"] is False
    assert fit["current_vram_available_gb"] is None
    assert "nvidia-smi" in fit["current_unknown_reason"]
    assert any("当前实时资源未知" in w for w in fit["warnings"])
    assert "当前可运行" not in fit["current_status_label"]


def test_cpu_only_ignores_stale_vram_fields(service, reference_hardware, tmp_paths) -> None:
    hw = copy.deepcopy(reference_hardware)
    hw["accelerator"].update({"has_cuda": False, "backend": "cpu", "vram_total_gb": 8.0, "vram_free_gb": None})
    tiers_data = load_tiers(tmp_paths.tiers_file)
    model = service.catalog.get("gemma4-e2b")
    fit = evaluate_model(model, hw, _tier(tiers_data, "balanced"), installed={})
    assert fit["cpu_only"] is True
    assert fit["current_vram_available_gb"] == 0.0
    assert fit["current_vram_total_gb"] == 0.0
    assert fit["current_status"] != "unknown"
    assert fit["current_runnable"] is True


def test_missing_live_ram_is_unknown(service, reference_hardware, tmp_paths) -> None:
    hw = copy.deepcopy(reference_hardware)
    hw["memory"].pop("available_gb", None)
    tiers_data = load_tiers(tmp_paths.tiers_file)
    model = service.catalog.get("qwen3.5-4b")
    fit = evaluate_model(model, hw, _tier(tiers_data, "balanced"), installed={})
    assert fit["current_status"] == "unknown"
    assert "当前可用内存" in fit["current_unknown_reason"]


# ---------------------------------------------------- 4. streaming / historical labels


def test_performance_labels_mark_old_records_as_legacy(service, reference_hardware) -> None:
    hw = copy.deepcopy(reference_hardware)
    model = service.catalog.get("qwen3.5-9b")
    old = {"tokens_per_sec": 30.0, "ttft_s": 1.5, "total_s": 4.0, "created_at": "2026-12-01T00:00:00+00:00"}
    old_perf = bench.estimate_performance(model, hw, benchmark=old)
    labels = [item["label"] for item in old_perf["items"]]
    assert "首字延迟（历史估算值）" in labels
    assert "热启动首 token" not in labels
    assert "历史估算值" in old_perf["note"]

    new = {
        **old,
        "ttft_kind": "first_token",
        "measurement": "streaming",
        "cold_start_s": 0.5,
        "hot_ttft_s": 0.2,
        "prompt_eval_tokens_per_sec": 120.0,
    }
    new_perf = bench.estimate_performance(model, hw, benchmark=new)
    new_labels = [item["label"] for item in new_perf["items"]]
    assert "首 token 延迟" in new_labels
    assert "冷启动" in new_labels
    assert "热启动首 token" in new_labels
    assert "提示词处理速度" in new_labels


# ------------------------------------------------------- 5. frozen python interpreter


def test_frozen_exe_never_uses_itself_as_python(service, monkeypatch, tmp_path: Path) -> None:
    fake_python = tmp_path / "python.exe"
    fake_python.write_text("stub", encoding="utf-8")
    monkeypatch.delenv("LAH_PYTHON", raising=False)
    monkeypatch.setattr(app_config.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_config.sys, "executable", str(tmp_path / "LocalAIHub.exe"))
    monkeypatch.setattr(app_config, "_system_python_candidates", lambda: [["C:/Python312/python.exe"]])
    monkeypatch.setattr(app_config, "_probe_python", lambda cmd, timeout=8.0: str(fake_python))
    found, source = app_config.discover_python_exe(None)
    assert found == str(fake_python)
    assert source == "system"
    context = service._launch_context()
    assert context["python"] == str(fake_python)
    model = service.catalog.get("faster-whisper-medium-local")
    commands = launch_for_model(model, {}, context=context)
    joined = "\n".join(commands)
    assert "LocalAIHub.exe" not in joined
    assert str(fake_python) in joined


def test_python_probe_hides_console_window_and_caches_discovery(monkeypatch, tmp_path: Path) -> None:
    import os
    import subprocess
    from types import SimpleNamespace

    fake_python = tmp_path / "python.exe"
    fake_python.write_text("stub", encoding="utf-8")
    captured: dict[str, Any] = {}

    def fake_run(*args, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(returncode=0, stdout=f"{fake_python}\n", stderr="")

    monkeypatch.setattr(app_config.subprocess, "run", fake_run)
    assert app_config._probe_python([str(fake_python)]) == str(fake_python)
    if os.name == "nt":
        assert captured.get("creationflags") == app_config.CREATE_NO_WINDOW
    assert captured.get("stdin") is subprocess.DEVNULL

    calls: list[list[str]] = []
    monkeypatch.delenv("LAH_PYTHON", raising=False)
    monkeypatch.setattr(app_config.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_config.sys, "executable", str(tmp_path / "LocalAIHub.exe"))
    monkeypatch.setattr(app_config, "_system_python_candidates", lambda: [["cache-test-python"]])
    monkeypatch.setattr(app_config, "_probe_python", lambda cmd, timeout=8.0: calls.append(cmd) or str(fake_python))
    app_config._SYSTEM_PYTHON_CACHE.clear()
    try:
        first = app_config.discover_python_exe(None)
        second = app_config.discover_python_exe(None)
        third = app_config.discover_python_exe(None)
        assert first == second == third == (str(fake_python), "system")
        assert calls == [["cache-test-python"]]
    finally:
        app_config._SYSTEM_PYTHON_CACHE.clear()


def test_frozen_exe_missing_python_shows_clear_hint(service, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("LAH_PYTHON", raising=False)
    monkeypatch.setattr(app_config.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_config.sys, "executable", str(tmp_path / "LocalAIHub.exe"))
    monkeypatch.setattr(app_config, "_system_python_candidates", lambda: [])
    found, source = app_config.discover_python_exe(None)
    assert found is None and source == "missing"
    context = service._launch_context()
    assert context.get("python_missing") == "1"
    model = service.catalog.get("faster-whisper-medium-local")
    commands = launch_for_model(model, {}, context=context)
    assert any("需要 Python 3.11+" in line and "LocalAIHub.exe" not in line for line in commands)
    assert all("LocalAIHub.exe" not in line for line in commands)


# ------------------------------------------------- model detail credibility plumbing


def test_credibility_reports_estimated_and_verified(service, reference_hardware) -> None:
    hw = copy.deepcopy(reference_hardware)
    model = service.catalog.get("qwen3.5-9b")
    estimated = bench.credibility_for_model(model, hw, None)
    assert estimated["estimated"] is True
    assert "理论估算" in estimated["conclusion_label"]
    assert "未在本机验证" in estimated["conclusion_label"]
    record = {
        "tokens_per_sec": 42.0,
        "ttft_s": 0.4,
        "created_at": "2026-12-19T10:00:00+00:00",
        "hardware_summary": "RTX 5060 8GB",
        "ttft_kind": "first_token",
    }
    verified = bench.credibility_for_model(model, hw, record)
    assert verified["estimated"] is False
    assert verified["confidence"] == "高"
    assert verified["data_time"] == "2026-12-19"
    assert "流式实测" in verified["test_mode"]
    assert "历史估算值" not in verified["test_mode"]
    legacy = bench.credibility_for_model(model, hw, {**record, "ttft_kind": None})
    assert "历史估算值" in legacy["test_mode"]


def test_dialog_import_remains_light() -> None:
    # Ensure the new credential helpers are importable from the module used by dialogs.
    from local_ai_hub.desktop.dialogs import ModelDetailDialog

    assert ModelDetailDialog is not None
