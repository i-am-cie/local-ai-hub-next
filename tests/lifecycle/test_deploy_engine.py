from __future__ import annotations

import threading
import time
from collections import namedtuple
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.deploy import engine as engine_module
from local_ai_hub.lifecycle.deploy.adapters.base import RuntimeAdapter
from local_ai_hub.lifecycle.deploy.adapters.ollama import resolve_ollama_models_dir
from local_ai_hub.lifecycle.deploy.context import DeployContext, DeployError
from local_ai_hub.lifecycle.deploy.engine import DeploymentConflict, DeploymentEngine

from .conftest import make_hardware


class FakeOllamaAdapter(RuntimeAdapter):
    """Deterministic adapter used in place of the real Ollama runtime."""

    id = "ollama"
    label = "Fake Ollama"

    def __init__(self, fail_stage: str | None = None, block: bool = False):
        self.fail_stage = fail_stage
        self.gate = threading.Event()
        if not block:
            self.gate.set()
        self.calls: list[str] = []
        self.started = 0
        self.stopped = 0
        self.uninstalled = 0
        self.lifecycle_error = False

    def _maybe_fail(self, stage: str) -> None:
        self.calls.append(stage)
        if self.fail_stage == stage:
            raise DeployError(f"simulated failure in {stage}")

    def stage_preflight(self, ctx: DeployContext) -> dict[str, Any]:
        self._maybe_fail("preflight")
        return {"detail": "fake preflight ok"}

    def stage_prepare_runtime(self, ctx: DeployContext) -> dict[str, Any]:
        self._maybe_fail("prepare_runtime")
        ctx.log("fake runtime ready")
        return {"detail": "fake runtime ready"}

    def stage_download(self, ctx: DeployContext) -> dict[str, Any]:
        self.calls.append("download")
        ctx.progress(20, "waiting in fake download")
        while not self.gate.wait(0.01):
            ctx.check_cancel()
        ctx.check_cancel()
        if self.fail_stage == "download":
            raise DeployError("simulated download failure: network reset")
        ctx.progress(60, "download 60%")
        ctx.log("fake download done")
        return {"detail": "downloaded 0.5 GB"}

    def stage_configure(self, ctx: DeployContext) -> dict[str, Any]:
        self._maybe_fail("configure")
        return {"skipped": True, "detail": "no config needed"}

    def stage_install_deps(self, ctx: DeployContext) -> dict[str, Any]:
        self._maybe_fail("install_deps")
        return {"skipped": True, "detail": "no deps needed"}

    def stage_start_service(self, ctx: DeployContext) -> dict[str, Any]:
        self._maybe_fail("start_service")
        ctx.result.update({"endpoint": "http://127.0.0.1:11434", "port": 11434, "runtime_model": "qwen3:0.6b"})
        return {"detail": "fake service online"}

    def stage_verify(self, ctx: DeployContext) -> dict[str, Any]:
        self._maybe_fail("verify")
        ctx.result.update({"endpoint": "http://127.0.0.1:11434", "port": 11434, "runtime_model": "qwen3:0.6b"})
        return {"detail": "fake verified"}

    def start_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        if self.lifecycle_error:
            raise DeployError("simulated start failure")
        self.started += 1
        return {"status": "running", "detail": "fake started"}

    def stop_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        self.stopped += 1
        return {"status": "stopped", "detail": "fake stopped"}

    def uninstall_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        self.uninstalled += 1
        return {"detail": "fake uninstalled"}

    def refresh_status(self, record: dict[str, Any]) -> str | None:
        return None


class StubHardwareDetector:
    def __init__(self, snapshot=None):
        self._snapshot = snapshot or make_hardware()

    def detect(self, refresh: bool = False):
        return self._snapshot


def wait_for(predicate, timeout: float = 8.0, interval: float = 0.03):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("condition not met before timeout")


@pytest.fixture
def engine_factory(app_paths):
    containers: list[AppContainer] = []

    def _make(adapter: FakeOllamaAdapter | None = None) -> tuple[DeploymentEngine, AppContainer]:
        adapter = adapter or FakeOllamaAdapter()
        container = AppContainer(app_paths, hardware=StubHardwareDetector(), adapters={"ollama": adapter})
        containers.append(container)
        return container.engine, container

    yield _make
    for c in containers:
        c.close()


