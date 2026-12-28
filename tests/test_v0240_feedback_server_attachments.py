"""v0.24.0 real attachment support: self-hosted server, SQLite store, CLI and API.

All tests are offline and self-contained: the feedback server uses a local
:class:`FeedbackStore` under ``tmp_path``, the CLI operates against a stubbed
feedback service, and the API route test stubs the service layer. No real
network, Supabase or model download is touched.
"""

from __future__ import annotations

import argparse
import base64
import struct
import zlib
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import local_ai_hub.service as service_module
from local_ai_hub import feedback_cli
from local_ai_hub.api import create_app
from local_ai_hub.config import AppPaths
from local_ai_hub.feedback.models import LIMITS
from local_ai_hub.feedback.server import FeedbackServerConfig, create_feedback_app
from local_ai_hub.feedback.service import FeedbackService
from local_ai_hub.feedback.store import FeedbackStore
from local_ai_hub.service import HubService


# --------------------------------------------------------------------- helpers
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


def _payload(**extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "bug",
        "title": "下载模型一直失败",
        "description": "点击下载后进度停在 0%，等待十分钟也没有变化，重启软件依旧。",
        "repro_steps": "1. 打开模型下载\n2. 点击下载",
        "expected": "开始下载",
        "actual": "一直显示等待中",
        "lookup_token": "lk_secret-abcdef123456",
    }
    payload.update(extra)
    return payload


def _build(
    tmp_path: Path,
    *,
    store: FeedbackStore | None = None,
    **config_overrides: Any,
) -> tuple[FeedbackStore, TestClient, Path]:
    feedback_store = store or FeedbackStore(tmp_path / "feedback.db")
    config = FeedbackServerConfig(admin_token="admin-123", state_secret="state-secret-123", **config_overrides)
    app = create_feedback_app(feedback_store, config)
    attachments_root = Path(app.state.feedback_attachments_dir)
    return feedback_store, TestClient(app), attachments_root


# ------------------------------------------------------------- server: happy path
def test_log_attachment_is_written_sanitized_and_indexed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "sk-abcdef1234567890abcdef"
    monkeypatch.setenv("LAH_FEEDBACK_LLM_API_KEY", secret)
    raw = (
        rb"2026-12-27 ERROR failed at C:\Users\alice\private\proj\secret.txt"
        b"\napi_key=sk-abcdef1234567890abcdef\n/home/bob/secret/file.py\n"
    )
    store, client, attachments_root = _build(tmp_path)
    resp = client.post(
        "/api/v1/feedback/submit",
        json=_payload(attachments=[{"name": "app.log", "size": len(raw), "content_b64": _b64(raw)}]),
    )
    assert resp.status_code == 200, resp.text
    ticket = resp.json()["ticket"]

    record = store.get_feedback(ticket)
    assert record is not None
    att = record["attachments"][0]
    assert att["has_content"] is True
    assert att["sanitized"] is True
    assert att["mime"] == "text/plain"
    assert att["kind"] == "log"
    assert len(att["sha256"]) == 64
    assert att["storage_path"].startswith("feedback_attachments/")
    assert "content_b64" not in att
    assert "outbox_path" not in att

    rel = Path(att["storage_path"].split("/", 1)[1])
    on_disk = (attachments_root / rel).read_bytes()
    assert b"alice" not in on_disk
    assert b"private" not in on_disk
    assert b"bob" not in on_disk
    assert secret.encode() not in on_disk

    rows = store.list_attachments(ticket)
    assert len(rows) == 1
    row = rows[0]
    assert row["name"] == "app.log"
    assert row["kind"] == "log"
    assert row["sha256"] == att["sha256"]
    assert row["storage_path"] == att["storage_path"]
    assert row["size_bytes"] == att["size"]


