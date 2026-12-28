"""SQLite persistence for unified models, deployments and generation history."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS models (
    uid TEXT PRIMARY KEY,
    model_id TEXT,
    name TEXT,
    category TEXT,
    source TEXT NOT NULL DEFAULT 'managed',
    runtime TEXT,
    runtime_model TEXT,
    status TEXT NOT NULL DEFAULT 'stopped',
    endpoint TEXT,
    port INTEGER,
    pid INTEGER,
    install_path TEXT,
    size_gb REAL,
    metadata TEXT DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deployments (
    id TEXT PRIMARY KEY,
    model_id TEXT NOT NULL,
    model_name TEXT,
    category TEXT,
    runtime TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
    progress INTEGER NOT NULL DEFAULT 0,
    current_stage TEXT,
    stages TEXT DEFAULT '[]',
    options TEXT DEFAULT '{}',
    error TEXT,
    result TEXT,
    log_path TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS generations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_uid TEXT,
    kind TEXT,
    prompt TEXT,
    params TEXT DEFAULT '{}',
    status TEXT,
    output TEXT,
    error TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    model_id TEXT,
    model_uid TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    model_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_models_status ON models(status);
CREATE INDEX IF NOT EXISTS idx_models_source ON models(source);
CREATE INDEX IF NOT EXISTS idx_deployments_status ON deployments(status);
CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id);
"""

_MODEL_FIELDS = (
    "uid",
    "model_id",
    "name",
    "category",
    "source",
    "runtime",
    "runtime_model",
    "status",
    "endpoint",
    "port",
    "pid",
    "install_path",
    "size_gb",
    "metadata",
    "created_at",
    "updated_at",
)

_DEPLOYMENT_FIELDS = (
    "id",
    "model_id",
    "model_name",
    "category",
    "runtime",
    "status",
    "progress",
    "current_stage",
    "stages",
    "options",
    "error",
    "result",
    "log_path",
    "created_at",
    "updated_at",
    "finished_at",
    "owner_pid",
    "owner_tag",
    "owner_host",
    "leased_at",
)

