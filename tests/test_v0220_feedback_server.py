"""v0.22.0 feedback server: OAuth binding, submissions, admin surface tests.

The upstream QQ / WeChat calls are replaced by ``httpx.MockTransport``; no real
network access occurs. ``triage`` / ``report`` are injected as fake modules where
their happy path is exercised, so the suite does not depend on the parallel module
landings.
"""

from __future__ import annotations

import json
import sys
import time
import types
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from local_ai_hub.feedback.oauth import OAuthConfig, encode_oauth_state
from local_ai_hub.feedback.server import FeedbackServerConfig, create_feedback_app
from local_ai_hub.feedback.store import FeedbackStore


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


def _full_oauth() -> OAuthConfig:
    return OAuthConfig.from_env(
        {
            "QQ_APP_ID": "qq-app-id",
            "QQ_APP_KEY": "qq-app-secret",
            "QQ_REDIRECT_URI": "http://127.0.0.1:12345/qq/callback",
            "WX_APP_ID": "wx-app-id",
            "WX_APP_SECRET": "wx-app-secret",
            "WX_REDIRECT_URI": "http://127.0.0.1:12345/wx/callback",
            "LAH_FEEDBACK_STATE_SECRET": "state-secret-123",
        }
    )


def _qq_only_oauth() -> OAuthConfig:
    return OAuthConfig.from_env(
        {
            "QQ_APP_ID": "qq-app-id",
            "QQ_APP_KEY": "qq-app-secret",
            "QQ_REDIRECT_URI": "http://127.0.0.1:12345/qq/callback",
            "LAH_FEEDBACK_STATE_SECRET": "state-secret-123",
        }
    )


def _qq_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/oauth2.0/token":
        return httpx.Response(200, text="access_token=QQ-AT-123&expires_in=3600")
    if request.url.path == "/oauth2.0/me":
        return httpx.Response(200, text='callback( {"client_id":"cid","openid":"QQ-OPENID-1"} );')
    if request.url.path == "/user/get_user_info":
        return httpx.Response(200, json={"ret": 0, "nickname": "小明", "figureurl_qq_2": "http://a/avatar.png"})
    return httpx.Response(404, json={"detail": "not found"})


def _wx_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/sns/oauth2/access_token":
        return httpx.Response(200, json={"access_token": "WX-AT-1", "openid": "WX-OPENID-1", "unionid": "WX-UNION-1"})
    if request.url.path == "/sns/userinfo":
        return httpx.Response(
            200,
            json={
                "openid": "WX-OPENID-1",
                "unionid": "WX-UNION-1",
                "nickname": "微信用户",
                "headimgurl": "http://w/avatar.png",
            },
        )
    return httpx.Response(404, json={"detail": "not found"})


def _build(
    tmp_path: Path,
    *,
    oauth_cfg: OAuthConfig | None = None,
    transport: httpx.BaseTransport | None = None,
    admin_token: str = "admin-123",
    state_secret: str = "state-secret-123",
    **overrides: Any,
) -> tuple[FeedbackStore, TestClient]:
    store = FeedbackStore(tmp_path / "feedback.db")
    config = FeedbackServerConfig(admin_token=admin_token, state_secret=state_secret, **overrides)
    app = create_feedback_app(store, config, oauth_cfg=oauth_cfg, transport=transport)
    return store, TestClient(app)


def _start(client: TestClient, provider: str, redirect_uri: str, desktop_state: str = "desktop-1") -> httpx.Response:
    return client.get(
        f"/api/v1/feedback/oauth/{provider}/start",
        params={"state": desktop_state, "redirect_uri": redirect_uri},
        follow_redirects=False,
    )


def _query(location: str) -> dict[str, str]:
    parsed = urlparse(location)
    return {k: v[0] for k, v in parse_qs(parsed.query).items()}


