"""REST routes for the professional-mode「AI 3D 建模」service.

All paths live under ``/ai3d`` and are mounted with the ``/api`` prefix, so the
external surface is ``/api/ai3d/*``. Handlers call the shared
:class:`local_ai_hub.lifecycle.services.ai_3d.Ai3dService` exposed as
``container.ai_3d`` (wired by the main agent in the container).

Security: endpoint API keys are never returned; business exceptions are mapped
here — :class:`Ai3dError` → 400, :class:`Ai3dCancelled` → 409.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse

from local_ai_hub.lifecycle.api.deps import container_of
from local_ai_hub.lifecycle.services.ai_3d import Ai3dCancelled, Ai3dError, Ai3dService

router = APIRouter()


def _service(request: Request) -> Ai3dService:
    return container_of(request).ai_3d


def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Run a service method, mapping domain errors to HTTP status codes."""

    try:
        return fn(*args, **kwargs)
    except Ai3dCancelled as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Ai3dError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# --------------------------------------------------------------------- status
@router.get("/ai3d/status", tags=["ai3d"])
def ai3d_status(request: Request) -> dict[str, Any]:
    return _call(_service(request).status)


@router.post("/ai3d/config", tags=["ai3d"])
def ai3d_save_config(request: Request, body: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    return _call(_service(request).save_config, body or {})


@router.post("/ai3d/detect", tags=["ai3d"])
def ai3d_detect(request: Request) -> dict[str, Any]:
    return _call(_service(request).detect_blender)


# ----------------------------------------------------------------------- plan
@router.post("/ai3d/plan", tags=["ai3d"])
def ai3d_plan(
    request: Request,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    data = body or {}
    return _call(
        _service(request).plan,
        prompt=str(data.get("prompt") or ""),
        project_id=data.get("project_id"),
        model_ref=data.get("model_ref"),
    )


# -------------------------------------------------------------------- approve
@router.post("/ai3d/approve", tags=["ai3d"])
def ai3d_approve(
    request: Request,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    """Issue a one-time server-side approval token bound to the pending plan."""

    data = body or {}
    return _call(
        _service(request).approve,
        project_id=str(data.get("project_id") or ""),
        plan_id=str(data.get("plan_id") or ""),
    )


# -------------------------------------------------------------------- execute
@router.post("/ai3d/execute", tags=["ai3d"])
def ai3d_execute(
    request: Request,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    data = body or {}
    return _call(
        _service(request).execute,
        project_id=str(data.get("project_id") or ""),
        plan_id=str(data.get("plan_id") or ""),
        approved=bool(data.get("approved", False)),
        approval_token=str(data.get("approval_token") or "") or None,
    )


@router.post("/ai3d/cancel", tags=["ai3d"])
def ai3d_cancel(request: Request, body: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    data = body or {}
    return _call(_service(request).cancel, str(data.get("project_id") or ""))


# -------------------------------------------------------------------- preview
@router.get("/ai3d/projects/{project_id}/preview", tags=["ai3d"])
def ai3d_preview(request: Request, project_id: str) -> FileResponse:
    service = _service(request)
    path = _call(service.preview_path, project_id)
    return FileResponse(path, media_type="image/png")
