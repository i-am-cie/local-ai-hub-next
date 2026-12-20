"""Natural-language control of the platform using a local text model (Ollama or an OpenAI-compatible llama-server)."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from local_ai_hub.lifecycle.deploy.context import DeployError
from local_ai_hub.lifecycle.deploy.runner import http_json
from local_ai_hub.lifecycle.services.tools import ToolError, ToolRegistry
from local_ai_hub.lifecycle.services.workbench import OPENAI_COMPATIBLE_RUNTIMES, openai_chat


class AssistantError(DeployError):
    """User-facing assistant failure."""


class AssistantDisabled(AssistantError):
    """Raised when nl_control is turned off."""


class AssistantService:
    def __init__(self, container: Any):
        self.c = container

    def _registry(self) -> ToolRegistry:
        if self.c.tools is None:
            self.c.tools = ToolRegistry(self.c)
        return self.c.tools

    def _chat_models(self) -> list[dict[str, Any]]:
        return [m for m in self.c.workbench.list_models() if m.get("workbench_type") == "chat" and m.get("supported")]

    def resolve_model(self) -> dict[str, Any]:
        assistant_cfg = (self.c.settings.get().get("assistant") or {})
        configured = (assistant_cfg.get("model_uid") or "").strip()
        models = self._chat_models()
        if configured:
            match = next((m for m in models if m["uid"] == configured), None)
            if match:
                return match
            raise AssistantError(f"设置的助手模型 {configured} 当前不可用（未部署、未接入或没有可用的文本对话端点），请重新部署或在设置中更换。")
        running = [m for m in models if m.get("status") == "running"]
        if running:
            return running[0]
        if models:
            return models[0]
        raise AssistantError("尚未检测到可用的本地文本模型。请先在「模型广场」一键部署一个文本模型（如 Qwen3 0.6B / Qwen3 8B）。")

    def status(self) -> dict[str, Any]:
        assistant_cfg = self.c.settings.get().get("assistant") or {}
        enabled = bool(self.c.settings.effective_features().get("nl_control", True))
        model = None
        error = None
        try:
            info = self.resolve_model()
            model = {"uid": info["uid"], "name": info["name"], "status": info["status"], "runtime_model": info.get("runtime_model")}
        except AssistantError as exc:
            error = str(exc)
        return {
            "enabled": enabled,
            "model": model,
            "error": error,
            "available": [
                {"uid": m["uid"], "name": m["name"], "status": m["status"]} for m in self._chat_models()
            ],
            "config": {
                "model_uid": assistant_cfg.get("model_uid") or "",
                "temperature": assistant_cfg.get("temperature", 0.1),
                "max_steps": assistant_cfg.get("max_steps", 4),
                "timeout_seconds": assistant_cfg.get("timeout_seconds", 120),
            },
            "tools_count": len(self._registry().list_tools()),
        }

    # ------------------------------------------------------------- prompting
    def _system_prompt(self, tools: list[dict[str, Any]]) -> str:
        lines = [
            "你是 Local AI Hub（本地 AI 模型自动部署与全生命周期管理平台）的本地智能管家。",
            "你可以调用平台工具来完成用户的请求：检查硬件、生成部署方案、部署/启停/卸载/取消部署模型、扫描接入第三方模型、运行工作台（文本对话/图像生成）、修改设置。",
            "",
            "可用工具：",
        ]
        for tool in tools:
            props = tool["inputSchema"].get("properties") or {}
            required = tool["inputSchema"].get("required") or []
            params = ", ".join(
                f"{k}{'*' if k in required else ''}:{v.get('type', 'any')}" for k, v in props.items()
            )
            lines.append(f"- {tool['name']}({params})：{tool['description']}")
        external_names = [t["name"] for t in tools if t.get("external")]
        lines.extend(
            [
                "",
                "外部 MCP 工具（上游工具桥接）：名称以 ext__ 开头、形如 ext__<服务器>__<工具> 的工具来自已登记的外部 MCP 服务器，"
                "调用后会真实执行外部应用（例如 ext__blender__* 会控制本机 Blender：get_scene_info 查看场景、execute_blender_code 执行 bpy 代码、look 截图）。"
                "这些工具把 arguments 原样传给外部工具，请严格按其参数说明填写。"
                "（当前已暴露的外部工具数：%d）" % len(external_names),
                "若当前没有外部工具或需要刷新：先用 list_external_mcp_servers 查看登记情况，用 discover_external_mcp_servers 发现本机 blender-mcp 并探测，"
                "或用 probe_external_mcp_server 重新探测；探测成功后对应 ext__ 工具会在下一步变得可调用。",
                "",
                "规则：",
                "1. 当需要查询实时状态或执行操作时，只输出一行 JSON，格式为 {\"tool\":\"工具名\",\"arguments\":{...}}，不要输出任何其他文字或代码块。",
                "2. 工具执行结果会以「工具结果：」消息返回给你；根据结果决定下一步或直接回答。",
                "3. 信息足够后，用简洁的中文直接回答用户，不要再输出 JSON。",
                "4. 只有用户明确要求时才执行写操作（部署、取消部署、启动、停止、重启、卸载、修改设置）。",
                "5. 优先级：不存在的工具或参数不要调用；不确定时先用只读工具查询。",
                "6. 部署是异步任务：调用 deploy_model 后用 get_deployment 查询进度并告知用户。",
                "7. 外部应用操作（如 Blender 建模/查看场景）属于写操作：只有用户明确要求时才调用 ext__ 工具里的修改类工具；只读查看（如 get_scene_info）可直接调用。"
                "调用 ext__blender__* 前若未探测过，先 probe_external_mcp_server。",
            ]
        )
        return "\n".join(lines)

    @staticmethod
    def _parse_tool_call(text: str) -> tuple[str, dict[str, Any]] | None:
        if not text:
            return None
        stripped = text.strip()
        candidates: list[str] = []
        fenced = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", stripped)
        fenced = re.sub(r"\s*```$", "", fenced).strip()
        candidates.append(fenced)
        match = re.search(r"\{.*\}", fenced, re.S)
        if match and match.group(0) not in candidates:
            candidates.append(match.group(0))
        for cand in candidates:
            try:
                obj = json.loads(cand)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(obj, dict) and isinstance(obj.get("tool"), str):
                args = obj.get("arguments", obj.get("args", {}))
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {}
                return obj["tool"], args if isinstance(args, dict) else {}
        return None

    # ------------------------------------------------------------------ chat
    def chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.c.settings.effective_features().get("nl_control", True):
            raise AssistantDisabled("自然语言管控已在设置中关闭（nl_control），请切换到复杂模式并开启该功能开关。")
        started = time.monotonic()
        model = self.resolve_model()
        endpoint = (model.get("endpoint") or "http://127.0.0.1:11434").rstrip("/")
        runtime_model = model.get("runtime_model") or model.get("model_id")
        cfg = self.c.settings.get().get("assistant") or {}
        temperature = float(cfg.get("temperature", 0.1))
        max_steps = int(cfg.get("max_steps", 4))
        timeout = float(cfg.get("timeout_seconds", 120))
        registry = self._registry()
        tools = registry.list_tools()

        system_prompt = self._system_prompt(tools)
        conversation: list[dict[str, str]] = []
        raw_messages = payload.get("messages")
        prompt = str(payload.get("prompt") or "").strip()
        if isinstance(raw_messages, list) and raw_messages:
            for msg in raw_messages:
                if not isinstance(msg, dict):
                    continue
                role = str(msg.get("role") or "user")
                content = str(msg.get("content") or "").strip()
                if not content:
                    continue
                if role == "system":
                    system_prompt += "\n\n用户附加要求：" + content
                elif role in {"user", "assistant"}:
                    conversation.append({"role": role, "content": content})
        elif prompt:
            conversation.append({"role": "user", "content": prompt})
        if payload.get("system_prompt"):
            system_prompt += "\n\n用户附加要求：" + str(payload["system_prompt"])
        if not conversation or not any(m["role"] == "user" for m in conversation):
            raise AssistantError("请输入要交给智能管家处理的指令")
        conversation.insert(0, {"role": "system", "content": system_prompt})

        steps: list[dict[str, Any]] = []
        for step in range(max_steps + 1):
            force_answer = step >= max_steps
            if force_answer:
                conversation.append(
                    {
                        "role": "user",
                        "content": "（系统提示：工具调用次数已达上限。请基于以上所有信息，直接用简洁中文回答用户，不要再输出 JSON 工具调用。）",
                    }
                )
            use_openai = model.get("runtime") in OPENAI_COMPATIBLE_RUNTIMES
            if use_openai:
                try:
                    reply = openai_chat(
                        endpoint,
                        str(runtime_model or ""),
                        conversation,
                        temperature=temperature,
                        max_tokens=1024,
                        timeout=timeout,
                    )
                except Exception as exc:  # noqa: BLE001
                    raise AssistantError(
                        f"本地文本模型调用失败：{exc}。请确认模型 {runtime_model} 已由 llama-server / LM Studio 等服务加载（{endpoint}），可重新「本机扫描」刷新。"
                    ) from exc
                content = str(reply.get("content") or "").strip()
            else:
                body = {
                    "model": runtime_model,
                    "messages": conversation,
                    "stream": False,
                    "options": {"temperature": temperature, "num_predict": 1024},
                }
                try:
                    response = http_json(endpoint + "/api/chat", method="POST", json_body=body, timeout=timeout)
                except Exception as exc:  # noqa: BLE001
                    raise AssistantError(
                        f"本地文本模型调用失败：{exc}。请确认模型 {runtime_model} 已部署并且 Ollama 服务正在运行（可在「模型库」中启动）。"
                    ) from exc
                content = str((response.get("message") or {}).get("content") or response.get("response") or "").strip()
            if not content:
                raise AssistantError("本地文本模型返回了空内容，请重试。")

            parsed = self._parse_tool_call(content) if not force_answer else None
            if parsed is None:
                return {
                    "reply": content,
                    "model_uid": model["uid"],
                    "model_name": model["name"],
                    "steps": steps,
                    "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
                }

            tool_name, arguments = parsed
            step_info: dict[str, Any] = {"type": "tool", "tool": tool_name, "arguments": arguments}
            try:
                result = registry.execute(tool_name, arguments, allow_write=True)
                step_info["ok"] = True
            except ToolError as exc:
                result = str(exc)
                step_info["ok"] = False
            preview = json.dumps(result, ensure_ascii=False, default=str)
            step_info["result_preview"] = preview[:800]
            steps.append(step_info)
            conversation.append({"role": "assistant", "content": content})
            conversation.append({"role": "user", "content": f"工具结果（{tool_name}）：{preview[:5000]}"})

        raise AssistantError("助手未能生成最终回复，请重试或降低任务复杂度。")