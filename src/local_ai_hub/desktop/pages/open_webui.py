"""Open WebUI 兼容前端桥接配置页（专业模式）。

页面只负责调用 ``container.open_webui`` 提供的本地服务：配置前端地址 / 端口、
启停本地 OpenAI 兼容桥、测试前端连通性、复制本机 Bearer token，并展示连接说明
与可用模型。桥接默认关闭；仅监听本机回环地址，密钥不出本机，本软件不内置、
不捆绑 Open WebUI。
"""

from __future__ import annotations

import contextlib
from typing import Any

from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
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
    copy_to_clipboard,
    label,
    make_button,
)
from ..workers import run_task

_SAFETY_NOTE = (
    "安全说明：兼容桥只监听本机回环地址（127.0.0.1），外部网络无法直接访问；"
    "所有请求都需要携带 Bearer token。本机密钥只保存在本机，不会上传到任何服务；"
    "本软件不内置、不捆绑 Open WebUI，前端需要你自行安装并在上方填写地址。"
)


class OpenWebUiPage(ScrollPage):
    """本地 OpenAI 兼容桥接配置与状态页。"""

    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._loaded = False
        self._busy = False
        self._data: dict[str, Any] = {}
        self._frontend_edit: QLineEdit | None = None
        self._port_spin: QSpinBox | None = None
        self._enabled_switch: ToggleSwitch | None = None
        self._action_btn: Any = None
        self._models_slot: QVBoxLayout | None = None
        self._guide_slot: QVBoxLayout | None = None

    # ------------------------------------------------------------- lifecycle
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self.reload(quiet=self._loaded)

    def refresh(self, force: bool = False) -> None:
        self.reload(quiet=self._loaded and not force)

    def mark_stale(self) -> None:
        self._loaded = False

    # ------------------------------------------------------------- helpers
    def _service(self) -> Any:
        return getattr(self.container, "open_webui", None)

    def _notify(self, message: str, tone: str = "success") -> None:
        toast = getattr(self.ctx, "toast", None)
        if callable(toast):
            toast(message, tone, 3000)

    def _reload_status(self) -> None:
        service = self._service()
        if service is None:
            self.error("Open WebUI 兼容桥接服务尚未就绪。", retry=lambda: self.reload(quiet=False))
            return
        self._busy = True

        def _ok(data: Any) -> None:
            self._busy = False
            self._data = data if isinstance(data, dict) else {}
            self._loaded = True
            self._render()

        def _err(message: str) -> None:
            self._busy = False
            self._notify(f"读取桥接状态失败：{message}", "error")
            self._render()

        run_task(service.status, on_ok=_ok, on_err=_err)

    def reload(self, quiet: bool = False) -> None:
        if not quiet:
            self.loading("正在读取 Open WebUI 桥接状态…")
        self._reload_status()

    # ------------------------------------------------------------- render
    def _render(self) -> None:
        self.clear()
        data = self._data or {}

        running = bool(data.get("bridge_running", data.get("running")))
        enabled = bool(data.get("enabled"))
        endpoint = str(data.get("bridge_url") or data.get("base_url") or "")
        port = int(data.get("port") or 0)
        hint = str(data.get("token_hint") or "")
        last_error = str(data.get("last_error") or "")

        # 状态卡
        status_card = Card()
        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        status_row.addWidget(label("桥接状态", "h3"))
        status_row.addWidget(badge("运行中" if running else "未启动", "green" if running else "amber"))
        status_row.addStretch(1)
        status_card.box.addLayout(status_row)

        if endpoint:
            status_card.box.addWidget(label(f"本地兼容端点：{endpoint}", "small", selectable=True))
        if port:
            status_card.box.addWidget(label(f"监听地址：127.0.0.1:{port}", "small"))
        if hint:
            status_card.box.addWidget(label(f"本机密钥后四位：{hint}（完整密钥仅可在本机复制查看）", "small"))
        status_card.box.addWidget(label(_SAFETY_NOTE, "small", wrap=True))
        if last_error:
            status_card.box.addWidget(label(f"上次错误：{last_error}", "warn", wrap=True))

        self._action_btn = make_button(
            "停止桥接" if running else "启动桥接",
            "primary" if not running else "secondary",
            size="sm",
            icon_name="stop" if running else "play",
        )
        self._action_btn.setEnabled(not self._busy)
        self._action_btn.clicked.connect(self._toggle_bridge)
        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        action_row.addStretch(1)
        action_row.addWidget(self._action_btn)
        status_card.box.addLayout(action_row)
        self.body.addWidget(status_card)

        # 配置卡
        config_card = Card()
        config_card.box.addWidget(card_title("兼容前端与端口"))

        self._frontend_edit = QLineEdit()
        self._frontend_edit.setPlaceholderText("例如：http://127.0.0.1:3000（你自行安装的 Open WebUI 地址）")
        self._frontend_edit.setText(str(data.get("frontend_url") or ""))
        config_card.box.addWidget(label("外部前端地址", "muted"))
        config_card.box.addWidget(self._frontend_edit)

        port_row = QHBoxLayout()
        port_row.setSpacing(8)
        port_row.addWidget(label("本地桥接端口", "muted"))
        self._port_spin = QSpinBox()
        self._port_spin.setRange(1024, 65535)
        self._port_spin.setValue(port or int(data.get("default_port") or 11435))
        port_row.addWidget(self._port_spin)
        port_row.addStretch(1)
        config_card.box.addLayout(port_row)

        enabled_row = QHBoxLayout()
        enabled_row.setSpacing(8)
        enabled_row.addWidget(label("随桥接启用（默认关闭）", "muted"))
        self._enabled_switch = ToggleSwitch(checked=enabled)
        enabled_row.addWidget(self._enabled_switch)
        enabled_row.addStretch(1)
        config_card.box.addLayout(enabled_row)

        config_actions = QHBoxLayout()
        config_actions.setSpacing(8)
        save_btn = make_button("保存配置", "primary", size="sm")
        save_btn.clicked.connect(self._save_config)
        test_btn = make_button("测试前端连通性", "secondary", size="sm")
        test_btn.clicked.connect(self._test_frontend)
        token_btn = make_button("复制本机密钥", "ghost", size="sm", icon_name="copy")
        token_btn.clicked.connect(self._copy_token)
        config_actions.addWidget(save_btn)
        config_actions.addWidget(test_btn)
        config_actions.addWidget(token_btn)
        config_actions.addStretch(1)
        config_card.box.addLayout(config_actions)
        self.body.addWidget(config_card)

        # 可用模型
        models_card = Card()
        models_card.box.addWidget(card_title("可用模型"))
        self._models_slot = QVBoxLayout()
        self._models_slot.setContentsMargins(0, 0, 0, 0)
        self._models_slot.setSpacing(6)
        models = data.get("models") or []
        if isinstance(models, list) and models:
            for item in models:
                if isinstance(item, dict):
                    name = str(item.get("name") or item.get("id") or "未命名模型")
                    mid = str(item.get("id") or "")
                    text = f"{name} · {mid}" if mid and mid != name else name
                else:
                    text = str(item)
                self._models_slot.addWidget(label(text, "small"))
        else:
            self._models_slot.addWidget(label("当前没有可暴露的本机文本模型。", "muted", wrap=True))
        models_card.box.addWidget(QWidget())
        models_card.box.addLayout(self._models_slot)
        self.body.addWidget(models_card)

        # 连接说明
        guide_card = Card()
        guide_card.box.addWidget(card_title("连接说明"))
        self._guide_slot = QVBoxLayout()
        self._guide_slot.setContentsMargins(0, 0, 0, 0)
        self._guide_slot.setSpacing(6)
        guide = self._guide_data()
        if isinstance(guide, dict):
            base_url = str(guide.get("base_url") or "")
            instructions = str(guide.get("instructions") or "")
            if base_url:
                self._guide_slot.addWidget(label(f"Base URL：{base_url}", "small", selectable=True))
            if instructions:
                self._guide_slot.addWidget(label(instructions, "muted", wrap=True))
            guide_models = guide.get("models") or []
            if isinstance(guide_models, list) and guide_models:
                self._guide_slot.addWidget(
                    label(
                        "可选模型："
                        + ", ".join(
                            str(m.get("name") or m.get("id") or "") if isinstance(m, dict) else str(m)
                            for m in guide_models
                        ),
                        "muted",
                        wrap=True,
                    )
                )
        elif isinstance(guide, str) and guide.strip():
            self._guide_slot.addWidget(label(guide, "muted", wrap=True))
        else:
            self._guide_slot.addWidget(
                label(
                    "在外部前端中把 OpenAI 兼容接口地址填为上方本地端点，"
                    "API 密钥使用复制的本机 Bearer token，模型名称从上方可用模型中选择。",
                    "muted",
                    wrap=True,
                )
            )
        guide_card.box.addLayout(self._guide_slot)
        self.body.addWidget(guide_card)

        self.add_stretch()

    def _guide_data(self) -> Any:
        guide = self._data.get("guide") or self._data.get("connection_guide")
        if guide:
            return guide
        service = self._service()
        if service is None:
            return None
        with contextlib.suppress(Exception):
            return service.connection_guide()
        return None

    # ------------------------------------------------------------- actions
    def _collect_config(self) -> dict[str, Any]:
        frontend = self._frontend_edit.text().strip() if self._frontend_edit is not None else ""
        port = int(self._port_spin.value()) if self._port_spin is not None else 0
        enabled = bool(self._enabled_switch.isChecked()) if self._enabled_switch is not None else False
        return {"frontend_url": frontend, "port": port, "enabled": enabled}

    def _save_config(self) -> None:
        service = self._service()
        if service is None:
            self._notify("服务尚未就绪", "warn")
            return
        config = self._collect_config()
        self._busy = True

        def _ok(_data: Any) -> None:
            self._busy = False
            self._notify("配置已保存")
            self._reload_status()

        def _err(message: str) -> None:
            self._busy = False
            self._notify(f"保存配置失败：{message}", "error")

        run_task(
            lambda: service.save_config(**config),
            on_ok=_ok,
            on_err=_err,
        )

    def _test_frontend(self) -> None:
        service = self._service()
        if service is None:
            self._notify("服务尚未就绪", "warn")
            return
        frontend = self._frontend_edit.text().strip() if self._frontend_edit is not None else ""
        self._busy = True

        def _ok(result: Any) -> None:
            self._busy = False
            ok = True
            message = "前端连通性测试通过。"
            if isinstance(result, dict):
                ok = bool(result.get("reachable", True))
                message = str(result.get("error") or message)
                if ok:
                    code = result.get("status_code")
                    message = f"前端可达（HTTP {code}）。" if code else "前端连通性测试通过。"
            self._notify(message, "success" if ok else "warn")

        def _err(message: str) -> None:
            self._busy = False
            self._notify(f"前端测试失败：{message}", "error")

        run_task(lambda: service.test_frontend(frontend_url=frontend), on_ok=_ok, on_err=_err)

    def _toggle_bridge(self) -> None:
        service = self._service()
        if service is None:
            self._notify("服务尚未就绪", "warn")
            return
        running = bool(self._data.get("bridge_running", self._data.get("running")))
        self._busy = True

        def _ok(_data: Any) -> None:
            self._busy = False
            self._notify("桥接已停止" if running else "桥接已启动")
            self._reload_status()

        def _err(message: str) -> None:
            self._busy = False
            self._notify(("停止桥接失败：" if running else "启动桥接失败：") + message, "error")
            self._render()

        action = service.stop_bridge if running else service.start_bridge
        run_task(action, on_ok=_ok, on_err=_err)

    def _copy_token(self) -> None:
        service = self._service()
        if service is None:
            self._notify("服务尚未就绪", "warn")
            return

        def _ok(result: Any) -> None:
            token = ""
            if isinstance(result, dict):
                token = str(result.get("token") or result.get("api_key") or "")
            elif isinstance(result, str):
                token = result
            if not token:
                self._notify("暂未取得本机密钥", "warn")
                return
            copy_to_clipboard(token)
            self._notify("本机密钥已复制到剪贴板，不会在页面上完整显示。")

        def _err(message: str) -> None:
            self._notify(f"获取密钥失败：{message}", "error")

        run_task(service.reveal_token, on_ok=_ok, on_err=_err)

    def connection_guide(self) -> str:
        """Return the service-provided connection guide (best-effort)."""

        service = self._service()
        if service is None:
            return ""
        with contextlib.suppress(Exception):
            guide = service.connection_guide()
            if isinstance(guide, dict):
                return str(guide.get("instructions") or guide.get("guide") or "")
            return str(guide or "")
        return ""
