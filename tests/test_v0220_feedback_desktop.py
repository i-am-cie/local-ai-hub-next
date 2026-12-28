"""v0.22.0 回归测试：桌面端「问题与建议」页面。

覆盖：导航注册、控件实例化、预览弹窗与提交、校验中文提示、离线暂存队列、
未配置远程时绑定的中文指引、工单详情时间线、反馈服务设置弹窗、服务不可用降级。
"""

from __future__ import annotations

import os
import time
import types
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QLabel,
    QPushButton,
)

from local_ai_hub.desktop.main_window import (  # noqa: E402
    LEGACY_PAGE_KEYS,
    NAV_GROUPS,
    PAGE_META,
    PAGE_MODULES,
    SIMPLE_NAV_GROUPS,
    SIMPLE_PAGE_META,
)
from local_ai_hub.desktop.pages import feedback as feedback_ui  # noqa: E402
from local_ai_hub.feedback.service import FeedbackService  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    from local_ai_hub.desktop.theme import apply_theme

    app = QApplication.instance() or QApplication(["local-ai-hub-v0220-tests"])
    apply_theme(app)
    return app


def wait_until(qapp: QApplication, predicate: Any, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("等待异步条件超时")


class FakeCtx:
    """最小 MainWindow 桩：记录导航与 toast，支持简单 / 专业模式标记。"""

    def __init__(self, mode: str = "complex") -> None:
        self._mode = mode
        self.navigated: list[tuple[Any, Any]] = []
        self.toasts: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def navigate(self, key: str, params: dict[str, Any] | None = None) -> None:
        self.navigated.append((key, params))

    def toast(self, *args: Any, **kwargs: Any) -> None:
        self.toasts.append((args, kwargs))


def _make_container(tmp_path: Path) -> types.SimpleNamespace:
    service = FeedbackService(tmp_path / "feedback-data")
    return types.SimpleNamespace(feedback=service, settings=None)


def _open_page(container: types.SimpleNamespace, qapp: QApplication, mode: str = "complex"):
    ctx = FakeCtx(mode=mode)
    page = feedback_ui.FeedbackPage(container, ctx)
    page.on_show({})
    wait_until(qapp, lambda: page._loaded)
    return page, ctx


def _fill_valid_form(page: feedback_ui.FeedbackPage) -> None:
    page._title_edit.setText("应用启动后闪退")
    page._desc_edit.setPlainText("双击图标后窗口一闪而过，没有留下任何可用窗口。")
    page._steps_edit.setPlainText("1. 启动软件\n2. 等待主窗口出现")
    page._expected_edit.setPlainText("主窗口正常打开")
    page._actual_edit.setPlainText("窗口闪退")
    page._contact_check.setChecked(True)
    page._contact_edit.setText("QQ: 123456")


def _toast_texts(ctx: FakeCtx) -> list[str]:
    return [str(args[0]) if args else "" for args, _kwargs in ctx.toasts]


def test_navigation_registration_covers_both_modes() -> None:
    complex_keys = [key for _group, _label, _icon, children in NAV_GROUPS for key, _t, _i in children]
    simple_keys = [key for _group, _label, _icon, children in SIMPLE_NAV_GROUPS for key, _t, _i in children]
    assert "feedback" in complex_keys
    assert "feedback" in simple_keys
    # v0.24.1: 一级入口，位于「设置」上方；v0.29.0 起「云服务」独立位于问题与建议与设置之间。
    complex_groups = [g[0] for g in NAV_GROUPS]
    assert complex_groups.index("feedback") == complex_groups.index("cloud") - 1
    assert complex_groups.index("cloud") == complex_groups.index("preferences") - 1
    simple_groups = [g[0] for g in SIMPLE_NAV_GROUPS]
    assert simple_groups.index("feedback") == simple_groups.index("cloud") - 1
    assert simple_groups.index("cloud") == simple_groups.index("preferences") - 1
    assert [c[0] for c in next(g for g in NAV_GROUPS if g[0] == "feedback")[3]] == ["feedback"]
    assert [c[0] for c in next(g for g in SIMPLE_NAV_GROUPS if g[0] == "feedback")[3]] == ["feedback"]
    assert "feedback" not in [c[0] for g in NAV_GROUPS if g[0] == "preferences" for c in g[3]]
    assert "feedback" not in [c[0] for g in SIMPLE_NAV_GROUPS if g[0] == "preferences" for c in g[3]]

    assert "feedback" in PAGE_MODULES
    assert "feedback" in LEGACY_PAGE_KEYS
    assert "feedback" in PAGE_META
    assert "feedback" in SIMPLE_PAGE_META

    module_name, class_name = PAGE_MODULES["feedback"]
    assert module_name == "local_ai_hub.desktop.pages.feedback"
    assert class_name == "FeedbackPage"
    assert PAGE_META["feedback"][0] == "问题与建议"
    assert SIMPLE_PAGE_META["feedback"][0] == "问题与建议"


def test_page_instantiates_controls_and_mode_buttons(qapp: QApplication, tmp_path: Path) -> None:
    container = _make_container(tmp_path)
    page, _ctx = _open_page(container, qapp)

    assert page._type_combo.count() > 0
    assert page._title_edit is not None
    assert page._desc_edit is not None
    assert page._steps_edit is not None
    assert page._preview_btn.text() == "预览并提交"
    assert page._settings_btn.isVisibleTo(page)

    # 简单模式隐藏「反馈服务设置」按钮。
    simple_page, _simple_ctx = _open_page(container, qapp, mode="simple")
    assert not simple_page._settings_btn.isVisibleTo(simple_page)


def test_submit_preview_shows_content_then_list(qapp: QApplication, tmp_path: Path) -> None:
    container = _make_container(tmp_path)
    page, ctx = _open_page(container, qapp)
    _fill_valid_form(page)

    page._open_preview()
    wait_until(qapp, lambda: page.findChild(feedback_ui.FeedbackPreviewDialog) is not None)
    dialog = page.findChild(feedback_ui.FeedbackPreviewDialog)
    dialog_text = " ".join(w.text() for w in dialog.findChildren(QLabel))
    assert "应用启动后闪退" in dialog_text
    assert "发送目标" in dialog_text
    assert "环境摘要" in dialog_text

    confirm = next(b for b in dialog.findChildren(QPushButton) if b.text() == "确认提交")
    confirm.click()
    wait_until(qapp, lambda: len(page._items) > 0)

    tickets = container.feedback.list_tickets()
    assert tickets["total"] == 1
    assert tickets["items"][0]["title"] == "应用启动后闪退"
    assert tickets["items"][0]["status"] == "pending"
    assert any("已提交" in text for text in _toast_texts(ctx))


def test_validation_error_shows_chinese_hint_no_dialog(qapp: QApplication, tmp_path: Path) -> None:
    container = _make_container(tmp_path)
    page, ctx = _open_page(container, qapp)

    page._title_edit.setText("短")
    page._desc_edit.setPlainText("太短")
    page._open_preview()
    wait_until(qapp, lambda: bool(ctx.toasts))

    joined = " ".join(_toast_texts(ctx))
    assert "标题" in joined or "描述" in joined
    assert page.findChild(feedback_ui.FeedbackPreviewDialog) is None


def test_offline_queue_shows_outbox_bar(qapp: QApplication, tmp_path: Path) -> None:
    container = _make_container(tmp_path)
    service = container.feedback
    service.update_config({"backend": "remote", "remote_url": "https://127.0.0.1:9", "timeout_seconds": 2})

    page, ctx = _open_page(container, qapp)
    _fill_valid_form(page)

    page._open_preview()
    wait_until(qapp, lambda: page.findChild(feedback_ui.FeedbackPreviewDialog) is not None)
    dialog = page.findChild(feedback_ui.FeedbackPreviewDialog)
    confirm = next(b for b in dialog.findChildren(QPushButton) if b.text() == "确认提交")
    confirm.click()

    wait_until(qapp, lambda: page._outbox_bar_widget.isVisibleTo(page))
    assert "1 条反馈" in page._outbox_label.text()
    result = service.list_tickets()
    assert result["outbox_count"] == 1
    assert result["backend"] == "remote"
    assert any("暂存" in text for text in _toast_texts(ctx))


def test_bind_without_remote_shows_chinese_hint_and_no_browser(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtGui import QDesktopServices

    opened: list[Any] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url))

    container = _make_container(tmp_path)
    page, ctx = _open_page(container, qapp)
    page._bind_qq_btn.click()

    wait_until(qapp, lambda: bool(ctx.toasts))
    joined = " ".join(_toast_texts(ctx))
    assert "自建反馈服务" in joined
    assert opened == []


