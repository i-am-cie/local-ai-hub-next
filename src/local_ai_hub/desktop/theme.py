# ruff: noqa: E501 - QSS rules stay one selector block per line for readability.
"""Warm, low-glare desktop design system for Local AI Hub (v0.18.0).

Two complete token themes drive every Qt widget through global QSS and
``COLORS``:

* ``light`` — warm parchment / cream surfaces, warm-white cards, sand borders,
  warm charcoal text and restrained terracotta / copper accents.
* ``dark``  — layered warm charcoal surfaces, low-contrast warm grey text and
  low-saturation copper / amber accents (never pure black + neon green).

Semantic colours (success / warning / error / info) are desaturated in both
themes, and all text pairs are checked by ``tests/test_theme.py`` against WCAG
AA/AAA contrast.  Widgets use semantic token names; pages must not hardcode
hex/rgb colours.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from string import Template

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QWidget

#: Default theme for fresh installs and missing preferences (warm light).
DEFAULT_THEME = "light"
VALID_THEMES = ("light", "dark")

#: Design-system scales (single source of truth for docs and regression tests).
SPACING_SCALE = (4, 8, 12, 16, 24, 32)
RADIUS_SCALE = {"sm": 8, "md": 10, "lg": 12, "xl": 16, "pill": 15}
TYPE_SCALE = {
    "pageTitle": 26,
    "heroTitle": 24,
    "h2": 15,
    "h3": 13,
    "body": 13,
    "muted": 12.5,
    "small": 11.5,
    "kpi": 26,
}

#: Warm light theme — parchment / cream / sand / charcoal / terracotta.
LIGHT: dict[str, str] = {
    # surfaces & chrome
    "bg": "#f6f2ea",
    "sidebar": "#f0ebe1",
    "topbar": "#f6f2ea",
    "card": "#fffdf8",
    "card_flat": "#faf6ef",
    "card_hover": "#f3ede3",
    "input": "#fffdf9",
    "fg": "#2b2621",
    "muted_fg": "#655b50",
    "faint_fg": "#70665a",
    # borders
    "border": "#e2d9cb",
    "border_strong": "#ccbfae",
    "sidebar_border": "#e1d8ca",
    "topbar_border": "#e5ddd0",
    "card_border": "#e8e0d4",
    "card_flat_border": "#ece5db",
    "hero_start": "#fffdf8",
    "hero_end": "#f4ede2",
    "hero_border": "#e0d4c2",
    "tier_card": "#fcf9f3",
    "tier_card_border": "#e6ddd0",
    "tier_active_bg": "#f4e6d9",
    "mode_selected_bg": "rgba(156, 86, 52, 0.09)",
    "divider": "#e7dfd3",
    # accents & semantic colours
    "accent": "#9c5634",
    "accent_hover": "#84452a",
    "accent_dim": "#f1e1d5",
    "cyan": "#47726f",
    "blue": "#4d6988",
    "amber": "#876642",
    "rose": "#9e5656",
    "purple": "#6f5d86",
    "green": "#5a6e4f",
    "red": "#9d524c",
    "on_accent": "#fffdf8",
    "on_tier": "#fffdf8",
    "on_danger": "#fffdf8",
    "mono_fg": "#3a332c",
    "error_fg": "#98534d",
    "warn_fg": "#825f3a",
    "ok_fg": "#4e6545",
    # badges
    "badge_bg": "#f3eee6",
    "badge_fg": "#554c42",
    "badge_gray_bg": "#f2eee7",
    "badge_gray_fg": "#5e554a",
    "badge_gray_border": "#ddd4c6",
    "badge_lime_bg": "rgba(101, 112, 72, 0.13)",
    "badge_lime_fg": "#56613e",
    "badge_lime_border": "rgba(101, 112, 72, 0.30)",
    "badge_green_bg": "rgba(90, 110, 79, 0.13)",
    "badge_green_fg": "#486040",
    "badge_green_border": "rgba(90, 110, 79, 0.30)",
    "badge_cyan_bg": "rgba(71, 114, 111, 0.11)",
    "badge_cyan_fg": "#3f6664",
    "badge_cyan_border": "rgba(71, 114, 111, 0.28)",
    "badge_blue_bg": "rgba(77, 105, 136, 0.11)",
    "badge_blue_fg": "#405b78",
    "badge_blue_border": "rgba(77, 105, 136, 0.28)",
    "badge_amber_bg": "rgba(143, 97, 40, 0.11)",
    "badge_amber_fg": "#7c5220",
    "badge_amber_border": "rgba(143, 97, 40, 0.28)",
    "badge_red_bg": "rgba(161, 73, 67, 0.10)",
    "badge_red_fg": "#913f39",
    "badge_red_border": "rgba(161, 73, 67, 0.28)",
    "badge_purple_bg": "rgba(111, 93, 134, 0.11)",
    "badge_purple_fg": "#5f4f74",
    "badge_purple_border": "rgba(111, 93, 134, 0.28)",
    # toast / tooltip
    "toast_bg": "#fffdf8",
    "toast_border": "#d3c7b7",
    "toast_ok_fg": "#486040",
    "toast_error_fg": "#913f39",
    "toast_warn_fg": "#7c5220",
    # buttons
    "btn_bg": "#fffdf9",
    "btn_border": "#d8cebf",
    "btn_hover_bg": "#f4eee4",
    "btn_hover_border": "#c4b6a3",
    "btn_pressed_bg": "#ece4d7",
    "btn_fg": "#2e2822",
    "disabled_fg": "#9e9182",
    "disabled_bg": "#f1ebe2",
    "primary_disabled_bg": "#dccfc1",
    "primary_disabled_fg": "#8b7b6c",
    "ghost_hover_bg": "#efe8dd",
    "nav_checked_bg": "rgba(156, 86, 52, 0.10)",
    "danger_bg": "#fbf0ec",
    "danger_border": "#e3c0b5",
    "danger_hover_bg": "#f7e4dd",
    "danger_hover_border": "#d5a696",
    "danger_fg": "#963e38",
    "danger_solid": "#a24a44",
    "danger_solid_hover": "#8b3c37",
    # pills
    "pill_bg": "#fbf8f2",
    "pill_border": "#dcd2c3",
    "pill_hover_fg": "#2e2822",
    "tab_checked_fg": "#fffdf8",
    # inputs
    "input_border": "#d6cbba",
    "input_disabled_border": "#e8e0d4",
    "combo_popup_bg": "#fffdf8",
    "combo_sel_bg": "#f1e5d7",
    "checkbox_fg": "#2e2822",
    # progress / scrollbars / tables / lists
    "progress_bg": "#e9e1d4",
    "scroll_handle": "#d2c5b4",
    "scroll_handle_hover": "#b7a691",
    "table_alt_bg": "#f9f5ee",
    "table_grid": "#eee6db",
    "table_border": "#e3d9cb",
    "table_sel_bg": "#f1e4d5",
    "header_bg": "#f3ede3",
    "header_border": "#e4dacd",
    "list_item_fg": "#3a332c",
    "list_selected_bg": "rgba(156, 86, 52, 0.11)",
    "menu_bg": "#fffdf8",
    "menu_border": "#d6cab9",
    "menu_sel_bg": "#f2e7da",
    "splitter": "#e5dccf",
    # custom-painted widgets
    "brand_tile": "#f2ebe0",
    # app mark: kept identical across themes so it matches app.ico
    "brand_bg_top": "#ffffff",
    "brand_bg_mid": "#f4f8ff",
    "brand_bg_bottom": "#e6f0ff",
    "brand_border": "#d2e1f5",
    "brand_blue_light": "#74b0ff",
    "brand_blue": "#4384f2",
    "brand_cyan_light": "#96e2f7",
    "brand_cyan": "#57c0e8",
    "brand_lavender_light": "#c8bdff",
    "brand_lavender": "#9a8cf0",
    "ring_track": "#e2d8c9",
    "toggle_off_track": "#d4c7b6",
    "toggle_off_thumb": "#fffdf8",
    "toggle_disabled_track": "#e9e1d5",
    "toggle_disabled_thumb": "#c0b2a0",
    # update banner / rows / onboarding atoms / top chips
    "update_banner_bg": "#eef0e4",
    "update_banner_fg": "#486040",
    "update_banner_border": "#cfd5bd",
    "chip_bg": "#fcf9f3",
    "chip_border": "#dcd1c1",
    "selected_row_bg": "rgba(156, 86, 52, 0.06)",
    "step_active_bg": "rgba(156, 86, 52, 0.10)",
    "step_done_bg": "rgba(90, 110, 79, 0.08)",
    "step_done_border": "rgba(90, 110, 79, 0.30)",
    "log_bg": "#f7f2e9",
    "sidebar_version_fg": "#756a5d",
    "skeleton_bg": "#e8dfd2",
}

#: Warm dark theme — layered charcoal / warm black / copper / muted sage.
DARK: dict[str, str] = {
    # surfaces & chrome
    "bg": "#181614",
    "sidebar": "#141210",
    "topbar": "#181614",
    "card": "#211e1a",
    "card_flat": "#1c1916",
    "card_hover": "#28241f",
    "input": "#1d1a17",
    "fg": "#ece6dc",
    "muted_fg": "#afa395",
    "faint_fg": "#988d80",
    # borders
    "border": "#302b25",
    "border_strong": "#463f37",
    "sidebar_border": "#2a2621",
    "topbar_border": "#292520",
    "card_border": "#322d27",
    "card_flat_border": "#2b2722",
    "hero_start": "#25211d",
    "hero_end": "#1d1a17",
    "hero_border": "#39322b",
    "tier_card": "#1f1c18",
    "tier_card_border": "#2d2823",
    "tier_active_bg": "#2b221c",
    "mode_selected_bg": "rgba(201, 139, 100, 0.12)",
    "divider": "#2b2722",
    # accents & semantic colours
    "accent": "#cb8f68",
    "accent_hover": "#dca682",
    "accent_dim": "#3a2b22",
    "cyan": "#8faeaa",
    "blue": "#94aac4",
    "amber": "#d2a56b",
    "rose": "#cc9292",
    "purple": "#b5a4ca",
    "green": "#9fb18f",
    "red": "#d79f98",
    "on_accent": "#1b1511",
    "on_tier": "#1b1511",
    "on_danger": "#fff8f4",
    "mono_fg": "#dcd5cb",
    "error_fg": "#e3aca4",
    "warn_fg": "#deb886",
    "ok_fg": "#b5c5a6",
    # badges
    "badge_bg": "#2a2520",
    "badge_fg": "#c9bfb2",
    "badge_gray_bg": "#26221e",
    "badge_gray_fg": "#b4a99b",
    "badge_gray_border": "#3d3730",
    "badge_lime_bg": "rgba(159, 177, 143, 0.13)",
    "badge_lime_fg": "#b4c2a4",
    "badge_lime_border": "rgba(159, 177, 143, 0.28)",
    "badge_green_bg": "rgba(159, 177, 143, 0.13)",
    "badge_green_fg": "#b5c5a6",
    "badge_green_border": "rgba(159, 177, 143, 0.28)",
    "badge_cyan_bg": "rgba(143, 174, 170, 0.13)",
    "badge_cyan_fg": "#a7c0bc",
    "badge_cyan_border": "rgba(143, 174, 170, 0.28)",
    "badge_blue_bg": "rgba(148, 170, 196, 0.13)",
    "badge_blue_fg": "#b1c3d8",
    "badge_blue_border": "rgba(148, 170, 196, 0.28)",
    "badge_amber_bg": "rgba(210, 165, 107, 0.13)",
    "badge_amber_fg": "#ddbb8d",
    "badge_amber_border": "rgba(210, 165, 107, 0.28)",
    "badge_red_bg": "rgba(215, 159, 152, 0.12)",
    "badge_red_fg": "#e2b2ab",
    "badge_red_border": "rgba(215, 159, 152, 0.28)",
    "badge_purple_bg": "rgba(181, 164, 202, 0.13)",
    "badge_purple_fg": "#c9bcda",
    "badge_purple_border": "rgba(181, 164, 202, 0.28)",
    # toast / tooltip
    "toast_bg": "#25211d",
    "toast_border": "#3e3730",
    "toast_ok_fg": "#c2d0b4",
    "toast_error_fg": "#e4b1a9",
    "toast_warn_fg": "#dfbc8d",
    # buttons
    "btn_bg": "#25211e",
    "btn_border": "#3c352e",
    "btn_hover_bg": "#2e2924",
    "btn_hover_border": "#4e453c",
    "btn_pressed_bg": "#201d1a",
    "btn_fg": "#ede7dd",
    "disabled_fg": "#71685e",
    "disabled_bg": "#1d1a17",
    "primary_disabled_bg": "#3a2d26",
    "primary_disabled_fg": "#8e7c6e",
    "ghost_hover_bg": "#26221e",
    "nav_checked_bg": "rgba(201, 139, 100, 0.13)",
    "danger_bg": "#2f1e1c",
    "danger_border": "#5c3732",
    "danger_hover_bg": "#3c2522",
    "danger_hover_border": "#764842",
    "danger_fg": "#e3aca4",
    "danger_solid": "#a85049",
    "danger_solid_hover": "#a34c45",
    # pills
    "pill_bg": "#1d1a17",
    "pill_border": "#37312a",
    "pill_hover_fg": "#ede7dd",
    "tab_checked_fg": "#1b1511",
    # inputs
    "input_border": "#3a342d",
    "input_disabled_border": "#2b2722",
    "combo_popup_bg": "#25211d",
    "combo_sel_bg": "#312a24",
    "checkbox_fg": "#ede7dd",
    # progress / scrollbars / tables / lists
    "progress_bg": "#2c2823",
    "scroll_handle": "#3b352e",
    "scroll_handle_hover": "#51483f",
    "table_alt_bg": "#1e1b18",
    "table_grid": "#2a2621",
    "table_border": "#2e2924",
    "table_sel_bg": "#30271f",
    "header_bg": "#221f1b",
    "header_border": "#2f2a24",
    "list_item_fg": "#ddd5ca",
    "list_selected_bg": "rgba(201, 139, 100, 0.13)",
    "menu_bg": "#25211d",
    "menu_border": "#3c352e",
    "menu_sel_bg": "#312a24",
    "splitter": "#292520",
    # custom-painted widgets
    "brand_tile": "#1e1915",
    # app mark: kept identical across themes so it matches app.ico
    "brand_bg_top": "#ffffff",
    "brand_bg_mid": "#f4f8ff",
    "brand_bg_bottom": "#e6f0ff",
    "brand_border": "#d2e1f5",
    "brand_blue_light": "#74b0ff",
    "brand_blue": "#4384f2",
    "brand_cyan_light": "#96e2f7",
    "brand_cyan": "#57c0e8",
    "brand_lavender_light": "#c8bdff",
    "brand_lavender": "#9a8cf0",
    "ring_track": "#322d27",
    "toggle_off_track": "#3f3831",
    "toggle_off_thumb": "#d8cdbf",
    "toggle_disabled_track": "#2b2621",
    "toggle_disabled_thumb": "#5a5046",
    # update banner / rows / onboarding atoms / top chips
    "update_banner_bg": "#22261d",
    "update_banner_fg": "#b5c5a6",
    "update_banner_border": "#384031",
    "chip_bg": "#1d1a17",
    "chip_border": "#37312a",
    "selected_row_bg": "rgba(201, 139, 100, 0.06)",
    "step_active_bg": "rgba(201, 139, 100, 0.11)",
    "step_done_bg": "rgba(159, 177, 143, 0.08)",
    "step_done_border": "rgba(159, 177, 143, 0.30)",
    "log_bg": "#151311",
    "sidebar_version_fg": "#95897b",
    "skeleton_bg": "#2a2520",
}

THEMES: dict[str, dict[str, str]] = {"dark": DARK, "light": LIGHT}

#: Live palette, mutated in place by :func:`apply_theme` so every module that
#: imported ``COLORS`` sees the currently active theme on the next paint.
COLORS: dict[str, str] = dict(THEMES[DEFAULT_THEME])

#: Theme-aware equivalents for legacy neon tier colors embedded in tiers.json.
#: Both themes intentionally map neon greens to muted olive / teal tones.
_TIER_LIGHT_MAP = {
    "#34d399": "#5a6e4f",
    "#38bdf8": "#47726f",
    "#f59e0b": "#8f6128",
    "#f43f5e": "#a14943",
    "#67e8a2": "#5a6e4f",
    "#5eeaff": "#47726f",
    "#d9ff5b": "#9c5634",
    "#a78bfa": "#6f5d86",
    "#8b5cf6": "#6f5d86",
    "#22d3ee": "#47726f",
    "#10b981": "#5a6e4f",
    "#a3e635": "#5a6e4f",
    "#84cc16": "#5a6e4f",
    "#fb7185": "#a14943",
}
_TIER_DARK_MAP = {
    "#34d399": "#9fb18f",
    "#38bdf8": "#8faeaa",
    "#f59e0b": "#d2a56b",
    "#f43f5e": "#d79f98",
    "#67e8a2": "#9fb18f",
    "#5eeaff": "#8faeaa",
    "#d9ff5b": "#cb8f68",
    "#a78bfa": "#b5a4ca",
    "#8b5cf6": "#b5a4ca",
    "#22d3ee": "#8faeaa",
    "#10b981": "#9fb18f",
    "#a3e635": "#9fb18f",
    "#84cc16": "#9fb18f",
    "#fb7185": "#d79f98",
}

TIER_TONE = {
    "easy": "cyan",
    "balanced": "lime",
    "hard": "amber",
    "extreme": "rose",
}

QSS_TEMPLATE = Template(r"""
/* v0.18.0 warm design system: 1px sand / charcoal borders, 10–16px radii,
   4/8/12/16/24/32 spacing. Buttons never paint a focus square after clicks;
   inputs and dropdowns keep an accent outline as the visible focus cue. */
