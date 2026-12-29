"""问题与建议（v0.22.0）：匿名反馈、可选 QQ/微信绑定、离线暂存与工单进度查看。

所有服务调用都在后台线程执行，页面只读取返回结果刷新；FeedbackService 不可用时
页面给出友好提示，不阻塞 UI。深浅主题均走主题 token，不写死背景色。
"""

from __future__ import annotations

import base64
import contextlib
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ...feedback.attachments import attachment_kind_label
from ...feedback.models import (
    ATTACHMENT_SUFFIXES,
    FEEDBACK_TYPES,
    LIMITS,
    PRIORITY_LABELS,
    attachment_kind,
    attachment_mime,
    normalize_attachments,
    priority_label,
    type_label,
)
from ..url_safety import open_external_url
from ..widgets import (
    Card,
    badge,
    clear_layout,
    copy_to_clipboard,
    label,
    make_button,
)
from ..workers import run_task

_STATUS_TONE = {
    "pending": "gray",
    "confirmed": "blue",
    "in_progress": "cyan",
    "fixed": "green",
    "declined": "gray",
    "duplicate": "purple",
    "needs_info": "amber",
}


def _time_text(value: Any) -> str:
    if not value:
        return "时间未知"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        return parsed.strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError, OverflowError):
        return str(value)[:16].replace("T", " ")


def _format_size(size: Any) -> str:
    try:
        value = int(size or 0)
    except (TypeError, ValueError):
        value = 0
    if value >= 1024 * 1024:
        return f"{value / (1024 * 1024):.1f} MB"
    if value >= 1024:
        return f"{value / 1024:.1f} KB"
    return f"{value} B"


def _attachment_privacy_note(attachment: dict[str, Any]) -> tuple[str, str]:
    """Return (note, role) describing how one preview attachment will be handled."""

    if not attachment.get("has_content"):
        return "仅文件名与大小（旧版元信息，不上传内容）", "muted"
    if attachment.get("sanitized"):
        return "文本日志已自动脱敏后上传", "muted"
    kind = str(attachment.get("kind") or "")
    if kind == "image":
        metadata = str(attachment.get("metadata") or "")
        if metadata == "stripped":
            return "已去除 EXIF/GPS 元数据", "muted"
        if metadata == "none":
            return "未发现可去除的元数据", "muted"
        if metadata == "unverified":
            return "未能自动去除元数据，请自行确认不含隐私信息", "warn"
    return "将按原样上传（不做内容脱敏）", "muted"


def _env_summary_text(environment: Any) -> str:
    if not isinstance(environment, dict) or not environment:
        return "未采集到环境信息"
    parts: list[str] = []
    for key, text in (
        ("app_version", "版本"),
        ("os", "系统"),
        ("arch", "架构"),
        ("gpu", "显卡"),
        ("vram_gb", "显存"),
        ("ram_gb", "内存"),
        ("cpu", "CPU"),
        ("python", "Python"),
        ("mode", "模式"),
        ("locale", "语言"),
    ):
        value = environment.get(key)
        if value not in (None, ""):
            parts.append(f"{text}：{value}")
    return " · ".join(parts) if parts else "未采集到环境信息"


class _ClickableCard(Card):
    """可点击的工单卡片：左键点击发出携带工单号的 ``clicked`` 信号。"""

    clicked = Signal(str)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(str(self.property("ticket") or ""))
            event.accept()
            return
        super().mousePressEvent(event)


