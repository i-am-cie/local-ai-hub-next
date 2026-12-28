"""Unified model workbench: minimal basic mode + advanced switches, chat & image generation."""

from __future__ import annotations

import contextlib
import shutil
import threading
import urllib.parse
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import motion
from ..url_safety import open_external_url
from ..widgets import (
    RUNTIME_LABEL,
    WORKBENCH_LABEL,
    BreathingDot,
    Card,
    ElidedLabel,
    ScrollPage,
    ShimmerLabel,
    badge,
    card_title,
    clear_layout,
    copy_to_clipboard,
    fmt_elapsed,
    fmt_time,
    label,
    make_button,
    pill_button,
    status_meta,
)
from ..workers import run_task
from .simple import (
    friendly_error,
    simple_model_advice,
    simple_model_kind,
    simple_model_status_text,
    simple_model_type_label,
)

#: Workbench types whose dedicated local-generation UI ships in a later release;
#: they are presented as unavailable instead of pretending built-in support.
LATER_RELEASE_TYPES = {"video", "3d", "audio"}

#: Simple-mode aspect ratio presets mapped to backend width/height (the backend
#: clamps to 64..4096 and rounds to a multiple of 8; these stay well inside).
SIMPLE_ASPECTS: dict[str, dict[str, int]] = {
    "1:1": {"width": 1024, "height": 1024},
    "16:9": {"width": 1280, "height": 720},
    "9:16": {"width": 720, "height": 1280},
}

#: Context window guard when restoring a persisted session: keep the last
#: ``MAX_CONTEXT_MESSAGES`` turns and cap total characters.
MAX_CONTEXT_MESSAGES = 20
MAX_CONTEXT_CHARS = 12000


