"""v0.30.4: data-driven hardware matrix consistency across all recommendation entry points."""

from __future__ import annotations

import json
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
from local_ai_hub.personalized import build_personal_recommendation
from local_ai_hub.tiers import (
    build_tier_plan,
    display_name_for_model,
    load_tiers,
)

SDXL_NAME = "Stable Diffusion XL Base 1.0"
LTX_NAME = "LTX-Video 2B"
LEGACY_TIER = {
    "4gb": "easy",
    "6gb": "easy",
    "8gb": "balanced",
    "12gb": "balanced",
    "16gb": "hard",
    "24gb": "extreme",
    "32gb": "extreme",
    "48gb": "extreme",
    "96gb": "extreme",
}
NVIDIA_BY_VRAM = {
    4: "NVIDIA GeForce GTX 1650",
    6: "NVIDIA GeForce RTX 2060",
    8: "NVIDIA GeForce RTX 4060",
    12: "NVIDIA GeForce RTX 3060",
    16: "NVIDIA GeForce RTX 4080",
    24: "NVIDIA GeForce RTX 4090",
    32: "NVIDIA GeForce RTX 5090",
    48: "NVIDIA RTX 6000 Ada Generation",
}


def _gpu(
    name: str,
    vendor: str,
    vram: float | None,
    *,
    integrated: bool = False,
    unified: bool = False,
) -> dict[str, Any]:
    return {
        "name": name,
        "vendor": vendor,
        "vram_total_gb": vram,
        "vram_free_gb": vram * 0.9 if vram else None,
        "integrated": integrated,
        "unified_memory": unified,
    }


def _hw(
    gpus: list[dict[str, Any]] | None = None,
    *,
    ram: float = 32.0,
    disk: float = 300.0,
    os_name: str = "Windows",
) -> dict[str, Any]:
    gpus = list(gpus or [])
    primary = gpus[0] if gpus else None
    name = str(primary.get("name") or "") if primary else None
    vendor = str(primary.get("vendor") or "") if primary else None
    vram = primary.get("vram_total_gb") if primary else None
    vram_free = primary.get("vram_free_gb") if primary else None
    has_cuda = bool(
        primary and vendor == "nvidia" and not primary.get("integrated") and not primary.get("unified_memory")
    )
    return {
        "os": os_name,
        "cpu": {"name": "Matrix CPU", "physical_cores": 8, "logical_cores": 16},
        "memory": {"total_gb": ram, "available_gb": ram * 0.7},
        "accelerator": {
            "primary_gpu": name,
            "vendor": vendor,
            "backend": "cuda" if has_cuda else "cpu",
            "has_cuda": has_cuda,
            "vram_total_gb": vram,
            "vram_free_gb": vram_free,
        },
        "gpus": gpus,
        "data_disk": {"mount": "C:", "free_gb": disk, "total_gb": 1000.0, "is_nvme": True},
        "disks": [{"mount": "C:", "free_gb": disk, "total_gb": 1000.0, "is_nvme": True}],
    }


def _nvidia(vram: int, ram: float) -> dict[str, Any]:
    return _hw([_gpu(NVIDIA_BY_VRAM[vram], "nvidia", float(vram))], ram=ram)


def _catalogs() -> tuple[CoreCatalog, LifecycleCatalog, dict[str, Any]]:
    cp = core_get_paths()
    root = Path(__file__).resolve().parents[1]
    return (
        CoreCatalog(cp.catalog_file),
        LifecycleCatalog(root / "src" / "local_ai_hub" / "lifecycle" / "data" / "model_catalog.json"),
        load_tiers(cp.tiers_file),
    )


CUDA_MATRIX: list[tuple[int, float]] = [
    (4, 8),
    (4, 16),
    (4, 32),
    (6, 16),
    (6, 32),
    (8, 16),
    (8, 32),
    (8, 64),
    (12, 16),
    (12, 32),
    (16, 16),
    (16, 32),
    (24, 16),
    (24, 32),
    (32, 32),
    (32, 64),
    (48, 64),
]


def _normalize_trial_options(opts: dict[str, Any]) -> dict[str, Any]:
    return {
        str(tier["id"]): {
            "configs": [str(c["model_id"]) for c in tier["configs"]],
            "bundles": [
                (str(b["category"]), str(b["name"]), bool(b["ssd_stream"]), str(b["resource_label"]))
                for b in tier.get("bundles") or []
            ],
            "resource_label": str(tier.get("resource_label") or ""),
        }
        for tier in opts["tiers"]
    }


