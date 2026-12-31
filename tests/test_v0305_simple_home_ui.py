"""v0.30.5 简单模式首页 / 模型测试向导 UI 离屏回归。

覆盖改动目标：
- 简单首页三张主操作卡片在 1280×720（及 1.5× 等价宽度）首屏完整可见、可点击，
  导航回调正确；就绪 / 缺模型的状态与按钮文案区分清楚。
- 首页只保留一条真实落盘风险提示；零写盘建议不出现风险条。
- 向导档位卡模型名可读（不再被徽标挤成 0 宽）；真实 spill 配置才显示简短风险
  说明与知情勾选，未勾选阻断开始，勾选后放行；安全档不显示风险勾选。
- 自定义 CheckBox 选中态在指示框内画出对比色对勾。

全部离线：桩容器 / 桩上下文，不下载模型、不启动真实服务、不写用户目录。
"""

from __future__ import annotations

import os
import time
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from local_ai_hub.desktop.pages.onboarding import OnboardingPage  # noqa: E402
from local_ai_hub.desktop.pages.simple import SimpleHomePage  # noqa: E402
from local_ai_hub.desktop.theme import COLORS, apply_theme  # noqa: E402
from local_ai_hub.desktop.widgets import CheckBox  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-v0305-ui"])
    apply_theme(app)
    return app


