from __future__ import annotations

from pathlib import Path

import pytest

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.services import discovery as disc_mod
from local_ai_hub.lifecycle.services.discovery import DiscoveryService
from .conftest import make_hardware
from .test_deploy_engine import StubHardwareDetector


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])
    for env in ("OLLAMA_MODELS", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        monkeypatch.delenv(env, raising=False)
    return home


def _make_blob(path: Path, size: int = 1_100_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\0" * size)


def _setup_comfy_root(tmp_path: Path) -> Path:
    root = tmp_path / "ComfyUI"
    (root / "models" / "checkpoints").mkdir(parents=True)
    (root / "models" / "diffusion_models").mkdir(parents=True)
    (root / "main.py").write_text("# fake comfy\n", encoding="utf-8")
    _make_blob(root / "models" / "checkpoints" / "sdxl-base-1.0.safetensors")
    _make_blob(root / "models" / "checkpoints" / "wan2.1-t2v-1.3b.safetensors")
    _make_blob(root / "models" / "diffusion_models" / "flux1-dev.safetensors")
    _make_blob(root / "models" / "checkpoints" / "placeholder.safetensors", 100)
    return root


def test_roots_respect_custom_scan_feature_flag(app_paths, tmp_path, fake_home):
    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    try:
        custom = tmp_path / "custom-models"
        custom.mkdir()
        container.settings.update({"scan": {"extra_roots": [str(custom)], "probe_network": False}})
        roots = {r["path"]: r for r in container.discovery.roots()}
        assert str(custom) in roots
        assert roots[str(custom)]["origin"] == "custom-disabled"
        assert roots[str(custom)]["active"] is False
        assert container.discovery.effective_extra_roots() == []

        container.settings.update({"mode": "complex", "features": {"custom_scan_roots": True}})
        roots = {r["path"]: r for r in container.discovery.roots()}
        assert roots[str(custom)]["origin"] == "custom"
        assert roots[str(custom)]["active"] is True
        assert container.discovery.effective_extra_roots() == [str(custom)]
    finally:
        container.close()


def test_scan_discovers_ollama_comfyui_and_model_dirs(app_paths, tmp_path, fake_home, monkeypatch):
    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    try:
        # Ollama manifests on disk (service probe mocked as running with one model)
        manifest_dir = fake_home / ".ollama" / "models" / "manifests" / "registry.ollama.ai" / "library" / "llama3"
        manifest_dir.mkdir(parents=True)
        (manifest_dir / "8b").write_text("{}", encoding="utf-8")
        monkeypatch.setattr(
            disc_mod,
            "http_json",
            lambda url, timeout=1.2: {
                "models": [
                    {
                        "name": "qwen3:8b",
                        "size": 5_200_000_000,
                        "details": {"family": "qwen3", "parameter_size": "8.2B", "quantization_level": "Q4_K_M"},
                    }
                ]
            },
        )
        monkeypatch.setattr(disc_mod, "is_comfyui_running", lambda url, timeout=1.2: False)

        def _no_llamacpp(*args, **kwargs):
            raise OSError("connection refused")

        monkeypatch.setattr(disc_mod, "http_request", _no_llamacpp)

        comfy_root = _setup_comfy_root(tmp_path)
        monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [comfy_root])

        custom = tmp_path / "custom-models"
        (custom / "models--org--minicpm--4b").mkdir(parents=True)
        (custom / "models--org--minicpm--4b" / "config.json").write_text(
            '{"architectures":["Qwen2ForCausalLM"],"model_type":"qwen2"}', encoding="utf-8"
        )
        _make_blob(custom / "models--org--minicpm--4b" / "model.safetensors", 10_000)
        (custom / "sd-demo").mkdir()
        (custom / "sd-demo" / "model_index.json").write_text(
            '{"_class_name":"StableDiffusionPipeline"}', encoding="utf-8"
        )
        (custom / "gguf-only").mkdir()
        _make_blob(custom / "gguf-only" / "tiny.gguf", 10_000)
        _make_blob(custom / "second.gguf", 10_000)

        container.settings.update({"scan": {"extra_roots": [str(custom)], "probe_network": True, "max_depth": 3}})
        # Simple mode: custom roots are ignored.
        summary = container.discovery.scan()
        assert summary["errors"] == []
        names = {item["name"] for item in summary["items"]}
        assert "qwen3:8b" in names and "llama3:8b" in names
        assert "sdxl-base-1.0" in names and "wan2.1-t2v-1.3b" in names and "flux1-dev" in names
        assert "placeholder" not in names  # tiny placeholder files are ignored
        assert "org/minicpm/4b" not in names
        assert summary["removed"] == 0

        by_name = {m["name"]: m for m in container.store.list_models(source="discovered")}
        assert by_name["qwen3:8b"]["status"] == "running"
        assert by_name["qwen3:8b"]["runtime"] == "ollama"
        assert by_name["llama3:8b"]["status"] == "stopped"
        assert by_name["wan2.1-t2v-1.3b"]["category"] == "video"
        assert by_name["sdxl-base-1.0"]["category"] == "image"
        assert by_name["sdxl-base-1.0"]["metadata"]["checkpoint_name"] == "sdxl-base-1.0.safetensors"
        assert by_name["flux1-dev"]["metadata"]["needs_workflow_template"] is True
        assert by_name["qwen3:8b"]["uid"].startswith("local:ollama:")

        # Complex mode + custom_scan_roots: custom model dirs are picked up too.
        container.settings.update({"mode": "complex", "features": {"custom_scan_roots": True}})
        summary2 = container.discovery.scan()
        assert summary2["errors"] == []
        assert summary2["found"] > summary["found"]
        names2 = {item["name"] for item in summary2["items"]}
        assert "org/minicpm/4b" in names2
        assert "sd-demo" in names2 and "tiny" in names2 and "second" in names2
        by_name2 = {m["name"]: m for m in container.store.list_models(source="discovered")}
        assert by_name2["org/minicpm/4b"]["category"] == "text"
        assert by_name2["org/minicpm/4b"]["runtime"] == "huggingface"
        assert by_name2["sd-demo"]["category"] == "image"
        assert by_name2["tiny"]["runtime"] == "gguf" and by_name2["tiny"]["category"] == "text"
        assert by_name2["second"]["runtime"] == "gguf" and by_name2["second"]["category"] == "text"
        # 根直属 GGUF 直接落在 custom 根目录，不依赖子目录记录。
        assert by_name2["second"]["install_path"] == str((custom / "second.gguf"))

        # Removing a model directory and rescanning prunes the stale record.
        for p in (custom / "gguf-only").iterdir():
            p.unlink()
        (custom / "gguf-only").rmdir()
        summary3 = container.discovery.scan()
        assert summary3["removed"] >= 1
        assert "tiny" not in {m["name"] for m in container.store.list_models(source="discovered")}
        assert container.discovery.last_scan()["found"] == summary3["found"]
    finally:
        container.close()


def test_scan_deadline_marks_summary_truncated(app_paths, tmp_path, fake_home, monkeypatch):
    monkeypatch.setenv("LAH_SCAN_DEADLINE_SECONDS", "0")
    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    try:
        summary = container.discovery.scan()
        assert summary["truncated"] is True
    finally:
        container.close()


def test_scan_without_deadline_is_not_truncated(app_paths, tmp_path, fake_home, monkeypatch):
    monkeypatch.delenv("LAH_SCAN_DEADLINE_SECONDS", raising=False)
    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    try:
        summary = container.discovery.scan()
        assert summary["truncated"] is False
    finally:
        container.close()


def test_comfyui_scan_uses_configured_port(app_paths, tmp_path, fake_home, monkeypatch):
    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    try:
        comfy_root = _setup_comfy_root(tmp_path)
        monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [comfy_root])
        probed: list[str] = []

        def fake_is_comfyui(url, timeout=1.2):
            probed.append(url + "/system_stats")
            return url == "http://127.0.0.1:8199"

        monkeypatch.setattr(disc_mod, "is_comfyui_running", fake_is_comfyui)
        container.settings.update({"workbench": {"comfyui_port": 8199}})
        records = container.discovery._scan_comfyui(True, [])
        assert probed == ["http://127.0.0.1:8199/system_stats"]
        assert records
        assert all(record["endpoint"] == "http://127.0.0.1:8199" for record in records)
        assert all(record["port"] == 8199 for record in records)
        assert all(record["status"] == "running" for record in records)
    finally:
        container.close()