# Lease columns added after the first release. Legacy databases are migrated in
# ``__init__``; rows written before the migration simply leave them NULL.
_LEASE_COLUMNS = (
    ("owner_pid", "INTEGER"),
    ("owner_tag", "TEXT"),
    ("owner_host", "TEXT"),
    ("leased_at", "TEXT"),
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_loads(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class ModelStore:
    """Thread-safe SQLite store. One connection guarded by a re-entrant lock."""

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = self._connect()
        try:
            self._init_schema(self._conn)
        except (sqlite3.DatabaseError, sqlite3.OperationalError):
            # A corrupt / unreadable database must not keep the whole app from
            # booting: archive the bad file (and its WAL/SHM sidecars) beside
            # the original, then recreate a fresh schema.
            self._recover_corrupt_db()
            self._conn = self._connect()
            self._init_schema(self._conn)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        # Wait for concurrent writers instead of failing with SQLITE_BUSY at
        # once; the store guards its single connection with ``_lock``.
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        with self._lock:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            conn.executescript(_SCHEMA)
            for column, ddl in _LEASE_COLUMNS:
                try:
                    conn.execute(f"ALTER TABLE deployments ADD COLUMN {column} {ddl}")
                except sqlite3.OperationalError:
                    # Column already exists on a database created by the current schema.
                    pass
            conn.commit()

    def _recover_corrupt_db(self) -> None:
        """Move a corrupt database (and WAL/SHM sidecars) aside next to it."""

        with contextlib.suppress(sqlite3.Error):
            self._conn.close()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        for suffix in ("", "-wal", "-shm"):
            sidecar = self.db_path.with_name(self.db_path.name + suffix)
            if not sidecar.exists():
                continue
            backup = sidecar.with_name(f"{sidecar.name}.corrupt-{stamp}")
            counter = 1
            while backup.exists():
                backup = sidecar.with_name(f"{sidecar.name}.corrupt-{stamp}-{counter}")
                counter += 1
            with contextlib.suppress(OSError):
                sidecar.replace(backup)

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    # ----------------------------------------------------------------- models
    def _decode_model(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["metadata"] = _json_loads(data.get("metadata"), {})
        return data

    def upsert_model(self, record: dict[str, Any]) -> dict[str, Any]:
        now = now_iso()
        existing = self.get_model(record["uid"])
        record = dict(record)
        record.setdefault("created_at", existing["created_at"] if existing else now)
        record["updated_at"] = now
        if "metadata" in record and not isinstance(record["metadata"], str):
            record["metadata"] = json.dumps(record["metadata"], ensure_ascii=False)
        if "status" not in record and existing:
            record["status"] = existing["status"]
        values = [record.get(field) for field in _MODEL_FIELDS]
        placeholders = ", ".join("?" for _ in _MODEL_FIELDS)
        updates = ", ".join(f"{f}=excluded.{f}" for f in _MODEL_FIELDS if f not in {"uid", "created_at"})
        with self._lock:
            self._conn.execute(
                f"INSERT INTO models ({', '.join(_MODEL_FIELDS)}) VALUES ({placeholders}) "
                f"ON CONFLICT(uid) DO UPDATE SET {updates}",
                values,
            )
            self._conn.commit()
        return self.get_model(record["uid"])  # type: ignore[return-value]

    def get_model(self, uid: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM models WHERE uid=?", (uid,)).fetchone()
        return self._decode_model(row) if row else None

    def list_models(
        self,
        category: str | None = None,
        source: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if category:
            clauses.append("category=?")
            params.append(category)
        if source:
            clauses.append("source=?")
            params.append(source)
        if status:
            clauses.append("status=?")
            params.append(status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(f"SELECT * FROM models{where} ORDER BY created_at DESC, uid", params).fetchall()
        return [self._decode_model(r) for r in rows]

    def update_model(self, uid: str, **fields: Any) -> dict[str, Any] | None:
        if not fields:
            return self.get_model(uid)
        allowed = set(_MODEL_FIELDS) - {"uid", "created_at"}
        clean = {k: v for k, v in fields.items() if k in allowed}
        if not clean:
            return self.get_model(uid)
        if "metadata" in clean and not isinstance(clean["metadata"], str):
            clean["metadata"] = json.dumps(clean["metadata"], ensure_ascii=False)
        clean["updated_at"] = now_iso()
        assignments = ", ".join(f"{k}=?" for k in clean)
        with self._lock:
            self._conn.execute(
                f"UPDATE models SET {assignments} WHERE uid=?",
                [*clean.values(), uid],
            )
            self._conn.commit()
        return self.get_model(uid)

    def delete_model(self, uid: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM models WHERE uid=?", (uid,))
            self._conn.commit()
        return cur.rowcount > 0

    # ------------------------------------------------------------ deployments
    def _decode_deployment(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["stages"] = _json_loads(data.get("stages"), [])
        data["options"] = _json_loads(data.get("options"), {})
        data["result"] = _json_loads(data.get("result"), None)
        return data

    def create_deployment(self, record: dict[str, Any]) -> dict[str, Any]:
        now = now_iso()
        record = dict(record)
        record.setdefault("created_at", now)
        record["updated_at"] = now
        for key in ("stages", "options", "result"):
            if key in record and record[key] is not None and not isinstance(record[key], str):
                record[key] = json.dumps(record[key], ensure_ascii=False)
        values = [record.get(field) for field in _DEPLOYMENT_FIELDS]
        placeholders = ", ".join("?" for _ in _DEPLOYMENT_FIELDS)
        with self._lock:
            self._conn.execute(
                f"INSERT INTO deployments ({', '.join(_DEPLOYMENT_FIELDS)}) VALUES ({placeholders})",
                values,
            )
            self._conn.commit()
        return self.get_deployment(record["id"])  # type: ignore[return-value]

    def get_deployment(self, deployment_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM deployments WHERE id=?", (deployment_id,)).fetchone()
        return self._decode_deployment(row) if row else None

    def update_deployment(self, deployment_id: str, **fields: Any) -> dict[str, Any] | None:
        if not fields:
            return self.get_deployment(deployment_id)
        allowed = set(_DEPLOYMENT_FIELDS) - {"id", "created_at"}
        clean = {k: v for k, v in fields.items() if k in allowed}
        if not clean:
            return self.get_deployment(deployment_id)
        for key in ("stages", "options", "result"):
            if key in clean and clean[key] is not None and not isinstance(clean[key], str):
                clean[key] = json.dumps(clean[key], ensure_ascii=False)
        clean["updated_at"] = now_iso()
        assignments = ", ".join(f"{k}=?" for k in clean)
        with self._lock:
            self._conn.execute(
                f"UPDATE deployments SET {assignments} WHERE id=?",
                [*clean.values(), deployment_id],
            )
            self._conn.commit()
        return self.get_deployment(deployment_id)

    def cas_update_deployment(
        self,
        deployment_id: str,
        expected_statuses: tuple[str, ...],
        **fields: Any,
    ) -> dict[str, Any] | None:
        """Atomically update a deployment only when its status still matches.

        Used by reconciliation so two processes racing to recover the same
        orphan cannot both write a terminal state: the SQLite conditional
        ``UPDATE`` reports the affected row count and the loser observes a
        no-op.

        Returns the updated row on success; ``None`` when the status did not
        match (CAS lost) or there was nothing to write. Callers that need the
        current value should call :meth:`get_deployment` themselves.
        """

        allowed = set(_DEPLOYMENT_FIELDS) - {"id", "created_at"}
        clean = {k: v for k, v in fields.items() if k in allowed}
        if not clean:
            return None
        for key in ("stages", "options", "result"):
            if key in clean and clean[key] is not None and not isinstance(clean[key], str):
                clean[key] = json.dumps(clean[key], ensure_ascii=False)
        clean["updated_at"] = now_iso()
        assignments = ", ".join(f"{k}=?" for k in clean)
        placeholders = ", ".join("?" for _ in expected_statuses)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE deployments SET {assignments} WHERE id=? AND status IN ({placeholders})",
                [*clean.values(), deployment_id, *expected_statuses],
            )
            self._conn.commit()
        if cur.rowcount == 0:
            return None
        return self.get_deployment(deployment_id)

    def get_active_deployment_for_model(self, model_id: str, exclude_id: str | None = None) -> dict[str, Any] | None:
        """Return the only queued/running deployment for a model (if any)."""

        with self._lock:
            if exclude_id is not None:
                row = self._conn.execute(
                    "SELECT * FROM deployments WHERE model_id=? AND status IN ('queued','running') AND id != ? LIMIT 1",
                    (model_id, exclude_id),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM deployments WHERE model_id=? AND status IN ('queued','running') LIMIT 1",
                    (model_id,),
                ).fetchone()
        return self._decode_deployment(row) if row else None

    def list_deployments(self, limit: int = 50, active_only: bool = False) -> list[dict[str, Any]]:
        where = " WHERE status IN ('queued','running')" if active_only else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM deployments{where} ORDER BY created_at DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [self._decode_deployment(r) for r in rows]

    def list_active_deployments(self) -> list[dict[str, Any]]:
        """Return every queued/running deployment without the UI page-size limit.

        Startup reconciliation uses this to recover deployments left behind by a
        previous process, even when the history contains more than one page.
        """

        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM deployments WHERE status IN ('queued','running') ORDER BY created_at ASC, id ASC"
            ).fetchall()
        return [self._decode_deployment(r) for r in rows]

    def has_deployments_in_statuses(self, statuses: tuple[str, ...], exclude_id: str | None = None) -> bool:
        """Whether any deployment (other than ``exclude_id``) is still in one of ``statuses``."""

        if not statuses:
            return False
        placeholders = ", ".join("?" for _ in statuses)
        sql = f"SELECT 1 FROM deployments WHERE status IN ({placeholders})"
        params: list[Any] = list(statuses)
        if exclude_id is not None:
            sql += " AND id != ?"
            params.append(exclude_id)
        sql += " LIMIT 1"
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return row is not None

    def deployment_ids(self) -> set[str]:
        with self._lock:
            rows = self._conn.execute("SELECT id FROM deployments").fetchall()
        return {str(row[0]) for row in rows}

    def delete_deployment(self, deployment_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM deployments WHERE id=?", (deployment_id,))
            self._conn.commit()
        return cur.rowcount > 0

    # ------------------------------------------------------------ generations
    def add_generation(
        self,
        model_uid: str,
        kind: str,
        prompt: str,
        params: dict[str, Any],
        status: str,
        output: Any = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        created = now_iso()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO generations (model_uid, kind, prompt, params, status, output, error, created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    model_uid,
                    kind,
                    prompt,
                    json.dumps(params or {}, ensure_ascii=False),
                    status,
                    json.dumps(output, ensure_ascii=False) if output is not None else None,
                    error,
                    created,
                ),
            )
            self._conn.commit()
            gen_id = cur.lastrowid
        return {
            "id": gen_id,
            "model_uid": model_uid,
            "kind": kind,
            "prompt": prompt,
            "params": params,
            "status": status,
            "output": output,
            "error": error,
            "created_at": created,
        }

    def list_generations(self, limit: int = 50, model_uid: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if model_uid:
                rows = self._conn.execute(
                    "SELECT * FROM generations WHERE model_uid=? ORDER BY id DESC LIMIT ?", (model_uid, int(limit))
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM generations ORDER BY id DESC LIMIT ?", (int(limit),)
                ).fetchall()
        items = []
        for row in rows:
            data = dict(row)
            data["params"] = _json_loads(data.get("params"), {})
            data["output"] = _json_loads(data.get("output"), None)
            items.append(data)
        return items

    def get_generation(self, gen_id: int | str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM generations WHERE id=?", (int(gen_id),)).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["params"] = _json_loads(data.get("params"), {})
        data["output"] = _json_loads(data.get("output"), None)
        return data

    def delete_generation(self, gen_id: int | str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM generations WHERE id=?", (int(gen_id),))
            self._conn.commit()
        return cur.rowcount > 0

    # ---------------------------------------------------------- chat sessions
    def create_chat_session(
        self,
        title: str,
        model_id: str | None = None,
        *,
        model_uid: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        session_id = session_id or uuid.uuid4().hex
        now = now_iso()
        with self._lock:
            self._conn.execute(
                "INSERT INTO chat_sessions (id, title, model_id, model_uid, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (session_id, str(title or "新对话"), model_id, model_uid, now, now),
            )
            self._conn.commit()
        return self.get_chat_session(session_id)  # type: ignore[return-value]

    def list_chat_sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT s.*, COUNT(m.id) AS message_count, "
                "(SELECT m.content FROM chat_messages m WHERE m.session_id = s.id AND m.role = 'user' "
                "ORDER BY m.id ASC LIMIT 1) AS preview "
                "FROM chat_sessions s LEFT JOIN chat_messages m ON m.session_id = s.id "
                "GROUP BY s.id ORDER BY s.updated_at DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    def get_chat_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM chat_sessions WHERE id=?", (session_id,)).fetchone()
            if row is None:
                return None
            messages = self._conn.execute(
                "SELECT id, role, content, model_id, created_at FROM chat_messages WHERE session_id=? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
        data = dict(row)
        data["messages"] = [dict(msg) for msg in messages]
        return data

    def rename_chat_session(self, session_id: str, title: str) -> dict[str, Any] | None:
        if not str(title or "").strip():
            return self.get_chat_session(session_id)
        with self._lock:
            cur = self._conn.execute(
                "UPDATE chat_sessions SET title=?, updated_at=? WHERE id=?",
                (str(title).strip(), now_iso(), session_id),
            )
            self._conn.commit()
        if cur.rowcount == 0:
            return None
        return self.get_chat_session(session_id)

    def delete_chat_session(self, session_id: str) -> bool:
        with self._lock:
            self._conn.execute("DELETE FROM chat_messages WHERE session_id=?", (session_id,))
            cur = self._conn.execute("DELETE FROM chat_sessions WHERE id=?", (session_id,))
            self._conn.commit()
        return cur.rowcount > 0

    def append_chat_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        model_id: str | None = None,
    ) -> dict[str, Any] | None:
        role = str(role or "user")
        if role not in {"system", "user", "assistant"}:
            role = "user"
        now = now_iso()
        with self._lock:
            exists = self._conn.execute("SELECT 1 FROM chat_sessions WHERE id=?", (session_id,)).fetchone()
            if exists is None:
                return None
            cur = self._conn.execute(
                "INSERT INTO chat_messages (session_id, role, content, model_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (session_id, role, str(content or ""), model_id, now),
            )
            self._conn.execute("UPDATE chat_sessions SET updated_at=? WHERE id=?", (now, session_id))
            self._conn.commit()
            message_id = cur.lastrowid
        return {
            "id": message_id,
            "session_id": session_id,
            "role": role,
            "content": str(content or ""),
            "model_id": model_id,
            "created_at": now,
        }
