"""Background task helpers so service calls never block the Qt event loop."""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import traceback
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

logger = logging.getLogger("local_ai_hub.workers")


class WorkerSignals(QObject):
    ok = Signal(object)
    err = Signal(str)
    done = Signal()


class _Task(QRunnable):
    def __init__(self, fn: Callable[[], Any], signals: WorkerSignals):
        super().__init__()
        self.fn = fn
        self.signals = signals
        self.setAutoDelete(True)

    def run(self) -> None:  # noqa: D401 - QRunnable entry
        try:
            result = self.fn()
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI
            summary, suggestion = format_error_for_user(exc)
            raw = str(exc).strip() or exc.__class__.__name__
            # Keep the original short reason for unclassified errors so existing
            # assertions and callers stay compatible; classified errors carry
            # an actionable suggestion instead of raw traceback detail.
            message = summary if summary != raw else raw
            if suggestion and summary != raw:
                message = f"{summary}（{suggestion}）"
            logger.debug("background task failed: %s", traceback.format_exc())
            with contextlib.suppress(RuntimeError):
                self.signals.err.emit(message)
            with contextlib.suppress(RuntimeError):
                self.signals.done.emit()
            return
        with contextlib.suppress(RuntimeError):
            self.signals.ok.emit(result)
        with contextlib.suppress(RuntimeError):
            self.signals.done.emit()


_ACTIVE: set[tuple[_Task, WorkerSignals]] = set()


def run_task(
    fn: Callable[[], Any],
    *,
    on_ok: Callable[[Any], None] | None = None,
    on_err: Callable[[str], None] | None = None,
    on_done: Callable[[], None] | None = None,
) -> None:
    """Run ``fn`` on the global QThreadPool and deliver callbacks on the UI thread."""

    signals = WorkerSignals()
    task = _Task(fn, signals)
    entry = (task, signals)
    _ACTIVE.add(entry)

    if on_ok is not None:
        signals.ok.connect(on_ok)
    if on_err is not None:
        signals.err.connect(on_err)
    if on_done is not None:
        signals.done.connect(on_done)

    def _cleanup() -> None:
        _ACTIVE.discard(entry)

    signals.done.connect(_cleanup)
    QThreadPool.globalInstance().start(task)


def format_exc(exc: BaseException) -> str:
    return "".join(traceback.format_exception_only(type(exc), exc)).strip()


def _exc_errno(exc: BaseException) -> int | None:
    value = getattr(exc, "errno", None)
    if isinstance(value, int):
        return value
    winerror = getattr(exc, "winerror", None)
    if isinstance(winerror, int):
        return winerror
    return None


def format_error_for_user(exc: BaseException) -> tuple[str, str]:
    """Classify an exception into ``(friendly summary, next-step suggestion)``.

    The raw traceback and exception detail stay in logs / the details dialog;
    the UI only shows the summary plus a short actionable suggestion. For
    unrecognized errors the summary falls back to the original short reason,
    which keeps existing error-text assertions compatible.
    """

    raw = str(exc).strip()
    name = type(exc).__name__
    message = raw.lower()
    err = _exc_errno(exc)

    if name == "TimeoutError" or "timeout" in message or "timed out" in message:
        return "请求超时", "请检查网络与服务响应速度，稍后重试。"
    if isinstance(exc, PermissionError) or err in {errno.EACCES, errno.EPERM, errno.EROFS}:
        return "权限不足", "请确认文件或目录的读写权限，必要时以管理员身份重试。"
    if err == errno.ENOSPC or "no space left" in message or "磁盘空间不足" in message:
        return "磁盘空间不足", "请清理数据目录所在磁盘后重试。"
    if isinstance(exc, FileNotFoundError) or err == errno.ENOENT:
        return "文件不存在或已被移动", "请检查路径是否有效，必要时重新下载或安装对应组件。"
    if err in {errno.EADDRINUSE, 10013, 10048} or ("port" in message and "in use" in message) or "被占用" in message:
        return "端口被占用", "请关闭占用该端口的其他程序，或在设置中更换端口。"
    if isinstance(exc, ConnectionError) or name in {"ConnectError", "gaierror", "ConnectionRefusedError"}:
        return "网络连接失败", "请检查网络连接、代理与防火墙设置后重试。"
    if isinstance(exc, json.JSONDecodeError) or name == "JSONDecodeError" or ("json" in message and "parse" in message):
        return "返回数据解析失败", "请稍后重试；若持续出现，请联系支持并附上诊断日志。"

    summary = raw or name
    return summary, "请查看详情或日志后重试。"
