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

import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from local_ai_hub.winproc import hidden_subprocess_kwargs

TELA_MIN_VERSION = "0.6.1"
H3_NVFP4_CHECKPOINT = "minimax-h3-ref2va-nvfp4.safetensors"
H3_NVFP4_CHECKPOINT_ALIASES = (
    "minimax-h3-ref2va-nvfp4.safetensors",
    "minimax_h3_ref2va_nvfp4.safetensors",
    # 兼容既有社区/旧环境文件名；仅保留精确文件名别名，不做宽泛子串匹配。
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
VIDEO_VALIDATE_TIMEOUT = 120.0
_VIDEO_CODECS = {"h264", "hevc"}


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


def _ensure_writable_dir(path: Path, *, label: str) -> Path:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".lah-write-probe-{os.getpid()}-{time.time_ns()}"
        with probe.open("wb") as fh:
            fh.write(b"")
        with contextlib.suppress(OSError):
            probe.unlink()
        return path
    except OSError as exc:
        raise TelaUnavailableError(f"{label} 不可写：{path}（{exc}）") from exc


def resolve_tela_spill_dir(output_path: Path | str) -> Path:
    """Respect ``TELA_SPILL_DIR`` and otherwise pick a writable isolated local dir."""

    explicit = os.environ.get("TELA_SPILL_DIR", "").strip()
    if explicit:
        return _ensure_writable_dir(Path(explicit).expanduser(), label="TELA_SPILL_DIR")
    candidates: list[Path] = []
    data_dir = os.environ.get("LAH_DATA_DIR", "").strip()
    if data_dir:
        candidates.append(Path(data_dir).expanduser() / "work" / "tela-spill")
    candidates.append(Path(tempfile.gettempdir()) / "local-ai-hub" / "tela-spill")
    candidates.append(Path(output_path).resolve().parent / ".tela-spill")
    last_error: Exception | None = None
    for candidate in candidates:
        try:
            return _ensure_writable_dir(candidate, label="tela spill 目录")
        except TelaUnavailableError as exc:
            last_error = exc
            continue
    raise TelaUnavailableError(f"无法找到可写的 tela spill 目录：{last_error}")


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def _find_ffmpeg_executable() -> str | None:
    try:
        from local_ai_hub.lifecycle.core.toolchain import find_ffmpeg

        found = find_ffmpeg()
        if found:
            return str(found)
    except Exception:  # noqa: BLE001 - fall back to PATH lookup
        pass
    return shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")


def _find_ffprobe_executable(ffmpeg_exe: str | None = None) -> str | None:
    for env_name in ("LAH_FFPROBE_BIN", "FFPROBE_BIN"):
        raw = os.environ.get(env_name, "").strip()
        if raw and Path(raw).is_file():
            return raw
    found = shutil.which("ffprobe") or shutil.which("ffprobe.exe")
    if found:
        return str(found)
    if ffmpeg_exe:
        base = Path(ffmpeg_exe)
        for name in ("ffprobe.exe", "ffprobe"):
            sibling = base.with_name(name)
            try:
                if sibling.is_file():
                    return str(sibling)
            except OSError:
                continue
    return None


def _validate_mp4_container(path: Path, *, min_size: int = 1024, min_mdat_payload: int = 256) -> dict[str, Any]:
    """Structural MP4 validation: reject fake, empty, truncated or damaged boxes."""

    size = path.stat().st_size
    if size < min_size:
        raise TelaUnavailableError(f"视频内容校验失败：文件过小（{size} bytes）")
    boxes: list[tuple[bytes, int, int, int]] = []
    with path.open("rb") as fh:
        offset = 0
        while offset + 8 <= size:
            fh.seek(offset)
            header = fh.read(8)
            if len(header) < 8:
                raise TelaUnavailableError("视频内容校验失败：MP4 头部不完整")
            box_size = int.from_bytes(header[:4], "big")
            box_type = header[4:8]
            header_size = 8
            if box_size == 1:
                large = fh.read(8)
                if len(large) < 8:
                    raise TelaUnavailableError("视频内容校验失败：MP4 大 box 头部不完整")
                box_size = int.from_bytes(large, "big")
                header_size = 16
            elif box_size == 0:
                box_size = size - offset
            if box_size < header_size:
                raise TelaUnavailableError("视频内容校验失败：MP4 box 长度非法")
            end = offset + box_size
            if end > size:
                raise TelaUnavailableError("视频内容校验失败：MP4 文件被截断（box 超出文件末尾）")
            boxes.append((box_type, offset, box_size, header_size))
            offset = end
            if len(boxes) > 4096:
                raise TelaUnavailableError("视频内容校验失败：MP4 box 数量异常")
        if offset != size:
            raise TelaUnavailableError("视频内容校验失败：MP4 末尾存在不完整数据")
        if not boxes or boxes[0][0] != b"ftyp":
            raise TelaUnavailableError("视频内容校验失败：缺少 MP4 ftyp 头")
        by_type = {box_type: (off, box_size, hdr) for box_type, off, box_size, hdr in boxes}
        for required in (b"ftyp", b"moov", b"mdat"):
            if required not in by_type:
                raise TelaUnavailableError(f"视频内容校验失败：缺少 MP4 {required.decode()} box")
        _moov_off, moov_size, moov_hdr = by_type[b"moov"]
        mdat_off, mdat_size, mdat_hdr = by_type[b"mdat"]
        if moov_size <= moov_hdr + 8:
            raise TelaUnavailableError("视频内容校验失败：MP4 moov box 为空")
        mdat_payload = mdat_size - mdat_hdr
        if mdat_payload <= min_mdat_payload:
            raise TelaUnavailableError("视频内容校验失败：MP4 mdat 数据为空")
        fh.seek(mdat_off + mdat_hdr)
        head = fh.read(min(4096, mdat_payload))
        tail_len = min(4096, mdat_payload)
        fh.seek(mdat_off + mdat_size - tail_len)
        tail = fh.read(tail_len)
        if not any(head) or not any(tail):
            raise TelaUnavailableError("视频内容校验失败：MP4 媒体数据为空或损坏")
    return {"size": size, "boxes": [b[0].decode("latin1") for b in boxes[:12]]}


def _parse_fps(raw: Any) -> float:
    text = str(raw or "").strip()
    if not text or text in {"0/0", "N/A"}:
        return 0.0
    try:
        if "/" in text:
            num, den = text.split("/", 1)
            den_f = float(den)
            return float(num) / den_f if den_f else 0.0
        return float(text)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0


def _expected_min_duration(frames: int, fps: float) -> float:
    if frames <= 0 or fps <= 0:
        return 0.0
    return max(0.0, ((frames - 1) / fps) * 0.9)


def _run_decode_ffmpeg(ffmpeg_exe: str, path: Path, timeout: float) -> str:
    try:
        proc = subprocess.run(
            [
                ffmpeg_exe,
                "-v",
                "error",
                "-xerror",
                "-nostdin",
                "-i",
                str(path),
                "-map",
                "0:v:0",
                "-f",
                "null",
                "-",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
            **hidden_subprocess_kwargs(),
        )
    except subprocess.TimeoutExpired as exc:
        raise TelaUnavailableError("视频内容校验失败：ffmpeg 解码校验超时") from exc
    except OSError as exc:
        raise TelaUnavailableError(f"视频内容校验失败：无法运行 ffmpeg（{exc}）") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or b"").decode("utf-8", "replace")[-400:].strip()
        raise TelaUnavailableError(f"视频内容校验失败：ffmpeg 解码不通过（rc={proc.returncode}）：{detail}")
    return "ffmpeg"


def validate_h3_video(
    path: Path | str,
    *,
    width: int | None = None,
    height: int | None = None,
    frames: int | None = None,
    fps: float | None = None,
    timeout: float = VIDEO_VALIDATE_TIMEOUT,
) -> dict[str, Any]:
    """Validate a rendered H3 MP4 by container + ffprobe (preferred) or ffmpeg fallback."""

    video_path = Path(path)
    expected_width = int(width if width is not None else H3_RECIPE["width"])
    expected_height = int(height if height is not None else H3_RECIPE["height"])
    expected_frames = int(frames if frames is not None else H3_RECIPE["frames"])
    expected_fps = float(fps if fps is not None else H3_RECIPE["fps"])
    min_duration = _expected_min_duration(expected_frames, expected_fps)

    if not video_path.is_file():
        raise TelaUnavailableError("视频内容校验失败：未生成视频文件")
    container = _validate_mp4_container(video_path)
    ffmpeg_exe = _find_ffmpeg_executable()
    ffprobe_exe = _find_ffprobe_executable(ffmpeg_exe)

    if ffprobe_exe:
        try:
            proc = subprocess.run(
                [
                    ffprobe_exe,
                    "-v",
                    "error",
                    "-count_frames",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=codec_type,codec_name,width,height,pix_fmt,nb_frames,nb_read_frames,"
                    "avg_frame_rate,r_frame_rate,duration:format=duration,size,format_name",
                    "-of",
                    "json",
                    str(video_path),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
                check=False,
                **hidden_subprocess_kwargs(),
            )
        except subprocess.TimeoutExpired as exc:
            raise TelaUnavailableError("视频内容校验失败：ffprobe 校验超时") from exc
        except OSError as exc:
            raise TelaUnavailableError(f"视频内容校验失败：无法运行 ffprobe（{exc}）") from exc
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or b"").decode("utf-8", "replace")[-400:].strip()
            raise TelaUnavailableError(f"视频内容校验失败：ffprobe 无法读取视频（rc={proc.returncode}）：{detail}")
        try:
            payload = json.loads((proc.stdout or b"").decode("utf-8", "replace"))
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise TelaUnavailableError("视频内容校验失败：ffprobe 返回非 JSON") from exc
        streams = payload.get("streams") if isinstance(payload, dict) else None
        stream = streams[0] if isinstance(streams, list) and streams and isinstance(streams[0], dict) else None
        if not stream or stream.get("codec_type") != "video":
            raise TelaUnavailableError("视频内容校验失败：未检测到视频流")
        codec = str(stream.get("codec_name") or "").lower()
        if codec not in _VIDEO_CODECS:
            raise TelaUnavailableError(f"视频内容校验失败：视频编码不支持（{codec or '未知'}）")
        try:
            got_w = int(stream.get("width") or 0)
            got_h = int(stream.get("height") or 0)
        except (TypeError, ValueError):
            got_w = got_h = 0
        if (got_w, got_h) != (expected_width, expected_height):
            raise TelaUnavailableError(
                f"视频内容校验失败：分辨率 {got_w}x{got_h} 与配方要求 {expected_width}x{expected_height} 不一致"
            )
        fmt = payload.get("format") if isinstance(payload.get("format"), dict) else {}
        duration = 0.0
        for raw_duration in (fmt.get("duration"), stream.get("duration")):
            if raw_duration is None or raw_duration == "":
                continue
            try:
                duration = float(raw_duration)
                if duration > 0:
                    break
            except (TypeError, ValueError):
                continue
        raw_frames = stream.get("nb_read_frames") or stream.get("nb_frames")
        try:
            got_frames = int(str(raw_frames).strip())
        except (TypeError, ValueError):
            got_frames = 0
        if got_frames > 0:
            if got_frames < expected_frames:
                raise TelaUnavailableError(
                    f"视频内容校验失败：仅 {got_frames} 帧，低于配方要求 {expected_frames} 帧（疑似截断）"
                )
        elif duration <= 0 or duration < min_duration:
            raise TelaUnavailableError(
                f"视频内容校验失败：时长 {duration:.3f}s 低于配方最低要求 {min_duration:.3f}s（疑似截断）"
            )
        if duration <= 0 or duration < min_duration:
            raise TelaUnavailableError(
                f"视频内容校验失败：时长 {duration:.3f}s 低于配方最低要求 {min_duration:.3f}s（疑似截断）"
            )
        decoded = False
        if ffmpeg_exe:
            _run_decode_ffmpeg(ffmpeg_exe, video_path, timeout)
            decoded = True
        return {
            "tool": "ffprobe",
            "codec": codec,
            "width": got_w,
            "height": got_h,
            "frames": got_frames,
            "duration": round(duration, 4),
            "fps": _parse_fps(stream.get("avg_frame_rate") or stream.get("r_frame_rate")),
            "decoded": decoded,
            "container": container,
        }

    if ffmpeg_exe:
        try:
            proc = subprocess.run(
                [
                    ffmpeg_exe,
                    "-hide_banner",
                    "-nostdin",
                    "-progress",
                    "pipe:1",
                    "-nostats",
                    "-i",
                    str(video_path),
                    "-map",
                    "0:v:0",
                    "-f",
                    "null",
                    "-",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
                check=False,
                **hidden_subprocess_kwargs(),
            )
        except subprocess.TimeoutExpired as exc:
            raise TelaUnavailableError("视频内容校验失败：ffmpeg 校验超时") from exc
        except OSError as exc:
            raise TelaUnavailableError(f"视频内容校验失败：无法运行 ffmpeg（{exc}）") from exc
        stdout_raw = proc.stdout or b""
        stderr_raw = proc.stderr or b""
        stdout_text = stdout_raw.decode("utf-8", "replace") if isinstance(stdout_raw, bytes) else str(stdout_raw)
        stderr_text = stderr_raw.decode("utf-8", "replace") if isinstance(stderr_raw, bytes) else str(stderr_raw)
        if proc.returncode != 0:
            raise TelaUnavailableError(
                f"视频内容校验失败：ffmpeg 解码不通过（rc={proc.returncode}）：{stderr_text[-400:].strip()}"
            )
        match = re.search(r"Video:\s*([A-Za-z0-9_]+).*?\b(\d{2,5})x(\d{2,5})\b", stderr_text)
        if not match:
            raise TelaUnavailableError("视频内容校验失败：ffmpeg 未报告视频流信息")
        codec = match.group(1).lower()
        got_w, got_h = int(match.group(2)), int(match.group(3))
        if codec not in _VIDEO_CODECS:
            raise TelaUnavailableError(f"视频内容校验失败：视频编码不支持（{codec}）")
        if (got_w, got_h) != (expected_width, expected_height):
            raise TelaUnavailableError(
                f"视频内容校验失败：分辨率 {got_w}x{got_h} 与配方要求 {expected_width}x{expected_height} 不一致"
            )
        progress: dict[str, str] = {}
        for line in stdout_text.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                progress[key.strip()] = value.strip()
        try:
            got_frames = int(progress.get("frame") or 0)
        except ValueError:
            got_frames = 0
        if got_frames < expected_frames:
            raise TelaUnavailableError(
                f"视频内容校验失败：仅解码 {got_frames} 帧，低于配方要求 {expected_frames} 帧（疑似截断）"
            )
        duration = 0.0
        for key in ("out_time_us", "out_time_ms"):
            try:
                duration = float(progress.get(key) or 0) / 1_000_000.0
                if duration > 0:
                    break
            except ValueError:
                continue
        if duration <= 0:
            duration = got_frames / expected_fps if expected_fps > 0 else 0.0
        if duration < min_duration:
            raise TelaUnavailableError(
                f"视频内容校验失败：解码时长 {duration:.3f}s 低于配方最低要求 {min_duration:.3f}s（疑似截断）"
            )
        return {
            "tool": "ffmpeg",
            "codec": codec,
            "width": got_w,
            "height": got_h,
            "frames": got_frames,
            "duration": round(duration, 4),
            "fps": expected_fps,
            "decoded": True,
            "container": container,
        }

    raise TelaUnavailableError("视频内容校验失败：未找到 ffprobe 或 ffmpeg，无法可靠校验视频内容，已保留原文件")


def validate_video_playable(
    video_path: Path | str,
    *,
    timeout: float = VIDEO_VALIDATE_TIMEOUT,
) -> dict[str, Any]:
    """Validate a generic composed video without H3 recipe constraints.

    Requires a valid MP4 container, a present video stream and a positive
    duration. Prefers ffprobe for metadata; falls back to a full ffmpeg null
    decode when ffprobe is unavailable. Missing tools fail closed. Deliberately
    does not enforce H3's 960x544 / 107-frame / 24fps recipe so short or
    different-size project clips remain valid.
    """

    path = Path(video_path)
    if not path.is_file():
        raise TelaUnavailableError("视频内容校验失败：未生成视频文件")
    if path.stat().st_size <= 0:
        raise TelaUnavailableError("视频内容校验失败：视频文件为空")
    container = _validate_mp4_container(path, min_size=32, min_mdat_payload=16)
    ffmpeg_exe = _find_ffmpeg_executable()
    ffprobe_exe = _find_ffprobe_executable(ffmpeg_exe)

    if ffprobe_exe:
        try:
            proc = subprocess.run(
                [
                    ffprobe_exe,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=codec_type,codec_name,width,height,duration:format=duration,format_name",
                    "-of",
                    "json",
                    str(path),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
                check=False,
                **hidden_subprocess_kwargs(),
            )
        except subprocess.TimeoutExpired as exc:
            raise TelaUnavailableError("视频内容校验失败：ffprobe 校验超时") from exc
        except OSError as exc:
            raise TelaUnavailableError(f"视频内容校验失败：无法运行 ffprobe（{exc}）") from exc
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or b"").decode("utf-8", "replace")[-400:].strip()
            raise TelaUnavailableError(f"视频内容校验失败：ffprobe 无法读取视频（rc={proc.returncode}）：{detail}")
        try:
            payload = json.loads((proc.stdout or b"").decode("utf-8", "replace"))
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise TelaUnavailableError("视频内容校验失败：ffprobe 返回非 JSON") from exc
        streams = payload.get("streams") if isinstance(payload, dict) else None
        stream = streams[0] if isinstance(streams, list) and streams and isinstance(streams[0], dict) else None
        if not stream or stream.get("codec_type") != "video":
            raise TelaUnavailableError("视频内容校验失败：未检测到视频流")
        codec = str(stream.get("codec_name") or "").lower()
        if not codec:
            raise TelaUnavailableError("视频内容校验失败：无法识别视频编码")
        try:
            got_w = int(stream.get("width") or 0)
            got_h = int(stream.get("height") or 0)
        except (TypeError, ValueError):
            got_w = got_h = 0
        if got_w <= 0 or got_h <= 0:
            raise TelaUnavailableError("视频内容校验失败：视频分辨率无效")
        fmt = payload.get("format") if isinstance(payload.get("format"), dict) else {}
        duration = 0.0
        for raw_duration in (fmt.get("duration"), stream.get("duration")):
            if raw_duration is None or raw_duration == "":
                continue
            try:
                duration = float(raw_duration)
                if duration > 0:
                    break
            except (TypeError, ValueError):
                continue
        if duration <= 0:
            raise TelaUnavailableError("视频内容校验失败：视频时长无效")
        decoded = False
        if ffmpeg_exe:
            _run_decode_ffmpeg(ffmpeg_exe, path, timeout)
            decoded = True
        return {
            "tool": "ffprobe",
            "codec": codec,
            "width": got_w,
            "height": got_h,
            "duration": round(duration, 4),
            "decoded": decoded,
            "container": container,
        }

    if ffmpeg_exe:
        try:
            proc = subprocess.run(
                [
                    ffmpeg_exe,
                    "-hide_banner",
                    "-nostdin",
                    "-progress",
                    "pipe:1",
                    "-nostats",
                    "-i",
                    str(path),
                    "-map",
                    "0:v:0",
                    "-f",
                    "null",
                    "-",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
                check=False,
                **hidden_subprocess_kwargs(),
            )
        except subprocess.TimeoutExpired as exc:
            raise TelaUnavailableError("视频内容校验失败：ffmpeg 解码超时") from exc
        except OSError as exc:
            raise TelaUnavailableError(f"视频内容校验失败：无法运行 ffmpeg（{exc}）") from exc
        stdout_raw = proc.stdout or b""
        stderr_raw = proc.stderr or b""
        stdout_text = stdout_raw.decode("utf-8", "replace") if isinstance(stdout_raw, bytes) else str(stdout_raw)
        stderr_text = stderr_raw.decode("utf-8", "replace") if isinstance(stderr_raw, bytes) else str(stderr_raw)
        if proc.returncode != 0:
            raise TelaUnavailableError(
                f"视频内容校验失败：ffmpeg 解码不通过（rc={proc.returncode}）：{stderr_text[-400:].strip()}"
            )
        match = re.search(r"Video:\s*([A-Za-z0-9_]+).*?\b(\d{2,5})x(\d{2,5})\b", stderr_text)
        if not match:
            raise TelaUnavailableError("视频内容校验失败：ffmpeg 未报告视频流信息")
        codec = match.group(1).lower()
        got_w, got_h = int(match.group(2)), int(match.group(3))
        if got_w <= 0 or got_h <= 0:
            raise TelaUnavailableError("视频内容校验失败：视频分辨率无效")
        progress: dict[str, str] = {}
        for line in stdout_text.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                progress[key.strip()] = value.strip()
        try:
            got_frames = int(progress.get("frame") or 0)
        except ValueError:
            got_frames = 0
        if got_frames <= 0:
            raise TelaUnavailableError("视频内容校验失败：未解码出视频帧")
        duration = 0.0
        for key in ("out_time_us", "out_time_ms"):
            try:
                duration = float(progress.get(key) or 0) / 1_000_000.0
                if duration > 0:
                    break
            except ValueError:
                continue
        if duration <= 0:
            raise TelaUnavailableError("视频内容校验失败：解码视频时长无效")
        return {
            "tool": "ffmpeg",
            "codec": codec,
            "width": got_w,
            "height": got_h,
            "frames": got_frames,
            "duration": round(duration, 4),
            "decoded": True,
            "container": container,
        }

    raise TelaUnavailableError("视频内容校验失败：未找到 ffprobe 或 ffmpeg，无法可靠校验视频内容，已保留原文件")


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
    """Run tela synchronously into an exclusive temp file, validate, then atomically replace.

    The existing target video is never deleted before the new render succeeds and
    passes MP4 container + ffprobe/ffmpeg content validation. On any failure or
    timeout, the old target file is preserved and only our own temp dir is removed.
    """

    prompt_path = Path(prompt_path)
    output_path = Path(output_path)
    _write_text_atomic(prompt_path, str(prompt_text or ""))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    spill_dir = resolve_tela_spill_dir(output_path)
    tmp_dir = Path(tempfile.mkdtemp(prefix=f".{output_path.stem}.", suffix=".tmp", dir=str(output_path.parent)))
    tmp_video = tmp_dir / output_path.name
    started = time.monotonic()
    try:
        cmd = build_render_command(
            tela_exe=tela_exe,
            checkpoint=checkpoint,
            ref_image=ref_image,
            prompt_path=prompt_path,
            output_path=tmp_video,
            seed=seed,
        )
        env = dict(os.environ)
        env["COMFYUI_MODELS"] = str(models_dir)
        env["TELA_SPILL_DIR"] = str(spill_dir)
        cwd = str(Path(tela_exe).parent)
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
                **hidden_subprocess_kwargs(),
            )
        except subprocess.TimeoutExpired as exc:
            raise TelaUnavailableError(f"tela H3 渲染超时（>{int(limit)}s），已失败关闭，原视频保持不变") from exc
        except OSError as exc:
            raise TelaUnavailableError(f"无法启动 tela：{exc}") from exc
        elapsed = round(time.monotonic() - started, 1)
        stderr_tail = (proc.stderr or b"").decode("utf-8", "ignore")[-600:]
        stdout_tail = (proc.stdout or b"").decode("utf-8", "ignore")[-600:]
        if proc.returncode != 0:
            raise TelaUnavailableError(
                f"tela H3 渲染失败（rc={proc.returncode}）：{(stderr_tail or stdout_tail).strip()[:400]}"
            )
        validation = validate_h3_video(tmp_video)
        try:
            os.replace(tmp_video, output_path)
        except OSError as exc:
            raise TelaUnavailableError(f"tela H3 渲染完成但替换目标视频失败：{exc}") from exc
        size = output_path.stat().st_size if output_path.is_file() else 0
        return {
            "ok": True,
            "seconds": elapsed,
            "size": size,
            "returncode": proc.returncode,
            "output": str(output_path),
            "recipe": dict(H3_RECIPE),
            "validation": validation,
            "spill_dir": str(spill_dir),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
