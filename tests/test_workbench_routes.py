"""Route-level validation regression tests for the workbench / external MCP HTTP API."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths
from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.main import create_app

from .lifecycle.test_deploy_engine import StubHardwareDetector


@pytest.fixture
def client(tmp_path):
    container = AppContainer(
        LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle"),
        hardware=StubHardwareDetector(),
    )
    app = create_app(container)
    with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as http:
        yield http
    container.close()


def test_workbench_run_missing_model_uid_returns_400(client):
    resp = client.post("/api/workbench/run", json={"prompt": "hi"})
    assert resp.status_code == 400
    assert "model_uid" in resp.json()["detail"]


def test_external_mcp_call_requires_write_access(client):
    resp = client.post("/api/external-mcp/call", json={"arguments": {}})
    assert resp.status_code == 403
    assert "mcp_write_access" in resp.json()["detail"]


def test_external_mcp_call_without_target_returns_400(client):
    client.app.state.container.settings.update({"features": {"mcp_write_access": True}})
    resp = client.post("/api/external-mcp/call", json={"arguments": {}})
    assert resp.status_code == 400
    assert "server_id" in resp.json()["detail"]