def _assert_cuda_combo(
    core: CoreCatalog,
    life: LifecycleCatalog,
    tiers: dict[str, Any],
    vram: int,
    ram: float,
) -> None:
    hw = _nvidia(vram, ram)
    advice = build_personal_recommendation(hw)
    scenarios = {s["id"]: s for s in advice["scenarios"]}
    # 媒体场景统一取 extreme 档的去重计划；文本取用户所在 legacy 档。
    extreme_obj = next(t for t in tiers["tiers"] if t["id"] == "extreme")
    extreme_plan = build_tier_plan(extreme_obj, hw, core, installed={})
    by_cat = {c["category"]: c["primary"] for c in extreme_plan["categories"]}

    # 1) build_tier_plan(extreme) <-> personalized: same image/video model + disk hint.
    for cat in ("image", "video"):
        primary = by_cat.get(cat)
        assert primary is not None, (vram, ram, cat)
        plan_name = display_name_for_model(primary["model"], installed=False)
        assert plan_name == scenarios[cat]["model"], (vram, ram, cat, plan_name, scenarios[cat]["model"])
        plan_ssd = bool(primary["fit"].get("uses_disk_streaming")) or bool(primary.get("write_warning"))
        assert plan_ssd is bool(scenarios[cat]["ssd_stream"]), (vram, ram, cat)
        assert "（本机）" not in plan_name

    # 2) build_trial_options <-> above: bundles cross-tier unique, extreme
    #    scenario models appear once and resource hints agree.
    opts = trials.build_trial_options(
        core_catalog=core,
        lifecycle_catalog=life,
        hardware=hw,
        installed_map={},
        tiers_data=tiers,
        benchmark_records=[],
    )
    all_config_ids = [c["model_id"] for t in opts["tiers"] for c in t["configs"]]
    assert len(all_config_ids) == len(set(all_config_ids)), (vram, ram, all_config_ids)
    if len(opts["tiers"]) < 4:
        shortage = opts.get("tier_shortage") or {}
        assert shortage.get("reason"), (vram, ram, opts["tiers"])
        assert "不硬凑" in str(shortage["reason"]), (vram, ram)
    bundle_keys: list[tuple[str, str]] = []
    bundle_by_cat: dict[str, list[dict[str, Any]]] = {}
    for tier in opts["tiers"]:
        for bundle in tier.get("bundles") or []:
            if not bundle.get("name") or not bundle.get("model_id"):
                continue
            key = (str(bundle["category"]), str(bundle["name"]))
            bundle_keys.append(key)
            bundle_by_cat.setdefault(str(bundle["category"]), []).append(bundle)
    assert len(bundle_keys) == len(set(bundle_keys)), (vram, ram, bundle_keys)
    for cat in ("image", "video"):
        scenario_name = scenarios[cat]["model"]
        names = [b["name"] for b in bundle_by_cat.get(cat, [])]
        assert names.count(scenario_name) == 1, (vram, ram, cat, scenario_name, names)
    for bundle in bundle_by_cat.get("video", []):
        if "H3" not in bundle["name"]:
            continue
        if ram < 30.0:
            assert bundle["ssd_stream"] is True, (vram, ram)
            assert "每镜约 6GB 写盘" in bundle["note"], (vram, ram)
            assert "6GB" in bundle["resource_label"], (vram, ram)
        else:
            assert bundle["ssd_stream"] is False, (vram, ram)
            assert "零写盘" in bundle["note"], (vram, ram)
            assert "6GB" not in bundle["resource_label"], (vram, ram)

    # 3) Explicit acceptance rules for key low/mid/high combos.
    video = scenarios["video"]
    image = scenarios["image"]
    if vram in (4, 6):
        assert "27B" not in image["model"] and "35B" not in image["model"]
        assert "H3" not in video["model"]
        assert image["model"] == SDXL_NAME
        assert video["model"] == LTX_NAME
        assert all("qwen3.8-27b" not in t["configs"] for t in opts["tiers"])
        assert all("qwen4-35b-a3b" not in [c["model_id"] for c in t["configs"]] for t in opts["tiers"])
        assert all("qwen3.6-35b-a3b" not in [c["model_id"] for c in t["configs"]] for t in opts["tiers"])
    elif vram == 8 and ram < 12.0:
        # 8GB+8GB 低于 H3 最低内存 16GB：任何入口都不能推荐 H3。
        assert "H3" not in video["model"]
        assert all("minimax-h3" not in b.get("model_id", "") for b in bundle_by_cat.get("video", []))
    else:
        assert video["model"] == H3_NVFP4_DISPLAY_NAME, (vram, ram)
        if ram < 30.0:
            # 16GB 内存（含 24GB+16GB）仍主推 H3，但必须显式提示 6GB/镜写盘，不套零写盘模板。
            assert video["ssd_stream"] is True, (vram, ram)
            assert "每镜约 6GB 写盘" in video["note"], (vram, ram)
            assert "32GB 内存实测零写盘" not in video["note"], (vram, ram)
            assert "LTX-Video 2B（草稿备选）" in video["alternative"]
        else:
            assert video["ssd_stream"] is False, (vram, ram)
            assert "零写盘" in video["note"], (vram, ram)
        if vram >= 16 or ram >= 30.0:
            assert image["model"] == QWEN_IMAGE_DISPLAY_NAME, (vram, ram, image)
        else:
            assert image["model"] == SDXL_NAME, (vram, ram, image)
        if vram == 24 and 15.0 <= ram < 30.0:
            assert "16GB 内存实测每镜约 6GB 写盘" in video["note"]
            assert any("6GB 写盘" in line and "不套用 32GB" in line for line in advice["limits"]), advice["limits"]


