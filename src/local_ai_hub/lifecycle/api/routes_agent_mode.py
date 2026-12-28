"""Agent mode ("交给 AI") HTTP routes (v0.27.0)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Query, Request

from local_ai_hub.lifecycle.api.deps import container_of
from local_ai_hub.lifecycle.services.agent_mode import AgentModeError

router = APIRouter()


@router.get("/agent-mode/status", tags=["agent_mode"])
def agent_status(request: Request) -> dict[str, Any]:
    return container_of(request).agent_mode.status()


@router.post("/agent-mode/plan", tags=["agent_mode"])
def agent_plan(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    requirement = str(payload.get("requirement") or "").strip()
    workdir = payload.get("workdir")
    return container_of(request).agent_mode.plan(requirement, str(workdir) if workdir else None)


@router.get("/agent-mode/tasks", tags=["agent_mode"])
def agent_tasks(request: Request, limit: int = Query(default=30, ge=1, le=100)) -> dict[str, Any]:
    return {"items": container_of(request).agent_mode.list_tasks(limit=limit)}


@router.get("/agent-mode/tasks/{task_id}", tags=["agent_mode"])
def agent_task(request: Request, task_id: str) -> dict[str, Any]:
    return container_of(request).agent_mode.get_task(task_id)


@router.post("/agent-mode/tasks/{task_id}/approve", tags=["agent_mode"])
def agent_approve(request: Request, task_id: str, payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:  # noqa: B008
    mode = str(payload.get("mode") or "all")
    second = bool(payload.get("second_confirmed"))
    return container_of(request).agent_mode.approve(task_id, mode, second_confirmed=second)


@router.post("/agent-mode/tasks/{task_id}/pause", tags=["agent_mode"])
def agent_pause(request: Request, task_id: str) -> dict[str, Any]:
    return container_of(request).agent_mode.pause(task_id)


@router.post("/agent-mode/tasks/{task_id}/resume", tags=["agent_mode"])
def agent_resume(request: Request, task_id: str) -> dict[str, Any]:
    return container_of(request).agent_mode.resume(task_id)


@router.post("/agent-mode/tasks/{task_id}/cancel", tags=["agent_mode"])
def agent_cancel(request: Request, task_id: str) -> dict[str, Any]:
    return container_of(request).agent_mode.cancel(task_id)


@router.post("/agent-mode/tasks/{task_id}/retry", tags=["agent_mode"])
def agent_retry(request: Request, task_id: str) -> dict[str, Any]:
    return container_of(request).agent_mode.retry(task_id)


@router.post("/agent-mode/tasks/{task_id}/rollback", tags=["agent_mode"])
def agent_rollback(request: Request, task_id: str) -> dict[str, Any]:
    return container_of(request).agent_mode.rollback(task_id)


@router.post("/agent-mode/tasks/{task_id}/action-confirm", tags=["agent_mode"])
def agent_action_confirm(
    request: Request,
    task_id: str,
    payload: dict[str, Any] = Body(default={}),  # noqa: B008
) -> dict[str, Any]:
    allow = bool(payload.get("allow", True))
    return container_of(request).agent_mode.confirm_action(task_id, allow=allow)


@router.get("/agent-mode/tasks/{task_id}/engine", tags=["agent_mode"])
def agent_engine(request: Request, task_id: str) -> dict[str, Any]:
    svc = container_of(request).agent_mode
    return svc.continue_in_engine_info(svc.get_task(task_id))


@router.get("/agent-mode/skills", tags=["agent_mode"])
def agent_skills(
    request: Request,
    query: str = "",
    github: bool = Query(default=False),
) -> dict[str, Any]:
    return container_of(request).agent_mode.search_skills(query, use_github=github)


@router.post("/agent-mode/skills/audit", tags=["agent_mode"])
def agent_skill_audit(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    files = payload.get("files")
    if not isinstance(files, dict):
        raise AgentModeError("files 必须是 {文件名: 文本内容} 对象")
    candidate = payload.get("candidate") if isinstance(payload.get("candidate"), dict) else None
    return container_of(request).agent_mode.skill_audit_preview({str(k): str(v) for k, v in files.items()}, candidate)


@router.get("/agent-mode/mcp", tags=["agent_mode"])
def agent_mcp_catalog(
    request: Request,
    query: str = "",
    github: bool = Query(default=False),
) -> dict[str, Any]:
    return container_of(request).agent_mode.search_mcp(query, use_github=github)
