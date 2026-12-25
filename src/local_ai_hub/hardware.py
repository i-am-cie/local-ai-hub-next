"""Hardware and local toolchain detection.

All probes are defensive: a missing command, permission error or timeout
degrades to ``None`` / an empty list instead of raising. Every external
command runs with a short timeout.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import discover_python_exe, resolve_python_exe
from .gpu_catalog import enrich_gpu, format_vram, vendor_label
from .personalized import build_personal_recommendation
from .winproc import hidden_subprocess_kwargs

try:  # optional, present in requirements.txt
    import psutil
except Exception:  # pragma: no cover - exercised only without psutil
    psutil = None

PROBE_TIMEOUT = 4.0
logger = logging.getLogger("local_ai_hub.hardware")


def _is_windows() -> bool:
    """Checked at call time so tests can monkeypatch platform without global state.

    Tests override this function instead of mutating ``os.name``; mutating
    ``os.name`` breaks ``pathlib.Path`` on Python 3.11 because its platform
    support flags are frozen at import time.
    """

    return os.name == "nt"


# A 32-bit AdapterRAM value wraps past 4 GB; treat values at/above this as
# unreliable (the 64-bit registry qwMemorySize is the trusted source).
_ADAPTER_RAM_CAP_BYTES = 4 * 1024**3 * 0.99


def _decode_bytes(data: bytes | None) -> str:
    """Decode captured bytes tolerantly: UTF-8 first, then legacy cp936/GBK."""

    if not data:
        return ""
    for encoding in ("utf-8", "cp936", "gbk"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _run(cmd: list[str], timeout: float = PROBE_TIMEOUT) -> tuple[int, str, str]:
    """Run a probe command without ever raising or popping a console window."""

    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            **hidden_subprocess_kwargs(),
        )
        return proc.returncode, _decode_bytes(proc.stdout).strip(), _decode_bytes(proc.stderr).strip()
    except FileNotFoundError:
        return -1, "", "command not found"
    except subprocess.TimeoutExpired:
        return -1, "", "probe timeout"
    except OSError as exc:
        # Permission denied / bad executable / path with non-ASCII characters all
        # degrade to an empty probe instead of crashing the snapshot.
        return -1, "", f"os error: {exc}"
    except Exception as exc:  # noqa: BLE001 - probe failures are non-fatal
        return -1, "", str(exc)


def _to_float(value: Any) -> float | None:
    try:
        text = str(value).strip()
        if not text or text.lower() in {"n/a", "[n/a]", "not supported", "unknown", "none"}:
            return None
        return float(text)
    except (TypeError, ValueError):
        return None


def _extract_version(value: str | None) -> str | None:
    """Extract a dotted numeric version, ignoring suffixes like ``[Deprecated; ...]``."""

    if not value:
        return None
    match = re.search(r"\d+(?:\.\d+)*", value)
    return match.group(0) if match else None


def _snap_vram_gb(total_mb: float | None) -> float | None:
    if total_mb is None:
        return None
    # 8151 MiB on an "8 GB" laptop GPU: snap to the marketed half-GB class.
    return round(round((total_mb / 1024.0) * 2) / 2, 2)


def _cuda_from_driver(driver_version: str | None) -> str | None:
    """Fallback max CUDA family when nvidia-smi omits both CUDA version fields."""

    if not driver_version:
        return None
    match = re.match(r"(\d+)", driver_version)
    if not match:
        return None
    major = int(match.group(1))
    if major >= 580:
        return "13.x"
    if major >= 525:
        return "12.x"
    if major >= 450:
        return "11.x"
    return None


def parse_nvidia_smi_q(output: str) -> tuple[list[dict[str, Any]], str | None]:
    """Parse ``nvidia-smi -q`` into GPU records plus the driver's CUDA version."""

    text = output or ""
    # Newer drivers may print "CUDA Version : Not Found"; only numeric versions count.
    cuda_match = re.search(r"CUDA Version\s*:\s*(\d+(?:\.\d+)*)", text)
    cuda_version = cuda_match.group(1) if cuda_match else None
    # Some driver generations expose the version only as "CUDA UMD Version".
    umd_match = re.search(r"CUDA UMD Version\s*:\s*(\d+(?:\.\d+)*)", text)
    if cuda_version is None and umd_match:
        cuda_version = umd_match.group(1)
    # The header carries the driver version in every nvidia-smi generation;
    # newer drivers append annotations such as "[Deprecated; ...]".
    driver_header = re.search(r"Driver Version\s*:\s*([^\n]+)", text)
    header_driver = _extract_version(driver_header.group(1)) if driver_header else None
    if cuda_version is None:
        cuda_version = _cuda_from_driver(header_driver)
    blocks = re.split(r"(?m)^\s*GPU\s+(?:\d+\s*:|[0-9A-Fa-f]{4,}:)", text)
    gpus: list[dict[str, Any]] = []
    for block in blocks[1:]:
        name_m = re.search(r"Product Name\s*:\s*(.+)", block)
        if not name_m:
            continue
        name = name_m.group(1).strip()
        mem_section = re.search(r"FB Memory Usage\s*\n(.*?)(?:\n\s*\n|\n\s*[A-Z][A-Za-z /]+$)", block, re.S | re.M)
        mem_text = mem_section.group(1) if mem_section else block

        def _mb(label: str, mem: str = mem_text) -> float | None:
            m = re.search(rf"{label}\s*:\s*([\d.]+)\s*MiB", mem)
            return _to_float(m.group(1)) if m else None

        total_mb = _mb("Total")
        vram_total = _snap_vram_gb(total_mb)
        if vram_total is None:
            continue
        free_mb = _mb("Free")
        used_mb = _mb("Used")
        driver_m = re.search(r"Driver Version\s*:\s*([^\n]+)", block)
        driver_version = _extract_version(driver_m.group(1)) if driver_m else None
        driver_version = driver_version or header_driver
        temp_m = re.search(r"GPU Current Temp\s*:\s*(-?[\d.]+)\s*C", block)
        # Newer output spells the key "GPU" (all caps); match case-insensitively.
        util_m = re.search(r"Utilization\s*\n\s*GPU\s*:\s*([\d.]+)\s*%", block, re.I)
        gpus.append(
            {
                "index": len(gpus),
                "name": name,
                "vendor": "nvidia",
                "vram_total_gb": vram_total,
                "vram_free_gb": round(free_mb / 1024.0, 2) if free_mb is not None else None,
                "vram_used_gb": round(used_mb / 1024.0, 2) if used_mb is not None else None,
                "driver_version": driver_version,
                "temperature_c": _to_float(temp_m.group(1)) if temp_m else None,
                "utilization_percent": _to_float(util_m.group(1)) if util_m else None,
                "source": "nvidia-smi",
            }
        )
    return gpus, cuda_version


