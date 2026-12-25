"""Deployment center page: live list of deployment jobs with 7-stage progress."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from ..base import BasePage
from ..dialogs import DeploymentDetailDialog
from ..widgets import (
    Card,
    ProgressBar,
    RUNTIME_LABEL,
    ScrollPage,
    badge,
    card_title,
    fmt_time,
    label,
    make_button,
    status_meta,
)
from ..workers import run_task

ACTIVE_STATUSES = {"queued", "running"}


def _current_stage_detail(dep: dict[str, Any]) -> str:
    """Detail text of the stage currently running (carries size / speed text)."""

    stages = dep.get("stages") or []
    current = dep.get("current_stage")
    cur = next((s for s in stages if s.get("id") == current), None)
    return str(cur.get("detail") or "") if cur else ""


class DeployPage(ScrollPage):
    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._loaded = False
        self._fetching = False
        self._signature: Any = None
        self._deployments: list[dict[str, Any]] = []
        self._logs_on = False
        self._poll = QTimer(self)
        self._poll.setInterval(1200)
        self._poll.timeout.connect(lambda: self._fetch(quiet=True))

    def on_show(self, params: dict[str, Any] | None = None) -> None:
        if not self._loaded:
            self.loading("正在读取部署任务…")
        self._fetch(quiet=self._loaded)
        self._poll.start()

    def on_hide(self) -> None:
        self._poll.stop()

    def refresh(self) -> None:
        self._signature = None
        self._fetch(quiet=True)

    def _fetch(self, quiet: bool = False) -> None:
        if self._fetching:
            return
        self._fetching = True

        def _work() -> dict[str, Any]:
            deps = self.container.engine.list_deployments(limit=50)
            logs_on = bool(self.container.settings.effective_features().get("deployment_logs"))
            return {"deployments": deps, "logs_on": logs_on}

        def _ok(data: Any) -> None:
            self._fetching = False
            deps = data.get("deployments") or []
            logs_on = bool(data.get("logs_on"))
            sig = (
                logs_on,
                tuple(
                    (
                        d.get("id"),
                        d.get("status"),
                        d.get("progress"),
                        d.get("current_stage"),
                        _current_stage_detail(d),
                        d.get("error"),
                        d.get("finished_at"),
                    )
                    for d in deps
                ),
            )
            active = any(d.get("status") in ACTIVE_STATUSES for d in deps)
            if not active:
                self._poll.stop()
            if sig == self._signature and self._loaded:
                return
            self._signature = sig
            self._loaded = True
            self._deployments = deps
            self._logs_on = logs_on
            self._render()

        def _err(message: str) -> None:
            self._fetching = False
            if not self._loaded:
                self.error(message, retry=lambda: self.refresh())

        run_task(_work, on_ok=_ok, on_err=_err, on_done=lambda: setattr(self, "_fetching", False))

    # ------------------------------------------------------------------ render
    def _render(self) -> None:
        scrollbar = self.scroll.verticalScrollBar()
        old_value = scrollbar.value()
        self.clear()

        head = Card()
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label("部署任务", "h2"))
        active_count = sum(1 for d in self._deployments if d.get("status") in ACTIVE_STATUSES)
        if active_count:
            row.addWidget(badge(f"{active_count} 个进行中", "blue"))
        row.addStretch(1)
        refresh_btn = make_button("刷新", "secondary", size="sm", icon_name="refresh")
        refresh_btn.clicked.connect(self.refresh)
        row.addWidget(refresh_btn)
        head.layout.addLayout(row)
        head.layout.addWidget(
            label(
                "每个部署依次执行「环境预检 → 准备运行时 → 下载模型 → 配置与扩展 → 安装依赖 → 启动服务 → 服务验证」七个阶段，任务在工作线程中运行，可随时取消。",
                "muted",
                wrap=True,
            )
        )
        self.body.addWidget(head)

        if not self._deployments:
            self.empty("还没有部署任务", "前往「模型广场」或「四档位方案」挑选模型，点击「一键部署」后任务会出现在这里。")
        else:
            for dep in self._deployments:
                self.body.addWidget(self._dep_card(dep))
        self.add_stretch()
        if old_value:
            QTimer.singleShot(0, lambda: scrollbar.setValue(min(old_value, scrollbar.maximum())))

    def _dep_card(self, dep: dict[str, Any]) -> Card:
        status = str(dep.get("status") or "")
        st_label, st_tone = status_meta(status)
        card = Card()
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label(str(dep.get("model_name") or dep.get("model_id") or "未知模型"), "h2"))
        top.addWidget(badge(st_label, st_tone))
        runtime = str(dep.get("runtime") or "")
        top.addWidget(badge(RUNTIME_LABEL.get(runtime, runtime or "—"), "gray"))
        top.addStretch(1)
        top.addWidget(label(fmt_time(dep.get("created_at")), "small"))
        card.layout.addLayout(top)

        card.layout.addWidget(label(f"任务 ID：{dep.get('id')} · 模型 ID：{dep.get('model_id')}", "small", selectable=True))

        progress = int(dep.get("progress") or 0)
        prow = QHBoxLayout()
        prow.setSpacing(12)
        tone = {"running": "blue", "succeeded": "green", "failed": "red", "cancelled": "gray", "paused": "amber"}.get(status, "blue")
        bar = ProgressBar(progress, tone)
        prow.addWidget(bar, 1)
        prow.addWidget(label(f"{progress}%", "mono"))
        card.layout.addLayout(prow)

        stages = dep.get("stages") or []
        current = dep.get("current_stage")
        cur_stage = next((s for s in stages if s.get("id") == current), None)
        if status in ACTIVE_STATUSES:
            title = cur_stage.get("title") if cur_stage else (current or "准备中")
            detail = cur_stage.get("detail") if cur_stage else ""
            text = f"当前阶段：{title}"
            if detail:
                text += f" — {str(detail)[:140]}"
            card.layout.addWidget(label(text, "muted", wrap=True))
        elif status == "succeeded":
            card.layout.addWidget(label("部署完成，模型已登记到「模型库」，可在「工作台」中直接使用。", "ok", wrap=True))
        elif status == "failed":
            card.layout.addWidget(label(f"失败原因：{dep.get('error') or '未知错误'}（打开详情查看各阶段日志）", "error", wrap=True, selectable=True))
        elif status == "cancelled":
            card.layout.addWidget(label("任务已取消，已下载的临时文件保留用于断点续传，可重试或清理未完成文件。", "muted", wrap=True))
        elif status == "paused":
            card.layout.addWidget(label("任务已暂停，已下载的断点（.part）保留，可点击「继续部署」从断点恢复。", "muted", wrap=True))

        if stages:
            summary_bits = []
            for s in stages:
                mark = {"done": "✓", "succeeded": "✓", "running": "●", "failed": "✕", "pending": "○", "skipped": "–", "cancelled": "–"}.get(str(s.get("status") or ""), "○")
                summary_bits.append(f"{mark} {s.get('title')}")
            card.layout.addWidget(label("  ".join(summary_bits), "small", wrap=True))

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        detail_btn = make_button("查看详情", "secondary", size="sm")
        detail_btn.clicked.connect(lambda _=False, did=dep.get("id"): self._open_detail(str(did)))
        bottom.addWidget(detail_btn)
        if status in ACTIVE_STATUSES:
            if status == "running":
                pause_btn = make_button("暂停", "secondary", size="sm")
                pause_btn.clicked.connect(lambda _=False, did=str(dep.get("id")), b=pause_btn: self._pause(str(did), b))
                bottom.addWidget(pause_btn)
            cancel_btn = make_button("取消部署", "danger", size="sm")
            cancel_btn.clicked.connect(lambda _=False, did=str(dep.get("id")), b=cancel_btn: self._cancel(str(did), b))
            bottom.addWidget(cancel_btn)
        elif status in {"failed", "cancelled", "paused"}:
            if status == "failed":
                logs_btn = make_button("查看日志", "ghost", size="sm")
                logs_btn.clicked.connect(lambda _=False, did=str(dep.get("id")): self._open_detail(str(did)))
                bottom.addWidget(logs_btn)
            resume_text = "继续部署" if status == "paused" else "重试部署"
            resume_btn = make_button(resume_text, "primary", size="sm")
            resume_btn.clicked.connect(lambda _=False, did=str(dep.get("id")), b=resume_btn: self._resume(str(did), b))
            bottom.addWidget(resume_btn)
            cleanup_btn = make_button("清理未完成文件", "secondary", size="sm")
            cleanup_btn.clicked.connect(lambda _=False, did=str(dep.get("id")): self._cleanup(str(did)))
            bottom.addWidget(cleanup_btn)
        card.layout.addLayout(bottom)
        return card

    def _open_detail(self, dep_id: str) -> None:
        dlg = DeploymentDetailDialog(self.container, self.ctx, dep_id, parent=self)
        dlg.exec()
        self.refresh()

    def _pause(self, dep_id: str, button: QPushButton | None = None) -> None:
        BasePage.set_button_busy(button, True, "暂停中…")
        try:
            self.container.engine.pause(dep_id)
            self.ctx.toast("已发送暂停请求，断点已保留", "success")
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"暂停失败：{exc}", "error")
        finally:
            BasePage.set_button_busy(button, False)
        self.refresh()

    def _resume(self, dep_id: str, button: QPushButton | None = None) -> None:
        BasePage.set_button_busy(button, True, "续传中…")
        try:
            new_dep = self.container.engine.resume(dep_id)
            new_id = new_dep.get("id") if isinstance(new_dep, dict) else ""
            self.ctx.toast(f"已创建续传任务{('：' + str(new_id)) if new_id else ''}", "success")
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"无法继续部署：{exc}", "error", 4200)
        finally:
            BasePage.set_button_busy(button, False)
        self.refresh()

    def _cleanup(self, dep_id: str) -> None:
        if not self.ctx.confirm("清理未完成文件", f"确定删除任务 {dep_id} 留下的 .part 临时文件与半成品目录吗？", "清理", danger=True):
            return
        try:
            result = self.container.engine.cleanup_partial(dep_id)
            self.ctx.toast(f"已清理 {int(result.get('count') or 0)} 处未完成文件", "success")
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"清理失败：{exc}", "error")
        self.refresh()

    def _cancel(self, dep_id: str, button: QPushButton | None = None) -> None:
        if not self.ctx.confirm("取消部署", f"确定取消部署任务 {dep_id} 吗？当前下载/安装子进程会被终止。", "取消部署", danger=True):
            return
        BasePage.set_button_busy(button, True, "取消中…")
        try:
            self.container.engine.cancel(dep_id)
            self.ctx.toast("已发送取消请求", "success")
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"取消失败：{exc}", "error")
        finally:
            BasePage.set_button_busy(button, False)
        self.refresh()