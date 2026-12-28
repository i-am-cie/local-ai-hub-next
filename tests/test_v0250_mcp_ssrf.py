"""v0.25.0 安全加固回归测试：外部 MCP 写门控 / SSRF 拦截 / 注入防护 / 漫剧地址校验。

全部离线运行：不发起真实网络请求；DNS 相关断言均 monkeypatch ``socket.getaddrinfo``，
重定向场景用注入的 client factory / MockTransport 模拟。
"""

from __future__ import annotations

import datetime
import os
import socket
import types
from pathlib import Path
from typing import Any

import httpx
import pytest

os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from local_ai_hub.drama import adapters as drama_adapters  # noqa: E402
from local_ai_hub.drama.models import DramaValidationError  # noqa: E402
from local_ai_hub.drama.providers import ProviderRegistry  # noqa: E402
from local_ai_hub.lifecycle.api.routes_external_mcp import router as ext_mcp_router  # noqa: E402
from local_ai_hub.lifecycle.config import AppPaths  # noqa: E402
from local_ai_hub.lifecycle.core.store import ModelStore  # noqa: E402
from local_ai_hub.lifecycle.services import coding_tools  # noqa: E402
from local_ai_hub.lifecycle.services.coding_tools import CodingToolsError, CodingToolsService  # noqa: E402
from local_ai_hub.lifecycle.services.community import (  # noqa: E402
    CommunityError,
    CommunityService,
    _ensure_public_source_url,
    _host_is_internal,
)
from local_ai_hub.lifecycle.services.community_ai import (  # noqa: E402
    _host_is_internal as ai_host_is_internal,
)
from local_ai_hub.lifecycle.services.endpoints import _is_private_host  # noqa: E402
from local_ai_hub.lifecycle.services.external_mcp import (  # noqa: E402
    ExternalMcpError,
    ExternalMcpService,
    _assert_allowed_mcp_host,
)
from local_ai_hub.lifecycle.services.settings_service import SettingsService  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PUBLIC_IP = "93.184.216.34"


def _public_getaddrinfo(host: str, *args: Any, **kwargs: Any) -> list[Any]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, 0))]


# --------------------------------------------------------------------------- 外部 MCP 写门控
class _StubMcp:
    def overview(self) -> dict[str, Any]:
        return {"counts": {"servers": 0}}

    def status(self) -> dict[str, Any]:
        return {}

    def ports(self) -> dict[str, Any]:
        return {"ports": {}, "local_candidates": []}

    def local_candidates(self) -> list[Any]:
        return []

    def discover(self) -> dict[str, Any]:
        return {"added": [], "updated": []}

    def add_server(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {"id": "stub"}

    def remove_server(self, server_id: str) -> dict[str, Any]:
        return {"removed": server_id}

    def probe(self, server_id: str) -> dict[str, Any]:
        return {"ok": True}

    def set_enabled(self, server_id: str, enabled: bool = True) -> dict[str, Any]:
        return {"id": server_id}

    def set_blocked_tools(self, server_id: str, tools: list[str]) -> dict[str, Any]:
        return {"id": server_id}

    def call_tool(self, server_id: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True}

    def call_qualified(self, qualified: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True}

    def list_tools(self, server_id: str | None = None) -> list[Any]:
        return []


class _StubSettings:
    def __init__(self, write_access: bool) -> None:
        self._write_access = write_access

    def effective_features(self) -> dict[str, bool]:
        return {"mcp_write_access": self._write_access}


def _gate_client(write_access: bool) -> TestClient:
    container = types.SimpleNamespace(settings=_StubSettings(write_access), external_mcp=_StubMcp())
    app = FastAPI()
    app.state.container = container
    app.include_router(ext_mcp_router, prefix="/api")
    return TestClient(app)


def test_write_routes_are_gated_when_mcp_write_access_disabled() -> None:
    client = _gate_client(False)
    # GET 只读路由不受影响。
    assert client.get("/api/external-mcp").status_code == 200
    assert client.get("/api/external-mcp/status").status_code == 200
    # 写 / 执行路由全部 403。
    gated = [
        ("POST", "/api/external-mcp/discover", {"probe": False}),
        ("POST", "/api/external-mcp/servers", {"name": "x", "transport": "http", "url": "http://127.0.0.1:1/mcp"}),
        ("DELETE", "/api/external-mcp/servers/stub", None),
        ("POST", "/api/external-mcp/servers/stub/probe", None),
        ("POST", "/api/external-mcp/servers/stub/enabled", {"enabled": False}),
        ("POST", "/api/external-mcp/servers/stub/blocked", {"tools": ["x"]}),
        ("POST", "/api/external-mcp/call", {"server_id": "stub", "tool": "x", "arguments": {}}),
    ]
    for method, url, body in gated:
        caller = getattr(client, method.lower())
        resp = caller(url, json=body) if body is not None else caller(url)
        assert resp.status_code == 403, f"{method} {url} -> {resp.status_code}"
        assert "mcp_write_access" in resp.json()["detail"]


def test_write_routes_pass_when_write_access_enabled() -> None:
    client = _gate_client(True)
    assert client.post("/api/external-mcp/discover", json={"probe": False}).status_code == 200
    assert (
        client.post(
            "/api/external-mcp/servers",
            json={"name": "x", "transport": "http", "url": "http://127.0.0.1:1/mcp"},
        ).status_code
        == 200
    )


# --------------------------------------------------------------------------- external_mcp SSRF 筛查
def _mcp_service(tmp_path: Path) -> ExternalMcpService:
    paths = types.SimpleNamespace(data_dir=tmp_path / "data")
    return ExternalMcpService(paths, settings=None)


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://169.254.169.254/latest/meta-data",
        "http://[fe80::1]:8080/mcp",
        "http://[::ffff:169.254.169.254]/mcp",
        "http://0.0.0.0:1/mcp",
        "http://224.0.0.1/mcp",
        "http://user:pass@127.0.0.1:8765/mcp",
        "ftp://127.0.0.1:8765/mcp",
        "http://255.255.255.255/mcp",
    ],
)
def test_assert_allowed_mcp_host_rejects_forbidden_targets(bad_url: str) -> None:
    with pytest.raises(ExternalMcpError):
        _assert_allowed_mcp_host(bad_url)


