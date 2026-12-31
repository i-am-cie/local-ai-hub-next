"""Unit tests for the llama.cpp adapter (existing GGUF hosting).

No real llama-server process, port binding or network access: HTTP
reachability and the model list are stubbed; only the adapter's validation,
ownership and cleanup logic is exercised.
"""

from __future__ import annotations

import json
import os
import socket
import threading
from pathlib import Path
from typing import Any

import pytest

import local_ai_hub.lifecycle.deploy.adapters.llamacpp as llama_mod
from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.deploy.adapters.llamacpp import LlamaCppAdapter
from local_ai_hub.lifecycle.deploy.context import DeployContext, DeployError

ROOT = Path(__file__).resolve().parents[2]


class FakeHandle:
    def __init__(self, pid: int) -> None:
        self.pid = pid

    def poll(self) -> int | None:
        return None  # 模拟仍在运行


class FakePM:
    def __init__(self) -> None:
        self._procs: dict[str, FakeHandle] = {}
        self.started: list[tuple[str, list[str], str, str, dict[str, str]]] = []
        self.stopped_keys: list[str] = []
        self.stopped_pids: list[int] = []

    def start_background(
        self,
        key: str,
        cmd: list[str],
        cwd: str | Path | None = None,
        log_path: str | Path | None = None,
        env: dict[str, str] | None = None,
    ) -> int:
        pid = 55111 + len(self.started)
        self._procs[key] = FakeHandle(pid)
        self.started.append((key, list(cmd), str(cwd or ""), str(log_path or ""), dict(env or {})))
        return pid

    def stop_key(self, key: str) -> bool:
        self.stopped_keys.append(key)
        self._procs.pop(key, None)
        return True

    def stop_pid(self, pid: int) -> bool:
        self.stopped_pids.append(pid)
        return True


def _write_gguf(path: Path, size: int = 1024) -> Path:
    path.write_bytes(b"GGUF" + b"\x00" * (size - 4))
    return path


def _make_paths(tmp_path: Path) -> AppPaths:
    paths = AppPaths.resolve(root=ROOT, data_dir=tmp_path / "data")
    paths.ensure_runtime_dirs()
    return paths


def _ctx(
    tmp_path: Path,
    gguf: Path,
    options: dict[str, Any] | None = None,
    pm: FakePM | None = None,
) -> DeployContext:
    model = {
        "id": "gguf:test",
        "name": "Test GGUF",
        "gguf_path": str(gguf),
        "deploy": {"llamacpp": {"model": "test-alias"}},
    }
    return DeployContext(
        deployment_id="dep-llama",
        model=model,
        paths=_make_paths(tmp_path),
        settings={},
        options=options or {},
        runner=None,
        pm=pm or FakePM(),
        log=lambda msg: None,
        progress=lambda pct, msg=None: None,
        cancel_event=threading.Event(),
    )


def _fake_server_dir(tmp_path: Path) -> Path:
    root = tmp_path / "llama-cpp"
    root.mkdir(parents=True, exist_ok=True)
    (root / "llama-server.exe").write_bytes(b"")
    return root


# ------------------------------------------------------------- validation
def test_preflight_rejects_missing_file(tmp_path: Path) -> None:
    gguf = tmp_path / "missing.gguf"
    adapter = LlamaCppAdapter()
    with pytest.raises(DeployError, match="不存在"):
        adapter.stage_preflight(_ctx(tmp_path, gguf))


def test_preflight_rejects_empty_file(tmp_path: Path) -> None:
    gguf = tmp_path / "empty.gguf"
    gguf.write_bytes(b"")
    with pytest.raises(DeployError, match="为空"):
        LlamaCppAdapter().stage_preflight(_ctx(tmp_path, gguf))


def test_preflight_rejects_bad_magic(tmp_path: Path) -> None:
    gguf = tmp_path / "bad.gguf"
    gguf.write_bytes(b"NOPE" + b"\x00" * 100)
    with pytest.raises(DeployError, match="GGUF 格式"):
        LlamaCppAdapter().stage_preflight(_ctx(tmp_path, gguf))


def test_preflight_rejects_non_file(tmp_path: Path) -> None:
    gguf = tmp_path / "dir.gguf"
    gguf.mkdir()
    with pytest.raises(DeployError, match="不是普通文件"):
        LlamaCppAdapter().stage_preflight(_ctx(tmp_path, gguf))


