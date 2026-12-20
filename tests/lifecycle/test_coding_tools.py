"""Tests for one-click local text model integration into coding tools."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
import yaml

from local_ai_hub.lifecycle.core.store import ModelStore
from local_ai_hub.lifecycle.services import coding_tools
from local_ai_hub.lifecycle.services.coding_tools import CodingToolsError, CodingToolsService
from local_ai_hub.lifecycle.services.settings_service import SettingsService


def _seed_qwen(store: ModelStore) -> None:
    store.upsert_model(
        {
            "uid": "local:gguf:qwen4",
            "model_id": "Qwen4-35B-A3B-Uncensored-AD-IQ3_S",
            "name": "Qwen4-35B-A3B-Uncensored-AD-IQ3_S",
            "category": "text",
            "source": "discovered",
            "runtime": "gguf",
            "runtime_model": "Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf",
            "status": "available",
            "install_path": "E:/llm/models/Qwen4-35B-A3B-Uncensored-AD-IQ3_S",
            "size_gb": 29.8,
            "metadata": {"files": ["Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf"]},
        }
    )


def _server(running: bool = True) -> dict:
    if not running:
        return {"running": False, "health": None, "props": {}, "models": [], "model_alias": "", "model_path": ""}
    return {
        "running": True,
        "health": {"status": "ok"},
        "props": {"model_alias": "qwen4-35b", "model_path": "E:/m/qwen4.gguf"},
        "models": ["qwen4-35b"],
        "model_alias": "qwen4-35b",
        "model_path": "E:/m/qwen4.gguf",
    }


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "coding-home"
    path.mkdir()
    (path / ".dsh" / "profiles" / "desktop").mkdir(parents=True)
    (path / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml").write_text(
        "# user header comment\n"
        "- id: llm-pi-ai\n"
        '  name: "@deepseek-ai/dsh-llm-pi-ai"\n'
        "  config:\n"
        "    providers:\n"
        "      nvidia:\n"
        "        apiKeyEnv: NVIDIA_API_KEY\n\n"
        "- id: agent-default-model\n"
        '  name: "@deepseek-ai/dsh-agent-default-model"\n'
        "  config:\n"
        "    provider: nvidia\n"
        "    model: nvidia/foo\n\n"
        "# keep this comment\n"
        "- id: other\n"
        "  config:\n"
        "    x: 1\n",
        encoding="utf-8",
    )
    (path / ".claude").mkdir()
    (path / ".codex").mkdir()
    (path / ".codex" / "config.toml").write_text(
        'model = "gpt-5"\nmodel_provider = "openai"\nopenai_base_url = "https://example.invalid/v1"\n\n'
        '[history]\npersistence = "save-all"\n',
        encoding="utf-8",
    )
    (path / ".config" / "opencode").mkdir(parents=True)
    (path / ".config" / "opencode" / "opencode.json").write_text(
        json.dumps({"mcp": {"unityMCP": {"type": "remote", "url": "http://127.0.0.1:8080/mcp"}}}, indent=2),
        encoding="utf-8",
    )
    (path / ".openclaw").mkdir()
    (path / ".openclaw" / "openclaw.json").write_text(json.dumps({"gateway": {"port": 18789}}), encoding="utf-8")
    return path


@pytest.fixture
def svc(app_paths, home: Path, monkeypatch: pytest.MonkeyPatch) -> CodingToolsService:
    store = ModelStore(app_paths.db_path)
    _seed_qwen(store)
    settings = SettingsService(app_paths.settings_file)
    monkeypatch.setattr(coding_tools, "_probe_openai_server", lambda url, key: _server(True))
    monkeypatch.setattr(coding_tools, "_root_candidates", lambda: [])
    monkeypatch.setattr(
        coding_tools,
        "_which",
        lambda name: {
            "dsh": r"C:\DSH\dsh.cmd",
            "claude": r"C:\npm\claude.cmd",
            "codex": None,
            "opencode": r"C:\npm\opencode.cmd",
            "openclaw": None,
        }.get(name),
    )
    return CodingToolsService(app_paths, store, settings, home=home)


def test_overview_detects_server_models_and_tools(svc: CodingToolsService) -> None:
    ov = svc.overview()
    assert ov["server"]["running"] is True
    assert ov["server"]["openai_base_url"] == "http://127.0.0.1:8081/v1"
    assert ov["model"]["alias"] == "qwen4-35b"
    assert ov["local_text_models"][0]["name"].startswith("Qwen4")
    assert ov["local_text_models"][0]["runnable"] is True
    tools = {t["id"]: t for t in ov["tools"]}
    assert list(tools) == ["dsh", "claude_code", "codex", "openclaw", "opencode"]
    assert tools["dsh"]["installed"] is True and tools["dsh"]["applied"] is False
    assert tools["claude_code"]["installed"] is True
    assert tools["codex"]["installed"] is True  # config.toml exists even without CLI on PATH
    assert tools["opencode"]["installed"] is True
    assert tools["openclaw"]["installed"] is True  # config directory exists
    assert "start-dsh-local.cmd" in tools["dsh"]["launch_script"]


def test_apply_each_tool_writes_configs_backups_and_launchers(svc: CodingToolsService, home: Path) -> None:
    results = {tool_id: svc.apply(tool_id) for tool_id in coding_tools.TOOL_IDS}
    for tool_id, result in results.items():
        assert result["applied"] is True
        assert Path(result["config_path"]).is_file()
        assert Path(result["launch_script"]).is_file()
        assert "http://127.0.0.1:8081" in Path(result["launch_script"]).read_text(encoding="utf-8")

    dsh_path = home / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml"
    raw = dsh_path.read_text(encoding="utf-8")
    assert "# user header comment" in raw
    assert "# keep this comment" in raw
    doc = yaml.safe_load(raw)
    entries = {e["id"]: e for e in doc if isinstance(e, dict)}
    providers = entries["llm-pi-ai"]["config"]["providers"]
    assert providers["nvidia"] == {"apiKeyEnv": "NVIDIA_API_KEY"}
    assert providers["local-llamacpp"]["baseURL"] == "http://127.0.0.1:8081/v1"
    assert providers["local-llamacpp"]["models"][0]["id"] == "qwen4-35b"
    assert entries["agent-default-model"]["config"] == {"provider": "local-llamacpp", "model": "qwen4-35b"}
    assert entries["other"]["config"]["x"] == 1
    assert dsh_path.with_name("cordis.patch.yml.local-ai-hub.bak").is_file()
    assert "provider: nvidia" in dsh_path.with_name("cordis.patch.yml.local-ai-hub.bak").read_text(encoding="utf-8")

    claude_settings = home / ".claude" / "settings-local-ai-hub.json"
    data = json.loads(claude_settings.read_text(encoding="utf-8"))
    assert data["env"]["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:8081"
    assert data["env"]["ANTHROPIC_MODEL"] == "qwen4-35b"
    assert data["env"]["ANTHROPIC_AUTH_TOKEN"] == "sk-local"
    assert data["env"]["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "131072"

    codex_text = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
    parsed = tomllib.loads(codex_text)
    assert parsed["model"] == "qwen4-35b"
    assert parsed["model_provider"] == "local_ai_hub"
    assert parsed["model_context_window"] == 131072
    assert parsed["history"]["persistence"] == "save-all"
    assert parsed["model_providers"]["local_ai_hub"]["base_url"] == "http://127.0.0.1:8081/v1"
    assert parsed["model_providers"]["local_ai_hub"]["requires_openai_auth"] is False
    # Codex must use the chat-completions wire API: llama-server does not implement Responses API.
    assert parsed["model_providers"]["local_ai_hub"]["wire_api"] == "chat"
    assert (home / ".codex" / "config.toml.local-ai-hub.bak").is_file()

    opencode = json.loads((home / ".config" / "opencode" / "opencode.json").read_text(encoding="utf-8"))
    assert opencode["mcp"]["unityMCP"]["url"] == "http://127.0.0.1:8080/mcp"
    assert opencode["model"] == "local-ai-hub/qwen4-35b"
    assert opencode["provider"]["local-ai-hub"]["options"]["baseURL"] == "http://127.0.0.1:8081/v1"
    assert "qwen4-35b" in opencode["provider"]["local-ai-hub"]["models"]

    openclaw = json.loads((home / ".openclaw" / "openclaw.json").read_text(encoding="utf-8"))
    assert openclaw["gateway"]["port"] == 18789
    assert openclaw["agents"]["defaults"]["model"]["primary"] == "local-ai-hub/qwen4-35b"
    provider = openclaw["models"]["providers"]["local-ai-hub"]
    assert provider["baseUrl"] == "http://127.0.0.1:8081/v1"
    assert provider["api"] == "openai-completions"
    assert provider["models"][0]["id"] == "qwen4-35b"

    # Overview reflects the applied state for all tools.
    tools = {t["id"]: t for t in svc.overview()["tools"]}
    assert all(tools[tool_id]["applied"] is True for tool_id in coding_tools.TOOL_IDS)
    # Protocol metadata is honest: Claude Code speaks Anthropic Messages and needs a translation proxy.
    assert tools["claude_code"]["needs_proxy"] is True and tools["claude_code"]["protocol"] == "anthropic-messages"
    assert tools["codex"]["needs_proxy"] is False and tools["codex"]["protocol"] == "openai-chat-completions"


def test_apply_is_idempotent_and_keeps_original_backup(svc: CodingToolsService, home: Path) -> None:
    svc.apply("dsh")
    original_backup = (home / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml.local-ai-hub.bak").read_text(
        encoding="utf-8"
    )
    svc.apply("dsh")
    raw = (home / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml").read_text(encoding="utf-8")
    doc = yaml.safe_load(raw)
    llm_entries = [e for e in doc if isinstance(e, dict) and e.get("id") == "llm-pi-ai"]
    assert len(llm_entries) == 1
    models = llm_entries[0]["config"]["providers"]["local-llamacpp"]["models"]
    assert [m["id"] for m in models].count("qwen4-35b") == 1
    backup = home / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml.local-ai-hub.bak"
    assert backup.read_text(encoding="utf-8") == original_backup


def test_apply_all_skips_uninstalled_tools(app_paths, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Remove OpenClaw config dir and mark Claude/DSH/Codex/OpenCode installed.
    import shutil

    shutil.rmtree(home / ".openclaw")
    store = ModelStore(app_paths.db_path)
    _seed_qwen(store)
    settings = SettingsService(app_paths.settings_file)
    monkeypatch.setattr(coding_tools, "_probe_openai_server", lambda url, key: _server(True))
    monkeypatch.setattr(coding_tools, "_root_candidates", lambda: [])
    monkeypatch.setattr(
        coding_tools,
        "_which",
        lambda name: {"dsh": "dsh", "claude": "claude", "opencode": "opencode"}.get(name),
    )
    service = CodingToolsService(app_paths, store, settings, home=home)
    result = service.apply_all()
    assert {item["id"] for item in result["applied"]} == {"dsh", "claude_code", "codex", "opencode"}
    assert [item["id"] for item in result["skipped"]] == ["openclaw"]
    assert "4" in result["message"]
    assert service.overview()["tools"][3]["applied"] is False


def test_apply_unknown_tool_and_invalid_json_rejected(svc: CodingToolsService, home: Path) -> None:
    with pytest.raises(CodingToolsError, match="未知编程工具"):
        svc.apply("nope")
    broken = home / ".config" / "opencode" / "opencode.json"
    broken.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(CodingToolsError, match="JSON"):
        svc.apply("opencode")
    assert broken.read_text(encoding="utf-8") == "{not valid json"


def test_alias_fallbacks_and_missing_model_error(app_paths, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = SettingsService(app_paths.settings_file)
    store = ModelStore(app_paths.db_path)
    service = CodingToolsService(app_paths, store, settings, home=home)
    monkeypatch.setattr(coding_tools, "_probe_openai_server", lambda url, key: _server(False))
    monkeypatch.setattr(coding_tools, "_root_candidates", lambda: [])
    monkeypatch.setattr(coding_tools, "_which", lambda name: None)
    # No model/config anywhere: overview falls back to display name, apply refuses.
    ov = service.overview()
    assert ov["server"]["running"] is False
    assert ov["model"]["alias"] == "local-model"
    assert ov["model"]["resolved"] is False
    with pytest.raises(CodingToolsError, match="本地文本模型"):
        service.apply("dsh")
    # Existing Claude settings for the same server supply the alias.
    (home / ".claude" / "settings-qwen4.json").write_text(
        json.dumps({"env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8081", "ANTHROPIC_MODEL": "qwen4-35b"}}),
        encoding="utf-8",
    )
    assert service.resolve_model_alias(_server(False)) == "qwen4-35b"
    # Settings model_alias takes precedence over discovered defaults.
    settings.update({"coding_tools": {"model_alias": "custom-local"}})
    assert service.resolve_model_alias(_server(False)) == "custom-local"


def test_server_url_validation(svc: CodingToolsService) -> None:
    svc.settings.update({"coding_tools": {"server_url": "http://127.0.0.1:8081/v1/"}})
    assert svc.server_url() == "http://127.0.0.1:8081"
    assert svc.openai_base_url() == "http://127.0.0.1:8081/v1"
    with pytest.raises(CodingToolsError, match="http"):
        coding_tools._normalize_server_url("ftp://bad")