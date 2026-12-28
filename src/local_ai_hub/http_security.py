"""Shared HTTP hardening for Local AI Hub FastAPI applications.

Centralizes the policies that were previously duplicated (or missing) across
the default ``api`` app, the standalone lifecycle app and the embedded MCP
HTTP bridge:

* Host header allowlist (DNS rebinding guard, IPv6 literals parsed correctly).
* Constant-time API token gate (``Authorization: Bearer <token>`` and
  ``X-API-Token`` are both accepted).
* Same-origin write guard: mutating browser requests must carry an
  ``Origin``/``Referer`` whose netloc matches the Host and whose hostname is
  allowlisted. GET/HEAD/OPTIONS are exempt.
* ``Sec-Fetch-Site: cross-site`` rejection on API prefixes.
* Security response headers (CSP, nosniff, Referrer-Policy, no-store except
  static assets).
* Request body size cap: ``Content-Length`` over the limit returns 413
  immediately; chunked / length-less bodies are counted while streaming and
  aborted once the cap is exceeded.
"""

from __future__ import annotations

import logging
import os
import secrets
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("local_ai_hub.http_security")

LOCAL_HOSTNAMES: tuple[str, ...] = ("127.0.0.1", "localhost", "::1")
MUTATING_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})

DEFAULT_TOKEN_ENV = "LAH_API_TOKEN"
# 16 MiB: generous for JSON-RPC / settings payloads while still bounding the
# memory an oversized inbound body can consume.
DEFAULT_MAX_BODY_BYTES = 16 * 1024 * 1024

CSP_HEADER = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
)
# Swagger UI / ReDoc bootstrap with an inline <script> tag; their static assets
# are still served from /static/vendor (no external CDN origins are allowed).
DOCS_CSP_HEADER = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
)

_REJECT_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def host_allowed(hostname: str, patterns: Sequence[str]) -> bool:
    """Exact hostname match only; wildcards are deliberately not accepted."""

    host = (hostname or "").strip("[]").lower()
    if not host:
        return False
    for raw in patterns:
        pattern = str(raw or "").strip().strip("[]").lower()
        if not pattern or "*" in pattern or "?" in pattern:
            continue
        if host == pattern:
            return True
    return False


def is_loopback_host(host: str) -> bool:
    """True when ``host`` is one of the local loopback names/addresses."""

    name = (host or "").strip().strip("[]").lower()
    return name in set(LOCAL_HOSTNAMES)


def settings_api_token(settings: Any) -> str:
    """Read the persisted ``security.api_token`` from a settings dict (lenient on shape)."""

    if not isinstance(settings, dict):
        return ""
    security = settings.get("security")
    if not isinstance(security, dict):
        return ""
    value = security.get("api_token", "")
    return value.strip() if isinstance(value, str) else ""


def resolve_token(
    cli_token: str | None = None,
    env_var: str = DEFAULT_TOKEN_ENV,
    settings: Any = None,
) -> str:
    """Resolve the configured API token.

    Precedence: explicit CLI argument wins, then the environment variable
    (existing behavior), then the persisted application settings
    (``security.api_token``). Environment / CLI always override the stored
    token so a machine-level token keeps priority.
    """

    if cli_token is not None and cli_token.strip():
        return cli_token.strip()
    env_value = os.environ.get(env_var, "").strip()
    if env_value:
        return env_value
    return settings_api_token(settings)


def extract_token(headers: Any) -> str:
    """Pull a bearer token from ``Authorization`` or the ``X-API-Token`` header."""

    authorization = headers.get("authorization", "") or ""
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return headers.get("x-api-token", "").strip()


