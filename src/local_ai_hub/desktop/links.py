"""External project links opened in the user's default browser.

Links are only ever opened on an explicit user click via
``QDesktopServices.openUrl`` (the same non-blocking external-link path used by
the rest of the desktop client). The app never embeds a browser/web view, never
logs in on the user's behalf and never navigates itself to an external site.
"""

from __future__ import annotations

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices

#: Public showcase repository of Local AI Hub (the only external URL this module opens).
GITHUB_REPO_URL = "https://github.com/i-am-cie/local-ai-hub-showcase"


def open_github_repo() -> bool:
    """Open the public GitHub repository in the system browser (non-blocking)."""

    return bool(QDesktopServices.openUrl(QUrl(GITHUB_REPO_URL)))
