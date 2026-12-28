"""Optional QQ / WeChat OAuth binding helpers for the self-hosted feedback server (v0.22.0).

This module is deliberately secret-free: AppID / AppSecret live only in the server
environment, the desktop client never sees them. State values are HMAC-signed with
a server-side secret so a tampered or expired callback can be rejected without a
server-side session table.

QQ互联 flow: ``authorize`` → ``token`` (form/text) → ``me`` (callback JSONP) →
``get_user_info``. 微信开放平台网站应用 flow: ``qrconnect`` → ``access_token``
→ ``userinfo``. Upstream HTTP calls go through an injected :class:`httpx.Client`
so tests can replace the network with a mock transport.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx

from .models import FeedbackError

__all__ = [
    "OAuthConfig",
    "OAuthError",
    "build_authorize_url",
    "decode_oauth_state",
    "encode_oauth_state",
    "exchange_code",
    "make_state",
    "provider_status",
    "verify_state",
]

PROVIDERS: tuple[str, ...] = ("qq", "wechat")
PROVIDER_LABELS: dict[str, str] = {"qq": "QQ", "wechat": "微信"}

_QQ_REQUIRED_ENV: tuple[str, ...] = ("QQ_APP_ID", "QQ_APP_KEY", "QQ_REDIRECT_URI")
_WX_REQUIRED_ENV: tuple[str, ...] = ("WX_APP_ID", "WX_APP_SECRET", "WX_REDIRECT_URI")
_STATE_SECRET_ENV = "LAH_FEEDBACK_STATE_SECRET"


class OAuthError(FeedbackError):
    """Upstream OAuth failed or returned an unusable identity (Chinese message)."""


@dataclass(frozen=True)
class OAuthConfig:
    """Resolved OAuth credentials for one deployment (all values may be empty)."""

    qq_app_id: str = ""
    qq_app_key: str = ""
    qq_redirect_uri: str = ""
    wx_app_id: str = ""
    wx_app_secret: str = ""
    wx_redirect_uri: str = ""
    state_secret: str = ""

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> OAuthConfig:
        env: Mapping[str, str] = environ if environ is not None else os.environ

        def _get(name: str) -> str:
            return str(env.get(name, "") or "").strip()

        return cls(
            qq_app_id=_get("QQ_APP_ID"),
            qq_app_key=_get("QQ_APP_KEY"),
            qq_redirect_uri=_get("QQ_REDIRECT_URI"),
            wx_app_id=_get("WX_APP_ID"),
            wx_app_secret=_get("WX_APP_SECRET"),
            wx_redirect_uri=_get("WX_REDIRECT_URI"),
            state_secret=_get(_STATE_SECRET_ENV),
        )


def provider_status(cfg: OAuthConfig) -> dict[str, dict[str, Any]]:
    """Report which providers are configured and which env vars are missing."""

    qq_present = [cfg.qq_app_id, cfg.qq_app_key, cfg.qq_redirect_uri]
    wx_present = [cfg.wx_app_id, cfg.wx_app_secret, cfg.wx_redirect_uri]
    return {
        "qq": {
            "configured": all(qq_present),
            "missing": [name for name, value in zip(_QQ_REQUIRED_ENV, qq_present, strict=False) if not value],
            "label": PROVIDER_LABELS["qq"],
        },
        "wechat": {
            "configured": all(wx_present),
            "missing": [name for name, value in zip(_WX_REQUIRED_ENV, wx_present, strict=False) if not value],
            "label": PROVIDER_LABELS["wechat"],
        },
    }


# --------------------------------------------------------------------- state


def _b64encode(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode("utf-8")).rstrip(b"=").decode("ascii")


def _b64decode(encoded: str) -> str:
    return base64.urlsafe_b64decode(encoded + "==").decode("utf-8")


def _mac(secret: str, message: str) -> str:
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def make_state(secret: str, *, ttl_seconds: int = 600, now: int | None = None, payload: str = "") -> str:
    """Return a signed state string: ``<base64-blob>.<expiry>.<hmac>``.

    ``payload`` is an optional URL-safe string carried inside the signed blob; the
    expiry is embedded so old states expire even if the secret never rotates.
    """

    expiry = int(now if now is not None else time.time()) + max(1, int(ttl_seconds))
    blob = json.dumps({"p": payload, "n": secrets.token_urlsafe(16)}, separators=(",", ":"))
    encoded = _b64encode(blob)
    return f"{encoded}.{expiry}.{_mac(secret, f'{encoded}.{expiry}')}"


def _decode_state(secret: str, state: str, *, now: int | None = None) -> dict[str, Any] | None:
    if not secret or not state:
        return None
    try:
        encoded, expiry_raw, mac = str(state).split(".")
        expiry = int(expiry_raw)
    except (ValueError, AttributeError):
        return None
    current = int(now if now is not None else time.time())
    if expiry < current:
        return None
    expected = _mac(secret, f"{encoded}.{expiry}")
    if not hmac.compare_digest(expected, mac):
        return None
    try:
        blob = json.loads(_b64decode(encoded))
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return None
    return {"payload": str(blob.get("p") or ""), "nonce": str(blob.get("n") or "")}


def verify_state(secret: str, state: str, *, now: int | None = None) -> bool:
    """Check the signature and expiry of a state produced by :func:`make_state`."""

    return _decode_state(secret, state, now=now) is not None


def encode_oauth_state(
    secret: str,
    provider: str,
    desktop_state: str,
    redirect_uri: str,
    *,
    ttl_seconds: int = 600,
    now: int | None = None,
) -> str:
    """Bind ``provider / desktop_state / redirect_uri`` into one signed state blob."""

    inner = json.dumps(
        {"provider": provider, "state": desktop_state, "redirect_uri": redirect_uri},
        separators=(",", ":"),
    )
    return make_state(secret, ttl_seconds=ttl_seconds, now=now, payload=inner)


def decode_oauth_state(secret: str, state: str, *, now: int | None = None) -> dict[str, str] | None:
    """Reverse :func:`encode_oauth_state`; return ``None`` when invalid/expired."""

    decoded = _decode_state(secret, state, now=now)
    if decoded is None:
        return None
    try:
        data = json.loads(decoded["payload"])
    except ValueError:
        return None
    provider = str(data.get("provider") or "")
    if provider not in PROVIDERS:
        return None
    return {
        "provider": provider,
        "state": str(data.get("state") or ""),
        "redirect_uri": str(data.get("redirect_uri") or ""),
    }


# ------------------------------------------------------------- authorize URL


def build_authorize_url(provider: str, cfg: OAuthConfig, *, state: str) -> str:
    """Build the upstream authorization page URL for the chosen provider."""

    if provider == "qq":
        query = urlencode(
            {
                "response_type": "code",
                "client_id": cfg.qq_app_id,
                "redirect_uri": cfg.qq_redirect_uri,
                "state": state,
            }
        )
        return f"https://graph.qq.com/oauth2.0/authorize?{query}"
    if provider == "wechat":
        query = urlencode(
            {
                "appid": cfg.wx_app_id,
                "redirect_uri": cfg.wx_redirect_uri,
                "response_type": "code",
                "scope": "snsapi_login",
                "state": state,
            }
        )
        return f"https://open.weixin.qq.com/connect/qrconnect?{query}#wechat_redirect"
    raise OAuthError("仅支持绑定 QQ 或微信")


# --------------------------------------------------------------- token swap


def _parse_callback_json(text: str) -> dict[str, Any]:
    """Parse QQ's ``callback( {...} );`` JSONP body (plain JSON accepted too)."""

    raw = (text or "").strip()
    if raw.startswith("callback("):
        raw = raw[len("callback(") :]
        if raw.endswith(");"):
            raw = raw[:-2]
        elif raw.endswith(")"):
            raw = raw[:-1]
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_token_response(resp: httpx.Response) -> dict[str, str]:
    """QQ token endpoint historically returns ``access_token=...&expires_in=...``."""

    try:
        parsed = resp.json()
        if isinstance(parsed, dict):
            return {str(k): str(v) for k, v in parsed.items()}
    except ValueError:
        pass
    result: dict[str, str] = {}
    for pair in (resp.text or "").split("&"):
        if "=" in pair:
            key, value = pair.split("=", 1)
            result[key.strip()] = value.strip()
    return result


