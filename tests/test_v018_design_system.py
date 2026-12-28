"""v0.18.0 warm design-system regression tests.

Covers: warm light / warm dark tokens, default-light startup resolution,
WCAG contrast of key pairs, desaturated semantic colours, no neon green,
1px borders / 10–16px radii / spacing scales, no hardcoded colours on pages,
and light/dark smoke checks for the key simple + professional pages.
"""

from __future__ import annotations

import colorsys
import os
import re
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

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
    apply_theme,
    build_qss,
    read_persisted_theme,
    tier_color,
)
from local_ai_hub.lifecycle.services.settings_service import (  # noqa: E402
    DEFAULT_SETTINGS,
    SettingsService,
)

ROOT = Path(__file__).resolve().parents[1]
DESKTOP_DIR = ROOT / "src" / "local_ai_hub" / "desktop"

_LEGACY_NEONS = (
    "#d9ff5b",
    "#e8ff8f",
    "#67e8a2",
    "#8df0b8",
    "#5eeaff",
    "#ffb84d",
    "#ff5c7a",
    "#ff6b7d",
    "#ff8f9d",
    "rgba(217, 255, 91",
    "rgba(103, 232, 162",
    "rgba(94, 234, 255",
)
_BRAND_KEYS = {
    "brand_bg_top",
    "brand_bg_mid",
    "brand_bg_bottom",
    "brand_border",
    "brand_blue_light",
    "brand_blue",
    "brand_cyan_light",
    "brand_cyan",
    "brand_lavender_light",
    "brand_lavender",
}


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-v018-tests"])
    apply_theme(app, "light")
    return app


@pytest.fixture(autouse=True)
def _light_default(qapp: QApplication, monkeypatch) -> None:
    monkeypatch.setenv("LAH_SKIP_ONBOARDING", "1")
    apply_theme(qapp, "light")
    yield
    apply_theme(qapp, "light")


def wait_until(qapp: QApplication, predicate, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


def _rgb(value: str) -> tuple[int, int, int]:
    hx = value.lstrip("#")
    return int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)


def _hsv(value: str) -> tuple[float, float, float]:
    r, g, b = (c / 255.0 for c in _rgb(value))
    return colorsys.rgb_to_hsv(r, g, b)


def _hue_deg(value: str) -> float:
    return _hsv(value)[0] * 360.0


def _lum(value: str) -> float:
    r, g, b = (c / 255.0 for c in _rgb(value))

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast(a: str, b: str) -> float:
    la, lb = _lum(a), _lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _new_window(qapp: QApplication, service, mode: str = "complex") -> MainWindow:
    SettingsService(service.paths.data_dir / "lifecycle" / "settings.json").set_mode(mode)
    window = MainWindow(service)
    window.resize(1420, 920)
    window.show()
    qapp.processEvents()
    return window


# --------------------------------------------------------------------------- tokens
def test_warm_palettes_and_design_scales() -> None:
    assert DEFAULT_THEME == "light"
    assert set(DARK) == set(LIGHT)
    assert set(THEMES) == {"light", "dark"}
    # Warm light: r >= g >= b on key surfaces (cream / sand / warm white).
    for key in ("bg", "card", "card_flat", "sidebar", "hero_end"):
        r, g, b = _rgb(LIGHT[key])
        assert r >= g >= b, f"light {key} should be warm"
    assert LIGHT["bg"] == "#f6f2ea"
    assert LIGHT["card"] == "#fffdf8"
    # Warm dark: layered warm charcoal, never pure black.
    for key in ("bg", "sidebar", "card", "card_flat", "input"):
        r, g, b = _rgb(DARK[key])
        assert r >= g >= b and max(r, g, b) > 12, f"dark {key} should be warm charcoal"
    assert _lum(DARK["bg"]) > 0.004
    assert DARK["bg"] != "#000000"
    # 4/8/12/16/24/32 spacing grid, 10–16px radii, restrained type scale.
    assert SPACING_SCALE == (4, 8, 12, 16, 24, 32)
    assert set(RADIUS_SCALE.values()) == {8, 10, 12, 15, 16}
    assert TYPE_SCALE["pageTitle"] == 26 and TYPE_SCALE["body"] == 13
    assert TYPE_SCALE["h2"] < TYPE_SCALE["pageTitle"] and TYPE_SCALE["small"] < TYPE_SCALE["body"]


