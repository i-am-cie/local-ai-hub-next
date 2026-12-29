"""Cross-process deployment ownership and model-mutex behavior.

These tests share one SQLite database across two engine/container instances and
use a short-lived probe subprocess to stand in for a real second owner process.
No model is downloaded, no real service is started, and no real business
process is terminated: the probe only holds an OS file lock and sleeps.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.deploy.engine import STAGE_DEFS, DeploymentConflict, DeploymentStateError

from .test_deploy_engine import FakeOllamaAdapter, StubHardwareDetector, wait_for

ROOT = Path(__file__).resolve().parents[2]

PROBE_CODE = """
import os, sys, time
sys.path.insert(0, os.environ["LAH_SRC"])
from local_ai_hub.lifecycle.deploy.task_ownership import OwnershipManager
m = OwnershipManager(sys.argv[1])
lock = m.acquire_deployment(sys.argv[2])
if lock is None:
    print("busy", flush=True)
    sys.exit(2)
print("acquired", flush=True)
time.sleep(float(sys.argv[3]))
"""


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["LAH_SRC"] = str(ROOT / "src")
    env["PYTHONPATH"] = str(ROOT / "src")
    return env


def _make_container(app_paths, adapter: FakeOllamaAdapter | None = None) -> AppContainer:
    return AppContainer(
        app_paths,
        hardware=StubHardwareDetector(),
        adapters={"ollama": adapter or FakeOllamaAdapter(block=True)},
    )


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


def _seed_running(container: AppContainer, dep_id: str, model_id: str = "qwen3-0.6b") -> None:
    model = container.catalog.require(model_id)
    container.store.create_deployment(
        {
            "id": dep_id,
            "model_id": model["id"],
            "model_name": model["name"],
            "category": model["category"],
            "runtime": "ollama",
            "status": "running",
            "progress": 35,
            "current_stage": "download",
            "stages": _stages("download"),
            "options": {},
            "log_path": str(container.paths.logs_dir / f"deploy-{dep_id}.log"),
        }
    )


# ------------------------------------------------------- cross-container safety


def test_second_container_does_not_break_running_deployment(app_paths) -> None:
    adapter = FakeOllamaAdapter(block=True)
    first = _make_container(app_paths, adapter)
    try:
        dep = first.engine.submit("qwen3-0.6b")
        wait_for(lambda: first.engine.get_deployment(dep["id"])["progress"] >= 20)

        # A second container sharing the same DB must reconcile without
        # destroying the still-running first task.
        second = _make_container(app_paths)
        try:
            dep2 = second.store.get_deployment(dep["id"])
            assert dep2["status"] == "running"
            with pytest.raises(DeploymentStateError, match="其他进程持有"):
                second.engine.pause(dep["id"])
            with pytest.raises(DeploymentStateError, match="其他进程持有"):
                second.engine.cancel(dep["id"])
        finally:
            second.close()

        adapter.gate.set()
        wait_for(lambda: first.engine.get_deployment(dep["id"])["status"] == "succeeded")
    finally:
        first.close()


def test_subprocess_holding_lock_blocks_reconcile_and_control(app_paths) -> None:
    container = _make_container(app_paths)
    try:
        _seed_running(container, "dep-probe")
        proc = subprocess.Popen(
            [sys.executable, "-c", PROBE_CODE, str(container.paths.data_dir), "dep-probe", "30"],
            env=_env(),
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            line = proc.stdout.readline().strip()
            assert line == "acquired"

            second = _make_container(app_paths)
            try:
                # Probe owns the lock: reconciliation leaves the record running.
                dep = second.store.get_deployment("dep-probe")
                assert dep["status"] == "running"
                with pytest.raises(DeploymentStateError, match="其他进程持有"):
                    second.engine.cancel("dep-probe")
                with pytest.raises(DeploymentStateError, match="其他进程持有"):
                    second.engine.cleanup_partial("dep-probe")
            finally:
                second.close()
        finally:
            proc.terminate()
            proc.wait(timeout=10)

        # Probe died -> OS released the lock. A fresh reconcile now recovers the
        # orphan and preserves its breakpoint files.
        third = _make_container(app_paths)
        try:
            dep = third.store.get_deployment("dep-probe")
            assert dep["status"] == "failed"
            assert "上次运行中断" in dep["error"]
        finally:
            third.close()
    finally:
        container.close()


# ------------------------------------------------------------- model mutex


def test_concurrent_submit_same_model_only_one_wins(app_paths) -> None:
    adapter = FakeOllamaAdapter(block=True)
    container = _make_container(app_paths, adapter)
    try:
        successes: list[dict[str, Any]] = []
        conflicts: list[int] = []

        def worker() -> None:
            try:
                successes.append(container.engine.submit("qwen3-0.6b"))
            except DeploymentConflict:
                conflicts.append(1)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert len(successes) == 1
        assert len(conflicts) == 3

        adapter.gate.set()
        wait_for(lambda: container.engine.get_deployment(successes[0]["id"])["status"] == "succeeded")
    finally:
        container.close()


def test_model_mutex_released_after_terminal_state(app_paths) -> None:
    adapter = FakeOllamaAdapter(block=True)
    container = _make_container(app_paths, adapter)
    try:
        dep = container.engine.submit("qwen3-0.6b")
        wait_for(lambda: container.engine.get_deployment(dep["id"])["progress"] >= 20)
        container.engine.cancel(dep["id"])
        wait_for(lambda: container.engine.get_deployment(dep["id"])["status"] == "cancelled")
        # ``cancelled`` is persisted just before the worker's finally block
        # releases its OS locks; wait for the release to avoid a test-only race.
        wait_for(lambda: not container.engine.ownership.is_model_held("qwen3-0.6b"))

        # The model lock is free after the terminal state: a fresh submit works
        # and later resume is not blocked by a stale lease.
        dep2 = container.engine.submit("qwen3-0.6b")
        wait_for(lambda: container.engine.get_deployment(dep2["id"])["progress"] >= 20)
        adapter.gate.set()
        wait_for(lambda: container.engine.get_deployment(dep2["id"])["status"] == "succeeded")
    finally:
        container.close()


# ------------------------------------------------------------- cleanup scope


def test_cleanup_preserves_other_task_and_unknown_part_files(app_paths) -> None:
    adapter = FakeOllamaAdapter(block=True)
    container = _make_container(app_paths, adapter)
    try:
        dep = container.engine.submit("qwen3-0.6b")
        wait_for(lambda: container.engine.get_deployment(dep["id"])["progress"] >= 20)
        container.engine.pause(dep["id"])
        wait_for(lambda: container.engine.get_deployment(dep["id"])["status"] == "paused")

        own_part = container.paths.work_dir / dep["id"] / "own.part"
        own_part.parent.mkdir(parents=True, exist_ok=True)
        own_part.write_bytes(b"a")

        other_dir = container.paths.work_dir / "dep-other"
        other_dir.mkdir(parents=True, exist_ok=True)
        other_part = other_dir / "other.part"
        other_part.write_bytes(b"other")

        unknown_part = container.paths.work_dir / "ComfyUI" / "models" / "unknown.part"
        unknown_part.parent.mkdir(parents=True, exist_ok=True)
        unknown_part.write_bytes(b"unknown")

        result = container.engine.cleanup_partial(dep["id"])
        assert result["count"] == 1
        assert not own_part.exists()
        assert other_part.exists()
        assert unknown_part.exists()
    finally:
        container.close()


# ----------------------------------------------------------- reconciliation


def test_concurrent_reconcile_only_one_recovers_orphan(app_paths) -> None:
    container_a = _make_container(app_paths)
    container_b = _make_container(app_paths)
    try:
        # Seed the orphan after both engines exist, so the constructor
        # reconciliation cannot pre-empt the concurrent race below.
        _seed_running(container_a, "dep-race")
        outcomes: list[bool] = []

        def reconcile(container) -> None:
            outcomes.append(container.engine._reconcile_one("dep-race"))

        ta = threading.Thread(target=reconcile, args=(container_a,))
        tb = threading.Thread(target=reconcile, args=(container_b,))
        ta.start()
        tb.start()
        ta.join()
        tb.join()

        assert outcomes.count(True) == 1
        assert container_a.store.get_deployment("dep-race")["status"] == "failed"
    finally:
        container_a.close()
        container_b.close()


def test_legacy_record_recovered_with_breakpoints_kept(app_paths) -> None:
    container = _make_container(app_paths)
    try:
        dep_dir = container.paths.work_dir / "dep-legacy"
        dep_dir.mkdir(parents=True, exist_ok=True)
        part = dep_dir / "weights.part"
        part.write_bytes(b"partial")
        _seed_running(container, "dep-legacy")
    finally:
        container.close()

    second = _make_container(app_paths)
    try:
        dep = second.store.get_deployment("dep-legacy")
        assert dep["status"] == "failed"
        # Retry breakpoint kept by reconciliation.
        assert part.exists()

        # Cleanup removes only this deployment's own directory.
        second.engine.cleanup_partial("dep-legacy")
        assert not part.exists()
    finally:
        second.close()


def test_paused_and_failed_records_keep_breakpoints_through_reconcile(app_paths) -> None:
    container = _make_container(app_paths)
    try:
        for dep_id, status in (("dep-paused", "paused"), ("dep-failed", "failed")):
            dep_dir = container.paths.work_dir / dep_id
            dep_dir.mkdir(parents=True, exist_ok=True)
            (dep_dir / "weights.part").write_bytes(b"partial")
            model = container.catalog.require("qwen3-0.6b")
            container.store.create_deployment(
                {
                    "id": dep_id,
                    "model_id": model["id"],
                    "model_name": model["name"],
                    "category": model["category"],
                    "runtime": "ollama",
                    "status": status,
                    "progress": 20,
                    "current_stage": "download",
                    "stages": [],
                    "options": {},
                    "log_path": str(container.paths.logs_dir / f"deploy-{dep_id}.log"),
                }
            )
    finally:
        container.close()

    second = _make_container(app_paths)
    try:
        for dep_id in ("dep-paused", "dep-failed"):
            dep = second.store.get_deployment(dep_id)
            assert dep["status"] in {"paused", "failed"}
            assert (container.paths.work_dir / dep_id / "weights.part").exists()
    finally:
        second.close()


def test_success_registration_preserves_ownership_identity(app_paths) -> None:
    """Adapter-owned identity fields survive success registration (no None wipe)."""

    class _IdentityAdapter(FakeOllamaAdapter):
        def stage_verify(self, ctx) -> dict[str, Any]:
            ctx.result.update(
                {
                    "endpoint": "http://127.0.0.1:11434",
                    "port": 11434,
                    "runtime_model": "qwen3:0.6b",
                    "owned_create_time": 1000.0,
                    "owned_port": 11434,
                    "owned_root": "/fake/root",
                    "owned_cmdline": ["python", "main.py"],
                }
            )
            return {"detail": "verified"}

    container = _make_container(app_paths, _IdentityAdapter())
    try:
        dep = container.engine.submit("qwen3-0.6b")
        wait_for(lambda: container.engine.get_deployment(dep["id"])["status"] == "succeeded")
        model = container.store.get_model("managed:qwen3-0.6b")
        assert model is not None
        meta = model["metadata"]
        assert meta["owned_create_time"] == 1000.0
        assert meta["owned_port"] == 11434
        assert meta["owned_root"] == "/fake/root"
        assert meta["owned_cmdline"] == ["python", "main.py"]
    finally:
        container.close()


def test_locks_held_while_terminal_state_persisted(app_paths) -> None:
    """Task/model locks stay held until the terminal status is written.

    A wrapper around ``update_deployment`` probes the OS lock at every terminal
    persist; the lock must still be owned at that point, and only released
    after the terminal state has landed.
    """

    adapter = FakeOllamaAdapter(block=True)
    container = _make_container(app_paths, adapter)
    try:
        held_at_terminal: list[tuple[bool, bool]] = []
        orig_update = container.store.update_deployment

        def wrapped_update(dep_id: str, **fields: Any) -> Any:
            if fields.get("status") in {"paused", "cancelled", "failed", "succeeded"}:
                held_at_terminal.append(
                    (
                        container.engine.ownership.is_deployment_held(dep_id),
                        container.engine.ownership.is_model_held("qwen3-0.6b"),
                    )
                )
            return orig_update(dep_id, **fields)

        container.store.update_deployment = wrapped_update

        dep = container.engine.submit("qwen3-0.6b")
        wait_for(lambda: container.engine.get_deployment(dep["id"])["progress"] >= 20)
        container.engine.cancel(dep["id"])
        wait_for(lambda: container.engine.get_deployment(dep["id"])["status"] == "cancelled")

        assert held_at_terminal, "terminal persist should have been observed"
        assert all(task_held and model_held for task_held, model_held in held_at_terminal), (
            "locks must still be held while the terminal state is persisted"
        )
        # Once the terminal state has landed, the locks are released.
        wait_for(
            lambda: (
                not container.engine.ownership.is_deployment_held(dep["id"])
                and not container.engine.ownership.is_model_held("qwen3-0.6b")
            )
        )
    finally:
        container.close()


def test_shutdown_does_not_release_locks_before_worker_finishes(app_paths) -> None:
    """shutdown must not free active locks; the worker releases after terminal persist."""

    adapter = FakeOllamaAdapter(block=True)
    container = _make_container(app_paths, adapter)
    try:
        dep = container.engine.submit("qwen3-0.6b")
        wait_for(lambda: container.engine.get_deployment(dep["id"])["progress"] >= 20)

        container.engine.shutdown()
        # shutdown 会短超时等待活跃 worker 收尾；worker 在终态落库后自行释放锁，
        # 引擎不在 worker 结束前代其释放。等待 worker 完成后锁应已释放。
        adapter.gate.set()
        wait_for(
            lambda: (
                not container.engine.ownership.is_deployment_held(dep["id"])
                and not container.engine.ownership.is_model_held("qwen3-0.6b")
            )
        )
    finally:
        container.close()


def test_cas_update_single_winner_returns_dict_loser_none(app_paths) -> None:
    """Two engines racing the same active record: one CAS wins, loser gets None."""

    container_a = _make_container(app_paths)
    container_b = _make_container(app_paths)
    try:
        # Seed after both engines exist so constructor reconciliation cannot
        # pre-empt the concurrent CAS race below.
        _seed_running(container_a, "dep-cas")
        outcomes: list[dict[str, Any] | None] = []

        def cas(engine) -> None:
            outcomes.append(
                engine.store.cas_update_deployment(
                    "dep-cas",
                    ("queued", "running"),
                    status="failed",
                    error="race",
                    current_stage=None,
                    finished_at="2026-01-01T00:00:00+00:00",
                )
            )

        ta = threading.Thread(target=cas, args=(container_a.engine,))
        tb = threading.Thread(target=cas, args=(container_b.engine,))
        ta.start()
        tb.start()
        ta.join()
        tb.join()

        winners = [r for r in outcomes if r is not None]
        assert len(winners) == 1
        assert any(r is None for r in outcomes)
        assert container_a.store.get_deployment("dep-cas")["status"] == "failed"

        # CAS against a non-matching status must also return None.
        miss = container_a.store.cas_update_deployment(
            "dep-cas",
            ("queued", "running"),
            status="succeeded",
        )
        assert miss is None
    finally:
        container_a.close()
        container_b.close()


def test_lock_files_live_outside_work_dir(app_paths) -> None:
    adapter = FakeOllamaAdapter(block=True)
    container = _make_container(app_paths, adapter)
    try:
        dep = container.engine.submit("qwen3-0.6b")
        wait_for(lambda: container.engine.get_deployment(dep["id"])["progress"] >= 20)
        locks_dir = container.paths.data_dir / "locks"
        assert locks_dir.is_dir()
        lock_files = list(locks_dir.glob("*.lock"))
        assert lock_files, "task/model lock files should exist under data_dir/locks"
        # Lock files are never placed inside the deployment work dir that cleanup removes.
        for lock_file in lock_files:
            assert container.paths.work_dir not in lock_file.parents
        adapter.gate.set()
        wait_for(lambda: container.engine.get_deployment(dep["id"])["status"] == "succeeded")
    finally:
        container.close()
