"""AI 3D 建模页（专业模式）：自然语言 → 本机 3D 脚本预览 → 确认执行 → 预览/导出。

页面只调用 ``container.ai_3d`` 提供的服务：探测 Blender、保存配置、规划脚本、
确认执行、取消、读取项目状态。执行在后台线程进行，取消按钮同时调用
``cancel(project_id)`` 并置位传入的取消事件；所有返回字段按 ``.get`` 容错读取。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
)

from ..widgets import (
    Card,
    ScrollPage,
    card_title,
    clear_layout,
    label,
    make_button,
)
from ..workers import run_task


class Ai3dPage(ScrollPage):
    """本机 AI 3D 建模工作流页面。"""

    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._loaded = False
        self._busy = False
        self._executing = False
        self._data: dict[str, Any] = {}
        self._projects: list[dict[str, Any]] = []
        self._project_id: str | None = None
        self._plan_id: str | None = None
        self._plan_result: dict[str, Any] = {}
        self._cancel_event: threading.Event | None = None
        self._latest_dir: str = ""
        self._latest_preview: str = ""
        self._latest_exports: dict[str, str] = {}
        self._latest_log: str = ""

        self._blender_edit: QLineEdit | None = None
        self._model_combo: QComboBox | None = None
        self._timeout_spin: QSpinBox | None = None
        self._project_combo: QComboBox | None = None
        self._prompt_edit: QPlainTextEdit | None = None
        self._preview_edit: QPlainTextEdit | None = None
        self._log_slot: QVBoxLayout | None = None
        self._preview_slot: QVBoxLayout | None = None
        self._exports_slot: QVBoxLayout | None = None
        self._execute_btn: Any = None
        self._cancel_btn: Any = None
        self._plan_btn: Any = None
        self._new_project_btn: Any = None

    # ------------------------------------------------------------- lifecycle
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self.reload(quiet=self._loaded)

    def refresh(self, force: bool = False) -> None:
        self.reload(quiet=self._loaded and not force)

    def mark_stale(self) -> None:
        self._loaded = False

    # ------------------------------------------------------------- helpers
    def _service(self) -> Any:
        return getattr(self.container, "ai_3d", None)

    def _notify(self, message: str, tone: str = "success") -> None:
        toast = getattr(self.ctx, "toast", None)
        if callable(toast):
            toast(message, tone, 3000)

    @staticmethod
    def _as_list(value: Any) -> list[Any]:
        return value if isinstance(value, list) else []

    def _blender(self) -> dict[str, Any]:
        blender = self._data.get("blender")
        return blender if isinstance(blender, dict) else {}

    def _config(self) -> dict[str, Any]:
        config = self._data.get("config")
        return config if isinstance(config, dict) else {}

    def _text_models(self) -> list[dict[str, Any]]:
        raw = self._data.get("models") or []
        return [m for m in raw if isinstance(m, dict)] if isinstance(raw, list) else []

    def _ready(self) -> tuple[bool, str]:
        blender = self._blender()
        if not bool(blender.get("available")):
            reason = str(blender.get("error") or "未检测到 Blender；可在下方手动指定 blender.exe 路径。")
            return False, reason
        if not self._text_models():
            return False, "没有可用的本机文本模型：请先在「模型广场」准备一个文本模型。"
        return True, ""

    def reload(self, quiet: bool = False) -> None:
        service = self._service()
        if service is None:
            self.error("AI 3D 建模服务尚未就绪。", retry=lambda: self.reload(quiet=False))
            return
        if not quiet:
            self.loading("正在读取 3D 建模环境…")
        self._busy = True

        def _ok(data: Any) -> None:
            self._busy = False
            self._data = data if isinstance(data, dict) else {}
            self._projects = self._as_list(self._data.get("projects"))
            if not self._project_id and self._projects:
                self._project_id = str(self._projects[0].get("project_id") or "")
            self._loaded = True
            self._render()
            if self._project_id:
                self._load_project(self._project_id)

        def _err(message: str) -> None:
            self._busy = False
            self._notify(f"读取 3D 建模状态失败：{message}", "error")
            self._render()

        run_task(service.status, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------- render
    def _render(self) -> None:
        self.clear()
        data = self._data or {}
        ready, ready_reason = self._ready()
        config = self._config()
        blender = self._blender()

        # 环境与配置卡
        env_card = Card()
        env_card.box.addWidget(card_title("建模环境"))
        blender_row = QHBoxLayout()
        blender_row.setSpacing(8)
        blender_row.addWidget(label("Blender 路径", "muted"))
        self._blender_edit = QLineEdit()
        self._blender_edit.setText(str(blender.get("path") or config.get("blender_path") or ""))
        self._blender_edit.setPlaceholderText("自动探测失败时，可手动选择 blender.exe")
        blender_row.addWidget(self._blender_edit, 1)
        browse_btn = make_button("浏览", "ghost", size="sm", icon_name="folder")
        browse_btn.clicked.connect(self._browse_blender)
        detect_btn = make_button("重新探测", "secondary", size="sm", icon_name="refresh")
        detect_btn.clicked.connect(self._detect_blender)
        blender_row.addWidget(browse_btn)
        blender_row.addWidget(detect_btn)
        env_card.box.addLayout(blender_row)

        model_row = QHBoxLayout()
        model_row.setSpacing(8)
        model_row.addWidget(label("文本模型", "muted"))
        self._model_combo = QComboBox()
        for model in self._text_models():
            name = str(model.get("name") or model.get("ref") or "未命名模型")
            self._model_combo.addItem(name, str(model.get("ref") or ""))
        selected = str(config.get("model_ref") or data.get("selected_model") or "")
        if selected:
            for i in range(self._model_combo.count()):
                if str(self._model_combo.itemData(i)) == selected:
                    self._model_combo.setCurrentIndex(i)
                    break
        model_row.addWidget(self._model_combo, 1)
        model_row.addStretch(1)
        env_card.box.addLayout(model_row)

        timeout_row = QHBoxLayout()
        timeout_row.setSpacing(8)
        timeout_row.addWidget(label("执行超时（秒）", "muted"))
        self._timeout_spin = QSpinBox()
        self._timeout_spin.setRange(10, 600)
        self._timeout_spin.setValue(max(10, min(600, int(config.get("timeout") or 120))))
        timeout_row.addWidget(self._timeout_spin)
        timeout_row.addStretch(1)
        env_card.box.addLayout(timeout_row)

        save_btn = make_button("保存配置", "primary", size="sm")
        save_btn.clicked.connect(self._save_config)
        env_actions = QHBoxLayout()
        env_actions.addStretch(1)
        env_actions.addWidget(save_btn)
        env_card.box.addLayout(env_actions)

        if not ready:
            warn = Card(flat=True)
            warn.box.addWidget(label(ready_reason, "warn", wrap=True))
            env_card.box.addWidget(warn)
        self.body.addWidget(env_card)

        # 项目选择卡
        project_card = Card()
        project_card.box.addWidget(card_title("项目"))
        project_row = QHBoxLayout()
        project_row.setSpacing(8)
        project_row.addWidget(label("当前项目", "muted"))
        self._project_combo = QComboBox()
        self._project_combo.addItem("（新需求，生成新项目）", "")
        for project in self._projects:
            pid = str(project.get("project_id") or "")
            name = str(project.get("title") or pid)
            self._project_combo.addItem(name, pid)
        if self._project_id:
            for i in range(self._project_combo.count()):
                if str(self._project_combo.itemData(i)) == self._project_id:
                    self._project_combo.setCurrentIndex(i)
                    break
        self._project_combo.currentIndexChanged.connect(self._select_project)
        project_row.addWidget(self._project_combo, 1)
        self._new_project_btn = make_button("新建项目", "secondary", size="sm")
        self._new_project_btn.clicked.connect(self._new_project)
        project_row.addWidget(self._new_project_btn)
        project_card.box.addLayout(project_row)
        self.body.addWidget(project_card)

        # 需求与脚本预览卡
        prompt_card = Card()
        prompt_card.box.addWidget(card_title("建模需求"))
        self._prompt_edit = QPlainTextEdit()
        self._prompt_edit.setPlaceholderText(
            "描述你想要的 3D 模型，例如：一个带圆角的小方桌，四条腿，木质纹理；可在上一条结果基础上继续补充修改。"
        )
        self._prompt_edit.setFixedHeight(96)
        prompt_card.box.addWidget(self._prompt_edit)

        self._plan_btn = make_button("生成脚本预览", "secondary", size="sm", icon_name="play")
        self._plan_btn.setEnabled(ready and not self._busy)
        self._plan_btn.clicked.connect(self._on_plan)
        prompt_actions = QHBoxLayout()
        prompt_actions.addStretch(1)
        prompt_actions.addWidget(self._plan_btn)
        prompt_card.box.addLayout(prompt_actions)
        self.body.addWidget(prompt_card)

        preview_card = Card()
        preview_card.box.addWidget(card_title("脚本预览（只读）"))
        self._preview_edit = QPlainTextEdit()
        self._preview_edit.setReadOnly(True)
        self._preview_edit.setPlaceholderText("生成脚本后，这里会显示可执行的预览内容；确认无误再点「确认并执行」。")
        self._preview_edit.setFixedHeight(160)
        if self._plan_id and str(self._plan_result.get("plan_id") or "") == self._plan_id:
            script = str(self._plan_result.get("script") or "")
            summary = str(self._plan_result.get("summary") or "")
            self._preview_edit.setPlainText(f"{summary}\n\n{script}" if summary else script)
        preview_card.box.addWidget(self._preview_edit)

        self._execute_btn = make_button("确认并执行", "primary", size="sm")
        self._execute_btn.setEnabled(ready and bool(self._plan_id) and not self._executing)
        self._execute_btn.clicked.connect(self._execute)
        self._cancel_btn = make_button("取消", "ghost", size="sm")
        self._cancel_btn.setEnabled(self._executing)
        self._cancel_btn.clicked.connect(self._cancel)
        exec_actions = QHBoxLayout()
        exec_actions.addStretch(1)
        exec_actions.addWidget(self._cancel_btn)
        exec_actions.addWidget(self._execute_btn)
        preview_card.box.addLayout(exec_actions)
        self.body.addWidget(preview_card)

        # 结果卡
        result_card = Card()
        result_card.box.addWidget(card_title("执行结果"))
        self._log_slot = QVBoxLayout()
        self._log_slot.setContentsMargins(0, 0, 0, 0)
        self._log_slot.setSpacing(6)
        result_card.box.addLayout(self._log_slot)
        self._preview_slot = QVBoxLayout()
        self._preview_slot.setContentsMargins(0, 0, 0, 0)
        self._preview_slot.setSpacing(6)
        result_card.box.addLayout(self._preview_slot)
        self._exports_slot = QVBoxLayout()
        self._exports_slot.setContentsMargins(0, 0, 0, 0)
        self._exports_slot.setSpacing(6)
        result_card.box.addLayout(self._exports_slot)
        self.body.addWidget(result_card)

        self._render_result(log=self._latest_log)
        self.add_stretch()

    # ------------------------------------------------------------- config actions
    def _browse_blender(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 Blender 可执行文件", "", "可执行文件 (*.exe)")
        if path and self._blender_edit is not None:
            self._blender_edit.setText(path)

    def _detect_blender(self) -> None:
        service = self._service()
        if service is None:
            return
        self._busy = True

        def _ok(result: Any) -> None:
            self._busy = False
            if isinstance(result, dict):
                self._data["blender"] = result
            self._notify("已重新探测 Blender")
            self._render()

        def _err(message: str) -> None:
            self._busy = False
            self._notify(f"探测 Blender 失败：{message}", "error")

        run_task(service.detect_blender, on_ok=_ok, on_err=_err)

    def _save_config(self) -> None:
        service = self._service()
        if service is None:
            return
        blender_path = self._blender_edit.text().strip() if self._blender_edit is not None else ""
        model_ref = str(self._model_combo.currentData() or "") if self._model_combo is not None else ""
        timeout = int(self._timeout_spin.value()) if self._timeout_spin is not None else 120
        payload = {"blender_path": blender_path, "model_ref": model_ref, "timeout": timeout}
        self._busy = True

        def _ok(_data: Any) -> None:
            self._busy = False
            self._notify("3D 建模配置已保存")
            self.reload(quiet=True)

        def _err(message: str) -> None:
            self._busy = False
            self._notify(f"保存配置失败：{message}", "error")

        run_task(lambda: service.save_config(payload), on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------- project actions
    def _select_project(self, _index: int) -> None:
        if self._project_combo is None:
            return
        pid = str(self._project_combo.currentData() or "")
        if pid != self._project_id:
            self._project_id = pid or None
            self._plan_id = None
            self._plan_result = {}
            if pid:
                self._load_project(pid)

    def _new_project(self) -> None:
        self._project_id = None
        self._plan_id = None
        self._plan_result = {}
        if self._project_combo is not None:
            self._project_combo.setCurrentIndex(0)
        self._notify("已切换到新需求，规划后将生成新项目。")

    def _load_project(self, project_id: str) -> None:
        service = self._service()
        if service is None:
            return

        def _ok(result: Any) -> None:
            if not isinstance(result, dict):
                return
            self._latest_dir = str(result.get("dir") or "")
            raw_exports = result.get("exports")
            self._latest_exports = (
                {str(k): str(v) for k, v in raw_exports.items()} if isinstance(raw_exports, dict) else {}
            )
            history = result.get("history")
            if isinstance(history, list) and history and isinstance(history[0], dict):
                self._latest_log = str(history[0].get("message") or self._latest_log)
            self._resolve_preview()
            self._render_result(log=self._latest_log)

        run_task(lambda: service.get_project(project_id), on_ok=_ok)

    # ------------------------------------------------------------- plan / execute
    def _current_prompt(self) -> str:
        return self._prompt_edit.toPlainText().strip() if self._prompt_edit is not None else ""

    def _on_plan(self) -> None:
        service = self._service()
        if service is None:
            return
        prompt = self._current_prompt()
        if not prompt:
            self._notify("先描述一下要建模的内容。", "warn")
            return
        model_ref = str(self._model_combo.currentData() or "") if self._model_combo is not None else ""
        self._busy = True

        def _ok(result: Any) -> None:
            self._busy = False
            if not isinstance(result, dict):
                self._notify("规划未返回有效结果。", "warn")
                return
            self._plan_result = result
            self._project_id = str(result.get("project_id") or self._project_id or "")
            self._plan_id = str(result.get("plan_id") or "")
            script = str(result.get("script") or "")
            summary = str(result.get("summary") or "")
            preview_text = f"{summary}\n\n{script}" if summary else script
            if self._preview_edit is not None:
                self._preview_edit.setPlainText(preview_text)
            self._notify("脚本预览已生成，确认后再执行。")
            self.reload(quiet=True)

        def _err(message: str) -> None:
            self._busy = False
            self._notify(f"生成脚本失败：{message}", "error")

        run_task(
            lambda: service.plan(prompt, project_id=self._project_id, model_ref=model_ref),
            on_ok=_ok,
            on_err=_err,
        )

    def _execute(self) -> None:
        service = self._service()
        if service is None or not self._project_id or not self._plan_id:
            return
        self._executing = True
        self._cancel_event = threading.Event()
        self._render()

        def _ok(result: Any) -> None:
            self._executing = False
            self._cancel_event = None
            self._apply_result(result)
            self._render()

        def _err(message: str) -> None:
            self._executing = False
            self._cancel_event = None
            self._notify(f"执行失败：{message}", "error")
            self._render()

        def _run() -> Any:
            approval = service.approve(self._project_id, self._plan_id)
            return service.execute(
                self._project_id,
                self._plan_id,
                approved=True,
                approval_token=str(approval["approval_token"]),
                cancel_event=self._cancel_event,
            )

        run_task(_run, on_ok=_ok, on_err=_err)

    def _cancel(self) -> None:
        service = self._service()
        if service is None or not self._project_id:
            return
        if self._cancel_event is not None:
            self._cancel_event.set()
        run_task(
            lambda: service.cancel(self._project_id),
            on_ok=lambda _: self._notify("已请求取消当前任务。"),
        )

    # ------------------------------------------------------------- result render
    def _resolve_preview(self) -> None:
        self._latest_preview = ""
        preview_name = str(self._latest_exports.get("preview") or "")
        if preview_name and self._latest_dir:
            candidate = Path(self._latest_dir) / preview_name
            if candidate.is_file():
                self._latest_preview = str(candidate)

    def _apply_result(self, result: Any) -> None:
        if not isinstance(result, dict):
            return
        self._latest_dir = str(result.get("dir") or self._latest_dir)
        raw_exports = result.get("exports")
        self._latest_exports = {str(k): str(v) for k, v in raw_exports.items()} if isinstance(raw_exports, dict) else {}
        self._resolve_preview()
        success = result.get("success", result.get("status"))
        log = str(result.get("log") or "")
        if log:
            self._latest_log = log
        self._plan_id = None
        if success in {False, "failed", "cancelled"}:
            self._notify("建模任务未成功，可查看日志。", "warn")
        elif log:
            self._notify("建模任务已完成。")
        self._render_result(log=self._latest_log)

    def _render_result(self, log: str = "") -> None:
        if self._log_slot is not None:
            clear_layout(self._log_slot)
            if log:
                self._log_slot.addWidget(label(log, "small", wrap=True, selectable=True))
            elif self._latest_preview or self._latest_exports:
                self._log_slot.addWidget(label("上次执行结果如下。", "muted", wrap=True))
            else:
                self._log_slot.addWidget(label("执行日志和结果会显示在这里。", "muted", wrap=True))

        if self._preview_slot is not None:
            clear_layout(self._preview_slot)
            if self._latest_preview and Path(self._latest_preview).is_file():
                pix = QPixmap(self._latest_preview)
                if not pix.isNull():
                    shown = pix.scaledToWidth(min(480, pix.width()), Qt.TransformationMode.SmoothTransformation)
                    pic = QLabel()
                    pic.setPixmap(shown)
                    pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    self._preview_slot.addWidget(pic)
            elif self._latest_preview:
                self._preview_slot.addWidget(label(f"预览图：{self._latest_preview}", "small", selectable=True))

        if self._exports_slot is not None:
            clear_layout(self._exports_slot)
            if not self._latest_exports:
                return
            self._exports_slot.addWidget(label("导出文件", "muted"))
            for key, filename in self._latest_exports.items():
                if key == "preview":
                    continue
                row = QHBoxLayout()
                row.setSpacing(6)
                row.addWidget(label(str(filename), "small", selectable=True), 1)
                open_btn = make_button("打开目录", "ghost", size="sm", icon_name="folder")
                open_btn.clicked.connect(lambda _=False, p=filename: self._open_parent(p))
                row.addWidget(open_btn)
                self._exports_slot.addLayout(row)

    def _open_parent(self, filename: str) -> None:
        parent = Path(self._latest_dir) if self._latest_dir else Path(filename).parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(parent)))
