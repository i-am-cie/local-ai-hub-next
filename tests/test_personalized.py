"""v0.21.0: database-driven personalized hardware recommendation tests."""

from __future__ import annotations

from typing import Any

import pytest

from local_ai_hub.personalized import (
    SCENARIO_ORDER,
    attach_personalized,
    build_personal_recommendation,
    onboarding_tier_from_advice,
)

NVIDIA_BY_VRAM = {
    4: "NVIDIA GeForce GTX 1650",
    6: "NVIDIA GeForce RTX 2060",
    8: "NVIDIA GeForce RTX 4060",
    12: "NVIDIA GeForce RTX 3060",
    16: "NVIDIA GeForce RTX 4080",
    24: "NVIDIA GeForce RTX 4090",
    32: "NVIDIA GeForce RTX 5090",
    48: "NVIDIA RTX 6000 Ada Generation",
    96: "NVIDIA RTX PRO 6000 Blackwell",
}


def _gpu(
    name: str,
    vendor: str,
    vram: float | None,
    *,
    vram_free: float | None = None,
    integrated: bool = False,
    unified: bool = False,
) -> dict[str, Any]:
    return {
        "name": name,
        "vendor": vendor,
        "vram_total_gb": vram,
        "vram_free_gb": vram_free if vram_free is not None else (vram * 0.9 if vram else None),
        "integrated": integrated,
        "unified_memory": unified,
    }


def _hw(
    gpus: list[dict[str, Any]] | None = None,
    *,
    vram: float | None = None,
    ram: float = 32.0,
    ram_available: float | None = None,
    disk: float = 300.0,
    os_name: str = "Windows",
    cpu_cores: int = 8,
    cpu_threads: int = 16,
    cpu_model: str = "Test CPU 8C/16T",
    is_nvme: bool = True,
) -> dict[str, Any]:
    gpus = list(gpus or [])
    primary = gpus[0] if gpus else None
    name = str(primary.get("name") or "") if primary else None
    vendor = str(primary.get("vendor") or "") if primary else None
    vram_total = primary.get("vram_total_gb") if primary else vram
    vram_free = primary.get("vram_free_gb") if primary else vram
    has_cuda = bool(
        primary and vendor == "nvidia" and not primary.get("integrated") and not primary.get("unified_memory")
    )
    return {
        "os": os_name,
        "cpu": {"name": cpu_model, "physical_cores": cpu_cores, "logical_cores": cpu_threads},
        "memory": {
            "total_gb": ram,
            "available_gb": ram_available if ram_available is not None else ram * 0.7,
        },
        "accelerator": {
            "primary_gpu": name,
            "vendor": vendor,
            "backend": "cuda" if has_cuda else "cpu",
            "has_cuda": has_cuda,
            "vram_total_gb": vram_total,
            "vram_free_gb": vram_free,
        },
        "gpus": gpus,
        "data_disk": {"mount": "C:", "free_gb": disk, "total_gb": 1000.0, "is_nvme": is_nvme},
        "disks": [{"mount": "C:", "free_gb": disk, "total_gb": 1000.0, "is_nvme": is_nvme}],
    }


def _nvidia(vram: int, ram: float = 64.0, **kwargs: Any) -> dict[str, Any]:
    name = NVIDIA_BY_VRAM[vram]
    return _hw([_gpu(name, "nvidia", float(vram))], ram=ram, **kwargs)


def _scenario(advice: dict[str, Any], sid: str) -> dict[str, Any]:
    return next(s for s in advice["scenarios"] if s["id"] == sid)


