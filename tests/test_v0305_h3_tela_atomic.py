from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_hub.drama import adapters, h3_tela
from local_ai_hub.drama.adapters import ProviderError, TelaH3Provider
from local_ai_hub.drama.service import DramaService


def _box(box_type: bytes, payload: bytes) -> bytes:
    return (len(payload) + 8).to_bytes(4, "big") + box_type + payload


def _valid_mp4(tag: bytes = b"vid") -> bytes:
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41")
    moov = _box(b"moov", b"\x00\x00\x00\x10mvhd" + b"m" * 64)
    payload = (tag * 1024)[:4096]
    mdat = _box(b"mdat", payload)
    return ftyp + moov + mdat


def _ffprobe_json(*, width: int = 960, height: int = 544, frames: int = 107, duration: float = 4.458333) -> bytes:
    return json.dumps(
        {
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": width,
                    "height": height,
                    "pix_fmt": "yuv420p",
                    "nb_frames": str(frames),
                    "nb_read_frames": str(frames),
                    "avg_frame_rate": "24/1",
                    "r_frame_rate": "24/1",
                    "duration": f"{duration}",
                }
            ],
            "format": {
                "duration": f"{duration}",
                "size": "4096",
                "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
            },
        }
    ).encode("utf-8")


def _cmd_output_arg(cmd: list[str]) -> Path:
    return Path(cmd[cmd.index("-o") + 1])


def _patch_media_tools(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ffprobe: str | None = "ffprobe",
    ffmpeg: str | None = "ffmpeg",
) -> None:
    monkeypatch.setattr(h3_tela, "_find_ffprobe_executable", lambda _ffmpeg=None: ffprobe)
    monkeypatch.setattr(h3_tela, "_find_ffmpeg_executable", lambda: ffmpeg)


def test_default_h3_recipe_is_not_downgraded() -> None:
    recipe = h3_tela.H3_RECIPE
    assert recipe["size"] == "960x544"
    assert (recipe["width"], recipe["height"]) == (960, 544)
    assert recipe["frames"] == 107
    assert recipe["quant"] == "dit=nvfp4"
    assert recipe["checkpoint"] == "minimax-h3-ref2va-nvfp4.safetensors"
    cmd = h3_tela.build_render_command(
        tela_exe="tela.exe",
        checkpoint=Path("models/minimax-h3-ref2va-nvfp4.safetensors"),
        ref_image="ref.png",
        prompt_path="prompt.txt",
        output_path="out.mp4",
    )
    joined = " ".join(cmd)
    assert "--size 960x544" in joined and "--frames 107" in joined
    assert "--quant dit=nvfp4" in joined
    assert "wan" not in joined.lower() and "ltx" not in joined.lower()


def test_run_tela_render_success_uses_temp_file_then_atomic_replace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = tmp_path / "shot" / "video.mp4"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"old-valid-video")
    prompt = tmp_path / "prompt.txt"
    spill = tmp_path / "custom-spill"
    monkeypatch.setenv("TELA_SPILL_DIR", str(spill))
    _patch_media_tools(monkeypatch)

    seen: dict[str, Any] = {}

    def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        exe = Path(cmd[0]).name
        if "tela" in exe:
            target = _cmd_output_arg(cmd)
            seen["render_cmd"] = list(cmd)
            seen["render_target"] = target
            seen["old_still_there_while_rendering"] = output.read_bytes()
            seen["env_spill"] = kwargs["env"]["TELA_SPILL_DIR"]
            target.write_bytes(_valid_mp4(b"new"))
            return SimpleNamespace(returncode=0, stdout=b"rendered", stderr=b"")
        if exe == "ffprobe":
            return SimpleNamespace(returncode=0, stdout=_ffprobe_json(), stderr=b"")
        if exe == "ffmpeg":
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr(h3_tela.subprocess, "run", fake_run)
    result = h3_tela.run_tela_render(
        tela_exe=tmp_path / "tela.exe",
        checkpoint=tmp_path / "minimax-h3-ref2va-nvfp4.safetensors",
        models_dir=tmp_path / "models",
        ref_image=tmp_path / "ref.png",
        prompt_text="蓝色纸船",
        prompt_path=prompt,
        output_path=output,
    )

    assert result["ok"] is True
    assert result["validation"]["tool"] == "ffprobe"
    assert result["validation"]["frames"] == 107
    assert output.read_bytes() == _valid_mp4(b"new")
    assert prompt.read_text(encoding="utf-8") == "蓝色纸船"
    target = seen["render_target"]
    assert target != output
    assert target.parent.parent == output.parent
    assert seen["old_still_there_while_rendering"] == b"old-valid-video"
    assert seen["env_spill"] == str(spill)
    assert spill.is_dir()
    leftovers = [p for p in output.parent.iterdir() if p.name.startswith(f".{output.stem}.")]
    assert leftovers == []


