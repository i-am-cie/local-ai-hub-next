"""llama.cpp (``llama-server``) runtime adapter: 托管本机已有的 GGUF 模型。

与 Ollama / ComfyUI 适配器的区别：

* **不下载、不复制、不改写原模型文件**。适配器只对用户显式选择的既有
  GGUF 路径（或扫描得到的 GGUF 记录）保留只读引用；
* **只使用本机受信 llama.cpp**。可执行文件来自 ``LLAMA_CPP_DIR`` / 设置
  ``llama_cpp_dir`` / 环境查找，绝不静默下载或执行未受信脚本；
* **进程归属严格**。只停止由本适配器自己拉起、且身份（PID / 启动时间 /
  命令行 / 端口）校验通过的子进程；外部或无主服务绝不接管、绝不杀死；
* 服务只绑定回环地址 ``127.0.0.1``。
"""

from __future__ import annotations

import json
import os
import socket
import threading
from pathlib import Path
from typing import Any

try:  # pragma: no cover - optional runtime dep
    import psutil  # type: ignore
except Exception:  # pragma: no cover
    psutil = None  # type: ignore

from local_ai_hub.lifecycle.deploy.adapters.base import RuntimeAdapter
from local_ai_hub.lifecycle.deploy.context import DeployContext, DeployError
from local_ai_hub.lifecycle.deploy.runner import (
    find_free_port,
    http_json,
    http_ok,
    port_in_use,
    wait_until,
)

#: 启动子进程时清理掉的敏感环境变量名（不把 API Key 透传给 llama-server）。
_SENSITIVE_ENV_KEYS = (
    "LLAMA_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "HF_TOKEN",
    "HUGGINGFACE_HUB_TOKEN",
)

#: llama-server 可执行文件名（Windows / POSIX）。
_SERVER_BASENAMES = ("llama-server.exe", "llama-server")

#: 未显式指定端口时，从此回环端口开始探测空闲端口。
_DEFAULT_PORT_START = 8082


def _probe_process(pid: int | None) -> dict[str, Any] | None:
    """Return live PID identity facts or ``None`` when dead/inaccessible."""

    if not pid:
        return None
    if psutil is not None:
        try:
            proc = psutil.Process(int(pid))
            if not proc.is_running() or proc.status() == getattr(psutil, "STATUS_ZOMBIE", 0):
                return None
            try:
                cwd = proc.cwd()
            except Exception:  # noqa: BLE001
                cwd = ""
            return {
                "pid": proc.pid,
                "create_time": float(proc.create_time()),
                "cmdline": list(proc.cmdline() or []),
                "cwd": cwd,
            }
        except Exception:  # noqa: BLE001
            return None
    try:
        os.kill(int(pid), 0)
        return {"pid": int(pid), "create_time": None, "cmdline": [], "cwd": ""}
    except OSError:
        return None


def _sanitize_env() -> dict[str, str]:
    """Copy the parent environment, dropping sensitive API-key variables."""

    env = dict(os.environ)
    for key in _SENSITIVE_ENV_KEYS:
        env.pop(key, None)
    return env


def _read_magic(path: Path) -> bytes:
    with open(path, "rb") as fh:
        return fh.read(4)


def _normalize_alias(raw: str) -> str:
    """Sanitize a model alias so it is safe as a llama-server ``--alias``."""

    cleaned = "".join(ch if ch.isalnum() or ch in {"-", "_", ".", "/"} else "-" for ch in raw.strip())
    return cleaned.strip("/") or "gguf-model"


