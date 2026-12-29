"""v0.30.0 AI 漫剧：分环节本机 / 云端模型路由 UI 离屏测试。

不发起真实网络请求；后端用轻量 ``FakeDrama`` 实现路由契约方法，
云端确认弹窗走可测试的 ``_confirm`` / ``ctx.confirm`` seam。
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QComboBox,
    QLabel,
    QLineEdit,
    QPushButton,
)

from local_ai_hub.desktop.pages.drama import DramaPage  # noqa: E402
from local_ai_hub.desktop.theme import apply_theme  # noqa: E402
from local_ai_hub.drama import models as drama_models  # noqa: E402


# --------------------------------------------------------------------------- fakes
class FakeSettings:
    def __init__(self, mode: str = "complex") -> None:
        self._mode = mode

    def get(self) -> dict[str, Any]:
        return {"mode": self._mode}


class FakeContainer:
    def __init__(self, drama: FakeDrama, mode: str = "complex") -> None:
        self.drama = drama
        self.settings = FakeSettings(mode)
        self.paths = SimpleNamespace(data_dir=None)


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


class FakeDrama:
    """Lightweight stand-in for DramaService: only the surface the routing UI touches."""

    def __init__(self, routing: dict[str, Any]) -> None:
        self._routing = routing
        self.update_calls: list[tuple[str, str, dict[str, Any]]] = []
        self.project: dict[str, Any] = {"id": "p1", "title": "路由测试漫剧", "episodes": []}
        self.store = SimpleNamespace(project_dir=lambda pid: None)

    # ---- page data surface
    def list_projects(self) -> list[dict[str, Any]]:
        return [self.project]

    def capabilities(self) -> dict[str, Any]:
        return {}

    def list_templates(self) -> dict[str, Any]:
        return {"templates": {"genres": [], "style_packs": []}}

    def interrupted_projects(self) -> list[dict[str, Any]]:
        return []

    def get_project(self, pid: str) -> dict[str, Any]:
        return self.project

    def progress(self, pid: str) -> dict[str, Any]:
        return {"percent": 0}

    def list_tasks(self, pid: str, limit: int = 10) -> list[dict[str, Any]]:
        return []

    def project_logs(self, pid: str, limit: int = 30) -> list[dict[str, Any]]:
        return []

    # ---- routing contract
    def routing_options(self, pid: str) -> dict[str, Any]:
        return self._routing

    def update_stage_routing(self, pid: str, stage: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.update_calls.append((pid, stage, dict(payload)))
        return dict(self.project)


# --------------------------------------------------------------------------- factories
def make_stage(stage: str, **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "stage": stage,
        "kind": stage,
        "label": drama_models.STAGE_LABELS[stage],
        "mode": "local",
        "cloud_supported": True,
        "endpoint_id": "",
        "endpoint_name": "",
        "model": "",
        "voice": "",
        "local_ready": True,
        "cloud_ready": True,
        "note": "",
    }
    base.update(over)
    return base


def make_ep(endpoint_id: str, name: str, models: list[str], **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": endpoint_id,
        "name": name,
        "base_url": "https://example.com/v1",
        "protocol": "openai",
        "enabled": True,
        "status": "ok",
        "api_key_set": True,
        "api_key_hint": "sk-••••",
        "models": models,
        "cloud_eligible": True,
        "reason": "",
    }
    base.update(over)
    return base


def make_routing(stages: list[dict[str, Any]], endpoints: list[dict[str, Any]], **over: Any) -> dict[str, Any]:
    routing: dict[str, Any] = {
        "stages": stages,
        "endpoints": endpoints,
        "external_notice": "梗概、提示词、参考图与配音文本只会在你显式选择云端时发送到对应外部服务。",
        "has_cloud_routes": False,
        "active_cloud_stages": [],
    }
    routing.update(over)
    return routing


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["v0300-drama-routing-tests"])
    apply_theme(app)
    return app


def build_page(qapp: QApplication, routing: dict[str, Any], mode: str = "complex"):
    drama = FakeDrama(routing)
    page = DramaPage(FakeContainer(drama, mode), FakeCtx())
    page._project_id = "p1"
    page._project = drama.project
    page._projects = [drama.project]
    page._render()
    return page, drama, page.ctx


def _labels(page: DramaPage) -> list[str]:
    return [w.text() for w in page.findChildren(QLabel)]


def _buttons(page: DramaPage) -> list[QPushButton]:
    return list(page.findChildren(QPushButton))


def _all_text(page: DramaPage) -> str:
    texts: list[str] = []
    for lbl in page.findChildren(QLabel):
        texts.append(lbl.text())
    for edit in page.findChildren(QLineEdit):
        texts.append(edit.text())
        texts.append(edit.placeholderText())
    for combo in page.findChildren(QComboBox):
        for i in range(combo.count()):
            texts.append(combo.itemText(i))
    return "\n".join(texts)


# --------------------------------------------------------------------------- tests
def test_complex_renders_all_stages_and_local_only_disabled(qapp: QApplication) -> None:
    stages = [make_stage(s) for s in drama_models.STAGE_LABELS]
    for stage in stages:
        if stage["stage"] in {"compose", "upscale"}:
            stage["cloud_supported"] = False
    routing = make_routing(stages, [make_ep("ep1", "云端服务 A", ["minimax-h3", "tts-a"])])
    page, drama, _ctx = build_page(qapp, routing)

    joined = "\n".join(_labels(page))
    for label_text in drama_models.STAGE_LABELS.values():
        assert label_text in joined, f"缺少环节 {label_text}"

    assert len(page._route_rows) == 8
    disabled = {
        row["stage"]
        for row in page._route_rows
        if not row["mode"].model().item(row["mode"].findData("cloud")).isEnabled()
    }
    assert disabled == {"compose", "upscale"}

    # 外部服务下拉仅展示合格端点；模型候选来自该端点。
    assert page._route_rows[0]["endpoint"].count() == 1
    model_items = [page._route_rows[0]["model"].itemText(i) for i in range(page._route_rows[0]["model"].count())]
    assert model_items == ["minimax-h3", "tts-a"]

    # 界面上不出现 api_key 字段名 / 密钥值 / 密钥输入框。
    all_text = _all_text(page).lower()
    assert "api_key" not in all_text
    assert "sk-" not in all_text
    key_inputs = [
        edit for edit in page.findChildren(QLineEdit) if "key" in (edit.placeholderText() + edit.text()).lower()
    ]
    assert key_inputs == []


def test_cloud_save_calls_update_and_refreshes_project(qapp: QApplication) -> None:
    stages = [make_stage("script"), make_stage("voice")]
    routing = make_routing(stages, [make_ep("ep1", "云端 TTS", ["voice-tts-a", "voice-tts-b"])])
    page, drama, ctx = build_page(qapp, routing)

    row = next(r for r in page._route_rows if r["stage"] == "voice")
    row["mode"].setCurrentIndex(1)  # 云端
    row["endpoint"].setCurrentIndex(0)
    row["model"].setEditText("voice-tts-a")
    row["voice"].setText("narrator-1")
    row["save"].click()
    qapp.processEvents()

    assert len(drama.update_calls) == 1
    pid, stage, payload = drama.update_calls[0]
    assert (pid, stage) == ("p1", "voice")
    assert payload == {
        "mode": "cloud",
        "endpoint_id": "ep1",
        "model": "voice-tts-a",
        "voice": "narrator-1",
    }
    assert page._project is drama.project
    assert any("已保存" in text for text, _ in ctx.toasts)

    # 改回本机：无需外发确认，保存 mode=local。
    row = next(r for r in page._route_rows if r["stage"] == "voice")
    row["mode"].setCurrentIndex(0)
    row["save"].click()
    qapp.processEvents()
    last = drama.update_calls[-1]
    assert last[2]["mode"] == "local"


def test_cancel_cloud_confirm_does_not_save(qapp: QApplication) -> None:
    stages = [make_stage("script"), make_stage("voice")]
    routing = make_routing(stages, [make_ep("ep1", "云端 TTS", ["voice-tts-a"])])
    page, drama, ctx = build_page(qapp, routing)
    ctx.confirm_result = False  # 用户在确认弹窗点「取消」

    row = next(r for r in page._route_rows if r["stage"] == "voice")
    row["mode"].setCurrentIndex(1)
    row["endpoint"].setCurrentIndex(0)
    row["model"].setEditText("voice-tts-a")
    row["save"].click()
    qapp.processEvents()

    assert drama.update_calls == []
    assert any("取消" in text for text, _ in ctx.toasts)


def test_no_eligible_endpoints_shows_add_guide(qapp: QApplication) -> None:
    stages = [make_stage(s) for s in drama_models.STAGE_LABELS]
    endpoints = [
        make_ep("lan", "局域网服务", ["m"], cloud_eligible=False),
        make_ep("off", "禁用服务", ["m"], enabled=False),
    ]
    routing = make_routing(stages, endpoints)
    page, drama, ctx = build_page(qapp, routing)

    joined = "\n".join(_labels(page))
    assert "外部模型服务" in joined
    guide_btn = next((b for b in _buttons(page) if b.text() == "前往添加外部模型服务"), None)
    assert guide_btn is not None

    # 没有任何可选外部服务。
    for row in page._route_rows:
        assert row["endpoint"].count() == 0

    guide_btn.click()
    assert "runtime_settings" in ctx.navigated


def test_active_cloud_routes_show_warning_banner(qapp: QApplication) -> None:
    stages = [
        make_stage("script", mode="cloud", endpoint_id="ep1"),
        make_stage("voice", mode="cloud", endpoint_id="ep1"),
        make_stage("keyframe"),
    ]
    routing = make_routing(
        stages,
        [make_ep("ep1", "云端服务", ["m"])],
        has_cloud_routes=True,
        active_cloud_stages=["script", "voice"],
    )
    page, drama, _ctx = build_page(qapp, routing)

    joined = "\n".join(_labels(page))
    assert "已启用云端" in joined
    assert "剧本 / 分镜" in joined
    assert "配音 / 音效" in joined
    assert "素材将发送到外部服务" in joined


def test_simple_mode_shows_one_line_notice_without_panel(qapp: QApplication) -> None:
    stages = [make_stage("voice", mode="cloud")]
    routing = make_routing(
        stages,
        [make_ep("ep1", "云端服务", ["m"])],
        has_cloud_routes=True,
        active_cloud_stages=["voice"],
    )
    page, drama, _ctx = build_page(qapp, routing, mode="simple")

    joined = "\n".join(_labels(page))
    assert "已启用云端" in joined
    assert "配音 / 音效" in joined

    # 简单模式不展示完整路由配置面板。
    assert "分环节模型路由" not in joined
    assert page._route_rows == []
    assert not any(b.text() == "保存" for b in _buttons(page))


def test_simple_mode_without_cloud_keeps_light_note(qapp: QApplication) -> None:
    stages = [make_stage("voice")]
    routing = make_routing(stages, [make_ep("ep1", "云端服务", ["m"])])
    page, drama, _ctx = build_page(qapp, routing, mode="simple")

    joined = "\n".join(_labels(page))
    assert "已启用云端" not in joined
