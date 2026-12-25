"""Regression tests for the v0.12.2 fixes driven by the end-user review.

Covers: episode label de-duplication, skill dataset summary, tier pressure basis
wording, offline app-update outcome + UI wording, responsive widgets, font
fallbacks, coding-tools simple mode, MCP stdio command and the onboarding
skeleton / purpose names. All Qt tests run on the offscreen platform.
"""

from __future__ import annotations

import os
import sys
import time
from typing import Any

import httpx
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QFrame,
    QLabel,
    QProgressBar,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from local_ai_hub.app_update import (  # noqa: E402
    APP_UPDATE_OUTCOMES,
    check_app_update,
    is_offline_update_message,
)
from local_ai_hub.config import AppPaths  # noqa: E402
from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402
from local_ai_hub.desktop.pages.drama import episode_label  # noqa: E402
from local_ai_hub.desktop.pages.skills import dataset_summary  # noqa: E402
from local_ai_hub.desktop.pages.sync import _UPDATE_OUTCOME_BADGES, _update_outcome  # noqa: E402
from local_ai_hub.desktop.pages.tiers import pressure_basis_text  # noqa: E402
from local_ai_hub.desktop.theme import apply_theme  # noqa: E402
from local_ai_hub.desktop.widgets import AdaptiveRow, ElidedLabel, ResponsiveGrid  # noqa: E402
from local_ai_hub.online_update import update_online_config  # noqa: E402


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-review-tests"])
    apply_theme(app, "dark")
    return app


@pytest.fixture(autouse=True)
def _skip_onboarding_autostart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAH_SKIP_ONBOARDING", "1")


