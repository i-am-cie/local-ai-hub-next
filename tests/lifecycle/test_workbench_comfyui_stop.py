"""Workbench ComfyUI ownership, explicit stop and write-gate regression tests.

All processes are fakes: identity probes are injected through ``_probe_process``,
the ProcessManager methods are monkeypatched, and no real ComfyUI is launched
or killed.
"""

from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.main import create_app
from local_ai_hub.lifecycle.services import workbench as wb_mod
from local_ai_hub.lifecycle.services.tools import ToolError
from local_ai_hub.lifecycle.services.workbench import WorkbenchError
from .conftest import ROOT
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


def _setup_root(container, root, port=8199):
    container.settings.update(
        {"workbench": {"comfyui_dir": str(root), "comfyui_port": port, "comfyui_autostart": True}}
    )


def _record(pid, root, port, create_time=1000.0):
    return {
        "pid": pid,
        "create_time": create_time,
        "root": str(root.resolve()),
        "port": port,
        "endpoint": f"http://127.0.0.1:{port}",
        "started_at": "2026-12-20T00:00:00+00:00",
        "cmdline": ["python.exe", "-s", str((root / "main.py").resolve()), "--port", str(port), "--listen", "127.0.0.1"],
        "key": f"comfyui-{port}",
    }


def _install_fake_pm(container, calls: list, started_state: dict | None = None):
    pm = container.workbench._proc
    tracked: dict[str, bool] = {}

    def fake_start(key, args, *, cwd=None, log_path=None, env=None):
        tracked[key] = True
        calls.append(("start", key, args))
        if started_state is not None:
            started_state["started"] = True
        return 4321

    def fake_stop_key(key, timeout=8.0):
        if key in tracked:
            calls.append(("stop_key", key))
            return True
        return False

    def fake_stop_pid(pid, timeout=8.0):
        calls.append(("stop_pid", pid))
        return True

    pm.start_background = fake_start  # type: ignore[attr-defined]
    pm.stop_key = fake_stop_key  # type: ignore[attr-defined]
    pm.stop_pid = fake_stop_pid  # type: ignore[attr-defined]
    pm.is_running = lambda key: True  # type: ignore[attr-defined]


# --------------------------------------------------------------------- status
def test_external_instance_is_not_owned_and_stop_does_nothing(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    _setup_root(wb_container, root, port=8199)
    calls: list = []

    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: url.endswith("/system_stats"))
    _install_fake_pm(wb_container, calls)

    status = wb_container.workbench.comfyui_status()
    assert status["running"] is True
    assert status["owned"] is False
    assert status["can_stop"] is False
    assert status["stop_blocked_reason"] == "external"
    assert status["owned_pid"] is None

    result = wb_container.workbench.stop_comfyui()
    assert result["stopped"] is False
    assert result["status"] == "not_owned"
    assert not [c for c in calls if c[0] in ("stop_key", "stop_pid")]


def test_owned_instance_can_be_stopped_and_is_idempotent(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    _setup_root(wb_container, root, port=8199)
    calls: list = []
    probe_map: dict[int, dict] = {}

    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: url.endswith("/system_stats"))
    monkeypatch.setattr(wb_mod, "_probe_process", lambda pid: probe_map.get(pid))
    _install_fake_pm(wb_container, calls)

    record = _record(4321, root, 8199)
    probe_map[4321] = {"pid": 4321, "create_time": 1000.0, "cmdline": record["cmdline"], "cwd": str(root.resolve())}
    wb_container.workbench._save_owned(record)

    status = wb_container.workbench.comfyui_status()
    assert status["owned"] is True
    assert status["owned_pid"] == 4321
    assert status["owned_port"] == 8199
    assert status["can_stop"] is True

    result = wb_container.workbench.stop_comfyui()
    assert result["stopped"] is True
    assert result["status"] == "stopped"
    assert result["pid"] == 4321
    assert ("stop_pid", 4321) in calls
    assert wb_container.workbench._load_owned() is None

    # Second stop is a no-op: no further signal, no crash.
    result2 = wb_container.workbench.stop_comfyui()
    assert result2["stopped"] is False
    assert result2["status"] == "not_owned"
    stop_calls = [c for c in calls if c[0] in ("stop_key", "stop_pid")]
    assert stop_calls.count(("stop_pid", 4321)) == 1


