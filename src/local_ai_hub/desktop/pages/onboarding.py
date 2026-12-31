"""环境引导页：首启分步向导（硬件体检 → 本机检测 → 用途与档位 → 推荐清单 → 一键安装 → 开始使用）。

页面只通过 ``self.onboarding``（契约 §5 的 OnboardingService 方法）与 ``self.container``
交互，不依赖核心实现的私有属性。
"""

from __future__ import annotations

import contextlib
import json
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QProgressBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...model_trials import (
    DISK_SPILL_CONSENT_TEXT,
    DISK_SPILL_RISK_DETAIL,
    config_uses_disk_streaming,
)
from ..hardware_advice import PersonalizedAdviceCard
from ..links import GITHUB_REPO_URL, open_github_repo
from ..widgets import (
    Card,
    CheckBox,
    FlowLayout,
    ProgressBar,
    ResponsiveGrid,
    ScrollPage,
    StatCard,
    badge,
    chips,
    fmt_gb,
    fmt_time,
    hline,
    info_grid,
    label,
    make_button,
)
from ..workers import run_task
from .simple import friendly_error

# v0.15.0 简单模式极简向导：三张人话用途卡片，id 对应后端引导用途（guide purposes）。
SIMPLE_PURPOSE_CARDS: list[tuple[str, str, str]] = [
    ("text_code", "文本与写作", "写文案、问问题、翻译、出主意，也为 AI 漫剧和交给 AI 准备文本模型。"),
    ("image", "画一张图", "用一句话描述想要的画面，AI 帮你画出来。"),
    ("drama", "做 AI 漫剧", "写一句想法、选个题材，一步步带你做出漫剧。"),
]

#: 简单模式不部署的可选进阶组件：3D 生成、Blender、blender-mcp（专业模式仍可选择）。
SIMPLE_OPTIONAL_SKIP_COMPONENTS: frozenset[str] = frozenset({"3d", "blender", "blender_mcp"})
SIMPLE_DEFAULT_PURPOSES: dict[str, bool] = {"text_code": True, "image": True, "drama": False}
#: 专业模式“全选所有用途”排除的低配组合用途：与文本/图像/视频重复，避免重复下载。
PROFESSIONAL_BULK_EXCLUDED_PURPOSES: frozenset[str] = frozenset({"light"})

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
    "paused": ("已暂停", "amber"),
    "missing": ("记录丢失", "gray"),
}
ACTIVE_STATUSES = {"queued", "running"}
PAUSABLE_STATUSES = {"queued", "running", "paused"}
CANCELABLE_STATUSES = {"queued", "running", "paused"}

COMPONENT_STATUS_META = {
    "ready": ("本机已就绪", "green"),
    "deploy": ("需要部署", "blue"),
    "manual": ("需手动准备", "amber"),
    "skipped": ("已跳过", "gray"),
    "unavailable": ("不可用", "red"),
}

FIT_TONE = {"ideal": "green", "good": "cyan", "tight": "amber", "insufficient": "red"}
TRIAL_CATEGORY_LABELS = {"image": "图像", "video": "视频", "3d": "3D"}
TRIAL_STATUS_META = {
    "queued": ("排队中", "gray"),
    "downloading": ("下载/安装中", "blue"),
    "testing": ("实测中", "cyan"),
    "done": ("实测完成", "green"),
    "failed": ("失败", "red"),
    "cancelled": ("已取消", "gray"),
}

COMPAT_TONE = {
    "supported": "green",
    "degraded": "amber",
    "unsupported": "red",
    "local": "green",
    "manual": "gray",
    "none": "gray",
}

FIT_META_LABEL = {
    "ideal": "全量驻留",
    "good": "可运行 · 需卸载",
    "tight": "勉强可运行",
    "insufficient": "硬件不满足",
}

# 完成页直达入口刷新时需要标记为过期的页面。
STALE_KEYS = (
    "dashboard",
    "models",
    "workbench",
    "drama",
    "coding_tools",
    "assistant",
    "deploy",
    "mcp",
    "external_mcp",
)

