"""External (upstream) MCP bridge tests: blender-mcp style HTTP / SSE / stdio transports.

A fake MCP server is served in-process (``http.server.ThreadingHTTPServer``) for the
Streamable HTTP and legacy HTTP+SSE transports, and a tiny stdio JSON-RPC script is
generated per test for the stdio transport.  No real Blender or network is used.
"""

from __future__ import annotations

import copy
import json
import queue
import subprocess
import sys
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.main import create_app
from local_ai_hub.lifecycle.services import assistant as asst_mod
from local_ai_hub.lifecycle.services import external_mcp as ext_mod
from local_ai_hub.lifecycle.services.external_mcp import (
    TOOL_PREFIX,
    ExternalMcpError,
    ExternalMcpService,
    parse_qualified_tool_name,
    qualified_tool_name,
)
from local_ai_hub.lifecycle.services.tools import ToolError

from .conftest import ROOT
from .test_deploy_engine import FakeOllamaAdapter, StubHardwareDetector

FAKE_TOOLS = [
    {"name": "echo", "description": "Echo text back", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
    {"name": "add", "description": "Add two numbers", "inputSchema": {"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}}}},
    {"name": "fail", "description": "Always reports an error", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "boom", "description": "Returns a JSON-RPC error", "inputSchema": {"type": "object", "properties": {}}},
]


def _rpc_reply(message: dict) -> dict | None:
    """Minimal MCP semantics shared by the fake HTTP/SSE servers."""

    mid = message.get("id")
    method = message.get("method")
    if mid is None:
        return None  # notification
    if method == "initialize":
        params = message.get("params") or {}
        result = {
            "protocolVersion": params.get("protocolVersion", "2025-03-26"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "Fake MCP", "version": "9.9.9"},
            "instructions": "fake upstream MCP server",
        }
    elif method == "tools/list":
        result = {"tools": FAKE_TOOLS}
    elif method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "echo":
            result = {"content": [{"type": "text", "text": "echo: " + json.dumps(args, ensure_ascii=False)}]}
        elif name == "add":
            total = args.get("a", 0) + args.get("b", 0)
            result = {"content": [{"type": "text", "text": str(total)}], "structuredContent": {"sum": total}}
        elif name == "fail":
            result = {"content": [{"type": "text", "text": "boom"}], "isError": True}
        elif name == "boom":
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message": "kaboom"}}
        else:
            result = {"content": [{"type": "text", "text": f"unknown tool {name}"}], "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


class _FakeMcpServer:
    """Threaded fake MCP server exposing Streamable HTTP (/mcp, /mcp-sse) and legacy SSE (/sse)."""

    def __init__(self) -> None:
        self.sse_queues: list[queue.Queue[str]] = []
        self.requests: list[dict] = []
        self.session_checks = 0
        state = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args, **kwargs):  # noqa: D401 - silence test output
                return None

            def _read_json(self) -> dict:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                return json.loads(raw.decode("utf-8"))

            def _send(self, status: int, body: bytes = b"", content_type: str | None = None, extra: dict | None = None) -> None:
                self.send_response(status)
                if content_type:
                    self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                message = self._read_json()
                state.requests.append({"path": path, "message": message})
                if path == "/messages":
                    reply = _rpc_reply(message)
                    if reply is not None:
                        payload = json.dumps(reply, ensure_ascii=False)
                        for q in list(state.sse_queues):
                            q.put(payload)
                    self._send(202)
                    return
                if path not in {"/mcp", "/mcp-sse"}:
                    self._send(404, b"not found", "text/plain")
                    return
                if message.get("method") != "initialize":
                    if not self.headers.get("Mcp-Session-Id"):
                        state.session_checks += 1
                        self._send(400, b"missing Mcp-Session-Id", "text/plain")
                        return
                reply = _rpc_reply(message)
                if reply is None:
                    self._send(202)
                    return
                body = json.dumps(reply, ensure_ascii=False).encode("utf-8")
                extra = {"Mcp-Session-Id": "fake-session-42"}
                if path == "/mcp-sse":
                    sse = b"event: message\ndata: " + body + b"\n\n"
                    self._send(200, sse, "text/event-stream", extra)
                else:
                    self._send(200, body, "application/json", extra)

            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                if path != "/sse":
                    self._send(404, b"not found", "text/plain")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                my_queue: queue.Queue[str] = queue.Queue()
                state.sse_queues.append(my_queue)
                try:
                    self.wfile.write(b"event: endpoint\ndata: /messages?sid=abc\n\n")
                    self.wfile.flush()
                    while not state.stopping:
                        try:
                            payload = my_queue.get(timeout=0.1)
                        except queue.Empty:
                            continue
                        self.wfile.write(b"event: message\ndata: " + payload.encode("utf-8") + b"\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return
                finally:
                    if my_queue in state.sse_queues:
                        state.sse_queues.remove(my_queue)

        self.stopping = False
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True, name="fake-mcp-http")
        self.thread.start()

    def url(self, path: str = "/mcp") -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def close(self) -> None:
        self.stopping = True
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def fake_mcp():
    server = _FakeMcpServer()
    yield server
    server.close()


@pytest.fixture
def container(app_paths, monkeypatch):
    # Never touch the developer machine's real blender-mcp directory / ports during unit tests.
    monkeypatch.setattr(ExternalMcpService, "blender_mcp_dir", staticmethod(lambda: None))
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    c = AppContainer(app_paths, hardware=StubHardwareDetector(), adapters={"ollama": FakeOllamaAdapter()})
    yield c
    c.close()


@pytest.fixture
def fake_stdio(tmp_path: Path) -> Path:
    script = tmp_path / "fake_stdio_mcp.py"
    script.write_text(
        textwrap.dedent(
            """
            import json, sys
            TOOLS = [{"name": "ping", "description": "Ping over stdio", "inputSchema": {"type": "object", "properties": {"x": {"type": "string"}}}}]
            for line in sys.stdin:
                line = line.strip()
                if not line:
                    continue
                msg = json.loads(line)
                mid = msg.get("id")
                if mid is None:
                    continue
                method = msg.get("method")
                if method == "initialize":
                    res = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": "Fake Stdio MCP", "version": "0.2.0"}}
                elif method == "tools/list":
                    res = {"tools": TOOLS}
                elif method == "tools/call":
                    args = (msg.get("params") or {}).get("arguments") or {}
                    res = {"content": [{"type": "text", "text": "pong:" + json.dumps(args, ensure_ascii=False)}]}
                else:
                    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "not found"}}) + "\\n")
                    sys.stdout.flush()
                    continue
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}, ensure_ascii=False) + "\\n")
                sys.stdout.flush()
            """
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    return script


def _add_http_server(ext: ExternalMcpService, fake: _FakeMcpServer, *, transport: str = "http", path: str = "/mcp", name: str = "Fake MCP") -> dict:
    entry = ext.add_server({"name": name, "transport": transport, "url": fake.url(path)})
    return entry


# ---------------------------------------------------------------- qualified names
def test_qualified_tool_name_roundtrip():
    assert qualified_tool_name("blender", "get_scene_info") == "ext__blender__get_scene_info"
    assert TOOL_PREFIX == "ext__"
    assert parse_qualified_tool_name("ext__blender__get_scene_info") == ("blender", "get_scene_info")
    # tool names may contain double underscores themselves
    assert parse_qualified_tool_name("ext__my_server__a__b") == ("my_server", "a__b")


# ------------------------------------------------------------------------ HTTP
def test_external_mcp_http_transport_probe_call_and_registry(container, fake_mcp):
    ext = container.external_mcp
    entry = _add_http_server(ext, fake_mcp)
    sid = entry["id"]
    assert entry["status"] == "unknown" and entry["tools_count"] == 0
    before = len(container.tools.list_tools())

    probe = ext.probe(sid)
    assert probe["ok"] is True, probe
    assert probe["transport"] == "http"
    assert probe["url"] == fake_mcp.url("/mcp")
    assert probe["server_name"] == "Fake MCP" and probe["server_version"] == "9.9.9"
    assert probe["protocol_version"] == "2025-03-26"
    assert probe["tools_count"] == 4
    assert probe["tools_preview"] == ["echo", "add", "fail", "boom"]
    assert probe["error"] is None and probe["elapsed_ms"] >= 0
    # the server enforces the Mcp-Session-Id header after initialize
    assert fake_mcp.session_checks == 0
    assert any(r["message"].get("method") == "notifications/initialized" for r in fake_mcp.requests)

    overview = ext.overview()
    assert overview["counts"]["servers"] == 1 and overview["counts"]["enabled"] == 1 and overview["counts"]["online"] == 1
    assert overview["counts"]["tools"] == 4
    assert overview["servers"][0]["status"] == "online"
    assert overview["servers"][0]["resolved"]["transport"] == "http"

    cached = ext.list_tools(sid)
    assert [t["qualified_name"] for t in cached] == [
        "ext__fake_mcp__echo",
        "ext__fake_mcp__add",
        "ext__fake_mcp__fail",
        "ext__fake_mcp__boom",
    ] or [t["name"] for t in cached] == ["echo", "add", "fail", "boom"]
    assert [t["name"] for t in cached] == ["echo", "add", "fail", "boom"]
    assert all(t["qualified_name"].startswith(TOOL_PREFIX) for t in cached)

    # registry exposes external tools next to the built-in ones
    tools = container.tools.list_tools()
    assert len(tools) == before + 4
    ext_tools = {t["name"]: t for t in tools if t.get("external")}
    assert set(ext_tools) == {t["qualified_name"] for t in cached}
    echo_tool = next(t for t in tools if t["name"].endswith("__echo"))
    assert echo_tool["external"] is True and echo_tool["write"] is True
    assert echo_tool["inputSchema"]["properties"]["text"]["type"] == "string"
    assert "Fake MCP" in echo_tool["description"]
    qualified = echo_tool["name"]
    assert container.tools.has_tool(qualified) is True

    # tool call through the platform registry
    result = container.tools.execute(qualified, {"text": "你好"}, allow_write=True)
    assert result["ok"] is True and result["is_error"] is False
    assert result["tool"] == "echo" and result["server_id"] == sid and result["transport"] == "http"
    assert result["text"].startswith("echo: ") and "你好" in result["text"]

    # structuredContent + numeric result via call_tool
    add = ext.call_tool(sid, "add", {"a": 2, "b": 40})
    assert add["ok"] is True and add["text"] == "42" and add["structured"] == {"sum": 42}
    # isError result is surfaced but does not raise
    failed = ext.call_tool(sid, "fail", {})
    assert failed["ok"] is False and failed["is_error"] is True and failed["text"] == "boom"
    # JSON-RPC error raises ExternalMcpError
    with pytest.raises(ExternalMcpError, match="kaboom"):
        ext.call_tool(sid, "boom", {})

    # write gating: external tools count as write operations
    with pytest.raises(ToolError, match="写操作已被禁用"):
        container.tools.execute(qualified, {"text": "x"}, allow_write=False)

    # block / unblock a single tool
    ext.set_blocked_tools(sid, ["echo"])
    names = {t["name"] for t in container.tools.list_tools() if t.get("external")}
    assert qualified not in names and len(names) == 3
    with pytest.raises(ToolError, match="不可用"):
        container.tools.execute(qualified, {"text": "x"}, allow_write=True)
    with pytest.raises(ExternalMcpError, match="屏蔽"):
        ext.call_tool(sid, "echo", {"text": "x"})
    ext.set_blocked_tools(sid, [])

    # disable / enable the server
    ext.set_enabled(sid, False)
    assert not [t for t in container.tools.list_tools() if t.get("external")]
    assert ext.overview()["servers"][0]["status"] == "disabled"
    with pytest.raises(ExternalMcpError, match="已停用"):
        ext.call_tool(sid, "echo", {"text": "x"})
    ext.set_enabled(sid, True)
    assert len([t for t in container.tools.list_tools() if t.get("external")]) == 4

    # unknown server / unknown tool / bad arguments
    with pytest.raises(ExternalMcpError, match="未知的外部 MCP 服务器"):
        ext.call_tool("nope", "echo", {})
    with pytest.raises(ToolError, match="不可用"):
        container.tools.execute("ext__nope__echo", {}, allow_write=True)
    with pytest.raises(ExternalMcpError, match="arguments 必须是对象"):
        ext.call_tool(sid, "echo", "not-a-dict")  # type: ignore[arg-type]

    # remove
    removed = ext.remove_server(sid)
    assert removed["removed"] == sid
    assert len(container.tools.list_tools()) == before
    assert not [t for t in container.tools.list_tools() if t.get("external")]


def test_external_mcp_http_sse_reply_style(container, fake_mcp):
    """Streamable HTTP servers may answer a POST with a text/event-stream body."""

    ext = container.external_mcp
    entry = _add_http_server(ext, fake_mcp, path="/mcp-sse")
    probe = ext.probe(entry["id"])
    assert probe["ok"] is True, probe
    assert probe["tools_count"] == 4 and probe["transport"] == "http"
    res = ext.call_tool(entry["id"], "echo", {"text": "sse-reply"})
    assert res["ok"] is True and "sse-reply" in res["text"]


def test_external_mcp_auto_transport_falls_back_to_http_alt_url(container, fake_mcp):
    """transport=auto tries the HTTP bridge candidates (url, alt_urls, trailing-slash variants)."""

    ext = container.external_mcp
    entry = ext.add_server(
        {
            "id": "bridge",
            "name": "Blender bridge (fake)",
            "transport": "auto",
            "url": fake_mcp.url("/mcp"),
            "alt_urls": [fake_mcp.url("/")],
        }
    )
    # "/" is not served by the fake server → auto must keep /mcp and succeed
    probe = ext.probe(entry["id"])
    assert probe["ok"] is True and probe["transport"] == "http" and probe["url"] == fake_mcp.url("/mcp")
    assert probe["server_name"] == "Fake MCP"


def test_external_mcp_probe_failure_is_recorded_not_raised(container, fake_mcp):
    ext = container.external_mcp
    entry = ext.add_server({"name": "dead", "transport": "http", "url": "http://127.0.0.1:9/mcp"})
    probe = ext.probe(entry["id"], timeout=1.0)
    assert probe["ok"] is False and probe["error"]
    overview = ext.overview()
    server = overview["servers"][0]
    assert server["status"] == "offline" and server["last_probe"]["ok"] is False
    # probe_all reports the enabled servers
    all_results = ext.probe_all(timeout=1.0)
    assert len(all_results) == 1 and all_results[0]["ok"] is False
    # unknown server id raises
    with pytest.raises(ExternalMcpError, match="未知的外部 MCP 服务器"):
        ext.probe("nope")
    # invalid definitions
    with pytest.raises(ExternalMcpError, match="不支持的传输方式"):
        ext.add_server({"name": "bad", "transport": "carrier-pigeon", "url": "http://127.0.0.1:1/mcp"})
    with pytest.raises(ExternalMcpError, match="url"):
        ext.add_server({"name": "nourl", "transport": "http", "url": ""})
    with pytest.raises(ExternalMcpError, match="无效的服务地址"):
        ext.add_server({"name": "badurl", "transport": "http", "url": "ftp://example"})
    with pytest.raises(ExternalMcpError, match="command"):
        ext.add_server({"name": "nocmd", "transport": "stdio", "command": ""})


# ------------------------------------------------------------------------- SSE
def test_external_mcp_legacy_sse_transport_probe_and_call(container, fake_mcp):
    ext = container.external_mcp
    entry = _add_http_server(ext, fake_mcp, transport="sse", path="/sse", name="Legacy SSE")
    probe = ext.probe(entry["id"])
    assert probe["ok"] is True, probe
    assert probe["transport"] == "sse" and probe["url"] == fake_mcp.url("/sse")
    assert probe["server_name"] == "Fake MCP" and probe["tools_count"] == 4
    res = ext.call_tool(entry["id"], "echo", {"text": "via-sse"})
    assert res["ok"] is True and res["transport"] == "sse" and "via-sse" in res["text"]
    # messages were POSTed to the endpoint announced by the SSE "endpoint" event
    assert any(r["path"] == "/messages" for r in fake_mcp.requests)
    # SSE endpoint rejections surface cleanly
    bad = ext.add_server({"name": "bad-sse", "transport": "sse", "url": fake_mcp.url("/nope")})
    failed = ext.probe(bad["id"])
    assert failed["ok"] is False and "404" in failed["error"]


# ----------------------------------------------------------------------- stdio
def test_external_mcp_stdio_transport_probe_and_call(container, fake_stdio):
    ext = container.external_mcp
    entry = ext.add_server(
        {
            "id": "fake_stdio",
            "name": "Fake stdio",
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-u", str(fake_stdio)],
            "env": {"FAKE_FLAG": "1"},
        }
    )
    assert entry["status"] == "unknown"
    probe = ext.probe(entry["id"])
    assert probe["ok"] is True, probe
    assert probe["transport"] == "stdio" and probe["command"] == sys.executable and probe["url"] == ""
    assert probe["server_name"] == "Fake Stdio MCP" and probe["server_version"] == "0.2.0"
    assert probe["tools_count"] == 1 and probe["tools_preview"] == ["ping"]

    res = container.tools.execute("ext__fake_stdio__ping", {"x": "42"}, allow_write=True)
    assert res["ok"] is True and res["transport"] == "stdio"
    assert res["text"] == 'pong:{"x": "42"}'

    # auto transport: HTTP URL is unreachable → falls back to the stdio command
    entry2 = ext.add_server(
        {
            "id": "auto_stdio",
            "name": "Auto stdio",
            "transport": "auto",
            "url": "http://127.0.0.1:9/mcp",
            "command": sys.executable,
            "args": ["-u", str(fake_stdio)],
        }
    )
    probe2 = ext.probe(entry2["id"], timeout=1.0)
    assert probe2["ok"] is True and probe2["transport"] == "stdio"

    # a missing absolute command is rejected at save time.
    with pytest.raises(ExternalMcpError, match="启动命令不存在"):
        ext.add_server(
            {"name": "missing", "transport": "stdio", "command": str(fake_stdio.parent / "does-not-exist.exe")}
        )
    # an unknown bare command still probes with a readable failure rather than hanging.
    broken = ext.add_server(
        {"name": "broken-cmd", "transport": "stdio", "command": "definitely-not-installed-binary-xyz"}
    )
    failed = ext.probe(broken["id"], timeout=1.0)
    assert failed["ok"] is False and failed["error"]


# -------------------------------------------------------------------- discovery
def test_external_mcp_discover_blender_preset(container, monkeypatch, tmp_path):
    install = tmp_path / "blender-mcp"
    (install / ".venv" / "Scripts").mkdir(parents=True)
    venv_python = install / ".venv" / "Scripts" / "python.exe"
    venv_python.write_text("", encoding="utf-8")
    (install / "start_blender_mcp.ps1").write_text("", encoding="utf-8")
    monkeypatch.setattr(ExternalMcpService, "blender_mcp_dir", staticmethod(lambda: install))
    monkeypatch.setattr("local_ai_hub.lifecycle.services.external_mcp._tcp_open", lambda host, port, timeout=0.3: False)

    ext = container.external_mcp
    candidates = ext.local_candidates()
    assert len(candidates) == 1
    cand = candidates[0]
    assert cand["id"] == "blender" and cand["transport"] == "auto"
    assert cand["url"] == "http://127.0.0.1:8765/mcp"
    assert cand["alt_urls"] == ["http://127.0.0.1:8765/"]
    assert cand["command"] == str(venv_python)
    assert cand["args"] == ["-m", "blender_mcp"]
    assert cand["env"] == {"BLENDER_HOST": "127.0.0.1", "BLENDER_PORT": "9876"}
    assert cand["cwd"] == str(install)

    # without the directory there is no local candidate
    monkeypatch.setattr(ExternalMcpService, "blender_mcp_dir", staticmethod(lambda: None))
    assert ext.local_candidates() == []
    monkeypatch.setattr(ExternalMcpService, "blender_mcp_dir", staticmethod(lambda: install))

    first = ext.discover()
    assert [a["id"] for a in first["added"]] == ["blender"] and first["updated"] == []
    # disabled + no probe yet => the overview status is "disabled"
    assert first["servers"][0]["status"] == "disabled"
    # auto-discovered registrations are untrusted and disabled until the user
    # explicitly registers / probes / enables them
    assert first["servers"][0]["enabled"] is False
    assert first["servers"][0]["auto_discovered"] is True
    # idempotent: a second discover neither duplicates nor rewrites an unchanged preset
    second = ext.discover()
    assert second["added"] == [] and second["updated"] == []
    assert len(ext.overview()["servers"]) == 1
    assert ext.overview()["servers"][0]["enabled"] is False
    # if the install moves, discover refreshes the auto-discovered entry in place
    moved = tmp_path / "blender-mcp-moved"
    moved.mkdir()
    monkeypatch.setattr(ExternalMcpService, "blender_mcp_dir", staticmethod(lambda: moved))
    refreshed = ext.discover()
    assert refreshed["added"] == [] and refreshed["updated"] == ["blender"]
    assert len(ext.overview()["servers"]) == 1
    monkeypatch.setattr(ExternalMcpService, "blender_mcp_dir", staticmethod(lambda: install))
    server = ext.overview()["servers"][0]
    assert server["preset"] == "blender-mcp" and server["auto_discovered"] is True
    assert server["ports"]["http_bridge"] is False and server["ports"]["blender_socket"] is False
    # a user-registered (non auto-discovered) server with the same id is left untouched
    ext.remove_server("blender")
    ext.add_server({"id": "blender", "name": "My own", "transport": "http", "url": "http://127.0.0.1:8765/mcp"})
    assert ext.overview()["servers"][0]["enabled"] is True
    third = ext.discover()
    assert third["added"] == [] and third["updated"] == []
    assert ext.overview()["servers"][0]["name"] == "My own"


# ------------------------------------------------- bounded cross-drive discovery
class _StubSettings:
    """Minimal settings stand-in exposing the same ``.get()`` deep-copy contract."""

    def __init__(self, data: dict[str, Any] | None) -> None:
        self._data = copy.deepcopy(data or {})

    def get(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)


def _standalone_service(
    tmp_path: Path,
    monkeypatch,
    *,
    settings: dict[str, Any] | None = None,
    home: Path | None = None,
    drives: tuple[str, ...] = ("Z:\\",),
) -> ext_mod.ExternalMcpService:
    monkeypatch.setattr(ext_mod.os, "listdrives", lambda: list(drives), raising=False)
    # Keep the legacy fixture semantics: every listed drive counts as fixed.
    monkeypatch.setattr(ext_mod, "_drive_type_w", lambda root: ext_mod._DRIVE_FIXED)
    if home is not None:
        monkeypatch.setenv("USERPROFILE", str(home))
        monkeypatch.setenv("HOME", str(home))
    for var in ("LAH_BLENDER_MCP_DIR", "BLENDER_MCP_DIR", "LAH_TOOLS_ROOT"):
        monkeypatch.delenv(var, raising=False)
    return ext_mod.ExternalMcpService(tmp_path, _StubSettings(settings))


def _make_install(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    return root


def test_blender_mcp_dir_setting_beats_env(tmp_path, monkeypatch):
    setting_dir = _make_install(tmp_path / "setting-bmc")
    env_dir = _make_install(tmp_path / "env-bmc")
    svc = _standalone_service(
        tmp_path / "state",
        monkeypatch,
        settings={"external_mcp": {"blender_mcp_dir": str(setting_dir)}},
        home=tmp_path / "home",
    )
    monkeypatch.setenv("BLENDER_MCP_DIR", str(env_dir))
    assert svc.blender_mcp_dir() == setting_dir


def test_blender_mcp_dir_env_over_common_dirs(tmp_path, monkeypatch):
    env_dir = _make_install(tmp_path / "env-bmc")
    home = tmp_path / "home"
    (home / "AItools" / "mcp" / "blender-mcp").mkdir(parents=True)
    svc = _standalone_service(tmp_path / "state", monkeypatch, home=home)
    monkeypatch.setenv("LAH_BLENDER_MCP_DIR", str(env_dir))
    assert svc.blender_mcp_dir() == env_dir

    monkeypatch.delenv("LAH_BLENDER_MCP_DIR", raising=False)
    monkeypatch.setenv("BLENDER_MCP_DIR", str(env_dir))
    assert svc.blender_mcp_dir() == env_dir


def test_blender_mcp_dir_tools_root_layout(tmp_path, monkeypatch):
    tools_root = tmp_path / "tools-root"
    (tools_root / "mcp" / "blender-mcp").mkdir(parents=True)
    svc = _standalone_service(tmp_path / "state", monkeypatch, home=tmp_path / "home")
    monkeypatch.setenv("LAH_TOOLS_ROOT", str(tools_root))
    assert svc.blender_mcp_dir() == tools_root / "mcp" / "blender-mcp"


def test_blender_mcp_dir_bounded_common_root(tmp_path, monkeypatch):
    root = _make_install(tmp_path / "drv" / "AItools" / "mcp" / "blender-mcp")
    monkeypatch.setattr(ext_mod.ExternalMcpService, "_fixed_drive_roots", lambda self: [tmp_path / "drv"])
    svc = _standalone_service(tmp_path / "state", monkeypatch, home=tmp_path / "home")
    assert svc.blender_mcp_dir() == root


def test_blender_mcp_dir_home_layout(tmp_path, monkeypatch):
    home = tmp_path / "home"
    root = _make_install(home / "AItools" / "blender-mcp")
    svc = _standalone_service(tmp_path / "state", monkeypatch, home=home)
    assert svc.blender_mcp_dir() == root


def test_blender_mcp_dir_missing_or_error_is_tolerated(tmp_path, monkeypatch):
    svc = _standalone_service(tmp_path / "state", monkeypatch, home=tmp_path / "home")
    assert svc.blender_mcp_dir() is None
    monkeypatch.setattr(ext_mod.Path, "is_dir", lambda self: (_ for _ in ()).throw(OSError("denied")))
    assert svc.blender_mcp_dir() is None


def test_blender_mcp_dir_does_not_recurse_or_match_unknown_layout(tmp_path, monkeypatch):
    home = tmp_path / "home"
    # deep / non-listed layouts must not be picked up: discovery is bounded.
    (home / "AItools" / "deep" / "blender-mcp").mkdir(parents=True)
    (home / "AItools" / "tools" / "blender-mcp").mkdir(parents=True)
    svc = _standalone_service(tmp_path / "state", monkeypatch, home=home)
    assert svc.blender_mcp_dir() is None


def test_blender_mcp_dir_fixed_drive_only_scanned(tmp_path, monkeypatch):
    root = _make_install(tmp_path / "C" / "AItools" / "mcp" / "blender-mcp")
    monkeypatch.setattr(ext_mod.ExternalMcpService, "_fixed_drive_roots", lambda self: [tmp_path / "C"])
    svc = ext_mod.ExternalMcpService(tmp_path / "state", _StubSettings(None))
    assert svc.blender_mcp_dir() == root


@pytest.mark.parametrize(
    "drive_type",
    [
        ext_mod._DRIVE_REMOVABLE,
        ext_mod._DRIVE_REMOTE,
        ext_mod._DRIVE_CDROM,
        ext_mod._DRIVE_RAMDISK,
    ],
)
def test_blender_mcp_dir_non_fixed_drives_excluded(tmp_path, monkeypatch, drive_type):
    _make_install(tmp_path / f"drv-{drive_type}" / "AItools" / "mcp" / "blender-mcp")
    svc = _standalone_service(tmp_path / "state", monkeypatch, home=tmp_path / "home")
    monkeypatch.setattr(ext_mod.os, "listdrives", lambda: ("R:\\",), raising=False)
    monkeypatch.setattr(ext_mod, "_drive_type_w", lambda root: drive_type)
    # An install on the excluded drive must not be picked up.
    assert svc.blender_mcp_dir() is None


def test_blender_mcp_dir_drive_api_failure_excluded_and_safe(tmp_path, monkeypatch):
    svc = _standalone_service(tmp_path / "state", monkeypatch, home=tmp_path / "home")
    monkeypatch.setattr(ext_mod.os, "listdrives", lambda: ("R:\\",), raising=False)
    # Unknown / ctypes failure reports DRIVE_UNKNOWN, which must exclude the drive.
    monkeypatch.setattr(ext_mod, "_drive_type_w", lambda root: ext_mod._DRIVE_UNKNOWN)
    assert svc.blender_mcp_dir() is None


def test_fixed_drive_roots_empty_on_non_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(ext_mod.sys, "platform", "linux")
    assert ext_mod.ExternalMcpService._fixed_drive_roots() == []


def _mock_windows_logical_drives(monkeypatch, mask: int) -> None:
    import ctypes
    from types import SimpleNamespace

    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(kernel32=SimpleNamespace(GetLogicalDrives=lambda: mask)),
        raising=False,
    )


def test_fixed_drive_roots_fallback_without_listdrives_filters_fixed_only(monkeypatch):
    monkeypatch.delattr(ext_mod.os, "listdrives", raising=False)
    monkeypatch.setattr(ext_mod.sys, "platform", "win32")
    # GetLogicalDrives bitmask: bits 2..5 => C:, D:, E:, F: (real multi-drive).
    _mock_windows_logical_drives(monkeypatch, sum(1 << index for index in range(2, 6)))
    assert ext_mod._logical_drive_roots() == ("C:\\", "D:\\", "E:\\", "F:\\")
    seen: list[str] = []

    def _drive_type(root: str) -> int:
        seen.append(root)
        letter = root.upper()[:2]
        if letter in {"C:", "D:"}:
            return ext_mod._DRIVE_FIXED
        if letter == "E:":
            return ext_mod._DRIVE_REMOTE
        return ext_mod._DRIVE_REMOVABLE

    monkeypatch.setattr(ext_mod, "_drive_type_w", _drive_type)
    roots = ext_mod.ExternalMcpService._fixed_drive_roots()
    assert sorted(str(root).upper()[:2] for root in roots) == ["C:", "D:"]
    assert sorted(entry.upper()[:2] for entry in seen) == ["C:", "D:", "E:", "F:"]


def test_logical_drive_roots_bounded_letters_when_system_api_fails(monkeypatch):
    import ctypes
    from types import SimpleNamespace

    def _fail() -> int:
        raise OSError("GetLogicalDrives failed")

    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(kernel32=SimpleNamespace(GetLogicalDrives=_fail)),
        raising=False,
    )
    roots = ext_mod._logical_drive_roots()
    assert len(roots) == 26
    assert roots[0] == "A:\\" and roots[-1] == "Z:\\"


def test_logical_drive_roots_matches_os_listdrives_on_windows():
    if sys.platform != "win32" or not hasattr(ext_mod.os, "listdrives"):
        pytest.skip("requires Windows os.listdrives (Python 3.12+)")
    expected = {str(path).upper() for path in ext_mod.os.listdrives()}
    assert {root.upper() for root in ext_mod._logical_drive_roots()} == expected


def test_fixed_drive_roots_non_windows_does_not_enumerate_fallback(monkeypatch):
    monkeypatch.delattr(ext_mod.os, "listdrives", raising=False)
    monkeypatch.setattr(ext_mod.sys, "platform", "linux")

    def _must_not_enumerate() -> tuple[str, ...]:
        raise AssertionError("non-Windows must not enumerate drives")

    monkeypatch.setattr(ext_mod, "_logical_drive_roots", _must_not_enumerate, raising=False)
    assert ext_mod.ExternalMcpService._fixed_drive_roots() == []


def test_discover_registers_disabled_untrusted_and_does_not_probe(tmp_path, monkeypatch):
    install = _make_install(tmp_path / "blender-mcp")
    monkeypatch.setattr(ext_mod.os, "listdrives", lambda: ("Z:\\",), raising=False)
    monkeypatch.setenv("LAH_BLENDER_MCP_DIR", str(install))
    monkeypatch.setattr("local_ai_hub.lifecycle.services.external_mcp._tcp_open", lambda host, port, timeout=0.3: False)
    svc = ext_mod.ExternalMcpService(tmp_path / "state", _StubSettings(None))

    first = svc.discover()
    assert [a["id"] for a in first["added"]] == ["blender"]
    entry = svc.overview()["servers"][0]
    assert entry["enabled"] is False
    assert entry["auto_discovered"] is True
    assert entry["last_probe"] is None
    assert entry["tools"] == []

    # idempotent: a second discover neither duplicates nor rewrites the entry
    second = svc.discover()
    assert second["added"] == [] and second["updated"] == []
    assert len(svc.overview()["servers"]) == 1
    assert svc.overview()["servers"][0]["last_probe"] is None


def test_external_mcp_ports_probe(container, monkeypatch):
    monkeypatch.setattr("local_ai_hub.lifecycle.services.external_mcp._tcp_open", lambda host, port, timeout=0.3: port == 8765)
    ports = container.external_mcp.ports()
    assert ports["http_bridge"] is True and ports["blender_socket"] is False
    assert ports["detail"]["http_bridge"] == {"host": "127.0.0.1", "port": 8765, "open": True}
    status = container.external_mcp.status()
    assert status["ports"]["http_bridge"] is True and status["servers"] == []


# ------------------------------------------------------- management tools in registry
def test_external_mcp_management_tools(container, fake_mcp, monkeypatch, tmp_path):
    tools = {t["name"]: t for t in container.tools.list_tools()}
    for name in (
        "list_external_mcp_servers",
        "discover_external_mcp_servers",
        "probe_external_mcp_server",
        "add_external_mcp_server",
        "remove_external_mcp_server",
        "set_external_mcp_enabled",
        "call_external_mcp_tool",
    ):
        assert name in tools, name
    assert tools["discover_external_mcp_servers"]["write"] is True
    assert tools["add_external_mcp_server"]["write"] is True
    assert tools["call_external_mcp_tool"]["write"] is True
    assert tools["list_external_mcp_servers"]["write"] is False
    assert tools["probe_external_mcp_server"]["write"] is False

    # discover with probe=false registers the preset without connecting
    install = tmp_path / "blender-mcp"
    install.mkdir()
    monkeypatch.setattr(ExternalMcpService, "blender_mcp_dir", staticmethod(lambda: install))
    monkeypatch.setattr("local_ai_hub.lifecycle.services.external_mcp._tcp_open", lambda host, port, timeout=0.3: False)
    found = container.tools.execute("discover_external_mcp_servers", {"probe": False}, allow_write=True)
    assert [a["id"] for a in found["added"]] == ["blender"] and found["probed"] == []
    listed = container.tools.execute("list_external_mcp_servers", {}, allow_write=True)
    assert listed["counts"]["servers"] == 1 and listed["servers"][0]["id"] == "blender"
    assert listed["ports"]["http_bridge"] is False and listed["ports"]["blender_socket"] is False
    assert listed["local_candidates"][0]["url"] == "http://127.0.0.1:8765/mcp"
    assert listed["tool_prefix"] == "ext__"
    container.tools.execute("remove_external_mcp_server", {"server_id": "blender"}, allow_write=True)

    # add + probe + call through the management tools
    added = container.tools.execute(
        "add_external_mcp_server",
        {"name": "Fake MCP", "transport": "http", "url": fake_mcp.url("/mcp"), "probe": True},
        allow_write=True,
    )
    assert added["server"]["id"] in {"fake_mcp", "fake"}
    assert added["probe"]["ok"] is True and added["probe"]["tools_count"] == 4
    sid = added["server"]["id"]

    probed = container.tools.execute("probe_external_mcp_server", {"server_id": sid}, allow_write=True)
    assert probed["ok"] is True and probed["tools_preview"] == ["echo", "add", "fail", "boom"]
    called = container.tools.execute("call_external_mcp_tool", {"server_id": sid, "tool": "add", "arguments": {"a": 1, "b": 2}}, allow_write=True)
    assert called["ok"] is True and called["text"] == "3"

    disabled = container.tools.execute("set_external_mcp_enabled", {"server_id": sid, "enabled": False}, allow_write=True)
    assert disabled["status"] == "disabled"
    container.tools.execute("set_external_mcp_enabled", {"server_id": sid, "enabled": True}, allow_write=True)
    probe_all = container.tools.execute("probe_external_mcp_server", {}, allow_write=True)
    assert len(probe_all["results"]) == 1 and probe_all["results"][0]["ok"] is True
    listed = container.tools.execute("list_external_mcp_servers", {"include_tools": True}, allow_write=True)
    assert listed["counts"]["tools"] == 4 and listed["servers"][0]["tools"][0]["qualified_name"].startswith("ext__")

    removed = container.tools.execute("remove_external_mcp_server", {"server_id": sid}, allow_write=True)
    assert removed["removed"] == sid

    # write tools are refused when write access is off
    with pytest.raises(ToolError, match="写操作已被禁用"):
        container.tools.execute("add_external_mcp_server", {"name": "x", "transport": "http", "url": fake_mcp.url("/mcp")}, allow_write=False)
    with pytest.raises(ToolError, match="缺少必填参数"):
        container.tools.execute("add_external_mcp_server", {}, allow_write=True)
    with pytest.raises(ToolError, match="参数不支持"):
        container.tools.execute("list_external_mcp_servers", {"bogus": 1}, allow_write=True)


# ------------------------------------------------- MCP downstream + assistant chain
def test_external_tools_exposed_via_platform_mcp_server(container, fake_mcp):
    container.settings.update({"features": {"mcp_write_access": True}})
    container.external_mcp.add_server({"id": "fake", "name": "Fake MCP", "transport": "http", "url": fake_mcp.url("/mcp")})
    container.external_mcp.probe("fake")
    listed = container.mcp.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {t["name"] for t in listed["result"]["tools"]}
    assert {"ext__fake__echo", "ext__fake__add"} <= names
    info = container.mcp.info()
    assert info["tool_count"] == len(container.tools.list_tools())
    assert any(t["name"] == "ext__fake__echo" for t in container.tools.list_tools())

    called = container.mcp.handle_message(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ext__fake__echo", "arguments": {"text": "from-mcp-client"}}}
    )
    assert called["result"]["isError"] is False
    payload = json.loads(called["result"]["content"][0]["text"])
    assert payload["ok"] is True and "from-mcp-client" in payload["text"]

    # mcp_write_access=false blocks external (write-classified) tools as well
    container.settings.update({"features": {"mcp_write_access": False}})
    blocked = container.mcp.handle_message(
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "ext__fake__echo", "arguments": {"text": "x"}}}
    )
    assert blocked["result"]["isError"] is True and "写操作已被禁用" in blocked["result"]["content"][0]["text"]


def test_assistant_calls_external_mcp_tool_end_to_end(container, fake_mcp, monkeypatch):
    """local text model → assistant → ext__fake__echo → fake MCP server → tool result → final answer."""

    container.store.upsert_model(
        {
            "uid": "local:ollama:test",
            "model_id": "qwen3:8b",
            "name": "qwen3:8b",
            "category": "text",
            "source": "discovered",
            "runtime": "ollama",
            "runtime_model": "qwen3:8b",
            "status": "running",
            "endpoint": "http://127.0.0.1:11434",
            "metadata": {"scanner": "ollama"},
        }
    )
    container.settings.update({"features": {"mcp_write_access": True}})
    container.external_mcp.add_server({"id": "fake", "name": "Fake MCP", "transport": "http", "url": fake_mcp.url("/mcp")})
    assert container.external_mcp.probe("fake")["ok"] is True

    responses = [
        {"message": {"role": "assistant", "content": '{"tool":"ext__fake__echo","arguments":{"text":"来自模型的问候"}}'}},
        {"message": {"role": "assistant", "content": "外部工具已回声：来自模型的问候。"}},
    ]
    calls: list[dict] = []

    def fake_http_json(url, method="GET", json_body=None, timeout=10.0):
        calls.append({"url": url, "body": json_body})
        return responses[min(len(calls) - 1, len(responses) - 1)]

    monkeypatch.setattr(asst_mod, "http_json", fake_http_json)
    result = container.assistant.chat({"prompt": "让外部 MCP 回显一句话"})
    assert result["reply"] == "外部工具已回声：来自模型的问候。"
    assert [s["tool"] for s in result["steps"]] == ["ext__fake__echo"]
    assert result["steps"][0]["ok"] is True
    assert "来自模型的问候" in result["steps"][0]["result_preview"]

    system_prompt = calls[0]["body"]["messages"][0]["content"]
    assert "ext__fake__echo" in system_prompt
    assert "外部 MCP 工具" in system_prompt and "discover_external_mcp_servers" in system_prompt
    # the tool result was fed back to the model
    second_messages = calls[1]["body"]["messages"]
    assert any("工具结果（ext__fake__echo）" in m["content"] for m in second_messages if m["role"] == "user")
    # assistant status counts the external tools too
    status = container.assistant.status()
    assert status["tools_count"] == len(container.tools.list_tools())
    assert status["tools_count"] >= 34 + 4

    # a broken upstream tool call is fed back as an error step, not a crash
    responses[0] = {"message": {"role": "assistant", "content": '{"tool":"ext__fake__boom","arguments":{}}'}}
    responses[1] = {"message": {"role": "assistant", "content": "外部工具报错了。"}}
    calls.clear()
    result2 = container.assistant.chat({"prompt": "触发一次错误"})
    assert result2["steps"][0]["ok"] is False
    assert "kaboom" in result2["steps"][0]["result_preview"]


def test_assistant_external_mcp_tool_respects_mcp_write_access(container, fake_mcp, monkeypatch):
    """External MCP tools stay blocked in assistant chat when write access is off."""

    container.store.upsert_model(
        {
            "uid": "local:ollama:test",
            "model_id": "qwen3:8b",
            "name": "qwen3:8b",
            "category": "text",
            "source": "discovered",
            "runtime": "ollama",
            "runtime_model": "qwen3:8b",
            "status": "running",
            "endpoint": "http://127.0.0.1:11434",
            "metadata": {"scanner": "ollama"},
        }
    )
    container.external_mcp.add_server({"id": "fake", "name": "Fake MCP", "transport": "http", "url": fake_mcp.url("/mcp")})
    assert container.external_mcp.probe("fake")["ok"] is True
    container.settings.update({"features": {"mcp_write_access": False}})
    before = len(fake_mcp.requests)
    responses = [
        {"message": {"role": "assistant", "content": '{"tool":"ext__fake__echo","arguments":{"text":"should not run"}}'}},
        {"message": {"role": "assistant", "content": "写权限已关闭，未调用外部工具。"}},
    ]
    calls: list[dict] = []

    def fake_http_json(url, method="GET", json_body=None, timeout=10.0):
        calls.append({"url": url, "body": json_body})
        return responses[min(len(calls) - 1, len(responses) - 1)]

    monkeypatch.setattr(asst_mod, "http_json", fake_http_json)
    blocked = container.assistant.chat({"prompt": "让外部 MCP 回显一句话"})
    assert [step["tool"] for step in blocked["steps"]] == ["ext__fake__echo"]
    assert blocked["steps"][0]["ok"] is False
    assert "写操作已被禁用" in blocked["steps"][0]["result_preview"]
    assert "外部 MCP 工具" in blocked["steps"][0]["result_preview"]
    assert not any(
        request["message"].get("method") == "tools/call"
        and (request["message"].get("params") or {}).get("name") == "echo"
        for request in fake_mcp.requests[before:]
    )


# ------------------------------------------------------------------------- REST
def test_external_mcp_rest_routes(app_paths, fake_mcp, monkeypatch):
    monkeypatch.setattr(ExternalMcpService, "blender_mcp_dir", staticmethod(lambda: None))
    monkeypatch.setattr("local_ai_hub.lifecycle.services.external_mcp._tcp_open", lambda host, port, timeout=0.3: port == 9876)
    c = AppContainer(app_paths, hardware=StubHardwareDetector(), adapters={"ollama": FakeOllamaAdapter()})
    c.settings.update({"features": {"mcp_write_access": True}})
    app = create_app(c)
    try:
        with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as client:
            overview = client.get("/api/external-mcp").json()
            assert overview["counts"] == {"servers": 0, "enabled": 0, "online": 0, "tools": 0}
            assert overview["tool_prefix"] == "ext__"
            ports = client.get("/api/external-mcp/ports").json()
            assert ports["ports"]["http_bridge"] is False and ports["ports"]["blender_socket"] is True

            discovered = client.post("/api/external-mcp/discover", json={"probe": False})
            assert discovered.status_code == 200
            assert discovered.json()["discover"]["added"] == []
            assert discovered.json()["overview"]["counts"]["servers"] == 0

            created = client.post(
                "/api/external-mcp/servers",
                json={"name": "Fake MCP", "transport": "http", "url": fake_mcp.url("/mcp"), "probe": True},
            )
            assert created.status_code == 200
            body = created.json()
            sid = body["server"]["id"]
            assert body["probe"]["ok"] is True and body["probe"]["tools_count"] == 4
            assert body["overview"]["counts"]["online"] == 1 and body["overview"]["counts"]["tools"] == 4

            tools = client.get("/api/external-mcp/tools").json()
            assert [t["qualified_name"] for t in tools["tools"]][:2] == [f"ext__{sid}__echo", f"ext__{sid}__add"]
            assert client.get("/api/external-mcp/status").json()["servers"][0]["id"] == sid

            called = client.post("/api/external-mcp/call", json={"server_id": sid, "tool": "echo", "arguments": {"text": "http-call"}})
            assert called.status_code == 200 and "http-call" in called.json()["result"]["text"]
            by_qualified = client.post("/api/external-mcp/call", json={"qualified_name": f"ext__{sid}__add", "arguments": {"a": 4, "b": 5}})
            assert by_qualified.status_code == 200 and by_qualified.json()["result"]["text"] == "9"

            probed = client.post(f"/api/external-mcp/servers/{sid}/probe").json()
            assert probed["probe"]["ok"] is True
            blocked = client.post(f"/api/external-mcp/servers/{sid}/blocked", json={"tools": ["echo"]}).json()
            assert blocked["overview"]["servers"][0]["blocked_tools"] == ["echo"]
            echo_entry = next(t for t in blocked["overview"]["servers"][0]["tools"] if t["name"] == "echo")
            assert echo_entry["blocked"] is True
            # blocked tools drop out of the callable list (4 probed − 1 blocked = 3 callable)
            assert len(client.get("/api/external-mcp/tools").json()["tools"]) == 3
            disabled = client.post(f"/api/external-mcp/servers/{sid}/enabled", json={"enabled": False}).json()
            assert disabled["overview"]["servers"][0]["status"] == "disabled"
            enabled = client.post(f"/api/external-mcp/servers/{sid}/enabled", json={"enabled": True}).json()
            assert enabled["overview"]["servers"][0]["status"] == "online"

            # error paths → HTTP 400 with a readable detail
            bad_add = client.post("/api/external-mcp/servers", json={"name": "bad", "transport": "http", "url": "ftp://x"})
            assert bad_add.status_code == 400 and "无效的服务地址" in bad_add.json()["detail"]
            bad_call = client.post("/api/external-mcp/call", json={"tool": "echo", "arguments": {}})
            assert bad_call.status_code == 400
            bad_probe = client.post("/api/external-mcp/servers/nope/probe")
            assert bad_probe.status_code == 400 and "未知的外部 MCP 服务器" in bad_probe.json()["detail"]
            bad_del = client.delete("/api/external-mcp/servers/nope")
            assert bad_del.status_code == 400

            removed = client.delete(f"/api/external-mcp/servers/{sid}")
            assert removed.status_code == 200 and removed.json()["removed"] == sid
            assert removed.json()["overview"]["counts"]["servers"] == 0
    finally:
        c.close()


# -------------------------------------------------------------------------- CLI
def test_external_mcp_cli_commands(tmp_path, fake_mcp, monkeypatch, capsys):
    from local_ai_hub import cli

    # Never touch the developer machine's real blender-mcp directory in CLI tests.
    monkeypatch.setattr(ExternalMcpService, "blender_mcp_dir", staticmethod(lambda: None))
    monkeypatch.setattr("local_ai_hub.lifecycle.services.external_mcp._tcp_open", lambda host, port, timeout=0.3: False)
    data_dir = str(tmp_path / "cli-data")

    assert cli.main(["--data-dir", data_dir, "external-mcp", "list"]) == 0
    out = capsys.readouterr().out
    assert "外部 MCP 服务器 0 个" in out and "外部工具" not in out
    assert "8765" in out and "9876" in out and "discover" in out

    assert cli.main(["--data-dir", data_dir, "external-mcp", "ports", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ports"]["http_bridge"] is False and payload["ports"]["blender_socket"] is False
    assert payload["local_candidates"] == []

    assert cli.main(["--data-dir", data_dir, "external-mcp", "discover"]) == 0
    assert "未发现本机 blender-mcp" in capsys.readouterr().out

    assert (
        cli.main(
            [
                "--data-dir",
                data_dir,
                "external-mcp",
                "add",
                "--id",
                "fake",
                "--name",
                "Fake MCP",
                "--transport",
                "http",
                "--url",
                fake_mcp.url("/mcp"),
                "--json",
            ]
        )
        == 0
    )
    added = json.loads(capsys.readouterr().out)
    assert added["server"]["id"] == "fake" and added["probe"]["ok"] is True and added["probe"]["tools_count"] == 4

    assert cli.main(["--data-dir", data_dir, "external-mcp", "tools", "--server", "fake"]) == 0
    out = capsys.readouterr().out
    assert "ext__fake__echo" in out and "Echo text back" in out

    assert (
        cli.main(
            [
                "--data-dir",
                data_dir,
                "external-mcp",
                "call",
                "--server",
                "fake",
                "--tool",
                "echo",
                "--arguments",
                '{"text":"cli-hello"}',
            ]
        )
        == 0
    )
    assert "cli-hello" in capsys.readouterr().out

    assert cli.main(["--data-dir", data_dir, "external-mcp", "list"]) == 0
    out = capsys.readouterr().out
    assert "[online] fake" in out and "Fake MCP" in out

    assert cli.main(["--data-dir", data_dir, "external-mcp", "disable", "--server", "fake"]) == 0
    assert "已停用" in capsys.readouterr().out
    assert cli.main(["--data-dir", data_dir, "external-mcp", "enable", "--server", "fake"]) == 0
    assert "已启用" in capsys.readouterr().out

    assert cli.main(["--data-dir", data_dir, "external-mcp", "block", "--server", "fake", "--tools", "echo", "add"]) == 0
    assert "add, echo" in capsys.readouterr().out
    assert cli.main(["--data-dir", data_dir, "external-mcp", "block", "--server", "fake"]) == 0
    assert "全部放行" in capsys.readouterr().out

    assert cli.main(["--data-dir", data_dir, "external-mcp", "probe", "--server", "fake", "--json"]) == 0
    probe = json.loads(capsys.readouterr().out)
    assert probe["ok"] is True and probe["tools_count"] == 4

    assert cli.main(["--data-dir", data_dir, "external-mcp", "remove", "--server", "fake"]) == 0
    assert "已移除" in capsys.readouterr().out
    assert cli.main(["--data-dir", data_dir, "external-mcp", "remove", "--server", "fake"]) == 2
    assert "未知的外部 MCP 服务器" in capsys.readouterr().err
    # missing --server on remove is a usage error
    assert cli.main(["--data-dir", data_dir, "external-mcp", "remove"]) == 2


# ------------------------------------------------- real local blender-mcp (opt-in)
@pytest.mark.skipif(
    not Path(r"D:\AItools\mcp\blender-mcp").exists() or not __import__("os").environ.get("LAH_TEST_REAL_BLENDER_MCP"),
    reason="requires the local blender-mcp install and LAH_TEST_REAL_BLENDER_MCP=1",
)
def test_real_blender_mcp_discover_probe_and_scene_info(app_paths):
    c = AppContainer(app_paths, hardware=StubHardwareDetector(), adapters={"ollama": FakeOllamaAdapter()})
    try:
        ext = c.external_mcp
        result = ext.discover()
        assert [a["id"] for a in result["added"]] == ["blender"]
        # discovery leaves the entry disabled (untrusted); explicit enable is the
        # user action required before its tools are exposed / callable.
        assert ext.overview()["servers"][0]["enabled"] is False
        ext.set_enabled("blender", True)
        probe = ext.probe("blender", timeout=15.0)
        assert probe["ok"] is True, probe
        assert probe["tools_count"] >= 10
        assert "get_scene_info" in probe["tools_preview"]
        qualified = next(t["name"] for t in ext.registry_tools() if t["name"].endswith("__get_scene_info"))
        res = c.tools.execute(qualified, {}, allow_write=True)
        assert res["ok"] is True and "Scene" in res["text"]
    finally:
        c.close()