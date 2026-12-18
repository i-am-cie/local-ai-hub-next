"""SQLite persistence for unified models, deployments and generation history."""

from __future__ import annotations

import json
import sqlite3
import threading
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
CREATE INDEX IF NOT EXISTS idx_models_status ON models(status);
CREATE INDEX IF NOT EXISTS idx_models_source ON models(source);
CREATE INDEX IF NOT EXISTS idx_deployments_status ON deployments(status);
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
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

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

    def list_deployments(self, limit: int = 50, active_only: bool = False) -> list[dict[str, Any]]:
        where = " WHERE status IN ('queued','running')" if active_only else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM deployments{where} ORDER BY created_at DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [self._decode_deployment(r) for r in rows]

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