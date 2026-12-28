"""Simple-mode regression tests: model plaza + workbench task entries.

Simple mode collapses the professional filters and exposes a single primary
action per plaza card; the workbench becomes two task entries (chat / image)
with auto-selected models and no advanced parameter controls. AI 漫剧 has its own
sidebar/home entry, so simple workbench hides the duplicate drama pill/card.
Complex mode keeps the existing controls, covered by ``test_desktop.py``.
"""

from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import (  # noqa: E402
    QComboBox,
    QDoubleSpinBox,
    QLabel,
    QPushButton,
    QSpinBox,
    QWidget,
)

from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402
from local_ai_hub.desktop.pages.simple import (  # noqa: E402
    SimpleDownloadsPage,
    SimpleHomePage,
    SimpleSettingsPage,
    friendly_error,
)
from local_ai_hub.lifecycle.services.settings_service import SettingsService  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    from local_ai_hub.desktop.theme import apply_theme

    app = QApplication.instance() or QApplication(["local-ai-hub-simple-tests"])
    apply_theme(app)
    return app


def wait_until(qapp, predicate, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


def make_window(qapp, service, mode: str = "simple") -> MainWindow:
    SettingsService(service.paths.data_dir / "lifecycle" / "settings.json").set_mode(mode)
    window = MainWindow(service)
    window.show()
    qapp.processEvents()
    return window


def _seed_chat_model(lifecycle) -> None:
    lifecycle.store.upsert_model(
        {
            "uid": "managed:demo-chat",
            "model_id": "demo-chat",
            "name": "Demo Chat",
            "category": "text",
            "source": "managed",
            "runtime": "ollama",
            "runtime_model": "demo-chat:latest",
            "status": "running",
            "endpoint": "http://127.0.0.1:11434",
            "metadata": {"workbench_type": "chat"},
        }
    )


# ------------------------------------------------------------------ plaza
def test_plaza_simple_hides_filters_and_shows_download_button(qapp, service, monkeypatch) -> None:
    window = make_window(qapp, service, mode="simple")
    try:
        window.navigate("model_plaza")
        page = window.pages["model_plaza"]
        assert isinstance(page, SimpleDownloadsPage)
        wait_until(qapp, lambda: page._loaded)

        # No professional filter widgets at all in simple mode.
        assert page.findChildren(QComboBox) == []
        assert page._cards, "简单模式应为模型渲染大卡片"
        refs = next(iter(page._cards.values()))
        btn: QPushButton = refs["button"]
        assert btn.text() == "下载并使用"
        assert refs["progress_row"].isHidden()

        submitted: list[tuple[str, str | None]] = []

        def fake_submit(model_id: str, runtime=None, options=None):
            submitted.append((model_id, runtime))
            return {"id": "dep-simple"}

        monkeypatch.setattr(window.lifecycle.engine, "submit", fake_submit)
        btn.click()
        wait_until(qapp, lambda: submitted)
        assert submitted and submitted[0][1] is None
        assert refs["button"].text() == "正在下载…"
        assert not refs["progress_row"].isHidden()
        # The task is submitted directly, without a technical confirmation dialog.
        assert page._cards
    finally:
        window.close()
        qapp.processEvents()


def test_plaza_simple_installed_model_shows_open_use(qapp, service) -> None:
    window = make_window(qapp, service, mode="simple")
    try:
        window.lifecycle.store.upsert_model(
            {
                "uid": "managed:qwen3-0.6b",
                "model_id": "qwen3-0.6b",
                "name": "Qwen3 0.6B",
                "category": "text",
                "source": "managed",
                "runtime": "ollama",
                "runtime_model": "qwen3:0.6b",
                "status": "running",
                "endpoint": "http://127.0.0.1:11434",
                "metadata": {"workbench_type": "chat"},
            }
        )
        window.navigate("model_plaza")
        page = window.pages["model_plaza"]
        wait_until(qapp, lambda: page._loaded)

        refs = page._cards.get("qwen3-0.6b")
        assert refs is not None
        assert refs["button"].text() == "打开使用"

        nav_calls: list[tuple[str, dict]] = []
        original_navigate = window.navigate
        window.navigate = lambda key, params=None: (  # type: ignore[method-assign]
            nav_calls.append((str(key), dict(params or {}))) or original_navigate(key, params)
        )
        refs["button"].click()
        wait_until(qapp, lambda: nav_calls)
        assert nav_calls[0][0] == "workbench"
        assert nav_calls[0][1].get("model_uid") == "managed:qwen3-0.6b"
    finally:
        window.close()
        qapp.processEvents()


def test_plaza_complex_mode_keeps_professional_filters(qapp, service) -> None:
    window = make_window(qapp, service, mode="complex")
    try:
        window.navigate("model_plaza")
        page = window.pages["model_plaza"]
        wait_until(qapp, lambda: page._loaded)

        assert not isinstance(page, SimpleDownloadsPage)
        assert page._mode == "complex"
        assert page.bar.isVisibleTo(page)
        assert page.search_edit is not None
        assert page.source_combo is not None
        assert page.pick_combo is not None
        assert page.community_btn is not None
    finally:
        window.close()
        qapp.processEvents()


# ------------------------------------------------------------------ workbench
def test_workbench_simple_shows_two_entries_and_hides_duplicate_drama_and_advanced(qapp, service) -> None:
    window = make_window(qapp, service, mode="simple")
    try:
        window.navigate("workbench")
        page = window.pages["workbench"]
        wait_until(qapp, lambda: page._loaded)

        assert page._mode == "simple"
        button_texts = [btn.text() for btn in page.findChildren(QPushButton)]
        assert any("聊天" in t for t in button_texts)
        assert any("画图" in t for t in button_texts)
        # AI 漫剧 already lives in simple sidebar/home; workbench must not duplicate it.
        assert not any("AI 漫剧" in t for t in button_texts)
        texts = [lbl.text() for lbl in page.findChildren(QLabel)]
        assert any("聊天" in t for t in texts)
        assert any("画图" in t for t in texts)
        assert not any("AI 漫剧" in t for t in texts)

        # No model selector combo or advanced parameter controls in simple workbench.
        assert page._model_combo is None
        assert page.findChildren(QComboBox) == []
        assert page.findChildren(QDoubleSpinBox) == []
        assert page.findChildren(QSpinBox) == []
        # ComfyUI runtime details are not surfaced in simple mode.
        assert page._comfy_detail is None
    finally:
        window.close()
        qapp.processEvents()


def test_workbench_simple_chat_auto_selects_model_and_uses_defaults(qapp, service, monkeypatch) -> None:
    window = make_window(qapp, service, mode="simple")
    try:
        _seed_chat_model(window.lifecycle)
        window.navigate("workbench")
        page = window.pages["workbench"]
        wait_until(qapp, lambda: page._loaded and page._models and page._chat_input is not None)

        # The simple workbench lands directly on the chat input with one big send button.
        qapp.processEvents()
        assert page._chat_input.isVisibleTo(page)
        assert page._selected is not None
        assert page._selected.get("uid") == "managed:demo-chat"
        assert page._chat_temperature is None
        assert page._chat_max_tokens is None
        assert page._chat_system is None
        assert page._chat_send is not None and page._chat_send.text() == "发送"

        captured: list[dict] = []

        def fake_run(uid: str, payload: dict):
            captured.append({"uid": uid, "payload": payload})
            return {"text": "你好，这是本地回复。", "metrics": {}}

        monkeypatch.setattr(window.lifecycle.workbench, "run", fake_run)
        page._chat_input.setPlainText("你好，介绍一下自己")
        send_btn = next(b for b in page.findChildren(QPushButton) if b.text() == "发送")
        send_btn.click()
        wait_until(qapp, lambda: captured)

        payload = captured[0]["payload"]
        assert captured[0]["uid"] == "managed:demo-chat"
        assert payload["type"] == "chat"
        assert any(m.get("role") == "user" for m in payload["messages"])
        # No image-generation advanced params leak into a chat request.
        for key in ("width", "height", "steps", "cfg", "seed", "sampler", "scheduler"):
            assert key not in payload
    finally:
        window.close()
        qapp.processEvents()


def test_workbench_simple_has_no_drama_pill_or_card_and_complex_keeps_it(qapp, service) -> None:
    simple_window = make_window(qapp, service, mode="simple")
    try:
        simple_window.navigate("workbench")
        page = simple_window.pages["workbench"]
        wait_until(qapp, lambda: page._loaded)
        assert not any("AI 漫剧" in b.text() for b in page.findChildren(QPushButton))
        assert not any("AI 漫剧" in lbl.text() for lbl in page.findChildren(QLabel))
    finally:
        simple_window.close()
        qapp.processEvents()

    complex_window = make_window(qapp, service, mode="complex")
    try:
        complex_window.navigate("workbench")
        page = complex_window.pages["workbench"]
        wait_until(qapp, lambda: page._loaded)
        assert any("AI 漫剧创作" in lbl.text() for lbl in page.findChildren(QLabel))
    finally:
        cleanup_complex = complex_window
        cleanup_complex.close()
        qapp.processEvents()


def test_workbench_complex_mode_keeps_controls_and_comfyui_card(qapp, service) -> None:
    window = make_window(qapp, service, mode="complex")
    try:
        window.navigate("workbench")
        page = window.pages["workbench"]
        wait_until(qapp, lambda: page._loaded)

        assert page._mode == "complex"
        assert page._model_combo is not None
        assert any("AI 漫剧创作" in lbl.text() for lbl in page.findChildren(QLabel))
        # ComfyUI card parts are retained in complex mode.
        assert page._comfy_enter_btn is not None
    finally:
        window.close()
        qapp.processEvents()


# ------------------------------------------------------------------ v0.15.0 桩用例
class _StubModeSettings:
    def __init__(self, mode: str = "simple") -> None:
        self._mode = mode

    def get(self) -> dict:
        return {"mode": self._mode}


class _StubContainerLight:
    def __init__(self, mode: str = "simple") -> None:
        self.settings = _StubModeSettings(mode)
        self.store = None
        self.engine = None
        self.workbench = None
        self.paths = None


class _StubCtxLight:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.toasts: list[str] = []
        self.close_to_tray = True
        self.tray_values: list[bool] = []
        self.quit_called = False

    def toast(self, message: str, *_a: object, **_k: object) -> None:
        self.toasts.append(str(message))

    def navigate(self, key: str, *_a: object, **_k: object) -> None:
        self.calls.append(key)

    def mark_stale(self, *_a: object, **_k: object) -> None:
        pass

    def close_to_tray_setting(self) -> bool:
        return self.close_to_tray

    def set_close_to_tray_setting(self, value: bool) -> None:
        self.tray_values.append(bool(value))

    def quit_from_tray(self) -> None:
        self.quit_called = True


def _all_texts(page: object) -> list[str]:
    out: list[str] = []
    for label in page.findChildren(QLabel):  # type: ignore[attr-defined]
        out.append(label.text())
    for button in page.findChildren(QPushButton):  # type: ignore[attr-defined]
        out.append(button.text())
    return out


def test_v015_friendly_error_hides_vram_word_and_keeps_next_step() -> None:
    memory = friendly_error("CUDA out of memory")
    assert "内存不够用" in memory
    assert "显存" not in memory
    assert "接着下" in friendly_error("download interrupted .part")
    fallback = friendly_error("boom")
    assert "再试一次" in fallback
    assert "专业模式" not in fallback


def test_v015_home_shows_works_entry_and_guides_to_prepare(qapp) -> None:
    page = SimpleHomePage(_StubContainerLight(), _StubCtxLight())
    try:
        page._available = {"chat": False, "image": False}
        page._render()
        texts = _all_texts(page)
        assert "我的作品" in texts
        assert "查看我的作品" in texts
        assert "还需要先准备画图模型" in texts
        assert "打开新手引导" in texts
        works = [b for b in page.findChildren(QPushButton) if b.text() == "查看我的作品"][0]
        works.click()
        assert page.ctx.calls == ["works"]  # type: ignore[attr-defined]
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_v015_settings_has_quit_feedback_diagnostics_and_tray_switch(qapp) -> None:
    ctx = _StubCtxLight()
    page = SimpleSettingsPage(_StubContainerLight(), ctx)
    try:
        page._render()
        texts = _all_texts(page)
        for label_text in ("退出程序", "问题与建议", "导出诊断信息", "关闭窗口时直接退出程序"):
            assert label_text in texts
        quit_btn = [b for b in page.findChildren(QPushButton) if b.text() == "退出程序"][0]
        quit_btn.click()
        assert ctx.quit_called is True
        page._on_tray_toggled(True)
        assert ctx.tray_values == [False]
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_workbench_simple_not_ready_card_keeps_title_visible_and_compact(qapp, service) -> None:
    """v0.20.1: wrapped title in an HBox collapsed to width 0 and created a tall blank card."""

    from PySide6.QtWidgets import QLabel

    window = make_window(qapp, service, mode="simple")
    try:
        window.lifecycle.store.upsert_model(
            {
                "uid": "local:gguf:demo-stopped",
                "model_id": "demo-stopped",
                "name": "Qwen4-35B-A3B-Uncensored-AD-IQ3_S",
                "category": "text",
                "source": "discovered",
                "runtime": "gguf",
                "runtime_model": "demo-stopped.gguf",
                "status": "available",
                "metadata": {"workbench_type": "chat"},
            }
        )
        window.navigate("workbench")
        page = window.pages["workbench"]
        wait_until(qapp, lambda: page._loaded and bool(page._models))
        wait_until(qapp, lambda: page._chat_form_card is not None if hasattr(page, "_chat_form_card") else True)
        qapp.processEvents()
        mode_cards = [c for c in page.findChildren(QWidget) if c.objectName() == "modeCard"]
        titles = [
            lbl
            for card in mode_cards
            for lbl in card.findChildren(QLabel)
            if lbl.isVisible() and lbl.text().startswith("已安装：")
        ]
        assert titles, "需先准备卡片应显示完整模型标题"
        assert titles[0].width() >= 80
        assert titles[0].height() <= 32
        card = titles[0].parentWidget()
        # Walk up to the Card frame.
        while card is not None and card.objectName() != "modeCard":
            card = card.parentWidget()
        assert card is not None and card.height() <= 160, f"not-ready card is too tall: {card.height()}"
        all_texts = [lbl.text() for lbl in page.findChildren(QLabel) if lbl.isVisible()]
        assert not any("（更换）" in text for text in all_texts)
    finally:
        window.close()
        qapp.processEvents()


def test_workbench_complex_defaults_to_text_runtime_over_comfyui_component(qapp, service, monkeypatch) -> None:
    """v0.20.1: 没有可用模型时，专业工作台回退应优先 gguf 文本模型，不选 ComfyUI 扫描到的放大组件。"""
    rows = [
        {
            "uid": "local:comfyui:upscaler",
            "name": "4x-UltraSharp",
            "workbench_type": "chat",
            "supported": False,
            "runtime": "comfyui",
            "reason": "当前运行时未提供文本对话接口。",
        },
        {
            "uid": "local:gguf:qwen",
            "name": "Qwen4-35B",
            "workbench_type": "chat",
            "supported": False,
            "runtime": "gguf",
            "reason": "该模型是本地权重文件。",
        },
    ]
    window = make_window(qapp, service, mode="complex")
    try:
        monkeypatch.setattr(window.lifecycle.workbench, "list_models", lambda: rows)
        window.navigate("workbench")
        page = window.pages["workbench"]
        wait_until(qapp, lambda: page._loaded)
        assert page._selected_uid == "local:gguf:qwen"
    finally:
        window.close()
        qapp.processEvents()
