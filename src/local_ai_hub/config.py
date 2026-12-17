"""Application paths and environment configuration.

Runtime state (remote catalog cache, scan cache, settings) never lives inside
the source tree by default. Use ``LAH_DATA_DIR`` to relocate it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

APP_NAME = "Local AI Hub"
APP_VERSION = "0.2.0"
SCHEMA_VERSION = 1
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def package_root() -> Path:
    return Path(__file__).resolve().parent


def project_root() -> Path:
    return package_root().parents[2]


def _default_data_dir() -> Path:
    env = os.environ.get("LAH_DATA_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / ".local-ai-hub").resolve()


def env_list(name: str) -> list[str]:
    raw = os.environ.get(name, "")
    return [part.strip() for part in raw.replace(";", os.pathsep).split(os.pathsep) if part.strip()]


@dataclass(frozen=True)
class AppPaths:
    root: Path
    package_dir: Path
    data_dir: Path
    catalog_file: Path
    tiers_file: Path
    static_dir: Path
    settings_file: Path
    remote_catalog_file: Path
    scan_cache_file: Path
    logs_dir: Path

    @classmethod
    def resolve(
        cls,
        root: Path | str | None = None,
        data_dir: Path | str | None = None,
    ) -> "AppPaths":
        repo_root = Path(root).expanduser().resolve() if root else project_root()
        pkg = package_root()
        if data_dir is None:
            data_path = _default_data_dir()
        else:
            data_path = Path(data_dir).expanduser().resolve()
        data_path.mkdir(parents=True, exist_ok=True)
        paths = cls(
            root=repo_root,
            package_dir=pkg,
            data_dir=data_path,
            catalog_file=pkg / "data" / "model_catalog.json",
            tiers_file=pkg / "data" / "tiers.json",
            static_dir=pkg / "static",
            settings_file=data_path / "settings.json",
            remote_catalog_file=data_path / "remote_catalog.json",
            scan_cache_file=data_path / "scan_cache.json",
            logs_dir=data_path / "logs",
        )
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        return paths


@lru_cache(maxsize=1)
def get_paths() -> AppPaths:
    return AppPaths.resolve()


def reset_paths_cache() -> None:
    get_paths.cache_clear()