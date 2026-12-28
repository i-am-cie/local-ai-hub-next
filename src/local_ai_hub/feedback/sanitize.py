"""Text / environment / log sanitization for the feedback center (v0.22.0).

User feedback and log excerpts are shared with maintainers (or a self-hosted
feedback service), so secrets and machine-identifying details must be removed
*before* anything leaves the process:

* API keys / tokens / passwords / ``Authorization`` headers / query secrets;
* e-mail addresses and mainland China mobile numbers;
* usernames inside ``X:\\Users\\<name>`` / ``/home/<name>`` / ``/Users/<name>``;
* absolute paths – Windows drive-rooted (``C:\\`` or ``C:/``, quoted or not),
  UNC (``\\\\server\\share\\...``) and POSIX home dirs (``/home/<name>/...``,
  ``/Users/<name>/...``) – collapsed to the basename only:
  ``<本地路径>\\<basename>`` / ``<网络路径>\\<basename>``. Intermediate
  directories (including the user name) never survive. A path that stops at
  the user name itself (``C:\\Users\\<name>``) becomes ``<本地路径>\\<用户>``.
  Only home-rooted POSIX paths are masked; URL paths and ordinary
  ``a/b`` text are left untouched.

The functions are pure and deterministic so they can be reused by the desktop
client, the standalone server and the CLI.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

__all__ = ["collect_log_tail", "sanitize_environment", "sanitize_text"]

ENV_WHITELIST: tuple[str, ...] = (
    "app_version",
    "os",
    "os_version",
    "arch",
    "gpu",
    "vram_gb",
    "ram_gb",
    "cpu",
    "python",
    "mode",
    "locale",
)

_GITHUB_TOKEN_RE = re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_-]{20,}|github_pat_[A-Za-z0-9_-]{20,}")
_GITLAB_TOKEN_RE = re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}")
_SLACK_TOKEN_RE = re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
# Generic uppercase ENV-style ``NAME=value`` / ``NAME: value`` where the name
# ends with a secret-bearing suffix. The key name survives, only the value is
# replaced. Case-insensitive so lowercase prose such as ``password=hunter2``
# is still covered.
_ENV_KV_RE = re.compile(r"(?i)\b([A-Z][A-Z0-9_]{2,}(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD))(\s*[:=]\s*)([^\s\"'&,;}]+)")
_IPV4_RE = re.compile(r"(?<![A-Za-z0-9.:])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?!:\d)")
_IPV6_RE = re.compile(r"(?<![A-Za-z0-9.])([0-9a-fA-F:]{2,39})(?![A-Za-z0-9.])")


def _mask_ipv4(match: re.Match[str]) -> str:
    octets = [int(match.group(i)) for i in range(1, 5)]
    if any(octet > 255 for octet in octets):
        return match.group(0)
    return f"{octets[0]}.*.*.*"


def _mask_ipv6(match: re.Match[str]) -> str:
    token = match.group(0)
    if token.count(":") < 2:
        return token
    # A clock time such as ``12:30:45`` consists of pure decimal groups; leave
    # it untouched. A bare colon sequence without hex letters or ``::`` is not
    # an address either.
    if all(part.isdigit() for part in token.split(":")):
        return token
    if "::" not in token and not any(c.lower() in "abcdef" for c in token):
        return token
    return "<IPv6>"


_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), "sk-***"),
    (re.compile(r"\bsb_secret_[A-Za-z0-9_-]+"), "sb_secret_***"),
    (re.compile(r"\bsb_publishable_[A-Za-z0-9_-]+"), "sb_publishable_***"),
    (_GITHUB_TOKEN_RE, "gh-***"),
    (_GITLAB_TOKEN_RE, "glpat-***"),
    (_SLACK_TOKEN_RE, "xox-***"),
    (_JWT_RE, "eyJ***"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-+/=]{8,}"), r"\1 ***"),
    (
        re.compile(
            r"(?i)\b(authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|password|passwd|pwd"
            r"|appkey|app_key|client_secret)\b(\s*[:=]\s*|[\"']\s*[:=]\s*[\"'])([^\s\"'&,;}]+)"
        ),
        r"\1\2***",
    ),
    (_ENV_KV_RE, r"\1\2***"),
    (
        re.compile(r"(?i)([?&](?:token|access_token|api_key|key|auth|secret|appkey|code)=)[^&\s\"'#]+"),
        r"\1***",
    ),
    (re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})"), r"u***@\1"),
    (re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)"), r"\1****\2"),
)

_USER_PLACEHOLDER = "<用户>"
_LOCAL_PREFIX = "<本地路径>"
_NETWORK_PREFIX = "<网络路径>"
_TRAILING_PUNCT = ".。，,;；:：!！?？）)】]》>」”’"

_PATH_TOKEN = r"[^\s\"'<>|,;)\]]+"

# Quoted spans may contain spaces (``"C:\\Program Files\\App\\x.log"``,
# ``“位于C:\\Users\\alice\\My Documents\\私密 项目\\x.docx”``), so they are
# collapsed first while the quote boundaries are still known. Only the part
# from the first path start to the closing quote is treated as the path.
_QUOTED_SPAN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r'"(?P<body>[^"\n]+)"'),
    re.compile(r"'(?P<body>[^'\n]+)'"),
    re.compile(r"“(?P<body>[^”\n]+)”"),
    re.compile(r"‘(?P<body>[^’\n]+)’"),
)
_QUOTED_PATH_START_RE = re.compile(r"(?<![A-Za-z0-9+._-])(?:[A-Za-z]:[\\/]|\\\\|/(?:home|Users)/)")


def _mask_quoted_span(match: re.Match[str]) -> str:
    span = match.group(0)
    body = match.group("body")
    found = _QUOTED_PATH_START_RE.search(body)
    if found is None:
        return span
    head = body[: found.start()]
    return f"{span[0]}{head}{_mask_path(body[found.start() :])}{span[-1]}"


# Unquoted paths stop at whitespace / quotes / brackets / punctuation.
# ``(?<![A-Za-z0-9+._-])`` keeps URL schemes such as ``https://`` from being
# mistaken for a one-letter drive. Only ASCII is excluded so a path glued to
# Chinese text (``位于C:\\...``) is still masked.
_UNQUOTED_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<!\\)\\\\" + _PATH_TOKEN),
    re.compile(r"(?<![A-Za-z0-9+._-])[A-Za-z]:[\\/]" + _PATH_TOKEN),
    re.compile(r"(?<![A-Za-z0-9._/-])/(?:home|Users)/" + _PATH_TOKEN),
)

_DRIVE_PART_RE = re.compile(r"[A-Za-z]:")


def _mask_path(raw: str) -> str:
    """Collapse any absolute path to ``<prefix>\\<basename>``.

    Only the final segment survives; a path that stops at the user directory
    itself (``C:\\Users\\alice``, ``/home/alice``) yields ``<用户>`` instead of
    leaking the account name as the basename.
    """

    stripped = raw.rstrip()
    core = stripped.rstrip(_TRAILING_PUNCT)
    trailing = stripped[len(core) :]
    tail = core.rstrip("\\/")
    parts = [part for part in re.split(r"[\\/]", tail) if part]
    prefix = _NETWORK_PREFIX if raw.startswith("\\\\") else _LOCAL_PREFIX
    if not parts:
        return f"{prefix}{trailing}"
    posix_home = len(parts) == 2 and parts[0] in {"home", "Users"}
    windows_home = len(parts) == 3 and bool(_DRIVE_PART_RE.fullmatch(parts[0])) and parts[1].lower() == "users"
    basename = _USER_PLACEHOLDER if posix_home or windows_home else parts[-1]
    return f"{prefix}\\{basename}{trailing}"


def sanitize_text(text: object, *, extra_secrets: Iterable[str] = (), max_len: int | None = None) -> str:
    """Return a copy of ``text`` with secrets, PII and local paths masked."""

    if text is None:
        return ""
    value = str(text).replace("\r\n", "\n").replace("\r", "\n")
    for secret in extra_secrets:
        token = str(secret or "").strip()
        if len(token) >= 4:
            value = value.replace(token, "***")
    for pattern, replacement in _SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    value = _IPV4_RE.sub(_mask_ipv4, value)
    value = _IPV6_RE.sub(_mask_ipv6, value)
    for pattern in _QUOTED_SPAN_PATTERNS:
        value = pattern.sub(_mask_quoted_span, value)
    for pattern in _UNQUOTED_PATH_PATTERNS:
        value = pattern.sub(lambda m: _mask_path(m.group(0)), value)
    if max_len is not None and max_len > 0 and len(value) > max_len:
        value = value[: max(0, max_len - 1)].rstrip() + "…"
    return value


def sanitize_environment(env: dict[str, Any] | None) -> dict[str, Any]:
    """Keep only whitelisted, non-identifying hardware / runtime summary keys."""

    if not isinstance(env, dict):
        return {}
    cleaned: dict[str, Any] = {}
    for key in ENV_WHITELIST:
        if key not in env:
            continue
        value = env[key]
        if value is None:
            continue
        if isinstance(value, (bool, int, float)):
            cleaned[key] = value
        else:
            text = sanitize_text(value, max_len=160).strip()
            if text:
                cleaned[key] = text
    return cleaned


def collect_log_tail(
    log_dir: str | Path,
    *,
    max_lines: int = 60,
    max_bytes: int = 48_000,
    extra_secrets: Iterable[str] = (),
) -> str:
    """Read, tail and sanitize ``app.log`` inside ``log_dir``.

    Missing or unreadable logs yield an empty string – collecting logs must
    never fail a feedback submission.
    """

    path = Path(log_dir) / "app.log"
    try:
        if not path.is_file():
            return ""
        size = path.stat().st_size
        with open(path, "rb") as handle:
            if size > max_bytes:
                handle.seek(size - max_bytes)
            raw = handle.read()
    except OSError:
        return ""
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()[-max(0, max_lines) :]
    joined = "\n".join(lines)
    return sanitize_text(joined, extra_secrets=extra_secrets, max_len=40_000)
