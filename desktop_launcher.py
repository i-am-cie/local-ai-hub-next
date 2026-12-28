"""PyInstaller entry script for the native desktop application.

Keeping a thin top-level launcher lets PyInstaller execute a script while the
real application stays importable as the ``local_ai_hub.desktop_app`` module.
"""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path


def _fallback_error_log(exc: BaseException) -> Path | None:
    """Write the earliest possible crash record when the app cannot even import."""

    try:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        log_dir = Path(base) / "LocalAIHub" / "data" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "launcher-error.txt"
        log_file.write_text(
            "Local AI Hub 启动失败（启动器阶段）。\n\n"
            + f"Python: {sys.version}\n"
            + f"可执行文件: {sys.executable}\n\n"
            + traceback.format_exc(),
            encoding="utf-8",
        )
        return log_file
    except OSError:
        return None


def _show_fallback_dialog(log_file: Path | None) -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        message = "Local AI Hub 启动失败。"
        if log_file is not None:
            message += f"\n请查看日志：\n{log_file}"
        ctypes.windll.user32.MessageBoxW(0, message, "Local AI Hub", 0x10)
    except Exception:  # noqa: BLE001 - dialog must never mask the crash record
        pass


if __name__ == "__main__":
    try:
        from local_ai_hub.desktop_app import main

        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001 - last-resort diagnostic sink
        log_file = _fallback_error_log(exc)
        _show_fallback_dialog(log_file)
        raise
