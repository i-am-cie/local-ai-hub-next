"""Central configuration: paths, constants and environment overrides.

All runtime state (database, logs, outputs, cached plans, skill state) lives in
``data/`` (ignored by git) or in the directory pointed to by ``LAH_DATA_DIR``.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from local_ai_hub.config import (
    APP_VERSION,  # noqa: F401 - re-exported by lifecycle submodules
    default_data_dir,
    ensure_data_dir,
    migrate_legacy_data,
    resolve_data_dir,
)

APP_NAME = "Local AI Hub"
SCHEMA_VERSION = 1

IS_FROZEN = bool(getattr(sys, "frozen", False))
# Source checkout: repository root (src/local_ai_hub/lifecycle/config.py -> parents[3]).
# PyInstaller bundle: temporary extraction dir (_MEIPASS) with bundled skills/data.
PROJECT_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[3]))


def _default_data_dir(root_path: Path) -> Path:
    """Where runtime data lives when no explicit data dir / LAH_DATA_DIR is given.

    In a packaged EXE the bundle directory is read-only/temporary, so keep user
    data (SQLite, settings, logs, generated outputs, downloaded models) in the
    per-user application data folder — the same default the core config uses.
    Source runs keep using ``<repo>/data``.
    """

    if IS_FROZEN:
        return default_data_dir()
    return (root_path / "data").resolve()


@dataclass(frozen=True)
class AppPaths:
    """Resolved filesystem layout for a running instance."""

    root: Path
    data_dir: Path
    db_path: Path
    settings_file: Path
    skill_state_file: Path
    discovery_cache_file: Path
    last_plan_file: Path
    logs_dir: Path
    outputs_dir: Path
    work_dir: Path
    envs_dir: Path
    skills_dir: Path
    catalog_file: Path
    workflows_dir: Path
    web_dir: Path
    static_dir: Path

    @classmethod
    def resolve(cls, root: Path | str | None = None, data_dir: Path | str | None = None) -> AppPaths:
        root_path = Path(root).resolve() if root else PROJECT_ROOT
        if data_dir is not None:
            data_path = resolve_data_dir(data_dir)
        else:
            env_dir = os.environ.get("LAH_DATA_DIR")
            data_path = resolve_data_dir(env_dir) if env_dir else _default_data_dir(root_path)

        ensure_data_dir(data_path)
        migrate_legacy_data(data_path)
        paths = cls(
            root=root_path,
            data_dir=data_path,
            db_path=data_path / "local_ai_hub.db",
            settings_file=data_path / "settings.json",
            skill_state_file=data_path / "skill_state.json",
            discovery_cache_file=data_path / "discovery_cache.json",
            last_plan_file=data_path / "last_plan.json",
            logs_dir=data_path / "logs",
            outputs_dir=data_path / "outputs",
            work_dir=data_path / "work",
            envs_dir=data_path / "environments",
            skills_dir=root_path / "skills",
            catalog_file=Path(__file__).resolve().parent / "data" / "model_catalog.json",
            workflows_dir=Path(__file__).resolve().parent / "data" / "workflows",
            web_dir=root_path / "web",
            static_dir=root_path / "web",
        )
        return paths

    def ensure_runtime_dirs(self) -> None:
        for directory in (self.data_dir, self.logs_dir, self.outputs_dir, self.work_dir, self.envs_dir):
            directory.mkdir(parents=True, exist_ok=True)

    @property
    def last_scan_file(self) -> Path:
        """Persisted summary of the most recent local model scan."""

        return self.data_dir / "last_scan.json"


@lru_cache(maxsize=1)
def get_paths() -> AppPaths:
    """Return the cached AppPaths for the current process."""

    paths = AppPaths.resolve()
    paths.ensure_runtime_dirs()
    return paths


def reset_paths_cache() -> None:
    """Clear the AppPaths cache (used by tests that change LAH_DATA_DIR)."""

    get_paths.cache_clear()