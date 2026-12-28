"""Self-hostable FastAPI feedback service (v0.22.0).

Endpoints mirror the design contract: anonymous submissions, ticket status polling,
optional QQ / WeChat OAuth binding, and an admin surface for maintainers. Secrets
(admin token, OAuth secrets, LLM API key) live only in the server environment;
lookup tokens and account tokens are stored hashed, and admin responses never echo
token hashes or raw lookup tokens.

``triage`` / ``report`` are imported lazily inside their handlers so this module
stays importable while those modules are implemented in parallel.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ..config import APP_VERSION
from .attachments import decode_content_b64, prepare_record_attachments, strip_transport_fields
from .models import (
    FeedbackError,
    FeedbackValidationError,
    coerce_bool,
    hash_token,
    new_secret,
    new_ticket_id,
    normalize_submission,
    utc_now,
)
from .oauth import (
    OAuthConfig,
    OAuthError,
    build_authorize_url,
    decode_oauth_state,
    encode_oauth_state,
    exchange_code,
    provider_status,
)
from .sanitize import sanitize_text
from .store import FeedbackStore

__all__ = ["FeedbackServerConfig", "create_feedback_app"]

logger = logging.getLogger(__name__)

_PROVIDERS = ("qq", "wechat")
_SESSION_TTL_SECONDS = 90 * 24 * 3600
_BINDING_TTL_SECONDS = 180


@dataclass
class FeedbackServerConfig:
    """Server deployment settings, resolved from environment variables."""

    db_path: str = "feedback.db"
    admin_token: str = ""
    state_secret: str = ""
    public_url: str = "http://127.0.0.1:8790"
    rate_limit_max: int = 10
    rate_limit_window_seconds: int = 600
    rate_limit_db_path: str = ""
    trust_proxy: bool = False
    max_body_bytes: int = 64_000
    attachments_dir: str = ""
    max_attachment_body_bytes: int = 48_000_000
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: str = ""

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, *, db_path: str | None = None) -> FeedbackServerConfig:
        env: Mapping[str, str] = environ if environ is not None else os.environ

        def _get(name: str) -> str:
            return str(env.get(name, "") or "").strip()

        def _int(name: str, default: int) -> int:
            raw = _get(name)
            try:
                return max(1, int(raw)) if raw else default
            except ValueError:
                return default

        def _int_min(name: str, default: int, minimum: int) -> int:
            raw = _get(name)
            try:
                return max(minimum, int(raw)) if raw else default
            except ValueError:
                return default

        def _truthy(name: str) -> bool:
            return _get(name).lower() in {"1", "true", "yes", "on"}

        return cls(
            db_path=db_path or _get("LAH_FEEDBACK_DB") or "feedback.db",
            admin_token=_get("LAH_FEEDBACK_ADMIN_TOKEN"),
            state_secret=_get("LAH_FEEDBACK_STATE_SECRET"),
            public_url=_get("LAH_FEEDBACK_PUBLIC_URL") or "http://127.0.0.1:8790",
            rate_limit_max=_int("LAH_FEEDBACK_RATE_LIMIT_MAX", 10),
            rate_limit_window_seconds=_int("LAH_FEEDBACK_RATE_LIMIT_WINDOW", 600),
            rate_limit_db_path=_get("LAH_FEEDBACK_RATE_LIMIT_DB"),
            trust_proxy=_truthy("LAH_FEEDBACK_TRUST_PROXY"),
            max_body_bytes=_int("LAH_FEEDBACK_MAX_BODY_BYTES", 64_000),
            attachments_dir=_get("LAH_FEEDBACK_ATTACHMENTS_DIR"),
            max_attachment_body_bytes=_int_min("LAH_FEEDBACK_MAX_ATTACHMENT_BODY_BYTES", 48_000_000, 1_000),
            llm_base_url=_get("LAH_FEEDBACK_LLM_BASE_URL"),
            llm_model=_get("LAH_FEEDBACK_LLM_MODEL"),
            llm_api_key=_get("LAH_FEEDBACK_LLM_API_KEY"),
        )


class _SlidingWindowLimiter:
    """Sliding-window limiter keyed by client address.

    Persistence: when ``db_path`` is a concrete SQLite file, events are recorded in
    that database so the cap survives restarts and is shared by processes that open
    the same file. When ``db_path`` is empty / ``:memory:`` the window lives in
    process memory (thread-safe) and resets on restart.

    Concurrency: one shared connection (``check_same_thread=False``) guarded by an
    internal lock; ``busy_timeout`` lets contending processes wait instead of
    failing immediately. Each decision runs in a single ``BEGIN IMMEDIATE``
    transaction: expire the key's stale events → count in-window events → insert
    only when under the cap, so concurrent writers cannot overshoot the limit.

    Degradation: if the database cannot be opened, or a write fails after SQLite's
    busy retries (read-only directory, disk error, persistent lock), the limiter
    logs a warning, rolls back, and falls back to the in-memory window for the
    rest of its lifetime. ``allow`` never raises.
    """

    _GLOBAL_SWEEP_EVERY = 64
    _BUSY_TIMEOUT_MS = 5_000

    def __init__(self, max_events: int, window_seconds: int, db_path: str | Path | None = None) -> None:
        self._max = max(1, int(max_events))
        self._window = max(1, int(window_seconds))
        self._lock = threading.Lock()
        self._memory: dict[str, deque[float]] = {}
        self._db_path = "" if db_path is None else str(db_path)
        self._conn: sqlite3.Connection | None = None
        self._sweep_counter = 0
        if self._db_path and self._db_path != ":memory:":
            self._open_db()

    # --------------------------------------------------------------- database
    def _open_db(self) -> None:
        conn: sqlite3.Connection | None = None
        try:
            target = Path(self._db_path)
            if str(target.parent) not in ("", "."):
                target.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self._db_path, check_same_thread=False, timeout=5.0)
            conn.execute(f"PRAGMA busy_timeout={self._BUSY_TIMEOUT_MS}")
            conn.isolation_level = None
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS rate_events (
                    key TEXT NOT NULL,
                    ts REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_rate_events_key_ts ON rate_events(key, ts);
                CREATE INDEX IF NOT EXISTS idx_rate_events_ts ON rate_events(ts);
                """
            )
            self._conn = conn
        except (sqlite3.Error, OSError):
            logger.warning(
                "rate limiter DB unavailable (%s); falling back to in-memory window",
                self._db_path,
                exc_info=True,
            )
            with contextlib.suppress(sqlite3.Error, OSError):
                if conn is not None:
                    conn.close()
            self._db_path = ""
            self._conn = None

    def _degrade(self) -> None:
        if self._conn is not None:
            with contextlib.suppress(sqlite3.Error):
                self._conn.close()
        self._conn = None
        self._db_path = ""

    # --------------------------------------------------------------- in memory
    def _allow_memory(self, key: str, now: float) -> bool:
        bucket = self._memory.setdefault(key, deque())
        while bucket and now - bucket[0] > self._window:
            bucket.popleft()
        if len(bucket) >= self._max:
            return False
        bucket.append(now)
        return True

    # --------------------------------------------------------------- sqlite
    def _allow_db(self, key: str, now: float) -> bool:
        assert self._conn is not None
        conn = self._conn
        expire_before = now - self._window
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM rate_events WHERE key = ? AND ts <= ?", (key, expire_before))
            count = conn.execute(
                "SELECT COUNT(*) FROM rate_events WHERE key = ? AND ts > ?", (key, expire_before)
            ).fetchone()[0]
            if count >= self._max:
                conn.execute("ROLLBACK")
                return False
            conn.execute("INSERT INTO rate_events(key, ts) VALUES (?, ?)", (key, now))
            conn.execute("COMMIT")
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise

        # Periodically drop globally expired rows so the table does not grow forever.
        self._sweep_counter += 1
        if self._sweep_counter % self._GLOBAL_SWEEP_EVERY == 0:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("DELETE FROM rate_events WHERE ts <= ?", (expire_before,))
        return True

    # ------------------------------------------------------------- decision
    def allow(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            if self._conn is not None:
                try:
                    return self._allow_db(key, now)
                except (sqlite3.Error, OSError):
                    logger.warning("rate limiter DB write failed; falling back to in-memory window", exc_info=True)
                    self._degrade()
            return self._allow_memory(key, now)


def _public(record: dict[str, Any]) -> dict[str, Any]:
    data = dict(record)
    data.pop("lookup_token_hash", None)
    data.pop("client_lookup_token", None)
    return data


def _mask_id(value: str) -> str:
    raw = str(value or "")
    if not raw:
        return ""
    if len(raw) <= 4:
        return "*" * len(raw)
    return f"{raw[:2]}{'*' * (len(raw) - 4)}{raw[-2:]}"


def _is_loopback_uri(uri: str) -> bool:
    parsed = urlparse(str(uri or ""))
    if parsed.scheme != "http":
        return False
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        return False
    return parsed.port is not None


# Server-side secret values that text/log attachment redaction should also
# cover (v0.24.0). Only non-empty values of length >= 6 are handed to the
# sanitizer so short tokens do not over-redact benign log text.
_KNOWN_SECRET_ENV: tuple[str, ...] = (
    "LAH_FEEDBACK_ADMIN_TOKEN",
    "LAH_FEEDBACK_STATE_SECRET",
    "LAH_FEEDBACK_LLM_API_KEY",
    "QQ_APP_KEY",
    "WX_APP_SECRET",
    "QQ_CLIENT_SECRET",
    "WECHAT_CLIENT_SECRET",
)


def _server_known_secrets() -> tuple[str, ...]:
    secrets: list[str] = []
    for name in _KNOWN_SECRET_ENV:
        value = str(os.environ.get(name, "") or "").strip()
        if len(value) >= 6 and value not in secrets:
            secrets.append(value)
    return tuple(secrets)


def _error_page(status: int, message: str) -> HTMLResponse:
    body = (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<title>Local AI Hub 账号绑定</title></head>"
        "<body style='font-family:sans-serif;padding:40px;line-height:1.7'>"
        "<h2>Local AI Hub</h2>"
        f"<p>{escape(message)}</p></body></html>"
    )
    return HTMLResponse(body, status_code=status)


def _client_ip(request: Request, trust_proxy: bool) -> str:
    """Resolve the client address for rate-limit keying.

    When ``trust_proxy`` is enabled, the first ``X-Forwarded-For`` hop is
    honored; otherwise the direct peer address wins. Behind an untrusted proxy
    the forwarded header must never be trusted (it is trivially spoofable).
    """

    if trust_proxy:
        forwarded = str(request.headers.get("x-forwarded-for", "") or "")
        first = forwarded.split(",")[0].strip() if forwarded else ""
        if first:
            return first
    return request.client.host if request.client else "unknown"


async def _read_body(request: Request, max_bytes: int) -> bytes:
    """Stream the request body without buffering the whole payload in memory.

    A present ``Content-Length`` larger than the ceiling aborts before reading
    anything; chunks are accumulated one at a time and the ceiling is enforced
    incrementally so an oversized streaming body never fills memory.
    """

    content_length = str(request.headers.get("content-length", "") or "")
    if content_length.isdigit() and int(content_length) > max_bytes:
        raise HTTPException(status_code=413, detail="请求内容过大，请精简后再提交")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(status_code=413, detail="请求内容过大，请精简后再提交")
        chunks.append(chunk)
    return b"".join(chunks)


async def _read_json(request: Request, max_bytes: int) -> dict[str, Any]:
    body = await _read_body(request, max_bytes)
    if not body:
        return {}
    try:
        parsed = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=422, detail="请求内容不是合法 JSON") from None
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=422, detail="请求内容格式不正确")
    return parsed


