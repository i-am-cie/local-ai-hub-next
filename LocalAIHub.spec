# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: native Windows desktop EXE (onefile, windowed, no WebUI).

Build with:
    .\\venv\\Scripts\\python.exe -m PyInstaller --noconfirm --clean LocalAIHub.spec
or run .\\scripts\\build_desktop.ps1
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH)  # noqa: F821 - injected by PyInstaller
PKG = ROOT / "src" / "local_ai_hub"

datas = [
    (str(PKG / "data"), "local_ai_hub/data"),
    (str(PKG / "assets"), "local_ai_hub/assets"),
]

hiddenimports = collect_submodules("local_ai_hub.desktop")

a = Analysis(
    ["desktop_launcher.py"],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "pytest",
        "_pytest",
        "fastapi",
        "starlette",
        "uvicorn",
        "pydantic",
        "pydantic_core",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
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