"""Small filesystem helpers shared by the service layer."""

from __future__ import annotations

import contextlib
import json
import os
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


def atomic_write_text(path: Path | str, text: str, mode: int | None = None) -> Path:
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
        _replace_with_retry(tmp_path, target)
        _fsync_dir(target.parent)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    return target


def atomic_write_json(path: Path | str, data: Any, mode: int | None = None) -> Path:
    return atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2), mode=mode)
