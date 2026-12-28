"""社区动态 / 发现最新 API（纯本地、只读、带缓存）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from local_ai_hub.lifecycle.api.deps import container_of
from local_ai_hub.lifecycle.services.community import CommunityError
from local_ai_hub.lifecycle.services.settings_service import SettingsError

router = APIRouter()


def _bad_request(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/community/feed", tags=["community"])
def community_feed(
    request: Request,
    source: str = "all",
    q: str = "",
    sort: str = "latest",
    refresh: bool = False,
    limit: int = 120,
) -> dict[str, Any]:
    c = container_of(request)
    try:
        return c.community.get_feed(source=source, query=q, sort=sort, refresh=refresh, limit=limit)
    except (CommunityError, SettingsError) as exc:
        raise _bad_request(exc) from None


@router.post("/community/refresh", tags=["community"])
def community_refresh(
    request: Request,
    payload: dict[str, Any] | None = Body(default=None),  # noqa: B008
) -> dict[str, Any]:
    c = container_of(request)
    body = payload or {}
    try:
        return c.community.get_feed(
            source=str(body.get("source") or "all"),
            query=str(body.get("query") or body.get("q") or ""),
            sort=str(body.get("sort") or "latest"),
            refresh=True,
            limit=int(body.get("limit") or 120),
        )
    except (CommunityError, SettingsError) as exc:
        raise _bad_request(exc) from None


@router.get("/community/sources", tags=["community"])
def community_sources(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return {"sources": c.community.list_sources(), "settings": c.community.get_settings_payload()}


@router.post("/community/sources", tags=["community"])
def community_add_source(
    request: Request,
    payload: dict[str, Any] = Body(...),  # noqa: B008
) -> dict[str, Any]:
    c = container_of(request)
    try:
        source = c.community.add_custom_source(
            payload.get("name") or "",
            payload.get("url") or "",
            enabled=bool(payload.get("enabled", True)),
        )
    except (CommunityError, SettingsError) as exc:
        raise _bad_request(exc) from None
    return {"source": source, "sources": c.community.list_sources()}


@router.post("/community/sources/restore-defaults", tags=["community"])
def community_restore_defaults(request: Request) -> dict[str, Any]:
    c = container_of(request)
    try:
        return c.community.restore_defaults()
    except (CommunityError, SettingsError) as exc:
        raise _bad_request(exc) from None


@router.get("/community/sources/export", tags=["community"])
def community_export_sources(request: Request) -> dict[str, Any]:
    c = container_of(request)
    try:
        return c.community.export_sources()
    except (CommunityError, SettingsError) as exc:
        raise _bad_request(exc) from None


@router.post("/community/sources/import", tags=["community"])
def community_import_sources(
    request: Request,
    payload: Any = Body(...),  # noqa: B008
) -> dict[str, Any]:
    c = container_of(request)
    try:
        return c.community.import_sources(payload)
    except (CommunityError, SettingsError) as exc:
        raise _bad_request(exc) from None


@router.post("/community/sources/{source_id}/toggle", tags=["community"])
def community_toggle_source(
    request: Request,
    source_id: str,
    payload: dict[str, Any] = Body(...),  # noqa: B008
) -> dict[str, Any]:
    c = container_of(request)
    try:
        source = c.community.toggle_source(source_id, payload.get("enabled"))
    except (CommunityError, SettingsError) as exc:
        raise _bad_request(exc) from None
    return {"source": source, "sources": c.community.list_sources()}


@router.delete("/community/sources/{source_id}", tags=["community"])
def community_delete_source(request: Request, source_id: str) -> dict[str, Any]:
    c = container_of(request)
    try:
        return c.community.remove_source(source_id)
    except (CommunityError, SettingsError) as exc:
        raise _bad_request(exc) from None


@router.get("/community/settings", tags=["community"])
def community_get_settings(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return c.community.get_settings_payload()


@router.post("/community/settings", tags=["community"])
def community_update_settings(
    request: Request,
    payload: dict[str, Any] = Body(...),  # noqa: B008
) -> dict[str, Any]:
    c = container_of(request)
    try:
        return c.community.update_settings(payload)
    except (CommunityError, SettingsError) as exc:
        raise _bad_request(exc) from None


@router.post("/community/cache/clear", tags=["community"])
def community_clear_cache(request: Request) -> dict[str, Any]:
    c = container_of(request)
    try:
        return c.community.clear_cache()
    except (CommunityError, SettingsError) as exc:
        raise _bad_request(exc) from None