def test_successful_deployment_registers_model_and_writes_logs(engine_factory):
    engine, container = engine_factory()
    dep = engine.submit("qwen3-0.6b")
    assert dep["status"] in {"queued", "running"}
    dep_id = dep["id"]

    final = wait_for(lambda: (d := engine.get_deployment(dep_id))["status"] == "succeeded" and d)
    assert final["progress"] == 100
    assert final["error"] is None
    assert all(s["status"] in {"succeeded", "skipped"} for s in final["stages"])
    stages = {s["id"]: s["status"] for s in final["stages"]}
    assert stages["preflight"] == "succeeded"
    assert stages["configure"] == "skipped"
    assert final["result"]["model_uid"] == "managed:qwen3-0.6b"
    assert final["result"]["endpoint"] == "http://127.0.0.1:11434"

    models = engine.list_models()
    assert len(models) == 1
    m = models[0]
    assert m["uid"] == "managed:qwen3-0.6b"
    assert m["status"] == "running" and m["source"] == "managed"
    assert m["endpoint"] == "http://127.0.0.1:11434"
    assert m["metadata"]["deployment_id"] == dep_id
    assert m["metadata"]["workbench_type"] == "chat"

    logs = engine.get_logs(dep_id)
    assert "开始部署" in logs["content"]
    assert "部署成功" in logs["content"]
    assert "下载模型" in logs["content"]


def test_conflicts_concurrency_and_redeploy_with_force(engine_factory):
    adapter = FakeOllamaAdapter(block=True)
    engine, _ = engine_factory(adapter)
    dep1 = engine.submit("qwen3-0.6b")
    wait_for(lambda: engine.get_deployment(dep1["id"])["progress"] >= 20)

    with pytest.raises(DeploymentConflict, match="正在部署"):
        engine.submit("qwen3-0.6b")

    # A different model may deploy concurrently (pool has two workers).
    dep2 = engine.submit("qwen3-4b")
    assert dep2["id"] != dep1["id"]
    adapter.gate.set()
    wait_for(lambda: engine.get_deployment(dep1["id"])["status"] == "succeeded")
    wait_for(lambda: engine.get_deployment(dep2["id"])["status"] == "succeeded")

    with pytest.raises(DeploymentConflict, match="已部署"):
        engine.submit("qwen3-0.6b")
    forced = engine.submit("qwen3-0.6b", options={"force": True})
    wait_for(lambda: engine.get_deployment(forced["id"])["status"] == "succeeded")
    uids = [m["uid"] for m in engine.list_models()]
    assert sorted(uids) == ["managed:qwen3-0.6b", "managed:qwen3-4b"]
    record = {m["uid"]: m for m in engine.list_models()}["managed:qwen3-0.6b"]
    assert record["metadata"]["deployment_id"] in {dep1["id"], forced["id"]}


def test_community_model_deploys_through_ollama(engine_factory):
    engine, container = engine_factory()
    dep = engine.submit("qwen3-8b-abliterated")
    final = wait_for(lambda: (d := engine.get_deployment(dep["id"]))["status"] == "succeeded" and d)
    assert final["result"]["model_uid"] == "managed:qwen3-8b-abliterated"
    record = container.store.get_model("managed:qwen3-8b-abliterated")
    assert record is not None and record["runtime"] == "ollama"
    assert record["metadata"]["source_type"] == "community"
    assert record["metadata"]["uncensored"] is True


def test_unknown_model_and_deployment_raise_keyerror(engine_factory):
    engine, _ = engine_factory()
    with pytest.raises(KeyError):
        engine.submit("does-not-exist")
    with pytest.raises(KeyError):
        engine.get_deployment("dep-missing")


def test_stage_failure_marks_deployment_failed(engine_factory):
    adapter = FakeOllamaAdapter(fail_stage="download")
    engine, _ = engine_factory(adapter)
    dep = engine.submit("qwen3-0.6b")
    final = wait_for(lambda: (d := engine.get_deployment(dep["id"]))["status"] == "failed" and d)
    assert "simulated download failure" in final["error"]
    stages = {s["id"]: s for s in final["stages"]}
    assert stages["preflight"]["status"] == "succeeded"
    assert stages["download"]["status"] == "failed"
    assert stages["verify"]["status"] == "pending"
    assert engine.list_models() == []
    assert "失败" in engine.get_logs(dep["id"])["content"]


