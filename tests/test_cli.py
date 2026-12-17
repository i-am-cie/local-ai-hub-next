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
