"""Small filesystem helpers shared by the service layer."""

from __future__ import annotations

import contextlib
import getpass
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

REPLACE_RETRIES = 4
REPLACE_BACKOFF_SECONDS = 0.05


def _fsync_dir(path: Path) -> None:
    """Best-effort directory fsync so the rename survives a crash on POSIX."""

    if os.name == "nt":
        return
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _replace_with_retry(tmp_path: Path, target: Path) -> None:
    """Replace ``target``; retry briefly when Windows AV/indexers hold a lock."""

    for attempt in range(REPLACE_RETRIES):
        try:
            os.replace(tmp_path, target)
            return
        except PermissionError:
            if attempt == REPLACE_RETRIES - 1:
                raise
            time.sleep(REPLACE_BACKOFF_SECONDS * (attempt + 1))


def apply_private_permissions(path: Path | str) -> bool:
    """Restrict a credential-bearing file to the current user (best effort).

    Windows: ``icacls /inheritance:r`` removes inherited ACEs and grants only
    the current user, SYSTEM and Administrators. POSIX: chmod 0600.
    Never raises; returns True when the restriction was applied.
    """

    target = Path(path)
    if not target.exists():
        return False
    if os.name != "nt":
        try:
            os.chmod(target, 0o600)
            return True
        except OSError:
            return False
    user = (os.environ.get("USERNAME") or "").strip() or getpass.getuser()
    if not user:
        return False
    args = [
        "icacls",
        str(target),
        "/inheritance:r",
        "/grant:r",
        f"{user}:F",
        "*S-1-5-18:F",
        "*S-1-5-32-544:F",
    ]
    try:
        from local_ai_hub.winproc import hidden_subprocess_kwargs

        result = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
            **hidden_subprocess_kwargs(),
        )
        return result.returncode == 0
    except Exception:  # noqa: BLE001 - ACL hardening is best-effort
        return False


def atomic_write_text(path: Path | str, text: str, mode: int | None = None, *, private: bool = False) -> Path:
    """Write ``text`` atomically: temp file in the same directory + ``os.replace``.

    A crash or power loss can never leave a half-written JSON document at the
    destination. When ``mode`` is provided the final file is chmod-ed (best
    effort on platforms that do not support POSIX permissions).
    """

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            with contextlib.suppress(OSError):
                os.chmod(tmp_path, mode)
        if private:
            apply_private_permissions(tmp_path)
        _replace_with_retry(tmp_path, target)
        if private:
            apply_private_permissions(target)
        _fsync_dir(target.parent)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    return target


def atomic_write_json(path: Path | str, data: Any, mode: int | None = None, *, private: bool = False) -> Path:
    return atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2), mode=mode, private=private)


def mask_secret(value: Any) -> str:
    """Return a safe display hint: set indicator + last four characters."""

    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 4:
        return "••••"
    return f"••••{text[-4:]}"


_SECRET_ENV_KEY_RE = None


def is_secret_key(key: Any) -> bool:
    """Whether a config/env key name looks like a credential."""

    lowered = str(key or "").strip().lower()
    if not lowered:
        return False
    if lowered in {
        "api_key",
        "apikey",
        "token",
        "access_key",
        "auth_token",
        "client_secret",
        "secret_key",
        "password",
        "passwd",
        "authorization",
        "cookie",
    }:
        return True
    if lowered.endswith(("_token", "_secret", "_password", "_passwd", "_api_key", "_apikey")):
        return True
    return any(part in lowered for part in ("password", "secret", "token", "api_key", "apikey", "private_key"))


def mask_env(env: Any) -> dict[str, str]:
    """Mask values of secret-looking environment variables for API/UI display."""

    if not isinstance(env, dict):
        return {}
    masked: dict[str, str] = {}
    for raw_key, raw_value in env.items():
        key = str(raw_key)
        value = str(raw_value if raw_value is not None else "")
        masked[key] = mask_secret(value) if is_secret_key(key) else value
    return masked


def redact_url_userinfo(value: str) -> str:
    """Replace credentials embedded in URL userinfo (``scheme://user:pass@host``)."""

    import re

    return re.sub(r"(?i)([a-z][a-z0-9+.\-]*://)([^/@\s]+)@", r"\1***@", str(value or ""))
