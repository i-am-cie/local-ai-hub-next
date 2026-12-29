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
import json
import logging
import os
import sys
import traceback
from pathlib import Path
from typing import Any, cast

from .config import (
    APP_NAME,
    APP_VERSION,
    AppPaths,
    configure_logging,
    ensure_data_dir,
    is_frozen,
    resolve_data_dir,
)
from .instance import SingleInstanceIPCServer, acquire_single_instance
from .observability import log_startup, setup_file_logging


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="local-ai-hub-desktop", description=f"{APP_NAME} 原生桌面应用")
    parser.add_argument("--version", action="store_true", help="打印版本并退出")
    parser.add_argument(
        "--data-dir",
        default=None,
        help="覆盖运行时数据目录（默认：冻结 EXE 为 %%LOCALAPPDATA%%\\LocalAIHub\\data，源码为 ~/.local-ai-hub）",
    )
    parser.add_argument("--smoke-test", action="store_true", help="依次打开全部页面后自动退出（安装包冒烟测试）")
    parser.add_argument(
        "--health-check",
        action="store_true",
        help="无界面安装后健康检查（完整性/关键模块/数据目录可写），成功退出码 0，失败非 0",
    )
    parser.add_argument(
        "--security-status",
        action="store_true",
        help="输出启动安全自检 JSON（完整性/反调试/离线授权）并退出",
    )
    parser.add_argument("--mcp-stdio", action="store_true", help="以无界面 MCP stdio 服务运行（JSON-RPC）")
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="启动后最小化到系统托盘（托盘不可用时降级为正常显示主窗口）",
    )
    parser.add_argument(
        "--no-single-instance",
        action="store_true",
        help="跳过单实例保护（调试 / 多开场景；默认 GUI 仅允许一个实例）",
    )
    # Real-window audit hook (v0.20.1): used by release verification to capture
    # every main page from the installed EXE itself. Hidden from normal help.
    parser.add_argument("--ui-walk", default="", help=argparse.SUPPRESS)
    parser.add_argument("--ui-walk-mode", choices=["simple", "complex"], default="complex", help=argparse.SUPPRESS)
    parser.add_argument("--ui-walk-theme", choices=["dark", "light", "both"], default="both", help=argparse.SUPPRESS)
    parser.add_argument("--ui-walk-size", default="1440x900", help=argparse.SUPPRESS)
    parser.add_argument("--ui-walk-pages", default="", help=argparse.SUPPRESS)
    parser.add_argument("--ui-walk-settle", type=float, default=2.0, help=argparse.SUPPRESS)
    parser.add_argument("--ui-walk-drama-settle", type=float, default=10.0, help=argparse.SUPPRESS)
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


def _diagnostic_header(data_dir: Path) -> str:
    """Environment snapshot attached to every crash log entry."""

    import platform

    lines = [
        f"APP: {APP_NAME} {APP_VERSION}",
        f"Python: {sys.version.split()[0]} ({sys.executable})",
        f"Platform: {platform.platform()}",
        f"Frozen: {is_frozen()}",
        f"Data dir: {data_dir}",
    ]
    return "\n".join(lines) + "\n"


def _install_crash_logger(data_dir: Path) -> None:
    log_dir = data_dir / "logs"
    log_file = log_dir / "desktop-crash.log"
    header = _diagnostic_header(data_dir)

    def _hook(exc_type, exc, tb) -> None:  # noqa: ANN001
        text = header + "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            with open(log_file, "a", encoding="utf-8") as fh:
                fh.write("\n===== unhandled exception =====\n" + text)
        except OSError:
            pass
        with contextlib.suppress(Exception):
            logging.getLogger("local_ai_hub").error("未捕获异常", exc_info=(exc_type, exc, tb))
        try:
            if sys.__excepthook__ is not None:
                sys.__excepthook__(exc_type, exc, tb)
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = _hook


def _show_failure_dialog(data_dir: Path | None) -> None:
    """Native message box for the windowed EXE (no console to read stderr)."""

    if sys.platform != "win32":
        return
    if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen":
        return
    try:
        import ctypes

        message = f"{APP_NAME} 启动失败。"
        if data_dir is not None:
            message += f"\n请查看日志：\n{data_dir / 'logs' / 'desktop-crash.log'}"
        ctypes.windll.user32.MessageBoxW(0, message, APP_NAME, 0x10)
    except Exception:  # noqa: BLE001 - dialog must never mask the crash log
        pass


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


