"""Windows subprocess visibility helpers.

Every background child process started by Local AI Hub must stay invisible.
Redirecting stdout/stderr is not enough on Windows: console-subsystem tools
(``nvidia-smi.exe``, ``powershell.exe``, ``ffmpeg.exe``, ``curl.exe`` and
``cmd.exe`` running the update helper) still allocate a console window unless
``CREATE_NO_WINDOW`` is passed.  ``STARTUPINFO`` with ``SW_HIDE`` is added as a
second line of defence for tools that consult the parent's show-window hint.

Keep the check dynamic (``os.name`` at call time) so tests can exercise the
Windows branch and POSIX runs simply receive no Windows-only keyword args.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any, cast

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
STARTF_USESHOWWINDOW = 0x00000001
SW_HIDE = 0


def is_windows() -> bool:
    """Return whether the current platform uses Windows process flags."""

    return os.name == "nt"


def hidden_startupinfo() -> Any:
    """Build a Windows ``STARTUPINFO`` that asks for a hidden window."""

    startupinfo = cast(Any, subprocess).STARTUPINFO()
    startupinfo.dwFlags |= cast(Any, subprocess).STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = SW_HIDE
    return startupinfo


def hidden_subprocess_kwargs(*, new_process_group: bool = False) -> dict[str, Any]:
    """Return keyword args that keep a background child process windowless.

    ``new_process_group`` additionally isolates console control events for
    detached/background jobs (for example the update helper that must outlive
    the exiting app).  We intentionally do **not** use ``DETACHED_PROCESS``:
    Windows ignores ``CREATE_NO_WINDOW`` when combined with it, and a detached
    ``cmd.exe`` can still flash a console in some shell configurations.
    """

    if not is_windows():
        return {"start_new_session": True} if new_process_group else {}
    flags = CREATE_NO_WINDOW
    if new_process_group:
        flags |= CREATE_NEW_PROCESS_GROUP
    return {"creationflags": flags, "startupinfo": hidden_startupinfo()}


__all__ = [
    "CREATE_NEW_PROCESS_GROUP",
    "CREATE_NO_WINDOW",
    "STARTF_USESHOWWINDOW",
    "SW_HIDE",
    "hidden_startupinfo",
    "hidden_subprocess_kwargs",
    "is_windows",
]
