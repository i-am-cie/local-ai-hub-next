"""Backend dispatcher between the compiled ``_native_core`` extension and the
pure-Python :mod:`local_ai_hub.native_core` fallback.

Selection rules (``LAH_NATIVE_CORE`` environment variable):

* unset / ``auto`` — try importing the compiled extension; fall back to the
  pure-Python module and record a debug message when it is missing.
* ``python`` / ``0`` / ``off`` / ``disable`` / ``false`` / ``no`` — force the
  pure-Python backend.
* ``native`` / ``1`` / ``on`` / ``enable`` / ``true`` / ``yes`` — force the
  compiled extension; raise :class:`ImportError` if it cannot be loaded.

The dispatcher accepts both :class:`pathlib.Path` and ``str`` inputs and
forwards them to whichever backend is active.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger("local_ai_hub.native")

_ENV_VAR = "LAH_NATIVE_CORE"

_FORCE_PYTHON = {"python", "0", "off", "disable", "false", "no"}
_FORCE_NATIVE = {"native", "1", "on", "enable", "true", "yes"}

_backend: str | None = None
_module: Any = None


def _python_core() -> Any:
    from . import native_core

    return native_core


def _load_native() -> Any:
    from . import _native_core  # type: ignore[attr-defined]

    return _native_core


def _resolve() -> tuple[str, Any]:
    force = os.environ.get(_ENV_VAR)
    if force is not None:
        token = force.strip().lower()
        if token in _FORCE_PYTHON:
            return "python", _python_core()
        if token in _FORCE_NATIVE:
            return "native", _load_native()
        # Unknown override values are treated as "auto" instead of breaking the app.
    try:
        return "native", _load_native()
    except ImportError:
        logger.debug(
            "compiled _native_core unavailable; falling back to pure-Python native_core",
            exc_info=True,
        )
        return "python", _python_core()


def _ensure() -> tuple[str, Any]:
    global _backend, _module
    if _backend is None:
        _backend, _module = _resolve()
    return _backend, _module


def backend() -> str:
    """Return ``"native"`` or ``"python"`` for the active backend."""

    name, _ = _ensure()
    return name


def available() -> bool:
    """True when the active backend is the compiled extension."""

    return backend() == "native"


def sha256_file(path: Path | str) -> str:
    _, module = _ensure()
    return module.sha256_file(str(path))


def sha256_files(paths: Any, threads: int = 0) -> list[str | None]:
    _, module = _ensure()
    return module.sha256_files([str(p) for p in paths], threads)


def verify_manifest_files(
    root: Path | str,
    raw_rels: Any,
    expected_hashes: Any,
    threads: int = 0,
) -> list[str]:
    _, module = _ensure()
    return module.verify_manifest_files(str(root), list(raw_rels), list(expected_hashes), threads)
