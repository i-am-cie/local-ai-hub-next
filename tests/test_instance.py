"""Tests for the desktop single-instance lock (``local_ai_hub.instance``).

All state lives under ``tmp_path``; cross-process contention is exercised with
a short-lived subprocess so the test works on both Windows and POSIX.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from local_ai_hub.instance import LOCK_FILE_NAME, META_FILE_NAME, SingleInstanceLock, acquire_single_instance

REPO_SRC = Path(__file__).resolve().parents[1] / "src"

CHILD_SCRIPT = """
import sys, time
from pathlib import Path
from local_ai_hub.instance import acquire_single_instance
lock = acquire_single_instance(Path(sys.argv[1]))
assert lock is not None and lock.held, "child could not acquire the lock"
Path(sys.argv[2]).write_text("ready", encoding="utf-8")
time.sleep(1.6)
lock.release()
"""


def test_acquire_release_and_reacquire(tmp_path: Path) -> None:
    first = acquire_single_instance(tmp_path)
    assert first is not None
    assert first.held is True
    assert first.degraded is False
    assert first.owner_info()["pid"] == os.getpid()

    first.release()

    second = SingleInstanceLock(tmp_path)
    assert second.acquire() is True
    second.release()


def test_second_live_instance_is_blocked(tmp_path: Path) -> None:
    marker = tmp_path / "ready.txt"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_SRC)
    proc = subprocess.Popen(
        [sys.executable, "-c", CHILD_SCRIPT, str(tmp_path), str(marker)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10.0
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert marker.exists(), f"child did not start: {proc.stderr}"

        contender = acquire_single_instance(tmp_path)
        assert contender is None, "second live instance must be blocked"
    finally:
        proc.wait(timeout=10.0)
    assert proc.returncode == 0, proc.stderr


def test_stale_lock_file_with_dead_pid_does_not_block(tmp_path: Path) -> None:
    # A leftover sidecar naming a dead pid must not block a fresh launch; the
    # OS lock is released once the crashed holder's handle is gone.
    (tmp_path / META_FILE_NAME).write_text(
        json.dumps({"pid": 999999, "started_at": "2000-01-01T00:00:00+00:00"}),
        encoding="utf-8",
    )
    (tmp_path / LOCK_FILE_NAME).write_bytes(b"")

    lock = SingleInstanceLock(tmp_path)
    assert lock.acquire() is True
    lock.release()


def test_different_data_dirs_do_not_block_each_other(tmp_path: Path) -> None:
    left = acquire_single_instance(tmp_path / "a")
    right = acquire_single_instance(tmp_path / "b")
    try:
        assert left is not None and left.held
        assert right is not None and right.held
    finally:
        left.release()
        right.release()


def test_corrupt_metadata_is_tolerated(tmp_path: Path) -> None:
    (tmp_path / META_FILE_NAME).write_text("{not json", encoding="utf-8")
    probe = SingleInstanceLock(tmp_path)
    assert probe.owner_info() is None  # corrupt sidecar reads as no owner
    lock = SingleInstanceLock(tmp_path)
    assert lock.acquire() is True
    assert lock.owner_info() is not None
    lock.release()


def test_io_failure_degrades_instead_of_blocking(tmp_path: Path) -> None:
    # A regular file cannot be turned into a directory, so mkdir fails.
    blocker = tmp_path / "afile"
    blocker.write_text("x", encoding="utf-8")
    lock = SingleInstanceLock(blocker / "sub")
    assert lock.acquire() is False
    assert lock.degraded is True

    guard = acquire_single_instance(blocker / "sub")
    assert guard is not None
    assert guard.degraded is True


def test_context_manager_releases_on_exit(tmp_path: Path) -> None:
    with SingleInstanceLock(tmp_path) as lock:
        assert lock.held is True
        contender = SingleInstanceLock(tmp_path)
        assert contender.acquire() is False
    after = SingleInstanceLock(tmp_path)
    assert after.acquire() is True
    after.release()


def test_sidecar_metadata_fields(tmp_path: Path) -> None:
    lock = acquire_single_instance(tmp_path)
    try:
        info = lock.owner_info()
        assert info is not None
        assert info["pid"] == os.getpid()
        assert info["platform"] == sys.platform
        assert "started_at" in info
    finally:
        lock.release()


def test_contender_does_not_delete_owner_metadata(tmp_path: Path) -> None:
    """A rejected second instance must not wipe the live owner's sidecar.

    Regression: acquire_single_instance() used to call release() after a
    failed acquire, deleting instance.json. wake_existing_instance() then had
    no owner pid and matched any window titled "Local AI Hub ..." (a Doubao
    conversation window), bringing that unrelated app to the foreground.
    """

    owner = acquire_single_instance(tmp_path)
    assert owner is not None and owner.held
    try:
        contender = acquire_single_instance(tmp_path)
        assert contender is None
        assert (tmp_path / META_FILE_NAME).is_file(), "owner metadata must survive a rejected contender"
        assert SingleInstanceLock(tmp_path).owner_info() == owner.owner_info()
    finally:
        owner.release()
    assert not (tmp_path / META_FILE_NAME).exists()


def test_wake_selection_never_matches_foreign_title_prefix() -> None:
    from local_ai_hub.instance import _select_instance_windows

    candidates = [
        (101, 500, "Local AI Hub 0.8.0 普通使用者问题审查 - 豆包"),
        (202, 600, "Local AI Hub v0.20.2 - Local AI Hub"),
    ]
    selected, skipped = _select_instance_windows(
        candidates,
        target_pid=None,
        image_name_fn=lambda pid: "Doubao.exe" if pid == 500 else "LocalAIHub.exe",
    )
    assert selected == [(202, 600, "Local AI Hub v0.20.2 - Local AI Hub")]
    assert skipped == [(101, 500, "Local AI Hub 0.8.0 普通使用者问题审查 - 豆包")]


def test_wake_selection_with_owner_pid_requires_exact_pid() -> None:
    from local_ai_hub.instance import _select_instance_windows

    candidates = [
        (101, 500, "Local AI Hub chat - 豆包"),
        (202, 600, "Local AI Hub v0.20.2 - Local AI Hub"),
    ]
    selected, skipped = _select_instance_windows(candidates, target_pid=600, image_name_fn=lambda _pid: "")
    assert selected == [(202, 600, "Local AI Hub v0.20.2 - Local AI Hub")]
    assert skipped == [(101, 500, "Local AI Hub chat - 豆包")]

    # A stale sidecar pid never falls back to title/process-image guessing.
    none_selected, all_skipped = _select_instance_windows(
        candidates,
        target_pid=999,
        image_name_fn=lambda _pid: "LocalAIHub.exe",
    )
    assert none_selected == []
    assert len(all_skipped) == 2


def test_guard_gui_pure_function() -> None:
    from local_ai_hub.desktop_app import _guard_gui

    assert _guard_gui(smoke=False, no_single_instance=False) is True
    assert _guard_gui(smoke=True, no_single_instance=False) is False
    assert _guard_gui(smoke=False, no_single_instance=True) is False
    assert _guard_gui(smoke=True, no_single_instance=True) is False


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__]))
