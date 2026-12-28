"""v0.23.0 回归测试：反馈页元信息附件 + 只读反馈洞察面板。

覆盖：附件选择对话框/校验(数量、后缀、大小)/移除/预览确认、文件名脱敏、
payload→preview→submit 契约一致（仅 name/size，无文件内容）；洞察面板
（service.insights 只读、空态/有数据态/刷新、简单模式隐藏、远程后端不取数、
不暴露管理员令牌）。
"""

from __future__ import annotations

import base64
import os
import struct
import time
import types
import zlib
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QFileDialog,
    QLabel,
    QPushButton,
)

from local_ai_hub.desktop.pages import feedback as feedback_ui  # noqa: E402
from local_ai_hub.feedback.models import (  # noqa: E402
    LIMITS,
    normalize_attachments,
)
from local_ai_hub.feedback.service import FeedbackService  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    from local_ai_hub.desktop.theme import apply_theme

    app = QApplication.instance() or QApplication(["local-ai-hub-v0230-feedback-tests"])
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
    page._title_edit.setText("附件提交测试")
    page._desc_edit.setPlainText("上传附件后应用出现异常退出的问题描述。")
    page._contact_check.setChecked(False)


def _toast_texts(ctx: FakeCtx) -> list[str]:
    return [str(args[0]) if args else "" for args, _kwargs in ctx.toasts]


def _make_file(tmp_path: Path, name: str, size: int = 64) -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.write(b"x" * size)
    return path