def test_schema_and_primary_scenario() -> None:
    advice = build_personal_recommendation(_nvidia(24))
    assert advice["schema_version"] == 1
    assert advice["catalog_count"] >= 240
    assert advice["catalog_updated_at"]
    assert [s["id"] for s in advice["scenarios"]] == [sid for sid, _name in SCENARIO_ORDER]
    assert len(advice["scenarios"]) == 6
    for scenario in advice["scenarios"]:
        assert scenario["status"] in {"run", "degrade", "avoid", "cpu_fallback"}
        assert scenario["status_label"] in {"可直接跑", "需降级", "不建议", "CPU 兜底"}
        assert scenario["tone"] in {"green", "amber", "red", "blue", "gray"}
        assert isinstance(scenario["ssd_stream"], bool)
        assert scenario["model"]
        assert scenario["note"]
    assert 0 <= advice["score"] <= 100
    assert advice["score"] == advice["tier"]["score"]
    assert advice["tier"]["id"] == "24gb"
    assert advice["primary"]["model"] == _scenario(advice, "text")["model"]
    assert advice["primary"]["title"].startswith("首选：")
    assert advice["detected_line"].startswith("检测到：")
    assert "NVIDIA GeForce RTX 4090" in advice["detected_line"]
    assert "24 GB 显存" in advice["detected_line"]
    assert "CUDA" in advice["detected_line"]
    assert "64.0 GB 内存" in advice["detected_line"]
    assert advice["detected"]["gpu_id"] == "nvidia-rtx-4090"
    assert advice["detected"]["architecture"] == "Ada Lovelace"
    assert advice["detected"]["gpu_type"] == "desktop"
    assert advice["detected"]["backend_label"] == "CUDA"
    assert advice["detected"]["gpu_count"] == 1
    assert advice["detected"]["has_dgpu"] is True
    assert advice["total_cycles"] == 6
    assert advice["simple_summary"]
    assert advice["limits"]


def test_vram_bands_and_recommendation_differences() -> None:
    advice = {v: build_personal_recommendation(_nvidia(v)) for v in (4, 6, 8, 12, 16, 24, 32, 48, 96)}
    assert advice[4]["tier"]["id"] == "4gb"
    assert advice[6]["tier"]["id"] == "6gb"
    assert advice[8]["tier"]["id"] == "8gb"
    assert advice[12]["tier"]["id"] == "12gb"
    assert advice[16]["tier"]["id"] == "16gb"
    assert advice[24]["tier"]["id"] == "24gb"
    assert advice[32]["tier"]["id"] == "32gb"
    assert advice[48]["tier"]["id"] == "48gb"
    assert advice[96]["tier"]["id"] == "96gb"
    assert [advice[v]["score"] for v in (4, 6, 8, 12, 16, 24, 32, 48, 96)] == sorted(
        advice[v]["score"] for v in (4, 6, 8, 12, 16, 24, 32, 48, 96)
    )

    small = advice[8]["primary"]
    mid = advice[24]["primary"]
    large = advice[48]["primary"]
    huge = advice[96]["primary"]
    assert small["model"] != mid["model"]
    assert small["model"] != large["model"]
    # 24GB and 48GB+ can both host the top catalog model; context/offload still differ.
    assert small["context"] < mid["context"] < large["context"] < huge["context"]
    assert large["context"] == 65536
    assert huge["context"] == 131072
    assert large["offload"] == "不需要（全显存驻留）"
    assert huge["offload"] == "不需要（全显存驻留）"
    assert large["ssd_stream"] is False and huge["ssd_stream"] is False
    assert "offload" in small["offload"].lower()
    # Big cards must not fall back to the old 8GB reference plan (9B model / 8K context).
    for adv in (advice[48], advice[96]):
        assert "9B" not in adv["primary"]["model"]
        assert adv["primary"]["context"] >= 65536
        assert adv["primary"]["status"] == "run"
    # 8GB vs 16GB remain visibly different workloads.
    assert advice[8]["primary"]["model"] != advice[16]["primary"]["model"]
    assert _scenario(advice[8], "video")["status"] == "degrade"
    # 12-32GB+ CUDA now consistently promotes H3 NVFP4; 16GB/32GB runs via RAM offload.
    assert _scenario(advice[16], "video")["model"] == "MiniMax H3 Ref2VA 33B NVFP4"
    assert _scenario(advice[16], "video")["status"] == "degrade"
    assert _scenario(advice[8], "3d")["model"] == "TRELLIS 2"
    assert _scenario(advice[24], "3d")["status"] == "run"
    assert advice[48]["scenarios"][0]["status"] == "run"
    assert all(s["status"] == "run" for s in advice[48]["scenarios"])
    assert all(s["status"] == "run" for s in advice[96]["scenarios"])
    assert _scenario(advice[48], "video")["model"] == "MiniMax H3 Ref2VA 33B NVFP4"
    assert _scenario(advice[48], "video")["ssd_stream"] is False
    assert _scenario(advice[96], "video")["ssd_stream"] is False


