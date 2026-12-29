"""Regression tests for per-data-dir single-instance QLocalServer/QLocalSocket wake IPC.

Covers the tray-hidden white-screen bug: the second launch must ask the GUI
thread to call ``MainWindow.show_main_window()`` over IPC, and the raw Win32
fallback must never call ``ShowWindowAsync`` on a hidden window.
"""

from __future__ import annotations

import ctypes
import os
import time
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from local_ai_hub import instance  # noqa: E402
from local_ai_hub.instance import (  # noqa: E402
    IPC_ACK_ERROR,
    IPC_ACK_OK,
    SingleInstanceIPCServer,
    instance_ipc_name,
    send_show_command,
)


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    return QApplication.instance() or QApplication(["local-ai-hub-ipc-tests"])


def test_ipc_name_is_deterministic_and_data_dir_scoped(tmp_path: Path) -> None:
    left = tmp_path / "left"
    right = tmp_path / "right"
    assert instance_ipc_name(left) == instance_ipc_name(left)
    assert instance_ipc_name(left) != instance_ipc_name(right)
    assert instance_ipc_name(left).startswith(instance.IPC_NAME_PREFIX)
    assert len(instance_ipc_name(left)) < 80


def test_ipc_server_delivers_show_and_ack(qapp: QApplication, tmp_path: Path) -> None:
    hits: list[int] = []
    server = SingleInstanceIPCServer(tmp_path, lambda: hits.append(1))
    assert server.start() is True
    assert server.is_listening is True
    assert server.start() is True  # idempotent
    try:
        assert send_show_command(tmp_path, timeout_ms=1200) is True
        qapp.processEvents()
        assert hits == [1]
        # Repeated wake-ups keep working until the server shuts down.
        assert send_show_command(tmp_path, timeout_ms=1200) is True
        qapp.processEvents()
        assert hits == [1, 1]
    finally:
        server.stop()
    assert server.is_listening is False
    server.stop()  # idempotent
    assert send_show_command(tmp_path, timeout_ms=150) is False


def test_ipc_server_restarts_after_stop(qapp: QApplication, tmp_path: Path) -> None:
    hits: list[int] = []
    server = SingleInstanceIPCServer(tmp_path, lambda: hits.append(1))
    assert server.start() is True
    server.stop()
    assert server.start() is True
    try:
        assert send_show_command(tmp_path, timeout_ms=1200) is True
        qapp.processEvents()
        assert hits == [1]
    finally:
        server.stop()


def test_ipc_callback_failure_reports_error_without_retry_loop(qapp: QApplication, tmp_path: Path) -> None:
    calls: list[int] = []

    def broken() -> None:
        calls.append(1)
        raise RuntimeError("show failed")

    server = SingleInstanceIPCServer(tmp_path, broken)
    assert server.start() is True
    try:
        started = time.monotonic()
        assert send_show_command(tmp_path, timeout_ms=1200) is False
        assert time.monotonic() - started < 1.0, "error ack should fail fast instead of retrying until timeout"
        qapp.processEvents()
        assert calls == [1], "error ack must not cause repeated callback invocations"
    finally:
        server.stop()


def test_ipc_invalid_command_gets_error_ack(qapp: QApplication, tmp_path: Path) -> None:
    from PySide6.QtNetwork import QLocalSocket

    hits: list[int] = []
    server = SingleInstanceIPCServer(tmp_path, lambda: hits.append(1))
    assert server.start() is True
    try:
        sock = QLocalSocket()
        sock.connectToServer(instance_ipc_name(tmp_path))
        assert sock.waitForConnected(800)
        sock.write(b"ping\n")
        sock.flush()
        ack = bytearray()
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and b"\n" not in ack:
            qapp.processEvents()
            if sock.bytesAvailable() > 0:
                ack.extend(bytes(sock.readAll()))
            time.sleep(0.01)
        assert bytes(ack).strip() == IPC_ACK_ERROR.encode("ascii")
        assert hits == []
    finally:
        server.stop()


class _FakeUser32:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int, int]] = []

    def IsIconic(self, hwnd: int) -> bool:
        return hwnd == 2

    def IsWindowVisible(self, hwnd: int) -> bool:
        return hwnd in (1, 2)

    def ShowWindowAsync(self, hwnd: int, cmd: int) -> bool:
        self.calls.append(("show", hwnd, cmd))
        return True

    def BringWindowToTop(self, hwnd: int) -> bool:
        self.calls.append(("top", hwnd, 0))
        return True

    def SetForegroundWindow(self, hwnd: int) -> bool:
        self.calls.append(("fg", hwnd, 0))
        return True


def test_win32_fallback_never_shows_hidden_tray_window() -> None:
    user32 = _FakeUser32()
    selected = [
        (1, 4242, "Local AI Hub — 工作台"),
        (2, 4242, "Local AI Hub — 设置"),
        (3, 4242, "Local AI Hub — 隐藏托盘窗口"),
    ]
    restored = instance._restore_window_handles(user32, selected)
    assert restored == 2
    assert ("show", 1, 5) in user32.calls
    assert ("show", 2, 9) in user32.calls
    assert all(hwnd != 3 for _op, hwnd, _cmd in user32.calls), "hidden window must never receive ShowWindowAsync"


def test_wake_prefers_ipc_and_hidden_only_fallback_returns_false(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Preferred path: IPC succeeds, Win32 enumeration is never touched.
    monkeypatch.setattr(instance, "send_show_command", lambda *_a, **_k: True)
    monkeypatch.setattr(
        instance,
        "_list_titled_windows",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("Win32 fallback must not run after IPC success")),
    )
    assert instance.wake_existing_instance(tmp_path) is True

    # Fallback path: a single hidden window is selected, but must not be shown.
    calls: list[tuple[str, int, int]] = []

    class _HiddenUser32:
        def IsIconic(self, hwnd: int) -> bool:
            return False

        def IsWindowVisible(self, hwnd: int) -> bool:
            return False

        def ShowWindowAsync(self, hwnd: int, cmd: int) -> bool:
            calls.append(("show", hwnd, cmd))
            return True

        def BringWindowToTop(self, hwnd: int) -> bool:
            calls.append(("top", hwnd, 0))
            return True

        def SetForegroundWindow(self, hwnd: int) -> bool:
            calls.append(("fg", hwnd, 0))
            return True

    monkeypatch.setattr(instance, "send_show_command", lambda *_a, **_k: False)
    monkeypatch.setattr(instance.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: _HiddenUser32())
    monkeypatch.setattr(instance, "_list_titled_windows", lambda *_a, **_k: [(3, 4242, "Local AI Hub")])
    monkeypatch.setattr(instance, "_select_instance_windows", lambda *_a, **_k: ([(3, 4242, "Local AI Hub")], []))
    assert instance.wake_existing_instance(tmp_path) is False
    assert calls == []


def test_ipc_server_start_failure_is_graceful(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from PySide6 import QtNetwork

    class _BrokenServer:
        @staticmethod
        def removeServer(_name: str) -> None:
            pass

        def setSocketOptions(self, _option: Any) -> None:
            pass

        def listen(self, _name: str) -> bool:
            return False

        def errorString(self) -> str:  # noqa: N802
            return "mock listen failure"

    monkeypatch.setattr(QtNetwork, "QLocalServer", _BrokenServer)
    server = SingleInstanceIPCServer(tmp_path, lambda: None)
    assert server.start() is False
    assert server.is_listening is False
    server.stop()
    # Ack constants remain ASCII lines as expected by the client parser.
    assert IPC_ACK_OK.encode("ascii") + b"\n"
    assert IPC_ACK_ERROR.encode("ascii") + b"\n"