def test_cuda_hardware_matrix_recommendations_are_consistent() -> None:
    core, life, tiers = _catalogs()
    for vram, ram in CUDA_MATRIX:
        _assert_cuda_combo(core, life, tiers, vram, ram)


def test_non_cuda_matrix_stays_conservative_without_cuda_only_models() -> None:
    core, life, tiers = _catalogs()
    cases = [
        ("amd-win-8", _hw([_gpu("AMD Radeon RX 7600", "amd", 8.0)], ram=32.0, os_name="Windows")),
        ("amd-linux-16", _hw([_gpu("AMD Radeon RX 7900 XTX", "amd", 16.0)], ram=64.0, os_name="Linux")),
        ("intel-16", _hw([_gpu("Intel(R) Arc(TM) A770 Graphics", "intel", 16.0)], ram=32.0)),
        ("apple-32", _hw([_gpu("Apple M3 Max", "apple", None, unified=True)], ram=32.0, os_name="macOS")),
        ("cpu-16", _hw([], ram=16.0)),
    ]
    for label, hw in cases:
        advice = build_personal_recommendation(hw)
        scenarios = {s["id"]: s for s in advice["scenarios"]}
        assert "H3" not in scenarios["video"]["model"], label
        assert "Qwen-Image" not in scenarios["image"]["model"], label
        assert "TRELLIS" not in scenarios["3d"]["model"], label
        assert "SeedVR2" not in scenarios["upscale"]["model"], label
        assert scenarios["video"]["model"] == "暂无已适配的一键方案", label
        assert scenarios["image"]["model"] == SDXL_NAME, label
        if label == "cpu-16":
            assert scenarios["video"]["status"] == "avoid"
            assert scenarios["image"]["status"] == "avoid"
        else:
            assert scenarios["video"]["status"] in {"degrade", "run"}
            assert scenarios["image"]["status"] in {"degrade", "run"}
        for tid in ("easy", "balanced", "hard", "extreme"):
            plan = build_tier_plan(next(t for t in tiers["tiers"] if t["id"] == tid), hw, core, installed={})
            by_cat = {c["category"]: c["primary"] for c in plan["categories"]}
            for cat in ("image", "video", "3d", "upscale"):
                primary = by_cat.get(cat)
                if primary is not None:
                    name = display_name_for_model(primary["model"], installed=False)
                    assert "H3" not in name and "Qwen-Image" not in name, (label, tid, cat, name)
        opts = trials.build_trial_options(
            core_catalog=core,
            lifecycle_catalog=life,
            hardware=hw,
            installed_map={},
            tiers_data=tiers,
            benchmark_records=[],
        )
        serialized = json.dumps([advice, opts], ensure_ascii=False)
        for forbidden in ("MiniMax", "H3", "Qwen-Image", "TRELLIS", "SeedVR2"):
            assert forbidden not in serialized, (label, forbidden)
        for tier in opts["tiers"]:
            for bundle in tier.get("bundles") or []:
                assert "H3" not in bundle["name"], (label, bundle)
                assert "Qwen-Image" not in bundle["name"], (label, bundle)
                assert "TRELLIS" not in bundle["name"], (label, bundle)
                assert "SeedVR2" not in bundle["name"], (label, bundle)
            if not (tier.get("bundles") or []):
                assert tier.get("bundle_gaps") or tier.get("bundle_note") or tier.get("configs"), label
        video_bundles = [
            b
            for t in opts["tiers"]
            for b in (t.get("bundles") or [])
            if b.get("category") == "video" and b.get("model_id")
        ]
        assert video_bundles == [], label
        # 每个档位都要有明确的视频缺口说明，不能空白且无解释。
        assert all(
            any(g.get("category") == "video" and g.get("reason") for g in (t.get("bundle_gaps") or []))
            or any(
                b.get("category") == "video" and not b.get("model_id") and b.get("note")
                for b in (t.get("bundles") or [])
            )
            for t in opts["tiers"]
        ), label


