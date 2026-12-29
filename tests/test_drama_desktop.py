"""Offscreen tests for the AI 漫剧 desktop page (PySide6, no real service calls)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QPushButton  # noqa: E402

from local_ai_hub.config import AppPaths as CoreAppPaths  # noqa: E402
from local_ai_hub.desktop.pages.drama import DramaPage  # noqa: E402
from local_ai_hub.desktop.theme import apply_theme  # noqa: E402
from local_ai_hub.drama import models as drama_models  # noqa: E402
from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths  # noqa: E402
from local_ai_hub.lifecycle.container import AppContainer  # noqa: E402
from local_ai_hub.lifecycle.services import discovery as disc_mod  # noqa: E402
from local_ai_hub.service import HubService  # noqa: E402

from .lifecycle.test_deploy_engine import StubHardwareDetector  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-drama-tests"])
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
    # 旧用例断言的是专业模式全功能页面，夹具固定跑在 complex 模式，避免被默认 simple 向导视图影响。
    c = AppContainer(life_paths, hardware=StubHardwareDetector())
    c.settings.set_mode("complex")
    yield c
    c.close()


def _labels(page: DramaPage) -> list[str]:
    return [w.text() for w in page.findChildren(QLabel)]


def _buttons(page: DramaPage) -> list[QPushButton]:
    return list(page.findChildren(QPushButton))


def _make_page(container: AppContainer) -> DramaPage:
    return DramaPage(container, FakeCtx())


def test_hide_stops_wizard_polling_and_show_resumes(qapp: QApplication, container: AppContainer) -> None:
    page = _make_page(container)
    page._wz_start_polling()
    assert page._wz_timer is not None
    assert page._wz_timer.isActive()

    page.on_hide()
    assert page._hidden is True
    assert not page._wz_timer.isActive()

    page.on_show()
    assert page._hidden is False


def test_empty_library_loads_gracefully(qapp: QApplication, container: AppContainer) -> None:
    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)
        assert any("还没有 AI 漫剧项目" in text for text in _labels(page))
        assert page._projects == []
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_project_renders_cards_stages_and_shots(qapp: QApplication, container: AppContainer) -> None:
    drama = container.drama
    project = drama.create_project(
        {"title": "测试漫剧", "genre": "urban-reversal", "premise": "一场逆袭故事", "episodes": 1}
    )
    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)
        page.select_project(project["id"])
        wait_until(qapp, lambda: page._project is not None)

        labels = _labels(page)
        assert any("测试漫剧" in text for text in labels)
        for label_text in drama_models.STAGE_LABELS.values():
            assert any(label_text in text for text in labels)

        shots = drama_models.shot_total(project)
        shot_buttons = [b for b in _buttons(page) if b.text() == "重跑本镜头"]
        assert len(shot_buttons) == shots

        approve_buttons = [b for b in _buttons(page) if b.text() == "拍板定稿"]
        assert len(approve_buttons) >= 1
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_continue_project_refreshes_progress_tasks_and_logs(qapp: QApplication, container: AppContainer) -> None:
    drama = container.drama
    project = drama.create_project(
        {"title": "续跑漫剧", "genre": "urban-reversal", "premise": "续跑梗概", "episodes": 1}
    )
    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)
        page.select_project(project["id"])
        wait_until(qapp, lambda: page._project is not None)

        page.continue_project()
        wait_until(
            qapp,
            lambda: page._progress is not None and int(page._progress.get("percent") or 0) == 100,
        )
        wait_until(qapp, lambda: len(page._tasks) > 0 and len(page._logs) > 0)

        labels = _labels(page)
        assert any("占位预览" in text for text in labels)
        assert any("总进度 100%" in text for text in labels)

        task = page._tasks[0]
        assert task["kind"] == "continue"
        assert task["status"] in {"succeeded", "partial", "failed"}
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_approve_lead_marks_approved(qapp: QApplication, container: AppContainer) -> None:
    drama = container.drama
    project = drama.create_project(
        {"title": "拍板漫剧", "genre": "urban-reversal", "premise": "拍板梗概", "episodes": 1}
    )
    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)
        page.select_project(project["id"])
        wait_until(qapp, lambda: page._project is not None)

        lead = next(c for c in drama.get_project(project["id"])["characters"] if c["role"] == "lead")
        page.approve_character(lead["id"])

        def _approved() -> bool:
            fresh = next(c for c in drama.get_project(project["id"])["characters"] if c["id"] == lead["id"])
            return fresh["status"] == "approved"

        wait_until(qapp, _approved)
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_run_shot_only_touches_target_shot(qapp: QApplication, container: AppContainer) -> None:
    drama = container.drama
    project = drama.create_project(
        {"title": "单镜头漫剧", "genre": "urban-reversal", "premise": "单镜头梗概", "episodes": 1}
    )
    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)
        page.select_project(project["id"])
        wait_until(qapp, lambda: page._project is not None)

        shots = [(ep, scene, shot) for ep, scene, shot in drama_models.iter_shots(project)]
        target = shots[0][2]
        before = {
            shot["id"]: {
                stage: str((shot.get("stages") or {}).get(stage, {}).get("status") or "pending")
                for stage in drama_models.SHOT_STAGES
            }
            for _ep, _scene, shot in shots
        }

        page.run_shot(target["id"])
        # The task file is rewritten during execution; poll for the matching
        # shot record rather than asserting on a single list_tasks snapshot.
        wait_until(
            qapp,
            lambda: any(t["kind"] == "shot" and t["shot_id"] == target["id"] for t in drama.list_tasks(project["id"])),
        )

        def _target_stage_changed() -> bool:
            fresh = drama.get_project(project["id"])
            fresh_shots = {shot["id"]: shot for _ep, _sc, shot in drama_models.iter_shots(fresh)}
            current = {
                stage: str((fresh_shots[target["id"]].get("stages") or {}).get(stage, {}).get("status") or "pending")
                for stage in before[target["id"]]
            }
            return current != before[target["id"]] or any(s != "pending" for s in current.values())

        # Task record appears before the worker finishes updating the shot stages.
        wait_until(qapp, _target_stage_changed)

        fresh = drama.get_project(project["id"])
        fresh_shots = {shot["id"]: shot for _ep, _sc, shot in drama_models.iter_shots(fresh)}
        for shot_id, stages in before.items():
            current = {
                stage: str((fresh_shots[shot_id].get("stages") or {}).get(stage, {}).get("status") or "pending")
                for stage in drama_models.SHOT_STAGES
            }
            if shot_id == target["id"]:
                assert current != stages or any(s != "pending" for s in current.values())
            else:
                assert current == stages
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_failure_shown_then_rerun_recovers(qapp: QApplication, container: AppContainer) -> None:
    drama = container.drama

    class BoomProvider:
        def execute(self, request: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("image boom")

    project = drama.create_project(
        {"title": "失败漫剧", "genre": "urban-reversal", "premise": "失败梗概", "episodes": 1}
    )
    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)
        page.select_project(project["id"])
        wait_until(qapp, lambda: page._project is not None)

        drama.providers.override("image", BoomProvider())
        drama.continue_project(project["id"], stages=["keyframe"])
        page.reload(quiet=True)

        def _failed() -> bool:
            fresh = drama.get_project(project["id"])
            return any(
                str((shot.get("stages") or {}).get("keyframe", {}).get("status") or "pending") == "failed"
                for _ep, _sc, shot in drama_models.iter_shots(fresh)
            )

        wait_until(qapp, _failed)
        labels = _labels(page)
        assert any("失败" in text for text in labels)

        drama.providers.clear_override("image")
        page.rerun_failed()

        def _recovered() -> bool:
            fresh = drama.get_project(project["id"])
            return all(
                str((shot.get("stages") or {}).get("keyframe", {}).get("status") or "pending") != "failed"
                for _ep, _sc, shot in drama_models.iter_shots(fresh)
            )

        wait_until(qapp, _recovered)
        fresh = drama.get_project(project["id"])
        for _ep, _sc, shot in drama_models.iter_shots(fresh):
            assert shot["status"] in {"preview", "ready", "in_progress", "pending"}
    finally:
        drama.providers.clear_override()
        page.deleteLater()
        qapp.processEvents()


def test_export_project_round_trip(
    qapp: QApplication,
    container: AppContainer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drama = container.drama
    project = drama.create_project(
        {"title": "导出漫剧", "genre": "urban-reversal", "premise": "导出梗概", "episodes": 1}
    )
    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)
        page.select_project(project["id"])
        wait_until(qapp, lambda: page._project is not None)

        target = tmp_path / "exported-project.json"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(target), "JSON"))
        before = len(drama.list_projects())
        page.export_project()
        wait_until(qapp, lambda: target.is_file())

        data = json.loads(target.read_text(encoding="utf-8"))
        assert data["schema"] == drama_models.SCHEMA
        imported = drama.import_project(data)
        assert len(drama.list_projects()) == before + 1
        assert imported["id"] != project["id"]

        checklist = drama.export_checklist(project["id"])
        assert "shots_total" in checklist
        assert "complete" in checklist
        assert "preview_only" in checklist
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_import_project_adds_and_selects(
    qapp: QApplication,
    container: AppContainer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drama = container.drama
    project = drama.create_project(
        {"title": "导入漫剧", "genre": "urban-reversal", "premise": "导入梗概", "episodes": 1}
    )
    pack = drama.export_project(project["id"])
    source = tmp_path / "import-project.json"
    source.write_text(json.dumps(pack, ensure_ascii=False), encoding="utf-8")

    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)

        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(source), "JSON"))
        before = len(drama.list_projects())
        page.import_project()
        wait_until(qapp, lambda: len(drama.list_projects()) == before + 1 and page._project_id)
        assert page._project_id
        imported = next(p for p in drama.list_projects() if p["id"] == page._project_id)
        assert imported["title"] == "导入漫剧"
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_create_project_from_values(qapp: QApplication, container: AppContainer) -> None:
    drama = container.drama
    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)

        created = page.create_project_from_values("新建漫剧", "urban-reversal", premise="新建梗概", episodes=1)
        wait_until(qapp, lambda: any(p["id"] == created["id"] for p in drama.list_projects()))
        labels = _labels(page)
        assert any("新建漫剧" in text for text in labels)
        assert page._project_id == created["id"]
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_template_export_and_import(
    qapp: QApplication,
    container: AppContainer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drama = container.drama
    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)

        exported = tmp_path / "templates.json"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(exported), "JSON"))
        page.export_templates()
        wait_until(qapp, lambda: exported.is_file())
        exported_pack = json.loads(exported.read_text(encoding="utf-8"))
        assert exported_pack["schema"] == drama_models.TEMPLATE_PACK_SCHEMA

        custom_pack = {
            "schema": drama_models.TEMPLATE_PACK_SCHEMA,
            "schema_version": 1,
            "kinds": {"style_packs": [{"id": "usr-test-style", "name": "测试风格包", "positive": "暗色电影感"}]},
        }
        custom_file = tmp_path / "custom-pack.json"
        custom_file.write_text(json.dumps(custom_pack, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(custom_file), "JSON"))
        page.import_templates()
        wait_until(
            qapp,
            lambda: "usr-test-style" in drama.list_templates()["user_template_ids"].get("style_packs", []),
        )
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_navigation_registration_and_window_open(qapp: QApplication, container: AppContainer, tmp_path: Path) -> None:
    from local_ai_hub.desktop.main_window import LEGACY_PAGE_KEYS, NAV_ITEMS, PAGE_MODULES, MainWindow

    assert ("drama", "AI 漫剧", "film") in NAV_ITEMS
    assert PAGE_MODULES["drama"] == ("local_ai_hub.desktop.pages.drama", "DramaPage")
    assert "drama" in LEGACY_PAGE_KEYS

    service = HubService(paths=CoreAppPaths.resolve(tmp_path / "service"))
    window = MainWindow(service, lifecycle=container)
    try:
        window.navigate("drama")
        assert window.current_key == "drama"
        assert window.top_title.text() == "AI 漫剧"
        page = window.pages["drama"]
        assert isinstance(page, DramaPage)
        wait_until(qapp, lambda: page.loaded)
    finally:
        window.close()
        qapp.processEvents()


# --------------------------------------------- v0.11.2：新建简化 / 项目与剧集编辑
class ConfirmCtx(FakeCtx):
    def __init__(self, result: bool = True) -> None:
        super().__init__()
        self.result = result
        self.confirm_calls: list[tuple[str, str, str, bool]] = []

    def confirm(self, title: str, text: str, ok: str = "确定", *, danger: bool = False) -> bool:
        self.confirm_calls.append((title, text, ok, danger))
        return self.result


def test_new_project_dialog_has_no_required_fields(qapp: QApplication, container: AppContainer) -> None:
    from local_ai_hub.desktop.pages.drama import NewProjectDialog

    templates = container.drama.list_templates()["templates"]
    dialog = NewProjectDialog(templates.get("genres") or [], templates.get("project_templates") or [])
    try:
        # 不再有集数字段；该弹窗现在是「从模板新建」次要入口（主入口「新建项目」直接建空白项目）
        assert not hasattr(dialog, "_episode_spin")
        assert dialog.windowTitle() == "从模板新建 AI 漫剧项目"
        values = dialog.values()
        assert values is not None
        assert values["title"] == ""
        assert values["genre"]
        assert "episodes" not in values
        dialog._title_edit.setText("   ")
        dialog._premise_edit.setPlainText("一个梗概")
        values = dialog.values()
        assert values["title"] == "" and values["premise"] == "一个梗概"
    finally:
        dialog.deleteLater()
        qapp.processEvents()


def test_create_project_from_blank_title_without_episodes(qapp: QApplication, container: AppContainer) -> None:
    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)

        created = page.create_project_from_values()
        assert created["title"] == "未命名漫剧"
        assert len(created["episodes"]) == 1
        assert created["editable"] is True
        assert page._project_id == created["id"]
        assert page._current_episode == created["episodes"][0]["id"]
        labels = _labels(page)
        assert any("未命名漫剧" in text for text in labels)
        assert any("标题、题材、梗概、备注与剧集可随时修改" in text for text in labels)

        # 旧调用方式（episodes=0 / 负数）也按 1 集处理，不阻塞
        legacy = page.create_project_from_values("旧参数项目", "urban-reversal", premise="", episodes=0)
        assert legacy["title"] == "旧参数项目" and len(legacy["episodes"]) == 1
        two = page.create_project_from_values("", "urban-reversal", episodes=2)
        assert two["title"] == "未命名漫剧" and len(two["episodes"]) == 2
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_edit_project_dialog_and_page_update(qapp: QApplication, container: AppContainer) -> None:
    from local_ai_hub.desktop.pages.drama import EditProjectDialog

    drama = container.drama
    project = drama.create_project({"title": "待改项目", "genre": "urban-reversal", "premise": "旧梗概"})
    genres = drama.list_templates()["templates"].get("genres") or []
    dialog = EditProjectDialog(project, genres)
    try:
        assert dialog._title_edit.text() == "待改项目"
        assert dialog._premise_edit.toPlainText() == "旧梗概"
        dialog._title_edit.setText("改名后的项目")
        idx = dialog._genre_combo.findData("suspense-reversal")
        assert idx >= 0
        dialog._genre_combo.setCurrentIndex(idx)
        dialog._premise_edit.setPlainText("新梗概")
        dialog._notes_edit.setPlainText("备注：参考冷色悬疑")
        values = dialog.values()
    finally:
        dialog.deleteLater()
        qapp.processEvents()
    assert values == {
        "title": "改名后的项目",
        "genre": "suspense-reversal",
        "premise": "新梗概",
        "notes": "备注：参考冷色悬疑",
    }

    page = _make_page(container)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)
        page.select_project(project["id"])
        wait_until(qapp, lambda: page._project is not None)

        updated = page.edit_project_info(**values)
        assert updated is not None
        fresh = drama.get_project(project["id"])
        assert fresh["title"] == "改名后的项目"
        assert fresh["genre"] == "suspense-reversal"
        assert fresh["logline"] == "新梗概" and fresh["synopsis"] == "新梗概"
        assert fresh["notes"] == "备注：参考冷色悬疑"
        labels = _labels(page)
        assert any("改名后的项目" in text for text in labels)
        assert any("备注：参考冷色悬疑" in text for text in labels)
        assert any("编辑信息" in b.text() for b in _buttons(page))

        # 清空标题 / 梗概 / 备注 → 回落稳定默认名并保存
        page.edit_project_info(title="  ", premise="", notes="")
        fresh = drama.get_project(project["id"])
        assert fresh["title"] == "未命名漫剧"
        assert fresh["logline"] == "" and fresh["notes"] == ""
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_episode_dialog_values_add_and_edit(qapp: QApplication) -> None:
    from local_ai_hub.desktop.pages.drama import EpisodeDialog

    add_dialog = EpisodeDialog(None, next_index=2)
    try:
        assert add_dialog.windowTitle() == "新增一集"
        add_dialog._title_edit.setText("第二集标题")
        add_dialog._summary_edit.setPlainText("概要")
        values = add_dialog.values()
        assert values == {"title": "第二集标题", "summary": "概要", "scenes_source": "genre"}
        assert add_dialog._source_combo is not None
        assert add_dialog._source_combo.findData("copy") >= 0
        add_dialog._source_combo.setCurrentIndex(add_dialog._source_combo.findData("copy"))
        assert add_dialog.values()["scenes_source"] == "copy"
    finally:
        add_dialog.deleteLater()
        qapp.processEvents()

    edit_dialog = EpisodeDialog({"title": "旧集名", "summary": "旧概要"})
    try:
        assert edit_dialog.windowTitle() == "编辑本集"
        assert edit_dialog._source_combo is None
        edit_dialog._title_edit.setText("新集名")
        assert edit_dialog.values() == {"title": "新集名", "summary": "旧概要"}
    finally:
        edit_dialog.deleteLater()
        qapp.processEvents()


def test_add_edit_switch_and_delete_episodes(qapp: QApplication, container: AppContainer) -> None:
    from PySide6.QtWidgets import QComboBox

    drama = container.drama
    project = drama.create_project({"title": "多集漫剧", "genre": "urban-reversal"})
    ctx = ConfirmCtx(True)
    page = DramaPage(container, ctx)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)
        page.select_project(project["id"])
        wait_until(qapp, lambda: page._project is not None)
        ep1_id = project["episodes"][0]["id"]
        assert page._current_episode == ep1_id

        # 单集时也显示剧集入口
        btn_texts = [b.text() for b in _buttons(page)]
        assert "＋ 新增一集" in btn_texts
        assert "编辑本集" in btn_texts
        assert "删除本集" in btn_texts

        # 单集删除：明确提示至少保留 1 集，不弹确认、不改数据
        assert page.delete_current_episode() is False
        assert ctx.confirm_calls == []
        assert any("至少保留 1 集" in message for message, _tone in ctx.toasts)
        assert len(drama.get_project(project["id"])["episodes"]) == 1

        # 新增一集：默认复用题材模板生成场景/镜头（不是空壳）并自动选中
        ep2 = page.add_episode(title="复仇篇")
        assert ep2 is not None
        assert ep2["generation"]["source"] == "genre"
        assert ep2["generation"]["shots"] > 0
        assert page._current_episode == ep2["id"]
        assert len(drama.get_project(project["id"])["episodes"]) == 2
        ep_combos = [c for c in page.findChildren(QComboBox) if c.findData(ep1_id) >= 0 and c.findData(ep2["id"]) >= 0]
        assert ep_combos and ep_combos[0].currentData() == ep2["id"]
        labels = _labels(page)
        assert any("复仇篇" in text for text in labels)
        assert any("共 2 集" in text for text in labels)

        # 复用上一集分镜
        ep3 = page.add_episode(title="副本集", scenes_source="copy")
        assert ep3 is not None and ep3["generation"]["source"] == "copy"
        assert ep3["generation"]["shots"] == ep2["generation"]["shots"]
        assert page._current_episode == ep3["id"]

        # 切换剧集 + 刷新保留当前集选择
        page._switch_episode(ep1_id)
        assert page._current_episode == ep1_id
        assert any("第 1 集" in text for text in _labels(page))
        page.reload(quiet=True)
        wait_until(qapp, lambda: page._project is not None and page._project.get("id") == project["id"])
        assert page._current_episode == ep1_id

        # 编辑本集（重命名 + 概要）；空标题回落「第 N 集」
        renamed = page.edit_current_episode("第 1 集改", "新概要")
        assert renamed is not None and renamed["title"] == "第 1 集改"
        assert any("第 1 集改" in text for text in _labels(page))
        blank = page.rename_episode(ep3["id"], "  ")
        assert blank is not None and blank["title"] == "第 3 集"

        # 删除当前集：取消确认 → 保留
        page._switch_episode(ep2["id"])
        ctx.result = False
        assert page.delete_current_episode() is False
        assert len(ctx.confirm_calls) == 1
        assert "第 2 集" in ctx.confirm_calls[0][1]
        assert len(drama.get_project(project["id"])["episodes"]) == 3

        # 确认删除 → 移除并把当前集落到剩余第一集
        ctx.result = True
        assert page.delete_current_episode() is True
        remaining = drama.get_project(project["id"])["episodes"]
        assert [ep["id"] for ep in remaining] == [ep1_id, ep3["id"]]
        assert [ep["index"] for ep in remaining] == [1, 2]
        assert page._current_episode == ep1_id

        # 新增的剧集可直接继续制作，且刷新后仍保留当前集
        page._switch_episode(ep3["id"])
        page.continue_project()
        wait_until(
            qapp,
            lambda: page._progress is not None and int(page._progress.get("percent") or 0) == 100,
        )
        assert page._current_episode == ep3["id"]
        fresh = drama.get_project(project["id"])
        ep3_fresh = next(ep for ep in fresh["episodes"] if ep["id"] == ep3["id"])
        ep3_shots = [shot for scene in ep3_fresh["scenes"] for shot in scene["shots"]]
        assert ep3_shots and all(shot["status"] in {"preview", "ready"} for shot in ep3_shots)
    finally:
        page.deleteLater()
        qapp.processEvents()


# --------------------------------------- v0.11.3：先建后选 / 题材与分镜 / 自定义题材
def test_quick_create_blank_project_and_apply_genre_in_detail(qapp: QApplication, container: AppContainer) -> None:
    ctx = ConfirmCtx(True)
    page = DramaPage(container, ctx)
    drama = container.drama
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)

        # 「新建项目」主入口：一键创建空白项目并进入详情，不要求先选题材/模板/梗概
        created = page.quick_create_blank_project()
        assert created is not None
        assert created["title"] == "未命名漫剧"
        assert created["genre"] == ""
        assert created["needs_genre"] is True
        assert len(created["episodes"]) == 1
        assert created["episodes"][0]["scenes"] == []
        assert page._project_id == created["id"]
        labels = _labels(page)
        assert any("尚未选择题材，可在这里选题材并生成分镜" in text for text in labels)
        assert any("项目设定 / 题材与分镜" in text for text in labels)
        btn_texts = [b.text() for b in _buttons(page)]
        for expected in (
            "新建项目",
            "从模板新建",
            "应用题材并生成分镜",
            "＋ 自定义题材",
            "编辑 / 另存为自定义",
            "删除自定义题材",
        ):
            assert expected in btn_texts
        # 库卡片显示待选题材与中文题材名占位
        assert any("尚未选择题材" in text for text in labels)

        # 详情内选题材（内置）+ 梗概 → 应用并生成分镜（空白项目无需确认）
        idx = page._genre_combo.findData("rebirth-revenge")
        assert idx >= 0
        page._genre_combo.setCurrentIndex(idx)
        assert "重生复仇" in page._genre_info_label.text() and "内置" in page._genre_info_label.text()
        page._premise_edit.setPlainText("重回被陷害的那一天")
        result = page.apply_selected_genre()
        assert result is not None
        assert ctx.confirm_calls == []
        fresh = drama.get_project(created["id"])
        assert fresh["title"] == "未命名漫剧"
        assert fresh["genre"] == "rebirth-revenge"
        assert fresh["style"]["style_pack"] == "suspense-noir"  # 采用题材默认风格包
        assert fresh["logline"] == "重回被陷害的那一天"
        assert len(fresh["characters"]) >= 3 and len(fresh["assets"]) >= 3
        shots = drama_models.shot_total(fresh)
        assert shots > 0
        labels = _labels(page)
        assert not any("尚未选择题材，可在这里选题材并生成分镜" in text for text in labels)
        assert any("题材 重生复仇" in text for text in labels)
        assert any("内置" in text for text in labels)
        assert page._current_episode == fresh["episodes"][0]["id"]
        summary = next(p for p in drama.list_projects() if p["id"] == created["id"])
        assert summary["needs_genre"] is False and summary["genre_name"] == "重生复仇"
        assert summary["genre_source"] == "builtin"
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_apply_genre_confirm_overwrite_fill_and_preserve_assets(qapp: QApplication, container: AppContainer) -> None:
    drama = container.drama
    project = drama.create_project({"title": "已有分镜的漫剧", "genre": "urban-reversal", "notes": "别丢我"})
    pid = project["id"]
    lead_id = project["characters"][0]["id"]
    drama.approve_character(pid, lead_id, True)
    ctx = ConfirmCtx(False)
    page = DramaPage(container, ctx)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)
        page.select_project(pid)
        wait_until(qapp, lambda: page._project is not None and page._project.get("id") == pid)
        assert any("已有" in text and "个镜头" in text for text in _labels(page))

        # 已有分镜 + replace：先确认；取消则不改任何数据
        assert page.apply_genre(genre="cyberpunk", mode="replace") is None
        assert len(ctx.confirm_calls) == 1
        assert ctx.confirm_calls[0][0] == "覆盖现有分镜" and ctx.confirm_calls[0][3] is True
        assert "赛博朋克" in ctx.confirm_calls[0][1]
        assert drama.get_project(pid)["genre"] == "urban-reversal"

        # 确认覆盖 → 新题材分镜；标题/备注/已有角色（含定稿与 id）保留，新角色资产补齐
        ctx.result = True
        result = page.apply_genre(genre="cyberpunk", mode="replace")
        assert result is not None
        report = result["applied"]
        assert report["genre"] == "cyberpunk" and report["mode"] == "replace"
        assert report["replaced_existing"] is True
        fresh = drama.get_project(pid)
        assert fresh["title"] == "已有分镜的漫剧" and fresh["notes"] == "别丢我"
        assert fresh["genre"] == "cyberpunk"
        assert fresh["style"]["style_pack"] == "scifi-ruin"
        kept = next(c for c in fresh["characters"] if c["id"] == lead_id)
        assert kept["name"] == project["characters"][0]["name"] and kept["status"] == "approved"
        assert any(c["name"] == "阿黎" for c in fresh["characters"])
        assert any(a["name"] == "记忆芯片" for a in fresh["assets"])
        cyber = next(g for g in drama.list_genres()["genres"] if g["id"] == "cyberpunk")
        expected_shots = sum(len(sc.get("shots") or []) for sc in cyber["story"]["scenes"])
        assert expected_shots > 0 and drama_models.shot_total(fresh) == expected_shots
        assert all(sc["title"] for ep in fresh["episodes"] for sc in ep["scenes"])

        # 选择「仅补全空项」：不弹确认、已有分镜原样保留（镜头 id 不变），只切换题材并补齐缺失角色/资产
        before = drama.get_project(pid)
        before_shot_ids = [shot["id"] for _e, _sc, shot in drama_models.iter_shots(before)]
        ctx.confirm_calls.clear()
        result_fill = page.apply_genre(genre="cute-kids", mode="fill")
        assert result_fill is not None
        assert ctx.confirm_calls == []
        fill_report = result_fill["applied"]
        assert fill_report["scenes_generated"] == 0 and fill_report["shots_generated"] == 0
        after_fill = drama.get_project(pid)
        assert after_fill["genre"] == "cute-kids"
        assert [shot["id"] for _e, _sc, shot in drama_models.iter_shots(after_fill)] == before_shot_ids
        assert any(c["name"] == "程一诺" for c in after_fill["characters"])
        assert any(a["name"] == "小恐龙玩偶" for a in after_fill["assets"])
        assert "保持不变" in fill_report["note"]

        # 多集空白项目 + fill：只补空剧集，每集都有场景/镜头
        blank_two = page.create_project_from_values("", "", episodes=2)
        result_fill2 = page.apply_genre(genre="rule-horror", mode="fill")
        assert result_fill2 is not None
        assert result_fill2["applied"]["filled_episodes"] == 2
        assert all(ep["scenes"] for ep in drama.get_project(blank_two["id"])["episodes"])

        # 未选题材且项目也没有题材 → 明确提示，不报错
        blank = page.create_project_from_values()
        assert blank["genre"] == ""
        assert page.apply_genre(genre="", premise="") is None
        assert any("请先选择题材" in message for message, _tone in ctx.toasts)
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_genre_dialog_values_and_custom_genre_crud(qapp: QApplication, container: AppContainer) -> None:
    from local_ai_hub.desktop.pages.drama import GenreDialog

    drama = container.drama
    genres = drama.list_genres()["genres"]
    styles = drama.list_templates()["templates"]["style_packs"]

    # 新建（从零）：默认不选基础模板、不选风格包
    dialog = GenreDialog(None, genres, styles)
    try:
        assert dialog.windowTitle() == "新建自定义题材"
        dialog._name_edit.setText("  赛博修仙  ")
        dialog._desc_edit.setPlainText("霓虹都市里也要渡劫的修仙故事")
        dialog._tags_edit.setText("修仙，赛博，都市")
        dialog._premise_edit.setPlainText("炼气期黑客被雷劈进赛博天庭")
        assert dialog._base_combo is not None and dialog._base_combo.currentData() == ""
        values = dialog.values()
        assert values["name"] == "赛博修仙"
        assert values["base_genre"] == ""
        assert values["style_pack"] == ""
    finally:
        dialog.deleteLater()
        qapp.processEvents()

    # 基于内置模板：预填名称与风格包、默认选中基础题材
    base_genre = next(g for g in genres if g["id"] == "xuanhuan-cultivation")
    dialog2 = GenreDialog(None, genres, styles, base=base_genre)
    try:
        assert "另存为自定义题材" in dialog2.windowTitle()
        assert dialog2._base_combo is not None and dialog2._base_combo.currentData() == "xuanhuan-cultivation"
        values2 = dialog2.values()
        assert (
            values2["name"] == "玄幻修仙（自定义）"
            and values2["style_pack"] == "guofeng-xianxia"
            or values2["style_pack"]
        )
        assert values2["base_genre"] == "xuanhuan-cultivation"
    finally:
        dialog2.deleteLater()
        qapp.processEvents()

    ctx = ConfirmCtx(True)
    page = DramaPage(container, ctx)
    try:
        page.on_show({})
        wait_until(qapp, lambda: page.loaded)
        blank = page.create_project_from_values()

        # 从零新建自定义题材 → 持久化、带 自定义 徽标、自动选中，并可直接应用到项目
        created = page.save_custom_genre(
            name="赛博修仙", description="霓虹都市修仙", tags="修仙，赛博", premise="炼气期黑客被雷劈进赛博天庭"
        )
        assert created is not None
        gid = created["id"]
        assert created["source"] == "custom" and created["builtin"] is False and created["editable"] is True
        assert created["source_label"] == "自定义"
        assert len(created["story"]["characters"]) >= 3 and len(created["story"]["assets"]) >= 3
        assert len(created["story"]["scenes"]) >= 2
        assert sum(len(sc.get("shots") or []) for sc in created["story"]["scenes"]) >= 6
        assert page._genre_combo is not None and page._genre_combo.currentData() == gid
        labels = _labels(page)
        assert any("赛博修仙" in text and "自定义" in text for text in labels)
        assert any("从零" in text or "通用" in text for text in labels)

        page._mode_combo.setCurrentIndex(page._mode_combo.findData("fill"))
        applied = page.apply_selected_genre()
        assert applied is not None
        fresh = drama.get_project(blank["id"])
        assert fresh["genre"] == gid
        assert drama_models.shot_total(fresh) >= 6
        assert any(c["name"] == "沈青禾" for c in fresh["characters"])
        # 应用后详情徽标显示自定义
        assert any("自定义" in text for text in _labels(page))
        assert not any("尚未选择题材，可在这里选题材并生成分镜" in text for text in _labels(page))

        # 基于内置模板创建自定义题材：复制骨架（角色名来自基础题材），并给出对应徽标
        based = page.save_custom_genre(name="仙侠重生", base_genre="xuanhuan-cultivation", tags=["仙侠", "重生"])
        assert based is not None
        base_story = next(g for g in genres if g["id"] == "xuanhuan-cultivation")["story"]
        assert [c["name"] for c in based["story"]["characters"]] == [c["name"] for c in base_story["characters"]]
        assert based["style_pack"] == "guofeng-xianxia" or based["style_pack"] == base_genre.get("style_pack")
        assert based["base_genre"] == "xuanhuan-cultivation"

        # 编辑自定义题材（改名 / 简介 / 标签 / 梗概）
        edited = page.save_custom_genre(
            genre_id=gid, name="赛博修仙传", description="改过的简介", tags="修仙,赛博,热血", premise="新的梗概"
        )
        assert edited is not None and edited["name"] == "赛博修仙传" and edited["description"] == "改过的简介"
        assert edited["story"]["logline"] == "新的梗概"
        assert any("赛博修仙传" in text for text in _labels(page))

        # 内置题材不可编辑/删除（另存为提示）
        ctx.confirm_calls.clear()
        assert page.delete_custom_genre("urban-reversal", confirm=False) is False
        assert any("内置题材不可删除" in message for message, _tone in ctx.toasts)
        copied = page.save_genre_as_custom("urban-reversal")
        assert copied is not None and copied["source"] == "custom" and copied["name"].startswith("都市逆袭")
        assert copied["id"] != "urban-reversal"

        # 删除自定义题材：取消确认 → 保留；确认 → 移除，已应用它的项目数据不丢
        ctx.result = False
        assert page.delete_custom_genre(gid) is False
        assert len(ctx.confirm_calls) == 1 and "赛博修仙传" in ctx.confirm_calls[0][1]
        assert drama.list_genres()["custom_count"] == 3
        ctx.result = True
        assert page.delete_custom_genre(gid) is True
        assert drama.list_genres()["custom_count"] == 2
        assert all(g["id"] != gid for g in drama.list_genres()["genres"])
        kept = drama.get_project(blank["id"])
        assert kept["genre"] == gid and drama_models.shot_total(kept) >= 6  # 项目数据保留，可再切换题材
        # 再次应用已删除的题材 → 明确报错不崩
        assert page.apply_genre(genre=gid, mode="replace", confirm=False) is None
        assert any("应用题材失败" in message for message, _tone in ctx.toasts)

        # 持久化重载：新的 page / 重新 list 仍能看到自定义题材（含基于模板的那一个）
        page.reload(quiet=True)
        wait_until(qapp, lambda: page.loaded)
        reloaded_ids = [g["id"] for g in drama.list_genres()["genres"] if not g["builtin"]]
        assert copied["id"] in reloaded_ids and based["id"] in reloaded_ids
        assert not any("用户模板" in text for text in _labels(page))
        # 模板库里能看到自定义题材并可管理
        assert any("自定义题材（2）" in text for text in _labels(page))
    finally:
        page.deleteLater()
        qapp.processEvents()
