"""Resolve a real Python interpreter usable for creating virtual environments.

When running from the packaged PyInstaller EXE, ``sys.executable`` points at
``LocalAIHub.exe`` itself and cannot execute ``-m venv``. This helper locates a
system Python (``LAH_PYTHON`` override, ``py -3`` launcher, or PATH).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path


def _probe(cmd: list[str], timeout: float = 10.0) -> str | None:
    try:
        proc = subprocess.run(
            [*cmd, "-c", "import sys; print(sys.executable)"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    candidate = (proc.stdout or "").strip().splitlines()[-1] if (proc.stdout or "").strip() else ""
    return candidate if candidate and Path(candidate).is_file() else None


@lru_cache(maxsize=1)
def system_python() -> str:
    """Return a Python executable that can create venvs. Raises RuntimeError if none."""

    if not getattr(sys, "frozen", False):
        return sys.executable

    override = os.environ.get("LAH_PYTHON")
    if override and Path(override).is_file():
        found = _probe([override])
        if found:
            return found

    launcher = shutil.which("py")
    if launcher:
        found = _probe([launcher, "-3"])
        if found:
            return found

    for name in ("python", "python3"):
        exe = shutil.which(name)
        if not exe:
            continue
        # Guard against the Windows Store placeholder that exists on PATH.
        found = _probe([exe])
        if found:
            return found

    raise RuntimeError("未找到可用于创建虚拟环境的系统 Python（可安装 Python 3.11+ 或设置 LAH_PYTHON）")