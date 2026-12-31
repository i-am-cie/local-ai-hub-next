"""v0.15.0 简单模式极简首启向导 / 首页 / 下载页 / 设置页回归测试。

这些用例用轻量桩容器与桩上下文，离线驱动页面渲染与动作回调，不启动可见 GUI。
"""

from __future__ import annotations

import os
import time
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

from local_ai_hub.desktop.pages.onboarding import OnboardingPage  # noqa: E402
from local_ai_hub.desktop.pages.simple import (  # noqa: E402
    SimpleDownloadsPage,
    SimpleHomePage,
    SimpleSettingsPage,
    friendly_error,
)


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-v015-tests"])
    return app


def wait_until(qapp: QApplication, predicate: Any, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


# --------------------------------------------------------------------------- stubs
class _StubSettings:
    def __init__(self, mode: str = "simple") -> None:
        self._mode = mode

    def get(self) -> dict[str, Any]:
        return {"mode": self._mode}


class _StubOnboarding:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.plan_components: list[dict[str, Any]] = []
        self.status: list[dict[str, Any]] = []

    def state(self) -> dict[str, Any]:
        return {"steps": [], "purposes": []}

    def detect(self, refresh: bool = False) -> dict[str, Any]:
        return {}

    def plan(self, purpose_ids: list[str] | None = None) -> dict[str, Any]:
        return {"routes": [], "components": list(self.plan_components)}

    def deployment_status(self) -> list[dict[str, Any]]:
        return list(self.status)

    def set_purposes(self, ids: list[str]) -> None:
        self.calls.append(("set_purposes", list(ids)))

    def set_choice(self, component_id: str, option_key: str | None) -> None:
        self.calls.append(("set_choice", (component_id, option_key)))

    def deploy(self, component_id: str | None = None, purpose_ids: list[str] | None = None) -> dict[str, Any]:
        self.calls.append(("deploy", component_id))
        return {"deployed": []}

    def resume_deployments(self, component_id: str | None = None) -> dict[str, Any]:
        self.calls.append(("resume", component_id))
        return {"resumed": [], "errors": []}

    def skip(self) -> None:
        self.calls.append(("skip", None))

    def complete(self, route_id: str | None = None) -> None:
        self.calls.append(("complete", route_id))

    def reset(self) -> None:
        self.calls.append(("reset", None))


class _StubContainer:
    def __init__(self, mode: str = "simple") -> None:
        self.settings = _StubSettings(mode)
        self.onboarding = _StubOnboarding()
        self.store = None
        self.engine = None
        self.workbench = None
        self.paths = None


class _StubCtx:
    def __init__(self) -> None:
        self.navigate_calls: list[Any] = []
        self.toasts: list[str] = []
        self.confirm_result = True
        self.close_to_tray = True
        self.tray_values: list[bool] = []
        self.quit_called = False

    def toast(self, message: str, *_a: Any, **_k: Any) -> None:
        self.toasts.append(str(message))

    def navigate(self, key: str, *_a: Any, **_k: Any) -> None:
        self.navigate_calls.append(key)

    def confirm(self, *_a: Any, **_k: Any) -> bool:
        return self.confirm_result

    def mark_stale(self, *_a: Any, **_k: Any) -> None:
        pass

    def close_to_tray_setting(self) -> bool:
        return self.close_to_tray

    def set_close_to_tray_setting(self, value: bool) -> None:
        self.tray_values.append(bool(value))

    def quit_from_tray(self) -> None:
        self.quit_called = True


def _texts(page: Any) -> list[str]:
    out: list[str] = []
    for label in page.findChildren(QLabel):
        out.append(label.text())
    for button in page.findChildren(QPushButton):
        out.append(button.text())
    return out


def _buttons(page: Any, text: str) -> list[QPushButton]:
    return [b for b in page.findChildren(QPushButton) if b.text() == text]


# --------------------------------------------------------------------------- wizard
def test_simple_wizard_renders_purpose_cards_without_jargon(qapp: QApplication) -> None:
    container = _StubContainer(mode="simple")
    ctx = _StubCtx()
    page = OnboardingPage(container, ctx)
    try:
        page._render()
        texts = _texts(page)
        assert "你想用电脑做什么？" in texts
        assert "文本与写作" in texts
        assert "和 AI 聊天" not in texts
        assert "画一张图" in texts
        assert "做 AI 漫剧" in texts
        assert "一键准备" in texts
        assert "以后再说（跳过）" in texts
        joined = "\n".join(texts)
        for term in ("显存", "ComfyUI", "GGUF", "量化", "端口", "运行时"):
            assert term not in joined, f"简单向导不应出现术语：{term}"
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_complex_wizard_keeps_original_steps(qapp: QApplication) -> None:
    container = _StubContainer(mode="complex")
    ctx = _StubCtx()
    page = OnboardingPage(container, ctx)
    try:
        page._render()
        texts = _texts(page)
        assert "你想用电脑做什么？" not in texts
        assert page._is_simple() is False
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_simple_start_records_purposes_and_deploys(qapp: QApplication) -> None:
    container = _StubContainer(mode="simple")
    ctx = _StubCtx()
    page = OnboardingPage(container, ctx)
    try:
        page._simple_purposes = {"text_code": True, "image": True, "drama": False}
        page._simple_start()
        # v0.24.2: with nothing to deploy the wizard now lands on the simple
        # completion page (Star prompt + 「开始使用」) instead of leaving at once.
        wait_until(qapp, lambda: page._simple_phase == "done")
        calls = container.onboarding.calls
        assert ("set_purposes", ["text_code", "image"]) in calls
        assert any(name == "deploy" for name, _ in calls)
        assert ("complete", None) in calls
        assert ctx.navigate_calls == []
        assert page._simple_phase == "done"
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_simple_start_skips_3d_and_blender_components(qapp: QApplication) -> None:
    container = _StubContainer(mode="simple")
    ctx = _StubCtx()
    container.onboarding.plan_components = [
        {"id": "text", "required": True},
        {"id": "3d", "required": False},
        {"id": "blender", "required": False},
        {"id": "blender_mcp", "required": False},
        {"id": "upscale", "required": False},
    ]
    page = OnboardingPage(container, ctx)
    try:
        page._simple_purposes = {"text_code": False, "image": False, "drama": True}
        page._simple_start()
        wait_until(qapp, lambda: page._simple_phase == "done")
        skipped = {
            payload[0]
            for name, payload in container.onboarding.calls
            if name == "set_choice" and isinstance(payload, tuple) and payload[1] == "skip"
        }
        assert skipped == {"3d", "blender", "blender_mcp"}
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_simple_all_purpose_card_selects_three_and_submits_exact_ids(qapp: QApplication) -> None:
    container = _StubContainer(mode="simple")
    container.onboarding.plan_components = [
        {"id": "text", "required": True},
        {"id": "image", "required": True},
        {"id": "3d", "required": False},
        {"id": "blender", "required": False},
        {"id": "blender_mcp", "required": False},
    ]
    ctx = _StubCtx()
    page = OnboardingPage(container, ctx)
    try:
        page._render()
        # 默认仍只勾选聊天 + 画图，不改变既有首启行为。
        assert page._simple_selected() == ["text_code", "image"]
        assert "我都要做" in _texts(page)
        assert "全部选上" in _texts(page)
        select_all = page.findChild(QPushButton, "selectAllSimpleButton")
        assert select_all is not None and select_all.text() == "全部选上" and select_all.isEnabled()

        select_all.click()
        assert page._simple_selected() == ["text_code", "image", "drama"]
        texts = _texts(page)
        assert "已全部加入" in texts
        assert "已选 3/3 项" in texts
        select_all = page.findChild(QPushButton, "selectAllSimpleButton")
        assert select_all is not None and select_all.text() == "已全部加入" and not select_all.isEnabled()

        _buttons(page, "一键准备")[0].click()
        wait_until(qapp, lambda: page._simple_phase == "done")
        calls = container.onboarding.calls
        purpose_calls = [payload for name, payload in calls if name == "set_purposes"]
        assert purpose_calls == [["text_code", "image", "drama"]]
        assert "all" not in purpose_calls[0]
        assert any(name == "deploy" for name, _ in calls)
        assert ("complete", None) in calls
        skipped = {
            payload[0]
            for name, payload in calls
            if name == "set_choice" and isinstance(payload, tuple) and payload[1] == "skip"
        }
        assert skipped == {"3d", "blender", "blender_mcp"}
        assert page._simple_phase == "done"
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_simple_all_card_can_deselect_and_reselect(qapp: QApplication) -> None:
    container = _StubContainer(mode="simple")
    ctx = _StubCtx()
    page = OnboardingPage(container, ctx)
    try:
        page._render()
        page.findChild(QPushButton, "selectAllSimpleButton").click()
        assert page._simple_selected() == ["text_code", "image", "drama"]

        # 单项卡片仍可取消；取消后大卡恢复「全部选上」，不强制锁定全选。
        drama_btn = page.findChild(QPushButton, "simplePurposeButton_drama")
        assert drama_btn is not None and drama_btn.text() == "已加入"
        drama_btn.click()
        assert page._simple_selected() == ["text_code", "image"]
        assert "全部选上" in _texts(page)
        assert "已全部加入" not in [
            b.text() for b in page.findChildren(QPushButton) if b.objectName() == "selectAllSimpleButton"
        ]
        select_all = page.findChild(QPushButton, "selectAllSimpleButton")
        assert select_all is not None and select_all.isEnabled()

        # 重新点「全部选上」可恢复三项选择。
        select_all.click()
        assert page._simple_selected() == ["text_code", "image", "drama"]
        assert page.findChild(QPushButton, "selectAllSimpleButton").text() == "已全部加入"
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_simple_apply_restores_saved_all_and_reset_returns_to_defaults(qapp: QApplication) -> None:
    container = _StubContainer(mode="simple")
    ctx = _StubCtx()
    page = OnboardingPage(container, ctx)
    try:
        page._apply({"state": {"status": "in_progress", "purposes": ["text_code", "image", "drama"]}})
        page._render()
        assert page._simple_selected() == ["text_code", "image", "drama"]
        assert "已全部加入" in _texts(page)
        assert page.findChild(QPushButton, "selectAllSimpleButton").text() == "已全部加入"

        # 重置后后端 purposes=[]，界面不能残留旧的全选状态。
        page._apply({"state": {"status": "not_started", "purposes": []}})
        page._render()
        assert page._simple_selected() == ["text_code", "image"]
        assert page.findChild(QPushButton, "selectAllSimpleButton").text() == "全部选上"
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_simple_restart_from_done_unsticks_and_runs_again(qapp: QApplication) -> None:
    container = _StubContainer(mode="simple")
    ctx = _StubCtx()
    page = OnboardingPage(container, ctx)
    try:
        page._simple_phase = "done"
        page._simple_busy = True
        page._simple_purposes = {"text_code": True, "image": True, "drama": True}
        page._apply({"state": {"status": "completed", "purposes": ["text_code", "image", "drama"]}})
        page._render()

        page._restart()
        assert ("reset", None) in container.onboarding.calls
        assert page._simple_phase == "purpose"
        assert page._simple_busy is False
        assert page._simple_selected() == ["text_code", "image"]
        wait_until(qapp, lambda: not page._loading and page._loaded)
        texts = _texts(page)
        assert "我都要做" in texts
        assert "全部选上" in texts
        assert page.findChild(QPushButton, "selectAllSimpleButton").isEnabled()

        # 重跑后仍可点「全部选上」并正常提交，不会卡在 done/progress。
        page.findChild(QPushButton, "selectAllSimpleButton").click()
        _buttons(page, "一键准备")[0].click()
        wait_until(qapp, lambda: page._simple_phase == "done")
        purpose_calls = [payload for name, payload in container.onboarding.calls if name == "set_purposes"]
        assert purpose_calls[-1] == ["text_code", "image", "drama"]
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_simple_skip_navigates_home_and_toast(qapp: QApplication) -> None:
    container = _StubContainer(mode="simple")
    ctx = _StubCtx()
    page = OnboardingPage(container, ctx)
    try:
        page._simple_skip()
        assert ctx.navigate_calls == ["dashboard"]
        assert container.onboarding.calls == [("skip", None)]
        assert any("设置" in toast for toast in ctx.toasts)
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_simple_progress_paused_resume_failed_retry_cancelled_restart(qapp: QApplication) -> None:
    container = _StubContainer(mode="simple")
    ctx = _StubCtx()
    page = OnboardingPage(container, ctx)
    try:
        container.onboarding.status = [
            {"component_id": "text", "model_id": "qwen", "model_name": "Qwen", "status": "paused", "progress": 30},
            {
                "component_id": "image",
                "model_id": "sdxl",
                "model_name": "SDXL",
                "status": "failed",
                "progress": 0,
                "error": "network reset",
            },
            {"component_id": "video", "model_id": "wan", "model_name": "Wan", "status": "cancelled", "progress": 10},
        ]
        page._deploy_status = list(container.onboarding.status)
        page._simple_phase = "progress"
        page._render()

        # 暂停 → 继续走 resume_deployments，不重复提交。
        _buttons(page, "继续")[0].click()
        wait_until(qapp, lambda: ("resume", "text") in container.onboarding.calls and not page._simple_busy)
        # 失败 → 重试一次，走 deploy(component_id=...)。
        _buttons(page, "重试一次")[0].click()
        wait_until(qapp, lambda: ("deploy", "image") in container.onboarding.calls and not page._simple_busy)
        # 取消 → 重新开始，走 deploy(component_id=...)。
        _buttons(page, "重新开始")[0].click()
        wait_until(qapp, lambda: ("deploy", "video") in container.onboarding.calls and not page._simple_busy)
        # 暂停续跑没有触发新提交。
        assert all(cid != "text" for name, cid in container.onboarding.calls if name == "deploy")
    finally:
        page.deleteLater()
        qapp.processEvents()


# --------------------------------------------------------------------------- errors
def test_friendly_error_classifications_hide_tech_jargon() -> None:
    assert "网络" in friendly_error("network unreachable")
    assert "空间" in friendly_error("No space left on disk")
    memory = friendly_error("CUDA out of memory")
    assert "内存不够用" in memory
    assert "显存" not in memory
    assert "权限" in friendly_error("Permission denied")
    assert "接着下" in friendly_error("download interrupted, .part kept")
    fallback = friendly_error("boom")
    assert "再试一次" in fallback
    assert "专业模式" not in fallback


# --------------------------------------------------------------------------- home
def test_home_shows_works_entry_and_gates_drama(qapp: QApplication) -> None:
    container = _StubContainer(mode="simple")
    ctx = _StubCtx()
    page = SimpleHomePage(container, ctx)
    try:
        page._available = {"chat": False, "image": False}
        page._render()
        texts = _texts(page)
        assert "我的作品" in texts
        assert "查看我的作品" in texts
        assert "打开新手引导" in texts
        assert "还需要先准备画图模型" in texts
        works_btn = _buttons(page, "查看我的作品")[0]
        works_btn.click()
        assert ctx.navigate_calls == ["works"]
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_home_drama_unlocked_when_image_ready(qapp: QApplication) -> None:
    container = _StubContainer(mode="simple")
    ctx = _StubCtx()
    page = SimpleHomePage(container, ctx)
    try:
        page._available = {"chat": False, "image": True}
        page._render()
        texts = _texts(page)
        assert "可以开始制作" in texts
        assert "开始制作" in texts
        drama_btn = _buttons(page, "开始制作")[0]
        drama_btn.click()
        assert ctx.navigate_calls == ["drama"]
    finally:
        page.deleteLater()
        qapp.processEvents()


# --------------------------------------------------------------------------- downloads
class _StubEngine:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def list_deployments(self, limit: int = 50) -> list[dict[str, Any]]:
        return []

    def submit(self, model_id: str, runtime: Any = None, options: Any = None) -> dict[str, Any]:
        self.calls.append(("submit", model_id))
        return {"id": f"dep-{model_id}"}

    def pause(self, dep_id: str) -> dict[str, Any]:
        self.calls.append(("pause", dep_id))
        return {"id": dep_id}

    def cancel(self, dep_id: str) -> dict[str, Any]:
        self.calls.append(("cancel", dep_id))
        return {"id": dep_id}

    def resume(self, dep_id: str) -> dict[str, Any]:
        self.calls.append(("resume", dep_id))
        return {"id": dep_id}


def test_downloads_shows_plain_progress_and_pause_cancel(qapp: QApplication) -> None:
    container = _StubContainer(mode="simple")
    engine = _StubEngine()
    container.engine = engine
    ctx = _StubCtx()
    page = SimpleDownloadsPage(container, ctx)
    dep = {
        "id": "dep-1",
        "model_id": "demo-image",
        "status": "running",
        "progress": 42,
        "stages": [{"status": "running", "detail": "Demo Image 2.3/5.5 MB · 3.1 MB/s"}],
    }
    page._deployments = [dep]
    payload = {
        "models": [
            {
                "id": "demo-image",
                "name": "Demo Image",
                "category": "image",
                "size_gb": 5.5,
                "supported": True,
                "fit": {"usable": True},
            }
        ]
    }
    try:
        page._render(payload)
        refs = page._cards["demo-image"]
        assert not refs["progress_row"].isHidden()
        progress_text = refs["progress_label"].text()
        assert "42%" in progress_text
        assert "MB/s" in progress_text
        pause_btn = _buttons(page, "暂停")[0]
        cancel_btn = _buttons(page, "取消")[0]
        pause_btn.click()
        cancel_btn.click()
        wait_until(qapp, lambda: ("pause", "dep-1") in engine.calls and ("cancel", "dep-1") in engine.calls)
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_downloads_failed_card_shows_retry(qapp: QApplication) -> None:
    container = _StubContainer(mode="simple")
    engine = _StubEngine()
    container.engine = engine
    ctx = _StubCtx()
    page = SimpleDownloadsPage(container, ctx)
    dep = {
        "id": "dep-2",
        "model_id": "demo-chat",
        "status": "failed",
        "progress": 10,
        "error": "Connection refused",
        "stages": [],
    }
    page._deployments = [dep]
    payload = {
        "models": [
            {
                "id": "demo-chat",
                "name": "Demo Chat",
                "category": "text",
                "size_gb": 3.2,
                "supported": True,
                "fit": {"usable": True},
            }
        ]
    }
    try:
        page._render(payload)
        retry_btn = _buttons(page, "重试")[0]
        retry_btn.click()
        wait_until(qapp, lambda: any(name == "resume" for name, _ in engine.calls))
        status_text = page._cards["demo-chat"]["status_label"].text()
        assert status_text
    finally:
        page.deleteLater()
        qapp.processEvents()


# --------------------------------------------------------------------------- settings
def test_settings_shows_feedback_diagnostics_quit_and_tray_switch(qapp: QApplication) -> None:
    container = _StubContainer(mode="simple")
    ctx = _StubCtx()
    page = SimpleSettingsPage(container, ctx)
    try:
        page._render()
        texts = _texts(page)
        assert "问题与建议" in texts
        assert "导出诊断信息" in texts
        assert "退出程序" in texts
        assert "关闭窗口时直接退出程序" in texts
        assert any("本机运行" in t for t in texts)

        quit_btn = _buttons(page, "退出程序")[0]
        quit_btn.click()
        assert ctx.quit_called is True

        page._on_tray_toggled(True)
        assert ctx.tray_values == [False]
    finally:
        page.deleteLater()
        qapp.processEvents()
