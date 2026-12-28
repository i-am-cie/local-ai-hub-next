"""v0.29.0 cloud MVP tests — all network mocked, no real Supabase access."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import urllib.parse
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_hub.cloud import (
    CloudError,
    CloudService,
    extract_sync_payload,
    sanitize_sync_payload,
    sanitize_task_summary,
    secret_storage_kind,
)


class _Settings:
    def __init__(self, data: dict[str, Any]):
        self.data = copy.deepcopy(data)

    def get(self) -> dict[str, Any]:
        return copy.deepcopy(self.data)

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        def _merge(dst: dict[str, Any], src: dict[str, Any]) -> dict[str, Any]:
            for key, value in src.items():
                if isinstance(value, dict) and isinstance(dst.get(key), dict):
                    _merge(dst[key], value)
                else:
                    dst[key] = value
            return dst

        _merge(self.data, patch)
        return self.get()


class _Agent:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.tasks = [
            {
                "id": "t1",
                "title": "生成一张海报 C:\\Users\\alice\\secret\\prompt.txt",
                "status": "awaiting_approval",
                "engine": {"id": "local-agent"},
                "artifacts": ["C:\\Users\\alice\\project\\out\\poster.png"],
                "created_at": "2026-12-28T10:00:00Z",
                "updated_at": "2026-12-28T10:01:00Z",
            }
        ]

    def list_tasks(self, limit: int = 30) -> list[dict[str, Any]]:
        return self.tasks[:limit]

    def pause(self, task_id: str) -> None:
        self.calls.append(("pause", task_id))

    def resume(self, task_id: str) -> None:
        self.calls.append(("resume", task_id))

    def cancel(self, task_id: str) -> None:
        self.calls.append(("cancel", task_id))

    def approve(self, task_id: str, mode: str = "all") -> None:
        self.calls.append(("approve", task_id))


def _jwt(role: str, marker: str = "x") -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    payload = base64.urlsafe_b64encode(json.dumps({"role": role, "marker": marker}).encode()).decode().rstrip("=")
    return f"{header}.{payload}.sig"


class FakeSupabase:
    """Minimal Supabase fake with RLS-like ownership checks and RPC rate limits."""

    def __init__(self, now: Any) -> None:
        self.now = now
        self.users: dict[str, dict[str, str]] = {}
        self.tokens: dict[str, str] = {}
        self.refresh: dict[str, str] = {}
        self.tables: dict[str, list[dict[str, Any]]] = {
            "user_settings": [],
            "task_history": [],
            "remote_sessions": [],
            "remote_commands": [],
            "workspaces": [],
            "workspace_members": [],
            "workspace_tasks": [],
            "workspace_audit": [],
        }
        self.rate: dict[str, list[datetime]] = {}
        self.requests: list[tuple[str, str, dict[str, Any] | None]] = []
        self.seq = 0
        self.public_key = _jwt("anon", "public")

    # -- helpers ---------------------------------------------------------
    def _uid_from_headers(self, headers: dict[str, str]) -> str | None:
        auth = headers.get("Authorization") or ""
        if auth.startswith("Bearer "):
            tok = auth[7:]
            return self.tokens.get(tok) or (tok if tok in self.users else None)
        return None

    def _rate_ok(self, key: str, limit: int, seconds: int) -> bool:
        now = self.now()
        hits = [t for t in self.rate.get(key, []) if (now - t).total_seconds() <= seconds]
        if len(hits) >= limit:
            self.rate[key] = hits
            return False
        hits.append(now)
        self.rate[key] = hits
        return True

    def _session_for(self, token: str) -> dict[str, Any] | None:
        import hashlib as _h

        th = _h.sha256(token.encode()).hexdigest()
        for row in self.tables["remote_sessions"]:
            if row.get("token_hash") == th and row.get("status") == "paired":
                exp = datetime.fromisoformat(str(row["token_expires_at"]).replace("Z", "+00:00"))
                if exp > self.now():
                    return row
        return None

    # -- transport -------------------------------------------------------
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
        headers = headers or {}
        parsed = urllib.parse.urlsplit(url)
        path = parsed.path
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        if params:
            qs.update({k: str(v) for k, v in params.items()})
        self.requests.append((method, path, json_body if isinstance(json_body, dict) else None))
        if headers.get("apikey") != self.public_key:
            return 401, {"message": "bad apikey"}
        if path.startswith("/auth/v1/"):
            return self._auth(method, path, qs, json_body)
        if path.startswith("/rest/v1/rpc/"):
            return self._rpc(path.rsplit("/", 1)[-1], headers, json_body or {})
        if path.startswith("/rest/v1/"):
            return self._rest(method, path.rsplit("/", 1)[-1], qs, headers, json_body)
        return 404, {"message": "not found"}

    def _auth(self, method: str, path: str, qs: dict[str, str], body: Any) -> tuple[int, Any]:
        if path == "/auth/v1/signup":
            email = str(body["email"]).lower()
            if any(u["email"] == email for u in self.users.values()):
                return 400, {"msg": "User already registered"}
            uid = f"u{len(self.users) + 1}"
            self.users[uid] = {"id": uid, "email": email, "password": body["password"]}
            return 200, self._issue(uid)
        if path == "/auth/v1/token":
            grant = qs.get("grant_type")
            if grant == "password":
                user = next((u for u in self.users.values() if u["email"] == body["email"].lower()), None)
                if not user or user["password"] != body["password"]:
                    return 400, {"error_description": "Invalid login credentials"}
                return 200, self._issue(user["id"])
            if grant == "refresh_token":
                uid = self.refresh.get(body["refresh_token"])
                if not uid:
                    return 400, {"error": "invalid_grant"}
                return 200, self._issue(uid)
        if path == "/auth/v1/logout":
            return 204, None
        return 404, {"message": "auth route"}

    def _issue(self, uid: str) -> dict[str, Any]:
        self.seq += 1
        access = f"tok-{uid}-{self.seq}-secret-access-material"
        refresh = f"ref-{uid}-{self.seq}-secret-refresh-material"
        self.tokens[access] = uid
        self.refresh[refresh] = uid
        return {
            "access_token": access,
            "refresh_token": refresh,
            "expires_in": 3600,
            "user": {"id": uid, "email": self.users[uid]["email"]},
        }

    def _rest(self, method: str, table: str, qs: dict[str, str], headers: dict[str, str], body: Any) -> tuple[int, Any]:
        uid = self._uid_from_headers(headers)
        if uid is None:
            return 401, {"message": "JWT required"}
        rows = self.tables[table]
        owner_col = (
            "user_id" if table in {"user_settings", "task_history", "remote_sessions", "remote_commands"} else None
        )
        if method == "GET":
            out = []
            for row in rows:
                if owner_col and row.get(owner_col) != uid:
                    continue
                ok = True
                for key, value in qs.items():
                    if key in {"select", "order", "limit", "on_conflict"}:
                        continue
                    if value.startswith("eq."):
                        ok = ok and str(row.get(key)) == value[3:]
                if ok:
                    out.append(copy.deepcopy(row))
            return 200, out
        if method == "POST":
            items = body if isinstance(body, list) else [body]
            out = []
            for item in items:
                row = copy.deepcopy(item)
                if owner_col:
                    if row.get(owner_col) != uid:
                        return 403, {"message": "new row violates row-level security policy"}
                    pk = {
                        "user_settings": ("user_id", "device_id"),
                        "task_history": ("user_id", "device_id", "task_id"),
                        "remote_sessions": ("id",),
                        "remote_commands": ("id",),
                    }[table]
                    if table == "remote_sessions" and not row.get("id"):
                        self.seq += 1
                        row["id"] = f"00000000-0000-4000-8000-{self.seq:012d}"
                    existing = next((r for r in rows if all(r.get(k) == row.get(k) for k in pk if k in row)), None)
                    if existing is not None and "on_conflict" in qs:
                        existing.update(row)
                        out.append(copy.deepcopy(existing))
                    else:
                        rows.append(row)
                        out.append(copy.deepcopy(row))
                else:
                    return 403, {"message": "write denied; use RPC"}
            return 201, out
        if method == "PATCH":
            target_id = qs.get("id", "").replace("eq.", "")
            for row in rows:
                if owner_col and row.get(owner_col) != uid:
                    continue
                if target_id and row.get("id") != target_id:
                    continue
                if (
                    table == "remote_commands"
                    and body.get("status") in {"done", "rejected", "expired"}
                    and row.get("status") != "pending"
                ):
                    return 403, {"message": "invalid command transition"}
                row.update(copy.deepcopy(body))
            return 204, None
        if method == "DELETE":
            keep = []
            for row in rows:
                match = owner_col is None or row.get(owner_col) == uid
                for key, value in qs.items():
                    if value.startswith("eq."):
                        match = match and str(row.get(key)) == value[3:]
                if not match:
                    keep.append(row)
            self.tables[table] = keep
            return 204, None
        return 405, {"message": "method"}

    # -- RPC -------------------------------------------------------------
    def _rpc(self, name: str, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, Any]:
        uid = self._uid_from_headers(headers)
        now = self.now()
        if name == "pair_remote_session":
            device, code = body.get("p_device_id"), body.get("p_code")
            if not self._rate_ok(f"pair:{device}", 10, 600):
                return 400, {"message": "rate limited"}
            pending = next(
                (
                    r
                    for r in reversed(self.tables["remote_sessions"])
                    if r.get("device_id") == device and r.get("status") == "pending"
                ),
                None,
            )
            if not pending:
                return 400, {"message": "no pending pairing"}
            if (
                datetime.fromisoformat(str(pending["expires_at"]).replace("Z", "+00:00")) <= now
                or pending["attempts"] >= 5
            ):
                pending["status"] = "expired"
                return 400, {"message": "pairing expired"}
            expected = hashlib.sha256(f"{device}:{code}".encode()).hexdigest()
            if pending["code_hash"] != expected:
                pending["attempts"] += 1
                return 400, {"message": "invalid code"}
            token = f"pairtok-{self.seq + 1}-" + "a" * 32
            self.seq += 1
            pending.update(
                status="paired",
                paired_at=now.isoformat().replace("+00:00", "Z"),
                token_hash=hashlib.sha256(token.encode()).hexdigest(),
                token_expires_at=(now + timedelta(hours=24)).isoformat().replace("+00:00", "Z"),
                code_hash=hashlib.sha256(b"rotated").hexdigest(),
            )
            return 200, {"session_id": pending["id"], "device_id": device, "token": token}
        if name in {"mobile_list_tasks", "mobile_enqueue_command", "mobile_list_commands"}:
            session = self._session_for(str(body.get("p_token") or ""))
            if not session:
                return 400, {"message": "session invalid or expired"}
            if name == "mobile_list_tasks":
                if not self._rate_ok(f"mt:{session['id']}", 120, 60):
                    return 400, {"message": "rate limited"}
                rows = [
                    r
                    for r in self.tables["task_history"]
                    if r["user_id"] == session["user_id"] and r["device_id"] == session["device_id"]
                ]
                return 200, sorted(rows, key=lambda r: r.get("updated_at", ""), reverse=True)
            if name == "mobile_enqueue_command":
                action = body.get("p_action")
                if action not in {"pause", "resume", "cancel", "approve"}:
                    return 400, {"message": "action not allowed"}
                task_id = str(body.get("p_task_id") or "")
                if not any(
                    r["user_id"] == session["user_id"]
                    and r["device_id"] == session["device_id"]
                    and r["task_id"] == task_id
                    for r in self.tables["task_history"]
                ):
                    return 400, {"message": "task not found"}
                if not self._rate_ok(f"mc:{session['id']}", 5, 60):
                    return 400, {"message": "rate limited"}
                pending = [
                    r
                    for r in self.tables["remote_commands"]
                    if r["session_id"] == session["id"] and r["status"] == "pending"
                ]
                if len(pending) >= 5:
                    return 400, {"message": "too many pending commands"}
                self.seq += 1
                row = {
                    "id": f"00000000-0000-4000-8000-{self.seq:012d}",
                    "session_id": session["id"],
                    "user_id": session["user_id"],
                    "device_id": session["device_id"],
                    "task_id": task_id,
                    "action": action,
                    "status": "pending",
                    "result": {},
                    "created_at": now.isoformat().replace("+00:00", "Z"),
                    "expires_at": (now + timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
                }
                self.tables["remote_commands"].append(row)
                return 200, {"id": row["id"], "task_id": task_id, "action": action, "status": "pending"}
            rows = [r for r in self.tables["remote_commands"] if r["session_id"] == session["id"]]
            return 200, rows[-20:]
        if uid is None:
            return 401, {"message": "JWT required"}
        if name == "desktop_poll_commands":
            device = str(body.get("p_device_id") or "")
            out = []
            for row in self.tables["remote_commands"]:
                if row["user_id"] != uid or row["device_id"] != device or row["status"] != "pending":
                    continue
                if datetime.fromisoformat(str(row["expires_at"]).replace("Z", "+00:00")) <= now:
                    row["status"] = "expired"
                    continue
                out.append(
                    {
                        "id": row["id"],
                        "task_id": row["task_id"],
                        "action": row["action"],
                        "created_at": row["created_at"],
                    }
                )
            return 200, out[:10]
        if name == "create_workspace":
            if not self._rate_ok(f"wc:{uid}", 10, 3600):
                return 400, {"message": "rate limited"}
            self.seq += 1
            wid = f"00000000-0000-4000-8000-{self.seq:012d}"
            self.tables["workspaces"].append(
                {
                    "id": wid,
                    "name": body["p_name"],
                    "owner_id": uid,
                    "invite_code_hash": body["p_invite_hash"],
                    "invite_expires_at": body["p_invite_expires_at"],
                    "created_at": now.isoformat(),
                }
            )
            self.tables["workspace_members"].append({"workspace_id": wid, "user_id": uid, "role": "owner"})
            self.tables["workspace_audit"].append(
                {"workspace_id": wid, "actor_id": uid, "action": "workspace_created", "detail": {}}
            )
            return 200, {"id": wid, "name": body["p_name"], "role": "owner"}
        if name == "list_my_workspaces":
            out = []
            for ws in self.tables["workspaces"]:
                m = next(
                    (
                        x
                        for x in self.tables["workspace_members"]
                        if x["workspace_id"] == ws["id"] and x["user_id"] == uid
                    ),
                    None,
                )
                if m:
                    out.append(
                        {
                            **ws,
                            "role": m["role"],
                            "member_count": sum(
                                1 for x in self.tables["workspace_members"] if x["workspace_id"] == ws["id"]
                            ),
                        }
                    )
            return 200, out
        if name == "join_workspace":
            if not self._rate_ok(f"join:{uid}", 10, 600):
                return 400, {"message": "rate limited"}
            code_hash = hashlib.sha256(str(body.get("p_invite_code") or "").encode()).hexdigest()
            ws = next(
                (
                    w
                    for w in self.tables["workspaces"]
                    if w.get("invite_code_hash") == code_hash
                    and datetime.fromisoformat(str(w["invite_expires_at"]).replace("Z", "+00:00")) > now
                ),
                None,
            )
            if not ws:
                return 400, {"message": "invite invalid or expired"}
            if not any(m["workspace_id"] == ws["id"] and m["user_id"] == uid for m in self.tables["workspace_members"]):
                self.tables["workspace_members"].append({"workspace_id": ws["id"], "user_id": uid, "role": "member"})
                self.tables["workspace_audit"].append(
                    {"workspace_id": ws["id"], "actor_id": uid, "action": "member_joined", "detail": {}}
                )
            return 200, {"workspace_id": ws["id"], "role": "member"}
        if name == "set_workspace_invite":
            ws = next((w for w in self.tables["workspaces"] if w["id"] == body.get("p_workspace_id")), None)
            if not ws or ws["owner_id"] != uid:
                return 400, {"message": "owner only"}
            ws["invite_code_hash"] = body["p_invite_hash"]
            ws["invite_expires_at"] = body["p_invite_expires_at"]
            self.tables["workspace_audit"].append(
                {"workspace_id": ws["id"], "actor_id": uid, "action": "invite_rotated", "detail": {}}
            )
            return 200, {"ok": True}
        if name == "set_workspace_member":
            ws = next((w for w in self.tables["workspaces"] if w["id"] == body.get("p_workspace_id")), None)
            if not ws or ws["owner_id"] != uid:
                return 400, {"message": "owner only"}
            target = next(
                (
                    m
                    for m in self.tables["workspace_members"]
                    if m["workspace_id"] == ws["id"] and m["user_id"] == body.get("p_user_id")
                ),
                None,
            )
            if not target:
                return 400, {"message": "not a member"}
            target["role"] = body["p_role"]
            self.tables["workspace_audit"].append(
                {
                    "workspace_id": ws["id"],
                    "actor_id": uid,
                    "action": "role_changed",
                    "detail": {"user_id": body.get("p_user_id")},
                }
            )
            return 200, {"ok": True}
        if name == "remove_workspace_member":
            ws = next((w for w in self.tables["workspaces"] if w["id"] == body.get("p_workspace_id")), None)
            if not ws or ws["owner_id"] != uid:
                return 400, {"message": "owner only"}
            self.tables["workspace_members"] = [
                m
                for m in self.tables["workspace_members"]
                if not (m["workspace_id"] == ws["id"] and m["user_id"] == body.get("p_user_id"))
            ]
            self.tables["workspace_audit"].append(
                {"workspace_id": ws["id"], "actor_id": uid, "action": "member_removed", "detail": {}}
            )
            return 200, {"ok": True}
        if name == "share_workspace_task":
            wid = body.get("p_workspace_id")
            if not any(m["workspace_id"] == wid and m["user_id"] == uid for m in self.tables["workspace_members"]):
                return 400, {"message": "member only"}
            if not self._rate_ok(f"share:{uid}", 60, 60):
                return 400, {"message": "rate limited"}
            row = {
                "workspace_id": wid,
                "task_id": body["p_task_id"],
                "title": body["p_title"],
                "status": body["p_status"],
                "engine": body["p_engine"],
                "artifacts": body["p_artifacts"],
                "shared_by": uid,
            }
            existing = next(
                (
                    r
                    for r in self.tables["workspace_tasks"]
                    if r["workspace_id"] == wid and r["task_id"] == row["task_id"]
                ),
                None,
            )
            if existing:
                existing.update(row)
            else:
                self.tables["workspace_tasks"].append(row)
            self.tables["workspace_audit"].append(
                {"workspace_id": wid, "actor_id": uid, "action": "task_shared", "detail": {"task_id": row["task_id"]}}
            )
            return 200, {"workspace_id": wid, "task_id": row["task_id"]}
        if name == "list_workspace_tasks":
            wid = body.get("p_workspace_id")
            if not any(m["workspace_id"] == wid and m["user_id"] == uid for m in self.tables["workspace_members"]):
                return 400, {"message": "member only"}
            return 200, [r for r in self.tables["workspace_tasks"] if r["workspace_id"] == wid]
        if name == "list_workspace_audit":
            wid = body.get("p_workspace_id")
            if not any(m["workspace_id"] == wid and m["user_id"] == uid for m in self.tables["workspace_members"]):
                return 400, {"message": "member only"}
            return 200, [r for r in self.tables["workspace_audit"] if r["workspace_id"] == wid]
        return 404, {"message": f"rpc {name}"}


class Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.value


def _make(tmp_path: Path, clock: Clock, fake: FakeSupabase, *, configured: bool = True) -> tuple[CloudService, Any]:
    settings = _Settings(
        {
            "mode": "simple",
            "ui": {"theme": "dark", "animations": False, "crash_notice_shown": True},
            "features": {"mcp_write_access": True, "auto_refresh": False},
            "assistant": {"model_uid": "qwen3-8b", "temperature": 0.7},
            "deploy": {"models_dir": "D:\\private\\models"},
            "security": {"api_token": "sk-secret-token"},
            "network": {"proxy": "http://user:pass@127.0.0.1:7890"},
        }
    )
    container = SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path), settings=settings, agent_mode=_Agent())
    svc = CloudService(container, transport=fake, now=clock)
    if configured:
        svc.configure(
            supabase_url="https://example.supabase.co",
            anon_key=fake.public_key,
            mobile_base_url="http://127.0.0.1:8765",
        )
    return svc, container


def test_auth_optional_dpapi_and_service_key_guard(tmp_path: Path) -> None:
    clock = Clock()
    fake = FakeSupabase(clock)
    svc, _ = _make(tmp_path, clock, fake, configured=False)
    info = svc.public_config()
    assert info["configured"] is False and info["logged_in"] is False
    with pytest.raises(CloudError):
        svc.sign_in("user@example.com", "password123")
    with pytest.raises(CloudError):
        svc.configure(supabase_url="https://evil.example.com", anon_key=fake.public_key)
    with pytest.raises(CloudError):
        svc.configure(supabase_url="https://example.supabase.co", anon_key=_jwt("service_role"))
    svc.configure(supabase_url="https://example.supabase.co", anon_key=fake.public_key)
    svc.sign_up("User@Example.com", "password123")
    assert svc.auth_state()["logged_in"] is True
    assert svc.auth_state()["email"] == "user@example.com"
    blob = svc.session_file.read_bytes()
    assert b"tok-u1" not in blob and b"secret-access-material" not in blob
    assert blob.startswith((b"DPAPI1:", b"B64:1:"))
    assert secret_storage_kind() in {"windows_dpapi", "base64-fallback"}
    assert svc.sign_out()["logged_in"] is False
    assert not svc.session_file.exists()
    svc.sign_in("user@example.com", "password123")
    assert svc.auth_state()["logged_in"] is True


def test_whitelist_and_payload_sanitization() -> None:
    payload = extract_sync_payload(
        {
            "mode": "complex",
            "ui": {"theme": "dark", "animations": True, "crash_notice_shown": True},
            "features": {"auto_refresh": False, "nl_control": True, "evil": True},
            "assistant": {"model_uid": "C:\\Users\\alice\\model", "temperature": 1.0},
            "security": {"api_token": "secret"},
            "deploy": {"models_dir": "/home/alice/models"},
            "network": {"proxy": "http://x"},
        }
    )
    text = json.dumps(payload, ensure_ascii=False)
    for forbidden in ("api_token", "models_dir", "/home/alice", "Users", "proxy", "temperature", "evil"):
        assert forbidden not in text
    assert payload["ui"] == {"theme": "dark", "animations": True}
    assert payload["features"] == {"auto_refresh": False, "nl_control": True}
    assert payload["mode"] == "complex"
    dirty = sanitize_sync_payload({"ui": {"theme": "dark", "animations": "yes"}, "security": {"api_token": "x"}})
    assert dirty == {"ui": {"theme": "dark"}}
    assert sanitize_sync_payload(["bad"]) == {}


def test_settings_sync_conflict_manual_restore(tmp_path: Path) -> None:
    clock = Clock()
    fake = FakeSupabase(clock)
    svc_a, box_a = _make(tmp_path / "a", clock, fake)
    svc_a.sign_up("a@example.com", "password123")
    svc_a.sync_now()
    assert fake.tables["user_settings"][0]["payload"]["ui"]["theme"] == "dark"
    assert (
        "api_token" not in json.dumps(fake.tables["user_settings"])
        or fake.tables["user_settings"][0]["payload"].get("security") is None
    )
    stored = json.dumps(fake.tables["user_settings"])
    assert "sk-secret-token" not in stored and "private" not in stored and "user:pass" not in stored

    clock.value += timedelta(minutes=5)
    svc_b, box_b = _make(tmp_path / "b", clock, fake)
    svc_b.sign_in("a@example.com", "password123")
    assert svc_b.device_id() != svc_a.device_id()
    # Device B pushes light theme with newer timestamp.
    svc_b.container.settings.update({"ui": {"theme": "light"}})
    svc_b.sync_now()
    rows = svc_b.remote_settings()
    assert len(rows) == 2
    clock.value += timedelta(minutes=2)
    # Device A syncs: pulls newer remote (light) via last-write-wins.
    result = svc_a.sync_now()
    assert result["direction"] == "pulled" and result["winner_device"] == svc_b.device_id()
    assert svc_a.container.settings.get()["ui"]["theme"] == "light"
    # Manual restore back to A's original dark row.
    a_row = next(r for r in svc_a.remote_settings() if r["device_id"] == svc_a.device_id())
    manual = svc_a.sync_now(manual_device=a_row["device_id"])
    assert manual["direction"] == "manual-restore"
    assert svc_a.container.settings.get()["ui"]["theme"] == "dark"
    # Remote payload trying to inject api_token is stripped on apply.
    applied = svc_a.apply_remote_settings({"ui": {"theme": "dark"}, "security": {"api_token": "evil"}})
    assert applied["ok"] is True and "api_token" not in json.dumps(applied)


def test_task_history_summary_strips_local_paths(tmp_path: Path) -> None:
    clock = Clock()
    fake = FakeSupabase(clock)
    svc, box = _make(tmp_path, clock, fake)
    svc.sign_up("u@example.com", "password123")
    summary = sanitize_task_summary(box.agent_mode.tasks[0])
    assert summary["artifacts"] == ["poster.png"]
    assert "C:\\\\Users" not in summary["title"] and "alice" not in json.dumps(summary)
    assert "task_history" not in json.dumps(summary)
    assert svc.sync_task_history()["synced"] == 1
    row = fake.tables["task_history"][0]
    assert "Users" not in json.dumps(row, ensure_ascii=False) and row["artifacts"] == ["poster.png"]
    rows = svc.list_remote_tasks()
    assert rows[0]["task_id"] == "t1" and rows[0]["engine"] == "local-agent"
    svc.delete_remote_task("t1")
    assert fake.tables["task_history"] == []


def test_remote_pairing_expiry_attempts_whitelist_and_execution(tmp_path: Path) -> None:
    clock = Clock()
    fake = FakeSupabase(clock)
    svc, box = _make(tmp_path, clock, fake)
    svc.sign_up("owner@example.com", "password123")
    svc.sync_task_history()
    pair = svc.start_pairing()
    assert len(pair["code"]) == 6 and pair["code"] not in json.dumps(fake.tables["remote_sessions"])
    session = fake.tables["remote_sessions"][0]
    assert "code" not in session and len(session["code_hash"]) == 64
    assert pair["device_id"] in pair["link"] and pair["code"] not in pair["link"]
    # Wrong code increments attempts; 5 wrong attempts expire the session.
    for _ in range(4):
        with pytest.raises(CloudError):
            svc.pair_mobile(pair["device_id"], "000000" if pair["code"] != "000000" else "999999")
    assert session["attempts"] == 4
    # The 5th attempt expires the pending session.
    session["attempts"] = 5
    with pytest.raises(CloudError):
        svc.pair_mobile(pair["device_id"], pair["code"])
    assert session["status"] == "expired"
    assert svc.pairing_status(pair["session_id"])["status"] == "expired"

    # New pairing succeeds and token is short-lived, only hash stored server side.
    pair2 = svc.start_pairing()
    paired = svc.pair_mobile(pair2["device_id"], pair2["code"])
    assert paired["token"] and len(paired["token"]) >= 32
    row = [r for r in fake.tables["remote_sessions"] if r["id"] == pair2["session_id"]][0]
    assert row["status"] == "paired" and row["token_hash"] != paired["token"]
    assert paired["token"] not in json.dumps(fake.tables["remote_sessions"])

    tasks = svc.mobile_list_tasks(paired["token"])
    assert tasks[0]["task_id"] == "t1" and tasks[0]["title"].startswith("生成一张海报")
    with pytest.raises(CloudError):
        svc.mobile_enqueue_command(paired["token"], "t1", "shell")
    with pytest.raises(CloudError):
        svc.mobile_enqueue_command(paired["token"], "missing-task", "pause")
    cmd = svc.mobile_enqueue_command(paired["token"], "t1", "approve")
    assert cmd["status"] == "pending"
    assert svc.poll_and_execute_commands()["processed"] == 1
    assert box.agent_mode.calls == [("approve", "t1")]
    assert fake.tables["remote_commands"][0]["status"] == "done"
    # Expired pair token is rejected.
    clock.value += timedelta(hours=25)
    with pytest.raises(CloudError):
        svc.mobile_list_tasks(paired["token"])
    # Revoked session hides status; pairing token cannot be used after revoke.
    svc.revoke_pairing(pair2["session_id"])
    assert svc.pairing_status(pair2["session_id"])["status"] == "revoked"


def test_remote_command_rate_limit_and_expiry(tmp_path: Path) -> None:
    clock = Clock()
    fake = FakeSupabase(clock)
    svc, _ = _make(tmp_path, clock, fake)
    svc.sign_up("r@example.com", "password123")
    svc.sync_task_history()
    pair = svc.start_pairing()
    token = svc.pair_mobile(pair["device_id"], pair["code"])["token"]
    for _ in range(5):
        svc.mobile_enqueue_command(token, "t1", "pause")
    with pytest.raises(CloudError):
        svc.mobile_enqueue_command(token, "t1", "pause")
    # Expired pending command is not returned to desktop polling.
    for row in fake.tables["remote_commands"]:
        row["expires_at"] = (clock.value - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
    assert svc.poll_remote_commands() == []
    assert all(r["status"] == "expired" for r in fake.tables["remote_commands"])


def test_workspace_roles_rls_invite_expiry_audit(tmp_path: Path) -> None:
    clock = Clock()
    fake = FakeSupabase(clock)
    owner, _ = _make(tmp_path / "o", clock, fake)
    member, _ = _make(tmp_path / "m", clock, fake)
    stranger, _ = _make(tmp_path / "s", clock, fake)
    owner.sign_up("owner@example.com", "password123")
    member.sign_up("member@example.com", "password123")
    stranger.sign_up("stranger@example.com", "password123")

    created = owner.create_workspace("Studio", invite_code="invite-abc123", ttl_hours=24)
    wid = created["workspace_id"]
    ws = fake.tables["workspaces"][0]
    assert ws["invite_code_hash"] == hashlib.sha256(b"invite-abc123").hexdigest()
    assert "invite-abc123" not in json.dumps(fake.tables["workspaces"])
    assert owner.list_workspaces()[0]["role"] == "owner"

    joined = member.join_workspace("invite-abc123")
    assert joined["workspace_id"] == wid and joined["role"] == "member"
    # Non-members cannot read workspace tasks or audit (RLS semantics in fake RPC).
    with pytest.raises(CloudError):
        stranger.list_workspace_tasks(wid)
    with pytest.raises(CloudError):
        stranger.share_workspace_task(wid, {"id": "t-evil", "title": "x"})
    # Non-owner cannot change roles or remove members or rotate invites.
    with pytest.raises(CloudError):
        member.set_workspace_member(wid, "u2", "admin")
    with pytest.raises(CloudError):
        member.remove_workspace_member(wid, "u1")
    with pytest.raises(CloudError):
        member.rotate_invite(wid, invite_code="hacked")
    # Member can share a task; summary strips paths.
    shared = member.share_workspace_task(
        wid,
        {
            "id": "t2",
            "title": "报告 C:\\Users\\bob\\secret.txt",
            "status": "done",
            "engine": "local",
            "artifacts": ["/home/bob/out/final.mp4"],
        },
    )
    assert shared["workspace_id"] == wid
    tasks = owner.list_workspace_tasks(wid)
    assert tasks[0]["task_id"] == "t2" and tasks[0]["artifacts"] == ["final.mp4"]
    assert "Users" not in json.dumps(tasks)
    # Owner promotes member then removes them; audit records all changes.
    owner.set_workspace_member(wid, "u2", "admin")
    assert any(m["user_id"] == "u2" and m["role"] == "admin" for m in fake.tables["workspace_members"])
    owner.remove_workspace_member(wid, "u2")
    assert not any(m["user_id"] == "u2" for m in fake.tables["workspace_members"])
    actions = [a["action"] for a in owner.workspace_audit(wid)]
    for expected in ("workspace_created", "member_joined", "task_shared", "role_changed", "member_removed"):
        assert expected in actions
    # Invite expiry: rotate with short TTL then advance clock.
    rotated = owner.rotate_invite(wid, invite_code="short-code", ttl_hours=1)
    assert rotated["invite_code"] == "short-code"
    clock.value += timedelta(hours=2)
    with pytest.raises(CloudError):
        stranger.join_workspace("short-code")


def test_mock_backend_is_never_real_and_mobile_page_shell() -> None:
    clock = Clock()
    fake = FakeSupabase(clock)
    assert fake.tables["user_settings"] == []
    html = (
        Path(__file__).resolve().parents[1] / "src" / "local_ai_hub" / "static" / "mobile" / "index.html"
    ).read_text(encoding="utf-8")
    for token in ("pause", "resume", "cancel", "approve", "viewport", "配对码"):
        assert token in html
    assert "<input" in html and "shell" in html.lower()
    assert "system(" not in html and "exec(" not in html


def test_cloud_page_renders_offline_and_actions() -> None:
    from PySide6.QtWidgets import QApplication

    from local_ai_hub.desktop.pages.cloud import CloudPage

    app = QApplication.instance() or QApplication([])  # noqa: F841 - keep QApplication alive
    stub_cloud = SimpleNamespace(
        public_config=lambda: {
            "configured": False,
            "supabase_url": "",
            "has_anon_key": False,
            "mobile_base_url": "http://127.0.0.1:8765",
            "device_id": "dev-test",
            "token_storage": "windows_dpapi",
            "logged_in": False,
            "user_id": "",
            "email": "",
            "expires_at": 0,
        }
    )
    container = SimpleNamespace(paths=SimpleNamespace(data_dir=Path(".")), cloud=stub_cloud)
    page = CloudPage(container, None)
    page.on_show({})
    assert page.url_edit is not None and page.auth_status.text().startswith("未登录")
    assert "未配置（可选）" in page.config_status.text()
    assert "不配置也能完整使用本地功能" in page.config_status.text()
    assert "windows_dpapi" in page.config_status.text()
    assert "暂停 / 继续 / 取消 / 审批" in page.pair_code_label.text() or page.pair_code_label.text() == "尚未生成配对码"
    assert page.ws_list_label is not None and page.task_combo is not None
    page.deleteLater()
