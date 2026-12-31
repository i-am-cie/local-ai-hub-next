"""Engine-level tests for hosting an existing GGUF via llama.cpp.

No real llama-server process: a fake ``llamacpp`` adapter stands in for the
service lifecycle. These cover the synthetic-model path, managed record
registration, conflict protection, failure cleanup and the read-only
discovered-record relationship.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.deploy.context import DeployError
from local_ai_hub.lifecycle.deploy.engine import DeploymentConflict

from .test_deploy_engine import StubHardwareDetector, wait_for


class FakeLlamaAdapter:
    id = "llamacpp"
    label = "llama.cpp"

    def __init__(self, fail_stage: str | None = None) -> None:
        self.fail_stage = fail_stage
        self.calls: list[str] = []

    # -- pipeline stages
    def stage_preflight(self, ctx: Any) -> dict[str, Any]:
        self.calls.append("preflight")
        if self.fail_stage == "preflight":
            raise DeployError("boom preflight")
        gguf = ctx.model.get("gguf_path") or ctx.options.get("model_path")
        ctx.stages_data["gguf_path"] = str(gguf)
        ctx.stages_data["alias"] = ctx.model.get("runtime_model") or "test-alias"
        return {"detail": "ok"}

    def stage_prepare_runtime(self, ctx: Any) -> dict[str, Any]:
        self.calls.append("prepare")
        if self.fail_stage == "prepare":
            raise DeployError("boom prepare")
        return {"detail": "ok"}

    def stage_download(self, ctx: Any) -> dict[str, Any]:
        return {"skipped": True, "detail": "不下载既有 GGUF"}

    def stage_configure(self, ctx: Any) -> dict[str, Any]:
        return {"detail": "ok"}

    def stage_install_deps(self, ctx: Any) -> dict[str, Any]:
        return {"skipped": True, "detail": "无额外依赖"}

    def stage_start_service(self, ctx: Any) -> dict[str, Any]:
        self.calls.append("start")
        if self.fail_stage == "start":
            raise DeployError("boom start")
        port = int(ctx.options.get("port") or 12390)
        gguf = ctx.stages_data["gguf_path"]
        result: dict[str, Any] = {
            "endpoint": f"http://127.0.0.1:{port}",
            "port": port,
            "runtime_model": ctx.stages_data["alias"],
            "gguf_path": gguf,
            "existing_model_uid": ctx.options.get("existing_model_uid"),
            "owned_pid": 55111,
            "owned_port": port,
            "owned_root": str(Path(gguf).parent),
            "owned_cmdline": ["llama-server.exe", "--port", str(port), "--model", gguf],
        }
        runtime_dir = ctx.options.get("llama_cpp_dir")
        if isinstance(runtime_dir, str) and runtime_dir.strip():
            result["llama_cpp_dir"] = runtime_dir
            result["llama_server"] = str(Path(runtime_dir) / "llama-server.exe")
        ctx.result.update(result)
        return {"detail": "在线"}

    def stage_verify(self, ctx: Any) -> dict[str, Any]:
        self.calls.append("verify")
        if self.fail_stage == "verify":
            raise DeployError("boom verify")
        return {"detail": "ok"}

    # -- lifecycle
    def start_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        return {"status": "running", "endpoint": record.get("endpoint")}

    def stop_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        return {"status": "stopped"}

    def uninstall_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        return {"detail": "托管登记已移除，原模型保留"}

    def refresh_status(self, record: dict[str, Any]) -> str | None:
        return "running"


ROOT = Path(__file__).resolve().parents[2]


def _container(tmp_path: Path, adapter: FakeLlamaAdapter | None = None) -> AppContainer:
    paths = AppPaths.resolve(root=ROOT, data_dir=tmp_path / "data")
    paths.ensure_runtime_dirs()
    return AppContainer(
        paths,
        hardware=StubHardwareDetector(),
        adapters={"llamacpp": adapter or FakeLlamaAdapter()},
    )


def _write_gguf(path: Path) -> Path:
    path.write_bytes(b"GGUF" + b"\x00" * 1024)
    return path


def _wait_success(container: AppContainer, dep_id: str) -> dict[str, Any]:
    def _done() -> bool:
        dep = container.store.get_deployment(dep_id)
        return dep is not None and dep["status"] in {"succeeded", "failed", "cancelled"}

    assert wait_for(_done, timeout=15), "deployment did not finish"
    return container.store.get_deployment(dep_id)


# --------------------------------------------------------------- by path
def test_submit_by_path_creates_managed_llamacpp_record(tmp_path: Path) -> None:
    container = _container(tmp_path)
    gguf = _write_gguf(tmp_path / "qwen2.5-0.5b.gguf")

    dep = container.engine.submit_existing_gguf(model_path=str(gguf))
    finished = _wait_success(container, dep["id"])
    assert finished["status"] == "succeeded"

    model_id = finished["model_id"]
    record = container.store.get_model(f"managed:{model_id}")
    assert record is not None
    assert record["source"] == "managed"
    assert record["runtime"] == "llamacpp"
    assert record["endpoint"] == "http://127.0.0.1:12390"
    assert record["runtime_model"] == "qwen2.5-0.5b"
    assert record["metadata"]["gguf_path"] == str(gguf)
    assert record["metadata"].get("existing_model_uid") is None
    assert record["metadata"]["owned_pid"] == 55111
    assert record["metadata"]["owned_port"] == 12390
    assert gguf.exists()


def test_submit_by_discovered_record_keeps_original_record(tmp_path: Path) -> None:
    container = _container(tmp_path)
    gguf_dir = tmp_path / "models"
    gguf_dir.mkdir()
    gguf = _write_gguf(gguf_dir / "discovered.gguf")

    container.store.upsert_model(
        {
            "uid": "local:gguf:discovered",
            "model_id": "local:gguf:discovered",
            "name": "Discovered GGUF",
            "category": "text",
            "source": "discovered",
            "runtime": "gguf",
            "runtime_model": "discovered.gguf",
            "install_path": str(gguf_dir),
            "status": "installed",
            "metadata": {"files": ["discovered.gguf"]},
        }
    )

    dep = container.engine.submit_existing_gguf(model_uid="local:gguf:discovered")
    finished = _wait_success(container, dep["id"])
    assert finished["status"] == "succeeded"

    managed = container.store.get_model(f"managed:{finished['model_id']}")
    assert managed is not None
    assert managed["source"] == "managed"
    assert managed["runtime"] == "llamacpp"
    assert managed["metadata"]["existing_model_uid"] == "local:gguf:discovered"
    assert managed["metadata"]["gguf_path"] == str(gguf)

    # 原始 discovered 记录保留，未被改成 managed。
    original = container.store.get_model("local:gguf:discovered")
    assert original is not None
    assert original["source"] == "discovered"
    assert gguf.exists()


def test_submit_by_per_file_discovered_record_resolves_correct_file(tmp_path: Path) -> None:
    """Per-file discovered record (install_path = GGUF 文件本身) 可按 uid 托管。"""

    container = _container(tmp_path)
    gguf_dir = tmp_path / "models"
    gguf_dir.mkdir()
    gguf = _write_gguf(gguf_dir / "chosen.gguf")
    other = _write_gguf(gguf_dir / "ignored.gguf")
    container.store.upsert_model(
        {
            "uid": "local:gguf:per-file",
            "model_id": "local:gguf:per-file",
            "name": "Per File",
            "category": "text",
            "source": "discovered",
            "runtime": "gguf",
            "runtime_model": "chosen.gguf",
            "install_path": str(gguf),
            "status": "installed",
            "metadata": {"gguf_path": str(gguf), "files": ["chosen.gguf"]},
        }
    )

    dep = container.engine.submit_existing_gguf(model_uid="local:gguf:per-file")
    finished = _wait_success(container, dep["id"])
    assert finished["status"] == "succeeded"

    managed = container.store.get_model(f"managed:{finished['model_id']}")
    assert managed is not None
    assert managed["metadata"]["gguf_path"] == str(gguf)
    assert managed["metadata"]["existing_model_uid"] == "local:gguf:per-file"
    assert other.exists() and gguf.exists()


def test_resolver_supports_old_directory_and_per_file_shapes(tmp_path: Path) -> None:
    from local_ai_hub.lifecycle.deploy.engine import DeploymentEngine

    gguf_dir = tmp_path / "models"
    gguf_dir.mkdir()
    gguf = _write_gguf(gguf_dir / "chosen.gguf")
    # 旧形态：install_path 为目录 + runtime_model/files[0]。
    old_record = {
        "install_path": str(gguf_dir),
        "runtime_model": "chosen.gguf",
        "metadata": {"files": ["chosen.gguf"]},
    }
    assert DeploymentEngine._gguf_path_from_record(old_record) == gguf.resolve()
    # 新形态：install_path 为文件本身 + metadata.gguf_path。
    new_record = {
        "install_path": str(gguf),
        "runtime_model": "chosen.gguf",
        "metadata": {"gguf_path": str(gguf), "files": ["chosen.gguf"]},
    }
    assert DeploymentEngine._gguf_path_from_record(new_record) == gguf.resolve()


def test_reject_non_discovered_record(tmp_path: Path) -> None:
    container = _container(tmp_path)
    container.store.upsert_model(
        {
            "uid": "managed:already",
            "model_id": "already",
            "name": "Already Managed",
            "category": "text",
            "source": "managed",
            "runtime": "llamacpp",
            "status": "stopped",
        }
    )
    with pytest.raises(DeployError, match="仅可托管扫描接入"):
        container.engine.submit_existing_gguf(model_uid="managed:already")


def test_reject_missing_uid(tmp_path: Path) -> None:
    container = _container(tmp_path)
    with pytest.raises(KeyError):
        container.engine.submit_existing_gguf(model_uid="local:gguf:nope")


def test_reject_non_gguf_path(tmp_path: Path) -> None:
    container = _container(tmp_path)
    other = tmp_path / "weights.bin"
    other.write_bytes(b"\x00" * 100)
    with pytest.raises(DeployError, match="不是 .gguf"):
        container.engine.submit_existing_gguf(model_path=str(other))


def test_reject_when_neither_uid_nor_path(tmp_path: Path) -> None:
    container = _container(tmp_path)
    with pytest.raises(DeployError, match="二选一|model_uid|model_path"):
        container.engine.submit_existing_gguf()


# ------------------------------------------------------------- conflicts
def test_duplicate_submit_conflicts_unless_force(tmp_path: Path) -> None:
    container = _container(tmp_path)
    gguf = _write_gguf(tmp_path / "dup.gguf")

    dep = container.engine.submit_existing_gguf(model_path=str(gguf))
    _wait_success(container, dep["id"])

    with pytest.raises(DeploymentConflict, match="已部署"):
        container.engine.submit_existing_gguf(model_path=str(gguf))

    # force=true 允许重新提交。
    dep2 = container.engine.submit_existing_gguf(model_path=str(gguf), options={"force": True})
    finished2 = _wait_success(container, dep2["id"])
    assert finished2["status"] == "succeeded"


# ---------------------------------------------------------- failure cleanup
def test_failure_registers_no_managed_record_and_keeps_gguf(tmp_path: Path) -> None:
    adapter = FakeLlamaAdapter(fail_stage="start")
    container = _container(tmp_path, adapter=adapter)
    gguf = _write_gguf(tmp_path / "fail.gguf")

    dep = container.engine.submit_existing_gguf(model_path=str(gguf))
    finished = _wait_success(container, dep["id"])
    assert finished["status"] == "failed"
    assert "boom start" in finished["error"]

    # 失败不登记 managed 模型记录；原 GGUF 保留。
    models = container.store.list_models(source="managed")
    assert models == []
    assert gguf.exists()


# ------------------------------------------------- discovery stays read-only
def test_discovery_records_are_not_auto_managed(tmp_path: Path) -> None:
    container = _container(tmp_path)
    gguf_dir = tmp_path / "models"
    gguf_dir.mkdir()
    _write_gguf(gguf_dir / "scan.gguf")

    container.store.upsert_model(
        {
            "uid": "local:gguf:scan",
            "model_id": "local:gguf:scan",
            "name": "Scanned GGUF",
            "category": "text",
            "source": "discovered",
            "runtime": "gguf",
            "runtime_model": "scan.gguf",
            "install_path": str(gguf_dir),
            "status": "installed",
            "metadata": {"files": ["scan.gguf"]},
        }
    )
    # 未显式调用托管：库里只有 discovered 记录，无 managed 记录。
    assert [m["source"] for m in container.store.list_models()] == ["discovered"]
    assert container.store.list_models(source="managed") == []


def test_uninstall_does_not_delete_original_gguf(tmp_path: Path) -> None:
    container = _container(tmp_path)
    gguf = _write_gguf(tmp_path / "keep.gguf")
    dep = container.engine.submit_existing_gguf(model_path=str(gguf))
    finished = _wait_success(container, dep["id"])
    managed_uid = f"managed:{finished['model_id']}"

    result = container.engine.uninstall_model(managed_uid)
    assert result is not None
    assert gguf.exists()
    assert container.store.get_model(managed_uid) is None


# ------------------------------------------------- persisted runtime metadata
def test_persisted_runtime_written_to_metadata_and_restartable(tmp_path: Path) -> None:
    """仅经 options.llama_cpp_dir 托管：运行时目录/exe 必须持久化进记录，stop 后可 restart。"""

    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "llama-server.exe").write_bytes(b"")
    container = _container(tmp_path)
    gguf = _write_gguf(tmp_path / "persist.gguf")

    dep = container.engine.submit_existing_gguf(
        model_path=str(gguf),
        options={"llama_cpp_dir": str(runtime), "port": 12440},
    )
    finished = _wait_success(container, dep["id"])
    assert finished["status"] == "succeeded"

    record = container.store.get_model(f"managed:{finished['model_id']}")
    assert record["metadata"]["llama_cpp_dir"] == str(runtime)
    assert record["metadata"]["llama_server"].endswith("llama-server.exe")

    # restart（stop → start）不依赖外部 env / 设置文件，返回 running。
    restarted = container.engine.restart_model(record["uid"])
    assert restarted["status"] == "running"
