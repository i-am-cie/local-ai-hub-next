"""In-app model workbench: text chat via Ollama, image generation via ComfyUI."""

from __future__ import annotations

import copy
import json
import secrets
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.core.catalog import ModelCatalog
from local_ai_hub.lifecycle.core.store import ModelStore
from local_ai_hub.lifecycle.deploy.context import DeployError
from local_ai_hub.lifecycle.deploy.runner import http_json, http_ok, http_request
from local_ai_hub.lifecycle.services.settings_service import SettingsService

WORKBENCH_TYPES = {
    "text": "chat",
    "image": "image",
    "video": "video",
    "3d": "3d",
}


class WorkbenchError(DeployError):
    """User-facing workbench failure."""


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

    # ------------------------------------------------------------------ helpers
    def _outputs_dir(self) -> Path:
        directory = self.paths.outputs_dir / "workbench"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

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
        return WORKBENCH_TYPES.get(record.get("category") or "", "chat")

    def support(self, record: dict[str, Any]) -> tuple[bool, str | None]:
        """Return (supported, reason_if_unsupported)."""

        wtype = self._workbench_type(record)
        runtime = record.get("runtime")
        meta = record.get("metadata") or {}
        if wtype == "chat":
            if runtime == "ollama":
                return True, None
            if runtime in {"lmstudio", "gguf", "local-file", "huggingface"}:
                return False, "该模型是本地权重文件：请先通过 Ollama / LM Studio 等服务加载（或让本平台自动部署它），再在工作台对话。"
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

        body = {"model": model_name, "messages": clean_messages, "stream": False, "options": options}
        try:
            response = http_json(endpoint + "/api/chat", method="POST", json_body=body, timeout=float(payload.get("timeout") or 180))
        except Exception as exc:  # noqa: BLE001
            raise WorkbenchError(f"调用本地文本模型失败：{exc}。请确认 Ollama 服务正在运行且模型已就绪（可在「模型库」中启动模型）。") from exc
        message = response.get("message") or {}
        content = message.get("content") or response.get("response") or ""
        if not content:
            raise WorkbenchError("模型返回了空内容，请重试或调整参数")
        params = {
            "model": model_name,
            "endpoint": endpoint,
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