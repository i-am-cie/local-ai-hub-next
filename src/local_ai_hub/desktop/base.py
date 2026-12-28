"""Shared base for native desktop pages."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtWidgets import QPushButton

from .widgets import ScrollPage
from .workers import format_error_for_user, run_task

__all__ = ["BasePage", "format_error_for_user"]


class BasePage(ScrollPage):
    """Scrollable page with async task helpers and stale-state tracking."""

    def __init__(self, service: Any, main_window: Any):
        super().__init__()
        self.service = service
        self.main = main_window
        self.loaded = False
        self.stale = True
        self._token = 0

    def notify(self, message: str, tone: str = "info", ms: int | None = None) -> None:
        self.main.toast(message, tone, ms)

    def mark_stale(self) -> None:
        self.stale = True

    def on_show(self, params: dict[str, Any] | None = None) -> None:  # noqa: B027 - optional hook
        pass

    def on_hide(self) -> None:  # noqa: B027 - optional hook
        pass

    def refresh(self, force: bool = False) -> None:
        self.stale = True
        self.on_show({})

    def _next_token(self) -> int:
        self._token += 1
        return self._token

    @staticmethod
    def set_button_busy(button: QPushButton | None, busy: bool, busy_text: str | None = None) -> None:
        if button is None:
            return
        if busy:
            if button.property("_idle_text") is None:
                button.setProperty("_idle_text", button.text())
            button.setEnabled(False)
            if busy_text:
                button.setText(busy_text)
            return
        original = button.property("_idle_text")
        if isinstance(original, str):
            button.setText(original)
            button.setProperty("_idle_text", None)
        button.setEnabled(True)

    def run_async(
        self,
        fn: Callable[[], Any],
        *,
        on_ok: Callable[[Any], None],
        on_err: Callable[[str], None] | None = None,
        on_done: Callable[[], None] | None = None,
        button: QPushButton | None = None,
        busy_text: str | None = None,
    ) -> None:
        """Run ``fn`` in the background with optional button busy state."""

        self.set_button_busy(button, True, busy_text)

        def _ok(result: Any) -> None:
            try:
                on_ok(result)
            finally:
                self.set_button_busy(button, False)

        def _err(message: str) -> None:
            try:
                if on_err is not None:
                    on_err(message)
                else:
                    self.notify(f"操作失败：{message}", "error", 3600)
            finally:
                self.set_button_busy(button, False)

        def _done() -> None:
            self.set_button_busy(button, False)
            if on_done is not None:
                on_done()

        run_task(fn, on_ok=_ok, on_err=_err, on_done=_done)
