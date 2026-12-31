"""Windows home-machine compatibility tests: external tool discovery, ports, mirrors, first-run.

No real install, no network, no process kill: subprocess / HTTP / filesystem are
stubbed or redirected to ``tmp_path``. Paths deliberately include Chinese
characters and spaces to exercise non-ASCII layout.
"""

from __future__ import annotations

import json
import socket
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.core import toolchain as toolchain_mod
from local_ai_hub.lifecycle.core.toolchain import (
    _is_valid_executable,
    find_ffmpeg,
    find_git,
    find_ollama,
)
from local_ai_hub.lifecycle.deploy import runner as runner_mod
from local_ai_hub.lifecycle.deploy.adapters import comfyui as comfyui_mod
from local_ai_hub.lifecycle.deploy.adapters import ollama as ollama_mod
from local_ai_hub.lifecycle.deploy.adapters.comfyui import ComfyUIAdapter, _python_for_root
from local_ai_hub.lifecycle.deploy.adapters.ollama import OllamaAdapter, _normalize_model_name
from local_ai_hub.lifecycle.deploy.context import DeployContext, DeployError
from local_ai_hub.lifecycle.services import discovery as disc_mod
from local_ai_hub.lifecycle.services.settings_service import apply_comfyui_port

from .conftest import make_hardware
from .test_deploy_engine import StubHardwareDetector

# --------------------------------------------------------------------- discovery


def _chinese_space_dir(tmp_path: Path, tool_dir: str) -> Path:
    base = tmp_path / "安装 目录"
    target = base.joinpath(tool_dir)
    target.mkdir(parents=True, exist_ok=True)
    return target


