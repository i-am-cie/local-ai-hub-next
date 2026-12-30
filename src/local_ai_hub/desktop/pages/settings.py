"""Settings and about page: data paths, diagnostic export, toolchain and links."""

from __future__ import annotations

import json
import os
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ...config import APP_NAME, APP_VERSION
from ...lifecycle.services.endpoints import EndpointError, EndpointService
from ..base import BasePage
from ..theme import normalize_theme
from ..url_safety import open_external_url
from ..widgets import (
    STATUS_META,
    Card,
    ToggleSwitch,
    badge,
    clear_layout,
    copy_to_clipboard,
    fmt_time,
    info_grid,
    label,
    make_button,
)

#: Single main repository for source, downloads, docs and Star links.
GITHUB_URL = "https://github.com/i-am-cie/local-ai-hub-next"
#: Remote fallbacks for local docs: all docs live on the main repository's main branch.
DOC_FALLBACK_URLS = {
    "USER_GUIDE.md": f"{GITHUB_URL}/blob/main/docs/USER_GUIDE.md",
    "USAGE.md": f"{GITHUB_URL}/blob/main/docs/USAGE.md",
}

_EP_STATUS_META = {
    "online": ("在线", "green"),
    "offline": ("离线", "red"),
    "unknown": ("未探测", "gray"),
    "disabled": ("已停用", "gray"),
}


