"""Performance center: local benchmarks, VRAM calculator, runtime prediction, upgrade simulator."""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QComboBox, QDoubleSpinBox, QGridLayout, QHBoxLayout, QVBoxLayout

from ..base import BasePage
from ..hardware_advice import PersonalizedAdviceCard
from ..theme import COLORS
from ..widgets import (
    Card,
    StatCard,
    badge,
    clear_layout,
    fmt_num,
    label,
    make_button,
    section_header,
)

CATEGORY_NAMES = {
    "text": "文本",
    "image": "图像",
    "video": "视频",
    "audio": "音频",
    "3d": "3D",
    "upscale": "超分",
}


class PerformancePage(BasePage):
    def __init__(self, service: Any, main_window: Any):
        super().__init__(service, main_window)
        self.data: dict[str, Any] | None = None
        self._built = False
        self._calc_layout: QVBoxLayout | None = None
        self._sim_layout: QVBoxLayout | None = None
        self._bench_layout: QVBoxLayout | None = None
        self._bench_combo: QComboBox | None = None
        self._bench_btn: Any = None
        self._calc_combo: QComboBox | None = None
        self._sim_vram_spin: QDoubleSpinBox | None = None
        self._sim_ram_spin: QDoubleSpinBox | None = None
        self._sim_btn: Any = None

    def on_show(self, params: dict[str, Any] | None = None) -> None:
        if not self.loaded or self.stale:
            self.load()

    def refresh(self, force: bool = False) -> None:
        self.load(force=True)

    def load(self, force: bool = False) -> None:
        if self.loaded and not self.stale and not force:
            return
        token = self._next_token()
        if not self._built:
            self.loading("正在读取本机硬件、模型目录与跑分记录…")

        def _work() -> dict[str, Any]:
            return self.service.performance_overview()

        def _ok(data: dict[str, Any]) -> None:
            if token != self._token:
                return
            self.data = data
            self.loaded = True
            self.stale = False
            if not self._built:
                self._build_static()
                self._built = True
            else:
                self._refresh_dynamic()

        def _err(message: str) -> None:
            if token != self._token:
                return
            if self.loaded:
                self.notify(f"刷新性能数据失败：{message}", "error", 3600)
            else:
                self.error(message, retry=lambda: self.load(force=True))

        self.run_async(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ render
    def _build_static(self) -> None:
        self.clear()
        self.body.addWidget(
            section_header(
                "性能中心",
                "本机 AI 跑分、显存计算器、运行时间预测与硬件升级模拟器；文本模型实测后自动替换理论估算",
            )
        )
        data = self.data or {}
        hw = data.get("hardware") or {}
        profile = hw.get("profile") or {}
        acc = hw.get("accelerator") or {}
        memory = hw.get("memory") or {}
        advice = data.get("personalized") or hw.get("personalized") or {}
        advice = advice if isinstance(advice, dict) else {}
        advice_tier = advice.get("tier") or {}
        if advice:
            self.body.addWidget(PersonalizedAdviceCard(advice, simple=False, compact=True))
        vram_total = float(acc.get("vram_total_gb") or 0.0)
        vram_free = acc.get("vram_free_gb")
        ram_total = float(memory.get("total_gb") or 0.0)
        ram_avail = memory.get("available_gb")
        vram_text = (
            f"{float(vram_free):g} / {vram_total:g} GB"
            if vram_free is not None and vram_total > 0
            else (f"{vram_total:g} GB" if vram_total > 0 else "未检测到")
        )
        ram_text = (
            f"{float(ram_avail):.1f} / {ram_total:.1f} GB"
            if ram_avail is not None and ram_total > 0
            else f"{ram_total:.1f} GB"
        )
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(
            StatCard(
                "本机显卡",
                str(advice_tier.get("label") or profile.get("label") or "—"),
                str(advice.get("detected_line") or acc.get("primary_gpu") or "按 CPU 模式规划"),
                accent=COLORS["accent"],
            ),
            1,
        )
        row.addWidget(StatCard("显存 空闲 / 总量", vram_text, "当前实测可用显存", accent=COLORS["cyan"]), 1)
        row.addWidget(StatCard("内存 可用 / 总量", ram_text, "当前系统可用内存", accent=COLORS["green"]), 1)
        row.addWidget(
            StatCard(
                "本机跑分记录",
                f"{data.get('benchmark_count', 0)} 条",
                "可信度：本机实测 > 理论估算",
                accent=COLORS["amber"],
            ),
            1,
        )
        self.body.addLayout(row)

        multi = hw.get("multi_gpu") or {}
        backends = " / ".join(str(b).upper() for b in (hw.get("backends") or []))
        # A long hex fingerprint is a single unbreakable token and used to push this line past the
        # right edge; shorten it on screen and keep the full value in the tooltip.
        fingerprint = str(hw.get("fingerprint") or "—")
        short_fp = fingerprint if len(fingerprint) <= 24 else f"{fingerprint[:16]}…"
        hw_line = f"后端：{backends or 'CPU'} · 硬件指纹：{short_fp}"
        if multi.get("count", 0) > 1:
            hw_line += f" · 多卡：{multi.get('note')}"
        hw_label = label(hw_line, "small", wrap=True)
        if short_fp != fingerprint:
            hw_label.setToolTip(f"硬件指纹：{fingerprint}")
        self.body.addWidget(hw_label)

        self._build_benchmark_card()
        self._build_calculator_card()
        self._build_simulator_card()
        self._refresh_dynamic()

    def _refresh_dynamic(self) -> None:
        self._populate_benchmark_combo()
        self._update_calc()

    def _build_benchmark_card(self) -> None:
        card = Card(margins=(18, 14, 18, 14), spacing=8)
        head = QHBoxLayout()
        head.addWidget(label("本机 AI 跑分", "h2"), 1)
        head.addWidget(badge("本机实测", "green"))
        head.addWidget(badge("理论估算", "gray"))
        card.box.addLayout(head)
        card.box.addWidget(
            label(
                "通过本机 Ollama 的 /api/generate 流式实测真实首 token 延迟、冷启动/热启动耗时、提示词处理速度、"
                "生成速度与总耗时；结果写入本机跑分库并按硬件指纹匹配。运行前请先在工作台启动对应文本模型。",
                "small",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        self._bench_combo = QComboBox()
        self._bench_combo.setMinimumWidth(360)
        row.addWidget(self._bench_combo, 1)
        self._bench_btn = make_button("运行本机跑分", "primary", size="sm", icon_name="bolt")
        self._bench_btn.clicked.connect(self._run_benchmark)
        row.addWidget(self._bench_btn)
        card.box.addLayout(row)
        self._bench_layout = QVBoxLayout()
        self._bench_layout.setSpacing(6)
        card.box.addLayout(self._bench_layout)
        self.body.addWidget(card)

    def _build_calculator_card(self) -> None:
        card = Card(margins=(18, 14, 18, 14), spacing=8)
        head = QHBoxLayout()
        head.addWidget(label("显存计算器与运行时间预测", "h2"), 1)
        head.addWidget(label("选择模型", "small"))
        self._calc_combo = QComboBox()
        self._calc_combo.setMinimumWidth(320)
        for item in (self.data or {}).get("models") or []:
            cat = CATEGORY_NAMES.get(str(item.get("category") or ""), str(item.get("category") or ""))
            text = f"{item.get('name')} · {cat} · {fmt_num(item.get('size_gb'), 2)} GB"
            if item.get("installed"):
                text += " · 已安装"
            self._calc_combo.addItem(text, str(item.get("id") or ""))
        default_id = "qwen3.5-9b"
        idx = self._calc_combo.findData(default_id)
        if idx < 0 and self._calc_combo.count():
            idx = 0
        if idx >= 0:
            self._calc_combo.setCurrentIndex(idx)
        self._calc_combo.currentIndexChanged.connect(lambda _=0: self._update_calc())
        head.addWidget(self._calc_combo)
        card.box.addLayout(head)
        self._calc_layout = QVBoxLayout()
        self._calc_layout.setSpacing(8)
        card.box.addLayout(self._calc_layout)
        self.body.addWidget(card)

    def _build_simulator_card(self) -> None:
        card = Card(margins=(18, 14, 18, 14), spacing=8)
        head = QHBoxLayout()
        head.addWidget(label("硬件升级模拟器", "h2"), 1)
        head.addWidget(badge("对比当前 / 升级后", "blue"))
        card.box.addLayout(head)
        card.box.addWidget(
            label(
                "输入想模拟的显存与内存容量，对比「可运行模型数、最大可运行模型、逐品类首选」的变化；"
                "多卡显存不直接相加，模拟按单卡容量计算。",
                "small",
                wrap=True,
            )
        )
        hw = (self.data or {}).get("hardware") or {}
        acc = hw.get("accelerator") or {}
        memory = hw.get("memory") or {}
        cur_vram = float(acc.get("vram_total_gb") or 0.0)
        cur_ram = float(memory.get("total_gb") or 16.0)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self._sim_vram_spin = QDoubleSpinBox()
        self._sim_vram_spin.setRange(0.0, 256.0)
        self._sim_vram_spin.setDecimals(1)
        self._sim_vram_spin.setSingleStep(1.0)
        self._sim_vram_spin.setSuffix(" GB 显存")
        self._sim_vram_spin.setValue(round(cur_vram, 1))
        controls.addWidget(self._sim_vram_spin)
        self._sim_ram_spin = QDoubleSpinBox()
        self._sim_ram_spin.setRange(1.0, 2048.0)
        self._sim_ram_spin.setDecimals(0)
        self._sim_ram_spin.setSingleStep(8.0)
        self._sim_ram_spin.setSuffix(" GB 内存")
        self._sim_ram_spin.setValue(round(max(cur_ram, 1.0)))
        controls.addWidget(self._sim_ram_spin)
        self._sim_btn = make_button("开始模拟", "primary", size="sm", icon_name="bolt")
        self._sim_btn.clicked.connect(self._run_sim)
        controls.addWidget(self._sim_btn)
        controls.addStretch(1)
        card.box.addLayout(controls)

        presets = QHBoxLayout()
        presets.setSpacing(6)
        presets.addWidget(label("快捷预设", "small"))
        for text, vram_val, ram_val in (
            ("当前配置", cur_vram, cur_ram),
            ("显存 +8 GB", cur_vram + 8.0, cur_ram),
            ("内存 +16 GB", cur_vram, cur_ram + 16.0),
            ("16 GB / 32 GB", 16.0, 32.0),
            ("24 GB / 64 GB", 24.0, 64.0),
        ):
            btn = make_button(text, "secondary", size="xs")
            btn.clicked.connect(lambda _=False, v=float(vram_val), r=float(ram_val): self._set_sim_preset(v, r))
            presets.addWidget(btn)
        presets.addStretch(1)
        card.box.addLayout(presets)

        self._sim_layout = QVBoxLayout()
        self._sim_layout.setSpacing(6)
        card.box.addLayout(self._sim_layout)
        self.body.addWidget(card)

    # ---------------------------------------------------------------- benchmark
    def _populate_benchmark_combo(self) -> None:
        if self._bench_combo is None:
            return
        previous = str(self._bench_combo.currentData() or "")
        self._bench_combo.blockSignals(True)
        self._bench_combo.clear()
        for cand in (self.data or {}).get("benchmark_candidates") or []:
            tag = "已安装" if cand.get("installed") else "待下载/未扫描到"
            text = f"{cand.get('name')}（{cand.get('ollama_model')}） · {tag}"
            self._bench_combo.addItem(text, str(cand.get("model_id") or ""))
        idx = self._bench_combo.findData(previous)
        if idx < 0 and self._bench_combo.count():
            idx = 0
        if idx >= 0:
            self._bench_combo.setCurrentIndex(idx)
        self._bench_combo.blockSignals(False)

    def _run_benchmark(self) -> None:
        if self._bench_combo is None or self._bench_btn is None:
            return
        model_id = str(self._bench_combo.currentData() or "")
        if not model_id:
            self.notify("请选择要跑分的文本模型", "warn")
            return
        token = self._next_token()

        def _ok(record: dict[str, Any]) -> None:
            if token != self._token or self._bench_layout is None:
                return
            clear_layout(self._bench_layout)
            head = QHBoxLayout()
            head.addWidget(badge("本机实测", "green"))
            head.addWidget(label(str(record.get("model_name") or model_id), "h3"))
            head.addStretch(1)
            self._bench_layout.addLayout(head)
            parts = [
                f"生成速度 {fmt_num(record.get('tokens_per_sec'), 2)} tokens/s",
                f"首 token {fmt_num(record.get('ttft_s'), 3)} s",
                f"冷启动 {fmt_num(record.get('cold_start_s'), 2)} s" if record.get("cold_start_s") is not None else "",
                (
                    f"热启动首 token {fmt_num(record.get('hot_ttft_s'), 3)} s"
                    if record.get("hot_ttft_s") is not None
                    else ""
                ),
                (
                    f"提示词处理 {fmt_num(record.get('prompt_eval_tokens_per_sec'), 1)} tokens/s"
                    if record.get("prompt_eval_tokens_per_sec") is not None
                    else ""
                ),
                f"总耗时 {fmt_num(record.get('total_s'), 2)} s",
                f"输出 {record.get('output_tokens', 0)} tokens",
            ]
            self._bench_layout.addWidget(label(" · ".join(p for p in parts if p), "mono", wrap=True))
            sample = str(record.get("sample") or "").strip()
            if sample:
                self._bench_layout.addWidget(label(f"输出样本：{sample[:160]}", "small", wrap=True))
            if self.data is not None:
                self.data["benchmark_count"] = int(self.data.get("benchmark_count") or 0) + 1
            self.notify("本机跑分完成，已写入跑分库", "success")
            if self._calc_combo is not None and str(self._calc_combo.currentData() or "") == model_id:
                self._update_calc()

        def _err(message: str) -> None:
            if token != self._token or self._bench_layout is None:
                return
            clear_layout(self._bench_layout)
            self._bench_layout.addWidget(label(f"跑分失败：{message}", "warn", wrap=True))

        self.run_async(
            lambda: self.service.run_model_benchmark(model_id),
            on_ok=_ok,
            on_err=_err,
            button=self._bench_btn,
            busy_text="正在调用 Ollama 跑分…",
        )

    # --------------------------------------------------------------- calculator
    def _update_calc(self) -> None:
        if self._calc_combo is None or self._calc_layout is None:
            return
        model_id = str(self._calc_combo.currentData() or "")
        clear_layout(self._calc_layout)
        if not model_id:
            self._calc_layout.addWidget(label("模型目录为空", "muted"))
            return
        try:
            info = self.service.vram_breakdown_for_model(model_id)
        except Exception as exc:  # noqa: BLE001 - keep page resilient
            self._calc_layout.addWidget(label(f"无法计算：{exc}", "warn", wrap=True))
            return
        breakdown = info.get("breakdown") or {}
        fit = info.get("fit") or {}
        perf = info.get("performance") or {}
        specs = info.get("specs") or {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)

        # Left: VRAM calculator.
        left = Card(object_name="cardFlat", margins=(12, 10, 12, 10), spacing=5)
        lhead = QHBoxLayout()
        lhead.addWidget(label("显存 / 内存明细", "h3"), 1)
        theory_label = str(fit.get("fit_label") or "—")
        fit_key = str(fit.get("fit") or "")
        theory_tone = {"ideal": "green", "good": "blue", "tight": "amber", "extreme": "purple"}.get(fit_key, "red")
        lhead.addWidget(badge(f"理论 {theory_label}", theory_tone))
        cur_status = str(fit.get("current_status") or "blocked")
        cur_tone = (
            "green" if cur_status == "runnable" else ("amber" if cur_status in {"needs_release", "unknown"} else "red")
        )
        lhead.addWidget(badge(str(fit.get("current_status_label") or "当前不可运行"), cur_tone))
        left.box.addLayout(lhead)
        for item in breakdown.get("items") or []:
            row = QHBoxLayout()
            row.addWidget(label(str(item.get("label") or ""), "small"), 1)
            row.addWidget(label(f"{fmt_num(item.get('gb'), 2)} GB", "mono" if item.get("emphasis") else "monoMuted"))
            left.box.addLayout(row)
        if not breakdown.get("vram_live_known") and not fit.get("cpu_only"):
            avail_line = (
                "当前空闲显存：未知（nvidia-smi 未返回实时数据） · "
                f"总显存 {fmt_num(breakdown.get('vram_total_gb'), 1)} GB"
            )
        else:
            avail_line = (
                f"当前空闲显存 {fmt_num(breakdown.get('available_vram_gb'), 1)} GB / "
                f"总显存 {fmt_num(breakdown.get('vram_total_gb'), 1)} GB · "
                f"扣除预留可用 {fmt_num(breakdown.get('usable_vram_gb'), 1)} GB"
            )
            gap = float(breakdown.get("vram_gap_gb") or 0.0)
            if gap > 0:
                avail_line += f" · 缺口约 {fmt_num(gap, 1)} GB"
        left.box.addWidget(label(avail_line, "small", wrap=True))
        hint = str(fit.get("current_hint") or "")
        if hint:
            left.box.addWidget(label(f"! {hint}", "warn", wrap=True))
        left.box.addWidget(label(str(breakdown.get("note") or ""), "small", wrap=True))

        # Right: runtime prediction.
        right = Card(object_name="cardFlat", margins=(12, 10, 12, 10), spacing=5)
        rhead = QHBoxLayout()
        rhead.addWidget(label("运行时间预测", "h3"), 1)
        verified = str(perf.get("confidence") or "") == "local_verified"
        rhead.addWidget(badge(str(perf.get("confidence_label") or "理论估算"), "green" if verified else "gray"))
        right.box.addLayout(rhead)
        right.box.addWidget(label(str(perf.get("headline") or "—"), "h2", wrap=True))
        for item in perf.get("items") or []:
            row = QHBoxLayout()
            row.addWidget(label(str(item.get("label") or ""), "small"), 1)
            row.addWidget(label(str(item.get("value") or "—"), "monoMuted"))
            right.box.addLayout(row)
        right.box.addWidget(label(str(perf.get("source") or ""), "small", wrap=True))
        right.box.addWidget(label(str(perf.get("note") or ""), "small", wrap=True))

        grid.addWidget(left, 0, 0)
        grid.addWidget(right, 0, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self._calc_layout.addLayout(grid)
        self._render_tier_results(info)

        params_b = specs.get("parameters_b")
        context_len = specs.get("context_length")
        spec_parts = [
            f"参数 {params_b} B" if params_b else "参数 —",
            f"量化 {specs.get('quantization') or '—'}",
            f"格式 {specs.get('format') or '—'}",
            f"上下文 {int(context_len):,} tokens" if context_len else "上下文 —",
            f"支持后端 {' / '.join(specs.get('supported_backends') or []) or '—'}",
            f"评测状态 {specs.get('benchmark_status_label') or '理论估算'}",
        ]
        self._calc_layout.addWidget(label(" · ".join(spec_parts), "small", wrap=True))

    def _render_tier_results(self, info: dict[str, Any]) -> None:
        """Per-tier outcome table: never present a tier limit as hardware failure."""

        rows = info.get("tier_results") or []
        if not rows or self._calc_layout is None:
            return
        card = Card(object_name="cardFlat", margins=(12, 10, 12, 10), spacing=5)
        card.box.addWidget(label("四档位评估（同一模型在不同档位下的结论）", "h3"))
        for row in rows:
            status = str(row.get("status") or "")
            tone = {
                "runnable": "green",
                "runnable_offload": "blue",
                "runnable_oom": "purple",
                "runnable_tight": "amber",
                "bold_attempt": "amber",
                "tier_limit": "amber",
                "hardware_insufficient": "red",
                "insufficient_disk": "red",
            }.get(status, "gray")
            line = QHBoxLayout()
            line.setSpacing(8)
            tier_label = label(str(row.get("tier_name") or row.get("tier_id") or ""), "h3")
            tier_label.setFixedWidth(56)
            line.addWidget(tier_label)
            line.addWidget(badge(str(row.get("status_label") or status), tone))
            detail = label(str(row.get("detail") or ""), "small", wrap=True)
            line.addWidget(detail, 1)
            card.box.addLayout(line)
        card.box.addWidget(
            label(
                "说明：「超出档位限制」表示该档位的体积上限/预算不接受它，不代表电脑不能运行；"
                "可切到更高档位查看；「当前无法确认」表示缺少实时遥测，不会自动当作资源充足。",
                "small",
                wrap=True,
            )
        )
        self._calc_layout.addWidget(card)

    # ---------------------------------------------------------------- simulator
    def _set_sim_preset(self, vram_val: float, ram_val: float) -> None:
        if self._sim_vram_spin is not None:
            self._sim_vram_spin.setValue(max(0.0, min(256.0, float(vram_val))))
        if self._sim_ram_spin is not None:
            self._sim_ram_spin.setValue(max(1.0, min(2048.0, float(ram_val))))

    def _run_sim(self) -> None:
        if self._sim_vram_spin is None or self._sim_ram_spin is None or self._sim_btn is None:
            return
        vram = round(float(self._sim_vram_spin.value()), 1)
        ram = round(float(self._sim_ram_spin.value()), 0)
        token = self._next_token()

        def _ok(result: dict[str, Any]) -> None:
            if token != self._token or self._sim_layout is None:
                return
            self._render_sim(result)

        def _err(message: str) -> None:
            if token != self._token or self._sim_layout is None:
                return
            clear_layout(self._sim_layout)
            self._sim_layout.addWidget(label(f"模拟失败：{message}", "warn", wrap=True))

        self.run_async(
            lambda: self.service.simulate_upgrade(vram_gb=vram, ram_gb=ram, strategy="balanced"),
            on_ok=_ok,
            on_err=_err,
            button=self._sim_btn,
            busy_text="正在模拟…",
        )

    def _render_sim(self, result: dict[str, Any]) -> None:
        if self._sim_layout is None:
            return
        clear_layout(self._sim_layout)
        before = result.get("baseline") or {}
        after = result.get("target") or {}
        delta = int(result.get("delta_runnable") or 0)
        summary = (
            f"可运行模型：{before.get('runnable_count', 0)} → {after.get('runnable_count', 0)}"
            f"（{'+' if delta >= 0 else ''}{delta}） · "
            f"最大可运行模型：{fmt_num(before.get('max_model_gb'), 1)} → {fmt_num(after.get('max_model_gb'), 1)} GB"
        )
        summary_row = QHBoxLayout()
        summary_row.addWidget(label(summary, "h3", wrap=True), 1)
        if result.get("unchanged"):
            summary_row.addWidget(badge("无变化", "gray"))
        elif delta > 0:
            summary_row.addWidget(badge("能力提升", "green"))
        else:
            summary_row.addWidget(badge("能力下降", "amber"))
        self._sim_layout.addLayout(summary_row)
        self._sim_layout.addWidget(
            label(
                f"当前 {fmt_num(before.get('vram_gb'), 1)} GB 显存 / {fmt_num(before.get('ram_gb'), 1)} GB 内存 → "
                f"模拟 {fmt_num(after.get('vram_gb'), 1)} GB 显存 / {fmt_num(after.get('ram_gb'), 1)} GB 内存 "
                f"（{after.get('label') or '模拟配置'}）",
                "monoMuted",
                wrap=True,
            )
        )
        changes = result.get("category_changes") or []
        if changes:
            self._sim_layout.addWidget(label("逐品类首选变化", "small"))
            for change in changes:
                self._sim_layout.addWidget(
                    label(
                        f"• {change.get('name')}：{change.get('before_name') or '无'}"
                        f" → {change.get('after_name') or '无'}",
                        "small",
                        wrap=True,
                    )
                )
        else:
            self._sim_layout.addWidget(label("逐品类首选模型无变化。", "small"))
        newly = result.get("newly_runnable") or []
        if newly:
            self._sim_layout.addWidget(label(f"新增可运行模型 · {len(newly)} 个", "small"))
            for item in newly[:12]:
                cat = CATEGORY_NAMES.get(str(item.get("category") or ""), str(item.get("category") or ""))
                self._sim_layout.addWidget(
                    label(
                        f"• {item.get('name')}（{cat} · {fmt_num(item.get('size_gb'), 1)} GB）",
                        "small",
                        wrap=True,
                    )
                )
            if len(newly) > 12:
                self._sim_layout.addWidget(label(f"… 另有 {len(newly) - 12} 个模型可运行", "small"))
        self._sim_layout.addWidget(label(str(result.get("note") or ""), "small", wrap=True))
