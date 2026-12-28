"""Supabase feedback backend (v0.24.0).

Thin PostgREST / Storage client for the feedback center. Only the public
``anon`` / ``publishable`` key is accepted on the client: the ``service_role``
key (or any ``sb_secret_…`` secret) must stay on the server / release machine
and is rejected here before any request is built.

Remote state tables and the attachment bucket are created by the SQL migration
``supabase/migrations/20261227_feedback.sql``; this module only talks to them.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from ..supabase_sync import SupabaseError, supabase_auth_headers, validate_supabase_url
from .models import FeedbackError, FeedbackValidationError
from .sanitize import sanitize_text

__all__ = [
    "ATTACHMENTS_TABLE",
    "FEEDBACK_BUCKET",
    "FEEDBACK_TABLE",
    "STATUS_RPC",
    "SupabaseFeedbackClient",
    "assert_public_key",
]

FEEDBACK_BUCKET = "feedback-attachments"
FEEDBACK_TABLE = "feedback"
ATTACHMENTS_TABLE = "feedback_attachments"
STATUS_RPC = "feedback_status"

_SECRET_KEY_RE = re.compile(r"^sb_secret_")
_JWT_RE = re.compile(r"^eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

# Columns the remote ``feedback`` table grants INSERT on (v0.25.0 hardening
# migration). Anything else — status, priority, admin_note, fix_version,
# timestamps, transport tokens — is stripped before the request leaves the
# desktop client.
_FEEDBACK_ROW_ALLOWED: tuple[str, ...] = (
    "ticket",
    "lookup_token_hash",
    "type",
    "title",
    "description",
    "repro_steps",
    "expected",
    "actual",
    "contact",
    "allow_contact",
    "source",
    "app_version",
    "os",
    "arch",
    "environment",
    "log_excerpt",
    "attachments",
    "client_id",
)
_ATTACHMENT_ROW_ALLOWED: tuple[str, ...] = (
    "ticket",
    "idx",
    "name",
    "size_bytes",
    "mime",
    "sha256",
    "storage_path",
    "kind",
)

_PUBLIC_KEY_MESSAGE = "只能使用公开的 anon / publishable key，绝不能填写 service_role / secret key"


def assert_public_key(key: str) -> None:
    """Reject service-role / secret keys before they ever leave the machine.

    A JWT-shaped key is decoded and its ``role`` claim is checked: only
    ``anon`` and ``authenticated`` are public roles. A missing role or any
    other role (including ``service_role``) is rejected; opaque secret keys
    (``sb_secret_…`` / strings containing ``service_role``) are rejected too.
    """

    raw = str(key or "").strip()
    if not raw:
        raise FeedbackValidationError("Supabase 密钥不能为空")
    if _SECRET_KEY_RE.match(raw) or "sb_secret_" in raw:
        raise FeedbackValidationError(_PUBLIC_KEY_MESSAGE)
    lowered = raw.lower()
    if "service_role" in lowered:
        raise FeedbackValidationError(_PUBLIC_KEY_MESSAGE)
    if _JWT_RE.match(raw):
        payload = _decode_jwt_payload(raw)
        role = str(payload.get("role") or "")
        if role not in {"anon", "authenticated"}:
            raise FeedbackValidationError(_PUBLIC_KEY_MESSAGE)


def _decode_jwt_payload(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    segment = parts[1]
    segment += "=" * (-len(segment) % 4)
    try:
        raw = base64.urlsafe_b64decode(segment)
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _safe_name(name: str) -> str:
    suffix = ""
    base = str(name or "").strip()
    if "." in base:
        stem, suffix = base.rsplit(".", 1)
        suffix = "." + _SAFE_NAME_RE.sub("", suffix)
    else:
        stem = base
    cleaned = _SAFE_NAME_RE.sub("_", stem)
    cleaned = cleaned.strip("._-")
    if not cleaned:
        cleaned = "file"
    cleaned = cleaned[:80]
    if len(cleaned) + len(suffix) > 80:
        suffix = suffix[: max(0, 80 - len(cleaned))]
    return cleaned + suffix


def _parse_error_detail(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return sanitize_text(response.text, max_len=200) or "未知错误"
    if isinstance(data, dict):
        detail = data.get("message") or data.get("error") or data.get("hint") or data.get("code") or ""
        if isinstance(detail, list):
            first = detail[0] if detail else {}
            detail = first.get("msg", "") if isinstance(first, dict) else str(first)
        return sanitize_text(detail, max_len=200) or "未知错误"
    return sanitize_text(str(data), max_len=200)


def _error_code(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return ""
    return str(data.get("code") or "") if isinstance(data, dict) else ""


class SupabaseFeedbackClient:
    """Minimal authenticated client for the feedback PostgREST API and Storage."""

    def __init__(
        self,
        url: str,
        anon_key: str,
        *,
        timeout: float = 8.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        normalized_url = str(url or "").strip().rstrip("/")
        try:
            validate_supabase_url(normalized_url)
        except SupabaseError as exc:
            raise FeedbackValidationError(f"Supabase 地址无效：{sanitize_text(str(exc), max_len=160)}") from exc
        assert_public_key(anon_key)
        self._url = normalized_url
        self._headers = supabase_auth_headers(anon_key)
        self._transport = transport
        self._client = httpx.Client(
            base_url=self._url,
            headers=self._headers,
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> SupabaseFeedbackClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # ------------------------------------------------------------- generic
    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        try:
            return self._client.request(method, path, json=json_body, headers=headers)
        except httpx.HTTPError as exc:
            raise FeedbackError(f"无法连接 Supabase：{sanitize_text(str(exc), max_len=160)}") from exc

    @staticmethod
    def _raise_upload_failed(status: int, detail: str) -> None:
        raise FeedbackError(f"Supabase 附件上传失败（HTTP {status}）：{detail}")

    @staticmethod
    def _raise_post_failed(status: int, detail: str, label: str) -> None:
        raise FeedbackError(f"Supabase {label}写入失败（HTTP {status}）：{detail}")

    # -------------------------------------------------------------- health
    @staticmethod
    def _missing_migration_message() -> str:
        return (
            "反馈后端尚未在远端就绪：请由项目 owner 在 Supabase SQL Editor 或 "
            "`supabase db push` 中执行 supabase/migrations/20261227_feedback.sql，"
            "随后执行 supabase/migrations/20261227_feedback_hardening.sql"
        )

    def health(self) -> dict[str, Any]:
        """Probe the RPC granted to ``anon`` instead of requiring SELECT.

        The migration deliberately revokes SELECT on ``feedback`` for
        anon/authenticated (direct reads return 401 ``42501``), so probing the
        table would always fail on a correctly locked-down project. Calling
        ``feedback_status`` with a dummy ticket/hash exercises exactly the
        permission the client actually needs: execute on the SECURITY DEFINER
        function, which returns an empty row set for unknown input.
        """

        host = urlparse(self._url).hostname or self._url
        try:
            response = self._request(
                "POST",
                f"/rest/v1/rpc/{STATUS_RPC}",
                json_body={"p_ticket": "FB-00000000-000000", "p_token_hash": "0" * 64},
            )
        except FeedbackError as exc:
            return {"ok": False, "message": str(exc)}
        status = response.status_code
        detail = _parse_error_detail(response)
        if status == 200:
            try:
                response.json()
            except ValueError:
                return {"ok": False, "message": "Supabase 反馈后端返回了无法解析的内容"}
            return {"ok": True, "message": f"Supabase 反馈后端已就绪（{host}）"}
        code = _error_code(response)
        if status == 404 or code in ("PGRST202", "PGRST205") or "could not find the function" in detail.lower():
            return {"ok": False, "message": self._missing_migration_message()}
        if status in (401, 403):
            return {
                "ok": False,
                "message": (
                    f"Supabase 拒绝访问（HTTP {status}）：请检查 anon / publishable key "
                    "与 feedback_status RPC 的执行授权"
                ),
            }
        return {"ok": False, "message": f"Supabase 反馈后端健康检查失败（HTTP {status}）：{detail}"}

    # ----------------------------------------------------------- attachments
    def upload_attachment(
        self,
        ticket: str,
        index: int,
        name: str,
        data: bytes,
        mime: str,
        sha256: str,
    ) -> str:
        safe = _safe_name(name)
        path = f"{ticket}/{sha256}-{index:02d}-{safe}"
        endpoint = f"/storage/v1/object/{FEEDBACK_BUCKET}/{quote(path, safe='/')}"
        headers = {
            "Content-Type": mime,
            "x-upsert": "false",
            "cache-control": "no-store",
        }
        try:
            response = self._client.post(endpoint, content=data, headers=headers)
        except httpx.HTTPError as exc:
            raise FeedbackError(f"无法连接 Supabase：{sanitize_text(str(exc), max_len=160)}") from exc
        status = response.status_code
        if status in (200, 201):
            return path
        if status == 409:
            # 同一路径重复上传视为幂等重试成功。
            return path
        if status == 413:
            raise FeedbackError("附件超过 Supabase Storage 桶大小限制（10MB）")
        self._raise_upload_failed(status, _parse_error_detail(response))
        return ""  # pragma: no cover - unreachable, kept for type clarity

    # -------------------------------------------------------------- records
    @staticmethod
    def _clean_row(row: dict[str, Any]) -> dict[str, Any]:
        """Whitelist remote-visible columns; drop transport-only / management fields.

        Base64 payloads and plain tokens never reach PostgREST, and management
        columns (status, priority, admin_note, fix_version, timestamps, ...)
        are stripped because the remote table grants INSERT only on the public
        feedback columns.
        """

        clean = {key: row[key] for key in _FEEDBACK_ROW_ALLOWED if key in row}
        attachments = clean.get("attachments")
        if isinstance(attachments, list):
            clean["attachments"] = [
                {
                    key: value
                    for key, value in (entry.items() if isinstance(entry, dict) else [])
                    if key not in ("content_b64", "outbox_path")
                }
                for entry in attachments
            ]
        return clean

    def insert_feedback(self, row: dict[str, Any]) -> None:
        response = self._request(
            "POST",
            f"/rest/v1/{FEEDBACK_TABLE}",
            json_body=self._clean_row(row),
            headers={"Prefer": "return=minimal", "Content-Type": "application/json"},
        )
        status = response.status_code
        if status in (200, 201, 204):
            return
        if status == 409:
            # 重复提交（同 ticket 重试）视为幂等成功。
            return
        self._raise_post_failed(status, _parse_error_detail(response), "反馈工单")

    def insert_attachments(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        clean_rows = [
            {key: row[key] for key in _ATTACHMENT_ROW_ALLOWED if key in row} for row in rows if isinstance(row, dict)
        ]
        response = self._request(
            "POST",
            f"/rest/v1/{ATTACHMENTS_TABLE}",
            json_body=clean_rows,
            headers={"Prefer": "return=minimal", "Content-Type": "application/json"},
        )
        status = response.status_code
        if status in (200, 201, 204):
            return
        if status == 409:
            return
        self._raise_post_failed(status, _parse_error_detail(response), "附件元信息")

    # -------------------------------------------------------------- status
    def fetch_status(self, ticket: str, token_hash: str) -> dict[str, Any] | None:
        response = self._request(
            "POST",
            f"/rest/v1/rpc/{STATUS_RPC}",
            json_body={"p_ticket": ticket, "p_token_hash": token_hash},
        )
        status = response.status_code
        if status != 200:
            raise FeedbackError(f"Supabase 状态查询失败（HTTP {status}）：{_parse_error_detail(response)}")
        try:
            data = response.json()
        except ValueError as exc:
            raise FeedbackError("Supabase 状态查询返回了无法解析的内容") from exc
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    return item
            return None
        if isinstance(data, dict):
            return data or None
        return None
