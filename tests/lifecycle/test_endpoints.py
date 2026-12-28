"""Tests for the custom OpenAI-compatible endpoint service (offline, no real network)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.lifecycle.services.endpoints import EndpointError, EndpointService


def _svc(tmp_path: Path, probe_fn: Any = None) -> EndpointService:
    return EndpointService(tmp_path, probe_fn=probe_fn)


def test_crud_and_persistence(tmp_path: Path) -> None:
    svc = _svc(tmp_path)
    entry = svc.add_endpoint({"name": "本地端", "base_url": "http://127.0.0.1:8081/v1", "api_key": "sk-secret-123456"})
    assert entry["api_key_set"] is True
    assert entry["api_key_hint"] == "…3456"
    assert "sk-secret" not in json.dumps(entry)

    # Reload from disk -> data persists.
    reloaded = _svc(tmp_path)
    listed = reloaded.list_endpoints()
    assert len(listed) == 1
    assert listed[0]["name"] == "本地端"

    updated = reloaded.update_endpoint(entry["id"], {"name": "改名端", "model": "qwen3:8b"})
    assert updated["name"] == "改名端" and updated["model"] == "qwen3:8b"
    # Omitted api_key keeps the original secret.
    assert updated["api_key_set"] is True

    # api_key "" clears the secret; None keeps it.
    reloaded.update_endpoint(entry["id"], {"api_key": ""})
    assert reloaded.get_endpoint(entry["id"])["api_key_set"] is False
    reloaded.update_endpoint(entry["id"], {"api_key": "sk-other-9999"})
    assert reloaded.get_endpoint(entry["id"])["api_key_hint"] == "…9999"

    removed = reloaded.remove_endpoint(entry["id"])
    assert removed["removed"] == entry["id"]
    assert reloaded.list_endpoints() == []


def test_corrupt_storage_is_backed_up_and_falls_back(tmp_path: Path) -> None:
    bad = tmp_path / "endpoints.json"
    bad.write_text("{not json", encoding="utf-8")
    svc = _svc(tmp_path)
    assert svc.list_endpoints() == []
    backups = list(tmp_path.glob("endpoints.json.corrupt-*"))
    assert len(backups) == 1
    # After fallback, a save writes a clean empty table.
    svc.add_endpoint({"name": "端", "base_url": "http://127.0.0.1:9000"})
    data = json.loads(bad.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1 and len(data["endpoints"]) == 1


def test_url_and_security_validation(tmp_path: Path) -> None:
    svc = _svc(tmp_path)

    with pytest.raises(EndpointError, match="名称不能为空"):
        svc.add_endpoint({"name": " ", "base_url": "http://127.0.0.1:1"})
    with pytest.raises(EndpointError, match="http://"):
        svc.add_endpoint({"name": "x", "base_url": "ftp://127.0.0.1:1"})
    with pytest.raises(EndpointError, match="用户名或密码"):
        svc.add_endpoint({"name": "x", "base_url": "http://user:pass@127.0.0.1:1"})
    with pytest.raises(EndpointError, match="公网"):
        svc.add_endpoint({"name": "公网", "base_url": "https://api.example.com/v1"})
    with pytest.raises(EndpointError, match="protocol"):
        svc.add_endpoint({"name": "x", "base_url": "http://127.0.0.1:1", "protocol": "gemini"})
    with pytest.raises(EndpointError, match="timeout_seconds"):
        svc.add_endpoint({"name": "x", "base_url": "http://127.0.0.1:1", "timeout_seconds": 999})

    # Private LAN + loopback + local suffixes are allowed without opt-in.
    for url in ("http://192.168.1.20:11434", "http://10.0.0.5:8080", "http://llama.box.local:8081", "http://localhost:8081"):
        svc.add_endpoint({"name": f"端-{url}", "base_url": url})

    # Public host opted in explicitly.
    public = svc.add_endpoint({"name": "公网允许", "base_url": "https://api.example.com/v1", "allow_remote": True})
    assert public["allow_remote"] is True

    # Duplicate name rejected.
    with pytest.raises(EndpointError, match="已存在"):
        svc.add_endpoint({"name": "公网允许", "base_url": "http://127.0.0.1:9999"})


def test_secret_redaction_in_views_and_headers(tmp_path: Path) -> None:
    svc = _svc(tmp_path)
    entry = svc.add_endpoint(
        {
            "name": "脱敏",
            "base_url": "http://127.0.0.1:8081",
            "api_key": "sk-abcdefgh",
            "headers": {"Authorization": "Bearer token-xyz", "X-Custom": "keep-me"},
        }
    )
    payload = json.dumps(svc.list_endpoints())
    assert "token-xyz" not in payload and "sk-abcdefgh" not in payload
    assert entry["headers"]["Authorization"] == "••••"
    assert entry["headers"]["X-Custom"] == "keep-me"

    # reveal_secret only used internally; default view never carries the key.
    view = svc.get_endpoint(entry["id"])
    assert "api_key" not in view
    reveal = svc.get_endpoint(entry["id"], reveal_secret=True)
    assert reveal["api_key"] == "sk-abcdefgh"


def test_probe_success_openai_and_ollama_formats(tmp_path: Path) -> None:
    captured: dict[str, Any] = {}

    def fake_probe(record: dict[str, Any], timeout: int) -> dict[str, Any]:
        captured["record"] = record
        captured["timeout"] = timeout
        return {"ok": True, "models": ["model-a", "model-b"], "latency_ms": 12, "error": None, "status_code": 200}

    svc = _svc(tmp_path, probe_fn=fake_probe)
    entry = svc.add_endpoint({"name": "探测端", "base_url": "http://127.0.0.1:8081/v1"})
    result = svc.probe(entry["id"])
    assert result["ok"] is True and result["models"] == ["model-a", "model-b"]
    assert captured["timeout"] == 5
    # models refreshed onto the record.
    assert svc.get_endpoint(entry["id"])["models"] == ["model-a", "model-b"]

    # Service-level OpenAI / Ollama body parsing.
    assert EndpointService._extract_models({"data": [{"id": "m1"}, {"id": "m2"}]}) == ["m1", "m2"]
    assert EndpointService._extract_models({"models": [{"name": "ollama-m"}]}) == ["ollama-m"]


def test_probe_failure_and_disabled_endpoint(tmp_path: Path) -> None:
    def fail_probe(record: dict[str, Any], timeout: int) -> dict[str, Any]:
        return {"ok": False, "models": [], "latency_ms": 3, "error": "无法连接：ConnectError", "status_code": None}

    svc = _svc(tmp_path, probe_fn=fail_probe)
    entry = svc.add_endpoint({"name": "失败端", "base_url": "http://127.0.0.1:8081"})
    result = svc.probe(entry["id"])
    assert result["ok"] is False and "ConnectError" in result["error"]
    assert svc.get_endpoint(entry["id"])["status"] == "offline"

    svc.set_enabled(entry["id"], False)
    disabled = svc.probe(entry["id"])
    assert disabled["ok"] is False and "停用" in disabled["error"]
    assert svc.get_endpoint(entry["id"])["status"] == "disabled"

    with pytest.raises(EndpointError, match="不存在"):
        svc.probe("missing-id")


def test_preset_export_redacted_by_default(tmp_path: Path) -> None:
    svc = _svc(tmp_path)
    svc.add_endpoint({"name": "预设端", "base_url": "http://127.0.0.1:8081", "api_key": "sk-preset-654321"})
    preset = svc.export_preset()
    assert preset["kind"] == "local-ai-hub.endpoints"
    assert "api_key" not in preset["endpoints"][0]
    assert preset["endpoints"][0]["api_key_set"] is True

    secret_preset = svc.export_preset(include_secrets=True)
    assert secret_preset["endpoints"][0]["api_key"] == "sk-preset-654321"
    assert preset["endpoints"][0]["api_key_hint"] == "…4321"


def test_import_merge_keeps_existing_secret(tmp_path: Path) -> None:
    svc = _svc(tmp_path)
    entry = svc.add_endpoint({"name": "合并端", "base_url": "http://127.0.0.1:8081", "api_key": "sk-original-111"})

    # Preset carries no api_key for the matched endpoint.
    preset = {
        "schema_version": 1,
        "kind": "local-ai-hub.endpoints",
        "endpoints": [
            {"id": entry["id"], "name": "合并端改名", "base_url": "http://127.0.0.1:8082", "protocol": "openai"},
            {"name": "新端", "base_url": "http://127.0.0.1:9000"},
        ],
    }
    result = svc.import_preset(preset, mode="merge")
    assert len(result["added"]) == 1
    assert result["updated"] == [entry["id"]]
    merged = svc.get_endpoint(entry["id"])
    assert merged["name"] == "合并端改名" and merged["api_key_set"] is True
    # Original secret preserved because the preset had no key.
    assert svc.get_endpoint(entry["id"], reveal_secret=True)["api_key"] == "sk-original-111"
    assert len(svc.list_endpoints()) == 2


def test_import_replace_and_dry_run(tmp_path: Path) -> None:
    svc = _svc(tmp_path)
    svc.add_endpoint({"name": "旧端", "base_url": "http://127.0.0.1:8001"})
    preset = {
        "schema_version": 1,
        "kind": "local-ai-hub.endpoints",
        "endpoints": [{"name": "替换端", "base_url": "http://127.0.0.1:9001"}],
    }
    dry = svc.import_preset(preset, mode="replace", dry_run=True)
    assert dry["dry_run"] is True and len(svc.list_endpoints()) == 1
    assert dry["backup"] is None

    result = svc.import_preset(preset, mode="replace")
    assert result["backup"] is not None
    names = [e["name"] for e in svc.list_endpoints()]
    assert names == ["替换端"]


def test_import_invalid_preset_rejected_without_write(tmp_path: Path) -> None:
    svc = _svc(tmp_path)
    svc.add_endpoint({"name": "保留端", "base_url": "http://127.0.0.1:8001"})
    invalid = {"kind": "local-ai-hub.endpoints", "endpoints": [{"name": "坏", "base_url": "https://public.example.com"}]}
    report = svc.validate_preset(invalid)
    assert report["valid"] is False and report["errors"]
    with pytest.raises(EndpointError, match="校验失败"):
        svc.import_preset(invalid)
    # Original untouched.
    assert [e["name"] for e in svc.list_endpoints()] == ["保留端"]

    with pytest.raises(EndpointError, match="kind"):
        svc.import_preset({"kind": "other", "endpoints": []})


def test_atomic_write_leaves_no_tmp(tmp_path: Path) -> None:
    svc = _svc(tmp_path)
    svc.add_endpoint({"name": "原子", "base_url": "http://127.0.0.1:8081"})
    leftovers = list(tmp_path.glob("*.tmp"))
    assert leftovers == []
    assert (tmp_path / "endpoints.json").exists()
