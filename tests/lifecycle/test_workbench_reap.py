"""Reap / port-conflict regression tests for the workbench & ComfyUI adapter.

No real process is launched: the ProcessManager and TCP/HTTP helpers are
monkeypatched, and no real ComfyUI / model download happens.  Covers:

* ``enter_comfyui`` must reap the just-started child when health check times out
  or the process exits early, and must not persist a stale owned record.
* The adapter must fast-fail when the target port is occupied by a non-healthy
  service instead of spawning a doomed second instance, and must reap the child
  if the post-start health check never becomes ready.
"""

from __future__ import annotations

import threading

import pytest

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.deploy.adapters import comfyui as comfyui_mod
from local_ai_hub.lifecycle.deploy.adapters.comfyui import ComfyUIAdapter
from local_ai_hub.lifecycle.deploy.context import DeployContext, DeployError
from local_ai_hub.lifecycle.services import workbench as wb_mod
from local_ai_hub.lifecycle.services.workbench import WorkbenchError
from .test_deploy_engine import StubHardwareDetector


@pytest.fixture
def wb_container(app_paths):
    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    yield container
    container.close()


def _make_fake_comfyui(tmp_path):
    root = tmp_path / "ComfyUI"
    (root / "models").mkdir(parents=True)
    (root / "main.py").write_text("print('fake comfy')\n", encoding="utf-8")
    embedded = tmp_path / "python_embeded"
    embedded.mkdir()
    (embedded / "python.exe").write_bytes(b"fake")
    return root


def _install_fake_pm(container, calls: list, running: bool):
    pm = container.workbench._proc

    def fake_start(key, args, *, cwd=None, log_path=None, env=None):
        calls.append(("start", key))
        return 4321

    def fake_stop_key(key, timeout=8.0):
        calls.append(("stop_key", key))
        return True

    pm.start_background = fake_start  # type: ignore[attr-defined]
    pm.stop_key = fake_stop_key  # type: ignore[attr-defined]
    pm.is_running = lambda key: running  # type: ignore[attr-defined]


def test_enter_comfyui_timeout_reaps_orphan_and_keeps_no_owned_record(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    wb_container.settings.update(
        {"workbench": {"comfyui_dir": str(root), "comfyui_port": 8199, "comfyui_autostart": True}}
    )
    calls: list = []
    _install_fake_pm(wb_container, calls, running=True)
    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: False)
    monkeypatch.setattr(wb_mod, "port_in_use", lambda port: False)

    with pytest.raises(WorkbenchError, match="超时"):
        wb_container.workbench.enter_comfyui(wait_seconds=0.2)

    # The just-started child must have been stopped, and no stale owned record kept.
    assert ("stop_key", "comfyui-8199") in calls
    assert wb_container.workbench._load_owned() is None


def test_enter_comfyui_early_exit_reaps_child(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    wb_container.settings.update(
        {"workbench": {"comfyui_dir": str(root), "comfyui_port": 8199, "comfyui_autostart": True}}
    )
    calls: list = []
    _install_fake_pm(wb_container, calls, running=False)
    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: False)
    monkeypatch.setattr(wb_mod, "port_in_use", lambda port: False)

    with pytest.raises(WorkbenchError, match="提前退出"):
        wb_container.workbench.enter_comfyui(wait_seconds=0.2)

    assert ("stop_key", "comfyui-8199") in calls
    assert wb_container.workbench._load_owned() is None


# --------------------------------------------------------------------- adapter
def _context(app_paths, settings: dict) -> DeployContext:
    return DeployContext(
        deployment_id="dep-reap-test",
        model={"id": "fake-sdxl", "name": "Fake SDXL"},
        paths=app_paths,
        settings=settings,
        options={},
        runner=object(),
        pm=None,
        log=lambda _msg: None,
        progress=lambda _pct, _msg=None: None,
        cancel_event=threading.Event(),
    )


class _FakePM:
    def __init__(self):
        self.calls: list = []

    def start_background(self, key, args, *, cwd=None, log_path=None, env=None):
        self.calls.append(("start", key))
        return 321

    def stop_key(self, key, timeout=8.0):
        self.calls.append(("stop_key", key))
        return True


def test_adapter_start_service_fast_fails_on_occupied_port(app_paths, tmp_path, monkeypatch):
    root = tmp_path / "ComfyUI"
    root.mkdir()
    (root / "main.py").write_text("# fake comfy\n", encoding="utf-8")
    adapter = ComfyUIAdapter()
    pm = _FakePM()
    ctx = _context(app_paths, {"workbench": {"comfyui_port": 8199}})
    ctx.pm = pm
    monkeypatch.setattr(comfyui_mod, "port_in_use", lambda port: True)

    with pytest.raises(DeployError, match="端口 8199 已被占用"):
        adapter._start_service(ctx, root, 8199)

    assert not [c for c in pm.calls if c[0] == "start"]


def test_adapter_ensure_service_fast_fails_on_occupied_port(app_paths, tmp_path, monkeypatch):
    root = tmp_path / "ComfyUI"
    (root / "models" / "checkpoints").mkdir(parents=True)
    (root / "main.py").write_text("# fake comfy\n", encoding="utf-8")
    adapter = ComfyUIAdapter()
    pm = _FakePM()
    record = {
        "uid": "managed:fake-sdxl",
        "runtime": "comfyui",
        "endpoint": "http://127.0.0.1:8199",
        "port": 8199,
        "metadata": {"comfyui_root": str(root), "comfyui_python": "python"},
    }
    monkeypatch.setattr(comfyui_mod, "port_in_use", lambda port: True)

    with pytest.raises(DeployError, match="端口 8199 已被占用"):
        adapter._ensure_service_for_record(record, app_paths, pm, {"workbench": {"comfyui_port": 8199}})

    assert not [c for c in pm.calls if c[0] == "start"]


def test_adapter_ensure_service_reaps_child_when_health_check_times_out(app_paths, tmp_path, monkeypatch):
    root = tmp_path / "ComfyUI"
    (root / "models" / "checkpoints").mkdir(parents=True)
    (root / "main.py").write_text("# fake comfy\n", encoding="utf-8")
    adapter = ComfyUIAdapter()
    pm = _FakePM()
    record = {
        "uid": "managed:fake-sdxl",
        "runtime": "comfyui",
        "endpoint": "http://127.0.0.1:8199",
        "port": 8199,
        "metadata": {"comfyui_root": str(root), "comfyui_python": "python"},
    }
    monkeypatch.setattr(comfyui_mod, "port_in_use", lambda port: False)
    monkeypatch.setattr(comfyui_mod, "http_ok", lambda url, timeout=2: False)
    monkeypatch.setattr(comfyui_mod, "wait_until", lambda fn, **kwargs: False)

    ok, pid = adapter._ensure_service_for_record(
        record, app_paths, pm, {"workbench": {"comfyui_port": 8199}}
    )

    assert ok is False and pid is None
    assert ("stop_key", "comfyui-8199") in pm.calls
