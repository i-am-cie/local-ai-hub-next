"""v0.25.0 feedback center security hardening tests.

Offline only: the self-hosted feedback server is backed by an in-memory / tmp
SQLite store, OAuth and Supabase calls are stubbed, and no real network request
leaves the machine. Covers: lookup_token validation, unified 404, per-IP rate
limiting (trust_proxy), query-side limiter, streamed body size caps, ticket id
entropy, sanitizer additions, Supabase public-key role check, column whitelists
and the SQLite busy_timeout / ACL baseline.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_hub.feedback.models import FeedbackValidationError, hash_token, new_ticket_id
from local_ai_hub.feedback.oauth import OAuthConfig
from local_ai_hub.feedback.sanitize import sanitize_text
from local_ai_hub.feedback.server import FeedbackServerConfig, _SlidingWindowLimiter, create_feedback_app
from local_ai_hub.feedback.store import FeedbackStore
from local_ai_hub.feedback.supabase_backend import SupabaseFeedbackClient, assert_public_key


# --------------------------------------------------------------------- helpers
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
) -> tuple[FeedbackStore, TestClient]:
    feedback_store = store or FeedbackStore(tmp_path / "feedback.db")
    config = FeedbackServerConfig(admin_token="admin-123", state_secret="state-secret-123", **config_overrides)
    app = create_feedback_app(feedback_store, config)
    return feedback_store, TestClient(app)


def _jwt(role: str | None) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    payload_obj: dict[str, Any] = {"sub": "public-user"} if role is None else {"role": role}
    payload = base64.urlsafe_b64encode(json.dumps(payload_obj).encode()).rstrip(b"=").decode()
    return f"{header}.{payload}.sig"


# ----------------------------------------------------------------- ticket id
def test_ticket_id_uses_eight_hex_chars() -> None:
    ticket = new_ticket_id()
    assert ticket.startswith("FB-")
    suffix = ticket.rsplit("-", 1)[1]
    assert len(suffix) == 8
    assert all(ch in "0123456789ABCDEF" for ch in suffix)


# ------------------------------------------------------- lookup_token submit
def test_submit_rejects_missing_or_invalid_lookup_token(tmp_path: Path) -> None:
    _, client = _build(tmp_path)

    missing = client.post("/api/v1/feedback/submit", json={k: v for k, v in _payload().items() if k != "lookup_token"})
    assert missing.status_code == 422
    assert "lookup_token" in missing.json()["detail"]

    not_a_string = client.post("/api/v1/feedback/submit", json=_payload(lookup_token=12345))
    assert not_a_string.status_code == 422

    too_short = client.post("/api/v1/feedback/submit", json=_payload(lookup_token="lk-x"))
    assert too_short.status_code == 422

    spaced = client.post("/api/v1/feedback/submit", json=_payload(lookup_token="lk_secret abcdef123456"))
    assert spaced.status_code == 422

    too_long = client.post("/api/v1/feedback/submit", json=_payload(lookup_token="a" * 129))
    assert too_long.status_code == 422

    # Boundary lengths are accepted.
    short_ok = client.post("/api/v1/feedback/submit", json=_payload(lookup_token="a" * 16))
    assert short_ok.status_code == 200
    long_ok = client.post("/api/v1/feedback/submit", json=_payload(lookup_token="b" * 128))
    assert long_ok.status_code == 200


def test_submit_stores_hash_and_rejects_empty_hash_record(tmp_path: Path) -> None:
    store, client = _build(tmp_path)
    token = "lk_secret-abcdef123456"
    resp = client.post("/api/v1/feedback/submit", json=_payload(lookup_token=token))
    assert resp.status_code == 200
    ticket = resp.json()["ticket"]

    record = store.get_feedback(ticket)
    assert record is not None
    assert record["lookup_token_hash"] == hash_token(token)

    # A legacy / imported record with an empty hash must never be exposed.
    legacy = store.add_feedback(
        {
            **{k: v for k, v in _payload().items() if k != "lookup_token"},
            "ticket": "FB-20261226-LEGACY00",
            "lookup_token_hash": "",
        }
    )
    status = client.post(
        "/api/v1/feedback/status", json={"tickets": [{"ticket": legacy["ticket"], "lookup_token": token}]}
    )
    assert status.status_code == 200
    assert status.json()["items"] == []

    detail = client.get(f"/api/v1/feedback/{legacy['ticket']}", headers={"X-Lookup-Token": token})
    assert detail.status_code == 404


# --------------------------------------------------------- unified 404 route
def test_get_ticket_unknown_or_wrong_token_share_404(tmp_path: Path) -> None:
    _, client = _build(tmp_path)
    token = "lk_secret-abcdef123456"
    ticket = client.post("/api/v1/feedback/submit", json=_payload(lookup_token=token)).json()["ticket"]

    wrong = client.get(f"/api/v1/feedback/{ticket}", headers={"X-Lookup-Token": "lk_secret-abcdef654321"})
    assert wrong.status_code == 404
    assert wrong.json()["detail"] == "未找到反馈工单或查询令牌无效"

    unknown = client.get("/api/v1/feedback/FB-20261226-00000000", headers={"X-Lookup-Token": token})
    assert unknown.status_code == 404
    assert unknown.json()["detail"] == "未找到反馈工单或查询令牌无效"


# --------------------------------------------------------------- IP / limits
def test_trust_proxy_forwarded_ip_is_used_for_submit_limit(tmp_path: Path) -> None:
    store = FeedbackStore(":memory:")
    _, client = _build(tmp_path, store=store, rate_limit_max=1, rate_limit_window_seconds=600, trust_proxy=True)

    first = client.post("/api/v1/feedback/submit", json=_payload(), headers={"X-Forwarded-For": "203.0.113.10"})
    assert first.status_code == 200
    same = client.post("/api/v1/feedback/submit", json=_payload(), headers={"X-Forwarded-For": "203.0.113.10"})
    assert same.status_code == 429
    other = client.post("/api/v1/feedback/submit", json=_payload(), headers={"X-Forwarded-For": "203.0.113.11"})
    assert other.status_code == 200

    # Without trust_proxy the spoofable header is ignored; the direct peer
    # bucket is shared.
    _, plain = _build(tmp_path, store=store, rate_limit_max=1, trust_proxy=False)
    plain.post("/api/v1/feedback/submit", json=_payload())
    second = plain.post("/api/v1/feedback/submit", json=_payload(), headers={"X-Forwarded-For": "203.0.113.20"})
    assert second.status_code == 429


def test_from_env_parses_trust_proxy_flag() -> None:
    for value in ("1", "true", "yes", "on"):
        cfg = FeedbackServerConfig.from_env({"LAH_FEEDBACK_TRUST_PROXY": value})
        assert cfg.trust_proxy is True, value
    for value in ("0", "false", "no", "off", ""):
        cfg = FeedbackServerConfig.from_env({"LAH_FEEDBACK_TRUST_PROXY": value})
        assert cfg.trust_proxy is False, value


def test_query_routes_are_rate_limited(tmp_path: Path) -> None:
    _, client = _build(tmp_path)
    # Tighten the query limiter for the test instead of burning 120+ requests.
    client.app.state.feedback_query_limiter = _SlidingWindowLimiter(1, 600, db_path="")

    probes = [
        ("POST", "/api/v1/feedback/status", {"tickets": []}),
        ("GET", "/api/v1/feedback/FB-00000000-00000000", None),
        ("GET", "/api/v1/feedback/account", None),
        ("POST", "/api/v1/feedback/account/unbind", None),
        ("POST", "/api/v1/feedback/oauth/exchange", {"code": "x", "state": "x"}),
        ("GET", "/api/v1/feedback/oauth/qq/start?state=x&redirect_uri=http://127.0.0.1:12345/cb", None),
    ]
    for method, url, body in probes:
        # Reset the one-shot limiter per probe so the shared bucket does not
        # carry over between routes.
        client.app.state.feedback_query_limiter = _SlidingWindowLimiter(1, 600, db_path="")
        first = client.request(method, url, json=body)
        # First probe may be a business-level 400/401/404, but not 429.
        assert first.status_code != 429, url
        second = client.request(method, url, json=body)
        assert second.status_code == 429, url
        assert second.json()["detail"] == "请求过于频繁，请稍后再试"
    client.app.state.feedback_query_limiter = _SlidingWindowLimiter(1, 600, db_path="")
    callback = client.get("/api/v1/feedback/oauth/qq/callback?code=x&state=bad")
    assert callback.status_code != 429
    blocked = client.get("/api/v1/feedback/oauth/qq/callback?code=x&state=bad")
    assert blocked.status_code == 429


# ------------------------------------------------------------------- body size
def test_submit_rejects_content_length_over_cap_without_parsing(tmp_path: Path) -> None:
    _, client = _build(tmp_path, max_attachment_body_bytes=80)
    oversized = json.dumps(_payload(description="足够长的描述内容" * 10)).encode("utf-8")
    resp = client.post("/api/v1/feedback/submit", content=oversized, headers={"Content-Type": "application/json"})
    assert resp.status_code == 413


def test_submit_streams_body_and_enforces_incremental_cap(tmp_path: Path) -> None:
    _, client = _build(tmp_path, max_attachment_body_bytes=200)
    head = '{"type": "bug", "title": "下载模型一直失败", "description": "'.encode()
    chunks = (chunk for chunk in [head, b"x" * 300, b'"}'])
    resp = client.post("/api/v1/feedback/submit", content=chunks, headers={"Content-Type": "application/json"})
    assert resp.status_code == 413


# -------------------------------------------------------------------- health
def test_health_does_not_expose_oauth() -> None:
    oauth = OAuthConfig.from_env(
        {
            "QQ_APP_ID": "qq-app-id",
            "QQ_APP_KEY": "qq-app-secret",
            "QQ_REDIRECT_URI": "http://127.0.0.1:12345/qq/callback",
        }
    )
    app = create_feedback_app(FeedbackStore(":memory:"), FeedbackServerConfig(), oauth_cfg=oauth)
    client = TestClient(app)
    data = client.get("/health").json()
    assert set(data) == {"status", "service", "version"}
    assert "oauth" not in data


# --------------------------------------------------------------- sanitize rules
def test_sanitize_masks_platform_tokens_and_jwt() -> None:
    cases = {
        "ghp_0123456789abcdefghij": "ghp_0123456789abcdefghij",
        "gho_0123456789abcdefghij": "gho_0123456789abcdefghij",
        "ghu_0123456789abcdefghij": "ghu_0123456789abcdefghij",
        "ghs_0123456789abcdefghij": "ghs_0123456789abcdefghij",
        "ghr_0123456789abcdefghij": "ghr_0123456789abcdefghij",
        "github_pat_0123456789abcdefghij": "github_pat_0123456789abcdefghij",
        "glpat-0123456789abcdefghij": "glpat-0123456789abcdefghij",
        "xoxb-1234567890-abcdefghij": "xoxb-1234567890-abcdefghij",
    }
    for raw, leaked in cases.items():
        cleaned = sanitize_text(raw)
        assert leaked not in cleaned, raw

    jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxIn0.signature"
    assert sanitize_text(jwt) == "eyJ***"


def test_sanitize_masks_ipv4_ipv6_and_env_kv() -> None:
    assert sanitize_text("host 192.168.1.1 here") == "host 192.*.*.* here"
    # URL with port must keep its host.
    assert sanitize_text("http://127.0.0.1:8080/api/v1/feedback") == "http://127.0.0.1:8080/api/v1/feedback"
    # Invalid octet 999 is not treated as IPv4.
    assert sanitize_text("10.0.0.999") == "10.0.0.999"

    assert sanitize_text("addr 2001:db8::1") == "addr <IPv6>"
    assert sanitize_text("addr fe80::1") == "addr <IPv6>"
    # Clock times are not IPv6.
    assert sanitize_text("time 12:30:45") == "time 12:30:45"

    cleaned = sanitize_text("API_KEY=abcdef123456 ACCESS_TOKEN: tok-abcdef123 SECRET_KEY=s3cr3t")
    assert "abcdef123456" not in cleaned
    assert "tok-abcdef123" not in cleaned
    assert "s3cr3t" not in cleaned
    assert "API_KEY" in cleaned
    assert "ACCESS_TOKEN" in cleaned


# ------------------------------------------------------------- Supabase key
def test_jwt_public_role_only_accepted() -> None:
    assert_public_key(_jwt("anon"))
    assert_public_key(_jwt("authenticated"))

    for bad in (_jwt(None), _jwt("member"), _jwt("service_role")):
        with pytest.raises(FeedbackValidationError, match="anon / publishable"):
            assert_public_key(bad)

    # Opaque publishable / other non-secret strings stay accepted.
    assert_public_key("sb_publishable_abcdef1234567890")


def test_client_rejects_non_public_jwt_without_network() -> None:
    with pytest.raises(FeedbackValidationError, match="anon / publishable"):
        SupabaseFeedbackClient("https://127.0.0.1:9", _jwt("service_role"))


# ------------------------------------------------------- Supabase row whitelist
def test_insert_feedback_strips_management_columns() -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: Any) -> Any:
        captured.append(json.loads(request.content.decode("utf-8")))
        from httpx import Response

        return Response(201, json={})

    client = SupabaseFeedbackClient(
        "https://127.0.0.1:9",
        "sb_publishable_abcdef1234567890",
        transport=_handler_transport(handler),
    )
    row = {
        "ticket": "FB-20261227-1A2B3C4D",
        "lookup_token_hash": "d" * 64,
        "type": "bug",
        "title": "标题足够长",
        "description": "描述内容足够长，用于通过校验。",
        "attachments": [{"name": "a.log", "content_b64": "c29tZSBkYXRh"}],
        # Management / transport columns that must not leave the client.
        "status": "pending",
        "priority": "P3",
        "admin_note": "内部备注",
        "fix_version": "v0.25.0",
        "created_at": "2026-12-27T00:00:00Z",
        "updated_at": "2026-12-27T00:00:00Z",
        "lookup_token": "lk-plain",
    }
    client.insert_feedback(row)
    client.close()

    body = captured[0]
    for forbidden in ("status", "priority", "admin_note", "fix_version", "created_at", "updated_at", "lookup_token"):
        assert forbidden not in body, forbidden
    for allowed in ("ticket", "lookup_token_hash", "type", "title", "description", "attachments"):
        assert allowed in body
    assert "content_b64" not in json.dumps(body)


def test_insert_attachments_strips_extra_columns() -> None:
    captured: list[Any] = []

    def handler(request: Any) -> Any:
        captured.append(json.loads(request.content.decode("utf-8")))
        from httpx import Response

        return Response(201, json={})

    client = SupabaseFeedbackClient(
        "https://127.0.0.1:9",
        "sb_publishable_abcdef1234567890",
        transport=_handler_transport(handler),
    )
    client.insert_attachments(
        [
            {
                "ticket": "FB-20261227-1A2B3C4D",
                "idx": 0,
                "name": "a.log",
                "size_bytes": 9,
                "mime": "text/plain",
                "content_b64": "c29tZSBkYXRh",
                "outbox_path": "outbox/x",
                "status": "pending",
            }
        ]
    )
    client.close()

    body = captured[0][0]
    assert set(body) == {"ticket", "idx", "name", "size_bytes", "mime"}


def _handler_transport(handler: Any) -> Any:
    import httpx

    return httpx.MockTransport(handler)


# --------------------------------------------------------------------- store
def test_store_sets_busy_timeout_and_wal(tmp_path: Path) -> None:
    store = FeedbackStore(tmp_path / "feedback.db")
    try:
        busy = store._conn.execute("PRAGMA busy_timeout").fetchone()[0]
        assert int(busy) == 5000
        wal = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(wal).lower() == "wal"
    finally:
        store.close()