def test_png_metadata_is_stripped_before_persist(tmp_path: Path) -> None:
    png = _tiny_png(with_metadata=True)
    store, client, attachments_root = _build(tmp_path)
    resp = client.post(
        "/api/v1/feedback/submit",
        json=_payload(attachments=[{"name": "shot.png", "size": len(png), "content_b64": _b64(png)}]),
    )
    assert resp.status_code == 200, resp.text
    ticket = resp.json()["ticket"]

    record = store.get_feedback(ticket)
    assert record is not None
    att = record["attachments"][0]
    assert att["metadata"] == "stripped"
    assert att["kind"] == "image"
    rel = Path(att["storage_path"].split("/", 1)[1])
    on_disk = (attachments_root / rel).read_bytes()
    assert b"tEXt" not in on_disk
    assert b"eXIf" not in on_disk
    assert b"GPS" not in on_disk
    assert b"IHDR" in on_disk and b"IDAT" in on_disk
    assert len(store.list_attachments(ticket)) == 1


# ------------------------------------------------------------- server: size limits
def test_exactly_10mb_zip_passes_and_over_fails(tmp_path: Path) -> None:
    max_size = LIMITS["attachment_size_max"]
    exact = b"PK\x03\x04" + b"\x00" * (max_size - 4)
    assert len(exact) == max_size

    _, client, _ = _build(tmp_path)
    ok = client.post(
        "/api/v1/feedback/submit",
        json=_payload(attachments=[{"name": "exact.zip", "size": max_size, "content_b64": _b64(exact)}]),
    )
    assert ok.status_code == 200, ok.text

    over = exact + b"\x00"
    bad = client.post(
        "/api/v1/feedback/submit",
        json=_payload(attachments=[{"name": "over.zip", "size": len(over), "content_b64": _b64(over)}]),
    )
    assert bad.status_code == 422
    assert "10MB" in bad.json()["detail"]


def test_four_attachments_rejected(tmp_path: Path) -> None:
    one = {"name": "a.log", "size": 1, "content_b64": _b64(b"a")}
    _, client, _ = _build(tmp_path)
    resp = client.post(
        "/api/v1/feedback/submit",
        json=_payload(attachments=[one, one, one, one]),
    )
    assert resp.status_code == 422
    assert "最多" in resp.json()["detail"]


def test_invalid_attachment_payloads_rejected(tmp_path: Path) -> None:
    _, client, _ = _build(tmp_path)

    bad_suffix = client.post(
        "/api/v1/feedback/submit",
        json=_payload(attachments=[{"name": "evil.exe", "size": 4, "content_b64": _b64(b"MZ\x00\x00")}]),
    )
    assert bad_suffix.status_code == 422
    assert "不支持" in bad_suffix.json()["detail"]

    bad_magic = client.post(
        "/api/v1/feedback/submit",
        json=_payload(attachments=[{"name": "fake.png", "size": 7, "content_b64": _b64(b"not-png")}]),
    )
    assert bad_magic.status_code == 422
    assert "不匹配" in bad_magic.json()["detail"]

    bad_b64 = client.post(
        "/api/v1/feedback/submit",
        json=_payload(attachments=[{"name": "bad.log", "size": 3, "content_b64": "!!!not-base64!!!"}]),
    )
    assert bad_b64.status_code == 422
    assert "Base64" in bad_b64.json()["detail"]


def test_legacy_metadata_attachment_kept_without_file(tmp_path: Path) -> None:
    store, client, attachments_root = _build(tmp_path)
    resp = client.post(
        "/api/v1/feedback/submit",
        json=_payload(attachments=[{"name": "old.png", "size": 100}]),
    )
    assert resp.status_code == 200, resp.text
    ticket = resp.json()["ticket"]

    record = store.get_feedback(ticket)
    assert record is not None
    assert record["attachments"] == [{"name": "old.png", "size": 100}]
    assert store.list_attachments(ticket) == []
    assert not any(attachments_root.iterdir())


def test_body_over_attachment_cap_returns_413(tmp_path: Path) -> None:
    _, client, _ = _build(tmp_path, max_body_bytes=200, max_attachment_body_bytes=400)
    big = _payload(description="足够长的描述内容" * 20)
    resp = client.post("/api/v1/feedback/submit", json=big)
    assert resp.status_code == 413
    assert "过大" in resp.json()["detail"]


