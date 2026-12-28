"""v0.22.0 feedback center core: sanitize / models / store / service tests."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from local_ai_hub.feedback import (
    FeedbackError,
    FeedbackService,
    FeedbackStore,
    FeedbackValidationError,
    normalize_status,
    normalize_submission,
    status_label,
    type_label,
)
from local_ai_hub.feedback.sanitize import collect_log_tail, sanitize_environment, sanitize_text


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 26, 9, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now = self.now + timedelta(seconds=seconds)


# ----------------------------------------------------------------- sanitize
def test_sanitize_text_masks_secrets_pii_and_paths() -> None:
    raw = (
        "key sk-abcdefghijklmnop1234 token sb_secret_abcdef123456 "
        "Authorization: Bearer abcdefgh12345678 password=hunter2&token=xyz987 "
        "mail alice@example.com phone 13812345678 "
        "path C:\\Users\\alice\\Desktop\\proj\\run.log and D:\\models\\qwen.gguf "
        "posix /home/bob/.local-ai-hub/settings.json"
    )
    cleaned = sanitize_text(raw)
    for leaked in (
        "sk-abcdefghijklmnop1234",
        "sb_secret_abcdef123456",
        "abcdefgh12345678",
        "hunter2",
        "xyz987",
        "alice@example.com",
        "13812345678",
        "Users\\alice",
        "D:\\models",
        "/home/bob",
    ):
        assert leaked not in cleaned, leaked
    assert "u***@example.com" in cleaned
    assert "138****5678" in cleaned
    assert "path <本地路径>\\run.log and <本地路径>\\qwen.gguf" in cleaned
    assert "posix <本地路径>\\settings.json" in cleaned
    for leaked in ("Desktop", "proj", "models", ".local-ai-hub", "bob", "alice"):
        assert leaked not in cleaned, leaked


def test_sanitize_text_collapses_all_absolute_path_variants() -> None:
    # Reported v0.22.1 leak #1: C:\Users\<name>\<subdirs>\file only masked the name.
    cleaned = sanitize_text(r"path C:\Users\alice\Desktop\proj\run.log and D:\models\qwen.gguf")
    assert cleaned == r"path <本地路径>\run.log and <本地路径>\qwen.gguf"
    for leaked in ("alice", "Users", "Desktop", "proj", "models", "C:\\"):
        assert leaked not in cleaned, leaked

    # Reported v0.22.1 leak #2: Chinese / mixed path with Chinese directories.
    cleaned = sanitize_text(r"崩溃文件位于 C:\Users\张三\Desktop\私密项目\合同.docx 无法打开")
    assert cleaned == r"崩溃文件位于 <本地路径>\合同.docx 无法打开"
    for leaked in ("张三", "Desktop", "私密项目", "Users"):
        assert leaked not in cleaned, leaked

    # POSIX home dirs (/home/<name>, /Users/<name>) must fold to basename too.
    cleaned = sanitize_text("/home/alice/secret/proj/a.py and /Users/bob/Library/logs/x.log ok")
    assert cleaned == r"<本地路径>\a.py and <本地路径>\x.log ok"
    for leaked in ("alice", "bob", "secret", "proj", "Library", "logs", "/home/", "/Users/"):
        assert leaked not in cleaned, leaked

    # Forward-slash Windows paths.
    cleaned = sanitize_text("C:/Users/alice/Desktop/proj/a.log")
    assert cleaned == r"<本地路径>\a.log"
    for leaked in ("alice", "Users", "Desktop", "proj"):
        assert leaked not in cleaned, leaked

    # Quoted paths may contain spaces (ASCII and full-width quotes, single quotes).
    for raw, expected in (
        (r'"C:\Users\alice\My Documents\私密 项目\report.docx"', r'"<本地路径>\report.docx"'),
        (r"'C:\Users\alice\My Documents\私密 项目\report.docx'", r"'<本地路径>\report.docx'"),
        ("“C:\\Users\\alice\\My Documents\\私密 项目\\report.docx”", "“<本地路径>\\report.docx”"),
        (
            "“位于C:\\Users\\alice\\My Documents\\私密 项目\\report.docx”无法打开",
            "“位于<本地路径>\\report.docx”无法打开",
        ),
        ('"/home/alice/My Documents/secret/report.docx"', r'"<本地路径>\report.docx"'),
        (r"\\fileserver\机密共享\dept\report.xlsx", r"<网络路径>\report.xlsx"),
    ):
        cleaned = sanitize_text(raw)
        assert cleaned == expected, raw
        for leaked in ("alice", "Users", "My Documents", "私密", "secret", "home", "fileserver", "机密共享", "dept"):
            assert leaked not in cleaned, (raw, leaked)

    # A path that stops at the user directory must not leak the account name either.
    for raw in (r"C:\Users\alice", "/home/bob", "/Users/carol", r"C:\Users\alice\\"):
        cleaned = sanitize_text(raw)
        assert cleaned == r"<本地路径>\<用户>", raw

    # Surrounding punctuation / Chinese text must be preserved.
    assert sanitize_text(r"日志在 D:\logs\secret\app.log。请查看") == r"日志在 <本地路径>\app.log。请查看"
    assert sanitize_text(r"（E:\data\secret\file.bin）") == r"（<本地路径>\file.bin）"

    # URLs and ordinary slash text must not be mistaken for local paths.
    for untouched in (
        "https://example.com/a/b/c",
        "http://127.0.0.1:8080/api/v1/feedback",
        "https://example.com/home/alice/profile",
        "CI/CD and/or 中文/标点 /api/v1/x",
    ):
        assert sanitize_text(untouched) == untouched, untouched


def test_sanitize_text_extra_secrets_and_truncation() -> None:
    text = sanitize_text("my appsecret-value-1234 here", extra_secrets=["appsecret-value-1234"])
    assert "appsecret-value-1234" not in text
    assert "***" in text
    assert sanitize_text("abcdefgh", max_len=5).endswith("…")
    assert len(sanitize_text("abcdefgh", max_len=5)) <= 5


def test_sanitize_environment_whitelist() -> None:
    cleaned = sanitize_environment(
        {"gpu": "RTX 5060", "vram_gb": 8, "hostname": "SECRET-PC", "username": "alice", "data_dir": "C:\\x"}
    )
    assert cleaned == {"gpu": "RTX 5060", "vram_gb": 8}


def test_collect_log_tail_reads_and_sanitizes(tmp_path: Path) -> None:
    assert collect_log_tail(tmp_path) == ""
    (tmp_path / "app.log").write_text("\n".join([f"line {i} token=abc123456789" for i in range(100)]), encoding="utf-8")
    tail = collect_log_tail(tmp_path, max_lines=10)
    assert len(tail.splitlines()) == 10
    assert "abc123456789" not in tail
    assert "line 99" in tail


def test_service_preview_and_submit_share_path_safe_sanitizer(tmp_path: Path) -> None:
    service = _local_service(tmp_path)
    try:
        payload = _submission(
            description=(
                r"崩溃文件位于 C:\Users\张三\Desktop\私密项目\合同.docx 无法打开，"
                r"日志在 /home/alice/secret/proj/a.py，另见 D:\models\qwen.gguf"
            )
        )
        preview = service.preview(payload)
        preview_text = preview["payload"]["description"]
        assert r"<本地路径>\合同.docx" in preview_text
        assert r"<本地路径>\a.py" in preview_text
        assert r"<本地路径>\qwen.gguf" in preview_text
        for leaked in ("张三", "Desktop", "私密项目", "alice", "secret", "proj", "models"):
            assert leaked not in preview_text, leaked

        submitted = service.submit(payload)
        ticket = service.get_ticket(submitted["ticket"])
        assert ticket is not None
        stored_text = ticket["description"]
        assert stored_text == preview_text
        for leaked in ("张三", "Desktop", "私密项目", "alice", "secret", "proj", "models"):
            assert leaked not in stored_text, leaked
    finally:
        service.close()


# ------------------------------------------------------------------- models
def test_normalize_submission_validates_and_sanitizes() -> None:
    with pytest.raises(FeedbackValidationError):
        normalize_submission({"type": "bug", "title": "短", "description": "足够长的描述内容"})
    with pytest.raises(FeedbackValidationError):
        normalize_submission({"type": "bug", "title": "标题足够长", "description": "短"})
    with pytest.raises(FeedbackValidationError):
        normalize_submission({"type": "nonsense", "title": "标题足够长", "description": "足够长的描述内容"})

    record = normalize_submission(
        {
            "type": "问题",
            "title": "模型下载失败 sk-abcdefghijklmnop1234",
            "description": "下载到一半报错，路径 D:\\models\\demo.gguf，联系 alice@example.com",
            "repro_steps": "1. 点下载",
            "allow_contact": "false",
            "contact": "13812345678",
            "attachments": [
                {"name": "C:\\Users\\alice\\shot.png", "size": 100},
                {"name": "../../evil.exe", "size": 10},
                {"name": "log.txt", "size": 10**12},
                "report.zip",
                "a.png",
                "b.png",
            ],
            "environment": {"gpu": "RTX 5060", "hostname": "SECRET"},
        }
    )
    assert record["type"] == "bug"
    assert "sk-abcdefghijklmnop1234" not in record["title"]
    assert "alice@example.com" not in record["description"]
    assert record["allow_contact"] is False
    assert record["contact"] == ""
    assert record["attachments"] == [
        {"name": "shot.png", "size": 100},
        {"name": "report.zip", "size": 0},
        {"name": "a.png", "size": 0},
    ]
    assert record["environment"] == {"gpu": "RTX 5060"}


def test_status_and_type_helpers() -> None:
    assert normalize_status("done") == "fixed"
    assert normalize_status("WONTFIX") == "declined"
    with pytest.raises(FeedbackValidationError):
        normalize_status("???")
    assert status_label("pending") == "待处理"
    assert status_label("nope") == "未知状态"
    assert type_label("bug") == "问题/Bug"


# -------------------------------------------------------------------- store
def _submission(title: str = "下载模型一直失败", **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "bug",
        "title": title,
        "description": "点击下载后进度停在 0%，等待十分钟也没有变化，重启软件依旧。",
        "repro_steps": "1. 打开模型下载\n2. 点击下载",
        "expected": "开始下载",
        "actual": "一直显示等待中",
    }
    payload.update(extra)
    return payload


def test_store_tickets_events_and_triage(tmp_path: Path) -> None:
    clock = _Clock()
    store = FeedbackStore(tmp_path / "feedback.db", clock=clock)
    try:
        saved = store.add_feedback(
            {**normalize_submission(_submission()), "ticket": "FB-20261226-AAAAAA", "content_hash": "h1"}
        )
        assert saved["ticket"] == "FB-20261226-AAAAAA"
        assert saved["status"] == "pending"
        assert saved["status_label"] == "待处理"
        assert [e["kind"] for e in saved["events"]] == ["created"]

        store.add_feedback({**normalize_submission(_submission("启动后界面一片空白")), "ticket": "FB-20261226-BBBBBB"})
        assert store.count_by_status() == {"pending": 2}
        assert len(store.list_feedback()) == 2
        assert [r["ticket"] for r in store.list_feedback(query="空白")] == ["FB-20261226-BBBBBB"]

        updated = store.set_status("FB-20261226-AAAAAA", "fixed", note="已修复下载重试", fix_version="v0.22.0")
        assert updated["status"] == "fixed"
        assert updated["fix_version"] == "v0.22.0"
        assert [e["kind"] for e in updated["events"]] == ["created", "status"]
        assert updated["events"][-1]["to_status_label"] == "已修复"
        with pytest.raises(FeedbackError):
            store.set_status("FB-404", "fixed")

        store.set_triage(
            "FB-20261226-BBBBBB", {"priority": "P1", "value_score": 81}, priority="P1", value_score=81.0, module="ui"
        )
        record = store.get_feedback("FB-20261226-BBBBBB")
        assert record is not None
        assert record["priority"] == "P1"
        assert record["priority_label"] == "P1 高"
        assert record["triage"]["value_score"] == 81
        assert record["module"] == "ui"

        merged = store.merge_duplicate("FB-20261226-BBBBBB", "FB-20261226-AAAAAA")
        assert merged["status"] == "duplicate"
        assert merged["merged_into"] == "FB-20261226-AAAAAA"
        assert merged["events"][-1]["kind"] == "merged"
        with pytest.raises(FeedbackValidationError):
            store.merge_duplicate("FB-20261226-AAAAAA", "FB-20261226-AAAAAA")
        assert len(store.all_records()) == 2
    finally:
        store.close()


def test_store_accounts_and_tokens(tmp_path: Path) -> None:
    clock = _Clock()
    store = FeedbackStore(tmp_path / "feedback.db", clock=clock)
    try:
        account = store.upsert_account("qq", "OPENID-1", display_name="小明", avatar="http://a/b.png")
        again = store.upsert_account("qq", "OPENID-1", display_name="小明2")
        assert again["id"] == account["id"]
        assert again["display_name"] == "小明2"
        assert len(store.list_accounts()) == 1

        binding = store.create_token("binding", account["id"], 120, state="st-1")
        assert binding.startswith("fbk_")
        row = store.find_token(binding, "binding")
        assert row is not None and row["state"] == "st-1"
        consumed = store.consume_token(binding, "binding")
        assert consumed is not None and consumed["account_id"] == account["id"]
        assert store.consume_token(binding, "binding") is None  # single use

        expired = store.create_token("session", account["id"], 60)
        assert store.find_token(expired, "session") is not None
        clock.advance(61)
        assert store.find_token(expired, "session") is None
        assert store.account_for_token(expired) is None

        session = store.create_token("session", account["id"], 3600)
        assert store.account_for_token(session)["id"] == account["id"]
        assert store.revoke_tokens(account["id"], kind="session") >= 1
        assert store.account_for_token(session) is None
    finally:
        store.close()


# ------------------------------------------------------------------ service
def _local_service(tmp_path: Path, **kwargs: Any) -> FeedbackService:
    return FeedbackService(
        tmp_path,
        environment_provider=lambda: {"gpu": "RTX 5060", "vram_gb": 8, "hostname": "NOPE"},
        **kwargs,
    )


def test_service_local_submit_list_status(tmp_path: Path) -> None:
    service = _local_service(tmp_path)
    try:
        cfg = service.public_config()
        assert cfg["backend"] == "local" and cfg["remote_configured"] is False

        preview = service.preview(_submission())
        assert preview["backend"] == "local"
        assert preview["will_send_to"] == "本机数据库"
        env = preview["payload"]["environment"]
        assert env["gpu"] == "RTX 5060"
        assert env["vram_gb"] == 8
        assert "hostname" not in env
        assert env["app_version"] == preview["payload"]["app_version"]

        submitted = service.submit(preview["payload"])
        assert submitted["queued"] is False
        assert submitted["mode"] == "local"
        assert submitted["ticket"].startswith("FB-")
        assert submitted["status"] == "pending"

        listing = service.list_tickets()
        assert listing["total"] == 1
        assert listing["items"][0]["ticket"] == submitted["ticket"]
        assert listing["counts"] == {"pending": 1}
        assert "lookup_token_hash" not in listing["items"][0]

        ticket = service.get_ticket(submitted["ticket"])
        assert len(ticket["events"]) == 1
        assert "lookup_token_hash" not in ticket

        updated = service.set_status(submitted["ticket"], "confirmed", note="收到，正在复现")
        assert updated["status"] == "confirmed"
        assert "lookup_token_hash" not in updated
        assert len(updated["events"]) == 2

        with pytest.raises(FeedbackError):
            service.get_ticket("FB-404")
    finally:
        service.close()


def test_service_config_validation(tmp_path: Path) -> None:
    service = _local_service(tmp_path)
    try:
        with pytest.raises(FeedbackValidationError):
            service.update_config({"backend": "cloud"})
        with pytest.raises(FeedbackValidationError):
            service.update_config({"backend": "remote", "remote_url": ""})
        with pytest.raises(FeedbackValidationError):
            service.update_config({"remote_url": "http://example.com"})
        with pytest.raises(FeedbackValidationError):
            service.update_config({"remote_url": "https://user:pass@example.com"})
        with pytest.raises(FeedbackValidationError):
            service.update_config({"timeout_seconds": 99})
        with pytest.raises(FeedbackValidationError):
            service.update_config({"log_lines": 5})
        with pytest.raises(FeedbackValidationError):
            service.update_config({"unknown_key": 1})

        cfg = service.update_config(
            {
                "backend": "remote",
                "remote_url": "https://feedback.example.com/",
                "timeout_seconds": 12,
                "log_lines": 30,
                "contact": "a@b.com",
            }
        )
        assert cfg["backend"] == "remote"
        assert cfg["remote_url"] == "https://feedback.example.com"
        assert cfg["timeout_seconds"] == 12
        assert cfg["log_lines"] == 30
        assert cfg["remote_configured"] is True
        cfg = service.update_config({"backend": "local"})
        assert cfg["backend"] == "local"
    finally:
        service.close()


def test_service_remote_submit_falls_back_to_outbox_and_flushes(tmp_path: Path) -> None:
    state = {"fail": True}
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if state["fail"]:
            raise httpx.ConnectError("refused", request=request)
        if request.url.path == "/api/v1/feedback/submit":
            body = json.loads(request.content)
            assert body["lookup_token"].startswith("lk_")
            return httpx.Response(
                200, json={"ticket": "FB-20261226-REMOTE", "status": "pending", "created_at": "2026-12-26T09:00:00Z"}
            )
        if request.url.path == "/api/v1/feedback/status":
            item = {
                "ticket": "FB-20261226-REMOTE",
                "status": "fixed",
                "fix_version": "v0.22.0",
                "updated_at": "2026-12-26T10:00:00Z",
            }
            return httpx.Response(200, json={"items": [item]})
        return httpx.Response(404, json={"detail": "not found"})

    service = _local_service(tmp_path, transport=httpx.MockTransport(handler))
    try:
        service.update_config({"backend": "remote", "remote_url": "https://feedback.example.com"})
        result = service.submit(_submission())
        assert result["queued"] is True
        assert result["ticket"] is None
        assert "无法连接" in result["error"]
        listing = service.list_tickets()
        assert listing["outbox_count"] == 1
        assert listing["total"] == 0
        assert listing["outbox"][0]["title"] == "下载模型一直失败"

        # Still offline: flush keeps the item.
        flushed = service.flush_outbox()
        assert flushed["sent"] == 0 and flushed["remaining"] == 1 and flushed["errors"]

        state["fail"] = False
        sync = service.sync()
        assert sync["flushed"]["sent"] == 1
        assert sync["flushed"]["remaining"] == 0
        listing = service.list_tickets()
        assert listing["outbox_count"] == 0
        assert listing["items"][0]["ticket"] == "FB-20261226-REMOTE"
        assert sync["refreshed"] == 1
        assert service.get_ticket("FB-20261226-REMOTE")["status"] == "fixed"
        assert service.get_ticket("FB-20261226-REMOTE")["fix_version"] == "v0.22.0"
        assert "POST /api/v1/feedback/submit" in calls and "POST /api/v1/feedback/status" in calls
    finally:
        service.close()


def test_service_oauth_requires_remote_and_completes_loopback_flow(tmp_path: Path) -> None:
    service = _local_service(tmp_path)
    try:
        with pytest.raises(FeedbackError) as excinfo:
            service.oauth_start("qq")
        assert "尚未配置自建反馈服务" in str(excinfo.value)
        with pytest.raises(FeedbackError):
            service.oauth_start("weibo")
    finally:
        service.close()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/feedback/oauth/exchange":
            body = json.loads(request.content)
            assert body["code"] == "auth-code-1"
            assert body["state"] == state_holder["value"]
            return httpx.Response(
                200,
                json={
                    "account_token": "fbs_token_123456789",
                    "provider": "qq",
                    "display_name": "小明",
                    "bound_at": "2026-12-26T09:10:00Z",
                },
            )
        return httpx.Response(404)

    state_holder: dict[str, str] = {}
    service2 = _local_service(tmp_path, transport=httpx.MockTransport(handler))
    try:
        service2.update_config({"backend": "remote", "remote_url": "https://feedback.example.com"})
        started = service2.oauth_start("qq")
        assert started["auth_url"].startswith("https://feedback.example.com/api/v1/feedback/oauth/qq/start?state=")
        assert started["redirect_uri"].startswith("http://127.0.0.1:")
        state_holder["value"] = started["state"]
        assert service2.oauth_poll(started["state"])["status"] == "waiting"

        callback = f"{started['redirect_uri']}?code=auth-code-1&state={started['state']}"
        with httpx.Client(timeout=5.0, trust_env=False) as client:
            response = client.get(callback)
        assert response.status_code == 200
        deadline = time.time() + 5.0
        poll: dict[str, Any] = {"status": "waiting"}
        while time.time() < deadline:
            poll = service2.oauth_poll(started["state"])
            if poll["status"] != "waiting":
                break
            time.sleep(0.05)
        assert poll["status"] == "done", poll
        account = service2.account_status()
        assert account["bound"] is True and account["provider"] == "qq" and account["display_name"] == "小明"
        assert "fbs_token_123456789" not in json.dumps(account)
        stored = json.loads((tmp_path / "feedback_account.json").read_text(encoding="utf-8"))
        assert stored["account_token"] == "fbs_token_123456789"
        assert service2.unbind_account()["bound"] is False
        assert service2.account_status()["bound"] is False
    finally:
        service2.close()


def test_service_llm_config_env_override_and_mask(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = _local_service(tmp_path)
    try:
        assert service.llm_config()["enabled"] is False
        with pytest.raises(FeedbackValidationError):
            service.update_llm_config({"base_url": "ftp://bad"})
        with pytest.raises(FeedbackError):
            service.triage(use_llm=True)
        monkeypatch.setenv("LAH_FEEDBACK_LLM_BASE_URL", "https://llm.example.com/v1")
        monkeypatch.setenv("LAH_FEEDBACK_LLM_MODEL", "test-model")
        monkeypatch.setenv("LAH_FEEDBACK_LLM_API_KEY", "sk-secret-123456789")
        cfg = service.llm_config()
        assert cfg["enabled"] is True
        assert cfg["base_url"] == "https://llm.example.com/v1"
        assert cfg["model"] == "test-model"
        assert "sk-secret-123456789" not in json.dumps(cfg)
        assert cfg["api_key_masked"].startswith("sk-")
    finally:
        service.close()
