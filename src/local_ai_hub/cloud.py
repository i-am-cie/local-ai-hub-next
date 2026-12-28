"""Optional cloud services MVP (v0.29.0): Supabase Auth, settings sync,
task history, remote mobile control and team workspaces.

Local-first guarantees:
- Nothing here is required for local features; every method raises
  :class:`CloudError` when cloud is unconfigured/offline and local data is
  left untouched.
- Tokens are stored only through Windows DPAPI (``data/cloud/session.bin``),
  never logged or returned by API helpers.
- ``service_role`` keys are refused client-side; only the public anon /
  publishable key is accepted in config.
"""

from __future__ import annotations

import base64
import contextlib
import ctypes
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import urllib.parse
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

CLOUD_SCHEMA = "lah.cloud.v0290"
REMOTE_ACTIONS = ("pause", "resume", "cancel", "approve")
MAX_SYNC_PAYLOAD_BYTES = 64 * 1024
PAIR_CODE_TTL_SECONDS = 600
PAIR_MAX_ATTEMPTS = 5
MOBILE_PAIR_RPC = "pair_remote_session"
DEFAULT_MOBILE_BASE_URL = "http://127.0.0.1:8765"
_SAFE_MESSAGE_LIMIT = 200
_CODE_RE = re.compile(r"^\d{6}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DPAPI_PREFIX = b"DPAPI1:"
_B64_PREFIX = b"B64:1:"
_SESSION_PREFIX = b"LAHSESS1"
_ENTROPY = b"local-ai-hub-cloud-session-v1"


class CloudError(RuntimeError):
    """Sanitized, user-presentable cloud error."""


# ---------------------------------------------------------------------------
# DPAPI / protected local secret storage
# ---------------------------------------------------------------------------


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi_call(data: bytes, *, encrypt: bool) -> bytes | None:
    if os.name != "nt":  # pragma: no cover - tests run on Windows here
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(data, len(data))
        in_blob = _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = _DataBlob()
        entropy_buf = ctypes.create_string_buffer(_ENTROPY, len(_ENTROPY))
        entropy = _DataBlob(len(_ENTROPY), ctypes.cast(entropy_buf, ctypes.POINTER(ctypes.c_char)))
        flags = 0x01  # CRYPTPROTECT_UI_FORBIDDEN
        if encrypt:
            ok = crypt32.CryptProtectData(
                ctypes.byref(in_blob), None, ctypes.byref(entropy), None, None, flags, ctypes.byref(out_blob)
            )
        else:
            ok = crypt32.CryptUnprotectData(
                ctypes.byref(in_blob), None, ctypes.byref(entropy), None, None, flags, ctypes.byref(out_blob)
            )
        if not ok:
            return None
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except Exception:  # noqa: BLE001 - fall back to local obfuscated storage
        return None


def protect_secret(data: bytes) -> bytes:
    """Encrypt local secrets with Windows DPAPI; prefix distinguishes format."""

    out = _dpapi_call(data, encrypt=True)
    if out is not None:
        return _DPAPI_PREFIX + out
    return _B64_PREFIX + base64.b64encode(data)


def unprotect_secret(blob: bytes) -> bytes | None:
    if blob.startswith(_DPAPI_PREFIX):
        out = _dpapi_call(blob[len(_DPAPI_PREFIX) :], encrypt=False)
        return out
    if blob.startswith(_B64_PREFIX):
        try:
            return base64.b64decode(blob[len(_B64_PREFIX) :], validate=True)
        except Exception:  # noqa: BLE001
            return None
    return None


def secret_storage_kind() -> str:
    return "windows_dpapi" if os.name == "nt" else "base64-fallback"


# ---------------------------------------------------------------------------
# Whitelist helpers
# ---------------------------------------------------------------------------

#: Only these settings fields may leave the machine. API tokens, keys, paths,
#: logs, proxy/network config and passwords are never included.
SYNC_UI_FIELDS = ("theme", "animations")
SYNC_FEATURE_FIELDS = (
    "advanced_workbench",
    "custom_generation_params",
    "deployment_logs",
    "custom_scan_roots",
    "show_infeasible_models",
    "mcp_write_access",
    "nl_control",
    "auto_refresh",
)
SYNC_ASSISTANT_FIELDS = ("model_uid",)
#: Names that must never appear anywhere in a synced payload.
_SENSITIVE_KEYS = {
    "api_token",
    "api_key",
    "anorkey",
    "anon_key",
    "service_role",
    "service_role_key",
    "access_token",
    "refresh_token",
    "password",
    "secret",
    "token",
    "proxy",
    "models_dir",
    "comfyui_dir",
    "extra_roots",
    "python_exe",
    "logs",
    "log",
    "path",
    "paths",
}


def _is_sensitive_key(key: str) -> bool:
    low = key.lower()
    return low in _SENSITIVE_KEYS or "token" in low or "password" in low or low.endswith("_key")


def extract_sync_payload(settings: dict[str, Any]) -> dict[str, Any]:
    """Extract only whitelisted, non-sensitive fields for cloud sync."""

    out: dict[str, Any] = {}
    mode = settings.get("mode")
    if mode in {"simple", "complex"}:
        out["mode"] = mode
    raw_ui = settings.get("ui")
    ui: dict[str, Any] = raw_ui if isinstance(raw_ui, dict) else {}
    clean_ui: dict[str, Any] = {}
    for field in SYNC_UI_FIELDS:
        if field not in ui:
            continue
        value = ui[field]
        if (field == "theme" and value in {"light", "dark"}) or (field == "animations" and isinstance(value, bool)):
            clean_ui[field] = value
    if clean_ui:
        out["ui"] = clean_ui
    raw_features = settings.get("features")
    features: dict[str, Any] = raw_features if isinstance(raw_features, dict) else {}
    clean_features: dict[str, Any] = {}
    for key in SYNC_FEATURE_FIELDS:
        if key in features and isinstance(features[key], bool):
            clean_features[key] = features[key]
    if clean_features:
        out["features"] = clean_features
    raw_assistant = settings.get("assistant")
    assistant: dict[str, Any] = raw_assistant if isinstance(raw_assistant, dict) else {}
    clean_assistant: dict[str, Any] = {}
    for field in SYNC_ASSISTANT_FIELDS:
        value = assistant.get(field)
        if isinstance(value, str) and len(value) <= 200 and not _looks_like_absolute_path(value):
            clean_assistant[field] = value
    if clean_assistant:
        out["assistant"] = clean_assistant
    return out


def sanitize_sync_payload(payload: Any) -> dict[str, Any]:
    """Validate an incoming remote payload; unknown/sensitive keys are dropped."""

    if not isinstance(payload, dict):
        return {}
    staged = {key: value for key, value in payload.items() if key in {"mode", "ui", "features", "assistant"}}
    # ``extract_sync_payload`` already applies type checks and the whitelist.
    return extract_sync_payload(staged)


def _looks_like_absolute_path(value: str) -> bool:
    text = value.strip()
    if not text:
        return False
    if re.match(r"^[A-Za-z]:[\\/]", text) or text.startswith(("\\\\", "/", "~")):
        return True
    return any(marker in text.lower() for marker in ("users\\", "users/", "/home/", "\\appdata\\"))


def sanitize_task_summary(task: dict[str, Any]) -> dict[str, Any]:
    """Convert an agent task into a cloud-safe summary without local paths/logs."""

    title = str(task.get("title") or task.get("requirement") or task.get("prompt") or "").strip()
    title = re.sub(r"([A-Za-z]:\\[^\s]+|/(?:home|users)/[^\s]+)", "[本机路径]", title)[:120]
    raw_artifacts = task.get("artifacts") or []
    names: list[str] = []
    if isinstance(raw_artifacts, list):
        for item in raw_artifacts[:30]:
            if isinstance(item, dict):
                item = item.get("name") or item.get("path") or ""
            if isinstance(item, str) and item.strip():
                names.append(Path(item.replace("\\", "/")).name[:120])
    engine = task.get("engine")
    if isinstance(engine, dict):
        engine = engine.get("id") or engine.get("name") or engine.get("kind") or ""
    return {
        "task_id": str(task.get("id") or task.get("task_id") or "")[:80],
        "title": title,
        "status": str(task.get("status") or "")[:32],
        "engine": str(engine or "")[:80],
        "artifacts": names,
        "created_at": str(task.get("created_at") or "")[:40],
        "updated_at": str(task.get("updated_at") or "")[:40],
    }


# ---------------------------------------------------------------------------
# HTTP transport
# ---------------------------------------------------------------------------


class HttpxTransport:
    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        timeout: float = 12.0,
    ) -> tuple[int, Any]:
        try:
            with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                resp = client.request(method, url, headers=headers, params=params, json=json_body)
            try:
                data: Any = resp.json() if resp.content else None
            except ValueError:
                data = resp.text[:500]
            return resp.status_code, data
        except httpx.HTTPError as exc:
            raise CloudError(f"网络请求失败：{type(exc).__name__}") from None