@pytest.mark.parametrize(
    "ok_url",
    [
        "http://127.0.0.1:8765/mcp",
        "http://192.168.1.20:8080/mcp",
        "http://10.0.0.5:8080/mcp",
    ],
)
def test_assert_allowed_mcp_host_allows_loopback_and_lan(ok_url: str) -> None:
    _assert_allowed_mcp_host(ok_url)


def test_assert_allowed_mcp_host_allows_public_https(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _public_getaddrinfo)
    _assert_allowed_mcp_host("https://mcp.example.com/mcp")


def test_add_server_rejects_ssrf_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _public_getaddrinfo)
    svc = _mcp_service(tmp_path)
    with pytest.raises(ExternalMcpError, match="169.254"):
        svc.add_server({"name": "x", "transport": "http", "url": "http://169.254.169.254/mcp"})
    with pytest.raises(ExternalMcpError, match="用户名或密码"):
        svc.add_server({"name": "x", "transport": "http", "url": "http://u:p@127.0.0.1:1/mcp"})


def test_add_server_accepts_loopback(tmp_path: Path) -> None:
    svc = _mcp_service(tmp_path)
    entry = svc.add_server({"name": "local", "transport": "http", "url": "http://127.0.0.1:8765/mcp"})
    assert entry["url"] == "http://127.0.0.1:8765/mcp"


def test_stdio_entry_validation_rejects_bad_args_env_command(tmp_path: Path) -> None:
    svc = _mcp_service(tmp_path)
    with pytest.raises(ExternalMcpError, match="args 必须是字符串数组"):
        svc.add_server({"name": "x", "transport": "stdio", "command": "python", "args": {"a": "b"}})
    with pytest.raises(ExternalMcpError, match="控制字符"):
        svc.add_server({"name": "x", "transport": "stdio", "command": "python", "args": ["ok\nline"]})
    with pytest.raises(ExternalMcpError, match="env 键名"):
        svc.add_server({"name": "x", "transport": "stdio", "command": "python", "env": {"BAD-KEY": "1"}})
    with pytest.raises(ExternalMcpError, match="env 值长度"):
        svc.add_server({"name": "x", "transport": "stdio", "command": "python", "env": {"K": "x" * 5000}})
    with pytest.raises(ExternalMcpError, match="工作目录不存在"):
        svc.add_server({"name": "x", "transport": "stdio", "command": "python", "cwd": str(tmp_path / "no-such-dir")})
    with pytest.raises(ExternalMcpError, match="command 不能包含"):
        svc.add_server({"name": "x", "transport": "stdio", "command": "python\necho"})


# --------------------------------------------------------------------------- coding_tools 注入防护
def _make_coding_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CodingToolsService:
    app_paths = AppPaths.resolve(root=ROOT, data_dir=tmp_path / "data")
    app_paths.ensure_runtime_dirs()
    store = ModelStore(app_paths.db_path)
    settings = SettingsService(app_paths.settings_file)
    monkeypatch.setattr(
        coding_tools,
        "_probe_openai_server",
        lambda url, key: {
            "running": True,
            "health": {},
            "props": {},
            "models": ["qwen4-35b"],
            "model_alias": "qwen4-35b",
            "model_path": "",
        },
    )
    monkeypatch.setattr(coding_tools, "_root_candidates", lambda: [])
    monkeypatch.setattr(coding_tools, "_which", lambda name: None)
    return CodingToolsService(app_paths, store, settings, home=tmp_path / "home")


