"""Frozen EXE compatibility: shared data dir, bundle-relative read-only assets, packaging spec.

No real machine directory is touched; HOME / LOCALAPPDATA are redirected under
``tmp_path`` and ``sys.frozen`` is mocked.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from local_ai_hub import config
from local_ai_hub.lifecycle import config as lifecycle_config

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "LocalAIHub.spec"


def _datas_entries() -> list[tuple[Path, str]]:
    text = SPEC.read_text(encoding="utf-8")
    entries: list[tuple[Path, str]] = []
    # Match both ``PKG / "a" / "b"`` and ``str(PKG / "a" / "b")`` datas tuples.
    pattern = re.compile(r'(?:str\()?(PKG|ROOT)\s*/\s*"([^"]+)"(?:\s*/\s*"([^"]+)")*\)?,\s*"([^"]+)"')
    for match in pattern.finditer(text):
        base, seg1, seg2, dest = match.group(1), match.group(2), match.group(3), match.group(4)
        rel = seg1 if not seg2 else f"{seg1}/{seg2}"
        base_dir = ROOT / "src" / "local_ai_hub" if base == "PKG" else ROOT
        entries.append((base_dir / rel, dest))
    return entries


def test_frozen_root_and_lifecycle_resolve_to_same_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata" / "Local"))
    monkeypatch.delenv("LAH_DATA_DIR", raising=False)
    monkeypatch.setattr(config.sys, "frozen", True, raising=False)
    monkeypatch.setattr(lifecycle_config, "IS_FROZEN", True)
    # 本机若装过安装版，HKCU\Software\LocalAIHub\DataDir 有真实值；测试不读真实注册表。
    monkeypatch.setattr(config, "installer_data_dir", lambda *args, **kwargs: None)

    root_dir = config.resolve_data_dir()
    lifecycle_dir = lifecycle_config.resolve_data_dir()

    expected = (tmp_path / "appdata" / "Local" / "LocalAIHub" / "data").resolve(strict=False)
    assert root_dir == expected
    assert lifecycle_dir == expected


def test_lah_data_dir_overrides_both_configs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    override = tmp_path / "override-data"
    monkeypatch.setenv("LAH_DATA_DIR", str(override))

    assert config.resolve_data_dir() == override.resolve(strict=False)
    assert lifecycle_config.resolve_data_dir() == override.resolve(strict=False)


def test_nonexistent_data_dir_resolves_without_error(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "deep" / "data"
    resolved = config.resolve_data_dir(target)
    assert resolved == target.resolve(strict=False)
    config.ensure_data_dir(resolved)
    assert resolved.is_dir()


def test_spec_bundles_all_required_readonly_assets() -> None:
    entries = _datas_entries()
    destinations = {dest for _source, dest in entries}

    required = {
        "local_ai_hub/data",
        "local_ai_hub/assets",
        "local_ai_hub/lifecycle/data",
        "local_ai_hub/static",
        "skills",
        "design-system",
    }
    assert required <= destinations, f"missing datas destinations: {required - destinations}"

    for source, _dest in entries:
        assert source.exists(), f"bundled data source missing: {source}"


def test_frozen_sys_executable_is_never_treated_as_python(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(config.sys, "frozen", True, raising=False)
    fake_exe = tmp_path / "LocalAIHub.exe"
    fake_exe.write_bytes(b"MZ")
    monkeypatch.setattr(config.sys, "executable", str(fake_exe))
    monkeypatch.delenv("LAH_PYTHON", raising=False)
    # Offline: no system Python probing in this assertion.
    monkeypatch.setattr(config, "_discover_system_python", lambda: None)

    discovered, _source = config.discover_python_exe(overrides={"python_exe": str(fake_exe)})
    # The packaged EXE itself must never be reported as a Python interpreter.
    assert discovered is None
