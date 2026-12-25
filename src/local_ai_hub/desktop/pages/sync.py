"""Online update page: dual-source model catalog sync + app self-update."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, cast

from PySide6.QtCore import QPoint, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ...app_update import is_offline_update_message
from ...config import APP_NAME, APP_VERSION
from ...online_update import (
    DEFAULT_GITHUB_BRANCH,
    DEFAULT_GITHUB_CATALOG_PATH,
    DEFAULT_GITHUB_REPO,
    DEFAULT_POLL_MINUTES,
    MAX_POLL_MINUTES,
)
from ..base import BasePage
from ..theme import repolish
from ..widgets import (
    Card,
    ProgressBar,
    badge,
    clear_layout,
    fmt_time,
    info_grid,
    label,
    make_button,
)

_SOURCE_LABELS = {"supabase": "Supabase", "github": "GitHub", "builtin": "内置目录", "remote": "远程快照"}


def _fmt_bytes(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return "未知"
    mb = float(value) / 1024 / 1024
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.2f} MB" if mb >= 1 else f"{int(value)} B"


def _source_label(source_type: Any) -> str:
    return _SOURCE_LABELS.get(str(source_type or "").strip().lower(), str(source_type or "—"))


#: Badge (text, tone) for every app-update outcome reported by app_update.check_app_update().
_UPDATE_OUTCOME_BADGES: dict[str, tuple[str, str]] = {
    "update_available": ("可更新", "amber"),
    "up_to_date": ("已是最新", "green"),
    "newer_local": ("已是最新", "green"),
    "offline": ("离线", "gray"),
    "not_configured": ("未配置", "gray"),
    "error": ("检查失败", "red"),
}


def _update_outcome(data: dict[str, Any]) -> str:
    """Classify an update report; derives the outcome for older reports without one."""

    outcome = str(data.get("outcome") or "").strip()
    if outcome:
        return outcome
    if data.get("update_available"):
        return "update_available"
    latest = data.get("latest") if isinstance(data.get("latest"), dict) else None
    if latest is not None:
        return "newer_local" if latest.get("comparison") == "older" else "up_to_date"
    message = str(data.get("message") or "")
    raw_sources = data.get("sources")
    sources = list(raw_sources) if isinstance(raw_sources, list) else []
    source_dicts = [s for s in sources if isinstance(s, dict)]
    if "未配置可用的软件更新来源" in message or (
        source_dicts and all(str(s.get("status") or "") == "not_configured" for s in source_dicts)
    ):
        return "not_configured"
    failed = [s for s in source_dicts if str(s.get("status") or "") == "error"]
    if failed and all(is_offline_update_message(s.get("message")) for s in failed):
        return "offline"
    if failed or data.get("errors") or "检查软件更新失败" in message:
        return "error"
    if data.get("checked"):
        return "up_to_date"
    return ""


class SyncPage(BasePage):
    def __init__(self, service: Any, main_window: Any):
        super().__init__(service, main_window)
        self.status: dict[str, Any] | None = None
        self.update_status: dict[str, Any] | None = None
        self._app_cfg: dict[str, Any] = {}
        self._syncing = False
        self._checking_update = False
        self._downloading_update = False
        self._updating_online = False
        self._testing_source: str | None = None
        self._download_started_at = 0.0
        self._download_last_size = 0
        self._download_last_at = 0.0
        self._download_speed = 0.0
        self._download_expected = 0
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(200)
        self._progress_timer.timeout.connect(self._tick_download_progress)
        self._build_shell()

    # ------------------------------------------------------------------ shell
    def _build_shell(self) -> None:
        self.body.setSpacing(16)

        self.status_card = Card(margins=(16, 16, 16, 16), spacing=8)
        self.status_wrap = QWidget()
        self.status_layout = QVBoxLayout(self.status_wrap)
        self.status_layout.setContentsMargins(0, 0, 0, 0)
        self.status_layout.setSpacing(8)
        self.status_card.box.addWidget(self.status_wrap)
        self.body.addWidget(self.status_card)

        self._build_config_card()
        self._build_online_card()
        self._build_action_card()
        self._build_app_update_card()
        self.body.addStretch(1)

    def _build_config_card(self) -> None:
        card = Card(margins=(16, 16, 16, 16), spacing=8)
        card.box.addWidget(label("Supabase 目录源配置", "h2"))
        card.box.addWidget(
            label(
                "从 Supabase 的 model_catalog 获取模型目录快照，"
                "仅在远端版本更高（或同版本内容变化）时覆盖内置目录。"
                "环境变量 SUPABASE_URL / SUPABASE_ANON_KEY 优先于本表单；publishable / anon key 仅保存在本机数据目录。",
                "small",
                wrap=True,
            )
        )
        url_row = QHBoxLayout()
        url_row.addWidget(label("Supabase URL", "muted"))
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://<project-ref>.supabase.co")
        url_row.addWidget(self.url_edit, 1)
        card.box.addLayout(url_row)

        key_row = QHBoxLayout()
        key_row.addWidget(label("Anon / Publishable Key", "muted"))
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("留空保持现有密钥不变")
        key_row.addWidget(self.key_edit, 1)
        self.key_state = label("未设置", "small")
        key_row.addWidget(self.key_state)
        card.box.addLayout(key_row)

        option_row = QHBoxLayout()
        self.auto_check = QCheckBox("应用启动时自动同步目录")
        option_row.addWidget(self.auto_check)
        option_row.addStretch(1)
        card.box.addLayout(option_row)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.save_btn = make_button("保存配置", "primary", size="sm", icon_name="check")
        self.save_btn.clicked.connect(self.save_config)
        actions.addWidget(self.save_btn)
        self.clear_btn = make_button("清除 Supabase 配置", "danger", size="sm")
        self.clear_btn.clicked.connect(self.clear_config)
        actions.addWidget(self.clear_btn)
        actions.addStretch(1)
        card.box.addLayout(actions)
        self.body.addWidget(card)

    def _build_online_card(self) -> None:
        card = Card(margins=(16, 16, 16, 16), spacing=8)
        card.box.addWidget(label("在线更新来源与定时同步（优先源 + 回退源）", "h2"))
        card.box.addWidget(
            label(
                "模型目录支持两个在线来源：Supabase 数据库与 GitHub"
                "（仓库/分支/路径、raw catalog.json 直链，或 latest Release 中的资产）。"
                "主源不可用（错误/未配置/内容无效/版本过旧）时自动回退到另一已配置源；全部不可用时仍使用内置目录。",
                "small",
                wrap=True,
            )
        )

        source_row = QHBoxLayout()
        source_row.setSpacing(12)
        source_row.addWidget(label("优先源", "muted"))
        self.source_priority_combo = QComboBox()
        self.source_priority_combo.addItem("Supabase（数据库）", "supabase")
        self.source_priority_combo.addItem("GitHub（raw / Release 资产）", "github")
        source_row.addWidget(self.source_priority_combo)
        self.fallback_check = QCheckBox("主源不可用时回退到另一已配置源")
        self.fallback_check.setChecked(True)
        source_row.addWidget(self.fallback_check)
        source_row.addStretch(1)
        card.box.addLayout(source_row)

        poll_row = QHBoxLayout()
        poll_row.setSpacing(12)
        poll_row.addWidget(label("后台定时轮询", "muted"))
        self.poll_spin = QSpinBox()
        self.poll_spin.setRange(0, MAX_POLL_MINUTES)
        self.poll_spin.setValue(DEFAULT_POLL_MINUTES)
        self.poll_spin.setSuffix(" 分钟")
        self.poll_spin.setSpecialValueText("关闭")
        poll_row.addWidget(self.poll_spin)
        poll_row.addWidget(
            label("0 = 关闭轮询；开启「应用启动时自动同步目录」后生效，后台线程拉取，不阻塞界面。", "small")
        )
        poll_row.addStretch(1)
        card.box.addLayout(poll_row)

        gh_head = QHBoxLayout()
        self.github_enabled_check = QCheckBox("启用 GitHub 目录源")
        gh_head.addWidget(self.github_enabled_check)
        gh_head.addStretch(1)
        card.box.addLayout(gh_head)

        repo_row = QHBoxLayout()
        repo_row.addWidget(label("仓库 / 分支 / 路径", "muted"))
        self.github_repo_edit = QLineEdit(DEFAULT_GITHUB_REPO)
        self.github_repo_edit.setPlaceholderText("owner/repo，例如 i-am-cie/local-ai-hub-next")
        repo_row.addWidget(self.github_repo_edit, 2)
        self.github_branch_edit = QLineEdit(DEFAULT_GITHUB_BRANCH)
        self.github_branch_edit.setPlaceholderText("main")
        self.github_branch_edit.setMaximumWidth(130)
        repo_row.addWidget(self.github_branch_edit, 1)
        self.github_path_edit = QLineEdit(DEFAULT_GITHUB_CATALOG_PATH)
        self.github_path_edit.setPlaceholderText("src/local_ai_hub/data/model_catalog.json")
        repo_row.addWidget(self.github_path_edit, 3)
        card.box.addLayout(repo_row)

        raw_row = QHBoxLayout()
        raw_row.addWidget(label("raw 直链（可选）", "muted"))
        self.github_raw_edit = QLineEdit()
        self.github_raw_edit.setPlaceholderText(
            "https://raw.githubusercontent.com/<owner>/<repo>/<branch>/<path>/catalog.json（优先于仓库/分支/路径）"
        )
        raw_row.addWidget(self.github_raw_edit, 3)
        card.box.addLayout(raw_row)

        asset_row = QHBoxLayout()
        asset_row.addWidget(label("Release 资产名（可选）", "muted"))
        self.github_asset_edit = QLineEdit()
        self.github_asset_edit.setPlaceholderText(
            "例如 catalog.json：从 GitHub latest Release 资产读取（未填 raw 直链时生效）"
        )
        asset_row.addWidget(self.github_asset_edit, 3)
        card.box.addLayout(asset_row)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.save_online_btn = make_button("保存在线更新配置", "primary", size="sm", icon_name="check")
        self.save_online_btn.clicked.connect(self.save_online_config)
        actions.addWidget(self.save_online_btn)
        self.test_supabase_btn = make_button("测试 Supabase 连接", "secondary", size="sm", icon_name="cloud")
        self.test_supabase_btn.clicked.connect(lambda: self.test_source("supabase"))
        actions.addWidget(self.test_supabase_btn)
        self.test_github_btn = make_button("测试 GitHub 连接", "secondary", size="sm", icon_name="cloud")
        self.test_github_btn.clicked.connect(lambda: self.test_source("github"))
        actions.addWidget(self.test_github_btn)
        actions.addStretch(1)
        card.box.addLayout(actions)
        self.body.addWidget(card)

    def _build_action_card(self) -> None:
        card = Card(margins=(16, 16, 16, 16), spacing=8)
        top = QHBoxLayout()
        top.setSpacing(8)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(label("目录同步与恢复", "h2"))
        col.addWidget(
            label("立即拉取目录更新（手动刷新总是立即请求远端），失败不会影响本机已有的内置目录。", "small", wrap=True)
        )
        top.addLayout(col, 1)
        self.sync_btn = make_button("立即同步目录", "primary", icon_name="sync")
        self.sync_btn.clicked.connect(lambda: self.sync_now())
        top.addWidget(self.sync_btn)
        self.reset_btn = make_button("恢复内置目录", "secondary", icon_name="refresh")
        self.reset_btn.clicked.connect(self.reset_remote_catalog)
        top.addWidget(self.reset_btn)
        card.box.addLayout(top)

        source_row = QHBoxLayout()
        source_row.addWidget(label("本次同步来源", "muted"))
        self.sync_source_combo = QComboBox()
        self.sync_source_combo.addItem("自动（优先源 + 回退）", "auto")
        self.sync_source_combo.addItem("仅 Supabase", "supabase")
        self.sync_source_combo.addItem("仅 GitHub", "github")
        source_row.addWidget(self.sync_source_combo)
        source_row.addStretch(1)
        card.box.addLayout(source_row)

        force_row = QHBoxLayout()
        self.force_check = QCheckBox("强制应用远端版本（忽略版本号比较，仅用于修复本地目录异常）")
        force_row.addWidget(self.force_check)
        force_row.addStretch(1)
        card.box.addLayout(force_row)

        card.box.addWidget(label("最近一次操作结果", "muted"))
        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setMinimumHeight(150)
        self.log_edit.setPlaceholderText("保存配置并点击「立即同步目录」后，这里会显示同步结果。")
        card.box.addWidget(self.log_edit)
        self.body.addWidget(card)

    def _build_app_update_card(self) -> None:
        card = Card(margins=(16, 16, 16, 16), spacing=8)
        self.app_update_card = card
        card.box.addWidget(label(f"软件本体更新（{APP_NAME}）", "h2"))
        card.box.addWidget(
            label(
                "同时检查 Supabase app_release 与 GitHub Releases，取最新可用版本（本地版本高于远端不算可更新）。"
                "下载到 <数据目录>/updates：仅允许 https，提供 SHA-256 时强制校验；不会静默覆盖正在运行的 EXE。",
                "small",
                wrap=True,
            )
        )
        head = QHBoxLayout()
        head.setSpacing(8)
        self.update_headline = label("尚未检查软件更新", "h3", wrap=True)
        head.addWidget(self.update_headline, 1)
        self.update_badge = badge("未检查", "gray")
        head.addWidget(self.update_badge)
        card.box.addLayout(head)

        pref_row = QHBoxLayout()
        pref_row.setSpacing(12)
        self.app_auto_check = QCheckBox("启动时自动检查更新")
        self.app_auto_check.toggled.connect(self._save_app_update_preferences)
        pref_row.addWidget(self.app_auto_check)
        pref_row.addWidget(label("更新通道", "muted"))
        self.app_channel_combo = QComboBox()
        self.app_channel_combo.addItem("稳定通道", "latest")
        self.app_channel_combo.addItem("预览通道", "beta")
        self.app_channel_combo.currentIndexChanged.connect(self._save_app_update_preferences)
        pref_row.addWidget(self.app_channel_combo)
        self.app_channel_note = label("预览通道可能包含尚未稳定的更新，请谨慎选择。", "small", wrap=True)
        pref_row.addWidget(self.app_channel_note, 1)
        card.box.addLayout(pref_row)

        skip_row = QHBoxLayout()
        skip_row.setSpacing(8)
        self.app_skip_btn = make_button("跳过此版本", "ghost", size="sm")
        self.app_skip_btn.clicked.connect(self._toggle_skip_version)
        skip_row.addWidget(self.app_skip_btn)
        self.app_skip_note = label("", "small", wrap=True)
        skip_row.addWidget(self.app_skip_note, 1)
        card.box.addLayout(skip_row)

        self.update_status_wrap = QWidget()
        self.update_status_layout = QVBoxLayout(self.update_status_wrap)
        self.update_status_layout.setContentsMargins(0, 0, 0, 0)
        self.update_status_layout.setSpacing(6)
        card.box.addWidget(self.update_status_wrap)

        self.update_notes_edit = QTextBrowser()
        self.update_notes_edit.setReadOnly(True)
        self.update_notes_edit.setOpenExternalLinks(False)
        self.update_notes_edit.setMinimumHeight(86)
        self.update_notes_edit.anchorClicked.connect(self._open_notes_link)
        card.box.addWidget(self.update_notes_edit)

        self.update_progress_wrap = QWidget()
        progress_layout = QVBoxLayout(self.update_progress_wrap)
        progress_layout.setContentsMargins(0, 0, 0, 0)
        progress_layout.setSpacing(4)
        self.update_progress_label = label("", "small")
        progress_layout.addWidget(self.update_progress_label)
        self.update_progress_bar = ProgressBar(0, "lime")
        self.update_progress_bar.setRange(0, 100)
        self.update_progress_bar.setValue(0)
        self.update_progress_bar.setTextVisible(False)
        self.update_progress_bar.setFixedHeight(8)
        progress_layout.addWidget(self.update_progress_bar)
        self.update_progress_wrap.hide()
        card.box.addWidget(self.update_progress_wrap)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.check_update_btn = make_button("检查软件更新", "primary", size="sm", icon_name="refresh")
        self.check_update_btn.clicked.connect(self.check_app_update)
        actions.addWidget(self.check_update_btn)
        self.download_update_btn = make_button("下载更新", "secondary", size="sm", icon_name="cloud")
        self.download_update_btn.clicked.connect(self.download_app_update)
        actions.addWidget(self.download_update_btn)
        self.install_update_btn = make_button("安装并重启", "secondary", size="sm", icon_name="refresh")
        self.install_update_btn.clicked.connect(self.install_update)
        actions.addWidget(self.install_update_btn)
        self.open_release_btn = make_button("打开 Release 页面", "ghost", size="sm", icon_name="external")
        self.open_release_btn.clicked.connect(self.open_release_page)
        actions.addWidget(self.open_release_btn)
        self.open_update_dir_btn = make_button("打开保存位置", "ghost", size="sm")
        self.open_update_dir_btn.clicked.connect(self.open_update_dir)
        actions.addWidget(self.open_update_dir_btn)
        actions.addStretch(1)
        card.box.addLayout(actions)

        self.update_log_edit = QPlainTextEdit()
        self.update_log_edit.setReadOnly(True)
        self.update_log_edit.setMinimumHeight(84)
        self.update_log_edit.setPlaceholderText("下载 / 安装结果与替换指引会显示在这里。")
        card.box.addWidget(self.update_log_edit)
        self.body.addWidget(card)

    # ------------------------------------------------------------------ loading
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        if not self.loaded or self.stale:
            self.load()

    def refresh(self, force: bool = False) -> None:
        self.load(force=True)

    def focus_app_update(self) -> None:
        """Bring the software-update card into view (and refresh stale state)."""

        if not self.loaded or self.stale:
            self.load(force=True)
        # One immediate attempt plus a delayed retry in case the page was just
        # shown and Qt has not finished its layout pass yet.
        QTimer.singleShot(0, self._scroll_to_app_update)
        QTimer.singleShot(120, self._scroll_to_app_update)

    def _scroll_to_app_update(self) -> None:
        card = getattr(self, "app_update_card", None)
        if card is None:
            return
        self.scroll_area.ensureWidgetVisible(card, 0, 18)
        bar = self.scroll_area.verticalScrollBar()
        y = card.mapTo(self.content, QPoint(0, 0)).y()
        if bar.maximum() > 0 and y >= 0:
            bar.setValue(max(0, min(bar.maximum(), y - 12)))

    def load(self, force: bool = False) -> None:
        if self.loaded and not self.stale and not force:
            return
        token = self._next_token()

        def _work() -> dict[str, Any]:
            update: dict[str, Any]
            try:
                update = self.service.app_update_status()
            except Exception as exc:  # noqa: BLE001 - update status must not break catalog status
                update = {"message": f"读取软件更新状态失败：{exc}", "update_available": False, "errors": [str(exc)]}
            return {"status": self.service.sync_status(), "catalog": self.service.catalog_stats(), "update": update}

        def _ok(result: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.status = result["status"]
            self.loaded = True
            self.stale = False
            self.apply_status(result["status"], result["catalog"])
            if isinstance(result.get("update"), dict):
                self.update_status = result["update"]
                self.apply_update_status(result["update"])

        def _err(message: str) -> None:
            if token != self._token:
                return
            if not self.loaded:
                self._render_error(message)
            else:
                self.notify(f"读取同步状态失败：{message}", "error", 3600)

        self.run_async(_work, on_ok=_ok, on_err=_err)

    def _render_error(self, message: str) -> None:
        clear_layout(self.status_layout)
        self.status_layout.addWidget(label("模型目录状态", "h2"))
        self.status_layout.addWidget(label(message, "error", wrap=True, selectable=True))

    def apply_status(self, status: dict[str, Any], catalog: dict[str, Any]) -> None:
        clear_layout(self.status_layout)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(label("模型目录状态", "h2"), 1)
        source = str(status.get("catalog_source") or "builtin")
        source_type = str(status.get("catalog_source_type") or ("supabase" if source == "remote" else "builtin"))
        if source == "remote":
            head.addWidget(badge(f"远程目录 · {_source_label(source_type)}", "cyan"))
        else:
            head.addWidget(badge("内置目录", "gray"))
        if catalog.get("stale"):
            head.addWidget(badge(f"目录已过期（{catalog.get('age_days')} 天未更新）", "amber"))
        elif catalog.get("age_days") is not None:
            head.addWidget(badge(f"目录新鲜 · {catalog.get('age_days')} 天", "green"))
        self.status_layout.addLayout(head)

        last_sync = status.get("last_sync") or {}
        if last_sync:
            sync_type = last_sync.get("source_type") or source_type
            last_sync_text = (
                f"远端 v{last_sync.get('version')} · {fmt_time(last_sync.get('fetched_at'))} · "
                f"{_source_label(sync_type)} · {last_sync.get('source') or '—'}"
            )
        else:
            last_sync_text = "尚未同步过远程目录"
        priority = str(status.get("priority") or (status.get("online") or {}).get("priority") or "supabase")
        fallback = status.get("fallback", (status.get("online") or {}).get("fallback", True))
        poll_minutes = status.get("poll_minutes", (status.get("online") or {}).get("poll_minutes"))
        polling = status.get("polling") or {}
        if isinstance(poll_minutes, int) and not isinstance(poll_minutes, bool) and poll_minutes > 0:
            poll_text = f"每 {poll_minutes} 分钟（{'运行中' if polling.get('running') else '未运行'}）"
        else:
            poll_text = "关闭"
        gh = status.get("github") if isinstance(status.get("github"), dict) else {}
        if gh:
            if gh.get("enabled"):
                gh_target = (
                    str(gh.get("raw_url"))
                    if gh.get("raw_url")
                    else f"{gh.get('repo') or '—'}@{gh.get('branch') or '—'} · {gh.get('path') or '—'}"
                    + (f" · Release 资产 {gh.get('release_asset')}" if gh.get("release_asset") else "")
                )
                gh_text = f"已启用 · {gh_target}"
            else:
                gh_text = "未启用"
        else:
            gh_text = "—"
        changes = last_sync.get("changes") if isinstance(last_sync, dict) else None
        if isinstance(changes, dict):
            parts = [
                f"新增 {changes.get('added_count', 0)}",
                f"下架 {changes.get('removed_count', 0)}",
                f"变更 {changes.get('changed_count', 0)}",
            ]
            samples: list[str] = []
            for key, prefix in (("added", "+"), ("removed", "-"), ("changed", "~")):
                items = changes.get(key) or []
                if items:
                    samples.append(f"{prefix}{', '.join(str(x) for x in items[:3])}")
            changes_text = " · ".join(parts) + (f"（{'；'.join(samples)}）" if samples else "")
        else:
            changes_text = "—"
        config_state = "已配置" if status.get("configured") else "未配置"
        pairs = [
            (
                "本地目录版本",
                f"v{status.get('local_catalog_version', '—')} · {status.get('local_catalog_updated_at') or '—'}",
            ),
            (
                "当前目录来源",
                f"远程快照 · {_source_label(source_type)}" if source == "remote" else "内置目录（离线回退）",
            ),
            ("优先源 / 回退源", f"{_source_label(priority)} · 回退{'开' if fallback else '关'}"),
            ("定时轮询", poll_text),
            ("Supabase 状态", config_state),
            ("GitHub 目录源", gh_text),
            ("同步表 / 记录", f"{status.get('table') or '—'} / {status.get('catalog_id') or '—'}"),
            ("最近同步", last_sync_text),
            ("变更摘要", changes_text),
            ("远程目录文件", "存在" if status.get("cache_present") else "无"),
            ("Supabase URL", str(status.get("url") or "（未设置）")),
            ("Anon Key", str(status.get("anon_key_masked") or "（未设置）")),
            ("模型数量", f"{catalog.get('total', 0)} 个 · {catalog.get('categories', 0)} 个品类"),
            ("目录更新时间", str(catalog.get("updated_at") or "—")),
        ]
        self.status_layout.addWidget(info_grid(pairs, columns=2))
        errors = [
            str(x) for x in (status.get("config_error"), status.get("online_error"), status.get("last_error")) if x
        ]
        for text in errors:
            self.status_layout.addWidget(label(f"! {text}", "error", wrap=True, selectable=True))

        # Populate config controls without overwriting the secret field.
        self.url_edit.setText(str(status.get("url") or ""))
        self.auto_check.setChecked(bool(status.get("auto_sync")))
        masked = str(status.get("anon_key_masked") or "")
        self.key_edit.clear()
        if masked:
            self.key_state.setText(f"已保存：{masked}")
            self.key_state.setProperty("state", "saved")
            self.key_edit.setPlaceholderText("留空保持现有密钥不变")
        else:
            self.key_state.setText("未设置")
            self.key_state.setProperty("state", "none")
            self.key_edit.setPlaceholderText("输入 Supabase publishable / anon key")
        repolish(self.key_state)

        online_raw = status.get("online")
        online: dict[str, Any] = online_raw if isinstance(online_raw, dict) else {}
        app_cfg_raw = online.get("app_update")
        app_cfg: dict[str, Any] = app_cfg_raw if isinstance(app_cfg_raw, dict) else {}
        self._app_cfg = app_cfg
        self._sync_app_controls(app_cfg)
        idx = self.source_priority_combo.findData(priority)
        if idx >= 0:
            self.source_priority_combo.setCurrentIndex(idx)
        self.fallback_check.setChecked(bool(fallback))
        if isinstance(poll_minutes, int) and not isinstance(poll_minutes, bool):
            self.poll_spin.setValue(max(0, min(poll_minutes, self.poll_spin.maximum())))
        elif "poll_minutes" in online and isinstance(online.get("poll_minutes"), int):
            self.poll_spin.setValue(max(0, min(int(online["poll_minutes"]), self.poll_spin.maximum())))
        if gh:
            self.github_enabled_check.setChecked(bool(gh.get("enabled")))
            self.github_repo_edit.setText(str(gh.get("repo") or DEFAULT_GITHUB_REPO))
            self.github_branch_edit.setText(str(gh.get("branch") or DEFAULT_GITHUB_BRANCH))
            self.github_path_edit.setText(str(gh.get("path") or DEFAULT_GITHUB_CATALOG_PATH))
            self.github_raw_edit.setText(str(gh.get("raw_url") or ""))
            self.github_asset_edit.setText(str(gh.get("release_asset") or ""))

    # ------------------------------------------------------------ app update view
    def apply_update_status(self, status: dict[str, Any]) -> None:
        self.update_status = status if isinstance(status, dict) else {}
        data = self.update_status
        clear_layout(self.update_status_layout)
        latest_raw = data.get("latest") if isinstance(data, dict) else None
        latest: dict[str, Any] | None = latest_raw if isinstance(latest_raw, dict) else None
        update_available = bool(data.get("update_available"))
        outcome = _update_outcome(data)
        if update_available and latest:
            self.update_headline.setText(
                f"发现新版本 v{latest.get('version')}（当前 v{data.get('current_version') or APP_VERSION}）"
            )
            self.update_badge.set_state("可更新", "amber")
        elif outcome in ("offline", "not_configured", "error") and not latest:
            # Offline / not configured / real error each get their own neutral wording.
            fallback = {
                "offline": "当前网络不可用，未能检查软件更新",
                "not_configured": "未配置可用的软件更新来源",
                "error": "检查软件更新失败",
            }[outcome]
            self.update_headline.setText(str(data.get("message") or fallback))
            self.update_badge.set_state(*_UPDATE_OUTCOME_BADGES[outcome])
        elif data.get("checked"):
            self.update_headline.setText(str(data.get("message") or "已是最新版本"))
            self.update_badge.set_state(*_UPDATE_OUTCOME_BADGES.get(outcome, ("已检查", "green" if latest else "gray")))
        else:
            self.update_headline.setText(str(data.get("message") or "尚未检查软件更新"))
            self.update_badge.set_state("未检查", "gray")
        sources = data.get("sources") if isinstance(data.get("sources"), list) else []
        pairs: list[tuple[str, str]] = [("当前版本", f"v{data.get('current_version') or APP_VERSION}")]
        if latest:
            sha_text = "已提供（下载时强制校验）" if latest.get("sha256_provided") else "远端未提供"
            src_label = latest.get("source_label") or _source_label(latest.get("source"))
            pairs.extend(
                [
                    (
                        "最新可用版本",
                        f"v{latest.get('version')}（{src_label}）",
                    ),
                    ("发布时间", str(latest.get("published_at") or "未知")),
                    ("下载大小", _fmt_bytes(latest.get("size_bytes"))),
                    ("SHA-256 校验状态", sha_text),
                    ("安装包", str(latest.get("asset_name") or "—")),
                    ("下载地址", str(latest.get("download_url") or latest.get("download_error") or "无")),
                ]
                + ([("签名更新清单", str(latest.get("manifest_url")))] if latest.get("manifest_url") else [])
            )
        if sources:
            pairs.append(
                (
                    "更新源检查（技术细节）" if outcome in ("offline", "error") else "更新源检查",
                    "；".join(
                        f"{s.get('label') or s.get('source')}：[{s.get('status')}] {s.get('message') or ''}".strip()
                        for s in sources[:4]
                    ),
                )
            )
        if data.get("checked_at"):
            pairs.append(("上次检查时间", str(data.get("checked_at"))))
        download = data.get("last_download") if isinstance(data.get("last_download"), dict) else None
        if download:
            status_text = {
                "verified": "已校验通过",
                "missing": "未提供 SHA-256（未校验）",
            }.get(str(download.get("sha256_status") or ""), str(download.get("sha256_status") or "—"))
            pairs.append(("已下载更新包", f"{download.get('path')}（{status_text}）"))
        plan = data.get("install_plan") if isinstance(data.get("install_plan"), dict) else {}
        if plan:
            pairs.append(
                (
                    "安装方式",
                    "可自动安装并重启（Windows 打包版）"
                    if plan.get("can_self_install")
                    else str(plan.get("reason") or "手动替换"),
                )
            )
            if plan.get("updates_dir"):
                pairs.append(("更新保存目录", str(plan.get("updates_dir"))))
        self.update_status_layout.addWidget(info_grid(pairs, columns=2))
        recovery = data.get("recovery_notice")
        if isinstance(recovery, dict) and recovery.get("pending"):
            self.update_status_layout.addWidget(
                label(f"! {recovery.get('message') or '检测到未完成的升级'}", "error", wrap=True, selectable=True)
            )
        # Offline details are expected, not a failure: show them as quiet notes.
        quiet = outcome == "offline"
        for err in data.get("errors") or []:
            prefix = "· 离线说明" if quiet else "!"
            self.update_status_layout.addWidget(
                label(f"{prefix} {err}", "small" if quiet else "error", wrap=True, selectable=True)
            )
        notes = str((latest or {}).get("notes") or "")
        if notes:
            self.update_notes_edit.setMarkdown(notes)
        else:
            self.update_notes_edit.clear()
        self.open_release_btn.setEnabled(bool(latest and latest.get("release_url")))
        self._refresh_skip_button()

    def _sync_app_controls(self, app_cfg: dict[str, Any]) -> None:
        """Populate the app-update preference controls without firing save callbacks."""

        auto = bool(app_cfg.get("auto_check", True))
        self.app_auto_check.blockSignals(True)
        self.app_auto_check.setChecked(auto)
        self.app_auto_check.blockSignals(False)
        channel = str(app_cfg.get("channel") or "latest")
        idx = self.app_channel_combo.findData(channel)
        self.app_channel_combo.blockSignals(True)
        self.app_channel_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.app_channel_combo.blockSignals(False)
        self.app_channel_note.setVisible(channel == "beta")

    def _refresh_skip_button(self) -> None:
        data = self.update_status if isinstance(self.update_status, dict) else {}
        latest = data.get("latest") if isinstance(data.get("latest"), dict) else None
        latest_version = str((latest or {}).get("version") or "")
        skipped = str(self._app_cfg.get("skipped_version") or "")
        available = bool(data.get("update_available")) and bool(latest_version)
        if skipped and latest_version and skipped == latest_version:
            self.app_skip_btn.setText("恢复此版本提示")
            self.app_skip_btn.setEnabled(True)
            self.app_skip_note.setText(f"已跳过 v{skipped}：顶栏横幅与本页将不再提示该版本，可点按钮恢复。")
        elif available:
            self.app_skip_btn.setText("跳过此版本")
            self.app_skip_btn.setEnabled(True)
            self.app_skip_note.setText(f"跳过 v{latest_version}：之后不再提示该版本，仍可在本页手动检查更新。")
        else:
            self.app_skip_btn.setText("跳过此版本")
            self.app_skip_btn.setEnabled(False)
            self.app_skip_note.setText("")

    def _save_app_update_preferences(self, *_: Any) -> None:
        patch: dict[str, Any] = {
            "app_update": {
                "auto_check": self.app_auto_check.isChecked(),
                "channel": str(self.app_channel_combo.currentData() or "latest"),
            }
        }
        skipped = str(self._app_cfg.get("skipped_version") or "")
        if skipped:
            patch["app_update"]["skipped_version"] = skipped
        token = self._next_token()

        def _work() -> dict[str, Any]:
            return self.service.update_online_config(patch)

        def _ok(status: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.notify("更新偏好已保存", "success", 1800)
            self.status = status
            self.loaded = False
            self.load(force=True)

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.notify(f"保存更新偏好失败：{message}", "error", 3600)

        self.run_async(_work, on_ok=_ok, on_err=_err)

    def _toggle_skip_version(self) -> None:
        data = self.update_status if isinstance(self.update_status, dict) else {}
        latest = data.get("latest") if isinstance(data.get("latest"), dict) else None
        latest_version = str((latest or {}).get("version") or "")
        skipped = str(self._app_cfg.get("skipped_version") or "")
        clearing = bool(skipped and latest_version and skipped == latest_version)
        new_skip = "" if clearing else latest_version
        if not latest_version and not clearing:
            self.notify("当前没有可跳过的新版本", "info", 2400)
            return
        patch: dict[str, Any] = {"app_update": {"skipped_version": new_skip}}
        token = self._next_token()

        def _work() -> dict[str, Any]:
            return self.service.update_online_config(patch)

        def _ok(status: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.notify("已恢复该版本提示" if clearing else f"已跳过 v{latest_version}", "success", 2400)
            self.status = status
            self.loaded = False
            self.load(force=True)

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.notify(f"操作失败：{message}", "error", 3600)

        self.run_async(_work, on_ok=_ok, on_err=_err)

    def _open_notes_link(self, url: QUrl) -> None:
        # Release-note links are opened externally only for http(s); other schemes are ignored.
        if url.isValid() and url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)

    # ------------------------------------------------------------------ actions
    def save_config(self) -> None:
        url = self.url_edit.text().strip()
        key = self.key_edit.text().strip()
        auto = self.auto_check.isChecked()
        kwargs: dict[str, Any] = {"auto_sync": auto}
        if url:
            kwargs["url"] = url
        else:
            kwargs["clear_url"] = True
        if key:
            kwargs["anon_key"] = key
        token = self._next_token()

        def _work() -> dict[str, Any]:
            return self.service.update_supabase_config(**kwargs)

        def _ok(status: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.notify("Supabase 配置已保存", "success")
            self.key_edit.clear()
            self.status = status
            self.loaded = False
            self.load(force=True)

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.notify(f"保存 Supabase 配置失败：{message}", "error", 4200)

        self.run_async(_work, on_ok=_ok, on_err=_err, button=self.save_btn, busy_text="保存中…")

    def save_online_config(self) -> None:
        if self._updating_online:
            return
        self._updating_online = True
        patch: dict[str, Any] = {
            "priority": str(self.source_priority_combo.currentData() or "supabase"),
            "fallback": self.fallback_check.isChecked(),
            "poll_minutes": int(self.poll_spin.value()),
            "github": {
                "enabled": self.github_enabled_check.isChecked(),
                "repo": self.github_repo_edit.text().strip() or DEFAULT_GITHUB_REPO,
                "branch": self.github_branch_edit.text().strip() or DEFAULT_GITHUB_BRANCH,
                "path": self.github_path_edit.text().strip() or DEFAULT_GITHUB_CATALOG_PATH,
                "raw_url": self.github_raw_edit.text().strip(),
                "release_asset": self.github_asset_edit.text().strip(),
            },
        }
        token = self._next_token()

        def _work() -> dict[str, Any]:
            return self.service.update_online_config(patch)

        def _ok(status: dict[str, Any]) -> None:
            self._updating_online = False
            if token != self._token:
                return
            self.notify("在线更新配置已保存", "success")
            self.status = status
            self.loaded = False
            self.load(force=True)

        def _err(message: str) -> None:
            self._updating_online = False
            if token != self._token:
                return
            self.notify(f"保存在线更新配置失败：{message}", "error", 4600)

        self.run_async(_work, on_ok=_ok, on_err=_err, button=self.save_online_btn, busy_text="保存中…")

    def test_source(self, source: str) -> None:
        if self._testing_source is not None:
            return
        self._testing_source = source
        button = self.test_supabase_btn if source == "supabase" else self.test_github_btn
        token = self._next_token()

        def _work() -> dict[str, Any]:
            return self.service.test_catalog_source(source)

        def _ok(result: dict[str, Any]) -> None:
            self._testing_source = None
            if token != self._token:
                return
            self.log_edit.setPlainText(self.format_test_result(result))
            if result.get("ok"):
                self.notify(str(result.get("message") or "连接成功"), "success", 3600)
            else:
                tone = "error" if result.get("status") == "error" else "warn"
                self.notify(str(result.get("message") or "连接失败"), tone, 4400)

        def _err(message: str) -> None:
            self._testing_source = None
            if token != self._token:
                return
            self.log_edit.setPlainText(f"测试连接失败：{message}")
            self.notify(f"测试连接失败：{message}", "error", 4400)

        self.run_async(_work, on_ok=_ok, on_err=_err, button=button, busy_text="测试中…")

    def clear_config(self) -> None:
        if not self.main.confirm(
            "清除 Supabase 配置",
            "将删除本机 settings.json 中的 Supabase URL 与 Anon Key，并关闭自动同步。\n"
            "若设置了同名环境变量，仍会继续生效。",
            "确认清除",
            danger=True,
        ):
            return
        token = self._next_token()

        def _work() -> dict[str, Any]:
            return self.service.update_supabase_config(clear_url=True, clear_anon_key=True, auto_sync=False)

        def _ok(_status: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.notify("已清除本机 Supabase 配置", "success")
            self.key_edit.clear()
            self.log_edit.setPlainText("已清除本机 Supabase 配置；当前仍使用内置目录。")
            self.loaded = False
            self.load(force=True)

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.notify(f"清除配置失败：{message}", "error", 4200)

        self.run_async(_work, on_ok=_ok, on_err=_err, button=self.clear_btn, busy_text="清除中…")

    def sync_now(self) -> None:
        if self._syncing:
            return
        self._syncing = True
        force = self.force_check.isChecked()
        source = str(self.sync_source_combo.currentData() or "auto")
        token = self._next_token()

        def _work() -> dict[str, Any]:
            if source and source != "auto":
                return self.service.sync_catalog(force=force, source=source)
            return self.service.sync_catalog(force=force)

        def _ok(result: dict[str, Any]) -> None:
            self._syncing = False
            if token != self._token:
                return
            self.log_edit.setPlainText(self.format_result(result))
            status = str(result.get("status") or "")
            updated = bool(result.get("updated"))
            message = str(result.get("message") or "")
            if updated:
                self.notify(message or "模型目录已更新", "success", 3600)
                self.main.data_changed("dashboard", "tiers", "catalog")
                self.main.refresh_chrome()
            elif status == "up_to_date":
                self.notify(message or "模型目录已是最新", "info", 3000)
            elif status == "not_configured":
                self.notify(message or "在线目录源未配置", "warn", 3600)
            else:
                self.notify(message or "目录同步未更新", "error" if status in {"error", "invalid"} else "warn", 4200)
            self.loaded = False
            self.load(force=True)

        def _err(message: str) -> None:
            self._syncing = False
            if token != self._token:
                return
            self.log_edit.setPlainText(f"同步失败：{message}")
            self.notify(f"目录同步失败：{message}", "error", 4200)

        self.run_async(_work, on_ok=_ok, on_err=_err, button=self.sync_btn, busy_text="正在同步…")

    def reset_remote_catalog(self) -> None:
        if not self.main.confirm(
            "恢复内置目录",
            "将删除本机保存的远程目录并重新加载内置模型目录。\n在线更新配置保持不变，之后可以再次点击同步。",
            "确认恢复",
            danger=True,
        ):
            return
        token = self._next_token()

        def _work() -> dict[str, Any]:
            return self.service.reset_remote_catalog()

        def _ok(result: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.log_edit.setPlainText(self.format_result(result))
            self.notify(str(result.get("message") or "已恢复内置目录"), "success", 3600)
            self.main.data_changed("dashboard", "tiers", "catalog")
            self.main.refresh_chrome()
            self.loaded = False
            self.load(force=True)

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.notify(f"恢复内置目录失败：{message}", "error", 4200)

        self.run_async(_work, on_ok=_ok, on_err=_err, button=self.reset_btn, busy_text="恢复中…")

    # ----------------------------------------------------------- app update actions
    def check_app_update(self) -> None:
        if self._checking_update:
            return
        self._checking_update = True
        token = self._next_token()

        def _work() -> dict[str, Any]:
            return self.service.check_app_update()

        def _ok(report: dict[str, Any]) -> None:
            self._checking_update = False
            if token != self._token:
                return
            self.update_status = report
            self.apply_update_status(report)
            self.update_log_edit.setPlainText(str(report.get("message") or "检查完成"))
            latest_raw = report.get("latest")
            latest = latest_raw if isinstance(latest_raw, dict) else {}
            outcome = _update_outcome(report)
            if report.get("update_available"):
                src = latest.get("source_label") or latest.get("source")
                self.notify(f"发现新版本 v{latest.get('version')}（来源：{src}）", "info", 4200)
            elif outcome in ("offline", "not_configured"):
                # Not an error: calm informational toast.
                self.notify(str(report.get("message") or "当前无法检查软件更新"), "info", 4200)
            elif report.get("errors") and not latest:
                self.notify(str(report.get("message") or "检查更新失败"), "warn", 4400)
            else:
                self.notify(str(report.get("message") or "已是最新版本"), "success", 3200)
            if hasattr(self.main, "set_update_banner"):
                self.main.set_update_banner(report)

        def _err(message: str) -> None:
            self._checking_update = False
            if token != self._token:
                return
            self.update_log_edit.setPlainText(f"检查软件更新失败：{message}")
            self.notify(f"检查软件更新失败：{message}", "error", 4400)

        self.run_async(_work, on_ok=_ok, on_err=_err, button=self.check_update_btn, busy_text="检查中…")

    def _updates_dir_for_progress(self) -> Path | None:
        paths = getattr(self.service, "paths", None)
        data_dir = getattr(paths, "data_dir", None)
        if data_dir:
            return Path(data_dir) / "updates"
        status = self.update_status if isinstance(self.update_status, dict) else {}
        raw_plan = status.get("install_plan")
        plan: dict[str, Any] = cast(dict[str, Any], raw_plan) if isinstance(raw_plan, dict) else {}
        raw = str(plan.get("updates_dir") or "").strip()
        return Path(raw) if raw else None

    def _progress_part_path(self) -> Path | None:
        base = self._updates_dir_for_progress()
        if base is None:
            return None
        try:
            parts = sorted(base.glob("*.part"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            return None
        return parts[0] if parts else None

    def _begin_download_progress(self) -> None:
        status = self.update_status if isinstance(self.update_status, dict) else {}
        raw_latest = status.get("latest")
        latest: dict[str, Any] = cast(dict[str, Any], raw_latest) if isinstance(raw_latest, dict) else {}
        raw = latest.get("size_bytes")
        self._download_expected = int(raw) if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else 0
        self._download_started_at = time.monotonic()
        self._download_last_size = 0
        self._download_last_at = self._download_started_at
        self._download_speed = 0.0
        self.update_progress_label.setText("正在连接更新服务器…")
        self.update_progress_bar.setRange(0, 100 if self._download_expected else 0)
        self.update_progress_bar.setValue(0)
        self.update_progress_wrap.show()
        self._progress_timer.start()

    def _end_download_progress(self) -> None:
        self._progress_timer.stop()
        self.update_progress_wrap.hide()

    def _tick_download_progress(self) -> None:
        if not self._downloading_update:
            self._progress_timer.stop()
            return
        now = time.monotonic()
        elapsed = max(0.001, now - self._download_started_at)
        part = self._progress_part_path()
        size = 0
        if part is not None:
            try:
                size = part.stat().st_size
            except OSError:
                size = 0
        dt = now - self._download_last_at
        if dt >= 0.4 and size >= self._download_last_size:
            instant = (size - self._download_last_size) / dt
            if self._download_speed <= 0:
                self._download_speed = instant
            else:
                self._download_speed = self._download_speed * 0.7 + instant * 0.3
            self._download_last_size = size
            self._download_last_at = now
        expected = self._download_expected
        speed_text = f" · {_fmt_bytes(int(self._download_speed))}/s" if self._download_speed >= 1024 else ""
        if expected:
            pct = max(0, min(100, int(size * 100 / expected)))
            self.update_progress_bar.setRange(0, 100)
            self.update_progress_bar.setValue(pct)
            if size >= expected:
                self.update_progress_label.setText("下载完成，正在校验 SHA-256…")
            elif size > 0:
                self.update_progress_label.setText(
                    f"正在下载更新包：{_fmt_bytes(size)} / {_fmt_bytes(expected)}（{pct}%）{speed_text}"
                )
            else:
                self.update_progress_label.setText(f"正在连接更新服务器…（已等待 {int(elapsed)} 秒）")
        elif size > 0:
            self.update_progress_bar.setRange(0, 0)
            self.update_progress_label.setText(f"正在下载更新包：已下载 {_fmt_bytes(size)}{speed_text}")
        else:
            self.update_progress_bar.setRange(0, 0)
            self.update_progress_label.setText(f"正在连接更新服务器…（已等待 {int(elapsed)} 秒）")

    def download_app_update(self) -> None:
        if self._downloading_update:
            self._scroll_to_app_update()
            self.notify("更新包正在下载中，请在更新卡片查看进度", "info", 2800)
            return
        self._downloading_update = True
        self._begin_download_progress()
        token = self._next_token()

        def _work() -> dict[str, Any]:
            return self.service.download_app_update()

        def _ok(result: dict[str, Any]) -> None:
            self._downloading_update = False
            self._end_download_progress()
            if token != self._token:
                return
            self.update_log_edit.setPlainText(self.format_update_action("下载更新", result))
            self.notify(str(result.get("message") or "更新包已下载"), "success", 4200)
            if not self.loaded:
                self.load(force=True)
            else:
                self.refresh_update_status()

        def _err(message: str) -> None:
            self._downloading_update = False
            self._end_download_progress()
            if token != self._token:
                return
            self.update_log_edit.setPlainText(f"下载更新失败：{message}\n当前版本未受影响，可重新检查更新后再试。")
            self.notify(f"下载更新失败：{message}", "error", 4600)

        self.run_async(_work, on_ok=_ok, on_err=_err, button=self.download_update_btn, busy_text="下载中…")

    def quick_update_from_banner(self) -> None:
        """Banner one-click: focus the card, then download or install immediately."""

        self.focus_app_update()
        data = self.update_status if isinstance(self.update_status, dict) else {}
        if isinstance(data.get("last_download"), dict):
            self.install_update()
            return
        if not self._downloading_update:
            self.download_app_update()

    def refresh_update_status(self) -> None:
        token = self._next_token()

        def _work() -> dict[str, Any]:
            return self.service.app_update_status()

        def _ok(status: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.update_status = status
            self.apply_update_status(status)

        self.run_async(_work, on_ok=_ok, on_err=lambda _m: None)

    def install_update(self) -> None:
        data = self.update_status or {}
        download = data.get("last_download") if isinstance(data.get("last_download"), dict) else None
        if not download:
            self.notify("尚未下载更新包：请先点击「下载更新」", "warn", 3800)
            return
        name = str(download.get("asset_name") or download.get("filename") or "").lower()
        is_setup = download.get("package_kind") == "setup" or "-setup-" in name
        body = (
            f"将生成安装脚本：退出 {APP_NAME} 后静默运行 Setup 安装器，覆盖安装到当前安装目录并保留数据目录，"
            "完成后自动重启。\n"
            "安装失败时会重新启动旧版并保留安装日志，可手动运行下载的安装包或从 Release 页面重新下载。\n确认继续？"
            if is_setup
            else f"将生成替换脚本：退出 {APP_NAME} 后先备份当前 EXE（.bak），再替换为新版本并重新启动。\n"
            "当前正在运行的版本不会被静默覆盖。\n确认继续？"
        )
        if not self.main.confirm(
            "安装并重启",
            body,
            "确认安装并重启",
            danger=True,
        ):
            return
        allow_unverified = not bool(download.get("verified"))
        if allow_unverified and not self.main.confirm(
            "更新包未经校验",
            "远端未提供 SHA-256，或该更新包未通过校验。仍要继续安装未经校验的更新包吗？",
            "仍然安装",
            danger=True,
        ):
            return
        token = self._next_token()

        def _work() -> dict[str, Any]:
            return self.service.install_app_update(confirm=True, allow_unverified=allow_unverified, launch=True)

        def _ok(result: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.update_log_edit.setPlainText(self.format_install_result(result))
            tone = "success" if result.get("ok") else "warn"
            self.notify(str(result.get("message") or "安装状态已更新"), tone, 4600)
            self.refresh_update_status()

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.update_log_edit.setPlainText(f"安装更新失败：{message}\n当前版本未受影响。")
            self.notify(f"安装更新失败：{message}", "error", 4800)

        self.run_async(_work, on_ok=_ok, on_err=_err, button=self.install_update_btn, busy_text="准备安装…")

    def _open_external(self, url: str) -> bool:
        return bool(QDesktopServices.openUrl(QUrl(url)))

    def open_release_page(self) -> None:
        latest = (self.update_status or {}).get("latest") if isinstance(self.update_status, dict) else None
        url = str((latest or {}).get("release_url") or "").strip()
        if not url:
            self.notify("暂无 Release 页面：请先检查软件更新", "warn", 3600)
            return
        if not self._open_external(url):
            self.notify(f"无法打开浏览器，请手动访问：{url}", "warn", 4200)

    def open_update_dir(self) -> None:
        plan = (self.update_status or {}).get("install_plan") if isinstance(self.update_status, dict) else None
        download = (self.update_status or {}).get("last_download") if isinstance(self.update_status, dict) else None
        target = ""
        if isinstance(download, dict) and download.get("path"):
            target = str(download.get("path"))
        elif isinstance(plan, dict) and plan.get("updates_dir"):
            target = str(plan.get("updates_dir"))
        if not target:
            self.notify("暂无更新保存位置：请先检查或下载更新", "warn", 3600)
            return
        if not self._open_external(QUrl.fromLocalFile(target).toString()):
            self.notify(f"无法打开保存位置，请手动查看：{target}", "warn", 4200)

    # ------------------------------------------------------------------ formatting
    @staticmethod
    def format_result(result: dict[str, Any]) -> str:
        lines = [
            f"状态：{result.get('status') or '—'}",
            f"消息：{result.get('message') or '—'}",
        ]
        if result.get("updated") is not None:
            lines.append(f"已更新：{'是' if result.get('updated') else '否'}")
        if result.get("local_version") is not None:
            lines.append(f"本地版本：v{result.get('local_version')}")
        if result.get("remote_version") is not None:
            lines.append(f"远端版本：v{result.get('remote_version')}")
        if result.get("catalog_source"):
            lines.append(f"目录来源：{result.get('catalog_source')}")
        if result.get("synced_at"):
            lines.append(f"同步时间：{result.get('synced_at')}")
        for extra in ("remote_updated_at", "local_updated_at", "cache_removed", "source"):
            if result.get(extra) not in (None, ""):
                lines.append(f"{extra}：{result.get(extra)}")
        if result.get("source_type"):
            lines.append(f"来源类型：{_source_label(result.get('source_type'))}")
        if result.get("content_changed") is not None:
            lines.append(f"内容变化刷新：{'是' if result.get('content_changed') else '否'}")
        if result.get("fallback_used") is not None:
            lines.append(f"使用回退源：{'是' if result.get('fallback_used') else '否'}")
        if result.get("tried_sources"):
            lines.append(f"尝试来源：{', '.join(str(x) for x in result.get('tried_sources') or [])}")
        changes = result.get("changes")
        if isinstance(changes, dict):
            lines.append(
                f"变更摘要：新增 {changes.get('added_count', 0)} · 下架 {changes.get('removed_count', 0)}"
                f" · 变更 {changes.get('changed_count', 0)}"
            )
        for item in result.get("attempts") or []:
            if isinstance(item, dict):
                lines.append(f"  - {item.get('source')}: [{item.get('status')}] {item.get('message') or ''}".rstrip())
        return "\n".join(lines)

    @staticmethod
    def format_test_result(result: dict[str, Any]) -> str:
        lines = [
            f"测试来源：{result.get('source') or 'auto'}",
            f"结果：{result.get('message') or '—'}",
        ]
        if result.get("local_version") is not None:
            lines.append(f"本地目录版本：v{result.get('local_version')}")
        if result.get("tested_at"):
            lines.append(f"测试时间：{result.get('tested_at')}")
        for item in result.get("results") or []:
            if not isinstance(item, dict):
                continue
            detail = f"  - {item.get('label')}: [{item.get('status')}] {item.get('message') or ''}".rstrip()
            if item.get("remote_version") is not None:
                detail += f"（远端 v{item.get('remote_version')}）"
            if item.get("elapsed_ms") is not None:
                detail += f" · {item.get('elapsed_ms')} ms"
            lines.append(detail)
        return "\n".join(lines)

    @staticmethod
    def format_update_action(action: str, result: dict[str, Any]) -> str:
        lines = [
            f"{action}：{result.get('status') or '—'}",
            f"消息：{result.get('message') or '—'}",
        ]
        for key in (
            "path",
            "filename",
            "version",
            "size_bytes",
            "sha256",
            "expected_sha256",
            "sha256_status",
            "verified",
        ):
            if result.get(key) not in (None, ""):
                lines.append(f"{key}：{result.get(key)}")
        return "\n".join(lines)

    @staticmethod
    def format_install_result(result: dict[str, Any]) -> str:
        lines = [
            f"状态：{result.get('status') or '—'}",
            f"消息：{result.get('message') or '—'}",
        ]
        for key in (
            "script_path",
            "target_exe",
            "install_dir",
            "data_dir",
            "log_path",
            "backup_path",
            "downloaded_path",
        ):
            if result.get(key):
                lines.append(f"{key}：{result.get(key)}")
        for line in result.get("instructions") or []:
            lines.append(str(line))
        return "\n".join(lines)
