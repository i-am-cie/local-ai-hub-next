"""Pure-Python reference implementation of the ``_native_core`` contract.

This module mirrors the compiled C++ extension one-to-one: same function
names, same arguments, same labels and error semantics. It is kept as the
portable fallback when the compiled extension cannot be loaded (missing
build tools, ABI mismatch, unsupported platform) and as the oracle the
compiled build is validated against during self-testing.

The contract shared with the native dispatcher (``native.py``) and the
security layer (``security/integrity.py``) is:

* ``sha256_file(path) -> str`` — lowercase hex digest; read failure raises
  :class:`OSError`.
* ``sha256_files(paths, threads=0) -> list[str | None]`` — results stay in
  input order; a path that cannot be opened yields ``None`` instead of
  raising; an empty input yields ``[]``.
* ``verify_manifest_files(root, raw_rels, expected_hashes, threads=0)`` —
  returns a list of ``"<label>:<reason>"`` mismatches; consistent files
  produce no entry. ``threads`` is ignored here (serial by definition).
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

_CHUNK_SIZE = 1024 * 1024

__all__ = ["sha256_file", "sha256_files", "verify_manifest_files"]


def _normalize_rel(raw: str) -> str | None:
    """Return the normalized relative POSIX path, or ``None`` if invalid.

    Rules match ``security.integrity.normalize_relative_path`` exactly:
    backslashes become forward slashes, surrounding whitespace is stripped,
    an empty result, a leading ``/`` or a drive ``:`` reject the entry;
    empty segments and ``.`` segments are dropped; a ``..`` segment rejects
    the entry.
    """

    raw = str(raw or "").replace("\\", "/").strip()
    if not raw or raw.startswith("/") or ":" in raw:
        return None
    parts = [part for part in raw.split("/") if part not in {"", "."}]
    if not parts or any(part == ".." for part in parts):
        return None
    return "/".join(parts)


def _safe_join(root: Path, rel: str) -> Path:
    """Join ``rel`` under ``root`` and reject anything that escapes it.

    Symlinks / junctions are followed by :meth:`Path.resolve` just like the
    security layer's ``_safe_join``; a resolved candidate outside the
    resolved root raises :class:`ValueError`.
    """

    root_resolved = root.resolve()
    candidate = (root_resolved / rel).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError(f"manifest path escapes root: {rel!r}") from exc
    return candidate


def sha256_file(path: Path | str) -> str:
    """Return the lowercase SHA-256 hex digest of ``path``."""

    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def sha256_files(paths: Any, threads: int = 0) -> list[str | None]:
    """Hash every path in order; unreadable paths yield ``None``."""

    results: list[str | None] = []
    for path in paths:
        try:
            results.append(sha256_file(path))
        except OSError:
            results.append(None)
    return results


def verify_manifest_files(
    root: Path | str,
    raw_rels: Any,
    expected_hashes: Any,
    threads: int = 0,
) -> list[str]:
    """Verify ``expected_hashes`` against files under ``root``.

    ``raw_rels`` and ``expected_hashes`` are paired by position. Invalid
    paths, missing entries, unreadable files and modified files are reported
    with the same labels used by the security layer; consistent files are
    omitted.
    """

    root_path = Path(root)
    mismatches: list[str] = []
    for raw_rel, expected in zip(raw_rels, expected_hashes, strict=False):
        rel = _normalize_rel(str(raw_rel))
        if rel is None:
            mismatches.append(f"{raw_rel}:invalid_path")
            continue
        try:
            target = _safe_join(root_path, rel)
        except (OSError, ValueError):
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
        expected_norm = str(expected or "").strip().lower()
        if actual != expected_norm:
            mismatches.append(f"{rel}:modified")
    return mismatches
