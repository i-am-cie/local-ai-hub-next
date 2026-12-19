"""Generic Python runtime adapter for 3D / research models.

Pipeline: venv → git clone → HuggingFace snapshot → pip requirements → launch
entry command → health check. Each model gets an isolated directory under
``data/environments/<model_id>`` and ``data/work/python-models/<model_id>``.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from local_ai_hub.lifecycle.deploy.adapters.base import RuntimeAdapter
from local_ai_hub.lifecycle.deploy.envpython import system_python
from local_ai_hub.lifecycle.deploy.context import DeployCancelled, DeployContext, DeployError, safe_model_dirname
from local_ai_hub.lifecycle.deploy.runner import (
    find_free_port,
    hf_endpoint_candidates,
    hf_endpoint_from_settings,
    http_ok,
    port_in_use,
    run_command_checked,
    wait_until,
)


def _python_interpreter(launch: dict[str, Any], settings: dict[str, Any] | None) -> str:
    """Pick a real interpreter; never return the packaged LocalAIHub.exe."""

    from local_ai_hub.config import _is_frozen_self, discover_python_exe

    venv_py = str(launch.get("venv_py") or "").strip()
    if venv_py and Path(venv_py).is_file() and not _is_frozen_self(venv_py):
        return venv_py
    found, _source = discover_python_exe(settings)
    if found and not _is_frozen_self(found):
        return found
    raise DeployError("需要 Python 3.11+，未找到可用解释器。请选择 Python 路径，或安装对应运行环境")


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


class PythonRuntimeAdapter(RuntimeAdapter):
    id = "python"
    label = "Python 环境"

    def _spec(self, model: dict[str, Any]) -> dict[str, Any]:
        return ((model.get("deploy") or {}).get("python")) or {}

    def _model_dir(self, ctx: DeployContext) -> Path:
        return ctx.paths.work_dir / "python-models" / safe_model_dirname(ctx.model["id"])

    def _venv_dir(self, ctx: DeployContext) -> Path:
        return ctx.paths.envs_dir / safe_model_dirname(ctx.model["id"])

    def _venv_py(self, ctx: DeployContext) -> Path:
        return _venv_python(self._venv_dir(ctx))

    def _endpoint(self, port: int, health_path: str = "/") -> str:
        base = f"http://127.0.0.1:{port}"
        return base + (health_path if health_path.startswith("/") else "/" + health_path)

    # ------------------------------------------------------------ stages
    def stage_preflight(self, ctx: DeployContext) -> dict[str, Any]:
        spec = self._spec(ctx.model)
        if not spec.get("repo"):
            raise DeployError("模型目录缺少 Python 运行时的仓库地址")
        if not shutil.which("git"):
            raise DeployError("需要 git 命令来拉取模型仓库，请先安装 Git")
        need_gb = float(ctx.model.get("size_gb") or 0)
        usage = shutil.disk_usage(str(ctx.paths.data_dir))
        free_gb = usage.free / 1024**3
        if free_gb < need_gb * 1.5 + 2.0:
            raise DeployError(f"磁盘剩余 {free_gb:.1f} GB，不足以容纳模型（约 {need_gb} GB）与虚拟环境依赖")
        ctx.log(f"目标模型：{ctx.model['name']} · Python 独立环境 · 预计占用 {need_gb} GB")
        ctx.log(f"可用空间 {free_gb:.1f} GB ✓")
        return {"detail": f"磁盘余量 {free_gb:.1f} GB，满足需求"}

    def stage_prepare_runtime(self, ctx: DeployContext) -> dict[str, Any]:
        venv_dir = self._venv_dir(ctx)
        venv_py = self._venv_py(ctx)
        if not venv_py.is_file():
            ctx.log(f"创建独立虚拟环境：{venv_dir}")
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
                error_prefix="创建 Python 虚拟环境失败",
            )
            ctx.flush_stream()
        if not venv_py.is_file():
            raise DeployError(f"虚拟环境创建后未找到解释器：{venv_py}")
        ctx.log("确保 huggingface_hub 可用于下载权重…")
        run_command_checked(
            ctx.runner,
            [str(venv_py), "-m", "pip", "install", "--disable-pip-version-check", "-q", "huggingface_hub"],
            timeout=600,
            on_chunk=ctx.log_stream,
            cancel_event=ctx.cancel_event,
            error_prefix="安装 huggingface_hub 失败",
            log=ctx.log,
        )
        ctx.flush_stream()
        ctx.stages_data["venv_py"] = str(venv_py)
        return {"detail": f"虚拟环境就绪：{venv_dir}"}

    def stage_download(self, ctx: DeployContext) -> dict[str, Any]:
        spec = self._spec(ctx.model)
        model_dir = self._model_dir(ctx)
        repo_dir = model_dir / "repo"
        weights_dir = model_dir / "weights"
        ctx.stages_data["model_dir"] = str(model_dir)
        ctx.stages_data["repo_dir"] = str(repo_dir)
        ctx.stages_data["weights_dir"] = str(weights_dir)

        if (repo_dir / ".git").exists():
            ctx.log(f"仓库已存在，跳过克隆：{repo_dir}")
        else:
            repo_dir.parent.mkdir(parents=True, exist_ok=True)
            ctx.log(f"克隆模型仓库：{spec['repo']}")
            run_command_checked(
                ctx.runner,
                ["git", "clone", "--depth", "1", str(spec["repo"]), str(repo_dir)],
                timeout=1800,
                on_chunk=ctx.log_stream,
                cancel_event=ctx.cancel_event,
                error_prefix="克隆模型仓库失败",
                log=ctx.log,
            )
            ctx.flush_stream()

        weights_repo = spec.get("weights_repo")
        if weights_repo:
            weights_dir.mkdir(parents=True, exist_ok=True)
            allow = spec.get("weights_allow") or ["*"]
            ctx.log(f"下载模型权重：{weights_repo} → {weights_dir}")
            script = (
                "import sys, json\n"
                "from huggingface_hub import snapshot_download\n"
                "repo, dest = sys.argv[1], sys.argv[2]\n"
                "patterns = json.loads(sys.argv[3])\n"
                "snapshot_download(repo_id=repo, local_dir=dest, allow_patterns=patterns)\n"
                "print('WEIGHTS_OK')\n"
            )
            script_path = model_dir / "download_weights.py"
            script_path.write_text(script, encoding="utf-8")
            venv_py = ctx.stages_data.get("venv_py") or str(self._venv_py(ctx))
            endpoints = hf_endpoint_candidates(hf_endpoint_from_settings(ctx.settings))
            last_error = ""
            for endpoint_index, endpoint in enumerate(endpoints):
                env = dict(os.environ)
                env["HF_ENDPOINT"] = endpoint
                ctx.log(f"使用 Hugging Face 下载源：{endpoint}")
                rc, out, err = ctx.runner.run(
                    [venv_py, str(script_path), str(weights_repo), str(weights_dir), json.dumps(allow)],
                    timeout=12 * 3600,
                    env=env,
                    on_chunk=ctx.log_stream,
                    cancel_event=ctx.cancel_event,
                )
                ctx.flush_stream()
                if rc == 0:
                    break
                if ctx.cancel_event.is_set():
                    raise DeployCancelled("下载已取消")
                last_error = (out or err or "").strip()[-300:]
                if endpoint_index >= len(endpoints) - 1:
                    raise DeployError(f"下载权重失败（退出码 {rc}）：{last_error}")
                ctx.log(f"下载源 {endpoint} 失败，自动切换备用源重试：{endpoints[endpoint_index + 1]}")
        else:
            ctx.log("该模型无独立权重仓库，仓库自带权重/脚本")
        return {"detail": "模型仓库与权重下载完成"}

    def stage_configure(self, ctx: DeployContext) -> dict[str, Any]:
        spec = self._spec(ctx.model)
        model_dir = Path(ctx.stages_data.get("model_dir") or self._model_dir(ctx))
        repo_dir = Path(ctx.stages_data.get("repo_dir") or (model_dir / "repo"))
        port = int(ctx.options.get("port") or spec.get("port") or 7860)
        launch = {
            "deployment_id": ctx.deployment_id,
            "model_id": ctx.model["id"],
            "runtime": "python",
            "repo_dir": str(repo_dir),
            "weights_dir": str(model_dir / "weights"),
            "entry": spec.get("entry"),
            "port": port,
            "health_path": spec.get("health_path") or "/",
            "venv_py": ctx.stages_data.get("venv_py") or str(self._venv_py(ctx)),
        }
        model_dir.mkdir(parents=True, exist_ok=True)
        (model_dir / "launch.json").write_text(json.dumps(launch, ensure_ascii=False, indent=2), encoding="utf-8")
        ctx.stages_data["launch"] = launch
        return {"detail": "已写入 launch.json 与运行脚本配置"}

    def stage_install_deps(self, ctx: DeployContext) -> dict[str, Any]:
        spec = self._spec(ctx.model)
        repo_dir = Path(ctx.stages_data.get("repo_dir") or (self._model_dir(ctx) / "repo"))
        req_name = spec.get("requirements") or "requirements.txt"
        req_file = repo_dir / req_name
        venv_py = ctx.stages_data.get("venv_py") or str(self._venv_py(ctx))
        if not req_file.is_file():
            return {"skipped": True, "detail": f"仓库未提供 {req_name}，跳过依赖安装"}
        ctx.log(f"安装模型依赖：{req_file}")
        run_command_checked(
            ctx.runner,
            [venv_py, "-m", "pip", "install", "--disable-pip-version-check", "-r", str(req_file)],
            timeout=3 * 3600,
            on_chunk=ctx.log_stream,
            cancel_event=ctx.cancel_event,
            error_prefix="安装模型 Python 依赖失败",
            log=ctx.log,
        )
        ctx.flush_stream()
        return {"detail": "Python 依赖安装完成"}

    def _start_entry(self, ctx: DeployContext, launch: dict[str, Any], port: int) -> int:
        venv_py = launch["venv_py"]
        entry = str(launch.get("entry") or "").strip()
        tokens = shlex.split(entry, posix=(os.name != "nt"))
        if tokens and tokens[0].lower() in {"python", "python3", "py"}:
            tokens[0] = venv_py
        elif tokens and tokens[0].endswith(".py"):
            tokens = [venv_py] + tokens
        env = os.environ.copy()
        env["LAH_MODEL_PORT"] = str(port)
        env["LAH_WEIGHTS_DIR"] = launch.get("weights_dir", "")
        env["HF_HOME"] = str(Path(launch.get("weights_dir", "")).parent / "hf_home")
        model_id = safe_model_dirname(launch.get("model_id", "model"))
        log_path = ctx.paths.logs_dir / f"model-{model_id}-{port}.log"
        pid = ctx.pm.start_background(f"python-model-{model_id}-{port}", tokens, cwd=launch.get("repo_dir"), log_path=str(log_path), env=env)
        ctx.log(f"已启动模型服务（PID {pid}，端口 {port}，日志 {log_path}）")
        health_url = self._endpoint(port, launch.get("health_path") or "/")
        if not wait_until(lambda: http_ok(health_url, timeout=2), timeout=240.0, interval=1.2, cancel_event=ctx.cancel_event):
            raise DeployError(f"模型服务启动超时（{health_url}），请查看日志：{log_path}")
        return pid

    def stage_start_service(self, ctx: DeployContext) -> dict[str, Any]:
        launch = ctx.stages_data.get("launch") or {}
        preferred = int(launch.get("port") or 7860)
        port = preferred
        if port_in_use(preferred):
            port = find_free_port(preferred + 1)
            ctx.log(f"端口 {preferred} 被占用，改用 {port}")
        ctx.result["port"] = port
        ctx.result["endpoint_base"] = f"http://127.0.0.1:{port}"
        pid = self._start_entry(ctx, launch, port)
        ctx.stages_data["python_pid"] = pid
        ctx.result.update(
            {
                "endpoint": self._endpoint(port, launch.get("health_path") or "/"),
                "port": port,
                "owned_pid": pid,
                "model_dir": launch.get("repo_dir"),
                "repo_dir": launch.get("repo_dir"),
                "weights_dir": launch.get("weights_dir"),
                "venv_dir": str(self._venv_dir(ctx)),
                "runtime_model": launch.get("entry"),
            }
        )
        return {"detail": f"模型服务已启动：http://127.0.0.1:{port}"}

    def stage_verify(self, ctx: DeployContext) -> dict[str, Any]:
        endpoint = ctx.result.get("endpoint") or ""
        if not endpoint or not http_ok(endpoint, timeout=4):
            raise DeployError("模型服务健康检查未通过")
        return {"detail": f"验证通过：{endpoint} 可访问"}

    # --------------------------------------------------------- lifecycle
    def _launch(self, record: dict[str, Any], paths: Any) -> dict[str, Any]:
        meta = record.get("metadata") or {}
        model_dir = meta.get("model_dir") or str(paths.work_dir / "python-models" / safe_model_dirname(record.get("model_id") or ""))
        # model_dir stored is repo dir; launch.json sits one level up.
        launch_path = Path(model_dir).parent / "launch.json"
        if launch_path.is_file():
            return json.loads(launch_path.read_text(encoding="utf-8"))
        return {
            "repo_dir": model_dir,
            "weights_dir": meta.get("weights_dir"),
            "entry": record.get("runtime_model") or "",
            "port": record.get("port") or 7860,
            "health_path": "/",
            "venv_py": meta.get("venv_py") or "",
            "model_id": record.get("model_id"),
        }

    def start_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        launch = self._launch(record, paths)
        port = int(record.get("port") or launch.get("port") or 7860)
        health_url = self._endpoint(port, launch.get("health_path") or "/")
        if http_ok(health_url, timeout=2):
            return {"status": "running", "endpoint": health_url, "detail": "模型服务已在线"}
        if port_in_use(port):
            port = find_free_port(port + 1)
            health_url = self._endpoint(port, launch.get("health_path") or "/")
        tokens = shlex.split(str(launch.get("entry") or ""), posix=(os.name != "nt"))
        if tokens and tokens[0].lower() in {"python", "python3", "py"}:
            tokens[0] = _python_interpreter(launch, settings)
        elif tokens and tokens[0].endswith(".py"):
            tokens = [_python_interpreter(launch, settings)] + tokens
        elif tokens and Path(tokens[0]).name.lower() == "localaihub.exe":
            tokens = tokens[1:]
            tokens = [_python_interpreter(launch, settings)] + tokens
        if not tokens:
            raise DeployError("缺少启动命令")
        model_id = safe_model_dirname(record.get("model_id") or "model")
        log_path = paths.logs_dir / f"model-{model_id}-{port}.log"
        env = os.environ.copy()
        env["LAH_MODEL_PORT"] = str(port)
        if launch.get("weights_dir"):
            env["LAH_WEIGHTS_DIR"] = launch["weights_dir"]
            env["HF_HOME"] = str(Path(launch["weights_dir"]).parent / "hf_home")
        pid = pm.start_background(f"python-model-{model_id}-{port}", tokens, cwd=launch.get("repo_dir"), log_path=str(log_path), env=env)
        if not wait_until(lambda: http_ok(health_url, timeout=2), timeout=240.0, interval=1.2):
            raise DeployError(f"模型服务启动超时（{health_url}）")
        return {"status": "running", "endpoint": health_url, "detail": "模型服务已启动", "owned_pid": pid, "port": port}

    def stop_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        meta = record.get("metadata") or {}
        pid = meta.get("owned_pid") or record.get("pid")
        if pid:
            pm.stop_pid(int(pid))
        return {"status": "stopped", "detail": "模型服务已停止"}

    def uninstall_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        meta = record.get("metadata") or {}
        removed: list[str] = []
        for key in ("venv_dir",):
            if meta.get(key):
                shutil.rmtree(meta[key], ignore_errors=True)
                removed.append(str(meta[key]))
        if meta.get("model_dir"):
            shutil.rmtree(Path(meta["model_dir"]).parent, ignore_errors=True)
            removed.append(str(Path(meta["model_dir"]).parent))
        return {"detail": f"已清理虚拟环境与模型目录（{len(removed)} 处）"}

    def refresh_status(self, record: dict[str, Any]) -> str | None:
        endpoint = record.get("endpoint")
        if not endpoint:
            return None
        try:
            return "running" if http_ok(endpoint, timeout=1.5) else "stopped"
        except Exception:  # noqa: BLE001
            return "stopped"