def wait_until(qapp: QApplication, predicate, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


# --------------------------------------------------------------------------- stubs
class _StubSettings:
    def __init__(self, mode: str = "simple") -> None:
        self._mode = mode

    def get(self) -> dict[str, Any]:
        return {"mode": self._mode}


class _StubWorkbench:
    def __init__(self, models: list[dict[str, Any]] | None = None) -> None:
        self._models = list(models or [])

    def list_models(self) -> list[dict[str, Any]]:
        return self._models


class _StubContainer:
    """最小首页容器：硬件建议来自桩快照，模型来自桩 workbench。"""

    def __init__(
        self,
        *,
        advice: dict[str, Any] | None = None,
        models: list[dict[str, Any]] | None = None,
        mode: str = "simple",
    ) -> None:
        self.settings = _StubSettings(mode)
        self.workbench = _StubWorkbench(models)
        self._advice = advice or {}
        self.onboarding = None

    def snapshot(self) -> Any:
        return type("Snap", (), {"personalized": self._advice})()


class _StubCtx:
    def __init__(self) -> None:
        self.navigated: list[tuple[str, dict | None]] = []
        self.toasts: list[tuple[str, str]] = []

    def navigate(self, key: str, params: dict | None = None) -> None:
        self.navigated.append((key, params))

    def toast(self, message: str, tone: str = "info", *_a: Any, **_k: Any) -> None:
        self.toasts.append((str(message), tone))

    def mark_stale(self, *_: Any) -> None:
        pass

    def confirm(self, *_: Any, **_k: Any) -> bool:
        return True


class _StubOnboarding:
    def state(self) -> dict[str, Any]:
        return {"steps": [], "purposes": []}

    def detect(self, refresh: bool = False) -> dict[str, Any]:
        return {}

    def routes(self, detected: dict | None = None) -> list[Any]:
        return []

    def plan(self, purpose_ids: list[str] | None = None) -> dict[str, Any]:
        return {"routes": [], "components": []}

    def deployment_status(self) -> list[Any]:
        return []

    def start_model_trials(self, candidate_ids: list[str], *, disk_write_ack: bool = False) -> dict[str, Any]:
        return {"run": {"status": "idle", "items": []}}


def _trial_options(*, spill: bool) -> dict[str, Any]:
    def cfg(cid: str, name: str, disk: bool, size_gb: float, tps: float) -> dict[str, Any]:
        return {
            "id": cid,
            "name": name,
            "model_id": cid,
            "quant": "IQ3_S" if disk else "Q4_K_M",
            "size_gb": size_gb,
            "installed": False,
            "predicted": {"tokens_per_sec": tps, "ttft_s": 1.2, "time_512_s": 18.0},
            "prediction": {"confidence": "estimated"},
            "fit": {
                "uses_disk_streaming": disk,
                "resource_label": "可能写入磁盘（SSD 流式）" if disk else "全量驻留显存",
                "resource_tone": "amber" if disk else "green",
            },
        }

    tiers = [
        {
            "id": "easy",
            "name": "轻松",
            "recommended": True,
            "resource_label": "全量驻留显存",
            "resource_tone": "green",
            "configs": [cfg("easy-safe", "Safe Model 7B", False, 4.2, 28.0)],
        },
    ]
    if spill:
        tiers.append(
            {
                "id": "extreme",
                "name": "榨干",
                "resource_label": "可能写入磁盘（SSD 流式）",
                "resource_tone": "amber",
                "configs": [cfg("extreme-spill", "Spill Model 35B", True, 29.8, 6.5)],
            }
        )
    return {"hardware": {"summary": "8GB 显存 · 16GB 内存"}, "tiers": tiers}


def _mount(qapp: QApplication, page: QWidget, width: int, height: int) -> QWidget:
    holder = QWidget()
    lay = QVBoxLayout(holder)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(page)
    holder.resize(width, height)
    holder.show()
    qapp.processEvents()
    return holder


# --------------------------------------------------------------------- 首页
def _home_page(qapp: QApplication, advice: dict[str, Any] | None = None) -> tuple[SimpleHomePage, _StubCtx, QWidget]:
    container = _StubContainer(advice=advice)
    ctx = _StubCtx()
    page = SimpleHomePage(container, ctx)
    holder = _mount(qapp, page, 1280, 720)
    page.on_show({})
    wait_until(qapp, lambda: page._loaded and page._models_loaded)
    qapp.processEvents()
    return page, ctx, holder


def _task_buttons(page: SimpleHomePage) -> list[QPushButton]:
    return [
        b
        for b in page.findChildren(QPushButton)
        if b.text() in {"开始安排", "开始画图", "去准备", "开始制作", "去下载模型"}
    ]


@pytest.mark.parametrize("width,height", [(1280, 720), (1920, 1080)])
def test_home_three_main_actions_visible_in_first_fold(qapp, width: int, height: int) -> None:
    page, ctx, holder = _home_page(qapp)
    try:
        holder.resize(width, height)
        qapp.processEvents()
        titles = {lbl.text() for lbl in page.findChildren(QLabel)}
        for title in ("交给 AI", "画一张图", "做 AI 漫剧"):
            assert title in titles, f"缺少主操作卡片：{title}"

        buttons = _task_buttons(page)
        assert len(buttons) >= 3, f"主操作按钮不足：{[b.text() for b in buttons]}"
        viewport = holder.rect()
        for btn in buttons[:3]:
            assert btn.isVisible(), f"按钮不可见：{btn.text()}"
            assert btn.height() >= 32, f"按钮高度过小：{btn.text()}"
            local = btn.mapTo(holder, btn.rect().topLeft())
            assert local.x() >= 0 and local.y() + btn.height() <= viewport.height(), (
                f"按钮 {btn.text()} 落在首屏外：y={local.y()} h={btn.height()}"
            )
    finally:
        holder.deleteLater()
        qapp.processEvents()


def test_home_task_actions_navigate(qapp) -> None:
    page, ctx, holder = _home_page(qapp)
    try:
        by_text = {b.text(): b for b in page.findChildren(QPushButton)}
        # 缺模型时：画图 / 漫剧卡片走“去准备/去下载”，交给 AI 始终可直接安排。
        by_text["开始安排"].click()
        assert ctx.navigated[-1][0] == "agent"
    finally:
        holder.deleteLater()
        qapp.processEvents()


def test_home_works_entry_is_full_width_secondary(qapp) -> None:
    # 作品入口不再占主操作网格单列留大片空白；应是通栏横条，且单独导航到 works。
    from local_ai_hub.desktop.widgets import Card

    page, ctx, holder = _home_page(qapp)
    try:
        works = [b for b in page.findChildren(QPushButton) if b.text() == "查看我的作品"]
        assert len(works) == 1
        works[0].click()
        assert ctx.navigated[-1][0] == "works"
        # 承载作品入口的卡片应横向占满整页（通栏），而不是主操作卡那一列宽度。
        card = works[0].parentWidget()
        while card is not None and not isinstance(card, Card):
            card = card.parentWidget()
        assert isinstance(card, Card)
        page_w = page.width()
        assert card.width() >= page_w * 0.8, (card.width(), page_w)
    finally:
        holder.deleteLater()
        qapp.processEvents()


def test_home_shows_risk_only_with_real_spill(qapp) -> None:
    # 零写盘建议：首页不出现落盘风险条。
    safe_advice = {
        "scenarios": [{"ssd_stream": False}],
        "limits": ["32GB 内存实测零写盘（spill 0MB）"],
    }
    page, _, holder = _home_page(qapp, advice=safe_advice)
    try:
        texts = [lbl.text() for lbl in page.findChildren(QLabel)]
        assert not any("可能写入磁盘" in t for t in texts)
        assert not any("注意：当前视频方案" in t for t in texts)
    finally:
        holder.deleteLater()
        qapp.processEvents()

    # 真实 spill 建议：首页出现一条人话风险提示，不带 SSD / 页面文件术语。
    spill_advice = {
        "scenarios": [{"ssd_stream": True}],
        "limits": ["16GB 内存下每镜约 6GB 写盘（spill），页面文件保持开启"],
    }
    page, _, holder = _home_page(qapp, advice=spill_advice)
    try:
        texts = [lbl.text() for lbl in page.findChildren(QLabel)]
        joined = "\n".join(texts)
        assert "可能写入磁盘" in joined
        assert "SSD" not in joined and "页面文件" not in joined
    finally:
        holder.deleteLater()
        qapp.processEvents()


# --------------------------------------------------------------------- 向导
def _visible_texts(page: QWidget) -> list[str]:
    return [lbl.text() for lbl in page.findChildren(QLabel) if lbl.isVisible()]


def _render_wizard(
    qapp: QApplication, *, spill: bool, mode: str = "simple"
) -> tuple[OnboardingPage, _StubCtx, QWidget]:
    container = _StubContainer(mode=mode)
    container.onboarding = _StubOnboarding()
    ctx = _StubCtx()
    page = OnboardingPage(container, ctx)
    holder = _mount(qapp, page, 1280, 720)
    page._trial_options = _trial_options(spill=spill)  # noqa: SLF001
    page._trial_state = {"run": {}, "upload": {}}
    page._simple_phase = "done"  # noqa: SLF001
    page._render()
    qapp.processEvents()
    return page, ctx, holder


def test_trial_wizard_shows_model_names_with_readable_width(qapp) -> None:
    page, _, holder = _render_wizard(qapp, spill=True)
    try:
        for name in ("Safe Model 7B", "Spill Model 35B"):
            labels = [lbl for lbl in page.findChildren(QLabel) if lbl.text() == name]
            assert labels, f"模型名未显示：{name}"
            lbl = labels[0]
            assert lbl.isVisible(), f"模型名标签不可见：{name}"
            assert lbl.width() >= 80, f"模型名被压成 0 宽：{name} width={lbl.width()}"
    finally:
        holder.deleteLater()
        qapp.processEvents()


def test_trial_spill_ack_blocks_start_until_checked(qapp) -> None:
    page, ctx, holder = _render_wizard(qapp, spill=True)
    try:
        cb = page._trial_disk_ack_cb  # noqa: SLF001
        start = page._trial_start_btn  # noqa: SLF001
        assert cb is not None and start is not None

        # 默认选中轻松安全档：不出现风险勾选。
        assert cb.isHidden(), "安全档不应显示知情勾选框"
        assert start.isEnabled(), "安全档开始按钮应可用"

        # 勾选真实 spill 配置：出现简短风险说明 + 勾选框，未勾选阻断开始。
        page._trial_toggle("extreme-spill", True)  # noqa: SLF001
        qapp.processEvents()
        assert not cb.isHidden(), "spill 档应显示知情勾选框"
        assert cb.text() == "我了解可能写入磁盘并变慢"
        assert not cb.isChecked()
        assert not start.isEnabled(), "未知情确认时开始按钮应禁用"

        joined = "\n".join(_visible_texts(page))
        assert "该配置可能写入磁盘并变慢" in joined
        for jargon in ("页面文件", "SSD", "写入量", "持续写入"):
            assert jargon not in joined

        # 绕过禁用按钮直接触发开始，后端不得被调用。
        page._trial_start()  # noqa: SLF001
        qapp.processEvents()
        assert not ctx.navigated
        assert any("知情确认" in message for message, _ in ctx.toasts)

        # 勾选确认后放行。
        cb.setChecked(True)
        qapp.processEvents()
        assert start.isEnabled()
    finally:
        holder.deleteLater()
        qapp.processEvents()


def test_trial_safe_hides_risk_consent(qapp) -> None:
    page, ctx, holder = _render_wizard(qapp, spill=False)
    try:
        cb = page._trial_disk_ack_cb  # noqa: SLF001
        joined = "\n".join(_visible_texts(page))
        assert "可能写入磁盘" not in joined
        assert cb is not None and cb.isHidden()
        start = page._trial_start_btn  # noqa: SLF001
        assert start.isEnabled()
        page._trial_start()  # noqa: SLF001
        qapp.processEvents()
    finally:
        holder.deleteLater()
        qapp.processEvents()


# --------------------------------------------------------------------- 勾选框
def test_checkbox_draws_contrast_check_when_checked(qapp) -> None:
    from PySide6.QtWidgets import QStyle, QStyleOptionButton

    cb = CheckBox("我了解可能写入磁盘并变慢")
    cb.resize(360, 32)
    cb.show()
    qapp.processEvents()

    opt = QStyleOptionButton()
    cb.initStyleOption(opt)
    rect = cb.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, opt, cb)
    assert not rect.isEmpty()

    accent = tuple(int(COLORS["accent"][i : i + 2], 16) for i in (1, 3, 5))
    white = tuple(int(COLORS["on_accent"][i : i + 2], 16) for i in (1, 3, 5))

    def _near(c, target, tol: int = 12) -> bool:
        return (
            abs(c.red() - target[0]) <= tol and abs(c.green() - target[1]) <= tol and abs(c.blue() - target[2]) <= tol
        )

    def _samples(checked: bool) -> tuple[int, int]:
        cb.setChecked(checked)
        qapp.processEvents()
        img = cb.grab().toImage()
        accent_hits = white_hits = 0
        for y in range(rect.top(), rect.bottom() + 1):
            for x in range(rect.left(), rect.right() + 1):
                c = img.pixelColor(x, y)
                if _near(c, accent):
                    accent_hits += 1
                elif _near(c, white):
                    white_hits += 1
        return accent_hits, white_hits

    unchecked_accent, _ = _samples(False)
    checked_accent, checked_white = _samples(True)
    # 选中态：指示框填充为主色（unchecked 是浅色输入底），并在框内画出白色对勾笔画。
    assert checked_accent > unchecked_accent, f"选中态未填充主色：unchecked={unchecked_accent} checked={checked_accent}"
    assert checked_white >= 1, "选中态缺少白色对勾笔画"
    cb.deleteLater()
    qapp.processEvents()
