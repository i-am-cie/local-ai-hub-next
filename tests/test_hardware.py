"""nvidia-smi parsing, disk ownership and environment helpers."""

from __future__ import annotations

from pathlib import Path

import local_ai_hub.hardware as hw
from local_ai_hub.hardware import _disk_for_path, disk_usage_for_path, gpu_vendor, parse_nvidia_smi_q

# Captured shape of nvidia-smi -q on a 616.x driver: the header carries the
# driver annotation, CUDA reports "Not Found" on consumer cards, and the
# utilization key is uppercase "GPU".
NEW_FORMAT_OUTPUT = (
    "NVIDIA-SMI 616.92                 Driver Version: 616.92 "
    "[Deprecated; use nvidia-smi --query-gpu=driver_version]   CUDA Version: Not Found\n"
    "+-----------------------------------------------------------------------------------------+\n"
    "| NVIDIA-SMI 616.92              Driver Version: 616.92 [Deprecated]     CUDA Version: Not Found |\n"
    "|-----------------------------------------+------------------------+----------------------+\n"
    "| GPU  Name                 Persistence-M | Bus-Id          Disp.A | Volatile Uncorr. ECC |\n"
    "| Fan  Temp   Perf          Pwr:Usage/Cap |           Memory-Usage | GPU-Util  Compute M. |\n"
    "|=========================================+========================+======================|\n"
    "|   0  NVIDIA GeForce RTX 5060 Laptop GPU   Off |   00000000:01:00.0 Off |                  N/A |\n"
    "+-----------------------------------------+------------------------+----------------------+\n"
    "\n"
    "GPU 00000000:01:00.0\n"
    "    Product Name                          : NVIDIA GeForce RTX 5060 Laptop GPU\n"
    "    FB Memory Usage\n"
    "        Total                             : 8151 MiB\n"
    "        Used                              : 1151 MiB\n"
    "        Free                              : 7000 MiB\n"
    "    Utilization\n"
    "        GPU                               : 14 %\n"
    "    GPU Current Temp                      : 55 C\n"
)


def test_parse_nvidia_smi_q_new_driver_format() -> None:
    gpus, cuda_version = parse_nvidia_smi_q(NEW_FORMAT_OUTPUT)
    assert cuda_version == "13.x"  # "Not Found" falls back to driver family (>=580 -> CUDA 13.x)
    assert len(gpus) == 1
    gpu = gpus[0]
    assert gpu["name"] == "NVIDIA GeForce RTX 5060 Laptop GPU"
    assert gpu["vram_total_gb"] == 8.0
    assert gpu["vram_free_gb"] == round(7000 / 1024.0, 2)
    assert gpu["driver_version"] == "616.92"
    assert gpu["temperature_c"] == 55.0
    assert gpu["utilization_percent"] == 14.0


def test_parse_nvidia_smi_q_extracts_cuda_and_metrics() -> None:
    output = """NVIDIA-SMI 572.83                 Driver Version: 572.83       CUDA Version: 12.9
+-----------------------------------------------------------------------------+
| GPU  Name        Persistence-M | Bus-Id        Disp.A | Volatile Uncorr. ECC |
|   0  NVIDIA GeForce RTX 5060 Laptop GPU   Off |   00000000:01:00.0 Off |                  N/A |
+-----------------------------------------------------------------------------+
GPU 00000000:01:00.0
    Product Name                          : NVIDIA GeForce RTX 5060 Laptop GPU
    Driver Version                        : 572.83
    FB Memory Usage
        Total                             : 8151 MiB
        Used                              : 1151 MiB
        Free                              : 7000 MiB
    Utilization
        Gpu                               : 12 %
    GPU Current Temp                      : 55 C
"""
    gpus, cuda_version = parse_nvidia_smi_q(output)
    assert cuda_version == "12.9"
    assert len(gpus) == 1
    gpu = gpus[0]
    assert gpu["name"] == "NVIDIA GeForce RTX 5060 Laptop GPU"
    assert gpu["vram_total_gb"] == 8.0
    assert gpu["vram_free_gb"] == round(7000 / 1024.0, 2)
    assert gpu["vram_used_gb"] == round(1151 / 1024.0, 2)
    assert gpu["driver_version"] == "572.83"
    assert gpu["temperature_c"] == 55.0
    assert gpu["utilization_percent"] == 12.0


