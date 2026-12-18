"""Command-line entry point: ``python run.py`` / ``local-ai-hub``."""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import webbrowser


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="local-ai-hub", description="Local AI Hub — 本地 AI 模型自动部署与全生命周期管理")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1，仅本机可访问）")
    parser.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    parser.add_argument("--data-dir", default=None, help="数据目录（默认 <项目>/data）")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--reload", action="store_true", help="开发模式：代码变更自动重载")
    parser.add_argument("--version", action="store_true", help="打印版本号后退出")
    args = parser.parse_args(argv)

    if args.version:
        from local_ai_hub.lifecycle.config import APP_VERSION

        print(APP_VERSION)
        return 0

    if args.data_dir:
        os.environ["LAH_DATA_DIR"] = os.path.abspath(args.data_dir)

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
            try:
                webbrowser.open(url)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run(
        "app.main:create_app",
        factory=True,
        host=args.host,
        port=args.port,
        log_level="info",
        reload=args.reload,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())