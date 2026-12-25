"""Persistence and validation tests for the ``ui.theme`` settings field."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from local_ai_hub.lifecycle.services.settings_service import (
    DEFAULT_SETTINGS,
    UI_THEMES,
    SettingsError,
    SettingsService,
)


def test_default_ui_theme_is_light(tmp_path: Path) -> None:
    svc = SettingsService(tmp_path / "settings.json")
    data = svc.get()
    assert data["ui"]["theme"] == "light"
    desc = svc.describe()
    assert desc["ui"] == {"theme": "light", "animations": True}
    assert desc["themes"] == ["light", "dark"]
    assert UI_THEMES == ("light", "dark")
    assert DEFAULT_SETTINGS["ui"]["theme"] == "light"


def test_set_theme_persists_and_reloads(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    svc = SettingsService(path)
    desc = svc.set_theme("light")
    assert desc["ui"]["theme"] == "light"
    assert svc.get()["ui"]["theme"] == "light"
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["ui"]["theme"] == "light"
    # Reload from disk: a fresh service instance restores the choice.
    reloaded = SettingsService(path)
    assert reloaded.get()["ui"]["theme"] == "light"
    assert reloaded.set_theme("dark")["ui"]["theme"] == "dark"
    assert SettingsService(path).get()["ui"]["theme"] == "dark"


def test_update_ui_theme_patch_and_merge(tmp_path: Path) -> None:
    svc = SettingsService(tmp_path / "settings.json")
    svc.update({"mode": "complex"})
    out = svc.update({"ui": {"theme": "light"}})
    assert out["ui"]["theme"] == "light"
    assert out["mode"] == "complex"  # unrelated sections remain intact
    # A later patch that omits ui keeps the stored theme.
    out = svc.update({"features": {"auto_refresh": False}})
    assert out["ui"]["theme"] == "light"


@pytest.mark.parametrize("bad", ["blue", "LIGHT ", "Dark", "", None, 1, True, ["light"], {"theme": "light"}])
def test_invalid_ui_theme_rejected(tmp_path: Path, bad) -> None:
    svc = SettingsService(tmp_path / "settings.json")
    with pytest.raises(SettingsError, match="ui.theme"):
        svc.update({"ui": {"theme": bad}})
    assert svc.get()["ui"]["theme"] == "light"


@pytest.mark.parametrize("bad", ["blue", None, 1])
def test_set_theme_rejects_invalid_values(tmp_path: Path, bad) -> None:
    svc = SettingsService(tmp_path / "settings.json")
    with pytest.raises(SettingsError):
        svc.set_theme(bad)


def test_unknown_ui_keys_and_bad_section_types_rejected(tmp_path: Path) -> None:
    svc = SettingsService(tmp_path / "settings.json")
    with pytest.raises(SettingsError, match="unknown setting: ui.other"):
        svc.update({"ui": {"other": "x"}})
    with pytest.raises(SettingsError, match="ui"):
        svc.update({"ui": "light"})
    # Rejected writes leave the stored value untouched.
    assert svc.get()["ui"]["theme"] == "light"


def test_corrupt_ui_theme_in_file_falls_back_without_crashing(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"ui": {"theme": "neon-rainbow"}, "mode": "complex"}), encoding="utf-8")
    svc = SettingsService(path)
    # Stored garbage is returned as-is by ``get`` but desktop/startup normalizes it to light.
    assert svc.get()["mode"] == "complex"
    # Persisting a valid theme overwrites the garbage.
    assert svc.set_theme("light")["ui"]["theme"] == "light"
    assert json.loads(path.read_text(encoding="utf-8"))["ui"]["theme"] == "light"