def test_run_tela_render_failure_preserves_old_output_and_cleans_temp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = tmp_path / "video.mp4"
    output.write_bytes(b"precious-old-video")
    monkeypatch.setenv("TELA_SPILL_DIR", str(tmp_path / "spill"))
    _patch_media_tools(monkeypatch)

    def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        _cmd_output_arg(cmd).write_bytes(b"partial-new")
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"tela boom")

    monkeypatch.setattr(h3_tela.subprocess, "run", fake_run)
    with pytest.raises(h3_tela.TelaUnavailableError, match="渲染失败"):
        h3_tela.run_tela_render(
            tela_exe=tmp_path / "tela.exe",
            checkpoint=tmp_path / "minimax-h3-ref2va-nvfp4.safetensors",
            models_dir=tmp_path / "models",
            ref_image=tmp_path / "ref.png",
            prompt_text="p",
            prompt_path=tmp_path / "prompt.txt",
            output_path=output,
        )
    assert output.read_bytes() == b"precious-old-video"
    assert [p for p in tmp_path.iterdir() if p.name.startswith(".") and p.is_dir()] == []


def test_run_tela_render_timeout_preserves_old_output_and_cleans_temp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = tmp_path / "video.mp4"
    output.write_bytes(b"precious-old-video")
    monkeypatch.setenv("TELA_SPILL_DIR", str(tmp_path / "spill"))
    _patch_media_tools(monkeypatch)

    def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        raise subprocess.TimeoutExpired(cmd, 1.0)

    monkeypatch.setattr(h3_tela.subprocess, "run", fake_run)
    with pytest.raises(h3_tela.TelaUnavailableError, match="超时"):
        h3_tela.run_tela_render(
            tela_exe=tmp_path / "tela.exe",
            checkpoint=tmp_path / "minimax-h3-ref2va-nvfp4.safetensors",
            models_dir=tmp_path / "models",
            ref_image=tmp_path / "ref.png",
            prompt_text="p",
            prompt_path=tmp_path / "prompt.txt",
            output_path=output,
            timeout=1.0,
        )
    assert output.read_bytes() == b"precious-old-video"
    assert [p for p in tmp_path.iterdir() if p.name.startswith(".") and p.is_dir()] == []


