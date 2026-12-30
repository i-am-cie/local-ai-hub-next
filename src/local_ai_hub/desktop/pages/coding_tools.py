"""Coding tools integration page: local text model → DSH / Claude Code / Codex / OpenClaw / OpenCode."""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QWidget

from ..widgets import (
    Card,
    FlowLayout,
    ScrollPage,
    badge,
    copy_to_clipboard,
    hline,
    label,
    make_button,
)
from ..workers import run_task


class CodingToolsPage(ScrollPage):
    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._token = 0
        self._loaded = False
        self._busy_tool: str | None = None
        self._data: dict[str, Any] = {}
        self._saving = False

    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self.reload(quiet=self._loaded)

    def mark_stale(self) -> None:
        self._loaded = False

    def on_settings_changed(self) -> None:
        """Complex/simple mode toggles change how much technical detail this page shows."""

        if self._loaded:
            self._render()

    def refresh(self, force: bool = False) -> None:
        self.reload(quiet=self._loaded and not force)

    def reload(self, quiet: bool = False) -> None:
        self._token += 1
        token = self._token
        if not self._loaded and not quiet:
            self.loading("正在检测本地文本模型与编程工具…")

        def _work() -> dict[str, Any]:
            return self.container.coding_tools.overview()

        def _ok(data: Any) -> None:
            if token != self._token:
                return
            self._loaded = True
            self._data = data or {}
            self._render()

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.error(message, retry=lambda: self.reload(quiet=False))

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ actions
    def _notify(self, message: str, tone: str = "success") -> None:
        toast = getattr(self.ctx, "toast", None)
        if callable(toast):
            toast(message, tone, 3000)

    def _apply_tool(self, tool: dict[str, Any]) -> None:
        self._apply_id(str(tool.get("id") or ""))

    def _apply_all(self) -> None:
        self._apply_id("all")

    def _apply_id(self, tool_id: str) -> None:
        if not tool_id or self._busy_tool:
            return
        self._busy_tool = tool_id
        self._render()

        def _work() -> dict[str, Any]:
            if tool_id == "all":
                return self.container.coding_tools.apply_all()
            return self.container.coding_tools.apply(tool_id)

        def _ok(result: dict[str, Any]) -> None:
            self._busy_tool = None
            self._notify(str(result.get("message") or "接入配置已写入"))
            self.reload(quiet=True)
            if hasattr(self.ctx, "data_changed"):
                self.ctx.data_changed("coding_tools")

        def _err(message: str) -> None:
            self._busy_tool = None
            self._notify(f"接入失败：{message}", "error")
            self._render()

        run_task(_work, on_ok=_ok, on_err=_err)

    def _scan_models(self) -> None:
        if self._busy_tool == "__scan__":
            return
        self._busy_tool = "__scan__"
        self._render()

        def _ok(summary: dict[str, Any]) -> None:
            self._busy_tool = None
            self._notify(f"扫描完成：发现 {summary.get('found', 0)} 个本机模型")
            self.reload(quiet=True)

        def _err(message: str) -> None:
            self._busy_tool = None
            self._notify(f"扫描失败：{message}", "error")
            self._render()

        run_task(self.container.discovery.scan, on_ok=_ok, on_err=_err)

    def _save_settings(self, server_url: QLineEdit, api_key: QLineEdit, alias: QLineEdit) -> None:
        if self._saving:
            return
        self._saving = True

        def _work() -> dict[str, Any]:
            patch: dict[str, Any] = {
                "server_url": server_url.text().strip(),
                "model_alias": alias.text().strip(),
            }
            # Empty means "keep the stored key"; overview no longer echoes it.
            entered_key = api_key.text().strip()
            if entered_key:
                patch["api_key"] = entered_key
            return self.container.settings.update({"coding_tools": patch})

        def _ok(_data: Any) -> None:
            self._saving = False
            self._notify("接口设置已保存")
            self.reload(quiet=True)

        def _err(message: str) -> None:
            self._saving = False
            self._notify(f"保存失败：{message}", "error")

        run_task(_work, on_ok=_ok, on_err=_err)

    def _copy(self, text: str, what: str = "启动命令") -> None:
        if not text:
            return
        copy_to_clipboard(text)
        self._notify(f"已复制{what}")

    # ------------------------------------------------------------------ render
    def _advanced_mode(self) -> bool:
        """True in 专业模式; 简单模式 keeps config paths / launch commands off screen."""

        try:
            settings = self.container.settings.get() or {}
        except Exception:  # noqa: BLE001 - unreadable settings fall back to the calm default
            return False
        return str(settings.get("mode") or "simple").strip().lower() == "complex"

    def _render(self) -> None:
        scrollbar = self.scroll_area.verticalScrollBar()
        old_value = scrollbar.value()
        self.clear()
        if not self._loaded:
            self.loading("正在检测本地文本模型与编程工具…")
            return

        advanced = self._advanced_mode()
        data = self._data
        server = data.get("server") or {}
        model = data.get("model") or {}
        tools = data.get("tools") or []
        local_models = data.get("local_text_models") or []
        running = bool(server.get("running"))

        head = Card()
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("编程工具接入", "h2"))
        top.addWidget(badge("本地服务运行中" if running else "本地服务未运行", "green" if running else "amber"))
        top.addWidget(badge(f"模型 {model.get('alias') or '—'}", "lime"))
        top.addWidget(badge(f"本机文本模型 {len(local_models)} 个", "gray"))
        top.addStretch(1)
        head.box.addLayout(top)
        all_busy = self._busy_tool == "all"
        btn_all = make_button(
            "一键接入全部已装工具" if not all_busy else "正在接入…", "primary", size="sm", icon_name="bolt"
        )
        btn_all.setEnabled(not bool(self._busy_tool))
        btn_all.clicked.connect(self._apply_all)
        btn_refresh = make_button("刷新状态", "secondary", size="sm", icon_name="refresh")
        btn_refresh.clicked.connect(lambda: self.reload(quiet=True))
        scan_busy = self._busy_tool == "__scan__"
        btn_scan = make_button("扫描本机模型" if not scan_busy else "扫描中…", "secondary", size="sm", icon_name="scan")
        btn_scan.setEnabled(not scan_busy)
        btn_scan.clicked.connect(self._scan_models)
        # Own wrapping row: title + 3 badges + 3 buttons on one line clipped on 1180-wide windows.
        btn_host = QWidget()
        btn_row = FlowLayout(btn_host, margin=0, h_spacing=8, v_spacing=6)
        btn_row.addWidget(btn_all)
        btn_row.addWidget(btn_refresh)
        btn_row.addWidget(btn_scan)
        head.box.addWidget(btn_host)
        head.box.addWidget(
            label(
                "把本机已发现的文本模型（如 GGUF / Ollama）一键接入主流编程工具。"
                "写入前会自动备份原配置，并生成可双击运行的启动脚本；不会删除或移动模型文件。",
                "muted",
                wrap=True,
            )
        )
        head.box.addWidget(
            label(
                "本页面向使用 Claude Code / Codex 等编程工具的高级用户；"
                "只做 AI 漫剧、交给 AI 或本地文本模型任务的话，可以跳过这一页。",
                "small",
                wrap=True,
            )
        )
        model_path = server.get("model_path") or model.get("path") or ""
        if advanced:
            # Endpoint addresses and model paths are developer-facing details: complex mode only.
            head.box.addWidget(
                label(
                    f"OpenAI 兼容地址：{server.get('openai_base_url') or '—'}"
                    f"  ·  Anthropic 地址：{server.get('anthropic_base_url') or '—'}",
                    "small",
                    selectable=True,
                )
            )
            if model_path:
                head.box.addWidget(label(f"当前模型路径：{model_path}", "small", wrap=True, selectable=True))
        else:
            head.box.addWidget(
                label(
                    "已为你在简单模式下收起服务地址、模型路径与启动命令；切到「专业模式」即可查看。",
                    "small",
                    wrap=True,
                )
            )
        if not running:
            head.box.addWidget(
                label(
                    "提示：请先启动本地 llama-server 服务（例如现有的 start-llama-server.ps1），再点「刷新状态」。",
                    "small",
                    wrap=True,
                )
            )
        self.body.addWidget(head)

        # ---- endpoint settings
        cfg_card = Card(flat=True, margins=(14, 12, 14, 12))
        cfg_card.box.addWidget(label("接口设置", "h3"))
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label("服务地址", "small"))
        url_edit = QLineEdit(str(server.get("url") or "http://127.0.0.1:8081"))
        url_edit.setPlaceholderText("http://127.0.0.1:8081")
        url_edit.setMinimumWidth(210)
        row.addWidget(url_edit)
        row.addWidget(label("模型别名", "small"))
        alias_edit = QLineEdit(str(model.get("alias") or ""))
        alias_edit.setPlaceholderText("留空自动识别（如 qwen4-35b）")
        alias_edit.setMinimumWidth(150)
        row.addWidget(alias_edit)
        row.addWidget(label("API Key", "small"))
        key_edit = QLineEdit("")
        key_edit.setPlaceholderText(
            str(server.get("api_key_hint") or "").replace("••••", "已设置 末四位 ") or "sk-local"
        )
        key_edit.setMinimumWidth(150)
        row.addWidget(key_edit)
        row.addStretch(1)
        save_btn = make_button("保存接口设置", "secondary", size="sm")
        save_btn.clicked.connect(lambda _=False: self._save_settings(url_edit, key_edit, alias_edit))
        row.addWidget(save_btn)
        cfg_card.box.addLayout(row)
        self.body.addWidget(cfg_card)

        # ---- local text models
        models_card = Card()
        mhead = QHBoxLayout()
        mhead.addWidget(label("本机文本模型", "h2"))
        mhead.addStretch(1)
        mhead.addWidget(label("来自模型库的自动扫描结果", "small"))
        models_card.box.addLayout(mhead)
        if local_models:
            for item in local_models[:8]:
                line = QHBoxLayout()
                line.setSpacing(8)
                line.addWidget(label(str(item.get("name") or "—"), "h3"))
                line.addWidget(badge(str(item.get("runtime") or "—"), "blue"))
                if item.get("size_gb") is not None:
                    line.addWidget(badge(f"{float(item.get('size_gb') or 0):.1f} GB", "gray"))
                if item.get("runnable"):
                    line.addWidget(badge("可加载", "green"))
                line.addStretch(1)
                models_card.box.addLayout(line)
                if item.get("path"):
                    models_card.box.addWidget(label(str(item["path"]), "small", wrap=True, selectable=True))
            if len(local_models) > 8:
                models_card.box.addWidget(label(f"还有 {len(local_models) - 8} 个，见「模型库」页。", "small"))
        else:
            models_card.box.addWidget(
                label(
                    "尚未扫描到本机文本模型。点击上方「扫描本机模型」，"
                    "应用会自动发现 llm/models、models、hf_models、~/AItools 等常见目录。",
                    "muted",
                    wrap=True,
                )
            )
        self.body.addWidget(models_card)

        self.body.addWidget(label("编程工具", "h2"))
        for tool in tools:
            self.body.addWidget(self._tool_card(tool))
        self.body.addWidget(hline())
        self.body.addWidget(
            label(
                "提示：DSH / Codex 等桌面应用写入配置后需要重启对应应用；"
                "Claude Code / OpenCode 可直接运行生成的启动脚本。所有原始配置均保留在同目录 *.local-ai-hub.bak。",
                "small",
                wrap=True,
            )
        )
        self.add_stretch()
        if old_value:
            scrollbar.setValue(min(old_value, scrollbar.maximum()))

    def _tool_card(self, tool: dict[str, Any]) -> Card:
        tool_id = str(tool.get("id") or "")
        name = str(tool.get("name") or tool_id)
        installed = bool(tool.get("installed"))
        applied = bool(tool.get("applied"))
        busy = self._busy_tool == tool_id
        card = Card()

        top = QHBoxLayout()
        top.setSpacing(7)
        top.addWidget(label(name, "h2"))
        top.addWidget(badge("已安装" if installed else "未安装", "green" if installed else "gray"))
        top.addWidget(badge("已接入" if applied else "未接入", "lime" if applied else "gray"))
        top.addStretch(1)
        card.box.addLayout(top)
        card.box.addWidget(label(str(tool.get("description") or ""), "muted", wrap=True))

        advanced = self._advanced_mode()
        config_path = str(tool.get("config_path") or "")
        cli_path = tool.get("cli_path")
        backup = tool.get("backup_path")
        launch = str(tool.get("launch_command") or "")
        hint = str(tool.get("install_hint") or "")
        if advanced:
            # Developer-facing details: complex mode only.
            if config_path:
                card.box.addWidget(label(f"配置文件：{config_path}", "small", wrap=True, selectable=True))
            if cli_path:
                card.box.addWidget(label(f"可执行程序：{cli_path}", "small", wrap=True, selectable=True))
            if backup:
                card.box.addWidget(label(f"原配置备份：{backup}", "small", wrap=True, selectable=True))
            if launch:
                card.box.addWidget(label(f"启动命令：{launch}", "small", wrap=True, selectable=True))
            if tool.get("launch_script_exists"):
                card.box.addWidget(label(f"启动脚本：{tool.get('launch_script')}", "small", wrap=True, selectable=True))
            if hint:
                card.box.addWidget(label(f"安装提示：{hint}", "small", wrap=True))
        elif installed:
            card.box.addWidget(
                label("配置文件、启动命令等技术细节已收起，切到「专业模式」后可查看。", "small", wrap=True)
            )
        else:
            card.box.addWidget(
                label(
                    "本机尚未安装该工具；如需接入，请先安装对应命令行程序（安装提示在「专业模式」中可见）。",
                    "small",
                    wrap=True,
                )
            )

        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions.addStretch(1)
        apply_btn = make_button(
            "重新写入配置" if applied else "一键接入",
            "primary",
            size="sm",
            icon_name="plug",
        )
        apply_btn.setEnabled(not bool(self._busy_tool))
        apply_btn.clicked.connect(lambda _=False, t=tool: self._apply_tool(t))
        actions.addWidget(apply_btn)
        if advanced:
            copy_btn = make_button("复制启动命令", "secondary", size="sm", icon_name="copy")
            copy_btn.setEnabled(bool(launch))
            copy_btn.clicked.connect(lambda _=False, s=launch: self._copy(s))
            actions.addWidget(copy_btn)
        if busy:
            actions.addWidget(badge("写入中…", "blue"))
        card.box.addLayout(actions)
        return card
