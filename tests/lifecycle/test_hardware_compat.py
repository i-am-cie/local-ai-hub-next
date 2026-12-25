"""Lifecycle hardware-detector and recommender compatibility regressions.

Subprocesses are mocked; no real GPU / nvidia-smi / model download is touched.
Covers NVIDIA normal, missing/too-old driver, AMD discrete, integrated GPU,
registry VRAM fallback, missing psutil, timeouts/garbled output and the
supported / degraded / unsupported compatibility levels.
"""

from __future__ import annotations

import json
import subprocess

from local_ai_hub.lifecycle.core import hardware as hw_mod
from local_ai_hub.lifecycle.core.hardware import HardwareDetector
from local_ai_hub.lifecycle.core.recommender import Recommender
from local_ai_hub.recommendation_strategy import compatibility_for_fit

from .conftest import make_hardware


def _probe_cpu_memory_disks(monkeypatch, detector: HardwareDetector) -> None:
    monkeypatch.setattr(detector, "_detect_cpu", lambda: {"model": "Test CPU", "logical_cores": 16})
    monkeypatch.setattr(
        detector,
        "_detect_memory",
        lambda: {"total_gb": 15.72, "available_gb": 8.0, "used_percent": 49.0},
    )
    monkeypatch.setattr(detector, "_detect_disks", lambda: [])


# --------------------------------------------------------------------------- #
# command robustness
# --------------------------------------------------------------------------- #
def test_run_command_swallows_timeout_and_garbled(monkeypatch) -> None:
    def raise_timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd="nvidia-smi", timeout=1)

    monkeypatch.setattr(hw_mod.subprocess, "run", raise_timeout)
    rc, out, err = hw_mod._run_command(["nvidia-smi"])
    assert rc == -1 and out == "" and "timeout" in err

    monkeypatch.setattr(hw_mod.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("denied")))
    rc, _, err = hw_mod._run_command(["nvidia-smi"])
    assert rc == -1 and "os error" in err


def test_powershell_returns_empty_on_nonzero_exit(monkeypatch) -> None:
    monkeypatch.setattr(hw_mod.shutil, "which", lambda name: "powershell")
    monkeypatch.setattr(hw_mod, "_run_command", lambda cmd, timeout=12.0: (1, "", "access denied"))
    assert hw_mod._run_powershell("Get-CimInstance Win32_VideoController") == ""


def test_decode_bytes_handles_legacy_codepage() -> None:
    assert hw_mod._decode_bytes("显卡".encode()) == "显卡"
    assert hw_mod._decode_bytes("显卡".encode("gbk")) == "显卡"
    assert hw_mod._decode_bytes(None) == ""


# --------------------------------------------------------------------------- #
# GPU detection shapes
# --------------------------------------------------------------------------- #
def test_nvidia_normal_snapshot_is_supported(monkeypatch) -> None:
    detector = HardwareDetector()
    _probe_cpu_memory_disks(monkeypatch, detector)

    def fake_run(cmd: list[str], timeout: float = 8.0):
        if "--query-gpu" in " ".join(cmd):
            return (
                0,
                "0, NVIDIA GeForce RTX 5060 Laptop GPU, 8151, 297, 7854, 616.92, 73, 49",
                "",
            )
        return 0, "| NVIDIA-SMI 616.92    CUDA Version: 12.9 |", ""

    monkeypatch.setattr(hw_mod.shutil, "which", lambda name: "nvidia-smi" if name == "nvidia-smi" else None)
    monkeypatch.setattr(hw_mod, "_run_command", fake_run)

    snap = detector.detect(refresh=True)
    acc = snap.accelerator
    assert acc["has_cuda"] is True
    assert acc["backend"] == "cuda"
    assert acc["compatibility"] == "supported"
    assert acc["compatibility_label"] == "CUDA 加速可用"
    assert acc["vram_total_gb"] == 8.0
    assert acc["nvidia_driver_broken"] is False


def test_nvidia_broken_driver_degrades_to_cpu(monkeypatch) -> None:
    detector = HardwareDetector()
    _probe_cpu_memory_disks(monkeypatch, detector)
    monkeypatch.setattr(hw_mod, "_nvidia_smi_path", lambda: None)
    payload = json.dumps(
        [
            {
                "Name": "NVIDIA GeForce RTX 3060",
                "MemoryBytes": 0,
                "MemorySource": "adapter_ram",
                "DriverVersion": "31.0.0",
            }
        ]
    )
    monkeypatch.setattr(hw_mod, "_run_command", lambda cmd, timeout=8.0: (0, payload, ""))

    snap = detector.detect(refresh=True)
    acc = snap.accelerator
    assert acc["has_cuda"] is False
    assert acc["nvidia_driver_broken"] is True
    assert acc["compatibility"] == "degraded"
    assert "驱动不可用或版本过低" in acc["why"][0]


def test_amd_discrete_on_windows_is_cpu_degraded_not_rocm(monkeypatch) -> None:
    detector = HardwareDetector()
    _probe_cpu_memory_disks(monkeypatch, detector)
    monkeypatch.setattr(hw_mod, "_nvidia_smi_path", lambda: None)
    payload = json.dumps(
        [
            {
                "Name": "AMD Radeon RX 7900 XTX",
                "MemoryBytes": 16 * 1024**3,
                "MemorySource": "registry",
                "DriverVersion": "31.0.1",
            }
        ]
    )
    monkeypatch.setattr(hw_mod, "_run_command", lambda cmd, timeout=8.0: (0, payload, ""))

    snap = detector.detect(refresh=True)
    gpu = snap.gpus[0]
    assert gpu["vendor"] == "amd" and gpu["ai_capable"] is True
    assert gpu["vram_total_gb"] == 16.0
    acc = snap.accelerator
    assert acc["has_cuda"] is False
    assert acc["backend"] == "cpu"  # Windows: no ROCm one-click promised
    assert acc["compatibility"] == "degraded"
    assert "无 ROCm 一键链路" in acc["why"][0]


