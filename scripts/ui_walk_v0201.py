"""v0.20.1 real-window UI walk: captures every major page as a real Qt window.

Usage (from repo root):
  .venv\\Scripts\\python.exe scripts\\ui_walk_v0201.py --out docs\\audit-v0.20.1\\_shots \\
      --mode complex --theme dark --size 1440x900
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")

from PySide6.QtWidgets import QApplication  # noqa: E402

from local_ai_hub.config import AppPaths  # noqa: E402
from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402
from local_ai_hub.lifecycle.services.settings_service import SettingsService  # noqa: E402
from local_ai_hub.service import HubService  # noqa: E402

SIMPLE_PAGES = ["dashboard", "workbench", "drama", "works", "model_plaza", "community", "settings"]
COMPLEX_PAGES = [
    "dashboard",
    "community",
    "workbench",
    "drama",
    "works",
    "settings",
    "catalog",
    "model_plaza",
    "models",
    "sync",
    "tiers",
    "performance",
    "deploy",
    "scan",
    "diagnostics",
    "runtime_settings",
    "mcp",
    "skills",
    "coding_tools",
    "assistant",
    "access_overview",
    "external_mcp",
]


def pump(app: QApplication, seconds: float = 0.6) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--mode", choices=["simple", "complex"], default="complex")
    parser.add_argument("--theme", choices=["dark", "light", "both"], default="both")
    parser.add_argument("--size", default="1440x900")
    parser.add_argument("--pages", default="")
    parser.add_argument("--data-source", default="")
    parser.add_argument("--prefix", default="")
    parser.add_argument("--settle", type=float, default=1.5)
    parser.add_argument("--drama-settle", type=float, default=0.0)
    parser.add_argument("--strip-drama", action="store_true")
    args = parser.parse_args()

    width, height = (int(v) for v in args.size.lower().split("x"))
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    src_data = Path(args.data_source) if args.data_source else Path(os.environ["LOCALAPPDATA"]) / "LocalAIHub" / "data"
    tmp = Path(tempfile.mkdtemp(prefix="lah_ui_walk_"))
    data_dir = tmp / "data"
    if src_data.exists():
        shutil.copytree(src_data, data_dir, ignore=shutil.ignore_patterns("*.db-wal", "*.db-shm", "updates"))
    else:
        data_dir.mkdir(parents=True, exist_ok=True)
    if args.strip_drama:
        for drama_dir in (data_dir / "drama", data_dir / "lifecycle" / "drama"):
            shutil.rmtree(drama_dir, ignore_errors=True)
    paths = AppPaths.resolve(data_dir=data_dir)
    settings = SettingsService(paths.data_dir / "lifecycle" / "settings.json")
    settings.set_mode(args.mode)

    existing = QApplication.instance()
    app = existing if isinstance(existing, QApplication) else QApplication(sys.argv[:1])
    svc = HubService(paths=paths)
    win = MainWindow(svc)
    win.set_theme("dark", persist=False)
    win.resize(width, height)
    win.show()
    pump(app, 0.5)

    pages = [p.strip() for p in args.pages.split(",") if p.strip()]
    if not pages:
        pages = SIMPLE_PAGES if args.mode == "simple" else COMPLEX_PAGES
    themes = ["dark", "light"] if args.theme == "both" else [args.theme]
    for theme in themes:
        win.set_theme(theme, persist=False)
        pump(app, 0.2)
        for page in pages:
            win.navigate(page)
            pump(app, args.settle + (args.drama_settle if page == "drama" else 0.0))
            # Trailing settle for any queued async page load.
            pump(app, 0.5)
            name = f"{args.prefix or args.mode}_{page}_{args.size}_{theme}.png"
            target = out_dir / name
            win.grab().save(str(target))
            print("SHOT", target)
    win.close()
    pump(app, 0.2)
    shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
