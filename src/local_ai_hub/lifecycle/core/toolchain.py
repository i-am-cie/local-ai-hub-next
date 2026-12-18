"""Local toolchain detection (CUDA, Ollama, ComfyUI, Python, Git)."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

from local_ai_hub.lifecycle.config import AppPaths

from local_ai_hub.lifecycle.core.hardware import HardwareSnapshot, _run_command


def _first_version_line(text: str) -> str | None:
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line[:120]
    return None


def find_comfyui_roots(paths: AppPaths, extra_roots: list[str] | None = None) -> list[Path]:
    """Locate ComfyUI installations by looking for ``main.py`` in common roots."""

    candidates: list[Path] = []
    env_root = os.environ.get("COMFYUI_ROOT")
    if env_root:
        candidates.append(Path(env_root))
    if extra_roots:
        candidates.extend(Path(p) for p in extra_roots if p)
    home = Path.home()
    candidates.extend(
        [
            paths.root.parent / "ComfyUI" / "ComfyUI_windows_portable",
            Path("D:/ComfyUI/ComfyUI_windows_portable"),
            Path("D:/ComfyUI"),
            Path("D:/comfyui/ComfyUI_windows_portable"),
            Path("C:/ComfyUI/ComfyUI_windows_portable"),
            Path("C:/ComfyUI"),
            home / "ComfyUI" / "ComfyUI_windows_portable",
            home / "ComfyUI",
            home / "comfy" / "ComfyUI",
        ]
    )
    found: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        try:
            resolved = candidate.expanduser().resolve()
        except OSError:
            continue
        if str(resolved).lower() in seen:
            continue
        seen.add(str(resolved).lower())
        if not resolved.is_dir():
            continue
        # A root may be either the portable wrapper or the ComfyUI folder itself.
        for probe in (resolved, resolved / "ComfyUI"):
            if (probe / "main.py").is_file() and (probe / "models").is_dir():
                if probe not in found:
                    found.append(probe)
                break
    return found


def detect_toolchain(hardware: HardwareSnapshot, paths: AppPaths, extra_roots: list[str] | None = None) -> list[dict[str, Any]]:
    """Return status entries for every tool in the recommended local AI toolchain."""

    items: list[dict[str, Any]] = []

    # ---- CUDA / driver
    if hardware.accelerator.get("has_cuda"):
        items.append(
            {
                "id": "cuda",
                "name": "NVIDIA CUDA",
                "kind": "driver",
                "status": "ready",
                "version": hardware.accelerator.get("cuda_version") or "未知",
                "path": None,
                "detail": f"驱动 {hardware.accelerator.get('driver_version') or '未知'} · CUDA {hardware.accelerator.get('cuda_version') or '未知'}",
                "install_hint": "",
                "required_by": ["text", "image", "video", "3d"],
            }
        )
    else:
        items.append(
            {
                "id": "cuda",
                "name": "NVIDIA CUDA",
                "kind": "driver",
                "status": "missing",
                "version": None,
                "path": None,
                "detail": "未检测到可用的 NVIDIA CUDA GPU，将回退到 CPU 推理",
                "install_hint": "安装 NVIDIA 显卡驱动（自带 CUDA Runtime 支持）后再使用 GPU 加速",
                "required_by": ["text", "image", "video", "3d"],
            }
        )

    # ---- Python
    try:
        from local_ai_hub.lifecycle.deploy.envpython import system_python

        python_path = system_python()
        python_status = "ready"
        python_detail = "平台可自动创建独立 venv 并安装依赖"
    except RuntimeError as exc:
        python_path = sys.executable
        python_status = "warn"
        python_detail = str(exc)
    items.append(
        {
            "id": "python",
            "name": "Python 运行时",
            "kind": "runtime",
            "status": python_status,
            "version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "path": python_path,
            "detail": python_detail,
            "install_hint": "" if python_status == "ready" else "安装 Python 3.11+ 或设置 LAH_PYTHON",
            "required_by": ["python"],
        }
    )

    # ---- Git
    git_exe = shutil.which("git")
    items.append(
        {
            "id": "git",
            "name": "Git",
            "kind": "tool",
            "status": "ready" if git_exe else "missing",
            "version": _first_version_line(_run_command([git_exe, "--version"], timeout=4)[1]) if git_exe else None,
            "path": git_exe,
            "detail": "用于拉取 Python 运行时模型仓库" if git_exe else "未找到 git 命令",
            "install_hint": "https://git-scm.com/downloads" if not git_exe else "",
            "required_by": ["python"],
        }
    )

    # ---- Ollama
    ollama_exe = shutil.which("ollama")
    if ollama_exe:
        rc, out, _ = _run_command([ollama_exe, "--version"], timeout=5)
        items.append(
            {
                "id": "ollama",
                "name": "Ollama",
                "kind": "runtime",
                "status": "ready",
                "version": _first_version_line(out) if rc == 0 else None,
                "path": ollama_exe,
                "detail": "文本模型运行时，部署时将自动启动本地服务（默认 127.0.0.1:11434）",
                "install_hint": "",
                "required_by": ["text"],
            }
        )
    else:
        items.append(
            {
                "id": "ollama",
                "name": "Ollama",
                "kind": "runtime",
                "status": "missing",
                "version": None,
                "path": None,
                "detail": "未检测到 Ollama，部署文本模型时将自动安装",
                "install_hint": "Windows: winget install -e --id Ollama.Ollama  或访问 https://ollama.com/download",
                "required_by": ["text"],
            }
        )

    # ---- ComfyUI
    roots = find_comfyui_roots(paths, extra_roots)
    if roots:
        root = roots[0]
        models_dir = root / "models"
        items.append(
            {
                "id": "comfyui",
                "name": "ComfyUI",
                "kind": "runtime",
                "status": "ready",
                "version": None,
                "path": str(root),
                "detail": f"已检测到本地 ComfyUI：{root}（模型目录：{models_dir}）",
                "install_hint": "",
                "required_by": ["image", "video"],
            }
        )
    else:
        items.append(
            {
                "id": "comfyui",
                "name": "ComfyUI",
                "kind": "runtime",
                "status": "missing",
                "version": None,
                "path": None,
                "detail": "未检测到本地 ComfyUI，部署图像/视频模型时将自动安装 Windows 便携版或源码版",
                "install_hint": "https://github.com/comfyanonymous/ComfyUI",
                "required_by": ["image", "video"],
            }
        )

    # ---- Python 模型环境
    items.append(
        {
            "id": "venv",
            "name": "模型虚拟环境",
            "kind": "runtime",
            "status": "ready",
            "version": "venv",
            "path": str(paths.envs_dir),
            "detail": "3D 等 Python 模型会各自创建独立虚拟环境，互不污染",
            "install_hint": "",
            "required_by": ["3d"],
        }
    )

    return items


def toolchain_advice(toolchain: list[dict[str, Any]]) -> list[str]:
    advice: list[str] = []
    for item in toolchain:
        if item["status"] == "missing":
            advice.append(f"缺少 {item['name']}：{item['install_hint'] or item['detail']}")
    return advice