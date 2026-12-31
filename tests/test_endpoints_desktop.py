"""Offscreen desktop tests for the endpoint card on the settings page."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from local_ai_hub.config import AppPaths  # noqa: E402
from local_ai_hub.desktop.pages.settings import SettingsPage  # noqa: E402
from local_ai_hub.desktop.theme import apply_theme  # noqa: E402
from local_ai_hub.lifecycle.services.endpoints import EndpointService  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-endpoints-tests"])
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


class FakeWindow:
    def __init__(self) -> None:
        self.lifecycle = None
        self.toasts: list[tuple[str, str]] = []

    def toast(self, message: str, tone: str = "info", ms: int | None = None) -> None:
        self.toasts.append((message, tone))


def _make_page(tmp_path: Path) -> tuple[SettingsPage, FakeWindow, EndpointService]:
    paths = AppPaths.resolve(data_dir=tmp_path)
    service = SimpleNamespace(paths=paths)
    window = FakeWindow()
    page = SettingsPage(service, window)
    return page, window, EndpointService(paths.data_dir)


def test_page_builds_empty_card(qapp: QApplication, tmp_path: Path) -> None:
    page, window, service = _make_page(tmp_path)
    try:
        assert page._ep_name is not None and page._ep_url is not None
        assert page._ep_list_layout is not None
        assert service.list_endpoints() == []
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()


def test_add_probe_toggle_remove_through_form(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_probe(self: EndpointService, record: dict[str, Any], timeout: int) -> dict[str, Any]:
        return {"ok": True, "models": ["desk-model"], "latency_ms": 4, "error": None, "status_code": 200}

    monkeypatch.setattr(EndpointService, "_default_probe", fake_probe)
    page, window, _service = _make_page(tmp_path)

    def svc() -> EndpointService:
        return EndpointService(tmp_path)

    try:
        page._ep_name.setText("桌面端")
        page._ep_url.setText("http://127.0.0.1:8090/v1")
        page._ep_key.setText("sk-desktop-secret-9")
        page._ep_model.setText("desk-model")
        page.add_endpoint_from_form()
        wait_until(qapp, lambda: len(svc().list_endpoints()) == 1)

        entry = svc().list_endpoints()[0]
        assert entry["name"] == "桌面端" and entry["api_key_set"] is True
        assert "sk-desktop" not in json.dumps(page._endpoints)
        wait_until(qapp, lambda: svc().list_endpoints()[0]["status"] == "online")

        endpoint_id = entry["id"]
        page.toggle_endpoint(endpoint_id, False)
        wait_until(qapp, lambda: svc().get_endpoint(endpoint_id)["status"] == "disabled")

        page.remove_endpoint(endpoint_id)
        wait_until(
            qapp,
            lambda: svc().list_endpoints() == [] and any("删除" in msg for msg, _ in window.toasts),
        )
        assert any("删除" in msg for msg, _ in window.toasts)
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()


def test_export_preview_and_import_core_methods(qapp: QApplication, tmp_path: Path) -> None:
    page, _window, _service = _make_page(tmp_path)
    svc = page._endpoint_service()
    try:
        svc.add_endpoint({"name": "预设端", "base_url": "http://127.0.0.1:8091", "api_key": "sk-core-777"})
        out = tmp_path / "out.json"
        written = page.export_endpoints_to(out)
        preset = json.loads(written.read_text(encoding="utf-8"))
        assert preset["kind"] == "local-ai-hub.endpoints"
        assert "api_key" not in preset["endpoints"][0]

        report = page.preview_import_endpoints(out)
        assert report["valid"] is True

        # Clear the table, then merge the preset back in through the page method.
        svc.remove_endpoint(svc.list_endpoints()[0]["id"])
        result = page.apply_import_endpoints(preset, mode="merge")
        assert len(result["added"]) == 1
        assert svc.list_endpoints()[0]["name"] == "预设端"
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()