def _exchange_qq(cfg: OAuthConfig, code: str, client: httpx.Client) -> dict[str, str]:
    try:
        token_resp = client.get(
            "https://graph.qq.com/oauth2.0/token",
            params={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": cfg.qq_app_id,
                "client_secret": cfg.qq_app_key,
                "redirect_uri": cfg.qq_redirect_uri,
            },
        )
    except httpx.HTTPError as exc:
        raise OAuthError("QQ 授权服务暂时不可用，请稍后重试") from exc
    if token_resp.status_code != 200:
        raise OAuthError("QQ 授权服务暂时不可用，请稍后重试")
    token_data = _parse_token_response(token_resp)
    access_token = token_data.get("access_token") or ""
    if not access_token:
        raise OAuthError("QQ 授权未返回访问令牌，请重新发起绑定")

    try:
        me_resp = client.get("https://graph.qq.com/oauth2.0/me", params={"access_token": access_token})
    except httpx.HTTPError as exc:
        raise OAuthError("QQ 用户信息获取失败，请稍后重试") from exc
    if me_resp.status_code != 200:
        raise OAuthError("QQ 用户信息获取失败，请稍后重试")
    me_data = _parse_callback_json(me_resp.text)
    openid = str(me_data.get("openid") or "")
    if not openid:
        raise OAuthError("QQ 授权未返回用户标识，请重新发起绑定")

    try:
        info_resp = client.get(
            "https://graph.qq.com/user/get_user_info",
            params={
                "access_token": access_token,
                "oauth_consumer_key": cfg.qq_app_id,
                "openid": openid,
            },
        )
    except httpx.HTTPError as exc:
        raise OAuthError("QQ 用户信息获取失败，请稍后重试") from exc
    if info_resp.status_code != 200:
        raise OAuthError("QQ 用户信息获取失败，请稍后重试")
    try:
        info = info_resp.json()
    except ValueError:
        raise OAuthError("QQ 用户信息返回格式异常，请稍后重试") from None
    if int(info.get("ret", -1)) != 0:
        raise OAuthError("QQ 用户信息获取失败，请稍后重试")
    return {
        "provider": "qq",
        "openid": openid,
        "unionid": str(info.get("unionid") or ""),
        "display_name": str(info.get("nickname") or "").strip(),
        "avatar": str(info.get("figureurl_qq_2") or info.get("figureurl_qq_1") or ""),
    }


