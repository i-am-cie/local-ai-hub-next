"""Signed trust snapshot HTTP routes (v0.28.0)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request

from local_ai_hub.lifecycle.api.deps import container_of
from local_ai_hub.trust_snapshot import TrustSnapshotClient, build_recipes, merge_recipes

router = APIRouter()


def _client(request: Request) -> TrustSnapshotClient:
    return container_of(request).agent_mode.trust_client or TrustSnapshotClient(container_of(request).paths.data_dir)


@router.get("/trust-snapshot", tags=["trust_snapshot"])
def trust_snapshot_status(request: Request) -> dict[str, Any]:
    return container_of(request).agent_mode.trust_snapshot()


@router.post("/trust-snapshot/refresh", tags=["trust_snapshot"])
def trust_snapshot_refresh(request: Request) -> dict[str, Any]:
    return container_of(request).agent_mode.trust_snapshot(refresh=True)


@router.get("/trust-snapshot/recipes", tags=["trust_snapshot"])
def trust_snapshot_recipes(
    request: Request,
    tier_id: str = Query(default=""),
    model_id: str = Query(default=""),
) -> dict[str, Any]:
    client = _client(request)
    result = container_of(request).agent_mode._trust() if client is None else client.load_offline()
    merged, source = merge_recipes(build_recipes(), result, tier_id=tier_id or None, model_id=model_id or None)
    return {
        "source": source,
        "snapshot": container_of(request).agent_mode.trust_snapshot(),
        "items": merged,
    }


@router.get("/trust-snapshot/index", tags=["trust_snapshot"])
def trust_snapshot_index(request: Request, kind: str = Query(default="skill")) -> dict[str, Any]:
    agent = container_of(request).agent_mode
    result = agent._trust()
    payload = result.get("payload") if isinstance(result.get("payload"), dict) else {}
    key = "mcp_index" if str(kind).lower() == "mcp" else "skill_index"
    return {
        "kind": key,
        "verified": bool(result.get("verified")),
        "fresh": bool(result.get("fresh")),
        "version": int(result.get("version") or 0),
        "items": list(payload.get(key) or []),
        "blacklist": list(payload.get("blacklist") or []),
    }
