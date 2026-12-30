"""FastAPI application for Local AI Hub."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Any

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .app_update import AppUpdateError
from .catalog import RUNTIME_IDS, TIER_IDS
from .config import APP_NAME, APP_VERSION, AppPaths, LocalOverridesError, configure_logging
from .feedback.models import FeedbackError, FeedbackValidationError
from .http_security import LOCAL_HOSTNAMES, MUTATING_METHODS, install_security, resolve_token
from .online_update import OnlineUpdateError
from .service import HubService, OperationBusyError
from .supabase_sync import SupabaseError, validate_supabase_url

API_PREFIX = "/api/v1"
# Re-exported for callers that imported these names from ``api``.
__all__ = ["LOCAL_HOSTNAMES", "MUTATING_METHODS"]


def _redact_hardware(hw: dict) -> dict:
    """Do not expose the machine hostname to browser clients."""

    redacted = dict(hw)
    if "hostname" in redacted:
        redacted["hostname"] = None
    return redacted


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
    personalized: dict[str, Any] = Field(default_factory=dict)


class TiersResponse(ApiModel):
    tiers: list[TierPlan] = Field(default_factory=list)
    personalized: dict[str, Any] = Field(default_factory=dict)
    recommended_tier: str | None = None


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
    personalized: dict[str, Any] = Field(default_factory=dict)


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
    may_write_disk: bool = False
    memory_offload: bool = False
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
    personalized: dict[str, Any] = Field(default_factory=dict)
    recommended_tier: str | None = None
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
    source_type: str | None = None
    synced_at: str | None = None
    changes: dict[str, Any] | None = None
    content_changed: bool | None = None
    fallback_used: bool | None = None
    tried_sources: list[str] = Field(default_factory=list)
    attempts: list[dict[str, Any]] = Field(default_factory=list)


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
    catalog_source_type: str | None = None
    last_error: str | None = None
    online: dict[str, Any] | None = None
    priority: str | None = None
    fallback: bool | None = None
    poll_minutes: int | None = None
    github: dict[str, Any] | None = None
    github_configured: bool | None = None
    online_error: str | None = None
    polling: dict[str, Any] | None = None


class RemoteCatalogResetResponse(ApiModel):
    status: str | None = None
    updated: bool | None = None
    cache_removed: bool | None = None
    message: str | None = None
    local_version: int | None = None
    local_updated_at: str | None = None
    catalog_source: str | None = None
    catalog_source_type: str | None = None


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


class CatalogSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: bool | None = Field(default=None, description="Refresh even when the remote version equals the local one")
    source: str | None = Field(default=None, description="auto | supabase | github")


class CatalogSourceTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(default="auto", description="auto | supabase | github")


class GitHubCatalogSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    repo: str | None = Field(default=None, description="owner/repo, default i-am-cie/local-ai-hub-next")
    branch: str | None = None
    path: str | None = Field(default=None, description="Repository-relative catalog.json path")
    raw_url: str | None = Field(
        default=None, description="Direct https raw catalog.json URL (overrides repo/branch/path)"
    )
    release_asset: str | None = Field(default=None, description="Release asset name, e.g. catalog.json")
    timeout_seconds: float | None = Field(default=None, ge=1.0, le=60.0)


class AppUpdateSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_check: bool | None = None
    use_supabase: bool | None = None
    use_github: bool | None = None
    repo: str | None = None
    table: str | None = None
    channel: str | None = None
    timeout_seconds: float | None = Field(default=None, ge=1.0, le=60.0)


class OnlineSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    priority: str | None = Field(default=None, description="Preferred catalog source: supabase | github")
    fallback: bool | None = Field(default=None, description="Fall back to the other configured source on failure")
    poll_minutes: int | None = Field(
        default=None, ge=0, le=1440, description="Periodic sync interval; 0 disables polling"
    )
    auto_sync: bool | None = Field(default=None, description="Override the startup auto-sync flag")
    github: GitHubCatalogSettingsRequest | None = None
    app_update: AppUpdateSettingsRequest | None = None


class CatalogSourceTestResponse(ApiModel):
    tested_at: str | None = None
    source: str | None = None
    status: str | None = None
    ok: bool | None = None
    message: str | None = None
    local_version: int | None = None
    local_updated_at: str | None = None
    results: list[dict[str, Any]] = Field(default_factory=list)


class AppUpdateStatusResponse(ApiModel):
    current_version: str | None = None
    checked: bool | None = None
    checked_at: str | None = None
    update_available: bool | None = None
    latest: dict[str, Any] | None = None
    best_version: str | None = None
    message: str | None = None
    sources: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    last_download: dict[str, Any] | None = None
    install_plan: dict[str, Any] | None = None
    state_file: str | None = None


class AppUpdateCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: list[str] | None = Field(default=None, description="Optional subset: auto | supabase | github")


class AppUpdateInstallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: bool = Field(default=False, description="Must be true: user confirmed replacing the running EXE")
    allow_unverified: bool = Field(default=False, description="Allow installing when the release has no SHA-256")
    launch: bool = Field(default=True, description="Launch the generated apply_update.bat after the app exits")


class FeedbackStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = Field(description="目标状态（pending/confirmed/in_progress/fixed/declined/duplicate/needs_info）")
    note: str = Field(default="", description="处理说明（可选，自动脱敏）")
    fix_version: str = Field(default="", description="修复版本号（可选）")


class FeedbackTriageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    use_llm: bool = Field(default=False, description="是否调用可选 LLM 分拣（未配置分拣模型时降级启发式）")


def create_app(
    service: HubService | None = None,
    paths: AppPaths | None = None,
    auto_scan: bool = False,
    allowed_hosts: list[str] | None = None,
    auth_token: str | None = None,
    lifecycle_container: Any | None = None,
) -> FastAPI:
    configure_logging()
    svc = service or HubService(paths=paths, auto_scan=auto_scan)
    host_allowlist = [h for h in (allowed_hosts or LOCAL_HOSTNAMES) if str(h or "").strip() and str(h).strip() != "*"]
    if not host_allowlist:
        host_allowlist = list(LOCAL_HOSTNAMES)
    lifecycle_owned = lifecycle_container is None
    if lifecycle_container is None:
        from .lifecycle_bridge import build_lifecycle_container

        lifecycle_container = build_lifecycle_container(svc.paths, hub=svc)
    try:
        settings_snapshot = lifecycle_container.settings.get()
    except Exception:  # noqa: BLE001 - settings read failure must not block startup
        settings_snapshot = None
    expected_token = resolve_token(auth_token, settings=settings_snapshot).strip()
    if not expected_token and service is None and lifecycle_container is not None:
        # Production default: no injected test service -> require a private local token.
        try:
            expected_token = str(lifecycle_container.settings.ensure_local_api_token().get("token") or "").strip()
        except Exception:  # noqa: BLE001
            expected_token = ""
    if expected_token and not all(33 <= ord(ch) <= 126 for ch in expected_token):
        raise ValueError("LAH_API_TOKEN 仅支持可见 ASCII 字符（不含空格与控制字符）")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if lifecycle_owned and lifecycle_container is not None:
                with suppress(Exception):
                    lifecycle_container.close()

    app = FastAPI(
        title=APP_NAME,
        version=APP_VERSION,
        description="本地 AI 模型目录、硬件适配与四档位（轻松 / 中等 / 吃力 / 榨干）配置推荐 API。",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.service = svc
    # Lifecycle routes resolve their services via ``request.app.state.container``
    # (see lifecycle/api/deps.py), so the default service shares one container.
    app.state.container = lifecycle_container
    app.state.lifecycle_container = lifecycle_container
    # Feedback submissions may carry up to 3 x 10MB real attachments encoded
    # as Base64 (~40MB); only the exact preview/submit routes get the wider
    # body cap, every other mutating endpoint keeps the default 16MB limit.
    install_security(
        app,
        allowed_hosts=host_allowlist,
        expected_token=expected_token,
        guard_prefixes=("/api/", "/docs", "/redoc", "/openapi.json"),
        docs_paths=("/docs", "/redoc", "/openapi.json"),
        body_limit_overrides=(
            (f"{API_PREFIX}/feedback", 48_000_000),
            (f"{API_PREFIX}/feedback/preview", 48_000_000),
        ),
    )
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
    def sync_catalog(
        force: bool = Query(default=False),
        payload: Annotated[CatalogSyncRequest | None, Body()] = None,
    ) -> dict:
        effective_force = bool(force or (payload.force if payload is not None else False))
        source = payload.source if payload is not None else None
        try:
            return get_service().sync_catalog(force=effective_force, source=source)
        except OperationBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except OnlineUpdateError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post(f"{API_PREFIX}/catalog/test", tags=["catalog"], response_model=CatalogSourceTestResponse)
    def test_catalog_source(payload: Annotated[CatalogSourceTestRequest | None, Body()] = None) -> dict:
        source = payload.source if payload is not None else "auto"
        try:
            return get_service().test_catalog_source(source)
        except OnlineUpdateError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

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

    @app.put(f"{API_PREFIX}/settings/online", tags=["settings"], response_model=SettingsResponse)
    def update_online(payload: OnlineSettingsRequest) -> dict:
        patch = payload.model_dump(exclude_unset=True, exclude_none=True)
        try:
            return get_service().update_online_config(patch)
        except OnlineUpdateError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    # ------------------------------------------------------------ app update
    @app.get(f"{API_PREFIX}/app-update/status", tags=["update"], response_model=AppUpdateStatusResponse)
    def app_update_status() -> dict:
        return get_service().app_update_status()

    @app.post(f"{API_PREFIX}/app-update/check", tags=["update"], response_model=AppUpdateStatusResponse)
    def check_app_update(payload: Annotated[AppUpdateCheckRequest | None, Body()] = None) -> dict:
        sources = payload.sources if payload is not None else None
        try:
            return get_service().check_app_update(sources=sources)
        except AppUpdateError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post(f"{API_PREFIX}/app-update/download", tags=["update"], response_model=AppUpdateStatusResponse)
    def download_app_update() -> dict:
        try:
            return get_service().download_app_update()
        except AppUpdateError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post(f"{API_PREFIX}/app-update/install", tags=["update"], response_model=AppUpdateStatusResponse)
    def install_app_update(payload: Annotated[AppUpdateInstallRequest | None, Body()] = None) -> dict:
        confirm = bool(payload.confirm) if payload is not None else False
        allow_unverified = bool(payload.allow_unverified) if payload is not None else False
        launch = bool(payload.launch) if payload is not None else True
        try:
            return get_service().install_app_update(
                confirm=confirm,
                allow_unverified=allow_unverified,
                launch=launch,
            )
        except AppUpdateError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    # ------------------------------------------------------------ feedback
    # 反馈中心（v0.22.0，离线优先）。所有写操作天然受 install_security 注入的
    # Host/同源/令牌中间件保护；响应由 service 层剥离 lookup_token_hash。
    def _feedback_http_exc(exc: FeedbackError, *, not_found_is_404: bool) -> HTTPException:
        if not_found_is_404 and "未找到" in str(exc):
            return HTTPException(status_code=404, detail=str(exc))
        return HTTPException(status_code=400, detail=str(exc))

    @app.get(f"{API_PREFIX}/feedback/config", tags=["feedback"])
    def feedback_get_config() -> dict:
        return get_service().feedback.public_config()

    @app.put(f"{API_PREFIX}/feedback/config", tags=["feedback"])
    def feedback_update_config(payload: Annotated[dict[str, Any] | None, Body()] = None) -> dict:
        fb = get_service().feedback
        try:
            return fb.update_config(payload or {})
        except FeedbackValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except FeedbackError as exc:
            raise _feedback_http_exc(exc, not_found_is_404=False) from exc

    @app.post(f"{API_PREFIX}/feedback/preview", tags=["feedback"])
    def feedback_preview(payload: Annotated[dict[str, Any] | None, Body()] = None) -> dict:
        fb = get_service().feedback
        try:
            return fb.preview(payload or {})
        except FeedbackValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except FeedbackError as exc:
            raise _feedback_http_exc(exc, not_found_is_404=False) from exc

    @app.post(f"{API_PREFIX}/feedback", tags=["feedback"])
    def feedback_submit(payload: Annotated[dict[str, Any] | None, Body()] = None) -> dict:
        fb = get_service().feedback
        try:
            return fb.submit(payload or {})
        except FeedbackValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except FeedbackError as exc:
            raise _feedback_http_exc(exc, not_found_is_404=False) from exc

    @app.get(f"{API_PREFIX}/feedback", tags=["feedback"])
    def feedback_list(
        status: str | None = Query(default=None, description="按状态过滤"),
        query: str | None = Query(default=None, description="按标题/描述关键词过滤"),
        limit: int = Query(default=200, ge=1, le=500, description="返回条数上限"),
    ) -> dict:
        return get_service().feedback.list_tickets(status=status, query=query, limit=limit)

    @app.post(f"{API_PREFIX}/feedback/sync", tags=["feedback"])
    def feedback_sync() -> dict:
        return get_service().feedback.sync()

    @app.get(f"{API_PREFIX}/feedback/account", tags=["feedback"])
    def feedback_account() -> dict:
        return get_service().feedback.account_status()

    @app.post(f"{API_PREFIX}/feedback/account/oauth/{{provider}}", tags=["feedback"])
    def feedback_oauth_start(provider: str) -> dict:
        fb = get_service().feedback
        try:
            return fb.oauth_start(provider)
        except FeedbackError as exc:
            raise _feedback_http_exc(exc, not_found_is_404=False) from exc

    @app.post(f"{API_PREFIX}/feedback/account/unbind", tags=["feedback"])
    def feedback_unbind() -> dict:
        return get_service().feedback.unbind_account()

    @app.post(f"{API_PREFIX}/feedback/triage", tags=["feedback"])
    def feedback_triage(payload: Annotated[FeedbackTriageRequest | None, Body()] = None) -> dict:
        use_llm = bool(payload.use_llm) if payload is not None else False
        fb = get_service().feedback
        try:
            return fb.triage(use_llm=use_llm)
        except FeedbackValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except FeedbackError as exc:
            raise _feedback_http_exc(exc, not_found_is_404=False) from exc

    @app.get(f"{API_PREFIX}/feedback/report", tags=["feedback"])
    def feedback_report(format: str = Query(default="markdown", pattern="^(markdown|json)$")) -> dict:
        fb = get_service().feedback
        try:
            content = fb.report(format)
        except FeedbackValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except FeedbackError as exc:
            raise _feedback_http_exc(exc, not_found_is_404=False) from exc
        return {"format": format, "content": content}

    # 注意：`/{ticket}` 动态路由必须注册在以上静态路径之后，避免吞掉 config / preview 等。
    @app.post(f"{API_PREFIX}/feedback/{{ticket}}/status", tags=["feedback"])
    def feedback_set_status(ticket: str, payload: FeedbackStatusRequest) -> dict:
        fb = get_service().feedback
        try:
            return fb.set_status(ticket, payload.status, note=payload.note, fix_version=payload.fix_version)
        except FeedbackValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except FeedbackError as exc:
            raise _feedback_http_exc(exc, not_found_is_404=True) from exc

    @app.get(f"{API_PREFIX}/feedback/{{ticket}}", tags=["feedback"])
    def feedback_get_ticket(ticket: str) -> dict:
        fb = get_service().feedback
        try:
            return fb.get_ticket(ticket)
        except FeedbackError as exc:
            raise _feedback_http_exc(exc, not_found_is_404=True) from exc

    # Mount the existing lifecycle REST routers on the same app (not a separate
    # sub-app) so the Host/token/same-origin middleware above also guards them.
    # Their canonical prefix is /api; the default /api/health route wins and
    # every /api/v1/** route stays untouched.
    from .lifecycle.api import LIFECYCLE_ROUTERS
    from .lifecycle.api.wiring import register_lifecycle_exception_handlers

    for lifecycle_router in LIFECYCLE_ROUTERS:
        app.include_router(lifecycle_router, prefix="/api")
    register_lifecycle_exception_handlers(app)

    static_dir: Path = svc.paths.static_dir
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            return FileResponse(static_dir / "index.html")

    return app


def app_factory() -> FastAPI:  # uvicorn local_ai_hub.api:app_factory --factory
    return create_app()