def test_low_vram_never_recommends_models_that_would_oom() -> None:
    for vram in (4, 6):
        advice = build_personal_recommendation(_nvidia(vram))
        models = " ".join(str(s["model"]) for s in advice["scenarios"])
        assert "27B" not in models
        assert "35B" not in models
        assert "33B" not in models
        assert "MiniMax H3" not in models
        assert advice["primary"]["context"] <= 8192
        assert advice["primary"]["status"] in {"run", "degrade"}
    four = build_personal_recommendation(_nvidia(4))
    assert four["primary"]["model"].startswith("Qwen3.5 4B")
    # 4/6GB keep only lightweight fallback suggestions (SDXL / LTX / TripoSR),
    # never 27B/35B/H3 as normal recommendations.
    assert _scenario(four, "image")["model"] == "Stable Diffusion XL Base 1.0"
    assert _scenario(four, "video")["model"] == "LTX-Video 2B"
    assert _scenario(four, "image")["status"] == "degrade"
    assert _scenario(four, "video")["status"] == "degrade"
    assert "TripoSR" in _scenario(four, "3d")["model"]
    six = build_personal_recommendation(_nvidia(6))
    assert six["primary"]["model"].startswith("Qwen3.5 4B")
    assert _scenario(six, "image")["status"] == "degrade"
    assert six["score"] < build_personal_recommendation(_nvidia(8))["score"]
    # 8GB picks a larger model than 6GB; H3 is the consistent video mainline.
    eight = build_personal_recommendation(_nvidia(8))
    assert eight["primary"]["model"].startswith("Qwen3.5 9B")
    assert _scenario(eight, "image")["model"] == "Qwen-Image 2.1 INT8"
    assert _scenario(eight, "video")["model"] == "MiniMax H3 Ref2VA 33B NVFP4"
    assert _scenario(eight, "video")["status"] == "degrade"
    assert _scenario(eight, "upscale")["model"] == "RealESRGAN x4plus"


def test_8gb_32gb_recommends_h3_nvfp4_zero_write() -> None:
    # 32GB machines often report ~31.x GB usable; threshold must still match.
    hw = _hw([_gpu("NVIDIA GeForce RTX 5060 Laptop GPU", "nvidia", 8.0)], ram=31.4, disk=300.0)
    advice = build_personal_recommendation(hw)
    video = _scenario(advice, "video")
    assert video["model"] == "MiniMax H3 Ref2VA 33B NVFP4"
    assert video["status"] == "degrade"
    assert "NVFP4" in video["quant"] and "turbo LoRA" in video["quant"] and "tela" in video["quant"]
    assert video["ssd_stream"] is False
    assert "系统内存流式" in video["offload"] and "页面文件保持开启" in video["offload"]
    note = video["note"]
    assert "系统内存流式" in note and "零写盘" in note
    assert "960×544" in note and "107" in note and "4 步" in note
    assert "67.4" in note and "83.8" in note and "页面文件保持开启" in note
    assert "不建议" not in note
    assert any(
        "8GB 显存 + 32GB 内存" in line and "MiniMax H3" in line and "零写盘" in line for line in advice["limits"]
    )