def test_parse_nvidia_smi_q_handles_empty_output() -> None:
    assert parse_nvidia_smi_q("") == ([], None)


def test_detect_nvidia_falls_back_to_csv_query(monkeypatch) -> None:
    util_line = "    Utilization\n        GPU                               : 14 %\n"
    block_without_util = NEW_FORMAT_OUTPUT.replace(util_line, "")
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], timeout: float = 0.0) -> tuple[int, str, str]:
        calls.append(cmd)
        if "-q" in cmd:
            return 0, block_without_util, ""
        return 0, "616.92, 21", ""

    monkeypatch.setattr(hw, "_nvidia_smi_path", lambda: "nvidia-smi")
    monkeypatch.setattr(hw, "_run", fake_run)
    gpus, cuda_version = hw._detect_nvidia()
    assert cuda_version == "13.x"
    assert gpus[0]["utilization_percent"] == 21.0
    assert gpus[0]["driver_version"] == "616.92"
    assert any("--query-gpu=driver_version,utilization.gpu" in " ".join(c) for c in calls)


def test_parse_nvidia_smi_q_reads_umd_version_when_legacy_field_missing() -> None:
    output = NEW_FORMAT_OUTPUT.replace(
        "CUDA Version: Not Found\n",
        "CUDA UMD Version: 13.1\n",
        1,
    )
    gpus, cuda_version = parse_nvidia_smi_q(output)
    assert len(gpus) == 1
    assert cuda_version == "13.1"


def test_cuda_fallback_maps_driver_families() -> None:
    assert hw._cuda_from_driver("572.83") == "12.x"
    assert hw._cuda_from_driver("550.54") == "12.x"
    assert hw._cuda_from_driver("470.82") == "11.x"
    assert hw._cuda_from_driver("616.92") == "13.x"
    assert hw._cuda_from_driver("390.1") is None
    assert hw._cuda_from_driver(None) is None
    assert hw._cuda_from_driver("unknown") is None


def test_detect_nvidia_without_command_returns_empty(monkeypatch) -> None:
    monkeypatch.setattr(hw.shutil, "which", lambda name: None)
    monkeypatch.setattr(hw, "_is_windows", lambda: False)
    assert hw._detect_nvidia() == ([], None)


def test_disk_for_path_matches_the_model_drive() -> None:
    disks = [
        {"mount": "F:\\", "free_gb": 242.0},
        {"mount": "D:\\", "free_gb": 21.9},
    ]
    assert _disk_for_path("D:\\ComfyUI\\models\\diffusion_models", disks) == disks[1]
    assert _disk_for_path("F:\\models", disks) == disks[0]
    assert _disk_for_path("E:\\models", disks) is None


def test_disk_for_path_matches_linux_root_mount() -> None:
    disks = [
        {"mount": "/", "free_gb": 50.0},
        {"mount": "/mnt/models", "free_gb": 200.0},
    ]
    assert _disk_for_path("/home/user/models", disks) == disks[0]
    assert _disk_for_path("/mnt/models/qwen", disks) == disks[1]
    assert _disk_for_path("relative/path", disks) is None


def test_disk_usage_for_path_prefers_actual_volume(monkeypatch, tmp_path: Path) -> None:
    fake_disks = [
        {"mount": "D:\\", "free_gb": 21.9},
        {"mount": "F:\\", "free_gb": 242.0},
    ]
    missing = tmp_path / "not-created-yet"
    # On POSIX tmp_path lives on "/", so the live probe resolves to that mount
    # instead of the synthetic Windows drive list.
    info = disk_usage_for_path(missing, fake_disks)
    assert info is not None
    assert info["free_gb"] >= 0

    monkeypatch.setattr(hw.psutil, "disk_usage", None, raising=False)
    monkeypatch.setattr(hw.shutil, "disk_usage", None, raising=False)
    assert disk_usage_for_path("D:\\ComfyUI\\models", fake_disks) == fake_disks[0]


