"""FastAPI application factory for Local AI Hub."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from local_ai_hub.lifecycle.api import ALL_ROUTERS
from local_ai_hub.lifecycle.config import APP_NAME, APP_VERSION
from local_ai_hub.lifecycle.container import AppContainer, get_container
from local_ai_hub.lifecycle.core.catalog import CatalogError
from local_ai_hub.lifecycle.deploy.context import DeployError
from local_ai_hub.lifecycle.deploy.engine import DeploymentConflict
from local_ai_hub.lifecycle.services.assistant import AssistantDisabled
from local_ai_hub.lifecycle.services.settings_service import SettingsError
from local_ai_hub.lifecycle.services.skill_registry import (
    SkillDisabled,
    SkillError,
    SkillNotFound,
    SkillValidationError,
)


def create_app(container: AppContainer | None = None) -> FastAPI:
    owned = container is None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        if owned:
            try:
                app.state.container.close()
            except Exception:  # noqa: BLE001
                pass

    app = FastAPI(
        title=f"{APP_NAME} API",
        description="本地 AI 模型自动部署与全生命周期管理平台 API",
        version=APP_VERSION,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.container = container or get_container()

    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    for router in ALL_ROUTERS:
        app.include_router(router, prefix="/api")

    # ------------------------------------------------------- error handling
    @app.exception_handler(KeyError)
    async def _key_error(_: Request, exc: KeyError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc).strip("'\"")})

    @app.exception_handler(DeploymentConflict)
    async def _deploy_conflict(_: Request, exc: DeploymentConflict) -> JSONResponse:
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

    # ---------------------------------------------------------- static web
    web_dir = app.state.container.paths.web_dir
    if web_dir.is_dir() and (web_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")

    return app


def app_info() -> dict[str, Any]:  # pragma: no cover - convenience for tooling
    return {"name": APP_NAME, "version": APP_VERSION}