def test_8gb_16gb_keeps_h3_mainline_with_spill_warning() -> None:
    advice = build_personal_recommendation(_nvidia(8, ram=16.0))
    video = _scenario(advice, "video")
    assert video["model"] == "MiniMax H3 Ref2VA 33B NVFP4"
    assert video["status"] == "degrade"
    assert video["ssd_stream"] is True
    note = video["note"]
    assert "MiniMax H3" in note and "每镜约 6GB 写盘" in note
    assert "LTX 仅作草稿备选" in note
    assert "LTX-Video 2B（草稿备选）" in video["alternative"]
    assert "退回 LTX" not in note
    assert any("每镜约 6GB 写盘" in line for line in advice["limits"])
    # Image falls back to SDXL unless >=16GB VRAM or nominal 32GB RAM.
    assert _scenario(advice, "image")["model"] == "Stable Diffusion XL Base 1.0"


def test_8gb_non_cuda_or_smaller_cards_do_not_recommend_h3() -> None:
    amd = build_personal_recommendation(_hw([_gpu("AMD Radeon RX 7600", "amd", 8.0)], ram=32.0))
    assert "H3" not in _scenario(amd, "video")["model"]
    for vram in (4, 6):
        advice = build_personal_recommendation(_nvidia(vram, ram=64.0))
        assert "H3" not in _scenario(advice, "video")["model"]
        assert not any("MiniMax H3" in phrase.split("；")[0] for phrase in advice["limits"])


def test_integrated_gpu_conservative_advice() -> None:
    gpu = _gpu("Intel(R) Iris(R) Xe Graphics", "intel", None, integrated=True)
    advice = build_personal_recommendation(_hw([gpu], ram=16.0))
    assert advice["tier"]["id"] == "integrated"
    assert advice["tier"]["band"] == "igpu"
    assert advice["detected"]["integrated"] is True
    assert advice["detected"]["has_dgpu"] is False
    assert advice["detected"]["unified_memory"] is False
    assert advice["vram_effective_gb"] == 0.0
    assert "核显" in advice["detected_line"]
    assert "不计独立显存" in advice["detected_line"]
    assert advice["score"] <= 20
    statuses = {s["id"]: s["status"] for s in advice["scenarios"]}
    assert statuses["text"] == "cpu_fallback"
    assert statuses["audio"] == "cpu_fallback"
    assert statuses["upscale"] == "cpu_fallback"
    assert statuses["image"] == statuses["video"] == statuses["3d"] == "avoid"
    assert any("核显" in line for line in advice["limits"])
    # A 32GB shared-memory iGPU still must not be treated as a 32GB discrete card.
    more_ram = build_personal_recommendation(_hw([gpu], ram=32.0))
    assert more_ram["tier"]["id"] == "integrated"
    assert _scenario(more_ram, "image")["status"] == "avoid"
    assert _scenario(more_ram, "video")["status"] == "avoid"
    assert _scenario(more_ram, "3d")["status"] == "avoid"


def test_cpu_only_fallback() -> None:
    advice = build_personal_recommendation(_hw([], ram=16.0))
    assert advice["tier"]["id"] == "cpu-only"
    assert advice["tier"]["band"] == "cpu"
    assert advice["detected"]["gpu_count"] == 0
    assert advice["detected"]["backend_label"] == "CPU 兜底"
    assert "未检测到独立 GPU" in advice["detected_line"]
    assert "CPU 兜底" in advice["detected_line"]
    assert advice["score"] <= 20
    statuses = {s["id"]: s["status"] for s in advice["scenarios"]}
    assert statuses["text"] == "cpu_fallback"
    assert statuses["audio"] == "cpu_fallback"
    assert statuses["upscale"] == "cpu_fallback"
    assert statuses["image"] == statuses["video"] == statuses["3d"] == "avoid"
    assert any("CPU" in line or "无独立" in line for line in advice["limits"])