class FeedbackPage(QWidget):
    """专业 / 简单模式共用的「问题与建议」页面（legacy ``(container, ctx)`` 签名）。"""

    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._service: Any = getattr(container, "feedback", None)
        self._items: list[dict[str, Any]] = []
        self._outbox: list[dict[str, Any]] = []
        self._account: dict[str, Any] = {}
        self._loaded = False
        self._dialogs: list[QDialog] = []
        self._oauth_state: str | None = None
        self._oauth_busy = False
        self._oauth_timer = QTimer(self)
        self._oauth_timer.setInterval(500)
        self._oauth_timer.timeout.connect(self._poll_oauth)
        self._attachments: list[dict[str, Any]] = []
        self._attachment_row_widgets: list[QWidget] = []
        self._insights_loading = False
        self._insights_loaded = False
        self._insights_markdown = ""
        self._build_ui()

    # ------------------------------------------------------------------ layout
    def _build_ui(self) -> None:
        from ..widgets import ScrollPage  # local import avoids a module-level cycle

        self._scroll = ScrollPage(self)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self._scroll)
        body = self._scroll.body

        head = QHBoxLayout()
        head.setSpacing(8)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_col.addWidget(label("问题与建议", "h1"))
        title_col.addWidget(
            label(
                "遇到问题或有建议？匿名也能提交。默认只保存在本机，可在反馈服务设置里接入自建服务或 Supabase。",
                "muted",
                wrap=True,
            )
        )
        head.addLayout(title_col, 1)
        actions = QVBoxLayout()
        actions.setSpacing(6)
        action_row = QHBoxLayout()
        action_row.setSpacing(6)
        self._settings_btn = make_button("反馈服务设置", "secondary", size="sm", icon_name="settings")
        self._settings_btn.clicked.connect(self._open_settings_dialog)
        action_row.addWidget(self._settings_btn)
        action_row.addStretch(1)
        actions.addLayout(action_row)
        head.addLayout(actions, 0)
        body.addLayout(head)

        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self._backend_badge = badge("本机数据库", "gray")
        status_row.addWidget(self._backend_badge)
        self._account_badge = badge("未绑定账号", "gray")
        status_row.addWidget(self._account_badge)
        status_row.addStretch(1)
        self._status_label = label("", "small", wrap=True)
        status_row.addWidget(self._status_label, 1)
        status_card = Card(flat=True, margins=(14, 10, 14, 10), spacing=4)
        status_card.box.addLayout(status_row)
        body.addWidget(status_card)

        # 账号卡
        self._account_card = Card(margins=(16, 14, 16, 14), spacing=8)
        self._account_card.box.addWidget(label("账号（可选绑定）", "h2"))
        self._account_hint = label("不绑定也可以匿名提交；绑定后便于维护者跟进你的工单。", "muted", wrap=True)
        self._account_card.box.addWidget(self._account_hint)
        self._account_row = QHBoxLayout()
        self._account_row.setSpacing(8)
        self._bind_qq_btn = make_button("绑定 QQ", "secondary", size="sm", icon_name="plug")
        self._bind_qq_btn.clicked.connect(lambda: self._start_oauth("qq"))
        self._bind_wechat_btn = make_button("绑定微信", "secondary", size="sm", icon_name="plug")
        self._bind_wechat_btn.clicked.connect(lambda: self._start_oauth("wechat"))
        self._unbind_btn = make_button("解除绑定", "ghost", size="sm", icon_name="external")
        self._unbind_btn.clicked.connect(self._unbind)
        self._account_row.addWidget(self._bind_qq_btn)
        self._account_row.addWidget(self._bind_wechat_btn)
        self._account_row.addWidget(self._unbind_btn)
        self._account_row.addStretch(1)
        self._account_card.box.addLayout(self._account_row)
        body.addWidget(self._account_card)

        # 提反馈卡
        submit_card = Card(margins=(16, 14, 16, 14), spacing=8)
        submit_card.box.addWidget(label("提交反馈", "h2"))
        form_row = QHBoxLayout()
        form_row.setSpacing(8)
        self._type_combo = QComboBox()
        form_row.addWidget(label("类型", "small"))
        form_row.addWidget(self._type_combo, 1)
        submit_card.box.addLayout(form_row)

        self._title_edit = QLineEdit()
        self._title_edit.setPlaceholderText("一句话概括问题或建议（至少 4 个字）")
        submit_card.box.addWidget(label("标题", "small"))
        submit_card.box.addWidget(self._title_edit)

        self._desc_edit = QPlainTextEdit()
        self._desc_edit.setPlaceholderText("详细描述你遇到的问题或想提的建议（至少 6 个字）")
        self._desc_edit.setMinimumHeight(90)
        submit_card.box.addWidget(label("问题描述", "small"))
        submit_card.box.addWidget(self._desc_edit)

        self._steps_edit = QPlainTextEdit()
        self._steps_edit.setPlaceholderText("复现步骤（可选）：1. … 2. … 3. …")
        self._steps_edit.setMaximumHeight(90)
        submit_card.box.addWidget(label("复现步骤（可选）", "small"))
        submit_card.box.addWidget(self._steps_edit)

        detail_row = QHBoxLayout()
        detail_row.setSpacing(8)
        self._expected_edit = QPlainTextEdit()
        self._expected_edit.setPlaceholderText("期望结果（可选）")
        self._expected_edit.setMaximumHeight(80)
        detail_col = QVBoxLayout()
        detail_col.addWidget(label("期望结果（可选）", "small"))
        detail_col.addWidget(self._expected_edit)
        detail_row.addLayout(detail_col, 1)
        self._actual_edit = QPlainTextEdit()
        self._actual_edit.setPlaceholderText("实际结果（可选）")
        self._actual_edit.setMaximumHeight(80)
        detail_col2 = QVBoxLayout()
        detail_col2.addWidget(label("实际结果（可选）", "small"))
        detail_col2.addWidget(self._actual_edit)
        detail_row.addLayout(detail_col2, 1)
        submit_card.box.addLayout(detail_row)

        contact_row = QHBoxLayout()
        contact_row.setSpacing(8)
        self._contact_check = QCheckBox("允许维护者通过以下方式联系我")
        self._contact_edit = QLineEdit()
        self._contact_edit.setPlaceholderText("QQ / 微信 / 邮箱（可选）")
        self._contact_edit.setEnabled(False)
        self._contact_check.toggled.connect(self._contact_edit.setEnabled)
        contact_row.addWidget(self._contact_check)
        contact_row.addWidget(self._contact_edit, 1)
        submit_card.box.addLayout(contact_row)

        self._logs_check = QCheckBox("附带脱敏后的本机日志节选（密钥、账号、路径等会自动脱敏）")
        self._logs_check.setChecked(True)
        submit_card.box.addWidget(self._logs_check)

        attach_head = QHBoxLayout()
        attach_head.setSpacing(8)
        attach_label = (
            f"附件（可选，最多 {int(LIMITS['attachments_max'])} 个，"
            f"单个 ≤ {_format_size(LIMITS['attachment_size_max'])}）"
        )
        attach_head.addWidget(label(attach_label, "small"))
        attach_head.addStretch(1)
        self._attach_add_btn = make_button("添加附件…", "secondary", size="sm", icon_name="folder")
        self._attach_add_btn.clicked.connect(self._choose_attachments)
        attach_head.addWidget(self._attach_add_btn)
        submit_card.box.addLayout(attach_head)
        submit_card.box.addWidget(
            label(
                "附件会连同文件内容一起上传（最多 3 个，单个 ≤ 10.0 MB）；文本日志（.log/.txt/.json）上传前自动脱敏，"
                "图片会尝试去除 EXIF/GPS 元数据；请确认内容不含密码、密钥等隐私信息。文件名会展示在预览与工单中。",
                "muted",
                wrap=True,
            )
        )
        self._attach_layout = QVBoxLayout()
        self._attach_layout.setContentsMargins(0, 0, 0, 0)
        self._attach_layout.setSpacing(4)
        self._attach_holder = QWidget()
        self._attach_holder.setLayout(self._attach_layout)
        submit_card.box.addWidget(self._attach_holder)
        self._render_attachments()

        submit_row = QHBoxLayout()
        submit_row.setSpacing(8)
        self._preview_btn = make_button("预览并提交", "primary", size="sm", icon_name="check")
        self._preview_btn.clicked.connect(self._open_preview)
        submit_row.addWidget(self._preview_btn)
        submit_row.addStretch(1)
        submit_card.box.addLayout(submit_row)
        body.addWidget(submit_card)

        # 我的反馈卡
        list_card = Card(margins=(16, 14, 16, 14), spacing=8)
        list_head = QHBoxLayout()
        list_head.addWidget(label("我的反馈", "h2"))
        list_head.addStretch(1)
        self._retry_btn = make_button("重试发送", "secondary", size="sm", icon_name="sync")
        self._retry_btn.clicked.connect(self._sync_outbox)
        self._retry_btn.setVisible(False)
        list_head.addWidget(self._retry_btn)
        list_card.box.addLayout(list_head)
        self._outbox_bar = QHBoxLayout()
        self._outbox_bar.setSpacing(8)
        self._outbox_label = label("", "warn", wrap=True)
        self._outbox_bar.addWidget(self._outbox_label, 1)
        self._outbox_bar_widget = QWidget()
        self._outbox_bar_widget.setLayout(self._outbox_bar)
        self._outbox_bar_widget.setVisible(False)
        list_card.box.addWidget(self._outbox_bar_widget)
        self._list_layout = QVBoxLayout()
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(8)
        list_card.box.addLayout(self._list_layout)
        body.addWidget(list_card)

        self._insights_card = self._build_insights_card()
        body.addWidget(self._insights_card)
        self._insights_card.setVisible(not self._is_simple_mode())
        body.addStretch(1)

        if self._service is None:
            self._show_degrade()
            return
        self._settings_btn.setVisible(not self._is_simple_mode())

    # ------------------------------------------------------------- lifecycle
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self._refresh()
        if not self._is_simple_mode():
            self._load_insights()

    def on_hide(self) -> None:
        self._stop_oauth_timer()

    def _is_simple_mode(self) -> bool:
        mode = getattr(self.ctx, "_mode", None)
        if mode:
            return str(mode) == "simple"
        settings = getattr(self.container, "settings", None)
        try:
            if settings is not None:
                return str(settings.get().get("mode") or "") == "simple"
        except Exception:  # noqa: BLE001 - 模式判断失败按专业模式处理
            return False
        return False

    def _notify(self, message: str, tone: str = "info", ms: int = 2600) -> None:
        toast = getattr(self.ctx, "toast", None)
        if callable(toast):
            with contextlib.suppress(Exception):
                toast(message, tone, ms)

    def _show_dialog(self, dialog: QDialog) -> None:
        dialog.setModal(True)
        self._dialogs.append(dialog)
        dialog.finished.connect(lambda _result, d=dialog: self._dialogs.remove(d))
        dialog.show()

    def _show_degrade(self) -> None:
        clear_layout(self._list_layout)
        card = Card(flat=True, margins=(16, 20, 16, 20))
        card.box.addWidget(label("当前环境暂不支持问题与建议", "h2"))
        card.box.addWidget(label("反馈服务未初始化，你可以稍后再试；不影响其他功能使用。", "muted", wrap=True))
        self._list_layout.addWidget(card)

    # --------------------------------------------------------------- data flow
    def _refresh(self) -> None:
        if self._service is None:
            self._loaded = True
            return

        def _work() -> dict[str, Any]:
            return self._service.list_tickets()

        def _ok(data: dict[str, Any]) -> None:
            self._items = list(data.get("items") or [])
            self._outbox = list(data.get("outbox") or [])
            self._account = dict(data.get("account") or {})
            self._populate_types(data.get("type_options") or [])
            self._render_account()
            self._render_list()
            with contextlib.suppress(Exception):
                self._logs_check.setChecked(bool(self._service.public_config().get("include_logs", True)))
            self._loaded = True
            backend = str(data.get("backend") or "local")
            badge_text = {"remote": "自建服务", "supabase": "Supabase 云端"}.get(backend, "本机数据库")
            self._backend_badge.set_state(badge_text, "blue" if backend in {"remote", "supabase"} else "gray")

        def _err(message: str) -> None:
            self._notify(f"读取反馈列表失败：{message}", "error", 3400)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _populate_types(self, options: list[dict[str, Any]]) -> None:
        current = self._type_combo.currentData()
        self._type_combo.blockSignals(True)
        self._type_combo.clear()
        for option in options:
            type_id = str(option.get("id") or option.get("value") or "")
            label_text = str(option.get("label") or type_id)
            if type_id:
                self._type_combo.addItem(label_text, type_id)
        if self._type_combo.count() == 0:
            for type_id, label_text in FEEDBACK_TYPES:
                self._type_combo.addItem(label_text, type_id)
        if current:
            idx = self._type_combo.findData(current)
            if idx >= 0:
                self._type_combo.setCurrentIndex(idx)
        self._type_combo.blockSignals(False)

    def _render_account(self) -> None:
        bound = bool(self._account.get("bound"))
        provider_label = str(self._account.get("provider_label") or "")
        display_name = str(self._account.get("display_name") or "")
        self._bind_qq_btn.setVisible(not bound)
        self._bind_wechat_btn.setVisible(not bound)
        self._unbind_btn.setVisible(bound)
        if bound:
            name = f"已绑定 {provider_label} · {display_name}" if display_name else f"已绑定 {provider_label}"
            self._account_badge.set_state(name, "green")
            self._account_hint.setText("账号已绑定，维护者可以通过工单联系到你。")
        else:
            self._account_badge.set_state("未绑定账号", "gray")
            self._account_hint.setText("不绑定也可以匿名提交；绑定后便于维护者跟进你的工单。")

    def _render_list(self) -> None:
        clear_layout(self._list_layout)
        outbox_count = len(self._outbox)
        self._retry_btn.setVisible(outbox_count > 0)
        if outbox_count > 0:
            self._outbox_label.setText(f"{outbox_count} 条反馈已暂存本机，联网后可点击「重试发送」。")
            self._outbox_bar_widget.setVisible(True)
        else:
            self._outbox_bar_widget.setVisible(False)

        if not self._items and not self._outbox:
            empty = Card(flat=True, margins=(16, 24, 16, 24))
            empty.box.addWidget(label("还没有提交过反馈", "h2", wrap=True))
            empty.box.addWidget(label("在上方填写问题或建议，预览确认后即可提交。", "muted", wrap=True))
            self._list_layout.addWidget(empty)
            return

        for item in self._outbox:
            self._list_layout.addWidget(self._outbox_row(item))
        for item in self._items:
            self._list_layout.addWidget(self._ticket_row(item))

    def _sync_outbox(self) -> None:
        if self._service is None:
            return
        self._retry_btn.setEnabled(False)

        def _work() -> dict[str, Any]:
            return self._service.sync()

        def _ok(result: dict[str, Any]) -> None:
            self._retry_btn.setEnabled(True)
            flushed = dict(result.get("flushed") or {})
            sent = int(flushed.get("sent") or 0)
            remaining = int(flushed.get("remaining") or 0)
            errors = list(result.get("errors") or [])
            if remaining == 0 and sent > 0:
                self._notify("待发送反馈已全部发送成功", "success", 3000)
            elif sent > 0:
                self._notify(f"已发送 {sent} 条，仍有 {remaining} 条待重试", "warn", 3600)
            else:
                self._notify(errors[0] if errors else "暂未发送成功，联网后可再试", "warn", 3600)
            self._refresh()

        def _err(message: str) -> None:
            self._retry_btn.setEnabled(True)
            self._notify(f"同步失败：{message}", "error", 3400)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _outbox_row(self, item: dict[str, Any]) -> Card:
        card = Card(flat=True, margins=(12, 10, 12, 10), spacing=3)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(badge("待发送", "amber"))
        row.addWidget(badge(str(item.get("type_label") or "其他"), "gray"))
        title = label(str(item.get("title") or "（未命名反馈）"), "h3", wrap=True)
        row.addWidget(title, 1)
        row.addWidget(label(_time_text(item.get("created_at")), "small"))
        card.box.addLayout(row)
        card.box.addWidget(label("联网后可重试发送；当前未送达自建服务。", "small", wrap=True))
        return card

    def _ticket_row(self, item: dict[str, Any]) -> Card:
        card = _ClickableCard(flat=True, margins=(12, 10, 12, 10), spacing=3)
        card.setProperty("ticket", str(item.get("ticket") or ""))
        card.clicked.connect(self._open_detail)
        row = QHBoxLayout()
        row.setSpacing(8)
        status = str(item.get("status") or "pending")
        row.addWidget(badge(str(item.get("status_label") or "待处理"), _STATUS_TONE.get(status, "gray")))
        row.addWidget(badge(str(item.get("type_label") or "其他"), "gray"))
        title = label(str(item.get("title") or "（未命名反馈）"), "h3", wrap=True)
        row.addWidget(title, 1)
        priority = str(item.get("priority_label") or "")
        if priority:
            row.addWidget(badge(priority, "purple"))
        fix_version = str(item.get("fix_version") or "")
        if fix_version:
            row.addWidget(badge(f"修复版本 {fix_version}", "green"))
        row.addWidget(label(_time_text(item.get("created_at")), "small"))
        card.box.addLayout(row)
        card.box.addWidget(label(str(item.get("description") or ""), "muted", wrap=True))
        card.setCursor(Qt.CursorShape.PointingHandCursor)
        return card

    # ------------------------------------------------------------ attachments
    @staticmethod
    def _attachment_filter() -> str:
        patterns = " ".join(f"*{suffix}" for suffix in sorted(ATTACHMENT_SUFFIXES))
        return f"支持的附件 ({patterns});;所有文件 (*)"

    def _choose_attachments(self) -> None:
        paths, _selected_filter = QFileDialog.getOpenFileNames(
            self, "选择附件（将上传文件内容）", "", self._attachment_filter()
        )
        self._add_attachment_paths([str(p) for p in (paths or [])])

    def _add_attachment_paths(self, paths: list[str]) -> None:
        """Validate chosen files, read bytes into memory and keep an internal copy."""

        if not paths:
            return
        max_count = int(LIMITS["attachments_max"])
        max_size = int(LIMITS["attachment_size_max"])
        candidates = list(self._attachments)
        existing = {(str(a.get("name") or ""), int(a.get("size") or 0)) for a in candidates}
        rejected: list[str] = []
        for raw in paths:
            if len(candidates) >= max_count:
                rejected.append(f"最多只能添加 {max_count} 个附件，已忽略后续文件")
                break
            path = Path(str(raw or ""))
            base = path.name.strip()
            if not base:
                rejected.append("已忽略无效文件")
                continue
            suffix = path.suffix.lower()
            if suffix not in ATTACHMENT_SUFFIXES:
                rejected.append(f"不支持的文件类型：{base}（支持 {', '.join(sorted(ATTACHMENT_SUFFIXES))}）")
                continue
            try:
                size = int(path.stat().st_size)
            except OSError:
                rejected.append(f"无法读取文件：{base}")
                continue
            if size > max_size:
                rejected.append(f"文件过大：{base}（{_format_size(size)}，单个上限 {_format_size(max_size)}）")
                continue
            try:
                data = path.read_bytes()
            except OSError:
                rejected.append(f"无法读取文件：{base}")
                continue
            if len(data) > max_size:
                rejected.append(f"文件过大：{base}（{_format_size(len(data))}，单个上限 {_format_size(max_size)}）")
                continue
            normalized = normalize_attachments(
                [
                    {
                        "name": base,
                        "size": len(data),
                        "mime": attachment_mime(suffix),
                        "kind": attachment_kind(suffix),
                        "has_content": True,
                    }
                ]
            )
            if not normalized:
                rejected.append(f"附件校验未通过：{base}")
                continue
            item = normalized[0]
            item["data"] = data
            key = (str(item.get("name") or ""), int(item.get("size") or 0))
            if key in existing:
                rejected.append(f"已添加同名附件：{base}")
                continue
            candidates.append(item)
            existing.add(key)
        self._attachments = candidates
        self._render_attachments()
        if rejected:
            message = rejected[0] if len(rejected) == 1 else f"{rejected[0]}（另有 {len(rejected) - 1} 个文件被忽略）"
            self._notify(message, "warn", 3800)

    def _remove_attachment(self, index: int) -> None:
        if 0 <= index < len(self._attachments):
            self._attachments.pop(index)
            self._render_attachments()

    def _render_attachments(self) -> None:
        clear_layout(self._attach_layout)
        self._attachment_row_widgets = []
        if not self._attachments:
            self._attach_layout.addWidget(label("未添加附件", "small"))
            return
        for index, attachment in enumerate(self._attachments):
            row = QHBoxLayout()
            row.setSpacing(6)
            name = str(attachment.get("name") or "")
            size = int(attachment.get("size") or 0)
            kind = str(attachment.get("kind") or "")
            row_text = f"· {name}（{_format_size(size)} · {attachment_kind_label(kind)} · 将上传内容）"
            row.addWidget(label(row_text, "muted", wrap=True), 1)
            remove_btn = make_button("移除", "ghost", size="xs")
            remove_btn.clicked.connect(lambda _checked=False, i=index: self._remove_attachment(i))
            row.addWidget(remove_btn)
            holder = QWidget()
            holder.setLayout(row)
            self._attachment_row_widgets.append(holder)
            self._attach_layout.addWidget(holder)

    # --------------------------------------------------------------- insights
    def _build_insights_card(self) -> Card:
        card = Card(margins=(16, 14, 16, 14), spacing=8)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(label("反馈洞察（维护者 · 只读）", "h2"))
        head.addWidget(badge("仅专业模式", "gray"))
        head.addStretch(1)
        self._insights_btn = make_button("刷新洞察", "secondary", size="sm", icon_name="refresh")
        self._insights_btn.clicked.connect(self._load_insights)
        head.addWidget(self._insights_btn)
        card.box.addLayout(head)
        card.box.addWidget(
            label(
                "只读统计本机反馈数据库（feedback.db）中的工单，给出优先级分布、优先处理项、重复/噪声统计与建议动作；"
                "只做内存计算，不修改任何工单、不上传数据。仅专业模式可见；使用自建服务或 Supabase 后端时，"
                "请在服务端运行 `local-ai-hub feedback report` 查看洞察（桌面端不保存管理员令牌）。",
                "muted",
                wrap=True,
            )
        )
        self._insights_status = label("打开本页后将自动统计本机反馈。", "small", wrap=True)
        card.box.addWidget(self._insights_status)
        self._insights_priority = label("", "small", wrap=True)
        card.box.addWidget(self._insights_priority)
        self._insights_top_layout = QVBoxLayout()
        self._insights_top_layout.setContentsMargins(0, 0, 0, 0)
        self._insights_top_layout.setSpacing(4)
        card.box.addLayout(self._insights_top_layout)
        self._insights_extra = label("", "muted", wrap=True)
        card.box.addWidget(self._insights_extra)
        foot = QHBoxLayout()
        foot.setSpacing(6)
        foot.addStretch(1)
        self._insights_copy_btn = make_button("复制完整报告", "ghost", size="sm", icon_name="copy")
        self._insights_copy_btn.setEnabled(False)
        self._insights_copy_btn.clicked.connect(self._copy_insights_report)
        foot.addWidget(self._insights_copy_btn)
        card.box.addLayout(foot)
        return card

    def _load_insights(self) -> None:
        if self._service is None or self._is_simple_mode() or self._insights_loading:
            return
        try:
            backend = str(self._service.public_config().get("backend") or "local")
        except Exception:  # noqa: BLE001 - 配置读取失败按本机处理
            backend = "local"
        if backend != "local":
            self._insights_loaded = True
            self._insights_markdown = ""
            self._insights_copy_btn.setEnabled(False)
            clear_layout(self._insights_top_layout)
            self._insights_priority.setText("")
            self._insights_extra.setText("")
            self._insights_status.setText(
                "当前使用自建服务或 Supabase 后端：桌面端不保存管理员令牌，洞察报告请在服务端运行 "
                "`local-ai-hub feedback report` 查看；切回本机数据库后可在此查看本机反馈洞察。"
            )
            return
        self._insights_loading = True
        self._insights_btn.setEnabled(False)
        if not self._insights_loaded:
            self._insights_status.setText("正在统计本机反馈…")

        def _work() -> dict[str, Any]:
            return self._service.insights()

        def _ok(data: dict[str, Any]) -> None:
            self._insights_loading = False
            self._insights_btn.setEnabled(True)
            self._insights_loaded = True
            self._render_insights(dict(data or {}))

        def _err(message: str) -> None:
            self._insights_loading = False
            self._insights_btn.setEnabled(True)
            self._insights_status.setText(f"洞察统计失败：{message}")

        run_task(_work, on_ok=_ok, on_err=_err)

    def _render_insights(self, data: dict[str, Any]) -> None:
        total = int(data.get("total") or 0)
        kept = int(data.get("kept") or 0)
        duplicate_count = int(data.get("duplicate_count") or 0)
        dropped = int(data.get("dropped") or 0)
        clear_layout(self._insights_top_layout)
        if total <= 0:
            self._insights_markdown = ""
            self._insights_copy_btn.setEnabled(False)
            self._insights_status.setText("本机还没有反馈工单；提交反馈后点击「刷新洞察」即可查看价值分析。")
            self._insights_priority.setText("")
            self._insights_extra.setText("")
            return
        self._insights_markdown = str(data.get("markdown") or "")
        self._insights_copy_btn.setEnabled(bool(self._insights_markdown))
        generated = _time_text(data.get("generated_at"))
        self._insights_status.setText(
            f"统计时间：{generated} · 数据来源：本机反馈数据库（只读） · 共 {total} 条 · "
            f"有效保留 {kept} · 重复合并 {duplicate_count} · 过滤噪声 {dropped}"
        )
        priority_counts = dict(data.get("priority_counts") or {})
        prio_parts = [
            f"{PRIORITY_LABELS.get(str(p), str(p))} {int(n)}"
            for p, n in sorted(priority_counts.items(), key=lambda kv: str(kv[0]))
        ]
        module_counts = dict(data.get("module_counts") or {})
        module_text = "、".join(f"{m} {int(n)}" for m, n in sorted(module_counts.items())) or "暂无"
        self._insights_priority.setText(
            "优先级分布：" + ("、".join(prio_parts) or "暂无") + "　｜　模块分布：" + module_text
        )
        top_items = [item for item in (data.get("top_items") or []) if isinstance(item, dict)]
        if top_items:
            self._insights_top_layout.addWidget(label(f"优先处理（Top {len(top_items)}）", "h3"))
            for item in top_items:
                row_card = Card(flat=True, margins=(10, 8, 10, 8), spacing=2)
                ticket = str(item.get("ticket") or "（无工单号）")
                prio = str(item.get("priority") or "")
                score = item.get("value_score", 0)
                module = str(item.get("module") or "general")
                row_card.box.addWidget(
                    label(
                        f"{ticket} · {priority_label(prio) or prio or '未分级'} · 分值 {score} · {module}",
                        "h3",
                        wrap=True,
                    )
                )
                summary = str(item.get("summary") or "").strip()
                if summary:
                    row_card.box.addWidget(label(summary, "muted", wrap=True))
                action = str(item.get("suggested_action") or "")
                if action:
                    row_card.box.addWidget(label(f"建议：{action}", "small", wrap=True))
                self._insights_top_layout.addWidget(row_card)
        else:
            self._insights_top_layout.addWidget(label("暂无待跟进的主工单。", "muted", wrap=True))
        extra_lines: list[str] = []
        duplicate_items = [item for item in (data.get("duplicate_items") or []) if isinstance(item, dict)]
        if duplicate_items:
            pairs = "；".join(f"{item.get('ticket')} → {item.get('duplicate_of')}" for item in duplicate_items[:5])
            extra_lines.append(
                f"重复合并 {len(duplicate_items)} 条：{pairs}" + ("…" if len(duplicate_items) > 5 else "")
            )
        else:
            extra_lines.append("未发现重复反馈。")
        dropped_items = [item for item in (data.get("dropped_items") or []) if isinstance(item, dict)]
        if dropped_items:
            reasons = "；".join(
                f"{item.get('ticket')}（{'、'.join(str(r) for r in (item.get('reasons') or []))}）"
                for item in dropped_items[:5]
            )
            extra_lines.append(f"过滤噪声 {len(dropped_items)} 条：{reasons}" + ("…" if len(dropped_items) > 5 else ""))
        else:
            extra_lines.append("无被过滤的噪声反馈。")
        self._insights_extra.setText("\n".join(extra_lines))

    def _copy_insights_report(self) -> None:
        if not self._insights_markdown:
            self._notify("暂无洞察报告可复制", "info", 1800)
            return
        copy_to_clipboard(self._insights_markdown)
        self._notify("已复制完整反馈洞察报告", "success", 1800)

    # ------------------------------------------------------------- submission
    def _build_payload(self) -> dict[str, Any]:
        return {
            "type": self._type_combo.currentData() or "bug",
            "title": self._title_edit.text().strip(),
            "description": self._desc_edit.toPlainText().strip(),
            "repro_steps": self._steps_edit.toPlainText().strip(),
            "expected": self._expected_edit.toPlainText().strip(),
            "actual": self._actual_edit.toPlainText().strip(),
            "allow_contact": self._contact_check.isChecked(),
            "contact": self._contact_edit.text().strip(),
            "include_logs": self._logs_check.isChecked(),
            "attachments": [self._attachment_payload(a) for a in self._attachments],
        }

    @staticmethod
    def _attachment_payload(attachment: dict[str, Any]) -> dict[str, Any]:
        name = str(attachment.get("name") or "")
        size = int(attachment.get("size") or 0)
        data = attachment.get("data")
        if isinstance(data, (bytes, bytearray)) and data:
            return {"name": name, "size": size, "content_b64": base64.b64encode(bytes(data)).decode("ascii")}
        # 兼容测试注入的旧式仅元信息条目。
        return {"name": name, "size": size}

    def _open_preview(self) -> None:
        if self._service is None:
            return
        if bool(self._preview_btn.property("_preview_busy")):
            return
        payload = self._build_payload()
        self._preview_btn.setProperty("_preview_busy", True)
        self._preview_btn.setEnabled(False)

        def _finish() -> None:
            self._preview_btn.setProperty("_preview_busy", None)
            self._preview_btn.setEnabled(True)

        def _work() -> dict[str, Any]:
            return self._service.preview(payload)

        def _ok(preview: dict[str, Any]) -> None:
            _finish()
            dialog = FeedbackPreviewDialog(self.window(), preview, on_confirm=lambda: self._submit(preview))
            self._show_dialog(dialog)

        def _err(message: str) -> None:
            _finish()
            self._notify(f"提交前校验未通过：{message}", "warn", 3600)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _submit(self, preview: dict[str, Any]) -> None:
        if self._service is None:
            return
        payload = dict(preview.get("payload") or preview)
        self._preview_btn.setEnabled(False)

        def _work() -> dict[str, Any]:
            return self._service.submit(payload)

        def _ok(result: dict[str, Any]) -> None:
            self._preview_btn.setEnabled(True)
            if result.get("queued"):
                self._notify("已暂存本机，联网后可重试发送。", "warn", 3600)
            else:
                ticket = str(result.get("ticket") or "")
                self._notify(f"反馈已提交，工单号：{ticket}", "success", 3200)
            self._refresh()

        def _err(message: str) -> None:
            self._preview_btn.setEnabled(True)
            self._notify(f"提交失败：{message}", "error", 3600)

        run_task(_work, on_ok=_ok, on_err=_err)

    # --------------------------------------------------------------- OAuth
    def _start_oauth(self, provider: str) -> None:
        if self._service is None:
            return
        if self._oauth_busy or self._oauth_timer.isActive() or self._oauth_state:
            self._notify("授权正在进行，请先在浏览器中完成或稍候", "info", 2400)
            return
        self._oauth_busy = True
        self._bind_qq_btn.setEnabled(False)
        self._bind_wechat_btn.setEnabled(False)

        def _finish() -> None:
            self._oauth_busy = False
            self._bind_qq_btn.setEnabled(True)
            self._bind_wechat_btn.setEnabled(True)

        def _work() -> dict[str, Any]:
            return self._service.oauth_start(provider)

        def _ok(result: dict[str, Any]) -> None:
            self._oauth_busy = False
            auth_url = str(result.get("auth_url") or "")
            state = str(result.get("state") or "")
            if not auth_url or not state:
                _finish()
                self._notify("授权服务未返回有效链接，请稍后重试", "warn", 3200)
                return
            self._oauth_state = state
            if not open_external_url(auth_url):
                self._oauth_state = None
                _finish()
                self._notify("授权链接无效，未能在浏览器中打开", "warn", 3600)
                return
            self._bind_qq_btn.setEnabled(False)
            self._bind_wechat_btn.setEnabled(False)
            self._status_label.setText("已在浏览器中打开授权页，完成后会自动返回…")
            self._status_label.setProperty("role", "small")
            self._oauth_timer.start()

        def _err(message: str) -> None:
            _finish()
            self._status_label.setText("")
            self._notify(message, "warn", 4200)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _poll_oauth(self) -> None:
        if self._service is None or not self._oauth_state:
            self._stop_oauth_timer()
            return

        def _work() -> dict[str, Any]:
            return self._service.oauth_poll(self._oauth_state)

        def _ok(result: dict[str, Any]) -> None:
            status = str(result.get("status") or "unknown")
            if status in {"done", "error", "expired", "unknown"}:
                self._stop_oauth_timer()
                self._status_label.setText("")
                if status == "done":
                    self._notify(str(result.get("message") or "绑定成功"), "success", 2600)
                    self._refresh()
                else:
                    self._notify(str(result.get("message") or "绑定未完成"), "warn", 3600)
            else:
                self._status_label.setText(str(result.get("message") or "等待授权完成…"))

        def _err(message: str) -> None:
            self._stop_oauth_timer()
            self._status_label.setText("")
            self._notify(f"绑定状态查询失败：{message}", "error", 3200)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _stop_oauth_timer(self) -> None:
        if self._oauth_timer.isActive():
            self._oauth_timer.stop()
        self._oauth_state = None
        self._oauth_busy = False
        self._bind_qq_btn.setEnabled(True)
        self._bind_wechat_btn.setEnabled(True)

    def _unbind(self) -> None:
        if self._service is None:
            return
        answer = FeedbackConfirmDialog.confirm(
            self.window(), "解除绑定", "解除后将不再维护当前账号与反馈工单的关联，确定继续吗？"
        )
        if not answer:
            return

        def _work() -> dict[str, Any]:
            return self._service.unbind_account()

        def _ok(_result: dict[str, Any]) -> None:
            self._notify("已解除绑定", "success", 2200)
            self._refresh()

        def _err(message: str) -> None:
            self._notify(f"解除绑定失败：{message}", "error", 3200)

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------- detail dialog
    def _open_detail(self, ticket: str) -> None:
        if self._service is None or not ticket:
            return

        def _work() -> dict[str, Any]:
            return self._service.get_ticket(ticket)

        def _ok(record: dict[str, Any]) -> None:
            self._show_dialog(FeedbackDetailDialog(self.window(), record))

        def _err(message: str) -> None:
            self._notify(f"打开工单失败：{message}", "error", 3200)

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------- settings dialog
    def _open_settings_dialog(self) -> None:
        if self._service is None:
            return
        self._show_dialog(FeedbackSettingsDialog(self.window(), self._service, on_saved=self._refresh))