def _show_security_dialog(title: str, message: str, *, icon: int = 0x30) -> None:
    """Native Chinese security notice; skipped in headless/smoke runs."""

    if sys.platform != "win32":
        return
    if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen":
        return
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(0, message, title, icon)
    except Exception:  # noqa: BLE001 - notice must never mask startup
        pass


def _collect_startup_security(*, frozen: bool | None = None) -> dict[str, Any]:
    """Run integrity, anti-debug and optional license checks and update state."""

    from .security.antidebug import check_anti_debug
    from .security.integrity import verify_startup_integrity
    from .security.license import enforce_optional_license
    from .security.runtime_state import merge_security_state

    integrity = verify_startup_integrity(frozen=frozen)
    anti = check_anti_debug(frozen=frozen)
    license_report = enforce_optional_license()
    report: dict[str, Any] = {
        "integrity": integrity.to_dict(),
        "integrity_status": integrity.status,
        "integrity_reason": integrity.reason,
        "integrity_message": integrity.message,
        "debugger_detected": anti.debugger_detected,
        "anti_debug": anti.to_dict(),
        "license": license_report.to_dict(),
    }
    merge_security_state(report)
    return report


def _security_allows_run(report: dict[str, Any]) -> bool:
    status = report.get("integrity_status")
    if is_frozen():
        # Frozen bundles only start when startup integrity verified clean;
        # unavailable / error / skipped / tampered all refuse to run.
        if status != "ok":
            return False
    elif status == "tampered":
        return False
    lic = report.get("license")
    return not (isinstance(lic, dict) and lic.get("required") and not lic.get("valid"))


def _run_health_check(data_dir: str | None = None) -> int:
    """Post-install health probe used by the update helper for auto-rollback.

    Must stay headless, fast and side-effect free apart from a small probe file
    and ``updates/health_check.json``.  Exit code 0 means the freshly installed
    build is healthy enough to restart normally.
    """

    configure_logging()
    errors: list[str] = []
    checks: dict[str, Any] = {}
    paths: AppPaths | None = None
    try:
        paths = AppPaths.resolve(data_dir=data_dir)
        checks["data_dir"] = str(paths.data_dir)
        ensure_data_dir(paths.data_dir)
        probe = paths.data_dir / ".health_check_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        checks["data_dir_writable"] = True
    except Exception as exc:  # noqa: BLE001 - health probe reports every failure as data
        checks["data_dir_writable"] = False
        errors.append(f"数据目录不可写：{exc}")
    try:
        import PySide6
        from PySide6 import QtCore, QtWidgets  # noqa: F401

        from .desktop.main_window import MainWindow  # noqa: F401
        from .service import HubService  # noqa: F401

        checks["pyside6"] = getattr(PySide6, "__version__", "")
        checks["modules_import"] = True
    except Exception as exc:  # noqa: BLE001
        checks["modules_import"] = False
        errors.append(f"关键模块导入失败：{exc}")
    try:
        security = _collect_startup_security()
        checks["integrity_status"] = security.get("integrity_status")
        checks["integrity_message"] = security.get("integrity_message")
        checks["license_required"] = bool(
            isinstance(security.get("license"), dict) and security["license"].get("required")
        )
        checks["license_valid"] = bool(
            isinstance(security.get("license"), dict)
            and (not security["license"].get("required") or security["license"].get("valid"))
        )
        if security.get("integrity_status") == "tampered":
            errors.append(str(security.get("integrity_message") or "安装文件完整性校验失败"))
        if isinstance(security.get("license"), dict):
            lic = security["license"]
            if lic.get("required") and not lic.get("valid"):
                errors.append(f"离线授权校验失败：{lic.get('message') or '授权无效'}")
    except Exception as exc:  # noqa: BLE001
        checks["integrity_status"] = "error"
        errors.append(f"启动安全检查异常：{exc}")
    ok = not errors
    payload: dict[str, Any] = {
        "app": APP_NAME,
        "version": APP_VERSION,
        "frozen": is_frozen(),
        "ok": ok,
        "checks": checks,
        "errors": errors,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if paths is not None:
        with contextlib.suppress(OSError):
            out_dir = paths.data_dir / "updates"
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "health_check.json").write_text(text + "\n", encoding="utf-8")
    _safe_write_stdout(text + "\n")
    return 0 if ok else 4