def test_preflight_accepts_real_gguf(tmp_path: Path) -> None:
    gguf = _write_gguf(tmp_path / "ok.gguf")
    ctx = _ctx(tmp_path, gguf)
    result = LlamaCppAdapter().stage_preflight(ctx)
    assert "校验通过" in result["detail"]
    assert ctx.stages_data["gguf_path"] == str(gguf)
    assert ctx.stages_data["alias"] == "test-alias"


# ------------------------------------------------------------- runtime detection
def test_prepare_runtime_missing_server_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gguf = _write_gguf(tmp_path / "ok.gguf")
    monkeypatch.delenv("LLAMA_CPP_DIR", raising=False)
    # Force detection fallback to nothing: patch the hardware import path.
    monkeypatch.setattr(
        "local_ai_hub.hardware._find_llama_cpp",
        lambda overrides=None: None,
        raising=False,
    )
    adapter = LlamaCppAdapter()
    with pytest.raises(DeployError, match="未检测到受信 llama.cpp"):
        adapter.stage_prepare_runtime(_ctx(tmp_path, gguf, options={}))


def test_prepare_runtime_accepts_explicit_server_dir(tmp_path: Path) -> None:
    gguf = _write_gguf(tmp_path / "ok.gguf")
    server = _fake_server_dir(tmp_path)
    ctx = _ctx(tmp_path, gguf, options={"llama_cpp_dir": str(server)})
    result = LlamaCppAdapter().stage_prepare_runtime(ctx)
    assert "llama-server.exe" in result["detail"]


