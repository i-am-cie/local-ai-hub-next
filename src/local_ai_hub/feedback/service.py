"""High-level feedback facade used by the desktop app, local API and CLI (v0.22.0).

Default mode is fully offline: tickets live in ``<data_dir>/feedback.db``.
Configuring ``backend="remote"`` + ``remote_url`` points submissions at a
self-hosted feedback service (``local_ai_hub.feedback.server``); failed remote
submissions are queued in ``feedback_outbox.json`` and retried later.

Secrets never live in the client: only an optional ``account_token`` (from the
QQ / WeChat OAuth binding flow) is kept in ``feedback_account.json``.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import os
import platform
import re
import secrets
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

import httpx

from ..config import APP_VERSION
from ..supabase_sync import SupabaseError, validate_supabase_url
from .attachments import decode_content_b64, prepare_record_attachments, strip_transport_fields
from .models import (
    FEEDBACK_TYPES,
    STATUSES,
    FeedbackError,
    FeedbackValidationError,
    coerce_bool,
    hash_token,
    new_secret,
    new_ticket_id,
    normalize_submission,
    status_label,
    type_label,
)
from .sanitize import collect_log_tail, sanitize_environment, sanitize_text
from .store import FeedbackStore
from .supabase_backend import SupabaseFeedbackClient, assert_public_key

__all__ = ["DEFAULT_FEEDBACK_CONFIG", "FeedbackService", "mask_secret"]

logger = logging.getLogger(__name__)

DEFAULT_FEEDBACK_CONFIG: dict[str, Any] = {
    "backend": "local",  # "local" | "remote" | "supabase"
    "remote_url": "",
    "supabase_url": "",
    "supabase_anon_key": "",
    "timeout_seconds": 8,
    "include_logs": True,
    "log_lines": 60,
    "allow_contact": False,
    "contact": "",
    "auto_sync": True,
}

DEFAULT_LLM_CONFIG: dict[str, Any] = {
    "enabled": False,
    "base_url": "",
    "model": "",
    "api_key": "",
}

_OAUTH_TIMEOUT_SECONDS = 180
_OAUTH_PROVIDERS = {"qq": "QQ", "wechat": "微信"}
_PROVIDER_LABELS = {"qq": "QQ", "wechat": "微信"}
_BACKENDS = {"local", "remote", "supabase"}
_SAFE_FILE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_file_name(name: str) -> str:
    raw = str(name or "").strip().replace("\\", "/")
    base = raw.rsplit("/", 1)[-1]
    suffix = ""
    if "." in base:
        stem, suffix = base.rsplit(".", 1)
        suffix = "." + _SAFE_FILE_RE.sub("", suffix)
    else:
        stem = base
    cleaned = _SAFE_FILE_RE.sub("_", stem).strip("._-") or "file"
    cleaned = cleaned[:80]
    if len(cleaned) + len(suffix) > 80:
        suffix = suffix[: max(0, 80 - len(cleaned))]
    return cleaned + suffix


def mask_secret(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if len(raw) <= 8:
        return "*" * len(raw)
    return f"{raw[:3]}{'*' * max(4, len(raw) - 6)}{raw[-3:]}"


def _network_disabled() -> bool:
    return os.environ.get("LAH_DISABLE_NETWORK", "").strip().lower() in {"1", "true", "yes", "on"}


def _atomic_write_json(path: Path, data: Any, *, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    if private:
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)


def _read_json(path: Path, default: Any) -> Any:
    try:
        if not path.is_file():
            return default
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, type(default)) else default
    except (OSError, ValueError):
        return default


class FeedbackService:
    """Offline-first feedback service with optional self-hosted backend."""

    def __init__(
        self,
        data_dir: str | Path,
        *,
        environment_provider: Callable[[], dict[str, Any]] | None = None,
        clock: Callable[[], datetime] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.RLock()
        self._transport = transport
        self._environment_provider = environment_provider
        self._config_path = self.data_dir / "feedback_config.json"
        self._outbox_path = self.data_dir / "feedback_outbox.json"
        self._account_path = self.data_dir / "feedback_account.json"
        self._llm_path = self.data_dir / "feedback_llm.json"
        self._triage_path = self.data_dir / "feedback_triage.json"
        self._feedback_attachments_dir = self.data_dir / "feedback_attachments"
        self._outbox_files_dir = self.data_dir / "feedback_outbox_files"
        self._store = FeedbackStore(self.data_dir / "feedback.db", clock=self._clock)
        self._oauth_sessions: dict[str, dict[str, Any]] = {}
        self._oauth_lock = threading.RLock()

    # ------------------------------------------------------------ plumbing
    def close(self) -> None:
        self._store.close()

    def _now(self) -> str:
        moment = self._clock()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _http(self, timeout: float | None = None) -> httpx.Client:
        cfg = self._config()
        seconds = float(timeout if timeout is not None else cfg.get("timeout_seconds") or 8)
        return httpx.Client(timeout=seconds, transport=self._transport, follow_redirects=False)

    def _known_secrets(self) -> tuple[str, ...]:
        names = (
            "LAH_FEEDBACK_ADMIN_TOKEN",
            "LAH_FEEDBACK_LLM_API_KEY",
            "SUPABASE_SERVICE_ROLE_KEY",
            "SUPABASE_ANON_KEY",
            "LAH_RELEASE_PRIVATE_KEY",
        )
        values = [os.environ.get(name, "") for name in names]
        account_token = self._account().get("account_token") or ""
        values.append(str(account_token))
        return tuple(value for value in values if isinstance(value, str) and len(value) >= 6)

    def _log_dir(self) -> Path:
        for candidate in (self.data_dir / "logs", self.data_dir):
            if (candidate / "app.log").is_file():
                return candidate
        return self.data_dir / "logs"

    # -------------------------------------------------------------- config
    def _config(self) -> dict[str, Any]:
        stored = _read_json(self._config_path, {})
        merged = dict(DEFAULT_FEEDBACK_CONFIG)
        for key in DEFAULT_FEEDBACK_CONFIG:
            if key in stored:
                merged[key] = stored[key]
        return merged

    def _ensure_client_id(self) -> str:
        with self._lock:
            stored = _read_json(self._config_path, {})
            client_id = str(stored.get("client_id") or "")
            if not client_id:
                client_id = uuid.uuid4().hex
                stored["client_id"] = client_id
                _atomic_write_json(self._config_path, stored)
            return client_id

    def _app_settings_files(self) -> list[Path]:
        files: list[Path] = [self.data_dir / "settings.json"]
        home = Path.home()
        files.append(home / ".local-ai-hub" / "settings.json")
        local_appdata = os.environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        files.append(Path(local_appdata) / "LocalAIHub" / "data" / "settings.json")
        return files

    def _supabase_settings(self) -> dict[str, str]:
        """Resolve Supabase URL + public key without ever exposing the secret key.

        Precedence: feedback_config.json → environment variables → existing app
        settings files (same ``supabase`` object the catalog sync reads).
        """

        cfg = self._config()
        url = str(cfg.get("supabase_url") or "").strip().rstrip("/")
        key = str(cfg.get("supabase_anon_key") or "").strip()
        if not url:
            url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
        if not key:
            key = (os.environ.get("SUPABASE_ANON_KEY") or os.environ.get("SUPABASE_PUBLISHABLE_KEY") or "").strip()
        if not (url and key):
            for path in self._app_settings_files():
                data = _read_json(path, {})
                if isinstance(data, dict) and isinstance(data.get("supabase"), dict):
                    sup = data["supabase"]
                    if not url and str(sup.get("url") or "").strip():
                        url = str(sup["url"]).strip().rstrip("/")
                    if not key and str(sup.get("anon_key") or "").strip():
                        key = str(sup["anon_key"]).strip()
                if url and key:
                    break
        return {"url": url, "anon_key": key}

    def public_config(self) -> dict[str, Any]:
        cfg = self._config()
        remote_url = str(cfg.get("remote_url") or "")
        sup = self._supabase_settings()
        sup_configured = bool(sup["url"] and sup["anon_key"])
        return {
            "backend": str(cfg.get("backend") or "local"),
            "remote_url": remote_url,
            "timeout_seconds": int(cfg.get("timeout_seconds") or 8),
            "include_logs": bool(cfg.get("include_logs", True)),
            "log_lines": int(cfg.get("log_lines") or 60),
            "allow_contact": bool(cfg.get("allow_contact", False)),
            "contact": str(cfg.get("contact") or ""),
            "auto_sync": bool(cfg.get("auto_sync", True)),
            "remote_configured": bool(remote_url),
            "supabase_url": sup["url"],
            "supabase_anon_key_masked": mask_secret(sup["anon_key"]),
            "supabase_configured": sup_configured,
            "supabase_key_present": bool(sup["anon_key"]),
        }

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise FeedbackValidationError("反馈服务设置格式不正确")
        allowed = set(DEFAULT_FEEDBACK_CONFIG) | {"client_id", "clear_supabase_key"}
        unknown = [key for key in patch if key not in allowed]
        if unknown:
            raise FeedbackValidationError(f"不支持的反馈设置项：{', '.join(map(str, unknown))}")
        with self._lock:
            stored = _read_json(self._config_path, {})
            updated = dict(stored)
            for key in DEFAULT_FEEDBACK_CONFIG:
                updated.setdefault(key, DEFAULT_FEEDBACK_CONFIG[key])
            if "backend" in patch:
                backend = str(patch["backend"] or "").strip().lower()
                if backend not in _BACKENDS:
                    raise FeedbackValidationError(
                        "后端类型只能是 local（本机数据库）、remote（自建服务）或 supabase（Supabase 云端）"
                    )
                updated["backend"] = backend
            if "remote_url" in patch:
                raw_url = str(patch["remote_url"] or "").strip().rstrip("/")
                if raw_url:
                    parsed = urlparse(raw_url)
                    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                        raise FeedbackValidationError("反馈服务地址需要是 http:// 或 https:// 开头的完整地址")
                    if "@" in parsed.netloc:
                        raise FeedbackValidationError("反馈服务地址不能内嵌账号密码")
                    if parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
                        raise FeedbackValidationError("非本机反馈服务必须使用 https://")
                updated["remote_url"] = raw_url
            if "supabase_url" in patch:
                raw_supa = str(patch["supabase_url"] or "").strip().rstrip("/")
                if raw_supa:
                    try:
                        validate_supabase_url(raw_supa)
                    except SupabaseError as exc:
                        detail = sanitize_text(str(exc), max_len=160)
                        raise FeedbackValidationError(f"Supabase 地址无效：{detail}") from exc
                updated["supabase_url"] = raw_supa
            if "clear_supabase_key" in patch and coerce_bool(patch["clear_supabase_key"]):
                updated["supabase_anon_key"] = ""
            elif "supabase_anon_key" in patch:
                raw_key = str(patch["supabase_anon_key"] or "").strip()
                if raw_key:
                    assert_public_key(raw_key)
                    updated["supabase_anon_key"] = raw_key
                # 空字符串表示保留现有 key；如需清除请使用 clear_supabase_key。
            if "timeout_seconds" in patch:
                try:
                    timeout = int(patch["timeout_seconds"])
                except (TypeError, ValueError) as exc:
                    raise FeedbackValidationError("超时时间需要是整数秒") from exc
                if not 2 <= timeout <= 30:
                    raise FeedbackValidationError("超时时间需在 2–30 秒之间")
                updated["timeout_seconds"] = timeout
            if "log_lines" in patch:
                try:
                    lines = int(patch["log_lines"])
                except (TypeError, ValueError) as exc:
                    raise FeedbackValidationError("日志行数需要是整数") from exc
                if not 10 <= lines <= 200:
                    raise FeedbackValidationError("附带日志行数需在 10–200 行之间")
                updated["log_lines"] = lines
            for flag in ("include_logs", "allow_contact", "auto_sync"):
                if flag in patch:
                    updated[flag] = coerce_bool(patch[flag])
            if "contact" in patch:
                updated["contact"] = sanitize_text(patch["contact"], max_len=120).strip()
            if updated.get("backend") == "remote" and not str(updated.get("remote_url") or ""):
                raise FeedbackValidationError("已选择自建反馈服务，请先填写服务地址（http:// 或 https://）")
            if updated.get("backend") == "local":
                updated["remote_url"] = str(updated.get("remote_url") or "")
            _atomic_write_json(self._config_path, updated)
        return self.public_config()

    # --------------------------------------------------------- environment
    def environment_snapshot(self) -> dict[str, Any]:
        base: dict[str, Any] = {
            "app_version": APP_VERSION,
            "os": f"{platform.system()} {platform.release()}".strip(),
            "arch": platform.machine(),
            "python": platform.python_version(),
        }
        provider = self._environment_provider
        if provider is not None:
            try:
                extra = provider()
            except Exception:  # noqa: BLE001 - environment summary must never break submission
                logger.debug("feedback environment provider failed", exc_info=True)
                extra = {}
            if isinstance(extra, dict):
                for key, value in extra.items():
                    if value not in (None, ""):
                        base[key] = value
        return sanitize_environment(base)

    def _prepare_record(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise FeedbackValidationError("反馈内容格式不正确")
        cfg = self._config()
        base = dict(payload)
        source = str(base.get("source") or "desktop")
        if not base.get("environment"):
            base["environment"] = self.environment_snapshot()
        if not base.get("app_version"):
            base["app_version"] = APP_VERSION
        wants_logs = coerce_bool(base.get("include_logs", cfg.get("include_logs", True)))
        if "log_excerpt" not in base and wants_logs:
            base["log_excerpt"] = collect_log_tail(
                self._log_dir(),
                max_lines=int(cfg.get("log_lines") or 60),
                extra_secrets=self._known_secrets(),
            )
        record = normalize_submission(
            base,
            default_source=source,
            extra_secrets=self._known_secrets(),
        )
        return prepare_record_attachments(record, extra_secrets=self._known_secrets())

    def preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Build exactly what would be sent, without storing anything."""

        record = self._prepare_record(payload)
        cfg = self.public_config()
        backend = cfg["backend"]
        warnings: list[str] = []

        if backend == "supabase":
            offline = _network_disabled() or not cfg["supabase_configured"]
            if cfg["supabase_configured"]:
                will_send = f"Supabase 云端反馈（{cfg['supabase_url']}）"
            else:
                will_send = "Supabase 云端反馈（未配置地址与公开 anon/publishable key）"
            if not cfg["supabase_configured"]:
                warnings.append("尚未配置 Supabase 地址或公开 key，提交时会暂存本机，联网并配置后自动重试")
        else:
            offline = backend == "remote" and (_network_disabled() or not cfg["remote_url"])
            will_send = "本机数据库" if backend == "local" else (cfg["remote_url"] or "自建反馈服务")
            if backend == "remote" and not cfg["remote_url"]:
                warnings.append("已选择自建服务但未填写地址，提交时会按本机数据库处理")

        attachments = record.get("attachments") or []
        if any(item.get("has_content") or item.get("content_b64") for item in attachments):
            warnings.append(
                "附件内容不会全部自动脱敏（文本日志会自动脱敏，图片会尝试去除 EXIF/GPS 元数据），"
                "请确认不含密码、密钥、隐私信息"
            )
        if any(str(item.get("metadata") or "") == "unverified" and item.get("kind") == "image" for item in attachments):
            warnings.append("部分图片未能自动去除 EXIF/GPS 元数据，请自行确认不含隐私信息")

        if not record.get("log_excerpt"):
            warnings.append("本次未附带日志（可在提交前勾选“附带脱敏日志”）")
        return {
            "payload": record,
            "backend": backend,
            "will_send_to": will_send,
            "offline_preview": bool(offline),
            "warnings": warnings,
        }

    # ------------------------------------------------------------- outbox
    def _read_outbox(self) -> list[dict[str, Any]]:
        return _read_json(self._outbox_path, [])

    def _write_outbox(self, items: list[dict[str, Any]]) -> None:
        _atomic_write_json(self._outbox_path, items, private=True)

    def _persist_outbox_attachments(self, outbox_id: str, attachments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Write content-bearing attachments to disk; strip Base64 from the JSON record."""

        outbox_dir = self._outbox_files_dir / outbox_id
        outbox_dir.mkdir(parents=True, exist_ok=True)
        cleaned: list[dict[str, Any]] = []
        for idx, item in enumerate(attachments):
            if not isinstance(item, dict):
                continue
            entry = {key: value for key, value in item.items() if key not in ("content_b64", "outbox_path")}
            content_b64 = item.get("content_b64")
            if isinstance(content_b64, str) and content_b64:
                data = decode_content_b64(content_b64)
                sha = str(item.get("sha256") or "")[:12]
                suffix = Path(str(item.get("name") or "file")).suffix.lower()
                filename = f"{idx:02d}_{sha}{suffix}" if sha else f"{idx:02d}{suffix}"
                (outbox_dir / filename).write_bytes(data)
                entry["outbox_path"] = filename
            elif item.get("outbox_path"):
                entry["outbox_path"] = str(item["outbox_path"])
            cleaned.append(entry)
        return cleaned

    def _enqueue_outbox(
        self,
        prepared: dict[str, Any],
        lookup_token: str,
        *,
        ticket: str | None = None,
        backend: str = "remote",
    ) -> str:
        with self._lock:
            items = self._read_outbox()
            outbox_id = "out_" + secrets.token_hex(6)
            attachments = self._persist_outbox_attachments(outbox_id, list(prepared.get("attachments") or []))
            payload = dict(prepared)
            payload["attachments"] = attachments
            items.append(
                {
                    "outbox_id": outbox_id,
                    "created_at": self._now(),
                    "payload": payload,
                    "lookup_token": lookup_token,
                    "client_id": self._ensure_client_id(),
                    "backend": backend,
                    "ticket": ticket or "",
                }
            )
            self._write_outbox(items)
            return outbox_id

    # ------------------------------------------------------------- submit
    def _remote_submit(self, prepared: dict[str, Any], lookup_token: str) -> dict[str, Any]:
        cfg = self._config()
        remote = str(cfg.get("remote_url") or "").rstrip("/")
        if not remote:
            raise FeedbackError("未配置自建反馈服务地址")
        body = {
            **prepared,
            "lookup_token": lookup_token,
            "client_id": self._ensure_client_id(),
        }
        account_token = self._account().get("account_token") or ""
        headers = {"X-Account-Token": str(account_token)} if account_token else {}
        try:
            with self._http() as client:
                response = client.post(f"{remote}/api/v1/feedback/submit", json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise FeedbackError(f"无法连接反馈服务：{_friendly_net_error(exc)}") from exc
        if response.status_code not in (200, 201):
            detail = _response_detail(response)
            raise FeedbackError(f"反馈服务返回错误（HTTP {response.status_code}）：{detail}")
        try:
            data = response.json()
        except ValueError as exc:
            raise FeedbackError("反馈服务返回了无法解析的内容") from exc
        ticket = str(data.get("ticket") or "")
        if not ticket:
            raise FeedbackError("反馈服务未返回工单号")
        created_at = str(data.get("created_at") or self._now())
        status = str(data.get("status") or "pending")
        mirror_prepared = {
            **prepared,
            "attachments": strip_transport_fields(prepared.get("attachments")),
        }
        self._store.add_feedback(
            {
                **mirror_prepared,
                "ticket": ticket,
                "status": status,
                "created_at": created_at,
                "updated_at": created_at,
                "client_lookup_token": lookup_token,
                "client_id": self._ensure_client_id(),
                "lookup_token_hash": "",
            }
        )
        return {
            "ticket": ticket,
            "status": status,
            "status_label": status_label(status),
            "mode": "remote",
            "queued": False,
            "created_at": created_at,
        }

    def _persist_local_attachments(self, ticket: str, attachments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        ticket_dir = self._feedback_attachments_dir / ticket
        ticket_dir.mkdir(parents=True, exist_ok=True)
        cleaned: list[dict[str, Any]] = []
        for idx, item in enumerate(attachments):
            if not isinstance(item, dict):
                continue
            entry = {key: value for key, value in item.items() if key not in ("content_b64", "outbox_path")}
            content_b64 = item.get("content_b64")
            if isinstance(content_b64, str) and content_b64:
                data = decode_content_b64(content_b64)
                sha = str(item.get("sha256") or "")[:12]
                filename = f"{idx:02d}_{sha}_{_safe_file_name(str(item.get('name') or 'file'))}"
                try:
                    (ticket_dir / filename).write_bytes(data)
                except OSError as exc:
                    shutil.rmtree(ticket_dir, ignore_errors=True)
                    raise FeedbackError(f"本地附件保存失败：{sanitize_text(str(exc), max_len=160)}") from exc
                entry["storage_path"] = f"feedback_attachments/{ticket}/{filename}"
            cleaned.append(entry)
        return cleaned

    def _local_submit(self, prepared: dict[str, Any]) -> dict[str, Any]:
        now = self._now()
        ticket = new_ticket_id(self._clock())
        lookup_token = "lk_" + new_secret(24)
        attachments = self._persist_local_attachments(ticket, list(prepared.get("attachments") or []))
        saved = self._store.add_feedback(
            {
                **prepared,
                "attachments": attachments,
                "ticket": ticket,
                "status": "pending",
                "created_at": now,
                "updated_at": now,
                "lookup_token_hash": hash_token(lookup_token),
                "client_id": self._ensure_client_id(),
            }
        )
        return {
            "ticket": saved["ticket"],
            "status": saved["status"],
            "status_label": saved["status_label"],
            "mode": "local",
            "queued": False,
            "created_at": saved["created_at"],
        }

    def _supabase_client(self) -> SupabaseFeedbackClient:
        sup = self._supabase_settings()
        cfg = self._config()
        return SupabaseFeedbackClient(
            sup["url"],
            sup["anon_key"],
            timeout=float(cfg.get("timeout_seconds") or 8),
            transport=self._transport,
        )

    def _supabase_submit(
        self,
        prepared: dict[str, Any],
        lookup_token: str,
        token_hash: str,
        *,
        ticket: str | None = None,
    ) -> dict[str, Any]:
        ticket = ticket or new_ticket_id(self._clock())
        client = self._supabase_client()
        try:
            uploaded: list[dict[str, Any]] = []
            upload_plan: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
            for idx, item in enumerate(prepared.get("attachments") or []):
                if not isinstance(item, dict):
                    continue
                entry = {key: value for key, value in item.items() if key not in ("content_b64", "outbox_path")}
                uploaded.append(entry)
                upload_plan.append((idx, entry, item))
            # v0.25.0 hardening migration binds Storage objects and
            # feedback_attachments rows to an existing ticket (created within
            # 24h), so the ticket row must be inserted BEFORE uploading. The
            # insert is idempotent (409 = retry of the same ticket), keeping
            # outbox retries safe.
            feedback_row = {
                "ticket": ticket,
                "lookup_token_hash": token_hash,
                "type": prepared.get("type"),
                "title": prepared.get("title"),
                "description": prepared.get("description"),
                "repro_steps": prepared.get("repro_steps"),
                "expected": prepared.get("expected"),
                "actual": prepared.get("actual"),
                "contact": prepared.get("contact"),
                "allow_contact": prepared.get("allow_contact"),
                "source": prepared.get("source"),
                "app_version": prepared.get("app_version"),
                "os": prepared.get("os"),
                "arch": prepared.get("arch"),
                "environment": prepared.get("environment"),
                "log_excerpt": prepared.get("log_excerpt"),
                "attachments": uploaded,
                "client_id": self._ensure_client_id(),
            }
            client.insert_feedback(feedback_row)

            for idx, entry, item in upload_plan:
                content_b64 = item.get("content_b64")
                if isinstance(content_b64, str) and content_b64:
                    data = decode_content_b64(content_b64)
                    entry["storage_path"] = client.upload_attachment(
                        ticket,
                        idx,
                        str(item.get("name") or "file"),
                        data,
                        str(item.get("mime") or ""),
                        str(item.get("sha256") or ""),
                    )

            attachment_rows: list[dict[str, Any]] = []
            for idx, entry in enumerate(uploaded):
                if not entry.get("storage_path"):
                    continue
                attachment_rows.append(
                    {
                        "ticket": ticket,
                        "idx": idx,
                        "name": entry.get("name"),
                        "size_bytes": entry.get("size", 0),
                        "mime": entry.get("mime", ""),
                        "sha256": entry.get("sha256", ""),
                        "storage_path": entry["storage_path"],
                        "kind": entry.get("kind", "file"),
                    }
                )
            client.insert_attachments(attachment_rows)
        finally:
            client.close()

        now = self._now()
        self._store.add_feedback(
            {
                **prepared,
                "attachments": uploaded,
                "ticket": ticket,
                "status": "pending",
                "created_at": now,
                "updated_at": now,
                "lookup_token_hash": "",
                "client_lookup_token": lookup_token,
                "client_id": self._ensure_client_id(),
                "account_id": "",
            }
        )
        return {
            "ticket": ticket,
            "status": "pending",
            "status_label": status_label("pending"),
            "mode": "supabase",
            "queued": False,
            "created_at": now,
        }

    def _supabase_submit_flow(self, prepared: dict[str, Any]) -> dict[str, Any]:
        sup = self._supabase_settings()
        lookup_token = "lk_" + new_secret(24)
        token_hash = hash_token(lookup_token)
        # Generate the ticket up front so offline/outbox retries reuse the same
        # id, storage object paths and primary key (idempotent upload/insert).
        ticket = new_ticket_id(self._clock())
        configured = bool(sup["url"] and sup["anon_key"])
        if not configured or _network_disabled():
            reason = (
                "当前处于离线模式，已暂存本机，联网后可重试发送"
                if _network_disabled()
                else "尚未配置 Supabase 地址或公开 anon/publishable key，已暂存本机"
            )
            outbox_id = self._enqueue_outbox(prepared, lookup_token, backend="supabase", ticket=ticket)
            return {
                "ticket": None,
                "status": "queued",
                "status_label": "待发送（已暂存本机）",
                "mode": "supabase",
                "queued": True,
                "outbox_id": outbox_id,
                "created_at": self._now(),
                "error": reason,
            }
        try:
            return self._supabase_submit(prepared, lookup_token, token_hash, ticket=ticket)
        except FeedbackError as exc:
            outbox_id = self._enqueue_outbox(prepared, lookup_token, backend="supabase", ticket=ticket)
            return {
                "ticket": None,
                "status": "queued",
                "status_label": "待发送（已暂存本机）",
                "mode": "supabase",
                "queued": True,
                "outbox_id": outbox_id,
                "created_at": self._now(),
                "error": str(exc),
            }

    def submit(self, payload: dict[str, Any]) -> dict[str, Any]:
        prepared = self._prepare_record(payload)
        cfg = self.public_config()
        backend = cfg["backend"]

        if backend == "supabase":
            return self._supabase_submit_flow(prepared)

        use_remote = backend == "remote" and bool(cfg["remote_url"])
        if use_remote and not _network_disabled():
            lookup_token = "lk_" + new_secret(24)
            try:
                return self._remote_submit(prepared, lookup_token)
            except FeedbackError as exc:
                outbox_id = self._enqueue_outbox(prepared, lookup_token, backend="remote")
                return {
                    "ticket": None,
                    "status": "queued",
                    "status_label": "待发送（已暂存本机）",
                    "mode": "remote",
                    "queued": True,
                    "outbox_id": outbox_id,
                    "created_at": self._now(),
                    "error": str(exc),
                }
        if use_remote and _network_disabled():
            lookup_token = "lk_" + new_secret(24)
            outbox_id = self._enqueue_outbox(prepared, lookup_token, backend="remote")
            return {
                "ticket": None,
                "status": "queued",
                "status_label": "待发送（已暂存本机）",
                "mode": "remote",
                "queued": True,
                "outbox_id": outbox_id,
                "created_at": self._now(),
                "error": "当前处于离线模式，已暂存本机，联网后可重试发送",
            }
        return self._local_submit(prepared)

    def _clean_outbox_dir(self, outbox_id: str | None) -> None:
        if not outbox_id:
            return
        shutil.rmtree(self._outbox_files_dir / str(outbox_id), ignore_errors=True)

    def _rebuild_outbox_payload(self, item: dict[str, Any]) -> dict[str, Any]:
        outbox_id = str(item.get("outbox_id") or "")
        payload = dict(item.get("payload") or {})
        rebuilt: list[dict[str, Any]] = []
        for entry in list(payload.get("attachments") or []):
            if not isinstance(entry, dict):
                continue
            entry = dict(entry)
            outbox_path = entry.pop("outbox_path", None)
            entry.pop("content_b64", None)
            if outbox_path:
                data = (self._outbox_files_dir / outbox_id / str(outbox_path)).read_bytes()
                expected_sha = str(entry.get("sha256") or "")
                if expected_sha and hashlib.sha256(data).hexdigest() != expected_sha:
                    raise FeedbackError(f"附件「{entry.get('name')}」哈希校验失败，已保留待重试")
                entry["content_b64"] = base64.b64encode(data).decode("ascii")
            rebuilt.append(entry)
        payload["attachments"] = rebuilt
        return payload

    def flush_outbox(self) -> dict[str, Any]:
        with self._lock:
            items = self._read_outbox()
        if not items:
            return {"sent": 0, "remaining": 0, "errors": []}
        sent = 0
        errors: list[str] = []
        remaining: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            payload = item.get("payload")
            if not isinstance(payload, dict):
                self._clean_outbox_dir(item.get("outbox_id"))
                continue
            try:
                rebuilt = self._rebuild_outbox_payload(item)
                backend = str(item.get("backend") or "remote")
                lookup_token = str(item.get("lookup_token") or "")
                if backend == "supabase":
                    item_ticket = str(item.get("ticket") or "") or new_ticket_id(self._clock())
                    # Persist the ticket even if this attempt fails so the next
                    # retry reuses the same id and storage object paths.
                    item["ticket"] = item_ticket
                    self._supabase_submit(
                        rebuilt,
                        lookup_token,
                        hash_token(lookup_token),
                        ticket=item_ticket,
                    )
                else:
                    self._remote_submit(rebuilt, lookup_token)
                sent += 1
                self._clean_outbox_dir(item.get("outbox_id"))
            except FeedbackError as exc:
                remaining.append(item)
                errors.append(str(exc))
            except (OSError, ValueError, KeyError) as exc:
                remaining.append(item)
                errors.append(f"附件读取失败：{sanitize_text(str(exc), max_len=160)}")
        with self._lock:
            self._write_outbox(remaining)
        return {"sent": sent, "remaining": len(remaining), "errors": errors}

    # ---------------------------------------------------------- ticket views
    def _public_ticket(self, record: dict[str, Any]) -> dict[str, Any]:
        data = dict(record)
        data.pop("lookup_token_hash", None)
        data.pop("client_lookup_token", None)
        data["type_label"] = type_label(str(data.get("type") or ""))
        data["status_label"] = status_label(str(data.get("status") or ""))
        return data

    def list_tickets(
        self,
        *,
        status: str | None = None,
        query: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        records = self._store.list_feedback(status=status or None, query=query or None, limit=limit)
        items = [self._public_ticket(record) for record in records]
        outbox = self._read_outbox()
        outbox_summary = [
            {
                "outbox_id": str(item.get("outbox_id") or ""),
                "title": str(((item.get("payload") or {}).get("title")) or "（未命名反馈）"),
                "type": str(((item.get("payload") or {}).get("type")) or "bug"),
                "type_label": type_label(str(((item.get("payload") or {}).get("type")) or "bug")),
                "created_at": str(item.get("created_at") or ""),
            }
            for item in outbox
            if isinstance(item, dict)
        ]
        cfg = self.public_config()
        return {
            "items": items,
            "total": len(items),
            "counts": self._store.count_by_status(),
            "outbox": outbox_summary,
            "outbox_count": len(outbox_summary),
            "backend": cfg["backend"],
            "account": self.account_status(),
            "status_options": [{"id": key, "label": label_text} for key, label_text in STATUSES],
            "type_options": [{"id": key, "label": label_text} for key, label_text in FEEDBACK_TYPES],
        }

    def get_ticket(self, ticket: str) -> dict[str, Any]:
        record = self._store.get_feedback(ticket, include_events=True)
        if record is None:
            raise FeedbackError(f"未找到反馈工单：{ticket}")
        return self._public_ticket(record)

    def set_status(
        self,
        ticket: str,
        status: str,
        *,
        note: str = "",
        fix_version: str = "",
        actor: str = "maintainer",
    ) -> dict[str, Any]:
        safe_note = sanitize_text(note, max_len=500)
        safe_version = sanitize_text(fix_version, max_len=32)
        updated = self._store.set_status(ticket, status, actor=actor, note=safe_note, fix_version=safe_version)
        return self._public_ticket(updated)

    def sync(self) -> dict[str, Any]:
        flushed = self.flush_outbox()
        refreshed = 0
        errors = list(flushed.get("errors") or [])
        cfg = self.public_config()
        if cfg["backend"] == "remote" and cfg["remote_url"] and not _network_disabled():
            try:
                refreshed = self._refresh_remote_statuses(cfg["remote_url"])
            except FeedbackError as exc:
                errors.append(str(exc))
        if cfg["backend"] == "supabase" and cfg["supabase_configured"] and not _network_disabled():
            try:
                refreshed = self._refresh_supabase_statuses()
            except FeedbackError as exc:
                errors.append(str(exc))
        return {"flushed": flushed, "refreshed": refreshed, "errors": errors}

    def _refresh_supabase_statuses(self) -> int:
        records = [r for r in self._store.list_feedback(limit=200) if r.get("client_lookup_token")]
        if not records:
            return 0
        client = self._supabase_client()
        updated = 0
        try:
            for record in records[:50]:
                token = str(record.get("client_lookup_token") or "")
                try:
                    status_row = client.fetch_status(str(record["ticket"]), hash_token(token))
                except FeedbackError:
                    continue
                if not isinstance(status_row, dict) or not status_row.get("ticket"):
                    continue
                if self._store.update_local_mirror(
                    str(record["ticket"]),
                    status=str(status_row.get("status") or "pending"),
                    fix_version=str(status_row.get("fix_version") or ""),
                    updated_at=str(status_row.get("updated_at") or ""),
                ):
                    updated += 1
        finally:
            client.close()
        return updated

    def _refresh_remote_statuses(self, remote_url: str) -> int:
        records = [r for r in self._store.list_feedback(limit=200) if r.get("client_lookup_token")]
        if not records:
            return 0
        batch = [{"ticket": r["ticket"], "lookup_token": r["client_lookup_token"]} for r in records[:50]]
        try:
            with self._http() as client:
                response = client.post(f"{remote_url.rstrip('/')}/api/v1/feedback/status", json={"tickets": batch})
        except httpx.HTTPError as exc:
            raise FeedbackError(f"刷新反馈进度失败：{_friendly_net_error(exc)}") from exc
        if response.status_code != 200:
            raise FeedbackError(f"刷新反馈进度失败（HTTP {response.status_code}）")
        try:
            data = response.json()
        except ValueError as exc:
            raise FeedbackError("反馈服务返回了无法解析的内容") from exc
        updated = 0
        for item in data.get("items") or []:
            if not isinstance(item, dict) or not item.get("ticket"):
                continue
            if self._store.update_local_mirror(
                str(item["ticket"]),
                status=str(item.get("status") or "pending"),
                fix_version=str(item.get("fix_version") or ""),
                updated_at=str(item.get("updated_at") or ""),
            ):
                updated += 1
        return updated

    # ------------------------------------------------------------- account
    def _account(self) -> dict[str, Any]:
        data = _read_json(self._account_path, {})
        return data if isinstance(data, dict) else {}

    def account_status(self) -> dict[str, Any]:
        data = self._account()
        token = str(data.get("account_token") or "")
        provider = str(data.get("provider") or "")
        bound = bool(token and provider in _PROVIDER_LABELS)
        return {
            "bound": bound,
            "provider": provider if bound else "",
            "provider_label": _PROVIDER_LABELS.get(provider, "") if bound else "",
            "display_name": str(data.get("display_name") or "") if bound else "",
            "bound_at": str(data.get("bound_at") or "") if bound else "",
            "masked_token": mask_secret(token) if bound else "",
        }

    def unbind_account(self) -> dict[str, Any]:
        with contextlib.suppress(OSError):
            if self._account_path.exists():
                self._account_path.unlink()
        return self.account_status()

    def oauth_start(self, provider: str) -> dict[str, Any]:
        provider_id = str(provider or "").strip().lower()
        if provider_id not in _OAUTH_PROVIDERS:
            raise FeedbackError("仅支持绑定 QQ 或微信")
        cfg = self.public_config()
        remote = str(cfg.get("remote_url") or "").rstrip("/")
        if cfg["backend"] != "remote" or not remote:
            raise FeedbackError(
                "尚未配置自建反馈服务，暂时无法绑定 QQ / 微信。\n"
                "请先在「反馈服务设置」里把后端切换为「自建服务」并填写服务地址"
                "（或运行 local-ai-hub feedback config --backend remote --remote-url https://你的服务地址）。\n"
                "不绑定也可以匿名提交反馈。"
            )
        state = new_secret(16)
        session: dict[str, Any] = {
            "provider": provider_id,
            "state": state,
            "status": "waiting",
            "message": "请在浏览器中完成授权，完成后会自动返回本软件…",
            "account": None,
            "code": "",
            "event": threading.Event(),
            "created_at": time.time(),
            "server": None,
            "redirect_uri": "",
        }
        server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_callback_handler(session))
        server.daemon_threads = True
        threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.1},
            daemon=True,
            name="feedback-oauth-http",
        ).start()
        port = int(server.server_address[1])
        session["server"] = server
        session["redirect_uri"] = f"http://127.0.0.1:{port}/feedback/oauth/callback"
        with self._oauth_lock:
            self._oauth_sessions[state] = session
        threading.Thread(target=self._oauth_loop, args=(session,), daemon=True, name="feedback-oauth").start()
        auth_url = (
            f"{remote}/api/v1/feedback/oauth/{provider_id}/start"
            f"?state={quote(state)}&redirect_uri={quote(session['redirect_uri'], safe='')}"
        )
        return {
            "provider": provider_id,
            "provider_label": _PROVIDER_LABELS[provider_id],
            "state": state,
            "auth_url": auth_url,
            "redirect_uri": session["redirect_uri"],
            "timeout_seconds": _OAUTH_TIMEOUT_SECONDS,
        }

    def _make_callback_handler(self, session: dict[str, Any]) -> type[BaseHTTPRequestHandler]:
        service = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
                return

            def do_GET(self) -> None:  # noqa: N802 - stdlib naming
                parsed = urlparse(self.path)
                if parsed.path != "/feedback/oauth/callback":
                    self._reply(404, "未找到页面")
                    return
                query = parse_qs(parsed.query)
                code = (query.get("code") or [""])[0]
                state = (query.get("state") or [""])[0]
                error = (query.get("error") or [""])[0]
                if error:
                    session["status"] = "error"
                    session["message"] = f"授权未完成：{sanitize_text(error, max_len=120)}"
                    self._reply(200, "授权已取消，可以关闭此页面并返回 Local AI Hub。")
                    session["event"].set()
                    return
                if state != service._oauth_sessions.get(session["state"], {}).get("state") or not code:
                    session["status"] = "error"
                    session["message"] = "授权回调校验失败（state 不匹配或缺少授权码），请重新发起绑定"
                    self._reply(400, "回调校验失败，请返回 Local AI Hub 重新绑定。")
                    session["event"].set()
                    return
                session["code"] = code
                self._reply(200, "授权完成，可以关闭此页面并返回 Local AI Hub。")
                session["event"].set()

            def _reply(self, status: int, message: str) -> None:
                body = (
                    "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
                    "<title>Local AI Hub 账号绑定</title></head><body style='font-family:sans-serif;"
                    "padding:48px;line-height:1.7'><h2>Local AI Hub</h2><p>"
                    f"{message}</p></body></html>"
                ).encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

        return _Handler

    def _oauth_loop(self, session: dict[str, Any]) -> None:
        try:
            got = session["event"].wait(_OAUTH_TIMEOUT_SECONDS)
            if not got:
                if session["status"] == "waiting":
                    session["status"] = "expired"
                    session["message"] = "授权超时，请重新点击绑定"
                return
            if session["status"] != "waiting":
                return
            cfg = self.public_config()
            remote = str(cfg.get("remote_url") or "").rstrip("/")
            try:
                with self._http() as client:
                    response = client.post(
                        f"{remote}/api/v1/feedback/oauth/exchange",
                        json={"code": session["code"], "state": session["state"]},
                    )
                if response.status_code != 200:
                    raise FeedbackError(_response_detail(response) or f"HTTP {response.status_code}")
                data = response.json()
                account_token = str(data.get("account_token") or "")
                provider = str(data.get("provider") or session["provider"])
                if not account_token or provider not in _PROVIDER_LABELS:
                    raise FeedbackError("反馈服务返回的绑定信息不完整")
                stored = {
                    "provider": provider,
                    "account_token": account_token,
                    "display_name": sanitize_text(data.get("display_name") or "", max_len=60),
                    "bound_at": str(data.get("bound_at") or self._now()),
                }
                _atomic_write_json(self._account_path, stored, private=True)
                session["account"] = self.account_status()
                session["status"] = "done"
                session["message"] = f"已绑定 {_PROVIDER_LABELS[provider]}"
            except FeedbackError as exc:
                session["status"] = "error"
                session["message"] = f"绑定失败：{exc}"
            except (httpx.HTTPError, ValueError) as exc:
                session["status"] = "error"
                session["message"] = f"绑定失败：{_friendly_net_error(exc)}"
        finally:
            server = session.get("server")
            if server is not None:
                with contextlib.suppress(Exception):
                    server.shutdown()
                with contextlib.suppress(Exception):
                    server.server_close()

    def oauth_poll(self, state: str) -> dict[str, Any]:
        with self._oauth_lock:
            session = self._oauth_sessions.get(str(state or ""))
            if session is None:
                return {"status": "unknown", "message": "绑定会话不存在或已结束", "account": None}
            return {
                "status": str(session["status"]),
                "message": str(session["message"]),
                "account": session.get("account") if session["status"] == "done" else None,
                "provider": session["provider"],
            }

    def oauth_cancel(self, state: str) -> None:  # noqa: ARG002 - sessions expire on their own
        with self._oauth_lock:
            session = self._oauth_sessions.get(str(state or ""))
            if session is not None and session["status"] == "waiting":
                session["status"] = "expired"
                session["message"] = "已取消绑定"
                session["event"].set()

    def remote_health(self) -> dict[str, Any]:
        cfg = self.public_config()
        # Only probe Supabase when it is the selected backend: app settings
        # commonly carry Supabase credentials for catalog sync, and a remote
        # (self-hosted) backend must still be checked against its own URL.
        if cfg["backend"] == "supabase":
            if not cfg["supabase_configured"]:
                return {"ok": False, "message": "未配置 Supabase 地址或公开 anon/publishable key，请先在反馈设置中填写"}
            try:
                client = self._supabase_client()
                try:
                    return client.health()
                finally:
                    client.close()
            except FeedbackError as exc:
                return {"ok": False, "message": str(exc)}
        remote = str(cfg.get("remote_url") or "").rstrip("/")
        if not remote:
            return {"ok": False, "message": "未填写反馈服务地址"}
        try:
            with self._http(timeout=5.0) as http_client:
                response = http_client.get(f"{remote}/health")
        except httpx.HTTPError as exc:
            return {"ok": False, "message": f"无法连接：{_friendly_net_error(exc)}"}
        if response.status_code != 200:
            return {"ok": False, "message": f"服务返回 HTTP {response.status_code}"}
        try:
            data = response.json()
        except ValueError:
            return {"ok": False, "message": "服务返回的不是 JSON，请检查地址是否填错"}
        version = str(data.get("version") or "")
        oauth = data.get("oauth") if isinstance(data, dict) else None
        parts = [f"连接成功{f'（服务版本 {version}）' if version else ''}"]
        if isinstance(oauth, dict):
            ready = [label for key, label in _PROVIDER_LABELS.items() if (oauth.get(key) or {}).get("configured")]
            parts.append("可绑定：" + ("、".join(ready) if ready else "暂未配置 QQ/微信登录"))
        return {"ok": True, "message": "；".join(parts), "remote_oauth": oauth}

    # ------------------------------------------------------------- triage
    def llm_config(self) -> dict[str, Any]:
        raw = self._llm_config_raw()
        return {
            "enabled": bool(raw.get("enabled")) and bool(raw.get("base_url")) and bool(raw.get("model")),
            "base_url": str(raw.get("base_url") or ""),
            "model": str(raw.get("model") or ""),
            "api_key_masked": mask_secret(raw.get("api_key")),
        }

    def _llm_config_raw(self) -> dict[str, Any]:
        stored = _read_json(self._llm_path, {})
        merged = dict(DEFAULT_LLM_CONFIG)
        for key in DEFAULT_LLM_CONFIG:
            if key in stored:
                merged[key] = stored[key]
        env_base = os.environ.get("LAH_FEEDBACK_LLM_BASE_URL", "").strip()
        env_model = os.environ.get("LAH_FEEDBACK_LLM_MODEL", "").strip()
        env_key = os.environ.get("LAH_FEEDBACK_LLM_API_KEY", "").strip()
        if env_base:
            merged["base_url"] = env_base
        if env_model:
            merged["model"] = env_model
        if env_key:
            merged["api_key"] = env_key
        merged["enabled"] = bool(merged.get("base_url") and merged.get("model"))
        return merged

    def update_llm_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise FeedbackValidationError("分拣模型设置格式不正确")
        allowed = {"enabled", "base_url", "model", "api_key", "clear_api_key"}
        unknown = [key for key in patch if key not in allowed]
        if unknown:
            raise FeedbackValidationError(f"不支持的分拣模型设置项：{', '.join(map(str, unknown))}")
        with self._lock:
            stored = _read_json(self._llm_path, {})
            updated = dict(DEFAULT_LLM_CONFIG)
            updated.update({k: v for k, v in stored.items() if k in DEFAULT_LLM_CONFIG})
            if "base_url" in patch:
                url = str(patch["base_url"] or "").strip().rstrip("/")
                if url:
                    parsed = urlparse(url)
                    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                        raise FeedbackValidationError("分拣模型地址需要以 http:// 或 https:// 开头")
                updated["base_url"] = url
            if "model" in patch:
                updated["model"] = sanitize_text(patch["model"], max_len=120).strip()
            if "enabled" in patch:
                updated["enabled"] = coerce_bool(patch["enabled"])
            if patch.get("clear_api_key"):
                updated["api_key"] = ""
            elif str(patch.get("api_key") or "").strip():
                updated["api_key"] = str(patch["api_key"]).strip()
            _atomic_write_json(self._llm_path, updated, private=True)
        return self.llm_config()

    def _persist_triage(self, result: dict[str, Any]) -> None:
        for item in result.get("items") or []:
            ticket = str(item.get("ticket") or "")
            if not ticket:
                continue
            with contextlib.suppress(FeedbackError):
                self._store.set_triage(
                    ticket,
                    item,
                    priority=str(item.get("priority") or "P3"),
                    value_score=float(item.get("value_score") or 0.0),
                    module=str(item.get("module") or "general"),
                )
                duplicate_of = str(item.get("duplicate_of") or "")
                if duplicate_of and duplicate_of != ticket:
                    existing = self._store.get_feedback(ticket, include_events=False)
                    if existing and existing.get("status") not in {"fixed", "declined", "duplicate"}:
                        with contextlib.suppress(FeedbackError):
                            self._store.merge_duplicate(ticket, duplicate_of, note="自动去重合并")
        _atomic_write_json(
            self._triage_path,
            {"generated_at": result.get("generated_at") or self._now(), "result": result},
        )

    def triage(self, *, use_llm: bool = False, llm_config: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            from .triage import run_triage
        except ImportError as exc:  # pragma: no cover - defensive
            raise FeedbackError("自动分拣模块不可用，请确认安装完整") from exc
        config: dict[str, Any] | None = None
        if use_llm:
            config = llm_config if llm_config is not None else self._llm_config_raw()
            if not (config.get("base_url") and config.get("model")):
                raise FeedbackError(
                    "尚未配置分拣模型：请设置环境变量 LAH_FEEDBACK_LLM_BASE_URL / LAH_FEEDBACK_LLM_MODEL / "
                    "LAH_FEEDBACK_LLM_API_KEY，或运行 local-ai-hub feedback llm --base-url ... --model ..."
                )
        records = self._store.all_records()
        result = run_triage(records, llm_config=config, transport=self._transport, now=self._now())
        self._persist_triage(result)
        return result

    def cached_triage(self) -> dict[str, Any] | None:
        payload = _read_json(self._triage_path, {})
        result = payload.get("result") if isinstance(payload, dict) else None
        return result if isinstance(result, dict) else None

    def insights(self, *, top_limit: int = 5) -> dict[str, Any]:
        """Read-only value-report snapshot for the desktop insight panel.

        Computes triage/report output in memory from the local store *without*
        persisting triage state, merging duplicates or writing any feedback
        record – the panel is strictly read-only.
        """

        try:
            from .report import render_report_markdown, suggested_action
            from .triage import run_triage
        except ImportError as exc:  # pragma: no cover - defensive
            raise FeedbackError("反馈洞察模块不可用，请确认安装完整") from exc
        result = run_triage(self._store.all_records(), llm_config=None, transport=self._transport, now=self._now())
        generated_at = str(result.get("generated_at") or self._now())
        markdown = render_report_markdown(result, app_version=APP_VERSION, generated_at=generated_at)
        items = [dict(item) for item in (result.get("items") or []) if isinstance(item, dict)]
        for item in items:
            item["suggested_action"] = suggested_action(item)
        main_items = [item for item in items if not item.get("duplicate_of")]
        priority_rank = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
        main_items.sort(
            key=lambda item: (
                priority_rank.get(str(item.get("priority") or "P3"), 9),
                -float(item.get("value_score") or 0.0),
            )
        )
        return {
            "source": "local",
            "generated_at": generated_at,
            "total": int(result.get("total") or 0),
            "kept": int(result.get("kept") or 0),
            "duplicate_count": int(result.get("duplicate_count") or 0),
            "dropped": int(result.get("dropped") or 0),
            "priority_counts": dict(result.get("priority_counts") or {}),
            "module_counts": dict(result.get("module_counts") or {}),
            "top_items": main_items[: max(1, int(top_limit))],
            "duplicate_items": [item for item in items if item.get("duplicate_of")],
            "dropped_items": list(result.get("dropped_items") or []),
            "markdown": markdown,
        }

    def report(self, fmt: str = "markdown") -> str:
        result = self.cached_triage()
        if result is None:
            result = self.triage(use_llm=False)
        try:
            from .report import render_report_json, render_report_markdown
        except ImportError as exc:  # pragma: no cover - defensive
            raise FeedbackError("反馈报告模块不可用，请确认安装完整") from exc
        mode = str(fmt or "markdown").strip().lower()
        if mode == "json":
            return render_report_json(result)
        if mode != "markdown":
            raise FeedbackValidationError("报告格式仅支持 markdown 或 json")
        generated_at = str(result.get("generated_at") or "")
        return render_report_markdown(result, app_version=APP_VERSION, generated_at=generated_at)


def _friendly_net_error(exc: Exception) -> str:
    text = str(exc) or exc.__class__.__name__
    lowered = text.lower()
    if "timed out" in lowered or "timeout" in lowered:
        return "请求超时，请稍后再试"
    if "refused" in lowered:
        return "连接被拒绝，请确认服务已启动"
    if "name or service not known" in lowered or "getaddrinfo" in lowered:
        return "无法解析服务地址，请检查网络或地址"
    return sanitize_text(text, max_len=120)


def _response_detail(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return sanitize_text(response.text, max_len=120) or "未知错误"
    if isinstance(data, dict):
        detail = data.get("detail") or data.get("message") or data.get("error") or ""
        if isinstance(detail, list):
            first = detail[0] if detail else {}
            detail = first.get("msg", "") if isinstance(first, dict) else str(first)
        return sanitize_text(detail, max_len=200) or "未知错误"
    return sanitize_text(data, max_len=120)
