"""v0.15.1 regression tests: simple mode shows and switches all installed models.

Root cause of the v0.15.0 report ("简单模式下看不到任何模型"): the simple
workbench filtered ``workbench.list_models()`` down to ``supported == True``.
On a machine whose installed models are discovered local files (GGUF without a
loaded server / ComfyUI unet models / LoRA+VAE components), every entry is
``supported == False`` in complex mode too, so simple mode rendered the empty
state even though the store contained 41 models.  These tests pin the fix:
installed models are never hidden, ready ones are still preferred, switching
works for every model, and complex mode rendering is untouched.
"""

from __future__ import annotations

import os
import time
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton  # noqa: E402

from local_ai_hub.desktop.pages.simple import (  # noqa: E402
    SimpleDownloadsPage,
    SimpleHomePage,
    simple_model_advice,
    simple_model_kind,
    simple_model_status_text,
    simple_model_type_label,
)
from local_ai_hub.desktop.pages.workbench import WorkbenchPage  # noqa: E402
from local_ai_hub.lifecycle.config import AppPaths  # noqa: E402
from local_ai_hub.lifecycle.core.catalog import ModelCatalog  # noqa: E402
from local_ai_hub.lifecycle.core.store import ModelStore  # noqa: E402
from local_ai_hub.lifecycle.services.settings_service import SettingsService  # noqa: E402
from local_ai_hub.lifecycle.services.workbench import WorkbenchService  # noqa: E402

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def qapp() -> Any:
    app = QApplication.instance() or QApplication(["local-ai-hub-v0151-tests"])
    return app


