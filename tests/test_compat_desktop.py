"""Offscreen PySide6 tests for domain 1 compatibility UI.

Covers the runtime-settings Python interpreter card, the dashboard compatibility
badge / why notes, and the onboarding wizard compatibility summary. Real
hardware probing, interpreter discovery, network and dialogs are stubbed.
"""

from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from local_ai_hub.desktop.pages.dashboard import DashboardPage  # noqa: E402
from local_ai_hub.desktop.pages.onboarding import OnboardingPage  # noqa: E402
from local_ai_hub.desktop.pages.runtime_settings import SettingsPage  # noqa: E402
from local_ai_hub.desktop.theme import apply_theme  # noqa: E402
from local_ai_hub.lifecycle.container import AppContainer  # noqa: E402
from local_ai_hub.lifecycle.deploy import envpython  # noqa: E402
from local_ai_hub.lifecycle.services import discovery as disc_mod  # noqa: E402
from tests.lifecycle.test_deploy_engine import StubHardwareDetector  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-compat-tests"])
    apply_theme(app)
    return app


def wait_until(qapp: QApplication, predicate, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


class FakeCtx:
    """Minimal page context shared by the settings / onboarding pages."""

    def __init__(self) -> None:
        self.navigated: list[str] = []
        self.toasts: list[tuple[str, str]] = []
        self.stale: list[str] = []

    def navigate(self, key: str, params: dict | None = None) -> None:
        self.navigated.append(key)

    def toast(self, message: str, tone: str = "info", ms: int = 2400) -> None:
        self.toasts.append((message, tone))

    def confirm(self, title: str, text: str, ok: str = "确定") -> bool:
        return True

    def mark_stale(self, *keys: str) -> None:
        self.stale.extend(keys)

    def settings_changed(self) -> None:
        self.stale.append("settings")

    def refresh_chrome(self) -> None:
        pass


@pytest.fixture
def life_paths(tmp_path):
    from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths

    return LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle")


@pytest.fixture
def offline(tmp_path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    return home


def _offline_container(app_paths) -> AppContainer:
    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    container.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    container.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    return container


def _widget_texts(widget: QWidget) -> list[str]:
    texts: list[str] = []
    for child in widget.findChildren(QWidget):
        for attr in ("text", "title"):
            fn = getattr(child, attr, None)
            if callable(fn):
                try:
                    value = fn()
                except Exception:  # noqa: BLE001
                    value = ""
                if isinstance(value, str) and value:
                    texts.append(value)
    return texts


# --------------------------------------------------------------------- runtime


def test_runtime_page_saves_python_selection(qapp, life_paths, offline, monkeypatch: pytest.MonkeyPatch) -> None:
    container = _offline_container(life_paths)
    monkeypatch.setattr(envpython, "discover_python_candidates", lambda overrides=(): ())
    container.snapshot = lambda refresh=False: None  # type: ignore[method-assign]

    ctx = FakeCtx()
    page = SettingsPage(container, ctx)
    page._data = container.settings.describe()
    page._render()

    page._save_runtime("D:\\AI 工具\\python.exe")
    wait_until(
        qapp,
        lambda: (
            container.settings.get()["runtime"]["python_exe"] == "D:\\AI 工具\\python.exe" and "settings" in ctx.stale
        ),
    )

    page._save_runtime("")
    wait_until(qapp, lambda: container.settings.get()["runtime"]["python_exe"] == "")
    page.deleteLater()
    qapp.processEvents()
    container.close()


def test_runtime_page_notes_flag_missing_chinese_space_and_frozen() -> None:
    current: dict[str, object] = {"exe": "", "source": ""}
    notes = SettingsPage._python_notes(current, [], "D:\\安装 目录\\python.exe", frozen=True)
    texts = [n["text"] for n in notes]
    assert any("未检测到" in t for t in texts)
    assert any("LocalAIHub.exe" in t for t in texts)
    assert any("中文或空格" in t for t in texts)


# -------------------------------------------------------------------- dashboard


class _StubWindow:
    def navigate(self, key: str, params: dict | None = None) -> None:
        pass

    def confirm_deploy_tier(self, tier: str) -> None:
        pass

    def toast(self, message: str, tone: str = "info", ms: int | None = None) -> None:
        pass


class _StubDashboardService:
    def __init__(self, data: dict) -> None:
        self._data = data

    def dashboard(self, refresh: bool = False) -> dict:
        return self._data

    def live_hardware(self) -> dict:
        return {}


def test_dashboard_shows_compat_badge_and_why(qapp) -> None:
    data = {
        "hardware": {
            "profile": {"label": "CPU 级", "summary": "测试 CPU · 16 GB 内存"},
            "accelerator": {
                "has_cuda": False,
                "compatibility": "degraded",
                "compatibility_label": "非 CUDA · 可降级运行",
                "why": ["未检测到可用的 CUDA GPU，推荐方案将偏向 CPU 可运行的小模型"],
            },
            "memory": {},
            "cpu": {},
        },
        "catalog": {"version": "1", "total": 3},
        "tiers": [],
        "local_scan": {},
        "new_recommendations": [],
        "planning_basis": {},
        "supabase": {},
    }
    page = DashboardPage(_StubDashboardService(data), _StubWindow())
    page.data = data
    page.rebuild()
    try:
        texts = _widget_texts(page)
        assert any("非 CUDA · 可降级运行" in t for t in texts)
        assert any("未检测到可用的 CUDA GPU" in t for t in texts)
    finally:
        page.deleteLater()
        qapp.processEvents()


# ------------------------------------------------------------------ onboarding


def test_onboarding_page_shows_compat_summary(qapp, life_paths, offline) -> None:
    container = _offline_container(life_paths)
    # v0.15.0: 简单模式首启是零决策极简向导，硬件兼容摘要只在专业模式向导展示。
    container.settings.update({"mode": "complex"})
    ctx = FakeCtx()
    page = OnboardingPage(container, ctx)
    page._detected = {
        "hardware": {"tier": "cpu-only", "tier_label": "CPU", "summary": "纯 CPU 测试机", "has_cuda": False},
        "compatibility": {
            "level": "degraded",
            "label": "纯 CPU · 可降级运行",
            "notes": [{"id": "cpu-only", "detail": "未检测到可用的 CUDA GPU，推荐方案将偏向 CPU 可运行的小模型。"}],
        },
        "tools": [],
        "models": [],
        "categories": [],
        "totals": {"models": 0, "standalone_models": 0, "size_gb": 0.0, "tools_ready": 0, "tools_total": 0},
    }
    page._step = 0
    page._render()
    try:
        texts = _widget_texts(page)
        assert any("纯 CPU · 可降级运行" in t for t in texts)
        assert any("未检测到可用的 CUDA GPU" in t for t in texts)
    finally:
        page.deleteLater()
        qapp.processEvents()
        container.close()
