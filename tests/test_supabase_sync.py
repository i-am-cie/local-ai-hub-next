"""Supabase catalog sync: offline via httpx.MockTransport."""

from __future__ import annotations

import copy
import json

import httpx
import pytest

from local_ai_hub.catalog import ModelCatalog
from local_ai_hub.config import AppPaths
from local_ai_hub.service import HubService
from local_ai_hub.supabase_sync import (
    MAX_REMOTE_BYTES,
    SupabaseCatalogClient,
    SupabaseConfig,
    SupabaseError,
    apply_snapshot,
    load_remote_cache,
    save_remote_cache,
    update_config,
)


def _cfg() -> SupabaseConfig:
    return SupabaseConfig(
        url="https://demo.supabase.co",
        anon_key="test-anon-key-1234567890",
        table="model_catalog",
        catalog_id="latest",
    )


def _valid_payload(catalog: ModelCatalog, version: int) -> dict:
    payload = copy.deepcopy(catalog.data)
    payload["version"] = version
    payload["updated_at"] = "2026-12-17"
    return payload


def _make_client(handler: httpx.MockTransport) -> SupabaseCatalogClient:
    return SupabaseCatalogClient(_cfg(), transport=handler)


@pytest.fixture(autouse=True)
def _allow_mock_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mock-transport tests are offline; clear CI's global network kill-switch."""

    monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)


def _handler(status_code: int, row: dict | None) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        if row is None:
            return httpx.Response(status_code, json=[])
        return httpx.Response(status_code, json=[row])

    return httpx.MockTransport(handle)


def test_not_configured_returns_status(tmp_paths: AppPaths) -> None:
    svc = HubService(paths=tmp_paths)
    result = svc.sync_catalog()
    assert result["status"] == "not_configured"
    assert result["updated"] is False
    assert "未配置" in result["message"]


def test_fetch_latest_success_and_apply_snapshot(catalog: ModelCatalog, tmp_paths: AppPaths) -> None:
    payload = _valid_payload(catalog, catalog.version + 1)
    client = _make_client(
        _handler(
            200,
            {
                "id": "latest",
                "version": payload["version"],
                "updated_at": payload["updated_at"],
                "payload": payload,
            },
        )
    )
    snapshot = client.fetch_latest()
    assert snapshot["version"] == payload["version"]
    assert snapshot["payload"]["version"] == payload["version"]

    result = apply_snapshot(catalog, tmp_paths, snapshot)
    assert result["status"] == "updated"
    assert result["updated"] is True
    assert catalog.version == payload["version"]

    # Remote cache persisted to disk and readable.
    cached = load_remote_cache(tmp_paths)
    assert cached is not None
    assert cached["version"] == payload["version"]
    assert cached["payload"]["version"] == payload["version"]


def test_up_to_date_when_versions_equal(catalog: ModelCatalog, tmp_paths: AppPaths) -> None:
    payload = _valid_payload(catalog, catalog.version)
    client = _make_client(
        _handler(
            200,
            {
                "id": "latest",
                "version": catalog.version,
                "updated_at": payload["updated_at"],
                "payload": payload,
            },
        )
    )
    snapshot = client.fetch_latest()
    result = apply_snapshot(catalog, tmp_paths, snapshot)
    assert result["status"] == "up_to_date"
    assert result["updated"] is False


def test_stale_remote_is_rejected(catalog: ModelCatalog, tmp_paths: AppPaths) -> None:
    old = _valid_payload(catalog, catalog.version - 1)
    snapshot = {"version": old["version"], "updated_at": old["updated_at"], "payload": old}
    result = apply_snapshot(catalog, tmp_paths, snapshot)
    assert result["status"] == "stale"
    assert result["updated"] is False
    assert catalog.version  # local catalog untouched
    # No cache written for a stale snapshot.
    assert load_remote_cache(tmp_paths) is None


def test_invalid_payload_rejected(catalog: ModelCatalog) -> None:
    bad = copy.deepcopy(catalog.data)
    del bad["models"][0]["license"]
    client = _make_client(_handler(200, {"id": "latest", "version": 99, "updated_at": "2026-12-17", "payload": bad}))
    with pytest.raises(SupabaseError, match="校验失败"):
        client.fetch_latest()


def test_invalid_snapshot_apply_returns_invalid_status(catalog: ModelCatalog, tmp_paths: AppPaths) -> None:
    bad = copy.deepcopy(catalog.data)
    del bad["models"][0]["license"]
    bad["version"] = catalog.version + 1
    result = apply_snapshot(catalog, tmp_paths, {"version": bad["version"], "payload": bad})
    assert result["status"] == "invalid"
    assert result["updated"] is False


def test_http_401_raises(catalog: ModelCatalog) -> None:
    client = _make_client(_handler(401, None))
    with pytest.raises(SupabaseError, match="401"):
        client.fetch_latest()