def test_cancel_running_deployment(engine_factory):
    adapter = FakeOllamaAdapter(block=True)
    engine, _ = engine_factory(adapter)
    dep = engine.submit("qwen3-0.6b")
    wait_for(lambda: engine.get_deployment(dep["id"])["progress"] >= 20)
    engine.cancel(dep["id"])
    final = wait_for(lambda: (d := engine.get_deployment(dep["id"]))["status"] == "cancelled" and d)
    stages = {s["id"]: s["status"] for s in final["stages"]}
    assert stages["download"] == "cancelled"
    assert stages["verify"] == "pending"
    assert engine.list_models() == []
    with pytest.raises(DeployError):
        engine.cancel(dep["id"])  # finished already


def test_terminal_record_not_misjudged_active_in_popup_window(engine_factory):
    engine, _ = engine_factory()
    dep = engine.submit("qwen3-0.6b")
    wait_for(lambda: engine.get_deployment(dep["id"])["status"] == "succeeded")
    dep_id = dep["id"]

    # 模拟终态已落库、内存 ``_active`` 条目尚未弹出的窄窗口：必须以存储终态为准，
    # 不能把已结束部署误判为活跃。
    with engine._lock:
        engine._active[dep_id] = {
            "event": threading.Event(),
            "model_id": "qwen3-0.6b",
            "thread": None,
            "started": time.time(),
            "paused": False,
            "task_lock": None,
            "model_lock": None,
        }
    with pytest.raises(DeployError):
        engine.cancel(dep_id)
    with pytest.raises(DeployError):
        engine.pause(dep_id)


def test_lifecycle_start_stop_restart_uninstall(engine_factory):
    adapter = FakeOllamaAdapter()
    engine, _ = engine_factory(adapter)
    dep = engine.submit("qwen3-0.6b")
    wait_for(lambda: engine.get_deployment(dep["id"])["status"] == "succeeded")
    uid = "managed:qwen3-0.6b"

    stopped = engine.stop_model(uid)
    assert stopped["status"] == "stopped" and adapter.stopped == 1
    started = engine.start_model(uid)
    assert started["status"] == "running" and adapter.started == 1
    restarted = engine.restart_model(uid)
    assert restarted["status"] == "running"
    assert adapter.stopped == 2 and adapter.started == 2

    adapter.lifecycle_error = True
    with pytest.raises(DeployError, match="simulated start failure"):
        engine.start_model(uid)

    result = engine.uninstall_model(uid)
    assert "fake uninstalled" in result["detail"]
    assert adapter.uninstalled == 1
    assert engine.list_models() == []
    with pytest.raises(KeyError):
        engine.start_model(uid)


def test_uninstall_discovered_model_keeps_external_files(engine_factory):
    engine, container = engine_factory()
    container.store.upsert_model(
        {
            "uid": "local:comfyui:abc123",
            "model_id": "external-model",
            "name": "External Model",
            "category": "image",
            "source": "discovered",
            "runtime": "comfyui",
            "status": "running",
            "endpoint": "http://127.0.0.1:8188",
        }
    )
    result = engine.uninstall_model("local:comfyui:abc123")
    assert "不会删除" in result["detail"]
    assert engine.list_models() == []


def test_fit_map_and_catalog_payload(engine_factory):
    _, container = engine_factory()
    overview = container.overview(refresh=True)
    assert overview["hardware"]["tier"] == "mainstream"
    assert len(overview["plan_summary"]["primaries"]) == 4
    assert overview["catalog_stats"]["total"] == 48
    payload = container.catalog_payload(category="text")
    assert payload["total"] == 32
    assert payload["selection_summary"]
    assert payload["research_checked_at"] == "2026-12-19"
    assert payload["research_sources"]
    assert len(payload["community_platforms"]) == 11
    assert all("fit" in m for m in payload["models"])
    assert [s["id"] for s in payload["source_types"]] == ["official", "community"]
    community = container.catalog_payload(source_type="community")
    assert community["total"] == 12
    assert all(m["source_type"] == "community" and m["uncensored"] is True for m in community["models"])
    official = container.catalog_payload(source_type="official")
    assert official["total"] == 36
    assert container.catalog_payload(category="text", source_type="community")["total"] == 12
    container.settings.update({"features": {"show_infeasible_models": False}})
    payload = container.catalog_payload()
    assert all(m["fit"]["usable"] for m in payload["models"])
    assert payload["total"] < 47


# ------------------------------------------------------------ disk preflight