def _run_security_status(data_dir: str | None = None) -> int:
    configure_logging()
    paths = AppPaths.resolve(data_dir=data_dir)
    ensure_data_dir(paths.data_dir)
    report = _collect_startup_security()
    payload: dict[str, Any] = {
        "app": APP_NAME,
        "version": APP_VERSION,
        "frozen": is_frozen(),
        "ok": _security_allows_run(report),
        **report,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    with contextlib.suppress(OSError):
        (paths.data_dir / "security-status.json").write_text(text + "\n", encoding="utf-8")
    _safe_write_stdout(text + "\n")
    return 0 if payload["ok"] else 2


def _run_mcp_stdio(data_dir: str | None = None) -> int:
    from .lifecycle.services.mcp import run_stdio
    from .lifecycle_bridge import build_lifecycle_container

    security = _collect_startup_security()
    if not _security_allows_run(security):
        with contextlib.suppress(Exception):
            sys.stderr.write(f"LocalAIHub --mcp-stdio: 安全检查未通过：{security.get('integrity_message') or ''}\n")
            sys.stderr.flush()
        return 2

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


def _guard_gui(*, smoke: bool, no_single_instance: bool) -> bool:
    """Whether the single-instance guard applies to this GUI launch."""

    return not smoke and not no_single_instance


def _quit_on_last_window_closed(*, smoke: bool, tray_installed: bool) -> bool:
    """Whether Qt should quit when the last window closes.

    A usable system tray keeps the app alive in the background; smoke tests and
    headless/no-tray environments keep the default quit-on-close behavior.
    """

    return bool(smoke or not tray_installed)


def _notify_already_running(data_dir: Path, *, woke: bool = False) -> None:
    """Friendly notice for a second instance (log + optional Qt message box)."""

    if woke:
        logging.getLogger("local_ai_hub").info(
            f"{APP_NAME} 已在运行（数据目录 %s），已唤醒已有窗口，本次启动退出。",
            data_dir,
        )
        return
    logging.getLogger("local_ai_hub").warning(
        f"{APP_NAME} 已在运行（数据目录 %s），本次启动退出。",
        data_dir,
    )
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        if QApplication.instance() is not None:
            QMessageBox.information(None, APP_NAME, f"{APP_NAME} 已在运行。")
            return
    except Exception:  # noqa: BLE001 - notice must never mask startup exit
        pass
    if sys.stderr is not None:
        with contextlib.suppress(Exception):
            sys.stderr.write(f"{APP_NAME} 已在运行。\n")
            sys.stderr.flush()


def _run_ui_walk(window: Any, app: Any, walk: dict[str, Any]) -> int:
    """Capture real-window screenshots from the running (frozen) desktop app."""
    import time

    from PySide6.QtCore import QThread

    def pump(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            QThread.msleep(20)

    width, height = (int(v) for v in str(walk["size"]).lower().split("x"))
    out_dir = Path(str(walk["out"])).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    mode = str(walk["mode"])
    pages = [p.strip() for p in str(walk["pages"]).split(",") if p.strip()]
    if not pages:
        pages = (
            ["dashboard", "workbench", "drama", "works", "model_plaza", "community", "settings"]
            if mode == "simple"
            else [
                "dashboard",
                "community",
                "workbench",
                "drama",
                "works",
                "settings",
                "catalog",
                "model_plaza",
                "models",
                "sync",
                "tiers",
                "performance",
                "deploy",
                "scan",
                "diagnostics",
                "runtime_settings",
                "mcp",
                "skills",
                "coding_tools",
                "assistant",
                "access_overview",
                "external_mcp",
            ]
        )
    themes = ["dark", "light"] if walk["theme"] == "both" else [str(walk["theme"])]
    window.resize(width, height)
    window.showNormal()
    pump(0.6)
    for theme in themes:
        window.set_theme(theme, persist=False)
        pump(0.25)
        for page in pages:
            window.navigate(page)
            settle = float(walk["settle"]) + (float(walk["drama_settle"]) if page == "drama" else 0.0)
            pump(settle)
            pump(0.4)
            target = out_dir / f"{mode}_{page}_{width}x{height}_{theme}.png"
            window.grab().save(str(target))
            _safe_write_stdout(f"SHOT {target}\n")
    window.close()
    pump(0.2)
    return 0


def _run_gui(
    data_dir: str | None = None,
    smoke: bool = False,
    no_single_instance: bool = False,
    minimized: bool = False,
    walk: dict[str, Any] | None = None,
) -> int:
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from .config import package_root
    from .desktop import DESKTOP_APP_NAME
    from .desktop.main_window import MainWindow
    from .desktop.theme import apply_theme, read_persisted_theme
    from .service import HubService

    configure_logging()
    _set_windows_app_id()
    paths = AppPaths.resolve(data_dir=data_dir)
    _install_crash_logger(paths.data_dir)
    setup_file_logging(paths.data_dir / "logs")
    log_startup(paths.data_dir, argv=sys.argv[1:], smoke=smoke, mode="gui")
    security = _collect_startup_security()
    logging.getLogger("local_ai_hub").info("启动安全状态: %s", json.dumps(security, ensure_ascii=False))
    raw_lic = security.get("license")
    lic: dict[str, Any] = raw_lic if isinstance(raw_lic, dict) else {}
    if lic.get("required") and not lic.get("valid"):
        message = f"离线授权校验失败：{lic.get('message') or '授权无效'}"
        logging.getLogger("local_ai_hub").error(message)
        if not smoke:
            _show_security_dialog(
                f"{APP_NAME} 授权校验",
                message + "\n\n请将有效授权码放到授权文件或联系提供者。",
                icon=0x10,
            )
        return 3
    if security.get("integrity_status") == "tampered":
        message = str(security.get("integrity_message") or "安装文件完整性校验失败")
        logging.getLogger("local_ai_hub").warning("完整性校验未通过（进入安全降级模式）：%s", message)
        if not smoke:
            _show_security_dialog(
                f"{APP_NAME} 完整性警告",
                message + "\n\n已进入安全降级模式：在线更新已停用，核心本地功能仍可使用。",
                icon=0x30,
            )
    if security.get("debugger_detected") and not smoke:
        import time

        time.sleep(0.25)

    lock = None
    if walk is None and _guard_gui(smoke=smoke, no_single_instance=no_single_instance):
        lock = acquire_single_instance(paths.data_dir)
        if lock is None:
            from .instance import wake_existing_instance

            woke = wake_existing_instance(paths.data_dir)
            _notify_already_running(paths.data_dir, woke=woke)
            return 0
        # lock.degraded == True: the lock could not be established (IO failure);
        # proceed without enforcement rather than blocking startup.

    ipc_server: SingleInstanceIPCServer | None = None
    pending_show = False
    window_holder: list[Any] = [None]

    def _on_ipc_show_request() -> None:
        nonlocal pending_show
        target = window_holder[0]
        if target is None:
            pending_show = True
            return
        target.show_main_window()

    try:
        app = cast(QApplication, QApplication.instance() or QApplication([sys.argv[0]]))
        app.setApplicationName(APP_NAME)
        app.setApplicationDisplayName(DESKTOP_APP_NAME)
        app.setOrganizationName("LocalAIHub")
        app.setApplicationVersion(APP_VERSION)
        icon_path = package_root() / "assets" / "app.ico"
        if icon_path.is_file():
            app.setWindowIcon(QIcon(str(icon_path)))
        # v0.18.0: resolve the persisted theme *before* the first stylesheet
        # application. Missing / unreadable preference -> warm light default;
        # an explicitly saved dark choice is honored without a light flash.
        startup_theme = read_persisted_theme(paths.data_dir / "lifecycle" / "settings.json")
        apply_theme(app, startup_theme)

        if lock is not None and lock.held:
            # Listen early (before heavy MainWindow construction) so a second
            # launch racing startup is queued and delivered to the GUI thread
            # instead of failing to find a titled Win32 window yet.
            ipc_server = SingleInstanceIPCServer(paths.data_dir, _on_ipc_show_request)
            if not ipc_server.start():
                logging.getLogger("local_ai_hub").warning("单实例 IPC 启动失败：次实例将无法请求隐藏到托盘的窗口恢复")
                ipc_server = None

        if walk is not None:
            from .lifecycle.services.settings_service import SettingsService

            SettingsService(paths.data_dir / "lifecycle" / "settings.json").set_mode(str(walk["mode"]))
        service = HubService(paths=paths, auto_scan=True)
        window = MainWindow(service)
        window_holder[0] = window
        tray = None
        if not smoke and walk is None:
            try:
                from .desktop.tray import install_system_tray

                tray = install_system_tray(window, app=app)
            except Exception:  # noqa: BLE001 - tray is optional; normal close stays usable
                logging.getLogger("local_ai_hub.desktop").warning(
                    "系统托盘初始化失败，将按普通方式关闭退出",
                    exc_info=True,
                )
                tray = None
        # Only keep the process alive after the last window closes when a
        # usable tray is installed. Smoke tests / offscreen / headless
        # environments keep the default quit-on-close behavior.
        app.setQuitOnLastWindowClosed(_quit_on_last_window_closed(smoke=smoke, tray_installed=tray is not None))
        if tray is None and not smoke:
            logging.getLogger("local_ai_hub.desktop").info("系统托盘未启用：关闭窗口将正常退出")
        # --minimized starts hidden in the tray; if the tray is unavailable
        # (offscreen / headless / disabled notification area) fall back to a
        # normal visible window so the app is never launched into a void.
        start_hidden = bool(minimized and not smoke and tray is not None and tray.is_usable())
        hidden = window.hide_to_tray() if start_hidden else False
        if not hidden:
            window.show()
        if pending_show:
            pending_show = False
            QTimer.singleShot(0, window.show_main_window)
        if security.get("debugger_detected") and not smoke:
            raw_anti = security.get("anti_debug")
            anti_message = (
                str(raw_anti.get("message"))
                if isinstance(raw_anti, dict) and raw_anti.get("message")
                else "检测到调试器环境"
            )
            QTimer.singleShot(0, lambda: window.toast(anti_message, "warn", 8000))
        if smoke:
            QTimer.singleShot(150, lambda: window.smoke_run(420))
        elif walk is None:
            window.start_startup_refresh()
        if walk is not None:
            return _run_ui_walk(window, app, walk)
        return int(app.exec())
    finally:
        if ipc_server is not None:
            with contextlib.suppress(Exception):
                ipc_server.stop()
        if lock is not None:
            lock.release()


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0] == "--skill-search-run":
        return _run_skill_search_script(raw_args[1:])
    args = _parse_args(raw_args)
    if args.version:
        _safe_write_stdout(f"{APP_NAME} {APP_VERSION} (desktop)\n")
        return 0
    if args.security_status:
        return _run_security_status(args.data_dir)
    if args.health_check:
        return _run_health_check(args.data_dir)
    if args.mcp_stdio:
        return _run_mcp_stdio(args.data_dir)
    try:
        walk = (
            {
                "out": args.ui_walk,
                "mode": args.ui_walk_mode,
                "theme": args.ui_walk_theme,
                "size": args.ui_walk_size,
                "pages": args.ui_walk_pages,
                "settle": args.ui_walk_settle,
                "drama_settle": args.ui_walk_drama_settle,
            }
            if args.ui_walk
            else None
        )
        return _run_gui(
            data_dir=args.data_dir,
            smoke=args.smoke_test,
            no_single_instance=args.no_single_instance or walk is not None,
            minimized=args.minimized,
            walk=walk,
        )
    except Exception:  # noqa: BLE001 - ensure windowed EXE leaves a crash log
        trace = traceback.format_exc()
        data_dir: Path | None = None
        try:
            data_dir = resolve_data_dir(args.data_dir)
            ensure_data_dir(data_dir)
            log_dir = data_dir / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = log_dir / "desktop-crash.log"
            with open(log_file, "a", encoding="utf-8") as fh:
                fh.write("\n===== startup failure =====\n" + _diagnostic_header(data_dir) + trace)
            # A plain-text error file survives even when the crash log itself
            # cannot be opened; it points the user (and support) at the log.
            (log_dir / "startup-error.txt").write_text(
                f"{APP_NAME} 启动失败。\n详细日志：{log_file}\n\n{trace}",
                encoding="utf-8",
            )
        except Exception:  # noqa: BLE001 - fallback path must stay readable
            if data_dir is None:
                data_dir = Path(args.data_dir).expanduser() if args.data_dir else resolve_data_dir(None)
        if sys.stderr is not None:
            with contextlib.suppress(Exception):
                sys.stderr.write(trace)
        _show_failure_dialog(data_dir)
        return 1


def _entry() -> Any:
    return main()


if __name__ == "__main__":
    raise SystemExit(main())
