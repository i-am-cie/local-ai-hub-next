"""Real attachment content handling for the feedback center (v0.24.0).

The v0.23.0 contract only carried attachment metadata (``{"name", "size"}``).
v0.24.0 lets users attach real files up to 10 MB each (at most 3).  This
module owns the shared, dependency-free content pipeline used by the desktop
client, the local service and the self-hosted server:

* strict Base64 decoding and hard 10 MB enforcement;
* magic-byte / text validation so a renamed executable cannot masquerade as a
  screenshot or a log;
* automatic :func:`sanitize_text` redaction for ``.log`` / ``.txt`` / ``.json``
  attachments before they leave the machine;
* lossless metadata (EXIF / GPS / XMP / text chunks) stripping for PNG, JPEG
  and WebP without requiring Pillow - GIF carries no EXIF and is passed
  through, while unparseable images are kept intact and flagged
  ``metadata="unverified"`` so the UI can warn the user;
* transport field stripping (``content_b64`` / ``outbox_path``) before records
  are persisted or shown.

Legacy metadata-only items keep their exact ``{"name", "size"}`` shape.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from pathlib import Path
from typing import Any

from .models import (
    ATTACHMENT_METADATA_STATES,
    LIMITS,
    FeedbackValidationError,
    attachment_kind,
    attachment_mime,
    normalize_attachments,
)
from .sanitize import sanitize_text

__all__ = [
    "ATTACHMENT_KIND_LABELS",
    "attachment_kind_label",
    "decode_content_b64",
    "prepare_attachment_item",
    "prepare_record_attachments",
    "sanitize_log_bytes",
    "strip_image_metadata",
    "strip_transport_fields",
]

ATTACHMENT_KIND_LABELS: dict[str, str] = {
    "image": "图片",
    "log": "文本日志",
    "json": "JSON 文件",
    "archive": "压缩包",
    "video": "视频",
    "file": "文件",
}

_TEXT_SUFFIXES: frozenset[str] = frozenset({".txt", ".log", ".json"})
_IMAGE_SUFFIXES: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
_PNG_DROP_CHUNKS: frozenset[bytes] = frozenset({b"eXIf", b"tEXt", b"iTXt", b"zTXt", b"tIME"})
_TRANSPORT_FIELDS: tuple[str, ...] = ("content_b64", "outbox_path")


def attachment_kind_label(kind: str | None) -> str:
    return ATTACHMENT_KIND_LABELS.get(str(kind or ""), "文件")


def _max_size() -> int:
    return int(LIMITS["attachment_size_max"])


def decode_content_b64(value: Any) -> bytes:
    """Strictly decode a Base64 attachment payload."""

    if not isinstance(value, str):
        raise FeedbackValidationError("附件内容不是有效的 Base64 数据")
    compact = "".join(value.split())
    if not compact:
        return b""
    try:
        return base64.b64decode(compact.encode("ascii"), validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
        raise FeedbackValidationError("附件内容不是有效的 Base64 数据") from exc


def _decode_text(data: bytes) -> str:
    if b"\x00" in data:
        raise FeedbackValidationError("文本附件包含二进制内容，已拒绝上传")
    text: str | None = None
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = data.decode("utf-8", errors="replace")
    if text:
        control = sum(1 for ch in text if ord(ch) < 32 and ch not in "\t\n\r\f")
        if control / len(text) > 0.05:
            raise FeedbackValidationError("附件内容不是有效的文本文件，与扩展名不匹配")
    return text


def sanitize_log_bytes(data: bytes, *, extra_secrets: tuple[str, ...] = ()) -> tuple[bytes, bool]:
    """Decode a text attachment, run :func:`sanitize_text`, re-encode as UTF-8."""

    text = _decode_text(data)
    cleaned = sanitize_text(text, extra_secrets=extra_secrets)
    return cleaned.encode("utf-8"), True


def _magic_ok(suffix: str, data: bytes) -> bool:
    if suffix == ".png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if suffix in (".jpg", ".jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    if suffix == ".gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if suffix == ".webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if suffix == ".zip":
        return data[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
    if suffix == ".mp4":
        return len(data) >= 12 and data[4:8] == b"ftyp"
    return True


def _strip_jpeg(data: bytes) -> tuple[bytes, str]:
    if not data.startswith(b"\xff\xd8"):
        return data, "unverified"
    out = bytearray(b"\xff\xd8")
    stripped = False
    pos = 2
    total = len(data)
    while pos < total:
        if data[pos] != 0xFF:
            return data, "unverified"
        scan = pos
        while scan < total and data[scan] == 0xFF:
            scan += 1
        if scan >= total:
            return data, "unverified"
        marker = data[scan]
        if marker == 0xD9:  # EOI - append the rest untouched
            out += data[pos:total]
            return bytes(out), ("stripped" if stripped else "none")
        if marker in (0x01, 0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7):
            out += data[pos : scan + 1]
            pos = scan + 1
            continue
        if marker == 0xDA:  # start of scan - compressed image data follows
            out += data[pos:total]
            return bytes(out), ("stripped" if stripped else "none")
        if scan + 2 >= total:
            return data, "unverified"
        seg_len = int.from_bytes(data[scan + 1 : scan + 3], "big")
        if seg_len < 2 or scan + 1 + seg_len > total:
            return data, "unverified"
        seg_end = scan + 1 + seg_len
        drop = False
        if marker in (0xE1, 0xED, 0xFE):  # APP1 (EXIF/XMP), APP13 (IPTC), COM
            drop = True
        elif marker == 0xE2:  # keep ICC color profile, drop other APP2 (e.g. MPF)
            payload = data[scan + 3 : seg_end]
            if not payload.startswith(b"ICC_PROFILE\x00"):
                drop = True
        if drop:
            stripped = True
        else:
            out += data[pos:seg_end]
        pos = seg_end
    return data, "unverified"


def _strip_png(data: bytes) -> tuple[bytes, str]:
    signature = b"\x89PNG\r\n\x1a\n"
    if not data.startswith(signature):
        return data, "unverified"
    out = bytearray(signature)
    stripped = False
    saw_iend = False
    pos = 8
    total = len(data)
    while pos + 8 <= total:
        length = int.from_bytes(data[pos : pos + 4], "big")
        ctype = data[pos + 4 : pos + 8]
        end = pos + 12 + length
        if end > total:
            return data, "unverified"
        if ctype in _PNG_DROP_CHUNKS:
            stripped = True
        else:
            out += data[pos:end]
        pos = end
        if ctype == b"IEND":
            saw_iend = True
            break
    if not saw_iend:
        return data, "unverified"
    if pos < total:
        out += data[pos:total]
    return bytes(out), ("stripped" if stripped else "none")


def _strip_webp(data: bytes) -> tuple[bytes, str]:
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return data, "unverified"
    body = data[12:]
    chunks: list[bytes] = []
    stripped = False
    pos = 0
    total = len(body)
    while pos + 8 <= total:
        fourcc = body[pos : pos + 4]
        size = int.from_bytes(body[pos + 4 : pos + 8], "little")
        end = pos + 8 + size
        pad = size & 1
        if end + pad > total:
            return data, "unverified"
        payload = body[pos + 8 : end]
        next_pos = end + pad
        if fourcc in (b"EXIF", b"XMP "):
            stripped = True
            pos = next_pos
            continue
        if fourcc == b"VP8X" and payload:
            flags = payload[0] & ~(0x08 | 0x04)
            if flags != payload[0]:
                payload = bytes([flags]) + payload[1:]
                stripped = True
        padding = b"\x00" if (len(payload) & 1) else b""
        chunks.append(fourcc + len(payload).to_bytes(4, "little") + payload + padding)
        pos = next_pos
    if pos != total:
        return data, "unverified"
    new_body = b"".join(chunks)
    return b"RIFF" + (4 + len(new_body)).to_bytes(4, "little") + b"WEBP" + new_body, (
        "stripped" if stripped else "none"
    )


def strip_image_metadata(data: bytes, suffix: str) -> tuple[bytes, str]:
    """Remove EXIF / GPS / XMP metadata from supported images without re-encoding.

    Returns ``(bytes, status)`` where status is ``"stripped"`` (metadata was
    found and removed), ``"none"`` (valid image, nothing to remove) or
    ``"unverified"`` (recognised extension but the container could not be
    parsed; the original bytes are returned untouched so the UI can warn).
    """

    suffix = suffix.lower()
    if suffix == ".png":
        return _strip_png(data)
    if suffix in (".jpg", ".jpeg"):
        return _strip_jpeg(data)
    if suffix == ".webp":
        return _strip_webp(data)
    if suffix == ".gif":
        return data, "none"
    return data, "unverified"


def prepare_attachment_item(item: dict[str, Any], *, extra_secrets: tuple[str, ...] = ()) -> dict[str, Any]:
    """Validate, sanitize and fingerprint one attachment that carries content."""

    normalized = normalize_attachments([item])
    if not normalized:
        raise FeedbackValidationError("附件校验未通过")
    entry = normalized[0]
    content_b64 = entry.get("content_b64")
    if not content_b64:
        return entry

    name = str(entry["name"])
    suffix = Path(name).suffix.lower()
    max_size = _max_size()
    data = decode_content_b64(content_b64)
    if len(data) > max_size:
        raise FeedbackValidationError(
            f"附件「{name}」超过 {max_size // (1024 * 1024)}MB 上限（当前 {len(data) / (1024 * 1024):.1f}MB）"
        )

    incoming_sha = str(entry.get("sha256") or "")
    incoming_meta = str(entry.get("metadata") or "")
    metadata = ""
    sanitized = False
    if suffix in _TEXT_SUFFIXES:
        final, sanitized = sanitize_log_bytes(data, extra_secrets=extra_secrets)
        if len(final) > max_size:
            raise FeedbackValidationError(f"附件「{name}」脱敏后超过 {max_size // (1024 * 1024)}MB 上限，请精简后再试")
    elif suffix in _IMAGE_SUFFIXES:
        if not _magic_ok(suffix, data):
            raise FeedbackValidationError(f"附件「{name}」的内容与扩展名（{suffix}）不匹配")
        final, metadata = strip_image_metadata(data, suffix)
        if len(final) > max_size:
            raise FeedbackValidationError(f"附件「{name}」超过 {max_size // (1024 * 1024)}MB 上限")
    else:
        if not _magic_ok(suffix, data):
            raise FeedbackValidationError(f"附件「{name}」的内容与扩展名（{suffix}）不匹配")
        final = data

    sha256 = hashlib.sha256(final).hexdigest()
    if (
        suffix in _IMAGE_SUFFIXES
        and metadata == "none"
        and incoming_meta in ATTACHMENT_METADATA_STATES
        and incoming_sha == sha256
    ):
        # Re-processing an already-stripped preview payload keeps the original
        # "stripped" label as long as the bytes are unchanged.
        metadata = incoming_meta

    prepared: dict[str, Any] = {
        "name": name,
        "size": len(final),
        "mime": attachment_mime(suffix),
        "kind": attachment_kind(suffix),
        "sha256": sha256,
        "has_content": True,
        "sanitized": bool(sanitized),
        "content_b64": base64.b64encode(final).decode("ascii"),
    }
    if suffix in _IMAGE_SUFFIXES:
        prepared["metadata"] = metadata
    return prepared


def prepare_record_attachments(payload: dict[str, Any], *, extra_secrets: tuple[str, ...] = ()) -> dict[str, Any]:
    """Run the content pipeline over every content-bearing attachment in *payload*."""

    if not isinstance(payload, dict):
        return payload
    attachments = payload.get("attachments")
    if not isinstance(attachments, list) or not attachments:
        return payload
    prepared: list[dict[str, Any]] = []
    for item in normalize_attachments(attachments):
        if item.get("content_b64"):
            prepared.append(prepare_attachment_item(item, extra_secrets=extra_secrets))
        else:
            prepared.append(item)
    out = dict(payload)
    out["attachments"] = prepared
    return out


def strip_transport_fields(attachments: Any) -> list[dict[str, Any]]:
    """Drop transport-only fields (Base64 payload / outbox reference) from records."""

    if not isinstance(attachments, (list, tuple)):
        return []
    cleaned: list[dict[str, Any]] = []
    for item in attachments:
        if not isinstance(item, dict):
            continue
        cleaned.append({key: value for key, value in item.items() if key not in _TRANSPORT_FIELDS})
    return cleaned