def test_amd_windows_rocm_requires_downgrade() -> None:
    gpu = _gpu("AMD Radeon RX 7900 XTX", "amd", 24.0)
    advice = build_personal_recommendation(_hw([gpu], ram=64.0, os_name="Windows"))
    assert advice["tier"]["id"] == "amd-rocm"
    assert advice["tier"]["band"] == "24gb"
    assert advice["detected"]["backend"] == "rocm"
    assert advice["detected"]["backend_label"].startswith("ROCm（Windows")
    assert all(s["status"] == "degrade" for s in advice["scenarios"])
    assert any("Windows" in line and "ROCm" in line for line in advice["limits"])
    assert any("ROCm" in s["note"] or "Vulkan" in s["note"] for s in advice["scenarios"])
    linux = build_personal_recommendation(_hw([gpu], ram=64.0, os_name="Linux"))
    assert linux["tier"]["id"] == "amd-rocm"
    assert linux["detected"]["backend_label"] == "ROCm"
    assert linux["detected"]["active_backend"] == "rocm"
    # 非 CUDA 只给保守回退，不再声称所有场景都可直接运行；视频明确暂无方案。
    assert all(s["status"] in {"run", "degrade"} for s in linux["scenarios"])
    assert _scenario(linux, "video")["model"] == "暂无已适配的一键方案"


def test_intel_arc_requires_manual_backend() -> None:
    gpu = _gpu("Intel(R) Arc(TM) A770 Graphics", "intel", 16.0)
    advice = build_personal_recommendation(_hw([gpu], ram=32.0))
    assert advice["tier"]["id"] == "intel-arc"
    assert advice["tier"]["band"] == "16gb"
    assert advice["detected"]["backend"] == "vulkan"
    assert advice["detected"]["backend_label"].startswith("Vulkan / oneAPI")
    assert all(s["status"] == "degrade" for s in advice["scenarios"])
    assert any("Vulkan" in line or "oneAPI" in line for line in advice["limits"])


def test_apple_unified_memory_and_mps_toolchain_limits() -> None:
    gpu = _gpu("Apple M2 Pro", "apple", None, unified=True)
    advice = build_personal_recommendation(_hw([gpu], ram=32.0, os_name="macOS"))
    assert advice["tier"]["id"] == "apple-unified"
    assert advice["tier"]["band"] == "24gb"
    assert advice["detected"]["unified_memory"] is True
    assert advice["detected"]["backend"] == "mps"
    assert advice["vram_effective_gb"] == pytest.approx(21.4, abs=0.1)
    assert "统一内存" in advice["detected_line"]
    assert "约 21 GB 可用" in advice["detected_line"]
    assert "MPS" in advice["detected_line"]
    statuses = {s["id"]: s["status"] for s in advice["scenarios"]}
    assert statuses["text"] == "run"
    assert statuses["image"] == "degrade"
    assert statuses["video"] == "degrade"
    assert statuses["upscale"] == "degrade"
    assert statuses["3d"] == "degrade"
    for sid in ("image", "video", "upscale", "3d"):
        assert "MPS" in _scenario(advice, sid)["note"]
    assert any("统一内存" in line for line in advice["limits"])
    # A 128GB Mac still shares memory with the OS and keeps the MPS caveats.
    big = build_personal_recommendation(
        _hw([_gpu("Apple M4 Max", "apple", None, unified=True)], ram=128.0, os_name="macOS")
    )
    assert big["tier"]["id"] == "apple-unified"
    assert big["tier"]["band"] == "96gb"
    assert _scenario(big, "image")["status"] == "degrade"
    assert big["vram_effective_gb"] == pytest.approx(88.6, abs=0.1)


def test_unknown_gpu_safe_fallback_by_vram() -> None:
    unknown_nv = _gpu("NVIDIA GeForce RTX 9999 Ti", "nvidia", 8.0)
    advice = build_personal_recommendation(_hw([unknown_nv], ram=32.0))
    assert advice["tier"]["id"] == "unknown-gpu"
    assert advice["tier"]["band"] == "8gb"
    assert advice["detected"]["unknown_gpu"] is True
    assert "未知" in advice["tier"]["label"] or "未收录" in advice["tier"]["label"]
    assert _scenario(advice, "image")["status"] == "degrade"
    assert _scenario(advice, "video")["status"] == "degrade"
    assert _scenario(advice, "3d")["status"] == "degrade"
    assert any("未收录" in s["note"] for s in advice["scenarios"])
    assert any("型号" in line or "回退" in line for line in advice["limits"]) or any(
        "未收录" in s["note"] for s in advice["scenarios"]
    )
    # Completely unknown vendor + 8GB still produces a safe, explicit plan.
    other = build_personal_recommendation(_hw([_gpu("Mystery Graphics", "other", 8.0)], ram=16.0))
    assert other["detected"]["unknown_gpu"] is True
    assert other["tier"]["id"] == "unknown-gpu"
    assert _scenario(other, "video")["status"] in {"degrade", "avoid"}
    assert _scenario(other, "image")["status"] in {"degrade", "avoid"}


