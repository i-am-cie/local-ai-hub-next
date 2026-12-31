"""v0.30.5 simple-mode first-use GGUF flow UI tests.

Covers same-page runtime guidance (existing folder validation/persistence,
official runtime consent/cancel/failure/retry/import), managed GGUF
start/stop/test/remove with exact local prompt text and visible replies,
source-file retention, lifecycle counts, and external-service protection.
No real llama-server process is launched in these tests; real Windows UI/E2E
evidence lives under build/acceptance-0305/first-use.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QLabel, QLineEdit, QPushButton, QWidget  # noqa: E402

from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402
from local_ai_hub.desktop.pages.simple import SimpleDownloadsPage  # noqa: E402
from local_ai_hub.lifecycle.deploy.context import DeployCancelled, DeployError  # noqa: E402
from local_ai_hub.lifecycle.services import llama_runtime  # noqa: E402
from local_ai_hub.lifecycle.services.settings_service import SettingsService  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["local-ai-hub-first-use-tests"])
    return app


def wait_until(qapp: Any, predicate: Any, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate(), "wait_until timed out"


def make_window(qapp: Any, service: Any) -> MainWindow:
    SettingsService(service.paths.data_dir / "lifecycle" / "settings.json").set_mode("simple")
    window = MainWindow(service)
    window.show()
    qapp.processEvents()
    return window


def open_plaza(qapp: Any, window: MainWindow) -> SimpleDownloadsPage:
    window.navigate("model_plaza")
    page = window.pages["model_plaza"]
    assert isinstance(page, SimpleDownloadsPage)
    wait_until(qapp, lambda: page._loaded)
    qapp.processEvents()
    return page


def find_obj(page: QWidget, name: str) -> QWidget | None:
    for widget in page.findChildren(QWidget):
        if widget.objectName() == name:
            return widget
    return None


def find_buttons(scope: QWidget, text: str) -> list[QPushButton]:
    return [b for b in scope.findChildren(QPushButton) if b.text() == text]


def find_button(scope: QWidget, text: str) -> QPushButton | None:
    buttons = find_buttons(scope, text)
    return buttons[0] if buttons else None


def all_text(scope: QWidget) -> str:
    return "\n".join(lbl.text() for lbl in scope.findChildren(QLabel))


def managed_card(page: QWidget, uid: str) -> QWidget | None:
    for widget in page.findChildren(QWidget):
        if widget.objectName() == "managedGgufCard" and widget.property("model_uid") == uid:
            return widget
    return None


def _runtime_dir(tmp_path: Path, name: str = "llama-runtime") -> Path:
    directory = tmp_path / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "llama-server.exe").write_bytes(b"MZ-fake-for-ui-test")
    return directory


def _isolate_hardware_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LLAMA_CPP_DIR", raising=False)
    monkeypatch.setattr("local_ai_hub.hardware._find_llama_cpp", lambda *a, **k: None)


def test_simple_pick_gguf_shows_runtime_guide_checks_and_persists_folder(
    qapp: Any, service: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolate_hardware_detection(monkeypatch)
    gguf = tmp_path / "model.gguf"
    gguf.write_bytes(b"GGUF")
    runtime = _runtime_dir(tmp_path)
    empty_dir = tmp_path / "not-a-runtime"
    empty_dir.mkdir()
    monkeypatch.setattr(
        "local_ai_hub.desktop.pages.simple.QFileDialog.getOpenFileName",
        lambda *a, **k: (str(gguf), "GGUF 模型 (*.gguf)"),
    )
    monkeypatch.setattr(
        "local_ai_hub.desktop.pages.simple.QFileDialog.getExistingDirectory",
        lambda *a, **k: str(runtime),
    )

    window = make_window(qapp, service)
    try:
        window.confirm = lambda *a, **k: True  # type: ignore[method-assign]
        page = open_plaza(qapp, window)
        assert "运行引擎（llama.cpp）" not in all_text(page), "未选择 GGUF 时不主动展开运行引擎说明"

        find_button(page, "选择电脑里的 GGUF 文件").click()  # type: ignore[union-attr]
        wait_until(qapp, lambda: page._selected_gguf is not None)
        qapp.processEvents()

        selected = find_obj(page, "selectedGgufCard")
        runtime_card = find_obj(page, "llamaRuntimeCard")
        assert selected is not None and runtime_card is not None
        selected_text = all_text(selected)
        assert f"文件：{gguf.resolve()}" in selected_text
        assert "下一步" in selected_text
        assert "运行引擎（llama.cpp）" in all_text(runtime_card)
        assert "未就绪" in all_text(runtime_card)
        assert "还缺少 llama.cpp 运行引擎" in all_text(runtime_card)
        assert find_button(runtime_card, "准备官方 CPU 便携运行时") is not None
        assert find_button(runtime_card, "验证并导入离线包") is not None
        assert find_button(selected, "交给平台托管") is not None

        # A native folder-picker action validates and persists the chosen folder.
        find_button(runtime_card, "选择文件夹…").click()  # type: ignore[union-attr]
        wait_until(qapp, lambda: (page._runtime_check or {}).get("ok") is True)
        qapp.processEvents()
        runtime_card = find_obj(page, "llamaRuntimeCard")
        assert runtime_card is not None
        assert "检查通过" in all_text(runtime_card)
        assert "已保存为当前引擎" in all_text(runtime_card)
        assert "已就绪" in all_text(runtime_card)
        overrides = json.loads(service.paths.local_overrides_file.read_text(encoding="utf-8"))
        assert overrides["llama_cpp_dir"] == str(runtime.resolve())
        assert page._runtime_info.get("available") is True
        assert Path(str(page._runtime_info.get("server"))).name == "llama-server.exe"

        # Invalid folder shows the failed check and must not overwrite persistence.
        runtime_card = find_obj(page, "llamaRuntimeCard")
        edit = runtime_card.findChild(QLineEdit, "llamaRuntimeDirEdit")  # type: ignore[union-attr]
        edit.setText(str(empty_dir))
        find_button(runtime_card, "检查并使用").click()  # type: ignore[union-attr]
        wait_until(qapp, lambda: (page._runtime_check or {}).get("ok") is False)
        qapp.processEvents()
        runtime_card = find_obj(page, "llamaRuntimeCard")
        assert "检查未通过" in all_text(runtime_card)
        overrides_after = json.loads(service.paths.local_overrides_file.read_text(encoding="utf-8"))
        assert overrides_after["llama_cpp_dir"] == str(runtime.resolve())

        # Reopen with a fresh window/service view: persisted folder is reused.
        window.close()
        qapp.processEvents()
        window2 = make_window(qapp, service)
        try:
            page2 = open_plaza(qapp, window2)
            runtime_card2 = find_obj(page2, "llamaRuntimeCard")
            # No GGUF records yet -> guide hidden, but detection reuses the saved engine.
            assert page2._runtime_info_now().get("available") is True
            assert page2._runtime_info_now().get("configured_dir") == str(runtime.resolve())
            _ = runtime_card2
        finally:
            window2.close()
            qapp.processEvents()
    finally:
        if window.isVisible():
            window.close()
        qapp.processEvents()


def test_simple_official_runtime_explicit_consent_cancel_failure_retry(
    qapp: Any, service: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolate_hardware_detection(monkeypatch)
    gguf = tmp_path / "model.gguf"
    gguf.write_bytes(b"GGUF")
    prepared = _runtime_dir(tmp_path, "prepared-runtime")
    monkeypatch.setattr(
        "local_ai_hub.desktop.pages.simple.QFileDialog.getOpenFileName",
        lambda *a, **k: (str(gguf), "GGUF 模型 (*.gguf)"),
    )
    state: dict[str, Any] = {"calls": 0}
    confirm_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def fake_download(container: Any, *, on_progress: Any = None, cancel_event: Any = None) -> dict[str, Any]:
        state["calls"] += 1
        call = state["calls"]
        if call == 1:
            if on_progress:
                on_progress(20, "正在下载官方运行时 20%")
            deadline = time.time() + 8
            while time.time() < deadline and not (cancel_event and cancel_event.is_set()):
                time.sleep(0.02)
            raise DeployCancelled("已取消准备运行时")
        if call == 2:
            raise DeployError("网络暂时不可用，请稍后重试")
        if on_progress:
            on_progress(100, "官方 CPU 便携运行时已准备好")
        return {
            "dir": str(prepared),
            "server": str(prepared / "llama-server.exe"),
            "reused": False,
            "message": "官方 CPU 便携运行时已校验并解压到隔离目录。",
        }

    monkeypatch.setattr(llama_runtime, "download_official_runtime", fake_download)
    window = make_window(qapp, service)
    try:
        page = open_plaza(qapp, window)
        find_button(page, "选择电脑里的 GGUF 文件").click()  # type: ignore[union-attr]
        wait_until(qapp, lambda: page._selected_gguf is not None)
        qapp.processEvents()

        def deny(*args: Any, **kwargs: Any) -> bool:
            confirm_calls.append((args, kwargs))
            return False

        window.confirm = deny  # type: ignore[method-assign]
        runtime_card = find_obj(page, "llamaRuntimeCard")
        find_button(runtime_card, "准备官方 CPU 便携运行时").click()  # type: ignore[union-attr]
        qapp.processEvents()
        assert state["calls"] == 0, "未明确同意时绝不能开始下载"
        assert page._runtime_task is None
        assert confirm_calls, "应展示来源/大小/摘要/目录确认"
        confirm_text = str(confirm_calls[0][0][1])
        spec = llama_runtime.OFFICIAL_LLAMA_CPU_X64
        assert spec.release_url in confirm_text
        assert spec.asset in confirm_text
        assert spec.display_size in confirm_text
        assert spec.sha256 in confirm_text
        assert "安装目录" in confirm_text

        def allow(title: str, text: str, ok_text: str = "确认", **kwargs: Any) -> bool:
            confirm_calls.append(((title, text, ok_text), kwargs))
            return True

        window.confirm = allow  # type: ignore[method-assign]
        find_button(runtime_card, "准备官方 CPU 便携运行时").click()  # type: ignore[union-attr]
        wait_until(qapp, lambda: state["calls"] == 1 and page._runtime_task is not None)
        wait_until(qapp, lambda: (page._runtime_task or {}).get("status") == "running")
        qapp.processEvents()
        runtime_card = find_obj(page, "llamaRuntimeCard")
        assert "正在下载官方运行时 20%" in all_text(runtime_card)
        cancel_btn = find_button(runtime_card, "取消")
        assert cancel_btn is not None and cancel_btn.isEnabled()
        cancel_btn.click()
        wait_until(qapp, lambda: (page._runtime_task or {}).get("status") == "cancelled")
        qapp.processEvents()
        runtime_card = find_obj(page, "llamaRuntimeCard")
        assert "已取消" in all_text(runtime_card)
        retry_btn = find_button(runtime_card, "重试")
        assert retry_btn is not None

        retry_btn.click()
        wait_until(qapp, lambda: state["calls"] == 2 and (page._runtime_task or {}).get("status") == "error")
        qapp.processEvents()
        runtime_card = find_obj(page, "llamaRuntimeCard")
        assert "准备失败" in all_text(runtime_card)
        assert "网络暂时不可用" in all_text(runtime_card)
        assert "重试" in all_text(runtime_card)
        overrides_path = service.paths.local_overrides_file
        persisted = json.loads(overrides_path.read_text(encoding="utf-8")) if overrides_path.exists() else {}
        assert not persisted.get("llama_cpp_dir")

        find_button(runtime_card, "重试").click()  # type: ignore[union-attr]
        wait_until(qapp, lambda: state["calls"] == 3 and (page._runtime_task or {}).get("status") == "success")
        wait_until(qapp, lambda: page._runtime_info_now().get("available") is True)
        qapp.processEvents()
        runtime_card = find_obj(page, "llamaRuntimeCard")
        assert "已保存为当前引擎" in all_text(runtime_card)
        assert "已就绪" in all_text(runtime_card)
        overrides = json.loads(service.paths.local_overrides_file.read_text(encoding="utf-8"))
        assert overrides["llama_cpp_dir"] == str(prepared.resolve())
    finally:
        window.close()
        qapp.processEvents()


def test_simple_offline_import_consent_failure_retry(
    qapp: Any, service: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolate_hardware_detection(monkeypatch)
    gguf = tmp_path / "model.gguf"
    gguf.write_bytes(b"GGUF")
    archive = tmp_path / "runtime.zip"
    archive.write_bytes(b"zip-placeholder")
    prepared = _runtime_dir(tmp_path, "imported-runtime")
    monkeypatch.setattr(
        "local_ai_hub.desktop.pages.simple.QFileDialog.getOpenFileName",
        lambda *a, **k: (
            (str(gguf), "GGUF 模型 (*.gguf)") if "GGUF" in str(a[1]) else (str(archive), "ZIP 压缩包 (*.zip)")
        ),
    )
    state: dict[str, Any] = {"calls": 0}

    def fake_import(
        container: Any, zip_path: str, *, on_progress: Any = None, cancel_event: Any = None
    ) -> dict[str, Any]:
        state["calls"] += 1
        if state["calls"] == 1:
            raise DeployError("SHA-256 校验失败：期望 b86e7b…，实际 000000…；已拒绝导入且不会执行该文件。")
        if on_progress:
            on_progress(100, "导入完成")
        return {
            "dir": str(prepared),
            "server": str(prepared / "llama-server.exe"),
            "reused": False,
            "message": "官方 CPU 便携运行时已校验并解压到隔离目录。",
        }

    monkeypatch.setattr(llama_runtime, "import_offline_runtime_zip", fake_import)
    window = make_window(qapp, service)
    try:
        page = open_plaza(qapp, window)
        find_button(page, "选择电脑里的 GGUF 文件").click()  # type: ignore[union-attr]
        wait_until(qapp, lambda: page._selected_gguf is not None)
        qapp.processEvents()
        window.confirm = lambda *a, **k: False  # type: ignore[method-assign]
        runtime_card = find_obj(page, "llamaRuntimeCard")
        find_button(runtime_card, "验证并导入离线包").click()  # type: ignore[union-attr]
        qapp.processEvents()
        assert state["calls"] == 0, "未明确同意时不能开始导入或解压"

        captured: list[str] = []

        def allow(title: str, text: str, ok_text: str = "确认", **kwargs: Any) -> bool:
            captured.append(text)
            return True

        window.confirm = allow  # type: ignore[method-assign]
        runtime_card = find_obj(page, "llamaRuntimeCard")
        find_button(runtime_card, "验证并导入离线包").click()  # type: ignore[union-attr]
        wait_until(qapp, lambda: state["calls"] == 1 and (page._runtime_task or {}).get("status") == "error")
        assert any("SHA-256" in text and "只接受" in text for text in captured)
        qapp.processEvents()
        runtime_card = find_obj(page, "llamaRuntimeCard")
        assert "准备失败" in all_text(runtime_card)
        assert "SHA-256 校验失败" in all_text(runtime_card)
        retry = find_button(runtime_card, "重试")
        assert retry is not None
        retry.click()
        wait_until(qapp, lambda: state["calls"] == 2 and (page._runtime_task or {}).get("status") == "success")
        wait_until(qapp, lambda: page._runtime_info_now().get("available") is True)
        qapp.processEvents()
        overrides = json.loads(service.paths.local_overrides_file.read_text(encoding="utf-8"))
        assert overrides["llama_cpp_dir"] == str(prepared.resolve())
    finally:
        window.close()
        qapp.processEvents()


def test_simple_managed_gguf_start_test_failure_stop_remove_and_counts(
    qapp: Any, service: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolate_hardware_detection(monkeypatch)
    gguf = tmp_path / "demo.gguf"
    gguf.write_bytes(b"GGUF-original-bytes")
    base_record: dict[str, Any] = {
        "uid": "managed:local-gguf-demo",
        "model_id": "local-gguf-demo",
        "name": "本机测试 GGUF 0.5B",
        "category": "text",
        "source": "managed",
        "runtime": "llamacpp",
        "status": "stopped",
        "endpoint": None,
        "install_path": str(gguf.parent),
        "runtime_model": gguf.name,
        "metadata": {
            "existing_gguf": True,
            "existing_model_uid": "local:gguf:demo",
            "gguf_path": str(gguf),
            "workbench_type": "chat",
        },
    }
    window = make_window(qapp, service)
    try:
        container = window.lifecycle
        container.store.upsert_model(base_record)
        start_entered = threading.Event()
        release_start = threading.Event()
        stop_entered = threading.Event()
        release_stop = threading.Event()
        calls: list[tuple[str, str]] = []

        def fake_start(uid: str) -> dict[str, Any]:
            calls.append(("start", uid))
            start_entered.set()
            release_start.wait(timeout=8)
            updated = dict(base_record, status="running", endpoint="http://127.0.0.1:19999")
            return container.store.upsert_model(updated)

        def fake_stop(uid: str) -> dict[str, Any]:
            calls.append(("stop", uid))
            stop_entered.set()
            release_stop.wait(timeout=8)
            updated = dict(base_record, status="stopped", endpoint=None)
            container.store.upsert_model(updated)
            return updated

        def fake_remove(uid: str) -> dict[str, Any]:
            calls.append(("remove", uid))
            container.store.delete_model(uid)
            return {"uid": uid, "detail": "removed registration"}

        monkeypatch.setattr(container.engine, "start_model", fake_start)
        monkeypatch.setattr(container.engine, "stop_model", fake_stop)
        monkeypatch.setattr(container.engine, "uninstall_model", fake_remove)

        # First: start enter -> busy progress visible -> finish running.
        page = open_plaza(qapp, window)
        wait_until(qapp, lambda: len(page._managed_ggufs) == 1)
        assert "本机托管模型（1 个）" in all_text(page)
        card = managed_card(page, base_record["uid"])
        assert card is not None
        assert "已停止" in all_text(card)
        assert "本机测试 GGUF 0.5B" in all_text(card)
        assert str(gguf) in all_text(card)
        assert "原文件保留" in all_text(card)

        find_button(card, "启动").click()  # type: ignore[union-attr]
        wait_until(qapp, lambda: start_entered.is_set() and base_record["uid"] in page._managed_busy)
        qapp.processEvents()
        busy_card = managed_card(page, base_record["uid"])
        assert busy_card is not None
        assert "正在启动模型并等待真实加载完成" in all_text(busy_card)
        assert "处理中" in all_text(busy_card)
        release_start.set()
        wait_until(
            qapp,
            lambda: (
                base_record["uid"] not in page._managed_busy
                and len(page._managed_ggufs) == 1
                and page._managed_ggufs[0].get("status") == "running"
            ),
        )
        qapp.processEvents()
        card = managed_card(page, base_record["uid"])
        assert card is not None and "运行中" in all_text(card)
        assert "本机托管模型（1 个）" in all_text(page)
        assert "已安装在本机的模型（1 个）" in all_text(page)

        # Local test sends the exact user text, no added system prompt, and shows reply.
        captured_payloads: list[dict[str, Any]] = []

        def fake_stream(record: dict[str, Any], payload: dict[str, Any], cancel_event: Any = None):
            captured_payloads.append(payload)
            yield {"type": "delta", "text": "2"}
            yield {"type": "done", "text": "2"}

        monkeypatch.setattr(container.workbench, "chat_stream", fake_stream)
        prompt = "请原样回答：1+1 等于几？"
        edit = card.findChild(QLineEdit, "ggufTestPromptEdit")
        assert edit is not None
        edit.setText(prompt)
        find_button(card, "测试一下").click()  # type: ignore[union-attr]
        wait_until(qapp, lambda: (page._test_states.get(base_record["uid"]) or {}).get("status") == "done")
        qapp.processEvents()
        card = managed_card(page, base_record["uid"])
        assert card is not None
        reply_label = card.findChild(QLabel, "ggufTestReplyLabel")
        assert reply_label is not None and "模型回复：2" in reply_label.text()
        assert f"测试问题：{prompt}" in all_text(card)
        assert len(captured_payloads) == 1
        assert captured_payloads[0]["messages"] == [{"role": "user", "content": prompt}]
        assert "system" not in json.dumps(captured_payloads[0], ensure_ascii=False).lower()

        # Failure gives actionable next step and keeps the detailed cause visible.
        def failing_stream(record: dict[str, Any], payload: dict[str, Any], cancel_event: Any = None):
            raise RuntimeError("connection refused: http://127.0.0.1:19999")
            yield  # pragma: no cover

        monkeypatch.setattr(container.workbench, "chat_stream", failing_stream)
        find_button(card, "测试一下").click()  # type: ignore[union-attr]
        wait_until(qapp, lambda: (page._test_states.get(base_record["uid"]) or {}).get("status") == "error")
        qapp.processEvents()
        card = managed_card(page, base_record["uid"])
        assert card is not None
        card_text = all_text(card)
        assert "测试失败" in card_text
        assert "先点「停止」，再点「启动」" in card_text
        assert "详细原因：connection refused" in card_text

        # Stop shows busy progress then stopped state, count remains accurate.
        find_button(card, "停止").click()  # type: ignore[union-attr]
        wait_until(qapp, lambda: stop_entered.is_set() and base_record["uid"] in page._managed_busy)
        qapp.processEvents()
        busy_card = managed_card(page, base_record["uid"])
        assert busy_card is not None
        assert "正在停止本机模型" in all_text(busy_card)
        release_stop.set()
        wait_until(
            qapp,
            lambda: (
                base_record["uid"] not in page._managed_busy
                and len(page._managed_ggufs) == 1
                and page._managed_ggufs[0].get("status") != "running"
            ),
        )
        qapp.processEvents()
        card = managed_card(page, base_record["uid"])
        assert card is not None and "已停止" in all_text(card)
        assert "本机托管模型（1 个）" in all_text(page)
        assert find_button(card, "测试一下") is None

        # Remove needs confirmation; cancel does nothing, confirm removes registration and keeps file.
        confirmation_seen: list[str] = []
        window.confirm = lambda title, text, ok_text="确认", **kwargs: confirmation_seen.append(text) or False  # type: ignore[method-assign]
        find_button(card, "移除登记").click()  # type: ignore[union-attr]
        qapp.processEvents()
        assert confirmation_seen and "原始 GGUF 文件" in confirmation_seen[-1]
        assert ("remove", base_record["uid"]) not in calls
        assert managed_card(page, base_record["uid"]) is not None

        window.confirm = lambda *a, **k: True  # type: ignore[method-assign]
        find_button(card, "移除登记").click()  # type: ignore[union-attr]
        wait_until(
            qapp,
            lambda: ("remove", base_record["uid"]) in calls and managed_card(page, base_record["uid"]) is None,
        )
        wait_until(qapp, lambda: len(page._managed_ggufs) == 0 and len(page._installed) == 0)
        qapp.processEvents()
        assert "本机托管模型" not in all_text(page)
        assert "已安装在本机的模型" not in all_text(page)
        assert gguf.read_bytes() == b"GGUF-original-bytes"
        assert container.store.get_model(base_record["uid"]) is None
        assert not any(call[1] != base_record["uid"] for call in calls)
    finally:
        release_start.set()
        release_stop.set()
        window.close()
        qapp.processEvents()


def test_simple_external_service_is_never_managed_or_hostable(
    qapp: Any, service: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_hardware_detection(monkeypatch)
    external = {
        "uid": "local:llamacpp:external-user-service",
        "model_id": "external-user-service",
        "name": "用户外部服务",
        "category": "text",
        "source": "discovered",
        "runtime": "llamacpp",
        "status": "running",
        "endpoint": "http://127.0.0.1:18080",
        "install_path": "",
        "metadata": {},
    }
    window = make_window(qapp, service)
    try:
        container = window.lifecycle
        container.store.upsert_model(external)
        called: list[str] = []
        for name in ("start_model", "stop_model", "uninstall_model", "submit_existing_gguf"):
            monkeypatch.setattr(container.engine, name, lambda *a, _n=name, **k: called.append(_n))
        page = open_plaza(qapp, window)
        qapp.processEvents()
        assert page._managed_ggufs == []
        assert page._discovered_gguf == []
        assert "本机托管模型" not in all_text(page)
        assert "运行引擎（llama.cpp）" not in all_text(page), "无本机 GGUF 时不显示引擎引导"
        assert find_button(page, "交给平台托管") is None
        assert find_button(page, "启动") is None
        assert find_button(page, "停止") is None
        assert container.store.get_model(external["uid"]) is not None
        assert called == []
    finally:
        window.close()
        qapp.processEvents()


def test_simple_external_port_conflict_error_is_friendly_and_actionable(
    qapp: Any, service: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolate_hardware_detection(monkeypatch)
    gguf = tmp_path / "model.gguf"
    gguf.write_bytes(b"GGUF")
    window = make_window(qapp, service)
    try:
        page = open_plaza(qapp, window)
        monkeypatch.setattr(
            "local_ai_hub.desktop.pages.simple.QFileDialog.getOpenFileName",
            lambda *a, **k: (str(gguf), "GGUF 模型 (*.gguf)"),
        )
        find_button(page, "选择电脑里的 GGUF 文件").click()  # type: ignore[union-attr]
        wait_until(qapp, lambda: page._selected_gguf is not None)
        qapp.processEvents()
        window.confirm = lambda *a, **k: True  # type: ignore[method-assign]
        monkeypatch.setattr(
            window.lifecycle.engine,
            "submit_existing_gguf",
            lambda **kwargs: (_ for _ in ()).throw(RuntimeError("端口 18640 已被外部进程占用")),
        )
        selected = find_obj(page, "selectedGgufCard")
        find_button(selected, "交给平台托管").click()  # type: ignore[union-attr]
        wait_until(qapp, lambda: bool(page._host_errors))
        qapp.processEvents()
        selected = find_obj(page, "selectedGgufCard")
        text = all_text(selected)
        assert "端口已被其他服务占用" in text
        assert "不会接管" in text
        assert "端口 18640 已被外部进程占用" in text
        assert page._selected_gguf is not None
    finally:
        window.close()
        qapp.processEvents()
