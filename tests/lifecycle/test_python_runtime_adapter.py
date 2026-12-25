"""Unit tests for the generic Python runtime adapter (domain A).

All tests use fake runners / process managers and a temporary data dir:
no real subprocess, network, model download or port binding.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.lifecycle.deploy.adapters.python_runtime import PythonRuntimeAdapter
from local_ai_hub.lifecycle.deploy.context import DeployContext, DeployError
from local_ai_hub.lifecycle.deploy.envpython import PythonCandidate


class FakeRunner:
    """Records commands; returns a fixed return code."""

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
    """Deterministic background process supervisor."""

    def __init__(self, alive: bool = True) -> None:
        self.alive = alive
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
        return 12345

    def is_running(self, key: str) -> bool:
        return self.alive


def _model(spec: dict[str, Any]) -> dict[str, Any]:
    return {"id": "demo-model", "name": "Demo Model", "deploy": {"python": spec}}


def _ctx(
    app_paths,
    model: dict[str, Any],
    runner: FakeRunner,
    pm: FakePM,
    options: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
    logs: list[str] | None = None,
) -> DeployContext:
    def _log(msg: str) -> None:
        if logs is not None:
            logs.append(msg)

    return DeployContext(
        deployment_id="dep-test",
        model=model,
        paths=app_paths,
        settings=settings or {},
        options=options or {},
        runner=runner,
        pm=pm,
        log=_log,
        progress=lambda pct, msg=None: None,
        cancel_event=threading.Event(),
    )


def _patch_candidates(monkeypatch: pytest.MonkeyPatch, candidates: list[PythonCandidate]) -> None:
    import local_ai_hub.lifecycle.deploy.adapters.python_runtime as mod

    monkeypatch.setattr(mod, "discover_python_candidates", lambda settings=None: tuple(candidates))


def _candidate(exe: str, version: tuple[int, int]) -> PythonCandidate:
    return PythonCandidate(exe=exe, version=version, source="path")


# ------------------------------------------------------------- install deps


def test_install_deps_installs_requirements_then_extra_packages(app_paths) -> None:
    runner = FakeRunner()
    pm = FakePM()
    spec = {
        "repo": "https://example.com/repo.git",
        "requirements": "requirements.txt",
        "extra_packages": ["scikit-image"],
        "entry": "python gradio_app.py",
    }
    ctx = _ctx(app_paths, _model(spec), runner, pm)
    repo_dir = app_paths.work_dir / "python-models" / "demo-model" / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "requirements.txt").write_text("torch\n", encoding="utf-8")
    ctx.stages_data["repo_dir"] = str(repo_dir)

    result = PythonRuntimeAdapter().stage_install_deps(ctx)

    assert "2 项" in result["detail"]
    first = runner.commands[0]
    assert "-r" in first and str(repo_dir / "requirements.txt") in first
    assert "--retries" in first and "--timeout" in first
    second = runner.commands[1]
    assert second[1:5] == ["-m", "pip", "install", "--disable-pip-version-check"]
    assert "scikit-image" in second
    assert "--retries" in second and "--timeout" in second


def test_install_deps_installs_extra_packages_when_requirements_missing(app_paths) -> None:
    runner = FakeRunner()
    pm = FakePM()
    spec = {
        "repo": "https://example.com/repo.git",
        "extra_packages": ["scikit-image", "pillow"],
        "entry": "python app.py",
    }
    ctx = _ctx(app_paths, _model(spec), runner, pm)
    repo_dir = app_paths.work_dir / "python-models" / "demo-model" / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    ctx.stages_data["repo_dir"] = str(repo_dir)

    result = PythonRuntimeAdapter().stage_install_deps(ctx)

    assert not any("-r" in cmd for cmd in runner.commands)
    assert "scikit-image" in runner.commands[-1]
    assert "pillow" in runner.commands[-1]
    assert result["detail"]


def test_install_deps_skips_when_nothing_declared(app_paths) -> None:
    runner = FakeRunner()
    pm = FakePM()
    spec = {"repo": "https://example.com/repo.git", "entry": "python app.py"}
    ctx = _ctx(app_paths, _model(spec), runner, pm)
    repo_dir = app_paths.work_dir / "python-models" / "demo-model" / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    ctx.stages_data["repo_dir"] = str(repo_dir)

    result = PythonRuntimeAdapter().stage_install_deps(ctx)

    assert result.get("skipped") is True
    assert runner.commands == []


# ------------------------------------------------------------------- download


def test_partial_clone_directory_is_cleaned_before_reclone(app_paths) -> None:
    runner = FakeRunner()
    pm = FakePM()
    spec = {"repo": "https://example.com/repo.git", "entry": "python app.py"}
    ctx = _ctx(app_paths, _model(spec), runner, pm)
    repo_dir = app_paths.work_dir / "python-models" / "demo-model" / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    leftover = repo_dir / "broken.txt"
    leftover.write_text("partial", encoding="utf-8")

    PythonRuntimeAdapter().stage_download(ctx)

    assert not leftover.exists()  # partial tree removed before retry
    assert any("git" in cmd and "clone" in cmd for cmd in runner.commands)


def test_existing_repo_with_git_skips_clone(app_paths) -> None:
    runner = FakeRunner()
    pm = FakePM()
    spec = {"repo": "https://example.com/repo.git", "entry": "python app.py"}
    ctx = _ctx(app_paths, _model(spec), runner, pm)
    repo_dir = app_paths.work_dir / "python-models" / "demo-model" / "repo"
    (repo_dir / ".git").mkdir(parents=True, exist_ok=True)

    PythonRuntimeAdapter().stage_download(ctx)

    assert runner.commands == []


# ------------------------------------------------------------------ preflight


def test_preflight_rejects_non_deployable_model(app_paths) -> None:
    runner = FakeRunner()
    pm = FakePM()
    spec = {"repo": "https://example.com/repo.git", "deployable": False, "entry": "python -m demo"}
    ctx = _ctx(app_paths, _model(spec), runner, pm)

    with pytest.raises(DeployError, match="Notebook|无可常驻服务入口"):
        PythonRuntimeAdapter().stage_preflight(ctx)


# ------------------------------------------------------- health / exit polling


def _launch(model_dir: Path) -> dict[str, Any]:
    return {
        "venv_py": str(model_dir / "venv" / "Scripts" / "python.exe"),
        "entry": "python gradio_app.py",
        "repo_dir": str(model_dir / "repo"),
        "weights_dir": str(model_dir / "weights"),
        "health_path": "/",
        "model_id": "demo-model",
    }


def test_start_entry_fails_fast_when_process_exits(app_paths, monkeypatch) -> None:
    runner = FakeRunner()
    pm = FakePM(alive=False)
    spec = {"repo": "https://example.com/repo.git", "entry": "python gradio_app.py"}
    ctx = _ctx(app_paths, _model(spec), runner, pm)
    model_dir = app_paths.work_dir / "python-models" / "demo-model"
    model_dir.mkdir(parents=True, exist_ok=True)
    log_path = app_paths.logs_dir / "model-demo-model-7860.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("ModuleNotFoundError: No module named 'skimage'\n", encoding="utf-8")

    import local_ai_hub.lifecycle.deploy.adapters.python_runtime as mod

    monkeypatch.setattr(mod, "http_ok", lambda *a, **k: False)

    with pytest.raises(DeployError, match="进程已退出") as exc:
        PythonRuntimeAdapter()._start_entry(ctx, _launch(model_dir), 7860)

    assert "skimage" in str(exc.value)


def test_start_entry_succeeds_when_health_ok(app_paths, monkeypatch) -> None:
    runner = FakeRunner()
    pm = FakePM(alive=True)
    spec = {"repo": "https://example.com/repo.git", "entry": "python gradio_app.py"}
    ctx = _ctx(app_paths, _model(spec), runner, pm)
    model_dir = app_paths.work_dir / "python-models" / "demo-model"
    model_dir.mkdir(parents=True, exist_ok=True)

    import local_ai_hub.lifecycle.deploy.adapters.python_runtime as mod

    monkeypatch.setattr(mod, "http_ok", lambda *a, **k: True)

    pid = PythonRuntimeAdapter()._start_entry(ctx, _launch(model_dir), 7860)

    assert pid == 12345
    assert pm.started and pm.started[0][0] == "python-model-demo-model-7860"


def test_health_poll_times_out_when_process_stays_alive(app_paths, monkeypatch) -> None:
    pm = FakePM(alive=True)
    model_dir = app_paths.work_dir / "python-models" / "demo-model"
    model_dir.mkdir(parents=True, exist_ok=True)
    log_path = app_paths.logs_dir / "model-demo-model-7860.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    import local_ai_hub.lifecycle.deploy.adapters.python_runtime as mod

    monkeypatch.setattr(mod, "http_ok", lambda *a, **k: False)

    with pytest.raises(DeployError, match="启动超时"):
        mod._wait_health_or_exit(
            pm,
            "python-model-demo-model-7860",
            "http://127.0.0.1:7860/",
            log_path,
            timeout=0.2,
            interval=0.05,
        )


# ------------------------------------------------------- preflight python


def test_preflight_picks_compatible_interpreter(app_paths, monkeypatch) -> None:
    runner = FakeRunner()
    pm = FakePM()
    spec = {
        "repo": "https://example.com/repo.git",
        "entry": "python gradio_app.py",
        "python_min": "3.10",
        "python_max": "3.12",
    }
    _patch_candidates(
        monkeypatch,
        [_candidate("C:/py313/python.exe", (3, 13)), _candidate("C:/py312/python.exe", (3, 12))],
    )
    ctx = _ctx(app_paths, _model(spec), runner, pm)
    result = PythonRuntimeAdapter().stage_preflight(ctx)
    assert ctx.stages_data["base_python"] == "C:/py312/python.exe"
    assert "3.12" in result["detail"]


def test_preflight_rejects_when_no_compatible_interpreter(app_paths, monkeypatch) -> None:
    runner = FakeRunner()
    pm = FakePM()
    spec = {
        "repo": "https://example.com/repo.git",
        "entry": "python gradio_app.py",
        "python_min": "3.10",
        "python_max": "3.10",
        "supported_pythons": ["3.10"],
    }
    _patch_candidates(monkeypatch, [_candidate("C:/py313/python.exe", (3, 13))])
    ctx = _ctx(app_paths, _model(spec), runner, pm)
    with pytest.raises(DeployError, match="3.10"):
        PythonRuntimeAdapter().stage_preflight(ctx)


def test_preflight_rejects_when_no_interpreter_at_all(app_paths, monkeypatch) -> None:
    runner = FakeRunner()
    pm = FakePM()
    spec = {"repo": "https://example.com/repo.git", "entry": "python app.py"}
    _patch_candidates(monkeypatch, [])
    ctx = _ctx(app_paths, _model(spec), runner, pm)
    with pytest.raises(DeployError, match="未找到可用的 Python 解释器"):
        PythonRuntimeAdapter().stage_preflight(ctx)


def test_preflight_warns_on_restricted_model(app_paths, monkeypatch) -> None:
    runner = FakeRunner()
    pm = FakePM()
    spec = {
        "repo": "https://example.com/repo.git",
        "entry": "python app.py",
        "compat_status": "restricted",
        "compat_note": "上游依赖需本地编译，部署可能失败",
    }
    _patch_candidates(monkeypatch, [_candidate("C:/py312/python.exe", (3, 12))])
    logs: list[str] = []
    ctx = _ctx(app_paths, _model(spec), runner, pm, logs=logs)
    PythonRuntimeAdapter().stage_preflight(ctx)
    assert any("兼容提示" in line and "本地编译" in line for line in logs)


# ------------------------------------------------------- prepare runtime


def test_prepare_runtime_failure_is_diagnosable(app_paths, monkeypatch) -> None:
    runner = FakeRunner(rc=1)
    pm = FakePM()
    spec = {"repo": "https://example.com/repo.git", "entry": "python app.py"}
    _patch_candidates(monkeypatch, [_candidate("C:/py312/python.exe", (3, 12))])
    ctx = _ctx(app_paths, _model(spec), runner, pm)
    ctx.stages_data["base_python"] = "C:/py312/python.exe"
    with pytest.raises(DeployError, match="创建 Python 虚拟环境失败"):
        PythonRuntimeAdapter().stage_prepare_runtime(ctx)


# ------------------------------------------------- pip mirror / install failure


def test_pip_uses_configured_mirror_index(app_paths) -> None:
    runner = FakeRunner()
    pm = FakePM()
    spec = {"repo": "https://example.com/repo.git", "extra_packages": ["scikit-image"], "entry": "python app.py"}
    settings = {"deploy": {"pip_index_url": "https://mirror.example.com/pypi/simple"}}
    ctx = _ctx(app_paths, _model(spec), runner, pm, settings=settings)
    repo_dir = app_paths.work_dir / "python-models" / "demo-model" / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    ctx.stages_data["repo_dir"] = str(repo_dir)

    PythonRuntimeAdapter().stage_install_deps(ctx)

    pip_cmd = runner.commands[-1]
    assert "--index-url" in pip_cmd
    assert "https://mirror.example.com/pypi/simple" in pip_cmd


def test_install_failure_appends_compat_note(app_paths) -> None:
    runner = FakeRunner(rc=1)
    pm = FakePM()
    spec = {
        "repo": "https://example.com/repo.git",
        "extra_packages": ["scikit-image"],
        "entry": "python app.py",
        "compat_note": "请检查 CUDA 编译环境与显卡驱动",
    }
    ctx = _ctx(app_paths, _model(spec), runner, pm)
    repo_dir = app_paths.work_dir / "python-models" / "demo-model" / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    ctx.stages_data["repo_dir"] = str(repo_dir)

    with pytest.raises(DeployError, match="CUDA 编译环境"):
        PythonRuntimeAdapter().stage_install_deps(ctx)