class SettingsPage(BasePage):
    def _confirm_action(self, title: str, text: str, ok_text: str = "确认", *, danger: bool = False) -> bool:
        fn = getattr(self.main, "confirm", None)
        if callable(fn):
            return bool(fn(title, text, ok_text, danger=danger))
        return True

    def __init__(self, service: Any, main_window: Any):
        super().__init__(service, main_window)
        self.env: dict[str, Any] | None = None
        self._endpoints: list[dict[str, Any]] = []
        self._ep_service: EndpointService | None = None
        self._ep_token = 0
        self._ep_name: QLineEdit | None = None
        self._ep_url: QLineEdit | None = None
        self._ep_protocol: QComboBox | None = None
        self._ep_key: QLineEdit | None = None
        self._ep_model: QLineEdit | None = None
        self._ep_remote: QCheckBox | None = None
        self._ep_timeout: QSpinBox | None = None
        self._ep_list_layout: QVBoxLayout | None = None
        self._theme_syncing = False
        self.theme_combo: QComboBox | None = None
        self.theme_state_label: Any = None
        self.animations_switch: ToggleSwitch | None = None
        self._motion_syncing = False
        self._sec_badge: Any = None
        self._sec_source_label: Any = None
        self._sec_action_label: Any = None
        self._build_shell()

    def _build_shell(self) -> None:
        self.body.setSpacing(16)
        self._build_appearance_card()
        self._build_onboarding_card()
        self._build_paths_card()
        self._build_export_card()
        self._build_community_card()
        self._build_endpoints_card()
        self._build_security_card()
        self._build_env_card()
        self._build_about_card()
        self.body.addStretch(1)

    def _build_appearance_card(self) -> None:
        card = Card(margins=(16, 16, 16, 16), spacing=8)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(label("外观主题", "h2"), 1)
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("浅色模式（默认 · 暖米白）", "light")
        self.theme_combo.addItem("深色模式（暖炭黑）", "dark")
        self.theme_combo.setMinimumWidth(150)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_combo_changed)
        head.addWidget(self.theme_combo)
        card.box.addLayout(head)
        self.theme_state_label = label("", "small", wrap=True)
        card.box.addWidget(self.theme_state_label)
        self._sync_theme_combo(self._current_theme())
        card.box.addWidget(
            label(
                "深色 / 浅色两套完整主题：顶栏右上角按钮一键切换，切换后立即生效并保存到本地设置"
                "（settings.json 的 ui.theme），重启后自动恢复。",
                "small",
                wrap=True,
            )
        )
        motion_row = QHBoxLayout()
        motion_row.setSpacing(8)
        self.animations_switch = ToggleSwitch(checked=self._current_animations())
        self.animations_switch.toggled.connect(self._on_animations_toggled)
        motion_row.addWidget(self.animations_switch)
        motion_row.addWidget(label("界面动画（页面淡入、弹窗缩放、按钮与进度微反馈；默认开启）", "muted", wrap=True), 1)
        card.box.addLayout(motion_row)
        card.box.addWidget(
            label(
                "关闭后立即降级为静态界面，不影响任何功能；系统开启「减少动画」时也会自动降速 / 停用。",
                "small",
                wrap=True,
            )
        )
        self.body.addWidget(card)

    def _current_animations(self) -> bool:
        getter = getattr(self.main, "animations_enabled_setting", None)
        if callable(getter):
            try:
                return bool(getter())
            except Exception:  # noqa: BLE001
                pass
        lifecycle = getattr(self.main, "lifecycle", None)
        if lifecycle is not None:
            try:
                ui = lifecycle.settings.get().get("ui") or {}
                return bool(ui.get("animations", True))
            except Exception:  # noqa: BLE001
                pass
        return True

    def _on_animations_toggled(self, checked: bool) -> None:
        if self._motion_syncing:
            return
        setter = getattr(self.main, "set_animations_setting", None)
        if callable(setter):
            ok = bool(setter(bool(checked)))
            if not ok:
                self._sync_animations_switch()
                return
        else:
            lifecycle = getattr(self.main, "lifecycle", None)
            if lifecycle is not None:
                try:
                    lifecycle.settings.update({"ui": {"animations": bool(checked)}})
                except Exception as exc:  # noqa: BLE001
                    self.notify(f"保存动画设置失败：{exc}", "error")
                    self._sync_animations_switch()
                    return
        self.notify("已开启界面动画" if checked else "已关闭界面动画（静态界面）", "success", 1800)

    def _sync_animations_switch(self) -> None:
        if self.animations_switch is None:
            return
        self._motion_syncing = True
        try:
            self.animations_switch.setChecked(self._current_animations())
        finally:
            self._motion_syncing = False

    def _build_onboarding_card(self) -> None:
        card = Card(margins=(16, 16, 16, 16), spacing=8)
        card.box.addWidget(label("新手引导", "h2"))
        card.box.addWidget(
            label(
                "模型安装与环境配置向导只在首次进入软件时自动展示一次；"
                "之后可从这里重新打开，继续未完成的引导或重新开始。",
                "small",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        self.onboarding_open_btn = make_button("重新打开新手引导", "secondary", size="sm", icon_name="rocket")
        self.onboarding_open_btn.clicked.connect(self.open_onboarding)
        row.addWidget(self.onboarding_open_btn)
        row.addStretch(1)
        card.box.addLayout(row)
        self.body.addWidget(card)

    def open_onboarding(self) -> None:
        lifecycle = getattr(self.main, "lifecycle", None)
        if lifecycle is None or getattr(lifecycle, "onboarding", None) is None:
            self.notify("当前环境不支持新手引导", "warn", 2600)
            return
        if hasattr(self.main, "navigate"):
            self.main.navigate("onboarding")

    def _current_theme(self) -> str:
        getter = getattr(self.main, "current_theme", None)
        if callable(getter):
            try:
                return normalize_theme(getter())
            except Exception:  # noqa: BLE001
                pass
        return normalize_theme(getattr(self.main, "_theme", "light"))

    def _sync_theme_combo(self, theme: str | None = None) -> None:
        if self.theme_combo is None:
            return
        value = normalize_theme(theme if theme is not None else self._current_theme())
        idx = self.theme_combo.findData(value)
        self._theme_syncing = True
        try:
            if idx >= 0 and self.theme_combo.currentIndex() != idx:
                self.theme_combo.setCurrentIndex(idx)
        finally:
            self._theme_syncing = False
        if self.theme_state_label is not None:
            mode_text = "深色模式（暖炭黑底暖灰字）" if value == "dark" else "浅色模式（暖米白底深色字，默认）"
            self.theme_state_label.setText(f"当前使用：{mode_text} · 保存于 settings.json 的 ui.theme")

    def _on_theme_combo_changed(self, _index: int) -> None:
        if self._theme_syncing or self.theme_combo is None:
            return
        theme = normalize_theme(self.theme_combo.currentData())
        setter = getattr(self.main, "set_theme", None)
        if callable(setter):
            setter(theme, persist=True)
        else:
            lifecycle = getattr(self.main, "lifecycle", None)
            if lifecycle is not None:
                try:
                    lifecycle.settings.set_theme(theme)
                except Exception as exc:  # noqa: BLE001
                    self.notify(f"保存主题失败：{exc}", "error")
                    return
        self._sync_theme_combo(theme)
        self.notify(f"已切换到{'深色' if theme == 'dark' else '浅色'}模式", "success", 2000)

    def apply_theme_choice(self, theme: str) -> None:
        """Programmatically select a theme (used by tests and the combo box)."""

        value = normalize_theme(theme)
        idx = self.theme_combo.findData(value) if self.theme_combo is not None else -1
        if idx >= 0 and self.theme_combo is not None:
            self.theme_combo.setCurrentIndex(idx)
        else:
            self._on_theme_combo_changed(idx)

    def on_theme_changed(self) -> None:
        self._sync_theme_combo()

    def on_settings_changed(self) -> None:
        self._sync_theme_combo()
        self._sync_animations_switch()

    def _build_paths_card(self) -> None:
        paths = self.service.paths
        card = Card(margins=(16, 16, 16, 16), spacing=8)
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
            label("桌面版与 CLI/Web 共用同一套数据目录；删除旧版不会影响这里的扫描结果与配置。", "small", wrap=True)
        )
        pairs = [
            ("数据目录", str(paths.data_dir)),
            ("本机目录覆盖配置", str(paths.local_overrides_file)),
            ("本机扫描结果", str(paths.scan_cache_file)),
            ("Supabase 设置", str(paths.settings_file)),
            ("远程目录快照", str(paths.remote_catalog_file)),
            ("内置模型目录", str(paths.catalog_file)),
            ("四档位配置", str(paths.tiers_file)),
        ]
        card.box.addWidget(info_grid(pairs, columns=1))
        self.body.addWidget(card)

    def _build_export_card(self) -> None:
        card = Card(margins=(16, 16, 16, 16), spacing=8)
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

    # ----------------------------------------------------- community feed settings
    def _community_service(self) -> Any:
        lifecycle = getattr(self.main, "lifecycle", None)
        if lifecycle is None:
            return None
        return getattr(lifecycle, "community", None)

    def _build_community_card(self) -> None:
        card = Card(margins=(16, 16, 16, 16), spacing=8)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(label("社区动态", "h2"), 1)
        head.addWidget(badge("公开来源 · 本机保存", "green"))
        card.box.addLayout(head)
        card.box.addWidget(
            label(
                "看看 AI 圈最近的新鲜事：Hugging Face、GitHub、Hacker News、量子位，"
                "还可以加上 Reddit、Civitai 和自己的 RSS。不用登录、不发帖、不收集你的隐私；"
                "新闻会先存在本机，没网时也能看上次的内容。"
                "Reddit 和 Civitai 有时连不上，默认关闭，需要时再开启并配置代理。",
                "small",
                wrap=True,
            )
        )
        grid = QHBoxLayout()
        grid.setSpacing(12)
        self._community_timeout = QSpinBox()
        self._community_timeout.setRange(3, 60)
        self._community_timeout.setSuffix(" 秒")
        self._community_timeout.setToolTip("每个来源最多等多久")
        grid.addWidget(label("每个来源最多等", "muted"))
        grid.addWidget(self._community_timeout)
        self._community_ttl = QSpinBox()
        self._community_ttl.setRange(1, 1440)
        self._community_ttl.setSuffix(" 分钟")
        self._community_ttl.setToolTip("新闻保存多久后再次打开会自动检查新内容")
        grid.addWidget(label("隔多久自动更新", "muted"))
        grid.addWidget(self._community_ttl)
        self._community_max = QSpinBox()
        self._community_max.setRange(5, 80)
        self._community_max.setSuffix(" 条")
        self._community_max.setToolTip("每个来源最多保留的条目数")
        grid.addWidget(label("每个来源最多保留", "muted"))
        grid.addWidget(self._community_max)
        grid.addStretch(1)
        card.box.addLayout(grid)

        proxy_row = QHBoxLayout()
        proxy_row.setSpacing(8)
        proxy_row.addWidget(label("新闻代理", "muted"))
        self._community_proxy = QLineEdit()
        self._community_proxy.setPlaceholderText("留空就用上面的网络代理，例如 http://127.0.0.1:7890")
        proxy_row.addWidget(self._community_proxy, 1)
        card.box.addLayout(proxy_row)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        save_btn = make_button("保存新闻设置", "primary", size="sm", icon_name="check")
        save_btn.clicked.connect(self._save_community_settings)
        actions.addWidget(save_btn)
        manage_btn = make_button("管理新闻来源 / 导入导出", "secondary", size="sm", icon_name="settings")
        manage_btn.clicked.connect(self._open_community_manager)
        actions.addWidget(manage_btn)
        clear_btn = make_button("清空已存新闻", "ghost", size="sm")
        clear_btn.clicked.connect(self._clear_community_cache)
        actions.addWidget(clear_btn)
        actions.addStretch(1)
        card.box.addLayout(actions)
        self._community_status = label("尚未读取社区设置。", "small", wrap=True)
        card.box.addWidget(self._community_status)
        self.body.addWidget(card)
        self._load_community_settings()

    def _load_community_settings(self) -> None:
        service = self._community_service()
        if service is None:
            if hasattr(self, "_community_status"):
                self._community_status.setText("当前环境不支持社区动态设置。")
            return
        try:
            payload = service.get_settings_payload()
        except Exception as exc:  # noqa: BLE001
            self._community_status.setText(f"读取社区设置失败：{exc}")
            return
        self._community_timeout.setValue(int(payload.get("timeout_seconds") or 10))
        self._community_ttl.setValue(int(payload.get("cache_ttl_minutes") or 30))
        self._community_max.setValue(int(payload.get("max_items_per_source") or 30))
        self._community_proxy.setText(str(payload.get("proxy") or ""))
        sources = payload.get("sources") or []
        enabled = sum(1 for s in sources if isinstance(s, dict) and s.get("enabled"))
        effective = str(payload.get("effective_proxy") or "")
        proxy_text = f"当前生效代理：{effective}" if effective else "当前未使用代理（直连）"
        self._community_status.setText(f"共 {len(sources)} 个来源（启用 {enabled} 个）· {proxy_text}")

    def _save_community_settings(self) -> None:
        service = self._community_service()
        if service is None:
            return
        patch = {
            "timeout_seconds": int(self._community_timeout.value()),
            "cache_ttl_minutes": int(self._community_ttl.value()),
            "max_items_per_source": int(self._community_max.value()),
            "proxy": self._community_proxy.text().strip(),
        }
        try:
            service.update_settings(patch)
        except Exception as exc:  # noqa: BLE001
            self._community_status.setText(f"保存失败：{exc}")
            self.notify(f"保存新闻设置失败：{exc}", "error", 3200)
            return
        self._load_community_settings()
        self.notify("新闻设置已保存", "success", 2000)

    def _open_community_manager(self) -> None:
        lifecycle = getattr(self.main, "lifecycle", None)
        if lifecycle is None or self._community_service() is None:
            self.notify("当前环境暂不支持新闻来源管理", "warn", 2400)
            return
        from .community import open_source_manager

        open_source_manager(self, lifecycle, on_changed=self._load_community_settings)

    def _clear_community_cache(self) -> None:
        service = self._community_service()
        if service is None:
            return
        if not self._confirm_action("清空已存新闻", "会删除本机缓存的新闻列表，下次刷新需重新拉取。", "确认清空"):
            return
        try:
            service.clear_cache()
        except Exception as exc:  # noqa: BLE001
            self.notify(f"清空已存新闻失败：{exc}", "error", 3200)
            return
        self.notify("已清空已存新闻；点「刷新」可以重新拉取", "success", 2400)
        self._load_community_settings()

    # ------------------------------------------- external model endpoints
    def _build_endpoints_card(self) -> None:
        card = Card(margins=(16, 16, 16, 16), spacing=8)
        head = QHBoxLayout()
        head.addWidget(label("外部模型服务（兼容 OpenAI）", "h2"), 1)
        self._ep_count = badge("0 个", "gray")
        head.addWidget(self._ep_count)
        probe_all_btn = make_button("检查全部", "ghost", size="sm", icon_name="refresh")
        probe_all_btn.clicked.connect(lambda _=False, b=probe_all_btn: self._probe_all_endpoints(b))
        head.addWidget(probe_all_btn)
        export_btn = make_button("导出预设…", "secondary", size="sm", icon_name="export")
        export_btn.clicked.connect(self._export_ep_dialog)
        head.addWidget(export_btn)
        import_btn = make_button("导入预设…", "secondary", size="sm", icon_name="copy")
        import_btn.clicked.connect(self._import_ep_dialog)
        head.addWidget(import_btn)
        card.box.addLayout(head)
        card.box.addWidget(
            label(
                "添加第三方模型服务（兼容 OpenAI / Ollama）。默认只允许本机与局域网地址，"
                "公网主机需勾选「允许公网」。API Key 只保存在本机，界面和导出文件都不会显示明文。",
                "small",
                wrap=True,
            )
        )

        self._ep_list_layout = QVBoxLayout()
        self._ep_list_layout.setSpacing(6)
        list_wrap = QWidget()
        list_wrap.setLayout(self._ep_list_layout)
        card.box.addWidget(list_wrap)

        row1 = QHBoxLayout()
        self._ep_name = QLineEdit()
        self._ep_name.setPlaceholderText("显示名，如 本地 llama-server")
        self._ep_url = QLineEdit()
        self._ep_url.setPlaceholderText("Base URL，如 http://127.0.0.1:8081/v1")
        row1.addWidget(self._ep_name)
        row1.addWidget(self._ep_url)
        card.box.addLayout(row1)

        row2 = QHBoxLayout()
        self._ep_protocol = QComboBox()
        self._ep_protocol.addItems(["openai", "ollama"])
        self._ep_key = QLineEdit()
        self._ep_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._ep_key.setPlaceholderText("API Key（可选，留空表示无）")
        self._ep_model = QLineEdit()
        self._ep_model.setPlaceholderText("默认模型（可选）")
        self._ep_remote = QCheckBox("允许公网")
        self._ep_timeout = QSpinBox()
        self._ep_timeout.setRange(1, 60)
        self._ep_timeout.setValue(5)
        add_btn = make_button("添加服务", "primary", size="sm")
        add_btn.clicked.connect(lambda _=False, b=add_btn: self.add_endpoint_from_form(b))
        row2.addWidget(self._ep_protocol)
        row2.addWidget(self._ep_key)
        row2.addWidget(self._ep_model)
        row2.addWidget(self._ep_remote)
        row2.addWidget(self._ep_timeout)
        row2.addWidget(add_btn)
        card.box.addLayout(row2)
        self.body.addWidget(card)

    def _endpoint_service(self) -> EndpointService:
        if self._ep_service is None:
            life = getattr(self.main, "lifecycle", None)
            paths = getattr(life, "paths", None)
            if paths is None:
                paths = self.service.paths
            self._ep_service = EndpointService(paths)
        return self._ep_service

    def _ep_next_token(self) -> int:
        self._ep_token += 1
        return self._ep_token

    def refresh_endpoints(self) -> None:
        token = self._ep_next_token()

        def _work() -> list[dict[str, Any]]:
            return self._endpoint_service().list_endpoints()

        def _ok(data: list[dict[str, Any]]) -> None:
            if token != self._ep_token:
                return
            self._endpoints = data
            self._render_endpoints()

        def _err(message: str) -> None:
            if token != self._ep_token:
                return
            self.notify(f"读取外部服务失败：{message}", "error")

        self.run_async(_work, on_ok=_ok, on_err=_err)

    def _render_endpoints(self) -> None:
        if self._ep_list_layout is None:
            return
        clear_layout(self._ep_list_layout)
        self._ep_count.setText(f"{len(self._endpoints)} 个")
        if not self._endpoints:
            self._ep_list_layout.addWidget(label("还没有添加外部服务，可在下面填写，或导入预设。", "muted"))
            return
        for ep in self._endpoints:
            row = Card(object_name="cardFlat", margins=(12, 8, 12, 8), spacing=3)
            line = QHBoxLayout()
            line.setSpacing(8)
            line.addWidget(label(str(ep.get("name") or ep["id"]), "h3"))
            status_key = str(ep.get("status") or "unknown")
            label_text, tone = _EP_STATUS_META.get(status_key, ("未知", "gray"))
            line.addWidget(badge(label_text, tone))
            line.addStretch(1)
            probe_btn = make_button("探测", "ghost", size="sm")
            probe_btn.clicked.connect(lambda _=False, eid=ep["id"], b=probe_btn: self.probe_endpoint(eid, b))
            ep_enabled = bool(ep.get("enabled"))
            toggle_btn = make_button("停用" if ep_enabled else "启用", "ghost", size="sm")
            toggle_btn.clicked.connect(
                lambda _=False, eid=ep["id"], on=ep_enabled, b=toggle_btn: self.toggle_endpoint(eid, not on, b)
            )
            del_btn = make_button("删除", "ghost", size="sm")
            del_btn.clicked.connect(lambda _=False, eid=ep["id"], b=del_btn: self.remove_endpoint(eid, b))
            line.addWidget(probe_btn)
            line.addWidget(toggle_btn)
            line.addWidget(del_btn)
            row.box.addLayout(line)
            meta = f"{ep.get('base_url')} · 协议 {ep.get('protocol')} · 默认模型 {ep.get('model') or '—'}"
            row.box.addWidget(label(meta, "monoMuted", wrap=True, selectable=True))
            probe = ep.get("last_probe")
            if probe:
                summary = "在线" if probe.get("ok") else f"失败：{probe.get('error') or '未知错误'}"
                row.box.addWidget(label(f"上次探测：{summary}", "small", wrap=True))
            self._ep_list_layout.addWidget(row)

    def _form_payload(self) -> dict[str, Any]:
        if self._ep_name is None or self._ep_url is None:
            raise EndpointError("表单尚未初始化")
        name = self._ep_name.text().strip()
        url = self._ep_url.text().strip()
        if not name or not url:
            raise EndpointError("请填写服务名称和地址（Base URL）")
        return {
            "name": name,
            "base_url": url,
            "protocol": self._ep_protocol.currentText() if self._ep_protocol else "openai",
            "api_key": self._ep_key.text() if self._ep_key else "",
            "model": self._ep_model.text().strip() if self._ep_model else "",
            "allow_remote": bool(self._ep_remote.isChecked()) if self._ep_remote else False,
            "timeout_seconds": self._ep_timeout.value() if self._ep_timeout else 5,
        }

    def _clear_form(self) -> None:
        for edit in (self._ep_name, self._ep_url, self._ep_key, self._ep_model):
            if edit is not None:
                edit.clear()
        if self._ep_remote is not None:
            self._ep_remote.setChecked(False)
        if self._ep_timeout is not None:
            self._ep_timeout.setValue(5)

    def add_endpoint_from_form(self, button: QPushButton | None = None) -> None:
        try:
            payload = self._form_payload()
        except EndpointError as exc:
            self.notify(str(exc), "error")
            return
        token = self._ep_next_token()

        def _work() -> dict[str, Any]:
            service = self._endpoint_service()
            entry = service.add_endpoint(payload)
            probe = service.probe(entry["id"])
            return {"entry": entry, "probe": probe}

        def _ok(result: dict[str, Any]) -> None:
            if token != self._ep_token:
                return
            self.notify("服务已添加，检查通过", "success")
            self._clear_form()
            self.refresh_endpoints()

        def _err(message: str) -> None:
            if token != self._ep_token:
                return
            self.notify(f"添加服务失败：{message}", "error")

        self.run_async(_work, on_ok=_ok, on_err=_err, button=button, busy_text="添加中…")

    def probe_endpoint(self, endpoint_id: str, button: QPushButton | None = None) -> None:
        token = self._ep_next_token()

        def _work() -> dict[str, Any]:
            return self._endpoint_service().probe(endpoint_id)

        def _ok(_: dict[str, Any]) -> None:
            if token != self._ep_token:
                return
            self.refresh_endpoints()

        def _err(message: str) -> None:
            if token != self._ep_token:
                return
            self.notify(f"探测失败：{message}", "error")

        self.run_async(_work, on_ok=_ok, on_err=_err, button=button, busy_text="探测中…")

    def _probe_all_endpoints(self, button: QPushButton | None = None) -> None:
        token = self._ep_next_token()

        def _work() -> list[dict[str, Any]]:
            return self._endpoint_service().probe_all()

        def _ok(_: list[dict[str, Any]]) -> None:
            if token != self._ep_token:
                return
            self.refresh_endpoints()

        def _err(message: str) -> None:
            if token != self._ep_token:
                return
            self.notify(f"探测全部失败：{message}", "error")

        self.run_async(_work, on_ok=_ok, on_err=_err, button=button, busy_text="探测中…")

    def toggle_endpoint(self, endpoint_id: str, enabled: bool, button: QPushButton | None = None) -> None:
        token = self._ep_next_token()

        def _work() -> dict[str, Any]:
            return self._endpoint_service().set_enabled(endpoint_id, enabled)

        def _ok(_: dict[str, Any]) -> None:
            if token != self._ep_token:
                return
            self.refresh_endpoints()

        def _err(message: str) -> None:
            if token != self._ep_token:
                return
            self.notify(f"操作失败：{message}", "error")

        self.run_async(_work, on_ok=_ok, on_err=_err, button=button, busy_text="保存中…")

    def remove_endpoint(self, endpoint_id: str, button: QPushButton | None = None) -> None:
        if not self._confirm_action(
            "删除外部模型服务", "删除后该服务的地址、密钥与模型配置会从本机移除，且无法撤销。", "确认删除", danger=True
        ):
            return
        token = self._ep_next_token()

        def _work() -> dict[str, Any]:
            return self._endpoint_service().remove_endpoint(endpoint_id)

        def _ok(_: dict[str, Any]) -> None:
            if token != self._ep_token:
                return
            self.notify("服务已删除", "success")
            self.refresh_endpoints()

        def _err(message: str) -> None:
            if token != self._ep_token:
                return
            self.notify(f"删除失败：{message}", "error")

        self.run_async(_work, on_ok=_ok, on_err=_err, button=button, busy_text="删除中…")

    # ----------------------------------------------------- preset io (core)
    def export_endpoints_to(self, path: Path | str, include_secrets: bool = False) -> Path:
        target = Path(path)
        preset = self._endpoint_service().export_preset(include_secrets=include_secrets)
        from local_ai_hub.fsutil import atomic_write_text

        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            target, json.dumps(preset, ensure_ascii=False, indent=2), private=include_secrets
        )
        return target

    def preview_import_endpoints(self, path: Path | str) -> dict[str, Any]:
        raw = Path(path).read_text(encoding="utf-8")
        data = json.loads(raw)
        return self._endpoint_service().validate_preset(data)

    def apply_import_endpoints(
        self, payload: dict[str, Any], mode: str = "merge", dry_run: bool = False
    ) -> dict[str, Any]:
        return self._endpoint_service().import_preset(payload, mode=mode, dry_run=dry_run)

    # ----------------------------------------------------------- dialogs
    def _export_ep_dialog(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        default = Path.home() / f"local-ai-hub-endpoints-{stamp}.json"
        filename, _ = QFileDialog.getSaveFileName(self, "导出服务预设", str(default), "JSON 文件 (*.json)")
        if not filename:
            return
        try:
            written = self.export_endpoints_to(Path(filename))
            self.notify(f"已导出服务预设：{written.name}", "success")
        except Exception as exc:  # noqa: BLE001 - surface any io/validation failure in the toast
            self.notify(f"导出失败：{exc}", "error")

    def _import_ep_dialog(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "导入服务预设", "", "JSON 文件 (*.json)")
        if not filename:
            return
        try:
            data = json.loads(Path(filename).read_text(encoding="utf-8"))
            report = self._endpoint_service().validate_preset(data)
            if not report["valid"]:
                self.notify("预设校验失败：" + "；".join(report["errors"]), "error")
                return
            result = self.apply_import_endpoints(data)
            self.notify(f"导入完成：新增 {len(result['added'])} · 更新 {len(result['updated'])}", "success")
            self.refresh_endpoints()
        except Exception as exc:  # noqa: BLE001
            self.notify(f"导入失败：{exc}", "error")

    # ----------------------------------------------------------- local service security
    def _settings_service(self) -> Any:
        life = getattr(self.main, "lifecycle", None)
        return getattr(life, "settings", None)

    def _token_status(self) -> tuple[bool, str]:
        """Return (configured, source label) without exposing the token plaintext."""

        env_token = os.environ.get("LAH_API_TOKEN", "").strip()
        if env_token:
            return True, "环境变量 LAH_API_TOKEN（优先于应用设置）"
        svc = self._settings_service()
        settings_token = ""
        if svc is not None:
            try:
                data = svc.get()
                settings_token = str((data.get("security") or {}).get("api_token") or "")
            except Exception:  # noqa: BLE001 - status card must never break
                settings_token = ""
        if settings_token:
            return True, "应用设置（security.api_token）"
        return False, "未配置访问令牌"

    def _build_security_card(self) -> None:
        card = Card(margins=(16, 16, 16, 16), spacing=8)
        head = QHBoxLayout()
        head.addWidget(label("本地服务安全", "h2"), 1)
        self._sec_badge = badge("未设置", "gray")
        head.addWidget(self._sec_badge)
        card.box.addLayout(head)
        self._sec_source_label = label("", "small", wrap=True)
        card.box.addWidget(self._sec_source_label)
        card.box.addWidget(
            label(
                "本地服务与 MCP 内部桥仅监听本机回环（127.0.0.1 / ::1），不对局域网暴露。"
                "MCP 内部桥按当前代码现状没有独立的外部访问校验；如配置访问令牌，本地 API 需在请求头携带令牌。",
                "small",
                wrap=True,
            )
        )
        actions = QHBoxLayout()
        actions.setSpacing(8)
        rotate_btn = make_button("生成 / 轮换访问令牌", "primary", size="sm", icon_name="settings")
        rotate_btn.clicked.connect(self._rotate_api_token)
        clear_btn = make_button("清除令牌", "ghost", size="sm")
        clear_btn.clicked.connect(self._clear_api_token)
        actions.addWidget(rotate_btn)
        actions.addWidget(clear_btn)
        actions.addStretch(1)
        card.box.addLayout(actions)
        self._sec_action_label = label(
            "新令牌在重启本地服务或新客户端连接后生效；界面与日志都不回显令牌明文。",
            "small",
            wrap=True,
        )
        card.box.addWidget(self._sec_action_label)
        self.body.addWidget(card)
        self._refresh_security_status()

    def _refresh_security_status(self) -> None:
        if self._sec_badge is None:
            return
        configured, source = self._token_status()
        self._sec_badge.setText("已设置" if configured else "未设置")
        self._sec_badge.set_state("已设置" if configured else "未设置", "green" if configured else "gray")
        if self._sec_source_label is not None:
            self._sec_source_label.setText(f"令牌状态：{source}")

    def _rotate_api_token(self) -> None:
        svc = self._settings_service()
        if svc is None:
            self.notify("当前环境不支持令牌管理", "warn")
            return
        token = secrets.token_urlsafe(32)
        token_label = f"令牌已轮换（{token[:4]}…，完整值已写入本地设置，不显示在界面上）"

        def _work() -> dict[str, Any]:
            return svc.update({"security": {"api_token": token}})

        def _ok(_: Any) -> None:
            self._refresh_security_status()
            self.notify(f"{token_label}；重启本地服务或新客户端连接后生效", "success", 3200)

        def _err(message: str) -> None:
            self.notify(f"令牌轮换失败：{message}", "error", 3200)

        self.run_async(_work, on_ok=_ok, on_err=_err, button=None, busy_text="生成中…")

    def _clear_api_token(self) -> None:
        svc = self._settings_service()
        if svc is None:
            self.notify("当前环境不支持令牌管理", "warn")
            return
        configured, source = self._token_status()
        if not configured:
            self.notify("当前没有已配置的令牌", "info", 2000)
            return
        if not self._confirm_action(
            "清除访问令牌", "清除后本地服务与客户端连接将不再要求该访问令牌，直到你重新生成。", "确认清除", danger=True
        ):
            return
        from_env = source.startswith("环境变量")

        def _work() -> dict[str, Any]:
            return svc.update({"security": {"api_token": ""}})

        def _ok(_: Any) -> None:
            self._refresh_security_status()
            if from_env:
                self.notify(
                    "令牌来自环境变量 LAH_API_TOKEN，需在启动环境中移除该变量；应用设置内的令牌已清空。",
                    "warn",
                    3600,
                )
            else:
                self.notify("已清除应用设置中的访问令牌", "success", 2400)

        def _err(message: str) -> None:
            self.notify(f"清除令牌失败：{message}", "error", 3200)

        self.run_async(_work, on_ok=_ok, on_err=_err, button=None, busy_text="清除中…")

    def _build_env_card(self) -> None:
        card = Card(margins=(16, 16, 16, 16), spacing=8)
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
        card = Card(margins=(16, 16, 16, 16), spacing=8)
        card.box.addWidget(label(f"关于 {APP_NAME}", "h2"))
        card.box.addWidget(
            label(
                f"{APP_NAME} v{APP_VERSION} · PySide6 原生桌面应用",
                "h3",
            )
        )
        catalog_version = self._catalog_version()
        catalog_part = f"模型目录 v{catalog_version}、" if catalog_version else ""
        card.box.addWidget(
            label(
                f"基于 v{APP_VERSION} 服务层构建：硬件画像、四档位方案、{catalog_part}本机检测、Supabase 目录同步、"
                "脱敏导出与目录配置热重载全部在原生窗口中完成。本地服务与 MCP 桥仅监听本机回环 127.0.0.1:8765，"
                "可配置访问令牌，不对局域网暴露。",
                "muted",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        guide_btn = make_button("打开用户手册", "secondary", size="sm", icon_name="book")
        guide_btn.clicked.connect(lambda: self._open_doc("USER_GUIDE.md"))
        row.addWidget(guide_btn)
        troubleshoot_btn = make_button("故障排查", "secondary", size="sm", icon_name="info")
        troubleshoot_btn.clicked.connect(lambda: self._open_doc("USAGE.md"))
        row.addWidget(troubleshoot_btn)
        feedback_btn = make_button("问题与建议", "secondary", size="sm", icon_name="info")
        feedback_btn.clicked.connect(lambda: self.main.navigate("feedback"))
        row.addWidget(feedback_btn)
        copy_link = make_button("复制仓库链接", "ghost", size="sm", icon_name="copy")
        copy_link.clicked.connect(self._copy_github)
        row.addWidget(copy_link)
        row.addStretch(1)
        row.addWidget(badge("AGPL-3.0-only", "gray"))
        row.addWidget(badge(f"v{APP_VERSION}", "lime"))
        card.box.addLayout(row)
        card.box.addWidget(
            label(
                "代码签名说明：当前安装包未配置 Windows Authenticode 证书，SmartScreen 可能提示未知发布者；"
                "完整性由 Ed25519 签名清单与 SHA-256 校验保障，诊断页会如实显示签名状态。",
                "small",
                wrap=True,
            )
        )

        update_row = QHBoxLayout()
        update_row.setSpacing(8)
        self.update_check_btn = make_button("检查软件更新", "secondary", size="sm", icon_name="refresh")
        self.update_check_btn.clicked.connect(self.check_app_update)
        update_row.addWidget(self.update_check_btn)
        sync_link_btn = make_button("前往「在线更新」页", "ghost", size="sm", icon_name="sync")
        sync_link_btn.clicked.connect(lambda: self.main.navigate("sync"))
        update_row.addWidget(sync_link_btn)
        self.update_state_label = label("尚未检查软件更新", "small")
        update_row.addWidget(self.update_state_label, 1)
        card.box.addLayout(update_row)
        self.body.addWidget(card)

    def check_app_update(self) -> None:
        """Check Supabase app_release + GitHub Releases in the background."""

        if getattr(self, "_checking_update", False):
            return
        self._checking_update = True
        self.update_state_label.setText("正在检查软件更新…")
        token = self._next_token()

        def _work() -> dict[str, Any]:
            try:
                return self.service.check_app_update()
            except Exception as exc:  # noqa: BLE001 - failed check must not break the page
                return {
                    "update_available": False,
                    "message": f"检查软件更新失败：{exc}",
                    "errors": [str(exc)],
                    "sources": [],
                }

        def _ok(report: dict[str, Any]) -> None:
            self._checking_update = False
            if token != self._token:
                return
            if hasattr(self.main, "set_update_banner"):
                self.main.set_update_banner(report)
            page = getattr(self.main, "pages", {}).get("sync")
            if page is not None and hasattr(page, "apply_update_status"):
                page.update_status = report
                page.apply_update_status(report)
            latest = report.get("latest") if isinstance(report.get("latest"), dict) else None
            if report.get("update_available") and latest:
                self.update_state_label.setText(
                    f"发现新版本 v{latest.get('version')}（{latest.get('source_label') or latest.get('source')}）"
                )
                self.notify(f"发现新版本 v{latest.get('version')}，可在「在线更新」页下载", "info", 4200)
            elif report.get("errors") and not latest:
                text = str(report.get("message") or "检查软件更新失败")
                self.update_state_label.setText(text)
                calm = str(report.get("outcome") or "") in ("offline", "not_configured")
                self.notify(text, "info" if calm else "warn", 4200)
            else:
                text = str(report.get("message") or "已是最新版本")
                self.update_state_label.setText(text)
                self.notify(text, "success", 3200)

        def _err(message: str) -> None:
            self._checking_update = False
            if token != self._token:
                return
            self.update_state_label.setText(f"检查失败：{message}")

        self.run_async(_work, on_ok=_ok, on_err=_err, button=self.update_check_btn, busy_text="检查中…")

    # ------------------------------------------------------------------ lifecycle
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        if not self.loaded or self.stale:
            self.load_environment(refresh=False)
        self.refresh_endpoints()
        self._load_community_settings()
        self._sync_animations_switch()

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

    def _catalog_version(self) -> str:
        """Best-effort catalog version; empty string when the service exposes none."""

        try:
            catalog = getattr(self.service, "catalog", None)
            return str(getattr(catalog, "version", "") or "").strip()
        except Exception:  # noqa: BLE001 - about card must never raise on an odd service
            return ""

    @staticmethod
    def _repo_root() -> Path | None:
        candidate = Path(__file__).resolve().parents[4]
        if (candidate / "docs" / "USER_GUIDE.md").is_file():
            return candidate
        return None

    def _open_doc(self, filename: str) -> None:
        """Open a local doc when present; otherwise fall back to the GitHub blob URL."""

        root = self._repo_root()
        local = root / "docs" / filename if root is not None else None
        if local is not None and local.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(local)))
            return
        fallback = DOC_FALLBACK_URLS.get(filename, f"{GITHUB_URL}/blob/main/README.md")
        open_external_url(fallback)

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
