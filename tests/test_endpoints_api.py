"""REST API tests for the custom endpoint routes (offline, standalone router)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from local_ai_hub.lifecycle.api.routes_endpoints import router
from local_ai_hub.lifecycle.services.endpoints import EndpointService


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    def fake_probe(self: EndpointService, record: dict[str, Any], timeout: int) -> dict[str, Any]:
        return {"ok": True, "models": ["m1", "m2"], "latency_ms": 7, "error": None, "status_code": 200}

    monkeypatch.setattr(EndpointService, "_default_probe", fake_probe)

    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.state.container = SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path))
    return TestClient(app)


def _create(client: TestClient, **overrides: Any) -> dict[str, Any]:
    payload = {"name": "API 端", "base_url": "http://127.0.0.1:8081/v1", "api_key": "sk-api-secret-42"}
    payload.update(overrides)
    return client.post("/api/endpoints", json=payload).json()["endpoint"]


def test_list_create_get_update_delete(client: TestClient) -> None:
    assert client.get("/api/endpoints").json()["endpoints"] == []

    entry = _create(client)
    assert entry["api_key_set"] is True and entry["api_key_hint"] and "…" in entry["api_key_hint"]
    assert "sk-api-secret" not in json.dumps(entry)
    endpoint_id = entry["id"]

    got = client.get(f"/api/endpoints/{endpoint_id}").json()["endpoint"]
    assert got["name"] == "API 端"

    updated = client.put(f"/api/endpoints/{endpoint_id}", json={"model": "qwen3:8b"}).json()["endpoint"]
    assert updated["model"] == "qwen3:8b" and updated["api_key_set"] is True

    probe = client.post(f"/api/endpoints/{endpoint_id}/probe").json()["probe"]
    assert probe["ok"] is True and probe["models"] == ["m1", "m2"]

    enabled = client.post(f"/api/endpoints/{endpoint_id}/enabled", json={"enabled": False}).json()["endpoint"]
    assert enabled["status"] == "disabled"

    removed = client.delete(f"/api/endpoints/{endpoint_id}").json()
    assert removed["removed"]["removed"] == endpoint_id
    assert client.get("/api/endpoints").json()["endpoints"] == []


def test_not_found_and_bad_request(client: TestClient) -> None:
    assert client.get("/api/endpoints/missing").status_code == 404
    assert client.post("/api/endpoints/missing/probe").status_code == 404

    bad = client.post("/api/endpoints", json={"name": "公网", "base_url": "https://api.example.com/v1"})
    assert bad.status_code == 400
    assert "公网" in bad.json()["detail"]

    bad_url = client.post("/api/endpoints", json={"name": "x", "base_url": "ftp://127.0.0.1:1"})
    assert bad_url.status_code == 400


def test_preset_export_validate_import(client: TestClient) -> None:
    _create(client)

    export = client.post("/api/endpoints/preset/export", json={}).json()
    assert export["kind"] == "local-ai-hub.endpoints"
    assert "api_key" not in export["endpoints"][0]

    secret_export = client.post("/api/endpoints/preset/export", json={"include_secrets": True}).json()
    assert secret_export["endpoints"][0]["api_key"] == "sk-api-secret-42"

    # The old plaintext GET route is gone: GET must not 200.
    legacy = client.get("/api/endpoints/preset/export")
    assert legacy.status_code in {404, 405}

    validate = client.post("/api/endpoints/preset/validate", json={"data": export}).json()
    assert validate["valid"] is True

    merge = client.post("/api/endpoints/preset/import", json={"data": export}, params={"mode": "merge"}).json()
    assert len(merge["updated"]) == 1

    replace = client.post(
        "/api/endpoints/preset/import", json={"data": export}, params={"mode": "replace", "dry_run": "true"}
    ).json()
    assert replace["dry_run"] is True

    invalid = client.post(
        "/api/endpoints/preset/import",
        json={"data": {"kind": "wrong", "endpoints": []}},
    )
    assert invalid.status_code == 400
