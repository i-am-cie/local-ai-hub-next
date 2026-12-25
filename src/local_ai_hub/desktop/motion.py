# ruff: noqa: B010 - setattr keeps dynamic Qt widget animation attributes mypy-safe.
"""Lightweight, restrained desktop motion helpers (v0.17.0).

Design goals:
- thin and quick: 90–220 ms, ease-out, small travel distances;
- never block input and never keep permanent QGraphicsEffect instances on large surfaces;
- respect the system "reduce motion" preference and the in-app ``ui.animations`` switch;
- simple mode gets shorter, quieter timings.
"""

from __future__ import annotations

import contextlib
import os
import sys
import weakref
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import (
    QCoreApplication,
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPropertyAnimation,
    QRect,
    QTimer,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QDialog,
    QGraphicsOpacityEffect,
    QMenu,
    QWidget,
)

__all__ = [
    "MotionController",
    "active",
    "animate_menu",
    "animate_toast_in",
    "animate_toast_out",
    "configure",
    "configure_from_lifecycle",
    "dialog_enter",
    "duration",
    "enabled",
    "fade_in_slide",
    "install",
    "is_simple",
    "pulse_button",
    "reset_system_motion_cache",
    "reveal_widget",
    "set_reduced_motion",
    "system_prefers_reduced_motion",
]

_ENABLED = True
_SIMPLE = False
_REDUCED_OVERRIDE: bool | None = None
_OS_REDUCED_CACHE: bool | None = None
_TOAST_WIDGETS: weakref.WeakSet[Any] = weakref.WeakSet()


def reset_system_motion_cache() -> None:
    global _OS_REDUCED_CACHE
    _OS_REDUCED_CACHE = None


def _cancel_toast_motion(widget: QWidget) -> None:
    """Stop toast position/fade animations and remove any leftover opacity effect."""

    for attr in ("_motion_toast_anim", "_motion_toast_fade_anim"):
        anim = getattr(widget, attr, None)
        if anim is not None:
            with contextlib.suppress(Exception):
                anim.stop()
            with contextlib.suppress(Exception):
                setattr(widget, attr, None)
    effect = getattr(widget, "_motion_toast_effect", None)
    if effect is not None:
        _clear_effect(widget, effect)
        with contextlib.suppress(Exception):
            setattr(widget, "_motion_toast_effect", None)


def _cleanup_all_toast_motion() -> None:
    for widget in list(_TOAST_WIDGETS):
        _cancel_toast_motion(widget)
    _TOAST_WIDGETS.clear()


def set_reduced_motion(value: bool | None) -> None:
    """Test/override hook: force reduced motion on/off, or ``None`` to use the OS."""

    global _REDUCED_OVERRIDE
    _REDUCED_OVERRIDE = value
    if value is True:
        _cleanup_all_toast_motion()


def _os_reduced_motion() -> bool:
    if sys.platform.startswith("win"):
        try:
            import ctypes

            value = ctypes.c_int(1)
            # SPI_GETCLIENTAREAANIMATION: false when Windows animations are disabled.
            if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(value), 0):
                return not bool(value.value)
        except Exception:  # noqa: BLE001 - probing must never break the UI
            pass
    return False


def system_prefers_reduced_motion() -> bool:
    global _OS_REDUCED_CACHE
    if _REDUCED_OVERRIDE is not None:
        return _REDUCED_OVERRIDE
    env = os.environ.get("LAH_REDUCE_MOTION", "").strip().lower()
    if env in {"1", "true", "yes", "on"}:
        return True
    if env in {"0", "false", "no", "off"}:
        return False
    if _OS_REDUCED_CACHE is None:
        _OS_REDUCED_CACHE = _os_reduced_motion()
    return _OS_REDUCED_CACHE


def configure(enabled: bool = True, *, simple: bool = False) -> None:
    global _ENABLED, _SIMPLE
    _ENABLED = bool(enabled)
    _SIMPLE = bool(simple)
    if not _ENABLED or system_prefers_reduced_motion():
        _cleanup_all_toast_motion()


def configure_from_lifecycle(lifecycle: Any) -> None:
    try:
        data = lifecycle.settings.get()
        ui = data.get("ui") if isinstance(data, dict) else {}
        enabled_value = bool((ui or {}).get("animations", True)) if isinstance(ui, dict) else True
        simple = str(data.get("mode") or "simple") == "simple"
        configure(enabled_value, simple=simple)
    except Exception:  # noqa: BLE001
        configure(True, simple=True)


def enabled() -> bool:
    return _ENABLED and not system_prefers_reduced_motion()


