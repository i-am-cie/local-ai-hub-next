"""环境引导页：首次启动的分步向导（硬件体检 → 本机检测 → 选择路线 → 挑选组件 → 安装部署 → 完成接入）。"""

from __future__ import annotations

import contextlib
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from ..theme import COLORS
from ..widgets import (
    Card,
    FlowLayout,
    ProgressBar,
    ScrollPage,
    StatCard,
    badge,
    chips,
    fmt_gb,
    fmt_time,
    info_grid,
    label,
    make_button,
)
from ..workers import run_task

STAGE_TITLES = {
    "preflight": "环境预检",
    "prepare_runtime": "准备运行时",
    "download": "下载模型",
    "configure": "配置与扩展",
    "install_deps": "安装依赖",
    "start_service": "启动服务",
    "verify": "服务验证",
}

DEPLOY_STATUS_META = {
    "queued": ("排队中", "gray"),
    "running": ("部署中", "blue"),
    "succeeded": ("已完成", "green"),
    "failed": ("失败", "red"),
    "cancelled": ("已取消", "gray"),
    "missing": ("记录丢失", "gray"),
}
ACTIVE_STATUSES = {"queued", "running"}

COMPONENT_STATUS_META = {
    "ready": ("本机已就绪", "green"),
    "deploy": ("需要部署", "blue"),
    "manual": ("需手动准备", "amber"),
    "skipped": ("已跳过", "gray"),
    "unavailable": ("不可用", "red"),
}

FIT_TONE = {"ideal": "green", "good": "cyan", "tight": "amber", "insufficient": "red"}

STEP_VIEWS = ("welcome", "detect", "route", "components", "install", "finish")