class _ClickableLabel(QLabel):
    """A QLabel that emits ``clicked`` on a left-click release."""

    clicked = Signal()

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class _ChatSignals(QObject):
    """Signals delivered from the background producer back to the UI thread."""

    chunk = Signal(str)
    done = Signal(dict)
    error = Signal(str)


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
        self._comfy_stop_btn: Any = None
        self._comfy_folder_btn: Any = None
        self._comfy_config_btn: Any = None

        # Simple-mode task-entry state: home | chat | image | detail
        self._simple_view = "home"
        self._simple_extra_uid = ""
        self._pending_task_param = ""
        self._pending_uid_param = ""

        # chat state
        self._chat_messages: list[dict[str, Any]] = []
        self._pending: str | None = None

        # persisted chat sessions
        self._chat_sessions: list[dict[str, Any]] = []
        self._current_session_id: str | None = None

        # persisted simple-mode model choice per task (workbench_choice.json)
        self._simple_choice: dict[str, str] = self._load_simple_choice()
        self._simple_aspect = "1:1"

        # cancellation flag for the in-flight chat / image request
        self._stop_event: threading.Event | None = None

        # streaming chat producer state
        self._stream_buffer = ""
        self._stream_signals: _ChatSignals | None = None
        self._pending_body: QLabel | None = None
        self._pending_status: QLabel | None = None
        self._stream_timer = QTimer(self)
        self._stream_timer.setSingleShot(True)
        self._stream_timer.setInterval(60)
        self._stream_timer.timeout.connect(self._refresh_stream_bubble)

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
        params = params or {}
        uid = str(params.get("model_uid") or "")
        if uid:
            self._pending_uid_param = uid
        task = str(params.get("task") or "")
        if task:
            self._pending_task_param = task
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
            self.loading("正在读取本机模型…")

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
            if self._pending_uid_param and self._pending_uid_param in uids:
                self._selected_uid = self._pending_uid_param
            self._pending_uid_param = ""
            if self._pending_task_param:
                task = self._pending_task_param
                self._pending_task_param = ""
                if self._mode == "simple" and task in {"chat", "image"}:
                    self._simple_view = task
            if self._selected_uid not in uids:
                supported = [m for m in self._models if m.get("supported")]
                supported_chat = [m for m in supported if str(m.get("workbench_type") or "chat") == "chat"]
                chat_models = [m for m in self._models if str(m.get("workbench_type") or "chat") == "chat"]
                if supported_chat:
                    pick = supported_chat[0]
                elif supported:
                    pick = supported[0]
                elif chat_models:
                    # v0.20.1: 文本工作台优先落到文本模型，避免默认选中一个图像/超分模型；
                    # ComfyUI 扫描到的放大/VAE 等组件也会被标成 chat，优先选 gguf/ollama 等真正的文本权重。
                    text_models = [m for m in chat_models if str(m.get("runtime") or "") != "comfyui"]
                    pick = text_models[0] if text_models else chat_models[0]
                else:
                    pick = self._models[0] if self._models else None
                self._selected_uid = str(pick.get("uid")) if pick else ""
                self._chat_messages = []
                self._latest_images = []
                self._history = []
            self._selected = next((m for m in self._models if str(m.get("uid")) == self._selected_uid), None)
            self._render_all()
            if self._selected_uid:
                self._load_history()
            self._load_chat_sessions()

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.error(message, retry=lambda: self._load(quiet=False))

        run_task(_work, on_ok=_ok, on_err=_err)

    def _load_history(self) -> None:
        token = self._hist_token
        token += 1
        self._hist_token = token

        def _ok(rows: Any) -> None:
            if token != self._hist_token:
                return
            self._history = rows if isinstance(rows, list) else []
            self._render_history()

        run_task(lambda: self.container.workbench.history(limit=30), on_ok=_ok)

    # ------------------------------------------------------------- chat sessions
    def _load_chat_sessions(self) -> None:
        def _ok(rows: Any) -> None:
            self._chat_sessions = rows if isinstance(rows, list) else []
            self._render_sessions()

        run_task(lambda: self.container.workbench.list_chat_sessions(), on_ok=_ok)

    def _render_sessions(self) -> None:
        if self._chat_session_slot is None:
            return
        clear_layout(self._chat_session_slot)
        simple = self._mode == "simple"
        header = QHBoxLayout()
        header.setSpacing(6)
        header.addWidget(label("最近对话", "small"))
        header.addStretch(1)
        new_btn = make_button("新对话", "ghost", size="sm")
        new_btn.clicked.connect(self._new_session)
        header.addWidget(new_btn)
        self._chat_session_slot.addLayout(header)

        sessions = self._chat_sessions[:12]
        if not sessions:
            self._chat_session_slot.addWidget(label("暂无历史对话，发送后会自动留存。", "muted", wrap=True))
            return
        for sess in sessions:
            self._chat_session_slot.addLayout(self._session_row(sess, simple))

    def _session_row(self, sess: dict[str, Any], simple: bool) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        title = str(sess.get("title") or "未命名对话")
        preview = str(sess.get("preview") or "")
        text = title if simple else (f"{title} · {preview}" if preview else title)
        sid = sess.get("id")
        open_btn = make_button(text, "ghost", size="sm")
        open_btn.clicked.connect(lambda _=False, sid=sid: self._open_session(sid))
        row.addWidget(open_btn, 1)
        if not simple:
            rename_btn = make_button("重命名", "ghost", size="xs")
            rename_btn.clicked.connect(lambda _=False, sid=sid: self._rename_session(sid))
            row.addWidget(rename_btn)
        delete_btn = make_button("删除", "ghost", size="xs")
        delete_btn.clicked.connect(lambda _=False, sid=sid: self._delete_session(sid))
        row.addWidget(delete_btn)
        return row

    def _new_session(self) -> None:
        self._current_session_id = None
        self._chat_messages = []
        self._pending = None
        self._render_chat_messages()

    def _open_session(self, sid: str) -> None:
        if not sid:
            return

        def _ok(data: Any) -> None:
            if not isinstance(data, dict):
                return
            messages = data.get("messages") or []
            self._chat_messages = [
                {
                    "role": str(m.get("role") or "user"),
                    "content": str(m.get("content") or ""),
                    "meta": None,
                }
                for m in messages
                if str(m.get("role")) in {"user", "assistant"} and m.get("content")
            ]
            self._current_session_id = str(data.get("id") or sid)
            model_id = data.get("model_id")
            available = {str(m.get("uid")) for m in self._models} | {str(m.get("model_id")) for m in self._models}
            if model_id and str(model_id) not in available:
                self.ctx.toast("该对话使用的模型当前不可用，已按原上下文载入。", "warn", 3200)
            self._render_chat_messages()

        run_task(lambda: self.container.workbench.get_chat_session(sid), on_ok=_ok)

    def _rename_session(self, sid: str) -> None:
        current = next((s for s in self._chat_sessions if str(s.get("id")) == str(sid)), None)
        title, ok = QInputDialog.getText(
            self, "重命名对话", "对话名称：", text=str(current.get("title") or "") if current else ""
        )
        if not ok or not title.strip():
            return

        def _ok(_: Any) -> None:
            self._load_chat_sessions()

        run_task(lambda: self.container.workbench.rename_chat_session(sid, title.strip()), on_ok=_ok)

    def _delete_session(self, sid: str) -> None:
        confirm = QMessageBox.question(self, "删除对话", "确定删除这条对话记录吗？")
        if confirm != QMessageBox.StandardButton.Yes:
            return

        def _ok(_: Any) -> None:
            if self._current_session_id == str(sid):
                self._new_session()
            self._load_chat_sessions()

        run_task(lambda: self.container.workbench.delete_chat_session(sid), on_ok=_ok)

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
        self._chat_session_slot = None
        self._comfy_badge = None
        self._comfy_note = None
        self._comfy_detail = None
        self._comfy_enter_btn = None
        self._comfy_stop_btn = None
        self._comfy_folder_btn = None
        self._comfy_config_btn = None

        if self._mode == "simple":
            self._render_simple_all()
            return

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
        if wtype in LATER_RELEASE_TYPES or not model.get("supported"):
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

    # ------------------------------------------------------------- simple mode
    def _load_simple_choice(self) -> dict[str, str]:
        """Read persisted simple-mode choice; fall back to an empty map on failure."""

        try:
            getter = getattr(self.container.workbench, "get_simple_choice", None)
            choice = getter() if callable(getter) else {}
            return {k: str(v) for k, v in (choice or {}).items() if k in {"chat", "image"}}
        except Exception:  # noqa: BLE001 - corrupt/missing choice file must not block boot
            return {}

    def _persist_simple_choice(self, wtype: str, uid: str) -> None:
        try:
            saver = getattr(self.container.workbench, "save_simple_choice", None)
            if callable(saver):
                saver(wtype, uid)
        except Exception:  # noqa: BLE001 - keep the in-memory choice regardless
            pass

    @staticmethod
    def _simple_matching_models(models: list[dict[str, Any]], wtype: str) -> list[dict[str, Any]]:
        matching = [m for m in models if isinstance(m, dict) and simple_model_kind(m) == wtype]
        matching.sort(
            key=lambda m: (
                0 if m.get("supported") else 1,
                0 if str(m.get("source") or "") == "managed" else 1,
            )
        )
        return matching

    def _simple_ordered_models(self) -> list[dict[str, Any]]:
        priority = {"chat": 0, "image": 1}
        return sorted(
            [m for m in self._models if isinstance(m, dict)],
            key=lambda m: (
                priority.get(simple_model_kind(m), 2),
                0 if m.get("supported") else 1,
                0 if str(m.get("source") or "") == "managed" else 1,
            ),
        )

    def _simple_picker_models(self, wtype: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        matching = self._simple_matching_models(self._models, wtype)
        matching_ids = {str(m.get("uid")) for m in matching}
        others = [m for m in self._simple_ordered_models() if str(m.get("uid")) not in matching_ids]
        return matching, others

    def _pick_simple_model(self, wtype: str) -> dict[str, Any] | None:
        """Auto-pick the best installed model for a task, keeping every model visible.

        Ready models are preferred; when none is ready we still select an installed
        model of that task instead of showing an empty workbench.
        """

        candidates = self._simple_matching_models(self._models, wtype)
        if not candidates:
            return None
        if self._selected is not None and self._selected in candidates:
            return self._selected
        return candidates[0]

    def _resolve_simple_model(self, wtype: str) -> dict[str, Any] | None:
        """Honour the persisted choice (even if not ready yet), else auto-pick."""

        saved = self._simple_choice.get(wtype)
        if saved:
            found = next(
                (m for m in self._models if str(m.get("uid")) == saved and simple_model_kind(m) == wtype),
                None,
            )
            if found:
                return found
        return self._pick_simple_model(wtype)

    def _choose_simple_model(self, uid: str) -> None:
        model = next((m for m in self._models if str(m.get("uid")) == uid), None)
        if model is None:
            return
        kind = simple_model_kind(model)
        self._selected = model
        self._selected_uid = uid
        if kind in {"chat", "image"}:
            self._simple_choice[kind] = uid
            self._persist_simple_choice(kind, uid)
            self._simple_extra_uid = ""
            self._simple_view = kind
            self._chat_messages = []
            self._pending = None
            self._latest_images = []
            self._history = []
        else:
            self._simple_extra_uid = uid
            self._simple_view = "detail"

    def _simple_pick_button(self, model: dict[str, Any], dlg: QDialog) -> Any:
        uid = str(model.get("uid"))
        text = f"{model.get('name') or uid} · {simple_model_type_label(model)} · {simple_model_status_text(model)}"
        btn = make_button(text, "secondary", size="sm")
        if not model.get("supported"):
            btn.setToolTip(str(model.get("reason") or ""))

        def _choose(_: bool = False, chosen: str = uid) -> None:
            self._choose_simple_model(chosen)
            dlg.accept()

        btn.clicked.connect(_choose)
        return btn

    def _pick_simple_model_dialog(self, wtype: str) -> None:
        if not self._models:
            self.ctx.toast("还没有找到已安装的模型，先去「模型下载」准备一个吧。", "warn", 2600)
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("选择模型")
        dlg.resize(560, 560)
        layout = QVBoxLayout(dlg)
        layout.addWidget(label(f"本机已安装 {len(self._models)} 个模型，下面全部都能查看和切换。", "small", wrap=True))
        scroll = QScrollArea(dlg)
        scroll.setWidgetResizable(True)
        content = QWidget()
        col = QVBoxLayout(content)
        col.setContentsMargins(0, 0, 6, 0)
        col.setSpacing(6)
        matching, others = self._simple_picker_models(wtype)
        if matching:
            col.addWidget(label("适合当前任务", "h3"))
            for m in matching:
                col.addWidget(self._simple_pick_button(m, dlg))
        if others:
            col.addWidget(label("其他已安装模型", "h3"))
            for m in others:
                col.addWidget(self._simple_pick_button(m, dlg))
        col.addStretch(1)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._render_all()

    @staticmethod
    def _is_remote_endpoint(endpoint: str) -> bool:
        raw = str(endpoint or "").strip()
        if not raw:
            return False
        try:
            host = urllib.parse.urlsplit(raw).hostname or ""
        except ValueError:
            host = ""
        return host not in {"127.0.0.1", "localhost", "::1", "0.0.0.0", ""}

    def _privacy_hint(self) -> QLabel:
        model = self._selected or {}
        if self._is_remote_endpoint(str(model.get("endpoint") or "")):
            return label("你添加了在线模型，对话内容会发送到那个服务，请留意。", "warn", wrap=True)
        return label("默认只在这台电脑上运行；如果你添加了在线模型，内容会发送到那个服务。", "small", wrap=True)

    def _outputs_dir(self) -> Path:
        return Path(self.container.paths.outputs_dir) / "workbench"

    def _render_simple_all(self) -> None:
        self._render_simple_home()

    def _simple_not_ready_card(self, model: dict[str, Any]) -> Card:
        card = Card(object_name="modeCard", margins=(16, 12, 16, 12), spacing=6)
        top = QHBoxLayout()
        top.setSpacing(6)
        # ElidedLabel: a wrapped label in a horizontal row collapses to width 0
        # and stretches the card to hundreds of px of blank height.
        top.addWidget(ElidedLabel(f"已安装：{model.get('name') or '未命名模型'}", "h3"), 1)
        top.addWidget(badge("需先准备", "amber"))
        card.layout.addLayout(top)
        card.layout.addWidget(label(simple_model_advice(model), "warn", wrap=True))
        row = QHBoxLayout()
        row.setSpacing(6)
        purpose = "text" if simple_model_kind(model) == "chat" else "image"
        prepare = make_button("去模型下载准备", "secondary", size="sm")
        prepare.clicked.connect(lambda _=False, p=purpose: self.ctx.navigate("model_plaza", {"purpose": p}))
        row.addWidget(prepare)
        change = make_button("更换模型", "ghost", size="sm")
        change.clicked.connect(lambda: self._pick_simple_model_dialog(simple_model_kind(model)))
        row.addWidget(change)
        row.addStretch(1)
        card.layout.addLayout(row)
        return card

    def _simple_detail_card(self, model: dict[str, Any]) -> Card:
        card = Card()
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title_row.addWidget(label(str(model.get("name") or "已安装模型"), "h2", wrap=True), 1)
        title_row.addWidget(badge(simple_model_type_label(model), "blue"))
        title_row.addWidget(badge(simple_model_status_text(model), "green" if model.get("supported") else "amber"))
        card.layout.addLayout(title_row)
        advice = "这个模型已经准备好了。" if model.get("supported") else simple_model_advice(model)
        card.layout.addWidget(label(advice, "muted" if model.get("supported") else "warn", wrap=True))
        row = QHBoxLayout()
        change = make_button("更换模型", "secondary", size="sm")
        change.clicked.connect(lambda: self._pick_simple_model_dialog("chat"))
        row.addWidget(change)
        back = make_button("去聊天", "ghost", size="sm")
        back.clicked.connect(lambda: self._enter_simple_view("chat"))
        row.addWidget(back)
        draw = make_button("去画图", "ghost", size="sm")
        draw.clicked.connect(lambda: self._enter_simple_view("image"))
        row.addWidget(draw)
        row.addStretch(1)
        card.layout.addLayout(row)
        return card

    def _render_simple_home(self) -> None:
        chat_model = self._resolve_simple_model("chat")
        image_model = self._resolve_simple_model("image")
        view = self._simple_view
        extra_model = next(
            (m for m in self._models if str(m.get("uid")) == self._simple_extra_uid),
            None,
        )
        if view == "detail" and extra_model is None:
            self._simple_view = "home"
            view = "home"
        if view == "home":
            view = "chat" if chat_model is not None else ("image" if image_model is not None else "")

        # v0.20.1: 顶栏已有标题和说明，不再放一张重复的介绍卡。
        tabs = QWidget()
        tab_row = QHBoxLayout(tabs)
        tab_row.setContentsMargins(0, 0, 0, 0)
        tab_row.setSpacing(8)
        chat_pill = pill_button("聊天")
        chat_pill.setChecked(view == "chat")
        chat_pill.clicked.connect(lambda: self._enter_simple_view("chat"))
        image_pill = pill_button("画图")
        image_pill.setChecked(view == "image")
        image_pill.clicked.connect(lambda: self._enter_simple_view("image"))
        # v0.29.2: AI 漫剧 already has its own sidebar/home entry in simple mode;
        # keep the workbench pill only in professional mode to avoid duplication.
        if self._mode != "simple":
            drama_pill = pill_button("AI 漫剧")
            drama_pill.clicked.connect(lambda: self.ctx.navigate("drama"))
            tab_row.addWidget(drama_pill)
        tab_row.addWidget(chat_pill)
        tab_row.addWidget(image_pill)
        tab_row.addStretch(1)
        self.body.addWidget(tabs)

        if view == "detail" and extra_model is not None:
            self._selected = extra_model
            self._selected_uid = str(extra_model.get("uid"))
            self.body.addWidget(self._simple_detail_card(extra_model))
            self.add_stretch()
            return

        if view == "chat":
            if chat_model is None:
                self._simple_empty(
                    "还没有找到聊天模型",
                    "一键下载一个推荐模型，下载完成后回到这里就能直接聊天；电脑里已有的模型也可以直接查看。",
                    show_all=bool(self._models),
                )
                return
            self._selected = chat_model
            self._selected_uid = str(chat_model.get("uid"))
            if not chat_model.get("supported"):
                self.body.addWidget(self._simple_not_ready_card(chat_model))
            self.body.addWidget(self._chat_form(chat_model))
            self.add_stretch()
            self._render_chat_messages()
            return

        if view == "image":
            if image_model is None:
                self._simple_empty(
                    "还没有找到画图模型",
                    "一键下载一个推荐画图模型，下载完成后回到这里就能直接画图；电脑里已有的模型也可以直接查看。",
                    show_all=bool(self._models),
                )
                return
            self._selected = image_model
            self._selected_uid = str(image_model.get("uid"))
            if not image_model.get("supported"):
                self.body.addWidget(self._simple_not_ready_card(image_model))
            self.body.addWidget(self._image_form(image_model))
            self._image_result_card = self._build_image_result_card()
            self.body.addWidget(self._image_result_card)
            self.add_stretch()
            self._render_images_into_slot()
            return

        self._simple_empty(
            "还没有找到模型",
            "点下面的按钮，一键下载推荐模型；下载完成后回到这里，就能直接聊天或画图。电脑里已有的模型也可以直接查看。",
            show_all=bool(self._models),
        )
        self.add_stretch()

    def _enter_simple_view(self, view: str) -> None:
        self._simple_extra_uid = ""
        self._simple_view = view
        self._render_all()

    def _show_simple_home(self) -> None:
        self._simple_extra_uid = ""
        self._simple_view = "home"
        self._render_all()

    def _simple_back_bar(self, title: str) -> QWidget:
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        back = make_button("← 返回", "ghost", size="sm")
        back.clicked.connect(self._show_simple_home)
        row.addWidget(back)
        row.addWidget(label(title, "h2"))
        row.addStretch(1)
        model = self._selected or {}
        row.addWidget(badge(str(model.get("name") or "本地模型"), "blue"))
        return holder

    def _simple_empty(self, title: str, desc: str, *, show_all: bool = False) -> None:
        card = Card()
        card.layout.addWidget(label(title, "h2"))
        card.layout.addWidget(label(desc, "muted", wrap=True))
        row = QHBoxLayout()
        btn = make_button("一键下载推荐模型", "primary")
        btn.setMinimumHeight(40)
        btn.clicked.connect(lambda: self.ctx.navigate("model_plaza"))
        row.addWidget(btn)
        if show_all:
            all_btn = make_button("查看已安装模型", "secondary")
            all_btn.setMinimumHeight(40)
            all_btn.clicked.connect(
                lambda: self._pick_simple_model_dialog(
                    self._simple_view if self._simple_view in {"chat", "image"} else "chat"
                )
            )
            row.addWidget(all_btn)
        row.addStretch(1)
        card.layout.addLayout(row)
        self.body.addWidget(card)
        self.add_stretch()

    def _selector_card(self) -> Card:
        card = Card()
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("统一工作台", "h2"))
        top.addWidget(
            badge("简单模式" if self._mode == "simple" else "专业模式", "green" if self._mode == "simple" else "blue")
        )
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
            wtype_label = WORKBENCH_LABEL.get(str(m.get("workbench_type")), m.get("workbench_type"))
            runtime_label = RUNTIME_LABEL.get(str(m.get("runtime")), m.get("runtime") or "—")
            text = f"{m.get('name') or m.get('uid')} · {wtype_label} · {runtime_label}"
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
            hint = (
                "基础模式只保留最常用的输入；在左下角或「模式与开关」中切换专业模式"
                "并开启「自定义生成参数」可解锁高级参数。"
            )
            if self._mode == "complex" and not self._advanced_on():
                hint = "当前为专业模式，但「自定义生成参数」开关未开启；在「模式与开关」中开启后可使用高级参数。"
            card.layout.addWidget(label(hint, "small", wrap=True))
        else:
            card.layout.addWidget(
                label(str(model.get("reason") or "该模型暂不支持在工作台中使用。"), "warn", wrap=True)
            )
        return card

    # ------------------------------------------------------------------ comfyui / comic creation
    def _comfy_state_parts(self) -> tuple[str, str, str, str, str]:
        st = self._comfy or {}
        running = bool(st.get("running"))
        installed = bool(st.get("installed"))
        missing = bool(st.get("configured_missing"))
        owned = bool(st.get("owned"))
        legacy_owned = bool(st.get("owned_running_elsewhere") or st.get("legacy_owned"))
        count = int(st.get("workflow_count") or 0)
        if running:
            state, tone = "运行中", "green"
            if owned:
                note = "本工作台自启的 ComfyUI 正在运行；可点击「停止 ComfyUI」释放显存，或进入漫剧创作界面。"
            else:
                note = "检测到外部 ComfyUI 服务（非本工作台启动），不会被停止；可直接进入漫剧创作界面。"
        elif legacy_owned:
            state, tone = "旧实例仍在运行", "amber"
            note = (
                f"本工作台之前启动的 ComfyUI 仍在旧端口 {st.get('owned_port')} 运行（{st.get('owned_url')}）。"
                "请先停止旧实例释放显存，再按新端口启动，避免重复拉起第二个实例。"
            )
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
        if legacy_owned and st.get("owned_url"):
            parts.append(f"旧实例：{st['owned_url']}（PID {st.get('owned_pid')}）")
        if st.get("workflows_dir"):
            parts.append(f"已发现 {count} 个漫剧工作流" if count else "工作流目录为空")
        elif running and not owned:
            parts.append("已连接外部 ComfyUI 服务")
        detail = " · ".join(parts) or "等待检测本机 ComfyUI…"
        btn_text = "启动并进入 ComfyUI" if (installed and not running and not legacy_owned) else "进入 ComfyUI 漫剧创作"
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
        has_workflows_dir = bool(st.get("workflows_dir"))
        folder_btn.setEnabled(has_workflows_dir)
        # 按钮尚未挂进父级布局时不要 setVisible(True)，否则 Windows 会把它
        # 当作独立顶层窗口闪一下；默认隐藏，父级显示时会自动出现。
        if not has_workflows_dir:
            folder_btn.setVisible(False)
        self._comfy_folder_btn = folder_btn
        actions.addWidget(folder_btn)
        config_btn = make_button("配置目录", "ghost", size="sm")
        config_btn.clicked.connect(lambda: self.ctx.navigate("runtime_settings"))
        show_config = not bool(st.get("installed")) or bool(st.get("configured_missing"))
        if not show_config:
            config_btn.setVisible(False)
        self._comfy_config_btn = config_btn
        actions.addWidget(config_btn)
        stop_btn = make_button("停止 ComfyUI / 释放显存", "secondary", size="sm")
        stop_btn.setEnabled(bool(st.get("can_stop")) and not self._comfy_busy)
        stop_btn.clicked.connect(self._stop_comfyui)
        self._comfy_stop_btn = stop_btn
        actions.addWidget(stop_btn)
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
        if self._comfy_stop_btn is not None:
            self._comfy_stop_btn.setEnabled(bool(st.get("can_stop")) and not self._comfy_busy)

    def _set_comfy_busy(self, busy: bool) -> None:
        if self._comfy_enter_btn is None:
            return
        btn_text = self._comfy_state_parts()[4]
        self._comfy_enter_btn.setEnabled(not busy)
        self._comfy_enter_btn.setText("正在启动 ComfyUI…" if busy else btn_text)
        if self._comfy_stop_btn is not None:
            self._comfy_stop_btn.setEnabled(not busy and bool((self._comfy or {}).get("can_stop")))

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
            opened = open_external_url(url)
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

    def _stop_comfyui(self) -> None:
        if self._comfy_busy:
            return
        self._comfy_busy = True
        self._set_comfy_busy(True)

        def _ok(result: Any) -> None:
            self._comfy_busy = False
            data = result if isinstance(result, dict) else {}
            # Re-pull live status so the card reflects the stopped/released state
            # instead of the stale pre-stop running/owned snapshot.
            try:
                self._comfy = self.container.workbench.comfyui_status()
            except Exception:
                self._comfy = {**self._comfy, **data}
            self._set_comfy_busy(False)
            self._update_comfy_card()
            if data.get("stopped"):
                self.ctx.toast("ComfyUI 已停止，显存已释放", "success", 2600)
            elif data.get("status") == "blocked":
                self.ctx.toast(str(data.get("detail") or "当前无法停止 ComfyUI"), "warn", 3600)
            else:
                self.ctx.toast(str(data.get("detail") or "未停止 ComfyUI"), "info", 2600)

        def _err(message: str) -> None:
            self._comfy_busy = False
            self._set_comfy_busy(False)
            self.ctx.toast(f"停止 ComfyUI 失败：{message}", "error", 3600)

        run_task(lambda: self.container.workbench.stop_comfyui(), on_ok=_ok, on_err=_err)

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
        later_release = wtype in LATER_RELEASE_TYPES
        card = Card()
        right = badge("后续版本开放" if later_release else "暂不可用", "amber")
        card.layout.addWidget(card_title("后续版本开放" if later_release else "工作台暂不可用", right))
        reason = model.get("reason")
        fallback = "该类型将在后续版本开放。" if later_release else "该模型暂不支持在工作台中使用。"
        card.layout.addWidget(label(str(reason) or fallback, "warn", wrap=True))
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
                "视频生成界面将在后续版本开放；当前可在本机 ComfyUI 中运行图生视频工作流。",
            ],
            "3d": [
                "3D 生成界面将在后续版本开放；当前可在本机 ComfyUI 中运行 3D 工作流。",
            ],
            "audio": [
                "语音 / 音频生成界面将在后续版本开放；当前可在本机 ComfyUI 中运行音频工作流。",
            ],
        }
        for tip in tips.get(wtype, ["请确认模型已正确部署并启动后重试。"]):
            card.layout.addWidget(label(f"· {tip}", "muted", wrap=True))

        st = self._comfy or {}
        if later_release:
            # These three types ship no built-in form in this release; they run
            # through the local ComfyUI workflows, so the card must offer real
            # entry points into that environment instead of a static note.
            card.layout.addWidget(
                label(
                    "当前该类型通过本机 ComfyUI 工作流运行；工作台暂不提供内置的视频 / 3D / 语音表单界面，"
                    "可点击下方按钮启动或进入本机 ComfyUI。",
                    "muted",
                    wrap=True,
                )
            )
            _state, _tone, state_note, state_detail, _btn = self._comfy_state_parts()
            card.layout.addWidget(label(state_note, "small", wrap=True))
            if state_detail and state_detail != "等待检测本机 ComfyUI…":
                card.layout.addWidget(label(state_detail, "small", wrap=True, selectable=True))

        runtime_text = RUNTIME_LABEL.get(str(model.get("runtime") or ""), model.get("runtime") or "—")
        card.layout.addWidget(label(f"模型状态：{model.get('status') or '—'} · 运行时：{runtime_text}", "small"))
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addStretch(1)
        if later_release:
            running = bool(st.get("running"))
            installed = bool(st.get("installed"))
            legacy_owned = bool(st.get("owned_running_elsewhere") or st.get("legacy_owned"))
            entry_text = "进入 ComfyUI" if (running or legacy_owned or not installed) else "启动并进入 ComfyUI"
            enter_btn = make_button(
                entry_text,
                "primary",
                size="sm",
                icon_name="play" if "启动" in entry_text else "external",
            )
            enter_btn.clicked.connect(self._enter_comfyui)
            row.addWidget(enter_btn)

            has_dir = bool(st.get("workflows_dir"))
            folder_btn = make_button("打开工作流目录", "secondary", size="sm", icon_name="folder")
            folder_btn.clicked.connect(self._open_comfy_workflows)
            folder_btn.setEnabled(has_dir)
            if not has_dir:
                folder_btn.setVisible(False)
            row.addWidget(folder_btn)

            if not installed or bool(st.get("configured_missing")):
                config_btn = make_button("配置目录", "ghost", size="sm")
                config_btn.clicked.connect(lambda: self.ctx.navigate("runtime_settings"))
                row.addWidget(config_btn)
            plaza_btn = make_button("模型广场", "ghost", size="sm")
            plaza_btn.clicked.connect(lambda: self.ctx.navigate("model_plaza"))
            row.addWidget(plaza_btn)
        elif wtype == "image":
            comfy_text = (
                "启动并进入 ComfyUI 创作" if (st.get("installed") and not st.get("running")) else "进入 ComfyUI 创作"
            )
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
        simple = self._mode == "simple"
        card = Card()
        if simple:
            card.layout.addWidget(card_title("和 AI 聊天"))
            card.layout.addWidget(self._simple_model_row("chat", model))
        else:
            clear_btn = make_button("清空对话", "ghost", size="sm")
            clear_btn.clicked.connect(self._clear_chat)
            card.layout.addWidget(card_title("文本对话", clear_btn))

        session_holder = QWidget()
        self._chat_session_slot = QVBoxLayout(session_holder)
        self._chat_session_slot.setContentsMargins(0, 0, 0, 0)
        self._chat_session_slot.setSpacing(6)
        card.layout.addWidget(session_holder)
        self._render_sessions()

        conv = QWidget()
        self._chat_slot = QVBoxLayout(conv)
        self._chat_slot.setContentsMargins(0, 0, 0, 0)
        self._chat_slot.setSpacing(8)
        card.layout.addWidget(conv)

        self._chat_input = QPlainTextEdit()
        self._chat_input.setPlaceholderText(
            "把你想问的写在这里，比如：帮我写一段生日祝福…" if simple else "输入问题，Ctrl + Enter 发送…"
        )
        self._chat_input.setFixedHeight(132 if simple else 86)
        self._chat_input.installEventFilter(self)
        card.layout.addWidget(self._chat_input)

        if self._advanced_on() and self._mode != "simple":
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

        card.layout.addWidget(self._privacy_hint())

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        if simple:
            send = make_button("发送", "primary", icon_name="play")
            send.setMinimumHeight(42)
            send.clicked.connect(self._send_chat)
            self._chat_send = send
            bottom.addWidget(send, 1)
        else:
            bottom.addWidget(label("Ctrl + Enter 发送", "small"))
            bottom.addStretch(1)
            export_btn = make_button("导出 Markdown", "ghost", size="sm", icon_name="export")
            export_btn.clicked.connect(self._export_markdown)
            bottom.addWidget(export_btn)
            send = make_button("发送", "primary", size="sm", icon_name="play")
            send.clicked.connect(self._send_chat)
            self._chat_send = send
            bottom.addWidget(send)
        card.layout.addLayout(bottom)
        return card

    def _simple_model_row(self, wtype: str, model: dict[str, Any]) -> QWidget:
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(ElidedLabel(f"当前：{model.get('name') or '推荐模型'}", "small"), 1)
        if not model.get("supported"):
            row.addWidget(badge("需先准备", "amber"))
        btn = make_button("更换", "ghost", size="sm")
        btn.clicked.connect(lambda: self._pick_simple_model_dialog(wtype))
        row.addWidget(btn)
        return holder

    def _render_chat_messages(self) -> None:
        if self._chat_slot is None:
            return
        clear_layout(self._chat_slot)
        self._pending_body = None
        self._pending_status = None
        if not self._chat_messages and not self._pending:
            hint = (
                "在下面写下你想说的，然后点「发送」。"
                if self._mode == "simple"
                else "在下方输入内容开始对话，支持多轮上下文。"
            )
            idle_row = QWidget()
            idle_lay = QHBoxLayout(idle_row)
            idle_lay.setContentsMargins(0, 2, 0, 2)
            idle_lay.setSpacing(8)
            idle_lay.addWidget(BreathingDot(8), 0, Qt.AlignmentFlag.AlignVCenter)
            idle_lay.addWidget(label(hint, "muted", wrap=True), 1)
            self._chat_slot.addWidget(idle_row)
            return
        for idx, msg in enumerate(self._chat_messages):
            meta = None if self._mode == "simple" else msg.get("meta")
            self._chat_slot.addWidget(
                self._bubble(str(msg.get("role") or "user"), str(msg.get("content") or ""), meta, index=idx)
            )
        if self._pending:
            self._chat_slot.addWidget(self._bubble("user", self._pending))
            self._chat_slot.addWidget(self._bubble("assistant", "", None, pending=True))
        QTimer.singleShot(30, self._scroll_bottom)

    def _bubble(
        self,
        role: str,
        text: str,
        meta: str | None = None,
        pending: bool = False,
        index: int | None = None,
    ) -> QWidget:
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
        if pending:
            status_row = QHBoxLayout()
            status_row.setSpacing(6)
            status_row.addWidget(BreathingDot(9))
            status = (
                label("正在思考…", "small")
                if (self._mode == "simple" or motion.is_simple())
                else ShimmerLabel("正在思考…")
            )
            if isinstance(status, QLabel):
                status.setProperty("role", "small")
            status_row.addWidget(status)
            status_row.addStretch(1)
            bubble.layout.addLayout(status_row)
            body = label(self._stream_buffer + "▍" if self._stream_buffer else "", "muted", wrap=True, selectable=False)
            bubble.layout.addWidget(body)
            self._pending_status = status
            self._pending_body = body
        else:
            body = label(text, None, wrap=True, selectable=True)
            bubble.layout.addWidget(body)

        if not user and not pending and text:
            actions = QHBoxLayout()
            actions.setSpacing(6)
            copy_btn = make_button("复制", "ghost", size="xs", icon_name="copy")
            copy_btn.clicked.connect(lambda _=False, t=text: self._copy_text(t))
            actions.addWidget(copy_btn)
            if index is not None:
                regen_btn = make_button("重新生成", "ghost", size="xs")
                regen_btn.clicked.connect(lambda _=False, i=index: self._regenerate(i))
                actions.addWidget(regen_btn)
            actions.addStretch(1)
            bubble.layout.addLayout(actions)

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
            try:
                self._chat_send.clicked.disconnect()
            except RuntimeError:
                pass
            if busy:
                self._chat_send.setText("停止")
                self._chat_send.clicked.connect(self._stop_current)
            else:
                self._chat_send.setText("发送")
                self._chat_send.clicked.connect(self._send_chat)
        if self._model_combo is not None:
            self._model_combo.setEnabled(not busy)

    def _context_messages(self) -> list[dict[str, str]]:
        """Trim persisted in-memory history to fit the model context guard."""

        items = [
            m for m in self._chat_messages if m.get("role") in {"user", "assistant"} and str(m.get("content") or "")
        ]
        total = sum(len(str(m["content"])) for m in items)
        while items and (len(items) > MAX_CONTEXT_MESSAGES or total > MAX_CONTEXT_CHARS):
            removed = items.pop(0)
            total -= len(str(removed["content"]))
        return [{"role": str(m["role"]), "content": str(m["content"])} for m in items]

    def _send_chat(self) -> None:
        if self._busy:
            return
        if self._selected is None:
            if self._mode == "simple":
                self.ctx.toast("先在「更换」里选一个模型。", "warn", 2200)
            return
        if not self._selected.get("supported"):
            if self._mode == "simple":
                self.ctx.toast(simple_model_advice(self._selected), "warn", 4200)
            return
        if self._chat_input is None:
            return
        prompt = self._chat_input.toPlainText().strip()
        if not prompt:
            self.ctx.toast(
                "先写下你想说的话，再点「发送」。" if self._mode == "simple" else "请输入对话内容", "warn", 1800
            )
            return
        self._start_chat(prompt)

    def _start_chat(self, prompt: str, *, regenerate: bool = False) -> None:
        model = self._selected or {}
        defaults = model.get("defaults") or {}
        messages: list[dict[str, str]] = []
        system_text = self._chat_system.text().strip() if self._chat_system is not None else ""
        if not system_text and self._mode == "complex" and not self._advanced_on():
            system_text = str(defaults.get("system_prompt") or "")
        if system_text:
            messages.append({"role": "system", "content": system_text})
        messages.extend(self._context_messages())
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
        self._stream_buffer = ""
        self._stop_event = threading.Event()
        if self._chat_input is not None:
            self._chat_input.clear()
        self._set_chat_busy(True)
        self._render_chat_messages()

        # Lazily create the persisted session up-front (local DB insert, guarded).
        session_id = self._current_session_id or ""
        auto_title: str | None = None
        created_new_session = False
        if not session_id:
            try:
                sess = self.container.workbench.create_chat_session(
                    None, model.get("model_id"), model_uid=model.get("uid")
                )
                session_id = str(sess.get("id") or "")
                auto_title = prompt[:20]
                created_new_session = bool(session_id)
            except Exception:  # noqa: BLE001 - persistence must not break the chat
                session_id = ""

        use_stream = self._service_has_streaming()
        signals = _ChatSignals()
        self._stream_signals = signals
        signals.chunk.connect(self._on_chat_chunk)
        signals.done.connect(
            lambda event: self._on_chat_done(
                event,
                session_id,
                prompt,
                model,
                regenerate,
                auto_title,
                created_new_session=created_new_session,
            )
        )
        signals.error.connect(
            lambda message: self._on_chat_error(
                message,
                prompt,
                session_id=session_id,
                created_new_session=created_new_session,
            )
        )

        def _produce() -> None:
            try:
                if use_stream:
                    stream = self.container.workbench.chat_stream(model, payload, cancel_event=self._stop_event)
                    for event in stream:
                        if self._stop_event.is_set():
                            break
                        if event.get("type") == "delta":
                            signals.chunk.emit(str(event.get("text") or ""))
                        else:
                            signals.done.emit(event)
                    else:
                        return
                    signals.done.emit({"type": "done", "text": "", "cancelled": True})
                else:
                    result = self.container.workbench.run(model["uid"], payload)
                    signals.done.emit(
                        {
                            "type": "done",
                            "text": str(result.get("text") or ""),
                            "metrics": result.get("metrics") or {},
                            "_result": result,
                        }
                    )
            except Exception as exc:  # noqa: BLE001 - surface any backend failure to UI
                signals.error.emit(str(exc))

        run_task(_produce)

    def _service_has_streaming(self) -> bool:
        """True when the service exposes a real ``chat_stream``; fall back to ``run`` otherwise."""

        svc = self.container.workbench
        if not hasattr(svc, "chat_stream"):
            return False
        # A test double may patch ``run`` on the instance without keeping the real
        # streaming backend; keep the original non-stream call path in that case.
        return "run" not in svc.__dict__

    def _on_chat_chunk(self, text: str) -> None:
        if not text:
            return
        self._stream_buffer += text
        if not self._stream_timer.isActive():
            self._stream_timer.start()

    def _refresh_stream_bubble(self) -> None:
        # Update only the pending bubble in place: avoids rebuilding the whole chat
        # list and restarting pulse / shimmer widgets on every stream chunk.
        body = self._pending_body
        status = self._pending_status
        if body is not None:
            try:
                if self._stream_buffer:
                    body.setText(self._stream_buffer + "▍")
                    if status is not None:
                        status.setText("正在生成…")
                else:
                    body.setText("")
                    if status is not None:
                        status.setText("正在思考…")
                self._scroll_bottom()
                return
            except RuntimeError:
                self._pending_body = None
                self._pending_status = None
        self._render_chat_messages()

    def _persist_chat_turn(
        self,
        session_id: str,
        prompt: str,
        text: str,
        model_id: Any,
        auto_title: str | None,
    ) -> None:
        if not session_id:
            return
        try:
            self.container.workbench.append_chat_message(session_id, "user", prompt, model_id=model_id)
            if text:
                self.container.workbench.append_chat_message(session_id, "assistant", text, model_id=model_id)
            if auto_title:
                self.container.workbench.rename_chat_session(session_id, auto_title)
        except Exception:  # noqa: BLE001
            pass

    def _discard_empty_chat_session(
        self,
        session_id: str,
        *,
        created_new: bool,
    ) -> str:
        """Remove an empty session created for a cancelled/failed turn.

        Returns the effective session id: the deleted one becomes ``""`` so the
        page does not keep pointing at a ghost conversation.
        """

        if not session_id or not created_new:
            return session_id
        try:
            session = self.container.workbench.get_chat_session(session_id)
            messages = (session or {}).get("messages") or []
            if messages:
                return session_id
            if session is not None:
                self.container.workbench.delete_chat_session(session_id)
            if self._current_session_id == session_id:
                self._current_session_id = None
            return ""
        except Exception:  # noqa: BLE001 - persistence must not break the chat
            return session_id

    def _on_chat_done(
        self,
        event: dict[str, Any],
        session_id: str,
        prompt: str,
        model: dict[str, Any],
        regenerate: bool,
        auto_title: str | None,
        *,
        created_new_session: bool = False,
    ) -> None:
        if self._stop_event is None:
            return
        cancelled = bool(event.get("cancelled") or self._stop_event.is_set())
        text = str(event.get("text") or self._stream_buffer)
        metrics = event.get("metrics") or {}
        self._busy = False
        self._pending = None
        self._stream_timer.stop()
        self._stream_signals = None

        meta_bits: list[str] = []
        if self._mode != "simple" and metrics.get("eval_count"):
            meta_bits.append(f"{metrics.get('eval_count')} tokens")
        if metrics.get("total_duration_ms"):
            meta_bits.append(fmt_elapsed(metrics.get("total_duration_ms")))
        meta = None if self._mode == "simple" else (" · ".join(meta_bits) or None)

        if cancelled:
            # Partial output keeps its own bubble; empty output restores the draft.
            if text:
                self._persist_chat_turn(session_id, prompt, text, model.get("model_id"), auto_title)
                if regenerate and self._chat_messages and self._chat_messages[-1].get("role") == "assistant":
                    self._chat_messages[-1] = {"role": "assistant", "content": text, "meta": meta}
                else:
                    self._chat_messages.append({"role": "user", "content": prompt})
                    self._chat_messages.append({"role": "assistant", "content": text, "meta": meta})
                self.ctx.toast("已停止本次生成，保留了已生成的部分。", "warn", 2600)
            else:
                if self._chat_input is not None and not self._chat_input.toPlainText().strip():
                    self._chat_input.setPlainText(prompt)
                self.ctx.toast("已停止本次生成。", "warn", 2200)
                session_id = self._discard_empty_chat_session(
                    session_id,
                    created_new=created_new_session,
                )
            self._current_session_id = session_id or self._current_session_id
            self._stream_buffer = ""
            self._set_chat_busy(False)
            self._render_chat_messages()
            self._load_chat_sessions()
            self._load_history()
            return

        self._persist_chat_turn(session_id, prompt, text, model.get("model_id"), auto_title)
        if regenerate and self._chat_messages and self._chat_messages[-1].get("role") == "assistant":
            self._chat_messages[-1] = {"role": "assistant", "content": text, "meta": meta}
        else:
            self._chat_messages.append({"role": "user", "content": prompt})
            self._chat_messages.append({"role": "assistant", "content": text, "meta": meta})
        self._current_session_id = session_id or self._current_session_id
        self._stream_buffer = ""
        self._set_chat_busy(False)
        self._render_chat_messages()
        self._load_chat_sessions()
        self._load_history()

    def _on_chat_error(
        self,
        message: str,
        prompt: str,
        *,
        session_id: str = "",
        created_new_session: bool = False,
    ) -> None:
        if session_id and created_new_session:
            session_id = self._discard_empty_chat_session(
                session_id,
                created_new=True,
            )
        self._busy = False
        self._pending = None
        self._stream_buffer = ""
        self._stream_timer.stop()
        self._stream_signals = None
        self._set_chat_busy(False)
        if self._chat_input is not None and not self._chat_input.toPlainText().strip():
            self._chat_input.setPlainText(prompt)
        self._render_chat_messages()
        if self._mode == "simple":
            self.ctx.toast(f"这次没有回答成功。{friendly_error(message)}", "error", 4200)
        else:
            self.ctx.toast(f"生成失败：{message}", "error", 4200)
        self._load_history()

    def _stop_current(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()

    def on_hide(self) -> None:
        """Stop the in-flight stream when the page is navigated away."""

        with contextlib.suppress(Exception):
            self._stop_current()

    def _copy_text(self, text: str) -> None:
        copy_to_clipboard(text)
        self.ctx.toast("已复制到剪贴板", "success", 1600)

    def _regenerate(self, index: int) -> None:
        if self._busy:
            return
        messages = self._chat_messages
        last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
        if last_user < 0:
            return
        prompt = str(messages[last_user].get("content") or "")
        # Drop every assistant reply after the last user turn, then resend.
        self._chat_messages = messages[: last_user + 1]
        self._start_chat(prompt, regenerate=True)

    def _export_markdown(self) -> None:
        if not self._chat_messages:
            self.ctx.toast("当前还没有可导出的对话内容", "warn", 2000)
            return
        model = self._selected or {}
        title = next(
            (str(s.get("title")) for s in self._chat_sessions if str(s.get("id")) == self._current_session_id),
            "对话记录",
        )
        lines: list[str] = [f"# {title}", "", f"模型：{model.get('name') or model.get('model_id') or '—'}", ""]
        for m in self._chat_messages:
            who = "我" if m.get("role") == "user" else "助手"
            lines += [f"## {who}", "", str(m.get("content") or ""), ""]
        path, _ = QFileDialog.getSaveFileName(self, "导出对话", f"{title}.md", "Markdown (*.md)")
        if not path:
            return
        Path(path).write_text("\n".join(lines), encoding="utf-8")
        self.ctx.toast(f"已导出：{path}", "success", 2600)

    # ------------------------------------------------------------------ image
    def _image_form(self, model: dict[str, Any]) -> Card:
        defaults = model.get("defaults") or {}
        simple = self._mode == "simple"
        card = Card()
        if simple:
            card.layout.addWidget(card_title("画一张图"))
            card.layout.addWidget(self._simple_model_row("image", model))
            card.layout.addWidget(label("描述你想画什么", "h3"))
        else:
            card.layout.addWidget(card_title("图像生成"))
            card.layout.addWidget(label("提示词", "h3"))
        prompt = QPlainTextEdit()
        prompt.setPlaceholderText(
            "比如：一只戴帽子的小猫坐在窗台上，阳光很好，画面温暖…"
            if simple
            else "描述画面主体、风格、光线与构图，例如：雨后的霓虹街道，赛博朋克电影感，35mm 镜头"
        )
        prompt.setFixedHeight(132 if simple else 78)
        self._image_prompt = prompt
        card.layout.addWidget(prompt)

        if simple:
            card.layout.addWidget(self._aspect_row())
            card.layout.addWidget(self._privacy_hint())

        if self._advanced_on() and self._mode != "simple":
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
        if simple:
            send = make_button("开始画图", "primary", icon_name="play")
            send.setMinimumHeight(42)
            send.clicked.connect(self._send_image)
            self._image_send = send
            bottom.addWidget(send, 1)
        else:
            bottom.addWidget(label("生成耗时取决于模型与显卡，通常几十秒到数分钟。", "small"))
            bottom.addStretch(1)
            send = make_button("开始生成", "primary", size="sm", icon_name="play")
            send.clicked.connect(self._send_image)
            self._image_send = send
            bottom.addWidget(send)
        card.layout.addLayout(bottom)
        return card

    def _aspect_row(self) -> QWidget:
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(label("画幅", "small"))
        labels = {"1:1": "方图", "16:9": "横图", "9:16": "竖图"}
        for key, text in labels.items():
            pill = pill_button(text)
            pill.setChecked(self._simple_aspect == key)
            pill.clicked.connect(lambda _=False, k=key: self._set_aspect(k))
            row.addWidget(pill)
        row.addStretch(1)
        return holder

    def _set_aspect(self, key: str) -> None:
        if key in SIMPLE_ASPECTS:
            self._simple_aspect = key

    def _aspect_size(self) -> dict[str, int]:
        return SIMPLE_ASPECTS.get(self._simple_aspect, SIMPLE_ASPECTS["1:1"])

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
            hint = (
                "画好的图片会显示在这里。"
                if self._mode == "simple"
                else "生成的图片会显示在这里；最近生成记录可在下方历史中查看。"
            )
            self._image_result_slot.addWidget(label(hint, "muted", wrap=True))
            return
        out_dir = self._outputs_dir()
        for img in self._latest_images:
            filename = str(img.get("filename") or "")
            path = out_dir / filename
            pix = QPixmap(str(path))
            if pix.isNull():
                self._image_result_slot.addWidget(label(f"无法加载图片：{path}", "warn", wrap=True, selectable=True))
                continue
            shown = pix.scaledToWidth(min(560, pix.width()), Qt.TransformationMode.SmoothTransformation)
            pic = _ClickableLabel()
            pic.setPixmap(shown)
            pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pic.setCursor(Qt.CursorShape.PointingHandCursor)
            pic.clicked.connect(lambda _=False, i=img: self._preview_image(i))
            self._image_result_slot.addWidget(pic)

            if self._mode != "simple":
                info = f"{filename} · {img.get('width')}×{img.get('height')} · seed {img.get('seed')}"
                self._image_result_slot.addWidget(label(info, "small", selectable=True))

            actions = QHBoxLayout()
            actions.setSpacing(6)
            recorded_prompt = str(img.get("prompt") or "").strip()
            current_prompt = self._image_prompt.toPlainText().strip() if self._image_prompt is not None else ""
            replay = make_button("再画一张", "ghost", size="xs")
            replay.setEnabled(bool(recorded_prompt or current_prompt))
            if not (recorded_prompt or current_prompt):
                replay.setToolTip("记录里没有保存提示词，且当前输入框为空")
            replay.clicked.connect(lambda _=False, i=img: self._replay_image(i))
            save = make_button("保存图片…", "ghost", size="xs", icon_name="copy")
            save.clicked.connect(lambda _=False, i=img: self._save_image(i))
            folder = make_button("打开文件夹", "ghost", size="xs", icon_name="folder")
            folder.clicked.connect(self._open_image_folder)
            delete = make_button("删除", "ghost", size="xs", icon_name="info")
            delete.clicked.connect(lambda _=False, i=img: self._delete_image(i))
            actions.addWidget(replay)
            actions.addWidget(save)
            actions.addWidget(folder)
            actions.addWidget(delete)
            actions.addStretch(1)
            self._image_result_slot.addLayout(actions)

    def _preview_image(self, img: dict[str, Any]) -> None:
        path = self._outputs_dir() / str(img.get("filename") or "")
        pix = QPixmap(str(path))
        if pix.isNull():
            self.ctx.toast("图片无法打开", "warn", 1800)
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("图片预览")
        layout = QVBoxLayout(dlg)
        view = QLabel()
        view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        screen = dlg.screen().availableGeometry() if dlg.screen() else None
        max_w = int(screen.width() * 0.85) if screen else 900
        max_h = int(screen.height() * 0.8) if screen else 700
        view.setPixmap(
            pix.scaled(
                QSize(max_w, max_h), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
        )
        layout.addWidget(view)
        row = QHBoxLayout()
        row.addStretch(1)
        save = make_button("保存图片", "secondary", size="sm")
        save.clicked.connect(lambda: self._save_image(img))
        folder = make_button("打开文件夹", "ghost", size="sm")
        folder.clicked.connect(self._open_image_folder)
        close = make_button("关闭", "ghost", size="sm")
        close.clicked.connect(dlg.reject)
        row.addWidget(save)
        row.addWidget(folder)
        row.addWidget(close)
        layout.addLayout(row)
        dlg.resize(max_w, max_h)
        dlg.exec()

    def _image_source_path(self, img: dict[str, Any]) -> Path | None:
        filename = str(img.get("filename") or "")
        if not filename or Path(filename).name != filename or ".." in filename:
            return None
        path = (self._outputs_dir() / filename).resolve()
        out_dir = self._outputs_dir().resolve()
        if out_dir not in path.parents or not path.is_file():
            return None
        return path

    def _save_image(self, img: dict[str, Any]) -> None:
        src = self._image_source_path(img)
        if src is None:
            self.ctx.toast("原图不存在或路径不安全", "warn", 2000)
            return
        dest, _ = QFileDialog.getSaveFileName(self, "保存图片", src.name, "图片 (*.png *.jpg *.jpeg *.webp)")
        if not dest:
            return
        try:
            shutil.copy2(src, dest)
            self.ctx.toast(f"已保存：{dest}", "success", 2600)
        except OSError as exc:
            self.ctx.toast(f"保存失败：{exc}", "error", 3000)

    def _open_image_folder(self) -> None:
        out_dir = self._outputs_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(out_dir)))

    def _delete_image(self, img: dict[str, Any]) -> None:
        confirm = QMessageBox.question(self, "删除图片", "确定删除这张图片及其生成记录吗？")
        if confirm != QMessageBox.StandardButton.Yes:
            return
        gen_id = img.get("generation_id")
        if gen_id is not None:

            def _ok(_: Any) -> None:
                self._latest_images = [i for i in self._latest_images if i.get("filename") != img.get("filename")]
                self._render_images_into_slot()
                self._load_history()

            def _err(message: str) -> None:
                self.ctx.toast(f"删除失败：{message}", "error", 3000)

            run_task(lambda: self.container.workbench.delete_generation(gen_id), on_ok=_ok, on_err=_err)
        else:
            src = self._image_source_path(img)
            if src is not None:
                try:
                    src.unlink()
                except OSError:
                    pass
            self._latest_images = [i for i in self._latest_images if i.get("filename") != img.get("filename")]
            self._render_images_into_slot()

    def _replay_image(self, img: dict[str, Any]) -> None:
        if self._busy:
            return
        prompt = str(img.get("prompt") or "").strip()
        if not prompt and self._image_prompt is not None:
            prompt = self._image_prompt.toPlainText().strip()
        if not prompt:
            self.ctx.toast("记录里没有保存提示词，且当前输入框为空。", "warn", 2200)
            return
        if self._image_prompt is not None:
            self._image_prompt.setPlainText(prompt)
        self._send_image()

    def _set_image_busy(self, busy: bool) -> None:
        if self._image_send is not None:
            self._image_send.setEnabled(not busy)
            try:
                self._image_send.clicked.disconnect()
            except RuntimeError:
                pass
            idle_text = "开始画图" if self._mode == "simple" else "开始生成"
            if busy:
                self._image_send.setText("停止")
                self._image_send.clicked.connect(self._stop_current)
            else:
                self._image_send.setText(idle_text)
                self._image_send.clicked.connect(self._send_image)
        if self._model_combo is not None:
            self._model_combo.setEnabled(not busy)

    def _send_image(self) -> None:
        if self._busy:
            return
        if self._selected is None:
            if self._mode == "simple":
                self.ctx.toast("先在「更换」里选一个模型。", "warn", 2200)
            return
        if not self._selected.get("supported"):
            if self._mode == "simple":
                self.ctx.toast(simple_model_advice(self._selected), "warn", 4200)
            return
        if self._image_prompt is None:
            return
        prompt = self._image_prompt.toPlainText().strip()
        if not prompt:
            self.ctx.toast(
                "先描述一下你想画什么，再点「开始画图」。" if self._mode == "simple" else "请输入图像描述", "warn", 1800
            )
            return
        uid = self._selected_uid
        payload: dict[str, Any] = {"type": "image", "prompt": prompt}
        if self._image_negative is not None:
            payload["negative_prompt"] = self._image_negative.toPlainText().strip()
        if self._image_width is not None:
            payload["width"] = int(self._image_width.value())
            payload["height"] = int(self._image_height.value())
        elif self._mode == "simple":
            size = self._aspect_size()
            payload["width"] = size["width"]
            payload["height"] = size["height"]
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
        self._stop_event = threading.Event()
        self._set_image_busy(True)

        def _ok(result: Any) -> None:
            self._busy = False
            cancelled = self._stop_event.is_set()
            if cancelled:
                # Discard any in-flight result: nothing is written to images or history.
                self._set_image_busy(False)
                self.ctx.toast("已停止本次生成。", "warn", 2200)
                return
            if uid == self._selected_uid:
                images = (result.get("images") or []) if isinstance(result, dict) else []
                record = result.get("record") if isinstance(result, dict) else None
                gen_id = record.get("id") if isinstance(record, dict) else None
                enriched = []
                for img in images:
                    item = dict(img)
                    item["generation_id"] = gen_id
                    item["prompt"] = prompt
                    enriched.append(item)
                self._latest_images = enriched
                self._set_image_busy(False)
                self._render_all()
                self.ctx.toast("图像生成完成", "success", 2200)
                if self._image_result_card is not None:
                    QTimer.singleShot(80, lambda: self.scroll.ensureWidgetVisible(self._image_result_card))
            self._load_history()

        def _err(message: str) -> None:
            self._busy = False
            self._set_image_busy(False)
            if self._stop_event.is_set():
                self.ctx.toast("已停止本次生成。", "warn", 2200)
                return
            if self._mode == "simple":
                self.ctx.toast(f"这张图没有画成功。{friendly_error(message)}", "error", 4400)
            else:
                self.ctx.toast(f"生成失败：{message}", "error", 4400)
            self._load_history()

        run_task(
            lambda: self.container.workbench.run(uid, payload, cancel_event=self._stop_event),
            on_ok=_ok,
            on_err=_err,
        )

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
            row.addWidget(
                badge(
                    {"chat": "对话", "image": "图像", "video": "视频", "3d": "3D"}.get(kind, kind or "生成"),
                    "blue" if kind == "chat" else "green",
                )
            )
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
            if self._mode != "simple" and rec.get("id") is not None:
                del_btn = make_button("删除", "ghost", size="xs")
                del_btn.clicked.connect(lambda _=False, rec=rec: self._delete_history_record(rec))
                row.addWidget(del_btn)
            self._history_slot.addLayout(row)

    def _delete_history_record(self, rec: dict[str, Any]) -> None:
        confirm = QMessageBox.question(self, "删除记录", "确定删除这条生成记录吗？")
        if confirm != QMessageBox.StandardButton.Yes:
            return
        gen_id = rec.get("id")

        def _ok(_: Any) -> None:
            self._history = [h for h in self._history if h.get("id") != gen_id]
            self._render_history()

        def _err(message: str) -> None:
            self.ctx.toast(f"删除失败：{message}", "error", 3000)

        run_task(lambda: self.container.workbench.delete_generation(gen_id), on_ok=_ok, on_err=_err)

    def _view_history_images(self, rec: dict[str, Any]) -> None:
        output = rec.get("output") or {}
        images = output.get("images") if isinstance(output, dict) else None
        if not images:
            return
        record_prompt = str(rec.get("prompt") or "")
        enriched = []
        for img in images:
            item = dict(img)
            item["generation_id"] = rec.get("id")
            item.setdefault("prompt", record_prompt)
            enriched.append(item)
        self._latest_images = enriched
        if self._image_result_slot is not None:
            self._render_images_into_slot()
            if self._image_result_card is not None:
                QTimer.singleShot(30, lambda: self.scroll.ensureWidgetVisible(self._image_result_card))

    # ------------------------------------------------------------------ events
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.KeyPress and obj is self._chat_input:
            key = event.key()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (
                event.modifiers() & Qt.KeyboardModifier.ControlModifier
            ):
                self._send_chat()
                return True
        return super().eventFilter(obj, event)
