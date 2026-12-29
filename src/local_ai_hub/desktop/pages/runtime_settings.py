"""Settings page: dual-mode switch, independent feature switches, subsystem configs, platform info."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..theme import repolish
from ..widgets import (
    Card,
    ResponsiveGrid,
    ScrollPage,
    ToggleSwitch,
    badge,
    card_title,
    fmt_gb,
    hline,
    info_grid,
    label,
    make_button,
)
from ..workers import run_task

ADVANCED_LABELS = (
    ("advanced_workbench", "高级工作台", "在工作台与详情页展示更多高级入口与状态信息。"),
    (
        "custom_generation_params",
        "自定义生成参数",
        "解锁温度、最大生成长度、系统提示词、反向提示词、尺寸、步数、CFG、随机种子、采样器与调度器。",
    ),
    ("deployment_logs", "部署实时日志", "在部署详情、失败原因与模型库中查看完整部署日志与运行时日志。"),
    ("custom_scan_roots", "自定义扫描目录", "允许向模型扫描器追加额外目录，发现更多本地已有模型。"),
)
ADVANCED_FLAGS = {item[0] for item in ADVANCED_LABELS}

#: Deploy toolchain requires Python 3.11+.
PYTHON_MIN = (3, 11)
PYTHON_SOURCE_LABELS = {
    "configured": "手动指定",
    "launcher": "py 启动器",
    "path": "PATH 环境变量",
    "common-dir": "常见安装目录",
    "runtime": "当前运行解释器",
}
BASIC_LABELS = (
    ("show_infeasible_models", "显示硬件不满足的模型", "在模型广场中保留当前硬件无法流畅运行的模型，并说明原因。"),
    ("mcp_write_access", "MCP 写入权限", "允许 MCP 客户端与智能管家执行部署、启停、卸载、切换模式与修改设置。"),
    ("nl_control", "自然语言管控", "启用智能管家页面，用本地文本模型以自然语言控制整个平台。"),
    ("auto_refresh", "自动刷新", "进入页面及操作完成后自动刷新硬件、方案与任务状态。"),
)


class _ModeOption(QFrame):
    """Clickable mode card (title + wrapped description) without QPushButton's long-text minimum width."""

    def __init__(self, title: str, desc: str, selected: bool, on_click, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("modeCard")
        self.setProperty("clickable", True)
        self.setProperty("selected", bool(selected))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._on_click = on_click
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 11, 14, 11)
        lay.setSpacing(5)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(title, "h3"))
        top.addStretch(1)
        self.check_badge = badge("当前使用" if selected else "点击切换", "green" if selected else "gray")
        top.addWidget(self.check_badge)
        lay.addLayout(top)
        lay.addWidget(label(desc, "muted", wrap=True))

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", bool(selected))
        self.check_badge.set_state("当前使用" if selected else "点击切换", "green" if selected else "gray")
        repolish(self)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._on_click()
            event.accept()
            return
        super().mousePressEvent(event)


