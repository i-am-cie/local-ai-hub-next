"""Offline Supabase sync demo: apply a snapshot upgrade and reject a stale one.

No network is touched: the "remote snapshot" is a hand-built dict mirroring
what ``SupabaseCatalogClient.fetch_latest`` would return. This exercises the
same ``apply_snapshot`` code path used by the API and CLI.

Scenarios shown:
  1. Remote version newer  -> status ``updated`` (catalog replaced, cache saved)
  2. Remote version older  -> status ``stale`` (rejected, local catalog untouched)
  3. Same version         -> status ``up_to_date`` (no rewrite)

Run:

    set PYTHONPATH=src
    python examples/supabase_sync_demo.py
"""

from __future__ import annotations

import copy
from pathlib import Path

from local_ai_hub.catalog import ModelCatalog
from local_ai_hub.config import AppPaths, package_root
from local_ai_hub.supabase_sync import apply_snapshot

CACHE_DIR = Path(__file__).parent / "output" / "sync_demo_cache"


def _remote_snapshot(catalog: ModelCatalog, version: int, updated_at: str) -> dict:
    payload = copy.deepcopy(catalog.data)
    payload["version"] = version
    payload["updated_at"] = updated_at
    return {
        "id": "latest",
        "version": version,
        "updated_at": updated_at,
        "payload": payload,
        "source": "https://demo.supabase.co/rest/v1/model_catalog",
    }


def main() -> None:
    data_dir = package_root() / "data"
    catalog = ModelCatalog(data_dir / "model_catalog.json")
    paths = AppPaths.resolve(data_dir=CACHE_DIR)

    print(f"本地目录初始版本：v{catalog.version}（{catalog.updated_at}）")
    print("-" * 64)

    # 1. Newer remote snapshot -> upgrade.
    newer = _remote_snapshot(catalog, catalog.version + 3, "2026-12-17")
    result = apply_snapshot(catalog, paths, newer)
    print(f"[升级] status={result['status']}  {result['message']}")
    assert result["status"] == "updated"
    assert catalog.version == newer["version"]

    # 2. Older remote snapshot -> stale rejection (anti-rollback guard).
    stale = _remote_snapshot(catalog, catalog.version - 1, "2026-09-01")
    result = apply_snapshot(catalog, paths, stale)
    print(f"[旧版] status={result['status']}  {result['message']}")
    assert result["status"] == "stale"
    assert catalog.version == newer["version"]

    # 3. Same version -> up to date, no rewrite.
    same = _remote_snapshot(catalog, catalog.version, "2026-12-17")
    result = apply_snapshot(catalog, paths, same)
    print(f"[同步] status={result['status']}  {result['message']}")
    assert result["status"] == "up_to_date"

    print("-" * 64)
    print(f"最终本地目录版本：v{catalog.version}")
    print(f"远程缓存落盘位置：{paths.remote_catalog_file}")


if __name__ == "__main__":
    main()