def test_run_tela_render_rejects_large_corrupt_output_and_preserves_old(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = tmp_path / "video.mp4"
    output.write_bytes(b"precious-old-video")
    monkeypatch.setenv("TELA_SPILL_DIR", str(tmp_path / "spill"))
    _patch_media_tools(monkeypatch)

    def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        # >100KB old byte threshold would have accepted this garbage.
        _cmd_output_arg(cmd).write_bytes(b"not an mp4 at all" * 12_000)
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(h3_tela.subprocess, "run", fake_run)
    with pytest.raises(h3_tela.TelaUnavailableError, match="视频内容校验失败"):
        h3_tela.run_tela_render(
            tela_exe=tmp_path / "tela.exe",
            checkpoint=tmp_path / "minimax-h3-ref2va-nvfp4.safetensors",
            models_dir=tmp_path / "models",
            ref_image=tmp_path / "ref.png",
            prompt_text="p",
            prompt_path=tmp_path / "prompt.txt",
            output_path=output,
        )
    assert output.read_bytes() == b"precious-old-video"
    assert [p for p in tmp_path.iterdir() if p.name.startswith(".") and p.is_dir()] == []


def test_run_tela_render_rejects_truncated_mp4_and_preserves_old(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = tmp_path / "video.mp4"
    output.write_bytes(b"precious-old-video")
    monkeypatch.setenv("TELA_SPILL_DIR", str(tmp_path / "spill"))
    _patch_media_tools(monkeypatch)
    valid = _valid_mp4()
    truncated = valid[:-100]  # header still claims full box size

    def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        _cmd_output_arg(cmd).write_bytes(truncated)
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(h3_tela.subprocess, "run", fake_run)
    with pytest.raises(h3_tela.TelaUnavailableError, match="截断|视频内容校验失败"):
        h3_tela.run_tela_render(
            tela_exe=tmp_path / "tela.exe",
            checkpoint=tmp_path / "minimax-h3-ref2va-nvfp4.safetensors",
            models_dir=tmp_path / "models",
            ref_image=tmp_path / "ref.png",
            prompt_text="p",
            prompt_path=tmp_path / "prompt.txt",
            output_path=output,
        )
    assert output.read_bytes() == b"precious-old-video"


def test_validate_h3_video_rejects_wrong_resolution_short_frames_and_bad_decode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video = tmp_path / "v.mp4"
    video.write_bytes(_valid_mp4())
    _patch_media_tools(monkeypatch)
    calls: list[list[str]] = []

    def fake_probe(payload: bytes, ffmpeg_rc: int = 0) -> Any:
        def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
            calls.append(list(cmd))
            if Path(cmd[0]).name == "ffprobe":
                return SimpleNamespace(returncode=0, stdout=payload, stderr=b"")
            return SimpleNamespace(returncode=ffmpeg_rc, stdout=b"", stderr=b"decode error" if ffmpeg_rc else b"")

        return fake_run

    monkeypatch.setattr(h3_tela.subprocess, "run", fake_probe(_ffprobe_json(width=640, height=352)))
    with pytest.raises(h3_tela.TelaUnavailableError, match="分辨率"):
        h3_tela.validate_h3_video(video)

    monkeypatch.setattr(h3_tela.subprocess, "run", fake_probe(_ffprobe_json(frames=30, duration=1.2)))
    with pytest.raises(h3_tela.TelaUnavailableError, match="截断|低于"):
        h3_tela.validate_h3_video(video)

    monkeypatch.setattr(h3_tela.subprocess, "run", fake_probe(_ffprobe_json(), ffmpeg_rc=1))
    with pytest.raises(h3_tela.TelaUnavailableError, match="ffmpeg 解码不通过"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_video_falls_back_to_ffmpeg_when_ffprobe_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video = tmp_path / "v.mp4"
    video.write_bytes(_valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None, ffmpeg="ffmpeg")

    def fake_ffmpeg_ok(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        assert Path(cmd[0]).name == "ffmpeg"
        return SimpleNamespace(
            returncode=0,
            stdout=b"frame=107\nout_time_us=4458000\nprogress=end\n",
            stderr=b"Stream #0:0: Video: h264 (High), yuv420p, 960x544, 24 fps, 24 tbr\n",
        )

    monkeypatch.setattr(h3_tela.subprocess, "run", fake_ffmpeg_ok)
    result = h3_tela.validate_h3_video(video)
    assert result["tool"] == "ffmpeg"
    assert (result["width"], result["height"], result["frames"]) == (960, 544, 107)
    assert result["decoded"] is True

    monkeypatch.setattr(
        h3_tela.subprocess,
        "run",
        lambda cmd, **kwargs: SimpleNamespace(
            returncode=0,
            stdout=b"frame=40\nout_time_us=1600000\n",
            stderr=b"Stream #0:0: Video: h264 (High), yuv420p, 960x544, 24 fps\n",
        ),
    )
    with pytest.raises(h3_tela.TelaUnavailableError, match="低于|截断"):
        h3_tela.validate_h3_video(video)

    monkeypatch.setattr(
        h3_tela.subprocess,
        "run",
        lambda cmd, **kwargs: SimpleNamespace(
            returncode=1,
            stdout=b"",
            stderr=b"Stream #0:0: Video: h264, yuv420p, 960x544\ncorrupt",
        ),
    )
    with pytest.raises(h3_tela.TelaUnavailableError, match="ffmpeg 解码不通过"):
        h3_tela.validate_h3_video(video)


def test_validate_h3_video_fails_closed_without_media_tools(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = tmp_path / "v.mp4"
    video.write_bytes(_valid_mp4())
    _patch_media_tools(monkeypatch, ffprobe=None, ffmpeg=None)
    with pytest.raises(h3_tela.TelaUnavailableError, match="未找到 ffprobe 或 ffmpeg"):
        h3_tela.validate_h3_video(video)


def test_resolve_spill_dir_respects_env_and_has_no_machine_drive_hardcode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    custom = tmp_path / "explicit-spill"
    monkeypatch.setenv("TELA_SPILL_DIR", str(custom))
    assert h3_tela.resolve_tela_spill_dir(tmp_path / "out.mp4") == custom
    assert custom.is_dir()

    monkeypatch.delenv("TELA_SPILL_DIR", raising=False)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("LAH_DATA_DIR", str(data_dir))
    resolved = h3_tela.resolve_tela_spill_dir(tmp_path / "out.mp4")
    assert resolved == data_dir / "work" / "tela-spill"
    assert resolved.is_dir()
    assert str(resolved).upper().startswith("E:\\") is False
    source = Path(h3_tela.__file__).read_text(encoding="utf-8")
    assert "E:\\\\tela-spill" not in source and "E:/tela-spill" not in source


def test_tela_provider_preserves_existing_video_when_rerender_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    service = DramaService(data_dir=tmp_path / "drama")
    provider = TelaH3Provider(service.providers)
    project = service.create_project({"title": "保留旧片", "genre": "urban", "logline": "x"})
    project_id = project["id"]
    key_rel = "assets/shots/s1/key.png"
    service.store.write_asset(project_id, key_rel, b"\x89PNG\r\n\x1a\nfake")
    old_rel = "assets/shots/s1/video_h3_nvfp4.mp4"
    service.store.write_asset(project_id, old_rel, b"old-valid-video")
    shot = {
        "id": "s1",
        "stages": {"keyframe": {"artifact": {"kind": "image", "path": key_rel, "simulated": False}}},
    }
    monkeypatch.setattr(
        h3_tela,
        "probe_tela_recipe",
        lambda _root=None: {
            "available": True,
            "exe": str(tmp_path / "tela.exe"),
            "checkpoint": str(tmp_path / "minimax-h3-ref2va-nvfp4.safetensors"),
            "models_dir": str(tmp_path / "models"),
            "missing": [],
        },
    )

    def failing_render(**kwargs: Any) -> dict[str, Any]:
        raise h3_tela.TelaUnavailableError("渲染失败，已保留旧片")

    monkeypatch.setattr(h3_tela, "run_tela_render", failing_render)
    with pytest.raises(ProviderError, match="渲染失败"):
        provider.execute({"project_id": project_id, "shot": shot, "prompt": "蓝色纸船", "image": key_rel})
    assert service.store.read_asset(project_id, old_rel) == b"old-valid-video"


def test_ffmpeg_compose_uses_atomic_temp_output_and_preserves_old_on_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Atomic replace / old-film preservation is the subject here; media-content
    # validation of the temp output is covered in test_drama_compose_ffmpeg.py.
    monkeypatch.setattr(adapters, "_validate_compose_output", lambda _path: {"decoded": True})
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"clip")
    output = tmp_path / "exports" / "final.mp4"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"old-final")

    def ok_runner(clips: list[Path], out_path: Path) -> None:
        assert clips == [clip]
        assert out_path != output
        assert output.read_bytes() == b"old-final"
        out_path.write_bytes(b"new-final")

    provider = adapters.FFmpegComposeProvider(None, runner=ok_runner)
    provider._concat([clip], output)
    assert output.read_bytes() == b"new-final"
    assert [p for p in output.parent.iterdir() if p.name.startswith(".") and p.is_dir()] == []

    def fail_runner(clips: list[Path], out_path: Path) -> None:
        raise RuntimeError("boom")

    provider = adapters.FFmpegComposeProvider(None, runner=fail_runner)
    with pytest.raises(RuntimeError, match="boom"):
        provider._concat([clip], output)
    assert output.read_bytes() == b"new-final"
    assert [p for p in output.parent.iterdir() if p.name.startswith(".") and p.is_dir()] == []


def test_run_tela_render_respects_relative_tela_spill_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    output = tmp_path / "video.mp4"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TELA_SPILL_DIR", "local-spill")
    assert h3_tela.resolve_tela_spill_dir(output) == Path("local-spill")
    assert (tmp_path / "local-spill").is_dir()
    assert os.environ["TELA_SPILL_DIR"] == "local-spill"


@pytest.mark.parametrize(
    "filename",
    [
        "minimax-h3-ref2va-nvfp4.safetensors",
        "minimax_h3_ref2va_nvfp4.safetensors",
        "minimax_h3_ref2va_pruned_int8_convrot_nvfp4.safetensors",
    ],
)
def test_find_h3_nvfp4_checkpoint_accepts_exact_aliases(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, filename: str
) -> None:
    models = tmp_path / "models"
    diffusion = models / "diffusion_models"
    diffusion.mkdir(parents=True)
    candidate = diffusion / filename
    candidate.write_bytes(b"")
    real_stat = Path.stat

    def fake_stat(self: Path, *args: Any, **kwargs: Any) -> Any:
        st = real_stat(self, *args, **kwargs)
        if self == candidate:
            return SimpleNamespace(st_mode=st.st_mode, st_size=2_000_000_000)
        return st

    monkeypatch.setattr(Path, "stat", fake_stat)
    found = h3_tela.find_h3_nvfp4_checkpoint(models)
    assert found == candidate


@pytest.mark.parametrize(
    "filename",
    [
        "minimax-h3-ref2va-int8.safetensors",
        "minimax_h3_ref2va_pruned_int8_convrot.safetensors",
        "minimax_h3_ref2va_fp8.safetensors",
        "minimax_h3_ref2va_fp8_scaled.safetensors",
        "minimax_h3_ref2va_nvfp4.safetensors.old",
    ],
)
def test_find_h3_nvfp4_checkpoint_ignores_non_nvfp4_or_non_exact_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, filename: str
) -> None:
    models = tmp_path / "models"
    diffusion = models / "diffusion_models"
    diffusion.mkdir(parents=True)
    other = diffusion / filename
    other.write_bytes(b"")
    real_stat = Path.stat

    def fake_stat(self: Path, *args: Any, **kwargs: Any) -> Any:
        st = real_stat(self, *args, **kwargs)
        if self == other:
            return SimpleNamespace(st_mode=st.st_mode, st_size=2_000_000_000)
        return st

    monkeypatch.setattr(Path, "stat", fake_stat)
    assert h3_tela.find_h3_nvfp4_checkpoint(models) is None


@pytest.mark.parametrize(
    "filename",
    [
        "old_int8.safetensors",
        "minimax_h3_ref2va_pruned_int8_convrot.safetensors",
        "minimax-h3-ref2va-fp8.safetensors",
    ],
)
def test_build_render_command_rejects_non_nvfp4_checkpoint(tmp_path: Path, filename: str) -> None:
    with pytest.raises(h3_tela.TelaUnavailableError, match="NVFP4"):
        h3_tela.build_render_command(
            tela_exe="tela.exe",
            checkpoint=tmp_path / filename,
            ref_image="ref.png",
            prompt_path="prompt.txt",
            output_path="out.mp4",
        )


def test_build_render_command_accepts_underscore_nvfp4_alias(tmp_path: Path) -> None:
    cmd = h3_tela.build_render_command(
        tela_exe="tela.exe",
        checkpoint=tmp_path / "minimax_h3_ref2va_nvfp4.safetensors",
        ref_image="ref.png",
        prompt_path="prompt.txt",
        output_path="out.mp4",
    )
    assert "minimax_h3_ref2va_nvfp4.safetensors" in cmd
    assert "dit=nvfp4" in cmd
