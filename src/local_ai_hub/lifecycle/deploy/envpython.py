"""Discover a real Python interpreter usable for creating virtual environments.

When running from the packaged PyInstaller EXE, ``sys.executable`` points at
``LocalAIHub.exe`` itself and cannot execute ``-m venv``. This module enumerates
candidate interpreters (``LAH_PYTHON`` / settings override, the ``py`` launcher
registry via ``py -0p``, PATH, and common install directories including
Anaconda/Miniconda), probes each one's version, and selects a candidate that
satisfies a model's Python version range / supported minor versions.

The packaged executable is never treated as a Python interpreter.
"""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from local_ai_hub.winproc import hidden_subprocess_kwargs

_VERSION_RE = re.compile(r"(\d+)\.(\d+)")


@dataclass(frozen=True)
class PythonCandidate:
    exe: str
    version: tuple[int, int]
    source: str

    @property
    def label(self) -> str:
        return f"Python {self.version[0]}.{self.version[1]}"


# --------------------------------------------------------------------- probes
def _probe_executable(cmd: list[str], timeout: float = 10.0) -> str | None:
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
    if not candidate or not Path(candidate).is_file():
        return None
    return candidate


def _version(exe: str) -> tuple[int, int] | None:
    """Return ``(major, minor)`` for ``exe``; None when it cannot run."""

    try:
        proc = subprocess.run(
            [exe, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            **hidden_subprocess_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    text = (proc.stdout or "").strip()
    if not text:
        return None
    match = _VERSION_RE.search(text.splitlines()[-1])
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def _is_frozen_self(path: str) -> bool:
    """True when ``path`` resolves to the packaged LocalAIHub executable."""

    if not getattr(sys, "frozen", False):
        return False
    try:
        from local_ai_hub.config import _is_frozen_self as _helper
    except ImportError:
        return Path(path).resolve() == Path(sys.executable).resolve()
    return _helper(path)


# ------------------------------------------------------------- enumeration
def _parse_pep397_listing(stdout: str) -> list[tuple[str, tuple[int, int]]]:
    """Parse ``py -0p`` output into ``(executable, version)`` pairs."""

    pairs: list[tuple[str, tuple[int, int]]] = []
    seen: set[str] = set()
    for raw_line in (stdout or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        tokens = line.split()
        if not tokens:
            continue
        target = tokens[-1].strip('"')
        if not target or not Path(target).is_file():
            continue
        head = " ".join(tokens[:-1])
        match = _VERSION_RE.search(head)
        if not match:
            continue
        version = (int(match.group(1)), int(match.group(2)))
        key = os.path.normcase(os.path.abspath(target))
        if key in seen:
            continue
        seen.add(key)
        pairs.append((target, version))
    return pairs


def _configured_python_exe(overrides: dict[str, Any] | None) -> str:
    """Read the explicit override, top-level ``python_exe`` or ``runtime.python_exe``."""

    try:
        from local_ai_hub.config import configured_python_exe

        return configured_python_exe(overrides)
    except ImportError:
        top = (overrides or {}).get("python_exe")
        if isinstance(top, str) and top.strip():
            return top.strip().strip('"')
        runtime = (overrides or {}).get("runtime")
        if isinstance(runtime, dict):
            nested = runtime.get("python_exe")
            if isinstance(nested, str) and nested.strip():
                return nested.strip().strip('"')
        return ""


def _configured_command(overrides: dict[str, Any] | None) -> list[str]:
    """``LAH_PYTHON`` env var or settings override, if it resolves to a file."""

    env_value = os.environ.get("LAH_PYTHON")
    override_value = _configured_python_exe(overrides)
    for raw in (env_value, override_value):
        if isinstance(raw, str) and raw.strip():
            text = raw.strip().strip('"')
            resolved = text if Path(text).is_file() else shutil.which(text)
            if resolved:
                return [resolved]
    return []


def _launcher_commands() -> list[list[str]]:
    """``py -0p`` registry entries plus the launcher's default ``py -3``."""

    launcher = shutil.which("py")
    if not launcher:
        return []
    try:
        proc = subprocess.run(
            [launcher, "-0p"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            **hidden_subprocess_kwargs(),
        )
        stdout = proc.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        stdout = ""
    commands: list[list[str]] = []
    for _target, version in _parse_pep397_listing(stdout):
        commands.append([launcher, f"-{version[0]}.{version[1]}"])
    commands.append([launcher, "-3"])
    return commands


def _path_commands() -> list[list[str]]:
    """Plain ``python`` / ``python3`` found on PATH."""

    commands: list[list[str]] = []
    for name in ("python", "python3"):
        exe = shutil.which(name)
        if exe:
            commands.append([exe])
    return commands


def _common_dir_candidates() -> list[str]:
    """Installed layouts: per-user Python, Anaconda/Miniconda, Program Files."""

    patterns: list[str] = []
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    user_home = os.environ.get("USERPROFILE", "")
    program_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
    program_data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
    if local_appdata:
        patterns.append(str(Path(local_appdata) / "Programs" / "Python" / "Python3*" / "python.exe"))
    if user_home:
        for conda in ("anaconda3", "miniconda3", "miniforge3", "Anaconda3", "Miniconda3"):
            patterns.append(str(Path(user_home) / conda / "python.exe"))
    for base in (program_files, program_data):
        if not base:
            continue
        patterns.append(str(Path(base) / "Python3*" / "python.exe"))
        patterns.append(str(Path(base) / "Anaconda3" / "python.exe"))
        patterns.append(str(Path(base) / "Miniconda3" / "python.exe"))

    found: list[str] = []
    seen: set[str] = set()
    for pattern in patterns:
        try:
            matches = sorted(glob.glob(pattern), reverse=True)
        except OSError:
            matches = []
        for match in matches:
            key = os.path.normcase(os.path.abspath(match))
            if key in seen:
                continue
            seen.add(key)
            found.append(match)
    return found


def runtime_candidate() -> PythonCandidate | None:
    """The running interpreter as a candidate, only in source (non-frozen) mode."""

    if getattr(sys, "frozen", False):
        return None
    version = _version(sys.executable)
    if version is None:
        return None
    return PythonCandidate(exe=sys.executable, version=version, source="runtime")


# Manual cache keyed by the configured override (a dict is not hashable for
# ``lru_cache``); cleared via :func:`clear_python_cache` after installing Python.
_DISCOVERY_CACHE: dict[tuple[str, str], tuple[PythonCandidate, ...]] = {}


def _discovery_key(overrides: dict[str, Any] | None) -> tuple[str, str]:
    return (os.environ.get("LAH_PYTHON") or "", _configured_python_exe(overrides))


def discover_python_candidates(overrides: dict[str, Any] | None = None) -> tuple[PythonCandidate, ...]:
    """Return all runnable Python interpreters found, newest minor version first."""

    key = _discovery_key(overrides)
    if key in _DISCOVERY_CACHE:
        return _DISCOVERY_CACHE[key]

    configured = _configured_command(overrides)
    launcher_cmds = _launcher_commands()
    path_cmds = _path_commands()
    commands: list[list[str]] = []
    if configured:
        commands.append(configured)
    commands.extend(launcher_cmds)
    commands.extend(path_cmds)
    launcher_end = int(bool(configured)) + len(launcher_cmds)

    found: dict[str, PythonCandidate] = {}
    runtime = runtime_candidate()
    if runtime is not None:
        found[os.path.normcase(os.path.abspath(runtime.exe))] = runtime
    for index, cmd in enumerate(commands):
        exe = _probe_executable(cmd)
        if not exe or _is_frozen_self(exe):
            continue
        version = _version(exe)
        if version is None:
            continue
        cache_key = os.path.normcase(os.path.abspath(exe))
        if cache_key not in found:
            source = "configured" if index == 0 else ("launcher" if index < launcher_end else "path")
            found[cache_key] = PythonCandidate(exe=exe, version=version, source=source)

    for exe in _common_dir_candidates():
        if _is_frozen_self(exe):
            continue
        version = _version(exe)
        if version is None:
            continue
        cache_key = os.path.normcase(os.path.abspath(exe))
        if cache_key not in found:
            found[cache_key] = PythonCandidate(exe=exe, version=version, source="common-dir")

    candidates = list(found.values())
    candidates.sort(key=lambda c: c.version, reverse=True)
    result = tuple(candidates)
    _DISCOVERY_CACHE[key] = result
    return result


# ------------------------------------------------------------ constraints
def parse_version_token(value: Any) -> tuple[int, int] | None:
    """Parse ``"3.10"`` / ``"3.10.12"`` / ``(3, 10)`` into ``(major, minor)``."""

    if value is None:
        return None
    if isinstance(value, tuple) and len(value) == 2:
        return int(value[0]), int(value[1])
    match = _VERSION_RE.search(str(value))
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def _version_in_range(
    version: tuple[int, int],
    min_version: tuple[int, int] | None,
    max_version: tuple[int, int] | None,
) -> bool:
    below = min_version is not None and version < min_version
    above = max_version is not None and version > max_version
    return not below and not above


def _required_label(
    min_version: tuple[int, int] | None,
    max_version: tuple[int, int] | None,
    supported_pythons: list[tuple[int, int] | str] | None,
) -> str:
    if supported_pythons:
        labels = []
        for token in supported_pythons:
            parsed = parse_version_token(token)
            labels.append(f"{parsed[0]}.{parsed[1]}" if parsed else str(token))
        return "Python " + " / ".join(labels)
    parts: list[str] = []
    if min_version:
        parts.append(f"≥ {min_version[0]}.{min_version[1]}")
    if max_version:
        parts.append(f"≤ {max_version[0]}.{max_version[1]}")
    return "Python " + " ".join(parts) if parts else "Python 3.11+"


def _format_detected(candidates: tuple[PythonCandidate, ...]) -> str:
    if not candidates:
        return "（未检测到任何解释器）"
    return "；".join(f"{c.label}（{c.exe}）" for c in candidates)


def _compatibility_error(
    candidates: tuple[PythonCandidate, ...],
    min_version: tuple[int, int] | None,
    max_version: tuple[int, int] | None,
    supported_pythons: list[tuple[int, int] | str] | None,
) -> str:
    required = _required_label(min_version, max_version, supported_pythons)
    guidance = (
        "请安装符合版本要求的 Python，或设置环境变量 LAH_PYTHON 指向已安装的 python.exe，"
        "也可在应用设置中选择 Python 路径；LocalAIHub.exe 本身不能作为 Python 运行环境"
    )
    if not candidates:
        return f"未找到可用的 Python 解释器。本模型要求 {required}。{guidance}。"
    return (
        f"检测到 Python 解释器：{_format_detected(candidates)}；"
        f"但当前没有满足本模型要求（{required}）的版本。{guidance}。"
    )


def find_compatible_python(
    overrides: dict[str, Any] | None = None,
    *,
    min_version: tuple[int, int] | None = None,
    max_version: tuple[int, int] | None = None,
    supported_pythons: list[tuple[int, int] | str] | None = None,
) -> PythonCandidate:
    """Return the newest interpreter that satisfies the model's constraints.

    Raises RuntimeError (Chinese, actionable message) when none exists.
    """

    candidates = discover_python_candidates(overrides)
    supported: set[tuple[int, int]] = set()
    for token in supported_pythons or []:
        parsed = parse_version_token(token)
        if parsed is not None:
            supported.add(parsed)
    for candidate in candidates:
        if not _version_in_range(candidate.version, min_version, max_version):
            continue
        if supported and candidate.version not in supported:
            continue
        return candidate
    raise RuntimeError(_compatibility_error(candidates, min_version, max_version, supported_pythons))


def system_python(
    min_version: tuple[int, int] | None = None,
    max_version: tuple[int, int] | None = None,
    supported_pythons: list[tuple[int, int] | str] | None = None,
) -> str:
    """Return a real Python interpreter that can create venvs.

    Raises RuntimeError with a Chinese, actionable message when no compatible
    interpreter exists. The packaged LocalAIHub.exe is never returned.
    """

    if not getattr(sys, "frozen", False):
        return sys.executable
    candidate = find_compatible_python(
        None,
        min_version=min_version,
        max_version=max_version,
        supported_pythons=supported_pythons,
    )
    return candidate.exe


def clear_python_cache() -> None:
    """Drop the cached interpreter discovery (call after installing a Python)."""

    _DISCOVERY_CACHE.clear()