def test_multi_gpu_does_not_merge_vram_and_explains_igpu() -> None:
    rtx4090 = _gpu("NVIDIA GeForce RTX 4090", "nvidia", 24.0, vram_free=22.0)
    rtx4060 = _gpu("NVIDIA GeForce RTX 4060", "nvidia", 8.0, vram_free=7.0)
    dual = build_personal_recommendation(_hw([rtx4090, rtx4060], ram=64.0))
    assert dual["detected"]["gpu_count"] == 2
    assert dual["vram_effective_gb"] == 24.0
    assert dual["detected"]["multi_gpu"]["total_vram_gb"] == 32.0
    assert dual["detected"]["multi_gpu"]["single_gpu_max_vram_gb"] == 24.0
    assert dual["tier"]["id"] != "32gb"
    assert "不默认合并显存" in dual["multi_gpu_note"]
    assert any("不合并显存" in line for line in dual["limits"])
    assert dual["tier"]["id"] == "24gb"

    igpu = _gpu("AMD Radeon(TM) Graphics", "amd", None, integrated=True)
    with_igpu = build_personal_recommendation(_hw([rtx4090, igpu], ram=64.0))
    assert with_igpu["detected"]["gpu_count"] == 2
    assert with_igpu["detected"]["has_igpu"] is True
    assert with_igpu["vram_effective_gb"] == 24.0
    assert with_igpu["tier"]["id"] == "24gb"
    assert any("核显不参与" in line for line in with_igpu["limits"])


def test_low_ram_free_vram_and_disk_safeguards() -> None:
    low_ram = build_personal_recommendation(_nvidia(24, ram=6.0))
    assert any("系统内存 6.0GB" in line for line in low_ram["limits"])
    assert _scenario(low_ram, "image")["status"] == "degrade"
    assert _scenario(low_ram, "video")["status"] == "degrade"
    assert _scenario(low_ram, "3d")["status"] == "degrade"

    tight = _hw([_gpu("NVIDIA GeForce RTX 4090", "nvidia", 24.0, vram_free=4.0)], ram=64.0)
    low_free = build_personal_recommendation(tight)
    assert low_free["detected"]["vram_free_gb"] == 4.0
    assert any("空闲" in line and "显存" in line for line in low_free["limits"])
    assert _scenario(low_free, "image")["status"] == "degrade"
    assert _scenario(low_free, "video")["status"] == "degrade"
    assert _scenario(low_free, "3d")["status"] == "degrade"
    assert low_free["score"] < build_personal_recommendation(_nvidia(24))["score"]

    low_disk = build_personal_recommendation(_nvidia(32, disk=40.0))
    video = _scenario(low_disk, "video")
    # 40GB free is below H3's install/workspace margin: fit falls back to Wan,
    # and still never pretends SSD streaming is active.
    assert video["model"] == "Wan 2.2 TI2V 5B"
    assert video["ssd_stream"] is False
    assert "SSD 流式" not in video["note"]
    assert any("40.0GB" in line or "40.0 GB" in line for line in low_disk["limits"])

    roomy = build_personal_recommendation(_nvidia(32, disk=120.0))
    video = _scenario(roomy, "video")
    assert video["model"] == "MiniMax H3 Ref2VA 33B NVFP4"
    assert video["ssd_stream"] is False
    assert "NVFP4" in video["quant"] and "tela" in video["quant"]
    assert "SSD 流式" not in video["note"]


