"""Reusable native Qt widgets for the Local AI Hub desktop application."""

from __future__ import annotations

import html
from collections.abc import Iterable
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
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
    QStyle,
    QStyleOptionButton,
    QVBoxLayout,
    QWidget,
)

from . import motion
from .theme import COLORS, accent_for, repolish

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
    "llamacpp": "llama.cpp",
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
    raw_fit = str(fit.get("fit") or "")
    if not raw_fit and not fit.get("fit_label"):
        # Missing hardware/fit information must never be presented as a
        # positive fit; show an explicit "unconfirmed" label instead.
        return "适配未确认", ("red" if fit.get("usable") is False else "gray")
    label, tone = FIT_META.get(raw_fit, (str(fit.get("fit") or "适配未确认"), fallback_tone))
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


GGUF_HOSTABLE_RUNTIMES = {"gguf", "lmstudio"}


def gguf_candidate_path(record: dict[str, Any]) -> str | None:
    """返回一条扫描记录指向的本地 .gguf 路径；不可托管时返回 None。

    仅做 UI 侧轻量判定，最终以 engine 解析为准。带 endpoint 的外部已运行服务
    不属于“本机已有 GGUF 文件”，不提供托管入口。
    """

    if record.get("source") != "discovered":
        return None
    runtime = str(record.get("runtime") or "")
    if runtime not in GGUF_HOSTABLE_RUNTIMES:
        return None

    install = str(record.get("install_path") or "").strip()
    if install.lower().endswith(".gguf"):
        return install

    runtime_model = str(record.get("runtime_model") or "").strip()
    candidates: list[str] = []
    if install and runtime_model:
        candidates.append(str(Path(install) / runtime_model))
    raw_meta = record.get("metadata")
    meta = raw_meta if isinstance(raw_meta, dict) else {}
    files = meta.get("files") or []
    first_file = str(files[0] or "") if files else ""
    if first_file:
        if install:
            candidates.append(str(Path(install) / first_file))
        candidates.append(first_file)
    for candidate in candidates:
        if candidate.lower().endswith(".gguf"):
            return candidate
    return None


def is_external_service(record: dict[str, Any]) -> bool:
    """已在外部运行、由原工具管理的接入服务（不接管、不自动启动）。"""

    return bool(record.get("endpoint")) and str(record.get("runtime") or "") in {"llamacpp", "ollama"}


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
def make_icon(name: str, color: str | None = None, size: int = 18) -> QIcon:
    """Draw a theme-colored line icon (resolves the current palette on every call)."""

    return _make_icon_cached(name, color or COLORS["muted_fg"], size)


@lru_cache(maxsize=256)
def _make_icon_cached(name: str, color: str, size: int = 18) -> QIcon:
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
    elif name in {"sun", "light"}:
        p.drawEllipse(px(6), px(6), px(6), px(6))
        for x1, y1, x2, y2 in (
            (9, 1.5, 9, 3.6),
            (9, 14.4, 9, 16.5),
            (1.5, 9, 3.6, 9),
            (14.4, 9, 16.5, 9),
            (3.7, 3.7, 5.2, 5.2),
            (12.8, 12.8, 14.3, 14.3),
            (3.7, 14.3, 5.2, 12.8),
            (12.8, 5.2, 14.3, 3.7),
        ):
            p.drawLine(px(x1), px(y1), px(x2), px(y2))
    elif name in {"moon", "dark"}:
        path = QPainterPath()
        path.addEllipse(px(3), px(2.5), px(12), px(12))
        cut = QPainterPath()
        cut.addEllipse(px(6.6), px(0.6), px(11), px(11))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(color)))
        p.drawPath(path.subtracted(cut))
    elif name == "star":
        # 五角星（GitHub Star 引导）
        p.drawPolygon(
            [
                QPoint(px(9), px(2.2)),
                QPoint(px(10.9), px(6.9)),
                QPoint(px(16), px(7.3)),
                QPoint(px(12.1), px(10.5)),
                QPoint(px(13.3), px(15.5)),
                QPoint(px(9), px(12.7)),
                QPoint(px(4.7), px(15.5)),
                QPoint(px(5.9), px(10.5)),
                QPoint(px(2), px(7.3)),
                QPoint(px(7.1), px(6.9)),
            ]
        )
    elif name in {"rss", "community", "news"}:
        # RSS-style icon: one dot + two broadcast arcs.
        dot(4.6, 13.4, 1.6)
        p.drawArc(px(1), px(9.8), px(7.2), px(7.2), 0, 90 * 16)
        p.drawArc(px(1), px(5.2), px(11.8), px(11.8), 0, 90 * 16)
    elif name in {"film", "clapper"}:
        # 场记板：板身 + 顶部夹板斜纹
        p.drawRoundedRect(px(3), px(5), px(12), px(9.5), 1.5, 1.5)
        p.drawLine(px(3), px(7.5), px(15), px(7.5))
        p.drawPolyline(
            [
                QPoint(px(3.5), px(4.5)),
                QPoint(px(6), px(3)),
                QPoint(px(8.5), px(4.5)),
                QPoint(px(11), px(3)),
                QPoint(px(14.5), px(4.5)),
            ]
        )
    else:
        p.drawRoundedRect(px(3), px(3), px(12), px(12), 3, 3)
        dot(9, 9, 1.6)
    p.end()
    return QIcon(pm)


