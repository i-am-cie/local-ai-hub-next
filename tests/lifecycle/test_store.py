from __future__ import annotations

import sqlite3
import threading

from local_ai_hub.lifecycle.core.store import ModelStore


def test_model_upsert_update_and_delete(tmp_path):
    store = ModelStore(tmp_path / "test.db")
    created = store.upsert_model(
        {
            "uid": "managed:qwen3-8b",
            "model_id": "qwen3-8b",
            "name": "Qwen3 8B",
            "category": "text",
            "source": "managed",
            "runtime": "ollama",
            "runtime_model": "qwen3:8b",
            "status": "running",
            "endpoint": "http://127.0.0.1:11434",
            "size_gb": 5.2,
            "metadata": {"fit": "ideal"},
        }
    )
    assert created["uid"] == "managed:qwen3-8b"
    assert created["metadata"] == {"fit": "ideal"}
    assert created["created_at"] and created["updated_at"]

    updated = store.update_model("managed:qwen3-8b", status="stopped", metadata={"fit": "ideal", "x": 1})
    assert updated["status"] == "stopped"
    assert updated["metadata"]["x"] == 1
    assert store.list_models(source="managed")[0]["uid"] == "managed:qwen3-8b"
    assert store.list_models(category="image") == []
    assert len(store.list_models(status="stopped")) == 1

    assert store.delete_model("managed:qwen3-8b") is True
    assert store.get_model("managed:qwen3-8b") is None
    store.close()


def test_deployment_and_generation_records(tmp_path):
    store = ModelStore(tmp_path / "test.db")
    dep = store.create_deployment(
        {
            "id": "dep-1",
            "model_id": "qwen3-8b",
            "model_name": "Qwen3 8B",
            "category": "text",
            "runtime": "ollama",
            "status": "queued",
            "progress": 0,
            "stages": [{"id": "preflight", "status": "pending"}],
            "options": {"mirror": "auto"},
        }
    )
    assert dep["stages"][0]["id"] == "preflight"
    store.update_deployment("dep-1", status="running", progress=40, stages=[{"id": "preflight", "status": "done"}])
    fetched = store.get_deployment("dep-1")
    assert fetched["status"] == "running" and fetched["progress"] == 40
    assert fetched["stages"] == [{"id": "preflight", "status": "done"}]
    assert len(store.list_deployments(active_only=True)) == 1
    store.update_deployment("dep-1", status="succeeded")
    assert store.list_deployments(active_only=True) == []

    gen = store.add_generation("managed:qwen3-8b", "chat", "你好", {"temperature": 0.7}, "succeeded", {"reply": "你好！"})
    assert gen["id"] >= 1
    gens = store.list_generations(model_uid="managed:qwen3-8b")
    assert gens[0]["output"] == {"reply": "你好！"}
    assert gens[0]["params"]["temperature"] == 0.7
    store.close()


def test_busy_timeout_and_wal_pragma(tmp_path):
    store = ModelStore(tmp_path / "test.db")
    timeout = store._conn.execute("PRAGMA busy_timeout").fetchone()[0]
    assert timeout == 5000
    mode = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"
    store.close()


def test_corrupt_database_is_archived_and_recreated(tmp_path):
    db = tmp_path / "corrupt.db"
    db.write_bytes(b"definitely not a sqlite database" * 16)

    store = ModelStore(db)
    # Fresh schema is usable after recovery.
    dep = store.create_deployment(
        {
            "id": "dep-ok",
            "model_id": "qwen3-0.6b",
            "model_name": "Qwen3 0.6B",
            "category": "text",
            "runtime": "ollama",
            "status": "queued",
            "progress": 0,
            "stages": [],
            "options": {},
        }
    )
    assert dep["id"] == "dep-ok"

    # Corrupt bytes were archived beside the original, not silently deleted.
    backups = list(tmp_path.glob("corrupt.db.corrupt-*"))
    assert backups, "corrupt database should be moved aside"
    assert backups[0].read_bytes().startswith(b"definitely not")
    store.close()


def test_legacy_database_without_lease_columns_migrates(tmp_path):
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE deployments (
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
        INSERT INTO deployments (id, model_id, status, created_at, updated_at)
        VALUES ('dep-old', 'qwen3-0.6b', 'queued', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()

    store = ModelStore(db)
    active = store.list_active_deployments()
    assert [d["id"] for d in active] == ["dep-old"]

    # New lease columns exist and accept values.
    store.update_deployment("dep-old", owner_pid=12345, owner_tag="12345@host")
    fetched = store.get_deployment("dep-old")
    assert fetched["owner_pid"] == 12345

    store.create_deployment(
        {
            "id": "dep-new",
            "model_id": "qwen3-0.6b",
            "model_name": "Qwen3 0.6B",
            "category": "text",
            "runtime": "ollama",
            "status": "queued",
            "progress": 0,
            "stages": [],
            "options": {},
        }
    )
    assert {d["id"] for d in store.list_active_deployments()} == {"dep-old", "dep-new"}
    store.close()


def test_concurrent_model_and_deployment_writes_do_not_lose_records(tmp_path):
    store = ModelStore(tmp_path / "concurrent.db")
    errors: list[BaseException] = []

    def writer(i: int) -> None:
        try:
            store.upsert_model(
                {
                    "uid": f"managed:model-{i}",
                    "model_id": f"model-{i}",
                    "name": f"Model {i}",
                    "category": "text",
                    "source": "managed",
                    "runtime": "ollama",
                    "status": "stopped",
                }
            )
            store.create_deployment(
                {
                    "id": f"dep-{i}",
                    "model_id": f"model-{i}",
                    "model_name": f"Model {i}",
                    "category": "text",
                    "runtime": "ollama",
                    "status": "queued",
                    "progress": 0,
                    "stages": [],
                    "options": {},
                }
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors, errors
    assert len(store.list_models()) == 16
    assert len(store.list_active_deployments()) == 16
    store.close()