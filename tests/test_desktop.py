"""Offscreen tests for the native PySide6 desktop client.

These tests are skipped when the optional desktop dependencies are absent
(``pip install -r requirements-desktop.txt`` installs Python 3.13 + PySide6).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QObject, QPoint, Qt  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from local_ai_hub.desktop.base import BasePage  # noqa: E402
from local_ai_hub.desktop.main_window import NAV_GROUPS, NAV_ITEMS, MainWindow  # noqa: E402
from local_ai_hub.desktop.theme import COLORS, apply_theme  # noqa: E402
from local_ai_hub.desktop.widgets import (  # noqa: E402
    Badge,
    BrandMark,
    Card,
    FlowLayout,
    ProgressBar,
    RingMeter,
    ToggleSwitch,
    badge,
    category_label,
    chips,
    clear_layout,
    copy_to_clipboard,
    fit_meta,
    fmt_gb,
    fmt_num,
    fmt_time,
    label,
    make_button,
    make_icon,
    runtime_label,
)
from local_ai_hub.desktop.workers import format_error_for_user, format_exc, run_task  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-tests"])
    apply_theme(app)
    return app


@pytest.fixture(autouse=True)
def _skip_onboarding_autostart(monkeypatch) -> None:
    """Existing page tests assume the dashboard is the landing page.

    First-launch auto-entry into the onboarding wizard has its own test below.
    """

    monkeypatch.setenv("LAH_SKIP_ONBOARDING", "1")


def wait_until(qapp: QApplication, predicate, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


def make_window(qapp: QApplication, service) -> MainWindow:
    # Legacy complex-mode desktop tests: persist complex mode before starting the window.
    from local_ai_hub.lifecycle.services.settings_service import SettingsService

    SettingsService(service.paths.data_dir / "lifecycle" / "settings.json").set_mode("complex")
    window = MainWindow(service)
    window.show()
    qapp.processEvents()
    return window


def test_main_window_navigates_all_pages(qapp: QApplication, service) -> None:
    window = make_window(qapp, service)
    try:
        # v0.14.0: default landing is the workbench; 总览 is still one click away.
        wait_until(qapp, lambda: window.current_key == "workbench")
        window.navigate("dashboard")
        dashboard = window.pages["dashboard"]
        wait_until(qapp, lambda: dashboard.loaded)
        assert window.current_key == "dashboard"
        assert window.top_title.text() == "总览"
        assert window.catalog_version_label.text().startswith("v")

        for key, title, _ in NAV_ITEMS:
            window.navigate(key)
            assert window.current_key == key
            assert window.top_title.text() == title
            page = window.pages[key]
            if key == "dashboard" or key in {"scan", "sync", "settings", "tiers", "catalog"}:
                wait_until(qapp, lambda p=page: p.loaded)
            assert window.stack.currentWidget() is page

        # Re-visiting an already loaded page should not spawn a duplicate.
        window.navigate("settings")
        assert window.pages["settings"] is window.pages["settings"]

        window.toast("测试提示", "success", 600)
        assert window._toast.text() == "测试提示"
        assert window._toast.isVisible()
        window._hide_toast()
        assert not window._toast.isVisible()

        window.mark_stale("dashboard", "tiers", "catalog")
        window.data_changed("dashboard", "tiers")
        window.navigate("tiers", {"tier": "easy"})
        tiers_page = window.pages["tiers"]
        wait_until(qapp, lambda: tiers_page.active_tier == "easy" and tiers_page.current_plan() is not None)
        assert tiers_page.active_tier == "easy"

        window.navigate("catalog", {"tier": "hard"})
        catalog_page = window.pages["catalog"]
        wait_until(qapp, lambda: catalog_page.loaded and catalog_page._current_filters()["tier"] == "hard")
        assert catalog_page._current_filters()["tier"] == "hard"

        window._refresh_current()
        wait_until(qapp, lambda: catalog_page.loaded)
        window._quick_scan()
        assert window.current_key == "scan"
        wait_until(qapp, lambda: window.pages["scan"].loaded)
    finally:
        window.close()
        qapp.processEvents()


def test_sidebar_groups_consolidate_related_pages(qapp: QApplication, service) -> None:
    window = make_window(qapp, service)
    try:
        # Twelve top-level groups; 问题与建议 stays standalone (v0.24.1) and 云服务
        # is a standalone entry above 系统设置 since v0.29.0.
        assert len(NAV_GROUPS) == 12
        assert list(window.nav_buttons) == [group[0] for group in NAV_GROUPS]
        assert "onboarding" not in window.nav_buttons
        assert len(NAV_ITEMS) == 26
        group_order = [group[0] for group in NAV_GROUPS]
        assert group_order.index("feedback") == group_order.index("cloud") - 1
        assert group_order.index("cloud") == group_order.index("preferences") - 1
        assert [c[0] for c in next(g for g in NAV_GROUPS if g[0] == "preferences")[3]] == [
            "settings",
            "runtime_settings",
            "diagnostics",
        ]
        control_keys = [key for key, _t, _i in next(g for g in NAV_GROUPS if g[0] == "control")[3]]
        assert control_keys == ["access_overview", "assistant", "external_mcp", "mcp", "skills"]

        window.navigate("performance")
        assert window.current_key == "performance"
        assert window.nav_buttons["planning"].isChecked()
        assert not window.nav_buttons["dashboard"].isChecked()
        assert window.subnav_bar.isVisibleTo(window)
        assert set(window.subnav_buttons) == {"tiers", "performance"}
        assert window.subnav_buttons["performance"].isChecked()
        assert not window.subnav_buttons["tiers"].isChecked()

        window.navigate("model_plaza")
        assert window.nav_buttons["model_hub"].isChecked()
        assert set(window.subnav_buttons) == {"catalog", "model_plaza", "sync"}
        assert window.subnav_buttons["model_plaza"].isChecked()

        window.navigate("workbench")
        assert window.nav_buttons["workspace"].isChecked()
        assert set(window.subnav_buttons) == {"workbench", "coding_tools", "ai_3d", "open_webui"}

        window.navigate("mcp")
        assert window.nav_buttons["control"].isChecked()
        assert set(window.subnav_buttons) == {"access_overview", "assistant", "external_mcp", "mcp", "skills"}
        window.navigate("external_mcp")
        assert window.nav_buttons["control"].isChecked()
        assert window.subnav_buttons["external_mcp"].isChecked()
        assert window.top_title.text() == "外部工具"
        window.navigate("mcp")
        assert window.nav_buttons["control"].isChecked()
        assert window.subnav_buttons["mcp"].isChecked()

        window.navigate("runtime_settings")
        assert window.nav_buttons["preferences"].isChecked()
        assert set(window.subnav_buttons) == {"settings", "runtime_settings", "diagnostics"}
        assert "feedback" not in window.subnav_buttons

        # v0.24.1: one click on the top-level sidebar entry opens the feedback
        # page directly — no sub-navigation bar, highlight and top bar synced.
        window.nav_buttons["feedback"].click()
        assert window.current_key == "feedback"
        assert window.nav_buttons["feedback"].isChecked()
        assert not window.nav_buttons["preferences"].isChecked()
        assert not window.subnav_bar.isVisibleTo(window)
        assert window.top_title.text() == "问题与建议"

        # Navigating by group key lands on the group's default child page (模型库 first).
        window.navigate("deploy_assets")
        assert window.current_key == "models"
        assert window.nav_buttons["deploy_assets"].isChecked()

        # Single-page groups hide the sub-navigation bar.
        window.navigate("dashboard")
        assert not window.subnav_bar.isVisibleTo(window)
        assert window.nav_buttons["dashboard"].isChecked()
    finally:
        window.close()
        qapp.processEvents()


def test_dashboard_live_poll_updates_rings_and_stops_when_hidden(qapp: QApplication, service, monkeypatch) -> None:
    base_payload = {
        "generated_at": "2026-12-19T08:00:00+00:00",
        "hardware": {
            "cpu": {"model": "Test CPU"},
            "memory": {"total_gb": 16.0, "available_gb": 10.0, "used_percent": 37.5},
            "gpus": [{"index": 0, "vendor": "nvidia", "vram_total_gb": 8.0, "vram_free_gb": 6.0}],
            "accelerator": {
                "has_cuda": True,
                "backend": "cuda",
                "vram_total_gb": 8.0,
                "vram_free_gb": 6.0,
                "primary_gpu": "Test GPU",
            },
            "profile": {"vram_gb": 8.0, "ram_gb": 16.0, "label": "8GB 主流级", "summary": "Test GPU · 8GB"},
        },
        "catalog": {"version": 1, "total": 0, "categories": 0, "downloadable": 0},
        "tiers": [],
        "local_scan": {},
        "planning_basis": {},
        "supabase": {},
        "new_recommendations": [],
        "catalog_new_count": 0,
    }

    def fake_dashboard(refresh: bool = False) -> dict:
        return base_payload

    metrics = {
        "captured_at": "2026-12-19T08:00:00+00:00",
        "memory": {"total_gb": 16.0, "available_gb": 9.5, "used_percent": 40.6},
        "cpu_usage_percent": 20.0,
        "gpu": {
            "index": 0,
            "name": "Test GPU",
            "vendor": "nvidia",
            "vram_total_gb": 8.0,
            "vram_free_gb": 5.0,
            "vram_used_gb": 3.0,
            "vram_utilization_percent": 37.5,
            "utilization_percent": 41.0,
            "temperature_c": 55.0,
        },
        "gpus": [
            {
                "index": 0,
                "name": "Test GPU",
                "vendor": "nvidia",
                "vram_total_gb": 8.0,
                "vram_free_gb": 5.0,
                "vram_used_gb": 3.0,
                "vram_utilization_percent": 37.5,
                "utilization_percent": 41.0,
                "temperature_c": 55.0,
            }
        ],
    }
    live_calls: list[int] = []

    def fake_live(refresh: bool = False) -> dict:
        live_calls.append(1)
        return json.loads(json.dumps(metrics))

    monkeypatch.setattr(service, "dashboard", fake_dashboard)
    monkeypatch.setattr(service, "live_hardware", fake_live)
    window = make_window(qapp, service)
    try:
        window.navigate("dashboard")
        dashboard = window.pages["dashboard"]
        wait_until(
            qapp,
            lambda: (
                dashboard.loaded
                and not dashboard._live_busy
                and live_calls
                and dashboard._live_label is not None
                and dashboard._live_label.text().startswith("实时监测 · ")
            ),
        )
        assert dashboard._live_timer.isActive()
        assert dashboard._ram_ring is not None
        assert dashboard._ram_ring._note == "空闲 9.5G"
        assert dashboard._vram_ring is not None
        assert dashboard._vram_ring._note == "空闲 5G"
        assert dashboard._vram_ring._percent == 37.5

        metrics["memory"] = {"total_gb": 16.0, "available_gb": 7.5, "used_percent": 53.1}
        metrics["gpu"]["vram_free_gb"] = 2.5
        metrics["gpu"]["vram_utilization_percent"] = 68.8
        dashboard._poll_live()
        wait_until(qapp, lambda: dashboard._ram_ring is not None and dashboard._ram_ring._note == "空闲 7.5G")
        assert dashboard._vram_ring._note == "空闲 2.5G"
        assert dashboard._vram_ring._percent == 68.8
        assert dashboard.data is not None
        assert dashboard.data["hardware"]["memory"]["available_gb"] == 7.5
        assert dashboard.data["hardware"]["accelerator"]["vram_free_gb"] == 2.5

        window.navigate("settings")
        assert not dashboard._live_timer.isActive()
    finally:
        window.close()
        qapp.processEvents()


def _deterministic_balanced_plan() -> dict:
    """Fixed balanced-tier plan: no dependence on live recommendations.

    On the reference 8GB/16GB machine the real balanced plan only has a text
    primary because v0.30.4 cross-tier dedupe omits SDXL / LTX-Video (already
    shown in easy/extreme).  This fixture pins three deployable categories
    plus a duplicate and an out-of-catalog id so bulk deploy, ordering,
    deduplication and filtering are asserted against explicit model ids.
    """

    return {
        "tier": {"id": "balanced", "name": "中等"},
        "recommendation_strategy": {"id": "balanced", "name": "均衡模式"},
        "categories": [
            {"category": "text", "name": "文本生成", "primary": {"model": {"id": "gemma4-e4b"}}},
            {"category": "image", "name": "图像生成", "primary": {"model": {"id": "sdxl-base-1.0"}}},
            {"category": "video", "name": "视频生成", "primary": {"model": {"id": "ltx-video-2b"}}},
            {"category": "text", "name": "文本生成（重复）", "primary": {"model": {"id": "gemma4-e4b"}}},
            {"category": "audio", "name": "语音", "primary": {"model": {"id": "not-in-deploy-catalog"}}},
        ],
    }


def test_tier_deploy_items_filters_dedupes_and_preserves_order(qapp: QApplication, service) -> None:
    window = make_window(qapp, service)
    try:
        plan = _deterministic_balanced_plan()
        items = window.tier_deploy_items("balanced", plan=plan)
        assert [item["model"]["id"] for item in items] == ["gemma4-e4b", "sdxl-base-1.0", "ltx-video-2b"]
        assert [item["category"] for item in items] == ["文本生成", "图像生成", "视频生成"]

        # Out-of-catalog / empty plans produce no deployable items.
        empty_plan = {
            "tier": {"id": "balanced", "name": "中等"},
            "categories": [
                {"category": "text", "name": "文本生成", "primary": {"model": {"id": "not-in-deploy-catalog"}}},
            ],
        }
        assert window.tier_deploy_items("balanced", plan=empty_plan) == []
    finally:
        window.close()
        qapp.processEvents()


def test_tier_deploy_buttons_and_bulk_deploy(qapp: QApplication, service, monkeypatch, reference_hardware) -> None:
    # Tier recommendations depend on the detected GPU/RAM. Pin the reference
    # machine so this test asserts the same catalog models on CI runners too.
    monkeypatch.setattr(service, "hardware", lambda refresh=False: reference_hardware)
    window = make_window(qapp, service)
    try:
        window.navigate("dashboard")
        dashboard = window.pages["dashboard"]
        wait_until(qapp, lambda: dashboard.loaded)
        dashboard_buttons = [b.text() for b in dashboard.findChildren(QPushButton)]
        assert dashboard_buttons.count("一键部署") >= 4

        window.navigate("tiers")
        tiers_page = window.pages["tiers"]
        wait_until(qapp, lambda: tiers_page.loaded)
        tiers_page.set_active_tier("balanced")
        button_texts = [b.text() for b in tiers_page.findChildren(QPushButton)]
        assert "一键部署本档" in button_texts
        assert "一键部署" in button_texts

        assert window.lifecycle is not None
        submitted: list[str] = []

        def fake_submit(model_id: str, runtime=None, options=None) -> dict:
            submitted.append(model_id)
            return {"id": f"dep-{model_id}"}

        monkeypatch.setattr(window, "confirm", lambda *args, **kwargs: True)
        monkeypatch.setattr(window.lifecycle.engine, "submit", fake_submit)

        # Empty plan: warn and never submit anything.
        empty_plan = {
            "tier": {"id": "balanced", "name": "中等"},
            "recommendation_strategy": {"id": "balanced", "name": "均衡模式"},
            "categories": [
                {"category": "text", "name": "文本生成", "primary": {"model": {"id": "not-in-deploy-catalog"}}},
            ],
        }
        window.confirm_deploy_tier("balanced", plan=empty_plan)
        assert submitted == []
        assert "暂无可一键部署的模型" in window._toast.text()

        # Deterministic balanced plan with 3 deployable categories + duplicates/filtering.
        plan = _deterministic_balanced_plan()
        window.confirm_deploy_tier("balanced", plan=plan)
        wait_until(qapp, lambda: len(submitted) == 3 and window.current_key == "deploy")
        assert submitted == ["gemma4-e4b", "sdxl-base-1.0", "ltx-video-2b"]
    finally:
        window.close()
        qapp.processEvents()


def test_tiers_page_hides_risk_labels(qapp: QApplication, service) -> None:
    window = make_window(qapp, service)
    try:
        window.navigate("dashboard")
        dashboard = window.pages["dashboard"]
        wait_until(qapp, lambda: dashboard.loaded)
        assert not any("风险" in w.text() for w in dashboard.findChildren(QLabel))
        window.navigate("tiers")
        tiers_page = window.pages["tiers"]
        wait_until(qapp, lambda: tiers_page.loaded)
        texts = [w.text() for w in tiers_page.findChildren(QLabel)]
        assert not any("风险" in text or "RISK" in text for text in texts)
    finally:
        window.close()
        qapp.processEvents()


def test_tiers_page_switch_tier_and_copy_commands(qapp: QApplication, service) -> None:
    window = make_window(qapp, service)
    try:
        window.navigate("tiers")
        page = window.pages["tiers"]
        wait_until(qapp, lambda: page.loaded and page.data is not None)
        plans = page.data["tiers"]
        ids = [str(p["tier"]["id"]) for p in plans]
        assert ids == ["easy", "balanced", "hard", "extreme"]

        for tier_id in ids:
            page.set_active_tier(tier_id)
            plan = page.current_plan()
            assert plan is not None
            assert plan["tier"]["id"] == tier_id

        page.set_active_tier("does-not-exist")
        assert page.current_plan()["tier"]["id"] == "extreme"

        page.set_active_tier("extreme")
        page.copy_tier_commands()
        qapp.processEvents()
        assert QApplication.clipboard().text()

        # Empty roster path and empty plans path render gracefully.
        page.data = {"tiers": []}
        page.rebuild()
        page.data = None
        page.rebuild()
    finally:
        window.close()
        qapp.processEvents()


def test_catalog_filters_and_detail_rendering(qapp: QApplication, service) -> None:
    window = make_window(qapp, service)
    try:
        window.navigate("catalog")
        page = window.pages["catalog"]
        wait_until(qapp, lambda: page.loaded and page.data is not None)
        total = page.data["total"]
        assert page.list_widget.count() > 0

        page.search_edit.setText("qwen")
        page._apply_filters()
        wait_until(
            qapp,
            lambda: (
                page.loaded
                and page.data is not None
                and page.data["total"] < total
                and "显示" in page.count_label.text()
            ),
        )
        assert page._current_filters()["query"] == "qwen"

        page.reset_filters()
        wait_until(qapp, lambda: page.loaded and page.data is not None and page.data["total"] == total)

        combo = page.category_combo
        page._select_combo_data(combo, "text")
        page.installed_check.setChecked(True)
        wait_until(
            qapp,
            lambda: (
                page.loaded
                and page.data is not None
                and page._current_filters()["installed_only"]
                and page.data["total"] <= total
            ),
        )
        page.installed_check.setChecked(False)
        page.reset_filters()
        wait_until(qapp, lambda: page.loaded and page.data is not None and page.data["total"] == total)

        first_id = next(iter(page.models_by_id))
        page._select_model(first_id)
        assert page._selected_id == first_id
        page._select_model("missing-id")
        assert page._selected_id == first_id

        page._copy_launch(["ollama", "run", "qwen3.5:4b"])
        qapp.processEvents()
        assert "qwen3.5:4b" in QApplication.clipboard().text()
        page._copy_url("https://example.com/model")
        qapp.processEvents()
        assert QApplication.clipboard().text() == "https://example.com/model"

        page._show_detail_placeholder("空")
        page._show_detail_error("出错")
        page._select_model(first_id)
        assert page._selected_id == first_id
    finally:
        window.close()
        qapp.processEvents()


def test_scan_page_roots_save_and_scan(qapp: QApplication, service, tmp_path: Path, monkeypatch) -> None:
    window = make_window(qapp, service)
    try:
        window.navigate("scan")
        page = window.pages["scan"]
        wait_until(qapp, lambda: page.loaded and page.inventory is not None)

        models_dir = tmp_path / "models"
        comfy_dir = tmp_path / "ComfyUI"
        llama_dir = tmp_path / "llama.cpp"
        tools_dir = tmp_path / "tools"
        for d in (models_dir, comfy_dir, llama_dir, tools_dir):
            d.mkdir(parents=True, exist_ok=True)

        picked = iter([models_dir, comfy_dir, llama_dir, tools_dir])
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(next(picked)))
        page._add_model_root()
        assert str(models_dir) in page.roots_edit.toPlainText()
        page._browse_into(page.comfyui_edit, "ComfyUI 根目录")
        assert page.comfyui_edit.text() == str(comfy_dir)
        page._browse_into(page.llama_edit, "llama.cpp 目录")
        assert page.llama_edit.text() == str(llama_dir)
        page._browse_into(page.tools_edit, "工具根目录")
        assert page.tools_edit.text() == str(tools_dir)

        payload = page._collect_roots_payload()
        assert payload["model_roots"] == [str(models_dir)]

        page.save_roots(rescan=False)
        wait_until(qapp, lambda: service.paths.local_overrides_file.is_file())
        wait_until(qapp, lambda: page.loaded and page.save_only_btn.isEnabled())
        saved = json.loads(service.paths.local_overrides_file.read_text(encoding="utf-8"))
        assert saved.get("model_roots") == [str(models_dir)]

        page.start_scan()
        wait_until(qapp, lambda: not page._scanning and page.loaded and page.inventory is not None)
        assert page.scan_status.text() in {"空闲", "完成", "就绪", ""} or "扫描" in page.scan_status.text()

        page.apply_roots(
            {
                "model_roots": [],
                "comfyui_dir": "",
                "llama_cpp_dir": "",
                "tools_root": "",
                "effective_roots": [],
            }
        )
        assert page._collect_roots_payload()["model_roots"] == []
    finally:
        window.close()
        qapp.processEvents()


def test_sync_page_config_actions_and_results(qapp: QApplication, service, monkeypatch) -> None:
    window = make_window(qapp, service)
    try:
        window.navigate("sync")
        page = window.pages["sync"]
        wait_until(qapp, lambda: page.loaded and page.status is not None)

        page.apply_status(
            {
                "configured": True,
                "auto_sync": True,
                "catalog_source": "remote",
                "local_catalog_version": 11,
                "local_catalog_updated_at": "2026-12-18",
                "table": "model_catalog",
                "catalog_id": "latest",
                "last_sync": {"version": 12, "fetched_at": "2026-12-18T00:00:00Z", "source": "remote"},
                "cache_present": True,
                "url": "https://demo.supabase.co",
                "anon_key_masked": "abc***xyz",
                "config_error": "bad config",
            },
            {"success": True, "stale": True, "age_days": 12, "total": 29, "categories": 6, "updated_at": "2026-12-18"},
        )
        assert page.url_edit.text() == "https://demo.supabase.co"
        assert page.key_edit.placeholderText() == "留空保持现有密钥不变"

        page.apply_status(
            {
                "configured": False,
                "auto_sync": False,
                "catalog_source": "builtin",
                "local_catalog_version": 11,
                "local_catalog_updated_at": "2026-12-18",
            },
            {"success": True, "stale": False, "age_days": 0, "total": 29, "categories": 6},
        )
        assert page.key_state.text() == "未设置"

        calls: list[dict] = []
        status = service.sync_status()

        def fake_update(**kwargs):
            calls.append(kwargs)
            return status

        monkeypatch.setattr(service, "update_supabase_config", fake_update)
        page.url_edit.setText("https://demo.supabase.co")
        page.key_edit.setText("secret-key")
        page.auto_check.setChecked(True)
        page.save_config()
        wait_until(qapp, lambda: calls and page.loaded)
        assert calls[-1]["url"] == "https://demo.supabase.co"
        assert calls[-1]["anon_key"] == "secret-key"
        assert calls[-1]["auto_sync"] is True

        monkeypatch.setattr(window, "confirm", lambda *a, **k: False)
        page.clear_config()
        assert len(calls) == 1

        monkeypatch.setattr(window, "confirm", lambda *a, **k: True)
        page.clear_config()
        wait_until(qapp, lambda: len(calls) >= 2 and page.loaded)
        assert calls[-1].get("clear_url") is True
        assert calls[-1].get("clear_anon_key") is True

        results = iter(
            [
                {"status": "up_to_date", "message": "already latest", "updated": False, "local_version": 11},
                {"status": "not_configured", "message": "missing config", "updated": False},
            ]
        )
        monkeypatch.setattr(service, "sync_catalog", lambda force=False: next(results))
        page.sync_now()
        wait_until(qapp, lambda: not page._syncing and "up_to_date" in page.log_edit.toPlainText())
        page.sync_now()
        wait_until(qapp, lambda: not page._syncing and "not_configured" in page.log_edit.toPlainText())

        page.force_check.setChecked(True)
        page.reset_remote_catalog()
        wait_until(qapp, lambda: "内置目录" in page.log_edit.toPlainText() or "status" in page.log_edit.toPlainText())

        text = page.format_result(
            {
                "status": "updated",
                "message": "ok",
                "updated": True,
                "local_version": 11,
                "remote_version": 12,
                "catalog_source": "remote",
                "synced_at": "2026-12-18T00:00:00Z",
                "remote_updated_at": "2026-12-18",
                "local_updated_at": "2026-12-18",
                "cache_removed": True,
                "source": "supabase",
            }
        )
        assert "远端版本：v12" in text
        assert "cache_removed：True" in text

        page._render_error("boom")
        assert "boom" not in page.log_edit.toPlainText()
    finally:
        window.close()
        qapp.processEvents()


def test_sync_page_online_sources_and_app_update(qapp: QApplication, service, monkeypatch) -> None:
    from local_ai_hub.online_update import DEFAULT_GITHUB_REPO

    window = make_window(qapp, service)
    try:
        window.navigate("sync")
        page = window.pages["sync"]
        wait_until(qapp, lambda: page.loaded and page.status is not None)

        # New online-source controls exist with sensible defaults.
        assert page.source_priority_combo.currentData() == "supabase"
        assert page.fallback_check.isChecked() is True
        assert page.poll_spin.value() == 30
        assert page.poll_spin.minimum() == 0 and page.poll_spin.maximum() == 1440
        assert page.github_enabled_check.isChecked() is False
        assert page.github_repo_edit.text() == DEFAULT_GITHUB_REPO
        assert page.sync_source_combo.currentData() == "auto"
        for name in ("save_online_btn", "test_supabase_btn", "test_github_btn", "update_headline", "update_badge"):
            assert hasattr(page, name), name
        for name in (
            "check_update_btn",
            "download_update_btn",
            "install_update_btn",
            "open_release_btn",
            "open_update_dir_btn",
            "update_notes_edit",
            "update_log_edit",
        ):
            assert hasattr(page, name), name

        # apply_status hydrates the priority / poll / GitHub controls + changes summary.
        page.apply_status(
            {
                "configured": True,
                "auto_sync": True,
                "catalog_source": "remote",
                "catalog_source_type": "github",
                "local_catalog_version": 12,
                "local_catalog_updated_at": "2026-12-20",
                "priority": "github",
                "fallback": False,
                "poll_minutes": 15,
                "polling": {"running": True},
                "github": {
                    "enabled": True,
                    "repo": "owner/repo",
                    "branch": "release",
                    "path": "data/catalog.json",
                    "raw_url": "",
                    "release_asset": "",
                },
                "github_configured": True,
                "url": "",
                "anon_key_masked": "",
                "last_sync": {
                    "version": 12,
                    "fetched_at": "2026-12-20T00:00:00Z",
                    "source": "https://raw.githubusercontent.com/owner/repo/release/data/catalog.json",
                    "source_type": "github",
                    "changes": {
                        "added_count": 1,
                        "removed_count": 0,
                        "changed_count": 2,
                        "added": ["new-model"],
                        "removed": [],
                        "changed": ["qwen-image-2.1-int8-local", "seedvr2-7b-int8-local"],
                    },
                },
            },
            {"success": True, "stale": False, "age_days": 0, "total": 30, "categories": 6},
        )
        assert page.source_priority_combo.currentData() == "github"
        assert page.fallback_check.isChecked() is False
        assert page.poll_spin.value() == 15
        assert page.github_enabled_check.isChecked() is True
        assert page.github_repo_edit.text() == "owner/repo"
        assert page.github_branch_edit.text() == "release"
        assert page.github_path_edit.text() == "data/catalog.json"
        texts = [w.text() for w in page.status_wrap.findChildren(QLabel)]
        joined = "\n".join(texts)
        assert "远程目录 · GitHub" in joined
        assert "优先源 / 回退源" in joined and "GitHub · 回退关" in joined
        assert "每 15 分钟（运行中）" in joined
        assert "GitHub 目录源" in joined and "已启用" in joined
        assert "新增 1 · 下架 0 · 变更 2" in joined
        assert "+new-model" in joined

        # Missing github block in an older status payload must not crash or reset defaults.
        page.apply_status(
            {"configured": False, "auto_sync": False, "catalog_source": "builtin", "local_catalog_version": 11},
            {"success": True, "stale": False, "age_days": 0, "total": 29, "categories": 6},
        )
        assert "内置目录" in "\n".join(w.text() for w in page.status_wrap.findChildren(QLabel))
        assert page.github_repo_edit.text() == "owner/repo"

        # Saving online settings sends a validated patch.
        captured: list[dict] = []
        real_update_online = service.update_online_config

        def fake_update_online(patch):
            captured.append(patch)
            return real_update_online(patch)

        monkeypatch.setattr(service, "update_online_config", fake_update_online)
        page.source_priority_combo.setCurrentIndex(page.source_priority_combo.findData("github"))
        page.fallback_check.setChecked(True)
        page.poll_spin.setValue(0)
        page.github_enabled_check.setChecked(True)
        page.github_repo_edit.setText("owner/repo")
        page.github_branch_edit.setText("main")
        page.github_path_edit.setText("data/catalog.json")
        page.github_raw_edit.setText("https://raw.githubusercontent.com/owner/repo/main/catalog.json")
        page.github_asset_edit.setText("catalog.json")
        page.save_online_config()
        wait_until(qapp, lambda: captured and page.loaded and not page._updating_online)
        patch = captured[-1]
        assert patch["priority"] == "github"
        assert patch["fallback"] is True
        assert patch["poll_minutes"] == 0
        assert patch["github"]["enabled"] is True
        assert patch["github"]["repo"] == "owner/repo"
        assert patch["github"]["raw_url"] == "https://raw.githubusercontent.com/owner/repo/main/catalog.json"
        assert patch["github"]["release_asset"] == "catalog.json"

        # Invalid online settings surface an error toast instead of crashing.
        toast_messages: list[str] = []
        monkeypatch.setattr(page, "notify", lambda msg, tone="info", ms=2800: toast_messages.append(msg))
        monkeypatch.setattr(
            service,
            "update_online_config",
            lambda patch: (_ for _ in ()).throw(RuntimeError("online.priority 必须是 supabase 或 github")),
        )
        page.save_online_config()
        wait_until(qapp, lambda: any("保存在线更新配置失败" in m for m in toast_messages))
        assert not page._updating_online

        # Test connection buttons call test_catalog_source and format the result.
        tested: list[str] = []
        test_result = {
            "tested_at": "2026-12-20T00:00:00Z",
            "source": "github",
            "status": "ok",
            "ok": True,
            "message": "连接成功：GitHub 目录 v12（29 个模型）",
            "local_version": 11,
            "results": [
                {
                    "source": "github",
                    "label": "GitHub",
                    "status": "ok",
                    "ok": True,
                    "message": "连接成功：GitHub 目录 v12（29 个模型）",
                    "remote_version": 12,
                    "models_count": 29,
                    "elapsed_ms": 12,
                }
            ],
        }
        monkeypatch.setattr(service, "test_catalog_source", lambda source: tested.append(source) or test_result)
        page.test_source("github")
        wait_until(qapp, lambda: not page._testing_source and "连接成功" in page.log_edit.toPlainText())
        assert tested == ["github"]
        log_text = page.log_edit.toPlainText()
        assert "远端 v12" in log_text and "29 个模型" in log_text and "12 ms" in log_text
        assert "测试来源：github" in log_text

        err_result = {
            "tested_at": "2026-12-20T00:00:00Z",
            "source": "supabase",
            "status": "error",
            "ok": False,
            "message": "Supabase 拒绝访问（HTTP 401）",
            "results": [{"source": "supabase", "label": "Supabase", "status": "error", "message": "HTTP 401"}],
        }
        monkeypatch.setattr(service, "test_catalog_source", lambda source: tested.append(source) or err_result)
        page.test_source("supabase")
        wait_until(qapp, lambda: not page._testing_source and "401" in page.log_edit.toPlainText())
        assert tested == ["github", "supabase"]
        wait_until(qapp, lambda: any("401" in m for m in toast_messages))

        # Explicit sync source passes source=; "auto" keeps the legacy call shape.
        sync_calls: list[dict] = []

        def fake_sync(force=False, **kwargs):
            sync_calls.append({"force": force, **kwargs})
            return {
                "status": "updated",
                "message": "已从 GitHub 更新",
                "updated": True,
                "local_version": 12,
                "remote_version": 12,
                "source_type": "github",
                "content_changed": False,
                "fallback_used": True,
                "tried_sources": ["supabase", "github"],
                "attempts": [
                    {"source": "supabase", "status": "error", "message": "401"},
                    {"source": "github", "status": "updated", "message": "已从 GitHub 更新"},
                ],
                "changes": {"added_count": 0, "removed_count": 0, "changed_count": 1},
            }

        monkeypatch.setattr(service, "sync_catalog", fake_sync)
        page.sync_source_combo.setCurrentIndex(page.sync_source_combo.findData("github"))
        page.force_check.setChecked(False)
        page.sync_now()
        wait_until(qapp, lambda: len(sync_calls) == 1 and page.loaded and not page._syncing)
        assert sync_calls[0] == {"force": False, "source": "github"}
        out = page.log_edit.toPlainText()
        assert "来源类型：GitHub" in out
        assert "使用回退源：是" in out
        assert "尝试来源：supabase, github" in out
        assert "变更摘要：新增 0 · 下架 0 · 变更 1" in out
        assert "- supabase: [error] 401" in out

        page.sync_source_combo.setCurrentIndex(page.sync_source_combo.findData("auto"))
        page.sync_now()
        wait_until(qapp, lambda: len(sync_calls) == 2 and not page._syncing)
        assert sync_calls[1] == {"force": False}

        # format_test_result / format_result static helpers remain usable on partial dicts.
        assert "结果" in page.format_test_result({"source": "auto", "message": "未配置"})
        assert "远端版本：v12" in page.format_result({"remote_version": 12, "cache_removed": True})
    finally:
        window.close()
        qapp.processEvents()


def test_sync_page_app_update_actions(qapp: QApplication, service, monkeypatch) -> None:
    window = make_window(qapp, service)
    try:
        window.navigate("sync")
        page = window.pages["sync"]
        wait_until(qapp, lambda: page.loaded and page.update_status is not None)
        assert "尚未检查" in page.update_headline.text()

        sha = "c" * 64
        report = {
            "checked_at": "2026-12-20T00:00:00Z",
            "current_version": "0.11.3",
            "update_available": True,
            "latest": {
                "version": "9.9.9",
                "source": "github",
                "source_label": "GitHub Releases",
                "notes": "新版本说明：双源目录 + 软件自更新",
                "published_at": "2026-12-20T01:00:00Z",
                "size_bytes": 2048,
                "sha256": sha,
                "sha256_provided": True,
                "asset_name": "LocalAIHub.exe",
                "download_url": "https://github.com/o/r/releases/download/v9.9.9/LocalAIHub.exe",
                "release_url": "https://github.com/o/r/releases/tag/v9.9.9",
                "downloadable": True,
                "comparison": "newer",
                "update_available": True,
            },
            "best_version": "9.9.9",
            "message": "发现新版本 v9.9.9（来源：GitHub Releases，当前 v0.11.3）",
            "sources": [
                {
                    "source": "supabase",
                    "label": "Supabase app_release",
                    "status": "not_configured",
                    "message": "未配置",
                },
                {"source": "github", "label": "GitHub Releases", "status": "ok", "message": "最新版本 v9.9.9"},
            ],
            "errors": [],
            "config_error": None,
        }
        checks: list[int] = []
        monkeypatch.setattr(service, "check_app_update", lambda: checks.append(1) or report)
        page.check_app_update()
        wait_until(qapp, lambda: checks and page.update_status == report and not page._checking_update)
        assert "9.9.9" in page.update_headline.text()
        assert page.update_badge.text() == "可更新"
        assert "新版本说明" in page.update_notes_edit.toPlainText()
        joined = "\n".join(w.text() for w in page.update_status_wrap.findChildren(QLabel))
        assert "最新可用版本" in joined and "GitHub Releases" in joined
        assert "发布时间" in joined and "2026-12-20T01:00:00Z" in joined
        assert "下载大小" in joined and "0.00 MB" in joined or "2048 B" in joined
        assert "SHA-256 校验状态" in joined and "已提供" in joined
        assert "GitHub Releases：[ok]" in joined
        assert not window.update_banner.isHidden()
        assert "9.9.9" in window.update_banner_label.text()
        assert page.open_release_btn.isEnabled() is True

        # Download → record persisted → status reflects verified download.
        download_record = {
            "status": "downloaded",
            "ok": True,
            "path": "C:/data/updates/LocalAIHub.exe",
            "filename": "LocalAIHub.exe",
            "version": "9.9.9",
            "size_bytes": 2048,
            "sha256": sha,
            "expected_sha256": sha,
            "sha256_status": "verified",
            "verified": True,
            "message": "更新包已下载并通过 SHA-256 校验：C:/data/updates/LocalAIHub.exe",
        }
        downloads: list[int] = []
        monkeypatch.setattr(service, "download_app_update", lambda: downloads.append(1) or download_record)
        status_after_download = {
            "current_version": "0.11.3",
            "checked": True,
            "checked_at": report["checked_at"],
            "update_available": True,
            "latest": report["latest"],
            "best_version": "9.9.9",
            "message": report["message"],
            "sources": report["sources"],
            "errors": [],
            "last_download": download_record,
            "install_plan": {
                "mode": "manual",
                "can_self_install": False,
                "reason": "当前为源码运行，无法自动替换；请手动替换或使用打包版",
                "updates_dir": "C:/data/updates",
                "downloaded_path": "C:/data/updates/LocalAIHub.exe",
                "downloaded_exists": True,
                "instructions": ["1. 退出正在运行的 Local AI Hub"],
            },
        }
        monkeypatch.setattr(service, "app_update_status", lambda: status_after_download)
        page.download_app_update()
        wait_until(
            qapp,
            lambda: (
                downloads
                and "已下载" in page.update_log_edit.toPlainText()
                and page.update_status is status_after_download
            ),
        )
        log = page.update_log_edit.toPlainText()
        assert "LocalAIHub.exe" in log and sha in log
        joined = "\n".join(w.text() for w in page.update_status_wrap.findChildren(QLabel))
        assert "已下载更新包" in joined and "已校验通过" in joined
        assert "手动替换" in joined or "源码运行" in joined

        # Download failure → actionable log, current version untouched.
        monkeypatch.setattr(
            service,
            "download_app_update",
            lambda: (_ for _ in ()).throw(RuntimeError("更新包 SHA-256 校验失败")),
        )
        page.download_app_update()
        wait_until(qapp, lambda: not page._downloading_update and "校验失败" in page.update_log_edit.toPlainText())
        assert "当前版本未受影响" in page.update_log_edit.toPlainText()

        # Open release page / save location use the external opener.
        from local_ai_hub.desktop.pages import sync as sync_page_module

        opened: list[str] = []
        monkeypatch.setattr(page, "_open_external", lambda url: opened.append(str(url)) or True)
        monkeypatch.setattr(sync_page_module, "open_local_path", lambda target: opened.append(str(target)) or True)
        page.open_release_page()
        assert opened[-1] == "https://github.com/o/r/releases/tag/v9.9.9"
        page.open_update_dir()
        assert "LocalAIHub.exe" in opened[-1] or "updates" in opened[-1]

        # Install: requires confirmation; verified download doesn't need allow_unverified.
        installs: list[dict] = []
        confirmations: list[tuple] = []
        monkeypatch.setattr(window, "confirm", lambda *a, **k: confirmations.append(a) or True)
        monkeypatch.setattr(
            service,
            "install_app_update",
            lambda **kwargs: (
                installs.append(kwargs)
                or {
                    "status": "scheduled",
                    "ok": True,
                    "message": "已安排安装并重启",
                    "script_path": "C:/data/updates/apply_update.bat",
                    "target_exe": "C:/app/LocalAIHub.exe",
                    "backup_path": "C:/app/LocalAIHub.exe.bak",
                }
            ),
        )
        page.install_update()
        wait_until(qapp, lambda: installs and "apply_update.bat" in page.update_log_edit.toPlainText())
        assert len(confirmations) == 1
        assert installs[-1] == {"confirm": True, "allow_unverified": False, "launch": True}

        # User declines confirmation → nothing scheduled.
        monkeypatch.setattr(window, "confirm", lambda *a, **k: False)
        page.install_update()
        qapp.processEvents()
        assert len(installs) == 1

        # Unverified download → second confirmation and allow_unverified=True.
        unverified = dict(download_record, verified=False, expected_sha256="", sha256_status="missing")
        page.apply_update_status(dict(status_after_download, last_download=unverified))
        confirmations.clear()
        monkeypatch.setattr(window, "confirm", lambda *a, **k: confirmations.append(a) or True)
        page.install_update()
        wait_until(qapp, lambda: len(installs) == 2)
        assert len(confirmations) == 2
        assert installs[-1]["allow_unverified"] is True

        # No downloaded package yet → friendly notice, no confirm dialog.
        page.apply_update_status({"current_version": "0.11.3", "checked": True, "last_download": None, "latest": None})
        notices: list[str] = []
        monkeypatch.setattr(page, "notify", lambda msg, tone="info", ms=2800: notices.append(msg))
        page.install_update()
        assert any("尚未下载更新包" in m for m in notices)

        # Install error path surfaces message without crashing.
        page.apply_update_status(status_after_download)
        monkeypatch.setattr(window, "confirm", lambda *a, **k: True)
        monkeypatch.setattr(
            service,
            "install_app_update",
            lambda **kwargs: (_ for _ in ()).throw(RuntimeError("更新包 SHA-256 与预期不一致")),
        )
        page.install_update()
        wait_until(qapp, lambda: "与预期不一致" in page.update_log_edit.toPlainText())
        assert "当前版本未受影响" in page.update_log_edit.toPlainText()
    finally:
        window.close()
        qapp.processEvents()


def test_update_banner_scrolls_to_card_and_quick_updates(qapp: QApplication, service, monkeypatch) -> None:
    latest = {
        "version": "9.9.9",
        "source": "supabase",
        "source_label": "Supabase app_release",
        "notes": "quick update notes",
        "release_url": "https://github.com/o/r/releases/tag/v9.9.9",
        "download_url": "https://github.com/o/r/releases/download/v9.9.9/LocalAIHub.exe",
        "asset_name": "LocalAIHub.exe",
        "downloadable": True,
        "sha256_provided": True,
        "size_bytes": 2048,
    }
    report = {
        "checked_at": "2026-12-20T00:00:00Z",
        "current_version": "0.11.3",
        "update_available": True,
        "latest": latest,
        "best_version": "9.9.9",
        "outcome": "update_available",
        "message": "发现新版本 v9.9.9",
        "sources": [{"source": "supabase", "label": "Supabase app_release", "status": "ok", "message": "v9.9.9"}],
        "errors": [],
    }
    downloads: list[int] = []

    def fake_download() -> dict:
        downloads.append(1)
        return {
            "status": "downloaded",
            "ok": True,
            "path": "C:/data/updates/LocalAIHub.exe",
            "filename": "LocalAIHub.exe",
            "version": "9.9.9",
            "size_bytes": 2048,
            "sha256": "a" * 64,
            "expected_sha256": "a" * 64,
            "sha256_status": "verified",
            "verified": True,
            "message": "更新包已下载并通过 SHA-256 校验",
        }

    monkeypatch.setattr(service, "download_app_update", fake_download)
    monkeypatch.setattr(service, "app_update_status", lambda: {**report, "last_download": None, "install_plan": {}})
    window = make_window(qapp, service)
    try:
        window.resize(1100, 700)
        window.show()
        qapp.processEvents()
        window.set_update_banner(report)
        assert not window.update_banner_now_btn.isHidden()

        window.navigate("sync")
        wait_until(qapp, lambda: "sync" in window.pages and window.pages["sync"].loaded)
        page = window.pages["sync"]
        page.update_status = report
        page.apply_update_status(report)

        # “查看更新” must actually bring the software-update card into view.
        page.scroll_area.verticalScrollBar().setValue(0)
        window.update_banner_btn.click()
        wait_until(qapp, lambda: window.current_key == "sync" and page.scroll_area.verticalScrollBar().value() > 0)

        # “立即更新” on the banner starts the download right away.
        page.scroll_area.verticalScrollBar().setValue(0)
        window.update_banner_now_btn.click()
        wait_until(qapp, lambda: downloads and not page._downloading_update)
        assert window.current_key == "sync"
        assert "已下载" in page.update_log_edit.toPlainText()
    finally:
        window.close()
        qapp.processEvents()


def test_main_window_update_banner_and_startup_check(qapp: QApplication, service, monkeypatch) -> None:
    report = {
        "checked_at": "2026-12-20T00:00:00Z",
        "current_version": "0.11.3",
        "update_available": True,
        "latest": {
            "version": "9.9.9",
            "source": "supabase",
            "source_label": "Supabase app_release",
            "notes": "banner notes",
            "release_url": "https://github.com/o/r/releases/tag/v9.9.9",
            "sha256_provided": True,
        },
        "best_version": "9.9.9",
        "message": "发现新版本 v9.9.9（来源：Supabase app_release，当前 v0.11.3）",
        "sources": [{"source": "supabase", "label": "Supabase app_release", "status": "ok", "message": "v9.9.9"}],
        "errors": [],
    }
    calls: list[int] = []
    monkeypatch.setattr(service, "check_app_update", lambda: calls.append(1) or report)
    window = make_window(qapp, service)
    try:
        # The real desktop entrypoint calls start_startup_refresh() after showing the window.
        window.start_startup_refresh(delay_ms=10)
        # Startup check runs in the background (non-blocking) and shows the banner.
        wait_until(qapp, lambda: calls and not window.update_banner.isHidden())
        assert "9.9.9" in window.update_banner_label.text()
        assert window.current_key == "workbench"  # startup lands on the workbench

        # Clicking the banner jumps to the online-update page.
        window.update_banner_btn.click()
        wait_until(qapp, lambda: window.current_key == "sync")
        page = window.pages["sync"]
        wait_until(qapp, lambda: page.loaded)

        # Dismiss hides the banner and later reports do not re-show it.
        window._dismiss_update_banner()
        assert window.update_banner.isHidden()
        window.set_update_banner(report)
        assert window.update_banner.isHidden()

        # A newer report after an explicit check re-enables the banner.
        window._update_banner_ignored = False
        window.set_update_banner(report)
        assert not window.update_banner.isHidden()
        window.set_update_banner({"update_available": False, "latest": None})
        assert window.update_banner.isHidden()

        # Failing check must stay silent and never crash or block the window.
        window._update_check_running = False
        monkeypatch.setattr(
            service,
            "check_app_update",
            lambda: (_ for _ in ()).throw(RuntimeError("network down")),
        )
        window.check_for_updates_async(notify=False)
        wait_until(qapp, lambda: not window._update_check_running)
        assert window.update_banner.isHidden()
        assert window.isVisible()

        # An explicit check with notify=True reports via the sync page.
        monkeypatch.setattr(service, "check_app_update", lambda: report)
        window._update_check_running = False
        window.check_for_updates_async(notify=True)
        wait_until(qapp, lambda: not window._update_check_running and not window.update_banner.isHidden())

        # Without a newer release the banner stays hidden.
        window._update_banner_ignored = False
        window.set_update_banner({"update_available": False, "latest": {"version": "0.0.1"}, "message": "已是最新版本"})
        assert window.update_banner.isHidden()
    finally:
        window.close()
        qapp.processEvents()


def test_startup_refresh_never_restarts_loading_page(qapp: QApplication, service) -> None:
    """Background startup sync must not interrupt a just-opened page's first load."""

    window = make_window(qapp, service)
    try:
        calls: list[bool] = []

        class _DummyPage:
            _loaded = False

            def reload(self, quiet: bool = True) -> None:
                calls.append(quiet)

        original = window.pages.get("drama")
        window.current_key = "drama"
        window.pages["drama"] = _DummyPage()  # type: ignore[assignment]
        try:
            window._quiet_refresh_current_after_startup()
            assert calls == []

            window.pages["drama"]._loaded = True  # type: ignore[attr-defined]
            window._quiet_refresh_current_after_startup()
            assert calls == [True]
        finally:
            if original is None:
                window.pages.pop("drama", None)
            else:
                window.pages["drama"] = original
    finally:
        window.close()
        qapp.processEvents()


