"""MCP tool tests for hosting an existing GGUF via llama.cpp.

The new tool is a write tool gated by ``allow_write`` / ``mcp_write_access``;
no real llama-server process is started (fake llamacpp adapter stands in).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.services.tools import ToolError

from .test_deploy_engine import FakeOllamaAdapter, StubHardwareDetector, wait_for
from .test_existing_gguf_engine import FakeLlamaAdapter

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def container(app_paths: AppPaths):
    c = AppContainer(
        app_paths,
        hardware=StubHardwareDetector(),
        adapters={"ollama": FakeOllamaAdapter(), "llamacpp": FakeLlamaAdapter()},
    )
    yield c
    c.close()


def _write_gguf(path: Path) -> Path:
    path.write_bytes(b"GGUF" + b"\x00" * 1024)
    return path


def test_tool_is_listed_and_marked_write(container: AppContainer) -> None:
    tools = {t["name"]: t for t in container.tools.list_tools()}
    assert "manage_existing_gguf" in tools
    assert tools["manage_existing_gguf"]["write"] is True

    schema = tools["manage_existing_gguf"]["inputSchema"]
    assert {"model_uid", "model_path", "options"} <= set(schema["properties"])


def test_tool_denied_when_write_access_disabled(container: AppContainer) -> None:
    container.settings.update({"features": {"mcp_write_access": False}})
    with pytest.raises(ToolError, match="写操作已被禁用"):
        container.tools.execute(
            "manage_existing_gguf",
            {"model_path": "C:/nope.gguf"},
            allow_write=False,
        )


def test_tool_allowed_and_deploys_when_write_enabled(container: AppContainer, tmp_path: Path) -> None:
    gguf = _write_gguf(tmp_path / "mcp-model.gguf")
    container.settings.update({"features": {"mcp_write_access": True}})

    brief = container.tools.execute(
        "manage_existing_gguf",
        {"model_path": str(gguf), "options": {"port": 12401}},
        allow_write=True,
    )
    dep_id = brief["id"]

    def _succeeded() -> bool:
        dep = container.store.get_deployment(dep_id)
        return dep is not None and dep["status"] in {"succeeded", "failed"}

    assert wait_for(_succeeded, timeout=15)
    dep = container.store.get_deployment(dep_id)
    assert dep["status"] == "succeeded"
    managed = container.store.get_model(f"managed:{dep['model_id']}")
    assert managed is not None
    assert managed["runtime"] == "llamacpp"
    assert managed["metadata"]["gguf_path"] == str(gguf)
    assert gguf.exists()
