"""Main window: sidebar navigation, top bar, lazy native pages and toast overlay."""

from __future__ import annotations

import contextlib
import importlib
import inspect
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, cast

from PySide6.QtCore import QPoint, Qt, QTimer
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
from . import DESKTOP_APP_NAME, DESKTOP_APP_SUBTITLE, motion
from .links import GITHUB_REPO_URL, open_github_repo
from .mcp_http import McpHttpServer
from .theme import (
    COLORS,
    DEFAULT_THEME,
    apply_theme,
    normalize_theme,
    refresh_widget_tree,
)
from .tray import close_to_tray_enabled, tray_hide_notice_shown
from .widgets import (
    CATEGORY_LABEL,
    RUNTIME_LABEL,
    BrandMark,
    ElidedLabel,
    badge,
    clear_layout,
    fmt_gb,
    label,
    make_button,
    make_icon,
    pill_button,
    refresh_button_icons,
    repolish,
)
from .workers import run_task

logger = logging.getLogger(__name__)

# Sidebar shows a small set of top-level groups; related pages live together
# behind an in-group sub-navigation bar (e.g. 模型目录 / 模型广场 / 在线更新).
NAV_GROUPS: list[tuple[str, str, str, list[tuple[str, str, str]]]] = [
    ("dashboard", "总览", "overview", [("dashboard", "总览", "overview")]),
    (
        "workspace",
        "工作台",
        "terminal",
        [
            ("workbench", "工作台", "terminal"),
            ("coding_tools", "编程接入", "terminal"),
            ("ai_3d", "AI 3D 建模", "box"),
            ("open_webui", "Open WebUI 兼容前端", "plug"),
        ],
    ),
    ("drama", "AI 漫剧", "film", [("drama", "AI 漫剧", "film")]),
    ("works", "我的作品", "image", [("works", "我的作品", "image")]),
    ("community", "社区动态", "rss", [("community", "社区动态", "rss")]),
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
            ("models", "模型库", "database"),
            ("deploy", "部署任务", "deploy"),
            ("scan", "本机扫描", "scan"),
        ],
    ),
    (
        "planning",
        "方案与性能",
        "layers",
        [("tiers", "四档位方案", "layers"), ("performance", "性能中心", "bolt")],
    ),
    (
        "control",
        "智能管控",
        "bot",
        [
            ("access_overview", "接入总览", "plug"),
            ("assistant", "智能管家", "bot"),
            ("external_mcp", "外部工具", "plug"),
            ("mcp", "MCP 集成", "plug"),
            ("skills", "技能管理", "book"),
        ],
    ),
    # v0.24.1: 问题与建议 promoted to a first-class top-level entry so it is
    # reachable in one click from either mode's sidebar (no sub-navigation).
    ("feedback", "问题与建议", "info", [("feedback", "问题与建议", "info")]),
    # v0.29.0: optional cloud services entry in both modes.
    ("cloud", "云服务", "sync", [("cloud", "云服务", "sync")]),
    (
        "preferences",
        "系统设置",
        "settings",
        [
            ("settings", "设置", "settings"),
            ("runtime_settings", "模式与开关", "sliders"),
            ("diagnostics", "系统体检", "scan"),
        ],
    ),
]

# v0.14.0 simple mode: a separate, non-technical navigation; 问题与建议 is a
# standalone top-level entry since v0.24.1 (directly above 设置).
SIMPLE_NAV_GROUPS: list[tuple[str, str, str, list[tuple[str, str, str]]]] = [
    ("dashboard", "首页", "overview", [("dashboard", "首页", "overview")]),
    ("agent", "交给 AI", "bot", [("agent", "交给 AI", "bot")]),
    ("works", "我的作品", "image", [("works", "我的作品", "image")]),
    ("model_hub", "模型下载", "box", [("model_plaza", "模型下载", "box")]),
    ("drama", "AI 漫剧", "film", [("drama", "AI 漫剧", "film")]),
    ("feedback", "问题与建议", "info", [("feedback", "问题与建议", "info")]),
    ("cloud", "云服务", "sync", [("cloud", "云服务", "sync")]),
    ("preferences", "设置", "settings", [("settings", "设置", "settings")]),
]

NAV_ITEMS = [child for _group, _label, _icon, children in NAV_GROUPS for child in children]
SIMPLE_NAV_ITEMS = [child for _group, _label, _icon, children in SIMPLE_NAV_GROUPS for child in children]
NAV_CHILD_TO_GROUP: dict[str, str] = {
    key: group_key for group_key, _label, _icon, children in NAV_GROUPS for key, _t, _i in children
}
NAV_GROUP_DEFAULT: dict[str, str] = {
    group_key: children[0][0] for group_key, _label, _icon, children in NAV_GROUPS if children
}
SIMPLE_CHILD_TO_GROUP: dict[str, str] = {
    key: group_key for group_key, _label, _icon, children in SIMPLE_NAV_GROUPS for key, _t, _i in children
}
# v0.29.2: simple mode hides the workbench from the sidebar; it stays an
# internal page opened from home/task buttons and intentionally has no
# sidebar highlight (never fall back to a wrong group).
SIMPLE_CHILD_TO_GROUP["workbench"] = ""
SIMPLE_GROUP_DEFAULT: dict[str, str] = {
    group_key: children[0][0] for group_key, _label, _icon, children in SIMPLE_NAV_GROUPS if children
}

PAGE_MODULES = {
    "dashboard": ("local_ai_hub.desktop.pages.dashboard", "DashboardPage"),
    "agent": ("local_ai_hub.desktop.pages.agent_mode", "SimpleAgentPage"),
    "onboarding": ("local_ai_hub.desktop.pages.onboarding", "OnboardingPage"),
    "drama": ("local_ai_hub.desktop.pages.drama", "DramaPage"),
    "tiers": ("local_ai_hub.desktop.pages.tiers", "TiersPage"),
    "performance": ("local_ai_hub.desktop.pages.performance", "PerformancePage"),
    "catalog": ("local_ai_hub.desktop.pages.catalog", "CatalogPage"),
    "model_plaza": ("local_ai_hub.desktop.pages.model_plaza", "CatalogPage"),
    "deploy": ("local_ai_hub.desktop.pages.deploy", "DeployPage"),
    "models": ("local_ai_hub.desktop.pages.models", "ModelsPage"),
    "workbench": ("local_ai_hub.desktop.pages.workbench", "WorkbenchPage"),
    "works": ("local_ai_hub.desktop.pages.works", "WorksPage"),
    "ai_3d": ("local_ai_hub.desktop.pages.ai_3d", "Ai3dPage"),
    "open_webui": ("local_ai_hub.desktop.pages.open_webui", "OpenWebUiPage"),
    "community": ("local_ai_hub.desktop.pages.community", "CommunityPage"),
    "access_overview": ("local_ai_hub.desktop.pages.access_overview", "AccessOverviewPage"),
    "coding_tools": ("local_ai_hub.desktop.pages.coding_tools", "CodingToolsPage"),
    "assistant": ("local_ai_hub.desktop.pages.assistant", "AssistantPage"),
    "skills": ("local_ai_hub.desktop.pages.skills", "SkillsPage"),
    "mcp": ("local_ai_hub.desktop.pages.mcp", "McpPage"),
    "external_mcp": ("local_ai_hub.desktop.pages.external_mcp", "ExternalMcpPage"),
    "scan": ("local_ai_hub.desktop.pages.scan", "ScanPage"),
    "sync": ("local_ai_hub.desktop.pages.sync", "SyncPage"),
    "runtime_settings": ("local_ai_hub.desktop.pages.runtime_settings", "SettingsPage"),
    "settings": ("local_ai_hub.desktop.pages.settings", "SettingsPage"),
    "diagnostics": ("local_ai_hub.desktop.pages.diagnostics", "DiagnosticsPage"),
    "feedback": ("local_ai_hub.desktop.pages.feedback", "FeedbackPage"),
    "cloud": ("local_ai_hub.desktop.pages.cloud", "CloudPage"),
}

