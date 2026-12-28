"""Verify that a release tag, pyproject.toml, config.APP_VERSION and the
Windows version resource (both string and numeric ``filevers``/``prodvers``)
agree, so an old version number can never be built into the EXE again."""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_NUMERIC_RE = r"\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)"


def _version_tuple(version: str) -> tuple[int, int, int, int] | None:
    """Turn ``0.22.1`` into ``(0, 22, 1, 0)``; ``None`` when unparsable."""
    parts = [part for part in str(version).strip().split(".") if part != ""]
    if not parts or len(parts) > 4 or not all(part.isdigit() for part in parts):
        return None
    numbers = [int(part) for part in parts]
    numbers += [0] * (4 - len(numbers))
    return (numbers[0], numbers[1], numbers[2], numbers[3])


def _parse_numeric_field(version_text: str, field: str) -> tuple[int, int, int, int] | None:
    match = re.search(rf"\b{field}\s*=\s*{_NUMERIC_RE}", version_text)
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)), int(match.group(4)))


def _parse_string_field(version_text: str, field: str) -> str | None:
    match = re.search(rf"StringStruct\(\s*'{re.escape(field)}'\s*,\s*'([^']+)'\s*\)", version_text)
    return match.group(1) if match else None


def check_version(root: Path, tag: str = "") -> tuple[bool, str]:
    """Return ``(ok, message)`` for the project rooted at ``root``."""
    tag = str(tag or "").strip().lstrip("v")

    def _read(relative: str) -> str:
        path = root / relative
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    pyproject_text = _read("pyproject.toml")
    py_version = None
    if pyproject_text:
        try:
            py_version = tomllib.loads(pyproject_text).get("project", {}).get("version")
        except tomllib.TOMLDecodeError:
            py_version = None
    config_text = _read("src/local_ai_hub/config.py")
    match = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', config_text)
    app_version = match.group(1) if match else None
    version_text = _read("LocalAIHub.version.txt")
    file_version = _parse_string_field(version_text, "FileVersion")
    product_version = _parse_string_field(version_text, "ProductVersion")
    file_vers = _parse_numeric_field(version_text, "filevers")
    prod_vers = _parse_numeric_field(version_text, "prodvers")

    lock_version = None
    uv_lock_text = _read("uv.lock")
    if uv_lock_text:
        try:
            uv_data = tomllib.loads(uv_lock_text)
        except tomllib.TOMLDecodeError:
            uv_data = {}
        lock_version = next(
            (str(pkg.get("version") or "") for pkg in uv_data.get("package", []) if pkg.get("name") == "local-ai-hub"),
            None,
        )

    versions: dict[str, object] = {
        "pyproject": py_version,
        "config.APP_VERSION": app_version,
        "version.txt/FileVersion": file_version,
        "version.txt/ProductVersion": product_version,
    }
    if lock_version is not None:
        versions["uv.lock"] = lock_version
    if tag:
        versions["tag"] = tag

    problems: list[str] = []
    distinct = {value for value in versions.values() if value}
    if not distinct or len(distinct) != 1 or any(not value for value in versions.values()):
        problems.append("版本不一致: " + ", ".join(f"{k}={v}" for k, v in versions.items()))
    if not lock_version:
        problems.append("uv.lock 缺少 local-ai-hub 版本")

    expected_tuple = _version_tuple(str(py_version or ""))
    if expected_tuple is None:
        problems.append(f"pyproject 版本无法解析为数字四元组: {py_version!r}")
    else:
        numeric_versions = {
            "version.txt/filevers": file_vers,
            "version.txt/prodvers": prod_vers,
        }
        numeric_problems = [
            f"{name}={value}（应为 {expected_tuple}）"
            for name, value in numeric_versions.items()
            if value != expected_tuple
        ]
        if numeric_problems:
            problems.append("Windows 版本资源数字字段不一致: " + ", ".join(numeric_problems))

    if problems:
        return False, "\n".join(problems)
    suffix = f"（tag v{tag}）" if tag else ""
    return True, f"版本一致: {py_version}{suffix}"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    tag = args[0] if args else ""
    ok, message = check_version(ROOT, tag)
    if not ok:
        print(message, file=sys.stderr)
        return 1
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
