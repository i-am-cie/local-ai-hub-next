"""First-run onboarding wizard routes (state, report, routes, plan, deployment)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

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


class DeployRequest(BaseModel):
    route_id: str | None = None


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
def onboarding_plan(request: Request, route_id: str | None = None, refresh: bool = False) -> dict[str, Any]:
    svc = container_of(request).onboarding
    detected = svc.detect(refresh=True) if refresh else None
    try:
        return svc.plan(route_id, detected=detected)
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
        return container_of(request).onboarding.complete(body.route_id)
    except OnboardingError as exc:
        raise _bad_request(exc) from exc


@router.post("/onboarding/reset", tags=["onboarding"])
def onboarding_reset(request: Request) -> dict[str, Any]:
    return container_of(request).onboarding.reset()


@router.post("/onboarding/deploy", tags=["onboarding"])
def onboarding_deploy(request: Request, body: DeployRequest | None = None) -> dict[str, Any]:
    body = body or DeployRequest()
    try:
        return container_of(request).onboarding.deploy(body.route_id)
    except OnboardingError as exc:
        raise _bad_request(exc) from exc