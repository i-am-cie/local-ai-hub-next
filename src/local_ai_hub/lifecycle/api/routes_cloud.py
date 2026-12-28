"""Cloud services MVP HTTP routes (v0.29.0): optional auth, sync, pairing, workspaces."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import HTMLResponse

from local_ai_hub.cloud import CloudError
from local_ai_hub.lifecycle.api.deps import container_of

router = APIRouter()


def _svc(request: Request) -> Any:
    return container_of(request).cloud


def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except CloudError as exc:
        from fastapi import HTTPException

        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/cloud/status", tags=["cloud"])
def cloud_status(request: Request) -> dict[str, Any]:
    return _svc(request).public_config()


@router.post("/cloud/config", tags=["cloud"])
def cloud_config(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    return _call(
        _svc(request).configure,
        supabase_url=str(payload.get("supabase_url") or ""),
        anon_key=str(payload.get("anon_key") or ""),
        mobile_base_url=str(payload.get("mobile_base_url") or ""),
    )


@router.post("/cloud/auth/signup", tags=["cloud"])
def cloud_signup(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    return _call(_svc(request).sign_up, str(payload.get("email") or ""), str(payload.get("password") or ""))


@router.post("/cloud/auth/signin", tags=["cloud"])
def cloud_signin(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    return _call(_svc(request).sign_in, str(payload.get("email") or ""), str(payload.get("password") or ""))


@router.post("/cloud/auth/signout", tags=["cloud"])
def cloud_signout(request: Request) -> dict[str, Any]:
    return _call(_svc(request).sign_out)


@router.get("/cloud/sync/settings", tags=["cloud"])
def cloud_sync_settings_get(request: Request) -> dict[str, Any]:
    return {"devices": _call(_svc(request).remote_settings)}


@router.post("/cloud/sync/settings", tags=["cloud"])
def cloud_sync_settings(request: Request, payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:  # noqa: B008
    return _call(_svc(request).sync_now, str(payload.get("manual_device") or ""))


@router.post("/cloud/sync/settings/apply", tags=["cloud"])
def cloud_sync_settings_apply(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    return _call(_svc(request).apply_remote_settings, payload.get("payload"))


@router.post("/cloud/tasks/sync", tags=["cloud"])
def cloud_tasks_sync(request: Request) -> dict[str, Any]:
    return _call(_svc(request).sync_task_history)


@router.get("/cloud/tasks", tags=["cloud"])
def cloud_tasks(request: Request) -> dict[str, Any]:
    return {"items": _call(_svc(request).list_remote_tasks)}


@router.delete("/cloud/tasks/{task_id}", tags=["cloud"])
def cloud_task_delete(request: Request, task_id: str) -> dict[str, Any]:
    return _call(_svc(request).delete_remote_task, task_id)


@router.post("/cloud/pairing/start", tags=["cloud"])
def cloud_pairing_start(request: Request, payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:  # noqa: B008
    return _call(_svc(request).start_pairing, int(payload.get("ttl_seconds") or 600))


@router.get("/cloud/pairing", tags=["cloud"])
def cloud_pairing_list(request: Request) -> dict[str, Any]:
    return {"items": _call(_svc(request).list_remote_sessions)}


@router.get("/cloud/pairing/{session_id}", tags=["cloud"])
def cloud_pairing_status(request: Request, session_id: str) -> dict[str, Any]:
    return _call(_svc(request).pairing_status, session_id)


@router.post("/cloud/pairing/{session_id}/revoke", tags=["cloud"])
def cloud_pairing_revoke(request: Request, session_id: str) -> dict[str, Any]:
    return _call(_svc(request).revoke_pairing, session_id)


@router.post("/cloud/remote/poll", tags=["cloud"])
def cloud_remote_poll(request: Request) -> dict[str, Any]:
    return _call(_svc(request).poll_and_execute_commands)


@router.get("/cloud/workspaces", tags=["cloud"])
def cloud_workspaces(request: Request) -> dict[str, Any]:
    return {"items": _call(_svc(request).list_workspaces)}


@router.post("/cloud/workspaces", tags=["cloud"])
def cloud_workspace_create(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    return _call(
        _svc(request).create_workspace,
        str(payload.get("name") or ""),
        invite_code=str(payload.get("invite_code") or ""),
        ttl_hours=int(payload.get("ttl_hours") or 72),
    )


@router.post("/cloud/workspaces/join", tags=["cloud"])
def cloud_workspace_join(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    return _call(_svc(request).join_workspace, str(payload.get("invite_code") or ""))


@router.post("/cloud/workspaces/{workspace_id}/invite", tags=["cloud"])
def cloud_workspace_invite(request: Request, workspace_id: str, payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:  # noqa: B008
    return _call(
        _svc(request).rotate_invite,
        workspace_id,
        invite_code=str(payload.get("invite_code") or ""),
        ttl_hours=int(payload.get("ttl_hours") or 72),
    )


@router.post("/cloud/workspaces/{workspace_id}/members", tags=["cloud"])
def cloud_workspace_member(request: Request, workspace_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    return _call(
        _svc(request).set_workspace_member,
        workspace_id,
        str(payload.get("user_id") or ""),
        str(payload.get("role") or "member"),
    )


@router.delete("/cloud/workspaces/{workspace_id}/members/{user_id}", tags=["cloud"])
def cloud_workspace_member_remove(request: Request, workspace_id: str, user_id: str) -> dict[str, Any]:
    return _call(_svc(request).remove_workspace_member, workspace_id, user_id)


@router.post("/cloud/workspaces/{workspace_id}/tasks", tags=["cloud"])
def cloud_workspace_share_task(request: Request, workspace_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    return _call(_svc(request).share_workspace_task, workspace_id, payload.get("task") or payload)


@router.get("/cloud/workspaces/{workspace_id}/tasks", tags=["cloud"])
def cloud_workspace_tasks(request: Request, workspace_id: str) -> dict[str, Any]:
    return {"items": _call(_svc(request).list_workspace_tasks, workspace_id)}


@router.get("/cloud/workspaces/{workspace_id}/audit", tags=["cloud"])
def cloud_workspace_audit(request: Request, workspace_id: str) -> dict[str, Any]:
    return {"items": _call(_svc(request).workspace_audit, workspace_id)}


# -- mobile pairing proxy (public anon RPC; short-lived pair token) ----------


@router.get("/cloud/mobile", response_class=HTMLResponse, tags=["cloud"])
def cloud_mobile_page(request: Request) -> HTMLResponse:
    path = Path(__file__).resolve().parents[2] / "static" / "mobile" / "index.html"
    try:
        return HTMLResponse(path.read_text(encoding="utf-8"))
    except OSError:
        return HTMLResponse("<h3>手机端页面未随包提供</h3>", status_code=404)


@router.post("/cloud/mobile/pair", tags=["cloud"])
def cloud_mobile_pair(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    return _call(_svc(request).pair_mobile, str(payload.get("device_id") or ""), str(payload.get("code") or ""))


@router.get("/cloud/mobile/tasks", tags=["cloud"])
def cloud_mobile_tasks(request: Request, token: str = Query(...)) -> dict[str, Any]:
    return {"items": _call(_svc(request).mobile_list_tasks, token)}


@router.get("/cloud/mobile/commands", tags=["cloud"])
def cloud_mobile_commands(request: Request, token: str = Query(...)) -> dict[str, Any]:
    return {"items": _call(_svc(request).mobile_list_commands, token)}


@router.post("/cloud/mobile/commands", tags=["cloud"])
def cloud_mobile_enqueue(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    return _call(
        _svc(request).mobile_enqueue_command,
        str(payload.get("token") or ""),
        str(payload.get("task_id") or ""),
        str(payload.get("action") or ""),
    )