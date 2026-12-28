"""Shared FastAPI error handling for the lifecycle REST routers.

Both the standalone lifecycle app (``local_ai_hub.lifecycle.main``) and the
default ``local-ai-hub serve`` app (``local_ai_hub.api``) mount the lifecycle
routers, so they must expose identical HTTP status mappings for service-layer
exceptions.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from local_ai_hub.drama.models import DramaError, DramaNotFound, DramaStateError, DramaValidationError
from local_ai_hub.lifecycle.core.catalog import CatalogError
from local_ai_hub.lifecycle.deploy.context import DeployError
from local_ai_hub.lifecycle.deploy.engine import DeploymentConflict, DeploymentStateError
from local_ai_hub.lifecycle.services.assistant import AssistantDisabled
from local_ai_hub.lifecycle.services.settings_service import SettingsError
from local_ai_hub.lifecycle.services.skill_registry import (
    SkillDisabled,
    SkillError,
    SkillNotFound,
    SkillValidationError,
)


def register_lifecycle_exception_handlers(app: FastAPI) -> None:
    """Register the lifecycle API exception handlers on ``app``."""

    @app.exception_handler(KeyError)
    async def _key_error(_: Request, exc: KeyError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc).strip("'\"")})

    @app.exception_handler(DeploymentConflict)
    async def _deploy_conflict(_: Request, exc: DeploymentConflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(DeploymentStateError)
    async def _deploy_state(_: Request, exc: DeploymentStateError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(AssistantDisabled)
    async def _assistant_disabled(_: Request, exc: AssistantDisabled) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(DeployError)
    async def _deploy_error(_: Request, exc: DeployError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(SettingsError)
    async def _settings_error(_: Request, exc: SettingsError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(SkillNotFound)
    async def _skill_not_found(_: Request, exc: SkillNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(SkillDisabled)
    async def _skill_disabled(_: Request, exc: SkillDisabled) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(SkillValidationError)
    async def _skill_validation(_: Request, exc: SkillValidationError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(SkillError)
    async def _skill_error(_: Request, exc: SkillError) -> JSONResponse:
        return JSONResponse(status_code=500, content={"detail": str(exc)})

    @app.exception_handler(CatalogError)
    async def _catalog_error(_: Request, exc: CatalogError) -> JSONResponse:
        return JSONResponse(status_code=500, content={"detail": str(exc)})

    # ------------------------------------------------------------ drama errors
    def _drama_body(code: str, message: str) -> dict[str, Any]:
        return {"detail": message, "error": {"code": code, "message": message}}

    @app.exception_handler(DramaNotFound)
    async def _drama_not_found(_: Request, exc: DramaNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content=_drama_body("drama_not_found", str(exc)))

    @app.exception_handler(DramaValidationError)
    async def _drama_validation(_: Request, exc: DramaValidationError) -> JSONResponse:
        return JSONResponse(status_code=400, content=_drama_body("drama_validation_error", str(exc)))

    @app.exception_handler(DramaStateError)
    async def _drama_state(_: Request, exc: DramaStateError) -> JSONResponse:
        return JSONResponse(status_code=409, content=_drama_body("drama_state_error", str(exc)))

    @app.exception_handler(DramaError)
    async def _drama_error(_: Request, exc: DramaError) -> JSONResponse:
        return JSONResponse(status_code=400, content=_drama_body("drama_error", str(exc)))
