"""Real MiniMax H3 NVFP4 video execution through tela 0.6.1 (fail-closed).

Recipe pinned to the 8GB RTX 5060 Laptop + 32GB RAM measurements:
- tela 0.6.1 (abi v5, CUDA cu134)
- checkpoint: minimax-h3-ref2va-nvfp4.safetensors + ``--quant dit=nvfp4``
- turbo LoRA: minimax_h3_ref2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors:1:branch
- 960x544, 107 frames, 4 steps, CFG 1.0, euler sampler
- ``--vram-budget 8gb --spark on``
- measured: 67.4 s / 83.8 s per shot, disk write 0.00 GB, tela spill 0 MB.

No Wan / LTX / scaled-PNG fallback is allowed here: when tela or the NVFP4
checkpoint is missing, availability is False and execution fails explicitly.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

TELA_MIN_VERSION = "0.6.1"
H3_NVFP4_CHECKPOINT = "minimax-h3-ref2va-nvfp4.safetensors"
H3_NVFP4_CHECKPOINT_ALIASES = (
    "minimax-h3-ref2va-nvfp4.safetensors",
    "minimax_h3_ref2va_pruned_int8_convrot_nvfp4.safetensors",
)
H3_TURBO_LORA = "minimax_h3_ref2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors:1:branch"
H3_RECIPE: dict[str, Any] = {
    "engine": "tela",
    "tela_version": TELA_MIN_VERSION,
    "checkpoint": H3_NVFP4_CHECKPOINT,
    "quant": "dit=nvfp4",
    "lora": H3_TURBO_LORA,
    "size": "960x544",
    "width": 960,
    "height": 544,
    "frames": 107,
    "fps": 24,
    "steps": 4,
    "cfg": 1.0,
    "sampler": "euler",
    "audio": "none",
    "vram_budget": "8gb",
    "spark": "on",
    "preview": "off",
    "upscaler": "off",
    "measured_seconds": [67.4, 83.8],
    "measured_disk_write_gb": 0.0,
    "measured_spill_mb": 0,
}
DEFAULT_TIMEOUT = 1800.0


class TelaUnavailableError(RuntimeError):
    """tela / NVFP4 checkpoint is missing; callers must fail closed."""


def find_tela_executable() -> Path | None:
    override = os.environ.get("LAH_TELA_BIN", "").strip()
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override))
    found = shutil.which("tela") or shutil.which("tela.exe")
    if found:
        candidates.append(Path(found))
    candidates.append(Path(r"D:\tela\engine\bin\tela.exe"))
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def find_models_dir(comfy_root: Path | str | None = None) -> Path | None:
    candidates: list[Path] = []
    env = os.environ.get("COMFYUI_MODELS", "").strip()
    if env:
        candidates.append(Path(env))
    if comfy_root:
        candidates.append(Path(comfy_root) / "models")
    candidates.extend(
        [
            Path(r"D:\ComfyUI\ComfyUI_windows_portable\ComfyUI\models"),
            Path(r"C:\ComfyUI\ComfyUI_windows_portable\ComfyUI\models"),
        ]
    )
    for path in candidates:
        try:
            if path.is_dir() and (path / "diffusion_models").is_dir():
                return path
        except OSError:
            continue
    return None


def find_h3_nvfp4_checkpoint(models_dir: Path | str | None) -> Path | None:
    """Locate the official NVFP4 checkpoint only; the legacy INT8 is never picked."""

    if models_dir is None:
        return None
    base = Path(models_dir)
    search_dirs = [base / "diffusion_models", base / "unet", base / "checkpoints"]
    # Prefer the exact official filename on every candidate directory.
    for name in H3_NVFP4_CHECKPOINT_ALIASES:
        for directory in search_dirs:
            candidate = directory / name
            try:
                if candidate.is_file() and candidate.stat().st_size > 1_000_000_000:
                    return candidate
            except OSError:
                continue
    return None


def probe_tela_recipe(comfy_root: Path | str | None = None) -> dict[str, Any]:
    """Return availability metadata for the real H3 NVFP4 tela path."""

    exe = find_tela_executable()
    models_dir = find_models_dir(comfy_root)
    checkpoint = find_h3_nvfp4_checkpoint(models_dir)
    missing: list[str] = []
    if exe is None:
        missing.append("tela 0.6.1 可执行文件（D:\\tela\\engine\\bin\\tela.exe 或 LAH_TELA_BIN）")
    if models_dir is None:
        missing.append("ComfyUI models 目录（COMFYUI_MODELS）")
    if checkpoint is None:
        missing.append(f"MiniMax H3 NVFP4 权重（{H3_NVFP4_CHECKPOINT}）")
    return {
        "available": not missing,
        "exe": str(exe) if exe else "",
        "models_dir": str(models_dir) if models_dir else "",
        "checkpoint": str(checkpoint) if checkpoint else "",
        "checkpoint_name": checkpoint.name if checkpoint else H3_NVFP4_CHECKPOINT,
        "missing": missing,
        "recipe": dict(H3_RECIPE),
    }


def build_render_command(
    *,
    tela_exe: Path | str,
    checkpoint: Path | str,
    ref_image: Path | str,
    prompt_path: Path | str,
    output_path: Path | str,
    seed: int = 20261216,
    frames: int = 107,
    size: str = "960x544",
    steps: int = 4,
    cfg: float = 1.0,
    vram_budget: str = "8gb",
    spark: str = "on",
) -> list[str]:
    """Build the measured tela 0.6.1 render argv (no shell string interpolation)."""

    checkpoint_name = Path(checkpoint).name
    if "nvfp4" not in checkpoint_name.lower():
        raise TelaUnavailableError("H3 主线只允许 NVFP4 权重；旧 INT8 权重不会用于主线渲染")
    return [
        str(tela_exe),
        "render",
        "--checkpoint",
        checkpoint_name,
        "--quant",
        "dit=nvfp4",
        "--lora",
        H3_TURBO_LORA,
        "--ref",
        str(ref_image),
        "--prompt",
        "@" + str(prompt_path),
        "--size",
        str(size),
        "--frames",
        str(int(frames)),
        "--steps",
        str(int(steps)),
        "--cfg",
        str(float(cfg)),
        "--sampler",
        "euler",
        "--seed",
        str(int(seed)),
        "--audio",
        "none",
        "--vram-budget",
        str(vram_budget),
        "--spark",
        str(spark),
        "--preview",
        "off",
        "--upscaler",
        "off",
        "-o",
        str(output_path),
    ]


def run_tela_render(
    *,
    tela_exe: Path | str,
    checkpoint: Path | str,
    models_dir: Path | str,
    ref_image: Path | str,
    prompt_text: str,
    prompt_path: Path | str,
    output_path: Path | str,
    seed: int = 20261216,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Run tela synchronously; raise on any failure (never fall back)."""

    prompt_path = Path(prompt_path)
    prompt_path.parent.mkdir(parents=True, exist_ok=True)
    prompt_path.write_text(str(prompt_text or ""), encoding="utf-8")
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        output_path.unlink()
    cmd = build_render_command(
        tela_exe=tela_exe,
        checkpoint=checkpoint,
        ref_image=ref_image,
        prompt_path=prompt_path,
        output_path=output_path,
        seed=seed,
    )
    env = dict(os.environ)
    env["COMFYUI_MODELS"] = str(models_dir)
    env.setdefault("TELA_SPILL_DIR", r"E:\tela-spill")
    cwd = str(Path(tela_exe).parent)
    try:
        from local_ai_hub.winproc import hidden_subprocess_kwargs

        kwargs = hidden_subprocess_kwargs()
    except Exception:  # noqa: BLE001
        kwargs = {}
    started = time.monotonic()
    limit = float(timeout if timeout is not None else os.environ.get("LAH_DRAMA_TELA_TIMEOUT") or DEFAULT_TIMEOUT)
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=limit,
            check=False,
            **kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        raise TelaUnavailableError(f"tela H3 渲染超时（>{int(limit)}s），已失败关闭") from exc
    except OSError as exc:
        raise TelaUnavailableError(f"无法启动 tela：{exc}") from exc
    elapsed = round(time.monotonic() - started, 1)
    stderr_tail = (proc.stderr or b"").decode("utf-8", "ignore")[-600:]
    stdout_tail = (proc.stdout or b"").decode("utf-8", "ignore")[-600:]
    size = output_path.stat().st_size if output_path.is_file() else 0
    if proc.returncode != 0 or size <= 100_000:
        raise TelaUnavailableError(
            f"tela H3 渲染失败（rc={proc.returncode}, output={size}B）：{(stderr_tail or stdout_tail).strip()[:400]}"
        )
    return {
        "ok": True,
        "seconds": elapsed,
        "size": size,
        "returncode": proc.returncode,
        "output": str(output_path),
        "recipe": dict(H3_RECIPE),
    }
