"""Unit tests for the system Python interpreter resolver (domain B).

No real interpreter selection touches the user machine: discovered executables
and version probes are stubbed; only the resolver's decision logic is checked.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from local_ai_hub.lifecycle.deploy import envpython
from local_ai_hub.lifecycle.deploy.envpython import PythonCandidate


@pytest.fixture(autouse=True)
def _clear_cache():
    envpython.clear_python_cache()
    yield
    envpython.clear_python_cache()


def _patch_discovery(
    monkeypatch: pytest.MonkeyPatch,
    versions: dict[str, tuple[int, int]],
    *,
    frozen_self: str | None = None,
) -> None:
    """Stub every command source; ``versions`` maps exe path -> version."""

    commands = [[exe] for exe in versions]
    monkeypatch.setattr(envpython, "_configured_command", lambda overrides: [])
    monkeypatch.setattr(envpython, "_launcher_commands", lambda: [])
    monkeypatch.setattr(envpython, "_path_commands", lambda: commands)
    monkeypatch.setattr(envpython, "_common_dir_candidates", lambda: [])
    monkeypatch.setattr(envpython, "_probe_executable", lambda cmd: cmd[-1] if cmd[-1] in versions else None)
    monkeypatch.setattr(envpython, "_version", lambda exe: versions.get(exe))
    monkeypatch.setattr(envpython, "_is_frozen_self", lambda exe: frozen_self == exe)


def _versions() -> dict[str, tuple[int, int]]:
    return {
        "C:/py39/python.exe": (3, 9),
        "C:/py310/python.exe": (3, 10),
        "C:/py311/python.exe": (3, 11),
        "C:/py312/python.exe": (3, 12),
        "C:/py313/python.exe": (3, 13),
        "C:/py314/python.exe": (3, 14),
    }


# ------------------------------------------------------------- discovery


def test_candidates_sorted_newest_first(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_discovery(monkeypatch, _versions())
    candidates = envpython.discover_python_candidates({"python_exe": None})
    assert [c.version for c in candidates] == [
        (3, 14),
        (3, 13),
        (3, 12),
        (3, 11),
        (3, 10),
        (3, 9),
    ]


def test_frozen_self_is_never_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    versions = _versions()
    _patch_discovery(monkeypatch, versions, frozen_self="C:/py313/python.exe")
    candidates = envpython.discover_python_candidates()
    assert all(c.exe != "C:/py313/python.exe" for c in candidates)
    assert len(candidates) == len(versions) - 1


def test_parse_pep397_listing_reads_launcher_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    # The parser keeps entries whose target exists on disk; stub the filesystem
    # check so the listing shape itself is what is under test.
    monkeypatch.setattr(envpython.Path, "is_file", lambda self: True)
    stdout = (
        "-V:3.14 *        C:\\Python314\\python.exe\n"
        "-V:Astral/CPython3.11.16 D:\\AItools\\pylibs\\uv-python\\cpython-3.11.16-windows-x86_64-none\\python.exe\n"
    )
    pairs = envpython._parse_pep397_listing(stdout)
    assert pairs == [
        ("C:\\Python314\\python.exe", (3, 14)),
        ("D:\\AItools\\pylibs\\uv-python\\cpython-3.11.16-windows-x86_64-none\\python.exe", (3, 11)),
    ]


# ------------------------------------------------------ constraint matching


def test_find_prefers_newest_within_range(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_discovery(monkeypatch, _versions())
    candidate = envpython.find_compatible_python(min_version=(3, 11), max_version=(3, 12))
    assert candidate.version == (3, 12)
    assert candidate.exe == "C:/py312/python.exe"


def test_find_respects_supported_pythons(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_discovery(monkeypatch, _versions())
    candidate = envpython.find_compatible_python(supported_pythons=["3.10"])
    assert candidate.version == (3, 10)


def test_find_rejects_too_old_and_too_new(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_discovery(monkeypatch, _versions())
    candidate = envpython.find_compatible_python(min_version=(3, 11), max_version=(3, 11))
    assert candidate.version == (3, 11)


def test_no_compatible_interpreter_raises_actionable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_discovery(monkeypatch, {"C:/py313/python.exe": (3, 13), "C:/py314/python.exe": (3, 14)})
    with pytest.raises(RuntimeError) as exc:
        envpython.find_compatible_python(min_version=(3, 10), max_version=(3, 10))
    message = str(exc.value)
    assert "3.10" in message
    assert "LAH_PYTHON" in message
    assert "LocalAIHub.exe" in message


def test_no_candidate_at_all_raises_actionable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_discovery(monkeypatch, {})
    with pytest.raises(RuntimeError, match="未找到可用的 Python 解释器"):
        envpython.find_compatible_python()


# ------------------------------------------------------------- system_python


def test_system_python_passes_through_when_not_frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert envpython.system_python() == sys.executable


def test_system_python_frozen_resolves_compatible(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    _patch_discovery(monkeypatch, _versions())
    assert envpython.system_python(max_version=(3, 11)) == "C:/py311/python.exe"


def test_system_python_frozen_without_compatible_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    _patch_discovery(monkeypatch, {"C:/py313/python.exe": (3, 13)})
    with pytest.raises(RuntimeError, match="3.10"):
        envpython.system_python(min_version=(3, 10), max_version=(3, 10))


def test_clear_python_cache_drops_discovery_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    envpython._DISCOVERY_CACHE[("env", "override")] = ()
    envpython.clear_python_cache()
    assert envpython._DISCOVERY_CACHE == {}


# -------------------------------------------------------------- probes


def test_version_probe_reports_current_interpreter() -> None:
    version = envpython._version(sys.executable)
    assert version is not None
    assert version >= (3, 11)


def test_version_probe_returns_none_for_unrunnable_exe(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    def fake_run(*args, **kwargs):
        raise OSError("no such executable")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert envpython._version("C:\\missing\\python.exe") is None


def test_parse_version_token_accepts_string_tuple_and_py310() -> None:
    assert envpython.parse_version_token("3.10.12") == (3, 10)
    assert envpython.parse_version_token((3, 11)) == (3, 11)
    assert envpython.parse_version_token("banana") is None
    assert envpython.parse_version_token(None) is None


def test_python_candidate_label() -> None:
    candidate = PythonCandidate(exe="C:/py312/python.exe", version=(3, 12), source="path")
    assert candidate.label == "Python 3.12"
    assert Path(candidate.exe).name == "python.exe"
