"""v0.25.0 integrity / update trust-boundary tests.

Covers:
  * frozen bundles ignoring environment-key / custom-host overrides;
  * frozen startup integrity gate in ``desktop_app``;
  * expanded critical-file selection in ``scripts/release_security.py``;
  * TOCTOU staging of verified update packages in ``app_update``;
  * extended secret redaction in ``lifecycle/services/diagnostics``.
"""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub import app_update, desktop_app, online_update, supabase_sync
from local_ai_hub.app_update import (
    AppUpdateError,
    _stage_verified_package,
    install_app_update,
    save_update_state,
    updates_dir,
    validate_download_url,
)
from local_ai_hub.config import AppPaths
from local_ai_hub.desktop_app import _security_allows_run
from local_ai_hub.lifecycle.services import diagnostics
from local_ai_hub.security import trusted_keys
from local_ai_hub.supabase_sync import SupabaseError, validate_supabase_url

ROOT = Path(__file__).resolve().parents[1]


def _load_release_security() -> Any:
    spec = importlib.util.spec_from_file_location("release_security_v0250", ROOT / "scripts" / "release_security.py")
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


# ------------------------------------------------------------ trusted keys


def test_trusted_keys_env_override_active_in_source_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trusted_keys, "_frozen", lambda: False)
    monkeypatch.setenv("LAH_TRUSTED_RELEASE_KEYS", "env-release-key")
    monkeypatch.setenv("LAH_TRUSTED_LICENSE_KEYS", "env-license-key")
    assert trusted_keys.release_public_keys() == ("env-release-key",)
    assert trusted_keys.license_public_keys() == ("env-license-key",)


def test_trusted_keys_env_override_ignored_in_frozen_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trusted_keys, "_frozen", lambda: True)
    monkeypatch.setenv("LAH_TRUSTED_RELEASE_KEYS", "env-release-key")
    monkeypatch.setenv("LAH_TRUSTED_LICENSE_KEYS", "env-license-key")
    assert trusted_keys.release_public_keys() == trusted_keys.RELEASE_PUBLIC_KEYS
    assert trusted_keys.license_public_keys() == trusted_keys.LICENSE_PUBLIC_KEYS


# ---------------------------------------------------------- custom host gates


def test_update_custom_host_allowed_in_source_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_update, "_frozen", lambda: False)
    monkeypatch.setenv("LAH_ALLOW_CUSTOM_UPDATE_HOST", "1")
    assert validate_download_url("https://mirror.example.com/app.exe") == "https://mirror.example.com/app.exe"


def test_update_custom_host_rejected_in_frozen_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_update, "_frozen", lambda: True)
    monkeypatch.setenv("LAH_ALLOW_CUSTOM_UPDATE_HOST", "1")
    with pytest.raises(AppUpdateError, match="主机"):
        validate_download_url("https://mirror.example.com/app.exe")


def test_github_custom_host_allowed_in_source_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(online_update, "_frozen", lambda: False)
    monkeypatch.setenv("LAH_ALLOW_CUSTOM_GITHUB", "1")
    assert online_update._github_host_allowed("gh-proxy.example.com") is True


def test_github_custom_host_rejected_in_frozen_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(online_update, "_frozen", lambda: True)
    monkeypatch.setenv("LAH_ALLOW_CUSTOM_GITHUB", "1")
    assert online_update._github_host_allowed("gh-proxy.example.com") is False


def test_supabase_custom_host_allowed_in_source_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(supabase_sync, "_frozen", lambda: False)
    monkeypatch.setenv("LAH_ALLOW_CUSTOM_SUPABASE", "1")
    validate_supabase_url("https://self-hosted.example.com")  # must not raise


def test_supabase_custom_host_rejected_in_frozen_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(supabase_sync, "_frozen", lambda: True)
    monkeypatch.setenv("LAH_ALLOW_CUSTOM_SUPABASE", "1")
    with pytest.raises(SupabaseError):
        validate_supabase_url("https://self-hosted.example.com")


# ----------------------------------------------------- startup integrity gate


