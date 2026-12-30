"""Offline, fast tests for the Open WebUI compatibility bridge.

Covers: default no listener, config persistence/redaction, loopback-only bind,
token gate (401), chat-model filtering, non-streaming / streaming completions
forwarded to a fake workbench, 404/405 handling, idempotent stop and the
FastAPI route wiring. No real model, network call or installed frontend is
required.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from local_ai_hub.lifecycle.api.routes_open_webui import router
from local_ai_hub.lifecycle.services.open_webui import OpenWebUiError, OpenWebUiService

MODELS: list[dict[str, Any]] = [
    {"uid": "chat-a", "name": "聊天模型 A", "workbench_type": "chat", "supported": True},
    {"uid": "img-b", "name": "图像模型 B", "workbench_type": "image", "supported": True},
    {"uid": "chat-c", "name": "聊天模型 C（不可用）", "workbench_type": "chat", "supported": False},
]

RECORDS: dict[str, dict[str, Any]] = {
    "chat-a": {"uid": "chat-a", "name": "聊天模型 A", "runtime": "ollama", "runtime_model": "qwen3:8b"},
}


class FakeStore:
    def __init__(self, records: dict[str, dict[str, Any]]) -> None:
        self._records = records

    def get_model(self, uid: str) -> dict[str, Any] | None:
        return self._records.get(uid)


class FakeWorkbench:
    def __init__(self, models: list[dict[str, Any]]) -> None:
        self.models = models
        self.run_calls: list[tuple[str, dict[str, Any]]] = []
        self.stream_calls: list[tuple[str, dict[str, Any]]] = []

    def list_models(self) -> list[dict[str, Any]]:
        return [dict(m) for m in self.models]

    def run(self, uid: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.run_calls.append((uid, payload))
        return {"text": "你好，这是本地回复", "metrics": {"prompt_eval_count": 11, "eval_count": 7}}

    def chat_stream(self, record: dict[str, Any], payload: dict[str, Any]) -> Iterator[dict[str, Any]]:
        self.stream_calls.append((record["uid"], payload))
        yield {"type": "delta", "text": "你好，"}
        yield {"type": "delta", "text": "世界"}
        yield {
            "type": "done",
            "text": "你好，世界",
            "metrics": {"prompt_eval_count": 11, "eval_count": 7},
            "cancelled": False,
            "failed": False,
        }


class FakeContainer:
    def __init__(self, tmp_path: Path, models: list[dict[str, Any]] | None = None) -> None:
        self.paths = SimpleNamespace(data_dir=tmp_path)
        self.store = FakeStore(RECORDS)
        self.workbench = FakeWorkbench(models or MODELS)
        self.open_webui = OpenWebUiService(self)


@pytest.fixture()
def service(tmp_path: Path) -> Iterator[OpenWebUiService]:
    container = FakeContainer(tmp_path)
    svc = container.open_webui
    yield svc
    svc.close()


# ------------------------------------------------------------- default state
def test_default_does_not_listen(service: OpenWebUiService) -> None:
    status = service.status()
    assert status["bridge_running"] is False
    assert status["bridge_url"] is None
    assert status["enabled"] is False
    assert status["token_set"] is True
    assert len(status["token_hint"]) == 4
    # Only supported chat models are advertised.
    assert [m["id"] for m in status["models"]] == ["chat-a"]

    config_file = service._config_path()
    assert config_file.exists()
    persisted = json.loads(config_file.read_text(encoding="utf-8"))
    assert persisted["bridge_token"]
    assert persisted["enabled"] is False


def test_config_persisted_and_redacted(service: OpenWebUiService) -> None:
    saved = service.save_config(frontend_url="http://127.0.0.1:9001", port=12000, enabled=True)
    persisted = json.loads(service._config_path().read_text(encoding="utf-8"))
    assert persisted["frontend_url"] == "http://127.0.0.1:9001"
    assert persisted["port"] == 12000
    assert persisted["enabled"] is True
    assert persisted["bridge_token"]

    assert saved["frontend_url"] == "http://127.0.0.1:9001"
    assert saved["port"] == 12000
    assert "bridge_token" not in json.dumps(saved, ensure_ascii=False)
    assert saved["token_hint"] == persisted["bridge_token"][-4:]

    with pytest.raises(OpenWebUiError, match="http"):
        service.save_config(frontend_url="ftp://127.0.0.1:3000")
    with pytest.raises(OpenWebUiError, match="内嵌"):
        service.save_config(frontend_url="http://user:pass@127.0.0.1:3000")
    with pytest.raises(OpenWebUiError, match="端口"):
        service.save_config(port=80)
    with pytest.raises(OpenWebUiError, match="端口"):
        service.save_config(port=70000)


# --------------------------------------------------------------- bridge HTTP
def test_start_binds_loopback_only(service: OpenWebUiService) -> None:
    status = service.start_bridge(port=0)
    try:
        assert status["bridge_running"] is True
        assert status["bridge_url"].startswith("http://127.0.0.1:")
        assert status["bridge_url"].endswith("/v1")
        assert service._server is not None
        assert service._server.server_address[0] == "127.0.0.1"
        persisted = json.loads(service._config_path().read_text(encoding="utf-8"))
        assert persisted["enabled"] is True
    finally:
        service.stop_bridge()
    assert service.status()["bridge_running"] is False


def test_401_without_or_wrong_token(service: OpenWebUiService) -> None:
    service.start_bridge(port=0)
    try:
        base = service.bridge_url
        assert base is not None

        no_token = httpx.get(base + "/models")
        assert no_token.status_code == 401
        assert no_token.json()["error"]["code"] == "invalid_token"

        wrong = httpx.post(
            base + "/chat/completions",
            json={"model": "chat-a", "messages": [{"role": "user", "content": "hi"}]},
            headers={"Authorization": "Bearer wrong-token"},
        )
        assert wrong.status_code == 401

        api_key = httpx.get(base + "/models", headers={"X-API-Key": "nope"})
        assert api_key.status_code == 401
    finally:
        service.stop_bridge()


def test_models_endpoint_filters_chat(service: OpenWebUiService) -> None:
    service.start_bridge(port=0)
    try:
        base = service.bridge_url
        token = service.reveal_token()["token"]
        resp = httpx.get(base + "/models", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["object"] == "list"
        assert [m["id"] for m in body["data"]] == ["chat-a"]
    finally:
        service.stop_bridge()


def test_chat_completion_non_stream(service: OpenWebUiService) -> None:
    service.start_bridge(port=0)
    try:
        base = service.bridge_url
        token = service.reveal_token()["token"]
        resp = httpx.post(
            base + "/chat/completions",
            json={
                "model": "chat-a",
                "messages": [{"role": "user", "content": "你好"}],
                "temperature": 0.5,
                "max_tokens": 128,
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["object"] == "chat.completion"
        assert body["model"] == "chat-a"
        assert body["choices"][0]["message"]["content"] == "你好，这是本地回复"
        assert body["choices"][0]["finish_reason"] == "stop"
        assert body["usage"] == {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}

        uid, payload = service.container.workbench.run_calls[0]
        assert uid == "chat-a"
        assert payload["type"] == "chat"
        assert payload["messages"][0]["content"] == "你好"
        assert payload["temperature"] == 0.5

        missing = httpx.post(
            base + "/chat/completions",
            json={"model": "missing-uid", "messages": [{"role": "user", "content": "hi"}]},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert missing.status_code == 400
        assert "missing-uid" in missing.json()["error"]["message"]
    finally:
        service.stop_bridge()


def test_chat_completion_stream(service: OpenWebUiService) -> None:
    service.start_bridge(port=0)
    try:
        base = service.bridge_url
        token = service.reveal_token()["token"]
        resp = httpx.post(
            base + "/chat/completions",
            json={
                "model": "chat-a",
                "messages": [{"role": "user", "content": "讲个故事"}],
                "stream": True,
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers["content-type"]

        lines = [ln for ln in resp.text.splitlines() if ln.startswith("data: ")]
        assert lines[-1] == "data: [DONE]"
        chunks = [json.loads(ln[6:]) for ln in lines[:-1]]
        assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
        content = "".join(chunk["choices"][0]["delta"].get("content") or "" for chunk in chunks[:-1])
        assert content == "你好，世界"

        uid, payload = service.container.workbench.stream_calls[0]
        assert uid == "chat-a"
        assert payload["type"] == "chat"
        assert payload["messages"][0]["content"] == "讲个故事"
    finally:
        service.stop_bridge()


def test_unknown_path_and_method(service: OpenWebUiService) -> None:
    service.start_bridge(port=0)
    try:
        base = service.bridge_url
        token = service.reveal_token()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        assert httpx.get(base + "/v1/nope", headers=headers).status_code == 404
        assert httpx.post(base + "/models", headers=headers).status_code == 405
        assert httpx.delete(base + "/chat/completions", headers=headers).status_code == 405
    finally:
        service.stop_bridge()


def test_stop_idempotent_and_close(service: OpenWebUiService) -> None:
    service.start_bridge(port=0)
    service.stop_bridge()
    service.stop_bridge()
    assert service.status()["bridge_running"] is False
    service.close()
    service.close()
    assert service.status()["bridge_running"] is False


def test_reveal_token_only_native_ui(service: OpenWebUiService) -> None:
    full = service.reveal_token()["token"]
    assert len(full) >= 32
    status_json = json.dumps(service.status(), ensure_ascii=False)
    assert full not in status_json
    guide = json.dumps(service.connection_guide(), ensure_ascii=False)
    assert full not in guide


# --------------------------------------------------------------- route wiring
@pytest.fixture()
def route_client(tmp_path: Path) -> Iterator[TestClient]:
    container = FakeContainer(tmp_path)
    # Let the route-level start use an ephemeral port so the test never depends
    # on the default 11435 being free on the dev machine.
    container.open_webui._config["port"] = 0
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.state.container = container
    with TestClient(app) as client:
        yield client
    container.open_webui.close()


def test_route_status(route_client: TestClient) -> None:
    resp = route_client.get("/api/open-webui/status")
    assert resp.status_code == 200
    status = resp.json()
    assert status["bridge_running"] is False
    assert "bridge_token" not in json.dumps(status, ensure_ascii=False)


def test_route_config_validation(route_client: TestClient) -> None:
    ok = route_client.post("/api/open-webui/config", json={"port": 12000, "enabled": True})
    assert ok.status_code == 200
    assert ok.json()["config"]["port"] == 12000

    bad = route_client.post("/api/open-webui/config", json={"frontend_url": "ftp://x"})
    assert bad.status_code == 400
    assert "http" in bad.json()["detail"]


def test_route_bridge_start_and_stop(route_client: TestClient) -> None:
    started = route_client.post("/api/open-webui/bridge/start")
    assert started.status_code == 200
    status = started.json()["status"]
    assert status["bridge_running"] is True
    assert status["bridge_url"].startswith("http://127.0.0.1:")

    stopped = route_client.post("/api/open-webui/bridge/stop")
    assert stopped.status_code == 200
    assert stopped.json()["status"]["bridge_running"] is False


def test_route_test_frontend(route_client: TestClient) -> None:
    resp = route_client.post("/api/open-webui/test", json={})
    assert resp.status_code == 200
    probe = resp.json()["probe"]
    assert probe["reachable"] is False
    assert probe["error"] is not None

    bad = route_client.post("/api/open-webui/test", json={"frontend_url": "ftp://x"})
    assert bad.status_code == 400