def test_gpu_vendor_keeps_amd_intel_apple() -> None:
    assert gpu_vendor("NVIDIA GeForce RTX 5060") == "nvidia"
    assert gpu_vendor("AMD Radeon RX 7900 XTX") == "amd"
    assert gpu_vendor("Intel(R) Arc(TM) A770") == "intel"
    assert gpu_vendor("Apple M3 Max") == "apple"
    assert gpu_vendor("Microsoft Basic Display Adapter") == "other"


def test_detect_environment_uses_supplied_accelerator(monkeypatch) -> None:
    calls = {"nvidia": 0}
    monkeypatch.setattr(hw, "_detect_nvidia", lambda: calls.__setitem__("nvidia", calls["nvidia"] + 1) or ([], None))
    env = hw.detect_environment(gpu={"has_cuda": True, "backend": "cuda", "vram_total_gb": 8.0})
    assert calls["nvidia"] == 0
    tools = {t["id"]: t for t in env["tools"]}
    assert tools["cuda"]["status"] == "ready"
    assert "python" in tools and "llama.cpp" in tools and "comfyui" in tools


def test_other_gpus_registry_and_capped_adapter_ram(monkeypatch) -> None:
    import json as _json

    monkeypatch.setattr(hw, "_is_windows", lambda: True)
    monkeypatch.setattr(hw.sys, "platform", "win32")
    monkeypatch.setattr(hw.shutil, "which", lambda name: "powershell" if name == "powershell" else None)
    payload = _json.dumps(
        [
            {
                "Name": "AMD Radeon RX 7900 XTX",
                "MemoryBytes": 16 * 1024**3,
                "MemorySource": "registry",
                "DriverVersion": "31.0.1",
            },
            {
                "Name": "Intel(R) Arc(TM) A770",
                "MemoryBytes": 8 * 1024**3,
                "MemorySource": "adapter_ram",
                "DriverVersion": "32.0.1",
            },
            {
                "Name": "Microsoft Basic Display Adapter",
                "MemoryBytes": 0,
                "MemorySource": "adapter_ram",
                "DriverVersion": "1",
            },
        ]
    )
    monkeypatch.setattr(hw, "_run", lambda cmd, timeout=0: (0, payload, ""))
    gpus = hw._detect_other_gpus()
    assert [g["vendor"] for g in gpus] == ["amd", "intel"]
    assert gpus[0]["vram_total_gb"] == 16.0 and gpus[0]["memory_source"] == "registry"
    assert gpus[1]["vram_total_gb"] is None and gpus[1]["memory_source"] == "adapter_ram_capped"

    # No PowerShell available -> no adapters.
    monkeypatch.setattr(hw.shutil, "which", lambda name: None)
    assert hw._detect_other_gpus() == []
    # Invalid JSON and command failure also degrade to an empty list.
    monkeypatch.setattr(hw.shutil, "which", lambda name: "powershell" if name == "powershell" else None)
    monkeypatch.setattr(hw, "_run", lambda cmd, timeout=0: (0, "not json", ""))
    assert hw._detect_other_gpus() == []
    monkeypatch.setattr(hw, "_run", lambda cmd, timeout=0: (1, "", "error"))
    assert hw._detect_other_gpus() == []


def test_detect_disks_dedupes_and_falls_back(monkeypatch) -> None:
    from types import SimpleNamespace

    usage = SimpleNamespace(total=100 * 1024**3, free=40 * 1024**3, used=60 * 1024**3, percent=60.0)
    parts = [
        SimpleNamespace(mountpoint="/", opts="rw", fstype="ext4"),
        SimpleNamespace(mountpoint="/", opts="rw", fstype="ext4"),
        SimpleNamespace(mountpoint="/broken", opts="rw", fstype="ext4"),
    ]
    monkeypatch.setattr(hw.psutil, "disk_partitions", lambda all=False: parts)

    def fake_usage(mount):
        if mount == "/broken":
            raise OSError("denied")
        return usage

    monkeypatch.setattr(hw.psutil, "disk_usage", fake_usage)
    disks = hw._detect_disks()
    assert len(disks) == 1 and disks[0]["mount"] == "/" and disks[0]["free_gb"] == 40.0

    # Empty partition list falls back to shutil.disk_usage on the filesystem root.
    monkeypatch.setattr(hw.psutil, "disk_partitions", lambda all=False: [])
    monkeypatch.setattr(hw.shutil, "disk_usage", lambda path: usage)
    fallback = hw._detect_disks()
    assert len(fallback) == 1 and fallback[0]["total_gb"] == 100.0


