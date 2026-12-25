"""存储占用 API：只读统计与白名单安全清理（先 dry_run 预览）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Request

from local_ai_hub.lifecycle.api.deps import container_of

router = APIRouter()


@router.get("/storage/usage", tags=["storage"])
def storage_usage(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return c.storage.usage()


@router.post("/storage/clean", tags=["storage"])
def storage_clean(
    request: Request,
    payload: dict[str, Any] = Body(...),  # noqa: B008
) -> dict[str, Any]:
    c = container_of(request)
    keys = payload.get("keys") or []
    if not isinstance(keys, list):
        keys = [keys]
    dry_run = bool(payload.get("dry_run", False))
    return c.storage.clean([str(k) for k in keys], dry_run=dry_run)
