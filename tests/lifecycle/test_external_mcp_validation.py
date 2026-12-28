"""Input validation & gate regression tests for the external MCP bridge.

No network, stdio subprocess or real upstream server is touched: the
rejection paths (bad payload, disabled server, blocked tool, unknown tool) all
fire before a session is opened.
"""

from __future__ import annotations

import pytest

from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths
from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.services.external_mcp import ExternalMcpError
from .test_deploy_engine import StubHardwareDetector


@pytest.fixture
def ext_container(tmp_path):
    container = AppContainer(
        LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle"),
        hardware=StubHardwareDetector(),
    )
    container.settings.update({"scan": {"probe_network": False}})
    yield container
    container.close()


def test_args_dict_is_rejected(ext_container):
    with pytest.raises(ExternalMcpError, match="args 必须是字符串数组"):
        ext_container.external_mcp.add_server(
            {"name": "x", "transport": "http", "url": "http://127.0.0.1:8765/mcp", "args": {"a": "b"}}
        )


def test_invalid_url_scheme_is_rejected(ext_container):
    with pytest.raises(ExternalMcpError, match="无效的服务地址"):
        ext_container.external_mcp.add_server(
            {"name": "x", "transport": "http", "url": "ftp://127.0.0.1:8765/mcp"}
        )


def test_stdio_requires_command(ext_container):
    with pytest.raises(ExternalMcpError, match="stdio 传输需要填写启动命令"):
        ext_container.external_mcp.add_server({"name": "x", "transport": "stdio", "command": ""})


def test_disabled_server_blocks_tool_call(ext_container):
    entry = ext_container.external_mcp.add_server(
        {"name": "fake", "transport": "http", "url": "http://127.0.0.1:8765/mcp", "enabled": True}
    )
    ext_container.external_mcp.set_enabled(entry["id"], False)
    with pytest.raises(ExternalMcpError, match="已停用"):
        ext_container.external_mcp.call_tool(entry["id"], "echo", {})


def test_blocked_tool_blocks_tool_call(ext_container):
    entry = ext_container.external_mcp.add_server(
        {"name": "fake", "transport": "http", "url": "http://127.0.0.1:8765/mcp"}
    )
    ext_container.external_mcp.set_blocked_tools(entry["id"], ["echo"])
    with pytest.raises(ExternalMcpError, match="屏蔽列表"):
        ext_container.external_mcp.call_tool(entry["id"], "echo", {})


def test_call_qualified_unknown_tool_rejected(ext_container):
    entry = ext_container.external_mcp.add_server(
        {"name": "fake", "transport": "http", "url": "http://127.0.0.1:8765/mcp"}
    )
    ext = ext_container.external_mcp
    with pytest.raises(ExternalMcpError, match="没有工具"):
        ext.call_qualified(f"ext__{entry['id']}__nope", {})
