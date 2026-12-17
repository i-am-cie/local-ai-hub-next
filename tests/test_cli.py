"""CLI smoke tests: no real long-running scan, no network."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from local_ai_hub.cli import main


def test_cli_tiers_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--data-dir", str(tmp_path), "tiers", "--json"])
    assert rc == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    plans = data["tiers"]
    assert [p["tier"]["id"] for p in plans] == ["easy", "balanced", "hard", "extreme"]
    for plan in plans:
        assert plan["summary"]["category_count"] >= 6


def test_cli_single_tier_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--data-dir", str(tmp_path), "tiers", "--tier", "extreme", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["tier"]["id"] == "extreme"
    assert "all_local_roster" in data


def test_cli_models_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--data-dir", str(tmp_path), "models", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["count"] == 25
    assert data["models"][0]["id"]


def test_cli_sync_not_configured(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--data-dir", str(tmp_path), "sync", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "not_configured"


def test_cli_sync_error_exit_code_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "test-key-123456")
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    rc = main(["--data-dir", str(tmp_path), "sync", "--json"])
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "error"
    assert data["updated"] is False


def test_cli_scan_json_empty_root(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "empty_models"
    root.mkdir()
    rc = main(["--data-dir", str(tmp_path), "scan", "--root", str(root), "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["count"] == 0
    assert data["roots"][0]["path"] == str(root)


def test_version_script_matches_project_metadata(capsys: pytest.CaptureFixture[str]) -> None:
    import importlib.util

    script = Path(__file__).resolve().parent.parent / "scripts" / "check_version.py"
    spec = importlib.util.spec_from_file_location("check_version", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    from local_ai_hub.config import APP_VERSION

    assert module.main([APP_VERSION]) == 0
    assert "版本一致" in capsys.readouterr().out
    assert module.main(["9.9.9"]) == 1
