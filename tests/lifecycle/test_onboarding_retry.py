"""Retry/recovery behavior for the first-run onboarding deploy flow.

Covers the background failure scenario: a previously submitted deployment
ended in a resumable state (failed / cancelled / paused). Re-running the
wizard deploy must resume that job instead of submitting a brand-new
duplicate deployment, and must not leave the stale prior record behind.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.deploy.engine import DeploymentConflict
from local_ai_hub.lifecycle.services import discovery as disc_mod
from .test_deploy_engine import StubHardwareDetector


@pytest.fixture
def container(app_paths, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])
    c = AppContainer(app_paths, hardware=StubHardwareDetector())
    c.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    c.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    yield c
    c.close()


def _seed_prior_deployment(ob, component_id: str, model_id: str, status: str) -> str:
    """Write a prior deployment record into both the onboarding state and the store."""

    prior_id = f"dep-{component_id}-old"
    ob.c.store.create_deployment(
        {
            "id": prior_id,
            "model_id": model_id,
            "model_name": model_id,
            "category": "text",
            "runtime": "ollama",
            "status": status,
            "progress": 0,
            "current_stage": None,
            "stages": [],
            "options": {},
            "error": "No module named 'skimage'" if status == "failed" else None,
            "result": None,
            "log_path": "",
        }
    )
    state = ob.state()
    state["deployments"] = [
        {
            "component_id": component_id,
            "component_title": "文本模型",
            "model_id": model_id,
            "model_name": model_id,
            "deployment_id": prior_id,
        }
    ]
    ob.state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return prior_id


def test_deploy_resumes_failed_prior_job_without_duplicate(container, monkeypatch):
    ob = container.onboarding
    plan = ob.plan("text-coding")
    text_comp = next(c for c in plan["components"] if c["id"] == "text")
    model_id = str(text_comp["selected"]["model_id"])

    prior_id = _seed_prior_deployment(ob, "text", model_id, "failed")

    resumed: list[str] = []
    submitted: list[str] = []

    def fake_resume(dep_id: str):
        resumed.append(dep_id)
        ob.c.store.create_deployment(
            {
                "id": "dep-new1",
                "model_id": model_id,
                "model_name": model_id,
                "category": "text",
                "runtime": "ollama",
                "status": "queued",
                "progress": 0,
                "current_stage": None,
                "stages": [],
                "options": {},
                "error": None,
                "result": None,
                "log_path": "",
            }
        )
        return {"id": "dep-new1", "model_id": model_id, "status": "queued"}

    def fake_submit(mid: str, runtime=None, options=None):
        submitted.append(mid)
        return {"id": f"dep-sub-{len(submitted)}", "model_id": mid, "status": "queued"}

    monkeypatch.setattr(container.engine, "resume", fake_resume)
    monkeypatch.setattr(container.engine, "submit", fake_submit)

    result = ob.deploy("text-coding")

    # The failed prior job is resumed, not resubmitted; no duplicate deployment.
    assert resumed == [prior_id]
    assert submitted == []
    assert len(result["created"]) == 1
    created = result["created"][0]
    assert created["deployment_id"] == "dep-new1"
    assert created["resumed_from"] == prior_id
    assert result["skipped"] == [] and result["errors"] == []

    # The stale prior record is replaced by the resumed job.
    statuses = ob.deployment_status()
    assert len(statuses) == 1
    assert statuses[0]["deployment_id"] == "dep-new1"
    assert statuses[0]["status"] == "queued"


def test_deploy_keeps_record_when_resume_returns_same_deployment_id(container, monkeypatch):
    """Even if resume reuses the prior id, the onboarding record must survive."""

    ob = container.onboarding
    plan = ob.plan("text-coding")
    text_comp = next(c for c in plan["components"] if c["id"] == "text")
    model_id = str(text_comp["selected"]["model_id"])
    prior_id = _seed_prior_deployment(ob, "text", model_id, "failed")

    monkeypatch.setattr(
        container.engine,
        "resume",
        lambda dep_id: {"id": dep_id, "model_id": model_id, "status": "queued"},
    )
    monkeypatch.setattr(container.engine, "submit", lambda *a, **k: pytest.fail("submit must not be called"))

    result = ob.deploy("text-coding")
    assert result["created"][0]["deployment_id"] == prior_id
    state = ob.state()
    text_records = [d for d in state["deployments"] if d.get("component_id") == "text"]
    assert len(text_records) == 1
    assert text_records[0]["deployment_id"] == prior_id


def test_deploy_submits_fresh_when_choice_changed(container, monkeypatch):
    ob = container.onboarding
    plan = ob.plan("text-coding")
    text_comp = next(c for c in plan["components"] if c["id"] == "text")
    current_model = str(text_comp["selected"]["model_id"])

    # Prior job was for a different model (the user changed the choice).
    _seed_prior_deployment(ob, "text", "other-model:7b", "failed")

    resumed: list[str] = []
    submitted: list[str] = []

    monkeypatch.setattr(container.engine, "resume", lambda dep_id: resumed.append(dep_id) or {"id": "dep-new", "status": "queued"})
    monkeypatch.setattr(
        container.engine,
        "submit",
        lambda mid, runtime=None, options=None: submitted.append(mid) or {"id": "dep-sub", "model_id": mid, "status": "queued"},
    )

    result = ob.deploy("text-coding")
    assert resumed == []
    assert submitted == [current_model]
    assert result["created"][0]["deployment_id"] == "dep-sub"
    assert result["created"][0]["resumed_from"] == ""


def test_deploy_conflict_on_already_installed_model_is_recorded(container, monkeypatch):
    ob = container.onboarding

    def conflict(mid: str, runtime=None, options=None):
        raise DeploymentConflict(f"模型 {mid} 已部署")

    monkeypatch.setattr(container.engine, "submit", conflict)
    monkeypatch.setattr(container.engine, "resume", lambda dep_id: pytest.fail("resume must not be called"))

    result = ob.deploy("text-coding")
    assert result["created"] == []
    assert len(result["skipped"]) == 1
    assert "已部署" in result["skipped"][0]["reason"]
    assert result["errors"] == []
    assert ob.deployment_status() == []


def test_corrupted_state_file_falls_back_to_defaults(container):
    ob = container.onboarding
    ob.state_file.write_text("{broken json", encoding="utf-8")
    state = ob.state()
    assert state["status"] == "not_started"
    assert state["step"] == 0
    assert state["choices"] == {}
    assert state["deployments"] == []
