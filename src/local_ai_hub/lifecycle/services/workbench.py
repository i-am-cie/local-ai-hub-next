"""In-app model workbench: text chat via Ollama, image generation via ComfyUI."""

from __future__ import annotations

import copy
import json
import secrets
import shutil
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.core.catalog import ModelCatalog
from local_ai_hub.lifecycle.core.store import ModelStore
from local_ai_hub.lifecycle.core.toolchain import find_comfyui_roots
from local_ai_hub.lifecycle.deploy.context import DeployError
from local_ai_hub.lifecycle.deploy.process_manager import ProcessManager
from local_ai_hub.lifecycle.deploy.runner import http_json, http_ok, http_request, port_in_use
from local_ai_hub.lifecycle.services.settings_service import SettingsService

WORKBENCH_TYPES = {
    "text": "chat",
    "image": "image",
    "video": "video",
    "3d": "3d",
}

# Runtimes that expose an OpenAI-compatible ``/v1/chat/completions`` endpoint
# (llama.cpp llama-server, LM Studio server, vLLM...).  They can be chatted with
# directly once they carry an endpoint.
OPENAI_COMPATIBLE_RUNTIMES = {"llamacpp", "llama.cpp", "lmstudio", "vllm", "openai-compatible", "openai_compatible"}


class WorkbenchError(DeployError):
    """User-facing workbench failure."""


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

    # ------------------------------------------------------------------ helpers
    def _outputs_dir(self) -> Path:
        directory = self.paths.outputs_dir / "workbench"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _workbench_cfg(self) -> dict[str, Any]:
        return self.settings.get().get("workbench") or {}

    @staticmethod
    def _coerce_port(value: Any) -> int:
        try:
            port = int(value)
        except (TypeError, ValueError):
            return 8188
        return port if 1024 <= port <= 65000 else 8188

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
    def _comfyui_workflow_files(root: Path | None) -> list[str]:
        if root is None:
            return []
        base = root / "user" / "default" / "workflows"
        if not base.is_dir():
            return []
        files: list[str] = []
        try:
            for path in base.rglob("*"):
                if path.is_file() and path.suffix.lower() in {".json", ".jsonc"}:
                    files.append(path.relative_to(base).as_posix())
        except OSError:
            return []
        return sorted(files)

    @staticmethod
    def _read_log_tail(path: Path, limit: int = 800) -> str:
        try:
            data = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return data.strip()[-limit:]

    def comfyui_status(self) -> dict[str, Any]:
        """Report local ComfyUI availability and detected comic workflow library."""

        cfg = self._workbench_cfg()
        port = self._coerce_port(cfg.get("comfyui_port", 8188))
        root, configured_dir = self._find_comfyui_root(cfg)
        endpoint = f"http://127.0.0.1:{port}"
        running = bool(http_ok(endpoint + "/system_stats", timeout=1.2))
        workflows = self._comfyui_workflow_files(root)
        workflows_dir = root / "user" / "default" / "workflows" if root else None
        python_exe = self._comfyui_python(root) if root else None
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
            "autostart": bool(cfg.get("comfyui_autostart", True)),
            "python": python_exe or "",
            "log_path": str(self.paths.logs_dir / f"comfyui-{port}.log"),
        }

    def enter_comfyui(self, wait_seconds: float | None = None) -> dict[str, Any]:
        """Start local ComfyUI when needed and return the URL for comic creation."""

        with self._comfyui_lock:
            status = self.comfyui_status()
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
            args = [
                python_exe,
                "-s",
                str(root / "main.py"),
                "--port",
                str(port),
                "--listen",
                "127.0.0.1",
                "--cache-none",
            ]
            if (root.parent / "python_embeded" / "python.exe").is_file():
                args.extend(["--windows-standalone-build", "--disable-auto-launch"])
            log_path = self.paths.logs_dir / f"comfyui-{port}.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            key = f"comfyui-{port}"
            pid = self._proc.start_background(key, args, cwd=str(root), log_path=str(log_path))
            timeout = float(wait_seconds) if wait_seconds is not None else 300.0
            deadline = time.monotonic() + max(0.2, timeout)
            while time.monotonic() < deadline:
                if http_ok(endpoint + "/system_stats", timeout=1.0):
                    result = dict(status)
                    result.update(
                        {
                            "running": True,
                            "started": True,
                            "pid": pid,
                            "endpoint": endpoint,
                            "url": endpoint,
                            "log_path": str(log_path),
                        }
                    )
                    return result
                if not self._proc.is_running(key):
                    tail = self._read_log_tail(log_path)
                    detail = f"\n最近日志：\n{tail}" if tail else ""
                    raise WorkbenchError(f"ComfyUI 启动失败，进程已提前退出。日志：{log_path}{detail}")
                time.sleep(0.5)
            raise WorkbenchError(f"ComfyUI 启动超时（{int(timeout)} 秒），请查看日志：{log_path}")

    def _catalog_workbench(self, model_id: str | None) -> dict[str, Any]:
        if not model_id:
            return {}
        try:
            model = self.catalog.require(model_id)
        except KeyError:
            return {}
        return model.get("workbench") or {}

    @staticmethod
    def _workbench_type(record: dict[str, Any]) -> str:
        meta = record.get("metadata") or {}
        if meta.get("workbench_type"):
            return str(meta["workbench_type"])
        category = record.get("category") or ""
        if category == "audio":
            return "audio"
        return WORKBENCH_TYPES.get(category, "chat")

    def support(self, record: dict[str, Any]) -> tuple[bool, str | None]:
        """Return (supported, reason_if_unsupported)."""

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
                return False, "该模型使用 OpenAI 兼容运行时（llama.cpp / LM Studio 等），但还没有服务地址：请先启动 llama-server 并重新扫描本机。"
            if runtime in {"gguf", "local-file", "huggingface"}:
                if endpoint:
                    return True, None
                return False, "该模型是本地权重文件：请先通过 Ollama / llama-server / LM Studio 等服务加载（或让本平台自动部署它），再在工作台对话。"
            return False, "当前运行时未提供文本对话接口。"
        if wtype == "image":
            if runtime == "comfyui":
                if meta.get("checkpoint_name"):
                    return True, None
                if meta.get("needs_workflow_template"):
                    return False, "该模型位于 diffusion_models/unet 目录，需要专门的 ComfyUI 工作流模板（高级模式）才能出图；位于 checkpoints 目录的模型可直接使用。"
                return False, "未找到 ComfyUI checkpoint 名称，无法提交默认文生图工作流。"
            return False, "图像工作台目前支持 ComfyUI 运行时接入的模型。"
        if wtype == "video":
            return False, "视频模型工作台（实验性）需要对应的 ComfyUI 视频工作流（如 Wan2 / AnimateDiff），当前版本已支持统一接入与启停管理，视频生成工作流将在后续版本开放。"
        if wtype == "3d":
            return False, "3D 模型工作台（实验性）需要模型专属推理脚本，当前版本已支持统一接入与部署管理，3D 生成界面将在后续版本开放。"
        if wtype == "audio":
            return False, "音频模型（ASR / TTS）请在原工具（如 CosyVoice、IndexTTS、faster-whisper）中使用。"
        return False, "未知的工作台类型。"

    def list_models(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for record in self.store.list_models():
            wtype = self._workbench_type(record)
            supported, reason = self.support(record)
            wb = self._catalog_workbench(record.get("model_id"))
            defaults = dict(wb.get("defaults") or {})
            items.append(
                {
                    "uid": record["uid"],
                    "name": record.get("name") or record.get("model_id"),
                    "model_id": record.get("model_id"),
                    "category": record.get("category"),
                    "source": record.get("source"),
                    "runtime": record.get("runtime"),
                    "runtime_model": record.get("runtime_model"),
                    "status": record.get("status"),
                    "endpoint": record.get("endpoint"),
                    "workbench_type": wtype,
                    "supported": supported,
                    "reason": reason,
                    "defaults": defaults,
                }
            )
        order = {"chat": 0, "image": 1, "video": 2, "3d": 3}
        items.sort(key=lambda m: (not m["supported"], order.get(m["workbench_type"], 9), m["name"] or ""))
        return items

    def history(self, limit: int = 30, model_uid: str | None = None) -> list[dict[str, Any]]:
        return self.store.list_generations(limit=max(1, min(int(limit), 200)), model_uid=model_uid)

    # ------------------------------------------------------------------- run
    def run(self, model_uid: str, payload: dict[str, Any]) -> dict[str, Any]:
        record = self.store.get_model(model_uid)
        if not record:
            raise KeyError(f"模型不存在：{model_uid}")
        wtype = str(payload.get("type") or self._workbench_type(record))
        supported, reason = self.support(record)
        if not supported:
            raise WorkbenchError(reason or "该模型暂不支持此工作台操作")
        prompt = str(payload.get("prompt") or "")
        try:
            if wtype == "chat":
                return self._run_chat(record, payload)
            if wtype == "image":
                return self._run_image(record, payload)
            raise WorkbenchError("不支持的工作台类型")
        except WorkbenchError as exc:
            try:
                self.store.add_generation(model_uid, wtype, prompt or "(messages)", self._safe_params(payload), "failed", error=str(exc))
            except Exception:  # noqa: BLE001
                pass
            raise

    @staticmethod
    def _safe_params(payload: dict[str, Any]) -> dict[str, Any]:
        keep = ("type", "temperature", "max_tokens", "system_prompt", "negative_prompt", "width", "height", "steps", "cfg", "seed", "sampler", "scheduler")
        return {k: payload[k] for k in keep if k in payload}

    # ------------------------------------------------------------------ chat
    def _run_chat(self, record: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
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
            system_prompt = payload.get("system_prompt") or defaults.get("system_prompt") or "你是一个运行在本地的中文 AI 助手。"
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
        if payload.get("top_p") is not None:
            try:
                options["top_p"] = max(0.0, min(1.0, float(payload["top_p"])))
            except (TypeError, ValueError):
                pass

        runtime = record.get("runtime")
        timeout = float(payload.get("timeout") or 180)
        if runtime in OPENAI_COMPATIBLE_RUNTIMES:
            try:
                result = openai_chat(
                    endpoint,
                    str(model_name or ""),
                    clean_messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    top_p=options.get("top_p"),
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
                raise WorkbenchError(f"调用本地文本模型失败：{exc}。请确认 Ollama 服务正在运行且模型已就绪（可在「模型库」中启动模型）。") from exc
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
        if payload.get("top_p") is not None:
            params["top_p"] = options.get("top_p")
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
        last_user = next((m["content"] for m in reversed(clean_messages) if m["role"] == "user"), prompt)
        gen = self.store.add_generation(record["uid"], "chat", last_user, params, "succeeded", output=output)
        return {"generation_id": gen["id"], "kind": "chat", "status": "succeeded", "text": content, "metrics": output["metrics"], "record": gen}

    # ----------------------------------------------------------------- image
    def _load_template(self, name: str) -> dict[str, Any]:
        path = self.paths.workflows_dir / name
        if not path.is_file():
            raise WorkbenchError(f"缺少工作流模板：{name}")
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise WorkbenchError(f"工作流模板无效：{name}（{exc}）") from exc

    def _run_image(self, record: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        meta = record.get("metadata") or {}
        checkpoint = meta.get("checkpoint_name") or record.get("runtime_model")
        if not checkpoint:
            raise WorkbenchError("未找到 ComfyUI checkpoint 名称")
        endpoint = (record.get("endpoint") or "http://127.0.0.1:8188").rstrip("/")
        defaults = self._catalog_workbench(record.get("model_id")).get("defaults") or {}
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
        sampler = str(payload.get("sampler") or "dpmpp_2m")
        scheduler = str(payload.get("scheduler") or "karras")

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

        if not http_ok(endpoint + "/system_stats", timeout=2.0):
            raise WorkbenchError("ComfyUI 服务未运行或不可访问（默认 127.0.0.1:8188）。请在「模型库」中启动对应模型或 ComfyUI 后重试。")
        try:
            queued = http_json(endpoint + "/prompt", method="POST", json_body={"prompt": graph, "client_id": uuid.uuid4().hex}, timeout=20.0)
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
        return {"generation_id": gen["id"], "kind": "image", "status": "succeeded", "images": output["images"], "params": params, "record": gen}