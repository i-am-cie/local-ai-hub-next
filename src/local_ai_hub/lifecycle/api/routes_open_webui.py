"""Open WebUI compatibility bridge routes: status, config, bridge toggle and probe.

The service layer owns persistence, token redaction and the loopback-only
bridge. These routes never expose the full bridge token; read responses carry
only a last-four hint.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from local_ai_hub.lifecycle.api.deps import container_of
from local_ai_hub.lifecycle.services.open_webui import OpenWebUiError

router = APIRouter()


class OpenWebUiConfigRequest(BaseModel):
    frontend_url: str | None = None
    port: int | None = None
    enabled: bool | None = None


class OpenWebUiTestRequest(BaseModel):
    frontend_url: str | None = None


def _service(request: Request) -> Any:
    return container_of(request).open_webui


def _bad_request(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/open-webui/status", tags=["open-webui"])
def open_webui_status(request: Request) -> dict[str, Any]:
    return _service(request).status()


@router.post("/open-webui/config", tags=["open-webui"])
def open_webui_save_config(request: Request, body: OpenWebUiConfigRequest) -> dict[str, Any]:
    try:
        config = _service(request).save_config(
            frontend_url=body.frontend_url,
            port=body.port,
            enabled=body.enabled,
        )
    except OpenWebUiError as exc:
        raise _bad_request(exc) from exc
    return {"config": config}


@router.post("/open-webui/bridge/start", tags=["open-webui"])
def open_webui_bridge_start(request: Request) -> dict[str, Any]:
    try:
        return {"status": _service(request).start_bridge()}
    except OpenWebUiError as exc:
        raise _bad_request(exc) from exc


@router.post("/open-webui/bridge/stop", tags=["open-webui"])
def open_webui_bridge_stop(request: Request) -> dict[str, Any]:
    try:
        return {"status": _service(request).stop_bridge()}
    except OpenWebUiError as exc:
        raise _bad_request(exc) from exc


@router.post("/open-webui/test", tags=["open-webui"])
def open_webui_test_frontend(request: Request, body: OpenWebUiTestRequest | None = None) -> dict[str, Any]:
    frontend_url = body.frontend_url if body else None
    try:
        return {"probe": _service(request).test_frontend(frontend_url=frontend_url)}
    except OpenWebUiError as exc:
        raise _bad_request(exc) from exc
