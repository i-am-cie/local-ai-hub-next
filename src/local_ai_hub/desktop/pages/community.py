"""社区动态页与「社区新鲜事」精简卡片（v0.16.0）。

专业模式：完整社区动态页（来源筛选、搜索、今日/本周/最新、刷新、打开原文、复制链接、来源管理）。
简单模式：首页 / 工作台内嵌精简的「社区新鲜事」卡片，点标题在浏览器打开原文。
所有网络拉取都在后台线程执行，页面只读本地缓存并展示；不登录、不发帖、不采集隐私。
"""

from __future__ import annotations

import contextlib
import html as html_lib
import os
import queue
import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx
from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import motion
from ..widgets import (
    Card,
    FlowLayout,
    ToggleSwitch,
    badge,
    clear_layout,
    copy_to_clipboard,
    label,
    make_button,
    pill_button,
)
from ..workers import run_task

_KIND_TONE = {
    "hf": "blue",
    "github": "purple",
    "hn": "amber",
    "reddit": "rose",
    "civitai": "cyan",
    "rss": "green",
}
_KIND_SHORT = {
    "hf": "HF",
    "github": "GH",
    "hn": "HN",
    "reddit": "R",
    "civitai": "CV",
    "rss": "RSS",
}
_SORT_OPTIONS = (("latest", "最新"), ("today", "今日"), ("week", "本周"))
_MAX_THUMBNAIL_BYTES = 600_000


def source_tone(kind: Any) -> str:
    return _KIND_TONE.get(str(kind or "rss").lower(), "gray")


def source_initial(item: dict[str, Any]) -> str:
    kind = str(item.get("source_kind") or "rss").lower()
    if kind in _KIND_SHORT:
        return _KIND_SHORT[kind]
    name = str(item.get("source_name") or "AI")
    return name[:2] or "AI"


def community_time_text(value: Any) -> str:
    if not value:
        return "时间未知"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        now = datetime.now(parsed.tzinfo)
        delta_days = (now.date() - parsed.date()).days
        if delta_days == 0:
            return f"今天 {parsed:%H:%M}"
        if delta_days == 1:
            return f"昨天 {parsed:%H:%M}"
        if parsed.year == now.year:
            return f"{parsed:%m-%d %H:%M}"
        return f"{parsed:%Y-%m-%d}"
    except (ValueError, TypeError, OverflowError):
        text = str(value)
        return text[:16].replace("T", " ")


def _short_name(name: Any, limit: int = 22) -> str:
    text = str(name or "社区")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _notify(ctx: Any, message: str, tone: str = "info", ms: int = 2600) -> None:
    toast = getattr(ctx, "toast", None)
    if callable(toast):
        with contextlib.suppress(Exception):
            toast(message, tone, ms)


def _network_disabled(container: Any) -> bool:
    service = getattr(container, "community", None)
    checker = getattr(service, "_network_disabled", None)
    if callable(checker):
        try:
            return bool(checker())
        except Exception:  # noqa: BLE001
            pass
    return os.environ.get("LAH_DISABLE_NETWORK", "").strip().lower() in {"1", "true", "yes", "on"}


def _download_thumbnail(url: str) -> bytes:
    headers = {"User-Agent": "LocalAIHub/0.16 community-reader"}
    with httpx.Client(timeout=8.0, follow_redirects=True, trust_env=False, headers=headers) as client:
        response = client.get(url)
        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}")
        content_type = str(response.headers.get("content-type") or "").lower()
        if content_type and not content_type.startswith("image/"):
            raise ValueError("not an image")
        content = response.content
        if len(content) > _MAX_THUMBNAIL_BYTES:
            raise ValueError("image too large")
        return content


