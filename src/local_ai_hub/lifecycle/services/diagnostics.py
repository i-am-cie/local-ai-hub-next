"""System diagnostics: structured health checks with actionable Chinese hints.

Every check is defensive: a failure in one probe degrades only that check to an
``error`` item and never aborts the whole report. No check starts/stops processes,
kills ports or makes long-lived network calls; subprocess/socket probes use short
timeouts and can be skipped in ``quick`` mode.
"""

from __future__ import annotations

import glob
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import sys
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from local_ai_hub.lifecycle.config import APP_VERSION
from local_ai_hub.lifecycle.services.settings_service import configured_comfyui_port

#: Ports we always care about: MCP bridge, Ollama, coding tools, local extras.
_DEFAULT_PROBE_PORTS: tuple[int, ...] = (8765, 11434, 8080, 8081)

#: Short probe timeout so a busy/dead socket never blocks the UI or CLI.
_SOCKET_TIMEOUT = 0.3
_LOG_TAIL_LINES = 40
_LOG_MAX_LINE = 300
_LOG_MAX_FILE_BYTES = 512 * 1024
_DISK_WARN_GB = 20.0
_DISK_ERROR_GB = 5.0

_PORT_STATE_TEXT = {"free": "空闲", "own": "本服务占用", "occupied": "被占用"}


def _redaction_replacements(paths: Any) -> list[tuple[str, str]]:
    """Build literal path/host replacements for diagnostic export."""

    pairs: list[tuple[str, str]] = []
    try:
        hostname = platform.node()
    except Exception:  # noqa: BLE001
        hostname = ""
    if hostname:
        pairs.append((hostname, "<HOST>"))
    try:
        home = str(Path.home())
    except Exception:  # noqa: BLE001
        home = ""
    candidates: list[tuple[str, str]] = [(home, "<HOME>")]
    for attr, token in (
        ("data_dir", "<DATA_DIR>"),
        ("logs_dir", "<LOGS_DIR>"),
        ("outputs_dir", "<OUTPUTS_DIR>"),
        ("work_dir", "<WORK_DIR>"),
        ("models_dir", "<MODELS_DIR>"),
    ):
        value = getattr(paths, attr, None)
        if value is not None:
            candidates.append((str(value), token))
    for raw, token in candidates:
        if raw and len(raw) > 2:
            pairs.append((raw, token))
            pairs.append((raw.replace("\\", "\\\\"), token))
            pairs.append((raw.replace("\\", "/"), token))
    # Longest first prevents partial replacement of a more specific path.
    pairs.sort(key=lambda item: len(item[0]), reverse=True)
    return pairs


_WIN_ABS_PATH_RE = re.compile(r"(?i)\b[a-z]:[\\/][^\s\"'<>|,;]*")
_UNC_PATH_RE = re.compile(r"\\\\[A-Za-z0-9_.-]+\\[^\s\"'<>|,;]*")

#: Secret-bearing fragments redacted from free diagnostic text. Order matters:
#: explicit headers / provider prefixes / JWTs are masked before the generic
#: ``key=value`` fallback.
_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)([a-z][a-z0-9+.\-]*://)([^/\s@\"']+)@"), r"\1***@"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{8,}"), "Bearer <TOKEN>"),
    (re.compile(r"(?i)\bAuthorization\s*:\s*[^\s,;]+"), "Authorization: <TOKEN>"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{10,}"), "<REDACTED>"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{10,}"), "<REDACTED>"),
    (re.compile(r"\bglpat-[A-Za-z0-9\-_]{10,}"), "<REDACTED>"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"), "<REDACTED>"),
    (re.compile(r"\bsk-[A-Za-z0-9._\-]{10,}"), "<REDACTED>"),
    (re.compile(r"\bsb_(?:secret|publishable)_[A-Za-z0-9\-_]{10,}"), "<REDACTED>"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "<REDACTED>"),
    (
        re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd|key)\s*[:=]\s*[^\s,;\"']+"),
        r"\1=<REDACTED>",
    ),
)


def _redact_diagnostic_text(text: str, replacements: list[tuple[str, str]]) -> str:
    """Redact hostname / user home / absolute local paths and secrets from one string."""

    result = text
    for old, new in replacements:
        if old:
            result = result.replace(old, new)
    result = _WIN_ABS_PATH_RE.sub("<ABS_PATH>", result)
    result = _UNC_PATH_RE.sub("<UNC_PATH>", result)
    for pattern, replacement in _REDACT_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def _redact_diagnostic_obj(value: Any, replacements: list[tuple[str, str]]) -> Any:
    if isinstance(value, str):
        return _redact_diagnostic_text(value, replacements)
    if isinstance(value, list):
        return [_redact_diagnostic_obj(item, replacements) for item in value]
    if isinstance(value, tuple):
        return [_redact_diagnostic_obj(item, replacements) for item in value]
    if isinstance(value, dict):
        return {key: _redact_diagnostic_obj(item, replacements) for key, item in value.items()}
    return value


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _disk_free_gb(path: Path) -> float | None:
    try:
        usage = shutil.disk_usage(str(path))
        return round(usage.free / 1024**3, 2)
    except (OSError, ValueError):
        return None


