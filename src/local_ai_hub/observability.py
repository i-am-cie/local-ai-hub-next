"""File logging, startup banner and safe log tailing for diagnostics.

Everything here is standard-library only and fails soft:

- File-log setup never raises: a missing/unwritable directory or a disk error
  returns ``None`` and logging stays on stderr (or no-op).
- The rotating handler is attached to the ``local_ai_hub`` logger and reuses
  the package log format plus the :class:`SensitiveQueryFilter` so tokens /
  API keys in query strings are masked before they reach the file.
- ``tail_log_file`` / ``collect_log_tails`` read only the tail of a log with
  hard size/line limits and tolerate missing files and bad encodings. They are
  standalone helpers for crash diagnostics and (later) a diagnostics page; no
  REST service is coupled here.
"""

from __future__ import annotations

import logging
import os
import platform
import re
import sys
import threading
from collections.abc import Sequence
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from .config import APP_NAME, APP_VERSION, LOG_FORMAT, SensitiveQueryFilter, is_frozen

LOGGER_NAME = "local_ai_hub"

_DEFAULT_MAX_BYTES = 2 * 1024 * 1024
_DEFAULT_BACKUP_COUNT = 3
_TAIL_LINE_CAP = 4096

# ``--api-key=secret`` / ``--token secret`` style names that carry credentials.
_SECRET_KEY_RE = re.compile(r"^(?:-{1,2})(token|access_token|api[_-]?key|key|auth|secret|password)$", re.IGNORECASE)
_PLAIN_SECRET_KEY_RE = re.compile(r"^(token|access_token|api_key|api-key|key|auth|secret|password)$", re.IGNORECASE)

# Bare ``token=value`` / ``api_key=value`` pairs inside a log message or arg.
_SENSITIVE_KV_RE = re.compile(
    r"\b(token|access_token|api_key|api-key|key|auth|secret|password)=([^\s&\"']+)",
    re.IGNORECASE,
)


class _SensitiveLogFilter(logging.Filter):
    """Mask credential-like key=value pairs in messages and format args."""

    @staticmethod
    def _mask(value: str) -> str:
        return _SENSITIVE_KV_RE.sub(r"\1=***", value)

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._mask(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(self._mask(arg) if isinstance(arg, str) else arg for arg in record.args)
        return True


_registry: dict[Path, RotatingFileHandler] = {}
_registry_lock = threading.Lock()


def _resolve_level(level: str | int | None) -> int:
    raw: str | int = os.environ.get("LAH_LOG_LEVEL") or "INFO" if level is None else level
    if isinstance(raw, str):
        numeric = getattr(logging, raw.strip().upper(), None)
        if isinstance(numeric, int) and not isinstance(numeric, bool):
            return numeric
        return logging.INFO
    return int(raw)


def _existing_handler(logger: logging.Logger, target: Path) -> RotatingFileHandler | None:
    target_resolved = str(target.resolve(strict=False))
    for handler in logger.handlers:
        if isinstance(handler, RotatingFileHandler):
            base = getattr(handler, "baseFilename", None)
            if base is not None and str(Path(str(base)).resolve(strict=False)) == target_resolved:
                return handler
    return None


def setup_file_logging(
    log_dir: Path | str,
    *,
    filename: str = "app.log",
    level: str | int | None = None,
    max_bytes: int = _DEFAULT_MAX_BYTES,
    backup_count: int = _DEFAULT_BACKUP_COUNT,
) -> Path | None:
    """Attach a rotating UTF-8 file handler to the ``local_ai_hub`` logger.

    Idempotent: calling again with the same log directory/filename does not
    attach a second handler. Returns the resolved log file path, or ``None``
    when the file could not be created (the caller keeps stderr logging).
    """

    target = Path(log_dir) / filename
    resolved = target.resolve(strict=False)
    logger = logging.getLogger(LOGGER_NAME)

    with _registry_lock:
        existing = _existing_handler(logger, resolved)
        if existing is not None:
            _registry[resolved] = existing
            return resolved
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                resolved,
                maxBytes=max_bytes,
                backupCount=backup_count,
                encoding="utf-8",
                delay=True,
            )
            handler.setFormatter(logging.Formatter(LOG_FORMAT))
            handler.addFilter(SensitiveQueryFilter())
            handler.addFilter(_SensitiveLogFilter())
            if level is not None:
                handler.setLevel(_resolve_level(level))
            logger.addHandler(handler)
            logger.setLevel(_resolve_level(level))
            _registry[resolved] = handler
        except OSError:
            return None
    return resolved


