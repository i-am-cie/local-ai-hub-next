"""Lightweight, opt-out Windows anti-debug detection for frozen release builds.

This module deliberately only observes standard Win32 debugger flags.  It never
tampers with other processes, security software, or the operating system; a
positive signal is handled gently (log / one-time notice / short delay) and can
be disabled with ``LAH_DISABLE_ANTIDEBUG=1`` for troubleshooting.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

logger = logging.getLogger("local_ai_hub.security.antidebug")

_TRUTHY = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class AntiDebugReport:
    enabled: bool
    debugger_detected: bool
    signals: list[str]
    message: str
    skipped_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in _TRUTHY


def anti_debug_disabled(env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    return _truthy(source.get("LAH_DISABLE_ANTIDEBUG"))


def _probe_is_debugger_present() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.kernel32.IsDebuggerPresent())
    except Exception:  # noqa: BLE001 - probe must never break startup
        return False


def _probe_remote_debugger_present() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        present = ctypes.c_int(0)
        ok = kernel32.CheckRemoteDebuggerPresent(kernel32.GetCurrentProcess(), ctypes.byref(present))
        return bool(ok and present.value)
    except Exception:  # noqa: BLE001 - probe must never break startup
        return False


def check_anti_debug(
    *,
    frozen: bool | None = None,
    env: Mapping[str, str] | None = None,
    probes: Sequence[tuple[str, Callable[[], bool]]] | None = None,
) -> AntiDebugReport:
    """Run lightweight debugger probes only when frozen (or explicitly forced)."""

    source = os.environ if env is None else env
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    if anti_debug_disabled(source):
        return AntiDebugReport(
            enabled=False,
            debugger_detected=False,
            signals=[],
            message="反调试检测已通过 LAH_DISABLE_ANTIDEBUG 关闭",
            skipped_reason="disabled_by_env",
        )
    forced = _truthy(source.get("LAH_ANTIDEBUG_FORCE"))
    if not is_frozen and not forced:
        return AntiDebugReport(
            enabled=False,
            debugger_detected=False,
            signals=[],
            message="源码/测试运行模式不启用反调试检测（仅 frozen release 生效）",
            skipped_reason="not_frozen",
        )
    active_probes = (
        list(probes)
        if probes is not None
        else [
            ("IsDebuggerPresent", _probe_is_debugger_present),
            ("CheckRemoteDebuggerPresent", _probe_remote_debugger_present),
        ]
    )
    signals: list[str] = []
    for name, probe in active_probes:
        try:
            if probe():
                signals.append(name)
        except Exception:  # noqa: BLE001 - each probe is best-effort
            logger.debug("anti-debug probe %s failed", name, exc_info=True)
    if signals:
        logger.warning("检测到调试器环境信号：%s（已记录并温和处理，可设置 LAH_DISABLE_ANTIDEBUG=1 关闭检测）", signals)
        return AntiDebugReport(
            enabled=True,
            debugger_detected=True,
            signals=signals,
            message=(
                "检测到调试器环境：已记录并进入温和受限模式；正常使用不受影响，可用 LAH_DISABLE_ANTIDEBUG=1 关闭检测"
            ),
        )
    return AntiDebugReport(
        enabled=True,
        debugger_detected=False,
        signals=[],
        message="反调试检测已启用，未发现调试器信号",
    )


def anti_debug_delay_seconds(report: AntiDebugReport) -> float:
    """Small delay applied only when a debugger signal is present."""

    return 0.25 if report.debugger_detected else 0.0


__all__ = [
    "AntiDebugReport",
    "anti_debug_delay_seconds",
    "anti_debug_disabled",
    "check_anti_debug",
]