def test_find_comfyui_and_llama_cpp_overrides(tmp_path: Path, monkeypatch) -> None:
    comfy = tmp_path / "ComfyUI"
    (comfy / "ComfyUI").mkdir(parents=True)
    (comfy / "ComfyUI" / "main.py").write_text("", encoding="utf-8")
    assert hw._find_comfyui_roots({"comfyui_dir": str(comfy)}) == [(comfy / "ComfyUI").resolve()]

    direct = tmp_path / "direct_comfy"
    direct.mkdir()
    (direct / "main.py").write_text("", encoding="utf-8")
    assert hw._find_comfyui_roots({"comfyui_dir": str(direct)}) == [direct.resolve()]

    llama = tmp_path / "llama.cpp"
    llama.mkdir()
    (llama / "llama-server.exe").write_text("", encoding="utf-8")
    monkeypatch.setattr(hw.shutil, "which", lambda name: None)
    assert hw._find_llama_cpp({"llama_cpp_dir": str(llama)}) == llama.resolve()

    empty_home = tmp_path / "home"
    empty_home.mkdir()
    monkeypatch.setattr(hw.Path, "home", classmethod(lambda cls: cls(str(empty_home))))
    monkeypatch.setattr(hw, "_find_llama_cpp", lambda overrides=None: None)
    env = hw.detect_environment(gpu={"has_cuda": False}, overrides={"comfyui_dir": str(comfy)})
    tools = {t["id"]: t for t in env["tools"]}
    assert tools["comfyui"]["status"] == "ready"
    assert tools["comfyui"]["path"] == str((comfy / "ComfyUI").resolve())
    assert tools["llama.cpp"]["status"] == "missing"
    assert tools["cuda"]["status"] == "missing"


def test_detect_environment_tolerates_custom_nodes_iterdir_oserror(tmp_path: Path, monkeypatch) -> None:
    comfy = tmp_path / "ComfyUI"
    comfy.mkdir()
    (comfy / "main.py").write_text("", encoding="utf-8")
    (comfy / "custom_nodes").mkdir()
    original_iterdir = Path.iterdir

    def flaky_iterdir(self: Path):
        if self.name == "custom_nodes":
            raise PermissionError("access denied")
        return original_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", flaky_iterdir)
    monkeypatch.setattr(hw, "_find_llama_cpp", lambda overrides=None: None)
    env = hw.detect_environment(gpu={"has_cuda": False}, overrides={"comfyui_dir": str(comfy)})
    tools = {t["id"]: t for t in env["tools"]}
    assert tools["comfyui"]["status"] == "ready"
    assert tools["comfyui"]["custom_nodes"] == []


def test_detect_environment_ready_llama_and_binaries(tmp_path: Path, monkeypatch) -> None:
    llama = tmp_path / "llama"
    llama.mkdir()
    (llama / "llama-server").write_text("", encoding="utf-8")

    def fake_which(name):
        return f"/usr/bin/{name}"

    def fake_run(cmd, timeout=0):
        if "llama" in cmd[0]:
            return 0, "llama-server build 4321", ""
        return 0, "git version 2.43.0", ""

    monkeypatch.setattr(hw.shutil, "which", fake_which)
    monkeypatch.setattr(hw, "_run", fake_run)
    monkeypatch.setattr(hw, "_find_llama_cpp", lambda overrides=None: llama)
    monkeypatch.setattr(hw, "_find_comfyui_roots", lambda overrides=None: [])
    env = hw.detect_environment(gpu={"has_cuda": True, "cuda_version": "12.9"}, overrides={})
    tools = {t["id"]: t for t in env["tools"]}
    assert tools["git"]["status"] == "ready" and tools["git"]["version"] == "2.43.0"
    assert tools["llama.cpp"]["status"] == "ready"
    assert tools["llama.cpp"]["version"] == "4321"
    assert tools["comfyui"]["status"] == "missing"


