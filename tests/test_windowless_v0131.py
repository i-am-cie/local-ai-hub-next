"""v0.13.1 regression tests: background subprocesses stay windowless on Windows."""

from __future__ import annotations

import ast
import importlib.util
import io
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_hub import config as app_config
from local_ai_hub import hardware as hw
from local_ai_hub.drama import adapters as drama_adapters
from local_ai_hub.lifecycle.core import hardware as lifecycle_hw
from local_ai_hub.lifecycle.core import toolchain
from local_ai_hub.lifecycle.deploy import envpython
from local_ai_hub.lifecycle.deploy import process_manager as pm_module
from local_ai_hub.lifecycle.deploy import runner as runner_module
from local_ai_hub.lifecycle.deploy.adapters import ollama as ollama_module
from local_ai_hub.lifecycle.deploy.adapters.ollama import OllamaAdapter
from local_ai_hub.lifecycle.deploy.process_manager import ProcessManager
from local_ai_hub.lifecycle.deploy.runner import CommandRunner
from local_ai_hub.lifecycle.services import external_mcp
from local_ai_hub.winproc import (
    CREATE_NEW_PROCESS_GROUP,
    CREATE_NO_WINDOW,
    STARTF_USESHOWWINDOW,
    SW_HIDE,
    hidden_subprocess_kwargs,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DETACHED_PROCESS = 0x00000008


def _assert_hidden(kwargs: dict[str, Any], *, new_group: bool = False) -> None:
    if os.name != "nt":
        if new_group:
            assert kwargs.get("start_new_session") is True
        return
    assert kwargs["creationflags"] & CREATE_NO_WINDOW
    assert not (kwargs["creationflags"] & DETACHED_PROCESS)
    if new_group:
        assert kwargs["creationflags"] & CREATE_NEW_PROCESS_GROUP
    startupinfo = kwargs["startupinfo"]
    assert startupinfo.dwFlags & STARTF_USESHOWWINDOW
    assert startupinfo.wShowWindow == SW_HIDE


def test_winproc_hidden_kwargs_contract() -> None:
    kwargs = hidden_subprocess_kwargs()
    _assert_hidden(kwargs)
    grouped = hidden_subprocess_kwargs(new_process_group=True)
    _assert_hidden(grouped, new_group=True)


def test_hardware_and_python_probes_are_windowless(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, Any]] = []

    def fake_run(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured.append(kwargs)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(hw.subprocess, "run", fake_run)
    hw._run(["nvidia-smi"], timeout=1)
    _assert_hidden(captured[-1])

    monkeypatch.setattr(lifecycle_hw.subprocess, "run", fake_run)
    lifecycle_hw._run_command(["nvidia-smi"], timeout=1)
    _assert_hidden(captured[-1])

    fake_python = Path(sys.executable)

    def fake_probe_run(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured.append(kwargs)
        return SimpleNamespace(returncode=0, stdout=f"{fake_python}\n", stderr="")

    monkeypatch.setattr(app_config.subprocess, "run", fake_probe_run)
    assert app_config._probe_python([str(fake_python)]) == str(fake_python)
    _assert_hidden(captured[-1])


def test_envpython_probes_are_windowless(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: list[dict[str, Any]] = []
    fake_python = tmp_path / "python.exe"
    fake_python.write_text("stub", encoding="utf-8")
    replies = [f"{fake_python}\n", "3.14\n", ""]

    def fake_run(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured.append(kwargs)
        stdout = replies.pop(0) if replies else ""
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(envpython.subprocess, "run", fake_run)
    assert envpython._probe_executable(["python"]) == str(fake_python)
    _assert_hidden(captured[-1])
    assert envpython._version("python") == (3, 14)
    _assert_hidden(captured[-1])
    monkeypatch.setattr(envpython.shutil, "which", lambda name: "py" if name == "py" else None)
    assert envpython._launcher_commands() == [["py", "-3"]]
    _assert_hidden(captured[-1])


def test_command_runner_both_paths_are_windowless(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, Any]] = []

    def fake_run(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured.append(kwargs)
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(runner_module.subprocess, "run", fake_run)
    rc, out, _err = CommandRunner().run(["echo", "hi"])
    assert rc == 0 and out == "ok"
    _assert_hidden(captured[-1])

    class FakeStdout:
        def read(self, _n: int) -> bytes:
            return b""

        def close(self) -> None:
            return None

    class FakePopen:
        pid = 4321

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured.append(kwargs)
            self.stdout = FakeStdout()

        def wait(self) -> int:
            return 0

    monkeypatch.setattr(runner_module.subprocess, "Popen", FakePopen)
    chunks: list[str] = []
    rc, out, _err = CommandRunner().run(["echo", "hi"], on_chunk=chunks.append)
    assert rc == 0 and out == ""
    _assert_hidden(captured[-1])

    class FakeTreeProc:
        pid = 99

        def poll(self) -> None:
            return None

        def kill(self) -> None:
            return None

    monkeypatch.setattr(runner_module.subprocess, "run", fake_run)
    runner_module._terminate_process_tree(FakeTreeProc())  # type: ignore[arg-type]
    _assert_hidden(captured[-1])


def test_process_manager_start_and_stop_are_windowless(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, Any]] = []

    class FakePopen:
        pid = 5678

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured.append(kwargs)

        def wait(self) -> int:
            return 0

        def poll(self) -> int:
            return 0

    monkeypatch.setattr(pm_module.subprocess, "Popen", FakePopen)
    manager = ProcessManager()
    pid = manager.start_background("test", ["python", "-c", "pass"])
    assert pid == 5678
    _assert_hidden(captured[-1], new_group=True)

    def fake_run(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured.append(kwargs)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(pm_module, "psutil", None)
    monkeypatch.setattr(pm_module.subprocess, "run", fake_run)
    monkeypatch.setattr(ProcessManager, "pid_alive", staticmethod(lambda _pid: False))
    assert ProcessManager.stop_pid(5678, timeout=0.1) is True
    _assert_hidden(captured[-1])


def test_ollama_uninstall_uses_hidden_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_run(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(ollama_module.subprocess, "run", fake_run)
    monkeypatch.setattr(OllamaAdapter, "find_exe", lambda self: "C:/fake/ollama.exe")
    adapter = OllamaAdapter()
    result = adapter.uninstall_model({"runtime_model": "llama3"}, {}, None, None)
    assert "已从 Ollama 移除" in result["detail"]
    _assert_hidden(captured)


def test_external_mcp_stdio_is_windowless(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class FakePopen:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured.update(kwargs)
            self.stdout = io.BytesIO()
            self.stderr = io.BytesIO()

    monkeypatch.setattr(external_mcp.subprocess, "Popen", FakePopen)
    session = external_mcp._StdioSession("python", ["-m", "demo"])
    session._start()
    _assert_hidden(captured)


def test_drama_ffmpeg_concat_is_windowless(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setattr(toolchain, "find_ffmpeg", lambda: "C:/fake/bin/ffmpeg.exe")
    monkeypatch.setattr(drama_adapters, "_validate_compose_output", lambda _path: {"decoded": True})

    def fake_run(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured.update(kwargs)
        captured["argv"] = args[0] if args else []
        Path(captured["argv"][-1]).write_bytes(b"final")
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(drama_adapters.subprocess, "run", fake_run)
    provider = drama_adapters.FFmpegComposeProvider(None)
    provider._concat([], tmp_path / "final.mp4")
    _assert_hidden(captured)
    assert captured["check"] is True
    assert captured["argv"][0] == "C:/fake/bin/ffmpeg.exe"


def test_check_catalog_bump_git_helper_is_windowless() -> None:
    path = REPO_ROOT / "scripts" / "check_catalog_bump.py"
    spec = importlib.util.spec_from_file_location("check_catalog_bump_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    kwargs = module._hidden_kwargs()
    if os.name == "nt":
        assert kwargs["creationflags"] & CREATE_NO_WINDOW
        assert kwargs["startupinfo"].dwFlags & STARTF_USESHOWWINDOW
        assert kwargs["startupinfo"].wShowWindow == SW_HIDE


def _iter_source_files() -> list[Path]:
    root = REPO_ROOT / "src" / "local_ai_hub"
    return sorted(p for p in root.rglob("*.py") if p.name != "winproc.py")


def test_source_audit_all_subprocess_calls_use_hidden_helper() -> None:
    """Any future subprocess call added to runtime source must use the helper."""

    allowed_keywords = {"hidden_subprocess_kwargs"}
    errors: list[str] = []
    for path in _iter_source_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(REPO_ROOT).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            attr = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "os"
                and attr in {"system", "popen", "startfile"}
            ):
                errors.append(f"{rel}:{node.lineno}: forbidden os.{attr}")
            if (
                attr == "Popen"
                and isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "subprocess"
                and rel.endswith("lifecycle/deploy/process_manager.py")
            ):
                # Popen(cmd, **kwargs) where kwargs is built via hidden_subprocess_kwargs.
                if "**kwargs" not in ast.unparse(node):
                    errors.append(f"{rel}:{node.lineno}: process_manager Popen missing **kwargs")
                continue
            if attr in {"run", "Popen", "check_output", "call", "check_call"} and isinstance(func, ast.Attribute):
                if not (isinstance(func.value, ast.Name) and func.value.id == "subprocess"):
                    continue
                used_hidden = False
                for kw in node.keywords:
                    if kw.arg in allowed_keywords or (
                        kw.arg is None and "hidden_subprocess_kwargs" in ast.unparse(kw.value)
                    ):
                        used_hidden = True
                    if kw.arg == "shell" and ast.unparse(kw.value) == "True":
                        errors.append(f"{rel}:{node.lineno}: shell=True forbidden")
                if not used_hidden:
                    errors.append(f"{rel}:{node.lineno}: subprocess.{attr} missing hidden_subprocess_kwargs")
            if isinstance(func, ast.Attribute) and attr == "DETACHED_PROCESS":
                errors.append(f"{rel}:{node.lineno}: DETACHED_PROCESS must not be used")
    assert not errors, "\n".join(errors)
