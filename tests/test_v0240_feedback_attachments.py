"""v0.24.0 — 真实附件契约、脱敏、EXIF 剥离与 10MB 边界。"""

from __future__ import annotations

import base64
import struct
import zlib
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.feedback.attachments import (
    attachment_kind_label,
    decode_content_b64,
    prepare_attachment_item,
    prepare_record_attachments,
    strip_image_metadata,
    strip_transport_fields,
)
from local_ai_hub.feedback.models import LIMITS, FeedbackValidationError, normalize_attachments


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _png_chunk(ctype: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)


def _tiny_png(*, with_metadata: bool = True) -> bytes:
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    chunks = [b"\x89PNG\r\n\x1a\n", _png_chunk(b"IHDR", ihdr)]
    if with_metadata:
        chunks.append(_png_chunk(b"tEXt", b"Comment\x00GPS:31.23N 109.57E"))
        chunks.append(_png_chunk(b"eXIf", b"Exif\x00\x00GPS"))
    chunks.append(_png_chunk(b"IDAT", idat))
    chunks.append(_png_chunk(b"IEND", b""))
    return b"".join(chunks)


def _ripple_chunk(fourcc: bytes, payload: bytes) -> bytes:
    return fourcc + struct.pack("<I", len(payload)) + payload + (b"\x00" if len(payload) & 1 else b"")


