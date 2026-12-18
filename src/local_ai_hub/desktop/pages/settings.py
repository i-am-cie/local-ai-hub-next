"""Settings and about page: data paths, diagnostic export, toolchain and links."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget

from ...config import APP_NAME, APP_VERSION
from ..base import BasePage
from ..widgets import (
    STATUS_META,
    Card,
    badge,
    clear_layout,
    copy_to_clipboard,
    fmt_time,
    info_grid,
    label,
    make_button,
)

GITHUB_URL = "https://github.com/i-am-cie/local-ai-hub-next"


class SettingsPage(BasePage):
    def __init__(self, service: Any, main_window: Any):
        super().__init__(service, main_window)
        self.env: dict[str, Any] | None = None
        self._build_shell()

    def _build_shell(self) -> None:
        self.body.setSpacing(14)
        self._build_paths_card()
        self._build_export_card()
        self._build_env_card()
        self._build_about_card()
        self.body.addStretch(1)

    def _build_paths_card(self) -> None:
        paths = self.service.paths
        card = Card(margins=(16, 14, 16, 14), spacing=8)
        head = QHBoxLayout()
        head.addWidget(label("数据与配置文件", "h2"), 1)
        open_data = make_button("打开数据目录", "secondary", size="sm", icon_name="folder")
        open_data.clicked.connect(lambda: self._open_path(paths.data_dir))
        head.addWidget(open_data)
        open_overrides = make_button("打开目录配置", "ghost", size="sm")
        open_overrides.clicked.connect(lambda: self._open_path(paths.local_overrides_file))
        head.addWidget(open_overrides)
        card.box.addLayout(head)
        card.box.addWidget(
            label("桌面版与 CLI/Web 共用同一套数据目录；删除旧版不会影响这里的扫描缓存与配置。", "small", wrap=True)
        )
        pairs = [
            ("数据目录", str(paths.data_dir)),
            ("本机目录覆盖配置", str(paths.local_overrides_file)),
            ("本机扫描缓存", str(paths.scan_cache_file)),
            ("Supabase 设置", str(paths.settings_file)),
            ("远程目录快照", str(paths.remote_catalog_file)),
            ("内置模型目录", str(paths.catalog_file)),
            ("四档位配置", str(paths.tiers_file)),
        ]
        card.box.addWidget(info_grid(pairs, columns=1))
        self.body.addWidget(card)

    def _build_export_card(self) -> None:
        card = Card(margins=(16, 14, 16, 14), spacing=8)
        card.box.addWidget(label("诊断方案导出", "h2"))
        card.box.addWidget(
            label(
                "导出内容包含硬件画像、工具链环境、四档位方案、本机扫描结果与目录状态。"
                "默认脱敏模式会把用户目录、主机名等敏感路径替换为占位符；完整模式包含真实本机路径，请谨慎分享。",
                "small",
                wrap=True,
            )
        )
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.export_redacted_btn = make_button("导出脱敏方案…", "primary", size="sm", icon_name="export")
        self.export_redacted_btn.clicked.connect(lambda: self.export_dialog(redact=True))
        actions.addWidget(self.export_redacted_btn)
        self.export_full_btn = make_button("导出完整方案…", "secondary", size="sm", icon_name="export")
        self.export_full_btn.clicked.connect(lambda: self.export_dialog(redact=False))
        actions.addWidget(self.export_full_btn)
        self.copy_json_btn = make_button("复制脱敏 JSON", "secondary", size="sm", icon_name="copy")
        self.copy_json_btn.clicked.connect(self.copy_redacted_json)
        actions.addWidget(self.copy_json_btn)
        actions.addStretch(1)
        card.box.addLayout(actions)
        self.export_status = label("尚未导出诊断方案。", "small", wrap=True, selectable=True)
        card.box.addWidget(self.export_status)
        self.body.addWidget(card)

    def _build_env_card(self) -> None:
        card = Card(margins=(16, 14, 16, 14), spacing=8)
        head = QHBoxLayout()
        head.addWidget(label("工具链探测", "h2"), 1)
        self.env_meta = label("", "small")
        head.addWidget(self.env_meta)
        refresh_btn = make_button("重新探测", "secondary", size="sm", icon_name="refresh")
        refresh_btn.clicked.connect(lambda: self.load_environment(refresh=True))
        head.addWidget(refresh_btn)
        card.box.addLayout(head)
        self.env_wrap = QWidget()
        self.env_layout = QVBoxLayout(self.env_wrap)
        self.env_layout.setContentsMargins(0, 0, 0, 0)
        self.env_layout.setSpacing(6)
        self.env_layout.addWidget(label("正在探测本机工具链…", "muted"))
        card.box.addWidget(self.env_wrap)
        self.body.addWidget(card)

    def _build_about_card(self) -> None:
        card = Card(margins=(16, 14, 16, 14), spacing=8)
        card.box.addWidget(label("关于 Local AI Hub", "h2"))
        card.box.addWidget(
            label(
                f"{APP_NAME} v{APP_VERSION} · PySide6 原生桌面应用",
                "h3",
            )
        )
        card.box.addWidget(
            label(
                "基于 v0.3.7 服务层构建：硬件画像、四档位方案、模型目录 v11、本机只读扫描、Supabase 目录同步、"
                "脱敏导出与目录配置热重载全部在原生窗口中完成，不启动 Web 服务、不监听端口。",
                "muted",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        github_btn = make_button("打开 GitHub 仓库", "secondary", size="sm", icon_name="external")
        github_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(GITHUB_URL)))
        row.addWidget(github_btn)
        copy_link = make_button("复制仓库链接", "ghost", size="sm", icon_name="copy")
        copy_link.clicked.connect(self._copy_github)
        row.addWidget(copy_link)
        row.addStretch(1)
        row.addWidget(badge("MIT License", "gray"))
        row.addWidget(badge(f"v{APP_VERSION}", "lime"))
        card.box.addLayout(row)
        self.body.addWidget(card)

    # ------------------------------------------------------------------ lifecycle
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        if not self.loaded or self.stale:
            self.load_environment(refresh=False)

    def refresh(self, force: bool = False) -> None:
        self.load_environment(refresh=force)

    def load_environment(self, refresh: bool = False) -> None:
        token = self._next_token()
        if self.env is None:
            self.env_meta.setText("探测中…")

        def _work() -> dict[str, Any]:
            return self.service.environment(refresh=refresh)

        def _ok(env: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.env = env
            self.loaded = True
            self.stale = False
            self.render_env(env)

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.env_meta.setText("探测失败")
            clear_layout(self.env_layout)
            self.env_layout.addWidget(label(f"工具链探测失败：{message}", "error", wrap=True))

        self.run_async(_work, on_ok=_ok, on_err=_err)

    def render_env(self, env: dict[str, Any]) -> None:
        clear_layout(self.env_layout)
        tools = [t for t in (env.get("tools") or []) if isinstance(t, dict)]
        ready = int(env.get("ready_count") or sum(1 for t in tools if t.get("status") == "ready"))
        self.env_meta.setText(f"已就绪 {ready}/{len(tools)} 项 · 探测时间 {fmt_time(env.get('checked_at'))}")
        if not tools:
            self.env_layout.addWidget(label("未返回工具链信息。", "muted"))
            return
        for tool in tools:
            status = str(tool.get("status") or "")
            label_text, tone = STATUS_META.get(status, (status or "未知", "gray"))
            row_card = Card(object_name="cardFlat", margins=(12, 8, 12, 8), spacing=3)
            line = QHBoxLayout()
            line.setSpacing(8)
            line.addWidget(label(str(tool.get("name") or tool.get("id") or "—"), "h3"))
            version = str(tool.get("version") or "")
            if version:
                line.addWidget(label(version, "monoMuted"))
            line.addStretch(1)
            line.addWidget(badge(label_text, tone))
            row_card.box.addLayout(line)
            path_or_hint = str(tool.get("path") or tool.get("hint") or "")
            if path_or_hint:
                row_card.box.addWidget(label(path_or_hint, "monoMuted", wrap=True, selectable=True))
            if tool.get("path") and tool.get("hint"):
                row_card.box.addWidget(label(str(tool.get("hint")), "small", wrap=True))
            self.env_layout.addWidget(row_card)

    # ------------------------------------------------------------------ actions
    def _open_path(self, path: Path) -> None:
        target = path if path.exists() else path.parent
        if not target.exists():
            self.notify(f"路径不存在：{target}", "error")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _copy_github(self) -> None:
        copy_to_clipboard(GITHUB_URL)
        self.notify("已复制 GitHub 仓库链接", "success")

    def export_dialog(self, redact: bool = True) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        suffix = "redacted" if redact else "full"
        default = Path.home() / f"local-ai-hub-plan-{suffix}-{stamp}.json"
        filename, _ = QFileDialog.getSaveFileName(self, "导出诊断方案", str(default), "JSON 文件 (*.json)")
        if not filename:
            return
        self.export_to(Path(filename), redact=redact)

    def export_to(self, path: Path | str, redact: bool = True) -> None:
        target = Path(path)
        button = self.export_redacted_btn if redact else self.export_full_btn
        token = self._next_token()

        def _work() -> Path:
            return self.service.write_plan(target, redact=redact)

        def _ok(written: Path) -> None:
            if token != self._token:
                return
            self.export_status.setText(f"已导出{'脱敏' if redact else '完整'}方案：{written}")
            self.notify(f"已导出诊断方案到 {written.name}", "success", 3000)

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.export_status.setText(f"导出失败：{message}")
            self.notify(f"导出失败：{message}", "error", 4200)

        self.run_async(
            _work,
            on_ok=_ok,
            on_err=_err,
            button=button,
            busy_text="正在导出…",
        )

    def copy_redacted_json(self) -> None:
        token = self._next_token()

        def _work() -> str:
            return json.dumps(self.service.export_plan(redact=True), ensure_ascii=False, indent=2)

        def _ok(payload: str) -> None:
            if token != self._token:
                return
            copy_to_clipboard(payload)
            self.export_status.setText(f"已复制脱敏 JSON 到剪贴板（{len(payload)} 字符）。")
            self.notify("已复制脱敏诊断 JSON", "success")

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.notify(f"生成脱敏 JSON 失败：{message}", "error", 4200)

        self.run_async(_work, on_ok=_ok, on_err=_err, button=self.copy_json_btn, busy_text="生成中…")
