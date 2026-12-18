"""Bridge between the v0.3.x core service and the restored lifecycle subsystem.

The lifecycle subsystem (deployment engine, workbench, MCP, natural-language
assistant, skill registry) keeps its own SQLite database / settings / outputs.
It is stored under ``<core data dir>/lifecycle`` so it never collides with the
core ``settings.json``, ``scan_cache.json`` or ``remote_catalog.json`` files.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def lifecycle_data_dir(core_paths: Any) -> Path:
    """Return the isolated data directory used by the lifecycle subsystem."""

    return Path(core_paths.data_dir) / "lifecycle"


def build_lifecycle_container(core_paths: Any) -> Any:
    """Create a configured :class:`AppContainer` for the restored subsystem."""

    from .lifecycle.config import AppPaths as LifecyclePaths
    from .lifecycle.container import AppContainer

    paths = LifecyclePaths.resolve(data_dir=lifecycle_data_dir(core_paths))
    return AppContainer(paths=paths)