@pytest.mark.parametrize("bad_alias", ["evil & calc", 'a"b', "has space", "line\nbreak", ""])
def test_safe_model_alias_rejects_injection(bad_alias: str) -> None:
    with pytest.raises(CodingToolsError, match="模型别名"):
        coding_tools._safe_model_alias(bad_alias)


@pytest.mark.parametrize("good_alias", ["qwen4-35b", "a/b:c@d+e-f.g", "model_1.2"])
def test_safe_model_alias_accepts_valid(good_alias: str) -> None:
    assert coding_tools._safe_model_alias(good_alias) == good_alias


def test_apply_rejects_dangerous_alias(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    svc = _make_coding_service(tmp_path, monkeypatch)
    with pytest.raises(CodingToolsError, match="模型别名"):
        svc.apply("dsh", model_alias="evil & calc")


def test_launcher_quotes_targets_and_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    svc = _make_coding_service(tmp_path, monkeypatch)
    script = svc._write_launcher("claude_code", "model-x")
    text = script.read_text(encoding="utf-8")
    assert '--model "model-x"' in text
    assert "--settings" in text and '"' in text

    dsh_script = svc._write_launcher("dsh", "model-x")
    dsh_text = dsh_script.read_text(encoding="utf-8")
    assert 'set "LLAMA_API_KEY=sk-local"' in dsh_text


def test_launcher_rejects_special_api_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    svc = _make_coding_service(tmp_path, monkeypatch)
    svc.settings.update({"coding_tools": {"api_key": "sk%secret"}})
    with pytest.raises(CodingToolsError, match="API Key"):
        svc._write_launcher("dsh", "model-x")


# --------------------------------------------------------------------------- 社区自定义源 SSRF
def _community_service(tmp_path: Path) -> CommunityService:
    paths = types.SimpleNamespace(data_dir=tmp_path / "data", settings_file=tmp_path / "settings.json")
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    settings = SettingsService(paths.settings_file)
    container = types.SimpleNamespace(paths=paths, settings=settings, community=None)
    service = CommunityService(
        container, sleep_fn=lambda _seconds: None, now_fn=lambda: datetime.datetime(2026, 12, 23, tzinfo=datetime.UTC)
    )
    container.community = service
    return service


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:9000/feed",
        "http://localhost/feed",
        "http://10.0.0.5/feed",
        "http://192.168.1.20/feed",
        "http://169.254.169.254/feed",
        "http://[::1]/feed",
        "http://[fe80::1]/feed",
        "http://0.0.0.0/feed",
        "http://user:pass@example.com/feed",
        "file:///etc/passwd",
    ],
)
def test_ensure_public_source_url_rejects_internal(bad_url: str) -> None:
    with pytest.raises(CommunityError, match="回环或内网"):
        _ensure_public_source_url(bad_url)


def test_ensure_public_source_url_accepts_public(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _public_getaddrinfo)
    assert _ensure_public_source_url("https://example.com/feed.xml") == "https://example.com/feed.xml"


def test_add_custom_source_rejects_internal_url(tmp_path: Path) -> None:
    svc = _community_service(tmp_path)
    with pytest.raises(CommunityError, match="回环或内网"):
        svc.add_custom_source("x", "http://127.0.0.1:9000/feed")


def test_add_custom_source_accepts_public(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _public_getaddrinfo)
    svc = _community_service(tmp_path)
    entry = svc.add_custom_source("pub", "https://example.com/feed.xml")
    assert entry["url"] == "https://example.com/feed.xml"


def test_host_is_internal_dns_best_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _host_is_internal("127.0.0.1") and _host_is_internal("localhost")
    assert _host_is_internal("foo.local")
    assert _host_is_internal("10.0.0.5")
    # 解析到回环地址 → 内网；解析到公网 IP → 公网。
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))],
    )
    assert _host_is_internal("evil.example") is True
    monkeypatch.setattr(socket, "getaddrinfo", _public_getaddrinfo)
    assert _host_is_internal("good.example") is False


