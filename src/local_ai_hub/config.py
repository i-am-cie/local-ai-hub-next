"""Application paths and environment configuration.

Runtime state (remote catalog cache, scan cache, settings) never lives inside
the source tree by default. Use ``LAH_DATA_DIR`` to relocate it.
"""

from __future__ import annotations

import contextlib
import glob
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from .winproc import CREATE_NO_WINDOW as _CREATE_NO_WINDOW
from .winproc import hidden_subprocess_kwargs

APP_NAME = "Local AI Hub"
APP_VERSION = "0.21.1"
CREATE_NO_WINDOW = _CREATE_NO_WINDOW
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
        if isinstance(record.args, tuple) and record.args:
            record.args = tuple(
                self._pattern.sub(r"\1***", item) if isinstance(item, str) else item for item in record.args
            )
        if isinstance(record.msg, str):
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


def is_frozen() -> bool:
    """Whether the process runs inside a PyInstaller packaged EXE."""

    return bool(getattr(sys, "frozen", False))


INSTALLER_REGISTRY_KEY = "Software\\LocalAIHub"


def installer_data_dir(*, frozen: bool | None = None) -> Path | None:
    """Read the installer-selected data directory from the Windows registry.

    The installer writes ``DataDir`` under ``HKCU\\Software\\LocalAIHub`` (and
    ``HKLM`` for all-users installs); per-user settings take precedence.
    Source mode ignores the registry so development/tests stay isolated.
    """

    if sys.platform != "win32":
        return None
    if frozen is None:
        frozen = is_frozen()
    if not frozen:
        return None
    try:
        import winreg
    except ImportError:
        return None
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, INSTALLER_REGISTRY_KEY) as key:
                raw, _kind = winreg.QueryValueEx(key, "DataDir")
        except OSError:
            continue
        text = str(raw or "").strip()
        if text:
            return Path(os.path.expandvars(text)).expanduser().resolve(strict=False)
    return None


def legacy_localappdata_data_dir() -> Path:
    """Default data dir used by the previous <=0.12.8 frozen EXE builds."""

    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return (Path(base) / "LocalAIHub" / "data").expanduser()


def default_data_dir() -> Path:
    """Default per-user data directory for the current run mode.

    - Frozen/installed: registry ``DataDir`` > ``%LOCALAPPDATA%\\LocalAIHub\\data``.
    - Source checkout: ``~/.local-ai-hub`` (registry ignored), unchanged.
    """

    installed = installer_data_dir()
    if installed is not None:
        return installed
    if is_frozen():
        return legacy_localappdata_data_dir()
    return (Path.home() / ".local-ai-hub").expanduser()


def resolve_data_dir(explicit: Path | str | None = None) -> Path:
    """Resolve the runtime data directory.

    Precedence: explicit argument > ``LAH_DATA_DIR`` environment variable >
    per-mode default. ``~`` is expanded and Chinese/home paths are kept intact;
    ``resolve(strict=False)`` never raises just because the directory does not
    exist yet.
    """

    if explicit is not None and str(explicit).strip():
        raw = Path(explicit)
    else:
        env = os.environ.get("LAH_DATA_DIR")
        raw = Path(env) if env and env.strip() else default_data_dir()
    return raw.expanduser().resolve(strict=False)


class DataDirError(RuntimeError):
    """数据目录无法创建或访问（权限不足、磁盘已满、路径被文件占用等）。"""


def ensure_data_dir(path: Path) -> None:
    """Create the data directory with a readable Chinese error on failure."""

    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DataDirError(
            f"无法创建数据目录 {path}（{exc}）；请检查目录权限与磁盘空间，"
            "或通过 --data-dir / LAH_DATA_DIR 指定其他可写目录。"
        ) from exc


# ---------------------------------------------------------------------------
# Legacy data migration (packaged EXE only)
# ---------------------------------------------------------------------------

# State files carried over from older builds: core files live at the legacy
# root, lifecycle state lives under its ``lifecycle`` subdirectory.
LEGACY_STATE_FILES: tuple[str, ...] = (
    "settings.json",
    "local_overrides.json",
    "local_ai_hub.db",
    "remote_catalog.json",
    "scan_cache.json",
    "skill_state.json",
    "discovery_cache.json",
    "last_plan.json",
    "last_scan.json",
)

_DB_SIDECAR_SUFFIXES = ("-wal", "-shm")
_MIGRATION_MARKER = ".legacy-migration.json"


@dataclass
class MigrationReport:
    """Outcome of a best-effort legacy-data migration."""

    copied: list[str] = field(default_factory=list)
    skipped_existing: list[str] = field(default_factory=list)
    skipped_corrupt: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    migrated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "migrated": self.migrated,
            "sources": self.sources,
            "copied": self.copied,
            "skipped_existing": self.skipped_existing,
            "skipped_corrupt": self.skipped_corrupt,
        }


def _sqlite_integrity_ok(db_path: Path) -> bool:
    """Open the database read-only and run ``PRAGMA integrity_check``."""

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
        finally:
            conn.close()
        return bool(row and str(row[0]).strip().lower() == "ok")
    except sqlite3.Error:
        return False