def test_tier_shortage_is_explained_instead_of_hard_padding() -> None:
    """自然选优：候选不足或最优冲突时减少档位，不用次优/未适配模型硬凑四档。"""

    core, life, tiers = _catalogs()
    cases = {(4, 8): 1, (6, 16): 2, (8, 8): 2}
    for (vram, ram), expected_count in cases.items():
        hw = _nvidia(vram, float(ram))
        opts = trials.build_trial_options(
            core_catalog=core,
            lifecycle_catalog=life,
            hardware=hw,
            installed_map={},
            tiers_data=tiers,
            benchmark_records=[],
        )
        tiers_out = opts["tiers"]
        ids = [c["model_id"] for t in tiers_out for c in t["configs"]]
        assert len(ids) == len(set(ids))
        assert len(tiers_out) <= expected_count
        shortage = opts.get("tier_shortage")
        assert shortage is not None, (vram, ram)
        assert shortage["available_tiers"] == len(tiers_out)
        assert shortage["requested_tiers"] == 4
        assert "自然选出" in shortage["reason"] and "不硬凑" in shortage["reason"], shortage["reason"]
        # 4/6GB 不能为凑档位放进 27B/35B/H3/Qwen-Image 2.1。
        if vram in (4, 6):
            for tier in tiers_out:
                for cfg in tier["configs"]:
                    assert "qwen3.8-27b" not in cfg["model_id"]
                    assert "35b" not in cfg["model_id"].lower()
                for bundle in tier.get("bundles") or []:
                    assert "H3" not in bundle.get("name", "")
                    assert "Qwen-Image" not in bundle.get("name", "")


def test_model_profile_database_covers_catalogs_and_passes_schema() -> None:
    from local_ai_hub.model_knowledge import load_profile_store, validate_profile_document

    core, life, _tiers = _catalogs()
    models = [*core.models(), *life.models()]
    dedup: dict[str, dict[str, Any]] = {}
    for model in models:
        mid = str(model.get("id") or "")
        if mid:
            dedup.setdefault(mid, model)
    store = load_profile_store(refresh=True)
    report = validate_profile_document(store.document, list(dedup.values()))
    assert report["ok"], report["issues"]
    assert report["missing_catalog_profiles"] == []
    assert report["empty_fields"] == []
    assert store.schema_version == 1
    assert store.version >= 2
    assert report["profile_count"] == len(store.profiles) >= len(dedup)
    assert len(store.content_sha256) == 64
    # 运行时只会把 supported 的档案放进可部署/可测试池。
    supported = [p for p in store.profiles.values() if p.get("runtime_status") == "supported"]
    assert supported and all(p.get("runtime_status") == "supported" for p in supported)
    assert all(p.get("runtime_ready") is True for p in supported)
    assert all(p.get("lifecycle_status") == "active" for p in supported)


