"""FastAPI application for Local AI Hub."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import APP_NAME, APP_VERSION, AppPaths
from .service import HubService

API_PREFIX = "/api/v1"
LOCAL_HOSTNAMES = ("127.0.0.1", "localhost", "::1")
MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _redact_hardware(hw: dict) -> dict:
    """Do not expose the machine hostname to browser clients."""

    redacted = dict(hw)
    if "hostname" in redacted:
        redacted["hostname"] = None
    return redacted


def _host_only(netloc: str) -> str:
    host = netloc.lower()
    if host.startswith("["):
        return host.split("]", 1)[0].lstrip("[")
    return host.rsplit(":", 1)[0] if ":" in host else host


def _validate_supabase_url(url: str) -> None:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not host:
        raise HTTPException(status_code=422, detail="url must start with http:// or https:// and include a host")
    if parsed.scheme == "http" and host not in LOCAL_HOSTNAMES:
        raise HTTPException(
            status_code=422,
            detail="Supabase URL must use https:// (http:// is only allowed for localhost)",
        )


class ScanRequest(BaseModel):
    roots: list[str] | None = Field(default=None, description="Optional explicit roots; omit to scan defaults")


class SupabaseSettingsRequest(BaseModel):
    url: str = Field(default="", description="Supabase project URL, e.g. https://xxxx.supabase.co")
    anon_key: str = Field(default="", description="Public anon key; leave empty to keep the saved key")
    auto_sync: bool | None = Field(default=None, description="Refresh catalog on startup")


def create_app(
    service: HubService | None = None,
    paths: AppPaths | None = None,
    auto_scan: bool = False,
    allowed_hosts: list[str] | None = None,
) -> FastAPI:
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
        TrustedHostMiddleware,
        allowed_hosts=allowed_hosts or list(LOCAL_HOSTNAMES),
    )

    @app.middleware("http")
    async def reject_cross_origin_writes(request: Request, call_next):
        # No CORS is enabled: same-origin only. Browser writes must carry a
        # same-origin Origin/Referer; DNS rebinding is blocked by TrustedHost.
        if request.method in MUTATING_METHODS:
            host_netloc = request.headers.get("host", "").lower()
            source = request.headers.get("origin") or request.headers.get("referer")
            if source:
                parsed = urlsplit(source)
                same_origin = (
                    parsed.scheme in {"http", "https"}
                    and parsed.netloc.lower() == host_netloc
                    and (parsed.hostname or "").lower() in LOCAL_HOSTNAMES
                )
                if not same_origin:
                    return JSONResponse(status_code=403, content={"detail": "Cross-origin write request rejected"})
        return await call_next(request)

    def get_service() -> HubService:
        return app.state.service

    @app.get("/api/health", tags=["system"])
    def health() -> dict:
        return {"status": "ok", "app": APP_NAME, "version": APP_VERSION}

    @app.get(f"{API_PREFIX}/dashboard", tags=["system"])
    def dashboard() -> dict:
        data = get_service().dashboard()
        data["hardware"] = _redact_hardware(data["hardware"])
        return data

    @app.get(f"{API_PREFIX}/hardware", tags=["hardware"])
    def hardware(refresh: bool = Query(default=False)) -> dict:
        return _redact_hardware(get_service().hardware(refresh=refresh))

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
        if roots:
            allowed_roots = [Path(p).resolve() for p in svc.configured_roots()]
            for raw in roots:
                requested = Path(raw).expanduser().resolve()
                if not any(requested == base or base in requested.parents for base in allowed_roots):
                    raise HTTPException(
                        status_code=403,
                        detail=(
                            "roots must be inside configured model roots "
                            "(set LAH_MODEL_ROOTS or local_overrides.json); arbitrary HTTP roots are not allowed"
                        ),
                    )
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
        if payload.url:
            _validate_supabase_url(payload.url)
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