def _block_imageio_ffmpeg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Neutralize the optional imageio-ffmpeg bundled binary for PATH/dir cases."""

    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", None)
    monkeypatch.setattr(toolchain_mod.sys, "path", [str(tmp_path)])


def test_find_git_resolves_path_with_chinese_and_space(tmp_path, monkeypatch) -> None:
    git_dir = _chinese_space_dir(tmp_path, "Git")
    git_exe = git_dir / "git.exe"
    git_exe.write_text("")
    monkeypatch.setattr(toolchain_mod.shutil, "which", lambda _name: None)
    monkeypatch.setattr(toolchain_mod, "_candidate_dirs", lambda _tool: [git_dir])

    assert find_git() == str(git_exe)


def test_find_ffmpeg_finds_bundled_binary_in_non_ascii_path(tmp_path, monkeypatch) -> None:
    ffmpeg_dir = _chinese_space_dir(tmp_path, "ffmpeg/bin")
    ffmpeg_exe = ffmpeg_dir / "ffmpeg.exe"
    ffmpeg_exe.write_text("")
    _block_imageio_ffmpeg(monkeypatch, tmp_path)
    monkeypatch.setattr(toolchain_mod.shutil, "which", lambda _name: None)
    monkeypatch.setattr(toolchain_mod, "_candidate_dirs", lambda _tool: [ffmpeg_dir])

    assert find_ffmpeg() == str(ffmpeg_exe)


def test_missing_tool_returns_none(tmp_path, monkeypatch) -> None:
    _block_imageio_ffmpeg(monkeypatch, tmp_path)
    monkeypatch.setattr(toolchain_mod.shutil, "which", lambda _name: None)
    monkeypatch.setattr(toolchain_mod, "_candidate_dirs", lambda _tool: [tmp_path / "nope"])

    assert find_git() is None
    assert find_ollama() is None
    assert find_ffmpeg() is None


def test_launcher_executable_is_never_a_tool(tmp_path) -> None:
    launcher = tmp_path / "LocalAIHub.exe"
    launcher.write_text("")
    assert _is_valid_executable(str(launcher), "git") is False
    assert _is_valid_executable(str(launcher), "ollama") is False
    assert _is_valid_executable(str(launcher), "ffmpeg") is False
    assert _is_valid_executable(None, "git") is False
    assert _is_valid_executable(str(tmp_path / "missing.exe"), "git") is False


def test_toolchain_distinguishes_missing_ollama_from_installed_but_down(tmp_path, monkeypatch) -> None:
    paths = AppPaths.resolve(
        root=Path(__file__).resolve().parents[2],
        data_dir=tmp_path / "data",
    )
    hw = make_hardware(has_cuda=False)

    # Not installed.
    monkeypatch.setattr(toolchain_mod, "find_ollama", lambda: None)
    entries = toolchain_mod.detect_toolchain(hw, paths, [])
    ollama = next(e for e in entries if e["id"] == "ollama")
    assert ollama["status"] == "missing"
    assert ollama["install_hint"] and "winget" in ollama["install_hint"]

    # Installed but service not listening -> warn, not missing.
    monkeypatch.setattr(toolchain_mod, "find_ollama", lambda: "C:/Ollama/ollama.exe")
    monkeypatch.setattr(toolchain_mod, "port_in_use", lambda _port, host="127.0.0.1": False)
    entries = toolchain_mod.detect_toolchain(hw, paths, [])
    ollama = next(e for e in entries if e["id"] == "ollama")
    assert ollama["status"] == "warn"
    assert "服务未启动" in ollama["detail"]


# --------------------------------------------------------------------------- ports


def test_find_free_port_skips_already_bound_port() -> None:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    occupied = probe.getsockname()[1]
    try:
        picked = runner_mod.find_free_port(start=max(1024, occupied - 3), limit=8)
        assert picked != occupied
        assert runner_mod.port_in_use(picked) is False
    finally:
        probe.close()


def test_port_in_use_reflects_liveness() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    port = sock.getsockname()[1]
    try:
        assert runner_mod.port_in_use(port) is True
    finally:
        sock.close()
    assert runner_mod.port_in_use(port) is False


# ------------------------------------------------------------- HF mirrors / proxy


def test_hf_endpoint_falls_back_to_env_when_config_invalid(monkeypatch) -> None:
    monkeypatch.setenv("HF_ENDPOINT", "https://hf-mirror.com")
    settings = {"deploy": {"hf_endpoint": "https://evil.example"}}
    assert runner_mod.hf_endpoint_from_settings(settings) == "https://hf-mirror.com"

    monkeypatch.delenv("HF_ENDPOINT", raising=False)
    assert runner_mod.hf_endpoint_from_settings(settings) == "https://huggingface.co"


def test_hf_endpoint_candidates_always_include_alternate() -> None:
    assert runner_mod.hf_endpoint_candidates("https://huggingface.co") == [
        "https://huggingface.co",
        "https://hf-mirror.com",
    ]
    assert runner_mod.hf_endpoint_candidates("https://hf-mirror.com") == [
        "https://hf-mirror.com",
        "https://huggingface.co",
    ]


def test_hf_url_candidates_preserve_query_string() -> None:
    original = "https://huggingface.co/org/repo/resolve/main/model.safetensors?download=1"
    candidates = runner_mod.hf_url_candidates(original, "https://hf-mirror.com")
    assert candidates == [
        "https://hf-mirror.com/org/repo/resolve/main/model.safetensors?download=1",
        original,
    ]


# --------------------------------------------------------- Python interpreter guard


def test_python_for_root_prefers_embedded_interpreter(tmp_path) -> None:
    root = tmp_path / "ComfyUI 中文"
    embedded = root / "python_embeded" / "python.exe"
    embedded.parent.mkdir(parents=True)
    embedded.write_text("")
    assert _python_for_root(root) == str(embedded)


def test_python_for_root_rejects_localaihub_launcher(tmp_path, monkeypatch) -> None:
    root = tmp_path / "ComfyUI"
    root.mkdir()
    launcher = tmp_path / "LocalAIHub.exe"
    launcher.write_text("")
    monkeypatch.setattr(toolchain_mod.shutil, "which", lambda _name: str(launcher))
    monkeypatch.setattr(
        comfyui_mod,
        "system_python",
        lambda: (_ for _ in ()).throw(RuntimeError("no system python")),
    )

    with pytest.raises(DeployError, match="LocalAIHub"):
        _python_for_root(root)


# ------------------------------------------------------------- ComfyUI fallback


def _comfy_ctx(app_paths, settings: dict[str, Any], model: dict[str, Any]) -> DeployContext:
    return DeployContext(
        deployment_id="dep-port",
        model=model,
        paths=app_paths,
        settings=settings,
        options={},
        runner=object(),
        pm=None,
        log=lambda _msg: None,
        progress=lambda _pct, _msg=None: None,
        cancel_event=threading.Event(),
    )


def test_comfyui_fallback_port_is_written_back_to_live_settings(
    app_paths, tmp_path, monkeypatch
) -> None:
    root = tmp_path / "ComfyUI 空格"
    root.mkdir()
    (root / "main.py").write_text("# fake comfy\n", encoding="utf-8")
    adapter = ComfyUIAdapter()
    started: list[int] = []
    monkeypatch.setattr(adapter, "_find_root", lambda _paths, _settings: root)
    monkeypatch.setattr(adapter, "_api_up", lambda _port: False)
    # Preferred 8199 occupied; adapter must pick a free port and write it back.
    monkeypatch.setattr(comfyui_mod, "port_in_use", lambda _port: True)
    monkeypatch.setattr(adapter, "_start_service", lambda _ctx, _root, port: started.append(port) or 777)

    model = {"id": "fake-sdxl", "name": "Fake SDXL", "deploy": {"comfyui": {"workflow": "checkpoint_txt2img"}}}
    settings = {"workbench": {"comfyui_port": 8199}}
    ctx = _comfy_ctx(app_paths, settings, model)

    result = adapter.stage_prepare_runtime(ctx)

    fallback = started[0]
    assert fallback != 8199
    assert ctx.settings["workbench"]["comfyui_port"] == fallback
    assert ctx.stages_data["comfyui_port"] == fallback
    assert str(fallback) in result["detail"]


def test_apply_comfyui_port_coerces_out_of_range() -> None:
    settings: dict[str, Any] = {}
    # Out-of-range ports fall back to the default 8188 rather than clamping.
    apply_comfyui_port(settings, 70000)
    assert settings["workbench"]["comfyui_port"] == 8188
    # ``None`` settings still produce a valid live dict instead of raising.
    relaxed = apply_comfyui_port(None, 80)
    assert relaxed["workbench"]["comfyui_port"] == 8188
    # In-range ports are kept as-is.
    apply_comfyui_port(settings, 8199)
    assert settings["workbench"]["comfyui_port"] == 8199


# --------------------------------------------------------------------- Ollama adapter


def test_find_exe_returns_none_when_only_launcher_present(monkeypatch) -> None:
    launcher = "C:/LocalAIHub.exe"
    monkeypatch.setattr(toolchain_mod.shutil, "which", lambda _name: launcher)
    monkeypatch.setattr(toolchain_mod, "_search_dirs", lambda _tool: None)
    assert OllamaAdapter.find_exe() is None


def test_normalize_model_name_adds_latest_tag() -> None:
    assert _normalize_model_name("gpt-oss") == "gpt-oss:latest"
    assert _normalize_model_name("GPT-OSS:20B") == "gpt-oss:20b"
    assert _normalize_model_name("  ") == ":latest"


def test_ensure_running_port_conflict_error_carries_env_hint(app_paths, monkeypatch) -> None:
    runner = object()
    pm = _FakePM()
    adapter = OllamaAdapter()
    adapter._api_up = lambda _port: False  # type: ignore[method-assign]
    monkeypatch.setattr(ollama_mod, "port_in_use", lambda _port, host="127.0.0.1": True)
    ctx = _ollama_ctx(app_paths, runner, pm)

    with pytest.raises(DeployError, match="占用") as exc_info:
        adapter._ensure_running(ctx, "C:/Ollama/ollama.exe")
    assert "运行环境" in str(exc_info.value)
    assert pm.started == []


class _FakePM:
    def __init__(self) -> None:
        self.started: list[tuple[str, list[str]]] = []

    def start_background(self, key, cmd, *, cwd=None, log_path=None, env=None):
        self.started.append((key, list(cmd)))
        return 54321


def _ollama_ctx(app_paths, runner, pm: _FakePM) -> DeployContext:
    model = {"id": "gpt-oss-20b", "name": "GPT-OSS 20B", "deploy": {"ollama": {"pull": "gpt-oss:20b"}}}
    return DeployContext(
        deployment_id="dep-ollama",
        model=model,
        paths=app_paths,
        settings={},
        options={},
        runner=runner,
        pm=pm,
        log=lambda _msg: None,
        progress=lambda _pct, _msg=None: None,
        cancel_event=threading.Event(),
    )


# ------------------------------------------------------------ first-run onboarding


@pytest.fixture
def cpu_container(app_paths, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda _paths, extra_roots=None: [])
    c = AppContainer(app_paths, hardware=StubHardwareDetector(make_hardware(has_cuda=False)))
    c.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    c.toolchain = lambda refresh=False: [  # type: ignore[method-assign]
        {
            "id": "cuda",
            "name": "NVIDIA CUDA",
            "kind": "driver",
            "status": "missing",
            "version": None,
            "path": None,
            "detail": "未检测到 CUDA GPU",
            "install_hint": "",
            "required_by": [],
        },
        {
            "id": "ollama",
            "name": "Ollama",
            "kind": "runtime",
            "status": "missing",
            "version": None,
            "path": None,
            "detail": "未检测到 Ollama",
            "install_hint": "winget install -e --id Ollama.Ollama",
            "required_by": ["text"],
        },
    ]
    monkeypatch.setattr(c.onboarding, "_detect_extra_tools", lambda _toolchain: [])
    yield c
    c.close()


def test_cpu_only_first_run_does_not_deadlock(cpu_container) -> None:
    report = cpu_container.onboarding.detect(refresh=True)
    assert "environment_notes" in report
    assert any("CPU" in note for note in report["environment_notes"])

    routes = {r["id"]: r for r in cpu_container.onboarding.routes(report)}
    assert routes["text-coding"]["recommended"] is True

    # Plan must complete on an empty CPU-only box and still offer a skip-able text option.
    plan = cpu_container.onboarding.plan("text-coding", detected=report)
    assert plan["components"]
    text = next(c for c in plan["components"] if c["id"] == "text")
    assert text["status"] in {"deploy", "unavailable", "skipped", "manual"}


def test_legacy_state_file_with_dirty_values_coerces_safely(cpu_container) -> None:
    ob = cpu_container.onboarding
    ob.state_file.write_text(
        json.dumps(
            {
                "status": "bogus-status",
                "step": "not-a-number",
                "choices": ["should-be-dict"],
                "deployments": "should-be-list",
                "legacy_extra": {"kept": True},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    state = ob.state()
    assert state["status"] == "not_started"
    assert state["step"] == 0
    assert state["choices"] == {}
    assert state["deployments"] == []
    # Unknown legacy fields do not break the load.
    assert state["should_auto_start"] is True


def test_corrupt_settings_file_is_backed_up_and_defaults_used(tmp_path) -> None:
    from local_ai_hub.lifecycle.services.settings_service import SettingsService

    settings_file = tmp_path / "settings.json"
    settings_file.write_text("{not valid json", encoding="utf-8")

    service = SettingsService(settings_file)
    data = service.get()

    assert data["mode"] in {"simple", "complex"}
    backups = list(tmp_path.glob("settings.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{not valid json"


def test_non_object_settings_file_is_backed_up_and_defaults_used(tmp_path) -> None:
    from local_ai_hub.lifecycle.services.settings_service import SettingsService

    settings_file = tmp_path / "settings.json"
    settings_file.write_text("[1, 2, 3]", encoding="utf-8")

    service = SettingsService(settings_file)
    assert isinstance(service.get(), dict)
    assert len(list(tmp_path.glob("settings.json.corrupt-*"))) == 1
