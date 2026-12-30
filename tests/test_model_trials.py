"""v0.26.0 引导末尾模型建议 / 实测 / 匿名上传测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from local_ai_hub import model_trials as trials
from local_ai_hub.catalog import ModelCatalog as CoreCatalog
from local_ai_hub.config import get_paths as core_get_paths
from local_ai_hub.h3_reference import H3_NVFP4_DISPLAY_NAME
from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths
from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.core.catalog import ModelCatalog as LifecycleCatalog
from local_ai_hub.model_trials import QWEN_IMAGE_DISPLAY_NAME
from local_ai_hub.tiers import load_tiers


def _catalogs() -> tuple[CoreCatalog, LifecycleCatalog, dict[str, Any]]:
    cp = core_get_paths()
    root = Path(__file__).resolve().parents[1]
    return (
        CoreCatalog(cp.catalog_file),
        LifecycleCatalog(root / "src" / "local_ai_hub" / "lifecycle" / "data" / "model_catalog.json"),
        load_tiers(cp.tiers_file),
    )


def test_build_trial_options_four_tiers_with_predictions(reference_hardware: dict[str, Any]) -> None:
    core, life, tiers = _catalogs()
    opts = trials.build_trial_options(
        core_catalog=core,
        lifecycle_catalog=life,
        hardware=reference_hardware,
        installed_map={},
        tiers_data=tiers,
        benchmark_records=[],
        recommended_tier="balanced",
    )
    assert opts["recommended_tier"] == "balanced"
    ids = [t["id"] for t in opts["tiers"]]
    assert ids == ["easy", "balanced", "hard", "extreme"]
    assert next(t for t in opts["tiers"] if t["id"] == "balanced")["recommended"] is True
    configs = [c for t in opts["tiers"] for c in t["configs"]]
    assert len(configs) >= 4
    model_ids = [c["model_id"] for c in configs]
    assert len(model_ids) == len(set(model_ids)), "同一模型不应出现在多个档位"
    assert all(c["testable"] and c["predicted"]["tokens_per_sec"] > 0 for c in configs)
    assert all(c["predicted"]["time_512_s"] > 0 for c in configs)

    # Extreme 档位在 8GB/16GB 机器上必须明确标注「可能写入磁盘」，内存卸载档标注不写盘。
    extreme = [c for t in opts["tiers"] if t["id"] == "extreme" for c in t["configs"]]
    qwen4 = next(c for c in extreme if c["model_id"] == "qwen4-35b-a3b")
    assert qwen4["fit"]["uses_disk_streaming"] is True
    assert "可能写入磁盘" in qwen4["fit"]["resource_label"]
    hard = [c for t in opts["tiers"] if t["id"] == "hard" for c in t["configs"]]
    qwen38 = next(c for c in hard if c["model_id"] == "qwen3.8-27b")
    assert qwen38["fit"]["uses_disk_streaming"] is False
    assert "不写盘" in qwen38["fit"]["resource_label"]
    hard_tier = next(t for t in opts["tiers"] if t["id"] == "hard")
    extreme_tier = next(t for t in opts["tiers"] if t["id"] == "extreme")
    # 8GB/16GB 下 H3 只出现在一个档位（不跨档重复），且明确标注 6GB 写盘。
    assert "可能写入磁盘" in extreme_tier["resource_label"]
    assert "可能写入磁盘" not in hard_tier["resource_label"]
    h3_bundle = next(b for b in extreme_tier["bundles"] if b["category"] == "video")
    assert "MiniMax H3" in h3_bundle["name"]
    assert h3_bundle["ssd_stream"] is True
    assert "每镜约 6GB 写盘" in h3_bundle["note"]
    all_bundle_names = [
        (b["category"], b["name"])
        for t in opts["tiers"]
        for b in t.get("bundles") or []
        if b.get("name")
    ]
    assert len(all_bundle_names) == len(set(all_bundle_names))


def test_trial_configs_expose_profile_generation_characteristics(reference_hardware: dict[str, Any]) -> None:
    core, life, tiers = _catalogs()
    opts = trials.build_trial_options(
        core_catalog=core,
        lifecycle_catalog=life,
        hardware=reference_hardware,
        installed_map={},
        tiers_data=tiers,
        benchmark_records=[],
    )
    configs = [c for t in opts["tiers"] for c in t["configs"]]
    assert configs
    for cfg in configs:
        assert cfg["generation_summary"]
        assert cfg["generation_characteristics"].get("suitable_scenarios")
        assert cfg["generation_characteristics"].get("weaknesses")
        assert cfg["profile"]["runtime_status"] == "supported"
        assert "（本机）" not in cfg["name"]
    for tier in opts["tiers"]:
        for bundle in tier.get("bundles") or []:
            if not bundle.get("model_id"):
                continue
            assert "（本机）" not in bundle["name"]
            assert bundle.get("generation_summary")
            assert bundle.get("generation_characteristics", {}).get("suitable_scenarios")
            assert bundle.get("profile", {}).get("profile_id")


def test_trial_bundles_use_h3_nvfp4_on_8gb_32gb(reference_hardware: dict[str, Any]) -> None:
    core, life, tiers = _catalogs()
    hw = dict(reference_hardware)
    hw["memory"] = {**hw["memory"], "total_gb": 31.4, "available_gb": 22.0}
    hw["profile"] = {**hw["profile"], "ram_gb": 31.4}
    opts = trials.build_trial_options(
        core_catalog=core,
        lifecycle_catalog=life,
        hardware=hw,
        installed_map={},
        tiers_data=tiers,
        benchmark_records=[],
    )
    videos = [b for t in opts["tiers"] for b in t["bundles"] if b["category"] == "video" and b.get("name")]
    h3_videos = [b for b in videos if b["name"] == H3_NVFP4_DISPLAY_NAME]
    assert len(h3_videos) == 1, "H3 只应出现在一个档位，避免跨档重复"
    images = [b for t in opts["tiers"] for b in t["bundles"] if b["category"] == "image" and b.get("name")]
    qwen_images = [b for b in images if b["name"] == QWEN_IMAGE_DISPLAY_NAME]
    assert len(qwen_images) == 1, "Qwen-Image 2.1 只应出现在一个档位"
    assert all("Wan 2.2" not in name and "LTX" not in name for name in [b["name"] for b in h3_videos])
    # 各品类跨档不重复（同名同品类最多出现一次）。
    keys = [(b["category"], b["name"]) for t in opts["tiers"] for b in t["bundles"] if b.get("name")]
    assert len(keys) == len(set(keys)), keys
    balanced = next(t for t in opts["tiers"] if t["id"] == "balanced")
    assert any(b["category"] == "image" and b["name"] == QWEN_IMAGE_DISPLAY_NAME for b in balanced["bundles"]) is False
    extreme = next(t for t in opts["tiers"] if t["id"] == "extreme")
    assert any(b["category"] == "image" and b["name"] == QWEN_IMAGE_DISPLAY_NAME for b in extreme["bundles"])
    assert any(b["category"] == "video" and b["name"] == H3_NVFP4_DISPLAY_NAME for b in extreme["bundles"])
    assert "写入磁盘" not in extreme["resource_label"]
    assert all(c["fit"]["uses_disk_streaming"] is False for c in extreme["configs"])

    hw16 = dict(reference_hardware)
    opts16 = trials.build_trial_options(
        core_catalog=core,
        lifecycle_catalog=life,
        hardware=hw16,
        installed_map={},
        tiers_data=tiers,
        benchmark_records=[],
    )
    videos16 = [b for t in opts16["tiers"] for b in t["bundles"] if b["category"] == "video" and b.get("name")]
    h3_16 = [b for b in videos16 if b["name"] == H3_NVFP4_DISPLAY_NAME]
    assert len(h3_16) == 1
    assert h3_16[0]["ssd_stream"] is True and "每镜约 6GB 写盘" in h3_16[0]["note"]
    images16 = [b["name"] for t in opts16["tiers"] for b in t["bundles"] if b["category"] == "image" and b.get("name")]
    assert len(images16) == len(set(images16)), "image bundle 不应跨档重复"
    # 8GB+16GB 图像档按真实 fit/质量自然选 SDXL；Qwen-Image 2.1 不在此档硬凑。
    assert images16 == ["Stable Diffusion XL Base 1.0"]
    assert QWEN_IMAGE_DISPLAY_NAME not in images16


def test_trial_tier_resource_badges_follow_text_configs_not_bundles(
    reference_hardware: dict[str, Any],
) -> None:
    core, life, tiers = _catalogs()
    hw = dict(reference_hardware)
    hw["memory"] = {**hw["memory"], "total_gb": 31.4, "available_gb": 22.0}
    hw["profile"] = {**hw["profile"], "ram_gb": 31.4}
    opts = trials.build_trial_options(
        core_catalog=core,
        lifecycle_catalog=life,
        hardware=hw,
        installed_map={},
        tiers_data=tiers,
        benchmark_records=[],
    )
    by_id = {t["id"]: t for t in opts["tiers"]}
    # 8GB+32GB 轻松档只有 Qwen3.5 4B 全量驻留；配套 SDXL 需内存卸载，不得污染档位徽标。
    easy = by_id["easy"]
    assert len(easy["configs"]) == 1
    assert easy["configs"][0]["fit"]["fit"] == "ideal"
    assert easy["configs"][0]["fit"]["needs_offload"] is False
    assert easy["resource_label"] == "全量驻留显存"
    assert any(b.get("needs_offload") for b in easy["bundles"] if b.get("category") == "image")
    # 单配置档位不再使用“部分配置”措辞。
    for tier in opts["tiers"]:
        assert "部分配置" not in tier["resource_label"], (tier["id"], tier["resource_label"])
    assert by_id["balanced"]["resource_label"] == "可运行 · 无需卸载"
    assert by_id["hard"]["resource_label"] == "内存卸载 · 不写盘"
    assert by_id["extreme"]["resource_label"] == "内存卸载 · 不写盘"

    # 16GB 内存下 extreme 的单配置本身走磁盘流式，应直接标注写入磁盘而非“部分配置”。
    opts16 = trials.build_trial_options(
        core_catalog=core,
        lifecycle_catalog=life,
        hardware=reference_hardware,
        installed_map={},
        tiers_data=tiers,
        benchmark_records=[],
    )
    by_id16 = {t["id"]: t for t in opts16["tiers"]}
    assert by_id16["hard"]["resource_label"] == "内存卸载 · 不写盘"
    assert by_id16["extreme"]["resource_label"] == "可能写入磁盘（SSD 流式）"


def test_tier_resource_summary_multi_config_states() -> None:
    def cfg(fit: str, *, offload: bool = False, disk: bool = False) -> dict[str, Any]:
        return {"fit": {"fit": fit, "needs_offload": offload, "uses_disk_streaming": disk}}

    assert trials._tier_resource_summary([]) == ("暂无测试配置", "gray")
    assert trials._tier_resource_summary([cfg("ideal"), cfg("ideal")]) == (
        "全部配置全量驻留显存",
        "green",
    )
    assert trials._tier_resource_summary([cfg("good"), cfg("good")]) == (
        "全部配置可运行 · 无需卸载",
        "cyan",
    )
    assert trials._tier_resource_summary([cfg("ideal"), cfg("good", offload=True)]) == (
        "部分配置走内存卸载（不写盘）",
        "cyan",
    )
    assert trials._tier_resource_summary([cfg("good", offload=True), cfg("good", offload=True)]) == (
        "全部配置走内存卸载（不写盘）",
        "cyan",
    )
    assert trials._tier_resource_summary([cfg("extreme", offload=True, disk=True)]) == (
        "可能写入磁盘（SSD 流式）",
        "amber",
    )
    assert trials._tier_resource_summary([cfg("good"), cfg("extreme", offload=True, disk=True)]) == (
        "部分配置可能写入磁盘",
        "amber",
    )
    assert trials._tier_resource_summary([cfg("ideal"), cfg("good")]) == (
        "可运行，部分配置需就近释放资源（不写盘）",
        "cyan",
    )
    assert trials._tier_resource_summary([cfg("tight")]) == (
        "可运行，需就近释放资源（不写盘）",
        "cyan",
    )


def test_high_end_hardware_has_no_disk_streaming_in_extreme(high_end_hardware: dict[str, Any]) -> None:
    core, life, tiers = _catalogs()
    opts = trials.build_trial_options(
        core_catalog=core,
        lifecycle_catalog=life,
        hardware=high_end_hardware,
        installed_map={},
        tiers_data=tiers,
        benchmark_records=[],
    )
    extreme = [c for t in opts["tiers"] if t["id"] == "extreme" for c in t["configs"]]
    assert extreme
    assert all(not c["fit"]["uses_disk_streaming"] for c in extreme)


def test_predict_metrics_prefers_local_benchmark(reference_hardware: dict[str, Any]) -> None:
    model = {"size_gb": 4.2, "speed_score": 8.0}
    est = trials.predict_text_metrics(model, reference_hardware)
    assert est["confidence"] == "estimated"
    measured = trials.predict_text_metrics(
        model,
        reference_hardware,
        benchmark={"tokens_per_sec": 20.0, "ttft_s": 1.5},
    )
    assert measured["confidence"] == "local_verified"
    assert measured["tokens_per_sec"] == 20.0
    assert measured["time_512_s"] == pytest.approx(27.1, abs=0.1)
    assert est["tokens_per_sec"] != 20.0


def test_anonymized_upload_rows_only_allowlisted_fields(reference_hardware: dict[str, Any]) -> None:
    items = [
        {
            "model_id": "qwen3.5-4b",
            "tier_id": "easy",
            "status": "done",
            "name": "Qwen3.5 4B",
            "result": {
                "tokens_per_sec": 31.234,
                "ttft_s": 0.8123,
                "total_s": 15.434,
                "sample": "不应上传的生成文本",
                "endpoint": "http://127.0.0.1:11434",
                "hostname": "my-secret-host",
                "hardware_fingerprint": "abcdef",
            },
        },
        {"model_id": "ignored", "status": "failed", "result": None},
    ]
    rows = trials.anonymized_upload_rows(items, hardware=reference_hardware, app_version="0.26.0", os_name="Windows")
    assert len(rows) == 1
    row = rows[0]
    assert set(row) == set(trials._ANON_ROW_ALLOWED)
    assert row["model_id"] == "qwen3.5-4b"
    assert row["tokens_per_sec"] == 31.23
    assert row["vram_gb"] == 8.0
    assert row["ram_gb"] == 15.7
    assert row["cpu_only"] is False
    assert row["os_name"] == "windows"
    for forbidden in ("sample", "endpoint", "hostname", "hardware_fingerprint", "name"):
        assert forbidden not in row


def test_upload_helpers_use_anon_key_and_degrade_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    class _Resp:
        def __init__(self, status: int, payload: Any = None) -> None:
            self.status_code = status
            self._payload = payload
            self.text = ""

        def json(self) -> Any:
            if self._payload is None:
                raise ValueError("no json")
            return self._payload

    def fake_post(url: str, **kwargs: Any) -> _Resp:
        calls.append({"url": url, **kwargs})
        if url.endswith("/rpc/model_benchmark_stats"):
            return _Resp(
                200, [{"model_id": "qwen3.5-4b", "samples": 12, "avg_tokens_per_sec": 30.5, "avg_ttft_s": 0.9}]
            )
        return _Resp(201)

    import httpx

    monkeypatch.setattr(httpx, "post", fake_post)
    stats = trials.fetch_community_stats("https://example.supabase.co/", "anon-key", ["qwen3.5-4b"])
    assert stats["qwen3.5-4b"]["samples"] == 12
    assert stats["qwen3.5-4b"]["avg_tokens_per_sec"] == 30.5
    assert calls[0]["json"] == {"p_model_ids": ["qwen3.5-4b"]}
    assert calls[0]["headers"]["Authorization"] == "Bearer anon-key"

    rows = [{"report_id": "a" * 32, "model_id": "qwen3.5-4b", "forbidden": "x"}]
    ok, message = trials.post_benchmark_upload("https://example.supabase.co", "anon-key", rows)
    assert ok is True
    assert "1 条" in message
    assert calls[1]["url"].endswith("/rest/v1/model_benchmarks")
    assert set(calls[1]["json"][0]) <= set(trials._ANON_ROW_ALLOWED)
    assert "forbidden" not in calls[1]["json"][0]
    assert calls[1]["headers"]["apikey"] == "anon-key"


def test_trial_state_roundtrip_and_normalize(tmp_path: Path) -> None:
    state = trials.empty_trial_state()
    state["run"]["status"] = "completed"
    state["upload"]["status"] = "uploaded"
    path = tmp_path / "model_trials.json"
    trials.save_trial_state(path, state)
    loaded = trials.load_trial_state(path)
    assert loaded["run"]["status"] == "completed"
    assert loaded["upload"]["status"] == "uploaded"
    broken = trials.normalize_trial_state({"run": "bad", "upload": {"status": "declined"}})
    assert broken["run"]["status"] == "idle"
    assert broken["run"]["items"] == []
    assert broken["upload"]["status"] == "declined"


def test_onboarding_trial_thread_downloads_tests_and_uploads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    from local_ai_hub.lifecycle.services import onboarding as onboarding_mod

    paths = LifecyclePaths.resolve(data_dir=tmp_path / "data")
    paths.ensure_runtime_dirs()
    container = AppContainer(paths)
    try:
        ob = container.onboarding
        managed_record = {
            "uid": "managed:qwen3.5-4b",
            "model_id": "qwen3.5-4b",
            "runtime_model": "qwen3.5-4b:latest",
            "endpoint": "http://127.0.0.1:11434",
        }
        dep_holder = {"dep": {"id": "dep-1", "status": "queued", "progress": 0, "current_stage": "preflight"}}

        def fake_submit(model_id: str, **kwargs: Any) -> dict[str, Any]:
            return {"id": "dep-1", "status": "queued"}

        def fake_get_deployment(dep_id: str) -> dict[str, Any]:
            dep = dep_holder["dep"]
            if dep["status"] == "succeeded":
                return dep
            dep = {"id": "dep-1", "status": "running", "progress": 60, "current_stage": "download"}
            dep_holder["dep"] = dep
            # Next poll will complete.
            dep_holder["dep"] = {**dep, "status": "succeeded", "progress": 100, "current_stage": "verify"}
            return {**dep, "status": "running", "progress": 60, "current_stage": "download"}

        monkeypatch.setattr(
            container.store,
            "get_model",
            lambda uid: (
                managed_record if uid == "managed:qwen3.5-4b" and dep_holder["dep"]["status"] == "succeeded" else None
            ),
        )
        monkeypatch.setattr(container.engine, "submit", fake_submit)
        monkeypatch.setattr(container.store, "get_deployment", fake_get_deployment)
        monkeypatch.setattr(ob, "_ensure_trial_ollama", lambda uid, managed: "http://127.0.0.1:11434")

        def fake_benchmark(model_id: str, runtime_model: str, **kwargs: Any) -> dict[str, Any]:
            cb = kwargs.get("progress_cb")
            if cb:
                cb({"stage": "load", "percent": 5})
                cb({"stage": "generate", "percent": 50, "generated_chars": 20, "first_token_s": 0.6})
                cb({"stage": "verify", "percent": 96})
            return {
                "model_id": model_id,
                "ollama_model": runtime_model,
                "tokens_per_sec": 33.3,
                "ttft_s": 0.5,
                "cold_start_s": 1.1,
                "total_s": 16.2,
                "output_tokens": 88,
                "prompt_tokens": 12,
                "sample": "本地部署更私密。",
            }

        monkeypatch.setattr(onboarding_mod.bench, "run_ollama_benchmark", fake_benchmark)
        monkeypatch.setattr(
            onboarding_mod.bench,
            "query_ollama_loaded_model",
            lambda base_url, model: {"loaded_total_gb": 7.6, "loaded_vram_gb": 5.5, "loaded_ram_gb": 2.1},
        )
        monkeypatch.setattr(onboarding_mod.bench, "load_benchmarks", lambda path: [])
        saved_records: list[dict[str, Any]] = []

        def fake_save(path: Path, records: list[dict[str, Any]]) -> None:
            saved_records.extend(records)

        monkeypatch.setattr(onboarding_mod.bench, "save_benchmarks", fake_save)

        state = ob.start_model_trials(["easy:qwen3.5-4b"])
        assert state["run"]["status"] == "running"
        deadline = time.time() + 6.0
        while time.time() < deadline:
            current = ob.trial_status()
            if current["run"]["status"] != "running":
                break
            time.sleep(0.05)
        final = ob.trial_status()
        assert final["run"]["status"] == "completed", final
        item = final["run"]["items"][0]
        assert item["status"] == "done"
        assert item["percent"] == 100
        assert item["result"]["tokens_per_sec"] == 33.3
        assert item["result"]["loaded_vram_gb"] == 5.5
        assert item["result"]["loaded_ram_gb"] == 2.1
        assert item["result"]["sample"] == "本地部署更私密。"
        assert item["fit"]["resource_label"]
        assert item["result"]["delta_percent"] != 0
        assert saved_records and saved_records[-1]["source"] == "onboarding_trial"

        captured: dict[str, Any] = {}

        def fake_upload(url: str, key: str, rows: list[dict[str, Any]], **kwargs: Any) -> tuple[bool, str]:
            captured["url"] = url
            captured["rows"] = rows
            return True, f"已匿名上传 {len(rows)} 条实测结果，感谢帮助其他用户优化模型选择"

        monkeypatch.setattr(ob, "_trial_upload_config", lambda: ("https://example.supabase.co", "anon-key"))
        monkeypatch.setattr(trials, "post_benchmark_upload", fake_upload)
        uploaded = ob.set_trial_upload_consent(True)
        assert uploaded["upload"]["status"] == "uploaded"
        assert uploaded["upload"]["rows"] == 1
        assert captured["rows"][0]["model_id"] == "qwen3.5-4b"
        assert set(captured["rows"][0]) == set(trials._ANON_ROW_ALLOWED)
    finally:
        container.close()


def test_onboarding_trials_validation_and_consent_decline(tmp_path: Path) -> None:
    paths = LifecyclePaths.resolve(data_dir=tmp_path / "data")
    paths.ensure_runtime_dirs()
    container = AppContainer(paths)
    try:
        ob = container.onboarding
        with pytest.raises(Exception, match="至少选择一个"):
            ob.start_model_trials([])
        with pytest.raises(Exception, match="不可测试"):
            ob.start_model_trials(["missing:model"])
        opts = ob.model_trial_options(include_community=False)
        assert opts["tiers"]
        assert "trial_state" in opts
        state = ob.set_trial_upload_consent(False)
        assert state["upload"]["consent"] is False
        assert state["upload"]["status"] == "declined"
        assert state["upload"]["message"]
    finally:
        container.close()
