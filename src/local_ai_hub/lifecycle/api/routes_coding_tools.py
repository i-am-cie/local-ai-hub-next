"""Coding-tool integration routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from local_ai_hub.lifecycle.api.deps import container_of
from local_ai_hub.lifecycle.services.coding_tools import CodingToolsError

router = APIRouter()


class ConnectCodingToolRequest(BaseModel):
    tool_id: str
    model_alias: str | None = None


@router.get("/coding-tools", tags=["coding-tools"])
def coding_tools_overview(request: Request) -> dict[str, Any]:
    return container_of(request).coding_tools.overview()


@router.post("/coding-tools/apply", tags=["coding-tools"])
def coding_tools_apply(request: Request, body: ConnectCodingToolRequest) -> dict[str, Any]:
    try:
        return container_of(request).coding_tools.apply(body.tool_id, model_alias=body.model_alias)
    except CodingToolsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc