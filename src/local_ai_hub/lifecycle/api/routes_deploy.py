"""Deployment and model-lifecycle API routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request, status
from pydantic import BaseModel, Field

from local_ai_hub.lifecycle.api.deps import container_of

router = APIRouter()


class DeploymentRequest(BaseModel):
    model_id: str
    runtime: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)


# ------------------------------------------------------------- deployments
@router.post("/deployments", status_code=status.HTTP_201_CREATED, tags=["deployments"])
def create_deployment(request: Request, body: DeploymentRequest) -> dict[str, Any]:
    c = container_of(request)
    return c.engine.submit(body.model_id, runtime=body.runtime, options=body.options)


@router.get("/deployments", tags=["deployments"])
def list_deployments(request: Request, limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
    c = container_of(request)
    return {"deployments": c.engine.list_deployments(limit=limit)}


@router.get("/deployments/{deployment_id}", tags=["deployments"])
def get_deployment(request: Request, deployment_id: str) -> dict[str, Any]:
    c = container_of(request)
    return c.engine.get_deployment(deployment_id)


@router.post("/deployments/{deployment_id}/cancel", tags=["deployments"])
def cancel_deployment(request: Request, deployment_id: str) -> dict[str, Any]:
    c = container_of(request)
    return c.engine.cancel(deployment_id)


@router.post("/deployments/{deployment_id}/pause", tags=["deployments"])
def pause_deployment(request: Request, deployment_id: str) -> dict[str, Any]:
    """暂停正在进行的部署，保留已下载的 .part 断点供继续。"""
    c = container_of(request)
    return c.engine.pause(deployment_id)


@router.post("/deployments/{deployment_id}/resume", tags=["deployments"])
def resume_deployment(request: Request, deployment_id: str) -> dict[str, Any]:
    """从 paused/cancelled/failed 部署创建续传任务（返回新任务，复用 .part 断点）。"""
    c = container_of(request)
    return c.engine.resume(deployment_id)


@router.post("/deployments/{deployment_id}/cleanup", tags=["deployments"])
def cleanup_deployment(request: Request, deployment_id: str) -> dict[str, Any]:
    """清理已停止部署的未完成 .part 与工作目录；不触碰其他活跃/保留断点任务的数据。"""
    c = container_of(request)
    return c.engine.cleanup_partial(deployment_id)


@router.get("/deployments/{deployment_id}/logs", tags=["deployments"])
def deployment_logs(request: Request, deployment_id: str, tail: int = Query(default=200, ge=1, le=2000)) -> dict[str, Any]:
    c = container_of(request)
    return c.engine.get_logs(deployment_id, tail=tail)


# ------------------------------------------------------------------ models
@router.get("/models", tags=["models"])
def list_models(
    request: Request,
    category: str | None = None,
    source: str | None = None,
    status: str | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    c = container_of(request)
    models = c.engine.list_models(category=category, source=source, status=status, refresh=refresh)
    return {"models": models, "stats": c.engine.model_stats()}


@router.get("/models/{uid}", tags=["models"])
def get_model(request: Request, uid: str) -> dict[str, Any]:
    c = container_of(request)
    model = c.store.get_model(uid)
    if not model:
        raise KeyError(f"模型不存在：{uid}")
    return model


@router.post("/models/{uid}/start", tags=["models"])
def start_model(request: Request, uid: str) -> dict[str, Any]:
    c = container_of(request)
    return c.engine.start_model(uid)


@router.post("/models/{uid}/stop", tags=["models"])
def stop_model(request: Request, uid: str) -> dict[str, Any]:
    c = container_of(request)
    return c.engine.stop_model(uid)


@router.post("/models/{uid}/restart", tags=["models"])
def restart_model(request: Request, uid: str) -> dict[str, Any]:
    c = container_of(request)
    return c.engine.restart_model(uid)


@router.delete("/models/{uid}", tags=["models"])
def uninstall_model(request: Request, uid: str) -> dict[str, Any]:
    c = container_of(request)
    return c.engine.uninstall_model(uid)


@router.get("/models/{uid}/logs", tags=["models"])
def model_logs(request: Request, uid: str, tail: int = Query(default=200, ge=1, le=2000)) -> dict[str, Any]:
    c = container_of(request)
    return c.engine.model_logs(uid, tail=tail)