class CommunityThumbnail(QLabel):
    """Safe placeholder first; optionally fades in a remote thumbnail asynchronously."""

    def __init__(self, item: dict[str, Any], allow_remote: bool = True, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("communityThumb")
        self.setProperty("role", "badge")
        self.setProperty("tone", source_tone(item.get("source_kind")))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedSize(76, 76)
        self.setText(source_initial(item))
        self._url = str(item.get("thumbnail") or "").strip()
        self._allow_remote = allow_remote
        if allow_remote and self._url.startswith(("http://", "https://")):
            url = self._url
            run_task(lambda: _download_thumbnail(url), on_ok=self._apply_image, on_err=self._ignore)

    def _ignore(self, _message: str) -> None:
        return

    def _apply_image(self, data: Any) -> None:
        if not isinstance(data, (bytes, bytearray)) or not data:
            return
        try:
            pixmap = QPixmap()
            if pixmap.loadFromData(bytes(data)):
                scaled = pixmap.scaled(
                    self.size(),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self.setPixmap(scaled)
                self.setText("")
        except RuntimeError:
            # Widget was destroyed while the background download was in flight.
            return


class _TitleLink(QLabel):
    """Theme-aware clickable headline (keeps normal text colour instead of default blue links)."""

    clicked = Signal()

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setProperty("role", "h3")
        self.setWordWrap(True)
        self.setMaximumHeight(48)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("点标题在浏览器打开原文")

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class CommunityPage(QWidget):
    """专业模式「社区动态」完整页面（简单模式也可通过「查看全部」进入）。"""

    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._feed: dict[str, Any] | None = None
        self._token = 0
        self._loaded = False
        self._busy = False
        self._source = "all"
        self._sort = "latest"
        self._query = ""
        self._limit = 20
        self._suppress_auto_refresh = False
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(320)
        self._search_timer.timeout.connect(self._apply_search)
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
        simple_mode = getattr(self.ctx, "_mode", "complex") == "simple" or getattr(self.ctx, "mode", "") == "simple"
        title_col.addWidget(label("AI 新鲜事" if simple_mode else "社区动态", "h1"))
        title_col.addWidget(
            label(
                "看看 AI 圈最近的新鲜事，点标题就能看原文；也可以按来源筛选，或搜一个关键词。"
                if simple_mode
                else "看看 AI 圈最近的新鲜事，点标题就能看原文；可按来源筛选、搜关键词或换时间排序。",
                "muted",
                wrap=True,
            )
        )
        head.addLayout(title_col, 1)
        actions = QVBoxLayout()
        actions.setSpacing(6)
        action_row = QHBoxLayout()
        action_row.setSpacing(6)
        if getattr(self.ctx, "_mode", "complex") == "simple":
            back_btn = make_button("← 返回首页", "ghost", size="sm")
            back_btn.clicked.connect(lambda: self.ctx.navigate("dashboard"))
            action_row.addWidget(back_btn)
        self._refresh_btn = make_button("刷新", "primary", size="sm", icon_name="refresh")
        self._refresh_btn.clicked.connect(lambda: self._refresh(manual=True))
        action_row.addWidget(self._refresh_btn)
        manage_btn = make_button("管理新闻来源", "secondary", size="sm", icon_name="settings")
        manage_btn.clicked.connect(self._open_manager)
        action_row.addWidget(manage_btn)
        if not simple_mode:
            ai_settings_btn = make_button("AI 总结设置", "secondary", size="sm", icon_name="settings")
            ai_settings_btn.clicked.connect(self._open_ai_settings)
            action_row.addWidget(ai_settings_btn)
        clear_btn = make_button("清空已存内容", "ghost", size="sm")
        clear_btn.clicked.connect(self._clear_cache)
        action_row.addWidget(clear_btn)
        for btn in (manage_btn, clear_btn):
            btn.setVisible(not simple_mode)
        action_row.addStretch(1)
        actions.addLayout(action_row)
        head.addLayout(actions, 0)
        body.addLayout(head)

        status_card = Card(flat=True, margins=(14, 10, 14, 10), spacing=4)
        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self._updated_label = label("上次更新：尚未更新", "small", wrap=True)
        status_row.addWidget(self._updated_label, 1)
        self._status_label = label("", "small", wrap=True)
        status_row.addWidget(self._status_label, 1)
        self._offline_badge = badge("离线模式", "amber")
        self._offline_badge.setVisible(False)
        status_row.addWidget(self._offline_badge)
        status_card.box.addLayout(status_row)
        self._error_label = label("", "warn", wrap=True)
        self._error_label.setVisible(False)
        status_card.box.addWidget(self._error_label)
        body.addWidget(status_card)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("搜索标题、摘要、标签或作者…")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.textChanged.connect(lambda _text: self._search_timer.start())
        search_row.addWidget(self._search_edit, 1)
        self._sort_buttons: dict[str, Any] = {}
        for key, text in _SORT_OPTIONS:
            btn = pill_button(text)
            btn.setChecked(key == self._sort)
            btn.clicked.connect(lambda _=False, k=key: self._set_sort(k))
            search_row.addWidget(btn)
            self._sort_buttons[key] = btn
        body.addLayout(search_row)

        self._chips_holder = QWidget()
        self._chips_layout = FlowLayout(self._chips_holder, margin=0, h_spacing=6, v_spacing=6)
        body.addWidget(self._chips_holder)

        self._content = QWidget()
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(12)
        body.addWidget(self._content)
        body.addStretch(1)

    # ----------------------------------------------------------------- lifecycle
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        params = params or {}
        requested_source = str(params.get("source") or "")
        if requested_source:
            self._source = requested_source
        self._suppress_auto_refresh = False
        self._load(quiet=self._loaded)

    def on_hide(self) -> None:
        pass

    def refresh(self, force: bool = False) -> None:
        if force:
            self._refresh(manual=True)
        else:
            self._load(quiet=True)

    def on_settings_changed(self) -> None:
        if self._loaded:
            self._load(quiet=True)

    # ----------------------------------------------------------------- data flow
    def _load(self, quiet: bool = False) -> None:
        self._token += 1
        token = self._token
        if not quiet:
            clear_layout(self._content_layout)
            loading = Card(flat=True, margins=(16, 30, 16, 30))
            loading.box.addWidget(label("正在加载新闻…", "muted"))
            self._content_layout.addWidget(loading)
        service = getattr(self.container, "community", None)
        if service is None:
            self._show_error("当前环境不支持社区动态")
            return

        def _work() -> dict[str, Any]:
            return service.get_feed(
                source=self._source,
                query=self._query,
                sort=self._sort,
                refresh=False,
                limit=self._limit,
            )

        run_task(
            _work, on_ok=lambda data: self._on_feed(token, data), on_err=lambda msg: self._on_load_error(token, msg)
        )

    def _on_feed(self, token: int, feed: dict[str, Any]) -> None:
        if token != self._token:
            return
        self._feed = feed
        self._loaded = True
        self._render()
        if not self._suppress_auto_refresh and feed.get("needs_refresh") and not feed.get("offline") and not self._busy:
            QTimer.singleShot(0, lambda: self._refresh(manual=False))

    def _on_load_error(self, token: int, message: str) -> None:
        if token != self._token:
            return
        self._show_error(message)

    def _show_error(self, message: str) -> None:
        clear_layout(self._content_layout)
        card = Card()
        simple = getattr(self.ctx, "_mode", "complex") == "simple"
        card.box.addWidget(label("新闻暂时没加载出来" if simple else "社区动态加载失败", "h2"))
        card.box.addWidget(label("检查一下网络，再点「重试」试试。" if simple else message, "error", wrap=True))
        retry = make_button("重试", "secondary", size="sm")
        retry.clicked.connect(lambda: self._load(quiet=False))
        row = QHBoxLayout()
        row.addWidget(retry)
        row.addStretch(1)
        card.box.addLayout(row)
        self._content_layout.addWidget(card)

    def _refresh(self, manual: bool = True) -> None:
        if self._busy:
            return
        service = getattr(self.container, "community", None)
        if service is None:
            return
        self._busy = True
        self._suppress_auto_refresh = False
        self._refresh_btn.setEnabled(False)
        self._refresh_btn.setText("刷新中…")
        if manual:
            self._status_label.setText("正在并发刷新各来源…")
        self._token += 1
        token = self._token

        def _work() -> dict[str, Any]:
            return service.get_feed(
                source=self._source,
                query=self._query,
                sort=self._sort,
                refresh=True,
                limit=self._limit,
            )

        def _ok(feed: dict[str, Any]) -> None:
            if token != self._token:
                return
            self._feed = feed
            self._loaded = True
            self._render()
            if manual:
                enabled = [s for s in feed.get("sources") or [] if s.get("enabled")]
                failed = [s for s in enabled if not s.get("ok")]
                ok_count = len(enabled) - len(failed)
                if feed.get("offline"):
                    _notify(
                        self.ctx,
                        "现在没网，先看看上次保存的内容",
                        "warn",
                        3200,
                    )
                elif failed:
                    _notify(
                        self.ctx,
                        f"刷新完成：{ok_count} 个来源更新成功，{len(failed)} 个暂时打不开（先显示上次内容）",
                        "warn",
                        3600,
                    )
                else:
                    _notify(self.ctx, f"刷新完成：{feed.get('total', 0)} 条社区动态", "success", 2400)

        def _err(message: str) -> None:
            if token != self._token:
                return
            if manual:
                _notify(self.ctx, f"刷新失败：{message}", "error", 3600)

        def _done() -> None:
            self._busy = False
            self._refresh_btn.setEnabled(True)
            self._refresh_btn.setText("刷新")

        run_task(_work, on_ok=_ok, on_err=_err, on_done=_done)

    # --------------------------------------------------------------- interactions
    def _set_source(self, source_id: str) -> None:
        self._source = source_id
        self._suppress_auto_refresh = False
        self._load(quiet=True)

    def _set_sort(self, sort_key: str) -> None:
        if sort_key not in {key for key, _ in _SORT_OPTIONS}:
            return
        self._sort = sort_key
        for key, btn in self._sort_buttons.items():
            btn.setChecked(key == sort_key)
        self._suppress_auto_refresh = False
        self._load(quiet=True)

    def _apply_search(self) -> None:
        text = self._search_edit.text().strip()
        if text == self._query:
            return
        self._query = text
        self._suppress_auto_refresh = False
        self._load(quiet=True)

    def _clear_cache(self) -> None:
        service = getattr(self.container, "community", None)
        if service is None:
            return
        try:
            service.clear_cache()
        except Exception as exc:  # noqa: BLE001
            _notify(self.ctx, f"清空失败：{exc}", "error", 3200)
            return
        self._feed = None
        self._suppress_auto_refresh = True
        self._load(quiet=True)
        _notify(self.ctx, "已清空已存新闻；点「刷新」可以重新拉取", "success", 3000)

    def _open_manager(self) -> None:
        open_source_manager(self, self.container, on_changed=self._after_sources_changed)

    def _after_sources_changed(self) -> None:
        if self._source != "all":
            service = getattr(self.container, "community", None)
            if service is not None:
                valid_ids = {s["id"] for s in service.list_sources() if s.get("enabled")}
                if self._source not in valid_ids:
                    self._source = "all"
        self._load(quiet=True)

    def _open_url(self, url: str) -> None:
        if url.startswith(("http://", "https://")):
            QDesktopServices.openUrl(QUrl(url))

    def _copy_link(self, url: str) -> None:
        copy_to_clipboard(url)
        _notify(self.ctx, "已复制链接", "success", 1800)

    def _load_more(self) -> None:
        self._limit = min(300, self._limit + 20)
        self._load(quiet=True)

    def _open_ai_summary(self, item: dict[str, Any]) -> None:
        simple = getattr(self.ctx, "_mode", "complex") == "simple"
        dialog = CommunityAISummaryDialog(
            self.window(),
            self.container,
            item,
            simple=simple,
            on_open_settings=None if simple else self._open_ai_settings,
        )
        dialog.exec()

    def _open_ai_settings(self) -> None:
        CommunityAISettingsDialog(self.window(), self.container).exec()

    # -------------------------------------------------------------------- render
    def _render(self) -> None:
        clear_layout(self._content_layout)
        feed = self._feed or {}
        self._render_status(feed)
        self._render_chips(feed)
        items = [item for item in (feed.get("items") or []) if isinstance(item, dict)]
        if not items:
            card = Card()
            simple = getattr(self.ctx, "_mode", "complex") == "simple"
            if self._query:
                card.box.addWidget(label("没有找到相关新闻" if simple else "没有找到匹配的社区条目", "h2", wrap=True))
                card.box.addWidget(label("换个关键词，或清除搜索后重试。", "muted", wrap=True))
            elif feed.get("offline"):
                card.box.addWidget(
                    label(
                        "现在没网，先看看上次保存的内容" if simple else "现在没网，也还没有上次保存的新闻",
                        "h2",
                        wrap=True,
                    )
                )
                card.box.addWidget(
                    label(
                        "等网络恢复后再点右上角「刷新」就好。"
                        if simple
                        else "等网络恢复后再点右上角「刷新」；离线时不会发起任何联网请求。",
                        "muted",
                        wrap=True,
                    )
                )
            else:
                card.box.addWidget(label("还没加载出新闻" if simple else "还没有社区动态", "h2", wrap=True))
                card.box.addWidget(
                    label(
                        "点右上角「刷新」看看 AI 圈最近在聊什么。"
                        if simple
                        else "点击右上角「刷新」拉取公开社区来源；也可以到「管理来源」添加自己的 RSS / Atom。",
                        "muted",
                        wrap=True,
                    )
                )
                row = QHBoxLayout()
                btn = make_button("立即刷新", "primary", size="sm", icon_name="refresh")
                btn.clicked.connect(lambda: self._refresh(manual=True))
                row.addWidget(btn)
                row.addStretch(1)
                card.box.addLayout(row)
            self._content_layout.addWidget(card)
            return
        for idx, item in enumerate(items):
            card = self._item_card(item)
            self._content_layout.addWidget(card)
            if idx < 6:
                motion.fade_in_slide(card, dy=4, ms=140)
        if int(feed.get("total") or 0) > len(items):
            more = make_button(f"加载更多（已显示 {len(items)} / {feed.get('total')}）", "secondary", size="sm")
            more.clicked.connect(self._load_more)
            row = QHBoxLayout()
            row.addWidget(more)
            row.addStretch(1)
            self._content_layout.addLayout(row)

    def _render_status(self, feed: dict[str, Any]) -> None:
        last_updated = str(feed.get("last_updated") or "")
        text = f"上次更新：{community_time_text(last_updated)}" if last_updated else "上次更新：尚未更新"
        self._updated_label.setText(text)
        sources = [s for s in (feed.get("sources") or []) if s.get("enabled")]
        if feed.get("offline"):
            self._status_label.setText(
                f"现在没网，先看看上次保存的 {len(sources)} 个来源"
                if getattr(self.ctx, "_mode", "complex") == "simple"
                else f"离线模式 · 显示上次保存的 {len(sources)} 个来源"
            )
            self._offline_badge.setVisible(True)
        else:
            ok_count = sum(1 for s in sources if s.get("ok"))
            ttl = (feed.get("cache") or {}).get("ttl_minutes") or "—"
            if getattr(self.ctx, "_mode", "complex") == "simple":
                self._status_label.setText(f"已更新 {ok_count}/{len(sources)} 个来源")
            else:
                self._status_label.setText(f"已更新 {ok_count}/{len(sources)} 个来源")
                self._status_label.setToolTip(f"新闻会先保存在本机，{ttl} 分钟后再次打开会自动检查新内容")
            self._offline_badge.setVisible(False)
        failed = [s for s in sources if s.get("enabled") and not s.get("ok") and s.get("error")]
        if failed:
            details = "；".join(f"{_short_name(s.get('name'), 18)}：{s.get('error')}" for s in failed)
            self._error_label.setText(f"部分来源暂时打不开，先显示上次保存的内容：{details}")
            self._error_label.setVisible(True)
        else:
            self._error_label.setVisible(False)

    def _render_chips(self, feed: dict[str, Any]) -> None:
        clear_layout(self._chips_layout)
        sources = [s for s in (feed.get("sources") or []) if s.get("enabled")]
        active_ids = {s["id"] for s in sources}
        if self._source != "all" and self._source not in active_ids:
            self._source = "all"
        all_btn = pill_button(f"全部 · {feed.get('total', 0)}")
        all_btn.setChecked(self._source == "all")
        all_btn.clicked.connect(lambda _=False: self._set_source("all"))
        self._chips_layout.addWidget(all_btn)
        for source in sources:
            mark = "" if source.get("ok") else " · ⚠"
            text = f"{_short_name(source.get('name'))}{mark}"
            btn = pill_button(text)
            btn.setChecked(self._source == source["id"])
            tip = source.get("note") or source.get("description") or source.get("name") or ""
            if source.get("error"):
                tip = f"{tip}\n最近错误：{source.get('error')}".strip()
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _=False, sid=source["id"]: self._set_source(sid))
            self._chips_layout.addWidget(btn)

    def _item_card(self, item: dict[str, Any]) -> Card:
        # 紧凑新闻流：固定高度信息（来源 / 时间 / 热度 / 标题 2 行 / 摘要 2 行），
        # 长正文与 AI 讲解绝不在这里撑开首条卡片。
        card = Card(flat=True, margins=(12, 10, 12, 10), spacing=4)
        row = QHBoxLayout()
        row.setSpacing(10)
        allow_remote = not _network_disabled(self.container)
        thumb = CommunityThumbnail(item, allow_remote=allow_remote)
        thumb.setFixedSize(56, 56)
        row.addWidget(thumb, 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setSpacing(3)
        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        meta_row.addWidget(
            badge(_short_name(item.get("source_name") or "社区", 18), source_tone(item.get("source_kind")))
        )
        if item.get("stale"):
            stale_badge = badge("上次内容", "amber")
            if item.get("source_error"):
                stale_badge.setToolTip(str(item.get("source_error")))
            meta_row.addWidget(stale_badge)
        heat_label = str(item.get("heat_label") or "").strip()
        if heat_label:
            meta_row.addWidget(badge(heat_label, "gray"))
        meta_row.addWidget(label(community_time_text(item.get("published_at")), "small"))
        meta_row.addStretch(1)
        col.addLayout(meta_row)

        url = str(item.get("url") or "")
        title = _truncate(item.get("title") or "未命名", 64)
        title_label = _TitleLink(title)
        title_label.clicked.connect(lambda u=url: self._open_url(u))
        col.addWidget(title_label)

        summary = _truncate(item.get("summary") or "", 110)
        if summary:
            summary_label = label(summary, "muted", wrap=True)
            summary_label.setMaximumHeight(40)
            col.addWidget(summary_label)

        foot = QHBoxLayout()
        foot.setSpacing(6)
        tags = [str(t) for t in (item.get("tags") or []) if str(t).strip()]
        for tag in tags[:2]:
            foot.addWidget(badge(_short_name(tag, 12), "gray"))
        foot.addStretch(1)
        ai_btn = make_button(
            "AI 讲讲" if getattr(self.ctx, "_mode", "complex") == "simple" else "AI 总结", "secondary", size="sm"
        )
        ai_btn.clicked.connect(lambda _=False, it=item: self._open_ai_summary(it))
        foot.addWidget(ai_btn)
        open_btn = make_button("打开原文", "secondary", size="sm", icon_name="external")
        open_btn.clicked.connect(lambda _=False, u=url: self._open_url(u))
        foot.addWidget(open_btn)
        copy_btn = make_button("复制链接", "ghost", size="sm", icon_name="copy")
        copy_btn.clicked.connect(lambda _=False, u=url: self._copy_link(u))
        foot.addWidget(copy_btn)
        col.addLayout(foot)
        row.addLayout(col, 1)
        card.box.addLayout(row)
        return card


class SimpleCommunityCard(Card):
    """简单模式首页 / 工作台的「社区新鲜事」精简卡片。"""

    def __init__(self, container: Any, ctx: Any, parent: QWidget | None = None):
        super().__init__(parent, margins=(20, 16, 20, 16), spacing=8)
        self.container = container
        self.ctx = ctx
        self._feed: dict[str, Any] | None = None
        self._token = 0
        self._busy = False
        self._build_ui()
        QTimer.singleShot(0, self._load)

    def _build_ui(self) -> None:
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(label("AI 圈新鲜事", "h2"))
        head.addStretch(1)
        self._updated_label = label("", "small")
        head.addWidget(self._updated_label)
        self._refresh_btn = make_button("刷新", "ghost", size="sm", icon_name="refresh")
        self._refresh_btn.clicked.connect(self._refresh)
        head.addWidget(self._refresh_btn)
        self.box.addLayout(head)
        self.box.addWidget(label("看看 AI 圈最近的新鲜事，点标题看原文。", "muted", wrap=True))
        self._list_holder = QWidget()
        self._list_layout = QVBoxLayout(self._list_holder)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(6)
        self.box.addWidget(self._list_holder)
        self._empty_label = label("正在读取社区新鲜事…", "small", wrap=True)
        self._list_layout.addWidget(self._empty_label)
        foot = QHBoxLayout()
        foot.setSpacing(8)
        view_btn = make_button("看更多新闻", "secondary", size="sm", icon_name="external")
        view_btn.clicked.connect(lambda: self.ctx.navigate("community"))
        foot.addWidget(view_btn)
        foot.addStretch(1)
        self.box.addLayout(foot)

    def _load(self) -> None:
        service = getattr(self.container, "community", None)
        if service is None:
            self._empty_label.setText("当前环境不支持社区动态。")
            return
        self._token += 1
        token = self._token

        def _work() -> dict[str, Any]:
            return service.get_feed(source="all", query="", sort="latest", refresh=False, limit=3)

        def _ok(feed: dict[str, Any]) -> None:
            if token != self._token:
                return
            self._feed = feed
            self._render()
            if feed.get("needs_refresh") and not feed.get("offline") and not self._busy:
                QTimer.singleShot(0, self._refresh_automatic)

        run_task(_work, on_ok=_ok, on_err=lambda _msg: self._set_error())

    def _set_error(self) -> None:
        if self._feed is None:
            with contextlib.suppress(RuntimeError):
                self._empty_label.setText("社区新鲜事暂时读取失败，点右上角「刷新」再试一次。")

    def _refresh_automatic(self) -> None:
        if self._busy:
            return
        self._refresh(manual=False)

    def _refresh(self, manual: bool = True) -> None:
        if self._busy:
            return
        service = getattr(self.container, "community", None)
        if service is None:
            return
        self._busy = True
        self._refresh_btn.setEnabled(False)
        self._refresh_btn.setText("刷新中…")
        self._token += 1
        token = self._token

        def _work() -> dict[str, Any]:
            return service.get_feed(source="all", query="", sort="latest", refresh=True, limit=3)

        def _ok(feed: dict[str, Any]) -> None:
            if token != self._token:
                return
            self._feed = feed
            self._render()
            if manual:
                _notify(self.ctx, "社区新鲜事已刷新", "success", 1800)

        def _err(message: str) -> None:
            if token != self._token:
                return
            self._set_error()
            if manual:
                _notify(self.ctx, f"刷新失败：{message}", "error", 3000)

        def _done() -> None:
            self._busy = False
            self._refresh_btn.setEnabled(True)
            self._refresh_btn.setText("刷新")

        run_task(_work, on_ok=_ok, on_err=_err, on_done=_done)

    def _render(self) -> None:
        clear_layout(self._list_layout)
        feed = self._feed or {}
        updated = str(feed.get("last_updated") or "")
        self._updated_label.setText(f"更新于 {community_time_text(updated)}" if updated else "")
        items = [item for item in (feed.get("items") or []) if isinstance(item, dict)]
        if not items:
            empty = label(
                "还没加载出新鲜事；点右上角「刷新」看看 AI 圈最近在聊什么。"
                if not feed.get("offline")
                else "现在没网，先看看上次存下的内容；等网络恢复再刷新就好。",
                "small",
                wrap=True,
            )
            self._list_layout.addWidget(empty)
            return
        for item in items[:3]:
            self._list_layout.addWidget(self._compact_row(item))
        if feed.get("offline"):
            self._list_layout.addWidget(label("现在没网，显示的是上次存下的内容。", "small", wrap=True))

    def _compact_row(self, item: dict[str, Any]) -> QWidget:
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(8)
        row.addWidget(badge(_short_name(item.get("source_name") or "社区", 16), source_tone(item.get("source_kind"))))
        col = QVBoxLayout()
        col.setSpacing(1)
        url = str(item.get("url") or "")
        title_label = _TitleLink(_truncate(item.get("title") or "未命名", 58))
        title_label.setMaximumHeight(44)
        title_label.clicked.connect(lambda u=url: self._open_url(u))
        col.addWidget(title_label)
        bits = [community_time_text(item.get("published_at"))]
        if item.get("heat_label"):
            bits.append(str(item.get("heat_label")))
        col.addWidget(label(" · ".join(bits), "small", wrap=True))
        row.addLayout(col, 1)
        ai_btn = make_button("AI 讲讲", "secondary", size="sm")
        ai_btn.clicked.connect(lambda _=False, it=item: self._open_ai_summary(it))
        row.addWidget(ai_btn, 0, Qt.AlignmentFlag.AlignTop)
        copy_btn = make_button("", "ghost", size="sm", icon_name="copy", tooltip="复制链接")
        copy_btn.clicked.connect(lambda _=False, u=url: self._copy_link(u))
        row.addWidget(copy_btn, 0, Qt.AlignmentFlag.AlignTop)
        return holder

    def _open_ai_summary(self, item: dict[str, Any]) -> None:
        CommunityAISummaryDialog(
            self.window(),
            self.container,
            item,
            simple=True,
            on_open_settings=None,
        ).exec()

    def _copy_link(self, url: str) -> None:
        copy_to_clipboard(url)
        _notify(self.ctx, "已复制链接", "success", 1600)

    def _open_url(self, url: str) -> None:
        if url.startswith(("http://", "https://")):
            QDesktopServices.openUrl(QUrl(url))


def _truncate(text: Any, limit: int) -> str:
    raw = " ".join(str(text or "").split())
    if len(raw) <= limit:
        return raw
    return raw[: max(1, limit - 1)].rstrip(" ，,。.;；:：") + "…"


def _summary_service(container: Any) -> Any:
    service = getattr(container, "community", None)
    ai = getattr(service, "ai", None) if service is not None else None
    if ai is not None:
        return ai
    try:
        from ...lifecycle.services.community_ai import CommunityAIService

        ai = CommunityAIService(container)
        if service is not None:
            service.ai = ai
        return ai
    except Exception:  # noqa: BLE001
        return None


class CommunityAISummaryDialog(QDialog):
    """独立弹窗展示 AI 讲讲：流式输出、停止、重新生成、复制、收起；不挤占新闻列表。"""

    def __init__(
        self,
        parent: QWidget | None,
        container: Any,
        item: dict[str, Any],
        *,
        simple: bool = False,
        on_open_settings: Callable[[], None] | None = None,
    ):
        super().__init__(parent)
        self.container = container
        self.item = dict(item)
        self.simple = simple
        self._on_open_settings = on_open_settings
        self._queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._text = ""
        self._state = "idle"
        self._confirmed_external = False
        self.setWindowTitle("AI 讲讲" if simple else "AI 总结")
        self.resize(640, 520)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(12)
        outer.addWidget(label("AI 讲讲" if simple else "AI 总结", "h2"))
        outer.addWidget(label(_truncate(item.get("title") or "这条新闻", 90), "muted", wrap=True))
        self._status = label("正在准备…", "small", wrap=True)
        outer.addWidget(self._status)
        self._text_view = QPlainTextEdit()
        self._text_view.setReadOnly(True)
        self._text_view.setPlaceholderText("AI 会用三点简单讲讲这条新闻…")
        self._text_view.setMinimumHeight(220)
        outer.addWidget(self._text_view, 1)
        self._hint = label("", "muted", wrap=True)
        self._hint.setVisible(False)
        outer.addWidget(self._hint)
        row = QHBoxLayout()
        row.setSpacing(8)
        self._stop_btn = make_button("停止", "secondary", size="sm")
        self._stop_btn.clicked.connect(self._stop)
        self._stop_btn.setEnabled(False)
        row.addWidget(self._stop_btn)
        self._regen_btn = make_button("重新生成", "secondary", size="sm", icon_name="refresh")
        self._regen_btn.clicked.connect(lambda: self._start(force=True))
        row.addWidget(self._regen_btn)
        self._copy_btn = make_button("复制", "secondary", size="sm", icon_name="copy")
        self._copy_btn.clicked.connect(self._copy)
        row.addWidget(self._copy_btn)
        row.addStretch(1)
        self._settings_btn = make_button("去设置", "secondary", size="sm")
        self._settings_btn.setVisible(False)
        self._settings_btn.clicked.connect(self._open_settings)
        row.addWidget(self._settings_btn)
        close_btn = make_button("收起", "ghost", size="sm")
        close_btn.clicked.connect(self.reject)
        row.addWidget(close_btn)
        outer.addLayout(row)
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._poll)
        QTimer.singleShot(0, self._start)

    def _open_settings(self) -> None:
        self.reject()
        if self._on_open_settings is not None:
            self._on_open_settings()

    def _copy(self) -> None:
        text = self._text_view.toPlainText().strip()
        if not text:
            return
        copy_to_clipboard(text)
        _notify(self, "已复制讲解", "success", 1600)

    def _stop(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self._cancel.set()
            self._status.setText("正在停止…")
            self._stop_btn.setEnabled(False)

    def _start(self, *, force: bool = False) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        service = _summary_service(self.container)
        if service is None:
            self._show_error("当前版本暂时用不了 AI 讲讲，仍然可以先打开原文看看。")
            return
        try:
            backend = service.resolve_backend()
        except Exception as exc:  # noqa: BLE001
            self._show_error(f"检查 AI 模型时出了点问题：{exc}")
            return
        if backend is None:
            if self.simple:
                self._show_error(
                    "还没配置能讲新闻的 AI 模型。你可以先点标题看原文；想用「AI 讲讲」，"
                    "请切到「专业」模式，在社区动态里点「AI 总结设置」选一个模型。"
                )
            else:
                self._show_error(
                    "还没配置能讲新闻的 AI 模型。你可以先打开原文看，不影响浏览；想用 AI 总结请先点「去设置」。"
                )
            return
        if backend.get("provider") == "external" and not self._confirmed_external:
            note = "会把你正在看的这条新闻的标题、摘要和链接发送到你配置的外部 AI 服务；不会发送本机文件或隐私信息。"
            answer = QMessageBox.question(
                self,
                "发送给外部 AI 服务？",
                note + "\n\n确定继续吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self._status.setText("已取消，没有发送任何内容。")
                return
            self._confirmed_external = True
        self._cancel.clear()
        self._text = ""
        self._text_view.setPlainText("")
        self._state = "running"
        self._status.setText(f"正在用 {backend.get('label') or backend.get('model')} 想一想…")
        self._hint.setVisible(False)
        self._settings_btn.setVisible(False)
        self._stop_btn.setEnabled(True)
        self._regen_btn.setEnabled(False)

        def _run() -> None:
            try:
                result = service.summarize(
                    self.item,
                    on_chunk=lambda chunk: self._queue.put(("chunk", chunk)),
                    cancel_event=self._cancel,
                    force=force,
                )
                self._queue.put(("done", result))
            except Exception as exc:  # noqa: BLE001
                message = str(exc)
                self._queue.put(("cancelled" if "停止" in message or "取消" in message else "error", message))

        self._thread = threading.Thread(target=_run, daemon=True)
        self._thread.start()
        self._timer.start()

    def _poll(self) -> None:
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                if kind == "chunk":
                    if self._state == "running":
                        self._text += str(payload)
                        self._text_view.setPlainText(self._text)
                        bar = self._text_view.verticalScrollBar()
                        bar.setValue(bar.maximum())
                elif kind == "done":
                    self._finish(str(payload.get("text") or self._text), payload)
                elif kind == "cancelled":
                    self._state = "cancelled"
                    self._timer.stop()
                    self._stop_btn.setEnabled(False)
                    self._regen_btn.setEnabled(True)
                    self._status.setText("已停止。可以点「重新生成」或先看原文。")
                elif kind == "error":
                    self._show_error(str(payload))
        except queue.Empty:
            pass

    def _finish(self, text: str, result: dict[str, Any]) -> None:
        self._state = "done"
        self._timer.stop()
        self._text = text
        self._text_view.setPlainText(text)
        self._stop_btn.setEnabled(False)
        self._regen_btn.setEnabled(True)
        cached = "（来自上次讲解）" if result.get("cached") else ""
        self._status.setText(f"由 {result.get('label') or result.get('model') or 'AI'} 讲解 {cached}".strip())
        self._hint.setVisible(False)
        self._settings_btn.setVisible(False)

    def _show_error(self, message: str) -> None:
        self._state = "error"
        self._timer.stop()
        self._stop_btn.setEnabled(False)
        self._regen_btn.setEnabled(True)
        self._status.setText(message)
        if self._on_open_settings is not None:
            self._settings_btn.setVisible(True)
        self._hint.setVisible(True)
        self._hint.setText("不用等 AI：点「收起」后直接点新闻标题，就能打开原文。")

    def reject(self) -> None:
        self._cancel.set()
        self._timer.stop()
        super().reject()


class CommunityAISettingsDialog(QDialog):
    """专业模式：配置 AI 讲讲来源、模型、超时与清理缓存；API Key 只显示掩码。"""

    def __init__(self, parent: QWidget | None, container: Any):
        super().__init__(parent)
        self.container = container
        self._service = _summary_service(container)
        self.setWindowTitle("AI 讲讲设置")
        self.resize(640, 620)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(12)
        outer.addWidget(label("AI 讲讲设置", "h2"))
        outer.addWidget(
            label(
                "默认优先用本机模型；外部 API 默认关闭，只有你点击「AI 总结」并确认后才会发送新闻标题、摘要和链接。",
                "muted",
                wrap=True,
            )
        )
        self._detected = label("", "small", wrap=True)
        outer.addWidget(self._detected)
        form = Card(flat=True, margins=(14, 12, 14, 12), spacing=8)
        mode_row = QHBoxLayout()
        mode_row.addWidget(label("优先来源", "small"))
        self._mode = QComboBox()
        for value, text in (
            ("auto", "自动（优先本地）"),
            ("local", "仅本地模型"),
            ("external", "仅外部 API"),
            ("off", "关闭 AI 讲讲"),
        ):
            self._mode.addItem(text, value)
        mode_row.addWidget(self._mode, 1)
        form.box.addLayout(mode_row)
        self._local_base = QLineEdit()
        self._local_base.setPlaceholderText("可选：本机 OpenAI 兼容地址，如 http://127.0.0.1:11434/v1")
        self._local_model = QLineEdit()
        self._local_model.setPlaceholderText("可选：本地模型名（留空自动发现）")
        form.box.addWidget(label("本地模型（可留空，自动发现 Ollama / LM Studio / llama.cpp）", "small"))
        form.box.addWidget(self._local_base)
        form.box.addWidget(self._local_model)
        self._ext_enabled = QCheckBox("启用外部模型 API（默认关闭）")
        form.box.addWidget(self._ext_enabled)
        self._ext_base = QLineEdit()
        self._ext_base.setPlaceholderText("外部服务地址，如 https://api.example.com/v1")
        self._ext_model = QLineEdit()
        self._ext_model.setPlaceholderText("模型名，如 gpt-4o-mini / deepseek-chat")
        self._ext_key = QLineEdit()
        self._ext_key.setEchoMode(QLineEdit.EchoMode.Password)
        form.box.addWidget(label("外部服务地址（OpenAI 兼容）", "small"))
        form.box.addWidget(self._ext_base)
        form.box.addWidget(label("外部模型名", "small"))
        form.box.addWidget(self._ext_model)
        form.box.addWidget(label("API Key（掩码保存，不会出现在日志或导出里）", "small"))
        form.box.addWidget(self._ext_key)
        timeout_row = QHBoxLayout()
        timeout_row.addWidget(label("超时（秒）", "small"))
        self._timeout = QSpinBox()
        self._timeout.setRange(5, 120)
        self._timeout.setValue(30)
        timeout_row.addWidget(self._timeout)
        timeout_row.addStretch(1)
        form.box.addLayout(timeout_row)
        outer.addWidget(form)
        self._cache_label = label("", "small")
        outer.addWidget(self._cache_label)
        self._message = label("", "small", wrap=True)
        outer.addWidget(self._message)
        foot = QHBoxLayout()
        foot.setSpacing(8)
        save_btn = make_button("保存", "primary", size="sm", icon_name="check")
        save_btn.clicked.connect(self._save)
        foot.addWidget(save_btn)
        clear_btn = make_button("清空讲解记录", "secondary", size="sm")
        clear_btn.clicked.connect(self._clear_cache)
        foot.addWidget(clear_btn)
        clear_key_btn = make_button("清除已保存 Key", "secondary", size="sm")
        clear_key_btn.clicked.connect(self._clear_key)
        foot.addWidget(clear_key_btn)
        foot.addStretch(1)
        close_btn = make_button("关闭", "ghost", size="sm")
        close_btn.clicked.connect(self.accept)
        foot.addWidget(close_btn)
        outer.addLayout(foot)
        self._load()

    def _load(self) -> None:
        if self._service is None:
            return
        cfg = self._service.config()
        idx = self._mode.findData(cfg.get("mode") or "auto")
        self._mode.setCurrentIndex(max(0, idx))
        self._local_base.setText(str(cfg.get("local_base_url") or ""))
        self._local_model.setText(str(cfg.get("local_model") or ""))
        self._ext_enabled.setChecked(bool(cfg.get("external_enabled")))
        self._ext_base.setText(str(cfg.get("external_base_url") or ""))
        self._ext_model.setText(str(cfg.get("external_model") or ""))
        masked = self._service.public_config(cfg).get("external_api_key_masked") or ""
        self._ext_key.clear()
        self._ext_key.setPlaceholderText(f"已保存：{masked}（留空保持不变）" if masked else "未设置")
        self._timeout.setValue(int(cfg.get("timeout_seconds") or 30))
        backend = self._service.resolve_backend()
        if backend:
            self._detected.setText(f"当前可用：{backend.get('label') or backend.get('model')}")
        else:
            self._detected.setText("当前还没有可用模型：可以配置本地模型或启用外部 API。")
        self._cache_label.setText(f"已保存 {self._service.cache_size()} 条讲解")

    def _save(self) -> None:
        if self._service is None:
            return
        patch: dict[str, Any] = {
            "mode": self._mode.currentData(),
            "local_base_url": self._local_base.text().strip(),
            "local_model": self._local_model.text().strip(),
            "external_enabled": self._ext_enabled.isChecked(),
            "external_base_url": self._ext_base.text().strip(),
            "external_model": self._ext_model.text().strip(),
            "timeout_seconds": int(self._timeout.value()),
        }
        if self._ext_key.text().strip():
            patch["external_api_key"] = self._ext_key.text().strip()
        try:
            self._service.save_config(patch)
        except Exception as exc:  # noqa: BLE001
            self._message.setText(str(exc))
            return
        self._message.setText("已保存。")
        self._ext_key.clear()
        self._load()

    def _clear_cache(self) -> None:
        if self._service is not None:
            self._service.clear_cache()
        self._cache_label.setText("已保存 0 条讲解")
        self._message.setText("已清空讲解记录。")

    def _clear_key(self) -> None:
        if self._service is None:
            return
        try:
            self._service.save_config({"clear_api_key": True})
        except Exception as exc:  # noqa: BLE001
            self._message.setText(str(exc))
            return
        self._ext_key.clear()
        self._message.setText("已清除已保存的 API Key。")
        self._load()


# --------------------------------------------------------------------------- manager dialog
def _export_opml(export_data: dict[str, Any]) -> str:
    rows = []
    for source in export_data.get("custom_sources") or []:
        if not isinstance(source, dict):
            continue
        title = html_lib.escape(str(source.get("name") or ""), quote=True)
        url = html_lib.escape(str(source.get("url") or ""), quote=True)
        rows.append(f'    <outline type="rss" text="{title}" title="{title}" xmlUrl="{url}" />')
    body = "\n".join(rows)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<opml version="2.0">\n'
        "  <head><title>Local AI Hub 社区新闻来源</title></head>\n"
        "  <body>\n"
        f"{body}\n"
        "  </body>\n"
        "</opml>\n"
    )


class SourceManagerDialog(QDialog):
    """管理预设 / 自定义 RSS 来源（启停、删除、恢复默认、导入导出）。"""

    def __init__(self, parent: QWidget | None, container: Any, on_changed: Any = None, simple: bool = False):
        super().__init__(parent)
        self.container = container
        self._on_changed = on_changed
        self._simple = simple
        self._status_by_id: dict[str, dict[str, Any]] = {}
        self.setWindowTitle("选择新闻来源" if simple else "管理新闻来源")
        self.resize(720, 660)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(12)
        outer.addWidget(label("选择新闻来源" if simple else "管理新闻来源", "h2"))
        if simple:
            outer.addWidget(
                label(
                    "勾选你想看的新闻来源，开关可以随时打开或关掉。这里的内容都来自公开页面，"
                    "不会登录或发帖，也不会收集你的个人隐私。",
                    "muted",
                    wrap=True,
                )
            )
        else:
            outer.addWidget(
                label(
                    "这些新闻来自公开页面或订阅地址；不登录、不发帖、不收集个人隐私。"
                    "Reddit 与 Civitai 有时连不上，可按需开启，并在「设置 → 社区动态」里配置代理。",
                    "muted",
                    wrap=True,
                )
            )
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._list_widget = QWidget()
        self._list_layout = QVBoxLayout(self._list_widget)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(8)
        scroll.setWidget(self._list_widget)
        outer.addWidget(scroll, 1)

        add_card = Card(flat=True, margins=(12, 10, 12, 10), spacing=6)
        add_card.box.addWidget(label("添加自己的新闻来源" if simple else "添加新闻来源（RSS / Atom）", "h3"))
        add_row = QHBoxLayout()
        add_row.setSpacing(6)
        self._name_edit = QLineEdit()
        self._name_edit.setPlaceholderText("名称（可选）")
        self._name_edit.setMaximumWidth(170)
        add_row.addWidget(self._name_edit)
        self._url_edit = QLineEdit()
        self._url_edit.setPlaceholderText("https://example.com/feed.xml")
        add_row.addWidget(self._url_edit, 1)
        add_btn = make_button("添加", "primary", size="sm", icon_name="check")
        add_btn.clicked.connect(self._add_custom)
        add_row.addWidget(add_btn)
        add_card.box.addLayout(add_row)
        outer.addWidget(add_card)

        self._message_label = label("", "small", wrap=True)
        outer.addWidget(self._message_label)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        restore_btn = make_button("恢复默认来源", "secondary", size="sm")
        restore_btn.clicked.connect(self._restore_defaults)
        foot.addWidget(restore_btn)
        if not simple:
            import_btn = make_button("导入…", "secondary", size="sm", icon_name="copy")
            import_btn.clicked.connect(self._import_sources)
            foot.addWidget(import_btn)
            export_btn = make_button("导出…", "secondary", size="sm", icon_name="export")
            export_btn.clicked.connect(self._export_sources)
            foot.addWidget(export_btn)
        foot.addStretch(1)
        close_btn = make_button("关闭", "ghost", size="sm")
        close_btn.clicked.connect(self.accept)
        foot.addWidget(close_btn)
        outer.addLayout(foot)
        self._reload()

    def _set_message(self, text: str, tone: str = "small") -> None:
        self._message_label.setText(text)
        self._message_label.setProperty("role", tone)
        self._message_label.style().unpolish(self._message_label)
        self._message_label.style().polish(self._message_label)

    def _reload(self) -> None:
        service = getattr(self.container, "community", None)
        clear_layout(self._list_layout)
        if service is None:
            self._list_layout.addWidget(label("当前环境不支持社区来源管理。", "muted"))
            return
        try:
            self._status_by_id = {
                str(s.get("id")): s for s in service.get_feed(source="all", limit=1).get("sources") or []
            }
            sources = service.list_sources()
        except Exception as exc:  # noqa: BLE001
            self._list_layout.addWidget(label(f"读取来源失败：{exc}", "error", wrap=True))
            return
        if not sources:
            self._list_layout.addWidget(label("当前没有来源；点「恢复默认源」可恢复内置预设。", "muted", wrap=True))
        for source in sources:
            self._list_layout.addWidget(self._source_row(source))
        self._list_layout.addStretch(1)

    def _source_row(self, source: dict[str, Any]) -> Card:
        card = Card(flat=True, margins=(12, 9, 12, 9), spacing=3)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label(str(source.get("name") or "未命名来源"), "h3", wrap=True), 1)
        if self._simple:
            top.addWidget(
                badge("默认" if source.get("builtin") else "自己添加", "blue" if source.get("builtin") else "green")
            )
        else:
            top.addWidget(
                badge("内置预设" if source.get("builtin") else "自定义", "blue" if source.get("builtin") else "green")
            )
            top.addWidget(badge(str(source.get("kind") or "rss").upper(), source_tone(source.get("kind"))))
        switch = ToggleSwitch(checked=bool(source.get("enabled")))
        switch.toggled.connect(lambda checked, sid=source["id"]: self._toggle(sid, checked))
        switch.setToolTip("启用 / 停用该来源")
        top.addWidget(switch)
        remove_label = "移除" if source.get("builtin") else "删除"
        source_id = str(source["id"])
        source_name = str(source.get("name") or "")
        remove_btn = make_button(remove_label, "ghost", size="sm")
        remove_btn.clicked.connect(lambda _=False, sid=source_id, n=source_name: self._remove(sid, n))
        top.addWidget(remove_btn)
        card.box.addLayout(top)
        desc = str(source.get("description") or "")
        if desc:
            card.box.addWidget(label(desc, "small", wrap=True))
        note = str(source.get("note") or "")
        if note:
            card.box.addWidget(label(note, "warn", wrap=True))
        status = self._status_by_id.get(str(source.get("id"))) or {}
        if source.get("enabled"):
            if status.get("error"):
                card.box.addWidget(label(f"最近拉取：{status.get('error')}", "warn", wrap=True))
            elif status.get("item_count"):
                card.box.addWidget(
                    label(
                        f"上次拉取 {status.get('item_count')} 条 · {community_time_text(status.get('fetched_at'))}",
                        "small",
                        wrap=True,
                    )
                )
            else:
                card.box.addWidget(label("尚未拉取；刷新后显示结果。", "small"))
        elif source.get("builtin") and not source.get("default_enabled"):
            card.box.addWidget(label("默认关闭的可选预设", "small"))
        return card

    def _notify_parent(self) -> None:
        if callable(self._on_changed):
            with contextlib.suppress(Exception):
                self._on_changed()

    def _toggle(self, source_id: str, checked: bool) -> None:
        service = getattr(self.container, "community", None)
        if service is None:
            return
        try:
            service.toggle_source(source_id, bool(checked))
        except Exception as exc:  # noqa: BLE001
            self._set_message(f"切换失败：{exc}", "error")
            return
        self._set_message("已更新来源启用状态。" if checked else "已停用该来源。")
        self._reload()
        self._notify_parent()

    def _remove(self, source_id: str, name: str) -> None:
        service = getattr(self.container, "community", None)
        if service is None:
            return
        try:
            service.remove_source(source_id)
        except Exception as exc:  # noqa: BLE001
            self._set_message(f"删除失败：{exc}", "error")
            return
        self._set_message(f"已移除来源：{name}。内置来源可随时点「恢复默认源」找回。")
        self._reload()
        self._notify_parent()

    def _add_custom(self) -> None:
        service = getattr(self.container, "community", None)
        if service is None:
            return
        url = self._url_edit.text().strip()
        if not url:
            self._set_message(
                "请填写对方的新闻来源链接（以 https:// 开头）。"
                if self._simple
                else "请填写 RSS / Atom 链接（以 https:// 开头）。",
                "error",
            )
            return
        try:
            source = service.add_custom_source(self._name_edit.text().strip(), url, enabled=True)
        except Exception as exc:  # noqa: BLE001
            self._set_message(f"添加失败：{exc}", "error")
            return
        self._name_edit.clear()
        self._url_edit.clear()
        self._set_message(f"已添加自定义来源：{source.get('name') or url}")
        self._reload()
        self._notify_parent()

    def _restore_defaults(self) -> None:
        service = getattr(self.container, "community", None)
        if service is None:
            return
        try:
            service.restore_defaults()
        except Exception as exc:  # noqa: BLE001
            self._set_message(f"恢复默认失败：{exc}", "error")
            return
        self._set_message("已恢复默认来源（自定义来源保留）。")
        self._reload()
        self._notify_parent()

    def _export_sources(self) -> None:
        service = getattr(self.container, "community", None)
        if service is None:
            return
        path, selected = QFileDialog.getSaveFileName(
            self, "导出社区新闻来源", "community-sources.json", "JSON (*.json);;OPML (*.opml)"
        )
        if not path:
            return
        try:
            data = service.export_sources()
            if path.lower().endswith(".opml") or "OPML" in str(selected):
                text = _export_opml(data)
            else:
                import json

                text = json.dumps(data, ensure_ascii=False, indent=2)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
        except OSError as exc:
            self._set_message(f"导出失败：{exc}", "error")
            return
        except Exception as exc:  # noqa: BLE001
            self._set_message(f"导出失败：{exc}", "error")
            return
        self._set_message(f"已导出 {len(data.get('custom_sources') or [])} 个自定义来源到：{path}")

    def _import_sources(self) -> None:
        service = getattr(self.container, "community", None)
        if service is None:
            return
        path, _selected = QFileDialog.getOpenFileName(
            self, "导入社区新闻来源", "", "新闻来源 (*.json *.opml *.xml *.txt);;所有文件 (*)"
        )
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            result = service.import_sources(text)
        except OSError as exc:
            self._set_message(f"导入失败：{exc}", "error")
            return
        except Exception as exc:  # noqa: BLE001
            self._set_message(f"导入失败：{exc}", "error")
            return
        added = result.get("added", 0)
        updated = result.get("updated", 0)
        skipped = result.get("skipped", 0)
        self._set_message(f"导入完成：新增 {added} · 更新 {updated} · 跳过 {skipped}")
        self._reload()
        self._notify_parent()


def open_source_manager(parent: QWidget | None, container: Any, on_changed: Any = None, simple: bool = False) -> None:
    dialog = SourceManagerDialog(parent, container, on_changed=on_changed, simple=simple)
    dialog.exec()


__all__ = [
    "CommunityPage",
    "CommunityThumbnail",
    "SimpleCommunityCard",
    "SourceManagerDialog",
    "community_time_text",
    "open_source_manager",
    "source_initial",
    "source_tone",
]
