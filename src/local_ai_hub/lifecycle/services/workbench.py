"""In-app model workbench: text chat via Ollama, image generation via ComfyUI."""

from __future__ import annotations

import concurrent.futures
import contextlib
import copy
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
import urllib.parse
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

try:  # pragma: no cover - psutil is an optional runtime dep
    import psutil  # type: ignore
except Exception:  # pragma: no cover
    psutil = None  # type: ignore

from local_ai_hub.comfy_stacks import (
    QWEN_STACK_DEFAULTS,
    build_qwen_image_graph,
    find_qwen_image_stack,
    inspect_qwen_image_stack,
)
from local_ai_hub.fsutil import atomic_write_json
from local_ai_hub.model_dir_catalog import classify_comfy_folder
from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.core.catalog import ModelCatalog
from local_ai_hub.lifecycle.core.store import ModelStore
from local_ai_hub.lifecycle.core.toolchain import find_comfyui_roots
from local_ai_hub.lifecycle.deploy.context import DeployError
from local_ai_hub.lifecycle.deploy.process_manager import ProcessManager
from local_ai_hub.lifecycle.deploy.runner import (
    http_json,
    http_ok,
    http_request,
    is_comfyui_running,
    port_in_use,
)
from local_ai_hub.lifecycle.services.settings_service import (
    SettingsService,
    coerce_comfyui_port,
    configured_comfyui_endpoint,
    resolve_comfyui_endpoint,
)
from local_ai_hub.winproc import hidden_subprocess_kwargs

WORKBENCH_TYPES = {
    "text": "chat",
    "image": "image",
    "video": "video",
    "3d": "3d",
    "upscale": "upscale",
    "component": "component",
}

# Runtimes that expose an OpenAI-compatible ``/v1/chat/completions`` endpoint
# (llama.cpp llama-server, LM Studio server, vLLM...).  They can be chatted with
# directly once they carry an endpoint.
OPENAI_COMPATIBLE_RUNTIMES = {"llamacpp", "llama.cpp", "lmstudio", "vllm", "openai-compatible", "openai_compatible"}


class WorkbenchError(DeployError):
    """User-facing workbench failure."""


class WorkbenchCancelled(WorkbenchError):
    """Request was cancelled by the user; must not be written to history."""


