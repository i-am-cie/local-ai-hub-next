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


def build_lifecycle_container(core_paths: Any, hub: Any | None = None) -> Any:
    """Create a configured :class:`AppContainer` for the restored subsystem.

    ``hub`` is the live core :class:`HubService` when one exists, so lifecycle
    MCP tools that touch online updates share the same catalog/service state.
    """

    from .lifecycle.config import AppPaths as LifecyclePaths
    from .lifecycle.container import AppContainer

    paths = LifecyclePaths.resolve(data_dir=lifecycle_data_dir(core_paths))
    container = AppContainer(paths=paths)
    # v0.22.0: the feedback center lives in the core data dir (shared with the
    # local HTTP API / CLI) instead of the lifecycle sub-directory.
    container.core_data_dir = Path(core_paths.data_dir)  # type: ignore[attr-defined]
    if hub is not None:
        container.hub = hub  # type: ignore[attr-defined]  # dynamic extension used by online MCP tools
        feedback = getattr(hub, "feedback", None)
        if feedback is not None:
            container.feedback = feedback
    return container
