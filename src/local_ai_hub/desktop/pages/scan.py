"""Local scan page: roots configuration, scan trigger and matched inventory."""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..base import BasePage
from ..theme import COLORS
from ..widgets import (
    Card,
    StatCard,
    badge,
    category_label,
    clean_inline,
    clear_layout,
    fmt_duration,
    fmt_gb,
    fmt_time,
    label,
    make_button,
    section_header,
)


class ScanPage(BasePage):
    def __init__(self, service: Any, main_window: Any):
        super().__init__(service, main_window)
        self.inventory: dict[str, Any] | None = None
        self.roots: dict[str, Any] | None = None
        self._scanning = False
        self._build_shell()

    # ------------------------------------------------------------------ persistent shell
    def _build_shell(self) -> None:
        self._build_scan_card()
        self.stats_row = QHBoxLayout()
        self.stats_row.setSpacing(12)
        self.stat_items = StatCard("扫描模型单元", "—")
        self.stat_size = StatCard("本机模型体积", "—")
        self.stat_matched = StatCard("命中目录模型", "—", accent=COLORS["accent"])
        self.stat_time = StatCard("最近扫描", "—")
        for card in (self.stat_items, self.stat_size, self.stat_matched, self.stat_time):
            self.stats_row.addWidget(card, 1)
        self.body.addLayout(self.stats_row)
        self.notice_label = label("", "muted", wrap=True)
        self.body.addWidget(self.notice_label)
        self._build_roots_card()
        self.installed_wrap = QWidget()
        self.installed_layout = QVBoxLayout(self.installed_wrap)
        self.installed_layout.setContentsMargins(0, 0, 0, 0)
        self.installed_layout.setSpacing(12)
        self.body.addWidget(self.installed_wrap)
        self.unmatched_wrap = QWidget()
        self.unmatched_layout = QVBoxLayout(self.unmatched_wrap)
        self.unmatched_layout.setContentsMargins(0, 0, 0, 0)
        self.unmatched_layout.setSpacing(12)
        self.body.addWidget(self.unmatched_wrap)
        self.body.addStretch(1)

    def _build_scan_card(self) -> None:
        card = Card(margins=(16, 13, 16, 13), spacing=8)
        row = QHBoxLayout()
        row.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(label("检测本机模型资产", "h2"))
        col.addWidget(
            label(
                "扫描 ComfyUI、Ollama、HuggingFace、llama.cpp 与本地目录；只看文件名和体积，不会读取模型内容。",
                "small",
                wrap=True,
            )
        )
        row.addLayout(col, 1)
        self.scan_status = label("", "small")
        row.addWidget(self.scan_status)
        self.scan_btn = make_button("扫描本机", "primary", icon_name="refresh")
        self.scan_btn.clicked.connect(lambda: self.start_scan())
        row.addWidget(self.scan_btn)
        card.box.addLayout(row)
        self.body.addWidget(card)

    def _build_roots_card(self) -> None:
        card = Card(margins=(16, 13, 16, 13), spacing=8)
        card.box.addWidget(label("模型与工具目录配置", "h2"))
        card.box.addWidget(
            label(
                "写入 local_overrides.json 并热重载。支持 ~ 路径；环境变量 LAH_MODEL_ROOTS / COMFYUI_DIR / "
                "LLAMA_CPP_DIR / LAH_TOOLS_ROOT 的优先级高于此处设置。",
                "small",
                wrap=True,
            )
        )
        roots_head = QHBoxLayout()
        roots_head.addWidget(label("模型根目录（每行一个）", "muted"))
        roots_head.addStretch(1)
        add_btn = make_button("＋ 添加目录…", "ghost", size="xs", icon_name="folder")
        add_btn.clicked.connect(self._add_model_root)
        roots_head.addWidget(add_btn)
        card.box.addLayout(roots_head)
        self.roots_edit = QPlainTextEdit()
        self.roots_edit.setPlaceholderText("例如：<ComfyUI 目录>\\models 或 ~/.ollama/models")
        self.roots_edit.setFixedHeight(74)
        card.box.addWidget(self.roots_edit)

        path_grid = QVBoxLayout()
        path_grid.setSpacing(6)
        self.comfyui_edit = self._path_row(path_grid, "ComfyUI 根目录", "例如：<用户目录>\\ComfyUI")
        self.llama_edit = self._path_row(path_grid, "llama.cpp 目录", "例如：<用户目录>\\llama.cpp")
        self.tools_edit = self._path_row(path_grid, "工具根目录", "例如：<用户目录>\\AI 工具（可留空）")
        card.box.addLayout(path_grid)

        self.roots_note = label("", "small", wrap=True, selectable=True)
        card.box.addWidget(self.roots_note)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.save_scan_btn = make_button("保存并重扫", "primary", size="sm", icon_name="check")
        self.save_scan_btn.clicked.connect(lambda: self.save_roots(rescan=True))
        actions.addWidget(self.save_scan_btn)
        self.save_only_btn = make_button("仅保存配置", "secondary", size="sm")
        self.save_only_btn.clicked.connect(lambda: self.save_roots(rescan=False))
        actions.addWidget(self.save_only_btn)
        actions.addStretch(1)
        self.config_file_label = label("", "small", wrap=True, selectable=True)
        actions.addWidget(self.config_file_label, 1)
        card.box.addLayout(actions)
        self.body.addWidget(card)

    def _path_row(self, layout: QVBoxLayout, title: str, placeholder: str) -> QLineEdit:
        row = QHBoxLayout()
        row.setSpacing(8)
        lbl = label(title, "muted")
        lbl.setFixedWidth(118)
        row.addWidget(lbl)
        edit = QLineEdit()
        edit.setPlaceholderText(placeholder)
        row.addWidget(edit, 1)
        browse = make_button("浏览…", "secondary", size="sm", icon_name="folder")
        browse.clicked.connect(lambda: self._browse_into(edit, title))
        row.addWidget(browse)
        layout.addLayout(row)
        return edit

    # ------------------------------------------------------------------ data loading
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        if not self.loaded or self.stale:
            self.load()

    def refresh(self, force: bool = False) -> None:
        self.load(force=True)

    def load(self, force: bool = False) -> None:
        if self.loaded and not self.stale and not force:
            return
        token = self._next_token()
        self.scan_status.setText("正在读取上次扫描结果…")

        def _work() -> dict[str, Any]:
            return {
                "inventory": self.service.local_inventory(),
                "roots": self.service.roots_status(),
            }

        def _ok(result: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.inventory = result["inventory"]
            self.roots = result["roots"]
            self.loaded = True
            self.stale = False
            self.apply_roots(self.roots)
            self.rebuild()

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.scan_status.setText("读取扫描状态失败")
            self.notify(f"读取本机扫描状态失败：{message}", "error", 3600)
            if not self.loaded:
                self.notice_label.setText(f"读取扫描状态失败：{message}")

        self.run_async(_work, on_ok=_ok, on_err=_err)

    def apply_roots(self, roots: dict[str, Any]) -> None:
        self.roots_edit.setPlainText("\n".join(str(x) for x in (roots.get("model_roots") or [])))
        self.comfyui_edit.setText(str(roots.get("comfyui_dir") or ""))
        self.llama_edit.setText(str(roots.get("llama_cpp_dir") or ""))
        self.tools_edit.setText(str(roots.get("tools_root") or ""))
        parts = [f"生效根目录 {len(roots.get('effective_roots') or [])} 个"]
        env_locks = roots.get("env_locks") or []
        if env_locks:
            parts.append("环境变量锁定：" + " / ".join(str(x) for x in env_locks))
        if roots.get("config_error"):
            parts.append("配置错误：" + str(roots["config_error"]))
        self.roots_note.setText(" · ".join(parts))
        self.roots_note.setProperty("role", "warn" if env_locks or roots.get("config_error") else "small")
        self.roots_note.style().unpolish(self.roots_note)
        self.roots_note.style().polish(self.roots_note)
        self.config_file_label.setText(f"配置文件：{roots.get('config_file') or '—'}")

    def rebuild(self) -> None:
        inv = self.inventory or {}
        never = bool(inv.get("never_scanned"))
        installed = inv.get("installed_models") or []
        count = int(inv.get("count") or 0)
        total_gb = float(inv.get("total_size_gb") or 0.0)
        self.stat_items.set_data(str(count), f"扫描根目录 {len(inv.get('roots') or [])} 个")
        self.stat_size.set_data(fmt_gb(total_gb), "仅统计已发现的模型资产")
        self.stat_matched.set_data(str(len(installed)), "按目录 local_match 特征自动命中")
        self.stat_time.set_data(
            fmt_time(inv.get("scanned_at")),
            "尚未扫描" if never else f"耗时 {fmt_duration(inv.get('duration_ms'))}",
        )
        status_text = "空闲" if not self._scanning else "扫描中…"
        self.scan_status.setText(status_text)

        notices: list[str] = []
        if never:
            notices.append(
                "尚未扫描本机：点击右上角「扫描本机」开始检测本机模型。"
                "（本页「扫描模型单元」统计核心扫描器按目录发现的模型文件；「模型库」页的「本机已接入」是自动发现并登记的条目，两处口径不同。）"
            )
        if inv.get("truncated"):
            reason = inv.get("truncated_reason") or "达到上限"
            notices.append(f"扫描结果被截断（{reason}），可能未覆盖全部模型。")
        for err in inv.get("errors") or []:
            notices.append(f"错误：{err}")
        if notices:
            self.notice_label.setText("\n".join(notices))
            self.notice_label.setProperty("role", "warn")
        else:
            self.notice_label.setText("")
        self.notice_label.style().unpolish(self.notice_label)
        self.notice_label.style().polish(self.notice_label)
        self._render_installed(installed, never)
        self._render_unmatched(inv, never)

    def _render_installed(self, installed: list[dict[str, Any]], never: bool) -> None:
        clear_layout(self.installed_layout)
        self.installed_layout.addWidget(
            section_header("已匹配的本机模型", f"命中 {len(installed)} 个目录条目；可直接在四档位方案中复用")
        )
        if not installed:
            box = Card(object_name="cardFlat", margins=(14, 12, 14, 12))
            box.box.addWidget(
                label(
                    "尚未命中任何目录条目。"
                    + (
                        "请先执行一次本机扫描。"
                        if never
                        else "确认模型目录已加入上方根目录，或在 local_overrides.json 配置 local_match。"
                    ),
                    "muted",
                    wrap=True,
                )
            )
            self.installed_layout.addWidget(box)
            return
        for item in installed:
            mid = str(item.get("model_id") or item.get("id") or "")
            card = Card(object_name="cardFlat", margins=(14, 10, 14, 10), spacing=5)
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(label(str(item.get("model_name") or mid), "h3"), 1)
            if item.get("local_size_gb") is not None:
                row.addWidget(badge(f"本机 {fmt_gb(item.get('local_size_gb'), 2)}", "lime"))
            view_btn = make_button("查看模型 →", "ghost", size="xs")
            view_btn.clicked.connect(lambda _=False, m=mid: self.main.navigate("catalog", {"model": m}))
            row.addWidget(view_btn)
            card.box.addLayout(row)
            paths = [str(p) for p in (item.get("paths") or item.get("matched_files") or [])]
            for path in paths[:3]:
                card.box.addWidget(label(path, "monoMuted", wrap=True, selectable=True))
            if len(paths) > 3:
                card.box.addWidget(label(f"… 另有 {len(paths) - 3} 个命中文件", "small"))
            self.installed_layout.addWidget(card)

    def _render_unmatched(self, inv: dict[str, Any], never: bool) -> None:
        clear_layout(self.unmatched_layout)
        unmatched = inv.get("unmatched") or []
        total_unmatched = int(inv.get("unmatched_count") or len(unmatched))
        self.unmatched_layout.addWidget(
            section_header(
                "未归类的本机资产",
                f"共 {total_unmatched} 项（最多展示前 50 个扫描单元），仍计入本机模型总体积，便于确认是否有漏配条目",
            )
        )
        if not unmatched:
            box = Card(object_name="cardFlat", margins=(14, 12, 14, 12))
            box.box.addWidget(
                label(
                    "没有未归类资产。" if not never else "扫描后这里会列出未命中目录条目的本机权重与组件。",
                    "muted",
                    wrap=True,
                )
            )
            self.unmatched_layout.addWidget(box)
            return
        table = QTableWidget(len(unmatched), 4)
        table.setHorizontalHeaderLabels(["名称", "类型", "体积", "路径"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(True)
        table.setMaximumHeight(340)
        table.setMinimumHeight(180)
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for row, item in enumerate(unmatched):
            values = [
                clean_inline(item.get("name") or "—"),
                category_label(item.get("category")),
                fmt_gb(item.get("size_gb"), 2),
                str(item.get("path") or ""),
            ]
            for col, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                table.setItem(row, col, cell)
        self.unmatched_layout.addWidget(table)

    # ------------------------------------------------------------------ actions
    def _add_model_root(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择模型根目录")
        if path:
            existing = self.roots_edit.toPlainText().strip()
            self.roots_edit.setPlainText((existing + "\n" if existing else "") + path)

    def _browse_into(self, edit: QLineEdit, title: str) -> None:
        start = edit.text().strip() or ""
        path = QFileDialog.getExistingDirectory(self, f"选择{title}", start)
        if path:
            edit.setText(path)

    def _collect_roots_payload(self) -> dict[str, Any]:
        model_roots = [line.strip() for line in self.roots_edit.toPlainText().splitlines() if line.strip()]
        return {
            "model_roots": model_roots,
            "comfyui_dir": self.comfyui_edit.text().strip(),
            "llama_cpp_dir": self.llama_edit.text().strip(),
            "tools_root": self.tools_edit.text().strip(),
        }

    def save_roots(self, rescan: bool = True) -> None:
        payload = self._collect_roots_payload()
        button = self.save_scan_btn if rescan else self.save_only_btn
        combined_token = self._next_token()

        def _work() -> dict[str, Any]:
            return self.service.update_roots_config(rescan=rescan, **payload)

        def _ok(_status: dict[str, Any]) -> None:
            if combined_token != self._token:
                return
            self.notify("目录配置已保存并完成重扫" if rescan else "目录配置已保存", "success")
            self.main.data_changed("dashboard", "tiers", "catalog")
            self.loaded = False
            self.load(force=True)

        def _err(message: str) -> None:
            if combined_token != self._token:
                return
            self.notify(f"保存目录配置失败：{message}", "error", 4200)

        self.run_async(
            _work,
            on_ok=_ok,
            on_err=_err,
            button=button,
            busy_text="保存并重扫…" if rescan else "保存中…",
        )

    def start_scan(self) -> None:
        if self._scanning:
            return
        self._scanning = True
        self.scan_status.setText("扫描中…")
        token = self._next_token()

        def _work() -> dict[str, Any]:
            return self.service.scan_local()

        def _ok(inventory: dict[str, Any]) -> None:
            self._scanning = False
            if token != self._token:
                return
            self.inventory = inventory
            try:
                self.roots = self.service.roots_status()
                self.apply_roots(self.roots)
            except Exception:  # noqa: BLE001 - scan result is still usable
                pass
            self.loaded = True
            self.stale = False
            self.rebuild()
            self.main.data_changed("dashboard", "tiers", "catalog")
            hit_count = len(inventory.get("installed_models") or [])
            self.notify(
                f"扫描完成：{inventory.get('count', 0)} 个单元 · 命中 {hit_count} 个目录模型",
                "success",
                3000,
            )

        def _err(message: str) -> None:
            self._scanning = False
            if token != self._token:
                return
            self.scan_status.setText("扫描失败")
            self.notify(f"扫描失败：{message}", "error", 4200)

        self.run_async(_work, on_ok=_ok, on_err=_err, button=self.scan_btn, busy_text="扫描中…")
