"""REST API tests for hosting an existing GGUF via llama.cpp.

No real llama-server process: a fake llamacpp adapter stands in for the service.
Covers success, conflict (409), validation error (400), missing record (404),
and the per-record manage endpoint.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.main import create_app

from .test_deploy_engine import FakeOllamaAdapter, StubHardwareDetector, wait_for
from .test_existing_gguf_engine import FakeLlamaAdapter

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "test-token-api"
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Origin": "http://127.0.0.1:8765"}


@pytest.fixture
def container(app_paths: Path):
    c = AppContainer(
        app_paths,
        hardware=StubHardwareDetector(),
        adapters={"ollama": FakeOllamaAdapter(), "llamacpp": FakeLlamaAdapter()},
    )
    yield c
    c.close()


@pytest.fixture
def client(container: AppContainer) -> TestClient:
    app = create_app(container, auth_token=TOKEN)
    return TestClient(app, base_url="http://127.0.0.1:8765", headers=HEADERS)


def _write_gguf(path: Path) -> Path:
    path.write_bytes(b"GGUF" + b"\x00" * 1024)
    return path


def _wait_succeeded(container: AppContainer, dep_id: str) -> dict:
    def _done() -> bool:
        dep = container.store.get_deployment(dep_id)
        return dep is not None and dep["status"] in {"succeeded", "failed"}

    assert wait_for(_done, timeout=15)
    return container.store.get_deployment(dep_id)


def test_create_existing_gguf_deployment_success(client: TestClient, container: AppContainer, tmp_path: Path) -> None:
    gguf = _write_gguf(tmp_path / "api-model.gguf")
    resp = client.post(
        "/api/deployments/existing-gguf",
        json={"model_path": str(gguf), "options": {"port": 12402}},
    )
    assert resp.status_code == 201, resp.text
    dep_id = resp.json()["id"]
    dep = _wait_succeeded(container, dep_id)
    assert dep["status"] == "succeeded"

    models = client.get("/api/models").json()["models"]
    managed = next(m for m in models if m["uid"] == f"managed:{dep['model_id']}")
    assert managed["runtime"] == "llamacpp"
    assert managed["metadata"]["gguf_path"] == str(gguf)
    assert gguf.exists()


def test_create_existing_gguf_conflict_without_force(
    client: TestClient, container: AppContainer, tmp_path: Path
) -> None:
    gguf = _write_gguf(tmp_path / "api-conflict.gguf")
    first = client.post("/api/deployments/existing-gguf", json={"model_path": str(gguf)})
    assert first.status_code == 201
    _wait_succeeded(container, first.json()["id"])

    second = client.post("/api/deployments/existing-gguf", json={"model_path": str(gguf)})
    assert second.status_code == 409
    assert "已部署" in second.json()["detail"]

    forced = client.post(
        "/api/deployments/existing-gguf",
        json={"model_path": str(gguf), "options": {"force": True}},
    )
    assert forced.status_code == 201


def test_create_existing_gguf_validation_error(client: TestClient, tmp_path: Path) -> None:
    other = tmp_path / "weights.bin"
    other.write_bytes(b"\x00" * 100)
    resp = client.post("/api/deployments/existing-gguf", json={"model_path": str(other)})
    assert resp.status_code == 400
    assert ".gguf" in resp.json()["detail"]

    resp_empty = client.post("/api/deployments/existing-gguf", json={})
    assert resp_empty.status_code == 400


def test_manage_by_discovered_record_success(client: TestClient, container: AppContainer, tmp_path: Path) -> None:
    gguf_dir = tmp_path / "models"
    gguf_dir.mkdir()
    gguf = _write_gguf(gguf_dir / "discovered.gguf")
    container.store.upsert_model(
        {
            "uid": "local:gguf:api-discovered",
            "model_id": "local:gguf:api-discovered",
            "name": "API Discovered",
            "category": "text",
            "source": "discovered",
            "runtime": "gguf",
            "runtime_model": "discovered.gguf",
            "install_path": str(gguf_dir),
            "status": "installed",
            "metadata": {"files": ["discovered.gguf"]},
        }
    )

    resp = client.post("/api/models/local:gguf:api-discovered/manage", json={})
    assert resp.status_code == 201, resp.text
    dep = _wait_succeeded(container, resp.json()["id"])
    assert dep["status"] == "succeeded"
    managed = container.store.get_model(f"managed:{dep['model_id']}")
    assert managed is not None
    assert managed["runtime"] == "llamacpp"
    assert managed["metadata"]["existing_model_uid"] == "local:gguf:api-discovered"

    original = container.store.get_model("local:gguf:api-discovered")
    assert original["source"] == "discovered"
    assert gguf.exists()


def test_manage_per_file_discovered_record_resolves_correct_file(
    client: TestClient, container: AppContainer, tmp_path: Path
) -> None:
    gguf_dir = tmp_path / "models"
    gguf_dir.mkdir()
    gguf = _write_gguf(gguf_dir / "api-chosen.gguf")
    _write_gguf(gguf_dir / "api-ignored.gguf")
    container.store.upsert_model(
        {
            "uid": "local:gguf:api-per-file",
            "model_id": "local:gguf:api-per-file",
            "name": "API Per File",
            "category": "text",
            "source": "discovered",
            "runtime": "gguf",
            "runtime_model": "api-chosen.gguf",
            "install_path": str(gguf),
            "status": "installed",
            "metadata": {"gguf_path": str(gguf), "files": ["api-chosen.gguf"]},
        }
    )

    resp = client.post("/api/models/local:gguf:api-per-file/manage", json={})
    assert resp.status_code == 201, resp.text
    dep = _wait_succeeded(container, resp.json()["id"])
    assert dep["status"] == "succeeded"
    managed = container.store.get_model(f"managed:{dep['model_id']}")
    assert managed["metadata"]["gguf_path"] == str(gguf)
    assert gguf.exists()


def test_manage_missing_record_returns_404(client: TestClient) -> None:
    resp = client.post("/api/models/local:gguf:missing/manage", json={})
    assert resp.status_code == 404


def test_manage_non_discovered_record_returns_400(client: TestClient, container: AppContainer) -> None:
    container.store.upsert_model(
        {
            "uid": "managed:already",
            "model_id": "already",
            "name": "Already",
            "category": "text",
            "source": "managed",
            "runtime": "llamacpp",
            "status": "stopped",
        }
    )
    resp = client.post("/api/models/managed:already/manage", json={})
    assert resp.status_code == 400
    assert "仅可托管扫描接入" in resp.json()["detail"]
