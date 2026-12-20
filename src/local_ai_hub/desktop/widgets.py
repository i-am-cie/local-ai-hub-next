"""Reusable native Qt widgets for the Local AI Hub desktop application."""

from __future__ import annotations

import html
from collections.abc import Iterable
from datetime import datetime
from functools import lru_cache
from typing import Any

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QCursor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .theme import COLORS, repolish

CATEGORY_LABEL = {
    "text": "文本生成",
    "image": "图像生成 / 编辑",
    "video": "视频生成 / 处理",
    "upscale": "超分 / 修复",
    "audio": "语音 / 音频",
    "3d": "3D 生成",
    "component": "配套组件（VAE / LoRA / 编码器）",
    "tool": "工具软件（Blender 等）",
}
CATEGORY_SHORT = {
    "text": "文本",
    "image": "图像",
    "video": "视频",
    "upscale": "超分",
    "audio": "音频",
    "3d": "3D",
    "component": "组件",
    "tool": "工具",
}
CATEGORY_TONE = {
    "text": "blue",
    "image": "lime",
    "video": "amber",
    "upscale": "purple",
    "audio": "cyan",
    "3d": "green",
    "component": "gray",
    "tool": "blue",
}
RUNTIME_LABEL = {
    "ollama": "Ollama",
    "llama.cpp": "llama.cpp",
    "comfyui": "ComfyUI",
    "python": "Python",
    "huggingface": "HuggingFace",
    "gguf": "GGUF",
    "lmstudio": "LM Studio",
    "local-file": "本地文件",
}
MODEL_SOURCE_LABEL = {
    "official": "官方模型",
    "community": "社区无审查",
}
MODEL_SOURCE_TONE = {
    "official": "blue",
    "community": "amber",
}
FIT_META = {
    "ideal": ("全量驻留", "green"),
    "good": ("可运行 · 需卸载", "cyan"),
    "tight": ("勉强可运行", "amber"),
    "extreme": ("磁盘流式 · 极限", "purple"),
    "insufficient": ("硬件不满足", "red"),
}
TIER_LABEL = {
    "easy": ("轻松", "cyan"),
    "balanced": ("中等", "lime"),
    "hard": ("吃力", "amber"),
    "extreme": ("榨干", "rose"),
}
STATUS_META = {
    "ready": ("已就绪", "green"),
    "ok": ("已就绪", "green"),
    "warn": ("警告", "amber"),
    "warning": ("警告", "amber"),
    "missing": ("未安装", "gray"),
    "error": ("异常", "red"),
    "queued": ("排队中", "gray"),
    "running": ("运行中", "blue"),
    "succeeded": ("已完成", "green"),
    "failed": ("失败", "red"),
    "cancelled": ("已取消", "gray"),
    "paused": ("已暂停", "amber"),
    "stopped": ("已停止", "gray"),
    "available": ("已就绪", "blue"),
    "pending": ("待执行", "gray"),
    "skipped": ("已跳过", "gray"),
    "installing": ("安装中", "blue"),
}
WORKBENCH_LABEL = {"chat": "文本对话", "image": "图像生成", "video": "视频生成", "3d": "3D 生成"}
TOOLCHAIN_TONE = {
    "ready": "green",
    "ok": "green",
    "warn": "amber",
    "warning": "amber",
    "missing": "red",
    "error": "red",
}


def status_meta(status: str | None) -> tuple[str, str]:
    return STATUS_META.get(status or "", (status or "未知", "gray"))


def fmt_size(value: Any) -> str:
    try:
        size = float(value)
    except (TypeError, ValueError):
        return "—"
    if size <= 0:
        return "—"
    if size >= 1:
        return f"{size:.1f} GB"
    return f"{size * 1024:.0f} MB"


def fmt_elapsed(ms: Any) -> str:
    try:
        value = float(ms)
    except (TypeError, ValueError):
        return "—"
    if value < 1000:
        return f"{value:.0f} ms"
    return f"{value / 1000:.1f} s"