def _disk_usage(free_gb: float):
    usage = namedtuple("usage", ["total", "used", "free"])
    return usage(100 * 1024**3, 99 * 1024**3, free_gb * 1024**3)


def test_disk_preflight_blocks_when_ollama_models_disk_is_full(engine_factory, monkeypatch, tmp_path):
    engine, _ = engine_factory()
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path / "ollama-models"))
    ollama_dir, _basis = resolve_ollama_models_dir()

    seen: list[str] = []

    def fake_disk_usage(path):
        seen.append(str(Path(path).resolve()))
        free_gb = 1.0 if Path(path).resolve() == ollama_dir.resolve() else 200.0
        return _disk_usage(free_gb)

    monkeypatch.setattr(engine_module.shutil, "disk_usage", fake_disk_usage)

    notes: list[str] = []
    err = engine._disk_preflight_error(
        {"id": "m", "size_gb": 5.0}, {}, "ollama", note_sink=notes.append
    )
    assert err is not None and "磁盘空间不足" in err
    assert str(ollama_dir.resolve()) in seen
    assert notes == []


def test_disk_preflight_passes_when_ollama_models_disk_has_space(engine_factory, monkeypatch, tmp_path):
    engine, _ = engine_factory()
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path / "ollama-models"))
    ollama_dir, _basis = resolve_ollama_models_dir()

    seen: list[str] = []

    def fake_disk_usage(path):
        seen.append(str(Path(path).resolve()))
        return _disk_usage(200.0)

    monkeypatch.setattr(engine_module.shutil, "disk_usage", fake_disk_usage)

    notes: list[str] = []
    err = engine._disk_preflight_error(
        {"id": "m", "size_gb": 5.0}, {}, "ollama", note_sink=notes.append
    )
    assert err is None
    assert str(ollama_dir.resolve()) in seen
    assert str(Path(engine.paths.work_dir).resolve()) in seen
    assert notes == []


def test_disk_preflight_uses_default_ollama_dir_without_env(engine_factory, monkeypatch):
    engine, _ = engine_factory()
    monkeypatch.delenv("OLLAMA_MODELS", raising=False)

    seen: list[str] = []

    def fake_disk_usage(path):
        seen.append(str(Path(path).resolve()))
        return _disk_usage(200.0)

    monkeypatch.setattr(engine_module.shutil, "disk_usage", fake_disk_usage)

    err = engine._disk_preflight_error({"id": "m", "size_gb": 5.0}, {}, "ollama")
    assert err is None
    expected = (Path.home() / ".ollama" / "models").resolve()
    assert str(expected) in seen


@pytest.mark.parametrize("remote", ["http://127.0.0.1:11434/models", r"\\server\share\models"])
def test_disk_preflight_skips_unreliable_remote_ollama_path(engine_factory, monkeypatch, remote):
    engine, _ = engine_factory()
    monkeypatch.setenv("OLLAMA_MODELS", remote)

    seen: list[str] = []

    def fake_disk_usage(path):
        seen.append(str(Path(path).resolve()))
        return _disk_usage(200.0)

    monkeypatch.setattr(engine_module.shutil, "disk_usage", fake_disk_usage)

    notes: list[str] = []
    err = engine._disk_preflight_error(
        {"id": "m", "size_gb": 5.0}, {}, "ollama", note_sink=notes.append
    )
    assert err is None
    assert notes and any("远程/网络位置" in n or "跳过" in n for n in notes)
    # 不可靠的 Ollama 存储盘不参与预检；只有应用工作目录被校验。
    assert seen == [str(Path(engine.paths.work_dir).resolve())]


def test_disk_preflight_python_runtime_checks_work_dir_only(engine_factory, monkeypatch):
    engine, _ = engine_factory()
    resolver_calls: list[Any] = []
    monkeypatch.setattr(
        engine_module,
        "resolve_ollama_models_dir",
        lambda: (resolver_calls.append(True), (None, "spy"))[1],
    )

    seen: list[str] = []

    def fake_disk_usage(path):
        seen.append(str(Path(path).resolve()))
        return _disk_usage(1.0)

    monkeypatch.setattr(engine_module.shutil, "disk_usage", fake_disk_usage)

    err = engine._disk_preflight_error({"id": "m", "size_gb": 5.0}, {}, "python")
    assert err is not None and "磁盘空间不足" in err
    assert resolver_calls == []
    assert str(Path(engine.paths.work_dir).resolve()) in seen
