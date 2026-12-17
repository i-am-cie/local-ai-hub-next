"""FastAPI routes via TestClient (offline, synthetic service)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from local_ai_hub.api import create_app
from local_ai_hub.config import AppPaths
from local_ai_hub.service import HubService


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    paths = AppPaths.resolve(data_dir=tmp_path)
    svc = HubService(paths=paths)
    app = create_app(service=svc)
    return TestClient(app)


def test_health(client: TestClient) -> None:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["version"]


def test_dashboard(client: TestClient) -> None:
    resp = client.get("/api/v1/dashboard")
    assert resp.status_code == 200
    body = resp.json()
    assert body["app"]["name"] == "Local AI Hub"
    assert "hardware" in body
    assert "environment" in body
    assert len(body["tiers"]) == 4
    assert "supabase" in body
    assert "new_recommendations" in body


def test_tiers_list(client: TestClient) -> None:
    resp = client.get("/api/v1/tiers")
    assert resp.status_code == 200
    plans = resp.json()["tiers"]
    assert [p["tier"]["id"] for p in plans] == ["easy", "balanced", "hard", "extreme"]


def test_tier_detail_extreme(client: TestClient) -> None:
    resp = client.get("/api/v1/tiers/extreme")
    assert resp.status_code == 200
    plan = resp.json()
    assert plan["tier"]["id"] == "extreme"
    assert "all_local_roster" in plan
    assert plan["summary"]["category_count"] >= 6


def test_tier_detail_unknown_404(client: TestClient) -> None:
    resp = client.get("/api/v1/tiers/nope")
    assert resp.status_code == 404


def test_models_list(client: TestClient) -> None:
    resp = client.get("/api/v1/models")
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 25
    assert len(body["models"]) == 25


def test_models_list_filtered(client: TestClient) -> None:
    resp = client.get("/api/v1/models", params={"category": "text", "runtime": "ollama"})
    assert resp.status_code == 200
    body = resp.json()
    assert all(m["category"] == "text" and m["runtime"] == "ollama" for m in body["models"])


def test_model_detail(client: TestClient) -> None:
    resp = client.get("/api/v1/models/qwen3.5-4b")
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == "qwen3.5-4b"
    assert "fit" in body
    assert "launch" in body


def test_model_detail_unknown_404(client: TestClient) -> None:
    resp = client.get("/api/v1/models/unknown-model")
    assert resp.status_code == 404


def test_local_models_endpoint(client: TestClient) -> None:
    resp = client.get("/api/v1/local-models")
    assert resp.status_code == 200
    body = resp.json()
    assert "items" in body
    assert "installed_models" in body
    assert body["count"] == 0


def test_catalog_status(client: TestClient) -> None:
    resp = client.get("/api/v1/catalog/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["configured"] is False
    assert "local_catalog_version" in body


def test_put_supabase_settings(client: TestClient) -> None:
    payload = {"url": "https://demo.supabase.co", "anon_key": "key-1234567890", "auto_sync": True}
    resp = client.put("/api/v1/settings/supabase", json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert body["configured"] is True
    assert body["url"] == "https://demo.supabase.co"
    assert body["auto_sync"] is True

    # Persisted across reads.
    resp = client.get("/api/v1/catalog/status")
    assert resp.json()["configured"] is True


def test_put_supabase_bad_url_rejected(client: TestClient) -> None:
    resp = client.put("/api/v1/settings/supabase", json={"url": "ftp://bad", "anon_key": "key-1234567890"})
    assert resp.status_code == 422


def test_new_recommendations(client: TestClient) -> None:
    resp = client.get("/api/v1/recommendations/new")
    assert resp.status_code == 200
    body = resp.json()
    assert "count" in body
    assert "items" in body
    for item in body["items"]:
        assert "model" in item
        assert "why" in item


def test_unknown_api_path_404(client: TestClient) -> None:
    resp = client.get("/api/v1/does-not-exist")
    assert resp.status_code == 404