def _jpeg_segment(marker: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", 2 + len(payload)) + payload


def _tiny_jpeg(*, with_metadata: bool = True) -> bytes:
    app0 = _jpeg_segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
    exif = _jpeg_segment(0xE1, b"Exif\x00\x00GPS 31.2N 109.5E")
    comment = _jpeg_segment(0xFE, b"private!")
    dqt = _jpeg_segment(0xDB, b"\x00\x01\x02\x03")
    sof0 = _jpeg_segment(0xC0, b"\x08\x00\x01\x00\x01\x01\x01\x11\x00")
    sos = _jpeg_segment(0xDA, b"\x01\x01\x00\x00") + b"\x12\x34\x56\xff\xd9"
    body = bytearray(b"\xff\xd8" + app0)
    if with_metadata:
        body += exif + comment
    body += dqt + sof0 + sos
    return bytes(body)


def _tiny_webp(*, with_metadata: bool = True) -> bytes:
    vp8x_payload = bytes([0x0C, 0, 0, 0]) + b"\x00\x00\x00\x00\x00\x00"
    chunks = [_ripple_chunk(b"VP8X", vp8x_payload)]
    if with_metadata:
        chunks.append(_ripple_chunk(b"EXIF", b"Exif\x00\x00GPS"))
    chunks.append(_ripple_chunk(b"VP8L", b"\x2f\x00\x00\x00\x00"))
    body = b"".join(chunks)
    return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WEBP" + body


def test_legacy_metadata_contract_unchanged() -> None:
    max_size = LIMITS["attachment_size_max"]
    assert normalize_attachments([{"name": "ok.zip", "size": max_size}]) == [{"name": "ok.zip", "size": max_size}]
    assert normalize_attachments([{"name": "big.zip", "size": max_size + 1}]) == []
    assert normalize_attachments([{"name": "evil.exe", "size": 1}]) == []
    prepared = prepare_record_attachments({"title": "legacy ticket", "attachments": [{"name": "old.png", "size": 100}]})
    assert prepared["attachments"] == [{"name": "old.png", "size": 100}]
    assert strip_transport_fields(prepared["attachments"]) == [{"name": "old.png", "size": 100}]


def test_content_attachment_contract_and_encoding() -> None:
    data = b"hello attachment\n"
    item = {"name": "note.txt", "size": len(data), "content_b64": _b64(data)}
    prepared = prepare_attachment_item(item)
    assert prepared["name"] == "note.txt"
    assert prepared["size"] == len(data)
    assert prepared["mime"] == "text/plain"
    assert prepared["kind"] == "log"
    assert prepared["has_content"] is True
    assert prepared["sanitized"] is True
    assert len(prepared["sha256"]) == 64
    assert decode_content_b64(prepared["content_b64"]) == data
    stored = strip_transport_fields([prepared])
    assert "content_b64" not in stored[0]
    assert stored[0]["has_content"] is True
    assert normalize_attachments(stored) == stored
    assert attachment_kind_label("image") == "图片"
    assert attachment_kind_label("unknown-kind") == "文件"


def test_invalid_base64_rejected() -> None:
    with pytest.raises(FeedbackValidationError, match="Base64"):
        prepare_attachment_item({"name": "bad.txt", "size": 3, "content_b64": "!!!not-base64!!!"})
    with pytest.raises(FeedbackValidationError, match="Base64"):
        decode_content_b64(123)


def test_size_boundary_exactly_10mb_passes_and_over_fails() -> None:
    max_size = LIMITS["attachment_size_max"]
    exact = b"PK\x03\x04" + b"\x00" * (max_size - 4)
    assert len(exact) == max_size
    prepared = prepare_attachment_item({"name": "exact.zip", "size": max_size, "content_b64": _b64(exact)})
    assert prepared["size"] == max_size
    assert prepared["mime"] == "application/zip"

    over = exact + b"\x00"
    with pytest.raises(FeedbackValidationError, match="10MB"):
        prepare_attachment_item({"name": "over.zip", "size": len(over), "content_b64": _b64(over)})


def test_count_suffix_and_magic_validation() -> None:
    one = {"name": "a.txt", "size": 1, "content_b64": _b64(b"a")}
    with pytest.raises(FeedbackValidationError, match="最多"):
        prepare_record_attachments({"attachments": [one, one, one, one]})
    with pytest.raises(FeedbackValidationError, match="不支持"):
        normalize_attachments([{"name": "evil.exe", "size": 4, "content_b64": _b64(b"MZ\x00\x00")}])
    with pytest.raises(FeedbackValidationError, match="不匹配"):
        prepare_attachment_item({"name": "fake.png", "size": 4, "content_b64": _b64(b"not-png")})
    with pytest.raises(FeedbackValidationError, match="不匹配"):
        prepare_attachment_item({"name": "fake.mp4", "size": 4, "content_b64": _b64(b"not-mp4")})
    with pytest.raises(FeedbackValidationError, match="二进制"):
        prepare_attachment_item({"name": "binary.log", "size": 5, "content_b64": _b64(b"ab\x00cd")})


def test_log_attachment_is_sanitized_before_upload(tmp_path: Path) -> None:
    raw = (
        rb"2026-12-27 ERROR failed at C:\Users\alice\private\proj\secret.txt"
        b"\napi_key=sk-abcdef1234567890abcdef\n/home/bob/secret/file.py\n"
    )
    prepared = prepare_attachment_item(
        {"name": "app.log", "size": len(raw), "content_b64": _b64(raw)},
        extra_secrets=("sk-abcdef1234567890abcdef",),
    )
    uploaded = decode_content_b64(prepared["content_b64"]).decode("utf-8")
    assert "alice" not in uploaded
    assert "private" not in uploaded
    assert "bob" not in uploaded
    assert "sk-abcdef1234567890abcdef" not in uploaded
    assert "secret.txt" in uploaded
    assert prepared["sanitized"] is True
    assert prepared["size"] == len(uploaded.encode("utf-8"))


def test_png_metadata_stripped_losslessly() -> None:
    original = _tiny_png(with_metadata=True)
    stripped, status = strip_image_metadata(original, ".png")
    assert status == "stripped"
    assert b"tEXt" not in stripped
    assert b"eXIf" not in stripped
    assert b"GPS" not in stripped
    assert b"IHDR" in stripped and b"IDAT" in stripped
    ihdr = _tiny_png(with_metadata=False)
    assert stripped == ihdr  # pixel/IDAT chunk bytes untouched
    _, second = strip_image_metadata(stripped, ".png")
    assert second == "none"
    assert strip_image_metadata(b"not-a-png", ".png") == (b"not-a-png", "unverified")


def test_jpeg_exif_and_comment_stripped_losslessly() -> None:
    original = _tiny_jpeg(with_metadata=True)
    stripped, status = strip_image_metadata(original, ".jpg")
    assert status == "stripped"
    assert b"Exif" not in stripped
    assert b"GPS" not in stripped
    assert b"private!" not in stripped
    assert b"JFIF" in stripped  # APP0 kept
    assert stripped.endswith(b"\x12\x34\x56\xff\xd9")  # scan data + EOI untouched
    assert b"\xff\xdb" in stripped and b"\xff\xc0" in stripped and b"\xff\xda" in stripped
    _, second = strip_image_metadata(stripped, ".jpeg")
    assert second == "none"
    assert strip_image_metadata(b"\xff\xd8broken", ".jpg") == (b"\xff\xd8broken", "unverified")


def test_webp_exif_chunk_stripped_and_vp8x_flags_cleared() -> None:
    original = _tiny_webp(with_metadata=True)
    stripped, status = strip_image_metadata(original, ".webp")
    assert status == "stripped"
    assert b"EXIF" not in stripped
    assert b"VP8X" in stripped and b"VP8L" in stripped
    # VP8X flags byte: payload starts at 12 (RIFF+size+WEBP) + 8 (fourcc+size)
    assert stripped[20] & 0x0C == 0
    assert int.from_bytes(original[4:8], "little") == len(original) - 8
    assert int.from_bytes(stripped[4:8], "little") == len(stripped) - 8
    _, second = strip_image_metadata(stripped, ".webp")
    assert second == "none"
    assert strip_image_metadata(b"RIFFxxWEBPbad", ".webp")[1] == "unverified"


def test_image_attachment_pipeline_and_idempotent_preview() -> None:
    png = _tiny_png(with_metadata=True)
    preview = prepare_record_attachments(
        {"attachments": [{"name": "shot.png", "size": len(png), "content_b64": _b64(png)}]}
    )
    first: dict[str, Any] = preview["attachments"][0]
    assert first["kind"] == "image"
    assert first["mime"] == "image/png"
    assert first["metadata"] == "stripped"
    assert first["has_content"] is True
    # Re-running on the prepared payload (as submit does after preview) is stable.
    again = prepare_record_attachments(preview)["attachments"][0]
    assert again["sha256"] == first["sha256"]
    assert again["metadata"] == "stripped"
    assert decode_content_b64(again["content_b64"]) == decode_content_b64(first["content_b64"])


def test_zip_and_mp4_magic_accepted() -> None:
    zip_item = prepare_attachment_item({"name": "logs.zip", "size": 4, "content_b64": _b64(b"PK\x03\x04zipdata")})
    assert zip_item["mime"] == "application/zip"
    assert zip_item["kind"] == "archive"
    mp4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 8
    mp4_item = prepare_attachment_item({"name": "clip.mp4", "size": len(mp4), "content_b64": _b64(mp4)})
    assert mp4_item["mime"] == "video/mp4"
    assert mp4_item["kind"] == "video"
