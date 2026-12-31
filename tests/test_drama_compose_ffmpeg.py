"""Regression tests: compose stage resolves ffmpeg and validates temp output.

G2 closure: the FFmpeg compose provider and its capability detection reuse
``toolchain.find_ffmpeg()`` (PATH + packaged imageio fallback). P2 closure:
``_concat`` must validate the fresh temp output (valid MP4 container, present
video stream, positive duration, decodable via ffprobe/ffmpeg or fail-closed)
before it may atomically replace an existing film; any failure keeps the old
film and only cleans the temp directory. Validation deliberately does not apply
H3's 960x544 / 107-frame / 24fps recipe limits.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_ai_hub.drama import adapters, h3_tela
from local_ai_hub.drama.providers import ProviderError, ProviderRegistry
from local_ai_hub.lifecycle.core import toolchain


def _clip(tmp_path: Path) -> Path:
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"clip")
    return clip


def _box(box_type: bytes, payload: bytes) -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + box_type + payload


def _valid_mp4_bytes() -> bytes:
    ftyp = _box(b"ftyp", b"isom" + b"\x00" * 12)
    moov = _box(b"moov", b"m" * 24)
    mdat = _box(b"mdat", b"\x01" * 64)
    return ftyp + moov + mdat


def _video_payload(width: int = 160, height: int = 90, duration: str = "0.2") -> dict[str, object]:
    return {
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "h264",
                "width": width,
                "height": height,
                "duration": duration,
            }
        ],
        "format": {"duration": duration, "format_name": "mov,mp4,m4a,3gp,3g2,mj2"},
    }


def _install_media_fakes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ffprobe_payload: dict[str, object] | None = None,
    ffprobe_rc: int = 0,
    ffprobe_raise: BaseException | None = None,
    decode_rc: int = 0,
    decode_raise: BaseException | None = None,
    ffprobe_available: bool = True,
    ffmpeg_available: bool = True,
) -> list[list[str]]:
    calls: list[list[str]] = []
    payload = json.dumps(ffprobe_payload if ffprobe_payload is not None else _video_payload()).encode("utf-8")

    monkeypatch.setattr(h3_tela, "_find_ffmpeg_executable", lambda: "ffmpeg" if ffmpeg_available else None)
    monkeypatch.setattr(
        h3_tela,
        "_find_ffprobe_executable",
        lambda _ffmpeg_exe=None: "ffprobe" if ffprobe_available else None,
    )

    def fake_run(argv: list[str], **_kwargs: object) -> SimpleNamespace:
        calls.append(list(argv))
        exe = str(argv[0]).lower()
        if "ffprobe" in exe:
            if ffprobe_raise is not None:
                raise ffprobe_raise
            if ffprobe_rc != 0:
                return SimpleNamespace(returncode=ffprobe_rc, stdout=b"", stderr=b"probe failed")
            return SimpleNamespace(returncode=0, stdout=payload, stderr=b"")
        if "ffmpeg" in exe:
            if decode_raise is not None:
                raise decode_raise
            if decode_rc != 0:
                return SimpleNamespace(returncode=decode_rc, stdout=b"", stderr=b"decode failed")
            if "null" in argv and "-progress" in argv:
                return SimpleNamespace(
                    returncode=0,
                    stdout=b"frame=2\nout_time_us=200000\n",
                    stderr=b"Video: h264 (High), yuv420p, 160x90, 12 fps",
                )
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"Video: h264, 160x90")
        raise AssertionError(f"unexpected subprocess argv: {argv}")

    monkeypatch.setattr(h3_tela.subprocess, "run", fake_run)
    return calls


def _assert_no_temp_dirs(parent: Path) -> None:
    assert [p for p in parent.iterdir() if p.name.startswith(".") and p.is_dir()] == []


def test_compose_concat_uses_resolved_ffmpeg_exe(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, object] = {}

    def fake_run(argv: list[str], **kwargs: object) -> SimpleNamespace:
        captured["argv"] = argv
        captured.update(kwargs)
        Path(argv[-1]).write_bytes(b"final")
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(toolchain, "find_ffmpeg", lambda: "C:/fake/bin/ffmpeg.exe")
    monkeypatch.setattr(adapters.subprocess, "run", fake_run)
    monkeypatch.setattr(adapters, "_validate_compose_output", lambda _path: {"decoded": True})

    provider = adapters.FFmpegComposeProvider(None)
    out = tmp_path / "exports" / "final.mp4"
    provider._concat([_clip(tmp_path)], out)

    assert captured["argv"][0] == "C:/fake/bin/ffmpeg.exe"
    assert "concat" in captured["argv"]
    assert captured["check"] is True


def test_compose_concat_fails_closed_without_ffmpeg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[object] = []

    def fake_run(*args: object, **kwargs: object) -> SimpleNamespace:
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(toolchain, "find_ffmpeg", lambda: None)
    monkeypatch.setattr(adapters.subprocess, "run", fake_run)

    provider = adapters.FFmpegComposeProvider(None)
    with pytest.raises(ProviderError, match="未检测到 FFmpeg"):
        provider._concat([_clip(tmp_path)], tmp_path / "final.mp4")
    assert calls == []


def test_compose_capability_available_when_ffmpeg_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(toolchain, "find_ffmpeg", lambda: "C:/fake/bin/ffmpeg.exe")
    registry = ProviderRegistry(None)

    cap = registry._compose_capability()

    assert cap["available"] is True
    assert cap["provider"] == "ffmpeg"
    assert cap["simulated"] is False


def test_compose_capability_unavailable_without_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(toolchain, "find_ffmpeg", lambda: None)
    registry = ProviderRegistry(None)

    cap = registry._compose_capability()

    assert not cap["available"]
    assert "内置回退" in cap["detail"]


def test_compose_validates_short_small_video_without_h3_recipe_limits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_media_fakes(
        monkeypatch,
        ffprobe_payload=_video_payload(width=160, height=90, duration="0.2"),
    )
    clip = _clip(tmp_path)
    out = tmp_path / "exports" / "final.mp4"
    out.parent.mkdir(parents=True)
    out.write_bytes(b"old-final")
    fresh = _valid_mp4_bytes()

    def runner(_clips: list[Path], out_path: Path) -> None:
        out_path.write_bytes(fresh)

    provider = adapters.FFmpegComposeProvider(None, runner=runner)
    provider._concat([clip], out)

    assert out.read_bytes() == fresh
    _assert_no_temp_dirs(out.parent)


def test_compose_ffmpeg_only_validation_fallback_replaces_old(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _install_media_fakes(monkeypatch, ffprobe_available=False)
    out = tmp_path / "exports" / "final.mp4"
    out.parent.mkdir(parents=True)
    out.write_bytes(b"old-final")
    fresh = _valid_mp4_bytes()

    provider = adapters.FFmpegComposeProvider(None, runner=lambda _c, p: p.write_bytes(fresh))
    provider._concat([_clip(tmp_path)], out)

    assert out.read_bytes() == fresh
    _assert_no_temp_dirs(out.parent)


@pytest.mark.parametrize(
    "case",
    ["empty", "corrupt", "audio_only", "timeout", "ffmpeg_rc", "runner_error", "runner_timeout"],
)
def test_compose_validation_or_runner_failure_keeps_old_film(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: str
) -> None:
    out = tmp_path / "exports" / "final.mp4"
    out.parent.mkdir(parents=True)
    out.write_bytes(b"old-final")
    clip = _clip(tmp_path)

    if case == "empty":
        _install_media_fakes(monkeypatch)
        runner = lambda _c, p: p.write_bytes(b"")  # noqa: E731
    elif case == "corrupt":
        _install_media_fakes(monkeypatch)
        runner = lambda _c, p: p.write_bytes(b"not-an-mp4" * 80)  # noqa: E731
    elif case == "audio_only":
        _install_media_fakes(
            monkeypatch,
            ffprobe_payload={
                "streams": [{"codec_type": "audio", "codec_name": "aac"}],
                "format": {"duration": "0.2"},
            },
        )
        runner = lambda _c, p: p.write_bytes(_valid_mp4_bytes())  # noqa: E731
    elif case == "timeout":
        _install_media_fakes(
            monkeypatch,
            ffprobe_raise=subprocess.TimeoutExpired(["ffprobe"], 1.0),
        )
        runner = lambda _c, p: p.write_bytes(_valid_mp4_bytes())  # noqa: E731
    elif case == "ffmpeg_rc":
        _install_media_fakes(monkeypatch, decode_rc=1)
        runner = lambda _c, p: p.write_bytes(_valid_mp4_bytes())  # noqa: E731
    elif case == "runner_error":

        def runner(_clips: list[Path], _out_path: Path) -> None:
            raise RuntimeError("runner boom")

    else:

        def runner(_clips: list[Path], _out_path: Path) -> None:
            raise subprocess.TimeoutExpired(["runner"], 1.0)

    provider = adapters.FFmpegComposeProvider(None, runner=runner)
    with pytest.raises((RuntimeError, subprocess.TimeoutExpired)):
        provider._concat([clip], out)

    assert out.read_bytes() == b"old-final"
    _assert_no_temp_dirs(out.parent)


def test_compose_validation_fails_closed_when_no_media_tools_available(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_media_fakes(monkeypatch, ffprobe_available=False, ffmpeg_available=False)
    out = tmp_path / "exports" / "final.mp4"
    out.parent.mkdir(parents=True)
    out.write_bytes(b"old-final")

    provider = adapters.FFmpegComposeProvider(None, runner=lambda _c, p: p.write_bytes(_valid_mp4_bytes()))
    with pytest.raises(RuntimeError, match="合成视频校验失败"):
        provider._concat([_clip(tmp_path)], out)

    assert out.read_bytes() == b"old-final"
    _assert_no_temp_dirs(out.parent)


def test_compose_concat_subprocess_timeout_keeps_old_film(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    out = tmp_path / "exports" / "final.mp4"
    out.parent.mkdir(parents=True)
    out.write_bytes(b"old-final")

    def fake_run(argv: list[str], **_kwargs: object) -> SimpleNamespace:
        raise subprocess.TimeoutExpired(argv, 1.0)

    monkeypatch.setattr(toolchain, "find_ffmpeg", lambda: "C:/fake/bin/ffmpeg.exe")
    monkeypatch.setattr(adapters.subprocess, "run", fake_run)

    provider = adapters.FFmpegComposeProvider(None)
    with pytest.raises(RuntimeError, match="合成超时"):
        provider._concat([_clip(tmp_path)], out)

    assert out.read_bytes() == b"old-final"
    _assert_no_temp_dirs(out.parent)


def test_real_ffmpeg_compose_two_small_clips_validates_and_replaces_old(tmp_path: Path) -> None:
    ffmpeg_exe = toolchain.find_ffmpeg()
    if not ffmpeg_exe:
        pytest.skip("no ffmpeg available")
    clip1 = tmp_path / "clip1.mp4"
    clip2 = tmp_path / "clip2.mp4"
    for color, clip in (("red", clip1), ("blue", clip2)):
        subprocess.run(
            [
                str(ffmpeg_exe),
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color}:s=160x90:r=12:d=0.3",
                "-an",
                "-pix_fmt",
                "yuv420p",
                "-c:v",
                "mpeg4",
                "-q:v",
                "5",
                str(clip),
            ],
            stdin=subprocess.DEVNULL,
            check=True,
            capture_output=True,
            timeout=60,
        )
    out = tmp_path / "exports" / "final.mp4"
    out.parent.mkdir(parents=True)
    out.write_bytes(b"old-final")

    provider = adapters.FFmpegComposeProvider(None)
    provider._concat([clip1, clip2], out)

    assert out.read_bytes() != b"old-final"
    info = h3_tela.validate_video_playable(out)
    assert info["width"] == 160
    assert info["height"] == 90
    assert info["duration"] > 0
    _assert_no_temp_dirs(out.parent)
