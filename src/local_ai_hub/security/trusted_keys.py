"""Embedded trust anchors for release integrity, updates and optional licenses.

Only public keys belong here.  Private signing keys stay in the local
``secrets/`` directory (gitignored) and must never be committed or bundled.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping

RELEASE_KEY_ID = "lah-release-2026-01"
RELEASE_PUBLIC_KEY_HEX = "6101ff5299c7ba20f4350eef6229cffd91d63678aede5fe3a45c20ac1541371c"
RELEASE_PUBLIC_KEYS: tuple[str, ...] = (RELEASE_PUBLIC_KEY_HEX,)

LICENSE_KEY_ID = "lah-license-2026-01"
LICENSE_PUBLIC_KEY_HEX = "7c9e5792afdf9e1c1ffc1e97175dc7b16856b6eae2ccdb805c053cef461d873f"
LICENSE_PUBLIC_KEYS: tuple[str, ...] = (LICENSE_PUBLIC_KEY_HEX,)


def _frozen() -> bool:
    """True when running inside a PyInstaller / frozen distributable bundle."""

    return bool(getattr(sys, "frozen", False))


def _env_keys(name: str, default: tuple[str, ...], env: Mapping[str, str]) -> tuple[str, ...]:
    raw = str(env.get(name) or "").strip()
    if not raw:
        return default
    keys = tuple(item.strip().lower() for item in raw.split(",") if item.strip())
    return keys or default


def release_public_keys(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Return trusted release public keys.

    In source/development mode the environment override
    (``LAH_TRUSTED_RELEASE_KEYS``) stays available for tests and rotation.  In a
    frozen distributable the override is ignored and only the embedded constant
    keys are ever trusted.
    """

    if _frozen():
        return RELEASE_PUBLIC_KEYS
    source = os.environ if env is None else env
    return _env_keys("LAH_TRUSTED_RELEASE_KEYS", RELEASE_PUBLIC_KEYS, source)


def license_public_keys(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Return trusted license public keys (frozen bundles ignore env overrides)."""

    if _frozen():
        return LICENSE_PUBLIC_KEYS
    source = os.environ if env is None else env
    return _env_keys("LAH_TRUSTED_LICENSE_KEYS", LICENSE_PUBLIC_KEYS, source)


__all__ = [
    "LICENSE_KEY_ID",
    "LICENSE_PUBLIC_KEYS",
    "LICENSE_PUBLIC_KEY_HEX",
    "RELEASE_KEY_ID",
    "RELEASE_PUBLIC_KEYS",
    "RELEASE_PUBLIC_KEY_HEX",
    "license_public_keys",
    "release_public_keys",
]
