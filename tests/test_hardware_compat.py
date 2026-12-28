"""Compatibility regression tests for Windows 10/11 home-machine probes.

Every subprocess is mocked or replaced by a constructed snapshot: these tests
must not depend on a real GPU, real nvidia-smi, or the current user's account
path.  They cover CPU-only / NVIDIA / AMD / integrated-GPU shapes, missing
psutil, command timeouts, garbled output and non-ASCII usernames/paths.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import local_ai_hub.hardware as hw


# --------------------------------------------------------------------------- #
# decoding / command robustness
# --------------------------------------------------------------------------- #
def test_decode_bytes_utf8_gbk_and_empty() -> None:
    assert hw._decode_bytes("中文显卡".encode()) == "中文显卡"
    # cp936/GBK encoded bytes decode even when the console codepage is legacy.
    assert hw._decode_bytes("中文显卡".encode("gbk")) == "中文显卡"
    assert hw._decode_bytes(None) == ""
    assert hw._decode_bytes(b"") == ""


def test_run_catches_timeout_not_found_and_oserror(monkeypatch) -> None:
    def raise_timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd="nvidia-smi", timeout=1)

    monkeypatch.setattr(hw.subprocess, "run", raise_timeout)
    rc, out, err = hw._run(["nvidia-smi"])
    assert rc == -1 and out == "" and "timeout" in err

    monkeypatch.setattr(hw.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("x")))
    rc, out, err = hw._run(["nvidia-smi"])
    assert rc == -1 and "not found" in err

    monkeypatch.setattr(hw.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("access denied")))
    rc, out, err = hw._run(["nvidia-smi"])
    assert rc == -1 and "os error" in err


def test_nvidia_smi_path_falls_back_when_absent(monkeypatch) -> None:
    monkeypatch.setattr(hw.shutil, "which", lambda name: None)
    # Simulate a CPU-only / AMD machine where no known driver folder ships the
    # exe: every existence check misses and the probe resolves to None without
    # raising on missing system folders.
    monkeypatch.setattr(hw.Path, "is_file", lambda self: False)
    assert hw._nvidia_smi_path() is None

    candidates = [str(c) for c in hw._nvidia_smi_candidates()]
    assert any("System32" in c for c in candidates)
    assert any("NVSMI" in c for c in candidates)


def test_nvidia_smi_path_prefers_path_hit(monkeypatch, tmp_path: Path) -> None:
    exe = tmp_path / "nvidia-smi.exe"
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(hw.shutil, "which", lambda name: str(exe))
    assert hw._nvidia_smi_path() == str(exe)


# --------------------------------------------------------------------------- #
# Windows adapter enumeration (mocked CIM/PowerShell snapshot)
# --------------------------------------------------------------------------- #
def _windows_env(monkeypatch) -> None:
    monkeypatch.setattr(hw, "_is_windows", lambda: True)
    monkeypatch.setattr(hw.sys, "platform", "win32")


def test_other_gpu_classifies_amd_discrete_intel_igpu_and_broken_nvidia(monkeypatch) -> None:
    _windows_env(monkeypatch)
    payload = json.dumps(
        [
            {
                "Name": "AMD Radeon RX 7900 XTX",
                "MemoryBytes": 16 * 1024**3,
                "MemorySource": "registry",
                "DriverVersion": "31.0.1",
            },
            {
                "Name": "Intel(R) Iris(R) Xe Graphics",
                "MemoryBytes": 0,
                "MemorySource": "adapter_ram",
                "DriverVersion": "32.0.1",
            },
            {
                "Name": "NVIDIA GeForce RTX 3060",
                "MemoryBytes": 0,
                "MemorySource": "adapter_ram",
                "DriverVersion": "31.0.0",
            },
        ]
    )
    monkeypatch.setattr(hw.shutil, "which", lambda name: "powershell")
    monkeypatch.setattr(hw, "_run", lambda cmd, timeout=0.0: (0, payload, ""))

    gpus = hw._detect_other_gpus()
    assert [g["vendor"] for g in gpus] == ["amd", "intel", "nvidia"]

    amd, intel, nvidia = gpus
    # Discrete AMD keeps its reported VRAM.
    assert amd["vram_total_gb"] == 16.0 and amd["memory_source"] == "registry"
    # Integrated Intel shares system RAM; that pool is NOT counted as VRAM.
    assert intel["integrated"] is True and intel["vram_total_gb"] is None
    assert intel["memory_source"] == "shared_system_memory"
    # NVIDIA reaching CIM but with no usable memory reading is treated as a
    # broken/missing driver, not a CUDA-ready card.
    assert nvidia["vram_total_gb"] is None and nvidia["memory_source"] == "adapter_ram_empty"


def test_other_gpu_adapter_ram_wrap_and_zero_boundaries(monkeypatch) -> None:
    _windows_env(monkeypatch)
    payload = json.dumps(
        [
            # 32-bit AdapterRAM wrapped past 4 GB: untrustworthy -> None.
            {"Name": "AMD Radeon RX 6800", "MemoryBytes": 4294967295, "MemorySource": "adapter_ram"},
            # Empty/zero memory reading.
            {"Name": "Microsoft Basic Render Driver", "MemoryBytes": 0, "MemorySource": "adapter_ram"},
        ]
    )
    monkeypatch.setattr(hw.shutil, "which", lambda name: "powershell")
    monkeypatch.setattr(hw, "_run", lambda cmd, timeout=0.0: (0, payload, ""))
    gpus = hw._detect_other_gpus()
    assert gpus[0]["vram_total_gb"] is None and gpus[0]["memory_source"] == "adapter_ram_capped"
    assert gpus[1]["vram_total_gb"] is None


def test_other_gpu_degrades_on_garbled_missing_powershell(monkeypatch) -> None:
    _windows_env(monkeypatch)
    monkeypatch.setattr(hw.shutil, "which", lambda name: None)
    assert hw._detect_other_gpus() == []

    monkeypatch.setattr(hw.shutil, "which", lambda name: "powershell")
    monkeypatch.setattr(hw, "_run", lambda cmd, timeout=0.0: (0, "not-json{{{", ""))
    assert hw._detect_other_gpus() == []

    monkeypatch.setattr(hw, "_run", lambda cmd, timeout=0.0: (1, "", "access denied"))
    assert hw._detect_other_gpus() == []


# --------------------------------------------------------------------------- #
# Snapshot-level compatibility classification
# --------------------------------------------------------------------------- #
def _base_probes(monkeypatch, other_gpus: list[dict], nvidia=None) -> None:
    monkeypatch.setattr(hw, "_detect_cpu", lambda: {"model": "Test CPU", "physical_cores": 4, "logical_cores": 8})
    monkeypatch.setattr(
        hw,
        "_detect_memory",
        lambda: {"total_gb": 16.0, "available_gb": 8.0, "used_percent": 50.0},
    )
    monkeypatch.setattr(hw, "_detect_disks", lambda: [{"mount": "C:\\", "free_gb": 100.0}])
    monkeypatch.setattr(hw, "_detect_nvidia", lambda: nvidia or ([], None))
    monkeypatch.setattr(hw, "_detect_other_gpus", lambda: other_gpus)


def test_cpu_only_snapshot_is_degraded_cpu_route(monkeypatch) -> None:
    _base_probes(monkeypatch, [])
    snap = hw.detect_hardware()
    acc = snap["accelerator"]
    assert acc["has_cuda"] is False
    assert acc["backend"] == "cpu"
    assert acc["compatibility"] == "degraded"
    assert acc["compatibility_label"] == "纯 CPU · 可降级运行"
    assert acc["nvidia_driver_broken"] is False
    assert snap["profile"]["label"] == "CPU 级"
    assert acc["why"] and "CPU" in acc["why"][0]


def test_amd_windows_snapshot_does_not_promise_rocm(monkeypatch) -> None:
    amd = {"index": 0, "name": "AMD Radeon RX 7900 XTX", "vendor": "amd", "vram_total_gb": 16.0}
    _base_probes(monkeypatch, [amd])
    snap = hw.detect_hardware()
    acc = snap["accelerator"]
    assert acc["has_cuda"] is False
    # The deploy route stays CPU on Windows; the rocm string may remain only
    # as a per-GPU detected vendor tag, never as a recommended one-click route.
    assert acc["backend"] == "cpu"
    assert acc["compatibility"] == "degraded"
    assert "不提供 ROCm/XPU 一键部署" in acc["note"]


def test_integrated_gpu_shared_memory_is_not_discrete_vram(monkeypatch) -> None:
    igpu = {
        "index": 0,
        "name": "AMD Radeon(TM) Graphics",
        "vendor": "amd",
        "vram_total_gb": None,
        "integrated": True,
        "unified_memory": True,
        "memory_source": "shared_system_memory",
    }
    _base_probes(monkeypatch, [igpu])
    snap = hw.detect_hardware()
    acc = snap["accelerator"]
    assert acc["vram_total_gb"] == 0.0
    assert acc["has_cuda"] is False
    assert acc["compatibility"] == "degraded"


def test_broken_nvidia_driver_is_flagged_degraded(monkeypatch) -> None:
    broken = {"index": 0, "name": "NVIDIA GeForce RTX 3060", "vendor": "nvidia", "vram_total_gb": None}
    _base_probes(monkeypatch, [broken])
    snap = hw.detect_hardware()
    acc = snap["accelerator"]
    assert acc["has_cuda"] is False
    assert acc["nvidia_driver_broken"] is True
    assert acc["compatibility"] == "degraded"
    assert "驱动不可用或版本过低" in acc["note"]


def test_nvidia_supported_snapshot_keeps_legacy_fields(monkeypatch) -> None:
    card = {
        "index": 0,
        "name": "NVIDIA GeForce RTX 5060 Laptop GPU",
        "vendor": "nvidia",
        "vram_total_gb": 8.0,
        "vram_free_gb": 6.0,
        "driver_version": "616.92",
    }
    _base_probes(monkeypatch, [], nvidia=([card], "12.9"))
    snap = hw.detect_hardware()
    acc = snap["accelerator"]
    # Legacy consumers keep reading these unchanged keys.
    assert acc["has_cuda"] is True and acc["cuda_supported"] is True
    assert acc["backend"] == "cuda" and acc["cuda_version"] == "12.9"
    assert acc["compatibility"] == "supported"
    assert "8GB" in snap["profile"]["label"]


# --------------------------------------------------------------------------- #
# psutil missing + non-ASCII environment
# --------------------------------------------------------------------------- #
def test_cpu_probe_survives_missing_psutil(monkeypatch) -> None:
    monkeypatch.setattr(hw, "psutil", None)
    monkeypatch.setattr(hw, "_is_windows", lambda: True)
    monkeypatch.setattr(hw.sys, "platform", "win32")
    monkeypatch.setattr(hw.platform, "processor", lambda: "Test CPU")
    cpu = hw._detect_cpu()
    # psutil is absent: physical count falls back to None, logical cores come
    # from the stdlib fallback; the CPU name may come from the registry.
    assert cpu["model"].strip()
    assert cpu["physical_cores"] is None
    assert cpu["logical_cores"] >= 1


def test_snapshot_tolerates_non_ascii_username_and_path(monkeypatch, tmp_path: Path) -> None:
    _base_probes(monkeypatch, [])
    weird_home = tmp_path / "测试用户 目录"
    weird_home.mkdir(parents=True)
    monkeypatch.setenv("USERNAME", "测试用户")
    monkeypatch.setenv("USERPROFILE", str(weird_home))
    monkeypatch.setattr(hw.Path, "home", classmethod(lambda cls: cls(str(weird_home))))
    # Must not raise on non-ASCII / space-laden environment values.
    snap = hw.detect_hardware()
    assert snap["accelerator"]["backend"] == "cpu"
