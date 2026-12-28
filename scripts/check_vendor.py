#!/usr/bin/env python3
"""Verify vendored Swagger UI / ReDoc files against scripts/vendor_manifest.json."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = ROOT / "src" / "local_ai_hub" / "static" / "vendor"
MANIFEST = ROOT / "scripts" / "vendor_manifest.json"


def main() -> int:
    try:
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: cannot read {MANIFEST}: {exc}", file=sys.stderr)
        return 1
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        print("ERROR: vendor manifest has no files", file=sys.stderr)
        return 1
    errors: list[str] = []
    for name, meta in files.items():
        if not isinstance(meta, dict):
            errors.append(f"{name}: invalid manifest entry")
            continue
        path = VENDOR_DIR / name
        if not path.is_file():
            errors.append(f"{name}: missing file")
            continue
        raw = path.read_bytes()
        actual = hashlib.sha256(raw).hexdigest()
        expected = str(meta.get("sha256") or "").lower()
        # Tolerate CRLF working copies on Windows if .gitattributes was not applied
        # (e.g. an archive extracted without git), while still rejecting content edits.
        normalized = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
        if expected not in {actual, normalized}:
            errors.append(f"{name}: sha256 mismatch (expected {expected[:12]}…, got {actual[:12]}…)")
        license_file = meta.get("license_file")
        if license_file:
            license_path = VENDOR_DIR / str(license_file)
            if not license_path.is_file() or license_path.stat().st_size == 0:
                errors.append(f"{name}: missing license file {license_file}")
        for field in ("package", "version", "license", "source"):
            if not meta.get(field):
                errors.append(f"{name}: missing metadata field '{field}'")
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"Vendor check OK: {len(files)} files match scripts/vendor_manifest.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
