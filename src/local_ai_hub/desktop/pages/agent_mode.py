"""Simple-mode Agent page ("交给 AI", v0.27.0).

The page is intentionally task-first: the user describes the outcome, picks an
optional working folder, and then watches a task timeline with one approval
card for every change.  All calls go through ``container.agent_mode`` on worker
threads so the GUI stays responsive.
"""

from __future__ import annotations

import contextlib
from typing import Any

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
)

from ..widgets import Card, ScrollPage, badge, label, make_button
from ..workers import run_task

KIND_LABELS = {
    "model": "下载模型",
    "tool": "安装工具",
    "skill": "安装技能",
    "mcp": "连接 MCP",
    "config": "修改配置",
    "engine": "执行方式",
    "file_read": "读取文件",
    "file_write": "修改文件",
    "search": "搜索文件",
    "command": "运行命令",
    "command_done": "命令结束",
    "engine_status": "引擎状态",
    "engine_output": "引擎输出",
    "engine_result": "引擎完成",
    "tool_result": "工具结果",
    "approval": "等待确认",
    "blocked": "安全拦截",
    "error": "错误",
    "step": "步骤",
    "retry": "重试",
    "pause": "暂停",
    "cancel": "取消",
}
TIMELINE_ICON_TONES = {
    "ok": ("✓", "green"),
    "running": ("…", "blue"),
    "warn": ("!", "amber"),
    "error": ("✗", "red"),
    "info": ("·", "gray"),
}
STATUS_TONES = {
    "pending": ("待开始", "gray"),
    "running": ("进行中", "blue"),
    "done": ("已完成", "green"),
    "failed": ("失败", "red"),
    "skipped": ("已跳过", "gray"),
}
TASK_STATUS_LABELS = {
    "planning": "正在理解需求",
    "awaiting_approval": "等待你的同意",
    "awaiting_second_confirm": "需要再次确认",
    "awaiting_action_confirm": "等待你确认操作",
    "running": "正在执行",
    "paused": "已暂停",
    "completed": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
    "rolled_back": "已回滚",
}


def _clear_layout(layout: Any) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
        child = item.layout()
        if child is not None:
            _clear_layout(child)


