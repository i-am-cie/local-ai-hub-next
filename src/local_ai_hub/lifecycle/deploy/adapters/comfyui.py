"""ComfyUI runtime adapter: auto-install, model file download, custom nodes, lifecycle."""

from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path
from typing import Any

try:  # pragma: no cover - optional runtime dep
    import psutil  # type: ignore
except Exception:  # pragma: no cover
    psutil = None  # type: ignore

from local_ai_hub.lifecycle.core.toolchain import find_comfyui_roots, resolve_custom_hf_endpoint
from local_ai_hub.lifecycle.deploy.adapters.base import RuntimeAdapter
from local_ai_hub.lifecycle.deploy.envpython import system_python
from local_ai_hub.lifecycle.deploy.context import DeployContext, DeployError, safe_model_dirname
from local_ai_hub.lifecycle.deploy.runner import (
    HF_OFFICIAL_ENDPOINT,
    find_free_port,
    hf_endpoint_from_settings,
    hf_url_candidates,
    http_json,
    http_ok,
    port_in_use,
    rewrite_hf_url,
    run_command_checked,
    streaming_download,
    wait_until,
)
from local_ai_hub.lifecycle.services.settings_service import (
    apply_comfyui_port,
    configured_comfyui_port,
    persist_workbench_comfyui_port,
    resolve_comfyui_endpoint,
)

COMFY_REPO = "https://github.com/comfyanonymous/ComfyUI.git"


def _probe_process(pid: int | None) -> dict[str, Any] | None:
    """Return live PID identity facts or ``None`` when dead/inaccessible (anti PID reuse)."""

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


_PYTHON_BASENAMES = {"python.exe", "python", "python3.exe", "python3"}
_LAUNCHER_BASENAMES = {"localaihub.exe", "localaihub"}


def _valid_python(exe: str | None) -> str | None:
    """Return ``exe`` when it is a real Python interpreter, never the packaged launcher."""

    if not exe:
        return None
    try:
        candidate = Path(exe)
        if not candidate.is_file():
            return None
        basename = candidate.name.lower()
        if basename in _LAUNCHER_BASENAMES:
            return None
        return str(candidate) if basename in _PYTHON_BASENAMES else None
    except OSError:
        return None


def _python_for_root(root: Path) -> str:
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
    for command in ("python", "python3"):
        system = _valid_python(shutil.which(command))
        if system:
            return system
    try:
        found = system_python()
        validated = _valid_python(found)
        if validated:
            return validated
    except RuntimeError:
        pass
    raise DeployError(
        "未找到可用的 Python 解释器（请勿使用 LocalAIHub.exe）；请安装 Python 3.11+，"
        "或设置环境变量 LAH_PYTHON 指向可用解释器。"
    )


