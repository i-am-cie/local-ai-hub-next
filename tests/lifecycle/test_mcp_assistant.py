from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.main import create_app
from local_ai_hub.lifecycle.services import assistant as asst_mod
from local_ai_hub.lifecycle.services.assistant import AssistantDisabled, AssistantError
from local_ai_hub.lifecycle.services.tools import ToolError
from .conftest import ROOT, make_hardware
from .test_deploy_engine import FakeOllamaAdapter, StubHardwareDetector, wait_for


@pytest.fixture
def container(app_paths):
    c = AppContainer(app_paths, hardware=StubHardwareDetector(), adapters={"ollama": FakeOllamaAdapter()})
    yield c
    c.close()


def _add_chat_model(container, uid="local:ollama:test", name="qwen3:8b"):
    container.store.upsert_model(
        {
            "uid": uid,
            "model_id": name,
            "name": name,
            "category": "text",
            "source": "discovered",
            "runtime": "ollama",
            "runtime_model": name,
            "status": "running",
            "endpoint": "http://127.0.0.1:11434",
            "metadata": {"scanner": "ollama"},
        }
    )
    return uid


def server_tools(container) -> list[dict]:
    listed = container.mcp.handle_message({"jsonrpc": "2.0", "id": 99, "method": "tools/list"})
    return listed["result"]["tools"]


def test_tool_registry_read_write_gating(container):
    tools = container.tools.list_tools()
    names = {t["name"] for t in tools}
    for expected in ("get_hardware", "get_recommendations", "deploy_model", "stop_model", "scan_local_models", "run_workbench", "set_mode", "get_comfyui_status", "enter_comfyui", "get_coding_tools", "connect_coding_tool"):
        assert expected in names
    assert len(names) >= 20
    schema_tools = {t["name"]: t for t in server_tools(container)}
    enum = schema_tools["connect_coding_tool"]["inputSchema"]["properties"]["tool_id"]["enum"]
    assert "all" in enum and {"dsh", "claude_code", "codex", "openclaw", "opencode"} <= set(enum)
    writes = {t["name"] for t in tools if t["write"]}
    assert {"deploy_model", "cancel_deployment", "start_model", "stop_model", "restart_model", "uninstall_model", "set_mode", "set_settings"} <= writes

    hw = container.tools.execute("get_hardware", {})
    assert hw["hardware"]["tier"] == "mainstream"
    assert any(t["id"] == "python" for t in hw["toolchain"])

    with pytest.raises(ToolError, match="未知工具"):
        container.tools.execute("nope", {})
    with pytest.raises(ToolError, match="参数不支持"):
        container.tools.execute("get_hardware", {"bogus": 1})
    with pytest.raises(ToolError, match="缺少必填参数"):
        container.tools.execute("get_model_status", {})

    container.settings.update({"features": {"mcp_write_access": False}})
    with pytest.raises(ToolError, match="写操作已被禁用"):
        container.tools.execute("deploy_model", {"model_id": "qwen3-0.6b"}, allow_write=False)
    # read tools still work
    assert container.tools.execute("get_settings", {})["mode"] == "simple"


