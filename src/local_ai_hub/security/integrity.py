"""Offline integrity manifests, Ed25519 signatures and startup verification.

Design boundaries (see SECURITY.md):
* Signatures raise the cost of tampering; no client-side check is unbreakable.
* The release public key is embedded; private keys never ship with the app.
* Source/dev runs skip strict startup verification so tests and developers are
  not blocked; frozen release builds verify bundled files before the UI starts.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import ed25519
from .trusted_keys import release_public_keys

logger = logging.getLogger("local_ai_hub.security.integrity")

MANIFEST_SCHEMA = 1
MANIFEST_FILENAME = "integrity_manifest.json"
SIGNATURE_SUFFIX = ".sig"
SIGNATURE_DOMAIN = b"lah-release-sha256-v1:"
MAX_MANIFEST_BYTES = 1024 * 1024


class IntegrityError(ValueError):
    """Raised when a manifest or signature cannot be built or parsed."""


@dataclass(frozen=True)
class IntegrityReport:
    status: str  # ok | skipped | unavailable | tampered
    reason: str
    message: str
    manifest_version: str = ""
    files_checked: int = 0
    mismatches: list[str] = field(default_factory=list)
    signature_valid: bool = False
    bundle_root: str = ""

    @property
    def tampered(self) -> bool:
        return self.status == "tampered"

    @property
    def ok(self) -> bool:
        return self.status in {"ok", "skipped"}

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["ok"] = self.ok
        data["tampered"] = self.tampered
        return data


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def canonical_manifest_bytes(manifest: Mapping[str, Any]) -> bytes:
    return json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def normalize_relative_path(value: str) -> str:
    raw = str(value or "").replace("\\", "/").strip()
    if not raw or raw.startswith("/") or ":" in raw:
        raise IntegrityError(f"非法清单路径：{value!r}")
    parts = [p for p in raw.split("/") if p not in {"", "."}]
    if not parts or any(p == ".." for p in parts):
        raise IntegrityError(f"非法清单路径：{value!r}")
    return "/".join(parts)


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def build_manifest(
    files: Mapping[str, str] | Iterable[str],
    *,
    version: str,
    root: Path | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Build a deterministic manifest mapping relative POSIX paths to SHA-256."""

    entries: dict[str, str] = {}
    if isinstance(files, Mapping):
        for raw_path, raw_hash in files.items():
            rel = normalize_relative_path(raw_path)
            value = str(raw_hash or "").strip().lower()
            if len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value):
                raise IntegrityError(f"非法 SHA-256：{raw_path!r}")
            entries[rel] = value
    else:
        if root is None:
            raise IntegrityError("按路径清单生成 manifest 时必须提供 root")
        for raw_path in files:
            rel = normalize_relative_path(raw_path)
            target = _safe_join(root, rel)
            if not target.is_file():
                raise IntegrityError(f"待签名文件不存在：{rel}")
            entries[rel] = sha256_file(target)
    if not entries:
        raise IntegrityError("完整性清单不能为空")
    return {
        "schema": MANIFEST_SCHEMA,
        "algorithm": "ed25519",
        "version": str(version).strip(),
        "created_at": created_at or _now_iso(),
        "files": dict(sorted(entries.items())),
    }


def _safe_join(root: Path, rel: str) -> Path:
    normalized = normalize_relative_path(rel)
    root_resolved = root.resolve()
    candidate = (root_resolved / normalized).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise IntegrityError(f"清单路径越界：{rel!r}") from exc
    return candidate


def verify_manifest_signature(
    manifest: Mapping[str, Any] | bytes,
    signature_hex: str,
    *,
    public_keys: Sequence[str] | None = None,
) -> bool:
    payload = manifest if isinstance(manifest, bytes) else canonical_manifest_bytes(manifest)
    sig = str(signature_hex or "").strip().lower()
    if len(sig) != 128:
        return False
    keys = tuple(public_keys) if public_keys is not None else release_public_keys()
    return any(ed25519.verify(payload, sig, key) for key in keys if key)


def verify_manifest_files(manifest: Mapping[str, Any], root: Path) -> list[str]:
    files = manifest.get("files")
    if not isinstance(files, Mapping) or not files:
        return ["<manifest:empty>"]
    mismatches: list[str] = []
    for raw_rel, expected in files.items():
        try:
            rel = normalize_relative_path(str(raw_rel))
            target = _safe_join(root, rel)
        except IntegrityError:
            mismatches.append(f"{raw_rel}:invalid_path")
            continue
        if not target.is_file():
            mismatches.append(f"{rel}:missing")
            continue
        try:
            actual = sha256_file(target)
        except OSError:
            mismatches.append(f"{rel}:unreadable")
            continue
        if actual != str(expected or "").strip().lower():
            mismatches.append(f"{rel}:modified")
    return mismatches


