"""Offline offscreen UI tests for the v0.30.0 professional-mode new pages.

Covers:
- ``ai_3d`` / ``open_webui`` are registered for complex mode but hidden in simple mode;
- ``OpenWebUiPage`` renders against a fake container and wires status / config / token / bridge actions;
- ``Ai3dPage`` renders against a fake container, gates execution behind an explicit plan,
  and the cancel button calls ``cancel(project_id)`` and sets the cancel event.

``run_task`` is replaced by a same-thread runner so no real thread, model or network
is touched.
"""

from __future__ import annotations

import os
import threading
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QPushButton, QWidget  # noqa: E402

from local_ai_hub.desktop.main_window import (  # noqa: E402
    NAV_GROUPS,
    PAGE_MODULES,
    SIMPLE_NAV_GROUPS,
)
from local_ai_hub.desktop.pages import ai_3d as ai3d_mod  # noqa: E402
from local_ai_hub.desktop.pages import open_webui as owui_mod  # noqa: E402
from local_ai_hub.desktop.pages.ai_3d import Ai3dPage  # noqa: E402
from local_ai_hub.desktop.pages.open_webui import OpenWebUiPage  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> Any:
    return QApplication.instance() or QApplication(["local-ai-hub-v0300-pages"])


def _sync_run_task(fn: Any, *, on_ok: Any = None, on_err: Any = None, on_done: Any = None) -> None:
    try:
        result = fn()
    except Exception as exc:  # noqa: BLE001 - mirror the worker error path
        if on_err is not None:
            on_err(str(exc))
    else:
        if on_ok is not None:
            on_ok(result)
    if on_done is not None:
        on_done()


# --------------------------------------------------------------------- fakes
class _FakeCtx:
    def __init__(self) -> None:
        self.toasts: list[str] = []
        self.nav_calls: list[tuple[str, Any]] = []

    def toast(self, message: str, *_a: Any, **_k: Any) -> None:
        self.toasts.append(str(message))

    def navigate(self, key: str, params: Any = None, *_a: Any, **_k: Any) -> None:
        self.nav_calls.append((str(key), params))


