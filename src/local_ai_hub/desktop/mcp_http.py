"""Optional embedded HTTP endpoint exposing only the MCP JSON-RPC route.

This is *not* a web UI: it serves ``POST /api/mcp`` (plus ``/api/health``) so
external AI agents that speak MCP over HTTP can manage local models while the
desktop application is running. It is off by default and toggled from the
"MCP 集成" page. stdio transport is provided by ``LocalAIHub.exe --mcp-stdio``.
"""

from __future__ import annotations

import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from local_ai_hub.fsutil import atomic_write_text, mask_secret


class McpHttpServer:
    def __init__(self, container: Any, host: str = "127.0.0.1", port: int = 8765):
        self.container = container
        self.host = host
        self.port = int(port)
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._bridge_token: str = ""

    @property
    def running(self) -> bool:
        return bool(self._server is not None and self._thread is not None and self._thread.is_alive())

    @property
    def endpoint(self) -> str:
        return f"http://{self.host}:{self.port}/api/mcp"

    def _token_path(self) -> Path | None:
        paths = getattr(self.container, "paths", None)
        data_dir = getattr(paths, "data_dir", None)
        if data_dir is None and hasattr(paths, "settings_file"):
            data_dir = Path(paths.settings_file).parent
        if data_dir is None:
            return None
        return Path(data_dir) / "mcp_http_token"

    def _get_token(self) -> str:
        """Independent bridge token: env override or privately persisted random token."""

        if self._bridge_token:
            return self._bridge_token
        env_token = os.environ.get("LAH_MCP_HTTP_TOKEN", "").strip()
        if env_token:
            self._bridge_token = env_token
            return env_token
        path = self._token_path()
        if path is not None and path.is_file():
            try:
                stored = path.read_text(encoding="utf-8").strip()
                if stored:
                    self._bridge_token = stored
                    return stored
            except OSError:
                pass
        token = secrets.token_urlsafe(32)
        self._bridge_token = token
        if path is not None:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_text(path, token, private=True)
            except OSError:
                pass
        return token

    @property
    def token_hint(self) -> str:
        return mask_secret(self._get_token())

    def token(self) -> str:
        """Return the bridge token for the local desktop UI's copy action only."""

        return self._get_token()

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
            # The bridge ALWAYS enforces its own token (separate from the main
            # API token and persisted privately) so local processes/websites
            # cannot drive MCP tools without explicit credentials.
            #
            # ``require_origin=False`` lets standard MCP clients (curl, JSON-RPC
            # agents) POST without an Origin/Referer header: non-browser tooling
            # cannot carry a CSRF origin. Browser cross-origin requests are still
            # blocked — any supplied Origin/Referer must match the Host and the
            # loopback allowlist, and ``Sec-Fetch-Site: cross-site`` is rejected
            # by the shared guard.
            install_security(app, expected_token=self._get_token(), require_origin=False)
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