def is_simple() -> bool:
    return _SIMPLE


def active(simple: bool | None = None) -> bool:
    del simple
    return enabled()


def duration(ms: int, simple: bool | None = None) -> int:
    if not enabled():
        return 0
    use_simple = _SIMPLE if simple is None else bool(simple)
    base = max(0, int(ms))
    return max(0, int(base * (0.65 if use_simple else 1.0)))


def _clear_effect(widget: QWidget, effect: QGraphicsOpacityEffect) -> None:
    with contextlib.suppress(Exception):
        if widget.graphicsEffect() is effect:
            widget.setGraphicsEffect(None)  # type: ignore[arg-type]
        effect.deleteLater()


def _layout_managed(widget: QWidget) -> bool:
    """True when a Qt layout owns this widget's position.

    Animating ``pos`` on a layout-managed widget fights the layout: newly added
    cards are still at their pre-layout position when the animation starts, so
    the slide locks them at (0, 0) and leaves a huge blank gap where the layout
    reserved their rows.  Fade-only for those widgets.
    """

    parent = widget.parentWidget()
    layout = parent.layout() if parent is not None else None
    if layout is None:
        return False
    try:
        return layout.indexOf(widget) >= 0
    except Exception:  # noqa: BLE001
        return False


def _start(anim: QPropertyAnimation) -> None:
    # Keep the animation owned by its parent widget; never use DeleteWhenStopped
    # together with Qt dynamic properties (that leaves dangling Python wrappers).
    anim.start()


def fade_in_slide(
    widget: QWidget | None,
    *,
    dy: int = 8,
    ms: int = 180,
    simple: bool | None = None,
    effect: bool = True,
) -> QPropertyAnimation | None:
    """Fade + tiny upward slide for page/card entrances (effect removed when done)."""

    if widget is None:
        return None
    dur = duration(ms, simple)
    if dur <= 0 or getattr(widget, "_motion_enter_busy", False):
        return None
    setattr(widget, "_motion_enter_busy", True)
    managed = _layout_managed(widget)
    target = widget.pos()
    slide_anim: QPropertyAnimation | None = None
    if dy and not managed:
        widget.move(target.x(), target.y() + dy)
        slide_anim = QPropertyAnimation(widget, b"pos", widget)
        slide_anim.setDuration(dur)
        slide_anim.setStartValue(QPoint(target.x(), target.y() + dy))
        slide_anim.setEndValue(target)
        slide_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        _start(slide_anim)
        setattr(widget, "_motion_slide_anim", slide_anim)
    if not effect:
        QTimer.singleShot(dur, lambda: _finish_enter(widget, target, None, None))
        return slide_anim
    try:
        opacity = QGraphicsOpacityEffect(widget)
        opacity.setOpacity(0.0)
        widget.setGraphicsEffect(opacity)
        anim = QPropertyAnimation(opacity, b"opacity", widget)
        anim.setDuration(dur)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda: _finish_enter(widget, target, opacity, anim))
        _start(anim)
        setattr(widget, "_motion_enter_anim", anim)
        return anim
    except Exception:  # noqa: BLE001
        _finish_enter(widget, target, None, None)
        return slide_anim


def _finish_enter(
    widget: QWidget,
    target: QPoint,
    effect: QGraphicsOpacityEffect | None,
    anim: QPropertyAnimation | None,
) -> None:
    if widget is None:
        return
    if effect is not None:
        _clear_effect(widget, effect)
    with contextlib.suppress(Exception):
        if widget.isVisible() and not _layout_managed(widget):
            widget.move(target)
    setattr(widget, "_motion_enter_busy", False)
    setattr(widget, "_motion_enter_anim", None)
    setattr(widget, "_motion_slide_anim", None)
    del anim