def test_nvme_and_cpu_details_reflected() -> None:
    gpu = _gpu("NVIDIA GeForce RTX 4070 SUPER", "nvidia", 12.0, vram_free=11.0)
    advice = build_personal_recommendation(
        _hw([gpu], ram=32.0, cpu_cores=12, cpu_threads=24, cpu_model="AMD Ryzen 9 7900", is_nvme=True)
    )
    assert advice["detected"]["cpu_model"] == "AMD Ryzen 9 7900"
    assert advice["detected"]["cpu_physical_cores"] == 12
    assert advice["detected"]["cpu_logical_cores"] == 24
    assert advice["detected"]["disk_is_nvme"] is True
    assert advice["detected"]["disk_free_gb"] == 300.0
    assert advice["detected"]["os"] == "Windows"
    assert "AMD Ryzen 9 7900" in advice["detected_line"]
    assert any("NVMe" in line for line in advice["limits"])
    hdd = build_personal_recommendation(_nvidia(12, is_nvme=False))
    assert hdd["detected"]["disk_is_nvme"] is False
    assert any("NVMe" in line for line in hdd["limits"])


def test_legacy_tier_mapping_and_onboarding_mapping() -> None:
    expectations = {
        4: "easy",
        6: "easy",
        8: "balanced",
        12: "balanced",
        16: "hard",
        24: "extreme",
        48: "extreme",
        96: "extreme",
    }
    for vram, legacy in expectations.items():
        advice = build_personal_recommendation(_nvidia(vram))
        assert advice["legacy_tier"] == legacy
        assert advice["tier"]["legacy_tier"] == legacy

    def mapping(advice: dict[str, Any]) -> str:
        return onboarding_tier_from_advice(advice)["id"]

    assert (
        mapping(
            build_personal_recommendation(
                _hw([_gpu("Intel Iris Xe Graphics", "intel", None, integrated=True)], ram=16.0)
            )
        )
        == "light"
    )
    assert mapping(build_personal_recommendation(_nvidia(8))) == "balanced"
    assert mapping(build_personal_recommendation(_nvidia(16))) == "high"
    assert mapping(build_personal_recommendation(_nvidia(24))) == "max"
    assert mapping(build_personal_recommendation(_nvidia(48))) == "max"
    mapped = onboarding_tier_from_advice(build_personal_recommendation(_nvidia(24)))
    assert mapped["name"]
    assert "检测到" in mapped["reason"]
    assert "首选" in mapped["reason"]


def test_attach_personalized_does_not_mutate_input() -> None:
    hardware = _nvidia(16)
    assert "personalized" not in hardware
    attached = attach_personalized(hardware)
    assert "personalized" not in hardware
    assert attached["personalized"]["tier"]["id"] == "16gb"
    assert attached["personalized"]["primary"]["status"] == "run"


def test_band_tiers_have_distinct_scenario_models_and_alternatives() -> None:
    eight = build_personal_recommendation(_nvidia(8))
    twenty_four = build_personal_recommendation(_nvidia(24))
    forty_eight = build_personal_recommendation(_nvidia(48))
    # Alternatives are present and vary by hardware rather than a single static template.
    eight_alt = " ".join(a["detail"] for a in eight["alternatives"])
    large_alt = " ".join(a["detail"] for a in forty_eight["alternatives"])
    assert eight_alt != large_alt
    assert len(eight["alternatives"]) >= 4
    assert len(twenty_four["alternatives"]) >= 4
    # 24GB+ should never tell the user to drop to 4B/9B as the primary.
    assert "4B" not in twenty_four["primary"]["model"]
    assert "4B" not in forty_eight["primary"]["model"]
    # Every capacity band has at least one executable text plan.
    for vram in (4, 6, 8, 12, 16, 24, 32, 48, 96):
        advice = build_personal_recommendation(_nvidia(vram))
        assert _scenario(advice, "text")["status"] in {"run", "degrade"}
        assert advice["primary"]["model"]
