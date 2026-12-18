"""PyInstaller entry script for the native desktop application.

Keeping a thin top-level launcher lets PyInstaller execute a script while the
real application stays importable as the ``local_ai_hub.desktop_app`` module.
"""

from __future__ import annotations

import sys

from local_ai_hub.desktop_app import main

if __name__ == "__main__":
    sys.exit(main())
