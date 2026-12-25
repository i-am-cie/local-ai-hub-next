"""v0.19.0 tests: real-machine AI drama environment discovery (ComfyUI / models / workflows / TTS)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.drama.providers import ProviderRegistry
from local_ai_hub.drama.service import DramaService
from local_ai_hub.lifecycle.services.workbench import WorkbenchService


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _fake_env(tmp_path: Path, running: bool = False) -> dict[str, Any]:
    root = tmp_path / "ComfyUI"
    wf = root / "user" / "default" / "workflows"
    _write(wf / "sun" / "qwen_资产出图.json", {"nodes": [{"type": "KSampler"}, {"type": "SaveImage"}]})
    _write(
        root / "custom_nodes" / "ComfyUI-H3-Motion-Context" / "example_workflows" / "H3-Motion-Context v0.8 fl2va.json",
        {"nodes": [{"type": "MiniMaxH3"}, {"type": "CLIPLoader"}]},
    )
    _write(wf / "seedvr2_超分.json", {"nodes": [{"type": "SeedVR2"}]})
    (root / "models" / "diffusion_models").mkdir(parents=True)
    for name in ("qwen_image_2.1_int8.safetensors", "minimax_h3_turbo.safetensors", "seedvr2_7b_int8.safetensors"):
        (root / "models" / "diffusion_models" / name).write_bytes(b"x" * 16)
    return {
        "available": True,
        "installed": True,
        "running": running,
        "root": str(root),
        "url": "http://127.0.0.1:8199" if running else "http://127.0.0.1:8188",
        "endpoint": "http://127.0.0.1:8199" if running else "http://127.0.0.1:8188",
        "port": 8199 if running else 8188,
        "workflows_dir": str(wf),
        "workflows": [
            "sun/qwen_资产出图.json",
            "custom_nodes/ComfyUI-H3-Motion-Context/example_workflows/H3-Motion-Context v0.8 fl2va.json",
            "seedvr2_超分.json",
        ],
        "models": [
            "qwen_image_2.1_int8.safetensors",
            "minimax_h3_turbo.safetensors",
            "seedvr2_7b_int8.safetensors",
        ],
        "workflow_count": 3,
        "model_count": 3,
    }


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


def test_installed_but_not_running_is_reported_as_found_not_missing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)
    svc = _service(tmp_path, _fake_env(tmp_path, running=False))
    caps = svc.capabilities()
    image = caps["image"]
    assert image["available"] is False  # honest: service not running yet
    assert image["installed"] is True and image["running"] is False
    assert image["can_autostart"] is True
    assert "已找到本机 ComfyUI" in image["detail"]
    assert "未检测到" not in image["detail"]
    assert "无需重新下载" in image["detail"]
    assert any("qwen" in n for n in image["models_found"])
    assert any("qwen" in w["rel"] for w in image["workflows_found"])
    # H3 video example mentions qwen inside nodes but must stay classified as video only.
    video = caps["video"]
    assert any("H3-Motion-Context" in w["rel"] for w in video["workflows_found"])
    assert not any("H3-Motion" in w["rel"] for w in image["workflows_found"])
    upscale = caps["upscale"]
    assert any("seedvr2" in n for n in upscale["models_found"])
    assert any("seedvr2" in w["rel"] for w in upscale["workflows_found"])


def test_running_instance_uses_detected_port_and_binds_existing_pack(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)
    svc = _service(tmp_path, _fake_env(tmp_path, running=True))
    registry: ProviderRegistry = svc.providers
    caps = registry.capabilities()
    # Running on non-default port (8199) is surfaced; video stage keeps the H3 example listed.
    assert caps["image"]["running"] is True
    assert caps["image"]["url"] == "http://127.0.0.1:8199"
    assert any("H3-Motion" in w["rel"] for w in caps["video"]["workflows_found"])

    monkeypatch.setattr(
        registry,
        "_workflow_packs",
        lambda: [
            {
                "id": "local-image",
                "name": "本机 Qwen 出图",
                "stage": "keyframe",
                "workflow": {"1": {"class_type": "KSampler", "inputs": {}}},
            }
        ],
    )
    registry.invalidate()
    caps2 = registry.capabilities()
    assert caps2["image"]["available"] is True
    assert caps2["image"]["provider"] == "comfyui:local-image"
    assert "8199" in caps2["image"]["detail"]


def test_voice_detects_installed_tts_projects_without_download(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)
    status = {"installed": False, "running": False, "url": "", "root": "", "workflows": [], "models": []}
    svc = _service(tmp_path, status)
    monkeypatch.setattr(
        ProviderRegistry,
        "_detect_local_tts",
        staticmethod(lambda: [{"name": "IndexTTS", "path": "C:/AI/AItools/IndexTTS", "models": "checkpoints"}]),
    )
    voice = svc.capabilities()["voice"]
    assert voice["available"] is False
    assert voice["installed"] is True
    assert voice["local_projects"] == [{"name": "IndexTTS", "path": "C:/AI/AItools/IndexTTS", "models": "checkpoints"}]
    assert "已找到本机配音环境（IndexTTS）" in voice["detail"]
    assert "无需重新下载" in voice["detail"]
    assert "未检测到" not in voice["detail"]


def test_workbench_detects_non_default_running_port(monkeypatch) -> None:
    monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)
    wb = object.__new__(WorkbenchService)
    monkeypatch.setattr(WorkbenchService, "_candidate_comfyui_ports", staticmethod(lambda port: [8188, 9001, 12345]))
    monkeypatch.setattr(
        "local_ai_hub.lifecycle.services.workbench.http_ok",
        lambda url, timeout=1.0: False,
    )
    monkeypatch.setattr(
        "local_ai_hub.lifecycle.services.workbench.is_comfyui_running",
        lambda endpoint, timeout=0.5: endpoint == "http://127.0.0.1:9001",
    )
    running, port, endpoint = wb._running_comfyui(8188)
    assert running is True and port == 9001 and endpoint == "http://127.0.0.1:9001"


def test_classify_workflow_prefers_filename_over_node_contents() -> None:
    payload = {"nodes": [{"type": "QwenImage"}, {"type": "MiniMaxH3"}]}
    assert ProviderRegistry._classify_workflow("custom_nodes/H3-Motion-Context/example_workflows/x.json", payload) == {
        "video"
    }
    assert ProviderRegistry._classify_workflow("sun/qwen_资产出图.json", payload) == {"keyframe"}
    assert "upscale" in ProviderRegistry._classify_workflow("seedvr2_超分.json", {})
    assert "voice" in ProviderRegistry._classify_workflow("indextts_配音.json", {})


def test_simple_prep_card_uses_human_summary_and_one_primary_action(monkeypatch) -> None:
    """Simple-mode prep card: one overview + one line per item + one primary button; jargon only in details."""

    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton

    from local_ai_hub.desktop.pages.drama import DramaPage
    from local_ai_hub.desktop.widgets import Card

    app = QApplication.instance() or QApplication([])
    assert app is not None

    missing = [
        {
            "kind": "llm",
            "label": "文本模型（剧本 / 对白润色）",
            "available": False,
            "installed": False,
            "detail": "未检测到在线的文本模型端点；在「设置」登记。",
        },
        {
            "kind": "image",
            "label": "图像模型（角色设定 / 关键帧）",
            "available": False,
            "installed": True,
            "running": False,
            "can_autostart": True,
            "detail": "ComfyUI 已安装但服务未启动，工作流模板包尚未绑定。",
        },
        {
            "kind": "voice",
            "label": "配音 / 音效",
            "available": False,
            "installed": True,
            "running": False,
            "detail": "已找到本机 TTS 适配器目录，需要绑定端点。",
        },
    ]

    class _FakePage:
        def _missing_caps(self):
            return missing

        def _simple_prep_action(self, _missing):
            return None

    card = Card()
    DramaPage._render_simple_prep(_FakePage(), card)  # type: ignore[arg-type]
    card.show()
    app.processEvents()

    visible_texts: list[str] = []
    for widget in card.findChildren(QLabel):
        if widget.isVisible():
            visible_texts.append(widget.text())
    joined = "\n".join(visible_texts)
    assert "还有 3 项需要准备或启动" in joined
    assert "写故事" in joined and "生成画面" in joined and "配音与音效" in joined
    assert "还需要准备" in joined and "已安装，未启动" in joined and "已安装，服务未启动" in joined
    for jargon in ("ComfyUI", "工作流", "TTS", "适配器", "端点", "绑定", "推理器"):
        assert jargon not in joined

    visible_buttons = [b.text() for b in card.findChildren(QPushButton) if b.isVisible()]
    assert visible_buttons.count("启动并检测") == 1
    assert "查看详情" in visible_buttons
    assert "去准备环境" not in visible_buttons and "先用预览体验一下" not in visible_buttons
    card.close()
