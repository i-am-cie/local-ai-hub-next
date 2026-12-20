"""Main window: sidebar navigation, top bar, lazy native pages and toast overlay."""

from __future__ import annotations

import contextlib
import importlib
import inspect
import os
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..config import APP_VERSION, package_root
from ..lifecycle_bridge import build_lifecycle_container
from . import DESKTOP_APP_NAME, DESKTOP_APP_SUBTITLE
from .mcp_http import McpHttpServer
from .theme import COLORS
from .widgets import (
    CATEGORY_LABEL,
    RUNTIME_LABEL,
    BrandMark,
    Card,
    badge,
    clear_layout,
    fmt_gb,
    label,
    make_button,
    make_icon,
    pill_button,
    repolish,
)
from .workers import run_task

# Sidebar shows a small set of top-level groups; related pages live together
# behind an in-group sub-navigation bar (e.g. 模型目录 / 模型广场 / 在线更新).
NAV_GROUPS: list[tuple[str, str, str, list[tuple[str, str, str]]]] = [
    ("dashboard", "总览", "overview", [("dashboard", "总览", "overview")]),
    ("onboarding", "环境引导", "rocket", [("onboarding", "环境引导", "rocket")]),
    (
        "planning",
        "方案与性能",
        "layers",
        [("tiers", "四档位方案", "layers"), ("performance", "性能中心", "bolt")],
    ),
    (
        "model_hub",
        "模型中心",
        "catalog",
        [
            ("catalog", "模型目录", "catalog"),
            ("model_plaza", "模型广场", "box"),
            ("sync", "在线更新", "sync"),
        ],
    ),
    (
        "deploy_assets",
        "部署与资产",
        "deploy",
        [
            ("deploy", "部署中心", "deploy"),
            ("models", "模型库", "database"),
            ("scan", "本机扫描", "scan"),
        ],
    ),
    (
        "workspace",
        "工作台",
        "terminal",
        [("workbench", "工作台", "terminal"), ("coding_tools", "编程接入", "terminal")],
    ),
    (
        "control",
        "智能管控",
        "bot",
        [
            ("assistant", "智能管家", "bot"),
            ("external_mcp", "外部工具", "plug"),
            ("mcp", "MCP 集成", "plug"),
            ("skills", "技能管理", "book"),
        ],
    ),
    (
        "preferences",
        "系统设置",
        "settings",
        [("settings", "设置", "settings"), ("runtime_settings", "模式与开关", "sliders")],
    ),
]

NAV_ITEMS = [child for _group, _label, _icon, children in NAV_GROUPS for child in children]
NAV_CHILD_TO_GROUP: dict[str, str] = {
    key: group_key for group_key, _label, _icon, children in NAV_GROUPS for key, _t, _i in children
}
NAV_GROUP_DEFAULT: dict[str, str] = {
    group_key: children[0][0] for group_key, _label, _icon, children in NAV_GROUPS if children
}

PAGE_MODULES = {
    "dashboard": ("local_ai_hub.desktop.pages.dashboard", "DashboardPage"),
    "onboarding": ("local_ai_hub.desktop.pages.onboarding", "OnboardingPage"),
    "tiers": ("local_ai_hub.desktop.pages.tiers", "TiersPage"),
    "performance": ("local_ai_hub.desktop.pages.performance", "PerformancePage"),
    "catalog": ("local_ai_hub.desktop.pages.catalog", "CatalogPage"),
    "model_plaza": ("local_ai_hub.desktop.pages.model_plaza", "CatalogPage"),
    "deploy": ("local_ai_hub.desktop.pages.deploy", "DeployPage"),
    "models": ("local_ai_hub.desktop.pages.models", "ModelsPage"),
    "workbench": ("local_ai_hub.desktop.pages.workbench", "WorkbenchPage"),
    "coding_tools": ("local_ai_hub.desktop.pages.coding_tools", "CodingToolsPage"),
    "assistant": ("local_ai_hub.desktop.pages.assistant", "AssistantPage"),
    "skills": ("local_ai_hub.desktop.pages.skills", "SkillsPage"),
    "mcp": ("local_ai_hub.desktop.pages.mcp", "McpPage"),
    "external_mcp": ("local_ai_hub.desktop.pages.external_mcp", "ExternalMcpPage"),
    "scan": ("local_ai_hub.desktop.pages.scan", "ScanPage"),
    "sync": ("local_ai_hub.desktop.pages.sync", "SyncPage"),
    "runtime_settings": ("local_ai_hub.desktop.pages.runtime_settings", "SettingsPage"),
    "settings": ("local_ai_hub.desktop.pages.settings", "SettingsPage"),
}

# Restored lifecycle pages use the legacy ``(container, main_window)`` signature.
LEGACY_PAGE_KEYS = {
    "onboarding",
    "model_plaza",
    "deploy",
    "models",
    "workbench",
    "coding_tools",
    "assistant",
    "skills",
    "mcp",
    "external_mcp",
    "runtime_settings",
}

