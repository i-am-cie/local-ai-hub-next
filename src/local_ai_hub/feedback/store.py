"""SQLite storage for feedback tickets, events, bound accounts and tokens (v0.22.0).

Four tables mirror the product design: ``feedback`` (tickets), ``feedback_events``
(status / triage timeline), ``feedback_accounts`` (optional QQ / WeChat identity
mapping) and ``feedback_tokens`` (one-time binding codes and account session
tokens, stored hashed only). A single :class:`FeedbackStore` instance is
thread-safe through an internal re-entrant lock.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import subprocess
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ..winproc import hidden_subprocess_kwargs
from .models import (
    PRIORITIES,
    FeedbackError,
    FeedbackValidationError,
    content_hash,
    format_utc,
    hash_token,
    new_secret,
    new_ticket_id,
    normalize_status,
    normalize_submission,
    priority_label,
    status_label,
    type_label,
)

__all__ = ["FeedbackStore"]

logger = logging.getLogger(__name__)


def _restrict_file_acl(path: Path) -> None:
    """Best-effort owner-only permissions for the feedback SQLite file.

    On POSIX the mode is tightened to 0600; on Windows inherited ACEs are
    dropped and only the current user is granted full control. Failures are
    logged and never block opening the store.
    """

    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    if os.name != "nt":
        return
    user = str(os.environ.get("USERNAME") or "").strip()
    if not user:
        return
    try:
        completed = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(F)"],
            capture_output=True,
            text=True,
            timeout=10,
            **hidden_subprocess_kwargs(),
            check=False,
        )
        if completed.returncode != 0:
            logger.warning("收紧 %s ACL 失败（退出码 %s）", path.name, completed.returncode)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("收紧 %s ACL 异常：%s", path.name, exc)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback (
  ticket TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  type TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL,
  repro_steps TEXT NOT NULL DEFAULT '', expected TEXT NOT NULL DEFAULT '', actual TEXT NOT NULL DEFAULT '',
  allow_contact INTEGER NOT NULL DEFAULT 0, contact TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'desktop', app_version TEXT NOT NULL DEFAULT '',
  os TEXT NOT NULL DEFAULT '', arch TEXT NOT NULL DEFAULT '',
  environment TEXT NOT NULL DEFAULT '{}', log_excerpt TEXT NOT NULL DEFAULT '', attachments TEXT NOT NULL DEFAULT '[]',
  lookup_token_hash TEXT NOT NULL DEFAULT '', client_lookup_token TEXT NOT NULL DEFAULT '',
  account_id TEXT NOT NULL DEFAULT '', client_id TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending', priority TEXT NOT NULL DEFAULT '',
  value_score REAL NOT NULL DEFAULT 0, module TEXT NOT NULL DEFAULT '',
  triage TEXT NOT NULL DEFAULT '{}', content_hash TEXT NOT NULL DEFAULT '',
  merged_into TEXT NOT NULL DEFAULT '', fix_version TEXT NOT NULL DEFAULT '', admin_note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS feedback_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ticket TEXT NOT NULL, at TEXT NOT NULL,
  actor TEXT NOT NULL DEFAULT 'system', kind TEXT NOT NULL DEFAULT 'note',
  from_status TEXT NOT NULL DEFAULT '', to_status TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS feedback_accounts (
  id TEXT PRIMARY KEY, provider TEXT NOT NULL, openid TEXT NOT NULL, unionid TEXT NOT NULL DEFAULT '',
  display_name TEXT NOT NULL DEFAULT '', avatar TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, UNIQUE(provider, openid)
);
CREATE TABLE IF NOT EXISTS feedback_tokens (
  token_hash TEXT PRIMARY KEY, kind TEXT NOT NULL, account_id TEXT NOT NULL,
  created_at TEXT NOT NULL, expires_at TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS feedback_attachments (
  ticket TEXT NOT NULL, idx INTEGER NOT NULL, name TEXT NOT NULL,
  size_bytes INTEGER NOT NULL, mime TEXT NOT NULL DEFAULT '',
  sha256 TEXT NOT NULL DEFAULT '', storage_path TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'file', created_at TEXT NOT NULL,
  PRIMARY KEY(ticket, idx),
  FOREIGN KEY(ticket) REFERENCES feedback(ticket) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_feedback_created ON feedback(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_feedback_status ON feedback(status);
CREATE INDEX IF NOT EXISTS idx_feedback_events_ticket ON feedback_events(ticket);
CREATE INDEX IF NOT EXISTS idx_feedback_attachments_ticket ON feedback_attachments(ticket);
"""