# --------------------------------------------------------------------- stale
def test_stale_pid_and_pid_reuse_are_never_signalled(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    _setup_root(wb_container, root, port=8199)
    calls: list = []
    probe_map: dict[int, dict] = {}

    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: url.endswith("/system_stats"))
    monkeypatch.setattr(wb_mod, "_probe_process", lambda pid: probe_map.get(pid))
    _install_fake_pm(wb_container, calls)

    # Dead PID: record is stale and cleaned without any signal.
    wb_container.workbench._save_owned(_record(9999, root, 8199))
    result = wb_container.workbench.stop_comfyui()
    assert result["stopped"] is False
    assert result["status"] == "stale"
    assert wb_container.workbench._load_owned() is None
    assert not [c for c in calls if c[0] in ("stop_key", "stop_pid")]

    # PID reused: alive but create_time differs -> identity mismatch, no signal.
    reused_cmdline = ["python.exe", "-s", str((root / "main.py").resolve()), "--port", "8199"]
    probe_map[9999] = {"pid": 9999, "create_time": 2000.0, "cmdline": reused_cmdline, "cwd": str(root.resolve())}
    wb_container.workbench._save_owned(_record(9999, root, 8199, create_time=1000.0))
    result = wb_container.workbench.stop_comfyui()
    assert result["stopped"] is False
    assert result["status"] == "stale"
    assert wb_container.workbench._load_owned() is None
    assert not [c for c in calls if c[0] in ("stop_key", "stop_pid")]

    # Port mismatch in cmdline -> identity mismatch, no signal.
    probe_map[9999] = {"pid": 9999, "create_time": 1000.0, "cmdline": ["python.exe", "--port", "8177"], "cwd": ""}
    wb_container.workbench._save_owned(_record(9999, root, 8199))
    status = wb_container.workbench.comfyui_status()
    assert status["stale_record"] is True
    assert status["owned"] is False
    result = wb_container.workbench.stop_comfyui()
    assert result["status"] in ("stale", "not_owned")
    assert not [c for c in calls if c[0] in ("stop_key", "stop_pid")]


