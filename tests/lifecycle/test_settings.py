from __future__ import annotations

import pytest

from local_ai_hub.lifecycle.services.settings_service import (
    ADVANCED_FEATURES,
    DEFAULT_SETTINGS,
    SettingsError,
    SettingsService,
)


def test_defaults_are_simple_mode(app_paths):
    svc = SettingsService(app_paths.settings_file)
    desc = svc.describe()
    assert desc["mode"] == "simple"
    assert desc["features"]["advanced_workbench"] is False
    assert sorted(desc["locked_features"]) == sorted(ADVANCED_FEATURES)
    assert desc["assistant"]["max_steps"] == DEFAULT_SETTINGS["assistant"]["max_steps"]


def test_simple_mode_locks_advanced_features(app_paths):
    svc = SettingsService(app_paths.settings_file)
    svc.update({"features": {"advanced_workbench": True, "custom_generation_params": True}})
    desc = svc.describe()
    assert desc["configured_features"]["advanced_workbench"] is True
    assert desc["features"]["advanced_workbench"] is False  # effective in simple mode
    assert desc["features"]["custom_generation_params"] is False

    desc = svc.set_mode("complex")
    assert desc["mode"] == "complex"
    assert desc["locked_features"] == []
    assert desc["features"]["advanced_workbench"] is True
    assert desc["features"]["custom_generation_params"] is True


def test_update_persists_across_instances(app_paths):
    svc = SettingsService(app_paths.settings_file)
    svc.update(
        {
            "mode": "complex",
            "assistant": {"model_uid": "managed:qwen3-8b", "temperature": 0.3, "max_steps": 6},
            "scan": {"extra_roots": ["D:/models", "  "]},
            "deploy": {"port_start": 19000, "hf_endpoint": "https://hf-mirror.com"},
            "workbench": {"comfyui_dir": "  D:/ComfyUI/ComfyUI_windows_portable/ComfyUI  ", "comfyui_port": 8190},
        }
    )
    reloaded = SettingsService(app_paths.settings_file).get()
    assert reloaded["mode"] == "complex"
    assert reloaded["assistant"]["model_uid"] == "managed:qwen3-8b"
    assert reloaded["assistant"]["temperature"] == 0.3
    assert reloaded["scan"]["extra_roots"] == ["D:/models"]
    assert reloaded["deploy"]["port_start"] == 19000
    assert reloaded["deploy"]["hf_endpoint"] == "https://hf-mirror.com"
    assert reloaded["workbench"]["comfyui_dir"] == "D:/ComfyUI/ComfyUI_windows_portable/ComfyUI"
    assert reloaded["workbench"]["comfyui_port"] == 8190
    assert reloaded["workbench"]["comfyui_autostart"] is True


@pytest.mark.parametrize(
    "patch,message",
    [
        ({"mode": "turbo"}, "mode must be"),
        ({"features": {"nope": True}}, "unknown feature flag"),
        ({"features": {"mcp_write_access": "yes"}}, "must be boolean"),
        ({"assistant": {"temperature": 5}}, "between 0 and 2"),
        ({"assistant": {"max_steps": 99}}, "max_steps"),
        ({"scan": {"extra_roots": "D:/x"}}, "list of strings"),
        ({"deploy": {"port_start": 80}}, "port_start"),
        ({"deploy": {"hf_endpoint": "https://evil.example"}}, "hf_endpoint must be one of"),
        ({"workbench": {"comfyui_port": 80}}, "comfyui_port"),
        ({"workbench": {"comfyui_autostart": "yes"}}, "comfyui_autostart"),
        ({"coding_tools": {"server_url": "ftp://bad"}}, "server_url"),
        ({"coding_tools": {"context_window": 10}}, "context_window"),
        ({"coding_tools": {"model_alias": 123}}, "model_alias"),
        ({"bogus": {}}, "unknown settings section"),
    ],
)
def test_invalid_updates_raise(app_paths, patch, message):
    svc = SettingsService(app_paths.settings_file)
    with pytest.raises(SettingsError, match=message):
        svc.update(patch)


def test_corrupted_settings_file_falls_back_to_defaults(app_paths):
    app_paths.settings_file.write_text("{not json", encoding="utf-8")
    svc = SettingsService(app_paths.settings_file)
    assert svc.get()["mode"] == "simple"