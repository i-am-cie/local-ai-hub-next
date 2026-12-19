"""Ollama runtime adapter: auto-install, serve, pull, verify, lifecycle."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from local_ai_hub.lifecycle.core.toolchain import find_comfyui_roots  # noqa: F401  (re-exported convenience for tests)
from local_ai_hub.lifecycle.deploy.adapters.base import RuntimeAdapter
from local_ai_hub.lifecycle.deploy.context import DeployContext, DeployError
from local_ai_hub.lifecycle.deploy.runner import (
    http_json,
    http_ok,
    run_command_checked,
    streaming_download,
    wait_until,
)

OLLAMA_DOWNLOAD_URL = "https://ollama.com/download/OllamaSetup.exe"
OLLAMA_API_TAGS = "/api/tags"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _normalize_model_name(name: str) -> str:
    name = (name or "").strip().lower()
    return name if ":" in name else f"{name}:latest"


class OllamaAdapter(RuntimeAdapter):
    id = "ollama"
    label = "Ollama"

    # ---------------------------------------------------------- helpers
    def _default_port(self, model: dict[str, Any]) -> int:
        spec = (model.get("deploy") or {}).get("ollama") or {}
        return int(spec.get("default_port") or 11434)

    def _endpoint(self, ctx_or_port: DeployContext | int) -> str:
        if isinstance(ctx_or_port, DeployContext):
            port = int(ctx_or_port.options.get("port") or self._default_port(ctx_or_port.model))
        else:
            port = int(ctx_or_port)
        return f"http://127.0.0.1:{port}"

    @staticmethod
    def find_exe() -> str | None:
        exe = shutil.which("ollama")
        if exe:
            return exe
        if os.name == "nt":
            for candidate in (
                Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe",
                Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Ollama" / "ollama.exe",
            ):
                if candidate.is_file():
                    return str(candidate)
        for candidate in (Path("/usr/local/bin/ollama"), Path("/usr/bin/ollama"), Path.home() / ".ollama" / "bin" / "ollama"):
            if candidate.is_file():
                return str(candidate)
        return None

    def _api_up(self, port: int) -> bool:
        return http_ok(f"http://127.0.0.1:{port}{OLLAMA_API_TAGS}", timeout=2.0)

    def _ensure_running(self, ctx: DeployContext, exe: str) -> tuple[int, bool]:
        """Ensure ``ollama serve`` is reachable. Returns (port, started_by_us)."""

        port = int(ctx.options.get("port") or self._default_port(ctx.model))
        if self._api_up(port):
            return port, False
        # Another Ollama instance may already listen on its default port.
        default_port = self._default_port(ctx.model)
        if port != default_port and self._api_up(default_port):
            return default_port, False
        env = os.environ.copy()
        env.setdefault("OLLAMA_HOST", f"127.0.0.1:{port}")
        log_path = ctx.paths.logs_dir / "ollama-serve.log"
        pid = ctx.pm.start_background("ollama-serve", [exe, "serve"], cwd=str(ctx.paths.work_dir), log_path=str(log_path), env=env)
        ctx.log(f"已启动 Ollama 服务（PID {pid}，端口 {port}）")
        ok = wait_until(lambda: self._api_up(port), timeout=45.0, interval=0.6, cancel_event=ctx.cancel_event)
        if not ok:
            raise DeployError(f"Ollama 服务启动超时，请查看日志：{log_path}")
        return port, True

    # ---------------------------------------------------------- install
    def _install(self, ctx: DeployContext) -> None:
        if os.name == "nt":
            winget = shutil.which("winget")
            if winget:
                ctx.log("尝试通过 winget 安装 Ollama…")
                rc, out, err = ctx.runner.run(
                    [
                        winget,
                        "install",
                        "-e",
                        "--id",
                        "Ollama.Ollama",
                        "--silent",
                        "--accept-package-agreements",
                        "--accept-source-agreements",
                    ],
                    timeout=900,
                    on_chunk=ctx.log_stream,
                    cancel_event=ctx.cancel_event,
                )
                ctx.flush_stream()
                if rc == 0 and self.find_exe():
                    ctx.log("winget 安装完成")
                    return
                ctx.log(f"winget 安装未成功（退出码 {rc}），改为下载官方安装包…")
            installer = ctx.paths.work_dir / "OllamaSetup.exe"
            if not installer.exists():
                streaming_download(
                    OLLAMA_DOWNLOAD_URL,
                    installer,
                    on_progress=lambda pct, msg: ctx.progress(5 + int(pct * 0.4), f"下载 Ollama 安装包 · {msg}"),
                    cancel_event=ctx.cancel_event,
                    log=ctx.log,
                )
            ctx.log("运行 Ollama 安装程序（静默安装）…")
            run_command_checked(
                ctx.runner,
                [str(installer), "/VERYSILENT", "/NORESTART", "/SUPPRESSMSGBOXES"],
                timeout=900,
                on_chunk=ctx.log_stream,
                cancel_event=ctx.cancel_event,
                error_prefix="Ollama 安装程序失败",
            )
            ctx.flush_stream()
        else:
            if not shutil.which("curl"):
                raise DeployError("未找到 curl，无法自动安装 Ollama，请访问 https://ollama.com/download 手动安装")
            run_command_checked(
                ctx.runner,
                ["sh", "-c", "curl -fsSL https://ollama.com/install.sh | sh"],
                timeout=900,
                on_chunk=ctx.log_stream,
                cancel_event=ctx.cancel_event,
                error_prefix="Ollama 安装脚本失败",
            )
            ctx.flush_stream()
        if not self.find_exe():
            raise DeployError("Ollama 安装后仍未找到 ollama 可执行文件，请手动安装后重试")

    # ------------------------------------------------------------ stages
    def stage_preflight(self, ctx: DeployContext) -> dict[str, Any]:
        spec = (ctx.model.get("deploy") or {}).get("ollama") or {}
        if not spec.get("pull"):
            raise DeployError("模型目录缺少 Ollama 拉取配置")
        need_gb = float(ctx.model.get("size_gb") or 0)
        usage = shutil.disk_usage(str(ctx.paths.data_dir))
        free_gb = usage.free / 1024**3
        if free_gb < need_gb * 1.1 + 1.0:
            raise DeployError(f"磁盘剩余 {free_gb:.1f} GB，不足以容纳模型（约 {need_gb} GB）及运行余量")
        ctx.log(f"目标模型：{ctx.model['name']}（{spec['pull']}，约 {need_gb} GB）")
        ctx.log(f"数据盘剩余空间：{free_gb:.1f} GB ✓")
        return {"detail": f"磁盘余量 {free_gb:.1f} GB，满足需求"}

    def stage_prepare_runtime(self, ctx: DeployContext) -> dict[str, Any]:
        exe = self.find_exe()
        if not exe:
            ctx.log("未检测到 Ollama，开始自动安装…")
            self._install(ctx)
            exe = self.find_exe()
            if not exe:
                raise DeployError("Ollama 安装失败：未找到可执行文件")
        ctx.stages_data["ollama_exe"] = exe
        port, started = self._ensure_running(ctx, exe)
        ctx.stages_data["ollama_port"] = port
        version = ""
        rc, out, err = ctx.runner.run([exe, "--version"], timeout=8)
        if rc == 0 and out.strip():
            version = out.strip().splitlines()[0]
            ctx.log(version)
        detail = f"Ollama 就绪（{version or '版本未知'}）· {self._endpoint(port)}"
        if started:
            detail = "已自动安装/启动 " + detail
        return {"detail": detail}

    def stage_download(self, ctx: DeployContext) -> dict[str, Any]:
        spec = (ctx.model.get("deploy") or {}).get("ollama") or {}
        model_ref = spec.get("pull") or spec["model"]
        exe = ctx.stages_data.get("ollama_exe") or self.find_exe()
        if not exe:
            raise DeployError("Ollama 可执行文件不可用")
        ctx.log(f"开始拉取模型：{model_ref}")
        last = {"pct": -1}

        def on_chunk(text: str) -> None:
            ctx.log_stream(text)
            matches = re.findall(r"(\d{1,3})%", text)
            if matches:
                pct = int(matches[-1])
                overall = 8 + int(min(pct, 100) * 0.85)
                if overall != last["pct"]:
                    last["pct"] = overall
                    ctx.progress(overall, f"下载模型 {model_ref} · {pct}%")

        rc, out, err = ctx.runner.run(
            [exe, "pull", model_ref],
            timeout=6 * 3600,
            on_chunk=on_chunk,
            cancel_event=ctx.cancel_event,
        )
        ctx.flush_stream()
        if rc != 0:
            raise DeployError(f"Ollama 拉取模型失败（退出码 {rc}）：{(out or err)[-300:]}")
        ctx.stages_data["ollama_model_ref"] = model_ref
        return {"detail": f"已拉取 {model_ref}"}

    def stage_configure(self, ctx: DeployContext) -> dict[str, Any]:
        manifest_dir = ctx.paths.work_dir / ctx.deployment_id
        manifest_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "deployment_id": ctx.deployment_id,
            "model_id": ctx.model["id"],
            "runtime": "ollama",
            "runtime_model": ctx.stages_data.get("ollama_model_ref"),
            "endpoint": self._endpoint(int(ctx.stages_data.get("ollama_port") or self._default_port(ctx.model))),
            "context_length": ((ctx.model.get("deploy") or {}).get("ollama") or {}).get("context_length"),
        }
        (manifest_dir / "model_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"detail": "已写入部署清单 model_manifest.json"}

    def stage_install_deps(self, ctx: DeployContext) -> dict[str, Any]:
        return {"skipped": True, "detail": "Ollama 运行时已内置推理依赖，无需额外安装"}

    def stage_start_service(self, ctx: DeployContext) -> dict[str, Any]:
        port = int(ctx.stages_data.get("ollama_port") or self._default_port(ctx.model))
        if not self._api_up(port):
            exe = ctx.stages_data.get("ollama_exe") or self.find_exe()
            if not exe:
                raise DeployError("Ollama 可执行文件不可用")
            port, _ = self._ensure_running(ctx, exe)
        ctx.result["endpoint"] = self._endpoint(port)
        ctx.result["port"] = port
        return {"detail": f"Ollama API 服务在线：{self._endpoint(port)}"}

    def stage_verify(self, ctx: DeployContext) -> dict[str, Any]:
        port = int(ctx.result.get("port") or ctx.stages_data.get("ollama_port") or self._default_port(ctx.model))
        endpoint = ctx.result.get("endpoint") or self._endpoint(port)
        model_ref = ctx.stages_data.get("ollama_model_ref") or ((ctx.model.get("deploy") or {}).get("ollama") or {}).get("model")
        try:
            data = http_json(f"{endpoint}{OLLAMA_API_TAGS}", timeout=8)
        except Exception as exc:  # noqa: BLE001
            raise DeployError(f"无法访问 Ollama API：{exc}") from exc
        names = {_normalize_model_name(m.get("name") or m.get("model") or "") for m in (data or {}).get("models", [])}
        if _normalize_model_name(model_ref) not in names:
            # Some builds list models lazily; double-check via /api/show.
            try:
                status, _ = http_json_status(f"{endpoint}/api/show", {"model": model_ref})
            except Exception:  # noqa: BLE001
                status = 500
            if status >= 400:
                raise DeployError(f"模型 {model_ref} 未出现在 Ollama 模型列表中，验证失败")
        ctx.result["runtime_model"] = model_ref
        ctx.result["endpoint"] = endpoint
        ctx.result["port"] = port
        return {"detail": f"验证通过：{model_ref} 已可由 {endpoint} 调用"}

    # --------------------------------------------------------- lifecycle
    def start_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        endpoint = record.get("endpoint") or "http://127.0.0.1:11434"
        exe = self.find_exe()
        if not exe:
            raise DeployError("未找到 Ollama 可执行文件")
        port = int(record.get("port") or 11434)
        if not self._api_up(port):
            env = os.environ.copy()
            env.setdefault("OLLAMA_HOST", f"127.0.0.1:{port}")
            pm.start_background("ollama-serve", [exe, "serve"], cwd=str(paths.work_dir), log_path=str(paths.logs_dir / "ollama-serve.log"), env=env)
            if not wait_until(lambda: self._api_up(port), timeout=45.0, interval=0.6):
                raise DeployError("Ollama 服务启动超时")
        model_ref = record.get("runtime_model") or ""
        try:
            http_json(f"{endpoint}/api/generate", method="POST", json_body={"model": model_ref, "prompt": "", "keep_alive": "10m", "stream": False}, timeout=120)
        except Exception:  # noqa: BLE001 - warming is best-effort; the model may not support empty prompt
            pass
        return {"status": "running", "endpoint": endpoint, "detail": "Ollama 服务在线，模型已加载"}

    def stop_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        endpoint = record.get("endpoint") or "http://127.0.0.1:11434"
        model_ref = record.get("runtime_model") or ""
        try:
            http_json(f"{endpoint}/api/generate", method="POST", json_body={"model": model_ref, "keep_alive": 0, "stream": False}, timeout=15)
        except Exception:  # noqa: BLE001
            pass
        return {"status": "stopped", "detail": "已从显存中卸载模型（Ollama 服务保持在线）"}

    def uninstall_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        exe = self.find_exe()
        model_ref = record.get("runtime_model") or ""
        if exe and model_ref:
            try:
                proc = subprocess.run(
                    [exe, "rm", model_ref],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=60,
                    creationflags=CREATE_NO_WINDOW,
                )
                if proc.returncode != 0:
                    tail = (proc.stderr or proc.stdout or "").strip()[-200:]
                    return {"detail": f"已删除平台记录；Ollama 删除模型返回 {proc.returncode}：{tail}"}
            except Exception as exc:  # noqa: BLE001
                return {"detail": f"已删除平台记录；Ollama 删除模型时出错：{exc}"}
        return {"detail": f"已从 Ollama 移除 {model_ref}"}

    def refresh_status(self, record: dict[str, Any]) -> str | None:
        endpoint = record.get("endpoint")
        if not endpoint:
            return None
        try:
            ok = http_ok(f"{endpoint}{OLLAMA_API_TAGS}", timeout=1.5)
        except Exception:  # noqa: BLE001
            ok = False
        model_ref = record.get("runtime_model") or ""
        if not ok:
            return "stopped"
        try:
            data = http_json(f"{endpoint}{OLLAMA_API_TAGS}", timeout=3)
            names = {_normalize_model_name(m.get("name") or "") for m in (data or {}).get("models", [])}
            return "running" if _normalize_model_name(model_ref) in names else "error"
        except Exception:  # noqa: BLE001
            return None


def http_json_status(url: str, body: Any) -> tuple[int, bytes]:
    from local_ai_hub.lifecycle.deploy.runner import http_request

    return http_request(url, method="POST", json_body=body, timeout=6)