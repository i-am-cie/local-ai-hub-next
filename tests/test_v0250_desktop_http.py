"""v0.25.0 desktop / HTTP hardening tests.

Covers:
  * ``require_origin`` MCP HTTP bridge origin guard;
  * external URL safety (scheme / host validation) and gated browser opening;
  * Workbench ``on_hide`` stopping an in-flight stream;
  * nav rebuild calling ``on_hide`` before destroying pages;
  * plain-text label rendering;
  * docs / OpenAPI paths joining the security guard prefixes.
"""

from __future__ import annotations

import os
import threading
from types import SimpleNamespace
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QDesktopServices  # noqa: E402
from PySide6.QtWidgets import QApplication, QStackedWidget, QWidget  # noqa: E402

from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402
from local_ai_hub.desktop.pages.workbench import WorkbenchPage  # noqa: E402
from local_ai_hub.desktop.url_safety import open_external_url, safe_external_url  # noqa: E402
from local_ai_hub.desktop.widgets import label  # noqa: E402
from local_ai_hub.http_security import install_security  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-v0250-tests"])
    return app


# ------------------------------------------------------------- MCP bridge guard


def _build_bridge_app(*, require_origin: bool) -> FastAPI:
    app = FastAPI()
    install_security(app, require_origin=require_origin)

    @app.get("/api/health")
    def _health() -> dict[str, Any]:
        return {"status": "ok"}

    @app.post("/api/mcp")
    def _mcp() -> dict[str, Any]:
        return {"ok": True}

    return app


def test_bridge_post_without_origin_allowed_when_require_origin_disabled() -> None:
    client = TestClient(_build_bridge_app(require_origin=False), base_url="http://127.0.0.1")
    assert client.post("/api/mcp", json={"jsonrpc": "2.0"}).status_code == 200
    assert client.get("/api/health").status_code == 200


def test_bridge_post_with_evil_origin_still_rejected() -> None:
    client = TestClient(_build_bridge_app(require_origin=False), base_url="http://127.0.0.1")
    resp = client.post("/api/mcp", json={}, headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403


def test_bridge_post_with_cross_site_fetch_still_rejected() -> None:
    client = TestClient(_build_bridge_app(require_origin=False), base_url="http://127.0.0.1")
    resp = client.post("/api/mcp", json={}, headers={"Sec-Fetch-Site": "cross-site"})
    assert resp.status_code == 403


def test_bridge_post_same_origin_allowed() -> None:
    client = TestClient(
        _build_bridge_app(require_origin=False),
        base_url="http://127.0.0.1:8765",
        headers={"Origin": "http://127.0.0.1:8765"},
    )
    assert client.post("/api/mcp", json={}).status_code == 200


def test_missing_origin_write_rejected_when_require_origin_enabled() -> None:
    client = TestClient(_build_bridge_app(require_origin=True), base_url="http://127.0.0.1")
    assert client.post("/api/mcp", json={}).status_code == 403


# ------------------------------------------------------------- URL safety


def test_safe_external_url_accepts_http_and_https() -> None:
    assert safe_external_url("https://example.com/path?x=1#f") == "https://example.com/path?x=1#f"
    assert safe_external_url("http://127.0.0.1:8080/v1") == "http://127.0.0.1:8080/v1"
    assert safe_external_url("HTTPS://Example.COM/").lower() == "https://example.com/"


@pytest.mark.parametrize(
    "bad",
    [
        "javascript:alert(1)",
        "JAVASCRIPT:alert(1)",
        "file:///C:/Windows/win.ini",
        "data:text/html,<h1>x</h1>",
        "mailto:user@example.com",
        "/api/relative",
        "example.com",
        "//example.com/protocol-relative",
        "http://user:pass@example.com/",
        "http://example.com/a\tb",
        "http://example.com/a\\b",
        "http://example.com/a\x01b",
        "",
        None,
    ],
)
def test_safe_external_url_rejects_unsafe(bad: Any) -> None:
    assert safe_external_url(bad) == ""


def test_open_external_url_does_not_open_unsafe(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def _fake_open(url: Any) -> bool:
        calls.append(str(url.toString()))
        return True

    monkeypatch.setattr(QDesktopServices, "openUrl", _fake_open)
    assert open_external_url("javascript:alert(1)") is False
    assert open_external_url("file:///etc/passwd") is False
    assert open_external_url("/relative/path") is False
    assert calls == []

    assert open_external_url("https://example.com/docs") is True
    assert calls == ["https://example.com/docs"]


# ------------------------------------------------------------- workbench on_hide


def test_workbench_on_hide_stops_stream(qapp: QApplication) -> None:
    page = WorkbenchPage.__new__(WorkbenchPage)
    page._stop_event = threading.Event()
    page.on_hide()
    assert page._stop_event.is_set()


def test_workbench_on_hide_tolerates_missing_stop_event(qapp: QApplication) -> None:
    page = WorkbenchPage.__new__(WorkbenchPage)
    page._stop_event = None
    page.on_hide()  # must not raise


# ------------------------------------------------------------- nav rebuild on_hide


def test_rebuild_nav_calls_on_hide_before_destroying_pages(qapp: QApplication) -> None:
    class _StubPage(QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.hidden = 0

        def on_hide(self) -> None:
            self.hidden += 1

    page = _StubPage()
    page.setObjectName("stub-page")

    obj = MainWindow.__new__(MainWindow)
    obj._sidebar = QWidget()
    obj._outer_layout = SimpleNamespace(
        removeWidget=lambda w: None,
        insertWidget=lambda i, w: None,
    )
    obj.nav_buttons = []
    obj.nav_icons = []
    obj.nav_labels = []
    obj.subnav_buttons = []
    obj.subnav_icons = []
    obj._build_sidebar = lambda: QWidget()
    obj.stack = QStackedWidget()
    obj.stack.addWidget(page)
    obj.pages = {"home": page}
    obj.subnav_bar = QWidget()
    obj._mode = "simple"

    MainWindow._rebuild_nav_for_mode(obj)

    assert page.hidden == 1
    assert all(page is not w for w in (obj.stack.widget(i) for i in range(obj.stack.count())))
    assert obj.pages == {}


# ------------------------------------------------------------- plain-text labels


def test_label_uses_plain_text_format(qapp: QApplication) -> None:
    lbl = label("<b>bold</b> & <i>italic</i>")
    assert lbl.textFormat() == Qt.TextFormat.PlainText
    assert lbl.text() == "<b>bold</b> & <i>italic</i>"


# ------------------------------------------------------------- docs guard prefixes


def test_docs_and_openapi_join_security_guard() -> None:
    app = FastAPI()
    install_security(
        app,
        expected_token="s3cret-token",
        guard_prefixes=("/api/", "/docs", "/redoc", "/openapi.json"),
    )
    client = TestClient(app, base_url="http://127.0.0.1")
    # Guarded docs/spec paths reject requests without the token.
    assert client.get("/openapi.json").status_code == 401
    assert client.get("/docs").status_code == 401
    assert client.get("/redoc").status_code == 401
    authed = client.get("/openapi.json", headers={"Authorization": "Bearer s3cret-token"})
    assert authed.status_code == 200