class BrandMark(QWidget):
    """Vector brand mark (v0.15.2): light tile + minimal soft node cluster."""

    def __init__(self, size: int = 36, parent: QWidget | None = None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = float(self._size)
        p.scale(s / 1024.0, s / 1024.0)
        p.setPen(Qt.PenStyle.NoPen)

        path = QPainterPath()
        path.addRoundedRect(QRectF(48, 48, 928, 928), 226, 226)
        glow = QRadialGradient(QPointF(330, 300), 760)
        glow.setColorAt(0.0, QColor(255, 255, 255, 210))
        glow.setColorAt(0.55, QColor(255, 255, 255, 40))
        glow.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillPath(path, glow)

        grad = QLinearGradient(96, 60, 940, 976)
        grad.setColorAt(0.0, QColor(COLORS["brand_bg_top"]))
        grad.setColorAt(0.52, QColor(COLORS["brand_bg_mid"]))
        grad.setColorAt(1.0, QColor(COLORS["brand_bg_bottom"]))
        p.setOpacity(0.78)
        p.fillPath(path, grad)
        p.setOpacity(1.0)
        shade = QLinearGradient(0, 540, 0, 976)
        shade.setColorAt(0.0, QColor(205, 224, 255, 0))
        shade.setColorAt(1.0, QColor(205, 224, 255, 90))
        p.fillPath(path, shade)

        p.setPen(QPen(QColor(COLORS["brand_border"]), 12))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        hi = QPainterPath()
        hi.addRoundedRect(QRectF(68, 68, 888, 888), 208, 208)
        p.setPen(QPen(QColor(255, 255, 255, 170), 8))
        p.drawPath(hi)

        halo = QRadialGradient(QPointF(512, 512), 360)
        halo.setColorAt(0.0, QColor(120, 170, 255, 48))
        halo.setColorAt(1.0, QColor(120, 170, 255, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(512, 512), 360, 360)

        def soft_circle(cx: float, cy: float, radius: float, light_key: str, deep_key: str) -> None:
            deep = QColor(COLORS[deep_key])
            rg = QRadialGradient(QPointF(cx - radius * 0.32, cy - radius * 0.36), radius * 1.45)
            rg.setColorAt(0.0, QColor(COLORS[light_key]))
            rg.setColorAt(0.62, deep)
            rg.setColorAt(1.0, deep.darker(108))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(rg)
            p.drawEllipse(QPointF(cx, cy), radius, radius)

        soft_circle(742, 310, 102, "brand_cyan_light", "brand_cyan")
        soft_circle(282, 714, 102, "brand_lavender_light", "brand_lavender")
        soft_circle(512, 512, 208, "brand_blue_light", "brand_blue")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 96))
        p.drawEllipse(QPointF(446, 444), 64, 64)
        p.end()


