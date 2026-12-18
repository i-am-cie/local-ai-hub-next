"""Discovery API routes: roots, scan, status."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from local_ai_hub.lifecycle.api.deps import container_of

router = APIRouter()


@router.get("/discovery/roots", tags=["discovery"])
def discovery_roots(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return {
        "roots": c.discovery.roots(),
        "extra_roots_enabled": c.discovery._extra_roots_enabled(),
        "extra_roots": (c.settings.get().get("scan") or {}).get("extra_roots") or [],
    }


@router.post("/discovery/scan", tags=["discovery"])
def discovery_scan(request: Request) -> dict[str, Any]:
    c = container_of(request)
    summary = c.discovery.scan()
    summary["models"] = c.engine.list_models(source="discovered")
    summary["stats"] = c.engine.model_stats()
    return summary


@router.get("/discovery/status", tags=["discovery"])
def discovery_status(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return {
        "last_scan": c.discovery.last_scan(),
        "discovered_count": len(c.store.list_models(source="discovered")),
        "roots": c.discovery.roots(),
    }