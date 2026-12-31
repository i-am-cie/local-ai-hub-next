"""Unit tests for the Ollama adapter (domain A).

No real Ollama process, port binding or network access: service reachability
and tag lists are stubbed; only the adapter's decision logic is exercised.
"""

from __future__ import annotations

import threading
from collections import namedtuple
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.lifecycle.deploy.adapters import ollama as ollama_mod
from local_ai_hub.lifecycle.deploy.adapters.ollama import OllamaAdapter
from local_ai_hub.lifecycle.deploy.context import DeployContext, DeployError


class FakeRunner:
    def __init__(self, rc: int = 0) -> None:
        self.rc = rc
        self.commands: list[list[str]] = []

    def run(
        self,
        cmd: list[str],
        cwd: str | Path | None = None,
        timeout: float | None = None,
        env: dict[str, str] | None = None,
        on_chunk=None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[int, str, str]:
        self.commands.append(list(cmd))
        return self.rc, "", ""


class FakePM:
    def __init__(self) -> None:
        self.started: list[tuple[str, list[str]]] = []

    def start_background(
        self,
        key: str,
        cmd: list[str],
        cwd: str | Path | None = None,
        log_path: str | Path | None = None,
        env: dict[str, str] | None = None,
    ) -> int:
        self.started.append((key, list(cmd)))
        return 54321


def _model(pull: str = "gpt-oss:20b") -> dict[str, Any]:
    return {"id": "gpt-oss-20b", "name": "GPT-OSS 20B", "deploy": {"ollama": {"pull": pull}}}


def _ctx(
    app_paths,
    model: dict[str, Any],
    runner: FakeRunner,
    pm: FakePM,
    options: dict[str, Any] | None = None,
) -> DeployContext:
    return DeployContext(
        deployment_id="dep-test",
        model=model,
        paths=app_paths,
        settings={},
        options=options or {},
        runner=runner,
        pm=pm,
        log=lambda msg: None,
        progress=lambda pct, msg=None: None,
        cancel_event=threading.Event(),
    )


def _adapter_with(*, api_up: bool, port_in_use: bool) -> OllamaAdapter:
    adapter = OllamaAdapter()
    adapter._api_up = lambda port: api_up  # type: ignore[method-assign]
    ollama_mod.port_in_use = lambda port, host="127.0.0.1": port_in_use  # type: ignore[method-assign]
    return adapter


# ------------------------------------------------------------- ensure running


def test_ensure_running_reuses_existing_api_without_starting(app_paths) -> None:
    runner = FakeRunner()
    pm = FakePM()
    adapter = _adapter_with(api_up=True, port_in_use=False)
    ctx = _ctx(app_paths, _model(), runner, pm)

    port, started = adapter._ensure_running(ctx, "C:\\ollama\\ollama.exe")

    assert started is False
    assert port == 11434
    assert pm.started == []


def test_ensure_running_refuses_when_port_occupied_but_api_down(app_paths) -> None:
    runner = FakeRunner()
    pm = FakePM()
    adapter = _adapter_with(api_up=False, port_in_use=True)
    ctx = _ctx(app_paths, _model(), runner, pm)

    with pytest.raises(DeployError, match="占用"):
        adapter._ensure_running(ctx, "C:\\ollama\\ollama.exe")

    assert pm.started == []


def test_ensure_running_starts_serve_when_port_free(app_paths, monkeypatch) -> None:
    runner = FakeRunner()
    pm = FakePM()
    adapter = OllamaAdapter()
    state = {"up": False}
    adapter._api_up = lambda port: state["up"]  # type: ignore[method-assign]
    ollama_mod.port_in_use = lambda port, host="127.0.0.1": False  # type: ignore[method-assign]

    def fake_wait(predicate, **k):
        state["up"] = True  # serve comes up right after it is launched
        return predicate()

    monkeypatch.setattr(ollama_mod, "wait_until", fake_wait)
    ctx = _ctx(app_paths, _model(), runner, pm)

    port, started = adapter._ensure_running(ctx, "C:\\ollama\\ollama.exe")

    assert started is True
    assert pm.started and pm.started[0][1][-1] == "serve"


# -------------------------------------------------------------------- download


def test_stage_download_skips_pull_when_model_present(app_paths) -> None:
    runner = FakeRunner()
    pm = FakePM()
    adapter = OllamaAdapter()
    adapter._model_already_present = lambda endpoint, ref: True  # type: ignore[method-assign]
    ctx = _ctx(app_paths, _model(), runner, pm)
    ctx.stages_data["ollama_exe"] = "C:\\ollama\\ollama.exe"

    result = adapter.stage_download(ctx)

    assert runner.commands == []
    assert "跳过" in result["detail"]
    assert ctx.stages_data["ollama_model_ref"] == "gpt-oss:20b"


def test_stage_download_pulls_when_model_absent(app_paths) -> None:
    runner = FakeRunner()
    pm = FakePM()
    adapter = OllamaAdapter()
    adapter._model_already_present = lambda endpoint, ref: False  # type: ignore[method-assign]
    ctx = _ctx(app_paths, _model(), runner, pm)
    ctx.stages_data["ollama_exe"] = "C:\\ollama\\ollama.exe"

    adapter.stage_download(ctx)

    assert runner.commands == [["C:\\ollama\\ollama.exe", "pull", "gpt-oss:20b"]]


# --------------------------------------------------------------- lifecycle


def test_start_model_reuses_existing_api(app_paths, monkeypatch) -> None:
    pm = FakePM()
    adapter = OllamaAdapter()
    adapter._api_up = lambda port: True  # type: ignore[method-assign]
    adapter.find_exe = staticmethod(lambda: "C:\\ollama\\ollama.exe")  # type: ignore[method-assign]
    monkeypatch.setattr(ollama_mod, "http_json", lambda *a, **k: {"models": []})
    record = {"endpoint": "http://127.0.0.1:11434", "port": 11434, "runtime_model": "gpt-oss:20b"}

    result = adapter.start_model(record, {}, app_paths, pm)

    assert result["status"] == "running"
    assert pm.started == []


def test_start_model_refuses_when_port_occupied(app_paths) -> None:
    pm = FakePM()
    adapter = _adapter_with(api_up=False, port_in_use=True)
    adapter.find_exe = staticmethod(lambda: "C:\\ollama\\ollama.exe")  # type: ignore[method-assign]
    record = {"endpoint": "http://127.0.0.1:11434", "port": 11434, "runtime_model": "gpt-oss:20b"}

    with pytest.raises(DeployError, match="占用"):
        adapter.start_model(record, {}, app_paths, pm)

    assert pm.started == []


# --------------------------------------------------------------- preflight


def _heavy_model() -> dict[str, Any]:
    return {
        "id": "gpt-oss-20b",
        "name": "GPT-OSS 20B",
        "size_gb": 10.0,
        "deploy": {"ollama": {"pull": "gpt-oss:20b"}},
    }


def test_stage_preflight_blocks_when_models_disk_full(app_paths, monkeypatch, tmp_path) -> None:
    runner = FakeRunner()
    pm = FakePM()
    adapter = OllamaAdapter()
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path / "models"))
    usage = namedtuple("usage", ["total", "used", "free"])
    monkeypatch.setattr(
        ollama_mod.shutil, "disk_usage", lambda _p: usage(100 * 1024**3, 99 * 1024**3, 0.5 * 1024**3)
    )
    ctx = _ctx(app_paths, _heavy_model(), runner, pm)

    with pytest.raises(DeployError, match="磁盘剩余"):
        adapter.stage_preflight(ctx)


def test_stage_preflight_skips_disk_check_for_unreliable_path(app_paths, monkeypatch) -> None:
    runner = FakeRunner()
    pm = FakePM()
    adapter = OllamaAdapter()
    monkeypatch.setenv("OLLAMA_MODELS", "http://127.0.0.1:11434/models")

    def _fail(_path: Path) -> None:
        raise AssertionError("不应探测远程/UNC 路径")

    monkeypatch.setattr(ollama_mod.shutil, "disk_usage", _fail)
    ctx = _ctx(app_paths, _heavy_model(), runner, pm)

    result = adapter.stage_preflight(ctx)

    assert "未知" in result["detail"]
