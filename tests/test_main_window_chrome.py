"""F5 regression: hidden update banner / subnav must not reserve a layout strip.

The main window stacks topbar, update banner, subnav and page stack vertically.
When the banner or subnav is hidden, the page stack must sit directly under the
topbar; an empty bordered band left between them would show up as a white strip
under the top bar.
"""

from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    from local_ai_hub.desktop.theme import apply_theme

    app = QApplication.instance() or QApplication(["local-ai-hub-chrome-tests"])
    apply_theme(app)
    return app


def _pump(qapp: QApplication, times: int = 10) -> None:
    for _ in range(times):
        qapp.processEvents()
        time.sleep(0.01)


def _assert_no_hidden_chrome_strip(window: MainWindow) -> None:
    topbar = window.findChild(QWidget, "topbar")
    stack = window.stack
    assert topbar is not None
    assert window.update_banner.isHidden()
    assert window.subnav_bar.isHidden()
    # Hidden chrome widgets keep zero layout height: the stack begins right after
    # the topbar (no reserved banner/subnav band in between).
    assert stack.geometry().top() == topbar.geometry().top() + topbar.geometry().height()


def test_default_hidden_chrome_reserves_no_strip(qapp: QApplication, service) -> None:
    window = MainWindow(service)
    window.show()
    _pump(qapp)
    window.navigate("dashboard")
    _pump(qapp)
    _assert_no_hidden_chrome_strip(window)


def test_complex_onboarding_chrome_reserves_no_strip(qapp: QApplication, service) -> None:
    from local_ai_hub.lifecycle.services.settings_service import SettingsService

    SettingsService(service.paths.data_dir / "lifecycle" / "settings.json").set_mode("complex")
    window = MainWindow(service)
    window._mark_complex_notice_shown()
    window.show()
    _pump(qapp)
    window.navigate("onboarding")
    _pump(qapp)
    _assert_no_hidden_chrome_strip(window)
