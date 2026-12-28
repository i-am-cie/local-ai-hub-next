"""FastAPI routes via TestClient (offline, synthetic service)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import local_ai_hub.service as service_module
from local_ai_hub.api import create_app
from local_ai_hub.catalog import CatalogError, validate_catalog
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
    monkeypatch.setattr(service_module, "disk_usage_for_path", lambda path, disks=None: reference_hardware["data_disk"])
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
    expected_tier_keys = {
        "id",
        "name",
        "tagline",
        "risk",
        "latency",
        "color",
        "covered_categories",
        "category_count",
        "estimated_download_gb",
        "local_ready_count",
        "current_runnable_categories",
        "current_needs_release_categories",
        "roster_count",
        "pressure_percent",
        "pressure_label",
        "pressure_basis",
        "has_disk_streaming",
        "may_write_disk",
        "memory_offload",
        "disk_budget",
    }
    for tier in body["tiers"]:
        # The flat dashboard summary must not be padded with TierPlan defaults
        # such as tier/summary/categories/all_local_roster.
        assert set(tier) == expected_tier_keys
        assert tier["pressure_label"] == "档位固有压力"
        assert tier["pressure_basis"] == "tier_budget"
        assert "categories" not in tier and "tier" not in tier and "summary" not in tier
        assert tier["may_write_disk"] is tier["has_disk_streaming"]
        assert isinstance(tier["memory_offload"], bool)
    by_id = {tier["id"]: tier for tier in body["tiers"]}
    assert by_id["hard"]["may_write_disk"] is False
    assert by_id["hard"]["memory_offload"] is True
    assert by_id["extreme"]["may_write_disk"] is True
    assert by_id["extreme"]["memory_offload"] is True
    assert body["catalog"]["stale"] is False
    assert body["catalog"]["stale_after_days"] == 180
    assert body["catalog"]["age_days"] is not None
    assert "last_error" in body["supabase"]


def test_openapi_dashboard_tier_summary_schema(client: TestClient) -> None:
    spec = client.app.openapi()
    schemas = spec["components"]["schemas"]
    summary = schemas["DashboardTierSummary"]
    props = set(summary["properties"])
    assert "pressure_label" in props and "pressure_basis" in props
    assert "may_write_disk" in props and "memory_offload" in props
    for absent in ("tier", "summary", "categories", "all_local_roster"):
        assert absent not in props
    tiers_schema = schemas["DashboardResponse"]["properties"]["tiers"]
    items = tiers_schema["items"]
    assert items.get("$ref") == "#/components/schemas/DashboardTierSummary" or items.get("allOf")


def test_catalog_and_recommendations_expose_freshness(client: TestClient) -> None:
    catalog = client.get("/api/v1/catalog").json()
    assert catalog["stale"] is False
    assert catalog["stale_after_days"] == 180
    assert isinstance(catalog["age_days"], int)
    recs = client.get("/api/v1/recommendations/new").json()
    assert recs["catalog_stale"] is False
    assert recs["catalog_stale_after_days"] == 180
    assert isinstance(recs["catalog_age_days"], int)
    status = client.get("/api/v1/catalog/status").json()
    assert "last_error" in status


def test_corrupt_scan_cache_does_not_break_core_endpoints(
    tmp_path: Path, reference_hardware: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_module, "detect_hardware", lambda: reference_hardware)
    monkeypatch.setattr(service_module, "disk_usage_for_path", lambda path, disks=None: reference_hardware["data_disk"])
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )

    def fake_scan_local(roots=None, overrides=None):
        return {
            "scanned_at": "2026-12-17T00:00:00+00:00",
            "duration_ms": 0.1,
            "roots": [],
            "count": 0,
            "truncated": False,
            "total_size_gb": 0.0,
            "by_category": {},
            "items": [],
            "errors": [],
        }

    monkeypatch.setattr(service_module, "scan_local", fake_scan_local)
    paths = AppPaths.resolve(data_dir=tmp_path / "data")
    paths.scan_cache_file.parent.mkdir(parents=True, exist_ok=True)
    paths.scan_cache_file.write_text('{"items": "oops"}', encoding="utf-8")
    svc = HubService(paths=paths)
    app = create_app(service=svc)
    with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as client:
        for endpoint in ("/api/v1/local-models", "/api/v1/tiers", "/api/v1/dashboard"):
            resp = client.get(endpoint)
            assert resp.status_code == 200, endpoint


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
    assert resp.json()["detail"] == "Unknown tier: nope"


def test_models_list(client: TestClient) -> None:
    resp = client.get("/api/v1/models")
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 29
    assert len(body["models"]) == 29
    assert body["models"][0]["fit_by_tier"]
    assert "fit_by_tier" not in body["models"][0]["fit"]


def test_models_list_filtered(client: TestClient) -> None:
    resp = client.get("/api/v1/models", params={"category": "text", "runtime": "ollama"})
    assert resp.status_code == 200
    body = resp.json()
    assert all(m["category"] == "text" and m["runtime"] == "ollama" for m in body["models"])


def test_models_unknown_tier_or_runtime_rejected(client: TestClient) -> None:
    assert client.get("/api/v1/models", params={"tier": "impossible"}).status_code == 422
    assert client.get("/api/v1/models", params={"runtime": "unknown-runtime"}).status_code == 422
    assert client.get("/api/v1/models", params={"category": "bogus"}).status_code == 422


def test_models_pagination(client: TestClient) -> None:
    resp = client.get("/api/v1/models", params={"limit": 5, "offset": 2})
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 5
    assert body["total"] == 29
    assert body["offset"] == 2
    assert body["limit"] == 5
    assert len(body["models"]) == 5


def test_ipv6_loopback_host_is_accepted(
    tmp_path: Path, reference_hardware: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_module, "detect_hardware", lambda: reference_hardware)
    monkeypatch.setattr(service_module, "disk_usage_for_path", lambda path, disks=None: reference_hardware["data_disk"])
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    svc = HubService(paths=AppPaths.resolve(data_dir=tmp_path))
    app = create_app(service=svc)
    with TestClient(app, base_url="http://127.0.0.1:8765") as ipv6_client:
        headers = {"Host": "[::1]:8765", "Origin": "http://[::1]:8765"}
        assert ipv6_client.get("/api/health", headers=headers).status_code == 200
        assert ipv6_client.get("/api/v1/tiers", headers=headers).status_code == 200


def test_roots_settings_roundtrip_and_validation(client: TestClient, tmp_path: Path) -> None:
    initial = client.get("/api/v1/settings/roots")
    assert initial.status_code == 200
    assert initial.json()["model_roots"] == []

    root_dir = tmp_path / "models"
    root_dir.mkdir()
    comfy_dir = tmp_path / "ComfyUI"
    comfy_dir.mkdir()
    llama_dir = tmp_path / "llama.cpp"
    llama_dir.mkdir()
    tools_dir = tmp_path / "tools"
    tools_dir.mkdir()
    payload = {
        "model_roots": [str(root_dir)],
        "comfyui_dir": str(comfy_dir),
        "llama_cpp_dir": str(llama_dir),
        "tools_root": str(tools_dir),
    }
    saved = client.put("/api/v1/settings/roots", json=payload)
    assert saved.status_code == 200
    body = saved.json()
    assert body["model_roots"] == [str(root_dir.resolve())]
    assert body["comfyui_dir"] == str(comfy_dir.resolve())
    assert body["effective_roots"][0] == str(root_dir.resolve())
    assert body["scan"]["count"] == 0

    overrides = json.loads((tmp_path / "local_overrides.json").read_text(encoding="utf-8"))
    assert str(root_dir.resolve()) in overrides["model_roots"]
    assert overrides["comfyui_dir"] == str(comfy_dir.resolve())

    file_path = tmp_path / "not-a-dir.txt"
    file_path.write_text("x", encoding="utf-8")
    bad = client.put("/api/v1/settings/roots", json={"model_roots": [str(file_path)]})
    assert bad.status_code == 422

    missing = client.put("/api/v1/settings/roots", json={"model_roots": [str(tmp_path / "missing-dir")]})
    assert missing.status_code == 422
    assert "不存在" in missing.json()["detail"]

    too_many = []
    for idx in range(17):
        extra = tmp_path / f"root_{idx}"
        extra.mkdir()
        too_many.append(str(extra))
    assert client.put("/api/v1/settings/roots", json={"model_roots": too_many}).status_code == 422

    # Saving without rescan is supported: config changes, no scan summary is returned.
    saved_only = client.put("/api/v1/settings/roots", json={"model_roots": [str(root_dir)], "rescan": False})
    assert saved_only.status_code == 200
    assert "scan" not in saved_only.json()
    assert saved_only.json()["model_roots"] == [str(root_dir.resolve())]


def test_roots_update_while_scan_busy_returns_409_without_writing(client: TestClient, tmp_path: Path) -> None:
    svc = client.app.state.service
    root_dir = tmp_path / "busy-models"
    root_dir.mkdir()
    with svc._ops_lock:
        svc._active_ops.add("scan")
    try:
        resp = client.put("/api/v1/settings/roots", json={"model_roots": [str(root_dir)]})
    finally:
        with svc._ops_lock:
            svc._active_ops.discard("scan")
    assert resp.status_code == 409
    assert "scan" in resp.json()["detail"]
    assert not (tmp_path / "local_overrides.json").exists()

    # Once the scan slot is free the same request succeeds and persists.
    ok = client.put("/api/v1/settings/roots", json={"model_roots": [str(root_dir)]})
    assert ok.status_code == 200
    assert ok.json()["model_roots"] == [str(root_dir.resolve())]


def test_corrupt_local_overrides_is_reported_and_never_overwritten(tmp_path: Path, reference_hardware: dict) -> None:
    from local_ai_hub.config import LocalOverridesError, read_local_overrides

    paths = AppPaths.resolve(data_dir=tmp_path)
    original = '{"local_match": {"qwen3.5-4b": ["qwen.gguf"]}, "broken":'
    paths.local_overrides_file.write_text(original, encoding="utf-8")
    svc = HubService(paths=paths)
    assert svc.roots_status()["config_error"]
    assert svc.overrides == {}
    app = create_app(service=svc)
    with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as c:
        status = c.get("/api/v1/settings/roots")
        assert status.status_code == 200
        assert status.json()["config_error"]
        refused = c.put("/api/v1/settings/roots", json={"model_roots": [str(tmp_path)], "rescan": False})
        assert refused.status_code == 422
        assert "local_overrides.json" in refused.json()["detail"]
    assert paths.local_overrides_file.read_text(encoding="utf-8") == original
    with pytest.raises(LocalOverridesError):
        read_local_overrides(paths, strict=True)


def test_reset_remote_catalog_endpoint_restores_builtin(client: TestClient) -> None:
    svc = client.app.state.service
    builtin_version = svc.catalog.version
    payload = copy.deepcopy(svc.catalog.data)
    payload["version"] = builtin_version + 1
    snapshot = {
        "version": payload["version"],
        "updated_at": "2026-12-18",
        "payload": payload,
        "source": "https://demo.supabase.co/rest/v1/model_catalog",
    }
    from local_ai_hub.supabase_sync import apply_snapshot

    assert apply_snapshot(svc.catalog, svc.paths, snapshot)["status"] == "updated"
    svc._catalog_source = "remote"
    svc._invalidate_remote_cache()
    svc._invalidate_derived_caches()

    before = client.get("/api/v1/catalog/status").json()
    assert before["catalog_source"] == "remote"
    assert before["cache_present"] is True
    assert before["local_catalog_version"] == builtin_version + 1

    reset = client.delete("/api/v1/catalog/remote")
    assert reset.status_code == 200
    body = reset.json()
    assert body["status"] == "reset"
    assert body["cache_removed"] is True
    assert body["catalog_source"] == "builtin"
    assert body["local_version"] == builtin_version
    assert not svc.paths.remote_catalog_file.exists()

    after = client.get("/api/v1/catalog/status").json()
    assert after["catalog_source"] == "builtin"
    assert after["cache_present"] is False
    assert after["local_catalog_version"] == builtin_version

    # With no cache left, the reset endpoint stays idempotent.
    again = client.delete("/api/v1/catalog/remote")
    assert again.status_code == 200
    assert again.json()["cache_removed"] is False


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


def test_dashboard_local_scan_uses_installed_count(client: TestClient) -> None:
    body = client.get("/api/v1/dashboard").json()
    assert "installed_count" in body["local_scan"]
    assert "installed_models" not in body["local_scan"]
    local = client.get("/api/v1/local-models").json()
    assert isinstance(local["installed_models"], list)


def test_local_models_endpoint(client: TestClient) -> None:
    resp = client.get("/api/v1/local-models")
    assert resp.status_code == 200
    body = resp.json()
    assert "items" not in body
    assert "installed_models" in body
    assert body["count"] == 0

    full = client.get("/api/v1/local-models", params={"include_items": "true"})
    assert full.status_code == 200
    assert "items" in full.json()


def test_scan_empty_roots_list_rejected(client: TestClient) -> None:
    resp = client.post("/api/v1/local-models/scan", json={"roots": []})
    assert resp.status_code == 422


def test_openapi_documents_response_fields(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    schemas = schema["components"]["schemas"]
    assert {"RootsSettingsResponse", "RootsSettingsRequest", "RemoteCatalogResetResponse"} <= set(schemas)
    settings_fields = set(schemas["SettingsResponse"]["properties"])
    assert {
        "configured",
        "url",
        "auto_sync",
        "config_error",
        "last_sync",
        "cache_present",
        "catalog_source",
    } <= settings_fields
    stats_fields = set(schemas["CatalogStatsResponse"]["properties"])
    assert {"total", "downloadable", "local_only", "by_category", "by_runtime", "by_tier"} <= stats_fields
    dashboard_fields = set(schemas["DashboardResponse"]["properties"])
    assert {"generated_at", "local_scan", "supabase", "new_recommendations", "catalog_new_count"} <= dashboard_fields
    model_fields = set(schemas["ModelView"]["properties"])
    assert {
        "installed",
        "downloadable",
        "local",
        "fit",
        "fit_by_tier",
        "launch",
        "deploy",
        "local_match",
    } <= model_fields
    assert "fit_by_tier" not in schemas["ModelFit"]["properties"]


def test_responses_disable_caching(client: TestClient) -> None:
    resp = client.get("/api/v1/dashboard")
    assert resp.headers["cache-control"] == "no-store"
    assert client.get("/api/health").headers["cache-control"] == "no-store"
    assert client.get("/").headers["cache-control"] == "no-store"
    static = client.get("/static/app.js")
    assert static.headers.get("cache-control") != "no-store"


def test_clear_saved_url_and_conflict_with_new_url(client: TestClient) -> None:
    bad_path = client.put(
        "/api/v1/settings/supabase",
        json={"url": "https://demo.supabase.co/rest/v1", "anon_key": "key-1234567890"},
    )
    assert bad_path.status_code == 422
    saved = client.put(
        "/api/v1/settings/supabase",
        json={"url": "https://demo.supabase.co", "anon_key": "key-1234567890"},
    )
    assert saved.status_code == 200
    conflict = client.put(
        "/api/v1/settings/supabase",
        json={"url": "https://demo.supabase.co", "clear_url": True},
    )
    assert conflict.status_code == 422
    key_conflict = client.put(
        "/api/v1/settings/supabase",
        json={"anon_key": "key-1234567890", "clear_anon_key": True},
    )
    assert key_conflict.status_code == 422
    assert "clear_anon_key" in key_conflict.json()["detail"]
    # The rejected request must not have cleared the previously saved key.
    assert client.get("/api/v1/catalog/status").json()["configured"] is True
    cleared = client.put("/api/v1/settings/supabase", json={"clear_url": True})
    assert cleared.status_code == 200
    assert cleared.json()["url"] == ""
    assert client.get("/api/v1/catalog/status").json()["configured"] is False


def test_wildcard_allow_host_is_not_honored(client: TestClient, tmp_path: Path) -> None:
    app = create_app(service=HubService(paths=AppPaths.resolve(data_dir=tmp_path / "wild")), allowed_hosts=["*"])
    wild = TestClient(app, base_url="http://127.0.0.1")
    assert wild.get("/api/health", headers={"host": "evil.example"}).status_code == 400
    assert wild.get("/api/health").status_code == 200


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
    for bad in (
        "https://evil.com\\.supabase.co",
        "https://evil.com%2f.supabase.co",
        "https://.supabase.co",
    ):
        resp = client.put("/api/v1/settings/supabase", json={"url": bad, "anon_key": "key-1234567890"})
        assert resp.status_code == 422, bad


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


def test_docs_and_redoc_use_self_hosted_assets(client: TestClient) -> None:
    for path, asset in (
        ("/docs", "/static/vendor/swagger-ui-bundle.js"),
        ("/redoc", "/static/vendor/redoc.standalone.js"),
    ):
        resp = client.get(path)
        assert resp.status_code == 200
        html = resp.text
        assert asset in html
        assert "cdn.jsdelivr.net" not in html
        assert "unpkg.com" not in html
        assert "https://" not in html
        assert "script-src 'self' 'unsafe-inline'" in resp.headers["content-security-policy"]
    assert client.get("/static/vendor/swagger-ui-bundle.js").status_code == 200
    assert client.get("/static/vendor/swagger-ui.css").status_code == 200
    assert (
        client.get("/api/health")
        .headers["content-security-policy"]
        .startswith("default-src 'self'; script-src 'self';")
    )


def test_lan_allowed_host_can_read_and_write(
    tmp_path: Path,
    reference_hardware: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service_module, "detect_hardware", lambda: reference_hardware)
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    paths = AppPaths.resolve(data_dir=tmp_path)
    svc = HubService(paths=paths)
    app = create_app(
        service=svc,
        allowed_hosts=["127.0.0.1", "localhost", "::1", "0.0.0.0", "192.168.1.50"],
    )
    lan = TestClient(
        app,
        base_url="http://192.168.1.50:8765",
        headers={"Origin": "http://192.168.1.50:8765"},
    )
    assert lan.get("/api/v1/dashboard").status_code == 200
    sync = lan.post("/api/v1/catalog/sync")
    assert sync.status_code == 200
    assert sync.json()["status"] == "not_configured"
    save = lan.put(
        "/api/v1/settings/supabase",
        json={"url": "https://demo.supabase.co", "anon_key": "key-1234567890"},
    )
    assert save.status_code == 200
    assert save.json()["configured"] is True

    # Different port / cross-site origins are still rejected.
    wrong_port = lan.put(
        "/api/v1/settings/supabase",
        json={"url": "https://demo.supabase.co"},
        headers={"Origin": "http://192.168.1.50:9999"},
    )
    assert wrong_port.status_code == 403
    evil = lan.put(
        "/api/v1/settings/supabase",
        json={"url": "https://demo.supabase.co"},
        headers={"Origin": "https://evil.example"},
    )
    assert evil.status_code == 403
    # LAN host is rejected entirely when it is not in allowed_hosts.
    app_loopback_only = create_app(service=HubService(paths=AppPaths.resolve(data_dir=tmp_path / "other")))
    blocked = TestClient(app_loopback_only, base_url="http://192.168.1.50:8765")
    assert blocked.get("/api/v1/health").status_code == 400


def test_clear_anon_key_and_toggle_auto_sync_without_resubmitting_url(client: TestClient) -> None:
    saved = client.put(
        "/api/v1/settings/supabase",
        json={"url": "https://demo.supabase.co", "anon_key": "key-1234567890", "auto_sync": False},
    )
    assert saved.status_code == 200
    assert saved.json()["configured"] is True

    # Empty URL + empty key only toggles auto_sync; saved URL/key are preserved.
    toggled = client.put("/api/v1/settings/supabase", json={"auto_sync": True})
    assert toggled.status_code == 200
    assert toggled.json()["auto_sync"] is True
    assert toggled.json()["url"] == "https://demo.supabase.co"
    assert toggled.json()["configured"] is True

    cleared = client.put("/api/v1/settings/supabase", json={"clear_anon_key": True})
    assert cleared.status_code == 200
    body = cleared.json()
    assert body["configured"] is False
    assert body["anon_key_masked"] == ""
    assert body["url"] == "https://demo.supabase.co"

    # Setting only a new key with an empty URL reuses the saved URL.
    rekeyed = client.put("/api/v1/settings/supabase", json={"anon_key": "new-key-123456"})
    assert rekeyed.status_code == 200
    assert rekeyed.json()["configured"] is True


def test_malformed_optional_catalog_fields_are_rejected_without_breaking_search(client: TestClient) -> None:
    svc = client.app.state.service
    valid = copy.deepcopy(svc.catalog.data)
    for mutation in (
        lambda p: p["models"][0].__setitem__("tags", [1]),
        lambda p: p["models"][0].__setitem__("description", {"bad": 1}),
        lambda p: p["models"][0].__setitem__("requires_pagefile_gb", "16"),
        lambda p: p["models"][0].__setitem__("tier_tags", [{"x": 1}]),
    ):
        payload = copy.deepcopy(valid)
        mutation(payload)
        assert validate_catalog(payload, trusted_sources=True)
        with pytest.raises(CatalogError):
            svc.catalog.replace(payload)
        # The live catalog stays valid and every endpoint still works.
        for endpoint in (
            "/api/v1/models?q=qwen",
            "/api/v1/models?limit=5",
            "/api/v1/tiers",
            "/api/v1/dashboard",
            "/api/v1/local-models",
        ):
            resp = client.get(endpoint)
            assert resp.status_code == 200, endpoint
    assert client.get("/api/v1/models", params={"q": "qwen"}).status_code == 200


def test_api_token_auth_and_cross_site_get_guard(
    tmp_path: Path, reference_hardware: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_module, "detect_hardware", lambda: reference_hardware)
    monkeypatch.setattr(service_module, "disk_usage_for_path", lambda path, disks=None: reference_hardware["data_disk"])
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    svc = HubService(paths=AppPaths.resolve(data_dir=tmp_path))
    # Non-ASCII tokens are rejected up front with a clear error instead of
    # crashing every protected request with TypeError from compare_digest.
    with pytest.raises(ValueError, match="ASCII"):
        create_app(service=svc, auth_token="密码123")
    app = create_app(
        service=svc,
        allowed_hosts=["127.0.0.1", "localhost", "::1", "192.168.1.50"],
        auth_token="s3cret-token",
    )
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.get("/api/health").status_code == 200
        assert c.get("/api/v1/dashboard").status_code == 401
        assert c.get("/api/v1/dashboard", headers={"Authorization": "Bearer wrong"}).status_code == 401
        # A malformed non-ASCII header is still just a mismatch (401), never a 500.
        assert c.get("/api/v1/dashboard", headers={"X-API-Token": "café".encode("latin-1")}).status_code == 401
        assert c.get("/api/v1/dashboard", headers={"Authorization": "Bearer s3cret-token"}).status_code == 200
        assert c.get("/api/v1/dashboard", headers={"X-API-Token": "s3cret-token"}).status_code == 200
        # Legacy cookie transport is no longer accepted (only header tokens).
        assert c.get("/api/v1/dashboard", headers={"Cookie": "lah_api_token=s3cret-token"}).status_code == 401

        # A spoofed Host/Origin write is stopped by the token gate.
        spoof_headers = {"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765"}
        assert c.post("/api/v1/catalog/sync", headers=spoof_headers).status_code == 401
        ok = c.post("/api/v1/catalog/sync", headers={**spoof_headers, "Authorization": "Bearer s3cret-token"})
        assert ok.status_code == 200

        # OpenAPI advertises both supported token transports so Try-it-out and
        # generated SDKs know how to authenticate.
        spec = c.get("/openapi.json", headers={"Authorization": "Bearer s3cret-token"}).json()
        schemes = spec["components"]["securitySchemes"]
        assert schemes["BearerAuth"] == {"type": "http", "scheme": "bearer", "bearerFormat": "API token"}
        assert schemes["ApiKeyHeader"] == {"type": "apiKey", "in": "header", "name": "X-API-Token"}
        assert spec["paths"]["/api/v1/dashboard"]["get"]["security"] == [
            {"BearerAuth": []},
            {"ApiKeyHeader": []},
        ]
        assert "security" not in spec["paths"]["/api/health"]["get"]

        # Cross-site browser GETs cannot trigger expensive probes even with a token.
        cross = c.get(
            "/api/v1/hardware?refresh=true",
            headers={"Sec-Fetch-Site": "cross-site", "Authorization": "Bearer s3cret-token"},
        )
        assert cross.status_code == 403
        assert cross.headers["cache-control"] == "no-store"
        # Top-level page navigation is still allowed; only /api/* is guarded.
        assert c.get("/", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200


def test_model_view_reports_best_fit_and_fit_by_tier(client: TestClient) -> None:
    local_only = client.get("/api/v1/models/qwen4-35b-a3b-local").json()
    assert local_only["downloadable"] is False
    assert local_only["fit"]["evaluated_in_tier"] in {"easy", "balanced", "hard", "extreme"}
    assert set(local_only["fit_by_tier"]) == set(local_only["tier_tags"])

    downloadable = client.get("/api/v1/models/qwen4-35b-a3b").json()
    assert downloadable["downloadable"] is True

    # Multi-tier models report the best tier fit and expose every tier's verdict.
    cosy = client.get("/api/v1/models/cosyvoice3-0.5b-local").json()
    assert cosy["fit"]["evaluated_in_tier"] in {"easy", "balanced", "hard", "extreme"}
    for payload in cosy["fit_by_tier"].values():
        assert payload["evaluated_in_tier"] in {"easy", "balanced", "hard", "extreme"}

    # Local-only image-edit entry is valid in extreme, matching the tier plan.
    edit = client.get("/api/v1/models/qwen-image-edit-2511-local").json()
    assert edit["fit"]["evaluated_in_tier"] in {"hard", "extreme"}
    assert edit["fit"]["usable"] is True
    assert edit["fit"]["fit"] in {"good", "extreme"}
    assert edit["fit_by_tier"]["extreme"]["usable"] is True


def test_overlapping_scan_and_sync_api_return_409(client: TestClient) -> None:
    svc = client.app.state.service
    svc._active_ops.add("sync")
    try:
        resp = client.post("/api/v1/catalog/sync")
        assert resp.status_code == 409
        assert "正在进行中" in resp.json()["detail"]
    finally:
        svc._active_ops.discard("sync")
    svc._active_ops.add("scan")
    try:
        resp = client.post("/api/v1/local-models/scan", json={})
        assert resp.status_code == 409
    finally:
        svc._active_ops.discard("scan")


def test_frontend_reads_token_only_from_url_fragment() -> None:
    app_js = (Path(__file__).resolve().parent.parent / "src/local_ai_hub/static/app.js").read_text(encoding="utf-8")
    assert "window.location.hash" in app_js
    assert "params.get('token')" not in app_js