def test_clear_layout_hides_widgets_before_detaching(qapp: QApplication) -> None:
    host = QWidget()
    layout = QVBoxLayout(host)
    child = QWidget()
    layout.addWidget(child)
    host.show()
    qapp.processEvents()
    try:
        assert child.isVisible()
        clear_layout(layout)
        # Detaching a visible widget via setParent(None) would turn it into a
        # visible top-level window until deleteLater() runs (a stray window flash).
        assert not child.isVisible()
        assert child.parent() is None
    finally:
        host.close()
        qapp.processEvents()


def test_first_page_visits_do_not_open_stray_top_level_windows(qapp: QApplication, service) -> None:
    window = make_window(qapp, service)
    seen: list[str] = []

    class _StrayWindowSpy(QObject):
        def eventFilter(self, obj, event):  # noqa: N802
            if (
                event.type() == QEvent.Type.Show
                and isinstance(obj, QWidget)
                and obj.isWindow()
                and type(obj).__name__ != "MainWindow"
                and not isinstance(obj, (QDialog, QMenu))
                and obj.windowType() in (Qt.WindowType.Widget, Qt.WindowType.Window)
            ):
                seen.append(type(obj).__name__)
            return False

    spy = _StrayWindowSpy()
    qapp.installEventFilter(spy)
    try:
        for key in ("community", "catalog", "feedback", "runtime_settings"):
            window.navigate(key)
            page = window.pages[key]
            wait_until(
                qapp,
                lambda p=page: bool(getattr(p, "loaded", False) or getattr(p, "_loaded", False)),
            )
            # Allow deferred layout/animations and async re-renders (clear_layout) to run.
            for _ in range(20):
                qapp.processEvents()
                time.sleep(0.01)
        assert seen == []
    finally:
        qapp.removeEventFilter(spy)
        window.close()
        qapp.processEvents()


