"""External MCP bridge page: register & probe upstream MCP servers (e.g. blender-mcp) as platform tools."""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QPlainTextEdit, QSizePolicy, QVBoxLayout, QWidget

from ..widgets import (
    Card,
    ScrollPage,
    badge,
    card_title,
    label,
    make_button,
    pill_button,
)
from ..workers import run_task

STATUS_META = {
    "online": ("在线", "green"),
    "offline": ("离线", "red"),
    "unknown": ("未探测", "gray"),
    "disabled": ("已停用", "gray"),
}
TRANSPORT_LABEL = {
    "http": "Streamable HTTP",
    "sse": "HTTP + SSE",
    "stdio": "stdio 子进程",
    "auto": "自动（HTTP 桥 → stdio）",
}
TRANSPORTS = ("http", "sse", "stdio", "auto")


class ExternalMcpPage(ScrollPage):
    """Register upstream MCP servers (blender-mcp), probe their tools and call them from the assistant."""

    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._token = 0
        self._loaded = False
        self._busy = False
        self._overview: dict[str, Any] = {}
        self._form_transport = "http"
        self._form_transport_buttons: dict[str, Any] = {}
        self._name_edit: QLineEdit | None = None
        self._target_edit: QLineEdit | None = None
        self._add_hint: Any = None
        self._call_server_edit: QLineEdit | None = None
        self._call_tool_edit: QLineEdit | None = None
        self._call_args_edit: QPlainTextEdit | None = None
        self._call_output_view: QPlainTextEdit | None = None
        self._blender_dir_edit: QLineEdit | None = None

    # ------------------------------------------------------------- lifecycle
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self.reload(quiet=self._loaded)

    def reload(self, quiet: bool = False) -> None:
        self._token += 1
        token = self._token
        if not quiet:
            self.loading("正在读取外部 MCP 服务器…")

        def _work() -> dict[str, Any]:
            return dict(self.container.external_mcp.overview())

        def _ok(data: Any) -> None:
            if token != self._token:
                return
            self._loaded = True
            self._overview = data or {}
            self._render()

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.error(message, retry=lambda: self.reload(quiet=False))

        run_task(_work, on_ok=_ok, on_err=_err)

    # ---------------------------------------------------------------- render
    def _render(self) -> None:
        scrollbar = self.scroll_area.verticalScrollBar()
        old_value = scrollbar.value()
        self.clear()
        self._form_transport_buttons = {}
        self._name_edit = None
        self._target_edit = None
        self._add_hint = None
        self._call_server_edit = None
        self._call_tool_edit = None
        self._call_args_edit = None
        self._call_output_view = None
        self._blender_dir_edit = None

        overview = self._overview
        counts = overview.get("counts") or {}
        ports = overview.get("ports") or {}
        servers = overview.get("servers") or []

        # ---- header
        head = Card()
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("外部 MCP 工具（上游桥接）", "h2"))
        top.addWidget(badge(f"{counts.get('servers', 0)} 个服务器", "gray"))
        top.addWidget(badge(f"{counts.get('online', 0)} 在线", "green" if counts.get("online") else "gray"))
        top.addWidget(badge(f"{counts.get('tools', 0)} 个外部工具", "blue" if counts.get("tools") else "gray"))
        top.addStretch(1)
        refresh_btn = make_button("刷新", "ghost", size="sm")
        refresh_btn.clicked.connect(lambda: self.reload(quiet=True))
        top.addWidget(refresh_btn)
        discover_btn = make_button("自动发现本机", "primary", size="sm")
        discover_btn.clicked.connect(self._discover)
        discover_btn.setEnabled(not self._busy)
        top.addWidget(discover_btn)
        probe_all_btn = make_button("探测全部", "ghost", size="sm")
        probe_all_btn.clicked.connect(self._probe_all)
        probe_all_btn.setEnabled(not self._busy and bool(servers))
        top.addWidget(probe_all_btn)
        head.box.addLayout(top)
        head.box.addWidget(
            label(
                "登记外部（上游）MCP 服务器，把它们的工具转成平台工具（ext__<服务器>__<工具>）"
                "交给智能管家与 MCP 客户端调用，"
                "形成「本地文本模型 → 智能管家 → blender-mcp → Blender」链路。"
                "支持 Streamable HTTP、旧版 HTTP+SSE 与 stdio 三种传输。",
                "muted",
                wrap=True,
            )
        )
        port_row = QHBoxLayout()
        port_row.setSpacing(8)
        port_row.addWidget(label("本机端口", "small"))
        bridge_text = (
            "blender-mcp HTTP 桥 8765 · 监听中" if ports.get("http_bridge") else "blender-mcp HTTP 桥 8765 · 未监听"
        )
        port_row.addWidget(badge(bridge_text, "green" if ports.get("http_bridge") else "gray"))
        socket_text = "Blender addon 9876 · 监听中" if ports.get("blender_socket") else "Blender addon 9876 · 未监听"
        port_row.addWidget(badge(socket_text, "green" if ports.get("blender_socket") else "gray"))
        port_row.addStretch(1)
        head.box.addLayout(port_row)
        head.box.addWidget(
            label(
                f"工具名前缀：{overview.get('tool_prefix', 'ext__')} · "
                "写权限受「MCP 集成 → 允许写操作（mcp_write_access）」控制；"
                "外部应用操作默认按写操作对待，关闭后智能管家只能查询不能改动外部应用。",
                "small",
                wrap=True,
            )
        )
        self.body.addWidget(head)

        # ---- blender-mcp install directory override (persisted setting)
        dir_card = Card(flat=True, margins=(14, 10, 14, 10), spacing=4)
        dir_card.box.addWidget(label("Blender MCP 安装目录（可选）", "h3"))
        dir_card.box.addWidget(
            label("留空则按常见目录自动探测；填写后优先使用该目录，优先级高于环境变量。", "small", wrap=True)
        )
        try:
            current_dir = str(
                (self.container.settings.describe().get("external_mcp") or {}).get("blender_mcp_dir") or ""
            )
        except Exception:
            current_dir = ""
        dir_row = QHBoxLayout()
        dir_row.setSpacing(6)
        dir_edit = QLineEdit()
        dir_edit.setPlaceholderText(r"D:\AItools\mcp\blender-mcp")
        dir_edit.setText(current_dir)
        self._blender_dir_edit = dir_edit
        dir_row.addWidget(dir_edit, 1)
        save_dir_btn = make_button("保存目录", "ghost", size="sm")
        save_dir_btn.clicked.connect(self._save_blender_dir)
        dir_row.addWidget(save_dir_btn)
        dir_card.box.addLayout(dir_row)
        self.body.addWidget(dir_card)

        # ---- local candidates
        for cand in overview.get("local_candidates") or []:
            card = Card(flat=True, margins=(14, 10, 14, 10), spacing=4)
            row = QHBoxLayout()
            row.setSpacing(7)
            row.addWidget(label(str(cand.get("name") or cand.get("id")), "h3"))
            row.addWidget(badge("本机预设 · 已识别", "green"))
            row.addStretch(1)
            card.box.addLayout(row)
            target = cand.get("url") or ""
            if cand.get("command"):
                command_parts = [str(cand.get("command") or ""), *[str(a) for a in cand.get("args") or []]]
                sep = "  /  " if target else ""
                target += sep + " ".join(command_parts)
            card.box.addWidget(label(target, "mono", wrap=True, selectable=True))
            if cand.get("install_dir"):
                card.box.addWidget(label(f"安装目录：{cand.get('install_dir')}", "small", wrap=True))
            if not any(s.get("id") == cand.get("id") for s in servers):
                add_btn = make_button(f"登记并探测 {cand.get('name')}", "primary", size="sm")
                add_btn.clicked.connect(lambda _=False, c=dict(cand): self._register_candidate(c))
                brow = QHBoxLayout()
                brow.addStretch(1)
                brow.addWidget(add_btn)
                card.box.addLayout(brow)
            self.body.addWidget(card)

        # ---- add server form
        form = Card()
        form.box.addWidget(card_title("登记新的外部 MCP 服务器"))
        trow = QHBoxLayout()
        trow.setSpacing(6)
        trow.addWidget(label("传输方式", "small"))
        for key in TRANSPORTS:
            b = pill_button(TRANSPORT_LABEL[key])
            b.setChecked(self._form_transport == key)
            b.clicked.connect(lambda _=False, k=key: self._set_form_transport(k))
            self._form_transport_buttons[key] = b
            trow.addWidget(b)
        trow.addStretch(1)
        form.box.addLayout(trow)

        name_row = QHBoxLayout()
        name_row.setSpacing(6)
        name_row.addWidget(label("名称", "small"))
        name_edit = QLineEdit()
        name_edit.setPlaceholderText("例如 Blender (blender-mcp)")
        self._name_edit = name_edit
        name_row.addWidget(name_edit, 1)
        form.box.addLayout(name_row)

        target_row = QHBoxLayout()
        target_row.setSpacing(6)
        target_row.addWidget(label("地址 / 命令", "small"))
        target_edit = QLineEdit()
        target_edit.setPlaceholderText("http://127.0.0.1:8765/mcp 或 python -m blender_mcp")
        self._target_edit = target_edit
        target_row.addWidget(target_edit, 1)
        form.box.addLayout(target_row)

        hint = label(self._target_hint(), "small", wrap=True)
        self._add_hint = hint
        form.box.addWidget(hint)

        arow = QHBoxLayout()
        arow.addStretch(1)
        add_btn = make_button("登记并探测", "primary", size="sm")
        add_btn.clicked.connect(self._add_server)
        add_btn.setEnabled(not self._busy)
        arow.addWidget(add_btn)
        form.box.addLayout(arow)
        self.body.addWidget(form)

        # ---- servers
        if not servers:
            empty = Card()
            empty.box.addWidget(label("尚未登记外部 MCP 服务器", "h3"))
            empty.box.addWidget(
                label(
                    "点击右上角「自动发现本机」可识别通过 LAH_BLENDER_MCP_DIR / LAH_TOOLS_ROOT "
                    "或用户目录安装的 blender-mcp（HTTP 桥 127.0.0.1:8765/mcp，失败自动回退 stdio）；"
                    "也可以用下方表单手动登记任意 MCP 服务器。",
                    "muted",
                    wrap=True,
                )
            )
            self.body.addWidget(empty)
        for server in servers:
            self.body.addWidget(self._server_card(server))

        # ---- test call
        call_card = Card()
        call_card.box.addWidget(card_title("测试调用"))
        call_card.box.addWidget(
            label("向某个外部工具发送参数并查看返回；结果与智能管家调用完全一致（同一服务层）。", "muted", wrap=True)
        )
        crow = QHBoxLayout()
        crow.setSpacing(6)
        crow.addWidget(label("服务器", "small"))
        server_edit = QLineEdit()
        server_edit.setPlaceholderText("服务器 id，如 blender")
        server_edit.setText(str(servers[0].get("id")) if servers else "")
        self._call_server_edit = server_edit
        crow.addWidget(server_edit, 1)
        crow.addWidget(label("工具", "small"))
        tool_edit = QLineEdit()
        tool_edit.setPlaceholderText("外部工具名，如 get_scene_info")
        if servers and (servers[0].get("tools") or []):
            tool_edit.setText(str(servers[0]["tools"][0].get("name")))
        self._call_tool_edit = tool_edit
        crow.addWidget(tool_edit, 1)
        call_card.box.addLayout(crow)

        args_edit = QPlainTextEdit()
        args_edit.setPlaceholderText('参数 JSON 对象，例如 {"code": "import bpy; print(len(bpy.data.objects))"}')
        args_edit.setPlainText("{}")
        args_edit.setFixedHeight(70)
        args_edit.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._call_args_edit = args_edit
        call_card.box.addWidget(args_edit)

        out = QPlainTextEdit()
        out.setReadOnly(True)
        out.setProperty("role", "mono")
        out.setPlaceholderText("调用结果会显示在这里")
        out.setFixedHeight(150)
        out.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._call_output_view = out
        call_card.box.addWidget(out)

        run_row = QHBoxLayout()
        run_row.addStretch(1)
        call_btn = make_button("调用", "primary", size="sm")
        call_btn.clicked.connect(self._invoke_tool)
        call_btn.setEnabled(not self._busy)
        run_row.addWidget(call_btn)
        call_card.box.addLayout(run_row)
        self.body.addWidget(call_card)

        self.add_stretch()
        if old_value:
            QTimer.singleShot(0, lambda: scrollbar.setValue(min(old_value, scrollbar.maximum())))

    def _target_hint(self) -> str:
        if self._form_transport == "stdio":
            return (
                "stdio：第一段是启动命令，其余是参数（如 .venv\\Scripts\\python.exe -m blender_mcp）；"
                "会在调用/探测时按需启动子进程。"
            )
        if self._form_transport == "sse":
            return (
                "旧版 HTTP+SSE：通常形如 http://127.0.0.1:8765/sse；先 GET 建立事件流，再向服务端公布的消息端点 POST。"
            )
        if self._form_transport == "auto":
            return "自动：先尝试 HTTP 地址（含末尾斜杠 / /mcp 变体），失败再回退到 stdio 命令（若同时填写了命令）。"
        return "Streamable HTTP（MCP 2025-03-26）：通常形如 http://127.0.0.1:8765/mcp，自动处理 Mcp-Session-Id 会话头。"

    def _set_form_transport(self, key: str) -> None:
        self._form_transport = key
        for k, b in self._form_transport_buttons.items():
            b.setChecked(k == key)
        if self._add_hint is not None:
            self._add_hint.setText(self._target_hint())

    def _server_card(self, server: dict[str, Any]) -> Card:
        sid = str(server.get("id") or "")
        status = str(server.get("status") or "unknown")
        status_text, status_tone = STATUS_META.get(status, (status, "gray"))
        card = Card()
        row = QHBoxLayout()
        row.setSpacing(7)
        row.addWidget(label(str(server.get("name") or sid), "h2"))
        row.addWidget(label(sid, "mono"))
        row.addWidget(badge(status_text, status_tone))
        row.addWidget(badge(TRANSPORT_LABEL.get(str(server.get("transport")), str(server.get("transport"))), "blue"))
        row.addWidget(badge(f"{server.get('tools_count', 0)} 个工具", "gray"))
        if server.get("preset"):
            row.addWidget(badge("本机预设", "cyan"))
        row.addStretch(1)
        probe_btn = make_button("探测", "ghost", size="sm")
        probe_btn.clicked.connect(lambda _=False, s=sid: self._probe(s))
        probe_btn.setEnabled(not self._busy)
        row.addWidget(probe_btn)
        is_enabled = bool(server.get("enabled"))
        toggle_btn = make_button("停用" if is_enabled else "启用", "ghost", size="sm")
        toggle_btn.clicked.connect(lambda _=False, s=sid, en=is_enabled: self._set_enabled(s, not en))
        toggle_btn.setEnabled(not self._busy)
        row.addWidget(toggle_btn)
        remove_btn = make_button("移除", "ghost", size="sm")
        remove_btn.clicked.connect(lambda _=False, s=sid: self._remove(s))
        remove_btn.setEnabled(not self._busy)
        row.addWidget(remove_btn)
        card.box.addLayout(row)

        target = str(server.get("url") or "")
        if server.get("command"):
            command_line = " ".join([str(server.get("command")), *[str(a) for a in server.get("args") or []]])
            target = (target + "  /  " + command_line) if target else command_line
        if target:
            card.box.addWidget(label(target, "mono", wrap=True, selectable=True))
        probe = server.get("last_probe") or {}
        if probe:
            if probe.get("ok"):
                card.box.addWidget(
                    label(
                        f"上次探测：{probe.get('at') or ''} · "
                        f"{probe.get('server_name') or ''} {probe.get('server_version') or ''}"
                        f" · 协议 {probe.get('protocol_version') or ''} · 用时 {probe.get('elapsed_ms')} ms"
                        f" · 实际连接 {probe.get('transport')} {probe.get('url') or probe.get('command') or ''}",
                        "small",
                        wrap=True,
                    )
                )
            else:
                card.box.addWidget(label(f"上次探测失败：{probe.get('error') or '未知错误'}", "small", wrap=True))
        tools = server.get("tools") or []
        if tools:
            holder = QWidget()
            slot = QVBoxLayout(holder)
            slot.setContentsMargins(0, 6, 0, 0)
            slot.setSpacing(4)
            for tool in tools:
                trow = QHBoxLayout()
                trow.setSpacing(6)
                trow.addWidget(label(str(tool.get("qualified_name") or tool.get("name") or ""), "mono"))
                if tool.get("blocked"):
                    trow.addWidget(badge("已屏蔽", "amber"))
                trow.addStretch(1)
                tool_name = str(tool.get("name") or "")
                tool_blocked = bool(tool.get("blocked"))
                use_btn = make_button("填入测试", "ghost", size="sm")
                use_btn.clicked.connect(lambda _=False, s=sid, t=tool_name: self._fill_call(s, t))
                trow.addWidget(use_btn)
                block_btn = make_button("放行" if tool_blocked else "屏蔽", "ghost", size="sm")
                block_btn.clicked.connect(
                    lambda _=False, s=sid, t=tool_name, b=tool_blocked: self._toggle_block(s, t, b)
                )
                trow.addWidget(block_btn)
                slot.addLayout(trow)
                desc = str(tool.get("description") or "").strip()
                if desc:
                    slot.addWidget(label(desc[:220], "muted", wrap=True))
            card.box.addWidget(holder)
        return card

    # --------------------------------------------------------------- actions
    def _fill_call(self, server_id: str, tool_name: str) -> None:
        if self._call_server_edit is not None:
            self._call_server_edit.setText(server_id)
        if self._call_tool_edit is not None:
            self._call_tool_edit.setText(tool_name)
        self.ctx.toast(f"已填入测试调用：{tool_name}", "success", 1600)

    def _run(self, work: Any, ok_msg: str | None = None) -> None:
        if self._busy:
            return
        self._busy = True

        def _ok(_result: Any) -> None:
            self._busy = False
            if ok_msg:
                self.ctx.toast(ok_msg, "success", 2200)
            self.reload(quiet=True)

        def _err(message: str) -> None:
            self._busy = False
            self.ctx.toast(f"操作失败：{message}", "error", 4200)
            self.reload(quiet=True)

        run_task(work, on_ok=_ok, on_err=_err)

    def _discover(self) -> None:
        def _work() -> dict[str, Any]:
            ext = self.container.external_mcp
            result = ext.discover()
            targets = [str(a.get("id")) for a in result.get("added") or []] + list(result.get("updated") or [])
            for sid in targets:
                ext.probe(sid)
            return result

        self._run(_work, "已自动发现并探测本机外部 MCP 服务器")

    def _probe_all(self) -> None:
        self._run(lambda: self.container.external_mcp.probe_all(), "已重新探测全部外部 MCP 服务器")

    def _probe(self, server_id: str) -> None:
        self._run(lambda: self.container.external_mcp.probe(server_id), f"已探测 {server_id}")

    def _set_enabled(self, server_id: str, enabled: bool) -> None:
        self._run(
            lambda: self.container.external_mcp.set_enabled(server_id, enabled),
            f"已{'启用' if enabled else '停用'} {server_id}",
        )

    def _save_blender_dir(self) -> None:
        value = self._blender_dir_edit.text().strip() if self._blender_dir_edit else ""
        self._run(
            lambda: self.container.settings.update({"external_mcp": {"blender_mcp_dir": value}}),
            "已保存 Blender MCP 目录",
        )

    def _remove(self, server_id: str) -> None:
        self._run(lambda: self.container.external_mcp.remove_server(server_id), f"已移除 {server_id}")

    def _toggle_block(self, server_id: str, tool_name: str, currently_blocked: bool) -> None:
        def _work() -> dict[str, Any]:
            ext = self.container.external_mcp
            overview = ext.overview()
            server = next((s for s in overview.get("servers") or [] if s.get("id") == server_id), None)
            blocked = list((server or {}).get("blocked_tools") or [])
            if currently_blocked:
                blocked = [t for t in blocked if t != tool_name]
            elif tool_name not in blocked:
                blocked.append(tool_name)
            return dict(ext.set_blocked_tools(server_id, blocked))

        self._run(_work, f"已{'放行' if currently_blocked else '屏蔽'} {tool_name}")

    def _register_candidate(self, cand: dict[str, Any]) -> None:
        if not self._confirm_register(cand):
            return

        def _work() -> dict[str, Any]:
            ext = self.container.external_mcp
            entry = ext.add_server(dict(cand))
            ext.probe(str(entry["id"]))
            return dict(entry)

        self._run(_work, f"已登记并探测 {cand.get('name') or cand.get('id')}")

    def _confirm_register(self, payload: dict[str, Any]) -> bool:
        """Warn before registering an upstream MCP server; tests may stub this gate."""

        name = str(payload.get("name") or "外部 MCP 服务器")
        body = (
            f"即将登记外部 MCP 服务器「{name}」。\n\n"
            "该服务器提供的工具会被智能管家与 MCP 客户端调用，可能读写本机外部应用（如 Blender）；"
            "写操作受「MCP 写入权限（mcp_write_access）」开关控制，关闭后仅允许查询、不能改动外部应用。\n\n"
            "确认继续登记吗？"
        )
        confirm = getattr(self.ctx, "confirm", None)
        if callable(confirm):
            return bool(confirm("登记外部 MCP 服务器", body, "确认登记"))
        # Fail closed: without an interactive confirmation gate we never register a
        # new upstream server silently.
        toast = getattr(self.ctx, "toast", None)
        if callable(toast):
            toast("当前环境无法完成确认，已取消登记外部 MCP 服务器。", "warn", 3200)
        return False

    def _add_server(self) -> None:
        name = (self._name_edit.text() if self._name_edit is not None else "").strip()
        target = (self._target_edit.text() if self._target_edit is not None else "").strip()
        transport = self._form_transport
        if not name:
            self.ctx.toast("请填写服务器名称", "error", 2600)
            return
        if not target:
            self.ctx.toast("请填写服务地址（HTTP / SSE）或启动命令（stdio）", "error", 3200)
            return
        payload: dict[str, Any] = {"name": name, "transport": transport}
        if transport == "stdio":
            parts = target.split()
            payload["command"] = parts[0]
            payload["args"] = parts[1:]
        elif transport == "auto":
            payload["url"] = target
        else:
            payload["url"] = target
        if not self._confirm_register(payload):
            return

        def _work() -> dict[str, Any]:
            ext = self.container.external_mcp
            entry = ext.add_server(payload)
            ext.probe(str(entry["id"]))
            return dict(entry)

        self._run(_work, f"已登记并探测 {name}")

    def _invoke_tool(self) -> None:
        server_id = (self._call_server_edit.text() if self._call_server_edit is not None else "").strip()
        tool_name = (self._call_tool_edit.text() if self._call_tool_edit is not None else "").strip()
        raw_args = (self._call_args_edit.toPlainText() if self._call_args_edit is not None else "{}").strip() or "{}"
        if not server_id or not tool_name:
            self.ctx.toast("请填写服务器 id 与工具名", "error", 2600)
            return
        try:
            arguments = json.loads(raw_args)
        except json.JSONDecodeError as exc:
            self.ctx.toast(f"参数不是合法 JSON：{exc}", "error", 3600)
            return
        if not isinstance(arguments, dict):
            self.ctx.toast('参数必须是 JSON 对象，例如 {"code": "print(1)"}', "error", 3600)
            return
        if self._busy:
            return
        self._busy = True
        if self._call_output_view is not None:
            self._call_output_view.setPlainText("正在调用…")

        def _ok(result: Any) -> None:
            self._busy = False
            payload = result if isinstance(result, dict) else {"text": str(result)}
            parts = []
            status = "成功" if payload.get("ok") and not payload.get("is_error") else "外部工具返回错误"
            parts.append(
                f"[{status}] {payload.get('server_id')} · {payload.get('tool')} · {payload.get('transport')}"
                f" · {payload.get('elapsed_ms')} ms"
            )
            text = str(payload.get("text") or "")
            if text:
                parts.append(text)
            if payload.get("structured") is not None:
                dumped = json.dumps(payload.get("structured"), ensure_ascii=False, default=str)
                parts.append("structuredContent: " + dumped)
            if payload.get("truncated"):
                parts.append("（输出过长，已截断）")
            if self._call_output_view is not None:
                self._call_output_view.setPlainText("\n".join(parts))

        def _err(message: str) -> None:
            self._busy = False
            if self._call_output_view is not None:
                self._call_output_view.setPlainText(f"调用失败：{message}")

        run_task(lambda: self.container.external_mcp.call_tool(server_id, tool_name, arguments), on_ok=_ok, on_err=_err)
