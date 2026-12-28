"""Custom OpenAI-compatible model endpoint routes.

Manages third-party inference endpoints registered in the platform: CRUD,
health probe, enable/disable and preset export/import. Secrets are redacted by
the service layer; these routes never return a plaintext API key.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from local_ai_hub.lifecycle.api.deps import container_of
from local_ai_hub.lifecycle.services.endpoints import EndpointError, EndpointService

logger = logging.getLogger("local_ai_hub.lifecycle.endpoints")

router = APIRouter()


class EndpointCreate(BaseModel):
    name: str
    base_url: str
    protocol: str = "openai"
    api_key: str | None = None
    model: str = ""
    models: list[str] = Field(default_factory=list)
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True
    allow_remote: bool = False
    timeout_seconds: int = 5


class EndpointUpdate(BaseModel):
    name: str | None = None
    base_url: str | None = None
    protocol: str | None = None
    api_key: str | None = None
    model: str | None = None
    models: list[str] | None = None
    headers: dict[str, str] | None = None
    enabled: bool | None = None
    allow_remote: bool | None = None
    timeout_seconds: int | None = None


class EnabledRequest(BaseModel):
    enabled: bool


class PresetRequest(BaseModel):
    data: dict[str, Any]


class PresetExportRequest(BaseModel):
    include_secrets: bool = False


def _service(request: Request) -> EndpointService:
    return EndpointService(container_of(request).paths)


def _raise(exc: EndpointError) -> HTTPException:
    # EndpointError carries a curated Chinese domain message (no stack trace or
    # internal path); it is safe to echo. The detail is also logged server-side.
    message = str(exc)
    status = 404 if "不存在" in message else 400
    logger.warning("端点配置操作被拒绝：%s", message)
    return HTTPException(status_code=status, detail=message)


def _run(request: Request, fn: Callable[[], dict[str, Any]]) -> Any:
    """Run a service call, mapping curated domain errors and hiding raw exceptions."""

    try:
        return fn()
    except EndpointError as exc:
        raise _raise(exc) from exc
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - never echo the raw exception to the client
        logger.exception("端点接口内部错误：%s", request.url.path)
        return JSONResponse(
            status_code=500,
            content={
                "detail": "服务器内部错误，详情已写入本地日志",
                "error": {"code": "endpoint_internal_error"},
            },
        )


@router.get("/endpoints", tags=["endpoints"])
def list_endpoints(request: Request) -> dict[str, Any]:
    return _run(request, lambda: {"endpoints": _service(request).list_endpoints()})


@router.post("/endpoints", tags=["endpoints"])
def create_endpoint(request: Request, body: EndpointCreate) -> dict[str, Any]:
    return _run(request, lambda: {"endpoint": _service(request).add_endpoint(body.model_dump())})


@router.get("/endpoints/{endpoint_id}", tags=["endpoints"])
def get_endpoint(request: Request, endpoint_id: str) -> dict[str, Any]:
    return _run(request, lambda: {"endpoint": _service(request).get_endpoint(endpoint_id)})


@router.put("/endpoints/{endpoint_id}", tags=["endpoints"])
def update_endpoint(request: Request, endpoint_id: str, body: EndpointUpdate) -> dict[str, Any]:
    return _run(
        request,
        lambda: {"endpoint": _service(request).update_endpoint(endpoint_id, body.model_dump(exclude_none=True))},
    )


@router.delete("/endpoints/{endpoint_id}", tags=["endpoints"])
def remove_endpoint(request: Request, endpoint_id: str) -> dict[str, Any]:
    return _run(request, lambda: {"removed": _service(request).remove_endpoint(endpoint_id)})


@router.post("/endpoints/{endpoint_id}/probe", tags=["endpoints"])
def probe_endpoint(request: Request, endpoint_id: str) -> dict[str, Any]:
    return _run(request, lambda: {"probe": _service(request).probe(endpoint_id)})


@router.post("/endpoints/{endpoint_id}/enabled", tags=["endpoints"])
def set_endpoint_enabled(request: Request, endpoint_id: str, body: EnabledRequest) -> dict[str, Any]:
    return _run(request, lambda: {"endpoint": _service(request).set_enabled(endpoint_id, body.enabled)})


@router.post("/endpoints/preset/export", tags=["endpoints"])
def export_preset(request: Request, body: PresetExportRequest) -> dict[str, Any]:
    return _run(request, lambda: _service(request).export_preset(include_secrets=body.include_secrets))


@router.post("/endpoints/preset/validate", tags=["endpoints"])
def validate_preset(request: Request, body: PresetRequest) -> dict[str, Any]:
    return _run(request, lambda: _service(request).validate_preset(body.data))


@router.post("/endpoints/preset/import", tags=["endpoints"])
def import_preset(request: Request, body: PresetRequest, mode: str = "merge", dry_run: bool = False) -> dict[str, Any]:
    return _run(request, lambda: _service(request).import_preset(body.data, mode=mode, dry_run=dry_run))