def _copy_state_file(src: Path, dest: Path, report: MigrationReport) -> None:
    """Copy one legacy state file without overwriting or copying corrupt data."""

    if dest.exists():
        report.skipped_existing.append(str(dest))
        return
    try:
        if src.name.endswith(".json"):
            json.loads(src.read_text(encoding="utf-8"))
        elif src.name == "local_ai_hub.db" and not _sqlite_integrity_ok(src):
            report.skipped_corrupt.append(str(src))
            return
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        report.skipped_corrupt.append(str(src))
        return

    sidecars: list[Path] = []
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        if src.name == "local_ai_hub.db":
            for suffix in _DB_SIDECAR_SUFFIXES:
                sidecar = src.with_name(src.name + suffix)
                if sidecar.is_file():
                    shutil.copy2(sidecar, dest.with_name(dest.name + suffix))
                    sidecars.append(dest.with_name(dest.name + suffix))
            # Verify the copied database opens cleanly; roll back a partial copy.
            if not _sqlite_integrity_ok(dest):
                for partial in [dest, *sidecars]:
                    with contextlib.suppress(OSError):
                        partial.unlink()
                report.skipped_corrupt.append(str(src))
                return
        report.copied.append(str(dest))
    except OSError:
        report.skipped_corrupt.append(str(src))


def _copy_tree_missing(src: Path, dest: Path, report: MigrationReport) -> None:
    """Copy a legacy data subtree without overwriting or deleting anything."""

    for item in sorted(src.rglob("*")):
        rel = item.relative_to(src)
        target = dest / rel
        if item.is_dir():
            with contextlib.suppress(OSError):
                target.mkdir(parents=True, exist_ok=True)
            continue
        if target.exists():
            report.skipped_existing.append(str(target))
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            report.copied.append(str(target))
        except OSError:
            report.skipped_corrupt.append(str(item))


def migrate_legacy_data(
    data_dir: Path,
    *,
    frozen: bool | None = None,
    legacy_roots: list[Path] | None = None,
    include_builtin_roots: bool = True,
) -> MigrationReport:
    """Copy legacy state files into ``data_dir`` (best-effort, idempotent).

    Rules:

    - Only runs automatically inside a frozen EXE; source development never
      pulls a workstation's old history into the checkout data directory.
    - Source files are never deleted. A destination that already exists is
      skipped, never overwritten.
    - Unparseable JSON / SQLite databases failing integrity check are skipped
      and recorded instead of copying a corrupt duplicate.
    - A marker file is written after the pass; subsequent launches do not
      rescan the legacy locations.

    ``include_builtin_roots`` is disabled by tests so only injected
    ``legacy_roots`` under ``tmp_path`` are scanned; production builds keep
    the default home / EXE-sibling locations.
    """

    report = MigrationReport()
    marker = data_dir / _MIGRATION_MARKER
    if marker.exists():
        report.migrated = True
        return report

    if frozen is None:
        frozen = is_frozen()
    if not frozen:
        return report

    roots: list[Path] = []
    if include_builtin_roots:
        roots.append(Path.home() / ".local-ai-hub")
        if is_frozen():
            roots.append(Path(sys.executable).resolve().parent / "data")
            old_default = legacy_localappdata_data_dir()
            if old_default.is_dir():
                roots.append(old_default)
    if legacy_roots:
        roots.extend(Path(root) for root in legacy_roots)

    dest_resolved = data_dir.resolve(strict=False)
    for root in roots:
        root = root.expanduser()
        if not root.is_dir():
            continue
        if root.resolve(strict=False) == dest_resolved:
            continue
        report.sources.append(str(root))
        for name in LEGACY_STATE_FILES:
            src = root / name
            if src.is_file():
                _copy_state_file(src, data_dir / name, report)
        legacy_lifecycle = root / "lifecycle"
        if legacy_lifecycle.is_dir():
            for name in LEGACY_STATE_FILES:
                src = legacy_lifecycle / name
                if src.is_file():
                    _copy_state_file(src, data_dir / "lifecycle" / name, report)
        # Preserve AI comic-drama projects / custom templates when the user
        # selects a new DataDir in the installer (old data is never deleted).
        legacy_drama = root / "lifecycle" / "drama"
        drama_root = root / "drama"
        for src_dir, dest_dir in (
            (drama_root, data_dir / "drama"),
            (legacy_drama, data_dir / "lifecycle" / "drama"),
        ):
            if src_dir.is_dir():
                _copy_tree_missing(src_dir, dest_dir, report)

    report.migrated = True
    with contextlib.suppress(OSError):
        # The marker is only an idempotency guard; its absence must not abort startup.
        marker.write_text(json.dumps(report.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return report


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
            **hidden_subprocess_kwargs(),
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


def configured_python_exe(overrides: dict[str, Any] | None) -> str:
    """Read an explicit Python interpreter override.

    Accepts either a top-level ``python_exe`` key (``local_overrides.json`` /
    legacy callers) or the lifecycle settings ``runtime.python_exe`` section.
    Chinese characters and spaces are preserved; surrounding quotes are stripped.
    """

    if not overrides:
        return ""
    top = overrides.get("python_exe")
    if isinstance(top, str) and top.strip():
        return top.strip().strip('"')
    runtime = overrides.get("runtime")
    if isinstance(runtime, dict):
        nested = runtime.get("python_exe")
        if isinstance(nested, str) and nested.strip():
            return nested.strip().strip('"')
    return ""


def clear_python_discovery_cache() -> None:
    """Drop the cached system-Python discovery after the override changes."""

    _SYSTEM_PYTHON_CACHE.clear()


def discover_python_exe(overrides: dict[str, Any] | None = None) -> tuple[str | None, str]:
    """Locate a real Python interpreter for launch commands.

    Returns ``(path, source)`` where source is ``configured``, ``runtime``,
    ``system`` or ``missing``. In a frozen single-file EXE ``sys.executable``
    points at LocalAIHub.exe and is never returned as a Python interpreter.
    """

    frozen = bool(getattr(sys, "frozen", False))
    env_value = os.environ.get("LAH_PYTHON")
    override_value = configured_python_exe(overrides)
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
        data_path = resolve_data_dir(data_dir)
        ensure_data_dir(data_path)
        migrate_legacy_data(data_path)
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
