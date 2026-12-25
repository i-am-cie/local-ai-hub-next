"""System tray integration for the native PySide6 desktop client.

The desktop client stays resident in the Windows notification area after the
main window is closed.  Clicking the window close button (or Alt+F4) hides the
window while background services, deployment jobs, AI drama tasks and managed
ComfyUI/Ollama processes keep running.  Only the tray menu entry
``退出 Local AI Hub`` performs a full shutdown through the existing
``MainWindow.closeEvent`` cleanup path.

Environments without a usable tray (``QT_QPA_PLATFORM=offscreen``, headless
Linux, disabled Windows notification area, ``--smoke-test``) degrade
gracefully: no tray is installed and closing the window exits normally.

The tray icon is injectable so tests can drive a fake without a desktop
session.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject
from PySide6.QtGui import QAction, QActionGroup, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from ..config import APP_VERSION, package_root
from . import DESKTOP_APP_NAME

logger = logging.getLogger(__name__)

TRAY_HIDE_NOTICE_TITLE = f"{DESKTOP_APP_NAME} 仍在后台运行"
TRAY_HIDE_NOTICE_BODY = (
    f"{DESKTOP_APP_NAME} 仍在后台运行，部署 / 漫剧 / 本机服务会继续工作。"
    f"右键系统托盘图标可显示主窗口或退出 {DESKTOP_APP_NAME}。"
)
TRAY_HIDE_NOTICE_MS = 5000
TRAY_SHOW_TEXT = "显示主窗口"
TRAY_QUIT_TEXT = f"退出 {DESKTOP_APP_NAME}"
TRAY_CLOSE_TO_TRAY_TEXT = "关闭窗口时最小化到托盘"
MODE_LABELS = {"simple": "简单模式", "complex": "专业模式"}


def is_system_tray_available() -> bool:
    """Return whether the current Qt platform provides a usable system tray."""

    try:
        return bool(QSystemTrayIcon.isSystemTrayAvailable())
    except Exception:  # noqa: BLE001 - missing tray support must never crash startup
        return False


def normalize_mode(mode: Any) -> str:
    return "complex" if str(mode or "").strip().lower() == "complex" else "simple"


def mode_display_name(mode: Any) -> str:
    return MODE_LABELS[normalize_mode(mode)]


def build_tray_tooltip(version: str, mode: Any, active_tasks: int = 0) -> str:
    """Tooltip text: app name, version, current mode, running state, task count."""

    try:
        active = max(0, int(active_tasks))
    except (TypeError, ValueError):
        active = 0
    return f"{DESKTOP_APP_NAME} v{version} · {mode_display_name(mode)} · 运行中 · 后台任务 {active} 个"


def close_to_tray_enabled(settings_data: dict[str, Any] | None) -> bool:
    """Read ``tray.close_to_tray`` with a legacy-config-safe default of ``True``."""

    tray = settings_data.get("tray") if isinstance(settings_data, dict) else None
    if not isinstance(tray, dict):
        return True
    value = tray.get("close_to_tray", True)
    return value if isinstance(value, bool) else True


def tray_hide_notice_shown(settings_data: dict[str, Any] | None) -> bool:
    """Read ``tray.hide_notice_shown`` (defaults to ``False`` for old configs)."""

    tray = settings_data.get("tray") if isinstance(settings_data, dict) else None
    if not isinstance(tray, dict):
        return False
    value = tray.get("hide_notice_shown", False)
    return value if isinstance(value, bool) else False


class TrayController(QObject):
    """Owns the tray icon and its context menu for one :class:`MainWindow`.

    ``tray_icon`` may be a real ``QSystemTrayIcon`` or any object exposing the
    same small surface (``setToolTip``, ``setContextMenu``, ``show``, ``hide``,
    ``showMessage``, ``supportsMessages`` and an ``activated`` signal).
    """

    def __init__(
        self,
        window: Any,
        tray_icon: Any,
        *,
        availability_probe: Callable[[], bool] | None = None,
        app_version: str | None = None,
    ) -> None:
        super().__init__(window)
        self.window = window
        self.tray_icon = tray_icon
        self.app_version = str(app_version or APP_VERSION)
        self._available_probe: Callable[[], bool] = availability_probe or is_system_tray_available
        self._active = False
        self._first_hide_notified = False
        self._mode = "simple"
        self._active_tasks = 0

        self.menu = QMenu(window)
        self.menu.setObjectName("trayMenu")

        self.show_action = QAction(TRAY_SHOW_TEXT, self.menu)
        self.show_action.setObjectName("trayShowAction")
        self.show_action.triggered.connect(lambda _checked=False: self.window.show_main_window())
        self.menu.addAction(self.show_action)
        self.menu.addSeparator()

        # Read-only status lines (current mode / background task count).
        self.mode_status_action = QAction("当前模式：简单模式", self.menu)
        self.mode_status_action.setEnabled(False)
        self.menu.addAction(self.mode_status_action)
        self.task_status_action = QAction("后台任务：0 个 · 运行中", self.menu)
        self.task_status_action.setEnabled(False)
        self.menu.addAction(self.task_status_action)

        # Exclusive checkable mode switch (simple / complex).
        self.mode_action_group = QActionGroup(self)
        self.mode_action_group.setExclusive(True)
        self.simple_mode_action = QAction("简单模式", self.menu)
        self.simple_mode_action.setCheckable(True)
        self.complex_mode_action = QAction("专业模式", self.menu)
        self.complex_mode_action.setCheckable(True)
        self.mode_action_group.addAction(self.simple_mode_action)
        self.mode_action_group.addAction(self.complex_mode_action)
        self.menu.addAction(self.simple_mode_action)
        self.menu.addAction(self.complex_mode_action)
        self.simple_mode_action.triggered.connect(lambda _checked=False: self._on_mode_action("simple"))
        self.complex_mode_action.triggered.connect(lambda _checked=False: self._on_mode_action("complex"))
        self.menu.addSeparator()

        self.open_workbench_action = self._add_page_action("打开工作台", "workbench")
        self.open_model_plaza_action = self._add_page_action("打开模型广场", "model_plaza")
        self.open_drama_action = self._add_page_action("打开 AI 漫剧", "drama")
        self.open_deploy_action = self._add_page_action("打开部署任务", "deploy")
        self.open_settings_action = self._add_page_action("打开设置（模式与开关）", "runtime_settings")
        self.menu.addSeparator()

        self.close_to_tray_action = QAction(TRAY_CLOSE_TO_TRAY_TEXT, self.menu)
        self.close_to_tray_action.setCheckable(True)
        self.close_to_tray_action.setChecked(self._window_close_to_tray_setting())
        self.close_to_tray_action.toggled.connect(self._on_close_to_tray_toggled)
        self.menu.addAction(self.close_to_tray_action)
        self.menu.addSeparator()

        self.quit_action = QAction(TRAY_QUIT_TEXT, self.menu)
        self.quit_action.setObjectName("trayQuitAction")
        self.quit_action.triggered.connect(lambda _checked=False: self.window.quit_from_tray())
        self.menu.addAction(self.quit_action)

        self.menu.aboutToShow.connect(self.refresh)
        with contextlib.suppress(Exception):
            self.tray_icon.setContextMenu(self.menu)
        activated = getattr(self.tray_icon, "activated", None)
        if activated is not None and hasattr(activated, "connect"):
            activated.connect(self._on_activated)
        self.update_status(self._window_mode(), 0)

    # ------------------------------------------------------------------ menu builders
    def _add_page_action(self, text: str, page_key: str) -> QAction:
        action = QAction(text, self.menu)
        action.triggered.connect(lambda _checked=False, key=page_key: self._open_page(key))
        self.menu.addAction(action)
        return action

    # ------------------------------------------------------------------ status
    def _window_mode(self) -> str:
        snapshot = getattr(self.window, "tray_status_snapshot", None)
        if callable(snapshot):
            try:
                mode, _active = snapshot()
                return normalize_mode(mode)
            except Exception:  # noqa: BLE001 - status refresh must never break the tray
                pass
        return normalize_mode(getattr(self.window, "_mode", "simple"))

    def _window_close_to_tray_setting(self) -> bool:
        getter = getattr(self.window, "close_to_tray_setting", None)
        if callable(getter):
            try:
                return bool(getter())
            except Exception:  # noqa: BLE001
                return True
        return True

    def refresh(self) -> None:
        """Re-read mode / task count / preference before the menu is shown."""

        mode = self._window_mode()
        active = 0
        snapshot = getattr(self.window, "tray_status_snapshot", None)
        if callable(snapshot):
            with contextlib.suppress(Exception):
                mode, active = snapshot()
        self.update_status(mode, active)
        self.close_to_tray_action.blockSignals(True)
        self.close_to_tray_action.setChecked(self._window_close_to_tray_setting())
        self.close_to_tray_action.blockSignals(False)

    def update_status(self, mode: Any, active_tasks: int = 0) -> None:
        mode_key = normalize_mode(mode)
        try:
            active = max(0, int(active_tasks))
        except (TypeError, ValueError):
            active = 0
        self._mode = mode_key
        self._active_tasks = active
        with contextlib.suppress(Exception):
            self.tray_icon.setToolTip(build_tray_tooltip(self.app_version, mode_key, active))
        for action, key in ((self.simple_mode_action, "simple"), (self.complex_mode_action, "complex")):
            action.blockSignals(True)
            action.setChecked(key == mode_key)
            action.blockSignals(False)
        self.mode_status_action.setText(f"当前模式：{mode_display_name(mode_key)}")
        self.task_status_action.setText(f"后台任务：{active} 个 · 运行中")

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def active_tasks(self) -> int:
        return self._active_tasks

    def tooltip_text(self) -> str:
        """Return the tooltip currently computed for this controller."""

        return build_tray_tooltip(self.app_version, self._mode, self._active_tasks)

    # ------------------------------------------------------------------ actions
    def _on_activated(self, reason: Any = None) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick or getattr(reason, "name", "") == "DoubleClick":
            self.window.show_main_window()

    def _open_page(self, page_key: str) -> None:
        self.window.open_page_from_tray(page_key)

    def _on_mode_action(self, mode: str) -> None:
        self.window.set_mode_from_tray(mode)
        # Optimistic feedback; the window refreshes the status again when the
        # async settings write completes (or reverts on failure).
        self.update_status(mode, self._active_tasks)

    def _on_close_to_tray_toggled(self, checked: bool) -> None:
        setter = getattr(self.window, "set_close_to_tray_setting", None)
        ok = True
        if callable(setter):
            try:
                ok = bool(setter(bool(checked)))
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            self.close_to_tray_action.blockSignals(True)
            self.close_to_tray_action.setChecked(not bool(checked))
            self.close_to_tray_action.blockSignals(False)

    # ------------------------------------------------------------------ lifecycle
    def show(self) -> bool:
        """Show the tray icon; returns ``False`` when the platform rejects it."""

        if self._active:
            return True
        try:
            self.tray_icon.setContextMenu(self.menu)
            self.tray_icon.setToolTip(build_tray_tooltip(self.app_version, self._mode, self._active_tasks))
            self.tray_icon.show()
        except Exception:  # noqa: BLE001 - degrade to normal close/exit
            logger.warning("系统托盘图标显示失败，关闭窗口将按普通方式退出", exc_info=True)
            return False
        self._active = True
        return True

    def is_active(self) -> bool:
        return self._active

    def is_usable(self) -> bool:
        """Whether the tray is active *and* the desktop reports a tray area now."""

        if not self._active:
            return False
        try:
            return bool(self._available_probe())
        except Exception:  # noqa: BLE001
            return False

    def shutdown(self) -> None:
        """Hide the tray icon; idempotent and safe to call from close cleanup."""

        self._active = False
        with contextlib.suppress(Exception):
            self.menu.close()
        with contextlib.suppress(Exception):
            self.tray_icon.hide()

    def notify_first_hide(self) -> bool:
        """Show the one-time "still running in background" tray message.

        Returns ``True`` only when a message was actually requested in this
        call.  The ``tray.hide_notice_shown`` marker is persisted so later
        sessions stay quiet, and an in-memory flag prevents repeats when the
        settings file is read-only.
        """

        if self._first_hide_notified:
            return False
        shown_before = False
        checker = getattr(self.window, "tray_hide_notice_shown", None)
        if callable(checker):
            with contextlib.suppress(Exception):
                shown_before = bool(checker())
        if shown_before:
            self._first_hide_notified = True
            return False
        self._first_hide_notified = True

        supported = True
        supports_fn = getattr(self.tray_icon, "supportsMessages", None)
        if callable(supports_fn):
            with contextlib.suppress(Exception):
                supported = bool(supports_fn())
        if supported:
            try:
                self.tray_icon.showMessage(
                    TRAY_HIDE_NOTICE_TITLE,
                    TRAY_HIDE_NOTICE_BODY,
                    QSystemTrayIcon.MessageIcon.Information,
                    TRAY_HIDE_NOTICE_MS,
                )
            except Exception:  # noqa: BLE001 - notification failure must not block hiding
                logger.debug("系统托盘首次提示发送失败", exc_info=True)

        marker = getattr(self.window, "mark_tray_hide_notice_shown", None)
        if callable(marker):
            with contextlib.suppress(Exception):
                marker()
        return True


def install_system_tray(
    window: Any,
    *,
    app: Any | None = None,
    icon: QIcon | None = None,
    tray_icon: Any | None = None,
    availability_probe: Callable[[], bool] | None = None,
    app_version: str | None = None,
) -> TrayController | None:
    """Install the tray for ``window`` or return ``None`` when unusable.

    A caller-provided ``tray_icon`` bypasses icon creation and the initial
    availability check so tests can inject a fake.  Without one, unavailable
    platforms (including offscreen Qt) fall back to normal window closing.
    """

    probe = availability_probe or is_system_tray_available
    if tray_icon is None:
        try:
            available = bool(probe())
        except Exception:  # noqa: BLE001
            available = False
        if not available:
            logger.info("系统托盘不可用，关闭窗口将按普通方式退出")
            return None
        chosen = icon
        if chosen is None:
            icon_path = package_root() / "assets" / "app.ico"
            chosen = QIcon(str(icon_path)) if icon_path.is_file() else QIcon()
            if chosen.isNull():
                window_icon = getattr(window, "windowIcon", lambda: QIcon())()
                if isinstance(window_icon, QIcon) and not window_icon.isNull():
                    chosen = window_icon
            if chosen.isNull() and app is not None:
                app_icon = app.windowIcon()
                if isinstance(app_icon, QIcon):
                    chosen = app_icon
        if chosen is None or chosen.isNull():
            logger.warning("未找到可用的应用图标，系统托盘不可用")
            return None
        try:
            tray_icon = QSystemTrayIcon(chosen, window)
        except Exception:  # noqa: BLE001
            logger.warning("创建系统托盘图标失败", exc_info=True)
            return None

    controller = TrayController(
        window,
        tray_icon,
        availability_probe=probe,
        app_version=app_version or APP_VERSION,
    )
    if not controller.show():
        return None
    attach = getattr(window, "attach_tray", None)
    if callable(attach):
        with contextlib.suppress(Exception):
            attach(controller)
    return controller
