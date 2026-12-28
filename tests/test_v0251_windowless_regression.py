"""v0.25.1 regression tests: no visible console windows from runtime helpers.

v0.25.0's ``feedback/store.py::_restrict_file_acl`` ran ``icacls`` without
``hidden_subprocess_kwargs``, so every time the feedback store opened (app
startup / opening the feedback page) Windows flashed a console window.  These
tests pin the hidden flags and audit the remaining launch surfaces: generated
update ``.bat`` helpers, installer shortcuts/post-install checks and desktop
pages opening local paths.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_hub import app_update
from local_ai_hub.feedback import service as feedback_service
from local_ai_hub.feedback import store as feedback_store
from local_ai_hub.winproc import CREATE_NO_WINDOW, STARTF_USESHOWWINDOW, SW_HIDE

REPO_ROOT = Path(__file__).resolve().parents[1]
DETACHED_PROCESS = 0x00000008


def _assert_hidden_kwargs(kwargs: dict[str, Any]) -> None:
    if os.name != "nt":
        return
    assert kwargs["creationflags"] & CREATE_NO_WINDOW
    assert not (kwargs["creationflags"] & DETACHED_PROCESS)
    startupinfo = kwargs["startupinfo"]
    assert startupinfo.dwFlags & STARTF_USESHOWWINDOW
    assert startupinfo.wShowWindow == SW_HIDE


# --------------------------------------------------------------- feedback ACL
def test_feedback_restrict_file_acl_icacls_is_hidden(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "feedback.db"
    target.write_bytes(b"")
    captured: list[dict[str, Any]] = []

    def fake_run(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured.append({"args": args, "kwargs": kwargs})
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setenv("USERNAME", os.environ.get("USERNAME") or "tester")
    monkeypatch.setattr(feedback_store.subprocess, "run", fake_run)
    feedback_store._restrict_file_acl(target)

    if os.name != "nt":
        assert captured == []
        return
    assert len(captured) == 1
    cmd = list(captured[0]["args"][0])
    assert cmd[0] == "icacls"
    assert cmd[1] == str(target)
    assert "/inheritance:r" in cmd
    assert not captured[0]["kwargs"].get("shell")
    _assert_hidden_kwargs(captured[0]["kwargs"])


def test_feedback_store_init_acl_calls_are_hidden(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Opening feedback.db (and its WAL sidecars) must never flash a console."""

    captured: list[dict[str, Any]] = []

    def fake_run(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured.append({"args": args, "kwargs": kwargs})
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setenv("USERNAME", os.environ.get("USERNAME") or "tester")
    monkeypatch.setattr(feedback_store.subprocess, "run", fake_run)
    store = feedback_store.FeedbackStore(tmp_path / "feedback.db")
    try:
        pass
    finally:
        store.close()

    if os.name != "nt":
        assert captured == []
        return
    assert captured, "FeedbackStore.__init__ should tighten ACL for the SQLite file(s)"
    for call in captured:
        assert list(call["args"][0])[0] == "icacls"
        _assert_hidden_kwargs(call["kwargs"])


def test_feedback_service_startup_acl_is_hidden(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: list[dict[str, Any]] = []

    def fake_run(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured.append({"args": args, "kwargs": kwargs})
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setenv("USERNAME", os.environ.get("USERNAME") or "tester")
    monkeypatch.setattr(feedback_store.subprocess, "run", fake_run)
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    service = feedback_service.FeedbackService(tmp_path)
    try:
        pass
    finally:
        service.close()

    if os.name != "nt":
        assert captured == []
        return
    assert captured
    for call in captured:
        _assert_hidden_kwargs(call["kwargs"])


# ----------------------------------------------------- update script helpers
def test_update_scripts_keep_child_processes_hidden(tmp_path: Path) -> None:
    target = tmp_path / "LocalAIHub.exe"
    target.write_bytes(b"")
    package = tmp_path / "LocalAIHub-Setup-1.0.0.exe"
    package.write_bytes(b"")
    backup = tmp_path / "LocalAIHub.exe.bak"

    replace_script = app_update.build_apply_script(package_path=package, target_exe=target, backup_path=backup)
    setup_script = app_update.build_apply_setup_script(
        setup_path=package,
        target_exe=target,
        install_dir=tmp_path / "app",
        data_dir=tmp_path / "data",
        log_path=tmp_path / "apply_update.log",
        old_version="0.25.0",
        new_version="0.25.1",
    )
    for label, script in (("replace", replace_script), ("setup", setup_script)):
        for line in script.splitlines():
            stripped = line.strip()
            if 'start ""' in stripped and not stripped.startswith((">", "echo")):
                assert 'start "" /B ' in stripped, f"{label}: visible start command: {stripped}"
            if "powershell" in stripped.lower() and "echo" not in stripped:
                assert "-WindowStyle Hidden" in stripped, f"{label}: visible powershell: {stripped}"
            if "Start-Process" in stripped:
                assert "-WindowStyle Hidden" in stripped, f"{label}: visible Start-Process: {stripped}"
            assert "cmd.exe /k" not in stripped.lower()
            assert "cmd /k" not in stripped.lower()


def _iss_section(iss: str, name: str) -> list[str]:
    lines: list[str] = []
    active = False
    for raw in iss.splitlines():
        line = raw.strip()
        if line.startswith("["):
            active = line == f"[{name}]"
            continue
        if active and line and not line.startswith(";"):
            lines.append(line)
    return lines


def test_installer_shortcuts_and_postinstall_do_not_open_console() -> None:
    iss = (REPO_ROOT / "installer" / "LocalAIHub.iss").read_text(encoding="utf-8")
    icon_lines = _iss_section(iss, "Icons")
    assert icon_lines, "installer should define shortcuts"
    targets = []
    for line in icon_lines:
        assert "Filename:" in line, line
        filename = line.split("Filename:", 1)[1].split(";", 1)[0].strip().strip('"')
        targets.append(filename)
        assert filename in ("{app}\\LocalAIHub.exe", "{uninstallexe}"), line
        assert ".bat" not in line.lower() and ".cmd" not in line.lower() and ".ps1" not in line.lower()
    assert "{app}\\LocalAIHub.exe" in targets
    assert "{autodesktop}\\Local AI Hub" in "\n".join(icon_lines)
    run_lines = _iss_section(iss, "Run")
    assert run_lines
    for line in run_lines:
        assert line.startswith('Filename: "{app}\\LocalAIHub.exe"'), line
        assert "postinstall" in line.lower() or "skipifsilent" in line.lower(), line
    # post-install --security-status check runs hidden (Exec with SW_HIDE).
    assert "--security-status" in iss
    assert "SW_HIDE" in iss


# -------------------------------------------------- desktop / runtime audit
def _iter_py(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def test_no_other_process_launch_apis_in_runtime_source() -> None:
    """Scan for launch APIs that bypass the hidden-subprocess helper."""

    errors: list[str] = []
    src = REPO_ROOT / "src" / "local_ai_hub"
    for path in _iter_py(src):
        rel = path.relative_to(REPO_ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in {
                "QProcess",
                "startDetached",
                "create_subprocess_exec",
                "create_subprocess_shell",
                "getoutput",
                "getstatusoutput",
            }:
                errors.append(f"{rel}:{node.lineno}: forbidden launcher {name}")
            if name == "startfile":
                errors.append(f"{rel}:{node.lineno}: forbidden os.startfile")
            if name == "open" and isinstance(func, ast.Attribute):
                owner = getattr(func.value, "id", "")
                if owner == "webbrowser" and rel != "src/local_ai_hub/lifecycle/cli.py":
                    errors.append(f"{rel}:{node.lineno}: webbrowser.open outside CLI")
            if name == "open_local_path" and node.args:
                arg = node.args[0]
                if (
                    isinstance(arg, ast.Constant)
                    and isinstance(arg.value, str)
                    and arg.value.lower().endswith((".bat", ".cmd", ".ps1", ".vbs"))
                ):
                    errors.append(f"{rel}:{node.lineno}: open_local_path target is a script: {arg.value}")
    assert not errors, "\n".join(errors)


def test_desktop_local_file_opens_only_open_directories_or_docs() -> None:
    """``QUrl.fromLocalFile`` targets in desktop pages must not be script files."""

    offenders: list[str] = []
    desktop = REPO_ROOT / "src" / "local_ai_hub" / "desktop"
    for path in _iter_py(desktop):
        text = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(text, filename=str(path))):
            if not isinstance(node, ast.Call):
                continue
            src = ast.unparse(node)
            if "fromLocalFile" not in src:
                continue
            if any(bad in src.lower() for bad in (".bat", ".cmd", ".ps1", ".vbs")):
                offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()}:{node.lineno}: {src}")
    assert not offenders, "\n".join(offenders)
