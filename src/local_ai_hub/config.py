"""Application paths and environment configuration.

Runtime state (remote catalog cache, scan cache, settings) never lives inside
the source tree by default. Use ``LAH_DATA_DIR`` to relocate it.
"""

from __future__ import annotations

import glob
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

APP_NAME = "Local AI Hub"
APP_VERSION = "0.5.3"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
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


def _is_frozen_self(path: str | Path) -> bool:
    """True when ``path`` points at the packaged LocalAIHub executable itself."""

    if not getattr(sys, "frozen", False):
        return False
    try:
        return Path(path).resolve() == Path(sys.executable).resolve()
    except OSError:
        return os.path.normcase(str(path)) == os.path.normcase(str(sys.executable))


def _probe_python(cmd: list[str], timeout: float = 8.0) -> str | None:
    """Run ``cmd -c ...`` and return the real interpreter path it reports."""

    try:
        proc = subprocess.run(
            [*cmd, "-c", "import sys; print(sys.executable)"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    text = (proc.stdout or "").strip()
    if not text:
        return None
    candidate = text.splitlines()[-1].strip()
    if not candidate or _is_frozen_self(candidate) or not Path(candidate).is_file():
        return None
    return candidate


def _system_python_candidates() -> list[list[str]]:
    candidates: list[list[str]] = []
    launcher = shutil.which("py")
    if launcher:
        candidates.append([launcher, "-3"])
    for name in ("python", "python3"):
        exe = shutil.which(name)
        if exe and not _is_frozen_self(exe):
            candidates.append([exe])
    if os.name == "nt":
        patterns = [
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python" / "Python3*" / "python.exe",
            Path(os.environ.get("USERPROFILE", "")) / "miniconda3" / "python.exe",
            Path(os.environ.get("USERPROFILE", "")) / "anaconda3" / "python.exe",
        ]
        for base in (Path("C:/"), Path(os.environ.get("PROGRAMFILES", "C:/Program Files"))):
            patterns.append(base / "Python3*" / "python.exe")
        for pattern in patterns:
            try:
                matches = [Path(m) for m in sorted(glob.glob(str(pattern)), reverse=True)]
            except OSError:
                matches = []
            for match in matches:
                if match.is_file() and not _is_frozen_self(match):
                    candidates.append([str(match)])
    return candidates


_SYSTEM_PYTHON_CACHE: dict[tuple[tuple[str, ...], ...], str | None] = {}


def _discover_system_python() -> str | None:
    """Probe system Python candidates once per candidate list (no console popups)."""

    candidates = _system_python_candidates()
    key = tuple(tuple(cmd) for cmd in candidates)
    if key in _SYSTEM_PYTHON_CACHE:
        return _SYSTEM_PYTHON_CACHE[key]
    found_python: str | None = None
    for cmd in candidates:
        found = _probe_python(cmd)
        if found:
            found_python = found
            break
    _SYSTEM_PYTHON_CACHE[key] = found_python
    return found_python


def discover_python_exe(overrides: dict[str, Any] | None = None) -> tuple[str | None, str]:
    """Locate a real Python interpreter for launch commands.

    Returns ``(path, source)`` where source is ``configured``, ``runtime``,
    ``system`` or ``missing``. In a frozen single-file EXE ``sys.executable``
    points at LocalAIHub.exe and is never returned as a Python interpreter.
    """

    frozen = bool(getattr(sys, "frozen", False))
    env_value = os.environ.get("LAH_PYTHON")
    override_value = (overrides or {}).get("python_exe")
    for candidate in (env_value, override_value):
        if isinstance(candidate, str) and candidate.strip():
            text = candidate.strip().strip('"')
            if not frozen:
                return text, "configured"
            resolved = text if Path(text).is_file() else shutil.which(text)
            if resolved and _is_frozen_self(resolved):
                resolved = None
            if resolved:
                found = _probe_python([resolved])
                if found:
                    return found, "configured"
    if not frozen and sys.executable:
        return sys.executable, "runtime"
    found = _discover_system_python()
    if found:
        return found, "system"
    return None, "missing"


def resolve_python_exe(overrides: dict[str, Any] | None = None) -> str:
    """Resolve the Python interpreter shown in toolchain info and launch commands.

    Order: configured override (``LAH_PYTHON`` / ``local_overrides.python_exe``),
    running interpreter (source mode only), then discovered system Python.
    Frozen builds never substitute LocalAIHub.exe for Python.
    """

    found, _source = discover_python_exe(overrides)
    return found or "python"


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
