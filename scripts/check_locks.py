"""Keep uv.lock on the official PyPI index and in sync with requirements-dev.lock."""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OFFICIAL_REGISTRY = "https://pypi.org/simple"
NAME_RE = re.compile(r"[-_.]+")
PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;]+)")


def _normalize(name: str) -> str:
    return NAME_RE.sub("-", name).lower()


def check(root: Path = ROOT) -> list[str]:
    issues: list[str] = []
    uv_lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    uv_packages: dict[str, str] = {}
    for pkg in uv_lock.get("package", []):
        name = _normalize(str(pkg.get("name") or ""))
        version = str(pkg.get("version") or "")
        source = pkg.get("source") or {}
        if "registry" in source:
            registry = str(source["registry"]).rstrip("/")
            if registry != OFFICIAL_REGISTRY:
                issues.append(f"uv.lock: {name} uses non-official registry {registry!r}")
        if name == "local-ai-hub" or "editable" in source or not version:
            continue
        if name in uv_packages and uv_packages[name] != version:
            issues.append(f"uv.lock: duplicate conflicting entry for {name}")
        uv_packages[name] = version

    req_packages: dict[str, str] = {}
    req_path = root / "requirements-dev.lock"
    if not req_path.is_file():
        issues.append("requirements-dev.lock: file is missing")
    else:
        for raw in req_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith(("#", "-e ")):
                continue
            match = PIN_RE.match(line)
            if not match:
                issues.append(f"requirements-dev.lock: unexpected line {raw!r}")
                continue
            name = _normalize(match.group(1))
            version = match.group(2)
            if name in req_packages and req_packages[name] != version:
                issues.append(f"requirements-dev.lock: duplicate conflicting entry for {name}")
            req_packages[name] = version

    for name, version in sorted(uv_packages.items()):
        if name not in req_packages:
            issues.append(f"requirements-dev.lock: missing {name}=={version}")
        elif req_packages[name] != version:
            issues.append(f"requirements-dev.lock: {name}=={req_packages[name]} differs from uv.lock {version}")
    for name, version in sorted(req_packages.items()):
        if name not in uv_packages:
            issues.append(f"requirements-dev.lock: extraneous {name}=={version} not present in uv.lock")
    return issues


def main() -> int:
    issues = check()
    if issues:
        print("\n".join(issues[:30]), file=sys.stderr)
        return 1
    uv_lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    count = len([p for p in uv_lock.get("package", []) if "registry" in (p.get("source") or {})])
    print(f"锁文件一致: uv.lock（官方 PyPI，{count} 个包）与 requirements-dev.lock 版本匹配")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