def fit_meta(fit: dict[str, Any] | None, fallback_tone: str = "gray") -> tuple[str, str]:
    fit = fit or {}
    label, tone = FIT_META.get(str(fit.get("fit") or ""), (str(fit.get("fit") or "未知"), fallback_tone))
    if fit.get("fit_label"):
        label = str(fit["fit_label"])
    if fit.get("usable") is False:
        tone = "red"
    return label, tone


def model_source_key(model: dict[str, Any] | None) -> str:
    data = model or {}
    raw = str(data.get("source_type") or "").strip().lower()
    if raw in MODEL_SOURCE_LABEL:
        return raw
    return "community" if data.get("uncensored") else "official"


def model_source_meta(model: dict[str, Any] | None) -> tuple[str, str]:
    key = model_source_key(model)
    return MODEL_SOURCE_LABEL[key], MODEL_SOURCE_TONE[key]


def category_label(category: str | None, short: bool = False) -> str:
    key = str(category or "")
    table = CATEGORY_SHORT if short else CATEGORY_LABEL
    return table.get(key, key or "其他")


def runtime_label(runtime: str | None) -> str:
    key = str(runtime or "")
    return RUNTIME_LABEL.get(key, key or "—")


def fmt_gb(value: Any, digits: int = 1, empty: str = "—") -> str:
    try:
        return f"{float(value):.{digits}f} GB"
    except (TypeError, ValueError):
        return empty


def fmt_num(value: Any, digits: int = 1, empty: str = "—") -> str:
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return empty


def fmt_duration(ms: Any) -> str:
    try:
        value = float(ms)
    except (TypeError, ValueError):
        return "—"
    if value < 1000:
        return f"{value:.0f} ms"
    if value < 60_000:
        return f"{value / 1000:.1f} s"
    return f"{value / 60_000:.1f} min"


def fmt_time(value: Any) -> str:
    if not value:
        return "—"
    text = str(value)
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%m-%d %H:%M")
    except ValueError:
        return text[:16].replace("T", " ")


def clean_inline(text: Any) -> str:
    """Collapse whitespace/newlines so free text stays single-line."""

    return " ".join(str(text if text is not None else "").split())


def esc(text: Any) -> str:
    return html.escape(str(text if text is not None else ""))


def copy_to_clipboard(text: str) -> None:
    clipboard = QApplication.clipboard()
    if clipboard is not None:
        clipboard.setText(text)


