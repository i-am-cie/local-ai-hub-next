"""v0.20.0 community AI tests.

Covers P1-2 (real container path + legacy double-nest migration), P2-1 (cache
key includes source), P2-2 (parallel local probe), P2-3 (external URL
validation / redirect terminal check / non-stream cancel), P2-4 (clear saved
key UI), P2-6 (community routes map service errors to 400).
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import types
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")

from local_ai_hub.lifecycle.config import AppPaths  # noqa: E402
from local_ai_hub.lifecycle.container import AppContainer  # noqa: E402
from local_ai_hub.lifecycle.services.community import CommunityError, CommunityService  # noqa: E402
from local_ai_hub.lifecycle.services.community_ai import (  # noqa: E402
    CommunityAIService,
    SummaryCancelled,
    SummaryError,
    _host_is_internal,
    _validate_terminal_url,
    _validate_url,
    content_hash,
)
from local_ai_hub.lifecycle.services.settings_service import SettingsService  # noqa: E402
from tests.lifecycle.test_deploy_engine import StubHardwareDetector  # noqa: E402

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication  # noqa: E402

NOW = datetime(2026, 12, 23, 0, 0, tzinfo=UTC)


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    from local_ai_hub.desktop.theme import apply_theme

    app = QApplication.instance() or QApplication(["local-ai-hub-v020-tests"])
    apply_theme(app, "light")
    return app


@pytest.fixture
def container(tmp_path: Path) -> AppContainer:
    paths = AppPaths.resolve(data_dir=tmp_path / "lifecycle")
    c = AppContainer(paths, hardware=StubHardwareDetector())
    yield c
    c.close()


def _svc(container: AppContainer, opener: Any = None) -> CommunityAIService:
    return CommunityAIService(container, opener=opener)


# ---------------------------------------------------------------- P1-2 path
def test_config_and_cache_live_alongside_real_container_dir(container: AppContainer) -> None:
    svc = _svc(container)
    data_dir = Path(container.paths.data_dir)
    assert svc.config_file == data_dir / "community_ai.json"
    assert svc.cache_file == data_dir / "community_ai_cache.json"

    svc.save_config(
        {
            "external_enabled": True,
            "external_base_url": "https://api.example.com/v1",
            "external_model": "m",
            "external_api_key": "sk-real-secret-123456",
        }
    )
    assert (data_dir / "community_ai.json").exists()
    # No double-nested lifecycle/lifecycle directory is created on write.
    assert not (data_dir / "lifecycle" / "community_ai.json").exists()
    assert svc.config()["external_api_key"] == "sk-real-secret-123456"
    public = svc.public_config()
    assert "sk-real-secret-123456" not in json.dumps(public)
    assert public["has_api_key"] is True


def test_legacy_double_nested_config_migrates_and_removes_backup(container: AppContainer) -> None:
    data_dir = Path(container.paths.data_dir)
    legacy_dir = data_dir / "lifecycle"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    legacy = legacy_dir / "community_ai.json"
    legacy.write_text(
        json.dumps(
            {
                "mode": "external",
                "external_enabled": True,
                "external_base_url": "https://old.example.com/v1",
                "external_model": "old-model",
                "external_api_key": "sk-legacy-key-abcdef",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    _svc(container)  # migration runs during init
    canonical = data_dir / "community_ai.json"
    assert canonical.exists()
    migrated = json.loads(canonical.read_text(encoding="utf-8"))
    assert migrated["external_api_key"] == "sk-legacy-key-abcdef"
    assert migrated["external_model"] == "old-model"

    # 旧嵌套配置与历史 .bak 都清理，不再留明文 Key 副本。
    assert not legacy.exists()
    assert list(legacy_dir.glob("community_ai.json*.bak")) == []

    # Re-init does not clobber the canonical config.
    svc2 = _svc(container)
    assert svc2.config()["external_model"] == "old-model"


# ---------------------------------------------------------------- P2-1 cache key
def test_cache_key_and_hash_include_source_id(container: AppContainer) -> None:
    svc = _svc(container)
    base: dict[str, Any] = {"url": "https://example.com/n", "title": "同名转载", "summary": "摘要"}
    a = dict(base, source_id="hn_ai")
    b = dict(base, source_id="github_trending")
    assert content_hash(a) != content_hash(b)
    backend = {"provider": "local", "model": "m"}
    assert svc._cache_key(a, backend) != svc._cache_key(b, backend)
    assert svc._cache_key(a, backend) == svc._cache_key(dict(a), backend)


# ---------------------------------------------------------------- P2-2 probe
class _LoopbackHandler(BaseHTTPRequestHandler):
    received: list[str] = []

    def log_message(self, *_args: Any) -> None:
        return

    def do_GET(self) -> None:
        self.received.append(self.path)
        body = json.dumps({"models": [{"id": "probe-model"}]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _free_closed_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_local_probe_runs_in_parallel_against_loopback(
    container: AppContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LoopbackHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _LoopbackHandler.received = []
    try:
        probes = tuple(
            (f"Probe{i}", f"http://127.0.0.1:{port}/v1", f"http://127.0.0.1:{port}/models") for i in range(4)
        )
        monkeypatch.setattr("local_ai_hub.lifecycle.services.community_ai.LOCAL_PROBES", probes)
        svc = _svc(container)
        start = time.perf_counter()
        backend = svc.discover_local()
        elapsed = time.perf_counter() - start
        assert backend is not None
        assert backend["model"] == "probe-model"
        # Serial 4×0.9s would be ~3.6s; parallel probe must finish well under that.
        assert elapsed < 2.0
        assert len(_LoopbackHandler.received) >= 1
    finally:
        server.shutdown()
        server.server_close()


def test_local_probe_all_closed_returns_none_quickly(container: AppContainer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)
    closed = _free_closed_port()
    probes = tuple(
        (f"Probe{i}", f"http://127.0.0.1:{closed}/v1", f"http://127.0.0.1:{closed}/models") for i in range(4)
    )
    monkeypatch.setattr("local_ai_hub.lifecycle.services.community_ai.LOCAL_PROBES", probes)
    svc = _svc(container)
    start = time.perf_counter()
    assert svc.discover_local() is None
    assert time.perf_counter() - start < 2.5


# ---------------------------------------------------------------- P2-3 URL validation
def test_external_url_rejects_plain_http_loopback_private_and_credentials() -> None:
    with pytest.raises(SummaryError, match="https"):
        _validate_url("http://api.example.com/v1", external=True)
    for bad in (
        "http://127.0.0.1:11434/v1",
        "https://127.0.0.1/v1",
        "https://localhost/v1",
        "https://192.168.1.10/v1",
        "https://10.0.0.5/v1",
        "https://172.16.0.2/v1",
    ):
        with pytest.raises(SummaryError):
            _validate_url(bad, external=True)
    with pytest.raises(SummaryError):
        _validate_url("ftp://example.com", external=True)
    with pytest.raises(SummaryError):
        _validate_url("https://user:pass@example.com/v1", external=True)
    # Local endpoint may use plain http on loopback; public https external passes.
    assert _validate_url("http://127.0.0.1:11434/v1", external=False).startswith("http://")
    assert _validate_url("https://api.example.com/v1", external=True)
    assert _host_is_internal("127.0.0.1") and _host_is_internal("localhost")
    assert not _host_is_internal("api.example.com")


def test_save_config_url_validation(container: AppContainer) -> None:
    svc = _svc(container)
    with pytest.raises(SummaryError):
        svc.save_config({"external_base_url": "http://127.0.0.1:11434/v1"})
    with pytest.raises(SummaryError):
        svc.save_config({"external_base_url": "http://api.example.com/v1"})
    svc.save_config({"local_base_url": "http://127.0.0.1:11434/v1"})
    assert svc.config()["local_base_url"] == "http://127.0.0.1:11434/v1"


class _TerminalResp:
    def __init__(self, url: str) -> None:
        self._url = url

    def geturl(self) -> str:
        return self._url


def test_terminal_redirect_to_internal_is_blocked() -> None:
    # External backend: a redirect landing on loopback/内网 is intercepted.
    with pytest.raises(SummaryError, match="重定向"):
        _validate_terminal_url(_TerminalResp("http://127.0.0.1:11434/v1/chat"), allow_local=False)
    # Local backend: loopback final URL is allowed.
    _validate_terminal_url(_TerminalResp("http://127.0.0.1:11434/v1/chat"), allow_local=True)
    # Non-http(s) final scheme is blocked even for local.
    with pytest.raises(SummaryError):
        _validate_terminal_url(_TerminalResp("javascript:alert(1)"), allow_local=True)


def test_non_stream_cancel_between_chunks(container: AppContainer) -> None:
    cancel = threading.Event()
    chunks = [b'{"choices":[{"message":{"content":"', b'hello"}}]}']

    class ChunkResp:
        headers = {"Content-Type": "application/json"}

        def __init__(self) -> None:
            self._i = 0

        def read(self, size: int = -1) -> bytes:
            if self._i >= len(chunks):
                return b""
            part = chunks[self._i]
            self._i += 1
            if self._i == 1:
                cancel.set()
            return part

        def close(self) -> None:
            return

    svc = _svc(container, opener=lambda _req, timeout=30: ChunkResp())
    svc.save_config({"mode": "local", "local_base_url": "http://127.0.0.1:11434/v1", "local_model": "m"})
    with pytest.raises(SummaryCancelled, match="已停止"):
        svc.summarize({"title": "t", "summary": "s", "url": "https://example.com"}, cancel_event=cancel)
    assert svc.cache_size() == 0


# ---------------------------------------------------------------- P2-4 clear key UI
def test_settings_dialog_clears_saved_key(qapp: QApplication, container: AppContainer) -> None:
    from local_ai_hub.desktop.pages.community import CommunityAISettingsDialog

    svc = _svc(container)
    secret = "sk-ui-secret-abcdef"
    svc.save_config(
        {
            "external_enabled": True,
            "external_base_url": "https://api.example.com/v1",
            "external_model": "m",
            "external_api_key": secret,
        }
    )
    holder = types.SimpleNamespace(community=types.SimpleNamespace(ai=svc))
    dialog = CommunityAISettingsDialog(None, holder)
    assert secret not in dialog._ext_key.placeholderText()
    assert "已保存" in dialog._ext_key.placeholderText()

    dialog._clear_key()
    assert svc.config()["external_api_key"] == ""
    assert svc.public_config()["has_api_key"] is False
    assert "未设置" in dialog._ext_key.placeholderText()
    dialog.accept()


# ---------------------------------------------------------------- P2-6 route 400
def _community_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[CommunityService, types.SimpleNamespace]:
    monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)
    paths = types.SimpleNamespace(data_dir=tmp_path / "data", settings_file=tmp_path / "settings.json")
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    settings = SettingsService(paths.settings_file)
    container = types.SimpleNamespace(paths=paths, settings=settings, community=None)
    service = CommunityService(container, sleep_fn=lambda _seconds: None, now_fn=lambda: NOW)
    container.community = service
    return service, container


def test_community_routes_map_service_errors_to_400(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from local_ai_hub.lifecycle.api.routes_community import router as community_router

    service, container = _community_container(tmp_path, monkeypatch)
    app = FastAPI()
    app.state.container = container
    app.include_router(community_router, prefix="/api")
    client = TestClient(app)

    # Happy paths still return 200.
    assert client.post("/api/community/sources/restore-defaults").status_code == 200
    assert client.get("/api/community/sources/export").status_code == 200
    assert client.post("/api/community/cache/clear").status_code == 200

    # Service errors are mapped to 400 on the three previously unwrapped routes.
    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise CommunityError("boom")

    monkeypatch.setattr(service, "restore_defaults", boom)
    assert client.post("/api/community/sources/restore-defaults").status_code == 400
    monkeypatch.setattr(service, "export_sources", boom)
    assert client.get("/api/community/sources/export").status_code == 400
    monkeypatch.setattr(service, "clear_cache", boom)
    assert client.post("/api/community/cache/clear").status_code == 400
