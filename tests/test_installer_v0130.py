"""Tests for the v0.13.0 onedir + Windows installer architecture."""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path
from typing import Any

from local_ai_hub import config
from local_ai_hub.app_update import (
    build_apply_setup_script,
    build_install_plan,
    candidate_from_github_release,
    install_app_update,
    safe_download_filename,
    save_update_state,
    updates_dir,
)
from local_ai_hub.config import AppPaths

ROOT = Path(__file__).resolve().parents[1]


def _load_release_security() -> Any:
    spec = importlib.util.spec_from_file_location("release_security_v0130", ROOT / "scripts" / "release_security.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ------------------------------------------------------- packaging / installer
def test_spec_builds_onedir_not_onefile() -> None:
    text = (ROOT / "LocalAIHub.spec").read_text(encoding="utf-8")
    assert "exclude_binaries=True" in text
    assert "COLLECT(" in text
    assert 'name="LocalAIHub"' in text


def test_inno_script_contract() -> None:
    iss = (ROOT / "installer" / "LocalAIHub.iss").read_text(encoding="utf-8-sig")
    required = [
        "PrivilegesRequired=lowest",
        "PrivilegesRequiredOverridesAllowed=dialog commandline",
        r"DefaultDirName={autopf}\Local AI Hub",
        "OutputBaseFilename=LocalAIHub-Setup-{#AppVersion}",
        'Name: "desktopicon"',
        'Name: "startmenuicon"',
        r"{autoprograms}\Local AI Hub",
        r"{autodesktop}\Local AI Hub",
        "App Paths\\LocalAIHub.exe",
        r"Software\LocalAIHub",
        "uninsdeletekey",
        "[Dirs]",
        "uninsneveruninstall",
        "--security-status",
        "DELETEDATA",
        "InitializeUninstall",
        "UsePreviousAppDir=yes",
        "UsePreviousTasks=yes",
        r'Source: "{#ProjectRoot}\LICENSE"; DestDir: "{app}"',
        r'Source: "{#ProjectRoot}\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"',
        r'Source: "{#ProjectRoot}\SOURCE.txt"; DestDir: "{app}"',
        "许可证文件 (LICENSE)",
        "第三方声明 (THIRD_PARTY_NOTICES.md)",
        "源码说明 (SOURCE.txt)",
    ]
    for snippet in required:
        assert snippet in iss, snippet
    assert (ROOT / "SOURCE.txt").is_file()
    source_note = (ROOT / "SOURCE.txt").read_text(encoding="utf-8")
    assert "https://github.com/i-am-cie/local-ai-hub-next/tree/v" in source_note
    assert "AGPL-3.0-only" in source_note
    assert (ROOT / "LICENSE").is_file()
    assert (ROOT / "THIRD_PARTY_NOTICES.md").is_file()


def test_release_workflow_builds_artifacts_without_creating_release() -> None:
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "contents: read" in workflow
    assert "softprops/action-gh-release" not in workflow
    assert "action-gh-release" not in workflow
    assert "actions/upload-artifact@" in workflow
    assert "python-package-dist" in workflow
    assert "push:" not in workflow or "tags:" not in workflow


def test_build_scripts_onedir_and_manifest_refresh() -> None:
    build = (ROOT / "scripts" / "build_desktop.ps1").read_text(encoding="utf-8-sig")
    assert "--onedir-root" in build
    assert r"dist\LocalAIHub\LocalAIHub.exe" in build
    assert "integrity_manifest.json" in build
    assert build.count("build-manifest") >= 2
    assert "Copy-Item" in build

    installer = (ROOT / "scripts" / "build_installer.ps1").read_text(encoding="utf-8-sig")
    assert "/DAppVersion=" in installer
    assert "/DSourceDir=" in installer
    assert "ISCC.exe" in installer
    assert "LocalAIHub-Setup-" in installer


def test_release_security_selects_onedir_files(tmp_path: Path) -> None:
    root = tmp_path / "LocalAIHub"
    files = {
        "LocalAIHub.exe": b"exe",
        "_internal/PySide6/Qt6Core.dll": b"qt",
        "_internal/python314.dll": b"py",
        "_internal/VCRUNTIME140.dll": b"vc",
        "_internal/base_library.zip": b"zip",
        "_internal/local_ai_hub/security/integrity.cp314-win_amd64.pyd": b"guard",
        "_internal/local_ai_hub/data/integrity_manifest.json": b"manifest",
        "_internal/unrelated.txt": b"noise",
        "notes.txt": b"noise",
    }
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    selected = _load_release_security()._select_critical_onedir(root)
    assert "LocalAIHub.exe" in selected
    assert "_internal/PySide6/Qt6Core.dll" in selected
    assert "_internal/python314.dll" in selected
    assert "_internal/VCRUNTIME140.dll" in selected
    assert "_internal/base_library.zip" in selected
    assert "_internal/local_ai_hub/security/integrity.cp314-win_amd64.pyd" in selected
    assert "_internal/local_ai_hub/data/integrity_manifest.json" not in selected
    assert "_internal/unrelated.txt" not in selected
    assert "notes.txt" not in selected


def test_installer_script_names_and_silent_data_dir() -> None:
    assert safe_download_filename("LocalAIHub-Setup-0.13.0.exe", "", "0.13.0") == "LocalAIHub-Setup-0.13.0.exe"


# ------------------------------------------------------------ data directory
def test_installer_data_dir_registry_wins_for_frozen(monkeypatch: Any, tmp_path: Path) -> None:
    custom = tmp_path / "D-drive-data"
    monkeypatch.setattr(config, "installer_data_dir", lambda *, frozen=None: custom)
    assert config.default_data_dir() == custom


def test_installer_data_dir_ignored_in_source_mode(monkeypatch: Any) -> None:
    monkeypatch.setattr(config, "is_frozen", lambda: False)
    if sys.platform == "win32":
        assert config.installer_data_dir(frozen=False) is None


def test_resolve_data_dir_precedence(monkeypatch: Any, tmp_path: Path) -> None:
    default = tmp_path / "default"
    env_dir = tmp_path / "env"
    explicit = tmp_path / "explicit"
    monkeypatch.setattr(config, "default_data_dir", lambda: default)
    monkeypatch.delenv("LAH_DATA_DIR", raising=False)
    assert config.resolve_data_dir() == default.resolve(strict=False)
    monkeypatch.setenv("LAH_DATA_DIR", str(env_dir))
    assert config.resolve_data_dir() == env_dir.resolve(strict=False)
    assert config.resolve_data_dir(explicit) == explicit.resolve(strict=False)


def test_migrate_legacy_data_copies_drama_and_is_idempotent(tmp_path: Path) -> None:
    old = tmp_path / "old"
    new = tmp_path / "new"
    (old / "lifecycle").mkdir(parents=True)
    (old / "drama" / "projects" / "ep1").mkdir(parents=True)
    (old / "lifecycle" / "drama" / "templates").mkdir(parents=True)
    (old / "settings.json").write_text('{"theme": "dark"}', encoding="utf-8")
    (old / "lifecycle" / "settings.json").write_text('{"onboarding": {}}', encoding="utf-8")
    (old / "drama" / "projects" / "ep1" / "script.json").write_text("{}", encoding="utf-8")
    (old / "lifecycle" / "drama" / "templates" / "t.json").write_text("{}", encoding="utf-8")

    report = config.migrate_legacy_data(new, frozen=True, include_builtin_roots=False, legacy_roots=[old])
    assert report.migrated is True
    assert (new / "settings.json").is_file()
    assert (new / "lifecycle" / "settings.json").is_file()
    assert (new / "drama" / "projects" / "ep1" / "script.json").is_file()
    assert (new / "lifecycle" / "drama" / "templates" / "t.json").is_file()
    # Legacy data is preserved, never moved or deleted.
    assert (old / "settings.json").is_file()
    assert (new / ".legacy-migration.json").is_file()

    # Second run is a no-op even when legacy files change later.
    (old / "settings.json").write_text('{"theme": "light"}', encoding="utf-8")
    again = config.migrate_legacy_data(new, frozen=True, include_builtin_roots=False, legacy_roots=[old])
    assert again.migrated is True
    assert (new / "settings.json").read_text(encoding="utf-8") == '{"theme": "dark"}'


# ----------------------------------------------------------------- app update
def _release_setup() -> dict[str, Any]:
    sum_a = "a" * 64
    return {
        "tag_name": "v0.13.0",
        "name": "Local AI Hub v0.13.0",
        "body": "## 更新\n安装版更新",
        "published_at": "2026-12-20T01:00:00Z",
        "html_url": "https://github.com/i-am-cie/local-ai-hub-next/releases/tag/v0.13.0",
        "prerelease": False,
        "draft": False,
        "assets": [
            {
                "name": "LocalAIHub-Setup-0.13.0.exe",
                "size": 4096,
                "browser_download_url": "https://github.com/i-am-cie/local-ai-hub-next/releases/download/v0.13.0/LocalAIHub-Setup-0.13.0.exe",
                "digest": f"sha256:{sum_a}",
            },
            {
                "name": "LocalAIHub.exe",
                "size": 1024,
                "browser_download_url": "https://github.com/i-am-cie/local-ai-hub-next/releases/download/v0.13.0/LocalAIHub.exe",
                "digest": f"sha256:{sum_a}",
            },
        ],
    }


def test_candidate_prefers_setup_asset() -> None:
    cand = candidate_from_github_release(_release_setup(), repo="i-am-cie/local-ai-hub-next")
    assert cand["asset_name"] == "LocalAIHub-Setup-0.13.0.exe"
    assert cand["package_kind"] == "setup"


def _prepared_setup(tmp_path: Path) -> tuple[AppPaths, dict[str, Any], Path]:
    paths = AppPaths.resolve(data_dir=tmp_path / "data")
    updates_dir(paths).mkdir(parents=True, exist_ok=True)
    pkg = updates_dir(paths) / "LocalAIHub-Setup-0.13.0.exe"
    pkg.write_bytes(b"SETUP-PAYLOAD")
    digest = hashlib.sha256(b"SETUP-PAYLOAD").hexdigest()
    record = {
        "status": "downloaded",
        "ok": True,
        "path": str(pkg),
        "filename": pkg.name,
        "asset_name": pkg.name,
        "package_kind": "setup",
        "version": "0.13.0",
        "sha256": digest,
        "expected_sha256": digest,
        "verified": True,
    }
    save_update_state(paths, {"last_download": record})
    return paths, record, pkg


def test_build_plan_reports_setup_mode(tmp_path: Path) -> None:
    paths, _record, _pkg = _prepared_setup(tmp_path)
    target = tmp_path / "install" / "LocalAIHub.exe"
    plan = build_install_plan(paths, frozen=True, platform="win32", current_exe=target)
    assert plan["mode"] == "windows-setup"
    assert plan["package_kind"] == "setup"
    assert plan["can_self_install"] is True
    assert "静默运行安装器" in plan["reason"]
    assert any("Setup 安装包" in line for line in plan["instructions"])
    manual = build_install_plan(paths, frozen=False, platform="win32", current_exe=target)
    assert manual["mode"] == "manual"
    assert manual["can_self_install"] is False


def test_build_apply_setup_script_contract(tmp_path: Path) -> None:
    script = build_apply_setup_script(
        setup_path=tmp_path / "upd" / "LocalAIHub-Setup-0.13.0.exe",
        target_exe=tmp_path / "app" / "LocalAIHub.exe",
        install_dir=tmp_path / "app",
        data_dir=tmp_path / "data",
        log_path=tmp_path / "upd" / "apply_update.log",
    )
    assert script.startswith("@echo off\r\n")
    assert script.endswith("\r\n")
    for snippet in (
        "tasklist",
        "/VERYSILENT",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/CLOSEAPPLICATIONS",
        "/DIR=",
        "/DATADIR=",
        "/LOG=",
        'start ""',
        ":failed",
        'del "%~f0"',
    ):
        assert snippet in script, snippet
    assert "copy /Y" not in script


def test_install_setup_schedules_silent_installer(tmp_path: Path) -> None:
    paths, record, pkg = _prepared_setup(tmp_path)
    target = tmp_path / "install" / "LocalAIHub.exe"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"OLD-EXE")
    launched: list[Path] = []
    result = install_app_update(
        paths,
        confirm=True,
        frozen=True,
        platform="win32",
        current_exe=target,
        runner=launched.append,
    )
    assert result["status"] == "scheduled"
    assert result["mode"] == "windows-setup"
    assert result["package_kind"] == "setup"
    assert result["install_dir"] == str(target.parent.resolve())
    assert result["data_dir"] == str(paths.data_dir.resolve())
    script = Path(result["script_path"])
    assert launched == [script]
    text = script.read_text(encoding="utf-8")
    assert "/VERYSILENT" in text
    assert f'/DIR="{target.parent.resolve()}"' in text
    assert f'/DATADIR="{paths.data_dir.resolve()}"' in text
    assert "copy /Y" not in text
    assert target.read_bytes() == b"OLD-EXE"
    assert pkg.read_bytes() == b"SETUP-PAYLOAD"


def test_install_setup_manual_for_source_mode(tmp_path: Path) -> None:
    paths, _record, _pkg = _prepared_setup(tmp_path)
    result = install_app_update(
        paths,
        confirm=True,
        frozen=False,
        platform="win32",
        current_exe=tmp_path / "LocalAIHub.exe",
    )
    assert result["status"] == "manual"
    assert result["package_kind"] == "setup"
    assert "Setup" in result["message"]
