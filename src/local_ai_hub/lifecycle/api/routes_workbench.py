"""Workbench API routes: unified model usage endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import FileResponse

from local_ai_hub.lifecycle.api.deps import container_of

router = APIRouter()


@router.get("/workbench/models", tags=["workbench"])
def workbench_models(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return {"models": c.workbench.list_models()}


@router.post("/workbench/run", tags=["workbench"])
def workbench_run(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    c = container_of(request)
    model_uid = str(payload.get("model_uid") or "").strip()
    if not model_uid:
        raise KeyError("缺少 model_uid")
    body = {k: v for k, v in payload.items() if k != "model_uid"}
    return c.workbench.run(model_uid, body)


@router.get("/workbench/comfyui", tags=["workbench"])
def workbench_comfyui(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return c.workbench.comfyui_status()


@router.post("/workbench/comfyui/enter", tags=["workbench"])
def workbench_comfyui_enter(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return c.workbench.enter_comfyui()


@router.get("/workbench/history", tags=["workbench"])
def workbench_history(
    request: Request,
    limit: int = Query(default=30, ge=1, le=200),
    model_uid: str | None = None,
) -> dict[str, Any]:
    c = container_of(request)
    return {"items": c.workbench.history(limit=limit, model_uid=model_uid)}


@router.get("/workbench/outputs/{filename}", tags=["workbench"])
def workbench_output(request: Request, filename: str) -> FileResponse:
    c = container_of(request)
    if not filename or Path(filename).name != filename or ".." in filename:
        raise KeyError("非法的文件名")
    path = (c.paths.outputs_dir / "workbench" / filename).resolve()
    expected_dir = (c.paths.outputs_dir / "workbench").resolve()
    if expected_dir not in path.parents or not path.is_file():
        raise KeyError("输出文件不存在")
    return FileResponse(path)