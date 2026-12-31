"""First-run onboarding wizard routes (state, report, routes, plan, deployment)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from local_ai_hub.lifecycle.api.deps import container_of
from local_ai_hub.lifecycle.services.onboarding import OnboardingError

router = APIRouter()


class StartRequest(BaseModel):
    route_id: str | None = None


class StepRequest(BaseModel):
    step: int


class RouteRequest(BaseModel):
    route_id: str


class ChoiceRequest(BaseModel):
    component_id: str
    option_key: str | None = None


class CompleteRequest(BaseModel):
    route_id: str | None = None
    force: bool = False


class DeployRequest(BaseModel):
    route_id: str | None = None
    component_id: str | None = None


class PurposesRequest(BaseModel):
    purposes: list[str] = Field(default_factory=list)
    purpose_ids: list[str] | None = None
    tier: str | None = None


class TierRequest(BaseModel):
    tier: str | None = None


class ComponentRequest(BaseModel):
    component_id: str | None = None


class RecheckToolsRequest(BaseModel):
    tool_id: str | None = None


class TrialStartRequest(BaseModel):
    candidate_ids: list[str] = Field(default_factory=list)
    disk_write_ack: bool = False


class TrialUploadConsentRequest(BaseModel):
    consent: bool


def _bad_request(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/onboarding/state", tags=["onboarding"])
def onboarding_state(request: Request) -> dict[str, Any]:
    return container_of(request).onboarding.state()


@router.get("/onboarding/status", tags=["onboarding"])
def onboarding_status(request: Request) -> dict[str, Any]:
    return container_of(request).onboarding.status()


@router.get("/onboarding/summary", tags=["onboarding"])
def onboarding_summary(request: Request) -> dict[str, Any]:
    return container_of(request).onboarding.summary()


@router.get("/onboarding/guide", tags=["onboarding"])
def onboarding_guide(request: Request) -> dict[str, Any]:
    return container_of(request).onboarding.guide()


@router.get("/onboarding/report", tags=["onboarding"])
def onboarding_report(request: Request, refresh: bool = False) -> dict[str, Any]:
    return container_of(request).onboarding.detect(refresh=refresh)


@router.get("/onboarding/routes", tags=["onboarding"])
def onboarding_routes(request: Request, refresh: bool = False) -> dict[str, Any]:
    svc = container_of(request).onboarding
    detected = svc.detect(refresh=True) if refresh else None
    return {"routes": svc.routes(detected)}


@router.get("/onboarding/plan", tags=["onboarding"])
def onboarding_plan(
    request: Request,
    route_id: str | None = None,
    purpose_ids: list[str] | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    svc = container_of(request).onboarding
    detected = svc.detect(refresh=True) if refresh else None
    if purpose_ids:
        purpose_ids = [p for raw in purpose_ids for p in str(raw).split(",") if p.strip()]
    try:
        return svc.plan(route_id, detected=detected, purpose_ids=purpose_ids)
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.get("/onboarding/deployments", tags=["onboarding"])
def onboarding_deployments(request: Request) -> dict[str, Any]:
    return {"deployments": container_of(request).onboarding.deployment_status()}


@router.post("/onboarding/start", tags=["onboarding"])
def onboarding_start(request: Request, body: StartRequest | None = None) -> dict[str, Any]:
    body = body or StartRequest()
    try:
        return container_of(request).onboarding.start(body.route_id)
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.post("/onboarding/step", tags=["onboarding"])
def onboarding_step(request: Request, body: StepRequest) -> dict[str, Any]:
    try:
        return container_of(request).onboarding.set_step(body.step)
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.post("/onboarding/route", tags=["onboarding"])
def onboarding_route(request: Request, body: RouteRequest) -> dict[str, Any]:
    try:
        return container_of(request).onboarding.set_route(body.route_id)
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.post("/onboarding/choice", tags=["onboarding"])
def onboarding_choice(request: Request, body: ChoiceRequest) -> dict[str, Any]:
    try:
        return container_of(request).onboarding.set_choice(body.component_id, body.option_key)
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.post("/onboarding/skip", tags=["onboarding"])
def onboarding_skip(request: Request) -> dict[str, Any]:
    return container_of(request).onboarding.skip()


@router.post("/onboarding/complete", tags=["onboarding"])
def onboarding_complete(request: Request, body: CompleteRequest | None = None) -> dict[str, Any]:
    body = body or CompleteRequest()
    try:
        return container_of(request).onboarding.complete(body.route_id, force=body.force)
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.post("/onboarding/reset", tags=["onboarding"])
def onboarding_reset(request: Request) -> dict[str, Any]:
    return container_of(request).onboarding.reset()


@router.post("/onboarding/deploy", tags=["onboarding"])
def onboarding_deploy(request: Request, body: DeployRequest | None = None) -> dict[str, Any]:
    body = body or DeployRequest()
    try:
        return container_of(request).onboarding.deploy(body.route_id, component_id=body.component_id)
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.get("/onboarding/purposes", tags=["onboarding"])
def onboarding_purposes(request: Request) -> dict[str, Any]:
    svc = container_of(request).onboarding
    plan: dict[str, Any] | None = None
    try:
        plan = svc.plan()
    except OnboardingError:
        plan = None
    return {
        "purposes": svc.purposes(),
        "tiers": (plan or {}).get("tiers") or svc.advisor.tier_defs(),
        "recommended_tier": (plan or {}).get("recommended_tier") or svc.state().get("recommended_tier"),
        "detection": svc.detect_summary(),
    }


@router.post("/onboarding/purposes", tags=["onboarding"])
def onboarding_set_purposes(request: Request, body: PurposesRequest) -> dict[str, Any]:
    purpose_ids = body.purposes or body.purpose_ids or []
    try:
        return container_of(request).onboarding.set_purposes(purpose_ids, body.tier)
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.post("/onboarding/tier", tags=["onboarding"])
def onboarding_set_tier(request: Request, body: TierRequest) -> dict[str, Any]:
    try:
        return container_of(request).onboarding.set_tier(body.tier)
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.post("/onboarding/plan/save", tags=["onboarding"])
def onboarding_plan_save(request: Request) -> dict[str, Any]:
    try:
        return container_of(request).onboarding.save_plan()
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.get("/onboarding/plan/saved", tags=["onboarding"])
def onboarding_plan_saved(request: Request) -> dict[str, Any]:
    return {"plan": container_of(request).onboarding.saved_plan()}


@router.get("/onboarding/plan/export", tags=["onboarding"])
def onboarding_plan_export(request: Request) -> dict[str, Any]:
    try:
        return container_of(request).onboarding.export_plan()
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


class ImportPlanRequest(BaseModel):
    payload: dict[str, Any] | None = None
    # Flat export-object fields: accepted when the body is the export object itself.
    purposes: list[str] | None = None
    tier: str | None = None
    tier_auto: bool | None = None
    choices: dict[str, Any] | None = None
    route_id: str | None = None
    plan: dict[str, Any] | None = None


@router.post("/onboarding/plan/import", tags=["onboarding"])
def onboarding_plan_import(request: Request, body: ImportPlanRequest) -> dict[str, Any]:
    raw = body.payload if body.payload is not None else body.model_dump(exclude_none=True)
    try:
        return container_of(request).onboarding.import_plan(raw)
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.post("/onboarding/plan/restore", tags=["onboarding"])
def onboarding_plan_restore(request: Request) -> dict[str, Any]:
    try:
        return container_of(request).onboarding.restore_plan()
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.get("/onboarding/verify", tags=["onboarding"])
def onboarding_verify_get(request: Request) -> dict[str, Any]:
    try:
        return container_of(request).onboarding.verify()
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.post("/onboarding/verify", tags=["onboarding"])
def onboarding_verify_post(request: Request) -> dict[str, Any]:
    try:
        return container_of(request).onboarding.verify()
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.post("/onboarding/deploy/cancel", tags=["onboarding"])
def onboarding_cancel(request: Request, body: ComponentRequest | None = None) -> dict[str, Any]:
    body = body or ComponentRequest()
    return container_of(request).onboarding.cancel_deployments(body.component_id)


@router.post("/onboarding/deploy/pause", tags=["onboarding"])
def onboarding_pause(request: Request, body: ComponentRequest | None = None) -> dict[str, Any]:
    body = body or ComponentRequest()
    return container_of(request).onboarding.pause_deployments(body.component_id)


@router.post("/onboarding/tools/recheck", tags=["onboarding"])
def onboarding_recheck_tools(request: Request, body: RecheckToolsRequest | None = None) -> dict[str, Any]:
    body = body or RecheckToolsRequest()
    return container_of(request).onboarding.recheck_tools(body.tool_id)


@router.get("/onboarding/trials/options", tags=["onboarding"])
def onboarding_trial_options(request: Request, community: bool = True) -> dict[str, Any]:
    return container_of(request).onboarding.model_trial_options(include_community=community)


@router.get("/onboarding/trials/status", tags=["onboarding"])
def onboarding_trial_status(request: Request) -> dict[str, Any]:
    return container_of(request).onboarding.trial_status()


@router.post("/onboarding/trials/start", tags=["onboarding"])
def onboarding_trial_start(request: Request, body: TrialStartRequest) -> dict[str, Any]:
    try:
        return container_of(request).onboarding.start_model_trials(
            body.candidate_ids, disk_write_ack=body.disk_write_ack
        )
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.post("/onboarding/trials/cancel", tags=["onboarding"])
def onboarding_trial_cancel(request: Request) -> dict[str, Any]:
    return container_of(request).onboarding.cancel_model_trials()


@router.post("/onboarding/trials/upload-consent", tags=["onboarding"])
def onboarding_trial_upload_consent(request: Request, body: TrialUploadConsentRequest) -> dict[str, Any]:
    try:
        return container_of(request).onboarding.set_trial_upload_consent(body.consent)
    except OnboardingError as exc:
        raise _bad_request(exc) from exc