class FeedbackPreviewDialog(QDialog):
    """提交前预览：展示将发送的完整内容、环境摘要、脱敏日志与发送目标。"""

    def __init__(self, parent: QWidget | None, preview: dict[str, Any], *, on_confirm: Any = None):
        super().__init__(parent)
        self._preview = dict(preview)
        self._on_confirm = on_confirm
        self.setWindowTitle("预览并提交")
        self.resize(640, 620)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(12)

        payload = dict(self._preview.get("payload") or {})
        outer.addWidget(label("提交前预览", "h2"))
        outer.addWidget(label(f"发送目标：{self._preview.get('will_send_to') or '本机数据库'}", "muted", wrap=True))

        warnings = list(self._preview.get("warnings") or [])
        if warnings:
            for warning in warnings:
                outer.addWidget(label(f"· {warning}", "warn", wrap=True))

        body_card = Card(flat=True, margins=(14, 12, 14, 12), spacing=8)
        body_card.box.addWidget(label("标题", "small"))
        body_card.box.addWidget(label(str(payload.get("title") or ""), "h3", wrap=True))
        body_card.box.addWidget(label("类型", "small"))
        type_text = str(payload.get("type_label") or type_label(str(payload.get("type") or "")))
        body_card.box.addWidget(label(type_text, "muted", wrap=True))
        body_card.box.addWidget(label("问题描述", "small"))
        body_card.box.addWidget(label(str(payload.get("description") or ""), "muted", wrap=True))
        steps = str(payload.get("repro_steps") or "")
        if steps:
            body_card.box.addWidget(label("复现步骤", "small"))
            body_card.box.addWidget(label(steps, "muted", wrap=True))
        expected = str(payload.get("expected") or "")
        if expected:
            body_card.box.addWidget(label("期望结果", "small"))
            body_card.box.addWidget(label(expected, "muted", wrap=True))
        actual = str(payload.get("actual") or "")
        if actual:
            body_card.box.addWidget(label("实际结果", "small"))
            body_card.box.addWidget(label(actual, "muted", wrap=True))
        contact = str(payload.get("contact") or "")
        body_card.box.addWidget(label(f"联系方式：{contact or '未提供'}", "small"))
        body_card.box.addWidget(label("环境摘要", "small"))
        body_card.box.addWidget(label(_env_summary_text(payload.get("environment")), "muted", wrap=True))

        log_text = str(payload.get("log_excerpt") or "").strip()
        body_card.box.addWidget(label("脱敏日志节选", "small"))
        log_view = QPlainTextEdit()
        log_view.setReadOnly(True)
        log_view.setMaximumHeight(140)
        log_view.setPlainText(log_text or "本次未附带日志")
        body_card.box.addWidget(log_view)

        attachments = list(payload.get("attachments") or [])
        self._preview_attachments = attachments
        body_card.box.addWidget(label("附件（将上传文件内容）", "small"))
        if attachments:
            for attachment in attachments:
                name = str(attachment.get("name") or "")
                size = attachment.get("size") or 0
                kind = str(attachment.get("kind") or "")
                body_card.box.addWidget(
                    label(f"· {name}（{_format_size(size)} · {attachment_kind_label(kind)}）", "muted", wrap=True)
                )
                note, role = _attachment_privacy_note(attachment)
                body_card.box.addWidget(label(note, role, wrap=True))
        else:
            body_card.box.addWidget(label("本次未附带附件", "muted", wrap=True))
        outer.addWidget(body_card, 1)

        self._consent_check: QCheckBox | None = None
        self._need_consent = any(isinstance(a, dict) and a.get("has_content") for a in attachments)
        if self._need_consent:
            outer.addWidget(label("附件内容不会全部自动脱敏，请确认不含密码、密钥、隐私信息。", "warn", wrap=True))
            self._consent_check = QCheckBox("我已确认附件内容不含密码、密钥、隐私信息，并同意上传所选附件内容")
            self._consent_check.toggled.connect(self._on_consent_toggled)
            outer.addWidget(self._consent_check)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        copy_btn = make_button("复制内容", "secondary", size="sm", icon_name="copy")
        copy_btn.clicked.connect(self._copy)
        foot.addWidget(copy_btn)
        foot.addStretch(1)
        cancel_btn = make_button("取消", "ghost", size="sm")
        cancel_btn.clicked.connect(self.reject)
        foot.addWidget(cancel_btn)
        self._confirm_btn = make_button("确认提交", "primary", size="sm", icon_name="check")
        self._confirm_btn.clicked.connect(self._confirm)
        self._confirm_btn.setEnabled(not self._need_consent)
        foot.addWidget(self._confirm_btn)
        outer.addLayout(foot)

    def _preview_text(self) -> str:
        payload = dict(self._preview.get("payload") or {})
        payload_attachments = list(payload.get("attachments") or [])
        attachments_text = (
            "；".join(
                f"{a.get('name') or ''}（{_format_size(a.get('size'))} · {attachment_kind_label(a.get('kind'))}）"
                for a in payload_attachments
                if isinstance(a, dict)
            )
            if payload_attachments
            else "无"
        )
        lines = [
            f"发送目标：{self._preview.get('will_send_to') or '本机数据库'}",
            f"标题：{payload.get('title') or ''}",
            f"类型：{payload.get('type_label') or type_label(str(payload.get('type') or ''))}",
            f"问题描述：{payload.get('description') or ''}",
            f"复现步骤：{payload.get('repro_steps') or ''}",
            f"期望结果：{payload.get('expected') or ''}",
            f"实际结果：{payload.get('actual') or ''}",
            f"联系方式：{payload.get('contact') or '未提供'}",
            f"环境摘要：{_env_summary_text(payload.get('environment'))}",
            f"日志节选：{payload.get('log_excerpt') or '未附带'}",
            f"附件（将上传文件内容）：{attachments_text}",
        ]
        return "\n".join(lines)

    def _copy(self) -> None:
        copy_to_clipboard(self._preview_text())
        parent = self.parentWidget()
        if parent is not None and hasattr(parent, "_notify"):
            parent._notify("已复制反馈内容", "success", 1800)

    def _on_consent_toggled(self, checked: bool) -> None:
        if self._confirm_btn is not None:
            self._confirm_btn.setEnabled(bool(checked))

    def _confirm(self) -> None:
        if self._need_consent and (self._consent_check is None or not self._consent_check.isChecked()):
            return
        if self._on_confirm is not None:
            with contextlib.suppress(Exception):
                self._on_confirm()
        self.accept()


