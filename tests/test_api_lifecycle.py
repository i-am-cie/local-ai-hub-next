"""Integration tests for lifecycle REST routes on the default ``serve`` app."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import local_ai_hub.service as service_module
from local_ai_hub.api import create_app
from local_ai_hub.config import AppPaths
from local_ai_hub.service import HubService


@pytest.fixture
def offline_service(
    tmp_path: Path,
    reference_hardware: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> HubService:
    """Core service backed by a temp dir with all hardware/tool probes stubbed."""

    monkeypatch.setattr(service_module, "detect_hardware", lambda: reference_hardware)
    monkeypatch.setattr(service_module, "disk_usage_for_path", lambda path, disks=None: reference_hardware["data_disk"])
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    return HubService(paths=AppPaths.resolve(data_dir=tmp_path / "data"))


def test_default_app_exposes_lifecycle_routes_and_keeps_v1_and_console(offline_service: HubService) -> None:
    app = create_app(service=offline_service)
    lifecycle = app.state.container
    assert lifecycle is app.state.lifecycle_container
    assert Path(lifecycle.paths.data_dir).resolve() == (Path(offline_service.paths.data_dir) / "lifecycle").resolve()

    with TestClient(
        app,
        base_url="http://127.0.0.1:8765",
        headers={"Origin": "http://127.0.0.1:8765"},
    ) as client:
        # Default /api/health contract is preserved (not shadowed by lifecycle core router).
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert health.json()["app"] == "Local AI Hub"
        assert health.json()["version"]

        # Lifecycle deployment / model-management / onboarding / core routes are reachable.
        deployments = client.get("/api/deployments")
        assert deployments.status_code == 200
        assert deployments.json() == {"deployments": []}

        models = client.get("/api/models")
        assert models.status_code == 200
        assert set(models.json()) == {"models", "stats"}

        onboarding = client.get("/api/onboarding/state")
        assert onboarding.status_code == 200
        assert onboarding.json()["status"] == "not_started"

        meta = client.get("/api/meta")
        assert meta.status_code == 200
        assert meta.json()["version"]

        # Existing /api/v1/** API and the static console keep working.
        assert client.get("/api/v1/tiers").status_code == 200
        assert client.get("/api/v1/models").status_code == 200
        assert client.get("/api/v1/dashboard").status_code == 200
        index = client.get("/")
        assert index.status_code == 200
        assert "Local AI Hub" in index.text
        assert client.get("/static/app.js").status_code == 200

        spec = app.openapi()
        assert "/api/deployments" in spec["paths"]
        assert "/api/models" in spec["paths"]
        assert "/api/v1/models" in spec["paths"]
        health_schema = spec["paths"]["/api/health"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
        assert health_schema.get("$ref") == "#/components/schemas/HealthResponse"


def test_default_app_lifecycle_routes_use_injected_container_and_error_mapping(offline_service: HubService) -> None:
    from local_ai_hub.lifecycle_bridge import build_lifecycle_container

    container = build_lifecycle_container(offline_service.paths)
    try:
        container.store.upsert_model(
            {
                "uid": "managed:demo-model",
                "model_id": "demo-model",
                "name": "Demo Model",
                "category": "text",
                "source": "managed",
                "runtime": "ollama",
                "status": "stopped",
            }
        )
        app = create_app(service=offline_service, lifecycle_container=container)
        assert app.state.container is container

        with TestClient(
            app,
            base_url="http://127.0.0.1:8765",
            headers={"Origin": "http://127.0.0.1:8765"},
        ) as client:
            models = client.get("/api/models").json()
            assert [m["uid"] for m in models["models"]] == ["managed:demo-model"]
            assert models["stats"]["total"] == 1

            detail = client.get("/api/models/managed:demo-model")
            assert detail.status_code == 200
            assert detail.json()["name"] == "Demo Model"

            # Point of no return: lifecycle KeyError handler is installed on the default app.
            missing = client.get("/api/models/managed:missing")
            assert missing.status_code == 404
            assert "模型不存在" in missing.json()["detail"]

            missing_deployment = client.get("/api/deployments/dep-missing")
            assert missing_deployment.status_code == 404
            assert "部署记录不存在" in missing_deployment.json()["detail"]

            skipped = client.post("/api/onboarding/skip")
            assert skipped.status_code == 200
            assert skipped.json()["status"] == "dismissed"
            assert container.onboarding.state()["status"] == "dismissed"

            # State written through the shared container is immediately visible via HTTP.
            container.onboarding.reset()
            state = client.get("/api/onboarding/state")
            assert state.status_code == 200
            assert state.json()["status"] == "not_started"
    finally:
        container.close()


def test_default_app_lifecycle_routes_enforce_token_host_and_same_origin(offline_service: HubService) -> None:
    app = create_app(service=offline_service, auth_token="s3cret-token")
    auth = {"Authorization": "Bearer s3cret-token"}

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/health").status_code == 200

        # Token gate covers lifecycle routes as well as legacy /api/v1/**.
        assert client.get("/api/deployments").status_code == 401
        assert client.get("/api/deployments", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get("/api/deployments", headers=auth).status_code == 200
        assert client.get("/api/onboarding/state", headers={"X-API-Token": "s3cret-token"}).status_code == 200
        assert client.get("/api/v1/dashboard").status_code == 401
        assert client.get("/api/v1/dashboard", headers=auth).status_code == 200

        # Writes require both the token and a same-origin Origin/Referer header.
        assert client.post("/api/onboarding/skip", headers={"Origin": "http://127.0.0.1:8765"}).status_code == 401
        assert client.post("/api/onboarding/skip", headers=auth).status_code == 403
        assert (
            client.post(
                "/api/onboarding/skip",
                headers={**auth, "Origin": "https://evil.example"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/onboarding/skip",
                headers={**auth, "Origin": "http://127.0.0.1:9999"},
            ).status_code
            == 403
        )
        ok = client.post("/api/onboarding/skip", headers={**auth, "Origin": "http://127.0.0.1:8765"})
        assert ok.status_code == 200
        assert ok.json()["status"] == "dismissed"

        # Cross-site reads and invalid Host headers are rejected on lifecycle paths.
        cross_site = client.get("/api/deployments", headers={**auth, "Sec-Fetch-Site": "cross-site"})
        assert cross_site.status_code == 403
        assert cross_site.headers["cache-control"] == "no-store"
        bad_host = client.get("/api/deployments", headers={**auth, "Host": "evil.example"})
        assert bad_host.status_code == 400

        # No CORS middleware is added by lifecycle integration: no wildcard/allow-origin headers.
        get_with_origin = client.get("/api/deployments", headers={**auth, "Origin": "https://evil.example"})
        assert get_with_origin.status_code == 200
        assert "access-control-allow-origin" not in get_with_origin.headers
        preflight = client.options(
            "/api/deployments",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
        )
        assert "access-control-allow-origin" not in preflight.headers

        # OpenAPI advertises the token transports for lifecycle paths.
        spec = client.get("/openapi.json", headers=auth).json()
        expected_security = [{"BearerAuth": []}, {"ApiKeyHeader": []}]
        assert spec["paths"]["/api/deployments"]["get"]["security"] == expected_security
        assert spec["paths"]["/api/models"]["get"]["security"] == expected_security
        assert "security" not in spec["paths"]["/api/health"]["get"]


def test_default_app_owns_and_closes_lifecycle_container_on_shutdown(
    offline_service: HubService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from local_ai_hub.lifecycle.container import AppContainer
    from local_ai_hub.lifecycle_bridge import build_lifecycle_container

    closed: list[AppContainer] = []
    original_close = AppContainer.close

    def spy_close(self: AppContainer) -> None:
        closed.append(self)
        original_close(self)

    monkeypatch.setattr(AppContainer, "close", spy_close)

    app = create_app(service=offline_service)
    owned = app.state.container
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/deployments").status_code == 200
    assert any(item is owned for item in closed)

    injected = build_lifecycle_container(offline_service.paths)
    app2 = create_app(service=offline_service, lifecycle_container=injected)
    with TestClient(app2, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/deployments").status_code == 200
    assert all(item is not injected for item in closed)
    injected.close()


def test_default_app_deployment_control_routes_security_and_engine_forwarding(offline_service: HubService) -> None:
    from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths
    from local_ai_hub.lifecycle.container import AppContainer
    from tests.lifecycle.test_deploy_engine import FakeOllamaAdapter, StubHardwareDetector, wait_for

    adapter = FakeOllamaAdapter(block=True)
    paths = LifecyclePaths.resolve(
        root=Path(__file__).resolve().parents[1],
        data_dir=Path(offline_service.paths.data_dir) / "lifecycle",
    )
    paths.ensure_runtime_dirs()
    container = AppContainer(paths, hardware=StubHardwareDetector(), adapters={"ollama": adapter})
    app = create_app(service=offline_service, lifecycle_container=container, auth_token="s3cret-token")
    auth = {"Authorization": "Bearer s3cret-token"}
    origin = {"Origin": "http://127.0.0.1:8765"}
    try:
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            created = client.post("/api/deployments", json={"model_id": "qwen3-0.6b"}, headers={**auth, **origin})
            assert created.status_code == 201
            dep_id = created.json()["id"]
            wait_for(lambda: client.get(f"/api/deployments/{dep_id}", headers=auth).json()["progress"] >= 20)

            # Token gate covers the new control routes.
            assert client.post(f"/api/deployments/{dep_id}/pause", headers=origin).status_code == 401

            # Same-origin write guard: missing / foreign / wrong-port Origin are rejected.
            assert client.post(f"/api/deployments/{dep_id}/pause", headers=auth).status_code == 403
            assert (
                client.post(
                    f"/api/deployments/{dep_id}/pause",
                    headers={**auth, "Origin": "https://evil.example"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    f"/api/deployments/{dep_id}/pause",
                    headers={**auth, "Origin": "http://127.0.0.1:9999"},
                ).status_code
                == 403
            )
            assert (
                client.get(
                    f"/api/deployments/{dep_id}",
                    headers={**auth, "Sec-Fetch-Site": "cross-site"},
                ).status_code
                == 403
            )

            # Valid same-origin writes reach the injected lifecycle engine.
            paused_resp = client.post(f"/api/deployments/{dep_id}/pause", headers={**auth, **origin})
            assert paused_resp.status_code == 200
            wait_for(lambda: client.get(f"/api/deployments/{dep_id}", headers=auth).json()["status"] == "paused")
            cleaned = client.post(f"/api/deployments/{dep_id}/cleanup", headers={**auth, **origin})
            assert cleaned.status_code == 200
            assert cleaned.json()["deployment_id"] == dep_id

            assert client.post(f"/api/deployments/{dep_id}/resume", headers=auth).status_code == 403
            resumed_resp = client.post(f"/api/deployments/{dep_id}/resume", headers={**auth, **origin})
            assert resumed_resp.status_code == 200
            resumed_id = resumed_resp.json()["id"]
            assert resumed_id != dep_id
            wait_for(lambda: client.get(f"/api/deployments/{resumed_id}", headers=auth).json()["progress"] >= 20)
            adapter.gate.set()
            wait_for(lambda: client.get(f"/api/deployments/{resumed_id}", headers=auth).json()["status"] == "succeeded")

            # Lifecycle state errors use the shared 409 mapping on the default app too.
            cleanup_done = client.post(f"/api/deployments/{resumed_id}/cleanup", headers={**auth, **origin})
            assert cleanup_done.status_code == 409
            assert "仅 paused / cancelled / failed 可清理" in cleanup_done.json()["detail"]

            spec = client.get("/openapi.json", headers=auth).json()
            expected_security = [{"BearerAuth": []}, {"ApiKeyHeader": []}]
            for action in ("pause", "resume", "cleanup"):
                path = f"/api/deployments/{{deployment_id}}/{action}"
                assert path in spec["paths"]
                assert spec["paths"][path]["post"]["security"] == expected_security
    finally:
        adapter.gate.set()
        container.close()
