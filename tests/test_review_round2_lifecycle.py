"""Lifecycle regression tests for v0.5.1: download retry/hash, pause/resume, preflight."""

from __future__ import annotations

import threading
import time
from collections import namedtuple
from pathlib import Path
from typing import Any
from urllib.error import URLError

import pytest

from local_ai_hub import config as app_config
from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths
from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.deploy import engine as engine_module
from local_ai_hub.lifecycle.deploy import runner
from local_ai_hub.lifecycle.deploy.adapters.base import RuntimeAdapter
from local_ai_hub.lifecycle.deploy.context import DeployContext, DeployError


def wait_for(predicate, timeout: float = 8.0, interval: float = 0.03):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("condition not met before timeout")


class _FakeHTTPResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self._offset = 0
        self.status = status
        self.headers = {"Content-Length": str(len(body))}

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


# ---------------------------------------------------------------- streaming download


def test_streaming_download_retries_then_succeeds(tmp_path: Path, monkeypatch) -> None:
    calls = {"n": 0}

    def fake_urlopen(req, timeout=0):
        calls["n"] += 1
        if calls["n"] == 1:
            raise URLError("temporary network reset")
        return _FakeHTTPResponse(b"hello model bytes")

    monkeypatch.setattr(runner.urllib.request, "urlopen", fake_urlopen)
    logs: list[str] = []
    dest = tmp_path / "model.gguf"
    result = runner.streaming_download(
        "https://example.invalid/model.gguf",
        dest,
        log=logs.append,
        max_retries=2,
        retry_delay=0,
    )
    assert result == dest
    assert dest.read_bytes() == b"hello model bytes"
    assert calls["n"] == 2
    assert any("第 1/2 次" in line and "准备重试" in line for line in logs)
    assert not dest.with_suffix(dest.suffix + ".part").exists()


def test_streaming_download_verifies_sha256_and_cleans_corrupt_part(tmp_path: Path, monkeypatch) -> None:
    good = b"correct bytes"
    monkeypatch.setattr(
        runner.urllib.request,
        "urlopen",
        lambda req, timeout=0: _FakeHTTPResponse(good),
    )
    bad_dest = tmp_path / "bad.bin"
    with pytest.raises(DeployError, match="SHA-256 校验失败"):
        runner.streaming_download(
            "https://example.invalid/bad.bin",
            bad_dest,
            expected_sha256="0" * 64,
            max_retries=1,
        )
    assert not bad_dest.exists()
    assert not bad_dest.with_suffix(bad_dest.suffix + ".part").exists()

    good_dest = tmp_path / "good.bin"
    import hashlib

    digest = hashlib.sha256(good).hexdigest()
    runner.streaming_download(
        "https://example.invalid/good.bin",
        good_dest,
        expected_sha256=digest,
        max_retries=1,
    )
    assert good_dest.read_bytes() == good


def test_streaming_download_keeps_part_when_failure_exhausted(tmp_path: Path, monkeypatch) -> None:
    def fake_urlopen(req, timeout=0):
        raise URLError("offline")

    monkeypatch.setattr(runner.urllib.request, "urlopen", fake_urlopen)
    part = tmp_path / "x.bin.part"
    part.write_bytes(b"partial")
    dest = tmp_path / "x.bin"
    with pytest.raises(DeployError, match="已尝试 2 次"):
        runner.streaming_download("https://example.invalid/x.bin", dest, max_retries=2, retry_delay=0)
    assert part.exists() and dest.exists() is False


# ------------------------------------------------------------------- engine pause/resume


class _BlockingAdapter(RuntimeAdapter):
    id = "ollama"
    label = "Blocking Fake"

    def __init__(self) -> None:
        self.gate = threading.Event()
        self.calls: list[str] = []

    def stage_preflight(self, ctx: DeployContext) -> dict[str, Any]:
        self.calls.append("preflight")
        return {"detail": "ok"}

    def stage_prepare_runtime(self, ctx: DeployContext) -> dict[str, Any]:
        return {"detail": "ok"}

    def stage_download(self, ctx: DeployContext) -> dict[str, Any]:
        self.calls.append("download")
        while not self.gate.wait(0.01):
            ctx.check_cancel()
        ctx.check_cancel()
        return {"detail": "downloaded"}

    def stage_configure(self, ctx: DeployContext) -> dict[str, Any]:
        return {"skipped": True, "detail": ""}

    def stage_install_deps(self, ctx: DeployContext) -> dict[str, Any]:
        return {"skipped": True, "detail": ""}

    def stage_start_service(self, ctx: DeployContext) -> dict[str, Any]:
        return {"detail": "started"}

    def stage_verify(self, ctx: DeployContext) -> dict[str, Any]:
        return {"detail": "verified"}

    def start_model(self, record, settings, paths, pm) -> dict[str, Any]:
        return {"status": "running"}

    def stop_model(self, record, settings, paths, pm) -> dict[str, Any]:
        return {"status": "stopped"}

    def uninstall_model(self, record, settings, paths, pm) -> dict[str, Any]:
        return {"detail": "uninstalled"}

    def refresh_status(self, record) -> str | None:
        return None


