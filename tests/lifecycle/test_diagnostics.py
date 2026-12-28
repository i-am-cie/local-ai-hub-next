"""Offline unit tests for the diagnostics service (no real network / long probes)."""

from __future__ import annotations

from pathlib import Path

import pytest

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.services.diagnostics import DiagnosticsService

from .test_deploy_engine import StubHardwareDetector


@pytest.fixture
def container(app_paths: Path, monkeypatch: pytest.MonkeyPatch) -> AppContainer:
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    c = AppContainer(app_paths, hardware=StubHardwareDetector())
    c.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    c.workbench.comfyui_status = lambda: {"installed": False, "running": False, "port": 8188}  # type: ignore[attr-defined]
    yield c
    c.close()


def _check(report: dict, check_id: str) -> dict:
    return next(check for check in report["checks"] if check["id"] == check_id)


def test_run_report_shape_and_required_checks(container: AppContainer) -> None:
    report = DiagnosticsService(container).run(quick=True)
    assert report["overall"] in {"ok", "warn", "error"}
    assert set(report["counts"].keys()) >= {"ok", "warn", "error", "info"}
    ids = {check["id"] for check in report["checks"]}
    assert ids == {
        "hardware",
        "python",
        "toolchain",
        "ports",
        "data_dir",
        "config",
        "logs",
        "deployments",
        "code_signing",
    }
    for check in report["checks"]:
        assert check["status"] in {"ok", "warn", "error", "info"}
        assert check["title"] and check["category"]
        if check["status"] != "ok":
            assert check["hint"]  # every non-ok item carries an actionable hint


def test_quick_mode_skips_toolchain_probe(container: AppContainer) -> None:
    report = DiagnosticsService(container).run(quick=True)
    toolchain = _check(report, "toolchain")
    assert toolchain["status"] == "info"
    assert toolchain["data"]["skipped"] is True


def test_failed_deployment_is_flagged_warn(container: AppContainer) -> None:
    container.store.create_deployment(
        {
            "id": "dep-fail-1",
            "model_id": "qwen3-4b",
            "model_name": "Qwen3 4B",
            "status": "failed",
            "progress": 0,
            "error": "下载超时",
        }
    )
    report = DiagnosticsService(container).run(quick=True)
    deployments = _check(report, "deployments")
    assert deployments["status"] == "warn"
    assert "下载超时" in deployments["detail"]


def test_corrupt_settings_backup_is_reported(container: AppContainer) -> None:
    settings_file = container.paths.settings_file
    settings_file.write_text("{ broken json", encoding="utf-8")
    # Re-read via a fresh service so the corrupt archive is detected on disk.
    report = DiagnosticsService(container).run(quick=True)
    config = _check(report, "config")
    assert config["status"] in {"warn", "error"}
    assert config["data"]["problems"] or config["data"]["warnings"]


def test_logs_check_missing_files_is_info(container: AppContainer) -> None:
    report = DiagnosticsService(container).run(quick=True)
    logs = _check(report, "logs")
    assert logs["status"] == "info"
    assert logs["data"]["files"] == []


def test_probe_exception_is_isolated(container: AppContainer, monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom() -> dict:
        raise RuntimeError("probe exploded")

    service = DiagnosticsService(container)
    monkeypatch.setattr(service, "_check_hardware", lambda refresh=False: _boom())
    report = service.run(quick=True)
    hardware = _check(report, "hardware")
    assert hardware["status"] == "error"
    assert "probe exploded" in hardware["detail"]
    # Other checks still ran.
    ids = {check["id"] for check in report["checks"]}
    assert "python" in ids
