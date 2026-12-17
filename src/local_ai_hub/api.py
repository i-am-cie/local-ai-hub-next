"""FastAPI application for Local AI Hub."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import APP_NAME, APP_VERSION, AppPaths
from .service import HubService

API_PREFIX = "/api/v1"


class ScanRequest(BaseModel):
    roots: list[str] | None = Field(default=None, description="Optional explicit roots; omit to scan defaults")


class SupabaseSettingsRequest(BaseModel):
    url: str = Field(default="", description="Supabase project URL, e.g. https://xxxx.supabase.co")
    anon_key: str = Field(default="", description="Public anon key; leave empty to keep the saved key")
    auto_sync: bool | None = Field(default=None, description="Refresh catalog on startup")


def create_app(service: HubService | None = None, paths: AppPaths | None = None, auto_scan: bool = False) -> FastAPI:
    svc = service or HubService(paths=paths, auto_scan=auto_scan)
    app = FastAPI(
        title=APP_NAME,
        version=APP_VERSION,
        description="本地 AI 模型目录、硬件适配与四档位（轻松 / 中等 / 吃力 / 榨干）配置推荐 API。",
        docs_url="/docs",
        redoc_url="/redoc",
    )
    app.state.service = svc
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def get_service() -> HubService:
        return app.state.service

    @app.get("/api/health", tags=["system"])
    def health() -> dict:
        return {"status": "ok", "app": APP_NAME, "version": APP_VERSION}

    @app.get(f"{API_PREFIX}/dashboard", tags=["system"])
    def dashboard() -> dict:
        return get_service().dashboard()

    @app.get(f"{API_PREFIX}/hardware", tags=["hardware"])
    def hardware(refresh: bool = Query(default=False)) -> dict:
        return get_service().hardware(refresh=refresh)

    @app.get(f"{API_PREFIX}/environment", tags=["hardware"])
    def environment(refresh: bool = Query(default=False)) -> dict:
        return get_service().environment(refresh=refresh)

    @app.get(f"{API_PREFIX}/catalog", tags=["catalog"])
    def catalog() -> dict:
        return get_service().catalog.stats()

    @app.post(f"{API_PREFIX}/catalog/sync", tags=["catalog"])
    def sync_catalog(force: bool = Query(default=False)) -> dict:
        return get_service().sync_catalog(force=force)

    @app.get(f"{API_PREFIX}/catalog/status", tags=["catalog"])
    def catalog_status() -> dict:
        return get_service().sync_status()

    @app.get(f"{API_PREFIX}/models", tags=["catalog"])
    def models(
        category: str | None = Query(default=None),
        q: str | None = Query(default=None, description="Full-text filter over name, vendor, tags"),
        runtime: str | None = Query(default=None),
        tier: str | None = Query(default=None),
        installed_only: bool = Query(default=False),
    ) -> dict:
        if category and category not in {c["id"] for c in get_service().catalog.categories()}:
            raise HTTPException(status_code=404, detail=f"Unknown category: {category}")
        return get_service().list_models(
            category=category,
            query=q,
            runtime=runtime,
            tier=tier,
            installed_only=installed_only,
        )

    @app.get(f"{API_PREFIX}/models/{{model_id}}", tags=["catalog"])
    def model_detail(model_id: str) -> dict:
        model = get_service().get_model(model_id)
        if model is None:
            raise HTTPException(status_code=404, detail=f"Unknown model: {model_id}")
        return model

    @app.get(f"{API_PREFIX}/tiers", tags=["tiers"])
    def tiers() -> dict:
        return get_service().tiers()

    @app.get(f"{API_PREFIX}/tiers/{{tier_id}}", tags=["tiers"])
    def tier_detail(tier_id: str) -> dict:
        try:
            return get_service().tier(tier_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get(f"{API_PREFIX}/local-models", tags=["scanner"])
    def local_models() -> dict:
        return get_service().local_inventory()

    @app.post(f"{API_PREFIX}/local-models/scan", tags=["scanner"])
    def scan_local(payload: ScanRequest | None = None) -> dict:
        svc = get_service()
        roots = payload.roots if payload else None
        svc.scan_local(roots=roots)
        return svc.local_inventory()

    @app.get(f"{API_PREFIX}/recommendations/new", tags=["recommendations"])
    def new_recommendations() -> dict:
        return get_service().new_model_recommendations()

    @app.get(f"{API_PREFIX}/settings", tags=["settings"])
    def settings() -> dict:
        return get_service().sync_status()

    @app.put(f"{API_PREFIX}/settings/supabase", tags=["settings"])
    def update_supabase(payload: SupabaseSettingsRequest) -> dict:
        if payload.url and not payload.url.startswith(("http://", "https://")):
            raise HTTPException(status_code=422, detail="url must start with http:// or https://")
        return get_service().update_supabase_config(
            url=payload.url or None,
            anon_key=payload.anon_key or None,
            auto_sync=payload.auto_sync,
        )

    static_dir: Path = svc.paths.static_dir
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            return FileResponse(static_dir / "index.html")

    return app


def app_factory() -> FastAPI:  # uvicorn local_ai_hub.api:app_factory --factory
    return create_app()