#!/usr/bin/env python3
"""Hold the real Local AI Hub single-instance byte lock inside an isolated test run.

TEST-ONLY helper for tests/installer_safety. It never installs/uninstalls, never
touches the registry or user profile, and refuses to run unless the target data
directory is inside a fresh run directory carrying the runner's marker file.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import time
from pathlib import Path


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", required=True)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--ready", required=True)
    parser.add_argument("--stop", required=True)
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args()

    sys.dont_write_bytecode = True
    repo_root = Path(__file__).resolve().parents[2]
    src_root = repo_root / "src"
    if str(src_root) not in sys.path:
        sys.path.insert(0, str(src_root))

    run_root = Path(args.run_root).resolve(strict=False)
    data_dir = Path(args.data_dir).resolve(strict=False)
    ready_file = Path(args.ready).resolve(strict=False)
    stop_file = Path(args.stop).resolve(strict=False)

    marker = run_root / ".lah-isolated-run"
    if not run_root.is_dir() or not marker.is_file():
        print("refusing: run root is not this test's isolated run directory", file=sys.stderr)
        return 3
    if not _inside(data_dir, run_root) or data_dir == run_root:
        print("refusing: data dir is not inside the isolated run root", file=sys.stderr)
        return 4
    if not (_inside(ready_file, run_root) and _inside(stop_file, run_root)):
        print("refusing: ready/stop files are not inside the isolated run root", file=sys.stderr)
        return 5

    data_dir.mkdir(parents=True, exist_ok=True)
    from local_ai_hub.instance import SingleInstanceLock

    lock = SingleInstanceLock(data_dir)
    if not lock.acquire() or not lock.held:
        print("failed to acquire isolated fixture lock", file=sys.stderr)
        with contextlib.suppress(OSError):
            ready_file.write_text(f"error pid={os.getpid()}\n", encoding="utf-8")
        return 2

    try:
        ready_file.write_text(f"ready pid={os.getpid()}\n", encoding="utf-8")
        deadline = time.monotonic() + max(1.0, args.timeout)
        while time.monotonic() < deadline:
            if stop_file.exists():
                break
            time.sleep(0.05)
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
