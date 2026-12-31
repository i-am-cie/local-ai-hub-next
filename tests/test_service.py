"""Service-layer lifecycle, caching, auto-sync, dates and hardware reuse."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

import local_ai_hub.service as service_module
from local_ai_hub.catalog import is_local_only
from local_ai_hub.config import AppPaths
from local_ai_hub.service import HubService
from local_ai_hub.supabase_sync import update_config


def _sample_hardware() -> dict:
    return {
        "captured_at": "2026-12-17T00:00:00+00:00",
        "hostname": "unit-test",
        "os": "Windows",
        "os_version": "11",
        "architecture": "AMD64",
        "python_version": "3.13.0",
        "cpu": {"model": "Intel Core i7-13700HX", "physical_cores": 16, "logical_cores": 24},
        "memory": {"total_gb": 16.0, "available_gb": 10.0, "used_percent": 37.5},
        "gpus": [{"name": "NVIDIA GeForce RTX 5060 Laptop GPU", "vendor": "nvidia", "vram_total_gb": 8.0}],
        "disks": [{"mount": "C:\\", "total_gb": 512.0, "free_gb": 100.0}],
        "data_disk": {"mount": "C:\\", "total_gb": 512.0, "free_gb": 100.0},
        "accelerator": {
            "has_cuda": True,
            "backend": "cuda",
            "vram_total_gb": 8.0,
            "vram_free_gb": 6.0,
            "primary_gpu": "NVIDIA GeForce RTX 5060 Laptop GPU",
        },
        "profile": {"vram_gb": 8.0, "ram_gb": 16.0, "label": "8GB 主流级", "summary": "RTX 5060 · 8GB"},
    }


def test_hardware_probed_once_and_reused_by_environment(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    svc = HubService(paths=paths)
    calls = {"detect": 0, "env": []}

    def fake_detect_hardware() -> dict:
        calls["detect"] += 1
        return _sample_hardware()

    def fake_detect_environment(gpu=None, overrides=None) -> dict:
        calls["env"].append((gpu, overrides))
        return {"accelerator": gpu or {}, "tools": [], "ready_count": 0}

    monkeypatch.setattr(service_module, "detect_hardware", fake_detect_hardware)
    monkeypatch.setattr(service_module, "detect_environment", fake_detect_environment)

    hw = svc.hardware()
    env = svc.environment()
    assert calls["detect"] == 1
    assert calls["env"][0][0] == hw["accelerator"]
    assert env["accelerator"]["backend"] == "cuda"

    # Returned snapshots are defensive copies: mutating them cannot poison cache.
    hw["accelerator"]["backend"] = "mutated"
    assert svc.hardware()["accelerator"]["backend"] == "cuda"

    # Cache hit: no extra detect on repeat calls or environment(refresh=True).
    svc.hardware()
    svc.environment(refresh=True)
    assert calls["detect"] == 1
    assert len(calls["env"]) == 2


def test_sync_invalidates_installed_cache(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    svc = HubService(paths=paths)
    svc.local_inventory()
    assert svc._installed_cache == {}
    svc._installed_cache = {"sentinel": {"installed": True}}
    svc._inventory_cache = {"sentinel": True}
    svc._inventory_cache_key = ("sentinel",)

    snapshot = {
        "version": svc.catalog.version + 1,
        "updated_at": svc.catalog.updated_at,
        "payload": copy.deepcopy(svc.catalog.data),
        "source": "https://demo.supabase.co/rest/v1/model_catalog",
    }
    snapshot["payload"]["version"] = snapshot["version"]

    class FakeClient:
        def __init__(self, cfg):
            self.cfg = cfg

        def fetch_latest(self):
            return snapshot

    update_config(paths, url="https://demo.supabase.co", anon_key="test-key-123456", auto_sync=False)
    monkeypatch.setattr(service_module, "SupabaseCatalogClient", FakeClient)
    svc.installed_map()
    assert svc._installed_cache is not None
    result = svc.sync_catalog()
    assert result["status"] == "updated"
    assert svc.catalog.version == snapshot["version"]
    assert result["local_version"] == snapshot["version"]
    assert result["local_updated_at"] == snapshot["updated_at"]
    assert result["remote_version"] == snapshot["version"]
    assert svc._installed_cache is None
    assert svc._inventory_cache is None


def test_auto_sync_runs_on_startup(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    update_config(paths, url="https://demo.supabase.co", anon_key="test-key-123456", auto_sync=True)
    calls = []

    class FakeClient:
        def __init__(self, cfg):
            self.cfg = cfg
            self.base_version = 1

        def fetch_latest(self):
            catalog_data = json.loads(paths.catalog_file.read_text(encoding="utf-8"))
            payload = copy.deepcopy(catalog_data)
            payload["version"] = catalog_data["version"] + 1
            return {"version": payload["version"], "updated_at": "2026-12-17", "payload": payload}

    def fake_client(cfg):
        calls.append(cfg.url)
        return FakeClient(cfg)

    expected = json.loads(paths.catalog_file.read_text(encoding="utf-8"))["version"] + 1
    monkeypatch.setattr(service_module, "SupabaseCatalogClient", fake_client)
    svc = HubService(paths=paths)
    svc.wait_for_auto_sync(2)
    assert calls == ["https://demo.supabase.co"]
    assert svc.catalog.version == expected


def test_corrupt_scan_cache_is_quarantined_without_blocking_startup(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    paths.scan_cache_file.write_text('{"items": "oops"}', encoding="utf-8")
    scans = []

    def fake_scan_local(roots=None, overrides=None):
        scans.append(True)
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
    svc = HubService(paths=paths, auto_scan=False)
    assert scans == []
    assert not paths.scan_cache_file.exists()
    assert (tmp_path / "scan_cache.json.corrupt").is_file()
    inv = svc.local_inventory()
    assert inv.get("never_scanned") is True
    assert inv["count"] == 0

    # Only auto_scan=True starts the asynchronous rebuild after quarantining.
    auto_dir = tmp_path / "auto"
    auto_paths = AppPaths.resolve(data_dir=auto_dir)
    auto_paths.scan_cache_file.write_text('{"items": "oops"}', encoding="utf-8")
    svc_auto = HubService(paths=auto_paths, auto_scan=True)
    svc_auto.wait_for_auto_scan(3)
    assert scans == [True]
    from local_ai_hub.scanner import load_scan_cache

    assert load_scan_cache(auto_paths.scan_cache_file) is not None
    assert (auto_dir / "scan_cache.json.corrupt").is_file()


def test_auto_sync_runs_in_background_and_does_not_block_startup(tmp_path: Path, monkeypatch) -> None:
    import threading
    import time

    paths = AppPaths.resolve(data_dir=tmp_path)
    update_config(paths, url="https://demo.supabase.co", anon_key="test-key-123456", auto_sync=True)
    started = threading.Event()
    release = threading.Event()

    class SlowClient:
        def __init__(self, cfg):
            pass

        def fetch_latest(self):
            started.set()
            release.wait(3)
            catalog_data = json.loads(paths.catalog_file.read_text(encoding="utf-8"))
            payload = copy.deepcopy(catalog_data)
            payload["version"] = catalog_data["version"] + 1
            return {"version": payload["version"], "updated_at": "2026-12-17", "payload": payload}

    monkeypatch.setattr(service_module, "SupabaseCatalogClient", SlowClient)
    t0 = time.monotonic()
    svc = HubService(paths=paths)
    elapsed = time.monotonic() - t0
    assert elapsed < 1.0
    assert started.wait(1.0)
    release.set()
    svc.wait_for_auto_sync(3)
    assert svc.catalog.version == expected_version(paths)


def expected_version(paths: AppPaths) -> int:
    return int(json.loads(paths.catalog_file.read_text(encoding="utf-8"))["version"]) + 1


def test_failed_auto_sync_does_not_block_startup(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    update_config(paths, url="https://demo.supabase.co", anon_key="test-key-123456", auto_sync=True)

    class BrokenClient:
        def __init__(self, cfg):
            raise RuntimeError("network down")

    expected = json.loads(paths.catalog_file.read_text(encoding="utf-8"))["version"]
    monkeypatch.setattr(service_module, "SupabaseCatalogClient", BrokenClient)
    svc = HubService(paths=paths)
    svc.wait_for_auto_sync(2)
    assert svc.catalog.version == expected


def test_is_new_date_compare_and_dynamic_reason(
    tmp_path: Path,
    reference_hardware: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service_module, "detect_hardware", lambda: reference_hardware)
    monkeypatch.setattr(
        service_module,
        "disk_usage_for_path",
        lambda path, disks=None: reference_hardware["data_disk"],
    )
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    svc = HubService(paths=AppPaths.resolve(data_dir=tmp_path))
    assert svc._is_new({"release": "2026-12", "badge": None}) is True
    assert svc._is_new({"release": "2025-01", "badge": None}) is False
    assert svc._is_new({"release": "2026-06", "badge": "new"}) is False
    # Malformed legacy release must not raise or be treated as newer.
    assert svc._is_new({"release": "2026", "badge": None}) is False
    assert svc._is_new({"release": "2026", "badge": "new"}) is True

    recs = svc.new_model_recommendations()
    assert recs["cutoff_month"]
    assert recs["count"] >= 1
    assert recs["catalog_stale"] is False
    assert recs["catalog_age_days"] is not None
    for item in recs["items"]:
        assert item["why"]
        assert "2026 下半年" not in item["why"]
        # Local-only entries must never be advertised as downloadable models.
        assert not is_local_only(item["model"])


def test_stale_catalog_flags_freshness_and_suppresses_badge_new(tmp_path: Path) -> None:
    from local_ai_hub.catalog import ModelCatalog

    svc = HubService(paths=AppPaths.resolve(data_dir=tmp_path))
    data = svc.catalog.data
    data["version"] = svc.catalog.version + 1
    data["updated_at"] = "2025-01-01"
    data["changelog"] = [*data.get("changelog", []), "stale test"]
    stale_path = tmp_path / "stale_catalog.json"
    stale_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    svc.catalog = ModelCatalog(stale_path)

    stats = svc.catalog_stats()
    assert stats["stale"] is True
    assert stats["age_days"] > service_module.CATALOG_STALE_AFTER_DAYS
    assert stats["stale_after_days"] == service_module.CATALOG_STALE_AFTER_DAYS

    # Even a model explicitly badged "new" is no longer treated as new once the
    # catalog snapshot is stale; only genuinely recent release dates count.
    assert svc._is_new({"release": "2025-01", "badge": "new"}) is False
    assert svc._is_new({"release": "2099-01", "badge": None}) is True
    recs = svc.new_model_recommendations()
    assert recs["catalog_stale"] is True
    assert recs["catalog_age_days"] > service_module.CATALOG_STALE_AFTER_DAYS
    assert recs["catalog_stale_after_days"] == service_module.CATALOG_STALE_AFTER_DAYS
    assert recs["cutoff_month"] != service_module._cutoff_month(svc.catalog.updated_at)
    assert all("目录标记为 NEW" not in item["why"] for item in recs["items"])


def test_sync_failure_records_last_error_and_logs(tmp_path: Path, monkeypatch, caplog) -> None:
    import logging

    paths = AppPaths.resolve(data_dir=tmp_path)
    update_config(paths, url="https://demo.supabase.co", anon_key="test-key-123456", auto_sync=False)

    class BrokenClient:
        def __init__(self, cfg):
            raise RuntimeError("network down")

    monkeypatch.setattr(service_module, "SupabaseCatalogClient", BrokenClient)
    svc = HubService(paths=paths)
    with caplog.at_level(logging.INFO, logger="local_ai_hub"):
        result = svc.sync_catalog()
    assert result["status"] == "error" and result["updated"] is False
    assert "network down" in (svc.sync_status()["last_error"] or "")
    assert any("catalog sync" in record.getMessage() for record in caplog.records)

    # A non-configured sync clears a previous error instead of keeping stale state.
    paths.settings_file.unlink()
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    result = svc.sync_catalog()
    assert result["status"] == "not_configured"
    assert svc.sync_status()["last_error"] is None


def test_local_overrides_drive_scanner_roots(tmp_path: Path) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    model_root = tmp_path / "models"
    model_root.mkdir()
    paths.local_overrides_file.write_text(
        json.dumps({"model_roots": [str(model_root)], "comfyui_dir": str(tmp_path / "ComfyUI")}),
        encoding="utf-8",
    )
    svc = HubService(paths=paths)
    assert str(model_root) in svc.configured_roots()
    scan = svc.scan_local(roots=[str(model_root)])
    assert scan["roots"][0]["path"] == str(model_root)
    assert scan["count"] == 0
    assert svc.configured_roots()


def test_export_plan_redacts_by_default_and_raw_opt_out(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    monkeypatch.setattr(service_module, "detect_hardware", _sample_hardware)
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    sample_scan = {
        "scanned_at": "2026-12-17T00:00:00+00:00",
        "duration_ms": 1.0,
        "roots": [{"path": "C:\\Users\\alice\\models", "origin": "models"}],
        "count": 1,
        "truncated": False,
        "total_size_gb": 2.5,
        "by_category": {"text": 1},
        "items": [
            {
                "kind": "directory",
                "name": "bundle",
                "path": "C:\\Users\\alice\\models\\bundle",
                "relative": "bundle",
                "size_gb": 2.5,
                "category": "text",
                "runtime": "gguf",
                "folder": None,
                "files": ["C:\\Users\\alice\\models\\bundle\\model.gguf"],
                "root": "C:\\Users\\alice\\models",
            }
        ],
        "errors": ["C:\\Users\\alice\\broken: permission denied"],
    }
    from local_ai_hub.scanner import save_scan_cache

    save_scan_cache(sample_scan, paths.scan_cache_file)
    svc = HubService(paths=paths)
    redacted = svc.export_plan()
    assert redacted["hardware"]["hostname"] is None
    inv = redacted["local_inventory"]
    assert inv["roots"][0]["path"] == "models"
    assert inv["items"][0]["path"] == "bundle"
    assert inv["items"][0]["files"] == ["model.gguf"]
    assert "alice" not in json.dumps(redacted, ensure_ascii=False)
    raw = svc.export_plan(redact=False)
    assert raw["hardware"]["hostname"] == "unit-test"
    assert raw["local_inventory"]["roots"][0]["path"] == "C:\\Users\\alice\\models"
    out = svc.write_plan(tmp_path / "plan.json")
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["hardware"]["hostname"] is None


def test_local_inventory_without_items_skips_large_item_copy(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    monkeypatch.setattr(service_module, "detect_hardware", _sample_hardware)
    svc = HubService(paths=paths)
    summary = svc.local_inventory(include_items=False)
    full = svc.local_inventory(include_items=True)
    assert "items" not in summary
    assert "items" in full


def test_local_inventory_cached_until_cache_invalidated(tmp_path: Path) -> None:
    svc = HubService(paths=AppPaths.resolve(data_dir=tmp_path))
    first = svc.local_inventory()
    key = svc._inventory_cache_key
    second = svc.local_inventory()
    assert svc._inventory_cache_key == key
    assert first == second
    assert first is not second
    # A partial scan is a preview: it must not invalidate or overwrite the full cache.
    svc.scan_local(roots=[str(tmp_path)], persist=False)
    assert svc._inventory_cache_key == key
    assert not svc.paths.scan_cache_file.exists()
    svc._invalidate_derived_caches()
    assert svc._inventory_cache_key is None


def test_partial_scan_does_not_overwrite_full_cache(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    svc = HubService(paths=paths)
    full_scan = {
        "scanned_at": "2026-12-17T00:00:00+00:00",
        "duration_ms": 1.0,
        "roots": [{"path": str(tmp_path), "origin": "custom"}],
        "count": 2,
        "total_size_gb": 12.0,
        "by_category": {"text": 2},
        "items": [
            {"name": "a", "path": str(tmp_path / "a"), "size_gb": 6.0, "category": "text", "files": []},
            {"name": "b", "path": str(tmp_path / "b"), "size_gb": 6.0, "category": "text", "files": []},
        ],
        "errors": [],
    }
    partial_scan = {**full_scan, "count": 0, "total_size_gb": 0.0, "by_category": {}, "items": []}

    def fake_scan(roots=None, overrides=None):
        return partial_scan if roots is not None else full_scan

    monkeypatch.setattr(service_module, "scan_local", fake_scan)
    svc.scan_local()
    before = svc.local_inventory()
    assert before["count"] == 2
    cached_before = paths.scan_cache_file.read_text(encoding="utf-8")

    preview = svc.scan_local(roots=[str(tmp_path)], persist=False)
    assert preview["count"] == 0
    assert svc.local_inventory()["count"] == 2
    assert paths.scan_cache_file.read_text(encoding="utf-8") == cached_before


@pytest.mark.parametrize("bad_root", ["", "   "])
def test_blank_override_roots_ignored(tmp_path: Path, bad_root: str) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    paths.local_overrides_file.write_text(json.dumps({"model_roots": [bad_root]}), encoding="utf-8")
    svc = HubService(paths=paths)
    assert bad_root not in svc.configured_roots()


def test_local_overrides_can_add_custom_local_match_patterns(tmp_path: Path) -> None:
    from local_ai_hub.scanner import save_scan_cache

    paths = AppPaths.resolve(data_dir=tmp_path)
    paths.local_overrides_file.write_text(
        json.dumps({"local_match": {"qwen3.5-4b": ["my-qwen35-q4.gguf"]}}),
        encoding="utf-8",
    )
    scan = {
        "scanned_at": "2026-12-17T00:00:00+00:00",
        "duration_ms": 1.0,
        "roots": [],
        "count": 1,
        "truncated": False,
        "total_size_gb": 2.5,
        "by_category": {"text": 1},
        "items": [
            {
                "kind": "directory",
                "name": "my-qwen35-q4.gguf",
                "path": str(tmp_path / "my-qwen35-q4.gguf"),
                "size_gb": 2.5,
                "category": "text",
                "runtime": "gguf",
                "folder": None,
                "files": [str(tmp_path / "my-qwen35-q4.gguf")],
            }
        ],
        "errors": [],
    }
    save_scan_cache(scan, paths.scan_cache_file)
    svc = HubService(paths=paths)
    inv = svc.local_inventory()
    assert any(m["model_id"] == "qwen3.5-4b" for m in inv["installed_models"])
    assert svc.installed_map()["qwen3.5-4b"]["installed"] is True


def test_tiers_cache_returns_deep_copies_and_invalidates(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    monkeypatch.setattr(service_module, "detect_hardware", _sample_hardware)
    svc = HubService(paths=paths)
    first = svc.tiers()
    assert len(first["tiers"]) == 4
    first["tiers"].clear()
    second = svc.tiers()
    assert len(second["tiers"]) == 4
    assert svc._tiers_cache_key is not None

    one = svc.tier("extreme")
    one["categories"].clear()
    again = svc.tier("extreme")
    assert again["categories"]
    assert svc._tier_cache["extreme"][0] == svc._tiers_cache_key

    svc._invalidate_derived_caches()
    assert svc._tiers_cache is None
    assert svc._tier_cache == {}


def test_configured_nonexistent_root_drives_model_disk_and_basis(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    root = tmp_path / "not-created-yet" / "models"
    paths.local_overrides_file.write_text(json.dumps({"model_roots": [str(root)]}), encoding="utf-8")
    disk = {"mount": "D:\\", "total_gb": 200.0, "free_gb": 21.9}
    seen: list[str] = []

    def fake_usage(path, disks=None):
        seen.append(str(path))
        return disk

    monkeypatch.setattr(service_module, "disk_usage_for_path", fake_usage)
    svc = HubService(paths=paths)
    snap = svc._attach_model_disk({"disks": [disk], "data_disk": disk})
    assert snap["model_disk"] == disk
    assert snap["model_disk_source"] == "configured_root"
    assert snap["model_disk_root"] == str(root)
    assert "判定基于 D:" in snap["model_disk_note"]
    assert seen and seen[0] == str(root)


def test_model_disk_falls_back_to_home_then_largest_free_with_note(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    svc = HubService(paths=paths)
    home_disk = {"mount": "C:\\", "total_gb": 256.0, "free_gb": 41.0}
    data_disk = {"mount": "F:\\", "total_gb": 500.0, "free_gb": 242.0}
    monkeypatch.setattr(service_module, "disk_usage_for_path", lambda path, disks=None: home_disk)
    snap = svc._attach_model_disk({"disks": [home_disk, data_disk], "data_disk": data_disk})
    assert snap["model_disk"] == home_disk
    assert snap["model_disk_source"] == "home"
    assert "未配置模型目录，暂用用户目录所在盘" in snap["model_disk_note"]

    monkeypatch.setattr(service_module, "disk_usage_for_path", lambda path, disks=None: None)
    fallback = svc._attach_model_disk({"disks": [home_disk, data_disk], "data_disk": data_disk})
    assert fallback["model_disk"] == data_disk
    assert fallback["model_disk_source"] == "largest_free_fallback"
    assert "未配置模型目录，暂用最大空闲盘" in fallback["model_disk_note"]


def test_hardware_probe_is_single_flight_under_concurrency(tmp_path: Path, monkeypatch) -> None:
    import threading
    import time

    paths = AppPaths.resolve(data_dir=tmp_path)
    svc = HubService(paths=paths)
    calls = {"detect": 0}
    lock = threading.Lock()

    def slow_detect() -> dict:
        with lock:
            calls["detect"] += 1
        time.sleep(0.08)
        return _sample_hardware()

    monkeypatch.setattr(service_module, "detect_hardware", slow_detect)
    results: list[dict] = []
    barrier = threading.Barrier(4)

    def worker() -> None:
        barrier.wait()
        results.append(svc.hardware())

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 4
    assert calls["detect"] == 1


def test_model_card_uses_best_fit_across_all_tier_tags(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    monkeypatch.setattr(service_module, "detect_hardware", _sample_hardware)
    monkeypatch.setattr(service_module, "disk_usage_for_path", lambda path, disks=None: _sample_hardware()["data_disk"])
    svc = HubService(paths=paths)
    view = svc.get_model("qwen-image-edit-2511-local")
    assert view is not None
    assert set(view["fit_by_tier"]) == set(view["tier_tags"])
    assert "fit_by_tier" not in view["fit"]
    assert view["fit"]["evaluated_in_tier"] in {"hard", "extreme"}
    assert view["fit"]["usable"] is True
    assert view["fit_by_tier"]["extreme"]["usable"] is True
    assert view["fit_by_tier"]["extreme"]["usable"] is True


def test_remote_cache_startup_restore_does_not_rewrite_file(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    base = HubService(paths=paths)
    snapshot = {
        "version": base.catalog.version + 1,
        "updated_at": "2026-12-17",
        "payload": copy.deepcopy(base.catalog.data),
        "source": "https://demo.supabase.co/rest/v1/model_catalog",
    }
    snapshot["payload"]["version"] = snapshot["version"]
    from local_ai_hub.supabase_sync import save_remote_cache

    save_remote_cache(paths, snapshot)
    before = paths.remote_catalog_file.stat().st_mtime_ns

    def forbidden(*args, **kwargs):
        raise AssertionError("startup restore must not rewrite remote_catalog.json")

    monkeypatch.setattr(service_module, "apply_snapshot", service_module.apply_snapshot)
    import local_ai_hub.supabase_sync as sync_module

    monkeypatch.setattr(sync_module, "save_remote_cache", forbidden)
    svc = HubService(paths=paths)
    assert svc.catalog.version == snapshot["version"]
    assert paths.remote_catalog_file.stat().st_mtime_ns == before


def _remote_cache_snapshot(
    base: HubService, version: int, *, desc: str | None = None, digest: str | None = None
) -> dict:
    payload = copy.deepcopy(base.catalog.data)
    payload["version"] = version
    if desc is not None:
        payload["models"][0]["description"] = desc
    snapshot = {
        "version": version,
        "updated_at": "2026-12-17",
        "payload": payload,
        "source": "https://demo.supabase.co/rest/v1/model_catalog",
        "source_type": "supabase",
    }
    if digest != "omit":
        from local_ai_hub.supabase_sync import content_digest

        snapshot["digest"] = digest if digest is not None else content_digest(payload)
    return snapshot


def test_remote_cache_same_version_different_digest_wins_without_rewriting(tmp_path: Path, monkeypatch) -> None:
    from local_ai_hub.supabase_sync import content_digest, load_remote_cache, save_remote_cache

    paths = AppPaths.resolve(data_dir=tmp_path)
    base = HubService(paths=paths, auto_scan=False, background_sync=False)
    model_id = base.catalog.models()[0]["id"]
    version = base.catalog.version
    snapshot = _remote_cache_snapshot(base, version, desc="RESTORED-SAME-VERSION")
    assert snapshot["digest"] == content_digest(snapshot["payload"])
    save_remote_cache(paths, snapshot)
    before_bytes = paths.remote_catalog_file.read_bytes()
    before_mtime = paths.remote_catalog_file.stat().st_mtime_ns

    def forbidden(*args, **kwargs):
        raise AssertionError("startup restore must not rewrite remote_catalog.json")

    import local_ai_hub.supabase_sync as sync_module

    monkeypatch.setattr(sync_module, "save_remote_cache", forbidden)
    svc = HubService(paths=paths, auto_scan=False, background_sync=False)
    assert svc.catalog.version == version
    assert svc.catalog.get(model_id)["description"] == "RESTORED-SAME-VERSION"
    status = svc.sync_status()
    assert status["catalog_source"] == "remote"
    assert status["catalog_source_type"] == "supabase"
    assert paths.remote_catalog_file.read_bytes() == before_bytes
    assert paths.remote_catalog_file.stat().st_mtime_ns == before_mtime
    assert load_remote_cache(paths)["digest"] == snapshot["digest"]


def test_remote_cache_same_version_same_digest_does_not_override_builtin(tmp_path: Path) -> None:
    from local_ai_hub.supabase_sync import load_remote_cache, save_remote_cache

    paths = AppPaths.resolve(data_dir=tmp_path)
    base = HubService(paths=paths, auto_scan=False, background_sync=False)
    model_id = base.catalog.models()[0]["id"]
    builtin_desc = base.catalog.get(model_id)["description"]
    version = base.catalog.version
    snapshot = _remote_cache_snapshot(base, version)
    save_remote_cache(paths, snapshot)
    before = paths.remote_catalog_file.read_bytes()
    assert load_remote_cache(paths) is not None

    svc = HubService(paths=paths, auto_scan=False, background_sync=False)
    assert svc.catalog.version == version
    assert svc.catalog.get(model_id)["description"] == builtin_desc
    status = svc.sync_status()
    assert status["catalog_source"] == "builtin"
    assert status["catalog_source_type"] == "builtin"
    assert paths.remote_catalog_file.read_bytes() == before


def test_remote_cache_older_version_never_overrides_builtin(tmp_path: Path) -> None:
    from local_ai_hub.supabase_sync import load_remote_cache, save_remote_cache

    paths = AppPaths.resolve(data_dir=tmp_path)
    base = HubService(paths=paths, auto_scan=False, background_sync=False)
    model_id = base.catalog.models()[0]["id"]
    builtin_desc = base.catalog.get(model_id)["description"]
    version = base.catalog.version
    snapshot = _remote_cache_snapshot(base, version - 1, desc="OLDER-REMOTE")
    save_remote_cache(paths, snapshot)
    before = paths.remote_catalog_file.read_bytes()
    assert load_remote_cache(paths) is not None

    svc = HubService(paths=paths, auto_scan=False, background_sync=False)
    assert svc.catalog.version == version
    assert svc.catalog.get(model_id)["description"] == builtin_desc
    assert svc.sync_status()["catalog_source"] == "builtin"
    assert svc.sync_status()["catalog_source_type"] == "builtin"
    assert paths.remote_catalog_file.read_bytes() == before


def test_remote_cache_invalid_or_digest_mismatch_is_ignored(tmp_path: Path, caplog) -> None:
    from local_ai_hub.supabase_sync import load_remote_cache, save_remote_cache

    # 1) envelope.digest disagrees with payload -> rejected.
    paths = AppPaths.resolve(data_dir=tmp_path / "digest")
    base = HubService(paths=paths, auto_scan=False, background_sync=False)
    tampered = _remote_cache_snapshot(base, base.catalog.version + 1, desc="TAMPERED", digest="0" * 64)
    save_remote_cache(paths, tampered)
    with caplog.at_level("WARNING"):
        assert load_remote_cache(paths) is None
    svc = HubService(paths=paths, auto_scan=False, background_sync=False)
    assert svc.catalog.version == base.catalog.version
    assert svc.sync_status()["catalog_source_type"] == "builtin"
    assert any("digest mismatch" in record.message for record in caplog.records)

    # 2) payload fails validate_catalog -> rejected.
    paths_bad = AppPaths.resolve(data_dir=tmp_path / "invalid")
    bad = _remote_cache_snapshot(base, base.catalog.version + 1)
    del bad["payload"]["models"][0]["license"]
    from local_ai_hub.supabase_sync import content_digest

    bad["digest"] = content_digest(bad["payload"])
    save_remote_cache(paths_bad, bad)
    assert load_remote_cache(paths_bad) is None
    svc_bad = HubService(paths=paths_bad, auto_scan=False, background_sync=False)
    assert svc_bad.catalog.version == base.catalog.version
    assert svc_bad.sync_status()["catalog_source_type"] == "builtin"

    # 3) legacy cache without envelope.digest stays compatible and applies.
    paths_legacy = AppPaths.resolve(data_dir=tmp_path / "legacy")
    legacy = _remote_cache_snapshot(base, base.catalog.version + 1, desc="LEGACY-CACHE", digest="omit")
    assert "digest" not in legacy
    save_remote_cache(paths_legacy, legacy)
    assert load_remote_cache(paths_legacy) is not None
    svc_legacy = HubService(paths=paths_legacy, auto_scan=False, background_sync=False)
    assert svc_legacy.catalog.version == base.catalog.version + 1
    assert svc_legacy.sync_status()["catalog_source_type"] == "supabase"


def test_export_redacts_unc_paths_and_disk_mounts() -> None:
    assert service_module._redact_paths_in_text(r"\\nas\share\models\x.gguf") == "x.gguf"
    assert service_module._redact_paths_in_text(r"load \\nas\share\models\x.gguf now") == "load x.gguf now"
    redacted = service_module._redact_value(
        {
            "disk_mount": r"\\nas\share",
            "model_disk": {"mount": r"\\nas\share", "free_gb": 10.0},
            "path": r"\\nas\share\models\x.gguf",
        }
    )
    assert redacted["disk_mount"] == "share"
    assert redacted["model_disk"]["mount"] == "share"
    assert redacted["path"] == "x.gguf"
    assert "nas" not in json.dumps(redacted, ensure_ascii=False)


def test_export_redacts_arbitrary_posix_mounts_and_engine_dirs() -> None:
    redacted = service_module._redact_value(
        {
            "llama_cpp_dir": "/ssd2/tools/llama.cpp",
            "comfyui_roots": ["/ssd2/ComfyUI", "/usr/local/ComfyUI"],
            "tools_root": "/srv/custom-tools",
            "model_roots": ["/mnt/custom/mount/models"],
        }
    )
    assert redacted["llama_cpp_dir"] == "llama.cpp"
    assert redacted["comfyui_roots"] == ["ComfyUI", "ComfyUI"]
    assert redacted["tools_root"] == "custom-tools"
    assert redacted["model_roots"] == ["models"]
    assert "ssd2" not in json.dumps(redacted) and "usr" not in json.dumps(redacted)

    text = service_module._redact_paths_in_text(
        "cd /ssd2/ComfyUI && /usr/local/bin/llama-server --model /mnt/custom/models/x.gguf; "
        "source https://huggingface.co/org/repo"
    )
    assert "ssd2" not in text and "/usr/local" not in text and "custom" not in text
    assert "cd ComfyUI" in text and "llama-server" in text and "x.gguf" in text
    assert "https://huggingface.co/org/repo" in text
    assert service_module._redact_paths_in_text("ratio 3/4 and path /ssd2/ComfyUI") == "ratio 3/4 and path ComfyUI"


def test_export_redacts_spaced_quoted_and_chinese_paths() -> None:
    redacted = service_module._redact_value({"note": r"判定基于 C:\（模型根目录 D:\My Models\qwen）"})
    assert redacted["note"] == "判定基于 C:（模型根目录 qwen）"
    assert "Models" not in json.dumps(redacted, ensure_ascii=False)

    # Quoted launch commands with spaces in the username/install path must not
    # leave directory suffixes behind.
    launch = service_module._redact_value(
        {
            "launch": [
                'llama-server --model "C:\\Users\\Alice Smith\\models\\qwen.gguf" --flag',
                r"llama-server --model 'D:\模型 目录\qwen-7b.gguf'",
            ]
        }
    )
    assert launch["launch"][0] == 'llama-server --model "qwen.gguf" --flag'
    assert launch["launch"][1] == "llama-server --model 'qwen-7b.gguf'"
    assert "Alice Smith" not in json.dumps(launch, ensure_ascii=False)
    assert "模型 目录" not in json.dumps(launch, ensure_ascii=False)

    # Known configured roots with spaces/CJK are prefix-redacted in free text.
    known = service_module._redact_value(
        {
            "model_roots": [r"D:\My Models\qwen", r"D:\模型 目录\qwen-7b"],
            "note": r"目录是 D:\My Models\qwen，另一个是 D:\模型 目录\qwen-7b。",
        }
    )
    assert known["note"] == "目录是 qwen，另一个是 qwen-7b。"
    assert "My Models" not in json.dumps(known, ensure_ascii=False)
    assert "模型 目录" not in json.dumps(known, ensure_ascii=False)

    # A bare drive mount must never be collected as a prefix: replacing "C:\"
    # early used to corrupt every absolute path on C: into "C:Users\...".
    mixed = service_module._redact_value(
        {
            "mount": r"C:\\",
            "root": r"C:\Users\alice\models",
            "errors": [r"C:\Users\alice\broken: permission denied"],
        }
    )
    assert mixed["errors"] == ["broken: permission denied"]
    assert "alice" not in json.dumps(mixed, ensure_ascii=False)


def test_dashboard_uses_compact_inventory(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    monkeypatch.setattr(service_module, "detect_hardware", _sample_hardware)
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    svc = HubService(paths=paths)
    calls: list[bool] = []
    original = svc.local_inventory

    def spy(include_items: bool = True):
        calls.append(include_items)
        return original(include_items=include_items)

    monkeypatch.setattr(svc, "local_inventory", spy)
    body = svc.dashboard()
    assert calls and all(flag is False for flag in calls)
    assert "items" not in body["local_scan"]


def test_live_hardware_caches_and_overlays_cached_snapshot(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    monkeypatch.setattr(service_module, "detect_hardware", _sample_hardware)
    svc = HubService(paths=paths)
    svc.hardware()
    svc._hardware_cache["gpus"][0]["index"] = 0  # type: ignore[index]
    revision = svc._hardware_revision
    probe_calls: list[int] = []
    live_payload = {
        "captured_at": "2026-12-19T08:00:00+00:00",
        "memory": {"total_gb": 16.0, "available_gb": 3.25, "used_percent": 79.7},
        "cpu_usage_percent": 33.3,
        "gpu": {
            "index": 0,
            "name": "NVIDIA GeForce RTX 5060 Laptop GPU",
            "vendor": "nvidia",
            "vram_total_gb": 8.0,
            "vram_free_gb": 2.5,
            "vram_used_gb": 5.5,
            "vram_utilization_percent": 68.8,
            "utilization_percent": 47.0,
            "temperature_c": 66.0,
        },
        "gpus": [
            {
                "index": 0,
                "name": "NVIDIA GeForce RTX 5060 Laptop GPU",
                "vendor": "nvidia",
                "vram_total_gb": 8.0,
                "vram_free_gb": 2.5,
                "vram_used_gb": 5.5,
                "vram_utilization_percent": 68.8,
                "utilization_percent": 47.0,
                "temperature_c": 66.0,
            }
        ],
    }

    def fake_live() -> dict:
        probe_calls.append(1)
        return copy.deepcopy(live_payload)

    monkeypatch.setattr(service_module, "sample_live_metrics", fake_live)
    first = svc.live_hardware()
    second = svc.live_hardware()
    assert len(probe_calls) == 1
    assert second == first
    refreshed = svc.live_hardware(refresh=True)
    assert len(probe_calls) == 2
    assert refreshed["captured_at"] == "2026-12-19T08:00:00+00:00"

    cached = svc.hardware()
    assert cached["memory"]["available_gb"] == 3.25
    assert cached["memory"]["used_percent"] == 79.7
    assert cached["accelerator"]["vram_free_gb"] == 2.5
    assert cached["accelerator"]["vram_utilization_percent"] == 68.8
    assert cached["gpus"][0]["vram_free_gb"] == 2.5
    assert cached["gpus"][0]["temperature_c"] == 66.0
    assert cached["cpu"]["usage_percent"] == 33.3
    assert cached["live_captured_at"] == "2026-12-19T08:00:00+00:00"
    assert svc._hardware_revision == revision


def test_dashboard_refresh_forces_a_new_hardware_probe(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    calls: list[int] = []

    def fake_detect_hardware() -> dict:
        calls.append(1)
        return _sample_hardware()

    monkeypatch.setattr(service_module, "detect_hardware", fake_detect_hardware)
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    svc = HubService(paths=paths)
    svc.dashboard()
    svc.dashboard()
    assert len(calls) == 1
    svc.dashboard(refresh=True)
    assert len(calls) == 2


def test_update_roots_config_hot_reloads_and_rescans(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    monkeypatch.setattr(service_module, "detect_hardware", _sample_hardware)
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    scans: list[tuple] = []

    def fake_scan(roots=None, overrides=None):
        scans.append((roots, overrides))
        return {
            "scanned_at": "2026-12-17T00:00:00+00:00",
            "duration_ms": 1.0,
            "roots": [{"path": str(tmp_path / "models"), "origin": "override"}],
            "count": 0,
            "truncated": False,
            "total_size_gb": 0.0,
            "by_category": {},
            "items": [],
            "errors": [],
        }

    monkeypatch.setattr(service_module, "scan_local", fake_scan)
    svc = HubService(paths=paths)
    assert svc.local_inventory()["count"] == 0
    # Prime derived caches to verify a roots update invalidates them.
    svc._installed_cache = {"sentinel": {"installed": True}}
    svc._tiers_cache = {"sentinel": True}

    root_dir = tmp_path / "models"
    root_dir.mkdir()
    comfy_dir = tmp_path / "ComfyUI"
    comfy_dir.mkdir()
    tools_dir = tmp_path / "tools"
    tools_dir.mkdir()
    result = svc.update_roots_config(
        model_roots=[str(root_dir), str(root_dir), "  "],
        comfyui_dir=str(comfy_dir),
        llama_cpp_dir="",
        tools_root=str(tools_dir),
    )
    saved_root = str(root_dir.resolve())
    assert result["model_roots"] == [saved_root]
    assert saved_root in result["effective_roots"]
    assert str(comfy_dir.resolve()) in result["effective_roots"]
    assert result["comfyui_dir"] == str(comfy_dir.resolve())
    assert result["llama_cpp_dir"] == ""
    assert result["scan"]["count"] == 0
    assert scans
    overrides = json.loads(paths.local_overrides_file.read_text(encoding="utf-8"))
    assert overrides["model_roots"] == [saved_root]
    assert overrides["comfyui_dir"] == str(comfy_dir.resolve())
    assert "llama_cpp_dir" not in overrides
    assert overrides["tools_root"] == str(tools_dir.resolve())
    assert saved_root in svc.configured_roots()
    assert str(comfy_dir.resolve()) in svc.configured_roots()
    assert svc._installed_cache == {}
    assert svc._tiers_cache is None

    file_path = tmp_path / "not-a-dir.txt"
    file_path.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="不是目录"):
        svc.update_roots_config(model_roots=[str(file_path)])
    # Failed validation must leave persisted config untouched.
    assert json.loads(paths.local_overrides_file.read_text(encoding="utf-8"))["model_roots"] == [saved_root]

    # Nonexistent dirs are rejected before any write.
    with pytest.raises(ValueError, match="不存在"):
        svc.update_roots_config(model_roots=[str(tmp_path / "missing")])
    # Saving without rescan persists config but does not scan.
    scans.clear()
    saved_only = svc.update_roots_config(model_roots=[str(root_dir)], rescan=False)
    assert "scan" not in saved_only and scans == []


def test_launch_context_resolves_first_configured_model_root(tmp_path: Path) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    root = tmp_path / "models"
    root.mkdir()
    paths.local_overrides_file.write_text(json.dumps({"model_roots": [str(root)]}), encoding="utf-8")
    svc = HubService(paths=paths)
    ctx = svc._launch_context()
    assert ctx["model_root"] == str(root)
    model = svc.catalog.require("qwen3.8-27b")
    view = svc.model_view(model)
    joined = "\n".join(view["launch"])
    target = root / "qwen3.8-27b"
    assert f'--local-dir "{target}"' in joined
    assert f'--model "{target / "UD-IQ3_S.gguf"}"' in joined


def test_auto_scan_runs_in_background_and_does_not_block_startup(tmp_path: Path, monkeypatch) -> None:
    import threading
    import time

    started = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def slow_scan(self):
        calls.append("scan")
        started.set()
        release.wait(3)
        return {"scanned_at": "2026-12-18T00:00:00+00:00", "items": []}

    monkeypatch.setattr(HubService, "scan_local", slow_scan)
    t0 = time.monotonic()
    svc = HubService(paths=AppPaths.resolve(data_dir=tmp_path), auto_scan=True)
    elapsed = time.monotonic() - t0
    assert elapsed < 1.0
    assert started.wait(1.0)
    release.set()
    svc.wait_for_auto_scan(3)
    assert calls == ["scan"]

    # Without auto_scan and without a cache no background scan is started.
    monkeypatch.setattr(HubService, "scan_local", lambda self: calls.append("unexpected"))
    HubService(paths=AppPaths.resolve(data_dir=tmp_path / "disabled"), auto_scan=False)
    assert calls == ["scan"]


def test_launch_context_python_prefers_env_then_override(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    svc = HubService(paths=paths)
    monkeypatch.setattr(svc, "environment", lambda: {"tools": []})
    monkeypatch.setenv("LAH_PYTHON", "/custom/env-python")
    assert svc._launch_context()["python"] == "/custom/env-python"
    monkeypatch.delenv("LAH_PYTHON")
    import sys

    assert svc._launch_context()["python"] == sys.executable
    svc.overrides["python_exe"] = "/custom/override-python"
    assert svc._launch_context()["python"] == "/custom/override-python"


def test_family_dedupe_suppresses_paired_download_recommendations(
    tmp_path: Path,
    reference_hardware: dict,
    fake_installed_map: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service_module, "detect_hardware", lambda: reference_hardware)
    monkeypatch.setattr(
        service_module,
        "disk_usage_for_path",
        lambda path, disks=None: reference_hardware["data_disk"],
    )
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    paths = AppPaths.resolve(data_dir=tmp_path)
    svc = HubService(paths=paths)
    installed = {key: fake_installed_map[key] for key in ("qwen4-35b-a3b-local", "trellis-2-int8-local")}
    monkeypatch.setattr(svc, "installed_map", lambda: installed)
    recs = svc.new_model_recommendations()
    rec_ids = [item["model"]["id"] for item in recs["items"]]
    assert "qwen4-35b-a3b" not in rec_ids
    assert "trellis-2" not in rec_ids
    assert recs["count"] >= 1
    view = svc.model_view(svc.catalog.require("qwen4-35b-a3b"))
    assert view["family"] == "qwen4-35b-a3b"
    assert view["family_installed"] is True
    assert svc.model_view(svc.catalog.require("qwen4-35b-a3b-local"))["installed"] is True

    # Inventory dedupes synthetic duplicate installed entries by family.
    scan = {
        "scanned_at": "2026-12-17T00:00:00+00:00",
        "duration_ms": 1.0,
        "roots": [],
        "count": 2,
        "truncated": False,
        "total_size_gb": 2.0,
        "by_category": {"text": 2},
        "items": [
            {"name": "a", "path": "a.gguf", "size_gb": 1.0, "category": "text", "kind": "file", "files": []},
            {"name": "b", "path": "b.gguf", "size_gb": 1.0, "category": "text", "kind": "file", "files": []},
        ],
        "errors": [],
    }
    matched = {
        "installed": {
            "qwen4-35b-a3b": {"installed": True, "model_id": "qwen4-35b-a3b", "local_size_gb": 1.0, "paths": ["a"]},
            "qwen4-35b-a3b-local": {
                "installed": True,
                "model_id": "qwen4-35b-a3b-local",
                "local_size_gb": 1.0,
                "paths": ["b"],
            },
        },
        "unmatched": [],
    }
    inventory = svc._inventory_from_scan(scan, matched)
    assert len(inventory["installed_models"]) == 1
    assert inventory["installed_families"] == ["qwen4-35b-a3b"]


def test_new_cutoff_is_inclusive_six_month_window() -> None:
    assert service_module._cutoff_month("2026-12-17T00:00:00+00:00", 6) == "2026-07"
    assert service_module._cutoff_month("2026-02-01T00:00:00+00:00", 6) == "2025-09"


def test_sensitive_query_filter_masks_tokens_and_attaches_to_uvicorn() -> None:
    import logging

    from local_ai_hub.config import SensitiveQueryFilter, configure_logging

    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1", "GET", "/api/v1/dashboard?token=secret123&view=tiers", "1.1", 200),
        None,
    )
    assert SensitiveQueryFilter().filter(record) is True
    message = record.getMessage()
    assert "secret123" not in message
    assert "token=***" in message
    assert "view=tiers" in message

    configure_logging("INFO")
    configure_logging("INFO")
    filters = [f for f in logging.getLogger("uvicorn.access").filters if isinstance(f, SensitiveQueryFilter)]
    assert len(filters) == 1


def test_overlapping_scan_and_sync_raise_operation_busy(tmp_path: Path) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    svc = HubService(paths=paths)
    svc._active_ops.add("scan")
    with pytest.raises(service_module.OperationBusyError):
        svc.scan_local(roots=None, persist=False)
    svc._active_ops.discard("scan")
    svc._active_ops.add("sync")
    with pytest.raises(service_module.OperationBusyError):
        svc.sync_catalog()


def test_roots_update_busy_fails_before_persisting_and_non_rescan_still_saves(tmp_path: Path, monkeypatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    monkeypatch.setattr(service_module, "scan_local", lambda roots=None, overrides=None: {"roots": [], "items": []})
    svc = HubService(paths=paths)
    root_dir = tmp_path / "models"
    root_dir.mkdir()
    with svc._ops_lock:
        svc._active_ops.add("scan")
    try:
        with pytest.raises(service_module.OperationBusyError):
            svc.update_roots_config(model_roots=[str(root_dir)], rescan=True)
        assert not paths.local_overrides_file.exists()
        # Saving without rescan does not need the scan slot.
        saved = svc.update_roots_config(model_roots=[str(root_dir)], rescan=False)
        assert saved["model_roots"] == [str(root_dir.resolve())]
    finally:
        with svc._ops_lock:
            svc._active_ops.discard("scan")
    rescanned = svc.update_roots_config(model_roots=[str(root_dir)], rescan=True)
    assert rescanned["scan"]["count"] == 0


def test_corrupt_overrides_is_reported_and_refuses_overwrite(tmp_path: Path) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path)
    original = '{"local_match": {"qwen3.5-4b": ["mine.gguf"]},'
    paths.local_overrides_file.write_text(original, encoding="utf-8")
    svc = HubService(paths=paths)
    assert svc.roots_status()["config_error"]
    assert svc.overrides == {}
    with pytest.raises(ValueError, match="local_overrides.json"):
        svc.update_roots_config(comfyui_dir="", rescan=False)
    assert paths.local_overrides_file.read_text(encoding="utf-8") == original
    paths.local_overrides_file.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON 对象"):
        svc.update_roots_config(comfyui_dir="", rescan=False)
    assert paths.local_overrides_file.read_text(encoding="utf-8") == "[1, 2]"


def _remote_snapshot(svc: HubService, version: int) -> dict:
    payload = copy.deepcopy(svc.catalog.data)
    payload["version"] = version
    return {
        "version": version,
        "updated_at": "2026-12-18",
        "payload": payload,
        "source": "https://demo.supabase.co/rest/v1/model_catalog",
    }


def test_sync_status_caches_remote_cache_by_mtime(tmp_path: Path, monkeypatch) -> None:
    from local_ai_hub.supabase_sync import save_remote_cache

    paths = AppPaths.resolve(data_dir=tmp_path)
    svc = HubService(paths=paths)
    base_version = svc.catalog.version
    calls: list[Path] = []
    original = service_module.load_remote_cache

    def counting_loader(p):
        calls.append(paths.remote_catalog_file)
        return original(p)

    monkeypatch.setattr(service_module, "load_remote_cache", counting_loader)
    save_remote_cache(paths, _remote_snapshot(svc, base_version + 1))
    first = svc.sync_status()
    second = svc.sync_status()
    assert len(calls) == 1
    assert first["last_sync"]["version"] == base_version + 1
    assert second["last_sync"]["version"] == base_version + 1
    assert first["catalog_source"] == "builtin"  # file created after startup; catalog not applied yet

    save_remote_cache(paths, _remote_snapshot(svc, base_version + 2))
    third = svc.sync_status()
    assert len(calls) == 2
    assert third["last_sync"]["version"] == base_version + 2


def test_reset_remote_catalog_restores_builtin_and_reports_source(tmp_path: Path) -> None:
    from local_ai_hub.supabase_sync import save_remote_cache

    paths = AppPaths.resolve(data_dir=tmp_path)
    builtin = HubService(paths=paths)
    builtin_version = builtin.catalog.version
    snapshot = _remote_snapshot(builtin, builtin_version + 5)
    save_remote_cache(paths, snapshot)

    svc = HubService(paths=paths)
    assert svc.catalog.version == builtin_version + 5
    before = svc.sync_status()
    assert before["catalog_source"] == "remote"
    assert before["cache_present"] is True
    assert before["local_catalog_version"] == builtin_version + 5

    with svc._ops_lock:
        svc._active_ops.add("sync")
    try:
        with pytest.raises(service_module.OperationBusyError):
            svc.reset_remote_catalog()
    finally:
        with svc._ops_lock:
            svc._active_ops.discard("sync")
    assert paths.remote_catalog_file.exists()

    result = svc.reset_remote_catalog()
    assert result["status"] == "reset"
    assert result["cache_removed"] is True
    assert result["catalog_source"] == "builtin"
    assert result["local_version"] == builtin_version
    assert not paths.remote_catalog_file.exists()
    after = svc.sync_status()
    assert after["catalog_source"] == "builtin"
    assert after["cache_present"] is False
    assert after["local_catalog_version"] == builtin_version
    again = svc.reset_remote_catalog()
    assert again["cache_removed"] is False


def test_non_utf8_local_overrides_and_remote_cache_do_not_crash_startup(tmp_path: Path, caplog) -> None:
    from local_ai_hub.config import LocalOverridesError, read_local_overrides
    from local_ai_hub.supabase_sync import load_remote_cache

    paths = AppPaths.resolve(data_dir=tmp_path)
    paths.local_overrides_file.write_bytes(b"\xff\xfe")
    paths.remote_catalog_file.write_bytes(b"\xff\xfe")
    assert read_local_overrides(paths) == {}
    with pytest.raises(LocalOverridesError, match="local_overrides.json"):
        read_local_overrides(paths, strict=True)
    with caplog.at_level("WARNING", logger="local_ai_hub.supabase_sync"):
        assert load_remote_cache(paths) is None
    assert any("remote_catalog.json unreadable" in record.message for record in caplog.records)

    svc = HubService(paths=paths)
    assert svc.roots_status()["config_error"]
    assert svc.catalog.version >= 1
    assert svc.sync_status()["catalog_source"] == "builtin"
    with pytest.raises(LocalOverridesError):
        svc.update_roots_config(model_roots=[str(tmp_path)], rescan=False)
    assert paths.local_overrides_file.read_bytes() == b"\xff\xfe"


def test_round13_redact_paths_in_free_text_handles_cjk_commas_and_spaces() -> None:
    redact = service_module._redact_paths_in_text
    # Path tight against CJK prose (no space after 位于) must still be redacted.
    assert redact("模型位于D:/Users/alice/models/bundle，大小 2GB") == "模型位于bundle，大小 2GB"
    # Commas inside an unquoted path must not leave a trailing path fragment.
    assert redact("路径 D:\\Users\\alice\\a,b\\c.gguf 可用") == "路径 c.gguf 可用"
    # Spaces and ASCII parentheses inside unquoted paths must not truncate them.
    assert redact("路径 D:/Users/alice/My Models (v2)/final model.gguf 可用") == "路径 final model.gguf 可用"
    # Known prefixes work even when surrounded directly by CJK prose.
    assert redact("位于D:\\Users\\alice\\models中", ("D:\\Users\\alice\\models",)) == "位于models中"
    # URLs and ratios remain untouched.
    assert redact("见 https://host/org/repo 与 3/4 比例") == "见 https://host/org/repo 与 3/4 比例"


def test_round13_tiers_cache_stays_hot_after_first_environment_probe(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(service_module, "detect_hardware", _sample_hardware)
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    calls: list[bool] = []
    original = service_module.build_all_tiers

    def counting_build(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(service_module, "build_all_tiers", counting_build)
    svc = HubService(paths=AppPaths.resolve(data_dir=tmp_path), auto_scan=False)
    svc.tiers()
    token = svc._tiers_cache_key
    svc.tiers()
    assert len(calls) == 1
    assert svc._tiers_cache_key == token


def test_round14_redaction_preserves_slash_prose_and_masks_user_home(tiers_data: dict) -> None:
    redact = service_module._redact_paths_in_text
    assert redact("四档位（轻松 / 中等 / 吃力 / 榨干）") == "四档位（轻松 / 中等 / 吃力 / 榨干）"
    assert redact("四档位（轻松/中等/吃力/榨干）") == "四档位（轻松/中等/吃力/榨干）"
    assert redact("图像 / 视频 / 3D") == "图像 / 视频 / 3D"
    assert redact("图像/视频/3D") == "图像/视频/3D"

    tiers = tiers_data
    prose: list[str] = []

    def collect(value: object) -> None:
        if isinstance(value, dict):
            for nested in value.values():
                collect(nested)
        elif isinstance(value, list):
            for nested in value:
                collect(nested)
        elif isinstance(value, str) and "/" in value:
            prose.append(value)

    collect(tiers)
    assert prose
    for text in prose:
        assert redact(text) == text, text

    redacted = service_module._redact_value(
        {
            "model_disk_root": r"C:\Users\demo",
            "model_disk_note": r"判定基于 C:\（模型根目录 C:\Users\demo）",
            "note": r"模型 C:/Users/demo/Models/qwen.gguf",
            "home_note": "home is /home/alice",
        }
    )
    assert redacted["model_disk_root"] == "<用户目录>"
    assert "demo" not in json.dumps(redacted, ensure_ascii=False)
    assert "alice" not in json.dumps(redacted, ensure_ascii=False)
    assert redacted["note"] == "模型 qwen.gguf"
    assert redacted["home_note"] == "home is <用户目录>"
