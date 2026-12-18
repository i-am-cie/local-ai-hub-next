"""Intelligent assistant page: natural-language control over the whole platform."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..widgets import (
    Card,
    ScrollPage,
    badge,
    card_title,
    clear_layout,
    fmt_elapsed,
    label,
    make_button,
    pill_button,
)
from ..workers import run_task

QUICK_PROMPTS = [
    "检查当前硬件并给出推荐部署方案",
    "列出已安装的模型和运行状态",
    "扫描本机第三方模型并告诉我发现了什么",
    "把工作台切换到复杂模式",
]


class AssistantPage(ScrollPage):
    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._token = 0
        self._loaded = False
        self._status: dict[str, Any] = {}
        self._mode = "simple"
        self._busy = False
        self._pending: str | None = None
        self._messages: list[dict[str, Any]] = []

        self._chat_input: QPlainTextEdit | None = None
        self._send_btn = None
        self._msg_slot: QVBoxLayout | None = None
        self._model_combo: QComboBox | None = None

    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self._load(quiet=self._loaded)

    def reload(self, quiet: bool = True) -> None:
        self._load(quiet=quiet)

    def on_settings_changed(self) -> None:
        if self._loaded and not self._busy and self.isVisible():
            self._load(quiet=True)

    def _load(self, quiet: bool = False) -> None:
        self._token += 1
        token = self._token
        if not quiet:
            self.loading("正在检查智能管家状态…")

        def _work() -> dict[str, Any]:
            return {
                "status": self.container.assistant.status(),
                "mode": self.container.settings.get().get("mode") or "simple",
            }

        def _ok(data: Any) -> None:
            if token != self._token:
                return
            self._loaded = True
            self._status = data.get("status") or {}
            self._mode = str(data.get("mode") or "simple")
            self._render()

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.error(message, retry=lambda: self._load(quiet=False))

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ render
    def _render(self) -> None:
        scrollbar = self.scroll.verticalScrollBar()
        old_value = scrollbar.value()
        self.clear()
        self._chat_input = None
        self._send_btn = None
        self._msg_slot = None
        self._model_combo = None

        status = self._status
        enabled = bool(status.get("enabled"))
        model = status.get("model")
        available = status.get("available") or []
        config = status.get("config") or {}

        # ---- status card
        card = Card()
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("智能管家", "h2"))
        if enabled and model:
            top.addWidget(badge("已就绪", "green"))
        elif enabled:
            top.addWidget(badge("缺少文本模型", "amber"))
        else:
            top.addWidget(badge("未启用", "red"))
        top.addWidget(badge(f"{status.get('tools_count', 0)} 个管控工具", "gray"))
        top.addStretch(1)
        settings_btn = make_button("管家设置", "secondary", size="sm")
        settings_btn.clicked.connect(lambda: self.ctx.navigate("runtime_settings"))
        top.addWidget(settings_btn)
        card.layout.addLayout(top)
        card.layout.addWidget(
            label(
                "通过本地文本模型用自然语言管控整个平台：查询硬件与模型、部署/启停/卸载模型、切换模式与修改设置、调用工作台生成内容。它会按步骤调用平台内置的 MCP 工具完成操作。",
                "muted",
                wrap=True,
            )
        )

        if enabled and model:
            info = f"当前管家模型：{model.get('name') or model.get('uid')} · 状态 {model.get('status') or '—'} · 温度 {config.get('temperature', '—')} · 最多 {config.get('max_steps', '—')} 步 · 超时 {config.get('timeout_seconds', '—')} 秒"
            card.layout.addWidget(label(info, "small", wrap=True))
        else:
            err = status.get("error") or "未配置可用的本地文本模型"
            card.layout.addWidget(label(str(err), "warn", wrap=True))
            if available:
                row = QHBoxLayout()
                row.setSpacing(8)
                row.addWidget(label("可用文本模型", "small"))
                combo = QComboBox()
                self._model_combo = combo
                for m in available:
                    st = "运行中" if m.get("status") == "running" else str(m.get("status") or "未知")
                    combo.addItem(f"{m.get('name') or m.get('uid')}（{st}）", str(m.get("uid")))
                combo.setMinimumWidth(260)
                row.addWidget(combo)
                pick_btn = make_button("设为管家模型", "primary", size="sm")
                pick_btn.clicked.connect(self._pick_model)
                row.addWidget(pick_btn)
                row.addStretch(1)
                card.layout.addLayout(row)
            else:
                card.layout.addWidget(
                    label(
                        "还没有可用的 Ollama 文本模型。请先通过「模型广场」或「四档位方案」部署一个文本模型（或在模型库启动已接入的模型），再回到这里。",
                        "muted",
                        wrap=True,
                    )
                )
                row = QHBoxLayout()
                row.setSpacing(6)
                b1 = make_button("前往模型广场", "secondary", size="sm")
                b1.clicked.connect(lambda: self.ctx.navigate("model_plaza"))
                row.addWidget(b1)
                b2 = make_button("前往模型库", "ghost", size="sm")
                b2.clicked.connect(lambda: self.ctx.navigate("models"))
                row.addWidget(b2)
                row.addStretch(1)
                card.layout.addLayout(row)
        self.body.addWidget(card)

        # ---- chat card
        chat = Card()
        clear_btn = make_button("清空对话", "ghost", size="sm")
        clear_btn.clicked.connect(self._clear_chat)
        chat.layout.addWidget(card_title("自然语言管控", clear_btn))

        quick = QHBoxLayout()
        quick.setSpacing(6)
        quick.addWidget(label("试试：", "small"))
        for q in QUICK_PROMPTS:
            b = pill_button(q if len(q) <= 18 else q[:17] + "…")
            b.setToolTip(q)
            b.clicked.connect(lambda _=False, text=q: self._fill_prompt(text))
            quick.addWidget(b)
        quick.addStretch(1)
        chat.layout.addLayout(quick)

        holder = QWidget()
        self._msg_slot = QVBoxLayout(holder)
        self._msg_slot.setContentsMargins(0, 0, 0, 0)
        self._msg_slot.setSpacing(8)
        chat.layout.addWidget(holder)

        self._chat_input = QPlainTextEdit()
        self._chat_input.setPlaceholderText("描述你想让平台做什么，Ctrl + Enter 发送…")
        self._chat_input.setFixedHeight(78)
        self._chat_input.installEventFilter(self)
        chat.layout.addWidget(self._chat_input)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        if not enabled:
            bottom.addWidget(label("智能管家未就绪：请先满足上方条件。", "small"))
        else:
            bottom.addWidget(label("Ctrl + Enter 发送 · 写操作受开关约束", "small"))
        bottom.addStretch(1)
        send = make_button("发送", "primary", size="sm", icon_name="play")
        send.setEnabled(enabled and bool(model) and not self._busy)
        send.clicked.connect(self._send)
        self._send_btn = send
        bottom.addWidget(send)
        chat.layout.addLayout(bottom)
        self.body.addWidget(chat)
        self.add_stretch()

        self._render_messages()
        if old_value:
            QTimer.singleShot(0, lambda: scrollbar.setValue(min(old_value, scrollbar.maximum())))

    # ------------------------------------------------------------------ messages
    def _bubble(self, role: str, text: str, meta: str | None = None, steps: list[dict[str, Any]] | None = None, pending: bool = False, failed: bool = False) -> QWidget:
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        user = role == "user"
        bubble = Card(flat=True, margins=(12, 9, 12, 9), spacing=4)
        bubble.setMaximumWidth(780)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(badge("我" if user else "管家", "blue" if user else "green"))
        if meta:
            top.addWidget(label(meta, "small"))
        top.addStretch(1)
        bubble.layout.addLayout(top)
        bubble.layout.addWidget(label(text, "error" if failed else ("muted" if pending else None), wrap=True, selectable=not pending))

        if steps and self._mode == "complex":
            for st in steps[:10]:
                tool = str(st.get("tool") or st.get("type") or "步骤")
                ok = st.get("ok")
                mark = "✓" if ok else ("✕" if ok is False else "·")
                preview = str(st.get("result_preview") or st.get("error") or "").replace("\n", " ")[:90]
                args = st.get("arguments")
                args_text = ""
                if isinstance(args, dict) and args:
                    args_text = " " + ", ".join(f"{k}={str(v)[:24]}" for k, v in list(args.items())[:3])
                line = f"{mark} {tool}{args_text}" + (f" → {preview}" if preview else "")
                bubble.layout.addWidget(label(line, "small", wrap=True))
        if user:
            row.addStretch(1)
            row.addWidget(bubble, 4)
        else:
            row.addWidget(bubble, 4)
            row.addStretch(1)
        return holder

    def _render_messages(self) -> None:
        if self._msg_slot is None:
            return
        clear_layout(self._msg_slot)
        if not self._messages and not self._pending:
            self._msg_slot.addWidget(
                label(
                    "例如：帮我看看显卡能跑哪些图像模型？或者：把 Qwen2.5 7B 部署起来并启动（需要打开写入权限）。",
                    "muted",
                    wrap=True,
                )
            )
            return
        for msg in self._messages:
            steps = msg.get("steps")
            meta = msg.get("meta")
            self._msg_slot.addWidget(self._bubble(str(msg.get("role") or "user"), str(msg.get("content") or ""), meta, steps, failed=bool(msg.get("failed"))))
        if self._pending:
            self._msg_slot.addWidget(self._bubble("user", self._pending))
            self._msg_slot.addWidget(self._bubble("assistant", "正在规划并调用工具…", None, pending=True))
        QTimer.singleShot(30, self._scroll_bottom)

    def _scroll_bottom(self) -> None:
        sb = self.scroll.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _fill_prompt(self, text: str) -> None:
        if self._busy or self._chat_input is None:
            return
        self._chat_input.setPlainText(text)
        self._chat_input.setFocus()

    def _clear_chat(self) -> None:
        if self._busy:
            self.ctx.toast("管家正在处理中，请稍候", "info", 1500)
            return
        self._messages = []
        self._pending = None
        self._render_messages()

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        if self._send_btn is not None:
            self._send_btn.setEnabled((not busy) and bool(self._status.get("enabled")) and bool(self._status.get("model")))
            self._send_btn.setText("处理中…" if busy else "发送")
        if self._model_combo is not None:
            self._model_combo.setEnabled(not busy)

    def _pick_model(self) -> None:
        if self._model_combo is None:
            return
        uid = str(self._model_combo.currentData() or "")
        if not uid:
            return

        def _ok(_res: Any) -> None:
            self.ctx.toast("已设为管家模型", "success")
            self.ctx.settings_changed()
            self._load(quiet=True)

        def _err(message: str) -> None:
            self.ctx.toast(f"保存失败：{message}", "error", 3200)

        run_task(lambda: self.container.settings.update({"assistant": {"model_uid": uid}}), on_ok=_ok, on_err=_err)

    def _send(self) -> None:
        if self._busy or self._chat_input is None:
            return
        if not self._status.get("enabled") or not self._status.get("model"):
            self.ctx.toast("智能管家未就绪，请先配置本地文本模型", "warn", 2000)
            return
        prompt = self._chat_input.toPlainText().strip()
        if not prompt:
            self.ctx.toast("请输入要让管家执行或回答的内容", "warn", 1600)
            return
        history: list[dict[str, str]] = []
        for msg in self._messages:
            if msg.get("role") in {"user", "assistant"} and not msg.get("failed"):
                history.append({"role": str(msg["role"]), "content": str(msg.get("content") or "")})
        history.append({"role": "user", "content": prompt})

        self._chat_input.clear()
        self._pending = prompt
        self._set_busy(True)
        self._render_messages()

        def _ok(result: Any) -> None:
            self._busy = False
            reply = str(result.get("reply") or "") if isinstance(result, dict) else str(result)
            steps = (result.get("steps") or []) if isinstance(result, dict) else []
            elapsed = result.get("elapsed_ms") if isinstance(result, dict) else None
            model_name = result.get("model_name") if isinstance(result, dict) else None
            meta_bits = []
            if model_name:
                meta_bits.append(str(model_name))
            if steps:
                meta_bits.append(f"{len(steps)} 步工具调用")
            if elapsed:
                meta_bits.append(fmt_elapsed(elapsed))
            self._messages.append({"role": "user", "content": prompt})
            self._messages.append({"role": "assistant", "content": reply, "meta": " · ".join(meta_bits) or None, "steps": steps})
            self._pending = None
            self._set_busy(False)
            self._render_messages()
            self.ctx.settings_changed()
            self._load(quiet=True)

        def _err(message: str) -> None:
            self._busy = False
            self._pending = None
            self._set_busy(False)
            if self._chat_input is not None and not self._chat_input.toPlainText().strip():
                self._chat_input.setPlainText(prompt)
            self._messages.append({"role": "assistant", "content": f"执行失败：{message}", "failed": True})
            self._render_messages()
            self.ctx.toast(f"管家执行失败：{message}", "error", 4200)

        run_task(lambda: self.container.assistant.chat({"messages": history}), on_ok=_ok, on_err=_err)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.KeyPress and obj is self._chat_input:
            key = event.key()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                self._send()
                return True
        return super().eventFilter(obj, event)