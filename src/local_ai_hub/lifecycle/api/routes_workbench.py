"""Workbench API routes: unified model usage endpoints."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import FileResponse, StreamingResponse

from local_ai_hub.lifecycle.api.deps import container_of
from local_ai_hub.lifecycle.services.workbench import WorkbenchError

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
        raise WorkbenchError("缺少 model_uid")
    body = {k: v for k, v in payload.items() if k != "model_uid"}
    return c.workbench.run(model_uid, body)


@router.post("/workbench/chat/stream", tags=["workbench"])
def workbench_chat_stream(request: Request, payload: dict[str, Any] = Body(...)) -> StreamingResponse:
    """Streaming chat endpoint (SSE). Preserves the non-streaming ``/run`` route."""

    c = container_of(request)
    model_uid = str(payload.get("model_uid") or "").strip()
    if not model_uid:
        raise WorkbenchError("缺少 model_uid")
    record = c.store.get_model(model_uid)
    if record is None:
        raise KeyError(f"模型不存在：{model_uid}")
    body = {k: v for k, v in payload.items() if k != "model_uid"}
    stream = c.workbench.chat_stream(record, body)

    def _sse() -> Any:
        for event in stream:
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(_sse(), media_type="text/event-stream")


@router.get("/workbench/comfyui", tags=["workbench"])
def workbench_comfyui(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return c.workbench.comfyui_status()


@router.post("/workbench/comfyui/enter", tags=["workbench"])
def workbench_comfyui_enter(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return c.workbench.enter_comfyui()


@router.post("/workbench/comfyui/stop", tags=["workbench"])
def workbench_comfyui_stop(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return c.workbench.stop_comfyui()


@router.get("/workbench/history", tags=["workbench"])
def workbench_history(
    request: Request,
    limit: int = Query(default=30, ge=1, le=200),
    model_uid: str | None = None,
) -> dict[str, Any]:
    c = container_of(request)
    return {"items": c.workbench.history(limit=limit, model_uid=model_uid)}


@router.delete("/workbench/generations/{gen_id}", tags=["workbench"])
def workbench_delete_generation(request: Request, gen_id: int) -> dict[str, Any]:
    c = container_of(request)
    return c.workbench.delete_generation(gen_id)


# ------------------------------------------------------------- chat sessions
@router.get("/workbench/chats", tags=["workbench"])
def workbench_list_chats(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return {"items": c.workbench.list_chat_sessions()}


@router.post("/workbench/chats", tags=["workbench"])
def workbench_create_chat(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    c = container_of(request)
    title = str(payload.get("title") or "").strip() or None
    model_id = str(payload.get("model_id") or "").strip() or None
    model_uid = str(payload.get("model_uid") or "").strip() or None
    return c.workbench.create_chat_session(title, model_id, model_uid=model_uid)


@router.get("/workbench/chats/{session_id}", tags=["workbench"])
def workbench_get_chat(request: Request, session_id: str) -> dict[str, Any]:
    c = container_of(request)
    return c.workbench.get_chat_session(session_id)


@router.patch("/workbench/chats/{session_id}", tags=["workbench"])
def workbench_rename_chat(
    request: Request,
    session_id: str,
    payload: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    c = container_of(request)
    title = str(payload.get("title") or "").strip()
    return c.workbench.rename_chat_session(session_id, title)


@router.delete("/workbench/chats/{session_id}", tags=["workbench"])
def workbench_delete_chat(request: Request, session_id: str) -> dict[str, Any]:
    c = container_of(request)
    c.workbench.delete_chat_session(session_id)
    return {"deleted": True}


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
