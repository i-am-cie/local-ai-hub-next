"""Natural-language assistant API routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Request

from local_ai_hub.lifecycle.api.deps import container_of

router = APIRouter()


@router.get("/assistant/status", tags=["assistant"])
def assistant_status(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return c.assistant.status()


@router.post("/assistant/chat", tags=["assistant"])
def assistant_chat(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    c = container_of(request)
    return c.assistant.chat(payload)