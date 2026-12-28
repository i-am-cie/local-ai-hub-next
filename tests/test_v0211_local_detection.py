"""Regression tests for real-machine AI drama capability detection (v0.21.1)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from local_ai_hub.drama import adapters, workflow_graph
from local_ai_hub.drama.providers import ProviderRegistry
from local_ai_hub.drama.service import DramaService
from local_ai_hub.lifecycle.core import toolchain
from local_ai_hub.lifecycle.deploy import runner
from local_ai_hub.lifecycle.services.workbench import WorkbenchService


def _fake_env(tmp_path: Path, *, running: bool = True) -> dict[str, Any]:
    root = tmp_path / "ComfyUI"
    (root / "models").mkdir(parents=True)
    return {
        "available": True,
        "installed": True,
        "running": running,
        "root": str(root),
        "url": "http://127.0.0.1:8188",
        "endpoint": "http://127.0.0.1:8188",
        "port": 8188,
        "workflow_count": 0,
        "workflows": [],
        "models": [],
        "checkpoint_models": [],
        "model_count": 0,
    }


class _WB:
    def __init__(self, status: dict[str, Any]):
        self._status = status

    def comfyui_status(self) -> dict[str, Any]:
        return dict(self._status)

    def list_models(self) -> list[dict[str, Any]]:
        return [{"id": "qwen4-test", "name": "Qwen4", "runtime": "gguf"}]


class _Settings:
    def __init__(self, data: dict[str, Any]):
        self._data = data

    def get(self) -> dict[str, Any]:
        return dict(self._data)


class _Container:
    def __init__(self, status: dict[str, Any], settings: dict[str, Any] | None = None):
        self.workbench = _WB(status)
        self.paths = None
        self.settings = _Settings(settings or {})


def _service(tmp_path: Path, *, settings: dict[str, Any] | None = None, running: bool = True) -> DramaService:
    return DramaService(
        container=_Container(_fake_env(tmp_path, running=running), settings), data_dir=tmp_path / "data"
    )


def test_comfyui_payload_validation_rejects_plain_200_and_accepts_real_stats(monkeypatch) -> None:
    assert runner.is_comfyui_system_stats({"system": {"comfyui_version": "0.3.50"}, "devices": []}) is True
    assert runner.is_comfyui_system_stats({"status": "ok", "qq": 4310}) is False
    assert runner.is_comfyui_system_stats([1, 2, 3]) is False

    monkeypatch.setattr(runner, "http_request", lambda url, timeout=1.2: (200, b"<html>not comfy</html>"))
    assert runner.is_comfyui_running("http://127.0.0.1:4310") is False

    body = json.dumps({"system": {"comfyui_version": "0.3.50", "os": "nt"}, "devices": []}).encode()
    monkeypatch.setattr(runner, "http_request", lambda url, timeout=1.2: (200, body))
    assert runner.is_comfyui_running("http://127.0.0.1:8188") is True


def test_unrelated_local_port_200_is_not_mistaken_for_comfyui(monkeypatch) -> None:
    monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)
    wb = object.__new__(WorkbenchService)
    monkeypatch.setattr(WorkbenchService, "_candidate_comfyui_ports", staticmethod(lambda port: [8188, 4310]))
    monkeypatch.setattr(
        "local_ai_hub.lifecycle.services.workbench.http_ok",
        lambda url, timeout=1.0: False,
    )
    monkeypatch.setattr(
        "local_ai_hub.lifecycle.services.workbench.is_comfyui_running",
        lambda endpoint, timeout=0.5: False,
    )
    running, _port, endpoint = wb._running_comfyui(8188)
    assert running is False
    assert endpoint == "http://127.0.0.1:8188"


def test_find_comfyui_roots_uses_discovered_portable_layout(tmp_path: Path, monkeypatch) -> None:
    comfy_root = tmp_path / "ComfyUI" / "ComfyUI_windows_portable" / "ComfyUI"
    (comfy_root / "models").mkdir(parents=True)
    (comfy_root / "main.py").write_text("# comfy", encoding="utf-8")
    monkeypatch.delenv("LAH_DISABLE_AUTO_DISCOVERY", raising=False)
    monkeypatch.delenv("LAH_COMFYUI_DIR", raising=False)
    monkeypatch.delenv("COMFYUI_ROOT", raising=False)
    monkeypatch.setenv("LAH_TOOLS_ROOT", str(tmp_path / "no-tools"))
    monkeypatch.setattr(toolchain, "_fixed_drives", lambda: [])
    monkeypatch.setattr("local_ai_hub.scanner.discover_model_roots", lambda: [comfy_root / "models"])
    from local_ai_hub.lifecycle.config import AppPaths

    paths = AppPaths.resolve(data_dir=tmp_path / "data")
    assert toolchain.find_comfyui_roots(paths, []) == [comfy_root]


def test_local_qwen_pack_builds_native_api_graph(monkeypatch) -> None:
    fake_files = {
        ("diffusion_models", "unet"): [
            "qwen-image-edit-2511-Q4_K_M.gguf",
            "qwen_image_2.1_int8_convrot.safetensors",
        ],
        ("text_encoders", "clip"): [
            "qwen3.5_9b_qwen_image_2.1_pe_i2i.int8_convrot.safetensors",
            "qwen3vl_8b_int8_convrot.safetensors",
        ],
        ("vae",): ["qwen_image_2.1_vae_bf16.safetensors"],
    }
    monkeypatch.setattr(
        ProviderRegistry,
        "_local_weight_files",
        classmethod(lambda cls, models_dir, folders: list(fake_files.get(folders, []))),
    )
    pack = ProviderRegistry._local_qwen_image_pack({"root": "C:/ComfyUI"})
    assert pack is not None
    assert pack["models"] == [
        "qwen_image_2.1_int8_convrot.safetensors",
        "qwen3vl_8b_int8_convrot.safetensors",
        "qwen_image_2.1_vae_bf16.safetensors",
    ]
    graph = pack["workflow"]
    assert graph["1"]["class_type"] == "UNETLoader"
    assert graph["2"]["inputs"]["type"] == "qwen_image"
    assert graph["4"]["class_type"] == "ModelSamplingAuraFlow"
    assert graph["7"]["inputs"]["width"] == "{{width}}"
    report = workflow_graph.validate_api_graph(graph)
    assert report["valid"] is True
    assert report["errors"] == []
    assert report["unknown_nodes"] == []


def test_local_qwen_pack_returns_none_without_checkpoint_style_models() -> None:
    # A fake generic checkpoint must not make the Qwen pack claim availability.
    assert ProviderRegistry._local_qwen_image_pack({"root": ""}) is None


def test_fill_template_preserves_integer_inputs() -> None:
    filled = adapters._fill_template(
        {"width": "{{width}}", "text": "雨夜 {{prompt}}", "seed": "{{seed}}"},
        {"width": 960, "prompt": "少女", "seed": 42},
    )
    assert filled["width"] == 960
    assert isinstance(filled["width"], int)
    assert filled["text"] == "雨夜 少女"
    assert filled["seed"] == 42


def test_tts_detected_from_discovered_model_root_parent(tmp_path: Path, monkeypatch) -> None:
    tools = tmp_path / "AItools"
    project = tools / "IndexTTS"
    (project / "indextts").mkdir(parents=True)
    (project / "checkpoints").mkdir()
    (project / "checkpoints" / "config.yaml").write_text("cfg", encoding="utf-8")
    (project / "webui.py").write_text("# webui", encoding="utf-8")
    venv_python = project / ".venv" / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("", encoding="utf-8")
    (tools / "models").mkdir()

    monkeypatch.setattr(ProviderRegistry, "_discovered_model_roots", staticmethod(lambda: [tools / "models"]))
    monkeypatch.setattr(
        ProviderRegistry,
        "_probe_tts_port",
        staticmethod(lambda engine, root: {"running": False, "port": None, "probe_url": ""}),
    )
    found = ProviderRegistry._detect_local_tts()
    index = next((item for item in found if item["engine"] == "IndexTTS"), None)
    assert index is not None
    assert index["path"] == str(project)
    assert index["running"] is False
    cmd = index["start_command"]
    assert ".venv" in cmd and "--model_dir" in cmd and "checkpoints" in cmd


def test_non_chat_categories_are_never_treated_as_text_models(tmp_path: Path, monkeypatch) -> None:
    assert WorkbenchService._workbench_type({"category": "upscale"}) == "upscale"
    assert WorkbenchService._workbench_type({"category": "component"}) == "component"
    assert WorkbenchService._workbench_type({"category": "mystery"}) == "other"
    supported, reason = object.__new__(WorkbenchService).support({"category": "upscale", "runtime": "comfyui"})
    assert supported is False and reason and "超分" in reason

    class _BadWB:
        def comfyui_status(self) -> dict[str, Any]:
            return {}

        def list_models(self) -> list[dict[str, Any]]:
            return [
                {
                    "uid": "up-1",
                    "name": "4x-UltraSharp",
                    "workbench_type": "chat",
                    "supported": False,
                    "status": "running",
                    "endpoint": "http://127.0.0.1:8188",
                    "runtime": "comfyui",
                }
            ]

    container = _Container(_fake_env(tmp_path))
    container.workbench = _BadWB()  # type: ignore[assignment]
    svc = DramaService(container=container, data_dir=tmp_path / "data")
    monkeypatch.setattr(svc.providers, "_detect_endpoint_llm", lambda: None)
    monkeypatch.setattr(svc.providers, "_probe_local_llm", lambda: None)
    assert svc.providers._detect_llm() is None


def test_probe_local_llm_uses_configured_coding_tools_endpoint(tmp_path: Path, monkeypatch) -> None:
    svc = _service(
        tmp_path,
        settings={"coding_tools": {"server_url": "http://127.0.0.1:8081", "api_key": "sk-test"}},
    )
    seen: list[tuple[str, str]] = []

    class _Resp:
        status = 200

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self) -> bytes:
            if "/models" in seen[-1][0] and "8081" in seen[-1][0]:
                return b'{"data":[{"id":"qwen4-35b-a3b"}]}'
            return b"{}"

    def fake_urlopen(req: Any, timeout: float = 0.55) -> _Resp:
        seen.append((req.full_url, str(req.get_header("Authorization") or "")))
        return _Resp()

    monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)
    monkeypatch.setattr("local_ai_hub.drama.providers.urllib.request.urlopen", fake_urlopen)
    entry = svc.providers._probe_local_llm()
    assert entry is not None
    assert entry["name"] == "llama.cpp"
    assert entry["base_url"] == "http://127.0.0.1:8081/v1"
    assert entry["model"] == "qwen4-35b-a3b"
    assert entry["api_key"] == "sk-test"
    assert any(url.endswith(":8081/v1/models") and auth == "Bearer sk-test" for url, auth in seen)