def _port_bindable(port: int) -> bool:
    """Return True when 127.0.0.1:``port`` can be bound (i.e. it is free)."""

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(_SOCKET_TIMEOUT)
    try:
        sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _tail_lines(path: Path, limit: int = _LOG_TAIL_LINES) -> list[str]:
    """Read the last ``limit`` lines of a text file, tolerating bad encoding."""

    try:
        size = path.stat().st_size
        with open(path, "rb") as handle:
            if size > _LOG_MAX_FILE_BYTES:
                handle.seek(-_LOG_MAX_FILE_BYTES, os.SEEK_END)
            raw = handle.read()
        text = raw.decode("utf-8", errors="replace")
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        return lines[-limit:]
    except OSError:
        return []


def _pe_has_authenticode_table(path: Path) -> bool | None:
    """Return whether a PE file carries an Authenticode certificate table (None on error)."""

    try:
        with open(path, "rb") as handle:
            dos = handle.read(64)
            if len(dos) < 64 or dos[:2] != b"MZ":
                return None
            pe_offset = int.from_bytes(dos[60:64], "little")
            handle.seek(pe_offset)
            header = handle.read(24)
            if len(header) < 24 or header[:4] != b"PE\x00\x00":
                return None
            opt_size = int.from_bytes(header[20:22], "little")
            opt = handle.read(opt_size)
            if len(opt) < 2:
                return None
            magic = int.from_bytes(opt[:2], "little")
            # Data directory index 4 is the Certificate Table (Security Directory).
            dd_offset = 112 if magic == 0x20B else 96
            if len(opt) < dd_offset + 8:
                return None
            cert_size = int.from_bytes(opt[dd_offset + 4 : dd_offset + 8], "little")
            return cert_size > 0
    except OSError:
        return None


def _is_error_line(line: str) -> bool:
    lowered = line.lower()
    return any(mark in lowered for mark in ("error", "traceback", "exception", "failed", "崩溃"))


