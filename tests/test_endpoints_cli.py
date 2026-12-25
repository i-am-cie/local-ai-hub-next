"""CLI tests for the endpoints sub-command (offline)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.ecosystem_cli import cmd_endpoints, register
from local_ai_hub.lifecycle.services.endpoints import EndpointService


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    register(sub)
    return parser


def _run(parser: argparse.ArgumentParser, argv: list[str], data_dir: Path) -> int:
    args = parser.parse_args(argv)
    args.data_dir = str(data_dir)
    return cmd_endpoints(args)


def _service(data_dir: Path) -> EndpointService:
    return EndpointService(data_dir)


def test_list_empty_and_add_no_probe(tmp_path: Path) -> None:
    parser = _parser()
    assert _run(parser, ["endpoints", "list", "--json"], tmp_path) == 0
    assert _service(tmp_path).list_endpoints() == []

    add_args = [
        "endpoints",
        "add",
        "--name",
        "CLI 端",
        "--url",
        "http://127.0.0.1:8081/v1",
        "--api-key",
        "sk-cli-555",
        "--no-probe",
        "--json",
    ]
    assert _run(parser, add_args, tmp_path) == 0
    listed = _service(tmp_path).list_endpoints()
    assert len(listed) == 1 and listed[0]["api_key_set"] is True
    assert "sk-cli" not in json.dumps(listed)


def test_probe_with_injected_offline_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_probe(self: EndpointService, record: dict[str, Any], timeout: int) -> dict[str, Any]:
        return {"ok": True, "models": ["cli-model"], "latency_ms": 5, "error": None, "status_code": 200}

    monkeypatch.setattr(EndpointService, "_default_probe", fake_probe)
    parser = _parser()
    _run(parser, ["endpoints", "add", "--name", "探测端", "--url", "http://127.0.0.1:8082", "--no-probe"], tmp_path)

    assert _run(parser, ["endpoints", "probe", "--json"], tmp_path) == 0
    entry = _service(tmp_path).list_endpoints()[0]
    assert entry["last_probe"]["ok"] is True
    assert entry["last_probe"]["models"] == ["cli-model"]


def test_export_and_import_roundtrip(tmp_path: Path) -> None:
    parser = _parser()
    _run(parser, ["endpoints", "add", "--name", "导出端", "--url", "http://127.0.0.1:8083", "--no-probe"], tmp_path)

    export_file = tmp_path / "preset.json"
    assert _run(parser, ["endpoints", "export", "--output", str(export_file)], tmp_path) == 0
    preset = json.loads(export_file.read_text(encoding="utf-8"))
    assert preset["kind"] == "local-ai-hub.endpoints"

    import_args = ["endpoints", "import", "--input", str(export_file), "--mode", "replace", "--json"]
    assert _run(parser, import_args, tmp_path) == 0
    assert len(_service(tmp_path).list_endpoints()) == 1


def test_invalid_input_returns_nonzero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    parser = _parser()
    bad_file = tmp_path / "bad.json"
    bad_file.write_text("not json", encoding="utf-8")
    assert _run(parser, ["endpoints", "import", "--input", str(bad_file)], tmp_path) == 2
    assert "JSON" in capsys.readouterr().err

    assert _run(parser, ["endpoints", "add", "--name", "公网", "--url", "https://api.example.com/v1"], tmp_path) == 2


def test_update_enable_disable_remove(tmp_path: Path) -> None:
    parser = _parser()
    add_args = ["endpoints", "add", "--name", "管理端", "--url", "http://127.0.0.1:8084", "--no-probe", "--json"]
    _run(parser, add_args, tmp_path)
    endpoint_id = _service(tmp_path).list_endpoints()[0]["id"]

    assert _run(parser, ["endpoints", "update", "--id", endpoint_id, "--model", "m-x", "--json"], tmp_path) == 0
    assert _service(tmp_path).get_endpoint(endpoint_id)["model"] == "m-x"

    assert _run(parser, ["endpoints", "disable", "--id", endpoint_id, "--json"], tmp_path) == 0
    assert _service(tmp_path).get_endpoint(endpoint_id)["status"] == "disabled"

    assert _run(parser, ["endpoints", "enable", "--id", endpoint_id, "--json"], tmp_path) == 0
    assert _service(tmp_path).get_endpoint(endpoint_id)["status"] != "disabled"

    assert _run(parser, ["endpoints", "remove", "--id", endpoint_id, "--json"], tmp_path) == 0
    assert _service(tmp_path).list_endpoints() == []


def test_plain_text_output_and_error_branches(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    parser = _parser()
    assert _run(parser, ["endpoints", "list"], tmp_path) == 0
    assert "暂无登记" in capsys.readouterr().out

    assert (
        _run(
            parser,
            ["endpoints", "add", "--name", "文本端", "--url", "http://127.0.0.1:8085/v1", "--no-probe"],
            tmp_path,
        )
        == 0
    )
    assert "已登记端点" in capsys.readouterr().out
    endpoint_id = _service(tmp_path).list_endpoints()[0]["id"]
    assert _run(parser, ["endpoints", "list"], tmp_path) == 0
    assert "共 1 个端点" in capsys.readouterr().out

    assert _run(parser, ["endpoints", "update", "--id", endpoint_id, "--name", "文本端改名"], tmp_path) == 0
    assert "已更新端点" in capsys.readouterr().out
    assert _run(parser, ["endpoints", "disable", "--id", endpoint_id], tmp_path) == 0
    assert "已停用" in capsys.readouterr().out
    assert _run(parser, ["endpoints", "enable", "--id", endpoint_id], tmp_path) == 0
    assert "已启用" in capsys.readouterr().out

    preset_path = tmp_path / "plain-preset.json"
    assert _run(parser, ["endpoints", "export", "--output", str(preset_path)], tmp_path) == 0
    assert "已脱敏" in capsys.readouterr().out
    assert _run(parser, ["endpoints", "export", "--include-secrets", "--output", str(preset_path)], tmp_path) == 0
    assert "含明文密钥" in capsys.readouterr().out
    assert _run(parser, ["endpoints", "export"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["endpoints"]

    assert _run(parser, ["endpoints", "import", "--input", str(preset_path), "--dry-run"], tmp_path) == 0
    assert "校验通过" in capsys.readouterr().out
    assert _run(parser, ["endpoints", "import", "--input", str(preset_path)], tmp_path) == 0
    assert "已导入" in capsys.readouterr().out

    def fake_probe(self: EndpointService, record: dict[str, Any], timeout: int) -> dict[str, Any]:
        return {"ok": True, "models": ["m1", "m2"], "latency_ms": 7, "error": None, "status_code": 200}

    monkeypatch.setattr(EndpointService, "_default_probe", fake_probe)
    assert _run(parser, ["endpoints", "probe", "--id", endpoint_id], tmp_path) == 0
    assert "在线（2 个模型，7 ms）" in capsys.readouterr().out
    assert _run(parser, ["endpoints", "probe"], tmp_path) == 0
    assert "在线（2 个模型" in capsys.readouterr().out

    assert _run(parser, ["endpoints", "remove", "--id", endpoint_id], tmp_path) == 0
    assert "已移除端点" in capsys.readouterr().out

    assert _run(parser, ["endpoints", "add", "--name", "缺地址"], tmp_path) == 2
    assert "add 需要" in capsys.readouterr().err
    assert _run(parser, ["endpoints", "update", "--name", "缺 id"], tmp_path) == 2
    assert "update 需要" in capsys.readouterr().err
    assert _run(parser, ["endpoints", "update", "--id", "x"], tmp_path) == 2
    assert "至少提供一个" in capsys.readouterr().err
    assert _run(parser, ["endpoints", "remove"], tmp_path) == 2
    assert "remove 需要" in capsys.readouterr().err
    assert _run(parser, ["endpoints", "enable"], tmp_path) == 2
    assert "enable 需要" in capsys.readouterr().err
    assert _run(parser, ["endpoints", "disable"], tmp_path) == 2
    assert "disable 需要" in capsys.readouterr().err
    assert _run(parser, ["endpoints", "import"], tmp_path) == 2
    assert "import 需要" in capsys.readouterr().err

    from local_ai_hub import ecosystem_cli

    assert ecosystem_cli.cmd_endpoints(argparse.Namespace(endpoint_command="bogus", data_dir=str(tmp_path))) == 2
    assert "未知的端点子命令" in capsys.readouterr().err
    assert ecosystem_cli._probe_summary(None) == "未探测"
    assert ecosystem_cli._probe_summary({"ok": False, "error": "超时"}) == "失败：超时"
    assert ecosystem_cli._probe_summary({"ok": False}) == "失败：未知错误"
