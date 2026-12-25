"""Process-local security state shared by startup checks and update flows."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_state: dict[str, Any] = {
    "integrity_status": "unknown",
    "integrity_reason": "",
    "tampered": False,
    "debugger_detected": False,
    "license_required": False,
    "license_valid": True,
}


def set_security_state(**values: Any) -> dict[str, Any]:
    _state.update(values)
    return dict(_state)


def security_state() -> dict[str, Any]:
    return dict(_state)


def integrity_compromised() -> bool:
    return bool(_state.get("tampered"))


def debugger_detected() -> bool:
    return bool(_state.get("debugger_detected"))


def reset_security_state() -> None:
    _state.update(
        {
            "integrity_status": "unknown",
            "integrity_reason": "",
            "tampered": False,
            "debugger_detected": False,
            "license_required": False,
            "license_valid": True,
        }
    )


def merge_security_state(report: Mapping[str, Any]) -> dict[str, Any]:
    if "integrity_status" in report:
        status = str(report.get("integrity_status") or "unknown")
        _state["integrity_status"] = status
        _state["tampered"] = status == "tampered"
        _state["integrity_reason"] = str(report.get("integrity_reason") or "")
    if "debugger_detected" in report:
        _state["debugger_detected"] = bool(report.get("debugger_detected"))
    return dict(_state)


__all__ = [
    "debugger_detected",
    "integrity_compromised",
    "merge_security_state",
    "reset_security_state",
    "security_state",
    "set_security_state",
]
