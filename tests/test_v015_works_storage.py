"""v0.15.0 回归测试：我的作品 / 存储占用 / 接入总览 / 备份扩展 / 迁移 / 导航与首次复杂确认。"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from local_ai_hub.config import AppPaths  # noqa: E402
from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths  # noqa: E402
from local_ai_hub.lifecycle.container import AppContainer  # noqa: E402
from local_ai_hub.lifecycle.services.backup import BackupService  # noqa: E402
from local_ai_hub.lifecycle.services.diagnostics import DiagnosticsService  # noqa: E402
from tests.lifecycle.test_deploy_engine import StubHardwareDetector  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    from local_ai_hub.desktop.theme import apply_theme

    app = QApplication.instance() or QApplication(["local-ai-hub-v015-tests"])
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


def _container(tmp_path: Path) -> AppContainer:
    paths = LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle")
    c = AppContainer(paths, hardware=StubHardwareDetector())
    c.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    c.workbench.comfyui_status = lambda: {"installed": False, "running": False}  # type: ignore[attr-defined]
    return c


def _make_image_work(container: AppContainer, name: str = "sample.png") -> Path:
    work_dir = container.paths.outputs_dir / "workbench"
    work_dir.mkdir(parents=True, exist_ok=True)
    path = work_dir / name
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    record = container.store.add_generation(
        "qwen-image",
        "image",
        "测试提示词",
        {"size": "1024x1024"},
        "ok",
        output={"images": [{"filename": name}]},
    )
    return path, record["id"]


# ------------------------------------------------------------------ works 聚合 / 删除
def test_works_aggregates_images_chats_drama(tmp_path: Path) -> None:
    c = _container(tmp_path)
    image_path, gen_id = _make_image_work(c)
    session = c.store.create_chat_session("测试对话", model_id="minimax-h3")
    c.store.append_chat_message(session["id"], "user", "你好")
    c.drama.store.save_project(
        {
            "id": "prj_00000001",
            "title": "测试漫剧",
            "characters": [{"id": "ch1"}],
            "episodes": [{"id": "ep1"}],
            "shots": 4,
            "created_at": "2026-12-22T00:00:00Z",
            "updated_at": "2026-12-22T01:00:00Z",
        }
    )

    works = c.works.list_works()
    assert len(works["images"]) == 1
    assert len(works["chats"]) == 1
    assert len(works["drama"]) == 1

    image = works["images"][0]
    assert image["id"] == f"image:{gen_id}"
    assert image["kind"] == "image"
    assert image["preview"] == str(image_path)
    assert image["file_count"] == 1

    chat = works["chats"][0]
    assert chat["id"] == f"chat:{session['id']}"
    assert chat["file_count"] == 1

    drama = works["drama"][0]
    assert drama["id"] == "drama:prj_00000001"
    assert drama["meta"]["characters"] == 1
    assert drama["meta"]["episodes"] == 1


def test_works_delete_clears_files_records_and_drama(tmp_path: Path) -> None:
    c = _container(tmp_path)
    image_path, gen_id = _make_image_work(c)
    session = c.store.create_chat_session("待删对话", model_id="minimax-h3")
    c.drama.store.save_project(
        {"id": "prj_00000002", "title": "待删漫剧", "shots": 2, "created_at": "2026-12-22T00:00:00Z"}
    )
    drama_dir = c.drama.store.project_dir("prj_00000002")

    works = c.works.list_works()
    ids = [works["images"][0]["id"], works["chats"][0]["id"], works["drama"][0]["id"]]
    preview = c.works.preview_delete(ids)
    result = c.works.delete_works(ids, confirm_token=preview["confirm_token"])

    assert sorted(result["deleted"]) == sorted(ids)
    assert result["removed_files"] >= 1
    assert not image_path.exists()
    assert c.store.get_generation(gen_id) is None
    assert c.store.get_chat_session(session["id"]) is None
    assert not drama_dir.exists()


def test_works_delete_cancel_keeps_files(qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QDialog

    from local_ai_hub.desktop.pages.works import WorksPage

    c = _container(tmp_path)
    image_path, gen_id = _make_image_work(c)
    works = c.works.list_works()
    item = works["images"][0]

    page = WorksPage(c, FakeCtx())
    page._works = works  # 跳过后台加载，直接进入确认流程

    rejected = QDialog.DialogCode.Rejected
    monkeypatch.setattr(QDialog, "exec", lambda self: rejected)

    page._delete_single(item)

    assert image_path.exists()  # 取消后文件仍在
    assert c.store.get_generation(gen_id) is not None


def test_works_delete_skips_escaping_paths(tmp_path: Path) -> None:
    c = _container(tmp_path)
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"x")
    c.store.add_generation(
        "qwen-image",
        "image",
        "逃逸测试",
        {},
        "ok",
        output={"images": [{"filename": "../outside.png"}]},
    )

    works = c.works.list_works()
    image = works["images"][0]
    preview = c.works.preview_delete([image["id"]])
    result = c.works.delete_works([image["id"]], confirm_token=preview["confirm_token"])

    assert outside.exists()  # 越界文件未被删除
    assert any("跳过" in warning or "越界" in warning for warning in result["warnings"])


def test_storage_usage_and_clean_whitelist(tmp_path: Path) -> None:
    c = _container(tmp_path)
    work_dir = c.paths.work_dir
    part_file = work_dir / "model.bin.part"
    part_file.write_bytes(b"pending")
    output_dir = c.paths.outputs_dir
    output_file = output_dir / "keep.png"
    output_file.write_bytes(b"keep")

    usage = c.storage.usage(force=True)
    by_key = {cat["key"]: cat for cat in usage["categories"]}
    assert "temp" in by_key and by_key["temp"]["safe_to_clean"] is True
    assert by_key["outputs"]["safe_to_clean"] is False
    assert by_key["models"]["safe_to_clean"] is False
    assert by_key["temp"]["cleanable_bytes"] > 0

    # 受保护分类拒绝清理。
    skipped_result = c.storage.clean(["outputs", "models"], dry_run=False)
    assert {skip["key"] for skip in skipped_result["skipped"]} == {"outputs", "models"}
    assert output_file.exists()

    # 白名单临时文件可清理。
    cleaned = c.storage.clean(["temp"], dry_run=False)
    assert cleaned["removed_files"] == 1
    assert not part_file.exists()
    assert output_file.exists()


# ------------------------------------------------------------------ 接入总览页面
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


def test_access_overview_page_renders_without_crash(qapp: QApplication, tmp_path: Path) -> None:
    from local_ai_hub.desktop.pages.access_overview import AccessOverviewPage

    c = _container(tmp_path)
    ctx = FakeCtx()
    page = AccessOverviewPage(c, ctx)
    page.on_show()
    wait_until(qapp, lambda: page._loaded)
    assert len(page._data) == 3
    page._open_item = None  # 防止误调用
    page.ctx.navigate("coding_tools")
    assert ctx.navigated == ["coding_tools"]


# ------------------------------------------------------------------ 备份扩展
def test_backup_includes_drama_and_works_index(tmp_path: Path) -> None:
    c = _container(tmp_path)
    _make_image_work(c)
    c.drama.store.save_project(
        {"id": "prj_00000003", "title": "备份漫剧", "shots": 3, "created_at": "2026-12-22T00:00:00Z"}
    )
    backup = BackupService(c.paths, c.settings, c.store, container=c)
    bundle = backup.export_bundle(redact=True)

    assert "drama_projects" in bundle and "prj_00000003" in bundle["drama_projects"]
    assert "works_index" in bundle
    assert bundle["meta"]["drama_projects"] == 1

    written = backup.export_to_file(tmp_path / "bundle.json")
    assert written.exists()
    assert backup.last_backup_at() is not None


def test_backup_import_drama_idempotent_skips_existing(tmp_path: Path) -> None:
    c = _container(tmp_path)
    c.drama.store.save_project(
        {"id": "prj_00000004", "title": "本机已有", "shots": 5, "created_at": "2026-12-20T00:00:00Z"}
    )
    bundle = BackupService(c.paths, c.settings, c.store, container=c).export_bundle(redact=True)

    other = _container(tmp_path / "other")
    # 目标侧先存在同名项目（旧进度），导入应跳过而不是覆盖。
    other.drama.store.save_project(
        {"id": "prj_00000004", "title": "目标侧旧版本", "shots": 1, "created_at": "2026-12-19T00:00:00Z"}
    )
    result = BackupService(other.paths, other.settings, other.store, container=other).import_bundle(bundle)

    imported = result["imported"]
    assert imported["drama_projects_skipped"] == 1
    assert imported["drama_projects_added"] == 0
    restored = other.drama.store.load_project("prj_00000004")
    assert restored["title"] == "目标侧旧版本"


# ------------------------------------------------------------------ 数据目录迁移
def test_migrate_data_dir_copies_verifies_and_keeps_source(tmp_path: Path) -> None:
    c = _container(tmp_path)
    source = Path(c.paths.data_dir)
    (source / "settings.json").write_text('{"mode": "simple"}', encoding="utf-8")
    (source / "outputs" / "workbench").mkdir(parents=True, exist_ok=True)
    (source / "outputs" / "workbench" / "a.png").write_bytes(b"img")

    target = tmp_path / "new-data"
    diagnostics = DiagnosticsService(c)
    result = diagnostics.migrate_data_dir(target)

    assert result["verified"] is True
    assert (target / "settings.json").is_file()
    assert (target / "outputs" / "workbench" / "a.png").is_file()
    assert (source / "outputs" / "workbench" / "a.png").exists()
    assert json.loads((source / "migration-pointer.json").read_text(encoding="utf-8"))["target"] == str(target)


def test_migrate_data_dir_switch_writes_registry_when_frozen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types

    import local_ai_hub.config as hub_config

    calls: list[tuple] = []

    class _FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    fake_winreg = types.SimpleNamespace(
        HKEY_CURRENT_USER=1,
        KEY_SET_VALUE=2,
        REG_SZ=1,
        CreateKeyEx=lambda root, sub, reserved, access: calls.append(("create", root, sub)) or _FakeKey(),
        SetValueEx=lambda key, name, reserved, kind, value: calls.append(("set", name, value)),
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(hub_config, "is_frozen", lambda: True)
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)
    monkeypatch.delenv("LAH_DATA_DIR", raising=False)

    c = _container(tmp_path)
    source = Path(c.paths.data_dir)
    (source / "settings.json").write_text("{}", encoding="utf-8")
    target = tmp_path / "moved-data"
    result = DiagnosticsService(c).migrate_data_dir(target)

    assert result["switch_applied"] is True
    assert ("create", 1, "Software\\LocalAIHub") in calls
    assert ("set", "DataDir", str(target)) in calls
    pointer = json.loads((source / "migration-pointer.json").read_text(encoding="utf-8"))
    assert pointer["switch_applied"] is True


def test_migrate_data_dir_switch_skipped_when_env_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    import local_ai_hub.config as hub_config

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(hub_config, "is_frozen", lambda: True)
    monkeypatch.setenv("LAH_DATA_DIR", str(tmp_path))

    assert DiagnosticsService._apply_data_dir_switch(tmp_path / "elsewhere") is False


# ------------------------------------------------------------------ 导航顺序
def test_navigation_groups_new_order() -> None:
    from local_ai_hub.desktop.main_window import NAV_GROUPS, SIMPLE_NAV_GROUPS

    complex_keys = [group[0] for group in NAV_GROUPS]
    assert complex_keys == [
        "dashboard",
        "workspace",
        "drama",
        "works",
        "community",
        "model_hub",
        "deploy_assets",
        "planning",
        "control",
        "feedback",
        "cloud",
        "preferences",
    ]
    assert len(NAV_GROUPS) == 12
    feedback_group = next(group for group in NAV_GROUPS if group[0] == "feedback")
    assert [child[0] for child in feedback_group[3]] == ["feedback"]
    cloud_group = next(group for group in NAV_GROUPS if group[0] == "cloud")
    assert [child[0] for child in cloud_group[3]] == ["cloud"]
    preferences_group = next(group for group in NAV_GROUPS if group[0] == "preferences")
    assert [child[0] for child in preferences_group[3]] == ["settings", "runtime_settings", "diagnostics"]

    control = next(group for group in NAV_GROUPS if group[0] == "control")
    control_children = [child[0] for child in control[3]]
    assert control_children[0] == "access_overview"
    assert control_children == ["access_overview", "assistant", "external_mcp", "mcp", "skills"]

    simple_keys = [group[0] for group in SIMPLE_NAV_GROUPS]
    assert simple_keys == ["dashboard", "agent", "works", "model_hub", "drama", "feedback", "cloud", "preferences"]
    assert len(SIMPLE_NAV_GROUPS) == 8
    simple_preferences = next(group for group in SIMPLE_NAV_GROUPS if group[0] == "preferences")
    assert [child[0] for child in simple_preferences[3]] == ["settings"]


def test_first_complex_switch_confirm(qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from local_ai_hub.lifecycle.services.settings_service import SettingsService
    from local_ai_hub.service import HubService

    paths = AppPaths.resolve(data_dir=tmp_path)
    SettingsService(paths.data_dir / "lifecycle" / "settings.json").set_mode("simple")
    service = HubService(paths=paths)
    from local_ai_hub.desktop.main_window import MainWindow

    window = MainWindow(service)
    window.show()
    qapp.processEvents()

    # 取消确认：不切换。
    monkeypatch.setattr(window, "_confirm_complex_mode", lambda: False)
    window._quick_mode("complex")
    wait_until(qapp, lambda: not window._mode_busy)
    assert window._mode == "simple"

    # 确认：切换并持久化“已提示”标记。
    monkeypatch.setattr(window, "_confirm_complex_mode", lambda: True)
    window._quick_mode("complex")
    wait_until(qapp, lambda: window._mode == "complex" and not window._mode_busy)
    assert window._complex_notice_shown() is True


def test_works_empty_state_disables_or_hides_batch_delete(qapp: QApplication, tmp_path: Path) -> None:
    """v0.20.1: empty works page must not offer an active “批量删除”; simple mode hides it."""

    from local_ai_hub.desktop.pages.works import WorksPage

    c = _container(tmp_path)
    ctx = FakeCtx()
    ctx._mode = "complex"
    page = WorksPage(c, ctx)
    page._works = {"images": [], "chats": [], "drama": []}
    page._render()
    assert not page._batch_btn.isEnabled()
    assert not page._batch_btn.isHidden()

    ctx._mode = "simple"
    page._render()
    assert page._batch_btn.isHidden()