def _probe_process(pid: int | None) -> dict[str, Any] | None:
    """Inspect a PID and return identity facts (create_time, cmdline, cwd).

    Returns ``None`` when the PID is dead, inaccessible or recycled.  Kept
    separate so tests can monkeypatch it with a fake probe.
    """

    if not pid:
        return None
    if psutil is not None:
        try:
            proc = psutil.Process(int(pid))
            if not proc.is_running() or proc.status() == getattr(psutil, "STATUS_ZOMBIE", 0):
                return None
            cmdline = list(proc.cmdline() or [])
            create_time = float(proc.create_time())
            try:
                cwd = proc.cwd()
            except Exception:  # noqa: BLE001
                cwd = ""
            return {"pid": proc.pid, "create_time": create_time, "cmdline": cmdline, "cwd": cwd}
        except Exception:  # noqa: BLE001
            return None
    try:
        os.kill(int(pid), 0)
        return {"pid": int(pid), "create_time": None, "cmdline": [], "cwd": ""}
    except OSError:
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def openai_chat(
    endpoint: str,
    model_name: str,
    messages: list[dict[str, str]],
    *,
    temperature: float = 0.7,
    max_tokens: int = 1024,
    top_p: float | None = None,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """POST to an OpenAI-compatible ``/v1/chat/completions`` endpoint.

    Returns ``{"content", "thinking", "usage", "raw"}``.  Raises on transport or
    protocol errors (caller wraps them into a user-facing message).
    """

    base = str(endpoint or "").rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    body: dict[str, Any] = {
        "model": model_name,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if top_p is not None:
        body["top_p"] = top_p
    response = http_json(base + "/chat/completions", method="POST", json_body=body, timeout=timeout)
    if not isinstance(response, dict):
        raise WorkbenchError("OpenAI 兼容服务返回了无法解析的响应")
    choices = response.get("choices") or []
    message = (choices[0].get("message") if choices and isinstance(choices[0], dict) else None) or {}
    content = message.get("content") or ""
    if isinstance(content, list):
        content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    if not content:
        # Some llama.cpp builds put reasoning in reasoning_content and keep content empty.
        content = message.get("reasoning_content") or ""
    usage = response.get("usage") or {}
    return {
        "content": str(content or ""),
        "thinking": message.get("reasoning_content") or None,
        "usage": usage,
        "raw": response,
    }


def _fill_template(node: Any, mapping: dict[str, Any]) -> Any:
    """Deep-copy a workflow JSON template, replacing placeholder strings."""

    if isinstance(node, dict):
        return {k: _fill_template(v, mapping) for k, v in node.items()}
    if isinstance(node, list):
        return [_fill_template(v, mapping) for v in node]
    if isinstance(node, str) and node in mapping:
        return mapping[node]
    return copy.deepcopy(node)


class WorkbenchService:
    def __init__(self, paths: AppPaths, store: ModelStore, settings: SettingsService, catalog: ModelCatalog):
        self.paths = paths
        self.store = store
        self.settings = settings
        self.catalog = catalog
        self._proc = ProcessManager()
        self._comfyui_lock = threading.Lock()
        self._gen_lock = threading.Lock()
        self._active_image_runs = 0
        self._releasing = False

    # ------------------------------------------------------------------ helpers
    def _owned_state_file(self) -> Path:
        return self.paths.data_dir / "comfyui_owned.json"

    def _load_owned(self) -> dict[str, Any] | None:
        path = self._owned_state_file()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(raw, dict) or not isinstance(raw.get("pid"), int):
            return None
        return raw

    def _save_owned(self, record: dict[str, Any] | None) -> None:
        path = self._owned_state_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        if record is None:
            try:
                path.unlink()
            except OSError:
                pass
            return
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    @staticmethod
    def _identity_matches(
        record: dict[str, Any],
        probe: dict[str, Any],
        *,
        port: int,
        root: Path | None,
    ) -> tuple[bool, str | None]:
        """Verify a live probe matches the persisted owned record (anti PID reuse)."""

        recorded_create = record.get("create_time")
        if recorded_create is not None and probe.get("create_time") is not None:
            try:
                if abs(float(recorded_create) - float(probe["create_time"])) > 1.5:
                    return False, "进程启动时间与记录不符（PID 可能已被复用）"
            except (TypeError, ValueError):
                return False, "进程启动时间无法校验"
        cmdline = probe.get("cmdline") or []
        cmdline_text = " ".join(cmdline)
        if root is not None:
            root_resolved = str(root.resolve())
            main_py = str((root / "main.py").resolve())
            cwd = str(probe.get("cwd") or "")
            if main_py not in cmdline_text and root_resolved not in cmdline_text and root_resolved != cwd:
                return False, "命令行目录与记录的 ComfyUI 根目录不符"
        if "--port" in cmdline:
            try:
                port_idx = cmdline.index("--port")
                recorded_port = int(cmdline[port_idx + 1])
            except (ValueError, IndexError, TypeError):
                recorded_port = None
            if recorded_port is not None and recorded_port != int(port):
                return False, "命令行端口与记录不符"
        return True, None

    def _has_active_generation(self) -> bool:
        with self._gen_lock:
            if self._active_image_runs > 0:
                return True
        try:
            for gen in self.store.list_generations(limit=20):
                if str(gen.get("status") or "") == "running":
                    return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _shared_comfyui_records(self, endpoint: str) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        normalized = endpoint.rstrip("/")
        try:
            for model in self.store.list_models(status="running"):
                if model.get("runtime") != "comfyui":
                    continue
                # Only managed deployments count as shared users; discovered
                # records are just entry points to an external service.
                if str(model.get("source") or "") != "managed":
                    continue
                if str(model.get("endpoint") or "").rstrip("/") == normalized:
                    records.append(model)
            for deployment in self.store.list_active_deployments():
                if deployment.get("runtime") == "comfyui":
                    records.append(deployment)
        except Exception:  # noqa: BLE001
            pass
        return records

    def _outputs_dir(self) -> Path:
        directory = self.paths.outputs_dir / "workbench"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _workbench_cfg(self) -> dict[str, Any]:
        return self.settings.get().get("workbench") or {}

    @staticmethod
    def _coerce_port(value: Any) -> int:
        return coerce_comfyui_port(value)

    @staticmethod
    def _comfyui_root_from_dir(raw: str | Path | None) -> Path | None:
        if not raw:
            return None
        try:
            candidate = Path(raw).expanduser().resolve()
        except OSError:
            return None
        for probe in (candidate, candidate / "ComfyUI"):
            if (probe / "main.py").is_file() and (probe / "models").is_dir():
                return probe
        return None

    def _find_comfyui_root(self, cfg: dict[str, Any] | None = None) -> tuple[Path | None, str]:
        cfg = cfg if cfg is not None else self._workbench_cfg()
        configured = str(cfg.get("comfyui_dir") or "").strip()
        if configured:
            return self._comfyui_root_from_dir(configured), configured
        extra = (self.settings.get().get("scan") or {}).get("extra_roots") or []
        roots = find_comfyui_roots(self.paths, extra)
        return (roots[0] if roots else None), ""

    @staticmethod
    def _comfyui_python(root: Path | None) -> str | None:
        if root is None:
            return None
        candidates = [
            root.parent / "python_embeded" / "python.exe",
            root / "python_embeded" / "python.exe",
            root / ".venv" / "Scripts" / "python.exe",
            root / ".venv" / "bin" / "python",
            root / "venv" / "Scripts" / "python.exe",
            root / "venv" / "bin" / "python",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        return shutil.which("python") or shutil.which("python3")

    @staticmethod
    def _comfyui_workflow_files(root: Path | None) -> list[dict[str, str]]:
        """Discover workflows across user saves, blueprints, subgraphs and node examples.

        Each entry is ``{"rel", "origin", "path"}``; ``rel`` is the path shown
        in the UI, ``origin`` marks where it was found.
        """

        if root is None:
            return []
        entries: list[dict[str, str]] = []
        suffixes = {".json", ".jsonc"}

        def _add(base: Path, directory: Path, origin: str, *, rel_root: Path | None = None) -> None:
            if not directory.is_dir():
                return
            for path in directory.rglob("*"):
                if path.is_file() and path.suffix.lower() in suffixes:
                    rel = path.relative_to(rel_root or base).as_posix()
                    entries.append({"rel": rel, "origin": origin, "path": str(path)})

        user_base = root / "user" / "default" / "workflows"
        _add(user_base, user_base, "user", rel_root=user_base)
        # Built-in / shipped blueprints (e.g. SeedVR2 upscale, MiniMax H3).
        _add(root, root / "blueprints", "blueprint", rel_root=root)
        # Reusable subgraphs saved under user/default/subgraphs.
        subgraphs = root / "user" / "default" / "subgraphs"
        _add(subgraphs, subgraphs, "subgraph", rel_root=subgraphs)
        # Custom nodes ship ready-made example workflows (e.g. H3 motion context).
        nodes = root / "custom_nodes"
        if nodes.is_dir():
            for path in nodes.glob("*/example_workflows/*.json"):
                if path.is_file():
                    entries.append(
                        {"rel": path.relative_to(root).as_posix(), "origin": "custom_node", "path": str(path)}
                    )
        # De-duplicate by path, keep stable order.
        seen: set[str] = set()
        unique: list[dict[str, str]] = []
        for entry in entries:
            if entry["path"] not in seen:
                seen.add(entry["path"])
                unique.append(entry)
        return sorted(unique, key=lambda item: item["rel"])

    @staticmethod
    def _comfyui_model_files(root: Path | None) -> list[str]:
        """Names of substantial model files under ``ComfyUI/models`` (for capability detection)."""

        if root is None:
            return []
        base = root / "models"
        if not base.is_dir():
            return []
        names: list[str] = []
        try:
            for path in base.rglob("*"):
                if path.is_file() and path.suffix.lower() in {
                    ".safetensors",
                    ".ckpt",
                    ".pt",
                    ".pth",
                    ".gguf",
                    ".onnx",
                    ".bin",
                }:
                    with contextlib.suppress(OSError):
                        if path.stat().st_size >= 16 * 1024 * 1024:
                            names.append(path.name)
                if len(names) >= 80:
                    break
        except OSError:
            return names
        return sorted(set(names))

    @staticmethod
    def _comfyui_checkpoint_files(root: Path | None) -> list[str]:
        """Checkpoint names loadable by ``CheckpointLoaderSimple`` (checkpoints/ relative)."""

        if root is None:
            return []
        base = root / "models" / "checkpoints"
        if not base.is_dir():
            return []
        names: list[str] = []
        try:
            for path in base.rglob("*"):
                if path.is_file() and path.suffix.lower() in {".safetensors", ".ckpt", ".pt", ".pth"}:
                    with contextlib.suppress(OSError):
                        if path.stat().st_size >= 16 * 1024 * 1024:
                            names.append(path.relative_to(base).as_posix())
                if len(names) >= 80:
                    break
        except OSError:
            return names
        return sorted(set(names))

    @staticmethod
    def _netstat_listening_ports() -> list[int]:
        """Fallback listener enumeration via ``netstat -ano`` when psutil misses sockets."""

        if os.name != "nt":
            return []
        try:
            out = subprocess.run(
                ["netstat", "-ano", "-p", "tcp"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                **hidden_subprocess_kwargs(),
            )
        except OSError:
            return []
        ports: list[int] = []
        for line in out.stdout.splitlines():
            if "LISTENING" not in line.upper():
                continue
            parts = line.split()
            local = parts[1] if len(parts) > 1 else ""
            port_text = local.rsplit(":", 1)[-1]
            if port_text.isdigit() and 1024 <= int(port_text) <= 65535:
                ports.append(int(port_text))
        return ports

    @staticmethod
    def _candidate_comfyui_ports(configured: int) -> list[int]:
        """Configured port first, then any local listening port (non-default instances), then common ports."""

        seen: list[int] = [int(configured)]
        discovered: list[int] = []
        if psutil is not None:
            try:
                for conn in psutil.net_connections(kind="tcp"):
                    if conn.status != getattr(psutil, "CONN_LISTEN", "LISTEN"):
                        continue
                    laddr = conn.laddr
                    addr = getattr(laddr, "ip", "") or ""
                    if addr not in {"127.0.0.1", "0.0.0.0", "::", "::1"}:
                        continue
                    port = int(getattr(laddr, "port", 0) or 0)
                    if 1024 <= port <= 65535:
                        discovered.append(port)
                    if len(discovered) >= 24:
                        break
            except Exception:  # noqa: BLE001 - psutil is optional and may deny net access
                discovered = []
        # psutil can enumerate an empty set on some Windows/permission setups;
        # degrade to a netstat snapshot instead of only the common-port table.
        if not discovered:
            discovered = WorkbenchService._netstat_listening_ports()
        for port in discovered:
            if port not in seen:
                seen.append(port)
        for port in (8188, 8189, 8190, 8000, 8088, 8888, 7860):
            if port not in seen:
                seen.append(port)
        return seen[:28]

    def _running_comfyui(self, configured_port: int) -> tuple[bool, int, str]:
        """Locate a running ComfyUI on the configured or any other local listening port."""

        if str(os.environ.get("LAH_DISABLE_NETWORK") or "").strip().lower() in {"1", "true", "yes", "on"}:
            return False, configured_port, f"http://127.0.0.1:{configured_port}"
        candidates = self._candidate_comfyui_ports(configured_port)

        def probe(port: int) -> tuple[int, bool]:
            endpoint = f"http://127.0.0.1:{port}"
            try:
                if port == configured_port:
                    # Explicitly configured port keeps the fast health-check path.
                    return port, bool(http_ok(endpoint + "/system_stats", timeout=0.8))
                # Arbitrary listening ports belong to unrelated programs (QQ, chat
                # clients, dev servers) that may answer 200 on every path: require
                # a genuine ComfyUI /system_stats payload before calling it ComfyUI.
                return port, bool(is_comfyui_running(endpoint, timeout=0.45))
            except Exception:  # noqa: BLE001 - probe failures are simply "not here"
                return port, False

        # Probe concurrently: sequential probes on closed/filtered local ports added up to >10s per call.
        results: dict[int, bool] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(12, max(1, len(candidates)))) as pool:
            futures = [pool.submit(probe, port) for port in candidates]
            for future in concurrent.futures.as_completed(futures):
                port, ok = future.result()
                results[port] = ok
                if ok and port == configured_port:
                    break
        for port in candidates:
            if results.get(port):
                return True, port, f"http://127.0.0.1:{port}"
        return False, configured_port, f"http://127.0.0.1:{configured_port}"

    @staticmethod
    def _read_log_tail(path: Path, limit: int = 800) -> str:
        try:
            data = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return data.strip()[-limit:]

    def comfyui_status(self) -> dict[str, Any]:
        """Report local ComfyUI availability, ownership and detected workflows."""

        cfg = self._workbench_cfg()
        port, endpoint = configured_comfyui_endpoint({"workbench": cfg})
        root, configured_dir = self._find_comfyui_root(cfg)
        running, port, endpoint = self._running_comfyui(port)
        workflow_entries = self._comfyui_workflow_files(root)
        workflows = [entry["rel"] for entry in workflow_entries]
        workflows_dir = root / "user" / "default" / "workflows" if root else None
        python_exe = self._comfyui_python(root) if root else None
        models = self._comfyui_model_files(root)
        checkpoint_models = self._comfyui_checkpoint_files(root)

        owned = self._load_owned()
        owned_state = "none"  # none | owned | stale | external
        owned_pid: int | None = None
        owned_port: int | None = None
        owned_url = ""
        owned_root = ""
        started_at = ""
        legacy_owned = False
        stale_reason: str | None = None

        if owned:
            probe = _probe_process(owned.get("pid"))
            owned_port = int(owned.get("port") or port)
            owned_url = f"http://127.0.0.1:{owned_port}"
            owned_root = str(owned.get("root") or "")
            started_at = str(owned.get("started_at") or "")
            if probe is None:
                self._save_owned(None)
                owned_state = "stale"
                stale_reason = "记录的进程已不在运行"
            else:
                record_root = Path(owned.get("root") or "") if owned.get("root") else root
                match, reason = self._identity_matches(owned, probe, port=owned_port, root=record_root)
                if not match:
                    self._save_owned(None)
                    owned_state = "stale"
                    stale_reason = reason
                else:
                    owned_state = "owned"
                    owned_pid = owned["pid"]
                    legacy_owned = owned_port != int(port)

        stale_record = owned_state == "stale"
        if running and owned_state != "owned":
            owned_state = "external"

        if owned_state == "external":
            stop_blocked_reason: str | None = "external"
        elif stale_record:
            stop_blocked_reason = "stale_record"
        else:
            stop_blocked_reason = None

        return {
            "available": bool(running or root),
            "installed": root is not None,
            "running": running,
            "root": str(root) if root else "",
            "port": port,
            "endpoint": endpoint,
            "url": endpoint,
            "configured_dir": configured_dir,
            "configured_missing": bool(configured_dir and root is None),
            "workflows_dir": str(workflows_dir) if workflows_dir and workflows_dir.is_dir() else "",
            "workflow_count": len(workflows),
            "workflows": workflows[:12],
            "workflow_entries": workflow_entries,
            "models": models,
            "checkpoint_models": checkpoint_models,
            "model_count": len(models),
            "autostart": bool(cfg.get("comfyui_autostart", True)),
            "python": python_exe or "",
            "log_path": str(self.paths.logs_dir / f"comfyui-{port}.log"),
            # Ownership / stopability fields
            "owned": owned_state == "owned",
            "owned_pid": owned_pid,
            "owned_port": owned_port,
            "owned_url": owned_url,
            "owned_root": owned_root,
            "started_at": started_at,
            "legacy_owned": legacy_owned,
            "owned_running_elsewhere": legacy_owned,
            "stale_record": stale_record,
            "stale_reason": stale_reason,
            "can_stop": owned_state == "owned",
            "stop_blocked_reason": stop_blocked_reason,
        }

    def enter_comfyui(self, wait_seconds: float | None = None) -> dict[str, Any]:
        """Start local ComfyUI when needed and return the URL for comic creation."""

        with self._comfyui_lock:
            status = self.comfyui_status()
            if status.get("owned") and status.get("owned_running_elsewhere"):
                raise WorkbenchError(
                    f"检测到本工作台之前启动的 ComfyUI 仍在旧端口 {status['owned_port']} 运行（{status['owned_url']}）。"
                    "请先在工作台点击「停止 ComfyUI」释放显存，再按新端口启动，避免重复拉起第二个实例。"
                )
            if status["running"]:
                return {**status, "started": False, "pid": None}
            if not status["installed"]:
                if status["configured_missing"]:
                    raise WorkbenchError(
                        f"设置的 ComfyUI 目录无效：{status['configured_dir']}。请确认目录下包含 main.py 与 models 文件夹，"
                        "或在「模式与开关 → 工作台配置」中修正。"
                    )
                raise WorkbenchError(
                    "未检测到本机 ComfyUI。请在「模式与开关 → 工作台配置」中填写 ComfyUI 目录（包含 main.py 的文件夹），"
                    "或在「本机扫描」中配置后再试。"
                )
            if not status["autostart"]:
                raise WorkbenchError(
                    f"ComfyUI 当前未运行，且「自动启动 ComfyUI」已关闭。请先手动启动 ComfyUI（{status['root']}），"
                    "或开启自动启动后再试。"
                )
            root = Path(status["root"])
            python_exe = status.get("python") or ""
            if not python_exe:
                raise WorkbenchError(
                    "未找到可用的 Python 解释器来启动 ComfyUI。请确认便携版包含 python_embeded/python.exe，"
                    "或为源码版创建虚拟环境。"
                )
            port = int(status["port"])
            if port_in_use(port):
                raise WorkbenchError(
                    f"端口 {port} 已被占用，但未响应 ComfyUI 健康检查。请关闭占用该端口的程序，"
                    "或在「模式与开关 → 工作台配置」中修改 ComfyUI 端口。"
                )
            endpoint = f"http://127.0.0.1:{port}"
            portable = (root.parent / "python_embeded" / "python.exe").is_file()
            configured_args = self._workbench_cfg().get("comfyui_extra_args")
            if isinstance(configured_args, list) and configured_args:
                extra_args = [str(a) for a in configured_args if str(a).strip()]
            elif portable:
                # Portable embeded Python: match the machine's manual launch
                # (reserve-vram 0 + sage attention); configurable via settings.
                extra_args = ["--reserve-vram", "0", "--use-sage-attention"]
            else:
                extra_args = []
            args = [
                python_exe,
                "-s",
                str(root / "main.py"),
                "--port",
                str(port),
                "--listen",
                "127.0.0.1",
                "--cache-none",
                *extra_args,
            ]
            if portable:
                args.extend(["--windows-standalone-build", "--disable-auto-launch"])
            log_path = self.paths.logs_dir / f"comfyui-{port}.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            key = f"comfyui-{port}"
            pid = self._proc.start_background(key, args, cwd=str(root), log_path=str(log_path))
            started_ok = False

            def _reap_started() -> None:
                # 启动失败/超时不留后台僵尸进程：只回收刚由本进程拉起的句柄。
                try:
                    self._proc.stop_key(key)
                except Exception:  # noqa: BLE001 - 清理失败不阻断原始错误
                    pass

            probe = _probe_process(pid)
            owned_record: dict[str, Any] = {
                "pid": pid,
                "create_time": (probe or {}).get("create_time") or time.time(),
                "root": str(root.resolve()),
                "port": port,
                "endpoint": endpoint,
                "started_at": _now_iso(),
                "cmdline": args,
                "key": key,
            }
            timeout = float(wait_seconds) if wait_seconds is not None else 300.0
            deadline = time.monotonic() + max(0.2, timeout)
            try:
                while time.monotonic() < deadline:
                    if http_ok(endpoint + "/system_stats", timeout=1.0):
                        self._save_owned(owned_record)
                        started_ok = True
                        result = dict(status)
                        result.update(
                            {
                                "running": True,
                                "started": True,
                                "pid": pid,
                                "endpoint": endpoint,
                                "url": endpoint,
                                "log_path": str(log_path),
                                "owned": True,
                                "owned_pid": pid,
                                "owned_port": port,
                                "owned_url": endpoint,
                                "owned_root": str(root.resolve()),
                                "legacy_owned": False,
                                "owned_running_elsewhere": False,
                                "can_stop": True,
                                "stop_blocked_reason": None,
                            }
                        )
                        return result
                    if not self._proc.is_running(key):
                        tail = self._read_log_tail(log_path)
                        detail = f"\n最近日志：\n{tail}" if tail else ""
                        raise WorkbenchError(f"ComfyUI 启动失败，进程已提前退出。日志：{log_path}{detail}")
                    time.sleep(0.5)
                raise WorkbenchError(f"ComfyUI 启动超时（{int(timeout)} 秒），请查看日志：{log_path}")
            finally:
                if not started_ok:
                    _reap_started()

    def stop_comfyui(self) -> dict[str, Any]:
        """Stop only the ComfyUI instance this workbench owns and identity-verifies.

        External / manually started services, stale PIDs and identity mismatches
        are never signalled.  Idempotent and guarded against enter/run races.
        """

        with self._comfyui_lock:
            owned = self._load_owned()
            if not owned:
                return {
                    "stopped": False,
                    "status": "not_owned",
                    "detail": "没有由本工作台启动的 ComfyUI 实例，未停止任何进程。",
                    "can_stop": False,
                    "port": None,
                    "pid": None,
                }
            probe = _probe_process(owned.get("pid"))
            owned_port = int(owned.get("port") or 0)
            owned_root = Path(owned.get("root") or "") if owned.get("root") else None
            endpoint = f"http://127.0.0.1:{owned_port}"
            if probe is None:
                self._save_owned(None)
                return {
                    "stopped": False,
                    "status": "stale",
                    "detail": "记录的进程已不在运行，已清理陈旧记录。",
                    "can_stop": False,
                    "port": owned_port,
                    "pid": owned.get("pid"),
                }
            match, reason = self._identity_matches(owned, probe, port=owned_port, root=owned_root)
            if not match:
                self._save_owned(None)
                return {
                    "stopped": False,
                    "status": "stale",
                    "detail": f"进程身份校验未通过（{reason}），未发送停止信号，已清理陈旧记录。",
                    "can_stop": False,
                    "port": owned_port,
                    "pid": owned.get("pid"),
                }
            # Atomically mark releasing and snapshot the in-memory run count so a
            # new generation cannot slip in after this decision. The releasing
            # flag is always reset in finally so an exception cannot wedge it.
            with self._gen_lock:
                self._releasing = True
                active_runs = self._active_image_runs
            try:
                # In-flight runs plus any persisted `running` generation record
                # (survives a process restart) both block the stop.
                if active_runs > 0 or self._has_active_generation():
                    return {
                        "stopped": False,
                        "status": "blocked",
                        "detail": "当前有图像生成任务进行中，请等待完成后再停止 ComfyUI。",
                        "can_stop": False,
                        "port": owned_port,
                        "pid": owned["pid"],
                    }
                shared = self._shared_comfyui_records(endpoint)
                if shared:
                    names = "、".join(str(m.get("name") or m.get("uid")) for m in shared[:3])
                    return {
                        "stopped": False,
                        "status": "blocked",
                        "detail": f"仍有其他 ComfyUI 模型（{names}）在共享该服务，未停止进程。",
                        "can_stop": False,
                        "port": owned_port,
                        "pid": owned["pid"],
                    }
                key = owned.get("key") or f"comfyui-{owned_port}"
                handle = getattr(self._proc, "_procs", None)
                handle_proc = handle.get(key) if handle else None
                use_handle = handle_proc is not None and int(handle_proc.pid) == int(owned["pid"])
                stopped = self._proc.stop_key(key) if use_handle else self._proc.stop_pid(owned["pid"])
                self._save_owned(None)
                return {
                    "stopped": stopped,
                    "status": "stopped" if stopped else "stop_failed",
                    "detail": "ComfyUI 已停止，显存已释放。" if stopped else "停止进程失败，请手动结束该进程。",
                    "can_stop": False,
                    "port": owned_port,
                    "pid": owned["pid"],
                }
            finally:
                self._releasing = False

    def _catalog_workbench(self, model_id: str | None) -> dict[str, Any]:
        if not model_id:
            return {}
        try:
            model = self.catalog.require(model_id)
        except KeyError:
            return {}
        return model.get("workbench") or {}

    @staticmethod
    def _comfy_filename(record: dict[str, Any]) -> str:
        meta = record.get("metadata") or {}
        raw = str(
            meta.get("file_name")
            or record.get("runtime_model")
            or meta.get("checkpoint_name")
            or record.get("model_id")
            or record.get("name")
            or ""
        ).strip()
        return Path(raw).name if raw else ""

    @staticmethod
    def _effective_category(record: dict[str, Any]) -> str:
        """Category corrected by the current classifier for ComfyUI records.

        Discovery records created by older versions kept ``direct3d`` /
        ``pixal3d`` / ``sdforcer`` diffusion weights under ``image``; the
        workbench re-derives the category from the folder + filename so those
        entries immediately leave the image picker without waiting for a
        rescan.
        """

        stored = str(record.get("category") or "")
        meta = record.get("metadata") or {}
        folder = str(meta.get("folder") or "").strip()
        if record.get("runtime") == "comfyui" and folder:
            inferred = classify_comfy_folder(folder, WorkbenchService._comfy_filename(record))
            if inferred and inferred != "other":
                return inferred
        return stored

    @staticmethod
    def _workbench_type(record: dict[str, Any]) -> str:
        meta = record.get("metadata") or {}
        if meta.get("workbench_type"):
            return str(meta["workbench_type"])
        category = WorkbenchService._effective_category(record)
        if category == "audio":
            return "audio"
        # Never default unknown categories (upscale / component / other) to
        # "chat": that made chat providers mistake RealESRGAN or VAE files for
        # text models.
        return WORKBENCH_TYPES.get(category, "other")

    def _resolve_comfy_models_dir(self, record: dict[str, Any]) -> Path | None:
        meta = record.get("metadata") or {}
        root = str(meta.get("comfyui_root") or "").strip()
        if root:
            candidate = Path(root) / "models"
            if candidate.is_dir():
                return candidate
        install = str(record.get("install_path") or "").strip()
        if install:
            install_path = Path(install)
            for cand in [install_path, *install_path.parents]:
                if cand.name.lower() == "models" and cand.is_dir():
                    return cand
        root_path, _configured = self._find_comfyui_root()
        return (root_path / "models") if root_path else None

    def _support_image(
        self,
        record: dict[str, Any],
        stack_cache: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[bool, str | None, str]:
        """Support check for ComfyUI image models plus plain simple-mode advice."""

        meta = record.get("metadata") or {}
        if meta.get("checkpoint_name"):
            return True, None, ""
        folder = str(meta.get("folder") or "").strip()
        if folder not in {"diffusion_models", "unet"}:
            if meta.get("needs_workflow_template"):
                return (
                    False,
                    "该模型需要 ComfyUI 工作流模板（高级模式）才能出图；位于 checkpoints 目录的模型可直接使用。",
                    "",
                )
            return False, "未找到 ComfyUI checkpoint 名称，无法提交默认文生图工作流。", ""
        filename = self._comfy_filename(record)
        low = filename.lower()
        if any(tok in low for tok in ("edit", "i2i", "2511", "inpaint", "kontext")):
            return (
                False,
                f"这是图像编辑模型（{filename}），需要输入原图才能编辑；当前工作台的文生图只支持 checkpoints 通用模型与本机 Qwen-Image 2.1 自动组图。",
                "这是图像编辑模型，需要先选一张原图才能修改；当前画图页只能按文字从零生成图片，可以到「AI 漫剧」或专业模式里使用。",
            )
        if low.endswith(".gguf"):
            return (
                False,
                f"该模型是 GGUF 扩散权重（{filename}），需要自定义 GGUF 加载节点，当前工作台未适配；请使用 safetensors 的 Qwen-Image 2.1 主模型或 checkpoints 模型。",
                "这个画图模型是压缩格式，当前画图页还不能直接加载；可以换用同一款模型的普通版本，或到 AI 漫剧里试试。",
            )
        models_dir = self._resolve_comfy_models_dir(record)
        if models_dir is None:
            return (
                False,
                "未找到 ComfyUI 的 models 目录，无法检查配套的 Qwen-Image 文本编码器与 VAE。",
                "还没有找到放画图模型的文件夹，暂时无法确认配套文件是否齐全。",
            )
        key = str(models_dir)
        info = stack_cache.get(key) if stack_cache is not None else None
        if info is None:
            info = inspect_qwen_image_stack(models_dir)
            if stack_cache is not None:
                stack_cache[key] = info
        if "qwen" in low and "image" in low:
            picked_unet = str(info.get("unet") or "")
            matched = bool(picked_unet) and (picked_unet == filename or Path(picked_unet).name == filename)
            if info.get("ready") and matched:
                return True, None, ""
            missing = list(info.get("missing") or [])
            if not missing and not matched:
                return (
                    False,
                    f"该 Qwen-Image 权重不是本机自动选用的主模型（当前组合使用 {picked_unet or '未识别文件'}）；请保留 qwen_image_2.1 主模型。",
                    "这个 Qwen 画图模型不是当前自动选用的版本，请切换到已标为可用的 Qwen-Image 2.1 主模型。",
                )
            technical: list[str] = []
            plain: list[str] = []
            if "unet" in missing:
                technical.append("Qwen-Image 扩散模型权重（diffusion_models / unet）")
                plain.append("画图主模型")
            if "clip" in missing:
                technical.append("qwen 文本编码器（text_encoders / clip 中的 qwen 权重）")
                plain.append("配套的 qwen 文本编码器")
            if "vae" in missing:
                technical.append("qwen VAE（vae 目录中的 qwen 权重）")
                plain.append("配套的 qwen VAE")
            return (
                False,
                "已找到 Qwen-Image 扩散模型，但本机还缺少：" + "、".join(technical) + "。补齐后会自动组图出图。",
                "已经找到 Qwen-Image 画图主模型，但还缺少"
                + "、".join(plain)
                + "。补齐这些文件并重新扫描后就能直接画图，不需要重新下载画图模型。",
            )
        return (
            False,
            f"该模型位于 {folder} 目录，当前版本没有适用于它的内置 ComfyUI 工作流模板（仅内置 checkpoints 通用模板与本机 Qwen-Image 2.1 自动组图）；需要该模型专属的工作流（在高级模式 / AI 漫剧绑定）或改用已适配的模型。",
            "这个画图模型需要专属的工作流模板，当前版本还没有适配它；可以改用已适配的 Qwen-Image 2.1 或推荐画图模型，或进入 AI 漫剧绑定工作流。",
        )

    def _support_and_advice(
        self,
        record: dict[str, Any],
        stack_cache: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[bool, str | None, str]:
        wtype = self._workbench_type(record)
        runtime = record.get("runtime")
        if wtype == "image" and runtime == "comfyui":
            return self._support_image(record, stack_cache)
        supported, reason = self._support_basic(record)
        return supported, reason, ""

    def support(self, record: dict[str, Any]) -> tuple[bool, str | None]:
        """Return (supported, reason_if_unsupported)."""

        supported, reason, _advice = self._support_and_advice(record)
        return supported, reason

    def _support_basic(self, record: dict[str, Any]) -> tuple[bool, str | None]:
        """Support rules for non-ComfyUI-image workbench types."""

        wtype = self._workbench_type(record)
        runtime = record.get("runtime")
        meta = record.get("metadata") or {}
        if wtype == "chat":
            if runtime == "ollama":
                return True, None
            endpoint = str(record.get("endpoint") or "").strip()
            if runtime in OPENAI_COMPATIBLE_RUNTIMES:
                if endpoint:
                    return True, None
                return (
                    False,
                    "该模型使用 OpenAI 兼容运行时（llama.cpp / LM Studio 等），但还没有服务地址：请先启动 llama-server 并重新扫描本机。",
                )
            if runtime in {"gguf", "local-file", "huggingface"}:
                if endpoint:
                    return True, None
                return (
                    False,
                    "该模型是本地权重文件：请先通过 Ollama / llama-server / LM Studio 等服务加载（或让本平台自动部署它），再在工作台对话。",
                )
            return False, "当前运行时未提供文本对话接口。"
        if wtype == "image":
            if runtime == "comfyui":
                if meta.get("checkpoint_name"):
                    return True, None
                if meta.get("needs_workflow_template"):
                    return (
                        False,
                        "该模型位于 diffusion_models/unet 目录，需要专门的 ComfyUI 工作流模板（高级模式）才能出图；位于 checkpoints 目录的模型可直接使用。",
                    )
                return False, "未找到 ComfyUI checkpoint 名称，无法提交默认文生图工作流。"
            return False, "图像工作台目前支持 ComfyUI 运行时接入的模型。"
        if wtype == "video":
            return (
                False,
                "视频模型工作台（实验性）需要对应的 ComfyUI 视频工作流（如 Wan2 / AnimateDiff），当前版本已支持统一接入与启停管理，视频生成工作流将在后续版本开放。",
            )
        if wtype == "3d":
            return (
                False,
                "3D 模型工作台（实验性）需要模型专属推理脚本，当前版本已支持统一接入与部署管理，3D 生成界面将在后续版本开放。",
            )
        if wtype == "audio":
            return False, "音频模型（ASR / TTS）请在原工具（如 CosyVoice、IndexTTS、faster-whisper）中使用。"
        if wtype == "upscale":
            return False, "超分模型（RealESRGAN / SeedVR2 等）在超分任务或 AI 漫剧超分环节使用，不提供对话。"
        if wtype == "component":
            return False, "模型组件（VAE / 文本编码器 / LoRA 等）需配合主模型工作流使用，不能单独对话或出图。"
        return False, "未知的工作台类型。"

    def list_models(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        stack_cache: dict[str, dict[str, Any]] = {}
        for record in self.store.list_models():
            wtype = self._workbench_type(record)
            supported, reason, simple_advice = self._support_and_advice(record, stack_cache)
            wb = self._catalog_workbench(record.get("model_id"))
            defaults = dict(wb.get("defaults") or {})
            meta = record.get("metadata") or {}
            if wtype == "image" and supported and not meta.get("checkpoint_name"):
                defaults = {**QWEN_STACK_DEFAULTS, **defaults}
            items.append(
                {
                    "uid": record["uid"],
                    "name": record.get("name") or record.get("model_id"),
                    "model_id": record.get("model_id"),
                    "category": self._effective_category(record),
                    "source": record.get("source"),
                    "runtime": record.get("runtime"),
                    "runtime_model": record.get("runtime_model"),
                    "status": record.get("status"),
                    "endpoint": record.get("endpoint"),
                    "workbench_type": wtype,
                    "supported": supported,
                    "reason": reason,
                    "simple_advice": simple_advice,
                    "defaults": defaults,
                }
            )
        order = {"chat": 0, "image": 1, "video": 2, "3d": 3}
        items.sort(key=lambda m: (not m["supported"], order.get(m["workbench_type"], 9), m["name"] or ""))
        return items

    def history(self, limit: int = 30, model_uid: str | None = None) -> list[dict[str, Any]]:
        return self.store.list_generations(limit=max(1, min(int(limit), 200)), model_uid=model_uid)

    # ----------------------------------------------------- simple model choice
    def _choice_file(self) -> Path:
        return self.paths.data_dir / "workbench_choice.json"

    def get_simple_choice(self) -> dict[str, str]:
        """Persisted simple-mode model pick per task; ``{}`` when absent/corrupt."""

        try:
            raw = json.loads(self._choice_file().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        out: dict[str, str] = {}
        for key in ("chat", "image"):
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                out[key] = value.strip()
        return out

    def save_simple_choice(self, task: str, model_uid: str) -> dict[str, str]:
        if task not in ("chat", "image"):
            raise WorkbenchError("任务类型必须是 chat 或 image")
        choice = self.get_simple_choice()
        choice[task] = str(model_uid)
        atomic_write_json(self._choice_file(), choice)
        return choice

    # ------------------------------------------------------------------- run
    def run(
        self,
        model_uid: str,
        payload: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        record = self.store.get_model(model_uid)
        if not record:
            raise KeyError(f"模型不存在：{model_uid}")
        wtype = str(payload.get("type") or self._workbench_type(record))
        supported, reason = self.support(record)
        if not supported:
            raise WorkbenchError(reason or "该模型暂不支持此工作台操作")
        if cancel_event is not None and cancel_event.is_set():
            raise WorkbenchCancelled("本次生成已停止")
        prompt = str(payload.get("prompt") or "")
        try:
            if wtype == "chat":
                return self._run_chat(record, payload)
            if wtype == "image":
                with self._gen_lock:
                    if self._releasing:
                        raise WorkbenchError("ComfyUI 正在停止，暂不能发起新的图像生成")
                    self._active_image_runs += 1
                try:
                    return self._run_image(record, payload, cancel_event=cancel_event)
                finally:
                    with self._gen_lock:
                        self._active_image_runs -= 1
            raise WorkbenchError("不支持的工作台类型")
        except WorkbenchCancelled:
            # Cancellation is a user action: do not leave a failed history row.
            raise
        except WorkbenchError as exc:
            try:
                self.store.add_generation(
                    model_uid, wtype, prompt or "(messages)", self._safe_params(payload), "failed", error=str(exc)
                )
            except Exception:  # noqa: BLE001
                pass
            raise

    @staticmethod
    def _safe_params(payload: dict[str, Any]) -> dict[str, Any]:
        keep = (
            "type",
            "temperature",
            "max_tokens",
            "system_prompt",
            "negative_prompt",
            "width",
            "height",
            "steps",
            "cfg",
            "seed",
            "sampler",
            "scheduler",
        )
        return {k: payload[k] for k in keep if k in payload}

    # ------------------------------------------------------------------ chat
    def _prepare_chat_request(self, record: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        """Normalize a chat payload into the shared request parameters."""

        endpoint = (record.get("endpoint") or "http://127.0.0.1:11434").rstrip("/")
        model_name = record.get("runtime_model") or record.get("model_id")
        defaults = self._catalog_workbench(record.get("model_id")).get("defaults") or {}
        messages = payload.get("messages")
        clean_messages: list[dict[str, str]] = []
        if isinstance(messages, list) and messages:
            for msg in messages:
                if not isinstance(msg, dict):
                    continue
                role = str(msg.get("role") or "user")
                if role not in {"system", "user", "assistant"}:
                    role = "user"
                content = str(msg.get("content") or "").strip()
                if content:
                    clean_messages.append({"role": role, "content": content})
        prompt = str(payload.get("prompt") or "").strip()
        if not clean_messages:
            if not prompt:
                raise WorkbenchError("请输入对话内容")
            system_prompt = (
                payload.get("system_prompt") or defaults.get("system_prompt") or "你是一个运行在本地的中文 AI 助手。"
            )
            if system_prompt and not any(m["role"] == "system" for m in clean_messages):
                clean_messages.append({"role": "system", "content": str(system_prompt)})
            clean_messages.append({"role": "user", "content": prompt})
        if not any(m["role"] == "user" for m in clean_messages):
            raise WorkbenchError("至少需要一条用户消息")

        temperature = payload.get("temperature", defaults.get("temperature", 0.7))
        max_tokens = payload.get("max_tokens", defaults.get("max_tokens", 1024))
        try:
            temperature = max(0.0, min(2.0, float(temperature)))
        except (TypeError, ValueError):
            temperature = 0.7
        try:
            max_tokens = max(16, min(8192, int(max_tokens)))
        except (TypeError, ValueError):
            max_tokens = 1024
        options: dict[str, Any] = {"temperature": temperature, "num_predict": max_tokens}
        top_p: float | None = None
        if payload.get("top_p") is not None:
            try:
                top_p = max(0.0, min(1.0, float(payload["top_p"])))
                options["top_p"] = top_p
            except (TypeError, ValueError):
                top_p = None

        runtime = record.get("runtime")
        timeout = float(payload.get("timeout") or 180)
        last_user = next((m["content"] for m in reversed(clean_messages) if m["role"] == "user"), prompt)
        return {
            "endpoint": endpoint,
            "model_name": str(model_name or ""),
            "runtime": runtime,
            "messages": clean_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "top_p": top_p,
            "options": options,
            "timeout": timeout,
            "last_user": last_user,
        }

    def _run_chat(self, record: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        req = self._prepare_chat_request(record, payload)
        endpoint = req["endpoint"]
        model_name = req["model_name"]
        clean_messages = req["messages"]
        options = req["options"]
        temperature = req["temperature"]
        max_tokens = req["max_tokens"]
        runtime = req["runtime"]
        timeout = req["timeout"]
        if runtime in OPENAI_COMPATIBLE_RUNTIMES:
            try:
                result = openai_chat(
                    endpoint,
                    model_name,
                    clean_messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    top_p=req["top_p"],
                    timeout=timeout,
                )
            except Exception as exc:  # noqa: BLE001
                raise WorkbenchError(
                    f"调用本地文本模型失败：{exc}。请确认 llama-server / LM Studio 等 OpenAI 兼容服务正在运行（{endpoint}），"
                    "且已加载该模型（可重新「本机扫描」刷新端点）。"
                ) from exc
            content = str(result.get("content") or "").strip()
            if not content:
                raise WorkbenchError("模型返回了空内容，请重试或调整参数")
            message: dict[str, Any] = {"thinking": result.get("thinking")}
            usage = result.get("usage") or {}
            response = {
                "prompt_eval_count": usage.get("prompt_tokens"),
                "eval_count": usage.get("completion_tokens"),
            }
        else:
            body = {"model": model_name, "messages": clean_messages, "stream": False, "options": options}
            try:
                response = http_json(endpoint + "/api/chat", method="POST", json_body=body, timeout=timeout)
            except Exception as exc:  # noqa: BLE001
                raise WorkbenchError(
                    f"调用本地文本模型失败：{exc}。请确认 Ollama 服务正在运行且模型已就绪（可在「模型库」中启动模型）。"
                ) from exc
            message = response.get("message") or {}
            content = message.get("content") or response.get("response") or ""
            if not content:
                raise WorkbenchError("模型返回了空内容，请重试或调整参数")
        params = {
            "model": model_name,
            "endpoint": endpoint,
            "runtime": runtime,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if req["top_p"] is not None:
            params["top_p"] = req["top_p"]
        output = {
            "text": content,
            "thinking": message.get("thinking") or None,
            "metrics": {
                "prompt_eval_count": response.get("prompt_eval_count"),
                "eval_count": response.get("eval_count"),
                "total_duration_ms": round(float(response.get("total_duration") or 0) / 1e6, 1) or None,
                "eval_duration_ms": round(float(response.get("eval_duration") or 0) / 1e6, 1) or None,
            },
            "messages": clean_messages + [{"role": "assistant", "content": content}],
        }
        last_user = req["last_user"]
        gen = self.store.add_generation(record["uid"], "chat", last_user, params, "succeeded", output=output)
        return {
            "generation_id": gen["id"],
            "kind": "chat",
            "status": "succeeded",
            "text": content,
            "metrics": output["metrics"],
            "record": gen,
        }

    # ------------------------------------------------------------- chat stream
    def chat_stream(
        self,
        record: dict[str, Any],
        payload: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Streaming chat generator.

        Yields ``{"type": "delta", "text": chunk}`` events and a final
        ``{"type": "done", "text": full, "metrics": ..., "messages": [...]}``
        event. Supports both the Ollama ``/api/chat`` line protocol and the
        OpenAI-compatible SSE ``/v1/chat/completions`` protocol. Cancellation
        via ``cancel_event`` keeps whatever text was already produced.
        """

        req = self._prepare_chat_request(record, payload)
        endpoint = req["endpoint"]
        model_name = req["model_name"]
        clean_messages = req["messages"]
        runtime = req["runtime"]
        timeout = req["timeout"]
        use_openai = runtime in OPENAI_COMPATIBLE_RUNTIMES

        base = endpoint
        if use_openai:
            if not base.endswith("/v1"):
                base = base.rstrip("/") + "/v1"
            url = base + "/chat/completions"
            body: dict[str, Any] = {
                "model": model_name,
                "messages": clean_messages,
                "temperature": req["temperature"],
                "max_tokens": req["max_tokens"],
                "stream": True,
            }
            if req["top_p"] is not None:
                body["top_p"] = req["top_p"]
        else:
            url = endpoint + "/api/chat"
            body = {"model": model_name, "messages": clean_messages, "stream": True, "options": req["options"]}

        full_parts: list[str] = []
        metrics: dict[str, Any] = {}
        cancelled = False
        failed: Exception | None = None

        try:
            with httpx.Client(timeout=timeout) as client:
                with client.stream("POST", url, json=body) as resp:
                    if resp.status_code >= 400:
                        detail = resp.read().decode("utf-8", errors="replace")[:200]
                        raise WorkbenchError(f"HTTP {resp.status_code} from {url}: {detail}")
                    for raw_line in resp.iter_lines():
                        if cancel_event is not None and cancel_event.is_set():
                            cancelled = True
                            break
                        line = str(raw_line or "").strip()
                        if not line:
                            continue
                        if use_openai:
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                break
                            try:
                                node = json.loads(data)
                            except json.JSONDecodeError:
                                continue
                        else:
                            try:
                                node = json.loads(line)
                            except json.JSONDecodeError:
                                continue
                        chunk, node_metrics = self._collect_delta(node, use_openai)
                        if node_metrics:
                            metrics.update(node_metrics)
                        if chunk:
                            full_parts.append(chunk)
                            yield {"type": "delta", "text": chunk}
        except (httpx.HTTPError, json.JSONDecodeError, OSError, WorkbenchError) as exc:
            failed = exc

        full_text = "".join(full_parts)
        if failed is not None and not full_text:
            raise WorkbenchError(f"调用本地文本模型失败：{failed}") from failed
        if not metrics:
            metrics = {"prompt_eval_count": None, "eval_count": None}

        yield {
            "type": "done",
            "text": full_text,
            "metrics": metrics,
            "cancelled": cancelled,
            "failed": failed is not None,
        }

    @staticmethod
    def _collect_delta(node: dict[str, Any], use_openai: bool) -> tuple[str, dict[str, Any]]:
        """Extract a content chunk and metrics from one streamed node (testable)."""

        if use_openai:
            choices = node.get("choices") or []
            delta = (choices[0].get("delta") or {}) if choices and isinstance(choices[0], dict) else {}
            usage = node.get("usage") or {}
            metrics = (
                {
                    "prompt_eval_count": usage.get("prompt_tokens"),
                    "eval_count": usage.get("completion_tokens"),
                }
                if usage
                else {}
            )
            return str(delta.get("content") or ""), metrics
        message = node.get("message") or {}
        metrics = {
            "prompt_eval_count": node.get("prompt_eval_count"),
            "eval_count": node.get("eval_count"),
        }
        return str(message.get("content") or message.get("response") or ""), metrics

    # ----------------------------------------------------- chat session service
    def list_chat_sessions(self) -> list[dict[str, Any]]:
        return self.store.list_chat_sessions()

    def get_chat_session(self, session_id: str) -> dict[str, Any]:
        session = self.store.get_chat_session(session_id)
        if session is None:
            raise KeyError(f"会话不存在：{session_id}")
        return session

    def create_chat_session(
        self,
        title: str | None = None,
        model_id: str | None = None,
        *,
        model_uid: str | None = None,
    ) -> dict[str, Any]:
        record = self.store.create_chat_session(title or "新对话", model_id, model_uid=model_uid)
        if record is None:
            raise WorkbenchError("创建对话失败")
        return record

    def rename_chat_session(self, session_id: str, title: str) -> dict[str, Any]:
        record = self.store.rename_chat_session(session_id, title)
        if record is None:
            raise KeyError(f"会话不存在：{session_id}")
        return record

    def delete_chat_session(self, session_id: str) -> bool:
        if not self.store.delete_chat_session(session_id):
            raise KeyError(f"会话不存在：{session_id}")
        return True

    def append_chat_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        model_id: str | None = None,
    ) -> dict[str, Any]:
        message = self.store.append_chat_message(session_id, role, content, model_id=model_id)
        if message is None:
            raise KeyError(f"会话不存在：{session_id}")
        return message

    # ------------------------------------------------------------- generations
    def delete_generation(self, gen_id: int | str) -> dict[str, Any]:
        record = self.store.get_generation(gen_id)
        if record is None:
            raise KeyError(f"生成记录不存在：{gen_id}")
        file_removed = False
        output = record.get("output") if isinstance(record.get("output"), dict) else None
        images = (output or {}).get("images") or []
        out_dir = self._outputs_dir().resolve()
        for img in images:
            if not isinstance(img, dict):
                continue
            filename = str(img.get("filename") or "")
            if not filename or Path(filename).name != filename or ".." in filename:
                continue
            path = (out_dir / filename).resolve()
            if out_dir in path.parents and path.is_file():
                try:
                    path.unlink()
                    file_removed = True
                except OSError:
                    file_removed = False
        self.store.delete_generation(gen_id)
        return {"deleted": True, "record": record, "file_removed": file_removed}

    # ----------------------------------------------------------------- image
    def _load_template(self, name: str) -> dict[str, Any]:
        path = self.paths.workflows_dir / name
        if not path.is_file():
            raise WorkbenchError(f"缺少工作流模板：{name}")
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise WorkbenchError(f"工作流模板无效：{name}（{exc}）") from exc

    def _run_image(
        self,
        record: dict[str, Any],
        payload: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        meta = record.get("metadata") or {}
        folder = str(meta.get("folder") or "").strip()
        checkpoint = str(meta.get("checkpoint_name") or "").strip()
        if not checkpoint and not meta.get("needs_workflow_template") and folder not in {"diffusion_models", "unet"}:
            checkpoint = str(record.get("runtime_model") or "").strip()
        qwen_stack: dict[str, str] | None = None
        if not checkpoint:
            filename = self._comfy_filename(record)
            models_dir = self._resolve_comfy_models_dir(record)
            stack = find_qwen_image_stack(models_dir) if models_dir is not None else None
            matched_stack = bool(stack) and (stack["unet"] == filename or Path(stack["unet"]).name == filename)
            if not matched_stack:
                raise WorkbenchError(
                    "该模型没有可用的 ComfyUI 工作流模板或配套组件：需要 checkpoints 模型，"
                    "或完整的 Qwen-Image 2.1 + qwen 文本编码器 + qwen VAE。"
                )
            qwen_stack = stack
        _port, endpoint = resolve_comfyui_endpoint(record, self.settings.get())
        defaults = self._catalog_workbench(record.get("model_id")).get("defaults") or {}
        if qwen_stack is not None:
            defaults = {**QWEN_STACK_DEFAULTS, **defaults}
        prompt = str(payload.get("prompt") or "").strip()
        if not prompt:
            raise WorkbenchError("请输入图像描述（prompt）")

        def _int(name: str, default: int, lo: int, hi: int) -> int:
            try:
                return max(lo, min(hi, int(payload.get(name, default))))
            except (TypeError, ValueError):
                return default

        def _float(name: str, default: float, lo: float, hi: float) -> float:
            try:
                return max(lo, min(hi, float(payload.get(name, default))))
            except (TypeError, ValueError):
                return default

        width = _int("width", int(defaults.get("width", 1024)), 64, 4096) // 8 * 8
        height = _int("height", int(defaults.get("height", 1024)), 64, 4096) // 8 * 8
        steps = _int("steps", int(defaults.get("steps", 25)), 1, 150)
        cfg = _float("cfg", float(defaults.get("cfg", 7.0)), 0.0, 30.0)
        negative = str(payload.get("negative_prompt", defaults.get("negative_prompt", "")) or "")
        raw_seed = payload.get("seed", defaults.get("seed", -1))
        try:
            seed = int(raw_seed)
        except (TypeError, ValueError):
            seed = -1
        if seed < 0:
            seed = secrets.randbelow(2**31 - 1)
        sampler = str(payload.get("sampler") or defaults.get("sampler") or "dpmpp_2m")
        scheduler = str(payload.get("scheduler") or defaults.get("scheduler") or "karras")

        if qwen_stack is not None:
            graph = build_qwen_image_graph(
                qwen_stack["unet"],
                qwen_stack["clip"],
                qwen_stack["vae"],
                prompt=prompt,
                negative_prompt=negative,
                width=width,
                height=height,
                steps=steps,
                cfg=cfg,
                seed=seed,
                sampler=sampler,
                scheduler=scheduler,
                filename_prefix="LocalAIHub",
            )
            params: dict[str, Any] = {
                "workflow": "qwen_image_2.1",
                "unet": qwen_stack["unet"],
                "clip": qwen_stack["clip"],
                "vae": qwen_stack["vae"],
                "negative_prompt": negative,
                "width": width,
                "height": height,
                "steps": steps,
                "cfg": cfg,
                "seed": seed,
                "sampler": sampler,
                "scheduler": scheduler,
                "endpoint": endpoint,
            }
        else:
            template = self._load_template("checkpoint_txt2img.json")
            mapping = {
                "__CHECKPOINT__": checkpoint,
                "__PROMPT__": prompt,
                "__NEGATIVE__": negative,
                "__SEED__": seed,
                "__STEPS__": steps,
                "__CFG__": cfg,
                "__WIDTH__": width,
                "__HEIGHT__": height,
            }
            graph = _fill_template(template, mapping)
            if isinstance(graph.get("3"), dict):
                graph["3"]["inputs"]["sampler_name"] = sampler
                graph["3"]["inputs"]["scheduler"] = scheduler
            params = {
                "workflow": "checkpoint",
                "checkpoint": checkpoint,
                "negative_prompt": negative,
                "width": width,
                "height": height,
                "steps": steps,
                "cfg": cfg,
                "seed": seed,
                "sampler": sampler,
                "scheduler": scheduler,
                "endpoint": endpoint,
            }

        def _check_cancel() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise WorkbenchCancelled("本次画图已停止")

        _check_cancel()
        if not http_ok(endpoint + "/system_stats", timeout=2.0):
            raise WorkbenchError(
                f"ComfyUI 服务未运行或不可访问（{endpoint}）。请在「模型库」中启动对应模型或 ComfyUI 后重试。"
            )
        _check_cancel()
        try:
            queued = http_json(
                endpoint + "/prompt",
                method="POST",
                json_body={"prompt": graph, "client_id": uuid.uuid4().hex},
                timeout=20.0,
            )
        except Exception as exc:  # noqa: BLE001
            raise WorkbenchError(f"提交 ComfyUI 工作流失败：{exc}") from exc
        prompt_id = queued.get("prompt_id")
        if not prompt_id:
            detail = queued.get("node_errors") or queued.get("error") or queued
            raise WorkbenchError(f"ComfyUI 拒绝了工作流：{json.dumps(detail, ensure_ascii=False)[:400]}")

        timeout = float(payload.get("timeout") or 300)
        deadline = time.monotonic() + timeout
        history_entry: dict[str, Any] | None = None
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            time.sleep(0.75)
            _check_cancel()
            try:
                history = http_json(endpoint + f"/history/{prompt_id}", timeout=5.0)
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                continue
            entry = history.get(prompt_id)
            if not entry:
                continue
            status = entry.get("status") or {}
            if status.get("status_str") == "error":
                messages = status.get("messages") or []
                raise WorkbenchError(f"ComfyUI 执行出错：{json.dumps(messages, ensure_ascii=False)[:400]}")
            if entry.get("outputs") and (status.get("completed") is not False):
                history_entry = entry
                break
        if history_entry is None:
            suffix = f"（最近错误：{last_error}）" if last_error else ""
            raise WorkbenchError(f"等待 ComfyUI 生成超时（{int(timeout)} 秒）{suffix}")

        image_info: dict[str, Any] | None = None
        for node_output in (history_entry.get("outputs") or {}).values():
            if not isinstance(node_output, dict):
                continue
            images = node_output.get("images") or node_output.get("gifs") or []
            for img in images:
                if isinstance(img, dict) and img.get("filename"):
                    image_info = img
                    break
            if image_info:
                break
        if not image_info:
            raise WorkbenchError("ComfyUI 已完成工作流，但输出中没有图像文件")

        query = urllib.parse.urlencode(
            {
                "filename": image_info.get("filename"),
                "subfolder": image_info.get("subfolder") or "",
                "type": image_info.get("type") or "output",
            }
        )
        try:
            status_code, data = http_request(endpoint + "/view?" + query, timeout=60.0)
        except Exception as exc:  # noqa: BLE001
            raise WorkbenchError(f"下载生成结果失败：{exc}") from exc
        if status_code != 200 or not data:
            raise WorkbenchError(f"下载生成结果失败（HTTP {status_code}）")
        ext = Path(str(image_info.get("filename"))).suffix.lower() or ".png"
        if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
            ext = ".png"
        filename = f"{int(time.time())}-{uuid.uuid4().hex[:8]}{ext}"
        out_dir = self._outputs_dir()
        (out_dir / filename).write_bytes(data)
        output = {
            "images": [
                {
                    "filename": filename,
                    "url": f"/api/workbench/outputs/{filename}",
                    "width": width,
                    "height": height,
                    "seed": seed,
                }
            ],
            "prompt_id": prompt_id,
        }
        gen = self.store.add_generation(record["uid"], "image", prompt, params, "succeeded", output=output)
        return {
            "generation_id": gen["id"],
            "kind": "image",
            "status": "succeeded",
            "images": output["images"],
            "params": params,
            "record": gen,
        }
