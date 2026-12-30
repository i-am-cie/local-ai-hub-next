"""v0.15.0 AI 漫剧：环境引导 / 排队 / 取消 / 中断续跑 / 删除确认 / 打开文件夹 / ETA / 错误映射。

后端用临时数据目录直接驱动 :class:`DramaService`；桌面页用离屏 PySide6 + 轻量 FakeCtx，
不发起真实网络请求。
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

from local_ai_hub.drama import models as drama_models  # noqa: E402
from local_ai_hub.drama.service import DramaService  # noqa: E402

pytest.importorskip("PySide6")
from fastapi.testclient import TestClient  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

from local_ai_hub.desktop.pages.drama import DramaPage  # noqa: E402
from local_ai_hub.desktop.theme import apply_theme  # noqa: E402
from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths  # noqa: E402
from local_ai_hub.lifecycle.container import AppContainer  # noqa: E402
from local_ai_hub.lifecycle.main import create_app  # noqa: E402
from local_ai_hub.lifecycle.services import discovery as disc_mod  # noqa: E402

from .lifecycle.test_deploy_engine import StubHardwareDetector  # noqa: E402


# --------------------------------------------------------------------------- backend
def _service(tmp_path: Path) -> DramaService:
    return DramaService(data_dir=tmp_path / "drama")


def _blank_project(svc: DramaService) -> str:
    project = svc.create_project({"title": "测试项目", "genre": "urban-reversal", "premise": "一句话", "episodes": 1})
    return str(project["id"])


def test_missing_capabilities_offline_reports_all_gaps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    svc = _service(tmp_path)
    missing = svc.missing_capabilities()
    kinds = {item["kind"] for item in missing}
    # 离线模式不做网络探测；需要模型 / ComfyUI / TTS 的阶段都应报告缺口。
    # （compose 只依赖本机 ffmpeg，若已安装则视为可用，不作为缺口断言。）
    assert {"llm", "image", "whitebox", "video", "voice", "upscale"} <= kinds
    assert svc.environment_ready() is False


def test_friendly_error_maps_common_failures() -> None:
    cases = {
        "CUDA out of memory. Tried to allocate 4GiB": ("显存", "关闭占用"),
        "No space left on device": ("磁盘", "清理"),
        "HTTPConnectionPool: connection refused 127.0.0.1:8188": ("ComfyUI", "启动"),
        "Read timed out": ("超时", "重试"),
    }
    for raw, (reason_kw, action_kw) in cases.items():
        mapped = drama_models.friendly_error(raw)
        assert reason_kw in mapped["reason"] or reason_kw in mapped["action"]
        assert action_kw in mapped["action"]
        assert mapped["detail"] == raw
    generic = drama_models.friendly_error("some unknown boom")
    assert generic["reason"] and generic["action"]


def test_task_timings_elapsed_and_eta() -> None:
    started = drama_models.now_iso()
    task = {
        "status": "running",
        "started_at": started,
        "progress": {"done": 2, "total": 5},
    }
    timings = drama_models.task_progress_timings(task)
    assert timings["elapsed_sec"] is not None
    assert timings["elapsed_text"]  # 已用时文本
    # 2 项已完成、3 项剩余：有平均耗时即可估算 ETA。
    assert timings["eta_text"]

    # 尚未完成任何一项时不编造 ETA。
    fresh = {"status": "running", "started_at": started, "progress": {"done": 0, "total": 5}}
    assert drama_models.task_progress_timings(fresh)["eta_text"] == ""


def test_queued_second_task_persisted_while_first_running(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    pid = _blank_project(svc)

    gate = threading.Event()
    original_execute = svc.pipeline._execute

    def blocked_execute(project: dict[str, Any], task: dict[str, Any], ordered: list[str], **kw: Any) -> None:
        gate.wait(timeout=5)
        return original_execute(project, task, ordered, **kw)

    svc.pipeline._execute = blocked_execute

    first = threading.Thread(target=svc.continue_project, args=(pid,))
    first.start()
    time.sleep(0.4)

    second = threading.Thread(target=svc.continue_project, args=(pid,))
    second.start()
    time.sleep(0.4)

    statuses = {str(t.get("status")) for t in svc.list_tasks(pid)}
    assert "running" in statuses
    assert "queued" in statuses, "第二个任务应在拿到串行锁之前以「排队中」落库"

    gate.set()
    first.join(timeout=10)
    second.join(timeout=10)


def test_cancel_queued_task(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    pid = _blank_project(svc)

    gate = threading.Event()
    original_execute = svc.pipeline._execute

    def blocked_execute(project: dict[str, Any], task: dict[str, Any], ordered: list[str], **kw: Any) -> None:
        gate.wait(timeout=5)
        return original_execute(project, task, ordered, **kw)

    svc.pipeline._execute = blocked_execute
    first = threading.Thread(target=svc.continue_project, args=(pid,))
    first.start()
    time.sleep(0.4)

    second = threading.Thread(target=svc.continue_project, args=(pid,))
    second.start()
    time.sleep(0.4)

    queued = next(t for t in svc.list_tasks(pid) if t["status"] == "queued")
    result = svc.cancel_task(queued["id"])
    assert result["status"] == "cancelled"

    gate.set()
    first.join(timeout=10)
    second.join(timeout=10)

    cancelled = next(t for t in svc.list_tasks(pid) if t["id"] == queued["id"])
    assert cancelled["status"] == "cancelled"


def test_interrupted_project_detected(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    pid = _blank_project(svc)

    # 手工落一条被中断 / 失败的任务；项目未完成 → 应被续跑横幅检出。
    task = drama_models.new_task("continue", project_id=pid)
    task["status"] = "failed"
    task["started_at"] = drama_models.now_iso()
    task["finished_at"] = drama_models.now_iso()
    task["error"] = drama_models.RECONCILE_INTERRUPTED_MESSAGE
    svc.store.save_task(task)

    interrupted = svc.interrupted_projects()
    assert len(interrupted) == 1
    assert interrupted[0]["project_id"] == pid
    assert interrupted[0]["stage"] is not None

    # 清理后不再检出。
    svc.delete_project(pid, confirm_token=svc.issue_delete_token(pid))
    assert svc.interrupted_projects() == []


def test_delete_preview_counts_and_cleanup(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    pid = _blank_project(svc)

    preview = svc.project_delete_preview(pid)
    assert preview["project_id"] == pid
    assert preview["file_count"] >= 1
    assert preview["storage_bytes"] >= 0
    assert preview["shots"] >= 1
    assert "has_approved" in preview

    # 先留一条任务记录与日志，删除时应一并清理。
    task = drama_models.new_task("continue", project_id=pid)
    task["status"] = "succeeded"
    svc.store.save_task(task)
    svc.store.append_log(pid, {"task_id": task["id"], "stage": None, "level": "info", "message": "x"})

    project_dir = svc.store.project_dir(pid)
    assert project_dir.is_dir()
    assert svc.delete_project(pid, confirm_token=svc.issue_delete_token(pid)) is True
    assert not project_dir.exists()
    assert svc.store.delete_tasks_for_project(pid) == 0
    assert not (svc.store.logs_dir / f"{pid}.jsonl").exists()


# --------------------------------------------------------------------------- desktop
@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["v015-drama-tests"])
    apply_theme(app)
    return app


class FakeCtx:
    def __init__(self) -> None:
        self.navigated: list[str] = []
        self.toasts: list[tuple[str, str]] = []
        self.confirm_result = True

    def navigate(self, key: str, params: dict | None = None) -> None:
        self.navigated.append(key)

    def toast(self, message: str, tone: str = "info", ms: int = 2400) -> None:
        self.toasts.append((message, tone))

    def confirm(self, title: str, text: str, ok: str = "确定") -> bool:
        return self.confirm_result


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
    c.settings.set_mode("complex")
    yield c
    c.close()


def _buttons(page: DramaPage) -> list[QPushButton]:
    return list(page.findChildren(QPushButton))


def _wait_until(qapp: QApplication, predicate, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


def _has_button(page: DramaPage, text: str) -> bool:
    return any(btn.text() == text for btn in _buttons(page))


def _labels(page: DramaPage) -> list[str]:
    return [w.text() for w in page.findChildren(QLabel)]


def test_wizard_form_offline_shows_prep_guide_and_preview_button(qapp: QApplication, container: AppContainer) -> None:
    ctx = FakeCtx()
    page = DramaPage(container, ctx)
    page._mode = "simple"
    page._wz_step = "form"
    page._render()

    # 离线未就绪：准备卡给唯一主按钮（去准备 / 启动并检测），表单只留次级预览按钮；不出现直接开拍的「一键生成」。
    assert _has_button(page, "去准备") or _has_button(page, "启动并检测")
    assert _has_button(page, "先看看预览效果")
    assert not _has_button(page, "一键生成")
    joined = "\n".join(_labels(page))
    assert "还需要准备" in joined or "去准备" in joined or "预览" in joined


def test_complex_header_offline_shows_gap_badges_and_prep_buttons(qapp: QApplication, container: AppContainer) -> None:
    ctx = FakeCtx()
    page = DramaPage(container, ctx)
    page._render()

    prep_buttons = [btn.text() for btn in _buttons(page) if btn.text() == "去准备"]
    assert prep_buttons, "专业模式页头应为每个缺口提供「去准备」按钮"
    # 点击任意去准备按钮应能跳转（至少一次导航被记录）。
    prep = next(btn for btn in _buttons(page) if btn.text() == "去准备")
    prep.click()
    assert ctx.navigated, "去准备按钮应跳转到对应准备页"


def test_task_row_has_cancel_button_for_running_task(qapp: QApplication, container: AppContainer) -> None:
    ctx = FakeCtx()
    page = DramaPage(container, ctx)
    pid = _blank_project(page._drama)
    page._project_id = pid
    # 手工构造一条 running 任务，验证任务行渲染出取消按钮。
    task = drama_models.new_task("continue", project_id=pid)
    task["status"] = "running"
    task["started_at"] = drama_models.now_iso()
    page._drama.store.save_task(task)
    row = page._task_row(task)

    cancel = next((b for b in row.findChildren(QPushButton) if b.text() == "取消"), None)
    assert cancel is not None

    # 取消走 service.cancel_task 路径。
    cancel.click()
    _wait_until(
        qapp,
        lambda: next(t for t in page._drama.list_tasks(pid) if t["id"] == task["id"])["status"] == "cancelled",
    )
    cancelled = next(t for t in page._drama.list_tasks(pid) if t["id"] == task["id"])
    assert cancelled["status"] == "cancelled"


def test_delete_project_flow_confirms_and_removes_files(qapp: QApplication, container: AppContainer) -> None:
    ctx = FakeCtx()
    page = DramaPage(container, ctx)
    pid = _blank_project(page._drama)
    page._project_id = pid

    page._delete_project(pid)
    directory = page._project_dir(pid)
    _wait_until(qapp, lambda: (directory is None or not directory.exists()) and page._drama.list_projects() == [])
    assert directory is not None and not directory.exists()
    assert page._drama.list_projects() == []


def test_open_folder_target_exists_for_project(qapp: QApplication, container: AppContainer) -> None:
    ctx = FakeCtx()
    page = DramaPage(container, ctx)
    pid = _blank_project(page._drama)
    directory = page._project_dir(pid)
    assert directory is not None and directory.is_dir()


def test_interrupted_banner_rendered(qapp: QApplication, container: AppContainer) -> None:
    ctx = FakeCtx()
    page = DramaPage(container, ctx)
    pid = _blank_project(page._drama)
    page._project_id = pid
    task = drama_models.new_task("continue", project_id=pid)
    task["status"] = "failed"
    task["started_at"] = drama_models.now_iso()
    task["finished_at"] = drama_models.now_iso()
    task["error"] = drama_models.RECONCILE_INTERRUPTED_MESSAGE
    page._drama.store.save_task(task)

    page.reload()
    _wait_until(qapp, lambda: "上次制作被中断" in "\n".join(_labels(page)))
    joined = "\n".join(_labels(page))
    assert "上次制作被中断" in joined
    assert _has_button(page, "继续上次")


# --------------------------------------------------------------------------- REST API
@pytest.fixture
def api_container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    c = AppContainer(LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle"), hardware=StubHardwareDetector())
    yield c
    c.close()


@pytest.fixture
def api_client(api_container: AppContainer):
    app = create_app(api_container)
    with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as http:
        yield http


def test_delete_preview_api_and_interrupted_api(api_client: TestClient) -> None:
    created = api_client.post("/api/drama/projects", json={"title": "预览项目", "genre": "urban-reversal"}).json()[
        "project"
    ]
    pid = created["id"]

    preview = api_client.get(f"/api/drama/projects/{pid}/delete-preview").json()
    assert preview["project_id"] == pid
    assert preview["file_count"] >= 1
    assert preview["storage_bytes"] >= 0
    assert {"characters", "episodes", "shots", "exports", "has_approved"} <= set(preview)

    interrupted = api_client.get("/api/drama/interrupted").json()
    assert interrupted["projects"] == []
