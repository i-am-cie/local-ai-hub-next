"""Startup recovery for deployments orphaned by a crash or app restart.

Deployment execution state lives in memory. Persisted queued/running records
must be reconciled when a new engine starts, otherwise pause/cancel/resume and
cleanup all reject them forever.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.deploy.engine import STAGE_DEFS
from local_ai_hub.lifecycle.main import create_app

from .test_deploy_engine import FakeOllamaAdapter, StubHardwareDetector, wait_for


def _stages(running_stage: str | None) -> list[dict[str, Any]]:
    stages: list[dict[str, Any]] = []
    seen_running = False
    for stage_id, title in STAGE_DEFS:
        if running_stage is None:
            status = "pending"
        elif stage_id == running_stage:
            status = "running"
            seen_running = True
        elif not seen_running:
            status = "succeeded"
        else:
            status = "pending"
        stages.append(
            {
                "id": stage_id,
                "title": title,
                "status": status,
                "detail": "",
                "started_at": None,
                "finished_at": None,
            }
        )
    return stages


def _seed_deployment(
    container: AppContainer,
    dep_id: str,
    status: str,
    *,
    current_stage: str | None = "download",
    progress: int = 35,
    error: str | None = None,
    finished_at: str | None = None,
) -> None:
    model = container.catalog.require("qwen3-0.6b")
    container.store.create_deployment(
        {
            "id": dep_id,
            "model_id": model["id"],
            "model_name": model["name"],
            "category": model["category"],
            "runtime": "ollama",
            "status": status,
            "progress": progress,
            "current_stage": current_stage,
            "stages": _stages(current_stage if status == "running" else None),
            "options": {},
            "error": error,
            "log_path": str(container.paths.logs_dir / f"deploy-{dep_id}.log"),
            "finished_at": finished_at,
        }
    )


def _make_container(app_paths) -> AppContainer:
    return AppContainer(app_paths, hardware=StubHardwareDetector(), adapters={"ollama": FakeOllamaAdapter()})


def test_startup_reconciles_only_orphaned_active_deployments(app_paths) -> None:
    first = _make_container(app_paths)
    try:
        _seed_deployment(first, "dep-queued", "queued", current_stage=None, progress=0)
        _seed_deployment(first, "dep-running", "running", current_stage="download", progress=35)
        _seed_deployment(first, "dep-succeeded", "succeeded", current_stage=None, progress=100)
        _seed_deployment(first, "dep-paused", "paused", current_stage="download", progress=60)
        _seed_deployment(
            first,
            "dep-failed",
            "failed",
            current_stage="download",
            progress=20,
            error="old failure",
            finished_at="2026-01-01T00:00:00+00:00",
        )
        _seed_deployment(first, "dep-cancelled", "cancelled", current_stage="download", progress=10)
        assert {d["id"] for d in first.store.list_active_deployments()} == {"dep-queued", "dep-running"}
    finally:
        first.close()

    second = _make_container(app_paths)
    try:
        assert second.store.list_active_deployments() == []
        assert second.store.list_deployments(active_only=True) == []

        for dep_id in ("dep-queued", "dep-running"):
            dep = second.engine.get_deployment(dep_id)
            assert dep["status"] == "failed"
            assert "上次运行中断" in dep["error"]
            assert "重试部署" in dep["error"] and "清理未完成文件" in dep["error"]
            assert dep["current_stage"] is None
            assert dep["finished_at"]
            assert "启动对账" in second.engine.get_logs(dep_id)["content"]

        running = second.engine.get_deployment("dep-running")
        stages = {stage["id"]: stage for stage in running["stages"]}
        assert running["progress"] == 35
        assert stages["preflight"]["status"] == "succeeded"
        assert stages["download"]["status"] == "failed"
        assert "阶段中断" in stages["download"]["detail"]
        assert stages["verify"]["status"] == "pending"

        queued = second.engine.get_deployment("dep-queued")
        assert queued["progress"] == 0
        assert all(stage["status"] == "pending" for stage in queued["stages"])

        # Terminal records are never rewritten by reconciliation.
        assert second.engine.get_deployment("dep-succeeded")["status"] == "succeeded"
        assert second.engine.get_deployment("dep-paused")["status"] == "paused"
        failed = second.engine.get_deployment("dep-failed")
        assert failed["status"] == "failed" and failed["error"] == "old failure"
        assert second.engine.get_deployment("dep-cancelled")["status"] == "cancelled"
    finally:
        second.close()


def test_reconciled_deployment_recovers_end_to_end_through_http_and_mcp(app_paths) -> None:
    first = _make_container(app_paths)
    try:
        _seed_deployment(first, "dep-http", "running", current_stage="download", progress=42)
        _seed_deployment(first, "dep-mcp", "running", current_stage="verify", progress=86)
        mcp_part = app_paths.work_dir / "dep-mcp" / "weights.part"
        mcp_part.parent.mkdir(parents=True, exist_ok=True)
        mcp_part.write_bytes(b"partial")
    finally:
        first.close()

    second = _make_container(app_paths)
    try:
        app = create_app(second)
        with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as client:
            dep = client.get("/api/deployments/dep-http").json()
            assert dep["status"] == "failed" and "上次运行中断" in dep["error"]

            # No longer stuck as an active job: state errors are explicit, not deadlocks.
            pause = client.post("/api/deployments/dep-http/pause")
            assert pause.status_code == 409 and "无法暂停" in pause.json()["detail"]
            cancel = client.post("/api/deployments/dep-http/cancel")
            assert cancel.status_code == 409 and "无法取消" in cancel.json()["detail"]

            resumed = client.post("/api/deployments/dep-http/resume")
            assert resumed.status_code == 200, resumed.text
            resumed_payload = resumed.json()
            assert resumed_payload["options"]["resumed_from"] == "dep-http"
            wait_for(
                lambda: client.get(f"/api/deployments/{resumed_payload['id']}").json()["status"] == "succeeded"
            )

            cleaned = client.post("/api/deployments/dep-mcp/cleanup")
            assert cleaned.status_code == 200, cleaned.text
            assert cleaned.json()["count"] >= 1
            assert not mcp_part.exists()

        # MCP sees the same reconciled state; resuming is a write tool that now
        # requires the explicit mcp_write_access opt-in (default is off).
        second.settings.update({"features": {"mcp_write_access": True}})
        got = second.mcp.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "get_deployment", "arguments": {"deployment_id": "dep-mcp"}},
            }
        )
        assert got["result"]["isError"] is False, got
        dep_payload = json.loads(got["result"]["content"][0]["text"])
        assert dep_payload["status"] == "failed" and "上次运行中断" in dep_payload["error"]

        resumed_mcp = second.mcp.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "resume_deployment", "arguments": {"deployment_id": "dep-mcp"}},
            }
        )
        assert resumed_mcp["result"]["isError"] is False, resumed_mcp
        mcp_new = json.loads(resumed_mcp["result"]["content"][0]["text"])
        assert mcp_new["id"] != "dep-mcp"
        wait_for(lambda: second.engine.get_deployment(mcp_new["id"])["status"] == "succeeded")
    finally:
        second.close()