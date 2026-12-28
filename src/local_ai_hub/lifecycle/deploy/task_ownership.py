"""Cross-process task / model ownership via OS file locks.

Rationale
---------
The deployment database can be shared by several processes at the same time
(second desktop window, default serve, stdio/MCP bridge, CLI). Persisted
``queued``/``running`` records alone cannot tell whether a live owner still runs
the task, and in-process dictionaries are invisible to other processes. This
module owns the cross-process mutual exclusion:

* One lock file per deployment (``dep-<id>.lock``) and per model
  (``model-<model_id>.lock``), stored under ``<data_dir>/locks/`` so cleanup
  routines that only touch ``work_dir`` can never sweep them away.
* Locking uses the OS-level advisory lock: ``msvcrt`` on Windows, ``fcntl`` on
  POSIX. The kernel releases the lock automatically when the owning process
  dies or the handle closes, so a crashed owner cannot keep a stale lease.
* Acquisition is non-blocking: if the lock is held elsewhere the caller gets
  ``None`` instead of waiting, and must treat the task/model as busy.

Legacy databases (records without any lease metadata or lock file) are handled
naturally: a free lock means the previous owner is gone and the record is a
recoverable orphan.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

IS_WINDOWS = os.name == "nt"

if IS_WINDOWS:
    import msvcrt  # type: ignore[import-not-found]
else:
    import fcntl  # type: ignore[import-not-found]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _safe_name(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in str(name))


@dataclass
class TaskLock:
    """Held ownership of one deployment or one model.

    The lock is released idempotently; closing the handle also releases the OS
    lock as a backstop (process crash / unexpected shutdown).
    """

    owner_tag: str
    lock_path: Path
    _fh: Any
    _manager: OwnershipManager
    _released: bool = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            self._manager._unlock(self._fh)
        finally:
            with contextlib.suppress(OSError):
                self._fh.close()

    def __enter__(self) -> TaskLock:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.release()


class OwnershipManager:
    """Acquire and probe per-deployment and per-model file locks."""

    def __init__(self, data_dir: Path | str):
        self._locks_dir = Path(data_dir) / "locks"
        self._locks_dir.mkdir(parents=True, exist_ok=True)
        host = socket.gethostname() or "localhost"
        self._owner_tag = f"{os.getpid()}@{host}"

    @property
    def owner_tag(self) -> str:
        return self._owner_tag

    # ------------------------------------------------------------ internal
    def _path(self, kind: str, key: str) -> Path:
        return self._locks_dir / f"{kind}-{_safe_name(key)}.lock"

    @staticmethod
    def _try_lock(fh: Any) -> bool:
        """Non-blocking exclusive lock; True when acquired, False when busy."""
        if IS_WINDOWS:
            fh.seek(0)
            try:
                # Non-blocking exclusive lock over the first byte of the file.
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                return False
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    @staticmethod
    def _unlock(fh: Any) -> None:
        if IS_WINDOWS:
            fh.seek(0)
            with contextlib.suppress(OSError):
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            with contextlib.suppress(OSError):
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def _acquire(self, kind: str, key: str, owner_tag: str | None) -> TaskLock | None:
        path = self._path(kind, key)
        try:
            fh = open(path, "a+", encoding="utf-8")  # noqa: SIM115 - handle outlives call
        except OSError:
            return None
        if not self._try_lock(fh):
            fh.close()
            return None
        try:
            fh.seek(0)
            fh.truncate()
            meta = {
                "key": key,
                "owner": owner_tag or self._owner_tag,
                "pid": os.getpid(),
                "host": socket.gethostname() or "localhost",
                "acquired_at": _now(),
            }
            fh.write(json.dumps(meta, ensure_ascii=False))
            fh.flush()
        except OSError:
            self._unlock(fh)
            fh.close()
            return None
        return TaskLock(
            owner_tag=owner_tag or self._owner_tag,
            lock_path=path,
            _fh=fh,
            _manager=self,
        )

    # ------------------------------------------------------------ public API
    def acquire_deployment(self, dep_id: str, owner_tag: str | None = None) -> TaskLock | None:
        """Try to take exclusive ownership of one deployment.

        Returns the held lock, or ``None`` when another live owner already
        holds it (or the lock could not be created).
        """

        return self._acquire("dep", dep_id, owner_tag)

    def acquire_model(self, model_id: str, owner_tag: str | None = None) -> TaskLock | None:
        """Try to take the model-level deployment mutex."""

        return self._acquire("model", model_id, owner_tag)

    def is_deployment_held(self, dep_id: str) -> bool:
        """Whether a deployment lock is held by another live owner.

        A free lock is probed and released immediately; this does not claim
        ownership. Returns ``False`` when the lock file cannot be opened
        (treated as free rather than failing the whole reconciliation).
        """

        return self._is_held("dep", dep_id)

    def is_model_held(self, model_id: str) -> bool:
        return self._is_held("model", model_id)

    def _is_held(self, kind: str, key: str) -> bool:
        path = self._path(kind, key)
        try:
            fh = open(path, "a+", encoding="utf-8")  # noqa: SIM115 - probe handle
        except OSError:
            return False
        try:
            return not self._try_lock(fh)
        finally:
            self._unlock(fh)
            fh.close()
