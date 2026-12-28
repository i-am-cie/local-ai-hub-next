"""Simple-mode pages for Local AI Hub v0.15.0.

Simple mode is a complete, non-technical information architecture: a welcome
home with three big task cards, a purpose-grouped model download page, and a
basic settings page.  All pages call the same lifecycle services as complex
mode via ``container`` (AppContainer) and navigate via ``ctx`` (MainWindow).
"""

from __future__ import annotations

import contextlib
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)

from ...config import APP_NAME, APP_VERSION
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
    label,
    make_button,
)
from ..workers import run_task
from .community import SimpleCommunityCard

PRIVACY_NOTICE = "默认在本机运行，模型和作品都保存在你的电脑里；只有你主动接入远程模型地址时，内容才会发送出去。"

PURPOSE_GROUPS: list[tuple[str, str, str]] = [
    ("text", "聊天", "和 AI 聊天、写文案、问问题。"),
    ("image", "画图", "用一句话描述，让 AI 生成图片。"),
    ("video", "视频", "生成短视频片段（可先下载备用）。"),
    ("3d", "3D", "生成 3D 模型与素材（可先下载备用）。"),
    ("audio", "音频", "生成配音与音乐（可先下载备用）。"),
]

SIMPLE_MODEL_TYPES: dict[str, str] = {
    "chat": "聊天",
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
            "这个聊天模型已经装在你的电脑里，但还需要先启动或准备一下才能使用。"
            "可以到「模型下载」完成准备，再回来就能聊天。"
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
        "简单模式暂时只能直接使用聊天和画图模型，可切换到专业模式查看详情。"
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
        return "画图 / 聊天服务好像还没启动，重试一次，或去模型下载里准备好模型。"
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


class SimpleHomePage(ScrollPage):
    """Non-technical welcome page: three big cards (chat / draw / AI drama)."""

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
            self.loading("正在准备你的工作台…")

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

    def _render(self) -> None:
        self.clear()
        hero = Card(object_name="hero", margins=(24, 20, 24, 20), spacing=8)
        hero.box.addWidget(label(f"欢迎使用{APP_NAME}", "heroTitle", wrap=True))
        hero.box.addWidget(
            label(
                "不用懂电脑，也不用调参数。点下面的大卡片，选一件你想做的事，剩下的交给我们。",
                "muted",
                wrap=True,
            )
        )
        self.body.addWidget(hero)
        if self._advice:
            self.body.addWidget(PersonalizedAdviceCard(self._advice, simple=True))

        chat_ready = self._available.get("chat", False)
        image_ready = self._available.get("image", False)
        chat_installed = self._has_installed.get("chat", False)
        image_installed = self._has_installed.get("image", False)

        def _chat_action() -> None:
            if chat_ready or chat_installed:
                self.ctx.navigate("workbench", {"task": "chat"})
            else:
                self.ctx.navigate("model_plaza", {"purpose": "text"})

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

        if chat_ready:
            chat_status, chat_action_text = "聊天模型已准备好", "开始聊天"
        elif chat_installed:
            chat_status, chat_action_text = "已找到本机聊天模型，准备一下就能用", "去准备"
        else:
            chat_status, chat_action_text = "还需要下载一个聊天模型", "去下载模型"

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
                title="交给 AI 做事",
                badge_text="Agent 模式",
                tone="blue",
                desc="说一句你想完成什么，AI 自动规划、查缺并先征得你的同意，再一步步完成并交付结果。",
                status="可以一句话安排任务，随时暂停、继续或回滚",
                ready=True,
                action_text="开始安排",
                action=lambda: self.ctx.navigate("agent"),
            ),
            self._task_card(
                title="和 AI 聊天",
                badge_text="聊天",
                tone="blue",
                desc="写文案、问问题、翻译、出主意，像跟朋友聊天一样简单。",
                status=chat_status,
                ready=chat_ready,
                action_text=chat_action_text,
                action=_chat_action,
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
        grid = ResponsiveGrid(cards, max_cols=2, min_col_width=300, spacing=14, col_options=(2, 1))
        self.body.addWidget(grid)

        works_card = Card(margins=(24, 20, 24, 20), spacing=12)
        works_card.box.addWidget(label("我的作品", "h2", wrap=True))
        works_card.box.addWidget(label("看看你生成过的图片、对话和漫剧，也可以清理删掉不要的。", "muted", wrap=True))
        works_btn = make_button("查看我的作品", "secondary")
        works_btn.clicked.connect(lambda: self.ctx.navigate("works"))
        works_card.box.addWidget(works_btn)
        self.body.addWidget(works_card)
        self.body.addWidget(SimpleCommunityCard(self.container, self.ctx))

        tip = Card(flat=True, margins=(16, 12, 16, 12), spacing=4)
        tip_row = QHBoxLayout()
        tip_row.setSpacing(8)
        tip_row.addWidget(
            label(
                "小提示：第一次使用建议先到「模型下载」里下载推荐模型；电脑里已有的模型会自动出现在工作台，可直接查看和切换。",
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
        card = Card(margins=(24, 20, 24, 20), spacing=12)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(badge(badge_text, tone))
        top.addStretch(1)
        card.box.addLayout(top)
        title_label = label(title, "h2", wrap=True)
        title_label.setStyleSheet("font-size: 22px; font-weight: 700;")
        card.box.addWidget(title_label)
        desc_label = label(desc, "muted", wrap=True)
        desc_label.setMinimumHeight(48)
        card.box.addWidget(desc_label)
        card.box.addWidget(label(status, "ok" if ready else "warn", wrap=True))
        card.box.addStretch(1)
        btn = make_button(action_text, "primary" if ready else "secondary")
        btn.setMinimumHeight(38)
        btn.clicked.connect(lambda _=False: action())
        card.box.addWidget(btn)
        return card


class SimpleDownloadsPage(ScrollPage):
    """Purpose-grouped big cards: 下载并使用 / 打开使用, no technical filters."""

    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._token = 0
        self._loaded = False
        self._deployments: list[dict[str, Any]] = []
        self._installed: list[dict[str, Any]] = []
        self._cards: dict[str, dict[str, Any]] = {}
        self._starting: set[str] = set()
        self._notified: set[str] = set()
        self._poll_busy = False
        self._poll = QTimer(self)
        self._poll.setInterval(1600)
        self._poll.timeout.connect(self._poll_deployments)
        self._focus_purpose = ""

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
            return {"payload": payload, "deployments": deps}

        def _ok(data: dict[str, Any]) -> None:
            if token != self._token:
                return
            self._loaded = True
            self._deployments = [d for d in (data.get("deployments") or []) if isinstance(d, dict)]
            self._installed = [m for m in installed if isinstance(m, dict)]
            self._render(data.get("payload") or {})

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.error(f"暂时没能加载模型列表。{friendly_error(message)}", retry=lambda: self.load(quiet=False))

        run_task(_work, on_ok=_ok, on_err=_err)

    def _render(self, payload: dict[str, Any]) -> None:
        self._cards = {}
        self.clear()
        models = [m for m in (payload.get("models") or []) if isinstance(m, dict)]
        # Keep installed local models visible even if they are no longer in the catalog.
        known_ids = {str(m.get("id") or "") for m in models}
        for installed in self._installed:
            raw_uid = str(installed.get("uid") or "")
            if not raw_uid.startswith("managed:"):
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
        self.body.addWidget(intro)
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
            installed_card.box.addWidget(
                label(f"{summary}。全部已安装模型都能在工作台查看和切换。", "muted", wrap=True)
            )
            installed_btn = make_button("去工作台查看和切换", "secondary")
            installed_btn.clicked.connect(lambda: self.ctx.navigate("workbench"))
            installed_card.box.addWidget(installed_btn)
            self.body.addWidget(installed_card)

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
        category = str(model.get("category") or "text")
        task = "image" if category == "image" else "chat"
        self.ctx.navigate("workbench", {"model_uid": f"managed:{model_id}", "task": task})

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

    def _poll_deployments(self) -> None:
        if self._poll_busy or self.container is None:
            return
        self._poll_busy = True

        def _ok(deps: Any) -> None:
            self._poll_busy = False
            self._deployments = [d for d in (deps or []) if isinstance(d, dict)]
            self._refresh_cards()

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
            label("本地 AI 一键部署与创作工具：聊天、画图、AI 漫剧，都能在这里完成。", "muted", wrap=True)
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
