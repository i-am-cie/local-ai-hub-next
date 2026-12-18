from __future__ import annotations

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