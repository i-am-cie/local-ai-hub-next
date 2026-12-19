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
    ("custom_generation_params", "自定义生成参数", "解锁温度、最大生成长度、系统提示词、反向提示词、尺寸、步数、CFG、随机种子、采样器与调度器。"),
    ("deployment_logs", "部署实时日志", "在部署详情、失败原因与模型库中查看完整部署日志与运行时日志。"),
    ("custom_scan_roots", "自定义扫描目录", "允许向模型扫描器追加额外目录，发现更多本地已有模型。"),
)
ADVANCED_FLAGS = {item[0] for item in ADVANCED_LABELS}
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
        self.body.addWidget(self._workbench_card())
        self.body.addWidget(self._platform_card())
        self.add_stretch()
        if old_value:
            QTimer.singleShot(0, lambda: scrollbar.setValue(min(old_value, scrollbar.maximum())))

    def _mode_card(self) -> Card:
        card = Card()
        card.layout.addWidget(card_title("使用模式", badge("简单模式" if self._mode == "simple" else "复杂模式", "green" if self._mode == "simple" else "blue")))
        card.layout.addWidget(label("默认使用极简易用的「简单模式」；需要精细控制时切换到「复杂模式」，高级功能开关由你独立决定是否开启。", "muted", wrap=True))
        row = QHBoxLayout()
        row.setSpacing(10)
        opts = [
            ("simple", "简单模式", "只保留最常用的入口与基础参数，自动锁定全部高级开关，打开即用，适合直接生成内容。"),
            ("complex", "复杂模式", "解锁全部独立功能开关：自定义生成参数、实时部署日志、自定义扫描目录与高级工作台选项。"),
        ]
        for mode, title, desc in opts:
            opt = _ModeOption(title, desc, self._mode == mode, lambda m=mode: self._switch_mode(m))
            opt.setEnabled(not self._busy)
            row.addWidget(opt, 1)
            self._mode_buttons[mode] = opt
        card.layout.addLayout(row)
        return card

    def _switch_row(self, flag: str, title: str, desc: str, *, locked: bool, configured: bool, effective: bool, extra_note: str = "") -> QWidget:
        row_widget = QWidget()
        row = QHBoxLayout(row_widget)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(10)
        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(title, "h3"))
        top.addWidget(label(flag, "small"))
        if locked:
            top.addWidget(badge("需复杂模式", "amber"))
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
            sw.setToolTip("切换到复杂模式后可调整")
        sw.toggled.connect(lambda checked, f=flag, s=sw: self._toggle_feature(f, checked, s))
        self._feature_switches[flag] = sw
        row.addWidget(sw, 0, Qt.AlignmentFlag.AlignTop)
        return row_widget

    def _features_card(self) -> Card:
        card = Card()
        card.layout.addWidget(card_title("功能开关"))
        card.layout.addWidget(label("高级功能（复杂模式专属）", "h3"))
        locked_all = self._mode == "simple"
        for idx, (flag, title, desc) in enumerate(ADVANCED_LABELS):
            configured = bool(self._configured.get(flag))
            effective = bool(self._features.get(flag))
            extra = ""
            if locked_all:
                extra = f"当前为简单模式，强制关闭；已预设值：{'开启' if configured else '关闭'}，切换到复杂模式后生效。"
            card.layout.addWidget(self._switch_row(flag, title, desc, locked=locked_all, configured=configured, effective=effective, extra_note=extra))
            if idx < len(ADVANCED_LABELS) - 1:
                card.layout.addWidget(hline())
        card.layout.addWidget(hline())
        card.layout.addWidget(label("基础功能（两种模式均可使用）", "h3"))
        for idx, (flag, title, desc) in enumerate(BASIC_LABELS):
            effective = bool(self._features.get(flag))
            card.layout.addWidget(self._switch_row(flag, title, desc, locked=False, configured=effective, effective=effective))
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
            self.ctx.toast(f"已切换到{'简单模式' if mode == 'simple' else '复杂模式'}", "success", 2000)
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
        card.layout.addWidget(card_title("智能管家配置", badge("已配置模型" if self._assistant_status.get("model") else "暂无可用模型", "green" if self._assistant_status.get("model") else "amber")))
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
        actions.addWidget(label("修改「自然语言管控」开关后也要保存对应配置；管家模型需为 Ollama 运行中的文本模型。", "small", wrap=True), 1)
        save_btn = make_button("保存管家配置", "primary", size="sm")
        save_btn.clicked.connect(lambda: self._save_assistant(combo.currentData(), temp.value(), steps.value(), timeout.value()))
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
        card.layout.addWidget(card_title("模型扫描配置", badge("可编辑自定义目录" if roots_editable else "自定义目录已锁定", "green" if roots_editable else "gray")))
        card.layout.addWidget(label("额外扫描目录（每行一个绝对路径）", "h3"))
        roots_edit = QPlainTextEdit()
        roots_edit.setPlaceholderText("例如：D:\\AI\\Models\nE:\\HuggingFace\\hub")
        roots_edit.setPlainText("\n".join(str(r) for r in (cfg.get("extra_roots") or [])))
        roots_edit.setFixedHeight(84)
        roots_edit.setEnabled(roots_editable)
        if not roots_editable:
            card.layout.addWidget(label("「自定义扫描目录」属于高级功能：在复杂模式中打开对应开关后才能编辑此处内容（已保存的目录仍会保留）。", "small", wrap=True))
        card.layout.addWidget(roots_edit)

        row = QHBoxLayout()
        row.setSpacing(10)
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
        save_btn.clicked.connect(lambda: self._save_scan(roots_edit.toPlainText(), probe.isChecked(), depth.value(), roots_editable))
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
        hf_idx = hf_combo.findData(str(cfg.get("hf_endpoint") or "https://huggingface.co"))
        hf_combo.setCurrentIndex(hf_idx if hf_idx >= 0 else 0)
        hf_combo.setToolTip(
            "仅影响 huggingface.co 权重下载（ComfyUI / Python 模型）；下载失败会自动尝试另一个源并复用断点。Ollama 模型仍走 Ollama 拉取。"
        )
        row3.addWidget(hf_combo, 1)
        card.layout.addLayout(row3)

        actions = QHBoxLayout()
        actions.addStretch(1)
        save_btn = make_button("保存部署配置", "primary", size="sm")
        save_btn.clicked.connect(
            lambda: self._save_deploy(
                models_dir.text(),
                port.value(),
                cpu_fallback.isChecked(),
                str(hf_combo.currentData() or "https://huggingface.co"),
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
    ) -> None:
        patch = {
            "deploy": {
                "models_dir": str(models_dir or "").strip(),
                "port_start": int(port_start),
                "allow_cpu_fallback": bool(cpu_fallback),
                "hf_endpoint": str(hf_endpoint or "https://huggingface.co").strip(),
            }
        }
        self._save_section(patch, "部署配置已保存")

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
                "工作台「AI 漫剧创作」入口优先使用这里的目录与端口；留空则自动发现本机 ComfyUI。"
                "目录需包含 main.py 与 models 文件夹（便携版可填 ComfyUI 或 ComfyUI_windows_portable）。",
                "muted",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label("ComfyUI 目录", "muted"))
        comfy_dir = QLineEdit(str(cfg.get("comfyui_dir") or ""))
        comfy_dir.setPlaceholderText("留空自动发现，如 D:\\ComfyUI\\ComfyUI_windows_portable\\ComfyUI")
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
            ("使用模式", "简单模式" if self._mode == "simple" else "复杂模式"),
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

    # ------------------------------------------------------------------ generic save
    def _save_section(self, patch: dict[str, Any], ok_message: str) -> None:
        def _ok(_res: Any) -> None:
            self.ctx.toast(ok_message, "success", 1800)
            self.ctx.settings_changed()

        def _err(message: str) -> None:
            self.ctx.toast(f"保存失败：{message}", "error", 3600)

        run_task(lambda: self.container.settings.update(patch), on_ok=_ok, on_err=_err)