def dialog_enter(dialog: QDialog) -> QPropertyAnimation | None:
    """Fade in a top-level dialog with a subtle scale-up (no blurred effects)."""

    dur = duration(170)
    if dur <= 0 or getattr(dialog, "_motion_dialog_busy", False):
        return None
    if dialog.isMaximized() or dialog.isFullScreen():
        return None
    setattr(dialog, "_motion_dialog_busy", True)
    final_geo = dialog.geometry()
    can_geo = final_geo.width() > 120 and final_geo.height() > 80
    try:
        if can_geo:
            shrink_x = max(8, int(final_geo.width() * 0.025))
            shrink_y = max(6, int(final_geo.height() * 0.025))
            start_geo = QRect(
                final_geo.x() + shrink_x // 2,
                final_geo.y() + shrink_y // 2,
                final_geo.width() - shrink_x,
                final_geo.height() - shrink_y,
            )
            dialog.setGeometry(start_geo)
        dialog.setWindowOpacity(0.0)
        opacity = QPropertyAnimation(dialog, b"windowOpacity", dialog)
        opacity.setDuration(dur)
        opacity.setStartValue(0.0)
        opacity.setEndValue(1.0)
        opacity.setEasingCurve(QEasingCurve.Type.OutCubic)
        if can_geo:
            geo = QPropertyAnimation(dialog, b"geometry", dialog)
            geo.setDuration(dur)
            geo.setStartValue(start_geo)
            geo.setEndValue(final_geo)
            geo.setEasingCurve(QEasingCurve.Type.OutCubic)
            geo.start()
            setattr(dialog, "_motion_dialog_geo", geo)
        opacity.finished.connect(lambda: _finish_dialog(dialog, final_geo))
        opacity.start()
        setattr(dialog, "_motion_dialog_anim", opacity)
        return opacity
    except Exception:  # noqa: BLE001
        _finish_dialog(dialog, final_geo)
        return None


def _finish_dialog(dialog: QDialog, final_geo: QRect) -> None:
    with contextlib.suppress(Exception):
        if dialog.isVisible() and final_geo.width() > 0:
            dialog.setGeometry(final_geo)
        dialog.setWindowOpacity(1.0)
    setattr(dialog, "_motion_dialog_busy", False)
    setattr(dialog, "_motion_dialog_anim", None)
    setattr(dialog, "_motion_dialog_geo", None)


def animate_menu(menu: QMenu) -> QPropertyAnimation | None:
    dur = duration(110)
    if dur <= 0 or getattr(menu, "_motion_menu_busy", False):
        return None
    setattr(menu, "_motion_menu_busy", True)
    try:
        menu.setWindowOpacity(0.0)
        anim = QPropertyAnimation(menu, b"windowOpacity", menu)
        anim.setDuration(dur)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda: _finish_menu(menu))
        _start(anim)
        setattr(menu, "_motion_menu_anim", anim)
        return anim
    except Exception:  # noqa: BLE001
        _finish_menu(menu)
        return None


def _finish_menu(menu: QMenu) -> None:
    with contextlib.suppress(Exception):
        menu.setWindowOpacity(1.0)
    setattr(menu, "_motion_menu_busy", False)
    setattr(menu, "_motion_menu_anim", None)


def pulse_button(button: QAbstractButton) -> QPropertyAnimation | None:
    """Tiny press feedback: opacity dips briefly and returns (effect removed after)."""

    dur = duration(110)
    if dur <= 0 or not button.isEnabled() or getattr(button, "_motion_press_busy", False):
        return None
    if button.graphicsEffect() is not None:
        return None
    setattr(button, "_motion_press_busy", True)
    try:
        opacity = QGraphicsOpacityEffect(button)
        opacity.setOpacity(1.0)
        button.setGraphicsEffect(opacity)
        anim = QPropertyAnimation(opacity, b"opacity", button)
        anim.setDuration(dur)
        anim.setKeyValueAt(0.0, 1.0)
        anim.setKeyValueAt(0.35, 0.72)
        anim.setKeyValueAt(1.0, 1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda: _finish_button(button, opacity))
        _start(anim)
        setattr(button, "_motion_press_anim", anim)
        return anim
    except Exception:  # noqa: BLE001
        _finish_button(button, None)
        return None


def _finish_button(button: QAbstractButton, effect: QGraphicsOpacityEffect | None) -> None:
    if effect is not None:
        _clear_effect(button, effect)
    setattr(button, "_motion_press_busy", False)
    setattr(button, "_motion_press_anim", None)


def animate_toast_in(widget: QWidget, target: QPoint, *, dy: int = 14) -> None:
    _TOAST_WIDGETS.add(widget)
    _cancel_toast_motion(widget)
    dur = duration(160)
    if dur <= 0:
        widget.move(target)
        return
    start = QPoint(target.x(), target.y() + dy)
    widget.move(start)
    anim = QPropertyAnimation(widget, b"pos", widget)
    anim.setDuration(dur)
    anim.setStartValue(start)
    anim.setEndValue(target)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    _start(anim)
    setattr(widget, "_motion_toast_anim", anim)
    try:
        opacity = QGraphicsOpacityEffect(widget)
        opacity.setOpacity(0.0)
        widget.setGraphicsEffect(opacity)
        setattr(widget, "_motion_toast_effect", opacity)
        fade = QPropertyAnimation(opacity, b"opacity", widget)
        fade.setDuration(dur)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        fade.finished.connect(lambda: _finish_toast_fade(widget, opacity))
        _start(fade)
        setattr(widget, "_motion_toast_fade_anim", fade)
    except Exception:  # noqa: BLE001
        effect = getattr(widget, "_motion_toast_effect", None)
        if effect is not None:
            _clear_effect(widget, effect)
            setattr(widget, "_motion_toast_effect", None)


