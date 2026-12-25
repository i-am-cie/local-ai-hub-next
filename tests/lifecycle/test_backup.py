"""Offline unit tests for backup export, validation, preview and safe restore."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.services.backup import BackupError, BackupService

from .test_deploy_engine import StubHardwareDetector


@pytest.fixture
def container(app_paths: Path, monkeypatch: pytest.MonkeyPatch) -> AppContainer:
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    c = AppContainer(app_paths, hardware=StubHardwareDetector())
    c.settings.update(
        {
            "coding_tools": {"api_key": "sk-real-secret"},
            "deploy": {"models_dir": "D:\\models"},
        }
    )
    c.store.upsert_model(
        {
            "uid": "managed:existing",
            "name": "Existing Model",
            "category": "text",
            "source": "managed",
            "runtime": "ollama",
            "status": "installed",
            "install_path": "D:\\models\\existing.gguf",
            "size_gb": 4.0,
            "metadata": {"note": "keep"},
        }
    )
    yield c
    c.close()


def _service(container: AppContainer) -> BackupService:
    return BackupService(container.paths, container.settings, container.store, container=container)


def test_export_redacts_secrets_and_paths(container: AppContainer) -> None:
    bundle = _service(container).export_bundle(redact=True)
    assert bundle["kind"] == "local-ai-hub-backup"
    assert bundle["settings"]["coding_tools"]["api_key"] == "***"
    assert bundle["settings"]["deploy"]["models_dir"] == "models"
    record = next(r for r in bundle["model_records"] if r["uid"] == "managed:existing")
    assert record["install_path"] == "existing.gguf"

    raw = _service(container).export_bundle(redact=False)
    assert raw["settings"]["coding_tools"]["api_key"] == "sk-real-secret"
    assert raw["settings"]["deploy"]["models_dir"] == "D:\\models"


def test_export_to_file_writes_atomic_json(container: AppContainer, tmp_path: Path) -> None:
    target = tmp_path / "backup.json"
    written = _service(container).export_to_file(target, redact=True)
    assert written == target
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["kind"] == "local-ai-hub-backup"
    assert not list(tmp_path.glob("*.tmp"))


def test_validate_accepts_good_bundle(container: AppContainer) -> None:
    bundle = _service(container).export_bundle()
    result = _service(container).validate_bundle(bundle)
    assert result["valid"], result["errors"]
    assert result["summary"]["records"] == 1


def test_validate_rejects_garbage_and_unknown_sections(container: AppContainer) -> None:
    svc = _service(container)
    assert not svc.validate_bundle(["not", "an object"])["valid"]
    assert not svc.validate_bundle({"kind": "something-else"})["valid"]
    assert not svc.validate_bundle({"kind": "local-ai-hub-backup", "schema_version": 99})["valid"]
    bad_settings = {"kind": "local-ai-hub-backup", "schema_version": 1, "settings": {"nope_section": {}}}
    assert not svc.validate_bundle(bad_settings)["valid"]
    bad_record = {
        "kind": "local-ai-hub-backup",
        "schema_version": 1,
        "model_records": [{"name": "no uid"}],
    }
    assert not svc.validate_bundle(bad_record)["valid"]


def test_preview_import_counts_added_and_updated(container: AppContainer) -> None:
    bundle = {
        "kind": "local-ai-hub-backup",
        "schema_version": 1,
        "settings": {"assistant": {"model_uid": "managed:demo"}},
        "model_records": [
            {"uid": "managed:existing", "name": "Renamed"},
            {"uid": "managed:new", "name": "Brand New"},
        ],
    }
    preview = _service(container).preview_import(bundle)
    assert preview["valid"]
    assert preview["changes"]["records_added"] == ["managed:new"]
    assert preview["changes"]["records_updated"] == ["managed:existing"]
    assert preview["changes"]["settings_sections"] == ["assistant"]


def test_import_dry_run_writes_nothing(container: AppContainer) -> None:
    bundle = {
        "kind": "local-ai-hub-backup",
        "schema_version": 1,
        "settings": {"assistant": {"model_uid": "managed:demo"}},
        "model_records": [{"uid": "managed:new", "name": "Brand New"}],
    }
    result = _service(container).import_bundle(bundle, dry_run=True)
    assert result["dry_run"] is True
    assert result["backup_dir"] is None
    assert container.store.get_model("managed:new") is None
    assert container.settings.get()["assistant"]["model_uid"] != "managed:demo"


def test_import_restores_records_and_preserves_secret(container: AppContainer) -> None:
    bundle = {
        "kind": "local-ai-hub-backup",
        "schema_version": 1,
        "settings": {
            "coding_tools": {"api_key": "***", "server_url": "http://127.0.0.1:8081"},
            "assistant": {"model_uid": "managed:demo"},
        },
        "model_records": [
            {"uid": "managed:new", "name": "Brand New", "source": "managed", "status": "running"},
            {"uid": "managed:existing", "name": "Renamed Existing"},
        ],
    }
    result = _service(container).import_bundle(bundle)
    assert result["imported"]["records_added"] == 1
    assert result["imported"]["records_updated"] == 1
    assert Path(result["backup_dir"]).is_dir()

    new_record = container.store.get_model("managed:new")
    assert new_record is not None
    # A restored "running" record is downgraded; no stale process resurrection.
    assert new_record["status"] == "installed"
    assert container.store.get_model("managed:existing")["name"] == "Renamed Existing"

    # Redacted secret placeholder must not wipe the real existing key.
    assert container.settings.get()["coding_tools"]["api_key"] == "sk-real-secret"
    assert container.settings.get()["assistant"]["model_uid"] == "managed:demo"


def test_invalid_bundle_import_leaves_data_untouched(container: AppContainer) -> None:
    before = {r["uid"]: r for r in container.store.list_models()}
    with pytest.raises(BackupError):
        _service(container).import_bundle({"kind": "wrong", "schema_version": 1})
    after = {r["uid"]: r for r in container.store.list_models()}
    assert before == after
    assert container.settings.get()["coding_tools"]["api_key"] == "sk-real-secret"
