"""External (upstream) MCP server bridge routes: manage & proxy third-party MCP servers such as blender-mcp."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from local_ai_hub.lifecycle.api.deps import container_of
from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.services.external_mcp import ExternalMcpError

router = APIRouter()

_WRITE_DISABLED_MESSAGE = "写操作已被禁用：请在设置的 MCP 功能开关中开启「MCP 写访问权限」（mcp_write_access）。"


def _require_mcp_write_access(c: AppContainer) -> None:
    """Gate mutating / tool-executing routes behind the ``mcp_write_access`` feature."""

    if not bool(c.settings.effective_features().get("mcp_write_access", False)):
        raise HTTPException(status_code=403, detail=_WRITE_DISABLED_MESSAGE)


class DiscoverRequest(BaseModel):
    probe: bool = True


class AddExternalMcpServerRequest(BaseModel):
    name: str
    id: str | None = None
    transport: str = "http"
    url: str | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    probe: bool = True
    enabled: bool = True


class EnabledRequest(BaseModel):
    enabled: bool = True


class BlockedToolsRequest(BaseModel):
    tools: list[str] = Field(default_factory=list)


class CallExternalToolRequest(BaseModel):
    server_id: str | None = None
    tool: str = ""
    arguments: dict[str, Any] = Field(default_factory=dict)
    qualified_name: str | None = None


def _bad_request(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/external-mcp", tags=["external-mcp"])
def external_mcp_overview(request: Request) -> dict[str, Any]:
    return container_of(request).external_mcp.overview()


@router.get("/external-mcp/status", tags=["external-mcp"])
def external_mcp_status(request: Request) -> dict[str, Any]:
    return container_of(request).external_mcp.status()


@router.get("/external-mcp/ports", tags=["external-mcp"])
def external_mcp_ports(request: Request) -> dict[str, Any]:
    svc = container_of(request).external_mcp
    return {"ports": svc.ports(), "local_candidates": svc.local_candidates()}


@router.post("/external-mcp/discover", tags=["external-mcp"])
def external_mcp_discover(request: Request, body: DiscoverRequest | None = None) -> dict[str, Any]:
    body = body or DiscoverRequest()
    c = container_of(request)
    _require_mcp_write_access(c)
    svc = c.external_mcp
    try:
        result = svc.discover()
        probed: list[dict[str, Any]] = []
        if body.probe:
            targets = [str(a.get("id")) for a in result.get("added") or []] + list(result.get("updated") or [])
            for sid in targets:
                probed.append(svc.probe(sid))
        return {"discover": result, "probed": probed, "overview": svc.overview()}
    except ExternalMcpError as exc:
        raise _bad_request(exc) from exc


@router.post("/external-mcp/servers", tags=["external-mcp"])
def external_mcp_add_server(request: Request, body: AddExternalMcpServerRequest) -> dict[str, Any]:
    c = container_of(request)
    _require_mcp_write_access(c)
    svc = c.external_mcp
    payload = {
        "id": body.id or "",
        "name": body.name,
        "transport": body.transport,
        "url": body.url or "",
        "command": body.command or "",
        "args": body.args,
        "env": body.env,
        "cwd": body.cwd or "",
        "enabled": body.enabled,
    }
    try:
        entry = svc.add_server(payload)
        probe = svc.probe(str(entry["id"])) if body.probe else None
        return {"server": entry, "probe": probe, "overview": svc.overview()}
    except ExternalMcpError as exc:
        raise _bad_request(exc) from exc


@router.delete("/external-mcp/servers/{server_id}", tags=["external-mcp"])
def external_mcp_remove_server(request: Request, server_id: str) -> dict[str, Any]:
    c = container_of(request)
    _require_mcp_write_access(c)
    svc = c.external_mcp
    try:
        removed = svc.remove_server(server_id)
    except ExternalMcpError as exc:
        raise _bad_request(exc) from exc
    return {"removed": removed.get("removed"), "overview": svc.overview()}


@router.post("/external-mcp/servers/{server_id}/probe", tags=["external-mcp"])
def external_mcp_probe_server(request: Request, server_id: str) -> dict[str, Any]:
    c = container_of(request)
    _require_mcp_write_access(c)
    svc = c.external_mcp
    try:
        result = svc.probe(server_id)
    except ExternalMcpError as exc:
        raise _bad_request(exc) from exc
    return {"probe": result, "overview": svc.overview()}


@router.post("/external-mcp/servers/{server_id}/enabled", tags=["external-mcp"])
def external_mcp_set_enabled(request: Request, server_id: str, body: EnabledRequest) -> dict[str, Any]:
    c = container_of(request)
    _require_mcp_write_access(c)
    svc = c.external_mcp
    try:
        svc.set_enabled(server_id, body.enabled)
    except ExternalMcpError as exc:
        raise _bad_request(exc) from exc
    return {"overview": svc.overview()}


@router.post("/external-mcp/servers/{server_id}/blocked", tags=["external-mcp"])
def external_mcp_set_blocked(request: Request, server_id: str, body: BlockedToolsRequest) -> dict[str, Any]:
    c = container_of(request)
    _require_mcp_write_access(c)
    svc = c.external_mcp
    try:
        svc.set_blocked_tools(server_id, body.tools)
    except ExternalMcpError as exc:
        raise _bad_request(exc) from exc
    return {"overview": svc.overview()}


@router.get("/external-mcp/tools", tags=["external-mcp"])
def external_mcp_list_tools(request: Request, server_id: str | None = None) -> dict[str, Any]:
    svc = container_of(request).external_mcp
    return {"tools": svc.list_tools(server_id), "overview": svc.overview()}


@router.post("/external-mcp/call", tags=["external-mcp"])
def external_mcp_call(request: Request, body: CallExternalToolRequest) -> dict[str, Any]:
    c = container_of(request)
    _require_mcp_write_access(c)
    svc = c.external_mcp
    try:
        if body.qualified_name:
            result = svc.call_qualified(body.qualified_name, body.arguments)
        else:
            if not body.server_id:
                raise ExternalMcpError("call 需要 server_id + tool，或直接提供 qualified_name（ext__<服务器>__<工具>）")
            result = svc.call_tool(body.server_id, body.tool, body.arguments)
    except ExternalMcpError as exc:
        raise _bad_request(exc) from exc
    return {"result": result}