def test_http_404_raises(catalog: ModelCatalog) -> None:
    client = _make_client(_handler(404, None))
    with pytest.raises(SupabaseError, match="404"):
        client.fetch_latest()


def test_http_500_raises(catalog: ModelCatalog) -> None:
    client = _make_client(_handler(500, None))
    with pytest.raises(SupabaseError, match="500"):
        client.fetch_latest()


def test_unsupported_json_body_raises(catalog: ModelCatalog) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content="not-json", headers={"content-type": "application/json"})

    client = _make_client(httpx.MockTransport(handle))
    with pytest.raises(SupabaseError, match="JSON"):
        client.fetch_latest()


def test_empty_rowset_raises(catalog: ModelCatalog) -> None:
    client = _make_client(_handler(200, None))
    with pytest.raises(SupabaseError, match="没有"):
        client.fetch_latest()


def test_network_kill_switch_blocks_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    with pytest.raises(SupabaseError, match="禁用"):
        _make_client(_handler(200, None))


def test_row_version_payload_version_mismatch_rejected(catalog: ModelCatalog, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)
    payload = _valid_payload(catalog, 1)
    client = _make_client(
        _handler(200, {"id": "latest", "version": 999, "updated_at": "2026-12-17", "payload": payload})
    )
    with pytest.raises(SupabaseError, match="版本不一致"):
        client.fetch_latest()


def test_oversized_response_rejected(catalog: ModelCatalog) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * (3 * 1024 * 1024))

    client = _make_client(httpx.MockTransport(handle))
    with pytest.raises(SupabaseError, match="上限"):
        client.fetch_latest()


def test_apply_snapshot_force_updates_same_version(catalog: ModelCatalog, tmp_paths: AppPaths) -> None:
    payload = _valid_payload(catalog, catalog.version)
    payload["changed"] = "forced"
    snapshot = {"version": catalog.version, "updated_at": payload["updated_at"], "payload": payload}
    result = apply_snapshot(catalog, tmp_paths, snapshot, force=True)
    assert result["status"] == "updated"
    assert result["updated"] is True
    assert catalog.data.get("changed") == "forced"


def test_apply_snapshot_version_mismatch_invalid(catalog: ModelCatalog, tmp_paths: AppPaths) -> None:
    payload = _valid_payload(catalog, catalog.version + 2)
    result = apply_snapshot(catalog, tmp_paths, {"version": catalog.version + 1, "payload": payload})
    assert result["status"] == "invalid"
    assert result["updated"] is False


def test_apply_snapshot_cache_write_failure_leaves_catalog_unchanged(
    catalog: ModelCatalog, tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    import local_ai_hub.supabase_sync as sync_module

    def broken_save(paths, snapshot) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(sync_module, "save_remote_cache", broken_save)
    original_version = catalog.version
    payload = _valid_payload(catalog, original_version + 1)
    result = apply_snapshot(catalog, tmp_paths, {"version": payload["version"], "payload": payload})
    assert result["status"] == "error"
    assert result["updated"] is False
    assert "无法写入" in result["message"]
    assert catalog.version == original_version


def test_supabase_url_whitelist_enforced_outside_http_api(tmp_paths: AppPaths, monkeypatch) -> None:
    from local_ai_hub.supabase_sync import resolve_config

    monkeypatch.setenv("SUPABASE_URL", "http://evil.example")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "test-anon-key-1234567890")
    with pytest.raises(SupabaseError, match="https://"):
        resolve_config(tmp_paths)
    with pytest.raises(SupabaseError, match="https:\\/\\/|https://"):
        SupabaseCatalogClient(SupabaseConfig(url="http://evil.example", anon_key="test-anon-key-1234567890"))
    svc = HubService(paths=tmp_paths)
    status = svc.sync_status()
    assert status["configured"] is False
    assert "config_error" in status
    result = svc.sync_catalog()
    assert result["status"] == "error"
    assert "https://" in result["message"]


def test_supabase_url_rejects_path_query_and_fragment() -> None:
    from local_ai_hub.supabase_sync import validate_supabase_url

    assert validate_supabase_url("https://demo.supabase.co") is None
    assert validate_supabase_url("https://demo.supabase.co/") is None
    for bad in (
        "https://demo.supabase.co/rest/v1",
        "https://demo.supabase.co?apikey=x",
        "https://demo.supabase.co#frag",
    ):
        with pytest.raises(SupabaseError, match="base URL"):
            validate_supabase_url(bad)


