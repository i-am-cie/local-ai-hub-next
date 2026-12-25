"""Pure compatibility conclusions for dashboard, onboarding and settings pages.

This module intentionally has **no Qt, service or network dependency**: it takes
plain dicts (hardware snapshot / accelerator, optional Python probe result,
optional environment info) and returns a structured conclusion that desktop
pages or API handlers can render directly.

Conclusion shape::

    {
        "level": "supported" | "degraded",
        "label": str,
        "notes": [
            {"id": str, "title": str, "detail": str, "action": str, "severity": str},
            ...
        ],
        "python": {"available": bool, "version": str, "ok": bool, "detail": str},
    }
"""

from __future__ import annotations

import re
from typing import Any

SUPPORTED = "supported"
DEGRADED = "degraded"

#: Models need Python 3.11+ (kept in sync with the deploy toolchain / docs).
MIN_PYTHON = (3, 11)

SEVERITY_INFO = "info"
SEVERITY_WARNING = "warning"
SEVERITY_ERROR = "error"

_VERSION_RE = re.compile(r"(\d+)\.(\d+)")


def _accel(hardware: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(hardware, dict):
        return {}
    raw = hardware.get("accelerator")
    return raw if isinstance(raw, dict) else dict(hardware)


def _note(
    note_id: str,
    title: str,
    detail: str,
    action: str,
    severity: str,
) -> dict[str, str]:
    return {"id": note_id, "title": title, "detail": detail, "action": action, "severity": severity}


def _parse_version(value: Any) -> tuple[int, int] | None:
    """Parse ``(3, 11)`` / ``"3.11.9"`` into ``(major, minor)``; None when unclear."""

    if value is None:
        return None
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        try:
            return int(value[0]), int(value[1])
        except (TypeError, ValueError):
            return None
    if isinstance(value, str):
        match = _VERSION_RE.search(value)
        if match:
            return int(match.group(1)), int(match.group(2))
    return None


def _python_summary(python: dict[str, Any] | None) -> dict[str, Any]:
    """Summarize a Python probe result; tolerates missing / partial input."""

    if not isinstance(python, dict):
        return {"available": False, "version": "", "ok": False, "detail": "未提供 Python 探测结果。"}
    exe = str(python.get("exe") or "").strip()
    version = _parse_version(python.get("version"))
    version_label = f"{version[0]}.{version[1]}" if version else str(python.get("version") or "未知")

    if not exe and version is None:
        return {
            "available": False,
            "version": "",
            "ok": False,
            "detail": "未检测到可用的 Python 解释器；模型虚拟环境需要 Python 3.11 及以上版本。",
        }
    if version is not None and version < MIN_PYTHON:
        return {
            "available": True,
            "version": version_label,
            "ok": False,
            "detail": f"检测到 Python {version_label}，版本低于要求的 {MIN_PYTHON[0]}.{MIN_PYTHON[1]}。",
        }
    return {
        "available": bool(exe or version is not None),
        "version": version_label,
        "ok": version is None or version >= MIN_PYTHON,
        "detail": f"Python {version_label}" + (f"（{exe}）" if exe else ""),
    }


def _os_note(hardware: dict[str, Any]) -> dict[str, str] | None:
    os_name = str(hardware.get("os_name") or "").strip()
    if not os_name:
        return None
    if os_name.lower() == "windows":
        return None
    return _note(
        "os",
        "操作系统",
        f"当前系统为 {os_name}，本平台主要在 Windows 10 / 11 上完成验证。",
        "如需完整的一键部署链路，建议使用 Windows 10 / 11。",
        SEVERITY_INFO,
    )


def _path_note(env: dict[str, Any]) -> dict[str, str] | None:
    for key in ("data_dir", "install_dir"):
        raw = env.get(key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        text = raw.strip()
        has_space = " " in text
        non_ascii = any(ord(ch) > 127 for ch in text)
        if non_ascii or has_space:
            return _note(
                "path-chinese-space",
                "路径含中文或空格",
                "当前数据 / 安装路径包含中文字符或空格，平台已做兼容处理；个别第三方依赖在这类路径上仍可能异常。",
                "如遇安装或启动失败，可尝试改用纯英文、不含空格的目录。",
                SEVERITY_INFO,
            )
    return None


def _admin_note(env: dict[str, Any]) -> dict[str, str] | None:
    if env.get("has_admin") is False:
        return _note(
            "no-admin",
            "无管理员权限",
            "未检测到管理员权限；平台本体与模型依赖默认安装到当前用户目录，不需要提权。",
            "如个别组件要求写入系统目录，可右键以管理员身份运行对应安装程序。",
            SEVERITY_INFO,
        )
    return None


def _hardware_notes(accel: dict[str, Any]) -> list[dict[str, str]]:
    notes: list[dict[str, str]] = []
    has_cuda = bool(accel.get("has_cuda"))
    vendor = str(accel.get("vendor") or "").lower()
    broken = bool(accel.get("nvidia_driver_broken"))

    if has_cuda:
        return notes

    if broken:
        notes.append(
            _note(
                "nvidia-driver-broken",
                "NVIDIA 驱动不可用 · 降级 CPU",
                "检测到 NVIDIA 显卡，但驱动不可用或版本过低（nvidia-smi 无可用读数），CUDA 路线暂不可用。",
                "安装或更新 NVIDIA 显卡驱动后重新检测；在此之前按 CPU 模式运行，大模型与视频生成会明显变慢。",
                SEVERITY_WARNING,
            )
        )
        return notes

    if vendor == "amd":
        notes.append(
            _note(
                "amd-gpu",
                "AMD 显卡 · 暂走 CPU 链路",
                "Windows 下没有 ROCm 一键部署链路，当前规划按 CPU 模式降级运行；"
                "DirectML 等路径需另行配置，不保证可用。",
                "如需 GPU 加速，可参考 AMD ROCm / DirectML 官方文档手动配置环境。",
                SEVERITY_WARNING,
            )
        )
        return notes

    if vendor:
        notes.append(
            _note(
                "other-gpu",
                "非 CUDA 显卡 · 降级运行",
                f"检测到 {vendor} 显卡，当前部署链路仅支持 NVIDIA CUDA，规划按 CPU 模式保守处理。",
                "建议优先选择 CPU 可运行的小模型；后续版本会补充更多后端支持。",
                SEVERITY_INFO,
            )
        )
        return notes

    notes.append(
        _note(
            "cpu-only",
            "纯 CPU · 可降级运行",
            "未检测到可用的 CUDA GPU，推荐方案会偏向 CPU 可运行的小模型；大模型、视频生成与高分辨率任务会明显变慢。",
            "可先从文本小模型、轻量图像模型试用；有 NVIDIA 显卡时安装驱动后即可走 CUDA 路线。",
            SEVERITY_INFO,
        )
    )
    return notes


def summarize_compatibility(
    hardware: dict[str, Any] | None = None,
    *,
    python: dict[str, Any] | None = None,
    env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Produce the structured compatibility conclusion for the given inputs.

    Every input is optional; a missing snapshot degrades gracefully to an
    informational conclusion instead of raising.
    """

    hardware = hardware if isinstance(hardware, dict) else {}
    env = env if isinstance(env, dict) else {}
    accel = _accel(hardware)

    level = str(accel.get("compatibility") or "").strip()
    if level not in (SUPPORTED, DEGRADED):
        level = SUPPORTED if bool(accel.get("has_cuda")) else DEGRADED
    label = str(accel.get("compatibility_label") or "").strip()
    if not label:
        label = "CUDA 加速可用" if level == SUPPORTED else "可降级运行"

    notes: list[dict[str, str]] = []
    for candidate in (
        _os_note(hardware),
        _path_note(env),
        _admin_note(env),
        *_hardware_notes(accel),
    ):
        if candidate is not None:
            notes.append(candidate)

    python_summary = _python_summary(python)
    if not python_summary["ok"]:
        severity = SEVERITY_ERROR if not python_summary["available"] else SEVERITY_WARNING
        notes.append(
            _note(
                "python",
                "Python 运行时",
                python_summary["detail"],
                "在「模式与开关 → 运行时配置」中选择已安装的 python.exe，或安装 Python 3.11 及以上版本；"
                "LocalAIHub.exe 本身不能作为 Python 环境。",
                severity,
            )
        )

    return {"level": level, "label": label, "notes": notes, "python": python_summary}


def restricted_python_notes(models: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    """Summarize models whose Python runtime is restricted to specific versions.

    Tolerates a catalog without the ``deploy.python`` fields: missing metadata
    is simply skipped rather than raising.
    """

    notes: list[dict[str, str]] = []
    if not models:
        return notes
    for model in models:
        if not isinstance(model, dict):
            continue
        deploy = model.get("deploy")
        if not isinstance(deploy, dict):
            continue
        python_spec = deploy.get("python")
        if not isinstance(python_spec, dict):
            continue
        if str(python_spec.get("compat_status") or "supported") != "restricted":
            continue
        name = str(model.get("name") or model.get("id") or "未命名模型")
        note = str(python_spec.get("compat_note") or "").strip()
        versions = python_spec.get("supported_pythons")
        version_label = ""
        if isinstance(versions, list) and versions:
            version_label = "（仅 " + " / ".join(str(v) for v in versions) + "）"
        detail = f"{name} 限定 Python 版本{version_label}"
        if note:
            detail += f"：{note}"
        notes.append(
            _note(
                f"restricted-python:{name}",
                "受限 Python 模型",
                detail,
                "部署该模型时会自动挑选符合版本要求的解释器；版本不满足时请按提示切换 Python。",
                SEVERITY_INFO,
            )
        )
    return notes
