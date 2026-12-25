"""Local toolchain detection (CUDA, Ollama, ComfyUI, Python, Git, FFmpeg)."""

from __future__ import annotations

import os
import shutil
import sys
import urllib.parse
from pathlib import Path
from typing import Any

from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.core.hardware import HardwareSnapshot, _run_command
from local_ai_hub.lifecycle.deploy.runner import (
    HF_MIRROR_ENDPOINT,
    HF_OFFICIAL_ENDPOINT,
    port_in_use,
)

_KNOWN_HF_ENDPOINTS = {HF_OFFICIAL_ENDPOINT, HF_MIRROR_ENDPOINT}


def resolve_custom_hf_endpoint(settings: Any) -> str | None:
    """Return a custom https HF mirror from settings, or ``None`` to use runner defaults.

    Known endpoints (official / hf-mirror) are left to the runner's own
    resolution so existing fallback behavior stays intact. Anything else must
    be a well-formed ``https://`` URL; malformed values are ignored and fall
    back to the official source.
    """

    raw = str(((settings or {}).get("deploy") or {}).get("hf_endpoint") or "").strip().rstrip("/")
    if not raw or raw in _KNOWN_HF_ENDPOINTS:
        return None
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return None
    if parsed.scheme == "https" and parsed.hostname:
        return raw
    return None


#: Executable basenames accepted per tool. The packaged launcher
#: ``LocalAIHub.exe`` must never be mistaken for one of these tools.
_VALID_BASENAMES: dict[str, set[str]] = {
    "git": {"git.exe", "git.cmd", "git.bat", "git"},
    "ollama": {"ollama.exe", "ollama"},
    "ffmpeg": {"ffmpeg.exe", "ffmpeg"},
}

#: Basenames of the packaged launcher; rejected when probing a tool executable.
_LAUNCHER_BASENAMES = {"localaihub.exe", "localaihub"}


def _first_version_line(text: str) -> str | None:
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line[:120]
    return None


def _is_valid_executable(path: str | None, tool: str) -> bool:
    """True when ``path`` exists and is a real tool executable (not the launcher)."""

    if not path:
        return False
    try:
        candidate = Path(path)
        if not candidate.is_file():
            return False
        basename = candidate.name.lower()
        if basename in _LAUNCHER_BASENAMES:
            return False
        return basename in _VALID_BASENAMES[tool]
    except OSError:
        return False


def _candidate_dirs(tool: str) -> list[Path]:
    """Common install locations on Windows (kept shallow: no deep package globbing)."""

    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    program_files = os.environ.get("PROGRAMFILES") or r"C:\Program Files"
    program_files_x86 = os.environ.get("PROGRAMFILES(X86)") or r"C:\Program Files (x86)"
    home = Path.home()
    if tool == "git":
        return [
            Path(program_files) / "Git" / "cmd",
            Path(program_files_x86) / "Git" / "cmd",
            Path(local) / "Programs" / "Git" / "cmd",
            home / "scoop" / "shims",
        ]
    if tool == "ollama":
        return [
            Path(local) / "Programs" / "Ollama",
            Path(program_files) / "Ollama",
            Path(program_files_x86) / "Ollama",
        ]
    if tool == "ffmpeg":
        return [
            home / "scoop" / "shims",
            Path(program_files) / "ffmpeg" / "bin",
            Path(local) / "Programs" / "ffmpeg" / "bin",
        ]
    return []


def _search_dirs(tool: str) -> str | None:
    for directory in _candidate_dirs(tool):
        for basename in _VALID_BASENAMES[tool]:
            candidate = directory / basename
            if candidate.is_file():
                return str(candidate)
    return None


def find_git() -> str | None:
    """Locate ``git`` via PATH first, then common Windows install dirs."""

    found = shutil.which("git")
    if _is_valid_executable(found, "git"):
        return found
    return _search_dirs("git")


def find_ollama() -> str | None:
    """Locate ``ollama`` via PATH first, then common Windows install dirs."""

    found = shutil.which("ollama")
    if _is_valid_executable(found, "ollama"):
        return found
    return _search_dirs("ollama")