def _minimal_png() -> bytes:
    def chunk(ctype: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


def _payload(**extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "bug",
        "title": "批量导入后窗口闪退",
        "description": "点击批量导入并选择目录后，应用立即退出且没有错误提示。",
        "repro_steps": "1. 打开批量导入\n2. 选择目录",
        "expected": "开始导入",
        "actual": "窗口闪退",
    }
    payload.update(extra)
    return payload


# ------------------------------------------------------------------ models
def test_normalize_attachments_contract_metadata_only() -> None:
    items = [
        {"name": r"C:\Users\alice\Desktop\shot.png", "size": 1024},
        {"name": "run.log", "size": 2048},
        {"name": "clip.mp4", "size": 4096},
        {"name": "extra.txt", "size": 10},  # 超过 3 个上限
    ]
    normalized = normalize_attachments(items)
    assert normalized == [
        {"name": "shot.png", "size": 1024},
        {"name": "run.log", "size": 2048},
        {"name": "clip.mp4", "size": 4096},
    ]
    for item in normalized:
        assert set(item.keys()) == {"name", "size"}

    # 后缀白名单 / 大小上限 / 类型校验
    assert normalize_attachments([{"name": "evil.exe", "size": 10}]) == []
    assert normalize_attachments([{"name": "big.zip", "size": LIMITS["attachment_size_max"] + 1}]) == []
    assert normalize_attachments([{"name": "ok.zip", "size": LIMITS["attachment_size_max"]}]) == [
        {"name": "ok.zip", "size": LIMITS["attachment_size_max"]}
    ]
    assert normalize_attachments(["not-a-dict"]) == []
    # 文件名脱敏（密钥样式不得原样保留）
    sanitized = normalize_attachments([{"name": "sk-abcdef1234567890abcdef.log", "size": 1}])
    assert sanitized and "abcdef1234567890" not in sanitized[0]["name"]


# -------------------------------------------------------------- attachments
def test_choose_attachments_via_dialog_payload_preview_submit(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container = _make_container(tmp_path)
    page, ctx = _open_page(container, qapp)
    png_bytes = _minimal_png()
    first = tmp_path / "shot.png"
    first.write_bytes(png_bytes)
    second = _make_file(tmp_path, "run.log", 2048)

    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileNames",
        staticmethod(lambda *args, **kwargs: ([str(first), str(second)], "支持的附件")),
    )
    page._attach_add_btn.click()

    assert len(page._attachments) == 2
    first_item, second_item = page._attachments
    assert first_item["name"] == "shot.png"
    assert first_item["size"] == len(png_bytes)
    assert first_item["mime"] == "image/png"
    assert first_item["kind"] == "image"
    assert isinstance(first_item["data"], bytes) and len(first_item["data"]) == len(png_bytes)
    assert second_item["name"] == "run.log"
    assert second_item["kind"] == "log"
    assert isinstance(second_item["data"], bytes)
    assert len(page._attachment_row_widgets) == 2
    row_text = " ".join(w.text() for w in page._attach_holder.findChildren(QLabel))
    assert "shot.png" in row_text and "run.log" in row_text
    assert "将上传内容" in row_text

    _fill_valid_form(page)
    payload = page._build_payload()
    payload_attachments = payload["attachments"]
    assert payload_attachments[0]["name"] == "shot.png"
    assert "content_b64" in payload_attachments[0]
    assert base64.b64decode(payload_attachments[0]["content_b64"]) == first_item["data"]
    assert "content_b64" in payload_attachments[1]

    page._open_preview()
    wait_until(qapp, lambda: page.findChild(feedback_ui.FeedbackPreviewDialog) is not None)
    dialog = page.findChild(feedback_ui.FeedbackPreviewDialog)
    dialog_text = " ".join(w.text() for w in dialog.findChildren(QLabel))
    assert "shot.png" in dialog_text
    assert "将上传文件内容" in dialog_text
    assert "不上传文件内容" not in dialog_text
    assert "附件（将上传文件内容）：shot.png" in dialog._preview_text()

    # 有内容附件需要勾选同意后才能确认提交
    assert dialog._need_consent is True
    dialog._consent_check.setChecked(True)
    confirm = next(b for b in dialog.findChildren(QPushButton) if b.text() == "确认提交")
    assert confirm.isEnabled()
    confirm.click()
    wait_until(qapp, lambda: len(page._items) > 0)

    tickets = container.feedback.list_tickets()
    assert tickets["total"] == 1
    record = container.feedback.get_ticket(tickets["items"][0]["ticket"])
    assert record is not None
    for attachment in record["attachments"]:
        assert "content_b64" not in attachment
        assert attachment.get("has_content") is True
    assert any("已提交" in text for text in _toast_texts(ctx))

    # 详情弹窗应展示已上传附件
    page._open_detail(tickets["items"][0]["ticket"])
    wait_until(qapp, lambda: page.findChild(feedback_ui.FeedbackDetailDialog) is not None)
    detail = page.findChild(feedback_ui.FeedbackDetailDialog)
    detail_text = " ".join(w.text() for w in detail.findChildren(QLabel))
    assert "shot.png" in detail_text
    assert "已上传文件内容" in detail_text


def test_attachment_validation_count_suffix_size_and_remove(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container = _make_container(tmp_path)
    page, ctx = _open_page(container, qapp)

    # 不支持的后缀
    bad = _make_file(tmp_path, "tool.exe", 16)
    page._add_attachment_paths([str(bad)])
    assert page._attachments == []
    assert any("不支持的文件类型" in text for text in _toast_texts(ctx))

    # 超过单文件 10MB 上限
    big = tmp_path / "huge.zip"
    with big.open("wb") as handle:
        handle.truncate(LIMITS["attachment_size_max"] + 1)
    page._add_attachment_paths([str(big)])
    assert page._attachments == []
    assert any("文件过大" in text for text in _toast_texts(ctx))

    # 数量上限 3 + 移除
    files = [_make_file(tmp_path, f"ok{i}.txt", 10 + i) for i in range(4)]
    page._add_attachment_paths([str(p) for p in files])
    assert [a["name"] for a in page._attachments] == ["ok0.txt", "ok1.txt", "ok2.txt"]
    assert any("最多只能添加 3 个附件" in text for text in _toast_texts(ctx))

    page._remove_attachment(1)
    assert [a["name"] for a in page._attachments] == ["ok0.txt", "ok2.txt"]
    assert len(page._attachment_row_widgets) == 2

    # 点击行内「移除」按钮
    remove_buttons = [b for b in page._attach_holder.findChildren(QPushButton) if b.text() == "移除"]
    remove_buttons[0].click()
    assert [a["name"] for a in page._attachments] == ["ok2.txt"]
    remaining = page._build_payload()["attachments"]
    assert remaining == [{"name": "ok2.txt", "size": 12, "content_b64": remaining[0]["content_b64"]}]
    assert base64.b64decode(remaining[0]["content_b64"]) == page._attachments[0]["data"]


def test_attachment_filename_sanitized_before_payload_and_preview(qapp: QApplication, tmp_path: Path) -> None:
    container = _make_container(tmp_path)
    page, _ctx = _open_page(container, qapp)
    secret_file = _make_file(tmp_path, "sk-abcdef1234567890abcdef.log", 32)
    page._add_attachment_paths([str(secret_file)])
    assert len(page._attachments) == 1
    sent_name = str(page._attachments[0]["name"])
    assert "abcdef1234567890" not in sent_name
    assert "sk-***" in sent_name
    assert page._build_payload()["attachments"][0]["name"] == sent_name


# ----------------------------------------------------------------- insights
def test_service_insights_is_read_only_snapshot(tmp_path: Path) -> None:
    service = FeedbackService(tmp_path / "fb")
    try:
        first = service.submit(_payload())
        second = service.submit(_payload())
        before = [service.get_ticket(first["ticket"]), service.get_ticket(second["ticket"])]
        assert all(record is not None for record in before)
        triage_file = tmp_path / "fb" / "feedback_triage.json"
        assert not triage_file.exists()

        snapshot = service.insights(top_limit=5)
        assert snapshot["source"] == "local"
        assert snapshot["total"] == 2
        assert snapshot["kept"] >= 1
        assert snapshot["duplicate_count"] >= 1
        assert snapshot["duplicate_items"]
        assert snapshot["priority_counts"]
        assert snapshot["top_items"]
        top = snapshot["top_items"][0]
        assert top["ticket"]
        assert top["suggested_action"]
        assert "反馈" in snapshot["markdown"]

        # 只读：工单内容、事件与分拣缓存均未被写入
        after = [service.get_ticket(first["ticket"]), service.get_ticket(second["ticket"])]
        for old, new in zip(before, after, strict=True):
            assert old is not None and new is not None
            assert old["status"] == new["status"]
            assert len(old.get("events") or []) == len(new.get("events") or [])
            assert old.get("triage") == new.get("triage")
        assert not triage_file.exists()
    finally:
        service.close()


def test_insights_panel_empty_then_populated_and_refresh(qapp: QApplication, tmp_path: Path) -> None:
    container = _make_container(tmp_path)
    page, ctx = _open_page(container, qapp)
    wait_until(qapp, lambda: page._insights_loaded)
    assert page._insights_card.isVisibleTo(page)
    assert "还没有反馈工单" in page._insights_status.text()
    assert not page._insights_copy_btn.isEnabled()
    assert page._insights_top_layout.count() == 0

    service = container.feedback
    service.submit(_payload())
    service.submit(_payload())
    page._insights_btn.click()
    wait_until(qapp, lambda: "共 2 条" in page._insights_status.text())

    status = page._insights_status.text()
    assert "数据来源：本机反馈数据库（只读）" in status
    assert "有效保留" in status and "重复合并" in status
    assert "优先级分布：" in page._insights_priority.text()
    assert "模块分布：" in page._insights_priority.text()
    assert page._insights_top_layout.count() >= 2
    card_text = " ".join(w.text() for w in page._insights_card.findChildren(QLabel))
    assert "优先处理" in card_text
    assert "建议：" in card_text
    assert "重复合并 1 条" in page._insights_extra.text()
    assert "噪声" in page._insights_extra.text()
    assert page._insights_copy_btn.isEnabled()

    page._copy_insights_report()
    assert any("已复制完整反馈洞察报告" in text for text in _toast_texts(ctx))


def test_insights_hidden_in_simple_mode(qapp: QApplication, tmp_path: Path) -> None:
    container = _make_container(tmp_path)
    page, _ctx = _open_page(container, qapp, mode="simple")
    assert not page._insights_card.isVisibleTo(page)
    assert page._insights_card.isHidden()
    assert page._insights_loaded is False
    page._load_insights()
    assert page._insights_loaded is False


def test_insights_remote_backend_uses_no_admin_token_and_no_fetch(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LAH_FEEDBACK_ADMIN_TOKEN", "admin-secret-token-xyz")
    container = _make_container(tmp_path)
    service = container.feedback
    service.update_config({"backend": "remote", "remote_url": "https://127.0.0.1:9", "timeout_seconds": 2})
    service.submit(_payload())  # 即使本机有未同步数据，远程模式也不在面板展示
    page, _ctx = _open_page(container, qapp)
    wait_until(qapp, lambda: page._insights_loaded)

    status = page._insights_status.text()
    assert "自建服务" in status
    assert "管理员令牌" in status
    assert "admin-secret-token-xyz" not in status
    assert not page._insights_copy_btn.isEnabled()
    assert page._insights_top_layout.count() == 0
    assert page._insights_extra.text() == ""
