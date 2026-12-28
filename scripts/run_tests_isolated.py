#!/usr/bin/env python3
"""Run pytest one file at a time with a per-file timeout.

Windows offscreen Qt suites occasionally wedge on a modal/event-loop edge case,
which can stall an entire CI job and hide the remaining results. Isolating each
test file keeps failures independent and makes a stuck GUI test fail fast with a
clear file name instead of consuming the whole job timeout.

Example::

    python scripts/run_tests_isolated.py --timeout 300 \
        tests/test_desktop.py tests/test_drama_desktop.py
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run pytest per test file with a per-file timeout")
    parser.add_argument("files", nargs="+", help="Test files (supports shell-style globs such as tests/test_v0*.py)")
    parser.add_argument("--timeout", type=float, default=300.0, help="Per-file timeout in seconds (default 300)")
    parser.add_argument(
        "--pytest-args",
        default="-q --tb=short",
        help="Extra arguments passed to pytest (default: '-q --tb=short')",
    )
    return parser.parse_args(argv)


def expand_files(patterns: list[str]) -> list[Path]:
    files: list[Path] = []
    for pattern in patterns:
        if any(char in pattern for char in "*?["):
            files.extend(sorted(Path().glob(pattern)))
        else:
            files.append(Path(pattern))
    return files


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("LAH_DISABLE_NETWORK", "1")
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    extra = [part for part in args.pytest_args.split() if part]

    failed: list[str] = []
    passed = 0
    for path in expand_files(args.files):
        if not path.is_file():
            print(f"[isolated] MISSING {path}", flush=True)
            failed.append(str(path))
            continue
        started = time.monotonic()
        command = [sys.executable, "-m", "pytest", *extra, str(path)]
        try:
            proc = subprocess.run(command, env=env, timeout=args.timeout, check=False)
        except subprocess.TimeoutExpired:
            elapsed = time.monotonic() - started
            print(f"[isolated] TIMEOUT {elapsed:.1f}s {path} (limit {args.timeout:.0f}s)", flush=True)
            failed.append(f"{path} (timeout)")
            continue
        elapsed = time.monotonic() - started
        if proc.returncode == 0:
            passed += 1
            print(f"[isolated] PASS {elapsed:.1f}s {path}", flush=True)
        else:
            print(f"[isolated] FAIL({proc.returncode}) {elapsed:.1f}s {path}", flush=True)
            failed.append(str(path))

    print(f"[isolated] summary: {passed} passed, {len(failed)} failed", flush=True)
    if failed:
        print("[isolated] failed files:", flush=True)
        for item in failed:
            print(f"  - {item}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
