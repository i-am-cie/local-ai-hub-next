"""Application paths and environment configuration.

Runtime state (remote catalog cache, scan cache, settings) never lives inside
the source tree by default. Use ``LAH_DATA_DIR`` to relocate it.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

APP_NAME = "Local AI Hub"
APP_VERSION = "0.4.8"
SCHEMA_VERSION = 1
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_LOG_LEVEL = "INFO"
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


class SensitiveQueryFilter(logging.Filter):
    """Mask token-like query parameters in access/error log records."""

    _pattern = re.compile(
        r"([?&](?:token|access_token|api_key|key|auth)=)[^&\s\"']+",
        re.IGNORECASE,
    )

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                self._pattern.sub(r"\1***", item) if isinstance(item, str) else item for item in record.args
            )
        elif isinstance(record.msg, str):
            record.msg = self._pattern.sub(r"\1***", record.msg)
        return True


def configure_logging(level: str | int | None = None) -> int:
    """Configure package logging from ``LAH_LOG_LEVEL`` (default INFO).

    Safe to call from CLI, API factory and tests: root handlers are configured
    only once and the ``local_ai_hub`` logger level follows the resolved value.
    """

    raw: str | int | None = level
    if raw is None:
        raw = os.environ.get("LAH_LOG_LEVEL") or DEFAULT_LOG_LEVEL
    if isinstance(raw, str):
        raw = raw.strip().upper()
        numeric = getattr(logging, raw, None)
        if not isinstance(numeric, int) or isinstance(numeric, bool):
            numeric = logging.INFO
    else:
        numeric = int(raw)
    if not logging.getLogger().handlers:
        logging.basicConfig(level=numeric, format=LOG_FORMAT, stream=sys.stderr)
    logging.getLogger("local_ai_hub").setLevel(numeric)
    for logger_name in ("uvicorn.access", "uvicorn.error"):
        target = logging.getLogger(logger_name)
        if not any(isinstance(f, SensitiveQueryFilter) for f in target.filters):
            target.addFilter(SensitiveQueryFilter())
    return numeric


def package_root() -> Path:
    return Path(__file__).resolve().parent


def _default_data_dir() -> Path:
    env = os.environ.get("LAH_DATA_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / ".local-ai-hub").resolve()


def resolve_python_exe(overrides: dict[str, Any] | None = None) -> str:
    """Resolve the Python interpreter shown in toolchain info and launch commands.

    ``LAH_PYTHON`` wins so pipx / uv-tool / virtualenv users can point launch
    commands at a specific interpreter; ``local_overrides.python_exe`` is the
    persistent equivalent, otherwise the running application interpreter is
    used instead of whatever ``python`` happens to be first on PATH.
    """

    env_value = os.environ.get("LAH_PYTHON")
    override_value = (overrides or {}).get("python_exe")
    for candidate in (env_value, override_value):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return sys.executable or "python"


def env_list(name: str) -> list[str]:
    """Split a path-list environment variable using the platform separator only."""

    raw = os.environ.get(name, "")
    return [part.strip().strip('"') for part in raw.split(os.pathsep) if part.strip()]


@dataclass(frozen=True)
class AppPaths:
    package_dir: Path
    data_dir: Path
    catalog_file: Path
    tiers_file: Path
    static_dir: Path
    settings_file: Path
    remote_catalog_file: Path
    scan_cache_file: Path
    local_overrides_file: Path

    @classmethod
    def resolve(
        cls,
        data_dir: Path | str | None = None,
    ) -> AppPaths:
        pkg = package_root()
        data_path = _default_data_dir() if data_dir is None else Path(data_dir).expanduser().resolve()
        data_path.mkdir(parents=True, exist_ok=True)
        paths = cls(
            package_dir=pkg,
            data_dir=data_path,
            catalog_file=pkg / "data" / "model_catalog.json",
            tiers_file=pkg / "data" / "tiers.json",
            static_dir=pkg / "static",
            settings_file=data_path / "settings.json",
            remote_catalog_file=data_path / "remote_catalog.json",
            scan_cache_file=data_path / "scan_cache.json",
            local_overrides_file=data_path / "local_overrides.json",
        )
        return paths


@lru_cache(maxsize=1)
def get_paths() -> AppPaths:
    return AppPaths.resolve()


class LocalOverridesError(ValueError):
    """Raised when ``local_overrides.json`` exists but cannot be parsed safely."""


def read_local_overrides(paths: AppPaths, *, strict: bool = False) -> dict[str, Any]:
    """Load optional machine-specific paths from ``<data_dir>/local_overrides.json``.

    Keeping user paths in a data-dir file (see ``examples/local_overrides.example.json``)
    lets the repository stay free of author-specific drive letters while still
    allowing a workstation to opt into its own model/tool roots and custom
    ``local_match`` patterns.

    A missing file is an empty override set. A corrupt file is also tolerated
    for read-only startup (best-effort defaults), but callers that are about to
    rewrite the file must pass ``strict=True`` so hand-written ``local_match``
    rules are never silently discarded.
    """

    path = paths.local_overrides_file
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        if strict:
            raise LocalOverridesError(f"{path.name} 无法解析（{exc}）；请修复或删除该文件后重试") from exc
        return {}
    if not isinstance(data, dict):
        if strict:
            raise LocalOverridesError(f"{path.name} 顶层必须是 JSON 对象")
        return {}
    return data
