"""Online catalog update page backed by Supabase (read-only snapshot pull)."""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLineEdit, QPlainTextEdit, QVBoxLayout, QWidget

from ..base import BasePage
from ..widgets import (
    Card,
    badge,
    clear_layout,
    fmt_time,
    info_grid,
    label,
    make_button,
)


class SyncPage(BasePage):
    def __init__(self, service: Any, main_window: Any):
        super().__init__(service, main_window)
        self.status: dict[str, Any] | None = None
        self._syncing = False
        self._build_shell()

    # ------------------------------------------------------------------ shell
    def _build_shell(self) -> None:
        self.body.setSpacing(14)

        self.status_card = Card(margins=(16, 14, 16, 14), spacing=8)
        self.status_wrap = QWidget()
        self.status_layout = QVBoxLayout(self.status_wrap)
        self.status_layout.setContentsMargins(0, 0, 0, 0)
        self.status_layout.setSpacing(8)
        self.status_card.box.addWidget(self.status_wrap)
        self.body.addWidget(self.status_card)

        self._build_config_card()
        self._build_action_card()
        self.body.addStretch(1)

    def _build_config_card(self) -> None:
        card = Card(margins=(16, 14, 16, 14), spacing=8)
        card.box.addWidget(label("Supabase 目录源配置", "h2"))
        card.box.addWidget(
            label(
                "通过 Supabase PostgREST 只读拉取 model_catalog 快照，仅在远端版本更高时覆盖内置目录。"
                "环境变量 SUPABASE_URL / SUPABASE_ANON_KEY 优先于本表单；Anon Key 仅保存在本机数据目录。",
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
        key_row.addWidget(label("Anon Key", "muted"))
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

    def _build_action_card(self) -> None:
        card = Card(margins=(16, 14, 16, 14), spacing=8)
        top = QHBoxLayout()
        top.setSpacing(8)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(label("目录同步与恢复", "h2"))
        col.addWidget(label("联网检查目录更新，失败不会影响本机已缓存的内置目录。", "small", wrap=True))
        top.addLayout(col, 1)
        self.sync_btn = make_button("立即同步目录", "primary", icon_name="sync")
        self.sync_btn.clicked.connect(lambda: self.sync_now())
        top.addWidget(self.sync_btn)
        self.reset_btn = make_button("恢复内置目录", "secondary", icon_name="refresh")
        self.reset_btn.clicked.connect(self.reset_remote_catalog)
        top.addWidget(self.reset_btn)
        card.box.addLayout(top)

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

    # ------------------------------------------------------------------ loading
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        if not self.loaded or self.stale:
            self.load()

    def refresh(self, force: bool = False) -> None:
        self.load(force=True)

    def load(self, force: bool = False) -> None:
        if self.loaded and not self.stale and not force:
            return
        token = self._next_token()

        def _work() -> dict[str, Any]:
            return {"status": self.service.sync_status(), "catalog": self.service.catalog_stats()}

        def _ok(result: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.status = result["status"]
            self.loaded = True
            self.stale = False
            self.apply_status(result["status"], result["catalog"])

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
        head.addWidget(
            badge("远程目录" if source == "remote" else "内置目录", "cyan" if source == "remote" else "gray")
        )
        if catalog.get("stale"):
            head.addWidget(badge(f"目录已过期（{catalog.get('age_days')} 天未更新）", "amber"))
        elif catalog.get("age_days") is not None:
            head.addWidget(badge(f"目录新鲜 · {catalog.get('age_days')} 天", "green"))
        self.status_layout.addLayout(head)

        last_sync = status.get("last_sync") or {}
        last_sync_text = (
            f"远端 v{last_sync.get('version')} · {fmt_time(last_sync.get('fetched_at'))} · "
            f"{last_sync.get('source') or '—'}"
            if last_sync
            else "尚未同步过远程目录"
        )
        config_state = "已配置" if status.get("configured") else "未配置"
        pairs = [
            (
                "本地目录版本",
                f"v{status.get('local_catalog_version', '—')} · {status.get('local_catalog_updated_at') or '—'}",
            ),
            ("Supabase 状态", config_state),
            ("当前目录来源", "远程快照" if source == "remote" else "内置目录"),
            ("同步表 / 记录", f"{status.get('table') or '—'} / {status.get('catalog_id') or '—'}"),
            ("最近同步", last_sync_text),
            ("远程缓存文件", "存在" if status.get("cache_present") else "无"),
            ("Supabase URL", str(status.get("url") or "（未设置）")),
            ("Anon Key", str(status.get("anon_key_masked") or "（未设置）")),
            ("模型数量", f"{catalog.get('total', 0)} 个 · {catalog.get('categories', 0)} 个品类"),
            ("目录更新时间", str(catalog.get("updated_at") or "—")),
        ]
        self.status_layout.addWidget(info_grid(pairs, columns=2))
        errors = [str(x) for x in (status.get("config_error"), status.get("last_error")) if x]
        for text in errors:
            self.status_layout.addWidget(label(f"! {text}", "error", wrap=True, selectable=True))

        # Populate config controls without overwriting the secret field.
        self.url_edit.setText(str(status.get("url") or ""))
        self.auto_check.setChecked(bool(status.get("auto_sync")))
        masked = str(status.get("anon_key_masked") or "")
        self.key_edit.clear()
        if masked:
            self.key_state.setText(f"已保存：{masked}")
            self.key_state.setStyleSheet("color: #8df0b8;")
            self.key_edit.setPlaceholderText("留空保持现有密钥不变")
        else:
            self.key_state.setText("未设置")
            self.key_state.setStyleSheet("color: #8b9bb0;")
            self.key_edit.setPlaceholderText("输入 Supabase anon key")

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
        token = self._next_token()

        def _work() -> dict[str, Any]:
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
                self.notify(message or "Supabase 未配置", "warn", 3600)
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
            "将删除本机远程目录缓存并重新加载内置模型目录（目录 v11）。\nSupabase 配置保持不变，之后可以再次点击同步。",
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
        return "\n".join(lines)