def _fill_nvidia_metrics(smi: str, gpus: list[dict[str, Any]]) -> None:
    """Fallback CSV query for driver/utilization fields missing from ``-q``."""

    need_driver = any(not g.get("driver_version") for g in gpus)
    need_util = any(g.get("utilization_percent") is None for g in gpus)
    if not (need_driver or need_util):
        return
    rc, out, _ = _run(
        [smi, "--query-gpu=driver_version,utilization.gpu", "--format=csv,noheader,nounits"],
        timeout=PROBE_TIMEOUT,
    )
    if rc != 0 or not out:
        return
    rows = [[part.strip() for part in line.split(",")] for line in out.splitlines() if line.strip()]
    for gpu, row in zip(gpus, rows, strict=False):
        if len(row) >= 2:
            if not gpu.get("driver_version"):
                gpu["driver_version"] = _extract_version(row[0]) or (row[0] or None)
            if gpu.get("utilization_percent") is None:
                gpu["utilization_percent"] = _to_float(row[1])


# Integrated / shared-memory adapters (Intel UHD/Iris/Arc iGPU, AMD Radeon
# Vega/Radeon(TM) Graphics) borrow system RAM; their reported "memory" is not a
# discrete VRAM budget and must not be counted as a standalone GPU capacity.
_INTEGRATED_PATTERNS = re.compile(
    r"intel\(r\).*(uhd|hd\s*graphics|iris|graphics|arc)|"
    r"radeon\(tm\)\s*graphics|radeon\s*graphics|radeon\s*vega|"
    r"radeon\s*(610|630|740|760|810|820|830|840|850|860|870|880|890)\b",
    re.I,
)


def _is_integrated_gpu(name: str) -> bool:
    low = (name or "").lower()
    if not low:
        return False
    if "intel" in low and re.search(r"uhd|hd graphics|iris|graphics", low):
        return True
    if "amd" in low or "radeon" in low:
        return bool(_INTEGRATED_PATTERNS.search(low))
    return False


