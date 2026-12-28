"""我的作品页：统一查看 / 打开 / 清理图片、对话与 AI 漫剧项目。

删除一律走二次确认对话框：列出作品、将清理的文件数量与释放空间、
漫剧影响范围，并要求勾选不可恢复确认后才可执行。
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..widgets import Card, label, make_button, pill_button
from ..workers import run_task

_KINDS = (("all", "全部"), ("image", "图片"), ("chat", "对话"), ("drama", "漫剧"))
_THUMB_W, _THUMB_H = 96, 64


def _fmt_bytes(value: Any) -> str:
    try:
        size = float(value or 0)
    except (TypeError, ValueError):
        return "—"
    if size <= 0:
        return "—"
    if size >= 1024**3:
        return f"{size / 1024**3:.1f} GB"
    if size >= 1024**2:
        return f"{size / 1024**2:.1f} MB"
    return f"{size / 1024:.0f} KB"


def _fmt_time(value: Any) -> str:
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return str(value)


class WorksPage(QWidget):
    """统一作品管理页（简单 / 专业两种模式共用）。"""

    def __init__(self, container: Any, main_window: Any) -> None:
        super().__init__()
        self.container = container
        self.ctx = main_window
        self._works: dict[str, list[dict[str, Any]]] = {"images": [], "chats": [], "drama": []}
        self._filter = "all"
        self._selected: set[str] = set()
        self._token = 0
        self._loaded = False
        self._build_root()

    # ------------------------------------------------------------- layout
    def _build_root(self) -> None:
        from ..widgets import ScrollPage

        self._scroll = ScrollPage(self)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self._scroll)

        # v0.20.1: 顶栏已经有页面标题和刷新按钮，这里不再重复标题/刷新；
        # 批量删除只在专业模式且勾选了作品时可用，放到筛选行右侧。
        self._refresh_btn = make_button("刷新", "secondary", size="sm", icon_name="refresh")
        self._refresh_btn.clicked.connect(lambda: self.reload(quiet=True))
        self._refresh_btn.hide()
        self._batch_btn = make_button("批量删除", "dangerSolid", size="sm", icon_name="deploy")
        self._batch_btn.clicked.connect(self._delete_selected)
        self._batch_btn.setEnabled(False)

        filters = QHBoxLayout()
        filters.setSpacing(6)
        self._filter_buttons: dict[str, QPushButton] = {}
        for key, text in _KINDS:
            btn = pill_button(text)
            btn.setChecked(key == self._filter)
            btn.clicked.connect(lambda _=False, k=key: self._set_filter(k))
            filters.addWidget(btn)
            self._filter_buttons[key] = btn
        filters.addStretch(1)
        filters.addWidget(self._batch_btn)
        self._scroll.body.addLayout(filters)

        self._content = QWidget()
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setSpacing(12)
        self._scroll.body.addWidget(self._content)

    # ------------------------------------------------------------- lifecycle
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self.reload(quiet=self._loaded)

    def on_hide(self) -> None:
        pass

    def refresh(self, force: bool = False) -> None:
        self.reload(quiet=not force)

    def reload(self, quiet: bool = False) -> None:
        self._token += 1
        token = self._token
        if not quiet:
            self._loading("正在加载作品…")

        def _work() -> dict[str, Any]:
            return self.container.works.list_works()

        def _ok(works: dict[str, Any]) -> None:
            if token != self._token:
                return
            self._works = works
            self._loaded = True
            self._render()

        def _err(message: str) -> None:
            if token != self._token:
                return
            self._error(message, retry=lambda: self.reload(quiet=False))

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------- render
    def _all_items(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        items.extend(self._works.get("images") or [])
        items.extend(self._works.get("chats") or [])
        items.extend(self._works.get("drama") or [])
        if self._filter == "all":
            return items
        return [item for item in items if item.get("kind") == self._filter]

    def _render(self) -> None:
        from ..widgets import clear_layout

        clear_layout(self._content_layout)
        self._sync_batch_btn()
        items = self._all_items()
        if not items:
            self._content_layout.addWidget(self._empty_card())
            tips = Card(flat=True, margins=(16, 12, 16, 12), spacing=8)
            tips.box.addWidget(label("从这里开始创作", "h3"))
            tips.box.addWidget(
                label(
                    "作品会按图片、对话和漫剧自动归档；删除前会先让你确认，确认后才真正删除。",
                    "muted",
                    wrap=True,
                )
            )
            complex_mode = getattr(self.ctx, "_mode", "complex") == "complex"
            row = QHBoxLayout()
            row.setSpacing(8)
            for text, key, tone in (
                ("去工作台生成" if complex_mode else "开始聊天或画图", "workbench", "primary"),
                ("下载推荐模型", "model_plaza", "secondary"),
                ("做 AI 漫剧", "drama", "secondary"),
            ):
                btn = make_button(text, tone, size="sm")
                btn.clicked.connect(lambda _checked=False, k=key: self.ctx.navigate(k))
                row.addWidget(btn)
            row.addStretch(1)
            tips.box.addLayout(row)
            self._content_layout.addWidget(tips)
            self._content_layout.addStretch(1)
            return

        complex_mode = getattr(self.ctx, "_mode", "complex") == "complex"
        for item in items:
            self._content_layout.addWidget(self._item_card(item, complex_mode))
        self._content_layout.addStretch(1)

    def _empty_card(self) -> Card:
        card = Card()
        card.box.addWidget(label("暂无作品", "h3"))
        card.box.addWidget(label("生成的图片、对话和漫剧项目都会显示在这里。", "muted", wrap=True))
        return card

    def _item_card(self, item: dict[str, Any], complex_mode: bool) -> Card:
        card = Card(flat=True, margins=(14, 10, 14, 10), spacing=6)
        row = QHBoxLayout()
        row.setSpacing(12)

        if complex_mode:
            check = QCheckBox()
            check.setChecked(item["id"] in self._selected)
            check.stateChanged.connect(lambda _state, iid=item["id"]: self._toggle_select(iid, check.isChecked()))
            row.addWidget(check)

        thumbnail = self._thumbnail(item)
        row.addWidget(thumbnail)

        meta = QVBoxLayout()
        meta.setSpacing(2)
        meta.addWidget(label(str(item.get("title") or "未命名"), "h3"))
        detail = str(item.get("detail") or "")
        preview = str((item.get("meta") or {}).get("preview") or "")
        if preview:
            detail = f"{detail} · {preview}" if detail else preview
        if detail:
            meta.addWidget(label(detail, "small", wrap=True))
        foot = QLabel(
            f"{_fmt_time(item.get('updated_at'))} · {_fmt_bytes(item.get('size_bytes'))} · "
            f"{item.get('file_count', 0)} 个文件"
        )
        foot.setProperty("role", "small")
        meta.addWidget(foot)
        row.addLayout(meta, 1)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        open_btn = make_button("打开", "ghost", size="sm", icon_name="folder")
        open_btn.clicked.connect(lambda _=False, it=item: self._open_item(it))
        actions.addWidget(open_btn)
        delete_btn = make_button("删除", "ghost", size="sm", icon_name="deploy")
        delete_btn.setProperty("danger", "true")
        delete_btn.clicked.connect(lambda _=False, it=item: self._delete_single(it))
        actions.addWidget(delete_btn)
        row.addLayout(actions)

        card.box.addLayout(row)
        return card

    def _thumbnail(self, item: dict[str, Any]) -> QLabel:
        thumb = QLabel()
        thumb.setFixedSize(_THUMB_W, _THUMB_H)
        thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview = str(item.get("preview") or "")
        if item.get("kind") == "image" and preview and os.path.isfile(preview):
            pix = QPixmap(preview)
            if not pix.isNull():
                thumb.setPixmap(pix.scaled(_THUMB_W, _THUMB_H, Qt.AspectRatioMode.KeepAspectRatio))
                return thumb
        placeholder = {"image": "🖼", "chat": "💬", "drama": "🎬"}.get(str(item.get("kind")), "•")
        thumb.setText(placeholder)
        thumb.setProperty("role", "muted")
        return thumb

    # ------------------------------------------------------------- actions
    def _set_filter(self, key: str) -> None:
        self._filter = key
        for k, btn in self._filter_buttons.items():
            btn.setChecked(k == key)
        self._render()

    def _sync_batch_btn(self) -> None:
        complex_mode = getattr(self.ctx, "_mode", "complex") == "complex"
        self._batch_btn.setVisible(complex_mode)
        self._batch_btn.setEnabled(complex_mode and bool(self._selected))

    def _toggle_select(self, item_id: str, checked: bool) -> None:
        if checked:
            self._selected.add(item_id)
        else:
            self._selected.discard(item_id)
        self._sync_batch_btn()

    def _open_item(self, item: dict[str, Any]) -> None:
        kind = str(item.get("kind"))
        if kind == "image":
            preview = str(item.get("preview") or "")
            if preview and os.path.isfile(preview):
                QDesktopServices.openUrl(QUrl.fromLocalFile(preview))
                return
            files = item.get("files") or []
            if files:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(files[0]).parent)))
        elif kind == "drama":
            self.ctx.navigate("drama")
        else:
            self.ctx.navigate("workbench")

    def _delete_single(self, item: dict[str, Any]) -> None:
        self._selected = {item["id"]}
        self._confirm_delete()

    def _delete_selected(self) -> None:
        if not self._selected:
            self.ctx.toast("请先勾选要删除的作品", "warn", 2400)
            return
        self._confirm_delete()

    def _confirm_delete(self) -> None:
        items = [item for item in self._all_items() if item["id"] in self._selected]
        if not items:
            return
        total_files = sum(int(i.get("file_count") or 0) for i in items)
        total_bytes = sum(int(i.get("size_bytes") or 0) for i in items)
        drama_lines: list[str] = []
        approved_titles: list[str] = []
        for item in items:
            if item.get("kind") != "drama":
                continue
            meta = item.get("meta") or {}
            drama_lines.append(
                f"· {item.get('title')}：{meta.get('characters', 0)} 角色 · "
                f"{meta.get('episodes', 0)} 集 · {meta.get('shots', 0)} 镜头"
            )
            if meta.get("has_approved"):
                approved_titles.append(str(item.get("title") or item.get("id")))
        requires_approved_confirm = bool(approved_titles)

        box = QDialog(self)
        box.setWindowTitle("确认删除作品")
        box.setModal(True)
        layout = QVBoxLayout(box)
        layout.addWidget(label("将删除以下作品，产物文件一并清理，删除后无法恢复：", "h3", wrap=True))
        for item in items:
            layout.addWidget(label(f"· {item.get('title')}（{item.get('detail') or '—'}）", "small"))
        layout.addWidget(
            label(
                f"共 {len(items)} 项 · {total_files} 个文件 · 预计释放 {_fmt_bytes(total_bytes)}",
                "muted",
                wrap=True,
            )
        )
        if drama_lines:
            layout.addWidget(label("漫剧影响范围：", "h3"))
            for line in drama_lines:
                layout.addWidget(label(line, "small"))
        if requires_approved_confirm:
            layout.addWidget(
                label(
                    "注意：以下漫剧包含已定稿角色/资产，删除将一并清除且无法恢复："
                    + "、".join(approved_titles)
                    + "。默认已阻断，必须完成下方二次确认才能删除。",
                    "error",
                    wrap=True,
                )
            )

        confirm_check = QCheckBox("我确认删除这些文件，删除后无法恢复")
        layout.addWidget(confirm_check)
        approved_check: QCheckBox | None = None
        if requires_approved_confirm:
            approved_check = QCheckBox("我已知晓将删除定稿角色/资产，并承担不可恢复的后果")
            approved_check.setEnabled(False)
            layout.addWidget(approved_check)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_btn = make_button("取消", "secondary", size="sm")
        ok_btn = make_button("确认删除", "dangerSolid", size="sm")
        ok_btn.setEnabled(False)

        def _on_toggle(_checked: bool = False) -> None:
            general_ok = bool(confirm_check.isChecked())
            if approved_check is not None:
                approved_check.setEnabled(general_ok)
                if not general_ok:
                    approved_check.setChecked(False)
                ok_btn.setEnabled(general_ok and bool(approved_check.isChecked()))
                return
            ok_btn.setEnabled(general_ok)

        confirm_check.toggled.connect(_on_toggle)
        if approved_check is not None:
            approved_check.toggled.connect(_on_toggle)
        cancel_btn.clicked.connect(box.reject)
        ok_btn.clicked.connect(box.accept)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(ok_btn)
        layout.addLayout(buttons)

        accepted = box.exec() == QDialog.DialogCode.Accepted
        approved_confirm = (approved_check is None) or (approved_check.isChecked())
        if not accepted or not confirm_check.isChecked() or not approved_confirm:
            self._selected.difference_update({item["id"] for item in items})
            return
        self._run_delete([item["id"] for item in items], force_approved=requires_approved_confirm)

    def _run_delete(self, ids: list[str], *, force_approved: bool = False) -> None:
        self.set_busy(True)

        def _work() -> dict[str, Any]:
            preview = self.container.works.preview_delete(ids, force_approved=force_approved)
            return self.container.works.delete_works(
                ids,
                confirm_token=preview.get("confirm_token"),
                force_approved=force_approved,
            )

        def _ok(result: dict[str, Any]) -> None:
            self.set_busy(False)
            freed = int(result.get("freed_bytes") or 0)
            removed = int(result.get("removed_files") or 0)
            warnings = result.get("warnings") or []
            self._selected.clear()
            self.reload(quiet=True)
            if warnings:
                self.ctx.toast(f"部分项目未完全清理：{warnings[0]}", "warn", 4200)
            else:
                self.ctx.toast(
                    f"已删除 {len(result.get('deleted') or [])} 项，释放 {_fmt_bytes(freed)}（{removed} 个文件）",
                    "success",
                    3200,
                )

        def _err(message: str) -> None:
            self.set_busy(False)
            self.ctx.toast(f"删除失败：{message}", "error", 4200)

        run_task(_work, on_ok=_ok, on_err=_err)

    def set_busy(self, busy: bool) -> None:
        self._refresh_btn.setEnabled(not busy)
        if hasattr(self, "_batch_btn"):
            self._sync_batch_btn()
            if busy:
                self._batch_btn.setEnabled(False)

    def _loading(self, text: str) -> None:
        from ..widgets import clear_layout

        clear_layout(self._content_layout)
        self._content_layout.addWidget(label(text, "muted"))

    def _error(self, message: str, retry: Any) -> None:
        from ..widgets import clear_layout

        clear_layout(self._content_layout)
        card = Card()
        card.box.addWidget(label("加载失败", "h2"))
        card.box.addWidget(label(message, "error", wrap=True, selectable=True))
        btn = make_button("重试", "secondary", size="sm")
        btn.clicked.connect(retry)
        card.box.addWidget(btn)
        self._content_layout.addWidget(card)