PAGE_META = {
    "dashboard": ("总览", "本机硬件画像、四档位适配、模型资产与目录状态一览"),
    "onboarding": ("环境引导", "首次启动向导：硬件体检 → 检测本机模型与工具 → 选路线 → 挑组件 → 安装部署 → 完成接入"),
    "tiers": ("四档位方案", "从轻松到榨干，逐品类给出模型清单、规划依据与可复制启动命令"),
    "performance": ("性能中心", "本机 AI 跑分、显存计算器、运行时间预测、硬件升级模拟器与推荐策略解释"),
    "catalog": ("模型目录", "搜索与筛选目录模型，查看硬件适配、本机状态与下载/启动说明"),
    "model_plaza": ("模型广场", "可一键部署的文本 / 图像 / 视频 / 3D 模型，按当前硬件评估适配度"),
    "deploy": ("部署中心", "一键部署七阶段流水线：预检、运行时、下载、配置、依赖、启动与验证"),
    "models": ("模型库", "统一管理平台托管模型与本机扫描接入的第三方模型"),
    "workbench": ("工作台", "简单模式默认极简操作，复杂模式解锁高级参数；支持一键进入本机 ComfyUI 进行 AI 漫剧创作"),
    "coding_tools": ("编程接入", "把本机文本模型接入 DSH / Claude Code / Codex / OpenClaw / OpenCode 等主流编程工具"),
    "assistant": ("智能管家", "用本地文本模型以自然语言管控平台：部署、启停、扫描、工作台生成与设置"),
    "skills": ("技能管理", "注册、校验、阅读与检索项目技能（含 UI/UX Pro Max 设计规范与检索）"),
    "mcp": ("MCP 集成", "向外部 AI 代理开放本地模型全生命周期管理能力"),
    "external_mcp": ("外部工具", "登记外部（上游）MCP 服务器如 blender-mcp，把其工具接到智能管家与 MCP 客户端"),
    "scan": ("本机扫描", "只读扫描本机模型资产，配置模型根目录并查看目录匹配结果"),
    "sync": ("在线更新", "通过 Supabase 拉取最新模型目录快照，或恢复内置目录"),
    "runtime_settings": ("模式与开关", "简单/复杂双模式、独立功能开关、智能管家/扫描/部署/工作台配置"),
    "settings": ("设置", "数据目录、诊断方案导出、工具链探测与版本信息"),
}