class FeedbackDetailDialog(QDialog):
    """工单详情：描述、复现步骤、期望 / 实际、事件时间线与处理说明。"""

    def __init__(self, parent: QWidget | None, record: dict[str, Any]):
        super().__init__(parent)
        self.record = dict(record)
        self.setWindowTitle(f"工单 {record.get('ticket') or ''}")
        self.resize(620, 560)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(12)

        head = QHBoxLayout()
        head.addWidget(label(str(record.get("title") or "（未命名反馈）"), "h2", wrap=True), 1)
        status = str(record.get("status") or "")
        status_badge = badge(str(record.get("status_label") or "待处理"), _STATUS_TONE.get(status, "gray"))
        head.addWidget(status_badge)
        outer.addLayout(head)

        meta_row = QHBoxLayout()
        meta_row.addWidget(badge(str(record.get("type_label") or "其他"), "gray"))
        priority = str(record.get("priority_label") or "")
        if priority:
            meta_row.addWidget(badge(priority, "purple"))
        fix_version = str(record.get("fix_version") or "")
        if fix_version:
            meta_row.addWidget(badge(f"修复版本 {fix_version}", "green"))
        meta_row.addWidget(label(_time_text(record.get("created_at")), "small"))
        meta_row.addStretch(1)
        outer.addLayout(meta_row)

        body_card = Card(flat=True, margins=(14, 12, 14, 12), spacing=8)
        body_card.box.addWidget(label("问题描述", "small"))
        body_card.box.addWidget(label(str(record.get("description") or ""), "muted", wrap=True))
        steps = str(record.get("repro_steps") or "")
        if steps:
            body_card.box.addWidget(label("复现步骤", "small"))
            body_card.box.addWidget(label(steps, "muted", wrap=True))
        expected = str(record.get("expected") or "")
        if expected:
            body_card.box.addWidget(label("期望结果", "small"))
            body_card.box.addWidget(label(expected, "muted", wrap=True))
        actual = str(record.get("actual") or "")
        if actual:
            body_card.box.addWidget(label("实际结果", "small"))
            body_card.box.addWidget(label(actual, "muted", wrap=True))
        contact = str(record.get("contact") or "")
        if contact:
            body_card.box.addWidget(label(f"联系方式：{contact}", "small"))
        body_card.box.addWidget(label("环境摘要", "small"))
        body_card.box.addWidget(label(_env_summary_text(record.get("environment")), "muted", wrap=True))
        record_attachments = [item for item in (record.get("attachments") or []) if isinstance(item, dict)]
        if record_attachments:
            has_content = any(item.get("has_content") for item in record_attachments)
            body_card.box.addWidget(
                label(
                    "附件（已上传文件内容，保存在反馈存储中）" if has_content else "附件（仅文件信息，旧版记录）",
                    "small",
                )
            )
            for attachment in record_attachments:
                name = str(attachment.get("name") or "")
                size = attachment.get("size") or 0
                kind = str(attachment.get("kind") or "")
                bits = [f"· {name}（{_format_size(size)} · {attachment_kind_label(kind)}）"]
                if kind == "image":
                    metadata = str(attachment.get("metadata") or "")
                    if metadata == "stripped":
                        bits.append("已去元数据")
                    elif metadata == "unverified":
                        bits.append("元数据未验证")
                if attachment.get("storage_path"):
                    bits.append("已存储")
                body_card.box.addWidget(label(" · ".join(bits), "muted", wrap=True))
        outer.addWidget(body_card, 1)

        events = list(record.get("events") or [])
        timeline_card = Card(flat=True, margins=(14, 12, 14, 12), spacing=6)
        timeline_card.box.addWidget(label("处理进度", "h3"))
        if not events:
            timeline_card.box.addWidget(label("暂无事件记录", "muted", wrap=True))
        for event in events:
            timeline_card.box.addWidget(self._event_row(event))
        outer.addWidget(timeline_card)

        note = str(record.get("admin_note") or "")
        if note:
            note_card = Card(flat=True, margins=(14, 12, 14, 12), spacing=6)
            note_card.box.addWidget(label("处理说明", "h3"))
            note_card.box.addWidget(label(note, "muted", wrap=True))
            outer.addWidget(note_card)

        close_btn = make_button("关闭", "ghost", size="sm")
        close_btn.clicked.connect(self.accept)
        foot = QHBoxLayout()
        foot.addStretch(1)
        foot.addWidget(close_btn)
        outer.addLayout(foot)

    def _event_row(self, event: dict[str, Any]) -> QWidget:
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label(_time_text(event.get("at")), "small"))
        from_status = str(event.get("from_status") or "")
        to_status = str(event.get("to_status") or "")
        transition = ""
        if from_status and to_status:
            transition = f"{from_status} → {to_status}"
        elif to_status:
            transition = str(event.get("to_status_label") or to_status)
        kind = str(event.get("kind") or "note")
        actor = str(event.get("actor") or "")
        note = str(event.get("note") or "")
        bits = [bit for bit in (transition, kind, actor, note) if bit]
        row.addWidget(label(" · ".join(bits), "muted", wrap=True), 1)
        holder = QWidget()
        holder.setLayout(row)
        return holder