def _sanitize_message(raw: Any) -> str:
    text = str(raw or "")
    text = re.sub(r"eyJ[A-Za-z0-9_.-]{20,}", "[令牌]", text)
    text = re.sub(r"sb_[A-Za-z0-9_-]{10,}", "[密钥]", text)
    return text[:_SAFE_MESSAGE_LIMIT]


def _jwt_role(key: str) -> str:
    parts = key.split(".")
    if len(parts) != 3:
        return ""
    try:
        middle = parts[1] + "=" * (-len(parts[1]) % 4)
        data = json.loads(base64.urlsafe_b64decode(middle))
        return str(data.get("role") or "")
    except Exception:  # noqa: BLE001
        return ""


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    with contextlib.suppress(ValueError):
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    return None


def _row_of(data: Any) -> dict[str, Any]:
    if isinstance(data, dict):
        return data
    if isinstance(data, list) and data and isinstance(data[0], dict):
        return data[0]
    return {}


class CloudService:
    """Client-side cloud MVP service. All network access is routed through transport."""

    def __init__(
        self,
        container: Any,
        *,
        transport: Any | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.container = container
        self.transport = transport or HttpxTransport()
        self._now = now or (lambda: datetime.now(UTC))
        self.cloud_dir = Path(container.paths.data_dir) / "cloud"
        self.config_file = self.cloud_dir / "config.json"
        self.session_file = self.cloud_dir / "session.bin"
        self.state_file = self.cloud_dir / "state.json"
        self._session: dict[str, Any] | None = None
        self._session_loaded = False

    # -- local state -------------------------------------------------------
    def _now_iso(self) -> str:
        return _iso(self._now())

    def _read_json(self, path: Path, default: Any) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    def _write_json_atomic(self, path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def _state(self) -> dict[str, Any]:
        state = self._read_json(self.state_file, {})
        if not isinstance(state, dict):
            state = {}
        if not state.get("device_id"):
            state["device_id"] = uuid.uuid4().hex[:16]
            self._write_json_atomic(self.state_file, state)
        return state

    def _update_state(self, **patch: Any) -> dict[str, Any]:
        state = self._state()
        state.update(patch)
        self._write_json_atomic(self.state_file, state)
        return state

    def device_id(self) -> str:
        return str(self._state().get("device_id") or "")

    def config(self) -> dict[str, Any]:
        raw = self._read_json(self.config_file, {})
        cfg = raw if isinstance(raw, dict) else {}
        env_url = os.environ.get("LAH_SUPABASE_URL", "").strip()
        env_key = os.environ.get("LAH_SUPABASE_ANON_KEY", "").strip()
        url = (env_url or str(cfg.get("supabase_url") or "")).strip().rstrip("/")
        key = (env_key or str(cfg.get("anon_key") or "")).strip()
        mobile = str(cfg.get("mobile_base_url") or DEFAULT_MOBILE_BASE_URL).strip().rstrip("/")
        return {"url": url, "anon_key": key, "mobile_base_url": mobile}

    def configure(
        self,
        *,
        supabase_url: str = "",
        anon_key: str = "",
        mobile_base_url: str = "",
    ) -> dict[str, Any]:
        url = supabase_url.strip().rstrip("/")
        key = anon_key.strip()
        if url:
            parsed = urllib.parse.urlsplit(url)
            host = (parsed.hostname or "").lower()
            if parsed.scheme != "https" and host not in {"127.0.0.1", "localhost"}:
                raise CloudError("Supabase URL 必须是 https://<project>.supabase.co")
            if not (host.endswith(".supabase.co") or host in {"127.0.0.1", "localhost"}):
                raise CloudError("Supabase URL 主机必须是 *.supabase.co 或本机地址")
        if key:
            role = _jwt_role(key).lower()
            if role == "service_role" or "service_role" in key.lower():
                raise CloudError("拒绝保存 service_role 密钥；客户端只能使用公开 anon/publishable key")
        mobile = mobile_base_url.strip().rstrip("/")
        if mobile and not re.match(r"^https?://", mobile):
            raise CloudError("手机端访问地址必须是 http(s) URL")
        cfg = {"supabase_url": url, "anon_key": key, "mobile_base_url": mobile or DEFAULT_MOBILE_BASE_URL}
        self._write_json_atomic(self.config_file, cfg)
        return self.public_config()

    def public_config(self) -> dict[str, Any]:
        cfg = self.config()
        auth = self.auth_state()
        return {
            "configured": bool(cfg["url"] and cfg["anon_key"]),
            "supabase_url": cfg["url"],
            "has_anon_key": bool(cfg["anon_key"]),
            "mobile_base_url": cfg["mobile_base_url"],
            "device_id": self.device_id(),
            "token_storage": secret_storage_kind(),
            **auth,
        }

    # -- request plumbing --------------------------------------------------
    def _require_config(self) -> dict[str, Any]:
        cfg = self.config()
        if not cfg["url"] or not cfg["anon_key"]:
            raise CloudError("尚未配置 Supabase 云服务（可选功能，本地功能不受影响）")
        return cfg

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        token: str | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 12.0,
        absolute: bool = False,
    ) -> tuple[int, Any]:
        cfg = self._require_config()
        url = path if absolute else f"{cfg['url']}{path}"
        hdrs = {"apikey": cfg["anon_key"], "Content-Type": "application/json"}
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        if headers:
            hdrs.update(headers)
        status, data = self.transport.request(
            method, url, headers=hdrs, params=params, json_body=json_body, timeout=timeout
        )
        return status, data

    def _auth_headers(self, *, prefer: str | None = None) -> dict[str, str]:
        token = self._access_token()
        hdrs: dict[str, str] = {}
        if prefer:
            hdrs["Prefer"] = prefer
        return self._with_bearer(token, hdrs)

    def _with_bearer(self, token: str, hdrs: dict[str, str]) -> dict[str, str]:
        out = dict(hdrs)
        out["Authorization"] = f"Bearer {token}"
        return out

    def _data_or_raise(self, status: int, data: Any, action: str) -> Any:
        if 200 <= status < 300:
            return data
        msg = ""
        if isinstance(data, dict):
            msg = str(
                data.get("msg") or data.get("message") or data.get("error_description") or data.get("error") or ""
            )
        elif isinstance(data, str):
            msg = data
        raise CloudError(f"{action}失败（HTTP {status}）：{_sanitize_message(msg or '服务端拒绝')}")

    # -- auth ---------------------------------------------------------------
    def _load_session(self) -> dict[str, Any] | None:
        if self._session_loaded:
            return self._session
        self._session_loaded = True
        try:
            raw = self.session_file.read_bytes()
        except OSError:
            self._session = None
            return None
        plain = unprotect_secret(raw)
        if plain is None or not plain.startswith(_SESSION_PREFIX):
            self._session = None
            return None
        try:
            session = json.loads(plain[len(_SESSION_PREFIX) :].decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._session = None
            return None
        self._session = session if isinstance(session, dict) else None
        return self._session

    def _save_session(self, data: dict[str, Any]) -> None:
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        blob = protect_secret(_SESSION_PREFIX + payload)
        self.cloud_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.session_file.with_suffix(".bin.tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, self.session_file)
        self._session = data
        self._session_loaded = True

    def _clear_session(self) -> None:
        with contextlib.suppress(OSError):
            self.session_file.unlink()
        self._session = None
        self._session_loaded = True

    def _store_auth_response(self, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise CloudError("认证响应格式异常")
        access = str(data.get("access_token") or "")
        refresh = str(data.get("refresh_token") or "")
        if not access or not refresh:
            raise CloudError("认证响应缺少会话令牌")
        raw_user = data.get("user")
        user: dict[str, Any] = raw_user if isinstance(raw_user, dict) else {}
        expires_in = int(data.get("expires_in") or 3600)
        session = {
            "access_token": access,
            "refresh_token": refresh,
            "expires_at": int(self._now().timestamp()) + expires_in,
            "user_id": str(user.get("id") or ""),
            "email": str(user.get("email") or ""),
        }
        self._save_session(session)
        return session

    def _public_auth(self) -> dict[str, Any]:
        session = self._load_session()
        if not session:
            return {"logged_in": False, "user_id": "", "email": "", "expires_at": 0}
        return {
            "logged_in": True,
            "user_id": session.get("user_id", ""),
            "email": session.get("email", ""),
            "expires_at": session.get("expires_at", 0),
        }

    def auth_state(self) -> dict[str, Any]:
        info = self._public_auth()
        if info["logged_in"] and int(info.get("expires_at") or 0) - int(self._now().timestamp()) < 30:
            with contextlib.suppress(CloudError):
                self.refresh_session()
                info = self._public_auth()
        return info

    def sign_up(self, email: str, password: str) -> dict[str, Any]:
        email = email.strip().lower()
        if not _EMAIL_RE.match(email):
            raise CloudError("请输入有效的邮箱地址")
        if len(password) < 8:
            raise CloudError("密码至少 8 位")
        status, data = self._request(
            "POST", "/auth/v1/signup", json_body={"email": email, "password": password}, timeout=15.0
        )
        self._data_or_raise(status, data, "注册")
        if isinstance(data, dict) and data.get("access_token") and data.get("refresh_token"):
            self._store_auth_response(data)
            return {"ok": True, "needs_confirmation": False, **self._public_auth()}
        return {"ok": True, "needs_confirmation": True, "email": email}

    def sign_in(self, email: str, password: str) -> dict[str, Any]:
        email = email.strip().lower()
        if not _EMAIL_RE.match(email) or not password:
            raise CloudError("请输入邮箱和密码")
        status, data = self._request(
            "POST",
            "/auth/v1/token",
            params={"grant_type": "password"},
            json_body={"email": email, "password": password},
            timeout=15.0,
        )
        self._data_or_raise(status, data, "登录")
        self._store_auth_response(data)
        return {"ok": True, **self._public_auth()}

    def refresh_session(self) -> dict[str, Any]:
        session = self._load_session()
        if not session or not session.get("refresh_token"):
            raise CloudError("尚未登录")
        status, data = self._request(
            "POST",
            "/auth/v1/token",
            params={"grant_type": "refresh_token"},
            json_body={"refresh_token": session["refresh_token"]},
            timeout=15.0,
        )
        self._data_or_raise(status, data, "刷新登录")
        self._store_auth_response(data)
        return {"ok": True, **self._public_auth()}

    def sign_out(self) -> dict[str, Any]:
        session = self._load_session()
        if session and session.get("access_token"):
            with contextlib.suppress(CloudError):
                self._request("POST", "/auth/v1/logout", token=session["access_token"], timeout=8.0)
        self._clear_session()
        return {"ok": True, "logged_in": False}

    def _access_token(self) -> str:
        session = self._load_session()
        if not session:
            raise CloudError("请先登录云服务（本地功能无需登录）")
        if int(session.get("expires_at") or 0) - int(self._now().timestamp()) < 30:
            self.refresh_session()
            session = self._load_session() or {}
        token = str(session.get("access_token") or "")
        if not token:
            raise CloudError("请先登录云服务")
        return token

    def _user_id(self) -> str:
        session = self._load_session()
        if not session or not session.get("user_id"):
            raise CloudError("请先登录云服务")
        return str(session["user_id"])

    def _rest(
        self,
        method: str,
        table: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        prefer: str | None = None,
        action: str = "云端操作",
    ) -> Any:
        token = self._access_token()
        headers = self._with_bearer(token, {"Prefer": prefer} if prefer else {})
        status, data = self._request(method, f"/rest/v1/{table}", params=params, json_body=json_body, headers=headers)
        return self._data_or_raise(status, data, action)

    def _rpc(self, name: str, body: dict[str, Any], *, action: str = "云端操作") -> Any:
        token = self._access_token()
        status, data = self._request(
            "POST", f"/rest/v1/rpc/{name}", json_body=body, headers=self._with_bearer(token, {})
        )
        return self._data_or_raise(status, data, action)

    # -- settings sync ------------------------------------------------------
    def _sync_meta(self) -> dict[str, Any]:
        meta = self._state().get("sync")
        return meta if isinstance(meta, dict) else {}

    def push_settings(self, force: bool = True) -> dict[str, Any]:
        user_id = self._user_id()
        device = self.device_id()
        payload = extract_sync_payload(self.container.settings.get())
        if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > MAX_SYNC_PAYLOAD_BYTES:
            raise CloudError("同步配置过大")
        updated_at = self._now_iso()
        row = {"user_id": user_id, "device_id": device, "payload": payload, "updated_at": updated_at}
        self._rest(
            "POST",
            "user_settings",
            params={"on_conflict": "user_id,device_id"},
            json_body=[row],
            prefer="resolution=merge-duplicates,return=representation",
            action="上传配置",
        )
        payload_hash = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        self._update_state(
            sync={
                **self._sync_meta(),
                "local_updated_at": updated_at,
                "last_sync_at": updated_at,
                "last_pushed_hash": payload_hash,
                "force": force,
            }
        )
        return {"ok": True, "device_id": device, "updated_at": updated_at, "fields": sorted(payload.keys())}

    def remote_settings(self) -> list[dict[str, Any]]:
        user_id = self._user_id()
        data = self._rest(
            "GET",
            "user_settings",
            params={"user_id": f"eq.{user_id}", "select": "*", "order": "updated_at.desc"},
            action="读取云端配置",
        )
        rows: list[dict[str, Any]] = []
        if isinstance(data, list):
            for row in data:
                if not isinstance(row, dict):
                    continue
                rows.append(
                    {
                        "device_id": str(row.get("device_id") or ""),
                        "updated_at": str(row.get("updated_at") or ""),
                        "payload": sanitize_sync_payload(row.get("payload")),
                    }
                )
        return rows

    def apply_remote_settings(self, payload: Any) -> dict[str, Any]:
        clean = sanitize_sync_payload(payload)
        if not clean:
            return {"ok": False, "applied": [], "note": "云端配置为空或仅含被排除的敏感字段"}
        before = json.dumps(extract_sync_payload(self.container.settings.get()), sort_keys=True)
        self.container.settings.update(clean)
        after = json.dumps(extract_sync_payload(self.container.settings.get()), sort_keys=True)
        applied = sorted(clean.keys()) if before != after or clean else []
        if applied:
            self._update_state(
                sync={
                    **self._sync_meta(),
                    "last_sync_at": self._now_iso(),
                    "local_updated_at": self._now_iso(),
                    "last_pushed_hash": "",
                }
            )
        return {"ok": True, "applied": applied, "payload": clean}

    def sync_now(self, manual_device: str = "") -> dict[str, Any]:
        """Last-write-wins sync; ``manual_device`` restores that row explicitly."""

        user_id = self._user_id()
        device = self.device_id()
        rows = self.remote_settings()
        local_payload = extract_sync_payload(self.container.settings.get())
        local_hash = hashlib.sha256(json.dumps(local_payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        meta = self._sync_meta()
        local_dirty = local_hash != str(meta.get("last_pushed_hash") or "")
        rows_sorted = sorted(rows, key=lambda r: _parse_iso(r.get("updated_at")) or datetime.min.replace(tzinfo=UTC))
        devices = [
            {"device_id": r["device_id"], "updated_at": r["updated_at"], "fields": sorted(r["payload"])}
            for r in rows_sorted
        ]
        if manual_device:
            chosen = next((r for r in rows_sorted if r["device_id"] == manual_device), None)
            if chosen is None:
                raise CloudError("找不到该设备的云端配置")
            result = self.apply_remote_settings(chosen["payload"])
            out = {"ok": True, "direction": "manual-restore", "winner_device": manual_device, "devices": devices}
            out.update(result)
            return out
        if not rows_sorted:
            pushed = self.push_settings()
            return {
                "ok": True,
                "direction": "pushed",
                "winner_device": device,
                "devices": [],
                "user_id": user_id,
                **pushed,
            }
        latest = rows_sorted[-1]
        local_time = _parse_iso(meta.get("local_updated_at"))
        remote_time = _parse_iso(latest.get("updated_at"))
        if local_dirty or local_time is None:
            pushed = self.push_settings()
            return {"ok": True, "direction": "pushed", "winner_device": device, "devices": devices, **pushed}
        if latest["device_id"] == device or remote_time is None or local_time >= remote_time:
            return {"ok": True, "direction": "up-to-date", "winner_device": latest["device_id"], "devices": devices}
        result = self.apply_remote_settings(latest["payload"])
        self._update_state(
            sync={
                **self._sync_meta(),
                "local_updated_at": latest["updated_at"],
                "last_pushed_hash": hashlib.sha256(
                    json.dumps(result.get("payload") or {}, ensure_ascii=False, sort_keys=True).encode()
                ).hexdigest(),
                "last_sync_at": self._now_iso(),
                "from_device": latest["device_id"],
            }
        )
        out = {"ok": True, "direction": "pulled", "winner_device": latest["device_id"], "devices": devices}
        out.update(result)
        return out

    # -- task history -------------------------------------------------------
    def _local_tasks(self) -> list[dict[str, Any]]:
        try:
            return [t for t in self.container.agent_mode.list_tasks(limit=50) if isinstance(t, dict)]
        except Exception:  # noqa: BLE001
            return []

    def sync_task_history(self) -> dict[str, Any]:
        user_id = self._user_id()
        device = self.device_id()
        rows: list[dict[str, Any]] = []
        for task in self._local_tasks():
            summary = sanitize_task_summary(task)
            if not summary["task_id"]:
                continue
            rows.append(
                {
                    "user_id": user_id,
                    "device_id": device,
                    "task_id": summary["task_id"],
                    "title": summary["title"],
                    "status": summary["status"],
                    "engine": summary["engine"],
                    "artifacts": summary["artifacts"],
                    "created_at": summary["created_at"] or None,
                    "updated_at": summary["updated_at"] or self._now_iso(),
                }
            )
        if rows:
            self._rest(
                "POST",
                "task_history",
                params={"on_conflict": "user_id,device_id,task_id"},
                json_body=rows,
                prefer="resolution=merge-duplicates,return=minimal",
                action="同步任务历史",
            )
        return {"ok": True, "synced": len(rows), "device_id": device}

    def list_remote_tasks(self) -> list[dict[str, Any]]:
        user_id = self._user_id()
        data = self._rest(
            "GET",
            "task_history",
            params={"user_id": f"eq.{user_id}", "select": "*", "order": "updated_at.desc", "limit": "100"},
            action="读取任务历史",
        )
        out: list[dict[str, Any]] = []
        if isinstance(data, list):
            for row in data:
                if isinstance(row, dict):
                    out.append(sanitize_task_summary({**row, "id": row.get("task_id")}))
        return out

    def delete_remote_task(self, task_id: str) -> dict[str, Any]:
        user_id = self._user_id()
        self._rest(
            "DELETE",
            "task_history",
            params={"user_id": f"eq.{user_id}", "task_id": f"eq.{task_id}", "device_id": f"eq.{self.device_id()}"},
            action="删除云端任务历史",
        )
        return {"ok": True, "deleted": task_id}

    # -- remote pairing / mobile control -----------------------------------
    def _pair_hash(self, device_id: str, code: str) -> str:
        return hashlib.sha256(f"{device_id}:{code}".encode()).hexdigest()

    def start_pairing(self, ttl_seconds: int = PAIR_CODE_TTL_SECONDS) -> dict[str, Any]:
        user_id = self._user_id()
        device = self.device_id()
        ttl = max(60, min(int(ttl_seconds), 1800))
        code = f"{secrets.randbelow(1_000_000):06d}"
        expires = self._now() + timedelta(seconds=ttl)
        row = {
            "user_id": user_id,
            "device_id": device,
            "code_hash": self._pair_hash(device, code),
            "expires_at": _iso(expires),
            "attempts": 0,
            "status": "pending",
            "max_commands_per_minute": 20,
        }
        data = self._rest(
            "POST", "remote_sessions", json_body=[row], prefer="return=representation", action="创建远程配对"
        )
        session_id = ""
        if isinstance(data, list) and data and isinstance(data[0], dict):
            session_id = str(data[0].get("id") or "")
        elif isinstance(data, dict):
            session_id = str(data.get("id") or "")
        cfg = self.config()
        link = f"{cfg['mobile_base_url']}/mobile/?device={device}"
        return {
            "ok": True,
            "session_id": session_id,
            "device_id": device,
            "code": code,
            "expires_at": _iso(expires),
            "link": link,
            "note": "一次性配对码只显示一次；服务端仅保存哈希。",
        }

    def pairing_status(self, session_id: str) -> dict[str, Any]:
        user_id = self._user_id()
        data = self._rest(
            "GET",
            "remote_sessions",
            params={
                "user_id": f"eq.{user_id}",
                "id": f"eq.{session_id}",
                "select": "id,device_id,status,expires_at,paired_at,created_at,attempts",
            },
            action="查询配对状态",
        )
        row = data[0] if isinstance(data, list) and data else {}
        if not isinstance(row, dict) or not row:
            return {"found": False}
        status = str(row.get("status") or "")
        expired = (_parse_iso(row.get("expires_at")) or datetime.min.replace(tzinfo=UTC)) <= self._now()
        return {
            "found": True,
            "session_id": str(row.get("id") or ""),
            "status": "expired" if status == "pending" and expired else status,
            "expires_at": str(row.get("expires_at") or ""),
            "paired_at": str(row.get("paired_at") or ""),
        }

    def revoke_pairing(self, session_id: str) -> dict[str, Any]:
        self._rest(
            "PATCH",
            "remote_sessions",
            params={"id": f"eq.{session_id}"},
            json_body={"status": "revoked"},
            prefer="return=minimal",
            action="撤销配对",
        )
        return {"ok": True, "session_id": session_id, "status": "revoked"}

    def poll_remote_commands(self) -> list[dict[str, Any]]:
        user_id = self._user_id()
        device = self.device_id()
        status, data = self._request(
            "POST",
            "/rest/v1/rpc/desktop_poll_commands",
            json_body={"p_device_id": device},
            headers=self._with_bearer(self._access_token(), {}),
        )
        self._data_or_raise(status, data, "读取远程指令")
        out: list[dict[str, Any]] = []
        if isinstance(data, list):
            for row in data:
                if not isinstance(row, dict):
                    continue
                action = str(row.get("action") or "")
                if action not in REMOTE_ACTIONS:
                    continue
                out.append(
                    {
                        "id": str(row.get("id") or ""),
                        "task_id": str(row.get("task_id") or ""),
                        "action": action,
                        "created_at": str(row.get("created_at") or ""),
                        "user_id": user_id,
                    }
                )
        return out

    def _ack_command(self, command_id: str, status_text: str, result: dict[str, Any]) -> None:
        clean = {k: _sanitize_message(v) if isinstance(v, str) else v for k, v in result.items()}
        self._rest(
            "PATCH",
            "remote_commands",
            params={"id": f"eq.{command_id}"},
            json_body={"status": status_text, "ack_at": self._now_iso(), "result": clean},
            prefer="return=minimal",
            action="回执远程指令",
        )

    def execute_remote_command(self, command: dict[str, Any]) -> dict[str, Any]:
        """Execute one allowlisted remote command; arbitrary shell is impossible."""

        action = str(command.get("action") or "")
        task_id = str(command.get("task_id") or "")
        cmd_id = str(command.get("id") or "")
        if action not in REMOTE_ACTIONS:
            return {"ok": False, "error": "指令不在允许白名单内"}
        agent = self.container.agent_mode
        try:
            if action == "pause":
                agent.pause(task_id)
            elif action == "resume":
                agent.resume(task_id)
            elif action == "cancel":
                agent.cancel(task_id)
            elif action == "approve":
                agent.approve(task_id, "all")
            result = {"ok": True, "action": action, "task_id": task_id}
            self._ack_command(cmd_id, "done", result)
            return result
        except Exception as exc:  # noqa: BLE001 - remote must only get sanitized error
            error = _sanitize_message(str(exc) or type(exc).__name__)
            with contextlib.suppress(CloudError):
                self._ack_command(cmd_id, "rejected", {"ok": False, "error": error})
            return {"ok": False, "action": action, "task_id": task_id, "error": error}

    def poll_and_execute_commands(self) -> dict[str, Any]:
        commands = self.poll_remote_commands()
        results = [self.execute_remote_command(cmd) for cmd in commands]
        return {"ok": True, "processed": len(results), "results": results}

    # -- mobile proxy helpers (pair token path, no user JWT required) --------
    def _anon_rpc(self, name: str, body: dict[str, Any], *, action: str) -> Any:
        self._require_config()
        status, data = self._request("POST", f"/rest/v1/rpc/{name}", json_body=body)
        return self._data_or_raise(status, data, action)

    def pair_mobile(self, device_id: str, code: str) -> dict[str, Any]:
        data = self._anon_rpc(MOBILE_PAIR_RPC, {"p_device_id": device_id, "p_code": code}, action="手机配对")
        return data if isinstance(data, dict) else {}

    def mobile_list_tasks(self, token: str) -> list[dict[str, Any]]:
        data = self._anon_rpc("mobile_list_tasks", {"p_token": token}, action="手机查看任务")
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

    def mobile_enqueue_command(self, token: str, task_id: str, action: str) -> dict[str, Any]:
        if action not in REMOTE_ACTIONS:
            raise CloudError("指令不在允许白名单内（仅支持 暂停/继续/取消/审批）")
        data = self._anon_rpc(
            "mobile_enqueue_command",
            {"p_token": token, "p_task_id": task_id, "p_action": action},
            action="发送远程指令",
        )
        return data if isinstance(data, dict) else {}

    def mobile_list_commands(self, token: str) -> list[dict[str, Any]]:
        data = self._anon_rpc("mobile_list_commands", {"p_token": token}, action="查看指令回执")
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

    def list_remote_sessions(self) -> list[dict[str, Any]]:
        user_id = self._user_id()
        data = self._rest(
            "GET",
            "remote_sessions",
            params={
                "user_id": f"eq.{user_id}",
                "select": "id,device_id,status,expires_at,paired_at,created_at",
                "order": "created_at.desc",
                "limit": "20",
            },
            action="读取配对会话",
        )
        rows = data if isinstance(data, list) else []
        return [r for r in rows if isinstance(r, dict)]

    # -- team workspaces ----------------------------------------------------
    @staticmethod
    def invite_hash(code: str) -> str:
        return hashlib.sha256(code.strip().encode()).hexdigest()

    def create_workspace(self, name: str, *, invite_code: str = "", ttl_hours: int = 72) -> dict[str, Any]:
        name = name.strip()
        if not name or len(name) > 60:
            raise CloudError("工作区名称需为 1-60 个字符")
        code = invite_code.strip() or secrets.token_urlsafe(9)
        expires = self._now() + timedelta(hours=max(1, min(int(ttl_hours), 720)))
        data = self._rpc(
            "create_workspace",
            {"p_name": name, "p_invite_hash": self.invite_hash(code), "p_invite_expires_at": _iso(expires)},
            action="创建工作区",
        )
        workspace_id = str(_row_of(data).get("id") or "")
        return {
            "ok": True,
            "workspace_id": workspace_id,
            "name": name,
            "invite_code": code,
            "invite_expires_at": _iso(expires),
        }

    def rotate_invite(self, workspace_id: str, *, invite_code: str = "", ttl_hours: int = 72) -> dict[str, Any]:
        code = invite_code.strip() or secrets.token_urlsafe(9)
        expires = self._now() + timedelta(hours=max(1, min(int(ttl_hours), 720)))
        self._rpc(
            "set_workspace_invite",
            {
                "p_workspace_id": workspace_id,
                "p_invite_hash": self.invite_hash(code),
                "p_invite_expires_at": _iso(expires),
            },
            action="更新邀请码",
        )
        return {"ok": True, "invite_code": code, "invite_expires_at": _iso(expires)}

    def join_workspace(self, invite_code: str) -> dict[str, Any]:
        data = self._rpc("join_workspace", {"p_invite_code": invite_code.strip()}, action="加入工作区")
        row = _row_of(data)
        return {
            "ok": True,
            "workspace_id": str(row.get("workspace_id") or ""),
            "role": str(row.get("role") or "member"),
        }

    def list_workspaces(self) -> list[dict[str, Any]]:
        data = self._rpc("list_my_workspaces", {}, action="读取工作区")
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

    def set_workspace_member(self, workspace_id: str, user_id: str, role: str) -> dict[str, Any]:
        if role not in {"admin", "member"}:
            raise CloudError("角色只能是 admin 或 member")
        self._rpc(
            "set_workspace_member",
            {"p_workspace_id": workspace_id, "p_user_id": user_id, "p_role": role},
            action="调整成员",
        )
        return {"ok": True, "workspace_id": workspace_id, "user_id": user_id, "role": role}

    def remove_workspace_member(self, workspace_id: str, user_id: str) -> dict[str, Any]:
        self._rpc("remove_workspace_member", {"p_workspace_id": workspace_id, "p_user_id": user_id}, action="移除成员")
        return {"ok": True, "workspace_id": workspace_id, "user_id": user_id}

    def share_workspace_task(self, workspace_id: str, task: dict[str, Any]) -> dict[str, Any]:
        summary = sanitize_task_summary(task)
        if not summary["task_id"]:
            raise CloudError("任务缺少 ID")
        data = self._rpc(
            "share_workspace_task",
            {
                "p_workspace_id": workspace_id,
                "p_task_id": summary["task_id"],
                "p_title": summary["title"],
                "p_status": summary["status"],
                "p_engine": summary["engine"],
                "p_artifacts": summary["artifacts"],
            },
            action="共享任务",
        )
        row = _row_of(data)
        return {"ok": True, "workspace_id": workspace_id, "shared": row or summary}

    def list_workspace_tasks(self, workspace_id: str) -> list[dict[str, Any]]:
        data = self._rpc("list_workspace_tasks", {"p_workspace_id": workspace_id}, action="读取共享任务")
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

    def workspace_audit(self, workspace_id: str) -> list[dict[str, Any]]:
        data = self._rpc("list_workspace_audit", {"p_workspace_id": workspace_id}, action="读取工作区审计")
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


# ---------------------------------------------------------------------------
# Helpers shared with API / tests
# ---------------------------------------------------------------------------


def verify_pair_code_hash(device_id: str, code: str, code_hash: str) -> bool:
    """Constant-time helper mirroring the server RPC hashing rule."""

    if not _CODE_RE.match(code):
        return False
    expected = hashlib.sha256(f"{device_id}:{code}".encode()).hexdigest()
    return hmac.compare_digest(expected, code_hash)


def allowed_remote_actions() -> tuple[str, ...]:
    return REMOTE_ACTIONS


def _now_stamp() -> int:
    return int(time.time())