class LlamaCppAdapter(RuntimeAdapter):
    id = "llamacpp"
    label = "llama.cpp"

    # ---------------------------------------------------------- resolution
    @staticmethod
    def _overrides_candidate_files(paths: Any) -> list[Path]:
        """Candidate ``local_overrides.json`` locations, most specific first.

        The lifecycle subsystem keeps its own state under ``<core data
        dir>/lifecycle``, while the scan/settings entry persists the llama.cpp
        directory into the core data dir's ``local_overrides.json``. When the
        lifecycle paths point at the ``lifecycle`` sub-directory, also probe the
        parent core data dir (and any explicit ``core_data_dir`` on the paths)
        so the configured runtime is visible to the deploy adapter.
        """

        if paths is None:
            return []
        candidates: list[Path] = []
        raw_path = getattr(paths, "local_overrides_file", None)
        if raw_path is not None:
            candidates.append(Path(raw_path))
        data_dir = getattr(paths, "data_dir", None)
        if data_dir is not None:
            candidates.append(Path(data_dir) / "local_overrides.json")
            parent = Path(data_dir).parent
            candidates.append(parent / "local_overrides.json")
        core_dir = getattr(paths, "core_data_dir", None)
        if core_dir is not None:
            candidates.append(Path(core_dir) / "local_overrides.json")
        # De-duplicate while preserving order.
        seen: set[Path] = set()
        unique: list[Path] = []
        for path in candidates:
            resolved = path.resolve()
            if resolved not in seen:
                seen.add(resolved)
                unique.append(path)
        return unique

    @staticmethod
    def _overrides_llama_dir(paths: Any) -> str | None:
        """Read `local_overrides.json` llama.cpp dir, tolerating missing/bad JSON.

        Accepts a top-level ``llama_cpp_dir`` as written by the scan/settings
        entry, and tolerates nested ``scan`` / ``overrides`` object shapes.
        """

        for path in LlamaCppAdapter._overrides_candidate_files(paths):
            try:
                if not path.exists():
                    continue
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            for container in (data, data.get("scan"), data.get("overrides")):
                if isinstance(container, dict):
                    raw = container.get("llama_cpp_dir")
                    if isinstance(raw, str) and raw.strip():
                        return raw.strip()
        return None

    @staticmethod
    def _server_candidates(
        settings: dict[str, Any] | None,
        options: dict[str, Any] | None,
        meta: dict[str, Any] | None,
        paths: Any = None,
    ) -> list[Path]:
        """Ordered llama.cpp directory candidates: explicit → env → overrides file."""

        settings = settings or {}
        options = options or {}
        meta = meta or {}
        explicit = (
            options.get("llama_cpp_dir")
            or meta.get("llama_cpp_dir")
            or settings.get("llama_cpp_dir")
            or (settings.get("deploy") or {}).get("llama_cpp_dir")
            or os.environ.get("LLAMA_CPP_DIR")
            or LlamaCppAdapter._overrides_llama_dir(paths)
        )
        candidates: list[Path] = []
        if isinstance(explicit, str) and explicit.strip():
            candidates.append(Path(explicit).expanduser())
        return candidates

    @staticmethod
    def _find_exe_in(directory: Any) -> Path | None:
        directory = str(directory or "").strip()
        if not directory:
            return None
        base = Path(directory).expanduser()
        for name in _SERVER_BASENAMES:
            candidate = base / name
            try:
                if candidate.is_file():
                    return candidate.resolve()
            except OSError:
                continue
        return None

    @staticmethod
    def _resolve_server_exe(
        settings: dict[str, Any] | None,
        options: dict[str, Any] | None,
        meta: dict[str, Any] | None,
        paths: Any = None,
    ) -> Path | None:
        """Locate the受信 llama-server executable, or ``None`` when not found.

        Priority: explicit options dir > persisted record (exe / dir) > settings
        > env > local_overrides file > shared hardware detection.
        """

        options = options or {}
        meta = meta or {}
        # 1) 显式 options 指定的目录优先。
        explicit = options.get("llama_cpp_dir")
        if isinstance(explicit, str) and explicit.strip():
            found = LlamaCppAdapter._find_exe_in(explicit)
            if found is not None:
                return found
        # 2) 已持久化到托管记录的受信运行时（重开 / restart 找回用）。
        persisted_exe = meta.get("llama_server")
        if isinstance(persisted_exe, str) and persisted_exe.strip():
            p = Path(persisted_exe.strip()).expanduser()
            try:
                if p.is_file():
                    return p.resolve()
            except OSError:
                pass
        persisted_dir = meta.get("llama_cpp_dir")
        if isinstance(persisted_dir, str) and persisted_dir.strip():
            found = LlamaCppAdapter._find_exe_in(persisted_dir)
            if found is not None:
                return found
        candidates = LlamaCppAdapter._server_candidates(settings, options, meta, paths)
        # Also reuse the shared hardware detection which scans PATH / home / env.
        try:
            from local_ai_hub.hardware import _find_llama_cpp

            detected = _find_llama_cpp({"llama_cpp_dir": next((str(p) for p in candidates), "")})
            if detected is not None:
                candidates.append(detected)
        except Exception:  # noqa: BLE001 - detection must never break preflight
            detected = None
        for directory in candidates:
            for name in _SERVER_BASENAMES:
                candidate = directory / name
                try:
                    if candidate.is_file():
                        return candidate.resolve()
                except OSError:
                    continue
        return None

    @staticmethod
    def resolve_gguf_path(
        model: dict[str, Any] | None,
        options: dict[str, Any] | None,
        meta: dict[str, Any] | None,
    ) -> Path | None:
        """Resolve the referenced GGUF file from model record / options / metadata."""

        model = model or {}
        options = options or {}
        meta = meta or {}
        # model dict carries an explicit gguf_path (engine-built synthetic record).
        raw = options.get("model_path") or model.get("gguf_path") or meta.get("gguf_path")
        if isinstance(raw, str) and raw.strip():
            candidate = Path(raw.strip()).expanduser()
            return candidate.resolve()
        # Discovered loose-GGUF record: install_path may be a directory holding
        # ``runtime_model`` (first GGUF) or ``metadata.files[0]``.
        install_path = model.get("install_path") or meta.get("path")
        if isinstance(install_path, str) and install_path.strip():
            base = Path(install_path.strip()).expanduser()
            try:
                if base.is_file():
                    return base.resolve()
            except OSError:
                return None
            rel = model.get("runtime_model") or meta.get("files", [None])[0]
            if isinstance(rel, str) and rel.strip():
                return (base / rel.strip()).resolve()
        return None

    # ----------------------------------------------------------- validation
    @staticmethod
    def _validate_gguf(path: Path | None) -> Path:
        """Validate the GGUF file: exists, readable, non-empty, GGUF magic."""

        if path is None:
            raise DeployError("未指定 GGUF 模型文件路径，请选择已发现的 GGUF 记录或本地 .gguf 文件")
        try:
            if not path.exists():
                raise DeployError(f"GGUF 文件不存在：{path}")
            if not path.is_file():
                raise DeployError(f"指定路径不是普通文件（可能是目录）：{path}")
            if not os.access(path, os.R_OK):
                raise DeployError(f"GGUF 文件不可读：{path}")
            size = path.stat().st_size
            if size <= 0:
                raise DeployError(f"GGUF 文件为空：{path}")
            magic = _read_magic(path)
        except DeployError:
            raise
        except OSError as exc:
            raise DeployError(f"无法读取 GGUF 文件：{path}（{exc}）") from exc
        if magic[:4] != b"GGUF":
            raise DeployError(f"文件头不是 GGUF 格式（magic={magic!r}），拒绝托管：{path}")
        return path

    # ------------------------------------------------------------- helpers
    def _alias(self, ctx: DeployContext, gguf_path: Path) -> str:
        explicit = ctx.options.get("alias") or (ctx.model.get("deploy") or {}).get("llamacpp", {}).get("model")
        if isinstance(explicit, str) and explicit.strip():
            return _normalize_alias(explicit)
        return _normalize_alias(gguf_path.stem)

    def _endpoint(self, port: int) -> str:
        return f"http://127.0.0.1:{port}"

    def _models_list(self, endpoint: str) -> list[dict[str, Any]]:
        try:
            data = http_json(f"{endpoint}/v1/models", timeout=5)
        except Exception:  # noqa: BLE001
            return []
        items = data.get("data") if isinstance(data, dict) else None
        return list(items) if isinstance(items, list) else []

    def _alias_present(self, endpoint: str, alias: str) -> bool:
        return any(
            str(item.get("id") or item.get("name") or "") == alias for item in self._models_list(endpoint)
        )

    def _port_for(self, record: dict[str, Any], meta: dict[str, Any]) -> int | None:
        for candidate in (meta.get("owned_port"), record.get("port")):
            try:
                if candidate:
                    return int(candidate)
            except (TypeError, ValueError):
                continue
        return None

    def _resolve_port(self, ctx: DeployContext) -> int:
        explicit = ctx.options.get("port")
        if explicit:
            try:
                return int(explicit)
            except (TypeError, ValueError):
                raise DeployError(f"指定端口不是合法整数：{explicit}") from None
        return find_free_port(_DEFAULT_PORT_START)

    def _identity_fields(self, pid: int | None, gguf_path: Path, port: int) -> dict[str, Any]:
        if not pid:
            return {}
        probe = _probe_process(pid)
        fields: dict[str, Any] = {
            "owned_pid": int(pid),
            "owned_port": int(port),
            "owned_root": str(gguf_path.parent.resolve()),
        }
        if probe:
            if probe.get("create_time") is not None:
                fields["owned_create_time"] = probe["create_time"]
            if probe.get("cmdline"):
                fields["owned_cmdline"] = list(probe["cmdline"])
        return fields

    def _build_cmd(self, exe: Path, gguf: Path, alias: str, port: int, ctx: DeployContext) -> list[str]:
        options = ctx.options
        ctx_size = int(options.get("ctx_size") or 2048)
        ngl = int(options.get("n_gpu_layers") or 0)
        cmd = [
            str(exe),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--model",
            str(gguf),
            "--alias",
            alias,
            "--ctx-size",
            str(ctx_size),
            "--n-gpu-layers",
            str(ngl),
        ]
        extra = options.get("server_args")
        if isinstance(extra, list):
            cmd.extend(str(arg) for arg in extra)
        return cmd

    def _read_log_tail(self, log_path: Path, max_lines: int = 6) -> str:
        try:
            lines = [ln.strip() for ln in log_path.read_text(encoding="utf-8", errors="replace").splitlines()]
        except OSError:
            return ""
        lines = [ln for ln in lines if ln]
        return " | ".join(lines[-max_lines:])[:400]

    def _start_own(
        self,
        ctx: DeployContext,
        exe: Path,
        gguf: Path,
        alias: str,
        port: int,
    ) -> int:
        key = f"llamacpp-{port}"
        if port_in_use(port):
            raise DeployError(
                f"端口 {port} 已被其他进程占用，但本机 llama.cpp 未响应；请关闭占用进程或更换端口后重试，"
                "本平台不会接管或终止外部进程。"
            )
        log_path = ctx.paths.logs_dir / f"llamacpp-{port}.log"
        cmd = self._build_cmd(exe, gguf, alias, port, ctx)
        env = _sanitize_env()
        pid = ctx.pm.start_background(
            key,
            cmd,
            cwd=str(exe.parent),
            log_path=str(log_path),
            env=env,
        )
        ctx.log(f"已启动 llama-server（PID {pid}，端口 {port}，日志 {log_path}）")
        endpoint = self._endpoint(port)
        health_timeout = float(ctx.options.get("health_timeout") or 45.0)
        ok = wait_until(
            lambda: self._alias_present(endpoint, alias) or http_ok(f"{endpoint}/health", timeout=2.0),
            timeout=health_timeout,
            interval=0.6,
            cancel_event=ctx.cancel_event,
        )
        if not ok:
            # 启动失败/超时：只回收本次自己拉起的子进程，保留原模型与旧托管记录。
            ctx.pm.stop_key(key)
            tail = self._read_log_tail(log_path)
            raise DeployError(
                f"llama.cpp 服务启动超时，请查看日志：{log_path}。日志末尾：{tail or '（日志为空）'}"
            )
        return pid

    @staticmethod
    def _is_port_occupied(port: int) -> bool:
        """True if a loopback port is already bound to something.

        Combines a connect probe with a bind probe: a pure TCP listener that
        has filled its backlog can make ``connect_ex`` time out and look free,
        so the bind probe is the reliable fallback.
        """

        if port_in_use(port):
            return True
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
            return False
        except OSError:
            return True
        finally:
            sock.close()

    def _owned_handle(self, pm: Any, port: int) -> tuple[Any, int] | None:
        """Return the live PM handle this adapter owns for `port`, else ``None``."""

        procs = getattr(pm, "_procs", None)
        if not procs:
            return None
        handle = procs.get(f"llamacpp-{port}")
        if handle is None:
            return None
        try:
            pid = int(handle.pid)
        except (TypeError, ValueError):
            return None
        poll = getattr(handle, "poll", None)
        if callable(poll) and poll() is not None:
            return None
        return handle, pid

    # ------------------------------------------------------------ stages
    def stage_preflight(self, ctx: DeployContext) -> dict[str, Any]:
        gguf = self.resolve_gguf_path(ctx.model, ctx.options, None)
        self._validate_gguf(gguf)
        ctx.stages_data["gguf_path"] = str(gguf)
        alias = self._alias(ctx, gguf)
        ctx.stages_data["alias"] = alias
        ctx.log(f"目标 GGUF：{gguf.name}（约 {gguf.stat().st_size / 1e9:.2f} GB）· 别名 {alias}")
        return {"detail": f"GGUF 文件校验通过：{gguf.name}"}

    def stage_prepare_runtime(self, ctx: DeployContext) -> dict[str, Any]:
        exe = self._resolve_server_exe(ctx.settings, ctx.options, None, ctx.paths)
        if exe is None:
            raise DeployError(
                "未检测到受信 llama.cpp（llama-server.exe）；请在设置中指定 llama.cpp 目录或设置 LLAMA_CPP_DIR。"
            )
        ctx.stages_data["llama_server"] = str(exe)
        # 持久化到部署结果，供成功登记写入托管记录；重开 / restart 据此找回运行时。
        ctx.result["llama_server"] = str(exe)
        ctx.result["llama_cpp_dir"] = str(exe.parent)
        ctx.log(f"受信 llama.cpp：{exe}")
        return {"detail": f"llama.cpp 就绪：{exe.name}"}

    def stage_download(self, ctx: DeployContext) -> dict[str, Any]:
        return {"skipped": True, "detail": "不下载模型：仅托管本机已有 GGUF，不复制、不改写原文件"}

    def stage_configure(self, ctx: DeployContext) -> dict[str, Any]:
        import json

        manifest_dir = ctx.paths.work_dir / ctx.deployment_id
        manifest_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "deployment_id": ctx.deployment_id,
            "runtime": "llamacpp",
            "gguf_path": ctx.stages_data.get("gguf_path"),
            "alias": ctx.stages_data.get("alias"),
            "server": ctx.stages_data.get("llama_server"),
        }
        (manifest_dir / "model_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return {"detail": "已写入部署清单 model_manifest.json"}

    def stage_install_deps(self, ctx: DeployContext) -> dict[str, Any]:
        return {"skipped": True, "detail": "llama.cpp 自带推理依赖，无需额外安装"}

    def stage_start_service(self, ctx: DeployContext) -> dict[str, Any]:
        gguf = self._validate_gguf(Path(ctx.stages_data["gguf_path"]))
        alias = ctx.stages_data["alias"]
        exe = Path(ctx.stages_data["llama_server"])
        port = self._resolve_port(ctx)
        endpoint = self._endpoint(port)
        pid: int | None = None
        if self._is_port_occupied(port):
            # 端口先判占用，再做归属校验：只有存活自有句柄才复用；外部进程 / 外部
            # llama.cpp（含不响应 HTTP 的纯 TCP 监听）一律 fail-closed 拒绝。
            owned = self._owned_handle(ctx.pm, port)
            if owned is None:
                if self._alias_present(endpoint, alias):
                    raise DeployError(
                        f"端口 {port} 已被外部 llama.cpp 服务占用（加载了同名别名 {alias}），"
                        "本平台不会接管；请释放端口或更换端口。"
                    )
                raise DeployError(
                    f"端口 {port} 已被外部进程占用；请释放端口或更换端口，本平台不会接管或终止外部进程。"
                )
            pid = owned[1]
        else:
            pid = self._start_own(ctx, exe, gguf, alias, port)
        ctx.result.update(
            {
                "endpoint": endpoint,
                "port": port,
                "runtime_model": alias,
                "gguf_path": str(gguf),
                "existing_model_uid": ctx.options.get("existing_model_uid"),
            }
        )
        if pid:
            ctx.result.update(self._identity_fields(pid, gguf, port))
        return {"detail": f"llama.cpp 服务在线：{endpoint}"}

    def stage_verify(self, ctx: DeployContext) -> dict[str, Any]:
        endpoint = ctx.result.get("endpoint")
        alias = ctx.result.get("runtime_model")
        if not endpoint:
            raise DeployError("服务端点缺失，验证失败")
        if not self._alias_present(endpoint, str(alias)):
            raise DeployError(f"模型别名 {alias} 未出现在 llama.cpp 模型列表中，验证失败")
        return {"detail": f"验证通过：{alias} 可由 {endpoint}/v1/chat/completions 调用"}

    # --------------------------------------------------------- lifecycle
    def _verify_owned(self, record: dict[str, Any], pm: Any, port: int) -> dict[str, Any] | None:
        """Verify the record references the single instance this adapter owns."""

        meta = record.get("metadata") or {}
        pid = meta.get("owned_pid")
        if not pid:
            return None
        try:
            pid_int = int(pid)
            port_int = int(port)
        except (TypeError, ValueError):
            return None
        key = f"llamacpp-{port_int}"
        procs = getattr(pm, "_procs", None)
        handle = procs.get(key) if procs else None
        if handle is not None:
            try:
                same_handle = int(handle.pid) == pid_int
            except (TypeError, ValueError):
                same_handle = False
            if not same_handle:
                return None
            return {"pid": pid_int, "probe": None, "via_handle": True}

        probe = _probe_process(pid_int)
        if probe is None:
            return None
        expected_create = meta.get("owned_create_time")
        actual_create = probe.get("create_time")
        if expected_create is None or actual_create is None:
            return None
        try:
            if abs(float(expected_create) - float(actual_create)) > 1.5:
                return None
        except (TypeError, ValueError):
            return None
        cmdline = probe.get("cmdline") or []
        try:
            port_idx = cmdline.index("--port")
            if int(cmdline[port_idx + 1]) != port_int:
                return None
        except (ValueError, IndexError, TypeError):
            return None
        gguf_path = str(meta.get("gguf_path") or "").strip()
        if gguf_path and gguf_path not in " ".join(cmdline):
            return None
        return {"pid": pid_int, "probe": probe, "via_handle": False}

    def start_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        meta = record.get("metadata") or {}
        gguf = self.resolve_gguf_path(record, {}, meta)
        if gguf is None:
            raise DeployError("托管记录缺少 GGUF 文件路径，无法启动")
        gguf = self._validate_gguf(gguf)
        exe = self._resolve_server_exe(settings, {}, meta, paths)
        if exe is None:
            raise DeployError(
                "未检测到受信 llama.cpp（llama-server.exe）；请在设置中指定 llama.cpp 目录或设置 LLAMA_CPP_DIR。"
            )
        alias = _normalize_alias(record.get("runtime_model") or gguf.stem)
        port = self._port_for(record, meta)
        if port is None:
            port = find_free_port(_DEFAULT_PORT_START)
        endpoint = self._endpoint(port)

        if self._is_port_occupied(port):
            # 端口先判占用，再做归属校验；纯 TCP 监听（不响应 HTTP）同样按外部占用拒绝。
            owned = self._verify_owned(record, pm, port)
            if owned is None:
                if self._alias_present(endpoint, alias):
                    raise DeployError(
                        f"端口 {port} 已被外部 llama.cpp 服务占用（加载了同名别名 {alias}），"
                        "本平台不会接管；请释放端口或更换端口。"
                    )
                raise DeployError(
                    f"端口 {port} 已被外部进程占用；请释放端口或更换端口，本平台不会接管或终止外部进程。"
                )
            result: dict[str, Any] = {
                "status": "running",
                "endpoint": endpoint,
                "port": port,
                "detail": "llama.cpp 服务在线",
                "owned_pid": owned["pid"],
                "owned_port": meta.get("owned_port") or port,
            }
            for field in ("owned_create_time", "owned_root", "owned_cmdline"):
                if meta.get(field) is not None:
                    result[field] = meta[field]
            return result

        # 端口空闲：用一个临时 ctx 复用启动/等待逻辑（生命周期启动不经过部署流水线）。
        ctx = DeployContext(
            deployment_id="lifecycle",
            model=dict(record, gguf_path=str(gguf)),
            paths=paths,
            settings=settings,
            options={"existing_model_uid": meta.get("existing_model_uid")},
            runner=None,
            pm=pm,
            log=lambda msg: None,
            progress=lambda pct, msg=None: None,
            cancel_event=threading.Event(),
        )
        pid = self._start_own(ctx, exe, gguf, alias, port)
        result = {"status": "running", "endpoint": endpoint, "port": port, "detail": "llama.cpp 服务已启动"}
        result.update(self._identity_fields(pid, gguf, port))
        return result

    def stop_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        meta = record.get("metadata") or {}
        port = self._port_for(record, meta)
        if port is None:
            return {"status": "stopped", "detail": "该托管记录未登记端口，未停止进程"}
        owned = self._verify_owned(record, pm, port)
        if owned is None:
            return {
                "status": "stopped",
                "detail": "该实例非本工作台自启（外部/共享或身份无法校验），未停止进程",
                "port": port,
                "owned_pid": meta.get("owned_pid"),
            }
        key = f"llamacpp-{port}"
        if owned.get("via_handle"):
            stopped = pm.stop_key(key)
            if not stopped:
                stopped = pm.stop_pid(owned["pid"])
        else:
            stopped = pm.stop_pid(owned["pid"])
        return {
            "status": "stopped" if stopped else "stop_failed",
            "detail": "llama.cpp 服务已停止" if stopped else "停止 llama.cpp 进程失败，请手动检查",
            "port": port,
            "owned_pid": owned["pid"],
        }

    def uninstall_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        # 只停止归属自己的进程；绝不删除原始 GGUF 文件或其目录。
        meta = record.get("metadata") or {}
        gguf = meta.get("gguf_path")
        if gguf:
            return {"detail": f"已移除平台托管登记；原始 GGUF 文件保留在 {gguf}（重新扫描后仍可再次接入/托管）"}
        return {"detail": "已移除平台托管登记；原始模型文件未被删除"}

    def refresh_status(self, record: dict[str, Any]) -> str | None:
        endpoint = record.get("endpoint")
        if not endpoint:
            return None
        meta = record.get("metadata") or {}
        alias = record.get("runtime_model") or meta.get("alias")
        try:
            if not http_ok(f"{endpoint}/v1/models", timeout=1.5):
                return "stopped"
            if alias and not self._alias_present(endpoint, str(alias)):
                return "error"
            return "running"
        except Exception:  # noqa: BLE001
            return "stopped"