def test_settings_check_update_entry(qapp: QApplication, service, monkeypatch) -> None:
    window = make_window(qapp, service)
    try:
        window.navigate("settings")
        page = window.pages["settings"]
        wait_until(qapp, lambda: page.loaded and page.env is not None)
        assert hasattr(page, "update_check_btn")
        assert hasattr(page, "update_state_label")
        assert "尚未检查" in page.update_state_label.text()

        report = {
            "checked_at": "2026-12-20T00:00:00Z",
            "current_version": "0.11.3",
            "update_available": True,
            "latest": {"version": "9.9.9", "source": "github", "source_label": "GitHub Releases"},
            "message": "发现新版本 v9.9.9（来源：GitHub Releases，当前 v0.11.3）",
            "sources": [],
            "errors": [],
        }
        calls: list[int] = []
        monkeypatch.setattr(service, "check_app_update", lambda: calls.append(1) or report)
        saved_status = {
            "current_version": "0.11.3",
            "checked": True,
            "checked_at": report["checked_at"],
            "update_available": True,
            "latest": report["latest"],
            "best_version": "9.9.9",
            "message": report["message"],
            "sources": [],
            "errors": [],
            "last_download": None,
            "install_plan": {},
        }
        monkeypatch.setattr(service, "app_update_status", lambda: saved_status)
        page.check_app_update()
        wait_until(qapp, lambda: calls and "9.9.9" in page.update_state_label.text())
        assert "GitHub Releases" in page.update_state_label.text()
        assert not window.update_banner.isHidden()
        assert window.update_banner_btn.text() == "查看更新"

        # The "go to online updates" button navigates to the sync page.
        nav_buttons = [b for b in page.findChildren(QPushButton) if "在线更新" in b.text()]
        assert nav_buttons
        nav_buttons[0].click()
        wait_until(qapp, lambda: window.current_key == "sync")
        sync_page = window.pages["sync"]
        wait_until(qapp, lambda: sync_page.loaded)
        assert "9.9.9" in sync_page.update_headline.text()

        # Failure path updates the label and keeps the banner hidden.
        window.navigate("settings")
        qapp.processEvents()
        fail_report = {
            "checked_at": "2026-12-20T00:01:00Z",
            "current_version": "0.11.3",
            "update_available": False,
            "latest": None,
            "message": "检查软件更新失败：Supabase app_release：HTTP 401",
            "sources": [],
            "errors": ["Supabase app_release：HTTP 401"],
        }
        monkeypatch.setattr(service, "check_app_update", lambda: fail_report)
        page._checking_update = False
        page.check_app_update()
        wait_until(qapp, lambda: "失败" in page.update_state_label.text())
        assert window.update_banner.isHidden()
    finally:
        window.close()
        qapp.processEvents()


