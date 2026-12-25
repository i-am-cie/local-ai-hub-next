"""v0.15.2 regression tests: light minimal app icon across assets/UI/previews."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from local_ai_hub.desktop.theme import COLORS, DARK, LIGHT
from local_ai_hub.desktop.widgets import BrandMark

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "src" / "local_ai_hub" / "assets"
DESIGN = ROOT / "docs" / "design"
EXPECTED_SIZES = {16, 20, 24, 32, 40, 48, 64, 128, 256}


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


def _ico_frames() -> dict[int, bytes]:
    raw = (ASSETS / "app.ico").read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", raw, 0)
    assert reserved == 0 and kind == 1
    frames: dict[int, bytes] = {}
    for idx in range(count):
        width, height, _colors, _res, _planes, _bits, size, offset = struct.unpack_from("<BBBBHHII", raw, 6 + idx * 16)
        frames[256 if width == 0 else width] = raw[offset : offset + size]
    return frames


def _decode(blob: bytes) -> QImage:
    img = QImage.fromData(blob, "PNG")
    assert not img.isNull()
    return img.convertToFormat(QImage.Format.Format_RGBA8888)


def _luminance_stats(img: QImage) -> tuple[float, int, int]:
    """Return (mean luminance of opaque pixels, opaque pixel count, dark opaque pixel count)."""

    total_lum = 0.0
    opaque = 0
    dark = 0
    for y in range(img.height()):
        for x in range(img.width()):
            r, g, b, a = img.pixelColor(x, y).getRgb()
            if a < 200:
                continue
            lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
            total_lum += lum
            opaque += 1
            if lum < 60:
                dark += 1
    return (total_lum / opaque if opaque else 0.0), opaque, dark


def test_ico_contains_exact_nine_decodable_light_frames() -> None:
    frames = _ico_frames()
    assert set(frames) == EXPECTED_SIZES
    for size in sorted(EXPECTED_SIZES):
        img = _decode(frames[size])
        assert img.width() == size and img.height() == size
        mean_lum, opaque, dark = _luminance_stats(img)
        # Pale tile dominates and there are no dark blocks / neon black areas.
        assert opaque > size * size * 0.6, f"{size}px icon frame is mostly transparent"
        assert mean_lum > 160, f"{size}px icon frame is too dark ({mean_lum:.1f})"
        assert dark < opaque * 0.01, f"{size}px icon frame contains dark blocks"
        # Rounded tile leaves the extreme corners transparent.
        assert img.pixelColor(0, 0).alpha() == 0


def test_app_png_is_512_and_docs_preview_matches() -> None:
    for path in (
        ASSETS / "app.png",
        ROOT / "docs" / "assets" / "app-icon.png",
        DESIGN / "app-icon.png",
    ):
        assert path.is_file(), path
        assert path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        img = _decode(path.read_bytes())
        assert img.width() == 512 and img.height() == 512
        mean_lum, opaque, dark = _luminance_stats(img)
        assert mean_lum > 160
        assert dark == 0

    for name in (
        "app-icon-a.png",
        "app-icon-b.png",
        "app-icon-c.png",
        "app-icon-a-64.png",
        "app-icon-b-64.png",
        "app-icon-c-64.png",
        "app-icon-preview.png",
        "app-icon-sizes.png",
    ):
        assert (DESIGN / name).is_file(), name
        assert (DESIGN / name).stat().st_size > 1000


def test_all_icon_references_point_to_new_light_assets() -> None:
    spec = (ROOT / "LocalAIHub.spec").read_text(encoding="utf-8")
    assert 'assets" / "app.ico"' in spec
    installer = (ROOT / "installer" / "LocalAIHub.iss").read_text(encoding="utf-8")
    assert "SetupIconFile={#ProjectRoot}\\src\\local_ai_hub\\assets\\app.ico" in installer
    release = (ROOT / "scripts" / "release_security.py").read_text(encoding="utf-8")
    assert '"local_ai_hub/assets/app.ico"' in release
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "docs/assets/app-icon.png" in readme
    for rel in ("desktop_app.py", "desktop/main_window.py", "desktop/tray.py"):
        source = (ROOT / "src" / "local_ai_hub" / rel).read_text(encoding="utf-8")
        assert '"app.ico"' in source


def test_brand_mark_uses_new_light_tokens_and_paints_light(qapp) -> None:
    for key in ("brand_bg_top", "brand_bg_bottom", "brand_blue", "brand_cyan", "brand_lavender"):
        assert key in DARK and key in LIGHT and DARK[key] == LIGHT[key]
    assert COLORS["brand_bg_bottom"] in ("#e6f0ff", "#E6F0FF")
    mark = BrandMark(64)
    try:
        image = mark.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
        assert image.width() == 64 and image.height() == 64
        mean_lum, opaque, dark = _luminance_stats(image)
        assert opaque > 64 * 64 * 0.5
        assert mean_lum > 150
        assert dark == 0
    finally:
        mark.close()
        qapp.processEvents()
