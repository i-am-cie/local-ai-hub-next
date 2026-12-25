"""Generate Local AI Hub v0.15.2 app icon (light minimal candidates + multi-size assets).

Pure Qt (PySide6) rendering: renders a 1024px master and writes PNG previews,
then packs PNG frames into a Windows multi-size ICO (16/20/24/32/40/48/64/128/256).

Design direction (v0.15.2): light, minimal, clean — a pale blue/white rounded
tile with a single soft blue / cyan / lavender geometric mark. No dark blocks,
no neon/lime, no stacked windows and no text.

Variants:
  a  Soft Node    — one blue center node with two soft satellite dots
  b  Soft Petal   — four rounded petals around a white center (pinwheel flower)
  c  Abstract H   — two soft rounded bars joined by a cyan bridge (abstract H)
"""

from __future__ import annotations

import argparse
import struct
from pathlib import Path
from typing import Any, cast

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "src" / "local_ai_hub" / "assets"
DESIGN_DIR = ROOT / "docs" / "design"
DOCS_ASSETS = ROOT / "docs" / "assets"
ICO_SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]

# Light, low-saturation palette shared by all candidates.
TILE_TOP = "#FFFFFF"
TILE_BOTTOM = "#E6F0FF"
TILE_BORDER = "#D2E1F5"
TILE_HIGHLIGHT = "#FFFFFF"
BLUE_LIGHT = "#74B0FF"
BLUE = "#4384F2"
CYAN_LIGHT = "#96E2F7"
CYAN = "#57C0E8"
LAVENDER_LIGHT = "#C8BDFF"
LAVENDER = "#9A8CF0"
SOFT_BLUE_LIGHT = "#A9CCFF"
SOFT_BLUE = "#75A8F5"


def _canvas(size: int = 1024) -> tuple[QImage, QPainter]:
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    p.scale(size / 1024.0, size / 1024.0)
    return img, p


def _tile(p: QPainter) -> None:
    """Pale rounded-square tile with a soft top-left light and a clean hairline border."""

    rect = QRectF(48, 48, 928, 928)
    path = QPainterPath()
    path.addRoundedRect(rect, 226, 226)

    # Very soft inner glow (radial white -> transparent) keeps the tile airy.
    glow = QRadialGradient(QPointF(330, 300), 760)
    glow.setColorAt(0.0, QColor(255, 255, 255, 210))
    glow.setColorAt(0.55, QColor(255, 255, 255, 40))
    glow.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillPath(path, glow)

    grad = QLinearGradient(96, 60, 940, 976)
    grad.setColorAt(0.0, QColor(TILE_TOP))
    grad.setColorAt(0.52, QColor("#F4F8FF"))
    grad.setColorAt(1.0, QColor(TILE_BOTTOM))
    p.setOpacity(0.78)
    p.fillPath(path, grad)
    p.setOpacity(1.0)

    # Subtle bottom-right cool shade for depth without any dark block.
    shade = QLinearGradient(0, 540, 0, 976)
    shade.setColorAt(0.0, QColor(205, 224, 255, 0))
    shade.setColorAt(1.0, QColor(205, 224, 255, 90))
    p.fillPath(path, shade)

    p.setPen(QPen(QColor(TILE_BORDER), 12))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)
    # Soft top inset highlight.
    hi = QPainterPath()
    hi.addRoundedRect(QRectF(68, 68, 888, 888), 208, 208)
    p.setPen(QPen(QColor(255, 255, 255, 170), 8))
    p.drawPath(hi)


def _soft_circle(p: QPainter, center: QPointF, radius: float, light: str, deep: str) -> None:
    grad = QRadialGradient(QPointF(center.x() - radius * 0.32, center.y() - radius * 0.36), radius * 1.45)
    grad.setColorAt(0.0, QColor(light))
    grad.setColorAt(0.62, QColor(deep))
    grad.setColorAt(1.0, QColor(deep).darker(108))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawEllipse(center, radius, radius)


def _soft_capsule(p: QPainter, rect: QRectF, radius: float, light: str, deep: str) -> None:
    grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
    grad.setColorAt(0.0, QColor(light))
    grad.setColorAt(0.55, QColor(deep))
    grad.setColorAt(1.0, QColor(deep).darker(104))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawRoundedRect(rect, radius, radius)


def variant_a(p: QPainter) -> None:
    """Soft Node: one blue center node + two small cyan/lavender satellites."""

    _tile(p)
    # Subtle halo behind the cluster to add gentle depth.
    halo = QRadialGradient(QPointF(512, 512), 360)
    halo.setColorAt(0.0, QColor(120, 170, 255, 48))
    halo.setColorAt(1.0, QColor(120, 170, 255, 0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(halo)
    p.drawEllipse(QPointF(512, 512), 360, 360)

    # Satellites first, then the main center node on top.
    _soft_circle(p, QPointF(742, 310), 102, CYAN_LIGHT, CYAN)
    _soft_circle(p, QPointF(282, 714), 102, LAVENDER_LIGHT, LAVENDER)
    _soft_circle(p, QPointF(512, 512), 208, BLUE_LIGHT, BLUE)
    # Quiet white specular dot for a friendly, soft feel (still one clean mark).
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, 96))
    p.drawEllipse(QPointF(446, 444), 64, 64)


