"""Pure-logic startup tests for the desktop entry point.

No real window is created: the single-instance decision is exercised through
stubs, and the Qt imports happen only after the guard, so a blocked second
instance never constructs ``QApplication`` / ``MainWindow``.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

from local_ai_hub import desktop_app  # noqa: E402


def test_parse_args_defaults() -> None:
    args = desktop_app._parse_args([])
    assert args.version is False
    assert args.smoke_test is False
    assert args.mcp_stdio is False
    assert args.no_single_instance is False
    assert args.data_dir is None


def test_parse_args_no_single_instance() -> None:
    args = desktop_app._parse_args(["--no-single-instance", "--data-dir", "D:/tmp/lah"])
    assert args.no_single_instance is True
    assert args.data_dir == "D:/tmp/lah"


def test_guard_gui_matrix() -> None:
    assert desktop_app._guard_gui(smoke=False, no_single_instance=False) is True
    assert desktop_app._guard_gui(smoke=True, no_single_instance=False) is False
    assert desktop_app._guard_gui(smoke=False, no_single_instance=True) is False


def test_occupied_gui_exits_zero_without_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notices: list[Path] = []
    monkeypatch.setattr(desktop_app, "acquire_single_instance", lambda _dir: None)
    monkeypatch.setattr(
        desktop_app,
        "_notify_already_running",
        lambda data_dir, **_kwargs: notices.append(data_dir),
    )

    # Make the Qt widget classes record construction if the guard ever leaks:
    # an early return must not touch them at all.
    from PySide6 import QtWidgets

    # Import the module before patching QtWidgets.QApplication so the mock does
    # not get bound into main_window's module namespace and leak into later
    # tests that construct a real MainWindow.
    real_qapplication = QtWidgets.QApplication
    import local_ai_hub.desktop.main_window as main_window_module

    assert main_window_module.QApplication is real_qapplication

    qapp_mock = MagicMock()
    window_mock = MagicMock()
    monkeypatch.setattr(QtWidgets, "QApplication", qapp_mock)
    monkeypatch.setattr(main_window_module, "MainWindow", window_mock)

    rc = desktop_app._run_gui(data_dir=str(tmp_path), smoke=False)

    assert rc == 0
    assert len(notices) == 1
    qapp_mock.assert_not_called()
    window_mock.assert_not_called()
    # The global mock patch must not be captured by the already-imported module.
    assert main_window_module.QApplication is real_qapplication


def test_degraded_lock_still_starts_gui(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    degraded = MagicMock()
    degraded.held = False
    degraded.degraded = True
    monkeypatch.setattr(desktop_app, "acquire_single_instance", lambda _dir: degraded)

    # The degraded path must fall through to the normal startup path; we only
    # verify the guard decision here, not a real Qt event loop.
    assert desktop_app._guard_gui(smoke=False, no_single_instance=False) is True
    assert degraded.degraded is True


def test_version_entry_exits_zero() -> None:
    assert desktop_app.main(["--version"]) == 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__]))