# ------------------------------------------------------------- start / ownership
def test_port_conflict_reports_error_and_does_not_touch_external(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gguf = _write_gguf(tmp_path / "ok.gguf")
    server = _fake_server_dir(tmp_path)
    pm = FakePM()
    ctx = _ctx(tmp_path, gguf, options={"llama_cpp_dir": str(server), "port": 12345}, pm=pm)
    monkeypatch.setattr(llama_mod, "port_in_use", lambda port: True)
    monkeypatch.setattr(llama_mod, "http_json", lambda url, timeout=5: {"data": []})
    adapter = LlamaCppAdapter()
    adapter.stage_preflight(ctx)
    adapter.stage_prepare_runtime(ctx)
    with pytest.raises(DeployError, match="已被外部进程占用"):
        adapter.stage_start_service(ctx)
    # 外部占用：绝不启动自己的子进程。
    assert pm.started == []
    assert pm.stopped_pids == []


def test_stage_start_rejects_external_same_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """端口上已有同名别名但非本平台进程：fail-closed，不登记 managed、不碰外部。"""

    gguf = _write_gguf(tmp_path / "ok.gguf")
    server = _fake_server_dir(tmp_path)
    pm = FakePM()
    ctx = _ctx(
        tmp_path,
        gguf,
        options={"llama_cpp_dir": str(server), "port": 12430},
        pm=pm,
    )
    # 外部服务已加载同名别名；PM 中无归属句柄。
    monkeypatch.setattr(llama_mod, "port_in_use", lambda port: True)
    monkeypatch.setattr(
        llama_mod,
        "http_json",
        lambda url, timeout=5: {"data": [{"id": "test-alias", "name": "test-alias"}]},
    )
    adapter = LlamaCppAdapter()
    adapter.stage_preflight(ctx)
    adapter.stage_prepare_runtime(ctx)
    with pytest.raises(DeployError, match="外部 llama.cpp 服务占用"):
        adapter.stage_start_service(ctx)
    # 不启动自己的进程、不杀外部、不写托管结果（endpoint/owned 字段不得落地）。
    assert pm.started == []
    assert pm.stopped_keys == []
    assert pm.stopped_pids == []
    assert "endpoint" not in ctx.result
    assert "owned_pid" not in ctx.result
    assert "runtime_model" not in ctx.result


def test_stage_start_reuses_alive_own_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PM 中已有存活的自有句柄：可复用，不重复拉起进程。"""

    gguf = _write_gguf(tmp_path / "ok.gguf")
    server = _fake_server_dir(tmp_path)
    pm = FakePM()
    pm._procs["llamacpp-12432"] = FakeHandle(55111)
    ctx = _ctx(
        tmp_path,
        gguf,
        options={"llama_cpp_dir": str(server), "port": 12432},
        pm=pm,
    )
    monkeypatch.setattr(llama_mod, "port_in_use", lambda port: True)
    monkeypatch.setattr(
        llama_mod,
        "http_json",
        lambda url, timeout=5: {"data": [{"id": "test-alias", "name": "test-alias"}]},
    )
    adapter = LlamaCppAdapter()
    adapter.stage_preflight(ctx)
    adapter.stage_prepare_runtime(ctx)
    adapter.stage_start_service(ctx)
    assert pm.started == []  # 复用已有自有进程，不重复启动
    assert ctx.result["owned_pid"] == 55111
    assert ctx.result["port"] == 12432


def test_start_model_rejects_external_same_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """生命周期启动时遇到外部同名别名：报错，不返回 running、不改记录状态。"""

    gguf = _write_gguf(tmp_path / "ok.gguf")
    server = _fake_server_dir(tmp_path)
    pm = FakePM()  # 无归属句柄 → 外部/无主
    record: dict[str, Any] = {
        "uid": "managed:gguf:test",
        "runtime_model": "test-alias",
        "metadata": {
            "gguf_path": str(gguf),
            "owned_pid": 99999,
            "owned_port": 12431,
            "owned_cmdline": ["llama-server.exe", "--port", "12431", "--model", str(gguf)],
        },
    }
    snapshot = {k: dict(v) if isinstance(v, dict) else v for k, v in record.items()}
    monkeypatch.setattr(llama_mod, "port_in_use", lambda p: True)
    monkeypatch.setattr(
        llama_mod,
        "http_json",
        lambda url, timeout=5: {"data": [{"id": "test-alias", "name": "test-alias"}]},
    )
    monkeypatch.setattr(llama_mod, "http_ok", lambda url, timeout=2.0: True)
    adapter = LlamaCppAdapter()
    with pytest.raises(DeployError, match="外部 llama.cpp 服务占用"):
        adapter.start_model(record, {"llama_cpp_dir": str(server)}, _make_paths(tmp_path), pm)
    assert pm.stopped_keys == []
    assert pm.stopped_pids == []
    assert record == snapshot


def _make_listener() -> tuple[socket.socket, int]:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    return listener, listener.getsockname()[1]


def test_stage_start_rejects_tcp_listener_without_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """纯 TCP 监听占住端口、不响应 HTTP：立即按外部占用失败，不 spawn、不杀外部。"""

    listener, occupied_port = _make_listener()
    try:
        gguf = _write_gguf(tmp_path / "ok.gguf")
        server = _fake_server_dir(tmp_path)
        pm = FakePM()
        ctx = _ctx(
            tmp_path,
            gguf,
            options={"llama_cpp_dir": str(server), "port": occupied_port},
            pm=pm,
        )
        # 监听但不响应 HTTP：模型列表探测抛错。
        def _boom(url: str, timeout: float = 5) -> dict[str, Any]:
            raise OSError("connection reset")

        monkeypatch.setattr(llama_mod, "http_json", _boom)
        adapter = LlamaCppAdapter()
        adapter.stage_preflight(ctx)
        adapter.stage_prepare_runtime(ctx)
        with pytest.raises(DeployError, match="端口"):
            adapter.stage_start_service(ctx)
        assert pm.started == []
        assert pm.stopped_keys == []
        assert pm.stopped_pids == []
        assert "endpoint" not in ctx.result
        assert "owned_pid" not in ctx.result
    finally:
        listener.close()


def test_start_model_rejects_tcp_listener_without_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """生命周期启动遇到不响应 HTTP 的 TCP 监听：报错，不返回 running、不杀外部。"""

    listener, occupied_port = _make_listener()
    try:
        gguf = _write_gguf(tmp_path / "ok.gguf")
        server = _fake_server_dir(tmp_path)
        pm = FakePM()
        record: dict[str, Any] = {
            "uid": "managed:gguf:test",
            "runtime_model": "test-alias",
            "metadata": {
                "gguf_path": str(gguf),
                "owned_pid": 99999,
                "owned_port": occupied_port,
            },
        }
        snapshot = {k: dict(v) if isinstance(v, dict) else v for k, v in record.items()}

        def _boom(url: str, timeout: float = 5) -> dict[str, Any]:
            raise OSError("connection reset")

        monkeypatch.setattr(llama_mod, "http_json", _boom)
        monkeypatch.setattr(llama_mod, "http_ok", lambda url, timeout=2.0: False)
        adapter = LlamaCppAdapter()
        with pytest.raises(DeployError, match="端口"):
            adapter.start_model(
                record, {"llama_cpp_dir": str(server)}, _make_paths(tmp_path), pm
            )
        assert pm.stopped_keys == []
        assert pm.stopped_pids == []
        assert record == snapshot
    finally:
        listener.close()


def test_start_timeout_cleans_up_only_own_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gguf = _write_gguf(tmp_path / "ok.gguf")
    server = _fake_server_dir(tmp_path)
    pm = FakePM()
    ctx = _ctx(
        tmp_path,
        gguf,
        options={"llama_cpp_dir": str(server), "health_timeout": 0.1},
        pm=pm,
    )
    monkeypatch.setattr(llama_mod, "port_in_use", lambda port: False)
    monkeypatch.setattr(llama_mod, "http_json", lambda url, timeout=5: {"data": []})
    adapter = LlamaCppAdapter()
    adapter.stage_preflight(ctx)
    adapter.stage_prepare_runtime(ctx)
    with pytest.raises(DeployError, match="启动超时"):
        adapter.stage_start_service(ctx)
    # 只回收本次自己拉起的进程，不残留。
    assert len(pm.stopped_keys) == 1
    assert pm.stopped_keys[0].startswith("llamacpp-")
    assert gguf.exists()  # 原模型保留


def test_success_deploy_registers_managed_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gguf = _write_gguf(tmp_path / "ok.gguf")
    server = _fake_server_dir(tmp_path)
    pm = FakePM()
    ctx = _ctx(
        tmp_path,
        gguf,
        options={"llama_cpp_dir": str(server), "port": 12399},
        pm=pm,
    )
    monkeypatch.setattr(llama_mod, "port_in_use", lambda port: False)

    def _models(url: str, timeout: float = 5) -> dict[str, Any]:
        if pm.started:
            return {"data": [{"id": "test-alias", "name": "test-alias"}]}
        return {"data": []}

    monkeypatch.setattr(llama_mod, "http_json", _models)
    monkeypatch.setattr(llama_mod, "http_ok", lambda url, timeout=2.0: True)
    adapter = LlamaCppAdapter()
    adapter.stage_preflight(ctx)
    adapter.stage_prepare_runtime(ctx)
    start_result = adapter.stage_start_service(ctx)
    adapter.stage_verify(ctx)

    assert ctx.result["endpoint"] == "http://127.0.0.1:12399"
    assert ctx.result["port"] == 12399
    assert ctx.result["runtime_model"] == "test-alias"
    assert ctx.result["gguf_path"] == str(gguf)
    assert ctx.result["owned_pid"] == 55111
    assert ctx.result["owned_port"] == 12399
    assert "在线" in start_result["detail"]

    key, cmd, cwd, log_path, env = pm.started[0]
    assert "--host" in cmd and cmd[cmd.index("--host") + 1] == "127.0.0.1"
    assert "--model" in cmd and cmd[cmd.index("--model") + 1] == str(gguf)
    assert "--alias" in cmd and cmd[cmd.index("--alias") + 1] == "test-alias"
    assert cwd == str(server)
    assert "llamacpp-12399.log" in log_path
    # 敏感 API key 不继承给子进程。
    assert "OPENAI_API_KEY" not in env
    assert "LLAMA_API_KEY" not in env


def test_start_service_strips_sensitive_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.environ["OPENAI_API_KEY"] = "sk-secret"
    os.environ["LLAMA_API_KEY"] = "ll-secret"
    try:
        gguf = _write_gguf(tmp_path / "ok.gguf")
        server = _fake_server_dir(tmp_path)
        pm = FakePM()
        ctx = _ctx(tmp_path, gguf, options={"llama_cpp_dir": str(server), "port": 12398}, pm=pm)
        monkeypatch.setattr(llama_mod, "port_in_use", lambda port: False)

        def _models(url: str, timeout: float = 5) -> dict[str, Any]:
            if pm.started:
                return {"data": [{"id": "test-alias"}]}
            return {"data": []}

        monkeypatch.setattr(llama_mod, "http_json", _models)
        monkeypatch.setattr(llama_mod, "http_ok", lambda url, timeout=2.0: True)
        adapter = LlamaCppAdapter()
        adapter.stage_preflight(ctx)
        adapter.stage_prepare_runtime(ctx)
        adapter.stage_start_service(ctx)
        _, _, _, _, env = pm.started[0]
        assert "OPENAI_API_KEY" not in env
        assert "LLAMA_API_KEY" not in env
    finally:
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ.pop("LLAMA_API_KEY", None)


# ------------------------------------------------------------- stop / restart
def test_stop_only_stops_owned_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gguf = _write_gguf(tmp_path / "ok.gguf")
    pm = FakePM()
    pm._procs["llamacpp-12397"] = FakeHandle(55111)
    record: dict[str, Any] = {
        "uid": "managed:gguf:test",
        "runtime_model": "test-alias",
        "metadata": {
            "gguf_path": str(gguf),
            "owned_pid": 55111,
            "owned_port": 12397,
            "owned_cmdline": ["llama-server.exe", "--port", "12397", "--model", str(gguf)],
            "owned_create_time": None,
        },
    }
    adapter = LlamaCppAdapter()
    result = adapter.stop_model(record, {}, _make_paths(tmp_path), pm)
    assert result["status"] == "stopped"
    assert pm.stopped_keys == ["llamacpp-12397"]
    assert gguf.exists()


def test_stop_non_owned_external_process_is_not_killed(tmp_path: Path) -> None:
    gguf = _write_gguf(tmp_path / "ok.gguf")
    pm = FakePM()  # 无 _procs 登记 → 外部/无主服务
    record: dict[str, Any] = {
        "uid": "managed:gguf:test",
        "runtime_model": "test-alias",
        "metadata": {"gguf_path": str(gguf), "owned_pid": 99999, "owned_port": 12396},
    }
    adapter = LlamaCppAdapter()
    result = adapter.stop_model(record, {}, _make_paths(tmp_path), pm)
    assert result["status"] == "stopped"
    assert "非本工作台自启" in result["detail"]
    assert pm.stopped_pids == []
    assert pm.stopped_keys == []


def test_uninstall_keeps_original_gguf(tmp_path: Path) -> None:
    gguf = _write_gguf(tmp_path / "ok.gguf")
    record: dict[str, Any] = {
        "uid": "managed:gguf:test",
        "metadata": {"gguf_path": str(gguf), "owned_pid": 55111},
    }
    adapter = LlamaCppAdapter()
    result = adapter.uninstall_model(record, {}, _make_paths(tmp_path), FakePM())
    assert "原始 GGUF 文件保留" in result["detail"]
    assert gguf.exists()


def test_resolve_server_exe_rejects_dir_without_exe(tmp_path: Path) -> None:
    empty = tmp_path / "no-server"
    empty.mkdir()
    assert LlamaCppAdapter._resolve_server_exe({}, {"llama_cpp_dir": str(empty)}, None) is None


# ------------------------------------------------- local_overrides.json binding
def _write_overrides(paths: AppPaths, data: dict[str, Any] | None, raw: str | None = None) -> None:
    path = getattr(paths, "local_overrides_file", None)
    if path is None:
        path = Path(paths.data_dir) / "local_overrides.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if raw is not None:
        path.write_text(raw, encoding="utf-8")
    else:
        path.write_text(json.dumps(data or {}, ensure_ascii=False), encoding="utf-8")


def _stub_hardware_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "local_ai_hub.hardware._find_llama_cpp",
        lambda overrides=None: None,
        raising=False,
    )


def test_server_dir_read_from_local_overrides(tmp_path: Path) -> None:
    server = _fake_server_dir(tmp_path)
    paths = _make_paths(tmp_path)
    _write_overrides(paths, {"llama_cpp_dir": str(server)})
    exe = LlamaCppAdapter._resolve_server_exe({}, {}, None, paths)
    assert exe == (server / "llama-server.exe").resolve()


def test_server_dir_read_from_core_parent_overrides(tmp_path: Path) -> None:
    """Lifecycle state lives under ``<core>/lifecycle``; core overrides sit in the
    parent core data dir. The adapter must still pick up the configured runtime.
    """

    server = _fake_server_dir(tmp_path)
    core_dir = tmp_path / "core"
    lifecycle_dir = core_dir / "lifecycle"
    lifecycle_dir.mkdir(parents=True, exist_ok=True)
    paths = AppPaths.resolve(root=ROOT, data_dir=lifecycle_dir)
    (core_dir / "local_overrides.json").write_text(
        json.dumps({"llama_cpp_dir": str(server)}, ensure_ascii=False),
        encoding="utf-8",
    )
    exe = LlamaCppAdapter._resolve_server_exe({}, {}, None, paths)
    assert exe == (server / "llama-server.exe").resolve()


def test_local_overrides_missing_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_hardware_none(monkeypatch)
    paths = _make_paths(tmp_path)  # 未写 local_overrides.json
    assert LlamaCppAdapter._resolve_server_exe({}, {}, None, paths) is None


def test_local_overrides_bad_json_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_hardware_none(monkeypatch)
    paths = _make_paths(tmp_path)
    _write_overrides(paths, None, raw="{not a valid json")
    assert LlamaCppAdapter._resolve_server_exe({}, {}, None, paths) is None


def test_options_win_over_local_overrides(tmp_path: Path) -> None:
    server_a = tmp_path / "server-a"
    server_a.mkdir()
    (server_a / "llama-server.exe").write_bytes(b"")
    server_b = tmp_path / "server-b"
    server_b.mkdir()
    (server_b / "llama-server.exe").write_bytes(b"")
    paths = _make_paths(tmp_path)
    _write_overrides(paths, {"llama_cpp_dir": str(server_b)})
    exe = LlamaCppAdapter._resolve_server_exe({}, {"llama_cpp_dir": str(server_a)}, None, paths)
    assert exe == (server_a / "llama-server.exe").resolve()


def test_prepare_runtime_reads_local_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_hardware_none(monkeypatch)
    gguf = _write_gguf(tmp_path / "ok.gguf")
    server = _fake_server_dir(tmp_path)
    ctx = _ctx(tmp_path, gguf, options={})
    _write_overrides(ctx.paths, {"llama_cpp_dir": str(server)})
    result = LlamaCppAdapter().stage_prepare_runtime(ctx)
    assert "llama-server.exe" in result["detail"]
    assert ctx.stages_data["llama_server"] == str((server / "llama-server.exe").resolve())


# ------------------------------------------------- persisted runtime recovery
def test_resolve_uses_persisted_record_without_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无 env / 无 local_overrides 时，记录持久化的运行时仍能被找回。"""

    _stub_hardware_none(monkeypatch)
    monkeypatch.delenv("LLAMA_CPP_DIR", raising=False)
    server = _fake_server_dir(tmp_path)
    exe = (server / "llama-server.exe").resolve()
    meta = {"llama_server": str(exe), "llama_cpp_dir": str(server)}
    found = LlamaCppAdapter._resolve_server_exe({}, {}, meta, _make_paths(tmp_path))
    assert found == exe


def test_resolve_options_win_over_persisted_exe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_hardware_none(monkeypatch)
    server_a = tmp_path / "server-a"
    server_a.mkdir()
    (server_a / "llama-server.exe").write_bytes(b"")
    server_b = tmp_path / "server-b"
    server_b.mkdir()
    (server_b / "llama-server.exe").write_bytes(b"")
    exe_b = (server_b / "llama-server.exe").resolve()
    meta = {"llama_server": str(exe_b), "llama_cpp_dir": str(server_b)}
    found = LlamaCppAdapter._resolve_server_exe(
        {}, {"llama_cpp_dir": str(server_a)}, meta, _make_paths(tmp_path)
    )
    assert found == (server_a / "llama-server.exe").resolve()


def test_start_model_reuses_persisted_runtime_without_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """stop 后重开：仅凭记录持久化的运行时即可启动，不依赖 env/设置文件。"""

    _stub_hardware_none(monkeypatch)
    monkeypatch.delenv("LLAMA_CPP_DIR", raising=False)
    gguf = _write_gguf(tmp_path / "ok.gguf")
    server = _fake_server_dir(tmp_path)
    exe = (server / "llama-server.exe").resolve()
    pm = FakePM()
    pm._procs["llamacpp-12436"] = FakeHandle(55111)
    record: dict[str, Any] = {
        "uid": "managed:gguf:test",
        "runtime_model": "test-alias",
        "metadata": {
            "gguf_path": str(gguf),
            "llama_server": str(exe),
            "llama_cpp_dir": str(server),
            "owned_pid": 55111,
            "owned_port": 12436,
            "owned_cmdline": ["llama-server.exe", "--port", "12436", "--model", str(gguf)],
        },
    }
    monkeypatch.setattr(llama_mod, "port_in_use", lambda p: True)
    monkeypatch.setattr(
        llama_mod,
        "http_json",
        lambda url, timeout=5: {"data": [{"id": "test-alias", "name": "test-alias"}]},
    )
    adapter = LlamaCppAdapter()
    result = adapter.start_model(record, {}, _make_paths(tmp_path), pm)
    assert result["status"] == "running"
    assert result["owned_pid"] == 55111