def test_classifiers():
    from local_ai_hub.lifecycle.services.discovery import classify_name

    assert classify_name("sdxl-base-1.0.safetensors") == "image"
    assert classify_name("wan2.1-t2v-1.3b.safetensors") == "video"
    assert classify_name("TripoSG.safetensors") == "3d"
    assert classify_name("CosyVoice3-0.5B") == "audio"
    assert classify_name("faster-whisper-medium") == "audio"
    assert classify_name("random-blob.bin") is None


def test_scan_registers_running_llamacpp_server(app_paths, fake_home, monkeypatch):
    """A running OpenAI-compatible llama-server shows up as a runnable text model (P0-3)."""

    home = fake_home
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])
    monkeypatch.setattr(disc_mod, "http_json", lambda url, timeout=1.2: {"models": []})
    monkeypatch.setattr(disc_mod, "is_comfyui_running", lambda url, timeout=1.2: False)
    probed: list[str] = []

    def fake_request(url, method="GET", json_body=None, timeout=10.0, headers=None):
        probed.append(url)
        if url == "http://127.0.0.1:8081/v1/models":
            return 200, b'{"data":[{"id":"qwen4-35b-a3b","owned_by":"llamacpp"}]}'
        raise OSError("connection refused")

    monkeypatch.setattr(disc_mod, "http_request", fake_request)
    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    try:
        container.settings.update({"scan": {"probe_network": True}})
        summary = container.discovery.scan()
        assert summary["errors"] == []
        assert "http://127.0.0.1:8081/v1/models" in probed
        found = {m["uid"]: m for m in container.store.list_models(source="discovered")}
        record = next(m for m in found.values() if m["runtime"] == "llamacpp")
        assert record["name"] == "qwen4-35b-a3b"
        assert record["category"] == "text"
        assert record["status"] == "running"
        assert record["endpoint"] == "http://127.0.0.1:8081"
        assert record["port"] == 8081
        assert record["runtime_model"] == "qwen4-35b-a3b"
        # The discovered llamacpp record is chattable in the workbench.
        models = {m["uid"]: m for m in container.workbench.list_models()}
        assert models[record["uid"]]["supported"] is True
        assert models[record["uid"]]["workbench_type"] == "chat"

        # When the server is down it is not registered.
        monkeypatch.setattr(
            disc_mod,
            "http_request",
            lambda *a, **k: (_ for _ in ()).throw(OSError("connection refused")),
        )
        summary2 = container.discovery.scan()
        assert summary2["errors"] == []
        assert not [m for m in container.store.list_models(source="discovered") if m["runtime"] == "llamacpp"]
    finally:
        container.close()