def test_integrated_gpu_shared_memory_is_not_ai_capable(monkeypatch) -> None:
    detector = HardwareDetector()
    _probe_cpu_memory_disks(monkeypatch, detector)
    monkeypatch.setattr(hw_mod, "_nvidia_smi_path", lambda: None)
    payload = json.dumps(
        [
            {
                "Name": "Intel(R) Iris(R) Xe Graphics",
                "MemoryBytes": 0,
                "MemorySource": "adapter_ram",
                "DriverVersion": "32.0.1",
            },
            {
                "Name": "AMD Radeon(TM) Graphics",
                "MemoryBytes": 0,
                "MemorySource": "adapter_ram",
                "DriverVersion": "31.0.0",
            },
        ]
    )
    monkeypatch.setattr(hw_mod, "_run_command", lambda cmd, timeout=8.0: (0, payload, ""))

    snap = detector.detect(refresh=True)
    assert len(snap.gpus) == 2
    for gpu in snap.gpus:
        assert gpu["integrated"] is True
        assert gpu["vram_total_gb"] is None
        assert gpu["memory_source"] == "shared_system_memory"
        assert gpu["ai_capable"] is False
    assert snap.accelerator["has_cuda"] is False
    assert snap.accelerator["compatibility"] == "degraded"


def test_registry_vram_wins_over_wrapped_adapter_ram(monkeypatch) -> None:
    detector = HardwareDetector()
    _probe_cpu_memory_disks(monkeypatch, detector)
    monkeypatch.setattr(hw_mod, "_nvidia_smi_path", lambda: None)
    payload = json.dumps(
        [
            {"Name": "AMD Radeon RX 6800", "MemoryBytes": 4294967295, "MemorySource": "adapter_ram"},
            {"Name": "AMD Radeon RX 7800 XT", "MemoryBytes": 16 * 1024**3, "MemorySource": "registry"},
        ]
    )
    monkeypatch.setattr(hw_mod, "_run_command", lambda cmd, timeout=8.0: (0, payload, ""))

    snap = detector.detect(refresh=True)
    wrapped, registry = snap.gpus
    assert wrapped["vram_total_gb"] is None and wrapped["memory_source"] == "adapter_ram_capped"
    assert registry["vram_total_gb"] == 16.0 and registry["memory_source"] == "registry"


def test_probes_survive_missing_psutil(monkeypatch) -> None:
    monkeypatch.setattr(hw_mod, "psutil", None)
    detector = HardwareDetector()
    memory = detector._detect_memory()
    cpu = detector._detect_cpu()
    assert memory["total_gb"] >= 0.0
    assert memory["available_gb"] >= 0.0
    assert cpu["logical_cores"] >= 1


# --------------------------------------------------------------------------- #
# recommender compatibility levels
# --------------------------------------------------------------------------- #
def test_recommender_marks_supported_degraded_unsupported(catalog) -> None:
    rec = Recommender(catalog)
    qwen8 = catalog.require("qwen3-8b")
    sdxl = catalog.require("sdxl-base-1.0")

    ideal = rec.evaluate_model(qwen8, make_hardware(vram_gb=8.0, ram_gb=16.0), disk_free_gb=200.0)
    assert ideal["compatibility"] == "supported"
    assert ideal["compatibility_label"] == "可直接运行"
    assert ideal["degrade_note"] == ""

    cpu_hw = make_hardware(has_cuda=False, ram_gb=32.0)
    cpu_text = rec.evaluate_model(qwen8, cpu_hw, disk_free_gb=200.0)
    assert cpu_text["compatibility"] == "degraded"
    assert "CPU" in cpu_text["degrade_note"]

    cpu_image = rec.evaluate_model(sdxl, cpu_hw, disk_free_gb=200.0)
    assert cpu_image["compatibility"] == "unsupported"
    assert cpu_image["usable"] is False

    low = rec.evaluate_model(qwen8, make_hardware(vram_gb=4.0, ram_gb=8.0), disk_free_gb=200.0)
    assert low["compatibility"] == "unsupported"
    assert low["usable"] is False


def test_fit_map_and_plan_carry_compatibility(catalog, app_paths) -> None:
    rec = Recommender(catalog, app_paths)
    fit_map = rec.fit_map(make_hardware(), disk_free_gb=200.0)
    assert len(fit_map) == 47
    for entry in fit_map.values():
        assert entry["compatibility"] in {"supported", "degraded", "unsupported"}
        assert "degrade_note" in entry

    plan = rec.build_plan(make_hardware(has_cuda=False, ram_gb=32.0), toolchain=[], persist=False)
    # Plan stays JSON-serialisable and additive fields do not break the schema.
    import json

    json.dumps(plan, ensure_ascii=False)
    for category in plan["categories"]:
        for entry in [category["primary"], *category["alternatives"], *category["nearest_infeasible"]]:
            if entry is not None:
                assert entry["compatibility"] in {"supported", "degraded", "unsupported"}


def test_strategy_compatibility_map() -> None:
    assert compatibility_for_fit({"fit": "ideal"}) == "supported"
    assert compatibility_for_fit({"fit": "good"}) == "supported"
    assert compatibility_for_fit({"fit": "tight"}) == "degraded"
    assert compatibility_for_fit({"fit": "insufficient"}) == "unsupported"
    assert compatibility_for_fit(None) == "unsupported"
