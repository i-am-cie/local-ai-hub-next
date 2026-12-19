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


CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _probe(cmd: list[str], timeout: float = 10.0) -> str | None:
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
    candidate = (proc.stdout or "").strip().splitlines()[-1] if (proc.stdout or "").strip() else ""
    return candidate if candidate and Path(candidate).is_file() else None


@lru_cache(maxsize=1)
def system_python() -> str:
    """Return a Python executable that can create venvs. Raises RuntimeError if none."""

    if not getattr(sys, "frozen", False):
        return sys.executable

    from local_ai_hub.config import discover_python_exe

    found, _source = discover_python_exe(None)
    if found:
        return found
    raise RuntimeError(
        "需要 Python 3.11+，未找到可用解释器。请设置 LAH_PYTHON 或在设置中选择 Python 路径，或安装对应运行环境"
    )