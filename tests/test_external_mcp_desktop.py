"""Offscreen tests for the external MCP bridge page (PySide6)."""

from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from local_ai_hub.desktop.pages.external_mcp import ExternalMcpPage  # noqa: E402
from local_ai_hub.desktop.theme import apply_theme  # noqa: E402
from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths  # noqa: E402
from local_ai_hub.lifecycle.container import AppContainer  # noqa: E402
from local_ai_hub.lifecycle.services.external_mcp import ExternalMcpService  # noqa: E402
from tests.lifecycle.test_deploy_engine import StubHardwareDetector  # noqa: E402
from tests.lifecycle.test_external_mcp import _FakeMcpServer  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-external-mcp-tests"])
    apply_theme(app)
    return app


def wait_until(qapp: QApplication, predicate, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


class FakeCtx:
    def __init__(self) -> None:
        self.toasts: list[tuple[str, str]] = []

    def toast(self, message: str, tone: str = "info", ms: int = 2400) -> None:
        self.toasts.append((message, tone))

    def navigate(self, key: str, params: dict | None = None) -> None:
        pass

    def confirm(self, title: str, body: str, confirm_text: str = "确认") -> bool:
        return True


def test_external_mcp_page_add_probe_call_block_and_remove(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(ExternalMcpService, "blender_mcp_dir", staticmethod(lambda: None))
    monkeypatch.setattr("local_ai_hub.lifecycle.services.external_mcp._tcp_open", lambda host, port, timeout=0.3: False)
    fake = _FakeMcpServer()
    container = AppContainer(LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle"), hardware=StubHardwareDetector())
    container.settings.update({"scan": {"probe_network": False}})
    ctx = FakeCtx()
    page = ExternalMcpPage(container, ctx)
    try:
        page.resize(1080, 900)
        page.show()
        page.reload()
        wait_until(qapp, lambda: page._loaded)
        overview = page._overview
        assert overview["counts"] == {"servers": 0, "enabled": 0, "online": 0, "tools": 0}
        assert page._name_edit is not None and page._target_edit is not None
        assert page._call_server_edit is not None and page._call_tool_edit is not None

        # register + probe through the inline form (http transport)
        page._set_form_transport("http")
        page._name_edit.setText("Fake MCP")
        page._target_edit.setText(fake.url("/mcp"))
        page._add_server()
        wait_until(
            qapp,
            lambda: (
                page._overview.get("counts", {}).get("servers") == 1
                and page._overview["counts"]["online"] == 1
                and page._overview["counts"]["tools"] == 4
                and not page._busy
            ),
        )
        server = page._overview["servers"][0]
        assert server["id"] == "fake_mcp" and server["status"] == "online"
        assert [t["name"] for t in server["tools"]] == ["echo", "add", "fail", "boom"]
        assert any("已登记并探测" in msg for msg, _tone in ctx.toasts)

        # test-call area: echo → output shown
        page._fill_call("fake_mcp", "echo")
        assert page._call_server_edit.text() == "fake_mcp" and page._call_tool_edit.text() == "echo"
        page._call_args_edit.setPlainText('{"text":"页面调用"}')
        page._invoke_tool()
        wait_until(qapp, lambda: "页面调用" in page._call_output_view.toPlainText())
        out = page._call_output_view.toPlainText()
        assert "[成功]" in out and "fake_mcp · echo · http" in out

        # bad JSON is rejected before touching the network
        page._call_args_edit.setPlainText("not-json")
        page._invoke_tool()
        assert any("不是合法 JSON" in msg for msg, _tone in ctx.toasts)
        page._call_args_edit.setPlainText("{}")

        # block echo → 3 callable tools remain
        page._toggle_block("fake_mcp", "echo", False)
        wait_until(qapp, lambda: "echo" in (page._overview["servers"][0].get("blocked_tools") or []) and not page._busy)
        assert len(page._overview["servers"][0]["tools"]) == 4
        page._toggle_block("fake_mcp", "echo", True)
        wait_until(qapp, lambda: not (page._overview["servers"][0].get("blocked_tools") or []) and not page._busy)

        # probe / disable / enable / discover / remove
        page._probe("fake_mcp")
        wait_until(qapp, lambda: not page._busy and page._overview["servers"][0]["status"] == "online")
        page._set_enabled("fake_mcp", False)
        wait_until(qapp, lambda: not page._busy and page._overview["servers"][0]["status"] == "disabled")
        page._set_enabled("fake_mcp", True)
        wait_until(qapp, lambda: not page._busy and page._overview["servers"][0]["status"] == "online")
        page._probe_all()
        wait_until(qapp, lambda: not page._busy)
        page._discover()
        wait_until(qapp, lambda: not page._busy)
        assert page._overview["counts"]["servers"] == 1
        page._remove("fake_mcp")
        wait_until(qapp, lambda: not page._busy and page._overview["counts"]["servers"] == 0)
        assert page._call_output_view is not None
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()
        fake.close()
        container.close()


def test_external_mcp_page_registers_local_candidate(qapp, tmp_path, monkeypatch):
    install = tmp_path / "blender-mcp"
    install.mkdir()
    sys_python = install / ".venv" / "Scripts" / "python.exe"
    sys_python.parent.mkdir(parents=True)
    sys_python.write_text("", encoding="utf-8")
    monkeypatch.setattr(ExternalMcpService, "blender_mcp_dir", staticmethod(lambda: install))
    monkeypatch.setattr(
        "local_ai_hub.lifecycle.services.external_mcp._tcp_open",
        lambda host, port, timeout=0.3: port == 8765,
    )
    container = AppContainer(LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle"), hardware=StubHardwareDetector())
    container.settings.update({"scan": {"probe_network": False}})
    ctx = FakeCtx()
    page = ExternalMcpPage(container, ctx)
    try:
        page.reload()
        wait_until(qapp, lambda: page._loaded)
        candidates = page._overview["local_candidates"]
        assert len(candidates) == 1 and candidates[0]["id"] == "blender"
        assert candidates[0]["url"] == "http://127.0.0.1:8765/mcp"
        assert candidates[0]["command"] == str(sys_python)
        assert page._overview["ports"]["http_bridge"] is True
        assert page._overview["ports"]["blender_socket"] is False

        # clicking "登记并探测" on the candidate registers it; the HTTP bridge is not a real
        # MCP server here (port 8765 check is stubbed) so the probe is allowed to fail gracefully.
        page._register_candidate(dict(candidates[0]))
        wait_until(qapp, lambda: page._overview["counts"]["servers"] == 1 and not page._busy, timeout=40.0)
        server = page._overview["servers"][0]
        assert server["id"] == "blender" and server["preset"] == "blender-mcp"
        assert server["ports"]["http_bridge"] is True
        assert any("已登记并探测" in msg for msg, _tone in ctx.toasts)
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_external_mcp_page_saves_blender_dir_and_echoes(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(ExternalMcpService, "blender_mcp_dir", staticmethod(lambda: None))
    monkeypatch.setattr(
        "local_ai_hub.lifecycle.services.external_mcp._tcp_open",
        lambda host, port, timeout=0.3: False,
    )
    container = AppContainer(LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle"), hardware=StubHardwareDetector())
    ctx = FakeCtx()
    page = ExternalMcpPage(container, ctx)
    try:
        page.reload()
        wait_until(qapp, lambda: page._loaded)
        assert page._blender_dir_edit is not None
        page._blender_dir_edit.setText("  D:/AItools/mcp/blender-mcp  ")
        page._save_blender_dir()
        wait_until(
            qapp,
            lambda: container.settings.get()["external_mcp"]["blender_mcp_dir"] == "D:/AItools/mcp/blender-mcp",
        )
        # a fresh reload re-reads the persisted setting into the input
        page.reload()
        wait_until(
            qapp,
            lambda: (
                page._blender_dir_edit is not None and page._blender_dir_edit.text() == "D:/AItools/mcp/blender-mcp"
            ),
        )
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()
        container.close()