QPushButton:focus, QToolButton:focus, QCheckBox:focus, QRadioButton:focus {
    outline: 0;
    outline-offset: 0;
}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus,
QSpinBox:focus, QDoubleSpinBox:focus {
    outline: 1px solid $accent;
    outline-offset: 1px;
}
QWidget {
    color: $fg;
    font-family: "Microsoft YaHei UI", "Segoe UI", "Segoe UI Symbol", "Segoe UI Emoji", "PingFang SC", sans-serif;
    font-size: 13px;
}
QMainWindow, QDialog, QWidget#root, QWidget#pageRoot, QWidget#scrollBody, QScrollArea {
    background: $bg;
}
QScrollArea > QWidget > QWidget { background: $bg; }
QScrollArea#navScroll, QScrollArea#navScroll > QWidget > QWidget { background: transparent; }
QWidget#sidebar { background: $sidebar; border-right: 1px solid $sidebar_border; }
QFrame#topbar { background: $topbar; border-bottom: 1px solid $topbar_border; }
QFrame#subnavBar { background: $topbar; border-bottom: 1px solid $border; }
QFrame#updateBanner { background: $update_banner_bg; border-bottom: 1px solid $update_banner_border; }
QLabel#updateBannerLabel { color: $update_banner_fg; font-weight: 600; }
QFrame#card { background: $card; border: 1px solid $card_border; border-radius: 16px; }
QFrame#cardFlat { background: $card_flat; border: 1px solid $card_flat_border; border-radius: 12px; }
QFrame#hero {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 $hero_start, stop:1 $hero_end);
    border: 1px solid $hero_border;
    border-radius: 16px;
}
QFrame#tierCard { background: $tier_card; border: 1px solid $tier_card_border; border-radius: 12px; }
QFrame#tierCard[active="true"] { border: 1px solid $accent; background: $tier_active_bg; }
QFrame#modeCard { background: $tier_card; border: 1px solid $tier_card_border; border-radius: 12px; }
QFrame#modeCard[selected="true"] { border: 1px solid $accent; background: $mode_selected_bg; }
QFrame#modeCard[clickable="true"]:hover { border-color: $border_strong; }
QFrame#modeCard[clickable="true"][selected="true"]:hover { border-color: $accent_hover; }
QFrame#divider { background: $divider; max-height: 1px; min-height: 1px; border: none; }
QFrame#topChip { background: $chip_bg; border: 1px solid $chip_border; border-radius: 14px; }
QFrame#stepChip { background: $card_flat; border: 1px solid $card_border; border-radius: 10px; }
QFrame#stepChip[state="active"] { background: $step_active_bg; border: 1px solid $accent; }
QFrame#stepChip[state="done"] { background: $step_done_bg; border: 1px solid $step_done_border; }
QFrame#assetRow { background: $card_flat; border: 1px solid $card_flat_border; border-radius: 10px; }
QFrame#optRow { background: $card_flat; border: 1px solid $card_flat_border; border-radius: 10px; }
QFrame#optRow[selected="true"] { background: $selected_row_bg; border: 1px solid $accent; }
QFrame#logBox { background: $log_bg; border: 1px solid $card_flat_border; border-radius: 10px; }
QLabel { background: transparent; }
QLabel[role="h1"] { font-size: 26px; font-weight: 700; color: $fg; letter-spacing: -0.2px; }
QLabel[role="h2"] { font-size: 15px; font-weight: 600; color: $fg; }
QLabel[role="h3"] { font-size: 13px; font-weight: 600; color: $fg; }
QLabel[role="heroTitle"] { font-size: 24px; font-weight: 700; color: $fg; letter-spacing: -0.2px; }
QLabel#topTitle { font-size: 18px; font-weight: 700; color: $fg; letter-spacing: -0.1px; }
QLabel[role="muted"] { color: $muted_fg; font-size: 12.5px; }
QLabel[role="small"] { color: $faint_fg; font-size: 11.5px; }
QLabel[role="mono"] { font-family: "Cascadia Mono", "Consolas", monospace; font-size: 12px; color: $mono_fg; }
QLabel[role="monoMuted"] { font-family: "Cascadia Mono", "Consolas", monospace; font-size: 11.5px; color: $muted_fg; }
QLabel[role="kpiValue"] { font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI"; font-size: 24px; font-weight: 600; color: $fg; }
QLabel[role="eyebrow"] { font-family: "Cascadia Mono", "Consolas", monospace; font-size: 11px; font-weight: 600; color: $accent; letter-spacing: 1px; }
QLabel[role="error"] { color: $error_fg; }
QLabel[role="warn"] { color: $warn_fg; }
QLabel[role="ok"] { color: $ok_fg; }
QLabel[role="accent"] { color: $accent; }
QLabel[role="cyan"] { color: $cyan; }
QLabel[role="stepNum"] { font-size: 12px; }
QLabel[role="stepNum"][state="active"] { color: $accent; }
QLabel[role="stepNum"][state="done"] { color: $green; }
QLabel[role="stepNum"][state="pending"] { color: $faint_fg; }
QLabel[role="stepTitle"] { font-size: 12px; }
QLabel[role="stepTitle"][state="active"] { color: $fg; font-weight: 600; }
QLabel[role="stepTitle"][state="done"] { color: $ok_fg; }
QLabel#keyState[state="saved"] { color: $ok_fg; }
QLabel#keyState[state="none"] { color: $muted_fg; }
QLabel#sidebarVersion { color: $sidebar_version_fg; font-size: 11px; }
QLabel#sidebarBrandTitle { font-size: 13px; font-weight: 700; color: $fg; letter-spacing: 0.4px; }
QLabel[role="badge"] {
    background: $badge_bg; color: $badge_fg; border-radius: 9px; padding: 2px 8px;
    font-size: 11.5px; font-weight: 600; border: 1px solid transparent;
}
QLabel[role="badge"][tone="lime"] { background: $badge_lime_bg; color: $badge_lime_fg; border: 1px solid $badge_lime_border; }
QLabel[role="badge"][tone="green"] { background: $badge_green_bg; color: $badge_green_fg; border: 1px solid $badge_green_border; }
QLabel[role="badge"][tone="cyan"] { background: $badge_cyan_bg; color: $badge_cyan_fg; border: 1px solid $badge_cyan_border; }
QLabel[role="badge"][tone="blue"] { background: $badge_blue_bg; color: $badge_blue_fg; border: 1px solid $badge_blue_border; }
QLabel[role="badge"][tone="amber"] { background: $badge_amber_bg; color: $badge_amber_fg; border: 1px solid $badge_amber_border; }
QLabel[role="badge"][tone="red"] { background: $badge_red_bg; color: $badge_red_fg; border: 1px solid $badge_red_border; }
QLabel[role="badge"][tone="purple"] { background: $badge_purple_bg; color: $badge_purple_fg; border: 1px solid $badge_purple_border; }
QLabel[role="badge"][tone="gray"] { background: $badge_gray_bg; color: $badge_gray_fg; border: 1px solid $badge_gray_border; }
QLabel#toast {
    background: $toast_bg; border: 1px solid $toast_border; border-radius: 12px;
    padding: 10px 18px; font-size: 13px; color: $fg;
}
QLabel#toast[tone="success"] { border-color: $green; color: $toast_ok_fg; }
QLabel#toast[tone="error"] { border-color: $red; color: $toast_error_fg; }
QLabel#toast[tone="warn"] { border-color: $amber; color: $toast_warn_fg; }
QLabel#toast[tone="info"] { border-color: $border_strong; color: $fg; }