# v0.14.0 simple-mode page classes override selected keys only in simple mode.
SIMPLE_PAGE_CLASSES = {
    "dashboard": ("local_ai_hub.desktop.pages.simple", "SimpleHomePage"),
    "agent": ("local_ai_hub.desktop.pages.agent_mode", "SimpleAgentPage"),
    "model_plaza": ("local_ai_hub.desktop.pages.simple", "SimpleDownloadsPage"),
    "settings": ("local_ai_hub.desktop.pages.simple", "SimpleSettingsPage"),
}

SIMPLE_PAGE_META = {
    "dashboard": ("首页", "从这里开始：交给 AI、画图、做 AI 漫剧"),
    "agent": ("交给 AI", "说出需求，AI 自动规划、查缺并先征得你的同意，再一步步完成并交付结果"),
    "workbench": ("工作台", "选一个任务，直接开始；模型和参数已自动帮你准备好"),
    "works": ("我的作品", "这里是你生成过的图片与漫剧，可随时删除清理"),
    "model_plaza": ("模型下载", "按用途挑一个模型，一键下载并使用"),
    "drama": ("AI 漫剧", "一句话想法 + 题材，一键生成漫剧"),
    "community": ("AI 新鲜事", "看看 AI 圈最近的新鲜事，点标题就能看原文"),
    "settings": ("设置", "模式切换、新手引导、在线更新、数据目录与帮助"),
    "feedback": ("问题与建议", "匿名提交问题与建议，可选绑定账号，查看工单处理进度"),
    "cloud": ("云服务", "可选的账号登录、配置同步、任务历史、手机远程查看与团队工作区"),
}

# Restored lifecycle pages use the legacy ``(container, main_window)`` signature.
LEGACY_PAGE_KEYS = {
    "agent",
    "onboarding",
    "drama",
    "model_plaza",
    "deploy",
    "models",
    "workbench",
    "works",
    "ai_3d",
    "open_webui",
    "community",
    "access_overview",
    "coding_tools",
    "assistant",
    "skills",
    "mcp",
    "external_mcp",
    "runtime_settings",
    "diagnostics",
    "feedback",
    "cloud",
}

PAGE_META = {
    "dashboard": ("总览", "这台电脑的硬件、能跑的模型和推荐方案一览"),
    "agent": ("交给 AI", "用一句话描述需求，自动盘点本机能力、列出缺件与计划，经你同意后执行并交付结果"),
    "onboarding": ("环境引导", "第一次使用时跟着向导做：电脑体检 → 找模型和工具 → 选路线 → 挑组件 → 安装 → 开始使用"),
    "drama": ("AI 漫剧", "写一句话或一个题材，一步步做成 AI 漫剧；专业模式可管理角色、分镜与成片导出"),
    "tiers": ("四档位方案", "从轻松到榨干，逐品类给出模型清单、规划依据与可复制启动命令"),
    "performance": ("性能中心", "本机 AI 跑分、显存计算器、运行时间预测、硬件升级模拟器与推荐策略解释"),
    "catalog": ("模型目录", "搜索与筛选目录模型，查看硬件适配、本机状态与下载/启动说明"),
    "model_plaza": ("模型广场", "可一键部署的文本 / 图像 / 视频 / 3D 模型，按当前硬件评估适配度"),
    "deploy": ("部署任务", "一键部署七阶段流水线：预检、运行时、下载、配置、依赖、启动与验证"),
    "models": ("模型库", "管理已经下载和扫描到的模型，查看状态与所在位置"),
    "workbench": ("工作台", "选一个任务直接开始；专业模式可调高级参数，也可一键进入本机 ComfyUI 做 AI 漫剧"),
    "works": ("我的作品", "统一查看和管理图片与 AI 漫剧项目"),
    "ai_3d": ("AI 3D 建模", "用自然语言描述需求，在本机生成并预览 3D 模型脚本与产物，可导出文件"),
    "open_webui": ("Open WebUI 兼容前端", "把本机文本模型经 OpenAI 兼容桥接暴露给外部前端，仅监听本机回环地址"),
    "community": ("社区动态", "看看 AI 圈最近的新鲜事，点标题就能看原文"),
    "access_overview": ("接入总览", "编程工具 / 智能管家 / 外部应用三类接入口一页总览与跳转"),
    "coding_tools": ("编程接入", "把本机文本模型接入 DSH / Claude Code / Codex / OpenClaw / OpenCode 等主流编程工具"),
    "assistant": ("智能管家", "用本地文本模型以自然语言管控平台：部署、启停、扫描、工作台生成与设置"),
    "skills": ("技能管理", "注册、校验、阅读与检索项目技能（含 UI/UX Pro Max 设计规范与检索）"),
    "mcp": ("MCP 集成", "向外部 AI 代理开放本地模型全生命周期管理能力"),
    "external_mcp": ("外部工具", "登记外部（上游）MCP 服务器如 blender-mcp，把其工具接到智能管家与 MCP 客户端"),
    "scan": ("本机扫描", "看看这台电脑里已经装了哪些模型，并设置要查找的模型文件夹"),
    "sync": ("在线更新", "从 Supabase / GitHub 实时同步模型目录，并检查软件本体更新"),
    "runtime_settings": ("模式与开关", "切换简单 / 专业模式，打开或关闭各项功能"),
    "settings": ("设置", "外观、数据目录、诊断导出与版本信息"),
    "diagnostics": ("系统体检", "逐项检查硬件、环境、端口和配置，并提供修复建议与备份恢复"),
    "feedback": ("问题与建议", "匿名提交问题与建议，可选绑定账号，查看工单处理进度"),
    "cloud": ("云服务", "可选的账号登录、配置同步、任务历史、手机远程查看与团队工作区"),
}