# ---------------------------------------------------------------------- health
def test_health_reports_ok_without_oauth_details(tmp_path: Path) -> None:
    _, client = _build(tmp_path, oauth_cfg=_full_oauth())
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["service"] == "local-ai-hub-feedback"
    assert data["version"]
    # v0.25.0: health must not expose OAuth configuration state.
    assert "oauth" not in data


def test_oauth_start_503_when_unconfigured(tmp_path: Path) -> None:
    _, client = _build(tmp_path, oauth_cfg=None)
    for provider, env_name in (("qq", "QQ_APP_ID"), ("wechat", "WX_APP_ID")):
        resp = _start(client, provider, "http://127.0.0.1:12345/callback")
        assert resp.status_code == 503, provider
        detail = resp.json()["detail"]
        assert env_name in detail
        assert "未配置" in detail


def test_wechat_still_503_when_only_qq_configured(tmp_path: Path) -> None:
    _, client = _build(tmp_path, oauth_cfg=_qq_only_oauth())
    wx = _start(client, "wechat", "http://127.0.0.1:12345/callback")
    assert wx.status_code == 503
    assert "WX_APP_ID" in wx.json()["detail"]
    qq = _start(client, "qq", "http://127.0.0.1:12345/callback")
    assert qq.status_code == 302


def test_oauth_start_redirects_to_provider_authorize_page(tmp_path: Path) -> None:
    _, client = _build(tmp_path, oauth_cfg=_full_oauth())
    resp = _start(client, "qq", "http://127.0.0.1:12345/qq/callback")
    assert resp.status_code == 302
    location = resp.headers["location"]
    assert location.startswith("https://graph.qq.com/oauth2.0/authorize?")
    assert "state=" in location

    wx = _start(client, "wechat", "http://127.0.0.1:12345/wx/callback")
    assert wx.status_code == 302
    wx_location = wx.headers["location"]
    assert wx_location.startswith("https://open.weixin.qq.com/connect/qrconnect?")
    assert "scope=snsapi_login" in wx_location
    assert wx_location.endswith("#wechat_redirect")


def test_non_loopback_redirect_uri_rejected(tmp_path: Path) -> None:
    _, client = _build(tmp_path, oauth_cfg=_full_oauth())
    resp = _start(client, "qq", "https://evil.com/callback")
    assert resp.status_code == 400
    assert "回环地址" in resp.json()["detail"]


# ----------------------------------------------------------------- OAuth flow
def test_qq_full_binding_flow(tmp_path: Path) -> None:
    transport = httpx.MockTransport(_qq_handler)
    _, client = _build(tmp_path, oauth_cfg=_full_oauth(), transport=transport)

    start = _start(client, "qq", "http://127.0.0.1:12345/feedback/oauth/callback")
    assert start.status_code == 302
    signed_state = _query(start.headers["location"])["state"]

    callback = client.get(
        "/api/v1/feedback/oauth/qq/callback",
        params={"code": "auth-code-1", "state": signed_state},
        follow_redirects=False,
    )
    assert callback.status_code == 302
    redirect = _query(callback.headers["location"])
    assert redirect["state"] == "desktop-1"
    assert redirect["code"].startswith("fbk_")

    exchange = client.post(
        "/api/v1/feedback/oauth/exchange", json={"code": redirect["code"], "state": redirect["state"]}
    )
    assert exchange.status_code == 200
    identity = exchange.json()
    assert identity["provider"] == "qq"
    assert identity["display_name"] == "小明"
    account_token = identity["account_token"]
    assert account_token.startswith("fbs_")

    me = client.get("/api/v1/feedback/account", headers={"X-Account-Token": account_token})
    assert me.status_code == 200
    assert me.json()["provider"] == "qq"

    unbind = client.post("/api/v1/feedback/account/unbind", headers={"X-Account-Token": account_token})
    assert unbind.status_code == 200
    assert unbind.json()["bound"] is False
    me_after = client.get("/api/v1/feedback/account", headers={"X-Account-Token": account_token})
    assert me_after.status_code == 401