class SimpleAgentPage(ScrollPage):
    """Entry point for Agent mode: requirement input + task timeline + approval."""

    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._task: dict[str, Any] | None = None
        self._seq = 0
        self._busy_plan = False
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(450)
        self._poll_timer.timeout.connect(self._poll)
        self._build()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        hero = Card(margins=(24, 20, 24, 20), spacing=8)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(badge("Agent 模式", "blue"))
        head.addWidget(label("夸克式一句话，交给 AI 安排", "muted"))
        head.addStretch(1)
        hero.box.addLayout(head)
        hero.box.addWidget(label("交给 AI", "h1"))
        hero.box.addWidget(
            label(
                "直接告诉 AI 你想完成什么。它会先检查电脑里已有的模型和工具，把需要下载、安装或修改配置的步骤列成一张清单，经你同意后再执行，并交付结果文件。",  # noqa: E501
                "muted",
                wrap=True,
            )
        )
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("例如：帮我做一张新年活动海报，并在当前文件夹生成成品")
        self.input.setMinimumHeight(92)
        self.input.setMaximumHeight(140)
        hero.box.addWidget(self.input)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        self.workdir_edit = QLineEdit()
        self.workdir_edit.setPlaceholderText("工作目录（可选，默认使用应用的任务工作区）")
        browse = make_button("选择文件夹", "ghost", size="sm", icon_name="folder")
        browse.clicked.connect(self._choose_dir)
        dir_row.addWidget(self.workdir_edit, 1)
        dir_row.addWidget(browse)
        hero.box.addLayout(dir_row)

        self.examples_row = QHBoxLayout()
        self.examples_row.setSpacing(6)
        hero.box.addLayout(self.examples_row)

        submit_row = QHBoxLayout()
        submit_row.setSpacing(8)
        self.submit_btn = make_button("交给 AI 安排", "primary", icon_name="play")
        self.submit_btn.setMinimumHeight(38)
        self.submit_btn.clicked.connect(self._submit)
        self.status_label = label("只读检查会自动进行；下载、安装、改配置都会先问你。", "small", wrap=True)
        submit_row.addWidget(self.submit_btn)
        submit_row.addWidget(self.status_label, 1)
        hero.box.addLayout(submit_row)
        self.body.addWidget(hero)
        self._fill_examples()

        self.task_card = Card(margins=(20, 16, 20, 16), spacing=8)
        self.task_layout = QVBoxLayout()
        self.task_layout.setSpacing(8)
        self.task_card.box.addLayout(self.task_layout)
        self.task_layout.addWidget(label("还没有任务。写一句需求，或点上面的示例试试。", "muted", wrap=True))
        self.body.addWidget(self.task_card)

        self.approval_card = Card(margins=(20, 16, 20, 16), spacing=8)
        self.approval_layout = QVBoxLayout()
        self.approval_layout.setSpacing(8)
        self.approval_card.box.addLayout(self.approval_layout)
        self.approval_card.hide()
        self.body.addWidget(self.approval_card)

        self.action_card = Card(margins=(20, 16, 20, 16), spacing=8)
        self.action_layout = QVBoxLayout()
        self.action_layout.setSpacing(8)
        self.action_card.box.addLayout(self.action_layout)
        self.action_card.hide()
        self.body.addWidget(self.action_card)

        self.control_card = Card(margins=(20, 16, 20, 16), spacing=8)
        self.control_layout = QVBoxLayout()
        self.control_layout.setSpacing(8)
        self.control_card.box.addLayout(self.control_layout)
        self.control_card.hide()
        self.body.addWidget(self.control_card)

        self.history_card = Card(margins=(20, 16, 20, 16), spacing=8)
        self.history_layout = QVBoxLayout()
        self.history_layout.setSpacing(6)
        self.history_card.box.addLayout(self.history_layout)
        self.body.addWidget(self.history_card)
        self.add_stretch()
        self._render_history()

    def _fill_examples(self) -> None:
        _clear_layout(self.examples_row)
        examples = []
        if self.container is not None:
            with contextlib.suppress(Exception):
                examples = self.container.agent_mode.examples()
        if not examples:
            examples = ["帮我做一张新年活动海报", "帮我做一个个人作品集网页"]
        self.examples_row.addWidget(label("试试：", "small"))
        for text in examples[:3]:
            btn = make_button(text, "ghost", size="sm")
            btn.clicked.connect(lambda _=False, value=text: self.input.setPlainText(value))
            self.examples_row.addWidget(btn)
        self.examples_row.addStretch(1)

    def on_show(self, params: dict[str, Any] | None = None) -> None:
        params = params or {}
        if params.get("requirement"):
            self.input.setPlainText(str(params["requirement"]))
        self._poll_timer.start()
        self._render_history()
        if self._task and self._task.get("id"):
            self._fetch_task(self._task["id"], quiet=True)

    def on_hide(self) -> None:
        self._poll_timer.stop()

    # --------------------------------------------------------------- actions
    def _choose_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择任务工作目录", self.workdir_edit.text() or "")
        if path:
            self.workdir_edit.setText(path)

    def _submit(self) -> None:
        if self._busy_plan or self.container is None:
            return
        requirement = self.input.toPlainText().strip()
        if not requirement:
            self.status_label.setText("请先写一句你想让 AI 做什么。")
            return
        workdir = self.workdir_edit.text().strip() or None
        self._busy_plan = True
        self.submit_btn.setEnabled(False)
        self.status_label.setText("正在理解你的需求并检查本机情况…")
        self._seq += 1
        seq = self._seq

        def _ok(task: dict[str, Any]) -> None:
            if seq != self._seq:
                return
            self._busy_plan = False
            self.submit_btn.setEnabled(True)
            self._task = task
            self.status_label.setText("计划已生成，请查看并确认。")
            self._render_task()
            self._render_history()
            self._poll_timer.start()

        def _err(message: str) -> None:
            if seq != self._seq:
                return
            self._busy_plan = False
            self.submit_btn.setEnabled(True)
            self.status_label.setText(f"没能生成计划：{message}")

        run_task(lambda: self.container.agent_mode.plan(requirement, workdir), on_ok=_ok, on_err=_err)

    def _task_id(self) -> str:
        return str((self._task or {}).get("id") or "")

    def _call_control(self, method: str, *args: Any, **kwargs: Any) -> None:
        task_id = self._task_id()
        if not task_id or self.container is None:
            return
        self.status_label.setText("正在处理…")

        def _ok(task: dict[str, Any]) -> None:
            self._task = task
            self.status_label.setText(TASK_STATUS_LABELS.get(str(task.get("status")), ""))
            self._render_task()
            self._render_history()
            if self._poll_timer.isActive() is False and task.get("status") in {
                "running",
                "awaiting_approval",
                "awaiting_second_confirm",
                "awaiting_action_confirm",
                "paused",
            }:  # noqa: E501
                self._poll_timer.start()

        def _err(message: str) -> None:
            self.status_label.setText(f"操作没成功：{message}")

        fn = getattr(self.container.agent_mode, method)
        run_task(lambda: fn(task_id, *args, **kwargs), on_ok=_ok, on_err=_err)

    def _approve(self, mode: str, second: bool = False) -> None:
        self._call_control("approve", mode, second_confirmed=second)

    def _confirm_action(self, allow: bool) -> None:
        self._call_control("confirm_action", allow=allow)

    def _rollback(self) -> None:
        if (
            QMessageBox.question(
                self,
                "回滚更改",
                "会撤销这个任务做过的配置/技能/MCP 更改，并删除或恢复工作区中由该任务新建/修改的文件"
                "（工具安装与模型下载可能仍需手动处理），确定回滚吗？",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self._call_control("rollback")

    def _continue_engine(self) -> None:
        if self.container is None or not self._task:
            return
        info = self.container.agent_mode.continue_in_engine_info(self._task)
        workspace = str(info.get("workspace") or "")
        command = str(info.get("continue_command") or info.get("launch_command") or "")
        if command:
            with contextlib.suppress(Exception):
                QApplication.clipboard().setText(command)
            self.status_label.setText("已复制继续命令，并打开任务工作区。")
        if workspace:
            QDesktopServices.openUrl(QUrl.fromLocalFile(workspace))

    # --------------------------------------------------------------- polling
    def _fetch_task(self, task_id: str, quiet: bool = False) -> None:
        if self.container is None:
            return

        def _ok(task: dict[str, Any]) -> None:
            if self._task and self._task.get("id") == task_id:
                self._task = task
                self._render_task()
                if task.get("status") not in {"running", "paused", "planning", "awaiting_action_confirm"}:
                    self._render_history()

        def _err(_message: str) -> None:
            if not quiet:
                self.status_label.setText("暂时无法刷新任务状态。")

        run_task(lambda: self.container.agent_mode.get_task(task_id), on_ok=_ok, on_err=_err)

    def _poll(self) -> None:
        if not self._task or not self._task.get("id"):
            return
        status = self._task.get("status")
        if status in {"completed", "failed", "cancelled", "rolled_back"}:
            self._poll_timer.stop()
            return
        self._fetch_task(str(self._task["id"]), quiet=True)

    # --------------------------------------------------------------- render
    def _render_task(self) -> None:
        _clear_layout(self.task_layout)
        _clear_layout(self.approval_layout)
        _clear_layout(self.action_layout)
        _clear_layout(self.control_layout)
        task = self._task
        if not task:
            self.task_card.box.addWidget(label("还没有任务。写一句需求，或点上面的示例试试。", "muted", wrap=True))
            self.approval_card.hide()
            self.action_card.hide()
            self.control_card.hide()
            return
        understanding = task.get("understanding") or {}
        engine = task.get("engine") or {}
        status = str(task.get("status") or "")
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("任务进度", "h2"))
        tone = {"completed": "green", "failed": "red", "rolled_back": "amber", "cancelled": "gray"}.get(status, "blue")
        top.addWidget(badge(TASK_STATUS_LABELS.get(status, status), tone))
        top.addStretch(1)
        top.addWidget(label(f"任务 {task.get('id', '')}", "small"))
        self.task_layout.addLayout(top)
        self.task_layout.addWidget(label(str(task.get("requirement") or ""), "h3", wrap=True))

        understand_card = Card(flat=True, margins=(14, 12, 14, 12), spacing=4)
        understand_card.box.addWidget(label(f"目标：{understanding.get('goal', '')}", "h3", wrap=True))
        understand_card.box.addWidget(label(str(understanding.get("summary") or ""), "muted", wrap=True))
        steps = understanding.get("steps") or []
        if steps:
            understand_card.box.addWidget(label("计划：" + " → ".join(str(s) for s in steps[:6]), "small", wrap=True))
        plan_note = "根据本机情况自动规划" if understanding.get("planner") == "rules" else "已结合本地模型理解"
        engine_meta = []
        if engine.get("kind") == "external":
            engine_meta.append(f"引擎 {engine.get('name', '')}")
            if engine.get("version"):
                engine_meta.append(str(engine["version"]))
            if engine.get("auth_detail"):
                engine_meta.append(str(engine["auth_detail"]))
        elif engine.get("kind") == "builtin":
            engine_meta.append("内置本地 AI 助手" if understanding.get("category") != "image" else "本机画图模型")
        engine_line = " · ".join(str(x) for x in engine_meta if x)
        understand_card.box.addWidget(
            label(
                f"规划方式：{plan_note} · 执行方式：{engine_line or engine.get('name', '内置执行器')}",
                "small",
                wrap=True,
            )
        )
        if engine.get("reason"):
            understand_card.box.addWidget(label(str(engine["reason"]), "small", wrap=True))
        if engine.get("command_preview"):
            understand_card.box.addWidget(
                label(f"引擎命令：{engine['command_preview']}", "small", wrap=True, selectable=True)
            )
        self.task_layout.addWidget(understand_card)

        self.task_layout.addWidget(label("步骤清单", "h3"))
        for item in task.get("items") or []:
            row = Card(flat=True, margins=(12, 10, 12, 10), spacing=4)
            head = QHBoxLayout()
            head.setSpacing(6)
            text, item_tone = STATUS_TONES.get(str(item.get("status")), (str(item.get("status")), "gray"))
            head.addWidget(badge(KIND_LABELS.get(str(item.get("kind")), str(item.get("kind"))), "blue"))
            head.addWidget(label(str(item.get("title") or ""), "h3", wrap=True), 1)
            if not item.get("required"):
                head.addWidget(badge("可选", "gray"))
            if item.get("requires_admin"):
                head.addWidget(badge("需管理员", "amber"))
            if item.get("runs_third_party"):
                head.addWidget(badge("第三方", "amber"))
            head.addWidget(badge(text, item_tone))
            row.box.addLayout(head)
            row.box.addWidget(label(str(item.get("purpose") or ""), "muted", wrap=True))
            meta_bits = [str(item.get("source") or "")]
            if item.get("size_mb"):
                meta_bits.append(f"约 {item['size_mb']} MB")
            if item.get("eta_seconds"):
                meta_bits.append(
                    f"预计 {max(1, int(item['eta_seconds']) // 60)} 分钟内"
                    if int(item["eta_seconds"]) >= 60
                    else f"预计 {int(item['eta_seconds'])} 秒"
                )
            row.box.addWidget(label(" · ".join(b for b in meta_bits if b), "small", wrap=True))
            row.box.addWidget(label(str(item.get("risk") or ""), "small", wrap=True))
            if item.get("error"):
                row.box.addWidget(label(f"失败原因：{item['error']}", "small", wrap=True))
            for repair in item.get("repair_steps") or []:
                row.box.addWidget(label(f"建议：{repair}", "small", wrap=True))
            if item.get("result"):
                row.box.addWidget(label(f"结果：{item['result']}", "small", wrap=True))
            for cmd in (item.get("commands") or [])[-3:]:
                if isinstance(cmd, dict):
                    code = cmd.get("exit_code")
                    code_text = f"，退出码 {code}" if code is not None else ""
                    row.box.addWidget(
                        label(f"命令：{cmd.get('command', '')}{code_text}", "small", wrap=True, selectable=True)
                    )
            self.task_layout.addWidget(row)

        result = task.get("result") or {}
        if task.get("error"):
            self.task_layout.addWidget(label(f"错误：{task['error']}", "small", wrap=True))
        for repair in task.get("repair_steps") or []:
            self.task_layout.addWidget(label(f"准备/修复建议：{repair}", "small", wrap=True))
        if result.get("summary"):
            result_card = Card(flat=True, margins=(14, 12, 14, 12), spacing=4)
            result_card.box.addWidget(label("结果摘要", "h3"))
            result_card.box.addWidget(label(str(result["summary"]), "muted", wrap=True))
            for path in result.get("artifacts") or task.get("artifacts") or []:
                result_card.box.addWidget(label(str(path), "small", wrap=True, selectable=True))
            if result.get("commands"):
                result_card.box.addWidget(
                    label(
                        "执行记录："
                        + "；".join(
                            f"{c.get('command')}（退出码 {c.get('exit_code')}）"
                            for c in result["commands"][-5:]
                            if isinstance(c, dict)
                        ),
                        "small",
                        wrap=True,
                        selectable=True,
                    )
                )
            self.task_layout.addWidget(result_card)

        timeline = task.get("timeline") or []
        if timeline:
            tl_card = Card(flat=True, margins=(14, 12, 14, 12), spacing=4)
            tl_card.box.addWidget(label("实时时间线", "h3"))
            for entry in timeline[-12:]:
                icon, tone = TIMELINE_ICON_TONES.get(str(entry.get("status") or "info"), ("·", "gray"))
                kind_label = KIND_LABELS.get(str(entry.get("kind") or ""), str(entry.get("kind") or "动态"))
                prefix = f"{icon} [{kind_label}]"
                extra = []
                if entry.get("exit_code") is not None:
                    extra.append(f"退出码 {entry['exit_code']}")
                if entry.get("duration_ms") is not None:
                    extra.append(f"{entry['duration_ms']} ms")
                text = f"{prefix} {entry.get('message') or ''}" + (f"（{'，'.join(extra)}）" if extra else "")
                tl_card.box.addWidget(label(text, "small", wrap=True, selectable=True))
            self.task_layout.addWidget(tl_card)

        self._render_action_confirm(task, status)
        self._render_approval(task, status)
        self._render_controls(task, status)
        self._render_history()

    def _render_action_confirm(self, task: dict[str, Any], status: str) -> None:
        if status != "awaiting_action_confirm":
            self.action_card.hide()
            return
        conf = task.get("pending_confirmation") or {}
        self.action_card.show()
        self.action_layout.addWidget(label("需要你确认后继续", "h2"))
        self.action_layout.addWidget(
            label("AI 想执行一个可能改动文件或运行命令的操作，已暂停等待你确认：", "muted", wrap=True)
        )
        self.action_layout.addWidget(label(f"• {conf.get('title') or '待确认操作'}", "h3", wrap=True))
        if conf.get("detail") and conf.get("detail") != conf.get("title"):
            self.action_layout.addWidget(label(str(conf["detail"]), "small", wrap=True))
        if conf.get("command"):
            self.action_layout.addWidget(label(f"命令：{conf['command']}", "small", wrap=True, selectable=True))
        if conf.get("path"):
            self.action_layout.addWidget(label(f"路径：{conf['path']}", "small", wrap=True, selectable=True))
        row = QHBoxLayout()
        row.setSpacing(8)
        allow_btn = make_button("允许并继续", "primary")
        allow_btn.clicked.connect(lambda _=False: self._confirm_action(True))
        deny_btn = make_button("拒绝并停止", "ghost")
        deny_btn.clicked.connect(lambda _=False: self._confirm_action(False))
        row.addWidget(allow_btn)
        row.addWidget(deny_btn)
        row.addStretch(1)
        self.action_layout.addLayout(row)

    def _render_approval(self, task: dict[str, Any], status: str) -> None:
        if status not in {"awaiting_approval", "awaiting_second_confirm"}:
            self.approval_card.hide()
            return
        self.approval_card.show()
        self.approval_layout.addWidget(label("需要你的同意", "h2"))
        if status == "awaiting_second_confirm":
            self.approval_layout.addWidget(
                label("以下步骤需要管理员权限或会运行第三方代码，请阅读风险后再确认：", "small", wrap=True)
            )
            for item in task.get("items") or []:
                if item.get("requires_admin") or item.get("runs_third_party"):
                    self.approval_layout.addWidget(
                        label(f"• {item.get('title')}：{item.get('risk')}", "small", wrap=True)
                    )
            check = QCheckBox("我已了解以上风险，确认继续")
            self.approval_layout.addWidget(check)
            row = QHBoxLayout()
            row.setSpacing(8)
            confirm_btn = make_button("确认并继续", "primary")
            confirm_btn.setEnabled(False)
            check.toggled.connect(confirm_btn.setEnabled)
            pending_mode = str((task.get("approval") or {}).get("pending_mode") or "all")
            confirm_btn.clicked.connect(lambda _=False: self._approve(pending_mode, second=True))
            cancel_btn = make_button("取消任务", "ghost")
            cancel_btn.clicked.connect(lambda: self._call_control("cancel"))
            row.addWidget(confirm_btn)
            row.addWidget(cancel_btn)
            row.addStretch(1)
            self.approval_layout.addLayout(row)
            return
        self.approval_layout.addWidget(
            label("只读检查已经自动完成。下面是需要改动电脑的步骤，点同意后才会执行：", "muted", wrap=True)
        )
        for item in task.get("items") or []:
            if item.get("status") != "pending":
                continue
            if item.get("kind") in {"model", "tool", "skill", "mcp", "config", "engine"}:
                self.approval_layout.addWidget(label(f"• {item.get('title')}：{item.get('risk')}", "small", wrap=True))
        row = QHBoxLayout()
        row.setSpacing(8)
        approve_all = make_button("同意并继续", "primary")
        approve_all.clicked.connect(lambda _=False: self._approve("all"))
        necessary = make_button("只装必要项", "secondary")
        necessary.clicked.connect(lambda _=False: self._approve("necessary"))
        cancel = make_button("取消", "ghost")
        cancel.clicked.connect(lambda: self._call_control("cancel"))
        row.addWidget(approve_all)
        row.addWidget(necessary)
        row.addWidget(cancel)
        row.addStretch(1)
        self.approval_layout.addLayout(row)

    def _render_controls(self, task: dict[str, Any], status: str) -> None:
        self.control_card.show()
        row = QHBoxLayout()
        row.setSpacing(8)
        engine = task.get("engine") or {}
        if status == "running":
            pause_btn = make_button("暂停", "secondary", size="sm")
            pause_btn.clicked.connect(lambda: self._call_control("pause"))
            cancel_btn = make_button("取消", "ghost", size="sm")
            cancel_btn.clicked.connect(lambda: self._call_control("cancel"))
            row.addWidget(pause_btn)
            row.addWidget(cancel_btn)
        elif status == "paused":
            resume_btn = make_button("继续", "primary", size="sm")
            resume_btn.clicked.connect(lambda: self._call_control("resume"))
            cancel_btn = make_button("取消", "ghost", size="sm")
            cancel_btn.clicked.connect(lambda: self._call_control("cancel"))
            row.addWidget(resume_btn)
            row.addWidget(cancel_btn)
        elif status == "awaiting_action_confirm":
            cancel_btn = make_button("取消任务", "ghost", size="sm")
            cancel_btn.clicked.connect(lambda: self._call_control("cancel"))
            row.addWidget(cancel_btn)
        elif status in {"failed", "cancelled"}:
            retry_btn = make_button("重试", "primary", size="sm")
            retry_btn.clicked.connect(lambda: self._call_control("retry"))
            row.addWidget(retry_btn)
        if status in {"completed", "failed", "rolled_back"}:
            if status in {"completed", "failed", "cancelled", "rolled_back"} and engine.get("kind") == "external":
                engine_btn = make_button(f"在 {engine.get('name', '编程助手')} 中继续", "secondary", size="sm")
                engine_btn.clicked.connect(self._continue_engine)
                row.addWidget(engine_btn)
            rerun = make_button("重新运行", "secondary", size="sm")
            rerun.clicked.connect(self._rerun)
            row.addWidget(rerun)
            rollback_btn = make_button("回滚更改", "ghost", size="sm")
            rollback_btn.clicked.connect(self._rollback)
            row.addWidget(rollback_btn)
        row.addStretch(1)
        self.control_layout.addLayout(row)

    def _rerun(self) -> None:
        task = self._task or {}
        if not task.get("requirement") or self.container is None:
            return
        self._busy_plan = True
        self.submit_btn.setEnabled(False)
        self.status_label.setText("正在重新规划…")
        self._seq += 1
        seq = self._seq

        def _ok(new_task: dict[str, Any]) -> None:
            if seq != self._seq:
                return
            self._busy_plan = False
            self.submit_btn.setEnabled(True)
            self._task = new_task
            self.status_label.setText("已生成新的计划，请查看并确认。")
            self._render_task()
            self._render_history()

        def _err(message: str) -> None:
            if seq != self._seq:
                return
            self._busy_plan = False
            self.submit_btn.setEnabled(True)
            self.status_label.setText(f"重新规划失败：{message}")

        run_task(
            lambda: self.container.agent_mode.plan(str(task["requirement"]), task.get("workdir") or None),
            on_ok=_ok,
            on_err=_err,
        )

    def _render_history(self) -> None:
        _clear_layout(self.history_layout)
        self.history_layout.addWidget(label("历史任务", "h2"))
        items: list[dict[str, Any]] = []
        if self.container is not None:
            with contextlib.suppress(Exception):
                items = self.container.agent_mode.list_tasks(20)
        if not items:
            self.history_layout.addWidget(
                label("还没有历史任务。完成后会出现在这里，可重新打开或回滚。", "muted", wrap=True)
            )
            return
        for summary in items[:10]:
            row = QHBoxLayout()
            row.setSpacing(8)
            status = str(summary.get("status") or "")
            row.addWidget(
                badge(
                    TASK_STATUS_LABELS.get(status, status), {"completed": "green", "failed": "red"}.get(status, "gray")
                )
            )
            text = str(summary.get("requirement") or "")
            if len(text) > 36:
                text = text[:36] + "…"
            row.addWidget(label(text, "small", wrap=True), 1)
            open_btn = make_button("查看", "ghost", size="sm")
            task_id = str(summary.get("id") or "")
            open_btn.clicked.connect(lambda _=False, tid=task_id: self._open_history(tid))
            row.addWidget(open_btn)
            self.history_layout.addLayout(row)

    def _open_history(self, task_id: str) -> None:
        if self.container is None:
            return

        def _ok(task: dict[str, Any]) -> None:
            self._task = task
            self._render_task()

        run_task(
            lambda: self.container.agent_mode.get_task(task_id),
            on_ok=_ok,
            on_err=lambda msg: self.status_label.setText(msg),
        )

    def refresh(self, force: bool = False) -> None:
        self._render_history()
        if self._task and self._task.get("id"):
            self._fetch_task(str(self._task["id"]), quiet=True)


__all__ = ["SimpleAgentPage"]