class MainWindow(QMainWindow):
    def __init__(self, service: Any, lifecycle: Any | None = None):
        super().__init__()
        self.service = service
        self.lifecycle = lifecycle
        if self.lifecycle is None:
            with contextlib.suppress(Exception):
                self.lifecycle = build_lifecycle_container(service.paths, hub=service)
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
        self._toast_timer.timeout.connect(self._toast_tick_out)
        self._chrome_token = 0
        self._smoke_timer = QTimer(self)
        self._mode = "simple"
        # v0.14.0: read the persisted mode synchronously so the very first sidebar/page
        # matches it (complex users must not see a simple sidebar flash or empty stack).
        if self.lifecycle is not None:
            with contextlib.suppress(Exception):
                saved_mode = str(self.lifecycle.settings.get().get("mode") or "simple")
                if saved_mode in {"simple", "complex"}:
                    self._mode = saved_mode
        self._mode_busy = False
        self._active_deploys = 0
        motion.install(QApplication.instance())
        self._apply_motion_preferences()
        self._update_banner_ignored = False
        self._update_check_running = False
        self._update_report: dict[str, Any] | None = None
        self._theme = DEFAULT_THEME
        # System tray state (attached by desktop_app or injected by tests).
        self._tray_controller: Any = None
        self._force_quit = False
        self._tray_hidden = False
        self._shutdown_done = False
        self._tray_notice_marked = False

        self.setWindowTitle(f"{DESKTOP_APP_NAME} v{APP_VERSION}")
        self.resize(1420, 920)
        # 最小高度对齐 720：主内容区可滚动，1280×720 这类紧凑笔记本窗口能自然放下，
        # 不会被最小尺寸约束钳到 760。
        self.setMinimumSize(1180, 720)
        self._apply_window_icon()
        # Restore the persisted theme (warm light is default) before building widgets
        # so icons / inline styles are created with the right palette.
        self._apply_saved_theme()

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._outer_layout = outer
        self._sidebar = self._build_sidebar()
        outer.addWidget(self._sidebar)

        main = QWidget()
        main.setObjectName("pageRoot")
        ml = QVBoxLayout(main)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(0)
        ml.addWidget(self._build_topbar())
        ml.addWidget(self._build_update_banner())
        ml.addWidget(self._build_subnav())
        self.stack = QStackedWidget()
        self.stack.setObjectName("pageStack")
        ml.addWidget(self.stack, 1)
        outer.addWidget(main, 1)

        self._toast = QLabel(self)
        self._toast.setObjectName("toast")
        self._toast.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._toast.setWordWrap(True)
        self._toast.hide()

        # v0.29.2: simple mode lands on 首页 (workbench is an internal task page),
        # professional mode keeps landing on 工作台.
        self.navigate(self._default_page_key())
        if self._should_auto_start_onboarding():
            self.navigate("onboarding")
        self.refresh_chrome()

    def _should_auto_start_onboarding(self) -> bool:
        """Open the wizard on a fresh install, or resume an interrupted wizard.

        State source of truth is the onboarding service (``onboarding.json``):
        - ``not_started``: fresh install, auto-open the wizard;
        - ``in_progress``: wizard was interrupted (window closed / crash),
          relaunch returns to the saved step and keeps choices;
        - ``dismissed`` / ``completed``: never auto-open.

        The legacy settings ``first_run_done`` flag only suppresses old users
        after an explicit skip/complete; it is **not** written when the wizard
        merely opens, so an interrupted wizard still resumes on next launch.
        """

        if os.environ.get("LAH_SKIP_ONBOARDING") or self.lifecycle is None:
            return False
        try:
            settings = self.lifecycle.settings
            done_getter = getattr(settings, "onboarding_first_run_done", None)
            if callable(done_getter) and done_getter():
                return False
            ob = self.lifecycle.onboarding
            fresh = bool(getattr(ob, "should_auto_start", lambda: False)())
            resume = bool(getattr(ob, "should_resume", lambda: False)())
            return fresh or resume
        except Exception:  # noqa: BLE001
            return False

    def _apply_window_icon(self) -> None:
        icon_path = package_root() / "assets" / "app.ico"
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))

    # ------------------------------------------------------------------ mode-aware navigation
    def _active_nav_groups(self) -> list[tuple[str, str, str, list[tuple[str, str, str]]]]:
        return SIMPLE_NAV_GROUPS if self._mode == "simple" else NAV_GROUPS

    def _active_child_to_group(self) -> dict[str, str]:
        return SIMPLE_CHILD_TO_GROUP if self._mode == "simple" else NAV_CHILD_TO_GROUP

    def _active_group_default(self) -> dict[str, str]:
        return SIMPLE_GROUP_DEFAULT if self._mode == "simple" else NAV_GROUP_DEFAULT

    def _default_page_key(self) -> str:
        """Landing page after startup/mode switch: 首页 in simple, 工作台 in complex."""

        return "dashboard" if self._mode == "simple" else "workbench"

    def _rebuild_nav_for_mode(self) -> None:
        """Rebuild the whole navigation and lazily loaded pages after a mode switch."""

        if not hasattr(self, "_sidebar"):
            return
        old = self._sidebar
        self._outer_layout.removeWidget(old)
        # hide before detaching: a visible parentless widget becomes a stray
        # top-level window until deleteLater() is processed on Windows.
        old.hide()
        old.setParent(None)
        old.deleteLater()
        self.nav_buttons.clear()
        self.nav_icons.clear()
        self.nav_labels.clear()
        self.subnav_buttons.clear()
        self.subnav_icons.clear()
        self._sidebar = self._build_sidebar()
        self._outer_layout.insertWidget(0, self._sidebar)
        for page in list(self.pages.values()):
            if hasattr(page, "on_hide"):
                with contextlib.suppress(Exception):
                    page.on_hide()
            page.hide()
            self.stack.removeWidget(page)
            page.deleteLater()
        self.pages.clear()
        self.current_key = ""
        self.subnav_bar.hide()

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
        bl.setContentsMargins(16, 16, 12, 12)
        bl.setSpacing(12)
        bl.addWidget(BrandMark(36))
        col = QVBoxLayout()
        col.setSpacing(2)
        title = QLabel(DESKTOP_APP_NAME)
        title.setObjectName("sidebarBrandTitle")
        col.addWidget(title)
        col.addWidget(label(DESKTOP_APP_SUBTITLE, "small"))
        bl.addLayout(col, 1)
        lay.addWidget(brand)

        nav_wrap = QWidget()
        nl = QVBoxLayout(nav_wrap)
        nl.setContentsMargins(12, 4, 12, 8)
        nl.setSpacing(4)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        for group_key, group_text, icon_name, _children in self._active_nav_groups():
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
        nav_scroll.setObjectName("navScroll")
        nav_scroll.setWidgetResizable(True)
        nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nav_scroll.setWidget(nav_wrap)
        nav_scroll.setMinimumHeight(180)
        lay.addWidget(nav_scroll, 1)

        # Slim footer: a quiet GitHub Star link + a tiny version label (theme
        # toggle lives in the top bar; mode switch and catalog status too).
        # v0.24.2: the Star entry only opens the public repository in the
        # system browser on an explicit click — never embedded, never automatic.
        footer = QWidget()
        footer.setObjectName("sidebarFooter")
        fl = QVBoxLayout(footer)
        fl.setContentsMargins(12, 0, 12, 10)
        fl.setSpacing(6)
        self.sidebar_star_btn = make_button("去 GitHub 点个 Star", "ghost", size="sm", icon_name="star")
        self.sidebar_star_btn.setObjectName("sidebarStar")
        self.sidebar_star_btn.setToolTip(
            f"在浏览器中打开 GitHub 仓库 {GITHUB_REPO_URL}；喜欢 Local AI Hub 的话欢迎点个 Star（不会自动跳转）"
        )
        self.sidebar_star_btn.clicked.connect(self._open_github_star)
        fl.addWidget(self.sidebar_star_btn)
        self.sidebar_version_label = label(f"v{APP_VERSION}", "small")
        self.sidebar_version_label.setObjectName("sidebarVersion")
        self.sidebar_version_label.setToolTip(f"{DESKTOP_APP_NAME} v{APP_VERSION} · PySide6 原生桌面客户端")
        fl.addWidget(self.sidebar_version_label, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(footer)
        self._nav_mode = self._mode
        return side

    def _open_github_star(self) -> None:
        """Open the public GitHub repository on an explicit click (non-blocking)."""

        if not open_github_repo():
            self.toast(f"没能打开浏览器，可手动访问 {GITHUB_REPO_URL}", "warn", 3200)

    def _build_topbar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("topbar")
        bar.setFixedHeight(64)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(24, 8, 24, 8)
        lay.setSpacing(8)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.top_title = label("总览", "h2")
        self.top_title.setObjectName("topTitle")
        self.top_sub = ElidedLabel("", "small")
        col.addWidget(self.top_title)
        col.addWidget(self.top_sub)
        lay.addLayout(col, 1)

        # Compact segmented mode switch (simple / complex) moved from the sidebar.
        self.mode_label = badge("简单模式", "lime")
        self.mode_badge = self.mode_label
        # The segmented switch right next to it already shows the active mode;
        # keep this badge for state/tooltips but hide the duplicate visual.
        self.mode_label.setVisible(False)
        lay.addWidget(self.mode_label)
        self.mode_btn_simple = pill_button("简单")
        self.mode_btn_complex = pill_button("专业")
        for btn, tip in (
            (self.mode_btn_simple, "简单模式：默认极简操作，已锁定高级开关，打开即用"),
            (self.mode_btn_complex, "专业模式：解锁全部高级开关，可独立配置"),
        ):
            btn.setFixedHeight(28)
            btn.setMinimumWidth(46)
            btn.setToolTip(tip)
        self.mode_btn_simple.clicked.connect(lambda: self._quick_mode("simple"))
        self.mode_btn_complex.clicked.connect(lambda: self._quick_mode("complex"))
        lay.addWidget(self.mode_btn_simple)
        lay.addWidget(self.mode_btn_complex)

        # Catalog status chip: “模型目录 v11”, full details in tooltip.
        self.catalog_chip = QFrame()
        self.catalog_chip.setObjectName("topChip")
        chip_lay = QHBoxLayout(self.catalog_chip)
        chip_lay.setContentsMargins(10, 3, 10, 3)
        chip_lay.setSpacing(6)
        self.catalog_name_label = label("模型目录", "small")
        chip_lay.addWidget(self.catalog_name_label)
        self.catalog_version_label = label("v—", "h3")
        self.catalog_version_label.setToolTip("当前生效的模型目录版本（点击左侧「在线更新」管理）")
        chip_lay.addWidget(self.catalog_version_label)
        self.catalog_source_badge = badge("内置目录", "gray")
        self.catalog_source_badge.setVisible(False)
        self.catalog_source_badge.setToolTip("当前目录来源（完整信息见「在线更新」页）")
        chip_lay.addWidget(self.catalog_source_badge)
        # Hidden helper label: text is surfaced in the chip tooltip.
        self.catalog_updated_label = label("更新于 —", "small")
        self.catalog_updated_label.hide()
        self.catalog_chip.setToolTip("模型目录加载中…")
        lay.addWidget(self.catalog_chip)

        self.top_hint_badge = badge("只读探测 · 本机数据", "gray")
        self.top_hint_badge.hide()
        self.top_scan_btn = make_button("扫描本机", "secondary", size="sm", icon_name="scan")
        self.top_scan_btn.clicked.connect(self._quick_scan)
        lay.addWidget(self.top_scan_btn)
        self.refresh_btn = make_button("刷新", "secondary", size="sm", icon_name="refresh")
        self.refresh_btn.clicked.connect(self._refresh_current)
        lay.addWidget(self.refresh_btn)

        # Prominent one-click dark / light theme toggle.
        self.theme_btn = make_button("浅色模式", "secondary", size="sm", icon_name="sun")
        self.theme_btn.setObjectName("themeToggle")
        self.theme_btn.clicked.connect(self.toggle_theme)
        lay.addWidget(self.theme_btn)
        self._sync_theme_button()
        return bar

    def _build_update_banner(self) -> QFrame:
        """Dismissible top banner shown when a newer app release is available."""

        bar = QFrame()
        bar.setObjectName("updateBanner")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(22, 6, 22, 6)
        lay.setSpacing(10)
        self.update_banner_label = label("发现新版本", "small")
        self.update_banner_label.setObjectName("updateBannerLabel")
        lay.addWidget(self.update_banner_label, 1)
        self.update_banner_btn = make_button("查看更新", "secondary", size="sm", icon_name="cloud")
        self.update_banner_btn.clicked.connect(self._open_update_banner)
        lay.addWidget(self.update_banner_btn)
        self.update_banner_now_btn = make_button("立即更新", "primary", size="sm", icon_name="cloud")
        self.update_banner_now_btn.clicked.connect(self._start_update_from_banner)
        self.update_banner_now_btn.hide()
        lay.addWidget(self.update_banner_now_btn)
        self.update_banner_close = make_button("忽略", "ghost", size="sm")
        self.update_banner_close.clicked.connect(self._dismiss_update_banner)
        lay.addWidget(self.update_banner_close)
        bar.hide()
        self.update_banner = bar
        return bar

    def _dismiss_update_banner(self) -> None:
        self._update_banner_ignored = True
        self.update_banner.hide()

    def _open_update_banner(self) -> None:
        self.navigate("sync")
        page = self.pages.get("sync")
        if page is not None and hasattr(page, "focus_app_update"):
            with contextlib.suppress(Exception):
                page.focus_app_update()

    def _start_update_from_banner(self) -> None:
        """One-click update: jump to the update card and start download/install."""

        self.navigate("sync")
        page = self.pages.get("sync")
        if page is not None and hasattr(page, "quick_update_from_banner"):
            with contextlib.suppress(Exception):
                page_any: Any = cast(Any, page)
                if isinstance(self._update_report, dict) and not getattr(page, "loaded", False):
                    page_any.update_status = self._update_report
                    if hasattr(page, "apply_update_status"):
                        page.apply_update_status(self._update_report)
                page.quick_update_from_banner()

    def set_update_banner(self, report: dict[str, Any] | None) -> None:
        """Show/hide the app-update banner from a check_app_update() report."""

        self._update_report = report if isinstance(report, dict) else None
        report = self._update_report or {}
        latest = report.get("latest") if isinstance(report.get("latest"), dict) else None
        skipped_version = self._skipped_update_version()
        skipped = bool(latest and str(latest.get("version")) == str(skipped_version))
        if report.get("update_available") and latest and not self._update_banner_ignored and not skipped:
            label = latest.get("source_label") or latest.get("source") or "在线更新"
            self.update_banner_label.setText(f"发现新版本 v{latest.get('version')}（{label}） · 当前 v{APP_VERSION}")
            downloadable = bool(latest.get("downloadable")) or bool(
                latest.get("download_url") and not latest.get("download_error")
            )
            self.update_banner_now_btn.setVisible(downloadable)
            self.update_banner.show()
        else:
            self.update_banner_now_btn.hide()
            self.update_banner.hide()

    def _skipped_update_version(self) -> str:
        raw = self._settings_raw().get("online") or {}
        app_update = raw.get("app_update") or {}
        return str(app_update.get("skipped_version") or "") if isinstance(app_update, dict) else ""

    def _should_auto_check_update(self) -> bool:
        if self.service is None:
            return False
        try:
            from local_ai_hub.online_update import resolve_online_config

            return bool(resolve_online_config(self.service.paths).app_update.auto_check)
        except Exception:  # noqa: BLE001 - malformed settings must not block startup
            return True

    def maybe_start_startup_update_check(self) -> None:
        """Non-blocking startup check for a newer app release (never blocks startup)."""

        if getattr(self, "_startup_update_check_started", False):
            return
        self._startup_update_check_started = True
        if not self._should_auto_check_update():
            return
        QTimer.singleShot(60, lambda: self.check_for_updates_async(notify=False))

    def check_for_updates_async(self, notify: bool = False) -> None:
        """Run check_app_update() in the thread pool; failures never block the UI."""

        if self.service is None or self._update_check_running:
            return
        self._update_check_running = True

        def _work() -> dict[str, Any]:
            try:
                return self.service.check_app_update()
            except Exception as exc:  # noqa: BLE001 - a failed check must never crash the app
                return {
                    "update_available": False,
                    "message": f"检查软件更新失败：{exc}",
                    "errors": [str(exc)],
                    "sources": [],
                }

        def _ok(report: dict[str, Any]) -> None:
            self._update_check_running = False
            self.set_update_banner(report)
            page = self.pages.get("sync")
            if page is not None and hasattr(page, "apply_update_status"):
                with contextlib.suppress(Exception):
                    sync_page = cast(Any, page)
                    sync_page.update_status = report
                    sync_page.apply_update_status(report)
            if not notify:
                return
            latest = report.get("latest") if isinstance(report.get("latest"), dict) else None
            if report.get("update_available") and latest:
                source_label = latest.get("source_label") or latest.get("source")
                self.toast(
                    f"发现新版本 v{latest.get('version')}（来源：{source_label}）· 可在「在线更新」页下载",
                    "info",
                    4600,
                )
            elif report.get("errors") and not latest:
                calm = str(report.get("outcome") or "") in ("offline", "not_configured")
                self.toast(str(report.get("message") or "检查软件更新失败"), "info" if calm else "warn", 4200)
            else:
                self.toast(str(report.get("message") or "已是最新版本"), "success", 3200)

        def _err(message: str) -> None:
            self._update_check_running = False
            self.update_banner.hide()
            if notify:
                self.toast(f"检查软件更新失败：{message}", "error", 4200)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _build_subnav(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("subnavBar")
        bar.setFixedHeight(42)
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
        group_key = self._active_child_to_group().get(active_key, active_key)
        group = next((g for g in self._active_nav_groups() if g[0] == group_key), None)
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

        group = next((g for g in self._active_nav_groups() if g[0] == group_key), None)
        if group is None:
            # Group may have been replaced by a mode switch; refresh and retry.
            group = next((g for g in self._active_nav_groups() if g[0] == group_key), None)
            if group is None:
                return
        btn = self.nav_buttons.get(group_key)
        if btn is not None:
            btn.clearFocus()
        children = [child[0] for child in group[3]]
        if self.current_key in children:
            # Re-clicking the active group just re-syncs the checked highlight.
            self.navigate(self.current_key)
            return
        self.navigate(self._active_group_default().get(group_key, children[0]))

    # ------------------------------------------------------------------ navigation
    def _load_page(self, key: str) -> QWidget:
        if self._mode == "simple" and key in SIMPLE_PAGE_CLASSES:
            module_name, class_name = SIMPLE_PAGE_CLASSES[key]
            module = importlib.import_module(module_name)
            page_cls = getattr(module, class_name)
            if self.lifecycle is None:
                raise RuntimeError("生命周期子系统尚未初始化")
            return page_cls(self.lifecycle, self)
        module_name, class_name = PAGE_MODULES[key]
        module = importlib.import_module(module_name)
        page_cls = getattr(module, class_name)
        if key in LEGACY_PAGE_KEYS:
            if self.lifecycle is None:
                raise RuntimeError("生命周期子系统尚未初始化")
            return page_cls(self.lifecycle, self)
        return page_cls(self.service, self)

    def navigate(self, key: str, params: dict[str, Any] | None = None) -> None:
        defaults = self._active_group_default()
        if key in defaults and key not in PAGE_MODULES:
            key = defaults[key]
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
        active_group = self._active_child_to_group().get(key, key)
        # Exclusive QButtonGroup refuses to leave every button unchecked; allow
        # "no highlight" for pages reachable outside the current sidebar (e.g.
        # simple-mode home → AI 新鲜事).
        self._nav_group.setExclusive(False)
        for k, btn in self.nav_buttons.items():
            active = k == active_group
            btn.setChecked(active)
            btn.setIcon(make_icon(self.nav_icons[k], COLORS["accent"] if active else COLORS["muted_fg"]))
        self._nav_group.setExclusive(True)
        self._render_subnav(key)
        meta_table = SIMPLE_PAGE_META if self._mode == "simple" else PAGE_META
        title, subtitle = meta_table.get(key, PAGE_META.get(key, (key, "")))
        self.top_title.setText(title)
        self.top_sub.setText(subtitle)
        if hasattr(page, "on_show"):
            page.on_show(params or {})
        motion.fade_in_slide(page, dy=8, ms=180, simple=self._mode == "simple")

    def _animations_setting(self) -> bool:
        if self.lifecycle is None:
            return True
        try:
            ui = self.lifecycle.settings.get().get("ui") or {}
            return bool(ui.get("animations", True)) if isinstance(ui, dict) else True
        except Exception:  # noqa: BLE001
            return True

    def _apply_motion_preferences(self) -> None:
        motion.configure(self._animations_setting(), simple=self._mode == "simple")

    def animations_enabled_setting(self) -> bool:
        return self._animations_setting()

    def set_animations_setting(self, enabled: bool, persist: bool = True) -> bool:
        """Persist + apply the ``ui.animations`` switch immediately."""

        value = bool(enabled)
        if persist and self.lifecycle is not None:
            try:
                self.lifecycle.settings.update({"ui": {"animations": value}})
            except Exception as exc:  # noqa: BLE001
                self.toast(f"保存动画设置失败：{exc}", "warn", 3200)
                return False
        self._apply_motion_preferences()
        return True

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
        self._check_last_clean_exit()
        QTimer.singleShot(delay_ms, self._run_startup_refresh)
        self.maybe_start_startup_update_check()

    def _clean_exit_marker(self) -> Path:
        if self.lifecycle is None:
            raise RuntimeError("lifecycle container is not available")
        return Path(self.lifecycle.paths.data_dir) / "last-clean-exit.json"

    def _check_last_clean_exit(self) -> None:
        """检测上次是否异常退出；同一崩溃只提示一次。"""

        if self.lifecycle is None:
            return
        try:
            marker = self._clean_exit_marker()
            logs_dir = Path(self.lifecycle.paths.logs_dir)
            crash_files = [
                logs_dir / "desktop-crash.log",
                logs_dir / "startup-error.txt",
            ]
            crash_files = [p for p in crash_files if p.is_file()]
            if not crash_files:
                return
            abnormal = False
            if not marker.exists():
                abnormal = True
            else:
                marker_mtime = marker.stat().st_mtime
                abnormal = any(p.stat().st_mtime > marker_mtime for p in crash_files)
            if not abnormal:
                return
            ui = self._settings_raw().get("ui") or {}
            if isinstance(ui, dict) and ui.get("crash_notice_shown"):
                return
            self._patch_settings_raw({"ui": {"crash_notice_shown": True}})
            self.toast("上次好像没有正常退出，可前往「系统体检」查看诊断", "warn", 5200)
        except Exception:  # noqa: BLE001 - 检测失败不打扰启动
            pass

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
            self._quiet_refresh_current_after_startup()

        run_task(_work, on_ok=_ok, on_err=lambda _msg: None)

    def _quiet_refresh_current_after_startup(self) -> None:
        """Refresh the current page after background sync without disturbing the user.

        Startup scan/sync finishes asynchronously a few seconds after launch. Calling
        ``_refresh_current(force=True)`` here used to clear a page the user had just
        opened (restarting its first load) and popped a transient model-sync toast,
        which looked like a window flashing open right after clicking a page.
        Only pages with a silent reload path are refreshed, and never while their
        first load is still in flight.
        """

        page = self.pages.get(self.current_key)
        if page is None:
            return
        if getattr(page, "_loaded", None) is False or getattr(page, "loaded", None) is False:
            return
        if self.current_key not in {"workbench", "drama", "works"}:
            return
        reload_fn = getattr(page, "reload", None)
        if callable(reload_fn):
            with contextlib.suppress(TypeError):
                reload_fn(quiet=True)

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
            source_type = str(status.get("catalog_source_type") or "").strip().lower()
            if source == "remote":
                source_text = {"github": "GitHub 快照", "supabase": "Supabase 快照"}.get(source_type, "远程快照")
                self.catalog_source_badge.set_state(source_text, "cyan")
            else:
                source_text = "内置目录"
                self.catalog_source_badge.set_state(source_text, "gray")
            self.catalog_chip.setToolTip(
                f"当前模型目录：v{version} · {source_text}\n{self.catalog_updated_label.text()}\n"
                "想换新版？到左侧「在线更新」里查看与同步"
            )
            self._apply_mode_ui(str(data.get("mode") or "simple"))
            if self.current_key == "":
                # A startup mode switch rebuilt the empty shell; land on the mode's default page.
                self.navigate(self._default_page_key())
            self._active_deploys = int(data.get("active") or 0)
            self._update_deploy_nav()
            self._sync_tray_status()

        run_task(_work, on_ok=_ok)

    def _apply_mode_ui(self, mode: str) -> None:
        self._mode = mode if mode in {"simple", "complex"} else "simple"
        simple = self._mode == "simple"
        self._apply_motion_preferences()
        text = "简单模式" if simple else "专业模式"
        for widget in (getattr(self, "catalog_chip", None), getattr(self, "top_scan_btn", None)):
            if widget is not None:
                widget.setVisible(not simple)
        nav_mode = getattr(self, "_nav_mode", "")
        if nav_mode and nav_mode != self._mode:
            self._rebuild_nav_for_mode()
        note = "已锁定高级开关，打开即用" if simple else "全部高级开关已解锁，可独立配置"
        self.mode_label.setText(text)
        self.mode_btn_simple.setChecked(simple)
        self.mode_btn_complex.setChecked(not simple)
        self.mode_badge.setText(text)
        self.mode_badge.set_state(text, "lime" if simple else "cyan")
        self.mode_label.setToolTip(note)
        self.mode_btn_simple.setToolTip(f"简单模式：{note}")
        self.mode_btn_complex.setToolTip(f"专业模式：{note}")

    # ------------------------------------------------------------------ theme
    def _saved_theme(self) -> str:
        if self.lifecycle is None:
            return DEFAULT_THEME
        with contextlib.suppress(Exception):
            ui = self.lifecycle.settings.get().get("ui") or {}
            if isinstance(ui, dict):
                return normalize_theme(ui.get("theme"))
        return DEFAULT_THEME

    def _apply_saved_theme(self) -> str:
        theme = self._saved_theme()
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_theme(app, theme)
        self._theme = theme
        return theme

    def current_theme(self) -> str:
        """Return the active desktop theme name (``dark`` or ``light``)."""

        return self._theme

    def _sync_theme_button(self) -> None:
        btn = getattr(self, "theme_btn", None)
        if btn is None:
            return
        dark = self._theme == "dark"
        btn.setText("浅色模式" if dark else "深色模式")
        icon_name = "sun" if dark else "moon"
        btn.setProperty("iconName", icon_name)
        btn.setIcon(make_icon(icon_name, COLORS["muted_fg"]))
        btn.setToolTip(f"当前主题：{'深色' if dark else '浅色'} · 点击一键切换到{'浅色' if dark else '深色'}模式")

    def toggle_theme(self) -> str:
        """One-click switch between dark and light themes."""

        return self.set_theme("light" if self._theme == "dark" else "dark")

    def set_theme(self, theme: str, persist: bool = True) -> str:
        """Switch the whole application theme immediately and optionally persist it."""

        target = normalize_theme(theme)
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_theme(app, target)
        self._theme = target
        self._sync_theme_button()
        self._refresh_theme_dependents()
        if persist:
            self._persist_theme(target)
        return target

    def _persist_theme(self, theme: str) -> None:
        if self.lifecycle is None:
            return
        try:
            self.lifecycle.settings.set_theme(theme)
        except Exception as exc:  # noqa: BLE001 - theme still applies even if saving fails
            self.toast(f"保存主题设置失败：{exc}", "warn", 3200)

    def _refresh_theme_dependents(self) -> None:
        """Rebuild inline-styled page content and redraw icons / custom widgets."""

        for page in list(self.pages.values()):
            hook = getattr(page, "on_theme_changed", None)
            if callable(hook):
                with contextlib.suppress(Exception):
                    hook()
        seen: set[int] = set()
        for top in [self, *QApplication.topLevelWidgets()]:
            if id(top) in seen:
                continue
            seen.add(id(top))
            with contextlib.suppress(Exception):
                refresh_button_icons(top)
            for widget in [top, *top.findChildren(QWidget)]:
                hook = getattr(widget, "refresh_theme", None)
                if callable(hook):
                    with contextlib.suppress(Exception):
                        hook()
            with contextlib.suppress(Exception):
                refresh_widget_tree(top)
        self._sync_theme_button()
        self.update()

    def _update_deploy_nav(self) -> None:
        group_key = self._active_child_to_group().get("deploy", "deploy")
        btn = self.nav_buttons.get(group_key)
        if btn is None:
            return
        base = self.nav_labels.get(group_key, "部署与资产")
        btn.setText(f"  {base}（{self._active_deploys}）" if self._active_deploys else f"  {base}")

    def _quick_mode(self, mode: str) -> None:
        if self.lifecycle is None or self._mode_busy or mode == self._mode:
            self._apply_mode_ui(self._mode)
            return
        # 简单 → 专业：首次切换前弹轻量确认；取消则不切换。
        if mode == "complex" and self._mode == "simple" and not self._complex_notice_shown():
            confirmed = self._confirm_complex_mode()
            if not confirmed:
                self._apply_mode_ui(self._mode)
                return
            self._mark_complex_notice_shown()
        self._mode_busy = True
        self.mode_btn_simple.setEnabled(False)
        self.mode_btn_complex.setEnabled(False)

        def _ok(_res: Any) -> None:
            self._mode_busy = False
            self.mode_btn_simple.setEnabled(True)
            self.mode_btn_complex.setEnabled(True)
            self.toast(f"已切换到{'简单模式' if mode == 'simple' else '专业模式'}", "success", 2000)
            self._apply_mode_ui(mode)
            if self.current_key == "":
                self.navigate(self._default_page_key())
            self._sync_tray_status(mode)
            self.settings_changed()

        def _err(message: str) -> None:
            self._mode_busy = False
            self.mode_btn_simple.setEnabled(True)
            self.mode_btn_complex.setEnabled(True)
            self._apply_mode_ui(self._mode)
            self._sync_tray_status()
            self.toast(f"切换模式失败：{message}", "error", 3200)

        lifecycle = self.lifecycle
        run_task(lambda: lifecycle.settings.set_mode(mode), on_ok=_ok, on_err=_err)

    def _confirm_complex_mode(self) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("切换到专业模式？")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText("专业模式面向进阶用户，页面更多；随时可以切回简单模式，不会删除你的模型和作品。")
        continue_btn = QPushButton("继续")
        continue_btn.setProperty("variant", "primary")
        cancel_btn = QPushButton("取消")
        cancel_btn.setProperty("variant", "secondary")
        box.addButton(cancel_btn, QMessageBox.ButtonRole.RejectRole)
        box.addButton(continue_btn, QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(cancel_btn)
        box.exec()
        return box.clickedButton() is continue_btn

    def _settings_raw(self) -> dict[str, Any]:
        if self.lifecycle is None:
            return {}
        try:
            settings_file = self.lifecycle.paths.settings_file
            if not Path(settings_file).exists():
                return {}
            return json.loads(Path(settings_file).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}

    def _patch_settings_raw(self, patch: dict[str, Any]) -> None:
        """写入界面标记类设置；优先走服务层校验，失败时回退原始深合并。"""

        if self.lifecycle is None:
            return
        try:
            updater = getattr(self.lifecycle.settings, "update", None)
            if callable(updater):
                updater(patch)
                return
        except Exception:  # noqa: BLE001 - 回退原始写入
            pass
        try:
            settings_file = self.lifecycle.paths.settings_file
            current: dict[str, Any] = {}
            if Path(settings_file).exists():
                current = json.loads(Path(settings_file).read_text(encoding="utf-8"))
            for section, values in patch.items():
                if isinstance(values, dict):
                    current.setdefault(section, {}).update(values)
                else:
                    current[section] = values
            Path(settings_file).parent.mkdir(parents=True, exist_ok=True)
            tmp = Path(settings_file).with_suffix(".json.tmp")
            tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(settings_file)
            # 同步内存缓存，避免后续 settings._save() 把新字段覆盖掉。
            try:
                cached = getattr(self.lifecycle.settings, "_data", None)
                if isinstance(cached, dict):
                    for section, values in patch.items():
                        if isinstance(values, dict):
                            cached.setdefault(section, {}).update(values)
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001 - 标记写入失败不阻断主流程
            logger.warning("写入设置标记失败：%s", exc)

    def _complex_notice_shown(self) -> bool:
        ui = self._settings_raw().get("ui") or {}
        return bool(isinstance(ui, dict) and ui.get("complex_notice_shown"))

    def _mark_complex_notice_shown(self) -> None:
        self._patch_settings_raw({"ui": {"complex_notice_shown": True}})

    def settings_changed(self) -> None:
        """Called by pages after a settings mutation: refresh chrome + notify pages."""

        self._apply_motion_preferences()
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
        # Long messages wrap onto a second line instead of stretching edge to edge.
        self._toast.setMaximumWidth(max(280, min(640, self.width() - 160)))
        self._toast.adjustSize()
        self._position_toast()
        toast_target = QPoint(self._toast.pos())
        self._toast.raise_()
        self._toast.show()
        motion.animate_toast_in(self._toast, toast_target)
        self._toast_timer.start(max(900, int(ms if ms is not None else 2800)))

    def _position_toast(self) -> None:
        if self._toast.isHidden():
            return
        x = max(12, (self.width() - self._toast.width()) // 2)
        y = max(12, self.height() - self._toast.height() - 28)
        self._toast.move(x, y)

    def _toast_tick_out(self) -> None:
        if self._toast.isHidden():
            return
        motion.animate_toast_out(self._toast, self._toast.pos(), self._hide_toast)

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
        origin = self.current_key

        def _ok(dep: Any) -> None:
            dep_id = dep.get("id") if isinstance(dep, dict) else ""
            self.toast(f"部署任务已创建{('：' + str(dep_id)) if dep_id else ''}", "success", 2600)
            self.refresh_chrome()
            # 只有用户仍停留在发起部署的页面时才跳到部署进度，避免把已切到别处的用户强行拉回。
            if self.current_key == origin:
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
        # Onboarding is no longer in the sidebar, but smoke tests must still
        # exercise its internal route (reached from the Settings page entry).
        if "onboarding" not in keys:
            keys.append("onboarding")
        state = {"index": 0}

        def _step() -> None:
            idx = state["index"]
            if idx >= len(keys):
                self._smoke_timer.stop()
                # Smoke runs must actually exit even if a tray was injected.
                self._force_quit = True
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

    # ------------------------------------------------------------------ system tray
    def attach_tray(self, controller: Any) -> None:
        self._tray_controller = controller
        self._sync_tray_status()

    def close_to_tray_setting(self) -> bool:
        if self.lifecycle is None:
            return True
        with contextlib.suppress(Exception):
            return close_to_tray_enabled(self.lifecycle.settings.get())
        return True

    def set_close_to_tray_setting(self, enabled: bool) -> bool:
        if self.lifecycle is None:
            return False
        try:
            self.lifecycle.settings.set_close_to_tray(bool(enabled))
        except Exception as exc:  # noqa: BLE001
            logger.warning("保存托盘关闭行为设置失败: %s", exc)
            self.toast(f"保存托盘设置失败：{exc}", "warn", 3200)
            return False
        self._sync_close_to_tray_action(bool(enabled))
        return True

    def _sync_close_to_tray_action(self, enabled: bool) -> None:
        controller = self._tray_controller
        action = getattr(controller, "close_to_tray_action", None) if controller is not None else None
        if action is None:
            return
        with contextlib.suppress(Exception):
            action.blockSignals(True)
            action.setChecked(bool(enabled))
            action.blockSignals(False)

    def tray_hide_notice_shown(self) -> bool:
        if self._tray_notice_marked:
            return True
        if self.lifecycle is None:
            return False
        with contextlib.suppress(Exception):
            return tray_hide_notice_shown(self.lifecycle.settings.get())
        return False

    def mark_tray_hide_notice_shown(self) -> bool:
        if self._tray_notice_marked:
            return True
        self._tray_notice_marked = True
        if self.lifecycle is None:
            return True
        try:
            self.lifecycle.settings.set_tray_hide_notice_shown(True)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("保存托盘首次提示标记失败: %s", exc)
            return False

    def background_task_count(self) -> int:
        """Active deployment + AI drama jobs still running in the background."""

        count = max(0, int(self._active_deploys or 0))
        if self.lifecycle is not None:
            with contextlib.suppress(Exception):
                tasks = self.lifecycle.drama.list_tasks(limit=50)
                if isinstance(tasks, list):
                    count += sum(
                        1
                        for task in tasks
                        if isinstance(task, dict)
                        and str(task.get("status") or "").strip().lower() in {"queued", "running"}
                    )
        return count

    def tray_status_snapshot(self) -> tuple[str, int]:
        return (self._mode, self.background_task_count())

    def _sync_tray_status(self, mode: str | None = None) -> None:
        controller = self._tray_controller
        if controller is None:
            return
        if mode in {"simple", "complex"}:
            self._mode = mode
        with contextlib.suppress(Exception):
            controller.update_status(self._mode, self.background_task_count())

    def set_mode_from_tray(self, mode: str) -> None:
        target = "complex" if mode == "complex" else "simple"
        if self.lifecycle is None:
            self._apply_mode_ui(target)
            if self.current_key == "":
                self.navigate(self._default_page_key())
            self._sync_tray_status(target)
            return
        self._quick_mode(target)

    def open_page_from_tray(self, page_key: str) -> None:
        if page_key not in PAGE_MODULES:
            return
        self.show_main_window()
        self.navigate(page_key)

    def _repaint_after_restore(self) -> None:
        """Force a full Qt paint pass after a tray/Windows show transition."""

        if not self.isVisible():
            return
        central = self.centralWidget()
        self.update()
        if central is not None:
            central.update()
            central.repaint()
        self.repaint()

    def show_main_window(self) -> None:
        was_hidden = self._tray_hidden
        self._tray_hidden = False
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()
        if sys.platform == "win32":
            with contextlib.suppress(Exception):
                if QApplication.platformName() != "offscreen":
                    import ctypes

                    ctypes.windll.user32.SetForegroundWindow(int(self.winId()))
        if was_hidden:
            page = self.pages.get(self.current_key)
            on_show = getattr(page, "on_show", None)
            if callable(on_show):
                with contextlib.suppress(Exception):
                    on_show({})
            self._sync_tray_status()
        controller = self._tray_controller
        if controller is not None:
            with contextlib.suppress(Exception):
                controller.refresh()
        # A window hidden via hide() and restored later needs an explicit
        # paint pass; otherwise Windows can briefly leave the client area
        # blank when it was revealed outside Qt's show path.
        self._repaint_after_restore()
        QTimer.singleShot(0, self._repaint_after_restore)

    def hide_to_tray(self) -> bool:
        controller = self._tray_controller
        if controller is None:
            return False
        try:
            if not controller.is_active():
                return False
        except Exception:  # noqa: BLE001
            return False
        self._tray_hidden = True
        # Hide only UI timers; background services / deploy / drama / managed
        # processes keep running untouched.
        self._toast_timer.stop()
        self._toast.hide()
        page = self.pages.get(self.current_key)
        on_hide = getattr(page, "on_hide", None)
        if callable(on_hide):
            with contextlib.suppress(Exception):
                on_hide()
        self.hide()
        with contextlib.suppress(Exception):
            controller.notify_first_hide()
        return True

    def should_minimize_to_tray(self) -> bool:
        if self._force_quit or self._tray_controller is None:
            return False
        controller = self._tray_controller
        usable = getattr(controller, "is_usable", None)
        if callable(usable):
            try:
                if not usable():
                    return False
            except Exception:  # noqa: BLE001 - unavailable tray means normal close
                return False
        return self.close_to_tray_setting()

    def _schedule_app_quit(self) -> None:
        """Ask the Qt event loop to exit on its next iteration (safe in tests)."""

        app = QApplication.instance()
        if app is not None:
            with contextlib.suppress(Exception):
                QTimer.singleShot(0, app.quit)

    def quit_from_tray(self) -> None:
        """Full quit requested by the tray menu (never re-intercepted by closeEvent)."""

        self._force_quit = True
        self._tray_hidden = False
        controller = self._tray_controller
        if controller is not None:
            with contextlib.suppress(Exception):
                controller.shutdown()
        self.close()
        self._schedule_app_quit()

    # ------------------------------------------------------------------ shutdown
    def _cleanup_for_shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self._toast_timer.stop()
        self._smoke_timer.stop()
        try:
            import json as _json
            from datetime import UTC
            from datetime import datetime as _dt

            marker = self._clean_exit_marker()
            marker.write_text(
                _json.dumps({"written_at": _dt.now(UTC).isoformat(timespec="seconds")}, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:  # noqa: BLE001 - 标记写入失败不阻断退出
            pass
        controller = self._tray_controller
        if controller is not None:
            with contextlib.suppress(Exception):
                controller.shutdown()
        try:
            current = self.pages.get(self.current_key)
            on_hide = getattr(current, "on_hide", None)
            if callable(on_hide):
                on_hide()
        except Exception:  # noqa: BLE001
            pass
        if self.service is not None and hasattr(self.service, "stop_polling"):
            with contextlib.suppress(Exception):
                self.service.stop_polling()
        if self.mcp_http is not None:
            with contextlib.suppress(Exception):
                self.mcp_http.stop()
        if self.lifecycle is not None:
            with contextlib.suppress(Exception):
                self.lifecycle.close()
        try:
            from PySide6.QtCore import QThreadPool

            pool = QThreadPool.globalInstance()
            pool.clear()
            # 短超时等待正在执行的后台任务收尾；超时后由进程结束回收残留线程。
            pool.waitForDone(5000)
        except Exception:  # noqa: BLE001
            pass

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.should_minimize_to_tray():
            event.ignore()
            self.hide_to_tray()
            return
        had_tray = self._tray_controller is not None
        self._cleanup_for_shutdown()
        super().closeEvent(event)
        if had_tray:
            self._schedule_app_quit()
