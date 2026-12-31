"""Unit tests for the real MiniMax H3 NVFP4 tela path (``h3_tela``) and the
reference-data helpers (``h3_reference``).

All tests are offline and isolated: subprocess boundaries, tool discovery and
filesystem probes are patched through ``monkeypatch``/``tmp_path``; no real tela,
ffmpeg/ffprobe, network call or external process is started. They cover the
successful path, cancellation/timeout, boundary and fail-closed error
behaviors reported as missed in the 0310 baseline report.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_hub.drama import h3_tela
from local_ai_hub.h3_reference import (
    H3_INT8_LEGACY_NOTE,
    H3_NVFP4_MEASURED_NOTE,
    H3_RAM16_WARNING,
    h3_display_name,
    h3_local_note,
    h3_variant,
    is_8gb_class_cuda,
    supports_8gb_h3_nvfp4,
    supports_h3_nvfp4,
)

# --------------------------------------------------------------------------- #
# Shared MP4 / probe helpers
# --------------------------------------------------------------------------- #


def _box(box_type: bytes, payload: bytes) -> bytes:
    return (len(payload) + 8).to_bytes(4, "big") + box_type + payload


def _valid_mp4(tag: bytes = b"vid") -> bytes:
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41")
    moov = _box(b"moov", b"\x00\x00\x00\x10mvhd" + b"m" * 64)
    mdat = _box(b"mdat", (tag * 1024)[:4096])
    return ftyp + moov + mdat


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    video = tmp_path / name
    video.write_bytes(data)
    return video


def _ffprobe_json(
    *,
    width: int = 960,
    height: int = 544,
    frames: int = 107,
    duration: float | str | None = 4.458333,
    codec: str = "h264",
    stream: dict[str, Any] | None = None,
    fmt: dict[str, Any] | None = None,
) -> bytes:
    stream_data: dict[str, Any] = {
        "codec_type": "video",
        "codec_name": codec,
        "width": width,
        "height": height,
        "pix_fmt": "yuv420p",
        "nb_frames": str(frames),
        "nb_read_frames": str(frames),
        "avg_frame_rate": "24/1",
        "r_frame_rate": "24/1",
        "duration": str(duration) if duration is not None else None,
    }
    if stream is not None:
        stream_data.update(stream)
    format_data: dict[str, Any] = {"duration": str(duration), "size": "4096", "format_name": "mov,mp4"}
    if fmt is not None:
        format_data.update(fmt)
    return json.dumps({"streams": [stream_data], "format": format_data}).encode("utf-8")


def _patch_media_tools(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ffprobe: str | None = "ffprobe",
    ffmpeg: str | None = "ffmpeg",
) -> None:
    monkeypatch.setattr(h3_tela, "_find_ffprobe_executable", lambda _ffmpeg=None: ffprobe)
    monkeypatch.setattr(h3_tela, "_find_ffmpeg_executable", lambda: ffmpeg)


def _fake_proc(returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> SimpleNamespace:
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


# --------------------------------------------------------------------------- #
# Executable / model discovery
# --------------------------------------------------------------------------- #


def test_find_tela_executable_prefers_env_override_when_file_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    override = tmp_path / "custom" / "tela.exe"
    override.parent.mkdir(parents=True)
    override.write_bytes(b"")
    monkeypatch.setenv("LAH_TELA_BIN", str(override))
    monkeypatch.setattr(h3_tela.shutil, "which", lambda _name: None)
    assert h3_tela.find_tela_executable() == override


def test_find_tela_executable_falls_back_to_path_which(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    found = tmp_path / "bin" / "tela.exe"
    found.parent.mkdir(parents=True)
    found.write_bytes(b"")
    monkeypatch.setenv("LAH_TELA_BIN", str(tmp_path / "missing" / "tela.exe"))
    monkeypatch.setattr(h3_tela.shutil, "which", lambda name: str(found) if name == "tela" else None)
    assert h3_tela.find_tela_executable() == found


def test_find_tela_executable_returns_none_without_any_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LAH_TELA_BIN", raising=False)
    monkeypatch.setattr(h3_tela.shutil, "which", lambda _name: None)
    monkeypatch.setattr(Path, "is_file", lambda _self: False)
    assert h3_tela.find_tela_executable() is None


def test_find_tela_executable_survives_oserror_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LAH_TELA_BIN", raising=False)
    monkeypatch.setattr(h3_tela.shutil, "which", lambda _name: None)

    def _raise(_self: Path) -> bool:
        raise OSError("denied")

    monkeypatch.setattr(Path, "is_file", _raise)
    assert h3_tela.find_tela_executable() is None


def test_find_models_dir_prefers_env_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env_dir = tmp_path / "env-models"
    (env_dir / "diffusion_models").mkdir(parents=True)
    monkeypatch.setenv("COMFYUI_MODELS", str(env_dir))
    assert h3_tela.find_models_dir(None) == env_dir


def test_find_models_dir_uses_comfy_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "comfy"
    (root / "models" / "diffusion_models").mkdir(parents=True)
    monkeypatch.delenv("COMFYUI_MODELS", raising=False)
    assert h3_tela.find_models_dir(root) == root / "models"


def test_find_models_dir_returns_none_when_dirs_invalid(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("COMFYUI_MODELS", raising=False)
    other = tmp_path / "plain"
    other.mkdir()
    monkeypatch.setattr(Path, "is_dir", lambda _self: False)
    assert h3_tela.find_models_dir(other) is None


def test_find_models_dir_survives_oserror(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COMFYUI_MODELS", raising=False)

    def _raise(_self: Path) -> bool:
        raise OSError("denied")

    monkeypatch.setattr(Path, "is_dir", _raise)
    assert h3_tela.find_models_dir(None) is None


def test_find_checkpoint_none_models_dir() -> None:
    assert h3_tela.find_h3_nvfp4_checkpoint(None) is None


def test_find_checkpoint_ignores_small_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    diffusion = tmp_path / "models" / "diffusion_models"
    diffusion.mkdir(parents=True)
    small = diffusion / h3_tela.H3_NVFP4_CHECKPOINT
    small.write_bytes(b"x")
    assert h3_tela.find_h3_nvfp4_checkpoint(tmp_path / "models") is None


def test_find_checkpoint_survives_oserror(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    diffusion = tmp_path / "models" / "diffusion_models"
    diffusion.mkdir(parents=True)
    (diffusion / h3_tela.H3_NVFP4_CHECKPOINT).write_bytes(b"x")

    def _raise(_self: Path) -> bool:
        raise OSError("denied")

    monkeypatch.setattr(Path, "is_file", _raise)
    assert h3_tela.find_h3_nvfp4_checkpoint(tmp_path / "models") is None


def test_find_checkpoint_locates_in_unet_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    unet = tmp_path / "models" / "unet"
    unet.mkdir(parents=True)
    candidate = unet / h3_tela.H3_NVFP4_CHECKPOINT
    candidate.write_bytes(b"")
    real_stat = Path.stat

    def fake_stat(self: Path, *args: Any, **kwargs: Any) -> Any:
        st = real_stat(self, *args, **kwargs)
        if self == candidate:
            return SimpleNamespace(st_mode=st.st_mode, st_size=2_000_000_000)
        return st

    monkeypatch.setattr(Path, "stat", fake_stat)
    assert h3_tela.find_h3_nvfp4_checkpoint(tmp_path / "models") == candidate


def test_probe_recipe_reports_all_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(h3_tela, "find_tela_executable", lambda: None)
    monkeypatch.setattr(h3_tela, "find_models_dir", lambda _root=None: None)
    monkeypatch.setattr(h3_tela, "find_h3_nvfp4_checkpoint", lambda _dir: None)
    report = h3_tela.probe_tela_recipe()
    assert report["available"] is False
    assert report["exe"] == "" and report["models_dir"] == "" and report["checkpoint"] == ""
    assert report["checkpoint_name"] == h3_tela.H3_NVFP4_CHECKPOINT
    assert len(report["missing"]) == 3
    assert report["recipe"]["engine"] == "tela"


def test_probe_recipe_missing_models_and_checkpoint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(h3_tela, "find_tela_executable", lambda: tmp_path / "tela.exe")
    monkeypatch.setattr(h3_tela, "find_models_dir", lambda _root=None: None)
    monkeypatch.setattr(h3_tela, "find_h3_nvfp4_checkpoint", lambda _dir: None)
    report = h3_tela.probe_tela_recipe()
    assert report["available"] is False
    assert report["exe"] == str(tmp_path / "tela.exe")
    assert len(report["missing"]) == 2


def test_probe_recipe_available_when_all_present(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    exe = tmp_path / "tela.exe"
    models = tmp_path / "models"
    checkpoint = models / "diffusion_models" / h3_tela.H3_NVFP4_CHECKPOINT
    monkeypatch.setattr(h3_tela, "find_tela_executable", lambda: exe)
    monkeypatch.setattr(h3_tela, "find_models_dir", lambda _root=None: models)
    monkeypatch.setattr(h3_tela, "find_h3_nvfp4_checkpoint", lambda _dir: checkpoint)
    report = h3_tela.probe_tela_recipe(tmp_path / "comfy-root")
    assert report["available"] is True
    assert report["missing"] == []
    assert report["checkpoint_name"] == h3_tela.H3_NVFP4_CHECKPOINT
    report["recipe"]["steps"] = 1
    assert h3_tela.H3_RECIPE["steps"] == 4


# --------------------------------------------------------------------------- #
# Render command, spill dir and atomic writes
# --------------------------------------------------------------------------- #


def test_build_render_command_uses_recipe_and_custom_values(tmp_path: Path) -> None:
    cmd = h3_tela.build_render_command(
        tela_exe=tmp_path / "tela.exe",
        checkpoint=tmp_path / "models" / "minimax-h3-ref2va-nvfp4.safetensors",
        ref_image=tmp_path / "ref.png",
        prompt_path=tmp_path / "prompt.txt",
        output_path=tmp_path / "out.mp4",
        seed=777,
        frames=120,
        size="1024x576",
        steps=6,
        cfg=1.25,
        vram_budget="12gb",
        spark="off",
    )
    assert cmd[0] == str(tmp_path / "tela.exe")
    assert cmd[1] == "render"
    joined = {cmd[i]: cmd[i + 1] for i in range(2, len(cmd) - 1, 2)}
    assert joined["--checkpoint"] == "minimax-h3-ref2va-nvfp4.safetensors"
    assert joined["--quant"] == "dit=nvfp4"
    assert joined["--lora"] == h3_tela.H3_TURBO_LORA
    assert joined["--ref"] == str(tmp_path / "ref.png")
    assert joined["--prompt"] == "@" + str(tmp_path / "prompt.txt")
    assert joined["--size"] == "1024x576"
    assert joined["--frames"] == "120"
    assert joined["--steps"] == "6"
    assert joined["--cfg"] == "1.25"
    assert joined["--seed"] == "777"
    assert joined["--vram-budget"] == "12gb"
    assert joined["--spark"] == "off"
    assert joined["-o"] == str(tmp_path / "out.mp4")
    assert joined["--sampler"] == "euler"
    assert joined["--audio"] == "none"


def test_ensure_writable_dir_fails_closed_on_oserror(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "blocked"

    def _raise(_self: Path, *args: Any, **kwargs: Any) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(Path, "mkdir", _raise)
    with pytest.raises(h3_tela.TelaUnavailableError, match="不可写"):
        h3_tela._ensure_writable_dir(target, label="test 目录")


def test_resolve_spill_dir_expands_explicit_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TELA_SPILL_DIR", str(tmp_path / "explicit"))
    resolved = h3_tela.resolve_tela_spill_dir(tmp_path / "out.mp4")
    assert resolved == tmp_path / "explicit"
    assert resolved.is_dir()


def test_resolve_spill_dir_uses_data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("TELA_SPILL_DIR", raising=False)
    monkeypatch.setenv("LAH_DATA_DIR", str(tmp_path / "data"))
    resolved = h3_tela.resolve_tela_spill_dir(tmp_path / "out.mp4")
    assert resolved == tmp_path / "data" / "work" / "tela-spill"
    assert resolved.is_dir()


def test_resolve_spill_dir_falls_back_after_first_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("TELA_SPILL_DIR", raising=False)
    monkeypatch.setenv("LAH_DATA_DIR", str(tmp_path / "data"))
    calls: list[Path] = []
    original_ensure = h3_tela._ensure_writable_dir

    def fake_ensure(path: Path, *, label: str) -> Path:
        calls.append(path)
        if "tela-spill" in path.name and str(path).startswith(str(tmp_path / "data")):
            raise h3_tela.TelaUnavailableError("blocked")
        return original_ensure(path, label=label)

    monkeypatch.setattr(h3_tela, "_ensure_writable_dir", fake_ensure)
    resolved = h3_tela.resolve_tela_spill_dir(tmp_path / "out.mp4")
    assert resolved.is_dir()
    assert calls[0] == tmp_path / "data" / "work" / "tela-spill"


def test_resolve_spill_dir_fails_closed_when_all_candidates_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TELA_SPILL_DIR", raising=False)
    monkeypatch.delenv("LAH_DATA_DIR", raising=False)

    def fake_ensure(path: Path, *, label: str) -> Path:
        raise h3_tela.TelaUnavailableError(f"blocked {path}")

    monkeypatch.setattr(h3_tela, "_ensure_writable_dir", fake_ensure)
    with pytest.raises(h3_tela.TelaUnavailableError, match="无法找到可写"):
        h3_tela.resolve_tela_spill_dir("/tmp/out.mp4")


def test_write_text_atomic_creates_parent_and_writes(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "prompt.txt"
    h3_tela._write_text_atomic(target, "蓝色纸船")
    assert target.read_text(encoding="utf-8") == "蓝色纸船"
    leftovers = [p for p in target.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_write_text_atomic_cleans_temp_on_replace_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "prompt.txt"

    def _raise_tmp(_src: Path, _dst: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(h3_tela.os, "replace", _raise_tmp)
    with pytest.raises(OSError, match="replace failed"):
        h3_tela._write_text_atomic(target, "x")
    leftovers = [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


# --------------------------------------------------------------------------- #
# Media tool discovery
# --------------------------------------------------------------------------- #


def test_find_ffmpeg_prefers_toolchain(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import local_ai_hub.lifecycle.core.toolchain as toolchain

    ffmpeg = tmp_path / "tools" / "ffmpeg.exe"
    ffmpeg.parent.mkdir(parents=True)
    monkeypatch.setattr(toolchain, "find_ffmpeg", lambda: str(ffmpeg))
    assert h3_tela._find_ffmpeg_executable() == str(ffmpeg)


def test_find_ffmpeg_falls_back_to_path_on_toolchain_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import local_ai_hub.lifecycle.core.toolchain as toolchain

    def _boom() -> str:
        raise RuntimeError("toolchain unavailable")

    monkeypatch.setattr(toolchain, "find_ffmpeg", _boom)
    monkeypatch.setattr(h3_tela.shutil, "which", lambda name: f"/bin/{name}")
    assert h3_tela._find_ffmpeg_executable() == "/bin/ffmpeg"


def test_find_ffmpeg_returns_none_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    import local_ai_hub.lifecycle.core.toolchain as toolchain

    monkeypatch.setattr(toolchain, "find_ffmpeg", lambda: None)
    monkeypatch.setattr(h3_tela.shutil, "which", lambda _name: None)
    assert h3_tela._find_ffmpeg_executable() is None


def test_find_ffprobe_uses_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    probe = tmp_path / "tools" / "ffprobe.exe"
    probe.parent.mkdir(parents=True)
    probe.write_bytes(b"")
    monkeypatch.setenv("LAH_FFPROBE_BIN", str(probe))
    monkeypatch.delenv("FFPROBE_BIN", raising=False)
    assert h3_tela._find_ffprobe_executable(None) == str(probe)


def test_find_ffprobe_uses_second_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    probe = tmp_path / "tools" / "ffprobe.exe"
    probe.parent.mkdir(parents=True)
    probe.write_bytes(b"")
    monkeypatch.setenv("LAH_FFPROBE_BIN", str(tmp_path / "missing.exe"))
    monkeypatch.setenv("FFPROBE_BIN", str(probe))
    assert h3_tela._find_ffprobe_executable(None) == str(probe)


def test_find_ffprobe_falls_back_to_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LAH_FFPROBE_BIN", raising=False)
    monkeypatch.delenv("FFPROBE_BIN", raising=False)
    monkeypatch.setattr(h3_tela.shutil, "which", lambda name: f"/bin/{name}")
    assert h3_tela._find_ffprobe_executable(None) == "/bin/ffprobe"


def test_find_ffprobe_none_without_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LAH_FFPROBE_BIN", raising=False)
    monkeypatch.delenv("FFPROBE_BIN", raising=False)
    monkeypatch.setattr(h3_tela.shutil, "which", lambda _name: None)
    assert h3_tela._find_ffprobe_executable(None) is None


def test_find_ffprobe_checks_ffmpeg_sibling(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ffmpeg = tmp_path / "bin" / "ffmpeg.exe"
    probe = tmp_path / "bin" / "ffprobe.exe"
    ffmpeg.parent.mkdir(parents=True)
    ffmpeg.write_bytes(b"")
    probe.write_bytes(b"")
    monkeypatch.delenv("LAH_FFPROBE_BIN", raising=False)
    monkeypatch.delenv("FFPROBE_BIN", raising=False)
    monkeypatch.setattr(h3_tela.shutil, "which", lambda _name: None)
    assert h3_tela._find_ffprobe_executable(str(ffmpeg)) == str(probe)


def test_find_ffprobe_sibling_missing_returns_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ffmpeg = tmp_path / "bin" / "ffmpeg.exe"
    ffmpeg.parent.mkdir(parents=True)
    ffmpeg.write_bytes(b"")
    monkeypatch.delenv("LAH_FFPROBE_BIN", raising=False)
    monkeypatch.delenv("FFPROBE_BIN", raising=False)
    monkeypatch.setattr(h3_tela.shutil, "which", lambda _name: None)
    assert h3_tela._find_ffprobe_executable(str(ffmpeg)) is None


def test_find_ffprobe_survives_sibling_oserror(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ffmpeg = tmp_path / "bin" / "ffmpeg.exe"
    ffmpeg.parent.mkdir(parents=True)
    ffmpeg.write_bytes(b"")
    monkeypatch.delenv("LAH_FFPROBE_BIN", raising=False)
    monkeypatch.delenv("FFPROBE_BIN", raising=False)
    monkeypatch.setattr(h3_tela.shutil, "which", lambda _name: None)

    def _raise(_self: Path) -> bool:
        raise OSError("denied")

    monkeypatch.setattr(Path, "is_file", _raise)
    assert h3_tela._find_ffprobe_executable(str(ffmpeg)) is None


# --------------------------------------------------------------------------- #
# MP4 container structural validation
# --------------------------------------------------------------------------- #


def test_container_rejects_too_small(tmp_path: Path) -> None:
    video = _write(tmp_path, "small.mp4", b"x" * 100)
    with pytest.raises(h3_tela.TelaUnavailableError, match="文件过小"):
        h3_tela._validate_mp4_container(video)


def test_container_rejects_truncated_large_box(tmp_path: Path) -> None:
    data = b"\x00\x00\x00\x01" + b"ftyp" + b"\x00\x00\x00\x00\x00\x00"
    video = _write(tmp_path, "large-trunc.mp4", data)
    with pytest.raises(h3_tela.TelaUnavailableError, match="大 box 头部不完整"):
        h3_tela._validate_mp4_container(video, min_size=12)


def test_container_accepts_large_size_box(tmp_path: Path) -> None:
    large = (32).to_bytes(8, "big")
    ftyp = b"\x00\x00\x00\x01" + b"ftyp" + large + b"f" * 16
    moov = _box(b"moov", b"m" * 64)
    mdat = _box(b"mdat", b"v" * 1024)
    video = _write(tmp_path, "large.mp4", ftyp + moov + mdat)
    report = h3_tela._validate_mp4_container(video)
    assert report["boxes"][0] == "ftyp"


def test_container_handles_zero_box_size(tmp_path: Path) -> None:
    ftyp = (0).to_bytes(4, "big") + b"ftyp" + b"f" * 16
    moov = _box(b"moov", b"m" * 64)
    mdat = _box(b"mdat", b"v" * 1024)
    video = _write(tmp_path, "zero-size.mp4", ftyp + moov + mdat)
    with pytest.raises(h3_tela.TelaUnavailableError, match="moov"):
        h3_tela._validate_mp4_container(video, min_size=16)


def test_container_rejects_box_shorter_than_header(tmp_path: Path) -> None:
    data = (4).to_bytes(4, "big") + b"ftyp" + b"tail"
    video = _write(tmp_path, "short-box.mp4", data)
    with pytest.raises(h3_tela.TelaUnavailableError, match="box 长度非法"):
        h3_tela._validate_mp4_container(video, min_size=12)


def test_container_rejects_box_beyond_eof(tmp_path: Path) -> None:
    data = (2000).to_bytes(4, "big") + b"ftyp" + b"f" * 16
    video = _write(tmp_path, "beyond.mp4", data)
    with pytest.raises(h3_tela.TelaUnavailableError, match="截断"):
        h3_tela._validate_mp4_container(video, min_size=16)


def test_container_rejects_too_many_boxes(tmp_path: Path) -> None:
    data = b"".join((8).to_bytes(4, "big") + b"free" for _ in range(4097))
    video = _write(tmp_path, "many.mp4", data)
    with pytest.raises(h3_tela.TelaUnavailableError, match="box 数量异常"):
        h3_tela._validate_mp4_container(video, min_size=16)


def test_container_rejects_trailing_garbage(tmp_path: Path) -> None:
    video = _write(tmp_path, "trailing.mp4", _valid_mp4() + b"tail")
    with pytest.raises(h3_tela.TelaUnavailableError, match="不完整数据"):
        h3_tela._validate_mp4_container(video)


def test_container_rejects_non_ftyp_first_box(tmp_path: Path) -> None:
    data = _box(b"moov", b"m" * 64) + _box(b"ftyp", b"f" * 16) + _box(b"mdat", b"v" * 1024)
    video = _write(tmp_path, "first-moov.mp4", data)
    with pytest.raises(h3_tela.TelaUnavailableError, match="ftyp"):
        h3_tela._validate_mp4_container(video)


def test_container_rejects_missing_moov(tmp_path: Path) -> None:
    video = _write(tmp_path, "no-moov.mp4", _box(b"ftyp", b"f" * 16) + _box(b"mdat", b"v" * 1024))
    with pytest.raises(h3_tela.TelaUnavailableError, match="moov"):
        h3_tela._validate_mp4_container(video)


def test_container_rejects_missing_mdat(tmp_path: Path) -> None:
    video = _write(tmp_path, "no-mdat.mp4", _box(b"ftyp", b"f" * 16) + _box(b"moov", b"m" * 64))
    with pytest.raises(h3_tela.TelaUnavailableError, match="mdat"):
        h3_tela._validate_mp4_container(video, min_size=32)


def test_container_rejects_empty_moov(tmp_path: Path) -> None:
    data = _box(b"ftyp", b"f" * 16) + _box(b"moov", b"") + _box(b"mdat", b"v" * 1024)
    video = _write(tmp_path, "empty-moov.mp4", data)
    with pytest.raises(h3_tela.TelaUnavailableError, match="moov box 为空"):
        h3_tela._validate_mp4_container(video)


def test_container_rejects_empty_mdat_payload(tmp_path: Path) -> None:
    data = _box(b"ftyp", b"f" * 16) + _box(b"moov", b"m" * 64) + _box(b"mdat", b"")
    video = _write(tmp_path, "empty-mdat.mp4", data)
    with pytest.raises(h3_tela.TelaUnavailableError, match="mdat 数据为空"):
        h3_tela._validate_mp4_container(video, min_size=32, min_mdat_payload=16)


def test_container_rejects_zeroed_media_data(tmp_path: Path) -> None:
    data = _box(b"ftyp", b"f" * 16) + _box(b"moov", b"m" * 64) + _box(b"mdat", b"\x00" * 512)
    video = _write(tmp_path, "zero-media.mp4", data)
    with pytest.raises(h3_tela.TelaUnavailableError, match="媒体数据为空或损坏"):
        h3_tela._validate_mp4_container(video, min_size=32, min_mdat_payload=16)


def test_container_success_reports_boxes(tmp_path: Path) -> None:
    video = _write(tmp_path, "ok.mp4", _valid_mp4())
    report = h3_tela._validate_mp4_container(video)
    assert report["boxes"] == ["ftyp", "moov", "mdat"]
    assert report["size"] == video.stat().st_size


# --------------------------------------------------------------------------- #
# Parse helpers
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("24/1", 24.0),
        ("30", 30.0),
        ("", 0.0),
        ("0/0", 0.0),
        ("N/A", 0.0),
        ("abc", 0.0),
        ("5/0", 0.0),
        (None, 0.0),
        ("12/3", 4.0),
        ("bad/2", 0.0),
    ],
)
def test_parse_fps(raw: Any, expected: float) -> None:
    assert h3_tela._parse_fps(raw) == expected


@pytest.mark.parametrize(
    ("frames", "fps", "expected"),
    [(107, 24, 3.9750000000000005), (0, 24, 0.0), (107, 0, 0.0), (-3, 24, 0.0)],
)
def test_expected_min_duration(frames: int, fps: float, expected: float) -> None:
    assert h3_tela._expected_min_duration(frames, fps) == expected


# --------------------------------------------------------------------------- #
# ffmpeg decode helper
# --------------------------------------------------------------------------- #


def test_run_decode_ffmpeg_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0))
    assert h3_tela._run_decode_ffmpeg("ffmpeg", video, 10.0) == "ffmpeg"


def test_run_decode_ffmpeg_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())

    def _raise(cmd: list[str], **kw: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd, 1.0)

    monkeypatch.setattr(h3_tela.subprocess, "run", _raise)
    with pytest.raises(h3_tela.TelaUnavailableError, match="解码校验超时"):
        h3_tela._run_decode_ffmpeg("ffmpeg", video, 10.0)


def test_run_decode_ffmpeg_oserror(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())

    def _raise(cmd: list[str], **kw: Any) -> Any:
        raise OSError("not found")

    monkeypatch.setattr(h3_tela.subprocess, "run", _raise)
    with pytest.raises(h3_tela.TelaUnavailableError, match="无法运行 ffmpeg"):
        h3_tela._run_decode_ffmpeg("ffmpeg", video, 10.0)


def test_run_decode_ffmpeg_bad_returncode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(1, stderr=b"decode boom"))
    with pytest.raises(h3_tela.TelaUnavailableError, match="ffmpeg 解码不通过"):
        h3_tela._run_decode_ffmpeg("ffmpeg", video, 10.0)


# --------------------------------------------------------------------------- #
# validate_h3_video — ffprobe path
# --------------------------------------------------------------------------- #


def test_validate_h3_missing_file(tmp_path: Path) -> None:
    with pytest.raises(h3_tela.TelaUnavailableError, match="未生成视频文件"):
        h3_tela.validate_h3_video(tmp_path / "absent.mp4")


def test_validate_h3_ffprobe_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)

    def _raise(cmd: list[str], **kw: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd, 1.0)

    monkeypatch.setattr(h3_tela.subprocess, "run", _raise)
    with pytest.raises(h3_tela.TelaUnavailableError, match="ffprobe 校验超时"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffprobe_oserror(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)

    def _raise(cmd: list[str], **kw: Any) -> Any:
        raise OSError("spawn denied")

    monkeypatch.setattr(h3_tela.subprocess, "run", _raise)
    with pytest.raises(h3_tela.TelaUnavailableError, match="无法运行 ffprobe"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffprobe_bad_returncode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(2, stderr=b"probe failed"))
    with pytest.raises(h3_tela.TelaUnavailableError, match="ffprobe 无法读取视频"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffprobe_non_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=b"nope"))
    with pytest.raises(h3_tela.TelaUnavailableError, match="非 JSON"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffprobe_no_streams(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=b'{"streams": []}'))
    with pytest.raises(h3_tela.TelaUnavailableError, match="未检测到视频流"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffprobe_non_video_stream(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    payload = _ffprobe_json(stream={"codec_type": "audio"})
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=payload))
    with pytest.raises(h3_tela.TelaUnavailableError, match="未检测到视频流"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffprobe_unsupported_codec(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    payload = _ffprobe_json(codec="mpeg4")
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=payload))
    with pytest.raises(h3_tela.TelaUnavailableError, match="编码不支持"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffprobe_non_numeric_dimensions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    payload = _ffprobe_json(stream={"width": "n/a", "height": "n/a"})
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=payload))
    with pytest.raises(h3_tela.TelaUnavailableError, match="分辨率"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffprobe_resolution_mismatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    payload = _ffprobe_json(width=640, height=352)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=payload))
    with pytest.raises(h3_tela.TelaUnavailableError, match="分辨率 640x352"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffprobe_picks_stream_duration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffmpeg=None)
    payload = _ffprobe_json(fmt={"duration": None}, stream={"duration": "4.25"})
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=payload))
    result = h3_tela.validate_h3_video(video)
    assert result["duration"] == 4.25
    assert result["decoded"] is False


def test_validate_h3_ffprobe_skips_zero_format_duration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffmpeg=None)
    payload = _ffprobe_json(fmt={"duration": "0"}, stream={"duration": "4.25"})
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=payload))
    result = h3_tela.validate_h3_video(video)
    assert result["duration"] == 4.25


def test_validate_h3_ffprobe_invalid_duration_falls_through(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    payload = _ffprobe_json(fmt={"duration": "abc"}, stream={"duration": None})
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=payload))
    with pytest.raises(h3_tela.TelaUnavailableError, match="时长"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffprobe_short_frames(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    payload = _ffprobe_json(frames=30)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=payload))
    with pytest.raises(h3_tela.TelaUnavailableError, match="仅 30 帧"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffprobe_missing_frames_short_duration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    payload = _ffprobe_json(stream={"nb_frames": None, "nb_read_frames": None}, duration=1.2)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=payload))
    with pytest.raises(h3_tela.TelaUnavailableError, match="时长"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffprobe_success_without_ffmpeg_decode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffmpeg=None)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=_ffprobe_json()))
    result = h3_tela.validate_h3_video(video)
    assert result["tool"] == "ffprobe"
    assert result["decoded"] is False
    assert result["container"]["boxes"] == ["ftyp", "moov", "mdat"]
    assert result["fps"] == 24.0


# --------------------------------------------------------------------------- #
# validate_h3_video — ffmpeg fallback path
# --------------------------------------------------------------------------- #


def test_validate_h3_ffmpeg_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)

    def _raise(cmd: list[str], **kw: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd, 1.0)

    monkeypatch.setattr(h3_tela.subprocess, "run", _raise)
    with pytest.raises(h3_tela.TelaUnavailableError, match="ffmpeg 校验超时"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffmpeg_oserror(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)

    def _raise(cmd: list[str], **kw: Any) -> Any:
        raise OSError("spawn denied")

    monkeypatch.setattr(h3_tela.subprocess, "run", _raise)
    with pytest.raises(h3_tela.TelaUnavailableError, match="无法运行 ffmpeg"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffmpeg_bad_returncode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(1, stderr=b"boom"))
    with pytest.raises(h3_tela.TelaUnavailableError, match="ffmpeg 解码不通过"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffmpeg_no_stream_info(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stderr=b"nothing here"))
    with pytest.raises(h3_tela.TelaUnavailableError, match="未报告视频流信息"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffmpeg_unsupported_codec(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(
        h3_tela.subprocess,
        "run",
        lambda cmd, **kw: _fake_proc(0, stdout=b"frame=107\n", stderr=b"Stream #0:0: Video: mpeg4, 960x544\n"),
    )
    with pytest.raises(h3_tela.TelaUnavailableError, match="编码不支持"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffmpeg_resolution_mismatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(
        h3_tela.subprocess,
        "run",
        lambda cmd, **kw: _fake_proc(0, stdout=b"frame=107\n", stderr=b"Stream #0:0: Video: h264, 640x352\n"),
    )
    with pytest.raises(h3_tela.TelaUnavailableError, match="分辨率 640x352"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffmpeg_skips_progress_lines_without_equals(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(
        h3_tela.subprocess,
        "run",
        lambda cmd, **kw: _fake_proc(
            0,
            stdout=b"progress\nframe=107\nout_time_us=4458000\n",
            stderr=b"Stream #0:0: Video: h264, 960x544\n",
        ),
    )
    result = h3_tela.validate_h3_video(video)
    assert result["frames"] == 107


def test_validate_h3_ffmpeg_frame_parse_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(
        h3_tela.subprocess,
        "run",
        lambda cmd, **kw: _fake_proc(0, stdout=b"frame=abc\n", stderr=b"Stream #0:0: Video: h264, 960x544\n"),
    )
    with pytest.raises(h3_tela.TelaUnavailableError, match="仅解码 0 帧"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_ffmpeg_duration_falls_back_to_frames_over_fps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(
        h3_tela.subprocess,
        "run",
        lambda cmd, **kw: _fake_proc(
            0,
            stdout=b"frame=107\nout_time_us=0\nout_time_ms=0\n",
            stderr=b"Stream #0:0: Video: h264, 960x544\n",
        ),
    )
    result = h3_tela.validate_h3_video(video)
    assert result["duration"] == round(107 / 24, 4)


def test_validate_h3_ffmpeg_ignores_non_numeric_duration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(
        h3_tela.subprocess,
        "run",
        lambda cmd, **kw: _fake_proc(
            0,
            stdout=b"frame=107\nout_time_us=abc\nout_time_ms=abc\n",
            stderr=b"Stream #0:0: Video: h264, 960x544\n",
        ),
    )
    result = h3_tela.validate_h3_video(video)
    assert result["duration"] == round(107 / 24, 4)


def test_validate_h3_ffmpeg_short_duration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(
        h3_tela.subprocess,
        "run",
        lambda cmd, **kw: _fake_proc(
            0,
            stdout=b"frame=107\nout_time_us=1600000\n",
            stderr=b"Stream #0:0: Video: h264, 960x544\n",
        ),
    )
    with pytest.raises(h3_tela.TelaUnavailableError, match="解码时长"):
        h3_tela.validate_h3_video(video)


# --------------------------------------------------------------------------- #
# validate_video_playable — generic composed clips
# --------------------------------------------------------------------------- #


def test_playable_missing_file(tmp_path: Path) -> None:
    with pytest.raises(h3_tela.TelaUnavailableError, match="未生成视频文件"):
        h3_tela.validate_video_playable(tmp_path / "absent.mp4")


def test_playable_empty_file(tmp_path: Path) -> None:
    video = _write(tmp_path, "empty.mp4", b"")
    with pytest.raises(h3_tela.TelaUnavailableError, match="视频文件为空"):
        h3_tela.validate_video_playable(video)


def test_playable_ffprobe_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)

    def _raise(cmd: list[str], **kw: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd, 1.0)

    monkeypatch.setattr(h3_tela.subprocess, "run", _raise)
    with pytest.raises(h3_tela.TelaUnavailableError, match="ffprobe 校验超时"):
        h3_tela.validate_video_playable(video)


def test_playable_ffprobe_oserror(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)

    def _raise(cmd: list[str], **kw: Any) -> Any:
        raise OSError("spawn denied")

    monkeypatch.setattr(h3_tela.subprocess, "run", _raise)
    with pytest.raises(h3_tela.TelaUnavailableError, match="无法运行 ffprobe"):
        h3_tela.validate_video_playable(video)


def test_playable_ffprobe_bad_returncode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(2, stderr=b"probe failed"))
    with pytest.raises(h3_tela.TelaUnavailableError, match="ffprobe 无法读取视频"):
        h3_tela.validate_video_playable(video)


def test_playable_ffprobe_non_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=b"nope"))
    with pytest.raises(h3_tela.TelaUnavailableError, match="非 JSON"):
        h3_tela.validate_video_playable(video)


def test_playable_ffprobe_no_stream(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=b'{"streams": []}'))
    with pytest.raises(h3_tela.TelaUnavailableError, match="未检测到视频流"):
        h3_tela.validate_video_playable(video)


def test_playable_ffprobe_empty_codec(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    payload = _ffprobe_json(stream={"codec_name": ""})
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=payload))
    with pytest.raises(h3_tela.TelaUnavailableError, match="无法识别视频编码"):
        h3_tela.validate_video_playable(video)


def test_playable_ffprobe_non_numeric_dimensions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    payload = _ffprobe_json(stream={"width": "n/a", "height": "n/a"})
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=payload))
    with pytest.raises(h3_tela.TelaUnavailableError, match="分辨率无效"):
        h3_tela.validate_video_playable(video)


def test_playable_ffprobe_zero_dimensions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    payload = _ffprobe_json(width=0, height=0)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=payload))
    with pytest.raises(h3_tela.TelaUnavailableError, match="分辨率无效"):
        h3_tela.validate_video_playable(video)


def test_playable_ffprobe_invalid_duration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch)
    payload = _ffprobe_json(fmt={"duration": "abc"}, stream={"duration": None})
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=payload))
    with pytest.raises(h3_tela.TelaUnavailableError, match="时长无效"):
        h3_tela.validate_video_playable(video)


def test_playable_ffprobe_success_without_ffmpeg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffmpeg=None)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=_ffprobe_json()))
    result = h3_tela.validate_video_playable(video)
    assert result["tool"] == "ffprobe"
    assert result["decoded"] is False
    assert result["duration"] > 0


def test_playable_ffprobe_skips_zero_format_duration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffmpeg=None)
    payload = _ffprobe_json(fmt={"duration": "0"}, stream={"duration": "4.25"})
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stdout=payload))
    result = h3_tela.validate_video_playable(video)
    assert result["duration"] == 4.25


def test_playable_ffmpeg_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)

    def _raise(cmd: list[str], **kw: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd, 1.0)

    monkeypatch.setattr(h3_tela.subprocess, "run", _raise)
    with pytest.raises(h3_tela.TelaUnavailableError, match="ffmpeg 解码超时"):
        h3_tela.validate_video_playable(video)


def test_playable_ffmpeg_oserror(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)

    def _raise(cmd: list[str], **kw: Any) -> Any:
        raise OSError("spawn denied")

    monkeypatch.setattr(h3_tela.subprocess, "run", _raise)
    with pytest.raises(h3_tela.TelaUnavailableError, match="无法运行 ffmpeg"):
        h3_tela.validate_video_playable(video)


def test_playable_ffmpeg_bad_returncode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(1, stderr=b"boom"))
    with pytest.raises(h3_tela.TelaUnavailableError, match="ffmpeg 解码不通过"):
        h3_tela.validate_video_playable(video)


def test_playable_ffmpeg_no_stream_info(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(h3_tela.subprocess, "run", lambda cmd, **kw: _fake_proc(0, stderr=b"nothing here"))
    with pytest.raises(h3_tela.TelaUnavailableError, match="未报告视频流信息"):
        h3_tela.validate_video_playable(video)


def test_playable_ffmpeg_frame_parse_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(
        h3_tela.subprocess,
        "run",
        lambda cmd, **kw: _fake_proc(0, stdout=b"frame=abc\n", stderr=b"Stream #0:0: Video: h264, 960x544\n"),
    )
    with pytest.raises(h3_tela.TelaUnavailableError, match="未解码出视频帧"):
        h3_tela.validate_video_playable(video)


def test_playable_ffmpeg_zero_frames(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(
        h3_tela.subprocess,
        "run",
        lambda cmd, **kw: _fake_proc(0, stdout=b"frame=0\n", stderr=b"Stream #0:0: Video: h264, 960x544\n"),
    )
    with pytest.raises(h3_tela.TelaUnavailableError, match="未解码出视频帧"):
        h3_tela.validate_video_playable(video)


def test_playable_ffmpeg_invalid_duration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(
        h3_tela.subprocess,
        "run",
        lambda cmd, **kw: _fake_proc(
            0,
            stdout=b"frame=107\nout_time_us=0\nout_time_ms=0\n",
            stderr=b"Stream #0:0: Video: h264, 960x544\n",
        ),
    )
    with pytest.raises(h3_tela.TelaUnavailableError, match="解码视频时长无效"):
        h3_tela.validate_video_playable(video)


def test_playable_ffmpeg_non_numeric_duration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(
        h3_tela.subprocess,
        "run",
        lambda cmd, **kw: _fake_proc(
            0,
            stdout=b"frame=107\nout_time_us=abc\nout_time_ms=abc\n",
            stderr=b"Stream #0:0: Video: h264, 960x544\n",
        ),
    )
    with pytest.raises(h3_tela.TelaUnavailableError, match="解码视频时长无效"):
        h3_tela.validate_video_playable(video)


def test_playable_ffmpeg_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = _write(tmp_path, "v.mp4", _valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None)
    monkeypatch.setattr(
        h3_tela.subprocess,
        "run",
        lambda cmd, **kw: _fake_proc(
            0,
            stdout=b"progress\nframe=107\nout_time_us=4458000\n",
            stderr=b"Stream #0:0: Video: hevc, 960x544\n",
        ),
    )
    result = h3_tela.validate_video_playable(video)
    assert result["tool"] == "ffmpeg"
    assert result["codec"] == "hevc"
    assert result["frames"] == 107
    assert result["decoded"] is True


# --------------------------------------------------------------------------- #
# run_tela_render — orchestration failure boundaries
# --------------------------------------------------------------------------- #


def test_run_tela_render_oserror_starting_engine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    output = tmp_path / "video.mp4"
    output.write_bytes(b"old")
    monkeypatch.setenv("TELA_SPILL_DIR", str(tmp_path / "spill"))
    _patch_media_tools(monkeypatch)

    def _raise(cmd: list[str], **kw: Any) -> Any:
        raise OSError("spawn denied")

    monkeypatch.setattr(h3_tela.subprocess, "run", _raise)
    with pytest.raises(h3_tela.TelaUnavailableError, match="无法启动 tela"):
        h3_tela.run_tela_render(
            tela_exe=tmp_path / "tela.exe",
            checkpoint=tmp_path / "minimax-h3-ref2va-nvfp4.safetensors",
            models_dir=tmp_path / "models",
            ref_image=tmp_path / "ref.png",
            prompt_text="p",
            prompt_path=tmp_path / "prompt.txt",
            output_path=output,
        )
    assert output.read_bytes() == b"old"


def test_run_tela_render_replace_failure_preserves_old(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    output = tmp_path / "video.mp4"
    output.write_bytes(b"old-valid-video")
    monkeypatch.setenv("TELA_SPILL_DIR", str(tmp_path / "spill"))
    _patch_media_tools(monkeypatch)

    def fake_run(cmd: list[str], **kw: Any) -> SimpleNamespace:
        exe = Path(cmd[0]).name
        if exe == "ffprobe":
            return _fake_proc(0, stdout=_ffprobe_json())
        if exe == "ffmpeg":
            return _fake_proc(0)
        if "-o" in cmd:
            Path(cmd[cmd.index("-o") + 1]).write_bytes(_valid_mp4(b"new"))
        return _fake_proc(0)

    monkeypatch.setattr(h3_tela.subprocess, "run", fake_run)
    original_replace = h3_tela.os.replace

    def _raise_replace(src: Path, dst: Path) -> None:
        if dst == output:
            raise OSError("replace denied")
        original_replace(src, dst)

    monkeypatch.setattr(h3_tela.os, "replace", _raise_replace)
    with pytest.raises(h3_tela.TelaUnavailableError, match="替换目标视频失败"):
        h3_tela.run_tela_render(
            tela_exe=tmp_path / "tela.exe",
            checkpoint=tmp_path / "minimax-h3-ref2va-nvfp4.safetensors",
            models_dir=tmp_path / "models",
            ref_image=tmp_path / "ref.png",
            prompt_text="p",
            prompt_path=tmp_path / "prompt.txt",
            output_path=output,
        )
    assert output.read_bytes() == b"old-valid-video"


def test_run_tela_render_uses_env_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    output = tmp_path / "video.mp4"
    monkeypatch.setenv("TELA_SPILL_DIR", str(tmp_path / "spill"))
    monkeypatch.setenv("LAH_DRAMA_TELA_TIMEOUT", "90")
    _patch_media_tools(monkeypatch)
    calls: list[dict[str, Any]] = []

    def fake_run(cmd: list[str], **kw: Any) -> SimpleNamespace:
        calls.append({"cmd": list(cmd), "timeout": kw.get("timeout")})
        exe = Path(cmd[0]).name
        if exe == "ffprobe":
            return _fake_proc(0, stdout=_ffprobe_json())
        if exe == "ffmpeg":
            return _fake_proc(0)
        if "-o" in cmd:
            Path(cmd[cmd.index("-o") + 1]).write_bytes(_valid_mp4(b"new"))
        return _fake_proc(0)

    monkeypatch.setattr(h3_tela.subprocess, "run", fake_run)
    h3_tela.run_tela_render(
        tela_exe=tmp_path / "tela.exe",
        checkpoint=tmp_path / "minimax-h3-ref2va-nvfp4.safetensors",
        models_dir=tmp_path / "models",
        ref_image=tmp_path / "ref.png",
        prompt_text="",
        prompt_path=tmp_path / "prompt.txt",
        output_path=output,
    )
    tela_call = next(call for call in calls if "tela" in Path(call["cmd"][0]).name)
    assert tela_call["timeout"] == 90.0
    assert (tmp_path / "prompt.txt").read_text(encoding="utf-8") == ""


def test_run_tela_render_sets_models_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    output = tmp_path / "video.mp4"
    models = tmp_path / "models"
    monkeypatch.setenv("TELA_SPILL_DIR", str(tmp_path / "spill"))
    _patch_media_tools(monkeypatch)
    calls: list[dict[str, Any]] = []

    def fake_run(cmd: list[str], **kw: Any) -> SimpleNamespace:
        calls.append({"cmd": list(cmd), "env": kw.get("env"), "cwd": kw.get("cwd")})
        exe = Path(cmd[0]).name
        if exe == "ffprobe":
            return _fake_proc(0, stdout=_ffprobe_json())
        if exe == "ffmpeg":
            return _fake_proc(0)
        if "-o" in cmd:
            Path(cmd[cmd.index("-o") + 1]).write_bytes(_valid_mp4(b"new"))
        return _fake_proc(0)

    monkeypatch.setattr(h3_tela.subprocess, "run", fake_run)
    tela = tmp_path / "engine" / "tela.exe"
    h3_tela.run_tela_render(
        tela_exe=tela,
        checkpoint=models / "minimax-h3-ref2va-nvfp4.safetensors",
        models_dir=models,
        ref_image=tmp_path / "ref.png",
        prompt_text="p",
        prompt_path=tmp_path / "prompt.txt",
        output_path=output,
    )
    tela_call = next(call for call in calls if "tela" in Path(call["cmd"][0]).name)
    assert tela_call["env"]["COMFYUI_MODELS"] == str(models)
    assert tela_call["env"]["TELA_SPILL_DIR"] == str(tmp_path / "spill")
    assert tela_call["cwd"] == str(tela.parent)


# --------------------------------------------------------------------------- #
# h3_reference detection / recommendation helpers
# --------------------------------------------------------------------------- #


def test_h3_variant_non_dict() -> None:
    assert h3_variant("minimax h3 nvfp4") is None
    assert h3_variant(None) is None
    assert h3_variant(123) is None


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ({"name": "MiniMax H3 Ref2VA 33B NVFP4"}, "nvfp4"),
        ({"name": "minimax h3 int8 legacy"}, "int8"),
        ({"description": "minimax h3 pruned convrot"}, "int8"),
        ({"name": "Qwen Image 30B"}, None),
        ({"model_id": "minimax-h3-fp8"}, None),
        ({"name": "minimax-h3"}, None),
    ],
)
def test_h3_variant_detection(model: dict[str, Any], expected: str | None) -> None:
    assert h3_variant(model) == expected


def test_h3_local_note_returns_empty_for_unknown() -> None:
    assert h3_local_note({"name": "qwen"}) == ""
    assert h3_local_note({"name": "minimax h3 nvfp4"}, "not-a-dict") == H3_RAM16_WARNING


def test_h3_local_note_ignores_bad_hardware_numbers() -> None:
    model = {"name": "minimax h3 nvfp4"}
    note = h3_local_note(model, {"ram_total_gb": "abc", "vram_total_gb": "x"})
    assert note == H3_RAM16_WARNING


def test_h3_local_note_low_vram_warns() -> None:
    model = {"name": "minimax h3 nvfp4"}
    note = h3_local_note(model, {"ram_total_gb": 32.0, "vram_total_gb": 4.0})
    assert "显存低于 8GB" in note


def test_h3_local_note_32gb_memory_notes() -> None:
    nvfp4 = {"name": "minimax h3 nvfp4"}
    int8 = {"name": "minimax h3 int8"}
    hw = {"ram_total_gb": 32.0, "vram_total_gb": 8.0}
    assert h3_local_note(nvfp4, hw) == H3_NVFP4_MEASURED_NOTE
    assert H3_INT8_LEGACY_NOTE in h3_local_note(int8, hw)


def test_h3_local_note_small_memory_notes() -> None:
    nvfp4 = {"name": "minimax h3 nvfp4"}
    int8 = {"name": "minimax h3 int8"}
    hw = {"ram_total_gb": 16.0, "vram_total_gb": 8.0}
    assert h3_local_note(nvfp4, hw) == H3_RAM16_WARNING
    assert H3_INT8_LEGACY_NOTE in h3_local_note(int8, hw)


def test_h3_local_note_unknown_memory_notes() -> None:
    nvfp4 = {"name": "minimax h3 nvfp4"}
    int8 = {"name": "minimax h3 int8"}
    assert h3_local_note(nvfp4, {"ram_total_gb": 0.0, "vram_total_gb": 8.0}) == H3_RAM16_WARNING
    assert h3_local_note(int8, {"ram_total_gb": 0.0, "vram_total_gb": 8.0}) == H3_INT8_LEGACY_NOTE


def test_h3_display_name() -> None:
    assert "NVFP4" in h3_display_name({"name": "minimax h3 nvfp4"})
    assert "INT8" in h3_display_name({"name": "minimax h3 int8"})
    assert h3_display_name({"name": "My Qwen"}) == "My Qwen"
    assert h3_display_name({"name": ""}) == ""


def test_supports_h3_nvfp4_gate() -> None:
    assert supports_h3_nvfp4(has_cuda=True, vram_total_gb=8.0, ram_total_gb=16.0, ram_free_gb=2.0) is True
    assert supports_h3_nvfp4(has_cuda=False, vram_total_gb=8.0, ram_total_gb=32.0) is False
    assert supports_h3_nvfp4(has_cuda=True, vram_total_gb=6.0, ram_total_gb=32.0) is False
    assert supports_h3_nvfp4(has_cuda=True, vram_total_gb=8.0, ram_total_gb=8.0) is False


def test_supports_8gb_alias_delegates() -> None:
    assert supports_8gb_h3_nvfp4(has_cuda=True, vram_total_gb=8.0, ram_total_gb=16.0) is True
    assert supports_8gb_h3_nvfp4(has_cuda=True, vram_total_gb=4.0, ram_total_gb=16.0) is False


def test_is_8gb_class_cuda() -> None:
    assert is_8gb_class_cuda(has_cuda=True, vram_total_gb=8.0) is True
    assert is_8gb_class_cuda(has_cuda=True, vram_total_gb=7.0) is False
    assert is_8gb_class_cuda(has_cuda=False, vram_total_gb=12.0) is False
