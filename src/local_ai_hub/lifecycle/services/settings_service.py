"""Persistent application settings with simple/complex dual-mode semantics.

- ``mode``: ``simple`` (default) or ``complex``.
- ``features``: independent feature switches for advanced users.
- In ``simple`` mode, advanced feature switches are forced off in the
  *effective* profile (and listed in ``locked_features``); switching to
  ``complex`` unlocks whatever the stored switches say.
"""

from __future__ import annotations

import copy
import json
import threading
from pathlib import Path
from typing import Any

MODES = ("simple", "complex")
HF_ENDPOINTS = ("https://huggingface.co", "https://hf-mirror.com")

DEFAULT_SETTINGS: dict[str, Any] = {
    "mode": "simple",
    "features": {
        "advanced_workbench": False,
        "custom_generation_params": False,
        "deployment_logs": False,
        "custom_scan_roots": False,
        "show_infeasible_models": True,
        "mcp_write_access": True,
        "nl_control": True,
        "auto_refresh": True,
    },
    "assistant": {
        "model_uid": "",
        "temperature": 0.1,
        "max_steps": 4,
        "timeout_seconds": 120,
    },
    "scan": {
        "extra_roots": [],
        "probe_network": True,
        "max_depth": 3,
    },
    "deploy": {
        "models_dir": "",
        "port_start": 18000,
        "allow_cpu_fallback": True,
        "hf_endpoint": "https://huggingface.co",
    },
    "workbench": {
        "save_outputs": True,
        "comfyui_dir": "",
        "comfyui_port": 8188,
        "comfyui_autostart": True,
    },
    "coding_tools": {
        "server_url": "http://127.0.0.1:8081",
        "api_key": "sk-local",
        "model_alias": "",
        "context_window": 131072,
        "max_tokens": 8192,
    },
}

# Feature switches that only take effect in complex mode.
ADVANCED_FEATURES = (
    "advanced_workbench",
    "custom_generation_params",
    "deployment_logs",
    "custom_scan_roots",
)


class SettingsError(ValueError):
    """Invalid settings update."""


def deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


