"""v0.17.0 regression tests: 专业模式文案统一 + 克制动效系统 / 开关 / 减少动画降级。"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton, QVBoxLayout, QWidget  # noqa: E402

from local_ai_hub.desktop import motion  # noqa: E402
from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402
from local_ai_hub.desktop.pages.simple import SimpleHomePage, SimpleSettingsPage  # noqa: E402
from local_ai_hub.desktop.widgets import BreathingDot, ProgressBar, ShimmerLabel  # noqa: E402
from local_ai_hub.lifecycle.services.settings_service import SettingsError, SettingsService  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    from local_ai_hub.desktop.theme import apply_theme

    app = QApplication.instance() or QApplication(["local-ai-hub-v017-tests"])
    apply_theme(app)
    return app


@pytest.fixture(autouse=True)
def _motion_isolated() -> Any:
    motion.set_reduced_motion(False)
    motion.configure(True, simple=False)
    yield
    motion.set_reduced_motion(None)
    motion.reset_system_motion_cache()
    motion.configure(True, simple=False)


def wait_until(qapp: QApplication, predicate: Any, timeout: float = 8.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


# ------------------------------------------------------------------ 专业模式文案
def test_no_legacy_complex_mode_wording_anywhere() -> None:
    targets = [
        ROOT / "README.md",
        ROOT / "CHANGELOG.md",
        ROOT / "docs" / "USER_GUIDE.md",
        ROOT / "docs" / "DEVELOPMENT.md",
        ROOT / "docs" / "DESKTOP.md",
    ]
    for path in (ROOT / "src" / "local_ai_hub").rglob("*.py"):
        targets.append(path)
    for path in targets:
        text = path.read_text(encoding="utf-8")
        assert "复杂模式" not in text, str(path)
    for name in ("main_window.py", "pages/simple.py"):
        path = ROOT / "src" / "local_ai_hub" / "desktop" / name
        assert "专业模式" in path.read_text(encoding="utf-8")


def test_professional_mode_labels_and_internal_key_compat(qapp: QApplication, service: Any) -> None:
    from local_ai_hub.lifecycle.services.settings_service import SettingsService as SS

    SS(service.paths.data_dir / "lifecycle" / "settings.json").set_mode("complex")
    window = MainWindow(service)
    try:
        window._mark_complex_notice_shown()
        window.show()
        qapp.processEvents()
        assert window._mode == "complex"  # internal key kept for compatibility
        wait_until(qapp, lambda: window.mode_label.text() == "专业模式")
        assert window.mode_label.text() == "专业模式"
        assert window.mode_btn_complex.text() == "专业"
        labels = [w.text() for w in window.findChildren(QLabel)]
        assert not any("复杂模式" in text for text in labels)
    finally:
        window.close()
        qapp.processEvents()


def test_simple_mode_pages_use_professional_mode_wording(qapp: QApplication, service: Any) -> None:
    from local_ai_hub.lifecycle.services.settings_service import SettingsService as SS

    SS(service.paths.data_dir / "lifecycle" / "settings.json").set_mode("simple")
    window = MainWindow(service)
    try:
        window._mark_complex_notice_shown()
        window.show()
        qapp.processEvents()
        window.navigate("settings")
        page = window.pages["settings"]
        assert isinstance(page, SimpleSettingsPage)
        texts = [w.text() for w in page.findChildren(QLabel)]
        joined = "\n".join(texts)
        assert "专业模式" in joined
        assert "复杂模式" not in joined
        window.navigate("dashboard")
        home = window.pages.get("dashboard")
        if isinstance(home, SimpleHomePage):
            home_text = "\n".join(w.text() for w in home.findChildren(QLabel))
            assert "复杂模式" not in home_text
    finally:
        window.close()
        qapp.processEvents()


# ------------------------------------------------------------------ motion settings
def test_motion_duration_modes_and_reduced_motion() -> None:
    motion.configure(True, simple=False)
    assert motion.enabled() is True
    assert motion.duration(180) == 180
    motion.configure(True, simple=True)
    assert motion.duration(180) == 117  # simple mode is more restrained
    motion.configure(False, simple=False)
    assert motion.active() is False
    assert motion.duration(180) == 0

    motion.configure(True, simple=False)
    motion.set_reduced_motion(True)
    assert motion.system_prefers_reduced_motion() is True
    assert motion.active() is False
    assert motion.duration(180) == 0
    motion.set_reduced_motion(False)
    assert motion.active() is True


def test_animations_setting_default_validate_persist(tmp_path: Path) -> None:
    settings = SettingsService(tmp_path / "settings.json")
    described = settings.describe()
    assert described["ui"]["animations"] is True
    updated = settings.update({"ui": {"animations": False}})
    assert updated["ui"]["animations"] is False
    assert SettingsService(tmp_path / "settings.json").describe()["ui"]["animations"] is False
    with pytest.raises(SettingsError):
        settings.update({"ui": {"animations": "yes"}})
    assert settings.update({"ui": {"animations": True}})["ui"]["animations"] is True


def test_window_animation_toggle_persists_and_applies(qapp: QApplication, service: Any) -> None:
    window = MainWindow(service)
    try:
        window._mark_complex_notice_shown()
        window.show()
        qapp.processEvents()
        assert window.animations_enabled_setting() is True
        assert window.set_animations_setting(False) is True
        assert window.lifecycle.settings.get()["ui"]["animations"] is False
        assert motion.active() is False
        assert motion.duration(180) == 0
        assert window.set_animations_setting(True) is True
        assert motion.active() is True
        # Toggling via the professional settings switch also persists.
        window.navigate("settings")
        page = window.pages["settings"]
        switch = getattr(page, "animations_switch", None) or getattr(page, "_animations_switch", None)
        assert switch is not None
        switch.setChecked(False, emit=True)
        qapp.processEvents()
        assert window.lifecycle.settings.get()["ui"]["animations"] is False
        switch.setChecked(True, emit=True)
        qapp.processEvents()
        assert window.lifecycle.settings.get()["ui"]["animations"] is True
    finally:
        window.close()
        qapp.processEvents()


def test_reduced_motion_immediately_degrades_helpers(qapp: QApplication) -> None:
    label = QLabel("fade")
    label.show()
    qapp.processEvents()
    motion.set_reduced_motion(True)
    assert motion.fade_in_slide(label, dy=6, ms=120) is None
    assert label.graphicsEffect() is None

    holder = QWidget()
    lay = QVBoxLayout(holder)
    lay.addWidget(QLabel("log line 1"))
    lay.addWidget(QLabel("log line 2"))
    holder.show()
    qapp.processEvents()
    motion.reveal_widget(holder, False)
    assert holder.isHidden() is True
    motion.reveal_widget(holder, True)
    assert holder.isVisible() is True
    assert holder.maximumHeight() == 16777215
    label.close()
    holder.close()


# ------------------------------------------------------------------ motion primitives
def test_fade_and_reveal_animate_then_cleanup(qapp: QApplication) -> None:
    label = QLabel("card")
    label.resize(120, 30)
    label.show()
    qapp.processEvents()
    anim = motion.fade_in_slide(label, dy=5, ms=80)
    assert anim is not None
    wait_until(qapp, lambda: label.graphicsEffect() is None)
    assert getattr(label, "_motion_enter_busy", False) in {False, None}

    holder = QWidget()
    lay = QVBoxLayout(holder)
    lay.addWidget(QLabel("step one"))
    lay.addWidget(QLabel("step two"))
    holder.show()
    qapp.processEvents()
    motion.reveal_widget(holder, False, ms=90)
    wait_until(qapp, holder.isHidden)
    motion.reveal_widget(holder, True, ms=90)
    wait_until(qapp, lambda: holder.isVisible() and holder.maximumHeight() == 16777215)
    label.close()
    holder.close()


def test_dialog_button_toast_and_progress_motion(qapp: QApplication) -> None:
    dialog = QDialog()
    dialog.resize(360, 220)
    anim = motion.dialog_enter(dialog)
    assert anim is not None
    dialog.show()
    qapp.processEvents()
    wait_until(qapp, lambda: getattr(dialog, "_motion_dialog_busy", False) is False)
    assert abs(dialog.windowOpacity() - 1.0) < 0.05
    dialog.close()

    btn = QPushButton("press")
    btn.show()
    qapp.processEvents()
    pulse = motion.pulse_button(btn)
    assert pulse is not None
    wait_until(qapp, lambda: btn.graphicsEffect() is None)
    btn.close()

    bar = ProgressBar(40)
    bar.resize(200, 7)
    bar.show()
    qapp.processEvents()
    assert bar._flow_timer.isActive() is True
    bar.set_value(100)
    assert bar._flow_timer.isActive() is False
    bar.set_value(50)
    assert bar._flow_timer.isActive() is True
    motion.set_reduced_motion(True)
    bar.set_value(60)
    assert bar._flow_timer.isActive() is False
    bar.close()


def test_pulse_and_shimmer_widgets_respect_reduced_motion(qapp: QApplication) -> None:
    dot = BreathingDot(10)
    shimmer = ShimmerLabel("正在思考…")
    dot.show()
    shimmer.show()
    qapp.processEvents()
    assert dot._timer.isActive() is True
    assert shimmer._timer.isActive() is True
    dot.close()
    shimmer.close()

    motion.set_reduced_motion(True)
    dot2 = BreathingDot(10)
    shimmer2 = ShimmerLabel("安静")
    dot2.show()
    shimmer2.show()
    qapp.processEvents()
    assert dot2._timer.isActive() is False
    assert shimmer2._timer.isActive() is False
    dot2.close()
    shimmer2.close()


def test_workbench_stream_in_place_cursor_pulse_and_shimmer(qapp: QApplication) -> None:
    from local_ai_hub.desktop.pages.workbench import WorkbenchPage

    class _StubCtx:
        def toast(self, *_: Any, **__: Any) -> None:
            return None

        def navigate(self, *_: Any, **__: Any) -> None:
            return None

    page = WorkbenchPage(container=object(), ctx=_StubCtx())
    page._mode = "complex"
    pending = page._bubble("assistant", "", None, pending=True)
    assert pending is not None
    assert isinstance(page._pending_status, ShimmerLabel)
    assert page._pending_body is not None
    page._stream_buffer = "你好，"
    page._refresh_stream_bubble()
    assert page._pending_body.text() == "你好，▍"
    assert page._pending_status.text() == "正在生成…"
    page._stream_buffer = ""
    page._refresh_stream_bubble()
    assert page._pending_status.text() == "正在思考…"

    page._mode = "simple"
    page._pending_body = None
    page._pending_status = None
    page._bubble("assistant", "", None, pending=True)
    assert isinstance(page._pending_status, QLabel)
    assert not isinstance(page._pending_status, ShimmerLabel)


def test_window_toast_and_page_navigation_motion(qapp: QApplication, service: Any) -> None:
    window = MainWindow(service)
    try:
        window._mark_complex_notice_shown()
        window.show()
        qapp.processEvents()
        window.navigate("settings")
        qapp.processEvents()
        assert window.stack.currentWidget() is window.pages["settings"]
        window.toast("动效提示", "success", 500)
        assert window._toast.isVisible()
        motion.set_reduced_motion(True)
        window.toast("静态提示", "info", 500)
        assert window._toast.pos().y() >= 0
        window._hide_toast()
        assert not window._toast.isVisible()
    finally:
        window.close()
        qapp.processEvents()