QPushButton {
    background: $btn_bg; border: 1px solid $btn_border; border-radius: 10px;
    padding: 8px 14px; color: $btn_fg; font-weight: 600;
}
QPushButton:hover { background: $btn_hover_bg; border-color: $btn_hover_border; }
QPushButton:pressed { background: $btn_pressed_bg; }
QPushButton:disabled { color: $disabled_fg; border-color: $card_border; background: $disabled_bg; }
QPushButton[variant="primary"] { background: $accent; border: 1px solid $accent; color: $on_accent; font-weight: 700; }
QPushButton[variant="primary"]:hover { background: $accent_hover; border-color: $accent_hover; }
QPushButton[variant="primary"]:pressed { background: $accent_hover; }
QPushButton[variant="primary"]:disabled { background: $primary_disabled_bg; border-color: $primary_disabled_bg; color: $primary_disabled_fg; }
QPushButton[variant="ghost"] { background: transparent; border: 1px solid transparent; color: $muted_fg; font-weight: 500; }
QPushButton[variant="ghost"]:hover { background: $ghost_hover_bg; color: $fg; }
QPushButton[variant="danger"] { background: $danger_bg; border: 1px solid $danger_border; color: $danger_fg; }
QPushButton[variant="danger"]:hover { background: $danger_hover_bg; border-color: $danger_hover_border; }
QPushButton[variant="dangerSolid"] { background: $danger_solid; border: 1px solid $danger_solid; color: $on_danger; font-weight: 700; }
QPushButton[variant="dangerSolid"]:hover { background: $danger_solid_hover; border-color: $danger_solid_hover; }
QPushButton[size="sm"] { padding: 5px 12px; font-size: 12px; border-radius: 8px; }
QPushButton[size="xs"] { padding: 3px 9px; font-size: 11.5px; border-radius: 7px; }
QPushButton#themeToggle {
    background: $pill_bg; border: 1px solid $pill_border; border-radius: 15px; padding: 5px 12px;
}
QPushButton#themeToggle:hover { background: $btn_hover_bg; border-color: $btn_hover_border; }
QPushButton[nav="true"] {
    text-align: left; background: transparent; border: none; border-left: 3px solid transparent;
    border-radius: 10px; padding: 8px 12px; color: $muted_fg; font-weight: 500;
}
QPushButton[nav="true"]:hover { background: $ghost_hover_bg; color: $fg; }
QPushButton[nav="true"]:checked {
    background: $nav_checked_bg; color: $accent; font-weight: 600; border-left: 3px solid $accent;
}
/* Sidebar nav buttons stay keyboard-focusable without painting a focus square. */
QPushButton[nav="true"]:focus { outline: 0; outline-offset: 0; }
QPushButton[pill="true"] {
    border-radius: 15px; padding: 6px 13px; background: $pill_bg; border: 1px solid $pill_border;
    color: $muted_fg; font-weight: 600; font-size: 12.5px;
}
QPushButton[pill="true"]:hover { border-color: $btn_hover_border; color: $pill_hover_fg; }
QPushButton[pill="true"]:checked { background: $nav_checked_bg; border-color: $accent; color: $accent; font-weight: 700; }
QPushButton[tierTab="true"] {
    border-radius: 15px; padding: 6px 14px; background: $pill_bg; border: 1px solid $pill_border;
    color: $muted_fg; font-weight: 600; font-size: 12.5px;
}
QPushButton[tierTab="true"]:hover { border-color: $btn_hover_border; color: $pill_hover_fg; }
QPushButton[tierTab="true"]:checked { font-weight: 700; background: $nav_checked_bg; border-color: $accent; color: $accent; }

QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: $input; border: 1px solid $input_border; border-radius: 10px;
    padding: 7px 10px; color: $fg; selection-background-color: $accent; selection-color: $on_accent;
}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1px solid $accent;
}
QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled, QComboBox:disabled {
    color: $disabled_fg; background: $disabled_bg; border-color: $input_disabled_border;
}
QComboBox::drop-down { border: none; width: 26px; }
QComboBox QAbstractItemView {
    background: $combo_popup_bg; border: 1px solid $menu_border; border-radius: 10px;
    selection-background-color: $combo_sel_bg; color: $fg; outline: 0; padding: 4px;
}
QCheckBox { spacing: 8px; color: $checkbox_fg; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 5px; border: 1px solid $border_strong; background: $input; }
QCheckBox::indicator:checked { background: $accent; border-color: $accent; }
QCheckBox:disabled { color: $disabled_fg; }
QCheckBox::indicator:disabled { background: $disabled_bg; border-color: $input_disabled_border; }
QCheckBox::indicator:disabled:checked { background: $primary_disabled_bg; border-color: $primary_disabled_bg; }

QProgressBar { background: $progress_bg; border: none; border-radius: 4px; height: 7px; text-align: center; color: transparent; }
QProgressBar::chunk { background: $accent; border-radius: 4px; }
QProgressBar[tone="lime"]::chunk { background: $accent; }
QProgressBar[tone="green"]::chunk { background: $green; }
QProgressBar[tone="cyan"]::chunk { background: $cyan; }
QProgressBar[tone="blue"]::chunk { background: $blue; }
QProgressBar[tone="amber"]::chunk { background: $amber; }
QProgressBar[tone="red"]::chunk { background: $red; }
QProgressBar[tone="rose"]::chunk { background: $rose; }
QProgressBar[tone="purple"]::chunk { background: $purple; }
QFrame#skeletonBar { background: $skeleton_bg; border: none; border-radius: 6px; }
QProgressBar#skeletonProgress { background: $progress_bg; border: none; border-radius: 4px; min-height: 8px; max-height: 8px; }
QProgressBar#skeletonProgress::chunk { background: $accent; border-radius: 4px; }

QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: $scroll_handle; border-radius: 4px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: $scroll_handle_hover; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: $scroll_handle; border-radius: 4px; min-width: 28px; }
QScrollBar::handle:horizontal:hover { background: $scroll_handle_hover; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0px; }

QTableWidget {
    background: $card_flat; alternate-background-color: $table_alt_bg; gridline-color: $table_grid;
    border: 1px solid $table_border; border-radius: 12px; padding: 4px;
    selection-background-color: $table_sel_bg; selection-color: $fg;
}
QTableWidget::item { padding: 7px 8px; }
QHeaderView::section {
    background: $header_bg; color: $muted_fg; border: none; border-bottom: 1px solid $header_border;
    padding: 8px; font-weight: 600; font-size: 12px;
}
QTableCornerButton::section { background: $header_bg; border: none; }
QListWidget {
    background: $card_flat; border: 1px solid $table_border; border-radius: 12px; padding: 4px;
    outline: 0;
}
QListWidget::item { padding: 9px 10px; border-radius: 8px; color: $list_item_fg; margin: 2px 1px; }
QListWidget::item:hover { background: $ghost_hover_bg; color: $fg; }
QListWidget::item:selected { background: $list_selected_bg; color: $fg; }
QScrollArea { border: none; }
QToolTip { background: $toast_bg; color: $fg; border: 1px solid $toast_border; border-radius: 8px; padding: 6px 8px; }
QMessageBox { background: $card; }
QMessageBox QLabel { color: $fg; }
QMenu {
    background: $menu_bg; border: 1px solid $menu_border; border-radius: 12px; padding: 6px;
}
QMenu::item { padding: 7px 16px; border-radius: 8px; }
QMenu::item:selected { background: $menu_sel_bg; }
QMenu::separator { height: 1px; background: $divider; margin: 4px 8px; }
QSplitter::handle { background: $splitter; }
QTabBar::tab {
    background: transparent; color: $muted_fg; padding: 7px 12px; border: none;
    border-bottom: 2px solid transparent; font-weight: 600;
}
QTabBar::tab:selected { color: $accent; border-bottom: 2px solid $accent; }
QTabBar::tab:hover { color: $fg; }
""")


def normalize_theme(value: object) -> str:
    """Return ``light`` or ``dark``; unknown / missing values default to light."""

    text = str(value or "").strip().lower()
    return text if text in VALID_THEMES else DEFAULT_THEME


def read_persisted_theme(settings_file: Path | str | None) -> str:
    """Resolve the startup theme from a lifecycle ``settings.json`` path.

    Missing file, unreadable JSON, or missing ``ui.theme`` -> warm light
    default (prevents a dark first-paint flash on fresh installs).  An
    explicitly saved ``"dark"`` choice is returned as-is.
    """

    if not settings_file:
        return DEFAULT_THEME
    try:
        path = Path(settings_file)
        if not path.is_file():
            return DEFAULT_THEME
        stored = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(stored, dict):
            return DEFAULT_THEME
        ui = stored.get("ui")
        if not isinstance(ui, dict):
            return DEFAULT_THEME
        return normalize_theme(ui.get("theme"))
    except Exception:  # noqa: BLE001 - theme preference must never block startup
        return DEFAULT_THEME


def build_qss(tokens: dict[str, str] | None = None) -> str:
    """Render the global QSS for the given token dictionary (default: current)."""

    return QSS_TEMPLATE.substitute(tokens if tokens is not None else COLORS)


#: Backwards-compatible active stylesheet snapshot (rebuilt by apply_theme).
QSS = build_qss(THEMES[DEFAULT_THEME])

#: Active theme name (updated by :func:`apply_theme`).
CURRENT_THEME = DEFAULT_THEME


def current_theme() -> str:
    return CURRENT_THEME


def tier_color(color: str) -> str:
    """Map a legacy neon tier accent to a readable, low-saturation theme color."""

    raw = str(color or "").strip().lower()
    table = _TIER_LIGHT_MAP if CURRENT_THEME == "light" else _TIER_DARK_MAP
    return table.get(raw, str(color or "") or COLORS["accent"])


_LEGACY_ACCENT_NAMES: dict[str, str] = {
    "#d9ff5b": "accent",
    "#e8ff8f": "accent_hover",
    "#5eeaff": "cyan",
    "#69b7ff": "blue",
    "#ffb84d": "amber",
    "#ff5c7a": "rose",
    "#b18cff": "purple",
    "#67e8a2": "green",
    "#ff6b7d": "red",
    "#8df0b8": "ok_fg",
    "#ffd188": "warn_fg",
    "#ff8f9d": "error_fg",
    "#ff9daa": "red",
    "#0c7a54": "green",
    "#157f4b": "green",
    "#11683d": "ok_fg",
    "#3f6a0a": "ok_fg",
    "#0b6f82": "cyan",
    "#0b5f70": "cyan",
    "#1d6fd6": "blue",
    "#1759ad": "blue",
    "#a35a00": "amber",
    "#8a4b00": "warn_fg",
    "#6b46c1": "purple",
    "#5a37a8": "purple",
    "#c62a4f": "rose",
    "#c62a3d": "red",
    "#a51e30": "error_fg",
    "#b42335": "error_fg",
}


def _name_by_value() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for palette in (DARK, LIGHT):
        for name, value in palette.items():
            if value.startswith("#"):
                mapping.setdefault(value.lower(), name)
    mapping.update(_LEGACY_ACCENT_NAMES)
    return mapping


_VALUE_TO_NAME = _name_by_value()


def accent_for(color: str | None) -> str:
    """Resolve a colour captured under any palette to its current equivalent.

    Semantic token values (e.g. ``COLORS['green']`` evaluated while another
    theme was active), legacy neon tier colours and arbitrary custom hex
    colours are all accepted; the result is readable on the active theme.
    """

    raw = str(color or "").strip()
    if not raw:
        return COLORS["accent"]
    low = raw.lower()
    if low in _TIER_LIGHT_MAP or low in _TIER_DARK_MAP:
        return tier_color(low)
    name = _VALUE_TO_NAME.get(low)
    if name is not None:
        return COLORS[name]
    return raw


def palette_for(tokens: dict[str, str]) -> QPalette:
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(tokens["bg"]))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(tokens["fg"]))
    palette.setColor(QPalette.ColorRole.Base, QColor(tokens["input"]))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(tokens["table_alt_bg"]))
    palette.setColor(QPalette.ColorRole.Text, QColor(tokens["fg"]))
    palette.setColor(QPalette.ColorRole.Button, QColor(tokens["card"]))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(tokens["fg"]))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(tokens["accent"]))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(tokens["on_accent"]))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(tokens["toast_bg"]))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(tokens["fg"]))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(tokens["faint_fg"]))
    return palette


def apply_theme(app: QApplication, theme: str = DEFAULT_THEME) -> str:
    """Apply Fusion style, palette, font and QSS for ``theme`` at runtime."""

    global CURRENT_THEME
    name = normalize_theme(theme)
    tokens = THEMES[name]
    # Mutate in place: modules that did ``from .theme import COLORS`` keep working.
    COLORS.clear()
    COLORS.update(tokens)
    CURRENT_THEME = name
    app.setStyle("Fusion")
    app.setPalette(palette_for(tokens))
    font = QFont("Microsoft YaHei UI" if sys.platform == "win32" else "Sans Serif", 10)
    if sys.platform == "win32" and hasattr(font, "setFamilies"):
        # Microsoft YaHei has no glyphs for ✓ ⚠ ✕ ✔ ✗ (and a few other symbols):
        # list fallbacks so Qt resolves them from Segoe UI Symbol instead of tofu.
        font.setFamilies(["Microsoft YaHei UI", "Segoe UI", "Segoe UI Symbol", "Segoe UI Emoji"])
    app.setFont(font)
    app.setStyleSheet(build_qss(tokens))
    return name


def repolish(widget: QWidget) -> None:
    """Re-evaluate QSS dynamic properties after changing them at runtime."""

    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def refresh_widget_tree(root: QWidget) -> None:
    """Repaint all custom-painted descendants after a theme switch."""

    for widget in [root, *root.findChildren(QWidget)]:
        widget.update()
