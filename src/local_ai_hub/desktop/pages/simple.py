"""Simple-mode pages for Local AI Hub v0.15.0.

Simple mode is a complete, non-technical information architecture: a welcome
home with three big task cards, a purpose-grouped model download page, and a
basic settings page.  All pages call the same lifecycle services as complex
mode via ``container`` (AppContainer) and navigate via ``ctx`` (MainWindow).
"""

from __future__ import annotations

import contextlib
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from ...config import APP_NAME, APP_VERSION
from ...lifecycle.services import llama_runtime
from ..hardware_advice import PersonalizedAdviceCard
from ..widgets import (
    Card,
    ProgressBar,
    ResponsiveGrid,
    ScrollPage,
    ToggleSwitch,
    badge,
    card_title,
    copy_to_clipboard,
    fit_meta,
    fmt_gb,
    gguf_candidate_path,
    label,
    make_button,
)
from ..workers import run_task
from .community import SimpleCommunityCard

PRIVACY_NOTICE = "默认在本机运行，模型和作品都保存在你的电脑里；只有你主动接入远程模型地址时，内容才会发送出去。"
DEFAULT_SIMPLE_TEST_PROMPT = "1+1等于几？请只回答数字。"

PURPOSE_GROUPS: list[tuple[str, str, str]] = [
    ("text", "文本助手", "文本模型用于交给 AI、AI 3D 建模等流程。"),
    ("image", "画图", "用一句话描述，让 AI 生成图片。"),
    ("video", "视频", "生成短视频片段（可先下载备用）。"),
    ("3d", "3D", "生成 3D 模型与素材（可先下载备用）。"),
    ("audio", "音频", "生成配音与音乐（可先下载备用）。"),
]

SIMPLE_MODEL_TYPES: dict[str, str] = {
    "chat": "文本助手",
    "image": "画图",
    "video": "视频",
    "3d": "3D",
    "audio": "语音",
    "other": "组件/其他",
}


def simple_model_kind(model: dict[str, Any]) -> str:
    """Classify an installed model for simple mode without hiding any entry.

    ``workbench.list_models`` marks every scanned model with a workbench type;
    unknown categories default to ``chat`` there (e.g. LoRA/VAE components and
    upscalers).  Simple mode keeps the list complete but separates those helper
    files from the chat / image tasks so the default task view stays sensible.
    """

    category = str(model.get("category") or "").strip().lower()
    wtype = str(model.get("workbench_type") or "").strip().lower()
    if category in {"component", "upscale"}:
        return "other"
    if wtype in SIMPLE_MODEL_TYPES:
        return wtype
    if category == "text":
        return "chat"
    if category == "image":
        return "image"
    return "other"


def simple_model_type_label(model: dict[str, Any]) -> str:
    return SIMPLE_MODEL_TYPES.get(simple_model_kind(model), "组件/其他")


def simple_model_status_text(model: dict[str, Any]) -> str:
    return "可用" if model.get("supported") else "已安装 · 需先准备"


def simple_model_advice(model: dict[str, Any]) -> str:
    """Plain-language next step for an installed model that is not ready yet."""

    if model.get("supported"):
        return ""
    custom = str(model.get("simple_advice") or "").strip()
    if custom:
        return custom
    kind = simple_model_kind(model)
    category = str(model.get("category") or "").strip().lower()
    runtime = str(model.get("runtime") or "").strip().lower()
    if kind == "chat":
        return (
            "这个文本模型已经装在你的电脑里，但还需要先启动或准备一下才能使用。可以到「模型下载」完成准备，再回来使用。"
        )
    if kind == "image":
        if category == "image" and runtime == "comfyui":
            return (
                "这个画图模型已经装在你的电脑里，但还需要先准备好画图环境才能使用。"
                "可以到「模型下载」下载推荐画图模型，或进入 AI 漫剧让系统自动准备。"
            )
        return (
            "这个画图模型已经装在你的电脑里，但还需要先准备一下才能使用。可以到「模型下载」完成准备，再回来就能画图。"
        )
    return (
        f"这个模型已经装在你的电脑里（类型：{simple_model_type_label(model)}），"
        "简单模式暂时只能直接使用画图模型，可切换到专业模式查看详情。"
    )


def friendly_error(message: Any = "") -> str:
    """Translate technical failures into plain Chinese with a next step.

    简单面向小白：不出现「显存 / 量化 / GGUF / 端口 / 运行时 / ComfyUI」等术语。
    """

    raw = str(message or "")
    low = raw.lower()

    def has(*keys: str) -> bool:
        return any(k in raw or k in low for k in keys)

    # 服务未启动 / 连接被拒绝：引导去下载模型或重试。
    if has("connection refused", "refused", "拒绝连接", "not running", "未启动", "服务未启动", "connect to"):
        return "画图服务好像还没启动，重试一次，或去模型下载里准备好模型。"
    # 网络断开 / 超时。
    if has("network", "timeout", "timed out", "connection", "网络", "超时", "连接"):
        return "网络好像不太稳定，请检查网络后再试一次。"
    # 磁盘空间不足。
    if has("disk", "space", "空间", "磁盘", "存储", "no space"):
        return "磁盘空间不够，请先清理一些空间，然后再试一次。"
    # 电脑当前内存不够用（注意：不对小白说「显存」这个词）。
    if has("memor", "vram", "memory", "显存", "内存", "out of memory", "cuda"):
        return "电脑当前内存不够用，请关掉一些占资源的程序后再试。"
    # 模型缺失。
    if has("model", "missing", "不存在", "模型", "not found", "404"):
        return "还缺少需要的模型，去「模型下载」里准备好后再试。"
    # 权限不足。
    if has("permission", "权限", "denied", "eacces", "access"):
        return "权限不足，请换一个可以写入的存储位置后再试。"
    # 下载中断：断点保留，可接着下。
    if has("paused", "cancelled", "canceled", "interrupted", "中断", "断点", ".part", "resume"):
        return "已下载的部分会保留，重新点一次可以接着下。"
    return "这次没有成功，请再试一次；如果还不行，可以在「设置 → 关于」里导出诊断信息发给我们。"


def hosting_error(message: Any = "") -> str:
    """托管本机 GGUF 时的专属错误文案。

    与普通「画图模型不可用」区分：托管失败多为缺少受信 llama.cpp 运行时或端口被
    外部服务占用，不能泛化成「缺少需要的模型」，否则会误导用户去下载模型。
    """

    raw = str(message or "")
    low = raw.lower()

    def has(*keys: str) -> bool:
        return any(k in raw or k in low for k in keys)

    # 端口被外部进程/服务占用：本平台不接管、不终止外部进程。
    if has("端口") and has("占用", "in use", "occupied"):
        return "端口已被其他服务占用，本平台不会接管；请释放端口或换一个端口后重试。"
    # 缺少受信 llama.cpp 运行时（llama-server 可执行文件）。
    if has("llama-server", "llama.cpp", "llama_cpp", "llamacpp", "未检测到受信", "LLAMA_CPP_DIR"):
        return (
            "没有找到可用的 llama.cpp。请在本页「运行引擎（llama.cpp）」选择已有文件夹，"
            "或按需准备官方 CPU 便携运行时；无需设置环境变量。"
        )
    # 启动健康检查超时。
    if has("超时", "timeout", "timed out"):
        return "模型启动超时，请稍后重试；若反复出现，可切换到专业模式查看 llama.cpp 日志。"
    return friendly_error(raw)


def local_test_error(message: Any = "") -> str:
    """把本机测试推理失败转成可执行的下一步建议（不改写用户查询）。"""

    raw = str(message or "")
    low = raw.lower()

    def has(*keys: str) -> bool:
        return any(k in raw or k in low for k in keys)

    if has("端口") and has("占用", "in use", "occupied"):
        return "端口被其他程序占用，本平台不会接管；请关闭占用端口的程序，或重新启动模型后再试。"
    if has(
        "connection refused", "refused", "拒绝连接", "timeout", "timed out", "超时", "连接失败", "not running", "未启动"
    ):
        return "模型服务暂时没有响应。请先点「停止」，再点「启动」，等卡片显示「运行中」后重试。"
    if has("空内容", "empty"):
        return "模型没有返回内容。请重试一次；如果仍然为空，请先停止再启动模型。"
    if has("内存", "memory", "out of memory", "vram"):
        return "电脑当前内存不足。请关闭占资源的程序后，先停止再启动模型重试。"
    if has("模型不存在", "not found", "找不到", "missing"):
        return "找不到这个已托管的模型文件。请确认原 GGUF 文件仍在原位置，然后重启程序重试。"
    return "这次测试没有成功。请重试一次；如果仍然失败，可以先「停止」再「启动」模型后重试。"