class MainWindow(QMainWindow):
    def __init__(self, service: Any, lifecycle: Any | None = None):
        super().__init__()
        self.service = service
        self.lifecycle = lifecycle
        if self.lifecycle is None:
            with contextlib.suppress(Exception):
                self.lifecycle = build_lifecycle_container(service.paths)
        self.mcp_http = McpHttpServer(self.lifecycle, port=8765) if self.lifecycle is not None else None
        self.pages: dict[str, QWidget] = {}
        self.nav_buttons: dict[str, QPushButton] = {}
        self.nav_icons: dict[str, str] = {}
        self.nav_labels: dict[str, str] = {}
        self.subnav_buttons: dict[str, QPushButton] = {}
        self.subnav_icons: dict[str, str] = {}
        self.current_key = ""
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._hide_toast)
        self._chrome_token = 0
        self._smoke_timer = QTimer(self)
        self._mode = "simple"
        self._mode_busy = False
        self._active_deploys = 0

        self.setWindowTitle(f"{DESKTOP_APP_NAME} v{APP_VERSION}")
        self.resize(1420, 920)
        self.setMinimumSize(1180, 760)
        self._apply_window_icon()

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_sidebar())

        main = QWidget()
        main.setObjectName("pageRoot")
        ml = QVBoxLayout(main)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(0)
        ml.addWidget(self._build_topbar())
        ml.addWidget(self._build_subnav())
        self.stack = QStackedWidget()
        ml.addWidget(self.stack, 1)
        outer.addWidget(main, 1)

        self._toast = QLabel(self)
        self._toast.setObjectName("toast")
        self._toast.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._toast.hide()

        self.navigate("dashboard")
        if self._should_auto_start_onboarding():
            self.navigate("onboarding")
        self.refresh_chrome()

    def _should_auto_start_onboarding(self) -> bool:
        """First launch opens the guided setup wizard; later launches go to dashboard."""

        if os.environ.get("LAH_SKIP_ONBOARDING") or self.lifecycle is None:
            return False
        try:
            return bool(self.lifecycle.onboarding.should_auto_start())
        except Exception:  # noqa: BLE001
            return False

    def _apply_window_icon(self) -> None:
        icon_path = package_root() / "assets" / "app.ico"
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))

    # ------------------------------------------------------------------ chrome builders
    def _build_sidebar(self) -> QWidget:
        side = QWidget()
        side.setObjectName("sidebar")
        side.setFixedWidth(232)
        lay = QVBoxLayout(side)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        brand = QWidget()
        bl = QHBoxLayout(brand)
        bl.setContentsMargins(16, 16, 12, 14)
        bl.setSpacing(10)
        bl.addWidget(BrandMark(36))
        col = QVBoxLayout()
        col.setSpacing(1)
        title = QLabel("LOCAL AI HUB")
        title.setStyleSheet("font-size: 13px; font-weight: 800; color: #f4f7fb; letter-spacing: 1px;")
        col.addWidget(title)
        col.addWidget(label(DESKTOP_APP_SUBTITLE, "small"))
        bl.addLayout(col, 1)
        lay.addWidget(brand)

        nav_wrap = QWidget()
        nl = QVBoxLayout(nav_wrap)
        nl.setContentsMargins(12, 2, 12, 6)
        nl.setSpacing(2)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        for group_key, group_text, icon_name, _children in NAV_GROUPS:
            btn = make_button(f"  {group_text}", "ghost", icon_name=icon_name)
            btn.setProperty("nav", "true")
            btn.setCheckable(True)
            btn.setFixedHeight(36)
            btn.clicked.connect(lambda _=False, g=group_key: self._open_group(g))
            self._nav_group.addButton(btn)
            self.nav_buttons[group_key] = btn
            self.nav_icons[group_key] = icon_name
            self.nav_labels[group_key] = group_text
            nl.addWidget(btn)
        nl.addStretch(1)

        nav_scroll = QScrollArea()
        nav_scroll.setWidgetResizable(True)
        nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nav_scroll.setStyleSheet(
            "QScrollArea { background: transparent; } QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        nav_scroll.setWidget(nav_wrap)
        nav_scroll.setMinimumHeight(180)
        lay.addWidget(nav_scroll, 1)

        # Dual-mode quick switch card
        mode_card = Card(object_name="modeCard", margins=(12, 10, 12, 10), spacing=5)
        head = QHBoxLayout()
        head.addWidget(label("当前模式", "small"))
        head.addStretch(1)
        self.mode_label = label("简单模式", "h3")
        head.addWidget(self.mode_label)
        mode_card.box.addLayout(head)
        self.mode_note = label("已锁定高级开关，打开即用", "small", wrap=True)
        mode_card.box.addWidget(self.mode_note)
        brow = QHBoxLayout()
        brow.setSpacing(6)
        self.mode_btn_simple = pill_button("简单")
        self.mode_btn_complex = pill_button("复杂")
        self.mode_btn_simple.clicked.connect(lambda: self._quick_mode("simple"))
        self.mode_btn_complex.clicked.connect(lambda: self._quick_mode("complex"))
        brow.addWidget(self.mode_btn_simple, 1)
        brow.addWidget(self.mode_btn_complex, 1)
        mode_card.box.addLayout(brow)
        mode_wrap = QWidget()
        mwl = QVBoxLayout(mode_wrap)
        mwl.setContentsMargins(12, 0, 12, 6)
        mwl.addWidget(mode_card)
        lay.addWidget(mode_wrap)

        catalog_card = Card(object_name="modeCard", margins=(12, 8, 12, 8), spacing=3)
        catalog_card.box.addWidget(label("模型目录", "small"))
        catalog_row = QHBoxLayout()
        self.catalog_version_label = label("—", "h3")
        catalog_row.addWidget(self.catalog_version_label)
        catalog_row.addStretch(1)
        self.catalog_source_badge = badge("内置目录", "gray")
        catalog_row.addWidget(self.catalog_source_badge)
        catalog_card.box.addLayout(catalog_row)
        self.catalog_updated_label = label("更新于 —", "small")
        catalog_card.box.addWidget(self.catalog_updated_label)
        open_sync = make_button("管理 →", "ghost", size="xs")
        open_sync.clicked.connect(lambda: self.navigate("sync"))
        catalog_card.box.addWidget(open_sync, 0, Qt.AlignmentFlag.AlignRight)
        card_wrap = QWidget()
        cwl = QVBoxLayout(card_wrap)
        cwl.setContentsMargins(12, 0, 12, 6)
        cwl.addWidget(catalog_card)
        lay.addWidget(card_wrap)

        version = label(f"v{APP_VERSION} · PySide6 原生桌面 · 无 WebUI", "small")
        version.setAlignment(Qt.AlignmentFlag.AlignCenter)
        version.setWordWrap(True)
        version.setContentsMargins(8, 0, 8, 8)
        lay.addWidget(version)
        return side

    def _build_topbar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("topbar")
        bar.setFixedHeight(66)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(22, 8, 22, 8)
        lay.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.top_title = label("总览", "h2")
        self.top_title.setStyleSheet("font-size: 19px; font-weight: 800;")
        self.top_sub = label("", "small")
        col.addWidget(self.top_title)
        col.addWidget(self.top_sub)
        lay.addLayout(col, 1)
        self.mode_badge = badge("简单模式", "lime")
        lay.addWidget(self.mode_badge)
        self.top_hint_badge = badge("只读探测 · 本机数据", "gray")
        lay.addWidget(self.top_hint_badge)
        self.top_scan_btn = make_button("扫描本机", "secondary", size="sm", icon_name="scan")
        self.top_scan_btn.clicked.connect(self._quick_scan)
        lay.addWidget(self.top_scan_btn)
        self.refresh_btn = make_button("刷新", "secondary", size="sm", icon_name="refresh")
        self.refresh_btn.clicked.connect(self._refresh_current)
        lay.addWidget(self.refresh_btn)
        return bar

    def _build_subnav(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("subnavBar")
        bar.setFixedHeight(42)
        bar.setStyleSheet(
            f"QFrame#subnavBar {{ background: {COLORS['bg']}; border-bottom: 1px solid {COLORS['border']}; }}"
        )
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(22, 4, 22, 4)
        lay.setSpacing(8)
        self._subnav_layout = lay
        self.subnav_bar = bar
        bar.hide()
        return bar

    def _render_subnav(self, active_key: str) -> None:
        clear_layout(self._subnav_layout)
        self.subnav_buttons.clear()
        self.subnav_icons.clear()
        group_key = NAV_CHILD_TO_GROUP.get(active_key, active_key)
        group = next((g for g in NAV_GROUPS if g[0] == group_key), None)
        if group is None or len(group[3]) <= 1:
            self.subnav_bar.hide()
            return
        _key, _label, _icon, children = group
        self._subnav_layout.addWidget(label(f"{group[1]} ·", "small"))
        for child_key, child_text, child_icon in children:
            btn = make_button(f"  {child_text}", "ghost", size="sm", icon_name=child_icon, checkable=True)
            btn.setProperty("pill", "true")
            btn.setChecked(child_key == active_key)
            active = child_key == active_key
            btn.setIcon(make_icon(child_icon, COLORS["accent"] if active else COLORS["muted_fg"]))
            btn.clicked.connect(lambda _=False, k=child_key: self.navigate(k))
            self._subnav_layout.addWidget(btn)
            self.subnav_buttons[child_key] = btn
            self.subnav_icons[child_key] = child_icon
        self._subnav_layout.addStretch(1)
        self.subnav_bar.show()

    def _open_group(self, group_key: str) -> None:
        """Open a sidebar group, keeping the current child when already inside it."""

        group = next((g for g in NAV_GROUPS if g[0] == group_key), None)
        if group is None:
            return
        children = [child[0] for child in group[3]]
        if self.current_key in children:
            # Re-clicking the active group just re-syncs the checked highlight.
            self.navigate(self.current_key)
            return
        self.navigate(NAV_GROUP_DEFAULT.get(group_key, children[0]))

    # ------------------------------------------------------------------ navigation
    def _load_page(self, key: str) -> QWidget:
        module_name, class_name = PAGE_MODULES[key]
        module = importlib.import_module(module_name)
        page_cls = getattr(module, class_name)
        if key in LEGACY_PAGE_KEYS:
            if self.lifecycle is None:
                raise RuntimeError("生命周期子系统尚未初始化")
            return page_cls(self.lifecycle, self)
        return page_cls(self.service, self)

    def navigate(self, key: str, params: dict[str, Any] | None = None) -> None:
        if key in NAV_GROUP_DEFAULT and key not in PAGE_MODULES:
            key = NAV_GROUP_DEFAULT[key]
        if key not in PAGE_MODULES:
            return
        if self.current_key and self.current_key in self.pages and self.current_key != key:
            old = self.pages[self.current_key]
            if hasattr(old, "on_hide"):
                with contextlib.suppress(Exception):
                    old.on_hide()
        page = self.pages.get(key)
        if page is None:
            page = self._load_page(key)
            self.pages[key] = page
            self.stack.addWidget(page)
        self.current_key = key
        self.stack.setCurrentWidget(page)
        active_group = NAV_CHILD_TO_GROUP.get(key, key)
        for k, btn in self.nav_buttons.items():
            active = k == active_group
            btn.setChecked(active)
            btn.setIcon(make_icon(self.nav_icons[k], COLORS["accent"] if active else COLORS["muted_fg"]))
        self._render_subnav(key)
        title, subtitle = PAGE_META.get(key, (key, ""))
        self.top_title.setText(title)
        self.top_sub.setText(subtitle)
        if hasattr(page, "on_show"):
            page.on_show(params or {})

    def _refresh_current(self) -> None:
        page = self.pages.get(self.current_key)
        if page is None:
            return
        if self.current_key in {"dashboard", "model_plaza", "runtime_settings"} and self.lifecycle is not None:
            with contextlib.suppress(Exception):
                self.lifecycle.invalidate_plan()
        self.refresh_chrome()
        if hasattr(page, "refresh"):
            try:
                params = inspect.signature(page.refresh).parameters
                if "force" in params:
                    page.refresh(force=True)
                else:
                    page.refresh()
            except (TypeError, ValueError):
                page.refresh()
        elif hasattr(page, "reload"):
            try:
                page.reload(quiet=True)
            except TypeError:
                page.reload()
        elif hasattr(page, "on_show"):
            page.on_show({})

    def _quick_scan(self) -> None:
        if self.service is None:
            return
        self.navigate("scan")
        page = self.pages.get("scan")
        if page is not None and hasattr(page, "start_scan"):
            page.start_scan()

    def mark_stale(self, *keys: str) -> None:
        for key in keys:
            page = self.pages.get(key)
            if page is not None and hasattr(page, "mark_stale"):
                page.mark_stale()

    def data_changed(self, *keys: str) -> None:
        self.mark_stale(*keys)
        self.refresh_chrome()

    def start_startup_refresh(self, delay_ms: int = 350) -> None:
        """Schedule a background inventory refresh right after the window opens."""

        if getattr(self, "_startup_refresh_started", False):
            return
        self._startup_refresh_started = True
        QTimer.singleShot(delay_ms, self._run_startup_refresh)

    def _run_startup_refresh(self) -> None:
        service = self.service
        lifecycle = self.lifecycle

        def _work() -> dict[str, Any]:
            core_count = 0
            core_matched = 0
            if service is not None:
                try:
                    service.wait_for_auto_scan(timeout=20.0)
                    inv = service.local_inventory(include_items=False)
                    core_count = int(inv.get("count") or 0)
                    core_matched = len(inv.get("installed_models") or [])
                except Exception:  # noqa: BLE001 - startup refresh must not break the app
                    pass
            lifecycle_total = 0
            lifecycle_scan: dict[str, Any] | None = None
            if lifecycle is not None:
                try:
                    lifecycle_scan = lifecycle.discovery.startup_scan(max_age_seconds=3600.0)
                    stats = lifecycle.engine.model_stats()
                    lifecycle_total = int(stats.get("total") or 0)
                except Exception:  # noqa: BLE001
                    pass
            return {
                "core_count": core_count,
                "core_matched": core_matched,
                "lifecycle_total": lifecycle_total,
                "lifecycle_found": int((lifecycle_scan or {}).get("found") or 0),
            }

        def _ok(data: dict[str, Any]) -> None:
            self.mark_stale(
                "dashboard",
                "tiers",
                "catalog",
                "model_plaza",
                "deploy",
                "models",
                "workbench",
                "coding_tools",
                "assistant",
                "scan",
            )
            self.refresh_chrome()
            self._refresh_current()
            total = int(data.get("lifecycle_total") or 0)
            core = int(data.get("core_count") or 0)
            if total or core:
                self.toast(
                    f"已同步本机模型：模型库 {total} 个 · 本地匹配 {int(data.get('core_matched') or 0)} 项",
                    "success",
                    2600,
                )

        run_task(_work, on_ok=_ok, on_err=lambda _msg: None)

    # ------------------------------------------------------------------ chrome refresh
    def refresh_chrome(self) -> None:
        self._chrome_token += 1
        token = self._chrome_token

        def _work() -> dict[str, Any]:
            status = self.service.sync_status() if self.service is not None else {}
            mode = self._mode
            active = 0
            if self.lifecycle is not None:
                with contextlib.suppress(Exception):
                    mode = str(self.lifecycle.settings.get().get("mode") or "simple")
                with contextlib.suppress(Exception):
                    deps = self.lifecycle.engine.list_deployments(limit=30)
                    active = sum(1 for d in deps if d.get("status") in {"queued", "running"})
            return {"status": status, "mode": mode, "active": active}

        def _ok(data: dict[str, Any]) -> None:
            if token != self._chrome_token:
                return
            status = data.get("status") or {}
            version = status.get("local_catalog_version", "—")
            updated = status.get("local_catalog_updated_at") or "—"
            source = str(status.get("catalog_source") or "builtin")
            self.catalog_version_label.setText(f"v{version}")
            self.catalog_updated_label.setText(f"更新于 {updated}")
            if source == "remote":
                self.catalog_source_badge.set_state("远程快照", "cyan")
            else:
                self.catalog_source_badge.set_state("内置目录", "gray")
            self._apply_mode_ui(str(data.get("mode") or "simple"))
            self._active_deploys = int(data.get("active") or 0)
            self._update_deploy_nav()

        run_task(_work, on_ok=_ok)

    def _apply_mode_ui(self, mode: str) -> None:
        self._mode = mode if mode in {"simple", "complex"} else "simple"
        simple = self._mode == "simple"
        self.mode_label.setText("简单模式" if simple else "复杂模式")
        self.mode_note.setText("已锁定高级开关，打开即用" if simple else "全部高级开关已解锁，可独立配置")
        self.mode_btn_simple.setChecked(simple)
        self.mode_btn_complex.setChecked(not simple)
        self.mode_badge.setText("简单模式" if simple else "复杂模式")
        self.mode_badge.set_state("简单模式" if simple else "复杂模式", "lime" if simple else "cyan")

    def _update_deploy_nav(self) -> None:
        group_key = NAV_CHILD_TO_GROUP.get("deploy", "deploy")
        btn = self.nav_buttons.get(group_key)
        if btn is None:
            return
        base = self.nav_labels.get(group_key, "部署与资产")
        btn.setText(f"  {base}（{self._active_deploys}）" if self._active_deploys else f"  {base}")

    def _quick_mode(self, mode: str) -> None:
        if self.lifecycle is None or self._mode_busy or mode == self._mode:
            self._apply_mode_ui(self._mode)
            return
        self._mode_busy = True
        self.mode_btn_simple.setEnabled(False)
        self.mode_btn_complex.setEnabled(False)

        def _ok(_res: Any) -> None:
            self._mode_busy = False
            self.mode_btn_simple.setEnabled(True)
            self.mode_btn_complex.setEnabled(True)
            self.toast(f"已切换到{'简单模式' if mode == 'simple' else '复杂模式'}", "success", 2000)
            self._apply_mode_ui(mode)
            self.settings_changed()

        def _err(message: str) -> None:
            self._mode_busy = False
            self.mode_btn_simple.setEnabled(True)
            self.mode_btn_complex.setEnabled(True)
            self._apply_mode_ui(self._mode)
            self.toast(f"切换模式失败：{message}", "error", 3200)

        lifecycle = self.lifecycle
        run_task(lambda: lifecycle.settings.set_mode(mode), on_ok=_ok, on_err=_err)

    def settings_changed(self) -> None:
        """Called by pages after a settings mutation: refresh chrome + notify pages."""

        self.refresh_chrome()
        for page in self.pages.values():
            if hasattr(page, "on_settings_changed"):
                with contextlib.suppress(Exception):
                    page.on_settings_changed()

    # ------------------------------------------------------------------ toast / confirm
    def toast(self, message: str, tone: str = "info", ms: int | None = None) -> None:
        self._toast.setText(str(message))
        self._toast.setProperty("tone", tone)
        repolish(self._toast)
        self._toast.setMaximumWidth(max(340, self.width() - 140))
        self._toast.adjustSize()
        self._position_toast()
        self._toast.raise_()
        self._toast.show()
        self._toast_timer.start(max(900, int(ms if ms is not None else 2800)))

    def _position_toast(self) -> None:
        if self._toast.isHidden():
            return
        x = max(12, (self.width() - self._toast.width()) // 2)
        y = max(12, self.height() - self._toast.height() - 28)
        self._toast.move(x, y)

    def _hide_toast(self) -> None:
        self._toast.hide()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._position_toast()

    def confirm(self, title: str, text: str, ok_text: str = "确认", *, danger: bool = False) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setIcon(QMessageBox.Icon.Warning if danger else QMessageBox.Icon.Question)
        box.setText(text)
        box.setStandardButtons(QMessageBox.StandardButton.NoButton)
        cancel_btn = QPushButton("取消")
        cancel_btn.setProperty("variant", "secondary")
        ok_btn = QPushButton(ok_text)
        ok_btn.setProperty("variant", "dangerSolid" if danger else "primary")
        box.addButton(cancel_btn, QMessageBox.ButtonRole.RejectRole)
        box.addButton(ok_btn, QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(cancel_btn)
        box.exec()
        return box.clickedButton() is ok_btn

    def _deployment_preflight(self, models: list[dict[str, Any]]) -> dict[str, Any]:
        """Disk/time/source estimates shown before a deployment is confirmed."""

        expected_gb = round(sum(float(m.get("size_gb") or 0.0) for m in models) * 1.05, 2)
        hw: dict[str, Any] = {}
        try:
            hw = self.service.hardware()
        except Exception:  # noqa: BLE001 - preflight is best-effort
            hw = {}
        disk = hw.get("model_disk") or hw.get("data_disk") or {}
        try:
            disk_free = float(disk.get("free_gb") or 0.0) if disk else 0.0
        except (TypeError, ValueError):
            disk_free = 0.0
        disk_mount = str(disk.get("mount") or "目标盘") if disk else "目标盘"
        hf_endpoint = "https://huggingface.co"
        try:
            settings = self.lifecycle.settings.get() if self.lifecycle is not None else {}
            hf_endpoint = str((settings.get("deploy") or {}).get("hf_endpoint") or hf_endpoint)
        except Exception:  # noqa: BLE001
            pass
        non_ollama = [m for m in models if str(m.get("runtime") or "") != "ollama"]
        if not non_ollama:
            source = "Ollama 官方模型库"
            fallback = "手动重新运行 ollama pull / 切换网络"
        elif "hf-mirror" in hf_endpoint:
            source = "hf-mirror.com（HF 国内镜像）"
            fallback = "Hugging Face 官方源"
        else:
            source = "Hugging Face 官方源"
            fallback = "hf-mirror.com（在「模式与开关 → 部署与存储」切换）"
        # Conservative 40 MB/s effective throughput plus 2 minutes per model setup.
        eta_minutes = max(1.0, expected_gb * 1024.0 / 40.0 / 60.0 + len(models) * 2.0) if models else 0.0
        return {
            "expected_gb": expected_gb,
            "disk_free_gb": round(disk_free, 2),
            "disk_mount": disk_mount,
            "disk_ok": bool(disk_free <= 0 or disk_free >= expected_gb + 5.0),
            "disk_known": disk_free > 0,
            "eta_minutes": round(eta_minutes, 1),
            "source": source,
            "fallback": fallback,
        }

    def confirm_deploy(self, model_id: str | None) -> None:
        if not model_id or self.lifecycle is None:
            return
        try:
            model = self.lifecycle.catalog.require(str(model_id))
        except Exception as exc:  # noqa: BLE001
            self.toast(f"无法读取模型信息：{exc}", "error", 3200)
            return
        model_id = str(model.get("id"))
        try:
            existing = self.lifecycle.store.get_model(f"managed:{model_id}")
        except Exception:  # noqa: BLE001
            existing = None
        runtime = str(model.get("runtime") or "")
        category = CATEGORY_LABEL.get(str(model.get("category") or ""), model.get("category") or "—")
        runtime_label = RUNTIME_LABEL.get(runtime, runtime or "—")
        is_community = str(model.get("source_type") or "").lower() == "community" or bool(model.get("uncensored"))
        source_label = "社区无审查模型" if is_community else "官方模型"
        preflight = self._deployment_preflight([model])
        lines = [
            f"模型：{model.get('name')}（{model_id}）",
            f"模型来源：{source_label}",
            f"品类：{category} · 运行时：{runtime_label}",
            f"下载体积：{fmt_gb(model.get('size_gb'), 2)} · 推荐显存：{model.get('recommended_vram_gb', '—')} GB",
            "",
            f"预计占用空间：{preflight['expected_gb']:g} GB",
            (
                f"当前可用空间：{preflight['disk_free_gb']:g} GB（{preflight['disk_mount']}）"
                if preflight["disk_known"]
                else "当前可用空间：未知（部署前将自动检查）"
            ),
            f"预计需要时间：约 {preflight['eta_minutes']:g} 分钟",
            f"下载源：{preflight['source']}",
            f"失败后可切换：{preflight['fallback']}",
            "",
            "确认后将自动执行七阶段部署：环境预检 → 准备运行时 → 下载模型 → 配置与扩展 → "
            "安装依赖 → 启动服务 → 服务验证（下载采用临时文件，支持断点续传与失败重试）。",
        ]
        if not preflight["disk_ok"]:
            lines.append(
                f"注意：当前可用空间小于预计占用空间，部署预检可能提示磁盘空间不足（{preflight['disk_mount']}）。"
            )
        if is_community:
            lines.append("")
            lines.append(
                "提示：社区无审查（abliterated）模型的内容限制少于官方模型，请遵守适用法律法规并自行评估输出风险。"
            )
        if existing:
            lines.append("")
            lines.append(
                f"注意：该模型已存在（状态：{existing.get('status') or '未知'}），继续将强制重新部署并覆盖现有安装。"
            )
        text = "\n".join(lines)
        if not self.confirm("一键确认部署", text, "确认部署"):
            return
        options = {"force": True} if existing else None

        def _ok(dep: Any) -> None:
            dep_id = dep.get("id") if isinstance(dep, dict) else ""
            self.toast(f"部署任务已创建{('：' + str(dep_id)) if dep_id else ''}", "success", 2600)
            self.refresh_chrome()
            self.navigate("deploy")

        def _err(message: str) -> None:
            self.toast(f"无法创建部署：{message}", "error", 4200)

        lifecycle = self.lifecycle
        run_task(lambda: lifecycle.engine.submit(model_id, runtime=None, options=options), on_ok=_ok, on_err=_err)

    def _plan_for(
        self, tier_id: str, strategy: str | None = None, plan: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        if isinstance(plan, dict) and str((plan.get("tier") or {}).get("id") or "") == str(tier_id):
            return plan
        payload = self.service.tiers(strategy=strategy) if strategy else self.service.tiers()
        return next(
            (p for p in payload.get("tiers") or [] if str((p.get("tier") or {}).get("id")) == str(tier_id)),
            None,
        )

    def tier_deploy_items(
        self,
        tier_id: str,
        *,
        strategy: str | None = None,
        plan: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Primary models of a four-tier plan that exist in the deploy catalog.

        When ``plan`` is supplied the exact snapshot shown on the tiers page is
        used, so deployment can never silently fall back to another strategy.
        """

        if self.lifecycle is None:
            return []
        try:
            resolved = self._plan_for(str(tier_id), strategy=strategy, plan=plan)
        except Exception:  # noqa: BLE001
            return []
        if resolved is None:
            return []
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for cat in resolved.get("categories") or []:
            primary = cat.get("primary") or {}
            raw = primary.get("model") or {}
            mid = str(raw.get("id") or "")
            if not mid or mid in seen:
                continue
            try:
                model = self.lifecycle.catalog.require(mid)
            except Exception:  # noqa: BLE001
                continue
            seen.add(mid)
            items.append(
                {
                    "category": str(cat.get("name") or cat.get("category") or ""),
                    "model": model,
                }
            )
        return items

    def confirm_deploy_tier(
        self,
        tier_id: str | None,
        strategy: str | None = None,
        plan: dict[str, Any] | None = None,
    ) -> None:
        """One-click deploy every primary model of the *currently displayed* plan."""

        if not tier_id or self.lifecycle is None:
            return
        try:
            resolved_plan = self._plan_for(str(tier_id), strategy=strategy, plan=plan)
        except Exception as exc:  # noqa: BLE001
            self.toast(f"无法读取档位方案：{exc}", "error", 3200)
            return
        tier_name = str(((resolved_plan or {}).get("tier") or {}).get("name") or tier_id)
        strategy_id = str(
            ((resolved_plan or {}).get("recommendation_strategy") or {}).get("id") or strategy or "balanced"
        )
        strategy_name = str(((resolved_plan or {}).get("recommendation_strategy") or {}).get("name") or strategy_id)
        items = self.tier_deploy_items(str(tier_id), strategy=strategy, plan=resolved_plan)
        if not items:
            self.toast(f"「{tier_name}」模式暂无可一键部署的模型（首选模型可能为本机专属或不在部署目录）", "warn", 3800)
            return
        pending: list[dict[str, Any]] = []
        skipped: list[str] = []
        for item in items:
            model = item["model"]
            mid = str(model.get("id") or "")
            try:
                existing = self.lifecycle.store.get_model(f"managed:{mid}")
            except Exception:  # noqa: BLE001
                existing = None
            if existing is not None:
                skipped.append(str(model.get("name") or mid))
            else:
                pending.append(item)
        if not pending:
            self.toast(f"「{tier_name}」模式的首选模型均已部署，无需重复部署", "success", 3200)
            return
        preflight = self._deployment_preflight([item["model"] for item in pending])
        lines = [
            f"推荐策略：{strategy_name}",
            f"部署档位：{tier_name}",
            f"待部署模型：{len(pending)} 个",
            f"预计下载：{fmt_gb(preflight['expected_gb'], 2)}",
            f"已存在模型：{len(skipped)} 个",
            f"将跳过模型：{len(skipped)} 个",
            "",
            f"预计占用空间：{preflight['expected_gb']:g} GB",
            (
                f"当前可用空间：{preflight['disk_free_gb']:g} GB（{preflight['disk_mount']}）"
                if preflight["disk_known"]
                else "当前可用空间：未知（部署前将自动检查）"
            ),
            f"预计需要时间：约 {preflight['eta_minutes']:g} 分钟",
            f"下载源：{preflight['source']}",
            f"失败后可切换：{preflight['fallback']}",
            "",
            "将按当前页面清单部署（后台排队执行七阶段流水线）：",
        ]
        for item in pending:
            model = item["model"]
            runtime = RUNTIME_LABEL.get(str(model.get("runtime") or ""), str(model.get("runtime") or "—"))
            lines.append(f"• {item['category']}：{model.get('name')}（{runtime} · {fmt_gb(model.get('size_gb'), 2)}）")
        if skipped:
            lines.extend(["", "已部署跳过：" + "、".join(skipped)])
        if not preflight["disk_ok"]:
            lines.append(f"注意：当前可用空间小于预计占用空间，预检可能提示磁盘空间不足（{preflight['disk_mount']}）。")
        lines.extend(
            [
                "",
                "确认后自动执行：环境预检 → 准备运行时 → 下载模型 → 配置与扩展 → 安装依赖 → 启动服务 → 服务验证。",
            ]
        )
        if not self.confirm("一键部署本档推荐", "\n".join(lines), "确认部署"):
            return
        lifecycle = self.lifecycle
        model_ids = [str(item["model"].get("id")) for item in pending]

        def _work() -> dict[str, Any]:
            created: list[str] = []
            errors: list[str] = []
            for mid in model_ids:
                try:
                    dep = lifecycle.engine.submit(mid, runtime=None, options=None)
                    if isinstance(dep, dict) and dep.get("id"):
                        created.append(str(dep["id"]))
                    else:
                        created.append(mid)
                except Exception as exc:  # noqa: BLE001 - keep deploying the rest
                    errors.append(f"{mid}：{exc}")
            return {"created": created, "errors": errors}

        def _ok(result: dict[str, Any]) -> None:
            created = result.get("created") or []
            errors = result.get("errors") or []
            if created and not errors:
                self.toast(f"已为「{tier_name}」模式创建 {len(created)} 个部署任务", "success", 3200)
            elif created:
                self.toast(
                    f"已创建 {len(created)} 个部署任务，{len(errors)} 个失败：{errors[0]}",
                    "warn",
                    4400,
                )
            else:
                self.toast(f"无法创建部署：{errors[0] if errors else '未知错误'}", "error", 4400)
            if created:
                self.refresh_chrome()
                self.navigate("deploy")

        def _err(message: str) -> None:
            self.toast(f"无法创建部署：{message}", "error", 4200)

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ smoke helper
    def smoke_run(self, interval_ms: int = 450) -> None:
        """Visit every page once, then quit (used by packaging smoke tests)."""

        keys = [key for key, _, _ in NAV_ITEMS]
        state = {"index": 0}

        def _step() -> None:
            idx = state["index"]
            if idx >= len(keys):
                self._smoke_timer.stop()
                self.close()
                app = QApplication.instance()
                if app is not None:
                    app.quit()
                return
            self.navigate(keys[idx])
            state["index"] = idx + 1
            self._smoke_timer.setSingleShot(True)
            self._smoke_timer.start(interval_ms)

        self._smoke_timer.setSingleShot(True)
        self._smoke_timer.timeout.connect(_step)
        self._smoke_timer.start(max(120, interval_ms // 3))

    # ------------------------------------------------------------------ shutdown
    def closeEvent(self, event) -> None:  # noqa: N802
        self._toast_timer.stop()
        self._smoke_timer.stop()
        try:
            current = self.pages.get(self.current_key)
            on_hide = getattr(current, "on_hide", None)
            if callable(on_hide):
                on_hide()
        except Exception:  # noqa: BLE001
            pass
        if self.mcp_http is not None:
            with contextlib.suppress(Exception):
                self.mcp_http.stop()
        if self.lifecycle is not None:
            with contextlib.suppress(Exception):
                self.lifecycle.close()
        try:
            from PySide6.QtCore import QThreadPool

            QThreadPool.globalInstance().clear()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)