def test_catalog_tools_and_api_support_model_source_filter(container):
    tool = container.tools.execute("list_catalog_models", {"source_type": "community"})
    assert tool["total"] == 12
    assert all(m["source_type"] == "community" and m["uncensored"] is True for m in tool["models"])
    picks = [m for m in tool["models"] if m["community_pick"]]
    assert len(picks) == 6
    assert all(m["community_note"] for m in picks)
    official = container.tools.execute("list_catalog_models", {"source_type": "official"})
    assert official["total"] == 36
    assert all(m["source_type"] == "official" for m in official["models"])
    qwen9 = next(m for m in official["models"] if m["id"] == "qwen3.5-9b")
    assert {link["platform"] for link in qwen9["community_links"]} == {"modelscope", "atomgit", "opencsg"}
    official_picks = container.tools.execute("list_catalog_models", {"source_type": "official", "query": "2026 社区首选"})
    assert official_picks["total"] == 7
    assert all(m["community_pick"] is True for m in official_picks["models"])
    mirror_search = container.tools.execute("list_catalog_models", {"source_type": "official", "query": "魔搭"})
    assert mirror_search["total"] == 34
    assert any(m["id"] == "wan2.2-ti2v-5b" for m in mirror_search["models"])

    app = create_app(container)
    with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as client:
        response = client.get("/api/catalog/models", params={"source_type": "community"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["total"] == 12
        assert payload["selection_summary"]
        assert len(payload["community_platforms"]) == 11
        assert [item["id"] for item in payload["source_types"]] == ["official", "community"]
        assert all(m["source_type"] == "community" for m in payload["models"])
        combined = client.get("/api/catalog/models", params={"category": "text", "source_type": "community"}).json()
        assert combined["total"] == 12
        official_api = client.get("/api/catalog/models", params={"source_type": "official"}).json()
        assert official_api["total"] == 36
        api_qwen9 = next(m for m in official_api["models"] if m["id"] == "qwen3.5-9b")
        assert len(api_qwen9["community_links"]) == 3


def test_mcp_jsonrpc_protocol(container):
    server = container.mcp
    init = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"}}})
    assert init["result"]["protocolVersion"] == "2024-11-05"
    assert init["result"]["serverInfo"]["name"] == "local-ai-hub"
    assert "tools" in init["result"]["capabilities"]
    assert server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    listed = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tools = listed["result"]["tools"]
    assert any(t["name"] == "deploy_model" for t in tools)
    assert all(t["inputSchema"]["type"] == "object" for t in tools)

    called = server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_recommendations", "arguments": {}}})
    assert called["result"]["isError"] is False
    payload = json.loads(called["result"]["content"][0]["text"])
    assert len(payload["categories"]) == 4 and "categories" in payload

    bad_tool = server.handle_message({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nope", "arguments": {}}})
    assert bad_tool["result"]["isError"] is True
    assert "未知工具" in bad_tool["result"]["content"][0]["text"]

    container.settings.update({"features": {"mcp_write_access": False}})
    blocked = server.handle_message({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "stop_model", "arguments": {"uid": "managed:qwen3-0.6b"}}})
    assert blocked["result"]["isError"] is True and "写操作已被禁用" in blocked["result"]["content"][0]["text"]

    unknown = server.handle_message({"jsonrpc": "2.0", "id": 6, "method": "bogus/method"})
    assert unknown["error"]["code"] == -32601
    invalid = server.handle_message({"id": 7, "foo": "bar"})
    assert invalid["error"]["code"] == -32600
    batch = server.handle_message([{"jsonrpc": "2.0", "id": 8, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/initialized"}])
    assert len(batch) == 1 and batch[0]["result"] == {}
    info = server.info()
    assert info["tool_count"] >= 20
    cfg = server.stdio_config()
    assert "--mcp-stdio" in cfg["args"]
    assert "local_ai_hub.desktop_app" in cfg["args"]


def test_mcp_full_lifecycle_through_tools(container):
    call = lambda name, args: container.tools.execute(name, args, allow_write=True)
    dep = call("deploy_model", {"model_id": "qwen3-0.6b"})
    assert dep["id"].startswith("dep-")
    final = wait_for(lambda: (d := container.tools.execute("get_deployment", {"deployment_id": dep["id"]}))["status"] == "succeeded" and d)
    assert final["result"]["model_uid"] == "managed:qwen3-0.6b"
    logs = container.tools.execute("get_deployment_logs", {"deployment_id": dep["id"], "tail": 20})
    assert "部署成功" in logs["content"]
    installed = call("list_installed_models", {"source": "managed"})
    assert installed["total"] == 1
    uid = installed["models"][0]["uid"]
    assert call("get_model_status", {"uid": uid})["model"]["status"] == "running"
    assert call("stop_model", {"uid": uid})["status"] == "stopped"
    assert call("start_model", {"uid": uid})["status"] == "running"
    assert call("restart_model", {"uid": uid})["status"] == "running"
    assert "fake uninstalled" in call("uninstall_model", {"uid": uid})["detail"]
    assert call("list_installed_models", {})["total"] == 0
    mode = call("set_mode", {"mode": "complex"})
    assert mode["mode"] == "complex"
    updated = call("set_settings", {"patch": {"assistant": {"max_steps": 5}}})
    assert updated["features"]["advanced_workbench"] is False
    assert container.settings.get()["assistant"]["max_steps"] == 5


def test_mcp_stdio_server_subprocess(tmp_path):
    data_dir = tmp_path / "mcp-data"
    env = dict(os.environ)
    env["LAH_DATA_DIR"] = str(data_dir)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, str(ROOT / "mcp_server.py")],
        input="\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"}}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_settings", "arguments": {}}}),
            ]
        )
        + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(ROOT),
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert [m["id"] for m in lines] == [1, 2, 3]
    assert lines[0]["result"]["serverInfo"]["name"] == "local-ai-hub"
    assert len(lines[1]["result"]["tools"]) >= 20
    settings_payload = json.loads(lines[2]["result"]["content"][0]["text"])
    assert settings_payload["mode"] == "simple"


def test_assistant_tool_loop_and_final_answer(container, monkeypatch):
    uid = _add_chat_model(container)
    responses = [
        {"message": {"role": "assistant", "content": '```json\n{"tool":"list_installed_models","arguments":{}}\n```'}},
        {"message": {"role": "assistant", "content": '{"tool":"get_settings","arguments":{}}'}},
        {"message": {"role": "assistant", "content": "当前模型库里有 1 个已接入模型，平台处于简单模式。"}},
    ]
    calls: list[dict] = []

    def fake_http_json(url, method="GET", json_body=None, timeout=10.0):
        calls.append({"url": url, "body": json_body})
        return responses[len(calls) - 1]

    monkeypatch.setattr(asst_mod, "http_json", fake_http_json)
    result = container.assistant.chat({"prompt": "现在有哪些模型？平台是什么模式？"})
    assert "1 个已接入模型" in result["reply"]
    assert result["model_uid"] == uid and result["model_name"] == "qwen3:8b"
    assert [s["tool"] for s in result["steps"]] == ["list_installed_models", "get_settings"]
    assert all(s["ok"] for s in result["steps"])
    assert len(calls) == 3
    assert calls[0]["url"] == "http://127.0.0.1:11434/api/chat"
    assert calls[0]["body"]["model"] == "qwen3:8b"
    assert calls[0]["body"]["options"]["temperature"] == 0.1
    second_messages = calls[1]["body"]["messages"]
    assert any("工具结果（list_installed_models）" in m["content"] for m in second_messages if m["role"] == "user")
    assert calls[0]["body"]["messages"][0]["role"] == "system"
    assert "deploy_model" in calls[0]["body"]["messages"][0]["content"]

    status = container.assistant.status()
    assert status["enabled"] is True and status["model"]["uid"] == uid


def test_assistant_chats_with_llamacpp_openai_endpoint(container, monkeypatch):
    """A discovered llama-server (OpenAI-compatible, /v1/chat/completions) can drive the assistant (P0-1)."""

    from local_ai_hub.lifecycle.services import workbench as wb_mod

    uid = "local:llamacpp:qwen4-35b-a3b"
    container.store.upsert_model(
        {
            "uid": uid,
            "model_id": "qwen4-35b-a3b",
            "name": "qwen4-35b-a3b",
            "category": "text",
            "source": "discovered",
            "runtime": "llamacpp",
            "runtime_model": "qwen4-35b-a3b",
            "status": "running",
            "endpoint": "http://127.0.0.1:8081",
            "port": 8081,
            "metadata": {"scanner": "llamacpp"},
        }
    )
    calls: list[dict] = []

    def fake_http_json(url, method="GET", json_body=None, timeout=10.0):
        calls.append({"url": url, "body": json_body})
        return {"choices": [{"message": {"role": "assistant", "content": "你好，我是 llama-server 上的本地模型。"}}], "usage": {"prompt_tokens": 12, "completion_tokens": 9}}

    monkeypatch.setattr(wb_mod, "http_json", fake_http_json)
    result = container.assistant.chat({"prompt": "你好"})
    assert "llama-server" in result["reply"]
    assert len(calls) == 1
    assert calls[0]["url"] == "http://127.0.0.1:8081/v1/chat/completions"
    body = calls[0]["body"]
    assert body["model"] == "qwen4-35b-a3b"
    assert body["stream"] is False
    assert body["temperature"] == 0.1 and body["max_tokens"] == 1024
    assert body["messages"][0]["role"] == "system"


def test_assistant_write_tool_and_failures(container, monkeypatch):
    _add_chat_model(container)
    # Write tools fail closed unless the user enabled MCP write access.
    assert container.settings.feature_enabled("mcp_write_access") is False
    container.settings.update({"features": {"mcp_write_access": True}})
    container.store.upsert_model(
        {
            "uid": "managed:qwen3-0.6b",
            "model_id": "qwen3-0.6b",
            "name": "Qwen3 0.6B",
            "category": "text",
            "source": "managed",
            "runtime": "ollama",
            "runtime_model": "qwen3:0.6b",
            "status": "running",
            "endpoint": "http://127.0.0.1:11434",
            "metadata": {"workbench_type": "chat"},
        }
    )
    responses = [
        {"message": {"role": "assistant", "content": '{"tool":"stop_model","arguments":{"uid":"managed:qwen3-0.6b"}}'}},
        {"message": {"role": "assistant", "content": "好的，已停止 Qwen3 0.6B。"}},
    ]
    counter = {"n": 0}

    def fake_http_json(url, method="GET", json_body=None, timeout=10.0):
        counter["n"] += 1
        return responses[min(counter["n"] - 1, len(responses) - 1)]

    monkeypatch.setattr(asst_mod, "http_json", fake_http_json)
    result = container.assistant.chat({"prompt": "帮我停掉 Qwen3 0.6B"})
    assert result["steps"][0]["tool"] == "stop_model" and result["steps"][0]["ok"] is True
    assert container.store.get_model("managed:qwen3-0.6b")["status"] == "stopped"

    # Invalid tool call from the model is fed back as an error, then final answer still returns.
    state = {"n": 0}

    def fake_second(url, method="GET", json_body=None, timeout=10.0):
        state["n"] += 1
        if state["n"] == 1:
            return {"message": {"role": "assistant", "content": '{"tool":"nope","arguments":{}}'}}
        return {"message": {"role": "assistant", "content": "抱歉，我无法完成该操作。"}}

    monkeypatch.setattr(asst_mod, "http_json", fake_second)
    result2 = container.assistant.chat({"prompt": "做点奇怪的事"})
    assert result2["steps"][0]["ok"] is False
    assert "未知工具" in result2["steps"][0]["result_preview"]

    # nl_control off -> disabled
    container.settings.update({"features": {"nl_control": False}})
    with pytest.raises(AssistantDisabled):
        container.assistant.chat({"prompt": "hi"})
    container.settings.update({"features": {"nl_control": True}})

    # missing prompt
    with pytest.raises(AssistantError, match="请输入"):
        container.assistant.chat({"prompt": "   "})

    # no model available
    container.store.delete_model("local:ollama:test")
    container.store.delete_model("managed:qwen3-0.6b")
    with pytest.raises(AssistantError, match="尚未检测到可用的本地文本模型"):
        container.assistant.chat({"prompt": "hi"})


def test_assistant_respects_mcp_write_access_switch(container, monkeypatch):
    _add_chat_model(container)
    container.store.upsert_model(
        {
            "uid": "managed:qwen3-0.6b",
            "model_id": "qwen3-0.6b",
            "name": "Qwen3 0.6B",
            "category": "text",
            "source": "managed",
            "runtime": "ollama",
            "runtime_model": "qwen3:0.6b",
            "status": "running",
            "endpoint": "http://127.0.0.1:11434",
            "metadata": {"workbench_type": "chat"},
        }
    )
    responses = [
        {"message": {"role": "assistant", "content": '{"tool":"get_settings","arguments":{}}'}},
        {"message": {"role": "assistant", "content": '{"tool":"stop_model","arguments":{"uid":"managed:qwen3-0.6b"}}'}},
        {"message": {"role": "assistant", "content": "当前为只读模式，未停止模型。"}},
    ]
    calls: list[dict] = []

    def fake_http_json(url, method="GET", json_body=None, timeout=10.0):
        calls.append({"url": url, "body": json_body})
        return responses[min(len(calls) - 1, len(responses) - 1)]

    monkeypatch.setattr(asst_mod, "http_json", fake_http_json)

    container.settings.update({"features": {"mcp_write_access": False}})
    blocked = container.assistant.chat({"prompt": "查设置并停掉 Qwen3 0.6B"})
    assert [step["tool"] for step in blocked["steps"]] == ["get_settings", "stop_model"]
    assert blocked["steps"][0]["ok"] is True
    assert blocked["steps"][1]["ok"] is False
    assert "写操作已被禁用" in blocked["steps"][1]["result_preview"]
    assert container.store.get_model("managed:qwen3-0.6b")["status"] == "running"

    container.settings.update({"features": {"mcp_write_access": True}})
    calls.clear()
    responses[:] = [
        {"message": {"role": "assistant", "content": '{"tool":"stop_model","arguments":{"uid":"managed:qwen3-0.6b"}}'}},
        {"message": {"role": "assistant", "content": "已停止 Qwen3 0.6B。"}},
    ]
    allowed = container.assistant.chat({"prompt": "停掉 Qwen3 0.6B"})
    assert [step["tool"] for step in allowed["steps"]] == ["stop_model"]
    assert allowed["steps"][0]["ok"] is True
    assert container.store.get_model("managed:qwen3-0.6b")["status"] == "stopped"

    # Missing flag fails closed (read-only) instead of silently granting write access.
    monkeypatch.setattr(container.settings, "effective_features", lambda data=None: {})
    container.store.update_model("managed:qwen3-0.6b", status="running")
    calls.clear()
    responses[:] = [
        {"message": {"role": "assistant", "content": '{"tool":"get_settings","arguments":{}}'}},
        {"message": {"role": "assistant", "content": '{"tool":"stop_model","arguments":{"uid":"managed:qwen3-0.6b"}}'}},
        {"message": {"role": "assistant", "content": "当前未开启写权限。"}},
    ]
    missing = container.assistant.chat({"prompt": "查设置并停掉 Qwen3 0.6B"})
    assert [step["tool"] for step in missing["steps"]] == ["get_settings", "stop_model"]
    assert missing["steps"][0]["ok"] is True
    assert missing["steps"][1]["ok"] is False
    assert "写操作已被禁用" in missing["steps"][1]["result_preview"]
    assert container.store.get_model("managed:qwen3-0.6b")["status"] == "running"


def test_mcp_and_assistant_http_routes(tmp_path, monkeypatch):
    from local_ai_hub.lifecycle.config import AppPaths

    paths = AppPaths.resolve(root=ROOT, data_dir=tmp_path / "data")
    paths.ensure_runtime_dirs()
    container = AppContainer(paths, hardware=StubHardwareDetector(), adapters={"ollama": FakeOllamaAdapter()})
    app = create_app(container)
    try:
        with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as client:
            info = client.get("/api/mcp/info").json()
            assert info["server"]["name"] == "local-ai-hub" and info["endpoint"].endswith("/api/mcp")
            assert len(info["tools"]) >= 20
            assert "--mcp-stdio" in info["config"]["stdio"]["args"]
            cfg = client.get("/api/mcp/config").json()
            assert "local-ai-hub" in cfg["mcpServers"]

            r = client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
            assert r.status_code == 200 and r.json()["result"]["serverInfo"]["name"] == "local-ai-hub"
            note = client.post("/api/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
            assert note.status_code == 202
            call = client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_hardware", "arguments": {}}})
            payload = json.loads(call.json()["result"]["content"][0]["text"])
            assert payload["hardware"]["tier"] == "mainstream"

            status = client.get("/api/assistant/status").json()
            assert status["enabled"] is True and status["model"] is None
            assert "尚未检测到可用的本地文本模型" in status["error"]
            no_model = client.post("/api/assistant/chat", json={"prompt": "你好"})
            assert no_model.status_code == 400
            assert "尚未检测到可用的本地文本模型" in no_model.json()["detail"]

            _add_chat_model(container)
            monkeypatch.setattr(asst_mod, "http_json", lambda *a, **k: {"message": {"role": "assistant", "content": "你好，我是本地助手。"}})
            ok = client.post("/api/assistant/chat", json={"prompt": "你好"})
            assert ok.status_code == 200 and ok.json()["reply"] == "你好，我是本地助手。"

            container.settings.update({"features": {"nl_control": False}})
            disabled = client.post("/api/assistant/chat", json={"prompt": "你好"})
            assert disabled.status_code == 409 and "nl_control" in disabled.json()["detail"]
    finally:
        container.close()