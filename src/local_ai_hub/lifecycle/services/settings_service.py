"""Persistent application settings with simple/complex dual-mode semantics.

- ``mode``: ``simple`` (default) or ``complex``.
- ``features``: independent feature switches for advanced users.
- In ``simple`` mode, advanced feature switches are forced off in the
  *effective* profile (and listed in ``locked_features``); switching to
  ``complex`` unlocks whatever the stored switches say.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import secrets
import shutil
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from local_ai_hub.fsutil import apply_private_permissions, atomic_write_json, mask_secret

MODES = ("simple", "complex")
UI_THEMES = ("light", "dark")
DEFAULT_UI_THEME = "light"
HF_ENDPOINTS = ("https://huggingface.co", "https://hf-mirror.com")
DEFAULT_COMFYUI_PORT = 8188
COMFYUI_PORT_MIN = 1024
COMFYUI_PORT_MAX = 65000
_LOCAL_SERVICE_HOSTS = {"127.0.0.1", "localhost", "::1"}

#: Proxy environment variables mirrored from ``network.proxy`` so httpx
#: (trust_env) and spawned download subprocesses pick up the configured proxy.
_PROXY_ENV_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)
_PROXY_SCHEMES = {"http", "https", "socks5", "socks5h"}
_API_TOKEN_MAX_LEN = 128


def validate_proxy_url(value: Any) -> str:
    """Validate a network proxy URL; empty string means "no proxy"."""

    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        raise SettingsError("network.proxy 不是合法的代理地址") from None
    if parsed.scheme not in _PROXY_SCHEMES or not parsed.hostname:
        raise SettingsError("network.proxy 必须以 http://、https:// 或 socks5:// 开头（留空表示不使用代理）")
    if len(text) > 256:
        raise SettingsError("network.proxy 过长（最多 256 个字符）")
    return text


def validate_hf_endpoint(value: Any) -> str:
    """Validate the HuggingFace download source: known endpoints or a custom https mirror."""

    text = str(value or "").strip().rstrip("/")
    if text in HF_ENDPOINTS:
        return text
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        raise SettingsError("deploy.hf_endpoint 不是合法的下载源地址") from None
    if parsed.scheme != "https" or not parsed.hostname:
        raise SettingsError("deploy.hf_endpoint 必须是官方/镜像站地址，或合法的 https:// 自定义镜像地址")
    return text


def validate_api_token(value: Any) -> str:
    """Validate the local service API token: visible ASCII, no spaces; empty clears it."""

    text = value.strip() if isinstance(value, str) else ""
    if not text:
        return ""
    if len(text) > _API_TOKEN_MAX_LEN or any(ch.isspace() or ord(ch) < 33 or ord(ch) > 126 for ch in text):
        raise SettingsError("security.api_token 只能包含可见 ASCII 字符（不含空格与控制字符）")
    return text


def coerce_comfyui_port(value: Any, default: int = DEFAULT_COMFYUI_PORT) -> int:
    """Return a valid TCP port or ``default`` for legacy/dirty config values."""

    if isinstance(value, bool):
        return default
    try:
        port = int(value)
    except (TypeError, ValueError):
        return default
    return port if COMFYUI_PORT_MIN <= port <= COMFYUI_PORT_MAX else default


def configured_comfyui_port(settings: dict[str, Any] | None) -> int:
    """Resolve the authoritative local ComfyUI port from application settings."""

    workbench = (settings or {}).get("workbench") or {}
    return coerce_comfyui_port(workbench.get("comfyui_port", DEFAULT_COMFYUI_PORT))


def configured_comfyui_endpoint(settings: dict[str, Any] | None) -> tuple[int, str]:
    port = configured_comfyui_port(settings)
    return port, f"http://127.0.0.1:{port}"


def apply_comfyui_port(settings: dict[str, Any] | None, port: int) -> dict[str, Any]:
    """Record the chosen ComfyUI port in the in-memory settings dict.

    The value is coerced through :func:`coerce_comfyui_port` so a dirty or
    out-of-range fallback never reaches the manifest. Persistence to disk is
    owned by the settings service / engine; this only updates the live dict.
    """

    settings = settings if settings is not None else {}
    settings.setdefault("workbench", {})["comfyui_port"] = coerce_comfyui_port(port)
    return settings


def persist_workbench_comfyui_port(settings_file: Path | str, port: int) -> None:
    """Persist a fallback ComfyUI port to the on-disk settings file.

    The deploy adapter only receives a settings *dict* snapshot, so after a
    free-port fallback it records the chosen port straight to the settings file
    with an atomic replace. A live :class:`SettingsService` picks the value up on
    next launch; in-process callers that hold the service should prefer
    ``settings.update({"workbench": {"comfyui_port": port}})``.
    """

    path = Path(settings_file)
    try:
        stored: dict[str, Any] = {}
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            stored = raw if isinstance(raw, dict) else {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        stored = {}
    stored.setdefault("workbench", {})["comfyui_port"] = coerce_comfyui_port(port)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, stored, private=True)


def resolve_comfyui_endpoint(
    record: dict[str, Any] | None,
    settings: dict[str, Any] | None,
) -> tuple[int, str]:
    """Pick the endpoint for a ComfyUI record using settings as the local authority.

    - Remote / non-loopback endpoints are explicit user or deployment targets and stay intact.
    - Loopback endpoints on a non-default port (e.g. a managed deployment that fell back
      to a free port) stay intact as explicit instance addresses.
    - Missing endpoints and legacy default ``127.0.0.1:8188`` records follow
      ``workbench.comfyui_port`` so existing scan snapshots work after a port change.
    """

    port, configured = configured_comfyui_endpoint(settings)
    raw = str((record or {}).get("endpoint") or "").strip().rstrip("/")
    if not raw:
        return port, configured
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return port, configured
    if not parsed.scheme or not parsed.hostname:
        return port, configured
    record_port = parsed.port
    if record_port is None:
        try:
            record_port = int((record or {}).get("port") or 0)
        except (TypeError, ValueError):
            record_port = 0
    if parsed.hostname.lower() not in _LOCAL_SERVICE_HOSTS:
        return (record_port or port), raw
    if record_port in (0, DEFAULT_COMFYUI_PORT):
        return port, configured
    return record_port, raw


DEFAULT_COMMUNITY_SETTINGS: dict[str, Any] = {
    "timeout_seconds": 10,
    "cache_ttl_minutes": 30,
    "max_items_per_source": 30,
    "proxy": "",
    "custom_sources": [],
    "source_overrides": {},
    "removed_sources": [],
}
COMMUNITY_TIMEOUT_MIN = 3
COMMUNITY_TIMEOUT_MAX = 60
COMMUNITY_TTL_MIN = 1
COMMUNITY_TTL_MAX = 1440
COMMUNITY_MAX_ITEMS_MIN = 5
COMMUNITY_MAX_ITEMS_MAX = 80
COMMUNITY_MAX_CUSTOM_SOURCES = 50


DEFAULT_SETTINGS: dict[str, Any] = {
    "mode": "simple",
    "ui": {
        "theme": DEFAULT_UI_THEME,
        "animations": True,
        "complex_notice_shown": False,
        "crash_notice_shown": False,
    },
    "backup": {
        "last_backup_at": "",
    },
    "tray": {
        "close_to_tray": True,
        "hide_notice_shown": False,
    },
    "onboarding": {
        "first_run_done": False,
    },
    "features": {
        "advanced_workbench": False,
        "custom_generation_params": False,
        "deployment_logs": False,
        "custom_scan_roots": False,
        "show_infeasible_models": True,
        "mcp_write_access": False,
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
    "runtime": {
        "python_exe": "",
    },
    "external_mcp": {
        "blender_mcp_dir": "",
    },
    "security": {
        "api_token": "",
        "api_token_auto_generated": False,
    },
    "network": {
        "proxy": "",
    },
    "community": copy.deepcopy(DEFAULT_COMMUNITY_SETTINGS),
    "system": {
        "autostart": False,
    },
}

#: Maximum length for a stored Python interpreter path (Chinese / spaced paths
#: are kept intact; only absurdly long strings are rejected).
PYTHON_EXE_MAX_LEN = 1024

#: Maximum length for a stored blender-mcp install directory path.
BLENDER_MCP_DIR_MAX_LEN = 1024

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
    def _backup_corrupt(self) -> None:
        """Keep a copy of an unreadable/corrupt settings file before using defaults."""

        backup = self._path.with_name(f"{self._path.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")
        try:
            shutil.copy2(self._path, backup)
            apply_private_permissions(backup)
        except OSError:
            pass

    def _load(self) -> dict[str, Any]:
        if not self._path.exists():
            return copy.deepcopy(DEFAULT_SETTINGS)
        try:
            raw = self._path.read_text(encoding="utf-8")
            stored = json.loads(raw)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            self._backup_corrupt()
            return copy.deepcopy(DEFAULT_SETTINGS)
        if not isinstance(stored, dict):
            self._backup_corrupt()
            return copy.deepcopy(DEFAULT_SETTINGS)
        merged = deep_merge(DEFAULT_SETTINGS, stored)
        if "onboarding" not in stored:
            # Existing user upgrading from <=0.12.7 (settings file predates the
            # first-run onboarding flag): never auto-open the wizard for them.
            merged["onboarding"]["first_run_done"] = True
        return merged

    def _ensure(self) -> dict[str, Any]:
        if self._data is None:
            self._data = self._load()
            self._apply_proxy_env()
        return self._data

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # settings.json holds API keys / tokens / proxy credentials: atomic + private ACL.
        atomic_write_json(self._path, self._data, private=True)

    def ensure_local_api_token(self) -> dict[str, Any]:
        """Ensure a locally generated API token exists; returns redacted status.

        Precedence stays CLI > LAH_API_TOKEN env > persisted token. When no env
        override is present and the persisted token is empty, generate one and
        save it privately. Existing settings tokens are preserved (rotation is
        done by the user / settings UI).
        """

        with self._lock:
            current = self._ensure()
            existing = str((current.get("security") or {}).get("api_token") or "").strip()
            if existing:
                return {
                    "token": existing,
                    "created": False,
                    "text": str(current.get("security", {}).get("api_token", "")),
                }
            token = secrets.token_urlsafe(32)
            merged = deep_merge(
                current,
                {"security": {"api_token": token, "api_token_auto_generated": True}},
            )
            self._data = merged
            self._save()
            return {"token": token, "created": True, "text": merged["security"]["api_token"]}

    def _apply_proxy_env(self) -> None:
        """Mirror ``network.proxy`` into process env for httpx / subprocess downloads.

        An empty proxy clears the mirrored variables so later downloads do not
        accidentally reuse a stale proxy. Failures are non-fatal: settings must
        never break startup because the environment is read-only.
        """

        with contextlib.suppress(Exception):
            proxy = str(((self._data or {}).get("network") or {}).get("proxy") or "").strip()
            for var in _PROXY_ENV_VARS:
                if proxy:
                    os.environ[var] = proxy
                else:
                    os.environ.pop(var, None)

    def proxy_env(self) -> dict[str, str]:
        """Return the proxy env vars currently mirrored from settings (for diagnostics)."""

        return {var: os.environ[var] for var in _PROXY_ENV_VARS if var in os.environ}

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
            "ui": {
                "theme": str((data.get("ui") or {}).get("theme") or DEFAULT_UI_THEME),
                "animations": bool((data.get("ui") or {}).get("animations", True)),
            },
            "tray": {
                "close_to_tray": bool((data.get("tray") or {}).get("close_to_tray", True)),
                "hide_notice_shown": bool((data.get("tray") or {}).get("hide_notice_shown", False)),
            },
            "themes": list(UI_THEMES),
            "features": features,
            "configured_features": dict(data.get("features", {})),
            "locked_features": locked,
            "advanced_features": list(ADVANCED_FEATURES),
            "assistant": data["assistant"],
            "scan": data["scan"],
            "deploy": data["deploy"],
            "workbench": data["workbench"],
            "runtime": data["runtime"],
            "external_mcp": data["external_mcp"],
            "security": {
                "api_token_set": bool((data.get("security") or {}).get("api_token")),
                "api_token_hint": mask_secret((data.get("security") or {}).get("api_token")),
            },
            "network": data["network"],
            "community": data["community"],
            "system": data["system"],
        }

    # -------------------------------------------------------------- writing
    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise SettingsError("settings patch must be an object")
        patch = copy.deepcopy(patch)
        sec = patch.get("security")
        if isinstance(sec, dict) and "api_token" in sec and "api_token_auto_generated" not in sec:
            sec["api_token_auto_generated"] = False
        with self._lock:
            current = self._ensure()
            old_python = str((current.get("runtime") or {}).get("python_exe") or "")
            validated = self._validate_patch(patch, current)
            merged = deep_merge(current, validated)
            self._data = merged
            self._save()
            self._apply_proxy_env()
            new_python = str((merged.get("runtime") or {}).get("python_exe") or "")
        if new_python != old_python:
            self._clear_python_discovery_cache()
        return self.describe()

    @staticmethod
    def _clear_python_discovery_cache() -> None:
        """Drop cached Python discovery after the interpreter override changes.

        Lazy imports keep the settings service free of a circular dependency on
        the deploy / config discovery modules; a missing module is non-fatal.
        """

        try:
            from local_ai_hub.lifecycle.deploy import envpython

            envpython.clear_python_cache()
        except ImportError:
            pass
        try:
            from local_ai_hub import config as hub_config

            hub_config.clear_python_discovery_cache()
        except ImportError:
            pass

    def set_mode(self, mode: str) -> dict[str, Any]:
        if mode not in MODES:
            raise SettingsError(f"mode must be one of {MODES}")
        return self.update({"mode": mode})

    def set_theme(self, theme: str) -> dict[str, Any]:
        if theme not in UI_THEMES:
            raise SettingsError(f"ui.theme must be one of {UI_THEMES}")
        return self.update({"ui": {"theme": theme}})

    def set_close_to_tray(self, enabled: bool) -> dict[str, Any]:
        if not isinstance(enabled, bool):
            raise SettingsError("tray.close_to_tray must be boolean")
        return self.update({"tray": {"close_to_tray": enabled}})

    def set_tray_hide_notice_shown(self, shown: bool = True) -> dict[str, Any]:
        if not isinstance(shown, bool):
            raise SettingsError("tray.hide_notice_shown must be boolean")
        return self.update({"tray": {"hide_notice_shown": shown}})

    def onboarding_first_run_done(self) -> bool:
        with self._lock:
            section = self._ensure().get("onboarding") or {}
            return bool(section.get("first_run_done", False))

    def set_onboarding_first_run_done(self, done: bool = True) -> dict[str, Any]:
        if not isinstance(done, bool):
            raise SettingsError("onboarding.first_run_done must be boolean")
        return self.update({"onboarding": {"first_run_done": done}})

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
        if "ui" in patch:
            section = patch["ui"]
            if "theme" in section:
                theme = section["theme"]
                if not isinstance(theme, str) or theme not in UI_THEMES:
                    raise SettingsError("ui.theme must be one of " + ", ".join(UI_THEMES))
                section["theme"] = theme
            for key in ("animations", "complex_notice_shown", "crash_notice_shown"):
                if key in section and not isinstance(section[key], bool):
                    raise SettingsError(f"ui.{key} must be boolean")
        if "backup" in patch:
            section = patch["backup"]
            if "last_backup_at" in section:
                stamp = section["last_backup_at"]
                if not isinstance(stamp, str):
                    raise SettingsError("backup.last_backup_at must be a string")
                section["last_backup_at"] = stamp.strip()[:64]
        if "tray" in patch:
            section = patch["tray"]
            for key in ("close_to_tray", "hide_notice_shown"):
                if key in section and not isinstance(section[key], bool):
                    raise SettingsError(f"tray.{key} must be boolean")
        if "onboarding" in patch:
            section = patch["onboarding"]
            if "first_run_done" in section and not isinstance(section["first_run_done"], bool):
                raise SettingsError("onboarding.first_run_done must be boolean")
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
                if (
                    isinstance(section["max_steps"], bool)
                    or not isinstance(section["max_steps"], int)
                    or not 1 <= section["max_steps"] <= 8
                ):
                    raise SettingsError("assistant.max_steps must be an integer between 1 and 8")
            if "timeout_seconds" in section:
                timeout_value = section["timeout_seconds"]
                if (
                    isinstance(timeout_value, bool)
                    or not isinstance(timeout_value, (int, float))
                    or not 5 <= timeout_value <= 600
                ):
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
                if (
                    isinstance(section["max_depth"], bool)
                    or not isinstance(section["max_depth"], int)
                    or not 1 <= section["max_depth"] <= 6
                ):
                    raise SettingsError("scan.max_depth must be an integer between 1 and 6")
            if "probe_network" in section and not isinstance(section["probe_network"], bool):
                raise SettingsError("scan.probe_network must be boolean")
        if "deploy" in patch:
            section = patch["deploy"]
            if "port_start" in section:
                if (
                    isinstance(section["port_start"], bool)
                    or not isinstance(section["port_start"], int)
                    or not 1024 <= section["port_start"] <= 65000
                ):
                    raise SettingsError("deploy.port_start must be an integer between 1024 and 65000")
            if "models_dir" in section and not isinstance(section["models_dir"], str):
                raise SettingsError("deploy.models_dir must be a string")
            if "allow_cpu_fallback" in section and not isinstance(section["allow_cpu_fallback"], bool):
                raise SettingsError("deploy.allow_cpu_fallback must be boolean")
            if "hf_endpoint" in section:
                section["hf_endpoint"] = validate_hf_endpoint(section["hf_endpoint"])
        if "security" in patch:
            section = patch["security"]
            if "api_token" in section:
                section["api_token"] = validate_api_token(section["api_token"])
        if "network" in patch:
            section = patch["network"]
            if "proxy" in section:
                section["proxy"] = validate_proxy_url(section["proxy"])
        if "community" in patch:
            section = patch["community"]
            if "timeout_seconds" in section:
                value = section["timeout_seconds"]
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise SettingsError("community.timeout_seconds must be a number")
                if not COMMUNITY_TIMEOUT_MIN <= float(value) <= COMMUNITY_TIMEOUT_MAX:
                    raise SettingsError(
                        f"community.timeout_seconds must be between {COMMUNITY_TIMEOUT_MIN} and {COMMUNITY_TIMEOUT_MAX}"
                    )
                section["timeout_seconds"] = int(value) if float(value).is_integer() else float(value)
            if "cache_ttl_minutes" in section:
                value = section["cache_ttl_minutes"]
                if (
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or not COMMUNITY_TTL_MIN <= value <= COMMUNITY_TTL_MAX
                ):
                    raise SettingsError(
                        f"community.cache_ttl_minutes must be an integer between {COMMUNITY_TTL_MIN} and {COMMUNITY_TTL_MAX}"
                    )
            if "max_items_per_source" in section:
                value = section["max_items_per_source"]
                if (
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or not COMMUNITY_MAX_ITEMS_MIN <= value <= COMMUNITY_MAX_ITEMS_MAX
                ):
                    raise SettingsError(
                        "community.max_items_per_source must be an integer between "
                        f"{COMMUNITY_MAX_ITEMS_MIN} and {COMMUNITY_MAX_ITEMS_MAX}"
                    )
            if "proxy" in section:
                try:
                    section["proxy"] = validate_proxy_url(section["proxy"])
                except SettingsError as exc:
                    raise SettingsError(str(exc).replace("network.proxy", "community.proxy")) from None
            if "custom_sources" in section:
                sources = section["custom_sources"]
                if not isinstance(sources, list):
                    raise SettingsError("community.custom_sources must be a list")
                if len(sources) > COMMUNITY_MAX_CUSTOM_SOURCES:
                    raise SettingsError(
                        f"community.custom_sources supports at most {COMMUNITY_MAX_CUSTOM_SOURCES} sources"
                    )
                clean_sources: list[dict[str, Any]] = []
                for raw in sources:
                    if not isinstance(raw, dict):
                        raise SettingsError("community.custom_sources entries must be objects")
                    url = str(raw.get("url") or "").strip()
                    try:
                        parsed_url = urllib.parse.urlsplit(url)
                    except ValueError:
                        parsed_url = urllib.parse.SplitResult("", "", "", "", "")
                    if parsed_url.scheme not in {"http", "https"} or not parsed_url.hostname:
                        raise SettingsError("community.custom_sources url must start with http:// or https://")
                    if len(url) > 500:
                        raise SettingsError("community.custom_sources url is too long (max 500)")
                    name = str(raw.get("name") or "").strip()[:80]
                    source_id = str(raw.get("id") or "").strip()[:64]
                    entry: dict[str, Any] = {"name": name, "url": url, "enabled": bool(raw.get("enabled", True))}
                    if source_id:
                        entry["id"] = source_id
                    clean_sources.append(entry)
                section["custom_sources"] = clean_sources
            if "source_overrides" in section:
                overrides = section["source_overrides"]
                if not isinstance(overrides, dict):
                    raise SettingsError("community.source_overrides must be an object")
                clean_overrides: dict[str, bool] = {}
                for key, value in overrides.items():
                    if not isinstance(key, str) or not key.strip():
                        raise SettingsError("community.source_overrides keys must be non-empty strings")
                    if not isinstance(value, bool):
                        raise SettingsError("community.source_overrides values must be boolean")
                    clean_overrides[key.strip()[:64]] = value
                section["source_overrides"] = clean_overrides
            if "removed_sources" in section:
                removed = section["removed_sources"]
                if not isinstance(removed, list) or not all(isinstance(item, str) for item in removed):
                    raise SettingsError("community.removed_sources must be a list of strings")
                section["removed_sources"] = list(dict.fromkeys(item.strip()[:64] for item in removed if item.strip()))
        if "system" in patch:
            section = patch["system"]
            if "autostart" in section and not isinstance(section["autostart"], bool):
                raise SettingsError("system.autostart must be boolean")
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
                if (
                    not isinstance(port, int)
                    or isinstance(port, bool)
                    or not COMFYUI_PORT_MIN <= port <= COMFYUI_PORT_MAX
                ):
                    raise SettingsError(
                        f"workbench.comfyui_port must be an integer between {COMFYUI_PORT_MIN} and {COMFYUI_PORT_MAX}"
                    )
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
                    if isinstance(value, bool) or not isinstance(value, int) or value < 128 or value > 10_000_000:
                        raise SettingsError(f"coding_tools.{key} must be an integer between 128 and 10000000")
        if "runtime" in patch:
            section = patch["runtime"]
            if "python_exe" in section:
                value = section["python_exe"]
                if not isinstance(value, str):
                    raise SettingsError("runtime.python_exe must be a string")
                value = value.strip()
                if len(value) > PYTHON_EXE_MAX_LEN:
                    raise SettingsError(f"runtime.python_exe must be at most {PYTHON_EXE_MAX_LEN} characters")
                section["python_exe"] = value
        if "external_mcp" in patch:
            section = patch["external_mcp"]
            if "blender_mcp_dir" in section:
                value = section["blender_mcp_dir"]
                if not isinstance(value, str):
                    raise SettingsError("external_mcp.blender_mcp_dir must be a string")
                value = value.strip()
                if len(value) > BLENDER_MCP_DIR_MAX_LEN:
                    raise SettingsError(
                        f"external_mcp.blender_mcp_dir must be at most {BLENDER_MCP_DIR_MAX_LEN} characters"
                    )
                section["blender_mcp_dir"] = value
