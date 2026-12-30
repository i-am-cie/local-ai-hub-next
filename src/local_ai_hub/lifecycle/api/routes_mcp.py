"""MCP HTTP transport and configuration endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse, Response

from local_ai_hub.lifecycle.api.deps import container_of

router = APIRouter()


@router.post("/mcp", tags=["mcp"])
def mcp_rpc(request: Request, payload: Any = Body(...)) -> Response:
    c = container_of(request)
    response = c.mcp.handle_message(payload)
    if response is None:
        return Response(status_code=202, content=b"", media_type="application/json")
    return JSONResponse(content=response)


@router.get("/mcp/info", tags=["mcp"])
def mcp_info(request: Request) -> dict[str, Any]:
    c = container_of(request)
    base = str(request.base_url).rstrip("/")
    return {
        "server": c.mcp.info(),
        "endpoint": f"{base}/api/mcp",
        "tools": c.mcp.tools(),
        "config": {
            "http": {"url": f"{base}/api/mcp", "transport": "streamable-http (single JSON-RPC request per POST)"},
            "stdio": c.mcp.stdio_config(),
        },
        "write_access_enabled": bool(c.settings.effective_features().get("mcp_write_access", False)),
    }


@router.get("/mcp/config", tags=["mcp"])
def mcp_config(request: Request) -> dict[str, Any]:
    c = container_of(request)
    base = str(request.base_url).rstrip("/")
    return {
        "mcpServers": {
            "local-ai-hub": {
                "command": c.mcp.stdio_config()["command"],
                "args": c.mcp.stdio_config()["args"],
                "env": c.mcp.stdio_config()["env"],
            }
        },
        "http": {"url": f"{base}/api/mcp"},
        "write_access_enabled": bool(c.settings.effective_features().get("mcp_write_access", False)),
    }