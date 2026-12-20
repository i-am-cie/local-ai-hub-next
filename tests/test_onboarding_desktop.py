"""Offscreen tests for the first-run onboarding wizard page (PySide6)."""

from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402
from local_ai_hub.desktop.pages.onboarding import OnboardingPage  # noqa: E402
from local_ai_hub.desktop.theme import apply_theme  # noqa: E402
from local_ai_hub.lifecycle.container import AppContainer  # noqa: E402
from local_ai_hub.lifecycle.services import discovery as disc_mod  # noqa: E402
from local_ai_hub.service import HubService  # noqa: E402
from tests.lifecycle.test_deploy_engine import StubHardwareDetector  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-onboarding-tests"])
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
    """Minimal page context the wizard talks to."""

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
def life_paths(tmp_path):
    from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths

    return LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle")


@pytest.fixture
def offline(tmp_path, monkeypatch):
    """Keep detection off the developer machine: fake home, no default roots, no network."""

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    return home


def _offline_container(app_paths) -> AppContainer:
    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    container.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    container.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    return container


def test_onboarding_page_walks_through_all_six_steps(qapp, life_paths, offline):
    container = _offline_container(life_paths)
    ctx = FakeCtx()
    page = OnboardingPage(container, ctx)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded)
        assert page._step == 0
        assert "开始检测" in page._next_spec()[0]

        # Step 1: start → hardware + local asset detection.
        page._begin()
        wait_until(qapp, lambda: page._step == 1 and not page._loading)
        assert container.onboarding.state()["status"] == "in_progress"
        assert page._detected is not None
        assert page._detected["hardware"]["tier"]
        assert "models" in page._detected and "tools" in page._detected

        # Step 2: pick a route.
        page._on_next()
        wait_until(qapp, lambda: page._step == 2 and not page._loading)
        route_ids = [r["id"] for r in page._routes]
        assert "text-coding" in route_ids and "drama" in route_ids

        page._choose_route("text-coding")
        wait_until(qapp, lambda: page._step == 3 and page._plan is not None and not page._loading)
        assert container.onboarding.state()["route_id"] == "text-coding"
        plan = page._plan
        comp = next(c for c in plan["components"] if c["id"] == "text")
        assert comp["options"], "text component should offer at least one local option or catalog fallback"
        page._set_choice("text", "skip")
        wait_until(
            qapp,
            lambda: container.onboarding.state()["choices"].get("text") == "skip" and not page._loading,
        )
        assert any(c["id"] == "text" and c["status"] == "skipped" for c in (page._plan or {}).get("components", []))

        # Step 4 → 5 without submitting deployments, then finish.
        page._go_step(4)
        wait_until(qapp, lambda: page._step == 4 and not page._loading)
        page._on_next()
        wait_until(qapp, lambda: page._step == 5 and not page._loading)
        page._finish()
        assert container.onboarding.state()["status"] == "completed"
        assert ctx.navigated[-1] == "dashboard"
        assert "dashboard" in ctx.stale and "models" in ctx.stale
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_onboarding_page_skip_marks_dismissed_and_returns_to_dashboard(qapp, life_paths, offline):
    container = _offline_container(life_paths)
    ctx = FakeCtx()
    page = OnboardingPage(container, ctx)
    try:
        page._load()
        wait_until(qapp, lambda: page._loaded)
        page._skip()
        assert container.onboarding.state()["status"] == "dismissed"
        assert ctx.navigated[-1] == "dashboard"
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()


def test_main_window_auto_opens_wizard_on_first_launch(qapp, tmp_paths, offline, monkeypatch):
    from local_ai_hub.lifecycle_bridge import build_lifecycle_container

    monkeypatch.delenv("LAH_SKIP_ONBOARDING", raising=False)
    lifecycle = build_lifecycle_container(tmp_paths)
    lifecycle.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    lifecycle.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    lifecycle.hardware = StubHardwareDetector()  # type: ignore[assignment]
    service = HubService(paths=tmp_paths)

    window = MainWindow(service, lifecycle=lifecycle)
    try:
        window.show()
        qapp.processEvents()
        assert window.current_key == "onboarding"
        assert window.top_title.text() == "环境引导"
        assert window.nav_buttons["onboarding"].isChecked()
        if "onboarding" in window.pages:
            wait_until(qapp, lambda: window.pages["onboarding"]._loaded)

        # After the wizard is completed a new launch lands on the dashboard.
        lifecycle.onboarding.complete("text-coding")
        second = MainWindow(service, lifecycle=lifecycle)
        try:
            second.show()
            qapp.processEvents()
            assert second.current_key == "dashboard"
        finally:
            second.close()
            qapp.processEvents()

        # The escape hatch env var keeps the wizard from auto-opening on a fresh state.
        monkeypatch.setenv("LAH_SKIP_ONBOARDING", "1")
        lifecycle.onboarding.reset()
        third = MainWindow(service, lifecycle=lifecycle)
        try:
            third.show()
            qapp.processEvents()
            assert third.current_key == "dashboard"
        finally:
            third.close()
            qapp.processEvents()
    finally:
        window.close()
        qapp.processEvents()
        lifecycle.close()