def test_from_env_reads_attachment_settings() -> None:
    cfg = FeedbackServerConfig.from_env(
        {
            "LAH_FEEDBACK_ATTACHMENTS_DIR": "D:/data/feedback_attachments",
            "LAH_FEEDBACK_MAX_ATTACHMENT_BODY_BYTES": "200000",
        }
    )
    assert cfg.attachments_dir == "D:/data/feedback_attachments"
    assert cfg.max_attachment_body_bytes == 200_000

    cfg_default = FeedbackServerConfig.from_env({})
    assert cfg_default.attachments_dir == ""
    assert cfg_default.max_attachment_body_bytes == 48_000_000


def test_store_attachment_rows_idempotent_and_sorted() -> None:
    store = FeedbackStore(":memory:")
    rows = [
        {
            "idx": 2,
            "name": "b.log",
            "size_bytes": 11,
            "mime": "text/plain",
            "sha256": "b",
            "storage_path": "p/b",
            "kind": "log",
        },
        {
            "idx": 0,
            "name": "a.png",
            "size_bytes": 22,
            "mime": "image/png",
            "sha256": "a",
            "storage_path": "p/a",
            "kind": "image",
        },
        {
            "idx": 1,
            "name": "c.zip",
            "size_bytes": 33,
            "mime": "application/zip",
            "sha256": "c",
            "storage_path": "p/c",
            "kind": "archive",
        },
    ]
    store.add_attachment_rows("FB-T-1", rows)
    # Re-writing the same references must not duplicate rows (INSERT OR REPLACE).
    store.add_attachment_rows("FB-T-1", rows)
    listing = store.list_attachments("FB-T-1")
    assert [row["idx"] for row in listing] == [0, 1, 2]
    assert listing[0]["name"] == "a.png"
    assert listing[1]["kind"] == "archive"
    assert listing[2]["kind"] == "log"
    assert store.list_attachments("FB-MISSING") == []
    store.close()


