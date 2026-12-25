"""HTTP + MCP deployment control loop: pause / resume / cleanup_partial.

Covers state validation, error mappings, write-access gating and the safety of
.part files / shared work directories across concurrent deployments.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.deploy.context import DeployContext
from local_ai_hub.lifecycle.deploy.engine import DeploymentStateError
from local_ai_hub.lifecycle.main import create_app
from local_ai_hub.lifecycle.services.tools import ToolError

from .test_deploy_engine import FakeOllamaAdapter, StubHardwareDetector, wait_for


@pytest.fixture
def blocking_container(app_paths):
    adapter = FakeOllamaAdapter(block=True)
    container = AppContainer(app_paths, hardware=StubHardwareDetector(), adapters={"ollama": adapter})
    try:
        yield container, adapter
    finally:
        adapter.gate.set()
        container.close()


def _deploy_blocking(client: TestClient, model_id: str = "qwen3-0.6b") -> str:
    created = client.post("/api/deployments", json={"model_id": model_id})
    assert created.status_code == 201, created.text
    dep_id = created.json()["id"]
    wait_for(lambda: client.get(f"/api/deployments/{dep_id}").json()["progress"] >= 20)
    return dep_id


# ------------------------------------------------------------------ HTTP API


def test_http_pause_cleanup_resume_roundtrip(blocking_container) -> None:
    container, adapter = blocking_container
    app = create_app(container)
    with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as client:
        dep_id = _deploy_blocking(client)

        paused_resp = client.post(f"/api/deployments/{dep_id}/pause")
        assert paused_resp.status_code == 200
        assert paused_resp.json()["id"] == dep_id
        paused = wait_for(
            lambda: (d := client.get(f"/api/deployments/{dep_id}").json())["status"] == "paused" and d
        )
        # Paused stage is marked cancelled, later stages stay pending.
        stages = {s["id"]: s["status"] for s in paused["stages"]}
        assert stages["download"] == "cancelled"
        assert stages["verify"] == "pending"

        # Breakpoint .part is preserved by pause and removed by cleanup.
        part = container.paths.work_dir / dep_id / "model.gguf.part"
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(b"partial")
        cleaned = client.post(f"/api/deployments/{dep_id}/cleanup")
        assert cleaned.status_code == 200
        payload = cleaned.json()
        assert payload["deployment_id"] == dep_id
        assert payload["count"] >= 1
        assert any(path.endswith(dep_id) for path in payload["removed"])
        assert not part.exists()
        assert not (container.paths.work_dir / dep_id).exists()

        # Resume creates a new deployment linked to the paused one.
        resumed_resp = client.post(f"/api/deployments/{dep_id}/resume")
        assert resumed_resp.status_code == 200
        resumed = resumed_resp.json()
        assert resumed["id"] != dep_id
        assert resumed["status"] in {"queued", "running"}
        assert resumed["options"]["resume"] is True
        assert resumed["options"]["force"] is True
        assert resumed["options"]["resumed_from"] == dep_id
        wait_for(lambda: client.get(f"/api/deployments/{resumed['id']}").json()["progress"] >= 20)

        adapter.gate.set()
        final = wait_for(
            lambda: (d := client.get(f"/api/deployments/{resumed['id']}").json())["status"] == "succeeded" and d
        )
        assert final["result"]["model_uid"] == "managed:qwen3-0.6b"


def test_http_control_state_validation_and_error_responses(blocking_container) -> None:
    container, adapter = blocking_container
    app = create_app(container)
    with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as client:
        # Unknown deployment -> 404 from the shared KeyError handler.
        for action in ("pause", "resume", "cleanup"):
            missing = client.post(f"/api/deployments/dep-missing/{action}")
            assert missing.status_code == 404
            assert "部署记录不存在" in missing.json()["detail"]

        dep_id = _deploy_blocking(client)
        # Still running: resume and cleanup are rejected with 409.
        resume_running = client.post(f"/api/deployments/{dep_id}/resume")
        assert resume_running.status_code == 409
        assert "仍在进行中" in resume_running.json()["detail"]
        cleanup_running = client.post(f"/api/deployments/{dep_id}/cleanup")
        assert cleanup_running.status_code == 409
        assert "仍在进行中" in cleanup_running.json()["detail"]

        # Pause succeeds, then repeating it on the paused deployment is a 409 state error.
        assert client.post(f"/api/deployments/{dep_id}/pause").status_code == 200
        wait_for(lambda: client.get(f"/api/deployments/{dep_id}").json()["status"] == "paused")
        pause_again = client.post(f"/api/deployments/{dep_id}/pause")
        assert pause_again.status_code == 409
        assert "无法暂停" in pause_again.json()["detail"]

        resumed_id = client.post(f"/api/deployments/{dep_id}/resume").json()["id"]
        wait_for(lambda: client.get(f"/api/deployments/{resumed_id}").json()["progress"] >= 20)
        adapter.gate.set()
        wait_for(lambda: client.get(f"/api/deployments/{resumed_id}").json()["status"] == "succeeded")

        # Succeeded deployments cannot be paused / resumed / cleaned (409).
        pause_done = client.post(f"/api/deployments/{resumed_id}/pause")
        assert pause_done.status_code == 409
        assert "无法暂停" in pause_done.json()["detail"]
        resume_done = client.post(f"/api/deployments/{resumed_id}/resume")
        assert resume_done.status_code == 409
        assert "无法继续部署" in resume_done.json()["detail"]
        cleanup_done = client.post(f"/api/deployments/{resumed_id}/cleanup")
        assert cleanup_done.status_code == 409
        assert "仅 paused / cancelled / failed 可清理" in cleanup_done.json()["detail"]


# --------------------------------------------------------------- MCP tools


def test_mcp_deployment_control_tools_write_gated_and_end_to_end(blocking_container) -> None:
    container, adapter = blocking_container
    tools = {t["name"]: t for t in container.tools.list_tools()}
    for name in ("pause_deployment", "resume_deployment", "cleanup_deployment_partial"):
        assert name in tools
        assert tools[name]["write"] is True
        assert tools[name]["inputSchema"]["required"] == ["deployment_id"]

    def call(name: str, arguments: dict[str, Any]) -> Any:
        response = container.mcp.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        )
        assert "result" in response
        assert response["result"]["isError"] is False, response
        return json.loads(response["result"]["content"][0]["text"])

    # Write gate applies to the new tools.
    container.settings.update({"features": {"mcp_write_access": False}})
    for name in ("pause_deployment", "resume_deployment", "cleanup_deployment_partial"):
        blocked = container.mcp.handle_message(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": name, "arguments": {"deployment_id": "dep-x"}}}
        )
        assert blocked["result"]["isError"] is True
        assert "写操作已被禁用" in blocked["result"]["content"][0]["text"]
    with pytest.raises(ToolError, match="写操作已被禁用"):
        container.tools.execute("pause_deployment", {"deployment_id": "dep-x"}, allow_write=False)

    container.settings.update({"features": {"mcp_write_access": True}})
    dep = call("deploy_model", {"model_id": "qwen3-0.6b"})
    dep_id = dep["id"]
    wait_for(lambda: container.engine.get_deployment(dep_id)["progress"] >= 20)

    paused = call("pause_deployment", {"deployment_id": dep_id})
    assert paused["id"] == dep_id
    wait_for(lambda: container.engine.get_deployment(dep_id)["status"] == "paused")

    part = container.paths.work_dir / dep_id / "weights.part"
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"partial")
    cleaned = call("cleanup_deployment_partial", {"deployment_id": dep_id})
    assert cleaned["count"] >= 1 and not part.exists()

    resumed = call("resume_deployment", {"deployment_id": dep_id})
    assert resumed["id"] != dep_id
    wait_for(lambda: container.engine.get_deployment(resumed["id"])["progress"] >= 20)
    adapter.gate.set()
    wait_for(lambda: container.engine.get_deployment(resumed["id"])["status"] == "succeeded")

    # Invalid state surfaces as MCP isError with readable message.
    bad = container.mcp.handle_message(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "cleanup_deployment_partial", "arguments": {"deployment_id": resumed["id"]}}}
    )
    assert bad["result"]["isError"] is True
    assert "仅 paused / cancelled / failed 可清理" in bad["result"]["content"][0]["text"]


# ------------------------------------------------- engine safety / edge cases


class _LateCancelCheckAdapter(FakeOllamaAdapter):
    """Blocks in download ignoring cancel until the gate opens (lets pause+cancel queue up)."""

    def stage_download(self, ctx: DeployContext) -> dict[str, Any]:
        self.calls.append("download")
        ctx.progress(20, "waiting until released")
        self.gate.wait(5.0)
        ctx.check_cancel()
        return {"detail": "downloaded"}


def test_cancel_overrides_pending_pause(app_paths) -> None:
    adapter = _LateCancelCheckAdapter(block=True)
    container = AppContainer(app_paths, hardware=StubHardwareDetector(), adapters={"ollama": adapter})
    try:
        engine = container.engine
        dep = engine.submit("qwen3-0.6b")
        wait_for(lambda: engine.get_deployment(dep["id"])["progress"] >= 20)
        engine.pause(dep["id"])
        engine.cancel(dep["id"])
        adapter.gate.set()
        final = wait_for(lambda: (d := engine.get_deployment(dep["id"]))["status"] != "running" and d)
        assert final["status"] == "cancelled"
        with pytest.raises(DeploymentStateError, match="无法取消"):
            engine.cancel(dep["id"])
    finally:
        adapter.gate.set()
        container.close()


def test_cleanup_partial_refuses_active_and_succeeded_states(blocking_container) -> None:
    container, adapter = blocking_container
    engine = container.engine
    dep = engine.submit("qwen3-0.6b")
    wait_for(lambda: engine.get_deployment(dep["id"])["progress"] >= 20)
    with pytest.raises(DeploymentStateError, match="仍在进行中"):
        engine.cleanup_partial(dep["id"])
    with pytest.raises(DeploymentStateError, match="仍在进行中"):
        engine.resume(dep["id"])

    adapter.gate.set()
    wait_for(lambda: engine.get_deployment(dep["id"])["status"] == "succeeded")
    with pytest.raises(DeploymentStateError, match="无法暂停"):
        engine.pause(dep["id"])
    with pytest.raises(DeploymentStateError, match="无法继续部署"):
        engine.resume(dep["id"])
    with pytest.raises(DeploymentStateError, match="仅 paused / cancelled / failed 可清理"):
        engine.cleanup_partial(dep["id"])


def test_cleanup_partial_never_touches_other_active_or_retained_deployment_part_files(blocking_container) -> None:
    container, _adapter = blocking_container
    engine = container.engine

    dep_a = engine.submit("qwen3-0.6b")
    wait_for(lambda: engine.get_deployment(dep_a["id"])["progress"] >= 20)
    engine.pause(dep_a["id"])
    wait_for(lambda: engine.get_deployment(dep_a["id"])["status"] == "paused")

    own_part = container.paths.work_dir / dep_a["id"] / "own.part"
    own_part.parent.mkdir(parents=True, exist_ok=True)
    own_part.write_bytes(b"a")
    shared_part = container.paths.work_dir / "ComfyUI" / "models" / "shared.part"
    shared_part.parent.mkdir(parents=True, exist_ok=True)
    shared_part.write_bytes(b"shared")

    # Another deployment is still active -> its shared .part must survive cleanup of A.
    dep_b = engine.submit("qwen3-4b")
    wait_for(lambda: engine.get_deployment(dep_b["id"])["progress"] >= 20)
    result_a = engine.cleanup_partial(dep_a["id"])
    assert not own_part.exists() and not (container.paths.work_dir / dep_a["id"]).exists()
    assert shared_part.exists()
    assert all(not path.endswith("shared.part") for path in result_a["removed"])

    # Pause B: even though no task is actively running, B is resumable and keeps its .part.
    engine.pause(dep_b["id"])
    wait_for(lambda: engine.get_deployment(dep_b["id"])["status"] == "paused")
    result_again = engine.cleanup_partial(dep_a["id"])
    assert shared_part.exists()
    assert result_again["count"] == 0

    # B's own directory contains a .part too; cleaning A must not enter other deployment dirs.
    b_part = container.paths.work_dir / dep_b["id"] / "b.part"
    b_part.parent.mkdir(parents=True, exist_ok=True)
    b_part.write_bytes(b"b")
    engine.cleanup_partial(dep_a["id"])
    assert b_part.exists()


def test_cleanup_partial_never_sweeps_shared_or_unknown_part_files(blocking_container) -> None:
    """Cleanup only removes this deployment's own work dir.

    Cross-task / shared / unknown-owner ``.part`` files must survive even when
    no other retained deployment exists: there is no wildcard ``*.part`` sweep
    anymore (ownership rule: never delete files whose owner is unclear).
    """

    container, adapter = blocking_container
    engine = container.engine
    dep = engine.submit("qwen3-0.6b")
    wait_for(lambda: engine.get_deployment(dep["id"])["progress"] >= 20)
    engine.pause(dep["id"])
    wait_for(lambda: engine.get_deployment(dep["id"])["status"] == "paused")

    own_part = container.paths.work_dir / dep["id"] / "own.part"
    own_part.parent.mkdir(parents=True, exist_ok=True)
    own_part.write_bytes(b"a")
    shared_part = container.paths.work_dir / "ComfyUI" / "models" / "shared.part"
    shared_part.parent.mkdir(parents=True, exist_ok=True)
    shared_part.write_bytes(b"shared")
    unrelated_file = shared_part.parent / "keep.safetensors"
    unrelated_file.write_bytes(b"final")

    result = engine.cleanup_partial(dep["id"])
    # Only the deployment's own directory is removed; shared/unknown .part kept.
    assert result["count"] == 1
    assert not own_part.exists()
    assert shared_part.exists()
    assert unrelated_file.exists()

    # Resuming still works after cleanup; a fake cancellation at download is fine.
    resumed = engine.resume(dep["id"])
    wait_for(lambda: engine.get_deployment(resumed["id"])["progress"] >= 20)
    adapter.gate.set()
    wait_for(lambda: engine.get_deployment(resumed["id"])["status"] == "succeeded")


def test_resume_rejects_missing_records_and_cancel_finished_uses_state_error(blocking_container) -> None:
    container, adapter = blocking_container
    engine = container.engine
    with pytest.raises(KeyError):
        engine.pause("dep-missing")
    with pytest.raises(KeyError):
        engine.cleanup_partial("dep-missing")

    dep = engine.submit("qwen3-0.6b")
    wait_for(lambda: engine.get_deployment(dep["id"])["progress"] >= 20)
    engine.cancel(dep["id"])
    cancelled = wait_for(lambda: (d := engine.get_deployment(dep["id"]))["status"] == "cancelled" and d)
    assert cancelled["status"] == "cancelled"
    with pytest.raises(DeploymentStateError):
        engine.cancel(dep["id"])
    # cancelled deployments are resumable.
    adapter.gate.set()
    resumed = engine.resume(dep["id"])
    wait_for(lambda: engine.get_deployment(resumed["id"])["status"] == "succeeded")