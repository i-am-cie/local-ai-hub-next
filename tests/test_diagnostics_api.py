"""REST API tests for /api/diagnostics/* and /api/backup/* (standalone router)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from local_ai_hub.lifecycle.api.routes_diagnostics import router
from local_ai_hub.lifecycle.container import AppContainer

from .lifecycle.test_deploy_engine import StubHardwareDetector


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    from local_ai_hub.lifecycle.config import AppPaths

    paths = AppPaths.resolve(data_dir=tmp_path / "lifecycle")
    c = AppContainer(paths, hardware=StubHardwareDetector())
    c.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    c.workbench.comfyui_status = lambda: {"installed": False, "running": False}  # type: ignore[attr-defined]
    app = FastAPI()
    app.state.container = c
    app.include_router(router, prefix="/api")
    yield TestClient(app)
    c.close()


def test_get_diagnostics_report(client: TestClient) -> None:
    response = client.get("/api/diagnostics", params={"quick": "true"})
    assert response.status_code == 200
    report = response.json()
    assert report["overall"] in {"ok", "warn", "error"}
    assert len(report["checks"]) >= 8
    assert {"ok", "warn", "error", "info"} <= set(report["counts"].keys())


def test_get_diagnostics_summary(client: TestClient) -> None:
    response = client.get("/api/diagnostics/summary", params={"quick": "true"})
    assert response.status_code == 200
    summary = response.json()
    assert summary["overall"] in {"ok", "warn", "error"}
    assert all({"id", "status", "summary"} <= set(check) for check in summary["checks"])


def test_backup_export_redacts_and_can_download(client: TestClient) -> None:
    response = client.post("/api/backup/export", json={"redact": True})
    assert response.status_code == 200
    bundle = response.json()
    assert bundle["kind"] == "local-ai-hub-backup"
    assert bundle["redacted"] is True

    download = client.post("/api/backup/export", json={"redact": True, "download": True})
    assert download.status_code == 200
    assert "attachment" in download.headers["content-disposition"]

    # The old plaintext GET route is gone: GET must not 200.
    legacy = client.get("/api/backup/export")
    assert legacy.status_code in {404, 405}


def test_backup_validate_returns_validity(client: TestClient) -> None:
    good = client.post("/api/backup/export", json={}).json()
    result = client.post("/api/backup/validate", json=good).json()
    assert result["valid"] is True

    bad = client.post("/api/backup/validate", json={"kind": "nope"}).json()
    assert bad["valid"] is False
    assert bad["errors"]


def test_backup_import_dry_run(client: TestClient) -> None:
    bundle = client.post("/api/backup/export", json={}).json()
    response = client.post("/api/backup/import", params={"dry_run": "true"}, json=bundle)
    assert response.status_code == 200
    body = response.json()
    assert body["dry_run"] is True
    assert body["backup_dir"] is None


def test_backup_import_invalid_returns_400(client: TestClient) -> None:
    response = client.post("/api/backup/import", json={"kind": "wrong", "schema_version": 1})
    assert response.status_code == 400
    assert response.json()["detail"]


def test_backup_info_lists_snapshots(client: TestClient) -> None:
    bundle = client.post("/api/backup/export", json={}).json()
    client.post("/api/backup/import", json=bundle)
    info = client.get("/api/backup/info").json()
    assert "backups_dir" in info
    assert isinstance(info["backups"], list)
    assert info["backups"], "a snapshot should exist after a real import"
