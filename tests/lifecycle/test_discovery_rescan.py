"""Rescan bookkeeping: added/updated counters and preserved per-record metadata."""

from __future__ import annotations

from pathlib import Path

import pytest

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.services import discovery as disc_mod
from .test_deploy_engine import StubHardwareDetector


@pytest.fixture
def discovery(app_paths, tmp_path, monkeypatch):
    c = AppContainer(app_paths, hardware=StubHardwareDetector())
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])
    c.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    yield c.discovery
    c.close()


def _synthetic_record(uid: str, install_path: Path) -> dict[str, object]:
    return {
        "uid": uid,
        "model_id": "demo-model",
        "name": "demo-model",
        "category": "text",
        "source": "discovered",
        "runtime": "huggingface",
        "runtime_model": "demo-model",
        "status": "available",
        "endpoint": None,
        "port": None,
        "pid": None,
        "install_path": str(install_path),
        "size_gb": 1.0,
        "metadata": {"scanner": "huggingface"},
    }


def test_scan_counts_added_then_updated(discovery, tmp_path):
    uid = "local:hf:abc1234567"
    record = _synthetic_record(uid, tmp_path / "demo-model")

    monkeypatch_store_scan(discovery, [record])

    first = discovery.scan()
    assert first["added"] == 1
    assert first["updated"] == 0
    assert first["found"] == 1

    second = discovery.scan()
    assert second["added"] == 0
    assert second["updated"] == 1
    assert second["found"] == 1


def test_rescan_preserves_computed_metadata_flags(discovery, tmp_path):
    store = discovery.store
    uid = "local:hf:def9876543"
    record = _synthetic_record(uid, tmp_path / "demo-model")
    record["metadata"] = {
        "scanner": "huggingface",
        "workflow_template_ok": True,
        "workflow_template_path": "templates/demo.json",
    }
    store.upsert_model(record)

    # The fresh scanner output omits the computed flags; they must survive.
    fresh = _synthetic_record(uid, tmp_path / "demo-model")
    monkeypatch_store_scan(discovery, [fresh])

    summary = discovery.scan()
    assert summary["updated"] == 1
    persisted = store.get_model(uid)
    assert persisted is not None
    assert persisted["metadata"]["workflow_template_ok"] is True
    assert persisted["metadata"]["workflow_template_path"] == "templates/demo.json"


def monkeypatch_store_scan(discovery, records: list[dict[str, object]]) -> None:
    discovery._scan_ollama = lambda probe, *a, **k: []  # type: ignore[method-assign]
    discovery._scan_llamacpp = lambda probe, *a, **k: []  # type: ignore[method-assign]
    discovery._scan_comfyui = lambda probe, extra, *a, **k: []  # type: ignore[method-assign]
    discovery._scan_model_roots = lambda extra, *a, **k: records  # type: ignore[method-assign]