class FakeOpenWebUiService:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.status_data: dict[str, Any] = {
            "frontend_url": "http://127.0.0.1:3000",
            "bridge_running": False,
            "bridge_url": None,
            "enabled": False,
            "port": 11435,
            "token_set": True,
            "token_hint": "abcd",
            "models": [{"id": "chat-a", "name": "本地文本模型"}],
            "last_error": None,
        }

    def status(self) -> dict[str, Any]:
        self.calls.append("status")
        return dict(self.status_data)

    def save_config(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("save_config")
        self.status_data.update(kwargs)
        return dict(self.status_data)

    def start_bridge(self, port: int | None = None) -> dict[str, Any]:
        self.calls.append("start_bridge")
        self.status_data["bridge_running"] = True
        self.status_data["bridge_url"] = "http://127.0.0.1:11435/v1"
        return dict(self.status_data)

    def stop_bridge(self) -> dict[str, Any]:
        self.calls.append("stop_bridge")
        self.status_data["bridge_running"] = False
        self.status_data["bridge_url"] = None
        return dict(self.status_data)

    def test_frontend(self, frontend_url: str | None = None) -> dict[str, Any]:
        self.calls.append("test_frontend")
        return {"reachable": True, "status_code": 200, "error": None, "url": frontend_url}

    def reveal_token(self) -> dict[str, str]:
        self.calls.append("reveal_token")
        return {"token": "native-token-abcdef1234567890", "token_hint": "abcd"}

    def connection_guide(self) -> dict[str, Any]:
        self.calls.append("connection_guide")
        return {
            "base_url": "http://127.0.0.1:11435/v1",
            "instructions": "在 Open WebUI 的连接设置中填写 Base URL 与 API Key。",
            "models": self.status_data["models"],
        }


class FakeAi3dService:
    def __init__(self, *, ready: bool = True) -> None:
        self.calls: list[str] = []
        self.ready = ready
        self.execute_calls: list[dict[str, Any]] = []
        self.approve_calls: list[tuple[str, str]] = []
        self.cancel_calls: list[str] = []
        self.projects: list[dict[str, Any]] = []
        self.status_data: dict[str, Any] = {
            "blender": {
                "available": ready,
                "path": "C:\\fake\\blender.exe",
                "version": "5.3.0",
                "source": "test",
                "error": None if ready else "未检测到 Blender",
            },
            "models": [{"ref": "local:chat-1", "name": "本地文本模型", "kind": "local"}] if ready else [],
            "selected_model": "",
            "projects": self.projects,
            "config": {"blender_path": "", "model_ref": "", "timeout": 300},
        }

    def status(self) -> dict[str, Any]:
        self.calls.append("status")
        return dict(self.status_data)

    def detect_blender(self) -> dict[str, Any]:
        self.calls.append("detect_blender")
        return self.status_data["blender"]

    def save_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append("save_config")
        self.status_data["config"].update(payload)
        return dict(self.status_data)

    def plan(self, prompt: str, project_id: str | None = None, model_ref: str | None = None) -> dict[str, Any]:
        self.calls.append("plan")
        return {
            "project_id": project_id or "cube-1",
            "plan_id": "plan-1",
            "summary": prompt[:100],
            "script": "import bpy\nbpy.ops.mesh.primitive_cube_add()",
            "model_ref": model_ref or "",
            "status": "pending",
        }

    def approve(self, project_id: str, plan_id: str) -> dict[str, Any]:
        self.calls.append("approve")
        self.approve_calls.append((project_id, plan_id))
        return {"project_id": project_id, "plan_id": plan_id, "approval_token": "approval-token-1"}

    def execute(
        self,
        project_id: str,
        plan_id: str,
        approved: bool = False,
        approval_token: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        self.execute_calls.append(
            {
                "project_id": project_id,
                "plan_id": plan_id,
                "approved": approved,
                "approval_token": approval_token,
                "event": cancel_event,
            }
        )
        return {
            "project_id": project_id,
            "status": "succeeded",
            "exports": {"blend": "model.blend", "preview": "preview.png"},
        }

    def cancel(self, project_id: str) -> dict[str, Any]:
        self.cancel_calls.append(project_id)
        return {"cancelled": True}

    def get_project(self, project_id: str) -> dict[str, Any]:
        return {
            "project_id": project_id,
            "dir": "C:\\fake\\project",
            "status": "succeeded",
            "exports": {"blend": "model.blend", "preview": "preview.png"},
        }


class FakeContainer:
    def __init__(self, open_webui: Any = None, ai_3d: Any = None) -> None:
        self.open_webui = open_webui
        self.ai_3d = ai_3d


def _make_page(qapp: Any, page_cls: type, container: FakeContainer) -> tuple[Any, _FakeCtx]:
    ctx = _FakeCtx()
    page = page_cls(container, ctx)
    page.on_show({})
    qapp.processEvents()
    return page, ctx


# ------------------------------------------------------------- registration
def test_new_pages_registered_for_complex_only() -> None:
    assert "ai_3d" in PAGE_MODULES
    assert "open_webui" in PAGE_MODULES

    complex_keys = [c[0] for g in NAV_GROUPS for c in g[3]]
    assert "ai_3d" in complex_keys
    assert "open_webui" in complex_keys

    simple_keys = [c[0] for g in SIMPLE_NAV_GROUPS for c in g[3]]
    assert "ai_3d" not in simple_keys
    assert "open_webui" not in simple_keys


# ------------------------------------------------------------- Open WebUI
def test_open_webui_page_renders_and_wires_actions(qapp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(owui_mod, "run_task", _sync_run_task)
    service = FakeOpenWebUiService()
    page, ctx = _make_page(qapp, OpenWebUiPage, FakeContainer(open_webui=service))
    try:
        texts = [w.text() for w in page.findChildren(QWidget) if hasattr(w, "text")]
        joined = "\n".join(texts)
        assert "Open WebUI" in joined
        assert "127.0.0.1" in joined
        assert service.calls[0] == "status"

        buttons = {b.text(): b for b in page.findChildren(QPushButton)}
        assert "保存配置" in buttons
        assert "测试前端连通性" in buttons
        assert "复制本机密钥" in buttons
        assert "启动桥接" in buttons

        buttons["测试前端连通性"].click()
        assert "test_frontend" in service.calls

        buttons["复制本机密钥"].click()
        assert "reveal_token" in service.calls

        buttons["启动桥接"].click()
        assert "start_bridge" in service.calls
    finally:
        page.deleteLater()
        qapp.processEvents()


# ------------------------------------------------------------- AI 3D
def test_ai3d_page_gates_execute_behind_plan(qapp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ai3d_mod, "run_task", _sync_run_task)
    service = FakeAi3dService(ready=True)
    page, _ctx = _make_page(qapp, Ai3dPage, FakeContainer(ai_3d=service))
    try:
        buttons = {b.text(): b for b in page.findChildren(QPushButton)}
        plan_btn = buttons["生成脚本预览"]
        execute_btn = buttons["确认并执行"]
        assert "取消" in buttons

        # 规划前：执行按钮禁用，未触发 execute。
        assert not execute_btn.isEnabled()
        execute_btn.click()
        assert service.execute_calls == []

        # 生成脚本预览。
        page._prompt_edit.setPlainText("一个小立方体")
        plan_btn.click()
        assert "plan" in service.calls
        buttons = {b.text(): b for b in page.findChildren(QPushButton)}
        execute_btn = buttons["确认并执行"]
        assert "取消" in buttons
        assert execute_btn.isEnabled()

        # 确认执行：先审批取得 token，再只传对应 plan_id、approved=True 与 approval_token。
        execute_btn.click()
        assert service.approve_calls == [("cube-1", "plan-1")]
        assert len(service.execute_calls) == 1
        call = service.execute_calls[0]
        assert call["approved"] is True
        assert call["plan_id"] == "plan-1"
        assert call["approval_token"] == "approval-token-1"
        assert call["event"] is not None

        # 取消按钮：调用 cancel 并置位事件（模拟任务仍在执行中）。
        page._executing = True
        page._cancel_event = call["event"]
        page._cancel()
        assert service.cancel_calls == ["cube-1"]
        assert call["event"].is_set()
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_ai3d_page_disabled_when_environment_missing(qapp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ai3d_mod, "run_task", _sync_run_task)
    service = FakeAi3dService(ready=False)
    page, _ctx = _make_page(qapp, Ai3dPage, FakeContainer(ai_3d=service))
    try:
        buttons = {b.text(): b for b in page.findChildren(QPushButton)}
        assert not buttons["生成脚本预览"].isEnabled()
        assert not buttons["确认并执行"].isEnabled()
        texts = [w.text() for w in page.findChildren(QWidget) if hasattr(w, "text")]
        assert any("Blender" in t for t in texts)
    finally:
        page.deleteLater()
        qapp.processEvents()
