"""Command-line entry point: ``python run.py`` / ``local-ai-hub``."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import threading
import time
import webbrowser

from local_ai_hub.config import configure_logging
from local_ai_hub.http_security import is_loopback_host, resolve_token


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="local-ai-hub",
        description="Local AI Hub — 本地 AI 模型自动部署与全生命周期管理",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1，仅本机可访问）")
    parser.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    parser.add_argument(
        "--data-dir",
        default=None,
        help="数据目录（默认：源码 <项目>/data，打包版 %%LOCALAPPDATA%%\\LocalAIHub\\data）",
    )
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--reload", action="store_true", help="开发模式：代码变更自动重载")
    parser.add_argument("--version", action="store_true", help="打印版本号后退出")
    parser.add_argument(
        "--log-level",
        default=None,
        help="文件日志级别（DEBUG/INFO/WARNING/ERROR，默认跟随 LAH_LOG_LEVEL）",
    )
    parser.add_argument(
        "--no-file-log",
        action="store_true",
        help="不写滚动文件日志（仅 stderr；等价于 LAH_NO_FILE_LOG=1）",
    )
    args = parser.parse_args(argv)

    if args.version:
        from local_ai_hub.lifecycle.config import APP_VERSION

        print(APP_VERSION)
        return 0

    if args.data_dir:
        os.environ["LAH_DATA_DIR"] = os.path.abspath(args.data_dir)

    # Binding to a non-loopback interface without an API token exposes the
    # whole API to the LAN; refuse to start instead of relying on the Host
    # allowlist alone. Loopback stays token-free.
    if not is_loopback_host(args.host):
        settings_snapshot = None
        with contextlib.suppress(Exception):
            from local_ai_hub.lifecycle.config import AppPaths as _CliPaths
            from local_ai_hub.lifecycle.services.settings_service import SettingsService as _CliSettings

            settings_snapshot = _CliSettings(_CliPaths.resolve(data_dir=args.data_dir).settings_file).get()
        if not resolve_token(None, settings=settings_snapshot):
            print(
                f"错误：--host {args.host} 为非回环地址，必须先设置环境变量 LAH_API_TOKEN "
                "或应用设置中的访问令牌；仅绑定 127.0.0.1 / localhost / ::1 时可免令牌启动。",
                file=sys.stderr,
            )
            return 2

    configure_logging()
    if not args.no_file_log and os.environ.get("LAH_NO_FILE_LOG") != "1":
        try:
            from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths
            from local_ai_hub.observability import log_startup, setup_file_logging

            paths = LifecyclePaths.resolve(data_dir=args.data_dir)
            setup_file_logging(paths.logs_dir, level=args.log_level)
            log_startup(paths.data_dir, argv=argv, mode="web")
        except OSError:
            # File logging is best-effort: never block the web server on a
            # permission/disk problem; stderr logging remains active.
            pass

    import uvicorn

    from local_ai_hub.lifecycle.config import APP_NAME, APP_VERSION

    url = f"http://{args.host}:{args.port}"
    print(f"\n  {APP_NAME} v{APP_VERSION}")
    print(f"  控制台：{url}")
    print(f"  API 文档：{url}/api/docs")
    print("  首次启动会扫描本机硬件，可能需要 1–2 秒。\n", flush=True)

    if not args.no_browser:
        def _open() -> None:
            time.sleep(1.2)
            with contextlib.suppress(Exception):  # noqa: BLE001
                webbrowser.open(url)

        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run(
        "local_ai_hub.lifecycle.main:create_app",
        factory=True,
        host=args.host,
        port=args.port,
        log_level="info",
        reload=args.reload,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())