def test_linux_gpu_detection_from_lspci(monkeypatch) -> None:
    import local_ai_hub.hardware as hw

    lspci = "\n".join(
        [
            "00:02.0 VGA compatible controller: Intel Corporation UHD Graphics",
            "03:00.0 VGA compatible controller: Advanced Micro Devices, Inc. [AMD/ATI] Navi 31",
            "04:00.0 Display controller: Microsoft Basic Display Adapter",
        ]
    )
    monkeypatch.setattr(hw.shutil, "which", lambda name: "/usr/bin/lspci")
    monkeypatch.setattr(hw, "_run", lambda cmd, timeout=3.0: (0, lspci, ""))
    gpus = hw._detect_linux_gpus()
    assert [(g["vendor"], g["source"]) for g in gpus] == [("intel", "lspci"), ("amd", "lspci")]


def test_linux_gpu_detection_from_drm_sysfs(tmp_path: Path, monkeypatch) -> None:
    import local_ai_hub.hardware as hw

    monkeypatch.setattr(hw.shutil, "which", lambda name: None)
    for idx, vendor_id in enumerate(("0x1002", "0x8086")):
        vendor = tmp_path / f"card{idx}" / "device" / "vendor"
        vendor.parent.mkdir(parents=True)
        vendor.write_text(vendor_id + "\n", encoding="utf-8")
    # card control nodes without a device directory are ignored.
    (tmp_path / "card9").mkdir()
    gpus = hw._detect_linux_gpus(tmp_path)
    assert [g["vendor"] for g in gpus] == ["amd", "intel"]
    assert all(g["source"] == "drm_sysfs" for g in gpus)


def test_detect_cpu_and_memory_linux_proc_fallbacks(monkeypatch) -> None:
    monkeypatch.setattr(hw, "psutil", None)
    monkeypatch.setattr(hw, "_is_windows", lambda: False)
    monkeypatch.setattr(hw.sys, "platform", "linux")
    monkeypatch.setattr(hw.platform, "processor", lambda: "")

    def fake_read_text(self: Path, *args, **kwargs) -> str:
        if self.name == "cpuinfo":
            return "processor\t: 0\nmodel name\t: AMD EPYC Test CPU\n"
        if self.name == "meminfo":
            return "MemTotal:       16777216 kB\nMemAvailable:    8388608 kB\n"
        raise AssertionError(self)

    monkeypatch.setattr(Path, "read_text", fake_read_text)
    try:
        cpu = hw._detect_cpu()
        mem = hw._detect_memory()
    finally:
        monkeypatch.undo()
    assert cpu["model"] == "AMD EPYC Test CPU"
    assert cpu["logical_cores"] >= 1
    assert mem["total_gb"] == 16.0
    assert mem["available_gb"] == 8.0
    assert mem["used_percent"] == 50.0


def test_detect_memory_windows_ctypes_fallback(monkeypatch) -> None:
    from types import SimpleNamespace

    class FakeStructure:
        pass

    class FakeKernel32:
        def GlobalMemoryStatusEx(self, ptr) -> int:
            stat = ptr.value
            stat.ullTotalPhys = 16 * 1024**3
            stat.ullAvailPhys = 8 * 1024**3
            return 1

    fake_ctypes = SimpleNamespace(
        Structure=FakeStructure,
        c_ulong=int,
        c_ulonglong=int,
        sizeof=lambda _obj: 1,
        byref=lambda obj: SimpleNamespace(value=obj),
        windll=SimpleNamespace(kernel32=FakeKernel32()),
    )
    monkeypatch.setattr(hw, "psutil", None)
    monkeypatch.setattr(hw, "_is_windows", lambda: True)
    monkeypatch.setattr(hw.sys, "platform", "win32")
    monkeypatch.setitem(hw.sys.modules, "ctypes", fake_ctypes)
    mem = hw._detect_memory()
    monkeypatch.undo()
    assert mem["total_gb"] == 16.0
    assert mem["available_gb"] == 8.0
    assert mem["used_percent"] == 50.0


