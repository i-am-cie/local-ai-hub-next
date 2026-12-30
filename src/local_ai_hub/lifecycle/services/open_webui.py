"""Optional Open WebUI compatible bridge: a local OpenAI-compatible endpoint.

This service exposes a strict ``127.0.0.1``-only HTTP bridge that speaks the
OpenAI-compatible ``/v1/models`` and ``/v1/chat/completions`` protocol, so an
optional Open WebUI frontend (or any other OpenAI-compatible client) can talk
to the chat models registered in the workbench.

Security rules enforced here:

* The bridge binds to loopback only (``127.0.0.1``); it can never listen on
  ``0.0.0.0`` or the LAN. ``port=0`` is reserved for tests (random port).
* Every request must carry a bearer token (``Authorization: Bearer <token>``
  or ``X-API-Key`` / ``X-API-Token``); missing / wrong tokens get a 401 JSON.
* The bridge token is generated once and persisted alongside the config;
  read/list/status/guide responses never echo the full token — only a last-four
  hint. ``reveal_token()`` is the single native-UI escape hatch.
* Chat calls are forwarded to the real workbench (``workbench.run`` /
  ``workbench.chat_stream``); no static canned reply is served. Errors are
  translated into OpenAI-style error JSON without leaking the token or a
  stack trace.
"""

from __future__ import annotations

import contextlib
import errno
import json
import secrets
import threading
import time
import urllib.parse
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx

from local_ai_hub.fsutil import atomic_write_json

CONFIG_FILE = "open_webui.json"
DEFAULT_FRONTEND_URL = "http://127.0.0.1:3000"
DEFAULT_PORT = 11435
# 1 MiB: JSON chat payloads are small; the bridge must never swallow an
# unbounded body.
MAX_BODY_BYTES = 1 * 1024 * 1024
PROBE_TIMEOUT_SECONDS = 3.0
MIN_PORT = 1024
MAX_PORT = 65535


class OpenWebUiError(ValueError):
    """Invalid Open WebUI bridge configuration or a bridge operation that failed."""


def _is_addr_in_use(exc: OSError) -> bool:
    """True when the OS reports the port is already occupied (Win32 + POSIX)."""

    if getattr(exc, "winerror", None) in (10048, 10013):
        return True
    return getattr(exc, "errno", None) in (errno.EADDRINUSE, errno.EACCES)


