"""接入总览页：编程工具 / 智能管家 / 外部应用三类接入口一页总览与跳转。"""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from ..widgets import Card, badge, label, make_button
from ..workers import run_task


class AccessOverviewPage(QWidget):
    """汇总三类接入的就绪状态，一键跳转到对应配置页。"""

    def __init__(self, container: Any, main_window: Any) -> None:
        super().__init__()
        self.container = container
        self.ctx = main_window
        self._data: dict[str, Any] = {}
        self._token = 0
        self._loaded = False
        self._build_root()

    def _build_root(self) -> None:
        from ..widgets import ScrollPage

        self._scroll = ScrollPage(self)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self._scroll)

        head = QHBoxLayout()
        head.addWidget(label("接入总览", "h2"))
        head.addStretch(1)
        refresh_btn = make_button("刷新", "secondary", size="sm", icon_name="refresh")
        refresh_btn.clicked.connect(lambda: self.reload(quiet=True))
        head.addWidget(refresh_btn)
        self._scroll.body.addLayout(head)
        self._scroll.body.addWidget(
            label("编程工具、智能管家与外部应用三类接入口的就绪状态与入口汇总。", "muted", wrap=True)
        )

        self._content = QWidget()
        self._layout = QVBoxLayout(self._content)
        self._layout.setSpacing(12)
        self._scroll.body.addWidget(self._content)

    # ------------------------------------------------------------- lifecycle
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self.reload(quiet=self._loaded)

    def on_hide(self) -> None:
        pass

    def refresh(self, force: bool = False) -> None:
        self.reload(quiet=not force)

    def reload(self, quiet: bool = False) -> None:
        self._token += 1
        token = self._token
        if not quiet:
            self._loading("正在汇总接入状态…")

        def _work() -> dict[str, Any]:
            return self._collect()

        def _ok(data: dict[str, Any]) -> None:
            if token != self._token:
                return
            self._data = data
            self._loaded = True
            self._render()

        def _err(message: str) -> None:
            if token != self._token:
                return
            self._error(message)

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------- collection
    def _collect(self) -> dict[str, Any]:
        data: dict[str, Any] = {"coding": {}, "assistant": {}, "external": {}}

        coding = getattr(self.container, "coding_tools", None)
        if coding is not None:
            try:
                overview = coding.overview()
                tools = overview.get("tools") or []
                data["coding"] = {
                    "tools_count": len(tools),
                    "running": bool((overview.get("server") or {}).get("running")),
                    "model": str((overview.get("model") or {}).get("alias") or "—"),
                }
            except Exception as exc:  # noqa: BLE001
                data["coding"] = {"error": str(exc)}

        assistant = getattr(self.container, "assistant", None)
        if assistant is not None:
            try:
                status = assistant.status()
                model = status.get("model") or {}
                data["assistant"] = {
                    "enabled": bool(status.get("enabled")),
                    "model": str(model.get("name") or "未选择"),
                    "tools_count": int(status.get("tools_count") or 0),
                    "error": str(status.get("error") or ""),
                }
            except Exception as exc:  # noqa: BLE001
                data["assistant"] = {"error": str(exc)}

        skills_service = getattr(self.container, "skills", None)
        skills_count = 0
        if skills_service is not None:
            try:
                skills_count = len(skills_service.list_skills())
            except Exception:  # noqa: BLE001
                skills_count = 0
        data["assistant"]["skills_count"] = skills_count

        external = getattr(self.container, "external_mcp", None)
        if external is not None:
            try:
                status = external.status()
                servers = status.get("servers") or []
                online = sum(1 for s in servers if s.get("status") == "online")
                data["external"] = {
                    "servers_count": len(servers),
                    "online_count": online,
                }
            except Exception as exc:  # noqa: BLE001
                data["external"] = {"error": str(exc)}
        return data

    # ------------------------------------------------------------- render
    def _render(self) -> None:
        from ..widgets import clear_layout

        clear_layout(self._layout)
        self._layout.addWidget(self._coding_card(self._data.get("coding") or {}))
        self._layout.addWidget(self._assistant_card(self._data.get("assistant") or {}))
        self._layout.addWidget(self._external_card(self._data.get("external") or {}))
        privacy = Card(flat=True, margins=(16, 12, 16, 12), spacing=4)
        privacy.box.addWidget(label("隐私与安全提示", "h3"))
        privacy.box.addWidget(
            label(
                "所有接入口默认只在本机回环地址（127.0.0.1）上提供服务，不主动上传文件或对话。"
                "启用编程工具、AI 管家或外部 MCP 前，请确认只对可信工具开放；写操作受权限开关控制，"
                "外部服务以你主动配置为准。",
                "muted",
                wrap=True,
            )
        )
        self._layout.addWidget(privacy)
        self._layout.addStretch(1)

    def _status_badge(self, ok: bool, text_ok: str = "就绪", text_bad: str = "未配置") -> Any:
        return badge(text_ok if ok else text_bad, "green" if ok else "gray")

    def _coding_card(self, data: dict[str, Any]) -> Card:
        card = Card()
        top = QHBoxLayout()
        top.addWidget(label("给编程工具用", "h3"))
        top.addStretch(1)
        if data.get("error"):
            top.addWidget(badge("不可用", "red"))
        else:
            top.addWidget(self._status_badge(bool(data.get("tools_count"))))
        card.box.addLayout(top)
        card.box.addWidget(
            label("把本地模型接入 DSH / Claude Code / Codex / OpenCode 等编程工具。", "muted", wrap=True)
        )
        if data.get("error"):
            card.box.addWidget(label(f"状态读取失败：{data['error']}", "small", wrap=True))
        else:
            card.box.addWidget(
                label(
                    f"已接入工具：{data.get('tools_count', 0)} 个 · 当前模型：{data.get('model', '—')} · "
                    f"本地服务：{'运行中' if data.get('running') else '未运行'}",
                    "small",
                    wrap=True,
                )
            )
        row = QHBoxLayout()
        row.addStretch(1)
        btn = make_button("打开编程接入", "secondary", size="sm", icon_name="terminal")
        btn.clicked.connect(lambda: self.ctx.navigate("coding_tools"))
        row.addWidget(btn)
        card.box.addLayout(row)
        return card

    def _assistant_card(self, data: dict[str, Any]) -> Card:
        card = Card()
        top = QHBoxLayout()
        top.addWidget(label("给 AI 管家调用", "h3"))
        top.addStretch(1)
        ready = bool(data.get("model") and data.get("model") != "未选择")
        top.addWidget(self._status_badge(ready))
        card.box.addLayout(top)
        card.box.addWidget(
            label("智能管家以自然语言管控部署、启停、扫描与工作台；技能与工具一并在此汇总。", "muted", wrap=True)
        )
        if data.get("error"):
            card.box.addWidget(label(f"状态：{data['error']}", "small", wrap=True))
        else:
            card.box.addWidget(
                label(
                    f"模型：{data.get('model', '—')} · 工具 {data.get('tools_count', 0)} 个 · "
                    f"技能 {data.get('skills_count', 0)} 个 · {'已启用' if data.get('enabled') else '未启用'}",
                    "small",
                    wrap=True,
                )
            )
        row = QHBoxLayout()
        row.addStretch(1)
        assistant_btn = make_button("打开智能管家", "ghost", size="sm", icon_name="bot")
        assistant_btn.clicked.connect(lambda: self.ctx.navigate("assistant"))
        row.addWidget(assistant_btn)
        skills_btn = make_button("技能管理", "ghost", size="sm", icon_name="book")
        skills_btn.clicked.connect(lambda: self.ctx.navigate("skills"))
        row.addWidget(skills_btn)
        card.box.addLayout(row)
        return card

    def _external_card(self, data: dict[str, Any]) -> Card:
        card = Card()
        top = QHBoxLayout()
        top.addWidget(label("给外部应用桥接", "h3"))
        top.addStretch(1)
        if data.get("error"):
            top.addWidget(badge("不可用", "red"))
        else:
            top.addWidget(self._status_badge(bool(data.get("servers_count"))))
        card.box.addLayout(top)
        card.box.addWidget(label("登记外部（上游）MCP 服务器，把其工具接到智能管家与 MCP 客户端。", "muted", wrap=True))
        if data.get("error"):
            card.box.addWidget(label(f"状态读取失败：{data['error']}", "small", wrap=True))
        else:
            card.box.addWidget(
                label(
                    f"已登记服务器：{data.get('servers_count', 0)} 个 · 在线 {data.get('online_count', 0)} 个",
                    "small",
                    wrap=True,
                )
            )
        row = QHBoxLayout()
        row.addStretch(1)
        ext_btn = make_button("打开外部工具", "ghost", size="sm", icon_name="plug")
        ext_btn.clicked.connect(lambda: self.ctx.navigate("external_mcp"))
        row.addWidget(ext_btn)
        mcp_btn = make_button("MCP 集成", "ghost", size="sm", icon_name="plug")
        mcp_btn.clicked.connect(lambda: self.ctx.navigate("mcp"))
        row.addWidget(mcp_btn)
        card.box.addLayout(row)
        return card

    def _loading(self, text: str) -> None:
        from ..widgets import clear_layout

        clear_layout(self._layout)
        self._layout.addWidget(label(text, "muted"))

    def _error(self, message: str) -> None:
        from ..widgets import clear_layout

        clear_layout(self._layout)
        card = Card()
        card.box.addWidget(label("加载失败", "h2"))
        card.box.addWidget(label(message, "error", wrap=True))
        self._layout.addWidget(card)