# --------------------------------------------------------------------------- icons
@lru_cache(maxsize=128)
def make_icon(name: str, color: str = "#8b9bb0", size: int = 18) -> QIcon:
    """Draw small line icons with QPainter (no emoji / external assets)."""

    pm = QPixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    s = float(size)

    def px(v: float) -> int:
        return int(round(v * s / 18.0))

    def dot(x: float, y: float, r: float = 1.6) -> None:
        p.save()
        p.setBrush(QBrush(QColor(color)))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(px(x - r), px(y - r), max(2, px(r * 2)), max(2, px(r * 2)))
        p.restore()

    if name in {"overview", "dashboard"}:
        for x, y in ((3, 3), (10.5, 3), (3, 10.5), (10.5, 10.5)):
            p.drawRoundedRect(px(x), px(y), max(2, px(4.5)), max(2, px(4.5)), 1.5, 1.5)
    elif name in {"layers", "tiers"}:
        p.drawPolygon([QPoint(px(9), px(2.5)), QPoint(px(15.5), px(6)), QPoint(px(9), px(9.5)), QPoint(px(2.5), px(6))])
        p.drawLine(px(2.5), px(9.2), px(9), px(12.8))
        p.drawLine(px(9), px(12.8), px(15.5), px(9.2))
        p.drawLine(px(2.5), px(12.2), px(9), px(15.8))
        p.drawLine(px(9), px(15.8), px(15.5), px(12.2))
    elif name in {"catalog", "box"}:
        p.drawPolygon(
            [
                QPoint(px(9), px(2.5)),
                QPoint(px(15.5), px(6)),
                QPoint(px(15.5), px(12)),
                QPoint(px(9), px(15.5)),
                QPoint(px(2.5), px(12)),
                QPoint(px(2.5), px(6)),
            ]
        )
        p.drawLine(px(2.5), px(6), px(9), px(9.5))
        p.drawLine(px(15.5), px(6), px(9), px(9.5))
        p.drawLine(px(9), px(9.5), px(9), px(15.5))
    elif name in {"scan", "radar"}:
        p.drawEllipse(px(4), px(4), px(10), px(10))
        p.drawLine(px(9), px(9), px(13), px(5))
        p.drawLine(px(13.6), px(13.6), px(16), px(16))
        dot(9, 9, 1.4)
    elif name in {"sync", "cloud"}:
        p.drawArc(px(3), px(5.5), px(12), px(9), 190 * 16, 160 * 16)
        p.drawArc(px(4.5), px(3.2), px(9), px(9), 20 * 16, 140 * 16)
        p.drawArc(px(7), px(7), px(8), px(7), 260 * 16, 140 * 16)
        p.drawLine(px(11.5), px(4.5), px(15), px(4.5))
        p.drawLine(px(15), px(4.5), px(15), px(8))
    elif name in {"settings", "sliders"}:
        for y, knob in ((5, 11), (9, 6), (13, 12)):
            p.drawLine(px(3), px(y), px(15), px(y))
            p.setBrush(QBrush(QColor(COLORS["sidebar"])))
            p.drawEllipse(px(knob - 1.7), px(y - 1.7), max(2, px(3.4)), max(2, px(3.4)))
    elif name == "refresh":
        p.drawArc(px(3.5), px(3.5), px(11), px(11), 40 * 16, 280 * 16)
        p.drawLine(px(14.2), px(3.6), px(14.6), px(7.5))
        p.drawLine(px(14.6), px(7.5), px(10.7), px(7.0))
    elif name == "search":
        p.drawEllipse(px(3.5), px(3.5), px(8.5), px(8.5))
        p.drawLine(px(11), px(11), px(15), px(15))
    elif name == "copy":
        p.drawRoundedRect(px(6), px(3), px(9), px(11), 2, 2)
        p.drawRoundedRect(px(3), px(6), px(9), px(10), 2, 2)
    elif name == "folder":
        p.drawPolygon(
            [
                QPoint(px(2.5), px(5)),
                QPoint(px(7.5), px(5)),
                QPoint(px(9.2), px(7)),
                QPoint(px(15.5), px(7)),
                QPoint(px(15.5), px(14.5)),
                QPoint(px(2.5), px(14.5)),
            ]
        )
    elif name == "external":
        p.drawLine(px(4), px(13.5), px(13.5), px(4.5))
        p.drawPolyline([QPoint(px(7.5), px(4.5)), QPoint(px(13.5), px(4.5)), QPoint(px(13.5), px(10.5))])
        p.drawPolyline([QPoint(px(10), px(14)), QPoint(px(4), px(14)), QPoint(px(4), px(8))])
    elif name == "check":
        p.drawLine(px(4), px(9), px(7.5), px(12.5))
        p.drawLine(px(7.5), px(12.5), px(14), px(5))
    elif name == "play":
        p.setBrush(QBrush(QColor(color)))
        p.drawPolygon([QPoint(px(5), px(3.5)), QPoint(px(14.5), px(9)), QPoint(px(5), px(14.5))])
    elif name == "export":
        p.drawLine(px(9), px(11.5), px(9), px(3))
        p.drawLine(px(5.5), px(6.5), px(9), px(3))
        p.drawLine(px(12.5), px(6.5), px(9), px(3))
        p.drawPolyline(
            [QPoint(px(3.5), px(10)), QPoint(px(3.5), px(15)), QPoint(px(14.5), px(15)), QPoint(px(14.5), px(10))]
        )
    elif name == "bolt":
        p.drawPolygon(
            [
                QPoint(px(10), px(2)),
                QPoint(px(4), px(10)),
                QPoint(px(8.5), px(10)),
                QPoint(px(7.5), px(16)),
                QPoint(px(14), px(7.5)),
                QPoint(px(9.5), px(7.5)),
            ]
        )
    elif name == "info":
        p.drawEllipse(px(3), px(3), px(12), px(12))
        p.drawLine(px(9), px(8), px(9), px(12.5))
        dot(9, 5.8, 1.0)
    elif name in {"deploy", "rocket"}:
        p.drawLine(px(9), px(14.5), px(9), px(4))
        p.drawLine(px(5.5), px(7.5), px(9), px(4))
        p.drawLine(px(12.5), px(7.5), px(9), px(4))
        p.drawLine(px(4), px(15), px(14), px(15))
    elif name == "database":
        p.drawEllipse(px(3), px(3), px(12), px(4))
        p.drawLine(px(3), px(5), px(3), px(13))
        p.drawLine(px(15), px(5), px(15), px(13))
        p.drawArc(px(3), px(11), px(12), px(4), 0, 180 * 16)
        p.drawArc(px(3), px(7.5), px(12), px(4), 0, 180 * 16)
    elif name == "terminal":
        p.drawRoundedRect(px(2.5), px(4), px(13), px(10), 2, 2)
        p.drawPolyline([QPoint(px(5.5), px(7.5)), QPoint(px(8), px(9.5)), QPoint(px(5.5), px(11.5))])
        p.drawLine(px(10), px(11.5), px(12.5), px(11.5))
    elif name == "bot":
        p.drawRoundedRect(px(4), px(5), px(10), px(8), 2.5, 2.5)
        p.drawLine(px(9), px(2.5), px(9), px(5))
        dot(7, 9, 1.1)
        dot(11, 9, 1.1)
        p.drawLine(px(7), px(12), px(11), px(12))
    elif name == "book":
        p.drawPolyline(
            [
                QPoint(px(3), px(4.5)),
                QPoint(px(8.5), px(5.5)),
                QPoint(px(8.5), px(14.5)),
                QPoint(px(3), px(13.5)),
                QPoint(px(3), px(4.5)),
            ]
        )
        p.drawPolyline(
            [
                QPoint(px(15), px(4.5)),
                QPoint(px(9.5), px(5.5)),
                QPoint(px(9.5), px(14.5)),
                QPoint(px(15), px(13.5)),
                QPoint(px(15), px(4.5)),
            ]
        )
    elif name == "plug":
        p.drawLine(px(6.5), px(2.5), px(6.5), px(6.5))
        p.drawLine(px(11.5), px(2.5), px(11.5), px(6.5))
        p.drawRoundedRect(px(4.5), px(6.5), px(9), px(4.5), 2, 2)
        p.drawLine(px(9), px(11), px(9), px(15.5))
    else:
        p.drawRoundedRect(px(3), px(3), px(12), px(12), 3, 3)
        dot(9, 9, 1.6)
    p.end()
    return QIcon(pm)