def create_signed_manifest(
    root: Path,
    files: Mapping[str, str] | Iterable[str],
    *,
    version: str,
    private_key_seed: str,
    created_at: str | None = None,
) -> tuple[dict[str, Any], str]:
    manifest = build_manifest(files, version=version, root=root, created_at=created_at)
    signature = ed25519.sign(canonical_manifest_bytes(manifest), private_key_seed).hex()
    return manifest, signature


def load_manifest(manifest_path: Path) -> dict[str, Any]:
    try:
        raw = manifest_path.read_bytes()
    except OSError as exc:
        raise IntegrityError(f"无法读取完整性清单：{exc}") from exc
    if len(raw) > MAX_MANIFEST_BYTES:
        raise IntegrityError("完整性清单过大")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IntegrityError(f"完整性清单格式非法：{exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != MANIFEST_SCHEMA:
        raise IntegrityError("完整性清单 schema 不受支持")
    files = data.get("files")
    if data.get("algorithm") != "ed25519" or not isinstance(files, dict) or not files:
        raise IntegrityError("完整性清单字段不完整")
    for raw_path, raw_hash in files.items():
        if not isinstance(raw_path, str) or not isinstance(raw_hash, str):
            raise IntegrityError("完整性清单条目类型非法")
        value = raw_hash.strip().lower()
        if len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value):
            raise IntegrityError(f"完整性清单文件哈希非法：{raw_path!r}")
    return data


def _package_data_dir() -> Path:
    # In frozen PyInstaller builds the compiled native module may keep its
    # original source path in __file__, so prefer the extraction directory.
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(str(meipass)).resolve() / "local_ai_hub" / "data"
    # src/local_ai_hub/security/integrity.py -> local_ai_hub/data
    return Path(__file__).resolve().parent.parent / "data"


def _default_bundle_root(frozen: bool) -> Path:
    if frozen and getattr(sys, "frozen", False):
        exe_parent = Path(sys.executable).resolve().parent
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            bundle = Path(str(meipass)).resolve()
            # onedir (PyInstaller 6): sys.executable is <root>\LocalAIHub.exe
            # and sys._MEIPASS is <root>\_internal. Manifest paths are relative
            # to the installation root so the EXE itself can be covered too.
            if bundle == (exe_parent / "_internal").resolve() or bundle.parent == exe_parent:
                return exe_parent
            return bundle
        return exe_parent
    if frozen and hasattr(sys, "_MEIPASS"):
        return Path(str(sys._MEIPASS)).resolve()
    return Path(__file__).resolve().parent.parent.parent


def verify_startup_integrity(
    *,
    frozen: bool | None = None,
    bundle_root: Path | None = None,
    manifest_path: Path | None = None,
    signature_path: Path | None = None,
    public_keys: Sequence[str] | None = None,
    force: bool = False,
) -> IntegrityReport:
    """Verify the embedded manifest signature and bundled critical file hashes."""

    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    if not is_frozen and not force:
        return IntegrityReport(
            status="skipped",
            reason="not_frozen",
            message="源码运行模式：跳过启动完整性校验（打包版默认启用）",
        )
    root = (bundle_root or _default_bundle_root(is_frozen)).resolve()
    manifest_file = manifest_path or (_package_data_dir() / MANIFEST_FILENAME)
    sig_file = signature_path or manifest_file.with_name(manifest_file.name + SIGNATURE_SUFFIX)
    if not manifest_file.is_file():
        return IntegrityReport(
            status="unavailable",
            reason="manifest_missing",
            message="未找到完整性清单：已按未签名构建降级运行，建议使用官方 Release 安装包",
            bundle_root=str(root),
        )
    keys = tuple(public_keys) if public_keys is not None else release_public_keys()
    if not keys:
        return IntegrityReport(
            status="unavailable",
            reason="no_trusted_key",
            message="未配置受信任的公钥：无法校验安装包完整性，已降级运行",
            bundle_root=str(root),
        )
    try:
        manifest = load_manifest(manifest_file)
    except IntegrityError as exc:
        return IntegrityReport(
            status="tampered",
            reason="manifest_invalid",
            message=f"安装文件完整性清单损坏（{exc}）；请从官方 Release 重新下载，在线更新已停用",
            bundle_root=str(root),
        )
    version = str(manifest.get("version") or "")
    signature_hex = sig_file.read_text(encoding="utf-8", errors="replace").strip() if sig_file.is_file() else ""
    if not signature_hex:
        return IntegrityReport(
            status="tampered",
            reason="signature_missing",
            message="安装文件缺少完整性签名；请从官方 Release 重新下载，在线更新已停用",
            manifest_version=version,
            bundle_root=str(root),
        )
    payload = canonical_manifest_bytes(manifest)
    if not verify_manifest_signature(payload, signature_hex, public_keys=keys):
        return IntegrityReport(
            status="tampered",
            reason="signature_invalid",
            message="安装文件完整性签名校验失败，可能被篡改；请从官方 Release 重新下载，在线更新已停用",
            manifest_version=version,
            bundle_root=str(root),
        )
    mismatches = verify_manifest_files(manifest, root)
    files_checked = len(manifest.get("files", {}))
    if mismatches:
        preview = "、".join(mismatches[:5])
        return IntegrityReport(
            status="tampered",
            reason="files_modified",
            message=f"关键安装文件校验失败（{preview}）；可能被篡改，请重新下载官方安装包，在线更新已停用",
            manifest_version=version,
            files_checked=files_checked,
            mismatches=mismatches,
            signature_valid=True,
            bundle_root=str(root),
        )
    return IntegrityReport(
        status="ok",
        reason="verified",
        message=f"安装文件完整性校验通过（{files_checked} 个关键文件）",
        manifest_version=version,
        files_checked=files_checked,
        signature_valid=True,
        bundle_root=str(root),
    )