class SimpleHomePage(ScrollPage):
    """Non-technical welcome page: big cards (交给 AI / 画图 / AI 漫剧)."""

    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._token = 0
        self._loaded = False
        self._available = {"chat": False, "image": False}
        self._has_installed = {"chat": False, "image": False}
        self._models_loaded = False
        self._advice: dict[str, Any] = {}

    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self.load(quiet=self._loaded)

    def on_settings_changed(self) -> None:
        if self._loaded:
            self.load(quiet=True)

    def refresh(self, force: bool = False) -> None:
        self.load(quiet=False)

    def load(self, quiet: bool = False) -> None:
        self._token += 1
        token = self._token
        if not quiet:
            self.loading("正在准备你的首页…")

        def _work() -> dict[str, Any]:
            models: list[dict[str, Any]] = []
            advice: dict[str, Any] = {}
            if self.container is not None:
                try:
                    models = self.container.workbench.list_models()
                except Exception:  # noqa: BLE001 - home page should still render
                    models = []
                try:
                    advice = self.container.snapshot().personalized or {}
                except Exception:  # noqa: BLE001 - advice must never block the home page
                    advice = {}
            return {"models": models, "advice": advice}

        def _ok(data: dict[str, Any]) -> None:
            if token != self._token:
                return
            self._advice = data.get("advice") or {}
            models = [m for m in (data.get("models") or []) if isinstance(m, dict)]
            self._available = {
                "chat": any(simple_model_kind(m) == "chat" and m.get("supported") for m in models),
                "image": any(simple_model_kind(m) == "image" and m.get("supported") for m in models),
            }
            self._has_installed = {
                "chat": any(simple_model_kind(m) == "chat" for m in models),
                "image": any(simple_model_kind(m) == "image" for m in models),
            }
            self._models_loaded = True
            self._loaded = True
            self._render()

        def _err(_message: str) -> None:
            if token != self._token:
                return
            self._loaded = True
            self._available = {"chat": False, "image": False}
            self._has_installed = {"chat": False, "image": False}
            self._render()

        run_task(_work, on_ok=_ok, on_err=_err)

    def _home_risk_text(self) -> str:
        """Home 页只保留一条人话落盘风险提示；其余硬件细节收进专业模式。

        命中真实的磁盘流式 / spill 场景时返回一句简短提示；零写盘、不写盘
        或没有风险信号时返回空串，首页不重复警告、不堆术语。
        """

        advice = self._advice or {}
        scenarios = advice.get("scenarios") or []
        spill = any(isinstance(s, dict) and s.get("ssd_stream") for s in scenarios)
        if not spill:
            for raw in advice.get("limits") or []:
                text = str(raw or "")
                if (
                    any(k in text for k in ("写盘", "spill", "页面文件"))
                    and "零写盘" not in text
                    and "不写盘" not in text
                ):
                    spill = True
                    break
        if spill:
            return (
                "注意：当前视频方案在本机可能写入磁盘并变慢；生成前先关掉占内存、显存的程序，速度以实际运行情况为准。"
            )
        return ""

    def _render(self) -> None:
        self.clear()
        hero = Card(object_name="hero", margins=(20, 14, 20, 14), spacing=6)
        hero.box.addWidget(label(f"欢迎使用{APP_NAME}", "heroTitle", wrap=True))
        hero.box.addWidget(
            label(
                "不用懂电脑，也不用调参数。点下面的大卡片，选一件你想做的事，剩下的交给我们。",
                "muted",
                wrap=True,
            )
        )
        self.body.addWidget(hero)

        risk = self._home_risk_text()
        if risk:
            risk_card = Card(margins=(16, 12, 16, 12), spacing=6)
            risk_card.box.addWidget(label(risk, "warn", wrap=True))
            self.body.addWidget(risk_card)

        image_ready = self._available.get("image", False)
        image_installed = self._has_installed.get("image", False)

        def _image_action() -> None:
            if image_ready or image_installed:
                self.ctx.navigate("workbench", {"task": "image"})
            else:
                self.ctx.navigate("model_plaza", {"purpose": "image"})

        def _drama_action() -> None:
            if image_ready:
                self.ctx.navigate("drama")
            elif image_installed:
                self.ctx.navigate("workbench", {"task": "image"})
            else:
                self.ctx.navigate("model_plaza", {"purpose": "image"})

        if image_ready:
            image_status, image_action_text = "画图模型已准备好", "开始画图"
        elif image_installed:
            image_status, image_action_text = "已找到本机画图模型，准备一下就能用", "去准备"
        else:
            image_status, image_action_text = "还需要下载一个画图模型", "去下载模型"

        if image_ready:
            drama_status, drama_action_text = "可以开始制作", "开始制作"
        elif image_installed:
            drama_status, drama_action_text = "已找到画图模型，准备一下就能做", "去准备"
        else:
            drama_status, drama_action_text = "还需要先准备画图模型", "去准备"

        cards = [
            self._task_card(
                title="交给 AI",
                badge_text="Agent 模式",
                tone="blue",
                desc="说一句你想完成什么，AI 自动规划、查缺并先征得你的同意，再一步步完成并交付结果。",
                status="可以一句话安排任务，随时暂停、继续或回滚",
                ready=True,
                action_text="开始安排",
                action=lambda: self.ctx.navigate("agent"),
            ),
            self._task_card(
                title="画一张图",
                badge_text="画图",
                tone="green",
                desc="用一句话描述你想要的画面，AI 帮你画出来。",
                status=image_status,
                ready=image_ready,
                action_text=image_action_text,
                action=_image_action,
            ),
            self._task_card(
                title="做 AI 漫剧",
                badge_text="AI 漫剧",
                tone="amber",
                desc="写一句想法、选个题材，其余步骤自动完成，一步一步带你做出漫剧。",
                status=drama_status,
                ready=image_ready,
                action_text=drama_action_text,
                action=_drama_action,
            ),
        ]
        # 三张主操作卡片优先在首屏一排放下；作品入口单独做通栏紧凑横条。
        grid = ResponsiveGrid(cards, max_cols=3, min_col_width=280, spacing=14, col_options=(3, 2, 1))
        self.body.addWidget(grid)
        self.body.addWidget(self._works_entry_card())
        self.body.addWidget(SimpleCommunityCard(self.container, self.ctx))

        tip = Card(flat=True, margins=(16, 12, 16, 12), spacing=4)
        tip_row = QHBoxLayout()
        tip_row.setSpacing(8)
        tip_row.addWidget(
            label(
                "小提示：第一次使用建议先到「模型下载」里下载推荐模型；电脑里已有的模型也可以直接选用。",
                "muted",
                wrap=True,
            ),
            1,
        )
        guide_btn = make_button("打开新手引导", "ghost", size="sm")
        guide_btn.clicked.connect(lambda: self.ctx.navigate("onboarding"))
        tip_row.addWidget(guide_btn)
        tip.box.addLayout(tip_row)
        self.body.addWidget(tip)
        self.body.addWidget(label(PRIVACY_NOTICE, "small", wrap=True))
        self.add_stretch()

    def _task_card(
        self,
        *,
        title: str,
        badge_text: str,
        tone: str,
        desc: str,
        status: str,
        ready: bool,
        action_text: str,
        action,
    ) -> Card:
        card = Card(margins=(16, 14, 16, 14), spacing=10)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(badge(badge_text, tone))
        top.addStretch(1)
        card.box.addLayout(top)
        title_label = label(title, "h2", wrap=True)
        title_label.setStyleSheet("font-size: 19px; font-weight: 700;")
        card.box.addWidget(title_label)
        desc_label = label(desc, "muted", wrap=True)
        desc_label.setMinimumHeight(36)
        card.box.addWidget(desc_label)
        card.box.addWidget(label(status, "ok" if ready else "warn", wrap=True))
        card.box.addStretch(1)
        btn = make_button(action_text, "primary" if ready else "secondary")
        btn.setMinimumHeight(36)
        btn.clicked.connect(lambda _=False: action())
        card.box.addWidget(btn)
        return card

    def _works_entry_card(self) -> Card:
        """通栏紧凑横向作品入口：标题 / 说明在左，按钮在右，不再单卡留大片空白。"""

        card = Card(margins=(16, 12, 16, 12), spacing=10)
        row = QHBoxLayout()
        row.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(2)
        title_label = label("我的作品", "h2", wrap=True)
        title_label.setStyleSheet("font-size: 17px; font-weight: 700;")
        col.addWidget(title_label)
        col.addWidget(label("看看你生成过的图片和漫剧，也可以清理删掉不要的。", "muted", wrap=True))
        row.addLayout(col, 1)
        btn = make_button("查看我的作品", "secondary")
        btn.setMinimumHeight(36)
        btn.clicked.connect(lambda _=False: self.ctx.navigate("works"))
        row.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        card.box.addLayout(row)
        return card