_JSON_COLUMNS = ("environment", "attachments", "triage")
_INT_BOOL_COLUMNS = ("allow_contact",)
_RECORD_FIELDS: tuple[str, ...] = (
    "ticket",
    "created_at",
    "updated_at",
    "type",
    "title",
    "description",
    "repro_steps",
    "expected",
    "actual",
    "allow_contact",
    "contact",
    "source",
    "app_version",
    "os",
    "arch",
    "environment",
    "log_excerpt",
    "attachments",
    "lookup_token_hash",
    "client_lookup_token",
    "account_id",
    "client_id",
    "status",
    "priority",
    "value_score",
    "module",
    "triage",
    "content_hash",
    "merged_into",
    "fix_version",
    "admin_note",
)


class FeedbackStore:
    """Thread-safe SQLite store backing local mode and the remote service."""

    def __init__(self, db_path: str | Path, *, clock: Callable[[], datetime] | None = None) -> None:
        self.db_path = str(db_path)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.RLock()
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            if self.db_path != ":memory:":
                self._conn.execute("PRAGMA busy_timeout=5000")
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
        if self.db_path != ":memory:":
            for suffix in ("", "-wal", "-shm"):
                sidecar = Path(self.db_path).with_name(Path(self.db_path).name + suffix)
                if sidecar.exists():
                    _restrict_file_acl(sidecar)

    # ------------------------------------------------------------ helpers
    def _now_iso(self) -> str:
        return format_utc(self._clock())

    def _expiry_iso(self, ttl_seconds: int) -> str:
        return format_utc(self._clock() + timedelta(seconds=max(1, int(ttl_seconds))))

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _decode(
        self, row: sqlite3.Row, *, include_events: bool = False, include_secrets: bool = True
    ) -> dict[str, Any]:
        data = dict(row)
        for key in _JSON_COLUMNS:
            raw = data.get(key)
            try:
                data[key] = json.loads(raw) if raw else ({} if key != "attachments" else [])
            except (TypeError, ValueError):
                data[key] = {} if key != "attachments" else []
        for key in _INT_BOOL_COLUMNS:
            data[key] = bool(data.get(key))
        data["type_label"] = type_label(data.get("type", ""))
        data["status_label"] = status_label(data.get("status", ""))
        priority = str(data.get("priority") or "")
        data["priority_label"] = priority_label(priority) if priority in PRIORITIES else ""
        if not include_secrets:
            data.pop("lookup_token_hash", None)
            data.pop("client_lookup_token", None)
        if include_events:
            data["events"] = self.list_events(data["ticket"])
        return data

    # ----------------------------------------------------------- feedback
    def add_feedback(self, record: dict[str, Any]) -> dict[str, Any]:
        now = self._now_iso()
        ticket = str(record.get("ticket") or new_ticket_id(self._clock()))
        created_at = str(record.get("created_at") or now)
        normalized = normalize_submission(record, default_source=str(record.get("source") or "desktop"))
        status = normalize_status(record.get("status") or "pending")
        fallback_hash = content_hash(normalized["title"], normalized["description"])
        values: dict[str, Any] = {
            **normalized,
            "ticket": ticket,
            "created_at": created_at,
            "updated_at": str(record.get("updated_at") or created_at),
            "lookup_token_hash": str(record.get("lookup_token_hash") or ""),
            "client_lookup_token": str(record.get("client_lookup_token") or ""),
            "account_id": str(record.get("account_id") or ""),
            "client_id": str(record.get("client_id") or ""),
            "status": status,
            "priority": str(record.get("priority") or ""),
            "value_score": float(record.get("value_score") or 0.0),
            "module": str(record.get("module") or ""),
            "triage": dict(record.get("triage") or {}),
            "content_hash": str(record.get("content_hash") or fallback_hash),
            "merged_into": str(record.get("merged_into") or ""),
            "fix_version": str(record.get("fix_version") or ""),
            "admin_note": str(record.get("admin_note") or ""),
        }
        columns = ", ".join(_RECORD_FIELDS)
        placeholders = ", ".join("?" for _ in _RECORD_FIELDS)
        params = [
            json.dumps(values[field], ensure_ascii=False) if field in _JSON_COLUMNS else values[field]
            for field in _RECORD_FIELDS
        ]
        with self._lock:
            self._conn.execute(f"INSERT INTO feedback ({columns}) VALUES ({placeholders})", params)
            self._conn.commit()
            self.add_event(
                ticket,
                "created",
                actor=str(values["source"] or "user"),
                to_status=status,
                note="提交反馈",
            )
            created = self.get_feedback(ticket, include_events=True)
        if created is None:  # pragma: no cover - defensive
            raise FeedbackError("反馈写入失败")
        return created

    def get_feedback(self, ticket: str, *, include_events: bool = True) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM feedback WHERE ticket = ?", (str(ticket or ""),)).fetchone()
            if row is None:
                return None
            return self._decode(row, include_events=include_events)

    def list_feedback(
        self,
        *,
        status: str | None = None,
        query: str | None = None,
        include_merged: bool = True,
        include_dropped: bool = True,  # noqa: ARG002 - kept for API symmetry
        limit: int = 500,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(normalize_status(status))
        if query:
            like = f"%{str(query).strip()}%"
            clauses.append("(ticket LIKE ? OR title LIKE ? OR description LIKE ?)")
            params.extend([like, like, like])
        if not include_merged:
            clauses.append("merged_into = ''")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            "SELECT f.*, (SELECT COUNT(*) FROM feedback_events e WHERE e.ticket = f.ticket) AS event_count "
            f"FROM feedback f {where} ORDER BY f.created_at DESC, f.ticket DESC LIMIT ? OFFSET ?"
        )
        params.extend([max(1, int(limit)), max(0, int(offset))])
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [self._decode(row) for row in rows]

    def all_records(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM feedback ORDER BY created_at ASC, ticket ASC").fetchall()
            return [self._decode(row) for row in rows]

    def count_by_status(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute("SELECT status, COUNT(*) AS n FROM feedback GROUP BY status").fetchall()
        return {str(row["status"]): int(row["n"]) for row in rows}

    def stats(self) -> dict[str, Any]:
        counts = self.count_by_status()
        with self._lock:
            accounts = int(self._conn.execute("SELECT COUNT(*) FROM feedback_accounts").fetchone()[0])
        return {"total": sum(counts.values()), "by_status": counts, "accounts": accounts}

    def set_status(
        self,
        ticket: str,
        status: str,
        *,
        actor: str = "maintainer",
        note: str = "",
        fix_version: str = "",
    ) -> dict[str, Any]:
        new_status = normalize_status(status)
        with self._lock:
            row = self._conn.execute("SELECT status, fix_version FROM feedback WHERE ticket = ?", (ticket,)).fetchone()
            if row is None:
                raise FeedbackError(f"未找到反馈工单：{ticket}")
            old_status = str(row["status"])
            existing_version = str(row["fix_version"] or "")
            version = existing_version if new_status == "fixed" else ""
            if fix_version:
                version = fix_version.strip()
            now = self._now_iso()
            self._conn.execute(
                "UPDATE feedback SET status = ?, fix_version = ?, updated_at = ?, "
                "admin_note = CASE WHEN ? <> '' THEN ? ELSE admin_note END WHERE ticket = ?",
                (new_status, version, now, note.strip(), note.strip(), ticket),
            )
            self._conn.commit()
            self.add_event(
                ticket,
                "status",
                actor=actor,
                from_status=old_status,
                to_status=new_status,
                note=note.strip(),
            )
            updated = self.get_feedback(ticket, include_events=True)
        if updated is None:  # pragma: no cover - defensive
            raise FeedbackError(f"未找到反馈工单：{ticket}")
        return updated

    def set_triage(
        self,
        ticket: str,
        triage: dict[str, Any],
        *,
        priority: str,
        value_score: float,
        module: str,
    ) -> None:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE feedback SET triage = ?, priority = ?, value_score = ?, module = ? WHERE ticket = ?",
                (json.dumps(dict(triage or {}), ensure_ascii=False), priority, float(value_score), module, ticket),
            )
            self._conn.commit()
            if cursor.rowcount == 0:
                raise FeedbackError(f"未找到反馈工单：{ticket}")

    def merge_duplicate(self, ticket: str, main_ticket: str, *, note: str = "") -> dict[str, Any]:
        if ticket == main_ticket:
            raise FeedbackValidationError("不能把工单合并到自身")
        with self._lock:
            row = self._conn.execute("SELECT status FROM feedback WHERE ticket = ?", (ticket,)).fetchone()
            main = self._conn.execute("SELECT ticket FROM feedback WHERE ticket = ?", (main_ticket,)).fetchone()
            if row is None:
                raise FeedbackError(f"未找到反馈工单：{ticket}")
            if main is None:
                raise FeedbackError(f"未找到主工单：{main_ticket}")
            old_status = str(row["status"])
            now = self._now_iso()
            self._conn.execute(
                "UPDATE feedback SET merged_into = ?, status = 'duplicate', updated_at = ? WHERE ticket = ?",
                (main_ticket, now, ticket),
            )
            self._conn.commit()
            self.add_event(
                ticket,
                "merged",
                actor="triage",
                from_status=old_status,
                to_status="duplicate",
                note=note or f"与 {main_ticket} 重复",
            )
            updated = self.get_feedback(ticket, include_events=True)
        if updated is None:  # pragma: no cover - defensive
            raise FeedbackError(f"未找到反馈工单：{ticket}")
        return updated

    def add_event(
        self,
        ticket: str,
        kind: str,
        *,
        actor: str = "system",
        from_status: str = "",
        to_status: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        at = self._now_iso()
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO feedback_events (ticket, at, actor, kind, from_status, to_status, note) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ticket, at, actor, kind, from_status, to_status, note),
            )
            self._conn.commit()
            event_id = int(cursor.lastrowid or 0)
        return {
            "id": event_id,
            "ticket": ticket,
            "at": at,
            "actor": actor,
            "kind": kind,
            "from_status": from_status,
            "to_status": to_status,
            "to_status_label": status_label(to_status) if to_status else "",
            "note": note,
        }

    def list_events(self, ticket: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM feedback_events WHERE ticket = ? ORDER BY id ASC", (str(ticket or ""),)
            ).fetchall()
        events: list[dict[str, Any]] = []
        for row in rows:
            event = dict(row)
            event["to_status_label"] = status_label(event.get("to_status") or "") if event.get("to_status") else ""
            events.append(event)
        return events

    # ------------------------------------------------------ attachments rows
    def add_attachment_rows(self, ticket: str, rows: list[dict[str, Any]]) -> None:
        """Persist real attachment file references for a ticket (v0.24.0).

        The legacy ``feedback.attachments`` JSON column still holds the record
        summary (including ``storage_path`` / ``sha256`` etc.); this table is
        the normalized, queryable row view. Empty input is a no-op. Rows are
        ``INSERT OR REPLACE`` so re-submitting the same ticket reference stays
        idempotent.
        """

        if not rows:
            return
        now = self._now_iso()
        ticket_id = str(ticket or "")
        with self._lock:
            for row in rows:
                self._conn.execute(
                    "INSERT OR REPLACE INTO feedback_attachments "
                    "(ticket, idx, name, size_bytes, mime, sha256, storage_path, kind, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ticket_id,
                        int(row.get("idx", 0)),
                        str(row.get("name") or ""),
                        int(row.get("size_bytes", 0)),
                        str(row.get("mime") or ""),
                        str(row.get("sha256") or ""),
                        str(row.get("storage_path") or ""),
                        str(row.get("kind") or "file"),
                        str(row.get("created_at") or now),
                    ),
                )
            self._conn.commit()

    def list_attachments(self, ticket: str) -> list[dict[str, Any]]:
        """Return persisted attachment references for a ticket, ordered by index."""

        with self._lock:
            rows = self._conn.execute(
                "SELECT ticket, idx, name, size_bytes, mime, sha256, storage_path, kind, created_at "
                "FROM feedback_attachments WHERE ticket = ? ORDER BY idx ASC",
                (str(ticket or ""),),
            ).fetchall()
        return [dict(row) for row in rows]

    def update_local_mirror(self, ticket: str, *, status: str, fix_version: str = "", updated_at: str = "") -> bool:
        """Update a locally mirrored remote ticket with fresher server state."""

        try:
            new_status = normalize_status(status)
        except FeedbackValidationError:
            return False
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE feedback SET status = ?, fix_version = CASE WHEN ? <> '' THEN ? ELSE fix_version END, "
                "updated_at = CASE WHEN ? <> '' THEN ? ELSE updated_at END WHERE ticket = ?",
                (new_status, fix_version, fix_version, updated_at, updated_at, ticket),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    # ----------------------------------------------------------- accounts
    def upsert_account(
        self,
        provider: str,
        openid: str,
        *,
        unionid: str = "",
        display_name: str = "",
        avatar: str = "",
    ) -> dict[str, Any]:
        now = self._now_iso()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM feedback_accounts WHERE provider = ? AND openid = ?",
                (provider, openid),
            ).fetchone()
            if row is None:
                account_id = f"acct_{self._now_iso()[:10].replace('-', '')}_{hash_token(f'{provider}:{openid}')[:10]}"
                self._conn.execute(
                    "INSERT INTO feedback_accounts (id, provider, openid, unionid, display_name, avatar, created_at, "
                    "last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (account_id, provider, openid, unionid, display_name, avatar, now, now),
                )
            else:
                account_id = str(row["id"])
                self._conn.execute(
                    "UPDATE feedback_accounts SET unionid = CASE WHEN ? <> '' THEN ? ELSE unionid END, "
                    "display_name = CASE WHEN ? <> '' THEN ? ELSE display_name END, "
                    "avatar = CASE WHEN ? <> '' THEN ? ELSE avatar END, last_seen_at = ? WHERE id = ?",
                    (unionid, unionid, display_name, display_name, avatar, avatar, now, account_id),
                )
            self._conn.commit()
            saved = self.get_account(account_id)
        if saved is None:  # pragma: no cover - defensive
            raise FeedbackError("账号保存失败")
        return saved

    def get_account(self, account_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM feedback_accounts WHERE id = ?", (account_id,)).fetchone()
        return dict(row) if row is not None else None

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM feedback_accounts ORDER BY created_at ASC").fetchall()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------- tokens
    def create_token(self, kind: str, account_id: str, ttl_seconds: int, *, state: str = "") -> str:
        prefix = {"session": "fbs_", "binding": "fbk_"}.get(kind, "fbt_")
        raw = prefix + new_secret(24)
        now = self._now_iso()
        expires = self._expiry_iso(ttl_seconds)
        with self._lock:
            self._conn.execute(
                "INSERT INTO feedback_tokens (token_hash, kind, account_id, created_at, expires_at, used, state) "
                "VALUES (?, ?, ?, ?, ?, 0, ?)",
                (hash_token(raw), kind, account_id, now, expires, state),
            )
            self._conn.commit()
        return raw

    def _token_row(self, token: str, kind: str, *, allow_used: bool) -> dict[str, Any] | None:
        digest = hash_token(token)
        with self._lock:
            row = self._conn.execute("SELECT * FROM feedback_tokens WHERE token_hash = ?", (digest,)).fetchone()
        if row is None:
            return None
        if str(row["kind"]) != kind:
            return None
        if int(row["used"]) and not allow_used:
            return None
        if str(row["expires_at"]) < self._now_iso():
            return None
        return {
            "id": str(row["token_hash"]),
            "kind": str(row["kind"]),
            "account_id": str(row["account_id"]),
            "state": str(row["state"]),
            "created_at": str(row["created_at"]),
            "expires_at": str(row["expires_at"]),
            "used": bool(row["used"]),
        }

    def find_token(self, token: str, kind: str, *, allow_used: bool = False) -> dict[str, Any] | None:
        if not token:
            return None
        return self._token_row(token, kind, allow_used=allow_used)

    def consume_token(self, token: str, kind: str) -> dict[str, Any] | None:
        if not token:
            return None
        digest = hash_token(token)
        with self._lock:
            row = self._token_row(token, kind, allow_used=False)
            if row is None:
                return None
            cursor = self._conn.execute(
                "UPDATE feedback_tokens SET used = 1 WHERE token_hash = ? AND used = 0", (digest,)
            )
            self._conn.commit()
            if cursor.rowcount != 1:
                return None
        row["used"] = True
        return row

    def revoke_tokens(self, account_id: str, *, kind: str | None = None) -> int:
        with self._lock:
            if kind:
                cursor = self._conn.execute(
                    "DELETE FROM feedback_tokens WHERE account_id = ? AND kind = ?", (account_id, kind)
                )
            else:
                cursor = self._conn.execute("DELETE FROM feedback_tokens WHERE account_id = ?", (account_id,))
            self._conn.commit()
            return int(cursor.rowcount or 0)

    def account_for_token(self, token: str) -> dict[str, Any] | None:
        row = self._token_row(token, "session", allow_used=False)
        if row is None:
            return None
        return self.get_account(row["account_id"])
