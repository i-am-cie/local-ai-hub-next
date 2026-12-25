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
    version_text = (ROOT / "LocalAIHub.version.txt").read_text(encoding="utf-8")
    file_match = re.search(r"StringStruct\(\s*'FileVersion'\s*,\s*'([^']+)'\s*\)", version_text)
    file_version = file_match.group(1) if file_match else None
    uv_lock_path = ROOT / "uv.lock"
    lock_version = None
    if uv_lock_path.is_file():
        uv_data = tomllib.loads(uv_lock_path.read_text(encoding="utf-8"))
        lock_version = next(
            (str(pkg.get("version") or "") for pkg in uv_data.get("package", []) if pkg.get("name") == "local-ai-hub"),
            None,
        )
    versions = {
        "pyproject": py_version,
        "config.APP_VERSION": app_version,
        "version.txt": file_version,
    }
    if lock_version is not None:
        versions["uv.lock"] = lock_version
    if tag:
        versions["tag"] = tag
    if len(set(versions.values())) != 1 or app_version is None or file_version is None or not lock_version:
        print("版本不一致: " + ", ".join(f"{k}={v}" for k, v in versions.items()), file=sys.stderr)
        return 1
    suffix = f"（tag v{tag}）" if tag else ""
    print(f"版本一致: {py_version}{suffix}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
