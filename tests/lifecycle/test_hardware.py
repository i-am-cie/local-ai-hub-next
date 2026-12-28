from __future__ import annotations

import pytest

from local_ai_hub.lifecycle.core import hardware as hw_mod
from local_ai_hub.lifecycle.core.hardware import HardwareDetector, pick_data_disk


def test_to_float_handles_na_values():
    assert hw_mod._to_float("1024") == 1024.0
    assert hw_mod._to_float("[N/A]") is None
    assert hw_mod._to_float("Not Supported") is None
    assert hw_mod._to_float(None) is None


@pytest.mark.parametrize(
    "vram,ram,cuda,expected",
    [
        (0, 16, False, "cpu-only"),
        (3.5, 8, True, "cpu-only"),
        (4, 16, True, "entry"),
        (8, 16, True, "mainstream"),
        (12, 32, True, "mainstream"),
        (16, 32, True, "high"),
        (24, 64, True, "flagship"),
        (32, 64, True, "ultra"),
        (48, 128, True, "ultra"),
    ],
)
def test_classify_tier(vram, ram, cuda, expected):
    assert HardwareDetector._classify_tier(vram, ram, cuda) == expected


def test_detect_builds_snapshot_from_probes(monkeypatch):
    detector = HardwareDetector(ttl_seconds=60)
    monkeypatch.setattr(detector, "_detect_cpu", lambda: {"model": "Intel i7", "logical_cores": 16})
    monkeypatch.setattr(detector, "_detect_memory", lambda: {"total_gb": 15.72, "available_gb": 8.0, "used_percent": 49.0})
    monkeypatch.setattr(
        detector,
        "_detect_disks",
        lambda: [
            {"mount": "D:\\", "free_gb": 18.0, "total_gb": 900.0},
            {"mount": "F:\\", "free_gb": 240.0, "total_gb": 1000.0},
        ],
    )
    monkeypatch.setattr(
        detector,
        "_detect_gpus",
        lambda: (
            [
                {
                    "index": 0,
                    "name": "NVIDIA GeForce RTX 5060 Laptop GPU",
                    "vendor": "nvidia",
                    "vram_total_gb": 8.0,
                    "vram_free_gb": 0.3,
                    "vram_used_gb": 7.7,
                    "driver_version": "616.92",
                    "temperature_c": 73.0,
                    "utilization_percent": 49.0,
                    "source": "nvidia-smi",
                    "ai_capable": True,
                }
            ],
            None,
            "616.92",
        ),
    )

    snap = detector.detect(refresh=True)
    assert snap.tier == "mainstream"
    assert snap.accelerator["has_cuda"] is True
    assert snap.accelerator["vram_total_gb"] == 8.0
    assert snap.accelerator["vram_utilization_percent"] == pytest.approx(96.25, abs=0.1)
    assert snap.max_model_params_b_q4 > 5
    assert "RTX 5060" in snap.summary
    assert any("显存仅剩" in hint for hint in snap.recommendations_hint)

    # TTL cache returns the same object without re-probing.
    monkeypatch.setattr(detector, "_collect", lambda: (_ for _ in ()).throw(AssertionError("should use cache")))
    assert detector.detect() is snap

    # Round-trip serialization.
    restored = hw_mod.HardwareSnapshot.from_dict(snap.to_dict())
    assert restored.to_dict() == snap.to_dict()


def test_nvidia_parsing_normalizes_laptop_vram(monkeypatch):
    detector = HardwareDetector()
    calls = []

    def fake_run(cmd, timeout=8.0):
        calls.append(cmd)
        if any("--query-gpu" in str(arg) for arg in cmd):
            return (
                0,
                "0, NVIDIA GeForce RTX 5060 Laptop GPU, 8151, 297, 7854, 616.92, 73, 49",
                "",
            )
        return (0, "| NVIDIA-SMI 616.92    Driver Version: 616.92    CUDA UMD Version: N/A |", "")

    monkeypatch.setattr(hw_mod.shutil, "which", lambda name: "nvidia-smi" if name == "nvidia-smi" else None)
    monkeypatch.setattr(hw_mod, "_run_command", fake_run)
    gpus, cuda, driver = detector._detect_nvidia()
    assert len(gpus) == 1
    gpu = gpus[0]
    assert gpu["name"] == "NVIDIA GeForce RTX 5060 Laptop GPU"
    assert gpu["vram_total_gb"] == 8.0  # 8151 MiB snapped to the 8 GB class
    assert gpu["vram_free_gb"] == pytest.approx(0.29, abs=0.01)
    assert gpu["driver_version"] == "616.92"
    assert cuda is None  # "N/A" is not reported as a version
    assert driver == "616.92"


def test_pick_data_disk_longest_prefix():
    disks = [
        {"mount": "C:\\", "free_gb": 80.0},
        {"mount": "D:\\", "free_gb": 18.0},
        {"mount": "D:\\data", "free_gb": 10.0},
    ]
    assert pick_data_disk(disks, "D:\\data\\models")["mount"] == "D:\\data"
    assert pick_data_disk(disks, "D:\\other\\x")["mount"] == "D:\\"
    assert pick_data_disk(disks, "E:\\x")["mount"] == "C:\\"
    assert pick_data_disk([], "D:\\x") is None