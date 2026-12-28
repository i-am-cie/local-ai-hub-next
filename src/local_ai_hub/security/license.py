"""Optional offline license tokens (Ed25519 signed, machine binding optional).

The app is install-and-use by default: ``LAH_LICENSE_REQUIRED`` is off unless an
operator explicitly enables it.  Licenses are issued offline by the local
``scripts/license_tool.py`` CLI; no online activation server is required.
"""

from __future__ import annotations

import base64
import json
import os
import platform
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from . import ed25519
from .trusted_keys import license_public_keys

LICENSE_TOKEN_PREFIX = "LAH1"
_TRUTHY = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class LicenseReport:
    valid: bool
    required: bool
    reason: str
    message: str
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in _TRUTHY


def canonical_payload_bytes(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padded = text + "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def issue_license(payload: Mapping[str, Any], private_key_seed: str) -> str:
    """Create ``LAH1.<payload>.<signature>`` from a payload mapping."""

    data = dict(payload)
    data.setdefault("schema", 1)
    canonical = canonical_payload_bytes(data)
    signature_hex = ed25519.sign(canonical, private_key_seed).hex()
    return f"{LICENSE_TOKEN_PREFIX}.{_b64url_encode(canonical)}.{signature_hex}"


def _parse_time(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def verify_license_token(
    token: str,
    *,
    public_keys: Sequence[str] | None = None,
    machine_id: str | None = None,
    now: datetime | None = None,
    fingerprint_func: Callable[[], str] | None = None,
) -> LicenseReport:
    """Verify signature, expiry and optional machine binding of a license token."""

    raw = str(token or "").strip()
    parts = raw.split(".")
    if len(parts) != 3 or parts[0] != LICENSE_TOKEN_PREFIX:
        return LicenseReport(False, False, "invalid_format", "离线授权码格式非法（应以 LAH1. 开头）")
    try:
        payload_bytes = _b64url_decode(parts[1])
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return LicenseReport(False, False, "invalid_payload", "离线授权码内容无法解析")
    if not isinstance(payload, dict):
        return LicenseReport(False, False, "invalid_payload", "离线授权码内容不是对象")
    keys = tuple(public_keys) if public_keys is not None else license_public_keys()
    signature_hex = parts[2].strip().lower()
    if not keys or not any(ed25519.verify(payload_bytes, signature_hex, key) for key in keys if key):
        return LicenseReport(False, False, "invalid_signature", "离线授权码签名校验失败，授权无效")
    if payload.get("schema") != 1:
        return LicenseReport(False, False, "invalid_payload", "离线授权码 schema 版本不受支持", payload)
    expires_at = payload.get("expires_at")
    if expires_at:
        dt = _parse_time(expires_at)
        if dt is None:
            return LicenseReport(False, False, "invalid_payload", "离线授权码过期时间格式非法", payload)
        current = datetime.now(UTC) if now is None else (now if now.tzinfo else now.replace(tzinfo=UTC)).astimezone(UTC)
        if current > dt:
            return LicenseReport(False, False, "expired", f"离线授权已于 {dt.isoformat()} 过期", payload)
    bound = str(payload.get("machine_id") or "").strip().lower()
    if bound:
        supplied = machine_id.strip().lower() if machine_id else ""
        actual = supplied or (fingerprint_func or machine_fingerprint)().strip().lower()
        if actual != bound:
            return LicenseReport(False, False, "machine_mismatch", "离线授权码与当前电脑指纹不匹配", payload)
    return LicenseReport(True, False, "ok", "离线授权码校验通过", payload)


def machine_fingerprint() -> str:
    """Stable-ish per-machine fingerprint used only when binding is opted in."""

    guid = ""
    try:
        if platform.system() == "Windows":
            import winreg

            registry = cast(Any, winreg)
            with registry.OpenKey(registry.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
                value, _kind = registry.QueryValueEx(key, "MachineGuid")
                guid = str(value or "").strip()
    except Exception:  # noqa: BLE001
        guid = ""
    material = f"lah-machine-v1:{guid or platform.node()}:{uuid.getnode()}"
    import hashlib

    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]


def license_required(env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    return _truthy(source.get("LAH_LICENSE_REQUIRED"))


def default_license_file() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "LocalAIHub" / "license.token"


def enforce_optional_license(
    token: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    token_path: Path | None = None,
    public_keys: Sequence[str] | None = None,
    machine_id: str | None = None,
    now: datetime | None = None,
    fingerprint_func: Callable[[], str] | None = None,
) -> LicenseReport:
    """Return a valid report unless an operator explicitly enabled licensing."""

    source = os.environ if env is None else env
    if not license_required(source):
        return LicenseReport(True, False, "not_required", "未启用离线授权要求（默认安装即用，不绑定硬件）")
    resolved = str(token if token is not None else source.get("LAH_LICENSE_TOKEN") or "").strip()
    if not resolved:
        path = token_path or default_license_file()
        try:
            if path.is_file():
                resolved = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            resolved = ""
    if not resolved:
        return LicenseReport(False, True, "missing_token", "已启用离线授权，但未找到授权码")
    report = verify_license_token(
        resolved,
        public_keys=public_keys,
        machine_id=machine_id,
        now=now,
        fingerprint_func=fingerprint_func,
    )
    return LicenseReport(report.valid, True, report.reason, report.message, report.payload)


__all__ = [
    "LICENSE_TOKEN_PREFIX",
    "LicenseReport",
    "canonical_payload_bytes",
    "default_license_file",
    "enforce_optional_license",
    "issue_license",
    "license_required",
    "machine_fingerprint",
    "verify_license_token",
]
