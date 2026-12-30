"""Regression tests for the shared HTTP hardening layer (``http_security``).

Covers Host allowlist, token gate, same-origin write guard, Sec-Fetch-Site
rejection, security headers, request-body cap, CLI non-loopback token gate and
exception desensitization. These tests build minimal apps directly against the
shared helpers so they stay offline and hermetic.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from local_ai_hub import http_security
from local_ai_hub.http_security import (
    DEFAULT_MAX_BODY_BYTES,
    HostAllowlistMiddleware,
    install_security,
    is_loopback_host,
    resolve_token,
)


def _build_app(
    *,
    token: str = "",
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    allowed_hosts: list[str] | None = None,
) -> FastAPI:
    app = FastAPI()
    install_security(
        app,
        allowed_hosts=allowed_hosts,
        expected_token=token,
        max_body_bytes=max_body_bytes,
    )

    @app.get("/api/health")
    def _health() -> dict[str, Any]:
        return {"status": "ok"}

    @app.get("/api/items")
    def _items() -> dict[str, Any]:
        return {"items": []}

    @app.post("/api/items")
    def _add_item(payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "payload": payload}

    return app


def _client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"})


# --------------------------------------------------------------------- Host


def test_spoofed_host_rejected() -> None:
    client = _client(_build_app())
    resp = client.get("/api/health", headers={"Host": "evil.example"})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Invalid host header"


def test_loopback_host_allowed() -> None:
    client = _client(_build_app())
    assert client.get("/api/health").status_code == 200


def test_allowed_lan_host_accepted() -> None:
    app = _build_app(allowed_hosts=["127.0.0.1", "localhost", "::1", "192.168.1.50"])
    client = TestClient(app, base_url="http://192.168.1.50:8765", headers={"Origin": "http://192.168.1.50:8765"})
    assert client.get("/api/health").status_code == 200


def test_host_middleware_is_attached_to_app() -> None:
    app = _build_app()
    middleware_classes = {middleware.cls for middleware in app.user_middleware}
    assert HostAllowlistMiddleware in middleware_classes


# -------------------------------------------------------------------- token


def test_missing_and_wrong_token_rejected() -> None:
    client = _client(_build_app(token="s3cret-token"))
    assert client.get("/api/items").status_code == 401
    assert client.get("/api/items", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/items", headers={"X-API-Token": "wrong"}).status_code == 401


def test_bearer_and_x_api_token_accepted() -> None:
    client = _client(_build_app(token="s3cret-token"))
    assert client.get("/api/items", headers={"Authorization": "Bearer s3cret-token"}).status_code == 200
    assert client.get("/api/items", headers={"X-API-Token": "s3cret-token"}).status_code == 200


def test_health_exempt_from_token_gate() -> None:
    client = _client(_build_app(token="s3cret-token"))
    assert client.get("/api/health").status_code == 200


def test_token_resolution_prefers_explicit_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAH_API_TOKEN", "env-token")
    assert resolve_token("cli-token") == "cli-token"
    assert resolve_token(None) == "env-token"


# ------------------------------------------------------------- same-origin


def test_cross_origin_write_rejected() -> None:
    client = _client(_build_app())
    resp = client.post(
        "/api/items",
        json={"name": "x"},
        headers={"Origin": "https://evil.example"},
    )
    assert resp.status_code == 403


def test_missing_origin_write_rejected() -> None:
    client = TestClient(_build_app(), base_url="http://127.0.0.1")
    resp = client.post("/api/items", json={"name": "x"})
    assert resp.status_code == 403


def test_same_origin_write_allowed() -> None:
    client = _client(_build_app())
    resp = client.post("/api/items", json={"name": "x"})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


def test_sec_fetch_site_cross_site_get_rejected() -> None:
    client = _client(_build_app())
    resp = client.get("/api/items", headers={"Sec-Fetch-Site": "cross-site"})
    assert resp.status_code == 403
    assert resp.headers["cache-control"] == "no-store"


# ------------------------------------------------------------ headers/cache


def test_security_headers_present() -> None:
    resp = _client(_build_app()).get("/api/health")
    assert "default-src 'self'" in resp.headers["content-security-policy"]
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert resp.headers["cache-control"] == "no-store"


# ---------------------------------------------------------------- body cap


def test_oversized_content_length_rejected_413() -> None:
    client = _client(_build_app(max_body_bytes=512))
    payload = {"blob": "x" * 2048}
    resp = client.post("/api/items", json=payload)
    assert resp.status_code == 413


def test_small_body_under_limit_passes() -> None:
    client = _client(_build_app(max_body_bytes=512))
    resp = client.post("/api/items", json={"name": "ok"})
    assert resp.status_code == 200


# ------------------------------------------------------------- CLI gates


def test_serve_rejects_non_loopback_without_token(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    import local_ai_hub.cli as cli

    class FakeService:
        def __init__(self, paths=None, auto_scan=False):
            pass

        def wait_for_auto_scan(self, timeout=1.0):
            pass

        def wait_for_auto_sync(self, timeout=1.0):
            pass

    monkeypatch.setattr(cli, "HubService", FakeService)
    monkeypatch.setattr(cli, "create_app", lambda **kwargs: object())
    fake_uvicorn = types.ModuleType("uvicorn")
    fake_uvicorn.run = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)

    rc = cli.main(["serve", "--host", "0.0.0.0", "--allow-host", "my-pc.local"])
    assert rc == 2
    assert "令牌" in capsys.readouterr().err


def test_serve_allows_loopback_without_token(monkeypatch: pytest.MonkeyPatch) -> None:
    import local_ai_hub.cli as cli

    class FakeService:
        def __init__(self, paths=None, auto_scan=False):
            pass

        def wait_for_auto_scan(self, timeout=1.0):
            pass

        def wait_for_auto_sync(self, timeout=1.0):
            pass

    monkeypatch.setattr(cli, "HubService", FakeService)
    monkeypatch.setattr(cli, "create_app", lambda **kwargs: object())
    fake_uvicorn = types.ModuleType("uvicorn")
    fake_uvicorn.run = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)

    assert cli.main(["serve", "--host", "127.0.0.1"]) == 0


def test_lifecycle_cli_rejects_non_loopback_without_token(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path
) -> None:
    from local_ai_hub.lifecycle import cli as lifecycle_cli

    captured: dict[str, Any] = {}

    def fake_run(target: str, **kwargs: Any) -> None:
        captured.update(kwargs)

    monkeypatch.setattr("uvicorn.run", fake_run)
    rc = lifecycle_cli.main(["--no-browser", "--host", "0.0.0.0", "--data-dir", str(tmp_path)])
    assert rc == 2
    assert "令牌" in capsys.readouterr().err
    assert captured == {}


def test_lifecycle_cli_allows_loopback_without_token(monkeypatch: pytest.MonkeyPatch) -> None:
    from local_ai_hub.lifecycle import cli as lifecycle_cli

    captured: dict[str, Any] = {}

    def fake_run(target: str, **kwargs: Any) -> None:
        captured.update(kwargs)

    monkeypatch.setattr("uvicorn.run", fake_run)
    assert lifecycle_cli.main(["--no-browser", "--host", "127.0.0.1", "--port", "8877"]) == 0
    assert captured["host"] == "127.0.0.1"


def test_is_loopback_host_helper() -> None:
    assert is_loopback_host("127.0.0.1")
    assert is_loopback_host("localhost")
    assert is_loopback_host("::1")
    assert not is_loopback_host("0.0.0.0")
    assert not is_loopback_host("192.168.1.50")


# ------------------------------------------------------- error desensitization


def test_mcp_internal_error_does_not_leak_exception() -> None:
    from local_ai_hub.lifecycle.services.mcp import McpServer

    class _FakeRegistry:
        def list_tools(self) -> list[Any]:
            return []

        def execute(self, name: str, arguments: Any, allow_write: bool = True) -> Any:
            raise RuntimeError("secret-stack-trace-999")

    server = McpServer(SimpleNamespace(paths=SimpleNamespace(data_dir=Path("."))), registry=_FakeRegistry())
    response = server.handle_message(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "boom", "arguments": {}}}
    )
    assert response is not None
    message = response["error"]["message"]
    assert "secret-stack-trace-999" not in message
    assert message == "服务器内部错误，详情已写入本地日志"


def test_endpoint_internal_error_does_not_leak_exception(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from local_ai_hub.lifecycle.api.routes_endpoints import router
    from local_ai_hub.lifecycle.services.endpoints import EndpointService

    def _explode(self: Any, payload: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("endpoint-leak-777")

    monkeypatch.setattr(EndpointService, "add_endpoint", _explode)

    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.state.container = SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path))
    client = TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"})

    resp = client.post("/api/endpoints", json={"name": "x", "base_url": "http://127.0.0.1:8081/v1"})
    assert resp.status_code == 500
    body = resp.json()
    assert "endpoint-leak-777" not in body["detail"]
    assert body["detail"] == "服务器内部错误，详情已写入本地日志"
    assert body["error"]["code"] == "endpoint_internal_error"


def test_lifecycle_factory_installs_shared_guard() -> None:
    """The standalone lifecycle app factory must attach the same host guard."""

    from local_ai_hub.lifecycle.main import create_app

    stub = SimpleNamespace(paths=SimpleNamespace(web_dir=Path(".")))
    app = create_app(container=stub)
    classes = {middleware.cls for middleware in app.user_middleware}
    assert HostAllowlistMiddleware in classes

    client = TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"})
    assert client.get("/api/health", headers={"Host": "evil.example"}).status_code == 400


def test_http_security_module_exports_expected_names() -> None:
    assert hasattr(http_security, "install_security")
    assert hasattr(http_security, "token_matches")
    assert hasattr(http_security, "extract_token")