def _finish_toast_fade(widget: QWidget, effect: QGraphicsOpacityEffect) -> None:
    if getattr(widget, "_motion_toast_effect", None) is effect:
        _clear_effect(widget, effect)
        with contextlib.suppress(Exception):
            setattr(widget, "_motion_toast_effect", None)
            setattr(widget, "_motion_toast_fade_anim", None)


def animate_toast_out(widget: QWidget, target: QPoint, on_done: Callable[[], None], *, dy: int = 10) -> None:
    _cancel_toast_motion(widget)
    dur = duration(130)
    if dur <= 0 or widget.isHidden():
        _TOAST_WIDGETS.discard(widget)
        on_done()
        return
    end = QPoint(target.x(), target.y() + dy)
    anim = QPropertyAnimation(widget, b"pos", widget)
    anim.setDuration(dur)
    anim.setStartValue(widget.pos())
    anim.setEndValue(end)
    anim.setEasingCurve(QEasingCurve.Type.InCubic)
    anim.finished.connect(on_done)
    _start(anim)
    setattr(widget, "_motion_toast_anim", anim)


def reveal_widget(widget: QWidget, expanded: bool, *, ms: int = 170) -> QPropertyAnimation | None:
    """Smooth max-height expand / collapse for steps or log sections."""

    dur = duration(ms)
    prev = getattr(widget, "_motion_reveal_anim", None)
    if prev is not None:
        with contextlib.suppress(Exception):
            prev.stop()
        setattr(widget, "_motion_reveal_anim", None)
    if dur <= 0:
        widget.setMaximumHeight(16777215)
        widget.setVisible(bool(expanded))
        return None
    anim = QPropertyAnimation(widget, b"maximumHeight", widget)
    anim.setDuration(dur)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    if expanded:
        widget.setVisible(True)
        start = 0 if widget.maximumHeight() >= 16777215 else max(0, widget.maximumHeight())
        target = min(max(widget.sizeHint().height(), 48), 1200)
        widget.setMaximumHeight(start)
        anim.setStartValue(start)
        anim.setEndValue(target)

        def _done_expand() -> None:
            with contextlib.suppress(Exception):
                widget.setMaximumHeight(16777215)
                setattr(widget, "_motion_reveal_anim", None)

        anim.finished.connect(_done_expand)
    else:
        start = widget.height() or max(0, widget.sizeHint().height())
        anim.setStartValue(start)
        anim.setEndValue(0)

        def _done_collapse() -> None:
            with contextlib.suppress(Exception):
                widget.setVisible(False)
                widget.setMaximumHeight(16777215)
                setattr(widget, "_motion_reveal_anim", None)

        anim.finished.connect(_done_collapse)
    _start(anim)
    setattr(widget, "_motion_reveal_anim", anim)
    return anim


class MotionController(QObject):
    """Application-level event filter for dialogs, menus and button press feedback."""

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        try:
            etype = event.type()
            if etype == QEvent.Type.Show:
                if isinstance(obj, QDialog) and not obj.property("_motion_show_seen"):
                    obj.setProperty("_motion_show_seen", True)
                    QTimer.singleShot(0, lambda w=obj: dialog_enter(w) if w.isVisible() else None)
                elif isinstance(obj, QMenu) and not obj.property("_motion_show_seen"):
                    obj.setProperty("_motion_show_seen", True)
                    QTimer.singleShot(0, lambda w=obj: animate_menu(w) if w.isVisible() else None)
            elif etype == QEvent.Type.Hide and isinstance(obj, (QDialog, QMenu)):
                obj.setProperty("_motion_show_seen", False)
            elif etype == QEvent.Type.MouseButtonPress and isinstance(obj, QAbstractButton):
                pulse_button(obj)
        except Exception:  # noqa: BLE001 - motion must never break interaction
            pass
        return False


def install(app: QCoreApplication | None = None) -> MotionController | None:
    application = app or QCoreApplication.instance()
    if application is None:
        return None
    existing = getattr(application, "_lah_motion_controller", None)
    if isinstance(existing, MotionController):
        return existing
    controller = MotionController(application)
    application.installEventFilter(controller)
    application._lah_motion_controller = controller  # type: ignore[attr-defined]
    return controller