class BrandMark(QWidget):
    """Vector brand mark: lime N on dark rounded tile with a cyan dot."""

    def __init__(self, size: int = 36, parent: QWidget | None = None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = float(self._size)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#0c121d"))
        p.drawRoundedRect(0, 0, self.width(), self.height(), s * 0.27, s * 0.27)
        pen = QPen(
            QColor(COLORS["accent"]),
            max(2.0, s * 0.15),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        p.setPen(pen)
        p.drawPolyline(
            [
                QPoint(int(s * 0.31), int(s * 0.70)),
                QPoint(int(s * 0.31), int(s * 0.34)),
                QPoint(int(s * 0.63), int(s * 0.68)),
                QPoint(int(s * 0.63), int(s * 0.34)),
            ]
        )
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(COLORS["cyan"]))
        p.drawEllipse(int(s * 0.73), int(s * 0.24), int(s * 0.13), int(s * 0.13))
        p.end()


class RingMeter(QWidget):
    """Circular resource meter used in the dashboard hero card."""

    def __init__(
        self,
        label: str = "",
        value_text: str = "—",
        note: str = "",
        percent: float = 0.0,
        color: str = "#5eeaff",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._label = label
        self._value_text = value_text
        self._note = note
        self._percent = max(0.0, min(100.0, float(percent)))
        self._color = color
        self.setFixedSize(112, 132)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_data(
        self, value_text: str, note: str = "", percent: float = 0.0, label: str | None = None, color: str | None = None
    ) -> None:
        self._value_text = value_text
        self._note = note
        self._percent = max(0.0, min(100.0, float(percent)))
        if label is not None:
            self._label = label
        if color is not None:
            self._color = color
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy, radius = self.width() / 2.0, 50.0, 38.0
        rect = QRect(int(cx - radius), int(cy - radius), int(radius * 2), int(radius * 2))
        pen = QPen(QColor("#1b2a3a"), 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(rect, 0, 360 * 16)
        active = QPen(QColor(self._color), 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(active)
        span = int(-self._percent / 100.0 * 360 * 16)
        p.drawArc(rect, 90 * 16, span)
        p.setPen(QColor(COLORS["fg"]))
        font = p.font()
        font.setFamily("Cascadia Mono")
        font.setPointSize(11)
        font.setBold(True)
        p.setFont(font)
        p.drawText(QRect(int(cx - 44), int(cy - 13), 88, 26), Qt.AlignmentFlag.AlignCenter, self._value_text)
        font.setFamily("Microsoft YaHei UI")
        font.setPointSize(8)
        font.setBold(False)
        p.setFont(font)
        p.setPen(QColor(COLORS["muted_fg"]))
        p.drawText(QRect(0, 92, self.width(), 18), Qt.AlignmentFlag.AlignCenter, self._label)
        p.setPen(QColor(COLORS["faint_fg"]))
        p.drawText(QRect(0, 110, self.width(), 18), Qt.AlignmentFlag.AlignCenter, self._note)
        p.end()


class FlowLayout(QLayout):
    """Left-to-right layout that wraps widgets onto new rows for tag/chip rows."""

    def __init__(self, parent: QWidget | None = None, margin: int = 0, h_spacing: int = 6, v_spacing: int = 6):
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h = h_spacing
        self._v = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h
            if next_x - self._h > effective.right() + 1 and line_height > 0:
                x = effective.x()
                y = y + line_height + self._v
                next_x = x + hint.width() + self._h
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + margins.bottom()


# --------------------------------------------------------------------------- basic widgets
def label(text: str = "", role: str | None = None, *, wrap: bool = False, selectable: bool = False) -> QLabel:
    lbl = QLabel(text)
    if role:
        lbl.setProperty("role", role)
    if wrap:
        lbl.setWordWrap(True)
        lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    if selectable:
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lbl


def make_button(
    text: str,
    variant: str = "secondary",
    *,
    size: str | None = None,
    icon_name: str | None = None,
    tooltip: str | None = None,
    checkable: bool = False,
) -> QPushButton:
    btn = QPushButton(text)
    btn.setProperty("variant", variant)
    if size:
        btn.setProperty("size", size)
    if checkable:
        btn.setCheckable(True)
    btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
    if icon_name:
        color = COLORS["on_accent"] if variant in {"primary", "dangerSolid"} else COLORS["muted_fg"]
        btn.setIcon(make_icon(icon_name, color))
        btn.setIconSize(QSize(15, 15))
    if tooltip:
        btn.setToolTip(tooltip)
    return btn


def pill_button(text: str) -> QPushButton:
    btn = QPushButton(text)
    btn.setCheckable(True)
    btn.setProperty("pill", "true")
    btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
    return btn


def hline() -> QFrame:
    line = QFrame()
    line.setObjectName("divider")
    line.setFrameShape(QFrame.Shape.NoFrame)
    return line


class Card(QFrame):
    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        flat: bool = False,
        object_name: str | None = None,
        margins: tuple[int, int, int, int] = (16, 14, 16, 14),
        spacing: int = 10,
    ):
        super().__init__(parent)
        self.setObjectName(object_name or ("cardFlat" if flat else "card"))
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(*margins)
        self.box.setSpacing(spacing)
        # Legacy pages use ``card.layout`` while newer pages use ``card.box``.
        self.layout = self.box  # type: ignore[assignment, method-assign]


class Badge(QLabel):
    def __init__(self, text: str = "", tone: str = "gray", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setProperty("role", "badge")
        self.setProperty("tone", tone)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_state(self, text: str, tone: str = "gray") -> None:
        self.setText(text)
        self.setProperty("tone", tone)
        repolish(self)


def badge(text: str, tone: str = "gray") -> Badge:
    return Badge(text, tone)


class ProgressBar(QProgressBar):
    def __init__(self, value: int | float = 0, tone: str = "lime", parent: QWidget | None = None):
        super().__init__(parent)
        self.setRange(0, 100)
        self.setTextVisible(False)
        self.setFixedHeight(7)
        self.setProperty("tone", tone)
        self.set_value(value, tone)

    def set_value(self, value: Any, tone: str | None = None) -> None:
        try:
            v = max(0, min(100, int(round(float(value)))))
        except (TypeError, ValueError):
            v = 0
        self.setValue(v)
        if tone is not None and self.property("tone") != tone:
            self.setProperty("tone", tone)
            repolish(self)


class ToggleSwitch(QWidget):
    """Small pill switch (painted, click accessible, disabled state supported)."""

    toggled = Signal(bool)

    def __init__(self, checked: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self._checked = bool(checked)
        self.setFixedSize(42, 24)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

    def isChecked(self) -> bool:  # noqa: N802
        return self._checked

    def setChecked(self, checked: bool, emit: bool = False) -> None:  # noqa: N802
        checked = bool(checked)
        if checked == self._checked:
            return
        self._checked = checked
        self.update()
        if emit:
            self.toggled.emit(checked)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if self.isEnabled() and event.button() == Qt.MouseButton.LeftButton:
            self.setChecked(not self._checked, emit=True)
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        if not self.isEnabled():
            track, thumb = QColor("#1b2a3a"), QColor("#3a4c62")
        elif self._checked:
            track, thumb = QColor(COLORS["accent"]), QColor(COLORS["on_accent"])
        else:
            track, thumb = QColor("#26384d"), QColor("#8b9bb0")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(0, 0, w, h, h / 2, h / 2)
        d = h - 6
        x = w - d - 3 if self._checked else 3
        p.setBrush(thumb)
        p.drawEllipse(x, 3, d, d)
        p.end()


class StatCard(Card):
    """Compact KPI card with title, large value and footnote."""

    def __init__(
        self,
        title: str,
        value: str = "—",
        foot: str = "",
        *,
        accent: str | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent, object_name="card", margins=(16, 13, 16, 13), spacing=4)
        self.title_label = label(title, "muted")
        self.value_label = label(value, "kpiValue")
        self.foot_label = label(foot, "small", wrap=True)
        if accent:
            self.value_label.setStyleSheet(f"color: {accent};")
        self.box.addWidget(self.title_label)
        self.box.addWidget(self.value_label)
        self.box.addWidget(self.foot_label)

    def set_data(self, value: str, foot: str = "") -> None:
        self.value_label.setText(str(value))
        self.foot_label.setText(str(foot))


def info_grid(pairs: Iterable[tuple[str, str]], columns: int = 2) -> QWidget:
    """Simple key/value grid; long values are selectable and wrap."""

    wrap = QWidget()
    grid = QGridLayout(wrap)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(14)
    grid.setVerticalSpacing(7)
    items = list(pairs)
    for idx, (key, value) in enumerate(items):
        row = idx // columns
        col = (idx % columns) * 2
        k = label(key, "muted")
        v = label(value or "—", "mono", wrap=True, selectable=True)
        k.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        v.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        grid.addWidget(k, row, col)
        grid.addWidget(v, row, col + 1)
        grid.setColumnStretch(col + 1, 1)
    return wrap


class ScrollPage(QWidget):
    """A page with a vertical scroll area; call ``clear()`` then fill ``body``."""

    def __init__(self, parent: QWidget | None = None, margins: tuple[int, int, int, int] = (24, 18, 24, 32)):
        super().__init__(parent)
        self.setObjectName("pageRoot")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content = QWidget()
        self.content.setObjectName("scrollBody")
        self.body = QVBoxLayout(self.content)
        self.body.setContentsMargins(*margins)
        self.body.setSpacing(14)
        self.scroll_area.setWidget(self.content)
        outer.addWidget(self.scroll_area)
        # Backwards-compatible alias used by restored lifecycle pages.
        self.scroll = self.scroll_area  # type: ignore[assignment, method-assign]

    def clear(self) -> None:
        clear_layout(self.body)

    def add_stretch(self) -> None:
        self.body.addStretch(1)

    def loading(self, text: str = "正在加载…") -> None:
        self.clear()
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 60, 0, 60)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(label(text, "muted"))
        self.body.addWidget(row)

    def error(self, message: str, retry=None) -> None:
        self.clear()
        card = Card()
        card.box.addWidget(label("加载失败", "h2"))
        card.box.addWidget(label(message, "error", wrap=True, selectable=True))
        if retry is not None:
            row = QHBoxLayout()
            btn = make_button("重试", "secondary", size="sm")
            btn.clicked.connect(retry)
            row.addWidget(btn)
            row.addStretch(1)
            card.box.addLayout(row)
        self.body.addWidget(card)

    def empty(self, title: str, desc: str = "") -> None:
        box = Card()
        title_label = label(title, "h2", wrap=True)
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.box.addWidget(title_label)
        if desc:
            d = label(desc, "muted", wrap=True)
            d.setAlignment(Qt.AlignmentFlag.AlignCenter)
            box.box.addWidget(d)
        self.body.addWidget(box)


def clear_layout(layout: QLayout) -> None:
    """Remove and delete all items in a layout (nested layouts included)."""

    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            continue
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
            continue
        child = item.layout()
        if child is not None:
            clear_layout(child)
            child.deleteLater()


def card_title(text: str, right: QWidget | None = None) -> QWidget:
    row = QWidget()
    lay = QHBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(8)
    lay.addWidget(label(text, "h2"))
    lay.addStretch(1)
    if right is not None:
        lay.addWidget(right)
    return row


def section_header(title: str, subtitle: str = "", right: QWidget | None = None) -> QWidget:
    row = QWidget()
    lay = QHBoxLayout(row)
    lay.setContentsMargins(0, 4, 0, 0)
    lay.setSpacing(10)
    col = QVBoxLayout()
    col.setSpacing(2)
    col.addWidget(label(title, "h2"))
    if subtitle:
        col.addWidget(label(subtitle, "small", wrap=True))
    lay.addLayout(col, 1)
    if right is not None:
        lay.addWidget(right, 0, Qt.AlignmentFlag.AlignVCenter)
    return row


def page_header(title: str, subtitle: str = "", actions: QWidget | None = None) -> QWidget:
    row = QWidget()
    lay = QHBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 2)
    lay.setSpacing(12)
    col = QVBoxLayout()
    col.setSpacing(3)
    col.addWidget(label(title, "h1"))
    if subtitle:
        col.addWidget(label(subtitle, "muted", wrap=True))
    lay.addLayout(col, 1)
    if actions is not None:
        lay.addWidget(actions, 0, Qt.AlignmentFlag.AlignTop)
    return row


def chips(items: Iterable[str], tone: str = "gray") -> QWidget:
    wrap = QWidget()
    flow = FlowLayout(wrap, margin=0, h_spacing=6, v_spacing=6)
    for text in items:
        if str(text).strip():
            flow.addWidget(badge(clean_inline(text), tone))
    return wrap


__all__ = [
    "Badge",
    "BrandMark",
    "CATEGORY_LABEL",
    "CATEGORY_SHORT",
    "CATEGORY_TONE",
    "Card",
    "FIT_META",
    "FlowLayout",
    "ProgressBar",
    "RUNTIME_LABEL",
    "RingMeter",
    "STATUS_META",
    "ScrollPage",
    "StatCard",
    "TIER_LABEL",
    "ToggleSwitch",
    "badge",
    "card_title",
    "category_label",
    "chips",
    "clean_inline",
    "clear_layout",
    "copy_to_clipboard",
    "esc",
    "fit_meta",
    "fmt_duration",
    "fmt_gb",
    "fmt_num",
    "fmt_time",
    "hline",
    "info_grid",
    "label",
    "make_button",
    "make_icon",
    "page_header",
    "pill_button",
    "runtime_label",
    "section_header",
]
