"""Background task helpers so service calls never block the Qt event loop."""

from __future__ import annotations

import contextlib
import traceback
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal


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
            message = str(exc).strip() or exc.__class__.__name__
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
