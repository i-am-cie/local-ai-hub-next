"""Offline CLI tests for the ``diagnose`` and ``backup`` subcommands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.cli import main
from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.container import AppContainer
from tests.lifecycle.test_deploy_engine import StubHardwareDetector


@pytest.fixture
def offline_container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppContainer:
    paths = AppPaths.resolve(data_dir=tmp_path / "data")

    def _build(_svc_paths: Any) -> AppContainer:
        container = AppContainer(paths, hardware=StubHardwareDetector())
        container.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
        container.workbench.comfyui_status = lambda: {"installed": False, "running": False}  # type: ignore[attr-defined]
        return container

    monkeypatch.setattr(
        "local_ai_hub.lifecycle_bridge.build_lifecycle_container",
        _build,
    )
    first = _build(paths)
    yield first
    first.close()


def test_diagnose_json_exit_zero(offline_container: AppContainer, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--data-dir", str(offline_container.paths.data_dir), "diagnose", "--quick", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["overall"] in {"ok", "warn", "error"}
    assert len(payload["checks"]) >= 8


def test_diagnose_human_readable(offline_container: AppContainer, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["diagnose", "--quick"])
    assert code == 0
    out = capsys.readouterr().out
    assert "系统体检" in out
    assert "计数" in out


def test_backup_export_to_file(
    offline_container: AppContainer, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "backup.json"
    code = main(["backup", "export", "--output", str(target)])
    assert code == 0
    bundle = json.loads(target.read_text(encoding="utf-8"))
    assert bundle["kind"] == "local-ai-hub-backup"
    assert bundle["redacted"] is True


def test_backup_validate_good_bundle(
    offline_container: AppContainer, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "backup.json"
    assert main(["backup", "export", "--output", str(target)]) == 0
    code = main(["backup", "validate", "--input", str(target)])
    assert code == 0
    assert "校验通过" in capsys.readouterr().out


def test_backup_validate_invalid_bundle_exit_one(
    offline_container: AppContainer, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"kind": "wrong", "schema_version": 1}), encoding="utf-8")
    code = main(["backup", "validate", "--input", str(bad)])
    assert code == 1
    assert "校验未通过" in capsys.readouterr().out


def test_backup_import_dry_run_does_not_write(
    offline_container: AppContainer, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "backup.json"
    assert main(["backup", "export", "--output", str(target)]) == 0
    code = main(["backup", "import", "--input", str(target), "--dry-run"])
    assert code == 0
    assert "预览" in capsys.readouterr().out


def test_backup_import_invalid_does_not_mutate(
    offline_container: AppContainer, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"kind": "wrong", "schema_version": 1}), encoding="utf-8")
    code = main(["backup", "import", "--input", str(bad)])
    assert code == 1
    captured = capsys.readouterr()
    assert "现有数据未被改动" in captured.err or "导入失败" in captured.err


def test_data_dir_after_subcommand(offline_container: AppContainer, tmp_path: Path) -> None:
    target = tmp_path / "backup.json"
    code = main(["backup", "export", "--data-dir", str(tmp_path / "alt"), "--output", str(target)])
    assert code == 0
    assert target.exists()


def test_backup_export_raw_preserves_secret(offline_container: AppContainer, tmp_path: Path) -> None:
    offline_container.settings.update({"coding_tools": {"api_key": "sk-secret"}})
    target = tmp_path / "raw.json"
    code = main(["backup", "export", "--output", str(target), "--raw"])
    assert code == 0
    bundle = json.loads(target.read_text(encoding="utf-8"))
    assert bundle["settings"]["coding_tools"]["api_key"] == "sk-secret"
