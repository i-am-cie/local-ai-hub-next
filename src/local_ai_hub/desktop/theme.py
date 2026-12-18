# ruff: noqa: E501
"""Native desktop theme matching the Local AI Hub v0.3.7 visual language.

The palette follows the dark console brand: near-black canvas, lime accent,
cyan secondary highlights, with bold Chinese titles and monospace technical
values. All pages use these tokens so the desktop application and the web
console share one identity.
"""

from __future__ import annotations

import sys

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QWidget

COLORS = {
    "bg": "#070b12",
    "sidebar": "#090e17",
    "topbar": "#070b12",
    "card": "#0c131e",
    "card_flat": "#0a111b",
    "card_hover": "#111b29",
    "input": "#080e17",
    "fg": "#f4f7fb",
    "muted_fg": "#8b9bb0",
    "faint_fg": "#5b6a7f",
    "border": "#1c2a3a",
    "border_strong": "#2b3d52",
    "accent": "#d9ff5b",
    "accent_hover": "#e8ff8f",
    "accent_dim": "#263314",
    "cyan": "#5eeaff",
    "blue": "#69b7ff",
    "amber": "#ffb84d",
    "rose": "#ff5c7a",
    "purple": "#b18cff",
    "green": "#67e8a2",
    "red": "#ff6b7d",
    "on_accent": "#0a0f14",
}

TIER_TONE = {
    "easy": "cyan",
    "balanced": "lime",
    "hard": "amber",
    "extreme": "rose",
}

