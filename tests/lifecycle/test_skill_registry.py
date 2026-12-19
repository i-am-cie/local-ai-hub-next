from __future__ import annotations

import pytest

from local_ai_hub.lifecycle.services.skill_registry import (
    SkillDisabled,
    SkillNotFound,
    SkillRegistryService,
    SkillValidationError,
)


def test_registry_lists_ui_ux_pro_max(app_paths):
    svc = SkillRegistryService(app_paths)
    skills = svc.list_skills()
    assert len(skills) == 1
    skill = skills[0]
    assert skill["id"] == "ui-ux-pro-max"
    assert skill["version"] == "2.15.0"
    assert skill["enabled"] is True and skill["available"] is True
    assert skill["search_available"] is True
    assert len(skill["docs"]) == 5
    assert all(doc["exists"] for doc in skill["docs"])
    assert "design-system-generation" in skill["capabilities"]
    assert skill["dataset"]["row_counts"]["ux_guidelines"] == 141


def test_verify_integrity_passes(app_paths):
    result = SkillRegistryService(app_paths).verify("ui-ux-pro-max")
    assert result["ok"], result["issues"]
    assert result["file_count"] == result["expected_file_count"]


def test_read_registered_documents(app_paths):
    svc = SkillRegistryService(app_paths)
    skill_doc = svc.read_doc("ui-ux-pro-max", "skill")
    assert "UI/UX Pro Max" in skill_doc["content"]
    assert skill_doc["lines"] > 100
    quick = svc.read_doc("ui-ux-pro-max", "quick-reference")
    assert quick["size"] > 10_000
    with pytest.raises(SkillNotFound):
        svc.read_doc("ui-ux-pro-max", "nope")
    with pytest.raises(SkillNotFound):
        svc.read_doc("nope", "skill")


def test_search_runs_skill_script(app_paths):
    svc = SkillRegistryService(app_paths)
    result = svc.search("ui-ux-pro-max", "modal keyboard focus", domain="ux", max_results=2)
    assert result["ok"] is True
    assert "keyboard" in result["output"].lower() or "focus" in result["output"].lower()
    assert len(result["output"]) > 100

    ds = svc.search("ui-ux-pro-max", "dark dashboard", design_system=True)
    assert ds["ok"] and ds["domain"] == "design-system"
    assert len(ds["output"]) > 100


def test_search_never_spawns_frozen_exe_helper(app_paths, monkeypatch):
    import subprocess
    import sys

    monkeypatch.setattr(sys, "frozen", True, raising=False)

    def _boom(*args, **kwargs):
        raise AssertionError("frozen skill search must run in-process, not spawn LocalAIHub.exe")

    monkeypatch.setattr(subprocess, "run", _boom)
    result = SkillRegistryService(app_paths).search("ui-ux-pro-max", "modal keyboard focus", domain="ux", max_results=2)
    assert result["ok"] is True
    assert len(result["output"]) > 100


def test_search_validates_arguments(app_paths):
    svc = SkillRegistryService(app_paths)
    with pytest.raises(SkillValidationError, match="empty"):
        svc.search("ui-ux-pro-max", "  ", domain="ux")
    with pytest.raises(SkillValidationError, match="Unsupported domain"):
        svc.search("ui-ux-pro-max", "test", domain="not-a-domain")
    with pytest.raises(SkillValidationError, match="Unsupported stack"):
        svc.search("ui-ux-pro-max", "test", stack="brainfuck")
    with pytest.raises(SkillValidationError, match="Specify domain"):
        svc.search("ui-ux-pro-max", "test")
    with pytest.raises(SkillValidationError, match="unsupported characters"):
        svc.search("ui-ux-pro-max", "test; rm -rf /", domain="ux")


def test_toggle_skill_disabled_blocks_search(app_paths):
    svc = SkillRegistryService(app_paths)
    assert svc.set_enabled("ui-ux-pro-max", False)["enabled"] is False
    with pytest.raises(SkillDisabled):
        svc.search("ui-ux-pro-max", "focus", domain="ux")
    # State persists across service instances and can be re-enabled.
    svc2 = SkillRegistryService(app_paths)
    assert svc2.get_skill("ui-ux-pro-max")["enabled"] is False
    assert svc2.set_enabled("ui-ux-pro-max", True)["enabled"] is True
    assert svc2.search("ui-ux-pro-max", "focus", domain="ux")["ok"] is True

    with pytest.raises(SkillNotFound):
        svc.set_enabled("missing-skill", False)