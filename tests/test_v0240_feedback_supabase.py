"""v0.24.0 — Supabase 反馈后端：公开 key 校验、请求构造、幂等与 SQL 迁移静态断言。

全部离线运行：通过 ``httpx.MockTransport`` 拦截请求，不连接真实 Supabase，
不打印、不落盘任何密钥值。
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from local_ai_hub.feedback.models import FeedbackError, FeedbackValidationError
from local_ai_hub.feedback.supabase_backend import (
    ATTACHMENTS_TABLE,
    FEEDBACK_BUCKET,
    FEEDBACK_TABLE,
    STATUS_RPC,
    SupabaseFeedbackClient,
    assert_public_key,
)

PROJECT_URL = "https://demo.supabase.co"
PUBLIC_KEY = "sb_publishable_abcdef1234567890"


def _jwt(role: str, *, secret: bool = False) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    payload_obj: dict[str, Any] = {"role": role}
    if secret:
        payload_obj["role"] = "service_role"
    payload = base64.urlsafe_b64encode(json.dumps(payload_obj).encode()).rstrip(b"=").decode()
    return f"{header}.{payload}.sig"


def _ok_transport() -> httpx.MockTransport:
    return httpx.MockTransport(lambda req: httpx.Response(200, json={}))


def _status_transport(status: int) -> httpx.MockTransport:
    return httpx.MockTransport(lambda req: httpx.Response(status))


def _client(transport: httpx.MockTransport) -> SupabaseFeedbackClient:
    return SupabaseFeedbackClient(PROJECT_URL, PUBLIC_KEY, transport=transport)


def _handler(calls: list[dict[str, Any]], *, status: int = 200, body: Any = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(
            {
                "method": request.method,
                "path": request.url.path,
                "headers": dict(request.headers),
                "body": request.content,
            }
        )
        return httpx.Response(status, json=body if body is not None else {})

    return httpx.MockTransport(handler)


# --------------------------------------------------------------- key 校验
def test_public_key_opaque_uses_apikey_only() -> None:
    calls: list[dict[str, Any]] = []
    client = SupabaseFeedbackClient(PROJECT_URL, PUBLIC_KEY, transport=_handler(calls))
    try:
        client.health()
    finally:
        client.close()
    probe = calls[0]
    assert probe["method"] == "POST"
    assert probe["path"] == "/rest/v1/rpc/feedback_status"
    body = json.loads(probe["body"].decode("utf-8"))
    assert body["p_ticket"].startswith("FB-")
    assert body["p_token_hash"] == "0" * 64
    headers = probe["headers"]
    assert headers["apikey"] == PUBLIC_KEY
    assert "authorization" not in headers


def test_public_key_legacy_jwt_sends_bearer() -> None:
    calls: list[dict[str, Any]] = []
    jwt_key = _jwt("anon")
    client = SupabaseFeedbackClient(PROJECT_URL, jwt_key, transport=_handler(calls))
    try:
        client.health()
    finally:
        client.close()
    headers = calls[0]["headers"]
    assert calls[0]["path"] == "/rest/v1/rpc/feedback_status"
    assert headers["apikey"] == jwt_key
    assert headers["authorization"] == f"Bearer {jwt_key}"


@pytest.mark.parametrize(
    "bad_key",
    [
        "sb_secret_abcdef123456",
        "service_role",
        _jwt("service_role"),
        "sb_publishable_x_service_role",
    ],
)
def test_secret_keys_rejected(bad_key: str) -> None:
    with pytest.raises(FeedbackValidationError, match="anon / publishable"):
        assert_public_key(bad_key)
    with pytest.raises(FeedbackValidationError, match="anon / publishable"):
        SupabaseFeedbackClient(PROJECT_URL, bad_key, transport=_ok_transport())


def test_empty_key_rejected() -> None:
    with pytest.raises(FeedbackValidationError, match="不能为空"):
        assert_public_key("")


def test_non_localhost_http_url_rejected() -> None:
    with pytest.raises(FeedbackValidationError, match="地址无效"):
        SupabaseFeedbackClient("http://example.com", PUBLIC_KEY, transport=_ok_transport())


# ------------------------------------------------------------- attachments
def test_upload_attachment_builds_path_headers_and_succeeds() -> None:
    calls: list[dict[str, Any]] = []
    client = SupabaseFeedbackClient(PROJECT_URL, PUBLIC_KEY, transport=_handler(calls, status=201))
    data = b"hello-log"
    try:
        path = client.upload_attachment("FB-20261227-A1B2C3", 0, "应用 日志.log", data, "text/plain", "a" * 64)
    finally:
        client.close()
    assert path.startswith("FB-20261227-A1B2C3/")
    call = calls[0]
    assert call["method"] == "POST"
    assert call["path"].startswith(f"/storage/v1/object/{FEEDBACK_BUCKET}/")
    assert call["headers"]["content-type"] == "text/plain"
    assert call["headers"]["x-upsert"] == "false"
    assert call["headers"]["cache-control"] == "no-store"
    assert call["body"] == data


def test_upload_attachment_409_is_idempotent_success() -> None:
    calls: list[dict[str, Any]] = []
    transport = httpx.MockTransport(lambda req: httpx.Response(409, json={"detail": "duplicate"}))
    client = SupabaseFeedbackClient(PROJECT_URL, PUBLIC_KEY, transport=transport)
    try:
        path = client.upload_attachment("FB-20261227-A1B2C3", 1, "shot.png", b"\x89PNG", "image/png", "b" * 64)
    finally:
        client.close()
    assert path.startswith("FB-20261227-A1B2C3/")
    assert calls == []


def test_upload_attachment_413_and_500_chinese_errors() -> None:
    client = _client(_status_transport(413))
    try:
        with pytest.raises(FeedbackError, match="10MB"):
            client.upload_attachment("FB-20261227-A1B2C3", 0, "big.log", b"x", "text/plain", "c" * 64)
    finally:
        client.close()

    client = _client(_status_transport(500))
    try:
        with pytest.raises(FeedbackError, match="HTTP 500"):
            client.upload_attachment("FB-20261227-A1B2C3", 0, "big.log", b"x", "text/plain", "c" * 64)
    finally:
        client.close()


# ------------------------------------------------------------------ records
def test_insert_feedback_sends_clean_row_and_409_is_idempotent() -> None:
    calls: list[dict[str, Any]] = []
    client = SupabaseFeedbackClient(PROJECT_URL, PUBLIC_KEY, transport=_handler(calls, status=201))
    row = {
        "ticket": "FB-20261227-A1B2C3",
        "lookup_token_hash": "d" * 64,
        "type": "bug",
        "title": "标题足够长",
        "description": "描述内容足够长，用于通过校验。",
        "attachments": [{"name": "a.log", "size": 9, "content_b64": "c29tZSBkYXRh"}],
        "lookup_token": "lk-plain-token-must-not-leave",
    }
    try:
        client.insert_feedback(row)
    finally:
        client.close()
    body = json.loads(calls[0]["body"])
    assert calls[0]["path"] == f"/rest/v1/{FEEDBACK_TABLE}"
    assert "content_b64" not in json.dumps(body)
    assert "lookup_token" not in body
    assert body["lookup_token_hash"] == "d" * 64

    client = _client(_status_transport(409))
    try:
        client.insert_feedback({"ticket": "FB-20261227-A1B2C3", "lookup_token_hash": "e" * 64})
    finally:
        client.close()


def test_insert_attachments_batch() -> None:
    calls: list[dict[str, Any]] = []
    client = SupabaseFeedbackClient(PROJECT_URL, PUBLIC_KEY, transport=_handler(calls, status=201))
    rows = [
        {"ticket": "FB-20261227-A1B2C3", "idx": 0, "name": "a.log", "size_bytes": 9, "mime": "text/plain"},
        {"ticket": "FB-20261227-A1B2C3", "idx": 1, "name": "shot.png", "size_bytes": 4, "mime": "image/png"},
    ]
    try:
        client.insert_attachments(rows)
    finally:
        client.close()
    body = json.loads(calls[0]["body"])
    assert calls[0]["path"] == f"/rest/v1/{ATTACHMENTS_TABLE}"
    assert len(body) == 2

    client = SupabaseFeedbackClient(PROJECT_URL, PUBLIC_KEY, transport=_handler(calls))
    try:
        client.insert_attachments([])
    finally:
        client.close()
    assert len(calls) == 1  # 空列表不发起请求


def test_fetch_status_rpc_body_and_parsing() -> None:
    calls: list[dict[str, Any]] = []
    row = {"ticket": "FB-20261227-A1B2C3", "status": "fixed", "fix_version": "v0.24.0"}
    client = SupabaseFeedbackClient(PROJECT_URL, PUBLIC_KEY, transport=_handler(calls, body=[row]))
    try:
        result = client.fetch_status("FB-20261227-A1B2C3", "f" * 64)
    finally:
        client.close()
    assert result == row
    body = json.loads(calls[0]["body"])
    assert calls[0]["path"] == f"/rest/v1/rpc/{STATUS_RPC}"
    assert body == {"p_ticket": "FB-20261227-A1B2C3", "p_token_hash": "f" * 64}

    client = SupabaseFeedbackClient(PROJECT_URL, PUBLIC_KEY, transport=_handler(calls, body=[]))
    try:
        assert client.fetch_status("FB-20261227-A1B2C3", "f" * 64) is None
    finally:
        client.close()

    client = _client(_status_transport(500))
    try:
        with pytest.raises(FeedbackError, match="HTTP 500"):
            client.fetch_status("FB-20261227-A1B2C3", "f" * 64)
    finally:
        client.close()


# ------------------------------------------------------------------- health
def test_health_probes_status_rpc_not_table_select() -> None:
    calls: list[dict[str, Any]] = []
    client = SupabaseFeedbackClient(PROJECT_URL, PUBLIC_KEY, transport=_handler(calls, body=[]))
    try:
        ok = client.health()
    finally:
        client.close()
    assert ok["ok"] is True
    assert "已就绪" in ok["message"]
    probe = calls[0]
    assert probe["method"] == "POST"
    assert probe["path"] == f"/rest/v1/rpc/{STATUS_RPC}"
    # 迁移撤销了 anon 对 feedback 表的 SELECT：健康探针绝不能直接查表。
    assert f"/rest/v1/{FEEDBACK_TABLE}" not in probe["path"]
    body = json.loads(probe["body"].decode("utf-8"))
    assert body == {"p_ticket": "FB-00000000-000000", "p_token_hash": "0" * 64}


def test_health_404_pgrst202_401_and_bad_body() -> None:
    client = _client(_status_transport(404))
    try:
        missing = client.health()
    finally:
        client.close()
    assert missing["ok"] is False
    assert "20261227_feedback.sql" in missing["message"]

    # PostgREST 找不到 feedback_status 函数时返回 PGRST202（可能带 404 或 400）。
    pgrst202 = httpx.MockTransport(
        lambda req: httpx.Response(
            400,
            json={"code": "PGRST202", "message": "Could not find the function public.feedback_status"},
        )
    )
    client = _client(pgrst202)
    try:
        missing = client.health()
    finally:
        client.close()
    assert missing["ok"] is False
    assert "20261227_feedback.sql" in missing["message"]

    client = _client(_status_transport(401))
    try:
        denied = client.health()
    finally:
        client.close()
    assert denied["ok"] is False
    assert "401" in denied["message"]
    assert "feedback_status" in denied["message"]

    bad_json = httpx.MockTransport(lambda req: httpx.Response(200, content=b"<html>not json</html>"))
    client = _client(bad_json)
    try:
        broken = client.health()
    finally:
        client.close()
    assert broken["ok"] is False
    assert "无法解析" in broken["message"]


def test_remote_health_only_probes_supabase_when_selected(tmp_path: Path) -> None:
    """应用 settings 里带着 Supabase 凭据（目录同步用）时，remote 后端仍须测自己的地址。"""

    from local_ai_hub.feedback.service import FeedbackService

    service = FeedbackService(tmp_path)
    try:
        service.update_config(
            {
                "backend": "remote",
                "remote_url": "https://127.0.0.1:9",
                "timeout_seconds": 2,
                "supabase_url": PROJECT_URL,
                "supabase_anon_key": PUBLIC_KEY,
            }
        )
        result = service.remote_health()
        assert result["ok"] is False
        assert "无法连接" in result["message"]
        assert "Supabase" not in result["message"]
    finally:
        service.close()


# ------------------------------------------------------------- SQL 迁移
def test_sql_migration_static_contract() -> None:
    sql_path = Path(__file__).resolve().parent.parent / "supabase" / "migrations" / "20261227_feedback.sql"
    sql = sql_path.read_text(encoding="utf-8")
    assert "create table if not exists public.feedback" in sql
    assert "create table if not exists public.feedback_attachments" in sql
    assert "enable row level security" in sql
    assert "on delete cascade" in sql
    assert "for insert" in sql
    # 匿名端不允许读 / 改 / 删。
    assert "for select" not in sql
    assert "for update" not in sql
    assert "for delete" not in sql
    assert "storage.buckets" in sql
    assert "file_size_limit" in sql
    assert "allowed_mime_types" in sql
    assert "feedback_status" in sql
    assert "security definer" in sql
    assert "grant execute" in sql
    assert "revoke all on function public.feedback_status" in sql
    assert "lookup_token_hash ~ '^[0-9a-f]{64}$'" in sql
