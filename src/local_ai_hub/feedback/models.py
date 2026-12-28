"""Domain constants, validation and ticket helpers for the feedback center (v0.22.0)."""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .sanitize import sanitize_environment, sanitize_text

__all__ = [
    "ATTACHMENT_KINDS",
    "ATTACHMENT_MIME",
    "ATTACHMENT_SUFFIXES",
    "FEEDBACK_TYPES",
    "FeedbackError",
    "FeedbackValidationError",
    "LIMITS",
    "PRIORITIES",
    "PRIORITY_LABELS",
    "STATUSES",
    "STATUS_ALIASES",
    "STATUS_IDS",
    "TYPE_IDS",
    "attachment_kind",
    "attachment_mime",
    "content_hash",
    "hash_token",
    "new_secret",
    "new_ticket_id",
    "normalize_status",
    "normalize_submission",
    "priority_label",
    "status_label",
    "type_label",
    "utc_now",
]


class FeedbackError(RuntimeError):
    """User-facing feedback error (Chinese message, safe to show in the UI)."""


class FeedbackValidationError(FeedbackError, ValueError):
    """Submitted feedback payload failed validation."""


FEEDBACK_TYPES: tuple[tuple[str, str], ...] = (
    ("bug", "问题/Bug"),
    ("feature", "功能建议"),
    ("performance", "性能卡顿"),
    ("ux", "界面体验"),
    ("other", "其他"),
)
TYPE_IDS: tuple[str, ...] = tuple(key for key, _label in FEEDBACK_TYPES)
_TYPE_ALIASES: dict[str, str] = {
    "issue": "bug",
    "error": "bug",
    "crash": "bug",
    "bug报告": "bug",
    "问题": "bug",
    "建议": "feature",
    "suggestion": "feature",
    "feature_request": "feature",
    "slow": "performance",
    "性能": "performance",
    "界面": "ux",
    "ui": "ux",
    "other": "other",
    "其他": "other",
}

STATUSES: tuple[tuple[str, str], ...] = (
    ("pending", "待处理"),
    ("confirmed", "已确认"),
    ("in_progress", "处理中"),
    ("fixed", "已修复"),
    ("declined", "不采纳"),
    ("duplicate", "重复"),
    ("needs_info", "待补充"),
)
STATUS_IDS: tuple[str, ...] = tuple(key for key, _label in STATUSES)
_STATUS_LABELS: dict[str, str] = dict(STATUSES)
STATUS_ALIASES: dict[str, str] = {
    "open": "pending",
    "new": "pending",
    "ack": "confirmed",
    "accepted": "confirmed",
    "working": "in_progress",
    "in-progress": "in_progress",
    "done": "fixed",
    "resolved": "fixed",
    "rejected": "declined",
    "wontfix": "declined",
    "dup": "duplicate",
    "duplicated": "duplicate",
    "need_info": "needs_info",
    "waiting": "needs_info",
}

PRIORITIES: tuple[str, ...] = ("P0", "P1", "P2", "P3")
PRIORITY_LABELS: dict[str, str] = {
    "P0": "P0 紧急",
    "P1": "P1 高",
    "P2": "P2 中",
    "P3": "P3 低",
}

LIMITS: dict[str, int] = {
    "title_min": 4,
    "title_max": 80,
    "description_min": 6,
    "description_max": 4000,
    "steps_max": 2000,
    "expected_max": 1000,
    "actual_max": 1000,
    "contact_max": 120,
    "attachments_max": 3,
    "attachment_name_max": 120,
    "attachment_size_max": 10 * 1024 * 1024,
    "log_excerpt_max": 40_000,
}

ATTACHMENT_SUFFIXES: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".gif", ".txt", ".log", ".zip", ".mp4", ".json"}
)

