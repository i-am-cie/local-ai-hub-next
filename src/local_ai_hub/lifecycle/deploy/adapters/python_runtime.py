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
import threading
import time
from pathlib import Path
from typing import Any

from local_ai_hub.lifecycle.core.catalog import PythonConstraints, check_python_compatible, python_constraints
from local_ai_hub.lifecycle.core.toolchain import resolve_custom_hf_endpoint
from local_ai_hub.lifecycle.deploy.adapters.base import RuntimeAdapter
from local_ai_hub.lifecycle.deploy.context import DeployCancelled, DeployContext, DeployError, safe_model_dirname
from local_ai_hub.lifecycle.deploy.envpython import (
    discover_python_candidates,
    find_compatible_python,
)
from local_ai_hub.lifecycle.deploy.runner import (
    DOWNLOAD_PROGRESS_WINDOW,
    HF_OFFICIAL_ENDPOINT,
    find_free_port,
    format_speed,
    hf_endpoint_candidates,
    hf_endpoint_from_settings,
    http_ok,
    port_in_use,
    run_command_checked,
)

# pip network defaults: bounded timeout + bounded retries so a stalled install
# surfaces a diagnosable error instead of hanging the deployment.
PIP_TIMEOUT_SECONDS = 120
PIP_RETRIES = 3

#: Prefix for progress lines emitted by the per-file tqdm wrapper in the child
#: download script: ``LAH_PROGRESS <downloaded_bytes> <total_bytes>``.
_HF_PROGRESS_PREFIX = "LAH_PROGRESS"


def _parse_hf_progress_line(line: str) -> tuple[int | None, int | None]:
    """Parse a ``LAH_PROGRESS <downloaded> <total>`` child progress line.

    Returns ``(None, None)`` for any other line so non-progress output keeps
    flowing into the deployment log unchanged.
    """

    parts = (line or "").strip().split()
    if len(parts) < 3 or parts[0] != _HF_PROGRESS_PREFIX:
        return None, None
    try:
        downloaded = int(parts[1])
        total = int(parts[2])
    except ValueError:
        return None, None
    return downloaded, (total if total > 0 else None)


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


def _pip_index_url(settings: dict[str, Any] | None) -> str | None:
    """Read an optional pip mirror/index URL from settings (defensive lookup).

    ``settings_service`` has no dedicated pip mirror field yet; when one is
    added under ``deploy`` or top level it will be picked up automatically.
    """

    settings = settings or {}
    deploy = settings.get("deploy") or {}
    for container in (deploy, settings):
        for key in ("pip_index_url", "pypi_index_url", "pip_mirror", "index_url"):
            value = str(container.get(key) or "").strip()
            if value:
                return value
    return None


def _pip_base_args(settings: dict[str, Any] | None) -> list[str]:
    args: list[str] = [
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--retries",
        str(PIP_RETRIES),
        "--timeout",
        str(PIP_TIMEOUT_SECONDS),
    ]
    index_url = _pip_index_url(settings)
    if index_url:
        args.extend(["--index-url", index_url])
    return args


def _constraint_label(constraints: PythonConstraints) -> str:
    """Human-readable required Python version range for error messages."""

    if constraints.supported_pythons:
        return "Python " + " / ".join(f"{v[0]}.{v[1]}" for v in constraints.supported_pythons)
    parts: list[str] = []
    if constraints.min_version:
        parts.append(f"≥ {constraints.min_version[0]}.{constraints.min_version[1]}")
    if constraints.max_version:
        parts.append(f"≤ {constraints.max_version[0]}.{constraints.max_version[1]}")
    return "Python " + " ".join(parts) if parts else "Python 3.11+"


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _read_log_tail(log_path: str | Path, max_lines: int = 8) -> str:
    """Return the last non-empty log lines for inclusion in a readable error."""

    try:
        lines = [ln.strip() for ln in Path(log_path).read_text(encoding="utf-8", errors="replace").splitlines()]
    except OSError:
        return ""
    lines = [ln for ln in lines if ln]
    return " | ".join(lines[-max_lines:])[:400]


