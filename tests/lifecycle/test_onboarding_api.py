"""REST API tests for ``/api/onboarding/*`` (lifetime wizard: state, report, routes, plan, deploy)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.main import create_app
from local_ai_hub.lifecycle.services import discovery as disc_mod
from local_ai_hub.lifecycle.services.onboarding import OnboardingService
from .test_deploy_engine import FakeOllamaAdapter, StubHardwareDetector
from .test_onboarding import _fake_extra_tools


@pytest.fixture
def container(app_paths, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    monkeypatch.delenv("LAH_BLENDER_MCP_DIR", raising=False)
    monkeypatch.delenv("BLENDER_MCP_DIR", raising=False)
    monkeypatch.setattr(OnboardingService, "_detect_extra_tools", _fake_extra_tools("ready", "ready"))
    c = AppContainer(app_paths, hardware=StubHardwareDetector(), adapters={"ollama": FakeOllamaAdapter()})
    c.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    c.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    yield c
    c.close()


def test_onboarding_read_routes(container, monkeypatch):
    monkeypatch.setattr(OnboardingService, "_detect_extra_tools", _fake_extra_tools("ready", "missing"))
    c = container
    app = create_app(c)
    with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as client:
        state = client.get("/api/onboarding/state").json()
        assert state["status"] == "not_started" and state["total_steps"] == 6
        assert state["should_auto_start"] is True and len(state["steps"]) == 6
        assert client.get("/api/onboarding/status").json()["completed"] is False

        guide = client.get("/api/onboarding/guide").json()
        assert guide["category_names"]["tool"].startswith("工具软件")
        assert {"blender", "blender_mcp"} <= set(guide["tools"])
        assert [r["id"] for r in guide["routes"]] == ["drama", "text-coding", "media", "light", "custom"]

        report = client.get("/api/onboarding/report", params={"refresh": "true"}).json()
        assert report["hardware"]["tier"] == "mainstream"
        tools = {t["id"]: t for t in report["tools"]}
        assert tools["blender"]["status"] == "ready" and tools["blender_mcp"]["status"] == "missing"
        assert "models" in report and "totals" in report

        routes = client.get("/api/onboarding/routes").json()["routes"]
        by_id = {r["id"]: r for r in routes}
        assert by_id["text-coding"]["recommended"] is True
        drama = by_id["drama"]
        rcomps = {c_["id"]: c_ for c_ in drama["components"]}
        assert rcomps["blender"]["category"] == "tool" and rcomps["blender"]["covered"] is True
        assert rcomps["blender_mcp"]["covered"] is False
        assert drama["coverage"]["required_total"] == 3

        # plan for a route: Blender ready (reuse local), blender-mcp manual, optional components stay optional
        plan = client.get("/api/onboarding/plan", params={"route_id": "drama"}).json()
        pcomps = {c_["id"]: c_ for c_ in plan["components"]}
        assert pcomps["blender"]["status"] == "ready"
        assert pcomps["blender"]["selected"]["kind"] == "tool"
        assert pcomps["blender"]["selected"]["label"] == "复用本机 · Blender"
        assert pcomps["blender_mcp"]["status"] == "manual"
        assert "blender-mcp" in pcomps["blender_mcp"]["note"]
        assert plan["route"]["id"] == "drama" and "totals" in plan

        # errors are HTTP 400 with a readable detail
        no_route = client.get("/api/onboarding/plan")
        assert no_route.status_code == 400 and "请先选择一条引导路线" in no_route.json()["detail"]
        bad_route = client.get("/api/onboarding/plan", params={"route_id": "nope"})
        assert bad_route.status_code == 400 and "未知的引导路线" in bad_route.json()["detail"]


def test_onboarding_mutation_and_deploy_routes(container):
    app = create_app(container)
    with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as client:
        started = client.post("/api/onboarding/start", json={"route_id": "text-coding"})
        assert started.status_code == 200
        assert started.json()["status"] == "in_progress" and started.json()["route_id"] == "text-coding"
        assert started.json()["should_auto_start"] is False

        stepped = client.post("/api/onboarding/step", json={"step": 3})
        assert stepped.status_code == 200 and stepped.json()["step"] == 3

        bad_step = client.post("/api/onboarding/step", json={"step": "abc"})
        assert bad_step.status_code == 422  # pydantic type validation

        routed = client.post("/api/onboarding/route", json={"route_id": "drama"})
        assert routed.status_code == 200 and routed.json()["route_id"] == "drama"
        bad_routed = client.post("/api/onboarding/route", json={"route_id": "nope"})
        assert bad_routed.status_code == 400 and "未知的引导路线" in bad_routed.json()["detail"]

        chosen = client.post("/api/onboarding/choice", json={"component_id": "blender", "option_key": "skip"})
        assert chosen.status_code == 200 and chosen.json()["choices"] == {"blender": "skip"}
        plan = client.get("/api/onboarding/plan").json()
        assert {c_["id"]: c_ for c_ in plan["components"]}["blender"]["status"] == "skipped"
        cleared = client.post("/api/onboarding/choice", json={"component_id": "blender", "option_key": None})
        assert cleared.json()["choices"] == {}
        empty_choice = client.post("/api/onboarding/choice", json={"component_id": "  ", "option_key": "skip"})
        assert empty_choice.status_code == 400 and "缺少组件编号" in empty_choice.json()["detail"]

        # deploy the drama route: the text component has no local model here, so a catalog job is created
        deployed = client.post("/api/onboarding/deploy", json={"route_id": "drama"})
        assert deployed.status_code == 200
        payload = deployed.json()
        # v0.11: deploy 响应追加 plan_id / steps / deployment_status 等编排字段。
        assert {"created", "skipped", "errors"} <= set(payload)
        created_components = {item["component_id"] for item in payload["created"]}
        assert "text" in created_components
        assert "blender" not in created_components and "blender_mcp" not in created_components
        # Only catalog deploy jobs are created; tool components (ready/manual/skipped) never appear here.
        assert all(item["component_id"] not in {"blender", "blender_mcp"} for item in payload["skipped"])
        assert all(item["component_id"] not in {"blender", "blender_mcp"} for item in payload["errors"])

        deployments = client.get("/api/onboarding/deployments").json()["deployments"]
        recorded = {d["component_id"]: d for d in deployments}
        # 已创建任务的组件在列并带部署记录；创建失败的组件以 failed 行回传（deployment_id 为空）。
        assert created_components <= set(recorded)
        for cid in created_components:
            assert recorded[cid]["deployment_id"]
        for row in deployments:
            if row["status"] == "failed":
                assert row["deployment_id"] == ""
                assert row["error"]

        state = client.get("/api/onboarding/state").json()
        assert state["status"] == "in_progress" and state["route_id"] == "drama"
        assert len(state["deployments"]) == len(payload["created"])

        # v0.11: complete 默认校验未就绪项；此处任务尚未成功，按旧行为用 force 放行。
        completed = client.post("/api/onboarding/complete", json={"route_id": "drama", "force": True})
        assert completed.status_code == 200
        assert completed.json()["status"] == "completed" and completed.json()["step"] == 5
        assert completed.json()["completed_at"]

        summary = client.get("/api/onboarding/summary").json()
        assert summary["status"] == "completed"

        skipped = client.post("/api/onboarding/skip")
        assert skipped.status_code == 200 and skipped.json()["status"] == "dismissed"

        reset = client.post("/api/onboarding/reset")
        assert reset.status_code == 200 and reset.json()["status"] == "not_started"
        assert reset.json()["route_id"] == "" and reset.json()["should_auto_start"] is True
        assert client.get("/api/onboarding/deployments").json()["deployments"] == []

        # bad route on deploy is a 400
        bad_deploy = client.post("/api/onboarding/deploy", json={"route_id": "nope"})
        assert bad_deploy.status_code == 400 and "未知的引导路线" in bad_deploy.json()["detail"]


def test_onboarding_routes_are_registered_in_openapi(container):
    app = create_app(container)
    schema = app.openapi()
    paths = schema["paths"]
    for path in (
        "/api/onboarding/state",
        "/api/onboarding/status",
        "/api/onboarding/summary",
        "/api/onboarding/guide",
        "/api/onboarding/report",
        "/api/onboarding/routes",
        "/api/onboarding/plan",
        "/api/onboarding/deployments",
        "/api/onboarding/start",
        "/api/onboarding/step",
        "/api/onboarding/route",
        "/api/onboarding/choice",
        "/api/onboarding/skip",
        "/api/onboarding/complete",
        "/api/onboarding/reset",
        "/api/onboarding/deploy",
    ):
        assert path in paths, path
    for path in ("/api/external-mcp", "/api/external-mcp/discover", "/api/external-mcp/servers", "/api/external-mcp/call"):
        assert path in paths, path