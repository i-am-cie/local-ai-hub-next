"""ComfyUI port authority and adapter/deployment regression tests."""

from __future__ import annotations

import threading

from local_ai_hub.lifecycle.deploy.adapters import comfyui as comfyui_mod
from local_ai_hub.lifecycle.deploy.adapters.comfyui import ComfyUIAdapter
from local_ai_hub.lifecycle.deploy.context import DeployContext
from local_ai_hub.lifecycle.services.settings_service import (
    configured_comfyui_endpoint,
    configured_comfyui_port,
    resolve_comfyui_endpoint,
)


def test_resolve_comfyui_endpoint_uses_configured_port_for_legacy_records():
    settings = {"workbench": {"comfyui_port": 8199}}
    assert configured_comfyui_endpoint(settings) == (8199, "http://127.0.0.1:8199")

    legacy = {"endpoint": "http://127.0.0.1:8188", "port": 8188}
    assert resolve_comfyui_endpoint(legacy, settings) == (8199, "http://127.0.0.1:8199")
    assert resolve_comfyui_endpoint({"endpoint": None}, settings) == (8199, "http://127.0.0.1:8199")

    explicit_local = {"endpoint": "http://127.0.0.1:8198", "port": 8198}
    assert resolve_comfyui_endpoint(explicit_local, settings) == (8198, "http://127.0.0.1:8198")

    remote = {"endpoint": "http://192.168.1.20:8188"}
    assert resolve_comfyui_endpoint(remote, settings) == (8188, "http://192.168.1.20:8188")


def test_configured_port_falls_back_safely_for_missing_or_invalid_values():
    assert configured_comfyui_port({}) == 8188
    assert configured_comfyui_port({"workbench": {"comfyui_port": "bad"}}) == 8188
    assert configured_comfyui_port({"workbench": {"comfyui_port": True}}) == 8188
    assert configured_comfyui_port({"workbench": {"comfyui_port": 70000}}) == 8188
    assert configured_comfyui_port({"workbench": {"comfyui_port": 8199}}) == 8199


def _context(app_paths, model: dict, settings: dict) -> DeployContext:
    return DeployContext(
        deployment_id="dep-port-test",
        model=model,
        paths=app_paths,
        settings=settings,
        options={},
        runner=object(),
        pm=None,
        log=lambda _msg: None,
        progress=lambda _pct, _msg=None: None,
        cancel_event=threading.Event(),
    )


def test_comfyui_stage_prepare_runtime_uses_configured_port(app_paths, tmp_path, monkeypatch):
    root = tmp_path / "ComfyUI"
    root.mkdir()
    (root / "main.py").write_text("# fake comfy\n", encoding="utf-8")
    adapter = ComfyUIAdapter()
    started: list[tuple[object, int]] = []
    monkeypatch.setattr(adapter, "_find_root", lambda paths, settings: root)
    monkeypatch.setattr(adapter, "_api_up", lambda port: False)
    monkeypatch.setattr(comfyui_mod, "port_in_use", lambda port: False)
    monkeypatch.setattr(adapter, "_start_service", lambda ctx, svc_root, port: started.append((svc_root, port)) or 777)

    model = {"id": "fake-sdxl", "name": "Fake SDXL", "deploy": {"comfyui": {"workflow": "checkpoint_txt2img"}}}
    ctx = _context(app_paths, model, {"workbench": {"comfyui_port": 8199}})
    logs: list[str] = []
    ctx.log = logs.append

    result = adapter.stage_prepare_runtime(ctx)
    assert started == [(root, 8199)]
    assert ctx.stages_data["comfyui_port"] == 8199
    assert ctx.stages_data["comfyui_pid"] == 777
    assert "8199" in result["detail"]
    assert any("http://127.0.0.1:8199" in line for line in logs)


