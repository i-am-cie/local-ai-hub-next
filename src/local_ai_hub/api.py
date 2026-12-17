"""FastAPI application for Local AI Hub."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .catalog import RUNTIME_IDS, TIER_IDS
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


CSP_HEADER = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
)
# Swagger UI / ReDoc bootstrap with an inline <script> tag; their static assets
# are still served from /static/vendor (no external CDN origins are allowed).
DOCS_CSP_HEADER = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
)


def _host_allowed(hostname: str, patterns: Sequence[str]) -> bool:
    """Exact hostname match only; wildcards are deliberately not accepted."""

    host = (hostname or "").strip("[]").lower()
    if not host:
        return False
    for raw in patterns:
        pattern = str(raw or "").strip().strip("[]").lower()
        if not pattern or "*" in pattern or "?" in pattern:
            continue
        if host == pattern:
            return True
    return False


def _validate_supabase_url(url: str) -> None:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not host:
        raise HTTPException(status_code=422, detail="url must start with http:// or https:// and include a host")
    if parsed.username or parsed.password:
        raise HTTPException(status_code=422, detail="Supabase URL must not include credentials")
    if parsed.scheme == "http" and host not in LOCAL_HOSTNAMES:
        raise HTTPException(
            status_code=422,
            detail="Supabase URL must use https:// (http:// is only allowed for localhost)",
        )
    is_supabase_host = host == "supabase.co" or host.endswith(".supabase.co")
    allow_custom = os.environ.get("LAH_ALLOW_CUSTOM_SUPABASE", "").strip().lower() in {"1", "true", "yes", "on"}
    if not is_supabase_host and host not in LOCAL_HOSTNAMES and not allow_custom:
        raise HTTPException(
            status_code=422,
            detail=(
                "Supabase URL host must be *.supabase.co (or localhost); "
                "set LAH_ALLOW_CUSTOM_SUPABASE=1 to explicitly allow a self-hosted host"
            ),
        )


class ApiModel(BaseModel):
    """Extensible response model: documented core fields + preserved extras."""

    model_config = ConfigDict(extra="allow")


class HealthResponse(ApiModel):
    status: str
    app: str | None = None
    version: str | None = None


class ModelFit(ApiModel):
    fit: str | None = None
    fit_label: str | None = None
    usable: bool | None = None
    required_gb: float | None = None
    usable_memory_gb: float | None = None
    vram_cap_gb: float | None = None
    ram_offload_gb: float | None = None
    disk_stream_gb: float | None = None
    needs_offload: bool | None = None
    uses_disk_streaming: bool | None = None
    cpu_only: bool | None = None
    disk_mount: str | None = None
    disk_free_gb: float | None = None
    evaluated_in_tier: str | None = None
    fit_by_tier: dict[str, Any] = Field(default_factory=dict)
    requirements: dict[str, Any] = Field(default_factory=dict)
    below_min_requirements: list[str] = Field(default_factory=list)
    below_recommended_requirements: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class LocalModelInfo(ApiModel):
    installed: bool | None = None
    size_gb: float | None = None
    paths: list[str] = Field(default_factory=list)
    matched_files: list[str] = Field(default_factory=list)


class ModelView(ApiModel):
    id: str
    name: str
    category: str
    vendor: str | None = None
    release: str | None = None
    quant: str | None = None
    size_gb: float | None = None
    runtime: str | None = None
    license: str | None = None
    source_url: str | None = None
    tier_tags: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    highlights: list[str] = Field(default_factory=list)
    installed: bool = False
    downloadable: bool = True
    is_new: bool = False
    local: LocalModelInfo | None = None
    fit: ModelFit | None = None
    fit_by_tier: dict[str, Any] = Field(default_factory=dict)
    launch: list[str] = Field(default_factory=list)


class ModelsResponse(ApiModel):
    catalog_version: int | None = None
    catalog_updated_at: str | None = None
    count: int | None = None
    models: list[ModelView] = Field(default_factory=list)


class TierPlan(ApiModel):
    tier: dict[str, Any] = Field(default_factory=dict)
    categories: list[dict[str, Any]] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)
    hardware_profile: dict[str, Any] = Field(default_factory=dict)
    all_local_roster: list[dict[str, Any]] = Field(default_factory=list)
    chosen_model_ids: list[str] = Field(default_factory=list)
    all_local_total_gb: float | None = None


class TiersResponse(ApiModel):
    tiers: list[TierPlan] = Field(default_factory=list)


class HardwareResponse(ApiModel):
    captured_at: str | None = None
    hostname: str | None = None
    cpu: dict[str, Any] = Field(default_factory=dict)
    memory: dict[str, Any] = Field(default_factory=dict)
    gpus: list[dict[str, Any]] = Field(default_factory=list)
    disks: list[dict[str, Any]] = Field(default_factory=list)
    data_disk: dict[str, Any] | None = None
    model_disk: dict[str, Any] | None = None
    model_disk_source: str | None = None
    model_disk_root: str | None = None
    model_disk_note: str | None = None
    accelerator: dict[str, Any] = Field(default_factory=dict)
    profile: dict[str, Any] = Field(default_factory=dict)


class EnvironmentResponse(ApiModel):
    accelerator: dict[str, Any] = Field(default_factory=dict)
    tools: list[dict[str, Any]] = Field(default_factory=list)
    ready_count: int | None = None


class DashboardResponse(ApiModel):
    app: dict[str, Any] = Field(default_factory=dict)
    hardware: HardwareResponse
    environment: dict[str, Any] = Field(default_factory=dict)
    tiers: list[TierPlan] = Field(default_factory=list)
    planning_basis: dict[str, Any] = Field(default_factory=dict)


class CatalogStatsResponse(ApiModel):
    version: int | None = None
    updated_at: str | None = None
    total: int | None = None


class SyncResponse(ApiModel):
    status: str | None = None
    updated: bool | None = None
    message: str | None = None
    local_version: int | None = None
    remote_version: int | None = None
    local_updated_at: str | None = None


class SettingsResponse(ApiModel):
    configured: bool | None = None
    url: str | None = None
    anon_key_masked: str | None = None
    auto_sync: bool | None = None


class LocalInventoryResponse(ApiModel):
    count: int | None = None
    total_size_gb: float | None = None
    truncated: bool | None = None
    installed_models: list[dict[str, Any]] = Field(default_factory=list)
    unmatched: list[dict[str, Any]] = Field(default_factory=list)


class RecommendationsResponse(ApiModel):
    catalog_version: int | None = None
    cutoff_month: str | None = None
    count: int | None = None
    items: list[dict[str, Any]] = Field(default_factory=list)


class ScanRequest(BaseModel):
    roots: list[str] | None = Field(default=None, description="Optional explicit roots; omit to scan defaults")


class SupabaseSettingsRequest(BaseModel):
    url: str = Field(default="", description="Supabase project URL, e.g. https://xxxx.supabase.co")
    anon_key: str = Field(default="", description="Public anon key; leave empty to keep the saved key")
    clear_anon_key: bool = Field(default=False, description="Explicitly remove the saved anon key")
    clear_url: bool = Field(default=False, description="Explicitly remove the saved Supabase URL")
    auto_sync: bool | None = Field(default=None, description="Refresh catalog on startup")


def create_app(
    service: HubService | None = None,
    paths: AppPaths | None = None,
    auto_scan: bool = False,
    allowed_hosts: list[str] | None = None,
) -> FastAPI:
    svc = service or HubService(paths=paths, auto_scan=auto_scan)
    host_allowlist = [h for h in (allowed_hosts or LOCAL_HOSTNAMES) if str(h or "").strip() and str(h).strip() != "*"]
    if not host_allowlist:
        host_allowlist = list(LOCAL_HOSTNAMES)
    app = FastAPI(
        title=APP_NAME,
        version=APP_VERSION,
        description="本地 AI 模型目录、硬件适配与四档位（轻松 / 中等 / 吃力 / 榨干）配置推荐 API。",
        docs_url=None,
        redoc_url=None,
    )
    app.state.service = svc
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=host_allowlist)

    @app.get("/docs", include_in_schema=False)
    def swagger_ui():
        return get_swagger_ui_html(
            openapi_url=app.openapi_url or "/openapi.json",
            title=f"{APP_NAME} - Swagger UI",
            swagger_js_url="/static/vendor/swagger-ui-bundle.js",
            swagger_css_url="/static/vendor/swagger-ui.css",
            swagger_favicon_url="/static/vendor/favicon-32x32.png",
        )

    @app.get("/redoc", include_in_schema=False)
    def redoc_ui():
        return get_redoc_html(
            openapi_url=app.openapi_url or "/openapi.json",
            title=f"{APP_NAME} - ReDoc",
            redoc_js_url="/static/vendor/redoc.standalone.js",
            redoc_favicon_url="/static/vendor/favicon-32x32.png",
            with_google_fonts=False,
        )

    @app.middleware("http")
    async def reject_cross_origin_writes(request: Request, call_next):
        # No CORS is enabled: same-origin only. Browser writes must carry an
        # Origin/Referer whose netloc matches Host and whose hostname is in the
        # configured allowlist (loopback plus explicitly allowed LAN hosts).
        # Missing headers are rejected too so a cross-site form/fetch can never
        # bypass the check by omitting them.
        if request.method in MUTATING_METHODS:
            host_netloc = request.headers.get("host", "").strip().lower()
            host_hostname = urlsplit(f"//{host_netloc}").hostname or ""
            source = request.headers.get("origin") or request.headers.get("referer")
            if not source:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Write request requires a same-origin Origin or Referer header"},
                )
            parsed = urlsplit(source)
            origin_hostname = parsed.hostname or ""
            same_origin = (
                parsed.scheme in {"http", "https"}
                and parsed.netloc.lower() == host_netloc
                and _host_allowed(origin_hostname, host_allowlist)
                and _host_allowed(host_hostname, host_allowlist)
            )
            if not same_origin:
                return JSONResponse(status_code=403, content={"detail": "Cross-origin write request rejected"})
        response = await call_next(request)
        is_docs = request.url.path in {"/docs", "/redoc"}
        response.headers.setdefault("Content-Security-Policy", DOCS_CSP_HEADER if is_docs else CSP_HEADER)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if not request.url.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    def get_service() -> HubService:
        return app.state.service

    @app.get("/api/health", tags=["system"], response_model=HealthResponse)
    def health() -> dict:
        return {"status": "ok", "app": APP_NAME, "version": APP_VERSION}

    @app.get(f"{API_PREFIX}/dashboard", tags=["system"], response_model=DashboardResponse)
    def dashboard() -> dict:
        data = get_service().dashboard()
        data["hardware"] = _redact_hardware(data["hardware"])
        return data

    @app.get(f"{API_PREFIX}/hardware", tags=["hardware"], response_model=HardwareResponse)
    def hardware(refresh: bool = Query(default=False)) -> dict:
        return _redact_hardware(get_service().hardware(refresh=refresh))

    @app.get(f"{API_PREFIX}/environment", tags=["hardware"], response_model=EnvironmentResponse)
    def environment(refresh: bool = Query(default=False)) -> dict:
        return get_service().environment(refresh=refresh)

    @app.get(f"{API_PREFIX}/catalog", tags=["catalog"], response_model=CatalogStatsResponse)
    def catalog() -> dict:
        return get_service().catalog.stats()

    @app.post(f"{API_PREFIX}/catalog/sync", tags=["catalog"], response_model=SyncResponse)
    def sync_catalog(force: bool = Query(default=False)) -> dict:
        return get_service().sync_catalog(force=force)

    @app.get(f"{API_PREFIX}/catalog/status", tags=["catalog"], response_model=SettingsResponse)
    def catalog_status() -> dict:
        return get_service().sync_status()

    @app.get(f"{API_PREFIX}/models", tags=["catalog"], response_model=ModelsResponse)
    def models(
        category: str | None = Query(default=None),
        q: str | None = Query(default=None, description="Full-text filter over name, vendor, tags"),
        runtime: str | None = Query(default=None),
        tier: str | None = Query(default=None),
        installed_only: bool = Query(default=False),
    ) -> dict:
        if category and category not in {c["id"] for c in get_service().catalog.categories()}:
            raise HTTPException(status_code=404, detail=f"Unknown category: {category}")
        if runtime and runtime not in RUNTIME_IDS:
            raise HTTPException(status_code=422, detail=f"Unknown runtime: {runtime}")
        if tier and tier not in TIER_IDS:
            raise HTTPException(status_code=422, detail=f"Unknown tier: {tier}")
        return get_service().list_models(
            category=category,
            query=q,
            runtime=runtime,
            tier=tier,
            installed_only=installed_only,
        )

    @app.get(f"{API_PREFIX}/models/{{model_id}}", tags=["catalog"], response_model=ModelView)
    def model_detail(model_id: str) -> dict:
        model = get_service().get_model(model_id)
        if model is None:
            raise HTTPException(status_code=404, detail=f"Unknown model: {model_id}")
        return model

    @app.get(f"{API_PREFIX}/tiers", tags=["tiers"], response_model=TiersResponse)
    def tiers() -> dict:
        return get_service().tiers()

    @app.get(f"{API_PREFIX}/tiers/{{tier_id}}", tags=["tiers"], response_model=TierPlan)
    def tier_detail(tier_id: str) -> dict:
        if tier_id not in TIER_IDS:
            raise HTTPException(status_code=404, detail=f"Unknown tier: {tier_id}")
        return get_service().tier(tier_id)

    @app.get(f"{API_PREFIX}/local-models", tags=["scanner"], response_model=LocalInventoryResponse)
    def local_models(
        include_items: bool = Query(default=False, description="Include full scanned items array"),
    ) -> dict:
        data = get_service().local_inventory()
        if not include_items:
            data.pop("items", None)
        return data

    @app.post(f"{API_PREFIX}/local-models/scan", tags=["scanner"], response_model=LocalInventoryResponse)
    def scan_local(payload: ScanRequest | None = None) -> dict:
        svc = get_service()
        roots = payload.roots if payload else None
        if roots is not None and len(roots) == 0:
            raise HTTPException(
                status_code=422,
                detail="roots must not be empty; omit 'roots' to scan configured/default roots",
            )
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
        # Partial HTTP scans are previews without overwriting the full cache.
        return svc.scan_local(roots=roots, persist=not bool(roots))

    @app.get(f"{API_PREFIX}/recommendations/new", tags=["recommendations"], response_model=RecommendationsResponse)
    def new_recommendations() -> dict:
        return get_service().new_model_recommendations()

    @app.get(f"{API_PREFIX}/settings", tags=["settings"], response_model=SettingsResponse)
    def settings() -> dict:
        return get_service().sync_status()

    @app.put(f"{API_PREFIX}/settings/supabase", tags=["settings"], response_model=SettingsResponse)
    def update_supabase(payload: SupabaseSettingsRequest) -> dict:
        url = payload.url.strip()
        if payload.clear_url and url:
            raise HTTPException(status_code=422, detail="Cannot provide both url and clear_url=true")
        if url:
            _validate_supabase_url(url)
        return get_service().update_supabase_config(
            url=url or None,
            anon_key=payload.anon_key or None,
            auto_sync=payload.auto_sync,
            clear_anon_key=payload.clear_anon_key,
            clear_url=payload.clear_url,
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
