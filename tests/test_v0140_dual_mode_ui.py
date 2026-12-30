"""v0.14.0 regression tests: focus ring removal, dual-mode UI, nav order, icon, naming."""

from __future__ import annotations

import os
import re
import struct
import time
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QPushButton  # noqa: E402

from local_ai_hub.config import APP_NAME, APP_VERSION  # noqa: E402
from local_ai_hub.desktop import DESKTOP_APP_NAME  # noqa: E402
from local_ai_hub.desktop.main_window import (  # noqa: E402
    NAV_GROUPS,
    SIMPLE_NAV_GROUPS,
    MainWindow,
)
from local_ai_hub.desktop.pages.simple import (  # noqa: E402
    SimpleDownloadsPage,
    SimpleHomePage,
    SimpleSettingsPage,
    friendly_error,
)
from local_ai_hub.desktop.theme import DARK, build_qss  # noqa: E402
from local_ai_hub.desktop.widgets import make_button, pill_button  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def qapp():
    from local_ai_hub.desktop.theme import apply_theme

    app = QApplication.instance() or QApplication(["local-ai-hub-v0140-tests"])
    apply_theme(app)
    return app


def wait_until(qapp, predicate, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


def make_window(qapp, service, mode: str | None = None) -> MainWindow:
    if mode is not None:
        from local_ai_hub.lifecycle.services.settings_service import SettingsService

        SettingsService(service.paths.data_dir / "lifecycle" / "settings.json").set_mode(mode)
    window = MainWindow(service)
    # 既有用例不验证首次专业模式确认弹窗，预先标记已提示，避免阻塞。
    window._mark_complex_notice_shown()
    window.show()
    qapp.processEvents()
    return window


# ------------------------------------------------------------------ naming stays Local AI Hub
def test_display_name_stays_local_ai_hub_everywhere() -> None:
    import tomllib

    assert APP_NAME == "Local AI Hub"
    assert DESKTOP_APP_NAME == "Local AI Hub"
    # 版本号随发布升级，这里断言与 pyproject.toml 一致而不是写死某个版本。
    pyproject_version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert pyproject_version == APP_VERSION
    installer = (ROOT / "installer" / "LocalAIHub.iss").read_text(encoding="utf-8")
    assert "AppName=Local AI Hub" in installer
    assert "OutputBaseFilename=LocalAIHub-Setup-{#AppVersion}" in installer
    assert r"{autodesktop}\Local AI Hub" in installer
    assert r"{autoprograms}\Local AI Hub\Local AI Hub" in installer
    assert "本地部署工作台" not in installer
    build_script = (ROOT / "scripts" / "build_installer.ps1").read_text(encoding="utf-8")
    assert "LocalAIHub-Setup-$Version.exe" in build_script
    # No stale renamed shortcuts or display strings anywhere in source.
    for rel in ("src", "installer", "scripts"):
        for path in (ROOT / rel).rglob("*"):
            if path.is_file() and path.suffix in {".py", ".iss", ".ps1", ".html", ".js", ".json"}:
                if "test" in path.parts:
                    continue
                assert "本地部署工作台" not in path.read_text(encoding="utf-8", errors="ignore"), str(path)


def test_window_title_sidebar_and_about_use_original_name(qapp, service) -> None:
    window = make_window(qapp, service, "simple")
    try:
        assert window.windowTitle().startswith("Local AI Hub")
        labels = [w.text() for w in window.findChildren(QLabel)]
        assert any("Local AI Hub" in t or "LOCAL AI HUB" in t for t in labels)
        window.navigate("settings")
        page = window.pages["settings"]
        assert isinstance(page, SimpleSettingsPage)
        settings_texts = [w.text() for w in page.findChildren(QLabel)]
        assert any("关于 Local AI Hub" in t for t in settings_texts)
    finally:
        window.close()
        qapp.processEvents()


# ------------------------------------------------------------------ focus ring
def test_focus_qss_removes_buttons_but_keeps_input_rings() -> None:
    qss = build_qss(DARK)
    assert re.search(r"QPushButton:focus[^{]*\{[^}]*outline:\s*0", qss)
    assert re.search(r"QToolButton:focus[^{]*\{[^}]*outline:\s*0", qss)
    assert re.search(r"QCheckBox:focus[^{]*\{[^}]*outline:\s*0", qss)
    assert re.search(r"QRadioButton:focus[^{]*\{[^}]*outline:\s*0", qss)
    assert re.search(r"QLineEdit:focus[^{]*\{[^}]*outline:\s*1px solid", qss)
    assert re.search(r"QComboBox:focus[^{]*\{[^}]*outline:\s*1px solid", qss)


def test_clicking_buttons_and_mode_switch_clears_focus(qapp, service) -> None:
    btn = make_button("测试按钮", "primary")
    btn.show()
    btn.setFocus()
    qapp.processEvents()
    QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert not btn.hasFocus()

    pill = pill_button("测试胶囊")
    pill.show()
    pill.setFocus()
    qapp.processEvents()
    QTest.mouseClick(pill, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert not pill.hasFocus()

    window = make_window(qapp, service, "simple")
    try:
        # Theme toggle, mode pills and sidebar buttons are all clickable without leaving focus.
        for target in (window.theme_btn, window.mode_btn_complex):
            target.setFocus()
            qapp.processEvents()
            QTest.mouseClick(target, Qt.MouseButton.LeftButton)
            qapp.processEvents()
            assert not target.hasFocus()
        assert window.mode_btn_complex.focusPolicy() != Qt.FocusPolicy.NoFocus
    finally:
        window.close()
        qapp.processEvents()


# ------------------------------------------------------------------ navigation order
def test_nav_group_and_child_order_matches_v0140() -> None:
    assert [g[0] for g in NAV_GROUPS] == [
        "dashboard",
        "workspace",
        "drama",
        "works",
        "community",
        "model_hub",
        "deploy_assets",
        "planning",
        "control",
        "feedback",
        "cloud",
        "preferences",
    ]
    assert [c[0] for c in NAV_GROUPS[0][3]] == ["dashboard"]
    assert [c[0] for c in NAV_GROUPS[1][3]] == ["workbench", "coding_tools", "ai_3d", "open_webui"]
    assert [c[0] for c in NAV_GROUPS[3][3]] == ["works"]
    assert [c[0] for c in NAV_GROUPS[4][3]] == ["community"]
    assert [c[0] for c in NAV_GROUPS[5][3]] == ["catalog", "model_plaza", "sync"]
    assert [c[0] for c in NAV_GROUPS[6][3]] == ["models", "deploy", "scan"]
    assert [c[0] for c in NAV_GROUPS[8][3]] == [
        "access_overview",
        "assistant",
        "external_mcp",
        "mcp",
        "skills",
    ]
    # v0.24.1: 问题与建议 is its own top-level group, no longer a settings child.
    assert [c[0] for c in NAV_GROUPS[9][3]] == ["feedback"]
    # v0.29.0: 云服务 is a top-level optional entry right below 问题与建议.
    assert [c[0] for c in NAV_GROUPS[10][3]] == ["cloud"]
    assert [c[0] for c in NAV_GROUPS[11][3]] == ["settings", "runtime_settings", "diagnostics"]
    # v0.29.2: simple mode hides 工作台 from the sidebar; professional mode keeps it.
    assert [g[0] for g in SIMPLE_NAV_GROUPS] == [
        "dashboard",
        "agent",
        "works",
        "model_hub",
        "drama",
        "feedback",
        "cloud",
        "preferences",
    ]
    assert [c[0] for g in SIMPLE_NAV_GROUPS for c in g[3]] == [
        "dashboard",
        "agent",
        "works",
        "model_plaza",
        "drama",
        "feedback",
        "cloud",
        "settings",
    ]
    assert "workspace" not in [g[0] for g in SIMPLE_NAV_GROUPS]
    assert "workbench" not in [c[0] for g in SIMPLE_NAV_GROUPS for c in g[3]]
    # v0.30: 复杂工作台 / 3D / Open WebUI 桥接不进入简单模式侧栏。
    for hidden_key in ("ai_3d", "open_webui"):
        assert hidden_key not in [c[0] for g in SIMPLE_NAV_GROUPS for c in g[3]]
    assert NAV_GROUPS[1][0] == "workspace" and [c[0] for c in NAV_GROUPS[1][3]] == [
        "workbench",
        "coding_tools",
        "ai_3d",
        "open_webui",
    ]


def test_feedback_top_level_entry_opens_directly_in_both_modes(qapp, service) -> None:
    """两种模式左侧栏都直接包含「问题与建议」一级入口，点击一次直达反馈页（无二级 subnav）。"""

    for mode in ("complex", "simple"):
        window = make_window(qapp, service, mode)
        try:
            buttons = list(window.nav_buttons)
            assert "feedback" in buttons, mode
            assert buttons.index("feedback") == buttons.index("cloud") - 1, mode
            assert buttons.index("cloud") == buttons.index("preferences") - 1, mode
            assert window.nav_labels["feedback"] == "问题与建议"
            assert window.nav_buttons["feedback"].isCheckable()

            window.nav_buttons["feedback"].click()
            wait_until(qapp, lambda w=window: w.current_key == "feedback")
            assert window.pages["feedback"].__class__.__name__ == "FeedbackPage"
            assert window.nav_buttons["feedback"].isChecked()
            assert not window.nav_buttons["preferences"].isChecked()
            assert not window.subnav_bar.isVisibleTo(window)
            assert window.subnav_buttons == {}
            assert window.top_title.text() == "问题与建议"
        finally:
            window.close()
            qapp.processEvents()


def test_simple_mode_uses_eight_item_sidebar_without_workbench_and_lands_on_home(qapp, service) -> None:
    window = make_window(qapp, service, "simple")
    try:
        wait_until(
            qapp,
            lambda: (
                window.current_key == "dashboard"
                and not window.catalog_chip.isVisibleTo(window)
                and not window.top_scan_btn.isVisibleTo(window)
            ),
        )
        assert list(window.nav_buttons) == [
            "dashboard",
            "agent",
            "works",
            "model_hub",
            "drama",
            "feedback",
            "cloud",
            "preferences",
        ]
        assert "workspace" not in window.nav_buttons and "workbench" not in window.nav_buttons
        assert window.nav_buttons["dashboard"].isChecked()
        for hidden in (
            "tiers",
            "runtime_settings",
            "external_mcp",
            "skills",
            "diagnostics",
            "deploy_assets",
            "catalog",
        ):
            assert hidden not in window.nav_buttons
        assert not window.catalog_chip.isVisibleTo(window)
        assert not window.top_scan_btn.isVisibleTo(window)
        assert window.top_title.text() == "首页"
        assert window.subnav_bar.isHidden()

        # 工作台 is still an internal page reachable from home/task buttons,
        # with no sidebar entry and no misplaced highlight; 首页 returns home.
        window.navigate("workbench")
        assert window.current_key == "workbench"
        assert not any(btn.isChecked() for btn in window.nav_buttons.values())
        assert window.subnav_bar.isHidden()
        window.nav_buttons["dashboard"].click()
        wait_until(qapp, lambda: window.current_key == "dashboard")
        assert window.nav_buttons["dashboard"].isChecked()

        window.navigate("dashboard")
        page = window.pages["dashboard"]
        assert isinstance(page, SimpleHomePage)
        wait_until(qapp, lambda: page._loaded)
        labels = [w.text() for w in page.findChildren(QLabel)]
        joined = "\n".join(labels)
        assert "画一张图" in joined and "做 AI 漫剧" in joined
        # v0.30: 独立通用聊天入口已移除，首页不再出现聊天卡片。
        assert "和 AI 聊天" not in joined and "开始聊天" not in joined
        # Simple mode may surface the detected GPU/VRAM in plain language, but
        # must keep ports/logs and other operator jargon out of the home page.
        assert "端口" not in joined and "日志" not in joined
        assert "去工作台" not in joined and "工作台" not in joined
        card_buttons = [b.text() for b in page.findChildren(QPushButton)]
        assert "去下载模型" in card_buttons
    finally:
        window.close()
        qapp.processEvents()


def test_complex_mode_keeps_full_eight_group_navigation_and_lands_on_workbench(qapp, service) -> None:
    window = make_window(qapp, service, "complex")
    try:
        wait_until(qapp, lambda: window.current_key == "workbench")
        assert list(window.nav_buttons) == [g[0] for g in NAV_GROUPS]
        assert len(window.nav_buttons) == 12
        assert window.nav_buttons["workspace"].isChecked()
        window.navigate("dashboard")
        assert window.pages["dashboard"].__class__.__name__ == "DashboardPage"
        window.navigate("tiers")
        assert window.current_key == "tiers"
        window.navigate("runtime_settings")
        assert window.current_key == "runtime_settings"
    finally:
        window.close()
        qapp.processEvents()


def test_mode_switch_rebuilds_whole_shell_and_pages(qapp, service) -> None:
    window = make_window(qapp, service, "simple")
    try:
        wait_until(qapp, lambda: window.current_key == "dashboard")
        window.navigate("dashboard")
        assert isinstance(window.pages["dashboard"], SimpleHomePage)

        window._quick_mode("complex")
        wait_until(
            qapp,
            lambda: (
                window._mode == "complex"
                and not window._mode_busy
                and window.current_key == "workbench"
                and len(window.nav_buttons) == 12
            ),
        )
        assert "workspace" in window.nav_buttons and window.nav_buttons["workspace"].isChecked()
        window.navigate("dashboard")
        assert window.pages["dashboard"].__class__.__name__ == "DashboardPage"
        window.navigate("model_plaza")
        assert not isinstance(window.pages["model_plaza"], SimpleDownloadsPage)

        window._quick_mode("simple")
        wait_until(
            qapp,
            lambda: (
                window._mode == "simple"
                and not window._mode_busy
                and window.current_key == "dashboard"
                and len(window.nav_buttons) == 8
            ),
        )
        assert "workspace" not in window.nav_buttons and window.nav_buttons["dashboard"].isChecked()
        window.navigate("dashboard")
        assert isinstance(window.pages["dashboard"], SimpleHomePage)
        window.navigate("model_plaza")
        assert isinstance(window.pages["model_plaza"], SimpleDownloadsPage)
    finally:
        window.close()
        qapp.processEvents()


# ------------------------------------------------------------------ simple pages
def test_simple_downloads_page_groups_by_purpose_without_technical_filters(qapp, service) -> None:
    window = make_window(qapp, service, "simple")
    try:
        window.navigate("model_plaza")
        page = window.pages["model_plaza"]
        assert isinstance(page, SimpleDownloadsPage)
        wait_until(qapp, lambda: page._loaded)
        assert page.findChildren(QComboBox) == []
        texts = [w.text() for w in page.findChildren(QLabel)]
        joined = "\n".join(texts)
        assert "文本助手" in joined and "画图" in joined
        for forbidden in ("运行时", "口碑", "技术徽标", "ComfyUI", "Ollama"):
            assert forbidden not in joined
        buttons = [b.text() for b in page.findChildren(QPushButton)]
        assert "下载并使用" in buttons
    finally:
        window.close()
        qapp.processEvents()


def test_simple_home_card_navigates_to_image_task_when_model_ready(qapp, service) -> None:
    window = make_window(qapp, service, "simple")
    try:
        window.lifecycle.store.upsert_model(
            {
                "uid": "managed:demo-image",
                "model_id": "demo-image",
                "name": "Demo Image",
                "category": "image",
                "source": "managed",
                "runtime": "comfyui",
                "runtime_model": "demo-image:latest",
                "status": "running",
                "endpoint": "http://127.0.0.1:8188",
                "supported": True,
                "metadata": {"workbench_type": "image", "checkpoint_name": "demo.safetensors"},
            }
        )
        window.navigate("dashboard")
        page = window.pages["dashboard"]
        wait_until(qapp, lambda: isinstance(page, SimpleHomePage) and page._loaded and page._models_loaded)
        image_btn = next(b for b in page.findChildren(QPushButton) if b.text() == "开始画图")
        nav_calls: list[tuple[str, dict]] = []
        original = window.navigate
        window.navigate = lambda key, params=None: (  # type: ignore[method-assign]
            nav_calls.append((str(key), dict(params or {}))) or original(key, params)
        )
        image_btn.click()
        wait_until(qapp, lambda: nav_calls)
        assert nav_calls[0][0] == "workbench"
        assert nav_calls[0][1].get("task") == "image"
    finally:
        window.close()
        qapp.processEvents()


def test_simple_settings_only_exposes_basic_items(qapp, service) -> None:
    window = make_window(qapp, service, "simple")
    try:
        window.navigate("settings")
        page = window.pages["settings"]
        assert isinstance(page, SimpleSettingsPage)
        page.on_show({})
        joined = "\n".join(w.text() for w in page.findChildren(QLabel))
        for needed in ("使用模式", "新手引导", "在线更新", "数据目录", "关于 Local AI Hub", "需要帮助"):
            assert needed in joined
        for technical in ("外部模型服务", "OpenAI 兼容端点", "MCP", "运行时", "显存", "主题"):
            assert technical not in joined
        assert page.findChildren(QComboBox) == []
    finally:
        window.close()
        qapp.processEvents()


def test_friendly_error_is_plain_chinese_with_next_step() -> None:
    assert "网络" in friendly_error("network unreachable")
    assert "空间" in friendly_error("No space left on disk")
    memory = friendly_error("CUDA out of memory")
    assert "内存不够用" in memory
    assert "显存" not in memory
    fallback = friendly_error("boom")
    assert "再试一次" in fallback


def test_onboarding_finish_and_skip_navigate_to_workbench() -> None:
    from local_ai_hub.desktop.pages.onboarding import STALE_KEYS, OnboardingPage

    class Ctx:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def toast(self, *_a: Any, **_k: Any) -> None:
            pass

        def navigate(self, key: str, *_a: Any, **_k: Any) -> None:
            self.calls.append(key)

        def mark_stale(self, _key: str) -> None:
            pass

        def confirm(self, *_a: Any, **_k: Any) -> bool:
            return True

    class FakeOnboarding:
        def complete(self, *_a: Any, **_k: Any) -> None:
            pass

        def skip(self) -> None:
            pass

    class Stub:
        def __init__(self) -> None:
            self.ctx = Ctx()
            self.onboarding = FakeOnboarding()
            self._state: dict[str, Any] = {}
            self._deploy_result = None
            self._verify = None
            self._restore_scroll = None
            self._step = 0

        def _reload_plan(self) -> None:
            pass

        def _go_step(self, step: int) -> None:
            self._step = step

    stub = Stub()
    OnboardingPage._finish(stub)
    assert stub.ctx.calls == ["workbench"]
    assert STALE_KEYS
    stub2 = Stub()
    OnboardingPage._skip(stub2)
    assert stub2.ctx.calls == ["workbench"]


# ------------------------------------------------------------------ icon
def test_new_app_icon_has_full_size_set_and_png_preview() -> None:
    ico = ROOT / "src" / "local_ai_hub" / "assets" / "app.ico"
    png = ROOT / "src" / "local_ai_hub" / "assets" / "app.png"
    assert ico.is_file() and ico.stat().st_size > 10_000
    raw = ico.read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", raw, 0)
    assert reserved == 0 and kind == 1 and count >= 9
    sizes = set()
    for idx in range(count):
        width, height = raw[6 + idx * 16], raw[6 + idx * 16 + 1]
        sizes.add((256 if width == 0 else width, 256 if height == 0 else height))
    for expected in (16, 32, 48, 64, 128, 256):
        assert (expected, expected) in sizes, f"missing {expected}px icon frame"
    assert png.is_file() and png.stat().st_size > 5_000
    png_head = png.read_bytes()[:24]
    assert png_head[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack_from(">II", png_head, 16)
    assert w == h and w >= 256
    assert (ROOT / "docs" / "assets" / "app-icon.png").is_file()
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "app-icon.png" in readme


def test_window_applies_non_empty_icon(qapp, service) -> None:
    window = make_window(qapp, service, "simple")
    try:
        assert not window.windowIcon().isNull()
        assert window.windowIcon().availableSizes()
    finally:
        window.close()
        qapp.processEvents()