def wait_until(qapp: Any, predicate: Any, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


# Installed-but-not-ready models mirroring the reporter's machine: a local GGUF
# weight, ComfyUI unet image models, an upscaler and a LoRA component (the
# service maps unknown categories to workbench_type "chat").
MODELS: list[dict[str, Any]] = [
    {
        "uid": "local:gguf:1",
        "name": "Qwen4-35B-A3B",
        "model_id": "Qwen4-35B-A3B",
        "category": "text",
        "source": "discovered",
        "runtime": "gguf",
        "status": "available",
        "endpoint": None,
        "workbench_type": "chat",
        "supported": False,
        "reason": "该模型是本地权重文件：请先通过 Ollama / llama-server / LM Studio 等服务加载。",
        "defaults": {},
    },
    {
        "uid": "local:gguf:2",
        "name": "Qwen4-8B",
        "model_id": "Qwen4-8B",
        "category": "text",
        "source": "discovered",
        "runtime": "gguf",
        "status": "available",
        "endpoint": None,
        "workbench_type": "chat",
        "supported": False,
        "reason": "该模型是本地权重文件：请先通过 Ollama / llama-server / LM Studio 等服务加载。",
        "defaults": {},
    },
    {
        "uid": "local:comfyui:1",
        "name": "qwen_image_2.1",
        "model_id": "qwen_image_2.1.safetensors",
        "category": "image",
        "source": "discovered",
        "runtime": "comfyui",
        "status": "stopped",
        "endpoint": "http://127.0.0.1:8188",
        "workbench_type": "image",
        "supported": False,
        "reason": "该模型位于 diffusion_models/unet 目录，需要专门的 ComfyUI 工作流模板（高级模式）才能出图。",
        "defaults": {},
    },
    {
        "uid": "local:comfyui:2",
        "name": "qwen-image-edit",
        "model_id": "qwen-image-edit.safetensors",
        "category": "image",
        "source": "discovered",
        "runtime": "comfyui",
        "status": "stopped",
        "endpoint": "http://127.0.0.1:8188",
        "workbench_type": "image",
        "supported": False,
        "reason": "该模型位于 diffusion_models/unet 目录，需要专门的 ComfyUI 工作流模板（高级模式）才能出图。",
        "defaults": {},
    },
    {
        "uid": "local:comfyui:3",
        "name": "4x-UltraSharp",
        "model_id": "4x-UltraSharp.pth",
        "category": "upscale",
        "source": "discovered",
        "runtime": "comfyui",
        "status": "stopped",
        "endpoint": "http://127.0.0.1:8188",
        "workbench_type": "chat",
        "supported": False,
        "reason": "当前运行时未提供文本对话接口。",
        "defaults": {},
    },
    {
        "uid": "local:comfyui:4",
        "name": "some_lora",
        "model_id": "some_lora.safetensors",
        "category": "component",
        "source": "discovered",
        "runtime": "comfyui",
        "status": "stopped",
        "endpoint": "http://127.0.0.1:8188",
        "workbench_type": "chat",
        "supported": False,
        "reason": "当前运行时未提供文本对话接口。",
        "defaults": {},
    },
]


class _StubSettings:
    def get(self) -> dict[str, Any]:
        return {"mode": "simple"}


class _StubWorkbench:
    def __init__(self, models: list[dict[str, Any]] | None = None) -> None:
        self.models = list(models if models is not None else MODELS)
        self.saved: list[tuple[str, str]] = []

    def list_models(self) -> list[dict[str, Any]]:
        return list(self.models)

    def get_simple_choice(self) -> dict[str, str]:
        return {}

    def save_simple_choice(self, task: str, uid: str) -> dict[str, str]:
        self.saved.append((task, uid))
        return {task: uid}

    def list_chat_sessions(self) -> list[dict[str, Any]]:
        return []

    def history(self, limit: int = 30) -> list[dict[str, Any]]:
        return []


class _StubContainer:
    def __init__(self, models: list[dict[str, Any]] | None = None) -> None:
        self.settings = _StubSettings()
        self.workbench = _StubWorkbench(models)
        self.store = None
        self.engine = None
        self.paths = None
        self.onboarding = None


class _StubCtx:
    def __init__(self) -> None:
        self.toasts: list[str] = []
        self.nav_calls: list[tuple[str, Any]] = []

    def toast(self, message: str, *_a: Any, **_k: Any) -> None:
        self.toasts.append(str(message))

    def navigate(self, key: str, params: Any = None, *_a: Any, **_k: Any) -> None:
        self.nav_calls.append((str(key), params))


def _texts(page: Any) -> list[str]:
    out = [lbl.text() for lbl in page.findChildren(QLabel)]
    out += [btn.text() for btn in page.findChildren(QPushButton)]
    return out


# ------------------------------------------------------------------ helpers
def test_simple_model_kind_separates_helpers_from_chat() -> None:
    assert simple_model_kind(MODELS[0]) == "chat"
    assert simple_model_kind(MODELS[2]) == "image"
    assert simple_model_kind(MODELS[4]) == "other"
    assert simple_model_kind(MODELS[5]) == "other"
    assert simple_model_type_label(MODELS[4]) == "组件/其他"
    assert simple_model_status_text(MODELS[0]) == "已安装 · 需先准备"
    assert "还需要先" in simple_model_advice(MODELS[0])
    assert "画图环境" in simple_model_advice(MODELS[2])
    # Simple wording never leaks technical terms.
    for model in MODELS:
        advice = simple_model_advice(model)
        for word in ("GGUF", "ComfyUI", "运行时", "显存"):
            assert word not in advice


# ------------------------------------------------------------------ workbench
def test_simple_workbench_shows_unsupported_installed_models(qapp: Any) -> None:
    container = _StubContainer()
    ctx = _StubCtx()
    page = WorkbenchPage(container, ctx)
    try:
        page._models = list(MODELS)
        page._mode = "simple"
        page._simple_view = "home"
        page._render_all()

        labels = [lbl.text() for lbl in page.findChildren(QLabel)]
        joined = "\n".join(labels)
        # v0.15.0 regression: the empty state must no longer be shown when models exist.
        assert "还没有可用的模型" not in joined
        assert "还没有找到模型" not in joined
        assert "已安装：Qwen4-35B-A3B" in joined
        assert page._selected is not None and page._selected["uid"] == "local:gguf:1"
        # Default chat view stays on the real text model, not on LoRA/VAE components.
        assert page._resolve_simple_model("image")["uid"] == "local:comfyui:1"

        matching, others = page._simple_picker_models("chat")
        assert [m["uid"] for m in matching] == ["local:gguf:1", "local:gguf:2"]
        all_ids = {m["uid"] for m in matching} | {m["uid"] for m in others}
        assert all_ids == {m["uid"] for m in MODELS}
        assert len(others) == 4
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_simple_workbench_switches_between_all_installed_models(qapp: Any) -> None:
    container = _StubContainer()
    ctx = _StubCtx()
    page = WorkbenchPage(container, ctx)
    try:
        page._models = list(MODELS)
        page._mode = "simple"
        page._simple_view = "home"
        page._render_all()

        # Switch to the second chat model: persisted and honoured.
        page._choose_simple_model("local:gguf:2")
        page._render_all()
        assert page._simple_view == "chat"
        assert page._selected is not None and page._selected["uid"] == "local:gguf:2"
        assert ("chat", "local:gguf:2") in container.workbench.saved
        assert page._resolve_simple_model("chat")["uid"] == "local:gguf:2"

        # Switch to an image model: the view follows the model type.
        page._choose_simple_model("local:comfyui:2")
        page._render_all()
        assert page._simple_view == "image"
        assert page._selected is not None and page._selected["uid"] == "local:comfyui:2"
        assert ("image", "local:comfyui:2") in container.workbench.saved
        image_texts = "\n".join(_texts(page))
        assert "qwen-image-edit" in image_texts
        assert "需先准备" in image_texts

        # Every other installed model is still selectable (shown as a detail card).
        page._choose_simple_model("local:comfyui:3")
        page._render_all()
        assert page._simple_view == "detail"
        assert page._selected is not None and page._selected["uid"] == "local:comfyui:3"
        detail_texts = "\n".join(_texts(page))
        assert "4x-UltraSharp" in detail_texts
        assert "组件/其他" in detail_texts

        # Returning to chat keeps the persisted chat choice.
        page._enter_simple_view("chat")
        assert page._selected is not None and page._selected["uid"] == "local:gguf:2"
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_simple_picker_dialog_lists_every_installed_model(qapp: Any, monkeypatch: Any) -> None:
    container = _StubContainer()
    ctx = _StubCtx()
    page = WorkbenchPage(container, ctx)
    try:
        page._models = list(MODELS)
        page._mode = "simple"
        # Do not block on the modal event loop; the dialog content is still built.
        monkeypatch.setattr(QDialog, "exec", lambda _dlg: int(QDialog.DialogCode.Rejected))
        page._pick_simple_model_dialog("chat")
        button_texts = [b.text() for b in page.findChildren(QPushButton)]
        for model in MODELS:
            assert any(model["name"] in text for text in button_texts), model["name"]
        assert len([t for t in button_texts if "已安装 · 需先准备" in t]) == len(MODELS)
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_simple_send_on_not_ready_model_explains_next_step(qapp: Any) -> None:
    container = _StubContainer()
    ctx = _StubCtx()
    page = WorkbenchPage(container, ctx)
    try:
        page._models = list(MODELS)
        page._mode = "simple"
        page._simple_view = "home"
        page._render_all()
        assert page._chat_input is not None
        page._chat_input.setPlainText("你好")
        page._send_chat()
        assert ctx.toasts and "还需要先" in ctx.toasts[-1]
        assert not page._busy
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_complex_workbench_still_renders_selector_with_all_models(qapp: Any) -> None:
    container = _StubContainer()
    ctx = _StubCtx()
    page = WorkbenchPage(container, ctx)
    try:
        page._models = list(MODELS)
        page._mode = "complex"
        page._selected_uid = "local:gguf:1"
        page._selected = MODELS[0]
        page._render_all()
        assert page._model_combo is not None
        # Complex mode keeps the full installed list and marks not-ready entries.
        assert page._model_combo.count() == len(MODELS)
        texts = [page._model_combo.itemText(i) for i in range(page._model_combo.count())]
        assert any("Qwen4-35B-A3B" in t and "未就绪" in t for t in texts)
    finally:
        page.deleteLater()
        qapp.processEvents()


# ------------------------------------------------------------------ service data source
def test_workbench_service_lists_installed_discovered_models_without_dropping(tmp_path: Any) -> None:
    paths = AppPaths.resolve(root=ROOT, data_dir=tmp_path / "data")
    paths.ensure_runtime_dirs()
    store = ModelStore(paths.db_path)
    try:
        store.upsert_model(
            {
                "uid": "local:gguf:live",
                "model_id": "Qwen4-35B-A3B",
                "name": "Qwen4-35B-A3B",
                "category": "text",
                "source": "discovered",
                "runtime": "gguf",
                "runtime_model": "Qwen4-35B-A3B",
                "status": "available",
                "endpoint": None,
                "metadata": {"scanner": "gguf-scan"},
            }
        )
        svc = WorkbenchService(paths, store, SettingsService(paths.settings_file), ModelCatalog(paths.catalog_file))
        items = svc.list_models()
        assert [i["uid"] for i in items] == ["local:gguf:live"]
        assert items[0]["supported"] is False
        assert items[0]["workbench_type"] == "chat"
    finally:
        store.close()


# ------------------------------------------------------------------ home / downloads
def test_simple_home_distinguishes_installed_models_from_missing(qapp: Any) -> None:
    container = _StubContainer()
    ctx = _StubCtx()
    page = SimpleHomePage(container, ctx)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page._loaded and page._models_loaded)
        texts = _texts(page)
        joined = "\n".join(texts)
        assert "已找到本机聊天模型，准备一下就能用" in joined
        assert "已找到本机画图模型，准备一下就能用" in joined
        assert "已找到画图模型，准备一下就能做" in joined
        assert "还需要下载一个聊天模型" not in joined
        assert "还需要下载一个画图模型" not in joined
        prepare_buttons = [b for b in page.findChildren(QPushButton) if b.text() == "去准备"]
        assert len(prepare_buttons) == 3
        prepare_buttons[0].click()
        assert ctx.nav_calls[-1] == ("workbench", {"task": "chat"})
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_simple_downloads_summarizes_all_installed_models(qapp: Any) -> None:
    container = _StubContainer()
    ctx = _StubCtx()
    page = SimpleDownloadsPage(container, ctx)
    page._installed = list(MODELS)
    try:
        page._render({"models": []})
        labels = [lbl.text() for lbl in page.findChildren(QLabel)]
        joined = "\n".join(labels)
        assert "已安装在本机的模型（6 个）" in joined
        assert "聊天 2 个" in joined
        assert "画图 2 个" in joined
        assert "其他 2 个" in joined
        assert "工作台" not in joined
        buttons = [b for b in page.findChildren(QPushButton) if b.text() == "去使用已安装模型"]
        assert buttons
        buttons[0].click()
        assert ctx.nav_calls[-1][0] == "workbench"
    finally:
        page.deleteLater()
        qapp.processEvents()
