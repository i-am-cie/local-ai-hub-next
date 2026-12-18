"""Main window: sidebar navigation, top bar, lazy native pages and toast overlay."""

from __future__ import annotations

import contextlib
import importlib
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
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..config import APP_VERSION
from . import DESKTOP_APP_NAME, DESKTOP_APP_SUBTITLE
from .theme import COLORS
from .widgets import BrandMark, Card, badge, label, make_button, make_icon, repolish
from .workers import run_task

NAV_ITEMS = [
    ("dashboard", "总览", "overview"),
    ("tiers", "四档位方案", "layers"),
    ("catalog", "模型目录", "catalog"),
    ("scan", "本机扫描", "scan"),
    ("sync", "在线更新", "sync"),
    ("settings", "设置", "settings"),
]

PAGE_MODULES = {
    "dashboard": ("local_ai_hub.desktop.pages.dashboard", "DashboardPage"),
    "tiers": ("local_ai_hub.desktop.pages.tiers", "TiersPage"),
    "catalog": ("local_ai_hub.desktop.pages.catalog", "CatalogPage"),
    "scan": ("local_ai_hub.desktop.pages.scan", "ScanPage"),
    "sync": ("local_ai_hub.desktop.pages.sync", "SyncPage"),
    "settings": ("local_ai_hub.desktop.pages.settings", "SettingsPage"),
}

PAGE_META = {
    "dashboard": ("总览", "本机硬件画像、四档位适配、模型资产与目录状态一览"),
    "tiers": ("四档位方案", "从轻松到榨干，逐品类给出模型清单、规划依据与可复制启动命令"),
    "catalog": ("模型目录", "搜索与筛选目录模型，查看硬件适配、本机状态与下载/启动说明"),
    "scan": ("本机扫描", "只读扫描本机模型资产，配置模型根目录并查看目录匹配结果"),
    "sync": ("在线更新", "通过 Supabase 拉取最新模型目录快照，或恢复内置目录"),
    "settings": ("设置", "数据目录、诊断方案导出、工具链探测与版本信息"),
}


class MainWindow(QMainWindow):
    def __init__(self, service: Any):
        super().__init__()
        self.service = service
        self.pages: dict[str, QWidget] = {}
        self.nav_buttons: dict[str, QPushButton] = {}
        self.nav_icons: dict[str, str] = {}
        self.current_key = ""
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._hide_toast)
        self._chrome_token = 0
        self._smoke_timer = QTimer(self)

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
        self.stack = QStackedWidget()
        ml.addWidget(self.stack, 1)
        outer.addWidget(main, 1)

        self._toast = QLabel(self)
        self._toast.setObjectName("toast")
        self._toast.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._toast.hide()

        self.navigate("dashboard")
        self.refresh_chrome()

    def _apply_window_icon(self) -> None:
        from ..config import package_root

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
        nl.setContentsMargins(12, 6, 12, 8)
        nl.setSpacing(3)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        for key, text, icon_name in NAV_ITEMS:
            btn = make_button(f"  {text}", "ghost", icon_name=icon_name)
            btn.setProperty("nav", "true")
            btn.setCheckable(True)
            btn.setFixedHeight(40)
            btn.clicked.connect(lambda _=False, k=key: self.navigate(k))
            self._nav_group.addButton(btn)
            self.nav_buttons[key] = btn
            self.nav_icons[key] = icon_name
            nl.addWidget(btn)
        lay.addWidget(nav_wrap)
        lay.addStretch(1)

        catalog_card = Card(object_name="modeCard", margins=(12, 10, 12, 10), spacing=4)
        catalog_card.box.addWidget(label("模型目录", "small"))
        self.catalog_version_label = label("—", "h2")
        catalog_card.box.addWidget(self.catalog_version_label)
        self.catalog_updated_label = label("更新于 —", "small")
        catalog_card.box.addWidget(self.catalog_updated_label)
        src_row = QHBoxLayout()
        self.catalog_source_badge = badge("内置目录", "gray")
        src_row.addWidget(self.catalog_source_badge)
        src_row.addStretch(1)
        open_sync = make_button("管理 →", "ghost", size="xs")
        open_sync.clicked.connect(lambda: self.navigate("sync"))
        src_row.addWidget(open_sync)
        catalog_card.box.addLayout(src_row)
        card_wrap = QWidget()
        cwl = QVBoxLayout(card_wrap)
        cwl.setContentsMargins(12, 0, 12, 8)
        cwl.addWidget(catalog_card)
        lay.addWidget(card_wrap)

        version = label(f"v{APP_VERSION} · PySide6 原生桌面 · 无 WebUI", "small")
        version.setAlignment(Qt.AlignmentFlag.AlignCenter)
        version.setContentsMargins(8, 0, 8, 12)
        version.setWordWrap(True)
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
        self.top_hint_badge = badge("只读探测 · 本机数据", "gray")
        lay.addWidget(self.top_hint_badge)
        self.top_scan_btn = make_button("扫描本机", "secondary", size="sm", icon_name="scan")
        self.top_scan_btn.clicked.connect(self._quick_scan)
        lay.addWidget(self.top_scan_btn)
        self.refresh_btn = make_button("刷新", "secondary", size="sm", icon_name="refresh")
        self.refresh_btn.clicked.connect(self._refresh_current)
        lay.addWidget(self.refresh_btn)
        return bar

    # ------------------------------------------------------------------ navigation
    def _load_page(self, key: str) -> QWidget:
        module_name, class_name = PAGE_MODULES[key]
        module = importlib.import_module(module_name)
        page_cls = getattr(module, class_name)
        return page_cls(self.service, self)

    def navigate(self, key: str, params: dict[str, Any] | None = None) -> None:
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
        for k, btn in self.nav_buttons.items():
            active = k == key
            btn.setChecked(active)
            btn.setIcon(make_icon(self.nav_icons[k], COLORS["accent"] if active else COLORS["muted_fg"]))
        title, subtitle = PAGE_META.get(key, (key, ""))
        self.top_title.setText(title)
        self.top_sub.setText(subtitle)
        if hasattr(page, "on_show"):
            page.on_show(params or {})

    def _refresh_current(self) -> None:
        page = self.pages.get(self.current_key)
        if page is None:
            return
        self.refresh_chrome()
        if hasattr(page, "refresh"):
            page.refresh(force=True)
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

    # ------------------------------------------------------------------ chrome refresh
    def refresh_chrome(self) -> None:
        self._chrome_token += 1
        token = self._chrome_token

        def _work() -> dict[str, Any]:
            return self.service.sync_status()

        def _ok(status: dict[str, Any]) -> None:
            if token != self._chrome_token:
                return
            version = status.get("local_catalog_version", "—")
            updated = status.get("local_catalog_updated_at") or "—"
            source = str(status.get("catalog_source") or "builtin")
            self.catalog_version_label.setText(f"v{version}")
            self.catalog_updated_label.setText(f"更新于 {updated}")
            if source == "remote":
                self.catalog_source_badge.set_state("远程快照", "cyan")
            else:
                self.catalog_source_badge.set_state("内置目录", "gray")

        run_task(_work, on_ok=_ok)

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
            try:
                self.navigate(keys[idx])
            except Exception:  # noqa: BLE001 - smoke test still exits non-zero via crash log
                raise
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
            from PySide6.QtCore import QThreadPool

            QThreadPool.globalInstance().clear()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)