def _exchange_wechat(cfg: OAuthConfig, code: str, client: httpx.Client) -> dict[str, str]:
    try:
        token_resp = client.get(
            "https://api.weixin.qq.com/sns/oauth2/access_token",
            params={
                "appid": cfg.wx_app_id,
                "secret": cfg.wx_app_secret,
                "code": code,
                "grant_type": "authorization_code",
            },
        )
    except httpx.HTTPError as exc:
        raise OAuthError("微信授权服务暂时不可用，请稍后重试") from exc
    if token_resp.status_code != 200:
        raise OAuthError("微信授权服务暂时不可用，请稍后重试")
    try:
        token_data = token_resp.json()
    except ValueError:
        raise OAuthError("微信授权返回格式异常，请稍后重试") from None
    if token_data.get("errcode"):
        raise OAuthError("微信授权失败，请重新发起绑定")
    access_token = str(token_data.get("access_token") or "")
    openid = str(token_data.get("openid") or "")
    if not access_token or not openid:
        raise OAuthError("微信授权未返回用户标识，请重新发起绑定")

    try:
        info_resp = client.get(
            "https://api.weixin.qq.com/sns/userinfo",
            params={"access_token": access_token, "openid": openid},
        )
    except httpx.HTTPError as exc:
        raise OAuthError("微信用户信息获取失败，请稍后重试") from exc
    if info_resp.status_code != 200:
        raise OAuthError("微信用户信息获取失败，请稍后重试")
    try:
        info = info_resp.json()
    except ValueError:
        raise OAuthError("微信用户信息返回格式异常，请稍后重试") from None
    if info.get("errcode"):
        raise OAuthError("微信用户信息获取失败，请稍后重试")
    return {
        "provider": "wechat",
        "openid": openid,
        "unionid": str(info.get("unionid") or ""),
        "display_name": str(info.get("nickname") or "").strip(),
        "avatar": str(info.get("headimgurl") or ""),
    }


def exchange_code(provider: str, cfg: OAuthConfig, code: str, *, client: httpx.Client) -> dict[str, str]:
    """Swap an authorization code for a normalized identity dict.

    Result: ``{"provider", "openid", "unionid", "display_name", "avatar"}``.
    Secrets are never included in raised messages or the returned dict.
    """

    if not str(code or "").strip():
        raise OAuthError("缺少授权码，请重新发起绑定")
    if provider == "qq":
        return _exchange_qq(cfg, code, client)
    if provider == "wechat":
        return _exchange_wechat(cfg, code, client)
    raise OAuthError("仅支持绑定 QQ 或微信")
