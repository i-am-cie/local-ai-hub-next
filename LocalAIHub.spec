# -*- mode: python ; coding: utf-8 -*-
r"""PyInstaller spec: native Windows desktop EXE (onedir, windowed, no WebUI).

The main distribution is an onedir bundle (``dist\LocalAIHub\LocalAIHub.exe``
plus shared runtime files under ``_internal``) wrapped by the Inno Setup
installer. Onefile is intentionally no longer built as the primary artifact.

Build with:
    .\\.venv\\Scripts\\python.exe -m PyInstaller --noconfirm --clean LocalAIHub.spec
or run .\\scripts\\build_desktop.ps1
"""

import sys
from importlib.metadata import PackageNotFoundError, distribution
from importlib.util import find_spec
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH)  # noqa: F821 - injected by PyInstaller
PKG = ROOT / "src" / "local_ai_hub"

# Compiled native core extension (built by scripts/build_native_core.ps1).
# The pure-Python local_ai_hub.native_core.py fallback stays collectable as source.
_native_pyds = list(PKG.glob("_native_core*.pyd"))
_native_binaries = [(str(p), "local_ai_hub") for p in _native_pyds]

datas = [
    (str(PKG / "data"), "local_ai_hub/data"),
    (str(PKG / "assets"), "local_ai_hub/assets"),
    (str(PKG / "lifecycle" / "data"), "local_ai_hub/lifecycle/data"),
    (str(PKG / "drama" / "data"), "local_ai_hub/drama/data"),
    (str(PKG / "static"), "local_ai_hub/static"),
    (str(ROOT / "skills"), "skills"),
    (str(ROOT / "design-system"), "design-system"),
]

# Optional desktop fallback: the official imageio-ffmpeg packaging layer plus
# the ffmpeg binary it ships, so compose/validation can decode video on a
# machine without a system ffmpeg. Everything is resolved dynamically from the
# build environment (importlib.metadata + find_spec): no venv path, wheel name,
# or version is hard-coded. Hidden imports are added only when the package is
# actually present; if it is missing the build prints a prominent, diagnosable
# warning instead of silently producing a bundle with no ffmpeg fallback.
_ffmpeg_datas: list[tuple[str, str]] = []
_ffmpeg_binaries: list[tuple[str, str]] = []
_ffmpeg_hiddenimports: list[str] = []

_imageio_dist = None
_imageio_spec = None
try:
    _imageio_dist = distribution("imageio-ffmpeg")
    _imageio_spec = find_spec("imageio_ffmpeg")
except PackageNotFoundError:
    _imageio_dist = None
    _imageio_spec = None

if _imageio_dist is not None and _imageio_spec is not None:
    _imageio_version = _imageio_dist.metadata.get("Version", "unknown")
    _pkg_dirs = list(_imageio_spec.submodule_search_locations or [])
    if _pkg_dirs:
        _pkg_dir = Path(_pkg_dirs[0])
        _bin_dir = _pkg_dir / "binaries"
        for _exe in sorted(_bin_dir.glob("ffmpeg*.exe")):
            _ffmpeg_binaries.append((str(_exe), "imageio_ffmpeg/binaries"))
        _ffmpeg_datas += collect_data_files("imageio_ffmpeg")

    # License / notice metadata from the actual dist-info directory.
    _dist_dir = getattr(_imageio_dist, "_path", None)
    if _dist_dir is not None:
        _dist_dir = Path(_dist_dir)
        _notice_target = f"imageio_ffmpeg-{_imageio_version}.dist-info/licenses"
        for _license in sorted(_dist_dir.glob("licenses/LICENSE*")):
            _ffmpeg_datas.append((str(_license), _notice_target))
        for _license in sorted(_dist_dir.glob("LICENSE*")):
            _ffmpeg_datas.append((str(_license), _notice_target))

    _ffmpeg_hiddenimports = ["imageio_ffmpeg", "imageio_ffmpeg.binaries"]
    print(
        f"[imageio-ffmpeg] found {_imageio_version} at {_pkg_dirs[0]}; "
        f"bundling {len(_ffmpeg_binaries)} ffmpeg binary/ies and license notices."
    )
else:
    print(
        "WARNING [imageio-ffmpeg]: package NOT installed in the build environment; "
        "this bundle will ship NO bundled ffmpeg fallback. Install the official "
        "imageio-ffmpeg wheel (see requirements-desktop.txt) before producing a "
        "release bundle, then verify the bundled ffmpeg.exe is present.",
        file=sys.stderr,
    )

datas += _ffmpeg_datas
_native_binaries += _ffmpeg_binaries

hiddenimports = (
    collect_submodules("local_ai_hub.desktop")
    + collect_submodules("local_ai_hub.lifecycle")
    + collect_submodules("local_ai_hub.drama")
    + collect_submodules("local_ai_hub.feedback")
    + [
        "local_ai_hub.native",
        "local_ai_hub.native_core",
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan.off",
    ]
    + _ffmpeg_hiddenimports
)

a = Analysis(
    ["desktop_launcher.py"],
    pathex=[str(ROOT / "src")],
    binaries=_native_binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "pytest",
        "_pytest",
        "mypy",
        "mypy.ast_serialize",
        "ast_serialize",
    ],
    noarchive=False,
    optimize=0,
)

# Keep the bundle self-contained and immune to third-party DLLs injected via the
# build machine's PATH (for example Anaconda's ICU 73 / OpenSSL).  On Windows 11
# Qt 6.12 binds to the built-in System32 icuuc.dll; shadowing it with an older
# PATH copy makes frozen QtCore fail with "procedure could not be found".
_EXCLUDED_BINARY_PREFIXES = ("api-ms-win-", "icu")
_EXCLUDED_BINARY_NAMES = {
    "ucrtbase.dll",
    "libcrypto-3-x64.dll",
    "libssl-3-x64.dll",
}


def _is_polluted_binary(entry):
    name = str(entry[0]).replace("\\", "/").rsplit("/", 1)[-1].lower()
    src = str(entry[1] or "").replace("\\", "/").lower()
    if "\\anaconda\\" in src or "/anaconda/" in src:
        return True
    if name in _EXCLUDED_BINARY_NAMES:
        return True
    return name.startswith(_EXCLUDED_BINARY_PREFIXES) and name.endswith(".dll")


a.binaries = [entry for entry in a.binaries if not _is_polluted_binary(entry)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="LocalAIHub",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(PKG / "assets" / "app.ico"),
    version=str(ROOT / "LocalAIHub.version.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="LocalAIHub",
)