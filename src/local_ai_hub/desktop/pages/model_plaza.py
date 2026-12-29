"""Model catalog page: 47 curated models across text / image / video / 3D and official / community sources.

Simple mode collapses the professional filters to a minimal model list with a
single primary action per card (download-and-use / open-in-workbench); complex
mode keeps the full filter bar, community hub and secondary actions unchanged.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from ..dialogs import CommunityHubDialog, ModelDetailDialog
from ..hardware_advice import PersonalizedAdviceCard
from ..widgets import (
    RUNTIME_LABEL,
    Card,
    FlowLayout,
    ProgressBar,
    ResponsiveGrid,
    ScrollPage,
    badge,
    fit_meta,
    fmt_size,
    label,
    make_button,
    model_source_key,
    model_source_meta,
    pill_button,
)
from ..workers import run_task

CATEGORY_FILTERS = [
    ("all", "全部"),
    ("text", "文本生成"),
    ("image", "图像生成"),
    ("video", "视频生成"),
    ("3d", "3D 生成"),
]
RUNTIME_FILTERS = [("", "全部运行时"), ("ollama", "Ollama"), ("comfyui", "ComfyUI"), ("python", "Python 运行时")]
SOURCE_FILTERS = [("", "全部来源"), ("official", "官方模型"), ("community", "社区无审查")]

ACTIVE_DEPLOY_STATUSES = {"queued", "running"}


class CatalogPage(QWidget):
    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._token = 0
        self._loaded = False
        self._mode = "simple"
        self._category = "all"
        self._search = ""
        self._runtime = ""
        self._source = ""
        self._pick_only = False
        self._platforms: list[dict[str, Any]] = []
        self._deployments: list[dict[str, Any]] = []
        # Simple-mode per-card widget refs, keyed by model id.
        self._cards: dict[str, dict[str, Any]] = {}
        # Complex-mode deploy buttons keyed by model id.
        self._complex_deploy_buttons: dict[str, dict[str, Any]] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- simple-mode minimal header (title + count only) ----
        self.simple_bar = QWidget()
        sl = QHBoxLayout(self.simple_bar)
        sl.setContentsMargins(22, 14, 22, 6)
        sl.setSpacing(8)
        sl.addWidget(label("模型广场", "h2"))
        sl.addStretch(1)
        self.simple_count = label("共 0 个模型", "muted")
        sl.addWidget(self.simple_count)
        outer.addWidget(self.simple_bar)

        # ---- sticky filter toolbar (complex mode only) ----
        bar = QWidget()
        bar.setObjectName("pageRoot")
        self.bar = bar
        bl = QVBoxLayout(bar)
        bl.setContentsMargins(22, 14, 22, 6)
        bl.setSpacing(8)
        row1 = QHBoxLayout()
        row1.setSpacing(6)
        self._cat_buttons: dict[str, Any] = {}
        for cid, title in CATEGORY_FILTERS:
            b = pill_button(title)
            b.setProperty("cat", cid)
            b.setChecked(cid == "all")
            b.clicked.connect(lambda _=False, cid=cid: self._set_category(cid))
            row1.addWidget(b)
            self._cat_buttons[cid] = b
        row1.addStretch(1)
        self.community_btn = make_button("社区资源", "secondary", size="sm", icon_name="book")
        self.community_btn.setToolTip("国内外 AI 社区与国内镜像入口（2026-12 实地校验，共 11 个）")
        self.community_btn.clicked.connect(self._open_community_hub)
        row1.addWidget(self.community_btn)
        bl.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索模型名称、标签、描述…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMaximumWidth(320)
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(260)
        self._debounce.timeout.connect(self._apply_search)
        self.search_edit.textChanged.connect(lambda _: self._debounce.start())
        row2.addWidget(self.search_edit)

        self.runtime_combo = QComboBox()
        for value, text in RUNTIME_FILTERS:
            self.runtime_combo.addItem(text, value)
        self.runtime_combo.setFixedWidth(150)
        self.runtime_combo.currentIndexChanged.connect(self._runtime_changed)
        row2.addWidget(self.runtime_combo)

        self.source_combo = QComboBox()
        for value, text in SOURCE_FILTERS:
            self.source_combo.addItem(text, value)
        self.source_combo.setFixedWidth(160)
        self.source_combo.setToolTip("官方模型来自模型官方仓库；社区无审查模型为 abliterated 等社区变体，内容限制较少")
        self.source_combo.currentIndexChanged.connect(self._source_changed)
        row2.addWidget(self.source_combo)

        self.pick_combo = QComboBox()
        self.pick_combo.addItem("全部模型", False)
        self.pick_combo.addItem("只看社区口碑精选", True)
        self.pick_combo.setFixedWidth(170)
        self.pick_combo.setToolTip(
            "按 2026-12 国内外社区调研（Apidog、Locul、InsiderLLM、Pinggy、魔搭、AtomGit、"
            "OpenCSG 等）筛选出的口碑精选模型"
        )
        self.pick_combo.currentIndexChanged.connect(self._pick_changed)
        row2.addWidget(self.pick_combo)
        row2.addStretch(1)
        self.count_label = label("共 0 个模型", "muted")
        row2.addWidget(self.count_label)
        bl.addLayout(row2)
        outer.addWidget(bar)

        self.scroll = ScrollPage(margins=(22, 8, 22, 28))
        outer.addWidget(self.scroll, 1)

        # Simple-mode deployment progress poller (no full-page rebuild on tick).
        self._poll = QTimer(self)
        self._poll.setInterval(1500)
        self._poll.timeout.connect(self._poll_deployments)
        self._poll_busy = False

    # ------------------------------------------------------------------ mode
    def _current_mode(self) -> str:
        try:
            return str(self.container.settings.get().get("mode") or "simple")
        except Exception:  # noqa: BLE001
            return "simple"

    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self._mode = self._current_mode()
        if self._mode == "simple":
            self._poll.start()
        else:
            self._poll.stop()
        self.reload(quiet=self._loaded, refresh_hw=True)

    def on_hide(self) -> None:
        self._poll.stop()

    def refresh(self, force: bool = False) -> None:
        self.reload(quiet=True, refresh_hw=True)

    # ------------------------------------------------------------------ filters
    def _set_category(self, category: str) -> None:
        self._category = category
        for cid, b in self._cat_buttons.items():
            b.setChecked(cid == category)
        self.reload(quiet=True)

    def _apply_search(self) -> None:
        self._search = self.search_edit.text().strip()
        self.reload(quiet=True)

    def _runtime_changed(self) -> None:
        self._runtime = str(self.runtime_combo.currentData() or "")
        self.reload(quiet=True)

    def _source_changed(self) -> None:
        self._source = str(self.source_combo.currentData() or "")
        self.reload(quiet=True)

    def _pick_changed(self) -> None:
        self._pick_only = bool(self.pick_combo.currentData())
        self.reload(quiet=True)

    def reload(self, quiet: bool = False, refresh_hw: bool = False) -> None:
        self._mode = self._current_mode()
        self._token += 1
        token = self._token
        if not quiet or not self._loaded:
            self.scroll.loading("正在加载模型目录…")
        category = None if self._category == "all" else self._category
        runtime = self._runtime or None
        query = self._search or None
        source_type = self._source or None

        def _ok(payload: Any) -> None:
            if token != self._token:
                return
            self._loaded = True
            self._render(payload)

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.scroll.error(message, retry=lambda: self.reload(quiet=False))

        run_task(
            lambda: self.container.catalog_payload(
                category=category,
                query=query,
                runtime=runtime,
                source_type=source_type,
                refresh_hw=refresh_hw,
            ),
            on_ok=_ok,
            on_err=_err,
        )

    # ------------------------------------------------------------------ deployment state
    def _is_installed(self, model_id: str) -> bool:
        try:
            return self.container.store.get_model(f"managed:{model_id}") is not None
        except Exception:  # noqa: BLE001
            return False

    def _active_deployment(self, model_id: str) -> dict[str, Any] | None:
        for dep in self._deployments:
            if str(dep.get("model_id") or "") == model_id and dep.get("status") in ACTIVE_DEPLOY_STATUSES:
                return dep
        return None

    @staticmethod
    def _stage_detail(dep: dict[str, Any]) -> str:
        stages = dep.get("stages") or []
        current = dep.get("current_stage")
        stage = next((s for s in stages if isinstance(s, dict) and s.get("id") == current), None)
        return str((stage or {}).get("detail") or "")

    def _poll_deployments(self) -> None:
        if self._poll_busy:
            return
        self._poll_busy = True

        def _ok(deps: Any) -> None:
            self._poll_busy = False
            self._deployments = [d for d in (deps or []) if isinstance(d, dict)]
            if self._mode == "simple":
                self._refresh_card_states()
            else:
                self._refresh_complex_card_states()

        def _err(_message: str) -> None:
            self._poll_busy = False

        run_task(lambda: self.container.engine.list_deployments(limit=50), on_ok=_ok, on_err=_err)

    def _sync_complex_deploy_button(self, model_id: str) -> None:
        entry = self._complex_deploy_buttons.get(model_id)
        if not entry:
            return
        btn = entry.get("button")
        usable = bool(entry.get("usable", True))
        if btn is None:
            return
        dep = self._active_deployment(model_id)
        if dep is not None:
            status = str(dep.get("status") or "")
            btn.setText("排队中…" if status == "queued" else "部署中…")
            btn.setEnabled(False)
            stage = self._stage_detail(dep)
            btn.setToolTip(stage or "部署任务正在进行，可在「部署」页查看进度")
            return
        if self._is_installed(model_id):
            btn.setText("重新部署")
            btn.setEnabled(True)
            btn.setToolTip("该模型已安装；点击可重新部署并覆盖现有安装")
            return
        btn.setText("一键部署")
        btn.setEnabled(usable)
        btn.setToolTip("" if usable else "当前硬件不满足这个模型的最低需求，可先看详情或降低量化需求")

    def _refresh_complex_card_states(self) -> None:
        for model_id in list(self._complex_deploy_buttons):
            self._sync_complex_deploy_button(model_id)

    # ------------------------------------------------------------------ render
    def _render(self, payload: dict[str, Any]) -> None:
        self._platforms = [p for p in (payload.get("community_platforms") or []) if isinstance(p, dict)]
        if self._platforms:
            self.community_btn.setText(f"社区资源 · {len(self._platforms)}")
        all_models = payload.get("models") or []
        models = all_models
        if self._pick_only:
            models = [m for m in all_models if m.get("community_pick")]
        total = len(models)
        tier = payload.get("hardware_tier_label", "")
        advice = payload.get("personalized") or {}
        advice = advice if isinstance(advice, dict) else {}
        if self._mode == "simple":
            self.bar.setVisible(False)
            self.simple_bar.setVisible(True)
            self.simple_count.setText(f"共 {total} 个模型")
            self._render_simple(models, tier, advice)
            return

        self.bar.setVisible(True)
        self.simple_bar.setVisible(False)
        if self._pick_only:
            self.count_label.setText(f"共 {total} 个口碑精选 · {tier}")
        else:
            picks = sum(1 for m in all_models if m.get("community_pick"))
            self.count_label.setText(f"共 {total} 个模型 · 口碑精选 {picks} · {tier}")
        self.scroll.clear()
        if advice:
            self.scroll.body.addWidget(PersonalizedAdviceCard(advice, simple=self._mode == "simple", compact=True))
        summary = str(payload.get("selection_summary") or "")
        if summary and not self._pick_only:
            sc = Card(flat=True, margins=(14, 10, 14, 10), spacing=5)
            srow = QHBoxLayout()
            srow.setSpacing(8)
            srow.addWidget(badge("社区口碑 · 2026-12", "blue"))
            checked = str(payload.get("research_checked_at") or "")
            if checked:
                srow.addWidget(label(f"调研日期 {checked}", "small"))
            srow.addStretch(1)
            sc.layout.addLayout(srow)
            sc.layout.addWidget(label(summary, "muted", wrap=True))
            self.scroll.body.addWidget(sc)
        if not models:
            self.scroll.empty("没有匹配的模型", "调整搜索关键词或筛选条件后再试。")
            self.scroll.add_stretch()
            return
        # 2 columns on desktop windows; drops to 1 column when two cards would not fit.
        self._complex_deploy_buttons = {}
        cards = [self._model_card(model) for model in models]
        self._cards_grid = ResponsiveGrid(cards, max_cols=2, min_col_width=420, spacing=12, col_options=(2, 1))
        self.scroll.body.addWidget(self._cards_grid)
        self.scroll.add_stretch()
        self._poll_deployments()

    # ------------------------------------------------------------- simple mode
    def _render_simple(self, models: list[dict[str, Any]], tier: str, advice: dict[str, Any] | None = None) -> None:
        self._cards = {}
        self.scroll.clear()
        if advice:
            self.scroll.body.addWidget(PersonalizedAdviceCard(advice, simple=True))
        if not models:
            self.scroll.empty("暂无可下载的模型", "稍后刷新再试，或在专业模式下查看完整目录。")
            self.scroll.add_stretch()
            return
        cards = [self._simple_card(model) for model in models]
        self._cards_grid = ResponsiveGrid(cards, max_cols=2, min_col_width=420, spacing=12, col_options=(2, 1))
        self.scroll.body.addWidget(self._cards_grid)
        self.scroll.add_stretch()
        # Pull the latest deployment snapshot so active downloads show progress at once.
        self._poll_deployments()

    def _simple_card(self, model: dict[str, Any]) -> Card:
        model_id = str(model.get("id") or "")
        card = Card(margins=(16, 13, 16, 13), spacing=7)
        fit = model.get("fit") or {}
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label(str(model.get("name") or model_id), "h2"))
        f_label, f_tone = fit_meta(fit)
        top.addWidget(badge(f_label, f_tone))
        src_label, src_tone = model_source_meta(model)
        top.addWidget(badge(src_label, src_tone))
        top.addStretch(1)
        card.layout.addLayout(top)

        meta = (
            f"{model.get('vendor') or '—'} · {model.get('params_b') or '—'}B · "
            f"{model.get('quant') or '—'} · {fmt_size(model.get('size_gb'))}"
        )
        card.layout.addWidget(label(meta, "muted"))

        desc = label(str(model.get("description") or ""), "muted", wrap=True)
        desc.setMinimumHeight(36)
        card.layout.addWidget(desc)
        if model_source_key(model) == "community":
            card.layout.addWidget(label("⚠ 社区无审查模型：内容限制较少，请遵守适用法律法规。", "warn", wrap=True))

        card.layout.addStretch(1)
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        runtime = str(model.get("runtime") or "")
        bottom.addWidget(badge(RUNTIME_LABEL.get(runtime, runtime or "—"), "gray"))
        if model.get("support_level") == "ready":
            bottom.addWidget(badge("稳定可用", "green"))
        else:
            bottom.addWidget(badge("实验性", "amber"))
        bottom.addStretch(1)
        action_btn = make_button("下载并使用", "primary", size="sm")
        bottom.addWidget(action_btn)
        card.layout.addLayout(bottom)

        progress_row = QHBoxLayout()
        progress_row.setSpacing(8)
        bar = ProgressBar(0, "blue")
        progress_row.addWidget(bar, 1)
        progress_label = label("", "small")
        progress_row.addWidget(progress_label)
        progress_row_widget = QWidget()
        progress_row_widget.setLayout(progress_row)
        progress_row_widget.setVisible(False)
        card.layout.addWidget(progress_row_widget)

        refs: dict[str, Any] = {
            "button": action_btn,
            "progress_bar": bar,
            "progress_label": progress_label,
            "progress_row": progress_row_widget,
            "model": model,
        }
        self._cards[model_id] = refs
        self._update_simple_card(refs)
        return card

    def _update_simple_card(self, refs: dict[str, Any]) -> None:
        model = refs["model"]
        model_id = str(model.get("id") or "")
        btn = refs["button"]
        progress_row = refs["progress_row"]
        bar = refs["progress_bar"]
        progress_label = refs["progress_label"]

        dep = self._active_deployment(model_id)
        if dep is not None:
            pct = int(dep.get("progress") or 0)
            speed = str(dep.get("speed_label") or dep.get("speed") or "").strip()
            detail = self._stage_detail(dep)
            parts = [f"下载中 {pct}%"]
            if speed:
                parts.append(speed)
            elif detail:
                parts.append(detail[:120])
            btn.setEnabled(False)
            btn.setText("下载中…")
            bar.set_value(pct)
            progress_label.setText(" · ".join(parts))
            progress_row.setVisible(True)
            return

        installed = self._is_installed(model_id)
        progress_row.setVisible(False)
        try:
            if btn.receivers(btn.clicked) > 0:
                btn.clicked.disconnect()
        except (TypeError, RuntimeError):
            pass
        if installed:
            btn.setEnabled(True)
            btn.setText("打开使用")
            btn.clicked.connect(lambda _=False, m=model: self._open_in_workbench(m))
        else:
            btn.setEnabled(True)
            btn.setText("下载并使用")
            btn.clicked.connect(lambda _=False, mid=model_id: self.ctx.confirm_deploy(mid))

    def _refresh_card_states(self) -> None:
        for refs in self._cards.values():
            self._update_simple_card(refs)

    def _open_in_workbench(self, model: dict[str, Any]) -> None:
        model_id = str(model.get("id") or "")
        self.ctx.navigate("workbench", {"model_uid": f"managed:{model_id}"})

    # ------------------------------------------------------------- complex mode
    def _model_card(self, model: dict[str, Any]) -> Card:
        card = Card(margins=(16, 13, 16, 13), spacing=7)
        fit = model.get("fit") or {}
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label(str(model.get("name") or model.get("id")), "h2"))
        f_label, f_tone = fit_meta(fit)
        top.addWidget(badge(f_label, f_tone))
        src_label, src_tone = model_source_meta(model)
        top.addWidget(badge(src_label, src_tone))
        top.addStretch(1)
        card.layout.addLayout(top)

        meta = (
            f"{model.get('vendor') or '—'} · {model.get('params_b') or '—'}B · "
            f"{model.get('quant') or '—'} · {fmt_size(model.get('size_gb'))}"
        )
        card.layout.addWidget(label(meta, "muted"))

        desc = label(str(model.get("description") or ""), "muted", wrap=True)
        desc.setMinimumHeight(36)
        card.layout.addWidget(desc)
        if model_source_key(model) == "community":
            card.layout.addWidget(label("⚠ 社区无审查模型：内容限制较少，请遵守适用法律法规。", "warn", wrap=True))

        tags = model.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        if tags:
            tag_host = QWidget()
            tag_row = FlowLayout(tag_host, margin=0, h_spacing=5, v_spacing=5)
            for tag in list(tags)[:4]:
                tag_row.addWidget(badge(str(tag), "gray"))
            card.layout.addWidget(tag_host)

        warnings = fit.get("warnings") or []
        if warnings:
            card.layout.addWidget(label(f"⚠ {warnings[0]}", "warn", wrap=True))

        card.layout.addStretch(1)
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        runtime = str(model.get("runtime") or "")
        bottom.addWidget(badge(RUNTIME_LABEL.get(runtime, runtime or "—"), "gray"))
        if model.get("support_level") == "ready":
            bottom.addWidget(badge("稳定可用", "green"))
        else:
            bottom.addWidget(badge("实验性", "amber"))
        if not fit.get("usable", True):
            bottom.addWidget(badge("硬件不满足", "red"))
        model_id = str(model.get("id") or "")
        if self._is_installed(model_id):
            bottom.addWidget(badge("已安装", "green"))
        active_dep = self._active_deployment(model_id)
        if active_dep is not None:
            bottom.addWidget(badge("部署中" if active_dep.get("status") != "queued" else "排队中", "amber"))
        bottom.addStretch(1)
        detail_btn = make_button("详情", "ghost", size="sm")
        detail_btn.clicked.connect(lambda _=False, m=model: self._open_detail(m))
        bottom.addWidget(detail_btn)
        deploy_btn = make_button("一键部署", "primary", size="sm")
        deploy_btn.clicked.connect(lambda _=False, mid=model_id: self.ctx.confirm_deploy(mid))
        self._complex_deploy_buttons[model_id] = {
            "button": deploy_btn,
            "usable": bool(fit.get("usable", True)),
        }
        self._sync_complex_deploy_button(model_id)
        bottom.addWidget(deploy_btn)
        card.layout.addLayout(bottom)
        return card

    def _open_community_hub(self) -> None:
        dlg = CommunityHubDialog(self._platforms, parent=self)
        dlg.exec()

    def _open_detail(self, model: dict[str, Any]) -> None:
        model_id = str(model.get("id") or "")
        try:
            deployed = self.container.store.get_model(f"managed:{model_id}")
        except Exception:  # noqa: BLE001
            deployed = None
        dlg = ModelDetailDialog(
            self.container,
            model,
            model.get("fit"),
            deployed,
            on_deploy=self.ctx.confirm_deploy,
            parent=self,
        )
        dlg.exec()