def test_auto_discovered_roots_and_startup_scan(app_paths, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [("Z:/definitely-missing-root", "default")])
    monkeypatch.delenv("LAH_DISABLE_AUTO_DISCOVERY", raising=False)
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])

    auto_root = tmp_path / "E" / "llm" / "models"
    gguf_dir = auto_root / "Qwen4-35B-A3B-Uncensored-AD-IQ3_S"
    gguf_dir.mkdir(parents=True)
    _make_blob(gguf_dir / "Qwen4-35B-A3B-Uncensored-AD-IQ3_S.gguf", 10_000)
    monkeypatch.setattr("local_ai_hub.scanner.discover_model_roots", lambda: [auto_root])

    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    try:
        container.settings.update({"scan": {"probe_network": False}})
        roots = {r["path"]: r for r in container.discovery.roots()}
        assert str(auto_root) in roots
        assert roots[str(auto_root)]["origin"] == "auto"
        assert roots[str(auto_root)]["active"] is True

        first = container.discovery.startup_scan()
        assert first is not None
        assert first["found"] == 1
        found = container.store.list_models(source="discovered")
        assert len(found) == 1
        assert found[0]["category"] == "text"
        assert found[0]["runtime"] == "gguf"
        # Fresh inventory after the first scan is not scanned again.
        assert container.discovery.startup_scan() is None

        # Disabling auto discovery via env removes the auto root.
        monkeypatch.setenv("LAH_DISABLE_AUTO_DISCOVERY", "1")
        assert str(auto_root) not in {r["path"] for r in container.discovery.roots()}
    finally:
        container.close()