def test_wechat_full_binding_flow(tmp_path: Path) -> None:
    transport = httpx.MockTransport(_wx_handler)
    _, client = _build(tmp_path, oauth_cfg=_full_oauth(), transport=transport)

    start = _start(client, "wechat", "http://127.0.0.1:12345/feedback/oauth/callback")
    assert start.status_code == 302
    signed_state = _query(start.headers["location"])["state"]

    callback = client.get(
        "/api/v1/feedback/oauth/wechat/callback",
        params={"code": "wx-code-1", "state": signed_state},
        follow_redirects=False,
    )
    assert callback.status_code == 302
    redirect = _query(callback.headers["location"])
    exchange = client.post(
        "/api/v1/feedback/oauth/exchange", json={"code": redirect["code"], "state": redirect["state"]}
    )
    assert exchange.status_code == 200
    identity = exchange.json()
    assert identity["provider"] == "wechat"
    assert identity["display_name"] == "微信用户"

    me = client.get("/api/v1/feedback/account", headers={"X-Account-Token": identity["account_token"]})
    assert me.status_code == 200
    assert me.json()["display_name"] == "微信用户"


def test_callback_state_tampered_rejected(tmp_path: Path) -> None:
    _, client = _build(tmp_path, oauth_cfg=_full_oauth())
    start = _start(client, "qq", "http://127.0.0.1:12345/callback")
    signed_state = _query(start.headers["location"])["state"]
    tampered = signed_state[:-2] + ("aa" if not signed_state.endswith("aa") else "bb")
    callback = client.get(
        "/api/v1/feedback/oauth/qq/callback",
        params={"code": "auth-code-1", "state": tampered},
        follow_redirects=False,
    )
    assert callback.status_code == 400
    assert "校验失败" in callback.text


def test_callback_expired_state_rejected(tmp_path: Path) -> None:
    _, client = _build(tmp_path, oauth_cfg=_full_oauth())
    expired = encode_oauth_state(
        "state-secret-123",
        "qq",
        "desktop-1",
        "http://127.0.0.1:12345/callback",
        now=int(time.time()) - 1000,
    )
    callback = client.get(
        "/api/v1/feedback/oauth/qq/callback",
        params={"code": "auth-code-1", "state": expired},
        follow_redirects=False,
    )
    assert callback.status_code == 400


def test_binding_code_is_single_use(tmp_path: Path) -> None:
    transport = httpx.MockTransport(_qq_handler)
    _, client = _build(tmp_path, oauth_cfg=_full_oauth(), transport=transport)
    start = _start(client, "qq", "http://127.0.0.1:12345/callback")
    signed_state = _query(start.headers["location"])["state"]
    callback = client.get(
        "/api/v1/feedback/oauth/qq/callback",
        params={"code": "auth-code-1", "state": signed_state},
        follow_redirects=False,
    )
    redirect = _query(callback.headers["location"])
    first = client.post("/api/v1/feedback/oauth/exchange", json={"code": redirect["code"], "state": redirect["state"]})
    assert first.status_code == 200
    second = client.post("/api/v1/feedback/oauth/exchange", json={"code": redirect["code"], "state": redirect["state"]})
    assert second.status_code == 400


# ------------------------------------------------------------- submit / query
def test_submit_validation_422(tmp_path: Path) -> None:
    _, client = _build(tmp_path)
    bad = _payload(title="短")
    resp = client.post("/api/v1/feedback/submit", json=bad)
    assert resp.status_code == 422
    assert "标题" in resp.json()["detail"]