def variant_b(p: QPainter) -> None:
    """Soft Petal: four rounded petals around a clean white center."""

    _tile(p)
    petals = [
        (0, BLUE_LIGHT, BLUE),
        (90, CYAN_LIGHT, CYAN),
        (180, LAVENDER_LIGHT, LAVENDER),
        (270, SOFT_BLUE_LIGHT, SOFT_BLUE),
    ]
    for angle, light, deep in petals:
        p.save()
        p.translate(512, 512)
        p.rotate(angle)
        # A rounded capsule petal reaching upward from near the center.
        rect = QRectF(-112, -372, 224, 372)
        grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        grad.setColorAt(0.0, QColor(light))
        grad.setColorAt(0.55, QColor(deep))
        grad.setColorAt(1.0, QColor(deep).darker(104))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawRoundedRect(rect, 112, 112)
        p.restore()

    # Clean white center (negative space) with a hairline pale-blue ring.
    p.setPen(QPen(QColor(255, 255, 255, 230), 14))
    p.setBrush(QColor(255, 255, 255, 255))
    p.drawEllipse(QPointF(512, 512), 118, 118)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(180, 210, 250, 70))
    p.drawEllipse(QPointF(512, 512), 46, 46)


def variant_c(p: QPainter) -> None:
    """Abstract H: two soft rounded bars joined by a cyan bridge."""

    _tile(p)
    # Bridge behind the two bars.
    _soft_capsule(p, QRectF(396, 438, 232, 148), 74, CYAN_LIGHT, CYAN)
    # Two rounded vertical bars.
    _soft_capsule(p, QRectF(264, 240, 180, 544), 90, BLUE_LIGHT, BLUE)
    _soft_capsule(p, QRectF(580, 240, 180, 544), 90, LAVENDER_LIGHT, LAVENDER)
    # Small quiet highlights on the top-left of each bar.
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, 80))
    p.drawRoundedRect(QRectF(300, 280, 54, 150), 27, 27)
    p.setBrush(QColor(255, 255, 255, 70))
    p.drawRoundedRect(QRectF(616, 280, 54, 150), 27, 27)


VARIANTS = {"a": variant_a, "b": variant_b, "c": variant_c}
VARIANT_LABELS = {"a": "A  Soft Node / 中心节点", "b": "B  Soft Petal / 简约花瓣", "c": "C  Abstract H / 抽象 H"}


def render(variant: str, size: int = 1024) -> QImage:
    img, p = _canvas(size)
    VARIANTS[variant](p)
    p.end()
    return img