class ComfyUIAdapter(RuntimeAdapter):
    id = "comfyui"
    label = "ComfyUI"

    # ---------------------------------------------------------- helpers
    def _spec(self, model: dict[str, Any]) -> dict[str, Any]:
        return ((model.get("deploy") or {}).get("comfyui")) or {}

    def _find_root(self, paths: Any, settings: dict[str, Any]) -> Path | None:
        extra = (settings.get("scan") or {}).get("extra_roots") or []
        roots = find_comfyui_roots(paths, extra)
        return roots[0] if roots else None

    def _endpoint(self, port: int) -> str:
        return f"http://127.0.0.1:{port}"

    def _api_up(self, port: int) -> bool:
        return http_ok(f"{self._endpoint(port)}/system_stats", timeout=2.0)

    def _start_service(self, ctx: DeployContext, root: Path, port: int) -> int:
        python_exe = _python_for_root(root)
        key = f"comfyui-{port}"
        if port_in_use(port):
            raise DeployError(
                f"端口 {port} 已被占用（未响应 ComfyUI 健康检查），请释放该端口或更换 ComfyUI 端口后重试。"
            )
        log_path = ctx.paths.logs_dir / f"comfyui-{port}.log"
        cmd = [python_exe, "main.py", "--listen", "127.0.0.1", "--port", str(port)]
        pid = ctx.pm.start_background(key, cmd, cwd=str(root), log_path=str(log_path))
        ctx.log(f"已启动 ComfyUI（PID {pid}，端口 {port}，日志 {log_path}）")
        if not wait_until(lambda: self._api_up(port), timeout=180.0, interval=1.0, cancel_event=ctx.cancel_event):
            # 健康检查超时后回收刚拉起的子进程，避免残留无法绑定端口的后台实例。
            ctx.pm.stop_key(key)
            raise DeployError(f"ComfyUI 启动超时，请查看日志：{log_path}")
        return pid

    # ----------------------------------------------------------- install
    def _install_comfyui(self, ctx: DeployContext) -> Path:
        target = ctx.paths.work_dir / "ComfyUI"
        ctx.log("未检测到本地 ComfyUI，开始从官方仓库安装源码版…")
        if not (target / "main.py").is_file():
            if target.exists():
                shutil.rmtree(target, ignore_errors=True)
            target.parent.mkdir(parents=True, exist_ok=True)
            run_command_checked(
                ctx.runner,
                ["git", "clone", "--depth", "1", COMFY_REPO, str(target)],
                timeout=1200,
                on_chunk=ctx.log_stream,
                cancel_event=ctx.cancel_event,
                error_prefix="克隆 ComfyUI 仓库失败",
                log=ctx.log,
            )
            ctx.flush_stream()
        venv_dir = target / ".venv"
        venv_python = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not venv_python.is_file():
            ctx.log("创建 ComfyUI 虚拟环境…")
            try:
                base_python = system_python()
            except RuntimeError as exc:
                raise DeployError(str(exc)) from exc
            run_command_checked(
                ctx.runner,
                [base_python, "-m", "venv", str(venv_dir)],
                timeout=300,
                on_chunk=ctx.log_stream,
                cancel_event=ctx.cancel_event,
                error_prefix="创建虚拟环境失败",
            )
            ctx.flush_stream()
        ctx.log("安装 PyTorch（CUDA 12.4 轮子，体积较大，请耐心等待）…")
        run_command_checked(
            ctx.runner,
            [
                str(venv_python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "torch",
                "torchvision",
                "torchaudio",
                "--index-url",
                "https://download.pytorch.org/whl/cu124",
            ],
            timeout=3600,
            on_chunk=ctx.log_stream,
            cancel_event=ctx.cancel_event,
            error_prefix="安装 PyTorch 失败",
            log=ctx.log,
        )
        ctx.flush_stream()
        ctx.log("安装 ComfyUI 依赖…")
        run_command_checked(
            ctx.runner,
            [
                str(venv_python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "-r",
                str(target / "requirements.txt"),
            ],
            timeout=3600,
            on_chunk=ctx.log_stream,
            cancel_event=ctx.cancel_event,
            error_prefix="安装 ComfyUI 依赖失败",
            log=ctx.log,
        )
        ctx.flush_stream()
        return target

    # ------------------------------------------------------------ stages
    def stage_preflight(self, ctx: DeployContext) -> dict[str, Any]:
        spec = self._spec(ctx.model)
        files = spec.get("files") or []
        if not files:
            raise DeployError("模型目录未提供 ComfyUI 下载清单")
        need_gb = float(ctx.model.get("size_gb") or 0)
        root = self._find_root(ctx.paths, ctx.settings)
        check_dir = root / "models" if root else ctx.paths.data_dir
        # Also make sure the disk expected to host files has room.
        usage = shutil.disk_usage(str(check_dir if check_dir.exists() else check_dir.parent))
        free_gb = usage.free / 1024**3
        if free_gb < need_gb * 1.1 + 1.0:
            raise DeployError(f"模型目录所在磁盘剩余 {free_gb:.1f} GB，不足以容纳约 {need_gb} GB 的模型文件")
        ctx.log(f"目标模型：{ctx.model['name']} · 工作流 {spec.get('workflow')} · 权重约 {need_gb} GB")
        ctx.log(f"ComfyUI：{root if root else '未安装（将自动安装源码版）'} · 可用空间 {free_gb:.1f} GB ✓")
        if spec.get("custom_nodes"):
            ctx.log("需要自定义节点：" + "、".join(n.get("name", "?") for n in spec["custom_nodes"]))
        return {"detail": f"磁盘余量 {free_gb:.1f} GB，满足需求"}

    def stage_prepare_runtime(self, ctx: DeployContext) -> dict[str, Any]:
        root = self._find_root(ctx.paths, ctx.settings)
        if root is None:
            root = self._install_comfyui(ctx)
        ctx.stages_data["comfyui_root"] = str(root)
        spec = self._spec(ctx.model)
        preferred = int(ctx.options.get("port") or configured_comfyui_port(ctx.settings))
        port = preferred
        if self._api_up(preferred):
            ctx.log(f"检测到 ComfyUI 已在端口 {preferred} 运行，直接复用")
            ctx.stages_data["comfyui_pid"] = None
        else:
            if port_in_use(preferred):
                port = find_free_port(preferred + 1)
                ctx.log(f"端口 {preferred} 被占用，改用 {port}")
                # Write the fallback port back to the live settings dict so the
                # manifest / later lifecycle steps resolve the actual instance,
                # and persist it to the settings file so the next launch /
                # settings reload reads the same port.
                apply_comfyui_port(ctx.settings, port)
                persist_workbench_comfyui_port(ctx.paths.settings_file, port)
            pid = self._start_service(ctx, root, port)
            ctx.stages_data["comfyui_pid"] = pid
        ctx.stages_data["comfyui_port"] = port
        ctx.stages_data["comfyui_python"] = _python_for_root(root)
        ctx.log(f"ComfyUI 就绪：{self._endpoint(port)} · 根目录 {root}")
        return {"detail": f"ComfyUI 就绪（{root} · 端口 {port}）"}

    def stage_download(self, ctx: DeployContext) -> dict[str, Any]:
        spec = self._spec(ctx.model)
        root = Path(ctx.stages_data["comfyui_root"])
        files = spec.get("files") or []
        total_gb = sum(float(f.get("size_gb") or 0) for f in files) or 1.0
        completed_gb = 0.0
        installed: list[str] = []

        for index, item in enumerate(files, start=1):
            target_rel = str(item["target"]).replace("\\", "/").lstrip("/")
            dest = (root / "models" / target_rel).resolve()
            models_dir = (root / "models").resolve()
            if models_dir not in dest.parents:
                raise DeployError(f"非法的模型目标路径：{target_rel}")
            expected_bytes = int(float(item.get("size_gb") or 0) * 1024**3)
            if dest.exists() and (expected_bytes == 0 or dest.stat().st_size >= expected_bytes * 0.9):
                ctx.log(f"[{index}/{len(files)}] 已存在，跳过：{target_rel}")
                installed.append(target_rel)
                completed_gb += float(item.get("size_gb") or 0)
                continue
            ctx.log(f"[{index}/{len(files)}] 下载 {target_rel}（约 {item.get('size_gb')} GB）")
            base_gb = completed_gb

            def on_progress(
                pct: int, msg: str, _base: float = base_gb, _size: float = float(item.get("size_gb") or 0)
            ) -> None:
                overall = 8 + int(((_base + _size * pct / 100.0) / total_gb) * 84)
                # Keep the runner's size/speed payload in the stage detail instead
                # of discarding it.
                ctx.progress(min(overall, 92), f"下载 {target_rel} · {pct}% · {msg}")

            endpoint = hf_endpoint_from_settings(ctx.settings)
            custom_endpoint = resolve_custom_hf_endpoint(ctx.settings)
            if custom_endpoint:
                endpoint = custom_endpoint
                candidates = [
                    rewrite_hf_url(str(item["url"]), custom_endpoint),
                    rewrite_hf_url(str(item["url"]), HF_OFFICIAL_ENDPOINT),
                ]
            else:
                candidates = hf_url_candidates(str(item["url"]), endpoint)
            last_error: DeployError | None = None
            for candidate_index, candidate_url in enumerate(candidates):
                try:
                    streaming_download(
                        candidate_url,
                        dest,
                        on_progress=on_progress,
                        cancel_event=ctx.cancel_event,
                        timeout=120.0,
                        log=ctx.log,
                        expected_sha256=str(item.get("sha256") or "") or None,
                    )
                    last_error = None
                    break
                except DeployError as exc:
                    last_error = exc
                    if ctx.cancel_event.is_set() or candidate_index >= len(candidates) - 1:
                        raise
                    ctx.log(f"下载源失败（{exc}），自动切换备用源重试：{candidates[candidate_index + 1]}")
            if last_error is not None:
                raise DeployError(f"所有下载源均失败（{last_error}）。当前/备用源：" + "、".join(candidates))
            installed.append(target_rel)
            completed_gb += float(item.get("size_gb") or 0)
        ctx.result["installed_files"] = installed
        ctx.stages_data["installed_files"] = installed
        return {"detail": f"已下载 {len(installed)} 个模型文件到 {root / 'models'}"}

    def stage_configure(self, ctx: DeployContext) -> dict[str, Any]:
        spec = self._spec(ctx.model)
        root = Path(ctx.stages_data["comfyui_root"])
        cloned: list[str] = []
        for node in spec.get("custom_nodes") or []:
            name = str(node.get("name") or "").strip()
            repo = str(node.get("repo") or "").strip()
            if not name or not repo:
                continue
            node_dir = root / "custom_nodes" / name
            if node_dir.is_dir():
                ctx.log(f"自定义节点已存在：{name}")
                continue
            ctx.log(f"克隆自定义节点：{name} ← {repo}")
            run_command_checked(
                ctx.runner,
                ["git", "clone", "--depth", "1", repo, str(node_dir)],
                timeout=600,
                on_chunk=ctx.log_stream,
                cancel_event=ctx.cancel_event,
                error_prefix=f"克隆自定义节点 {name} 失败",
                log=ctx.log,
            )
            ctx.flush_stream()
            cloned.append(name)
        ctx.stages_data["cloned_nodes"] = cloned
        ctx.stages_data["needs_restart"] = bool(cloned and ctx.stages_data.get("comfyui_pid"))

        manifest_dir = ctx.paths.work_dir / ctx.deployment_id
        manifest_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "deployment_id": ctx.deployment_id,
            "model_id": ctx.model["id"],
            "runtime": "comfyui",
            "comfyui_root": str(root),
            "port": ctx.stages_data.get("comfyui_port"),
            "workflow": spec.get("workflow"),
            "installed_files": ctx.stages_data.get("installed_files", []),
            "custom_nodes": [n.get("name") for n in (spec.get("custom_nodes") or [])],
        }
        (manifest_dir / "model_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        detail = "已写入部署清单" + (f"，新增自定义节点：{'、'.join(cloned)}" if cloned else "")
        return {"detail": detail}

    def stage_install_deps(self, ctx: DeployContext) -> dict[str, Any]:
        spec = self._spec(ctx.model)
        root = Path(ctx.stages_data["comfyui_root"])
        python_exe = ctx.stages_data.get("comfyui_python") or _python_for_root(root)
        installed_any = False
        for node in spec.get("custom_nodes") or []:
            node_dir = root / "custom_nodes" / str(node.get("name") or "")
            req = node_dir / "requirements.txt"
            if not req.is_file():
                continue
            installed_any = True
            ctx.log(f"安装自定义节点依赖：{node.get('name')}")
            run_command_checked(
                ctx.runner,
                [python_exe, "-m", "pip", "install", "--disable-pip-version-check", "-r", str(req)],
                timeout=1800,
                on_chunk=ctx.log_stream,
                cancel_event=ctx.cancel_event,
                error_prefix=f"安装自定义节点 {node.get('name')} 依赖失败",
                log=ctx.log,
            )
            ctx.flush_stream()
        if not installed_any:
            return {"skipped": True, "detail": "未使用自定义节点，ComfyUI 内置依赖已满足"}
        return {"detail": "自定义节点依赖安装完成"}

    def _identity_fields(self, pid: int | None, root: Path, port: int) -> dict[str, Any]:
        """Persistable ownership facts for a process this adapter started."""

        if not pid:
            return {}
        probe = _probe_process(pid)
        fields: dict[str, Any] = {
            "owned_pid": int(pid),
            "owned_port": int(port),
            "owned_root": str(root.resolve()) if root.is_dir() else str(root),
        }
        if probe:
            if probe.get("create_time") is not None:
                fields["owned_create_time"] = probe["create_time"]
            if probe.get("cmdline"):
                fields["owned_cmdline"] = list(probe["cmdline"])
        return fields

    def stage_start_service(self, ctx: DeployContext) -> dict[str, Any]:
        root = Path(ctx.stages_data["comfyui_root"])
        port = int(ctx.stages_data.get("comfyui_port") or configured_comfyui_port(ctx.settings))
        pid = ctx.stages_data.get("comfyui_pid")
        if ctx.stages_data.get("needs_restart") and pid:
            ctx.log("自定义节点已变更，重启 ComfyUI 使其生效…")
            ctx.pm.stop_key(f"comfyui-{port}")
            pid = self._start_service(ctx, root, port)
            ctx.stages_data["comfyui_pid"] = pid
        elif not self._api_up(port):
            ctx.log("ComfyUI 服务未响应，尝试重新启动…")
            pid = self._start_service(ctx, root, port)
            ctx.stages_data["comfyui_pid"] = pid
        ctx.result.update(
            {
                "endpoint": self._endpoint(port),
                "port": port,
                "comfyui_root": str(root),
                "comfyui_python": ctx.stages_data.get("comfyui_python"),
                "owned_pid": ctx.stages_data.get("comfyui_pid"),
                "workflow": self._spec(ctx.model).get("workflow"),
                "installed_files": ctx.stages_data.get("installed_files", []),
            }
        )
        ctx.result.update(self._identity_fields(ctx.stages_data.get("comfyui_pid"), root, port))
        return {"detail": f"ComfyUI 服务在线：{self._endpoint(port)}"}

    def _list_checkpoints(self, endpoint: str) -> list[str]:
        try:
            info = http_json(f"{endpoint}/object_info/CheckpointLoaderSimple", timeout=10)
            return list(info["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0])
        except Exception:  # noqa: BLE001
            return []

    def stage_verify(self, ctx: DeployContext) -> dict[str, Any]:
        fallback_port = configured_comfyui_port(ctx.settings)
        endpoint = ctx.result.get("endpoint") or self._endpoint(int(ctx.result.get("port") or fallback_port))
        spec = self._spec(ctx.model)
        if not http_ok(f"{endpoint}/system_stats", timeout=3):
            raise DeployError("无法访问 ComfyUI /system_stats，验证失败")
        workflow = spec.get("workflow")
        if workflow == "checkpoint_txt2img":
            ckpt_targets = [
                f["target"] for f in spec.get("files", []) if str(f.get("target", "")).startswith("checkpoints/")
            ]
            ckpts = self._list_checkpoints(endpoint)
            missing = [Path(t).name for t in ckpt_targets if Path(t).name not in ckpts]
            if missing and ctx.stages_data.get("comfyui_pid") and not ctx.stages_data.get("restarted_for_verify"):
                ctx.log(f"ComfyUI 尚未识别模型 {missing}，重启后重试…")
                root = Path(ctx.stages_data["comfyui_root"])
                port = int(ctx.result.get("port") or fallback_port)
                ctx.pm.stop_key(f"comfyui-{port}")
                pid = self._start_service(ctx, root, port)
                ctx.stages_data["comfyui_pid"] = pid
                ctx.stages_data["restarted_for_verify"] = True
                ctx.result["owned_pid"] = pid
                ctx.result.update(self._identity_fields(pid, root, port))
                ckpts = self._list_checkpoints(endpoint)
                missing = [Path(t).name for t in ckpt_targets if Path(t).name not in ckpts]
            if missing:
                raise DeployError(
                    f"ComfyUI 未识别已下载的模型文件：{', '.join(missing)}；请确认文件位于 models/checkpoints 并重启 ComfyUI"
                )
            ctx.result["runtime_model"] = ckpt_targets[0] if ckpt_targets else workflow
        else:
            ctx.result["runtime_model"] = workflow
        ctx.result["needs_workflow_template"] = workflow != "checkpoint_txt2img"
        return {"detail": f"验证通过：ComfyUI 在线，工作流 {workflow}"}

    # --------------------------------------------------------- lifecycle
    def _record_meta(self, record: dict[str, Any]) -> dict[str, Any]:
        return record.get("metadata") or {}

    def _ensure_service_for_record(
        self,
        record: dict[str, Any],
        paths: Any,
        pm: Any,
        settings: dict[str, Any] | None = None,
    ) -> tuple[bool, int | None]:
        port, endpoint = resolve_comfyui_endpoint(record, settings)
        if http_ok(f"{endpoint}/system_stats", timeout=2):
            return True, None
        meta = self._record_meta(record)
        root = Path(meta.get("comfyui_root") or "")
        python_exe = meta.get("comfyui_python") or (_python_for_root(root) if root.exists() else None)
        if not root.is_dir() or not python_exe or not (root / "main.py").is_file():
            return False, None
        if port_in_use(port):
            raise DeployError(f"端口 {port} 已被占用，ComfyUI 无法绑定；请释放该端口或更换 ComfyUI 端口后重试。")
        log_path = paths.logs_dir / f"comfyui-{port}.log"
        key = f"comfyui-{port}"
        pid = pm.start_background(
            key,
            [python_exe, "main.py", "--listen", "127.0.0.1", "--port", str(port)],
            cwd=str(root),
            log_path=str(log_path),
        )
        ok = wait_until(lambda: http_ok(f"{endpoint}/system_stats", timeout=2), timeout=180.0, interval=1.0)
        if not ok:
            # 超时后回收刚拉起的子进程，避免残留无法绑定端口的后台实例。
            pm.stop_key(key)
            return False, None
        return ok, pid

    def _resolve_owned_port(self, record: dict[str, Any], settings: dict[str, Any]) -> int:
        """Port the record actually owned: meta.owned_port > record.port > config."""

        meta = self._record_meta(record)
        for candidate in (meta.get("owned_port"), record.get("port")):
            try:
                if candidate:
                    return int(candidate)
            except (TypeError, ValueError):
                pass
        port, _endpoint = resolve_comfyui_endpoint(record, settings)
        return int(port)

    def _verify_owned(self, record: dict[str, Any], pm: Any, port: int) -> dict[str, Any] | None:
        """Verify the record references the single live instance this adapter owns.

        An in-process Popen handle is trusted by object identity. After a
        restart, a raw PID is only trusted with recorded create_time + root +
        explicit port match, so stale or recycled PIDs are never signalled.
        """

        meta = self._record_meta(record)
        pid = meta.get("owned_pid")
        if not pid:
            return None
        try:
            pid_int = int(pid)
            port_int = int(port)
        except (TypeError, ValueError):
            return None
        key = f"comfyui-{port_int}"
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
        raw_root = str(meta.get("owned_root") or meta.get("comfyui_root") or "").strip()
        if not raw_root:
            return None
        root = Path(raw_root)
        try:
            root_text = str(root.resolve())
            main_py = str((root / "main.py").resolve())
        except OSError:
            root_text, main_py = raw_root, str(root / "main.py")
        cmdline = probe.get("cmdline") or []
        cmdline_text = " ".join(str(part) for part in cmdline)
        cwd = str(probe.get("cwd") or "")
        if main_py not in cmdline_text and root_text not in cmdline_text and root_text != cwd:
            return None
        try:
            port_idx = cmdline.index("--port")
            if int(cmdline[port_idx + 1]) != port_int:
                return None
        except (ValueError, IndexError, TypeError):
            return None
        return {"pid": pid_int, "probe": probe, "via_handle": False}

    def start_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        meta = self._record_meta(record)
        root = Path(meta.get("comfyui_root") or "")
        missing = []
        for rel in meta.get("installed_files") or []:
            if root and not (root / "models" / rel).exists():
                missing.append(rel)
        if missing:
            raise DeployError(f"模型文件缺失：{', '.join(missing)}，请重新部署")
        port, endpoint = resolve_comfyui_endpoint(record, settings)
        ok, pid = self._ensure_service_for_record(record, paths, pm, settings)
        if not ok:
            raise DeployError("ComfyUI 服务启动失败或超时")
        result: dict[str, Any] = {
            "status": "running",
            "endpoint": endpoint,
            "port": port,
            "detail": "ComfyUI 服务在线",
        }
        if pid:
            result.update(self._identity_fields(pid, root, port))
        else:
            # Service was already online. Only carry ownership forward when the
            # persisted instance is verified on its own actual port; never
            # relabel an old owned instance as the newly configured port.
            owned_port = self._resolve_owned_port(record, settings)
            if self._verify_owned(record, pm, owned_port) is not None:
                result["owned_pid"] = meta.get("owned_pid")
                result["owned_port"] = owned_port
                for field in ("owned_create_time", "owned_root", "owned_cmdline"):
                    if meta.get(field) is not None:
                        result[field] = meta[field]
                if not result.get("owned_root") and root:
                    result["owned_root"] = str(root.resolve()) if root.is_dir() else str(root)
        return result

    def stop_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        meta = self._record_meta(record)
        port = self._resolve_owned_port(record, settings)
        owned = self._verify_owned(record, pm, port)
        if owned is None:
            return {
                "status": "stopped",
                "detail": "该实例非本工作台自启（外部/共享或身份无法校验），未停止进程",
                "port": port,
                "owned_pid": meta.get("owned_pid"),
            }
        key = f"comfyui-{port}"
        if owned.get("via_handle"):
            stopped = pm.stop_key(key)
            if not stopped:
                stopped = pm.stop_pid(owned["pid"])
        else:
            stopped = pm.stop_pid(owned["pid"])
        return {
            "status": "stopped" if stopped else "stop_failed",
            "detail": "ComfyUI 服务已停止" if stopped else "停止 ComfyUI 进程失败，请手动检查",
            "port": port,
            "owned_pid": owned["pid"],
        }

    def uninstall_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        meta = self._record_meta(record)
        root = Path(meta.get("comfyui_root") or "")
        removed = 0
        if root.is_dir():
            models_dir = (root / "models").resolve()
            for rel in meta.get("installed_files") or []:
                target = (models_dir / rel).resolve()
                if models_dir in target.parents and target.is_file():
                    try:
                        target.unlink()
                        removed += 1
                    except OSError:
                        pass
        return {"detail": f"已删除 {removed} 个模型权重文件"}

    def refresh_status(self, record: dict[str, Any]) -> str | None:
        endpoint = record.get("endpoint")
        if not endpoint:
            return None
        try:
            return "running" if http_ok(f"{endpoint}/system_stats", timeout=1.5) else "stopped"
        except Exception:  # noqa: BLE001
            return "stopped"