# ------------------------------------------------------------------ port change
def test_port_change_blocks_silent_second_instance_until_old_stopped(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    _setup_root(wb_container, root, port=8199)
    calls: list = []
    probe_map: dict[int, dict] = {}
    state = {"started": False}

    def fake_http_ok(url, timeout=2.0):
        return state["started"] and url == "http://127.0.0.1:8199/system_stats"

    monkeypatch.setattr(wb_mod, "http_ok", fake_http_ok)
    monkeypatch.setattr(wb_mod, "_probe_process", lambda pid: probe_map.get(pid))
    monkeypatch.setattr(wb_mod, "port_in_use", lambda port: False)
    _install_fake_pm(wb_container, calls, state)

    # Old owned instance still lives on the previous port 8188.
    old = _record(4321, root, 8188)
    probe_map[4321] = {"pid": 4321, "create_time": 1000.0, "cmdline": old["cmdline"], "cwd": str(root.resolve())}
    wb_container.workbench._save_owned(old)

    status = wb_container.workbench.comfyui_status()
    assert status["owned"] is True
    assert status["owned_port"] == 8188
    assert status["legacy_owned"] is True
    assert status["owned_running_elsewhere"] is True

    # Enter must not silently relaunch a second heavy instance on the new port.
    with pytest.raises(WorkbenchError, match="旧端口 8188"):
        wb_container.workbench.enter_comfyui(wait_seconds=0.2)
    assert not [c for c in calls if c[0] == "start"]

    # Stop the old instance first.
    stopped = wb_container.workbench.stop_comfyui()
    assert stopped["stopped"] is True
    assert wb_container.workbench._load_owned() is None

    # Now enter launches on the configured new port and records that ownership.
    entered = wb_container.workbench.enter_comfyui(wait_seconds=0.2)
    assert entered["started"] is True
    assert entered["owned_port"] == 8199
    assert entered["owned"] is True
    saved = wb_container.workbench._load_owned()
    assert saved is not None and saved["port"] == 8199


def test_dead_old_instance_clears_stale_record_and_allows_new_port_start(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    _setup_root(wb_container, root, port=8199)
    calls: list = []
    probe_map: dict[int, dict] = {}
    state = {"started": False}

    def fake_http_ok(url, timeout=2.0):
        return state["started"] and url == "http://127.0.0.1:8199/system_stats"

    monkeypatch.setattr(wb_mod, "http_ok", fake_http_ok)
    monkeypatch.setattr(wb_mod, "_probe_process", lambda pid: probe_map.get(pid))
    monkeypatch.setattr(wb_mod, "port_in_use", lambda port: False)
    _install_fake_pm(wb_container, calls, state)

    # Old record points at a process that has already exited.
    wb_container.workbench._save_owned(_record(4321, root, 8188))
    status = wb_container.workbench.comfyui_status()
    assert status["stale_record"] is True
    assert wb_container.workbench._load_owned() is None

    entered = wb_container.workbench.enter_comfyui(wait_seconds=0.2)
    assert entered["started"] is True
    assert entered["owned_port"] == 8199
    saved = wb_container.workbench._load_owned()
    assert saved is not None and saved["port"] == 8199


# ----------------------------------------------------------------- blockers
def test_active_generation_blocks_stop(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    _setup_root(wb_container, root, port=8199)
    calls: list = []
    probe_map: dict[int, dict] = {}

    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: url.endswith("/system_stats"))
    monkeypatch.setattr(wb_mod, "_probe_process", lambda pid: probe_map.get(pid))
    _install_fake_pm(wb_container, calls)

    record = _record(4321, root, 8199)
    probe_map[4321] = {"pid": 4321, "create_time": 1000.0, "cmdline": record["cmdline"], "cwd": str(root.resolve())}
    wb_container.workbench._save_owned(record)
    wb_container.workbench._active_image_runs = 1

    result = wb_container.workbench.stop_comfyui()
    assert result["stopped"] is False
    assert result["status"] == "blocked"
    assert "图像生成" in result["detail"]
    assert not [c for c in calls if c[0] in ("stop_key", "stop_pid")]


def test_persisted_running_generation_records_block_stop(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    _setup_root(wb_container, root, port=8199)
    calls: list = []
    probe_map: dict[int, dict] = {}

    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: url.endswith("/system_stats"))
    monkeypatch.setattr(wb_mod, "_probe_process", lambda pid: probe_map.get(pid))
    _install_fake_pm(wb_container, calls)

    # A restart-surviving `running` generation row must also block the stop.
    wb_container.store.add_generation("workbench:image", "image", "prompt", {}, "running")

    record = _record(4321, root, 8199)
    probe_map[4321] = {"pid": 4321, "create_time": 1000.0, "cmdline": record["cmdline"], "cwd": str(root.resolve())}
    wb_container.workbench._save_owned(record)

    result = wb_container.workbench.stop_comfyui()
    assert result["stopped"] is False
    assert result["status"] == "blocked"
    assert not [c for c in calls if c[0] in ("stop_key", "stop_pid")]

    # Persisted generation still running: a second attempt also refuses, no signal.
    again = wb_container.workbench.stop_comfyui()
    assert again["stopped"] is False
    assert again["status"] == "blocked"
    assert not [c for c in calls if c[0] in ("stop_key", "stop_pid")]


def test_managed_model_and_active_deployment_block_stop(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    _setup_root(wb_container, root, port=8199)
    calls: list = []
    probe_map: dict[int, dict] = {}

    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: url.endswith("/system_stats"))
    monkeypatch.setattr(wb_mod, "_probe_process", lambda pid: probe_map.get(pid))
    _install_fake_pm(wb_container, calls)

    wb_container.store.upsert_model(
        {
            "uid": "managed:shared-sdxl",
            "model_id": "sdxl",
            "name": "共享 SDXL",
            "category": "image",
            "source": "managed",
            "runtime": "comfyui",
            "status": "running",
            "endpoint": "http://127.0.0.1:8199",
            "port": 8199,
            "metadata": {"checkpoint_name": "sdxl.safetensors"},
        }
    )
    wb_container.store.create_deployment(
        {
            "id": "deploy:active-comfyui",
            "model_id": "sdxl",
            "model_name": "共享 SDXL",
            "category": "image",
            "runtime": "comfyui",
            "status": "running",
            "progress": 0,
            "current_stage": "",
            "stages": [],
            "options": {},
            "result": None,
            "error": "",
            "log_path": "",
        }
    )

    record = _record(4321, root, 8199)
    probe_map[4321] = {"pid": 4321, "create_time": 1000.0, "cmdline": record["cmdline"], "cwd": str(root.resolve())}
    wb_container.workbench._save_owned(record)

    result = wb_container.workbench.stop_comfyui()
    assert result["stopped"] is False
    assert result["status"] == "blocked"
    assert "共享" in result["detail"]
    assert not [c for c in calls if c[0] in ("stop_key", "stop_pid")]


def test_discovered_model_does_not_block_stop(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    _setup_root(wb_container, root, port=8199)
    calls: list = []
    probe_map: dict[int, dict] = {}

    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: url.endswith("/system_stats"))
    monkeypatch.setattr(wb_mod, "_probe_process", lambda pid: probe_map.get(pid))
    _install_fake_pm(wb_container, calls)

    # A discovered entry point to an external service is not a shared managed user.
    wb_container.store.upsert_model(
        {
            "uid": "discovered:external-sdxl",
            "model_id": "sdxl",
            "name": "外部 SDXL",
            "category": "image",
            "source": "discovered",
            "runtime": "comfyui",
            "status": "running",
            "endpoint": "http://127.0.0.1:8199",
            "port": 8199,
            "metadata": {"checkpoint_name": "sdxl.safetensors"},
        }
    )

    record = _record(4321, root, 8199)
    probe_map[4321] = {"pid": 4321, "create_time": 1000.0, "cmdline": record["cmdline"], "cwd": str(root.resolve())}
    wb_container.workbench._save_owned(record)

    result = wb_container.workbench.stop_comfyui()
    assert result["stopped"] is True
    assert ("stop_pid", 4321) in calls
    assert wb_container.workbench._load_owned() is None


def test_stop_refuses_mid_generation_and_does_not_kill_mid_run(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    _setup_root(wb_container, root, port=8199)
    calls: list = []
    probe_map: dict[int, dict] = {}

    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: url.endswith("/system_stats"))
    monkeypatch.setattr(wb_mod, "_probe_process", lambda pid: probe_map.get(pid))
    _install_fake_pm(wb_container, calls)

    record = _record(4321, root, 8199)
    probe_map[4321] = {"pid": 4321, "create_time": 1000.0, "cmdline": record["cmdline"], "cwd": str(root.resolve())}
    wb_container.workbench._save_owned(record)

    started = threading.Event()
    release = threading.Event()

    def fake_run_image(_record, _payload, *, cancel_event=None):
        started.set()
        release.wait(2.0)
        return {"ok": True}

    monkeypatch.setattr(wb_container.workbench, "_run_image", fake_run_image)

    wb_container.store.upsert_model(
        {
            "uid": "workbench:image",
            "model_id": "x",
            "name": "测试图像",
            "category": "image",
            "source": "discovered",
            "runtime": "comfyui",
            "status": "running",
            "endpoint": "http://127.0.0.1:8199",
            "port": 8199,
            "metadata": {"checkpoint_name": "x.safetensors", "workbench_type": "image"},
        }
    )
    thread = threading.Thread(target=lambda: wb_container.workbench.run("workbench:image", {"prompt": "p"}))
    thread.start()
    assert started.wait(2.0), "fake image run did not start"

    # Stop while the generation is in flight: must refuse and send no signal.
    blocked = wb_container.workbench.stop_comfyui()
    assert blocked["status"] == "blocked"
    assert blocked["stopped"] is False
    assert not [c for c in calls if c[0] in ("stop_key", "stop_pid")]

    release.set()
    thread.join(2.0)
    assert not thread.is_alive()

    # Once the in-flight generation finished, stop proceeds and releases VRAM.
    stopped = wb_container.workbench.stop_comfyui()
    assert stopped["stopped"] is True
    assert ("stop_pid", 4321) in calls
    assert wb_container.workbench._load_owned() is None


def test_new_generation_is_rejected_while_releasing(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    _setup_root(wb_container, root, port=8199)
    calls: list = []
    probe_map: dict[int, dict] = {}

    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: url.endswith("/system_stats"))
    monkeypatch.setattr(wb_mod, "_probe_process", lambda pid: probe_map.get(pid))
    _install_fake_pm(wb_container, calls)

    record = _record(4321, root, 8199)
    probe_map[4321] = {"pid": 4321, "create_time": 1000.0, "cmdline": record["cmdline"], "cwd": str(root.resolve())}
    wb_container.workbench._save_owned(record)

    wb_container.store.upsert_model(
        {
            "uid": "workbench:image",
            "model_id": "x",
            "name": "测试图像",
            "category": "image",
            "source": "managed",
            "runtime": "comfyui",
            "status": "running",
            "endpoint": "http://127.0.0.1:8199",
            "port": 8199,
            "metadata": {"checkpoint_name": "x.safetensors", "workbench_type": "image"},
        }
    )
    wb_container.workbench._releasing = True
    try:
        with pytest.raises(WorkbenchError, match="正在停止"):
            wb_container.workbench.run("workbench:image", {"prompt": "p"})
    finally:
        wb_container.workbench._releasing = False


# --------------------------------------------------------------- HTTP / MCP
def test_http_comfyui_status_and_stop_endpoints(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    _setup_root(wb_container, root, port=8199)
    calls: list = []
    probe_map: dict[int, dict] = {}

    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: url.endswith("/system_stats"))
    monkeypatch.setattr(wb_mod, "_probe_process", lambda pid: probe_map.get(pid))
    _install_fake_pm(wb_container, calls)

    app = create_app(wb_container)
    client = TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"})

    resp = client.get("/api/workbench/comfyui")
    assert resp.status_code == 200
    body = resp.json()
    assert "owned" in body and "can_stop" in body and "stop_blocked_reason" in body
    assert body["owned"] is False and body["can_stop"] is False

    record = _record(4321, root, 8199)
    probe_map[4321] = {"pid": 4321, "create_time": 1000.0, "cmdline": record["cmdline"], "cwd": str(root.resolve())}
    wb_container.workbench._save_owned(record)

    resp = client.get("/api/workbench/comfyui")
    body = resp.json()
    assert body["owned"] is True and body["can_stop"] is True and body["owned_pid"] == 4321

    resp = client.post("/api/workbench/comfyui/stop")
    assert resp.status_code == 200
    body = resp.json()
    assert body["stopped"] is True and body["pid"] == 4321
    assert wb_container.workbench._load_owned() is None


def test_mcp_stop_comfyui_is_write_gated(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    _setup_root(wb_container, root, port=8199)
    calls: list = []
    probe_map: dict[int, dict] = {}

    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: url.endswith("/system_stats"))
    monkeypatch.setattr(wb_mod, "_probe_process", lambda pid: probe_map.get(pid))
    _install_fake_pm(wb_container, calls)

    tools = {t["name"]: t for t in wb_container.tools.list_tools()}
    assert "stop_comfyui" in tools
    assert tools["stop_comfyui"]["write"] is True

    record = _record(4321, root, 8199)
    probe_map[4321] = {"pid": 4321, "create_time": 1000.0, "cmdline": record["cmdline"], "cwd": str(root.resolve())}
    wb_container.workbench._save_owned(record)

    # Write access disabled: registry blocks the call, no process signal, state unchanged.
    wb_container.settings.update({"features": {"mcp_write_access": False}})
    with pytest.raises(ToolError, match="写操作已被禁用"):
        wb_container.tools.execute("stop_comfyui", {}, allow_write=False)
    assert not [c for c in calls if c[0] in ("stop_key", "stop_pid")]
    assert wb_container.workbench._load_owned() is not None

    # Re-enabled: the tool stops the owned instance.
    wb_container.settings.update({"features": {"mcp_write_access": True}})
    result = wb_container.tools.execute("stop_comfyui", {}, allow_write=True)
    assert result["stopped"] is True
    assert ("stop_pid", 4321) in calls
    assert wb_container.workbench._load_owned() is None


def test_assistant_path_reuses_same_write_gate(wb_container, monkeypatch):
    tools = {t["name"]: t for t in wb_container.tools.list_tools()}
    assert tools["stop_comfyui"]["write"] is True
    wb_container.settings.update({"features": {"mcp_write_access": False}})
    with pytest.raises(ToolError, match="写操作已被禁用"):
        wb_container.tools.execute("stop_comfyui", {}, allow_write=False)
