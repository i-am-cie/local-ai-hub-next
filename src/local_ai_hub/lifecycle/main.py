"""FastAPI application factory for Local AI Hub."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from local_ai_hub.http_security import install_security, resolve_token
from local_ai_hub.lifecycle.api import ALL_ROUTERS
from local_ai_hub.lifecycle.api.wiring import register_lifecycle_exception_handlers
from local_ai_hub.lifecycle.config import APP_NAME, APP_VERSION
from local_ai_hub.lifecycle.container import AppContainer, get_container


def create_app(
    container: AppContainer | None = None,
    *,
    allowed_hosts: Sequence[str] | None = None,
    auth_token: str | None = None,
) -> FastAPI:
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

    # Shared Host allowlist / token gate / same-origin write guard / security
    # headers / body cap, matching the default ``api`` app.
    try:
        settings_service = app.state.container.settings
        settings_snapshot = settings_service.get()
    except Exception:  # noqa: BLE001 - settings read failure must not block startup
        settings_service = None
        settings_snapshot = None
    expected_token = resolve_token(auth_token, settings=settings_snapshot)
    if not expected_token and owned and settings_service is not None:
        # Production default: always require a locally generated, privately
        # persisted token (explicit CLI / LAH_API_TOKEN still take precedence).
        with contextlib.suppress(Exception):
            expected_token = str(settings_service.ensure_local_api_token().get("token") or "")
    install_security(
        app,
        allowed_hosts=allowed_hosts,
        expected_token=expected_token,
        docs_paths=("/api/docs",),
    )

    for router in ALL_ROUTERS:
        app.include_router(router, prefix="/api")

    # ------------------------------------------------------- error handling
    register_lifecycle_exception_handlers(app)

    # ---------------------------------------------------------- static web
    web_dir = app.state.container.paths.web_dir
    if web_dir.is_dir() and (web_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")

    return app


def app_info() -> dict[str, Any]:  # pragma: no cover - convenience for tooling
    return {"name": APP_NAME, "version": APP_VERSION}