class FeedbackSettingsDialog(QDialog):
    """反馈服务设置：后端选择、服务地址、超时、日志行数、自动同步与连接测试。"""

    def __init__(self, parent: QWidget | None, service: Any, *, on_saved: Any = None):
        super().__init__(parent)
        self._service = service
        self._on_saved = on_saved
        self.setWindowTitle("反馈服务设置")
        self.resize(560, 520)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(12)

        outer.addWidget(label("反馈服务设置", "h2"))
        outer.addWidget(
            label(
                "默认只存本机数据库；也可使用自建服务或 Supabase 云端反馈"
                "（复用应用已有的 Supabase 公开配置，也可在下方填写）。",
                "muted",
                wrap=True,
            )
        )

        form = Card(flat=True, margins=(14, 12, 14, 12), spacing=8)
        backend_row = QHBoxLayout()
        backend_row.addWidget(label("后端", "small"))
        self._backend_combo = QComboBox()
        self._backend_combo.addItem("本机数据库", "local")
        self._backend_combo.addItem("自建服务", "remote")
        self._backend_combo.addItem("Supabase 云端反馈", "supabase")
        backend_row.addWidget(self._backend_combo, 1)
        form.box.addLayout(backend_row)

        form.box.addWidget(label("服务地址（自建服务）", "small"))
        self._url_edit = QLineEdit()
        self._url_edit.setPlaceholderText("https://你的反馈服务地址")
        form.box.addWidget(self._url_edit)

        form.box.addWidget(label("Supabase 地址", "small"))
        self._supabase_url_edit = QLineEdit()
        self._supabase_url_edit.setPlaceholderText("https://xxxxx.supabase.co（留空则复用应用现有 Supabase 配置）")
        form.box.addWidget(self._supabase_url_edit)

        form.box.addWidget(label("Supabase 公开 key（anon / publishable）", "small"))
        self._supabase_key_edit = QLineEdit()
        self._supabase_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        form.box.addWidget(self._supabase_key_edit)

        timing_row = QHBoxLayout()
        timing_row.setSpacing(12)
        timing_row.addWidget(label("超时（秒）", "small"))
        self._timeout_spin = QSpinBox()
        self._timeout_spin.setRange(2, 30)
        timing_row.addWidget(self._timeout_spin)
        timing_row.addWidget(label("日志行数", "small"))
        self._log_lines_spin = QSpinBox()
        self._log_lines_spin.setRange(10, 200)
        timing_row.addWidget(self._log_lines_spin)
        timing_row.addStretch(1)
        form.box.addLayout(timing_row)

        self._logs_check = QCheckBox("默认附带脱敏日志节选")
        form.box.addWidget(self._logs_check)
        self._auto_sync_check = QCheckBox("联网后自动同步待发送反馈与工单进度")
        form.box.addWidget(self._auto_sync_check)
        outer.addWidget(form)

        self._message_label = label("", "small", wrap=True)
        outer.addWidget(self._message_label)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        test_btn = make_button("测试连接", "secondary", size="sm", icon_name="sync")
        test_btn.clicked.connect(self._test_connection)
        foot.addWidget(test_btn)
        foot.addStretch(1)
        close_btn = make_button("关闭", "ghost", size="sm")
        close_btn.clicked.connect(self.reject)
        foot.addWidget(close_btn)
        save_btn = make_button("保存", "primary", size="sm", icon_name="check")
        save_btn.clicked.connect(self._save)
        foot.addWidget(save_btn)
        outer.addLayout(foot)

        self._load_config()

    def _load_config(self) -> None:
        cfg = self._service.public_config() if self._service is not None else {}
        idx = self._backend_combo.findData(str(cfg.get("backend") or "local"))
        self._backend_combo.setCurrentIndex(max(0, idx))
        self._url_edit.setText(str(cfg.get("remote_url") or ""))
        self._supabase_url_edit.setText(str(cfg.get("supabase_url") or ""))
        self._timeout_spin.setValue(int(cfg.get("timeout_seconds") or 8))
        self._log_lines_spin.setValue(int(cfg.get("log_lines") or 60))
        self._logs_check.setChecked(bool(cfg.get("include_logs", True)))
        self._auto_sync_check.setChecked(bool(cfg.get("auto_sync", True)))
        self._supabase_key_edit.setText("")
        masked = str(cfg.get("supabase_anon_key_masked") or "")
        if masked or bool(cfg.get("supabase_key_present")):
            self._supabase_key_edit.setPlaceholderText(f"已配置公开 key（{masked}），留空保持不变")
        else:
            self._supabase_key_edit.setPlaceholderText(
                "公开的 anon / publishable key（绝不填 service_role / secret key）"
            )

    def _patch(self) -> dict[str, Any]:
        patch: dict[str, Any] = {
            "backend": self._backend_combo.currentData(),
            "remote_url": self._url_edit.text().strip(),
            "timeout_seconds": int(self._timeout_spin.value()),
            "log_lines": int(self._log_lines_spin.value()),
            "include_logs": self._logs_check.isChecked(),
            "auto_sync": self._auto_sync_check.isChecked(),
            "supabase_url": self._supabase_url_edit.text().strip(),
        }
        anon_key = self._supabase_key_edit.text().strip()
        if anon_key:
            patch["supabase_anon_key"] = anon_key
        return patch

    def _test_connection(self) -> None:
        if self._service is None:
            return
        self._message_label.setText("正在测试连接…")

        def _work() -> dict[str, Any]:
            return self._service.remote_health()

        def _ok(result: dict[str, Any]) -> None:
            ok = bool(result.get("ok"))
            text = str(result.get("message") or "连接完成")
            self._message_label.setText(text if ok else f"连接失败：{text}")
            self._message_label.setProperty("role", "ok" if ok else "error")
            self._message_label.style().unpolish(self._message_label)
            self._message_label.style().polish(self._message_label)

        def _err(message: str) -> None:
            self._message_label.setText(f"测试连接失败：{message}")
            self._message_label.setProperty("role", "error")

        run_task(_work, on_ok=_ok, on_err=_err)

    def _save(self) -> None:
        if self._service is None:
            return
        patch = self._patch()

        def _work() -> dict[str, Any]:
            return self._service.update_config(patch)

        def _ok(_result: dict[str, Any]) -> None:
            self._message_label.setText("已保存。")
            self._message_label.setProperty("role", "ok")
            if callable(self._on_saved):
                with contextlib.suppress(Exception):
                    self._on_saved()
            self.accept()

        def _err(message: str) -> None:
            self._message_label.setText(message)
            self._message_label.setProperty("role", "error")

        run_task(_work, on_ok=_ok, on_err=_err)


class FeedbackConfirmDialog(QDialog):
    """轻量确认弹窗：返回用户是否确认。"""

    @staticmethod
    def confirm(parent: QWidget | None, title: str, message: str) -> bool:
        dialog = FeedbackConfirmDialog(parent, title, message)
        return dialog.exec() == 1

    def __init__(self, parent: QWidget | None, title: str, message: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(12)
        outer.addWidget(label(message, "muted", wrap=True))
        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addStretch(1)
        cancel_btn = make_button("取消", "ghost", size="sm")
        cancel_btn.clicked.connect(self.reject)
        foot.addWidget(cancel_btn)
        ok_btn = make_button("确定", "primary", size="sm", icon_name="check")
        ok_btn.clicked.connect(self.accept)
        foot.addWidget(ok_btn)
        outer.addLayout(foot)


__all__ = ["FeedbackPage"]
