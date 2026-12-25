"""Type-safety validation edge cases for the settings service."""

from __future__ import annotations

import pytest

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
