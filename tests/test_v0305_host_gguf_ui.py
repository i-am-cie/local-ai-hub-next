"""v0.30.5 C 线 UI 集成测试：已有 GGUF 由本机受信 llama.cpp 托管入口。

覆盖：
- 复杂模式模型库：扫描接入的本地 GGUF 出现「用平台托管」入口；外部已运行服务
  不被接管、不出现托管/启动入口；托管动作调用 engine.submit_existing_gguf；
  失败/缺少受信 llama.cpp 等错误在卡片与提示中可见；托管型 GGUF 卸载只移除登记。
- 简单模式模型广场：同一批本机 GGUF 出现「交给平台托管」入口并走同一显式托管接口。
- 不下载模型、不启动真实 llama-server；全部状态由隔离 store 记录与 fake engine 构造。
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

from local_ai_hub.desktop.main_window import MainWindow  # noqa: E402
from local_ai_hub.desktop.pages.models import ModelsPage  # noqa: E402
from local_ai_hub.desktop.pages.simple import SimpleDownloadsPage  # noqa: E402
from local_ai_hub.desktop.widgets import gguf_candidate_path, is_external_service  # noqa: E402
from local_ai_hub.lifecycle.services.settings_service import SettingsService  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication(["local-ai-hub-host-gguf-tests"])
    return app


def wait_until(qapp: QApplication, predicate, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate(), "wait_until timed out"


def make_window(qapp: QApplication, service, mode: str) -> MainWindow:
    SettingsService(service.paths.data_dir / "lifecycle" / "settings.json").set_mode(mode)
    window = MainWindow(service)
    window.show()
    qapp.processEvents()
    return window


def _seed_records(container, tmp_path: Path) -> dict[str, dict[str, Any]]:
    gguf_dir = tmp_path / "gguf-model-dir"
    already_dir = tmp_path / "already-dir"
    gguf_dir.mkdir(parents=True, exist_ok=True)
    already_dir.mkdir(parents=True, exist_ok=True)
    records: dict[str, dict[str, Any]] = {
        "hostable": {
            "uid": "local:gguf:demo-gguf",
            "model_id": "demo-gguf",
            "name": "Demo GGUF 0.5B",
            "category": "text",
            "source": "discovered",
            "runtime": "gguf",
            "runtime_model": "demo-gguf.gguf",
            "status": "available",
            "endpoint": None,
            "install_path": str(gguf_dir),
            "metadata": {"files": ["demo-gguf.gguf"]},
        },
        "already": {
            "uid": "local:gguf:already-gguf",
            "model_id": "already-gguf",
            "name": "Already Hosted GGUF",
            "category": "text",
            "source": "discovered",
            "runtime": "gguf",
            "runtime_model": "already.gguf",
            "status": "available",
            "endpoint": None,
            "install_path": str(already_dir),
            "metadata": {"files": ["already.gguf"]},
        },
        "external": {
            "uid": "local:llamacpp:external-svc",
            "model_id": "external-svc",
            "name": "外部 llama.cpp 服务",
            "category": "text",
            "source": "discovered",
            "runtime": "llamacpp",
            "status": "running",
            "endpoint": "http://127.0.0.1:18640",
            "install_path": "",
            "metadata": {},
        },
        "hosted_managed": {
            "uid": "managed:hosted-gguf",
            "model_id": "hosted-gguf",
            "name": "已托管 GGUF",
            "category": "text",
            "source": "managed",
            "runtime": "llamacpp",
            "status": "stopped",
            "endpoint": None,
            "metadata": {
                "existing_gguf": True,
                "existing_model_uid": "local:gguf:already-gguf",
                "gguf_path": str(already_dir / "already.gguf"),
            },
        },
        "ollama_managed": {
            "uid": "managed:ollama-normal",
            "model_id": "ollama-normal",
            "name": "Ollama 模型",
            "category": "text",
            "source": "managed",
            "runtime": "ollama",
            "status": "stopped",
            "endpoint": None,
            "metadata": {},
        },
    }
    for record in records.values():
        container.store.upsert_model(record)
    return records


def _find_button(page: Any, text: str) -> QPushButton | None:
    for btn in page.findChildren(QPushButton):
        if btn.text() == text:
            return btn
    return None


def _all_button_texts(page: Any) -> list[str]:
    return [btn.text() for btn in page.findChildren(QPushButton)]


# ------------------------------------------------------------- detection unit
def test_gguf_candidate_path_detects_hostable_and_excludes_external() -> None:
    gguf_dir = Path("C:/models/demo")
    hostable = {
        "source": "discovered",
        "runtime": "gguf",
        "install_path": str(gguf_dir),
        "runtime_model": "demo.gguf",
        "metadata": {"files": ["demo.gguf"]},
    }
    assert gguf_candidate_path(hostable).endswith("demo.gguf")

    external = {
        "source": "discovered",
        "runtime": "llamacpp",
        "endpoint": "http://127.0.0.1:18640",
    }
    assert gguf_candidate_path(external) is None
    assert is_external_service(external) is True

    ollama_external = {"source": "discovered", "runtime": "ollama", "endpoint": "http://127.0.0.1:11434"}
    assert gguf_candidate_path(ollama_external) is None
    assert is_external_service(ollama_external) is True

    comfyui = {"source": "discovered", "runtime": "comfyui", "install_path": "C:/models"}
    assert gguf_candidate_path(comfyui) is None


# ------------------------------------------------------------- complex models
def test_complex_models_shows_host_entry_only_for_local_gguf(qapp, service, monkeypatch, tmp_path) -> None:
    window = make_window(qapp, service, "complex")
    try:
        _seed_records(window.lifecycle, tmp_path)
        window.navigate("models")
        page = window.pages["models"]
        assert isinstance(page, ModelsPage)
        wait_until(qapp, lambda: page._loaded)
        qapp.processEvents()

        # 本地 GGUF 出现托管入口；外部服务不出现。
        host_btn = _find_button(page, "用平台托管")
        assert host_btn is not None, "扫描到的本地 GGUF 应提供托管入口"
        assert "用平台托管" in _all_button_texts(page)

        # 托管型 GGUF 与普通 Ollama 托管记录的卸载文案区分。
        remove_reg_btn = _find_button(page, "移除登记")
        uninstall_btn = _find_button(page, "卸载")
        assert remove_reg_btn is not None, "受信 llama.cpp 托管记录卸载应显示「移除登记」"
        assert uninstall_btn is not None, "普通托管记录仍显示「卸载」"
    finally:
        window.close()
        qapp.processEvents()


def test_complex_host_action_calls_existing_gguf_interface(qapp, service, monkeypatch, tmp_path) -> None:
    window = make_window(qapp, service, "complex")
    try:
        records = _seed_records(window.lifecycle, tmp_path)
        calls: list[dict[str, Any]] = []

        def fake_submit(model_uid=None, model_path=None, options=None):
            calls.append({"model_uid": model_uid, "model_path": model_path, "options": options})
            return {"id": "dep-host-1"}

        monkeypatch.setattr(window.lifecycle.engine, "submit_existing_gguf", fake_submit)
        # 显式确认弹窗自动同意（测试环境不弹出真实模态框）。
        window.confirm = lambda *a, **k: True  # type: ignore[method-assign]

        window.navigate("models")
        page = window.pages["models"]
        wait_until(qapp, lambda: page._loaded)
        qapp.processEvents()

        host_btn = _find_button(page, "用平台托管")
        assert host_btn is not None
        host_btn.click()
        wait_until(qapp, lambda: calls)
        assert calls == [{"model_uid": records["hostable"]["uid"], "model_path": None, "options": {}}]
        # 记录托管走 model_uid；引擎自行解析 GGUF 路径，UI 不重复传 path。
    finally:
        window.close()
        qapp.processEvents()


def test_complex_host_error_shown_on_card_and_toast(qapp, service, monkeypatch, tmp_path) -> None:
    window = make_window(qapp, service, "complex")
    try:
        records = _seed_records(window.lifecycle, tmp_path)
        missing = "未检测到受信 llama.cpp server：llama-server.exe 不存在"

        def fake_submit(model_uid=None, model_path=None, options=None):
            raise RuntimeError(missing)

        monkeypatch.setattr(window.lifecycle.engine, "submit_existing_gguf", fake_submit)
        window.confirm = lambda *a, **k: True  # type: ignore[method-assign]

        window.navigate("models")
        page = window.pages["models"]
        wait_until(qapp, lambda: page._loaded)
        qapp.processEvents()

        host_btn = _find_button(page, "用平台托管")
        assert host_btn is not None
        host_btn.click()
        uid = records["hostable"]["uid"]
        wait_until(qapp, lambda: uid in page._errors)
        qapp.processEvents()

        assert missing in page._errors[uid]
        card_text = " ".join(lbl.text() for lbl in page.findChildren(QLabel))
        assert "错误：" in card_text
        assert missing in card_text
    finally:
        window.close()
        qapp.processEvents()


def test_complex_external_service_card_note_explains_no_takeover(qapp, service, tmp_path) -> None:
    window = make_window(qapp, service, "complex")
    try:
        _seed_records(window.lifecycle, tmp_path)
        window.navigate("models")
        page = window.pages["models"]
        wait_until(qapp, lambda: page._loaded)
        qapp.processEvents()
        labels = " ".join(lbl.text() for lbl in page.findChildren(QLabel))
        assert "不接管" in labels
    finally:
        window.close()
        qapp.processEvents()


# ------------------------------------------------------------- simple plaza
def test_simple_plaza_shows_host_entry_and_calls_interface(qapp, service, monkeypatch, tmp_path) -> None:
    window = make_window(qapp, service, "simple")
    try:
        records = _seed_records(window.lifecycle, tmp_path)
        calls: list[dict[str, Any]] = []

        def fake_submit(model_uid=None, model_path=None, options=None):
            calls.append({"model_uid": model_uid, "model_path": model_path})
            return {"id": "dep-simple-1"}

        monkeypatch.setattr(window.lifecycle.engine, "submit_existing_gguf", fake_submit)
        window.confirm = lambda *a, **k: True  # type: ignore[method-assign]

        window.navigate("model_plaza")
        page = window.pages["model_plaza"]
        assert isinstance(page, SimpleDownloadsPage)
        wait_until(qapp, lambda: page._loaded)
        qapp.processEvents()

        host_btn = _find_button(page, "交给平台托管")
        assert host_btn is not None, "简单模式广场应为本地 GGUF 提供托管入口"
        host_btn.click()
        wait_until(qapp, lambda: calls)
        assert calls[0]["model_uid"] == records["hostable"]["uid"]
        assert calls[0]["model_path"] is None
    finally:
        window.close()
        qapp.processEvents()


def test_complex_already_hosted_discovered_has_no_conflict_button(qapp, service, monkeypatch, tmp_path) -> None:
    window = make_window(qapp, service, "complex")
    try:
        records = _seed_records(window.lifecycle, tmp_path)
        calls: list[dict[str, Any]] = []

        def fake_submit(model_uid=None, model_path=None, options=None):
            calls.append({"model_uid": model_uid})
            return {"id": "dep-x"}

        monkeypatch.setattr(window.lifecycle.engine, "submit_existing_gguf", fake_submit)
        window.confirm = lambda *a, **k: True  # type: ignore[method-assign]

        window.navigate("models")
        page = window.pages["models"]
        wait_until(qapp, lambda: page._loaded)
        qapp.processEvents()

        host_btns = [b for b in page.findChildren(QPushButton) if b.text() == "用平台托管"]
        # 仅未托管的本地 GGUF 保留托管入口；已托管的扫描条目不再出现冲突按钮。
        assert len(host_btns) == 1
        labels = " ".join(lbl.text() for lbl in page.findChildren(QLabel))
        assert "已由平台托管" in labels
        assert records["already"]["uid"] in page._hosted_disc_uids
        # 已托管条目不产生托管调用。
        assert all(c["model_uid"] != records["already"]["uid"] for c in calls)
    finally:
        window.close()
        qapp.processEvents()


def test_simple_already_hosted_discovered_shows_disabled_state(qapp, service, monkeypatch, tmp_path) -> None:
    window = make_window(qapp, service, "simple")
    try:
        records = _seed_records(window.lifecycle, tmp_path)
        calls: list[dict[str, Any]] = []

        def fake_submit(model_uid=None, model_path=None, options=None):
            calls.append({"model_uid": model_uid})
            return {"id": "dep-s"}

        monkeypatch.setattr(window.lifecycle.engine, "submit_existing_gguf", fake_submit)
        window.confirm = lambda *a, **k: True  # type: ignore[method-assign]

        window.navigate("model_plaza")
        page = window.pages["model_plaza"]
        wait_until(qapp, lambda: page._loaded)
        qapp.processEvents()

        disabled_done = [b for b in page.findChildren(QPushButton) if b.text() == "已由平台托管" and not b.isEnabled()]
        assert disabled_done, "已托管条目应显示禁用的「已由平台托管」按钮"
        host_btns = [b for b in page.findChildren(QPushButton) if b.text() == "交给平台托管"]
        assert len(host_btns) == 1
        assert records["already"]["uid"] in page._hosted_disc_uids
        assert all(c["model_uid"] != records["already"]["uid"] for c in calls)
    finally:
        window.close()
        qapp.processEvents()


def test_simple_plaza_host_error_is_friendly_and_visible(qapp, service, monkeypatch, tmp_path) -> None:
    window = make_window(qapp, service, "simple")
    try:
        records = _seed_records(window.lifecycle, tmp_path)
        missing = "未检测到受信 llama.cpp server：llama-server.exe 不存在"

        def fake_submit(model_uid=None, model_path=None, options=None):
            raise RuntimeError(missing)

        monkeypatch.setattr(window.lifecycle.engine, "submit_existing_gguf", fake_submit)
        window.confirm = lambda *a, **k: True  # type: ignore[method-assign]

        window.navigate("model_plaza")
        page = window.pages["model_plaza"]
        wait_until(qapp, lambda: page._loaded)
        qapp.processEvents()

        host_btn = _find_button(page, "交给平台托管")
        assert host_btn is not None
        host_btn.click()
        uid = records["hostable"]["uid"]
        wait_until(qapp, lambda: uid in page._host_errors)
        qapp.processEvents()
        # 原始后端错误仍保留在状态里；渲染时走托管专属分类。
        assert missing in page._host_errors[uid]
        labels = " ".join(lbl.text() for lbl in page.findChildren(QLabel))
        assert "错误：" in labels
        # 缺少 llama.cpp 不能被泛化成「缺少需要的模型」。
        assert "没有找到可用的 llama.cpp" in labels
        assert "缺少需要的模型" not in labels
    finally:
        window.close()
        qapp.processEvents()


def test_hosting_error_classifies_runtime_and_port() -> None:
    from local_ai_hub.desktop.pages.simple import hosting_error

    runtime_msg = "未检测到受信 llama.cpp（llama-server.exe）；请在设置中指定 llama.cpp 目录或设置 LLAMA_CPP_DIR。"
    runtime_tip = hosting_error(runtime_msg)
    assert "没有找到可用的 llama.cpp" in runtime_tip
    assert "缺少需要的模型" not in runtime_tip

    port_msg = "端口 18640 已被外部 llama.cpp 服务占用，本平台不会接管；请释放端口或更换端口。"
    port_tip = hosting_error(port_msg)
    assert "端口" in port_tip and "不会接管" in port_tip
    assert "缺少需要的模型" not in port_tip
