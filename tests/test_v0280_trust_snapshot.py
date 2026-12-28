"""v0.28.0 signed trust snapshot, benchmarks privacy, trust index and UI tests."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from local_ai_hub import model_trials as trials  # noqa: E402
from local_ai_hub.lifecycle.services.agent_mode import AgentModeError, AgentModeService  # noqa: E402
from local_ai_hub.security import ed25519  # noqa: E402
from local_ai_hub.trust_snapshot import (  # noqa: E402
    DOMAIN_PREFIX,
    SnapshotError,
    TrustSnapshotClient,
    blacklist_match,
    build_default_payload,
    cache_is_atomic_ready,
    make_envelope,
    merge_recipes,
    sign_envelope,
    signing_payload,
    validate_envelope,
    verify_envelope,
)


def _signed(seed: str, payload: dict[str, Any], *, version: int = 1, now: datetime | None = None, ttl: int = 14):
    env = make_envelope(payload, version=version, ttl_days=ttl, now=now or datetime(2026, 12, 28, tzinfo=UTC))
    return env, sign_envelope(env, seed)


def _body(env: dict[str, Any]) -> bytes:
    return json.dumps(env, ensure_ascii=False).encode("utf-8")


def test_snapshot_sign_tamper_wrong_key_domain_and_expired() -> None:
    seed, pub = ed25519.generate_keypair()
    _, other_pub = ed25519.generate_keypair()
    payload = build_default_payload(
        benchmarks=[],
        recipes=[{"tier_id": "easy", "model_id": "m1", "quant": "Q4", "recommended": {"num_ctx": 2048}}],
        skill_index=[{"id": "s1", "audit": {"status": "approved"}}],
        mcp_index=[],
        blacklist=[],
    )
    env, sig = _signed(seed, payload, version=5)
    assert verify_envelope(env, sig, public_keys=(pub,))
    assert not verify_envelope(env, sig, public_keys=(other_pub,))
    # Wrong domain separation: raw canonical bytes without the v1 prefix must fail.
    raw_sig = ed25519.sign(
        json.dumps(env, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(), seed
    ).hex()
    assert not verify_envelope(env, raw_sig, public_keys=(pub,))
    tampered = {**env, "payload": {**env["payload"], "recipes": []}}
    assert not verify_envelope(tampered, sig, public_keys=(pub,))
    assert signing_payload(env).startswith(DOMAIN_PREFIX)
    assert validate_envelope(env, now=datetime(2026, 12, 29, tzinfo=UTC))["version"] == 5
    with pytest.raises(SnapshotError):
        validate_envelope(env, now=datetime(2027, 2, 1, tzinfo=UTC))
    bad_schema = {**env, "schema": "evil"}
    assert not verify_envelope(bad_schema, sign_envelope(bad_schema, seed), public_keys=(pub,))
    with pytest.raises(SnapshotError):
        validate_envelope(bad_schema)


def test_snapshot_refresh_atomic_cache_rollback_and_offline_fallback(tmp_path: Path) -> None:
    seed, pub = ed25519.generate_keypair()
    now = [datetime(2026, 12, 28, tzinfo=UTC)]
    env2, sig2 = _signed(seed, build_default_payload(), version=2, now=now[0])
    env1, sig1 = _signed(seed, build_default_payload(), version=1, now=now[0])

    def fetcher_v2(url: str, timeout: float):
        return _body(env2), (sig2 + "\n").encode()

    client = TrustSnapshotClient(
        tmp_path,
        urls=["https://example.invalid/trust-snapshot.json"],
        public_keys=(pub,),
        fetcher=fetcher_v2,
        now=lambda: now[0],
    )
    first = client.refresh()
    assert first["source"] == "network" and first["verified"] and first["fresh"] and first["version"] == 2
    assert client.cache_path.is_file() and client.sig_path.is_file()
    assert cache_is_atomic_ready(client.cache_path)
    assert not list(client.cache_dir.glob("*.tmp"))
    assert client._load_state()["highest_version"] == 2

    # Old version is rejected as rollback; cached v2 remains applied.
    client._fetcher = lambda url, timeout: (_body(env1), (sig1 + "\n").encode())
    rolled = client.refresh()
    assert rolled["version"] == 2 and rolled["source"] == "cache"
    assert any("拒绝回滚" in e for e in rolled.get("errors", []))
    assert client._load_state()["highest_version"] == 2
    assert json.loads(client.cache_path.read_text(encoding="utf-8"))["version"] == 2

    # Tampered network payload never overwrites cache.
    bad = {**env2, "version": 3, "payload": {"recipes": [{"tier_id": "easy", "model_id": "evil"}]}}
    client._fetcher = lambda url, timeout: (_body(bad), (sig2 + "\n").encode())
    bad_res = client.refresh()
    assert bad_res["source"] == "cache" and bad_res["version"] == 2
    assert json.loads(client.cache_path.read_text(encoding="utf-8"))["payload"] == env2["payload"]

    # Offline fallback reads the last verified cache without network.
    offline = TrustSnapshotClient(tmp_path, urls=[], public_keys=(pub,), now=lambda: now[0]).load_offline()
    assert offline["source"] == "cache" and offline["verified"] and offline["version"] == 2

    # Atomic write failure keeps original cache intact and leaves no temp file.
    orig_replace = os.replace

    def boom(src: str, dst: str):
        raise OSError("disk full")

    os.replace = boom  # type: ignore[assignment]
    try:
        with pytest.raises(OSError):
            client._write_cache(b"{}", "bad")
    finally:
        os.replace = orig_replace  # type: ignore[assignment]
    assert json.loads(client.cache_path.read_text(encoding="utf-8"))["version"] == 2
    assert not list(client.cache_dir.glob("*.tmp"))


def test_snapshot_builtin_fallback_expiry_and_recipe_merge(tmp_path: Path) -> None:
    seed, pub = ed25519.generate_keypair()
    now = datetime(2026, 12, 28, tzinfo=UTC)
    payload = build_default_payload(
        recipes=[{"tier_id": "easy", "model_id": "m1", "quant": "Q4", "recommended": {"num_ctx": 8192}}]
    )
    env, sig = _signed(seed, payload, version=7, now=now, ttl=1)
    builtin = tmp_path / "builtin.json"
    builtin.write_text(json.dumps(env), encoding="utf-8")
    builtin.with_name("builtin.json.sig").write_text(sig, encoding="utf-8")
    defaults = [{"tier_id": "easy", "model_id": "m1", "quant": "Q4", "recommended": {"num_ctx": 2048}}]
    expired_now = now + timedelta(days=3)
    client = TrustSnapshotClient(
        tmp_path / "data", urls=[], public_keys=(pub,), builtin_path=builtin, now=lambda: expired_now
    )
    offline = client.load_offline()
    assert offline["source"] == "builtin" and offline["verified"] and not offline["fresh"]
    merged, source = merge_recipes(defaults, offline)
    assert merged[0]["recommended"]["num_ctx"] == 2048 and source == "local-default"
    env_live, sig_live = _signed(seed, payload, version=8, now=expired_now, ttl=5)
    live = {"verified": True, "fresh": True, "version": 8, "generated_at": env_live["generated_at"], "payload": payload}
    merged2, source2 = merge_recipes(defaults, live, tier_id="easy", model_id="m1", quant="Q4")
    assert merged2[0]["recommended"]["num_ctx"] == 8192
    assert merged2[0]["source"] == "trust-snapshot" and source2 == "trust-snapshot-v8"
    # No cache / builtin -> safe defaults only.
    empty = TrustSnapshotClient(tmp_path / "none", urls=[], public_keys=(pub,), builtin_path=tmp_path / "missing.json")
    assert empty.load_offline()["verified"] is False


def test_benchmark_whitelist_privacy_and_ranking_min_samples(monkeypatch: pytest.MonkeyPatch) -> None:
    hardware = {
        "accelerator": {"primary_gpu": "NVIDIA GeForce RTX 5060 Laptop GPU", "vram_total_gb": 8.0, "has_cuda": True},
        "memory": {"total_gb": 16.0},
    }
    rows = trials.anonymized_upload_rows(
        [
            {
                "status": "done",
                "model_id": "qwen3.5-4b",
                "tier_id": "easy",
                "quant": "Q4_K_M",
                "result": {"tokens_per_sec": 33.2, "ttft_s": 0.4, "total_s": 15.0},
                "hostname": "SECRET-PC",
                "path": "C:/Users/alice/secret",
                "serial": "SN-12345",
            }
        ],
        hardware=hardware,
        app_version="0.28.0",
        os_name="Windows",
    )
    assert len(rows) == 1
    row = rows[0]
    assert set(row) == set(trials._ANON_ROW_ALLOWED)
    assert row["gpu_key"] == "nvidia-geforce-rtx-5060-laptop-gpu"
    assert row["gpu_label"] == "NVIDIA GeForce RTX 5060 Laptop GPU"
    assert row["quant"] == "Q4_K_M"
    dumped = json.dumps(row, ensure_ascii=False)
    for forbidden in ("SECRET-PC", "alice", "SN-12345", "C:/Users"):
        assert forbidden not in dumped
    bad_gpu = {"accelerator": {"primary_gpu": "RTX 4090 Serial 99 /home/alice"}}
    assert trials._safe_gpu_fields(bad_gpu) == ("unknown", "unknown")

    captured: dict[str, Any] = {}

    class Resp:
        status_code = 201

        def json(self):
            return []

    def fake_post(url: str, **kwargs: Any):
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        return Resp()

    monkeypatch.setattr("httpx.post", fake_post)
    ok, _ = trials.post_benchmark_upload(
        "https://example.supabase.co",
        "anon",
        [{**row, "hostname": "LEAK", "path": "C:/Users/x", "unknown_col": 1}],
    )
    assert ok
    assert set(captured["json"][0]) == set(trials._ANON_ROW_ALLOWED)
    assert "LEAK" not in json.dumps(captured["json"])

    rpc_rows = [
        {
            "model_id": "a",
            "gpu_key": "rtx",
            "gpu_label": "RTX",
            "ram_bucket": "16GB",
            "quant": "Q4",
            "samples": 2,
            "avg_tokens_per_sec": 999,
        },
        {
            "model_id": "b",
            "gpu_key": "rtx",
            "gpu_label": "RTX",
            "ram_bucket": "16GB",
            "quant": "Q4",
            "samples": 5,
            "avg_tokens_per_sec": 30,
            "median_tokens_per_sec": 29,
            "avg_ttft_s": 0.5,
        },
        {
            "model_id": "c",
            "gpu_key": "rtx",
            "gpu_label": "RTX",
            "ram_bucket": "16GB",
            "quant": "Q4",
            "samples": 4,
            "avg_tokens_per_sec": 45,
            "median_tokens_per_sec": 44,
            "avg_ttft_s": 0.3,
        },
    ]

    class RpcResp:
        status_code = 200

        def json(self):
            return rpc_rows

    monkeypatch.setattr("httpx.post", lambda *a, **k: RpcResp())
    ranked = trials.fetch_benchmark_rankings("https://example.supabase.co", "anon", ["a", "b", "c"], gpu_key="rtx")
    assert [r["model_id"] for r in ranked] == ["c", "b"]
    assert all(r["samples"] >= 3 for r in ranked)


def _agent_with_snapshot(tmp_path: Path, *, payload: dict[str, Any] | None = None) -> tuple[AgentModeService, Path]:
    seed, pub = ed25519.generate_keypair()
    env, sig = _signed(seed, payload or build_default_payload(), version=3)
    builtin = tmp_path / "builtin.json"
    builtin.write_text(json.dumps(env), encoding="utf-8")
    builtin.with_name("builtin.json.sig").write_text(sig, encoding="utf-8")
    svc = object.__new__(AgentModeService)
    svc.c = SimpleNamespace()
    svc.paths = SimpleNamespace(data_dir=tmp_path)
    svc.base_dir = tmp_path / "agent_mode"
    svc.cache_dir = svc.base_dir / "cache"
    svc.user_skills_dir = tmp_path / "skills"
    svc.backups_dir = tmp_path / "backups"
    svc.trust_client = TrustSnapshotClient(
        tmp_path, urls=[], public_keys=(pub,), builtin_path=builtin, now=lambda: datetime(2026, 12, 28, tzinfo=UTC)
    )
    svc._trust_last = None
    svc._network_disabled = lambda: True  # type: ignore[method-assign]
    svc._github_token = lambda: ""  # type: ignore[method-assign]
    svc._load_cache = lambda name: {}  # type: ignore[method-assign]
    svc._save_cache = lambda name, data: None  # type: ignore[method-assign]
    return svc, builtin


def test_agent_trust_index_blacklist_unreviewed_and_search(tmp_path: Path) -> None:
    payload = build_default_payload(
        recipes=[],
        skill_index=[
            {
                "id": "safe-skill",
                "repo": "good/safe-skill",
                "sha256": "a" * 64,
                "stars": 1200,
                "score": 98,
                "audit": {"status": "approved", "findings": []},
                "permissions": ["read_files"],
                "updated_at": "2026-12-28",
            },
        ],
        mcp_index=[
            {
                "id": "safe-mcp",
                "name": "Safe MCP",
                "repo": "good/safe-mcp",
                "score": 95,
                "audit": {"status": "approved"},
                "permissions": ["tools:read"],
                "updated_at": "2026-12-28",
            },
        ],
        blacklist=[
            {"repo": "evil/malware", "reason": "steals tokens"},
            {"sha256": "f" * 64, "reason": "known bad archive"},
            {"id": "bad-skill", "reason": "malicious commands"},
        ],
    )
    svc, _ = _agent_with_snapshot(tmp_path, payload=payload)
    assert svc.trust_snapshot()["verified"] is True
    assert svc.trust_snapshot()["counts"]["skill_index"] == 1

    # Blacklist matching by repo / sha256 / id.
    for cand in (
        {"repo": "evil/malware"},
        {"sha256": "f" * 64},
        {"id": "bad-skill"},
    ):
        assert blacklist_match(cand, payload["blacklist"]) is not None
    assert blacklist_match({"repo": "good/safe-skill"}, payload["blacklist"]) is None
    with pytest.raises(AgentModeError, match="黑名单"):
        svc._check_trust_candidate({"repo": "evil/malware"}, kind="skill", approved_second=True)
    # Unreviewed source is blocked by default, allowed only after explicit second confirm.
    with pytest.raises(AgentModeError, match="未审核"):
        svc._check_trust_candidate(
            {"id": "random", "repo": "x/y", "name": "random"}, kind="skill", approved_second=False
        )
    audit = svc._check_trust_candidate(
        {"id": "random", "repo": "x/y", "name": "random"}, kind="skill", approved_second=True
    )
    assert audit["status"] == "unreviewed" and audit["label"] == "未审核"
    approved = svc._check_trust_candidate({"repo": "good/safe-skill"}, kind="skill", approved_second=False)
    assert approved["status"] == "approved" and approved["score"] == 98

    # Discovery search prioritizes trusted index, labels unreviewed and removes blacklisted.
    skills = svc.search_skills("技能", use_github=False)
    assert all("trust_audit" in item for item in skills["results"])
    assert skills["results"][0]["trust_audit"]["label"] in {"审核通过", "未审核", "内置精选"}
    mcp = svc.search_mcp("mcp", use_github=False)
    assert all("trust_audit" in item for item in mcp["results"])
    labels = [item["trust_audit"]["label"] for item in mcp["results"]]
    assert "审核通过" in labels or any(item["unreviewed"] for item in mcp["results"])

    # _do_install_skill rejects blacklisted before any network access.
    task = {"id": "t1", "approval": {"second_confirmed": False}, "items": []}
    item = {"log": []}
    with pytest.raises(AgentModeError, match="黑名单"):
        svc._do_install_skill(
            task, item, {"candidate": {"id": "mal", "source": "github", "repo": "evil/malware", "ref": "abc"}}
        )
    # Unreviewed candidate blocked even after resolving ref.
    svc._resolve_github_ref = lambda repo, ref: "1" * 40  # type: ignore[method-assign]
    with pytest.raises(AgentModeError, match="未审核"):
        svc._do_install_skill(
            task, item, {"candidate": {"id": "rand", "name": "Rand", "source": "github", "repo": "x/y", "ref": "HEAD"}}
        )
    # Approved index passes trust gate; local static audit + hash still run; install succeeds.
    svc._fetch_github_archive = lambda repo, ref: b"fake-archive"  # type: ignore[method-assign]
    svc._extract_skill_files = lambda archive, path: {"SKILL.md": "# Safe skill"}  # type: ignore[method-assign]
    svc.audit_skill_files = lambda files, candidate=None, sha256="": {"ok": True, "findings": [], "sha256": sha256}  # type: ignore[method-assign]
    svc._register_user_skill = lambda meta, target: None  # type: ignore[method-assign]
    task2 = {"id": "t2", "approval": {"second_confirmed": False}, "items": []}
    msg, rollback = svc._do_install_skill(
        task2,
        {"log": []},
        {
            "candidate": {
                "id": "safe-skill",
                "name": "Good",
                "source": "github",
                "repo": "good/safe-skill",
                "ref": "abc",
            }
        },
    )
    assert "已安装技能" in msg
    assert (tmp_path / "skills" / "safe-skill" / ".agent_meta.json").is_file()
    meta = json.loads((tmp_path / "skills" / "safe-skill" / ".agent_meta.json").read_text(encoding="utf-8"))
    assert meta["trust_audit"]["status"] == "approved" and rollback["type"] == "restore_skill"


def test_skill_item_labels_unreviewed(tmp_path: Path) -> None:
    payload = build_default_payload(
        recipes=[],
        skill_index=[],
        mcp_index=[],
        blacklist=[{"repo": "evil/malware"}],
    )
    svc, _ = _agent_with_snapshot(tmp_path, payload=payload)
    snap = {"skills": [], "mcp_servers": []}
    item = svc._skill_item("请安装一个技能", snap, required=True)
    assert item is not None
    assert "未审核" in item["title"] or "审核通过" in item["title"]
    assert item["runs_third_party"] is True


def test_onboarding_community_rankings_ui(tmp_path: Path) -> None:
    from PySide6.QtWidgets import QApplication, QLabel

    from local_ai_hub.desktop.pages.onboarding import OnboardingPage

    app = QApplication.instance() or QApplication([])
    empty = OnboardingPage._community_rankings_card(
        None,
        {
            "community_gpu": {"gpu_key": "rtx", "gpu_label": "RTX 5060", "ram_bucket": "16GB"},
            "community_rankings": [],
            "trust_snapshot": {"verified": True, "fresh": True, "version": 2},
        },
    )
    texts = [w.text() for w in empty.findChildren(QLabel)]
    assert any("暂无" in t for t in texts)
    assert any("可信快照 v2" in t for t in texts)
    filled = OnboardingPage._community_rankings_card(
        None,
        {
            "community_gpu": {"gpu_key": "rtx", "gpu_label": "RTX 5060", "ram_bucket": "16GB"},
            "community_rankings": [
                {
                    "model_id": "qwen3.5-4b",
                    "quant": "Q4_K_M",
                    "ram_bucket": "16GB",
                    "samples": 7,
                    "avg_tokens_per_sec": 33.2,
                    "median_tokens_per_sec": 32.0,
                    "avg_ttft_s": 0.4,
                }
            ],
            "recipe_source": "trust-snapshot-v2",
            "trust_snapshot": {"verified": True, "fresh": True, "version": 2, "generated_at": "2026-12-28T00:00:00Z"},
        },
    )
    texts2 = [w.text() for w in filled.findChildren(QLabel)]
    assert any("均值" in t and "7 个样本" in t for t in texts2)
    assert any("trust-snapshot-v2" in t for t in texts2)
    app.processEvents()
