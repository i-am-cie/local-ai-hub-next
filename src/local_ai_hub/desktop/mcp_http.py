"""Optional embedded HTTP endpoint exposing only the MCP JSON-RPC route.

This is *not* a web UI: it serves ``POST /api/mcp`` (plus ``/api/health``) so
external AI agents that speak MCP over HTTP can manage local models while the
desktop application is running. It is off by default and toggled from the
"MCP 集成" page. stdio transport is provided by ``LocalAIHub.exe --mcp-stdio``.
"""

from __future__ import annotations

import threading
import time
from typing import Any


class McpHttpServer:
    def __init__(self, container: Any, host: str = "127.0.0.1", port: int = 8765):
        self.container = container
        self.host = host
        self.port = int(port)
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()

    @property
    def running(self) -> bool:
        return bool(self._server is not None and self._thread is not None and self._thread.is_alive())

    @property
    def endpoint(self) -> str:
        return f"http://{self.host}:{self.port}/api/mcp"

    def start(self, port: int | None = None) -> str:
        with self._lock:
            target_port = int(port) if port else self.port
            if self.running:
                if target_port == self.port:
                    return self.endpoint
                self.stop()
            try:
                import uvicorn
                from fastapi import FastAPI

                from ..http_security import install_security
                from ..lifecycle.api.routes_mcp import router as mcp_router
                from ..lifecycle.config import APP_NAME, APP_VERSION
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"MCP HTTP 依赖不可用：{exc}") from exc

            app = FastAPI(
                title=f"{APP_NAME} MCP HTTP", version=APP_VERSION, docs_url=None, redoc_url=None, openapi_url=None
            )
            # Shared Host allowlist / same-origin write guard / security headers.
            # The bridge defaults to loopback and has no separate token gate;
            # expose it on the LAN only through the main app's token-protected API.
            #
            # ``require_origin=False`` lets standard MCP clients (curl, JSON-RPC
            # agents) POST without an Origin/Referer header: non-browser tooling
            # cannot carry a CSRF origin. Browser cross-origin requests are still
            # blocked — any supplied Origin/Referer must match the Host and the
            # loopback allowlist, and ``Sec-Fetch-Site: cross-site`` is rejected
            # by the shared guard.
            install_security(app, require_origin=False)
            app.state.container = self.container
            app.include_router(mcp_router, prefix="/api")

            @app.get("/api/health")
            def _health() -> dict[str, Any]:
                return {"status": "ok", "name": APP_NAME, "version": APP_VERSION, "transport": "mcp-http"}

            # log_config=None: in the frozen single-file EXE uvicorn's default logging
            # dictConfig cannot import uvicorn.logging formatters dynamically and raises
            # "Unable to configure formatter 'default'". The desktop app already configures
            # logging, so skip uvicorn's dictConfig entirely.
            config = uvicorn.Config(
                app,
                host=self.host,
                port=target_port,
                log_level="error",
                access_log=False,
                lifespan="off",
                log_config=None,
            )
            server = uvicorn.Server(config)
            errors: list[BaseException] = []

            def _run() -> None:
                try:
                    server.run()
                except BaseException as exc:  # noqa: BLE001 - reported to caller below
                    errors.append(exc)

            self.port = target_port
            self._server = server
            self._thread = threading.Thread(target=_run, name="lah-mcp-http", daemon=True)
            self._thread.start()

            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                if getattr(server, "started", False):
                    return self.endpoint
                if errors or not self._thread.is_alive():
                    break
                time.sleep(0.05)

            detail = str(errors[0]) if errors else ""
            if "address already in use" in detail.lower() or "10048" in detail:
                detail = f"端口 {target_port} 已被占用"
            self._server = None
            thread, self._thread = self._thread, None
            if thread is not None:
                try:
                    thread.join(timeout=1.0)
                except Exception:  # noqa: BLE001
                    pass
            raise RuntimeError(f"无法启动 MCP HTTP 服务：{detail or '启动超时'}")

    def stop(self) -> None:
        with self._lock:
            server, thread = self._server, self._thread
            self._server = None
            self._thread = None
            if server is not None:
                try:
                    server.should_exit = True
                except Exception:  # noqa: BLE001
                    pass
            if thread is not None:
                try:
                    thread.join(timeout=3.0)
                except Exception:  # noqa: BLE001
                    pass
