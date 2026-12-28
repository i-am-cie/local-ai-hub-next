"""v0.20.0 tests: workflow bindings, local TTS/LLM strict probing, scan origins, real ComfyUI root."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.drama.models import DramaValidationError
from local_ai_hub.drama.providers import ProviderRegistry
from local_ai_hub.drama.service import DramaService
from local_ai_hub.lifecycle.services.workbench import WorkbenchService

REAL_COMFY_ROOT = Path(
    os.environ.get("LAH_TEST_COMFYUI_ROOT") or (Path.home() / "ComfyUI" / "ComfyUI_windows_portable" / "ComfyUI")
)


class _WB:
    def __init__(self, status: dict[str, Any]):
        self._status = status

    def comfyui_status(self) -> dict[str, Any]:
        return dict(self._status)

    def list_models(self) -> list[dict[str, Any]]:
        return []


class _Container:
    def __init__(self, status: dict[str, Any]):
        self.workbench = _WB(status)
        self.paths = None


def _service(tmp_path: Path, status: dict[str, Any]) -> DramaService:
    return DramaService(container=_Container(status), data_dir=tmp_path / "data")


def _make_service(status: dict[str, Any]) -> DramaService:
    return _service(Path(tempfile.mkdtemp()), status)


def _loopback_server(payload: dict[str, Any]) -> tuple[ThreadingHTTPServer, int]:
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: Any) -> None:
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


# --------------------------------------------------------------------- bindings
def test_workflow_binding_persists_and_resolves(tmp_path: Path) -> None:
    svc = _service(tmp_path, {"installed": False, "running": False, "root": "", "workflows": [], "models": []})
    registry: ProviderRegistry = svc.providers

    registry.bind_workflow(
        "keyframe",
        {"path": "blueprints/Image to Image (Qwen-Image).json", "origin": "blueprint"},
        name="Qwen 出图蓝图",
    )
    bindings = registry.list_workflow_bindings()
    assert "keyframe" in bindings
    assert bindings["keyframe"]["workflow_ref"]["origin"] == "blueprint"

    pack = registry._pack_for("image", None)
    assert pack is not None
    assert pack["stage"] == "keyframe"
    assert pack["source"] == "discovered"

    registry.unbind_workflow("keyframe")
    assert registry.list_workflow_bindings() == {}


def test_bind_workflow_rejects_empty_ref(tmp_path: Path) -> None:
    svc = _service(tmp_path, {"installed": False, "running": False, "root": "", "workflows": [], "models": []})
    with pytest.raises(DramaValidationError):
        svc.providers.bind_workflow("keyframe", {"path": ""})


# --------------------------------------------------------------------- TTS probe
def test_http_alive_on_loopback_server() -> None:
    httpd, port = _loopback_server({"status": "ok"})
    try:
        assert ProviderRegistry._http_alive(f"http://127.0.0.1:{port}/") is True
        assert ProviderRegistry._http_alive("http://127.0.0.1:59999/") is False
    finally:
        httpd.shutdown()


def test_voice_adapter_reachable_on_loopback(tmp_path: Path) -> None:
    httpd, port = _loopback_server({"voices": []})
    try:
        status = {"installed": False, "running": False, "root": "", "workflows": [], "models": []}
        svc = _service(tmp_path, status)
        svc.providers.register_adapter(
            "voice",
            "loopback-tts",
            {"base_url": f"http://127.0.0.1:{port}", "engine": "openai"},
        )
        voice = svc.capabilities()["voice"]
        assert voice["running"] is True
        assert voice["available"] is True
        assert voice["provider"] == "tts:loopback-tts"
    finally:
        httpd.shutdown()


# --------------------------------------------------------------------- LLM strict
def test_strict_model_id_extraction() -> None:
    extract = ProviderRegistry._strict_model_ids
    assert extract({"data": [{"id": "a"}, {"model": "b"}]}, "openai") == ["a", "b"]
    assert extract({"data": [{"foo": 1}]}, "openai") == []
    assert extract({"models": [{"name": "ollama-1"}]}, "ollama") == ["ollama-1"]
    assert extract({"data": []}, "openai") == []


def test_strict_model_ids_rejects_body_without_model_id() -> None:
    extract = ProviderRegistry._strict_model_ids
    # A 200 body with no recognised model id field must not count as an LLM endpoint.
    assert extract({"data": [{"object": "unknown"}]}, "openai") == []
    assert extract({"models": [{"object": "unknown"}]}, "ollama") == []


# --------------------------------------------------------------------- scan tree
def test_workflow_scan_collects_origins(tmp_path: Path) -> None:
    root = tmp_path / "ComfyUI"
    (root / "user" / "default" / "workflows" / "sun").mkdir(parents=True)
    (root / "user" / "default" / "subgraphs").mkdir(parents=True)
    (root / "blueprints").mkdir(parents=True)
    (root / "custom_nodes" / "ComfyUI-H3-Motion-Context" / "example_workflows").mkdir(parents=True)

    (root / "user" / "default" / "workflows" / "sun" / "local.json").write_text("{}", encoding="utf-8")
    (root / "user" / "default" / "subgraphs" / "panel.subgraph.json").write_text("{}", encoding="utf-8")
    (root / "blueprints" / "SeedVR2 Upscale.json").write_text("{}", encoding="utf-8")
    h3_node = root / "custom_nodes" / "ComfyUI-H3-Motion-Context" / "example_workflows"
    (h3_node / "h3.json").write_text("{}", encoding="utf-8")

    entries = WorkbenchService._comfyui_workflow_files(root)
    origins = {entry["origin"] for entry in entries}
    assert origins == {"user", "subgraph", "blueprint", "custom_node"}
    rels = [entry["rel"] for entry in entries]
    assert any("SeedVR2" in rel for rel in rels)
    assert any("h3.json" in rel for rel in rels)


# --------------------------------------------------------------------- local TTS detect
def test_detect_local_tts_project_without_network(tmp_path: Path, monkeypatch: Any) -> None:
    tts_root = tmp_path / "AItools" / "IndexTTS"
    (tts_root / "indextts").mkdir(parents=True)
    (tts_root / "webui.py").write_text("# webui", encoding="utf-8")
    monkeypatch.setattr(ProviderRegistry, "_tts_base_roots", staticmethod(lambda: [tmp_path / "AItools"]))
    found = ProviderRegistry._detect_local_tts()
    assert len(found) == 1
    assert found[0]["name"] == "IndexTTS"
    assert found[0]["running"] is False
    assert found[0]["start_command"]


# --------------------------------------------------------------------- bind dry-run
def test_bind_absolute_discovered_path_is_stored_root_relative(tmp_path: Path) -> None:
    root = tmp_path / "ComfyUI"
    wf = root / "user" / "default" / "workflows" / "sun" / "flat.json"
    wf.parent.mkdir(parents=True)
    (root / "models").mkdir(parents=True)
    (root / "models" / "model.safetensors").write_bytes(b"stub")
    wf.write_text(
        json.dumps(
            {
                "nodes": [
                    {
                        "id": 1,
                        "type": "CheckpointLoaderSimple",
                        "inputs": [{"name": "ckpt_name", "link": None}],
                        "widgets_values": ["model.safetensors"],
                    },
                    {"id": 2, "type": "SaveImage", "inputs": []},
                ],
                "links": [],
            }
        ),
        encoding="utf-8",
    )
    status = {
        "installed": True,
        "running": False,
        "root": str(root),
        "workflows": [],
        "workflow_entries": [{"rel": "sun/flat.json", "origin": "user", "path": str(wf)}],
        "models": [],
    }
    svc = _service(tmp_path, status)
    bound = svc.bind_workflow("keyframe", {"path": str(wf), "origin": "user"}, name="sun/flat.json")
    assert bound["workflow_ref"]["path"] == "user/default/workflows/sun/flat.json"
    report = svc.validate_workflow_ref("keyframe", {"path": str(wf), "origin": "user"})
    assert report["valid"] is True
    assert report["graph_nodes"] == 2


def test_validate_workflow_ref_reports_dry_run_for_real_file(tmp_path: Path) -> None:
    root = tmp_path / "ComfyUI"
    bp = root / "blueprints"
    bp.mkdir(parents=True)
    (root / "models").mkdir(parents=True)
    (root / "models" / "model.safetensors").write_bytes(b"stub")
    payload = {
        "nodes": [
            {
                "id": 1,
                "type": "CheckpointLoaderSimple",
                "inputs": [{"name": "ckpt_name", "link": None}],
                "widgets_values": ["model.safetensors"],
            },
            {"id": 2, "type": "SaveImage", "inputs": []},
        ],
        "links": [],
    }
    (bp / "demo.json").write_text(json.dumps(payload), encoding="utf-8")
    status = {
        "installed": True,
        "running": False,
        "root": str(root),
        "workflows": [],
        "workflow_entries": [{"rel": "blueprints/demo.json", "origin": "blueprint", "path": str(bp / "demo.json")}],
        "models": [],
    }
    svc = _service(tmp_path, status)
    report = svc.validate_workflow_ref("keyframe", {"path": "blueprints/demo.json", "origin": "blueprint"})
    assert report["graph_nodes"] == 2
    assert report["valid"] is True
    assert report["trial"]["mode"] == "dry-run"
    assert report["trial"]["submitted"] is False


# --------------------------------------------------------------------- real machine
@pytest.mark.skipif(not REAL_COMFY_ROOT.is_dir(), reason="本机 ComfyUI 目录不存在")
def test_real_comfyui_root_scan_and_classification() -> None:
    entries = WorkbenchService._comfyui_workflow_files(REAL_COMFY_ROOT)
    assert entries, "真实 ComfyUI 目录应扫到工作流"
    origins = {entry["origin"] for entry in entries}
    # blueprints 与 user/default/workflows 至少应被覆盖
    assert "blueprint" in origins or "user" in origins

    status = {
        "installed": True,
        "running": False,
        "root": str(REAL_COMFY_ROOT),
        "workflows": [e["rel"] for e in entries],
        "workflow_entries": entries,
        "models": [],
    }
    svc = _make_service(status)
    registry: ProviderRegistry = svc.providers
    by_stage = registry._comfy_workflows_by_stage(status)
    # 真实机器上 H3 视频 / SeedVR2 超分蓝图应被识别到对应阶段
    assert any("H3" in w["rel"] or "MiniMax" in w["rel"] for w in by_stage.get("video", []))
    assert any("SeedVR2" in w["rel"] for w in by_stage.get("upscale", []))