class DiagnosticsService:
    """Run health checks against the lifecycle container."""

    def __init__(self, container: Any) -> None:
        self.container = container
        self._paths = container.paths

    # ------------------------------------------------------------------ report
    def run(self, refresh: bool = False, quick: bool = False) -> dict[str, Any]:
        checks: list[dict[str, Any]] = []
        for check_id, fn in self._checks(refresh=refresh, quick=quick).items():
            checks.append(self._guard(check_id, fn))

        counts = {"ok": 0, "warn": 0, "error": 0, "info": 0}
        for check in checks:
            counts[check["status"]] = counts.get(check["status"], 0) + 1
        overall = "error" if counts["error"] else ("warn" if counts["warn"] else "ok")
        logs = self._safe_logs_summary()
        return {
            "generated_at": _now_iso(),
            "version": APP_VERSION,
            "overall": overall,
            "counts": counts,
            "checks": checks,
            "logs": logs,
        }

    # ------------------------------------------------------------------ checks
    def _checks(self, *, refresh: bool, quick: bool) -> dict[str, Callable[[], dict[str, Any]]]:
        return {
            "hardware": lambda: self._check_hardware(refresh=refresh),
            "python": lambda: self._check_python(),
            "toolchain": lambda: self._check_toolchain(refresh=refresh, quick=quick),
            "ports": lambda: self._check_ports(),
            "data_dir": lambda: self._check_data_dir(),
            "config": lambda: self._check_config_integrity(),
            "logs": lambda: self._check_logs(),
            "deployments": lambda: self._check_failed_deployments(),
            "code_signing": lambda: self._check_code_signing(),
        }

    _CHECK_META: dict[str, tuple[str, str]] = {
        "hardware": ("硬件与加速器兼容", "硬件"),
        "python": ("Python 解释器", "运行时"),
        "toolchain": ("外部依赖（Git / ffmpeg / Ollama / ComfyUI）", "外部依赖"),
        "ports": ("本地端口占用", "网络端口"),
        "data_dir": ("数据目录与可写性", "数据"),
        "config": ("配置与数据库完整性", "配置"),
        "logs": ("最近错误日志", "日志"),
        "deployments": ("最近失败部署", "部署"),
        "code_signing": ("Windows 代码签名（Authenticode）", "安全"),
    }

    def _guard(self, check_id: str, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        title, category = self._CHECK_META[check_id]
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - one probe failure must not break the report
            return {
                "id": check_id,
                "title": title,
                "category": category,
                "status": "error",
                "summary": "该项探测抛出未处理异常",
                "detail": f"{type(exc).__name__}: {exc}",
                "hint": "请查看本进程日志定位异常；若可复现，请在反馈中附带错误堆栈。",
                "data": None,
            }

    # -- 1. hardware / accelerator + disk ------------------------------------
    def _check_hardware(self, *, refresh: bool) -> dict[str, Any]:
        hw = self.container.snapshot(refresh=refresh)
        acc = dict(hw.accelerator or {})
        compatibility = str(acc.get("compatibility") or "")
        label = str(acc.get("compatibility_label") or "")
        why = acc.get("why") or []
        gpu = str(acc.get("primary_gpu") or "未检测到 AI 加速 GPU")
        vram = acc.get("vram_total_gb")
        ram = (hw.memory or {}).get("total_gb")

        status = "ok"
        hint = ""
        if compatibility == "supported":
            summary = f"CUDA 加速可用：{gpu}（显存 {vram} GB）"
        elif compatibility == "degraded":
            status = "warn"
            summary = f"加速器降级：{gpu} · {label}"
            hint = "按提示更新 NVIDIA 驱动或改用 CPU 小模型；非 NVIDIA 显卡在 Windows 下不保证 CUDA 链路。"
        else:
            status = "warn"
            summary = f"未识别到可用加速器：{gpu}"
            hint = "当前仅建议运行 CPU 可承载的小参数量量化模型；如装有独显，请检查驱动是否正常安装。"

        # Disk free space on the data-disk mount.
        data_disk = None
        try:
            from local_ai_hub.lifecycle.core.hardware import pick_data_disk

            data_disk = pick_data_disk(hw.disks, self._paths.data_dir)
        except Exception:  # noqa: BLE001
            data_disk = None
        disk_free = None
        disk_mount = ""
        if data_disk:
            disk_free = data_disk.get("free_gb")
            disk_mount = str(data_disk.get("mount") or "")
        if disk_free is None:
            disk_free = _disk_free_gb(self._paths.data_dir)

        disk_note = ""
        if disk_free is not None:
            if disk_free < _DISK_ERROR_GB:
                status = "error"
                disk_note = f"目标盘 {disk_mount} 仅剩 {disk_free} GB，空间严重不足"
                hint = "请清理磁盘或把数据目录迁移到剩余空间更大的盘后再部署模型。"
            elif disk_free < _DISK_WARN_GB:
                if status != "error":
                    status = "warn"
                disk_note = f"目标盘 {disk_mount} 剩余 {disk_free} GB，偏紧"
                hint = "模型体积较大，建议预留至少 20 GB 以上空闲空间；可先清理旧模型与输出缓存。"
        else:
            disk_note = "未能读取数据目录所在磁盘的剩余空间"

        detail = f"内存 {ram} GB；CPU {((hw.cpu or {}).get('model') or '未知')}；档位 {hw.tier_label or hw.tier}"
        if why:
            detail += "；" + "；".join(str(w) for w in why)
        return {
            "id": "hardware",
            "title": "硬件与加速器兼容",
            "category": "硬件",
            "status": status,
            "summary": summary,
            "detail": (detail + "；" + disk_note).strip("；"),
            "hint": hint,
            "data": {
                "gpu": gpu,
                "vram_total_gb": vram,
                "ram_total_gb": ram,
                "tier": hw.tier,
                "tier_label": hw.tier_label,
                "compatibility": compatibility,
                "disk_mount": disk_mount,
                "disk_free_gb": disk_free,
            },
        }

    # -- 2. python interpreter -----------------------------------------------
    def _check_python(self) -> dict[str, Any]:
        version = sys.version_info
        exe = sys.executable or ""
        version_text = f"{version.major}.{version.minor}.{version.micro}"
        frozen = bool(getattr(sys, "frozen", False))
        exe_name = os.path.basename(exe).lower()

        problems: list[str] = []
        hint = ""
        if (version.major, version.minor) < (3, 11):
            problems.append(f"Python 版本 {version_text} 低于 3.11")
            hint = "请安装 Python 3.11–3.13 并在「模式与开关 → 运行时」指定解释器路径。"
        if frozen and ("localaihub" in exe_name or exe_name.endswith(".exe")):
            problems.append("当前打包程序本身被当作 Python 解释器使用")
            hint = "打包版应在设置中指定一个独立安装的 Python 3.11+ 解释器；当前内置运行时可能无法创建虚拟环境。"

        # Look up a compatible real interpreter without long discovery in quick mode.
        candidate = ""
        candidate_note = ""
        if not problems:
            try:
                from local_ai_hub.lifecycle.deploy import envpython

                candidate = envpython.system_python(min_version=(3, 11))
                candidate_note = "已找到可创建虚拟环境的解释器"
            except RuntimeError as exc:
                problems.append(str(exc))
                hint = str(exc)
            except Exception as exc:  # noqa: BLE001
                candidate_note = f"解释器探测跳过：{type(exc).__name__}"

        status = "error" if problems and "低于" in " ".join(problems) else ("warn" if problems else "ok")
        summary = f"Python {version_text}" + (f" · {exe}" if exe else "")
        detail = candidate_note or "当前进程解释器"
        if candidate:
            detail += f"；候选解释器：{candidate}"
        return {
            "id": "python",
            "title": "Python 解释器",
            "category": "运行时",
            "status": status,
            "summary": summary,
            "detail": detail,
            "hint": hint,
            "data": {
                "version": version_text,
                "executable": exe,
                "frozen": frozen,
                "candidate": candidate,
                "problems": problems,
            },
        }

    # -- 3. external dependencies -------------------------------------------
    def _check_toolchain(self, *, refresh: bool, quick: bool) -> dict[str, Any]:
        if quick:
            return {
                "id": "toolchain",
                "title": "外部依赖（Git / ffmpeg / Ollama / ComfyUI）",
                "category": "外部依赖",
                "status": "info",
                "summary": "快速模式已跳过工具链探测",
                "detail": "完整体检会探测 Git、ffmpeg、Ollama 与本机 ComfyUI。",
                "hint": "去掉 --quick / quick 参数可重新探测外部依赖。",
                "data": {"skipped": True},
            }

        tools = self.container.toolchain(refresh=refresh) or []
        missing = [t for t in tools if t.get("status") in {"missing", "error"}]
        ready = [t for t in tools if t.get("status") == "ready"]
        warn = [t for t in tools if t.get("status") == "warn"]

        comfy: dict[str, Any] = {}
        comfy_note = ""
        try:
            comfy = dict(self.container.workbench.comfyui_status() or {})
            if comfy.get("installed"):
                comfy_note = f"ComfyUI 已安装（端口 {comfy.get('port') or '—'}）"
            elif comfy.get("running"):
                comfy_note = "ComfyUI 进程在运行"
            else:
                comfy_note = "未发现本机 ComfyUI 目录"
        except Exception as exc:  # noqa: BLE001
            comfy_note = f"ComfyUI 状态读取失败：{type(exc).__name__}"

        status = "error" if any(t.get("status") == "error" for t in missing) else ("warn" if missing else "ok")
        names = ", ".join(str(t.get("name") or t.get("id")) for t in ready) or "无"
        summary = f"工具链就绪 {len(ready)}/{len(tools)}" + (f"；未就绪 {len(missing)}" if missing else "")
        detail = f"就绪：{names}"
        if warn:
            detail += "；警告：" + ", ".join(str(t.get("name") or t.get("id")) for t in warn)
        detail += f"；{comfy_note}"
        hint = ""
        if missing:
            missing_names = "、".join(str(t.get("name") or t.get("id")) for t in missing)
            hint = f"安装或修复以下组件后重试：{missing_names}。可在对应工具官网下载，或在设置中配置其安装路径。"
        return {
            "id": "toolchain",
            "title": "外部依赖（Git / ffmpeg / Ollama / ComfyUI）",
            "category": "外部依赖",
            "status": status,
            "summary": summary,
            "detail": detail,
            "hint": hint,
            "data": {
                "tools": [
                    {"id": t.get("id"), "name": t.get("name"), "status": t.get("status"), "path": t.get("path")}
                    for t in tools
                ],
                "comfyui": comfy,
            },
        }

    # -- 4. ports ------------------------------------------------------------
    def _check_ports(self) -> dict[str, Any]:
        settings = self.container.settings.get()
        ports: list[dict[str, Any]] = []
        comfy_port = configured_comfyui_port(settings)
        candidates: list[tuple[int, str]] = [(comfy_port, "ComfyUI")]
        for port in _DEFAULT_PROBE_PORTS:
            label = {8765: "MCP 桥", 11434: "Ollama", 8080: "编程接入服务", 8081: "编程接入备用"}[port]
            candidates.append((port, label))

        occupied: list[str] = []
        for port, label in candidates:
            free = _port_bindable(int(port))
            # 8765 is our own MCP bridge: occupied means our service owns it.
            own = port == 8765
            state = "free" if free else ("own" if own else "occupied")
            ports.append({"port": port, "label": label, "state": state})
            if not free and not own:
                occupied.append(f"{label} {port}")

        status = "warn" if occupied else "ok"
        summary = "关键端口均可用" if not occupied else f"端口被占用：{', '.join(occupied)}"
        port_texts = [f"{p['label']} {p['port']}：{_PORT_STATE_TEXT.get(p['state'], p['state'])}" for p in ports]
        detail = "；".join(port_texts)
        hint = ""
        if occupied:
            hint = "被占用的端口可能与其他本地实例冲突；确认无旧进程后可在设置中更换对应端口，不要强行结束未知进程。"
        return {
            "id": "ports",
            "title": "本地端口占用",
            "category": "网络端口",
            "status": status,
            "summary": summary,
            "detail": detail,
            "hint": hint,
            "data": {"ports": ports},
        }

    # -- 5. data directory ---------------------------------------------------
    def _check_data_dir(self) -> dict[str, Any]:
        paths = self._paths
        problems: list[str] = []
        writable = False
        probe_file = paths.data_dir / ".diag-write-test.tmp"
        try:
            paths.data_dir.mkdir(parents=True, exist_ok=True)
            probe_file.write_text("ok", encoding="utf-8")
            _ = probe_file.read_text(encoding="utf-8")
            writable = True
        except OSError as exc:
            problems.append(f"数据目录不可写：{exc}")
        finally:
            with __import__("contextlib").suppress(OSError):
                probe_file.unlink(missing_ok=True)

        if not paths.data_dir.is_dir():
            problems.append("数据目录不存在")

        key_files = {
            "settings.json": paths.settings_file,
            "数据库": paths.db_path,
        }
        missing = [name for name, file in key_files.items() if not file.exists()]
        disk_free = _disk_free_gb(paths.data_dir)

        # Key files (settings.json / SQLite) are created lazily on first save;
        # their absence on a fresh data directory is informational, not a fault.
        if disk_free is not None and disk_free < _DISK_ERROR_GB:
            problems.append(f"磁盘剩余 {disk_free} GB，严重不足")

        status = "error" if problems else ("warn" if not writable else ("info" if missing else "ok"))
        summary = f"数据目录：{paths.data_dir}"
        detail = f"可写：{'是' if writable else '否'}；剩余空间：{disk_free if disk_free is not None else '未知'} GB"
        if missing:
            details_extra = "；尚未创建（首次启动自动初始化）：" + "、".join(missing)
            detail += details_extra
        hint = ""
        if not writable:
            hint = "请检查数据目录的写入权限与磁盘是否只读；必要时更换到其他可写目录。"
        elif missing:
            hint = "缺少的文件会在首次启动时自动重建；若反复出现，请从备份恢复配置与数据库。"
        return {
            "id": "data_dir",
            "title": "数据目录与可写性",
            "category": "数据",
            "status": status,
            "summary": summary,
            "detail": detail,
            "hint": hint,
            "data": {
                "data_dir": str(paths.data_dir),
                "writable": writable,
                "disk_free_gb": disk_free,
                "missing_files": missing,
                "problems": problems,
            },
        }

    # -- 6. config integrity --------------------------------------------------
    def _check_config_integrity(self) -> dict[str, Any]:
        problems: list[str] = []
        warnings: list[str] = []

        # settings.json parse: SettingsService already falls back to defaults and
        # archives a corrupt copy; detect those archives on disk.
        settings_file = self._paths.settings_file
        corrupt = sorted(settings_file.parent.glob("settings.json.corrupt-*"))
        if corrupt:
            warnings.append(f"发现 {len(corrupt)} 个损坏配置备份（settings.json.corrupt-*）")
        try:
            raw = json.loads(settings_file.read_text(encoding="utf-8")) if settings_file.exists() else {}
            if not isinstance(raw, dict):
                problems.append("settings.json 根节点不是对象")
        except json.JSONDecodeError as exc:
            problems.append(f"settings.json 解析失败：{exc}")
        except OSError as exc:
            warnings.append(f"settings.json 读取失败：{exc}")

        # Catalog validation.
        try:
            catalog = self.container.catalog
            issues = catalog.validate(catalog.data) if hasattr(catalog, "validate") else []
            if issues:
                problems.append("模型目录校验未通过：" + "；".join(issues[:3]))
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"目录校验异常：{type(exc).__name__}: {exc}")

        # SQLite integrity check over a read-only connection, never touching the
        # live store connection/lock.
        db = self._paths.db_path
        db_state = "未创建"
        if db.exists():
            try:
                uri = f"file:{db}?mode=ro"
                conn = sqlite3.connect(uri, uri=True)
                try:
                    row = conn.execute("PRAGMA integrity_check").fetchone()
                    result = str(row[0]) if row else ""
                    if result != "ok":
                        problems.append(f"数据库完整性检查未通过：{result}")
                        db_state = "异常"
                    else:
                        db_state = "完整"
                finally:
                    conn.close()
            except sqlite3.Error as exc:
                problems.append(f"数据库只读校验失败：{exc}")
                db_state = "校验失败"
        else:
            db_state = "未创建（首次启动后生成）"

        # Cached plan / scan / discovery cache parseability (informational).
        for label, file in (
            ("目录缓存", self._paths.discovery_cache_file),
            ("最近方案", self._paths.last_plan_file),
            ("最近扫描", self._paths.last_scan_file),
        ):
            if file.exists():
                try:
                    json.loads(file.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    warnings.append(f"{label}缓存已损坏：{file.name}")

        status = "error" if problems else ("warn" if warnings else "ok")
        summary = "配置与数据库结构正常" if status == "ok" else "配置或数据库存在问题"
        detail = f"数据库：{db_state}"
        if problems:
            detail += "；问题：" + "；".join(problems)
        if warnings:
            detail += "；提示：" + "；".join(warnings)
        hint = ""
        if problems:
            hint = "优先恢复最近一次配置/数据库备份；若数据库损坏，启动时会自动归档坏文件并重建空库。"
        elif warnings:
            hint = "这些是提示性问题，通常不影响使用；可在备份恢复后清理旧的损坏副本。"
        return {
            "id": "config",
            "title": "配置与数据库完整性",
            "category": "配置",
            "status": status,
            "summary": summary,
            "detail": detail,
            "hint": hint,
            "data": {"db_state": db_state, "problems": problems, "warnings": warnings},
        }

    # -- 7. recent logs ------------------------------------------------------
    def _check_logs(self) -> dict[str, Any]:
        summary = self._safe_logs_summary()
        files = summary.get("files") or []
        error_count = int(summary.get("error_lines", 0))
        if not files:
            return {
                "id": "logs",
                "title": "最近错误日志",
                "category": "日志",
                "status": "info",
                "summary": "暂无日志文件",
                "detail": "数据目录 logs/ 下还没有崩溃或启动错误记录。",
                "hint": "运行过程中出现崩溃后，可在「系统体检」页面打开日志目录查看详情。",
                "data": {"files": []},
            }
        status = "warn" if error_count else "ok"
        summary_text = f"{len(files)} 个日志文件，{error_count} 条疑似错误记录"
        detail = "；".join(f"{f['name']}（{f['lines']} 行，错误 {f['error_lines']}）" for f in files[:5])
        hint = "按时间最新的崩溃/启动错误优先排查；可在反馈问题时附带这些日志片段。"
        return {
            "id": "logs",
            "title": "最近错误日志",
            "category": "日志",
            "status": status,
            "summary": summary_text,
            "detail": detail,
            "hint": hint,
            "data": {"files": files},
        }

    # -- 8. failed deployments -----------------------------------------------
    def _check_failed_deployments(self) -> dict[str, Any]:
        try:
            deployments = self.container.engine.list_deployments(limit=20) or []
        except Exception as exc:  # noqa: BLE001
            deployments = []
            return {
                "id": "deployments",
                "title": "最近失败部署",
                "category": "部署",
                "status": "warn",
                "summary": "部署记录读取失败",
                "detail": f"{type(exc).__name__}: {exc}",
                "hint": "重启应用后再次体检；若持续失败，请查看部署中心的阶段日志。",
                "data": {"failed": []},
            }

        failed = [d for d in deployments if str(d.get("status")) == "failed"]
        if not failed:
            return {
                "id": "deployments",
                "title": "最近失败部署",
                "category": "部署",
                "status": "ok",
                "summary": "最近 20 次部署无失败记录",
                "detail": "未发现状态为 failed 的部署任务。",
                "hint": "",
                "data": {"failed": []},
            }
        detail = "；".join(
            f"{d.get('model_name') or d.get('model_id')}（{d.get('id')}）：{d.get('error') or '无错误信息'}"
            for d in failed[:5]
        )
        return {
            "id": "deployments",
            "title": "最近失败部署",
            "category": "部署",
            "status": "warn",
            "summary": f"最近有 {len(failed)} 次部署失败",
            "detail": detail,
            "hint": "进入「部署中心」查看对应任务的阶段日志；常见原因是磁盘不足、网络/下载源不通或依赖缺失。",
            "data": {"failed": failed},
        }

    # -- 9. code signing (honest external limitation) -------------------------
    def _check_code_signing(self) -> dict[str, Any]:
        frozen = bool(getattr(sys, "frozen", False))
        exe = Path(sys.executable)
        if sys.platform != "win32" or not frozen:
            return {
                "id": "code_signing",
                "title": "Windows 代码签名（Authenticode）",
                "category": "安全",
                "status": "info",
                "summary": "当前为源码/非 Windows 运行，不适用 Authenticode 检查",
                "detail": "安装版 EXE 才会检查 Windows 代码签名证书。",
                "hint": "安装版启动后会在诊断页显示 Windows Authenticode 签名检查结果；当前源码模式无需处理。",
                "data": {"frozen": frozen, "signed": None, "authenticode_available": False},
            }
        has_cert = _pe_has_authenticode_table(exe)
        if has_cert:
            return {
                "id": "code_signing",
                "title": "Windows 代码签名（Authenticode）",
                "category": "安全",
                "status": "ok",
                "summary": "检测到 EXE 带有 Authenticode 签名表",
                "detail": "仍以 Windows 证书链验证结果为准；更新包另有 Ed25519 清单签名与 SHA-256 校验。",
                "hint": "",
                "data": {"frozen": True, "signed": True, "authenticode_available": True},
            }
        return {
            "id": "code_signing",
            "title": "Windows 代码签名（Authenticode）",
            "category": "安全",
            "status": "warn",
            "summary": "安装包未做 Windows Authenticode 代码签名（缺商业证书）",
            "detail": (
                "当前发行包没有购买/配置 Authenticode 代码签名证书，SmartScreen 可能提示“未知发布者”。"
                "这是外部证书条件限制，不是程序缺陷；安装包完整性由 Ed25519 签名清单与 SHA-256 校验保障。"
            ),
            "hint": "遇到 SmartScreen 提示时请核对 SHA-256 与 GitHub Release 公布值；不要关闭系统安全防护。",
            "data": {"frozen": True, "signed": False, "authenticode_available": False, "external_limitation": True},
        }

    # ------------------------------------------------------------------ logs
    def _safe_logs_summary(self) -> dict[str, Any]:
        try:
            return self._logs_summary()
        except Exception:  # noqa: BLE001
            return {"files": [], "error_lines": 0, "entries": []}

    def _logs_summary(self) -> dict[str, Any]:
        logs_dir = self._paths.logs_dir
        patterns = ["*.log", "desktop-crash.log", "startup-error.txt", "launcher-error.txt"]
        seen: set[str] = set()
        files: list[dict[str, Any]] = []
        entries: list[dict[str, Any]] = []
        total_errors = 0
        for pattern in patterns:
            for raw in glob.glob(str(logs_dir / pattern)):
                path = Path(raw)
                if not path.is_file() or str(path) in seen:
                    continue
                seen.add(str(path))
                lines = _tail_lines(path)
                error_lines = [line for line in lines if _is_error_line(line)]
                total_errors += len(error_lines)
                clipped = [line[:_LOG_MAX_LINE] for line in lines[-5:]]
                files.append(
                    {
                        "name": path.name,
                        "path": str(path),
                        "lines": len(lines),
                        "error_lines": len(error_lines),
                        "size_bytes": path.stat().st_size,
                    }
                )
                entries.append({"name": path.name, "tail": clipped})
        files.sort(key=lambda f: f["error_lines"], reverse=True)
        return {"files": files, "error_lines": total_errors, "entries": entries}

    # ------------------------------------------------------ 诊断包导出
    def export_bundle_zip(self, path: Path | str) -> Path:
        """把脱敏诊断报告 + 日志尾部 + 系统摘要打包为 zip。

        返回写入的 zip 路径。日志只保留尾部、不打包原始大文件。
        """

        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        raw_report = self.run(refresh=True)
        replacements = _redaction_replacements(self._paths)
        report = _redact_diagnostic_obj(raw_report, replacements)

        system_info = {
            "app_version": APP_VERSION,
            "python": sys.version.split()[0],
            "platform": _redact_diagnostic_text(platform.platform(), replacements),
            "architecture": platform.machine(),
            "hostname": "<HOST>",
            "hostname_redacted": True,
            "paths_redacted": True,
            "redaction_note": "已脱敏主机名、用户名目录与绝对路径；仅供排查问题使用。",
            "generated_at": _now_iso(),
        }

        logs = raw_report.get("logs") or {}
        log_entries = logs.get("entries") or []

        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("diagnostic-report.json", json.dumps(report, ensure_ascii=False, indent=2))
            archive.writestr("system-info.json", json.dumps(system_info, ensure_ascii=False, indent=2))
            for entry in log_entries:
                name = str(entry.get("name") or "log")
                safe_tail = _redact_diagnostic_obj(list(entry.get("tail") or []), replacements)
                archive.writestr(f"logs/{name}", "\n".join(str(line) for line in safe_tail))
        return target

    # ------------------------------------------------------ 数据目录迁移
    #: 复制时跳过的 SQLite 侧车 / 锁 / 临时文件。
    _MIGRATION_SKIP_SUFFIXES = (".wal", ".shm", ".lock", ".tmp")
    _MIGRATION_KEY_FILES = ("settings.json", "local_ai_hub.db")

    def migrate_data_dir(
        self,
        target: Path | str,
        *,
        progress_cb: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """把当前数据目录复制到新位置并校验；不删除旧目录、不改运行中的指向。

        现有配置机制只支持显式参数 / ``LAH_DATA_DIR`` 环境变量，没有持久化的
        「当前数据目录」指针；因此本方法完成复制 + 校验 + 写入迁移指针文件，
        切换方式在返回结果与界面提示中说明。失败时清理半成品目标目录，旧目录
        保持原样。
        """

        source = Path(self._paths.data_dir).resolve(strict=False)
        destination = Path(target).expanduser().resolve(strict=False)
        if destination == source:
            raise ValueError("目标目录与当前数据目录相同")
        if destination.is_relative_to(source):
            raise ValueError("目标目录不能位于当前数据目录内部")

        def _progress(message: str) -> None:
            if progress_cb is not None:
                progress_cb(message)

        copied = 0
        skipped: list[str] = []
        try:
            _progress("正在复制数据目录…")
            for root, _dirs, files in os.walk(source):
                rel_root = Path(root).relative_to(source)
                dest_root = destination / rel_root
                dest_root.mkdir(parents=True, exist_ok=True)
                for name in files:
                    src_file = Path(root) / name
                    if name.endswith(self._MIGRATION_SKIP_SUFFIXES):
                        skipped.append(str(src_file.relative_to(source)))
                        continue
                    dest_file = dest_root / name
                    shutil.copy2(src_file, dest_file)
                    copied += 1
            _progress("正在校验复制结果…")

            existing_key_files = [name for name in self._MIGRATION_KEY_FILES if (source / name).is_file()]
            missing = [name for name in existing_key_files if not (destination / name).is_file()]
            if missing:
                raise FileNotFoundError(f"关键文件缺失：{', '.join(missing)}")
            if not existing_key_files and copied == 0:
                raise FileNotFoundError("源数据目录为空，未发现可迁移的关键文件")

            switch_applied = self._apply_data_dir_switch(destination)
            note = (
                "重启应用后自动使用新目录；旧目录保留，可手动删除。"
                if switch_applied
                else "启动时通过 LAH_DATA_DIR 环境变量或 --data-dir 指向该目录；旧目录保留。"
            )
            pointer = {
                "target": str(destination),
                "written_at": _now_iso(),
                "switch_applied": switch_applied,
                "note": note,
            }
            (source / "migration-pointer.json").write_text(
                json.dumps(pointer, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            _progress("迁移完成。")
            return {
                "source": str(source),
                "target": str(destination),
                "copied_files": copied,
                "skipped": skipped,
                "verified": True,
                "switch_applied": switch_applied,
                "note": note,
            }
        except Exception:
            shutil.rmtree(destination, ignore_errors=True)
            raise

    @staticmethod
    def _apply_data_dir_switch(destination: Path) -> bool:
        """把安装版（打包运行）的数据目录指向新位置。

        写入 ``HKCU\\Software\\LocalAIHub\\DataDir``，与安装器写入的是同一个值，
        下次启动 ``config.default_data_dir()`` 会直接读取它。源码运行、非 Windows
        或显式设置了 ``LAH_DATA_DIR``（优先级高于注册表）时不改写，返回 False。
        """

        from local_ai_hub.config import is_frozen

        if sys.platform != "win32" or not is_frozen():
            return False
        if os.environ.get("LAH_DATA_DIR", "").strip():
            return False
        try:
            import winreg

            access = winreg.KEY_SET_VALUE
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, r"Software\LocalAIHub", 0, access) as key:
                winreg.SetValueEx(key, "DataDir", 0, winreg.REG_SZ, str(destination))
            return True
        except OSError:
            return False