def detach_file_logging(path: Path | str | None = None) -> None:
    """Remove file handler(s) attached by :func:`setup_file_logging`.

    Pass a path to detach one file, or ``None`` to detach all. Intended for
    test teardown so handlers do not leak between pytest sessions.
    """

    logger = logging.getLogger(LOGGER_NAME)
    with _registry_lock:
        if path is None:
            items: list[tuple[Path, RotatingFileHandler | None]] = list(_registry.items())
        else:
            resolved = Path(path).resolve(strict=False)
            items = [(resolved, _registry.get(resolved))]
        for resolved, handler in items:
            if handler is not None:
                if handler in logger.handlers:
                    logger.removeHandler(handler)
                handler.close()
            _registry.pop(resolved, None)


# ---------------------------------------------------------------------------
# Startup banner
# ---------------------------------------------------------------------------


def _sanitize_token(token: str) -> str:
    if "=" in token:
        key, _value = token.split("=", 1)
        if _SECRET_KEY_RE.match(key) or _PLAIN_SECRET_KEY_RE.match(key.lstrip("-")):
            return f"{key}=***"
    return token


def _sanitize_argv(argv: Sequence[str] | None) -> list[str]:
    if not argv:
        return []
    cleaned: list[str] = []
    pending_secret = False
    for token in argv:
        if pending_secret:
            cleaned.append("***")
            pending_secret = False
            continue
        if "=" in token:
            cleaned.append(_sanitize_token(token))
            continue
        if _SECRET_KEY_RE.match(token):
            pending_secret = True
        cleaned.append(token)
    return cleaned


def startup_banner(
    data_dir: Path | str,
    *,
    argv: Sequence[str] | None = None,
    smoke: bool = False,
    mode: str = "gui",
    extra: Sequence[str] | None = None,
) -> str:
    """Build a multiline startup snapshot (no secrets) for the log file."""

    lines = [
        f"{APP_NAME} v{APP_VERSION} ({mode})",
        f"Python: {sys.version.split()[0]} ({sys.executable})",
        f"Platform: {platform.platform()}",
        f"Frozen: {is_frozen()}",
        f"Data dir: {data_dir}",
    ]
    if smoke:
        lines.append("Smoke test: yes")
    sanitized = _sanitize_argv(argv)
    if sanitized:
        lines.append(f"Args: {' '.join(sanitized)}")
    for item in extra or []:
        lines.append(str(item))
    return "\n".join(lines)


def log_startup(
    data_dir: Path | str,
    *,
    argv: Sequence[str] | None = None,
    smoke: bool = False,
    mode: str = "gui",
    extra: Sequence[str] | None = None,
) -> str:
    """Emit the startup banner through the package logger and return it."""

    banner = startup_banner(data_dir, argv=argv, smoke=smoke, mode=mode, extra=extra)
    logging.getLogger(LOGGER_NAME).info("\n%s", banner)
    return banner


# ---------------------------------------------------------------------------
# Log tailing
# ---------------------------------------------------------------------------


def tail_log_file(
    path: Path | str,
    *,
    max_lines: int = 200,
    max_bytes: int = 256 * 1024,
) -> dict[str, Any]:
    """Safely read the tail of a log file.

    Returns a dict with ``path``, ``exists``, ``lines``, ``truncated``. A
    missing/empty file yields ``exists=False`` and an empty line list.
    Overlong lines are capped per line; decoding uses ``errors="replace"``.
    """

    p = Path(path)
    result: dict[str, Any] = {"path": str(p), "exists": False, "lines": [], "truncated": False}
    try:
        if not p.is_file():
            return result
        result["exists"] = True
        size = p.stat().st_size
        with open(p, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read()
        text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines()
        truncated = size > max_bytes or len(lines) > max_lines
        lines = lines[-max_lines:]
        capped = [line[:_TAIL_LINE_CAP] + ("…" if len(line) > _TAIL_LINE_CAP else "") for line in lines]
        result["lines"] = capped
        result["truncated"] = truncated
    except OSError as exc:
        result["error"] = str(exc)
    return result


def collect_log_tails(
    log_dir: Path | str,
    *,
    files: Sequence[str] | None = None,
    max_lines: int = 200,
    max_bytes: int = 256 * 1024,
) -> dict[str, dict[str, Any]]:
    """Tail the standard diagnostic files inside a log directory."""

    names = (
        list(files)
        if files is not None
        else [
            "app.log",
            "desktop-crash.log",
            "startup-error.txt",
            "launcher-error.txt",
        ]
    )
    base = Path(log_dir)
    return {name: tail_log_file(base / name, max_lines=max_lines, max_bytes=max_bytes) for name in names}