def token_matches(provided: str, expected: str) -> bool:
    """Constant-time comparison; UTF-8 bytes compared so a malformed header never 500s."""

    if not expected or not provided:
        return False
    return secrets.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def _origin_matches_host(source: str, host_netloc: str, allowed_hosts: Sequence[str]) -> bool:
    parsed = urlsplit(source)
    origin_hostname = parsed.hostname or ""
    host_hostname = urlsplit(f"//{host_netloc}").hostname or ""
    return (
        parsed.scheme in {"http", "https"}
        and parsed.netloc.lower() == host_netloc.lower()
        and host_allowed(origin_hostname, allowed_hosts)
        and host_allowed(host_hostname, allowed_hosts)
    )


def _reject(status_code: int, detail: str, *, extra_headers: dict[str, str] | None = None) -> JSONResponse:
    headers = dict(_REJECT_HEADERS)
    if extra_headers:
        headers.update(extra_headers)
    return JSONResponse(status_code=status_code, content={"detail": detail}, headers=headers)


class HostAllowlistMiddleware:
    """ASGI host allowlist that parses IPv6 Host headers correctly.

    Starlette's ``TrustedHostMiddleware`` splits ``Host`` on the first colon, so
    ``[::1]:8765`` never matches. Parsing with ``urlsplit`` handles bracketed
    IPv6 literals and port suffixes consistently across Starlette versions.
    """

    def __init__(self, app: Any, allowed_hosts: Sequence[str]) -> None:
        self.app = app
        self.allowed_hosts = tuple(str(h).strip() for h in allowed_hosts if str(h).strip())

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") in {"http", "websocket"}:
            host_header = ""
            for key, value in scope.get("headers") or []:
                if key.lower() == b"host":
                    host_header = value.decode("latin-1")
                    break
            try:
                hostname = urlsplit(f"//{host_header}").hostname or ""
            except ValueError:
                hostname = ""
            if not host_allowed(hostname, self.allowed_hosts):
                if scope.get("type") == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                response = JSONResponse(
                    status_code=400,
                    content={"detail": "Invalid host header"},
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


class _SecurityGuardMiddleware(BaseHTTPMiddleware):
    """Token gate, same-origin write check, Sec-Fetch-Site guard and security headers."""

    def __init__(
        self,
        app: Any,
        *,
        allowed_hosts: Sequence[str],
        expected_token: str,
        token_exempt_paths: Sequence[str],
        guard_prefixes: Sequence[str],
        docs_paths: Sequence[str],
        enable_same_origin: bool,
        require_origin: bool = True,
    ) -> None:
        super().__init__(app)
        self.allowed_hosts = tuple(allowed_hosts)
        self.expected_token = expected_token or ""
        self.token_exempt_paths = tuple(token_exempt_paths)
        self.guard_prefixes = tuple(guard_prefixes)
        self.docs_paths = tuple(docs_paths)
        self.enable_same_origin = enable_same_origin
        self.require_origin = require_origin

    def _guarded(self, path: str) -> bool:
        return any(path.startswith(prefix) for prefix in self.guard_prefixes)

    def _token_exempt(self, path: str) -> bool:
        return any(path == exempt or path.startswith(exempt.rstrip("/") + "/") for exempt in self.token_exempt_paths)

    async def dispatch(self, request: Request, call_next: Any) -> JSONResponse:
        path = request.url.path

        if self._guarded(path) and request.headers.get("sec-fetch-site", "").strip().lower() == "cross-site":
            return _reject(403, "Cross-site API request rejected")

        if self.expected_token and self._guarded(path) and not self._token_exempt(path):
            provided = extract_token(request.headers)
            if not token_matches(provided, self.expected_token):
                return _reject(
                    401,
                    "API token required",
                    extra_headers={"WWW-Authenticate": "Bearer"},
                )

        if self.enable_same_origin and request.method in MUTATING_METHODS:
            host_netloc = request.headers.get("host", "").strip().lower()
            source = request.headers.get("origin") or request.headers.get("referer")
            if source:
                # A browser-derived header is still validated strictly even when
                # the absence of Origin/Referer is tolerated.
                if not _origin_matches_host(source, host_netloc, self.allowed_hosts):
                    return _reject(403, "Cross-origin write request rejected")
            elif self.require_origin:
                return _reject(403, "Write request requires a same-origin Origin or Referer header")

        response = await call_next(request)
        is_docs = path in self.docs_paths
        response.headers.setdefault("Content-Security-Policy", DOCS_CSP_HEADER if is_docs else CSP_HEADER)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if not path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response


class _BodyTooLarge(Exception):
    """Raised internally when an inbound mutating body exceeds the configured cap."""


class RequestBodyLimitMiddleware:
    """Cap inbound request bodies for mutating methods.

    ``Content-Length`` is checked up front; chunked / length-less bodies are
    counted as chunks stream through and the request is aborted once the cap
    is exceeded. Static asset routes are exempt.
    """

    def __init__(
        self,
        app: Any,
        *,
        max_bytes: int,
        exempt_prefixes: Sequence[str],
        overrides: Sequence[tuple[str, int]] = (),
    ) -> None:
        self.app = app
        self.max_bytes = int(max_bytes)
        self.exempt_prefixes = tuple(exempt_prefixes)
        # Exact-path overrides let a documented upload route accept larger
        # bodies (e.g. feedback attachments, max 3 x 10MB base64) without
        # loosening the global cap for every other mutating endpoint.
        self.overrides: tuple[tuple[str, int], ...] = tuple((str(path), int(limit)) for path, limit in overrides)

    def _limit_for(self, path: str) -> int:
        for exact_path, limit in self.overrides:
            if path == exact_path:
                return max(self.max_bytes, limit)
        return self.max_bytes

    async def _too_large(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        response = JSONResponse(
            status_code=413,
            content={"detail": "请求体超出大小上限"},
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )
        await response(scope, receive, send)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or scope.get("method") not in MUTATING_METHODS:
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if any(path.startswith(prefix) for prefix in self.exempt_prefixes):
            await self.app(scope, receive, send)
            return

        limit = self._limit_for(path)
        headers = dict(scope.get("headers") or [])
        content_length = headers.get(b"content-length")
        if content_length is not None:
            try:
                if int(content_length) > limit:
                    await self._too_large(scope, receive, send)
                    return
            except ValueError:
                pass

        received = 0

        async def limited_receive() -> dict[str, Any]:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLarge()
            return message

        try:
            await self.app(scope, limited_receive, send)
        except _BodyTooLarge:
            await self._too_large(scope, receive, send)


def install_security(
    app: FastAPI,
    *,
    allowed_hosts: Sequence[str] | None = None,
    expected_token: str | None = None,
    token_exempt_paths: Sequence[str] = ("/api/health",),
    guard_prefixes: Sequence[str] = ("/api/",),
    docs_paths: Sequence[str] = ("/docs", "/redoc"),
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    body_limit_exempt_prefixes: Sequence[str] = ("/static/",),
    body_limit_overrides: Sequence[tuple[str, int]] = (),
    enable_same_origin: bool = True,
    require_origin: bool = True,
) -> None:
    """Attach the shared host / token / origin / headers / body-cap middlewares to ``app``."""

    hosts = tuple(allowed_hosts or LOCAL_HOSTNAMES)
    app.add_middleware(HostAllowlistMiddleware, allowed_hosts=hosts)
    app.add_middleware(
        _SecurityGuardMiddleware,
        allowed_hosts=hosts,
        expected_token=expected_token or "",
        token_exempt_paths=tuple(token_exempt_paths),
        guard_prefixes=tuple(guard_prefixes),
        docs_paths=tuple(docs_paths),
        enable_same_origin=enable_same_origin,
        require_origin=require_origin,
    )
    app.add_middleware(
        RequestBodyLimitMiddleware,
        max_bytes=max_body_bytes,
        exempt_prefixes=tuple(body_limit_exempt_prefixes),
        overrides=tuple(body_limit_overrides),
    )
