"""Offline tests for the fail-closed imageio-ffmpeg bundle checker."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts" / "check_bundle_media.py"
NOTICE = ROOT / "THIRD_PARTY_NOTICES.md"


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_bundle_media", CHECKER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_completed(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _make_fake_exe(root: Path) -> Path:
    exe = root / "_internal" / "imageio_ffmpeg" / "binaries" / "ffmpeg-win-x86_64-v9.0.2.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"fake exe")
    return exe


def _make_fake_license(root: Path) -> Path:
    lic = root / "_internal" / "imageio_ffmpeg-0.8.2.dist-info" / "licenses" / "LICENSE"
    lic.parent.mkdir(parents=True, exist_ok=True)
    lic.write_text("BSD 2-Clause License", encoding="utf-8")
    return lic


def _ok_runner(exe: Path, timeout: float) -> subprocess.CompletedProcess[str]:
    return _fake_completed(0, stdout="ffmpeg version 9.0.2-essentials_build-www.gyan.dev")


def test_success_case_with_real_notice(tmp_path: Path) -> None:
    module = _load_checker()
    exe = _make_fake_exe(tmp_path)
    _make_fake_license(tmp_path)

    result = module.check_bundle(tmp_path, notice_path=NOTICE, runner=_ok_runner)

    assert result.ok is True, result.errors
    assert result.ffmpeg_exe == exe
    assert result.license_file is not None


def test_missing_ffmpeg_exe_fails_closed(tmp_path: Path) -> None:
    module = _load_checker()
    _make_fake_license(tmp_path)

    result = module.check_bundle(tmp_path, notice_path=NOTICE, runner=_ok_runner)

    assert result.ok is False
    assert any("ffmpeg*.exe" in err for err in result.errors)
    assert result.ffmpeg_exe is None


def test_missing_license_fails_closed(tmp_path: Path) -> None:
    module = _load_checker()
    _make_fake_exe(tmp_path)

    result = module.check_bundle(tmp_path, notice_path=NOTICE, runner=_ok_runner)

    assert result.ok is False
    assert any("LICENSE" in err for err in result.errors)
    assert result.license_file is None


def test_missing_notice_file_fails_closed(tmp_path: Path) -> None:
    module = _load_checker()
    _make_fake_exe(tmp_path)
    _make_fake_license(tmp_path)
    missing = tmp_path / "absent.md"

    result = module.check_bundle(tmp_path, notice_path=missing, runner=_ok_runner)

    assert result.ok is False
    assert any("第三方声明文件缺失" in err for err in result.errors)


def test_notice_missing_keywords_fails_closed(tmp_path: Path) -> None:
    module = _load_checker()
    _make_fake_exe(tmp_path)
    _make_fake_license(tmp_path)
    notice = tmp_path / "NOTICE.md"
    notice.write_text("just some unrelated third party text", encoding="utf-8")

    result = module.check_bundle(tmp_path, notice_path=notice, runner=_ok_runner)

    assert result.ok is False
    assert any("imageio-ffmpeg" in err for err in result.errors)


def test_exe_nonzero_exit_fails_closed(tmp_path: Path) -> None:
    module = _load_checker()
    _make_fake_exe(tmp_path)
    _make_fake_license(tmp_path)

    def bad_runner(exe: Path, timeout: float) -> subprocess.CompletedProcess[str]:
        return _fake_completed(2, stderr="boom")

    result = module.check_bundle(tmp_path, notice_path=NOTICE, runner=bad_runner)

    assert result.ok is False
    assert any("退出码 2" in err for err in result.errors)
    assert result.ffmpeg_exe is None


def test_exe_uncaught_oserror_fails_closed(tmp_path: Path) -> None:
    module = _load_checker()
    _make_fake_exe(tmp_path)
    _make_fake_license(tmp_path)

    def broken_runner(exe: Path, timeout: float) -> subprocess.CompletedProcess[str]:
        raise OSError("access denied")

    result = module.check_bundle(tmp_path, notice_path=NOTICE, runner=broken_runner)

    assert result.ok is False
    assert any("无法执行" in err for err in result.errors)


def test_real_repo_notice_contains_required_keywords() -> None:
    module = _load_checker()
    assert module.check_notice(NOTICE) == []


def test_build_desktop_script_calls_checker_and_fails_closed() -> None:
    text = (ROOT / "scripts" / "build_desktop.ps1").read_text(encoding="utf-8-sig")
    assert "check_bundle_media.py" in text
    assert "--onedir-root" in text
    assert "$LASTEXITCODE -ne 0" in text
    assert "throw" in text


def test_build_installer_script_calls_checker_and_fails_closed() -> None:
    text = (ROOT / "scripts" / "build_installer.ps1").read_text(encoding="utf-8-sig")
    assert "check_bundle_media.py" in text
    assert "--onedir-root" in text
    assert "$LASTEXITCODE -ne 0" in text
    assert "throw" in text


def test_cli_main_reports_failure_on_bad_bundle(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    module = _load_checker()
    code = module.main(["--onedir-root", str(tmp_path), "--notice", str(NOTICE)])
    assert code == 1
    err = capsys.readouterr().err
    assert "校验失败" in err


def test_cli_main_passes_on_fake_bundle(tmp_path: Path) -> None:
    module = _load_checker()
    _make_fake_exe(tmp_path)
    _make_fake_license(tmp_path)
    # The CLI uses the real runner; fake bytes are not an executable, so monkeypatch
    # the module default runner via module-level attribute.
    module._default_runner = _ok_runner  # type: ignore[attr-defined]
    code = module.main(["--onedir-root", str(tmp_path), "--notice", str(NOTICE)])
    assert code == 0
