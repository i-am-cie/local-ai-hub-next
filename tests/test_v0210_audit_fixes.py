"""v0.21.0 external-distribution audit remediation regression tests (non-GUI)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub import instance
from local_ai_hub.config import APP_VERSION
from local_ai_hub.drama import workflow_graph
from local_ai_hub.lifecycle.core.hardware import HardwareSnapshot
from local_ai_hub.lifecycle.core.recommender import Recommender
from local_ai_hub.lifecycle.services import community_ai

ROOT = Path(__file__).resolve().parents[1]


def _snapshot(*, vram: float = 0.0, ram: float = 0.0, cuda: bool = False) -> HardwareSnapshot:
    return HardwareSnapshot(
        captured_at="2026-12-25T00:00:00+00:00",
        hostname="test-host",
        os_name="Windows",
        os_version="11",
        architecture="AMD64",
        python_version="3.12",
        cpu={"physical_cores": 8, "logical_cores": 16},
        memory={"total_gb": ram, "available_gb": ram},
        gpus=[],
        disks=[{"mount": "E:", "free_gb": 300.0, "total_gb": 500.0}],
        accelerator={"has_cuda": cuda, "vram_total_gb": vram, "vram_free_gb": vram},
    )


def _model() -> dict[str, Any]:
    return {
        "id": "demo-text",
        "name": "Demo Text",
        "category": "text",
        "runtime": "ollama",
        "size_gb": 4.0,
        "min_vram_gb": 4.0,
        "recommended_vram_gb": 6.0,
        "min_ram_gb": 8.0,
        "recommended_ram_gb": 12.0,
        "min_disk_gb": 4.0,
        "quality_score": 80,
        "speed_score": 70,
        "support_level": "ready",
    }


class _EmptyCatalog:
    def models(self) -> list[dict[str, Any]]:
        return []


def test_missing_hardware_info_never_claims_ideal_fit() -> None:
    """P2-12: empty/unknown hardware probe must degrade the badge wording."""
    ev = Recommender(_EmptyCatalog()).evaluate_model(_model(), _snapshot(vram=0.0, ram=0.0, cuda=False))
    assert ev["hardware_known"] is False
    assert ev["fit_label"] == "适配未确认（未检测到硬件）"
    assert "极佳" not in ev["fit_label"]

    known = Recommender(_EmptyCatalog()).evaluate_model(_model(), _snapshot(vram=8.0, ram=16.0, cuda=True), 100.0)
    assert known["hardware_known"] is True
    assert known["fit"] == "ideal"
    assert known["fit_label"] == "极佳适配"


def test_release_manifest_puts_github_first_and_updater_uses_get_only() -> None:
    """P2-16: CDN short links may 404 on HEAD; GitHub canonical must come first."""
    release_src = (ROOT / "scripts" / "release_security.py").read_text(encoding="utf-8")
    assert "download_urls: list[str] = [canonical_url]" in release_src
    update_src = (ROOT / "src" / "local_ai_hub" / "app_update.py").read_text(encoding="utf-8")
    assert 'method="HEAD"' not in update_src
    assert 'client.stream("GET"' in update_src


@pytest.mark.parametrize("pack_id", ["comfyui-minimax-i2v", "comfyui-seedvr2-upscale"])
def test_blueprint_dependent_packs_have_bundled_fallback_without_comfy(pack_id: str) -> None:
    """P1-7（v0.30.3 起改为失败关闭）: 无本地 blueprint 时不造假兜底图。"""
    data = json.loads(
        (ROOT / "src" / "local_ai_hub" / "drama" / "data" / "workflow_packs.json").read_text(encoding="utf-8")
    )
    pack = next(item for item in data["items"] if item["id"] == pack_id)
    assert not pack.get("fallback_workflow"), f"{pack_id} must not embed a fake PNG fallback"
    graph, report = workflow_graph.resolve_pack_graph(pack, None)
    assert not graph, f"{pack_id} must fail closed without a blueprint/workflow"
    assert report.get("valid") is False
    assert report.get("errors"), report
    assert any("未绑定" in str(e) or "工作流" in str(e) for e in report.get("errors") or [])
    assert report.get("fallback_used") in (None, False)
    assert report.get("simulated") in (None, False)


def test_community_ai_acl_is_tightened_and_backups_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """P2-4: key-bearing config restricts ACL and cleans legacy .bak files."""
    calls: list[list[str]] = []

    class _Completed:
        returncode = 0

    def fake_run(args: list[str], **kwargs: Any) -> _Completed:
        calls.append(list(args))
        return _Completed()

    monkeypatch.setattr(community_ai.subprocess, "run", fake_run)
    monkeypatch.setattr(community_ai, "_is_windows", lambda: True)
    monkeypatch.setenv("USERNAME", "demo-user")
    secret_file = tmp_path / "community_ai.json"
    secret_file.write_text('{"api_key":"sk-demo"}', encoding="utf-8")
    community_ai._restrict_file_acl(secret_file)
    assert calls and calls[0][0] == "icacls"
    assert "/inheritance:r" in calls[0]
    assert any("demo-user:(F)" in part for part in calls[0])

    # Migration leaves no plaintext backup behind.
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    svc = community_ai.CommunityAIService.__new__(community_ai.CommunityAIService)
    svc.config_file = data_dir / "community_ai.json"
    svc._legacy_config_file = data_dir / "lifecycle" / "community_ai.json"
    legacy = svc._legacy_config_file
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text('{"provider":"openai","api_key":"sk-legacy"}', encoding="utf-8")
    stale_bak = legacy.with_suffix(".json.bak")
    stale_bak.write_text('{"api_key":"sk-old"}', encoding="utf-8")
    svc._migrate_legacy_config()
    svc._cleanup_legacy_backups()
    assert svc.config_file.exists()
    assert not legacy.exists()
    assert not stale_bak.exists()
    assert not list(legacy.parent.glob("community_ai.json*.bak"))


def test_instance_pid_reuse_multi_window_and_dev_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """P2-13: reused PID is rejected, all windows restored, dev fallback is narrow."""
    candidates = [(101, 4242, "Local AI Hub"), (102, 4242, "Local AI Hub — 工作台"), (103, 9999, "Local AI Hub ...")]
    selected, skipped = instance._select_instance_windows(
        candidates,
        target_pid=4242,
        target_started_at=1000.0,
        process_start_fn=lambda pid: 1001.0,
    )
    assert [hwnd for hwnd, *_ in selected] == [101, 102]
    assert [hwnd for hwnd, *_ in skipped] == [103]

    # Same PID number but a newer process (PID reuse) must be rejected.
    selected_reused, skipped_reused = instance._select_instance_windows(
        candidates,
        target_pid=4242,
        target_started_at=1000.0,
        process_start_fn=lambda pid: 2000.0,
    )
    assert selected_reused == []
    assert len(skipped_reused) == 3

    # Sidecar missing: accept packaged exe and source python, reject foreign apps.
    images = {1: "LocalAIHub.exe", 2: "python.exe", 3: "Doubao.exe", 4: "chrome.exe"}
    sel, skip = instance._select_instance_windows(
        [(11, 1, "Local AI Hub"), (12, 2, "Local AI Hub"), (13, 3, "Local AI Hub"), (14, 4, "Local AI Hub")],
        target_pid=None,
        image_name_fn=lambda pid: images[pid],
    )
    assert [hwnd for hwnd, *_ in sel] == [11, 12]
    assert [hwnd for hwnd, *_ in skip] == [13, 14]

    calls: list[tuple[str, int, int]] = []

    class _User32:
        def IsIconic(self, hwnd: int) -> bool:
            return hwnd == 102

        def IsWindowVisible(self, hwnd: int) -> bool:
            return True

        def ShowWindowAsync(self, hwnd: int, cmd: int) -> bool:
            calls.append(("show", hwnd, cmd))
            return True

        def BringWindowToTop(self, hwnd: int) -> bool:
            calls.append(("top", hwnd, 0))
            return True

        def SetForegroundWindow(self, hwnd: int) -> bool:
            calls.append(("fg", hwnd, 0))
            return True

    restored = instance._restore_window_handles(_User32(), selected)
    assert restored == 2
    assert ("show", 101, 5) in calls and ("show", 102, 9) in calls
    assert ("fg", 101, 0) in calls and ("fg", 102, 0) in calls


def test_public_docs_are_sanitized_and_current() -> None:
    """P1-3/P1-4/P1-9/P2-9/P2-10: public docs contain no personal paths and match v0.21.0."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"LocalAIHub-Setup-{APP_VERSION}.exe" in readme
    assert "SmartScreen" in readme and "Get-FileHash" in readme
    assert f"releases/download/v{APP_VERSION}/LocalAIHub-Setup-{APP_VERSION}.exe" in readme
    assert f"releases/tag/v{APP_VERSION}" in readme
    assert "开箱即用模板生态" not in readme
    assert "开箱即用" not in readme or "模板" not in readme.split("开箱即用", 1)[1][:10]
    assert "docs/screenshots/" not in readme
    assert "v0.21.0 界面截图" not in readme
    bug_template = (ROOT / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml").read_text(encoding="utf-8")
    feature_template = (ROOT / ".github" / "ISSUE_TEMPLATE" / "feature_request.yml").read_text(encoding="utf-8")
    assert "placeholder: 0.3.0" not in bug_template
    assert "Web 服务 / 前端页面" not in feature_template
    assert "Supabase 同步" not in feature_template
    cloud_doc = (ROOT / "docs" / "CLOUD.md").read_text(encoding="utf-8")
    assert "用户项目 ref" not in cloud_doc
    assert "未远程应用" not in cloud_doc
    assert "本机无 Supabase 管理凭据" not in cloud_doc

    docs = [ROOT / "README.md", ROOT / "CHANGELOG.md", ROOT / "SECURITY.md", *sorted((ROOT / "docs").glob("*.md"))]
    forbidden = (
        "187" + "44",
        "D:\\" + "桌面",
        "D:/" + "AItools",
        "D:/" + "ComfyUI",
        "D:/" + "llm/llama-win",
        "sb_" + "publishable_",
    )
    for path in docs:
        text = path.read_text(encoding="utf-8", errors="ignore")
        for token in forbidden:
            assert token not in text, f"{path.name} still contains personal token {token!r}"
    assert not (ROOT / "docs" / "local-assets-audit.md").exists() or "local-assets-audit" in (
        ROOT / ".gitignore"
    ).read_text(encoding="utf-8")


def test_tts_default_endpoint_matches_probe_port() -> None:
    """P2-8: voice dialog and provider probing share one default port constant."""
    from local_ai_hub.drama import providers

    assert providers.TTS_DEFAULT_ENDPOINT.startswith("http://127.0.0.1:")
    port = providers.TTS_DEFAULT_ENDPOINT.rsplit(":", 1)[1].rstrip("/")
    assert int(port) in providers.TTS_PROBE_PORTS["IndexTTS"]


def test_hf_source_carries_proxy_hint() -> None:
    """P2-3: Hugging Face failure explains proxy requirement."""
    from local_ai_hub.lifecycle.services.community import BUILTIN_SOURCES

    hf = next(s for s in BUILTIN_SOURCES if s["id"] == "hf_trending")
    assert "代理" in str(hf.get("note") or "")
    assert "代理" in Path(ROOT / "src" / "local_ai_hub" / "lifecycle" / "services" / "community.py").read_text(
        encoding="utf-8"
    )