def test_supabase_url_rejects_malformed_hosts() -> None:
    from local_ai_hub.supabase_sync import validate_supabase_url

    assert validate_supabase_url("https://demo.supabase.co") is None
    assert validate_supabase_url("https://abc123.supabase.co/") is None
    assert validate_supabase_url("http://127.0.0.1:54321") is None
    bad_hosts = (
        "https://evil.com\\.supabase.co",
        "https://evil.com%2f.supabase.co",
        "https://.demo.supabase.co",
        "https://demo.supabase.co.",
        "https://demo..supabase.co",
        "https://-bad.supabase.co",
        "https://[::1",
    )
    for bad in bad_hosts:
        with pytest.raises(SupabaseError):
            validate_supabase_url(bad)


def test_apply_snapshot_rejects_untrusted_remote_source_url(catalog: ModelCatalog, tmp_paths: AppPaths) -> None:
    payload = _valid_payload(catalog, catalog.version + 1)
    payload["models"][0]["source_url"] = "https://evil.example/model"
    snapshot = {"version": payload["version"], "updated_at": "2026-12-17", "payload": payload}
    result = apply_snapshot(catalog, tmp_paths, snapshot)
    assert result["status"] == "invalid"
    assert "trusted host" in result["message"]
    assert catalog.version == payload["version"] - 1


def test_apply_snapshot_reports_catalog_diff_summary(catalog: ModelCatalog, tmp_paths: AppPaths) -> None:
    payload = _valid_payload(catalog, catalog.version + 1)
    extra = copy.deepcopy(payload["models"][0])
    extra["id"] = "extra-model"
    payload["models"].append(extra)
    snapshot = {"version": payload["version"], "updated_at": "2026-12-17", "payload": payload}
    result = apply_snapshot(catalog, tmp_paths, snapshot)
    assert result["status"] == "updated"
    assert result["changes"]["added"] == ["extra-model"]
    assert result["changes"]["added_count"] == 1
    assert result["changes"]["removed_count"] == 0


def test_remote_cache_invalid_payload_returns_none(tmp_paths: AppPaths) -> None:
    save_remote_cache(tmp_paths, {"version": 1, "payload": {"models": "not-a-list"}})
    assert load_remote_cache(tmp_paths) is None
    # NaN/Infinity in a cached snapshot must degrade to None, never propagate.
    tmp_paths.remote_catalog_file.write_text('{"version": 1, "payload": NaN}', encoding="utf-8")
    assert load_remote_cache(tmp_paths) is None


def test_config_masked_and_settings_roundtrip(tmp_paths: AppPaths) -> None:
    from local_ai_hub.supabase_sync import resolve_config, update_config

    cfg = update_config(tmp_paths, url="https://demo.supabase.co", anon_key="test-anon-key-1234567890", auto_sync=True)
    assert cfg.configured is True
    masked = cfg.masked()
    assert masked["anon_key_masked"].startswith("test-a")
    assert "1234567890" not in masked["anon_key_masked"]
    assert masked["auto_sync"] is True

    reloaded = resolve_config(tmp_paths)
    assert reloaded.url == "https://demo.supabase.co"
    assert reloaded.anon_key == "test-anon-key-1234567890"


def test_remote_redirect_is_rejected(catalog: ModelCatalog) -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"location": "https://evil.example/steal"})

    client = _make_client(httpx.MockTransport(handle))
    with pytest.raises(SupabaseError, match="重定向"):
        client.fetch_latest()
    # No second request followed the redirect (so apikey/Authorization stayed home).
    assert len(seen) == 1


def test_table_name_is_url_quoted() -> None:
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=[])

    cfg = SupabaseConfig(
        url="https://demo.supabase.co",
        anon_key="test-anon-key-1234567890",
        table="weird/table name",
        catalog_id="latest",
    )
    client = SupabaseCatalogClient(cfg, transport=httpx.MockTransport(handle))
    with pytest.raises(SupabaseError):
        client.fetch_latest()
    assert seen
    assert "/rest/v1/weird%2Ftable%20name?" in seen[0]
    assert "enabled=eq.true" in seen[0]


def test_content_length_over_limit_rejected_before_body_read(catalog: ModelCatalog) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": str(MAX_REMOTE_BYTES + 1)}, content=b"")

    client = _make_client(httpx.MockTransport(handle))
    with pytest.raises(SupabaseError, match="上限"):
        client.fetch_latest()


def test_update_config_can_clear_saved_anon_key(tmp_paths: AppPaths) -> None:
    from local_ai_hub.supabase_sync import resolve_config

    update_config(tmp_paths, url="https://demo.supabase.co", anon_key="test-anon-key-1234567890")
    # Blank anon_key keeps the saved key by default.
    update_config(tmp_paths, anon_key="")
    assert resolve_config(tmp_paths).anon_key == "test-anon-key-1234567890"
    # Explicit clear removes it while keeping the URL and other settings.
    cfg = update_config(tmp_paths, clear_anon_key=True, auto_sync=True)
    assert cfg.anon_key == ""
    assert cfg.url == "https://demo.supabase.co"
    assert cfg.configured is False
    assert cfg.auto_sync is True
    saved = (tmp_paths.settings_file).read_text(encoding="utf-8")
    assert "anon_key" not in saved


