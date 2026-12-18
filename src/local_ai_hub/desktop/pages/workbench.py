"""Unified model workbench: minimal basic mode + advanced switches, chat & image generation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..widgets import (
    Card,
    RUNTIME_LABEL,
    ScrollPage,
    WORKBENCH_LABEL,
    badge,
    card_title,
    clear_layout,
    fmt_elapsed,
    fmt_time,
    label,
    make_button,
    status_meta,
)
from ..workers import run_task


class WorkbenchPage(ScrollPage):
    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._token = 0
        self._hist_token = 0
        self._loaded = False
        self._models: list[dict[str, Any]] = []
        self._features: dict[str, Any] = {}
        self._mode = "simple"
        self._selected_uid = ""
        self._selected: dict[str, Any] | None = None
        self._busy = False
        self._comfy: dict[str, Any] = {}
        self._comfy_busy = False
        self._comfy_badge: Any = None
        self._comfy_note: Any = None
        self._comfy_detail: Any = None
        self._comfy_enter_btn: Any = None
        self._comfy_folder_btn: Any = None
        self._comfy_config_btn: Any = None

        # chat state
        self._chat_messages: list[dict[str, Any]] = []
        self._pending: str | None = None

        # image state
        self._latest_images: list[dict[str, Any]] = []
        self._history: list[dict[str, Any]] = []

        # widget refs (recreated on render)
        self._model_combo: QComboBox | None = None
        self._chat_input: QPlainTextEdit | None = None
        self._chat_send = None
        self._chat_temperature: QDoubleSpinBox | None = None
        self._chat_max_tokens: QSpinBox | None = None
        self._chat_system: QLineEdit | None = None
        self._chat_slot: QVBoxLayout | None = None
        self._image_prompt: QPlainTextEdit | None = None
        self._image_negative: QPlainTextEdit | None = None
        self._image_width: QSpinBox | None = None
        self._image_height: QSpinBox | None = None
        self._image_steps: QSpinBox | None = None
        self._image_cfg: QDoubleSpinBox | None = None
        self._image_seed: QSpinBox | None = None
        self._image_sampler: QLineEdit | None = None
        self._image_scheduler: QLineEdit | None = None
        self._image_send = None
        self._image_result_card: Card | None = None
        self._image_result_slot: QVBoxLayout | None = None
        self._history_slot: QVBoxLayout | None = None

        self.installEventFilter(self)

    # ------------------------------------------------------------------ lifecycle
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self._load(quiet=self._loaded)

    def reload(self, quiet: bool = True) -> None:
        self._load(quiet=quiet)

    def on_settings_changed(self) -> None:
        if self._loaded and not self._busy and self.isVisible():
            self._load(quiet=True)

    def _advanced_on(self) -> bool:
        return bool(self._features.get("custom_generation_params"))

    def _load(self, quiet: bool = False) -> None:
        self._token += 1
        token = self._token
        if not quiet:
            self.loading("正在读取工作台模型…")

        def _work() -> dict[str, Any]:
            return {
                "models": self.container.workbench.list_models(),
                "features": self.container.settings.effective_features(),
                "mode": self.container.settings.get().get("mode") or "simple",
                "comfyui": self.container.workbench.comfyui_status(),
            }

        def _ok(data: Any) -> None:
            if token != self._token:
                return
            self._loaded = True
            self._models = data.get("models") or []
            self._features = data.get("features") or {}
            self._mode = str(data.get("mode") or "simple")
            self._comfy = data.get("comfyui") or {}
            uids = [str(m.get("uid")) for m in self._models]
            if self._selected_uid not in uids:
                supported = [m for m in self._models if m.get("supported")]
                pick = supported[0] if supported else (self._models[0] if self._models else None)
                self._selected_uid = str(pick.get("uid")) if pick else ""
                self._chat_messages = []
                self._latest_images = []
                self._history = []
            self._selected = next((m for m in self._models if str(m.get("uid")) == self._selected_uid), None)
            self._render_all()
            if self._selected_uid:
                self._load_history()

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.error(message, retry=lambda: self._load(quiet=False))

        run_task(_work, on_ok=_ok, on_err=_err)

    def _load_history(self) -> None:
        uid = self._selected_uid
        if not uid:
            return
        self._hist_token += 1
        token = self._hist_token

        def _ok(rows: Any) -> None:
            if token != self._hist_token or uid != self._selected_uid:
                return
            self._history = rows if isinstance(rows, list) else []
            self._render_history()

        run_task(lambda: self.container.workbench.history(limit=20, model_uid=uid), on_ok=_ok)

    # ------------------------------------------------------------------ render
    def _render_all(self) -> None:
        self.clear()
        self._model_combo = None
        self._chat_input = None
        self._chat_send = None
        self._chat_temperature = None
        self._chat_max_tokens = None
        self._chat_system = None
        self._chat_slot = None
        self._image_prompt = None
        self._image_negative = None
        self._image_width = None
        self._image_height = None
        self._image_steps = None
        self._image_cfg = None
        self._image_seed = None
        self._image_sampler = None
        self._image_scheduler = None
        self._image_send = None
        self._image_result_card = None
        self._image_result_slot = None
        self._history_slot = None
        self._comfy_badge = None
        self._comfy_note = None
        self._comfy_detail = None
        self._comfy_enter_btn = None
        self._comfy_folder_btn = None
        self._comfy_config_btn = None

        self.body.addWidget(self._selector_card())
        self.body.addWidget(self._comfyui_card())
        if not self._models or self._selected is None:
            self.empty(
                "还没有可用的本地模型",
                "先在「模型广场」一键部署模型，或在「模型库」扫描接入已安装的第三方模型；"
                "如需直接用 ComfyUI 工作流做 AI 漫剧，点击上方「AI 漫剧创作」卡片即可进入。",
            )
            self.add_stretch()
            return

        model = self._selected
        wtype = str(model.get("workbench_type") or "chat")
        if not model.get("supported"):
            self.body.addWidget(self._unavailable_card(model))
            self.add_stretch()
            return

        if wtype == "chat":
            self.body.addWidget(self._chat_form(model))
        elif wtype == "image":
            self.body.addWidget(self._image_form(model))
            self._image_result_card = self._build_image_result_card()
            self.body.addWidget(self._image_result_card)

        self.body.addWidget(self._history_card())
        self.add_stretch()

        if wtype == "chat":
            self._render_chat_messages()
        elif wtype == "image":
            self._render_images_into_slot()
        self._render_history()

    def _selector_card(self) -> Card:
        card = Card()
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("统一工作台", "h2"))
        top.addWidget(badge("简单模式" if self._mode == "simple" else "复杂模式", "green" if self._mode == "simple" else "blue"))
        top.addStretch(1)
        reload_btn = make_button("刷新模型", "secondary", size="sm", icon_name="refresh")
        reload_btn.clicked.connect(lambda: self._load(quiet=True))
        top.addWidget(reload_btn)
        card.layout.addLayout(top)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label("模型", "muted"))
        combo = QComboBox()
        self._model_combo = combo
        for idx, m in enumerate(self._models):
            text = f"{m.get('name') or m.get('uid')} · {WORKBENCH_LABEL.get(str(m.get('workbench_type')), m.get('workbench_type'))} · {RUNTIME_LABEL.get(str(m.get('runtime')), m.get('runtime') or '—')}"
            if not m.get("supported"):
                text += "（未就绪）"
            combo.addItem(text, str(m.get("uid")))
            if str(m.get("uid")) == self._selected_uid:
                combo.setCurrentIndex(idx)
        combo.setEnabled(not self._busy)
        combo.currentIndexChanged.connect(self._model_changed)
        row.addWidget(combo, 1)
        if self._selected is not None:
            if self._selected.get("supported"):
                row.addWidget(badge("可用", "green"))
            else:
                row.addWidget(badge("暂不可用", "amber"))
        card.layout.addLayout(row)

        model = self._selected or {}
        if not self._models:
            card.layout.addWidget(
                label(
                    "暂无可用模型。请先到「模型广场」一键部署，或在「模型库」中扫描并启动本机已有模型，然后点击「刷新模型」。",
                    "warn",
                    wrap=True,
                )
            )
        elif model.get("supported"):
            hint = "基础模式只保留最常用的输入；在左下角或「模式与开关」中切换复杂模式并开启「自定义生成参数」可解锁高级参数。"
            if self._mode == "complex" and not self._advanced_on():
                hint = "当前为复杂模式，但「自定义生成参数」开关未开启；在「模式与开关」中开启后可使用高级参数。"
            card.layout.addWidget(label(hint, "small", wrap=True))
        else:
            card.layout.addWidget(label(str(model.get("reason") or "该模型暂不支持在工作台中使用。"), "warn", wrap=True))
        return card

    # ------------------------------------------------------------------ comfyui / comic creation
    def _comfy_state_parts(self) -> tuple[str, str, str, str, str]:
        st = self._comfy or {}
        running = bool(st.get("running"))
        installed = bool(st.get("installed"))
        missing = bool(st.get("configured_missing"))
        count = int(st.get("workflow_count") or 0)
        if running:
            state, tone = "运行中", "green"
            note = "ComfyUI 正在运行，点击右侧按钮即可直接进入漫剧创作界面。"
        elif installed:
            state, tone = "已安装 · 未启动", "amber"
            note = "已检测到本机 ComfyUI（未启动）。点击右侧按钮会自动启动并打开创作界面，首次加载约需 1–3 分钟。"
        elif missing:
            state, tone = "目录无效", "red"
            note = (
                f"设置的 ComfyUI 目录无效：{st.get('configured_dir') or '—'}。"
                "请到「模式与开关 → 工作台配置」修正，目录需包含 main.py 与 models 文件夹。"
            )
        else:
            state, tone = "未检测到", "amber"
            note = (
                "未检测到本机 ComfyUI。可在「模式与开关 → 工作台配置」填写 ComfyUI 目录（包含 main.py 的文件夹），"
                "或到「模型广场」一键部署图像/视频模型。"
            )
        parts: list[str] = []
        if st.get("root"):
            parts.append(f"目录：{st['root']}")
        if st.get("endpoint"):
            parts.append(f"地址：{st['endpoint']}")
        if st.get("workflows_dir"):
            parts.append(f"已发现 {count} 个漫剧工作流" if count else "工作流目录为空")
        elif running:
            parts.append("已连接外部 ComfyUI 服务")
        detail = " · ".join(parts) or "等待检测本机 ComfyUI…"
        btn_text = "启动并进入 ComfyUI" if (installed and not running) else "进入 ComfyUI 漫剧创作"
        return state, tone, note, detail, btn_text

    def _comfyui_card(self) -> Card:
        state, tone, note, detail, btn_text = self._comfy_state_parts()
        st = self._comfy or {}
        card = Card(object_name="modeCard", margins=(16, 12, 16, 12), spacing=6)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("AI 漫剧创作", "h2"))
        top.addWidget(badge("ComfyUI 工作流", "blue"))
        top.addStretch(1)
        reload_btn = make_button("重新检测", "ghost", size="xs", icon_name="refresh")
        reload_btn.clicked.connect(self._refresh_comfy_status)
        top.addWidget(reload_btn)
        status_badge = badge(state, tone)
        self._comfy_badge = status_badge
        top.addWidget(status_badge)
        card.layout.addLayout(top)

        card.layout.addWidget(
            label(
                "用本机 ComfyUI 工作流完成角色资产、首帧出图与漫剧镜头生成：自动启动服务并打开创作界面，"
                "进入后在左侧「工作流」加载已保存的漫剧工作流。",
                "muted",
                wrap=True,
            )
        )
        note_label = label(note, "small", wrap=True)
        self._comfy_note = note_label
        card.layout.addWidget(note_label)
        detail_label = label(detail, "small", wrap=True, selectable=True)
        self._comfy_detail = detail_label
        card.layout.addWidget(detail_label)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions.addStretch(1)
        folder_btn = make_button("打开工作流目录", "secondary", size="sm", icon_name="folder")
        folder_btn.clicked.connect(self._open_comfy_workflows)
        folder_btn.setVisible(bool(st.get("workflows_dir")))
        folder_btn.setEnabled(bool(st.get("workflows_dir")))
        self._comfy_folder_btn = folder_btn
        actions.addWidget(folder_btn)
        config_btn = make_button("配置目录", "ghost", size="sm")
        config_btn.clicked.connect(lambda: self.ctx.navigate("runtime_settings"))
        config_btn.setVisible(not bool(st.get("installed")) or bool(st.get("configured_missing")))
        self._comfy_config_btn = config_btn
        actions.addWidget(config_btn)
        enter_btn = make_button(btn_text, "primary", size="sm", icon_name="play" if "启动" in btn_text else "external")
        enter_btn.setEnabled(not self._comfy_busy)
        enter_btn.clicked.connect(self._enter_comfyui)
        self._comfy_enter_btn = enter_btn
        actions.addWidget(enter_btn)
        card.layout.addLayout(actions)
        return card

    def _update_comfy_card(self) -> None:
        state, tone, note, detail, btn_text = self._comfy_state_parts()
        st = self._comfy or {}
        if self._comfy_badge is not None:
            self._comfy_badge.set_state(state, tone)
        if self._comfy_note is not None:
            self._comfy_note.setText(note)
        if self._comfy_detail is not None:
            self._comfy_detail.setText(detail)
        if self._comfy_folder_btn is not None:
            has_dir = bool(st.get("workflows_dir"))
            self._comfy_folder_btn.setVisible(has_dir)
            self._comfy_folder_btn.setEnabled(has_dir)
        if self._comfy_config_btn is not None:
            self._comfy_config_btn.setVisible(not bool(st.get("installed")) or bool(st.get("configured_missing")))
        if self._comfy_enter_btn is not None:
            self._comfy_enter_btn.setEnabled(not self._comfy_busy)
            self._comfy_enter_btn.setText("正在启动 ComfyUI…" if self._comfy_busy else btn_text)

    def _set_comfy_busy(self, busy: bool) -> None:
        if self._comfy_enter_btn is None:
            return
        btn_text = self._comfy_state_parts()[4]
        self._comfy_enter_btn.setEnabled(not busy)
        self._comfy_enter_btn.setText("正在启动 ComfyUI…" if busy else btn_text)

    def _refresh_comfy_status(self) -> None:
        if self._comfy_busy:
            return
        self._comfy_busy = True
        self._set_comfy_busy(True)

        def _ok(data: Any) -> None:
            self._comfy_busy = False
            self._comfy = data if isinstance(data, dict) else {}
            self._set_comfy_busy(False)
            self._update_comfy_card()
            self.ctx.toast("已重新检测 ComfyUI", "info", 1400)

        def _err(message: str) -> None:
            self._comfy_busy = False
            self._set_comfy_busy(False)
            self.ctx.toast(f"检测 ComfyUI 失败：{message}", "error", 3600)

        run_task(self.container.workbench.comfyui_status, on_ok=_ok, on_err=_err)

    def _enter_comfyui(self) -> None:
        if self._comfy_busy:
            return
        self._comfy_busy = True
        self._set_comfy_busy(True)
        if not (self._comfy or {}).get("running"):
            self.ctx.toast("正在启动 ComfyUI，首次加载可能需要 1–3 分钟…", "info", 5200)

        def _ok(result: Any) -> None:
            self._comfy_busy = False
            data = result if isinstance(result, dict) else {}
            self._comfy = {**self._comfy, **data}
            self._set_comfy_busy(False)
            self._update_comfy_card()
            url = str(data.get("url") or data.get("endpoint") or "")
            if not url:
                self.ctx.toast("ComfyUI 未返回访问地址", "error", 3600)
                return
            opened = QDesktopServices.openUrl(QUrl(url))
            if opened:
                msg = "ComfyUI 已启动，正在打开漫剧创作界面" if data.get("started") else "正在打开 ComfyUI 漫剧创作界面"
                self.ctx.toast(msg, "success", 3200)
            else:
                self.ctx.toast(f"请手动在浏览器打开：{url}", "warn", 5000)

        def _err(message: str) -> None:
            self._comfy_busy = False
            self._set_comfy_busy(False)
            self.ctx.toast(f"进入 ComfyUI 失败：{message}", "error", 5200)

        run_task(lambda: self.container.workbench.enter_comfyui(), on_ok=_ok, on_err=_err)

    def _open_comfy_workflows(self) -> None:
        directory = str((self._comfy or {}).get("workflows_dir") or "")
        if not directory:
            self.ctx.toast("尚未发现 ComfyUI 工作流目录", "warn", 2600)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(directory))

    def _model_changed(self, idx: int) -> None:
        if self._model_combo is None:
            return
        uid = str(self._model_combo.itemData(idx) or "")
        if not uid or uid == self._selected_uid:
            return
        if self._busy:
            self._model_combo.blockSignals(True)
            for i in range(self._model_combo.count()):
                if str(self._model_combo.itemData(i) or "") == self._selected_uid:
                    self._model_combo.setCurrentIndex(i)
                    break
            self._model_combo.blockSignals(False)
            self.ctx.toast("当前有生成任务进行中，请等待完成后再切换模型", "warn", 2200)
            return
        self._selected_uid = uid
        self._selected = next((m for m in self._models if str(m.get("uid")) == uid), None)
        self._chat_messages = []
        self._pending = None
        self._latest_images = []
        self._history = []
        self._render_all()
        self._load_history()

    def _unavailable_card(self, model: dict[str, Any]) -> Card:
        wtype = str(model.get("workbench_type") or "chat")
        card = Card()
        right = badge("暂不可用", "amber")
        card.layout.addWidget(card_title("工作台暂不可用", right))
        card.layout.addWidget(label(str(model.get("reason") or "该模型暂不支持在工作台中使用。"), "warn", wrap=True))
        card.layout.addWidget(label("如何启用", "h3"))
        tips = {
            "chat": [
                "通过「模型广场」或「四档位方案」一键部署 Ollama 文本模型；",
                "或在「模型库」中启动模型，确认状态为「运行中」后点击「刷新模型」。",
            ],
            "image": [
                "在 ComfyUI 中加载位于 checkpoints 目录的 checkpoint 模型；",
                "或通过「模型广场」一键部署图像模型（自动配置 checkpoint 与默认工作流），再回到此处刷新。",
            ],
            "video": [
                "视频模型（如 Wan2.x / AnimateDiff）已支持统一接入、部署与启停管理；",
                "对应的 ComfyUI 视频工作流生成界面将在后续版本开放，当前请在 ComfyUI 中运行视频工作流。",
            ],
            "3d": [
                "3D 模型（如 TRELLIS / Hunyuan3D）已支持目录推荐、接入与启停管理；",
                "3D 推理需要模型专属脚本与更高显存，生成界面将在后续版本开放。",
            ],
        }
        for tip in tips.get(wtype, ["请确认模型已正确部署并启动后重试。"]):
            card.layout.addWidget(label(f"· {tip}", "muted", wrap=True))
        card.layout.addWidget(label(f"模型状态：{model.get('status') or '—'} · 运行时：{RUNTIME_LABEL.get(str(model.get('runtime') or ''), model.get('runtime') or '—')}", "small"))
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addStretch(1)
        if wtype in {"image", "video", "3d"}:
            st = self._comfy or {}
            comfy_text = "启动并进入 ComfyUI 创作" if (st.get("installed") and not st.get("running")) else "进入 ComfyUI 创作"
            comfy_btn = make_button(comfy_text, "primary", size="sm", icon_name="external")
            comfy_btn.clicked.connect(self._enter_comfyui)
            row.addWidget(comfy_btn)
        lib_btn = make_button("前往模型库", "secondary", size="sm")
        lib_btn.clicked.connect(lambda: self.ctx.navigate("models"))
        row.addWidget(lib_btn)
        rec_btn = make_button("查看四档位方案", "ghost", size="sm")
        rec_btn.clicked.connect(lambda: self.ctx.navigate("tiers"))
        row.addWidget(rec_btn)
        card.layout.addLayout(row)
        return card

    # ------------------------------------------------------------------ chat
    def _chat_form(self, model: dict[str, Any]) -> Card:
        defaults = model.get("defaults") or {}
        card = Card()
        clear_btn = make_button("清空对话", "ghost", size="sm")
        clear_btn.clicked.connect(self._clear_chat)
        card.layout.addWidget(card_title("文本对话", clear_btn))

        conv = QWidget()
        self._chat_slot = QVBoxLayout(conv)
        self._chat_slot.setContentsMargins(0, 0, 0, 0)
        self._chat_slot.setSpacing(8)
        card.layout.addWidget(conv)

        self._chat_input = QPlainTextEdit()
        self._chat_input.setPlaceholderText("输入问题，Ctrl + Enter 发送…")
        self._chat_input.setFixedHeight(86)
        self._chat_input.installEventFilter(self)
        card.layout.addWidget(self._chat_input)

        if self._advanced_on():
            adv = QWidget()
            grid = QGridLayout(adv)
            grid.setContentsMargins(0, 2, 0, 0)
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(6)
            grid.addWidget(label("温度", "small"), 0, 0)
            temp = QDoubleSpinBox()
            temp.setRange(0.0, 2.0)
            temp.setDecimals(2)
            temp.setSingleStep(0.1)
            temp.setValue(float(defaults.get("temperature", 0.7)))
            temp.setFixedWidth(90)
            self._chat_temperature = temp
            grid.addWidget(temp, 0, 1)
            grid.addWidget(label("最大生成长度", "small"), 0, 2)
            max_tokens = QSpinBox()
            max_tokens.setRange(16, 8192)
            max_tokens.setSingleStep(64)
            max_tokens.setValue(int(defaults.get("max_tokens", 1024)))
            max_tokens.setFixedWidth(100)
            self._chat_max_tokens = max_tokens
            grid.addWidget(max_tokens, 0, 3)
            grid.addWidget(label("系统提示词", "small"), 1, 0)
            system = QLineEdit()
            system.setPlaceholderText("可选：设定模型角色与回答风格")
            system.setText(str(defaults.get("system_prompt") or ""))
            self._chat_system = system
            grid.addWidget(system, 1, 1, 1, 3)
            grid.setColumnStretch(1, 1)
            grid.setColumnStretch(3, 1)
            card.layout.addWidget(adv)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        bottom.addWidget(label("Ctrl + Enter 发送", "small"))
        bottom.addStretch(1)
        send = make_button("发送", "primary", size="sm", icon_name="play")
        send.clicked.connect(self._send_chat)
        self._chat_send = send
        bottom.addWidget(send)
        card.layout.addLayout(bottom)
        return card

    def _render_chat_messages(self) -> None:
        if self._chat_slot is None:
            return
        clear_layout(self._chat_slot)
        if not self._chat_messages and not self._pending:
            self._chat_slot.addWidget(label("在下方输入内容开始对话，支持多轮上下文。", "muted", wrap=True))
            return
        for msg in self._chat_messages:
            self._chat_slot.addWidget(self._bubble(str(msg.get("role") or "user"), str(msg.get("content") or ""), msg.get("meta")))
        if self._pending:
            self._chat_slot.addWidget(self._bubble("user", self._pending))
            self._chat_slot.addWidget(self._bubble("assistant", "正在思考…", None, pending=True))
        QTimer.singleShot(30, self._scroll_bottom)

    def _bubble(self, role: str, text: str, meta: str | None = None, pending: bool = False) -> QWidget:
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        user = role == "user"
        bubble = Card(flat=True, margins=(12, 9, 12, 9), spacing=4)
        bubble.setMaximumWidth(760)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(badge("我" if user else "助手", "blue" if user else "green"))
        if meta:
            top.addWidget(label(meta, "small"))
        top.addStretch(1)
        bubble.layout.addLayout(top)
        body = label(text, "muted" if pending else None, wrap=True, selectable=not pending)
        bubble.layout.addWidget(body)
        if user:
            row.addStretch(1)
            row.addWidget(bubble, 4)
        else:
            row.addWidget(bubble, 4)
            row.addStretch(1)
        return holder

    def _scroll_bottom(self) -> None:
        sb = self.scroll.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _clear_chat(self) -> None:
        if self._busy:
            self.ctx.toast("正在生成中，请稍候", "info", 1500)
            return
        self._chat_messages = []
        self._pending = None
        self._render_chat_messages()

    def _set_chat_busy(self, busy: bool) -> None:
        if self._chat_send is not None:
            self._chat_send.setEnabled(not busy)
            self._chat_send.setText("等待回复…" if busy else "发送")
        if self._model_combo is not None:
            self._model_combo.setEnabled(not busy)

    def _send_chat(self) -> None:
        if self._busy or self._selected is None or not self._selected.get("supported"):
            return
        if self._chat_input is None:
            return
        prompt = self._chat_input.toPlainText().strip()
        if not prompt:
            self.ctx.toast("请输入对话内容", "warn", 1600)
            return
        uid = self._selected_uid
        defaults = self._selected.get("defaults") or {}
        messages: list[dict[str, str]] = []
        system_text = self._chat_system.text().strip() if self._chat_system is not None else ""
        if not system_text and self._mode == "complex" and not self._advanced_on():
            system_text = str(defaults.get("system_prompt") or "")
        if system_text:
            messages.append({"role": "system", "content": system_text})
        for msg in self._chat_messages:
            if msg.get("role") in {"user", "assistant"} and msg.get("content"):
                messages.append({"role": str(msg["role"]), "content": str(msg["content"])})
        messages.append({"role": "user", "content": prompt})

        payload: dict[str, Any] = {"type": "chat", "messages": messages}
        if self._chat_temperature is not None:
            payload["temperature"] = float(self._chat_temperature.value())
        elif defaults.get("temperature") is not None:
            payload["temperature"] = defaults.get("temperature")
        if self._chat_max_tokens is not None:
            payload["max_tokens"] = int(self._chat_max_tokens.value())
        elif defaults.get("max_tokens") is not None:
            payload["max_tokens"] = defaults.get("max_tokens")

        self._busy = True
        self._pending = prompt
        self._chat_input.clear()
        self._set_chat_busy(True)
        self._render_chat_messages()

        def _ok(result: Any) -> None:
            self._busy = False
            if uid == self._selected_uid:
                text = str(result.get("text") or "") if isinstance(result, dict) else str(result)
                metrics = (result.get("metrics") or {}) if isinstance(result, dict) else {}
                meta_bits = []
                if metrics.get("eval_count"):
                    meta_bits.append(f"{metrics.get('eval_count')} tokens")
                if metrics.get("total_duration_ms"):
                    meta_bits.append(fmt_elapsed(metrics.get("total_duration_ms")))
                self._chat_messages.append({"role": "user", "content": prompt})
                self._chat_messages.append({"role": "assistant", "content": text, "meta": " · ".join(meta_bits) or None})
                self._pending = None
                self._set_chat_busy(False)
                self._render_chat_messages()
            self._load_history()

        def _err(message: str) -> None:
            self._busy = False
            self._pending = None
            self._set_chat_busy(False)
            if uid == self._selected_uid:
                if self._chat_input is not None and not self._chat_input.toPlainText().strip():
                    self._chat_input.setPlainText(prompt)
                self._render_chat_messages()
            self.ctx.toast(f"生成失败：{message}", "error", 4200)
            self._load_history()

        run_task(lambda: self.container.workbench.run(uid, payload), on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ image
    def _image_form(self, model: dict[str, Any]) -> Card:
        defaults = model.get("defaults") or {}
        card = Card()
        card.layout.addWidget(card_title("图像生成"))
        card.layout.addWidget(label("提示词", "h3"))
        prompt = QPlainTextEdit()
        prompt.setPlaceholderText("描述画面主体、风格、光线与构图，例如：雨后的霓虹街道，赛博朋克电影感，35mm 镜头")
        prompt.setFixedHeight(78)
        self._image_prompt = prompt
        card.layout.addWidget(prompt)

        if self._advanced_on():
            card.layout.addWidget(label("反向提示词", "small"))
            neg = QPlainTextEdit()
            neg.setPlaceholderText("可选：不希望出现的元素，如低质量、模糊、多余手指")
            neg.setFixedHeight(48)
            neg.setPlainText(str(defaults.get("negative_prompt") or ""))
            self._image_negative = neg
            card.layout.addWidget(neg)

            grid = QGridLayout()
            grid.setHorizontalSpacing(8)
            grid.setVerticalSpacing(6)
            w = QSpinBox()
            w.setRange(64, 4096)
            w.setSingleStep(64)
            w.setValue(int(defaults.get("width", 1024)))
            h = QSpinBox()
            h.setRange(64, 4096)
            h.setSingleStep(64)
            h.setValue(int(defaults.get("height", 1024)))
            steps = QSpinBox()
            steps.setRange(1, 150)
            steps.setValue(int(defaults.get("steps", 25)))
            cfg = QDoubleSpinBox()
            cfg.setRange(0.0, 30.0)
            cfg.setSingleStep(0.5)
            cfg.setDecimals(1)
            cfg.setValue(float(defaults.get("cfg", 7.0)))
            seed = QSpinBox()
            seed.setRange(-1, 2147483647)
            seed.setSpecialValueText("随机(-1)")
            seed.setValue(int(defaults.get("seed", -1)))
            sampler = QLineEdit(str(defaults.get("sampler") or "dpmpp_2m"))
            scheduler = QLineEdit(str(defaults.get("scheduler") or "karras"))
            self._image_width, self._image_height = w, h
            self._image_steps, self._image_cfg, self._image_seed = steps, cfg, seed
            self._image_sampler, self._image_scheduler = sampler, scheduler

            grid.addWidget(label("宽度", "small"), 0, 0)
            grid.addWidget(w, 0, 1)
            grid.addWidget(label("高度", "small"), 0, 2)
            grid.addWidget(h, 0, 3)
            grid.addWidget(label("步数", "small"), 0, 4)
            grid.addWidget(steps, 0, 5)
            grid.addWidget(label("CFG", "small"), 0, 6)
            grid.addWidget(cfg, 0, 7)
            grid.addWidget(label("随机种子", "small"), 1, 0)
            grid.addWidget(seed, 1, 1)
            grid.addWidget(label("采样器", "small"), 1, 2)
            grid.addWidget(sampler, 1, 3)
            grid.addWidget(label("调度器", "small"), 1, 4)
            grid.addWidget(scheduler, 1, 5)
            grid.addWidget(label("尺寸须为 8 的倍数，最大 4096", "small"), 1, 6, 1, 2)
            for col in (1, 3, 5, 7):
                grid.setColumnStretch(col, 1)
            card.layout.addLayout(grid)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        bottom.addWidget(label("生成耗时取决于模型与显卡，通常几十秒到数分钟。", "small"))
        bottom.addStretch(1)
        send = make_button("开始生成", "primary", size="sm", icon_name="play")
        send.clicked.connect(self._send_image)
        self._image_send = send
        bottom.addWidget(send)
        card.layout.addLayout(bottom)
        return card

    def _build_image_result_card(self) -> Card:
        card = Card()
        card.layout.addWidget(card_title("生成结果"))
        holder = QWidget()
        slot = QVBoxLayout(holder)
        slot.setContentsMargins(0, 0, 0, 0)
        slot.setSpacing(8)
        self._image_result_slot = slot
        card.layout.addWidget(holder)
        return card

    def _render_images_into_slot(self) -> None:
        if self._image_result_slot is None:
            return
        clear_layout(self._image_result_slot)
        if not self._latest_images:
            self._image_result_slot.addWidget(label("生成的图片会显示在这里；最近生成记录可在下方历史中查看。", "muted", wrap=True))
            return
        out_dir = Path(self.container.paths.outputs_dir) / "workbench"
        for img in self._latest_images:
            filename = str(img.get("filename") or "")
            path = out_dir / filename
            pix = QPixmap(str(path))
            if pix.isNull():
                self._image_result_slot.addWidget(label(f"无法加载图片：{path}", "warn", wrap=True, selectable=True))
                continue
            shown = pix.scaledToWidth(min(560, pix.width()), Qt.TransformationMode.SmoothTransformation)
            pic = label()
            pic.setPixmap(shown)
            pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._image_result_slot.addWidget(pic)
            info = f"{filename} · {img.get('width')}×{img.get('height')} · seed {img.get('seed')}"
            self._image_result_slot.addWidget(label(info, "small", selectable=True))

    def _set_image_busy(self, busy: bool) -> None:
        if self._image_send is not None:
            self._image_send.setEnabled(not busy)
            self._image_send.setText("生成中…" if busy else "开始生成")
        if self._model_combo is not None:
            self._model_combo.setEnabled(not busy)

    def _send_image(self) -> None:
        if self._busy or self._selected is None or not self._selected.get("supported"):
            return
        if self._image_prompt is None:
            return
        prompt = self._image_prompt.toPlainText().strip()
        if not prompt:
            self.ctx.toast("请输入图像描述", "warn", 1600)
            return
        uid = self._selected_uid
        payload: dict[str, Any] = {"type": "image", "prompt": prompt}
        if self._image_negative is not None:
            payload["negative_prompt"] = self._image_negative.toPlainText().strip()
        if self._image_width is not None:
            payload["width"] = int(self._image_width.value())
            payload["height"] = int(self._image_height.value())
        if self._image_steps is not None:
            payload["steps"] = int(self._image_steps.value())
        if self._image_cfg is not None:
            payload["cfg"] = float(self._image_cfg.value())
        if self._image_seed is not None:
            payload["seed"] = int(self._image_seed.value())
        if self._image_sampler is not None:
            payload["sampler"] = self._image_sampler.text().strip() or "dpmpp_2m"
        if self._image_scheduler is not None:
            payload["scheduler"] = self._image_scheduler.text().strip() or "karras"

        self._busy = True
        self._set_image_busy(True)

        def _ok(result: Any) -> None:
            self._busy = False
            if uid == self._selected_uid:
                images = (result.get("images") or []) if isinstance(result, dict) else []
                self._latest_images = images
                self._set_image_busy(False)
                self._render_all()
                self.ctx.toast("图像生成完成", "success", 2200)
                if self._image_result_card is not None:
                    QTimer.singleShot(80, lambda: self.scroll.ensureWidgetVisible(self._image_result_card))
            self._load_history()

        def _err(message: str) -> None:
            self._busy = False
            self._set_image_busy(False)
            self.ctx.toast(f"生成失败：{message}", "error", 4400)
            self._load_history()

        run_task(lambda: self.container.workbench.run(uid, payload), on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ history
    def _history_card(self) -> Card:
        card = Card()
        card.layout.addWidget(card_title("最近生成记录"))
        holder = QWidget()
        self._history_slot = QVBoxLayout(holder)
        self._history_slot.setContentsMargins(0, 0, 0, 0)
        self._history_slot.setSpacing(6)
        card.layout.addWidget(holder)
        return card

    def _render_history(self) -> None:
        if self._history_slot is None:
            return
        clear_layout(self._history_slot)
        if not self._history:
            self._history_slot.addWidget(label("该模型还没有生成记录。", "muted"))
            return
        for rec in self._history[:12]:
            kind = str(rec.get("kind") or "")
            status = str(rec.get("status") or "")
            st_label, st_tone = status_meta(status)
            row = QHBoxLayout()
            row.setSpacing(6)
            row.addWidget(badge({"chat": "对话", "image": "图像", "video": "视频", "3d": "3D"}.get(kind, kind or "生成"), "blue" if kind == "chat" else "green"))
            row.addWidget(badge(st_label, st_tone))
            prompt = str(rec.get("prompt") or "")
            snippet = prompt if len(prompt) <= 70 else prompt[:70] + "…"
            row.addWidget(label(snippet or "（无提示词）", "muted"), 1)
            if rec.get("error"):
                row.addWidget(badge("有错误信息", "red"))
            row.addWidget(label(fmt_time(rec.get("created_at")), "small"))
            images = ((rec.get("output") or {}).get("images") or []) if isinstance(rec.get("output"), dict) else []
            if images and kind == "image":
                view_btn = make_button("查看", "ghost", size="sm")
                view_btn.clicked.connect(lambda _=False, rec=rec: self._view_history_images(rec))
                row.addWidget(view_btn)
            self._history_slot.addLayout(row)

    def _view_history_images(self, rec: dict[str, Any]) -> None:
        output = rec.get("output") or {}
        images = output.get("images") if isinstance(output, dict) else None
        if not images:
            return
        self._latest_images = list(images)
        if self._image_result_slot is not None:
            self._render_images_into_slot()
            if self._image_result_card is not None:
                QTimer.singleShot(30, lambda: self.scroll.ensureWidgetVisible(self._image_result_card))

    # ------------------------------------------------------------------ events
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.KeyPress and obj is self._chat_input:
            key = event.key()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                self._send_chat()
                return True
        return super().eventFilter(obj, event)