def test_comfyui_model_lifecycle_uses_configured_port_for_legacy_record(app_paths, tmp_path, monkeypatch):
    root = tmp_path / "ComfyUI"
    (root / "models" / "checkpoints").mkdir(parents=True)
    (root / "main.py").write_text("# fake comfy\n", encoding="utf-8")
    adapter = ComfyUIAdapter()
    calls: list[object] = []
    probe_map: dict[int, dict] = {}
    state = {"started": False}

    class _FakePM:
        def start_background(self, key, args, *, cwd=None, log_path=None, env=None):
            calls.append(("start", key, args, str(log_path)))
            return 321

        def stop_key(self, key, timeout=8.0):
            calls.append(("stop_key", key))
            return True

        def stop_pid(self, pid, timeout=8.0):
            calls.append(("stop_pid", pid))
            return True

    def fake_http_ok(url, timeout=2):
        calls.append(("http", url))
        return bool(state["started"]) and url == "http://127.0.0.1:8199/system_stats"

    def fake_wait_until(fn, **kwargs):
        state["started"] = True
        return bool(fn())

    monkeypatch.setattr(comfyui_mod, "http_ok", fake_http_ok)
    monkeypatch.setattr(comfyui_mod, "wait_until", fake_wait_until)
    monkeypatch.setattr(comfyui_mod, "_probe_process", lambda pid: probe_map.get(pid))

    record = {
        "uid": "managed:fake-sdxl",
        "runtime": "comfyui",
        "status": "stopped",
        "endpoint": "http://127.0.0.1:8188",
        "port": 8188,
        "metadata": {
            "comfyui_root": str(root),
            "comfyui_python": "python",
            "installed_files": [],
            "owned_pid": 654,
        },
    }
    settings = {"workbench": {"comfyui_port": 8199}}
    pm = _FakePM()
    probe_map[321] = {
        "pid": 321,
        "create_time": 1000.0,
        "cmdline": ["python", str((root / "main.py").resolve()), "--listen", "127.0.0.1", "--port", "8199"],
        "cwd": str(root.resolve()),
    }

    started = adapter.start_model(record, settings, app_paths, pm)
    assert started["endpoint"] == "http://127.0.0.1:8199"
    assert started["port"] == 8199
    assert started["owned_pid"] == 321
    assert started["owned_port"] == 8199
    assert started["owned_create_time"] == 1000.0
    assert started["owned_root"] == str(root.resolve())
    assert started["owned_cmdline"]
    start_calls = [call for call in calls if call[0] == "start"]
    assert len(start_calls) == 1
    _tag, key, args, log_path = start_calls[0]
    assert key == "comfyui-8199"
    assert "--port" in args and "8199" in args
    assert log_path.endswith("comfyui-8199.log")
    assert ("http", "http://127.0.0.1:8199/system_stats") in calls

    # Stale PID 654 is dead -> external/shared: nothing is signalled, no legacy-port key.
    probe_map.clear()
    adapter.stop_model(record, settings, app_paths, pm)
    assert not [call for call in calls if call[0] in ("stop_key", "stop_pid")]

    # Live owned PID, actual port 8199 recorded as owned_port -> stop single 8199.
    probe_map[321] = {
        "pid": 321,
        "create_time": 1000.0,
        "cmdline": ["python", str((root / "main.py").resolve()), "--listen", "127.0.0.1", "--port", "8199"],
        "cwd": str(root.resolve()),
    }
    record["metadata"]["owned_pid"] = 321
    record["metadata"]["owned_port"] = 8199
    record["metadata"]["owned_root"] = str(root)
    # Without a recorded create_time a raw PID cannot be verified after restart.
    adapter.stop_model(record, settings, app_paths, pm)
    assert not [call for call in calls if call[0] in ("stop_key", "stop_pid")]
    record["metadata"]["owned_create_time"] = 1000.0
    adapter.stop_model(record, settings, app_paths, pm)
    stop_calls = [call for call in calls if call[0] in ("stop_key", "stop_pid")]
    assert stop_calls == [("stop_pid", 321)]
    assert ("stop_key", "comfyui-8188") not in stop_calls
    assert ("stop_key", "comfyui-8199") not in stop_calls

    # Bare `python main.py` in a different directory must be rejected as foreign.
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    probe_map[321] = {
        "pid": 321,
        "create_time": 1000.0,
        "cmdline": ["python", "main.py", "--port", "8199"],
        "cwd": str(other_dir),
    }
    calls_before = len(calls)
    adapter.stop_model(record, settings, app_paths, pm)
    foreign_calls = calls[calls_before:]
    assert not [call for call in foreign_calls if call[0] in ("stop_key", "stop_pid")]

    # Config port changed to 8199, but the record still owns 8188 -> stop by 8188,
    # never the configured port 8199.
    record["metadata"]["owned_port"] = 8188
    probe_map[321] = {
        "pid": 321,
        "create_time": 1000.0,
        "cmdline": ["python", "main.py", "--port", "8188"],
        "cwd": str(root.resolve()),
    }
    adapter.stop_model(record, settings, app_paths, pm)
    stop_calls = [call for call in calls if call[0] in ("stop_key", "stop_pid")]
    assert ("stop_pid", 321) in stop_calls
    assert ("stop_key", "comfyui-8199") not in stop_calls