def test_no_neon_green_or_high_saturation_tokens() -> None:
    for name, palette in THEMES.items():
        for key, value in palette.items():
            if key in _BRAND_KEYS or not value.startswith("#"):
                continue
            sat, val = _hsv(value)[1], _hsv(value)[2]
            assert not (sat >= 0.50 and val >= 0.85), f"{name}.{key}={value} is neon-like"
        # Semantic success colours are muted olive / sage, never fluorescent.
        for key in (
            "green",
            "ok_fg",
            "badge_lime_fg",
            "badge_green_fg",
            "update_banner_fg",
            "toast_ok_fg",
            "step_done_border",
            "badge_lime_bg",
            "badge_green_bg",
        ):
            value = palette[key]
            if value.startswith("#"):
                hue = _hue_deg(value)
                sat = _hsv(value)[1]
                assert 55 <= hue <= 185, f"{name}.{key} should be olive/teal, hue={hue}"
                assert sat <= 0.38, f"{name}.{key} saturation too high: {sat}"
        # Main accent is copper / terracotta, not green.
        accent_hue = _hue_deg(palette["accent"])
        assert accent_hue <= 55 or accent_hue >= 330, f"{name}.accent hue={accent_hue}"
        # Legacy tier neon greens map to muted olive / teal in both themes.
        for legacy in ("#34d399", "#67e8a2", "#d9ff5b", "#5eeaff"):
            mapped = tier_color(legacy)
            assert mapped != legacy
            if mapped.startswith("#"):
                assert not (_hsv(mapped)[1] >= 0.50 and _hsv(mapped)[2] >= 0.85)


def test_no_neon_colors_hardcoded_outside_theme() -> None:
    offenders: list[str] = []
    for path in sorted(DESKTOP_DIR.rglob("*.py")):
        if path.name == "theme.py":
            continue
        text = path.read_text(encoding="utf-8").lower()
        for neon in _LEGACY_NEONS:
            if neon in text:
                offenders.append(f"{path.relative_to(DESKTOP_DIR)}: {neon}")
    assert offenders == []
    # Pages avoid inline hex / rgb colours (existing v0.12 guard extended to v0.18).
    pattern = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)")
    inline: list[str] = []
    for path in sorted(DESKTOP_DIR.rglob("*.py")):
        if path.name == "theme.py":
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                inline.append(f"{path.relative_to(DESKTOP_DIR)}:{lineno}: {line.strip()}")
    assert inline == []