def find_ffmpeg() -> str | None:
    """Locate ``ffmpeg`` via PATH, imageio-ffmpeg bundled binary, then common dirs."""

    found = shutil.which("ffmpeg")
    if _is_valid_executable(found, "ffmpeg"):
        return found
    # imageio-ffmpeg ships its own ffmpeg binary inside site-packages.
    try:
        import imageio_ffmpeg  # type: ignore

        bundled = Path(imageio_ffmpeg.get_ffmpeg_exe())
        if bundled.is_file() and bundled.name.lower() not in _LAUNCHER_BASENAMES:
            return str(bundled)
    except Exception:  # noqa: BLE001 - optional dep, probe is best-effort
        pass
    for base in sys.path:
        if not base:
            continue
        binaries = Path(base) / "imageio_ffmpeg" / "binaries"
        if binaries.is_dir():
            for candidate in sorted(binaries.glob("ffmpeg*.exe")):
                if candidate.is_file():
                    return str(candidate)
    return _search_dirs("ffmpeg")


def _fixed_drives() -> list[Path]:
    """Existing local fixed-drive roots on Windows (empty elsewhere)."""

    if os.name != "nt":
        return []
    raw: list[str] = []
    try:
        listdrives = getattr(os, "listdrives", None)
        if callable(listdrives):
            raw = list(listdrives())
        else:
            raw = [f"{letter}:\\" for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ"]
    except OSError:
        raw = [f"{letter}:\\" for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ"]
    drives: list[Path] = []
    for item in raw:
        try:
            path = Path(item)
            if path.is_dir():
                drives.append(path)
        except OSError:
            continue
    return drives


def _auto_comfyui_candidates() -> list[Path]:
    """Generic ComfyUI locations on fixed drives and discovered model roots.

    A portable install (``<drive>:\\ComfyUI\\ComfyUI_windows_portable\\ComfyUI``)
    is one of the shared auto-discovery layouts, so derive the app root from
    discovered model folders instead of hard-coding author-specific drives.
    """

    if os.environ.get("LAH_DISABLE_AUTO_DISCOVERY"):
        return []
    drives = _fixed_drives()
    candidates: list[Path] = []
    for drive in drives:
        candidates.extend(
            [
                drive / "ComfyUI" / "ComfyUI_windows_portable",
                drive / "ComfyUI",
                drive / "ComfyUI_windows_portable",
                drive / "AItools" / "ComfyUI" / "ComfyUI_windows_portable",
                drive / "AItools" / "ComfyUI",
            ]
        )
    try:
        from local_ai_hub.scanner import discover_model_roots

        for model_root in discover_model_roots():
            parent = model_root.parent
            if (parent / "main.py").is_file() and (parent / "models").is_dir():
                candidates.append(parent)
            if parent.name.lower() == "comfyui" and (parent.parent / "main.py").is_file():
                candidates.append(parent.parent)
    except Exception:  # noqa: BLE001 - optional discovery must never break root lookup
        pass
    return candidates


def find_comfyui_roots(paths: AppPaths, extra_roots: list[str] | None = None) -> list[Path]:
    """Locate ComfyUI installations by looking for ``main.py`` in common roots."""

    candidates: list[Path] = []
    env_root = os.environ.get("LAH_COMFYUI_DIR") or os.environ.get("COMFYUI_ROOT")
    if env_root:
        candidates.append(Path(env_root))
    if extra_roots:
        candidates.extend(Path(p) for p in extra_roots if p)
    home = Path.home()
    tools_root = Path(os.environ["LAH_TOOLS_ROOT"]) if os.environ.get("LAH_TOOLS_ROOT") else home / "AItools"
    candidates.extend(_auto_comfyui_candidates())
    candidates.extend(
        [
            paths.root.parent / "ComfyUI" / "ComfyUI_windows_portable",
            tools_root / "ComfyUI" / "ComfyUI_windows_portable",
            tools_root / "ComfyUI",
            home / "ComfyUI" / "ComfyUI_windows_portable",
            home / "ComfyUI",
            home / "comfy" / "ComfyUI",
            Path.cwd() / "ComfyUI",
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


def detect_toolchain(
    hardware: HardwareSnapshot, paths: AppPaths, extra_roots: list[str] | None = None
) -> list[dict[str, Any]]:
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
    min_python = (3, 11)
    python_ok = sys.version_info >= min_python
    try:
        from local_ai_hub.lifecycle.deploy.envpython import system_python

        python_path = system_python()
        python_status = "ready" if python_ok else "warn"
        python_detail = "平台可自动创建独立 venv 并安装依赖"
    except RuntimeError as exc:
        python_path = sys.executable
        python_status = "warn"
        python_detail = str(exc)
    if not python_ok:
        version_label = f"{sys.version_info.major}.{sys.version_info.minor}"
        python_detail = f"当前 Python {version_label} 低于最低要求 3.11；{python_detail}"
    python_hint = "安装 Python 3.11+，或设置环境变量 LAH_PYTHON 指向可用解释器"
    items.append(
        {
            "id": "python",
            "name": "Python 运行时",
            "kind": "runtime",
            "status": python_status,
            "version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "path": python_path,
            "detail": python_detail,
            "install_hint": "" if python_status == "ready" else python_hint,
            "required_by": ["python"],
        }
    )

    # ---- Git
    git_exe = find_git()
    git_hint = (
        "未安装 Git：可在 PowerShell 执行 winget install -e --id Git.Git；"
        "或访问官网 https://git-scm.com/downloads 下载（家庭版 / 无管理员权限可安装到当前用户目录）。"
    )
    git_detail = "用于拉取需要源码运行的模型仓库" if git_exe else "未找到 git 命令（PATH 与常见安装目录均未探测到）"
    items.append(
        {
            "id": "git",
            "name": "Git",
            "kind": "tool",
            "status": "ready" if git_exe else "missing",
            "version": _first_version_line(_run_command([git_exe, "--version"], timeout=4)[1]) if git_exe else None,
            "path": git_exe,
            "detail": git_detail,
            "install_hint": "" if git_exe else git_hint,
            "required_by": ["python"],
        }
    )

    # ---- Ollama (distinguish: not installed vs installed but service down)
    ollama_exe = find_ollama()
    ollama_default_port = 11434
    if ollama_exe:
        service_up = port_in_use(ollama_default_port)
        rc, out, _ = _run_command([ollama_exe, "--version"], timeout=5)
        if service_up:
            ollama_status = "ready"
            ollama_detail = "文本模型运行时，本地服务运行中（127.0.0.1:11434）"
        else:
            ollama_status = "warn"
            ollama_detail = (
                "已安装 Ollama，但本地服务未启动；部署文本模型时将自动运行 ollama serve（默认 127.0.0.1:11434）"
            )
        items.append(
            {
                "id": "ollama",
                "name": "Ollama",
                "kind": "runtime",
                "status": ollama_status,
                "version": _first_version_line(out) if rc == 0 else None,
                "path": ollama_exe,
                "detail": ollama_detail,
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
                "detail": "未检测到 Ollama，部署文本模型时将尝试自动安装",
                "install_hint": (
                    "未安装 Ollama：可执行 winget install -e --id Ollama.Ollama；"
                    "或访问 https://ollama.com/download 下载 Windows 安装包。"
                ),
                "required_by": ["text"],
            }
        )

    # ---- ComfyUI
    roots = find_comfyui_roots(paths, extra_roots)
    comfy_default_port = 8188
    if roots:
        root = roots[0]
        models_dir = root / "models"
        service_up = port_in_use(comfy_default_port)
        detail = f"已检测到本地 ComfyUI：{root}（模型目录：{models_dir}）"
        detail += " · 端口 8188 有程序监听" if service_up else " · 服务未启动，部署时将自动拉起"
        items.append(
            {
                "id": "comfyui",
                "name": "ComfyUI",
                "kind": "runtime",
                "status": "ready",
                "version": None,
                "path": str(root),
                "detail": detail,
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
                "install_hint": "https://github.com/comfyanonymous/ComfyUI（也可在设置里指定已有 ComfyUI 目录）",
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