def test_detail_dialog_shows_timeline(qapp: QApplication, tmp_path: Path) -> None:
    container = _make_container(tmp_path)
    page, _ctx = _open_page(container, qapp)
    _fill_valid_form(page)

    page._open_preview()
    wait_until(qapp, lambda: page.findChild(feedback_ui.FeedbackPreviewDialog) is not None)
    dialog = page.findChild(feedback_ui.FeedbackPreviewDialog)
    confirm = next(b for b in dialog.findChildren(QPushButton) if b.text() == "确认提交")
    confirm.click()
    wait_until(qapp, lambda: len(page._items) > 0)

    ticket = page._items[0]["ticket"]
    page._open_detail(ticket)
    wait_until(qapp, lambda: page.findChild(feedback_ui.FeedbackDetailDialog) is not None)
    detail = page.findChild(feedback_ui.FeedbackDetailDialog)
    detail_text = " ".join(w.text() for w in detail.findChildren(QLabel))
    assert "处理进度" in detail_text
    assert "应用启动后闪退" in detail_text

    record = container.feedback.get_ticket(ticket)
    assert len(record.get("events") or []) >= 1


def test_settings_dialog_loads_config_and_reports_unreachable(qapp: QApplication, tmp_path: Path) -> None:
    container = _make_container(tmp_path)
    page, _ctx = _open_page(container, qapp)
    service = container.feedback
    service.update_config({"backend": "remote", "remote_url": "https://127.0.0.1:9", "timeout_seconds": 2})

    dialog = feedback_ui.FeedbackSettingsDialog(page.window(), service, on_saved=lambda: None)
    assert dialog._url_edit.text() == "https://127.0.0.1:9"
    assert dialog._timeout_spin.value() == 2
    assert dialog._logs_check.isChecked() is True

    dialog._test_connection()
    wait_until(qapp, lambda: "失败" in dialog._message_label.text() or "无法连接" in dialog._message_label.text())
    assert "无法连接" in dialog._message_label.text() or "连接失败" in dialog._message_label.text()
    dialog.close()


def test_missing_feedback_service_degrades_gracefully(qapp: QApplication, tmp_path: Path) -> None:
    container = types.SimpleNamespace(feedback=None, settings=None)
    page, ctx = _open_page(container, qapp)
    assert page._service is None
    assert page._loaded is True
    assert not page._list_layout.isEmpty()
    assert not ctx.toasts