# Canonical MIME type per allowed suffix (v0.24.0 real attachment upload).
ATTACHMENT_MIME: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".txt": "text/plain",
    ".log": "text/plain",
    ".json": "application/json",
    ".zip": "application/zip",
    ".mp4": "video/mp4",
}
ATTACHMENT_KINDS: dict[str, str] = {
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".webp": "image",
    ".gif": "image",
    ".txt": "log",
    ".log": "log",
    ".json": "json",
    ".zip": "archive",
    ".mp4": "video",
}
ATTACHMENT_METADATA_STATES: frozenset[str] = frozenset({"stripped", "none", "unverified"})
ATTACHMENT_CONTENT_FIELDS: tuple[str, ...] = (
    "mime",
    "kind",
    "has_content",
    "sha256",
    "metadata",
    "sanitized",
    "content_b64",
    "storage_path",
    "outbox_path",
)
_MAX_B64_CHARS = ((LIMITS["attachment_size_max"] + 2) // 3) * 4 + 16


def attachment_mime(suffix: str) -> str:
    return ATTACHMENT_MIME.get(str(suffix or "").lower(), "")


def attachment_kind(suffix: str) -> str:
    return ATTACHMENT_KINDS.get(str(suffix or "").lower(), "file")


def _safe_storage_path(value: Any) -> str:
    raw = str(value or "").strip().replace("\\", "/")
    if not raw or len(raw) > 300 or raw.startswith("/") or ":" in raw:
        return ""
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return ""
    cleaned = "/".join(parts)
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-/")
    if any(ch not in allowed for ch in cleaned):
        return ""
    return cleaned


def _safe_outbox_path(value: Any) -> str:
    raw = str(value or "").strip().replace("\\", "/")
    if not raw or len(raw) > 200 or raw.startswith("/") or "/" in raw or raw in {".", ".."}:
        return ""
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
    if any(ch not in allowed for ch in raw):
        return ""
    return raw


_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def utc_now() -> str:
    """UTC timestamp at second precision (lexicographically sortable)."""

    return datetime.now(UTC).strftime(_TIME_FORMAT)


def format_utc(moment: datetime) -> str:
    """Format an aware datetime the same way as :func:`utc_now`."""

    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime(_TIME_FORMAT)


def new_ticket_id(now: datetime | None = None) -> str:
    """Generate a human-friendly ticket id such as ``FB-20261226-1A2B3C4D``.

    The suffix is 8 uppercase hex characters (4 random bytes) for a larger
    entropy pool than the earlier 6-hex layout.
    """

    moment = now or datetime.now(UTC)
    return f"FB-{moment.strftime('%Y%m%d')}-{secrets.token_hex(4).upper()}"


def new_secret(nbytes: int = 24) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def type_label(type_id: str) -> str:
    for key, label_text in FEEDBACK_TYPES:
        if key == type_id:
            return label_text
    return "其他"


def normalize_status(status: object) -> str:
    raw = str(status or "").strip().lower()
    raw = STATUS_ALIASES.get(raw, raw)
    if raw not in STATUS_IDS:
        raise FeedbackValidationError(f"状态无效：{status!r}；可选：{' / '.join(STATUS_IDS)}")
    return raw


def status_label(status: str) -> str:
    return _STATUS_LABELS.get(str(status or ""), "未知状态")


def priority_label(priority: str) -> str:
    return PRIORITY_LABELS.get(str(priority or ""), "")


def coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value or "").strip().lower() in {"1", "true", "yes", "on", "是"}


def _clean_text(value: Any, max_len: int) -> str:
    return sanitize_text(value, max_len=max_len).strip()


def normalize_attachments(raw_attachments: Any) -> list[dict[str, Any]]:
    """Validate attachment metadata and optional transport/storage fields.

    Legacy items (``{"name", "size"}`` only, v0.23.0 and earlier) are returned
    in the exact legacy shape so old records round-trip unchanged. Items that
    carry extended keys (``content_b64``, ``mime``, ``kind``, ``sha256``,
    ``has_content``, ``metadata``, ``sanitized``, ``storage_path`` or
    ``outbox_path``) are validated and preserved; content itself is decoded and
    checked later by :mod:`local_ai_hub.feedback.attachments`.
    """

    if not raw_attachments:
        return []
    if not isinstance(raw_attachments, (list, tuple)):
        raise FeedbackValidationError("附件信息格式不正确")
    max_count = int(LIMITS["attachments_max"])
    max_size = int(LIMITS["attachment_size_max"])
    cleaned: list[dict[str, Any]] = []
    for item in list(raw_attachments):
        has_content = isinstance(item, dict) and (
            "content_b64" in item or bool(item.get("has_content")) or "outbox_path" in item
        )
        if len(cleaned) >= max_count:
            if has_content:
                raise FeedbackValidationError(f"最多只能添加 {max_count} 个附件")
            break
        if isinstance(item, str):
            name, size = item, 0
        elif isinstance(item, dict):
            name = item.get("name") or item.get("filename") or ""
            raw_size = item.get("size", 0)
            try:
                size = int(raw_size)
            except (TypeError, ValueError):
                size = 0
        else:
            continue
        base = Path(str(name).replace("\\", "/")).name.strip()
        base = sanitize_text(base, max_len=LIMITS["attachment_name_max"]).strip()
        suffix = Path(base).suffix.lower()
        if not base or suffix not in ATTACHMENT_SUFFIXES:
            if has_content:
                if not base:
                    raise FeedbackValidationError("附件名称无效")
                raise FeedbackValidationError(
                    f"不支持的文件类型：{base}（支持 {', '.join(sorted(ATTACHMENT_SUFFIXES))}）"
                )
            continue
        if size < 0 or size > max_size:
            if has_content:
                if size > max_size:
                    raise FeedbackValidationError(
                        f"附件「{base}」超过 {max_size // (1024 * 1024)}MB 上限（当前 {size / (1024 * 1024):.1f}MB）"
                    )
                raise FeedbackValidationError(f"附件「{base}」大小无效")
            continue
        entry: dict[str, Any] = {"name": base, "size": size}
        if isinstance(item, dict) and any(key in item for key in ATTACHMENT_CONTENT_FIELDS):
            canonical_mime = attachment_mime(suffix)
            mime = str(item.get("mime") or canonical_mime).strip().lower()
            if mime not in ATTACHMENT_MIME.values():
                mime = canonical_mime
            kind = str(item.get("kind") or attachment_kind(suffix)).strip().lower()
            if kind not in ATTACHMENT_KINDS.values():
                kind = attachment_kind(suffix)
            entry["mime"] = mime
            entry["kind"] = kind
            entry["has_content"] = bool(item.get("has_content")) or "content_b64" in item or "outbox_path" in item
            sha = str(item.get("sha256") or "").strip().lower()
            if len(sha) == 64 and all(ch in "0123456789abcdef" for ch in sha):
                entry["sha256"] = sha
            metadata = str(item.get("metadata") or "").strip().lower()
            if metadata in ATTACHMENT_METADATA_STATES:
                entry["metadata"] = metadata
            if "sanitized" in item:
                entry["sanitized"] = bool(item.get("sanitized"))
            storage_path = _safe_storage_path(item.get("storage_path"))
            if storage_path:
                entry["storage_path"] = storage_path
            outbox_path = _safe_outbox_path(item.get("outbox_path"))
            if outbox_path:
                entry["outbox_path"] = outbox_path
            content_b64 = item.get("content_b64")
            if isinstance(content_b64, str) and content_b64:
                compact = "".join(content_b64.split())
                if len(compact) > _MAX_B64_CHARS:
                    raise FeedbackValidationError(f"附件「{base}」超过 {max_size // (1024 * 1024)}MB 上限")
                entry["content_b64"] = compact
        cleaned.append(entry)
    return cleaned


