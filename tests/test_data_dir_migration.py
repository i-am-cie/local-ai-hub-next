"""Legacy data-directory migration: frozen EXE picks up old settings / SQLite.

Every path lives under ``tmp_path``; the real HOME / LOCALAPPDATA / USERPROFILE
are monkeypatched so no user directory is touched.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from local_ai_hub.config import (
    AppPaths,
    DataDirError,
    ensure_data_dir,
    migrate_legacy_data,
    resolve_data_dir,
)


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata" / "Local"))
    monkeypatch.delenv("LAH_DATA_DIR", raising=False)
    return home


def _make_valid_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE models (uid TEXT PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO models VALUES ('m1', '测试模型')")
    conn.commit()
    conn.close()


def test_migrates_core_and_lifecycle_state_files(isolated_home: Path, tmp_path: Path) -> None:
    legacy = isolated_home / ".local-ai-hub"
    (legacy / "lifecycle").mkdir(parents=True)
    (legacy / "settings.json").write_text(json.dumps({"mode": "complex"}), encoding="utf-8")
    (legacy / "local_overrides.json").write_text(json.dumps({"model_roots": ["E:/models"]}), encoding="utf-8")
    _make_valid_db(legacy / "local_ai_hub.db")
    _make_valid_db(legacy / "lifecycle" / "local_ai_hub.db")

    data_dir = tmp_path / "appdata" / "LocalAIHub" / "data"
    report = migrate_legacy_data(data_dir, frozen=True, legacy_roots=[legacy], include_builtin_roots=False)

    assert report.migrated is True
    assert (data_dir / "settings.json").is_file()
    assert (data_dir / "local_overrides.json").is_file()
    assert (data_dir / "local_ai_hub.db").is_file()
    assert (data_dir / "lifecycle" / "local_ai_hub.db").is_file()
    # Source files are never deleted.
    assert (legacy / "settings.json").is_file()
    assert (legacy / "lifecycle" / "local_ai_hub.db").is_file()

    # The copied lifecycle database still opens and keeps its row.
    conn = sqlite3.connect(str(data_dir / "lifecycle" / "local_ai_hub.db"))
    row = conn.execute("SELECT name FROM models WHERE uid='m1'").fetchone()
    conn.close()
    assert row is not None and row[0] == "测试模型"


def test_migration_is_idempotent_and_does_not_overwrite(isolated_home: Path, tmp_path: Path) -> None:
    legacy = isolated_home / ".local-ai-hub"
    legacy.mkdir()
    (legacy / "settings.json").write_text('{"mode": "complex"}', encoding="utf-8")
    _make_valid_db(legacy / "local_ai_hub.db")

    data_dir = tmp_path / "appdata" / "LocalAIHub" / "data"
    # Pre-existing destination wins: the legacy settings must not overwrite it.
    data_dir.mkdir(parents=True)
    (data_dir / "settings.json").write_text('{"mode": "simple"}', encoding="utf-8")

    first = migrate_legacy_data(data_dir, frozen=True, legacy_roots=[legacy], include_builtin_roots=False)
    assert "settings.json" in [Path(p).name for p in first.skipped_existing]
    assert (data_dir / "settings.json").read_text(encoding="utf-8") == '{"mode": "simple"}'

    second = migrate_legacy_data(data_dir, frozen=True, legacy_roots=[legacy], include_builtin_roots=False)
    # Marker present: second pass rescans nothing.
    assert second.sources == []
    assert second.copied == []
    assert (data_dir / "settings.json").read_text(encoding="utf-8") == '{"mode": "simple"}'


def test_corrupt_json_and_db_are_skipped_and_recorded(isolated_home: Path, tmp_path: Path) -> None:
    legacy = isolated_home / ".local-ai-hub"
    legacy.mkdir()
    (legacy / "settings.json").write_text("{not valid json", encoding="utf-8")
    (legacy / "local_ai_hub.db").write_bytes(b"this is not a sqlite database")

    data_dir = tmp_path / "appdata" / "LocalAIHub" / "data"
    report = migrate_legacy_data(data_dir, frozen=True, legacy_roots=[legacy], include_builtin_roots=False)

    assert not (data_dir / "settings.json").exists()
    assert not (data_dir / "local_ai_hub.db").exists()
    assert len(report.skipped_corrupt) == 2
    # Source corrupt files remain untouched.
    assert (legacy / "settings.json").is_file()


def test_source_mode_never_migrates_old_history(isolated_home: Path, tmp_path: Path) -> None:
    legacy = isolated_home / ".local-ai-hub"
    legacy.mkdir()
    (legacy / "settings.json").write_text('{"mode": "complex"}', encoding="utf-8")

    data_dir = tmp_path / "appdata" / "LocalAIHub" / "data"
    report = migrate_legacy_data(data_dir, frozen=False, legacy_roots=[legacy], include_builtin_roots=False)

    assert report.migrated is False
    assert not (data_dir / "settings.json").exists()


def test_resolve_data_dir_prefers_explicit_and_env(
    isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    explicit = tmp_path / "explicit"
    assert resolve_data_dir(explicit) == explicit.resolve(strict=False)

    monkeypatch.setenv("LAH_DATA_DIR", str(tmp_path / "env-dir"))
    assert resolve_data_dir() == (tmp_path / "env-dir").resolve(strict=False)

    monkeypatch.delenv("LAH_DATA_DIR", raising=False)
    frozen_home = resolve_data_dir()
    # Source-mode default still lives under the isolated home.
    assert frozen_home == (isolated_home / ".local-ai-hub").resolve(strict=False)


def test_app_paths_resolve_creates_data_dir_with_chinese_and_space(tmp_path: Path) -> None:
    data_dir = tmp_path / "中文 空格 目录"
    paths = AppPaths.resolve(data_dir=data_dir)
    assert paths.data_dir.is_dir()
    assert paths.settings_file.parent == paths.data_dir


def test_ensure_data_dir_raises_readable_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "locked"

    def _denied(*_args: object, **_kwargs: object) -> None:
        raise OSError("访问被拒绝")

    monkeypatch.setattr(Path, "mkdir", _denied)
    with pytest.raises(DataDirError) as exc_info:
        ensure_data_dir(target)
    assert "无法创建数据目录" in str(exc_info.value)
    assert "访问被拒绝" in str(exc_info.value)