def test_settings_export_environment_and_actions(qapp: QApplication, service, tmp_path: Path, monkeypatch) -> None:
    window = make_window(qapp, service)
    try:
        window.navigate("settings")
        page = window.pages["settings"]
        wait_until(qapp, lambda: page.loaded and page.env is not None)
        assert page.env_meta.text()

        page.render_env(
            {
                "tools": [
                    {
                        "id": "python",
                        "name": "Python",
                        "status": "ready",
                        "version": "3.13",
                        "path": "C:/Python/python.exe",
                    },
                    {
                        "id": "docker",
                        "name": "Docker",
                        "status": "missing",
                        "hint": "install docker",
                        "path": "C:/docker.exe",
                    },
                    {"id": "git", "name": "Git", "status": "unknown"},
                ],
                "checked_at": "2026-12-18T00:00:00Z",
                "ready_count": 1,
            }
        )
        assert "1/3" in page.env_meta.text()
        page.render_env({"tools": [], "checked_at": "2026-12-18T00:00:00Z"})

        target = tmp_path / "plan-redacted.json"
        page.export_to(target, redact=True)
        wait_until(qapp, lambda: target.is_file() and "已导出" in page.export_status.text())
        exported = json.loads(target.read_text(encoding="utf-8"))
        assert isinstance(exported, dict)

        full_target = tmp_path / "plan-full.json"
        page.export_to(full_target, redact=False)
        wait_until(qapp, lambda: full_target.is_file() and "完整" in page.export_status.text())

        opened: list[str] = []
        monkeypatch.setattr(
            "local_ai_hub.desktop.pages.settings.QDesktopServices.openUrl",
            lambda url: opened.append(url.toLocalFile()) or True,
        )
        page._open_path(target)
        assert opened and Path(opened[-1]) == target
        page._open_path(tmp_path / "missing" / "deep.txt")

        page.copy_redacted_json()
        wait_until(qapp, lambda: "已复制脱敏 JSON" in page.export_status.text())
        assert QApplication.clipboard().text().lstrip().startswith("{")

        page._copy_github()
        qapp.processEvents()
        assert "github.com" in QApplication.clipboard().text()

        dialog_target = tmp_path / "plan-dialog.json"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(dialog_target), "JSON"))
        page.export_dialog(redact=True)
        wait_until(qapp, lambda: dialog_target.is_file())
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: ("", ""))
        page.export_dialog(redact=True)

        # Failure paths update status without throwing.
        monkeypatch.setattr(service, "write_plan", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
        bad_target = tmp_path / "bad.json"
        page.export_to(bad_target, redact=True)
        wait_until(qapp, lambda: "导出失败" in page.export_status.text())

        monkeypatch.setattr(
            service,
            "environment",
            lambda refresh=False: (_ for _ in ()).throw(RuntimeError("probe fail")),
        )
        page.load_environment(refresh=True)
        wait_until(qapp, lambda: page.env_meta.text() == "探测失败")
        labels = [w.text() for w in page.env_wrap.findChildren(type(page.export_status))]
        assert any("probe fail" in text for text in labels)
    finally:
        window.close()
        qapp.processEvents()


def test_widgets_helpers_and_layout(qapp: QApplication) -> None:
    brand = BrandMark(40)
    assert brand.width() == 40

    for name in (
        "overview",
        "layers",
        "catalog",
        "scan",
        "sync",
        "settings",
        "refresh",
        "folder",
        "copy",
        "external",
        "export",
        "bolt",
        "up",
        "search",
        "x",
    ):
        icon = make_icon(name, COLORS["accent"], 18)
        assert not icon.isNull()

    progress = ProgressBar(55, "cyan")
    assert progress.value() == 55
    progress.set_value("bad")
    assert progress.value() == 0
    progress.set_value(150, "lime")
    assert progress.value() == 100

    ring = RingMeter("显存", "—", "note", 0.0, COLORS["cyan"])
    ring.set_data("42%", "已用", 42.0, label="显存", color=COLORS["accent"])
    assert ring._value_text == "42%"
    assert ring._percent == 42.0
    ring.grab()

    b: Badge = badge("alpha", "green")
    b.set_state("beta", "amber")
    assert b.text() == "beta"

    card = Card(margins=(1, 2, 3, 4), spacing=5)
    card.box.addWidget(label("card", "h2"))
    assert card.box.count() == 1

    flow_host = QWidget()
    flow = FlowLayout(flow_host)
    flow.addWidget(make_button("A"))
    flow.addWidget(make_button("B"))
    flow_host.resize(200, 80)
    flow.heightForWidth(200)

    toggle = ToggleSwitch(False)
    events: list[bool] = []
    toggle.toggled.connect(events.append)
    toggle.setChecked(True, emit=True)
    assert toggle.isChecked() is True
    assert events == [True]
    toggle.setChecked(True, emit=True)
    assert events == [True]

    host = QWidget()
    lay = QVBoxLayout(host)
    nested = QVBoxLayout()
    nested.addWidget(label("nested"))
    lay.addWidget(label("plain"))
    lay.addLayout(nested)
    assert lay.count() == 2
    clear_layout(lay)
    assert lay.count() == 0

    assert fmt_gb(None) == "—"
    assert "GB" in fmt_gb(2.5, 2)
    assert fmt_num(1234567)
    assert fmt_time(None) == "—"
    assert fit_meta({"fit": "ideal"})[0]
    assert fit_meta({"fit": "unknown-fit"})[0]
    assert fit_meta(None)[0]
    assert category_label("text")
    assert category_label(None)
    assert runtime_label("ollama")
    assert runtime_label("unknown")
    assert chips(["a", "b"], "gray").layout() is not None
    assert label("hello", "mono").text() == "hello"
    # Icon-only buttons expose an explicit accessible name for screen readers.
    assert make_button("", icon_name="refresh").accessibleName() == "刷新"
    assert make_button("保存").accessibleName() == "保存"

    copy_to_clipboard("clipboard-test")
    qapp.processEvents()
    assert QApplication.clipboard().text() == "clipboard-test"

    # A disabled toggle ignores clicks without crashing.
    disabled = ToggleSwitch(False)
    disabled.setEnabled(False)
    from PySide6.QtTest import QTest

    QTest.mouseClick(disabled, Qt.MouseButton.LeftButton, pos=QPoint(10, 10))
    assert disabled.isChecked() is False


def test_worker_success_error_and_format(qapp: QApplication) -> None:
    ok_events: list[object] = []

    def on_ok(value):
        ok_events.append(("ok", value))

    def on_done():
        ok_events.append("done")

    run_task(lambda: 42, on_ok=on_ok, on_done=on_done)
    wait_until(qapp, lambda: ok_events == [("ok", 42), "done"])

    err_events: list[object] = []
    run_task(
        lambda: (_ for _ in ()).throw(ValueError("boom")),
        on_err=lambda msg: err_events.append(("err", msg)),
        on_done=lambda: err_events.append("done"),
    )
    wait_until(qapp, lambda: err_events == [("err", "boom"), "done"])

    assert "ValueError: boom" in format_exc(ValueError("boom"))


def test_format_error_for_user_classifies_common_errors() -> None:
    summary, suggestion = format_error_for_user(TimeoutError("timed out"))
    assert summary == "请求超时" and suggestion

    summary, _ = format_error_for_user(PermissionError("denied"))
    assert summary == "权限不足"

    summary, _ = format_error_for_user(FileNotFoundError("missing"))
    assert summary == "文件不存在或已被移动"

    summary, _ = format_error_for_user(ConnectionRefusedError("refused"))
    assert summary == "网络连接失败"

    summary, suggestion = format_error_for_user(json.JSONDecodeError("bad", "doc", 0))
    assert summary == "返回数据解析失败" and suggestion

    # Unclassified errors keep the original short reason for compatibility.
    summary, suggestion = format_error_for_user(ValueError("boom"))
    assert summary == "boom" and suggestion


def test_set_button_busy_disables_and_restores_text(qapp: QApplication) -> None:
    btn = make_button("保存")
    BasePage.set_button_busy(btn, True, "保存中…")
    assert not btn.isEnabled()
    assert btn.text() == "保存中…"
    BasePage.set_button_busy(btn, False)
    assert btn.isEnabled()
    assert btn.text() == "保存"


def test_settings_about_card_dynamic_version_and_doc_links(qapp: QApplication, service, monkeypatch) -> None:
    window = make_window(qapp, service)
    try:
        window.navigate("settings")
        page = window.pages["settings"]
        wait_until(qapp, lambda: page.loaded and page.env is not None)

        labels = [w.text() for w in page.findChildren(QLabel)]
        joined = "\n".join(labels)
        assert "v0.3.7" not in joined
        assert "不启动 Web 服务、不监听端口" not in joined
        assert "127.0.0.1:8765" in joined
        # Catalog version is read dynamically from the service, not hardcoded.
        catalog_version = str(getattr(getattr(service, "catalog", None), "version", "") or "")
        if catalog_version:
            assert f"模型目录 v{catalog_version}" in joined

        buttons = {b.text(): b for b in page.findChildren(QPushButton)}
        assert "打开用户手册" in buttons
        assert "故障排查" in buttons
        assert "问题与建议" in buttons
        assert "重新打开新手引导" in buttons

        opened: list[str] = []
        monkeypatch.setattr(
            "local_ai_hub.desktop.pages.settings.QDesktopServices.openUrl",
            lambda url: opened.append(url.toString()) or True,
        )
        page._open_doc("USER_GUIDE.md")
        page._open_doc("USAGE.md")
        assert len(opened) == 2
        # Local checkout opens the file; frozen build falls back to the GitHub blob URL.
        for url in opened:
            assert url.startswith("file:") or "github.com" in url
    finally:
        window.close()
        qapp.processEvents()


def test_workbench_marks_video_type_as_later_release(qapp: QApplication, service, monkeypatch) -> None:
    window = make_window(qapp, service)
    try:
        window.lifecycle.settings.set_mode("complex")
        monkeypatch.setattr(
            window.lifecycle.workbench,
            "list_models",
            lambda: [
                {
                    "uid": "demo-video",
                    "model_id": "demo-video",
                    "name": "Demo Video",
                    "category": "video",
                    "source": "managed",
                    "runtime": "comfyui",
                    "status": "running",
                    "supported": True,
                    "workbench_type": "video",
                    "reason": "",
                }
            ],
        )
        window.navigate("workbench")
        page = window.pages["workbench"]
        wait_until(qapp, lambda: page._loaded and page._models)

        labels = [w.text() for w in page.findChildren(QLabel)]
        assert any("后续版本开放" in t for t in labels)
    finally:
        window.close()
        qapp.processEvents()


def test_provider_upscale_label_is_plain_language() -> None:
    from local_ai_hub.drama.providers import PROVIDER_HINTS, PROVIDER_LABELS

    assert "超分" in PROVIDER_LABELS["upscale"]
    assert "SeedVR2" in PROVIDER_HINTS["upscale"]
    assert "推理器" not in PROVIDER_LABELS["upscale"]
    assert "模板包" not in PROVIDER_HINTS["image"]


def test_desktop_entry_version_and_smoke_subprocess(tmp_path: Path) -> None:
    from local_ai_hub import desktop_app

    assert desktop_app.main(["--version"]) == 0
    parsed = desktop_app._parse_args(["--data-dir", str(tmp_path), "--smoke-test"])
    assert parsed.data_dir == str(tmp_path)
    assert parsed.smoke_test is True

    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["LAH_DISABLE_NETWORK"] = "1"
    result = subprocess.run(
        [sys.executable, "-m", "local_ai_hub.desktop_app", "--smoke-test", "--data-dir", str(tmp_path / "smoke")],
        env=env,
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr


def test_lifecycle_pages_mode_skill_mcp_and_deploy(qapp: QApplication, service) -> None:
    window = make_window(qapp, service)
    try:
        assert window.lifecycle is not None
        assert window.lifecycle.paths.data_dir == service.paths.data_dir / "lifecycle"

        # Restored skill subsystem is wired to the UI/UX Pro Max skill and passes integrity checks.
        skills = window.lifecycle.skills.list_skills()
        assert any(s["id"] == "ui-ux-pro-max" and s["available"] for s in skills)
        assert window.lifecycle.skills.verify("ui-ux-pro-max")["ok"] is True

        # Restored pages can be opened and expose MCP stdio configuration.
        window.navigate("mcp")
        mcp_page = window.pages["mcp"]
        wait_until(qapp, lambda: mcp_page._loaded)
        cfg = mcp_page._stdio_config()
        assert "--mcp-stdio" in cfg["args"]
        assert str(service.paths.data_dir) in cfg["args"]

        # Dual-mode quick switch persists through lifecycle settings without restarting.
        window._quick_mode("complex")
        wait_until(
            qapp,
            lambda: (
                window._mode == "complex"
                and not window._mode_busy
                and window.lifecycle.settings.get()["mode"] == "complex"
            ),
        )
        assert window.mode_label.text() == "专业模式"
        window._quick_mode("simple")
        wait_until(
            qapp,
            lambda: (
                window._mode == "simple"
                and not window._mode_busy
                and window.lifecycle.settings.get()["mode"] == "simple"
            ),
        )

        # One-click confirmation submits a deployment through the lifecycle engine and navigates to deploy center.
        submitted: list[tuple[str, str | None]] = []

        def fake_submit(model_id: str, runtime: str | None = None, options=None):
            submitted.append((model_id, runtime))
            return {"id": "dep-test"}

        window.lifecycle.engine.submit = fake_submit
        window.confirm = lambda *a, **k: True
        window.confirm_deploy("qwen3-0.6b")
        wait_until(qapp, lambda: submitted and window.current_key == "deploy")
        assert submitted == [("qwen3-0.6b", None)]
        assert "dep-test" in window._toast.text()
    finally:
        window.close()
        qapp.processEvents()


def test_model_plaza_source_filter_and_community_deploy(qapp: QApplication, service) -> None:
    window = make_window(qapp, service)
    try:
        # Existing assertions cover the complex-mode professional filter toolbar.
        window.lifecycle.settings.set_mode("complex")
        window.navigate("model_plaza")
        page = window.pages["model_plaza"]
        wait_until(qapp, lambda: page._loaded)
        assert page.source_combo.findData("community") >= 0
        assert page.pick_combo.findData(True) >= 0
        page.source_combo.setCurrentIndex(page.source_combo.findData("community"))
        wait_until(qapp, lambda: page.count_label.text().startswith("共 12 个模型"))
        assert page._source == "community"
        page.pick_combo.setCurrentIndex(page.pick_combo.findData(True))
        wait_until(qapp, lambda: page.count_label.text().startswith("共 6 个口碑精选"))
        assert page._pick_only is True
        page.pick_combo.setCurrentIndex(page.pick_combo.findData(False))
        wait_until(qapp, lambda: page.count_label.text().startswith("共 12 个模型"))

        submitted: list[tuple[str, str | None]] = []
        dialogs: list[str] = []

        def fake_submit(model_id: str, runtime: str | None = None, options=None):
            submitted.append((model_id, runtime))
            return {"id": "dep-community"}

        def fake_confirm(title: str, text: str, ok_text: str = "确认", **kwargs) -> bool:
            dialogs.append(text)
            return True

        window.lifecycle.engine.submit = fake_submit
        window.confirm = fake_confirm
        window.confirm_deploy("qwen3-8b-abliterated")
        wait_until(qapp, lambda: submitted and window.current_key == "deploy")
        assert submitted == [("qwen3-8b-abliterated", None)]
        assert dialogs and "模型来源：社区无审查模型" in dialogs[0]
        assert "社区无审查" in dialogs[0]
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_community_hub_dialog_detail_links_and_hf_mirror_setting(qapp: QApplication, service) -> None:
    from local_ai_hub.desktop.dialogs import CommunityHubDialog, ModelDetailDialog

    window = make_window(qapp, service)
    try:
        window.lifecycle.settings.set_mode("complex")
        window.navigate("model_plaza")
        page = window.pages["model_plaza"]
        wait_until(qapp, lambda: page._loaded)
        assert len(page._platforms) == 11
        assert "11" in page.community_btn.text()

        hub = CommunityHubDialog(page._platforms, parent=page)
        hub_texts = [lbl.text() for lbl in hub.findChildren(QLabel)]
        assert any("国家超算互联网 AI 社区" in t for t in hub_texts)
        assert any("魔乐社区" in t for t in hub_texts)
        assert any("模力方舟" in t for t in hub_texts)
        assert any("HF-Mirror" in t for t in hub_texts)
        hub.close()
        hub.deleteLater()

        payload = window.lifecycle.catalog_payload(category="text")
        qwen9 = next(m for m in payload["models"] if m["id"] == "qwen3.5-9b")
        detail = ModelDetailDialog(window.lifecycle, qwen9, parent=page)
        detail_texts = [lbl.text() for lbl in detail.findChildren(QLabel)]
        assert any("社区与镜像" in t for t in detail_texts)
        assert any("modelscope.cn/models/Qwen/Qwen3.5-9B" in t for t in detail_texts)
        assert any("ai.atomgit.com/hf_mirrors/Qwen/Qwen3.5-9B" in t for t in detail_texts)
        detail.close()
        detail.deleteLater()

        window.navigate("runtime_settings")
        settings_page = window.pages["runtime_settings"]
        wait_until(qapp, lambda: settings_page._loaded)
        hf_combo = next(
            combo for combo in settings_page.findChildren(QComboBox) if combo.findData("https://hf-mirror.com") >= 0
        )
        hf_combo.setCurrentIndex(hf_combo.findData("https://hf-mirror.com"))
        settings_page._save_deploy("", 18000, True, str(hf_combo.currentData()))
        wait_until(
            qapp,
            lambda: window.lifecycle.settings.get()["deploy"]["hf_endpoint"] == "https://hf-mirror.com",
        )
        assert window.lifecycle.settings.get()["deploy"]["hf_endpoint"] == "https://hf-mirror.com"
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_workbench_comfyui_comic_entry(qapp: QApplication, service, monkeypatch) -> None:
    window = make_window(qapp, service)
    try:
        # Existing assertions cover the complex-mode ComfyUI card and advanced flow.
        window.lifecycle.settings.set_mode("complex")
        lifecycle = window.lifecycle
        assert lifecycle is not None
        status = {
            "available": True,
            "installed": True,
            "running": False,
            "root": r"D:\ComfyUI\ComfyUI_windows_portable\ComfyUI",
            "port": 8188,
            "endpoint": "http://127.0.0.1:8188",
            "url": "http://127.0.0.1:8188",
            "configured_dir": "",
            "configured_missing": False,
            "workflows_dir": r"D:\ComfyUI\ComfyUI_windows_portable\ComfyUI\user\default\workflows",
            "workflow_count": 4,
            "workflows": ["sun/favorite/a.json"],
            "autostart": True,
            "python": r"D:\ComfyUI\ComfyUI_windows_portable\python_embeded\python.exe",
            "log_path": "comfyui-8188.log",
        }
        monkeypatch.setattr(lifecycle.workbench, "comfyui_status", lambda: dict(status))
        monkeypatch.setattr(
            lifecycle.workbench,
            "enter_comfyui",
            lambda wait_seconds=None: dict(status, running=True, started=True, pid=4321),
        )
        opened: list[str] = []
        monkeypatch.setattr(
            "local_ai_hub.desktop.pages.workbench.QDesktopServices.openUrl",
            lambda url: opened.append(url.toString()) or True,
        )

        window.navigate("workbench")
        page = window.pages["workbench"]
        wait_until(qapp, lambda: page._loaded and page._comfy_badge is not None)
        assert page._comfy["installed"] is True
        assert "已安装 · 未启动" in page._comfy_badge.text()
        assert "4 个漫剧工作流" in page._comfy_detail.text()
        assert page._comfy_enter_btn is not None and page._comfy_enter_btn.text() == "启动并进入 ComfyUI"
        assert page._comfy_folder_btn is not None and not page._comfy_folder_btn.isHidden()

        page._enter_comfyui()
        wait_until(qapp, lambda: bool(opened) and not page._comfy_busy)
        assert opened[-1] == "http://127.0.0.1:8188"
        assert page._comfy["running"] is True
        assert "运行中" in page._comfy_badge.text()
        assert page._comfy_enter_btn.text() == "进入 ComfyUI 漫剧创作"
        assert "ComfyUI 已启动" in window._toast.text()

        page._open_comfy_workflows()
        assert len(opened) == 2 and opened[-1].startswith("file:")

        def _boom(wait_seconds=None):
            raise RuntimeError("start failed")

        monkeypatch.setattr(lifecycle.workbench, "enter_comfyui", _boom)
        page._enter_comfyui()
        wait_until(qapp, lambda: not page._comfy_busy and "进入 ComfyUI 失败" in window._toast.text())
        assert page._comfy_enter_btn.isEnabled()

        # Error surface when refresh fails.
        monkeypatch.setattr(
            lifecycle.workbench,
            "comfyui_status",
            lambda: (_ for _ in ()).throw(RuntimeError("probe fail")),
        )
        page._refresh_comfy_status()
        wait_until(qapp, lambda: not page._comfy_busy and "检测 ComfyUI 失败" in window._toast.text())

        window.navigate("runtime_settings")
        settings_page = window.pages["runtime_settings"]
        wait_until(qapp, lambda: settings_page._loaded)
        from PySide6.QtWidgets import QLineEdit

        placeholders = [w.placeholderText() for w in settings_page.findChildren(QLineEdit)]
        assert any("留空自动发现" in text for text in placeholders)
    finally:
        window.close()
        qapp.processEvents()


def test_coding_tools_page_overview_and_one_click_all(qapp: QApplication, service, monkeypatch) -> None:
    window = make_window(qapp, service)
    try:
        lifecycle = window.lifecycle
        assert lifecycle is not None
        coding = lifecycle.coding_tools
        tools = [
            {
                "id": "dsh",
                "name": "DSH",
                "installed": True,
                "applied": False,
                "config_path": r"C:\Users\demo\.dsh\cordis.patch.yml",
                "launch_script": r"C:\data\integrations\start-dsh-local.cmd",
                "description": "DeepSeek Harness",
            },
            {
                "id": "claude_code",
                "name": "Claude Code",
                "installed": True,
                "applied": False,
                "config_path": r"C:\Users\demo\.claude\settings-local-ai-hub.json",
                "launch_script": r"C:\data\integrations\start-claude_code-local.cmd",
            },
            {
                "id": "codex",
                "name": "Codex",
                "installed": False,
                "applied": False,
                "install_hint": "npm install -g @openai/codex",
            },
            {"id": "openclaw", "name": "OpenClaw", "installed": False, "applied": False},
            {"id": "opencode", "name": "OpenCode", "installed": False, "applied": False},
        ]
        overview = {
            "server": {
                "url": "http://127.0.0.1:8081",
                "running": True,
                "openai_base_url": "http://127.0.0.1:8081/v1",
                "anthropic_base_url": "http://127.0.0.1:8081",
                "model_path": r"E:\llm\models\Qwen4\model.gguf",
                "api_key": "sk-local",
            },
            "model": {"alias": "qwen4-35b", "resolved": True, "path": r"E:\llm\models\Qwen4\model.gguf"},
            "local_text_models": [
                {
                    "name": "Qwen4-35B-A3B",
                    "runtime": "gguf",
                    "size_gb": 29.8,
                    "runnable": True,
                    "path": r"E:\llm\models\Qwen4",
                }
            ],
            "tools": tools,
        }
        monkeypatch.setattr(coding, "overview", lambda: overview)
        calls: list[str] = []

        def _apply_all():
            calls.append("all")
            return {"message": "已一键接入 2 个已安装工具，跳过 3 个未安装工具"}

        monkeypatch.setattr(coding, "apply_all", _apply_all)
        monkeypatch.setattr(
            coding, "apply", lambda tool_id, model_alias=None: calls.append(tool_id) or {"message": "ok"}
        )

        window.navigate("coding_tools")
        page = window.pages["coding_tools"]
        wait_until(qapp, lambda: page._loaded and bool(page._data))
        assert window.top_title.text() == "编程接入"
        assert page._data["model"]["alias"] == "qwen4-35b"

        page._apply_all()
        wait_until(
            qapp,
            lambda: (
                calls == ["all"] and page._busy_tool is None and "已一键接入 2 个已安装工具" in window._toast.text()
            ),
        )
        assert calls == ["all"]
    finally:
        window.close()
        qapp.processEvents()