def normalize_submission(
    payload: dict[str, Any],
    *,
    default_source: str = "desktop",
    extra_secrets: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Validate and sanitize a feedback submission.

    Raises :class:`FeedbackValidationError` with a Chinese message when a
    required field is missing or invalid. All text fields are sanitized before
    truncation so secrets never survive into stored records.
    """

    if not isinstance(payload, dict):
        raise FeedbackValidationError("反馈内容格式不正确")

    raw_type = str(payload.get("type") or "bug").strip().lower()
    type_id = _TYPE_ALIASES.get(raw_type, raw_type)
    if type_id not in TYPE_IDS:
        raise FeedbackValidationError(f"反馈类型无效：{raw_type or '（空）'}；可选：{' / '.join(TYPE_IDS)}")

    raw_title = str(payload.get("title") or "").strip()
    if len(raw_title) < LIMITS["title_min"]:
        raise FeedbackValidationError(f"标题至少 {LIMITS['title_min']} 个字")
    title = sanitize_text(raw_title, extra_secrets=extra_secrets, max_len=LIMITS["title_max"]).strip()
    if len(title) < LIMITS["title_min"]:
        raise FeedbackValidationError(f"标题至少 {LIMITS['title_min']} 个字")

    raw_description = str(payload.get("description") or "").strip()
    if len(raw_description) < LIMITS["description_min"]:
        raise FeedbackValidationError(f"问题描述至少 {LIMITS['description_min']} 个字")
    description = sanitize_text(raw_description, extra_secrets=extra_secrets, max_len=LIMITS["description_max"]).strip()
    if len(description) < LIMITS["description_min"]:
        raise FeedbackValidationError(f"问题描述至少 {LIMITS['description_min']} 个字")

    repro_steps = _clean_text(payload.get("repro_steps"), LIMITS["steps_max"])
    expected = _clean_text(payload.get("expected"), LIMITS["expected_max"])
    actual = _clean_text(payload.get("actual"), LIMITS["actual_max"])

    allow_contact = coerce_bool(payload.get("allow_contact", False))
    contact = _clean_text(payload.get("contact"), LIMITS["contact_max"]) if allow_contact else ""

    source = sanitize_text(payload.get("source") or default_source, max_len=32).strip() or default_source
    app_version = _clean_text(payload.get("app_version"), 32)
    os_name = _clean_text(payload.get("os"), 80)
    arch = _clean_text(payload.get("arch"), 32)
    raw_env = payload.get("environment")
    environment = sanitize_environment(raw_env if isinstance(raw_env, dict) else {})
    log_excerpt = sanitize_text(
        payload.get("log_excerpt"), extra_secrets=extra_secrets, max_len=LIMITS["log_excerpt_max"]
    ).strip()
    attachments = normalize_attachments(payload.get("attachments"))

    return {
        "type": type_id,
        "title": title,
        "description": description,
        "repro_steps": repro_steps,
        "expected": expected,
        "actual": actual,
        "allow_contact": allow_contact,
        "contact": contact,
        "source": source,
        "app_version": app_version,
        "os": os_name,
        "arch": arch,
        "environment": environment,
        "log_excerpt": log_excerpt,
        "attachments": attachments,
    }


def content_hash(title: str, description: str) -> str:
    """Stable fingerprint of the core content for duplicate detection."""

    raw = f"{str(title or '').strip()}\n{str(description or '').strip()}".encode()
    return hashlib.sha256(raw).hexdigest()[:32]