def test_other_gpus_uses_linux_probe(monkeypatch) -> None:
    import local_ai_hub.hardware as hw

    monkeypatch.setattr(hw.sys, "platform", "linux")
    calls = []
    monkeypatch.setattr(hw, "_detect_linux_gpus", lambda: calls.append(1) or [{"name": "AMD", "vendor": "amd"}])
    monkeypatch.setattr(hw, "_is_windows", lambda: False)
    assert hw._detect_other_gpus()[0]["vendor"] == "amd"
    assert calls == [1]


def test_linux_drm_sysfs_reads_vram_and_falls_back_to_drm_gpus(tmp_path) -> None:
    drm = tmp_path / "drm"
    card0 = drm / "card0" / "device"
    card1 = drm / "card1" / "device"
    card0.mkdir(parents=True)
    card1.mkdir(parents=True)
    (card0 / "vendor").write_text("0x1002\n", encoding="utf-8")
    (card0 / "mem_info_vram_total").write_text(str(16 * 1024**3), encoding="utf-8")
    (card1 / "vendor").write_text("0x8086\n", encoding="utf-8")

    records = hw._read_linux_drm_records(drm)
    assert records == [
        {"vendor": "amd", "vram_total_gb": 16.0},
        {"vendor": "intel", "vram_total_gb": None},
    ]
    gpus = hw._detect_linux_gpus(drm_root=drm)
    assert [g["vendor"] for g in gpus] == ["amd", "intel"]
    assert gpus[0]["vram_total_gb"] == 16.0
    assert gpus[0]["memory_source"] == "drm_sysfs"
    assert gpus[1]["vram_total_gb"] is None
    assert gpus[1]["memory_source"] == "unknown"


def test_linux_lspci_gpus_merge_drm_vram(monkeypatch) -> None:
    import local_ai_hub.hardware as hw

    monkeypatch.setattr(
        hw.shutil,
        "which",
        lambda name: "/usr/bin/lspci" if name == "lspci" else None,
    )
    monkeypatch.setattr(
        hw,
        "_run",
        lambda cmd, timeout=3.0: (
            0,
            "01:00.0 VGA compatible controller: Advanced Micro Devices, Inc. [AMD/ATI] Navi 31",
            "",
        ),
    )
    monkeypatch.setattr(
        hw,
        "_read_linux_drm_records",
        lambda drm_root=None: [{"vendor": "amd", "vram_total_gb": 16.0}],
    )
    gpus = hw._detect_linux_gpus()
    assert len(gpus) == 1
    assert gpus[0]["vendor"] == "amd"
    assert gpus[0]["source"] == "lspci"
    assert gpus[0]["vram_total_gb"] == 16.0
    assert gpus[0]["memory_source"] == "drm_sysfs"


def test_darwin_cpu_memory_and_apple_silicon_gpu(monkeypatch) -> None:
    import json

    import local_ai_hub.hardware as hw

    monkeypatch.setattr(hw.sys, "platform", "darwin")
    monkeypatch.setattr(hw, "_is_windows", lambda: False)
    monkeypatch.setattr(hw.platform, "processor", lambda: "arm")
    monkeypatch.setattr(hw.platform, "machine", lambda: "arm64")
    state = {"brand": True, "display": "apple"}

    def fake_run(cmd, timeout=3.0):
        if cmd[:1] == ["sysctl"]:
            key = cmd[-1]
            if key == "machdep.cpu.brand_string":
                return (0, "Apple M3 Pro\n", "") if state["brand"] else (1, "", "")
            if key == "hw.model":
                return 0, "Mac15,3\n", ""
            if key == "hw.memsize":
                return 0, str(16 * 1024**3), ""
        if cmd[:1] == ["system_profiler"]:
            if state["display"] == "apple":
                payload = {
                    "SPDisplaysDataType": [
                        {"sppci_model": "Apple M3 Pro", "spdisplays_vendor": "Apple", "spdisplays_vram": "Shared"}
                    ]
                }
            else:
                payload = {
                    "SPDisplaysDataType": [
                        {
                            "sppci_model": "AMD Radeon Pro 5500M",
                            "spdisplays_vendor": "AMD",
                            "spdisplays_vram": "8 GB",
                        }
                    ]
                }
            return 0, json.dumps(payload), ""
        return 1, "", ""

    monkeypatch.setattr(hw, "_run", fake_run)
    cpu = hw._detect_cpu()
    assert cpu["model"] == "Apple M3 Pro"
    state["brand"] = False
    assert hw._detect_cpu()["model"] == "Mac15,3"

    monkeypatch.setattr(hw, "psutil", None)
    mem = hw._detect_memory()
    assert mem["total_gb"] == 16.0
    assert mem["available_gb"] == 16.0

    gpus = hw._detect_other_gpus()
    assert len(gpus) == 1
    apple = gpus[0]
    assert apple["vendor"] == "apple"
    assert apple["vram_total_gb"] is None
    assert apple["unified_memory"] is True
    assert apple["memory_source"] == "unified_memory"
    assert apple["source"] == "system_profiler"

    state["display"] = "amd"
    discrete = hw._detect_other_gpus()[0]
    assert discrete["vendor"] == "amd"
    assert discrete["vram_total_gb"] == 8.0
    assert discrete["unified_memory"] is False
    assert discrete["memory_source"] == "system_profiler"


