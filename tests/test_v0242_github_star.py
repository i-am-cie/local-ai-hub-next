"""v0.24.2 tests: optional GitHub Star entries in the sidebar and onboarding.

Covers:
- sidebar Star entry is visible in both simple and complex modes, sits in the
  footer next to the version label, opens ONLY the public HTTPS repository via
  QDesktopServices.openUrl on an explicit click, and never opens automatically;
- onboarding completion (simple-mode done page + complex-mode finish step) has
  a skippable Star button with explanation; clicking it only opens the repo and
  never completes/skips the wizard or writes any forced state.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")

pytest.importorskip("PySide6")

from PySide6.QtCore import QUrl  # noqa: E402
from PySide6.QtGui import QDesktopServices  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget  # noqa: E402

from local_ai_hub.desktop.links import GITHUB_REPO_URL, open_github_repo  # noqa: E402
from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402
from local_ai_hub.desktop.pages.onboarding import OnboardingPage  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_URL = "https://github.com/i-am-cie/local-ai-hub-next"
STAR_TEXT = "去项目点个 Star"
SIDEBAR_STAR_TEXT = "去 GitHub 点个 Star"


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    from local_ai_hub.desktop.theme import apply_theme

    app = QApplication.instance() or QApplication(["local-ai-hub-v0242-tests"])
    apply_theme(app)
    return app


def wait_until(qapp: QApplication, predicate: Any, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


def make_window(qapp: QApplication, service: Any, mode: str) -> MainWindow:
    from local_ai_hub.lifecycle.services.settings_service import SettingsService

    SettingsService(service.paths.data_dir / "lifecycle" / "settings.json").set_mode(mode)
    window = MainWindow(service)
    window._mark_complex_notice_shown()
    window.show()
    qapp.processEvents()
    return window


# --------------------------------------------------------------------------- stubs
class _StubSettings:
    def __init__(self, mode: str) -> None:
        self._mode = mode

    def get(self) -> dict[str, Any]:
        return {"mode": self._mode}


class _StubOnboarding:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self._state: dict[str, Any] = {"steps": [], "purposes": [], "status": "pending"}

    def state(self) -> dict[str, Any]:
        return self._state

    def detect(self, refresh: bool = False) -> dict[str, Any]:
        return {}

    def plan(self, purpose_ids: list[str] | None = None, **kwargs: Any) -> dict[str, Any]:
        return {"routes": [], "components": [], "can_complete": True}

    def deployment_status(self) -> list[dict[str, Any]]:
        return []

    def set_purposes(self, ids: list[str]) -> None:
        self.calls.append(("set_purposes", tuple(ids)))

    def deploy(self, component_id: str | None = None, purpose_ids: list[str] | None = None) -> dict[str, Any]:
        self.calls.append(("deploy", component_id))
        return {"deployed": []}

    def complete(self, route_id: str | None = None, force: bool = False) -> dict[str, Any]:
        self.calls.append(("complete", route_id, force))
        self._state["status"] = "completed"
        return self._state

    def skip(self) -> None:
        self.calls.append(("skip",))


class _StubContainer:
    def __init__(self, mode: str) -> None:
        self.settings = _StubSettings(mode)
        self.onboarding = _StubOnboarding()
        self.store = None
        self.engine = None
        self.workbench = None
        self.paths = None


class _StubCtx:
    def __init__(self) -> None:
        self.navigate_calls: list[Any] = []
        self.toasts: list[tuple[str, str]] = []
        self.confirm_result = True

    def toast(self, message: str, tone: str = "info", *_a: Any, **_k: Any) -> None:
        self.toasts.append((str(message), str(tone)))

    def navigate(self, key: str, *_a: Any, **_k: Any) -> None:
        self.navigate_calls.append(key)

    def confirm(self, *_a: Any, **_k: Any) -> bool:
        return self.confirm_result

    def mark_stale(self, *_a: Any, **_k: Any) -> None:
        pass


def _labels(page: Any) -> list[str]:
    return [w.text() for w in page.findChildren(QLabel)]


def _buttons(page: Any, text: str) -> list[QPushButton]:
    return [b for b in page.findChildren(QPushButton) if b.text() == text]


def _make_onboarding_page(mode: str) -> tuple[OnboardingPage, _StubContainer, _StubCtx]:
    container = _StubContainer(mode)
    ctx = _StubCtx()
    page = OnboardingPage(container, ctx)
    page._loaded = True
    return page, container, ctx


# --------------------------------------------------------------------------- URL / guard
def test_star_url_is_exactly_the_public_https_repo() -> None:
    assert GITHUB_REPO_URL == EXPECTED_URL
    url = QUrl(GITHUB_REPO_URL)
    assert url.scheme() == "https"
    assert url.host() == "github.com"
    assert url.path() == "/i-am-cie/local-ai-hub-next"
    assert url.userInfo() == "" and url.query() == ""


def test_settings_repo_link_and_doc_fallback_use_single_main_repo() -> None:
    """v0.29.4: repo copy and docs fallback both live on the main source repo."""
    from local_ai_hub.desktop.pages import settings as settings_page
    from local_ai_hub.lifecycle.services import community as community_service

    assert settings_page.GITHUB_URL == EXPECTED_URL
    assert not hasattr(settings_page, "SHOWCASE_URL")
    assert settings_page.DOC_FALLBACK_URLS
    assert all(url.startswith(f"{EXPECTED_URL}/blob/main/") for url in settings_page.DOC_FALLBACK_URLS.values())
    assert (
        community_service.USER_AGENT
        == "LocalAIHub/0.16 community-reader (+https://github.com/i-am-cie/local-ai-hub-next)"
    )


def test_star_entries_use_external_browser_only() -> None:
    """No embedded browser / login web view is introduced for the Star entry."""

    for rel in ("src/local_ai_hub/desktop/links.py", "src/local_ai_hub/desktop/main_window.py"):
        source = (ROOT / rel).read_text(encoding="utf-8")
        assert "QWebEngine" not in source and "WebView" not in source
    links_source = (ROOT / "src/local_ai_hub/desktop/links.py").read_text(encoding="utf-8")
    assert "QDesktopServices.openUrl" in links_source
    assert links_source.count("https://") == 1  # only the repository URL


# --------------------------------------------------------------------------- sidebar
def test_sidebar_star_entry_visible_in_both_modes_and_opens_only_on_click(
    qapp: QApplication, service, monkeypatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)

    for mode in ("complex", "simple"):
        opened.clear()
        window = make_window(qapp, service, mode)
        try:
            btn = window.sidebar_star_btn
            sidebar = window.findChild(QWidget, "sidebar")
            assert btn.text() == SIDEBAR_STAR_TEXT
            assert sidebar is not None and sidebar.isAncestorOf(btn)
            assert sidebar.isAncestorOf(window.sidebar_version_label)
            # Sits in the same slim footer as the version label (next to it).
            assert btn.parentWidget() is window.sidebar_version_label.parentWidget()
            assert btn.isVisible()
            # Opening the app/navigating must never auto-open the browser.
            expected_landing = "dashboard" if mode == "simple" else "workbench"
            wait_until(qapp, lambda w=window, expected=expected_landing: w.current_key == expected)
            assert opened == [], mode
            before_key = window.current_key

            btn.click()
            qapp.processEvents()
            assert opened == [EXPECTED_URL], mode
            # Clicking is a pure external-link action: the app does not navigate away.
            assert window.current_key == before_key
        finally:
            window.close()
            qapp.processEvents()

    # Switch mode live: rebuilt sidebar still has a working Star entry.
    window = make_window(qapp, service, "complex")
    try:
        window._quick_mode("simple")
        wait_until(
            qapp, lambda: window._mode == "simple" and not window._mode_busy and window.current_key == "dashboard"
        )
        opened.clear()
        window.sidebar_star_btn.click()
        qapp.processEvents()
        assert opened == [EXPECTED_URL]
    finally:
        window.close()
        qapp.processEvents()


def test_open_github_repo_helper_returns_bool_from_qt(monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)
    assert open_github_repo() is True
    assert opened == [EXPECTED_URL]


# --------------------------------------------------------------------------- onboarding: complex
def test_complex_finish_step_has_skippable_star_button_and_still_completes(qapp: QApplication, monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)

    page, container, ctx = _make_onboarding_page("complex")
    page._state = {"steps": [{"title": "欢迎"}, {"title": "开始使用"}], "status": "pending", "purposes": []}
    page._plan = {"routes": [], "components": [], "blocking": [], "verified": True, "can_complete": True}
    page._detected = {"totals": {}}
    page._step = 5
    try:
        page._render()
        labels = "\n".join(_labels(page))
        assert "喜欢 Local AI Hub？" in labels
        assert "可选的" in labels and "不影响完成引导" in labels
        star_btns = _buttons(page, STAR_TEXT)
        assert len(star_btns) == 1
        finish_btns = _buttons(page, "完成引导")
        # Footer primary + finish card both offer 「完成引导」 and stay enabled.
        assert finish_btns and all(b.isEnabled() for b in finish_btns)
        # Rendering the finish step must not auto-open the browser or complete/skip.
        assert opened == []
        assert container.onboarding.calls == []

        # Clicking Star only opens the repo; it must not complete/skip/alter state.
        star_btns[0].click()
        qapp.processEvents()
        assert opened == [EXPECTED_URL]
        assert container.onboarding.calls == []
        assert ctx.navigate_calls == []
        assert page._state.get("status") == "pending"

        # Not clicking Star never blocks normal completion.
        finish_btns[-1].click()
        qapp.processEvents()
        assert ("complete", None, False) in container.onboarding.calls
        assert ctx.navigate_calls == ["workbench"]
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_complex_onboarding_skip_writes_only_skip_and_never_opens_repo(qapp: QApplication, monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)

    page, container, ctx = _make_onboarding_page("complex")
    try:
        page._skip()
        qapp.processEvents()
        assert container.onboarding.calls == [("skip",)]
        assert ctx.navigate_calls == ["workbench"]
        assert opened == []
    finally:
        page.deleteLater()
        qapp.processEvents()


# --------------------------------------------------------------------------- onboarding: simple
def test_simple_done_page_has_skippable_star_button_and_still_completes(qapp: QApplication, monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)

    page, container, ctx = _make_onboarding_page("simple")
    page._simple_phase = "progress"
    page._deploy_status = []
    try:
        # All done -> completion page (completion state recorded; stays on page
        # so the optional Star prompt is actually visible).
        page._simple_maybe_finish()
        qapp.processEvents()
        assert page._simple_phase == "done"
        assert container.onboarding.calls == [("complete", None, False)]
        assert ctx.navigate_calls == []

        labels = "\n".join(_labels(page))
        assert "都准备好啦" in labels
        assert "给项目点个 Star" in labels
        assert "可跳过" in labels and "不影响继续使用" in labels
        star_btns = _buttons(page, STAR_TEXT)
        assert len(star_btns) == 1
        start_btns = _buttons(page, "开始使用")
        assert len(start_btns) == 1

        # Rendering the done page must not auto-open the browser.
        assert opened == []
        # Clicking Star only opens the repo; completion state is unchanged and
        # no extra onboarding calls are written.
        star_btns[0].click()
        qapp.processEvents()
        assert opened == [EXPECTED_URL]
        assert container.onboarding.calls == [("complete", None, False)]
        assert ctx.navigate_calls == []

        # Not clicking Star: the primary action enters the simple home page.
        start_btns[0].click()
        qapp.processEvents()
        assert ctx.navigate_calls == ["dashboard"]
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_simple_onboarding_skip_writes_only_skip_and_never_opens_repo(qapp: QApplication, monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)

    page, container, ctx = _make_onboarding_page("simple")
    try:
        page._simple_skip()
        qapp.processEvents()
        assert container.onboarding.calls == [("skip",)]
        assert ctx.navigate_calls == ["dashboard"]
        assert opened == []
    finally:
        page.deleteLater()
        qapp.processEvents()
