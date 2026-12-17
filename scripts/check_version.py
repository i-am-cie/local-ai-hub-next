"""Verify that a release tag, pyproject.toml and config.APP_VERSION agree."""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    tag = (args[0] if args else "").strip().lstrip("v")
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    py_version = pyproject["project"]["version"]
    config_text = (ROOT / "src" / "local_ai_hub" / "config.py").read_text(encoding="utf-8")
    match = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', config_text)
    app_version = match.group(1) if match else None
    versions = {"pyproject": py_version, "config.APP_VERSION": app_version}
    if tag:
        versions["tag"] = tag
    if len(set(versions.values())) != 1 or app_version is None:
        print("版本不一致: " + ", ".join(f"{k}={v}" for k, v in versions.items()), file=sys.stderr)
        return 1
    suffix = f"（tag v{tag}）" if tag else ""
    print(f"版本一致: {py_version}{suffix}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
