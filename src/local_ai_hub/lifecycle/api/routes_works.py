"""我的作品 API：聚合列表与二次确认后的批量删除。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from local_ai_hub.lifecycle.api.deps import container_of
from local_ai_hub.lifecycle.services.works import WorksDeleteError

router = APIRouter()


@router.get("/works", tags=["works"])
def list_works(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return c.works.list_works()


@router.post("/works/delete-preview", tags=["works"])
def preview_delete_works(
    request: Request,
    payload: dict[str, Any] = Body(...),  # noqa: B008
) -> dict[str, Any]:
    """删除前预览并签发一次性 confirm_token；含定稿资产时需显式 force_approved=true。"""

    c = container_of(request)
    ids = payload.get("ids") or []
    if not isinstance(ids, list):
        ids = [ids]
    return c.works.preview_delete([str(i) for i in ids], force_approved=bool(payload.get("force_approved")))


@router.post("/works/delete", tags=["works"])
def delete_works(
    request: Request,
    payload: dict[str, Any] = Body(...),  # noqa: B008
) -> dict[str, Any]:
    c = container_of(request)
    ids = payload.get("ids") or []
    if not isinstance(ids, list):
        ids = [ids]
    confirm_token = payload.get("confirm_token")
    force_approved = bool(payload.get("force_approved"))
    try:
        return c.works.delete_works([str(i) for i in ids], confirm_token=confirm_token, force_approved=force_approved)
    except WorksDeleteError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
