"""MCP tool tests for the custom endpoint registry (offline)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_hub.lifecycle.services.endpoints import EndpointService
from local_ai_hub.lifecycle.services.tools import ToolError, ToolRegistry


@pytest.fixture()
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ToolRegistry:
    container = SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path))
    reg = ToolRegistry(container)

    def fake_default_probe(self: EndpointService, record: dict[str, Any], timeout: int) -> dict[str, Any]:
        return {"ok": True, "models": ["qwen3:8b"], "latency_ms": 9, "error": None, "status_code": 200}

    monkeypatch.setattr(EndpointService, "_default_probe", fake_default_probe)
    return reg


def test_write_tools_deny_by_default(registry: ToolRegistry) -> None:
    with pytest.raises(ToolError, match="写操作已被禁用"):
        registry.execute(
            "add_model_endpoint",
            {"name": "默认拒绝端", "base_url": "http://127.0.0.1:8083"},
        )
    assert registry.execute("list_model_endpoints", {})["endpoints"] == []


def test_list_add_probe_hide_secret(registry: ToolRegistry) -> None:
    assert registry.execute("list_model_endpoints", {})["endpoints"] == []

    added = registry.execute(
        "add_model_endpoint",
        {"name": "工具端", "base_url": "http://127.0.0.1:8081/v1", "api_key": "sk-tool-secret-777"},
        allow_write=True,
    )
    entry = added["endpoint"]
    assert entry["api_key_set"] is True
    assert "sk-tool-secret" not in json.dumps(added)

    listed = registry.execute("list_model_endpoints", {})["endpoints"]
    assert len(listed) == 1
    assert "api_key" not in listed[0]

    probed = registry.execute("probe_model_endpoint", {"id": entry["id"]})
    assert probed["probe"]["ok"] is True
    assert probed["probe"]["models"] == ["qwen3:8b"]


def test_write_tools_are_gated(registry: ToolRegistry) -> None:
    added = registry.execute(
        "add_model_endpoint", {"name": "门控端", "base_url": "http://127.0.0.1:8082"}, allow_write=True
    )
    endpoint_id = added["endpoint"]["id"]

    with pytest.raises(ToolError, match="写操作已被禁用"):
        registry.execute("remove_model_endpoint", {"id": endpoint_id}, allow_write=False)
    with pytest.raises(ToolError, match="写操作已被禁用"):
        registry.execute("set_model_endpoint_enabled", {"id": endpoint_id, "enabled": False}, allow_write=False)

    registry.execute("set_model_endpoint_enabled", {"id": endpoint_id, "enabled": False}, allow_write=True)
    assert registry.execute("list_model_endpoints", {})["endpoints"][0]["status"] == "disabled"

    registry.execute("remove_model_endpoint", {"id": endpoint_id}, allow_write=True)
    assert registry.execute("list_model_endpoints", {})["endpoints"] == []


def test_import_preset_tool_object_and_json_string(registry: ToolRegistry) -> None:
    preset = {
        "schema_version": 1,
        "kind": "local-ai-hub.endpoints",
        "endpoints": [{"name": "导入端", "base_url": "http://127.0.0.1:9000"}],
    }
    result = registry.execute("import_model_endpoint_preset", {"preset": preset, "mode": "merge"}, allow_write=True)
    assert len(result["added"]) == 1

    result_str = registry.execute(
        "import_model_endpoint_preset",
        {"preset": json.dumps(preset), "mode": "replace", "dry_run": True},
        allow_write=True,
    )
    assert result_str["dry_run"] is True

    with pytest.raises(ToolError, match="JSON"):
        registry.execute("import_model_endpoint_preset", {"preset": "not-json"}, allow_write=True)


def test_unknown_endpoint_errors(registry: ToolRegistry) -> None:
    with pytest.raises(ToolError, match="不存在"):
        registry.execute("probe_model_endpoint", {"id": "nope"})
    with pytest.raises(ToolError, match="不存在"):
        registry.execute("remove_model_endpoint", {"id": "nope"}, allow_write=True)


def test_new_endpoint_tools_registered(registry: ToolRegistry) -> None:
    names = {t["name"] for t in registry.list_tools()}
    expected = {
        "list_model_endpoints",
        "probe_model_endpoint",
        "add_model_endpoint",
        "remove_model_endpoint",
        "set_model_endpoint_enabled",
        "import_model_endpoint_preset",
    }
    assert expected <= names
    writes = {t["name"] for t in registry.list_tools() if t["write"]}
    assert {"add_model_endpoint", "remove_model_endpoint", "set_model_endpoint_enabled", "import_model_endpoint_preset"} <= writes
