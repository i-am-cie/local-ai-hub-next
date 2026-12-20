"""Model library page: managed deployments + auto-discovered third-party models."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..widgets import (
    Card,
    CATEGORY_SHORT,
    CATEGORY_TONE,
    RUNTIME_LABEL,
    ScrollPage,
    badge,
    card_title,
    clear_layout,
    fmt_time,
    hline,
    label,
    make_button,
    status_meta,
)
from ..workers import run_task

try:  # Shared asset knowledge base (same wording as the onboarding wizard).
    from local_ai_hub.lifecycle.services.onboarding import describe_asset
except Exception:  # pragma: no cover - lifecycle is optional for the desktop shell

    def describe_asset(*parts: Any) -> dict[str, Any]:  # type: ignore[misc]
        return {"role": "", "description": "", "usage": ""}


SOURCE_LABEL = {"managed": "平台部署", "discovered": "扫描接入"}


class ModelLogsDialog(QDialog):
    def __init__(self, container: Any, uid: str, name: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.container = container
        self.uid = uid
        self.setWindowTitle(f"模型日志 · {name}")
        self.resize(760, 560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)
        row = QHBoxLayout()
        row.addWidget(label(f"UID：{uid}", "small", selectable=True))
        row.addStretch(1)
        reload_btn = make_button("刷新", "secondary", size="sm")
        reload_btn.clicked.connect(self.reload)
        row.addWidget(reload_btn)
        close_btn = make_button("关闭", "secondary", size="sm")
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        lay.addLayout(row)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setProperty("role", "mono")
        lay.addWidget(self.view, 1)
        self.hint = label("", "warn", wrap=True)
        lay.addWidget(self.hint)
        self.reload()

    def reload(self) -> None:
        features = self.container.settings.effective_features()
        if not features.get("deployment_logs"):
            self.view.setPlainText("")
            self.hint.setText("模型与部署日志属于高级功能：请切换到复杂模式，并在设置中开启「部署实时日志」。")
            return
        self.hint.setText("")

        def _ok(data: Any) -> None:
            content = data.get("content") if isinstance(data, dict) else str(data or "")
            self.view.setPlainText(content or "（暂无日志内容）")
            sb = self.view.verticalScrollBar()
            sb.setValue(sb.maximum())

        def _err(message: str) -> None:
            self.view.setPlainText(f"读取日志失败：{message}")

        run_task(lambda: self.container.engine.model_logs(self.uid, tail=400), on_ok=_ok, on_err=_err)


class ModelsPage(ScrollPage):
    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._loaded = False
        self._fetching = False
        self._scanning = False
        self._token = 0
        self._models: list[dict[str, Any]] = []
        self._stats: dict[str, Any] = {}
        self._last_scan: dict[str, Any] | None = None
        self._extra_roots: list[str] = []
        self._busy: set[str] = set()
        self._f_source = "all"
        self._f_category = "all"
        self._f_status = "all"

    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self.refresh(quiet=self._loaded)

    def refresh(self, quiet: bool = False) -> None:
        if self._fetching:
            return
        self._fetching = True
        self._token += 1
        token = self._token
        if not quiet:
            self.loading("正在读取模型库…")

        def _work() -> dict[str, Any]:
            models = self.container.engine.list_models(refresh=False)
            stats = self.container.engine.model_stats()
            try:
                last_scan = self.container.discovery.last_scan()
            except Exception:  # noqa: BLE001
                last_scan = None
            try:
                extra = self.container.discovery.effective_extra_roots()
            except Exception:  # noqa: BLE001
                extra = []
            return {"models": models, "stats": stats, "last_scan": last_scan, "extra_roots": extra}

        def _ok(data: Any) -> None:
            self._fetching = False
            if token != self._token:
                return
            self._loaded = True
            self._models = data.get("models") or []
            self._stats = data.get("stats") or {}
            self._last_scan = data.get("last_scan")
            self._extra_roots = data.get("extra_roots") or []
            self._render()

        def _err(message: str) -> None:
            self._fetching = False
            if token != self._token:
                return
            if not self._loaded:
                self.error(message, retry=lambda: self.refresh(quiet=False))

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ scanning
    def _scan(self) -> None:
        if self._scanning:
            return
        self._scanning = True
        self._render()
        self.ctx.toast("正在扫描本机模型目录…", "info", 1600)

        def _ok(summary: Any) -> None:
            self._scanning = False
            found = summary.get("found", len(summary.get("models") or [])) if isinstance(summary, dict) else summary
            self.ctx.toast(f"扫描完成，发现/更新 {found} 个模型", "success", 2400)
            if hasattr(self.ctx, "data_changed"):
                self.ctx.data_changed("models", "workbench", "coding_tools", "dashboard")
            self.refresh(quiet=True)

        def _err(message: str) -> None:
            self._scanning = False
            self.ctx.toast(f"扫描失败：{message}", "error", 3200)
            self._render()

        run_task(lambda: self.container.discovery.scan(), on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ actions
    def _action(self, uid: str, fn, ok_message: str) -> None:
        if uid in self._busy:
            return
        self._busy.add(uid)
        self._render()

        def _ok(_data: Any) -> None:
            self.ctx.toast(ok_message, "success")

        def _err(message: str) -> None:
            self.ctx.toast(f"操作失败：{message}", "error", 3600)

        def _done() -> None:
            self._busy.discard(uid)
            self.refresh(quiet=True)

        run_task(lambda: fn(uid), on_ok=_ok, on_err=_err, on_done=_done)

    def _start(self, m: dict[str, Any]) -> None:
        uid = str(m.get("uid"))
        self._action(uid, self.container.engine.start_model, f"已启动 {m.get('name') or uid}")

    def _stop(self, m: dict[str, Any]) -> None:
        uid = str(m.get("uid"))
        self._action(uid, self.container.engine.stop_model, f"已停止 {m.get('name') or uid}")

    def _restart(self, m: dict[str, Any]) -> None:
        uid = str(m.get("uid"))
        self._action(uid, self.container.engine.restart_model, f"已重启 {m.get('name') or uid}")

    def _uninstall(self, m: dict[str, Any]) -> None:
        uid = str(m.get("uid"))
        managed = m.get("source") == "managed"
        if managed:
            text = f"确定卸载「{m.get('name') or uid}」吗？将停止服务并删除平台托管的模型文件与运行时配置，此操作不可恢复。"
            ok = self.ctx.confirm("卸载模型", text, "卸载", danger=True)
        else:
            text = f"确定移除「{m.get('name') or uid}」的接入记录吗？只移除平台登记，不会删除你磁盘上的原始模型文件。"
            ok = self.ctx.confirm("移除接入记录", text, "移除", danger=True)
        if not ok:
            return
        self._action(uid, self.container.engine.uninstall_model, "已卸载" if managed else "已移除接入记录")

    def _open_logs(self, m: dict[str, Any]) -> None:
        dlg = ModelLogsDialog(self.container, str(m.get("uid")), str(m.get("name") or m.get("uid")), parent=self)
        dlg.exec()

    # ------------------------------------------------------------------ filters
    def _set_filter(self, which: str, value: str) -> None:
        setattr(self, which, value)
        self._render()

    def _filtered(self) -> list[dict[str, Any]]:
        out = []
        for m in self._models:
            if self._f_source != "all" and m.get("source") != self._f_source:
                continue
            if self._f_category != "all" and m.get("category") != self._f_category:
                continue
            if self._f_status != "all" and m.get("status") != self._f_status:
                continue
            out.append(m)
        return out

    # ------------------------------------------------------------------ render
    def _render(self) -> None:
        scrollbar = self.scroll.verticalScrollBar()
        old_value = scrollbar.value()
        self.clear()

        # ---- scan card
        scan_card = Card()
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(label("模型库", "h2"))
        head.addWidget(badge(f"共 {len(self._models)} 个", "gray"))
        head.addWidget(badge(f"平台托管 {self._stats.get('by_source', {}).get('managed', 0)}", "blue"))
        head.addWidget(badge(f"本机已接入 {self._stats.get('by_source', {}).get('discovered', 0)}", "green"))
        head.addStretch(1)
        coding_btn = make_button("编程接入", "secondary", size="sm", icon_name="terminal")
        coding_btn.clicked.connect(lambda: self.ctx.navigate("coding_tools"))
        head.addWidget(coding_btn)
        scan_btn = make_button("扫描中…" if self._scanning else "立即扫描", "primary", size="sm", icon_name="refresh")
        scan_btn.setEnabled(not self._scanning)
        scan_btn.clicked.connect(self._scan)
        head.addWidget(scan_btn)
        scan_card.layout.addLayout(head)
        scan_card.layout.addWidget(
            label(
                "启动应用时会自动扫描本机已有模型（含常见 llm/models、models、hf_models、AItools、ComfyUI 等目录），无需先由平台部署；也可以手动立即扫描 Ollama、ComfyUI、HuggingFace 缓存、LM Studio、GGUF 文件等。扫描只做登记，不会改动原工具。",
                "muted",
                wrap=True,
            )
        )
        if self._extra_roots:
            roots_text = "额外扫描目录：" + "  ·  ".join(str(r) for r in self._extra_roots[:6])
            scan_card.layout.addWidget(label(roots_text, "small", wrap=True, selectable=True))
        if self._last_scan:
            by_source = self._last_scan.get("by_source") or {}
            src_text = "，".join(f"{k} {v}" for k, v in by_source.items()) if isinstance(by_source, dict) else str(by_source)
            errors = self._last_scan.get("errors") or []
            line = f"上次扫描：{fmt_time(self._last_scan.get('finished_at') or self._last_scan.get('started_at'))} · 发现 {self._last_scan.get('found', 0)} 个"
            if src_text:
                line += f"（{src_text}）"
            if errors:
                line += f" · {len(errors)} 条警告"
            scan_card.layout.addWidget(label(line, "small", wrap=True))
        self.body.addWidget(scan_card)

        # ---- filter bar
        fb = Card(flat=True, margins=(12, 9, 12, 9), spacing=6)
        fr = QHBoxLayout()
        fr.setSpacing(8)
        fr.addWidget(label("筛选", "muted"))
        for caption, attr, options in [
            ("来源", "_f_source", [("all", "全部来源"), ("managed", "平台托管"), ("discovered", "扫描接入")]),
            ("类别", "_f_category", [("all", "全部类别"), ("text", "文本"), ("image", "图像"), ("video", "视频"), ("3d", "3D"), ("audio", "音频")]),
            ("状态", "_f_status", [("all", "全部状态"), ("running", "运行中"), ("stopped", "已停止"), ("available", "已就绪"), ("error", "异常")]),
        ]:
            combo = QComboBox()
            for val, text in options:
                combo.addItem(text, val)
            cur = getattr(self, attr)
            idx = combo.findData(cur)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            combo.setFixedWidth(118)
            combo.currentIndexChanged.connect(lambda _i, a=attr, c=combo: self._set_filter(a, str(c.currentData() or "all")))
            fr.addWidget(combo)
        fr.addStretch(1)
        filtered = self._filtered()
        fr.addWidget(label(f"显示 {len(filtered)} / {len(self._models)}", "small"))
        fb.layout.addLayout(fr)
        self.body.addWidget(fb)

        if not self._loaded:
            self.body.addWidget(label("正在加载…", "muted"))
            return

        if not self._models:
            self.empty("模型库为空", "尚未扫描到本机模型。应用启动会自动扫描常见模型目录，也可以点击上方「立即扫描」接入已装好的第三方模型。")
        elif not filtered:
            self.empty("没有符合筛选条件的模型", "调整上方来源 / 类别 / 状态筛选条件。")
        else:
            managed = [m for m in filtered if m.get("source") == "managed"]
            discovered = [m for m in filtered if m.get("source") != "managed"]
            if managed:
                self.body.addWidget(label("平台部署（全生命周期托管）", "h2"))
                for m in managed:
                    self.body.addWidget(self._model_card(m))
            if discovered:
                if managed:
                    self.body.addWidget(hline())
                self.body.addWidget(label("扫描接入的第三方模型（只读登记，不删除原始文件）", "h2"))
                for m in discovered:
                    self.body.addWidget(self._model_card(m))

        self.add_stretch()
        if old_value:
            QTimer.singleShot(0, lambda: scrollbar.setValue(min(old_value, scrollbar.maximum())))

    def _model_card(self, m: dict[str, Any]) -> Card:
        uid = str(m.get("uid") or "")
        status = str(m.get("status") or "")
        st_label, st_tone = status_meta(status)
        if status == "running":
            st_tone = "green"
        managed = m.get("source") == "managed"
        busy = uid in self._busy
        card = Card()

        top = QHBoxLayout()
        top.setSpacing(7)
        top.addWidget(label(str(m.get("name") or uid), "h2"))
        cat = str(m.get("category") or "")
        top.addWidget(badge(CATEGORY_SHORT.get(cat, cat or "—"), CATEGORY_TONE.get(cat, "gray")))
        top.addWidget(badge(st_label, st_tone))
        runtime = str(m.get("runtime") or "")
        top.addWidget(badge(RUNTIME_LABEL.get(runtime, runtime or "—"), "gray"))
        if not managed:
            top.addWidget(badge("第三方", "amber"))
        top.addStretch(1)
        top.addWidget(label(fmt_time(m.get("updated_at") or m.get("created_at")), "small"))
        card.layout.addLayout(top)

        path = m.get("install_path") or m.get("path") or ""
        info = describe_asset(m.get("name"), m.get("model_id"), path)
        if info.get("role"):
            purpose = f"{info['role']}：{info.get('description') or ''}".rstrip("：")
            if info.get("usage"):
                purpose += f"（{info['usage']}）"
            card.layout.addWidget(label(f"用途 · {purpose}", "small", wrap=True, selectable=True))

        meta_bits = [f"UID: {uid}"]
        if m.get("model_id"):
            meta_bits.append(f"模型 ID: {m.get('model_id')}")
        if m.get("runtime_model"):
            meta_bits.append(f"运行时模型: {m.get('runtime_model')}")
        card.layout.addWidget(label("  ·  ".join(meta_bits), "small", wrap=True, selectable=True))

        if path:
            card.layout.addWidget(label(f"路径：{path}", "small", wrap=True, selectable=True))
        endpoint = m.get("endpoint")
        if endpoint:
            card.layout.addWidget(label(f"服务地址：{endpoint}", "small", selectable=True))
        note = m.get("note") or ""
        if note:
            card.layout.addWidget(label(str(note), "muted", wrap=True))

        actions = QHBoxLayout()
        actions.setSpacing(6)
        if not managed:
            actions.addWidget(label("由外部工具加载与管理，本平台只读登记", "small"))
        actions.addStretch(1)
        if managed:
            if status == "running":
                stop_btn = make_button("停止", "secondary", size="sm")
                stop_btn.setEnabled(not busy)
                stop_btn.clicked.connect(lambda _=False, m=m: self._stop(m))
                actions.addWidget(stop_btn)
                restart_btn = make_button("重启", "secondary", size="sm")
                restart_btn.setEnabled(not busy)
                restart_btn.clicked.connect(lambda _=False, m=m: self._restart(m))
                actions.addWidget(restart_btn)
            else:
                start_btn = make_button("启动", "primary", size="sm")
                start_btn.setEnabled(not busy)
                start_btn.clicked.connect(lambda _=False, m=m: self._start(m))
                actions.addWidget(start_btn)
            logs_btn = make_button("日志", "ghost", size="sm")
            logs_btn.clicked.connect(lambda _=False, m=m: self._open_logs(m))
            actions.addWidget(logs_btn)
        uninstall_btn = make_button("卸载" if managed else "移除接入", "danger", size="sm")
        uninstall_btn.setEnabled(not busy)
        uninstall_btn.clicked.connect(lambda _=False, m=m: self._uninstall(m))
        actions.addWidget(uninstall_btn)
        if busy:
            actions.addWidget(badge("处理中…", "blue"))
        card.layout.addLayout(actions)
        return card