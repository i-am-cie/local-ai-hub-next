"""Offscreen tests for the diagnostics / backup desktop page (PySide6)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from local_ai_hub.desktop.pages.diagnostics import DiagnosticsPage  # noqa: E402
from local_ai_hub.desktop.theme import apply_theme  # noqa: E402
from local_ai_hub.lifecycle.container import AppContainer  # noqa: E402
from local_ai_hub.lifecycle.services import discovery as disc_mod  # noqa: E402
from local_ai_hub.lifecycle.services.backup import BackupError  # noqa: E402
from tests.lifecycle.test_deploy_engine import StubHardwareDetector  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-diagnostics-tests"])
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
        self.navigated: list[str] = []
        self.toasts: list[tuple[str, str]] = []
        self.stale: list[str] = []
        self.confirmed = True

    def navigate(self, key: str, params: dict | None = None) -> None:
        self.navigated.append(key)

    def toast(self, message: str, tone: str = "info", ms: int = 2400) -> None:
        self.toasts.append((message, tone))

    def confirm(self, title: str, text: str, ok: str = "确定") -> bool:
        return self.confirmed

    def mark_stale(self, *keys: str) -> None:
        self.stale.extend(keys)

    def refresh_chrome(self) -> None:
        pass


@pytest.fixture
def life_paths(tmp_path: Path) -> Any:
    from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths

    return LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle")


@pytest.fixture
def offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    return home


def _offline_container(paths: Any) -> AppContainer:
    c = AppContainer(paths, hardware=StubHardwareDetector())
    c.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    c.workbench.comfyui_status = lambda: {"installed": False, "running": False}  # type: ignore[attr-defined]
    return c


def test_page_refresh_report_and_render(qapp: QApplication, life_paths: Any, offline: Path) -> None:
    container = _offline_container(life_paths)
    ctx = FakeCtx()
    page = DiagnosticsPage(container, ctx)
    try:
        report = page.refresh_report(quick=True)
        assert report["overall"] in {"ok", "warn", "error"}
        assert len(report["checks"]) >= 8
        page._render()
        assert page._report is not None
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_page_background_reload_marks_loaded(qapp: QApplication, life_paths: Any, offline: Path) -> None:
    container = _offline_container(life_paths)
    ctx = FakeCtx()
    page = DiagnosticsPage(container, ctx)
    try:
        page.reload(quiet=False)
        wait_until(qapp, lambda: page._loaded and page._report is not None)
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_export_bundle_to_file(qapp: QApplication, life_paths: Any, offline: Path, tmp_path: Path) -> None:
    container = _offline_container(life_paths)
    ctx = FakeCtx()
    page = DiagnosticsPage(container, ctx)
    try:
        target = tmp_path / "backup.json"
        written = page.export_bundle_to(target, redact=True)
        assert written == target
        data = json.loads(target.read_text(encoding="utf-8"))
        assert data["kind"] == "local-ai-hub-backup"
        assert data["redacted"] is True
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_preview_and_apply_import(qapp: QApplication, life_paths: Any, offline: Path) -> None:
    container = _offline_container(life_paths)
    ctx = FakeCtx()
    page = DiagnosticsPage(container, ctx)
    bundle = {
        "kind": "local-ai-hub-backup",
        "schema_version": 1,
        "model_records": [{"uid": "managed:new", "name": "Brand New"}],
    }
    try:
        preview = page.preview_import_json(bundle)
        assert preview["valid"]
        assert preview["changes"]["records_added"] == ["managed:new"]

        dry = page.apply_import_json(bundle, dry_run=True)
        assert dry["dry_run"] is True
        assert container.store.get_model("managed:new") is None

        real = page.apply_import_json(bundle, dry_run=False)
        assert real["imported"]["records_added"] == 1
        assert Path(real["backup_dir"]).is_dir()
        assert container.store.get_model("managed:new") is not None
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_invalid_import_raises_without_mutation(qapp: QApplication, life_paths: Any, offline: Path) -> None:
    container = _offline_container(life_paths)
    ctx = FakeCtx()
    page = DiagnosticsPage(container, ctx)
    try:
        with pytest.raises(BackupError):
            page.preview_import_json({"kind": "wrong", "schema_version": 1})
        assert container.store.list_models() == []
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_navigation_registration() -> None:
    from local_ai_hub.desktop.main_window import LEGACY_PAGE_KEYS, PAGE_MODULES

    assert "diagnostics" in PAGE_MODULES
    assert "diagnostics" in LEGACY_PAGE_KEYS
    module_path, class_name = PAGE_MODULES["diagnostics"]
    assert module_path == "local_ai_hub.desktop.pages.diagnostics"
    assert class_name == "DiagnosticsPage"
