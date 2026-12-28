"""Sanitize build-machine paths from PyInstaller onedir output.

PyInstaller reuses pip's ``RECORD`` files from the build virtualenv.  Those
files can contain absolute build-machine paths (for example
``C:/Users/<name>/.../site-packages/click/__init__.pyc``) which leak into the
distributed installer.  This script rewrites them to relative package paths
and then scans the whole onedir tree for personal paths / credentials so a
release build fails loudly instead of shipping private data.

Usage:
  python scripts/sanitize_build.py --onedir-root dist/LocalAIHub
  python scripts/sanitize_build.py --onedir-root dist/LocalAIHub --check
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import sys
from pathlib import Path

_ABS_SITE_RE = re.compile(
    r'(?im)^(?P<quote>"?)(?:[A-Za-z]:[/\\]|/)[^,\n]*?[/\\](?:site-packages|dist-packages)[/\\](?P<rest>[^,\n]*)(?P<tail>,.*)$'
)
# Build-machine personal paths are detected at runtime from the current user's
# profile and account name, so this open-source script never embeds a
# contributor's username or desktop path. Extra private needles can be supplied
# per machine through the newline/semicolon-separated LAH_SANITIZE_NEEDLES env.
_FORBIDDEN_BYTES = (b"sb_publishable_",)
_CREDENTIAL_RE = re.compile(
    rb"-----BEGIN [A-Z ]*PRIVATE KEY-----[A-Za-z0-9+/=\s]{64,}|sb_(?:publishable|secret)_[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}"
)


def _extra_needles() -> tuple[bytes, ...]:
    raw = os.environ.get("LAH_SANITIZE_NEEDLES", "")
    parts = [p.strip() for p in re.split(r"[\r\n;]+", raw) if p.strip()]
    return tuple(part.encode("utf-8") for part in parts)


def _personal_needles() -> tuple[bytes, ...]:
    """Return build-machine identifiers derived at runtime (never hardcoded)."""
    values: set[str] = set()
    user = os.environ.get("USERNAME") or os.environ.get("USER") or getpass.getuser()
    if user and len(user) >= 3:
        values.add(user)
    home = Path.home()
    for variant in {str(home), str(home).replace("\\", "/"), str(home).replace("/", "\\")}:
        if len(variant) >= 5:
            values.add(variant)
    return tuple(v.encode("utf-8") for v in values if v)


def sanitize_record_file(path: Path) -> int:
    original = path.read_bytes()
    text = original.decode("utf-8", errors="surrogateescape")
    changed = 0
    lines: list[str] = []
    for line in text.splitlines(keepends=True):
        new_line = line
        match = _ABS_SITE_RE.match(line.rstrip("\r\n"))
        if match:
            ending = line[len(line.rstrip("\r\n")) :]
            rest = match.group("rest").replace("\\", "/")
            new_line = match.group("quote") + rest + match.group("tail") + ending
            if new_line != line:
                changed += 1
        lines.append(new_line)
    if changed:
        path.write_bytes("".join(lines).encode("utf-8", errors="surrogateescape"))
    return changed


def _is_scan_candidate(path: Path) -> bool:
    if not path.is_file():
        return False
    return not path.stat().st_size > 20 * 1024 * 1024


def scan_onedir(root: Path) -> list[str]:
    hits: list[str] = []
    extra = _extra_needles()
    personal = _personal_needles()
    for path in sorted(root.rglob("*")):
        if not _is_scan_candidate(path):
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        rel = path.relative_to(root).as_posix()
        for needle in _FORBIDDEN_BYTES + extra:
            if needle in data:
                hits.append(f"{rel}: contains private marker ({needle[:16]!r}...)")
        for needle in personal:
            if needle in data:
                hits.append(f"{rel}: contains build-machine path or account ({needle[:32]!r})")
                break
        match = _CREDENTIAL_RE.search(data)
        if match:
            hits.append(f"{rel}: looks like a private key or API token ({match.group(0)[:24]!r})")
    return hits


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--onedir-root", required=True)
    parser.add_argument("--check", action="store_true", help="only scan, do not modify RECORD files")
    args = parser.parse_args()
    root = Path(args.onedir_root).resolve()
    if not root.is_dir():
        print(f"ERROR: onedir root not found: {root}", file=sys.stderr)
        return 2
    changed_total = 0
    record_count = 0
    if not args.check:
        for record in sorted(root.rglob("RECORD")):
            record_count += 1
            changed_total += sanitize_record_file(record)
    hits = scan_onedir(root)
    print(
        f"sanitize_build: {record_count} RECORD files scanned, {changed_total} lines normalized, {len(hits)} privacy hits"
    )
    for hit in hits[:40]:
        print("  PRIVACY:", hit)
    if hits:
        print("ERROR: build output still contains build-machine paths or credentials", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