def _resolve_rate_limit_db_path(store: FeedbackStore, config: FeedbackServerConfig) -> str:
    """Pick the limiter SQLite path.

    Priority: explicit ``config.rate_limit_db_path`` → sibling of the feedback
    store database (``<stem>-rate-limit.db`` in the same directory) → empty
    string (process-memory limiter) when the store itself is ``:memory:``.
    Deriving from ``store.db_path`` keeps the limiter file beside the feedback
    database instead of polluting the process working directory.
    """
    if config.rate_limit_db_path:
        return config.rate_limit_db_path
    store_path = str(getattr(store, "db_path", "") or "")
    if not store_path or store_path == ":memory:":
        return ""
    store_file = Path(store_path)
    return str(store_file.with_name(f"{store_file.stem}-rate-limit.db"))


def create_feedback_app(
    store: FeedbackStore,
    config: FeedbackServerConfig,
    *,
    oauth_cfg: OAuthConfig | None = None,
    transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    app = FastAPI(title="local-ai-hub-feedback", version=APP_VERSION)
    limiter = _SlidingWindowLimiter(
        config.rate_limit_max,
        config.rate_limit_window_seconds,
        db_path=_resolve_rate_limit_db_path(store, config),
    )
    app.state.feedback_limiter = limiter
    # v0.25.0: query-side limiter for status polling, ticket reads, OAuth and
    # account routes. Same sliding-window implementation and persistence file as
    # the submit limiter; keys are namespaced with a ``query:`` prefix so the
    # two buckets never share a counter.
    query_limiter = _SlidingWindowLimiter(
        max(120, config.rate_limit_max * 12),
        config.rate_limit_window_seconds,
        db_path=_resolve_rate_limit_db_path(store, config),
    )
    app.state.feedback_query_limiter = query_limiter
    effective_oauth = oauth_cfg if oauth_cfg is not None else OAuthConfig.from_env()

    # ----------------------------------------------------- attachments store
    # v0.24.0: real attachment bytes are written under a dedicated directory.
    # Priority: explicit ``config.attachments_dir`` → sibling of the feedback
    # SQLite file → a temp directory when the store is in-memory. Directory
    # creation failures do not block app startup; a failing write at submit
    # time is reported as a 500 Chinese message.
    if config.attachments_dir:
        attachments_root = Path(config.attachments_dir)
    elif not store.db_path or store.db_path == ":memory:":
        attachments_root = Path(tempfile.gettempdir()) / "local-ai-hub-feedback-attachments"
    else:
        attachments_root = Path(store.db_path).parent / "feedback_attachments"
    try:
        attachments_root.mkdir(parents=True, exist_ok=True)
    except OSError:
        logger.warning("attachments directory unavailable: %s", attachments_root, exc_info=True)
    app.state.feedback_attachments_dir = str(attachments_root)

    # ------------------------------------------------------------- plumbing
    def _require_admin(request: Request) -> None:
        if not config.admin_token:
            raise HTTPException(
                status_code=503,
                detail="管理接口未启用：请设置环境变量 LAH_FEEDBACK_ADMIN_TOKEN",
            )
        token = request.headers.get("x-admin-token", "")
        if not hmac.compare_digest(token, config.admin_token):
            raise HTTPException(status_code=401, detail="管理员令牌无效")

    def _account_from_request(request: Request) -> dict[str, Any] | None:
        token = request.headers.get("x-account-token", "")
        if not token:
            return None
        return store.account_for_token(token)

    def _check_query_limit(request: Request) -> None:
        active_limiter = app.state.feedback_query_limiter
        ip = _client_ip(request, config.trust_proxy)
        if not active_limiter.allow(f"query:{ip}"):
            raise HTTPException(status_code=429, detail="请求过于频繁，请稍后再试")

    # ---------------------------------------------------------------- health
    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "local-ai-hub-feedback",
            "version": APP_VERSION,
        }

    # ------------------------------------------------------------- submit
    @app.post("/api/v1/feedback/submit")
    async def submit(request: Request) -> dict[str, Any]:
        client_key = _client_ip(request, config.trust_proxy)
        if not limiter.allow(client_key):
            raise HTTPException(status_code=429, detail="提交过于频繁，请稍后再试")
        # v0.24.0: the ceiling is widened for base64 attachment payloads; the
        # legacy tight cap still applies to plain-text submissions. The body is
        # streamed, so an oversized payload is rejected before it fills memory.
        body = await _read_body(request, config.max_attachment_body_bytes)
        try:
            payload = json.loads(body) if body else {}
        except ValueError:
            raise HTTPException(status_code=422, detail="反馈内容格式不正确") from None
        if not isinstance(payload, dict):
            raise HTTPException(status_code=422, detail="反馈内容格式不正确")

        raw_attachments = payload.get("attachments")
        has_real_attachment = isinstance(raw_attachments, list) and any(
            isinstance(item, dict) and item.get("content_b64") for item in raw_attachments
        )
        if not has_real_attachment and len(body) > config.max_body_bytes:
            raise HTTPException(status_code=413, detail="提交内容过大，请精简后再提交")

        raw_lookup = payload.get("lookup_token")
        if not isinstance(raw_lookup, str):
            raise HTTPException(status_code=422, detail="缺少或无效的查询令牌（lookup_token）")
        lookup_token = raw_lookup.strip()
        if len(lookup_token) < 16 or len(lookup_token) > 128 or any(ch.isspace() for ch in lookup_token):
            raise HTTPException(status_code=422, detail="缺少或无效的查询令牌（lookup_token）")
        client_id = sanitize_text(str(payload.get("client_id") or ""), max_len=64).strip()
        account = _account_from_request(request)
        account_id = str(account["id"]) if account is not None else ""

        try:
            normalized = normalize_submission(payload)
            prepared = prepare_record_attachments(normalized, extra_secrets=_server_known_secrets())
        except FeedbackValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        ticket = new_ticket_id()
        now = utc_now()
        prepared_attachments = list(prepared.get("attachments") or [])
        stored_attachments: list[dict[str, Any]] = []
        attachment_rows: list[dict[str, Any]] = []

        for idx, item in enumerate(prepared_attachments):
            if not isinstance(item, dict) or not item.get("content_b64"):
                # Legacy metadata-only item (v0.23.0 and earlier): keep as-is,
                # no file written, no normalized attachment row created.
                stored_attachments.append(dict(item))
                continue
            try:
                data = decode_content_b64(item["content_b64"])
            except FeedbackValidationError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

            sha256 = str(item.get("sha256") or "")
            raw_name = str(item.get("name") or "")
            safe_name = re.sub(r"[^A-Za-z0-9._-]", "", raw_name)[:80] or "file"
            filename = f"{idx:02d}_{sha256[:12]}_{safe_name}"
            ticket_dir = attachments_root / ticket
            try:
                ticket_dir.mkdir(parents=True, exist_ok=True)
                (ticket_dir / filename).write_bytes(data)
            except OSError:
                shutil.rmtree(ticket_dir, ignore_errors=True)
                raise HTTPException(status_code=500, detail="保存附件失败，请稍后重试") from None

            storage_path = f"feedback_attachments/{ticket}/{filename}"
            record_item = dict(item)
            record_item["storage_path"] = storage_path
            stored_attachments.append(strip_transport_fields([record_item])[0])
            attachment_rows.append(
                {
                    "idx": idx,
                    "name": str(item.get("name") or ""),
                    "size_bytes": int(item.get("size") or len(data)),
                    "mime": str(item.get("mime") or ""),
                    "sha256": sha256,
                    "storage_path": storage_path,
                    "kind": str(item.get("kind") or "file"),
                }
            )

        prepared_with_stored = dict(prepared)
        prepared_with_stored["attachments"] = stored_attachments
        record = store.add_feedback(
            {
                **prepared_with_stored,
                "ticket": ticket,
                "status": "pending",
                "created_at": now,
                "updated_at": now,
                "lookup_token_hash": hash_token(lookup_token),
                "client_lookup_token": "",
                "client_id": client_id,
                "account_id": account_id,
            }
        )
        if attachment_rows:
            try:
                store.add_attachment_rows(ticket, attachment_rows)
            except sqlite3.Error:
                # Keep the ticket even if the normalized row view cannot be
                # persisted; the summary is still inside the JSON column.
                logger.warning("attachment rows persist failed for %s", ticket, exc_info=True)
        return {
            "ticket": record["ticket"],
            "status": record["status"],
            "created_at": record["created_at"],
            "status_label": record["status_label"],
        }

    # ------------------------------------------------------- status polling
    @app.post("/api/v1/feedback/status")
    async def status_query(request: Request) -> dict[str, Any]:
        _check_query_limit(request)
        payload = await _read_json(request, config.max_body_bytes)
        tickets = payload.get("tickets")
        if not isinstance(tickets, list):
            raise HTTPException(status_code=422, detail="状态查询格式不正确")
        if len(tickets) > 50:
            raise HTTPException(status_code=422, detail="单次最多查询 50 条工单")
        items: list[dict[str, Any]] = []
        for entry in tickets:
            if not isinstance(entry, dict):
                continue
            ticket = str(entry.get("ticket") or "")
            lookup_token = str(entry.get("lookup_token") or "")
            record = store.get_feedback(ticket, include_events=True)
            if record is None:
                continue
            secret_hash = str(record.get("lookup_token_hash") or "")
            if not secret_hash or not hmac.compare_digest(secret_hash, hash_token(lookup_token)):
                continue
            items.append(
                {
                    "ticket": record["ticket"],
                    "status": record["status"],
                    "fix_version": str(record.get("fix_version") or ""),
                    "updated_at": record["updated_at"],
                    "events": record.get("events", []),
                }
            )
        return {"items": items}

    # ------------------------------------------------------------- account
    @app.get("/api/v1/feedback/account")
    def account(request: Request) -> dict[str, Any]:
        _check_query_limit(request)
        account = _account_from_request(request)
        if account is None:
            raise HTTPException(status_code=401, detail="账号令牌无效或已过期")
        return {
            "provider": account["provider"],
            "display_name": account["display_name"],
            "bound_at": account["created_at"],
        }

    @app.post("/api/v1/feedback/account/unbind")
    def unbind(request: Request) -> dict[str, Any]:
        _check_query_limit(request)
        account = _account_from_request(request)
        if account is None:
            raise HTTPException(status_code=401, detail="账号令牌无效或已过期")
        store.revoke_tokens(str(account["id"]))
        return {"bound": False}

    # --------------------------------------------------------------- OAuth
    @app.get("/api/v1/feedback/oauth/{provider}/start")
    def oauth_start(provider: str, request: Request, state: str = "", redirect_uri: str = "") -> RedirectResponse:
        _check_query_limit(request)
        provider_id = provider.strip().lower()
        if provider_id not in _PROVIDERS:
            raise HTTPException(status_code=400, detail="仅支持绑定 QQ 或微信")
        status = provider_status(effective_oauth)[provider_id]
        if not status["configured"]:
            missing = "、".join(status["missing"])
            raise HTTPException(
                status_code=503,
                detail=f"未配置 {status['label']} 登录：缺少环境变量 {missing}",
            )
        secret = config.state_secret or config.admin_token
        if not secret:
            raise HTTPException(
                status_code=503,
                detail="服务端未配置回环状态密钥：请设置 LAH_FEEDBACK_STATE_SECRET 或 LAH_FEEDBACK_ADMIN_TOKEN",
            )
        if not _is_loopback_uri(redirect_uri):
            raise HTTPException(
                status_code=400,
                detail="回调地址必须是本机回环地址（http://127.0.0.1:<端口>/... 或 http://localhost:<端口>/...）",
            )
        desktop_state = state.strip() or new_secret(16)
        signed = encode_oauth_state(secret, provider_id, desktop_state, redirect_uri)
        authorize_url = build_authorize_url(provider_id, effective_oauth, state=signed)
        return RedirectResponse(authorize_url, status_code=302)

    @app.get("/api/v1/feedback/oauth/{provider}/callback")
    def oauth_callback(provider: str, request: Request, code: str = "", state: str = "") -> Response:
        _check_query_limit(request)
        provider_id = provider.strip().lower()
        secret = config.state_secret or config.admin_token
        decoded = decode_oauth_state(secret, state) if secret else None
        if decoded is None or decoded["provider"] != provider_id:
            return _error_page(400, "回调校验失败（state 无效或已过期），请返回 Local AI Hub 重新绑定")
        redirect_uri = decoded["redirect_uri"]
        desktop_state = decoded["state"]
        if not _is_loopback_uri(redirect_uri):
            return _error_page(400, "回调地址不受信任，请重新发起绑定")
        if not str(code or "").strip():
            return _error_page(400, "授权未完成或缺少授权码，请重新发起绑定")

        client = httpx.Client(transport=transport, timeout=10.0, follow_redirects=False)
        try:
            identity = exchange_code(provider_id, effective_oauth, code, client=client)
        except OAuthError as exc:
            return _error_page(502, str(exc))
        finally:
            client.close()

        account = store.upsert_account(
            provider_id,
            identity["openid"],
            unionid=identity.get("unionid", ""),
            display_name=identity.get("display_name", ""),
            avatar=identity.get("avatar", ""),
        )
        binding_code = store.create_token("binding", str(account["id"]), _BINDING_TTL_SECONDS, state=desktop_state)
        separator = "&" if "?" in redirect_uri else "?"
        target = f"{redirect_uri}{separator}code={quote(binding_code, safe='')}&state={quote(desktop_state, safe='')}"
        return RedirectResponse(target, status_code=302)

    @app.post("/api/v1/feedback/oauth/exchange")
    async def oauth_exchange(request: Request) -> dict[str, Any]:
        _check_query_limit(request)
        payload = await _read_json(request, config.max_body_bytes)
        code = str(payload.get("code") or "").strip()
        desktop_state = str(payload.get("state") or "").strip()
        row = store.consume_token(code, "binding")
        if row is None or str(row.get("state") or "") != desktop_state:
            raise HTTPException(status_code=400, detail="绑定会话无效或已过期，请重新发起绑定")
        account = store.get_account(str(row["account_id"]))
        if account is None:
            raise HTTPException(status_code=400, detail="绑定会话无效，请重新发起绑定")
        session_token = store.create_token("session", str(account["id"]), _SESSION_TTL_SECONDS)
        return {
            "account_token": session_token,
            "provider": account["provider"],
            "display_name": account["display_name"],
            "bound_at": account["created_at"],
        }

    # ------------------------------------------------------- ticket query
    @app.get("/api/v1/feedback/{ticket}")
    def get_ticket(ticket: str, request: Request) -> dict[str, Any]:
        _check_query_limit(request)
        token = request.headers.get("x-lookup-token", "")
        record = store.get_feedback(ticket, include_events=True)
        secret_hash = str(record.get("lookup_token_hash") or "") if record is not None else ""
        # Unknown ticket and token mismatch return the same 404 so the route
        # never reveals whether a ticket id exists; an empty stored hash also
        # counts as invalid.
        if record is None or not secret_hash or not hmac.compare_digest(secret_hash, hash_token(token)):
            raise HTTPException(status_code=404, detail="未找到反馈工单或查询令牌无效")
        return _public(record)

    # ------------------------------------------------------------- admin
    @app.get("/admin/feedback")
    def admin_list(
        request: Request,
        status: str | None = None,
        query: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        _require_admin(request)
        records = store.list_feedback(status=status, query=query, limit=min(max(1, int(limit)), 500))
        return {
            "items": [_public(record) for record in records],
            "total": len(records),
            "counts": store.count_by_status(),
            "stats": store.stats(),
        }

    @app.get("/admin/feedback/accounts")
    def admin_accounts(request: Request) -> dict[str, Any]:
        _require_admin(request)
        items: list[dict[str, Any]] = []
        for account in store.list_accounts():
            items.append(
                {
                    "id": account["id"],
                    "provider": account["provider"],
                    "openid": _mask_id(str(account.get("openid") or "")),
                    "unionid": _mask_id(str(account.get("unionid") or "")),
                    "display_name": account["display_name"],
                    "created_at": account["created_at"],
                    "last_seen_at": account.get("last_seen_at", ""),
                }
            )
        return {"items": items}

    @app.get("/admin/feedback/report")
    def admin_report(request: Request, format: str = "markdown") -> dict[str, Any]:
        _require_admin(request)
        mode = str(format or "markdown").strip().lower()
        try:
            from .report import render_report_json, render_report_markdown
        except ImportError:
            raise HTTPException(status_code=503, detail="反馈报告模块尚未部署，请稍后再试") from None
        try:
            from .triage import run_triage
        except ImportError:
            raise HTTPException(status_code=503, detail="自动分拣模块尚未部署，请稍后再试") from None
        result = run_triage(store.all_records(), llm_config=None, transport=transport, now=utc_now())
        generated_at = str(result.get("generated_at") or "")
        if mode == "json":
            return {"format": "json", "report": render_report_json(result)}
        if mode != "markdown":
            raise HTTPException(status_code=422, detail="报告格式仅支持 markdown 或 json")
        return {
            "format": "markdown",
            "report": render_report_markdown(result, app_version=APP_VERSION, generated_at=generated_at),
        }

    @app.post("/admin/feedback/triage")
    async def admin_triage(request: Request) -> dict[str, Any]:
        _require_admin(request)
        payload = await _read_json(request, config.max_body_bytes)
        use_llm = coerce_bool(payload.get("use_llm", False))
        llm_config: dict[str, str] | None = None
        if use_llm:
            if not (config.llm_base_url and config.llm_model):
                raise HTTPException(
                    status_code=400,
                    detail="尚未配置分拣模型：请设置 LAH_FEEDBACK_LLM_BASE_URL / LAH_FEEDBACK_LLM_MODEL / "
                    "LAH_FEEDBACK_LLM_API_KEY",
                )
            llm_config = {
                "base_url": config.llm_base_url,
                "model": config.llm_model,
                "api_key": config.llm_api_key,
            }
        try:
            from .triage import run_triage
        except ImportError:
            raise HTTPException(status_code=503, detail="自动分拣模块尚未部署，请稍后再试") from None
        result = run_triage(store.all_records(), llm_config=llm_config, transport=transport, now=utc_now())
        for item in result.get("items") or []:
            ticket = str(item.get("ticket") or "")
            if not ticket:
                continue
            with contextlib.suppress(FeedbackError):
                store.set_triage(
                    ticket,
                    item,
                    priority=str(item.get("priority") or "P3"),
                    value_score=float(item.get("value_score") or 0.0),
                    module=str(item.get("module") or "general"),
                )
        return result

    @app.get("/admin/feedback/{ticket}")
    def admin_detail(ticket: str, request: Request) -> dict[str, Any]:
        _require_admin(request)
        record = store.get_feedback(ticket, include_events=True)
        if record is None:
            raise HTTPException(status_code=404, detail=f"未找到反馈工单：{ticket}")
        result = _public(record)
        result["attachment_files"] = store.list_attachments(ticket)
        return result

    @app.post("/admin/feedback/{ticket}/status")
    async def admin_set_status(ticket: str, request: Request) -> dict[str, Any]:
        _require_admin(request)
        payload = await _read_json(request, config.max_body_bytes)
        note = sanitize_text(str(payload.get("note") or ""), max_len=500)
        fix_version = sanitize_text(str(payload.get("fix_version") or ""), max_len=32)
        try:
            updated = store.set_status(
                ticket,
                str(payload.get("status") or ""),
                actor="maintainer",
                note=note,
                fix_version=fix_version,
            )
        except FeedbackValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except FeedbackError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return _public(updated)

    return app
