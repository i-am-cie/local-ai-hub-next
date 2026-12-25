"""Offline integrity / Ed25519 security module tests.

Covers the pure-Python RFC 8032 code paths, manifest build/sign/verify,
startup integrity checks and release file signatures.  Everything runs on
``tmp_path`` fixtures with generated throwaway keypairs; no real release key
or bundled file is touched.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from local_ai_hub.security import ed25519, integrity
from local_ai_hub.security.integrity import IntegrityError, IntegrityReport

# RFC 8032 section 7.1, TEST 1: empty message.
RFC1_SEED = "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
RFC1_PUB = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
RFC1_SIG = (
    "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
    "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
)

# RFC 8032 section 7.1, TEST 2: single-byte message 0x72.
RFC2_SEED = "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb"
RFC2_PUB = "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c"
RFC2_MSG = bytes.fromhex("72")
RFC2_SIG = (
    "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
    "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
)


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_bundle(root: Path) -> dict[str, str]:
    """Write two files under ``root`` and return ``{relative_path: sha256}``."""

    files: dict[str, str] = {}
    for rel, data in (("assets/a.bin", b"alpha-content"), ("static/b.json", b'{"k": 1}')):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        files[rel] = _sha256_hex(data)
    return files


# ---------------------------------------------------------------------------
# RFC 8032 vectors
# ---------------------------------------------------------------------------


def test_rfc_vector_1_public_key_and_signature_verify() -> None:
    assert ed25519.public_key_from_seed(RFC1_SEED).hex() == RFC1_PUB
    assert ed25519.verify(b"", RFC1_SIG, RFC1_PUB) is True


def test_rfc_vector_2_public_key_and_signature_verify() -> None:
    assert ed25519.public_key_from_seed(RFC2_SEED).hex() == RFC2_PUB
    assert ed25519.verify(RFC2_MSG, RFC2_SIG, RFC2_PUB) is True


def test_verify_rejects_tampered_message() -> None:
    assert ed25519.verify(b"x", RFC1_SIG, RFC1_PUB) is False
    assert ed25519.verify(b"73", RFC2_SIG, RFC2_PUB) is False


def test_verify_rejects_tampered_signature() -> None:
    tampered = RFC1_SIG[:-2] + ("00" if RFC1_SIG[-2:] != "00" else "11")
    assert ed25519.verify(b"", tampered, RFC1_PUB) is False


def test_verify_rejects_wrong_public_key() -> None:
    assert ed25519.verify(b"", RFC1_SIG, RFC2_PUB) is False


def test_verify_rejects_wrong_length_inputs() -> None:
    # Truncated signature (63 bytes), public key of 31 bytes, non-hex inputs.
    assert ed25519.verify(b"", RFC1_SIG[:126], RFC1_PUB) is False
    assert ed25519.verify(b"", RFC1_SIG, RFC1_PUB[:62]) is False
    assert ed25519.verify(b"", "zz" * 64, RFC1_PUB) is False
    assert ed25519.verify(b"", RFC1_SIG, "zz" * 32) is False


def test_seed_length_mismatch_raises_value_error() -> None:
    with pytest.raises(ValueError, match="32 字节"):
        ed25519.public_key_from_seed("00" * 31)
    with pytest.raises(ValueError, match="32 字节"):
        ed25519.sign(b"msg", "00" * 31)


def test_generate_keypair_self_sign_and_verify() -> None:
    seed_hex, pub_hex = ed25519.generate_keypair()
    message = b"offline release payload"
    signature = ed25519.sign(message, seed_hex)
    assert len(signature) == 64
    assert ed25519.verify(message, signature, pub_hex) is True


# ---------------------------------------------------------------------------
# Manifest build
# ---------------------------------------------------------------------------


def test_build_manifest_from_mapping(tmp_path: Path) -> None:
    files = _write_bundle(tmp_path)
    manifest = integrity.build_manifest(files, version="0.12.7", root=tmp_path)

    assert manifest["schema"] == integrity.MANIFEST_SCHEMA
    assert manifest["algorithm"] == "ed25519"
    assert manifest["version"] == "0.12.7"
    assert manifest["files"] == dict(sorted(files.items()))


@pytest.mark.parametrize("bad_path", ["../escape.bin", "/abs/path.bin", "C:/win.bin", "sub/../escape.bin", ""])
def test_build_manifest_rejects_invalid_paths(bad_path: str) -> None:
    with pytest.raises(IntegrityError):
        integrity.build_manifest({bad_path: "00" * 32}, version="v1")


@pytest.mark.parametrize("bad_hash", ["0" * 63, "g" * 64, "x" * 64])
def test_build_manifest_rejects_invalid_hash(bad_hash: str) -> None:
    with pytest.raises(IntegrityError):
        integrity.build_manifest({"a.bin": bad_hash}, version="v1")


def test_build_manifest_rejects_empty_mapping() -> None:
    with pytest.raises(IntegrityError, match="不能为空"):
        integrity.build_manifest({}, version="v1")


def test_build_manifest_from_path_list_requires_root(tmp_path: Path) -> None:
    files = _write_bundle(tmp_path)
    with pytest.raises(IntegrityError, match="root"):
        integrity.build_manifest(list(files), version="v1")
    with pytest.raises(IntegrityError, match="不存在"):
        integrity.build_manifest(["missing.bin"], version="v1", root=tmp_path)

    manifest = integrity.build_manifest(list(files), version="v1", root=tmp_path)
    assert manifest["files"] == dict(sorted(files.items()))


# ---------------------------------------------------------------------------
# Signed manifest round-trip
# ---------------------------------------------------------------------------


def _signed_bundle(root: Path) -> tuple[dict[str, str], dict[str, object], str, str, str]:
    files = _write_bundle(root)
    seed_hex, pub_hex = ed25519.generate_keypair()
    manifest, signature = integrity.create_signed_manifest(
        root, list(files), version="0.12.7", private_key_seed=seed_hex
    )
    return files, manifest, signature, seed_hex, pub_hex


def test_create_signed_manifest_signature_and_files_pass(tmp_path: Path) -> None:
    _, manifest, signature, _seed, pub = _signed_bundle(tmp_path)

    assert integrity.verify_manifest_signature(manifest, signature, public_keys=(pub,)) is True
    assert integrity.verify_manifest_files(manifest, tmp_path) == []


def test_write_manifest_files_writes_sidecar_sig(tmp_path: Path) -> None:
    _, manifest, signature, _seed, _pub = _signed_bundle(tmp_path)
    manifest_path = tmp_path / "data" / "integrity_manifest.json"

    sig_path = integrity.write_manifest_files(manifest_path, manifest, signature)

    assert manifest_path.is_file()
    assert sig_path == manifest_path.with_name(manifest_path.name + integrity.SIGNATURE_SUFFIX)
    assert sig_path.is_file()
    assert json.loads(manifest_path.read_text(encoding="utf-8")) == manifest
    assert sig_path.read_text(encoding="utf-8").strip() == signature


def test_verify_manifest_flags_modified_file(tmp_path: Path) -> None:
    _, manifest, _signature, _seed, _pub = _signed_bundle(tmp_path)
    (tmp_path / "assets" / "a.bin").write_bytes(b"tampered-content")

    mismatches = integrity.verify_manifest_files(manifest, tmp_path)
    assert mismatches == ["assets/a.bin:modified"]


def test_verify_manifest_flags_missing_file(tmp_path: Path) -> None:
    _, manifest, _signature, _seed, _pub = _signed_bundle(tmp_path)
    (tmp_path / "static" / "b.json").unlink()

    mismatches = integrity.verify_manifest_files(manifest, tmp_path)
    assert mismatches == ["static/b.json:missing"]


def test_manifest_signature_rejects_tampered_manifest(tmp_path: Path) -> None:
    _, manifest, signature, _seed, pub = _signed_bundle(tmp_path)
    modified = dict(manifest)
    modified["files"] = dict(manifest["files"])  # type: ignore[arg-type]
    rel = next(iter(modified["files"]))  # type: ignore[arg-type]
    modified["files"][rel] = "0" * 64  # type: ignore[index]

    assert integrity.verify_manifest_signature(modified, signature, public_keys=(pub,)) is False


def test_manifest_signature_rejects_wrong_signature_and_key(tmp_path: Path) -> None:
    _, manifest, signature, _seed, pub = _signed_bundle(tmp_path)
    other_seed, other_pub = ed25519.generate_keypair()

    assert integrity.verify_manifest_signature(manifest, "00" * 64, public_keys=(pub,)) is False
    assert integrity.verify_manifest_signature(manifest, signature, public_keys=(other_pub,)) is False
    assert integrity.verify_manifest_signature(manifest, other_seed, public_keys=(pub,)) is False


# ---------------------------------------------------------------------------
# Startup integrity
# ---------------------------------------------------------------------------


def test_startup_integrity_skipped_in_source_mode() -> None:
    report = integrity.verify_startup_integrity(frozen=False)
    assert report.status == "skipped"
    assert report.reason == "not_frozen"
    assert report.ok is True


def _prepare_startup_bundle(
    tmp_path: Path,
) -> tuple[Path, Path, Path, tuple[str, ...]]:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    _, manifest, signature, _seed, pub = _signed_bundle(bundle)
    manifest_path = tmp_path / "manifest.json"
    signature_path = tmp_path / "manifest.json.sig"
    integrity.write_manifest_files(manifest_path, manifest, signature)
    return bundle, manifest_path, signature_path, (pub,)


def test_startup_integrity_ok_with_force_and_temporary_bundle(tmp_path: Path) -> None:
    bundle, manifest_path, signature_path, keys = _prepare_startup_bundle(tmp_path)

    report = integrity.verify_startup_integrity(
        frozen=True,
        bundle_root=bundle,
        manifest_path=manifest_path,
        signature_path=signature_path,
        public_keys=keys,
        force=True,
    )

    assert report.status == "ok"
    assert report.reason == "verified"
    assert report.signature_valid is True
    assert report.files_checked == 2
    assert report.mismatches == []
    assert report.ok is True


def test_startup_integrity_unavailable_when_manifest_missing(tmp_path: Path) -> None:
    bundle, _manifest_path, signature_path, keys = _prepare_startup_bundle(tmp_path)
    missing = tmp_path / "nope.json"

    report = integrity.verify_startup_integrity(
        frozen=True,
        bundle_root=bundle,
        manifest_path=missing,
        signature_path=signature_path,
        public_keys=keys,
    )

    assert report.status == "unavailable"
    assert report.reason == "manifest_missing"


def test_startup_integrity_tampered_when_signature_missing(tmp_path: Path) -> None:
    bundle, manifest_path, _signature_path, keys = _prepare_startup_bundle(tmp_path)
    missing_sig = tmp_path / "nope.sig"

    report = integrity.verify_startup_integrity(
        frozen=True,
        bundle_root=bundle,
        manifest_path=manifest_path,
        signature_path=missing_sig,
        public_keys=keys,
    )

    assert report.status == "tampered"
    assert report.reason == "signature_missing"


def test_startup_integrity_tampered_when_signature_invalid(tmp_path: Path) -> None:
    bundle, manifest_path, signature_path, keys = _prepare_startup_bundle(tmp_path)
    signature_path.write_text("11" * 64, encoding="utf-8")

    report = integrity.verify_startup_integrity(
        frozen=True,
        bundle_root=bundle,
        manifest_path=manifest_path,
        signature_path=signature_path,
        public_keys=keys,
    )

    assert report.status == "tampered"
    assert report.reason == "signature_invalid"


def test_startup_integrity_tampered_when_manifest_corrupt(tmp_path: Path) -> None:
    bundle, manifest_path, signature_path, keys = _prepare_startup_bundle(tmp_path)
    manifest_path.write_text("{not-json", encoding="utf-8")

    report = integrity.verify_startup_integrity(
        frozen=True,
        bundle_root=bundle,
        manifest_path=manifest_path,
        signature_path=signature_path,
        public_keys=keys,
    )

    assert report.status == "tampered"
    assert report.reason == "manifest_invalid"


def test_startup_integrity_tampered_when_bundle_file_modified(tmp_path: Path) -> None:
    bundle, manifest_path, signature_path, keys = _prepare_startup_bundle(tmp_path)
    (bundle / "assets" / "a.bin").write_bytes(b"changed-after-signing")

    report = integrity.verify_startup_integrity(
        frozen=True,
        bundle_root=bundle,
        manifest_path=manifest_path,
        signature_path=signature_path,
        public_keys=keys,
    )

    assert report.status == "tampered"
    assert report.reason == "files_modified"
    assert report.mismatches == ["assets/a.bin:modified"]


def test_manifest_rejects_path_traversal_without_reading_outside(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "secret.bin"
    outside_file.write_bytes(b"outside-secret")

    files = _write_bundle(bundle)
    files["../outside/secret.bin"] = _sha256_hex(b"outside-secret")
    manifest: dict[str, object] = {
        "schema": integrity.MANIFEST_SCHEMA,
        "algorithm": "ed25519",
        "version": "v1",
        "created_at": "2026-01-01T00:00:00+00:00",
        "files": files,
    }

    mismatches = integrity.verify_manifest_files(manifest, bundle)  # type: ignore[arg-type]
    # The traversal entry must be rejected as an invalid path, never resolved
    # against the directory outside the bundle root.
    assert any(entry.endswith(":invalid_path") for entry in mismatches)
    assert not any(entry.endswith(":modified") for entry in mismatches)
    assert outside_file.read_bytes() == b"outside-secret"


# ---------------------------------------------------------------------------
# Release file detached signatures
# ---------------------------------------------------------------------------


def test_release_file_signature_round_trip(tmp_path: Path) -> None:
    payload = tmp_path / "LocalAIHub.exe"
    payload.write_bytes(b"MZ" + b"release-binary" * 4)
    seed_hex, pub = ed25519.generate_keypair()

    signature = integrity.sign_release_file(payload, seed_hex)

    assert len(signature) == 128
    assert integrity.verify_release_file_signature(payload, signature, public_keys=(pub,)) is True


def test_release_file_signature_rejects_modified_file(tmp_path: Path) -> None:
    payload = tmp_path / "app.exe"
    payload.write_bytes(b"original")
    seed_hex, pub = ed25519.generate_keypair()
    signature = integrity.sign_release_file(payload, seed_hex)

    payload.write_bytes(b"modified")

    assert integrity.verify_release_file_signature(payload, signature, public_keys=(pub,)) is False


@pytest.mark.parametrize("bad_signature", ["0" * 127, "z" * 128, ""])
def test_release_file_signature_rejects_bad_signature_inputs(tmp_path: Path, bad_signature: str) -> None:
    payload = tmp_path / "app.exe"
    payload.write_bytes(b"binary")
    seed_hex, pub = ed25519.generate_keypair()
    good_sig = integrity.sign_release_file(payload, seed_hex)

    assert integrity.verify_release_file_signature(payload, bad_signature, public_keys=(pub,)) is False
    assert integrity.verify_release_file_signature(payload, good_sig, public_keys=("00" * 32,)) is False


def test_release_file_signature_rejects_missing_file(tmp_path: Path) -> None:
    seed_hex, pub = ed25519.generate_keypair()
    assert integrity.verify_release_file_signature(tmp_path / "absent.exe", "00" * 64, public_keys=(pub,)) is False

    with pytest.raises(IntegrityError, match="不存在"):
        integrity.sign_release_file(tmp_path / "absent.exe", seed_hex)


def test_report_dataclass_flags() -> None:
    ok = IntegrityReport(status="ok", reason="verified", message="")
    skipped = IntegrityReport(status="skipped", reason="not_frozen", message="")
    tampered = IntegrityReport(status="tampered", reason="files_modified", message="")

    assert ok.ok is True and tampered.ok is False and skipped.ok is True
    assert ok.tampered is False and tampered.tampered is True