class OnboardingPage(ScrollPage):
    """First-run guided setup wizard backed by ``container.onboarding``."""

    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self.onboarding = container.onboarding
        self._loaded = False
        self._loading = False
        self._polling = False
        self._step = 0
        self._token = 0
        self._state: dict[str, Any] = {}
        self._detected: dict[str, Any] | None = None
        self._routes: list[dict[str, Any]] = []
        self._plan: dict[str, Any] | None = None
        self._deploy_status: list[dict[str, Any]] = []
        self._deploy_result: dict[str, Any] | None = None
        self._busy_action: str | None = None
        self._restore_scroll: int | None = None
        self._poll = QTimer(self)
        self._poll.setInterval(1500)
        self._poll.timeout.connect(self._poll_deployments)

    # ------------------------------------------------------------------ lifecycle
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        params = params or {}
        step = params.get("step")
        self._load(step=int(step) if step is not None else None)

    def on_hide(self) -> None:
        self._poll.stop()

    def refresh(self) -> None:
        self._load(step=self._step, force_detect=True, quiet=True)

    # ------------------------------------------------------------------ loading
    def _load(
        self,
        step: int | None = None,
        *,
        force_detect: bool = False,
        quiet: bool = False,
    ) -> None:
        if self._loading and not force_detect:
            return
        self._loading = True
        self._token += 1
        token = self._token
        if not self._loaded and not quiet:
            self.loading("正在检测本机硬件与已安装的 AI 资产…")

        def _work() -> dict[str, Any]:
            ob = self.onboarding
            state = ob.state()
            if step is not None:
                value = max(0, min(len(state.get("steps") or STEP_VIEWS) - 1, int(step)))
                state = ob.set_step(value)
                detected = ob.detect(refresh=force_detect)
                routes = ob.routes(detected)
                plan = None
                if state.get("route_id"):
                    with contextlib.suppress(Exception):
                        plan = ob.plan(state["route_id"], detected=detected)
                return {
                    "state": state,
                    "detected": detected,
                    "routes": routes,
                    "plan": plan,
                    "deploy_status": ob.deployment_status(),
                    "step": value,
                }
            if not self._loaded:
                status = state.get("status")
                saved_step = int(state.get("step") or 0)
                self._pending_step = saved_step if status in {"in_progress", "completed"} else 0
            detected = ob.detect(refresh=force_detect)
            routes = ob.routes(detected)
            plan = None
            if state.get("route_id"):
                with contextlib.suppress(Exception):
                    plan = ob.plan(state["route_id"], detected=detected)
            return {
                "state": state,
                "detected": detected,
                "routes": routes,
                "plan": plan,
                "deploy_status": ob.deployment_status(),
            }

        def _ok(data: dict[str, Any]) -> None:
            self._loading = False
            if token != self._token:
                return
            if "step" in data:
                self._step = int(data["step"])
                self._restore_scroll = None
            elif not self._loaded:
                self._step = int(getattr(self, "_pending_step", 0))
            self._apply(data)
            self._loaded = True
            self._render()
            if self._step == 4 and self._has_active_deploys():
                self._poll.start()
            else:
                self._poll.stop()

        def _err(message: str) -> None:
            self._loading = False
            if token != self._token:
                return
            if not self._loaded:
                self.error(message, retry=lambda: self._load())
            else:
                self.ctx.toast(f"引导页加载失败：{message}", "error", 3600)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _apply(self, data: dict[str, Any]) -> None:
        self._state = data.get("state") or {}
        self._detected = data.get("detected")
        self._routes = data.get("routes") or []
        self._plan = data.get("plan")
        self._deploy_status = data.get("deploy_status") or []

    def _rerender_keep_scroll(self) -> None:
        bar = self.scroll_area.verticalScrollBar()
        self._restore_scroll = bar.value()
        self._render()

    def _has_active_deploys(self) -> bool:
        return any(d.get("status") in ACTIVE_STATUSES for d in self._deploy_status)

    # ------------------------------------------------------------------ actions
    def _go_step(self, step: int) -> None:
        self._restore_scroll = None
        self._load(step=step, quiet=True)

    def _begin(self) -> None:
        try:
            self.onboarding.start()
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"无法开始引导：{exc}", "error", 3200)
            return
        self._go_step(1)

    def _skip(self) -> None:
        if not self.ctx.confirm("跳过引导", "之后可以随时从左侧「环境引导」重新打开这个向导。确定跳过吗？", "跳过"):
            return
        with contextlib.suppress(Exception):
            self.onboarding.skip()
        self.ctx.toast("已跳过引导，可随时从左侧「环境引导」重新开始", "info", 2600)
        self.ctx.navigate("dashboard")

    def _restart(self) -> None:
        if not self.ctx.confirm(
            "重新开始引导",
            "会清空上一次引导的选择记录与已提交的引导部署列表（不会卸载已安装的模型）。确定重新开始吗？",
            "重新开始",
        ):
            return
        with contextlib.suppress(Exception):
            self.onboarding.reset()
        self._deploy_result = None
        self._restore_scroll = None
        self._go_step(0)

    def _choose_route(self, route_id: str) -> None:
        try:
            self.onboarding.set_route(route_id)
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"无法选择路线：{exc}", "error", 3200)
            return
        route = next((r for r in self._routes if r.get("id") == route_id), None)
        if route:
            self.ctx.toast(f"已选择路线：{route.get('name')}", "success", 2000)
        self._go_step(3)

    def _set_choice(self, component_id: str, option_key: str) -> None:
        try:
            self.onboarding.set_choice(component_id, option_key)
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"保存选择失败：{exc}", "error", 3200)
            return
        self._load(quiet=True)

    def _start_install(self) -> None:
        if self._busy_action:
            return
        self._busy_action = "deploy"
        self._token += 1
        token = self._token
        self.loading("正在创建部署任务…")

        def _work() -> dict[str, Any]:
            ob = self.onboarding
            state = ob.set_step(4)
            result = ob.deploy(state.get("route_id") or None)
            detected = ob.detect()
            routes = ob.routes(detected)
            plan = None
            latest = ob.state()
            if latest.get("route_id"):
                with contextlib.suppress(Exception):
                    plan = ob.plan(latest["route_id"], detected=detected)
            return {
                "state": latest,
                "detected": detected,
                "routes": routes,
                "plan": plan,
                "deploy_status": ob.deployment_status(),
                "result": result,
                "step": 4,
            }

        def _ok(data: dict[str, Any]) -> None:
            self._busy_action = None
            if token != self._token:
                return
            self._deploy_result = data.pop("result", None) or {}
            self._step = 4
            self._restore_scroll = None
            self._apply(data)
            self._loaded = True
            self._render()
            created = len(self._deploy_result.get("created") or [])
            skipped = self._deploy_result.get("skipped") or []
            errors = self._deploy_result.get("errors") or []
            if created:
                self.ctx.toast(f"已创建 {created} 个部署任务，正在后台执行", "success", 2600)
                if hasattr(self.ctx, "refresh_chrome"):
                    with contextlib.suppress(Exception):
                        self.ctx.refresh_chrome()
            elif errors:
                self.ctx.toast(f"有 {len(errors)} 个部署任务创建失败", "error", 3600)
            elif skipped:
                self.ctx.toast("所选组件均已就绪，无需新建部署任务", "info", 2600)
            if self._has_active_deploys():
                self._poll.start()

        def _err(message: str) -> None:
            self._busy_action = None
            self.ctx.toast(f"创建部署失败：{message}", "error", 3800)
            self._load(step=4, quiet=True)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _finish(self) -> None:
        route_id = str(self._state.get("route_id") or "") or None
        try:
            self.onboarding.complete(route_id)
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"完成引导失败：{exc}", "error", 3200)
            return
        self.ctx.toast("引导完成：环境已就绪，开始使用吧", "success", 2800)
        for key in ("dashboard", "workbench", "models", "coding_tools", "assistant", "deploy"):
            if hasattr(self.ctx, "mark_stale"):
                self.ctx.mark_stale(key)
        self.ctx.navigate("dashboard")

    def _poll_deployments(self) -> None:
        if self._polling:
            return
        self._polling = True

        def _work() -> list[dict[str, Any]]:
            return self.onboarding.deployment_status()

        def _ok(status: list[dict[str, Any]]) -> None:
            self._polling = False
            if status != self._deploy_status:
                self._deploy_status = status
                if self._step == 4:
                    self._rerender_keep_scroll()
            if not self._has_active_deploys():
                self._poll.stop()

        def _err(_message: str) -> None:
            self._polling = False

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ footer
    def _next_spec(self) -> tuple[str, bool]:
        step = self._step
        if step == 0:
            return "开始检测本机 →", True
        if step == 1:
            return "下一步：选择路线 →", True
        if step == 2:
            return "下一步：挑选组件 →", bool(self._state.get("route_id"))
        if step == 3:
            totals = (self._plan or {}).get("totals") or {}
            pending = int(totals.get("deploy") or 0)
            if pending:
                return f"开始安装（{pending} 项）→", not self._loading
            return "下一步：完成接入 →", bool(self._plan)
        if step == 4:
            return "下一步：完成接入 →", True
        return "完成引导，进入总览", True

    def _on_next(self) -> None:
        step = self._step
        if step == 0:
            self._begin()
        elif step in (1, 2):
            self._go_step(step + 1)
        elif step == 3:
            totals = (self._plan or {}).get("totals") or {}
            if int(totals.get("deploy") or 0) > 0:
                self._start_install()
            else:
                self._go_step(4)
        elif step == 4:
            self._go_step(5)
        else:
            self._finish()

    def _build_footer(self) -> QWidget:
        card = Card(margins=(16, 10, 16, 10), spacing=6)
        row = QHBoxLayout()
        row.setSpacing(8)
        if self._step > 0:
            back = make_button("← 上一步", "secondary", size="sm")
            back.clicked.connect(lambda: self._go_step(self._step - 1))
            row.addWidget(back)
        row.addStretch(1)
        if self._step < 5:
            skip = make_button("跳过引导", "ghost", size="sm")
            skip.clicked.connect(self._skip)
            row.addWidget(skip)
        text, enabled = self._next_spec()
        nxt = make_button(text, "primary", size="sm")
        nxt.setEnabled(enabled)
        nxt.clicked.connect(self._on_next)
        row.addWidget(nxt)
        card.box.addLayout(row)
        return card

    # ------------------------------------------------------------------ render
    def _render(self) -> None:
        self.clear()
        self.body.addWidget(self._build_stepper())
        builder = getattr(self, f"_view_{STEP_VIEWS[self._step]}", self._view_welcome)
        builder()
        self.body.addStretch(1)
        self.body.addWidget(self._build_footer())
        bar = self.scroll_area.verticalScrollBar()
        if self._restore_scroll is not None:
            bar.setValue(self._restore_scroll)
            self._restore_scroll = None
        else:
            bar.setValue(0)

    def _build_stepper(self) -> QWidget:
        card = Card(margins=(14, 10, 14, 10), spacing=6)
        row = QHBoxLayout()
        row.setSpacing(6)
        steps = self._state.get("steps") or []
        for idx, item in enumerate(steps):
            done = idx < self._step
            active = idx == self._step
            chip = QFrame()
            chip.setObjectName("stepChip")
            if active:
                chip.setStyleSheet(
                    "QFrame#stepChip { background: rgba(217,255,91,0.10); "
                    "border: 1px solid #d9ff5b; border-radius: 10px; }"
                )
            elif done:
                chip.setStyleSheet(
                    "QFrame#stepChip { background: rgba(103,232,162,0.07); "
                    "border: 1px solid rgba(103,232,162,0.35); border-radius: 10px; }"
                )
            else:
                chip.setStyleSheet(
                    "QFrame#stepChip { background: #0a111b; border: 1px solid #1a2635; border-radius: 10px; }"
                )
            cl = QHBoxLayout(chip)
            cl.setContentsMargins(9, 6, 9, 6)
            cl.setSpacing(5)
            mark = "✓" if done else str(idx + 1)
            color = COLORS["green"] if done else (COLORS["accent"] if active else COLORS["faint_fg"])
            num = label(mark, "h3")
            num.setStyleSheet(f"color: {color}; font-size: 12px;")
            cl.addWidget(num)
            text = label(str(item.get("title") or ""), "small")
            if active:
                text.setStyleSheet("color: #f4f7fb; font-size: 12px; font-weight: 700;")
            elif done:
                text.setStyleSheet("color: #8df0b8; font-size: 12px;")
            cl.addWidget(text)
            row.addWidget(chip, 1)
        card.box.addLayout(row)
        return card

    # ------------------------------------------------------------------ step 0: welcome
    def _view_welcome(self) -> None:
        hw = (self._detected or {}).get("hardware") or {}
        hero = Card(object_name="hero", margins=(24, 22, 24, 22), spacing=8)
        hero.box.addWidget(label("5 分钟搭好你的本地 AI 环境", "heroTitle"))
        hero.box.addWidget(
            label(
                "这个向导会先只读检测你电脑里已经装好的模型和工具，再按你的用途一步步挑选需要补装的环境："
                "文本大模型、图像、视频、超分、语音、3D。本机已有的直接复用，不重复下载；缺少的按你的硬件推荐可运行版本。",
                "muted",
                wrap=True,
            )
        )
        hero.box.addWidget(
            label("全程只读检测；只有你在「挑选组件」确认后，平台才会下载或部署模型。", "small", wrap=True)
        )
        self.body.addWidget(hero)

        status = str(self._state.get("status") or "not_started")
        if status in {"completed", "dismissed"}:
            banner = Card(margins=(16, 12, 16, 12), spacing=6)
            row = QHBoxLayout()
            row.setSpacing(8)
            if status == "completed":
                text = (
                    f"你已在 {fmt_time(self._state.get('completed_at'))} 完成过一次引导，可以重新开始，或直接进入总览。"
                )
            else:
                text = "你之前跳过了引导，可以随时在这里重新开始。"
            row.addWidget(label(text, "muted", wrap=True), 1)
            restart = make_button("重新开始引导", "secondary", size="sm", icon_name="refresh")
            restart.clicked.connect(self._restart)
            row.addWidget(restart)
            banner.box.addLayout(row)
            self.body.addWidget(banner)

        card = Card()
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(label("本机体检", "h2"))
        head.addWidget(badge(str(hw.get("tier_label") or "—"), "cyan"))
        head.addStretch(1)
        card.box.addLayout(head)
        card.box.addWidget(label(str(hw.get("summary") or ""), "muted", wrap=True))
        disk = hw.get("data_disk") or {}
        pairs = [
            ("显卡", str(hw.get("gpu_name") or "未检测到")),
            (
                "显存",
                f"空闲 {fmt_gb(hw.get('vram_free_gb'))} / 共 {fmt_gb(hw.get('vram_total_gb'))}"
                if hw.get("has_cuda")
                else "无可用 CUDA GPU",
            ),
            ("内存", f"可用 {fmt_gb(hw.get('ram_available_gb'))} / 共 {fmt_gb(hw.get('ram_total_gb'))}"),
            (
                "数据盘",
                f"{disk.get('mount') or '—'} 可用 {fmt_gb(disk.get('free_gb'))} / 共 {fmt_gb(disk.get('total_gb'))}"
                if disk
                else "—",
            ),
        ]
        card.box.addWidget(info_grid(pairs, columns=2))
        tools = (self._detected or {}).get("tools") or []
        if tools:
            ready = [str(t.get("name")) for t in tools if t.get("status") == "ready"]
            missing = [str(t.get("name")) for t in tools if t.get("status") != "ready"]
            card.box.addWidget(label("本机工具链", "muted"))
            if ready:
                card.box.addWidget(chips([f"✓ {name}" for name in ready], "green"))
            if missing:
                card.box.addWidget(chips([f"未检测到：{name}" for name in missing], "gray"))
        self.body.addWidget(card)

        how = Card(object_name="cardFlat", margins=(16, 13, 16, 13), spacing=5)
        how.box.addWidget(label("向导会带你走这 6 步", "h3"))
        how.box.addWidget(
            label(
                "① 硬件体检 → ② 本机检测（识别每个模型是干什么的）→ ③ 选择路线 → "
                "④ 挑选组件（复用 / 下载 / 跳过）→ ⑤ 安装部署 → ⑥ 完成接入",
                "small",
                wrap=True,
            )
        )
        self.body.addWidget(how)

    # ------------------------------------------------------------------ step 1: detect
    def _view_detect(self) -> None:
        detected = self._detected or {}
        totals = detected.get("totals") or {}
        head = Card()
        row = QHBoxLayout()
        row.setSpacing(8)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(label("本机已安装的模型与工具", "h2"))
        col.addWidget(
            label(
                "只读扫描 ComfyUI、Ollama、HuggingFace 缓存、GGUF 与常见模型目录；只读取文件名和体积，"
                "不会移动或删除你的文件，也不会启动或停止任何服务。",
                "small",
                wrap=True,
            )
        )
        row.addLayout(col, 1)
        rescan = make_button("重新扫描本机", "secondary", size="sm", icon_name="refresh")
        rescan.setEnabled(not self._loading)
        rescan.clicked.connect(lambda: self._load(step=self._step, force_detect=True, quiet=True))
        row.addWidget(rescan)
        head.box.addLayout(row)
        self.body.addWidget(head)

        stats = QHBoxLayout()
        stats.setSpacing(10)
        stats.addWidget(
            StatCard(
                "已检测到模型",
                f"{int(totals.get('models') or 0)} 个",
                f"可独立使用 {int(totals.get('standalone_models') or 0)} 个",
            ),
            1,
        )
        stats.addWidget(StatCard("模型总体积", fmt_gb(totals.get("size_gb"), 1), "仅统计权重与配置体积"), 1)
        stats.addWidget(
            StatCard(
                "就绪工具",
                f"{int(totals.get('tools_ready') or 0)}/{int(totals.get('tools_total') or 0)}",
                "运行时与创作工具",
            ),
            1,
        )
        stats.addWidget(
            StatCard(
                "最近扫描", fmt_time(detected.get("scanned_at")), f"耗时 {detected.get('scan_duration_ms') or '—'} ms"
            ),
            1,
        )
        self.body.addLayout(stats)

        tools = detected.get("tools") or []
        if tools:
            card = Card()
            card.box.addWidget(label("工具与运行时（它们各自负责什么）", "h2"))
            for tool in tools:
                card.box.addWidget(self._tool_row(tool))
            self.body.addWidget(card)

        models = detected.get("models") or []
        if not models:
            empty = Card()
            empty.box.addWidget(label("还没有检测到已安装的模型", "h2"))
            empty.box.addWidget(
                label("没有关系 —— 下一步会根据你的用途和硬件，帮你挑选并安装第一批模型。", "muted", wrap=True)
            )
            self.body.addWidget(empty)
            return

        for cat in detected.get("categories") or []:
            cat_id = str(cat.get("id"))
            cat_models = [m for m in models if m.get("category") == cat_id]
            if not cat_models:
                continue
            card = Card()
            head_row = QHBoxLayout()
            head_row.setSpacing(8)
            head_row.addWidget(label(str(cat.get("name") or cat_id), "h2"))
            head_row.addWidget(badge(f"{int(cat.get('count') or 0)} 个 · {fmt_gb(cat.get('size_gb'), 2)}", "gray"))
            head_row.addStretch(1)
            card.box.addLayout(head_row)
            for model in cat_models:
                card.box.addWidget(self._asset_row(model))
            self.body.addWidget(card)

    def _tool_row(self, tool: dict[str, Any]) -> QWidget:
        frame = QFrame()
        frame.setObjectName("assetRow")
        frame.setStyleSheet("QFrame#assetRow { background: #0a111b; border: 1px solid #151f2c; border-radius: 10px; }")
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(1)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(str(tool.get("name") or tool.get("id") or ""), "h3"))
        if tool.get("role"):
            top.addWidget(badge(str(tool.get("role")), "cyan"))
        top.addStretch(1)
        col.addLayout(top)
        desc = str(tool.get("description") or "")
        if desc:
            col.addWidget(label(desc, "small", wrap=True))
        detail = str(tool.get("detail") or "")
        if detail:
            col.addWidget(label(detail, "small", wrap=True, selectable=True))
        lay.addLayout(col, 1)
        ready = tool.get("status") == "ready"
        lay.addWidget(badge("就绪" if ready else "未安装", "green" if ready else "gray"), 0, Qt.AlignmentFlag.AlignTop)
        return frame

    def _asset_row(self, model: dict[str, Any]) -> QWidget:
        frame = QFrame()
        frame.setObjectName("assetRow")
        frame.setStyleSheet("QFrame#assetRow { background: #0a111b; border: 1px solid #151f2c; border-radius: 10px; }")
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(12, 9, 12, 9)
        lay.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(str(model.get("name") or ""), "h3"))
        top.addWidget(badge(str(model.get("role") or ""), "cyan" if model.get("standalone") else "gray"))
        if not model.get("standalone"):
            top.addWidget(badge("配套组件 · 不单独运行", "gray"))
        top.addStretch(1)
        col.addLayout(top)
        desc = str(model.get("description") or "")
        if desc:
            col.addWidget(label(desc, "muted", wrap=True))
        usage = str(model.get("usage") or "")
        if usage:
            col.addWidget(label("用法：" + usage, "small", wrap=True))
        path = str(model.get("install_path") or "")
        if path:
            col.addWidget(label(path, "small", wrap=True, selectable=True))
        lay.addLayout(col, 1)
        right = QVBoxLayout()
        right.setSpacing(2)
        size = label(fmt_gb(model.get("size_gb"), 2), "h3")
        size.setAlignment(Qt.AlignmentFlag.AlignRight)
        right.addWidget(size)
        rt = label(str(model.get("runtime") or ""), "small")
        rt.setAlignment(Qt.AlignmentFlag.AlignRight)
        right.addWidget(rt)
        lay.addLayout(right)
        return frame

    # ------------------------------------------------------------------ step 2: route
    def _view_route(self) -> None:
        head = Card()
        head.box.addWidget(label("你打算用本地 AI 做什么？", "h2"))
        head.box.addWidget(
            label(
                "选一条路线，下一步会按路线列出需要准备的组件；本机已有的会自动标为「复用本机」，没有的按你的硬件推荐可下载版本。",
                "muted",
                wrap=True,
            )
        )
        self.body.addWidget(head)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        routes = self._routes or []
        for idx, route in enumerate(routes):
            grid.addWidget(self._route_card(route), idx // 2, idx % 2)
        self.body.addLayout(grid)

    def _route_card(self, route: dict[str, Any]) -> QWidget:
        selected = str(self._state.get("route_id") or "") == str(route.get("id"))
        card = Card(object_name="modeCard", margins=(16, 14, 16, 14), spacing=6)
        card.setProperty("selected", "true" if selected else "false")
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(str(route.get("name") or route.get("id")), "h2"))
        if route.get("recommended"):
            top.addWidget(badge("推荐", "lime"))
        if selected:
            top.addWidget(badge("已选择", "green"))
        top.addStretch(1)
        card.box.addLayout(top)
        card.box.addWidget(label(str(route.get("tagline") or ""), "muted", wrap=True))
        card.box.addWidget(label(str(route.get("description") or ""), "small", wrap=True))

        flow_wrap = QWidget()
        flow = FlowLayout(flow_wrap, margin=0, h_spacing=6, v_spacing=6)
        for comp in route.get("components") or []:
            covered = bool(comp.get("covered"))
            flow.addWidget(badge(f"{'✓' if covered else '○'} {comp.get('title')}", "green" if covered else "gray"))
        card.box.addWidget(flow_wrap)

        cov = route.get("coverage") or {}
        foot = QHBoxLayout()
        foot.addWidget(label(f"本机已就绪 {int(cov.get('ready') or 0)}/{int(cov.get('total') or 0)} 项", "small"))
        foot.addStretch(1)
        btn = make_button(
            "已选择 ✓" if selected else "选择这条路线", "primary" if not selected else "secondary", size="sm"
        )
        btn.setEnabled(not selected)
        route_id = str(route.get("id"))
        btn.clicked.connect(lambda _=False, rid=route_id: self._choose_route(rid))
        foot.addWidget(btn)
        card.box.addLayout(foot)
        return card

    # ------------------------------------------------------------------ step 3: components
    def _view_components(self) -> None:
        plan = self._plan
        if not plan:
            card = Card()
            card.box.addWidget(label("还没有选择路线", "h2"))
            card.box.addWidget(
                label("先回到上一步选一条路线，这里会列出每个组件可用的本机模型与下载选项。", "muted", wrap=True)
            )
            back = make_button("← 返回选择路线", "primary", size="sm")
            back.clicked.connect(lambda: self._go_step(2))
            card.box.addWidget(back, 0, Qt.AlignmentFlag.AlignLeft)
            self.body.addWidget(card)
            return

        route = plan.get("route") or {}
        head = Card(margins=(16, 13, 16, 13), spacing=4)
        head.box.addWidget(label(f"为「{route.get('name')}」挑选组件", "h2"))
        head.box.addWidget(
            label(
                "每项优先复用本机已装模型；也可以改选目录里的可下载模型，或暂时跳过。点击选项即保存选择。",
                "small",
                wrap=True,
            )
        )
        self.body.addWidget(head)

        for comp in plan.get("components") or []:
            self.body.addWidget(self._component_card(comp))

        totals = plan.get("totals") or {}
        summary = Card(margins=(16, 13, 16, 13), spacing=5)
        summary.box.addWidget(label("本次选择汇总", "h2"))
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(badge(f"本机就绪 {int(totals.get('ready') or 0)} 项", "green"))
        row.addWidget(
            badge(
                f"待部署 {int(totals.get('deploy') or 0)} 项 · {fmt_gb(totals.get('download_gb'), 2)}",
                "blue" if int(totals.get("deploy") or 0) else "gray",
            )
        )
        row.addWidget(badge(f"跳过 {int(totals.get('skipped') or 0)} 项", "gray"))
        if int(totals.get("manual") or 0):
            row.addWidget(badge(f"需手动准备 {int(totals['manual'])} 项", "amber"))
        if int(totals.get("unavailable") or 0):
            row.addWidget(badge(f"不可用 {int(totals['unavailable'])} 项", "red"))
        row.addStretch(1)
        row.addWidget(
            label(
                f"预计下载 {fmt_gb(totals.get('download_gb'), 2)} · "
                f"约 {float(totals.get('eta_minutes') or 0):g} 分钟 · "
                f"目标盘 {totals.get('disk_mount') or ''} 剩余 {fmt_gb(totals.get('disk_free_gb'))}",
                "small",
            )
        )
        summary.box.addLayout(row)
        for warning in plan.get("warnings") or []:
            summary.box.addWidget(label("• " + str(warning), "warn", wrap=True))
        self.body.addWidget(summary)

    def _component_card(self, comp: dict[str, Any]) -> QWidget:
        card = Card(margins=(16, 13, 16, 13), spacing=7)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(str(comp.get("title") or comp.get("id")), "h2"))
        top.addWidget(badge("必需", "lime") if comp.get("required") else badge("可选", "gray"))
        status_text, status_tone = COMPONENT_STATUS_META.get(str(comp.get("status")), (str(comp.get("status")), "gray"))
        top.addWidget(badge(status_text, status_tone))
        top.addStretch(1)
        top.addWidget(label(str(comp.get("category_name") or comp.get("category") or ""), "small"))
        card.box.addLayout(top)
        if comp.get("purpose"):
            card.box.addWidget(label(str(comp["purpose"]), "muted", wrap=True))

        options = comp.get("options") or []
        selected = comp.get("selected") or {}
        if options:
            for opt in options:
                card.box.addWidget(self._option_row(str(comp.get("id")), opt, opt.get("key") == selected.get("key")))
        else:
            card.box.addWidget(label("暂无可用选项。", "small", wrap=True))

        row = QHBoxLayout()
        row.setSpacing(8)
        note = str(comp.get("note") or "")
        if note:
            tone = "warn" if comp.get("status") in {"unavailable", "deploy", "manual"} else "small"
            row.addWidget(label("提示：" + note, tone, wrap=True), 1)
        else:
            row.addStretch(1)
        comp_id = str(comp.get("id"))
        if comp.get("status") == "skipped":
            restore = make_button("恢复此项", "secondary", size="xs", icon_name="refresh")
            restore.clicked.connect(lambda _=False, cid=comp_id: self._set_choice(cid, ""))
            row.addWidget(restore, 0, Qt.AlignmentFlag.AlignBottom)
        else:
            skip_btn = make_button("暂时跳过", "ghost", size="xs")
            skip_btn.clicked.connect(lambda _=False, cid=comp_id: self._set_choice(cid, "skip"))
            row.addWidget(skip_btn, 0, Qt.AlignmentFlag.AlignBottom)
        card.box.addLayout(row)
        return card

    def _option_row(self, component_id: str, opt: dict[str, Any], selected: bool) -> QWidget:
        frame = QFrame()
        frame.setObjectName("optRow")
        if selected:
            frame.setStyleSheet(
                "QFrame#optRow { background: rgba(217,255,91,0.06); border: 1px solid #d9ff5b; border-radius: 10px; }"
            )
        else:
            frame.setStyleSheet(
                "QFrame#optRow { background: #0a111b; border: 1px solid #151f2c; border-radius: 10px; }"
            )
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(12, 9, 12, 9)
        lay.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(str(opt.get("label") or opt.get("name") or ""), "h3"))
        kind = str(opt.get("kind") or "")
        if kind == "tool":
            top.addWidget(badge("本机已安装 · 无需下载", "green"))
            if opt.get("version"):
                top.addWidget(badge(f"版本 {opt.get('version')}", "cyan"))
        elif kind == "local":
            top.addWidget(badge("零下载 · 复用本机", "green"))
            if opt.get("role"):
                top.addWidget(badge(str(opt.get("role")), "cyan"))
        else:
            fit = str(opt.get("fit") or "")
            top.addWidget(badge(str(opt.get("fit_label") or fit or "—"), FIT_TONE.get(fit, "gray")))
            if opt.get("installed"):
                top.addWidget(badge("已部署", "green"))
            if opt.get("community_pick"):
                top.addWidget(badge("社区口碑精选", "lime"))
            if str(opt.get("source_type") or "") == "community":
                top.addWidget(badge("社区无审查", "purple"))
        top.addStretch(1)
        col.addLayout(top)

        if kind == "tool":
            sub = str(opt.get("path") or "")
            if sub:
                col.addWidget(label(sub, "small", wrap=True, selectable=True))
            desc = str(opt.get("description") or "")
            if desc:
                col.addWidget(label(desc, "muted", wrap=True))
        elif kind == "local":
            sub = f"{fmt_gb(opt.get('size_gb'), 2)} · {opt.get('runtime') or '—'}"
            if opt.get("path"):
                sub += f" · {opt.get('path')}"
            col.addWidget(label(sub, "small", wrap=True, selectable=True))
        else:
            sub = (
                f"{fmt_gb(opt.get('size_gb'), 2)} · 约 {float(opt.get('eta_minutes') or 0):g} 分钟 · "
                f"运行时 {opt.get('runtime') or '—'}"
            )
            col.addWidget(label(sub, "small", wrap=True))
            desc = str(opt.get("description") or "")
            if desc:
                snippet = desc if len(desc) <= 150 else desc[:150] + "…"
                col.addWidget(label(snippet, "muted", wrap=True))
            warnings = opt.get("warnings") or []
            if warnings:
                col.addWidget(label("；".join(str(w) for w in warnings), "small", wrap=True))
            reasons = opt.get("reasons") or []
            if not opt.get("usable") and reasons:
                col.addWidget(label("；".join(str(r) for r in reasons), "error", wrap=True))
        lay.addLayout(col, 1)

        if selected:
            btn = make_button("已选择 ✓", "secondary", size="xs")
            btn.setEnabled(False)
        else:
            btn = make_button("选择", "primary", size="xs")
            opt_key = str(opt.get("key"))
            btn.clicked.connect(lambda _=False, cid=component_id, key=opt_key: self._set_choice(cid, key))
        lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        return frame

    # ------------------------------------------------------------------ step 4: install
    def _view_install(self) -> None:
        head = Card(margins=(16, 13, 16, 13), spacing=4)
        head.box.addWidget(label("安装部署", "h2"))
        head.box.addWidget(
            label(
                "平台会自动执行七阶段流水线：环境预检 → 准备运行时 → 下载模型 → 配置与扩展 → "
                "安装依赖 → 启动服务 → 服务验证。"
                "可以随时离开此页，部署会在后台继续。",
                "small",
                wrap=True,
            )
        )
        self.body.addWidget(head)

        result = self._deploy_result or {}
        errors = result.get("errors") or []
        if errors:
            err_card = Card(margins=(16, 12, 16, 12), spacing=5)
            err_card.box.addWidget(label("以下部署任务创建失败", "h2"))
            for item in errors:
                err_card.box.addWidget(
                    label(f"• {item.get('name') or item.get('model_id')}：{item.get('error')}", "error", wrap=True)
                )
            self.body.addWidget(err_card)

        if not self._deploy_status:
            card = Card()
            card.box.addWidget(label("无需下载安装", "h2"))
            card.box.addWidget(
                label("所选组件全部复用本机已有模型，或已暂时跳过。可以直接进入下一步。", "muted", wrap=True)
            )
            self.body.addWidget(card)
        else:
            for dep in self._deploy_status:
                self.body.addWidget(self._deploy_card(dep))
            actions = QHBoxLayout()
            actions.addStretch(1)
            open_deploy = make_button("去部署中心查看完整日志 →", "secondary", size="sm")
            open_deploy.clicked.connect(lambda: self.ctx.navigate("deploy"))
            actions.addWidget(open_deploy)
            self.body.addLayout(actions)

        reused = [
            c
            for c in (self._plan or {}).get("components") or []
            if c.get("status") == "ready" and (c.get("selected") or {}).get("kind") == "local"
        ]
        if reused:
            card = Card(object_name="cardFlat", margins=(16, 12, 16, 12), spacing=5)
            card.box.addWidget(label("直接复用本机模型（无需下载）", "h3"))
            for comp in reused:
                sel = comp.get("selected") or {}
                row = QHBoxLayout()
                row.setSpacing(6)
                row.addWidget(badge("✓", "green"))
                row.addWidget(label(str(comp.get("title") or ""), "muted"))
                row.addWidget(label(str(sel.get("name") or ""), "h3"))
                row.addWidget(label(fmt_gb(sel.get("size_gb"), 2), "small"))
                row.addStretch(1)
                card.box.addLayout(row)
            self.body.addWidget(card)

        skipped = result.get("skipped") or []
        if skipped:
            card = Card(object_name="cardFlat", margins=(16, 12, 16, 12), spacing=5)
            card.box.addWidget(label("已跳过 / 已存在", "h3"))
            for item in skipped:
                card.box.addWidget(
                    label(
                        f"• {item.get('name') or item.get('model_id')}：{item.get('reason') or '已存在'}",
                        "small",
                        wrap=True,
                    )
                )
            self.body.addWidget(card)

    def _deploy_card(self, dep: dict[str, Any]) -> QWidget:
        card = Card(margins=(16, 12, 16, 12), spacing=6)
        status = str(dep.get("status") or "")
        status_text, tone = DEPLOY_STATUS_META.get(status, (status or "未知", "gray"))
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label(str(dep.get("model_name") or dep.get("model_id") or ""), "h2"))
        if dep.get("component_title"):
            top.addWidget(label(str(dep.get("component_title")), "small"))
        top.addWidget(badge(status_text, tone))
        top.addStretch(1)
        top.addWidget(label(f"{int(dep.get('progress') or 0)}%", "h3"))
        card.box.addLayout(top)
        bar = ProgressBar(
            int(dep.get("progress") or 0), "lime" if tone == "green" else ("red" if tone == "red" else "cyan")
        )
        card.box.addWidget(bar)
        stage = STAGE_TITLES.get(str(dep.get("current_stage") or ""), str(dep.get("current_stage") or ""))
        if dep.get("error"):
            card.box.addWidget(label(f"失败原因：{dep.get('error')}", "error", wrap=True))
        elif stage:
            card.box.addWidget(label(f"当前阶段：{stage}", "small"))
        elif status == "succeeded":
            card.box.addWidget(label("部署完成，服务已启动并通过验证。", "ok", wrap=True))
        elif status == "queued":
            card.box.addWidget(label("排队中，等待执行…", "small"))
        return card

    # ------------------------------------------------------------------ step 5: finish
    def _view_finish(self) -> None:
        state = self._state
        plan = self._plan or {}
        detected = self._detected or {}
        completed = state.get("status") == "completed"
        totals = detected.get("totals") or {}
        route_name = str((plan.get("route") or {}).get("name") or "")

        hero = Card(object_name="hero", margins=(24, 20, 24, 20), spacing=8)
        hero.box.addWidget(label("环境已就绪" if completed else "引导完成", "heroTitle"))
        hero.box.addWidget(
            label(
                f"路线：{route_name or '未选择'} · 本机模型 {int(totals.get('models') or 0)} 个 · "
                f"就绪工具 {int(totals.get('tools_ready') or 0)}/{int(totals.get('tools_total') or 0)}",
                "muted",
                wrap=True,
            )
        )
        self.body.addWidget(hero)

        comps = plan.get("components") or []
        if comps:
            card = Card()
            card.box.addWidget(label("组件清单", "h2"))
            for comp in comps:
                row = QHBoxLayout()
                row.setSpacing(6)
                row.addWidget(label(str(comp.get("title") or comp.get("id")), "h3"))
                status_text, tone = COMPONENT_STATUS_META.get(
                    str(comp.get("status")), (str(comp.get("status")), "gray")
                )
                row.addWidget(badge(status_text, tone))
                sel = comp.get("selected") or {}
                row.addWidget(label(str(sel.get("name") or "—"), "muted"))
                row.addStretch(1)
                card.box.addLayout(row)
            self.body.addWidget(card)

        card = Card()
        card.box.addWidget(label("接下来把本地模型用起来", "h2"))
        actions = [
            ("与本地模型对话 / 生成图片", "在工作台里直接和已装好的文本、图像模型交互。", "workbench", "打开工作台"),
            (
                "接入编程工具",
                "把本地文本模型一键写入 DSH、Claude Code、Codex、OpenClaw、OpenCode。",
                "coding_tools",
                "去编程接入",
            ),
            (
                "作为 MCP 下游供外部 Agent 调用",
                "向 Claude Desktop / Cursor 等外部代理开放模型管理与工作台能力。",
                "mcp",
                "配置 MCP",
            ),
            (
                "管理已装模型（启停 / 卸载 / 日志）",
                "统一查看平台托管模型与本机扫描接入的第三方模型。",
                "models",
                "打开模型库",
            ),
        ]
        for title, desc, key, btn_text in actions:
            row = QHBoxLayout()
            row.setSpacing(10)
            col = QVBoxLayout()
            col.setSpacing(1)
            col.addWidget(label(title, "h3"))
            col.addWidget(label(desc, "small", wrap=True))
            row.addLayout(col, 1)
            btn = make_button(btn_text, "secondary", size="sm")
            btn.clicked.connect(lambda _=False, k=key: self.ctx.navigate(k))
            row.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            card.box.addLayout(row)
        self.body.addWidget(card)
