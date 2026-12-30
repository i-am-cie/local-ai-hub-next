"""Regression tests for the 2026-12-30 diagnostic batch 1 (security & truthfulness)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_hub import fsutil
from local_ai_hub.drama import h3_tela, workflow_graph
from local_ai_hub.drama.adapters import TelaH3Provider
from local_ai_hub.drama.providers import ProviderError
from local_ai_hub.drama.service import DramaService
from local_ai_hub.drama.store import DramaStore
from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.core.store import ModelStore
from local_ai_hub.lifecycle.services.agent_mode import AgentModeService
from local_ai_hub.lifecycle.services.backup import BackupService
from local_ai_hub.lifecycle.services.coding_tools import CodingToolsService
from local_ai_hub.lifecycle.services.diagnostics import _redact_diagnostic_text
from local_ai_hub.lifecycle.services.endpoints import EndpointService
from local_ai_hub.lifecycle.services.external_mcp import ExternalMcpService
from local_ai_hub.lifecycle.services.settings_service import SettingsService


# ----------------------------------------------------------------- P0-3 multi-process
def _hold_lock_subprocess(lock_name: str, data_dir: Path) -> subprocess.Popen[str]:
    code = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from local_ai_hub.lifecycle.deploy.task_ownership import OwnershipManager\n"
        "m = OwnershipManager(Path(sys.argv[1]))\n"
        "lock = m.acquire_deployment(sys.argv[2])\n"
        "assert lock is not None\n"
        "print('LOCKED', flush=True)\n"
        "time.sleep(60)\n"
    )
    env = dict(os.environ)
    src = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.Popen(
        [sys.executable, "-c", code, str(data_dir), lock_name],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdout is not None
    line = proc.stdout.readline().strip()
    if line != "LOCKED":
        detail = proc.stderr.read() if proc.stderr else line
        proc.kill()
        raise AssertionError(detail)
    return proc


def test_drama_startup_reconcile_skips_task_owned_by_another_process(tmp_path: Path) -> None:
    data_dir = tmp_path / "drama"
    store = DramaStore(data_dir)
    starter = DramaService(data_dir=data_dir)
    project = starter.create_project({"title": "并发对账", "genre": "urban", "logline": "x"})
    task_id = "tsk_0123456789"
    store.save_task(
        {
            "id": task_id,
            "project_id": project["id"],
            "kind": "full",
            "status": "running",
            "progress": None,  # corrupt legacy payload must not crash startup
            "created_at": "2026-12-30T00:00:00Z",
        }
    )
    proc = _hold_lock_subprocess(f"drama-task-{task_id}", data_dir)
    try:
        second = DramaService(data_dir=data_dir)
        assert second.store.load_task(task_id)["status"] == "running"
    finally:
        proc.kill()
        proc.wait(timeout=10)
        time.sleep(0.3)
    third = DramaService(data_dir=data_dir)
    failed = third.store.load_task(task_id)
    assert failed["status"] == "failed"
    assert isinstance(failed["progress"], dict)
    assert failed["progress"]["percent"] == 100


def test_agent_mode_recover_skips_task_owned_by_another_process(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    base = data_dir / "agent_mode"
    base.mkdir(parents=True)
    tasks = {
        "tasks": [
            {
                "id": "agent-live",
                "status": "running",
                "timeline": [],
                "updated_at": "2026-12-30T00:00:00Z",
            }
        ]
    }
    (base / "tasks.json").write_text(json.dumps(tasks), encoding="utf-8")
    paths = SimpleNamespace(root=tmp_path, data_dir=data_dir, skills_dir=tmp_path / "skills")
    container = SimpleNamespace(paths=paths)
    proc = _hold_lock_subprocess("agent-agent-live", data_dir)
    try:
        service = AgentModeService(container)
        assert service._tasks["agent-live"]["status"] == "running"
    finally:
        proc.kill()
        proc.wait(timeout=10)
        time.sleep(0.3)
    recovered = AgentModeService(container)
    assert recovered._tasks["agent-live"]["status"] == "paused"


# ----------------------------------------------------------------- P1-1/P1-2 masks + ACL
def test_secret_masks_and_url_userinfo() -> None:
    assert fsutil.mask_secret("sk-local-secret-1234") == "••••1234"
    assert fsutil.mask_secret("") == ""
    env = fsutil.mask_env({"ANTHROPIC_API_KEY": "sk-ant-secret-9999", "BLENDER_HOST": "127.0.0.1"})
    assert env == {"ANTHROPIC_API_KEY": "••••9999", "BLENDER_HOST": "127.0.0.1"}
    assert fsutil.redact_url_userinfo("http://user:pass@proxy.local:8080") == "http://***@proxy.local:8080"


def test_coding_tools_overview_never_echoes_plaintext_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path / "data")
    settings = SettingsService(paths.settings_file)
    key = "sk-unit-secret-abcd9876"
    settings.update({"coding_tools": {"api_key": key, "server_url": "http://127.0.0.1:8765"}})
    store = ModelStore(paths.db_path)
    service = CodingToolsService(paths, store, settings)
    monkeypatch.setattr(service, "server_snapshot", lambda: {})
    monkeypatch.setattr(service, "local_text_models", lambda: [])
    overview = service.overview()
    text = json.dumps(overview, ensure_ascii=False)
    assert key not in text
    server = overview["server"]
    assert server["api_key"] == ""
    assert server["api_key_set"] is True
    assert server["api_key_hint"] == "••••9876"


def test_external_mcp_overview_masks_env_and_private_files(tmp_path: Path) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path / "data")
    service = ExternalMcpService(paths, SettingsService(paths.settings_file))
    added = service.add_server(
        {
            "name": "Demo",
            "transport": "stdio",
            "command": "python",
            "args": ["-m", "demo"],
            "env": {"DEMO_TOKEN": "tok-super-secret-7788", "DEMO_HOST": "127.0.0.1"},
        }
    )
    text = json.dumps(added, ensure_ascii=False)
    assert "tok-super-secret-7788" not in text
    assert added["env"]["DEMO_TOKEN"] == "••••7788"
    state_file = paths.data_dir / "external_mcp.json"
    assert state_file.is_file()
    if os.name == "nt":
        acl = subprocess.run(["icacls", str(state_file)], capture_output=True, text=True, check=False).stdout
        assert "BUILTIN\\Users" not in acl and "Everyone" not in acl


def test_settings_and_endpoints_private_atomic_acl_on_windows(tmp_path: Path) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path / "data")
    settings = SettingsService(paths.settings_file)
    settings.update({"network": {"proxy": "http://user:secretpass@127.0.0.1:7890"}})
    assert paths.settings_file.is_file()
    assert not list(paths.data_dir.glob("*.json.tmp"))
    endpoints = EndpointService(paths)
    endpoints.add_endpoint(
        {"name": "本地", "base_url": "http://127.0.0.1:8080/v1", "api_key": "sk-endpoint-secret-4321"}
    )
    export_plain = json.dumps(endpoints.export_preset(include_secrets=False), ensure_ascii=False)
    assert "sk-endpoint-secret-4321" not in export_plain
    endpoints_file = paths.data_dir / "endpoints.json"
    assert endpoints_file.is_file()
    if os.name == "nt":
        for target in (paths.settings_file, endpoints_file):
            acl = subprocess.run(["icacls", str(target)], capture_output=True, text=True, check=False).stdout
            assert "BUILTIN\\Users" not in acl and "Everyone" not in acl


def test_backup_export_redacts_proxy_credentials_and_hardens_file(tmp_path: Path) -> None:
    paths = AppPaths.resolve(data_dir=tmp_path / "data")
    settings = SettingsService(paths.settings_file)
    settings.update(
        {
            "network": {"proxy": "http://alice:topsecret@127.0.0.1:7890"},
            "community": {"proxy": "socks5://bob:pw12345@127.0.0.1:1080"},
            "security": {"api_token": "api-secret-token-5555"},
        }
    )
    backup = BackupService(paths, settings, ModelStore(paths.db_path))
    bundle = backup.export_bundle(redact=True)
    text = json.dumps(bundle, ensure_ascii=False, default=str)
    assert "topsecret" not in text and "pw12345" not in text
    assert "api-secret-token-5555" not in text
    assert "http://***@127.0.0.1:7890" in text
    assert (
        _redact_diagnostic_text("proxy=http://alice:topsecret@127.0.0.1:7890", [])
        == "proxy=http://***@127.0.0.1:7890"
    )
    out = tmp_path / "backup.json"
    backup.export_to_file(out, redact=True)
    text_file = out.read_text(encoding="utf-8")
    assert "topsecret" not in text_file and "api-secret-token-5555" not in text_file
    if os.name == "nt":
        acl = subprocess.run(["icacls", str(out)], capture_output=True, text=True, check=False).stdout
        assert "BUILTIN\\Users" not in acl and "Everyone" not in acl


def test_loopback_cli_auto_generates_private_api_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from local_ai_hub.lifecycle import cli as lifecycle_cli

    captured: dict[str, Any] = {}

    def fake_run(target: str, **kwargs: Any) -> None:
        captured.update(kwargs)
        captured["target"] = target

    monkeypatch.setattr("uvicorn.run", fake_run)
    monkeypatch.setattr("webbrowser.open", lambda *a, **k: True)
    rc = lifecycle_cli.main(["--no-browser", "--port", "8877", "--data-dir", str(tmp_path / "data")])
    assert rc == 0 and captured.get("target") is not None
    settings_file = tmp_path / "data" / "settings.json"
    data = json.loads(settings_file.read_text(encoding="utf-8"))
    token = data["security"]["api_token"]
    assert len(token) >= 32
    assert data["security"]["api_token_auto_generated"] is True
    out = capsys.readouterr().out
    assert token not in out and "#token=" not in out
    if os.name == "nt":
        acl = subprocess.run(["icacls", str(settings_file)], capture_output=True, text=True, check=False).stdout
        assert "BUILTIN\\Users" not in acl and "Everyone" not in acl


# ----------------------------------------------------------------- P0-2 H3/tela + fail closed
def test_tela_command_builder_uses_measured_nvfp4_recipe(tmp_path: Path) -> None:
    cmd = h3_tela.build_render_command(
        tela_exe="tela.exe",
        checkpoint=Path("models/minimax-h3-ref2va-nvfp4.safetensors"),
        ref_image=tmp_path / "ref.png",
        prompt_path=tmp_path / "prompt.txt",
        output_path=tmp_path / "out.mp4",
    )
    joined = " ".join(cmd)
    assert cmd[1] == "render"
    assert "--quant dit=nvfp4" in joined
    assert "minimax_h3_ref2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors:1:branch" in cmd
    assert "--vram-budget 8gb" in joined and "--spark on" in joined
    assert "--size 960x544" in joined and "--frames 107" in joined
    assert "--steps 4" in joined and "--cfg 1.0" in joined
    assert "wan" not in joined.lower() and "ltx" not in joined.lower()
    with pytest.raises(h3_tela.TelaUnavailableError):
        h3_tela.build_render_command(
            tela_exe="tela.exe",
            checkpoint="old_int8.safetensors",
            ref_image="a.png",
            prompt_path="p.txt",
            output_path="o.mp4",
        )


def test_tela_provider_fails_closed_and_rejects_placeholder_keyframe(tmp_path: Path) -> None:
    service = DramaService(data_dir=tmp_path / "drama")
    provider = TelaH3Provider(service.providers)
    project = service.create_project({"title": "失败关闭", "genre": "urban", "logline": "x"})
    shot = {
        "id": "s1",
        "stages": {"keyframe": {"artifact": {"kind": "svg", "path": "a.svg", "simulated": True}}},
    }
    with pytest.raises(ProviderError, match="占位|失败关闭|不可用|关键帧"):
        provider.execute(
            {"project_id": project["id"], "shot": shot, "prompt": "镜头推进", "image": "a.svg"}
        )


def test_legacy_fallback_workflow_is_never_submitted_as_real_product() -> None:
    src = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "local_ai_hub"
        / "drama"
        / "data"
        / "workflow_packs.json"
    )
    packs = json.loads(src.read_text(encoding="utf-8"))["items"]
    for pack in packs:
        if pack.get("id") in {"comfyui-minimax-i2v", "comfyui-seedvr2-upscale"}:
            assert "fallback_workflow" not in pack
    pack = {
        "id": "legacy-fallback",
        "name": "legacy",
        "stage": "video",
        "workflow": {},
        "fallback_workflow": {
            "1": {"class_type": "LoadImage"},
            "2": {"class_type": "ImageScale"},
            "3": {"class_type": "SaveImage"},
        },
    }
    graph, report = workflow_graph.resolve_pack_graph(pack)
    assert graph == {}
    assert report["fallback_used"] is True and report["simulated"] is True
    assert any("失败关闭" in err for err in report["errors"])