class RingMeter(QWidget):
    """Circular resource meter used in the dashboard hero card."""

    def __init__(
        self,
        label: str = "",
        value_text: str = "—",
        note: str = "",
        percent: float = 0.0,
        color: str | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._label = label
        self._value_text = value_text
        self._note = note
        self._percent = max(0.0, min(100.0, float(percent)))
        self._color_raw = color or COLORS["cyan"]
        self._color = accent_for(self._color_raw)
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
            self._color_raw = color
            self._color = accent_for(color)
        self.update()

    def refresh_theme(self) -> None:
        self._color = accent_for(self._color_raw)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy, radius = self.width() / 2.0, 50.0, 38.0
        rect = QRect(int(cx - radius), int(cy - radius), int(radius * 2), int(radius * 2))
        pen = QPen(QColor(COLORS["ring_track"]), 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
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


class ResponsiveGrid(QWidget):
    """Equal-width card grid that drops columns when the available width shrinks.

    A plain ``QGridLayout`` of cards forces the whole page wider than a small
    window (cards get clipped at the right edge because horizontal scrolling is
    disabled).  This widget recomputes the column count on every resize from the
    widest card's minimum width and re-flows the same card instances, so a
    4-across row becomes 2x2 (or a single column) on narrow windows.
    """

    def __init__(
        self,
        widgets: Iterable[QWidget] | None = None,
        *,
        max_cols: int = 4,
        min_col_width: int = 240,
        spacing: int = 12,
        col_options: Iterable[int] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._widgets: list[QWidget] = list(widgets or [])
        self._max_cols = max(1, int(max_cols))
        self._min_col_width = max(40, int(min_col_width))
        self._spacing = max(0, int(spacing))
        raw_cols = col_options or range(1, self._max_cols + 1)
        options = sorted({max(1, min(self._max_cols, int(c))) for c in raw_cols}, reverse=True)
        self._options = options or [1]
        self._cols = 0
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(self._spacing)
        self._grid.setVerticalSpacing(self._spacing)
        # Width is always dictated by the parent column (never by the card row).
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._relayout(min(self._max_cols, max(1, len(self._widgets))))

    # -- public API -------------------------------------------------------
    def widgets(self) -> list[QWidget]:
        return list(self._widgets)

    def columns(self) -> int:
        return self._cols

    def columns_for_width(self, width: int) -> int:
        count = len(self._widgets)
        if count <= 0:
            return 1
        need = 0
        for widget in self._widgets:
            widget.ensurePolished()
            need = max(need, widget.minimumSizeHint().width())
        unit = max(need, self._min_col_width, 1)
        for cols in self._options:
            cc = min(cols, count)
            if cc * unit + (cc - 1) * self._spacing <= width:
                return cc
        return 1

    # -- Qt overrides -------------------------------------------------------
    def resizeEvent(self, event) -> None:  # noqa: N802
        cols = self.columns_for_width(self.width())
        if cols != self._cols:
            self._relayout(cols)
        super().resizeEvent(event)

    # -- internals ----------------------------------------------------------
    def _relayout(self, cols: int) -> None:
        cols = max(1, int(cols))
        self._cols = cols
        grid = self._grid
        while grid.count():
            grid.takeAt(0)
        for col in range(len(self._widgets) + 1):
            grid.setColumnStretch(col, 1 if col < cols else 0)
            grid.setColumnMinimumWidth(col, 0)
        for idx, widget in enumerate(self._widgets):
            row, col = divmod(idx, cols)
            grid.addWidget(widget, row, col)
            widget.show()
        self.updateGeometry()


class AdaptiveRow(QWidget):
    """Primary block + secondary block side by side, stacked when space runs out."""

    def __init__(
        self,
        primary: QWidget,
        secondary: QWidget,
        *,
        stack_below: int = 900,
        spacing: int = 16,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._primary = primary
        self._secondary = secondary
        self._stack_below = max(0, int(stack_below))
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(spacing)
        self._grid.setVerticalSpacing(spacing)
        self._stacked: bool | None = None
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._apply(True)

    def is_stacked(self) -> bool:
        return bool(self._stacked)

    def resizeEvent(self, event) -> None:  # noqa: N802
        width = self.width()
        need = (
            self._primary.minimumSizeHint().width()
            + self._secondary.minimumSizeHint().width()
            + self._grid.horizontalSpacing()
        )
        stacked = width < need or (self._stack_below > 0 and width < self._stack_below)
        self._apply(stacked)
        super().resizeEvent(event)

    def _apply(self, stacked: bool) -> None:
        if self._stacked == stacked:
            return
        self._stacked = stacked
        grid = self._grid
        while grid.count():
            grid.takeAt(0)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 0)
        if stacked:
            grid.addWidget(self._primary, 0, 0)
            grid.addWidget(self._secondary, 1, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        else:
            grid.addWidget(self._primary, 0, 0)
            grid.addWidget(self._secondary, 0, 1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        self._primary.show()
        self._secondary.show()
        self.updateGeometry()


# --------------------------------------------------------------------------- basic widgets
class ElidedLabel(QLabel):
    """Single-line label that shows ``…`` instead of forcing its row wider.

    ``text()`` always returns the full string (so callers and tests keep
    seeing the complete subtitle); the visible glyphs are elided from the right
    to the current width, and the full text is exposed as a tooltip.
    """

    def __init__(self, text: str = "", role: str | None = None, parent: QWidget | None = None):
        super().__init__("", parent)
        self._full_text = str(text or "")
        if role:
            self.setProperty("role", role)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        self._refresh_elide()

    def full_text(self) -> str:
        return self._full_text

    def setText(self, text: str) -> None:  # noqa: N802
        self._full_text = str(text or "")
        self._refresh_elide()

    def text(self) -> str:
        return self._full_text

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._refresh_elide()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._refresh_elide()

    def _refresh_elide(self) -> None:
        width = self.width()
        if width <= 0 or not self._full_text:
            QLabel.setText(self, self._full_text)
            self.setToolTip("")
            return
        elided = self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, max(0, width - 2))
        QLabel.setText(self, elided)
        self.setToolTip(self._full_text if elided != self._full_text else "")


def label(text: str = "", role: str | None = None, *, wrap: bool = False, selectable: bool = False) -> QLabel:
    lbl = QLabel(text)
    # Model output, logs and links are plain text: never interpret them as HTML.
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        lbl.setProperty("role", role)
    if wrap:
        lbl.setWordWrap(True)
        lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    if selectable:
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lbl


#: Screen-reader labels for icon-only buttons; keys match the icon names
#: accepted by :func:`make_icon`.
ICON_ACCESSIBLE_NAMES: dict[str, str] = {
    "overview": "总览",
    "dashboard": "总览",
    "layers": "档位",
    "tiers": "档位",
    "catalog": "模型目录",
    "box": "模型目录",
    "scan": "扫描",
    "radar": "扫描",
    "sync": "同步",
    "cloud": "同步",
    "settings": "设置",
    "sliders": "设置",
    "refresh": "刷新",
    "search": "搜索",
    "copy": "复制",
    "folder": "打开目录",
    "external": "打开外部链接",
    "star": "GitHub Star",
    "check": "确认",
    "play": "播放",
    "export": "导出",
    "bolt": "启动",
    "info": "信息",
    "deploy": "部署",
    "rocket": "部署",
    "database": "数据库",
    "terminal": "终端",
    "bot": "助手",
    "book": "文档",
    "plug": "连接",
    "sun": "浅色模式",
    "light": "浅色模式",
    "moon": "深色模式",
    "dark": "深色模式",
    "film": "漫剧",
    "clapper": "漫剧",
    "rss": "社区动态",
    "community": "社区动态",
    "news": "社区动态",
}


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
        btn.setProperty("iconName", icon_name)
        color = button_icon_color(btn)
        btn.setIcon(make_icon(icon_name, color))
        btn.setIconSize(QSize(15, 15))
    # Explicit accessible name so screen readers announce icon-only buttons.
    accessible = text.strip() if text else ICON_ACCESSIBLE_NAMES.get(icon_name or "")
    if accessible:
        btn.setAccessibleName(accessible)
    if tooltip:
        btn.setToolTip(tooltip)
    # Mouse clicks must not leave a focus square on any button/pill/nav item.
    btn.clicked.connect(btn.clearFocus)
    return btn


def button_icon_color(btn: QPushButton) -> str:
    """Resolve the icon color for a button under the active theme."""

    variant = str(btn.property("variant") or "")
    if variant == "primary":
        return COLORS["on_accent"]
    if variant == "dangerSolid":
        return COLORS["on_danger"]
    if btn.isCheckable() and btn.isChecked() and (btn.property("nav") == "true" or btn.property("pill") == "true"):
        return COLORS["accent"]
    return COLORS["muted_fg"]


def refresh_button_icons(root: QWidget) -> None:
    """Redraw icons of every ``make_button(..., icon_name=...)`` button in ``root``."""

    for btn in root.findChildren(QPushButton):
        icon_name = btn.property("iconName")
        if not icon_name:
            continue
        color = button_icon_color(btn)
        if btn.property("nav") == "true" or btn.property("pill") == "true":
            color = COLORS["accent"] if btn.isChecked() else COLORS["muted_fg"]
        btn.setIcon(make_icon(str(icon_name), color))


def pill_button(text: str) -> QPushButton:
    btn = QPushButton(text)
    btn.setCheckable(True)
    btn.setProperty("pill", "true")
    btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
    btn.clicked.connect(btn.clearFocus)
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
        margins: tuple[int, int, int, int] = (16, 16, 16, 16),
        spacing: int = 12,
    ):
        super().__init__(parent)
        self.setObjectName(object_name or ("cardFlat" if flat else "card"))
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(*margins)
        self.box.setSpacing(spacing)
        # Legacy pages use ``card.layout`` while newer pages use ``card.box``.
        cast(Any, self).layout = self.box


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
    """Thin progress bar with a restrained flowing highlight while active."""

    def __init__(self, value: int | float = 0, tone: str = "lime", parent: QWidget | None = None):
        super().__init__(parent)
        self.setRange(0, 100)
        self.setTextVisible(False)
        self.setFixedHeight(7)
        self.setProperty("tone", tone)
        self._flow_phase = 0.0
        self._flow_timer = QTimer(self)
        self._flow_timer.setInterval(60)
        self._flow_timer.timeout.connect(self._tick_flow)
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
        self._sync_flow()

    def _is_flowing(self) -> bool:
        if not motion.active() or not self.isVisible():
            return False
        if self.maximum() == self.minimum():
            return True
        if self.maximum() <= self.minimum():
            return False
        return self.value() > self.minimum() and self.value() < self.maximum()

    def _sync_flow(self) -> None:
        if self._is_flowing():
            if not self._flow_timer.isActive():
                self._flow_timer.start()
        elif self._flow_timer.isActive():
            self._flow_timer.stop()

    def _tick_flow(self) -> None:
        if not self._is_flowing():
            self._flow_timer.stop()
            return
        self._flow_phase = (self._flow_phase + 0.045) % 1.0
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync_flow()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._flow_timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if not motion.active() or self.width() <= 2 or self.height() <= 0:
            return
        busy = self.maximum() == self.minimum()
        if not busy and (self.maximum() <= self.minimum() or self.value() >= self.maximum()):
            return
        try:
            ratio = (
                1.0
                if busy
                else max(0.0, min(1.0, (self.value() - self.minimum()) / max(1, self.maximum() - self.minimum())))
            )
            if ratio <= 0.01:
                return
            chunk_w = self.width() * ratio
            band_w = max(24.0, min(self.width() * 0.3, 90.0))
            travel = chunk_w + band_w * 2
            x = -band_w + self._flow_phase * travel
            grad = QLinearGradient(x, 0, x + band_w, 0)
            grad.setColorAt(0.0, QColor(255, 255, 255, 0))
            grad.setColorAt(0.5, QColor(255, 255, 255, 44))
            grad.setColorAt(1.0, QColor(255, 255, 255, 0))
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setClipRect(QRectF(0, 0, chunk_w, float(self.height())))
            p.fillRect(QRectF(x, 0, band_w, float(self.height())), grad)
            p.end()
        except Exception:  # noqa: BLE001 - decorative only
            pass


class BreathingDot(QWidget):
    """Small soft breathing dot used for idle / waiting states."""

    def __init__(self, size: int = 10, parent: QWidget | None = None):
        super().__init__(parent)
        self._dot = max(6, int(size))
        self.setFixedSize(self._dot, self._dot)
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(70)
        self._timer.timeout.connect(self._tick)

    def _tick(self) -> None:
        if not motion.active():
            self._timer.stop()
            self.update()
            return
        self._phase = (self._phase + 0.07) % 1.0
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if motion.active() and not self._timer.isActive():
            self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        color = QColor(COLORS["accent"])
        if motion.active():
            # 0.35 .. 1.0 smooth sine breathing.
            import math

            strength = 0.5 + 0.5 * math.sin(self._phase * 6.283185)
            color.setAlpha(int(90 + 150 * strength))
        else:
            color.setAlpha(180)
        p.setBrush(color)
        pad = 1.0
        p.drawEllipse(QRectF(pad, pad, self._dot - 2 * pad, self._dot - 2 * pad))
        p.end()


class ShimmerLabel(QLabel):
    """Single-line muted status text with a slow soft highlight sweep."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(70)
        self._timer.timeout.connect(self._tick)

    def _tick(self) -> None:
        if not motion.active():
            self._timer.stop()
            self.update()
            return
        self._phase = (self._phase + 0.035) % 1.0
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if motion.active() and not self._timer.isActive():
            self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if not motion.active():
            return
        text = self.text()
        if not text or self.width() <= 2:
            return
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            fm = self.fontMetrics()
            rect = self.contentsRect()
            baseline = rect.top() + (rect.height() + fm.ascent() - fm.descent()) / 2
            path = QPainterPath()
            path.addText(QPointF(rect.left(), baseline), self.font(), text)
            sweep_w = max(42.0, min(120.0, rect.width() * 0.5))
            x = rect.left() - sweep_w + self._phase * (rect.width() + sweep_w * 2)
            grad = QLinearGradient(x, 0, x + sweep_w, 0)
            accent = QColor(COLORS["accent"])
            grad.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 0))
            grad.setColorAt(0.5, QColor(accent.red(), accent.green(), accent.blue(), 95))
            grad.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 0))
            p.setClipRect(rect)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(grad))
            p.drawPath(path)
            p.end()
        except Exception:  # noqa: BLE001 - decorative only
            pass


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
            track, thumb = QColor(COLORS["toggle_disabled_track"]), QColor(COLORS["toggle_disabled_thumb"])
        elif self._checked:
            track, thumb = QColor(COLORS["accent"]), QColor(COLORS["on_accent"])
        else:
            track, thumb = QColor(COLORS["toggle_off_track"]), QColor(COLORS["toggle_off_thumb"])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(0, 0, w, h, h / 2, h / 2)
        d = h - 6
        x = w - d - 3 if self._checked else 3
        p.setBrush(thumb)
        p.drawEllipse(x, 3, d, d)
        p.end()


class CheckBox(QCheckBox):
    """A check box whose checked indicator shows an explicit contrast check mark.

    The global QSS styles the indicator as a filled block, but once an indicator
    is styled Qt drops the native check glyph, so a checked box looked like an
    unreadable solid square. This widget lets the base implementation paint the
    box and label, then overlays a crisp ``on_accent`` polyline check on the
    indicator when checked. ``setChecked`` / ``isChecked`` / ``isEnabled`` keep
    their ``QCheckBox`` semantics.
    """

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if not self.isChecked():
            return
        option = QStyleOptionButton()
        self.initStyleOption(option)
        rect = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
        if rect.isEmpty():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = QColor(COLORS["on_accent"] if self.isEnabled() else COLORS["disabled_fg"])
        pen = QPen(
            color,
            1.8,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        painter.setPen(pen)
        pad_x = rect.width() * 0.24
        pad_y = rect.height() * 0.22
        points = [
            QPointF(rect.left() + pad_x, rect.center().y() + 0.5),
            QPointF(rect.center().x() - 1.0, rect.bottom() - pad_y),
            QPointF(rect.right() - pad_x, rect.top() + pad_y),
        ]
        painter.drawPolyline(points)
        painter.end()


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
        super().__init__(parent, object_name="card", margins=(16, 16, 16, 16), spacing=4)
        self.title_label = label(title, "muted")
        self.value_label = label(value, "kpiValue")
        self.foot_label = label(foot, "small", wrap=True)
        self._accent_raw: str | None = accent
        if accent:
            self.value_label.setStyleSheet(f"color: {accent_for(accent)};")
        self.box.addWidget(self.title_label)
        self.box.addWidget(self.value_label)
        self.box.addWidget(self.foot_label)

    def set_data(self, value: str, foot: str = "") -> None:
        self.value_label.setText(str(value))
        self.foot_label.setText(str(foot))

    def refresh_theme(self) -> None:
        if self._accent_raw:
            self.value_label.setStyleSheet(f"color: {accent_for(self._accent_raw)};")


def info_grid(pairs: Iterable[tuple[str, str]], columns: int = 2) -> QWidget:
    """Simple key/value grid; long values are selectable and wrap."""

    wrap = QWidget()
    grid = QGridLayout(wrap)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(16)
    grid.setVerticalSpacing(8)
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

    def __init__(self, parent: QWidget | None = None, margins: tuple[int, int, int, int] = (24, 20, 24, 32)):
        super().__init__(parent)
        self.setObjectName("pageRoot")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content: QWidget = QWidget()
        self.content.setObjectName("scrollBody")
        self.body: QVBoxLayout = QVBoxLayout(self.content)
        self.body.setContentsMargins(*margins)
        self.body.setSpacing(16)
        self.scroll_area.setWidget(self.content)
        outer.addWidget(self.scroll_area)
        # Backwards-compatible alias used by restored lifecycle pages.
        cast(Any, self).scroll = self.scroll_area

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
            # Important: setParent(None) on a visible widget makes it a visible
            # top-level window until deleteLater() runs.  On Windows that shows
            # up as a stray window flashing/lingering over the app, so hide it
            # first and only then detach it from the layout.
            widget.hide()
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
    lay.setContentsMargins(0, 8, 0, 0)
    lay.setSpacing(12)
    col = QVBoxLayout()
    col.setSpacing(4)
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
    lay.setContentsMargins(0, 0, 0, 4)
    lay.setSpacing(16)
    col = QVBoxLayout()
    col.setSpacing(4)
    col.addWidget(label(title, "h1"))
    if subtitle:
        col.addWidget(label(subtitle, "muted", wrap=True))
    lay.addLayout(col, 1)
    if actions is not None:
        lay.addWidget(actions, 0, Qt.AlignmentFlag.AlignTop)
    return row


def chips(items: Iterable[str], tone: str = "gray") -> QWidget:
    wrap = QWidget()
    flow = FlowLayout(wrap, margin=0, h_spacing=8, v_spacing=8)
    for text in items:
        if str(text).strip():
            flow.addWidget(badge(clean_inline(text), tone))
    return wrap


__all__ = [
    "Badge",
    "BrandMark",
    "BreathingDot",
    "CATEGORY_LABEL",
    "CATEGORY_SHORT",
    "CATEGORY_TONE",
    "Card",
    "CheckBox",
    "FIT_META",
    "FlowLayout",
    "ProgressBar",
    "RUNTIME_LABEL",
    "RingMeter",
    "STATUS_META",
    "ScrollPage",
    "ShimmerLabel",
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
