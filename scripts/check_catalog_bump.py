#!/usr/bin/env python3
"""Fail when catalog data changed without incrementing ``version``.

CI runs this on pull requests against ``base_ref`` (normally ``origin/main``).
If ``src/local_ai_hub/data/model_catalog.json`` differs from the base branch,
its integer ``version`` must be strictly greater; otherwise clients that
already synced the old payload would report ``up_to_date`` forever.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

CATALOG_RELATIVE = "src/local_ai_hub/data/model_catalog.json"
REPO_ROOT = Path(__file__).resolve().parent.parent


def needs_bump(base: dict[str, Any], current: dict[str, Any]) -> bool:
    """Return True when content changed but version did not increase."""

    if base == current:
        return False
    base_version = base.get("version")
    current_version = current.get("version")
    if not isinstance(base_version, int) or isinstance(base_version, bool):
        return True
    if not isinstance(current_version, int) or isinstance(current_version, bool):
        return True
    return current_version <= base_version


def _hidden_kwargs() -> dict[str, Any]:
    """Keep git console helpers windowless on Windows."""

    if sys.platform != "win32":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = 0
    return {"creationflags": 0x08000000, "startupinfo": startupinfo}


def load_base_catalog(repo_root: Path, base_ref: str) -> dict[str, Any] | None:
    try:
        output = subprocess.check_output(
            ["git", "show", f"{base_ref}:{CATALOG_RELATIVE}"],
            cwd=repo_root,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            **_hidden_kwargs(),
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ensure model_catalog.json version bumps when data changes")
    parser.add_argument("--base", default="origin/main", help="Git ref to compare against (default origin/main)")
    parser.add_argument("--file", type=Path, default=REPO_ROOT / CATALOG_RELATIVE, help="Current catalog file")
    args = parser.parse_args(argv)

    if not args.file.is_file():
        print(f"错误: 找不到目录文件: {args.file}", file=sys.stderr)
        return 1
    current = json.loads(args.file.read_text(encoding="utf-8"))
    base = load_base_catalog(REPO_ROOT, args.base)
    if base is None:
        print(f"无法读取基准 {args.base}:{CATALOG_RELATIVE}，跳过版本检查")
        return 0
    if needs_bump(base, current):
        print(
            f"错误: {CATALOG_RELATIVE} 内容已变化，但 version 未提升"
            f"（基准 v{base.get('version')} → 当前 v{current.get('version')}）。"
            "请先提升 version 并记录 changelog，避免已同步客户端误判 up_to_date。",
            file=sys.stderr,
        )
        return 1
    print(f"目录版本检查通过：v{base.get('version')} → v{current.get('version')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