def _report(status: str, *, license_required: bool = False, license_valid: bool = True) -> dict[str, Any]:
    return {
        "integrity_status": status,
        "license": {"required": license_required, "valid": license_valid},
    }


def test_frozen_runtime_only_runs_clean_integrity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop_app, "is_frozen", lambda: True)
    assert _security_allows_run(_report("ok")) is True
    assert _security_allows_run(_report("unavailable")) is False
    assert _security_allows_run(_report("error")) is False
    assert _security_allows_run(_report("skipped")) is False
    assert _security_allows_run(_report("tampered")) is False
    # License gate still applies on top of the integrity gate.
    assert _security_allows_run(_report("ok", license_required=True, license_valid=False)) is False
    assert _security_allows_run(_report("ok", license_required=True, license_valid=True)) is True


def test_source_mode_only_rejects_tampered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop_app, "is_frozen", lambda: False)
    assert _security_allows_run(_report("ok")) is True
    assert _security_allows_run(_report("unavailable")) is True
    assert _security_allows_run(_report("skipped")) is True
    assert _security_allows_run(_report("tampered")) is False
    assert _security_allows_run(_report("ok", license_required=True, license_valid=False)) is False


# --------------------------------------------------- critical file selection


def test_onedir_critical_covers_pyd_bundled_app_and_manifest_excluded(tmp_path: Path) -> None:
    root = tmp_path / "LocalAIHub"
    files = {
        "LocalAIHub.exe": b"exe",
        "_internal/python314.dll": b"py",
        "_internal/VCRUNTIME140.dll": b"vc",
        "_internal/base_library.zip": b"zip",
        "_internal/pydantic_core/_pydantic_core.abi3.pyd": b"pyd",
        "_internal/psutil/_psutil_windows.pyd": b"pyd",
        "_internal/PySide6/Qt6Core.dll": b"qt",
        "_internal/local_ai_hub/security/integrity.cp314-win_amd64.pyd": b"guard",
        "_internal/local_ai_hub/data/endpoints.json": b"data",
        "_internal/local_ai_hub/static/app.js": b"static",
        "_internal/local_ai_hub/skills/foo/tool.py": b"skill",
        "_internal/local_ai_hub/data/integrity_manifest.json": b"manifest",
        "_internal/local_ai_hub/data/integrity_manifest.json.sig": b"sig",
        "_internal/unrelated.txt": b"noise",
        "notes.txt": b"noise",
    }
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    selected = _load_release_security()._select_critical_onedir(root)

    expected_included = [
        "LocalAIHub.exe",
        "_internal/python314.dll",
        "_internal/VCRUNTIME140.dll",
        "_internal/base_library.zip",
        "_internal/pydantic_core/_pydantic_core.abi3.pyd",
        "_internal/psutil/_psutil_windows.pyd",
        "_internal/local_ai_hub/security/integrity.cp314-win_amd64.pyd",
        "_internal/local_ai_hub/data/endpoints.json",
        "_internal/local_ai_hub/static/app.js",
        "_internal/local_ai_hub/skills/foo/tool.py",
    ]
    for rel in expected_included:
        assert rel in selected, rel
    excluded = [
        "_internal/local_ai_hub/data/integrity_manifest.json",
        "_internal/local_ai_hub/data/integrity_manifest.json.sig",
        "_internal/unrelated.txt",
        "notes.txt",
    ]
    for rel in excluded:
        assert rel not in selected, rel


# ------------------------------------------------------------- diagnostics redaction


def _redact(text: str) -> str:
    return diagnostics._redact_diagnostic_text(text, [])


def test_diagnostics_redacts_bearer_and_token_prefixes() -> None:
    standalone = _redact("Authorization: Bearer abcDEF1234567890-_+/=")
    assert "abcDEF1234567890" not in standalone
    assert "<TOKEN>" in standalone

    redacted = _redact(
        "token ghp_0123456789abcdefghij"
        " sk-proj-ABCDEFGHIJKLMNOPQRSTUVWX"
        " glpat-abcdef_1234567890"
        " xoxb-1234567890abcdef"
        " sb_secret_abcdef1234567890"
    )
    assert "ghp_0123456789" not in redacted
    assert "sk-proj" not in redacted
    assert "glpat-" not in redacted
    assert "xoxb-" not in redacted
    assert "sb_secret_" not in redacted
    assert "<REDACTED>" in redacted


