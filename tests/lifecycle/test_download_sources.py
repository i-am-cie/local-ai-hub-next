"""Automatic Hugging Face download-source fallback tests (official ↔ hf-mirror)."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from local_ai_hub.lifecycle.deploy.adapters import comfyui as comfyui_mod
from local_ai_hub.lifecycle.deploy.adapters.comfyui import ComfyUIAdapter
from local_ai_hub.lifecycle.deploy.adapters.python_runtime import PythonRuntimeAdapter
from local_ai_hub.lifecycle.deploy.context import DeployContext, DeployError


def _context(app_paths, model: dict, settings: dict, runner=None) -> DeployContext:
    return DeployContext(
        deployment_id="dep-test",
        model=model,
        paths=app_paths,
        settings=settings,
        options={},
        runner=runner or object(),
        pm=None,
        log=lambda _msg: None,
        progress=lambda _pct, _msg=None: None,
        cancel_event=threading.Event(),
    )


def test_comfyui_stage_download_falls_back_to_official_on_mirror_failure(tmp_path, app_paths, monkeypatch) -> None:
    root = tmp_path / "ComfyUI"
    (root / "models").mkdir(parents=True)
    calls: list[str] = []

    def fake_download(url, destination, **kwargs):
        calls.append(str(url))
        if len(calls) == 1:
            raise DeployError("simulated mirror failure: HTTP 502")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"weights")
        return destination

    monkeypatch.setattr(comfyui_mod, "streaming_download", fake_download)
    model = {
        "id": "fake-sdxl",
        "name": "Fake SDXL",
        "deploy": {
            "comfyui": {
                "workflow": "txt2img",
                "files": [
                    {
                        "url": "https://huggingface.co/org/repo/resolve/main/model.safetensors",
                        "target": "checkpoints/model.safetensors",
                        "size_gb": 0.0,
                    }
                ],
            }
        },
    }
    ctx = _context(app_paths, model, {"deploy": {"hf_endpoint": "https://hf-mirror.com"}})
    ctx.stages_data["comfyui_root"] = str(root)
    logs: list[str] = []
    ctx.log = logs.append

    result = ComfyUIAdapter().stage_download(ctx)
    assert result["detail"].endswith("1 个模型文件到 " + str(root / "models"))
    assert calls == [
        "https://hf-mirror.com/org/repo/resolve/main/model.safetensors",
        "https://huggingface.co/org/repo/resolve/main/model.safetensors",
    ]
    assert any("自动切换备用源重试" in line for line in logs)
    assert (root / "models" / "checkpoints" / "model.safetensors").is_file()


class _FakeRunner:
    def __init__(self) -> None:
        self.envs: list[str] = []
        self.calls = 0

    def run(self, cmd, cwd=None, timeout=None, env=None, on_chunk=None, cancel_event=None):
        self.envs.append(str((env or {}).get("HF_ENDPOINT") or ""))
        self.calls += 1
        if self.calls == 1:
            return 1, "", "mirror connection reset"
        return 0, "WEIGHTS_OK", ""


def test_python_runtime_sets_hf_endpoint_and_falls_back(app_paths) -> None:
    model = {
        "id": "fake-3d",
        "name": "Fake 3D",
        "deploy": {
            "python": {
                "repo": "https://example.com/org/fake3d.git",
                "entry": "app.py",
                "weights_repo": "org/fake3d",
                "weights_allow": ["*.safetensors"],
            }
        },
    }
    runner = _FakeRunner()
    ctx = _context(
        app_paths,
        model,
        {"deploy": {"hf_endpoint": "https://hf-mirror.com"}},
        runner=runner,
    )
    model_dir = app_paths.work_dir / "python-models" / "fake-3d"
    (model_dir / "repo" / ".git").mkdir(parents=True)
    logs: list[str] = []
    ctx.log = logs.append

    result = PythonRuntimeAdapter().stage_download(ctx)
    assert "下载完成" in result["detail"]
    assert runner.calls == 2
    assert runner.envs == ["https://hf-mirror.com", "https://huggingface.co"]
    assert any("自动切换备用源重试" in line for line in logs)
    assert (model_dir / "download_weights.py").is_file()

    # When both endpoints fail, the error mentions the last exit code.
    class _AlwaysFailRunner:
        def __init__(self) -> None:
            self.envs: list[str] = []
            self.calls = 0

        def run(self, cmd, cwd=None, timeout=None, env=None, on_chunk=None, cancel_event=None):
            self.envs.append(str((env or {}).get("HF_ENDPOINT") or ""))
            self.calls += 1
            return 7, "", "still failing"

    runner2 = _AlwaysFailRunner()
    ctx2 = _context(
        app_paths,
        model,
        {"deploy": {"hf_endpoint": "https://huggingface.co"}},
        runner=runner2,
    )
    with pytest.raises(DeployError, match="退出码 7"):
        PythonRuntimeAdapter().stage_download(ctx2)
    assert runner2.calls == 2
    assert runner2.envs == ["https://huggingface.co", "https://hf-mirror.com"]


def test_python_runtime_cancel_does_not_retry(app_paths) -> None:
    model = {
        "id": "fake-cancel",
        "name": "Fake Cancel",
        "deploy": {
            "python": {
                "repo": "https://example.com/org/cancel.git",
                "entry": "app.py",
                "weights_repo": "org/cancel",
            }
        },
    }
    cancel = threading.Event()

    class _CancelRunner:
        def __init__(self) -> None:
            self.calls = 0

        def run(self, cmd, **kwargs):
            self.calls += 1
            cancel.set()
            return 130, "", "cancelled"

    runner = _CancelRunner()
    ctx = DeployContext(
        deployment_id="dep-cancel",
        model=model,
        paths=app_paths,
        settings={"deploy": {"hf_endpoint": "https://hf-mirror.com"}},
        options={},
        runner=runner,
        pm=None,
        log=lambda _msg: None,
        progress=lambda _pct, _msg=None: None,
        cancel_event=cancel,
    )
    model_dir = app_paths.work_dir / "python-models" / "fake-cancel"
    (model_dir / "repo" / ".git").mkdir(parents=True)
    from local_ai_hub.lifecycle.deploy.context import DeployCancelled

    with pytest.raises(DeployCancelled):
        PythonRuntimeAdapter().stage_download(ctx)
    assert runner.calls == 1