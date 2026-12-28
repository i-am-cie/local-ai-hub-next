"""v0.24.0 — 真实附件在 local / Supabase / outbox 三条链路的落盘与回放集成。

全部离线运行：网络层由 ``httpx.MockTransport`` 拦截，不连接真实 Supabase，
不读写真实用户目录；附件内容先经脱敏 / EXIF 剥离再落盘或暂存。
"""

from __future__ import annotations

import base64
import json
import struct
import zlib
from pathlib import Path
from typing import Any

import httpx
import pytest

from local_ai_hub.feedback.models import FeedbackValidationError
from local_ai_hub.feedback.service import FeedbackService

PROJECT_URL = "https://demo.supabase.co"
PUBLIC_KEY = "sb_publishable_abcdef1234567890"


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


def _submission(**extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "bug",
        "title": "下载模型一直失败",
        "description": "点击下载后进度停在 0%，等待十分钟也没有变化，重启软件依旧。",
        "repro_steps": "1. 打开模型下载\n2. 点击下载",
        "expected": "开始下载",
        "actual": "一直显示等待中",
    }
    payload.update(extra)
    return payload


def _success_handler(calls: list[tuple[str, str]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.startswith("/storage/v1/object/"):
            return httpx.Response(200)
        if request.url.path == "/rest/v1/feedback":
            return httpx.Response(201, json={})
        if request.url.path == "/rest/v1/feedback_attachments":
            return httpx.Response(201, json={})
        if request.url.path == "/rest/v1/rpc/feedback_status":
            return httpx.Response(200, json=[])
        return httpx.Response(404, json={"detail": "not found"})

    return httpx.MockTransport(handler)


# -------------------------------------------------------------------- local
def test_local_submit_writes_sanitized_attachment_file(tmp_path: Path) -> None:
    service = FeedbackService(tmp_path)
    try:
        raw = (
            rb"2026-12-27 ERROR failed at C:\Users\alice\private\proj\secret.txt"
            b"\napi_key=sk-abcdef1234567890abcdef\n/home/bob/secret/file.py\n"
        )
        payload = _submission(attachments=[{"name": "app.log", "size": len(raw), "content_b64": _b64(raw)}])
        result = service.submit(payload)
        assert result["mode"] == "local"
        ticket = result["ticket"]

        att_dir = tmp_path / "feedback_attachments" / ticket
        files = list(att_dir.iterdir())
        assert len(files) == 1
        content = files[0].read_text(encoding="utf-8")
        for leaked in ("alice", "private", "bob", "sk-abcdef"):
            assert leaked not in content, leaked

        record = service.get_ticket(ticket)
        att = record["attachments"][0]
        assert att["has_content"] is True
        assert att["storage_path"].startswith("feedback_attachments/")
        assert len(att["sha256"]) == 64
        assert att["mime"] == "text/plain"
        assert att["kind"] == "log"
        assert "content_b64" not in att
        assert "outbox_path" not in att
    finally:
        service.close()


def test_preview_and_submit_are_consistent_for_image(tmp_path: Path) -> None:
    service = FeedbackService(tmp_path)
    try:
        png = _tiny_png(with_metadata=True)
        service.update_config({"backend": "supabase"})
        preview = service.preview(
            _submission(attachments=[{"name": "shot.png", "size": len(png), "content_b64": _b64(png)}])
        )
        assert any("不会全部自动脱敏" in warning for warning in preview["warnings"])
        preview_att = preview["payload"]["attachments"][0]

        service.update_config({"backend": "local"})
        result = service.submit(preview["payload"])
        record = service.get_ticket(result["ticket"])
        stored_att = record["attachments"][0]
        assert stored_att["sha256"] == preview_att["sha256"]
        assert stored_att["size"] == preview_att["size"]
        assert stored_att["metadata"] == "stripped"
        assert "content_b64" not in stored_att
    finally:
        service.close()


# ----------------------------------------------------------------- supabase
def test_supabase_submit_inserts_ticket_then_uploads_then_attachment_rows(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []
    service = FeedbackService(tmp_path, transport=_success_handler(calls))
    try:
        service.update_config({"backend": "supabase", "supabase_url": PROJECT_URL, "supabase_anon_key": PUBLIC_KEY})
        png = _tiny_png()
        payload = _submission(attachments=[{"name": "shot.png", "size": len(png), "content_b64": _b64(png)}])
        result = service.submit(payload)
        assert result["mode"] == "supabase"
        assert result["queued"] is False

        paths = [path for _, path in calls]
        # v0.25.0 hardening migration binds Storage objects to an existing
        # ticket (created within 24h), so the ticket row must be inserted
        # before attachments are uploaded.
        assert paths[0] == "/rest/v1/feedback"
        assert paths[1].startswith("/storage/v1/object/")
        assert paths[2] == "/rest/v1/feedback_attachments"

        record = service.get_ticket(result["ticket"])
        att = record["attachments"][0]
        assert "content_b64" not in att
        assert att["storage_path"].startswith("FB-")
        assert len(att["sha256"]) == 64
    finally:
        service.close()


def test_supabase_offline_enqueues_attachment_files_then_flushes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    calls: list[tuple[str, str]] = []
    service = FeedbackService(tmp_path, transport=_success_handler(calls))
    try:
        service.update_config({"backend": "supabase", "supabase_url": PROJECT_URL, "supabase_anon_key": PUBLIC_KEY})
        raw = rb"error at C:\Users\alice\proj\secret.txt api_key=sk-abcdef1234567890abcdef"
        payload = _submission(attachments=[{"name": "app.log", "size": len(raw), "content_b64": _b64(raw)}])
        result = service.submit(payload)
        assert result["queued"] is True
        outbox_id = result["outbox_id"]

        outbox_json = json.loads((tmp_path / "feedback_outbox.json").read_text(encoding="utf-8"))
        blob = json.dumps(outbox_json, ensure_ascii=False)
        assert "content_b64" not in blob
        assert outbox_json[0]["backend"] == "supabase"
        queued_ticket = outbox_json[0]["ticket"]
        # The ticket is generated before the first attempt so offline/outbox
        # retries reuse the same id and Storage object paths (idempotent).
        assert queued_ticket.startswith("FB-")
        files = list((tmp_path / "feedback_outbox_files" / outbox_id).iterdir())
        assert len(files) == 1

        monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)
        flushed = service.flush_outbox()
        assert flushed["sent"] == 1
        assert flushed["remaining"] == 0
        assert not (tmp_path / "feedback_outbox_files" / outbox_id).exists()
        remaining = json.loads((tmp_path / "feedback_outbox.json").read_text(encoding="utf-8"))
        assert remaining == []

        record = service.list_tickets()["items"][0]
        assert record["ticket"] == queued_ticket
        assert any(queued_ticket in str(call) for call in calls)
        att = record["attachments"][0]
        assert "content_b64" not in att
        assert att["storage_path"].startswith("FB-")
    finally:
        service.close()


def test_supabase_retry_after_insert_failure_reuses_same_ticket(tmp_path: Path) -> None:
    """写工单失败 → 尚未上传附件；入 outbox 已是同一 ticket，重试不换号、路径一致。"""
    state = {"fail_insert": True}
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.startswith("/storage/v1/object/"):
            return httpx.Response(201)
        if request.url.path == "/rest/v1/feedback":
            if state["fail_insert"]:
                return httpx.Response(500, json={"message": "boom"})
            return httpx.Response(201, json={})
        if request.url.path == "/rest/v1/feedback_attachments":
            return httpx.Response(201, json={})
        return httpx.Response(404, json={"detail": "not found"})

    raw = b"plain log line\n"
    service = FeedbackService(tmp_path, transport=httpx.MockTransport(handler))
    try:
        service.update_config({"backend": "supabase", "supabase_url": PROJECT_URL, "supabase_anon_key": PUBLIC_KEY})
        payload = _submission(attachments=[{"name": "app.log", "size": len(raw), "content_b64": _b64(raw)}])
        result = service.submit(payload)
        assert result["queued"] is True
        outbox_json = json.loads((tmp_path / "feedback_outbox.json").read_text(encoding="utf-8"))
        queued_ticket = outbox_json[0]["ticket"]
        assert queued_ticket.startswith("FB-")
        # Ticket insert failed first: nothing was uploaded yet.
        upload_paths = [path for method, path in calls if path.startswith("/storage/v1/object/")]
        assert upload_paths == []

        state["fail_insert"] = False
        flushed = service.flush_outbox()
        assert flushed["sent"] == 1
        upload_paths = [path for method, path in calls if path.startswith("/storage/v1/object/")]
        assert len(upload_paths) == 1 and queued_ticket in upload_paths[0]
        record = service.list_tickets()["items"][0]
        assert record["ticket"] == queued_ticket
        assert record["attachments"][0]["storage_path"].startswith(queued_ticket)
    finally:
        service.close()


def test_supabase_retry_after_upload_failure_reuses_ticket_and_storage_path(tmp_path: Path) -> None:
    """工单已写入但附件上传失败 → outbox 重试同 ticket（409 幂等）、同 Storage 路径。"""
    state = {"fail_upload": True}
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.startswith("/storage/v1/object/"):
            if state["fail_upload"]:
                return httpx.Response(500, json={"message": "storage boom"})
            return httpx.Response(201)
        if request.url.path == "/rest/v1/feedback":
            return httpx.Response(201, json={})
        if request.url.path == "/rest/v1/feedback_attachments":
            return httpx.Response(201, json={})
        return httpx.Response(404, json={"detail": "not found"})

    raw = b"plain log line\n"
    service = FeedbackService(tmp_path, transport=httpx.MockTransport(handler))
    try:
        service.update_config({"backend": "supabase", "supabase_url": PROJECT_URL, "supabase_anon_key": PUBLIC_KEY})
        payload = _submission(attachments=[{"name": "app.log", "size": len(raw), "content_b64": _b64(raw)}])
        result = service.submit(payload)
        assert result["queued"] is True
        outbox_json = json.loads((tmp_path / "feedback_outbox.json").read_text(encoding="utf-8"))
        queued_ticket = outbox_json[0]["ticket"]
        first_uploads = [path for method, path in calls if path.startswith("/storage/v1/object/")]
        assert len(first_uploads) == 1 and queued_ticket in first_uploads[0]
        assert "/rest/v1/feedback_attachments" not in [path for _, path in calls]

        state["fail_upload"] = False
        flushed = service.flush_outbox()
        assert flushed["sent"] == 1
        upload_paths = [path for method, path in calls if path.startswith("/storage/v1/object/")]
        assert len(upload_paths) == 2 and upload_paths[0] == upload_paths[1]
        feedback_calls = [path for _, path in calls if path == "/rest/v1/feedback"]
        assert len(feedback_calls) == 2  # initial insert + idempotent retry
        record = service.list_tickets()["items"][0]
        assert record["ticket"] == queued_ticket
        assert record["attachments"][0]["storage_path"].startswith(queued_ticket)
    finally:
        service.close()


# ------------------------------------------------------------------ config
def test_update_config_supabase_masks_key_and_rejects_secret(tmp_path: Path) -> None:
    service = FeedbackService(tmp_path)
    try:
        cfg = service.update_config(
            {"backend": "supabase", "supabase_url": PROJECT_URL, "supabase_anon_key": PUBLIC_KEY}
        )
        assert cfg["backend"] == "supabase"
        assert cfg["supabase_configured"] is True
        assert PUBLIC_KEY not in json.dumps(cfg, ensure_ascii=False)
        assert cfg["supabase_anon_key_masked"].startswith("sb_")

        with pytest.raises(FeedbackValidationError, match="anon / publishable"):
            service.update_config({"supabase_anon_key": "sb_secret_abcdef123456"})
        with pytest.raises(FeedbackValidationError, match="地址无效"):
            service.update_config({"supabase_url": "http://example.com"})
    finally:
        service.close()


def test_supabase_settings_fallback_to_settings_file_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "settings.json").write_text(
        json.dumps({"supabase": {"url": PROJECT_URL, "anon_key": PUBLIC_KEY}}),
        encoding="utf-8",
    )
    service = FeedbackService(tmp_path)
    try:
        cfg = service.public_config()
        assert cfg["supabase_configured"] is True
        assert cfg["supabase_url"] == PROJECT_URL
    finally:
        service.close()

    other = tmp_path / "other"
    service2 = FeedbackService(other)
    try:
        monkeypatch.setenv("SUPABASE_URL", PROJECT_URL)
        monkeypatch.setenv("SUPABASE_ANON_KEY", PUBLIC_KEY)
        cfg2 = service2.public_config()
        assert cfg2["supabase_configured"] is True
    finally:
        service2.close()