class SettingsPage(ScrollPage):
    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._token = 0
        self._loaded = False
        self._data: dict[str, Any] = {}
        self._assistant_status: dict[str, Any] = {}
        self._paths: dict[str, str] = {}
        self._configured: dict[str, bool] = {}
        self._features: dict[str, bool] = {}
        self._mode = "simple"
        self._feature_switches: dict[str, ToggleSwitch] = {}
        self._mode_buttons: dict[str, Any] = {}
        self._busy = False
        self._saving_sections: set[str] = set()

    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self.reload(quiet=self._loaded)

    def reload(self, quiet: bool = False) -> None:
        self._token += 1
        token = self._token
        if not quiet:
            self.loading("正在读取设置…")

        def _work() -> dict[str, Any]:
            data = self.container.settings.describe()
            try:
                assistant_status = self.container.assistant.status()
            except Exception:  # noqa: BLE001
                assistant_status = {}
            paths = {}
            for key in ("data_dir", "outputs_dir", "skills_dir", "db_path", "settings_file", "root"):
                paths[key] = str(getattr(self.container.paths, key, "") or "")
            return {"data": data, "assistant": assistant_status, "paths": paths}

        def _ok(result: Any) -> None:
            if token != self._token:
                return
            self._loaded = True
            self._data = result.get("data") or {}
            self._assistant_status = result.get("assistant") or {}
            self._paths = result.get("paths") or {}
            self._configured = dict(self._data.get("configured_features") or {})
            self._features = dict(self._data.get("features") or {})
            self._mode = str(self._data.get("mode") or "simple")
            self._render()

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.error(message, retry=lambda: self.reload(quiet=False))

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ render
    def _render(self) -> None:
        scrollbar = self.scroll.verticalScrollBar()
        old_value = scrollbar.value()
        self.clear()
        self._feature_switches = {}
        self._mode_buttons = {}

        self.body.addWidget(self._mode_card())
        self.body.addWidget(self._features_card())
        self.body.addWidget(self._assistant_card())
        self.body.addWidget(self._scan_card())
        self.body.addWidget(self._deploy_card())
        self.body.addWidget(self._network_card())
        self.body.addWidget(self._workbench_card())
        self.body.addWidget(self._runtime_card())
        self.body.addWidget(self._platform_card())
        self.add_stretch()
        if old_value:
            QTimer.singleShot(0, lambda: scrollbar.setValue(min(old_value, scrollbar.maximum())))

    def _mode_card(self) -> Card:
        card = Card()
        card.layout.addWidget(
            card_title(
                "使用模式",
                badge(
                    "简单模式" if self._mode == "simple" else "专业模式", "green" if self._mode == "simple" else "blue"
                ),
            )
        )
        card.layout.addWidget(
            label(
                "默认使用极简易用的「简单模式」；需要精细控制时切换到「专业模式」，高级功能开关由你独立决定是否开启。",
                "muted",
                wrap=True,
            )
        )
        opts = [
            ("simple", "简单模式", "只保留最常用的入口与基础参数，自动锁定全部高级开关，打开即用，适合直接生成内容。"),
            (
                "complex",
                "专业模式",
                "解锁全部独立功能开关：自定义生成参数、实时部署日志、自定义扫描目录与高级工作台选项。",
            ),
        ]
        mode_cards = []
        for mode, title, desc in opts:
            opt = _ModeOption(title, desc, self._mode == mode, lambda m=mode: self._switch_mode(m))
            opt.setEnabled(not self._busy)
            mode_cards.append(opt)
            self._mode_buttons[mode] = opt
        # Side by side on wide windows, stacked on narrow ones.
        self._mode_grid = ResponsiveGrid(mode_cards, max_cols=2, min_col_width=360, spacing=10, col_options=(2, 1))
        card.layout.addWidget(self._mode_grid)
        return card

    def _switch_row(
        self, flag: str, title: str, desc: str, *, locked: bool, configured: bool, effective: bool, extra_note: str = ""
    ) -> QWidget:
        row_widget = QWidget()
        row = QHBoxLayout(row_widget)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(12)
        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(6)
        title_lbl = label(title, "h3")
        # The internal key (e.g. advanced_workbench) is for power users: tooltip only, never on screen.
        title_lbl.setToolTip(f"功能标识：{flag}")
        top.addWidget(title_lbl)
        if locked:
            top.addWidget(badge("需专业模式", "amber"))
        elif flag in ADVANCED_FLAGS:
            top.addWidget(badge("高级", "blue"))
        top.addStretch(1)
        text_col.addLayout(top)
        text_col.addWidget(label(desc, "muted", wrap=True))
        if extra_note:
            text_col.addWidget(label(extra_note, "small", wrap=True))
        row.addLayout(text_col, 1)
        sw = ToggleSwitch(checked=configured if locked else effective)
        sw.setEnabled(not locked)
        if locked:
            sw.setToolTip("切换到专业模式后可调整")
        sw.toggled.connect(lambda checked, f=flag, s=sw: self._toggle_feature(f, checked, s))
        self._feature_switches[flag] = sw
        row.addWidget(sw, 0, Qt.AlignmentFlag.AlignTop)
        return row_widget

    def _features_card(self) -> Card:
        card = Card()
        card.layout.addWidget(card_title("功能开关"))
        card.layout.addWidget(label("高级功能（专业模式专属）", "h3"))
        locked_all = self._mode == "simple"
        for idx, (flag, title, desc) in enumerate(ADVANCED_LABELS):
            configured = bool(self._configured.get(flag))
            effective = bool(self._features.get(flag))
            extra = ""
            if locked_all:
                extra = (
                    f"当前为简单模式，强制关闭；已预设值：{'开启' if configured else '关闭'}，切换到专业模式后生效。"
                )
            card.layout.addWidget(
                self._switch_row(
                    flag, title, desc, locked=locked_all, configured=configured, effective=effective, extra_note=extra
                )
            )
            if idx < len(ADVANCED_LABELS) - 1:
                card.layout.addWidget(hline())
        card.layout.addWidget(hline())
        card.layout.addWidget(label("基础功能（两种模式均可使用）", "h3"))
        for idx, (flag, title, desc) in enumerate(BASIC_LABELS):
            effective = bool(self._features.get(flag))
            card.layout.addWidget(
                self._switch_row(flag, title, desc, locked=False, configured=effective, effective=effective)
            )
            if idx < len(BASIC_LABELS) - 1:
                card.layout.addWidget(hline())
        return card

    def _toggle_feature(self, flag: str, checked: bool, sw: ToggleSwitch) -> None:
        if flag in ADVANCED_FLAGS and self._mode == "simple":
            sw.setChecked(bool(self._configured.get(flag)), emit=False)
            return
        old = bool(self._configured.get(flag, self._features.get(flag)))
        self._configured[flag] = bool(checked)
        self._features[flag] = bool(checked)

        def _ok(_res: Any) -> None:
            self.ctx.toast("设置已保存", "success", 1400)
            self.ctx.settings_changed()

        def _err(message: str) -> None:
            self._configured[flag] = old
            self._features[flag] = old
            sw.setChecked(old, emit=False)
            self.ctx.toast(f"保存失败：{message}", "error", 3200)

        run_task(lambda: self.container.settings.update({"features": {flag: bool(checked)}}), on_ok=_ok, on_err=_err)

    def _switch_mode(self, mode: str) -> None:
        if self._busy:
            return
        if mode == self._mode:
            for m, opt in self._mode_buttons.items():
                opt.set_selected(m == mode)
            return
        self._busy = True
        for opt in self._mode_buttons.values():
            opt.setEnabled(False)

        def _ok(_res: Any) -> None:
            self._busy = False
            self.ctx.toast(f"已切换到{'简单模式' if mode == 'simple' else '专业模式'}", "success", 2000)
            self.ctx.settings_changed()
            self.reload(quiet=True)

        def _err(message: str) -> None:
            self._busy = False
            self.ctx.toast(f"切换失败：{message}", "error", 3200)
            self.reload(quiet=True)

        run_task(lambda: self.container.settings.set_mode(mode), on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ assistant config
    def _assistant_card(self) -> Card:
        card = Card()
        card.layout.addWidget(
            card_title(
                "智能管家配置",
                badge(
                    "已配置模型" if self._assistant_status.get("model") else "暂无可用模型",
                    "green" if self._assistant_status.get("model") else "amber",
                ),
            )
        )
        if self._assistant_status.get("error"):
            card.layout.addWidget(label(str(self._assistant_status.get("error")), "warn", wrap=True))

        cfg = self._data.get("assistant") or {}
        form = QWidget()
        grid = QVBoxLayout(form)
        grid.setContentsMargins(0, 2, 0, 2)
        grid.setSpacing(8)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label("管家模型", "muted"))
        combo = QComboBox()
        combo.addItem("自动选择（首个可用文本模型）", "")
        available = self._assistant_status.get("available") or []
        seen = set()
        for m in available:
            uid = str(m.get("uid") or "")
            seen.add(uid)
            folder = "运行中" if m.get("status") == "running" else str(m.get("status") or "未知")
            combo.addItem(f"{m.get('name') or uid}（{folder}）", uid)
        cur = str(cfg.get("model_uid") or "")
        if cur and cur not in seen:
            combo.addItem(f"{cur}（当前不可用）", cur)
        idx = combo.findData(cur)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.setMinimumWidth(280)
        # Do not let one very long model name stretch the whole settings card wider than the page.
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(18)
        row.addWidget(combo, 1)
        grid.addLayout(row)

        params = QHBoxLayout()
        params.setSpacing(8)
        params.addWidget(label("温度", "muted"))
        temp = QDoubleSpinBox()
        temp.setRange(0.0, 2.0)
        temp.setSingleStep(0.1)
        temp.setDecimals(2)
        temp.setValue(float(cfg.get("temperature", 0.1)))
        temp.setFixedWidth(84)
        params.addWidget(temp)
        params.addWidget(label("最多工具步数", "muted"))
        steps = QSpinBox()
        steps.setRange(1, 8)
        steps.setValue(int(cfg.get("max_steps", 4)))
        steps.setFixedWidth(78)
        params.addWidget(steps)
        params.addWidget(label("超时(秒)", "muted"))
        timeout = QSpinBox()
        timeout.setRange(5, 600)
        timeout.setSingleStep(5)
        timeout.setValue(int(cfg.get("timeout_seconds", 120)))
        timeout.setFixedWidth(90)
        params.addWidget(timeout)
        params.addStretch(1)
        grid.addLayout(params)
        card.layout.addWidget(form)

        actions = QHBoxLayout()
        actions.addWidget(
            label(
                "修改「自然语言管控」开关后也要保存对应配置；管家模型需为 Ollama 运行中的文本模型。", "small", wrap=True
            ),
            1,
        )
        save_btn = make_button("保存管家配置", "primary", size="sm")
        save_btn.clicked.connect(
            lambda: self._save_assistant(combo.currentData(), temp.value(), steps.value(), timeout.value())
        )
        actions.addWidget(save_btn, 0, Qt.AlignmentFlag.AlignRight)
        card.layout.addLayout(actions)
        return card

    def _save_assistant(self, model_uid: Any, temperature: float, max_steps: int, timeout: int) -> None:
        patch = {
            "assistant": {
                "model_uid": str(model_uid or ""),
                "temperature": round(float(temperature), 2),
                "max_steps": int(max_steps),
                "timeout_seconds": int(timeout),
            }
        }
        self._save_section(patch, "管家配置已保存")

    # ------------------------------------------------------------------ scan config
    def _scan_card(self) -> Card:
        card = Card()
        cfg = self._data.get("scan") or {}
        roots_editable = bool(self._features.get("custom_scan_roots"))
        card.layout.addWidget(
            card_title(
                "模型扫描配置",
                badge(
                    "可编辑自定义目录" if roots_editable else "自定义目录已锁定", "green" if roots_editable else "gray"
                ),
            )
        )
        card.layout.addWidget(label("额外扫描目录（每行一个绝对路径）", "h3"))
        roots_edit = QPlainTextEdit()
        roots_edit.setPlaceholderText("例如：<AI 工具盘>\\Models\n<用户目录>\\HuggingFace\\hub")
        roots_edit.setPlainText("\n".join(str(r) for r in (cfg.get("extra_roots") or [])))
        roots_edit.setFixedHeight(84)
        roots_edit.setEnabled(roots_editable)
        if not roots_editable:
            card.layout.addWidget(
                label(
                    "「自定义扫描目录」属于高级功能：在专业模式中打开对应开关后才能编辑此处内容（已保存的目录仍会保留）。",
                    "small",
                    wrap=True,
                )
            )
        card.layout.addWidget(roots_edit)

        row = QHBoxLayout()
        row.setSpacing(12)
        probe = QCheckBox("探测本机运行中的 AI 服务（Ollama / ComfyUI 等默认端口）")
        probe.setChecked(bool(cfg.get("probe_network", True)))
        row.addWidget(probe)
        row.addWidget(label("扫描深度", "muted"))
        depth = QSpinBox()
        depth.setRange(1, 6)
        depth.setValue(int(cfg.get("max_depth", 3)))
        depth.setFixedWidth(70)
        row.addWidget(depth)
        row.addStretch(1)
        card.layout.addLayout(row)

        actions = QHBoxLayout()
        actions.addStretch(1)
        save_btn = make_button("保存扫描配置", "primary", size="sm")
        save_btn.clicked.connect(
            lambda: self._save_scan(roots_edit.toPlainText(), probe.isChecked(), depth.value(), roots_editable)
        )
        actions.addWidget(save_btn)
        card.layout.addLayout(actions)
        return card

    def _save_scan(self, roots_text: str, probe: bool, depth: int, roots_editable: bool) -> None:
        section: dict[str, Any] = {"probe_network": bool(probe), "max_depth": int(depth)}
        if roots_editable:
            section["extra_roots"] = [line.strip() for line in roots_text.splitlines() if line.strip()]
        self._save_section({"scan": section}, "扫描配置已保存")

    # ------------------------------------------------------------------ deploy config
    def _deploy_card(self) -> Card:
        card = Card()
        cfg = self._data.get("deploy") or {}
        card.layout.addWidget(card_title("部署与存储配置"))
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label("模型存储目录", "muted"))
        models_dir = QLineEdit(str(cfg.get("models_dir") or ""))
        models_dir.setPlaceholderText("留空使用默认：<数据目录>\\models")
        row.addWidget(models_dir, 1)
        card.layout.addLayout(row)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(label("本地服务起始端口", "muted"))
        port = QSpinBox()
        port.setRange(1024, 65000)
        port.setValue(int(cfg.get("port_start", 18000)))
        port.setFixedWidth(100)
        row2.addWidget(port)
        cpu_fallback = QCheckBox("显存不足时允许回退到 CPU 推理（速度较慢）")
        cpu_fallback.setChecked(bool(cfg.get("allow_cpu_fallback", True)))
        row2.addWidget(cpu_fallback)
        row2.addStretch(1)
        card.layout.addLayout(row2)

        row3 = QHBoxLayout()
        row3.setSpacing(8)
        row3.addWidget(label("HF 模型下载源", "muted"))
        hf_combo = QComboBox()
        hf_combo.addItem("Hugging Face 官方（huggingface.co）", "https://huggingface.co")
        hf_combo.addItem("国内镜像（hf-mirror.com）", "https://hf-mirror.com")
        hf_combo.addItem("自定义镜像地址…", "__custom__")
        raw_hf = str(cfg.get("hf_endpoint") or "https://huggingface.co")
        hf_custom_edit = QLineEdit()
        hf_custom_edit.setPlaceholderText("https://你的镜像地址（仅允许 https）")
        if raw_hf in {"https://huggingface.co", "https://hf-mirror.com"}:
            hf_idx = hf_combo.findData(raw_hf)
            hf_combo.setCurrentIndex(hf_idx if hf_idx >= 0 else 0)
        else:
            hf_combo.setCurrentIndex(2)
            hf_custom_edit.setText(raw_hf)

        def _on_hf_mode(_index: int) -> None:
            hf_custom_edit.setVisible(str(hf_combo.currentData()) == "__custom__")

        hf_combo.currentIndexChanged.connect(_on_hf_mode)
        hf_combo.setToolTip(
            "仅影响 huggingface.co 权重下载（ComfyUI / Python 模型）；下载失败会自动尝试另一个源并复用断点。Ollama 模型仍走 Ollama 拉取。"
        )
        row3.addWidget(hf_combo, 1)
        card.layout.addLayout(row3)
        # 先挂到 Card 布局，再同步自定义地址输入框的显示状态；
        # 否则“自定义镜像”用户进入本页时，无父级的输入框会以独立窗口弹一下。
        card.layout.addWidget(hf_custom_edit)
        _on_hf_mode(hf_combo.currentIndex())

        actions = QHBoxLayout()
        actions.addStretch(1)
        save_btn = make_button("保存部署配置", "primary", size="sm")
        save_btn.clicked.connect(
            lambda: self._save_deploy(
                models_dir.text(),
                port.value(),
                cpu_fallback.isChecked(),
                str(hf_combo.currentData() or "https://huggingface.co"),
                hf_custom_edit.text(),
            )
        )
        actions.addWidget(save_btn)
        card.layout.addLayout(actions)
        return card

    def _save_deploy(
        self,
        models_dir: str,
        port_start: int,
        cpu_fallback: bool,
        hf_endpoint: str = "https://huggingface.co",
        hf_custom: str = "",
    ) -> None:
        if hf_endpoint == "__custom__":
            hf_value = str(hf_custom or "").strip()
        else:
            hf_value = str(hf_endpoint or "https://huggingface.co").strip()
        patch = {
            "deploy": {
                "models_dir": str(models_dir or "").strip(),
                "port_start": int(port_start),
                "allow_cpu_fallback": bool(cpu_fallback),
                "hf_endpoint": hf_value,
            }
        }
        self._save_section(patch, "部署配置已保存")

    # ------------------------------------------------------------------ network / autostart
    def _network_card(self) -> Card:
        card = Card()
        net = self._data.get("network") or {}
        system = self._data.get("system") or {}
        card.layout.addWidget(card_title("网络与开机"))

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label("网络代理", "muted"))
        proxy_edit = QLineEdit(str(net.get("proxy") or ""))
        proxy_edit.setPlaceholderText("http://127.0.0.1:7890（留空不使用代理；支持 http/https/socks5）")
        row.addWidget(proxy_edit, 1)
        card.layout.addLayout(row)
        card.layout.addWidget(label("代理保存后对新的下载任务生效；已在运行的下载不会中途切换。", "small", wrap=True))

        arow = QHBoxLayout()
        arow.setSpacing(8)
        autostart = QCheckBox("开机自动启动（启动后最小化到托盘）")
        autostart.setChecked(bool(system.get("autostart", False)))
        arow.addWidget(autostart)
        arow.addStretch(1)
        card.layout.addLayout(arow)
        card.layout.addWidget(
            label("仅写入当前用户的开机启动项；从托盘菜单选择「退出」才会完全关闭应用。", "small", wrap=True)
        )

        actions = QHBoxLayout()
        actions.addStretch(1)
        save_btn = make_button("保存网络与开机", "primary", size="sm")
        save_btn.clicked.connect(lambda: self._save_network(proxy_edit.text(), autostart.isChecked()))
        actions.addWidget(save_btn)
        card.layout.addLayout(actions)
        return card

    def _save_network(self, proxy: str, autostart: bool) -> None:
        saving_keys = {"network", "system"}
        if self._saving_sections & saving_keys:
            self.ctx.toast("该分区正在保存，请稍候再试", "info", 2200)
            return
        self._saving_sections |= saving_keys
        patch = {
            "network": {"proxy": str(proxy or "").strip()},
            "system": {"autostart": bool(autostart)},
        }

        def _done() -> None:
            self._saving_sections -= saving_keys

        def _ok(_res: Any) -> None:
            _done()
            from ..autostart import set_enabled

            ok, message = set_enabled(bool(autostart))
            if not ok:
                self.ctx.toast(message, "warn", 3200)
            else:
                self.ctx.toast("网络与开机设置已保存", "success", 1800)
            self.ctx.settings_changed()

        def _err(message: str) -> None:
            _done()
            self.ctx.toast(f"保存失败：{message}", "error", 3600)

        run_task(lambda: self.container.settings.update(patch), on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ workbench config
    def _workbench_card(self) -> Card:
        card = Card()
        cfg = self._data.get("workbench") or {}
        card.layout.addWidget(card_title("工作台配置"))
        save_outputs = QCheckBox("保存生成结果到输出目录（图片文件与历史记录）")
        save_outputs.setChecked(bool(cfg.get("save_outputs", True)))
        card.layout.addWidget(save_outputs)

        card.layout.addWidget(hline())
        card.layout.addWidget(label("ComfyUI 漫剧创作", "h3"))
        card.layout.addWidget(
            label(
                "工作台「AI 漫剧创作」入口、本机 ComfyUI 检测/扫描、生成与自动启动统一使用这里的目录与端口（默认 8188，范围 1024–65000）；"
                "留空则自动发现本机 ComfyUI。目录需包含 main.py 与 models 文件夹（便携版可填 ComfyUI 或 ComfyUI_windows_portable）。"
                "「停止 ComfyUI」只会结束本工作台自启的实例，手动启动或第三方接入的服务不会被停止。",
                "muted",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label("ComfyUI 目录", "muted"))
        comfy_dir = QLineEdit(str(cfg.get("comfyui_dir") or ""))
        comfy_dir.setPlaceholderText("留空自动发现，如 <用户目录>\\ComfyUI\\ComfyUI_windows_portable\\ComfyUI")
        row.addWidget(comfy_dir, 1)
        browse = make_button("浏览", "secondary", size="sm", icon_name="folder")

        def _pick_comfyui_dir() -> None:
            start = comfy_dir.text().strip() or str(self._paths.get("root") or "")
            picked = QFileDialog.getExistingDirectory(self, "选择 ComfyUI 目录（包含 main.py）", start)
            if picked:
                comfy_dir.setText(picked)

        browse.clicked.connect(_pick_comfyui_dir)
        row.addWidget(browse)
        row.addWidget(label("端口", "muted"))
        try:
            port_value = int(cfg.get("comfyui_port") or 8188)
        except (TypeError, ValueError):
            port_value = 8188
        port = QSpinBox()
        port.setRange(1024, 65000)
        port.setToolTip("本机 ComfyUI 服务端口，默认 8188")
        port.setValue(max(1024, min(65000, port_value)))
        port.setFixedWidth(90)
        row.addWidget(port)
        card.layout.addLayout(row)
        autostart = QCheckBox("未运行时自动启动 ComfyUI（关闭后仅进入已运行的服务）")
        autostart.setChecked(bool(cfg.get("comfyui_autostart", True)))
        card.layout.addWidget(autostart)

        actions = QHBoxLayout()
        actions.addStretch(1)
        save_btn = make_button("保存工作台配置", "primary", size="sm")
        save_btn.clicked.connect(
            lambda: self._save_section(
                {
                    "workbench": {
                        "save_outputs": bool(save_outputs.isChecked()),
                        "comfyui_dir": comfy_dir.text().strip(),
                        "comfyui_port": int(port.value()),
                        "comfyui_autostart": bool(autostart.isChecked()),
                    }
                },
                "工作台配置已保存",
            )
        )
        actions.addWidget(save_btn)
        card.layout.addLayout(actions)
        return card

    # ------------------------------------------------------------------ platform info
    def _platform_card(self) -> Card:
        card = Card()
        from ...lifecycle.config import APP_VERSION, IS_FROZEN

        paths = self._paths
        deploy_cfg = self._data.get("deploy") or {}
        models_dir = str(deploy_cfg.get("models_dir") or "").strip() or str(paths.get("data_dir", "")) + "\\models"
        card.layout.addWidget(card_title("平台与数据目录"))
        pairs = [
            ("应用版本", f"{APP_VERSION} · {'Windows 原生 EXE（PySide6）' if IS_FROZEN else '源码运行（PySide6）'}"),
            ("使用模式", "简单模式" if self._mode == "simple" else "专业模式"),
            ("数据目录", paths.get("data_dir", "")),
            ("模型目录", models_dir),
            ("输出目录", paths.get("outputs_dir", "")),
            ("技能目录", paths.get("skills_dir", "")),
            ("数据库", paths.get("db_path", "")),
            ("资源目录", paths.get("root", "")),
        ]
        card.layout.addWidget(info_grid(pairs, columns=2))
        row = QHBoxLayout()
        row.addStretch(1)
        open_btn = make_button("打开数据目录", "secondary", size="sm")
        data_dir = paths.get("data_dir", "")
        open_btn.setEnabled(bool(data_dir))
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(data_dir)))
        row.addWidget(open_btn)
        card.layout.addLayout(row)
        return card

    # ------------------------------------------------------------------ runtime config
    def _current_python(self) -> dict[str, Any]:
        try:
            from local_ai_hub.config import discover_python_exe

            path, source = discover_python_exe(self.container.settings.get())
            return {"exe": path or "", "source": source}
        except Exception:  # noqa: BLE001
            return {"exe": "", "source": ""}

    def _python_candidates(self) -> list[Any]:
        try:
            from local_ai_hub.lifecycle.deploy import envpython

            return list(envpython.discover_python_candidates(self.container.settings.get()))
        except Exception:  # noqa: BLE001
            return []

    @staticmethod
    def _python_version_label(candidate: Any) -> str:
        version = getattr(candidate, "version", None)
        if isinstance(version, tuple) and len(version) >= 2:
            return f"{version[0]}.{version[1]}"
        return "未知"

    @classmethod
    def _python_notes(
        cls,
        current: dict[str, Any],
        candidates: list[Any],
        configured: str,
        frozen: bool,
    ) -> list[dict[str, str]]:
        notes: list[dict[str, str]] = []
        if frozen:
            notes.append(
                {
                    "severity": "info",
                    "text": "打包后的 LocalAIHub.exe 本身不是 Python 解释器，请选择本机已安装的 python.exe。",
                }
            )
        current_exe = str(current.get("exe") or "")
        if not current_exe and not candidates:
            notes.append(
                {
                    "severity": "warning",
                    "text": "未检测到可用的 Python 解释器；模型虚拟环境需要 Python 3.11 及以上版本。",
                }
            )
        else:
            current_version = None
            for candidate in candidates:
                if getattr(candidate, "exe", "") == current_exe:
                    current_version = getattr(candidate, "version", None)
                    break
            if isinstance(current_version, tuple) and current_version < PYTHON_MIN:
                notes.append(
                    {
                        "severity": "warning",
                        "text": f"当前 Python {current_version[0]}.{current_version[1]} 版本低于要求的 3.11，请切换到 3.11 及以上版本。",
                    }
                )
        if configured:
            has_space = " " in configured
            non_ascii = any(ord(ch) > 127 for ch in configured)
            if non_ascii or has_space:
                notes.append(
                    {
                        "severity": "info",
                        "text": "路径包含中文或空格，平台已做兼容处理；如遇安装或启动异常，可改用纯英文、不含空格的目录。",
                    }
                )
        return notes

    def _restricted_notes(self) -> list[dict[str, Any]]:
        try:
            models = self.container.catalog.models()
        except Exception:  # noqa: BLE001
            return []
        try:
            from local_ai_hub.compat_notes import restricted_python_notes

            return restricted_python_notes(models)
        except Exception:  # noqa: BLE001
            return []

    def _runtime_compat(self) -> dict[str, Any]:
        try:
            snap = self.container.snapshot()
            from local_ai_hub.compat_notes import summarize_compatibility

            return summarize_compatibility(snap.to_dict())
        except Exception:  # noqa: BLE001
            return {}

    def _runtime_card(self) -> Card:
        from ...lifecycle.config import IS_FROZEN

        card = Card()
        runtime = self._data.get("runtime") or {}
        configured = str(runtime.get("python_exe") or "")
        current = self._current_python()
        candidates = self._python_candidates()
        compat = self._runtime_compat()
        level = str(compat.get("level") or "")
        compat_label = str(compat.get("label") or "兼容状态未知")
        badge_tone = "green" if level == "supported" else "amber"
        card.layout.addWidget(card_title("运行时与硬件兼容", badge(compat_label, badge_tone)))

        current_exe = current.get("exe") or "未解析到解释器"
        current_source = PYTHON_SOURCE_LABELS.get(current.get("source") or "", current.get("source") or "")
        card.layout.addWidget(
            label(
                f"当前解释器：{current_exe}" + (f"（{current_source}）" if current_source else ""), "muted", wrap=True
            )
        )

        combo = QComboBox()
        combo.addItem("自动探测（不指定解释器）", "")
        for candidate in candidates:
            version_label = self._python_version_label(candidate)
            source_label = PYTHON_SOURCE_LABELS.get(candidate.source, candidate.source)
            # Short item text (full exe path in the tooltip): a long path used to stretch the card past the viewport.
            combo.addItem(f"Python {version_label} · {source_label}", candidate.exe)
            combo.setItemData(combo.count() - 1, str(candidate.exe), Qt.ItemDataRole.ToolTipRole)
        # Keep the combo's own width demand small; it still stretches to fill the row (stretch=1).
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(22)
        combo.setMinimumWidth(240)
        if configured:
            idx = combo.findData(configured)
            combo.setCurrentIndex(idx if idx >= 0 else 0)
        edit = QLineEdit(configured)
        edit.setPlaceholderText("也可手动输入 python.exe 路径，或点「浏览」选择")

        def _pick_combo(_index: int) -> None:
            edit.setText(str(combo.currentData() or ""))

        combo.currentIndexChanged.connect(_pick_combo)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(combo, 1)
        browse = make_button("浏览", "secondary", size="sm", icon_name="folder")
        browse.clicked.connect(lambda: self._browse_python(edit))
        row.addWidget(browse)
        card.layout.addLayout(row)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(edit, 1)
        auto_btn = make_button("使用自动探测", "secondary", size="sm")
        auto_btn.clicked.connect(lambda: self._save_runtime(""))
        save_btn = make_button("保存解释器", "primary", size="sm")
        save_btn.clicked.connect(lambda: self._save_runtime(edit.text()))
        row2.addWidget(auto_btn)
        row2.addWidget(save_btn)
        card.layout.addLayout(row2)

        for note in self._python_notes(current, candidates, configured, bool(IS_FROZEN)):
            tone = "warn" if note["severity"] == "warning" else "small"
            card.layout.addWidget(label(note["text"], tone, wrap=True))

        for note in self._restricted_notes():
            card.layout.addWidget(label("• " + note["detail"], "small", wrap=True))
        return card

    def _browse_python(self, edit: QLineEdit) -> None:
        start = edit.text().strip() or str(self._paths.get("root") or "")
        picked, _ = QFileDialog.getOpenFileName(
            self, "选择 python.exe", start, "Python 解释器 (python.exe python3.exe)"
        )
        if picked:
            edit.setText(picked)

    def _save_runtime(self, python_exe: str) -> None:
        self._save_section({"runtime": {"python_exe": str(python_exe or "").strip()}}, "运行时配置已保存")

    # ------------------------------------------------------------------ generic save
    def _save_section(self, patch: dict[str, Any], ok_message: str) -> None:
        # 防止同一分区重复点击触发并发写入；不同分区可以并行保存，不静默丢弃。
        saving_keys = set(patch.keys())
        if self._saving_sections & saving_keys:
            self.ctx.toast("该分区正在保存，请稍候再试", "info", 2200)
            return
        self._saving_sections |= saving_keys

        def _done() -> None:
            self._saving_sections -= saving_keys

        def _ok(_res: Any) -> None:
            _done()
            self.ctx.toast(ok_message, "success", 1800)
            self.ctx.settings_changed()

        def _err(message: str) -> None:
            _done()
            self.ctx.toast(f"保存失败：{message}", "error", 3600)

        run_task(lambda: self.container.settings.update(patch), on_ok=_ok, on_err=_err)