class SimpleDownloadsPage(ScrollPage):
    """Purpose-grouped big cards: 下载并使用 / 打开使用, no technical filters."""

    runtime_progress = Signal(int, int, str)

    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._token = 0
        self._loaded = False
        self._deployments: list[dict[str, Any]] = []
        self._installed: list[dict[str, Any]] = []
        self._discovered_gguf: list[dict[str, Any]] = []
        self._managed_ggufs: list[dict[str, Any]] = []
        self._cards: dict[str, dict[str, Any]] = {}
        self._starting: set[str] = set()
        self._hosting: set[str] = set()
        self._host_errors: dict[str, str] = {}
        self._host_dep_keys: dict[str, str] = {}
        self._host_progress: dict[str, dict[str, Any]] = {}
        self._host_refs: dict[str, dict[str, Any]] = {}
        self._hosted_disc_uids: set[str] = set()
        self._hosted_gguf_paths: set[str] = set()
        self._payload: dict[str, Any] = {}
        self._notified: set[str] = set()
        self._poll_busy = False
        self._poll = QTimer(self)
        self._poll.setInterval(1600)
        self._poll.timeout.connect(self._poll_deployments)
        self._focus_purpose = ""
        # Same-page simple GGUF flow: selected file, runtime guide, lifecycle
        # actions and local test result all stay on this page.
        self._selected_gguf: dict[str, Any] | None = None
        self._selected_refs: dict[str, Any] = {}
        self._runtime_info: dict[str, Any] = {}
        self._runtime_check: dict[str, Any] | None = None
        self._runtime_task: dict[str, Any] | None = None
        self._runtime_refs: dict[str, Any] = {}
        self._runtime_seq = 0
        self._managed_refs: dict[str, dict[str, Any]] = {}
        self._managed_busy: dict[str, str] = {}
        self._managed_errors: dict[str, str] = {}
        self._test_states: dict[str, dict[str, Any]] = {}
        self._test_prompts: dict[str, str] = {}
        self.runtime_progress.connect(self._on_runtime_progress)

    def on_show(self, params: dict[str, Any] | None = None) -> None:
        params = params or {}
        purpose = str(params.get("purpose") or "")
        if purpose:
            self._focus_purpose = purpose
        self._poll.start()
        self.load(quiet=self._loaded)

    def on_hide(self) -> None:
        self._poll.stop()

    def on_settings_changed(self) -> None:
        if self._loaded:
            self.load(quiet=True)

    def refresh(self, force: bool = False) -> None:
        self.load(quiet=False)

    def load(self, quiet: bool = False) -> None:
        self._token += 1
        token = self._token
        if not quiet:
            self.loading("正在准备适合你的模型…")

        installed: list[dict[str, Any]] = []
        if self.container is not None:
            try:
                # SQLite access stays on the GUI thread; only the network/hardware work is off-thread.
                installed = self.container.store.list_models()
            except Exception:  # noqa: BLE001
                installed = []

        def _work() -> dict[str, Any]:
            payload: dict[str, Any] = {}
            deps: list[dict[str, Any]] = []
            runtime_info: dict[str, Any] = {}
            if self.container is not None:
                payload = self.container.catalog_payload(
                    category=None,
                    query=None,
                    runtime=None,
                    source_type=None,
                    refresh_hw=True,
                )
                try:
                    deps = self.container.engine.list_deployments(limit=50)
                except Exception:  # noqa: BLE001
                    deps = []
                try:
                    runtime_info = llama_runtime.resolve_runtime_status(self.container)
                except Exception:  # noqa: BLE001
                    runtime_info = {}
            return {"payload": payload, "deployments": deps, "runtime": runtime_info}

        def _ok(data: dict[str, Any]) -> None:
            if token != self._token:
                return
            self._loaded = True
            self._deployments = [d for d in (data.get("deployments") or []) if isinstance(d, dict)]
            self._installed = [m for m in installed if isinstance(m, dict)]
            self._index_hosted()
            self._discovered_gguf = [m for m in self._installed if gguf_candidate_path(m) is not None]
            if data.get("runtime"):
                self._runtime_info = dict(data.get("runtime") or {})
            self._payload = data.get("payload") or {}
            self._render(self._payload)

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.error(f"暂时没能加载模型列表。{friendly_error(message)}", retry=lambda: self.load(quiet=False))

        run_task(_work, on_ok=_ok, on_err=_err)

    def _render(self, payload: dict[str, Any]) -> None:
        self._cards = {}
        self._selected_refs = {}
        self._runtime_refs = {}
        self._host_refs = {}
        self._managed_refs = {}
        self.clear()
        self._managed_ggufs = [m for m in self._installed if self._is_managed_gguf_record(m)]
        managed_gguf_uids = {str(m.get("uid") or "") for m in self._managed_ggufs}
        models = [m for m in (payload.get("models") or []) if isinstance(m, dict)]
        # Keep installed local models visible even if they are no longer in the catalog.
        known_ids = {str(m.get("id") or "") for m in models}
        for installed in self._installed:
            raw_uid = str(installed.get("uid") or "")
            if not raw_uid.startswith("managed:"):
                continue
            if raw_uid in managed_gguf_uids:
                # Existing hosted GGUF records have their own same-page lifecycle
                # card below (start/stop/test/remove), avoiding a duplicate catalog card.
                continue
            mid = str(installed.get("model_id") or raw_uid.split(":", 1)[1])
            if not mid or mid in known_ids:
                continue
            raw_meta = installed.get("metadata")
            meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
            wtype = str(meta.get("workbench_type") or "")
            category = str(installed.get("category") or ("image" if wtype == "image" else "text"))
            models.append(
                {
                    "id": mid,
                    "name": installed.get("name") or mid,
                    "category": category,
                    "size_gb": 0,
                    "description": "已经下载到本机，可以直接使用。",
                    "supported": True,
                    "fit": {"usable": True, "fit": "installed", "fit_label": "本机已安装"},
                }
            )
            known_ids.add(mid)
        grouped: dict[str, list[dict[str, Any]]] = {}
        for model in models:
            category = str(model.get("category") or "text")
            grouped.setdefault(category, []).append(model)

        intro = Card(flat=True, margins=(16, 12, 16, 12), spacing=4)
        intro.box.addWidget(label("按用途挑一个模型，点「下载并使用」就行。", "h3", wrap=True))
        intro.box.addWidget(label("我们会自动选择适合你电脑的版本，下载完成后可以直接开始使用。", "muted", wrap=True))
        pick_row = QHBoxLayout()
        pick_row.setSpacing(8)
        pick_btn = make_button("选择电脑里的 GGUF 文件", "secondary", size="sm")
        pick_btn.clicked.connect(self._pick_gguf_file)
        pick_row.addWidget(pick_btn)
        pick_row.addStretch(1)
        intro.box.addLayout(pick_row)
        self.body.addWidget(intro)
        if self._selected_gguf:
            self.body.addWidget(self._selected_gguf_card())
        if self._should_show_runtime_guide():
            self.body.addWidget(self._runtime_card())
        advice = payload.get("personalized") or {}
        if isinstance(advice, dict) and advice:
            self.body.addWidget(PersonalizedAdviceCard(advice, simple=True))

        if self._installed:
            kind_counts: dict[str, int] = {}
            for installed_model in self._installed:
                if isinstance(installed_model, dict):
                    kind = simple_model_kind(installed_model)
                    kind_counts[kind] = kind_counts.get(kind, 0) + 1
            parts = [
                f"{SIMPLE_MODEL_TYPES.get(k, '其他')} {kind_counts[k]} 个"
                for k in ("chat", "image")
                if kind_counts.get(k)
            ]
            other_count = len(self._installed) - sum(kind_counts.get(k, 0) for k in ("chat", "image"))
            if other_count > 0:
                parts.append(f"其他 {other_count} 个")
            installed_card = Card(flat=True, margins=(16, 12, 16, 12), spacing=6)
            installed_card.box.addWidget(label(f"已安装在本机的模型（{len(self._installed)} 个）", "h3", wrap=True))
            summary = "、".join(parts) if parts else "暂无分类"
            installed_card.box.addWidget(label(f"{summary}。这些模型可以直接选用。", "muted", wrap=True))
            installed_btn = make_button("去使用已安装模型", "secondary")
            installed_btn.clicked.connect(lambda: self.ctx.navigate("workbench"))
            installed_card.box.addWidget(installed_btn)
            self.body.addWidget(installed_card)

        self._render_managed_gguf()
        self._render_discovered_gguf()

        if not models:
            empty = Card()
            empty.box.addWidget(label("暂时没有可下载的推荐模型。", "h2", wrap=True))
            empty.box.addWidget(label("请检查网络后点下方重试。", "muted", wrap=True))
            retry = make_button("重新加载", "primary")
            retry.clicked.connect(lambda: self.load(quiet=False))
            empty.box.addWidget(retry)
            self.body.addWidget(empty)
            self.add_stretch()
            return

        shown = False
        groups = list(PURPOSE_GROUPS)
        known = {g[0] for g in groups}
        for cat in grouped:
            if cat not in known:
                groups.append((cat, "其他", "其他用途的模型。"))
        ordered_cats = [p[0] for p in PURPOSE_GROUPS]
        if self._focus_purpose in PURPOSE_GROUPS:
            ordered_cats = [self._focus_purpose] + [c for c in ordered_cats if c != self._focus_purpose]
        groups_by_id = {g[0]: g for g in groups}
        for cat in ordered_cats + [c for c in grouped if c not in ordered_cats]:
            items = grouped.get(cat) or []
            if not items:
                continue
            _cid, title, desc = groups_by_id.get(cat, (cat, "其他", ""))
            items = sorted(
                items,
                key=lambda m: (
                    0 if self._is_installed(str(m.get("id") or "")) else 1,
                    0 if m.get("supported", True) else 1,
                    0 if (m.get("fit") or {}).get("usable") is not False else 1,
                ),
            )[:3]
            section = QWidget()
            sl = QVBoxLayout(section)
            sl.setContentsMargins(0, 6, 0, 0)
            sl.setSpacing(8)
            head = QHBoxLayout()
            head.setSpacing(8)
            head.addWidget(badge(title, "blue" if cat == "text" else "green" if cat == "image" else "amber"))
            head.addWidget(label(desc, "muted", wrap=True), 1)
            sl.addLayout(head)
            cards = [self._model_card(item, title) for item in items]
            sl.addWidget(ResponsiveGrid(cards, max_cols=2, min_col_width=360, spacing=12, col_options=(2, 1)))
            self.body.addWidget(section)
            shown = True

        if not shown:
            self.empty("暂时没有可下载的推荐模型", "请稍后重试。")
        self.add_stretch()
        self._refresh_cards()

    def _model_card(self, model: dict[str, Any], purpose: str) -> Card:
        model_id = str(model.get("id") or "")
        card = Card(margins=(16, 16, 16, 16), spacing=8)
        top = QHBoxLayout()
        top.setSpacing(8)
        name = label(str(model.get("name") or model_id), "h2", wrap=True)
        top.addWidget(name, 1)
        fit_label, fit_tone = fit_meta(model.get("fit"))
        if fit_tone == "red":
            fit_label = "可能不太流畅"
        top.addWidget(badge(fit_label, fit_tone))
        card.box.addLayout(top)

        size_text = fmt_gb(model.get("size_gb"), 1)
        meta = f"用途：{purpose} · 大小：{size_text}"
        card.box.addWidget(label(meta, "muted", wrap=True))

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        action_btn = make_button("下载并使用", "primary")
        action_btn.setMinimumHeight(36)
        action_row.addWidget(action_btn, 1)
        side_row = QHBoxLayout()
        side_row.setSpacing(8)
        action_row.addLayout(side_row)
        card.box.addLayout(action_row)

        status_label = label("", "small", wrap=True)
        card.box.addWidget(status_label)

        progress_row = QWidget()
        pr = QHBoxLayout(progress_row)
        pr.setContentsMargins(0, 0, 0, 0)
        pr.setSpacing(8)
        bar = ProgressBar(0, "blue")
        progress_label = label("准备中…", "small")
        pr.addWidget(bar, 1)
        pr.addWidget(progress_label)
        progress_row.setVisible(False)
        card.box.addWidget(progress_row)

        refs: dict[str, Any] = {
            "button": action_btn,
            "side_row": side_row,
            "status_label": status_label,
            "progress_row": progress_row,
            "progress_bar": bar,
            "progress_label": progress_label,
            "model": model,
        }
        self._cards[model_id] = refs
        return card

    def _is_installed(self, model_id: str) -> bool:
        if self.container is None:
            return False
        try:
            return self.container.store.get_model(f"managed:{model_id}") is not None
        except Exception:  # noqa: BLE001
            return False

    # --------------------------------------- same-page GGUF runtime guide (simple)
    @staticmethod
    def _is_managed_gguf_record(record: dict[str, Any]) -> bool:
        if record.get("source") != "managed":
            return False
        meta = record.get("metadata")
        meta = meta if isinstance(meta, dict) else {}
        runtime = str(record.get("runtime") or "").lower()
        return bool(
            meta.get("gguf_path")
            or meta.get("existing_gguf")
            or meta.get("existing_model_uid")
            or runtime in {"llamacpp", "llama.cpp"}
        )

    def _runtime_info_now(self) -> dict[str, Any]:
        if not self._runtime_info and self.container is not None:
            try:
                self._runtime_info = llama_runtime.resolve_runtime_status(self.container)
            except Exception:  # noqa: BLE001
                self._runtime_info = {}
        return self._runtime_info

    def _should_show_runtime_guide(self) -> bool:
        if getattr(self.container, "paths", None) is None:
            return False
        if self._selected_gguf or self._managed_ggufs or self._discovered_gguf:
            return True
        return bool(self._runtime_check or self._runtime_task)

    def _confirm(self, title: str, text: str, ok_text: str, *, danger: bool = False) -> bool:
        fn = getattr(self.ctx, "confirm", None)
        if not callable(fn):
            return False
        try:
            return bool(fn(title, text, ok_text, danger=danger))
        except TypeError:
            return bool(fn(title, text, ok_text))

    @staticmethod
    def _host_busy_key(record: dict[str, Any], path: str | None) -> str:
        return str(record.get("uid") or "") or f"path:{path}"

    def _selected_gguf_card(self) -> Card:
        selected = self._selected_gguf or {}
        path = str(selected.get("path") or "")
        name = str(selected.get("name") or Path(path).name or "本地 GGUF 文件")
        busy_key = self._host_busy_key({}, path)
        card = Card(margins=(16, 14, 16, 14), spacing=8)
        card.setObjectName("selectedGgufCard")
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label(name, "h2", wrap=True), 1)
        hosting = busy_key in self._hosting
        top.addWidget(badge("正在托管" if hosting else "已选择", "amber" if hosting else "blue"))
        card.box.addLayout(top)
        card.box.addWidget(label(f"文件：{path}", "small", wrap=True, selectable=True))
        info = self._runtime_info_now()
        if not hosting and not info.get("available"):
            card.box.addWidget(
                label(
                    "下一步：先在下方「运行引擎（llama.cpp）」选择已有文件夹，或按需准备官方 CPU 便携运行时，"
                    "然后再点「交给平台托管」。",
                    "muted",
                    wrap=True,
                )
            )
        err = self._host_errors.get(busy_key)
        if err:
            card.box.addWidget(label(f"错误：{hosting_error(err)}", "error", wrap=True))
            card.box.addWidget(label(f"详细原因：{err}", "small", wrap=True, selectable=True))
        row = QHBoxLayout()
        row.setSpacing(8)
        if hosting:
            prog = self._host_progress.get(busy_key) or {}
            msg = str(prog.get("message") or "正在托管并启动模型，请稍候…")
            status_lbl = label(msg, "small", wrap=True)
            card.box.addWidget(status_lbl)
            bar = ProgressBar(0, "blue")
            bar.setRange(0, 0)
            card.box.addWidget(bar)
            self._selected_refs.update({"status_label": status_lbl, "progress_bar": bar})
            btn = make_button("正在托管…", "primary")
            btn.setEnabled(False)
            row.addWidget(btn, 1)
            pick_again = make_button("重新选择", "secondary")
            pick_again.setEnabled(False)
            row.addWidget(pick_again)
        else:
            btn = make_button("交给平台托管", "primary")
            btn.setMinimumHeight(36)
            btn.clicked.connect(lambda _=False, r={}, p=path: self._host_existing(r, p))
            row.addWidget(btn, 1)
            pick_again = make_button("重新选择", "secondary")
            pick_again.clicked.connect(self._pick_gguf_file)
            row.addWidget(pick_again)
        card.box.addLayout(row)
        return card

    def _runtime_card(self) -> Card:
        info = self._runtime_info_now()
        spec = llama_runtime.OFFICIAL_LLAMA_CPU_X64
        available = bool(info.get("available"))
        card = Card(margins=(16, 14, 16, 14), spacing=8)
        card.setObjectName("llamaRuntimeCard")
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(badge("运行引擎（llama.cpp）", "blue"))
        head.addWidget(badge("已就绪" if available else "未就绪", "green" if available else "amber"))
        head.addStretch(1)
        card.box.addLayout(head)
        if available:
            server = str(info.get("server") or "")
            card.box.addWidget(label(f"已找到可用的 llama.cpp：{server}", "small", wrap=True, selectable=True))
            card.box.addWidget(
                label(
                    "平台会在托管本机 GGUF 时直接复用这个引擎，不需要填写环境变量，也不会修改系统 PATH。",
                    "muted",
                    wrap=True,
                )
            )
        else:
            card.box.addWidget(
                label(
                    "还缺少 llama.cpp 运行引擎（llama-server.exe）。请直接选择电脑里已有的 llama.cpp 文件夹，"
                    "或按需准备官方 CPU 便携运行时；不需要填写环境变量。",
                    "muted",
                    wrap=True,
                )
            )
        if self._runtime_check:
            check = self._runtime_check
            check_ok = bool(check.get("ok"))
            prefix = "检查通过" if check_ok else "检查未通过"
            msg = str(check.get("message") or "")
            text = msg if msg.startswith("检查通过") or msg.startswith("检查未通过") else f"{prefix}：{msg}"
            if check_ok and check.get("persisted"):
                text += " 已保存为当前引擎，下次打开会自动找回。"
            card.box.addWidget(label(text, "small" if check_ok else "error", wrap=True, selectable=True))

        folder_row = QHBoxLayout()
        folder_row.setSpacing(8)
        current_dir = ""
        if self._runtime_check and self._runtime_check.get("dir"):
            current_dir = str(self._runtime_check.get("dir") or "")
        else:
            current_dir = str(info.get("configured_dir") or info.get("dir") or "")
        edit = QLineEdit()
        edit.setObjectName("llamaRuntimeDirEdit")
        edit.setPlaceholderText("选择或粘贴包含 llama-server.exe 的文件夹路径")
        edit.setText(current_dir)
        edit.setClearButtonEnabled(True)
        card.box.addWidget(edit)
        check_btn = make_button("检查并使用", "secondary", size="sm")
        check_btn.setObjectName("llamaRuntimeCheckButton")
        choose_btn = make_button("选择文件夹…", "secondary", size="sm")
        choose_btn.setObjectName("llamaRuntimeChooseButton")
        busy = bool(self._runtime_task and self._runtime_task.get("status") in {"running", "cancelling"})
        check_btn.setEnabled(not busy)
        choose_btn.setEnabled(not busy)
        check_btn.clicked.connect(lambda _=False: self._check_runtime_from_edit())
        choose_btn.clicked.connect(self._choose_runtime_folder)
        folder_row.addWidget(check_btn)
        folder_row.addWidget(choose_btn)
        folder_row.addStretch(1)
        card.box.addLayout(folder_row)
        self._runtime_refs.update({"dir_edit": edit, "folder_row": folder_row})

        official_dir = str(info.get("official_dir") or "")
        if not official_dir and getattr(self.container, "paths", None) is not None:
            with contextlib.suppress(Exception):
                official_dir = str(llama_runtime.installed_runtime_dir(self.container, spec))
        card.box.addWidget(label("— 或者准备官方 CPU 便携运行时 —", "small", wrap=True))
        card.box.addWidget(
            label(
                f"官方固定版本：{spec.repo} {spec.tag} · Windows x64 CPU 便携包\n"
                f"文件：{spec.asset}\n"
                f"大小：{spec.display_size}（{spec.size_bytes:,} 字节）\n"
                f"来源：{spec.release_url}\n"
                f"SHA-256：{spec.sha256}\n"
                f"安装目录：{official_dir}",
                "small",
                wrap=True,
                selectable=True,
            )
        )
        if info.get("official_installed"):
            card.box.addWidget(label("官方 CPU 便携运行时已准备好并校验一致。", "small", wrap=True))
        self._runtime_refs["official_dir"] = official_dir
        runtime_supported = llama_runtime.supported_windows_cpu_x64()
        actions = QHBoxLayout()
        actions.setSpacing(8)
        if runtime_supported:
            prep_btn = make_button("准备官方 CPU 便携运行时", "secondary", size="sm")
            prep_btn.setObjectName("runtimePrepareButton")
            prep_btn.clicked.connect(self._prepare_official_runtime)
            prep_btn.setEnabled(not busy)
            actions.addWidget(prep_btn)
        else:
            card.box.addWidget(
                label(
                    "当前系统不是 Windows x64，自动准备官方 CPU 运行时不可用；请选择已有 llama.cpp 文件夹，"
                    "或导入与本页 SHA-256 和大小一致的官方离线包。",
                    "muted",
                    wrap=True,
                )
            )
        import_btn = make_button("验证并导入离线包", "secondary", size="sm")
        import_btn.setObjectName("runtimeImportButton")
        import_btn.setEnabled(not busy)
        import_btn.clicked.connect(self._import_offline_runtime)
        actions.addWidget(import_btn)
        if info.get("official_installed") and str(info.get("dir") or "") != official_dir:
            use_btn = make_button("改用已准备的官方运行时", "secondary", size="sm")
            use_btn.clicked.connect(lambda _=False, d=official_dir: self._apply_runtime_folder(d))
            use_btn.setEnabled(not busy)
            actions.addWidget(use_btn)
        actions.addStretch(1)
        card.box.addLayout(actions)
        if self._runtime_task:
            self._render_runtime_task(card)
        return card

    def _render_runtime_task(self, card: Card) -> None:
        task = self._runtime_task or {}
        status = str(task.get("status") or "")
        message = str(task.get("message") or "")
        row = QHBoxLayout()
        row.setSpacing(8)
        lbl = label(message, "small" if status not in {"error"} else "error", wrap=True)
        row.addWidget(lbl, 1)
        card.box.addLayout(row)
        bar = None
        if status in {"running", "cancelling"}:
            bar = ProgressBar(int(task.get("progress") or 0), "blue")
            card.box.addWidget(bar)
            cancel_btn = make_button("取消", "ghost", size="sm")
            cancel_btn.setObjectName("runtimeCancelButton")
            cancel_btn.setEnabled(status == "running")
            cancel_btn.clicked.connect(self._cancel_runtime_task)
            card.box.addWidget(cancel_btn)
            self._runtime_refs.update({"task_label": lbl, "task_bar": bar, "cancel_button": cancel_btn})
        elif status in {"error", "cancelled"}:
            retry_btn = make_button("重试", "secondary", size="sm")
            retry_btn.setObjectName("runtimeRetryButton")
            retry_btn.clicked.connect(self._retry_runtime_task)
            card.box.addWidget(retry_btn)
            self._runtime_refs.update({"task_label": lbl, "retry_button": retry_btn})
        else:
            self._runtime_refs.update({"task_label": lbl})

    def _emit_runtime_progress(self, seq: int, pct: int, message: str) -> None:
        with contextlib.suppress(RuntimeError):
            self.runtime_progress.emit(int(seq), int(pct), str(message))

    def _on_runtime_progress(self, seq: int, pct: int, message: str) -> None:
        task = self._runtime_task
        if not task or int(task.get("seq") or -1) != int(seq):
            return
        task["progress"] = max(0, min(100, int(pct)))
        task["message"] = str(message or task.get("message") or "")
        refs = self._runtime_refs
        with contextlib.suppress(RuntimeError, TypeError):
            bar = refs.get("task_bar")
            if bar is not None:
                bar.setRange(0, 100)
                bar.set_value(task["progress"])
            lbl = refs.get("task_label")
            if lbl is not None:
                lbl.setText(task["message"])

    def _start_runtime_task(self, kind: str, worker_factory: Any, *, zip_path: str = "") -> None:
        if self.container is None:
            self.ctx.toast("当前数据目录不可用，无法准备运行时。", "error", 3200)
            return
        self._runtime_seq += 1
        seq = self._runtime_seq
        cancel_event = threading.Event()
        task: dict[str, Any] = {
            "seq": seq,
            "kind": kind,
            "status": "running",
            "progress": 0,
            "message": "正在准备…",
            "error": "",
            "cancel_event": cancel_event,
            "zip_path": zip_path,
        }
        self._runtime_task = task
        self._render(self._payload)

        def progress(pct: int, message: str) -> None:
            self._emit_runtime_progress(seq, pct, message)

        def work() -> Any:
            return worker_factory(progress, cancel_event)

        def ok(result: Any) -> None:
            self._runtime_finished(seq, result)

        def err(message: str) -> None:
            self._runtime_failed(seq, message)

        run_task(work, on_ok=ok, on_err=err)

    def _runtime_finished(self, seq: int, result: Any) -> None:
        task = self._runtime_task
        if not task or int(task.get("seq") or -1) != int(seq):
            return
        data = result if isinstance(result, dict) else {}
        directory = str(data.get("dir") or "")
        try:
            persisted = llama_runtime.persist_runtime_dir(self.container, directory)
        except Exception as exc:  # noqa: BLE001
            self._runtime_failed(seq, str(exc) or exc.__class__.__name__)
            return
        server = str(data.get("server") or "")
        message = str(data.get("message") or "官方 CPU 便携运行时已准备好")
        task.update(
            {
                "status": "success",
                "progress": 100,
                "message": f"{message} 已保存为当前引擎：{persisted}",
                "result": data,
            }
        )
        self._runtime_check = {
            "ok": True,
            "dir": persisted,
            "server": server,
            "persisted": True,
            "message": f"检查通过：{message} 已保存为当前引擎，下次打开会自动找回。",
        }
        try:
            self._runtime_info = llama_runtime.resolve_runtime_status(self.container)
        except Exception:  # noqa: BLE001
            self._runtime_info = {}
        self.ctx.toast("官方 CPU 便携运行时已准备好，并设为当前引擎。", "success", 3200)
        self._render(self._payload)

    def _runtime_failed(self, seq: int, message: str) -> None:
        task = self._runtime_task
        if not task or int(task.get("seq") or -1) != int(seq):
            return
        cancel_event = task.get("cancel_event")
        cancelled = bool(cancel_event is not None and cancel_event.is_set()) or "取消" in str(message)
        if cancelled:
            task.update(
                {
                    "status": "cancelled",
                    "message": "已取消。已下载的部分会保留，可点「重试」继续；不会执行任何未校验文件。",
                    "error": str(message),
                }
            )
            self.ctx.toast("已取消准备运行时，未执行任何未校验文件。", "info", 2600)
        else:
            task.update(
                {
                    "status": "error",
                    "message": f"准备失败：{message}",
                    "error": str(message),
                }
            )
            self.ctx.toast(f"准备运行时失败：{message}", "error", 4200)
        self._render(self._payload)

    def _cancel_runtime_task(self) -> None:
        task = self._runtime_task
        if not task or task.get("status") != "running":
            return
        event = task.get("cancel_event")
        if event is not None:
            event.set()
        task["status"] = "cancelling"
        task["message"] = "正在取消…"
        self._render(self._payload)

    def _retry_runtime_task(self) -> None:
        task = self._runtime_task
        if not task:
            return
        if task.get("kind") == "download":
            self._prepare_official_runtime()
        elif task.get("kind") == "import":
            zip_path = str(task.get("zip_path") or "")
            if zip_path:
                self._confirm_import_runtime(zip_path)
            else:
                self._import_offline_runtime()

    def _choose_runtime_folder(self) -> None:
        refs = self._runtime_refs.get("dir_edit")
        start = refs.text().strip() if refs is not None else ""
        picked = QFileDialog.getExistingDirectory(self, "选择 llama.cpp 文件夹", start)
        if not picked:
            return
        self._apply_runtime_folder(picked)

    def _check_runtime_from_edit(self) -> None:
        refs = self._runtime_refs.get("dir_edit")
        text = refs.text() if refs is not None else ""
        self._apply_runtime_folder(text)

    def _apply_runtime_folder(self, directory: str | None) -> None:
        validation = llama_runtime.validate_runtime_dir(directory)
        if not validation.get("ok"):
            self._runtime_check = validation
            self._render(self._payload)
            self.ctx.toast(f"检查未通过：{validation.get('message')}", "error", 3600)
            return
        if self.container is None:
            self._runtime_check = validation
            self._render(self._payload)
            self.ctx.toast("当前程序实例不可用，无法保存 llama.cpp 文件夹。", "error", 3200)
            return
        try:
            persisted = llama_runtime.persist_runtime_dir(self.container, str(validation.get("dir") or ""))
        except Exception as exc:  # noqa: BLE001
            failed = dict(validation)
            failed.update({"ok": False, "message": f"文件夹检查通过，但保存失败：{exc}"})
            self._runtime_check = failed
            self._render(self._payload)
            self.ctx.toast(f"保存 llama.cpp 文件夹失败：{exc}", "error", 3600)
            return
        self._runtime_check = {
            **validation,
            "dir": persisted,
            "persisted": True,
            "message": f"检查通过：找到 llama-server.exe（{validation.get('server')}）。",
        }
        try:
            self._runtime_info = llama_runtime.resolve_runtime_status(self.container)
        except Exception:  # noqa: BLE001
            self._runtime_info = {}
        self._render(self._payload)
        self.ctx.toast("llama.cpp 文件夹检查通过并已保存为当前引擎。", "success", 2800)

    def _prepare_official_runtime(self) -> None:
        if self.container is None:
            return
        spec = llama_runtime.OFFICIAL_LLAMA_CPU_X64
        if not llama_runtime.supported_windows_cpu_x64():
            self.ctx.toast(
                "当前系统不是 Windows x64，不能自动准备官方 CPU 运行时，请选择已有文件夹或导入离线包。",
                "error",
                3600,
            )
            return
        info = self._runtime_info_now()
        target = str(info.get("official_dir") or "")
        if not target:
            with contextlib.suppress(Exception):
                target = str(llama_runtime.installed_runtime_dir(self.container, spec))
        text = (
            f"将从官方发布页下载并准备 Windows x64 CPU 便携运行时：\n"
            f"来源：{spec.release_url}\n"
            f"文件：{spec.asset}\n"
            f"大小：{spec.display_size}（{spec.size_bytes:,} 字节）\n"
            f"SHA-256：{spec.sha256}\n"
            f"安装目录：{target}\n\n"
            "只会下载并校验这个固定版本，不会修改系统 PATH、用户已有安装或其他目录，也不会执行未校验文件。"
            "是否同意现在下载并准备？"
        )
        if not self._confirm("准备官方 CPU 便携运行时", text, "同意并开始", danger=False):
            self.ctx.toast("已取消，不会下载或执行任何文件。", "info", 2600)
            return

        def factory(progress: Any, cancel_event: threading.Event) -> Any:
            return llama_runtime.download_official_runtime(
                self.container,
                on_progress=progress,
                cancel_event=cancel_event,
            )

        self._start_runtime_task("download", factory)

    def _import_offline_runtime(self) -> None:
        if self.container is None:
            return
        picked, _ = QFileDialog.getOpenFileName(self, "选择校验一致的离线运行时包", "", "ZIP 压缩包 (*.zip)")
        if not picked:
            return
        self._confirm_import_runtime(picked)

    def _confirm_import_runtime(self, zip_path: str) -> None:
        if self.container is None:
            return
        spec = llama_runtime.OFFICIAL_LLAMA_CPU_X64
        info = self._runtime_info_now()
        target = str(info.get("official_dir") or "")
        text = (
            f"将验证并导入离线运行时包：\n"
            f"文件：{zip_path}\n"
            f"只接受与官方 {spec.tag} 完全一致的大小（{spec.size_bytes:,} 字节）和摘要：\n"
            f"SHA-256：{spec.sha256}\n"
            f"解压目录：{target}\n\n"
            "原离线包只读，不会被修改或执行；校验不一致会直接拒绝导入，不覆盖未知目录、不修改系统 PATH。"
            "是否同意现在校验并导入？"
        )
        if not self._confirm("验证并导入离线运行时包", text, "同意并导入", danger=False):
            self.ctx.toast("已取消导入，不会解压或执行任何文件。", "info", 2600)
            return

        def factory(progress: Any, cancel_event: threading.Event) -> Any:
            return llama_runtime.import_offline_runtime_zip(
                self.container,
                zip_path,
                on_progress=progress,
                cancel_event=cancel_event,
            )

        self._start_runtime_task("import", factory, zip_path=zip_path)

    # ----------------------------------------- managed GGUF lifecycle/test (simple)
    def _render_managed_gguf(self) -> None:
        if not self._managed_ggufs:
            return
        section = QWidget()
        sl = QVBoxLayout(section)
        sl.setContentsMargins(0, 6, 0, 0)
        sl.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(badge(f"本机托管模型（{len(self._managed_ggufs)} 个）", "blue"))
        head.addWidget(
            label(
                "这些模型已经由平台在后台启动或停止；原 GGUF 文件保留在原来的位置，可在这里测试、停止或移除登记。",
                "muted",
                wrap=True,
            ),
            1,
        )
        sl.addLayout(head)
        cards = [self._managed_gguf_card(rec) for rec in self._managed_ggufs]
        sl.addWidget(ResponsiveGrid(cards, max_cols=2, min_col_width=360, spacing=12, col_options=(2, 1)))
        self.body.addWidget(section)

    def _managed_gguf_card(self, record: dict[str, Any]) -> Card:
        uid = str(record.get("uid") or "")
        raw_meta = record.get("metadata")
        meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        name = str(record.get("name") or uid)
        path = str(meta.get("gguf_path") or record.get("install_path") or "")
        status = str(record.get("status") or "stopped")
        busy = self._managed_busy.get(uid)
        error = self._managed_errors.get(uid)
        running = status == "running"
        card = Card(margins=(16, 16, 16, 16), spacing=8)
        card.setObjectName("managedGgufCard")
        card.setProperty("model_uid", uid)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label(name, "h2", wrap=True), 1)
        if busy:
            tone, status_text = "amber", "处理中"
        elif running:
            tone, status_text = "green", "运行中"
        elif status in {"error", "stop_failed"}:
            tone, status_text = "red", "需要处理"
        else:
            tone, status_text = "gray", "已停止"
        top.addWidget(badge(status_text, tone))
        card.box.addLayout(top)
        if path:
            card.box.addWidget(label(f"文件：{path}", "small", wrap=True, selectable=True))
        card.box.addWidget(label("原文件保留在当前位置；停止或移除登记都不会删除或改写它。", "muted", wrap=True))
        if error:
            card.box.addWidget(label(f"错误：{hosting_error(error)}", "error", wrap=True))
            card.box.addWidget(label(f"详细原因：{error}", "small", wrap=True, selectable=True))

        if busy:
            status_lbl = label(busy, "small", wrap=True)
            card.box.addWidget(status_lbl)
            bar = ProgressBar(0, "blue")
            bar.setRange(0, 0)
            card.box.addWidget(bar)
            refs: dict[str, Any] = {"status_label": status_lbl, "progress_bar": bar, "record": record}
            self._managed_refs[uid] = refs
            row = QHBoxLayout()
            row.setSpacing(8)
            for text in ("启动", "停止", "移除登记"):
                btn = make_button(text, "secondary", size="sm")
                btn.setEnabled(False)
                row.addWidget(btn)
            row.addStretch(1)
            card.box.addLayout(row)
            return card

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        if running:
            stop_btn = make_button("停止", "secondary", size="sm")
            stop_btn.clicked.connect(lambda _=False, u=uid: self._managed_action(u, "stop"))
            action_row.addWidget(stop_btn)
        else:
            start_btn = make_button("启动", "primary", size="sm")
            start_btn.clicked.connect(lambda _=False, u=uid: self._managed_action(u, "start"))
            action_row.addWidget(start_btn)
        remove_btn = make_button("移除登记", "danger", size="sm")
        remove_btn.clicked.connect(lambda _=False, r=record: self._remove_managed(r))
        action_row.addWidget(remove_btn)
        action_row.addStretch(1)
        card.box.addLayout(action_row)

        if running:
            card.box.addWidget(
                label(
                    "测试一下：只把下面这个问题发送给刚启动的本机模型，不会改写你的问题，也不会调用外部服务。",
                    "small",
                    wrap=True,
                )
            )
            prompt_edit = QLineEdit()
            prompt_edit.setObjectName("ggufTestPromptEdit")
            prompt_edit.setPlaceholderText("输入一个简短问题")
            prompt_edit.setText(self._test_prompts.get(uid, DEFAULT_SIMPLE_TEST_PROMPT))
            prompt_edit.textChanged.connect(lambda text, u=uid: self._test_prompts.__setitem__(u, text))
            self._test_prompts.setdefault(uid, prompt_edit.text())
            test_row = QHBoxLayout()
            test_row.setSpacing(8)
            test_row.addWidget(prompt_edit, 1)
            test_btn = make_button("测试一下", "primary", size="sm")
            test_btn.setObjectName("ggufTestButton")
            test_btn.clicked.connect(lambda _=False, u=uid: self._run_local_test(u))
            test_row.addWidget(test_btn)
            card.box.addLayout(test_row)
            refs = {"prompt_edit": prompt_edit, "test_button": test_btn, "record": record}
            state = self._test_states.get(uid) or {"status": "idle"}
            state_status = str(state.get("status") or "idle")
            if state_status == "running":
                test_btn.setEnabled(False)
                prompt_edit.setEnabled(False)
                card.box.addWidget(label("正在本机运行测试问题，请稍候…", "small", wrap=True))
                test_bar = ProgressBar(0, "blue")
                test_bar.setRange(0, 0)
                card.box.addWidget(test_bar)
                cancel_test_btn = make_button("取消测试", "secondary", size="sm")
                cancel_test_btn.clicked.connect(lambda _=False, u=uid: self._cancel_local_test(u))
                card.box.addWidget(cancel_test_btn)
                refs.update({"test_bar": test_bar, "cancel_test_button": cancel_test_btn})
            elif state_status == "done":
                card.box.addWidget(label(f"测试问题：{state.get('prompt') or ''}", "small", wrap=True, selectable=True))
                reply_lbl = label(f"模型回复：{state.get('reply') or ''}", "body", wrap=True, selectable=True)
                reply_lbl.setObjectName("ggufTestReplyLabel")
                card.box.addWidget(reply_lbl)
                elapsed = float(state.get("elapsed_ms") or 0) / 1000.0
                if elapsed > 0:
                    card.box.addWidget(label(f"本机推理完成，用时 {elapsed:.1f} 秒。", "small", wrap=True))
            elif state_status == "error":
                card.box.addWidget(label(f"测试失败：{local_test_error(state.get('error'))}", "error", wrap=True))
                card.box.addWidget(label(f"详细原因：{state.get('error') or ''}", "small", wrap=True, selectable=True))
            elif state_status == "cancelled":
                card.box.addWidget(label("已取消本次测试，可重新点「测试一下」。", "small", wrap=True))
            self._managed_refs[uid] = refs
        else:
            card.box.addWidget(
                label("启动模型后，可在本卡片里点「测试一下」验证本机推理并看到模型回复。", "muted", wrap=True)
            )
            self._managed_refs[uid] = {"record": record}
        return card

    def _remove_managed(self, record: dict[str, Any]) -> None:
        uid = str(record.get("uid") or "")
        if not uid or uid in self._managed_busy:
            return
        name = str(record.get("name") or uid)
        text = (
            f"确定移除「{name}」的平台托管登记吗？\n"
            "只会停止本平台自己启动的模型进程并移除平台登记；原始 GGUF 文件仍保留在原位置，"
            "不会被删除，也不会接管或停止任何外部服务。"
        )
        if not self._confirm("移除托管登记", text, "移除登记", danger=True):
            return
        self._managed_action(uid, "remove")

    def _managed_action(self, uid: str, action: str) -> None:
        if self.container is None or not uid:
            self.ctx.toast("暂时无法操作，请重新打开程序后再试。", "error", 3000)
            return
        if uid in self._managed_busy:
            return
        if action in {"stop", "remove"}:
            state = self._test_states.get(uid)
            if state and state.get("status") == "running":
                event = state.get("cancel_event")
                if event is not None:
                    event.set()
        messages = {
            "start": ("已启动模型。", "正在启动模型并等待真实加载完成…", "启动没有成功"),
            "stop": ("已停止模型。", "正在停止本机模型…", "停止没有成功"),
            "remove": (
                "已移除托管登记，原始 GGUF 文件仍保留在原位置。",
                "正在移除托管登记（保留原始 GGUF 文件）…",
                "移除登记没有成功",
            ),
        }
        ok_msg, busy_msg, err_msg = messages[action]
        self._managed_busy[uid] = busy_msg
        self._managed_errors.pop(uid, None)
        self._render(self._payload)

        def work() -> Any:
            if action == "start":
                return self.container.engine.start_model(uid)
            if action == "stop":
                return self.container.engine.stop_model(uid)
            return self.container.engine.uninstall_model(uid)

        def ok(result: Any) -> None:
            if self._managed_busy.get(uid) != busy_msg:
                return
            self._managed_busy.pop(uid, None)
            data = result if isinstance(result, dict) else {}
            if action == "stop" and str(data.get("status") or "") == "stop_failed":
                detail = str(data.get("detail") or "停止模型进程失败，请检查是否有足够权限。")
                self._managed_errors[uid] = detail
                self.ctx.toast(f"{err_msg}：{detail}", "error", 3600)
                self._render(self._payload)
                return
            if action == "start" and str(data.get("status") or "running") != "running":
                self._managed_errors[uid] = str(data.get("detail") or "模型没有进入运行状态，请重试。")
                self.ctx.toast(f"{err_msg}。", "error", 3200)
                self._render(self._payload)
                return
            if action == "remove":
                self._test_states.pop(uid, None)
                self._test_prompts.pop(uid, None)
                self._managed_errors.pop(uid, None)
            self.ctx.toast(ok_msg, "success" if action != "stop" else "info", 2800)
            if hasattr(self.ctx, "data_changed"):
                self.ctx.data_changed("models", "workbench", "dashboard")
            self.load(quiet=True)
            self._poll_deployments()

        def err(message: str) -> None:
            if self._managed_busy.get(uid) != busy_msg:
                return
            self._managed_busy.pop(uid, None)
            self._managed_errors[uid] = message
            self.ctx.toast(f"{err_msg}。{hosting_error(message)}", "error", 3600)
            self._render(self._payload)

        run_task(work, on_ok=ok, on_err=err)

    def _run_chat_test(self, record: dict[str, Any], prompt: str, cancel_event: threading.Event) -> dict[str, Any]:
        started = time.perf_counter()
        deltas: list[str] = []
        final_text = ""
        cancelled = False
        payload = {
            "type": "chat",
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 32,
            "temperature": 0.0,
            "timeout": 60,
        }
        for event in self.container.workbench.chat_stream(record, payload, cancel_event=cancel_event):
            kind = str(event.get("type") or "")
            if kind == "delta":
                piece = str(event.get("text") or "")
                if piece:
                    deltas.append(piece)
            elif kind == "done":
                final_text = str(event.get("text") or "")
                cancelled = bool(event.get("cancelled"))
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        reply = final_text if final_text else "".join(deltas)
        if not reply.strip() and not cancelled:
            raise RuntimeError("模型返回了空内容，请先停止再启动模型后重试。")
        return {"reply": reply, "elapsed_ms": elapsed_ms, "cancelled": cancelled or cancel_event.is_set()}

    def _run_local_test(self, uid: str) -> None:
        if self.container is None:
            self.ctx.toast("暂时无法测试，请重新打开程序后再试。", "error", 3000)
            return
        record = next((m for m in self._installed if str(m.get("uid") or "") == uid), None)
        if record is None:
            self.ctx.toast("找不到这个已托管的模型，请重新加载页面。", "error", 3200)
            return
        state = self._test_states.get(uid)
        if state and state.get("status") == "running":
            return
        refs = self._managed_refs.get(uid) or {}
        edit = refs.get("prompt_edit")
        if edit is not None:
            try:
                prompt = edit.text()
            except RuntimeError:
                prompt = self._test_prompts.get(uid, DEFAULT_SIMPLE_TEST_PROMPT)
        else:
            prompt = self._test_prompts.get(uid, DEFAULT_SIMPLE_TEST_PROMPT)
        if not prompt.strip():
            self.ctx.toast("请先输入一个简短问题，再点「测试一下」。", "error", 2800)
            return
        self._test_prompts[uid] = prompt
        cancel_event = threading.Event()
        self._test_states[uid] = {
            "status": "running",
            "prompt": prompt,
            "cancel_event": cancel_event,
            "started_at": time.time(),
        }
        self._render(self._payload)

        def work() -> dict[str, Any]:
            return self._run_chat_test(record, prompt, cancel_event)

        def ok(result: Any) -> None:
            current = self._test_states.get(uid) or {}
            if current.get("cancel_event") is not cancel_event:
                return
            data = result if isinstance(result, dict) else {}
            if data.get("cancelled"):
                self._test_states[uid] = {
                    "status": "cancelled",
                    "prompt": prompt,
                    "error": "用户取消",
                }
            else:
                self._test_states[uid] = {
                    "status": "done",
                    "prompt": prompt,
                    "reply": str(data.get("reply") or ""),
                    "elapsed_ms": int(data.get("elapsed_ms") or 0),
                }
            self._render(self._payload)

        def err(message: str) -> None:
            current = self._test_states.get(uid) or {}
            if current.get("cancel_event") is not cancel_event:
                return
            if cancel_event.is_set() or "取消" in str(message):
                self._test_states[uid] = {"status": "cancelled", "prompt": prompt, "error": str(message)}
            else:
                self._test_states[uid] = {"status": "error", "prompt": prompt, "error": str(message)}
            self._render(self._payload)

        run_task(work, on_ok=ok, on_err=err)

    def _cancel_local_test(self, uid: str) -> None:
        state = self._test_states.get(uid)
        if not state or state.get("status") != "running":
            return
        event = state.get("cancel_event")
        if event is not None:
            event.set()
        self.ctx.toast("正在取消测试…", "info", 2000)

    # ------------------------------------------- existing GGUF hosting (simple)
    def _index_hosted(self) -> None:
        """登记已被平台托管的 discovered 记录，避免重复提交触发冲突。"""

        self._hosted_disc_uids = set()
        self._hosted_gguf_paths = set()
        for m in self._installed:
            if not isinstance(m, dict) or m.get("source") != "managed":
                continue
            raw_meta = m.get("metadata")
            meta = raw_meta if isinstance(raw_meta, dict) else {}
            linked = meta.get("existing_model_uid")
            if linked:
                self._hosted_disc_uids.add(str(linked))
            gguf_path = meta.get("gguf_path")
            if gguf_path:
                self._hosted_gguf_paths.add(str(gguf_path).lower())

    def _already_hosted(self, record: dict[str, Any]) -> bool:
        uid = str(record.get("uid") or "")
        if uid in self._hosted_disc_uids:
            return True
        candidate = gguf_candidate_path(record)
        return bool(candidate and candidate.lower() in self._hosted_gguf_paths)

    def _render_discovered_gguf(self) -> None:
        if not self._discovered_gguf:
            return
        section = QWidget()
        sl = QVBoxLayout(section)
        sl.setContentsMargins(0, 6, 0, 0)
        sl.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(badge("本机已有模型文件", "blue"))
        head.addWidget(
            label(
                "已经在你电脑里的 GGUF 权重，可以交给平台托管后直接使用；原文件不会被复制或改写。",
                "muted",
                wrap=True,
            ),
            1,
        )
        sl.addLayout(head)
        cards = [self._host_card(rec) for rec in self._discovered_gguf]
        sl.addWidget(ResponsiveGrid(cards, max_cols=2, min_col_width=360, spacing=12, col_options=(2, 1)))
        self.body.addWidget(section)

    def _host_card(self, record: dict[str, Any]) -> Card:
        uid = str(record.get("uid") or "")
        name = str(record.get("name") or uid)
        path = gguf_candidate_path(record) or ""
        already = self._already_hosted(record)
        card = Card(margins=(16, 16, 16, 16), spacing=8)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label(name, "h2", wrap=True), 1)
        top.addWidget(badge("已由平台托管" if already else "扫描接入", "green" if already else "gray"))
        card.box.addLayout(top)
        if path:
            card.box.addWidget(label(f"文件：{path}", "small", wrap=True, selectable=True))
        if already:
            card.box.addWidget(label("该模型已由平台托管，可直接去工作台使用。", "small", wrap=True))
        err = self._host_errors.get(uid)
        if err:
            card.box.addWidget(label(f"错误：{hosting_error(err)}", "error", wrap=True))
        row = QHBoxLayout()
        row.setSpacing(8)
        hosting = uid in self._hosting or bool(self._host_progress.get(uid))
        if hosting and not already:
            prog = self._host_progress.get(uid) or {}
            status_lbl = label(str(prog.get("message") or "正在托管并启动模型，请稍候…"), "small", wrap=True)
            card.box.addWidget(status_lbl)
            bar = ProgressBar(0, "blue")
            bar.setRange(0, 0)
            card.box.addWidget(bar)
            self._host_refs[uid] = {"status_label": status_lbl, "progress_bar": bar}
        if already:
            done_btn = make_button("已由平台托管", "secondary")
            done_btn.setMinimumHeight(36)
            done_btn.setEnabled(False)
            row.addWidget(done_btn, 1)
        else:
            btn = make_button("交给平台托管", "primary")
            btn.setMinimumHeight(36)
            btn.setEnabled(not hosting)
            if hosting:
                btn.setText("正在托管…")
            btn.clicked.connect(lambda _=False, r=record: self._host_existing(r, None))
            row.addWidget(btn, 1)
        card.box.addLayout(row)
        return card

    def _host_existing(self, record: dict[str, Any], path: str | None) -> None:
        if self.container is None:
            self.ctx.toast("暂时无法托管，请重新打开程序后再试。", "error", 3000)
            return
        uid = str(record.get("uid") or "")
        selected_name = str((self._selected_gguf or {}).get("name") or "")
        label_text = str(record.get("name") or selected_name or uid or "本地 GGUF 文件")
        confirm_text = (
            f"确定把「{label_text}」交给平台托管吗？\n"
            "平台会用本机受信 llama.cpp 启动它，原文件保留在原位置，不会被复制或改写。"
            "如果页面提示还没有运行引擎，可以先在本页选择已有 llama.cpp 文件夹或准备官方 CPU 便携运行时。"
        )
        ok = self._confirm("托管已有模型", confirm_text, "交给平台托管", danger=False)
        if not ok:
            return

        busy_key = uid or f"path:{path}"
        if busy_key in self._hosting:
            return
        self._hosting.add(busy_key)
        self._host_errors.pop(busy_key, None)
        self._host_progress[busy_key] = {"progress": 0, "message": "正在提交托管任务…"}
        self._render(self._payload)

        def _work() -> Any:
            return self.container.engine.submit_existing_gguf(model_uid=uid or None, model_path=path, options={})

        def _ok(res: Any) -> None:
            data = res if isinstance(res, dict) else {}
            dep_id = str(data.get("id") or data.get("deployment_id") or "")
            if dep_id:
                self._host_dep_keys[dep_id] = busy_key
                self._host_progress[busy_key] = {
                    "progress": 0,
                    "message": "已提交托管任务，正在准备并启动模型…",
                }
                self.ctx.toast(f"已提交托管 {label_text}，正在启动…", "success", 2600)
                self._poll_deployments()
            else:
                self._hosting.discard(busy_key)
                self._host_progress.pop(busy_key, None)
                self.ctx.toast(f"已托管 {label_text}，正在启动…", "success", 2600)
                if hasattr(self.ctx, "data_changed"):
                    self.ctx.data_changed("models", "workbench", "dashboard")
                self.load(quiet=True)
            self._render(self._payload)

        def _err(message: str) -> None:
            self._hosting.discard(busy_key)
            self._host_progress.pop(busy_key, None)
            self._host_errors[busy_key] = message
            self.ctx.toast(f"托管失败。{friendly_error(message)}", "error", 3600)
            self._render(self._payload)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _pick_gguf_file(self) -> None:
        picked, _ = QFileDialog.getOpenFileName(self, "选择本地 GGUF 文件", "", "GGUF 模型 (*.gguf)")
        if not picked:
            return
        candidate = Path(picked)
        if not candidate.is_file():
            self.ctx.toast("所选文件不存在，请重新选择。", "error", 3000)
            return
        if candidate.suffix.lower() != ".gguf":
            self.ctx.toast("所选文件不是 .gguf 模型文件，请重新选择。", "error", 3000)
            return
        resolved = str(candidate.resolve())
        self._selected_gguf = {"path": resolved, "name": candidate.name}
        self._host_errors.pop(f"path:{resolved}", None)
        self._render(self._payload)
        self.ctx.toast("已选择 GGUF 文件；请在下方确认运行引擎，然后点「交给平台托管」。", "info", 2800)

    def _deployment_for(self, model_id: str) -> dict[str, Any] | None:
        for dep in self._deployments:
            if str(dep.get("model_id") or "") == model_id:
                return dep
        return None

    @staticmethod
    def _disconnect(btn: Any) -> None:
        try:
            if btn.receivers(btn.clicked) > 0:
                btn.clicked.disconnect()
        except (TypeError, RuntimeError):
            pass

    @staticmethod
    def _clear_side(refs: dict[str, Any]) -> None:
        side = refs["side_row"]
        while side.count():
            item = side.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    @staticmethod
    def _stage_detail(dep: dict[str, Any]) -> str:
        stages = dep.get("stages") or []
        for stage in stages:
            if isinstance(stage, dict) and stage.get("status") == "running" and stage.get("detail"):
                return str(stage["detail"])
        for stage in stages:
            if isinstance(stage, dict) and stage.get("detail"):
                return str(stage["detail"])
        return ""

    @staticmethod
    def _speed_mbps(speed_text: str) -> float:
        match = re.match(r"([\d.]+)\s*(B|KB|MB|GB)/s", str(speed_text or ""))
        if not match:
            return 0.0
        value = float(match.group(1))
        factor = {"B": 1 / 1024**2, "KB": 1 / 1024, "MB": 1.0, "GB": 1024.0}.get(match.group(2), 1.0)
        return value * factor

    def _progress_text(self, dep: dict[str, Any], model: dict[str, Any]) -> str:
        pct = int(dep.get("progress") or 0)
        total_gb = float(model.get("size_gb") or 0)
        detail = self._stage_detail(dep)
        dl_mb: float | None = None
        total_mb: float | None = None
        speed = ""
        eta = ""
        match = re.search(r"([\d.]+)/([\d.]+)\s*MB\s*·\s*([\d.]+\s*(?:B|KB|MB|GB)/s)", detail)
        if match:
            dl_mb = float(match.group(1))
            total_mb = float(match.group(2))
            speed = match.group(3)
            mbps = self._speed_mbps(speed)
            if mbps > 0 and total_mb is not None:
                remain = max(0.0, total_mb - dl_mb)
                eta_min = remain / mbps / 60.0
                eta = f"预计剩余 {max(1, round(eta_min))} 分钟"
        parts = [f"已完成 {pct}%"]
        if total_gb > 0:
            parts.append(f"已下 {total_gb * pct / 100:.1f} / 共 {total_gb:.1f} GB")
        elif total_mb is not None and dl_mb is not None:
            parts.append(f"已下 {dl_mb:.1f} / 共 {total_mb:.1f} MB")
        if speed:
            parts.append(f"约 {speed}")
        if eta:
            parts.append(eta)
        return " · ".join(parts)

    # Backwards-compatible alias (old model_plaza tests may poke it).
    def _refresh_card_states(self) -> None:
        self._refresh_cards()

    def _refresh_cards(self) -> None:
        for refs in self._cards.values():
            self._update_card(refs)

    def _update_card(self, refs: dict[str, Any]) -> None:
        model = refs["model"]
        model_id = str(model.get("id") or "")
        btn = refs["button"]
        progress_row = refs["progress_row"]
        bar = refs["progress_bar"]
        progress_label = refs["progress_label"]
        status_label = refs["status_label"]
        dep = self._deployment_for(model_id)
        installed = self._is_installed(model_id)

        self._disconnect(btn)
        self._clear_side(refs)

        if dep is not None:
            status = str(dep.get("status") or "")
            if status in {"queued", "running"}:
                self._starting.discard(model_id)
                btn.setEnabled(False)
                btn.setText("正在准备…")
                bar.set_value(int(dep.get("progress") or 0))
                progress_label.setText(self._progress_text(dep, model))
                progress_row.setVisible(True)
                status_label.setText("下载中，保持程序打开即可。")
                pause = make_button("暂停", "secondary", size="sm")
                pause.clicked.connect(lambda _=False, d=dep: self._pause_download(d))
                cancel = make_button("取消", "ghost", size="sm")
                cancel.clicked.connect(lambda _=False, d=dep: self._cancel_download(d))
                refs["side_row"].addWidget(pause)
                refs["side_row"].addWidget(cancel)
                return
            if status == "paused":
                btn.setEnabled(False)
                btn.setText("已暂停")
                progress_row.setVisible(True)
                progress_label.setText("已暂停，已下载的部分会保留，可稍后继续。")
                resume = make_button("继续", "primary", size="sm")
                resume.clicked.connect(lambda _=False, d=dep: self._resume_download(d))
                cancel = make_button("取消", "ghost", size="sm")
                cancel.clicked.connect(lambda _=False, d=dep: self._cancel_download(d))
                refs["side_row"].addWidget(resume)
                refs["side_row"].addWidget(cancel)
                return
            if status == "failed":
                btn.setEnabled(False)
                btn.setText("下载失败")
                progress_row.setVisible(False)
                status_label.setText(
                    friendly_error(dep.get("error") or "这次没有成功。已下载的部分会保留，重新点一次可以接着下。")
                )
                retry = make_button("重试", "secondary", size="sm")
                retry.clicked.connect(lambda _=False, d=dep: self._retry_download(model_id, d))
                refs["side_row"].addWidget(retry)
                return
            if status == "succeeded":
                installed = True

        if installed:
            if model_id not in self._notified:
                self._notified.add(model_id)
                self.ctx.toast(f"{model.get('name') or model_id} 已准备好，可以开始用了", "success", 3000)
            category = str(model.get("category") or "text")
            progress_row.setVisible(False)
            status_label.setText("已完成，可以直接使用。")
            if category in {"text", "image"}:
                btn.setEnabled(True)
                btn.setText("打开使用")
                btn.clicked.connect(lambda _=False, m=model: self._open_in_workbench(m))
            else:
                btn.setEnabled(False)
                btn.setText("已下载")
            return

        if model_id in self._starting:
            btn.setEnabled(False)
            btn.setText("正在下载…")
            progress_label.setText("准备中…")
            progress_row.setVisible(True)
            return

        self._starting.discard(model_id)
        progress_row.setVisible(False)
        status_label.setText("")
        btn.setEnabled(True)
        btn.setText("下载并使用")
        btn.clicked.connect(lambda _=False, mid=model_id: self._start_download(mid))

    def _open_in_workbench(self, model: dict[str, Any]) -> None:
        model_id = str(model.get("id") or "")
        self.ctx.navigate("workbench", {"model_uid": f"managed:{model_id}", "task": "image"})

    def _start_download(self, model_id: str) -> None:
        if self.container is None:
            self.ctx.toast("暂时无法开始下载，请重新打开程序后再试。", "error", 3600)
            return
        self.ctx.toast("已开始下载，请保持程序打开，完成后会提示你。", "info", 2600)
        # Optimistic state: mark starting and refresh the card immediately so the
        # UI never flashes back to "下载并使用" before the background task reports.
        self._starting.add(model_id)
        self.modify_refs_for(model_id)

        def _ok(_dep: Any) -> None:
            self._starting.add(model_id)
            self.ctx.toast("下载任务已开始。", "success", 2400)
            self.modify_refs_for(model_id)
            self._poll_deployments()

        def _err(message: str) -> None:
            self._starting.discard(model_id)
            self.ctx.toast(f"没能开始下载。{friendly_error(message)}", "error", 4200)
            self._refresh_cards()

        run_task(lambda: self.container.engine.submit(model_id, runtime=None, options=None), on_ok=_ok, on_err=_err)

    @staticmethod
    def _dep_id(dep: dict[str, Any]) -> str:
        return str(dep.get("id") or dep.get("deployment_id") or "")

    def _run_engine_action(self, fn: Any, ok_msg: str, err_msg: str) -> None:
        if self.container is None:
            self.ctx.toast("暂时无法操作，请重新打开程序后再试。", "error", 3000)
            return

        def _ok(_result: Any) -> None:
            if ok_msg:
                self.ctx.toast(ok_msg, "success", 2200)
            self._poll_deployments()

        def _err(message: str) -> None:
            self.ctx.toast(f"{err_msg}。{friendly_error(message)}", "error", 3200)

        run_task(fn, on_ok=_ok, on_err=_err)

    def _pause_download(self, dep: dict[str, Any]) -> None:
        dep_id = self._dep_id(dep)
        if not dep_id:
            return
        self._run_engine_action(
            lambda: self.container.engine.pause(dep_id),
            "已暂停，已下载的部分会保留。",
            "暂停没有成功",
        )

    def _cancel_download(self, dep: dict[str, Any]) -> None:
        dep_id = self._dep_id(dep)
        if not dep_id:
            return
        self._run_engine_action(lambda: self.container.engine.cancel(dep_id), "已取消下载。", "取消没有成功")

    def _resume_download(self, dep: dict[str, Any]) -> None:
        dep_id = self._dep_id(dep)
        if not dep_id:
            return
        self._run_engine_action(lambda: self.container.engine.resume(dep_id), "已继续下载。", "继续没有成功")

    def _retry_download(self, model_id: str, dep: dict[str, Any]) -> None:
        dep_id = self._dep_id(dep)

        def _work() -> dict[str, Any]:
            if dep_id:
                try:
                    return self.container.engine.resume(dep_id)
                except Exception:  # noqa: BLE001 - 断点不可用时退回重新提交
                    pass
            return self.container.engine.submit(model_id, runtime=None, options=None)

        self._run_engine_action(_work, "已重新开始下载，已下载的部分会保留。", "重试没有成功")

    def modify_refs_for(self, model_id: str) -> None:
        refs = self._cards.get(model_id)
        if refs is None:
            return
        btn = refs["button"]
        self._disconnect(btn)
        btn.setEnabled(False)
        btn.setText("正在下载…")
        refs["progress_row"].setVisible(True)
        refs["progress_label"].setText("准备中…")

    def _sync_host_deployments(self) -> bool:
        """Advance same-page hosting cards from deployment states.

        Returns True when a terminal transition requires reloading the installed
        records (and therefore the managed GGUF section/counts).
        """

        changed = False
        for dep_id, busy_key in list(self._host_dep_keys.items()):
            dep = next((d for d in self._deployments if self._dep_id(d) == dep_id), None)
            if dep is None:
                continue
            status = str(dep.get("status") or "").lower()
            if status in {"queued", "pending", "running"}:
                detail = self._stage_detail(dep) or str(dep.get("detail") or "") or "正在准备并启动模型…"
                progress = {
                    "progress": int(dep.get("progress") or 0),
                    "message": detail,
                }
                if self._host_progress.get(busy_key) != progress:
                    self._host_progress[busy_key] = progress
                    self._update_host_progress_widgets(busy_key)
                continue
            if status in {"succeeded", "success", "completed", "failed", "error", "cancelled", "canceled"}:
                self._host_dep_keys.pop(dep_id, None)
                self._host_progress.pop(busy_key, None)
                self._hosting.discard(busy_key)
                if status in {"succeeded", "success", "completed"}:
                    self._host_errors.pop(busy_key, None)
                    if self._selected_gguf and busy_key == f"path:{self._selected_gguf.get('path')}":
                        self._selected_gguf = None
                    if hasattr(self.ctx, "data_changed"):
                        self.ctx.data_changed("models", "workbench", "dashboard")
                    self.ctx.toast("模型已由平台托管并启动。", "success", 2800)
                elif status in {"cancelled", "canceled"}:
                    self._host_errors[busy_key] = "已取消托管"
                else:
                    error = str(dep.get("error") or dep.get("detail") or "")
                    if not error:
                        for stage in dep.get("stages") or []:
                            if isinstance(stage, dict) and stage.get("status") in {"failed", "error"}:
                                error = str(stage.get("detail") or stage.get("error") or "")
                                if error:
                                    break
                    self._host_errors[busy_key] = error or "托管启动失败，请检查运行引擎或端口后重试。"
                changed = True
        return changed

    def _update_host_progress_widgets(self, busy_key: str) -> None:
        prog = self._host_progress.get(busy_key) or {}
        refs = self._host_refs.get(busy_key)
        if not refs:
            return
        with contextlib.suppress(RuntimeError, TypeError):
            status_lbl = refs.get("status_label")
            if status_lbl is not None:
                status_lbl.setText(str(prog.get("message") or "正在准备并启动模型…"))
            bar = refs.get("progress_bar")
            if bar is not None:
                value = int(prog.get("progress") or 0)
                if value > 0:
                    bar.setRange(0, 100)
                    bar.set_value(value)
                else:
                    bar.setRange(0, 0)

    def _poll_deployments(self) -> None:
        if self._poll_busy or self.container is None:
            return
        self._poll_busy = True

        def _ok(deps: Any) -> None:
            self._poll_busy = False
            self._deployments = [d for d in (deps or []) if isinstance(d, dict)]
            self._refresh_cards()
            if self._sync_host_deployments():
                self.load(quiet=True)

        def _err(_message: str) -> None:
            self._poll_busy = False

        run_task(lambda: self.container.engine.list_deployments(limit=50), on_ok=_ok, on_err=_err)