def _release_digest_payload(path: Path) -> bytes:
    return SIGNATURE_DOMAIN + sha256_file(path).encode("ascii")


def _release_bytes_payload(data: bytes) -> bytes:
    return SIGNATURE_DOMAIN + hashlib.sha256(data).hexdigest().encode("ascii")


def sign_release_bytes(data: bytes, private_key_seed: str) -> str:
    """Return the Ed25519 signature (hex) for an arbitrary release payload (e.g. latest.json)."""

    return ed25519.sign(_release_bytes_payload(data), private_key_seed).hex()


def verify_release_bytes_signature(
    data: bytes,
    signature_hex: str | bytes,
    *,
    public_keys: Sequence[str] | None = None,
) -> bool:
    """Verify a detached signature produced by :func:`sign_release_bytes`."""

    sig = signature_hex.decode("ascii", errors="ignore") if isinstance(signature_hex, bytes) else str(signature_hex)
    sig = sig.strip().lower()
    if len(sig) != 128 or any(ch not in "0123456789abcdef" for ch in sig):
        return False
    keys = tuple(public_keys) if public_keys is not None else release_public_keys()
    payload = _release_bytes_payload(data)
    return any(ed25519.verify(payload, sig, key) for key in keys if key)


def sign_release_file(path: Path, private_key_seed: str) -> str:
    """Return the Ed25519 signature (hex) for a release executable."""

    if not path.is_file():
        raise IntegrityError(f"待签名文件不存在：{path}")
    return ed25519.sign(_release_digest_payload(path), private_key_seed).hex()


def verify_release_file_signature(
    path: Path,
    signature_hex: str | bytes,
    *,
    public_keys: Sequence[str] | None = None,
) -> bool:
    """Verify a detached ``.exe.sig`` against the exe's SHA-256 digest."""

    if not path.is_file():
        return False
    sig = signature_hex.decode("ascii", errors="ignore") if isinstance(signature_hex, bytes) else str(signature_hex)
    sig = sig.strip().lower()
    if len(sig) != 128 or any(ch not in "0123456789abcdef" for ch in sig):
        return False
    keys = tuple(public_keys) if public_keys is not None else release_public_keys()
    payload = _release_digest_payload(path)
    return any(ed25519.verify(payload, sig, key) for key in keys if key)


def write_manifest_files(manifest_path: Path, manifest: Mapping[str, Any], signature_hex: str) -> Path:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    sig_path = manifest_path.with_name(manifest_path.name + SIGNATURE_SUFFIX)
    sig_path.write_text(signature_hex.strip().lower() + "\n", encoding="utf-8")
    return sig_path


__all__ = [
    "IntegrityError",
    "IntegrityReport",
    "MANIFEST_FILENAME",
    "MANIFEST_SCHEMA",
    "SIGNATURE_SUFFIX",
    "build_manifest",
    "canonical_manifest_bytes",
    "create_signed_manifest",
    "load_manifest",
    "normalize_relative_path",
    "sha256_file",
    "sign_release_bytes",
    "sign_release_file",
    "verify_manifest_files",
    "verify_manifest_signature",
    "verify_release_bytes_signature",
    "verify_release_file_signature",
    "verify_startup_integrity",
    "write_manifest_files",
]
