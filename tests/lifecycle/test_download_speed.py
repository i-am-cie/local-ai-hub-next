"""Download live-speed reporting: formatting, parser helpers and wiring tests.

Covers the shared runner speed formatter, the time-windowed download callback,
the Ollama pull progress parser, the Hugging Face child-script progress parser,
and the engine writing running-stage detail from progress messages.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.error import URLError

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.deploy import runner
from local_ai_hub.lifecycle.deploy.adapters import ollama as ollama_mod
from local_ai_hub.lifecycle.deploy.adapters.python_runtime import _parse_hf_progress_line
from local_ai_hub.lifecycle.deploy.context import DeployContext
from local_ai_hub.lifecycle.deploy.runner import DOWNLOAD_PROGRESS_WINDOW, format_speed

from .conftest import make_hardware
from .test_deploy_engine import FakeOllamaAdapter, wait_for


class StubHardwareDetector:
    def __init__(self, snapshot=None):
        self._snapshot = snapshot or make_hardware()

    def detect(self, refresh: bool = False):
        return self._snapshot


# ----------------------------------------------------------------- formatting


def test_format_speed_adaptive_units_and_zero() -> None:
    assert format_speed(None) == "0 B/s"
    assert format_speed(0) == "0 B/s"
    assert format_speed(-12) == "0 B/s"
    assert format_speed(512) == "512.0 B/s"
    assert format_speed(2048) == "2.0 KB/s"
    assert format_speed(10 * 1024**2) == "10.0 MB/s"
    assert format_speed(3 * 1024**3) == "3.0 GB/s"


def test_progress_window_is_a_bounded_float() -> None:
    assert isinstance(DOWNLOAD_PROGRESS_WINDOW, float)
    assert 0.1 <= DOWNLOAD_PROGRESS_WINDOW <= 2.0


# ------------------------------------------------------------- ollama parser


def test_parse_ollama_pull_line_reads_percent_and_speed() -> None:
    pct, speed = ollama_mod._parse_ollama_pull_line("12% 1.2 GB/2.3 GB 45 MB/s")
    assert pct == 12
    assert speed == "45.0 MB/s"


def test_parse_ollama_pull_line_handles_manifest_line() -> None:
    assert ollama_mod._parse_ollama_pull_line("pulling manifest") == (None, None)


def test_parse_ollama_pull_line_handles_zero_speed_and_other_units() -> None:
    pct, speed = ollama_mod._parse_ollama_pull_line("5% 1.0 GB/2.0 GB 0 B/s")
    assert pct == 5
    assert speed == "0 B/s"

    pct, speed = ollama_mod._parse_ollama_pull_line("3% 512 KB/s")
    assert pct == 3
    assert speed == "512.0 KB/s"


def test_parse_ollama_pull_line_graceful_on_garbage() -> None:
    assert ollama_mod._parse_ollama_pull_line("") == (None, None)
    assert ollama_mod._parse_ollama_pull_line("layer sha256:abc123 downloading") == (None, None)


# ------------------------------------------------------------- hf parser


def test_parse_hf_progress_line() -> None:
    assert _parse_hf_progress_line("LAH_PROGRESS 2048 8192") == (2048, 8192)
    # total == 0 means unknown size -> total reported as None
    assert _parse_hf_progress_line("LAH_PROGRESS 100 0") == (100, None)
    assert _parse_hf_progress_line("downloading weights.bin") == (None, None)
    assert _parse_hf_progress_line("LAH_PROGRESS abc 8192") == (None, None)


# ------------------------------------------------------------- http download


class _FakeHTTPResponse:
    def __init__(self, body: bytes, status: int = 200, content_length: str | None = None):
        self._body = body
        self._offset = 0
        self.status = status
        headers: dict[str, str] = {}
        if content_length is not None:
            headers["Content-Length"] = content_length
        self.headers = headers

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            chunk = self._body[self._offset :]
            self._offset = len(self._body)
            return chunk
        chunk = self._body[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk


def test_streaming_download_reports_start_mid_speed_and_finish(tmp_path: Path, monkeypatch) -> None:
    body = b"x" * (64 * 1024)

    def fake_urlopen(req, timeout=0):
        return _FakeHTTPResponse(body, content_length=str(len(body)))

    monkeypatch.setattr(runner.urllib.request, "urlopen", fake_urlopen)

    callbacks: list[tuple[int, str]] = []
    dest = tmp_path / "model.bin"
    runner.streaming_download(
        "https://example.invalid/model.bin",
        dest,
        on_progress=lambda pct, msg: callbacks.append((pct, msg)),
        max_retries=1,
    )

    assert callbacks, "expected at least one progress callback"
    assert callbacks[0][1].startswith("开始下载")
    speed_labels = [msg for _pct, msg in callbacks if "·" in msg and "/s" in msg]
    assert speed_labels, "mid-download messages should carry a speed label"
    assert callbacks[-1][0] == 100
    assert dest.read_bytes() == body


def test_streaming_download_handles_unknown_content_length(tmp_path: Path, monkeypatch) -> None:
    body = b"y" * (16 * 1024)
    monkeypatch.setattr(
        runner.urllib.request,
        "urlopen",
        lambda req, timeout=0: _FakeHTTPResponse(body, content_length=None),
    )

    callbacks: list[tuple[int, str]] = []
    dest = tmp_path / "unknown.bin"
    runner.streaming_download(
        "https://example.invalid/unknown.bin",
        dest,
        on_progress=lambda pct, msg: callbacks.append((pct, msg)),
        max_retries=1,
    )
    assert callbacks
    # Unknown total: message still reports downloaded size and speed, no crash.
    assert any("MB ·" in msg for _pct, msg in callbacks)
    assert callbacks[-1][0] == 100


def test_streaming_download_retry_resumes_after_network_reset(tmp_path: Path, monkeypatch) -> None:
    calls = {"n": 0}

    def fake_urlopen(req, timeout=0):
        calls["n"] += 1
        if calls["n"] == 1:
            raise URLError("temporary network reset")
        return _FakeHTTPResponse(b"recovered bytes", content_length=str(len(b"recovered bytes")))

    monkeypatch.setattr(runner.urllib.request, "urlopen", fake_urlopen)
    dest = tmp_path / "retry.bin"
    result = runner.streaming_download(
        "https://example.invalid/retry.bin",
        dest,
        log=lambda _msg: None,
        max_retries=2,
        retry_delay=0,
    )
    assert result == dest
    assert calls["n"] == 2


# ------------------------------------------------------------- engine wiring


def test_progress_message_writes_running_stage_detail(app_paths: Path) -> None:
    adapter = FakeOllamaAdapter(block=True)
    container = AppContainer(app_paths, hardware=StubHardwareDetector(), adapters={"ollama": adapter})
    try:
        dep = container.engine.submit("qwen3-0.6b")
        dep_id = dep["id"]

        def detail_reached() -> bool:
            rec = container.engine.get_deployment(dep_id)
            stages = {s["id"]: s for s in rec["stages"]}
            return "waiting in fake download" in stages["download"]["detail"]

        wait_for(detail_reached)
        rec = container.engine.get_deployment(dep_id)
        stages = {s["id"]: s for s in rec["stages"]}
        assert stages["download"]["status"] == "running"
        # The progress message ("waiting in fake download") reaches the running
        # stage's detail so the desktop page / detail dialog can show it.
        assert "waiting in fake download" in stages["download"]["detail"]

        adapter.gate.set()
        wait_for(lambda: container.engine.get_deployment(dep_id)["status"] == "succeeded")
        final = container.engine.get_deployment(dep_id)
        assert final["progress"] == 100
    finally:
        adapter.gate.set()
        container.close()


def test_finished_stage_detail_is_not_overwritten_by_late_progress(app_paths: Path) -> None:
    # A progress callback arriving after the stage succeeded must not clobber
    # the terminal detail written by the stage transition.
    class _LateProgressAdapter(FakeOllamaAdapter):
        def stage_download(self, ctx: DeployContext) -> dict[str, Any]:
            ctx.progress(20, "early progress")
            result = super().stage_download(ctx)
            # Late callback after the stage method would have returned.
            ctx.progress(60, "late progress must not land")
            return result

    adapter = _LateProgressAdapter()
    container = AppContainer(app_paths, hardware=StubHardwareDetector(), adapters={"ollama": adapter})
    try:
        dep = container.engine.submit("qwen3-0.6b")
        wait_for(lambda: container.engine.get_deployment(dep["id"])["status"] == "succeeded")
        rec = container.engine.get_deployment(dep["id"])
        stages = {s["id"]: s for s in rec["stages"]}
        assert stages["download"]["status"] == "succeeded"
        assert "late progress" not in stages["download"]["detail"]
    finally:
        container.close()
