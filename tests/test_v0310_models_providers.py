"""v0.31.0 coverage: personalized recommendations, model knowledge, trial options,
and the drama provider registry.

Every test runs fully offline: synthetic hardware dicts, temporary data
directories, monkeypatched HTTP seams and fake catalogs. No network call, no
real process start, no real user directory, no secret lookup.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_hub import model_knowledge as MK
from local_ai_hub import model_trials as trials
from local_ai_hub import personalized as P
from local_ai_hub.catalog import ModelCatalog as CoreCatalog
from local_ai_hub.config import get_paths as core_get_paths
from local_ai_hub.drama import adapters
from local_ai_hub.drama.models import DramaValidationError
from local_ai_hub.drama.providers import (
    ProviderRegistry,
    _adapter_host_is_local,
    _validate_adapter_url,
)
from local_ai_hub.drama.service import DramaService
from local_ai_hub.lifecycle.core.catalog import ModelCatalog as LifecycleCatalog
from local_ai_hub.tiers import load_tiers


# --------------------------------------------------------------------- helpers
def cuda_hw(
    vram: float = 8.0,
    ram: float = 15.72,
    *,
    free_vram: float | None = 6.5,
    free_disk: float = 83.0,
) -> dict[str, Any]:
    return {
        "captured_at": "2026-12-31T00:00:00+00:00",
        "hostname": "offline-test",
        "os": "Windows",
        "os_version": "11",
        "cpu": {"model": "Intel i7-13700HX", "physical_cores": 16, "logical_cores": 24},
        "memory": {"total_gb": ram, "available_gb": ram * 0.6, "used_percent": 40.0},
        "gpus": [
            {
                "index": 0,
                "name": "NVIDIA GeForce RTX 5060 Laptop GPU",
                "vendor": "nvidia",
                "vram_total_gb": vram,
                "vram_free_gb": free_vram,
            }
        ],
        "disks": [{"mount": "E:\\", "total_gb": 500.0, "free_gb": free_disk, "used_percent": 83.0}],
        "data_disk": {"mount": "E:\\", "total_gb": 500.0, "free_gb": free_disk, "used_percent": 83.0},
        "accelerator": {
            "has_cuda": True,
            "backend": "cuda",
            "vendor": "nvidia",
            "vram_total_gb": vram,
            "vram_free_gb": free_vram,
            "primary_gpu": "NVIDIA GeForce RTX 5060 Laptop GPU",
        },
        "profile": {"vram_gb": vram, "ram_gb": ram, "label": "8GB 主流级", "summary": "离线测试机"},
    }


def cpu_hw(ram: float = 16.0) -> dict[str, Any]:
    return {
        "captured_at": "2026-12-31T00:00:00+00:00",
        "hostname": "offline-cpu",
        "os": "Windows",
        "os_version": "11",
        "cpu": {"model": "i5-12400", "physical_cores": 6, "logical_cores": 12},
        "memory": {"total_gb": ram, "available_gb": ram * 0.55, "used_percent": 40.0},
        "gpus": [],
        "disks": [{"mount": "C:\\", "total_gb": 500.0, "free_gb": 120.0, "used_percent": 76.0}],
        "data_disk": {"mount": "C:\\", "total_gb": 500.0, "free_gb": 120.0, "used_percent": 76.0},
        "accelerator": {"has_cuda": False, "backend": "cpu"},
        "profile": {"vram_gb": 0.0, "ram_gb": ram, "label": "cpu"},
    }


def _catalogs() -> tuple[CoreCatalog, LifecycleCatalog, dict[str, Any]]:
    cp = core_get_paths()
    root = Path(__file__).resolve().parents[1]
    return (
        CoreCatalog(cp.catalog_file),
        LifecycleCatalog(root / "src" / "local_ai_hub" / "lifecycle" / "data" / "model_catalog.json"),
        load_tiers(cp.tiers_file),
    )


def _bare_registry() -> ProviderRegistry:
    service = SimpleNamespace(container=None, paths=None, templates=None, data_dir=None, store=None)
    return ProviderRegistry(service)


def _mark_online(svc: Any, endpoint_id: str) -> None:
    for record in svc._ensure()["endpoints"]:
        if record["id"] == endpoint_id:
            record["last_probe"] = {"ok": True}
    svc._save()


# ============================================================== personalized
class TestPersonalizedHelpers:
    def test_band_profiles_expose_every_scenario(self) -> None:
        bands = P._band_profiles()
        assert set(bands) >= {"4gb", "6gb", "8gb", "12gb", "16gb", "24gb", "32gb", "48gb", "96gb"}
        for band in ("8gb", "16gb", "24gb"):
            assert set(bands[band]) == {"text", "image", "video", "audio", "upscale", "3d"}
            assert bands[band]["text"]["model"]

    @pytest.mark.parametrize(
        ("ram", "expected_model"),
        [(48.0, "Qwen3.6 35B-A3B"), (24.0, "Qwen3.5 9B"), (10.0, "Qwen3.5 4B"), (3.0, "Gemma 4 E2B")],
    )
    def test_cpu_text_picks_memory_bucket(self, ram: float, expected_model: str) -> None:
        row = P._cpu_text(ram)
        assert row["model"] == expected_model
        assert row["status"] == "cpu_fallback"

    def test_fallback_profile_integrated_flag_changes_note(self) -> None:
        plain = P._fallback_profile(integrated=False, ram_total=16.0)
        integrated = P._fallback_profile(integrated=True, ram_total=16.0)
        assert plain["text"]["status"] == "cpu_fallback"
        assert "核显共享" in integrated["text"]["note"]
        assert plain["image"]["status"] == "avoid"
        assert plain["audio"]["status"] == "cpu_fallback"

    @pytest.mark.parametrize(
        ("vram", "ram", "integrated", "unified", "cpu_only", "expected_band"),
        [
            (0.0, 16.0, False, False, True, "cpu"),
            (6.0, 16.0, False, False, False, "6gb"),
            (8.0, 16.0, False, False, False, "8gb"),
            (16.0, 32.0, False, False, False, "16gb"),
            (32.0, 64.0, False, False, False, "32gb"),
            (96.0, 256.0, False, False, False, "96gb"),
            (0.0, 32.0, True, False, False, "igpu"),
        ],
    )
    def test_capacity_band_thresholds(
        self,
        vram: float,
        ram: float,
        integrated: bool,
        unified: bool,
        cpu_only: bool,
        expected_band: str,
    ) -> None:
        band, pool = P._capacity_band(vram, ram, integrated=integrated, unified=unified, cpu_only=cpu_only)
        assert band == expected_band
        assert pool >= 0.0

    def test_normalize_hardware_minimal_and_shaped(self) -> None:
        empty = P._normalize_hardware({})
        assert empty["cpu_only"] is True
        assert empty["gpus"] == []

        shaped = P._normalize_hardware(cuda_hw())
        assert shaped["cpu_only"] is False
        assert shaped["has_cuda"] is True
        assert shaped["vram_total"] == 8.0
        assert shaped["ram_total"] == 15.72
        assert shaped["primary"]["vendor"] == "nvidia"

    @pytest.mark.parametrize(
        ("fit", "expected"),
        [
            ({"fit": "unavailable"}, "avoid"),
            ({"below_min_requirements": True}, "degrade"),
            ({"uses_disk_streaming": True}, "degrade"),
            ({"fit": "ideal"}, "run"),
            ({"fit": "good", "needs_offload": False}, "run"),
            ({"fit": "good", "needs_offload": True}, "degrade"),
            ({"fit": "tight"}, "degrade"),
        ],
    )
    def test_derived_status(self, fit: dict[str, Any], expected: str) -> None:
        assert P._derived_status(fit) == expected

    def test_derived_offload_non_video(self) -> None:
        model = {"id": "qwen3.5-4b"}
        assert P._derived_offload("text", model, {"uses_disk_streaming": True}, 16.0).startswith("SSD")
        assert P._derived_offload("text", model, {"needs_offload": True}, 16.0) == "CPU 内存卸载（不写盘）"
        assert P._derived_offload("text", model, {"fit": "ideal"}, 16.0) == P.NO_OFFLOAD
        assert P._derived_offload("text", model, {"fit": "good"}, 16.0).startswith("无需")

    def test_derived_offload_h3_nvfp4(self) -> None:
        model = {"id": "minimax-h3-ref2va-local", "name": "MiniMax H3 Ref2VA NVFP4", "quant": "nvfp4"}
        spill = P._derived_offload("video", model, {"uses_disk_streaming": False}, 16.0)
        assert "写盘" in spill
        streaming = P._derived_offload("video", model, {"uses_disk_streaming": True}, 32.0)
        assert "SSD 流式" in streaming
        offload = P._derived_offload("video", model, {"needs_offload": True}, 32.0)
        assert "系统内存流式" in offload
        resident = P._derived_offload("video", model, {}, 32.0)
        assert resident == P.NO_OFFLOAD

    @pytest.mark.parametrize(
        ("ram", "expected"),
        [(32.0, "32GB"), (16.0, "16GB"), (10.0, "8GB"), (4.4, "4.4GB"), (0.0, "内存未知")],
    )
    def test_ram_bucket_label(self, ram: float, expected: str) -> None:
        assert P._ram_bucket_label(ram) == expected

    def test_derived_note_non_video(self) -> None:
        model = {"id": "qwen3.5-4b"}
        note = P._derived_note("text", model, {"reasons": ["显存充足"], "fit": "good"}, 16.0)
        assert "显存充足" in note
        plain = P._derived_note("text", model, {}, 16.0)
        assert plain == "可运行"
        labeled = P._derived_note("text", model, {"fit_label": "可运行"}, 16.0)
        assert labeled == "可运行：可运行"

    def test_derived_note_h3_branches(self) -> None:
        model = {"id": "minimax-h3-ref2va-local", "name": "MiniMax H3 Ref2VA NVFP4", "quant": "nvfp4"}
        assert "16GB" in P._derived_note("video", model, {}, 16.0)
        assert "零写盘" in P._derived_note("video", model, {"uses_disk_streaming": True}, 32.0)
        ideal = P._derived_note("video", model, {"fit": "ideal", "needs_offload": False}, 32.0)
        assert "全显存驻留" in ideal
        fallback = P._derived_note("video", model, {"fit": "good"}, 32.0)
        assert "系统内存流式" in fallback

    def test_downgrade_non_cuda_template_replaces_cuda_names(self) -> None:
        template: dict[str, dict[str, Any]] = {
            "image": P._r("run", "Qwen-Image 2.1 INT8", "INT8", None, "—", False, "—", "图像"),
            "video": P._r("run", "MiniMax H3 Ref2VA 33B", "NVFP4", None, "—", False, "—", "视频"),
            "upscale": P._r("run", "SeedVR2 7B", "INT8", None, "—", False, "—", "超分"),
            "3d": P._r("run", "TRELLIS 2 INT8", "INT8", None, "—", False, "—", "3D"),
        }
        P._downgrade_non_cuda_template(template)
        assert template["image"]["model"].startswith("Stable Diffusion")
        assert template["video"]["model"] == "暂无已适配的一键方案"
        assert "RealESRGAN" in template["upscale"]["model"]
        assert "TripoSR" in template["3d"]["model"]
        assert all(row["status"] == "degrade" for row in template.values())

    def test_downgrade_template_preserves_status(self) -> None:
        template = {"image": P._r("run", "Qwen-Image 2.1 INT8", "INT8", None, "—", False, "—", "x")}
        P._downgrade_non_cuda_template(template, preserve_status=True)
        assert template["image"]["status"] == "run"
        assert template["image"]["ssd_stream"] is False


class TestPersonalizedRecommendation:
    def test_cuda_reference_build_has_all_scenarios(self) -> None:
        rec = P.build_personal_recommendation(cuda_hw())
        assert rec["tier"]["band"] == "8gb"
        assert rec["detected"]["backend"] == "cuda"
        assert rec["primary"]["model"]
        by_id = {s["id"]: s for s in rec["scenarios"]}
        assert set(by_id) == {"text", "image", "video", "audio", "upscale", "3d"}
        assert rec["alternatives"]
        assert rec["legacy_tier"] == "balanced"

    def test_cpu_only_build_is_conservative(self) -> None:
        rec = P.build_personal_recommendation(cpu_hw())
        assert rec["tier"]["id"] == "cpu-only"
        assert rec["detected"]["backend"] == "cpu"
        by_id = {s["id"]: s for s in rec["scenarios"]}
        assert by_id["image"]["status"] == "avoid"
        assert by_id["video"]["status"] == "avoid"
        assert by_id["audio"]["status"] == "cpu_fallback"
        assert any("纯 CPU" in limit for limit in rec["limits"])

    def test_amd_windows_build_degrades(self) -> None:
        hw = cpu_hw()
        hw["os"] = "Windows"
        hw["gpus"] = [
            {"index": 0, "name": "AMD Radeon RX 7600", "vendor": "amd", "vram_total_gb": 8.0, "vram_free_gb": 6.0}
        ]
        hw["accelerator"] = {"has_cuda": False, "backend": "rocm", "vendor": "amd", "vram_total_gb": 8.0}
        rec = P.build_personal_recommendation(hw)
        assert rec["tier"]["id"] == "amd-rocm"
        assert rec["detected"]["active_backend"] == "cpu"

    def test_apple_unified_memory_build(self) -> None:
        hw = cpu_hw(32.0)
        hw["os"] = "macOS"
        hw["gpus"] = [{"index": 0, "name": "Apple M2 Pro", "vendor": "apple", "unified_memory": True}]
        hw["accelerator"] = {"has_cuda": False, "backend": "mps", "vendor": "apple"}
        rec = P.build_personal_recommendation(hw)
        assert rec["tier"]["id"] == "apple-unified"
        assert rec["detected"]["unified_memory"] is True
        assert "统一内存" in rec["simple_summary"]

    def test_intel_arc_build(self) -> None:
        hw = cpu_hw()
        hw["gpus"] = [{"index": 0, "name": "Intel Arc A770", "vendor": "intel", "vram_total_gb": 16.0}]
        hw["accelerator"] = {"has_cuda": False, "backend": "vulkan", "vendor": "intel", "vram_total_gb": 16.0}
        rec = P.build_personal_recommendation(hw)
        assert rec["tier"]["id"] == "intel-arc"

    def test_integrated_gpu_build(self) -> None:
        hw = cpu_hw()
        hw["gpus"] = [{"index": 0, "name": "Intel(R) Iris(R) Xe", "vendor": "intel", "integrated": True}]
        hw["accelerator"] = {"has_cuda": False, "backend": "cpu", "vendor": "intel"}
        rec = P.build_personal_recommendation(hw)
        assert rec["detected"]["integrated"] is True
        assert rec["tier"]["band"] == "igpu"

    def test_broken_nvidia_driver_falls_back(self) -> None:
        hw = cuda_hw()
        hw["accelerator"]["nvidia_driver_broken"] = True
        rec = P.build_personal_recommendation(hw)
        assert rec["detected"]["active_backend"] == "cpu"
        assert any("驱动" in limit for limit in rec["limits"])

    def test_low_ram_and_disk_limits(self) -> None:
        hw = cuda_hw(8.0, 6.0, free_disk=20.0)
        hw["memory"] = {"total_gb": 6.0, "available_gb": 3.0, "used_percent": 50.0}
        rec = P.build_personal_recommendation(hw)
        assert any("内存" in limit for limit in rec["limits"])
        assert any("磁盘" in limit for limit in rec["limits"])

    def test_missing_memory_and_disk_does_not_crash(self) -> None:
        hw: dict[str, Any] = {"os": "Windows", "gpus": [], "accelerator": {}}
        rec = P.build_personal_recommendation(hw)
        assert rec["detected"]["ram_total_gb"] == 0.0
        assert rec["scenarios"]

    def test_attach_personalized_copies_hardware(self) -> None:
        source = cpu_hw()
        attached = P.attach_personalized(source)
        assert attached["personalized"]["tier"]["id"] == "cpu-only"
        assert "personalized" not in source

    @pytest.mark.parametrize(
        ("advice", "expected_tier"),
        [
            ({"tier": {"band": "igpu"}, "legacy_tier": "easy"}, "light"),
            ({"tier": {"band": "24gb"}, "legacy_tier": "extreme"}, "max"),
            ({"tier": {"band": "16gb"}, "legacy_tier": "balanced"}, "high"),
            ({"tier": {"band": "8gb"}, "legacy_tier": "balanced"}, "balanced"),
            ({"tier": {"band": "unknown"}, "legacy_tier": "balanced"}, "balanced"),
            ({}, "balanced"),
        ],
    )
    def test_onboarding_tier_from_advice(self, advice: dict[str, Any], expected_tier: str) -> None:
        advice.setdefault("detected_line", "检测到：测试机")
        advice.setdefault("primary", {"title": "首选模型"})
        result = P.onboarding_tier_from_advice(advice)
        assert result["id"] == expected_tier
        assert result["name"]
        assert "检测到" in result["reason"]


# ============================================================== model knowledge
class TestModelKnowledgeValidation:
    def test_validate_profile_rejects_bad_profile(self) -> None:
        issues = MK.validate_profile("not-a-dict")
        assert issues == ["profile must be an object"]

        issues = MK.validate_profile(
            {
                "id": "broken",
                "name": "Broken",
                "category": "rocket",
                "runtime_status": "experimental",
                "generation_characteristics": "no",
                "resources": "no",
                "recipes": "no",
                "evidence": "no",
                "alternatives": "no",
                "not_recommended_when": "no",
            }
        )
        joined = " ".join(issues)
        assert "category" in joined
        assert "runtime_status" in joined
        assert "generation_characteristics" in joined

    def test_validate_profile_document_non_object(self) -> None:
        result = MK.validate_profile_document("nope")
        assert result["ok"] is False
        assert result["issues"]

    def test_validate_profile_document_empty_profiles(self) -> None:
        result = MK.validate_profile_document({"schema_version": 1, "version": 1, "profiles": []})
        assert result["ok"] is False
        assert any("profiles" in issue for issue in result["issues"])

    @pytest.mark.parametrize(
        ("payload", "fragment"),
        [
            ("not-a-dict", "object"),
            ({"model_id": "", "hardware": {}, "metrics": {"tokens_per_sec": 1.0}}, "model_id"),
            ({"model_id": "qwen3.5-4b", "metrics": {"tokens_per_sec": 1.0}}, "hardware"),
            (
                {"model_id": "qwen3.5-4b", "hardware": {"gpu": "x", "secret": 1}, "metrics": {"tokens_per_sec": 1.0}},
                "disallowed",
            ),
            ({"model_id": "qwen3.5-4b", "hardware": {"gpu": "x"}, "metrics": {}}, "metrics"),
            (
                {"model_id": "qwen3.5-4b", "hardware": {"gpu": "x"}, "metrics": {"tokens_per_sec": -1.0}},
                "non-negative",
            ),
            (
                {"model_id": "qwen3.5-4b", "hardware": {"gpu": "x"}, "metrics": {"passed": "yes"}},
                "boolean",
            ),
            (
                {
                    "model_id": "qwen3.5-4b",
                    "hardware": {"gpu": "x"},
                    "metrics": {"tokens_per_sec": 1.0},
                    "confidence": "high",
                },
                "confidence",
            ),
        ],
    )
    def test_validate_user_measurement_rejects_bad(self, payload: Any, fragment: str) -> None:
        with pytest.raises(MK.ProfileValidationError, match=fragment):
            MK.validate_user_measurement(payload)

    def test_validate_user_measurement_cleans_valid(self) -> None:
        row = MK.validate_user_measurement(
            {
                "model_id": " qwen3.5-4b ",
                "hardware": {"gpu": "RTX 4060", "vram_gb": 8, "ram_gb": 32, "backend": "cuda", "os": "Windows"},
                "metrics": {"tokens_per_sec": 31.5, "ttft_s": 0.8, "passed": True},
                "confidence": "medium",
                "source": "local_import",
                "note": "实测样本",
            }
        )
        assert row["model_id"] == "qwen3.5-4b"
        assert row["hardware"]["gpu"] == "RTX 4060"
        assert row["metrics"]["passed"] is True
        assert row["confidence"] == "medium"

    @pytest.mark.parametrize(
        ("payload", "fragment"),
        [
            ("not-a-dict", "object"),
            ({"id": "", "vendor": "nvidia", "name": "X", "capability_class": "mid", "backends": ["cuda"]}, "id"),
            (
                {
                    "id": "x",
                    "vendor": "nvidia",
                    "name": "X",
                    "capability_class": "mid",
                    "backends": ["cuda"],
                    "extra": 1,
                },
                "disallowed",
            ),
            (
                {
                    "id": "x",
                    "vendor": "nvidia",
                    "name": "X",
                    "capability_class": "mid",
                    "backends": ["cuda"],
                    "min_vram_gb": -2,
                },
                "non-negative",
            ),
            (
                {"id": "x", "vendor": "nvidia", "name": "X", "capability_class": "mid", "backends": ["quantum"]},
                "unsupported",
            ),
        ],
    )
    def test_validate_hardware_profile_update_rejects_bad(self, payload: Any, fragment: str) -> None:
        with pytest.raises(MK.ProfileValidationError, match=fragment):
            MK.validate_hardware_profile_update(payload)

    def test_validate_hardware_profile_update_cleans(self) -> None:
        row = MK.validate_hardware_profile_update(
            {
                "id": "rtx-test",
                "vendor": "nvidia",
                "name": "RTX Test",
                "min_vram_gb": 8,
                "backends": ["cuda"],
                "capability_class": "mid",
            }
        )
        assert row["id"] == "rtx-test"
        assert row["backends"] == ["cuda"]

    def test_validate_overlay_rejects_bad_shapes(self) -> None:
        with pytest.raises(MK.ProfileValidationError, match="object"):
            MK.validate_overlay("bad")
        with pytest.raises(MK.ProfileValidationError, match="schema_version"):
            MK.validate_overlay({"schema_version": 9})
        with pytest.raises(MK.ProfileValidationError, match="profiles"):
            MK.validate_overlay({"profiles": "not-an-object"})
        with pytest.raises(MK.ProfileValidationError, match="not found"):
            MK.validate_overlay({"profiles": {"does-not-exist": {"notes": "x"}}})
        with pytest.raises(MK.ProfileValidationError, match="object"):
            MK.validate_overlay({"profiles": {"qwen3.5-4b": "no"}})
        with pytest.raises(MK.ProfileValidationError, match="disallowed"):
            MK.validate_overlay({"profiles": {"qwen3.5-4b": {"runtime_status": "supported"}}})
        with pytest.raises(MK.ProfileValidationError, match="evidence"):
            MK.validate_overlay({"profiles": {"qwen3.5-4b": {"evidence": [{"source_type": "official"}]}}})
        with pytest.raises(MK.ProfileValidationError, match="list of objects"):
            MK.validate_overlay({"profiles": {"qwen3.5-4b": {"recipes": [{"id": 1}, "x"]}}})
        with pytest.raises(MK.ProfileValidationError, match="object"):
            MK.validate_overlay({"profiles": {"qwen3.5-4b": {"generation_characteristics": []}}})
        with pytest.raises(MK.ProfileValidationError, match="string"):
            MK.validate_overlay({"profiles": {"qwen3.5-4b": {"notes": 5}}})

    def test_validate_overlay_accepts_known_profile(self) -> None:
        cleaned = MK.validate_overlay(
            {
                "profiles": {
                    "qwen3.5-4b": {
                        "evidence": [
                            {"source_type": "official", "source": "https://example.invalid", "confidence": "medium"}
                        ],
                        "notes": "本地备注",
                    }
                },
                "user_measurements": [],
                "hardware_profiles": [],
            }
        )
        assert cleaned["profiles"]["qwen3.5-4b"]["notes"] == "本地备注"


class TestModelKnowledgeStoreAndImports:
    def test_load_local_overlay_missing_and_broken(self, tmp_path: Path) -> None:
        missing = MK.load_local_overlay(tmp_path)
        assert missing["user_measurements"] == []
        broken = tmp_path / MK.OVERLAY_FILENAME
        broken.write_text("{not json", encoding="utf-8")
        assert MK.load_local_overlay(tmp_path)["profiles"] == {}

    def test_load_profile_store_missing_path_raises(self, tmp_path: Path) -> None:
        with pytest.raises(MK.ProfileValidationError, match="not found"):
            MK.load_profile_store(path=tmp_path / "absent.json", refresh=True)

    def test_bundled_store_loads_with_overlay_merged(self) -> None:
        store = MK.load_profile_store(merge_overlay=False, refresh=True)
        assert len(store.profiles) >= 100
        assert store.profile_for("qwen3.5-4b") is not None
        assert store.profile_for("nope-unknown") is None

    def test_load_hardware_profiles_and_rule(self) -> None:
        rules = MK.load_hardware_profiles(refresh=True)
        assert "non_cuda_conservative" in rules["rules"]
        assert MK.hardware_profile_rule("non_cuda_conservative")["image"]
        assert MK.hardware_profile_rule("missing-rule", "fallback") == "fallback"

    def test_import_user_measurement_rejects_unknown(self, tmp_path: Path) -> None:
        with pytest.raises(MK.ProfileValidationError, match="unknown model_id"):
            MK.import_user_measurement(
                tmp_path,
                {"model_id": "ghost-model", "hardware": {"gpu": "x"}, "metrics": {"tokens_per_sec": 1.0}},
            )

    def test_import_user_measurement_persists(self, tmp_path: Path) -> None:
        result = MK.import_user_measurement(
            tmp_path,
            {
                "model_id": "qwen3.5-4b",
                "hardware": {"gpu": "RTX 4060", "vram_gb": 8, "ram_gb": 32, "backend": "cuda"},
                "metrics": {"tokens_per_sec": 30.0, "passed": True},
                "confidence": "medium",
                "note": "导入实测",
            },
        )
        assert len(result["user_measurements"]) == 1
        overlay = MK.load_local_overlay(tmp_path)
        assert overlay["user_measurements"][0]["model_id"] == "qwen3.5-4b"

    def test_import_model_profile_update_persists_and_validates(self, tmp_path: Path) -> None:
        result = MK.import_model_profile_update(
            tmp_path,
            "qwen3.5-4b",
            evidence=[{"source_type": "official", "source": "https://example.invalid", "confidence": "medium"}],
            recipes=[{"id": "recipe-local"}],
            generation_characteristics={"highlight": "本地亮点"},
            source="local_import",
        )
        assert result["profiles"]["qwen3.5-4b"]["generation_characteristics"]["highlight"] == "本地亮点"
        with pytest.raises(MK.ProfileValidationError):
            MK.import_model_profile_update(tmp_path, "ghost-model", evidence=[])

    def test_import_hardware_profile_replaces_existing(self, tmp_path: Path) -> None:
        row = {
            "id": "rtx-test",
            "vendor": "nvidia",
            "name": "RTX Test",
            "capability_class": "mid",
            "backends": ["cuda"],
        }
        MK.import_hardware_profile(tmp_path, row)
        MK.import_hardware_profile(tmp_path, {**row, "name": "RTX Test v2"})
        overlay = MK.load_local_overlay(tmp_path)
        assert len(overlay["hardware_profiles"]) == 1
        assert overlay["hardware_profiles"][0]["name"] == "RTX Test v2"


class TestModelKnowledgeSignals:
    def test_sanitize_non_cuda_text_and_obj(self) -> None:
        assert "MiniMax" not in MK.sanitize_non_cuda_text("MiniMax H3 Ref2VA")
        cleaned = MK.sanitize_non_cuda_obj({"a": ["SeedVR2", "Qwen-Image 2.1"], "b": 2, "c": "plain"})
        assert cleaned["a"][0] == "更高配置超分方案"
        assert cleaned["b"] == 2
        assert cleaned["c"] == "plain"

    def test_generation_summary_variants(self) -> None:
        profile = {
            "generation_characteristics": {
                "highlight": "轻量首选",
                "suitable_scenarios": ["轻量对话", "提示词"],
                "strengths": ["体积小"],
                "weaknesses": ["上下文有限"],
            }
        }
        summary = MK.generation_summary(profile)
        assert "轻量首选" in summary and "擅长" in summary and "特点" in summary and "限制" in summary
        assert MK.generation_summary({"profile": {}}) == ""
        assert MK.generation_summary({}) == ""

    @pytest.mark.parametrize(
        ("sources", "expected"),
        [
            (None, "unknown"),
            ([{"source_type": "local_measurement"}], "local_verified"),
            ([{"source_type": "official"}], "official"),
            ([{"source_type": "community"}], "community"),
            ([{"source_type": "catalog"}], "catalog"),
            ([{"source_type": "user_upload"}], "research"),
        ],
    )
    def test_evidence_confidence(self, sources: list[dict[str, Any]] | None, expected: str) -> None:
        profile = {"evidence": sources} if sources is not None else None
        assert MK.evidence_confidence(profile) == expected

    def test_enrich_model_known_and_unknown(self) -> None:
        known = MK.enrich_model({"id": "qwen3.5-4b"})
        assert known["runtime_status"] == "supported"
        assert known["generation_summary"]
        unknown = MK.enrich_model({"id": "ghost-model"})
        assert unknown["runtime_status"] in {"supported", "research"}
        assert unknown["generation_characteristics"] == {}

    def test_is_runtime_supported(self) -> None:
        assert MK.is_runtime_supported({"runtime_status": "supported"}) is True
        assert MK.is_runtime_supported({"runtime_status": "research"}) is False
        assert MK.is_runtime_supported({"id": "qwen3.5-4b"}) is True
        assert MK.is_runtime_supported({"id": "ghost-model"}) is False

    def test_deployable_models_filters_retired_and_unsupported(self) -> None:
        models = [
            {"id": "qwen3.5-4b", "lifecycle_status": "active"},
            {"id": "ghost-model", "lifecycle_status": "retired"},
        ]
        deployable = MK.deployable_models(models)
        assert len(deployable) == 1
        assert deployable[0]["id"] == "qwen3.5-4b"

    def test_evidence_overlay_community_and_user_rows(self) -> None:
        local = MK.evidence_overlay_for(
            "qwen3.5-4b",
            None,
            benchmark_records=[{"model_id": "qwen3.5-4b", "tokens_per_sec": 30.0}],
            community_stats={"qwen3.5-4b": {"samples": 12, "avg_tokens_per_sec": 29.0}},
        )
        assert local["local_verified"] is True
        assert local["bonus"] == 0.4
        assert local["confidence"] == "local_verified"

        community = MK.evidence_overlay_for(
            "qwen3.5-4b", None, community_stats={"qwen3.5-4b": {"samples": 2, "avg_tokens_per_sec": 20.0}}
        )
        assert community["bonus"] == 0.0
        assert community["sources"] == []

        none = MK.evidence_overlay_for("ghost-model", None)
        assert none["confidence"] == "unknown"
        assert none["bonus"] == 0.0


# ============================================================== model trials
class TestTrialStateAndSafety:
    def test_safe_gpu_fields(self) -> None:
        cpu = trials._safe_gpu_fields({"accelerator": {"primary_gpu": "cpu", "has_cuda": False}})
        assert cpu == ("cpu", "CPU")
        leak = trials._safe_gpu_fields({"accelerator": {"primary_gpu": "C:\\Users\\alice\\secret"}})
        assert leak == ("unknown", "unknown")
        clean = trials._safe_gpu_fields({"accelerator": {"primary_gpu": "RTX 4060 8GB"}})
        assert clean[0] == "rtx-4060-8gb"
        empty = trials._safe_gpu_fields({"accelerator": {}})
        assert empty == ("cpu", "CPU")

    def test_normalize_trial_state_variants(self) -> None:
        assert trials.normalize_trial_state("bad") == trials.empty_trial_state()
        state = trials.normalize_trial_state({"run": {"status": "done", "items": "oops"}, "upload": {"outbox": 1}})
        assert state["run"]["items"] == []
        assert state["upload"]["outbox"] == []
        state2 = trials.normalize_trial_state({"run": {"status": "running"}, "upload": {"status": "uploaded"}})
        assert state2["run"]["status"] == "running"
        assert state2["upload"]["status"] == "uploaded"

    def test_load_trial_state_missing_and_broken(self, tmp_path: Path) -> None:
        assert trials.load_trial_state(tmp_path / "missing.json") == trials.empty_trial_state()
        broken = tmp_path / "broken.json"
        broken.write_text("{bad", encoding="utf-8")
        assert trials.load_trial_state(broken) == trials.empty_trial_state()

    @pytest.mark.parametrize(
        ("fit", "expected_label"),
        [
            ({"uses_disk_streaming": True}, "可能写入磁盘（SSD 流式）"),
            ({"fit": "good", "needs_offload": True}, "内存卸载 · 不写盘"),
            ({"fit": "good"}, "可运行 · 无需卸载"),
            ({"fit": "ideal"}, "全量驻留显存"),
            ({"fit": "tight"}, "资源吃紧"),
            ({"fit": "extreme", "fit_label": "极限"}, "极限"),
        ],
    )
    def test_resource_label_for_fit(self, fit: dict[str, Any], expected_label: str) -> None:
        label, _tone = trials.resource_label_for_fit(fit)
        assert label == expected_label

    def test_bundle_resource_h3_and_qwen(self) -> None:
        h3 = {"id": "minimax-h3-ref2va-local", "name": "MiniMax H3 Ref2VA NVFP4", "quant": "nvfp4"}
        spill = trials._bundle_resource("video", h3, {}, write_warning="小心写盘")
        assert "写盘" in spill[0]
        zero = trials._bundle_resource("video", h3, {"fit": "ideal", "needs_offload": False})
        assert zero[1] == "green"
        plain = trials._bundle_resource("video", {"id": "qwen3.5-4b"}, {"reasons": ["显存充足"]})
        assert "显存充足" in plain[2]
        qwen = trials._bundle_resource("image", {"id": "qwen-image-2.1", "quant": "INT8", "description": "中文强"}, {})
        assert "INT8" in qwen[2]

    def test_predict_text_metrics_cpu_and_benchmark(self) -> None:
        cpu = cpu_hw()
        est = trials.predict_text_metrics({"size_gb": 3.0, "speed_score": 8.0}, cpu)
        assert est["confidence"] == "estimated"
        assert est["hardware_summary"].startswith("纯 CPU")
        measured = trials.predict_text_metrics(
            {"size_gb": 3.0, "speed_score": 8.0}, cpu, benchmark={"tokens_per_sec": 25.0, "ttft_s": 1.0}
        )
        assert measured["confidence"] == "local_verified"
        assert measured["tokens_per_sec"] == 25.0

    def test_config_uses_disk_streaming(self) -> None:
        assert trials.config_uses_disk_streaming({"fit": {"uses_disk_streaming": True}}) is True
        assert trials.config_uses_disk_streaming({"fit": {}}) is False
        assert trials.config_uses_disk_streaming("no") is False
        assert trials.selection_uses_disk_streaming([{"fit": {"uses_disk_streaming": False}}, {"fit": {}}]) is False


class TestTrialOptionsBuilder:
    def test_build_trial_options_cuda(self) -> None:
        core, life, tiers = _catalogs()
        opts = trials.build_trial_options(
            core_catalog=core,
            lifecycle_catalog=life,
            hardware=cuda_hw(),
            installed_map={},
            tiers_data=tiers,
            benchmark_records=[],
        )
        assert opts["tiers"]
        assert opts["hardware"]["has_cuda"] is True
        for card in opts["tiers"]:
            assert card["configs"]

    def test_build_trial_options_non_cuda(self) -> None:
        core, life, tiers = _catalogs()
        opts = trials.build_trial_options(
            core_catalog=core,
            lifecycle_catalog=life,
            hardware=cpu_hw(),
            installed_map={},
            tiers_data=tiers,
            benchmark_records=[],
        )
        assert opts["hardware"]["has_cuda"] is False
        for card in opts["tiers"]:
            video = next((b for b in card["bundles"] if b["category"] == "video"), None)
            assert video is not None
            assert video["available"] is False

    def test_build_trial_options_adds_profile(self) -> None:
        core, life, tiers = _catalogs()
        minimal = cpu_hw()
        minimal.pop("profile")
        opts = trials.build_trial_options(
            core_catalog=core,
            lifecycle_catalog=life,
            hardware=minimal,
            installed_map={},
            tiers_data=tiers,
            benchmark_records=[],
        )
        assert opts["hardware"]["ram_gb"] == 16.0

    def test_build_trial_options_pending_empty_with_fake_lifecycle(self) -> None:
        core, _life, tiers = _catalogs()
        fake_life = SimpleNamespace(get=lambda _mid: None)
        opts = trials.build_trial_options(
            core_catalog=core,
            lifecycle_catalog=fake_life,
            hardware=cuda_hw(),
            installed_map={},
            tiers_data=tiers,
            benchmark_records=[],
        )
        assert opts["tiers"] == []
        assert opts["tier_shortage"]["available_tiers"] == 0

    def test_dedupe_trial_cards_keeps_unique(self) -> None:
        cards = [
            {"id": "easy", "configs": [{"model_id": "a"}, {"model_id": "b"}], "bundle_warnings": ["w1"]},
            {"id": "balanced", "configs": [{"model_id": "a"}, {"model_id": "c"}], "bundle_warnings": []},
            {"id": "hard", "configs": [], "bundle_warnings": []},
        ]
        deduped = trials._dedupe_trial_cards(cards)
        ids = {c["id"]: [x["model_id"] for x in c["configs"]] for c in deduped}
        assert ids["easy"] == ["a", "b"]
        assert ids["balanced"] == ["c"]
        assert "hard" not in ids

    def test_non_cuda_bundles_mark_conservative(self) -> None:
        core, _life, _tiers = _catalogs()
        bundles = trials._non_cuda_bundles(
            core_catalog=core,
            tier_id="easy",
            first_bundle_tier="easy",
            hardware=cpu_hw(),
        )
        by_cat = {b["category"]: b for b in bundles}
        assert by_cat["video"]["available"] is False
        assert by_cat["image"]["fit"] == "degrade"


class TestTrialUploadAndRankings:
    def test_community_stats_empty_inputs(self) -> None:
        assert trials.fetch_community_stats("", "key", ["m1"]) == {}
        assert trials.fetch_community_stats("https://x", "", ["m1"]) == {}
        assert trials.fetch_community_stats("https://x", "k", []) == {}

    def test_community_stats_success_and_fallbacks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import httpx

        class _Resp:
            def __init__(self, status: int, payload: Any = None) -> None:
                self.status_code = status
                self._payload = payload
                self.text = "oops"

            def json(self) -> Any:
                if self._payload is None:
                    raise ValueError("no json")
                return self._payload

        monkeypatch.setattr(
            httpx,
            "post",
            lambda *a, **k: _Resp(
                200,
                [{"model_id": "q", "samples": 5, "avg_tokens_per_sec": 30.0, "avg_ttft_s": 0.9}],
            ),
        )
        stats = trials.fetch_community_stats("https://x.co", "k", ["q"])
        assert stats["q"]["samples"] == 5

        monkeypatch.setattr(httpx, "post", lambda *a, **k: _Resp(500))
        assert trials.fetch_community_stats("https://x.co", "k", ["q"]) == {}

        def _raise(*_a: Any, **_k: Any) -> Any:
            raise RuntimeError("boom")

        monkeypatch.setattr(httpx, "post", _raise)
        assert trials.fetch_community_stats("https://x.co", "k", ["q"]) == {}

    def test_benchmark_rankings_filters_and_sorts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import httpx

        rows = [
            {"model_id": "a", "samples": 12, "avg_tokens_per_sec": 20.0},
            {"model_id": "b", "samples": 1, "avg_tokens_per_sec": 99.0},
            {"model_id": "c", "samples": 8, "avg_tokens_per_sec": 30.0},
        ]

        class _Resp:
            status_code = 200

            def __init__(self, payload: Any) -> None:
                self._payload = payload

            def json(self) -> Any:
                return self._payload

        monkeypatch.setattr(httpx, "post", lambda *a, **k: _Resp(rows))
        ranked = trials.fetch_benchmark_rankings("https://x.co", "k", ["a", "b", "c"], gpu_key="rtx")
        assert [r["model_id"] for r in ranked] == ["c", "a"]

    def test_benchmark_rankings_empty_and_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import httpx

        class _Resp:
            status_code = 404

            def json(self) -> Any:
                return {}

        monkeypatch.setattr(httpx, "post", lambda *a, **k: _Resp())
        assert trials.fetch_benchmark_rankings("https://x.co", "k", ["a"]) == []

        def _raise(*_a: Any, **_k: Any) -> Any:
            raise RuntimeError("boom")

        monkeypatch.setattr(httpx, "post", _raise)
        assert trials.fetch_benchmark_rankings("https://x.co", "k", ["a"]) == []

    def test_post_benchmark_upload_success_and_fallbacks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import httpx

        class _Resp:
            def __init__(self, status: int, payload: Any = None) -> None:
                self.status_code = status
                self._payload = payload
                self.text = "fail"

            def json(self) -> Any:
                if self._payload is None:
                    raise ValueError("no json")
                return self._payload

        monkeypatch.setattr(httpx, "post", lambda *a, **k: _Resp(201))
        ok, message = trials.post_benchmark_upload("https://x.co", "k", [{"model_id": "a", "tokens_per_sec": 20.0}])
        assert ok is True and "1 条" in message

        monkeypatch.setattr(httpx, "post", lambda *a, **k: _Resp(400, {"message": "bad request"}))
        ok, message = trials.post_benchmark_upload("https://x.co", "k", [{"model_id": "a"}])
        assert ok is False and "400" in message

        monkeypatch.setattr(httpx, "post", lambda *a, **k: _Resp(402))
        ok, message = trials.post_benchmark_upload("https://x.co", "k", [{"model_id": "a"}])
        assert ok is False and "402" in message

        def _raise(*_a: Any, **_k: Any) -> Any:
            raise RuntimeError("boom")

        monkeypatch.setattr(httpx, "post", _raise)
        ok, _message = trials.post_benchmark_upload("https://x.co", "k", [{"model_id": "a"}])
        assert ok is False

        assert trials.post_benchmark_upload("", "k", [])[0] is False
        assert trials.post_benchmark_upload("https://x.co", "", [])[0] is False

    def test_evaluate_config_in_tier(self) -> None:
        _core, _life, tiers = _catalogs()
        model = {"id": "qwen3.5-4b", "size_gb": 2.9}
        result = trials.evaluate_config_in_tier(model, cuda_hw(), tiers["tiers"][0])
        assert isinstance(result, dict)
        assert "fit" in result

    def test_anonymized_upload_rows_filters_secret(self) -> None:
        items = [
            {
                "status": "done",
                "model_id": "qwen3.5-4b",
                "result": {"tokens_per_sec": 31.2, "ttft_s": 0.8, "sample": "秘密文本"},
            },
            {"status": "failed", "result": None},
            {"status": "done", "result": {"tokens_per_sec": 0}},
        ]
        rows = trials.anonymized_upload_rows(items, hardware=cuda_hw(), app_version="0.31.0", os_name="Windows")
        assert len(rows) == 1
        row = rows[0]
        assert set(row) <= set(trials._ANON_ROW_ALLOWED)
        assert "sample" not in row
        assert row["cpu_only"] is False
        assert row["os_name"] == "windows"


# ============================================================== drama providers
class TestProviderUrlGuards:
    @pytest.mark.parametrize(
        ("host", "expected"),
        [
            ("127.0.0.1", True),
            ("localhost", True),
            ("::1", True),
            ("10.0.0.5", True),
            ("192.168.1.10", True),
            ("172.16.4.2", True),
            ("api.example.com", False),
            ("8.8.8.8", False),
            ("not a host", False),
        ],
    )
    def test_adapter_host_is_local(self, host: str, expected: bool) -> None:
        assert _adapter_host_is_local(host) is expected

    @pytest.mark.parametrize(
        ("config", "raises"),
        [
            ({"base_url": None}, False),
            ({"base_url": "   "}, False),
            ({"base_url": "file:///etc/passwd"}, True),
            ({"base_url": "javascript:alert(1)"}, True),
            ({"base_url": "https://user:pass@api.example.com"}, True),
            ({"base_url": "http://api.example.com"}, True),
            ({"base_url": "http://127.0.0.1:8188"}, False),
            ({"base_url": "https://api.example.com"}, False),
        ],
    )
    def test_validate_adapter_url(self, config: dict[str, Any], raises: bool) -> None:
        if raises:
            with pytest.raises(DramaValidationError):
                _validate_adapter_url(config, "base_url")
        else:
            _validate_adapter_url(config, "base_url")


class TestRegistryAdapters:
    def test_register_adapter_validation(self) -> None:
        reg = _bare_registry()
        with pytest.raises(Exception, match="未知适配器类型"):
            reg.register_adapter("laser", "x", {})
        with pytest.raises(Exception, match="名称"):
            reg.register_adapter("llm", "  ", {})
        with pytest.raises(Exception, match="http"):
            reg.register_adapter("llm", "bad", {"base_url": "http://public.example.com"})

    def test_register_and_list_adapters_in_memory(self) -> None:
        reg = _bare_registry()
        entry = reg.register_adapter("voice", "local-tts", {"base_url": "http://127.0.0.1:9880"})
        assert entry["kind"] == "voice"
        assert [a["name"] for a in reg.list_adapters()] == ["local-tts"]

    def test_register_local_tts_sets_defaults(self) -> None:
        reg = _bare_registry()
        entry = reg.register_local_tts("IndexTTS", {"base_url": "http://127.0.0.1:9880"})
        assert entry["kind"] == "voice"
        assert entry["engine"] == "local_tts"

    def test_adapters_file_corrupted_is_ignored(self, tmp_path: Path) -> None:
        service = DramaService(data_dir=tmp_path)
        service.store.root.joinpath("adapters.json").write_text("{bad", encoding="utf-8")
        fresh = ProviderRegistry(service)
        assert fresh.list_adapters() == []

    def test_bindings_file_corrupted_is_ignored(self, tmp_path: Path) -> None:
        service = DramaService(data_dir=tmp_path)
        service.store.root.joinpath("workflow_bindings.json").write_text("[bad", encoding="utf-8")
        fresh = ProviderRegistry(service)
        assert fresh.list_workflow_bindings() == {}

    def test_register_adapter_persists_on_disk(self, tmp_path: Path) -> None:
        service = DramaService(data_dir=tmp_path)
        service.register_adapter("llm", "local-llm", {"base_url": "http://127.0.0.1:8080"})
        saved = json.loads((service.store.root / "adapters.json").read_text(encoding="utf-8"))
        assert "local-llm" in saved

    def test_override_and_clear(self) -> None:
        reg = _bare_registry()
        fake = object()
        reg.override("llm", fake)
        assert reg._overrides["llm"] is fake
        reg.clear_override("llm")
        assert "llm" not in reg._overrides
        reg.override("voice", fake)
        reg.clear_override()
        assert reg._overrides == {}


class TestRegistryResolution:
    def test_resolve_unknown_kind_raises(self) -> None:
        reg = _bare_registry()
        with pytest.raises(Exception, match="未知能力类型"):
            reg.resolve("laser", {})

    def test_resolve_placeholder_returns_none(self) -> None:
        reg = _bare_registry()
        project = {"settings": {"providers": {"llm": {"mode": "placeholder"}}}}
        assert reg.resolve("llm", project) is None

    def test_resolve_override_wins(self) -> None:
        reg = _bare_registry()
        fake = object()
        reg.override("image", fake)
        assert reg.resolve("image", {}) is fake

    def test_resolve_matched_adapter(self) -> None:
        reg = _bare_registry()
        reg.register_adapter("voice", "tts-a", {"base_url": "http://127.0.0.1:9880"})
        provider = reg.resolve("voice", {"settings": {"providers": {"voice": {"adapter": "tts-a"}}}})
        assert isinstance(provider, adapters.OpenAITTSProvider)

    def test_match_adapter_fallback_kind(self) -> None:
        reg = _bare_registry()
        reg.register_adapter("voice", "tts-a", {"base_url": "http://127.0.0.1:9880"})
        project = {"settings": {"providers": {"voice": {}}}}
        assert reg._match_adapter("voice", project)["name"] == "tts-a"
        assert reg._match_adapter("llm", project) is None

    def test_build_adapter_llm_voice_image(self) -> None:
        reg = _bare_registry()
        llm = reg._build_adapter("llm", {"id": "e1", "base_url": "http://127.0.0.1:8080", "model": "q"})
        assert isinstance(llm, adapters.OpenAICompatibleTextProvider)
        voice = reg._build_adapter("voice", {"id": "e2", "base_url": "http://127.0.0.1:9880"})
        assert isinstance(voice, adapters.OpenAITTSProvider)
        image = reg._build_adapter("image", {"workflow_pack": "missing-pack"})
        assert isinstance(image, adapters.ComfyUIWorkflowProvider)

    def test_build_native(self) -> None:
        reg = _bare_registry()
        assert isinstance(reg._build_native("llm", {}), adapters.OpenAICompatibleTextProvider)
        assert isinstance(reg._build_native("compose", {}), adapters.FFmpegComposeProvider)
        assert isinstance(reg._build_native("video", {}), adapters.TelaH3Provider)
        image = reg._build_native("image", {})
        assert isinstance(image, adapters.ComfyUIWorkflowProvider)

    def test_endpoint_service_without_data_dir(self) -> None:
        reg = _bare_registry()
        assert reg._endpoint_service() is None


class TestCloudResolution:
    def _add_endpoint(self, service: DramaService, **overrides: Any) -> dict[str, Any]:
        from local_ai_hub.lifecycle.services.endpoints import EndpointService

        record = {
            "id": overrides.pop("id", "cloud-1"),
            "name": "云端服务",
            "base_url": overrides.pop("base_url", "https://api.example.com/v1"),
            "protocol": "openai",
            "model": "gpt-x",
            "api_key": "sk-secret",
            "allow_remote": True,
            **overrides,
        }
        return EndpointService(service.data_dir).add_endpoint(record)

    def test_cloud_success_text_image_voice(self, tmp_path: Path) -> None:
        service = DramaService(data_dir=tmp_path)
        self._add_endpoint(service, id="cloud-1")
        expectations = (
            ("script", adapters.OpenAICompatibleTextProvider),
            ("assets", adapters.OpenAIImageProvider),
            ("voice", adapters.OpenAITTSProvider),
        )
        for stage, expected in expectations:
            provider = service.providers._resolve_cloud(
                stage, {"endpoint_id": "cloud-1", "model": "gpt-x", "voice": "narrator"}
            )
            assert isinstance(provider, expected)

    def test_cloud_rejects_unsupported_stage(self, tmp_path: Path) -> None:
        service = DramaService(data_dir=tmp_path)
        with pytest.raises(Exception, match="本机运行"):
            service.providers._resolve_cloud("whitebox", {"endpoint_id": "x"})

    def test_cloud_missing_endpoint_id(self, tmp_path: Path) -> None:
        service = DramaService(data_dir=tmp_path)
        with pytest.raises(Exception, match="模型服务端点"):
            service.providers._resolve_cloud("script", {"endpoint_id": ""})

    def test_cloud_missing_record(self, tmp_path: Path) -> None:
        service = DramaService(data_dir=tmp_path)
        with pytest.raises(Exception, match="不存在"):
            service.providers._resolve_cloud("script", {"endpoint_id": "ghost"})

    def test_cloud_disabled_endpoint(self, tmp_path: Path) -> None:
        from local_ai_hub.lifecycle.services.endpoints import EndpointService

        service = DramaService(data_dir=tmp_path)
        rec = self._add_endpoint(service, id="cloud-1")
        EndpointService(service.data_dir).set_enabled(rec["id"], False)
        with pytest.raises(Exception, match="停用"):
            service.providers._resolve_cloud("script", {"endpoint_id": "cloud-1"})

    def test_cloud_private_endpoint_rejected(self, tmp_path: Path) -> None:
        service = DramaService(data_dir=tmp_path)
        self._add_endpoint(service, id="local-ep", base_url="http://127.0.0.1:8080", allow_remote=False)
        with pytest.raises(Exception, match="内网|局域网|本机"):
            service.providers._resolve_cloud("script", {"endpoint_id": "local-ep"})

    def test_cloud_missing_model(self, tmp_path: Path) -> None:
        service = DramaService(data_dir=tmp_path)
        self._add_endpoint(service, id="cloud-1", model="")
        with pytest.raises(Exception, match="模型名"):
            service.providers._resolve_cloud("script", {"endpoint_id": "cloud-1", "model": ""})


class TestDetection:
    def test_detect_llm_offline(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
        reg = _bare_registry()
        assert reg._detect_llm() is None

    def test_detect_endpoint_llm_prefers_openai(self, tmp_path: Path) -> None:
        from local_ai_hub.lifecycle.services.endpoints import EndpointService

        service = DramaService(data_dir=tmp_path)
        service.paths = service.data_dir
        svc = EndpointService(service.data_dir)
        svc.add_endpoint(
            {
                "id": "ep-ollama",
                "name": "ollama",
                "base_url": "http://127.0.0.1:11434",
                "protocol": "ollama",
                "model": "a",
            }
        )
        svc.add_endpoint(
            {
                "id": "ep-openai",
                "name": "openai",
                "base_url": "http://127.0.0.1:8080",
                "protocol": "openai",
                "model": "b",
            }
        )
        _mark_online(svc, "ep-ollama")
        _mark_online(svc, "ep-openai")
        entry = service.providers._detect_endpoint_llm()
        assert entry is not None
        assert entry["protocol"] == "openai"

    def test_detect_endpoint_llm_skips_disabled_and_remote(self, tmp_path: Path) -> None:
        from local_ai_hub.lifecycle.services.endpoints import EndpointService

        service = DramaService(data_dir=tmp_path)
        service.paths = service.data_dir
        svc = EndpointService(service.data_dir)
        svc.add_endpoint(
            {"id": "disabled", "name": "off", "base_url": "http://127.0.0.1:1", "protocol": "openai", "enabled": False}
        )
        svc.add_endpoint(
            {
                "id": "remote",
                "name": "cloud",
                "base_url": "https://api.example.com",
                "protocol": "openai",
                "allow_remote": True,
            }
        )
        _mark_online(svc, "disabled")
        _mark_online(svc, "remote")
        assert service.providers._detect_endpoint_llm() is None

    def test_detect_workbench_llm(self) -> None:
        class _WB:
            def list_models(self) -> list[dict[str, Any]]:
                return [
                    {"workbench_type": "vision", "supported": True, "endpoint": "http://x"},
                    {"workbench_type": "chat", "supported": False, "endpoint": "http://x"},
                    {
                        "workbench_type": "chat",
                        "supported": True,
                        "status": "running",
                        "uid": "u1",
                        "name": "Chat",
                        "model_id": "chat-1",
                    },
                ]

        reg = _bare_registry()
        reg.service = SimpleNamespace(container=SimpleNamespace(workbench=_WB()), paths=None)
        entry = reg._detect_workbench_llm()
        assert entry is not None
        assert entry["model"] == "chat-1"

    def test_detect_workbench_llm_exception(self) -> None:
        class _Bad:
            def list_models(self) -> Any:
                raise RuntimeError("boom")

        reg = _bare_registry()
        reg.service = SimpleNamespace(container=SimpleNamespace(workbench=_Bad()), paths=None)
        assert reg._detect_workbench_llm() is None
        reg.service = SimpleNamespace(container=SimpleNamespace(workbench=None), paths=None)
        assert reg._detect_workbench_llm() is None

    def test_workflow_packs_merge_bindings(self, tmp_path: Path) -> None:
        service = DramaService(data_dir=tmp_path)
        service.providers.bind_workflow("keyframe", {"path": "blueprints/a.json", "origin": "blueprint"})
        packs = service.providers._workflow_packs()
        assert any(p.get("stage") == "keyframe" for p in packs)

    def test_pick_local_weight(self) -> None:
        picked = ProviderRegistry._pick_local_weight(
            ["clip.safetensors", "clip2.gguf", "encoder.safetensors"],
            ("encoder",),
            (("encoder", 2),),
            exclude=("gguf",),
        )
        assert picked == "encoder.safetensors"
        assert ProviderRegistry._pick_local_weight([], ("x",), ()) is None

    def test_checkpoint_models_and_fill_placeholders(self) -> None:
        comfy = {"checkpoint_models": ["base.safetensors", "  "]}
        assert ProviderRegistry._checkpoint_models(comfy) == ["base.safetensors"]
        graph = {"1": {"inputs": {"ckpt_name": "__CHECKPOINT__"}}}
        ProviderRegistry._fill_checkpoint_placeholders(graph, comfy)
        assert graph["1"]["inputs"]["ckpt_name"] == "base.safetensors"
        ProviderRegistry._fill_checkpoint_placeholders({}, comfy)


class TestWorkflowHelpers:
    def test_workflow_entries_legacy_and_list(self) -> None:
        entries = ProviderRegistry._workflow_entries({"workflow_entries": [{"rel": "a.json", "origin": "user"}, "bad"]})
        assert entries[0]["rel"] == "a.json"
        legacy = ProviderRegistry._workflow_entries({"root": "/comfy", "workflows": ["b.json"]})
        assert legacy[0]["rel"] == "b.json"

    @pytest.mark.parametrize(
        ("rel", "payload", "expected"),
        [
            ("H3-Motion-Context/example.json", None, {"video"}),
            ("SeedVR2_upscale.json", None, {"upscale"}),
            ("IndexTTS_voice.json", None, {"voice"}),
            ("whitebox/Drama3Panel.json", None, {"whitebox"}),
            ("qwen_assets.json", None, {"keyframe"}),
            ("misc.json", {"nodes": [{"type": "UNETLoader"}], "1": {"class_type": "CLIPLoader"}}, set()),
        ],
    )
    def test_classify_workflow(self, rel: str, payload: Any, expected: set[str]) -> None:
        assert ProviderRegistry._classify_workflow(rel, payload) == expected

    def test_models_by_stage(self) -> None:
        models = [
            "seedvr2_7b.safetensors",
            "minimax_h3.safetensors",
            "indextts.pth",
            "qwen_image.safetensors",
            "clip.safetensors",
        ]
        grouped = ProviderRegistry._models_by_stage({"models": models})
        assert "seedvr2_7b.safetensors" in grouped["upscale"]
        assert "minimax_h3.safetensors" in grouped["video"]
        assert "indextts.pth" in grouped["voice"]
        assert "qwen_image.safetensors" in grouped["keyframe"]

    def test_normalize_workflow_ref_path(self, tmp_path: Path) -> None:
        reg = _bare_registry()
        assert reg._normalize_workflow_ref_path({"path": "blueprints/a.json"}) == "blueprints/a.json"
        reg._comfy_status = lambda: {"root": str(tmp_path)}  # type: ignore[method-assign]
        abs_path = tmp_path / "user" / "workflow.json"
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        assert reg._normalize_workflow_ref_path({"path": str(abs_path)}) == "user/workflow.json"

    def test_bind_and_validate_workflow_ref(self, tmp_path: Path) -> None:
        service = DramaService(data_dir=tmp_path)
        bound = service.providers.bind_workflow("keyframe", {"path": "blueprints/a.json", "origin": "blueprint"})
        assert bound["workflow_ref"]["path"] == "blueprints/a.json"
        with pytest.raises(Exception, match="未知阶段"):
            service.providers.bind_workflow("compose", {"path": "x.json"})
        with pytest.raises(Exception, match="path"):
            service.providers.bind_workflow("keyframe", {"path": ""})
        report = service.providers.validate_workflow_ref("keyframe", {"path": "blueprints/missing.json"})
        assert "graph_nodes" in report

    def test_comfy_status_no_workbench_and_exception(self) -> None:
        reg = _bare_registry()
        assert reg._comfy_status() == {"running": False, "url": ""}

        class _Bad:
            def comfyui_status(self) -> Any:
                raise RuntimeError("boom")

        reg.service = SimpleNamespace(container=SimpleNamespace(workbench=_Bad()), paths=None)
        assert reg._comfy_status() == {"running": False, "url": ""}


class TestTtsDetection:
    def test_tts_markers(self, tmp_path: Path) -> None:
        missing = tmp_path / "nope"
        assert ProviderRegistry._tts_markers(missing) is None
        pkg = tmp_path / "indextts"
        pkg.mkdir()
        assert ProviderRegistry._tts_markers(pkg) == "IndexTTS"
        project = tmp_path / "IndexTTS-2.5"
        project.mkdir()
        (project / "webui.py").write_text("# webui", encoding="utf-8")
        (project / "indextts").mkdir()
        assert ProviderRegistry._tts_markers(project) == "IndexTTS"
        cosy = tmp_path / "CosyVoice3"
        cosy.mkdir()
        (cosy / "webui.py").write_text("# webui", encoding="utf-8")
        (cosy / "cosyvoice").mkdir()
        assert ProviderRegistry._tts_markers(cosy) == "CosyVoice"

    def test_detect_local_tts_with_fake_root(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        project = tmp_path / "AItools" / "IndexTTS-2.5"
        (project / "indextts").mkdir(parents=True)
        (project / "webui.py").write_text("# webui", encoding="utf-8")
        (project / "checkpoints").mkdir()
        monkeypatch.setattr(ProviderRegistry, "_tts_base_roots", staticmethod(lambda: [tmp_path / "AItools"]))
        monkeypatch.setattr(
            ProviderRegistry,
            "_probe_tts_port",
            classmethod(lambda _cls, _engine, _path: {"running": False, "port": None, "probe_url": ""}),
        )
        found = ProviderRegistry._detect_local_tts()
        assert len(found) == 1
        assert found[0]["engine"] == "IndexTTS"
        assert found[0]["start_command"]

    def test_probe_tts_port_unknown_engine(self) -> None:
        result = ProviderRegistry._probe_tts_port("SpeechTTS", Path("."))
        assert result["running"] is False

    def test_http_alive_urlopen(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import urllib.error

        class _Resp:
            status = 200

            def __enter__(self) -> _Resp:
                return self

            def __exit__(self, *exc: Any) -> None:
                return None

        monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: _Resp())
        assert ProviderRegistry._http_alive("http://127.0.0.1:1/") is True

        monkeypatch.setattr(
            "urllib.request.urlopen",
            lambda *a, **k: (_ for _ in ()).throw(urllib.error.URLError("x")),
        )
        assert ProviderRegistry._http_alive("http://127.0.0.1:1/") is False

    def test_strict_model_ids(self) -> None:
        assert ProviderRegistry._strict_model_ids("nope", "openai") == []
        assert ProviderRegistry._strict_model_ids({"models": [{"name": "ollama-1"}]}, "ollama") == ["ollama-1"]
        assert ProviderRegistry._strict_model_ids({"data": [{"id": "m1"}, {"model": "m2"}]}, "openai") == ["m1", "m2"]
        assert ProviderRegistry._strict_model_ids({"data": [{"foo": 1}]}, "openai") == []

    def test_configured_llama_endpoint(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("LLAMA_API_KEY", raising=False)
        reg = _bare_registry()
        base, key = reg._configured_llama_endpoint()
        assert base.endswith("/v1")
        assert key == ""

        class _Settings:
            def get(self) -> dict[str, Any]:
                return {"coding_tools": {"server_url": "http://127.0.0.1:9000", "api_key": "sk-local"}}

        reg.service = SimpleNamespace(container=SimpleNamespace(settings=_Settings()), paths=None)
        base, key = reg._configured_llama_endpoint()
        assert base == "http://127.0.0.1:9000/v1"
        assert key == "sk-local"

    def test_probe_local_llm(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import urllib.request

        class _Resp:
            status = 200

            def read(self) -> bytes:
                return json.dumps({"data": [{"id": "local-llm-1"}]}).encode("utf-8")

            def __enter__(self) -> _Resp:
                return self

            def __exit__(self, *exc: Any) -> None:
                return None

        monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Resp())
        entry = _bare_registry()._probe_local_llm()
        assert entry is not None
        assert entry["model"] == "local-llm-1"

    def test_probe_local_llm_no_models(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import urllib.request

        class _Resp:
            status = 200

            def read(self) -> bytes:
                return json.dumps({"data": [{"object": "x"}]}).encode("utf-8")

            def __enter__(self) -> _Resp:
                return self

            def __exit__(self, *exc: Any) -> None:
                return None

        monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Resp())
        assert _bare_registry()._probe_local_llm() is None


class TestCapabilityReports:
    def test_capabilities_offline_and_cache(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
        reg = _bare_registry()
        caps = reg.capabilities()
        assert caps["offline_mode"] is True
        assert caps["preview_mode"] is True
        assert caps["llm"]["available"] is False
        assert reg.capabilities() is caps

    def test_llm_capability_with_entry(self) -> None:
        reg = _bare_registry()
        reg._detect_llm = lambda: {"id": "ep-1", "name": "本地模型", "model": "qwen"}  # type: ignore[method-assign]
        caps = reg._llm_capability()
        assert caps["available"] is True
        assert caps["provider"] == "endpoint:ep-1"

    def test_llm_capability_no_entry_gguf_workbench(self) -> None:
        class _WB:
            def list_models(self) -> list[dict[str, Any]]:
                return [{"runtime": "gguf", "name": "qwen.gguf"}]

        reg = _bare_registry()
        reg.service = SimpleNamespace(container=SimpleNamespace(workbench=_WB()), paths=None)
        reg._detect_llm = lambda: None  # type: ignore[method-assign]
        caps = reg._llm_capability()
        assert caps["installed"] is True
        assert "GGUF" in caps["detail"]

    def test_voice_capability_adapter_reachable(self) -> None:
        reg = _bare_registry()
        reg.register_adapter("voice", "tts-a", {"base_url": "http://127.0.0.1:9880"})
        reg._http_alive = lambda url, timeout=1.0: True  # type: ignore[method-assign]
        caps = reg._voice_capability({})
        assert caps["available"] is True
        assert caps["running"] is True

    def test_voice_capability_local_tts(self) -> None:
        reg = _bare_registry()
        reg._detect_local_tts = lambda: [
            {"name": "IndexTTS", "running": False, "path": "/x", "start_command": "python webui.py"}
        ]  # type: ignore[method-assign]
        caps = reg._voice_capability({})
        assert caps["installed"] is True
        assert "IndexTTS" in caps["detail"]

    def test_comfy_capability_not_installed(self) -> None:
        reg = _bare_registry()
        caps = reg._comfy_capability("image", {"installed": False, "running": False})
        assert caps["available"] is False
        assert "没有找到" in caps["detail"]

    def test_comfy_capability_installed_not_running(self) -> None:
        reg = _bare_registry()
        caps = reg._comfy_capability("image", {"installed": True, "root": "/comfy", "running": False})
        assert caps["installed"] is True
        assert "服务还没启动" in caps["detail"]

    def test_compose_capability_ffmpeg(self, monkeypatch: pytest.MonkeyPatch) -> None:
        reg = _bare_registry()
        import local_ai_hub.lifecycle.core.toolchain as toolchain

        monkeypatch.setattr(toolchain, "find_ffmpeg", lambda: "/usr/bin/ffmpeg")
        caps = reg._compose_capability()
        assert caps["available"] is True
        assert caps["provider"] == "ffmpeg"

    def test_compose_capability_missing_ffmpeg(self, monkeypatch: pytest.MonkeyPatch) -> None:
        reg = _bare_registry()
        import local_ai_hub.lifecycle.core.toolchain as toolchain

        monkeypatch.setattr(toolchain, "find_ffmpeg", lambda: None)
        caps = reg._compose_capability()
        assert caps["available"] is False
        assert "FFmpeg" in caps["detail"]

    def test_missing_capabilities_and_ready(self) -> None:
        from local_ai_hub.drama.models import PROVIDER_KINDS

        reg = _bare_registry()
        caps = reg.capabilities()
        missing = reg.missing_capabilities()
        available_kinds = [kind for kind in PROVIDER_KINDS if not caps[kind].get("available")]
        assert len(missing) == len(available_kinds)
        assert reg.ready() is False
