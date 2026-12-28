"""Tests for file logging, startup banner and log tailing (``observability``).

Handlers are detached in a fixture teardown so no handler leaks between
pytest sessions; all files live under ``tmp_path``.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from local_ai_hub.config import APP_NAME, APP_VERSION
from local_ai_hub.observability import (
    LOGGER_NAME,
    collect_log_tails,
    detach_file_logging,
    log_startup,
    setup_file_logging,
    tail_log_file,
)


@pytest.fixture
def clean_logging() -> None:
    yield
    detach_file_logging()


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def test_setup_writes_record_and_masks_secret(tmp_path: Path, clean_logging: None) -> None:
    log_path = setup_file_logging(tmp_path / "logs")
    assert log_path is not None
    logger = logging.getLogger(LOGGER_NAME)
    logger.info("query token=abc123 api_key=secret-xyz key=zzz")

    text = _read(log_path)
    assert "query" in text
    assert "token=***" in text
    assert "api_key=***" in text
    assert "abc123" not in text
    assert "secret-xyz" not in text
    assert "zzz" not in text


def test_setup_is_idempotent(tmp_path: Path, clean_logging: None) -> None:
    first = setup_file_logging(tmp_path / "logs")
    second = setup_file_logging(tmp_path / "logs")
    assert first == second

    logger = logging.getLogger(LOGGER_NAME)
    same = [h for h in logger.handlers if getattr(h, "baseFilename", None) == str(first)]
    assert len(same) == 1


def test_rotation_creates_backups(tmp_path: Path, clean_logging: None) -> None:
    log_path = setup_file_logging(tmp_path / "logs", max_bytes=160, backup_count=2)
    assert log_path is not None
    logger = logging.getLogger(LOGGER_NAME)
    for index in range(30):
        logger.info("line-%02d %s", index, "x" * 180)
    for handler in logger.handlers:
        handler.flush()

    backups = sorted(p.name for p in log_path.parent.glob("app.log.*"))
    assert backups, "rotation should produce at least one backup"
    assert len(backups) <= 2


def test_unwritable_dir_returns_none_without_raising(tmp_path: Path, clean_logging: None) -> None:
    blocker = tmp_path / "afile"
    blocker.write_text("x", encoding="utf-8")
    result = setup_file_logging(blocker / "logs")
    assert result is None


def test_banner_contains_version_and_dir_without_secret(tmp_path: Path) -> None:
    from local_ai_hub.observability import startup_banner

    banner = startup_banner(
        tmp_path,
        argv=["--api-key", "hunter2", "--data-dir", str(tmp_path), "token=deadbeef"],
        smoke=True,
        mode="gui",
    )
    assert APP_VERSION in banner
    assert str(tmp_path) in banner
    assert "Smoke test: yes" in banner
    assert "hunter2" not in banner
    assert "deadbeef" not in banner


def test_log_startup_writes_banner(tmp_path: Path, clean_logging: None) -> None:
    log_path = setup_file_logging(tmp_path / "logs")
    assert log_path is not None
    log_startup(tmp_path, argv=["--data-dir", str(tmp_path)], mode="gui")
    text = _read(log_path)
    assert APP_NAME in text
    assert APP_VERSION in text
    assert str(tmp_path) in text


def test_tail_missing_file(tmp_path: Path) -> None:
    result = tail_log_file(tmp_path / "nope.log")
    assert result["exists"] is False
    assert result["lines"] == []
    assert result["truncated"] is False


def test_tail_truncates_oversize_file(tmp_path: Path) -> None:
    target = tmp_path / "big.log"
    target.write_text("\n".join(f"line {i} " + "y" * 200 for i in range(40)), encoding="utf-8")
    result = tail_log_file(target, max_lines=10, max_bytes=1024)
    assert result["exists"] is True
    assert result["truncated"] is True
    assert len(result["lines"]) <= 10


def test_tail_caps_overlong_lines(tmp_path: Path) -> None:
    target = tmp_path / "long.log"
    target.write_text("z" * 10000, encoding="utf-8")
    result = tail_log_file(target, max_lines=5)
    assert len(result["lines"]) == 1
    assert len(result["lines"][0]) <= 4097  # cap + ellipsis


def test_collect_log_tails_mixed_presence(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "app.log").write_text("app line 1\napp line 2\n", encoding="utf-8")
    (logs / "desktop-crash.log").write_text("crash entry\n", encoding="utf-8")

    collected = collect_log_tails(logs)
    assert collected["app.log"]["exists"] is True
    assert collected["app.log"]["lines"] == ["app line 1", "app line 2"]
    assert collected["desktop-crash.log"]["exists"] is True
    assert collected["launcher-error.txt"]["exists"] is False


def test_level_follows_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, clean_logging: None) -> None:
    monkeypatch.setenv("LAH_LOG_LEVEL", "WARNING")
    setup_file_logging(tmp_path / "logs")
    assert logging.getLogger(LOGGER_NAME).level == logging.WARNING


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__]))
