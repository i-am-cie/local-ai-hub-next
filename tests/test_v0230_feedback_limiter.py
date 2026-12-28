"""v0.23.0 feedback limiter: SQLite-persisted sliding window.

Covers persistence across instances/restarts, sliding expiry, concurrency and
key/db isolation, failure degradation to memory, default path resolution, and a
restart-style HTTP 429 check. The v0.22.0 HTTP suite stays in
``test_v0220_feedback_server.py`` and is intentionally left untouched.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_hub.feedback import server as server_module
from local_ai_hub.feedback.server import (
    FeedbackServerConfig,
    _SlidingWindowLimiter,
    create_feedback_app,
)
from local_ai_hub.feedback.store import FeedbackStore


# --------------------------------------------------------------------- helpers
def _payload(**extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "bug",
        "title": "下载模型一直失败",
        "description": "点击下载后进度停在 0%，等待十分钟也没有变化，重启软件依旧。",
        "repro_steps": "1. 打开模型下载\n2. 点击下载",
        "expected": "开始下载",
        "actual": "一直显示等待中",
        "lookup_token": "lk_secret-abcdef123456",
    }
    payload.update(extra)
    return payload


def _config(**overrides: Any) -> FeedbackServerConfig:
    return FeedbackServerConfig(
        admin_token="admin-123",
        state_secret="state-secret-123",
        rate_limit_max=2,
        rate_limit_window_seconds=600,
        **overrides,
    )


def _build_http(
    tmp_path: Path,
    *,
    store: FeedbackStore | None = None,
    **config_overrides: Any,
) -> tuple[FeedbackStore, TestClient]:
    feedback_store = store or FeedbackStore(tmp_path / "feedback.db")
    app = create_feedback_app(feedback_store, _config(**config_overrides))
    return feedback_store, TestClient(app)


# ------------------------------------------------------------- persistence
def test_limiter_state_survives_a_second_instance(tmp_path: Path) -> None:
    db = tmp_path / "rl.db"
    first = _SlidingWindowLimiter(2, 600, db_path=db)
    assert first.allow("1.1.1.1")
    assert first.allow("1.1.1.1")
    assert not first.allow("1.1.1.1")

    # "restart": a fresh limiter opening the same database keeps the cap.
    second = _SlidingWindowLimiter(2, 600, db_path=db)
    assert not second.allow("1.1.1.1")
    # A different client key is still served on the second instance.
    assert second.allow("2.2.2.2")


def test_sliding_window_expiry_restores_allow(tmp_path: Path) -> None:
    db = tmp_path / "rl.db"
    limiter = _SlidingWindowLimiter(1, 600, db_path=db)
    assert limiter.allow("k")
    assert not limiter.allow("k")

    # Age the recorded event past the window instead of sleeping in real time.
    old = time.time() - 1_000
    raw = sqlite3.connect(db)
    try:
        raw.execute("UPDATE rate_events SET ts = ? WHERE key = ?", (old, "k"))
        raw.commit()
    finally:
        raw.close()

    assert limiter.allow("k")


# ------------------------------------------------------- concurrency / isolation
def test_concurrent_allows_are_capped(tmp_path: Path) -> None:
    limiter = _SlidingWindowLimiter(5, 600, db_path=tmp_path / "rl.db")
    results: list[bool] = []
    results_lock = threading.Lock()

    def worker() -> None:
        ok = limiter.allow("shared")
        with results_lock:
            results.append(ok)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(results) == 20
    assert sum(results) == 5


def test_different_keys_do_not_affect_each_other(tmp_path: Path) -> None:
    limiter = _SlidingWindowLimiter(2, 600, db_path=tmp_path / "rl.db")
    assert limiter.allow("a")
    assert limiter.allow("a")
    assert not limiter.allow("a")
    assert limiter.allow("b")


def test_separate_db_paths_are_isolated(tmp_path: Path) -> None:
    left = _SlidingWindowLimiter(1, 600, db_path=tmp_path / "left.db")
    right = _SlidingWindowLimiter(1, 600, db_path=tmp_path / "right.db")
    assert left.allow("k")
    assert not left.allow("k")
    assert right.allow("k")


# ------------------------------------------------------------- degradation
def test_db_open_failure_falls_back_to_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*_args: Any, **_kwargs: Any) -> sqlite3.Connection:
        raise sqlite3.OperationalError("boom: read-only directory")

    monkeypatch.setattr(server_module.sqlite3, "connect", _boom)
    limiter = _SlidingWindowLimiter(2, 600, db_path=str(Path("should-not-be-created.db")))

    # allow never raises; the in-memory window still enforces the cap.
    assert limiter.allow("k")
    assert limiter.allow("k")
    assert not limiter.allow("k")
    assert limiter._db_path == ""


def test_db_write_failure_degrades_to_memory(tmp_path: Path) -> None:
    limiter = _SlidingWindowLimiter(2, 600, db_path=tmp_path / "rl.db")

    class _BrokenConnection:
        def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            raise sqlite3.OperationalError("boom: database is locked")

        def close(self) -> None:
            return None

    # Swap in a connection whose every write raises; allow must degrade and keep
    # the memory window instead of propagating the exception.
    limiter._conn = _BrokenConnection()  # type: ignore[assignment]

    assert limiter.allow("k")
    assert limiter.allow("k")
    assert not limiter.allow("k")
    assert limiter._db_path == ""


# ----------------------------------------------------- default path resolution
def test_default_db_path_sits_next_to_store(tmp_path: Path) -> None:
    store = FeedbackStore(tmp_path / "feedback.db")
    _, client = _build_http(tmp_path, store=store)
    limiter = client.app.state.feedback_limiter

    assert Path(limiter._db_path).parent == tmp_path
    assert Path(limiter._db_path).name == "feedback-rate-limit.db"
    assert (tmp_path / "feedback-rate-limit.db").exists()
    assert not (Path.cwd() / "feedback-rate-limit.db").exists()


def test_memory_store_uses_memory_limiter(tmp_path: Path) -> None:
    store = FeedbackStore(":memory:")
    _, client = _build_http(tmp_path, store=store)
    limiter = client.app.state.feedback_limiter

    assert limiter._db_path == ""
    # The in-memory fallback still enforces the HTTP 429 path.
    for _ in range(2):
        assert client.post("/api/v1/feedback/submit", json=_payload()).status_code == 200
    assert client.post("/api/v1/feedback/submit", json=_payload()).status_code == 429


# ------------------------------------------------------------- config/env
def test_from_env_reads_rate_limit_db_env() -> None:
    cfg = FeedbackServerConfig.from_env(
        {"LAH_FEEDBACK_RATE_LIMIT_DB": "/var/data/rl.db", "LAH_FEEDBACK_DB": "/var/data/feedback.db"}
    )
    assert cfg.rate_limit_db_path == "/var/data/rl.db"


# ------------------------------------------------------------- HTTP restart
def test_restarted_app_still_rate_limited(tmp_path: Path) -> None:
    store = FeedbackStore(tmp_path / "feedback.db")
    _, client_one = _build_http(tmp_path, store=store)

    for _ in range(2):
        assert client_one.post("/api/v1/feedback/submit", json=_payload()).status_code == 200
    assert client_one.post("/api/v1/feedback/submit", json=_payload()).status_code == 429

    # "restart": second app over the same store, sharing the persisted limiter DB.
    _, client_two = _build_http(tmp_path, store=store)
    assert client_two.post("/api/v1/feedback/submit", json=_payload()).status_code == 429