# --------------------------------------------------------------------- CLI (stub)
class _StubFeedback:
    def __init__(self) -> None:
        self.submitted: dict[str, Any] | None = None
        self.patch: dict[str, Any] | None = None
        self.health: dict[str, Any] = {"ok": True, "message": "连接成功"}

    def submit(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.submitted = payload
        return {
            "ticket": "FB-CLI-000001",
            "status": "pending",
            "status_label": "待处理",
            "mode": "local",
            "queued": False,
        }

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        self.patch = patch
        return {"backend": "local", **patch}

    def public_config(self) -> dict[str, Any]:
        return {"backend": "local"}

    def remote_health(self) -> dict[str, Any]:
        return self.health


def _submit_args(attach: list[str] | None = None) -> argparse.Namespace:
    return argparse.Namespace(
        type="bug",
        title="CLI 附件标题",
        description="这是一条通过命令行提交的详细反馈描述内容。",
        steps=None,
        expected=None,
        actual=None,
        contact=None,
        no_logs=False,
        json=True,
        attach=attach,
    )


def test_cli_submit_carries_real_attachment(tmp_path: Path) -> None:
    f = tmp_path / "app.log"
    f.write_bytes(b"line one\nline two\n")
    fb = _StubFeedback()
    rc = feedback_cli._cmd_submit(fb, _submit_args([str(f)]))
    assert rc == 0
    assert fb.submitted is not None
    items = fb.submitted["attachments"]
    assert len(items) == 1
    item = items[0]
    assert item["name"] == "app.log"
    assert item["size"] == f.stat().st_size
    assert base64.b64decode(item["content_b64"]) == b"line one\nline two\n"


def test_cli_submit_missing_file_returns_chinese_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fb = _StubFeedback()
    rc = feedback_cli._cmd_submit(fb, _submit_args([str(tmp_path / "nope.log")]))
    assert rc == 1
    assert "不存在" in capsys.readouterr().err
    assert fb.submitted is None


def test_cli_submit_rejects_oversized_attachment(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    big = tmp_path / "big.zip"
    with big.open("wb") as fh:
        fh.truncate(LIMITS["attachment_size_max"] + 1)
    fb = _StubFeedback()
    rc = feedback_cli._cmd_submit(fb, _submit_args([str(big)]))
    assert rc == 1
    assert "10MB" in capsys.readouterr().err
    assert fb.submitted is None


def test_cli_submit_rejects_more_than_three(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    files = []
    for i in range(4):
        f = tmp_path / f"f{i}.log"
        f.write_bytes(b"x")
        files.append(str(f))
    fb = _StubFeedback()
    rc = feedback_cli._cmd_submit(fb, _submit_args(files))
    assert rc == 1
    assert "最多" in capsys.readouterr().err
    assert fb.submitted is None


def _config_args(**overrides: Any) -> argparse.Namespace:
    defaults: dict[str, Any] = {
        "backend": None,
        "remote_url": None,
        "supabase_url": None,
        "supabase_anon_key": None,
        "timeout": None,
        "log_lines": None,
        "test": False,
        "json": True,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def test_cli_config_passes_supabase_fields_only_when_given(capsys: pytest.CaptureFixture[str]) -> None:
    fb = _StubFeedback()
    args = _config_args(
        backend="supabase",
        supabase_url="https://demo.supabase.co",
        supabase_anon_key="sb_publishable_demo",
    )
    rc = feedback_cli._cmd_config(fb, args)
    assert rc == 0
    assert fb.patch == {
        "backend": "supabase",
        "supabase_url": "https://demo.supabase.co",
        "supabase_anon_key": "sb_publishable_demo",
    }

    # Unset optional fields must not leak into the update patch.
    fb2 = _StubFeedback()
    rc2 = feedback_cli._cmd_config(fb2, _config_args())
    assert rc2 == 0
    assert fb2.patch is None


def test_cli_config_test_calls_remote_health(capsys: pytest.CaptureFixture[str]) -> None:
    fb = _StubFeedback()
    rc = feedback_cli._cmd_config(fb, _config_args(test=True))
    assert rc == 0
    assert "成功" in capsys.readouterr().out


def test_cli_parser_accepts_supabase_backend() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers()
    feedback_cli.register(sub)
    args = parser.parse_args(["feedback", "config", "--backend", "supabase", "--json"])
    assert args.backend == "supabase"


# --------------------------------------------------------------------- API passthrough
@pytest.fixture
def api_client(
    tmp_path: Path,
    reference_hardware: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> TestClient:
    monkeypatch.setattr(service_module, "detect_hardware", lambda: reference_hardware)
    monkeypatch.setattr(
        service_module,
        "disk_usage_for_path",
        lambda path, disks=None: reference_hardware["data_disk"],
    )
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    paths = AppPaths.resolve(data_dir=tmp_path)
    svc = HubService(paths=paths)
    app = create_app(service=svc)
    return TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"})


def test_api_submit_passes_attachment_content_through(api_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_submit(self: Any, payload: dict[str, Any]) -> dict[str, Any]:
        captured.update(payload)
        return {"ticket": "FB-API-000001", "mode": "local", "queued": False, "status_label": "待处理"}

    monkeypatch.setattr(FeedbackService, "submit", fake_submit)
    raw = b"api log line\n"
    payload = _payload(attachments=[{"name": "api.log", "size": len(raw), "content_b64": _b64(raw)}])
    resp = api_client.post("/api/v1/feedback", json=payload)
    assert resp.status_code == 200
    item = captured["attachments"][0]
    assert item["content_b64"] == _b64(raw)
    assert item["name"] == "api.log"
    assert resp.json()["ticket"] == "FB-API-000001"


def test_api_preview_passes_attachment_content_through(api_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_preview(self: Any, payload: dict[str, Any]) -> dict[str, Any]:
        captured.update(payload)
        return {"payload": dict(payload), "warnings": []}

    monkeypatch.setattr(FeedbackService, "preview", fake_preview)
    raw = b"preview log\n"
    payload = _payload(attachments=[{"name": "preview.log", "size": len(raw), "content_b64": _b64(raw)}])
    resp = api_client.post("/api/v1/feedback/preview", json=payload)
    assert resp.status_code == 200
    assert captured["attachments"][0]["content_b64"] == _b64(raw)
    assert resp.json()["warnings"] == []
