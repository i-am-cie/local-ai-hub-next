"""Application service: aggregates hardware, catalog, tiers, scan and sync."""

from __future__ import annotations

import contextlib
import copy
import threading
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from .catalog import ModelCatalog
from .config import APP_NAME, APP_VERSION, AppPaths, get_paths, read_local_overrides
from .fsutil import atomic_write_json
from .hardware import detect_environment, detect_hardware, disk_usage_for_path
from .scanner import default_model_roots, load_scan_cache, match_catalog, save_scan_cache, scan_local
from .supabase_sync import (
    SupabaseCatalogClient,
    SupabaseError,
    apply_snapshot,
    load_remote_cache,
    resolve_config,
    update_config,
)
from .tiers import (
    TIER_ORDER,
    build_all_tiers,
    build_tier_plan,
    evaluate_model,
    launch_for_model,
    load_tiers,
)

HARDWARE_TTL = 45.0
ENV_TTL = 60.0


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _cutoff_month(updated_at: str, months: int = 6) -> str:
    try:
        dt = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        dt = datetime.now(UTC)
    year = dt.year
    month = dt.month - months
    while month <= 0:
        month += 12
        year -= 1
    return f"{year:04d}-{month:02d}"


class HubService:
    def __init__(self, paths: AppPaths | None = None, auto_scan: bool = False):
        self.paths = paths or get_paths()
        self.overrides = read_local_overrides(self.paths)
        self.catalog = ModelCatalog(self.paths.catalog_file)
        self.tiers_data = load_tiers(self.paths.tiers_file)
        self._lock = threading.RLock()
        self._hardware_cache: dict[str, Any] | None = None
        self._hardware_at = 0.0
        self._env_cache: dict[str, Any] | None = None
        self._env_at = 0.0
        self._scan_cache: dict[str, Any] | None = load_scan_cache(self.paths.scan_cache_file)
        self._installed_cache: dict[str, dict[str, Any]] | None = None
        self._inventory_cache_key: tuple[Any, int] | None = None
        self._inventory_cache: dict[str, Any] | None = None
        self._tiers_cache_key: tuple[Any, ...] | None = None
        self._tiers_cache: dict[str, Any] | None = None
        self._tier_cache: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = {}
        self._apply_remote_cache()
        if auto_scan and not self._scan_cache:
            self.scan_local()
        if resolve_config(self.paths).auto_sync:
            with contextlib.suppress(Exception):
                # A failed startup sync must never block the application.
                self.sync_catalog()

    # ------------------------------------------------------------- lifecycle
    def _invalidate_derived_caches(self) -> None:
        self._installed_cache = None
        self._inventory_cache_key = None
        self._inventory_cache = None
        self._tiers_cache_key = None
        self._tiers_cache = None
        self._tier_cache.clear()

    def _apply_remote_cache(self) -> None:
        cache = load_remote_cache(self.paths)
        if (
            cache
            and int(cache.get("version") or 0) > self.catalog.version
            and apply_snapshot(self.catalog, self.paths, cache, force=True).get("updated")
        ):
            self._invalidate_derived_caches()

    def reload_catalog(self) -> None:
        self.catalog = ModelCatalog(self.paths.catalog_file)
        self._invalidate_derived_caches()
        self._apply_remote_cache()

    # -------------------------------------------------------------- hardware
    def _attach_model_disk(self, snap: dict[str, Any]) -> dict[str, Any]:
        """Record the volume that actually backs the configured model roots."""

        disks = snap.get("disks") or []
        candidates = []
        for root in self.configured_roots():
            info = disk_usage_for_path(root, disks)
            if info:
                candidates.append(info)
        if candidates:
            snap["model_disk"] = max(candidates, key=lambda d: float(d.get("free_gb") or 0.0))
        return snap

    def hardware(self, refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if not refresh and self._hardware_cache and now - self._hardware_at < HARDWARE_TTL:
                return self._hardware_cache
        # Probing runs outside the lock so concurrent first-screen requests are not serialized.
        snap = self._attach_model_disk(detect_hardware())
        with self._lock:
            self._hardware_cache = snap
            self._hardware_at = time.monotonic()
            return snap

    def environment(self, refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if not refresh and self._env_cache and now - self._env_at < ENV_TTL:
                return self._env_cache
        acc = self.hardware().get("accelerator")
        env = detect_environment(gpu=acc, overrides=self.overrides)
        with self._lock:
            self._env_cache = env
            self._env_at = time.monotonic()
            return env

    # ------------------------------------------------------------------ scan
    def configured_roots(self) -> list[str]:
        return [root["path"] for root in default_model_roots(self.overrides)]

    def _inventory_from_scan(
        self,
        scan: dict[str, Any],
        matched: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        matched = matched or match_catalog(self.catalog.models(), scan, overrides=self.overrides)
        return {
            **{k: v for k, v in scan.items() if k not in {"items"}},
            "count": scan.get("count", len(scan.get("items") or [])),
            "items": scan.get("items") or [],
            "installed_models": list(matched["installed"].values()),
            "unmatched_count": len(matched["unmatched"]),
            "unmatched": matched["unmatched"][:50],
        }

    def scan_local(self, roots: list[str] | None = None, persist: bool = True) -> dict[str, Any]:
        scan = (
            scan_local(roots=roots, overrides=self.overrides)
            if roots is not None
            else scan_local(overrides=self.overrides)
        )
        if roots is not None:
            # A partial scan is a read-only preview: never replace the full
            # scan cache (global overview/tier planning depends on it).
            return self._inventory_from_scan(scan)
        with self._lock:
            if persist:
                save_scan_cache(scan, self.paths.scan_cache_file)
            self._scan_cache = scan
            self._invalidate_derived_caches()
        return self.local_inventory()

    def local_inventory(self) -> dict[str, Any]:
        scan = self._scan_cache or {
            "scanned_at": None,
            "duration_ms": 0.0,
            "roots": [],
            "count": 0,
            "total_size_gb": 0.0,
            "by_category": {},
            "items": [],
            "errors": [],
            "never_scanned": True,
        }
        cache_key = (scan.get("scanned_at"), self.catalog.version)
        with self._lock:
            if self._inventory_cache_key == cache_key and self._inventory_cache is not None:
                return copy.deepcopy(self._inventory_cache)
            matched = match_catalog(self.catalog.models(), scan, overrides=self.overrides)
            inventory = self._inventory_from_scan(scan, matched)
            self._installed_cache = matched["installed"]
            self._inventory_cache_key = cache_key
            self._inventory_cache = inventory
            return copy.deepcopy(inventory)

    def installed_map(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            if self._installed_cache is None:
                scan = self._scan_cache or {"items": []}
                self._installed_cache = match_catalog(self.catalog.models(), scan, overrides=self.overrides)[
                    "installed"
                ]
            return self._installed_cache

    # ------------------------------------------------------------------ tiers
    def _tiers_cache_token(self, hardware: dict[str, Any]) -> tuple[Any, ...]:
        scan = self._scan_cache or {}
        return (
            self.catalog.version,
            self.catalog.updated_at,
            id(hardware),
            round(self._hardware_at, 6),
            scan.get("scanned_at"),
            len(self.installed_map()),
        )

    def tiers(self) -> dict[str, Any]:
        hw = self.hardware()
        token = self._tiers_cache_token(hw)
        with self._lock:
            if self._tiers_cache is not None and self._tiers_cache_key == token:
                return copy.deepcopy(self._tiers_cache)
        plan = build_all_tiers(self.tiers_data, hw, self.catalog, installed=self.installed_map())
        with self._lock:
            self._tiers_cache = plan
            self._tiers_cache_key = token
            return copy.deepcopy(plan)

    def tier(self, tier_id: str) -> dict[str, Any]:
        if tier_id not in TIER_ORDER:
            raise KeyError(f"Unknown tier: {tier_id}")
        hw = self.hardware()
        token = self._tiers_cache_token(hw)
        cached = self._tier_cache.get(tier_id)
        if cached is not None and cached[0] == token:
            return copy.deepcopy(cached[1])
        tier_cfg = next(t for t in self.tiers_data["tiers"] if t["id"] == tier_id)
        plan = build_tier_plan(tier_cfg, hw, self.catalog, installed=self.installed_map())
        with self._lock:
            self._tier_cache[tier_id] = (token, plan)
            return copy.deepcopy(plan)

    # ----------------------------------------------------------------- models
    def _model_fit(self, model: dict[str, Any]) -> dict[str, Any]:
        # Catalog cards evaluate against the *lowest* tier that lists the model:
        # using the highest tag (e.g. extreme) makes every fit look optimistic.
        tags = [t for t in TIER_ORDER if t in (model.get("tier_tags") or [])]
        tier_id = tags[0] if tags else "balanced"
        tier_cfg = next(t for t in self.tiers_data["tiers"] if t["id"] == tier_id)
        local = self.installed_map().get(model["id"]) or {}
        fit = evaluate_model(model, self.hardware(), tier_cfg, installed=local)
        fit["evaluated_in_tier"] = tier_id
        return fit

    def _is_new(self, model: dict[str, Any]) -> bool:
        if model.get("badge") == "new":
            return True
        cutoff = _cutoff_month(self.catalog.updated_at, 6)
        release = str(model.get("release") or "")
        try:
            return date.fromisoformat(release + "-01") >= date.fromisoformat(cutoff + "-01")
        except ValueError:
            return False

    def model_view(self, model: dict[str, Any]) -> dict[str, Any]:
        installed = self.installed_map().get(model["id"]) or {"installed": False, "paths": [], "matched_files": []}
        view = dict(model)
        view["installed"] = bool(installed.get("installed"))
        view["downloadable"] = not bool(model.get("local_match"))
        view["local"] = {
            "installed": view["installed"],
            "size_gb": installed.get("local_size_gb"),
            "paths": installed.get("paths") or [],
            "matched_files": installed.get("matched_files") or [],
        }
        view["is_new"] = self._is_new(model)
        view["fit"] = self._model_fit(model)
        view["launch"] = launch_for_model(model, installed)
        return view

    def list_models(
        self,
        category: str | None = None,
        query: str | None = None,
        runtime: str | None = None,
        tier: str | None = None,
        installed_only: bool = False,
    ) -> dict[str, Any]:
        models = self.catalog.models(category=category, query=query, runtime=runtime, tier=tier)
        views = [self.model_view(m) for m in models]
        if installed_only:
            views = [v for v in views if v["installed"]]
        return {
            "catalog_version": self.catalog.version,
            "catalog_updated_at": self.catalog.updated_at,
            "count": len(views),
            "models": views,
        }

    def get_model(self, model_id: str) -> dict[str, Any] | None:
        model = self.catalog.get(model_id)
        return self.model_view(model) if model else None

    # -------------------------------------------------------- recommendations
    def new_model_recommendations(self) -> dict[str, Any]:
        installed = self.installed_map()
        cutoff = _cutoff_month(self.catalog.updated_at, 6)
        items: list[dict[str, Any]] = []
        for model in self.catalog.models():
            local = installed.get(model["id"]) or {}
            if local.get("installed"):
                continue
            # Entries with local_match describe a local-only weight bundle; they
            # must not appear as downloadable recommendations on other machines.
            if model.get("local_match"):
                continue
            if not self._is_new(model):
                continue
            fit = self._model_fit(model)
            if not fit["usable"]:
                continue
            same_cat_installed = [
                self.catalog.require(mid)
                for mid, info in installed.items()
                if info.get("installed") and (self.catalog.get(mid) or {}).get("category") == model.get("category")
            ]
            upgrade_from = None
            if same_cat_installed:
                older = max(same_cat_installed, key=lambda m: float(m.get("quality_score") or 0))
                if float(older.get("quality_score") or 0) < float(model.get("quality_score") or 0):
                    upgrade_from = {
                        "id": older["id"],
                        "name": older["name"],
                        "quality_score": older.get("quality_score"),
                    }
            release = str(model.get("release") or "")
            try:
                release_is_recent = date.fromisoformat(release + "-01") >= date.fromisoformat(cutoff + "-01")
            except ValueError:
                release_is_recent = False
            if release_is_recent:
                why = f"{cutoff} 以来发布的新模型（近 6 个月）"
            elif model.get("badge") == "new":
                why = f"目录标记为 NEW（发布于 {release}）"
            else:
                why = f"新模型推荐（发布于 {release}）"
            if upgrade_from:
                why += f"；相比已安装的 {upgrade_from['name']} 质量评分更高"
            items.append(
                {
                    "model": self.model_view(model),
                    "why": why,
                    "upgrade_from": upgrade_from,
                }
            )
        items.sort(
            key=lambda i: (
                not i["model"].get("is_new"),
                -float(i["model"].get("quality_score") or 0),
                str(i["model"].get("release") or ""),
            )
        )
        return {
            "catalog_version": self.catalog.version,
            "catalog_updated_at": self.catalog.updated_at,
            "cutoff_month": cutoff,
            "count": len(items),
            "items": items,
        }

    # ------------------------------------------------------------------- sync
    def sync_status(self) -> dict[str, Any]:
        cfg = resolve_config(self.paths).masked()
        cache = load_remote_cache(self.paths)
        cfg["last_sync"] = (
            {"version": cache.get("version"), "fetched_at": cache.get("fetched_at"), "source": cache.get("source")}
            if cache
            else None
        )
        cfg.update(
            {
                "local_catalog_version": self.catalog.version,
                "local_catalog_updated_at": self.catalog.updated_at,
                "cache_present": cache is not None,
            }
        )
        return cfg

    def update_supabase_config(
        self,
        url: str | None = None,
        anon_key: str | None = None,
        auto_sync: bool | None = None,
        clear_anon_key: bool = False,
    ) -> dict[str, Any]:
        update_config(
            self.paths,
            url=url,
            anon_key=anon_key,
            auto_sync=auto_sync,
            clear_anon_key=clear_anon_key,
        )
        return self.sync_status()

    def sync_catalog(self, force: bool = False) -> dict[str, Any]:
        cfg = resolve_config(self.paths)
        base = {
            "local_version": self.catalog.version,
            "local_updated_at": self.catalog.updated_at,
            "synced_at": _now(),
        }
        if not cfg.configured:
            return {
                **base,
                "status": "not_configured",
                "updated": False,
                "message": "Supabase 未配置：设置 SUPABASE_URL / SUPABASE_ANON_KEY 后即可联网检查模型目录更新",
            }
        try:
            client = SupabaseCatalogClient(cfg)
            snapshot = client.fetch_latest()
            result = apply_snapshot(self.catalog, self.paths, snapshot, force=force)
            if result.get("updated"):
                with self._lock:
                    self._invalidate_derived_caches()
            # Rebuild base from the post-apply catalog so a successful update
            # reports the new local version instead of the pre-sync value.
            result.update(
                {
                    "local_version": self.catalog.version,
                    "local_updated_at": self.catalog.updated_at,
                    "synced_at": base["synced_at"],
                }
            )
            result["remote_version"] = snapshot["version"]
            result["remote_updated_at"] = snapshot.get("updated_at")
            result["source"] = snapshot.get("source")
            return result
        except SupabaseError as exc:
            return {**base, "status": "error", "updated": False, "message": str(exc)}
        except Exception as exc:  # noqa: BLE001 - sync must never crash the app
            return {**base, "status": "error", "updated": False, "message": f"同步失败：{exc}"}

    # -------------------------------------------------------------- dashboard
    def dashboard(self) -> dict[str, Any]:
        hw = self.hardware()
        env = self.environment()
        tiers = self.tiers()
        inventory = self.local_inventory()
        recs = self.new_model_recommendations()
        return {
            "generated_at": _now(),
            "app": {"name": APP_NAME, "version": APP_VERSION},
            "hardware": hw,
            "environment": env,
            "catalog": self.catalog.stats(),
            "tiers": [
                {
                    "id": p["tier"]["id"],
                    "name": p["tier"]["name"],
                    "tagline": p["tier"]["tagline"],
                    "risk": p["tier"]["risk"],
                    "latency": p["tier"]["latency"],
                    "color": p["tier"]["color"],
                    "covered_categories": p["summary"]["covered_categories"],
                    "category_count": p["summary"]["category_count"],
                    "estimated_download_gb": p["summary"]["estimated_download_gb"],
                    "local_ready_count": p["summary"]["local_ready_count"],
                    "roster_count": p["summary"]["roster_count"],
                    "pressure_percent": p["summary"]["pressure_percent"],
                    "has_disk_streaming": p["summary"]["has_disk_streaming"],
                }
                for p in tiers["tiers"]
            ],
            "local_scan": {
                "scanned_at": inventory.get("scanned_at"),
                "count": inventory.get("count"),
                "total_size_gb": inventory.get("total_size_gb"),
                "installed_models": len(inventory.get("installed_models") or []),
                "matched_model_names": [
                    str(m.get("model_name") or m.get("model_id")) for m in inventory.get("installed_models") or []
                ],
                "never_scanned": bool(inventory.get("never_scanned")),
            },
            "supabase": self.sync_status(),
            "new_recommendations": recs["items"][:5],
            "catalog_new_count": len(recs["items"]),
        }

    def export_plan(self) -> dict[str, Any]:
        return {
            "generated_at": _now(),
            "catalog": self.catalog.stats(),
            "hardware": self.hardware(),
            "environment": self.environment(),
            "tiers": self.tiers(),
            "local_inventory": self.local_inventory(),
            "new_recommendations": self.new_model_recommendations(),
            "supabase": self.sync_status(),
        }

    def write_plan(self, output: Path | str) -> Path:
        out = Path(output).expanduser().resolve()
        atomic_write_json(out, self.export_plan())
        return out