class _StubHardware:
    def detect(self, refresh: bool = False):
        from tests.lifecycle.conftest import make_hardware

        return make_hardware()


@pytest.fixture
def container(tmp_path: Path):
    paths = LifecyclePaths.resolve(root=Path(__file__).resolve().parents[1], data_dir=tmp_path / "data")
    paths.ensure_runtime_dirs()
    adapter = _BlockingAdapter()
    c = AppContainer(paths, hardware=_StubHardware(), adapters={"ollama": adapter})
    yield c, adapter
    adapter.gate.set()
    c.close()


def test_engine_pause_cleanup_and_resume(container) -> None:
    c, adapter = container
    engine = c.engine
    dep = engine.submit("qwen3-0.6b")
    dep_id = dep["id"]
    wait_for(lambda: "download" in adapter.calls)
    engine.pause(dep_id)
    paused = wait_for(lambda: (d := engine.get_deployment(dep_id)) and d["status"] == "paused" and d)
    assert paused["status"] == "paused"

    part = c.paths.work_dir / dep_id / "model.gguf.part"
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"partial")
    result = engine.cleanup_partial(dep_id)
    assert result["count"] >= 1
    assert not part.exists()

    adapter.gate.set()
    resumed = engine.resume(dep_id)
    assert resumed["id"] != dep_id
    final = wait_for(lambda: (d := engine.get_deployment(resumed["id"])) and d["status"] == "succeeded" and d)
    assert final["status"] == "succeeded"


def test_engine_cleanup_refuses_active_deployment(container) -> None:
    c, adapter = container
    dep = c.engine.submit("qwen3-0.6b")
    wait_for(lambda: "download" in adapter.calls)
    with pytest.raises(DeployError, match="仍在进行中"):
        c.engine.cleanup_partial(dep["id"])
    adapter.gate.set()
    wait_for(lambda: c.engine.get_deployment(dep["id"])["status"] == "succeeded")


def test_engine_disk_preflight_blocks_before_download(container, monkeypatch) -> None:
    c, adapter = container
    usage = namedtuple("usage", ["total", "used", "free"])
    monkeypatch.setattr(
        engine_module.shutil, "disk_usage", lambda _path: usage(100 * 1024**3, 99 * 1024**3, 1 * 1024**3)
    )
    dep = c.engine.submit("qwen3-8b-abliterated")
    final = wait_for(lambda: (d := c.engine.get_deployment(dep["id"])) and d["status"] == "failed" and d)
    assert "磁盘空间不足" in str(final.get("error") or "")
    assert final["stages"][0]["id"] == "preflight"
    assert final["stages"][0]["status"] == "failed"
    assert adapter.calls == []


def test_python_runtime_rejects_missing_or_self_interpreter(monkeypatch, tmp_path: Path) -> None:
    from local_ai_hub.lifecycle.deploy.adapters import python_runtime

    monkeypatch.delenv("LAH_PYTHON", raising=False)
    monkeypatch.setattr(app_config.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_config.sys, "executable", str(tmp_path / "LocalAIHub.exe"))
    monkeypatch.setattr(app_config, "_system_python_candidates", lambda: [])
    with pytest.raises(DeployError, match="需要 Python 3.11"):
        python_runtime._python_interpreter({"venv_py": ""}, None)

    fake = tmp_path / "python.exe"
    fake.write_text("x", encoding="utf-8")
    monkeypatch.setattr(app_config, "_system_python_candidates", lambda: [[str(fake)]])
    monkeypatch.setattr(app_config, "_probe_python", lambda cmd, timeout=8.0: str(fake))
    assert python_runtime._python_interpreter({"venv_py": ""}, None) == str(fake)
    assert python_runtime._python_interpreter({"venv_py": str(fake)}, None) == str(fake)
