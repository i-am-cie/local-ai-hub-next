"""v0.24.0 回归测试：桌面端真实附件上传、预览确认、详情展示与 Supabase 设置。

覆盖：
- 选文件后内存持有字节、数量/后缀/大小校验（含 10MB 边界）、移除；
- payload 携带 content_b64 且解码与原字节一致，界面/复制文本不暴露 base64；
- 预览弹窗：有内容附件需勾选同意才能提交，无附件时按钮可用；
- 详情弹窗：已上传附件与旧版仅元信息记录都能正常展示；
- 设置弹窗：Supabase 后端选项、URL/公开 key 补丁、空 key 不改写、错误提示；
- 洞察面板在 remote/supabase 后端不取本机数据。

测试均离线运行（LAH_DISABLE_NETWORK=1），文件操作落在 tmp_path；UI 契约以 stub
服务验证，仅少量用例跑真实本地 FeedbackService。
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
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QLabel,
    QPushButton,
)

from local_ai_hub.desktop.pages import feedback as feedback_ui  # noqa: E402
from local_ai_hub.feedback.models import LIMITS, FeedbackError  # noqa: E402
from local_ai_hub.feedback.service import FeedbackService  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    from local_ai_hub.desktop.theme import apply_theme

    app = QApplication.instance() or QApplication(["local-ai-hub-v0240-feedback-desktop"])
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
        self.toasts: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def toast(self, *args: Any, **kwargs: Any) -> None:
        self.toasts.append((args, kwargs))

    def navigate(self, key: str, params: dict[str, Any] | None = None) -> None:
        return None


class StubService:
    """最小反馈服务桩：记录配置更新与洞察调用，不发任何网络请求。"""

    def __init__(self, cfg: dict[str, Any] | None = None) -> None:
        self._cfg = dict(cfg or {})
        self.updates: list[dict[str, Any]] = []
        self.insights_called = False
        self.update_raises: Exception | None = None

    def public_config(self) -> dict[str, Any]:
        return dict(self._cfg)

    def list_tickets(self) -> dict[str, Any]:
        return {"items": [], "outbox": [], "account": {}, "type_options": [], "total": 0}

    def insights(self, **_kwargs: Any) -> dict[str, Any]:
        self.insights_called = True
        return {"total": 0, "markdown": ""}

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        if self.update_raises is not None:
            raise self.update_raises
        self.updates.append(dict(patch))
        return {}

    def remote_health(self) -> dict[str, Any]:
        return {"ok": True, "message": "连接完成"}


def _make_container(service: Any) -> types.SimpleNamespace:
    return types.SimpleNamespace(feedback=service, settings=None)


def _open_page(container: types.SimpleNamespace, qapp: QApplication, mode: str = "complex"):
    ctx = FakeCtx(mode=mode)
    page = feedback_ui.FeedbackPage(container, ctx)
    page.on_show({})
    wait_until(qapp, lambda: page._loaded)
    return page, ctx


def _write_file(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _png_chunk(ctype: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)


def _tiny_png(with_metadata: bool = True) -> bytes:
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    chunks = [b"\x89PNG\r\n\x1a\n", _png_chunk(b"IHDR", ihdr)]
    if with_metadata:
        chunks.append(_png_chunk(b"tEXt", b"Comment\x00GPS:31.23N 109.57E"))
        chunks.append(_png_chunk(b"eXIf", b"Exif\x00\x00GPS"))
    chunks.append(_png_chunk(b"IDAT", idat))
    chunks.append(_png_chunk(b"IEND", b""))
    return b"".join(chunks)


def _toast_texts(ctx: FakeCtx) -> list[str]:
    return [str(args[0]) if args else "" for args, _kwargs in ctx.toasts]


# ------------------------------------------------------- 选文件与校验（真实本地服务）
def test_add_attachment_paths_reads_bytes_and_payload_b64(qapp: QApplication, tmp_path: Path) -> None:
    service = FeedbackService(tmp_path / "feedback-data")
    container = _make_container(service)
    page, _ctx = _open_page(container, qapp)

    log = _write_file(tmp_path, "run.log", b"2026-12-27 start\nsk-abcdef1234567890abcdef\n")
    png = _write_file(tmp_path, "shot.png", _tiny_png())

    page._add_attachment_paths([str(log), str(png)])
    assert len(page._attachments) == 2

    log_item, png_item = page._attachments
    assert log_item["name"] == "run.log"
    assert log_item["kind"] == "log"
    assert log_item["mime"] == "text/plain"
    assert isinstance(log_item["data"], bytes)
    assert log_item["data"] == log.read_bytes()

    assert png_item["name"] == "shot.png"
    assert png_item["kind"] == "image"
    assert png_item["mime"] == "image/png"
    assert isinstance(png_item["data"], bytes)

    payload = page._build_payload()
    attachments = payload["attachments"]
    assert base64.b64decode(attachments[0]["content_b64"]) == log_item["data"]
    assert base64.b64decode(attachments[1]["content_b64"]) == png_item["data"]
    assert set(attachments[0].keys()) == {"name", "size", "content_b64"}


def test_size_boundary_exactly_10mb_passes_and_over_rejected(qapp: QApplication, tmp_path: Path) -> None:
    service = FeedbackService(tmp_path / "feedback-data")
    container = _make_container(service)
    page, ctx = _open_page(container, qapp)

    max_size = LIMITS["attachment_size_max"]
    exact_txt = _write_file(tmp_path, "exact.txt", b"a" * max_size)
    exact_zip = _write_file(tmp_path, "exact.zip", b"PK\x03\x04" + b"\x00" * (max_size - 4))
    page._add_attachment_paths([str(exact_txt), str(exact_zip)])
    assert len(page._attachments) == 2  # 刚好 10MB 必须通过

    over = _write_file(tmp_path, "over.txt", b"b" * (max_size + 1))
    page._add_attachment_paths([str(over)])
    assert len(page._attachments) == 2
    joined = " ".join(_toast_texts(ctx))
    assert "10MB" in joined or "10.0 MB" in joined
    assert "上限" in joined


def test_count_limit_illegal_suffix_and_remove(qapp: QApplication, tmp_path: Path) -> None:
    service = FeedbackService(tmp_path / "feedback-data")
    container = _make_container(service)
    page, ctx = _open_page(container, qapp)

    # 非法后缀拒绝
    bad = _write_file(tmp_path, "tool.exe", b"MZ\x00\x00")
    page._add_attachment_paths([str(bad)])
    assert page._attachments == []
    assert any("不支持的文件类型" in text for text in _toast_texts(ctx))

    # 数量上限：4 个只保留 3 个
    files = [_write_file(tmp_path, f"ok{i}.txt", b"x" * (10 + i)) for i in range(4)]
    page._add_attachment_paths([str(p) for p in files])
    assert [a["name"] for a in page._attachments] == ["ok0.txt", "ok1.txt", "ok2.txt"]
    assert any("最多只能添加 3 个附件" in text for text in _toast_texts(ctx))

    # 移除
    page._remove_attachment(1)
    assert [a["name"] for a in page._attachments] == ["ok0.txt", "ok2.txt"]
    remove_buttons = [b for b in page._attach_holder.findChildren(QPushButton) if b.text() == "移除"]
    remove_buttons[0].click()
    assert [a["name"] for a in page._attachments] == ["ok2.txt"]


# ------------------------------------------------------- 真实本地预览 / 提交流程
def test_real_local_preview_sanitizes_log_and_strips_png(qapp: QApplication, tmp_path: Path) -> None:
    service = FeedbackService(tmp_path / "feedback-data")
    container = _make_container(service)
    page, ctx = _open_page(container, qapp)

    raw_log = (
        rb"2026-12-27 ERROR failed at C:\Users\alice\private\proj\secret.txt"
        b"\napi_key=sk-abcdef1234567890abcdef\n/home/bob/secret/file.py\n"
    )
    log = _write_file(tmp_path, "app.log", raw_log)
    png = _write_file(tmp_path, "shot.png", _tiny_png())
    page._add_attachment_paths([str(log), str(png)])

    page._title_edit.setText("附件脱敏与元数据剥离验证")
    page._desc_edit.setPlainText("验证日志脱敏、图片去 EXIF/GPS 后再提交到本机数据库的流程。")

    page._open_preview()
    wait_until(qapp, lambda: page.findChild(feedback_ui.FeedbackPreviewDialog) is not None)
    dialog = page.findChild(feedback_ui.FeedbackPreviewDialog)

    payload_attachments = dialog._preview["payload"]["attachments"]
    log_item = next(a for a in payload_attachments if a["name"] == "app.log")
    png_item = next(a for a in payload_attachments if a["name"] == "shot.png")
    assert log_item.get("sanitized") is True
    assert png_item.get("metadata") == "stripped"

    # 预览弹窗：有内容附件必须勾选同意
    assert dialog._need_consent is True
    assert dialog._consent_check is not None
    assert dialog._consent_check.isChecked() is False
    assert dialog._confirm_btn.isEnabled() is False
    dialog_text = " ".join(w.text() for w in dialog.findChildren(QLabel))
    assert "附件内容不会全部自动脱敏" in dialog_text
    assert "content_b64" not in dialog._preview_text()

    dialog._consent_check.setChecked(True)
    assert dialog._confirm_btn.isEnabled() is True
    confirm = next(b for b in dialog.findChildren(QPushButton) if b.text() == "确认提交")
    confirm.click()
    wait_until(qapp, lambda: len(page._items) > 0)

    record = service.get_ticket(page._items[0]["ticket"])
    assert record is not None
    for attachment in record["attachments"]:
        assert "content_b64" not in attachment
        assert attachment.get("has_content") is True

    # 若服务把附件落盘，校验磁盘内容已脱敏 / 无元数据（不强依赖落盘路径契约）
    log_record = next(a for a in record["attachments"] if a["name"] == "app.log")
    if log_record.get("storage_path"):
        stored = Path(service.data_dir) / log_record["storage_path"]
        if stored.exists():
            text = stored.read_text(encoding="utf-8", errors="replace")
            assert "alice" not in text
            assert "sk-abcdef1234567890abcdef" not in text


# ------------------------------------------------------- 预览弹窗单元契约
def _preview_payload(attachments: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "payload": {
            "title": "预览契约",
            "type": "bug",
            "description": "预览弹窗附件展示契约。",
            "attachments": attachments,
        },
        "will_send_to": "本机数据库",
        "warnings": [],
    }


def test_preview_dialog_requires_consent_for_content_attachments(qapp: QApplication) -> None:
    called: list[bool] = []
    attachments = [
        {
            "name": "run.log",
            "size": 40,
            "kind": "log",
            "mime": "text/plain",
            "has_content": True,
            "sanitized": True,
        },
        {
            "name": "shot.png",
            "size": 80,
            "kind": "image",
            "mime": "image/png",
            "has_content": True,
            "metadata": "stripped",
        },
        {
            "name": "weird.png",
            "size": 60,
            "kind": "image",
            "mime": "image/png",
            "has_content": True,
            "metadata": "unverified",
        },
    ]
    dialog = feedback_ui.FeedbackPreviewDialog(
        None, _preview_payload(attachments), on_confirm=lambda: called.append(True)
    )

    assert dialog._need_consent is True
    assert dialog._confirm_btn.isEnabled() is False

    # 未勾选不能触发回调
    dialog._confirm()
    assert called == []

    dialog._consent_check.setChecked(True)
    assert dialog._confirm_btn.isEnabled() is True
    dialog._confirm()
    assert called == [True]

    text = dialog._preview_text()
    assert "附件（将上传文件内容）：run.log" in text
    assert "将上传文件内容" in text
    assert "content_b64" not in text
    joined_labels = " ".join(w.text() for w in dialog.findChildren(QLabel))
    assert "未能自动去除元数据" in joined_labels


def test_preview_dialog_legacy_metadata_and_no_attachment(qapp: QApplication) -> None:
    # 旧版仅元信息条目：不需要同意勾选，按钮可用
    legacy = _preview_payload([{"name": "old.png", "size": 100}])
    dialog = feedback_ui.FeedbackPreviewDialog(None, legacy, on_confirm=lambda: None)
    assert dialog._need_consent is False
    assert dialog._consent_check is None
    assert dialog._confirm_btn.isEnabled() is True
    dialog._confirm()  # 不应被拦截

    # 无附件：按钮可用，复制文本显示“无”
    empty = _preview_payload([])
    empty_dialog = feedback_ui.FeedbackPreviewDialog(None, empty, on_confirm=lambda: None)
    assert empty_dialog._need_consent is False
    assert empty_dialog._confirm_btn.isEnabled() is True
    assert "附件（将上传文件内容）：无" in empty_dialog._preview_text()


# ------------------------------------------------------- 详情弹窗展示契约
def test_detail_dialog_shows_uploaded_and_legacy_attachments(qapp: QApplication) -> None:
    uploaded = {
        "title": "已上传附件",
        "attachments": [
            {
                "name": "shot.png",
                "size": 80,
                "kind": "image",
                "mime": "image/png",
                "has_content": True,
                "metadata": "stripped",
                "storage_path": "fb/00_abcd1234.png",
                "sha256": "a" * 64,
            },
            {"name": "run.log", "size": 40, "kind": "log", "has_content": True, "sanitized": True},
        ],
    }
    detail = feedback_ui.FeedbackDetailDialog(None, uploaded)
    text = " ".join(w.text() for w in detail.findChildren(QLabel))
    assert "附件（已上传文件内容，保存在反馈存储中）" in text
    assert "已去元数据" in text
    assert "已存储" in text
    assert "a" * 64 not in text  # 不展示 sha256 全串
    assert "fb/00_abcd1234.png" not in text  # 不暴露存储路径

    legacy = {"title": "旧版记录", "attachments": [{"name": "old.png", "size": 100}]}
    legacy_detail = feedback_ui.FeedbackDetailDialog(None, legacy)
    legacy_text = " ".join(w.text() for w in legacy_detail.findChildren(QLabel))
    assert "附件（仅文件信息，旧版记录）" in legacy_text
    assert "old.png" in legacy_text


# ------------------------------------------------------- 设置弹窗：Supabase
def test_settings_dialog_lists_supabase_backend(qapp: QApplication) -> None:
    service = StubService({"backend": "local"})
    dialog = feedback_ui.FeedbackSettingsDialog(None, service, on_saved=lambda: None)
    data = [dialog._backend_combo.itemData(i) for i in range(dialog._backend_combo.count())]
    assert "local" in data and "remote" in data and "supabase" in data


def test_settings_patch_supabase_url_and_anon_key(qapp: QApplication) -> None:
    service = StubService({"backend": "local"})
    dialog = feedback_ui.FeedbackSettingsDialog(None, service, on_saved=lambda: None)

    dialog._supabase_url_edit.setText("https://xxxxx.supabase.co")
    dialog._supabase_key_edit.setText("eyJ-public-anon-key")
    patch = dialog._patch()
    assert patch["supabase_url"] == "https://xxxxx.supabase.co"
    assert patch["supabase_anon_key"] == "eyJ-public-anon-key"

    # key 留空时补丁不含 supabase_anon_key（不改写已存 key）
    dialog._supabase_key_edit.setText("")
    patch_empty = dialog._patch()
    assert patch_empty["supabase_url"] == "https://xxxxx.supabase.co"
    assert "supabase_anon_key" not in patch_empty


def test_settings_placeholder_shows_configured_masked_key(qapp: QApplication) -> None:
    service = StubService(
        {
            "backend": "supabase",
            "supabase_url": "https://xxxxx.supabase.co",
            "supabase_key_present": True,
            "supabase_anon_key_masked": "eyJ…abcdef",
        }
    )
    dialog = feedback_ui.FeedbackSettingsDialog(None, service, on_saved=lambda: None)
    assert "已配置公开 key（eyJ…abcdef）" in dialog._supabase_key_edit.placeholderText()

    fresh = feedback_ui.FeedbackSettingsDialog(None, StubService({"backend": "local"}), on_saved=lambda: None)
    assert "anon / publishable" in fresh._supabase_key_edit.placeholderText()
    assert "service_role" in fresh._supabase_key_edit.placeholderText()


def test_settings_save_shows_service_role_rejection(qapp: QApplication) -> None:
    service = StubService({"backend": "supabase", "supabase_url": "https://xxxxx.supabase.co"})
    message = "只能使用公开的 anon / publishable key，绝不能填写 service_role / secret key"
    service.update_raises = FeedbackError(message)
    dialog = feedback_ui.FeedbackSettingsDialog(None, service, on_saved=lambda: None)

    dialog._supabase_url_edit.setText("https://xxxxx.supabase.co")
    dialog._supabase_key_edit.setText("eyJ-service-role-secret")
    dialog._save()
    wait_until(qapp, lambda: dialog._message_label.text() != "")
    assert message in dialog._message_label.text()
    # 补丁不得回传明文以外的敏感信息；key 只出现在提交补丁里
    assert dialog._supabase_key_edit.text() == "eyJ-service-role-secret"


# ------------------------------------------------------- 洞察面板：非本机后端不取数
def test_insights_not_loaded_for_supabase_backend(qapp: QApplication) -> None:
    service = StubService({"backend": "supabase"})
    container = _make_container(service)
    page, _ctx = _open_page(container, qapp)
    wait_until(qapp, lambda: page._insights_loaded)

    assert service.insights_called is False
    status = page._insights_status.text()
    assert "Supabase" in status
    assert "管理员令牌" in status

    service_local = StubService({"backend": "local"})
    local_container = _make_container(service_local)
    local_page, _ = _open_page(local_container, qapp)
    wait_until(qapp, lambda: local_page._insights_loaded)
    assert service_local.insights_called is True
