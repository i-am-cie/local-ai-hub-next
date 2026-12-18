"""Hardware detection.

Cross-platform, defensive and dependency-light:
- CPU / memory / disks: psutil when available, with stdlib fallbacks.
- NVIDIA GPU / CUDA / driver: ``nvidia-smi``.
- Other GPUs: Windows CIM (PowerShell) / lspci fallback.
Every probe has a timeout and failures degrade gracefully to ``None`` / empty
lists rather than raising, so the API always returns a usable snapshot.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

try:  # pragma: no cover - exercised implicitly on hosts with psutil
    import psutil  # type: ignore
except Exception:  # pragma: no cover
    psutil = None  # type: ignore

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_COMMAND_TIMEOUT = 8.0
_SNAPSHOT_TTL_SECONDS = 5.0

TIER_LABELS = {
    "ultra": "超旗舰级",
    "flagship": "发烧级",
    "high": "高性能级",
    "mainstream": "主流级",
    "entry": "入门级",
    "cpu-only": "纯 CPU 级",
}

TIER_SUMMARIES = {
    "ultra": "可流畅运行 32B+ 大模型与高分辨率视频/3D 生成管线",
    "flagship": "可运行 24B–32B 量化文本模型与大型图像/视频模型",
    "high": "可运行 14B–24B 量化文本模型与 SDXL/FLUX 级图像模型",
    "mainstream": "适合 7B–14B 量化文本模型、SDXL 级图像模型与轻量视频模型",
    "entry": "适合 3B–7B 量化文本模型与 SD 1.5 级轻量图像模型",
    "cpu-only": "无可用 GPU 加速，仅建议运行小参数量量化文本模型",
}


def _run_command(cmd: list[str], timeout: float = _COMMAND_TIMEOUT) -> tuple[int, str, str]:
    """Run a command safely, never raising."""

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except Exception as exc:  # noqa: BLE001 - probe failures are non-fatal
        return -1, "", str(exc)


def _to_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        text = str(value).strip()
        if not text or text.lower() in {"n/a", "[n/a]", "not supported", "unknown"}:
            return None
        return float(text)
    except (TypeError, ValueError):
        return None


def _run_powershell(script: str, timeout: float = 12.0) -> str:
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        return ""
    rc, out, _ = _run_command(
        [exe, "-NoProfile", "-NonInteractive", "-Command", script], timeout=timeout
    )
    return out if rc == 0 else ""


@dataclass
class HardwareSnapshot:
    captured_at: str
    hostname: str
    os_name: str
    os_version: str
    architecture: str
    python_version: str
    cpu: dict[str, Any] = field(default_factory=dict)
    memory: dict[str, Any] = field(default_factory=dict)
    gpus: list[dict[str, Any]] = field(default_factory=list)
    disks: list[dict[str, Any]] = field(default_factory=list)
    accelerator: dict[str, Any] = field(default_factory=dict)
    tier: str = "cpu-only"
    tier_label: str = ""
    summary: str = ""
    max_model_params_b_q4: float = 0.0
    recommendations_hint: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HardwareSnapshot":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})


class HardwareDetector:
    """Collects a hardware snapshot. Safe to call from API threads."""

    def __init__(self, ttl_seconds: float = _SNAPSHOT_TTL_SECONDS):
        self.ttl_seconds = ttl_seconds
        self._cached: HardwareSnapshot | None = None
        self._cached_at: float = 0.0

    # ------------------------------------------------------------------ public
    def detect(self, refresh: bool = False) -> HardwareSnapshot:
        now = time.monotonic()
        if not refresh and self._cached and (now - self._cached_at) < self.ttl_seconds:
            return self._cached
        snapshot = self._collect()
        self._cached = snapshot
        self._cached_at = now
        return snapshot

    # ---------------------------------------------------------------- internal
    def _collect(self) -> HardwareSnapshot:
        cpu = self._detect_cpu()
        memory = self._detect_memory()
        disks = self._detect_disks()
        gpus, cuda_version, driver_version = self._detect_gpus()

        usable = [g for g in gpus if g.get("ai_capable") and g.get("vram_total_gb")]
        primary_gpu = max(usable, key=lambda g: g.get("vram_total_gb") or 0) if usable else None
        vram_gb = float(primary_gpu["vram_total_gb"]) if primary_gpu else 0.0
        vram_free_gb = float(primary_gpu.get("vram_free_gb") or 0) if primary_gpu else 0.0
        ram_gb = float(memory.get("total_gb") or 0.0)
        has_cuda = bool(usable and primary_gpu and primary_gpu.get("vendor") == "nvidia")

        tier = self._classify_tier(vram_gb, ram_gb, has_cuda)
        gpu_name = primary_gpu["name"] if primary_gpu else "未检测到 AI 加速 GPU"
        max_params = round(max(vram_gb * 0.82 / 0.62, 0), 1) if vram_gb else round(ram_gb * 0.5 / 0.62, 1)

        summary = (
            f"{gpu_name}{f' · {vram_gb:.1f} GB 显存' if vram_gb else ''} · {ram_gb:.1f} GB 内存 — "
            f"{TIER_SUMMARIES.get(tier, '')}"
        )

        hints: list[str] = []
        if primary_gpu and vram_gb:
            hints.append(f"显存总量 {vram_gb:.1f} GB，Q4 量化下理论可承载约 {max_params:.0f}B 参数模型")
        if primary_gpu and vram_gb and vram_free_gb < vram_gb * 0.5:
            hints.append(
                f"当前显存仅剩 {vram_free_gb:.1f} GB（已占用 {vram_gb - vram_free_gb:.1f} GB），"
                "部署/推理前建议释放占用显存的进程"
            )
        if has_cuda:
            hints.append(f"CUDA {cuda_version or '未知'} · 驱动 {driver_version or '未知'}")
        elif primary_gpu and primary_gpu.get("vendor") == "amd":
            hints.append("检测到 AMD GPU：可走 ROCm / DirectML 路径，部分工具链需额外配置")
        elif not usable:
            hints.append("未检测到可用的 CUDA GPU，推荐方案将偏向 CPU 可运行的小模型")

        accelerator = {
            "has_cuda": has_cuda,
            "cuda_version": cuda_version,
            "driver_version": driver_version,
            "primary_gpu": gpu_name,
            "vendor": primary_gpu.get("vendor") if primary_gpu else None,
            "vram_total_gb": round(vram_gb, 2),
            "vram_free_gb": round(vram_free_gb, 2),
            "vram_utilization_percent": round(
                (vram_gb - vram_free_gb) / vram_gb * 100, 1
            ) if vram_gb else 0.0,
            "backend": "cuda" if has_cuda else ("rocm" if primary_gpu and primary_gpu.get("vendor") == "amd" else "cpu"),
        }

        return HardwareSnapshot(
            captured_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            hostname=socket.gethostname(),
            os_name=platform.system() or "Unknown",
            os_version=platform.version() or platform.release() or "",
            architecture=platform.machine() or "",
            python_version=platform.python_version(),
            cpu=cpu,
            memory=memory,
            gpus=gpus,
            disks=disks,
            accelerator=accelerator,
            tier=tier,
            tier_label=TIER_LABELS.get(tier, tier),
            summary=summary,
            max_model_params_b_q4=max_params,
            recommendations_hint=hints,
        )

    @staticmethod
    def _classify_tier(vram_gb: float, ram_gb: float, has_cuda: bool) -> str:
        if not has_cuda or vram_gb < 4:
            return "cpu-only"
        if vram_gb >= 32:
            return "ultra"
        if vram_gb >= 24:
            return "flagship"
        if vram_gb >= 16:
            return "high"
        if vram_gb >= 8:
            return "mainstream"
        return "entry"

    # ------------------------------------------------------------------- cpu
    def _detect_cpu(self) -> dict[str, Any]:
        name = platform.processor() or ""
        physical = logical = 0
        freq_mhz: float | None = None
        usage: float | None = None

        if psutil is not None:
            try:
                physical = psutil.cpu_count(logical=False) or 0
                logical = psutil.cpu_count(logical=True) or 0
                freq = psutil.cpu_freq()
                if freq:
                    freq_mhz = round(freq.max or freq.current or 0, 0) or None
                usage = round(psutil.cpu_percent(interval=0.05), 1)
            except Exception:  # noqa: BLE001
                pass

        if os.name == "nt":
            try:
                import winreg

                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
                ) as key:
                    value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                    name = str(value).strip() or name
            except Exception:  # noqa: BLE001
                pass
        elif sys.platform.startswith("linux"):
            try:
                for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.lower().startswith("model name"):
                        name = line.split(":", 1)[1].strip()
                        break
            except Exception:  # noqa: BLE001
                pass
        elif sys.platform == "darwin":
            rc, out, _ = _run_command(["sysctl", "-n", "machdep.cpu.brand_string"], timeout=4)
            if rc == 0 and out:
                name = out

        name = re.sub(r"\s+", " ", name).strip() or "Unknown CPU"
        return {
            "model": name,
            "physical_cores": physical or None,
            "logical_cores": logical or os.cpu_count() or 1,
            "max_clock_mhz": freq_mhz,
            "usage_percent": usage,
        }

    # ---------------------------------------------------------------- memory
    def _detect_memory(self) -> dict[str, Any]:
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
        total = available = None
        if sys.platform.startswith("linux"):
            try:
                info = {}
                for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                    key, _, rest = line.partition(":")
                    info[key.strip()] = rest.strip()
                total_kb = float(info.get("MemTotal", "0 kB").split()[0])
                avail_kb = float(info.get("MemAvailable", "0 kB").split()[0])
                total, available = total_kb / 1024**2, avail_kb / 1024**2
            except Exception:  # noqa: BLE001
                pass
        elif os.name == "nt":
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
        if total is None:
            return {"total_gb": 0.0, "available_gb": 0.0, "used_percent": None}
        return {
            "total_gb": round(total, 2),
            "available_gb": round(available or 0.0, 2),
            "used_percent": round((total - (available or 0.0)) / total * 100, 1) if total else None,
        }

    # ----------------------------------------------------------------- disks
    def _detect_disks(self) -> list[dict[str, Any]]:
        disks: list[dict[str, Any]] = []
        seen: set[str] = set()
        if psutil is not None:
            try:
                partitions = psutil.disk_partitions(all=False)
            except Exception:  # noqa: BLE001
                partitions = []
            for part in partitions:
                if os.name == "nt":
                    opts = (part.opts or "").lower()
                    if "cdrom" in opts or "removable" in opts and "fixed" not in opts:
                        continue
                    if not part.fstype:
                        continue
                try:
                    usage = psutil.disk_usage(part.mountpoint)
                except Exception:  # noqa: BLE001
                    continue
                key = part.mountpoint.lower()
                if key in seen:
                    continue
                seen.add(key)
                if usage.total <= 0:
                    continue
                disks.append(
                    {
                        "mount": part.mountpoint,
                        "device": part.device,
                        "fstype": part.fstype,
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
                        "device": "",
                        "fstype": "",
                        "total_gb": round(usage.total / 1024**3, 1),
                        "free_gb": round(usage.free / 1024**3, 1),
                        "used_percent": round(usage.used / usage.total * 100, 1) if usage.total else 0.0,
                    }
                )
            except Exception:  # noqa: BLE001
                pass
        disks.sort(key=lambda d: d.get("free_gb", 0), reverse=True)
        return disks

    # ------------------------------------------------------------------ gpus
    def _detect_gpus(self) -> tuple[list[dict[str, Any]], str | None, str | None]:
        gpus, cuda_version, driver_version = self._detect_nvidia()
        if gpus:
            return gpus, cuda_version, driver_version
        return self._detect_other_gpus(), None, None

    def _detect_nvidia(self) -> tuple[list[dict[str, Any]], str | None, str | None]:
        smi = shutil.which("nvidia-smi")
        if not smi and os.name == "nt":
            candidate = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe"
            smi = str(candidate) if candidate.exists() else None
        if not smi:
            return [], None, None

        rc, out, _ = _run_command(
            [
                smi,
                "--query-gpu=index,name,memory.total,memory.free,memory.used,driver_version,temperature.gpu,utilization.gpu",
                "--format=csv,noheader,nounits",
            ]
        )
        if rc != 0 or not out:
            return [], None, None

        gpus: list[dict[str, Any]] = []
        for line in out.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 6:
                continue
            total_mb = _to_float(parts[2])
            free_mb = _to_float(parts[3])
            used_mb = _to_float(parts[4])
            # Laptop GPUs often report a few MiB less than the marketed size
            # (e.g. 8151 MiB for an "8 GB" card). Snap the total to the nearest
            # 0.5 GiB so tiering and fit checks reflect the real class.
            vram_total = round(round((total_mb / 1024) * 2) / 2, 2) if total_mb is not None else None
            gpus.append(
                {
                    "index": int(_to_float(parts[0]) or len(gpus)),
                    "name": parts[1],
                    "vendor": "nvidia",
                    "vram_total_gb": vram_total,
                    "vram_free_gb": round(free_mb / 1024, 2) if free_mb is not None else None,
                    "vram_used_gb": round(used_mb / 1024, 2) if used_mb is not None else None,
                    "driver_version": parts[5] or None,
                    "temperature_c": _to_float(parts[6]) if len(parts) > 6 else None,
                    "utilization_percent": _to_float(parts[7]) if len(parts) > 7 else None,
                    "source": "nvidia-smi",
                    "ai_capable": True,
                }
            )
        if not gpus:
            return [], None, None

        cuda_version = None
        rc2, out2, _ = _run_command([smi])
        if rc2 == 0 and out2:
            match = re.search(r"CUDA(?:\s+UMD)?\s+Version:\s*([^\s|]+)", out2)
            if match and match.group(1).lower() not in {"n/a", "not", "unknown", "none"} and re.match(r"^\d", match.group(1)):
                cuda_version = match.group(1)
        if not cuda_version:
            nvcc = shutil.which("nvcc")
            if nvcc:
                rc3, out3, _ = _run_command([nvcc, "--version"], timeout=5)
                if rc3 == 0:
                    match = re.search(r"release\s+([\d.]+)", out3)
                    if match:
                        cuda_version = match.group(1)
        return gpus, cuda_version, gpus[0].get("driver_version")

    def _detect_other_gpus(self) -> list[dict[str, Any]]:
        gpus: list[dict[str, Any]] = []
        if os.name == "nt":
            script = (
                "Get-CimInstance Win32_VideoController | "
                "Select-Object Name,AdapterRAM,DriverVersion | ConvertTo-Json -Compress"
            )
            out = _run_powershell(script)
            if out:
                try:
                    raw = json.loads(out)
                    if isinstance(raw, dict):
                        raw = [raw]
                    for idx, item in enumerate(raw):
                        name = str(item.get("Name") or f"GPU {idx}").strip()
                        vendor = (
                            "nvidia" if "nvidia" in name.lower() else
                            "amd" if ("amd" in name.lower() or "radeon" in name.lower()) else
                            "intel" if "intel" in name.lower() else "other"
                        )
                        vram_bytes = item.get("AdapterRAM") or 0
                        try:
                            vram_gb = round(float(vram_bytes) / 1024**3, 2) if vram_bytes else None
                        except (TypeError, ValueError):
                            vram_gb = None
                        virtual = bool(re.search(r"virtual|remote|parsec|todesk|basic display|meta", name.lower()))
                        gpus.append(
                            {
                                "index": idx,
                                "name": name,
                                "vendor": vendor,
                                "vram_total_gb": vram_gb,
                                "vram_free_gb": None,
                                "vram_used_gb": None,
                                "driver_version": item.get("DriverVersion"),
                                "temperature_c": None,
                                "utilization_percent": None,
                                "source": "win32_videocontroller",
                                "ai_capable": (not virtual) and vendor in {"nvidia", "amd", "intel"} and bool(vram_gb),
                            }
                        )
                    return gpus
                except Exception:  # noqa: BLE001
                    pass
        elif sys.platform.startswith("linux"):
            lspci = shutil.which("lspci")
            if lspci:
                rc, out, _ = _run_command([lspci])
                if rc == 0:
                    for idx, line in enumerate(
                        l for l in out.splitlines() if re.search(r"VGA|3D controller|Display", l, re.I)
                    ):
                        name = line.split(":", 2)[-1].strip()
                        vendor = (
                            "nvidia" if "nvidia" in name.lower() else
                            "amd" if ("amd" in name.lower() or "ati" in name.lower()) else
                            "intel" if "intel" in name.lower() else "other"
                        )
                        gpus.append(
                            {
                                "index": idx,
                                "name": name,
                                "vendor": vendor,
                                "vram_total_gb": None,
                                "vram_free_gb": None,
                                "vram_used_gb": None,
                                "driver_version": None,
                                "temperature_c": None,
                                "utilization_percent": None,
                                "source": "lspci",
                                "ai_capable": vendor in {"nvidia", "amd"},
                            }
                        )
        return gpus


def pick_data_disk(disks: list[dict[str, Any]], data_dir: str | os.PathLike[str]) -> dict[str, Any] | None:
    """Return the disk entry that hosts ``data_dir`` (longest mount-prefix match)."""

    target = os.path.abspath(str(data_dir)).lower().replace("/", os.sep)
    best: dict[str, Any] | None = None
    best_len = -1
    for disk in disks:
        mount = os.path.abspath(disk.get("mount") or "").lower().replace("/", os.sep)
        if not mount:
            continue
        prefix = mount if mount.endswith(os.sep) else mount + os.sep
        if (target + os.sep).startswith(prefix) and len(mount) > best_len:
            best, best_len = disk, len(mount)
    return best or (disks[0] if disks else None)