QSS = r"""
* { outline: 0; }
QWidget {
    color: #f4f7fb;
    font-family: "Microsoft YaHei UI", "Segoe UI", "PingFang SC", sans-serif;
    font-size: 13px;
}
QMainWindow, QDialog, QWidget#root, QWidget#pageRoot, QWidget#scrollBody, QScrollArea {
    background: #070b12;
}
QScrollArea > QWidget > QWidget { background: #070b12; }
QWidget#sidebar { background: #090e17; border-right: 1px solid #162130; }
QFrame#topbar { background: #070b12; border-bottom: 1px solid #141e2b; }
QFrame#card { background: #0c131e; border: 1px solid #1a2635; border-radius: 14px; }
QFrame#cardFlat { background: #0a111b; border: 1px solid #151f2c; border-radius: 12px; }
QFrame#hero {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #101b2a, stop:1 #0a1019);
    border: 1px solid #223247;
    border-radius: 16px;
}
QFrame#tierCard { background: #0b121d; border: 1px solid #1a2635; border-radius: 12px; }
QFrame#tierCard[active="true"] { border: 1px solid #d9ff5b; background: #101a20; }
QFrame#modeCard { background: #0b121d; border: 1px solid #1a2635; border-radius: 12px; }
QFrame#modeCard[selected="true"] { border: 1px solid #d9ff5b; background: rgba(217, 255, 91, 0.08); }
QFrame#modeCard[clickable="true"]:hover { border-color: #2b3d52; }
QFrame#modeCard[clickable="true"][selected="true"]:hover { border-color: #e8ff8f; }
QFrame#divider { background: #182330; max-height: 1px; min-height: 1px; border: none; }
QLabel { background: transparent; }
QLabel[role="h1"] { font-size: 24px; font-weight: 800; color: #f4f7fb; }
QLabel[role="h2"] { font-size: 15px; font-weight: 700; color: #f4f7fb; }
QLabel[role="h3"] { font-size: 13px; font-weight: 700; color: #f4f7fb; }
QLabel[role="heroTitle"] { font-size: 23px; font-weight: 800; color: #f4f7fb; }
QLabel[role="muted"] { color: #8b9bb0; font-size: 12.5px; }
QLabel[role="small"] { color: #5b6a7f; font-size: 11.5px; }
QLabel[role="mono"] { font-family: "Cascadia Mono", "Consolas", monospace; font-size: 12px; color: #d6e0ec; }
QLabel[role="monoMuted"] { font-family: "Cascadia Mono", "Consolas", monospace; font-size: 11.5px; color: #8b9bb0; }
QLabel[role="kpiValue"] { font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI"; font-size: 23px; font-weight: 800; color: #f4f7fb; }
QLabel[role="eyebrow"] { font-family: "Cascadia Mono", "Consolas", monospace; font-size: 11px; font-weight: 700; color: #5eeaff; }
QLabel[role="error"] { color: #ff8f9d; }
QLabel[role="warn"] { color: #ffd188; }
QLabel[role="ok"] { color: #8df0b8; }
QLabel[role="accent"] { color: #d9ff5b; }
QLabel[role="cyan"] { color: #5eeaff; }
QLabel[role="badge"] {
    background: #172231; color: #aebccd; border-radius: 9px; padding: 2px 8px;
    font-size: 11.5px; font-weight: 600; border: 1px solid transparent;
}
QLabel[role="badge"][tone="lime"] { background: rgba(217, 255, 91, 0.12); color: #d9ff5b; border: 1px solid rgba(217, 255, 91, 0.35); }
QLabel[role="badge"][tone="green"] { background: rgba(103, 232, 162, 0.12); color: #8df0b8; border: 1px solid rgba(103, 232, 162, 0.32); }
QLabel[role="badge"][tone="cyan"] { background: rgba(94, 234, 255, 0.11); color: #5eeaff; border: 1px solid rgba(94, 234, 255, 0.32); }
QLabel[role="badge"][tone="blue"] { background: rgba(105, 183, 255, 0.12); color: #8cc8ff; border: 1px solid rgba(105, 183, 255, 0.32); }
QLabel[role="badge"][tone="amber"] { background: rgba(255, 184, 77, 0.12); color: #ffd188; border: 1px solid rgba(255, 184, 77, 0.34); }
QLabel[role="badge"][tone="red"] { background: rgba(255, 107, 125, 0.12); color: #ff9daa; border: 1px solid rgba(255, 107, 125, 0.34); }
QLabel[role="badge"][tone="purple"] { background: rgba(177, 140, 255, 0.12); color: #cbb4ff; border: 1px solid rgba(177, 140, 255, 0.32); }
QLabel[role="badge"][tone="gray"] { background: #131d2b; color: #8b9bb0; border: 1px solid #223246; }
QLabel#toast {
    background: #111b29; border: 1px solid #2b3d52; border-radius: 10px;
    padding: 10px 18px; font-size: 13px; color: #f4f7fb;
}
QLabel#toast[tone="success"] { border-color: #d9ff5b; color: #e8ff8f; }
QLabel#toast[tone="error"] { border-color: #ff6b7d; color: #ffb3bc; }
QLabel#toast[tone="warn"] { border-color: #ffb84d; color: #ffd188; }

QPushButton {
    background: #121c29; border: 1px solid #2a3b50; border-radius: 9px;
    padding: 7px 14px; color: #e8eef6; font-weight: 600;
}
QPushButton:hover { background: #182536; border-color: #3b516b; }
QPushButton:pressed { background: #0e1723; }
QPushButton:disabled { color: #526176; border-color: #1a2635; background: #0b121c; }
QPushButton[variant="primary"] { background: #d9ff5b; border: 1px solid #d9ff5b; color: #0a0f14; font-weight: 800; }
QPushButton[variant="primary"]:hover { background: #e8ff8f; border-color: #e8ff8f; }
QPushButton[variant="primary"]:disabled { background: #2b3a1d; border-color: #2b3a1d; color: #738257; }
QPushButton[variant="ghost"] { background: transparent; border: 1px solid transparent; color: #8b9bb0; font-weight: 500; }
QPushButton[variant="ghost"]:hover { background: #101a27; color: #f4f7fb; }
QPushButton[variant="danger"] { background: #2d161d; border: 1px solid #5b2735; color: #ff9daa; }
QPushButton[variant="danger"]:hover { background: #3a1c25; border-color: #7a3144; }
QPushButton[variant="dangerSolid"] { background: #ff5c7a; border: 1px solid #ff5c7a; color: #14070c; font-weight: 800; }
QPushButton[variant="dangerSolid"]:hover { background: #ff7f96; }
QPushButton[size="sm"] { padding: 4px 10px; font-size: 12px; border-radius: 7px; }
QPushButton[size="xs"] { padding: 2px 8px; font-size: 11.5px; border-radius: 6px; }
QPushButton[nav="true"] {
    text-align: left; background: transparent; border: none; border-radius: 9px;
    padding: 9px 12px; color: #8b9bb0; font-weight: 500;
}
QPushButton[nav="true"]:hover { background: #101a27; color: #f4f7fb; }
QPushButton[nav="true"]:checked { background: rgba(217, 255, 91, 0.12); color: #d9ff5b; font-weight: 800; }
QPushButton[pill="true"] {
    border-radius: 16px; padding: 6px 13px; background: #0b121d; border: 1px solid #223246;
    color: #8b9bb0; font-weight: 600; font-size: 12.5px;
}
QPushButton[pill="true"]:hover { border-color: #3b516b; color: #dce6f1; }
QPushButton[pill="true"]:checked { background: rgba(217, 255, 91, 0.12); border-color: #d9ff5b; color: #d9ff5b; font-weight: 800; }
QPushButton[tierTab="true"] {
    border-radius: 16px; padding: 6px 14px; background: #0b121d; border: 1px solid #223246;
    color: #8b9bb0; font-weight: 600; font-size: 12.5px;
}
QPushButton[tierTab="true"]:hover { border-color: #3b516b; color: #dce6f1; }
QPushButton[tierTab="true"]:checked { color: #070b12; font-weight: 800; }

QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: #080e17; border: 1px solid #243548; border-radius: 8px;
    padding: 6px 9px; color: #f4f7fb; selection-background-color: #d9ff5b; selection-color: #0a0f14;
}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1px solid #d9ff5b;
}
QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled, QComboBox:disabled {
    color: #526176; background: #0b121c; border-color: #182330;
}
QComboBox::drop-down { border: none; width: 24px; }
QComboBox QAbstractItemView {
    background: #101b29; border: 1px solid #2b3d52; selection-background-color: #1a2a3d;
    color: #f4f7fb; outline: 0;
}
QCheckBox { spacing: 7px; color: #dce6f1; }
QCheckBox::indicator { width: 15px; height: 15px; border-radius: 4px; border: 1px solid #2b3d52; background: #080e17; }
QCheckBox::indicator:checked { background: #d9ff5b; border-color: #d9ff5b; }
QCheckBox:disabled { color: #526176; }

QProgressBar { background: #111c2a; border: none; border-radius: 4px; height: 7px; text-align: center; color: transparent; }
QProgressBar::chunk { background: #d9ff5b; border-radius: 4px; }
QProgressBar[tone="lime"]::chunk { background: #d9ff5b; }
QProgressBar[tone="green"]::chunk { background: #67e8a2; }
QProgressBar[tone="cyan"]::chunk { background: #5eeaff; }
QProgressBar[tone="blue"]::chunk { background: #69b7ff; }
QProgressBar[tone="amber"]::chunk { background: #ffb84d; }
QProgressBar[tone="red"]::chunk { background: #ff5c7a; }
QProgressBar[tone="rose"]::chunk { background: #ff5c7a; }
QProgressBar[tone="purple"]::chunk { background: #b18cff; }

QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #223246; border-radius: 4px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: #33475f; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #223246; border-radius: 4px; min-width: 28px; }
QScrollBar::handle:horizontal:hover { background: #33475f; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0px; }

QTableWidget {
    background: #0a111b; alternate-background-color: #0c141f; gridline-color: #172332;
    border: 1px solid #182433; border-radius: 10px; padding: 4px;
    selection-background-color: #162435; selection-color: #f4f7fb;
}
QTableWidget::item { padding: 6px 8px; }
QHeaderView::section {
    background: #0d1622; color: #8b9bb0; border: none; border-bottom: 1px solid #1a2635;
    padding: 7px 8px; font-weight: 600; font-size: 12px;
}
QTableCornerButton::section { background: #0d1622; border: none; }
QListWidget {
    background: #0a111b; border: 1px solid #182433; border-radius: 12px; padding: 4px;
    outline: 0;
}
QListWidget::item { padding: 9px 10px; border-radius: 8px; color: #c1cedc; margin: 2px 1px; }
QListWidget::item:hover { background: #101a27; color: #f4f7fb; }
QListWidget::item:selected { background: rgba(217, 255, 91, 0.11); color: #f4f7fb; }
QScrollArea { border: none; }
QToolTip { background: #111b29; color: #f4f7fb; border: 1px solid #2b3d52; padding: 4px 6px; }
QMessageBox { background: #0c131e; }
QMessageBox QLabel { color: #f4f7fb; }
QMenu { background: #101b29; border: 1px solid #2b3d52; }
QMenu::item { padding: 5px 18px; }
QMenu::item:selected { background: #1a2a3d; }
QSplitter::handle { background: #111b28; }
"""


def apply_theme(app: QApplication) -> None:
    """Apply Fusion style, dark palette and the global QSS."""

    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(COLORS["bg"]))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(COLORS["fg"]))
    palette.setColor(QPalette.ColorRole.Base, QColor(COLORS["input"]))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#0c141f"))
    palette.setColor(QPalette.ColorRole.Text, QColor(COLORS["fg"]))
    palette.setColor(QPalette.ColorRole.Button, QColor(COLORS["card"]))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(COLORS["fg"]))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(COLORS["accent"]))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(COLORS["on_accent"]))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor("#111b29"))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(COLORS["fg"]))
    app.setPalette(palette)
    font = QFont("Microsoft YaHei UI" if sys.platform == "win32" else "Sans Serif", 10)
    app.setFont(font)
    app.setStyleSheet(QSS)


def repolish(widget: QWidget) -> None:
    """Re-evaluate QSS dynamic properties after changing them at runtime."""

    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()
