"""External URL safety checks before handing a link to the OS browser.

Only ``http`` / ``https`` absolute URLs with a non-empty host may be opened
externally.  ``javascript:`` / ``data:`` / ``mailto:`` / ``file:`` schemes,
relative paths, embedded credentials, control characters and whitespace are all
rejected.  Local files opened via ``QUrl.fromLocalFile`` live outside this
guard (see :func:`open_local_path`).
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices

_ALLOWED_SCHEMES = frozenset({"http", "https"})
# Control characters, any whitespace and backslashes are never safe in a URL.
_UNSAFE_CHAR_RE = re.compile(r"[\x00-\x1f\x7f\s\\]")


def safe_external_url(raw: object) -> str:
    """Return a normalized ``http``/``https`` URL, or ``""`` when unsafe."""

    if raw is None:
        return ""
    text = str(raw)
    if not text or _UNSAFE_CHAR_RE.search(text):
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        return ""
    host = (parts.hostname or "").lower()
    if not host:
        return ""
    if parts.username or parts.password:
        return ""
    normalized = urlunsplit((scheme, parts.netloc, parts.path, parts.query, parts.fragment))
    return normalized or ""


def open_external_url(raw: object) -> bool:
    """Open a validated external URL in the default browser; return ``False`` if unsafe."""

    url = safe_external_url(raw)
    if not url:
        return False
    return bool(QDesktopServices.openUrl(QUrl(url)))


def open_local_path(path: object) -> bool:
    """Open a local file system path with ``QUrl.fromLocalFile`` (bypasses the URL guard)."""

    return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))))