def wait_until(qapp: QApplication, predicate: Any, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


def _visible_texts(root: QWidget) -> list[str]:
    return [lbl.text() for lbl in root.findChildren(QLabel) if lbl.isVisible() and lbl.text()]


# ------------------------------------------------------------ pure helpers
def test_episode_label_dedupes_episode_prefix() -> None:
    assert episode_label(1, "第 1 集：未命名漫剧") == "第 1 集 · 未命名漫剧"
    assert episode_label(2, "第 2 集：初次交锋") == "第 2 集 · 初次交锋"
    assert episode_label(3, "第 3 集 - 别离") == "第 3 集 · 别离"
    assert episode_label(4, "第 4 集:夜行") == "第 4 集 · 夜行"
    assert episode_label(5, "第 5 集·归途") == "第 5 集 · 归途"
    assert episode_label(6, "独立标题") == "第 6 集 · 独立标题"
    assert episode_label(1, "第 1 集") == "第 1 集"
    assert episode_label(2, "") == "第 2 集"
    assert episode_label(2, None) == "第 2 集"
    assert episode_label(None, "") == "未命名剧集"
    assert episode_label(None, "仅有标题") == "仅有标题"


def test_dataset_summary_formats_registry_dict() -> None:
    assert dataset_summary(None) == ""
    assert dataset_summary({}) == ""
    assert dataset_summary("plain") == "plain"
    assert dataset_summary({"name": "UI/UX 规范库", "version": "2.1"}) == "UI/UX 规范库 2.1"
    assert dataset_summary({"name": "OnlyName"}) == "OnlyName"
    raw = {
        "row_counts": {"colors": 1000, "fonts": 2080},
        "stack_count": 23,
        "data_files": 13,
        "stack_files": 23,
    }
    summary = dataset_summary(raw)
    assert summary == "2 类数据 · 共 3,080 条记录 · 覆盖 23 个技术栈 · 数据文件 13 个 · 技术栈文件 23 个"
    assert "{" not in summary and "'" not in summary
    assert dataset_summary({"foo": 1, "bar": 2}) == "2 项数据"


def test_pressure_basis_text_never_shows_raw_key() -> None:
    for value in ("tier_budget", None, "", "unknown_basis"):
        text = pressure_basis_text(value)
        assert "tier_budget" not in text
        assert "预算" in text


def test_is_offline_update_message() -> None:
    assert is_offline_update_message("网络访问已通过 LAH_DISABLE_NETWORK 禁用，未发起 GitHub 请求")
    assert is_offline_update_message("无法连接到服务器")
    assert is_offline_update_message("Network access has been disabled")
    assert not is_offline_update_message("HTTP 500 Internal Server Error")
    assert not is_offline_update_message(None)


def test_sync_update_outcome_covers_all_outcomes() -> None:
    assert set(_UPDATE_OUTCOME_BADGES) == set(APP_UPDATE_OUTCOMES)
    assert _UPDATE_OUTCOME_BADGES["offline"] == ("离线", "gray")
    assert _update_outcome({"outcome": "offline"}) == "offline"
    assert _update_outcome({"update_available": True, "latest": {"version": "9.9.9"}}) == "update_available"
    assert _update_outcome({"latest": {"version": "0.0.1", "comparison": "same"}}) == "up_to_date"
    assert _update_outcome({"latest": {"version": "0.0.1", "comparison": "older"}}) == "newer_local"
    assert _update_outcome({"message": "未配置可用的软件更新来源：xx"}) == "not_configured"
    legacy_offline = {
        "message": "检查软件更新失败：GitHub Releases：网络访问已通过 LAH_DISABLE_NETWORK 禁用",
        "sources": [{"status": "error", "message": "网络访问已通过 LAH_DISABLE_NETWORK 禁用"}],
    }
    assert _update_outcome(legacy_offline) == "offline"
    assert _update_outcome({"sources": [{"status": "error", "message": "HTTP 500"}]}) == "error"
    assert _update_outcome({"checked": True}) == "up_to_date"
    assert _update_outcome({}) == ""


# ------------------------------------------------------- app update outcomes
def test_check_app_update_offline_outcome_is_calm(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    report = check_app_update(tmp_paths, save=False)
    assert report["outcome"] == "offline"
    assert report["update_available"] is False
    assert report["latest"] is None
    assert "网络不可用" in report["message"]
    assert "检查软件更新失败" not in report["message"]
    # Technical details stay available for support, just not in the headline.
    assert any("LAH_DISABLE_NETWORK" in err for err in report["errors"])
    assert "检查软件更新失败" not in str(report.get("config_error") or "")


def test_check_app_update_error_and_not_configured_outcomes(
    tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "sb_public_demo_key")

    def handler(request: httpx.Request) -> httpx.Response:
        if "api.github.com" in str(request.url):
            return httpx.Response(500, json={"message": "boom"})
        return httpx.Response(500, json={"message": "boom"})

    report = check_app_update(tmp_paths, transport=httpx.MockTransport(handler), save=False)
    assert report["outcome"] == "error"
    assert "检查软件更新失败" in report["message"]

    update_online_config(tmp_paths, {"app_update": {"use_supabase": False, "use_github": False}})
    report = check_app_update(tmp_paths, save=False)
    assert report["outcome"] == "not_configured"
    assert report["sources"][0]["status"] == "not_configured"


# ----------------------------------------------------------- Qt widget tests
def test_responsive_grid_drops_columns_when_narrow(qapp: QApplication) -> None:
    cards = [QLabel(f"card {i}") for i in range(4)]
    grid = ResponsiveGrid(cards, max_cols=4, min_col_width=200, spacing=10, col_options=(4, 2, 1))
    assert grid.widgets() == cards
    assert grid.columns_for_width(900) == 4
    assert grid.columns_for_width(800) == 2
    assert grid.columns_for_width(400) == 1
    assert grid.columns_for_width(300) == 1
    grid.show()
    try:
        grid.resize(900, 200)
        qapp.processEvents()
        assert grid.columns() == 4
        grid.resize(700, 200)
        qapp.processEvents()
        assert grid.columns() == 2
        grid.resize(380, 200)
        qapp.processEvents()
        assert grid.columns() == 1
    finally:
        grid.close()


def test_adaptive_row_stacks_when_narrow(qapp: QApplication) -> None:
    primary = QWidget()
    lp = QVBoxLayout(primary)
    head = QLabel("main block")
    head.setMinimumWidth(300)
    lp.addWidget(head)
    secondary = QWidget()
    ls = QVBoxLayout(secondary)
    side = QLabel("side block")
    side.setMinimumWidth(200)
    ls.addWidget(side)
    row = AdaptiveRow(primary, secondary, stack_below=560, spacing=16)
    row.show()
    try:
        row.resize(640, 160)
        qapp.processEvents()
        assert row.is_stacked() is False
        row.resize(500, 200)
        qapp.processEvents()
        assert row.is_stacked() is True
    finally:
        row.close()


def test_elided_label_keeps_full_text(qapp: QApplication) -> None:
    full = "环境引导 · 首次启动向导：硬件体检 → 检测本机模型与工具 → 选路线 → 挑组件 → 安装部署 → 完成"
    lbl = ElidedLabel(full, "small")
    assert lbl.text() == full
    assert lbl.sizeHint().width() == 0
    lbl.resize(120, 24)
    lbl.show()
    try:
        qapp.processEvents()
        assert lbl.text() == full
        assert lbl.toolTip() == full
        lbl.resize(4000, 24)
        qapp.processEvents()
        assert lbl.text() == full
        assert lbl.toolTip() == ""
        lbl.setText("短标题")
        assert lbl.text() == "短标题"
    finally:
        lbl.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows font fallback chain only")
def test_theme_font_fallbacks_include_symbol_font(qapp: QApplication) -> None:
    apply_theme(qapp, "dark")
    families = qapp.font().families()
    assert families[0] == "Microsoft YaHei UI"
    assert "Segoe UI Symbol" in families
    assert "Segoe UI Symbol" in qapp.styleSheet()


# --------------------------------------------------- one window, many pages
def test_window_pages_small_width_and_wording_fixes(qapp: QApplication, service: Any) -> None:
    from local_ai_hub.lifecycle.services.settings_service import SettingsService

    settings = SettingsService(service.paths.data_dir / "lifecycle" / "settings.json")

    # ---- 第 1 个窗口（专业模式）：dashboard 响应式 + sync 离线文案 ----
    settings.set_mode("complex")
    window = MainWindow(service)
    window.show()
    window.resize(1180, 760)
    qapp.processEvents()
    try:
        # P1-1: dashboard cards / rings must not force the page wider than a small viewport.
        window.navigate("dashboard")
        dash = window.pages["dashboard"]
        wait_until(qapp, lambda: dash.loaded)
        responsive_ok = False
        deadline = time.time() + 15.0
        while time.time() < deadline:
            qapp.processEvents()
            scroll = dash.findChild(QScrollArea)
            if (
                scroll is not None
                and scroll.widget() is not None
                and scroll.viewport().width() > 0
                and scroll.widget().width() <= scroll.viewport().width() + 2
            ):
                responsive_ok = True
                break
            time.sleep(0.02)
        assert responsive_ok, "dashboard 在 1180x760 下不应被撑出横向滚动"

        # P1-4: an offline update check reads as "离线", never as a failure.
        window.navigate("sync")
        sync_page = window.pages["sync"]
        wait_until(qapp, lambda: sync_page.loaded)
        offline_report = {
            "checked": True,
            "checked_at": "2026-12-21 10:00:00",
            "outcome": "offline",
            "current_version": "0.12.2",
            "update_available": False,
            "latest": None,
            "message": "当前网络不可用（或处于离线模式），暂时无法检查软件更新；联网后点击「检查软件更新」重试即可",
            "sources": [
                {
                    "source": "github",
                    "label": "GitHub Releases",
                    "status": "error",
                    "message": "网络访问已通过 LAH_DISABLE_NETWORK 禁用，未发起 GitHub 请求",
                }
            ],
            "errors": ["GitHub Releases：网络访问已通过 LAH_DISABLE_NETWORK 禁用，未发起 GitHub 请求"],
        }
        sync_page.apply_update_status(offline_report)
        for _ in range(5):
            qapp.processEvents()
            time.sleep(0.02)
        assert sync_page.update_badge.text() == "离线"
        assert "失败" not in sync_page.update_headline.text()
        texts = _visible_texts(sync_page)
        assert any(t.startswith("· 离线说明") for t in texts)
        assert any("更新源检查（技术细节）" in t for t in texts)
        sync_page.apply_update_status({"checked": False, "message": "尚未检查软件更新"})
        qapp.processEvents()
        assert sync_page.update_badge.text() == "未检查"

        # P1-3 / P1-2: onboarding shows Chinese purpose names and a real loading skeleton.
        window.navigate("onboarding")
        onboarding = window.pages["onboarding"]
        wait_until(qapp, lambda: onboarding._loaded, timeout=60.0)
        names = onboarding._purpose_names()
        assert names.get("drama")
        assert names["drama"] != "drama"
        assert any("\u4e00" <= ch <= "\u9fff" for ch in names["drama"])
        onboarding._render_loading_skeleton()
        qapp.processEvents()
        assert onboarding.findChild(QProgressBar, "skeletonProgress") is not None
        bars = [f for f in onboarding.findChildren(QFrame) if f.objectName() == "skeletonBar"]
        assert len(bars) == 3
    finally:
        window.close()
        qapp.processEvents()

    # ---- 第 2 个窗口（简单模式）：编码页收起 + onboarding + mcp ----
    settings.set_mode("simple")
    window = MainWindow(service)
    window.show()
    window.resize(1180, 760)
    qapp.processEvents()
    try:
        # P2: coding tools hides paths / launch commands unless 专业模式 is on.
        window.navigate("coding_tools")
        coding = window.pages["coding_tools"]
        wait_until(qapp, lambda: coding._loaded)
        qapp.processEvents()
        simple_texts = _visible_texts(coding)
        assert any("已为你在简单模式下收起" in t for t in simple_texts)
        assert not any("OpenAI 兼容地址" in t for t in simple_texts)
        assert not any(t.startswith("启动命令：") for t in simple_texts)
        assert not any(t.startswith("配置文件：") for t in simple_texts)
        coding._advanced_mode = lambda: True  # type: ignore[method-assign]
        coding._render()
        qapp.processEvents()
        complex_texts = _visible_texts(coding)
        assert any("OpenAI 兼容地址" in t for t in complex_texts)
        assert not any("已为你在简单模式下收起" in t for t in complex_texts)

        # 简单模式首启是零决策向导：加载占位更轻，不展示技术进度条/骨架条。
        window.navigate("onboarding")
        onboarding = window.pages["onboarding"]
        wait_until(qapp, lambda: onboarding._loaded, timeout=60.0)
        onboarding._render_loading_skeleton()
        qapp.processEvents()
        assert onboarding.findChild(QProgressBar, "skeletonProgress") is None
        assert any("正在为你准备" in t for t in _visible_texts(onboarding))

        # MCP stdio example must not leak the dev virtualenv path.
        window.navigate("mcp")
        mcp = window.pages["mcp"]
        wait_until(qapp, lambda: mcp._loaded)
        cfg = mcp._stdio_config()
        assert "--mcp-stdio" in cfg["args"]
        assert str(service.paths.data_dir) in cfg["args"]
        if not getattr(sys, "frozen", False):
            assert cfg["command"] == "python"
            assert ".venv" not in cfg["command"]
    finally:
        window.close()
        qapp.processEvents()
