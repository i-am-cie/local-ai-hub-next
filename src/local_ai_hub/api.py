"""FastAPI application for Local AI Hub."""

from __future__ import annotations

import os
import secrets
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .catalog import RUNTIME_IDS, TIER_IDS
from .config import APP_NAME, APP_VERSION, AppPaths, LocalOverridesError, configure_logging
from .service import HubService, OperationBusyError
from .supabase_sync import SupabaseError, validate_supabase_url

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


class _HostAllowlistMiddleware:
    """ASGI host allowlist that parses IPv6 Host headers correctly.

    Starlette's TrustedHostMiddleware (0.46 and earlier) splits ``Host`` on the
    first colon, so ``[::1]:8765`` never matches. Parsing with ``urlsplit``
    handles bracketed IPv6 literals and port suffixes consistently across
    Starlette versions.
    """

    def __init__(self, app: Any, allowed_hosts: Sequence[str]) -> None:
        self.app = app
        self.allowed_hosts = tuple(str(h).strip() for h in allowed_hosts if str(h).strip())

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") in {"http", "websocket"}:
            host_header = ""
            for key, value in scope.get("headers") or []:
                if key.lower() == b"host":
                    host_header = value.decode("latin-1")
                    break
            try:
                hostname = urlsplit(f"//{host_header}").hostname or ""
            except ValueError:
                hostname = ""
            if not _host_allowed(hostname, self.allowed_hosts):
                if scope.get("type") == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                response = JSONResponse(
                    status_code=400,
                    content={"detail": "Invalid host header"},
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _validate_supabase_url(url: str) -> None:
    try:
        validate_supabase_url(url)
    except SupabaseError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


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
    vram_reserved_gb: float | None = None
    ram_reserved_gb: float | None = None
    ram_offload_gb: float | None = None
    disk_stream_gb: float | None = None
    needs_offload: bool | None = None
    uses_disk_streaming: bool | None = None
    cpu_only: bool | None = None
    disk_mount: str | None = None
    disk_free_gb: float | None = None
    evaluated_in_tier: str | None = None
    requirements: dict[str, Any] = Field(default_factory=dict)
    below_min_requirements: list[str] = Field(default_factory=list)
    below_recommended_requirements: list[str] = Field(default_factory=list)
    tier_size_cap_gb: float | None = None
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
    family: str | None = None
    family_installed: bool = False
    vendor: str | None = None
    release: str | None = None
    quant: str | None = None
    size_gb: float | None = None
    runtime: str | None = None
    license: str | None = None
    source_url: str | None = None
    description: str | None = None
    badge: str | None = None
    tags: list[str] = Field(default_factory=list)
    tier_tags: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    highlights: list[str] = Field(default_factory=list)
    quality_score: float | None = None
    speed_score: float | None = None
    min_vram_gb: float | None = None
    recommended_vram_gb: float | None = None
    min_ram_gb: float | None = None
    recommended_ram_gb: float | None = None
    min_disk_gb: float | None = None
    requires_pagefile_gb: float | None = None
    deploy: dict[str, Any] | None = None
    local_match: dict[str, Any] | None = None
    installed: bool = False
    downloadable: bool = True
    is_new: bool = False
    local: LocalModelInfo | None = None
    fit: ModelFit | None = None
    fit_by_tier: dict[str, ModelFit] = Field(default_factory=dict)
    launch: list[str] = Field(default_factory=list)


class ModelsResponse(ApiModel):
    catalog_version: int | None = None
    catalog_updated_at: str | None = None
    count: int | None = None
    total: int | None = None
    offset: int | None = None
    limit: int | None = None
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
    os: str | None = None
    os_version: str | None = None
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


class DashboardTierSummary(ApiModel):
    """Flat tier card returned by ``GET /api/v1/dashboard``."""

    id: str
    name: str
    tagline: str | None = None
    risk: str | None = None
    latency: str | None = None
    color: str | None = None
    covered_categories: int = 0
    category_count: int = 0
    estimated_download_gb: float = 0.0
    local_ready_count: int = 0
    roster_count: int = 0
    pressure_percent: int | float = 0
    pressure_label: str = "档位固有压力"
    pressure_basis: str = "tier_budget"
    has_disk_streaming: bool = False
    disk_budget: dict[str, Any] = Field(default_factory=dict)


class DashboardResponse(ApiModel):
    generated_at: str | None = None
    app: dict[str, Any] = Field(default_factory=dict)
    hardware: HardwareResponse
    environment: dict[str, Any] = Field(default_factory=dict)
    catalog: dict[str, Any] = Field(default_factory=dict)
    tiers: list[DashboardTierSummary] = Field(default_factory=list)
    local_scan: dict[str, Any] = Field(default_factory=dict)
    planning_basis: dict[str, Any] = Field(default_factory=dict)
    supabase: dict[str, Any] = Field(default_factory=dict)
    new_recommendations: list[dict[str, Any]] = Field(default_factory=list)
    catalog_new_count: int | None = None


class CatalogStatsResponse(ApiModel):
    version: int | None = None
    updated_at: str | None = None
    name: str | None = None
    disclaimer: str | None = None
    total: int | None = None
    downloadable: int | None = None
    local_only: int | None = None
    categories: int | None = None
    families: int | None = None
    by_category: dict[str, int] = Field(default_factory=dict)
    by_runtime: dict[str, int] = Field(default_factory=dict)
    by_tier: dict[str, int] = Field(default_factory=dict)
    age_days: int | None = None
    stale: bool | None = None
    stale_after_days: int | None = None
    changelog: list[str] = Field(default_factory=list)


class SyncResponse(ApiModel):
    status: str | None = None
    updated: bool | None = None
    message: str | None = None
    local_version: int | None = None
    remote_version: int | None = None
    local_updated_at: str | None = None
    remote_updated_at: str | None = None
    source: str | None = None
    synced_at: str | None = None
    changes: dict[str, Any] | None = None


class SettingsResponse(ApiModel):
    configured: bool | None = None
    url: str | None = None
    anon_key_masked: str | None = None
    auto_sync: bool | None = None
    table: str | None = None
    catalog_id: str | None = None
    config_error: str | None = None
    last_sync: dict[str, Any] | None = None
    local_catalog_version: int | None = None
    local_catalog_updated_at: str | None = None
    cache_present: bool | None = None
    catalog_source: str | None = None
    last_error: str | None = None


class RemoteCatalogResetResponse(ApiModel):
    status: str | None = None
    updated: bool | None = None
    cache_removed: bool | None = None
    message: str | None = None
    local_version: int | None = None
    local_updated_at: str | None = None
    catalog_source: str | None = None


class LocalInventoryResponse(ApiModel):
    scanned_at: str | None = None
    duration_ms: float | None = None
    roots: list[dict[str, Any]] = Field(default_factory=list)
    count: int | None = None
    total_size_gb: float | None = None
    by_category: dict[str, int] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)
    never_scanned: bool | None = None
    truncated: bool | None = None
    truncated_reason: str | None = None
    timed_out: bool | None = None
    installed_models: list[dict[str, Any]] = Field(default_factory=list)
    unmatched_count: int | None = None
    unmatched: list[dict[str, Any]] = Field(default_factory=list)
    items: list[dict[str, Any]] | None = None