def test_update_config_can_clear_saved_url(tmp_paths: AppPaths) -> None:
    from local_ai_hub.supabase_sync import resolve_config

    update_config(tmp_paths, url="https://demo.supabase.co", anon_key="test-anon-key-1234567890")
    cfg = update_config(tmp_paths, clear_url=True)
    assert cfg.url == ""
    assert cfg.anon_key == "test-anon-key-1234567890"
    assert cfg.configured is False
    assert resolve_config(tmp_paths).url == ""


def test_apply_snapshot_can_skip_cache_persistence(catalog: ModelCatalog, tmp_paths: AppPaths) -> None:
    from local_ai_hub.supabase_sync import load_remote_cache, save_remote_cache

    payload = copy.deepcopy(catalog.data)
    payload["version"] = catalog.version + 1
    payload["models"][0]["name"] = "No Cache Write"
    snapshot = {"version": payload["version"], "payload": payload, "fetched_at": "2026-12-17T00:00:00+00:00"}
    save_remote_cache(tmp_paths, snapshot)
    before = tmp_paths.remote_catalog_file.read_bytes()
    result = apply_snapshot(catalog, tmp_paths, snapshot, force=True, persist_cache=False)
    assert result["status"] == "updated"
    assert catalog.version == payload["version"]
    assert tmp_paths.remote_catalog_file.read_bytes() == before
    cached = load_remote_cache(tmp_paths)
    assert cached["version"] == payload["version"]
    assert cached["payload"]["models"][0]["name"] == "No Cache Write"


def test_malformed_supabase_settings_are_normalized_and_do_not_crash_startup(tmp_paths: AppPaths) -> None:
    from local_ai_hub.supabase_sync import raw_config, read_settings, resolve_config

    tmp_paths.settings_file.write_text(json.dumps({"supabase": ["oops"], "keep": True}), encoding="utf-8")
    assert read_settings(tmp_paths)["supabase"] == {}
    assert read_settings(tmp_paths)["keep"] is True
    assert raw_config(tmp_paths).configured is False
    assert resolve_config(tmp_paths).configured is False

    # Service startup must survive the malformed node instead of raising
    # AttributeError ('list' object has no attribute 'get').
    svc = HubService(paths=tmp_paths)
    assert svc.sync_status()["configured"] is False

    # Updating config replaces the malformed node with a real mapping.
    cfg = update_config(tmp_paths, url="https://demo.supabase.co", anon_key="test-anon-key-1234567890")
    assert cfg.configured is True
    saved = json.loads(tmp_paths.settings_file.read_text(encoding="utf-8"))
    assert isinstance(saved["supabase"], dict)
    assert saved["supabase"]["url"] == "https://demo.supabase.co"
    assert saved["keep"] is True


def test_non_object_or_corrupt_settings_file_falls_back_to_defaults(tmp_paths: AppPaths) -> None:
    from local_ai_hub.supabase_sync import read_settings

    tmp_paths.settings_file.write_text("[1, 2, 3]", encoding="utf-8")
    assert read_settings(tmp_paths) == {}
    tmp_paths.settings_file.write_text("{not json", encoding="utf-8")
    assert read_settings(tmp_paths) == {}
    # HubService must also start cleanly when the file is not even JSON.
    assert HubService(paths=tmp_paths).sync_status()["configured"] is False


def test_non_utf8_settings_and_remote_cache_degrade_without_crashing(tmp_paths: AppPaths, caplog) -> None:
    from local_ai_hub.supabase_sync import load_remote_cache, read_settings

    tmp_paths.settings_file.write_bytes(b"\xff\xfe")
    assert read_settings(tmp_paths) == {}
    svc = HubService(paths=tmp_paths)
    assert svc.sync_status()["configured"] is False

    tmp_paths.remote_catalog_file.write_bytes(b"\xff\xfe")
    with caplog.at_level("WARNING", logger="local_ai_hub.supabase_sync"):
        assert load_remote_cache(tmp_paths) is None
    assert any("remote_catalog.json unreadable" in record.message for record in caplog.records)
    assert HubService(paths=tmp_paths).sync_status()["catalog_source"] == "builtin"


def test_round14_supabase_url_validates_ports() -> None:
    from local_ai_hub.supabase_sync import SupabaseError, validate_supabase_url

    assert validate_supabase_url("https://demo.supabase.co:443") is None
    assert validate_supabase_url("http://127.0.0.1:54321") is None
    for bad in (
        "https://demo.supabase.co:8443",
        "https://demo.supabase.co:bad",
        "https://demo.supabase.co:70000",
        "https://demo.supabase.co:",
    ):
        with pytest.raises(SupabaseError, match="port|443"):
            validate_supabase_url(bad)