def save_png(img: QImage, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    save_format = cast(Any, "PNG")
    if not img.save(str(path), save_format):
        raise RuntimeError(f"failed to write {path}")


def _png_bytes(img: QImage) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice

    arr = QByteArray()
    buf = QBuffer(arr)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    save_format = cast(Any, "PNG")
    if not img.save(buf, save_format):
        raise RuntimeError("PNG encode failed")
    buf.close()
    return bytes(arr.data())


def save_ico(master: QImage, path: Path) -> None:
    frames: list[tuple[int, bytes]] = []
    for size in ICO_SIZES:
        scaled = master.scaled(
            size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        frames.append((size, _png_bytes(scaled)))
    header = struct.pack("<HHH", 0, 1, len(frames))
    data_offset = 6 + 16 * len(frames)
    entries = []
    blobs = []
    for size, blob in frames:
        width = 0 if size >= 256 else size
        height = 0 if size >= 256 else size
        entries.append(struct.pack("<BBBBHHII", width, height, 0, 0, 1, 32, len(blob), data_offset))
        data_offset += len(blob)
        blobs.append(blob)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + b"".join(entries) + b"".join(blobs))


def write_candidate_preview(variant: str) -> None:
    master = render(variant, 1024)
    save_png(master, DESIGN_DIR / f"app-icon-{variant}.png")
    save_png(
        master.scaled(64, 64, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation),
        DESIGN_DIR / f"app-icon-{variant}-64.png",
    )


def write_comparison_sheet(selected: str) -> None:
    """3-up candidate sheet on a soft light canvas + selected icon on light/dark strips."""

    width, height = 1280, 900
    img = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QColor("#F3F6FB"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    p.setFont(QFont("Segoe UI", 16))
    p.setPen(QColor("#26364A"))
    p.drawText(
        QRectF(40, 24, 1200, 44),
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        "v0.15.2 light minimal candidates",
    )

    for idx, key in enumerate(("a", "b", "c")):
        x = 48 + idx * 400
        if key == selected:
            p.setPen(QPen(QColor("#4C8DF2"), 5))
            p.setBrush(QColor("#FFFFFF"))
        else:
            p.setPen(QPen(QColor("#D8E3F1"), 2))
            p.setBrush(QColor("#FAFCFF"))
        p.drawRoundedRect(QRectF(x, 84, 376, 470), 28, 28)
        icon = render(key, 1024).scaled(
            264, 264, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        p.drawImage(int(x + 56), 112, icon)
        p.setPen(QColor("#26364A"))
        p.setFont(QFont("Segoe UI", 13, QFont.Weight.DemiBold))
        p.drawText(QRectF(x + 20, 392, 336, 36), Qt.AlignmentFlag.AlignHCenter, VARIANT_LABELS[key])
        p.setFont(QFont("Segoe UI", 10))
        p.setPen(QColor("#5A6C82"))
        p.drawText(
            QRectF(x + 20, 430, 336, 32),
            Qt.AlignmentFlag.AlignHCenter,
            "SELECTED" if key == selected else "candidate",
        )

    # Light strip + dark strip of the selected icon at real small sizes.
    for strip, bg, fg, title in (
        (620, "#FFFFFF", "#26364A", "selected on light background"),
        (760, "#18202C", "#E8EEF7", "selected on dark taskbar"),
    ):
        p.setPen(QPen(QColor("#D8E3F1"), 2))
        p.setBrush(QColor(bg))
        p.drawRoundedRect(QRectF(40, strip, 1200, 118), 22, 22)
        p.setPen(QColor(fg))
        p.setFont(QFont("Segoe UI", 10))
        p.drawText(QRectF(64, strip + 10, 420, 28), Qt.AlignmentFlag.AlignLeft, title)
        x = 78
        for size in (16, 20, 24, 32, 40, 48, 64):
            icon = render(selected, 1024).scaled(
                size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            y = strip + 55 + (56 - size) // 2
            p.drawImage(int(x), int(y), icon)
            x += size + 22
    p.end()
    save_png(img, DESIGN_DIR / "app-icon-preview.png")


def write_size_sheet(selected: str) -> None:
    """Selected icon at every ICO size over light & dark backgrounds."""

    width, height = 1080, 730
    img = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QColor("#FFFFFF"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.fillRect(0, 365, width, 365, QColor("#18202C"))
    p.setPen(QColor("#26364A"))
    p.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
    p.drawText(QRectF(28, 14, 600, 28), Qt.AlignmentFlag.AlignLeft, "light background")
    p.setPen(QColor("#E8EEF7"))
    p.drawText(QRectF(28, 379, 600, 28), Qt.AlignmentFlag.AlignLeft, "dark taskbar")
    master = render(selected, 1024)
    x = 32
    for size in ICO_SIZES:
        icon = master.scaled(
            size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        y_top = 48 + (238 - size) // 2
        p.drawImage(x, y_top, icon)
        p.drawImage(x, 413 + (238 - size) // 2, icon)
        p.setPen(QColor("#5A6C82"))
        p.setFont(QFont("Segoe UI", 8))
        p.drawText(QRectF(x - 6, 296, size + 12, 20), Qt.AlignmentFlag.AlignHCenter, str(size))
        p.setPen(QColor("#AEB9C8"))
        p.drawText(QRectF(x - 6, 661, size + 12, 20), Qt.AlignmentFlag.AlignHCenter, str(size))
        x += size + 36
    p.end()
    save_png(img, DESIGN_DIR / "app-icon-sizes.png")


def main() -> int:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    _ = app
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", choices=sorted(VARIANTS), default="b")
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--previews-only", action="store_true")
    args = parser.parse_args()
    DESIGN_DIR.mkdir(parents=True, exist_ok=True)
    for key in sorted(VARIANTS):
        write_candidate_preview(key)
    write_comparison_sheet(args.variant)
    write_size_sheet(args.variant)
    if args.previews_only:
        return 0
    master = render(args.variant, 1024)
    if args.install:
        ASSETS.mkdir(parents=True, exist_ok=True)
        save_ico(master, ASSETS / "app.ico")
        DOCS_ASSETS.mkdir(parents=True, exist_ok=True)
        selected_512 = master.scaled(
            512, 512, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        save_png(selected_512, ASSETS / "app.png")
        save_png(selected_512, DESIGN_DIR / "app-icon.png")
        save_png(selected_512, DOCS_ASSETS / "app-icon.png")
        print(f"installed variant {args.variant}: {ASSETS / 'app.ico'} / {ASSETS / 'app.png'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
