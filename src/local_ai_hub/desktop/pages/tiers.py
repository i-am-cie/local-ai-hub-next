"""Four-tier planning page: per-tier category plans and launch commands."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from ..base import BasePage
from ..hardware_advice import PersonalizedAdviceCard
from ..theme import COLORS, tier_color
from ..widgets import (
    Card,
    ProgressBar,
    StatCard,
    badge,
    category_label,
    copy_to_clipboard,
    fit_meta,
    fmt_gb,
    fmt_num,
    label,
    make_button,
    section_header,
)

TIER_TONES = {"easy": "cyan", "balanced": "lime", "hard": "amber", "extreme": "rose"}

#: Human wording for the machine ``pressure_basis`` key (never show "tier_budget" on screen).
PRESSURE_BASIS_LABELS = {
    "tier_budget": "按当前档位的显存 / 内存预算上限估算",
}


def pressure_basis_text(value: Any) -> str:
    key = str(value or "tier_budget").strip()
    return PRESSURE_BASIS_LABELS.get(key, PRESSURE_BASIS_LABELS["tier_budget"])


class TiersPage(BasePage):
    def __init__(self, service: Any, main_window: Any):
        super().__init__(service, main_window)
        self.data: dict[str, Any] | None = None
        self.active_tier = "balanced"
        self._pending_tier: str | None = None
        self.strategy = "balanced"
        self._strategy_info: list[dict[str, Any]] = []
        try:
            payload = self.service.recommendation_strategies()
            self._strategy_info = list(payload.get("strategies") or [])
            self.strategy = str(payload.get("default") or "balanced")
        except Exception:  # noqa: BLE001 - older / stub service fallback
            self._strategy_info = [
                {"id": "balanced", "name": "均衡模式", "description": "按硬件适配与模型质量综合评分"}
            ]

    def on_show(self, params: dict[str, Any] | None = None) -> None:
        params = params or {}
        if params.get("tier"):
            self._pending_tier = str(params["tier"])
        if not self.loaded or self.stale:
            self.load()
            return
        if self._pending_tier:
            self._apply_pending_tier()

    def refresh(self, force: bool = False) -> None:
        self.load(force=True)

    def load(self, force: bool = False) -> None:
        if self.loaded and not self.stale and not force:
            return
        token = self._next_token()
        if not self.loaded:
            self.loading("正在根据硬件画像计算四档位方案…")

        def _work() -> dict[str, Any]:
            return self.service.tiers(strategy=self.strategy)

        def _ok(data: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.data = data
            self.loaded = True
            self.stale = False
            tiers = data.get("tiers") or []
            ids = [str(p.get("tier", {}).get("id")) for p in tiers]
            if self._pending_tier and self._pending_tier in ids:
                self.active_tier = self._pending_tier
            elif not getattr(self, "_user_selected_tier", False):
                recommended = str(data.get("recommended_tier") or "")
                if recommended in ids:
                    self.active_tier = recommended
            self._pending_tier = None
            if ids and self.active_tier not in ids:
                self.active_tier = "balanced" if "balanced" in ids else ids[0]
            self.rebuild()

        def _err(message: str) -> None:
            if token != self._token:
                return
            if self.loaded:
                self.notify(f"刷新方案失败：{message}", "error", 3600)
            else:
                self.error(message, retry=self.refresh)

        self.run_async(_work, on_ok=_ok, on_err=_err)

    def _apply_pending_tier(self) -> None:
        target = self._pending_tier
        self._pending_tier = None
        if target:
            self.set_active_tier(target)

    def set_active_tier(self, tier_id: str) -> None:
        plans = (self.data or {}).get("tiers") or []
        ids = [str(p.get("tier", {}).get("id")) for p in plans]
        if tier_id not in ids:
            return
        self.active_tier = tier_id
        self._user_selected_tier = True
        self.rebuild()

    def current_plan(self) -> dict[str, Any] | None:
        plans = (self.data or {}).get("tiers") or []
        for plan in plans:
            if str(plan.get("tier", {}).get("id")) == self.active_tier:
                return plan
        return plans[-1] if plans else None

    # ------------------------------------------------------------------ render
    def rebuild(self) -> None:
        self.clear()
        plans = (self.data or {}).get("tiers") or []
        if not plans:
            self.empty("暂无档位方案", "请刷新或检查模型目录与 tiers.json 配置。")
            return
        self._build_tabs(plans)
        advice = (self.data or {}).get("personalized") or {}
        if isinstance(advice, dict) and advice:
            self.body.addWidget(
                section_header(
                    "为你的硬件推荐",
                    "先看按你的实际显卡/显存/内存/CPU 生成的个性化建议；下方四档位模板继续保留用于对比与一键部署",
                )
            )
            self.body.addWidget(PersonalizedAdviceCard(advice, simple=False, compact=True))
        plan = self.current_plan()
        if plan is None:
            return
        self._build_banner(plan)
        self._build_summary(plan)
        self._build_budget_basis(plan)
        self._build_categories(plan)
        roster = plan.get("all_local_roster") or []
        if roster:
            self._build_roster(roster, float(plan.get("all_local_total_gb") or 0))

    def on_theme_changed(self) -> None:
        """Re-render tier content (inline tier accents are theme dependent)."""

        if getattr(self, "data", None):
            self.rebuild()

    def _build_tabs(self, plans: list[dict[str, Any]]) -> None:
        row = QHBoxLayout()
        row.setSpacing(8)
        for plan in plans:
            tier = plan.get("tier") or {}
            tid = str(tier.get("id") or "")
            color = tier_color(str(tier.get("color") or COLORS["accent"]))
            btn = _tier_tab_button(f"● {tier.get('name', tid)}", tid == self.active_tier, color)
            btn.clicked.connect(lambda _=False, t=tid: self.set_active_tier(t))
            row.addWidget(btn)
        row.addStretch(1)
        if self._strategy_info:
            row.addWidget(label("推荐策略", "small"))
            combo = QComboBox()
            combo.setFixedWidth(156)
            for item in self._strategy_info:
                combo.addItem(str(item.get("name") or item.get("id")), str(item.get("id")))
            idx = combo.findData(self.strategy)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            current_desc = next(
                (str(i.get("description") or "") for i in self._strategy_info if i.get("id") == self.strategy), ""
            )
            combo.setToolTip(current_desc)
            combo.currentIndexChanged.connect(self._strategy_changed)
            row.addWidget(combo)
        self.body.addLayout(row)

    def _strategy_changed(self, _index: int) -> None:
        combo = self.sender()
        if not isinstance(combo, QComboBox):
            return
        chosen = str(combo.currentData() or "balanced")
        if chosen == self.strategy:
            return
        self.strategy = chosen
        desc = next((str(i.get("description") or "") for i in self._strategy_info if i.get("id") == chosen), "")
        if desc:
            combo.setToolTip(desc)
        self.load(force=True)

    def _build_banner(self, plan: dict[str, Any]) -> None:
        tier = plan.get("tier") or {}
        summary = plan.get("summary") or {}
        color = tier_color(str(tier.get("color") or COLORS["accent"]))
        card = Card(margins=(20, 16, 20, 16), spacing=8)
        top = QHBoxLayout()
        top.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(4)
        english = str(tier.get("english") or tier.get("id") or "").upper()
        eyebrow = f"{english} · {tier.get('latency') or '—'}"
        left.addWidget(label(eyebrow, "eyebrow"))
        title_row = QHBoxLayout()
        title_row.setSpacing(12)
        name = label(str(tier.get("name") or ""), "h1")
        name.setStyleSheet(f"color: {color};")
        title_row.addWidget(name)
        if tier.get("may_write_disk"):
            title_row.addWidget(badge("可能写入磁盘", "rose" if str(tier.get("id")) == "extreme" else "amber"))
        elif tier.get("memory_offload"):
            title_row.addWidget(badge("内存卸载 · 不写盘", "cyan"))
        if int(summary.get("bold_attempt_count") or 0) > 0:
            title_row.addWidget(badge("大胆尝试 · 显存不足可能无法运行", "amber"))
        tag = label(str(tier.get("tagline") or ""), "h2", wrap=True)
        title_row.addWidget(tag, 1)
        left.addLayout(title_row)
        if tier.get("description"):
            left.addWidget(label(str(tier["description"]), "muted", wrap=True))
        if tier.get("strategy"):
            left.addWidget(label(f"策略：{tier['strategy']}", "small", wrap=True))
        resource_note = str(summary.get("resource_note") or "")
        if resource_note:
            left.addWidget(
                label(
                    resource_note,
                    "warn" if tier.get("may_write_disk") else "small",
                    wrap=True,
                )
            )
        rec_strategy = plan.get("recommendation_strategy") or {}
        if rec_strategy:
            left.addWidget(
                label(
                    f"推荐策略 · {rec_strategy.get('name', rec_strategy.get('id', ''))}："
                    f"{rec_strategy.get('description', '')}",
                    "small",
                    wrap=True,
                )
            )
        top.addLayout(left, 1)

        pressure_col = QVBoxLayout()
        pressure_col.setSpacing(4)
        pressure_col.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        pressure_col.addWidget(label("档位固有压力", "small"))
        pct = int(summary.get("pressure_percent") or tier.get("pressure_percent") or 0)
        pval = label(f"{pct}%", "kpiValue")
        pval.setAlignment(Qt.AlignmentFlag.AlignRight)
        pressure_col.addWidget(pval)
        bar = ProgressBar(pct, TIER_TONES.get(str(tier.get("id")), "lime"))
        bar.setFixedWidth(150)
        pressure_col.addWidget(bar)
        top.addLayout(pressure_col)
        card.box.addLayout(top)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        deploy_btn = make_button("一键部署本档", "primary", size="sm")
        deploy_btn.clicked.connect(self.deploy_active_tier)
        actions.addWidget(deploy_btn)
        copy_btn = make_button("复制本档全部命令", "secondary", size="sm", icon_name="copy")
        copy_btn.clicked.connect(self.copy_tier_commands)
        actions.addWidget(copy_btn)
        open_models = make_button("在模型目录中查看本档", "ghost", size="sm")
        open_models.clicked.connect(lambda: self.main.navigate("catalog", {"tier": self.active_tier}))
        actions.addWidget(open_models)
        actions.addStretch(1)
        if summary.get("has_disk_streaming"):
            actions.addWidget(badge("当前含磁盘流式模型", "purple"))
        card.box.addLayout(actions)
        self.body.addWidget(card)

    def _build_summary(self, plan: dict[str, Any]) -> None:
        tier = plan.get("tier") or {}
        summary = plan.get("summary") or {}
        color = tier_color(str(tier.get("color") or COLORS["accent"]))
        covered = int(summary.get("covered_categories") or 0)
        total_cats = int(summary.get("category_count") or 0)
        cover_foot = "全部品类均已覆盖" if covered >= total_cats else "以当前硬件预算为准的设计取舍"
        row = QHBoxLayout()
        row.setSpacing(12)
        cards = [
            StatCard("品类覆盖", f"{covered}/{total_cats}", cover_foot, accent=color),
            StatCard("本机就绪", str(summary.get("local_ready_count") or 0), "直接复用已扫描命中的本机模型"),
            StatCard(
                "当前可运行",
                f"{summary.get('current_runnable_categories', covered)}/{covered}",
                "按当前空闲显存与可用内存实测",
                accent=COLORS["green"] if summary.get("current_needs_release_categories", 0) == 0 else COLORS["amber"],
            ),
            StatCard("方案体积", fmt_gb(summary.get("total_model_size_gb"), 2), "装机后模型占用的估算体积"),
            StatCard(
                "待下载",
                fmt_gb(summary.get("estimated_download_gb"), 2),
                "已计入 1.05 磁盘冗余系数",
                accent=COLORS["cyan"],
            ),
            StatCard(
                "档位固有压力",
                f"{summary.get('pressure_percent', 0)}%",
                pressure_basis_text(summary.get("pressure_basis")),
            ),
        ]
        for c in cards:
            row.addWidget(c, 1)
        self.body.addLayout(row)

    def _build_budget_basis(self, plan: dict[str, Any]) -> None:
        summary = plan.get("summary") or {}
        disk = summary.get("disk_budget") or {}
        basis = summary.get("planning_basis") or {}
        ref = plan.get("reference_machine") or {}
        profile = plan.get("hardware_profile") or {}

        row = QHBoxLayout()
        row.setSpacing(12)

        disk_card = Card(margins=(16, 12, 16, 12), spacing=7)
        head = QHBoxLayout()
        head.addWidget(label("磁盘预算", "h2"))
        head.addStretch(1)
        if disk.get("disk_known"):
            head.addWidget(
                badge(
                    "空间充足" if disk.get("sufficient") else "空间不足", "green" if disk.get("sufficient") else "red"
                )
            )
        else:
            head.addWidget(badge("容量未知", "gray"))
        disk_card.box.addLayout(head)
        if disk.get("disk_known"):
            disk_card.box.addWidget(
                label(
                    f"目标盘剩余 {fmt_gb(disk.get('disk_free_gb'))} · "
                    f"预计下载 {fmt_gb(disk.get('estimated_download_gb'))}",
                    "mono",
                    wrap=True,
                )
            )
            disk_card.box.addWidget(
                label(
                    f"页面文件 {fmt_gb(disk.get('pagefile_gb'))} · 合计需求 {fmt_gb(disk.get('required_total_gb'))} · "
                    f"余量 {fmt_gb(disk.get('headroom_gb'))}",
                    "small",
                    wrap=True,
                )
            )
        else:
            disk_card.box.addWidget(label("未能读取目标盘剩余容量：跳过磁盘容量限制判断。", "muted", wrap=True))
        row.addWidget(disk_card, 1)

        basis_card = Card(margins=(16, 12, 16, 12), spacing=7)
        basis_card.box.addWidget(label("规划依据", "h2"))
        basis_card.box.addWidget(
            label(
                f"内存按 {fmt_gb(basis.get('ram_planning_gb'))} 规划 · "
                f"当前可用 {fmt_gb(basis.get('ram_available_gb'))}",
                "mono",
                wrap=True,
            )
        )
        advice = plan.get("personalized") or (self.data or {}).get("personalized") or {}
        if isinstance(advice, dict) and advice.get("detected_line"):
            basis_card.box.addWidget(
                label(
                    f"{advice.get('detected_line')} · 四档模板参考机 {ref.get('vram_gb', '—')} GB / "
                    f"{ref.get('ram_gb', '—')} GB（仅兼容旧入口，个性化建议以上方卡片为准）",
                    "small",
                    wrap=True,
                )
            )
        else:
            basis_card.box.addWidget(
                label(
                    f"参考机 {ref.get('vram_gb', '—')} GB 显存 / {ref.get('ram_gb', '—')} GB 内存 · "
                    f"本机 {profile.get('label') or '—'}",
                    "small",
                    wrap=True,
                )
            )
        note = "；".join(str(x) for x in (basis.get("ram_note"), basis.get("disk_note")) if x)
        if note:
            basis_card.box.addWidget(label(note, "small", wrap=True))
        row.addWidget(basis_card, 1)
        self.body.addLayout(row)

    def _build_categories(self, plan: dict[str, Any]) -> None:
        categories = plan.get("categories") or []
        self.body.addWidget(
            section_header(
                "逐品类模型方案",
                "每个品类展示首选模型、备选与最接近的不可用候选，并给出可直接复制的启动命令",
            )
        )
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        deployable_ids: set[str] = set()
        lifecycle = getattr(self.main, "lifecycle", None)
        if lifecycle is not None:
            try:
                deployable_ids = {str(m.get("id")) for m in lifecycle.catalog.models()}
            except Exception:  # noqa: BLE001
                deployable_ids = set()
        deploy_model = getattr(self.main, "confirm_deploy", None)
        for idx, cat in enumerate(categories):
            card = CategoryPlanCard(
                cat,
                self._open_model,
                self.notify,
                deploy_model=deploy_model,
                deployable_ids=deployable_ids,
            )
            grid.addWidget(card, idx // 2, idx % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.body.addLayout(grid)

    def _build_roster(self, roster: list[dict[str, Any]], total_gb: float) -> None:
        self.body.addWidget(
            section_header(
                "本机全资产上阵清单", f"榨干档会纳入已命中的全部本机模型，共 {len(roster)} 项 · {fmt_gb(total_gb)}"
            )
        )
        card = Card(margins=(14, 10, 14, 10), spacing=7)
        for entry in roster:
            model = entry.get("model") or {}
            fit_label, tone = fit_meta(entry.get("fit"))
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(badge(str(entry.get("category_name") or ""), "gray"))
            row.addWidget(label(str(model.get("name") or model.get("id")), "h3"), 1)
            size = entry.get("local_size_gb")
            if size is not None:
                row.addWidget(label(fmt_gb(size, 2), "monoMuted"))
            row.addWidget(badge(fit_label, tone))
            card.box.addLayout(row)
        self.body.addWidget(card)

    def _open_model(self, model_id: str) -> None:
        self.main.navigate("catalog", {"model": model_id})

    def deploy_active_tier(self) -> None:
        cb = getattr(self.main, "confirm_deploy_tier", None)
        if not callable(cb):
            return
        plan = self.current_plan()
        try:
            cb(self.active_tier, strategy=self.strategy, plan=plan)
        except TypeError:
            # Stub / legacy callbacks that only accept the tier id.
            cb(self.active_tier)

    def copy_tier_commands(self) -> None:
        plan = self.current_plan()
        if not plan:
            return
        lines: list[str] = []
        for cat in plan.get("categories") or []:
            primary = cat.get("primary") or {}
            model = primary.get("model") or {}
            launch = primary.get("launch") or []
            if not launch:
                continue
            lines.append(f"# {cat.get('name') or cat.get('category')} · {model.get('name') or model.get('id')}")
            lines.extend(str(x) for x in launch)
            lines.append("")
        text = "\n".join(lines).strip()
        if not text:
            self.notify("当前档位没有可复制的启动命令", "warn")
            return
        copy_to_clipboard(text + "\n")
        self.notify("已复制本档全部启动命令", "success")


def _tier_tab_button(text: str, active: bool, color: str) -> Any:
    """Create a tier tab button with its tier color when active."""

    btn = make_button(text, "secondary")
    btn.setProperty("tierTab", "true")
    btn.setCheckable(True)
    btn.setChecked(active)
    if active:
        btn.setStyleSheet(
            f"QPushButton {{ background: {color}; border: 1px solid {color}; color: {COLORS['on_tier']}; "
            f"border-radius: 15px; padding: 6px 14px; font-weight: 700; }}"
        )
    return btn


class CategoryPlanCard(Card):
    def __init__(
        self,
        cat: dict[str, Any],
        open_model,
        notify,
        deploy_model=None,
        deployable_ids: set[str] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent, margins=(16, 16, 16, 16), spacing=8)
        self._deploy_model = deploy_model
        self._deployable_ids = set(deployable_ids or ())
        head = QHBoxLayout()
        head.setSpacing(8)
        name = str(cat.get("name") or cat.get("category") or "")
        name_en = str(cat.get("name_en") or "")
        title = f"{name}  ·  {name_en}" if name_en else name
        head.addWidget(label(title, "h2"), 1)
        # Chinese category name instead of the raw key (text / image / …).
        cat_key = str(cat.get("category") or "").strip()
        if cat_key:
            head.addWidget(badge(category_label(cat_key, short=True), "gray"))
        self.box.addLayout(head)
        if cat.get("description"):
            self.box.addWidget(label(str(cat["description"]), "small", wrap=True))

        primary = cat.get("primary")
        if primary:
            self._build_primary(primary, open_model, notify)
        else:
            note = str(cat.get("note") or "当前档位暂无可选模型")
            note_label = label(note, "warn", wrap=True)
            self.box.addWidget(note_label)
            nearest = cat.get("nearest_unusable") or []
            for cand in nearest[:2]:
                model = cand.get("model") or {}
                fit_label, tone = fit_meta(cand.get("fit"))
                row = QHBoxLayout()
                row.addWidget(label(f"最接近：{model.get('name') or model.get('id')}", "muted"), 1)
                row.addWidget(badge(fit_label, tone))
                self.box.addLayout(row)
                reasons = (cand.get("fit") or {}).get("reasons") or []
                if reasons:
                    self.box.addWidget(label(f"  · {reasons[0]}", "small", wrap=True))
        alternatives = cat.get("alternatives") or []
        if primary and alternatives:
            names = []
            for alt in alternatives[:2]:
                m = alt.get("model") or {}
                fl, _ = fit_meta(alt.get("fit"))
                names.append(f"{m.get('name') or m.get('id')}（{fl}）")
            self.box.addWidget(label("备选：" + " · ".join(names), "small", wrap=True))

    def _build_primary(self, primary: dict[str, Any], open_model, notify) -> None:
        model = primary.get("model") or {}
        fit = primary.get("fit") or {}
        fit_label, fit_tone = fit_meta(fit)
        box = Card(object_name="cardFlat", margins=(12, 10, 12, 10), spacing=6)
        head = QHBoxLayout()
        head.setSpacing(7)
        head.addWidget(label(str(model.get("name") or model.get("id")), "h3"), 1)
        if primary.get("installed"):
            head.addWidget(badge("本机已安装", "green"))
        elif primary.get("downloadable") is False:
            head.addWidget(badge("本机专属", "purple"))
        else:
            head.addWidget(badge("待下载", "gray"))
        head.addWidget(badge(fit_label, fit_tone))
        box.box.addLayout(head)

        meta_parts = [
            str(model.get("vendor") or ""),
            str(model.get("quant") or ""),
            str(model.get("release") or ""),
            fmt_gb(model.get("size_gb"), 2),
        ]
        box.box.addWidget(label(" · ".join(p for p in meta_parts if p), "monoMuted", wrap=True))
        generation_summary = str(model.get("generation_summary") or "").strip()
        if generation_summary:
            box.box.addWidget(label(f"生成特点：{generation_summary}", "small", wrap=True))
        scores = (
            f"质量 {fmt_num(model.get('quality_score'), 1)}/10 · 速度 {fmt_num(model.get('speed_score'), 1)}/10 · "
            f"显存需求 {fmt_num(model.get('min_vram_gb'), 1)}–{fmt_num(model.get('recommended_vram_gb'), 1)} GB"
        )
        rec_score = primary.get("recommendation_score")
        if isinstance(rec_score, dict) and rec_score.get("score") is not None:
            scores += f" · 策略评分 {fmt_num(rec_score.get('score'), 1)}"
        box.box.addWidget(label(scores, "small", wrap=True))
        current_row = QHBoxLayout()
        current_row.setSpacing(6)
        current_row.addWidget(badge(f"理论 {fit_label}", fit_tone))
        cur_status = str(fit.get("current_status") or "blocked")
        cur_tone = (
            "green" if cur_status == "runnable" else ("amber" if cur_status in {"needs_release", "unknown"} else "red")
        )
        cur_label = str(fit.get("current_status_label") or "当前不可运行")
        current_row.addWidget(badge(cur_label, cur_tone))
        current_row.addStretch(1)
        box.box.addLayout(current_row)
        required = float(fit.get("required_gb") or 0.0)
        cur_vram_avail = float(fit.get("current_vram_available_gb") or 0.0)
        cur_ram_avail = float(fit.get("current_ram_available_gb") or 0.0)
        if fit.get("current_status") == "unknown":
            unknown_detail = (
                "当前可用显存：未知 · 当前可用内存：未知" if not fit.get("cpu_only") else "当前可用内存：未知"
            )
            reason = str(fit.get("current_unknown_reason") or "未返回实时数据")
            current_detail = f"{unknown_detail} · 原因：{reason}"
        elif fit.get("cpu_only"):
            current_detail = (
                f"预计内存工作集 {required:g} GB · 当前可用内存 {cur_ram_avail:g} GB · "
                f"总内存 {fmt_num(fit.get('current_ram_total_gb'), 1)} GB"
            )
            if float(fit.get("current_gap_gb") or 0) > 0:
                current_detail += f" · 内存缺口 {fmt_num(fit.get('current_gap_gb'), 1)} GB"
        else:
            current_detail = (
                f"预计显存工作集 {required:g} GB · 当前空闲显存 {fmt_num(cur_vram_avail, 1)} GB "
                f"(总 {fmt_num(fit.get('current_vram_total_gb'), 1)} GB)"
            )
            gap = float(fit.get("current_gap_gb") or 0)
            if gap > 0:
                current_detail += f" · 缺口约 {fmt_num(gap, 1)} GB"
        box.box.addWidget(label(current_detail, "monoMuted", wrap=True))
        cur_hint = str(fit.get("current_hint") or "")
        if cur_hint:
            box.box.addWidget(label(f"! {cur_hint}", "warn", wrap=True))

        reasons = fit.get("reasons") or []
        for reason in reasons[:2]:
            box.box.addWidget(label(f"• {reason}", "small", wrap=True))
        warnings = fit.get("warnings") or []
        for warning in warnings[:1]:
            box.box.addWidget(label(f"! {warning}", "warn", wrap=True))

        launch = [str(x) for x in (primary.get("launch") or []) if str(x).strip()]
        if launch:
            code = label("\n".join(launch[:3]) + ("\n…" if len(launch) > 3 else ""), "mono", wrap=True, selectable=True)
            code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            box.box.addWidget(code)
        actions = QHBoxLayout()
        actions.addWidget(
            label(
                f"本机体积 {fmt_gb(primary.get('local_size_gb'), 2)}" if primary.get("local_size_gb") else "", "small"
            )
        )
        actions.addStretch(1)
        if launch:

            def _copy(commands: list[str] = launch, callback=notify) -> None:
                copy_to_clipboard("\n".join(commands) + "\n")
                callback("已复制启动命令", "success")

            copy_btn = make_button("复制命令", "secondary", size="xs", icon_name="copy")
            copy_btn.clicked.connect(_copy)
            actions.addWidget(copy_btn)
        view_btn = make_button("查看模型 →", "ghost", size="xs")
        mid = str(model.get("id") or "")
        view_btn.clicked.connect(lambda _=False, m=mid: open_model(m))
        actions.addWidget(view_btn)
        if self._deploy_model is not None and mid in self._deployable_ids:
            deploy_btn = make_button("一键部署", "primary", size="xs")
            deploy_btn.clicked.connect(lambda _=False, m=mid: self._deploy_model(m))
            actions.addWidget(deploy_btn)
        box.box.addLayout(actions)
        self.box.addWidget(box)