def test_community_redirect_blocked_when_target_internal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _public_getaddrinfo)
    svc = _community_service(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "example.com":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:8080/x"})
        return httpx.Response(200, text="ok", headers={"content-type": "text/plain"})

    svc._client_factory = lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    with pytest.raises(CommunityError, match="回环或内网"):
        svc._http_get("https://example.com/feed", 1.0, "")


def test_community_redirect_follows_public_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _public_getaddrinfo)
    svc = _community_service(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "example.com":
            return httpx.Response(302, headers={"Location": "https://other.example/feed"})
        return httpx.Response(200, text="ok", headers={"content-type": "text/plain"})

    svc._client_factory = lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    status, text, _ctype = svc._http_get("https://example.com/feed", 1.0, "")
    assert status == 200 and text == "ok"


def test_community_redirect_cycle_and_too_many_hops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _public_getaddrinfo)
    svc = _community_service(tmp_path)

    def cycle_handler(request: httpx.Request) -> httpx.Response:
        target = "https://b.example/" if request.url.host == "a.example" else "https://a.example/"
        return httpx.Response(302, headers={"Location": target})

    def cycle_factory(**kwargs: Any) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(cycle_handler), follow_redirects=False)

    svc._client_factory = cycle_factory
    with pytest.raises(CommunityError, match="重定向循环"):
        svc._http_get("https://a.example/", 1.0, "")

    hops = {"n": 0}

    def loop_handler(request: httpx.Request) -> httpx.Response:
        hops["n"] += 1
        return httpx.Response(302, headers={"Location": f"https://x.example/{hops['n']}"})

    def loop_factory(**kwargs: Any) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(loop_handler), follow_redirects=False)

    svc._client_factory = loop_factory
    with pytest.raises(CommunityError, match="重定向次数过多"):
        svc._http_get("https://x.example/0", 1.0, "")


# --------------------------------------------------------------------------- community_ai / endpoints 内网判断
def test_ai_host_is_internal(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ai_host_is_internal("127.0.0.1")
    assert ai_host_is_internal("localhost")
    assert ai_host_is_internal("10.0.0.5")
    assert ai_host_is_internal("::1")
    assert ai_host_is_internal("foo.local")
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))],
    )
    assert ai_host_is_internal("evil.example") is True
    monkeypatch.setattr(socket, "getaddrinfo", _public_getaddrinfo)
    assert ai_host_is_internal("good.example") is False


def test_endpoint_is_private_host(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _is_private_host("127.0.0.1")
    assert _is_private_host("localhost")
    assert _is_private_host("192.168.1.7")
    assert _is_private_host("10.1.2.3")
    assert not _is_private_host("93.184.216.34")
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))],
    )
    assert _is_private_host("hidden.example") is True
    monkeypatch.setattr(socket, "getaddrinfo", _public_getaddrinfo)
    assert _is_private_host("public.example") is False


# --------------------------------------------------------------------------- 漫剧适配器 / HTTP / TTS
def _registry(tmp_path: Path) -> ProviderRegistry:
    service = types.SimpleNamespace(store=types.SimpleNamespace(root=tmp_path / "store"))
    return ProviderRegistry(service)


def test_register_adapter_rejects_unsafe_urls(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    with pytest.raises(DramaValidationError):
        reg.register_adapter("voice", "bad-file", {"base_url": "file:///etc/passwd"})
    with pytest.raises(DramaValidationError):
        reg.register_adapter("voice", "bad-js", {"base_url": "javascript:alert(1)"})
    with pytest.raises(DramaValidationError):
        reg.register_adapter("voice", "bad-auth", {"base_url": "https://user:pass@api.example.com"})
    with pytest.raises(DramaValidationError):
        reg.register_adapter("voice", "bad-http-remote", {"base_url": "http://api.example.com"})


def test_register_adapter_accepts_local_and_https(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    a = reg.register_adapter("voice", "local-tts", {"base_url": "http://127.0.0.1:8188"})
    assert a["base_url"] == "http://127.0.0.1:8188"
    b = reg.register_adapter("llm", "remote-llm", {"base_url": "https://api.example.com"})
    assert b["base_url"] == "https://api.example.com"


def test_http_open_rejects_non_http_scheme() -> None:
    with pytest.raises(drama_adapters.ProviderError, match="http/https"):
        drama_adapters._http_open("file:///c:/windows/win.ini")


def test_tts_start_argv_is_pure_argv(tmp_path: Path) -> None:
    root = tmp_path / "IndexTTS"
    (root / "indextts").mkdir(parents=True)
    (root / "webui.py").write_text("# webui", encoding="utf-8")
    argv = ProviderRegistry._tts_start_argv("IndexTTS", root, 9880)
    assert isinstance(argv, list)
    assert argv[0] == "python"
    assert "webui.py" in argv and "--port" in argv and "9880" in argv
    joined = ProviderRegistry._tts_start_command("IndexTTS", root, 9880)
    assert isinstance(joined, str) and "webui.py" in joined
    # argv 不含 shell 元字符拼接。
    assert not any(part in ("&", "|", "&&", "||") for part in argv)
