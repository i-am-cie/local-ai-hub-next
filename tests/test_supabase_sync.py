"""Supabase catalog sync: offline via httpx.MockTransport."""

from __future__ import annotations

import copy

import httpx
import pytest

from local_ai_hub.catalog import ModelCatalog
from local_ai_hub.config import AppPaths
from local_ai_hub.service import HubService
from local_ai_hub.supabase_sync import (
    SupabaseCatalogClient,
    SupabaseConfig,
    SupabaseError,
    apply_snapshot,
    load_remote_cache,
    save_remote_cache,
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


def test_remote_cache_invalid_payload_returns_none(tmp_paths: AppPaths) -> None:
    save_remote_cache(tmp_paths, {"version": 1, "payload": {"models": "not-a-list"}})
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
