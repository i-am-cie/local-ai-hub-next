"""Offscreen tests for the v0.12.1 desktop theme system and slimmed sidebar.

Covers: token / QSS completeness, WCAG contrast of key light & dark pairs,
no hardcoded dark colors outside theme.py, runtime dark <-> light switching,
persistence via ``settings.json`` (``ui.theme``), top-bar theme toggle,
settings-page appearance card and sidebar slimming / relocated entries.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox, QFrame, QLabel, QPushButton, QWidget  # noqa: E402

from local_ai_hub.config import APP_VERSION  # noqa: E402
from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402
from local_ai_hub.desktop.theme import (  # noqa: E402
    COLORS,
    DARK,
    DEFAULT_THEME,
    LIGHT,
    RADIUS_SCALE,
    SPACING_SCALE,
    THEMES,
    TYPE_SCALE,
    VALID_THEMES,
    accent_for,
    apply_theme,
    build_qss,
    current_theme,
    normalize_theme,
    palette_for,
    read_persisted_theme,
    tier_color,
)
from local_ai_hub.desktop.widgets import Badge, RingMeter, StatCard, ToggleSwitch  # noqa: E402

DESKTOP_DIR = Path(__file__).resolve().parents[1] / "src" / "local_ai_hub" / "desktop"


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-theme-tests"])
    apply_theme(app, "light")
    return app


@pytest.fixture(autouse=True)
def _skip_onboarding_autostart(monkeypatch) -> None:
    monkeypatch.setenv("LAH_SKIP_ONBOARDING", "1")
    yield
    app = QApplication.instance()
    if isinstance(app, QApplication):
        apply_theme(app, "light")


def _lum(color: str) -> float:
    hx = color.lstrip("#")
    r, g, b = (int(hx[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast(a: str, b: str) -> float:
    la, lb = _lum(a), _lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def wait_until(qapp: QApplication, predicate, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


def make_window(qapp: QApplication, service, mode: str = "complex") -> MainWindow:
    # Most theme tests exercise the full complex-mode settings/dashboard UI.
    from local_ai_hub.lifecycle.services.settings_service import SettingsService

    SettingsService(service.paths.data_dir / "lifecycle" / "settings.json").set_mode(mode)
    window = MainWindow(service)
    window.show()
    qapp.processEvents()
    return window


# --------------------------------------------------------------------------- tokens / QSS
def test_theme_tokens_complete_and_warm_palettes_preserved() -> None:
    assert set(DARK) == set(LIGHT), "dark and light token sets must define identical keys"
    assert set(THEMES) == set(VALID_THEMES) == {"dark", "light"}
    assert DEFAULT_THEME == "light"
    # Warm light palette: parchment / cream / warm-white cards / terracotta accent.
    assert LIGHT["bg"] == "#f6f2ea"
    assert LIGHT["card"] == "#fffdf8"
    assert LIGHT["fg"] == "#2b2621"
    assert LIGHT["accent"] == "#9c5634"
    assert LIGHT["toast_bg"] == "#fffdf8"
    assert LIGHT["brand_tile"] == "#f2ebe0"
    # Warm dark palette: layered charcoal / copper accent — not pure black + neon.
    assert DARK["bg"] == "#181614"
    assert DARK["card"] == "#211e1a"
    assert DARK["accent"] == "#cb8f68"
    assert DARK["fg"] == "#ece6dc"
    assert DARK["muted_fg"] == "#afa395"
    assert LIGHT["accent"] != DARK["accent"]
    # Design-system scales are 4/8/12/16/24/32 spacing and 10–16px radii.
    assert SPACING_SCALE == (4, 8, 12, 16, 24, 32)
    assert RADIUS_SCALE["md"] == 10 and RADIUS_SCALE["xl"] == 16
    assert 26 in TYPE_SCALE.values() and 13 in TYPE_SCALE.values()


def test_qss_renders_for_both_themes_and_covers_key_controls() -> None:
    for name, tokens in THEMES.items():
        qss = build_qss(tokens)
        assert "$" not in qss, f"{name}: unresolved template placeholder"
        assert tokens["bg"] in qss
        assert tokens["fg"] in qss
        assert tokens["accent"] in qss
        for rule in (
            "QFrame#updateBanner",
            'QFrame#stepChip[state="active"]',
            "QFrame#assetRow",
            'QFrame#optRow[selected="true"]',
            "QFrame#logBox",
            'QLabel#keyState[state="saved"]',
            "QLabel#sidebarVersion",
            "QFrame#topChip",
            'QPushButton[pill="true"]:checked',
            "QPushButton:disabled",
            'QPushButton[nav="true"]:focus',
            'QPushButton[variant="danger"]',
            'QPushButton[variant="dangerSolid"]',
            "QLineEdit:focus",
            "QCheckBox::indicator:checked",
            "QProgressBar::chunk",
            "QScrollBar::handle:vertical:hover",
            "QTableWidget",
            "QHeaderView::section",
            "QListWidget::item:selected",
            "QToolTip",
            "QMenu::item:selected",
            "QTabBar::tab:selected",
        ):
            assert rule in qss, f"{name}: missing QSS rule {rule}"
        # v0.18.0 design system: 1px borders, 10–16px radii, no thick 2px+ borders.
        assert "border-radius: 16px" in qss and "border-radius: 10px" in qss and "border-radius: 12px" in qss
        assert "border: 1px solid" in qss
        assert "border: 2px" not in qss and "border: 3px" not in qss
        # v0.14.0: all button-like controls hide the focus square; inputs keep a visible ring.
        assert re.search(r'QPushButton\[nav="true"\]:focus\s*\{[^}]*outline:\s*0', qss), name
        assert re.search(r"QPushButton:focus[^{]*\{[^}]*outline:\s*0", qss), name
        assert re.search(r"QToolButton:focus[^{]*\{[^}]*outline:\s*0", qss), name
        assert re.search(r"QLineEdit:focus[^{]*\{[^}]*outline:\s*1px solid", qss), name
        assert re.search(r"QComboBox:focus[^{]*\{[^}]*outline:\s*1px solid", qss), name
    assert build_qss(DARK) != build_qss(LIGHT)


def test_sidebar_nav_click_clears_focus_and_keeps_keyboard_focus(qapp: QApplication, service) -> None:
    window = make_window(qapp, service)
    try:
        window.activateWindow()
        qapp.processEvents()
        btn = window.nav_buttons["planning"]
        # Nav buttons remain keyboard-focusable (no NoFocus policy).
        assert btn.focusPolicy() != Qt.FocusPolicy.NoFocus
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert window.current_key == "tiers"
        assert not btn.hasFocus(), "sidebar nav click must not leave a visible focus square"

        # Ordinary controls keep their normal focus policy and global focus rule.
        assert window.theme_btn.focusPolicy() != Qt.FocusPolicy.NoFocus
        assert "QPushButton:focus" in build_qss(DARK)
    finally:
        window.close()
        qapp.processEvents()


def test_light_and_dark_key_text_contrast_meets_wcag_aa() -> None:
    for name, t in THEMES.items():
        for surface in ("bg", "card", "card_flat", "sidebar", "input"):
            assert _contrast(t["fg"], t[surface]) >= 7.0, f"{name}: fg on {surface}"
        for surface in ("bg", "card", "input"):
            assert _contrast(t["muted_fg"], t[surface]) >= 4.5, f"{name}: muted on {surface}"
        for surface in ("bg", "card", "card_flat", "sidebar", "input"):
            assert _contrast(t["faint_fg"], t[surface]) >= 4.5, f"{name}: faint on {surface}"
        for token in ("error_fg", "warn_fg", "ok_fg", "accent"):
            assert _contrast(t[token], t["card"]) >= 4.5, f"{name}: {token} on card"
        assert _contrast(t["btn_fg"], t["btn_bg"]) >= 7.0, f"{name}: button text"
        assert _contrast(t["on_accent"], t["accent"]) >= 4.5, f"{name}: primary button text"
        assert _contrast(t["danger_fg"], t["danger_bg"]) >= 4.5, f"{name}: danger button text"
        assert _contrast(t["on_danger"], t["danger_solid"]) >= 4.5, f"{name}: danger solid text"
        assert _contrast(t["checkbox_fg"], t["input"]) >= 7.0, f"{name}: checkbox label"
        assert _contrast(t["list_item_fg"], t["card_flat"]) >= 7.0, f"{name}: list item"
        assert _contrast(t["toast_ok_fg"], t["toast_bg"]) >= 4.5, f"{name}: toast success"
        assert _contrast(t["toast_error_fg"], t["toast_bg"]) >= 4.5, f"{name}: toast error"
        assert _contrast(t["toast_warn_fg"], t["toast_bg"]) >= 4.5, f"{name}: toast warn"
        for badge in (
            "badge_lime_fg",
            "badge_green_fg",
            "badge_cyan_fg",
            "badge_blue_fg",
            "badge_amber_fg",
            "badge_red_fg",
            "badge_purple_fg",
            "badge_gray_fg",
        ):
            assert _contrast(t[badge], t["card"]) >= 4.5, f"{name}: {badge} readability"
    assert _contrast(LIGHT["fg"], LIGHT["bg"]) >= 12.0
    assert _contrast(LIGHT["muted_fg"], LIGHT["card"]) >= 5.0


def test_tier_colors_and_accent_resolution_stay_muted_and_readable(qapp: QApplication) -> None:
    apply_theme(qapp, "light")
    try:
        for neon in ("#34d399", "#38bdf8", "#f59e0b", "#f43f5e", "#d9ff5b", "#67e8a2"):
            mapped = tier_color(neon)
            assert mapped != neon
            assert _contrast("#ffffff", mapped) >= 4.5, f"light on_tier on {mapped}"
        assert accent_for("#67e8a2") == LIGHT["green"]
        assert accent_for("#5eeaff") == LIGHT["cyan"]
        assert accent_for("#d9ff5b") == LIGHT["accent"]
        assert accent_for("#34d399") == tier_color("#34d399")
        assert accent_for("#123456") == "#123456"
    finally:
        apply_theme(qapp, "light")
    apply_theme(qapp, "dark")
    try:
        assert tier_color("#34d399") == DARK["green"]
        assert tier_color("#d9ff5b") == DARK["accent"]
        assert accent_for("#67e8a2") == DARK["green"]
        assert _contrast("#1b1511", tier_color("#d9ff5b")) >= 4.5
    finally:
        apply_theme(qapp, "light")


def test_no_hardcoded_dark_colors_outside_theme_module() -> None:
    pattern = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)")
    offenders: list[str] = []
    files = sorted(DESKTOP_DIR.rglob("*.py"))
    assert len(files) >= 20
    for path in files:
        if path.name == "theme.py":
            continue
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{path.relative_to(DESKTOP_DIR)}:{lineno}: {line.strip()}")
    assert offenders == [], "hardcoded colors must be replaced by theme tokens:\n" + "\n".join(offenders)


def test_apply_theme_switches_live_palette_qss_and_palette_object(qapp: QApplication) -> None:
    live_ref = COLORS
    try:
        # Default / missing preference is warm light; unknown values fall back to light.
        assert normalize_theme("DARK") == "dark"
        assert normalize_theme("LIGHT") == "light"
        assert normalize_theme("bogus") == "light"
        assert normalize_theme(None) == "light"
        assert apply_theme(qapp, "unknown") == "light"
        assert current_theme() == "light"
        assert COLORS is live_ref, "COLORS must be mutated in place for existing imports"
        assert COLORS["bg"] == LIGHT["bg"]
        assert qapp.styleSheet() == build_qss(LIGHT)
        assert qapp.palette().color(qapp.palette().ColorRole.Window) == QColor(LIGHT["bg"])

        assert apply_theme(qapp, "dark") == "dark"
        assert current_theme() == "dark"
        assert COLORS["bg"] == DARK["bg"]
        assert qapp.styleSheet() == build_qss(DARK)
        assert qapp.styleSheet() != build_qss(LIGHT)
        assert qapp.palette().color(qapp.palette().ColorRole.Window) == QColor(DARK["bg"])
        palette = palette_for(LIGHT)
        assert palette.color(palette.ColorRole.Highlight) == QColor(LIGHT["accent"])
    finally:
        apply_theme(qapp, "light")


def test_custom_widgets_follow_theme_tokens(qapp: QApplication) -> None:
    ring = RingMeter("显存", "42%", "已用", 42.0, LIGHT["cyan"])
    card = StatCard("指标", "123", "说明", accent=LIGHT["green"])
    toggle = ToggleSwitch(checked=True)
    try:
        assert ring._color == LIGHT["cyan"]

        def _grab(widget: QWidget) -> None:
            widget.resize(160, 80)
            widget.grab()

        _grab(ring)
        _grab(card)
        _grab(toggle)
        apply_theme(qapp, "dark")
        ring.refresh_theme()
        card.refresh_theme()
        assert ring._color == DARK["cyan"]
        assert card.value_label.styleSheet() == f"color: {DARK['green']};"
        _grab(ring)
        _grab(card)
        _grab(toggle)
        assert toggle.styleSheet() == ""
    finally:
        apply_theme(qapp, "light")


# --------------------------------------------------------------------------- window / persistence
def test_sidebar_is_slim_and_entries_moved_to_topbar(qapp: QApplication, service) -> None:
    window = make_window(qapp, service)
    try:
        sidebar = window.findChild(QWidget, "sidebar")
        assert sidebar is not None
        assert sidebar.width() == 232
        # Old heavy cards are gone from the window entirely.
        assert window.findChildren(QFrame, "modeCard") == []
        assert not hasattr(window, "mode_card")
        # Sidebar keeps only brand + nav + one tiny version label.
        sidebar_labels = sidebar.findChildren(QLabel)
        texts = [lbl.text() for lbl in sidebar_labels if lbl.text()]
        assert "当前模式" not in texts
        assert "模型目录" not in texts
        assert not any("无 WebUI" in t or "PySide6 原生桌面 ·" in t for t in texts)
        assert window.sidebar_version_label.text() == f"v{APP_VERSION}"
        assert window.sidebar_version_label.text().startswith("v")
        assert sidebar.isAncestorOf(window.sidebar_version_label)
        assert len([t for t in texts if t.startswith("v")]) == 1

        # Mode switch + catalog chip + theme button live in the top bar.
        assert not sidebar.isAncestorOf(window.mode_btn_simple)
        assert not sidebar.isAncestorOf(window.mode_btn_complex)
        assert not sidebar.isAncestorOf(window.catalog_chip)
        assert not sidebar.isAncestorOf(window.theme_btn)
        topbar = window.mode_btn_simple.parentWidget()
        assert topbar is not None and topbar.objectName() == "topbar"
        assert topbar.isAncestorOf(window.mode_btn_complex)
        assert topbar.isAncestorOf(window.catalog_chip)
        assert topbar.isAncestorOf(window.theme_btn)
        assert topbar.isAncestorOf(window.catalog_version_label)
        assert topbar.isAncestorOf(window.catalog_source_badge)

        # Catalog status: compact chip + detailed tooltip (version / source / updated).
        wait_until(qapp, lambda: "模型目录：v" in window.catalog_chip.toolTip())
        tip = window.catalog_chip.toolTip()
        assert window.catalog_version_label.text().startswith("v")
        assert window.catalog_updated_label.text().startswith("更新于")
        assert window.catalog_source_badge.text() in {"内置目录", "Supabase 快照", "GitHub 快照", "远程快照"}
        assert window.catalog_updated_label.text() in tip
        assert "在线更新" in tip
        assert window.catalog_chip.styleSheet() == ""
        # v0.20.1: the vague “v11 内置目录” chip now reads “模型目录 v11” and the
        # duplicate mode badge is hidden (the segmented switch shows the mode).
        assert window.catalog_name_label.text() == "模型目录"
        assert not window.catalog_source_badge.isVisible()
        assert not window.mode_label.isVisible()
    finally:
        window.close()
        qapp.processEvents()


def test_mode_switch_from_topbar_still_persists(qapp: QApplication, service) -> None:
    window = make_window(qapp, service, mode="simple")
    try:
        wait_until(qapp, lambda: window.mode_label.text() == "简单模式")
        assert window.mode_badge is window.mode_label
        assert window.mode_btn_simple.isChecked()
        assert not window.mode_btn_complex.isChecked()
        assert window.mode_btn_simple.toolTip()

        # v0.15.0：首次简单→复杂会弹确认；本测试只验证切换与持久化，预先标记已确认。
        assert window.lifecycle is not None
        window.lifecycle.settings.update({"ui": {"complex_notice_shown": True}})
        window.mode_btn_complex.click()
        wait_until(
            qapp,
            lambda: (
                window.mode_label.text() == "专业模式"
                and window.lifecycle is not None
                and window.lifecycle.settings.get().get("mode") == "complex"
                and not window._mode_busy
            ),
        )
        assert window.mode_label.text() == "专业模式"
        assert window.mode_btn_complex.isChecked()
        assert not window.mode_btn_simple.isChecked()
        assert "解锁" in window.mode_btn_complex.toolTip()

        window.mode_btn_simple.click()
        wait_until(
            qapp,
            lambda: (
                window.mode_label.text() == "简单模式"
                and window.lifecycle is not None
                and window.lifecycle.settings.get().get("mode") == "simple"
                and not window._mode_busy
            ),
        )
        assert window.mode_btn_simple.isChecked()
    finally:
        window.close()
        qapp.processEvents()


def test_default_light_theme_and_persisted_dark_preference(tmp_path: Path) -> None:
    # Missing settings file -> warm light default (no dark startup flash).
    assert read_persisted_theme(tmp_path / "missing.json") == "light"
    assert read_persisted_theme(None) == "light"
    # Corrupt file -> light default.
    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    assert read_persisted_theme(bad) == "light"
    # Saved dark preference is preserved.
    dark = tmp_path / "dark.json"
    dark.write_text('{"ui": {"theme": "dark"}}', encoding="utf-8")
    assert read_persisted_theme(dark) == "dark"
    # Saved light preference stays light.
    light = tmp_path / "light.json"
    light.write_text('{"ui": {"theme": "light"}}', encoding="utf-8")
    assert read_persisted_theme(light) == "light"


def test_topbar_theme_toggle_switches_immediately_and_persists(qapp: QApplication, service) -> None:
    window = make_window(qapp, service)
    try:
        # v0.18.0: fresh / unsaved preference starts in warm light mode.
        assert window.current_theme() == "light"
        assert window.theme_btn.text() == "深色模式"
        assert COLORS["bg"] == LIGHT["bg"]
        assert qapp.styleSheet() == build_qss(LIGHT)
        assert window.lifecycle is not None
        assert window.lifecycle.settings.get()["ui"]["theme"] == "light"
        # No inline hardcoded styles remain on theme-aware containers.
        assert window.update_banner.styleSheet() == ""
        assert window.subnav_bar.styleSheet() == ""

        window.theme_btn.click()
        qapp.processEvents()
        assert window.current_theme() == "dark"
        assert COLORS["bg"] == DARK["bg"]
        assert COLORS["card"] == DARK["card"]
        assert qapp.styleSheet() == build_qss(DARK)
        assert window.theme_btn.text() == "浅色模式"
        assert "深色" in window.theme_btn.toolTip()
        assert window.lifecycle.settings.get()["ui"]["theme"] == "dark"
        raw = window.lifecycle.paths.settings_file.read_text(encoding="utf-8")
        assert '"theme": "dark"' in raw

        # Existing pages see the new palette immediately (no restart).
        window.navigate("settings")
        settings_page = window.pages["settings"]
        assert settings_page.theme_combo is not None
        assert settings_page.theme_combo.currentData() == "dark"
        assert "深色" in settings_page.theme_state_label.text()
        settings_page.theme_combo.setCurrentIndex(settings_page.theme_combo.findData("light"))
        qapp.processEvents()
        assert window.current_theme() == "light"
        assert window.lifecycle.settings.get()["ui"]["theme"] == "light"
        assert qapp.styleSheet() == build_qss(LIGHT)
        assert settings_page.theme_combo.currentData() == "light"

        window.toast("浅色提示", "success", 800)
        assert window._toast.property("tone") == "success"
        assert window._toast.styleSheet() == ""

        window.navigate("sync")
        assert window.pages["sync"] is not None
        window.navigate("onboarding")
        onboarding = window.pages["onboarding"]
        wait_until(
            qapp,
            lambda: len(onboarding.findChildren(QFrame, "stepChip")) > 0,
            timeout=30.0,
        )
        chips = onboarding.findChildren(QFrame, "stepChip")
        assert chips, "onboarding stepper chips should exist"
        assert all(chip.styleSheet() == "" for chip in chips)
        assert {chip.property("state") for chip in chips} <= {"active", "done", "pending"}
        assert any(chip.property("state") == "active" for chip in chips)

        # Toggle button switches back to dark.
        window.theme_btn.click()
        qapp.processEvents()
        assert window.current_theme() == "dark"
        assert qapp.styleSheet() == build_qss(DARK)
        assert window.theme_btn.text() == "浅色模式"
        assert window.lifecycle.settings.get()["ui"]["theme"] == "dark"
    finally:
        apply_theme(qapp, "light")
        window.close()
        qapp.processEvents()


def test_theme_is_restored_after_restart(qapp: QApplication, service) -> None:
    first = make_window(qapp, service)
    try:
        assert first.current_theme() == "light"
        first.set_theme("dark")
        assert first.current_theme() == "dark"
        assert first.lifecycle is not None
        assert first.lifecycle.settings.get()["ui"]["theme"] == "dark"
    finally:
        first.close()
        qapp.processEvents()
    # Reset the shared QApplication to light to mimic a fresh process start.
    apply_theme(qapp, "light")

    second = make_window(qapp, service)
    try:
        # Explicitly saved dark choice survives restart (no reset to light).
        assert second.current_theme() == "dark"
        assert COLORS["bg"] == DARK["bg"]
        assert qapp.styleSheet() == build_qss(DARK)
        assert second.theme_btn.text() == "浅色模式"
        assert second.lifecycle is not None
        assert second.lifecycle.settings.get()["ui"]["theme"] == "dark"
    finally:
        apply_theme(qapp, "light")
        second.close()
        qapp.processEvents()


def test_theme_switch_rebuilds_dashboard_and_tiers_without_errors(qapp: QApplication, service) -> None:
    window = make_window(qapp, service)
    try:
        window.navigate("dashboard")
        dashboard = window.pages["dashboard"]
        wait_until(qapp, lambda: dashboard.loaded, timeout=30.0)
        window.navigate("tiers")
        tiers_page = window.pages["tiers"]
        wait_until(qapp, lambda: tiers_page.loaded and tiers_page.current_plan() is not None, timeout=30.0)
        window.set_theme("dark")
        qapp.processEvents()
        dashboard.on_theme_changed()
        tiers_page.on_theme_changed()
        qapp.processEvents()
        assert window.current_theme() == "dark"
        # Rebuilt tier tab still exists and is checkable; stat accents resolved.
        tabs = tiers_page.findChildren(QPushButton)
        assert any(btn.property("tierTab") == "true" for btn in tabs)
        assert COLORS["on_tier"] == DARK["on_tier"]
    finally:
        apply_theme(qapp, "light")
        window.close()
        qapp.processEvents()


def test_settings_page_has_theme_combo_with_validation_friendly_options(qapp: QApplication, service) -> None:
    window = make_window(qapp, service)
    try:
        window.navigate("settings")
        page = window.pages["settings"]
        combos = [c for c in page.findChildren(QComboBox) if c is page.theme_combo]
        assert len(combos) == 1
        combo = page.theme_combo
        assert [combo.itemData(i) for i in range(combo.count())] == ["light", "dark"]
        assert combo.currentData() == "light"
        page.apply_theme_choice("dark")
        qapp.processEvents()
        assert window.current_theme() == "dark"
        assert combo.currentData() == "dark"
        assert window.lifecycle is not None
        assert window.lifecycle.settings.get()["ui"]["theme"] == "dark"
        # Invalid choice normalizes to the warm-light default.
        page.apply_theme_choice("not-a-theme")
        qapp.processEvents()
        assert window.current_theme() == "light"
    finally:
        apply_theme(qapp, "light")
        window.close()
        qapp.processEvents()


def test_badge_and_make_icon_work_in_both_themes(qapp: QApplication) -> None:
    b = Badge("新", "lime")
    try:
        for theme in ("dark", "light"):
            apply_theme(qapp, theme)
            b.set_state("新", "lime")
            assert b.text() == "新"
            assert b.property("tone") == "lime"
            assert b.styleSheet() == ""
    finally:
        apply_theme(qapp, "light")


def test_simple_community_nav_does_not_highlight_unrelated_entry(qapp: QApplication, service) -> None:
    """v0.20.1: 简单首页 → AI 新鲜事 has no sidebar entry; no wrong row may stay checked."""

    window = make_window(qapp, service, mode="simple")
    try:
        window.navigate("dashboard")
        assert any(btn.isChecked() for btn in window.nav_buttons.values())
        # v0.29.2: 简单模式侧栏不再有工作台入口；从首页进入工作台时不高亮任何侧栏项。
        window.navigate("workbench")
        assert not any(btn.isChecked() for btn in window.nav_buttons.values())
        window.navigate("community")
        qapp.processEvents()
        assert window.top_title.text() == "AI 新鲜事"
        assert window.top_sub.text() == "看看 AI 圈最近的新鲜事，点标题就能看原文"
        assert not any(btn.isChecked() for btn in window.nav_buttons.values())
    finally:
        window.close()
        qapp.processEvents()
