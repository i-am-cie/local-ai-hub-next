"""Minimal pure-Python Ed25519 (RFC 8032) sign/verify implementation.

Used for offline release signing, integrity manifests, optional update
signatures and optional offline licenses.  Keeping it dependency-free means the
packaged desktop EXE can verify signatures offline without bundling OpenSSL /
cryptography wheels.
"""

from __future__ import annotations

import hashlib
import secrets

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)

Point = tuple[int, int, int, int]
_IDENTITY: Point = (0, 1, 1, 0)


def _recover_x(y: int, sign: int) -> int | None:
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _I % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


def _point_add(p: Point, q: Point) -> Point:
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = 2 * t1 * t2 * _D % _P
    d = 2 * z1 * z2 % _P
    e = b - a
    f = d - c
    g = d + c
    h = b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _point_mul(scalar: int, point: Point) -> Point:
    result = _IDENTITY
    addend = point
    k = scalar
    while k > 0:
        if k & 1:
            result = _point_add(result, addend)
        addend = _point_add(addend, addend)
        k >>= 1
    return result


def _point_compress(point: Point) -> bytes:
    x, y, z, _ = point
    zinv = pow(z, _P - 2, _P)
    x = x * zinv % _P
    y = y * zinv % _P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _point_decompress(data: bytes) -> Point | None:
    if len(data) != 32:
        return None
    raw = int.from_bytes(data, "little")
    sign = raw >> 255
    y = raw & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


def _point_equal(p: Point, q: Point) -> bool:
    return (p[0] * q[2] - q[0] * p[2]) % _P == 0 and (p[1] * q[2] - q[1] * p[2]) % _P == 0


def _base_point() -> Point:
    y = 4 * pow(5, _P - 2, _P) % _P
    x = _recover_x(y, 0)
    if x is None:  # pragma: no cover - mathematical invariant
        raise ValueError("invalid base point")
    return (x, y, 1, x * y % _P)


_B = _base_point()


def generate_keypair() -> tuple[str, str]:
    """Return ``(seed_hex, public_key_hex)`` using a fresh random 32-byte seed."""

    seed = secrets.token_bytes(32)
    return seed.hex(), public_key_from_seed(seed).hex()


def public_key_from_seed(seed: bytes | str) -> bytes:
    seed_bytes = bytes.fromhex(seed) if isinstance(seed, str) else bytes(seed)
    if len(seed_bytes) != 32:
        raise ValueError("Ed25519 seed 必须是 32 字节")
    digest = hashlib.sha512(seed_bytes).digest()
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    return _point_compress(_point_mul(scalar, _B))


def sign(message: bytes, seed: bytes | str) -> bytes:
    """Return a 64-byte Ed25519 signature for ``message``."""

    seed_bytes = bytes.fromhex(seed) if isinstance(seed, str) else bytes(seed)
    if len(seed_bytes) != 32:
        raise ValueError("Ed25519 seed 必须是 32 字节")
    digest = hashlib.sha512(seed_bytes).digest()
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    prefix = digest[32:]
    public = _point_compress(_point_mul(scalar, _B))
    nonce = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _L
    encoded_r = _point_compress(_point_mul(nonce, _B))
    challenge = int.from_bytes(hashlib.sha512(encoded_r + public + message).digest(), "little") % _L
    s = (nonce + challenge * scalar) % _L
    return encoded_r + s.to_bytes(32, "little")


def verify(message: bytes, signature: bytes | str, public_key: bytes | str) -> bool:
    """Return True when ``signature`` is a valid Ed25519 signature for ``message``."""

    try:
        sig_bytes = bytes.fromhex(signature) if isinstance(signature, str) else bytes(signature)
        pub_bytes = bytes.fromhex(public_key) if isinstance(public_key, str) else bytes(public_key)
    except (ValueError, TypeError):
        return False
    if len(sig_bytes) != 64 or len(pub_bytes) != 32:
        return False
    encoded_r = sig_bytes[:32]
    s = int.from_bytes(sig_bytes[32:], "little")
    if s >= _L:
        return False
    a_point = _point_decompress(pub_bytes)
    r_point = _point_decompress(encoded_r)
    if a_point is None or r_point is None:
        return False
    challenge = int.from_bytes(hashlib.sha512(encoded_r + pub_bytes + message).digest(), "little") % _L
    lhs = _point_mul(s, _B)
    rhs = _point_add(r_point, _point_mul(challenge, a_point))
    return _point_equal(lhs, rhs)


__all__ = ["generate_keypair", "public_key_from_seed", "sign", "verify"]
