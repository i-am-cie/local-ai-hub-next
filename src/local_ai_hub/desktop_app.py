"""Desktop entry point for the native PySide6 Local AI Hub application.

Usage:
    local-ai-hub-desktop                  # equivalent to python -m local_ai_hub.desktop_app
    python -m local_ai_hub.desktop_app --version
    python -m local_ai_hub.desktop_app --data-dir D:\\lah-data
    LocalAIHub.exe --smoke-test           # launch all pages once and exit (packaging check)
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import traceback
from pathlib import Path
from typing import Any, cast

from .config import APP_NAME, APP_VERSION, AppPaths, configure_logging


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="local-ai-hub-desktop", description=f"{APP_NAME} 原生桌面应用")
    parser.add_argument("--version", action="store_true", help="打印版本并退出")
    parser.add_argument("--data-dir", default=None, help="覆盖运行时数据目录（默认 ~/.local-ai-hub）")
    parser.add_argument("--smoke-test", action="store_true", help="依次打开全部页面后自动退出（安装包冒烟测试）")
    parser.add_argument("--mcp-stdio", action="store_true", help="以无界面 MCP stdio 服务运行（JSON-RPC）")
    return parser.parse_args(argv)


def _safe_write_stdout(text: str) -> None:
    stream = sys.stdout
    if stream is None:
        return
    try:
        stream.write(text)
        stream.flush()
    except Exception:  # noqa: BLE001 - windowed EXE may not have a usable stdout
        pass


def _set_windows_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        from .desktop import WINDOW_APP_ID

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(WINDOW_APP_ID)
    except Exception:  # noqa: BLE001
        pass


def _install_crash_logger(data_dir: Path) -> None:
    log_dir = data_dir / "logs"
    log_file = log_dir / "desktop-crash.log"

    def _hook(exc_type, exc, tb) -> None:  # noqa: ANN001
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            with open(log_file, "a", encoding="utf-8") as fh:
                fh.write("\n===== unhandled exception =====\n" + text)
        except OSError:
            pass
        try:
            if sys.__excepthook__ is not None:
                sys.__excepthook__(exc_type, exc, tb)
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = _hook


def _ensure_stdio_streams() -> bool:
    """Make stdin/stdout usable for MCP stdio even in a windowed PyInstaller build."""

    if sys.stdin is not None and sys.stdout is not None:
        for stream in (sys.stdin, sys.stdout):
            try:
                reconfigure = getattr(stream, "reconfigure", None)
                if callable(reconfigure):
                    reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass
        return True
    if sys.platform != "win32":
        return sys.stdin is not None and sys.stdout is not None
    try:
        import ctypes
        import msvcrt

        k32 = ctypes.windll.kernel32
        k32.GetStdHandle.restype = ctypes.c_void_p
        k32.GetStdHandle.argtypes = [ctypes.c_int]
        invalid = ctypes.c_void_p(-1).value
        in_handle = k32.GetStdHandle(-10)
        out_handle = k32.GetStdHandle(-11)
        if sys.stdin is None and in_handle not in (None, 0, invalid):
            fd = msvcrt.open_osfhandle(int(in_handle), os.O_RDONLY)
            sys.stdin = os.fdopen(fd, "r", encoding="utf-8", errors="replace", buffering=1, newline="\n")
        if sys.stdout is None and out_handle not in (None, 0, invalid):
            fd = msvcrt.open_osfhandle(int(out_handle), os.O_WRONLY)
            sys.stdout = os.fdopen(fd, "w", encoding="utf-8", errors="replace", buffering=1, newline="\n")
    except Exception:  # noqa: BLE001
        pass
    return sys.stdin is not None and sys.stdout is not None


def _run_mcp_stdio(data_dir: str | None = None) -> int:
    from .lifecycle.services.mcp import run_stdio
    from .lifecycle_bridge import build_lifecycle_container

    if not _ensure_stdio_streams():
        with contextlib.suppress(Exception):
            sys.stderr.write("LocalAIHub --mcp-stdio: stdin/stdout are unavailable\n")
            sys.stderr.flush()
        return 2
    paths = AppPaths.resolve(data_dir=data_dir)
    container = build_lifecycle_container(paths)
    try:
        return int(run_stdio(container) or 0)
    finally:
        with contextlib.suppress(Exception):
            container.close()


def _run_skill_search_script(argv: list[str]) -> int:
    """Run a bundled skill search script in-process (frozen EXE has no python.exe)."""

    if not argv:
        return 2
    script = Path(argv[0])
    if not script.is_file():
        return 2
    if not _ensure_stdio_streams():
        return 2
    import runpy

    sys.argv = [str(script), *argv[1:]]
    sys.path.insert(0, str(script.parent))
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        return 1
    except Exception:  # noqa: BLE001
        with contextlib.suppress(Exception):
            traceback.print_exc()
        return 1
    return 0


def _run_gui(data_dir: str | None = None, smoke: bool = False) -> int:
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from .config import package_root
    from .desktop import DESKTOP_APP_NAME
    from .desktop.main_window import MainWindow
    from .desktop.theme import apply_theme
    from .service import HubService

    configure_logging()
    _set_windows_app_id()
    paths = AppPaths.resolve(data_dir=data_dir)
    _install_crash_logger(paths.data_dir)

    app = cast(QApplication, QApplication.instance() or QApplication([sys.argv[0]]))
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(DESKTOP_APP_NAME)
    app.setOrganizationName("LocalAIHub")
    app.setApplicationVersion(APP_VERSION)
    icon_path = package_root() / "assets" / "app.ico"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))
    apply_theme(app)

    service = HubService(paths=paths, auto_scan=True)
    window = MainWindow(service)
    window.show()
    if smoke:
        QTimer.singleShot(150, lambda: window.smoke_run(420))
    else:
        window.start_startup_refresh()
    return int(app.exec())


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0] == "--skill-search-run":
        return _run_skill_search_script(raw_args[1:])
    args = _parse_args(raw_args)
    if args.version:
        _safe_write_stdout(f"{APP_NAME} {APP_VERSION} (desktop)\n")
        return 0
    if args.mcp_stdio:
        return _run_mcp_stdio(args.data_dir)
    try:
        return _run_gui(data_dir=args.data_dir, smoke=args.smoke_test)
    except Exception:  # noqa: BLE001 - ensure windowed EXE leaves a crash log
        data_dir = Path(args.data_dir).expanduser() if args.data_dir else (Path.home() / ".local-ai-hub")
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            log_file = data_dir / "logs" / "desktop-crash.log"
            log_file.parent.mkdir(parents=True, exist_ok=True)
            with open(log_file, "a", encoding="utf-8") as fh:
                fh.write("\n===== startup failure =====\n" + traceback.format_exc())
        except OSError:
            pass
        if sys.stderr is not None:
            with contextlib.suppress(Exception):
                sys.stderr.write(traceback.format_exc())
        return 1


def _entry() -> Any:
    return main()


if __name__ == "__main__":
    raise SystemExit(main())
