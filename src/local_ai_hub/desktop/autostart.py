"""Per-user Windows autostart registration.

The app launches itself minimized to the system tray on logon by writing a
single ``HKCU`` ``Run`` value (no machine-wide / admin requirement). On
non-Windows platforms every call degrades to a no-op returning ``False`` so the
desktop code can stay cross-platform without feature detection branching.

Registry layout::

    HKEY_CURRENT_USER
      Software\\Microsoft\\Windows\\CurrentVersion\\Run
        LocalAIHub = "\"<LocalAIHub.exe 或 python.exe>\" --minimized"

The uninstaller removes this same value; see ``installer/LocalAIHub.iss``.
"""

from __future__ import annotations

import contextlib
import logging
import sys
from typing import Any

logger = logging.getLogger(__name__)

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "LocalAIHub"


def launch_command() -> str:
    """Command line stored in the ``Run`` value for the current interpreter."""

    return f'"{sys.executable}" --minimized'


def _winreg_module() -> Any | None:
    """Return the stdlib ``winreg`` module on Windows, otherwise ``None``."""

    if sys.platform != "win32":
        return None
    try:
        import winreg

        return winreg
    except ImportError:  # pragma: no cover - winreg is stdlib on CPython Windows
        return None


def is_enabled() -> bool:
    """Whether the per-user autostart entry currently exists."""

    winreg = _winreg_module()
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH) as key:
            value, _ = winreg.QueryValueEx(key, RUN_VALUE_NAME)
        return bool(str(value or "").strip())
    except OSError:
        return False


def set_enabled(enabled: bool) -> tuple[bool, str]:
    """Create or remove the per-user autostart entry.

    Returns ``(success, message)`` where ``message`` is a Chinese user-facing
    explanation suitable for a toast. Registry failures never raise; the
    caller surfaces the returned message instead.
    """

    winreg = _winreg_module()
    if winreg is None:
        return False, "当前系统不支持开机自启（仅 Windows 可用）"
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH) as key:
            if enabled:
                winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, launch_command())
            else:
                with contextlib.suppress(OSError):
                    # Value already absent: treat removal as idempotent success.
                    winreg.DeleteValue(key, RUN_VALUE_NAME)
        return True, "已开启开机自启（启动后最小化到托盘）" if enabled else "已关闭开机自启"
    except OSError as exc:
        logger.warning("autostart registry update failed: %s", exc)
        return False, f"写入开机自启注册表失败：{exc}"