# --------------------------------------------------------------------------- contrast
def test_wcag_contrast_and_desaturated_semantics_both_themes() -> None:
    for name, t in THEMES.items():
        for surface in ("bg", "card", "card_flat", "sidebar", "input"):
            assert _contrast(t["fg"], t[surface]) >= 7.0, f"{name}: fg on {surface}"
        for surface in ("bg", "card", "input"):
            assert _contrast(t["muted_fg"], t[surface]) >= 4.5, f"{name}: muted on {surface}"
        for surface in ("bg", "card", "card_flat", "sidebar", "input"):
            assert _contrast(t["faint_fg"], t[surface]) >= 4.5, f"{name}: faint on {surface}"
        for token in ("error_fg", "warn_fg", "ok_fg", "accent"):
            assert _contrast(t[token], t["card"]) >= 4.5, f"{name}: {token} on card"
        assert _contrast(t["btn_fg"], t["btn_bg"]) >= 7.0
        assert _contrast(t["btn_fg"], t["btn_hover_bg"]) >= 7.0
        assert _contrast(t["on_accent"], t["accent"]) >= 4.5
        assert _contrast(t["on_accent"], t["accent_hover"]) >= 4.5
        assert _contrast(t["danger_fg"], t["danger_bg"]) >= 4.5
        assert _contrast(t["danger_fg"], t["danger_hover_bg"]) >= 4.5
        assert _contrast(t["on_danger"], t["danger_solid"]) >= 4.5
        assert _contrast(t["on_danger"], t["danger_solid_hover"]) >= 4.5
        assert _contrast(t["checkbox_fg"], t["input"]) >= 7.0
        assert _contrast(t["list_item_fg"], t["card_flat"]) >= 7.0
        for token in ("toast_ok_fg", "toast_error_fg", "toast_warn_fg"):
            assert _contrast(t[token], t["toast_bg"]) >= 4.5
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
            assert _contrast(t[badge], t["card"]) >= 4.5, f"{name}: {badge}"
        # Semantic accents are desaturated (not bright saturated primaries).
        for token in ("red", "amber", "green", "cyan", "blue", "purple", "rose"):
            sat, val = _hsv(t[token])[1], _hsv(t[token])[2]
            assert sat <= 0.55 and val <= 0.86, f"{name}.{token} too vivid: s={sat:.2f} v={val:.2f}"
    assert _contrast(LIGHT["fg"], LIGHT["bg"]) >= 12.0
    assert _contrast(LIGHT["muted_fg"], LIGHT["card"]) >= 5.0


# --------------------------------------------------------------------------- default light
def test_default_light_fresh_settings_and_saved_dark_preserved(tmp_path: Path, qapp: QApplication) -> None:
    assert DEFAULT_SETTINGS["ui"]["theme"] == "light"
    svc = SettingsService(tmp_path / "settings.json")
    assert svc.get()["ui"]["theme"] == "light"
    assert svc.describe()["ui"]["theme"] == "light"
    assert read_persisted_theme(tmp_path / "settings.json") == "light"
    # Missing preference -> light; explicit dark -> dark.
    svc.set_theme("dark")
    assert read_persisted_theme(tmp_path / "settings.json") == "dark"
    assert SettingsService(tmp_path / "settings.json").get()["ui"]["theme"] == "dark"
    assert read_persisted_theme(tmp_path / "none.json") == "light"
    bad = tmp_path / "bad.json"
    bad.write_text("{oops", encoding="utf-8")
    assert read_persisted_theme(bad) == "light"


def test_fresh_window_starts_light_and_saved_dark_window_stays_dark(qapp: QApplication, service) -> None:
    window = _new_window(qapp, service)
    try:
        assert window.current_theme() == "light"
        assert COLORS["bg"] == LIGHT["bg"]
        assert qapp.styleSheet() == build_qss(LIGHT)
        assert window.lifecycle is not None
        assert window.lifecycle.settings.get()["ui"]["theme"] == "light"
        assert window.theme_btn.text() == "深色模式"
    finally:
        window.close()
        qapp.processEvents()

    # Simulate a user who explicitly saved dark.
    SettingsService(service.paths.data_dir / "lifecycle" / "settings.json").set_theme("dark")
    apply_theme(qapp, "light")  # fresh process starts from default before reading settings
    dark_window = _new_window(qapp, service)
    try:
        assert dark_window.current_theme() == "dark"
        assert COLORS["bg"] == DARK["bg"]
        assert qapp.styleSheet() == build_qss(DARK)
        assert dark_window.theme_btn.text() == "浅色模式"
    finally:
        dark_window.close()
        qapp.processEvents()
        apply_theme(qapp, "light")


