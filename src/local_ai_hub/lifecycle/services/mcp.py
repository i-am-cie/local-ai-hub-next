"""MCP (Model Context Protocol) server over JSON-RPC 2.0.

Usable via:
* HTTP:  POST /api/mcp  (JSON-RPC request body, single or batch)
* stdio: ``python mcp_server.py`` for MCP client configs
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

from local_ai_hub.lifecycle.config import APP_NAME, APP_VERSION
from local_ai_hub.lifecycle.services.tools import ToolError, ToolRegistry

logger = logging.getLogger("local_ai_hub.mcp")

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-03-26"


class McpServer:
    def __init__(self, container: Any, registry: ToolRegistry | None = None):
        self.c = container
        self.registry = registry or container.tools or ToolRegistry(container)

    # --------------------------------------------------------------- metadata
    def info(self) -> dict[str, Any]:
        return {
            "name": "local-ai-hub",
            "title": APP_NAME,
            "version": APP_VERSION,
            "protocol_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
            "default_protocol_version": DEFAULT_PROTOCOL_VERSION,
            "tool_count": len(self.registry.list_tools()),
        }

    def tools(self) -> list[dict[str, Any]]:
        return self.registry.list_tools()

    def stdio_config(self) -> dict[str, Any]:
        frozen = bool(getattr(sys, "frozen", False))
        data_dir = self.c.paths.data_dir
        core_data_dir = data_dir.parent if data_dir.name == "lifecycle" else data_dir
        if frozen:
            return {"command": sys.executable, "args": ["--mcp-stdio", "--data-dir", str(core_data_dir)], "env": {}}
        return {
            "command": sys.executable,
            "args": ["-m", "local_ai_hub.desktop_app", "--mcp-stdio", "--data-dir", str(core_data_dir)],
            "env": {},
        }

    # --------------------------------------------------------------- dispatch
    def handle_message(self, payload: Any) -> Any:
        if isinstance(payload, list):
            if not payload:
                return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: empty batch"}}
            responses = [r for r in (self._handle_single(item) for item in payload) if r is not None]
            return responses or None
        return self._handle_single(payload)

    def _handle_single(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None, "error": {"code": -32600, "message": "Invalid Request"}}
        msg_id = message.get("id")
        method = message["method"]
        params = message.get("params") or {}
        is_notification = "id" not in message
        if is_notification:
            return None

        def ok(result: Any) -> dict[str, Any]:
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}

        def err(code: int, text: str) -> dict[str, Any]:
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": text}}

        try:
            if method == "initialize":
                requested = params.get("protocolVersion") if isinstance(params, dict) else None
                version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
                return ok(
                    {
                        "protocolVersion": version,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "local-ai-hub", "version": APP_VERSION},
                        "instructions": (
                            "Local AI Hub。可用工具查看硬件、推荐与部署模型、暂停/继续/取消部署与清理未完成文件、启停/卸载模型、"
                            "扫描接入第三方模型（含运行中的 llama-server OpenAI 兼容服务）、运行工作台生成、"
                            "环境引导向导（本机资产体检与用途说明 get_environment_report、可选路线 list_onboarding_routes、按路线部署缺失组件 deploy_onboarding_route）"
                            "以及修改设置。写操作受 mcp_write_access 开关控制。"
                        ),
                    }
                )
            if method == "ping":
                return ok({})
            if method == "tools/list":
                tools = []
                for tool in self.registry.list_tools():
                    tools.append({"name": tool["name"], "description": tool["description"], "inputSchema": tool["inputSchema"]})
                return ok({"tools": tools})
            if method == "tools/call":
                if not isinstance(params, dict):
                    return err(-32602, "Invalid params")
                name = params.get("name")
                arguments = params.get("arguments") or {}
                if not isinstance(name, str) or not name:
                    return err(-32602, "Invalid params: missing tool name")
                if not isinstance(arguments, dict):
                    return err(-32602, "Invalid params: arguments must be an object")
                allow_write = bool(self.c.settings.effective_features().get("mcp_write_access", False))
                try:
                    out = self.registry.execute(name, arguments, allow_write=allow_write)
                    text = json.dumps(out, ensure_ascii=False, default=str)
                    return ok({"content": [{"type": "text", "text": text}], "isError": False})
                except ToolError as exc:
                    return ok({"content": [{"type": "text", "text": str(exc)}], "isError": True})
            if method == "resources/list":
                return ok({"resources": []})
            if method == "resources/templates/list":
                return ok({"resourceTemplates": []})
            if method == "prompts/list":
                return ok({"prompts": []})
            if method in {"notifications/initialized", "notifications/cancelled"}:
                return None
            return err(-32601, f"Method not found: {method}")
        except Exception:  # noqa: BLE001
            # Do not leak the raw exception text / stack to the MCP client;
            # the full detail is recorded in the server log instead.
            logger.exception("MCP 请求处理失败（method=%s）", method)
            return err(-32603, "服务器内部错误，详情已写入本地日志")


def run_stdio(container: Any) -> int:
    """Line-delimited JSON-RPC over stdin/stdout (MCP stdio transport)."""

    server = McpServer(container)
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            response: Any = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            response = server.handle_message(message)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False, default=str) + "\n")
            sys.stdout.flush()
    return 0