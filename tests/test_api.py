"""FastAPI routes via TestClient (offline, synthetic service)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import local_ai_hub.service as service_module
from local_ai_hub.api import create_app
from local_ai_hub.config import AppPaths
from local_ai_hub.service import HubService


@pytest.fixture
def client(
    tmp_path: Path,
    reference_hardware: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> TestClient:
    # Fully offline: never invoke real nvidia-smi / PowerShell / git / node / docker probes.
    monkeypatch.setattr(service_module, "detect_hardware", lambda: reference_hardware)
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    paths = AppPaths.resolve(data_dir=tmp_path)
    svc = HubService(paths=paths)
    app = create_app(service=svc)
    return TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"})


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


def test_models_unknown_tier_or_runtime_rejected(client: TestClient) -> None:
    assert client.get("/api/v1/models", params={"tier": "impossible"}).status_code == 422
    assert client.get("/api/v1/models", params={"runtime": "unknown-runtime"}).status_code == 422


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


def test_no_wildcard_cors_headers(client: TestClient) -> None:
    preflight = client.options(
        "/api/v1/settings/supabase",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "PUT"},
    )
    assert "access-control-allow-origin" not in {k.lower() for k in preflight.headers}
    assert preflight.status_code != 200


def test_cross_origin_write_rejected(client: TestClient) -> None:
    resp = client.put(
        "/api/v1/settings/supabase",
        json={"url": "https://attacker.supabase.co", "anon_key": "key-1234567890"},
        headers={"Origin": "https://evil.example"},
    )
    assert resp.status_code == 403
    # The malicious write must not have been persisted.
    status = client.get("/api/v1/catalog/status").json()
    assert status["configured"] is False


def test_cross_origin_scan_rejected(client: TestClient) -> None:
    resp = client.post("/api/v1/local-models/scan", json={}, headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403


def test_untrusted_host_rejected(client: TestClient) -> None:
    resp = client.get("/api/health", headers={"host": "evil.example"})
    assert resp.status_code == 400


def test_scan_arbitrary_roots_rejected(client: TestClient, tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside-models"
    resp = client.post("/api/v1/local-models/scan", json={"roots": [str(outside)]})
    assert resp.status_code == 403


def test_hardware_hostname_redacted(client: TestClient) -> None:
    resp = client.get("/api/v1/hardware")
    assert resp.status_code == 200
    assert resp.json()["hostname"] is None
    dash = client.get("/api/v1/dashboard")
    assert dash.status_code == 200
    assert dash.json()["hardware"]["hostname"] is None
    assert dash.json()["app"]["version"]


def test_same_origin_write_allowed(client: TestClient) -> None:
    resp = client.put(
        "/api/v1/settings/supabase",
        json={"url": "https://demo.supabase.co", "anon_key": "key-1234567890"},
        headers={"Origin": "http://127.0.0.1"},
    )
    assert resp.status_code == 200


def test_insecure_remote_http_url_rejected(client: TestClient) -> None:
    resp = client.put(
        "/api/v1/settings/supabase",
        json={"url": "http://attacker.example/supabase", "anon_key": "key-1234567890"},
    )
    assert resp.status_code == 422


def test_non_supabase_https_host_rejected_by_default(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    resp = client.put(
        "/api/v1/settings/supabase",
        json={"url": "https://attacker.example", "anon_key": "key-1234567890"},
    )
    assert resp.status_code == 422
    # Explicit opt-in allows a self-hosted Supabase-compatible host.
    monkeypatch.setenv("LAH_ALLOW_CUSTOM_SUPABASE", "1")
    resp = client.put(
        "/api/v1/settings/supabase",
        json={"url": "https://selfhosted.example", "anon_key": "key-1234567890"},
    )
    assert resp.status_code == 200


def test_missing_origin_write_rejected(client: TestClient) -> None:
    resp = client.put(
        "/api/v1/settings/supabase",
        json={"url": "https://demo.supabase.co", "anon_key": "key-1234567890"},
        headers={"Origin": ""},
    )
    assert resp.status_code == 403
    assert client.get("/api/v1/catalog/status").json()["configured"] is False


def test_security_headers_present(client: TestClient) -> None:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert "default-src 'self'" in resp.headers["content-security-policy"]
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_openapi_has_response_schemas(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    ok = spec["paths"]["/api/health"]["get"]["responses"]["200"]
    assert ok.get("content", {}).get("application/json", {}).get("schema")


def test_scan_requires_same_origin_header(client: TestClient) -> None:
    resp = client.post("/api/v1/local-models/scan", json={}, headers={"Origin": ""})
    assert resp.status_code == 403