class SimpleSettingsPage(ScrollPage):
    """Only basic settings: mode switch, onboarding, online update, data dir, about/help."""

    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._mode = "simple"
        self._update_text = "还没有检查过更新。"
        self._update_busy = False
        self._update_label: Any = None
        self._check_btn: Any = None
        self._download_btn: Any = None
        self._data_dir = ""
        self._loaded = False
        self._load_time_row = None
        self._animations_switch: Any = None
        self._tray_switch: Any = None
        self._backup: Any = None

    def _read_mode(self) -> str:
        if self.container is None:
            return "simple"
        try:
            mode = str(self.container.settings.get().get("mode") or "simple")
        except Exception:  # noqa: BLE001
            return "simple"
        return mode if mode in {"simple", "complex"} else "simple"

    def _read_data_dir(self) -> str:
        if self.container is None:
            return ""
        try:
            return str(self.container.paths.data_dir)
        except Exception:  # noqa: BLE001
            return ""

    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self._mode = self._read_mode()
        self._data_dir = self._read_data_dir()
        self._loaded = True
        self._render()

    def on_settings_changed(self) -> None:
        self._mode = self._read_mode()
        if self._loaded:
            self._render()

    def refresh(self, force: bool = False) -> None:
        self.on_show({})

    def _render(self) -> None:
        self.clear()
        hero = Card(flat=True, margins=(18, 14, 18, 14), spacing=4)
        hero.box.addWidget(label("设置", "h2"))
        hero.box.addWidget(label("这里只放最常用的设置；更多专业选项在「专业模式」里。", "muted", wrap=True))
        self.body.addWidget(hero)

        # 1) mode switch
        mode_card = Card()
        mode_card.box.addWidget(
            card_title(
                "使用模式",
                badge(
                    "简单模式" if self._mode == "simple" else "专业模式", "green" if self._mode == "simple" else "blue"
                ),
            )
        )
        mode_card.box.addWidget(
            label("简单模式只保留最常用的功能；专业模式提供全部高级设置和详细信息。", "muted", wrap=True)
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        simple_btn = make_button("使用简单模式", "primary" if self._mode == "simple" else "secondary")
        simple_btn.clicked.connect(lambda: self.ctx._quick_mode("simple"))
        complex_btn = make_button("使用专业模式", "primary" if self._mode == "complex" else "secondary")
        complex_btn.clicked.connect(lambda: self.ctx._quick_mode("complex"))
        row.addWidget(simple_btn)
        row.addWidget(complex_btn)
        row.addStretch(1)
        mode_card.box.addLayout(row)
        self.body.addWidget(mode_card)

        # 2) onboarding
        guide_card = Card()
        guide_card.box.addWidget(card_title("新手引导"))
        guide_card.box.addWidget(label("第一次使用不知道怎么开始？跟着引导一步一步完成环境检查。", "muted", wrap=True))
        guide_row = QHBoxLayout()
        self.onboarding_open_btn = make_button("重新打开新手引导", "secondary")
        self.onboarding_open_btn.clicked.connect(lambda: self.ctx.navigate("onboarding"))
        guide_row.addWidget(self.onboarding_open_btn)
        guide_row.addStretch(1)
        guide_card.box.addLayout(guide_row)
        self.body.addWidget(guide_card)

        # 2.5) 窗口关闭方式 + 退出程序
        window_card = Card()
        window_card.box.addWidget(card_title("窗口与退出"))
        window_card.box.addWidget(
            label("关闭窗口后程序会继续在右下角托盘运行，下载不会中断；要彻底退出点「退出程序」。", "muted", wrap=True)
        )
        tray_row = QHBoxLayout()
        tray_row.setSpacing(8)
        self._tray_switch = ToggleSwitch(checked=not self._close_to_tray())
        self._tray_switch.toggled.connect(self._on_tray_toggled)
        tray_row.addWidget(self._tray_switch)
        tray_row.addWidget(label("关闭窗口时直接退出程序", "muted"))
        tray_row.addStretch(1)
        window_card.box.addLayout(tray_row)
        motion_row = QHBoxLayout()
        motion_row.setSpacing(8)
        self._animations_switch = ToggleSwitch(checked=self._animations_enabled())
        self._animations_switch.toggled.connect(self._on_animations_toggled)
        motion_row.addWidget(self._animations_switch)
        motion_row.addWidget(label("界面动画（简单模式使用更克制的短动效）", "muted"))
        motion_row.addStretch(1)
        window_card.box.addLayout(motion_row)
        quit_btn = make_button("退出程序", "secondary")
        quit_btn.clicked.connect(self._quit_app)
        window_card.box.addWidget(quit_btn)
        self.body.addWidget(window_card)

        # 3) online update
        update_card = Card()
        update_card.box.addWidget(card_title("在线更新", badge(f"当前 v{APP_VERSION}", "gray")))
        self._update_label = label(self._update_text, "muted", wrap=True)
        update_card.box.addWidget(self._update_label)
        update_row = QHBoxLayout()
        update_row.setSpacing(8)
        self._check_btn = make_button("检查软件更新", "primary", icon_name="cloud")
        self._check_btn.clicked.connect(self._check_update)
        update_row.addWidget(self._check_btn)
        self._download_btn = make_button("下载并安装更新", "primary", icon_name="download")
        self._download_btn.setVisible(False)
        self._download_btn.clicked.connect(self._download_and_install)
        update_row.addWidget(self._download_btn)
        update_row.addStretch(1)
        update_card.box.addLayout(update_row)
        self.body.addWidget(update_card)

        # 4) data directory
        data_card = Card()
        data_card.box.addWidget(card_title("数据目录"))
        data_card.box.addWidget(label("模型、设置和作品都保存在这里，升级不会丢失。", "muted", wrap=True))
        data_card.box.addWidget(label(self._data_dir or "—", "mono", wrap=True, selectable=True))
        data_row = QHBoxLayout()
        data_row.setSpacing(8)
        open_btn = make_button("打开数据目录", "secondary", icon_name="folder")
        open_btn.clicked.connect(self._open_data_dir)
        data_row.addWidget(open_btn)
        copy_btn = make_button("复制路径", "ghost")
        copy_btn.clicked.connect(self._copy_data_dir)
        data_row.addWidget(copy_btn)
        data_row.addStretch(1)
        data_card.box.addLayout(data_row)
        self.body.addWidget(data_card)

        # 4.5) community sources (read-only community feed)
        community_card = Card()
        community_card.box.addWidget(card_title("社区新鲜事"))
        community_card.box.addWidget(
            label(
                "打开就能看看 AI 圈最近在聊什么，点标题会打开原文。想换来源可以点「管理新闻来源」。",
                "muted",
                wrap=True,
            )
        )
        community_row = QHBoxLayout()
        community_row.setSpacing(8)
        manage_btn = make_button("管理新闻来源", "secondary")
        manage_btn.clicked.connect(self._manage_community_sources)
        community_row.addWidget(manage_btn)
        clear_cache_btn = make_button("清空已保存的新闻", "ghost")
        clear_cache_btn.clicked.connect(self._clear_community_cache)
        community_row.addWidget(clear_cache_btn)
        community_row.addStretch(1)
        community_card.box.addLayout(community_row)
        self._community_msg = label("", "small", wrap=True)
        community_card.box.addWidget(self._community_msg)
        self.body.addWidget(community_card)

        # 5) about/help
        about_card = Card()
        about_card.box.addWidget(card_title(f"关于 {APP_NAME}", badge(f"v{APP_VERSION}", "green")))
        about_card.box.addWidget(
            label("本地 AI 一键部署与创作工具：画图、AI 漫剧，都能在这里完成。", "muted", wrap=True)
        )
        about_card.box.addWidget(
            label(
                "需要帮助？\n"
                "1. 不知道做什么：回到「首页」，点一张大卡片开始。\n"
                "2. 还没有模型：打开「模型下载」，点「下载并使用」。\n"
                "3. 想调整更多选项：切换到「专业模式」。",
                "muted",
                wrap=True,
            )
        )
        about_row = QHBoxLayout()
        home_btn = make_button("回到首页", "secondary")
        home_btn.clicked.connect(lambda: self.ctx.navigate("dashboard"))
        about_row.addWidget(home_btn)
        feedback_btn = make_button("问题与建议", "ghost", size="sm")
        feedback_btn.clicked.connect(self._open_feedback)
        about_row.addWidget(feedback_btn)
        diag_btn = make_button("导出诊断信息", "ghost", size="sm")
        diag_btn.clicked.connect(self._export_diagnostics)
        about_row.addWidget(diag_btn)
        about_row.addStretch(1)
        about_card.box.addLayout(about_row)
        about_card.box.addWidget(label("反馈时附上诊断信息能更快解决问题。", "small", wrap=True))
        about_card.box.addWidget(
            label(
                "安装包未购买 Windows Authenticode 代码签名证书（外部条件限制），SmartScreen 可能提示“未知发布者”；"
                "请核对 GitHub Release 的 SHA-256，诊断页也会如实标注。",
                "small",
                wrap=True,
            )
        )
        self.body.addWidget(about_card)
        self.body.addWidget(label(PRIVACY_NOTICE, "small", wrap=True))
        self.add_stretch()

    def _manage_community_sources(self) -> None:
        from .community import open_source_manager

        if self.container is None or getattr(self.container, "community", None) is None:
            self._community_msg.setText("当前环境不支持社区新闻来源管理。")
            return
        open_source_manager(self, self.container, simple=True)

    def _clear_community_cache(self) -> None:
        service = getattr(self.container, "community", None) if self.container is not None else None
        if service is None:
            self._community_msg.setText("当前环境暂时用不了新闻来源管理。")
            return
        try:
            service.clear_cache()
        except Exception as exc:  # noqa: BLE001
            self._community_msg.setText(f"清空失败：{exc}")
            return
        self._community_msg.setText("已清空保存的新闻，下次刷新会重新获取。")

    def _check_update(self) -> None:
        if self._update_busy:
            return
        service = getattr(self.ctx, "service", None)
        if service is None:
            self._set_update_text("当前模式暂时无法检查更新，请稍后再试。")
            return
        self._update_busy = True
        if self._check_btn is not None:
            self._check_btn.setEnabled(False)
        self._set_update_text("正在检查更新…")

        def _ok(report: Any) -> None:
            self._update_busy = False
            if self._check_btn is not None:
                self._check_btn.setEnabled(True)
            data = report if isinstance(report, dict) else {}
            latest = data.get("latest") if isinstance(data.get("latest"), dict) else {}
            if data.get("update_available") and latest:
                version = str(latest.get("version") or "")
                self._set_update_text(f"发现新版本 v{version}，点「下载并安装更新」就会自动下载并安装。")
                if self._download_btn is not None:
                    self._download_btn.setVisible(True)
                    self._download_btn.setEnabled(True)
            else:
                message = str(data.get("message") or "已是最新版本。")
                self._set_update_text(message)
                if self._download_btn is not None:
                    self._download_btn.setVisible(False)

        def _err(_message: str) -> None:
            self._update_busy = False
            if self._check_btn is not None:
                self._check_btn.setEnabled(True)
            self._set_update_text("暂时没能检查更新，请检查网络后再试一次。")

        run_task(lambda: service.check_app_update(), on_ok=_ok, on_err=_err)

    def _download_and_install(self) -> None:
        if self._update_busy:
            return
        service = getattr(self.ctx, "service", None)
        if service is None:
            self._set_update_text("当前模式暂时无法更新，请稍后再试。")
            return
        self._update_busy = True
        if self._check_btn is not None:
            self._check_btn.setEnabled(False)
        if self._download_btn is not None:
            self._download_btn.setEnabled(False)
        self._set_update_text("正在下载更新，请保持程序打开…")

        def _install_ok(result: Any) -> None:
            self._update_busy = False
            if self._check_btn is not None:
                self._check_btn.setEnabled(True)
            self._set_update_text("更新已准备好，正在安装；程序自动重启后就是新版本。")
            self.ctx.toast("更新已下载并开始安装。", "success", 3200)

        def _install_err(message: str) -> None:
            self._update_busy = False
            if self._check_btn is not None:
                self._check_btn.setEnabled(True)
            if self._download_btn is not None:
                self._download_btn.setEnabled(True)
            self._set_update_text(f"更新没有安装成功。{friendly_error(message)}")

        def _download_ok(_result: Any) -> None:
            self._set_update_text("下载完成，正在安装更新…")
            run_task(
                lambda: service.install_app_update(confirm=True, allow_unverified=False, launch=True),
                on_ok=_install_ok,
                on_err=_install_err,
            )

        def _download_err(message: str) -> None:
            self._update_busy = False
            if self._check_btn is not None:
                self._check_btn.setEnabled(True)
            if self._download_btn is not None:
                self._download_btn.setEnabled(True)
            self._set_update_text(f"更新没有下载成功。{friendly_error(message)}")

        run_task(lambda: service.download_app_update(), on_ok=_download_ok, on_err=_download_err)

    def _set_update_text(self, text: str) -> None:
        self._update_text = text
        if self._update_label is not None:
            self._update_label.setText(text)

    def _open_data_dir(self) -> None:
        if not self._data_dir:
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self._data_dir))))

    def _copy_data_dir(self) -> None:
        if not self._data_dir:
            return
        copy_to_clipboard(self._data_dir)
        self.ctx.toast("已复制数据目录路径", "success", 1800)

    # ------------------------------------------------------- window / tray / exit
    def _close_to_tray(self) -> bool:
        getter = getattr(self.ctx, "close_to_tray_setting", None)
        if callable(getter):
            try:
                return bool(getter())
            except Exception:  # noqa: BLE001
                return True
        return True

    def _animations_enabled(self) -> bool:
        getter = getattr(self.ctx, "animations_enabled_setting", None)
        if callable(getter):
            try:
                return bool(getter())
            except Exception:  # noqa: BLE001
                pass
        return True

    def _on_animations_toggled(self, checked: bool) -> None:
        setter = getattr(self.ctx, "set_animations_setting", None)
        if callable(setter):
            setter(bool(checked))
            with contextlib.suppress(Exception):
                self.ctx.toast("已开启界面动画" if checked else "已关闭界面动画（静态界面）", "success", 1800)

    def _on_tray_toggled(self, checked: bool) -> None:
        setter = getattr(self.ctx, "set_close_to_tray_setting", None)
        if callable(setter):
            with contextlib.suppress(Exception):
                setter(not bool(checked))

    def _quit_app(self) -> None:
        quit_fn = getattr(self.ctx, "quit_from_tray", None)
        if callable(quit_fn):
            quit_fn()
            return
        try:
            self.window().close()
        except Exception:  # noqa: BLE001
            QApplication.quit()

    # ------------------------------------------------------- feedback / diagnostics
    def _open_feedback(self) -> None:
        self.ctx.navigate("feedback")

    def _backup_service(self) -> Any:
        if self._backup is None and self.container is not None:
            from ...lifecycle.services.backup import BackupService

            self._backup = BackupService(
                self.container.paths,
                self.container.settings,
                self.container.store,
                container=self.container,
            )
        return self._backup

    def _diagnostics_service(self) -> Any:
        if self.container is None:
            return None
        try:
            from ...lifecycle.services.diagnostics import DiagnosticsService

            return DiagnosticsService(self.container)
        except Exception:  # noqa: BLE001 - diagnostics service is best-effort
            return None

    def _export_diagnostics(self) -> None:
        backup = self._backup_service()
        diagnostics = self._diagnostics_service()
        if backup is None and diagnostics is None:
            self.ctx.toast("暂时无法导出，请稍后再试。", "error", 2600)
            return
        zip_method = getattr(diagnostics, "export_bundle_zip", None)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        if callable(zip_method):
            filename, _ = QFileDialog.getSaveFileName(
                self, "导出诊断信息", f"lah-diagnostics-{stamp}.zip", "压缩包 (*.zip)"
            )
        else:
            filename, _ = QFileDialog.getSaveFileName(
                self, "导出诊断信息", f"lah-diagnostics-{stamp}.json", "JSON 文件 (*.json)"
            )
        if not filename:
            return

        def _work() -> Any:
            if callable(zip_method):
                return zip_method(filename)
            if backup is not None:
                return backup.export_to_file(filename, redact=True)
            raise RuntimeError("没有可用的诊断导出服务")

        def _ok(path: Any) -> None:
            self.ctx.toast(f"诊断信息已保存到：{path}", "success", 3200)

        def _err(message: str) -> None:
            self.ctx.toast(f"导出失败。{friendly_error(message)}", "error", 3200)

        run_task(_work, on_ok=_ok, on_err=_err)