class RecommendationsResponse(ApiModel):
    catalog_version: int | None = None
    catalog_updated_at: str | None = None
    cutoff_month: str | None = None
    catalog_age_days: int | None = None
    catalog_stale: bool | None = None
    catalog_stale_after_days: int | None = None
    count: int | None = None
    items: list[dict[str, Any]] = Field(default_factory=list)


class RootsSettingsRequest(BaseModel):
    model_roots: list[str] | None = Field(
        default=None, description="Replace configured model roots; omit to keep, [] to clear"
    )
    comfyui_dir: str | None = Field(default=None, description="ComfyUI directory; omit to keep, empty to clear")
    llama_cpp_dir: str | None = Field(default=None, description="llama.cpp directory; omit to keep, empty to clear")
    tools_root: str | None = Field(default=None, description="{TOOLS_ROOT}; omit to keep, empty to clear")
    rescan: bool = Field(default=True, description="Rescan configured roots after saving; set false to save only")


class RootsSettingsResponse(ApiModel):
    model_roots: list[str] = Field(default_factory=list)
    comfyui_dir: str = ""
    llama_cpp_dir: str = ""
    tools_root: str = ""
    effective_roots: list[str] = Field(default_factory=list)
    config_file: str | None = None
    env_locks: list[str] = Field(default_factory=list)
    config_error: str | None = None
    scan: dict[str, Any] | None = None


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
    auth_token: str | None = None,
) -> FastAPI:
    configure_logging()
    expected_token = (auth_token if auth_token is not None else os.environ.get("LAH_API_TOKEN", "")).strip()
    if expected_token and not all(33 <= ord(ch) <= 126 for ch in expected_token):
        raise ValueError("LAH_API_TOKEN 仅支持可见 ASCII 字符（不含空格与控制字符）")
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
    app.add_middleware(_HostAllowlistMiddleware, allowed_hosts=host_allowlist)
    if expected_token:
        base_openapi = app.openapi

        def _openapi_with_auth() -> dict[str, Any]:
            schema = base_openapi()
            components = schema.setdefault("components", {})
            components["securitySchemes"] = {
                "BearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "API token"},
                "ApiKeyHeader": {"type": "apiKey", "in": "header", "name": "X-API-Token"},
            }
            security: list[dict[str, list[str]]] = [{"BearerAuth": []}, {"ApiKeyHeader": []}]
            for path, item in (schema.get("paths") or {}).items():
                if not path.startswith("/api/") or path == "/api/health":
                    continue
                for method, operation in item.items():
                    if method.lower() in {"get", "post", "put", "patch", "delete"} and isinstance(operation, dict):
                        operation["security"] = security
            return schema

        app.openapi = _openapi_with_auth  # type: ignore[method-assign]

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
    async def security_guard(request: Request, call_next):
        # No CORS is enabled: same-origin only. Browser writes must carry an
        # Origin/Referer whose netloc matches Host and whose hostname is in the
        # configured allowlist (loopback plus explicitly allowed LAN hosts).
        # Missing headers are rejected too so a cross-site form/fetch can never
        # bypass the check by omitting them.
        path = request.url.path
        if path.startswith("/api/") and request.headers.get("sec-fetch-site", "").strip().lower() == "cross-site":
            return JSONResponse(
                status_code=403,
                content={"detail": "Cross-site API request rejected"},
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )
        if expected_token and path.startswith("/api/") and path != "/api/health":
            authorization = request.headers.get("authorization", "")
            provided = ""
            if authorization.lower().startswith("bearer "):
                provided = authorization[7:].strip()
            if not provided:
                provided = request.headers.get("x-api-token", "").strip()
            # compare_digest() only accepts ASCII strings; compare UTF-8 bytes
            # so a malformed header can never turn auth into a 500.
            if not provided or not secrets.compare_digest(provided.encode("utf-8"), expected_token.encode("utf-8")):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "API token required"},
                    headers={
                        "WWW-Authenticate": "Bearer",
                        "Cache-Control": "no-store",
                        "X-Content-Type-Options": "nosniff",
                    },
                )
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
        return get_service().catalog_stats()

    @app.post(f"{API_PREFIX}/catalog/sync", tags=["catalog"], response_model=SyncResponse)
    def sync_catalog(force: bool = Query(default=False)) -> dict:
        try:
            return get_service().sync_catalog(force=force)
        except OperationBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get(f"{API_PREFIX}/catalog/status", tags=["catalog"], response_model=SettingsResponse)
    def catalog_status() -> dict:
        return get_service().sync_status()

    @app.delete(
        f"{API_PREFIX}/catalog/remote",
        tags=["catalog"],
        response_model=RemoteCatalogResetResponse,
    )
    def reset_remote_catalog() -> dict:
        try:
            return get_service().reset_remote_catalog()
        except OperationBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get(f"{API_PREFIX}/models", tags=["catalog"], response_model=ModelsResponse)
    def models(
        category: str | None = Query(default=None),
        q: str | None = Query(default=None, description="Full-text filter over name, vendor, tags"),
        runtime: str | None = Query(default=None),
        tier: str | None = Query(default=None),
        installed_only: bool = Query(default=False),
        limit: int | None = Query(default=None, ge=1, le=200, description="Optional page size"),
        offset: int = Query(default=0, ge=0, description="Optional page offset"),
    ) -> dict:
        if category and category not in {c["id"] for c in get_service().catalog.categories()}:
            raise HTTPException(status_code=422, detail=f"Unknown category: {category}")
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
            limit=limit,
            offset=offset,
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

    @app.get(
        f"{API_PREFIX}/local-models",
        tags=["scanner"],
        response_model=LocalInventoryResponse,
        response_model_exclude_none=True,
    )
    def local_models(
        include_items: bool = Query(default=False, description="Include full scanned items array"),
    ) -> dict:
        data = get_service().local_inventory(include_items=include_items)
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
        try:
            return svc.scan_local(roots=roots, persist=not bool(roots))
        except OperationBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get(f"{API_PREFIX}/recommendations/new", tags=["recommendations"], response_model=RecommendationsResponse)
    def new_recommendations() -> dict:
        return get_service().new_model_recommendations()

    @app.get(f"{API_PREFIX}/settings", tags=["settings"], response_model=SettingsResponse)
    def settings() -> dict:
        return get_service().sync_status()

    @app.get(f"{API_PREFIX}/settings/roots", tags=["settings"], response_model=RootsSettingsResponse)
    def roots_settings() -> dict:
        return get_service().roots_status()

    @app.put(
        f"{API_PREFIX}/settings/roots",
        tags=["settings"],
        response_model=RootsSettingsResponse,
        response_model_exclude_none=True,
    )
    def update_roots_settings(payload: RootsSettingsRequest) -> dict:
        try:
            return get_service().update_roots_config(
                model_roots=payload.model_roots,
                comfyui_dir=payload.comfyui_dir,
                llama_cpp_dir=payload.llama_cpp_dir,
                tools_root=payload.tools_root,
                rescan=payload.rescan,
            )
        except OperationBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except LocalOverridesError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.put(f"{API_PREFIX}/settings/supabase", tags=["settings"], response_model=SettingsResponse)
    def update_supabase(payload: SupabaseSettingsRequest) -> dict:
        url = payload.url.strip()
        if payload.clear_url and url:
            raise HTTPException(status_code=422, detail="Cannot provide both url and clear_url=true")
        if payload.clear_anon_key and payload.anon_key.strip():
            raise HTTPException(status_code=422, detail="Cannot provide both anon_key and clear_anon_key=true")
        if url:
            _validate_supabase_url(url)
        try:
            return get_service().update_supabase_config(
                url=url or None,
                anon_key=payload.anon_key or None,
                auto_sync=payload.auto_sync,
                clear_anon_key=payload.clear_anon_key,
                clear_url=payload.clear_url,
            )
        except SupabaseError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    static_dir: Path = svc.paths.static_dir
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            return FileResponse(static_dir / "index.html")

    return app


def app_factory() -> FastAPI:  # uvicorn local_ai_hub.api:app_factory --factory
    return create_app()