class OpenWebUiService:
    """Owns the Open WebUI bridge config, token and the local HTTP server."""

    def __init__(self, container: Any):
        self.container = container
        self._lock = threading.RLock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._actual_port: int | None = None
        self._last_error: str | None = None
        self._frontend_reachable: bool | None = None
        self._config = self._load_config()

    # ------------------------------------------------------------ persistence
    def _config_path(self) -> Path:
        return Path(self.container.paths.data_dir) / CONFIG_FILE

    def _load_config(self) -> dict[str, Any]:
        defaults: dict[str, Any] = {
            "frontend_url": DEFAULT_FRONTEND_URL,
            "port": DEFAULT_PORT,
            "enabled": False,
            "bridge_token": "",
        }
        path = self._config_path()
        raw: dict[str, Any] = {}
        with contextlib.suppress(OSError, json.JSONDecodeError, TypeError):
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        config = {**defaults, **{k: v for k, v in raw.items() if k in defaults}}
        if not isinstance(config.get("bridge_token"), str) or not config["bridge_token"].strip():
            config["bridge_token"] = secrets.token_urlsafe(32)
            self._persist(config)
        return config

    def _persist(self, config: dict[str, Any] | None = None) -> None:
        atomic_write_json(self._config_path(), config or self._config, private=True)

    # --------------------------------------------------------------- helpers
    @property
    def _token(self) -> str:
        return str(self._config.get("bridge_token") or "")

    @property
    def token_hint(self) -> str:
        token = self._token
        return token[-4:] if token else ""

    @property
    def running(self) -> bool:
        return bool(self._server is not None and self._thread is not None and self._thread.is_alive())

    @property
    def bridge_url(self) -> str | None:
        if not self.running or self._actual_port is None:
            return None
        return f"http://127.0.0.1:{self._actual_port}/v1"

    @staticmethod
    def _clean_error(exc: Exception) -> str:
        text = str(exc) or exc.__class__.__name__
        return text[:200]

    @staticmethod
    def _validate_frontend_url(url: str | None) -> str:
        if not isinstance(url, str) or not url.strip():
            raise OpenWebUiError("前端地址不能为空")
        parsed = urllib.parse.urlsplit(url.strip())
        if parsed.scheme not in {"http", "https"}:
            raise OpenWebUiError("前端地址必须是 http 或 https 开头的 URL")
        if not parsed.netloc:
            raise OpenWebUiError("前端地址缺少主机名")
        if parsed.username or parsed.password:
            raise OpenWebUiError("前端地址不允许内嵌用户名或密码")
        return parsed.geturl()

    @staticmethod
    def _validate_port(port: Any, *, allow_zero: bool = False) -> int:
        try:
            value = int(port)
        except (TypeError, ValueError):
            raise OpenWebUiError("端口必须是整数") from None
        if allow_zero and value == 0:
            return 0
        if not MIN_PORT <= value <= MAX_PORT:
            raise OpenWebUiError(f"端口必须在 {MIN_PORT}-{MAX_PORT} 之间")
        return value

    def list_exposed_models(self) -> list[dict[str, str]]:
        """Chat models that the bridge advertises to Open WebUI."""

        models: list[dict[str, str]] = []
        with contextlib.suppress(Exception):
            for item in self.container.workbench.list_models():
                if item.get("workbench_type") == "chat" and item.get("supported"):
                    uid = str(item.get("uid") or "")
                    if uid:
                        models.append({"id": uid, "name": str(item.get("name") or uid)})
        return models

    def _exposed_ids(self) -> set[str]:
        return {m["id"] for m in self.list_exposed_models()}

    # --------------------------------------------------------------- config
    def config(self) -> dict[str, Any]:
        """Redacted config: never contains the full bridge token."""

        return {
            "frontend_url": self._config["frontend_url"],
            "port": self._config["port"],
            "enabled": bool(self._config["enabled"]),
            "token_set": bool(self._token),
            "token_hint": self.token_hint,
        }

    def save_config(
        self,
        frontend_url: str | None = None,
        port: int | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if frontend_url is not None:
                self._config["frontend_url"] = self._validate_frontend_url(frontend_url)
            if port is not None:
                self._config["port"] = self._validate_port(port)
            if enabled is not None:
                self._config["enabled"] = bool(enabled)
            self._persist()
        return self.config()

    # ----------------------------------------------------------------- status
    def status(self) -> dict[str, Any]:
        return {
            "frontend_url": self._config["frontend_url"],
            "frontend_reachable": self._frontend_reachable,
            "bridge_running": self.running,
            "bridge_url": self.bridge_url,
            "enabled": bool(self._config["enabled"]),
            "port": self._actual_port or self._config["port"],
            "token_set": bool(self._token),
            "token_hint": self.token_hint,
            "models": self.list_exposed_models(),
            "last_error": self._last_error,
        }

    def reveal_token(self) -> dict[str, str]:
        """Native UI only: return the full token so it can be copied once."""

        return {"token": self._token, "token_hint": self.token_hint}

    def test_frontend(self, frontend_url: str | None = None) -> dict[str, Any]:
        """Probe the configured frontend with a short timeout (offline-safe)."""

        url = self._validate_frontend_url(frontend_url) if frontend_url is not None else self._config["frontend_url"]
        try:
            with httpx.Client(timeout=PROBE_TIMEOUT_SECONDS, follow_redirects=False) as client:
                resp = client.get(url)
            self._frontend_reachable = True
            return {"reachable": True, "status_code": resp.status_code, "error": None, "url": url}
        except Exception as exc:  # noqa: BLE001 - probe failures are reported, not raised
            self._frontend_reachable = False
            return {"reachable": False, "status_code": None, "error": self._clean_error(exc), "url": url}

    def connection_guide(self) -> dict[str, Any]:
        return {
            "base_url": self.bridge_url or f"http://127.0.0.1:{self._config['port']}/v1",
            "token_hint": self.token_hint,
            "models": self.list_exposed_models(),
            "instructions": (
                "在 Open WebUI 的「设置 → 连接 → OpenAI API」中填写 Base URL 与 API Key；"
                "API Key 为本机桥接令牌（完整令牌仅可在本机界面查看）。桥接仅监听 127.0.0.1，不对外网开放。"
            ),
        }

    # ------------------------------------------------------------- bridge lifecycle
    def start_bridge(self, port: int | None = None) -> dict[str, Any]:
        with self._lock:
            if self.running:
                if port is None or int(port) == self._actual_port:
                    return self.status()
                self._stop_locked()

            target = self._validate_port(port if port is not None else self._config["port"], allow_zero=True)
            self._last_error = None
            try:
                server = ThreadingHTTPServer(("127.0.0.1", target), self._make_handler())
            except OSError as exc:
                if _is_addr_in_use(exc):
                    raise OpenWebUiError(f"端口 {target} 已被占用，请更换端口后重试") from exc
                raise OpenWebUiError(f"桥接服务启动失败：{self._clean_error(exc)}") from exc

            server.daemon_threads = True
            thread = threading.Thread(
                target=server.serve_forever,
                name="lah-openwebui-bridge",
                daemon=True,
            )
            self._server = server
            self._thread = thread
            self._actual_port = int(server.server_address[1])
            thread.start()

            self._config["enabled"] = True
            if target != 0:
                self._config["port"] = target
            self._persist()
            return self.status()

    def stop_bridge(self) -> dict[str, Any]:
        with self._lock:
            self._stop_locked()
            self._config["enabled"] = False
            self._persist()
        return self.status()

    def _stop_locked(self) -> None:
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        self._actual_port = None
        if server is not None:
            with contextlib.suppress(Exception):
                server.shutdown()
        if thread is not None:
            thread.join(timeout=3.0)
        if server is not None:
            with contextlib.suppress(Exception):
                server.server_close()

    def close(self) -> None:
        """Tear the bridge down on container shutdown; idempotent."""

        with self._lock:
            self._stop_locked()

    # ----------------------------------------------------- workbench integration
    @staticmethod
    def _workbench_payload(body: dict[str, Any]) -> dict[str, Any]:
        payload: dict[str, Any] = {"type": "chat"}
        if isinstance(body.get("messages"), list):
            payload["messages"] = body["messages"]
        for key in ("temperature", "max_tokens", "top_p", "system_prompt"):
            if body.get(key) is not None:
                payload[key] = body[key]
        return payload

    def _resolve_record(self, uid: str) -> dict[str, Any]:
        record = self.container.store.get_model(uid)
        if not isinstance(record, dict):
            raise OpenWebUiError(f"模型不存在或不可用：{uid}")
        return record

    @staticmethod
    def _usage(metrics: dict[str, Any] | None) -> dict[str, int | None]:
        metrics = metrics or {}
        prompt_tokens = metrics.get("prompt_eval_count")
        completion_tokens = metrics.get("eval_count")
        try:
            prompt_tokens = int(prompt_tokens) if prompt_tokens is not None else None
        except (TypeError, ValueError):
            prompt_tokens = None
        try:
            completion_tokens = int(completion_tokens) if completion_tokens is not None else None
        except (TypeError, ValueError):
            completion_tokens = None
        total = None
        if prompt_tokens is not None and completion_tokens is not None:
            total = prompt_tokens + completion_tokens
        return {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "total_tokens": total}

    def chat_completion(self, uid: str, body: dict[str, Any]) -> dict[str, Any]:
        """Non-streaming OpenAI chat completion forwarded to the workbench."""

        if uid not in self._exposed_ids():
            raise OpenWebUiError(f"模型不存在或不可用：{uid}")
        self._resolve_record(uid)
        payload = self._workbench_payload(body)
        result = self.container.workbench.run(uid, payload)
        text = str(result.get("text") or "")
        metrics = result.get("metrics") or {}
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": uid,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }
            ],
            "usage": self._usage(metrics),
        }

    def chat_completion_stream(self, uid: str, body: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """Yield OpenAI streaming chunk nodes forwarded from workbench.chat_stream."""

        if uid not in self._exposed_ids():
            raise OpenWebUiError(f"模型不存在或不可用：{uid}")
        record = self._resolve_record(uid)
        payload = self._workbench_payload(body)
        first = True
        final_metrics: dict[str, Any] = {}
        for event in self.container.workbench.chat_stream(record, payload):
            event_type = str(event.get("type") or "")
            if event_type == "delta":
                delta: dict[str, Any] = {"content": str(event.get("text") or "")}
                if first:
                    delta = {"role": "assistant", "content": delta["content"]}
                    first = False
                yield {
                    "id": f"chatcmpl-{uuid.uuid4().hex}",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": uid,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                }
            elif event_type == "done":
                final_metrics = event.get("metrics") or {}
        yield {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": uid,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": self._usage(final_metrics),
        }

    # ------------------------------------------------------------- HTTP handler
    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        service = self

        class _BridgeHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "LAHOpenWebUIBridge/1.0"

            # Silence the default stderr access log; the desktop app owns logging.
            def log_message(self, *args: Any, **kwargs: Any) -> None:
                return None

            # ---------------------------------------------------------- helpers
            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

            def _send_error(self, status: int, message: str, code: str, error_type: str) -> None:
                self._send_json(
                    status,
                    {"error": {"message": message, "type": error_type, "code": code}},
                )

            def _authorized(self) -> bool:
                token = service._token
                if not token:
                    return False
                provided = ""
                authorization = (self.headers.get("Authorization") or "").strip()
                if authorization.lower().startswith("bearer "):
                    provided = authorization[7:].strip()
                else:
                    provided = (
                        self.headers.get("X-API-Key")
                        or self.headers.get("X-API-Token")
                        or ""
                    ).strip()
                return secrets.compare_digest(provided.encode("utf-8"), token.encode("utf-8"))

            def _read_body(self) -> dict[str, Any] | None:
                length_header = self.headers.get("Content-Length")
                if length_header is None:
                    self._send_error(400, "缺少 Content-Length 请求头", "invalid_request", "invalid_request_error")
                    return None
                try:
                    length = int(length_header)
                except ValueError:
                    self._send_error(400, "Content-Length 不是有效整数", "invalid_request", "invalid_request_error")
                    return None
                if length > MAX_BODY_BYTES:
                    self._send_error(413, "请求体超出 1MB 上限", "body_too_large", "invalid_request_error")
                    return None
                raw = self.rfile.read(length) if length > 0 else b""
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_error(400, "请求体不是合法 JSON", "invalid_json", "invalid_request_error")
                    return None
                if not isinstance(body, dict):
                    self._send_error(400, "请求体必须是 JSON 对象", "invalid_request", "invalid_request_error")
                    return None
                return body

            @staticmethod
            def _route(path: str) -> tuple[str, str]:
                clean = path.split("?", 1)[0].rstrip("/") or "/"
                if clean == "/v1/models":
                    return "models", "GET"
                if clean == "/v1/chat/completions":
                    return "completions", "POST"
                return "unknown", ""

            # ------------------------------------------------------------ verbs
            def do_GET(self) -> None:  # noqa: N802
                route, _ = self._route(self.path)
                if route == "unknown":
                    self._send_error(404, "路径不存在", "not_found", "invalid_request_error")
                    return
                if route != "models":
                    self._send_error(405, "方法不允许", "method_not_allowed", "invalid_request_error")
                    return
                if not self._authorized():
                    self._send_error(401, "未授权：缺少或错误的访问令牌", "invalid_token", "authentication_error")
                    return
                self._send_json(200, {"object": "list", "data": service.list_exposed_models()})

            def do_POST(self) -> None:  # noqa: N802
                route, _ = self._route(self.path)
                if route == "unknown":
                    self._send_error(404, "路径不存在", "not_found", "invalid_request_error")
                    return
                if route != "completions":
                    self._send_error(405, "方法不允许", "method_not_allowed", "invalid_request_error")
                    return
                if not self._authorized():
                    self._send_error(401, "未授权：缺少或错误的访问令牌", "invalid_token", "authentication_error")
                    return
                body = self._read_body()
                if body is None:
                    return
                uid = str(body.get("model") or "").strip()
                if not uid:
                    self._send_error(400, "缺少 model 字段", "invalid_request", "invalid_request_error")
                    return

                stream = bool(body.get("stream", False))
                try:
                    if stream:
                        self._stream_response(uid, body)
                    else:
                        result = service.chat_completion(uid, body)
                        self._send_json(200, result)
                except OpenWebUiError as exc:
                    service._last_error = service._clean_error(exc)
                    self._send_error(400, str(exc), "bridge_error", "invalid_request_error")
                except Exception as exc:  # noqa: BLE001 - never leak stack/token to the client
                    service._last_error = service._clean_error(exc)
                    self._send_error(500, "调用本地文本模型失败，请查看本地日志", "internal_error", "server_error")

            def do_PUT(self) -> None:  # noqa: N802
                self._method_not_allowed()

            def do_DELETE(self) -> None:  # noqa: N802
                self._method_not_allowed()

            def do_PATCH(self) -> None:  # noqa: N802
                self._method_not_allowed()

            def _method_not_allowed(self) -> None:
                route, _ = self._route(self.path)
                if route == "unknown":
                    self._send_error(404, "路径不存在", "not_found", "invalid_request_error")
                else:
                    self._send_error(405, "方法不允许", "method_not_allowed", "invalid_request_error")

            def _stream_response(self, uid: str, body: dict[str, Any]) -> None:
                chunks = list(service.chat_completion_stream(uid, body))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    for chunk in chunks:
                        payload = json.dumps(chunk, ensure_ascii=False)
                        self.wfile.write(f"data: {payload}\n\n".encode())
                        self.wfile.flush()
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return

        return _BridgeHandler
