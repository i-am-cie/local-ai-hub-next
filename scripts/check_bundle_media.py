#!/usr/bin/env python3
"""Fail-closed media bundle checker for the LocalAIHub onedir.

Verifies that a packaged desktop bundle ships the official imageio-ffmpeg
fallback binary and its license/notice:

  * ``imageio_ffmpeg/binaries/ffmpeg*.exe`` exists somewhere under the onedir
    (recursive, compatible with the ``_internal`` layout);
  * that binary is actually runnable: ``<exe> -version`` exits 0, in a hidden
    window, with a timeout and without relying on the system PATH;
  * ``imageio_ffmpeg-*.dist-info/licenses/LICENSE*`` exists and is non-empty;
  * the root ``THIRD_PARTY_NOTICES.md`` still declares the imageio-ffmpeg
    packaging layer and the bundled FFmpeg binary (BSD / GPL attribution).

Any missing / non-executable / unlicensed / notice-less bundle reports a
clear error and exits non-zero. The checker is self-contained: it does not
import ``local_ai_hub``, so a dev / source environment without imageio-ffmpeg
installed never crashes on import.

CLI:
    python scripts/check_bundle_media.py --onedir-root dist\\LocalAIHub
    python scripts/check_bundle_media.py --onedir-root <dir> --notice THIRD_PARTY_NOTICES.md
"""

import argparse
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Keywords that must appear in the third-party notice. Case-insensitive.
REQUIRED_NOTICE_KEYWORDS = ("imageio-ffmpeg", "ffmpeg", "BSD", "GPL")
DEFAULT_PROBE_TIMEOUT = 15.0


@dataclass
class CheckResult:
    """Outcome of the media bundle check."""

    ok: bool
    errors: list[str] = field(default_factory=list)
    ffmpeg_exe: Path | None = None
    license_file: Path | None = None


def _hidden_kwargs() -> dict[str, Any]:
    """Subprocess kwargs that hide any console window on Windows.

    Self-contained mirror of ``local_ai_hub.winproc.hidden_subprocess_kwargs``
    so this script runs before the package itself is importable.
    """

    kwargs: dict[str, object] = {}
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0  # SW_HIDE
        kwargs["startupinfo"] = startupinfo
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    return kwargs


def find_ffmpeg_exe(onedir_root: Path) -> Path | None:
    """Locate the bundled ffmpeg binary under the onedir (recursive)."""

    if not onedir_root.is_dir():
        return None
    for exe in sorted(onedir_root.rglob("imageio_ffmpeg/binaries/ffmpeg*.exe")):
        if exe.is_file():
            return exe
    return None


def find_license_file(onedir_root: Path) -> Path | None:
    """Locate the non-empty imageio-ffmpeg license notice in the onedir."""

    if not onedir_root.is_dir():
        return None
    for lic in sorted(onedir_root.rglob("imageio_ffmpeg-*.dist-info/licenses/LICENSE*")):
        if lic.is_file() and lic.stat().st_size > 0:
            return lic
    return None


def _default_runner(exe: Path, timeout: float) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        [str(exe), "-version"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        **_hidden_kwargs(),
    )


def probe_exe(
    exe: Path,
    runner: Callable[[Path, float], "subprocess.CompletedProcess[str]"] | None = None,
    timeout: float = DEFAULT_PROBE_TIMEOUT,
) -> tuple[bool, str]:
    """Run ``<exe> -version``; return (ok, detail)."""

    if not exe.is_file():
        return False, f"二进制不存在: {exe}"
    probe = runner or _default_runner
    try:
        proc = probe(exe, timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"二进制无法执行: {type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:]
        return False, f"``{exe.name} -version`` 退出码 {proc.returncode}: {detail}"
    output = (proc.stdout or "") + (proc.stderr or "")
    if "ffmpeg" not in output.lower():
        return False, f"二进制输出缺少 ffmpeg 版本标识: {exe.name}"
    return True, "ok"


def check_notice(notice_path: Path | None) -> list[str]:
    """Return missing notice keywords; empty list means the notice is adequate."""

    if notice_path is None or not notice_path.is_file():
        return [f"第三方声明文件缺失: {notice_path}"]
    text = notice_path.read_text(encoding="utf-8", errors="replace").lower()
    missing = [kw for kw in REQUIRED_NOTICE_KEYWORDS if kw.lower() not in text]
    if missing:
        return [f"第三方声明缺少关键字 {missing}（文件: {notice_path}）"]
    return []


def check_bundle(
    onedir_root: Path,
    notice_path: Path | None = None,
    runner: Callable[[Path, float], "subprocess.CompletedProcess[str]"] | None = None,
    timeout: float = DEFAULT_PROBE_TIMEOUT,
) -> CheckResult:
    """Run all media-bundle checks and collect errors."""

    errors: list[str] = []

    ffmpeg_exe = find_ffmpeg_exe(onedir_root)
    if ffmpeg_exe is None:
        errors.append("未在 onedir 内找到 imageio_ffmpeg/binaries/ffmpeg*.exe（包内 ffmpeg 回退缺失）")
        exe_ok = False
        detail = "skipped"
    else:
        exe_ok, detail = probe_exe(ffmpeg_exe, runner=runner, timeout=timeout)
        if not exe_ok:
            errors.append(f"包内 ffmpeg 二进制不可用: {detail}")

    license_file = find_license_file(onedir_root)
    if license_file is None:
        errors.append("未找到非空的 imageio_ffmpeg-*.dist-info/licenses/LICENSE* 许可文件")

    errors.extend(check_notice(notice_path))

    return CheckResult(
        ok=not errors,
        errors=errors,
        ffmpeg_exe=ffmpeg_exe if exe_ok else None,
        license_file=license_file,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail-closed imageio-ffmpeg bundle checker")
    parser.add_argument("--onedir-root", required=True, help="LocalAIHub onedir 目录")
    parser.add_argument(
        "--notice",
        default="",
        help="THIRD_PARTY_NOTICES.md 路径（默认仓库根目录）",
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_PROBE_TIMEOUT)
    args = parser.parse_args(argv)

    onedir_root = Path(args.onedir_root)
    if args.notice:
        notice_path: Path | None = Path(args.notice)
    else:
        notice_path = Path(__file__).resolve().parent.parent / "THIRD_PARTY_NOTICES.md"

    result = check_bundle(onedir_root, notice_path=notice_path, timeout=args.timeout)
    if result.ok:
        print(
            "[check_bundle_media] 校验通过: 包内 ffmpeg 回退二进制与许可/声明齐全 "
            f"({result.ffmpeg_exe.name if result.ffmpeg_exe else '-'}, "
            f"license={result.license_file.name if result.license_file else '-'})"
        )
        return 0

    print("[check_bundle_media] 校验失败（fail-closed）:", file=sys.stderr)
    for err in result.errors:
        print(f"  - {err}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