def test_detect_hardware_profiles_and_backend_notes(monkeypatch) -> None:
    monkeypatch.setattr(hw, "_detect_cpu", lambda: {"model": "CPU", "physical_cores": 4, "logical_cores": 8})
    monkeypatch.setattr(hw, "_detect_memory", lambda: {"total_gb": 16.0, "available_gb": 8.0, "used_percent": 50.0})
    monkeypatch.setattr(hw, "_detect_disks", lambda: [{"mount": "C:\\", "free_gb": 100.0}])
    monkeypatch.setattr(hw, "_detect_other_gpus", lambda: [])

    gpu = {
        "index": 0,
        "name": "RTX 4090",
        "vendor": "nvidia",
        "vram_total_gb": 24.0,
        "vram_free_gb": 20.0,
        "driver_version": "600.0",
    }
    monkeypatch.setattr(hw, "_detect_nvidia", lambda: ([gpu], "12.9"))
    snap = hw.detect_hardware()
    assert snap["accelerator"]["has_cuda"] is True
    assert snap["profile"]["label"] == "24GB 旗舰级"
    assert snap["accelerator"]["note"] is None

    six_gb = {**gpu, "vram_total_gb": 6.0}
    monkeypatch.setattr(hw, "_detect_nvidia", lambda: ([six_gb], "12.9"))
    snap_six = hw.detect_hardware()
    assert snap_six["profile"]["label"] == "6GB 入门级"

    for raw_vram, expected in [
        (8.0, "8GB 主流级"),
        (12.0, "12GB 中高端级"),
        (16.0, "16GB 高端级"),
        (20.0, "20GB 高端级"),
        (32.0, "32GB 旗舰级"),
    ]:
        card = {**gpu, "vram_total_gb": raw_vram}
        monkeypatch.setattr(hw, "_detect_nvidia", lambda card=card: ([card], "12.9"))
        assert hw.detect_hardware()["profile"]["label"] == expected

    amd = {"index": 0, "name": "Radeon", "vendor": "amd", "vram_total_gb": 16.0}
    monkeypatch.setattr(hw, "_detect_nvidia", lambda: ([], None))
    monkeypatch.setattr(hw, "_detect_other_gpus", lambda: [amd])
    snap_amd = hw.detect_hardware()
    assert snap_amd["accelerator"]["has_cuda"] is False
    assert "检测到 amd 显卡" in snap_amd["accelerator"]["note"]
    assert "仅支持 NVIDIA CUDA" in snap_amd["accelerator"]["note"]
    assert snap_amd["profile"]["label"] == "非 CUDA 显卡 · CPU 模式"

    monkeypatch.setattr(hw, "_detect_other_gpus", lambda: [])
    snap_none = hw.detect_hardware()
    assert snap_none["accelerator"]["note"] == "未检测到 NVIDIA CUDA GPU，规划按 CPU 模式处理"
    assert snap_none["profile"]["label"] == "CPU 级"


