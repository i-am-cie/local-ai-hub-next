"""Core API routes: system, hardware, catalog, recommendations, settings, skills."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Query, Request
from pydantic import BaseModel, Field

from local_ai_hub.lifecycle.api.deps import container_of
from local_ai_hub.lifecycle.config import APP_NAME, APP_VERSION
from local_ai_hub.lifecycle.core.hardware import pick_data_disk
from local_ai_hub.lifecycle.services.settings_service import SettingsError

router = APIRouter()


class ModeRequest(BaseModel):
    mode: str


class SkillSearchRequest(BaseModel):
    query: str
    domain: str | None = None
    stack: str | None = None
    max_results: int = Field(default=5, ge=1, le=10)
    design_system: bool = False


class SkillToggleRequest(BaseModel):
    enabled: bool


# ------------------------------------------------------------------ system
@router.get("/health", tags=["system"])
def health(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return {"status": "ok", "name": APP_NAME, "version": APP_VERSION, "mode": c.settings.get().get("mode")}


@router.get("/meta", tags=["system"])
def meta(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return {
        "name": APP_NAME,
        "version": APP_VERSION,
        "mode": c.settings.get().get("mode"),
        "features": c.settings.effective_features(),
        "catalog": c.catalog.stats(),
        "skills": [{"id": s["id"], "name": s["name"], "version": s["version"], "enabled": s["enabled"]} for s in c.skills.list_skills()],
        "data_dir": str(c.paths.data_dir),
        "runtimes": list(c.engine.adapters.keys()),
    }


@router.get("/overview", tags=["system"])
def overview(request: Request, refresh: bool = False) -> dict[str, Any]:
    c = container_of(request)
    return c.overview(refresh=refresh)


# ---------------------------------------------------------------- hardware
@router.get("/hardware", tags=["hardware"])
def hardware(request: Request, refresh: bool = False) -> dict[str, Any]:
    c = container_of(request)
    bundle = c.hardware_bundle(refresh=refresh)
    hw = bundle["hardware"]
    bundle["data_disk"] = pick_data_disk(hw.get("disks") or [], c.paths.data_dir)
    return bundle


# ----------------------------------------------------------------- catalog
@router.get("/catalog/categories", tags=["catalog"])
def catalog_categories(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return {"categories": c.catalog.categories(), "stats": c.catalog.stats()}


@router.get("/catalog/models", tags=["catalog"])
def catalog_models(
    request: Request,
    category: str | None = None,
    q: str | None = None,
    runtime: str | None = None,
    source_type: str | None = None,
    refresh_hw: bool = False,
) -> dict[str, Any]:
    c = container_of(request)
    return c.catalog_payload(
        category=category, query=q, runtime=runtime, source_type=source_type, refresh_hw=refresh_hw
    )


@router.get("/catalog/models/{model_id}", tags=["catalog"])
def catalog_model_detail(request: Request, model_id: str) -> dict[str, Any]:
    c = container_of(request)
    model = c.catalog.require(model_id)
    hw = c.snapshot()
    data_disk = pick_data_disk(hw.disks, c.paths.data_dir)
    fit = c.recommender.evaluate_model(model, hw, float((data_disk or {}).get("free_gb") or 0.0))
    deployed = c.store.get_model(f"managed:{model_id}")
    return {"model": model, "fit": fit, "deployed": deployed}


@router.get("/recommendations", tags=["recommendations"])
def recommendations(request: Request, refresh: bool = False) -> dict[str, Any]:
    c = container_of(request)
    return c.plan(refresh=refresh)


# ---------------------------------------------------------------- settings
@router.get("/settings", tags=["settings"])
def get_settings(request: Request) -> dict[str, Any]:
    c = container_of(request)
    desc = c.settings.describe()
    desc["limits"] = {
        "modes": ["simple", "complex"],
        "advanced_features": desc["advanced_features"],
        "feature_descriptions": {
            "advanced_workbench": "工作台高级面板（多轮历史、原始响应等）",
            "custom_generation_params": "自定义生成参数（温度、种子、步数、CFG、尺寸等）",
            "deployment_logs": "部署中心显示实时日志",
            "custom_scan_roots": "自定义第三方模型扫描目录",
            "show_infeasible_models": "模型库中显示当前硬件不满足的模型",
            "mcp_write_access": "允许 MCP 代理执行部署/启停/卸载等写操作",
            "nl_control": "允许本地文本模型通过自然语言管控平台",
        },
    }
    return desc


@router.put("/settings", tags=["settings"])
def update_settings(request: Request, patch: dict[str, Any] = Body(...)) -> dict[str, Any]:
    c = container_of(request)
    if not isinstance(patch, dict):
        raise SettingsError("settings patch must be an object")
    desc = c.settings.update(patch)
    c.invalidate_plan()
    return desc


@router.post("/settings/mode", tags=["settings"])
def set_mode(request: Request, body: ModeRequest) -> dict[str, Any]:
    c = container_of(request)
    desc = c.settings.set_mode(body.mode)
    c.invalidate_plan()
    return desc


# ------------------------------------------------------------------ skills
@router.get("/skills", tags=["skills"])
def list_skills(request: Request) -> dict[str, Any]:
    c = container_of(request)
    return c.skills.overview()


@router.get("/skills/{skill_id}", tags=["skills"])
def skill_detail(request: Request, skill_id: str) -> dict[str, Any]:
    c = container_of(request)
    return c.skills.get_skill(skill_id)


@router.get("/skills/{skill_id}/verify", tags=["skills"])
def skill_verify(request: Request, skill_id: str) -> dict[str, Any]:
    c = container_of(request)
    return c.skills.verify(skill_id)


@router.post("/skills/{skill_id}/toggle", tags=["skills"])
def skill_toggle(request: Request, skill_id: str, body: SkillToggleRequest) -> dict[str, Any]:
    c = container_of(request)
    return c.skills.set_enabled(skill_id, body.enabled)


@router.get("/skills/{skill_id}/docs/{doc_id}", tags=["skills"])
def skill_doc(request: Request, skill_id: str, doc_id: str) -> dict[str, Any]:
    c = container_of(request)
    return c.skills.read_doc(skill_id, doc_id)


@router.post("/skills/{skill_id}/search", tags=["skills"])
def skill_search(request: Request, skill_id: str, body: SkillSearchRequest) -> dict[str, Any]:
    c = container_of(request)
    return c.skills.search(
        skill_id,
        body.query,
        domain=body.domain,
        stack=body.stack,
        max_results=body.max_results,
        design_system=body.design_system,
    )