def test_model_profile_overlay_and_evidence_sources(tmp_path: Path) -> None:
    from local_ai_hub.model_knowledge import (
        ProfileValidationError,
        evidence_overlay_for,
        import_hardware_profile,
        import_model_profile_update,
        import_user_measurement,
        load_local_overlay,
        load_profile_store,
    )

    hardware = _nvidia(8, 32.0)
    store = load_profile_store(refresh=True)
    research_id = next(pid for pid, p in store.profiles.items() if p.get("runtime_status") == "research")

    # 未知模型和缺字段的用户实测必须被拒绝。
    with pytest.raises(ProfileValidationError):
        import_user_measurement(
            tmp_path, {"model_id": "not-a-model", "hardware": {"gpu": "x"}, "metrics": {"tokens_per_sec": 1.0}}
        )
    with pytest.raises(ProfileValidationError):
        import_user_measurement(tmp_path, {"model_id": "qwen3.5-4b", "hardware": {"gpu": "x"}})
    with pytest.raises(ProfileValidationError):
        import_model_profile_update(tmp_path, "not-a-model", evidence=[])

    # 用户实测写入本地 overlay，并在档案证据里可追溯，但不能把 research 提升为 supported。
    import_user_measurement(
        tmp_path,
        {
            "model_id": "qwen3.5-4b",
            "hardware": {"gpu": "RTX 4060", "vram_gb": 8, "ram_gb": 32, "backend": "cuda", "os": "Windows"},
            "metrics": {"tokens_per_sec": 31.5, "ttft_s": 0.8, "passed": True},
            "confidence": "medium",
            "source": "local_import",
            "note": "本地导入测试样本",
        },
    )
    import_model_profile_update(
        tmp_path,
        research_id,
        evidence=[{"source_type": "official", "source": "https://example.invalid/model", "confidence": "medium"}],
    )
    import_hardware_profile(
        tmp_path,
        {
            "id": "new-rtx-test",
            "vendor": "nvidia",
            "name": "RTX Test",
            "min_vram_gb": 8,
            "max_vram_gb": 12,
            "backends": ["cuda"],
            "capability_class": "mid",
            "notes": "本地硬件画像导入测试",
        },
    )
    overlay = load_local_overlay(tmp_path)
    assert overlay["user_measurements"][0]["model_id"] == "qwen3.5-4b"
    assert overlay["hardware_profiles"][0]["id"] == "new-rtx-test"
    merged = load_profile_store(data_dir=tmp_path, refresh=True)
    assert any(
        e.get("source_type") == "user_upload" for e in (merged.profile_for("qwen3.5-4b") or {}).get("evidence", [])
    )
    assert (merged.profile_for(research_id) or {}).get("runtime_status") == "research"

    # 本地 benchmark / 社区样本会成为可追溯的排序加权依据。
    bench = [{"model_id": "qwen3.5-4b", "tokens_per_sec": 30.2, "hardware_fingerprint": ""}]
    community = {"qwen3.5-4b": {"samples": 5, "avg_tokens_per_sec": 29.0}}
    ev = evidence_overlay_for(
        "qwen3.5-4b", hardware, benchmark_records=bench, community_stats=community, data_dir=tmp_path
    )
    assert ev["local_verified"] is True
    assert ev["bonus"] > 0.30
    source_types = {s["source_type"] for s in ev["sources"]}
    assert {"local_benchmark", "community_stats", "user_upload"} <= source_types
    assert ev["confidence"] == "local_verified"


def test_onboarding_service_options_match_direct_trial_builder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from local_ai_hub.lifecycle.services.onboarding import OnboardingService

    monkeypatch.setattr(OnboardingService, "_detect_extra_tools", lambda self, toolchain: [])
    core, life, tiers = _catalogs()
    paths = LifecyclePaths.resolve(data_dir=tmp_path / "data")
    paths.ensure_runtime_dirs()
    container = AppContainer(paths)
    try:
        ob = container.onboarding
        monkeypatch.setattr(ob, "_trial_installed_map", lambda: {})
        matrix: list[tuple[str, dict[str, Any]]] = [
            (f"cuda-{vram}-{ram}", _nvidia(vram, ram)) for vram, ram in CUDA_MATRIX
        ]
        matrix.extend(
            [
                ("amd-8", _hw([_gpu("AMD Radeon RX 7600", "amd", 8.0)], ram=32.0)),
                ("cpu-16", _hw([], ram=16.0)),
            ]
        )
        for label, hw in matrix:
            monkeypatch.setattr(ob, "_full_hw_dict", lambda hw=hw: hw)
            direct = trials.build_trial_options(
                core_catalog=core,
                lifecycle_catalog=life,
                hardware=hw,
                installed_map={},
                tiers_data=tiers,
                benchmark_records=[],
            )
            service_opts = ob.model_trial_options(include_community=False)
            assert _normalize_trial_options(service_opts) == _normalize_trial_options(direct), label
    finally:
        container.close()