class SettingsService:
    def __init__(self, settings_file: Path):
        self._path = Path(settings_file)
        self._lock = threading.RLock()
        self._data: dict[str, Any] | None = None

    # ------------------------------------------------------------------ io
    def _load(self) -> dict[str, Any]:
        if not self._path.exists():
            return copy.deepcopy(DEFAULT_SETTINGS)
        try:
            stored = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            stored = {}
        if not isinstance(stored, dict):
            stored = {}
        return deep_merge(DEFAULT_SETTINGS, stored)

    def _ensure(self) -> dict[str, Any]:
        if self._data is None:
            self._data = self._load()
        return self._data

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._path)

    # -------------------------------------------------------------- reading
    def get(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._ensure())

    def effective_features(self, data: dict[str, Any] | None = None) -> dict[str, bool]:
        data = data or self.get()
        features = dict(data.get("features", {}))
        if data.get("mode", "simple") == "simple":
            for key in ADVANCED_FEATURES:
                features[key] = False
        return features

    def feature_enabled(self, name: str) -> bool:
        return bool(self.effective_features().get(name, False))

    def describe(self) -> dict[str, Any]:
        data = self.get()
        features = self.effective_features(data)
        locked = sorted(ADVANCED_FEATURES) if data.get("mode") == "simple" else []
        return {
            "mode": data["mode"],
            "modes": list(MODES),
            "features": features,
            "configured_features": dict(data.get("features", {})),
            "locked_features": locked,
            "advanced_features": list(ADVANCED_FEATURES),
            "assistant": data["assistant"],
            "scan": data["scan"],
            "deploy": data["deploy"],
            "workbench": data["workbench"],
        }

    # -------------------------------------------------------------- writing
    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise SettingsError("settings patch must be an object")
        with self._lock:
            current = self._ensure()
            validated = self._validate_patch(patch, current)
            merged = deep_merge(current, validated)
            self._data = merged
            self._save()
            return self.describe()

    def set_mode(self, mode: str) -> dict[str, Any]:
        if mode not in MODES:
            raise SettingsError(f"mode must be one of {MODES}")
        return self.update({"mode": mode})

    def _validate_patch(self, patch: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
        allowed_top = set(DEFAULT_SETTINGS.keys())
        clean: dict[str, Any] = {}
        for key, value in patch.items():
            if key not in allowed_top:
                raise SettingsError(f"unknown settings section: {key}")
            if key == "mode":
                if value not in MODES:
                    raise SettingsError(f"mode must be one of {MODES}")
                clean["mode"] = value
            elif key == "features":
                if not isinstance(value, dict):
                    raise SettingsError("features must be an object")
                allowed_features = set(DEFAULT_SETTINGS["features"].keys())
                clean_features: dict[str, bool] = {}
                for fkey, fvalue in value.items():
                    if fkey not in allowed_features:
                        raise SettingsError(f"unknown feature flag: {fkey}")
                    if not isinstance(fvalue, bool):
                        raise SettingsError(f"feature '{fkey}' must be boolean")
                    clean_features[fkey] = fvalue
                clean["features"] = clean_features
            elif isinstance(value, dict):
                allowed_keys = set(DEFAULT_SETTINGS[key].keys())
                clean_section: dict[str, Any] = {}
                for skey, svalue in value.items():
                    if skey not in allowed_keys:
                        raise SettingsError(f"unknown setting: {key}.{skey}")
                    clean_section[skey] = svalue
                clean[key] = clean_section
            else:
                raise SettingsError(f"setting '{key}' must be an object")
        self._validate_values(clean, current)
        return clean

    @staticmethod
    def _validate_values(patch: dict[str, Any], current: dict[str, Any]) -> None:
        if "assistant" in patch:
            section = patch["assistant"]
            if "temperature" in section:
                try:
                    temp = float(section["temperature"])
                except (TypeError, ValueError):
                    raise SettingsError("assistant.temperature must be a number") from None
                if not 0.0 <= temp <= 2.0:
                    raise SettingsError("assistant.temperature must be between 0 and 2")
                section["temperature"] = temp
            if "max_steps" in section:
                if not isinstance(section["max_steps"], int) or not 1 <= section["max_steps"] <= 8:
                    raise SettingsError("assistant.max_steps must be an integer between 1 and 8")
            if "timeout_seconds" in section:
                if not isinstance(section["timeout_seconds"], (int, float)) or not 5 <= section["timeout_seconds"] <= 600:
                    raise SettingsError("assistant.timeout_seconds must be between 5 and 600")
            if "model_uid" in section and not isinstance(section["model_uid"], str):
                raise SettingsError("assistant.model_uid must be a string")
        if "scan" in patch:
            section = patch["scan"]
            if "extra_roots" in section:
                roots = section["extra_roots"]
                if not isinstance(roots, list) or not all(isinstance(r, str) for r in roots):
                    raise SettingsError("scan.extra_roots must be a list of strings")
                section["extra_roots"] = [r.strip() for r in roots if r.strip()]
            if "max_depth" in section:
                if not isinstance(section["max_depth"], int) or not 1 <= section["max_depth"] <= 6:
                    raise SettingsError("scan.max_depth must be an integer between 1 and 6")
            if "probe_network" in section and not isinstance(section["probe_network"], bool):
                raise SettingsError("scan.probe_network must be boolean")
        if "deploy" in patch:
            section = patch["deploy"]
            if "port_start" in section:
                if not isinstance(section["port_start"], int) or not 1024 <= section["port_start"] <= 65000:
                    raise SettingsError("deploy.port_start must be an integer between 1024 and 65000")
            if "models_dir" in section and not isinstance(section["models_dir"], str):
                raise SettingsError("deploy.models_dir must be a string")
            if "allow_cpu_fallback" in section and not isinstance(section["allow_cpu_fallback"], bool):
                raise SettingsError("deploy.allow_cpu_fallback must be boolean")
            if "hf_endpoint" in section:
                if not isinstance(section["hf_endpoint"], str) or section["hf_endpoint"].strip() not in HF_ENDPOINTS:
                    raise SettingsError("deploy.hf_endpoint must be one of " + ", ".join(HF_ENDPOINTS))
                section["hf_endpoint"] = section["hf_endpoint"].strip()
        if "workbench" in patch:
            section = patch["workbench"]
            if "save_outputs" in section and not isinstance(section["save_outputs"], bool):
                raise SettingsError("workbench.save_outputs must be boolean")
            if "comfyui_dir" in section and not isinstance(section["comfyui_dir"], str):
                raise SettingsError("workbench.comfyui_dir must be a string")
            if "comfyui_dir" in section:
                section["comfyui_dir"] = section["comfyui_dir"].strip()
            if "comfyui_port" in section:
                port = section["comfyui_port"]
                if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65000:
                    raise SettingsError("workbench.comfyui_port must be an integer between 1024 and 65000")
            if "comfyui_autostart" in section and not isinstance(section["comfyui_autostart"], bool):
                raise SettingsError("workbench.comfyui_autostart must be boolean")
        if "coding_tools" in patch:
            section = patch["coding_tools"]
            for key in ("server_url", "api_key", "model_alias"):
                if key in section:
                    if not isinstance(section[key], str):
                        raise SettingsError(f"coding_tools.{key} must be a string")
                    section[key] = section[key].strip()
            if "server_url" in section and section["server_url"]:
                url = section["server_url"]
                if not url.startswith(("http://", "https://")):
                    raise SettingsError("coding_tools.server_url must start with http:// or https://")
            for key in ("context_window", "max_tokens"):
                if key in section:
                    value = section[key]
                    if not isinstance(value, int) or isinstance(value, bool) or value < 128 or value > 10_000_000:
                        raise SettingsError(f"coding_tools.{key} must be an integer between 128 and 10000000")