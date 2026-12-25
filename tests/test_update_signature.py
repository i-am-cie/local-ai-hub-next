"""Ed25519 release-signature verification for online updates.

Covers GitHub sidecar extraction, mandatory-signature downloads/installs,
tamper rejection, compromised-state blocking and the source-build fallback
that still allows unsigned packages.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import httpx
import pytest

from local_ai_hub.app_update import (
    AppUpdateError,
    candidate_from_github_release,
    download_app_update,
    install_app_update,
    load_update_state,
    save_update_state,
    updates_dir,
)
from local_ai_hub.config import AppPaths
from local_ai_hub.security.ed25519 import generate_keypair
from local_ai_hub.security.integrity import sign_release_file
from local_ai_hub.security.runtime_state import reset_security_state, set_security_state

EXE_URL = "https://github.com/i-am-cie/local-ai-hub-next/releases/download/v9.9.9/LocalAIHub.exe"
SIG_URL = "https://objects.githubusercontent.com/github-release-asset/1/LocalAIHub.exe.sig"


@pytest.fixture(autouse=True)
def _isolated_security_state(monkeypatch: pytest.MonkeyPatch) -> Any:
    reset_security_state()
    monkeypatch.delenv("LAH_REQUIRE_UPDATE_SIGNATURE", raising=False)
    monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)
    yield
    reset_security_state()


@pytest.fixture
def release_keys(monkeypatch: pytest.MonkeyPatch) -> str:
    """Fresh Ed25519 seed; the matching public key is registered as trusted."""

    seed_hex, public_hex = generate_keypair()
    monkeypatch.setenv("LAH_TRUSTED_RELEASE_KEYS", public_hex)
    return seed_hex


def _content() -> bytes:
    return b"LOCAL-AI-HUB-RELEASE-INSTALLER" * 40


def _candidate(**extra: Any) -> dict[str, Any]:
    cand: dict[str, Any] = {
        "version": "9.9.9",
        "download_url": EXE_URL,
        "sha256": "",
        "asset_name": "LocalAIHub.exe",
        "source": "github",
        "source_label": "GitHub Releases",
    }
    cand.update(extra)
    return cand


def _content_transport(content: bytes) -> httpx.MockTransport:
    def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=content, headers={"content-length": str(len(content))})

    return httpx.MockTransport(handle)


def _prepared(
    tmp_paths: AppPaths,
    content: bytes,
    signature: str = "",
    *,
    verified: bool = True,
) -> dict[str, Any]:
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    pkg = updates_dir(tmp_paths) / "LocalAIHub.exe"
    pkg.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    record: dict[str, Any] = {
        "status": "downloaded",
        "ok": True,
        "path": str(pkg),
        "filename": "LocalAIHub.exe",
        "version": "9.9.9",
        "sha256": digest if verified else "",
        "expected_sha256": digest if verified else "",
        "verified": verified,
        "sha256_status": "verified" if verified else "missing",
        "signature": signature,
        "signature_valid": bool(signature),
        "signature_status": "verified" if signature else "missing",
    }
    save_update_state(tmp_paths, {"last_download": record})
    return record


def test_candidate_extracts_sidecar_signature(tmp_paths: AppPaths, tmp_path: Path, release_keys: str) -> None:
    content = _content()
    ref = tmp_path / "LocalAIHub.exe"
    ref.write_bytes(content)
    sig = sign_release_file(ref, release_keys)

    release: dict[str, Any] = {
        "tag_name": "v9.9.9",
        "name": "Local AI Hub v9.9.9",
        "body": "",
        "published_at": "2026-12-20T01:00:00Z",
        "html_url": "https://github.com/owner/repo/releases/tag/v9.9.9",
        "prerelease": False,
        "assets": [
            {"name": "LocalAIHub.exe", "size": len(content), "browser_download_url": EXE_URL, "digest": ""},
            {"name": "LocalAIHub.exe.sig", "size": 128, "browser_download_url": SIG_URL},
        ],
    }

    def handle(request: httpx.Request) -> httpx.Response:
        if str(request.url) == SIG_URL:
            return httpx.Response(200, content=sig.encode("ascii"))
        return httpx.Response(404)

    cand = candidate_from_github_release(release, repo="owner/repo", transport=httpx.MockTransport(handle))
    assert cand["signature"] == sig
    assert cand["signature_provided"] is True
    assert cand["signature_source"] == "sidecar"
    assert cand["signature_url"] == SIG_URL


def test_download_forced_missing_signature_rejected(tmp_paths: AppPaths, release_keys: str) -> None:
    content = _content()
    with pytest.raises(AppUpdateError, match="缺少 Ed25519 签名"):
        download_app_update(
            tmp_paths,
            candidate=_candidate(),
            transport=_content_transport(content),
            require_signature=True,
        )
    final = updates_dir(tmp_paths) / "LocalAIHub.exe"
    assert not final.exists()
    assert not final.with_name(final.name + ".part").exists()
    assert "last_download" not in load_update_state(tmp_paths)


def test_download_valid_signature_verified(tmp_paths: AppPaths, tmp_path: Path, release_keys: str) -> None:
    content = _content()
    ref = tmp_path / "ref.exe"
    ref.write_bytes(content)
    sig = sign_release_file(ref, release_keys)

    record = download_app_update(
        tmp_paths,
        candidate=_candidate(sha256=hashlib.sha256(content).hexdigest(), signature=sig),
        transport=_content_transport(content),
        require_signature=True,
    )
    assert record["ok"] is True
    assert record["signature_status"] == "verified"
    assert record["signature_valid"] is True
    assert record["signature"] == sig
    final = Path(record["path"])
    assert final.read_bytes() == content
    assert not final.with_name(final.name + ".part").exists()


def test_download_invalid_signature_rejected_and_cleans_up(
    tmp_paths: AppPaths, tmp_path: Path, release_keys: str
) -> None:
    content = _content()
    other_seed, _ = generate_keypair()
    ref = tmp_path / "ref.exe"
    ref.write_bytes(content)
    bad_sig = sign_release_file(ref, other_seed)  # signed by an untrusted key

    with pytest.raises(AppUpdateError, match="Ed25519 签名校验失败"):
        download_app_update(
            tmp_paths,
            candidate=_candidate(sha256=hashlib.sha256(content).hexdigest(), signature=bad_sig),
            transport=_content_transport(content),
            require_signature=True,
        )
    final = updates_dir(tmp_paths) / "LocalAIHub.exe"
    assert not final.exists()
    assert not final.with_name(final.name + ".part").exists()
    assert "last_download" not in load_update_state(tmp_paths)

    # Signature valid for the original bytes, but the served payload is tampered.
    ref_a = tmp_path / "a.exe"
    ref_a.write_bytes(content)
    sig_a = sign_release_file(ref_a, release_keys)
    tampered = b"DIFFERENT-PAYLOAD" * 20
    with pytest.raises(AppUpdateError, match="SHA-256 校验失败|Ed25519"):
        download_app_update(
            tmp_paths,
            candidate=_candidate(sha256=hashlib.sha256(content).hexdigest(), signature=sig_a),
            transport=_content_transport(tampered),
            require_signature=True,
        )
    assert not final.exists()
    assert not final.with_name(final.name + ".part").exists()


def test_install_forced_missing_signature_rejected(tmp_paths: AppPaths, release_keys: str) -> None:
    _prepared(tmp_paths, b"GOOD-RELEASE")
    with pytest.raises(AppUpdateError, match="缺少 Ed25519 签名"):
        install_app_update(
            tmp_paths,
            confirm=True,
            require_signature=True,
            frozen=False,
            platform="win32",
        )


def test_install_tampered_package_rejected_by_signature(tmp_paths: AppPaths, tmp_path: Path, release_keys: str) -> None:
    content = b"GOOD-RELEASE"
    ref = tmp_path / "ref.exe"
    ref.write_bytes(content)
    sig = sign_release_file(ref, release_keys)
    record = _prepared(tmp_paths, content, signature=sig, verified=False)

    Path(record["path"]).write_bytes(b"TAMPERED-BYTES")
    with pytest.raises(AppUpdateError, match="Ed25519 签名校验失败"):
        install_app_update(
            tmp_paths,
            confirm=True,
            allow_unverified=True,
            frozen=False,
            platform="win32",
        )


def test_compromised_state_blocks_download_and_install(tmp_paths: AppPaths, release_keys: str) -> None:
    set_security_state(tampered=True)
    try:
        with pytest.raises(AppUpdateError, match="完整性校验未通过"):
            download_app_update(
                tmp_paths,
                candidate=_candidate(),
                transport=_content_transport(b"x"),
            )
        _prepared(tmp_paths, b"GOOD-RELEASE")
        with pytest.raises(AppUpdateError, match="完整性校验未通过"):
            install_app_update(tmp_paths, confirm=True)
    finally:
        reset_security_state()


def test_download_source_mode_without_signature_still_allowed(tmp_paths: AppPaths, release_keys: str) -> None:
    content = b"plain-source-build"
    record = download_app_update(
        tmp_paths,
        candidate=_candidate(sha256=""),
        transport=_content_transport(content),
    )
    assert record["ok"] is True
    assert record["signature_status"] == "missing"
    assert record["signature"] == ""
