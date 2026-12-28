"""Offline tests for the background ProcessManager (reaping + log rotation)."""

from __future__ import annotations

import sys
from pathlib import Path

from local_ai_hub.lifecycle.deploy.process_manager import (
    DEFAULT_MAX_LOG_BYTES,
    ProcessManager,
)


def test_stop_all_reaps_only_owned_processes() -> None:
    pm = ProcessManager()
    pid = pm.start_background(
        "bg",
        [sys.executable, "-c", "import time; time.sleep(30)"],
    )
    stopped = pm.stop_all(timeout=5.0)
    assert pid in stopped
    assert pm.is_running("bg") is False


def test_runtime_log_rotates_when_exceeding_limit(tmp_path: Path) -> None:
    pm = ProcessManager()
    log = tmp_path / "runtime.log"
    log.write_bytes(b"x" * (DEFAULT_MAX_LOG_BYTES + 1024))

    pid = pm.start_background(
        "rot",
        [sys.executable, "-c", "print('hi')"],
        log_path=log,
    )
    try:
        backup = Path(f"{log}.1")
        assert backup.is_file()
        assert log.stat().st_size < DEFAULT_MAX_LOG_BYTES
    finally:
        pm.stop_all(timeout=5.0)
    assert pid
