"""MCP integration page: stdio config, optional local HTTP endpoint, permissions, tool list."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QPlainTextEdit,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..widgets import (
    Card,
    ScrollPage,
    ToggleSwitch,
    badge,
    card_title,
    clear_layout,
    fmt_elapsed,
    hline,
    label,
    make_button,
    pill_button,
)
from ..workers import run_task


class McpPage(ScrollPage):
    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._token = 0
        self._loaded = False
        self._busy = False
        self._http_busy = False
        self._info: dict[str, Any] = {}
        self._tools: list[dict[str, Any]] = []
        self._features: dict[str, Any] = {}
        self._configured: dict[str, Any] = {}
        self._mode = "simple"
        self._tool_filter = "all"
        self._tools_slot: QVBoxLayout | None = None
        self._http_switch: ToggleSwitch | None = None
        self._http_port: QSpinBox | None = None
        self._http_status_badge = None
        self._endpoint_label = None

    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self.reload(quiet=self._loaded)

    def on_settings_changed(self) -> None:
        if self._loaded and not self._busy and not self._http_busy and self.isVisible():
            self.reload(quiet=True)

    def reload(self, quiet: bool = False) -> None:
        self._token += 1
        token = self._token
        if not quiet:
            self.loading("正在读取 MCP 能力…")

        def _work() -> dict[str, Any]:
            data = self.container.settings.get()
            return {
                "info": self.container.mcp.info(),
                "tools": self.container.mcp.tools(),
                "features": self.container.settings.effective_features(data),
                "configured": dict(data.get("features") or {}),
                "mode": data.get("mode") or "simple",
            }

        def _ok(data: Any) -> None:
            if token != self._token:
                return
            self._loaded = True
            self._info = data.get("info") or {}
            self._tools = data.get("tools") or []
            self._features = data.get("features") or {}
            self._configured = data.get("configured") or {}
            self._mode = str(data.get("mode") or "simple")
            self._render()

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.error(message, retry=lambda: self.reload(quiet=False))

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ render
    def _stdio_config(self) -> dict[str, Any]:
        try:
            from ...lifecycle.config import IS_FROZEN
        except Exception:  # noqa: BLE001
            IS_FROZEN = False
        core_paths = getattr(getattr(self.ctx, "service", None), "paths", None)
        data_dir = str(core_paths.data_dir) if core_paths is not None else str(Path(self.container.paths.data_dir).parent)
        if IS_FROZEN or getattr(sys, "frozen", False):
            return {"command": sys.executable, "args": ["--mcp-stdio", "--data-dir", data_dir], "env": {}}
        # Source runs: use the portable "python" command instead of leaking the dev
        # virtualenv's absolute path (e.g. .venv\Scripts\python.exe) into the example.
        return {
            "command": "python",
            "args": ["-m", "local_ai_hub.desktop_app", "--mcp-stdio", "--data-dir", data_dir],
            "env": {},
        }

    def _render(self) -> None:
        scrollbar = self.scroll.verticalScrollBar()
        old_value = scrollbar.value()
        self.clear()
        self._tools_slot = None
        self._http_switch = None
        self._http_port = None

        info = self._info
        write_on = bool(self._features.get("mcp_write_access"))
        nl_on = bool(self._features.get("nl_control"))
        http = self.ctx.mcp_http
        http_running = bool(http.running)

        # ---- header card
        head = Card()
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("MCP 集成", "h2"))
        top.addWidget(badge(f"协议 {info.get('default_protocol_version', '—')}", "blue"))
        top.addWidget(badge(f"{info.get('tool_count', len(self._tools))} 个工具", "gray"))
        top.addWidget(badge("写入权限：开" if write_on else "写入权限：关", "green" if write_on else "amber"))
        top.addStretch(1)
        self._http_status_badge = badge("HTTP 服务运行中" if http_running else "HTTP 服务已关闭", "green" if http_running else "gray")
        top.addWidget(self._http_status_badge)
        head.layout.addLayout(top)
        head.layout.addWidget(
            label(
                "通过 Model Context Protocol 向外部 AI 代理开放本地模型的完整生命周期管理能力（硬件检测、推荐、目录、部署、启停、卸载、工作台生成、设置与技能），智能管家也复用同一套工具。桌面端不包含任何 WebUI。",
                "muted",
                wrap=True,
            )
        )
        head.layout.addWidget(label(f"服务名称：{info.get('name', 'local-ai-hub')} · 标题：{info.get('title', '')} · 版本：{info.get('version', '')}", "small"))
        self.body.addWidget(head)

        # ---- transports
        grid = QGridLayout()
        grid.setSpacing(12)

        # stdio
        stdio = Card()
        stdio.layout.addWidget(card_title("方式一 · stdio（推荐）", badge("零端口 · 随用随启", "green")))
        stdio.layout.addWidget(
            label(
                "在 Claude Desktop、Cursor、Cherry Studio 等支持 MCP 的客户端中填入下方配置。客户端会按需启动 LocalAIHub 后台进程，通过标准输入/输出通信，不打开图形窗口。",
                "muted",
                wrap=True,
            )
        )
        cfg_text = json.dumps({"mcpServers": {"local-ai-hub": self._stdio_config()}}, ensure_ascii=False, indent=2)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setProperty("role", "mono")
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        view.setPlainText(cfg_text)
        view.setFixedHeight(150)
        view.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        stdio.layout.addWidget(view)
        srow = QHBoxLayout()
        srow.addStretch(1)
        copy_btn = make_button("复制配置", "primary", size="sm")
        copy_btn.clicked.connect(lambda: self._copy(cfg_text))
        srow.addWidget(copy_btn)
        stdio.layout.addLayout(srow)
        grid.addWidget(stdio, 0, 0)

        # http
        http_card = Card()
        htop = HBox = QHBoxLayout()
        htop.setSpacing(8)
        htop.addWidget(label("方式二 · 本机 HTTP", "h2"))
        htop.addStretch(1)
        sw = ToggleSwitch(checked=http_running)
        sw.setEnabled(not self._http_busy)
        sw.toggled.connect(self._toggle_http)
        self._http_switch = sw
        htop.addWidget(sw)
        http_card.layout.addLayout(htop)
        http_card.layout.addWidget(
            label(
                "仅在应用运行时生效：在本机回环地址暴露 POST JSON-RPC 端点（只挂载 MCP 路由与健康检查，不含任何网页界面），默认关闭。适合需要长驻 HTTP 连接的代理。",
                "muted",
                wrap=True,
            )
        )
        prow = QHBoxLayout()
        prow.setSpacing(6)
        prow.addWidget(label("端口", "small"))
        port = QSpinBox()
        port.setRange(1024, 65535)
        port.setValue(int(getattr(http, "port", 8765) or 8765))
        port.setFixedWidth(100)
        port.setEnabled(not http_running and not self._http_busy)
        self._http_port = port
        prow.addWidget(port)
        prow.addStretch(1)
        http_card.layout.addLayout(prow)
        self._endpoint_label = label(f"端点：{http.endpoint}" if http_running else "端点：未启动", "mono", wrap=True, selectable=True)
        http_card.layout.addWidget(self._endpoint_label)
        token_hint = ""
        if http is not None:
            try:
                token_hint = str(getattr(http, "token_hint", "") or "")
            except Exception:  # noqa: BLE001
                token_hint = ""
        http_card.layout.addWidget(
            label(
                f"独立令牌：已启用（{token_hint}），请求需带 Authorization: Bearer <token> 或 X-API-Token；令牌私有保存在数据目录 mcp_http_token。"
                if token_hint
                else "独立令牌：启动时自动生成并私有保存。",
                "small",
                wrap=True,
            )
        )
        if self._http_busy:
            http_card.layout.addWidget(label("正在切换服务状态…", "small"))
        if not http_running:
            http_card.layout.addWidget(label("也可直接用命令行验证：LocalAIHub.exe --mcp-stdio", "small", wrap=True))
        grid.addWidget(http_card, 0, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.body.addLayout(grid)

        # ---- permission switches
        perm = Card()
        perm.layout.addWidget(card_title("权限与安全"))

        row1 = QHBoxLayout()
        row1.setSpacing(12)
        col1 = QVBoxLayout()
        col1.setSpacing(2)
        col1.addWidget(label("允许写操作（mcp_write_access）", "h3"))
        col1.addWidget(label("开启后允许 deploy_model / start_model / stop_model / restart_model / uninstall_model / set_mode / set_settings / cancel_deployment；关闭后仅保留 14 个只读与生成类工具。", "muted", wrap=True))
        row1.addLayout(col1, 1)
        sw_write = ToggleSwitch(checked=write_on)
        sw_write.toggled.connect(self._toggle_write)
        row1.addWidget(sw_write, 0, Qt.AlignmentFlag.AlignTop)
        perm.layout.addLayout(row1)
        perm.layout.addWidget(hline())

        row2 = QHBoxLayout()
        row2.setSpacing(12)
        col2 = QVBoxLayout()
        col2.setSpacing(2)
        col2.addWidget(label("自然语言管控", "h3"))
        col2.addWidget(label("允许智能管家调用上述工具，用自然语言对话驱动平台操作；关闭后智能管家页面会提示未启用。", "muted", wrap=True))
        row2.addLayout(col2, 1)
        sw_nl = ToggleSwitch(checked=nl_on)
        sw_nl.setToolTip("nl_control：允许智能管家调用上述工具，用自然语言对话驱动平台操作；关闭后智能管家页面会提示未启用。")
        sw_nl.toggled.connect(self._toggle_nl)
        row2.addWidget(sw_nl, 0, Qt.AlignmentFlag.AlignTop)
        perm.layout.addLayout(row2)
        if self._mode == "simple":
            perm.layout.addWidget(label("提示：当前为简单模式，高级功能开关（如部署日志、自定义扫描目录）在设置中保持锁定关闭；MCP 基础开关不受影响。", "small", wrap=True))
        self.body.addWidget(perm)

        # ---- tools
        tc = Card()
        tr = QHBoxLayout()
        tr.setSpacing(6)
        tr.addWidget(label("工具清单", "h2"))
        tr.addWidget(badge(f"{len(self._tools)} 个", "gray"))
        tr.addStretch(1)
        self._filter_buttons: dict[str, Any] = {}
        for key, title in [("all", "全部"), ("read", "只读 / 生成"), ("write", "写操作")]:
            b = pill_button(title)
            b.setChecked(self._tool_filter == key)
            b.clicked.connect(lambda _=False, k=key: self._set_tool_filter(k))
            tr.addWidget(b)
            self._filter_buttons[key] = b
        tc.layout.addLayout(tr)
        tc.layout.addWidget(label("MCP 客户端可通过 tools/list 获取 JSON Schema，通过 tools/call 调用；关闭写入权限时写工具返回 isError。", "muted", wrap=True))
        holder = QWidget()
        self._tools_slot = QVBoxLayout(holder)
        self._tools_slot.setContentsMargins(0, 4, 0, 0)
        self._tools_slot.setSpacing(6)
        tc.layout.addWidget(holder)
        self.body.addWidget(tc)
        self._render_tools()

        self.add_stretch()
        if old_value:
            QTimer.singleShot(0, lambda: scrollbar.setValue(min(old_value, scrollbar.maximum())))

    def _set_tool_filter(self, key: str) -> None:
        self._tool_filter = key
        for k, b in self._filter_buttons.items():
            b.setChecked(k == key)
        self._render_tools()

    def _render_tools(self) -> None:
        slot = self._tools_slot
        if slot is None:
            return
        clear_layout(slot)
        shown = 0
        for tool in self._tools:
            is_write = bool(tool.get("write"))
            if self._tool_filter == "read" and is_write:
                continue
            if self._tool_filter == "write" and not is_write:
                continue
            shown += 1
            card = Card(flat=True, margins=(12, 9, 12, 9), spacing=4)
            row = QHBoxLayout()
            row.setSpacing(7)
            row.addWidget(label(str(tool.get("name") or ""), "mono"))
            row.addWidget(badge("写操作", "amber") if is_write else badge("只读 / 生成", "green"))
            row.addStretch(1)
            card.layout.addLayout(row)
            desc = str(tool.get("description") or "")
            card.layout.addWidget(label(desc, "muted", wrap=True))
            schema = tool.get("inputSchema") or {}
            props = schema.get("properties") if isinstance(schema, dict) else {}
            required = set(schema.get("required") or []) if isinstance(schema, dict) else set()
            if props:
                parts = [f"{k}{'*' if k in required else ''}" for k in props.keys()]
                card.layout.addWidget(label("参数：" + ", ".join(parts), "small", wrap=True))
            slot.addWidget(card)
        if shown == 0:
            slot.addWidget(label("没有符合筛选条件的工具。", "muted"))

    # ------------------------------------------------------------------ actions
    def _copy(self, text: str) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
            self.ctx.toast("已复制 MCP 配置到剪贴板", "success", 1800)

    def _toggle_write(self, checked: bool) -> None:
        if self._busy:
            return
        self._busy = True

        def _ok(_res: Any) -> None:
            self._busy = False
            self.ctx.toast(f"MCP 写入权限已{'开启' if checked else '关闭'}", "success", 2000)
            self.ctx.settings_changed()

        def _err(message: str) -> None:
            self._busy = False
            self.ctx.toast(f"保存失败：{message}", "error", 3200)
            self.reload(quiet=True)

        run_task(lambda: self.container.settings.update({"features": {"mcp_write_access": bool(checked)}}), on_ok=_ok, on_err=_err)

    def _toggle_nl(self, checked: bool) -> None:
        if self._busy:
            return
        self._busy = True

        def _ok(_res: Any) -> None:
            self._busy = False
            self.ctx.toast(f"自然语言管控已{'开启' if checked else '关闭'}", "success", 2000)
            self.ctx.settings_changed()

        def _err(message: str) -> None:
            self._busy = False
            self.ctx.toast(f"保存失败：{message}", "error", 3200)
            self.reload(quiet=True)

        run_task(lambda: self.container.settings.update({"features": {"nl_control": bool(checked)}}), on_ok=_ok, on_err=_err)

    def _toggle_http(self, checked: bool) -> None:
        if self._http_busy:
            return
        self._http_busy = True
        if self._http_switch is not None:
            self._http_switch.setEnabled(False)
        port = int(self._http_port.value()) if self._http_port is not None else 8765
        http = self.ctx.mcp_http

        def _work() -> str:
            if checked:
                return http.start(port)
            http.stop()
            return ""

        def _ok(endpoint: Any) -> None:
            self._http_busy = False
            self.ctx.toast(f"MCP HTTP 服务已启动：{endpoint}" if checked else "MCP HTTP 服务已停止", "success", 2600)
            self.reload(quiet=True)

        def _err(message: str) -> None:
            self._http_busy = False
            self.ctx.toast(f"HTTP 服务切换失败：{message}", "error", 4000)
            self.reload(quiet=True)

        run_task(_work, on_ok=_ok, on_err=_err)