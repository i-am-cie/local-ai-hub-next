"""Model catalog page: native search/filter list with detailed model inspector."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..base import BasePage
from ..widgets import (
    CATEGORY_LABEL,
    CATEGORY_TONE,
    TIER_LABEL,
    Card,
    FlowLayout,
    badge,
    category_label,
    chips,
    clear_layout,
    copy_to_clipboard,
    fit_meta,
    fmt_gb,
    fmt_num,
    label,
    make_button,
    runtime_label,
)

TIER_ORDER = ("easy", "balanced", "hard", "extreme")


class CatalogPage(BasePage):
    def __init__(self, service: Any, main_window: Any):
        super().__init__(service, main_window)
        self.data: dict[str, Any] | None = None
        self.models_by_id: dict[str, dict[str, Any]] = {}
        self._selected_id: str | None = None
        self._pending_model: str | None = None
        self._pending_tier: str | None = None
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(280)
        self._search_timer.timeout.connect(self._apply_filters)
        self._build_shell()

    # ------------------------------------------------------------------ shell
    def _build_shell(self) -> None:
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body.setContentsMargins(24, 16, 24, 20)
        self.body.setSpacing(12)

        filter_card = Card(margins=(14, 11, 14, 11), spacing=8)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索模型名称、ID、厂商或标签…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(lambda _="": self._search_timer.start())
        row.addWidget(self.search_edit, 2)

        self.category_combo = QComboBox()
        self.category_combo.addItem("全部品类", None)
        for key, name in CATEGORY_LABEL.items():
            self.category_combo.addItem(name, key)
        self.category_combo.currentIndexChanged.connect(lambda _=0: self._apply_filters())
        row.addWidget(self.category_combo, 1)

        self.runtime_combo = QComboBox()
        self.runtime_combo.addItem("全部运行时", None)
        for key in ("ollama", "llama.cpp", "comfyui", "python"):
            self.runtime_combo.addItem(runtime_label(key), key)
        self.runtime_combo.currentIndexChanged.connect(lambda _=0: self._apply_filters())
        row.addWidget(self.runtime_combo, 1)

        self.tier_combo = QComboBox()
        self.tier_combo.addItem("全部档位", None)
        for key in TIER_ORDER:
            self.tier_combo.addItem(TIER_LABEL[key][0], key)
        self.tier_combo.currentIndexChanged.connect(lambda _=0: self._apply_filters())
        row.addWidget(self.tier_combo, 1)

        self.installed_check = QCheckBox("仅已安装")
        self.installed_check.toggled.connect(lambda _=False: self._apply_filters())
        row.addWidget(self.installed_check)
        filter_card.box.addLayout(row)

        sub = QHBoxLayout()
        self.count_label = label("准备加载模型目录…", "small")
        sub.addWidget(self.count_label, 1)
        reset_btn = make_button("清空筛选", "ghost", size="xs")
        reset_btn.clicked.connect(self.reset_filters)
        sub.addWidget(reset_btn)
        filter_card.box.addLayout(sub)
        self.body.addWidget(filter_card)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        self.list_widget = QListWidget()
        self.list_widget.setMinimumWidth(360)
        self.list_widget.setMaximumWidth(460)
        self.list_widget.currentItemChanged.connect(self._on_select)
        self.list_widget.setWordWrap(True)
        splitter.addWidget(self.list_widget)

        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.detail_scroll.setStyleSheet("QScrollArea { background: transparent; }")
        self.detail_content = QWidget()
        self.detail_content.setStyleSheet("background: transparent;")
        self.detail_body = QVBoxLayout(self.detail_content)
        self.detail_body.setContentsMargins(4, 0, 10, 8)
        self.detail_body.setSpacing(12)
        self.detail_scroll.setWidget(self.detail_content)
        splitter.addWidget(self.detail_scroll)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([400, 780])
        splitter.setMinimumHeight(520)
        self.body.addWidget(splitter, 1)
        self._show_detail_placeholder("选择左侧模型查看硬件适配、本机状态与启动命令。")

    # ------------------------------------------------------------------ filter helpers
    @staticmethod
    def _combo_value(combo: QComboBox) -> str | None:
        value = combo.currentData()
        return str(value) if value else None

    def _current_filters(self) -> dict[str, Any]:
        return {
            "category": self._combo_value(self.category_combo),
            "runtime": self._combo_value(self.runtime_combo),
            "tier": self._combo_value(self.tier_combo),
            "query": self.search_edit.text().strip() or None,
            "installed_only": self.installed_check.isChecked(),
        }

    def _reset_filter_controls(self, silent: bool = True) -> None:
        widgets = (self.search_edit, self.category_combo, self.runtime_combo, self.tier_combo, self.installed_check)
        for widget in widgets:
            widget.blockSignals(silent)
        try:
            self.search_edit.clear()
            self.category_combo.setCurrentIndex(0)
            self.runtime_combo.setCurrentIndex(0)
            self.tier_combo.setCurrentIndex(0)
            self.installed_check.setChecked(False)
        finally:
            for widget in widgets:
                widget.blockSignals(False)

    def _select_combo_data(self, combo: QComboBox, value: str | None) -> None:
        idx = combo.findData(value)
        if idx >= 0:
            combo.blockSignals(True)
            combo.setCurrentIndex(idx)
            combo.blockSignals(False)

    def reset_filters(self) -> None:
        self._reset_filter_controls(silent=True)
        self._apply_filters()

    def _apply_filters(self) -> None:
        self._search_timer.stop()
        self.load(force=True)

    # ------------------------------------------------------------------ data
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        params = params or {}
        force = False
        if params.get("model"):
            self._pending_model = str(params["model"])
            self._reset_filter_controls(silent=True)
            force = True
        if params.get("tier"):
            tier = str(params["tier"])
            if tier in TIER_ORDER:
                self._pending_tier = tier
                self._select_combo_data(self.tier_combo, tier)
                force = True
        if not self.loaded or self.stale or force:
            self.load(force=force)
        elif params.get("model"):
            self._select_model(self._pending_model)

    def refresh(self, force: bool = False) -> None:
        self.load(force=True)

    def load(self, force: bool = False) -> None:
        if self.loaded and not self.stale and not force:
            return
        token = self._next_token()
        filters = self._current_filters()
        self.count_label.setText("正在加载模型目录…")

        def _work() -> dict[str, Any]:
            return self.service.list_models(
                category=filters["category"],
                query=filters["query"],
                runtime=filters["runtime"],
                tier=filters["tier"],
                installed_only=bool(filters["installed_only"]),
                limit=None,
            )

        def _ok(result: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.data = result
            self.loaded = True
            self.stale = False
            self.populate(result)

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.count_label.setText("模型目录加载失败")
            if self.loaded:
                self.notify(f"加载模型目录失败：{message}", "error", 3600)
            else:
                self._show_detail_error(message)

        self.run_async(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ list
    def populate(self, result: dict[str, Any]) -> None:
        models = result.get("models") or []
        self.models_by_id = {str(m.get("id")): m for m in models}
        self.count_label.setText(
            f"显示 {result.get('count', len(models))} / {result.get('total', len(models))} 个模型 · "
            f"目录 v{result.get('catalog_version', '—')} · 更新于 {result.get('catalog_updated_at') or '—'}"
        )
        target_id = self._pending_model or self._selected_id
        self._pending_model = None
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        target_row = -1
        for idx, model in enumerate(models):
            mid = str(model.get("id") or "")
            fit_label, _ = fit_meta(model.get("fit"))
            parts = [
                category_label(model.get("category"), short=True),
                runtime_label(model.get("runtime")),
                fmt_gb(model.get("size_gb"), 1),
                fit_label,
            ]
            if model.get("installed"):
                parts.append("已安装")
            if model.get("is_new"):
                parts.append("NEW")
            item = QListWidgetItem(f"{model.get('name') or mid}\n{' · '.join(parts)}")
            item.setData(Qt.ItemDataRole.UserRole, mid)
            item.setSizeHint(QSize(0, 58))
            item.setToolTip(str(model.get("description") or mid))
            self.list_widget.addItem(item)
            if mid == target_id:
                target_row = idx
        if models and target_row < 0:
            target_row = 0
        self.list_widget.blockSignals(False)
        if target_row >= 0:
            self.list_widget.setCurrentRow(target_row)
            self._on_select(self.list_widget.currentItem(), None)
        else:
            self._selected_id = None
            self._show_detail_placeholder("没有符合当前筛选条件的模型。")

    def _select_model(self, model_id: str | None) -> None:
        if not model_id or model_id not in self.models_by_id:
            return
        self.list_widget.blockSignals(True)
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == model_id:
                self.list_widget.setCurrentRow(row)
                break
        self.list_widget.blockSignals(False)
        self._selected_id = model_id
        self._render_detail(self.models_by_id[model_id])

    def _on_select(self, current: QListWidgetItem | None, previous: QListWidgetItem | None = None) -> None:
        if current is None:
            return
        mid = str(current.data(Qt.ItemDataRole.UserRole) or "")
        view = self.models_by_id.get(mid)
        if not view:
            return
        self._selected_id = mid
        self._render_detail(view)

    # ------------------------------------------------------------------ detail
    def _clear_detail(self) -> None:
        clear_layout(self.detail_body)

    def _show_detail_placeholder(self, message: str) -> None:
        self._clear_detail()
        card = Card(margins=(18, 18, 18, 18))
        card.box.addWidget(label(message, "muted", wrap=True))
        self.detail_body.addWidget(card)
        self.detail_body.addStretch(1)

    def _show_detail_error(self, message: str) -> None:
        self._clear_detail()
        card = Card(margins=(18, 18, 18, 18))
        card.box.addWidget(label("模型目录加载失败", "h2"))
        card.box.addWidget(label(message, "error", wrap=True, selectable=True))
        retry = make_button("重试", "secondary", size="sm")
        retry.clicked.connect(lambda: self.load(force=True))
        row = QHBoxLayout()
        row.addWidget(retry)
        row.addStretch(1)
        card.box.addLayout(row)
        self.detail_body.addWidget(card)
        self.detail_body.addStretch(1)

    def _render_detail(self, view: dict[str, Any]) -> None:
        self._clear_detail()
        fit = view.get("fit") or {}
        fit_label, fit_tone = fit_meta(fit)

        # Header
        header = Card(margins=(18, 15, 18, 15), spacing=7)
        title_row = QHBoxLayout()
        title_row.setSpacing(7)
        name_lbl = label(str(view.get("name") or view.get("id")), "h1")
        title_row.addWidget(name_lbl, 1)
        if view.get("is_new"):
            title_row.addWidget(badge("NEW", "lime"))
        title_row.addWidget(
            badge(
                category_label(view.get("category")),
                CATEGORY_TONE.get(str(view.get("category") or ""), "gray"),
            )
        )
        title_row.addWidget(badge(runtime_label(view.get("runtime")), "blue"))
        if view.get("installed"):
            title_row.addWidget(badge("本机已安装", "green"))
        title_row.addWidget(badge(fit_label, fit_tone))
        header.box.addLayout(title_row)
        meta = " · ".join(
            str(x)
            for x in (
                view.get("id"),
                view.get("vendor"),
                view.get("quant"),
                view.get("release"),
                f"License {view.get('license')}" if view.get("license") else "",
            )
            if x
        )
        header.box.addWidget(label(meta, "monoMuted", wrap=True, selectable=True))
        if view.get("description"):
            header.box.addWidget(label(str(view["description"]), "muted", wrap=True))
        highlights = [str(x) for x in (view.get("highlights") or []) if str(x).strip()]
        for text in highlights:
            header.box.addWidget(label(f"• {text}", "small", wrap=True))
        tags = [str(x) for x in (view.get("tags") or []) if str(x).strip()]
        if tags:
            header.box.addWidget(chips(tags, "gray"))
        self.detail_body.addWidget(header)

        # Fit card
        fit_card = Card(margins=(18, 14, 18, 14), spacing=8)
        fit_head = QHBoxLayout()
        fit_head.addWidget(label("硬件适配评估", "h2"), 1)
        fit_head.addWidget(badge(fit_label, fit_tone))
        fit_card.box.addLayout(fit_head)
        pairs = [
            ("工作集需求", fmt_gb(fit.get("required_gb"), 2)),
            ("可用内存预算", fmt_gb(fit.get("usable_memory_gb"), 2)),
            ("显存规划上限", fmt_gb(fit.get("vram_cap_gb"), 2)),
            ("显存预留", fmt_gb(fit.get("vram_reserved_gb"), 2)),
            ("内存卸载", fmt_gb(fit.get("ram_offload_gb"), 2)),
            ("SSD 流式", fmt_gb(fit.get("disk_stream_gb"), 2)),
            ("模型磁盘", f"{fit.get('disk_mount') or '—'} · 剩余 {fmt_gb(fit.get('disk_free_gb'), 1)}"),
            ("档位体积上限", fmt_gb(fit.get("tier_size_cap_gb"), 2)),
        ]
        grid_row = QHBoxLayout()
        grid_row.setSpacing(18)
        for idx in range(0, len(pairs), 4):
            col = QVBoxLayout()
            col.setSpacing(4)
            for key, value in pairs[idx : idx + 4]:
                line = QHBoxLayout()
                line.addWidget(label(key, "small"))
                line.addStretch(1)
                line.addWidget(label(value, "mono"))
                col.addLayout(line)
            grid_row.addLayout(col, 1)
        fit_card.box.addLayout(grid_row)

        by_tier = view.get("fit_by_tier") or {}
        if by_tier:
            tier_row = QWidget()
            tier_flow = FlowLayout(tier_row, margin=0, h_spacing=6, v_spacing=6)
            for tier_id in TIER_ORDER:
                if tier_id in by_tier:
                    tname = TIER_LABEL[tier_id][0]
                    t_label, t_tone = fit_meta(by_tier[tier_id])
                    tier_flow.addWidget(badge(f"{tname}：{t_label}", t_tone))
            fit_card.box.addWidget(tier_row)
        for reason in (fit.get("reasons") or [])[:4]:
            fit_card.box.addWidget(label(f"• {reason}", "small", wrap=True))
        for warning in (fit.get("warnings") or [])[:3]:
            fit_card.box.addWidget(label(f"! {warning}", "warn", wrap=True))
        below = [str(x) for x in (fit.get("below_min_requirements") or [])]
        if below:
            fit_card.box.addWidget(label("低于最低要求：" + "、".join(below), "error", wrap=True))
        self.detail_body.addWidget(fit_card)

        # Specs + local state side by side
        row = QHBoxLayout()
        row.setSpacing(12)

        spec_card = Card(margins=(16, 13, 16, 13), spacing=7)
        spec_card.box.addWidget(label("模型规格", "h2"))
        spec_pairs = [
            ("体积", fmt_gb(view.get("size_gb"), 2)),
            ("显存", f"{fmt_num(view.get('min_vram_gb'), 1)}–{fmt_num(view.get('recommended_vram_gb'), 1)} GB"),
            ("内存", f"{fmt_num(view.get('min_ram_gb'), 1)}–{fmt_num(view.get('recommended_ram_gb'), 1)} GB"),
            ("磁盘最低", fmt_gb(view.get("min_disk_gb"), 1)),
            ("质量评分", f"{fmt_num(view.get('quality_score'), 1)} / 10"),
            ("速度评分", f"{fmt_num(view.get('speed_score'), 1)} / 10"),
            ("可下载", "是" if view.get("downloadable") else "否（本机专属）"),
            ("适用范围", "、".join(TIER_LABEL.get(str(t), (str(t), ""))[0] for t in (view.get("tier_tags") or []))),
        ]
        for key, value in spec_pairs:
            line = QHBoxLayout()
            line.addWidget(label(key, "muted"))
            line.addStretch(1)
            line.addWidget(label(value, "mono"))
            spec_card.box.addLayout(line)
        source_url = str(view.get("source_url") or "")
        if source_url:
            url_row = QHBoxLayout()
            url_lbl = label(source_url, "monoMuted", wrap=True, selectable=True)
            url_row.addWidget(url_lbl, 1)
            copy_url = make_button("复制", "ghost", size="xs")
            copy_url.clicked.connect(lambda _=False, u=source_url: self._copy_url(u))
            url_row.addWidget(copy_url)
            open_url = make_button("打开", "ghost", size="xs", icon_name="external")
            open_url.clicked.connect(lambda _=False, u=source_url: QDesktopServices.openUrl(QUrl(u)))
            url_row.addWidget(open_url)
            spec_card.box.addLayout(url_row)
        row.addWidget(spec_card, 1)

        local_col = Card(margins=(16, 13, 16, 13), spacing=7)
        local_col.box.addWidget(label("本机状态", "h2"))
        local = view.get("local") or {}
        if local.get("installed"):
            local_col.box.addWidget(badge("已命中本机权重", "green"))
            local_col.box.addWidget(label(f"本机体积：{fmt_gb(local.get('size_gb'), 2)}", "mono"))
            paths = [str(p) for p in (local.get("paths") or [])]
            if paths:
                for path in paths[:6]:
                    local_col.box.addWidget(label(path, "monoMuted", wrap=True, selectable=True))
                if len(paths) > 6:
                    local_col.box.addWidget(label(f"… 另有 {len(paths) - 6} 个文件", "small"))
        else:
            local_col.box.addWidget(badge("未在本机命中", "gray"))
            text = (
                "本机尚未扫描或未匹配到该模型。"
                + (
                    "可在「本机扫描」配置目录并扫描；"
                    if view.get("downloadable")
                    else "该条目仅在本机命中对应权重时启用；"
                )
                + "启动命令会按未安装状态给出下载/部署提示。"
            )
            local_col.box.addWidget(label(text, "muted", wrap=True))
        if view.get("family_installed") and not view.get("installed"):
            local_col.box.addWidget(label("同一 family 的其他条目已在本机安装。", "small", wrap=True))
        local_col.box.addStretch(1)
        row.addWidget(local_col, 1)
        self.detail_body.addLayout(row)

        # Launch commands
        launch = [str(x) for x in (view.get("launch") or []) if str(x).strip()]
        launch_card = Card(margins=(16, 13, 16, 13), spacing=8)
        head = QHBoxLayout()
        head.addWidget(label("启动命令", "h2"), 1)
        if launch:
            copy_btn = make_button("复制命令", "primary", size="sm", icon_name="copy")
            copy_btn.clicked.connect(lambda: self._copy_launch(launch))
            head.addWidget(copy_btn)
        launch_card.box.addLayout(head)
        if launch:
            cmd = label("\n".join(launch), "mono", wrap=True, selectable=True)
            launch_card.box.addWidget(cmd)
        else:
            launch_card.box.addWidget(label("当前模型没有提供可复制的启动命令。", "muted"))
        self.detail_body.addWidget(launch_card)
        self.detail_body.addStretch(1)

    def _copy_launch(self, launch: list[str]) -> None:
        copy_to_clipboard("\n".join(launch) + "\n")
        self.notify("已复制启动命令", "success")

    def _copy_url(self, url: str) -> None:
        copy_to_clipboard(url)
        self.notify("已复制来源链接", "success")
