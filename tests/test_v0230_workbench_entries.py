"""v0.23.0 improvement 3: workbench placeholder cards get real ComfyUI entries.

The complex-mode ``_unavailable_card`` previously rendered video / 3D / audio
models as a static "后续版本开放" note with no actionable entry. These tests pin
the new behavior: those three cards expose a ComfyUI entry button that follows
the local detection state, a conditional "打开工作流目录" button, and concrete
guidance navigation (runtime_settings / model_plaza / models).

The suite is fully offline and offscreen: ``run_task`` is replaced by a
synchronous runner, the service layer is stubbed, and no real ComfyUI process,
network call or model download happens.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

from local_ai_hub.desktop.pages import workbench as wb_mod  # noqa: E402
from local_ai_hub.desktop.pages.workbench import WorkbenchPage  # noqa: E402

LATER_TYPES = ("video", "3d", "audio")


# --------------------------------------------------------------------------- stubs
class _StubCtx:
    def __init__(self) -> None:
        self.toasts: list[str] = []
        self.nav_calls: list[tuple[str, Any]] = []

    def toast(self, message: str, *_a: Any, **_k: Any) -> None:
        self.toasts.append(str(message))

    def navigate(self, key: str, params: Any = None, *_a: Any, **_k: Any) -> None:
        self.nav_calls.append((str(key), params))


class _StubWorkbench:
    def __init__(self) -> None:
        self.enter_calls = 0
        self.enter_failure: Exception | None = None

    def get_simple_choice(self) -> dict[str, str]:
        return {}

    def enter_comfyui(self, wait_seconds: Any = None) -> dict[str, Any]:
        if self.enter_failure is not None:
            raise self.enter_failure
        self.enter_calls += 1
        return {
            "running": True,
            "started": True,
            "url": "http://127.0.0.1:8188",
            "endpoint": "http://127.0.0.1:8188",
        }

    def comfyui_status(self) -> dict[str, Any]:
        return {}


class _StubContainer:
    def __init__(self) -> None:
        self.workbench = _StubWorkbench()
        self.settings = None
        self.store = None
        self.engine = None
        self.paths = None
        self.onboarding = None


def _sync_run_task(fn: Any, *, on_ok: Any = None, on_err: Any = None, on_done: Any = None) -> None:
    """Replace the QThreadPool worker with a same-thread runner for offline tests."""

    try:
        result = fn()
    except Exception as exc:  # noqa: BLE001 - mirror the worker error path
        if on_err is not None:
            on_err(str(exc))
    else:
        if on_ok is not None:
            on_ok(result)
    if on_done is not None:
        on_done()


def _model(wtype: str, *, supported: bool = False) -> dict[str, Any]:
    return {
        "uid": f"local:{wtype}:1",
        "name": f"{wtype}-demo-model",
        "workbench_type": wtype,
        "supported": supported,
        "status": "stopped",
        "runtime": "comfyui",
        "reason": "",
    }


def _buttons(card: Any) -> dict[str, QPushButton]:
    return {btn.text(): btn for btn in card.findChildren(QPushButton)}


def _labels(card: Any) -> list[str]:
    return [label.text() for label in card.findChildren(QLabel)]


def _make_page(monkeypatch: Any, comfy: dict[str, Any]) -> tuple[WorkbenchPage, _StubCtx, _StubContainer]:
    container = _StubContainer()
    ctx = _StubCtx()
    page = WorkbenchPage(container, ctx)
    page._comfy = dict(comfy)
    monkeypatch.setattr(wb_mod, "run_task", _sync_run_task)
    return page, ctx, container


# --------------------------------------------------------------------------- fixtures
@pytest.fixture(scope="session")
def qapp() -> Any:
    return QApplication.instance() or QApplication(["local-ai-hub-v0230-tests"])


# ------------------------------------------------------------- entry button text
# (comfy state, expected entry button text, config button present, folder hidden)
_STATE_CASES = {
    "not_installed": (
        {},
        "进入 ComfyUI",
        True,
        True,
    ),
    "installed_stopped": (
        {"installed": True, "running": False},
        "启动并进入 ComfyUI",
        False,
        True,
    ),
    "running_external": (
        {
            "installed": True,
            "running": True,
            "owned": False,
            "endpoint": "http://127.0.0.1:8188",
        },
        "进入 ComfyUI",
        False,
        True,
    ),
    "legacy_owned": (
        {
            "owned_running_elsewhere": True,
            "owned_port": 8188,
            "owned_url": "http://127.0.0.1:8188",
        },
        "进入 ComfyUI",
        True,
        True,
    ),
    "configured_missing": (
        {"configured_missing": True, "configured_dir": "C:/nope"},
        "进入 ComfyUI",
        True,
        True,
    ),
}


@pytest.mark.parametrize("wtype", LATER_TYPES)
@pytest.mark.parametrize("case", list(_STATE_CASES))
def test_later_release_entry_button_follows_state(
    qapp: Any,
    monkeypatch: Any,
    wtype: str,
    case: str,
) -> None:
    comfy, expected_text, config_visible, folder_hidden = _STATE_CASES[case]
    page, ctx, container = _make_page(monkeypatch, comfy)
    try:
        card = page._unavailable_card(_model(wtype))
        buttons = _buttons(card)
        assert expected_text in buttons, list(buttons)
        entry = buttons[expected_text]
        assert entry.isEnabled()
        assert ("配置目录" in buttons) is config_visible
        folder = buttons.get("打开工作流目录")
        assert folder is not None
        assert folder.isHidden() is folder_hidden
        # Guidance navigation always reaches model library / plaza.
        assert "模型广场" in buttons
        assert "前往模型库" in buttons

        entry.click()
        assert container.workbench.enter_calls == 1
        assert ctx.nav_calls == []
    finally:
        page.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("wtype", LATER_TYPES)
def test_entry_button_invokes_enter_comfyui(qapp: Any, monkeypatch: Any, wtype: str) -> None:
    opened: list[str] = []
    monkeypatch.setattr(
        wb_mod.QDesktopServices,
        "openUrl",
        lambda url: opened.append(url.toString()) or True,
    )
    page, _ctx, container = _make_page(monkeypatch, {"installed": True, "running": False})
    try:
        card = page._unavailable_card(_model(wtype))
        buttons = _buttons(card)
        buttons["启动并进入 ComfyUI"].click()
        assert container.workbench.enter_calls == 1
        assert opened == ["http://127.0.0.1:8188"]
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_legacy_owned_note_tells_user_to_stop_old_instance(
    qapp: Any,
    monkeypatch: Any,
) -> None:
    page, _ctx, _container = _make_page(
        monkeypatch,
        {
            "owned_running_elsewhere": True,
            "owned_port": 8188,
            "owned_url": "http://127.0.0.1:8188",
        },
    )
    try:
        card = page._unavailable_card(_model("video"))
        joined = "\n".join(_labels(card))
        assert "旧实例" in joined
        assert "停止旧实例" in joined or "先停止" in joined
    finally:
        page.deleteLater()
        qapp.processEvents()


# ------------------------------------------------------------- workflow dir button
@pytest.mark.parametrize("wtype", LATER_TYPES)
def test_workflows_dir_button_visible_only_with_dir(
    qapp: Any,
    monkeypatch: Any,
    wtype: str,
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(
        wb_mod.QDesktopServices,
        "openUrl",
        lambda url: opened.append(url.toString()) or True,
    )
    comfy = {
        "installed": True,
        "running": False,
        "workflows_dir": "C:/ComfyUI/user/default/workflows",
        "workflow_count": 3,
    }
    page, _ctx, container = _make_page(monkeypatch, comfy)
    try:
        card = page._unavailable_card(_model(wtype))
        buttons = _buttons(card)
        folder = buttons["打开工作流目录"]
        assert not folder.isHidden()
        assert folder.isEnabled()
        folder.click()
        assert opened and opened[-1].startswith("file:")
        # Opening the workflow directory must not start ComfyUI.
        assert container.workbench.enter_calls == 0
    finally:
        page.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("wtype", LATER_TYPES)
def test_workflows_dir_button_hidden_without_dir(
    qapp: Any,
    monkeypatch: Any,
    wtype: str,
) -> None:
    page, _ctx, _container = _make_page(monkeypatch, {"installed": True, "running": False})
    try:
        card = page._unavailable_card(_model(wtype))
        folder = _buttons(card)["打开工作流目录"]
        assert folder.isHidden()
        assert not folder.isEnabled()
    finally:
        page.deleteLater()
        qapp.processEvents()


# ------------------------------------------------------------- guidance navigation
@pytest.mark.parametrize("wtype", LATER_TYPES)
def test_guidance_navigation_targets(qapp: Any, monkeypatch: Any, wtype: str) -> None:
    page, ctx, _container = _make_page(monkeypatch, {})
    try:
        card = page._unavailable_card(_model(wtype))
        buttons = _buttons(card)

        buttons["配置目录"].click()
        buttons["模型广场"].click()
        buttons["前往模型库"].click()
        buttons["查看四档位方案"].click()

        assert ctx.nav_calls == [
            ("runtime_settings", None),
            ("model_plaza", None),
            ("models", None),
            ("tiers", None),
        ]
    finally:
        page.deleteLater()
        qapp.processEvents()


# ------------------------------------------------------------- wording / promises
@pytest.mark.parametrize("wtype", LATER_TYPES)
def test_card_wording_points_at_comfyui_workflows(qapp: Any, monkeypatch: Any, wtype: str) -> None:
    page, _ctx, _container = _make_page(monkeypatch, {})
    try:
        card = page._unavailable_card(_model(wtype))
        joined = "\n".join(_labels(card))
        assert "本机 ComfyUI 工作流" in joined
        # The card must not promise a built-in video / 3D / audio form.
        assert "内置的视频" in joined or "内置的" in joined
    finally:
        page.deleteLater()
        qapp.processEvents()


# ------------------------------------------------------------- image / chat regression
def test_image_branch_keeps_existing_entry(qapp: Any, monkeypatch: Any) -> None:
    page, _ctx, _container = _make_page(monkeypatch, {"installed": True, "running": False})
    try:
        card = page._unavailable_card(_model("image"))
        buttons = _buttons(card)
        assert "启动并进入 ComfyUI 创作" in buttons
        assert "进入 ComfyUI 创作" not in buttons
        # Image branch must not gain the later-release guidance buttons.
        assert "打开工作流目录" not in buttons
        assert "模型广场" not in buttons
        assert "配置目录" not in buttons
        assert "前往模型库" in buttons
        assert "查看四档位方案" in buttons
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_image_running_external_text_unchanged(qapp: Any, monkeypatch: Any) -> None:
    page, _ctx, _container = _make_page(
        monkeypatch,
        {"installed": True, "running": True, "owned": False},
    )
    try:
        card = page._unavailable_card(_model("image"))
        buttons = _buttons(card)
        assert "进入 ComfyUI 创作" in buttons
        assert "启动并进入 ComfyUI 创作" not in buttons
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_chat_unsupported_card_has_no_comfy_entry(qapp: Any, monkeypatch: Any) -> None:
    page, _ctx, _container = _make_page(monkeypatch, {"installed": True, "running": True})
    try:
        card = page._unavailable_card(_model("chat"))
        buttons = _buttons(card)
        assert not any("ComfyUI" in text for text in buttons)
        assert "前往模型库" in buttons
        assert "查看四档位方案" in buttons
    finally:
        page.deleteLater()
        qapp.processEvents()