def test_submit_ok_and_lookup_token_query(tmp_path: Path) -> None:
    _, client = _build(tmp_path)
    lookup_token = "lk_secret-abcdef123456"
    resp = client.post("/api/v1/feedback/submit", json={**_payload(), "lookup_token": lookup_token})
    assert resp.status_code == 200
    ticket = resp.json()["ticket"]
    assert resp.json()["status"] == "pending"
    assert resp.json()["status_label"] == "待处理"

    ok = client.get(f"/api/v1/feedback/{ticket}", headers={"X-Lookup-Token": lookup_token})
    assert ok.status_code == 200
    assert ok.json()["ticket"] == ticket

    bad = client.get(f"/api/v1/feedback/{ticket}", headers={"X-Lookup-Token": "lk-wrong"})
    # v0.25.0: unknown ticket and token mismatch share one 404 message.
    assert bad.status_code == 404
    assert bad.json()["detail"] == "未找到反馈工单或查询令牌无效"

    unknown = client.get("/api/v1/feedback/FB-00000000-00000000", headers={"X-Lookup-Token": lookup_token})
    assert unknown.status_code == 404
    assert unknown.json()["detail"] == "未找到反馈工单或查询令牌无效"

    status = client.post(
        "/api/v1/feedback/status",
        json={"tickets": [{"ticket": ticket, "lookup_token": lookup_token}]},
    )
    assert status.status_code == 200
    items = status.json()["items"]
    assert len(items) == 1
    assert items[0]["ticket"] == ticket
    assert items[0]["status"] == "pending"

    status_wrong = client.post(
        "/api/v1/feedback/status", json={"tickets": [{"ticket": ticket, "lookup_token": "lk-wrong"}]}
    )
    assert status_wrong.json()["items"] == []


def test_rate_limit_429(tmp_path: Path) -> None:
    _, client = _build(tmp_path, rate_limit_max=2, rate_limit_window_seconds=600)
    for _ in range(2):
        assert client.post("/api/v1/feedback/submit", json=_payload()).status_code == 200
    third = client.post("/api/v1/feedback/submit", json=_payload())
    assert third.status_code == 429
    assert "频繁" in third.json()["detail"]


def test_submit_body_too_large_413(tmp_path: Path) -> None:
    _, client = _build(tmp_path, max_body_bytes=120)
    big = _payload(description="足够长的描述内容" * 20)
    resp = client.post("/api/v1/feedback/submit", json=big)
    assert resp.status_code == 413


def test_status_batch_over_limit_422(tmp_path: Path) -> None:
    _, client = _build(tmp_path)
    tickets = [{"ticket": f"FB-{i}", "lookup_token": "lk-x"} for i in range(51)]
    resp = client.post("/api/v1/feedback/status", json={"tickets": tickets})
    assert resp.status_code == 422


# --------------------------------------------------------------------- admin
def test_admin_rejects_missing_and_wrong_token(tmp_path: Path) -> None:
    _, client = _build(tmp_path)
    missing = client.get("/admin/feedback")
    assert missing.status_code == 401
    wrong = client.get("/admin/feedback", headers={"X-Admin-Token": "nope"})
    assert wrong.status_code == 401


def test_admin_503_when_token_not_configured(tmp_path: Path) -> None:
    _, client = _build(tmp_path, admin_token="")
    resp = client.get("/admin/feedback")
    assert resp.status_code == 503
    assert "未启用" in resp.json()["detail"]


def test_admin_list_detail_status_no_secret_leak(tmp_path: Path) -> None:
    _, client = _build(tmp_path)
    lookup_token = "lk_secret-leak-check-123"
    submit = client.post("/api/v1/feedback/submit", json={**_payload(), "lookup_token": lookup_token})
    ticket = submit.json()["ticket"]

    listing = client.get("/admin/feedback", headers={"X-Admin-Token": "admin-123"})
    assert listing.status_code == 200
    listing_text = listing.text
    assert lookup_token not in listing_text
    assert "lookup_token_hash" not in listing.json()["items"][0]
    assert "client_lookup_token" not in listing.json()["items"][0]

    detail = client.get(f"/admin/feedback/{ticket}", headers={"X-Admin-Token": "admin-123"})
    assert detail.status_code == 200
    detail_text = detail.text
    assert lookup_token not in detail_text
    assert "lookup_token_hash" not in detail.json()
    assert "client_lookup_token" not in detail.json()

    changed = client.post(
        f"/admin/feedback/{ticket}/status",
        headers={"X-Admin-Token": "admin-123"},
        json={"status": "confirmed", "note": "收到，正在复现", "fix_version": ""},
    )
    assert changed.status_code == 200
    assert changed.json()["status"] == "confirmed"


