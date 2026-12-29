"""Offscreen tests for the v0.12.6 Windows system tray integration.

A fake tray icon is injected into :class:`TrayController` so the full menu,
hide-to-tray, restore, one-time notice, settings persistence and forced-quit
cleanup flows can be exercised without a real desktop tray.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QSystemTrayIcon  # noqa: E402

from local_ai_hub import desktop_app  # noqa: E402
from local_ai_hub.config import APP_VERSION  # noqa: E402
from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402
from local_ai_hub.desktop.theme import apply_theme  # noqa: E402
from local_ai_hub.desktop.tray import (  # noqa: E402
    TRAY_CLOSE_TO_TRAY_TEXT,
    TRAY_HIDE_NOTICE_BODY,
    TRAY_HIDE_NOTICE_TITLE,
    TRAY_QUIT_TEXT,
    TRAY_SHOW_TEXT,
    TrayController,
    build_tray_tooltip,
    close_to_tray_enabled,
    install_system_tray,
    tray_hide_notice_shown,
)
from local_ai_hub.instance import SingleInstanceIPCServer, send_show_command  # noqa: E402
from local_ai_hub.lifecycle.services.settings_service import SettingsError, SettingsService  # noqa: E402
from local_ai_hub.service import HubService  # noqa: E402


class _FakeSignal:
    def __init__(self) -> None:
        self.callbacks: list[Any] = []

    def connect(self, callback: Any) -> None:
        self.callbacks.append(callback)

    def emit(self, *args: Any) -> None:
        for callback in list(self.callbacks):
            callback(*args)


class FakeTrayIcon:
    """Minimal injectable tray icon double matching the QSystemTrayIcon surface."""

    def __init__(self, *, supports: bool = True, fail_show: bool = False) -> None:
        self.activated = _FakeSignal()
        self.supports = supports
        self.fail_show = fail_show
        self.tooltips: list[str] = []
        self.tooltip = ""
        self.context_menus: list[Any] = []
        self.menu: Any = None
        self.messages: list[tuple[str, str, Any, int]] = []
        self.shown = False
        self.hidden = False
        self.show_calls = 0
        self.hide_calls = 0

    def setToolTip(self, text: str) -> None:  # noqa: N802
        self.tooltip = text
        self.tooltips.append(text)

    def setContextMenu(self, menu: Any) -> None:  # noqa: N802
        self.menu = menu
        self.context_menus.append(menu)

    def show(self) -> None:
        if self.fail_show:
            raise RuntimeError("tray unavailable")
        self.shown = True
        self.hidden = False
        self.show_calls += 1

    def hide(self) -> None:
        self.shown = False
        self.hidden = True
        self.hide_calls += 1

    def supportsMessages(self) -> bool:  # noqa: N802
        return self.supports

    def showMessage(self, title: str, message: str, icon: Any, msecs: int) -> None:  # noqa: N802
        self.messages.append((title, message, icon, msecs))

    def activate(self, reason: Any) -> None:
        self.activated.emit(reason)


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-tray-tests"])
    apply_theme(app, "dark")
    return app


@pytest.fixture(autouse=True)
def _skip_onboarding_autostart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAH_SKIP_ONBOARDING", "1")


def wait_until(qapp: QApplication, predicate, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


def make_window(qapp: QApplication, service: HubService) -> MainWindow:
    window = MainWindow(service)
    # 既有用例不验证首次专业模式确认弹窗，预先标记已提示，避免阻塞。
    window._mark_complex_notice_shown()
    window.show()
    qapp.processEvents()
    return window


def install_fake(
    window: MainWindow,
    *,
    supports: bool = True,
    fail_show: bool = False,
    probe: Any | None = None,
) -> tuple[TrayController | None, FakeTrayIcon]:
    fake = FakeTrayIcon(supports=supports, fail_show=fail_show)
    controller = install_system_tray(
        window,
        tray_icon=fake,
        availability_probe=probe or (lambda: True),
        app_version=APP_VERSION,
    )
    return controller, fake


def close_all(qapp: QApplication, window: MainWindow) -> None:
    try:
        if not window._shutdown_done:
            if window._tray_controller is not None:
                window.quit_from_tray()
            else:
                window._force_quit = True
                window.close()
            qapp.processEvents()
    finally:
        qapp.setQuitOnLastWindowClosed(True)


# --------------------------------------------------------------------------- pure helpers
def test_tooltip_and_legacy_preference_defaults() -> None:
    tip = build_tray_tooltip("0.12.6", "simple", 0)
    assert tip == "Local AI Hub v0.12.6 · 简单模式 · 运行中 · 后台任务 0 个"
    complex_tip = build_tray_tooltip("0.12.6", "complex", 3)
    assert "Local AI Hub v0.12.6" in complex_tip
    assert "专业模式" in complex_tip
    assert "运行中" in complex_tip
    assert "后台任务 3 个" in complex_tip
    assert "后台任务 0 个" in build_tray_tooltip("0.12.6", "weird", -5)

    assert close_to_tray_enabled(None) is True
    assert close_to_tray_enabled({}) is True
    assert close_to_tray_enabled({"ui": {"theme": "dark"}}) is True
    assert close_to_tray_enabled({"tray": {"close_to_tray": False}}) is False
    assert close_to_tray_enabled({"tray": {"close_to_tray": "no"}}) is True
    assert tray_hide_notice_shown(None) is False
    assert tray_hide_notice_shown({}) is False
    assert tray_hide_notice_shown({"tray": {"hide_notice_shown": True}}) is True
    assert tray_hide_notice_shown({"tray": {"hide_notice_shown": "yes"}}) is False


def test_settings_tray_section_defaults_legacy_and_validation(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    svc = SettingsService(path)
    expected = {"close_to_tray": True, "hide_notice_shown": False}
    assert svc.get()["tray"] == expected
    assert svc.describe()["tray"] == expected

    svc.set_close_to_tray(False)
    assert svc.get()["tray"] == {"close_to_tray": False, "hide_notice_shown": False}
    reloaded = SettingsService(path)
    assert reloaded.get()["tray"]["close_to_tray"] is False
    assert close_to_tray_enabled(reloaded.get()) is False
    reloaded.set_tray_hide_notice_shown()
    assert reloaded.get()["tray"] == {"close_to_tray": False, "hide_notice_shown": True}
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["tray"] == {"close_to_tray": False, "hide_notice_shown": True}

    # Legacy settings files without a ``tray`` section keep defaults (enabled).
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps({"mode": "complex", "ui": {"theme": "light"}}), encoding="utf-8")
    old = SettingsService(legacy)
    assert old.get()["tray"] == expected
    assert old.get()["mode"] == "complex"
    assert old.describe()["tray"] == expected
    assert close_to_tray_enabled(old.get()) is True
    assert tray_hide_notice_shown(old.get()) is False
    old.set_close_to_tray(False)
    old.set_tray_hide_notice_shown()
    assert json.loads(legacy.read_text(encoding="utf-8"))["tray"] == {
        "close_to_tray": False,
        "hide_notice_shown": True,
    }

    before_invalid = svc.get()["tray"]
    with pytest.raises(SettingsError, match="tray.close_to_tray"):
        svc.update({"tray": {"close_to_tray": "no"}})
    with pytest.raises(SettingsError, match="tray.hide_notice_shown"):
        svc.update({"tray": {"hide_notice_shown": 1}})
    with pytest.raises(SettingsError, match="unknown setting: tray.other"):
        svc.update({"tray": {"other": True}})
    with pytest.raises(SettingsError, match="tray.close_to_tray"):
        svc.set_close_to_tray("yes")  # type: ignore[arg-type]
    with pytest.raises(SettingsError, match="tray.hide_notice_shown"):
        svc.set_tray_hide_notice_shown(1)  # type: ignore[arg-type]
    assert svc.get()["tray"] == before_invalid == {"close_to_tray": False, "hide_notice_shown": False}


def test_desktop_app_quit_policy_matrix() -> None:
    assert desktop_app._quit_on_last_window_closed(smoke=False, tray_installed=True) is False
    assert desktop_app._quit_on_last_window_closed(smoke=False, tray_installed=False) is True
    assert desktop_app._quit_on_last_window_closed(smoke=True, tray_installed=False) is True
    assert desktop_app._quit_on_last_window_closed(smoke=True, tray_installed=True) is True


# --------------------------------------------------------------------------- tray + window
def test_tray_controller_menu_structure_and_status(qapp: QApplication, service: HubService) -> None:
    window = make_window(qapp, service)
    try:
        controller, fake = install_fake(window)
        assert controller is not None
        assert window._tray_controller is controller
        assert fake.shown is True
        assert fake.menu is controller.menu

        texts = [action.text() for action in controller.menu.actions() if not action.isSeparator()]
        for expected in (
            TRAY_SHOW_TEXT,
            "简单模式",
            "专业模式",
            "打开工作台",
            "打开模型广场",
            "打开 AI 漫剧",
            "打开部署任务",
            "打开设置（模式与开关）",
            TRAY_CLOSE_TO_TRAY_TEXT,
            TRAY_QUIT_TEXT,
        ):
            assert expected in texts

        # Read-only status entries cannot be triggered as commands.
        assert controller.mode_status_action.isEnabled() is False
        assert controller.task_status_action.isEnabled() is False
        assert "简单模式" in controller.mode_status_action.text()
        assert "0" in controller.task_status_action.text()

        assert controller.close_to_tray_action.isCheckable() is True
        assert controller.close_to_tray_action.isChecked() is True
        assert controller.simple_mode_action.isCheckable() is True
        assert controller.simple_mode_action.isChecked() is True
        assert controller.complex_mode_action.isChecked() is False

        tip = fake.tooltips[-1]
        assert "Local AI Hub" in tip
        assert f"v{APP_VERSION}" in tip
        assert "简单模式" in tip
        assert "运行中" in tip
        assert "后台任务" in tip

        # ``aboutToShow`` refreshes mode/task status from the window snapshot.
        window.tray_status_snapshot = lambda: ("complex", 3)  # type: ignore[method-assign]
        controller.menu.aboutToShow.emit()
        assert controller.complex_mode_action.isChecked() is True
        assert controller.simple_mode_action.isChecked() is False
        assert controller.mode_status_action.text() == "当前模式：专业模式"
        assert "3 个" in controller.task_status_action.text()
        assert "专业模式" in fake.tooltips[-1]
        assert "后台任务 3 个" in fake.tooltips[-1]
    finally:
        close_all(qapp, window)


def test_background_task_count_combines_deploys_and_drama(qapp: QApplication, service: HubService) -> None:
    window = make_window(qapp, service)
    try:
        window._active_deploys = 2
        window.lifecycle.drama.list_tasks = lambda limit=50: [  # type: ignore[method-assign]
            {"id": "t1", "status": "running"},
            {"id": "t2", "status": "queued"},
            {"id": "t3", "status": "succeeded"},
        ]
        assert window.background_task_count() == 4
        assert window.tray_status_snapshot() == (window._mode, 4)
    finally:
        close_all(qapp, window)


def test_close_hides_to_tray_and_keeps_backend_running(qapp: QApplication, service: HubService) -> None:
    window = make_window(qapp, service)
    orig_lifecycle_close = window.lifecycle.close
    lifecycle_spy = MagicMock(wraps=orig_lifecycle_close)
    window.lifecycle.close = lifecycle_spy  # type: ignore[method-assign]
    orig_poll = window.service.stop_polling
    poll_spy = MagicMock(wraps=orig_poll)
    window.service.stop_polling = poll_spy  # type: ignore[method-assign]
    mcp_spy = None
    orig_mcp_stop = None
    if window.mcp_http is not None:
        orig_mcp_stop = window.mcp_http.stop
        mcp_spy = MagicMock(wraps=orig_mcp_stop)
        window.mcp_http.stop = mcp_spy  # type: ignore[method-assign]
    try:
        controller, fake = install_fake(window)
        assert controller is not None
        assert window.isVisible()

        window.close()
        qapp.processEvents()

        assert not window.isVisible()
        assert window._tray_hidden is True
        assert window._shutdown_done is False
        # Background services and cleanup must not run when merely hiding.
        assert lifecycle_spy.call_count == 0
        assert poll_spy.call_count == 0
        if mcp_spy is not None:
            assert mcp_spy.call_count == 0

        # One-time notice explaining the app is still running in background.
        assert len(fake.messages) == 1
        title, body, _icon, msecs = fake.messages[0]
        assert title == TRAY_HIDE_NOTICE_TITLE
        assert "仍在后台运行" in title
        assert body == TRAY_HIDE_NOTICE_BODY
        assert "仍在后台运行" in body
        assert "右键" in body
        assert "退出" in body
        assert msecs > 0
        assert window.lifecycle.settings.get()["tray"]["hide_notice_shown"] is True
        raw = json.loads(window.lifecycle.paths.settings_file.read_text(encoding="utf-8"))
        assert raw["tray"]["hide_notice_shown"] is True

        # A context-click does not restore; double-click does.
        fake.activate(QSystemTrayIcon.ActivationReason.Context)
        qapp.processEvents()
        assert not window.isVisible()
        fake.activate(QSystemTrayIcon.ActivationReason.DoubleClick)
        qapp.processEvents()
        assert window.isVisible()
        assert window._tray_hidden is False

        # Subsequent closes hide again without repeating the notice or cleanup.
        window.close()
        qapp.processEvents()
        assert not window.isVisible()
        assert len(fake.messages) == 1
        assert lifecycle_spy.call_count == 0
        assert poll_spy.call_count == 0

        # The tray menu's "显示主窗口" action also restores and activates.
        controller.show_action.trigger()
        qapp.processEvents()
        assert window.isVisible()
        assert window._tray_hidden is False
    finally:
        window.lifecycle.close = orig_lifecycle_close  # type: ignore[method-assign]
        window.service.stop_polling = orig_poll  # type: ignore[method-assign]
        if window.mcp_http is not None and orig_mcp_stop is not None:
            window.mcp_http.stop = orig_mcp_stop  # type: ignore[method-assign]
        close_all(qapp, window)


def test_single_instance_ipc_restores_tray_hidden_window_and_repaints(
    qapp: QApplication, service: HubService, tmp_path: Path
) -> None:
    """Regression: second launch after close-to-tray must call show_main_window, not raw ShowWindow."""

    window = make_window(qapp, service)
    try:
        controller, fake = install_fake(window)
        assert controller is not None

        # Spy the restore paint path so the Qt show/repaint sequence is asserted.
        repaint_calls: list[int] = []
        orig_repaint = window._repaint_after_restore

        def _spy_repaint() -> None:
            repaint_calls.append(1)
            orig_repaint()

        window._repaint_after_restore = _spy_repaint  # type: ignore[method-assign]
        window.close()
        qapp.processEvents()
        assert not window.isVisible()
        assert window._tray_hidden is True
        assert window._shutdown_done is False

        server = SingleInstanceIPCServer(tmp_path, window.show_main_window)
        assert server.start() is True
        try:
            assert send_show_command(tmp_path, timeout_ms=1500) is True
            wait_until(qapp, lambda: window.isVisible() and not window._tray_hidden)
            qapp.processEvents()
            assert window.isVisible()
            assert window._tray_hidden is False
            assert window._shutdown_done is False
            # No duplicate close-to-tray notice and at least one immediate + one
            # queued repaint pass ran through show_main_window().
            assert len(fake.messages) == 1
            assert len(repaint_calls) >= 2
        finally:
            server.stop()
    finally:
        close_all(qapp, window)


def test_first_hide_notice_persists_across_sessions(qapp: QApplication, service: HubService) -> None:
    first = make_window(qapp, service)
    try:
        controller, fake = install_fake(first)
        assert controller is not None
        first.close()
        qapp.processEvents()
        assert not first.isVisible()
        assert len(fake.messages) == 1
        assert first.lifecycle.settings.get()["tray"]["hide_notice_shown"] is True
    finally:
        close_all(qapp, first)

    second = MainWindow(HubService(paths=service.paths))
    second.show()
    qapp.processEvents()
    try:
        controller2, fake2 = install_fake(second)
        assert controller2 is not None
        assert second.lifecycle.settings.get()["tray"]["hide_notice_shown"] is True
        second.close()
        qapp.processEvents()
        assert not second.isVisible()
        assert fake2.messages == []
    finally:
        close_all(qapp, second)


def test_first_hide_notice_skipped_when_messages_unsupported(qapp: QApplication, service: HubService) -> None:
    window = make_window(qapp, service)
    try:
        controller, fake = install_fake(window, supports=False)
        assert controller is not None
        window.close()
        qapp.processEvents()
        assert not window.isVisible()
        assert fake.messages == []
        # Marker is still persisted so a later session does not pop the notice.
        assert window.lifecycle.settings.get()["tray"]["hide_notice_shown"] is True
    finally:
        close_all(qapp, window)


def test_tray_menu_navigation_actions_open_pages(qapp: QApplication, service: HubService) -> None:
    window = make_window(qapp, service)
    try:
        controller, _fake = install_fake(window)
        assert controller is not None
        nav = MagicMock()
        window.navigate = nav  # type: ignore[method-assign]
        actions = [
            (controller.open_workbench_action, "workbench"),
            (controller.open_model_plaza_action, "model_plaza"),
            (controller.open_drama_action, "drama"),
            (controller.open_deploy_action, "deploy"),
            (controller.open_settings_action, "runtime_settings"),
        ]
        for action, key in actions:
            nav.reset_mock()
            window.hide()
            window._tray_hidden = True
            action.trigger()
            qapp.processEvents()
            nav.assert_called_once_with(key)
            assert window.isVisible()
            assert window._tray_hidden is False
    finally:
        close_all(qapp, window)


def test_tray_mode_switch_persists_and_updates_status(qapp: QApplication, service: HubService) -> None:
    window = make_window(qapp, service)
    try:
        controller, fake = install_fake(window)
        assert controller is not None
        assert controller.simple_mode_action.isChecked() is True

        controller.complex_mode_action.trigger()
        wait_until(
            qapp,
            lambda: (
                window._mode == "complex"
                and not window._mode_busy
                and window.lifecycle.settings.get()["mode"] == "complex"
                and controller.complex_mode_action.isChecked()
                and "专业模式" in fake.tooltips[-1]
            ),
        )
        assert controller.simple_mode_action.isChecked() is False
        assert controller.mode_status_action.text() == "当前模式：专业模式"

        controller.simple_mode_action.trigger()
        wait_until(
            qapp,
            lambda: (
                window._mode == "simple"
                and not window._mode_busy
                and window.lifecycle.settings.get()["mode"] == "simple"
                and controller.simple_mode_action.isChecked()
                and "简单模式" in fake.tooltips[-1]
            ),
        )
        assert controller.complex_mode_action.isChecked() is False
    finally:
        close_all(qapp, window)


def test_close_to_tray_checkbox_persists_and_disabled_close_exits(qapp: QApplication, service: HubService) -> None:
    window = make_window(qapp, service)
    orig_lifecycle_close = window.lifecycle.close
    lifecycle_spy = MagicMock(wraps=orig_lifecycle_close)
    window.lifecycle.close = lifecycle_spy  # type: ignore[method-assign]
    try:
        controller, fake = install_fake(window)
        assert controller is not None
        assert controller.close_to_tray_action.isChecked() is True

        controller.close_to_tray_action.trigger()
        qapp.processEvents()
        assert controller.close_to_tray_action.isChecked() is False
        assert window.lifecycle.settings.get()["tray"]["close_to_tray"] is False
        raw = json.loads(window.lifecycle.paths.settings_file.read_text(encoding="utf-8"))
        assert raw["tray"]["close_to_tray"] is False
        assert SettingsService(window.lifecycle.paths.settings_file).get()["tray"]["close_to_tray"] is False

        # With the option disabled, closing the window performs the normal
        # cleanup and exits instead of hiding into the tray.
        window.close()
        qapp.processEvents()
        assert not window.isVisible()
        assert window._shutdown_done is True
        assert window._tray_hidden is False
        assert lifecycle_spy.call_count == 1
        assert fake.hidden is True
        assert controller.is_active() is False
        assert fake.messages == []
    finally:
        window.lifecycle.close = orig_lifecycle_close  # type: ignore[method-assign]
        qapp.setQuitOnLastWindowClosed(True)


def test_tray_quit_action_runs_full_cleanup_once(qapp: QApplication, service: HubService) -> None:
    window = make_window(qapp, service)
    orig_lifecycle_close = window.lifecycle.close
    lifecycle_spy = MagicMock(wraps=orig_lifecycle_close)
    window.lifecycle.close = lifecycle_spy  # type: ignore[method-assign]
    orig_poll = window.service.stop_polling
    poll_spy = MagicMock(wraps=orig_poll)
    window.service.stop_polling = poll_spy  # type: ignore[method-assign]
    orig_mcp_stop = None
    mcp_spy = None
    if window.mcp_http is not None:
        orig_mcp_stop = window.mcp_http.stop
        mcp_spy = MagicMock(wraps=orig_mcp_stop)
        window.mcp_http.stop = mcp_spy  # type: ignore[method-assign]
    try:
        controller, fake = install_fake(window)
        assert controller is not None

        window.close()
        qapp.processEvents()
        assert not window.isVisible()
        assert window._shutdown_done is False
        assert lifecycle_spy.call_count == 0

        controller.quit_action.trigger()
        qapp.processEvents()
        assert window._force_quit is True
        assert window._shutdown_done is True
        assert window._tray_hidden is False
        assert not window.isVisible()
        assert lifecycle_spy.call_count == 1
        assert poll_spy.call_count == 1
        if mcp_spy is not None:
            assert mcp_spy.call_count == 1
        assert fake.hidden is True
        assert controller.is_active() is False
        # Settings (including the one-time notice marker) were saved.
        assert window.lifecycle.settings.get()["tray"]["hide_notice_shown"] is True

        # Repeated quit/close stays idempotent and never re-enters tray-hide.
        controller.quit_action.trigger()
        window.close()
        qapp.processEvents()
        assert lifecycle_spy.call_count == 1
    finally:
        window.lifecycle.close = orig_lifecycle_close  # type: ignore[method-assign]
        window.service.stop_polling = orig_poll  # type: ignore[method-assign]
        if window.mcp_http is not None and orig_mcp_stop is not None:
            window.mcp_http.stop = orig_mcp_stop  # type: ignore[method-assign]
        qapp.setQuitOnLastWindowClosed(True)


def test_tray_unavailable_or_show_failure_degrades_to_normal_close(qapp: QApplication, service: HubService) -> None:
    first = make_window(qapp, service)
    try:
        controller = install_system_tray(first, availability_probe=lambda: False)
        assert controller is None
        assert first._tray_controller is None
        assert first.should_minimize_to_tray() is False
        first.close()
        qapp.processEvents()
        assert first._shutdown_done is True
        assert not first.isVisible()
    finally:
        qapp.setQuitOnLastWindowClosed(True)

    second = MainWindow(HubService(paths=service.paths))
    second.show()
    qapp.processEvents()
    try:
        controller2, fake2 = install_fake(second, fail_show=True)
        assert controller2 is None
        assert second._tray_controller is None
        assert fake2.shown is False
        second.close()
        qapp.processEvents()
        assert second._shutdown_done is True
        assert not second.isVisible()
    finally:
        qapp.setQuitOnLastWindowClosed(True)


def test_offscreen_install_system_tray_returns_none(qapp: QApplication, service: HubService) -> None:
    if QSystemTrayIcon.isSystemTrayAvailable():
        pytest.skip("this Qt platform provides a real system tray; offscreen fallback not testable")
    window = make_window(qapp, service)
    try:
        # Offscreen Qt reports no system tray; installation must degrade cleanly.
        assert install_system_tray(window) is None
        assert window._tray_controller is None
        window.close()
        qapp.processEvents()
        assert window._shutdown_done is True
    finally:
        qapp.setQuitOnLastWindowClosed(True)
