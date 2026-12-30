"""Regression tests for the embedded MCP HTTP server."""

from __future__ import annotations

import socket
import urllib.error
import urllib.request

import pytest

from local_ai_hub.desktop.mcp_http import McpHttpServer


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_start_disables_uvicorn_dictconfig(monkeypatch) -> None:
    uvicorn = pytest.importorskip("uvicorn")
    fastapi = pytest.importorskip("fastapi")

    captured: dict[str, object] = {}
    original_config = uvicorn.Config

    class CapturingConfig(original_config):  # type: ignore[misc, valid-type]
        def __init__(self, *args, **kwargs):
            captured.update(kwargs)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(uvicorn, "Config", CapturingConfig)

    class _Container:
        # Minimal surface used by routes_mcp only when a request is made.
        pass

    server = McpHttpServer(_Container(), port=_free_port())
    assert fastapi is not None
    try:
        endpoint = server.start()
        assert server.running
        assert endpoint.startswith("http://127.0.0.1:")
        assert captured.get("log_config") is None
        assert captured.get("log_level") == "error"
        with urllib.request.urlopen(endpoint.replace("/api/mcp", "/api/health"), timeout=5) as resp:
            assert resp.status == 200
            assert b"mcp-http" in resp.read()
    finally:
        server.stop()
    assert not server.running


def test_mcp_http_bridge_requires_independent_token() -> None:
    pytest.importorskip("uvicorn")
    pytest.importorskip("fastapi")

    class _MCP:
        def handle_message(self, payload):
            return {"jsonrpc": "2.0", "id": payload.get("id"), "result": {"ok": True}}

    class _Container:
        mcp = _MCP()

    server = McpHttpServer(_Container(), port=_free_port())
    try:
        endpoint = server.start()
        token = server.token()
        assert len(token) >= 32
        base = endpoint.replace("/api/mcp", "")

        def post(headers=None, body=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}'):
            req = urllib.request.Request(
                endpoint,
                data=body,
                headers={"Content-Type": "application/json", **(headers or {})},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, resp.read()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read()

        status, _ = post()
        assert status in {401, 403}
        status_ok, _ = post({"X-API-Token": token})
        assert status_ok == 200
    finally:
        server.stop()