def test_detect_environment_uses_configured_python_executable(tmp_path: Path, monkeypatch) -> None:
    custom = tmp_path / "custom-python"
    custom.write_text("", encoding="utf-8")
    monkeypatch.setenv("LAH_PYTHON", str(custom))
    env = hw.detect_environment(gpu={"has_cuda": False})
    python_tool = next(tool for tool in env["tools"] if tool["id"] == "python")
    assert python_tool["path"] == str(custom)
    assert python_tool["status"] == "ready"

    monkeypatch.delenv("LAH_PYTHON", raising=False)
    override = tmp_path / "override-python"
    override.write_text("", encoding="utf-8")
    env = hw.detect_environment(gpu={"has_cuda": False}, overrides={"python_exe": str(override)})
    python_tool = next(tool for tool in env["tools"] if tool["id"] == "python")
    assert python_tool["path"] == str(override)
    assert python_tool["status"] == "ready"

    missing = tmp_path / "does-not-exist-python"
    env = hw.detect_environment(gpu={"has_cuda": False}, overrides={"python_exe": str(missing)})
    python_tool = next(tool for tool in env["tools"] if tool["id"] == "python")
    assert python_tool["status"] == "missing"
    assert python_tool["path"] == str(missing)


def test_parse_live_gpu_csv_handles_missing_fields_and_names_with_commas() -> None:
    output = (
        "0, NVIDIA GeForce RTX 5060 Laptop GPU, 8188, 6000, 2188, 35, 52\n"
        "malformed row\n"
        "1, NVIDIA A, B, 16384, 10000, 6384, N/A, [N/A]\n"
    )
    gpus = hw._parse_live_gpu_csv(output)
    assert len(gpus) == 2
    first = gpus[0]
    assert first["index"] == 0
    assert first["name"] == "NVIDIA GeForce RTX 5060 Laptop GPU"
    assert first["vram_total_gb"] == 8.0
    assert first["vram_free_gb"] == 5.86
    assert first["vram_used_gb"] == 2.14
    assert first["vram_utilization_percent"] == 26.7
    assert first["utilization_percent"] == 35.0
    assert first["temperature_c"] == 52.0
    second = gpus[1]
    assert second["name"] == "NVIDIA A,B"
    assert second["utilization_percent"] is None
    assert second["temperature_c"] is None


def test_sample_live_metrics_uses_one_lightweight_gpu_query(monkeypatch) -> None:
    commands: list[list[str]] = []

    def fake_run(cmd: list[str], timeout: float = 0.0) -> tuple[int, str, str]:
        commands.append(cmd)
        return 0, "0, NVIDIA GeForce RTX 5060 Laptop GPU, 8188, 5120, 3068, 41, 55\n", ""

    monkeypatch.setattr(hw, "_nvidia_smi_path", lambda: "nvidia-smi")
    monkeypatch.setattr(hw, "_run", fake_run)
    monkeypatch.setattr(
        hw,
        "_detect_memory",
        lambda: {"total_gb": 16.0, "available_gb": 9.5, "used_percent": 40.6},
    )
    metrics = hw.sample_live_metrics()
    assert len(commands) == 1
    assert "--query-gpu=index,name,memory.total,memory.free,memory.used,utilization.gpu,temperature.gpu" in commands[0]
    assert metrics["memory"]["available_gb"] == 9.5
    assert metrics["gpu"]["name"] == "NVIDIA GeForce RTX 5060 Laptop GPU"
    assert metrics["gpu"]["vram_free_gb"] == 5.0
    assert metrics["gpu"]["utilization_percent"] == 41.0
    assert metrics["gpus"][0]["temperature_c"] == 55.0
    assert metrics["captured_at"].endswith("+00:00")


def test_sample_live_metrics_degrades_when_probes_fail(monkeypatch) -> None:
    monkeypatch.setattr(hw, "_nvidia_smi_path", lambda: "nvidia-smi")
    monkeypatch.setattr(hw, "_run", lambda cmd, timeout=0.0: (-1, "", "timeout"))
    monkeypatch.setattr(hw, "_detect_memory", lambda: {"total_gb": 0.0, "available_gb": 0.0, "used_percent": 0.0})
    metrics = hw.sample_live_metrics()
    assert metrics["gpu"] is None
    assert metrics["gpus"] == []

    monkeypatch.setattr(hw, "_nvidia_smi_path", lambda: None)
    metrics = hw.sample_live_metrics()
    assert metrics["gpu"] is None