def test_admin_accounts_mask_openid(tmp_path: Path) -> None:
    transport = httpx.MockTransport(_qq_handler)
    _, client = _build(tmp_path, oauth_cfg=_full_oauth(), transport=transport)
    start = _start(client, "qq", "http://127.0.0.1:12345/callback")
    signed_state = _query(start.headers["location"])["state"]
    callback = client.get(
        "/api/v1/feedback/oauth/qq/callback",
        params={"code": "auth-code-1", "state": signed_state},
        follow_redirects=False,
    )
    redirect = _query(callback.headers["location"])
    client.post("/api/v1/feedback/oauth/exchange", json={"code": redirect["code"], "state": redirect["state"]})

    accounts = client.get("/admin/feedback/accounts", headers={"X-Admin-Token": "admin-123"})
    assert accounts.status_code == 200
    items = accounts.json()["items"]
    assert len(items) == 1
    raw_openid = "QQ-OPENID-1"
    assert raw_openid not in accounts.text
    assert "*" in items[0]["openid"]


def test_admin_triage_llm_unconfigured_returns_400(tmp_path: Path) -> None:
    _, client = _build(tmp_path)
    resp = client.post("/admin/feedback/triage", headers={"X-Admin-Token": "admin-123"}, json={"use_llm": True})
    assert resp.status_code == 400
    assert "分拣模型" in resp.json()["detail"]


def test_admin_triage_and_report_happy_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    triage_module = types.ModuleType("local_ai_hub.feedback.triage")
    report_module = types.ModuleType("local_ai_hub.feedback.report")

    def run_triage(
        records: list[dict[str, Any]],
        *,
        llm_config: Any = None,
        transport: Any = None,
        now: str | None = None,
    ) -> dict[str, Any]:
        items = [
            {
                "ticket": record["ticket"],
                "priority": "P2",
                "value_score": 55.0,
                "module": "ui",
                "summary": "测试摘要",
                "keep": True,
            }
            for record in records
        ]
        return {
            "generated_at": now or "2026-12-26T09:00:00Z",
            "total": len(records),
            "kept": len(items),
            "dropped": 0,
            "duplicate_count": 0,
            "items": items,
            "clusters": [],
            "dropped_items": [],
            "module_counts": {},
            "priority_counts": {},
        }

    triage_module.run_triage = run_triage
    report_module.render_report_markdown = lambda result, *, app_version="", generated_at="": "# 反馈报告"  # type: ignore[attr-defined]
    report_module.render_report_json = lambda result: json.dumps(result, ensure_ascii=False)
    monkeypatch.setitem(sys.modules, "local_ai_hub.feedback.triage", triage_module)
    monkeypatch.setitem(sys.modules, "local_ai_hub.feedback.report", report_module)

    _, client = _build(tmp_path)
    client.post("/api/v1/feedback/submit", json=_payload())

    triage = client.post("/admin/feedback/triage", headers={"X-Admin-Token": "admin-123"}, json={"use_llm": False})
    assert triage.status_code == 200
    assert triage.json()["total"] == 1

    report_md = client.get("/admin/feedback/report", headers={"X-Admin-Token": "admin-123"})
    assert report_md.status_code == 200
    assert report_md.json()["format"] == "markdown"
    assert "# 反馈报告" in report_md.json()["report"]

    report_json = client.get(
        "/admin/feedback/report", headers={"X-Admin-Token": "admin-123"}, params={"format": "json"}
    )
    assert report_json.status_code == 200
    assert report_json.json()["format"] == "json"