STEP_VIEWS = ("welcome", "detect", "purpose", "plan", "install", "finish")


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
        self._verify: dict[str, Any] | None = None
        self._busy_action: str | None = None
        self._restore_scroll: int | None = None
        self._recheck_toast_pending = False
        self._poll = QTimer(self)
        self._poll.setInterval(1500)
        self._poll.timeout.connect(self._poll_deployments)
        # 引导末尾「模型建议 + 可选实测」：状态保存在 backend/model_trials.json，
        # 这里只做轻量轮询与可视化。
        self._trial_options: dict[str, Any] | None = None
        self._trial_state: dict[str, Any] | None = None
        self._trial_checks: dict[str, bool] = {}
        self._trial_polling = False
        self._trial_epoch = 0
        self._trial_upload_busy = False
        self._trial_summary_label: Any = None
        self._trial_start_btn: Any = None
        self._trial_disk_risk_note: Any = None
        # 只有选中配置存在写入磁盘风险（fit.uses_disk_streaming）时才要求勾选知情确认。
        self._trial_disk_ack: bool = False
        self._trial_disk_ack_cb: Any = None
        self._trial_poll = QTimer(self)
        self._trial_poll.setInterval(800)
        self._trial_poll.timeout.connect(self._poll_trials)
        # v0.15.0 简单模式极简向导内部状态。
        self._simple_phase: str = "purpose"
        self._simple_purposes: dict[str, bool] = dict(SIMPLE_DEFAULT_PURPOSES)
        self._simple_busy = False

    # ------------------------------------------------------------------ lifecycle
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        params = params or {}
        step = params.get("step")
        self._load(step=int(step) if step is not None else None)

    def on_hide(self) -> None:
        self._poll.stop()
        self._trial_poll.stop()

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
            self._render_loading_skeleton()

        def _work() -> dict[str, Any]:
            ob = self.onboarding
            state = ob.state()
            detected = ob.detect(refresh=force_detect)
            routes: list[dict[str, Any]] = []
            with contextlib.suppress(Exception):
                routes = ob.routes(detected) or []
            plan: dict[str, Any] | None = None
            with contextlib.suppress(Exception):
                plan = ob.plan(detected=detected)
            deploy_status: list[dict[str, Any]] = []
            with contextlib.suppress(Exception):
                deploy_status = ob.deployment_status() or []
            trial_options: dict[str, Any] | None = None
            with contextlib.suppress(Exception):
                trial_options = ob.model_trial_options()
            trial_state: dict[str, Any] | None = None
            with contextlib.suppress(Exception):
                trial_state = ob.trial_status()
            target_step: int | None = None
            if step is not None:
                target_step = max(0, min(len(STEP_VIEWS) - 1, int(step)))
                with contextlib.suppress(Exception):
                    state = ob.set_step(target_step)
            return {
                "state": state,
                "detected": detected,
                "routes": routes,
                "plan": plan,
                "deploy_status": deploy_status,
                "trial_options": trial_options,
                "trial_state": trial_state,
                "step": target_step,
            }

        def _ok(data: dict[str, Any]) -> None:
            self._loading = False
            if token != self._token:
                return
            if data.get("step") is not None:
                self._step = int(data["step"])
                self._restore_scroll = None
            elif not self._loaded:
                self._step = self._restore_step(data.get("state") or {})
            self._apply(data)
            self._loaded = True
            self._render()
            if self._recheck_toast_pending:
                self._recheck_toast_pending = False
                self.ctx.toast(self._machine_toast_text(), "info", 2800)
            if self._step == 4 and self._has_active_deploys():
                self._poll.start()
            else:
                self._poll.stop()
            self._sync_trial_poll()

        def _err(message: str) -> None:
            self._loading = False
            if token != self._token:
                return
            self._recheck_toast_pending = False
            if not self._loaded:
                self.error(message, retry=lambda: self._load())
            else:
                self.ctx.toast(f"引导页加载失败：{message}", "error", 3600)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _render_loading_skeleton(self) -> None:
        """First-launch loading view: progress bar + skeleton bars instead of a lone grey line.

        The first detect scans the hardware and the model library, which can take a
        few seconds on cold start; show what is happening so the window never looks
        blank/frozen.
        """

        if self._is_simple():
            self.clear()
            hero = Card(object_name="hero", margins=(24, 20, 24, 20), spacing=8)
            hero.box.addWidget(label("正在为你准备…", "heroTitle", wrap=True))
            hero.box.addWidget(label("先看看这台电脑上已经有什么，马上就好。", "muted", wrap=True))
            self.body.addWidget(hero)
            self.body.addStretch(1)
            return

        self.clear()
        hero = Card(object_name="hero", margins=(24, 20, 24, 20), spacing=8)
        hero.box.addWidget(label("正在为你准备首启体检…", "heroTitle", wrap=True))
        hero.box.addWidget(label("正在检测本机硬件与已安装的 AI 资产…", "muted", wrap=True))
        hero.box.addWidget(label("全程只做检测：不会修改文件，也不会自动下载或安装任何内容。", "small", wrap=True))
        self.body.addWidget(hero)

        card = Card(margins=(16, 16, 16, 16), spacing=12)
        card.box.addWidget(label("检测进行中", "h2"))
        bar = ProgressBar(0, "lime")
        bar.setObjectName("skeletonProgress")
        bar.setRange(0, 0)  # indeterminate: busy animation, no fake percentage
        bar.setTextVisible(False)
        bar.setFixedHeight(8)
        card.box.addWidget(bar)
        for num, text in (
            ("①", "识别显卡、显存、内存与数据盘"),
            ("②", "扫描已安装的模型（ComfyUI、Ollama、HuggingFace、llama.cpp 与本地模型目录）"),
            ("③", "检测工具链（Python、Git、FFmpeg、Blender 等）"),
        ):
            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(8)
            rl.addWidget(label(num, "h3"), 0, Qt.AlignmentFlag.AlignTop)
            rl.addWidget(label(text, "muted", wrap=True), 1)
            card.box.addWidget(row)
        # Placeholder bars hint at the content that will appear once detection finishes.
        for ratio in (92, 74, 56):
            line = QWidget()
            ll = QHBoxLayout(line)
            ll.setContentsMargins(0, 0, 0, 0)
            ll.setSpacing(0)
            skeleton = QFrame()
            skeleton.setObjectName("skeletonBar")
            skeleton.setFixedHeight(10)
            ll.addWidget(skeleton, ratio)
            ll.addStretch(100 - ratio)
            card.box.addWidget(line)
        card.box.addWidget(
            label(
                "首次检测会逐目录扫描模型文件，通常只需几秒，模型较多时稍久；请稍候，无需重复点击。",
                "small",
                wrap=True,
            )
        )
        self.body.addWidget(card)
        self.body.addStretch(1)

    def _restore_step(self, state: dict[str, Any]) -> int:
        status = str(state.get("status") or "not_started")
        saved = int(state.get("step") or 0)
        if status in {"in_progress", "completed"}:
            return max(0, min(len(STEP_VIEWS) - 1, saved))
        return 0

    def _apply(self, data: dict[str, Any]) -> None:
        self._state = data.get("state") or {}
        self._detected = data.get("detected")
        self._routes = data.get("routes") or []
        self._plan = data.get("plan")
        self._deploy_status = data.get("deploy_status") or []
        if data.get("trial_options") is not None:
            self._trial_options = data["trial_options"]
        if data.get("trial_state") is not None:
            self._trial_state = data["trial_state"]
        self._sync_trial_checks()
        saved_purposes = [str(p) for p in (self._state.get("purposes") or [])]
        if saved_purposes:
            for pid, _title, _desc in SIMPLE_PURPOSE_CARDS:
                self._simple_purposes[pid] = pid in saved_purposes
        else:
            # 重置/重跑后后端不再保留旧选择，界面也回到默认两项，避免沿用旧全选状态。
            self._simple_purposes = dict(SIMPLE_DEFAULT_PURPOSES)

    def _landing_page_key(self) -> str:
        """Post-wizard landing: 首页 in simple mode, 工作台 in professional mode."""
        try:
            simple = self._is_simple()
        except Exception:  # noqa: BLE001 - lightweight test stubs have no container
            simple = False
        return "dashboard" if simple else "workbench"

    def _is_simple(self) -> bool:
        """简单模式走极简向导；只有显式 complex 才保留原 6 步技术向导。"""

        if self.container is None:
            return True
        try:
            mode = str(self.container.settings.get().get("mode") or "simple")
        except Exception:  # noqa: BLE001
            return True
        return mode != "complex"

    def _plain_risk_label(self, text: object) -> str:
        """简单模式下把落盘/流式类技术标签收敛成一句人话提示。

        专业模式保留后端原始标签（含 SSD 流式、页面文件等术语）；简单模式
        只保留“可能写入磁盘”这一条风险信息，避免堆术语。
        """

        raw = str(text or "")
        if not self._is_simple():
            return raw
        if any(mark in raw for mark in ("写入磁盘", "流式", "页面文件", "spill")):
            return "可能写入磁盘"
        return raw

    def _reload_plan(self, *, quiet: bool = True) -> None:
        """Inline refresh of state + plan + deployments without a full detect."""

        if self._loading:
            return
        self._loading = True
        self._token += 1
        token = self._token

        def _work() -> dict[str, Any]:
            ob = self.onboarding
            state = ob.state()
            plan: dict[str, Any] | None = None
            with contextlib.suppress(Exception):
                plan = ob.plan()
            deploy_status: list[dict[str, Any]] = []
            with contextlib.suppress(Exception):
                deploy_status = ob.deployment_status() or []
            return {"state": state, "plan": plan, "deploy_status": deploy_status}

        def _ok(data: dict[str, Any]) -> None:
            self._loading = False
            if token != self._token:
                return
            self._apply(data)
            self._render()

        def _err(message: str) -> None:
            self._loading = False
            if token != self._token:
                return
            self.ctx.toast(f"刷新推荐清单失败：{message}", "error", 3200)

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ derived accessors
    def _compat_summary(self) -> dict[str, Any]:
        return (self._detected or {}).get("compatibility") or {}

    def _compat_badge(self) -> QWidget | None:
        compat = self._compat_summary()
        label_text = str(compat.get("label") or "").strip()
        if not label_text:
            return None
        return badge(label_text, "green" if compat.get("level") == "supported" else "amber")

    def _state_purposes(self) -> list[str]:
        return [str(p) for p in (self._state.get("purposes") or [])]

    def _plan_purposes(self) -> list[dict[str, Any]]:
        plan = self._plan or {}
        purposes = plan.get("purposes")
        if isinstance(purposes, list) and purposes:
            return purposes
        # 旧服务回退：从 onboarding.purposes() 读取。
        with contextlib.suppress(Exception):
            fetched = self.onboarding.purposes()
            if isinstance(fetched, list):
                return fetched
        return []

    def _tier_defs(self) -> list[dict[str, Any]]:
        plan = self._plan or {}
        tiers = plan.get("tiers")
        if isinstance(tiers, list) and tiers:
            return tiers
        return []

    def _purpose_names(self) -> dict[str, str]:
        """Map purpose id → human-readable Chinese name for display (never show raw ids)."""

        names: dict[str, str] = {}
        for purpose in self._plan_purposes():
            if isinstance(purpose, dict) and purpose.get("id"):
                names[str(purpose["id"])] = str(purpose.get("name") or purpose["id"])
        return names

    # ------------------------------------------- purpose step: real detection state
    def _detection(self) -> dict[str, Any]:
        """Machine-level detection summary (service ``detect_summary`` or derived fallback)."""

        plan = self._plan or {}
        det = plan.get("detection")
        if isinstance(det, dict) and det:
            return det
        state_det = self._state.get("detection")
        if isinstance(state_det, dict) and state_det:
            return state_det
        raw = self._detected or {}
        tools = [t for t in (raw.get("tools") or []) if isinstance(t, dict)]
        models = [m for m in (raw.get("models") or []) if isinstance(m, dict)]
        cats = [c for c in (raw.get("categories") or []) if isinstance(c, dict)]
        return {
            "models_categories_ready": len(cats),
            "models_count": len(models),
            "models_size_gb": round(sum(float(m.get("size_gb") or 0.0) for m in models), 2),
            "tools_ready": sum(1 for t in tools if t.get("status") == "ready"),
            "tools_total": len(tools),
            "missing_tools": [
                {"id": t.get("id"), "name": t.get("name") or t.get("id"), "status": t.get("status") or "missing"}
                for t in tools
                if t.get("status") != "ready"
            ],
        }

    def _machine_toast_text(self) -> str:
        det = self._detection()
        missing = [
            str(m.get("id") or m.get("name") or "") for m in (det.get("missing_tools") or []) if isinstance(m, dict)
        ]
        text = (
            f"检测完成：模型类 {int(det.get('models_categories_ready') or 0)} 类已就绪 · "
            f"工具 {int(det.get('tools_ready') or 0)}/{int(det.get('tools_total') or 0)} 就绪"
        )
        if missing:
            text += "；未安装：" + "、".join(m for m in missing if m)
        return text

    def _recheck_machine(self) -> None:
        """「重新检测本机」：强制重新探测工具与模型，刷新本页与推荐清单。"""

        if self._loading:
            return
        self._recheck_toast_pending = True
        self._load(step=self._step, force_detect=True, quiet=True)

    def _tool_row_map(self, purpose: dict[str, Any]) -> dict[str, dict[str, Any]]:
        rows: dict[str, dict[str, Any]] = {}
        for row in purpose.get("tool_status") or []:
            if isinstance(row, dict) and row.get("id"):
                rows[str(row["id"])] = row
        return rows

    def _tool_badge(self, purpose: dict[str, Any], tool_id: Any) -> QWidget:
        """Tool badge showing real detection state (never a bare id-only gray chip)."""

        tid = str(tool_id)
        row = self._tool_row_map(purpose).get(tid)
        if row is None:
            raw_tool = next(
                (
                    t
                    for t in ((self._detected or {}).get("tools") or [])
                    if isinstance(t, dict) and str(t.get("id")) == tid
                ),
                None,
            )
            if raw_tool is None:
                item = badge(f"? {tid} 未检测", "gray")
                item.setToolTip("本机检测结果里没有该工具的记录，可点「重新检测本机」刷新。")
                return item
            row = {
                "id": tid,
                "name": raw_tool.get("name") or tid,
                "status": raw_tool.get("status") or "unknown",
                "path": raw_tool.get("path") or "",
                "version": raw_tool.get("version") or "",
                "detail": raw_tool.get("detail") or raw_tool.get("install_hint") or "",
                "install": {},
            }
        status = str(row.get("status") or "unknown")
        if status == "ready":
            item = badge(f"✓ {tid} 已检测", "green")
            tip_bits = [str(row.get("name") or tid)]
            if row.get("version"):
                tip_bits.append(f"版本 {row.get('version')}")
            if row.get("path"):
                tip_bits.append(str(row.get("path")))
            if row.get("detail"):
                tip_bits.append(str(row.get("detail")))
            item.setToolTip(" · ".join(tip_bits))
            return item
        if status == "warn":
            item = badge(f"! {tid} 有告警", "amber")
            item.setToolTip(str(row.get("detail") or "检测到该工具但有告警，可点「重新检测本机」或到诊断页查看。"))
            return item
        install = row.get("install") or {}
        item = badge(f"! {tid} 未安装", "amber")
        tip_bits = [
            x
            for x in (
                str(row.get("detail") or ""),
                str(install.get("command") or ""),
                str(install.get("url") or ""),
                str(install.get("note") or ""),
            )
            if x
        ]
        item.setToolTip("\n".join(tip_bits) or "未检测到该工具。")
        return item

    def _component_state(self, comp: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """Normalized real detection state for a purpose component.

        Uses the service-provided status when present; for older payloads / stubs
        it infers from live detection (local model / installed tool) instead of
        guessing from ``required``.
        """

        status = str(comp.get("status") or "")
        if status in {"ready", "ready_tool", "deploy", "manual", "missing_tool", "unavailable"}:
            return status, comp
        detected = self._detected or {}
        cid = str(comp.get("id") or "")
        tool_id = str(comp.get("tool_id") or "")
        if tool_id:
            tool = next(
                (t for t in (detected.get("tools") or []) if isinstance(t, dict) and str(t.get("id")) == tool_id),
                None,
            )
            if tool is not None and tool.get("status") == "ready":
                return "ready_tool", {
                    "reuse_name": tool.get("name") or tool_id,
                    "detail": " · ".join(x for x in (str(tool.get("path") or ""), str(tool.get("detail") or "")) if x),
                }
            return "missing_tool", {"detail": str((tool or {}).get("detail") or "")}
        models = [
            m
            for m in (detected.get("models") or [])
            if isinstance(m, dict) and str(m.get("category") or "") == cid and m.get("standalone", True)
        ]
        if models:
            best = models[0]
            display = str(best.get("display_name") or best.get("name") or "")
            detail_bits = [f"复用本机 · {display}"]
            if best.get("recommendation_note"):
                detail_bits.append(str(best.get("recommendation_note")))
            return "ready", {
                "reuse_name": display,
                "display_name": display,
                "detail": " · ".join(detail_bits),
                "note": str(best.get("recommendation_note") or ""),
                "size_gb": best.get("size_gb"),
            }
        tool = next(
            (t for t in (detected.get("tools") or []) if isinstance(t, dict) and str(t.get("id")) == cid),
            None,
        )
        if tool is not None:
            if tool.get("status") == "ready":
                return "ready_tool", {
                    "reuse_name": tool.get("name") or cid,
                    "detail": " · ".join(x for x in (str(tool.get("path") or ""), str(tool.get("detail") or "")) if x),
                }
            return "missing_tool", {"detail": str(tool.get("detail") or "")}
        return "unknown", {}

    def _component_badge(self, comp: dict[str, Any]) -> QWidget:
        status, info = self._component_state(comp)
        title = str(comp.get("title") or comp.get("id") or "")
        required = bool(comp.get("required"))
        optional = "" if required else "（可选）"
        if status == "ready":
            reuse = str(info.get("reuse_name") or "")
            h3_tag = ""
            if "H3" in reuse and "NVFP4" in reuse:
                h3_tag = " · H3 NVFP4"
            elif "H3" in reuse:
                h3_tag = " · H3"
            text, tone = f"✓ {title} · 本机已就绪（复用本机{h3_tag}）{optional}", "green"
        elif status == "ready_tool":
            text, tone = f"✓ {title} · 本机已安装（复用本机）{optional}", "green"
        elif status == "deploy":
            text, tone = f"↓ {title} · 待一键部署{optional}", "cyan"
        elif status == "missing_tool":
            text = f"! {title} · 未安装" + ("（可选）" if not required else "（需手动安装）")
            tone = "amber"
        elif status == "manual":
            text, tone = f"! {title} · 需手动安装{optional}", "amber"
        elif status == "unavailable":
            text, tone = f"! {title} · 暂无可用方案{optional}", "amber"
        else:
            text, tone = f"? {title} · 待检测{optional}", "gray"
        item = badge(text, tone)
        detail = str(info.get("detail") or "")
        if status == "missing_tool":
            install = (info if info is not comp else comp).get("install") or {}
            extra = "；".join(str(x) for x in (install.get("command"), install.get("url"), install.get("note")) if x)
            if extra:
                detail = (detail + "\n" if detail else "") + extra
        if detail:
            item.setToolTip(detail)
        return item

    def _purpose_summary(self, purpose: dict[str, Any]) -> dict[str, Any]:
        summary = purpose.get("summary")
        if isinstance(summary, dict) and summary:
            return summary
        comps = [c for c in (purpose.get("components") or []) if isinstance(c, dict)]
        states = [self._component_state(c) for c in comps]
        ready = [c for c, (s, _) in zip(comps, states, strict=False) if s in {"ready", "ready_tool"}]
        deploy_rows = [(c, info) for c, (s, info) in zip(comps, states, strict=False) if s == "deploy"]
        tools = [t for t in (purpose.get("tool_status") or []) if isinstance(t, dict)]
        return {
            "components_total": len(comps),
            "components_ready": len(ready),
            "reuse_count": len(ready),
            "deploy_count": len(deploy_rows),
            "download_gb": round(sum(float((info or {}).get("size_gb") or 0.0) for _, info in deploy_rows), 2),
            "tools_total": len(tools),
            "tools_ready": sum(1 for t in tools if t.get("status") == "ready"),
            "missing_tools": [str(t.get("id")) for t in tools if t.get("status") != "ready"],
            "ready_titles": [str(c.get("title") or c.get("id") or "") for c in ready],
        }

    def _purpose_legend_card(self) -> QWidget:
        det = self._detection()
        card = Card(object_name="cardFlat", margins=(16, 12, 16, 12), spacing=6)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("本机检测", "h3"))
        top.addStretch(1)
        recheck_btn = make_button("重新检测本机", "secondary", size="xs", icon_name="refresh")
        recheck_btn.clicked.connect(self._recheck_machine)
        top.addWidget(recheck_btn)
        card.box.addLayout(top)
        models_ready = int(det.get("models_categories_ready") or 0)
        models_count = int(det.get("models_count") or 0)
        models_size = det.get("models_size_gb")
        bits = [f"模型类 {models_ready} 类已就绪"]
        if models_count:
            suffix = f"（{models_count} 项"
            if models_size:
                suffix += f" · {fmt_gb(models_size, 1)}"
            suffix += "）"
            bits[-1] += suffix
        bits.append(f"工具 {int(det.get('tools_ready') or 0)}/{int(det.get('tools_total') or 0)} 就绪")
        # Own full-width row: a wrapping label next to title + button gets squeezed to width 0.
        card.box.addWidget(label(" · ".join(bits), "small", wrap=True))

        missing = [
            str(m.get("id") or m.get("name") or "") for m in (det.get("missing_tools") or []) if isinstance(m, dict)
        ]
        missing = [m for m in missing if m]
        if missing:
            card.box.addWidget(
                label(
                    "未安装工具："
                    + "、".join(missing)
                    + "（不会影响已有模型的复用；缺少的工具会在安装步骤给出安装指引）",
                    "small",
                    wrap=True,
                )
            )

        purposes = self._plan_purposes()
        selected_ids = set(self._state_purposes()) | {str(p.get("id")) for p in purposes if p.get("selected")}
        selected = [p for p in purposes if str(p.get("id")) in selected_ids]
        if selected:
            rank = {
                "ready": 0,
                "ready_tool": 0,
                "deploy": 1,
                "unknown": 2,
                "missing_tool": 3,
                "manual": 3,
                "unavailable": 3,
            }
            merged: dict[str, str] = {}
            for purpose in selected:
                for comp in purpose.get("components") or []:
                    if not isinstance(comp, dict):
                        continue
                    cid = str(comp.get("id") or "")
                    st, _ = self._component_state(comp)
                    if cid not in merged or rank.get(st, 2) < rank.get(merged[cid], 2):
                        merged[cid] = st
            reuse_n = sum(1 for s in merged.values() if s in {"ready", "ready_tool"})
            deploy_n = sum(1 for s in merged.values() if s == "deploy")
            if reuse_n or deploy_n:
                chips_host = QWidget()
                chips_row = FlowLayout(chips_host, margin=0, h_spacing=6, v_spacing=6)
                if reuse_n:
                    chips_row.addWidget(badge(f"✓ 将复用本机已有 {reuse_n} 项，无需下载", "green"))
                if deploy_n:
                    chips_row.addWidget(badge(f"↓ 待一键部署 {deploy_n} 项", "cyan"))
                card.box.addWidget(chips_host)

        card.box.addWidget(
            label(
                "图例：✓ 本机已就绪 / 已安装（直接复用，不下载） · ↓ 待一键部署（安装时自动下载） · "
                "! 未安装或需手动处理 · （可选）= 非必需项",
                "small",
                wrap=True,
            )
        )
        return card

    def _recommended_tier(self) -> dict[str, Any]:
        plan = self._plan or {}
        rec = plan.get("recommended_tier") or self._state.get("recommended_tier") or {}
        return rec if isinstance(rec, dict) else {}

    def _tier_auto(self) -> bool:
        return bool(self._state.get("tier_auto", True))

    def _tier_choice(self) -> str:
        return str(self._state.get("tier_choice") or self._state.get("tier") or "")

    def _plan_models(self) -> list[dict[str, Any]]:
        plan = self._plan or {}
        models = (plan.get("recommendations") or {}).get("models")
        if isinstance(models, list):
            return models
        # 旧服务回退：直接使用 plan.components。
        return [dict(c) for c in (plan.get("components") or [])]

    def _plan_tools(self) -> list[dict[str, Any]]:
        plan = self._plan or {}
        tools = (plan.get("recommendations") or {}).get("tools")
        if isinstance(tools, list):
            return tools
        return list((self._detected or {}).get("tools") or [])

    def _plan_deps(self) -> list[dict[str, Any]]:
        plan = self._plan or {}
        deps = (plan.get("recommendations") or {}).get("dependencies")
        return deps if isinstance(deps, list) else []

    def _plan_reuse(self) -> list[dict[str, Any]]:
        plan = self._plan or {}
        reuse = (plan.get("recommendations") or {}).get("reuse")
        return reuse if isinstance(reuse, list) else []

    def _plan_skipped(self) -> list[dict[str, Any]]:
        plan = self._plan or {}
        skipped = (plan.get("recommendations") or {}).get("skipped")
        return skipped if isinstance(skipped, list) else []

    def _next_steps(self) -> list[dict[str, Any]]:
        steps = self._state.get("next_steps") or (self._plan or {}).get("next_steps") or []
        return steps if isinstance(steps, list) else []

    def _rerender_keep_scroll(self) -> None:
        bar = self.scroll_area.verticalScrollBar()
        self._restore_scroll = bar.value()
        self._render()

    def _has_active_deploys(self) -> bool:
        return any(d.get("status") in ACTIVE_STATUSES for d in self._deploy_status)

    # ------------------------------------------------------------------ generic actions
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
        if not self.ctx.confirm(
            "跳过引导",
            "之后可以随时从「设置」页重新打开这个向导。确定跳过吗？",
            "跳过",
        ):
            return
        with contextlib.suppress(Exception):
            self.onboarding.skip()
        self.ctx.toast("已跳过引导，可随时从「设置」页重新开始", "info", 2600)
        landing = getattr(self, "_landing_page_key", None)
        self.ctx.navigate(landing() if callable(landing) else "workbench")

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
        self._verify = None
        self._restore_scroll = None
        self._simple_phase = "purpose"
        self._simple_busy = False
        self._simple_purposes = dict(SIMPLE_DEFAULT_PURPOSES)
        self._go_step(0)

    def _choose_route(self, route_id: str) -> None:
        """旧路线入口（兼容旧测试与旧服务）。"""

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
        self._reload_plan()

    # ------------------------------------------------------------------ purpose / tier actions
    def _professional_bulk_purpose_ids(self) -> list[str]:
        """专业模式“全选所有用途”：排除与其他用途重复的轻量组合，避免重复下载。"""

        purposes = self._plan_purposes()
        all_ids = [str(p.get("id")) for p in purposes if isinstance(p, dict) and p.get("id")]
        ids = [pid for pid in all_ids if pid not in PROFESSIONAL_BULK_EXCLUDED_PURPOSES]
        return ids or all_ids

    def _professional_selected_purpose_ids(self, purposes: list[dict[str, Any]] | None = None) -> set[str]:
        selected = set(self._state_purposes())
        for purpose in purposes if purposes is not None else self._plan_purposes():
            if isinstance(purpose, dict) and purpose.get("selected") and purpose.get("id"):
                selected.add(str(purpose.get("id")))
        return selected

    def _select_all_professional_purposes(self) -> None:
        if self._loading:
            return
        ids = self._professional_bulk_purpose_ids()
        if not ids:
            self.ctx.toast("暂无可选用的用途，请稍后再试", "warn", 2600)
            return
        try:
            self.onboarding.set_purposes(ids)
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"无法更新用途：{exc}", "error", 3200)
            return
        has_light = any(isinstance(p, dict) and str(p.get("id") or "") == "light" for p in self._plan_purposes())
        self.ctx.toast(
            "已全选全部用途（不含重复的轻量体验）" if has_light and "light" not in ids else "已全选全部用途",
            "success",
            1800,
        )
        self._restore_scroll = self.scroll_area.verticalScrollBar().value()
        self._reload_plan()

    def _clear_professional_purposes(self) -> None:
        """专业模式清空当前全部用途，给全选后留出可逆路径。"""

        if self._loading:
            return
        try:
            self.onboarding.set_purposes([])
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"无法更新用途：{exc}", "error", 3200)
            return
        self.ctx.toast("已清空全部用途，请重新选择至少一项后再进入下一步", "info", 2400)
        self._restore_scroll = self.scroll_area.verticalScrollBar().value()
        self._reload_plan()

    def _toggle_purpose(self, purpose_id: str) -> None:
        if self._loading:
            self.ctx.toast("正在刷新推荐清单，请稍候", "info", 1800)
            return
        current = self._state_purposes()
        if purpose_id in current:
            current.remove(purpose_id)
        else:
            current.append(purpose_id)
        try:
            self.onboarding.set_purposes(current)
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"无法更新用途：{exc}", "error", 3200)
            return
        if current:
            self.ctx.toast("已更新推荐清单", "success", 1800)
        else:
            self.ctx.toast("已取消全部用途；至少保留一项才能进入下一步", "warn", 2600)
        self._restore_scroll = self.scroll_area.verticalScrollBar().value()
        self._reload_plan()

    def _select_tier(self, tier_id: str) -> None:
        if self._loading:
            self.ctx.toast("正在刷新推荐清单，请稍候", "info", 1800)
            return
        try:
            self.onboarding.set_tier(tier_id)
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"无法选择档位：{exc}", "error", 3200)
            return
        self.ctx.toast("已按新档位刷新推荐清单", "success", 1800)
        self._reload_plan()

    def _select_auto_tier(self) -> None:
        """跟随推荐（自动）：把档位交回硬件推荐。"""

        if self._loading:
            self.ctx.toast("正在刷新推荐清单，请稍候", "info", 1800)
            return
        try:
            self.onboarding.set_tier(None)
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"无法切换自动档位：{exc}", "error", 3200)
            return
        self._reload_plan()

    # ------------------------------------------------------------------ install actions
    def _start_install(self) -> None:
        if self._busy_action:
            return
        self._busy_action = "deploy"
        self._token += 1
        token = self._token
        self.loading("正在创建部署任务…")

        def _work() -> dict[str, Any]:
            ob = self.onboarding
            with contextlib.suppress(Exception):
                ob.set_step(4)
            result = ob.deploy()
            detected = ob.detect()
            plan: dict[str, Any] | None = None
            with contextlib.suppress(Exception):
                plan = ob.plan()
            state = ob.state()
            deploy_status: list[dict[str, Any]] = []
            with contextlib.suppress(Exception):
                deploy_status = ob.deployment_status() or []
            return {
                "state": state,
                "detected": detected,
                "plan": plan,
                "deploy_status": deploy_status,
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

    def _retry_component(self, component_id: str) -> None:
        if self._busy_action:
            return
        self._busy_action = "retry"
        self._token += 1
        token = self._token

        def _work() -> dict[str, Any]:
            return self.onboarding.deploy(component_id=component_id)

        def _ok(result: dict[str, Any]) -> None:
            self._busy_action = None
            if token != self._token:
                return
            self._deploy_result = result or {}
            self._reload_plan()

        def _err(message: str) -> None:
            self._busy_action = None
            self.ctx.toast(f"重试失败：{message}", "error", 3200)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _cancel_component(self, component_id: str) -> None:
        try:
            self.onboarding.cancel_deployments(component_id)
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"取消部署失败：{exc}", "error", 3200)
            return
        self.ctx.toast("已取消该部署任务", "info", 2000)
        self._reload_plan()

    def _pause_component(self, component_id: str) -> None:
        try:
            self.onboarding.pause_deployments(component_id)
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"暂停部署失败：{exc}", "error", 3200)
            return
        self.ctx.toast("已暂停该部署任务", "info", 2000)
        self._reload_plan()

    def _resume_component(self, component_id: str) -> None:
        if self._busy_action:
            return
        self._busy_action = "resume"
        self._token += 1
        token = self._token

        def _work() -> dict[str, Any]:
            return self.onboarding.resume_deployments(component_id=component_id)

        def _ok(result: dict[str, Any]) -> None:
            self._busy_action = None
            if token != self._token:
                return
            resumed = result.get("resumed") or []
            if resumed:
                self.ctx.toast("已继续部署该任务", "info", 2000)
            self._reload_plan()

        def _err(message: str) -> None:
            self._busy_action = None
            self.ctx.toast(f"继续部署失败：{message}", "error", 3200)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _recheck_tool(self, tool_id: str) -> None:
        try:
            result = self.onboarding.recheck_tools(tool_id)
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"重新检测失败：{exc}", "error", 3200)
            return
        resolved = result.get("resolved") or []
        still_missing = result.get("still_missing") or []
        if resolved:
            self.ctx.toast(f"已检测到：{'、'.join(str(t) for t in resolved)}", "success", 2200)
        elif still_missing:
            self.ctx.toast("仍有工具未检测到，请按指引安装后再试", "warn", 2600)
        else:
            self.ctx.toast("工具检测完成", "info", 1800)
        self._reload_plan()

    def _verify_all(self) -> None:
        if self._busy_action:
            return
        self._busy_action = "verify"
        self._token += 1
        token = self._token

        def _work() -> dict[str, Any]:
            return self.onboarding.verify()

        def _ok(result: dict[str, Any]) -> None:
            self._busy_action = None
            if token != self._token:
                return
            self._verify = result or {}
            self._render()

        def _err(message: str) -> None:
            self._busy_action = None
            self.ctx.toast(f"验证失败：{message}", "error", 3200)

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ plan save / export / import / restore
    def _plan_export_path(self) -> str:
        data_dir = ""
        with contextlib.suppress(Exception):
            data_dir = str(self.container.paths.data_dir or "")
        return data_dir

    def _save_plan(self) -> None:
        try:
            self.onboarding.save_plan()
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"保存计划失败：{exc}", "error", 3200)
            return
        self.ctx.toast("计划已保存", "success", 2000)
        self._reload_plan()

    def _export_plan(self) -> None:
        try:
            payload = self.onboarding.export_plan()
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"导出计划失败：{exc}", "error", 3200)
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出引导计划",
            self._plan_export_path(),
            "JSON 计划 (*.json)",
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
        except OSError as exc:
            self.ctx.toast(f"写入文件失败：{exc}", "error", 3200)
            return
        self.ctx.toast(f"计划已导出：{path}", "success", 2400)

    def _import_plan(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "导入引导计划",
            self._plan_export_path(),
            "JSON 计划 (*.json)",
        )
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as fh:
                payload = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            self.ctx.toast(f"计划文件读取失败：{exc}", "error", 3200)
            return
        try:
            self.onboarding.import_plan(payload)
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"导入计划失败：{exc}", "error", 3200)
            return
        self.ctx.toast("计划已导入，已按计划恢复用途与档位", "success", 2200)
        self._reload_plan()

    def _restore_plan(self) -> None:
        try:
            self.onboarding.restore_plan()
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"恢复计划失败：{exc}", "error", 3200)
            return
        self.ctx.toast("已恢复上次保存的计划", "success", 2000)
        self._reload_plan()

    # ------------------------------------------------------------------ finish actions
    def _finish(self, *, force: bool = False) -> None:
        route_id = str(self._state.get("route_id") or "") or None
        try:
            self.onboarding.complete(route_id, force=force)
        except Exception as exc:  # noqa: BLE001 — 400 / 校验失败把 detail 抛到 toast
            self.ctx.toast(f"完成引导失败：{exc}", "error", 3600)
            return
        self.ctx.toast("引导完成：环境已就绪，开始使用吧", "success", 2800)
        for key in STALE_KEYS:
            if hasattr(self.ctx, "mark_stale"):
                self.ctx.mark_stale(key)
        self._reload_plan()
        # v0.29.2: simple mode lands on 首页; professional mode still lands on 工作台.
        landing = getattr(self, "_landing_page_key", None)
        self.ctx.navigate(landing() if callable(landing) else "workbench")

    def _start_using(self, key: str) -> None:
        self.ctx.navigate(key)
        for stale in STALE_KEYS:
            if hasattr(self.ctx, "mark_stale"):
                self.ctx.mark_stale(stale)

    # ------------------------------------------------------------------ polling
    def _poll_deployments(self) -> None:
        if self._polling:
            return
        self._polling = True

        def _work() -> list[dict[str, Any]]:
            return self.onboarding.deployment_status()

        def _ok(status: list[dict[str, Any]]) -> None:
            self._polling = False
            status = status or []
            if status != self._deploy_status:
                self._deploy_status = status
                if self._is_simple() and self._simple_phase == "progress":
                    self._render()
                elif self._step == 4:
                    self._rerender_keep_scroll()
            if not self._has_active_deploys():
                self._poll.stop()
                if self._is_simple():
                    self._simple_maybe_finish()
                # 全部成功 / 验证通过后自动进入完成页。
                elif self._step == 4:
                    self._maybe_auto_finish(status)

        def _err(_message: str) -> None:
            self._polling = False

        run_task(_work, on_ok=_ok, on_err=_err)

    def _maybe_auto_finish(self, status: list[dict[str, Any]]) -> None:
        plan = self._plan or {}
        verified = bool(plan.get("verified"))
        if self._verify is not None:
            verified = bool(self._verify.get("verified"))
        if verified:
            self._go_step(5)
            return
        pending = [d for d in status if d.get("status") in {"queued", "running", "paused"}]
        blocked = [d for d in status if d.get("status") in {"failed", "cancelled"}]
        succeeded = [d for d in status if d.get("status") == "succeeded"]
        if not pending and not blocked and succeeded:
            self._go_step(5)

    # ------------------------------------------------------------------ footer
    def _next_spec(self) -> tuple[str, bool]:
        step = self._step
        if step == 0:
            return "开始检测本机 →", True
        if step == 1:
            return "下一步：用途与档位 →", True
        if step == 2:
            return "下一步：推荐清单 →", bool(self._professional_selected_purpose_ids())
        if step == 3:
            totals = (self._plan or {}).get("totals") or {}
            pending = int(totals.get("deploy") or 0)
            if pending:
                return f"一键安装（{pending} 项）→", not self._loading
            return "下一步：一键安装 →", bool(self._plan) and not self._loading
        if step == 4:
            return "下一步：开始使用 →", True
        return "完成引导", True

    def _on_next(self) -> None:
        step = self._step
        if step == 0:
            self._begin()
        elif step == 1:
            self._go_step(step + 1)
        elif step == 2:
            if not self._professional_selected_purpose_ids():
                self.ctx.toast("至少选择一项用途，再进入下一步。", "warn", 2400)
                return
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
            back.setEnabled(not self._loading)
            if self._loading:
                back.setToolTip("正在加载本机检测与推荐清单，请稍候…")
            row.addWidget(back)
        row.addStretch(1)
        if self._step < 5:
            skip = make_button("跳过引导", "ghost", size="sm")
            skip.clicked.connect(self._skip)
            skip.setEnabled(not self._loading)
            row.addWidget(skip)
        if self._step < 5:
            text, enabled = self._next_spec()
            nxt = make_button(text, "primary", size="sm")
            nxt.setEnabled(enabled and not self._loading)
            if self._loading:
                nxt.setToolTip("正在加载本机检测与推荐清单，请稍候…")
            elif self._step == 2 and not enabled:
                nxt.setToolTip("至少选择一项用途，才能进入下一步")
            nxt.clicked.connect(self._on_next)
            row.addWidget(nxt)
        # 第 5 步（完成页）自己持有唯一主按钮「完成引导」，footer 不再渲染重复主入口。
        card.box.addLayout(row)
        return card

    # ------------------------------------------------------------------ render
    def on_theme_changed(self) -> None:
        """Re-render the current step so inline-painted accents use the new palette."""

        if not hasattr(self, "body"):
            return
        bar = self.scroll_area.verticalScrollBar()
        self._restore_scroll = bar.value()
        self._render()

    def _render(self) -> None:
        self.clear()
        if self._is_simple():
            self._render_simple()
            return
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
        self._sync_trial_poll()

    # ------------------------------------------------------- simple-mode wizard
    def _render_simple(self) -> None:
        self.body.addWidget(self._simple_progress_header())
        if self._simple_phase == "done":
            self._simple_view_done()
        elif self._simple_phase == "progress":
            self._simple_view_progress()
        else:
            self._simple_view_purpose()
        self.body.addStretch(1)
        bar = self.scroll_area.verticalScrollBar()
        if self._restore_scroll is not None:
            bar.setValue(self._restore_scroll)
            self._restore_scroll = None
        else:
            bar.setValue(0)
        self._sync_trial_poll()

    def _simple_toggle(self, pid: str) -> None:
        self._simple_purposes[pid] = not self._simple_purposes.get(pid, False)
        self._render()

    def _simple_selected(self) -> list[str]:
        return [pid for pid, _title, _desc in SIMPLE_PURPOSE_CARDS if self._simple_purposes.get(pid)]

    def _simple_all_selected(self) -> bool:
        return all(self._simple_purposes.get(pid, False) for pid, _title, _desc in SIMPLE_PURPOSE_CARDS)

    def _simple_select_all(self) -> None:
        """简单模式“我都要做”：一次勾选现有三项真实用途，不引入虚构 id。"""

        if self._simple_busy:
            return
        for pid, _title, _desc in SIMPLE_PURPOSE_CARDS:
            self._simple_purposes[pid] = True
        self._restore_scroll = self.scroll_area.verticalScrollBar().value()
        self._render()

    def _simple_view_purpose(self) -> None:
        hero = Card(object_name="hero", margins=(24, 20, 24, 20), spacing=8)
        hero.box.addWidget(label("你想用电脑做什么？", "heroTitle", wrap=True))
        hero.box.addWidget(label("勾选你想做的事，可以多选；剩下的准备工作我们帮你完成。", "muted", wrap=True))
        self.body.addWidget(hero)
        all_selected = self._simple_all_selected()
        self.body.addWidget(self._simple_all_purpose_card(all_selected))
        advice = (self._detected or {}).get("personalized") or self._state.get("personalized") or {}
        if isinstance(advice, dict) and advice:
            self.body.addWidget(PersonalizedAdviceCard(advice, simple=True))

        cards = [self._simple_purpose_card(pid, title, desc) for pid, title, desc in SIMPLE_PURPOSE_CARDS]
        self.body.addWidget(ResponsiveGrid(cards, max_cols=3, min_col_width=260, spacing=14, col_options=(3, 2, 1)))

        actions = Card(margins=(16, 12, 16, 12), spacing=6)
        row = QHBoxLayout()
        row.setSpacing(8)
        skip = make_button("以后再说（跳过）", "ghost", size="sm")
        skip.clicked.connect(self._simple_skip)
        row.addWidget(skip)
        row.addStretch(1)
        start = make_button("一键准备", "primary", size="sm")
        start.setEnabled(not self._simple_busy)
        start.clicked.connect(self._simple_start)
        row.addWidget(start)
        actions.box.addLayout(row)
        self.body.addWidget(actions)

    def _simple_all_purpose_card(self, all_selected: bool) -> Card:
        """新手引导醒目大卡：一键准备「文本 + 画图 + AI 漫剧」。"""

        card = Card(object_name="modeCard", margins=(24, 20, 24, 20), spacing=10)
        card.setProperty("allPurposes", "true")
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(badge("已全部加入" if all_selected else "省心快捷", "green" if all_selected else "cyan"))
        top.addStretch(1)
        top.addWidget(label("文本 + 画图 + AI 漫剧", "small"))
        card.box.addLayout(top)
        card.box.addWidget(label("我都要做", "h2", wrap=True))
        card.box.addWidget(
            label(
                "一次选好「文本与写作 + 画一张图 + 做 AI 漫剧」，再点下方「一键准备」；"
                "3D、Blender 等进阶功能仍会自动跳过。也可以取消其中一项，按自己的需要重新选择。",
                "muted",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label(f"已选 {len(self._simple_selected())}/{len(SIMPLE_PURPOSE_CARDS)} 项", "small"))
        row.addStretch(1)
        select_all = make_button(
            "已全部加入" if all_selected else "全部选上",
            "secondary" if all_selected else "primary",
        )
        select_all.setObjectName("selectAllSimpleButton")
        select_all.setEnabled(not all_selected and not self._simple_busy)
        select_all.clicked.connect(self._simple_select_all)
        row.addWidget(select_all)
        card.box.addLayout(row)
        return card

    def _simple_purpose_card(self, pid: str, title: str, desc: str) -> Card:
        checked = bool(self._simple_purposes.get(pid, False))
        card = Card(margins=(24, 20, 24, 20), spacing=12)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(badge("已加入" if checked else "点选", "green" if checked else "gray"))
        top.addStretch(1)
        card.box.addLayout(top)
        card.box.addWidget(label(title, "h2", wrap=True))
        desc_label = label(desc, "muted", wrap=True)
        desc_label.setMinimumHeight(48)
        card.box.addWidget(desc_label)
        card.box.addStretch(1)
        btn = make_button("已加入" if checked else "选择", "primary" if checked else "secondary")
        btn.setObjectName(f"simplePurposeButton_{pid}")
        btn.clicked.connect(lambda _=False, p=pid: self._simple_toggle(p))
        card.box.addWidget(btn)
        return card

    @staticmethod
    def _skip_simple_optional_components(ob: Any) -> None:
        """简单模式跳过 3D / Blender 可选组件，避免引导时下载或安装进阶工具。"""

        set_choice = getattr(ob, "set_choice", None)
        if not callable(set_choice):
            return
        try:
            plan = ob.plan()
        except Exception:
            return
        for comp in plan.get("components") or []:
            if not isinstance(comp, dict):
                continue
            cid = str(comp.get("id") or "")
            if cid in SIMPLE_OPTIONAL_SKIP_COMPONENTS and not comp.get("required"):
                with contextlib.suppress(Exception):
                    set_choice(cid, "skip")

    def _simple_start(self) -> None:
        if self._simple_busy:
            return
        ids = self._simple_selected()
        if not ids:
            self.ctx.toast("先勾选一件你想做的事，再点「一键准备」。", "warn", 2600)
            return
        self._simple_busy = True
        self._token += 1
        token = self._token
        self.loading("正在为你准备…")

        def _work() -> dict[str, Any]:
            ob = self.onboarding
            ob.set_purposes(ids)
            self._skip_simple_optional_components(ob)
            result = ob.deploy()
            plan: dict[str, Any] | None = None
            with contextlib.suppress(Exception):
                plan = ob.plan()
            status: list[dict[str, Any]] = []
            with contextlib.suppress(Exception):
                status = ob.deployment_status() or []
            trial_options: dict[str, Any] | None = None
            with contextlib.suppress(Exception):
                trial_options = ob.model_trial_options()
            trial_state: dict[str, Any] | None = None
            with contextlib.suppress(Exception):
                trial_state = ob.trial_status()
            return {
                "result": result,
                "plan": plan,
                "status": status,
                "trial_options": trial_options,
                "trial_state": trial_state,
            }

        def _ok(data: dict[str, Any]) -> None:
            self._simple_busy = False
            if token != self._token:
                return
            result = data.get("result") or {}
            errors = result.get("errors") if isinstance(result, dict) else None
            self._plan = data.get("plan")
            self._deploy_status = data.get("status") or []
            if errors:
                self.ctx.toast(f"准备没有成功：{friendly_error('；'.join(str(e) for e in errors))}", "error", 3800)
                self._render()
                return
            if data.get("trial_options") is not None:
                self._trial_options = data["trial_options"]
            if data.get("trial_state") is not None:
                self._trial_state = data["trial_state"]
            self._sync_trial_checks()
            self._simple_phase = "progress"
            self._loaded = True
            self._render()
            if self._has_active_deploys():
                self._poll.start()
            else:
                self._simple_maybe_finish()

        def _err(message: str) -> None:
            self._simple_busy = False
            if token != self._token:
                return
            self.ctx.toast(f"准备没有成功。{friendly_error(message)}", "error", 3800)
            self._render()

        run_task(_work, on_ok=_ok, on_err=_err)

    def _simple_skip(self) -> None:
        with contextlib.suppress(Exception):
            self.onboarding.skip()
        self.ctx.toast("可随时在「设置」里重新打开新手引导", "info", 2800)
        self.ctx.navigate("dashboard")

    def _simple_status_text(self, dep: dict[str, Any]) -> tuple[str, str]:
        status = str(dep.get("status") or "")
        name = str(dep.get("model_name") or dep.get("model_id") or "需要的内容")
        pct = int(dep.get("progress") or 0)
        if status == "queued":
            return "准备中…", "gray"
        if status == "running":
            return f"正在准备 {name}（{pct}%）", "blue"
        if status == "paused":
            return "已暂停，已下载的部分会保留，可稍后继续。", "amber"
        if status == "succeeded":
            return f"{name} 已完成。", "green"
        if status == "failed":
            return friendly_error(dep.get("error") or "这次没有成功。"), "red"
        if status == "cancelled":
            return "已取消；已下载的部分已保留，可以重新开始。", "gray"
        return "正在处理…", "gray"

    def _simple_progress_header(self) -> Card:
        """Visual 3-step progress strip so simple-mode onboarding never feels stuck."""

        card = Card(flat=True, margins=(14, 10, 14, 10), spacing=5)
        phase_index = {"purpose": 0, "progress": 1, "done": 2}.get(self._simple_phase, 0)
        steps = ("① 选择用途", "② 自动准备", "③ 推荐与实测")
        row = QHBoxLayout()
        row.setSpacing(6)
        for idx, text in enumerate(steps):
            if idx < phase_index:
                row.addWidget(badge(f"✓ {text[2:]}", "green"))
            elif idx == phase_index:
                row.addWidget(badge(f"{text[2:]} · 当前", "blue"))
            else:
                row.addWidget(badge(text[2:], "gray"))
            if idx < len(steps) - 1:
                row.addWidget(label("→", "small"))
        row.addStretch(1)
        card.box.addLayout(row)
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(int(round((phase_index + 1) / 3.0 * 100)))
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        bar.setProperty("tone", "cyan")
        card.box.addWidget(bar)
        return card

    def _simple_view_progress(self) -> None:
        status = self._deploy_status or []
        hero = Card(object_name="hero", margins=(24, 20, 24, 20), spacing=8)
        hero.box.addWidget(label("正在为你准备…", "heroTitle", wrap=True))
        hero.box.addWidget(label("不用一直守着，准备好后会提示你；期间可以先回首页看看。", "muted", wrap=True))
        if status:
            total = len(status)
            done_count = sum(1 for d in status if d.get("status") == "succeeded")
            pct_vals = []
            for d in status:
                st = str(d.get("status") or "")
                if st == "succeeded":
                    pct_vals.append(100.0)
                else:
                    pct_vals.append(float(d.get("progress") or 0))
            overall = int(round(sum(pct_vals) / max(1, len(pct_vals))))
            top_row = QHBoxLayout()
            top_row.setSpacing(8)
            top_row.addWidget(label(f"已完成 {done_count}/{total} 项 · 总进度 {overall}%", "h3"), 1)
            top_row.addWidget(
                badge("进行中" if done_count < total else "已完成", "blue" if done_count < total else "green")
            )
            hero.box.addLayout(top_row)
            hero.box.addWidget(ProgressBar(overall, "cyan"))
        self.body.addWidget(hero)

        if not status:
            card = Card()
            card.box.addWidget(label("正在整理需要准备的内容…", "muted", wrap=True))
            self.body.addWidget(card)
        for dep in status:
            card = Card(flat=True, margins=(16, 12, 16, 12), spacing=6)
            dep_status = str(dep.get("status") or "")
            text, tone = self._simple_status_text(dep)
            name = str(dep.get("model_name") or dep.get("model_id") or "内容")
            pct = int(dep.get("progress") or 0)
            if dep_status == "succeeded":
                pct = 100
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(label(name, "h3", wrap=True), 1)
            badge_text = {"succeeded": "已完成", "failed": "失败"}.get(dep_status, "准备中")
            row.addWidget(badge(badge_text, tone))
            row.addWidget(label(f"{pct}%", "small"))
            card.box.addLayout(row)
            bar_tone = {"succeeded": "green", "failed": "red", "paused": "amber"}.get(dep_status, "cyan")
            card.box.addWidget(ProgressBar(pct, bar_tone))
            stage_name = STAGE_TITLES.get(str(dep.get("current_stage") or ""), "")
            if stage_name and dep_status == "running":
                card.box.addWidget(label(f"当前阶段：{stage_name}", "small"))
            card.box.addWidget(label(text, "small" if tone != "red" else "warn", wrap=True))
            cid = dep.get("component_id")
            if dep_status == "failed":
                retry = make_button("重试一次", "secondary", size="sm")
                retry.clicked.connect(lambda _=False, target=cid: self._simple_retry(target))
                card.box.addWidget(retry)
            elif dep_status == "cancelled":
                restart = make_button("重新开始", "secondary", size="sm")
                restart.clicked.connect(lambda _=False, target=cid: self._simple_retry(target))
                card.box.addWidget(restart)
            elif dep_status == "paused":
                resume = make_button("继续", "secondary", size="sm")
                resume.clicked.connect(lambda _=False, target=cid: self._simple_resume(target))
                card.box.addWidget(resume)
            self.body.addWidget(card)

        actions = Card(margins=(16, 12, 16, 12), spacing=6)
        row = QHBoxLayout()
        row.setSpacing(8)
        skip = make_button("以后再说", "ghost", size="sm")
        skip.clicked.connect(self._simple_skip)
        row.addWidget(skip)
        row.addStretch(1)
        actions.box.addLayout(row)
        self.body.addWidget(actions)

    def _simple_view_done(self) -> None:
        """v0.24.2: simple-mode completion page with an optional GitHub Star button."""

        hero = Card(object_name="hero", margins=(24, 20, 24, 20), spacing=8)
        hero.box.addWidget(label("都准备好啦", "heroTitle", wrap=True))
        hero.box.addWidget(label("需要的内容已经准备完成，可以开始使用了。", "muted", wrap=True))
        self.body.addWidget(hero)

        ready_card = self._ready_models_summary_card()
        if ready_card is not None:
            self.body.addWidget(ready_card)
        self._add_trial_wizard()

        actions = Card(margins=(16, 12, 16, 12), spacing=6)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        start = make_button("开始使用", "primary", size="sm")
        start.clicked.connect(lambda _=False: self._simple_enter_home())
        row.addWidget(start)
        actions.box.addLayout(row)
        self.body.addWidget(actions)
        # Star 是可选项，放到完成动作之后作为次要入口，不与「开始使用」抢首屏位置。
        self.body.addWidget(self._star_card(simple=True))

    def _simple_enter_home(self) -> None:
        self.ctx.navigate("dashboard")

    def _simple_retry(self, component_id: str | None) -> None:
        if self._simple_busy:
            return
        self._simple_busy = True
        self._token += 1
        token = self._token

        def _work() -> dict[str, Any]:
            return self.onboarding.deploy(component_id=component_id)

        def _ok(_result: dict[str, Any]) -> None:
            self._simple_busy = False
            if token != self._token:
                return
            with contextlib.suppress(Exception):
                self._deploy_status = self.onboarding.deployment_status() or []
            self._render()
            if self._has_active_deploys():
                self._poll.start()

        def _err(message: str) -> None:
            self._simple_busy = False
            if token != self._token:
                return
            self.ctx.toast(f"重试没有成功。{friendly_error(message)}", "error", 3200)
            self._render()

        run_task(_work, on_ok=_ok, on_err=_err)

    def _simple_resume(self, component_id: str | None) -> None:
        if self._simple_busy:
            return
        self._simple_busy = True
        self._token += 1
        token = self._token

        def _work() -> dict[str, Any]:
            return self.onboarding.resume_deployments(component_id=component_id)

        def _ok(_result: dict[str, Any]) -> None:
            self._simple_busy = False
            if token != self._token:
                return
            with contextlib.suppress(Exception):
                self._deploy_status = self.onboarding.deployment_status() or []
            self._render()
            if self._has_active_deploys():
                self._poll.start()

        def _err(message: str) -> None:
            self._simple_busy = False
            if token != self._token:
                return
            self.ctx.toast(f"继续没有成功。{friendly_error(message)}", "error", 3200)
            self._render()

        run_task(_work, on_ok=_ok, on_err=_err)

    def _simple_maybe_finish(self) -> None:
        if self._simple_phase == "done":
            return
        status = self._deploy_status or []
        active = [d for d in status if d.get("status") in {"queued", "running", "paused"}]
        blocked = [d for d in status if d.get("status") in {"failed", "cancelled"}]
        if active or blocked:
            return
        with contextlib.suppress(Exception):
            self.onboarding.complete()
        self._simple_phase = "done"
        self.ctx.toast("都准备好啦，可以开始使用了", "success", 2800)
        self._render()
        self._sync_trial_poll()

    def _build_stepper(self) -> QWidget:
        steps = self._state.get("steps") or []
        # 步骤清单为空/缺失时不渲染空 Card，避免留下一条 22px 的空色带。
        if not steps:
            return QWidget()
        card = Card(margins=(14, 10, 14, 10), spacing=6)
        row = QHBoxLayout()
        row.setSpacing(6)
        for idx, item in enumerate(steps):
            done = idx < self._step
            active = idx == self._step
            chip = QFrame()
            chip.setObjectName("stepChip")
            chip_state = "active" if active else ("done" if done else "pending")
            chip.setProperty("state", chip_state)
            cl = QHBoxLayout(chip)
            cl.setContentsMargins(9, 6, 9, 6)
            cl.setSpacing(5)
            mark = "✓" if done else str(idx + 1)
            num = label(mark, "stepNum")
            num.setProperty("state", chip_state)
            cl.addWidget(num)
            text = label(str(item.get("title") or ""), "stepTitle")
            text.setProperty("state", chip_state)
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
                "这个向导会先检测你电脑里已经装好的模型和工具，再按你的用途一步步挑选需要补装的环境："
                "文本大模型、图像、视频、超分、语音、3D。本机已有的直接复用，不重复下载；缺少的按你的硬件推荐可运行版本。",
                "muted",
                wrap=True,
            )
        )
        hero.box.addWidget(
            label("全程只做检测；只有你在「推荐清单」确认后，平台才会下载或部署模型。", "small", wrap=True)
        )
        self.body.addWidget(hero)
        advice = (self._detected or {}).get("personalized") or (self._state or {}).get("personalized") or {}
        if isinstance(advice, dict) and advice:
            self.body.addWidget(PersonalizedAdviceCard(advice, simple=False, compact=True))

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
        advice = (self._detected or {}).get("personalized") or {}
        advice = advice if isinstance(advice, dict) else {}
        advice_tier = advice.get("tier") or {}
        head.addWidget(badge(str(advice_tier.get("label") or hw.get("tier_label") or "—"), "cyan"))
        compat_badge = self._compat_badge()
        if compat_badge is not None:
            head.addWidget(compat_badge)
        head.addStretch(1)
        card.box.addLayout(head)
        card.box.addWidget(label(str(hw.get("detected_line") or hw.get("summary") or ""), "muted", wrap=True))
        compat = self._compat_summary()
        for note in compat.get("notes") or []:
            detail = str(note.get("detail") or "").strip()
            if detail:
                card.box.addWidget(label("• " + detail, "small", wrap=True))
        disk = hw.get("data_disk") or {}
        adv_detected = advice.get("detected") or {}
        if hw.get("vram_total_gb"):
            vram_pair = f"空闲 {fmt_gb(hw.get('vram_free_gb'))} / 共 {fmt_gb(hw.get('vram_total_gb'))}"
        elif adv_detected.get("unified_memory"):
            vram_pair = f"统一内存，约 {fmt_gb(adv_detected.get('unified_pool_gb'))} 可用"
        elif adv_detected.get("integrated"):
            vram_pair = "核显共享系统内存（不计独立显存）"
        else:
            vram_pair = "未检测到独立显存"
        pairs = [
            ("显卡", str(hw.get("gpu_name") or "未检测到")),
            ("显存", vram_pair),
            ("内存", f"可用 {fmt_gb(hw.get('ram_available_gb'))} / 共 {fmt_gb(hw.get('ram_total_gb'))}"),
            ("后端", str(adv_detected.get("backend_label") or ("CUDA" if hw.get("has_cuda") else "CPU 兜底"))),
            (
                "数据盘",
                f"{disk.get('mount') or '—'} 可用 {fmt_gb(disk.get('free_gb'))} / 共 {fmt_gb(disk.get('total_gb'))}"
                if disk
                else "—",
            ),
            ("CPU", str(adv_detected.get("cpu_model") or "—")),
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
                "① 硬件体检 → ② 本机检测 → ③ 用途与档位 → ④ 推荐清单（复用 / 下载 / 跳过）→ ⑤ 安装部署 → ⑥ 开始使用",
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
                "扫描 ComfyUI、Ollama、HuggingFace、GGUF 与常见模型目录；只看文件名和体积，"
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

        compat = self._compat_summary()
        compat_notes = [n for n in (compat.get("notes") or []) if str(n.get("detail") or "").strip()]
        if compat_notes:
            compat_card = Card()
            compat_card.box.addWidget(label("兼容性提示", "h3"))
            for note in compat_notes:
                compat_card.box.addWidget(label("• " + str(note.get("detail") or ""), "small", wrap=True))
            self.body.addWidget(compat_card)

        stats = QHBoxLayout()
        stats.setSpacing(12)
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

        reuse = self._plan_reuse()
        if reuse:
            reuse_card = Card(object_name="cardFlat", margins=(16, 12, 16, 12), spacing=5)
            reuse_card.box.addWidget(label("本机已就绪，可直接复用", "h3"))
            for item in reuse:
                row = QHBoxLayout()
                row.setSpacing(6)
                row.addWidget(badge("✓", "green"))
                row.addWidget(label(str(item.get("name") or item.get("title") or ""), "muted"))
                note = str(item.get("note") or "")
                if note:
                    row.addWidget(label(note, "small", wrap=True), 1)
                row.addStretch(1)
                reuse_card.box.addLayout(row)
            self.body.addWidget(reuse_card)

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
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(12)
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
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(12, 9, 12, 9)
        lay.setSpacing(12)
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

    # ------------------------------------------------------------------ step 2: purpose + tier
    def _view_purpose(self) -> None:
        purposes = self._plan_purposes()
        selected_ids = self._professional_selected_purpose_ids(purposes)
        bulk_ids = self._professional_bulk_purpose_ids()
        all_bulk_selected = bool(bulk_ids) and all(pid in selected_ids for pid in bulk_ids)

        head = Card()
        head.box.addWidget(label("你打算把本地模型用来做什么？", "h2"))
        head.box.addWidget(
            label(
                "可多选；卡片下方显示的是本机真实检测结果：已有模型/工具直接复用（不下载），缺少的按硬件推荐可下载版本。",
                "muted",
                wrap=True,
            )
        )
        if bulk_ids:
            bulk_card = Card(object_name="cardFlat", margins=(16, 12, 16, 12), spacing=6)
            bulk_card.setProperty("allPurposes", "true")
            bulk_row = QHBoxLayout()
            bulk_row.setSpacing(8)
            bulk_row.addWidget(label("想全部试一遍？", "h3"))
            bulk_row.addWidget(
                badge("已全选" if all_bulk_selected else "快捷多选", "green" if all_bulk_selected else "cyan")
            )
            selected_bulk_count = sum(1 for pid in bulk_ids if pid in selected_ids)
            bulk_row.addWidget(label(f"当前已选 {selected_bulk_count}/{len(bulk_ids)} 项", "small"))
            bulk_row.addStretch(1)
            bulk_btn = make_button(
                "已全选所有用途" if all_bulk_selected else "全选所有用途",
                "secondary" if all_bulk_selected else "primary",
                size="sm",
            )
            bulk_btn.setObjectName("selectAllProfessionalButton")
            bulk_btn.setEnabled(not all_bulk_selected and not self._loading)
            bulk_btn.setToolTip("已全选全部用途；可点任一用途卡取消，或用旁边「清空全部用途」重新选择")
            bulk_btn.clicked.connect(self._select_all_professional_purposes)
            bulk_row.addWidget(bulk_btn)
            if all_bulk_selected:
                clear_btn = make_button("清空全部用途", "ghost", size="sm")
                clear_btn.setObjectName("clearAllProfessionalButton")
                clear_btn.setEnabled(not self._loading)
                clear_btn.setToolTip("取消全部已选用途，回到未选择状态")
                clear_btn.clicked.connect(self._clear_professional_purposes)
                bulk_row.addWidget(clear_btn)
            bulk_card.box.addLayout(bulk_row)
            excluded_names = [
                str(p.get("name") or p.get("id"))
                for p in purposes
                if isinstance(p, dict)
                and str(p.get("id") or "") in PROFESSIONAL_BULK_EXCLUDED_PURPOSES
                and str(p.get("id") or "") not in bulk_ids
            ]
            if excluded_names:
                bulk_note = (
                    f"一次选中当前清单里的全部用途；「{'、'.join(excluded_names)}」只是已有用途的低配组合，"
                    "不重复勾选，省得重复下载。"
                )
            else:
                bulk_note = "一次选中当前清单里的全部用途，仍可单独调整。"
            bulk_card.box.addWidget(label(bulk_note, "small", wrap=True))
            head.box.addWidget(bulk_card)
        self.body.addWidget(head)
        self.body.addWidget(self._purpose_legend_card())
        if purposes:
            grid = QGridLayout()
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(12)
            for idx, purpose in enumerate(purposes):
                grid.addWidget(self._purpose_card(purpose), idx // 2, idx % 2)
            self.body.addLayout(grid)
        else:
            empty = Card()
            empty.box.addWidget(label("暂无可选用途", "h2"))
            empty.box.addWidget(label("请稍后再试，或从旧路线继续。", "muted", wrap=True))
            retry = make_button("重新检测", "secondary", size="sm")
            retry.setObjectName("recheckPurposesButton")
            retry.clicked.connect(lambda _=False: self._recheck_machine())
            empty.box.addWidget(retry, 0, Qt.AlignmentFlag.AlignLeft)
            self.body.addWidget(empty)
        if not selected_ids:
            self.body.addWidget(
                label("尚未选择任何用途：请至少选择一项，才能点下方「下一步」进入推荐清单。", "warn", wrap=True)
            )

        # 档位选择
        tier_head = Card()
        tier_head.box.addWidget(label("想用什么档位的模型？", "h2"))
        rec = self._recommended_tier()
        reason = str(rec.get("reason") or "")
        if reason:
            tier_head.box.addWidget(label("推荐依据：" + reason, "muted", wrap=True))
        tier_head.box.addWidget(
            label(
                "「跟随推荐（自动）」会按本机硬件与显存/内存自动选择档位；手动选档后，推荐档位仅作参考。",
                "small",
                wrap=True,
            )
        )
        self.body.addWidget(tier_head)

        tiers = self._tier_defs()
        if tiers:
            auto_card = Card(object_name="cardFlat", margins=(16, 12, 16, 12), spacing=6)
            auto_row = QHBoxLayout()
            auto_row.setSpacing(8)
            auto_row.addWidget(label("跟随推荐（自动）", "h3"))
            auto_row.addWidget(badge("按硬件推荐", "cyan"))
            auto_row.addStretch(1)
            auto_selected = self._tier_auto()
            auto_btn = make_button("当前自动" if auto_selected else "切到自动", "secondary", size="sm")
            auto_btn.setEnabled(not auto_selected and not self._loading)
            auto_btn.setToolTip("当前已跟随硬件推荐档位" if auto_selected else "交回硬件推荐的档位")
            auto_btn.clicked.connect(self._select_auto_tier)
            auto_row.addWidget(auto_btn)
            auto_card.box.addLayout(auto_row)
            self.body.addWidget(auto_card)

            grid = QGridLayout()
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(12)
            for idx, tier in enumerate(tiers):
                grid.addWidget(self._tier_card(tier), idx // 2, idx % 2)
            self.body.addLayout(grid)
        else:
            note = Card()
            note.box.addWidget(label("档位方案将在检测本机硬件后给出。", "muted", wrap=True))
            self.body.addWidget(note)

    def _purpose_card(self, purpose: dict[str, Any]) -> QWidget:
        pid = str(purpose.get("id") or "")
        selected = bool(purpose.get("selected")) or pid in self._state_purposes()
        card = Card(object_name="modeCard", margins=(16, 16, 16, 16), spacing=6)
        card.setProperty("selected", "true" if selected else "false")
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(str(purpose.get("name") or pid), "h2"))
        if selected:
            top.addWidget(badge("已选择", "green"))
        top.addStretch(1)
        card.box.addLayout(top)
        tagline = str(purpose.get("tagline") or "")
        if tagline:
            card.box.addWidget(label(tagline, "muted", wrap=True))
        desc = str(purpose.get("description") or "")
        if desc:
            card.box.addWidget(label(desc, "small", wrap=True))

        summary = self._purpose_summary(purpose)
        summary_bits = []
        total = int(summary.get("components_total") or 0)
        ready_n = int(summary.get("components_ready") or 0)
        if total:
            summary_bits.append(f"本机已就绪 {ready_n}/{total} 项")
        if int(summary.get("reuse_count") or 0):
            summary_bits.append(f"将复用本机已有 {int(summary.get('reuse_count') or 0)} 项，无需下载")
        if int(summary.get("deploy_count") or 0):
            size = summary.get("download_gb")
            size_text = f"（约 {fmt_gb(size, 2)}）" if size else ""
            summary_bits.append(f"待一键部署 {int(summary.get('deploy_count') or 0)} 项{size_text}")
        missing_tools = [str(t) for t in (summary.get("missing_tools") or []) if t]
        if missing_tools:
            summary_bits.append("未安装工具：" + "、".join(missing_tools))
        if summary_bits:
            card.box.addWidget(label(" · ".join(summary_bits), "small", wrap=True))

        tools = purpose.get("tools") or []
        if tools:
            flow_wrap = QWidget()
            flow = FlowLayout(flow_wrap, margin=0, h_spacing=6, v_spacing=6)
            for tool_id in tools:
                flow.addWidget(self._tool_badge(purpose, tool_id))
            card.box.addWidget(flow_wrap)

        components = purpose.get("components") or []
        if components:
            flow_wrap = QWidget()
            flow = FlowLayout(flow_wrap, margin=0, h_spacing=6, v_spacing=6)
            for comp in components:
                if isinstance(comp, dict):
                    flow.addWidget(self._component_badge(comp))
            card.box.addWidget(flow_wrap)
        measured_notes: list[str] = []
        for comp in components:
            if (
                isinstance(comp, dict)
                and comp.get("status") == "ready"
                and str(comp.get("note") or "").strip()
                and str(comp.get("note")) not in measured_notes
            ):
                measured_notes.append(str(comp.get("note")))
        if measured_notes:
            card.box.addWidget(label("实测说明：" + "；".join(measured_notes), "small", wrap=True))

        foot = QHBoxLayout()
        foot.addStretch(1)
        btn = make_button(
            "已选择 · 点击取消" if selected else "选择这个用途", "secondary" if selected else "primary", size="sm"
        )
        btn.setObjectName(f"purposeToggleButton_{pid}")
        btn.setEnabled(not self._loading)
        btn.setToolTip("点击取消这个用途" if selected else "点击选择这个用途")
        btn.clicked.connect(lambda _=False, p=pid: self._toggle_purpose(p))
        foot.addWidget(btn)
        card.box.addLayout(foot)
        return card

    def _tier_card(self, tier: dict[str, Any]) -> QWidget:
        tid = str(tier.get("id") or "")
        rec = self._recommended_tier()
        recommended = bool(tier.get("recommended")) or str(rec.get("id") or "") == tid
        selected = (not self._tier_auto()) and self._tier_choice() == tid
        card = Card(object_name="modeCard", margins=(16, 16, 16, 16), spacing=6)
        card.setProperty("selected", "true" if selected else "false")
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(str(tier.get("name") or tid), "h2"))
        if recommended:
            top.addWidget(badge("推荐", "lime"))
        if selected:
            top.addWidget(badge("已选择", "green"))
        top.addStretch(1)
        card.box.addLayout(top)
        tagline = str(tier.get("tagline") or "")
        if tagline:
            card.box.addWidget(label(tagline, "muted", wrap=True))
        desc = str(tier.get("description") or "")
        if desc:
            card.box.addWidget(label(desc, "small", wrap=True))

        policy = tier.get("policy") or {}
        policy_bits = []
        prefer = str(policy.get("prefer") or "")
        if prefer:
            policy_bits.append(f"取向：{prefer}")
        if policy.get("allow_download") is False:
            policy_bits.append("仅复用本机已有")
        elif policy.get("max_size_gb"):
            policy_bits.append(f"单模型 ≤ {policy.get('max_size_gb')} GB")
        if tid == "extreme":
            card.box.addWidget(
                label(
                    "榨干档不会因为显存或内存紧就隐藏模型：会保留“大胆上”的候选并标注真实风险——"
                    "显存不足时标「显存不足，可能无法运行」，内存不足需要流式/页面文件时标「可能写入磁盘」；"
                    "这些候选不保证能跑通，缺磁盘空间或真正无法承载时会如实提示。",
                    "small",
                    wrap=True,
                )
            )
        if policy_bits:
            card.box.addWidget(label(" · ".join(policy_bits), "small", wrap=True))

        foot = QHBoxLayout()
        foot.addStretch(1)
        btn = make_button("当前档位 ✓" if selected else "选这个档位", "secondary" if selected else "primary", size="sm")
        btn.setEnabled(not self._loading)
        btn.setToolTip("当前已选这个档位" if selected else "切换到这个档位并刷新推荐清单")
        btn.clicked.connect(lambda _=False, t=tid: self._select_tier(t))
        foot.addWidget(btn)
        card.box.addLayout(foot)
        return card

    # ------------------------------------------------------------------ step 3: plan
    def _view_plan(self) -> None:
        plan = self._plan
        if not plan:
            card = Card()
            card.box.addWidget(label("还没有生成推荐清单", "h2"))
            card.box.addWidget(
                label("先回到上一步选择用途与档位，这里会列出模型、工具、依赖与复用项。", "muted", wrap=True)
            )
            back = make_button("← 返回用途与档位", "primary", size="sm")
            back.clicked.connect(lambda: self._go_step(2))
            card.box.addWidget(back, 0, Qt.AlignmentFlag.AlignLeft)
            self.body.addWidget(card)
            return

        route = plan.get("route") or {}
        head = Card(margins=(16, 13, 16, 13), spacing=4)
        head.box.addWidget(label(f"推荐清单：{route.get('name') or '自定义组合'}", "h2"))
        head.box.addWidget(
            label(
                "每项优先复用本机已装模型；也可以改选目录里的可下载模型，或暂时跳过。点击选项即保存选择。",
                "small",
                wrap=True,
            )
        )
        self.body.addWidget(head)

        self._plan_summary(plan)

        models = self._plan_models()
        if models:
            models_card = Card()
            models_card.box.addWidget(label("模型 / 组件", "h2"))
            for rec in models:
                models_card.box.addWidget(self._plan_model_card(rec))
            self.body.addWidget(models_card)

        tools = self._plan_tools()
        if tools:
            tools_card = Card()
            tools_card.box.addWidget(label("前置工具检查", "h2"))
            for tool in tools:
                tools_card.box.addWidget(self._plan_tool_card(tool))
            self.body.addWidget(tools_card)

        deps = self._plan_deps()
        if deps:
            dep_card = Card()
            dep_card.box.addWidget(label("运行时与依赖", "h2"))
            for dep in deps:
                dep_card.box.addWidget(self._plan_dep_row(dep))
            self.body.addWidget(dep_card)

        reuse = self._plan_reuse()
        if reuse:
            reuse_card = Card(object_name="cardFlat", margins=(16, 12, 16, 12), spacing=5)
            reuse_card.box.addWidget(label("复用项（本机已有，无需下载）", "h3"))
            for item in reuse:
                row = QHBoxLayout()
                row.setSpacing(6)
                row.addWidget(badge("✓", "green"))
                row.addWidget(label(str(item.get("name") or item.get("component_id") or ""), "muted"))
                size = item.get("size_gb")
                if size:
                    row.addWidget(label(fmt_gb(size, 2), "small"))
                note = str(item.get("note") or "")
                if note:
                    row.addWidget(label(note, "small", wrap=True), 1)
                row.addStretch(1)
                reuse_card.box.addLayout(row)
            self.body.addWidget(reuse_card)

        skipped = self._plan_skipped()
        if skipped:
            skip_card = Card(object_name="cardFlat", margins=(16, 12, 16, 12), spacing=5)
            skip_card.box.addWidget(label("跳过项", "h3"))
            for item in skipped:
                row = QHBoxLayout()
                row.setSpacing(6)
                row.addWidget(badge("跳过", "gray"))
                row.addWidget(label(str(item.get("title") or item.get("component_id") or ""), "muted"))
                reason = str(item.get("reason") or "")
                if reason:
                    row.addWidget(label(reason, "small", wrap=True), 1)
                row.addStretch(1)
                skip_card.box.addLayout(row)
            self.body.addWidget(skip_card)

        # 计划操作行
        actions = Card(margins=(16, 12, 16, 12), spacing=6)
        actions.box.addWidget(label("计划管理", "h3"))
        row = QHBoxLayout()
        row.setSpacing(8)
        save_btn = make_button("保存计划", "secondary", size="sm", icon_name="check")
        save_btn.clicked.connect(self._save_plan)
        row.addWidget(save_btn)
        export_btn = make_button("导出计划", "secondary", size="sm", icon_name="export")
        export_btn.clicked.connect(self._export_plan)
        row.addWidget(export_btn)
        import_btn = make_button("导入计划", "ghost", size="sm")
        import_btn.clicked.connect(self._import_plan)
        row.addWidget(import_btn)
        restore_btn = make_button("恢复已保存", "ghost", size="sm", icon_name="refresh")
        restore_btn.clicked.connect(self._restore_plan)
        row.addWidget(restore_btn)
        row.addStretch(1)
        actions.box.addLayout(row)
        self.body.addWidget(actions)

        for warning in plan.get("warnings") or []:
            warn_card = Card(object_name="cardFlat", margins=(16, 10, 16, 10), spacing=4)
            warn_card.box.addWidget(label("• " + str(warning), "warn", wrap=True))
            self.body.addWidget(warn_card)

    def _plan_summary(self, plan: dict[str, Any]) -> None:
        totals = plan.get("totals") or {}
        hw = plan.get("hardware") or {}
        purposes = plan.get("selected_purpose_ids") or self._state_purposes()
        tier = plan.get("tier") or {}
        summary = Card(margins=(16, 13, 16, 13), spacing=5)
        summary.box.addWidget(label("本次选择汇总", "h2"))
        row = QHBoxLayout()
        row.setSpacing(8)
        purpose_names = self._purpose_names()
        purpose_labels = [purpose_names.get(str(p), str(p)) for p in purposes]
        row.addWidget(badge(f"用途：{'、'.join(purpose_labels) or '未选择'}", "blue"))
        if tier.get("name"):
            row.addWidget(badge(f"档位：{tier.get('name')}", "cyan"))
        row.addWidget(badge(f"本机就绪 {int(totals.get('ready') or 0)} 项", "green"))
        row.addWidget(
            badge(
                f"待部署 {int(totals.get('deploy') or 0)} 项 · {fmt_gb(totals.get('download_gb'), 2)}",
                "blue" if int(totals.get("deploy") or 0) else "gray",
            )
        )
        if int(totals.get("manual") or 0):
            row.addWidget(badge(f"需手动准备 {int(totals['manual'])} 项", "amber"))
        if int(totals.get("unavailable") or 0):
            row.addWidget(badge(f"不可用 {int(totals['unavailable'])} 项", "red"))
        row.addStretch(1)
        summary.box.addLayout(row)
        meta = []
        if hw.get("detected_line"):
            meta.append(str(hw.get("detected_line")))
        if totals.get("eta_minutes"):
            meta.append(f"预计约 {float(totals.get('eta_minutes') or 0):g} 分钟")
        if totals.get("disk_mount"):
            meta.append(f"目标盘 {totals.get('disk_mount')} 剩余 {fmt_gb(totals.get('disk_free_gb'))}")
        if hw.get("vram_total_gb") is not None:
            meta.append(f"显存 {fmt_gb(hw.get('vram_total_gb'))}")
        if hw.get("ram_total_gb") is not None:
            meta.append(f"内存 {fmt_gb(hw.get('ram_total_gb'))}")
        if meta:
            summary.box.addWidget(label(" · ".join(meta), "small", wrap=True))
        self.body.addWidget(summary)

    def _plan_model_card(self, rec: dict[str, Any]) -> QWidget:
        comp_id = str(rec.get("component_id") or rec.get("id") or "")
        card = Card(margins=(16, 13, 16, 13), spacing=7)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(str(rec.get("title") or comp_id), "h2"))
        top.addWidget(badge("必需", "lime") if rec.get("required") else badge("可选", "gray"))
        status_text, status_tone = COMPONENT_STATUS_META.get(
            str(rec.get("status")), (str(rec.get("status") or ""), "gray")
        )
        top.addWidget(badge(status_text, status_tone))
        compat = rec.get("compat") or {}
        if isinstance(compat, dict) and compat.get("label"):
            top.addWidget(badge(str(compat.get("label")), COMPAT_TONE.get(str(compat.get("status")), "gray")))
        top.addStretch(1)
        card.box.addLayout(top)

        sel = rec.get("selected") or {}
        if sel.get("name"):
            sub = QHBoxLayout()
            sub.setSpacing(6)
            sub.addWidget(label(str(sel.get("name")), "h3"))
            if sel.get("size_gb"):
                sub.addWidget(label(fmt_gb(sel.get("size_gb"), 2), "small"))
            fit = str(sel.get("fit") or rec.get("fit") or "")
            if fit:
                sub.addWidget(
                    badge(str(sel.get("fit_label") or FIT_META_LABEL.get(fit, fit)), FIT_TONE.get(fit, "gray"))
                )
            sub.addStretch(1)
            card.box.addLayout(sub)

        purpose = str(rec.get("purpose") or "")
        if purpose:
            card.box.addWidget(label(purpose, "muted", wrap=True))

        reasons = rec.get("reasons") or sel.get("reasons") or []
        if reasons:
            card.box.addWidget(label("；".join(str(r) for r in reasons), "small", wrap=True))
        warnings = rec.get("warnings") or sel.get("warnings") or []
        if warnings:
            card.box.addWidget(label("；".join(str(w) for w in warnings), "warn", wrap=True))
        note = str(rec.get("note") or "")
        if note:
            card.box.addWidget(label("提示：" + note, "small", wrap=True))

        # 可调整选项：当前选项 + alternatives。
        options = rec.get("options") or []
        alternatives = rec.get("alternatives") or []
        if alternatives and not options:
            options = alternatives
        for opt in options:
            if not isinstance(opt, dict):
                continue
            opt_key = str(opt.get("key") or "")
            if not opt_key:
                continue
            card.box.addWidget(self._plan_option_row(comp_id, opt, opt_key == str(sel.get("key") or "")))

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        if rec.get("status") == "skipped":
            restore = make_button("恢复此项", "secondary", size="xs", icon_name="refresh")
            restore.clicked.connect(lambda _=False, cid=comp_id: self._set_choice(cid, ""))
            row.addWidget(restore, 0, Qt.AlignmentFlag.AlignBottom)
        else:
            skip_btn = make_button("暂时跳过", "ghost", size="xs")
            skip_btn.clicked.connect(lambda _=False, cid=comp_id: self._set_choice(cid, "skip"))
            row.addWidget(skip_btn, 0, Qt.AlignmentFlag.AlignBottom)
        card.box.addLayout(row)
        return card

    def _plan_option_row(self, component_id: str, opt: dict[str, Any], selected: bool) -> QWidget:
        frame = QFrame()
        frame.setObjectName("optRow")
        frame.setProperty("selected", "true" if selected else "false")
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(12, 9, 12, 9)
        lay.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(str(opt.get("label") or opt.get("name") or ""), "h3"))
        kind = str(opt.get("kind") or "")
        if kind == "tool":
            top.addWidget(badge("本机已安装 · 无需下载", "green"))
        elif kind == "local":
            top.addWidget(badge("零下载 · 复用本机", "green"))
        else:
            fit = str(opt.get("fit") or "")
            if fit:
                top.addWidget(
                    badge(str(opt.get("fit_label") or FIT_META_LABEL.get(fit, fit)), FIT_TONE.get(fit, "gray"))
                )
            compat = opt.get("compatibility") or {}
            if isinstance(compat, dict) and compat.get("status"):
                top.addWidget(
                    badge(
                        str(compat.get("label") or compat.get("status")),
                        COMPAT_TONE.get(str(compat.get("status")), "gray"),
                    )
                )
            if opt.get("installed"):
                top.addWidget(badge("已部署", "green"))
        top.addStretch(1)
        col.addLayout(top)

        sub_bits = []
        if opt.get("size_gb"):
            sub_bits.append(fmt_gb(opt.get("size_gb"), 2))
        if opt.get("eta_minutes"):
            sub_bits.append(f"约 {float(opt.get('eta_minutes') or 0):g} 分钟")
        if opt.get("runtime"):
            sub_bits.append(f"运行时 {opt.get('runtime')}")
        if sub_bits:
            col.addWidget(label(" · ".join(sub_bits), "small", wrap=True))
        note = str(opt.get("note") or "")
        if note:
            col.addWidget(label(note, "small", wrap=True))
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

    def _plan_tool_card(self, tool: dict[str, Any]) -> QWidget:
        tool_id = str(tool.get("id") or "")
        ready = tool.get("status") == "ready"
        card = Card(margins=(16, 12, 16, 12), spacing=6)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(str(tool.get("name") or tool_id), "h3"))
        if tool.get("role"):
            top.addWidget(badge(str(tool.get("role")), "cyan"))
        top.addStretch(1)
        top.addWidget(badge("就绪" if ready else "未安装", "green" if ready else "gray"))
        card.box.addLayout(top)

        if ready:
            path = str(tool.get("path") or "")
            if path:
                card.box.addWidget(label(path, "small", wrap=True, selectable=True))
            detail = str(tool.get("detail") or "")
            if detail:
                card.box.addWidget(label(detail, "small", wrap=True))
        else:
            install = tool.get("install") or {}
            desc = str(tool.get("description") or "")
            if desc:
                card.box.addWidget(label(desc, "small", wrap=True))
            detail = str(tool.get("detail") or tool.get("install_hint") or "")
            if detail:
                card.box.addWidget(label(detail, "small", wrap=True))
            info_row = QHBoxLayout()
            info_row.setSpacing(8)
            if install.get("command"):
                info_row.addWidget(label("命令：" + str(install.get("command")), "small", selectable=True))
            if install.get("requires_admin"):
                info_row.addWidget(badge("需管理员权限", "amber"))
            info_row.addStretch(1)
            if install.get("url"):
                url_btn = make_button("官网下载", "ghost", size="xs", icon_name="external")
                url_btn.setToolTip(str(install.get("url")))
                info_row.addWidget(url_btn)
            card.box.addLayout(info_row)
            note = str(install.get("note") or "")
            if note:
                card.box.addWidget(label(note, "small", wrap=True))
            recheck = make_button("我已安装，重新检测", "secondary", size="xs", icon_name="refresh")
            recheck.clicked.connect(lambda _=False, tid=tool_id: self._recheck_tool(tid))
            card.box.addWidget(recheck)
        return card

    def _plan_dep_row(self, dep: dict[str, Any]) -> QWidget:
        status = str(dep.get("status") or "unknown")
        tone = {"ready": "green", "missing": "red", "degraded": "amber", "unknown": "gray"}.get(status, "gray")
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(label(str(dep.get("name") or dep.get("id") or ""), "h3"))
        req = str(dep.get("requirement") or "")
        if req:
            row.addWidget(label(req, "small", wrap=True), 1)
        row.addStretch(1)
        row.addWidget(badge(status, tone))
        note = str(dep.get("note") or "")
        if note:
            row.addWidget(label(note, "small", wrap=True), 1)
        card = Card(object_name="cardFlat", margins=(14, 10, 14, 10), spacing=4)
        card.box.addLayout(row)
        return card

    # ------------------------------------------------------------------ step 4: install
    def _view_install(self) -> None:
        head = Card(margins=(16, 13, 16, 13), spacing=4)
        head.box.addWidget(label("一键安装", "h2"))
        head.box.addWidget(
            label(
                "平台按依赖顺序执行：前置工具检查 → 模型/组件部署 → 后置验证。可以随时离开此页，部署会在后台继续。",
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
                name = item.get("name") or item.get("model_id") or item.get("component_id") or "组件"
                err_card.box.addWidget(label(f"• {name}：{item.get('error')}", "error", wrap=True))
                hint = str(item.get("hint") or "").strip()
                if hint:
                    err_card.box.addWidget(label(f"修复建议：{hint}", "warn", wrap=True))
            self.body.addWidget(err_card)

        # 前置工具检查
        tools = self._plan_tools()
        if tools:
            tool_card = Card()
            tool_card.box.addWidget(label("前置工具检查", "h2"))
            for tool in tools:
                tool_card.box.addWidget(self._plan_tool_card(tool))
            self.body.addWidget(tool_card)

        # 模型 / 组件部署
        deploy_status = self._deploy_status
        if not deploy_status:
            card = Card()
            card.box.addWidget(label("无需下载安装", "h2"))
            card.box.addWidget(
                label("所选组件全部复用本机已有模型，或已暂时跳过。可以直接进入下一步。", "muted", wrap=True)
            )
            self.body.addWidget(card)
        else:
            dep_card = Card()
            dep_card.box.addWidget(label("模型 / 组件部署", "h2"))
            for dep in deploy_status:
                dep_card.box.addWidget(self._deploy_card(dep))
            self.body.addWidget(dep_card)
            actions = QHBoxLayout()
            actions.addStretch(1)
            open_deploy = make_button("去部署中心查看完整日志 →", "secondary", size="sm")
            open_deploy.clicked.connect(lambda: self.ctx.navigate("deploy"))
            actions.addWidget(open_deploy)
            self.body.addLayout(actions)

        # 后置验证
        verify_card = Card()
        verify_card.box.addWidget(label("后置验证", "h2"))
        verify = self._verify
        if verify and verify.get("items"):
            for item in verify["items"]:
                verify_card.box.addWidget(self._verify_row(item))
        else:
            verify_card.box.addWidget(label("部署完成后这里会逐项校验模型是否就绪。", "small", wrap=True))
        verify_btn = make_button("重新验证", "secondary", size="sm", icon_name="check")
        verify_btn.clicked.connect(self._verify_all)
        verify_card.box.addWidget(verify_btn)
        self.body.addWidget(verify_card)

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
        bar_tone = "lime" if tone == "green" else ("red" if tone == "red" else "cyan")
        card.box.addWidget(ProgressBar(int(dep.get("progress") or 0), bar_tone))

        stage = STAGE_TITLES.get(str(dep.get("current_stage") or ""), str(dep.get("current_stage") or ""))
        if dep.get("error"):
            card.box.addWidget(label(f"失败原因：{dep.get('error')}", "error", wrap=True))
        elif stage:
            card.box.addWidget(label(f"当前阶段：{stage}", "small"))
        elif status == "succeeded":
            card.box.addWidget(label("部署完成，服务已启动并通过验证。", "ok", wrap=True))
        elif status == "queued":
            card.box.addWidget(label("排队中，等待执行…", "small"))

        hint = str(dep.get("hint") or "")
        if hint:
            card.box.addWidget(label("修复建议：" + hint, "warn", wrap=True))

        logs = dep.get("logs") or ""
        if isinstance(logs, list):
            logs = "\n".join(str(line) for line in logs)
        logs = str(logs or "").strip()
        if logs:
            lines = logs.splitlines()[-6:]
            log_box = QFrame()
            log_box.setObjectName("logBox")
            log_lay = QVBoxLayout(log_box)
            log_lay.setContentsMargins(10, 8, 10, 8)
            for line in lines:
                log_lay.addWidget(label(line, "small", wrap=True, selectable=True))
            card.box.addWidget(log_box)

        comp_id = str(dep.get("component_id") or "")
        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)
        if status == "failed":
            retry = make_button("重试", "primary", size="xs")
            retry.clicked.connect(lambda _=False, cid=comp_id: self._retry_component(cid))
            actions.addWidget(retry)
        elif status == "cancelled":
            restart = make_button("重新开始", "secondary", size="xs")
            restart.clicked.connect(lambda _=False, cid=comp_id: self._retry_component(cid))
            actions.addWidget(restart)
        if status == "paused":
            resume = make_button("继续", "secondary", size="xs")
            resume.clicked.connect(lambda _=False, cid=comp_id: self._resume_component(cid))
            actions.addWidget(resume)
        elif status in {"queued", "running"}:
            pause = make_button("暂停", "secondary", size="xs")
            pause.clicked.connect(lambda _=False, cid=comp_id: self._pause_component(cid))
            actions.addWidget(pause)
        if status in CANCELABLE_STATUSES:
            cancel = make_button("取消", "ghost", size="xs")
            cancel.clicked.connect(lambda _=False, cid=comp_id: self._cancel_component(cid))
            actions.addWidget(cancel)
        card.box.addLayout(actions)
        return card

    def _verify_row(self, item: dict[str, Any]) -> QWidget:
        ok = bool(item.get("ok"))
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(badge("✓" if ok else "✗", "green" if ok else "red"))
        row.addWidget(label(str(item.get("title") or item.get("component_id") or ""), "h3"))
        reason = str(item.get("reason") or "")
        if reason:
            row.addWidget(label(reason, "small", wrap=True), 1)
        row.addStretch(1)
        card = Card(object_name="cardFlat", margins=(14, 10, 14, 10), spacing=4)
        card.box.addLayout(row)
        return card

    # ------------------------------------------------------------------ step 5: finish
    def _open_github_star(self) -> None:
        """Open the public GitHub repository on an explicit click (non-blocking)."""

        if not open_github_repo():
            self.ctx.toast(f"没能打开浏览器，可手动访问 {GITHUB_REPO_URL}", "warn", 3200)

    # ------------------------------------------------------------ model trials
    def _all_trial_configs(self) -> dict[str, dict[str, Any]]:
        configs: dict[str, dict[str, Any]] = {}
        for tier in (self._trial_options or {}).get("tiers") or []:
            for cfg in tier.get("configs") or []:
                cid = str(cfg.get("id") or "")
                if cid:
                    configs[cid] = {**cfg, "tier": tier}
        return configs

    def _default_trial_config_id(self, configs: dict[str, dict[str, Any]]) -> str:
        """默认勾选：优先当前手动档位 → 已安装 → 推荐档位首项。"""

        target_tier = "" if self._tier_auto() else self._tier_choice()
        if target_tier:
            in_tier = [cfg for cfg in configs.values() if str((cfg.get("tier") or {}).get("id") or "") == target_tier]
            if in_tier:
                installed = [cfg for cfg in in_tier if cfg.get("installed")]
                return str((installed or in_tier)[0].get("id"))
        installed_any = [cfg for cfg in configs.values() if cfg.get("installed")]
        recommended = [cfg for cfg in configs.values() if (cfg.get("tier") or {}).get("recommended")]
        if recommended:
            installed_rec = [cfg for cfg in recommended if cfg.get("installed")]
            return str((installed_rec or recommended)[0].get("id"))
        if installed_any:
            return str(installed_any[0].get("id"))
        return str(next(iter(configs.values())).get("id"))

    def _sync_trial_checks(self) -> None:
        configs = self._all_trial_configs()
        if not configs:
            self._trial_checks = {}
            return
        # 目录/档位变化后剔除失效的旧勾选 id，避免提交不存在的配置。
        self._trial_checks = {cid: bool(self._trial_checks.get(cid)) for cid in configs}
        has_any = any(self._trial_checks.values())
        if not has_any:
            default_id = self._default_trial_config_id(configs)
            self._trial_checks = {cid: cid == default_id for cid in configs}

    def _trial_selection_summary(self) -> str:
        configs = self._all_trial_configs()
        chosen = [configs[cid] for cid, on in self._trial_checks.items() if on and cid in configs]
        if not chosen:
            return "尚未选择要测试的文本配置（不测试也可以直接开始使用）"
        names = "、".join(str(c.get("name") or c.get("model_id") or "") for c in chosen[:3])
        if len(chosen) > 3:
            names += f" 等 {len(chosen)} 项"
        download_gb = sum(float(c.get("size_gb") or 0.0) for c in chosen if not c.get("installed"))
        if download_gb > 0:
            return f"已选：{names} · 预计需下载约 {download_gb:.1f} GB（不测试也可直接开始使用）"
        return f"已选：{names} · 所选模型都已在本机"

    def _trial_toggle(self, cid: str, checked: bool) -> None:
        self._trial_checks[cid] = bool(checked)
        # 选择变化后旧的磁盘写入确认不再沿用，必须针对新的选择组合重新确认。
        self._trial_disk_ack = False
        with contextlib.suppress(Exception):
            if self._trial_disk_ack_cb is not None:
                self._trial_disk_ack_cb.blockSignals(True)
                self._trial_disk_ack_cb.setChecked(False)
                self._trial_disk_ack_cb.blockSignals(False)
        self._refresh_trial_controls()

    def _selected_trial_configs(self) -> list[dict[str, Any]]:
        configs = self._all_trial_configs()
        return [configs[cid] for cid, on in self._trial_checks.items() if on and cid in configs]

    def _trial_disk_ack_toggle(self, checked: bool) -> None:
        self._trial_disk_ack = bool(checked)
        self._refresh_trial_controls()

    def _refresh_trial_controls(self) -> None:
        selected = self._selected_trial_configs()
        needs_disk_ack = any(config_uses_disk_streaming(cfg) for cfg in selected)
        if not needs_disk_ack:
            self._trial_disk_ack = False
        with contextlib.suppress(Exception):
            if self._trial_summary_label is not None:
                self._trial_summary_label.setText(self._trial_selection_summary())
        with contextlib.suppress(Exception):
            if self._trial_disk_risk_note is not None:
                self._trial_disk_risk_note.setVisible(needs_disk_ack)
        with contextlib.suppress(Exception):
            if self._trial_disk_ack_cb is not None:
                self._trial_disk_ack_cb.setVisible(needs_disk_ack)
                self._trial_disk_ack_cb.blockSignals(True)
                self._trial_disk_ack_cb.setChecked(bool(self._trial_disk_ack) if needs_disk_ack else False)
                self._trial_disk_ack_cb.blockSignals(False)
        with contextlib.suppress(Exception):
            if self._trial_start_btn is not None:
                self._trial_start_btn.setEnabled(bool(selected) and (not needs_disk_ack or self._trial_disk_ack))
                if needs_disk_ack and not self._trial_disk_ack:
                    self._trial_start_btn.setToolTip("先勾选知情确认，再开始测试")
                else:
                    self._trial_start_btn.setToolTip("先在上方勾选要测试的文本模型；未勾选时不可开始")

    def _sync_trial_poll(self) -> None:
        run = (self._trial_state or {}).get("run") or {}
        running = str(run.get("status") or "") == "running"
        visible = self._loaded and (
            (self._is_simple() and self._simple_phase == "done") or (not self._is_simple() and self._step == 5)
        )
        if running and visible:
            if not self._trial_poll.isActive():
                self._trial_poll.start()
        else:
            self._trial_poll.stop()

    def _poll_trials(self) -> None:
        if self._trial_polling:
            return
        self._trial_polling = True
        epoch = self._trial_epoch

        def _work() -> dict[str, Any]:
            return self.onboarding.trial_status()

        def _ok(state: dict[str, Any]) -> None:
            self._trial_polling = False
            if epoch != self._trial_epoch:
                return
            changed = state != self._trial_state
            if changed:
                self._trial_state = state
                if self._trial_options is not None:
                    self._trial_options["trial_state"] = state
                    self._trial_options["upload"] = state.get("upload") or {}
                    self._trial_options["last_run"] = state.get("run") or {}
                if (self._is_simple() and self._simple_phase == "done") or (not self._is_simple() and self._step == 5):
                    self._rerender_keep_scroll()
            if str((state.get("run") or {}).get("status") or "") != "running":
                self._trial_poll.stop()

        def _err(_message: str) -> None:
            self._trial_polling = False

        run_task(_work, on_ok=_ok, on_err=_err)

    def _trial_start(self) -> None:
        configs = self._all_trial_configs()
        selected = [cid for cid, checked in self._trial_checks.items() if checked and cid in configs]
        if not selected:
            self.ctx.toast("先勾选至少一个想测试的配置。", "warn", 2600)
            return
        disk_spill = [configs[cid] for cid in selected if config_uses_disk_streaming(configs[cid])]
        if disk_spill and not self._trial_disk_ack:
            self.ctx.toast(
                "请先勾选知情确认，再开始测试。",
                "warn",
                3600,
            )
            self._refresh_trial_controls()
            return
        disk_ack = bool(self._trial_disk_ack)
        missing = [configs[cid] for cid in selected if not configs[cid].get("installed")]
        download_gb = sum(float(c.get("size_gb") or 0.0) for c in missing)
        if download_gb >= 3.0:
            names = "、".join(str(c.get("name") or c.get("model_id") or "") for c in missing[:3])
            if not self.ctx.confirm(
                "开始下载并测试？",
                f"所选配置中有未安装的文本模型（{names}），预计需下载约 {download_gb:.1f} GB。确定开始测试吗？",
                "开始测试",
            ):
                return
        epoch = self._trial_epoch + 1
        self._trial_epoch = epoch
        # 每次开始测试都需要重新确认；避免旧勾选状态沿用到后续测试。
        self._trial_disk_ack = False
        with contextlib.suppress(Exception):
            if self._trial_start_btn is not None:
                self._trial_start_btn.setEnabled(False)

        def _work() -> dict[str, Any]:
            return self.onboarding.start_model_trials(selected, disk_write_ack=disk_ack)

        def _ok(state: dict[str, Any]) -> None:
            if epoch != self._trial_epoch:
                return
            self._trial_state = state
            if self._trial_options is not None:
                self._trial_options["trial_state"] = state
                self._trial_options["last_run"] = state.get("run") or {}
                self._trial_options["upload"] = state.get("upload") or {}
            self._rerender_keep_scroll()
            self._sync_trial_poll()
            self.ctx.toast("已开始下载并实测所选配置，下方实时显示进度", "info", 2600)

        def _err(message: str) -> None:
            if epoch != self._trial_epoch:
                return
            self._refresh_trial_controls()
            self.ctx.toast(f"无法开始测试：{friendly_error(message)}", "error", 3600)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _trial_cancel(self) -> None:
        epoch = self._trial_epoch + 1
        self._trial_epoch = epoch

        def _work() -> dict[str, Any]:
            return self.onboarding.cancel_model_trials()

        def _ok(state: dict[str, Any]) -> None:
            if epoch != self._trial_epoch:
                return
            self._trial_state = state
            if self._trial_options is not None:
                self._trial_options["trial_state"] = state
                self._trial_options["last_run"] = state.get("run") or {}
            self._rerender_keep_scroll()
            self._sync_trial_poll()
            self.ctx.toast("已取消本次模型测试，已下载的模型会保留", "info", 2400)

        def _err(message: str) -> None:
            self.ctx.toast(f"取消测试失败：{friendly_error(message)}", "error", 3200)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _trial_upload(self, consent: bool) -> None:
        if self._trial_upload_busy:
            return
        self._trial_upload_busy = True
        if consent:
            self.ctx.toast("正在匿名上传实测数据…", "info", 1800)

        def _work() -> dict[str, Any]:
            return self.onboarding.set_trial_upload_consent(consent)

        def _ok(state: dict[str, Any]) -> None:
            self._trial_upload_busy = False
            self._trial_state = state
            upload = state.get("upload") or {}
            if self._trial_options is not None:
                self._trial_options["upload"] = upload
                self._trial_options["trial_state"] = state
            self._rerender_keep_scroll()
            status = str(upload.get("status") or "")
            if status == "uploaded":
                self.ctx.toast("匿名上传完成，感谢帮助其他用户优化模型选择", "success", 3000)
            elif status == "declined":
                self.ctx.toast("已保留在本机，不会上传", "info", 2000)
            elif status == "failed":
                self.ctx.toast(f"上传没有成功：{upload.get('message') or '请稍后重试'}", "warn", 3600)

        def _err(message: str) -> None:
            self._trial_upload_busy = False
            self.ctx.toast(f"上传失败：{friendly_error(message)}", "error", 3600)
            self._rerender_keep_scroll()

        run_task(_work, on_ok=_ok, on_err=_err)

    def _ready_models_summary_card(self) -> Card | None:
        """完成页先展示本次已选/已就绪模型，再进入可选的实测向导。"""

        plan = self._plan or {}
        models = [m for m in (plan.get("models") or []) if isinstance(m, dict) and m.get("name")]
        if not models:
            return None
        card = Card(margins=(16, 12, 16, 12), spacing=5)
        ready_n = sum(1 for m in models if str(m.get("status") or "") in {"ready", "deployed", "succeeded"})
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("本次已选 / 已就绪模型", "h2"), 1)
        top.addWidget(badge(f"{ready_n}/{len(models)} 已就绪", "green" if ready_n == len(models) else "amber"))
        card.box.addLayout(top)
        status_text = {
            "ready": "已就绪（复用本机）",
            "deployed": "已就绪",
            "succeeded": "已就绪",
            "deploy": "待部署",
            "skipped": "已跳过",
            "missing": "未就绪",
            "missing_tool": "工具未就绪",
        }
        for model in models[:10]:
            status = str(model.get("status") or "")
            size = model.get("size_gb")
            size_text = f" · {float(size):g} GB" if isinstance(size, (int, float)) and size else ""
            card.box.addWidget(
                label(
                    f"• {model.get('title') or model.get('component_id') or '模型'}：{model.get('name')}"
                    f"{size_text} · {status_text.get(status, status or '未知')}",
                    "small" if status in {"ready", "deployed", "succeeded"} else "warn",
                    wrap=True,
                )
            )
        card.box.addWidget(
            label("以上是本次引导为你选定并准备的模型；下方实测只验证文本模型，属于可选项。", "muted", wrap=True)
        )
        return card

    def _add_trial_wizard(self) -> None:
        self._trial_summary_label = None
        self._trial_start_btn = None
        self._trial_disk_ack_cb = None
        self._trial_disk_risk_note = None
        opts = self._trial_options or {}
        tiers = opts.get("tiers") or []
        state = self._trial_state or opts.get("trial_state") or {}
        run = state.get("run") or opts.get("last_run") or {}
        items = run.get("items") or []
        if not tiers and not items:
            return
        self._sync_trial_checks()
        items_by_id = {str(i.get("config_id") or i.get("id") or ""): i for i in items if isinstance(i, dict)}
        running = str(run.get("status") or "") == "running"
        run_status = str(run.get("status") or "idle")

        # 操作顺序：标题说明 → 模型/档位勾选列表 → 选择摘要与开始/重新测试按钮 → 进度/结果/上传。
        simple = self._is_simple()
        self.body.addWidget(self._trial_header_card(opts, run, running, simple=simple))
        for tier in tiers:
            self.body.addWidget(self._trial_tier_card(tier, items_by_id, running=running, simple=simple))
        self.body.addWidget(self._trial_action_card(opts, run, running))
        if running:
            self.body.addWidget(self._trial_progress_card(run, items, running=True))
            return
        done_items = [
            i for i in items if isinstance(i, dict) and i.get("status") == "done" and isinstance(i.get("result"), dict)
        ]
        failed_items = [i for i in items if isinstance(i, dict) and i.get("status") == "failed"]
        cancelled_items = [i for i in items if isinstance(i, dict) and i.get("status") == "cancelled"]
        if run and run_status in {"partial", "failed", "cancelled"}:
            self.body.addWidget(self._trial_run_notice(run, run_status))
        problem_items = failed_items + cancelled_items
        if done_items or problem_items:
            self.body.addWidget(self._trial_results_card(done_items, problem_items, items))
        if done_items:
            upload_card = self._trial_upload_card(opts, state.get("upload") or {})
            if upload_card is not None:
                self.body.addWidget(upload_card)
        if not simple:
            rankings_card = self._community_rankings_card(opts)
            if rankings_card is not None:
                self.body.addWidget(rankings_card)

    def _trial_run_notice(self, run: dict[str, Any], status: str) -> Card:
        messages = {
            "cancelled": "本轮测试已取消；已下载的模型会保留，可重新勾选后再测试，不测试也可以直接开始使用。",
            "failed": "本轮测试未成功，请查看下方失败原因后可重新测试，不测试也可以直接开始使用。",
            "partial": "本轮测试部分完成，失败或取消的配置见下方；可重新勾选后再次测试。",
        }
        tones = {"cancelled": "gray", "failed": "red", "partial": "amber"}
        labels = {"cancelled": "已取消", "failed": "测试失败", "partial": "部分完成"}
        card = Card(flat=True, margins=(16, 10, 16, 10), spacing=4)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label(messages.get(status, "本轮测试未完成。"), "small", wrap=True), 1)
        row.addWidget(badge(labels.get(status, status), tones.get(status, "gray")))
        card.box.addLayout(row)
        return card

    def _community_rankings_card(self, opts: dict[str, Any]) -> Card | None:
        raw_gpu = opts.get("community_gpu")
        gpu: dict[str, Any] = raw_gpu if isinstance(raw_gpu, dict) else {}
        raw_rankings = opts.get("community_rankings")
        rankings: list[Any] = raw_rankings if isinstance(raw_rankings, list) else []
        raw_trust = opts.get("trust_snapshot")
        trust: dict[str, Any] = raw_trust if isinstance(raw_trust, dict) else {}
        card = Card(margins=(16, 12, 16, 12), spacing=5)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("同显卡 + 内存 + 量化：社区实测排行", "h3"), 1)
        if trust.get("verified"):
            tone = "green" if trust.get("fresh") else "gray"
            text = f"可信快照 v{int(trust.get('version') or 0)}" + (
                "" if trust.get("fresh") else "（离线缓存/可能过期）"
            )
            top.addWidget(badge(text, tone))
        card.box.addLayout(top)
        gpu_text = " ".join(
            part for part in (str(gpu.get("gpu_label") or ""), str(gpu.get("ram_bucket") or "")) if part
        )
        if gpu_text:
            card.box.addWidget(label(f"本机基准：{gpu_text}（仅统计样本数 ≥ 3 的匿名聚合）", "small", wrap=True))
        if not rankings:
            card.box.addWidget(
                label("暂无同显卡 + 内存 + 量化配置的社区实测样本，不使用伪造数据。", "muted", wrap=True)
            )
            return card
        for idx, row in enumerate(rankings[:8], start=1):
            card.box.addWidget(
                label(
                    f"{idx}. {row.get('model_id')} · {row.get('quant')} · {row.get('ram_bucket') or ''} · "
                    f"均值 {float(row.get('avg_tokens_per_sec') or 0):g} tokens/s"
                    f"（中位 {float(row.get('median_tokens_per_sec') or 0):g}）· "
                    f"首 token {float(row.get('avg_ttft_s') or 0):g}s · {int(row.get('samples') or 0)} 个样本",
                    "small",
                    wrap=True,
                )
            )
        source_text = str(opts.get("recipe_source") or "local-default")
        generated = str(trust.get("generated_at") or "")
        card.box.addWidget(
            label(
                f"推荐配方来源：{source_text}" + (f" · 更新时间 {generated}" if generated else ""), "muted", wrap=True
            )
        )
        return card

    def _trial_header_card(
        self, opts: dict[str, Any], run: dict[str, Any], running: bool, *, simple: bool = False
    ) -> Card:
        card = Card(margins=(20, 16, 20, 16), spacing=7)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("可选：实测多种文本模型", "h2"), 1)
        hw = opts.get("hardware") or {}
        if not simple and hw.get("summary"):
            top.addWidget(badge(str(hw["summary"]), "gray"))
        card.box.addLayout(top)
        if simple:
            card.box.addWidget(
                label(
                    "按你的硬件选了下面几个模型，勾选一个或多个试试速度；不测试也能直接开始使用。",
                    "muted",
                    wrap=True,
                )
            )
        else:
            card.box.addWidget(
                label(
                    "引导已按你的用途和硬件选好并准备好了模型。下面按轻松 / 中等 / 吃力 / 榨干四个档位"
                    "列出不同的文本模型（同一模型只出现一次），可同时勾选多个对比；软件会自动下载缺少的"
                    "文本模型并依次跑真实测试，不测试也可以直接开始使用。",
                    "muted",
                    wrap=True,
                )
            )
            card.box.addWidget(
                label(
                    "预测 = 基于当前硬件的理论估算；实测 = 本机 Ollama 流式生成"
                    "（temperature=0，固定提示词，最多 96 tokens），并记录实际加载占用与总耗时。"
                    "配套的图像/视频/3D 模型只是推荐搭配，不参与本次跑分。",
                    "small",
                    wrap=True,
                )
            )
        shortage = opts.get("tier_shortage")
        if isinstance(shortage, dict) and shortage.get("reason"):
            card.box.addWidget(label(f"档位说明：{shortage['reason']}", "warn", wrap=True))
        return card

    def _trial_action_card(self, opts: dict[str, Any], run: dict[str, Any], running: bool) -> Card:
        """模型/档位列表之后的已选摘要与开始/重新测试操作条。"""

        card = Card(margins=(16, 12, 16, 12), spacing=6)
        selected = self._selected_trial_configs()
        needs_disk_ack = any(config_uses_disk_streaming(cfg) for cfg in selected)
        if not needs_disk_ack:
            self._trial_disk_ack = False
        row = QHBoxLayout()
        row.setSpacing(8)
        summary = label(self._trial_selection_summary(), "small", wrap=True)
        self._trial_summary_label = summary
        row.addWidget(summary, 1)
        if running:
            row.addWidget(badge("实测进行中", "cyan"))
        else:
            has_results = any(
                isinstance(i, dict) and i.get("status") in {"done", "failed", "cancelled"}
                for i in (run.get("items") or [])
            )
            btn = make_button("重新测试所选配置" if has_results else "开始测试所选配置", "primary", size="sm")
            btn.setObjectName("trialStartButton")
            btn.setEnabled(bool(selected) and (not needs_disk_ack or self._trial_disk_ack))
            btn.setToolTip(
                "先勾选知情确认，再开始测试"
                if needs_disk_ack and not self._trial_disk_ack
                else "先在上方勾选要测试的文本模型；未勾选时不可开始"
            )
            btn.clicked.connect(lambda _=False: self._trial_start())
            self._trial_start_btn = btn
            row.addWidget(btn)
        card.box.addLayout(row)
        if not running:
            note = label(DISK_SPILL_RISK_DETAIL, "warn", wrap=True)
            note.setVisible(needs_disk_ack)
            self._trial_disk_risk_note = note
            card.box.addWidget(note)
            ack_row = QHBoxLayout()
            ack_row.setSpacing(8)
            ack_cb = CheckBox(DISK_SPILL_CONSENT_TEXT)
            ack_cb.setObjectName("trialDiskRiskCheckBox")
            ack_cb.setChecked(bool(self._trial_disk_ack) if needs_disk_ack else False)
            ack_cb.setVisible(needs_disk_ack)
            ack_cb.toggled.connect(lambda checked: self._trial_disk_ack_toggle(bool(checked)))
            self._trial_disk_ack_cb = ack_cb
            ack_row.addWidget(ack_cb, 1)
            card.box.addLayout(ack_row)
        return card

    def _trial_tier_card(
        self,
        tier: dict[str, Any],
        items_by_id: dict[str, dict[str, Any]],
        *,
        running: bool,
        simple: bool = False,
    ) -> Card:
        card = Card(flat=True, margins=(16, 12, 16, 12), spacing=5)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(f"{tier.get('name')}档", "h2"))
        if tier.get("recommended"):
            top.addWidget(badge("本机推荐", "green"))
        resource_label = str(tier.get("resource_label") or "")
        resource_tone = str(tier.get("resource_tone") or "gray")
        # 简单模式只说需要注意的事：全量驻留/无需卸载/不写盘的内存卸载等正向状态不展示。
        if resource_label and (not simple or resource_tone == "amber"):
            top.addWidget(badge(self._plain_risk_label(resource_label), resource_tone))
        top.addStretch(1)
        card.box.addLayout(top)
        if tier.get("tagline") and not simple:
            card.box.addWidget(label(str(tier["tagline"]), "small", wrap=True))
        bundles = tier.get("bundles") or []
        if bundles and not simple:
            bundle_parts = []
            for b in bundles[:3]:
                if not isinstance(b, dict) or not b.get("name"):
                    continue
                cat_label = TRIAL_CATEGORY_LABELS.get(str(b.get("category")), str(b.get("category")))
                part = f"{cat_label}：{b.get('name')}"
                if b.get("resource_label"):
                    part += f"（{b.get('resource_label')}）"
                if b.get("available") is False:
                    part += "（暂无/跨档去重，见下方说明）"
                bundle_parts.append(part)
            if bundle_parts:
                card.box.addWidget(label(f"配套模型：{' · '.join(bundle_parts)}", "small", wrap=True))
            for b in bundles[:3]:
                if not isinstance(b, dict) or b.get("available") is False:
                    continue
                summary = str(b.get("generation_summary") or "").strip()
                if summary:
                    cat_label = TRIAL_CATEGORY_LABELS.get(str(b.get("category")), str(b.get("category")))
                    card.box.addWidget(label(f"{cat_label}生成特点：{summary}", "small", wrap=True))
            for b in bundles[:3]:
                if isinstance(b, dict) and b.get("available") is False:
                    note = str(b.get("note") or "").strip()
                    if note:
                        card.box.addWidget(label(f"说明：{note}", "small", wrap=True))
            for gap in (tier.get("bundle_gaps") or [])[:3]:
                if isinstance(gap, dict) and gap.get("reason"):
                    card.box.addWidget(
                        label(
                            f"未展示{gap.get('name') or gap.get('category')}：{gap.get('reason')}",
                            "small",
                            wrap=True,
                        )
                    )

        configs = tier.get("configs") or []
        for idx, cfg in enumerate(configs):
            cid = str(cfg.get("id") or "")
            row = QHBoxLayout()
            row.setSpacing(10)
            cb = CheckBox()
            cb.setChecked(bool(self._trial_checks.get(cid)))
            cb.setEnabled(not running)
            cb.stateChanged.connect(lambda _state=0, c=cid, box=cb: self._trial_toggle(c, box.isChecked()))
            row.addWidget(cb, 0, Qt.AlignmentFlag.AlignTop)
            col = QVBoxLayout()
            col.setSpacing(3)
            head = QHBoxLayout()
            head.setSpacing(6)
            name_label = label(str(cfg.get("name") or cfg.get("model_id")), "h3", wrap=True)
            # 允许名称在横排里占满剩余宽度：否则 wrap 标签在 QHBoxLayout 里被徽标
            # 挤成 0 宽，模型名完全不可见。
            name_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            name_label.setMinimumWidth(120)
            head.addWidget(name_label, 1)
            if cfg.get("quant") and not simple:
                head.addWidget(badge(str(cfg["quant"]), "gray"))
            fit = cfg.get("fit") or {}
            fit_label = str(fit.get("resource_label") or "")
            fit_tone = str(fit.get("resource_tone") or "gray")
            if fit_label and (not simple or fit_tone == "amber"):
                head.addWidget(badge(self._plain_risk_label(fit_label), fit_tone))
            if cfg.get("installed"):
                head.addWidget(badge("已安装", "green"))
            else:
                head.addWidget(badge(f"需下载 {float(cfg.get('size_gb') or 0):g} GB", "blue"))
            head.addStretch(1)
            col.addLayout(head)
            generation_summary = str(cfg.get("generation_summary") or "").strip()
            if generation_summary and not simple:
                col.addWidget(label(f"生成特点：{generation_summary}", "small", wrap=True))

            pred = cfg.get("predicted") or {}
            prediction = cfg.get("prediction") or {}
            try:
                tps = float(pred.get("tokens_per_sec") or 0.0)
                ttft = float(pred.get("ttft_s") or 0.0)
                time512 = float(pred.get("time_512_s") or 0.0)
            except (TypeError, ValueError):
                tps = ttft = time512 = 0.0
            measured = str(prediction.get("confidence") or "") == "local_verified"
            prefix = "本机已有实测" if measured else "预测"
            if simple:
                if tps > 0:
                    col.addWidget(
                        label(
                            f"{'本机实测' if measured else '预计'}约 {tps:g} tokens/s",
                            "muted",
                            wrap=True,
                        )
                    )
            else:
                col.addWidget(
                    label(
                        f"{prefix}约 {tps:g} tokens/s · 首 token {ttft:g}s · 512 tokens 约 {time512:g}s",
                        "muted",
                        wrap=True,
                    )
                )
            community = cfg.get("community")
            if not simple and isinstance(community, dict) and community.get("samples"):
                col.addWidget(
                    label(
                        f"社区实测均值：{float(community.get('avg_tokens_per_sec') or 0):g} tokens/s · "
                        f"首 token {float(community.get('avg_ttft_s') or 0):g}s"
                        f"（{int(community.get('samples') or 0)} 次匿名样本）",
                        "small",
                        wrap=True,
                    )
                )
            item = items_by_id.get(cid)
            if item:
                status = str(item.get("status") or "queued")
                st_text, st_tone = TRIAL_STATUS_META.get(status, (status, "gray"))
                prog_row = QHBoxLayout()
                prog_row.setSpacing(8)
                bar = ProgressBar(int(item.get("percent") or 0), str(st_tone if st_tone != "gray" else "cyan"))
                prog_row.addWidget(bar, 1)
                prog_row.addWidget(label(f"{int(item.get('percent') or 0)}%", "small"))
                prog_row.addWidget(badge(st_text, st_tone))
                col.addLayout(prog_row)
                msg = str(item.get("message") or "").strip()
                if msg:
                    col.addWidget(label(msg, "small" if status != "failed" else "warn", wrap=True))
            row.addLayout(col, 1)
            card.box.addLayout(row)
            if idx < len(configs) - 1:
                card.box.addWidget(hline())
        return card

    def _trial_progress_card(self, run: dict[str, Any], items: list[dict[str, Any]], *, running: bool) -> Card:
        card = Card(margins=(16, 12, 16, 12), spacing=6)
        overall = int(run.get("overall_percent") or 0)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label(f"正在实测所选配置 · 总进度 {overall}%", "h3"), 1)
        if running:
            top.addWidget(badge("运行中", "cyan"))
            cancel = make_button("取消测试", "ghost", size="sm")
            cancel.clicked.connect(lambda _=False: self._trial_cancel())
            top.addWidget(cancel)
        card.box.addLayout(top)
        card.box.addWidget(ProgressBar(overall, "cyan"))
        current = None
        for item in items:
            if isinstance(item, dict) and item.get("status") in {"downloading", "testing"}:
                current = item
                break
        if current is not None:
            card.box.addWidget(
                label(
                    f"当前：{current.get('name') or current.get('model_id')} · {current.get('message') or '处理中…'}",
                    "muted",
                    wrap=True,
                )
            )
        elif running:
            card.box.addWidget(label("正在准备下一个配置…", "muted", wrap=True))
        return card

    def _trial_results_card(
        self,
        done_items: list[dict[str, Any]],
        failed_items: list[dict[str, Any]],
        all_items: list[dict[str, Any]],
    ) -> Card:
        card = Card(margins=(16, 14, 16, 14), spacing=8)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("实测结果对比", "h2"), 1)
        top.addWidget(
            badge(
                f"{len(done_items)}/{len(all_items)} 完成",
                "green" if len(done_items) == len(all_items) and done_items else "amber",
            )
        )
        card.box.addLayout(top)
        if done_items:
            tps_values = [float((i.get("result") or {}).get("tokens_per_sec") or 0.0) for i in done_items]
            ttfts = [float((i.get("result") or {}).get("ttft_s") or 0.0) for i in done_items]
            totals = [float((i.get("result") or {}).get("total_s") or 0.0) for i in done_items]
            fastest = max(tps_values) if tps_values else 0.0
            pairs = [
                ("最快实测生成速度", f"{fastest:g} tokens/s"),
                ("平均首 token 延迟", f"{sum(ttfts) / max(1, len(ttfts)):.2f} s"),
                ("平均总耗时", f"{sum(totals) / max(1, len(totals)):.1f} s"),
                (
                    "档位覆盖",
                    "、".join(dict.fromkeys(str(i.get("tier_name") or i.get("tier_id") or "") for i in done_items)),
                ),
            ]
            card.box.addWidget(info_grid(pairs, columns=2))
            ordered = sorted(done_items, key=lambda i: -float((i.get("result") or {}).get("tokens_per_sec") or 0.0))
            for idx, item in enumerate(ordered):
                res = item.get("result") or {}
                tps = float(res.get("tokens_per_sec") or 0.0)
                ttft = float(res.get("ttft_s") or 0.0)
                cold = res.get("cold_start_s")
                total = float(res.get("total_s") or 0.0)
                out_tokens = int(res.get("output_tokens") or 0)
                row = QVBoxLayout()
                row.setSpacing(3)
                hrow = QHBoxLayout()
                hrow.setSpacing(6)
                name_label = label(str(item.get("name") or item.get("model_id")), "h3", wrap=True)
                hrow.addWidget(name_label, 1)
                hrow.addWidget(badge(f"{item.get('tier_name') or item.get('tier_id')}档", "gray"))
                hrow.addWidget(label(f"{tps:g} tokens/s", "h3"))
                delta = res.get("delta_percent")
                pred = res.get("predicted") or item.get("predicted") or {}
                try:
                    pred_tps = float(pred.get("tokens_per_sec") or 0.0)
                except (TypeError, ValueError):
                    pred_tps = 0.0
                if isinstance(delta, (int, float)):
                    sign = "+" if float(delta) >= 0 else ""
                    tone = "green" if float(delta) >= 0 else "amber"
                    hrow.addWidget(badge(f"预测 {pred_tps:g} · 实测 {sign}{float(delta):g}%", tone))
                row.addLayout(hrow)
                bar = QProgressBar()
                bar.setRange(0, 100)
                bar.setValue(max(4, int(round(tps / max(fastest, 0.01) * 100))) if fastest > 0 else 0)
                bar.setTextVisible(False)
                bar.setFixedHeight(8)
                bar.setProperty("tone", "green" if idx == 0 else "cyan")
                row.addWidget(bar)
                cold_text = f" · 冷启动 {float(cold):g}s" if isinstance(cold, (int, float)) else ""
                row.addWidget(
                    label(
                        f"首 token {ttft:g}s{cold_text} · 总耗时 {total:g}s · 输出 {out_tokens} tokens",
                        "small",
                        wrap=True,
                    )
                )
                load_parts: list[str] = []
                loaded_vram = res.get("loaded_vram_gb")
                loaded_ram = res.get("loaded_ram_gb")
                loaded_total = res.get("loaded_total_gb")
                if isinstance(loaded_vram, (int, float)):
                    load_parts.append(f"显存 {float(loaded_vram):g} GB")
                if isinstance(loaded_ram, (int, float)):
                    load_parts.append(f"内存 {float(loaded_ram):g} GB")
                if load_parts:
                    row.addWidget(label("实测加载占用：" + " · ".join(load_parts), "small", wrap=True))
                elif isinstance(loaded_total, (int, float)):
                    row.addWidget(label(f"实测加载占用：{float(loaded_total):g} GB", "small", wrap=True))
                else:
                    fit_label = str((item.get("fit") or {}).get("resource_label") or "")
                    if fit_label:
                        row.addWidget(label(f"资源判定：{fit_label}", "small", wrap=True))
                sample = str(res.get("sample") or "").strip()
                if sample:
                    preview = sample[:120] + ("…" if len(sample) > 120 else "")
                    row.addWidget(label(f"输出节选：{preview}", "small", wrap=True))
                card.box.addLayout(row)
                if idx < len(ordered) - 1:
                    card.box.addWidget(hline())
            card.box.addWidget(
                label(
                    "实测数据来自本机 Ollama 流式跑分，并已写入本机跑分库；下次打开性能页可直接复用。"
                    "请结合输出节选、实测加载占用和耗时，选择最适合自己的模型。",
                    "small",
                    wrap=True,
                )
            )
        if failed_items:
            for item in failed_items:
                if str(item.get("status") or "") == "cancelled":
                    card.box.addWidget(
                        label(
                            f"已取消：{item.get('name') or item.get('model_id')} — 已下载的模型会保留",
                            "small",
                            wrap=True,
                        )
                    )
                    continue
                reason = item.get("error") or item.get("message") or "未知原因"
                card.box.addWidget(
                    label(
                        f"失败：{item.get('name') or item.get('model_id')} — {reason}",
                        "warn",
                        wrap=True,
                    )
                )
        return card

    def _trial_upload_card(self, opts: dict[str, Any], upload: dict[str, Any]) -> Card | None:
        status = str(upload.get("status") or "not_uploaded")
        if status == "uploaded":
            card = Card(flat=True, margins=(16, 12, 16, 12), spacing=5)
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(label("感谢你的贡献", "h3"))
            row.addWidget(badge("已匿名上传", "green"))
            row.addStretch(1)
            card.box.addLayout(row)
            card.box.addWidget(
                label(
                    str(upload.get("message") or "实测数据已匿名上传，将用于优化其他用户的模型推荐。"),
                    "muted",
                    wrap=True,
                )
            )
            return card
        configured = bool(opts.get("upload_configured"))
        if not configured and status not in {"declined"}:
            card = Card(flat=True, margins=(16, 12, 16, 12), spacing=5)
            row = QHBoxLayout()
            row.addWidget(label("匿名上传通道暂未配置", "h3"), 1)
            row.addWidget(badge("仅保存在本机", "gray"))
            card.box.addLayout(row)
            card.box.addWidget(
                label(
                    "本次实测结果已保存在本机；正式版配置上传服务器后，可选择匿名分享用于优化模型推荐。",
                    "muted",
                    wrap=True,
                )
            )
            return card
        if status == "declined":
            card = Card(flat=True, margins=(16, 12, 16, 12), spacing=5)
            row = QHBoxLayout()
            row.addWidget(label("本次测试结果仅保存在本机", "h3"), 1)
            row.addWidget(badge("未上传", "gray"))
            card.box.addLayout(row)
            card.box.addWidget(label("你选择了不上传，不会有任何测试数据离开这台电脑。", "muted", wrap=True))
            return card

        card = Card(margins=(16, 14, 16, 14), spacing=7)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label("愿意帮其他用户优化模型选择吗？", "h2"), 1)
        row.addWidget(badge("可选 · 匿名", "cyan"))
        card.box.addLayout(row)
        card.box.addWidget(
            label(
                "是否同意把本次实测数据匿名上传？只包含模型 ID、档位、生成速度、首 token 延迟、"
                "显存/内存容量约数、操作系统类型与软件版本；不包含个人文件、路径、主机名、GPU/CPU 型号或提示词内容。",
                "muted",
                wrap=True,
            )
        )
        if status == "failed":
            card.box.addWidget(
                label(
                    f"上次上传失败：{upload.get('message') or '未知错误'}。可以重试，或选择暂不上传。",
                    "warn",
                    wrap=True,
                )
            )
        elif status == "queued_local":
            card.box.addWidget(
                label(str(upload.get("message") or "数据已暂存在本机，可稍后重试上传。"), "warn", wrap=True)
            )
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        agree = make_button(
            "重试匿名上传" if status in {"failed", "queued_local"} else "同意并匿名上传", "primary", size="sm"
        )
        agree.setEnabled(not self._trial_upload_busy)
        agree.clicked.connect(lambda _=False: self._trial_upload(True))
        btn_row.addWidget(agree)
        decline = make_button("暂不上传", "secondary", size="sm")
        decline.setEnabled(not self._trial_upload_busy)
        decline.clicked.connect(lambda _=False: self._trial_upload(False))
        btn_row.addWidget(decline)
        btn_row.addStretch(1)
        card.box.addLayout(btn_row)
        return card

    def _star_card(self, *, simple: bool = False) -> Card:
        """Optional GitHub Star prompt shown on the completion step of both modes.

        Clicking only opens the repository in the system browser; it never
        completes/skips the wizard, and not clicking it never blocks completion.
        """

        card = Card(margins=(16, 12, 16, 12), spacing=6)
        title = "喜欢的话，给项目点个 Star 吧" if simple else "喜欢 Local AI Hub？"
        desc = (
            "去 GitHub 给 Local AI Hub 点个 Star 是对我们最好的鼓励；这是可跳过的，不点也不影响继续使用。"
            if simple
            else "如果这个项目对你有帮助，欢迎去 GitHub 给项目点个 Star；这是完全可选的，不点也不影响完成引导。"
        )
        card.box.addWidget(label(title, "h3"))
        card.box.addWidget(label(desc, "muted", wrap=True))
        row = QHBoxLayout()
        row.setSpacing(8)
        star_btn = make_button("去项目点个 Star", "secondary", size="sm", icon_name="star")
        star_btn.setObjectName("onboardingStarBtn")
        star_btn.setToolTip(f"在浏览器中打开 {GITHUB_REPO_URL}（不会自动跳转，也不会影响引导完成）")
        star_btn.clicked.connect(lambda _=False: self._open_github_star())
        row.addWidget(star_btn)
        row.addStretch(1)
        card.box.addLayout(row)
        return card

    def _view_finish(self) -> None:
        state = self._state
        plan = self._plan or {}
        detected = self._detected or {}
        completed = state.get("status") == "completed"
        totals = detected.get("totals") or {}

        hero = Card(object_name="hero", margins=(24, 20, 24, 20), spacing=8)
        hero.box.addWidget(label("环境已就绪" if completed else "引导完成", "heroTitle"))
        ready_count = int(plan.get("verified") and 1 or 0) or int(totals.get("tools_ready") or 0)
        reuse = self._plan_reuse()
        selected_n = len(self._plan_models())
        installed_n = int(totals.get("models") or 0)
        tools_total = int(totals.get("tools_total") or 0)
        tools_ready = int(totals.get("tools_ready") or 0)
        # 统计项只在有真实数据时展示：避免在推荐/实测卡片旁边出现“0 个模型”这类
        # 与下方列表自相矛盾的空计数。计数口径分别对应本次选定模型与本机已装模型。
        segments: list[str] = []
        if ready_count:
            segments.append(f"就绪项 {ready_count}")
        if reuse:
            segments.append(f"复用本机 {len(reuse)} 项")
        if selected_n:
            segments.append(f"本次选定模型 {selected_n} 个")
        if installed_n:
            segments.append(f"本机已装模型 {installed_n} 个")
        if tools_total:
            segments.append(f"就绪工具 {tools_ready}/{tools_total}")
        subtitle = " · ".join(segments) or "需要的内容已经准备完成，可以开始使用了。"
        hero.box.addWidget(label(subtitle, "muted", wrap=True))
        self.body.addWidget(hero)

        blocking = plan.get("blocking") or []
        if blocking:
            warn_card = Card(margins=(16, 12, 16, 12), spacing=5)
            warn_card.box.addWidget(label("还有未完成项", "h2"))
            for item in blocking:
                warn_card.box.addWidget(
                    label(
                        f"• {item.get('title') or item.get('component_id')}：{item.get('reason') or '未就绪'}",
                        "warn",
                        wrap=True,
                    )
                )
            self.body.addWidget(warn_card)

        ready_card = self._ready_models_summary_card()
        if ready_card is not None:
            self.body.addWidget(ready_card)
        self._add_trial_wizard()

        next_steps = self._next_steps()
        if next_steps:
            card = Card()
            card.box.addWidget(label("接下来把本地模型用起来", "h2"))
            for step in next_steps:
                row = QHBoxLayout()
                row.setSpacing(12)
                col = QVBoxLayout()
                col.setSpacing(1)
                label_text = str(step.get("label") or step.get("key") or "")
                reason = str(step.get("reason") or "")
                col.addWidget(label(label_text, "h3"))
                if reason:
                    col.addWidget(label(reason, "small", wrap=True))
                row.addLayout(col, 1)
                if not step.get("ready", True):
                    row.addWidget(badge("未就绪", "amber"))
                btn = make_button("立即使用", "secondary", size="sm")
                step_key = str(step.get("key") or "")
                btn.clicked.connect(lambda _=False, k=step_key: self._start_using(k))
                row.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
                card.box.addLayout(row)
            self.body.addWidget(card)

        actions = Card(margins=(16, 12, 16, 12), spacing=6)
        row = QHBoxLayout()
        row.setSpacing(8)
        finish_btn = make_button("完成引导", "primary", size="sm")
        finish_btn.clicked.connect(lambda: self._finish())
        row.addWidget(finish_btn)
        if not bool(plan.get("can_complete", True)):
            force_btn = make_button("跳过未完成项，仍然完成", "secondary", size="sm")
            force_btn.clicked.connect(lambda: self._finish(force=True))
            row.addWidget(force_btn)
        row.addStretch(1)
        models_btn = make_button("打开模型库", "ghost", size="sm")
        models_btn.clicked.connect(lambda: self.ctx.navigate("models"))
        row.addWidget(models_btn)
        dashboard_btn = make_button("回到总览", "ghost", size="sm")
        dashboard_btn.clicked.connect(lambda: self.ctx.navigate("dashboard"))
        row.addWidget(dashboard_btn)
        actions.box.addLayout(row)
        self.body.addWidget(actions)
        # Star 是可选项，放到完成/打开模型库/回到总览之后作为次要位置。
        self.body.addWidget(self._star_card())