def test_diagnostics_redacts_standalone_bearer() -> None:
    redacted = _redact("Bearer abcDEF1234567890-_+/=")
    assert "abcDEF1234567890" not in redacted
    assert "Bearer <TOKEN>" in redacted


def test_diagnostics_redacts_jwt_and_generic_key_value() -> None:
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.signaturepart123"
    redacted = _redact(f"jwt {jwt} api_key=abc123secret password=hunter2 token: abcdefgh secret=zzz")
    assert jwt not in redacted
    assert "abc123secret" not in redacted
    assert "hunter2" not in redacted
    assert "abcdefgh" not in redacted
    assert "<REDACTED>" in redacted


def test_diagnostics_preserves_hosts_and_paths() -> None:
    redacted = _redact("host api.internal.example.com path C:\\Users\\cief\\app data.db")
    assert "api.internal.example.com" in redacted
    # Absolute paths are still redacted to <ABS_PATH> by the existing rule.
    assert "<ABS_PATH>" in redacted


# ------------------------------------------------------------- TOCTOU staging


def _prepared_download(tmp_paths: AppPaths, content: bytes = b"NEW-EXE") -> dict[str, Any]:
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    pkg = updates_dir(tmp_paths) / "LocalAIHub.exe"
    pkg.write_bytes(content)
    record = {
        "status": "downloaded",
        "ok": True,
        "path": str(pkg),
        "filename": "LocalAIHub.exe",
        "version": "9.9.9",
        "sha256": hashlib.sha256(content).hexdigest(),
        "expected_sha256": hashlib.sha256(content).hexdigest(),
        "verified": True,
        "sha256_status": "verified",
    }
    save_update_state(tmp_paths, {"last_download": record})
    return record


def test_staging_copy_matches_verified_sha_and_is_private(tmp_paths: AppPaths) -> None:
    content = b"STAGED-PAYLOAD"
    record = _prepared_download(tmp_paths, content)
    verified_sha = hashlib.sha256(content).hexdigest()
    staged = _stage_verified_package(tmp_paths, Path(record["path"]), verified_sha=verified_sha)
    assert staged.is_file()
    assert staged.read_bytes() == content
    assert staged.parent.parent.name == "staging"
    # Original download remains in the updates dir.
    assert Path(record["path"]).is_file()


def test_staging_rejects_mismatched_copy_and_cleans_up(tmp_paths: AppPaths) -> None:
    record = _prepared_download(tmp_paths, b"GOOD")
    wrong_sha = hashlib.sha256(b"OTHER").hexdigest()
    with pytest.raises(AppUpdateError, match="暂存副本"):
        _stage_verified_package(tmp_paths, Path(record["path"]), verified_sha=wrong_sha)
    staging_root = updates_dir(tmp_paths) / "staging"
    assert not staging_root.exists() or not any(staging_root.iterdir())


def test_install_uses_staging_copy_even_if_original_download_swapped(tmp_paths: AppPaths) -> None:
    content = b"NEW-EXE"
    record = _prepared_download(tmp_paths, content)
    target = tmp_paths.data_dir / "LocalAIHub.exe"
    target.write_bytes(b"CURRENT-RUNNING-EXE")
    launched: list[Any] = []

    result = install_app_update(
        tmp_paths,
        confirm=True,
        frozen=True,
        platform="win32",
        current_exe=target,
        runner=launched.append,
    )
    assert result["status"] == "scheduled"
    staged_path = Path(result["staging_path"])
    assert staged_path.is_file()
    assert staged_path.read_bytes() == content

    # Swap the original download after staging; the staged copy must be untouched.
    Path(record["path"]).write_bytes(b"SWAPPED-BAD")
    assert staged_path.read_bytes() == content

    script = Path(result["script_path"]).read_text(encoding="utf-8")
    assert f'"{staged_path}"' in script
    assert f'"{Path(record["path"])}"' not in script
    assert launched == [Path(result["script_path"])]