def _nvidia_smi_candidates() -> list[Path]:
    """Known on-disk nvidia-smi locations, in probe order.

    ``nvidia-smi`` is often not on PATH on consumer laptops; the driver copies
    it to System32 (or the NVSMI sidecar folder) and keeps the original in the
    DriverStore repository.  Each candidate is existence-checked by the caller.
    """

    system_root = Path(os.environ.get("SYSTEMROOT") or r"C:\Windows")
    candidates: list[Path] = []
    which = shutil.which("nvidia-smi")
    if which:
        candidates.append(Path(which))
    if _is_windows():
        candidates.extend(
            [
                system_root / "System32" / "nvidia-smi.exe",
                Path(r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe"),
            ]
        )
        repo_root = system_root / "System32" / "DriverStore" / "FileRepository"
        try:
            if repo_root.is_dir():
                # The NVIDIA driver infix varies by release (nv_dispi.inf_*,
                # nvmi.inf_*); match any repository folder that ships the exe.
                for repo in repo_root.iterdir():
                    exe = repo / "nvidia-smi.exe"
                    if exe.is_file():
                        candidates.append(exe)
        except OSError:
            pass
    return list(dict.fromkeys(candidates))


def _nvidia_smi_path() -> str | None:
    for candidate in _nvidia_smi_candidates():
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return None


def _detect_nvidia() -> tuple[list[dict[str, Any]], str | None]:
    """``nvidia-smi -q`` snapshot with a CSV fallback for missing metrics."""

    smi = _nvidia_smi_path()
    if not smi:
        return [], None
    rc, out, _ = _run([smi, "-q"], timeout=PROBE_TIMEOUT)
    if rc != 0 or not out:
        return [], None
    gpus, cuda_version = parse_nvidia_smi_q(out)
    if gpus:
        _fill_nvidia_metrics(smi, gpus)
    return gpus, cuda_version


def gpu_vendor(name: str) -> str:
    low = (name or "").lower()
    if "nvidia" in low:
        return "nvidia"
    if "amd" in low or "radeon" in low:
        return "amd"
    if "intel" in low:
        return "intel"
    if "apple" in low:
        return "apple"
    return "other"


def _read_linux_drm_records(drm_root: Path | None = None) -> list[dict[str, Any]]:
    """Read vendor + VRAM from DRM sysfs cards, including AMD/Intel memory."""

    drm = drm_root if drm_root is not None else Path("/sys/class/drm")
    records: list[dict[str, Any]] = []
    if not drm.is_dir():
        return records
    vendor_ids = {"0x1002": "amd", "0x8086": "intel", "0x10de": "nvidia"}
    for card in sorted(drm.glob("card[0-9]*")):
        try:
            vid = (card / "device" / "vendor").read_text(encoding="utf-8").strip().lower()
        except OSError:
            continue
        drm_vendor = vendor_ids.get(vid)
        if not drm_vendor:
            continue
        vram_total: float | None = None
        try:
            raw = (card / "device" / "mem_info_vram_total").read_text(encoding="utf-8").strip()
            vram_bytes = int(raw)
            if vram_bytes > 0:
                vram_total = round(vram_bytes / 1024**3, 2)
        except (OSError, ValueError):
            vram_total = None
        records.append({"vendor": drm_vendor, "vram_total_gb": vram_total})
    return records


def _detect_linux_gpus(drm_root: Path | None = None) -> list[dict[str, Any]]:
    """Detect AMD / Intel (and other) GPUs on Linux via lspci or DRM sysfs."""

    gpus: list[dict[str, Any]] = []
    drm_records: list[dict[str, Any]] | None = None
    exe = None
    if drm_root is None:
        exe = shutil.which("lspci") or ("/usr/bin/lspci" if Path("/usr/bin/lspci").exists() else None)
    if exe:
        rc, out, _ = _run([exe], timeout=3.0)
        if rc == 0 and out:
            for line in out.splitlines():
                low = line.lower()
                if not any(k in low for k in ("vga compatible controller", "3d controller", "display controller")):
                    continue
                name = line.split(": ", 1)[1].strip() if ": " in line else line.strip()
                vendor = gpu_vendor(name)
                if vendor == "other" and "advanced micro devices" in low:
                    vendor = "amd"
                if re.search(r"virtual|remote|basic display", name.lower()):
                    continue
                gpus.append(
                    {
                        "index": len(gpus),
                        "name": name,
                        "vendor": vendor,
                        "vram_total_gb": None,
                        "vram_free_gb": None,
                        "vram_used_gb": None,
                        "driver_version": None,
                        "temperature_c": None,
                        "utilization_percent": None,
                        "memory_source": "unknown",
                        "source": "lspci",
                    }
                )
    if gpus:
        drm_records = _read_linux_drm_records(drm_root)
        used: set[int] = set()
        for gpu in gpus:
            for idx, record in enumerate(drm_records):
                if idx in used or record["vendor"] != gpu["vendor"]:
                    continue
                used.add(idx)
                if record["vram_total_gb"]:
                    gpu["vram_total_gb"] = record["vram_total_gb"]
                    gpu["memory_source"] = "drm_sysfs"
                break
        return gpus
    if drm_records is None:
        drm_records = _read_linux_drm_records(drm_root)
    for record in drm_records:
        drm_vendor = record["vendor"]
        name = {
            "amd": "AMD GPU (Linux DRM)",
            "intel": "Intel GPU (Linux DRM)",
            "nvidia": "NVIDIA GPU (Linux DRM)",
        }[drm_vendor]
        vram_total = record["vram_total_gb"]
        gpus.append(
            {
                "index": len(gpus),
                "name": name,
                "vendor": drm_vendor,
                "vram_total_gb": vram_total,
                "vram_free_gb": None,
                "vram_used_gb": None,
                "driver_version": None,
                "temperature_c": None,
                "utilization_percent": None,
                "memory_source": "drm_sysfs" if vram_total else "unknown",
                "source": "drm_sysfs",
            }
        )
    return gpus


def _detect_other_gpus() -> list[dict[str, Any]]:
    """Detect non-NVIDIA adapters (AMD / Intel / virtual) without dropping them.

    ``Win32_VideoController.AdapterRAM`` is a 32-bit field, so 8 GB cards wrap
    around at 4 GB. The PowerShell probe reads the 64-bit
    ``HardwareInformation.qwMemorySize`` registry value first and only falls
    back to ``AdapterRAM`` when that value is unavailable.
    """

    gpus: list[dict[str, Any]] = []
    if sys.platform == "darwin":
        rc, out, _ = _run(["system_profiler", "SPDisplaysDataType", "-json"], timeout=6.0)
        if rc != 0 or not out:
            return gpus
        try:
            raw = json.loads(out)
        except json.JSONDecodeError:
            return gpus
        items = raw.get("SPDisplaysDataType") if isinstance(raw, dict) else None
        if not isinstance(items, list):
            return gpus
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            display_name = str(
                item.get("sppci_model") or item.get("_name") or item.get("spdisplays_vendor") or f"GPU {idx}"
            ).strip()
            low = f"{display_name} {item.get('spdisplays_vendor') or ''}".lower()
            if re.search(r"virtual|remote|parsec|todesk|basic display", low):
                continue
            vendor = gpu_vendor(low)
            if vendor == "other" and (
                "apple" in low or "metal" in low or platform.machine().lower() in {"arm64", "aarch64"}
            ):
                vendor = "apple"
            vram_text = str(item.get("spdisplays_vram") or item.get("spdisplays_vram_shared") or "")
            unified = vendor == "apple" or "shared" in vram_text.lower() or "unified" in vram_text.lower()
            vram_total = None
            if not unified:
                match = re.search(r"([\d.]+)\s*(GB|MB|TB)", vram_text, re.I)
                if match:
                    value = float(match.group(1))
                    unit = match.group(2).upper()
                    vram_total = round(value * 1024 if unit == "MB" else value / 1024 if unit == "TB" else value, 2)
            gpus.append(
                {
                    "index": idx,
                    "name": display_name,
                    "vendor": vendor,
                    "vram_total_gb": vram_total,
                    "vram_free_gb": None,
                    "vram_used_gb": None,
                    "driver_version": None,
                    "temperature_c": None,
                    "utilization_percent": None,
                    "memory_source": "unified_memory" if unified else ("system_profiler" if vram_total else "unknown"),
                    "unified_memory": unified,
                    "source": "system_profiler",
                }
            )
    elif _is_windows():
        reg_key = r"HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        # Force UTF-8 stdout so non-ASCII adapter names survive the pipe;
        # -NoProfile avoids loading a user profile that may hang or fail without
        # an interactive shell, and -NonInteractive blocks any prompt.
        script = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "$OutputEncoding = [System.Text.Encoding]::UTF8; "
            "$gpus = Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM,DriverVersion; "
            f"$keys = Get-ChildItem '{reg_key}' -ErrorAction SilentlyContinue; "
            "$out = foreach ($g in $gpus) { "
            "$mem = [uint64]($g.AdapterRAM -as [uint64]); $src = 'adapter_ram'; "
            "$k = $keys | Where-Object { $_.GetValue('DriverDesc') -eq $g.Name } | Select-Object -First 1; "
            "if ($k) { $qw = $k.GetValue('HardwareInformation.qwMemorySize'); "
            "if ($qw) { $mem = [uint64]$qw; $src = 'registry' } }; "
            "[pscustomobject]@{ Name=$g.Name; MemoryBytes=$mem; MemorySource=$src; DriverVersion=$g.DriverVersion } }; "
            "if ($null -eq $out) { '[]' } else { $out | ConvertTo-Json -Compress }"
        )
        exe = shutil.which("powershell") or shutil.which("pwsh")
        if not exe:
            return gpus
        rc, out, _ = _run(
            [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            timeout=8.0,
        )
        if rc != 0 or not out:
            return gpus
        try:
            raw = json.loads(out)
            if isinstance(raw, dict):
                raw = [raw]
        except json.JSONDecodeError:
            return gpus
        for idx, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            name = str(item.get("Name") or f"GPU {idx}").strip()
            low = name.lower()
            if re.search(r"virtual|remote|parsec|todesk|basic display", low):
                continue
            vendor = gpu_vendor(name)
            integrated = _is_integrated_gpu(name)
            ram = _to_float(item.get("MemoryBytes"))
            source = str(item.get("MemorySource") or "unknown")
            # Integrated adapters share system RAM; do not treat that shared
            # pool as a discrete VRAM budget.  A 32-bit AdapterRAM value at/above
            # 4 GB is wrapped and untrustworthy.
            if integrated:
                vram_total = None
                source = "shared_system_memory"
            elif ram is None or ram <= 0:
                vram_total = None
                if source == "adapter_ram":
                    source = "adapter_ram_empty"
            elif source == "adapter_ram" and ram >= _ADAPTER_RAM_CAP_BYTES:
                vram_total = None
                source = "adapter_ram_capped"
            else:
                vram_total = round(ram / 1024**3, 1)
            gpus.append(
                {
                    "index": idx,
                    "name": name,
                    "vendor": vendor,
                    "vram_total_gb": vram_total,
                    "vram_free_gb": None,
                    "vram_used_gb": None,
                    "driver_version": item.get("DriverVersion"),
                    "temperature_c": None,
                    "utilization_percent": None,
                    "integrated": integrated,
                    "unified_memory": integrated,
                    "memory_source": source,
                    "source": "win32_videocontroller",
                }
            )
    elif sys.platform.startswith("linux"):
        gpus.extend(_detect_linux_gpus())
    return gpus


def _detect_cpu() -> dict[str, Any]:
    model = platform.processor() or ""
    physical = logical = 0
    if psutil is not None:
        try:
            physical = psutil.cpu_count(logical=False) or 0
            logical = psutil.cpu_count(logical=True) or 0
        except Exception:  # noqa: BLE001
            pass
    if sys.platform == "darwin":
        rc, out, _ = _run(["sysctl", "-n", "machdep.cpu.brand_string"], timeout=3.0)
        if rc == 0 and out.strip():
            model = out.strip()
        else:
            rc, out, _ = _run(["sysctl", "-n", "hw.model"], timeout=3.0)
            if rc == 0 and out.strip():
                model = out.strip()
    elif _is_windows():
        try:
            winreg: Any = importlib.import_module("winreg")

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                model = str(value).strip() or model
        except Exception:  # noqa: BLE001
            pass
    elif sys.platform.startswith("linux"):
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.lower().startswith("model name"):
                    model = line.split(":", 1)[1].strip()
                    break
        except Exception:  # noqa: BLE001
            pass
    model = re.sub(r"\s+", " ", model).strip() or "Unknown CPU"
    return {
        "model": model,
        "physical_cores": physical or None,
        "logical_cores": logical or os.cpu_count() or 1,
    }


def _detect_memory() -> dict[str, Any]:
    if psutil is not None:
        try:
            vm = psutil.virtual_memory()
            return {
                "total_gb": round(vm.total / 1024**3, 2),
                "available_gb": round(vm.available / 1024**3, 2),
                "used_percent": round(vm.percent, 1),
            }
        except Exception:  # noqa: BLE001
            pass
    total = available = 0.0
    if sys.platform.startswith("linux"):
        try:
            info: dict[str, str] = {}
            for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                key, _, rest = line.partition(":")
                info[key.strip()] = rest.strip()
            total = float(info.get("MemTotal", "0 kB").split()[0]) / 1024**2
            available = float(info.get("MemAvailable", "0 kB").split()[0]) / 1024**2
        except Exception:  # noqa: BLE001
            pass
    elif sys.platform == "darwin":
        rc, out, _ = _run(["sysctl", "-n", "hw.memsize"], timeout=2.0)
        if rc == 0 and out.strip().isdigit():
            total = int(out.strip()) / 1024**3
            available = total
    elif _is_windows():
        try:
            import ctypes

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(stat)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                total = stat.ullTotalPhys / 1024**3
                available = stat.ullAvailPhys / 1024**3
        except Exception:  # noqa: BLE001
            pass
    return {
        "total_gb": round(total, 2),
        "available_gb": round(available, 2),
        "used_percent": round((total - available) / total * 100, 1) if total else None,
    }


def _parse_live_gpu_csv(output: str) -> list[dict[str, Any]]:
    """Parse the light ``nvidia-smi --query-gpu`` live telemetry CSV rows."""

    gpus: list[dict[str, Any]] = []
    for line in (output or "").splitlines():
        if not line.strip():
            continue
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 7:
            continue
        index_text, rest = parts[0], parts[1:]
        # The GPU name may itself contain commas; the five numeric fields trail it.
        name = ",".join(rest[:-5]).strip()
        mem_total, mem_free, mem_used, util, temp = rest[-5:]
        total_mb = _to_float(mem_total)
        if total_mb is None or total_mb <= 0:
            continue
        free_mb = _to_float(mem_free)
        used_mb = _to_float(mem_used)
        vram_total = _snap_vram_gb(total_mb) or round(total_mb / 1024.0, 2)
        vram_free = round(free_mb / 1024.0, 2) if free_mb is not None else None
        vram_used = round(used_mb / 1024.0, 2) if used_mb is not None else None
        if free_mb is None and used_mb is not None:
            vram_free = round(max(total_mb - used_mb, 0.0) / 1024.0, 2)
        if used_mb is None and free_mb is not None:
            vram_used = round(max(total_mb - free_mb, 0.0) / 1024.0, 2)
        used_percent = (
            round(max(0.0, min(100.0, (total_mb - free_mb) / total_mb * 100.0)), 1) if free_mb is not None else None
        )
        gpus.append(
            {
                "index": int(index_text) if index_text.isdigit() else len(gpus),
                "name": name or "NVIDIA GPU",
                "vendor": "nvidia",
                "vram_total_gb": vram_total,
                "vram_free_gb": vram_free,
                "vram_used_gb": vram_used,
                "vram_utilization_percent": used_percent,
                "utilization_percent": _to_float(util),
                "temperature_c": _to_float(temp),
            }
        )
    return gpus


def sample_live_metrics() -> dict[str, Any]:
    """Fast live telemetry (VRAM / RAM / GPU load) for dashboard polling.

    Unlike :func:`detect_hardware` this runs one lightweight ``nvidia-smi`` CSV
    query plus a RAM read, so it is safe to poll every couple of seconds.
    Probe failures degrade to ``None`` fields instead of raising.
    """

    memory = _safe_call(
        _detect_memory,
        {"total_gb": 0.0, "available_gb": 0.0, "used_percent": 0.0},
        "memory",
    )
    cpu_usage: float | None = None
    if psutil is not None:
        try:
            cpu_usage = round(float(psutil.cpu_percent(interval=None)), 1)
        except Exception:  # noqa: BLE001 - telemetry must never crash
            cpu_usage = None
    gpus: list[dict[str, Any]] = []
    smi = _nvidia_smi_path()
    if smi:
        rc, out, _ = _run(
            [
                smi,
                "--query-gpu=index,name,memory.total,memory.free,memory.used,utilization.gpu,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            timeout=2.5,
        )
        if rc == 0 and out:
            gpus = _parse_live_gpu_csv(out)
    primary = max(gpus, key=lambda g: float(g.get("vram_total_gb") or 0.0)) if gpus else None
    return {
        "captured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "memory": memory,
        "cpu_usage_percent": cpu_usage,
        "gpu": primary,
        "gpus": gpus,
    }


def _detect_disks() -> list[dict[str, Any]]:
    disks: list[dict[str, Any]] = []
    seen: set[str] = set()
    if psutil is not None:
        try:
            partitions = psutil.disk_partitions(all=False)
        except Exception:  # noqa: BLE001
            partitions = []
        for part in partitions:
            try:
                if _is_windows() and ("cdrom" in (part.opts or "").lower() or not part.fstype):
                    continue
                usage = psutil.disk_usage(part.mountpoint)
            except Exception:  # noqa: BLE001
                continue
            key = part.mountpoint.lower()
            if key in seen or usage.total <= 0:
                continue
            seen.add(key)
            disks.append(
                {
                    "mount": part.mountpoint,
                    "total_gb": round(usage.total / 1024**3, 1),
                    "free_gb": round(usage.free / 1024**3, 1),
                    "used_percent": round(usage.percent, 1),
                }
            )
    if not disks:
        try:
            usage = shutil.disk_usage(os.path.abspath(os.sep))
            disks.append(
                {
                    "mount": os.path.abspath(os.sep),
                    "total_gb": round(usage.total / 1024**3, 1),
                    "free_gb": round(usage.free / 1024**3, 1),
                    "used_percent": round(usage.used / usage.total * 100, 1) if usage.total else 0.0,
                }
            )
        except Exception:  # noqa: BLE001
            pass
    disks.sort(key=lambda d: d.get("free_gb", 0), reverse=True)
    return disks


def _disk_for_path(path_str: str, disks: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the disk record whose mount point contains ``path_str``."""

    path = str(path_str).replace("\\", "/").lower()
    best: dict[str, Any] | None = None
    best_len = -1
    for disk in disks:
        mount_raw = str(disk.get("mount") or "").replace("\\", "/").lower()
        prefix = "/" if mount_raw == "/" else mount_raw.rstrip("/")
        if not prefix:
            continue
        contained = path.startswith("/") if prefix == "/" else path == prefix or path.startswith(prefix + "/")
        if contained and len(prefix) > best_len:
            best = disk
            best_len = len(prefix)
    return best


def disk_usage_for_path(
    path: str | Path,
    disks: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Live free-space snapshot for the volume that owns ``path``.

    The nearest existing ancestor is probed, so a not-yet-created model
    directory still resolves to its drive/mount instead of falling back to the
    machine-wide largest disk.
    """

    raw = str(path)
    probe = Path(raw).expanduser()
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    usage: Any = None
    if probe.exists() and psutil is not None:
        try:
            usage = psutil.disk_usage(str(probe))
        except Exception:  # noqa: BLE001 - permission/unsupported mounts degrade to metadata
            usage = None
    if usage is None and probe.exists():
        try:
            usage = shutil.disk_usage(str(probe))
        except Exception:  # noqa: BLE001
            usage = None
    if usage is None:
        matched = _disk_for_path(raw, disks or [])
        return dict(matched) if matched else None
    matched = _disk_for_path(raw, disks or [])
    mount = matched.get("mount") if matched else (probe.anchor or str(probe))
    return {
        "mount": mount,
        "total_gb": round(usage.total / 1024**3, 1),
        "free_gb": round(usage.free / 1024**3, 1),
        "used_percent": round(usage.percent, 1) if getattr(usage, "percent", None) is not None else None,
    }


def _safe_call(func: Callable[[], Any], default: Any, label: str | None = None) -> Any:
    try:
        return func()
    except Exception as exc:  # noqa: BLE001 - every probe degrades independently
        logger.warning("probe %s degraded: %s", label or getattr(func, "__name__", "unknown"), exc)
        return default


def _vendor_backend(vendor: Any) -> str:
    """Map a GPU vendor to its most likely local inference backend label.

    This is a *detected candidate* tag on the GPU record; the actual deploy
    route is decided by the accelerator block (``backend``/``has_cuda``).  On
    Windows the product ships no working ROCm/XPU one-click chain, so AMD/Intel
    degrade to the CPU route even though the vendor tag stays ``rocm``/``xpu``.
    """

    value = str(vendor or "").strip().lower()
    if value == "nvidia":
        return "cuda"
    if value in {"amd", "radeon"}:
        return "rocm"
    if value == "intel":
        return "xpu"
    if value == "apple":
        return "metal"
    return "cpu"


def _summarize_multi_gpu(gpus: list[dict[str, Any]], primary_vram: float) -> dict[str, Any]:
    count = len(gpus)
    vendors = list(dict.fromkeys(str(g.get("vendor") or "unknown") for g in gpus))
    total = round(sum(float(g.get("vram_total_gb") or 0.0) for g in gpus), 2)
    max_single = round(max((float(g.get("vram_total_gb") or 0.0) for g in gpus), default=0.0), 2)
    nvidia_count = sum(1 for g in gpus if g.get("vendor") == "nvidia" and float(g.get("vram_total_gb") or 0.0) > 0)
    layer_split = nvidia_count >= 2
    if count == 0:
        note = "未检测到独立 GPU"
    elif count == 1:
        note = f"单卡：规划按 {primary_vram:g} GB 显存计算"
    else:
        note = (
            f"检测到 {count} 张 GPU（{', '.join(vendors)}），规划按主卡 {primary_vram:g} GB 显存计算，"
            "不将多卡显存直接相加；Ollama 支持分层卸载，其他运行时保守按单卡处理"
        )
    return {
        "count": count,
        "vendors": vendors,
        "total_vram_gb": total,
        "single_gpu_max_vram_gb": max_single,
        "layer_split_available": layer_split,
        "tensor_parallel_available": False,
        "note": note,
    }


def detect_hardware() -> dict[str, Any]:
    """Collect a fresh hardware snapshot as a JSON-serialisable dict."""

    started = time.perf_counter()
    # CPU, memory, disk and GPU probes mostly wait on subprocesses; run them
    # concurrently so the first-screen request pays the slowest probe, not the sum.
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="lah-hw") as pool:
        cpu_future = pool.submit(
            _safe_call,
            _detect_cpu,
            {"model": "unknown", "physical_cores": 0, "logical_cores": 0},
            "cpu",
        )
        memory_future = pool.submit(
            _safe_call,
            _detect_memory,
            {"total_gb": 0.0, "available_gb": 0.0, "used_percent": 0.0},
            "memory",
        )
        disks_future = pool.submit(_safe_call, _detect_disks, [], "disks")
        nvidia_future = pool.submit(_safe_call, _detect_nvidia, ([], None), "nvidia")
        cpu = cpu_future.result()
        memory = memory_future.result()
        disks = disks_future.result()
        gpus, cuda_version = nvidia_future.result()
    if not gpus:
        gpus = _safe_call(_detect_other_gpus, [], "other_gpus")
    os_platform = platform.system() or "Unknown"
    enriched_gpus: list[dict[str, Any]] = []
    for gpu in gpus:
        item = enrich_gpu(gpu, platform_name=os_platform)
        item["backend"] = _vendor_backend(item.get("vendor"))
        enriched_gpus.append(item)
    gpus = enriched_gpus
    # Prefer a CUDA card, then the card with the most *free* VRAM (a busy
    # display card is a poor primary target), then total VRAM as fallback.
    primary = (
        max(
            gpus,
            key=lambda g: (
                g.get("vendor") == "nvidia",
                float(g.get("vram_free_gb") or 0.0),
                float(g.get("vram_total_gb") or 0.0),
            ),
        )
        if gpus
        else None
    )
    vram = float(primary.get("vram_total_gb") or 0.0) if primary else 0.0
    ram = float(memory.get("total_gb") or 0.0)
    nvidia_present = any(g.get("vendor") == "nvidia" for g in gpus)
    has_cuda = any(g.get("vendor") == "nvidia" and float(g.get("vram_total_gb") or 0) > 0 for g in gpus)
    # A NVIDIA adapter that nvidia-smi cannot read (missing/too-old driver,
    # broken install) is present but CUDA is not usable on it.
    nvidia_driver_broken = nvidia_present and not has_cuda
    primary_vendor = primary.get("vendor") if primary else None
    backends: list[str] = []
    if has_cuda:
        backends.append("cuda")
    for gpu in gpus:
        backend = str(gpu.get("backend") or "cpu")
        if backend != "cpu" and backend not in backends:
            backends.append(backend)
    if "cpu" not in backends:
        backends.append("cpu")
    multi_gpu = _summarize_multi_gpu(gpus, vram)

    data_disk = max(disks, key=lambda d: d.get("free_gb", 0)) if disks else None
    why: list[str] = []
    if has_cuda:
        compatibility = "supported"
        compatibility_label = "CUDA 加速可用"
        if len(gpus) > 1:
            backend_note = f"检测到 {len(gpus)} 张显卡，规划按主卡 {vram:g} GB 显存计算（不直接相加多卡显存）"
            why.append(backend_note)
        else:
            backend_note = None
            why.append(f"主卡 {vram:g} GB 显存，可走 NVIDIA CUDA 路线")
    elif nvidia_driver_broken:
        compatibility = "degraded"
        compatibility_label = "NVIDIA 驱动不可用 · 降级 CPU"
        backend_note = (
            "检测到 NVIDIA 显卡但驱动不可用或版本过低（nvidia-smi 无可用读数），"
            "CUDA 路线暂不可用，先按 CPU 模式处理；可在安装/更新 NVIDIA 驱动后重试"
        )
        why.append(backend_note)
    elif primary_vendor == "apple":
        compatibility = "degraded"
        compatibility_label = "非 CUDA · 可降级运行"
        backend_note = (
            "检测到 Apple 统一内存 GPU（Metal 候选），当前部署链路仅支持 NVIDIA CUDA，规划按 CPU/统一内存保守处理"
        )
        why.append(backend_note)
    elif primary_vendor:
        compatibility = "degraded"
        compatibility_label = "非 CUDA · 可降级运行"
        primary_info = primary or {}
        integrated = bool(primary_info.get("integrated") or primary_info.get("unified_memory"))
        kind = "核显（共享内存）" if integrated else "显卡"
        if _is_windows():
            backend_note = (
                f"检测到 {primary_vendor} {kind}；当前部署链路仅支持 NVIDIA CUDA，"
                "Windows 下不提供 ROCm/XPU 一键部署，规划按 CPU 模式保守处理"
            )
        else:
            backend_note = f"检测到 {primary_vendor} {kind}，当前部署链路仅支持 NVIDIA CUDA，规划按 CPU 模式保守处理"
        why.append(backend_note)
    else:
        compatibility = "degraded"
        compatibility_label = "纯 CPU · 可降级运行"
        backend_note = "未检测到 NVIDIA CUDA GPU，规划按 CPU 模式处理"
        why.append(backend_note)
    raw_primary_ident = primary.get("gpu_catalog") if primary else None
    primary_ident: dict[str, Any] = raw_primary_ident if isinstance(raw_primary_ident, dict) else {}
    accelerator = {
        "has_cuda": has_cuda,
        "cuda_supported": has_cuda,
        "backend": "cuda" if has_cuda else "cpu",
        "backends": backends,
        "multi_gpu": multi_gpu,
        "vendor": primary_vendor,
        "gpu_id": primary_ident.get("id"),
        "gpu_model": primary_ident.get("model_name"),
        "architecture": primary_ident.get("architecture"),
        "gpu_type": primary_ident.get("type"),
        "catalog_backend": primary_ident.get("backend"),
        "vram_total_gb": round(vram, 2),
        "vram_free_gb": primary.get("vram_free_gb") if primary else None,
        "cuda_version": cuda_version if has_cuda else None,
        "driver_version": primary.get("driver_version") if primary else None,
        "primary_gpu": primary.get("name") if primary else None,
        "note": backend_note,
        # Additive compatibility fields: existing consumers keep reading the
        # keys above; the new level/why describe supported vs degraded.
        "compatibility": compatibility,
        "compatibility_label": compatibility_label,
        "why": why,
        "nvidia_driver_broken": nvidia_driver_broken,
    }
    if has_cuda and vram > 0:
        rounded_vram = int(round(vram))
        if rounded_vram >= 24:
            bucket = "旗舰级"
        elif rounded_vram >= 14:
            bucket = "高端级"
        elif rounded_vram >= 10:
            bucket = "中高端级"
        elif rounded_vram >= 7:
            bucket = "主流级"
        else:
            bucket = "入门级"
        profile_label = f"{rounded_vram}GB {bucket}"
    elif primary_vendor and not has_cuda:
        profile_label = "非 CUDA 显卡 · CPU 模式"
    else:
        profile_label = "CPU 级"

    primary_integrated = bool(primary and (primary.get("integrated") or primary.get("unified_memory")))
    if has_cuda:
        profile_backend_label = "CUDA"
    elif not primary:
        profile_backend_label = "CPU 兜底"
    elif primary_vendor == "apple":
        profile_backend_label = "MPS（Metal 统一内存）"
    elif primary_integrated:
        profile_backend_label = "CPU 兜底（核显共享内存）"
    elif primary_vendor == "amd":
        profile_backend_label = "ROCm（Windows 需降级/CPU 兜底）" if os_platform == "Windows" else "ROCm"
    elif primary_vendor == "intel":
        profile_backend_label = "Vulkan / oneAPI（需配置）"
    else:
        profile_backend_label = f"{vendor_label(str(primary_vendor or ''))} · CPU 兜底"
    if primary and (primary.get("unified_memory") or primary_vendor == "apple"):
        detected_vram = f"统一内存 {ram:.1f} GB"
    elif primary_integrated:
        detected_vram = "核显（共享内存）"
    elif not primary:
        detected_vram = "无独立显卡"
    else:
        detected_vram = f"{format_vram(vram)} 显存"
    detected_line = (
        f"检测到：{primary.get('name') if primary else '未检测到独立 GPU'} · {detected_vram} · "
        f"{ram:.1f} GB 内存 · {cpu.get('model') or '未知处理器'} · {profile_backend_label}"
    )

    snapshot = {
        "captured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "hostname": socket.gethostname(),
        "os": os_platform,
        "os_version": platform.version() or platform.release() or "",
        "architecture": platform.machine() or "",
        "python_version": platform.python_version(),
        "cpu": cpu,
        "memory": memory,
        "gpus": gpus,
        "backends": backends,
        "multi_gpu": multi_gpu,
        "disks": disks,
        "data_disk": data_disk,
        "accelerator": accelerator,
        "profile": {
            "vram_gb": round(vram, 1),
            "ram_gb": round(ram, 1),
            "label": profile_label,
            "summary": (
                f"{accelerator['primary_gpu'] or '未检测到独立 GPU'} · "
                f"{vram:.1f} GB 显存 · {ram:.1f} GB 内存 · {cpu['model']}"
            ),
            "gpu_name": primary.get("name") if primary else None,
            "gpu_model": primary_ident.get("model_name"),
            "architecture": primary_ident.get("architecture"),
            "gpu_type": primary_ident.get("type"),
            "backend": "cuda" if has_cuda else "cpu",
            "catalog_backend": primary_ident.get("backend"),
            "backend_label": profile_backend_label,
            "detected_line": detected_line,
        },
    }
    snapshot["personalized"] = build_personal_recommendation(snapshot)
    logger.info(
        "hardware probe finished in %.1f ms: gpus=%d backend=%s primary=%s",
        (time.perf_counter() - started) * 1000,
        len(gpus),
        accelerator["backend"],
        accelerator["primary_gpu"] or "none",
    )
    return snapshot


def _version_of(cmd: list[str], pattern: str) -> str | None:
    rc, out, err = _run(cmd, timeout=3.0)
    text = f"{out}\n{err}"
    match = re.search(pattern, text, re.I)
    return match.group(1).strip() if match else (out.splitlines()[0].strip() if rc == 0 and out else None)


def _find_comfyui_roots(overrides: dict[str, Any] | None = None) -> list[Path]:
    overrides = overrides or {}
    candidates: list[Path] = []
    env_dir = os.environ.get("COMFYUI_DIR")
    if env_dir:
        candidates.append(Path(env_dir))
    elif isinstance(overrides.get("comfyui_dir"), str) and overrides["comfyui_dir"].strip():
        candidates.append(Path(overrides["comfyui_dir"]).expanduser())
    candidates.extend([Path.home() / "ComfyUI", Path("/opt/ComfyUI")])
    roots: list[Path] = []
    for candidate in candidates:
        try:
            if (candidate / "ComfyUI" / "main.py").is_file():
                roots.append((candidate / "ComfyUI").resolve())
            elif (candidate / "main.py").is_file():
                roots.append(candidate.resolve())
        except OSError:
            continue
    return list(dict.fromkeys(roots))


def _find_llama_cpp(overrides: dict[str, Any] | None = None) -> Path | None:
    overrides = overrides or {}
    env_dir = os.environ.get("LLAMA_CPP_DIR")
    candidates: list[Path] = []
    if env_dir:
        candidates.append(Path(env_dir))
    elif isinstance(overrides.get("llama_cpp_dir"), str) and overrides["llama_cpp_dir"].strip():
        candidates.append(Path(overrides["llama_cpp_dir"]).expanduser())
    for name in ("llama-server", "llama-server.exe", "llama-cli", "llama-cli.exe"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found).parent)
    candidates.extend([Path.home() / "llama.cpp", Path("/usr/local/bin")])
    for candidate in candidates:
        try:
            llama_bins = ("llama-cli.exe", "llama-cli", "llama-server.exe", "llama-server")
            if any((candidate / name).exists() for name in llama_bins):
                return candidate.resolve()
        except OSError:
            continue
    return None


def detect_environment(
    gpu: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Detect runtimes useful for local AI on this machine.

    ``gpu`` may be an already-detected accelerator dict (``hardware["accelerator"]``)
    so callers that just probed hardware do not spawn ``nvidia-smi`` again.
    """

    overrides = overrides or {}
    started = time.perf_counter()
    tools: list[dict[str, Any]] = []
    python_exe = resolve_python_exe(overrides)
    python_version: str | None = platform.python_version()
    python_status = "ready"
    python_hint = "本应用与 Python 推理脚本的运行时"
    if getattr(sys, "frozen", False):
        found_python, _source = discover_python_exe(overrides)
        if found_python:
            python_exe = found_python
            probed = _safe_call(lambda: _version_of([found_python, "--version"], r"Python\s+([\w.]+)"), None)
            python_version = probed or platform.python_version()
        else:
            python_exe = ""
            python_status = "missing"
            python_version = None
            python_hint = (
                "需要 Python 3.11+，未找到可用解释器：请选择 Python 路径，或安装对应运行环境（也可设置 LAH_PYTHON）"
            )
    elif python_exe != sys.executable:
        resolved_python = python_exe if Path(python_exe).is_file() else shutil.which(python_exe)
        if not resolved_python:
            python_status = "missing"
            python_version = None
            python_hint = "需要 Python 3.11+，未找到可用解释器：请选择 Python 路径，或安装对应运行环境"
        else:
            python_exe = resolved_python
    tools.append(
        {
            "id": "python",
            "name": "Python",
            "status": python_status,
            "path": python_exe,
            "version": python_version,
            "hint": python_hint,
        }
    )

    binary_specs = [
        ("git", "Git", "git", ["--version"], r"git version\s+([\w.]+)", "版本管理与开源协作"),
        ("node", "Node.js", "node", ["--version"], r"v?([\d.]+)", "前端构建与 TypeScript 工具"),
        ("uv", "uv", "uv", ["--version"], r"uv\s+([\w.]+)", "高速 Python 环境管理"),
        ("docker", "Docker", "docker", ["--version"], r"Docker version\s+([\w.]+)", "容器化部署可选"),
        ("ollama", "Ollama", "ollama", ["--version"], r"([\d.]+)", "文本模型一键拉取/运行（可选）"),
    ]

    def probe_binary(spec: tuple[str, str, str, list[str], str, str]) -> dict[str, Any]:
        tool_id, name, cmd, version_args, pattern, hint = spec
        path = shutil.which(cmd)
        if not path:
            return {"id": tool_id, "name": name, "status": "missing", "path": None, "version": None, "hint": hint}
        version = _safe_call(lambda: _version_of([path, *version_args], pattern), None)
        return {"id": tool_id, "name": name, "status": "ready", "path": path, "version": version, "hint": hint}

    # Tool version probes each spawn a subprocess; run them concurrently.
    with ThreadPoolExecutor(max_workers=len(binary_specs), thread_name_prefix="lah-env") as pool:
        tools.extend(pool.map(probe_binary, binary_specs))

    llama_dir = _find_llama_cpp(overrides)
    if llama_dir:
        llama_names = ("llama-server.exe", "llama-server", "llama-cli.exe", "llama-cli")
        exe = next((llama_dir / n for n in llama_names if (llama_dir / n).exists()), None)
        version = _safe_call(lambda: _version_of([str(exe), "--version"], r"build\s+(\d+)"), None) if exe else None
        tools.append(
            {
                "id": "llama.cpp",
                "name": "llama.cpp",
                "status": "ready",
                "path": str(llama_dir),
                "version": version,
                "hint": "GGUF 本地推理；「榨干」档位用它运行 Qwen4-35B-A3B",
            }
        )
    else:
        tools.append(
            {
                "id": "llama.cpp",
                "name": "llama.cpp",
                "status": "missing",
                "path": None,
                "version": None,
                "hint": "安装 llama.cpp（需支持 Qwen4 与 --n-cpu-moe 的新版）",
            }
        )

    comfy_roots = _find_comfyui_roots(overrides)
    if comfy_roots:
        root = comfy_roots[0]
        models_dir = root / "models"
        custom_nodes_dir = root / "custom_nodes"
        nodes: list[str] = []
        if custom_nodes_dir.is_dir():
            try:
                nodes = sorted(p.name for p in custom_nodes_dir.iterdir() if p.is_dir())
            except OSError:
                nodes = []
        tools.append(
            {
                "id": "comfyui",
                "name": "ComfyUI",
                "status": "ready",
                "path": str(root),
                "models_dir": str(models_dir),
                "custom_nodes": nodes,
                "version": None,
                "hint": "图像 / 视频 / 3D 工作流运行时",
            }
        )
    else:
        tools.append(
            {
                "id": "comfyui",
                "name": "ComfyUI",
                "status": "missing",
                "path": None,
                "version": None,
                "hint": "安装 ComfyUI（可选，用于图像/视频/3D 模型）",
            }
        )

    gpu = gpu if gpu is not None else detect_hardware()["accelerator"]
    tools.append(
        {
            "id": "cuda",
            "name": "CUDA / NVIDIA 驱动",
            "status": "ready" if gpu.get("has_cuda") else "missing",
            "path": None,
            "version": gpu.get("cuda_version") or gpu.get("driver_version"),
            "hint": (
                "NVIDIA GPU 加速；显存决定可加载的模型规模"
                if gpu.get("has_cuda")
                else "本版仅支持 NVIDIA CUDA；未检测到可用 CUDA GPU，规划按 CPU 模式处理"
            ),
        }
    )
    result = {
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "tools": tools,
        "comfyui_roots": [str(p) for p in comfy_roots],
        "llama_cpp_dir": str(llama_dir) if llama_dir else None,
        "ready_count": sum(1 for t in tools if t["status"] == "ready"),
    }
    logger.info(
        "environment probe finished in %.1f ms: ready=%d/%d",
        (time.perf_counter() - started) * 1000,
        result["ready_count"],
        len(tools),
    )
    return result