def _wait_health_or_exit(
    pm: Any,
    key: str,
    health_url: str,
    log_path: Path,
    *,
    timeout: float = 240.0,
    interval: float = 1.2,
    cancel_event: threading.Event | None = None,
) -> bool:
    """Poll the health endpoint; abort fast when the owned process already exited.

    A research model that dies on import (e.g. a missing upstream requirement)
    must not hold the deployment open until the full health-check timeout.
    """

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            raise DeployCancelled("部署已被用户取消")
        if http_ok(health_url, timeout=2):
            return True
        if not pm.is_running(key):
            tail = _read_log_tail(log_path)
            raise DeployError(
                f"模型服务进程已退出，未能通过健康检查（{health_url}）。日志末尾：{tail or '（日志为空）'}"
            )
        time.sleep(interval)
    raise DeployError(f"模型服务启动超时（{health_url}），请查看日志：{log_path}")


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
        if spec.get("deployable") is False:
            raise DeployError(
                "该模型仅提供 Notebook 示例/无可常驻服务入口，暂不支持一键部署；可在仓库内按上游说明手动运行示例"
            )
        if not shutil.which("git"):
            raise DeployError("需要 git 命令来拉取模型仓库，请先安装 Git")

        constraints = python_constraints(ctx.model)
        candidates = list(discover_python_candidates(ctx.settings))
        if not candidates:
            raise DeployError(
                f"未找到可用的 Python 解释器。本模型要求 {_constraint_label(constraints)}。"
                "请安装对应 Python，或设置环境变量 LAH_PYTHON、在应用设置中选择 Python 路径；"
                "LocalAIHub.exe 本身不能作为 Python 运行环境。"
            )
        compatible = [c for c in candidates if check_python_compatible(c.version, constraints)[0]]
        if not compatible:
            detected = "；".join(f"{c.label}（{c.exe}）" for c in candidates)
            raise DeployError(
                f"检测到 Python 解释器：{detected}；但没有满足本模型要求（{_constraint_label(constraints)}）的版本。"
                "请安装符合版本要求的 Python，或设置 LAH_PYTHON / 在应用设置中选择 Python 路径。"
            )
        chosen = compatible[0]
        ctx.stages_data["base_python"] = chosen.exe
        if constraints.compat_status == "restricted":
            ctx.log(f"兼容提示：{constraints.compat_note or '该模型为受限兼容，部署可能失败'}")
        ctx.log(f"使用 Python 解释器：{chosen.label}（{chosen.exe}）")

        need_gb = float(ctx.model.get("size_gb") or 0)
        usage = shutil.disk_usage(str(ctx.paths.data_dir))
        free_gb = usage.free / 1024**3
        if free_gb < need_gb * 1.5 + 2.0:
            raise DeployError(f"磁盘剩余 {free_gb:.1f} GB，不足以容纳模型（约 {need_gb} GB）与虚拟环境依赖")
        ctx.log(f"目标模型：{ctx.model['name']} · Python 独立环境 · 预计占用 {need_gb} GB")
        ctx.log(f"可用空间 {free_gb:.1f} GB ✓")
        return {"detail": f"磁盘余量 {free_gb:.1f} GB，满足需求；解释器 {chosen.label}"}

    def stage_prepare_runtime(self, ctx: DeployContext) -> dict[str, Any]:
        venv_dir = self._venv_dir(ctx)
        venv_py = self._venv_py(ctx)
        constraints = python_constraints(ctx.model)
        base_python = ctx.stages_data.get("base_python")
        if not base_python:
            try:
                candidate = find_compatible_python(
                    ctx.settings,
                    min_version=constraints.min_version,
                    max_version=constraints.max_version,
                    supported_pythons=list(constraints.supported_pythons),
                )
                base_python = candidate.exe
            except RuntimeError as exc:
                raise DeployError(str(exc)) from exc
        ctx.stages_data["base_python"] = base_python
        if not venv_py.is_file():
            ctx.log(f"创建独立虚拟环境：{venv_dir}")
            try:
                run_command_checked(
                    ctx.runner,
                    [base_python, "-m", "venv", str(venv_dir)],
                    timeout=300,
                    on_chunk=ctx.log_stream,
                    cancel_event=ctx.cancel_event,
                    error_prefix="创建 Python 虚拟环境失败",
                )
            except OSError as exc:
                raise DeployError(
                    f"创建虚拟环境失败（系统错误：{exc}）。请检查目录权限、路径是否含中文/空格、磁盘空间是否充足后重试。"
                ) from exc
            ctx.flush_stream()
        if not venv_py.is_file():
            raise DeployError(f"虚拟环境创建后未找到解释器：{venv_py}")
        ctx.log("确保 huggingface_hub 可用于下载权重…")
        run_command_checked(
            ctx.runner,
            [str(venv_py), *_pip_base_args(ctx.settings), "huggingface_hub"],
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
            if repo_dir.exists():
                # A previous clone was interrupted: the directory is left behind
                # without a .git metadata. Cloning into it would fail, so drop
                # the partial tree (this model's own work dir) and retry cleanly.
                ctx.log("上次克隆中断，清理残缺仓库目录后重试…")
                shutil.rmtree(repo_dir, ignore_errors=True)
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
            # The child venv runs snapshot_download in a subprocess. A reporting
            # tqdm subclass emits ``LAH_PROGRESS <downloaded> <total>`` lines that
            # the parent parses for bytes / percentage / live speed; ordinary
            # output still streams straight into the deployment log.
            script = (
                "import sys, json\n"
                "from tqdm import tqdm as _BaseTqdm\n"
                "PREFIX = 'LAH_PROGRESS'\n"
                "class _ReportingTqdm(_BaseTqdm):\n"
                "    def __init__(self, *args, **kwargs):\n"
                "        super().__init__(*args, **kwargs)\n"
                "        self._emit()\n"
                "    def update(self, n=1):\n"
                "        super().update(n)\n"
                "        self._emit()\n"
                "    def _emit(self):\n"
                "        print(PREFIX, int(self.n or 0), int(self.total or 0), flush=True)\n"
                "try:\n"
                "    import huggingface_hub.file_download as _fd\n"
                "    _fd.tqdm = _ReportingTqdm\n"
                "except Exception:\n"
                "    pass\n"
                "from huggingface_hub import snapshot_download\n"
                "repo, dest = sys.argv[1], sys.argv[2]\n"
                "patterns = json.loads(sys.argv[3])\n"
                "snapshot_download(repo_id=repo, local_dir=dest, allow_patterns=patterns)\n"
                "print('WEIGHTS_OK')\n"
            )
            script_path = model_dir / "download_weights.py"
            script_path.write_text(script, encoding="utf-8")
            venv_py = ctx.stages_data.get("venv_py") or str(self._venv_py(ctx))
            custom_endpoint = resolve_custom_hf_endpoint(ctx.settings)
            if custom_endpoint:
                endpoints = [custom_endpoint, HF_OFFICIAL_ENDPOINT]
            else:
                endpoints = hf_endpoint_candidates(hf_endpoint_from_settings(ctx.settings))

            speed_state = {"start": time.monotonic(), "base": 0, "speed": 0.0}

            def _report_weights(downloaded: int, total: int | None) -> None:
                now = time.monotonic()
                elapsed = now - speed_state["start"]
                delta = downloaded - speed_state["base"]
                if elapsed > 0:
                    speed_state["speed"] = max(0.0, delta) / elapsed
                if elapsed >= DOWNLOAD_PROGRESS_WINDOW or speed_state["base"] == 0:
                    speed_state["start"] = now
                    speed_state["base"] = downloaded
                pct = min(99, int(downloaded * 100 / total)) if total else 0
                dl_mb = downloaded / 1024**2
                if total:
                    msg = f"下载权重 {dl_mb:.1f}/{total / 1024**2:.1f} MB · {format_speed(speed_state['speed'])}"
                else:
                    msg = f"下载权重 {dl_mb:.1f} MB · {format_speed(speed_state['speed'])}"
                ctx.progress(8 + int(pct * 0.84), msg)

            def on_chunk(text: str) -> None:
                for raw in text.replace("\r", "\n").split("\n"):
                    line = raw.strip()
                    if not line:
                        continue
                    downloaded, total = _parse_hf_progress_line(line)
                    if downloaded is not None:
                        _report_weights(downloaded, total)
                    else:
                        ctx.log_stream(raw + "\n")

            last_error = ""
            for endpoint_index, endpoint in enumerate(endpoints):
                env = dict(os.environ)
                env["HF_ENDPOINT"] = endpoint
                ctx.log(f"使用 Hugging Face 下载源：{endpoint}")
                rc, out, err = ctx.runner.run(
                    [venv_py, str(script_path), str(weights_repo), str(weights_dir), json.dumps(allow)],
                    timeout=12 * 3600,
                    env=env,
                    on_chunk=on_chunk,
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
        extra_packages = [str(p).strip() for p in (spec.get("extra_packages") or []) if str(p).strip()]
        constraints = python_constraints(ctx.model)
        installed: list[str] = []
        try:
            if req_file.is_file():
                ctx.log(f"安装模型依赖：{req_file}")
                run_command_checked(
                    ctx.runner,
                    [venv_py, *_pip_base_args(ctx.settings), "-r", str(req_file)],
                    timeout=3 * 3600,
                    on_chunk=ctx.log_stream,
                    cancel_event=ctx.cancel_event,
                    error_prefix="安装模型 Python 依赖失败",
                    log=ctx.log,
                )
                ctx.flush_stream()
                installed.append(str(req_file))
            if extra_packages:
                # Catalog-level mandatory packages: upstream requirements.txt may
                # leave imports commented out (e.g. scikit-image for Hunyuan3D 2).
                ctx.log(f"安装目录补充依赖：{', '.join(extra_packages)}")
                run_command_checked(
                    ctx.runner,
                    [venv_py, *_pip_base_args(ctx.settings), *extra_packages],
                    timeout=1800,
                    on_chunk=ctx.log_stream,
                    cancel_event=ctx.cancel_event,
                    error_prefix="安装补充 Python 依赖失败",
                    log=ctx.log,
                )
                ctx.flush_stream()
                installed.extend(extra_packages)
        except DeployError as exc:
            if constraints.compat_note:
                raise DeployError(f"{exc}（兼容提示：{constraints.compat_note}）") from exc
            raise
        if not installed:
            return {"skipped": True, "detail": f"仓库未提供 {req_name}，且无目录补充依赖，跳过依赖安装"}
        return {"detail": f"Python 依赖安装完成（{len(installed)} 项）"}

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
        key = f"python-model-{model_id}-{port}"
        log_path = ctx.paths.logs_dir / f"model-{model_id}-{port}.log"
        pid = ctx.pm.start_background(key, tokens, cwd=launch.get("repo_dir"), log_path=str(log_path), env=env)
        ctx.log(f"已启动模型服务（PID {pid}，端口 {port}，日志 {log_path}）")
        health_url = self._endpoint(port, launch.get("health_path") or "/")
        _wait_health_or_exit(
            ctx.pm, key, health_url, log_path, timeout=240.0, interval=1.2, cancel_event=ctx.cancel_event
        )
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
        model_dir = meta.get("model_dir") or str(
            paths.work_dir / "python-models" / safe_model_dirname(record.get("model_id") or "")
        )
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
        key = f"python-model-{model_id}-{port}"
        log_path = paths.logs_dir / f"model-{model_id}-{port}.log"
        env = os.environ.copy()
        env["LAH_MODEL_PORT"] = str(port)
        if launch.get("weights_dir"):
            env["LAH_WEIGHTS_DIR"] = launch["weights_dir"]
            env["HF_HOME"] = str(Path(launch["weights_dir"]).parent / "hf_home")
        pid = pm.start_background(key, tokens, cwd=launch.get("repo_dir"), log_path=str(log_path), env=env)
        _wait_health_or_exit(pm, key, health_url, log_path, timeout=240.0, interval=1.2)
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
