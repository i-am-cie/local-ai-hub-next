"""Offscreen tests for the AI 漫剧 simple-mode wizard (PySide6, no real service calls).

简单模式（默认）渲染向导视图：一句话想法 + 选择题材 → 默认参数一键生成 → 进度刷新 →
完成后可继续 / 重新生成；专业模式仍渲染原 DramaPage 全功能页面。
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QPushButton  # noqa: E402

from local_ai_hub.desktop.pages.drama import DramaPage  # noqa: E402
from local_ai_hub.desktop.theme import apply_theme  # noqa: E402
from local_ai_hub.drama import models as drama_models  # noqa: E402
from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths  # noqa: E402
from local_ai_hub.lifecycle.container import AppContainer  # noqa: E402
from local_ai_hub.lifecycle.services import discovery as disc_mod  # noqa: E402

from .lifecycle.test_deploy_engine import StubHardwareDetector  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-drama-wizard-tests"])
    apply_theme(app)
    return app


def wait_until(qapp: QApplication, predicate, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


class FakeCtx:
    def __init__(self) -> None:
        self.navigated: list[str] = []
        self.toasts: list[tuple[str, str]] = []

    def navigate(self, key: str, params: dict | None = None) -> None:
        self.navigated.append(key)

    def toast(self, message: str, tone: str = "info", ms: int = 2400) -> None:
        self.toasts.append((message, tone))

    def confirm(self, title: str, text: str, ok: str = "确定") -> bool:
        return True


@pytest.fixture
def life_paths(tmp_path: Path) -> Any:
    return LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle")


@pytest.fixture
def offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    return home


@pytest.fixture
def container(life_paths: Any, offline: Path) -> AppContainer:
    c = AppContainer(life_paths, hardware=StubHardwareDetector())
    yield c
    c.close()


def _buttons(page: DramaPage) -> list[QPushButton]:
    return list(page.findChildren(QPushButton))


def _button(page: DramaPage, text: str) -> QPushButton | None:
    return next((b for b in _buttons(page) if b.text() == text), None)


def _labels(page: DramaPage) -> list[str]:
    return [w.text() for w in page.findChildren(QLabel)]


def _make_page(container: AppContainer) -> DramaPage:
    return DramaPage(container, FakeCtx())


def test_wizard_renders_form_without_complex_controls(qapp: QApplication, container: AppContainer) -> None:
    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)

        # 向导：想法输入 + 题材选择；未就绪时由准备卡提供唯一主按钮（去准备 / 启动并检测），表单只留预览次按钮
        assert page._wz_idea is not None
        combos = page.findChildren(QComboBox)
        assert combos and combos[0].count() >= 1
        assert _button(page, "去准备") is not None or _button(page, "启动并检测") is not None
        assert _button(page, "先看看预览效果") is not None
        assert _button(page, "去准备环境") is None
        assert _button(page, "一键生成") is None

        # 不暴露复杂配置面板：角色管理 / 镜头表 / 提示词编辑 / 模型参数选择 / ComfyUI 细节均不出现
        labels = _labels(page)
        assert not any("项目设定 / 题材与分镜" in text for text in labels)
        for text in (
            "应用题材并生成分镜",
            "＋ 自定义题材",
            "重新生成提示词",
            "重新生成分镜",
            "新建项目",
            "从模板新建",
        ):
            assert _button(page, text) is None
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_wizard_generates_with_default_params(
    qapp: QApplication, container: AppContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    drama = container.drama
    captured: dict[str, Any] = {}
    orig_create = drama.create_project

    def spy_create(payload: dict[str, Any]) -> dict[str, Any]:
        captured.update(payload or {})
        return orig_create(payload)

    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)

        page._wz_idea.setPlainText("重回被陷害的那一天，她要把债连本带利讨回来")
        combo = page._wz_genre_combo
        idx = combo.findData("urban-reversal")
        assert idx >= 0
        combo.setCurrentIndex(idx)

        # 提交接口走现有 create_project / continue_project，默认参数由服务层兜底
        monkeypatch.setattr(drama, "create_project", spy_create)
        _button(page, "先看看预览效果").click()

        wait_until(qapp, lambda: page._wizard_state == "done")
        wait_until(qapp, lambda: page._progress is not None and int(page._progress.get("percent") or 0) == 100)

        # 默认参数映射：标题留空、1 集、不覆盖风格包 / 模板，其余模型/分辨率/分镜/时长/配音取默认
        assert captured["genre"] == "urban-reversal"
        assert captured["premise"] == "重回被陷害的那一天，她要把债连本带利讨回来"
        assert captured.get("episodes") == 1
        assert "style_pack" not in captured
        assert "template_id" not in captured

        assert page._project_id
        project = drama.get_project(page._project_id)
        assert project["genre"] == "urban-reversal"
        # 已有继续制作任务记录
        assert any(t["kind"] == "continue" for t in drama.list_tasks(page._project_id))
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_simple_mode_omits_whitebox_from_missing_caps(container: AppContainer) -> None:
    page = _make_page(container)
    try:
        page._capabilities = {
            "whitebox": {"available": False, "label": "白模预演"},
            "image": {"available": True, "label": "图像"},
        }
        page._mode = "simple"
        assert all(item["kind"] != "whitebox" for item in page._missing_caps())
        page._mode = "complex"
        assert any(item["kind"] == "whitebox" for item in page._missing_caps())
    finally:
        page.deleteLater()


def test_wizard_skips_whitebox_stage_in_simple_mode(
    qapp: QApplication, container: AppContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    drama = container.drama
    captured: dict[str, Any] = {}
    orig_continue = drama.continue_project

    def spy_continue(project_id: str, **kwargs: Any) -> dict[str, Any]:
        captured["project_id"] = project_id
        captured["kwargs"] = dict(kwargs)
        return orig_continue(project_id, **kwargs)

    monkeypatch.setattr(drama, "continue_project", spy_continue)
    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)
        page._wz_idea.setPlainText("开始制作白模可省略的漫剧")
        combo = page._wz_genre_combo
        combo.setCurrentIndex(combo.findData("urban-reversal"))
        _button(page, "先看看预览效果").click()

        wait_until(qapp, lambda: page._wizard_state == "done")
        wait_until(qapp, lambda: page._progress is not None and int(page._progress.get("percent") or 0) == 100)
        assert captured["kwargs"].get("skip_stages") == ["whitebox"]
        project = drama.get_project(page._project_id)
        shots = [shot for _e, _s, shot in drama_models.iter_shots(project)]
        assert shots
        for shot in shots:
            whitebox = (shot.get("stages") or {}).get("whitebox") or {}
            assert whitebox.get("status") == "skipped"
            assert not whitebox.get("artifact")
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_wizard_done_shows_continue_and_regenerate(qapp: QApplication, container: AppContainer) -> None:
    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)

        page._wz_idea.setPlainText("测试一句话想法")
        combo = page._wz_genre_combo
        combo.setCurrentIndex(combo.findData("urban-reversal"))
        _button(page, "先看看预览效果").click()

        wait_until(qapp, lambda: page._wizard_state == "done")
        wait_until(qapp, lambda: int((page._progress or {}).get("percent") or 0) == 100)

        # 完成后提供「继续生成下一集 / 下一段」和「重新生成」
        continue_btn = _button(page, "继续生成下一集 / 下一段")
        regenerate_btn = _button(page, "重新生成")
        assert continue_btn is not None and regenerate_btn is not None

        # 重新生成 → 回到向导表单
        regenerate_btn.click()
        wait_until(qapp, lambda: page._wizard_state == "form")
        assert page._wz_idea is not None
        assert page._wz_idea.toPlainText() == ""
        assert _button(page, "去准备") is not None or _button(page, "启动并检测") is not None
        assert _button(page, "先看看预览效果") is not None
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_wizard_error_shown_with_retry(
    qapp: QApplication, container: AppContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    drama = container.drama

    def boom(_project_id: str, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("image boom")

    monkeypatch.setattr(drama, "continue_project", boom)

    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)

        page._wz_idea.setPlainText("失败重试用例")
        combo = page._wz_genre_combo
        combo.setCurrentIndex(combo.findData("urban-reversal"))
        _button(page, "先看看预览效果").click()

        wait_until(qapp, lambda: page._wizard_state == "error")
        labels = _labels(page)
        assert any("生成失败" in text for text in labels)
        assert _button(page, "重试") is not None
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_complex_mode_renders_original_page(qapp: QApplication, container: AppContainer) -> None:
    container.settings.set_mode("complex")
    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)

        # 原 DramaPage 全功能页面：新建项目 / 从模板新建等控件保留
        assert _button(page, "新建项目") is not None
        assert _button(page, "从模板新建") is not None
        assert _button(page, "导入项目") is not None
        # 不出现向导主按钮
        assert _button(page, "一键生成") is None
    finally:
        page.deleteLater()
        qapp.processEvents()