# --------------------------------------------------------------------------- page smoke / QSS
def test_qss_system_has_soft_borders_radii_and_all_control_rules() -> None:
    for name, tokens in THEMES.items():
        qss = build_qss(tokens)
        assert "$" not in qss, f"{name}: unresolved placeholder"
        for rule in (
            "QFrame#card {",
            "QFrame#hero {",
            'QPushButton[variant="primary"]',
            'QPushButton[variant="danger"]',
            'QPushButton[variant="dangerSolid"]',
            'QPushButton[nav="true"]:checked',
            'QPushButton[pill="true"]',
            "QLineEdit, QPlainTextEdit, QTextEdit, QComboBox",
            "QCheckBox::indicator",
            "QProgressBar::chunk",
            "QScrollBar::handle:vertical:hover",
            "QTableWidget",
            "QHeaderView::section",
            "QListWidget::item:selected",
            "QMenu::item:selected",
            "QToolTip",
            "QFrame#skeletonBar",
            "QFrame#logBox",
            "QLabel#toast",
        ):
            assert rule in qss, f"{name}: missing {rule}"
        assert "border-radius: 16px" in qss and "border-radius: 10px" in qss and "border-radius: 12px" in qss
        assert "border: 2px" not in qss and "border: 3px" not in qss
        # No neon hex from the old dark console palette leaks into QSS.
        for neon in _LEGACY_NEONS:
            assert neon not in qss.lower()


def _assert_token_inline_colors(root: QWidget) -> None:
    """Inline styles may reference palette tokens (tier/stats), never raw hex."""

    allowed = {str(v).lower() for v in COLORS.values() if str(v).startswith("#")}
    pattern = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)")
    offenders: list[str] = []
    for widget in [root, *root.findChildren(QWidget)]:
        style = widget.styleSheet()
        if not style:
            continue
        for match in pattern.findall(style):
            if match.lower() not in allowed:
                offenders.append(f"{type(widget).__name__}#{widget.objectName()}: {match} in {style[:100]}")
    assert offenders == [], "inline colours must come from theme tokens:\n" + "\n".join(offenders)


def test_professional_key_pages_smoke_in_light_and_dark(qapp: QApplication, service) -> None:
    window = _new_window(qapp, service, mode="complex")
    try:
        for key in ("dashboard", "workbench", "settings", "community", "works"):
            window.navigate(key)
            qapp.processEvents()
            assert window.pages.get(key) is not None
            _assert_token_inline_colors(window)
        community = window.pages["community"]
        wait_until(qapp, lambda: community._loaded and community._refresh_btn.isEnabled(), timeout=30.0)
        window.navigate("dashboard")
        dashboard = window.pages["dashboard"]
        wait_until(qapp, lambda: dashboard.loaded, timeout=30.0)
        assert window.top_title.styleSheet() == ""
        assert window.findChild(QWidget, "navScroll") is not None
        assert qapp.styleSheet() == build_qss(LIGHT)

        window.set_theme("dark", persist=False)
        qapp.processEvents()
        assert qapp.styleSheet() == build_qss(DARK)
        for key in ("dashboard", "workbench", "settings", "community", "works"):
            window.navigate(key)
            qapp.processEvents()
            _assert_token_inline_colors(window)
        assert COLORS["bg"] == DARK["bg"]
    finally:
        window.close()
        qapp.processEvents()
        apply_theme(qapp, "light")


def test_simple_mode_key_pages_smoke_in_light_and_dark(qapp: QApplication, service) -> None:
    window = _new_window(qapp, service, mode="simple")
    try:
        for key in ("dashboard", "workbench", "works", "model_plaza", "drama", "settings"):
            window.navigate(key)
            qapp.processEvents()
            assert window.pages.get(key) is not None
            _assert_token_inline_colors(window)
        assert qapp.styleSheet() == build_qss(LIGHT)
        window.set_theme("dark", persist=False)
        qapp.processEvents()
        assert qapp.styleSheet() == build_qss(DARK)
        for key in ("dashboard", "workbench", "works", "model_plaza", "drama", "settings"):
            window.navigate(key)
            qapp.processEvents()
            _assert_token_inline_colors(window)
        # Theme choice lives in the topbar (simple settings has no duplicate combo);
        # the animations toggle remains present after the redesign.
        settings_page = window.pages["settings"]
        assert window.theme_btn.text() == "浅色模式"
        assert hasattr(settings_page, "_animations_switch")
    finally:
        window.close()
        qapp.processEvents()
        apply_theme(qapp, "light")
