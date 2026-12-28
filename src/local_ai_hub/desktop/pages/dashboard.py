"""Dashboard page: hardware hero, four-tier overview, local assets and new models."""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from ..base import BasePage
from ..hardware_advice import PersonalizedAdviceCard
from ..theme import COLORS, tier_color
from ..widgets import (
    AdaptiveRow,
    Card,
    FlowLayout,
    ProgressBar,
    ResponsiveGrid,
    RingMeter,
    StatCard,
    badge,
    category_label,
    fit_meta,
    fmt_gb,
    fmt_num,
    fmt_time,
    label,
    make_button,
    section_header,
)
from ..workers import run_task

TIER_TONE = {"easy": "cyan", "balanced": "lime", "hard": "amber", "extreme": "rose"}


class TierSummaryCard(QFrame):
    def __init__(self, tier: dict[str, Any], on_open, on_deploy=None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("tierCard")
        self.setSizePolicy(self.sizePolicy().horizontalPolicy(), self.sizePolicy().verticalPolicy())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(8)
        color = tier_color(str(tier.get("color") or COLORS["accent"]))
        line = QFrame()
        line.setFixedSize(36, 3)
        line.setStyleSheet(f"background: {color}; border: none; border-radius: 1px;")
        lay.addWidget(line, 0, Qt.AlignmentFlag.AlignLeft)

        head = QHBoxLayout()
        head.setSpacing(8)
        name = label(str(tier.get("name") or tier.get("id") or ""), "h2")
        name.setStyleSheet("font-size: 20px; font-weight: 600;")
        head.addWidget(name)
        if tier.get("may_write_disk"):
            head.addWidget(badge("可能写入磁盘", "rose" if str(tier.get("id")) == "extreme" else "amber"))
        elif tier.get("memory_offload"):
            head.addWidget(badge("内存卸载 · 不写盘", "cyan"))
        head.addStretch(1)
        lay.addLayout(head)

        tagline = label(str(tier.get("tagline") or ""), "muted", wrap=True)
        tagline.setMinimumHeight(36)
        lay.addWidget(tagline)

        pressure = int(tier.get("pressure_percent") or 0)
        bar = ProgressBar(pressure, TIER_TONE.get(str(tier.get("id")), "lime"))
        lay.addWidget(bar)
        meta = QHBoxLayout()
        meta.addWidget(label(f"覆盖 {tier.get('covered_categories', 0)}/{tier.get('category_count', 0)} 类", "small"))
        meta.addStretch(1)
        cur_ready = tier.get("current_runnable_categories")
        if cur_ready is not None:
            meta.addWidget(
                label(f"当前可运行 {cur_ready}/{tier.get('covered_categories', 0)}", "small"),
            )
            meta.addStretch(1)
        meta.addWidget(label(f"本机就绪 {tier.get('local_ready_count', 0)} 项", "small"))
        lay.addLayout(meta)

        # Latency estimate gets its own full-width line so narrow four-column cards never wrap word-by-word.
        latency = label(str(tier.get("latency") or "—"), "small", wrap=True)
        latency.setMinimumWidth(120)
        lay.addWidget(latency)
        foot = QHBoxLayout()
        foot.addStretch(1)
        if on_deploy is not None:
            deploy_btn = make_button("一键部署", "primary", size="xs")
            deploy_btn.clicked.connect(on_deploy)
            foot.addWidget(deploy_btn, 0, Qt.AlignmentFlag.AlignBottom)
        open_btn = make_button("查看方案 →", "ghost", size="xs")
        open_btn.setStyleSheet(f"color: {color}; font-weight: 700;")
        open_btn.clicked.connect(on_open)
        foot.addWidget(open_btn, 0, Qt.AlignmentFlag.AlignBottom)
        lay.addLayout(foot)


class DashboardPage(BasePage):
    LIVE_INTERVAL_MS = 2000

    def __init__(self, service: Any, main_window: Any):
        super().__init__(service, main_window)
        self.data: dict[str, Any] | None = None
        self._vram_ring: RingMeter | None = None
        self._ram_ring: RingMeter | None = None
        self._live_label: Any = None
        self._live_busy = False
        self._live_token = 0
        self._live_timer = QTimer(self)
        self._live_timer.setInterval(self.LIVE_INTERVAL_MS)
        self._live_timer.timeout.connect(self._poll_live)

    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self._live_timer.start()
        self.load()

    def on_hide(self) -> None:
        self._live_timer.stop()
        self._live_token += 1

    def refresh(self, force: bool = False) -> None:
        self.load(force=True)

    def load(self, force: bool = False) -> None:
        if self.loaded and not self.stale and not force:
            return
        token = self._next_token()
        if not self.loaded:
            self.loading("正在探测硬件并生成四档位方案…")

        def _work() -> dict[str, Any]:
            return self.service.dashboard(refresh=force)

        def _ok(data: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.data = data
            self.loaded = True
            self.stale = False
            self.rebuild()
            # Pull fresh VRAM/RAM counters right away instead of waiting a tick.
            self._poll_live()

        def _err(message: str) -> None:
            if token != self._token:
                return
            if self.loaded:
                self.notify(f"刷新失败：{message}", "error", 3600)
            else:
                self.error(message, retry=self.refresh)

        self.run_async(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------ live metrics
    def _poll_live(self) -> None:
        """Background poll of live VRAM / RAM / GPU telemetry (every 2s)."""

        if self._live_busy or not self.loaded:
            return
        self._live_busy = True
        self._live_token += 1
        token = self._live_token

        def _work() -> dict[str, Any]:
            return self.service.live_hardware()

        run_task(
            _work,
            on_ok=lambda metrics: self._finish_live(token, metrics),
            on_err=lambda _message: self._finish_live_error(token),
        )

    def _finish_live(self, token: int, metrics: dict[str, Any]) -> None:
        self._live_busy = False
        if token != self._live_token or not self.loaded:
            return
        self._apply_live_metrics(metrics)

    def _finish_live_error(self, _token: int) -> None:
        self._live_busy = False
        # Live polling is best-effort; the last known numbers stay on screen.

    def _apply_live_metrics(self, metrics: dict[str, Any]) -> None:
        data: dict[str, Any] = self.data if isinstance(self.data, dict) else {}
        raw_hw = data.get("hardware")
        hw: dict[str, Any] = raw_hw if isinstance(raw_hw, dict) else {}
        raw_mem = metrics.get("memory")
        mem: dict[str, Any] = raw_mem if isinstance(raw_mem, dict) else {}
        raw_gpu = metrics.get("gpu")
        gpu: dict[str, Any] | None = raw_gpu if isinstance(raw_gpu, dict) else None
        if mem and float(mem.get("total_gb") or 0) > 0:
            hw["memory"] = dict(mem)
            if self._ram_ring is not None:
                total_ram = float(mem.get("total_gb") or 0)
                avail_ram = float(mem.get("available_gb") or 0)
                used_pct = float(mem.get("used_percent") or 0)
                self._ram_ring.set_data(f"{total_ram:.1f}G", f"空闲 {avail_ram:.1f}G", used_pct)
        if gpu and self._vram_ring is not None:
            total_vram = float(gpu.get("vram_total_gb") or 0)
            free_raw = gpu.get("vram_free_gb")
            if total_vram > 0 and free_raw is not None:
                free_vram = float(free_raw)
                reported_pct = gpu.get("vram_utilization_percent")
                used_pct = (
                    float(reported_pct)
                    if reported_pct is not None
                    else max(0.0, min(100.0, (total_vram - free_vram) / total_vram * 100.0))
                )
                self._vram_ring.set_data(f"{total_vram:g}G", f"空闲 {free_vram:g}G", used_pct)
            raw_acc = hw.get("accelerator")
            acc: dict[str, Any] = raw_acc if isinstance(raw_acc, dict) else {}
            if free_raw is not None:
                acc["vram_free_gb"] = float(free_raw)
            if total_vram > 0:
                acc["vram_total_gb"] = total_vram
            if gpu.get("vram_utilization_percent") is not None:
                acc["vram_utilization_percent"] = gpu["vram_utilization_percent"]
            hw["accelerator"] = acc
        hw["live_captured_at"] = metrics.get("captured_at")
        if isinstance(self.data, dict):
            self.data["hardware"] = hw
        if self._live_label is not None:
            self._live_label.setText(f"实时监测 · {time.strftime('%H:%M:%S')} 更新")

    # ------------------------------------------------------------------ render
    def on_theme_changed(self) -> None:
        """Re-render so inline tier colors / stat accents follow the active theme."""

        if isinstance(self.data, dict) and self.data:
            self.rebuild()

    def rebuild(self) -> None:
        data = self.data or {}
        self.clear()
        self._build_hero(data)
        self._build_advice(data)
        self._build_stats(data)
        self._build_tiers(data)
        self._build_bottom(data)

    def _build_advice(self, data: dict[str, Any]) -> None:
        advice = data.get("personalized") or (data.get("hardware") or {}).get("personalized") or {}
        if not isinstance(advice, dict) or not advice:
            return
        self.body.addWidget(
            section_header(
                "为你的硬件推荐",
                "按显卡型号、实际显存/空闲显存、内存、CPU、磁盘与后端生成；下方四档位模板保留用于对比与一键部署",
            )
        )
        self.body.addWidget(PersonalizedAdviceCard(advice, simple=False))

    def _build_hero(self, data: dict[str, Any]) -> None:
        self._vram_ring = None
        self._ram_ring = None
        self._live_label = None
        hw = data.get("hardware") or {}
        profile = hw.get("profile") or {}
        acc = hw.get("accelerator") or {}
        memory = hw.get("memory") or {}
        cpu = hw.get("cpu") or {}
        catalog = data.get("catalog") or {}
        pb = data.get("planning_basis") or {}
        card = Card(object_name="hero", margins=(22, 18, 18, 16), spacing=8)
        left_panel = QWidget()
        left = QVBoxLayout(left_panel)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(7)
        ram = float(profile.get("ram_gb") or memory.get("total_gb") or 0.0)
        advice = data.get("personalized") or hw.get("personalized") or {}
        if not isinstance(advice, dict):
            advice = {}
        advice_tier = advice.get("tier") or {}
        if advice_tier.get("label"):
            eyebrow = (
                f"为你的硬件推荐 · {advice_tier.get('label')}"
                f" · 适配分 {advice.get('score', advice_tier.get('score', 0))}/100"
            )
        else:
            eyebrow = f"检测到：{profile.get('summary') or f'{ram:g} GB 内存'}"
        left.addWidget(label(eyebrow, "eyebrow", wrap=True))
        detected_line = str(
            profile.get("detected_line")
            or advice.get("detected_line")
            or advice.get("headline")
            or profile.get("summary")
            or f"{cpu.get('model') or '未知处理器'} · {ram:g} GB 内存"
        )
        title = label(detected_line, "heroTitle", wrap=True)
        title.setStyleSheet("font-size: 20px; font-weight: 600;")
        left.addWidget(title)
        simple_summary = str(advice.get("simple_summary") or "")
        desc = simple_summary or (
            "已根据你的显卡型号、实际显存与空闲显存、内存、CPU、磁盘和后端生成「为你的硬件推荐」；"
            "下方四档位模板保留用于逐档对比与一键部署。"
        )
        left.addWidget(label(desc, "muted", wrap=True))
        why = [str(w) for w in (acc.get("why") or []) if str(w).strip()]
        if why:
            left.addWidget(label("；".join(why), "small", wrap=True))

        chip_row = QWidget()
        chips_lay = FlowLayout(chip_row, margin=0, h_spacing=6, v_spacing=6)
        chips_lay.setContentsMargins(0, 2, 0, 0)
        chips = []
        compat_label = str(acc.get("compatibility_label") or "").strip()
        if compat_label:
            chips.append((compat_label, "green" if acc.get("compatibility") == "supported" else "amber"))
        if advice_tier.get("label"):
            chips.append((str(advice_tier["label"]), "lime"))
        elif profile.get("label"):
            chips.append((str(profile["label"]), "lime"))
        if profile.get("architecture"):
            chips.append((str(profile["architecture"]), "cyan"))
        if cpu.get("model"):
            chips.append((str(cpu["model"]), "gray"))
        if pb.get("disk_known"):
            chips.append((f"SSD 可用 {fmt_num(pb.get('disk_free_gb'), 1)} GB", "cyan"))
        chips.append((f"目录 v{catalog.get('version', '—')} · {catalog.get('total', 0)} 模型", "gray"))
        for text, tone in chips:
            chips_lay.addWidget(badge(text, tone))
        left.addWidget(chip_row)
        if pb.get("ram_note") or pb.get("disk_note"):
            note = "；".join(str(x) for x in (pb.get("ram_note"), pb.get("disk_note")) if x)
            left.addWidget(label(note, "small", wrap=True))

        right_panel = QWidget()
        rings = QWidget()
        rings_lay = QHBoxLayout(rings)
        rings_lay.setContentsMargins(0, 0, 0, 0)
        rings_lay.setSpacing(0)
        if acc.get("vram_total_gb"):
            total_vram = float(acc.get("vram_total_gb") or 0)
            free_vram = float(acc.get("vram_free_gb") or 0)
            used_pct = ((total_vram - free_vram) / total_vram * 100.0) if total_vram else 0.0
            vram_ring = RingMeter(
                "显存",
                f"{total_vram:g}G",
                f"空闲 {free_vram:g}G",
                used_pct,
                COLORS["cyan"],
            )
            rings_lay.addWidget(vram_ring)
            self._vram_ring = vram_ring
        else:
            rings_lay.addWidget(RingMeter("显存", "CPU", "无 CUDA GPU", 0, COLORS["muted_fg"]))
        total_ram = float(memory.get("total_gb") or ram)
        avail_ram = float(memory.get("available_gb") or 0)
        ram_ring = RingMeter(
            "内存",
            f"{total_ram:.1f}G",
            f"空闲 {avail_ram:.1f}G",
            float(memory.get("used_percent") or 0),
            COLORS["accent"],
        )
        rings_lay.addWidget(ram_ring)
        self._ram_ring = ram_ring
        disk = hw.get("model_disk") or hw.get("data_disk") or {}
        if pb.get("disk_known"):
            free_disk = float(pb.get("disk_free_gb") or disk.get("free_gb") or 0)
            used_disk = float(disk.get("used_percent") or 0)
            mount = str(pb.get("disk_mount") or disk.get("mount") or "")
            rings_lay.addWidget(
                RingMeter(
                    f"可用磁盘 {mount}".strip(),
                    f"{free_disk:.1f}G",
                    f"已用 {used_disk:.0f}%",
                    used_disk,
                    COLORS["purple"],
                )
            )
        else:
            rings_lay.addWidget(RingMeter("可用磁盘", "未知", "容量探测失败", 0, COLORS["muted_fg"]))
        right_col = QVBoxLayout(right_panel)
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(4)
        right_col.addWidget(rings)
        self._live_label = label("实时监测 · 每 2 秒刷新", "small")
        self._live_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        right_col.addWidget(self._live_label)
        self._hero_row = AdaptiveRow(left_panel, right_panel, stack_below=900, spacing=18)
        card.box.addWidget(self._hero_row)
        self.body.addWidget(card)

    def _build_stats(self, data: dict[str, Any]) -> None:
        catalog = data.get("catalog") or {}
        scan = data.get("local_scan") or {}
        tiers = data.get("tiers") or []
        by_id = {str(t.get("id")): t for t in tiers}
        hard = by_id.get("hard") or {}
        extreme = by_id.get("extreme") or tiers[-1] if tiers else {}
        supabase = data.get("supabase") or {}
        installed_count = int(scan.get("installed_count") or 0)
        never_scanned = bool(scan.get("never_scanned"))
        foot_scan = (
            "尚未扫描 · 前往「本机扫描」开始" if never_scanned else f"共 {fmt_gb(scan.get('total_size_gb'))} 本机资产"
        )
        if supabase.get("configured"):
            sync_foot = (
                "云同步已配置 · 来源远程模型目录"
                if supabase.get("catalog_source") == "remote"
                else "云同步已配置 · 使用内置模型目录"
            )
        else:
            sync_foot = "云同步未配置 · 使用内置模型目录"
        new_count = int(data.get("catalog_new_count") or 0)
        cards = [
            StatCard(
                "本机已匹配模型",
                f"{installed_count} / {catalog.get('total', 0)}",
                foot_scan,
                accent=COLORS["accent"],
            ),
            StatCard(
                "精选模型目录",
                str(catalog.get("total", 0)),
                f"{catalog.get('categories', 0)} 个品类 · {catalog.get('downloadable', 0)} 可下载 · "
                f"{new_count} 个新推荐 · 更新 {catalog.get('updated_at') or '—'}",
                accent=COLORS["cyan"],
            ),
            StatCard(
                "最高档位覆盖",
                f"{extreme.get('covered_categories', 0)}/{extreme.get('category_count', 0)}",
                f"{extreme.get('name', '榨干')}档 · 吃力 "
                f"{hard.get('covered_categories', 0)}/{hard.get('category_count', 0)} · "
                f"本机就绪 {extreme.get('local_ready_count', 0)} 项",
            ),
            StatCard(
                "当前模型目录",
                f"v{catalog.get('version', '—')}",
                sync_foot,
            ),
        ]
        # 4 across on a desktop window; 2x2 below ~1000 px so cards never clip.
        self._stats_grid = ResponsiveGrid(cards, max_cols=4, min_col_width=240, spacing=12, col_options=(4, 2, 1))
        self.body.addWidget(self._stats_grid)

    def _build_tiers(self, data: dict[str, Any]) -> None:
        tiers = data.get("tiers") or []
        more = make_button("查看完整方案 →", "ghost", size="sm")
        more.clicked.connect(lambda: self.main.navigate("tiers"))
        self.body.addWidget(section_header("四档位速览", "点击任意档位查看逐品类模型清单与启动命令", more))
        cards = []
        for tier in tiers:
            tid = str(tier.get("id") or "")
            card = TierSummaryCard(
                tier,
                lambda _=False, t=tid: self.main.navigate("tiers", {"tier": t}),
                on_deploy=lambda _=False, t=tid: self.main.confirm_deploy_tier(t),
            )
            cards.append(card)
        if not tiers:
            self.body.addWidget(label("暂无可用的档位方案", "muted"))
        else:
            self._tiers_grid = ResponsiveGrid(cards, max_cols=4, min_col_width=260, spacing=12, col_options=(4, 2, 1))
            self.body.addWidget(self._tiers_grid)

    def _build_bottom(self, data: dict[str, Any]) -> None:
        # Left: local assets
        scan = data.get("local_scan") or {}
        assets_card = Card(margins=(16, 16, 16, 16), spacing=12)
        manage = make_button("管理 →", "ghost", size="sm")
        manage.clicked.connect(lambda: self.main.navigate("scan"))
        assets_card.box.addWidget(section_header("本机模型资产", right=manage))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        mini = [
            ("扫描模型单元", str(scan.get("count") or 0)),
            ("本机模型体积", fmt_gb(scan.get("total_size_gb"), 1)),
            ("命中目录模型", str(scan.get("installed_count") or 0)),
            ("最近扫描时间", fmt_time(scan.get("scanned_at"))),
        ]
        for idx, (k, v) in enumerate(mini):
            box = Card(object_name="cardFlat", margins=(12, 9, 12, 9), spacing=2)
            box.box.addWidget(label(k, "small"))
            box.box.addWidget(label(v, "h2"))
            grid.addWidget(box, idx // 2, idx % 2)
        assets_card.box.addLayout(grid)
        names = scan.get("matched_model_names") or []
        if names:
            assets_card.box.addWidget(label("已匹配：" + " · ".join(str(n) for n in names), "small", wrap=True))
        elif scan.get("never_scanned"):
            assets_card.box.addWidget(label("尚未扫描本机；扫描后会自动匹配目录中的本机专属条目。", "small", wrap=True))
        if scan.get("truncated") or scan.get("timed_out"):
            assets_card.box.addWidget(label("上次扫描结果可能不完整（达到上限或超时）。", "warn", wrap=True))

        # Right: new model recommendations
        rec_card = Card(margins=(16, 16, 16, 16), spacing=8)
        recs = data.get("new_recommendations") or []
        open_catalog = make_button("查看模型目录 →", "ghost", size="sm")
        open_catalog.clicked.connect(lambda: self.main.navigate("catalog"))
        rec_card.box.addWidget(
            section_header(
                "2026 新模型推荐",
                f"按目录新鲜度与硬件适配筛选出 {data.get('catalog_new_count', len(recs))} 个候选",
                open_catalog,
            )
        )
        if not recs:
            rec_card.box.addWidget(
                label("暂无新的可下载推荐：目录模型可能已经安装或超出硬件预算。", "muted", wrap=True)
            )
        for item in recs[:5]:
            model = item.get("model") or {}
            line_card = Card(object_name="cardFlat", margins=(12, 9, 12, 9), spacing=3)
            head = QHBoxLayout()
            head.setSpacing(6)
            head.addWidget(label(str(model.get("name") or model.get("id")), "h3"), 1)
            if model.get("is_new"):
                head.addWidget(badge("NEW", "lime"))
            line_card.box.addLayout(head)
            why = str(item.get("why") or "").strip()
            if why:
                line_card.box.addWidget(label(why, "small", wrap=True))
            fit_label, fit_tone = fit_meta(model.get("fit"))
            foot = QHBoxLayout()
            foot.addWidget(
                label(
                    f"{category_label(model.get('category'), short=True)} · {fmt_gb(model.get('size_gb'), 2)} · "
                    f"质量 {fmt_num(model.get('quality_score'), 1)} / 速度 {fmt_num(model.get('speed_score'), 1)}",
                    "small",
                ),
                1,
            )
            foot.addWidget(badge(f"本机：{fit_label}", fit_tone))
            view = make_button("查看", "ghost", size="xs")
            mid = str(model.get("id") or "")
            view.clicked.connect(lambda _=False, m=mid: self.main.navigate("catalog", {"model": m}))
            foot.addWidget(view)
            line_card.box.addLayout(foot)
            rec_card.box.addWidget(line_card)
        self._bottom_grid = ResponsiveGrid(
            [assets_card, rec_card], max_cols=2, min_col_width=420, spacing=12, col_options=(2, 1)
        )
        self.body.addWidget(self._bottom_grid)
        self.body.addWidget(
            label(f"数据生成时间：{fmt_time(data.get('generated_at'))} · 全部数据来自本机检测", "small")
        )
