"""Type-safety validation edge cases for the settings service."""

from __future__ import annotations

import pytest

from local_ai_hub.lifecycle.services.external_mcp import ExternalMcpService
from local_ai_hub.lifecycle.services.settings_service import SettingsError, SettingsService


@pytest.mark.parametrize(
    "patch",
    [
        {"assistant": {"max_steps": True}},
        {"assistant": {"timeout_seconds": False}},
        {"deploy": {"port_start": True}},
        {"coding_tools": {"context_window": True}},
        {"coding_tools": {"max_tokens": False}},
        {"scan": {"max_depth": True}},
    ],
)
def test_boolean_is_rejected_for_integer_fields(app_paths, patch):
    svc = SettingsService(app_paths.settings_file)
    with pytest.raises(SettingsError):
        svc.update(patch)


def test_valid_integer_values_still_accepted(app_paths):
    svc = SettingsService(app_paths.settings_file)
    svc.update(
        {
            "assistant": {"max_steps": 3, "timeout_seconds": 60},
            "deploy": {"port_start": 19100},
            "coding_tools": {"context_window": 2048, "max_tokens": 8192},
        }
    )
    loaded = svc.get()
    assert loaded["assistant"]["max_steps"] == 3
    assert loaded["assistant"]["timeout_seconds"] == 60
    assert loaded["deploy"]["port_start"] == 19100
    assert loaded["coding_tools"]["context_window"] == 2048
    assert loaded["coding_tools"]["max_tokens"] == 8192


# ------------------------------------------------------------- external_mcp
def test_external_mcp_dir_persists_strips_and_describes(app_paths):
    svc = SettingsService(app_paths.settings_file)
    svc.update({"external_mcp": {"blender_mcp_dir": "  D:/AItools/mcp/blender-mcp  "}})
    reloaded = SettingsService(app_paths.settings_file).get()
    assert reloaded["external_mcp"]["blender_mcp_dir"] == "D:/AItools/mcp/blender-mcp"
    assert svc.describe()["external_mcp"]["blender_mcp_dir"] == "D:/AItools/mcp/blender-mcp"


def test_external_mcp_dir_setting_beats_env(app_paths, monkeypatch, tmp_path):
    monkeypatch.delenv("LAH_BLENDER_MCP_DIR", raising=False)
    monkeypatch.delenv("BLENDER_MCP_DIR", raising=False)
    setting_dir = tmp_path / "setting-bmc"
    setting_dir.mkdir()
    env_dir = tmp_path / "env-bmc"
    env_dir.mkdir()
    settings = SettingsService(app_paths.settings_file)
    settings.update({"external_mcp": {"blender_mcp_dir": str(setting_dir)}})
    monkeypatch.setenv("BLENDER_MCP_DIR", str(env_dir))
    ext = ExternalMcpService(app_paths, settings)
    assert ext.blender_mcp_dir() == setting_dir


def test_external_mcp_dir_rejects_non_string_unknown_key_and_overlong(app_paths):
    svc = SettingsService(app_paths.settings_file)
    with pytest.raises(SettingsError, match="must be a string"):
        svc.update({"external_mcp": {"blender_mcp_dir": 123}})
    with pytest.raises(SettingsError, match="unknown setting"):
        svc.update({"external_mcp": {"unknown_key": "x"}})
    with pytest.raises(SettingsError, match="at most"):
        svc.update({"external_mcp": {"blender_mcp_dir": "x" * 1025}})


def test_external_mcp_dir_empty_clears(app_paths):
    svc = SettingsService(app_paths.settings_file)
    svc.update({"external_mcp": {"blender_mcp_dir": "D:/some/blender-mcp"}})
    svc.update({"external_mcp": {"blender_mcp_dir": ""}})
    assert SettingsService(app_paths.settings_file).get()["external_mcp"]["blender_mcp_dir"] == ""
