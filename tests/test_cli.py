"""CLI smoke tests: no real long-running scan, no network."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from local_ai_hub.cli import main


def test_main_module_entrypoint(monkeypatch: pytest.MonkeyPatch) -> None:
    import runpy

    import local_ai_hub.cli as cli

    called: list[object] = []
    monkeypatch.setattr(cli, "main", lambda argv=None: called.append(argv) or 0)
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("local_ai_hub.__main__", run_name="__main__")
    assert exc.value.code == 0
    assert called == [None]


def test_cli_tiers_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--data-dir", str(tmp_path), "tiers", "--json"])
    assert rc == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    plans = data["tiers"]
    assert [p["tier"]["id"] for p in plans] == ["easy", "balanced", "hard", "extreme"]
    for plan in plans:
        assert plan["summary"]["category_count"] >= 6


def test_cli_single_tier_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--data-dir", str(tmp_path), "tiers", "--tier", "extreme", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["tier"]["id"] == "extreme"
    assert "all_local_roster" in data


def test_cli_models_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--data-dir", str(tmp_path), "models", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["count"] == 29
    assert data["models"][0]["id"]
    assert data["models"][0]["fit_by_tier"]
    assert "fit_by_tier" not in data["models"][0]["fit"]


def test_cli_sync_not_configured(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--data-dir", str(tmp_path), "sync", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "not_configured"


def test_cli_sync_error_exit_code_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "test-key-123456")
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    rc = main(["--data-dir", str(tmp_path), "sync", "--json"])
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "error"
    assert data["updated"] is False


def test_cli_scan_json_empty_root(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "empty_models"
    root.mkdir()
    rc = main(["--data-dir", str(tmp_path), "scan", "--root", str(root), "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["count"] == 0
    assert data["roots"][0]["path"] == str(root)


def test_cli_accepts_data_dir_after_subcommand(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["models", "--data-dir", str(tmp_path), "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["count"] == 29

    root = tmp_path / "empty_models"
    root.mkdir()
    rc = main(["scan", "--data-dir", str(tmp_path), "--roots", str(root), "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["roots"][0]["path"] == str(root)


def test_cli_models_rejects_unknown_tier(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--data-dir", str(tmp_path), "models", "--tier", "bogus"])
    assert exc.value.code == 2


def test_cli_models_rejects_unknown_category(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--data-dir", str(tmp_path), "models", "--category", "bogus"])
    assert exc.value.code == 2


def test_cli_scan_roots_requires_paths_and_existing_dirs(tmp_path: Path, capsys) -> None:
    assert main(["--data-dir", str(tmp_path), "scan", "--roots"]) == 2
    assert "--roots 需要至少一个目录" in capsys.readouterr().err
    assert main(["--data-dir", str(tmp_path), "scan", "--roots", str(tmp_path / "missing")]) == 2
    assert "目录不存在" in capsys.readouterr().err
    file_path = tmp_path / "file.txt"
    file_path.write_text("x", encoding="utf-8")
    assert main(["--data-dir", str(tmp_path), "scan", "--roots", str(file_path)]) == 2
    assert "不是目录" in capsys.readouterr().err


def test_cli_scan_text_warns_when_truncated(tmp_path: Path, capsys, monkeypatch) -> None:
    inventory = {
        "count": 800,
        "truncated": True,
        "total_size_gb": 10.0,
        "duration_ms": 12.5,
        "by_category": {"text": 800},
        "installed_models": [],
        "unmatched_count": 0,
        "unmatched": [],
    }
    _fake_service_cls(monkeypatch, scan_local=lambda roots=None: inventory)
    assert main(["--data-dir", str(tmp_path), "scan"]) == 0
    out = capsys.readouterr().out
    assert "结果超过上限" in out and "已按体积保留最大的 800 项" in out


def test_cli_scan_roots_persists_and_prints_roots(tmp_path: Path, capsys) -> None:
    root = tmp_path / "models"
    root.mkdir()
    weight = root / "qwen35.gguf"
    with weight.open("wb") as handle:
        handle.truncate(12 * 1024 * 1024)
    (tmp_path / "local_overrides.json").write_text(
        json.dumps({"local_match": {"qwen3.5-4b": ["qwen35.gguf"]}}), encoding="utf-8"
    )
    assert main(["--data-dir", str(tmp_path), "scan", "--roots", str(root)]) == 0
    out = capsys.readouterr().out
    assert "扫描根目录" in out and str(root) in out
    cache = tmp_path / "scan_cache.json"
    assert cache.exists()
    assert json.loads(cache.read_text(encoding="utf-8"))["count"] == 1

    assert main(["--data-dir", str(tmp_path), "models", "--installed-only", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 1


def test_cli_scan_prints_configured_env_roots_without_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "env_models"
    root.mkdir()
    monkeypatch.setenv("LAH_MODEL_ROOTS", str(root))
    assert main(["--data-dir", str(tmp_path), "scan"]) == 0
    out = capsys.readouterr().out
    assert "扫描根目录:" in out
    assert str(root.resolve()) in out
    assert "未配置" not in out


def test_cli_catalog_reset_restores_builtin(tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    import copy

    from local_ai_hub.catalog import ModelCatalog
    from local_ai_hub.config import AppPaths
    from local_ai_hub.supabase_sync import save_remote_cache

    paths = AppPaths.resolve(data_dir=tmp_path)
    base = ModelCatalog(paths.catalog_file)
    payload = copy.deepcopy(base.data)
    payload["version"] = base.version + 1
    save_remote_cache(
        paths,
        {"version": payload["version"], "updated_at": "2026-12-18", "payload": payload},
    )
    assert main(["--data-dir", str(tmp_path), "catalog", "reset", "--json"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["status"] == "reset"
    assert body["cache_removed"] is True
    assert body["catalog_source"] == "builtin"
    assert body["local_version"] == base.version
    assert not paths.remote_catalog_file.exists()


def test_configure_logging_respects_env_and_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    import logging

    from local_ai_hub.config import configure_logging

    monkeypatch.setenv("LAH_LOG_LEVEL", "DEBUG")
    assert configure_logging() == logging.DEBUG
    assert logging.getLogger("local_ai_hub").level == logging.DEBUG
    monkeypatch.setenv("LAH_LOG_LEVEL", "not-a-level")
    assert configure_logging() == logging.INFO
    assert logging.getLogger("local_ai_hub").level == logging.INFO


def test_cli_scan_empty_result_prints_setup_hint(tmp_path: Path, capsys, monkeypatch) -> None:
    inventory = {
        "count": 0,
        "roots": [],
        "errors": ["permission denied"],
        "installed_models": [],
        "total_size_gb": 0.0,
        "duration_ms": 1.0,
        "by_category": {},
        "unmatched_count": 0,
        "unmatched": [],
        "truncated": False,
    }
    _fake_service_cls(monkeypatch, scan_local=lambda roots=None, **kwargs: inventory)
    assert main(["--data-dir", str(tmp_path), "scan"]) == 0
    out = capsys.readouterr().out
    assert "LAH_MODEL_ROOTS" in out and "local_overrides.json" in out
    assert "permission denied" in out


def test_cli_tiers_text_shows_planning_basis_and_all_warnings(tmp_path: Path, capsys, monkeypatch) -> None:
    plan = {
        "tier": {
            "id": "extreme",
            "name": "榨干",
            "english": "Extreme",
            "strategy": "全力",
            "risk": "高",
            "latency": "慢",
        },
        "summary": {
            "category_count": 6,
            "covered_categories": 5,
            "total_model_size_gb": 10.0,
            "local_ready_count": 0,
            "planning_basis": {"ram_note": "按总内存规划", "disk_note": "判定基于 D 盘"},
            "warnings": ["可用内存偏低"],
        },
        "categories": [
            {
                "category": "text",
                "name": "文本对话",
                "primary": {
                    "model": {"name": "Demo", "quant": "Q4", "size_gb": 4.0},
                    "fit": {"fit_label": "理想", "warnings": ["警告一", "警告二"]},
                    "installed": False,
                },
                "alternatives": [],
            },
            {
                "category": "audio",
                "name": "语音",
                "primary": None,
                "alternatives": [],
                "note": "目录里没有该类可下载条目",
            },
        ],
        "all_local_roster": [],
    }
    _fake_service_cls(monkeypatch, tier=lambda tier_id: plan)
    assert main(["--data-dir", str(tmp_path), "tiers", "--tier", "extreme"]) == 0
    out = capsys.readouterr().out
    assert "规划基准" in out and "按总内存规划" in out and "判定基于 D 盘" in out
    assert "警告一" in out and "警告二" in out
    assert "目录里没有该类可下载条目" in out


def test_cli_serve_rejects_wildcard_allow_host(tmp_path: Path, capsys) -> None:
    assert main(["--data-dir", str(tmp_path), "serve", "--host", "0.0.0.0", "--allow-host", "*"]) == 2
    assert "通配" in capsys.readouterr().err


def test_version_script_matches_project_metadata(capsys: pytest.CaptureFixture[str]) -> None:
    import importlib.util

    script = Path(__file__).resolve().parent.parent / "scripts" / "check_version.py"
    spec = importlib.util.spec_from_file_location("check_version", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    from local_ai_hub.config import APP_VERSION

    assert module.main([APP_VERSION]) == 0
    assert "版本一致" in capsys.readouterr().out
    assert module.main([]) == 0
    assert "版本一致" in capsys.readouterr().out
    assert module.main(["9.9.9"]) == 1


def _fake_service_cls(monkeypatch, **methods):
    import local_ai_hub.cli as cli

    class FakeService:
        def __init__(self, paths=None, auto_scan=False):
            self.paths = paths

        def __getattr__(self, name):
            return methods[name]

    monkeypatch.setattr(cli, "HubService", FakeService)


def test_fmt_hardware_and_env_text() -> None:
    from local_ai_hub.cli import _fmt_env, _fmt_hardware

    hw = {
        "hostname": "demo-pc",
        "os": "Windows",
        "os_version": "11",
        "cpu": {"model": "Test CPU", "physical_cores": 8, "logical_cores": 16},
        "memory": {"total_gb": 16.0, "available_gb": 9.0},
        "accelerator": {
            "primary_gpu": "RTX 5060",
            "vram_total_gb": 8.0,
            "vram_free_gb": 6.0,
            "cuda_version": "12.9",
        },
        "disks": [{"mount": "C:\\", "free_gb": 100.0, "total_gb": 512.0}],
    }
    text = _fmt_hardware(hw)
    assert "demo-pc" in text and "Test CPU" in text and "C:\\" in text
    assert "未检测到" not in text
    assert "未检测到" in _fmt_hardware({})

    env = {
        "tools": [
            {"name": "Python", "status": "ready", "version": "3.13", "path": "C:/python.exe"},
            {"name": "Docker", "status": "missing", "version": None, "path": None, "hint": "可选"},
        ]
    }
    env_text = _fmt_env(env)
    assert "✓ Python" in env_text and "✗ Docker" in env_text and "可选" in env_text


def test_module_entrypoint_runs(capsys, monkeypatch) -> None:
    import runpy

    monkeypatch.setattr("sys.argv", ["local-ai-hub", "--version"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("local_ai_hub", run_name="__main__")
    assert exc.value.code == 0
    assert "Local AI Hub" in capsys.readouterr().out


def test_cli_doctor_text_and_json(tmp_path: Path, capsys, monkeypatch) -> None:
    hw = {"hostname": "h", "os": "Windows", "os_version": "11", "cpu": {}, "memory": {}, "accelerator": {}, "disks": []}
    env = {"tools": [], "ready_count": 0}
    _fake_service_cls(
        monkeypatch,
        hardware=lambda refresh=False: hw,
        environment=lambda refresh=False: env,
    )
    assert main(["--data-dir", str(tmp_path), "doctor"]) == 0
    out = capsys.readouterr().out
    assert "=== 硬件 ===" in out and "=== 工具链 ===" in out and "已就绪: 0/0" in out
    assert main(["--data-dir", str(tmp_path), "doctor", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["hardware"]["hostname"] == "h"


def test_cli_scan_text_with_hits_and_unmatched(tmp_path: Path, capsys, monkeypatch) -> None:
    inventory = {
        "count": 2,
        "total_size_gb": 10.0,
        "duration_ms": 12.5,
        "by_category": {"text": 1, "other": 1},
        "installed_models": [
            {
                "model_name": "Qwen3.5-9B",
                "local_size_gb": 6.0,
                "matched_files": ["a.gguf", "b.gguf"],
            }
        ],
        "unmatched_count": 1,
        "unmatched": [{"name": "mystery", "size_gb": 3.0, "category": "other"}],
    }
    _fake_service_cls(monkeypatch, scan_local=lambda roots=None: inventory)
    assert main(["--data-dir", str(tmp_path), "scan"]) == 0
    out = capsys.readouterr().out
    assert "扫描完成：2 个模型单元" in out
    assert "分类: other=1, text=1" in out
    assert "✓ Qwen3.5-9B" in out and "未匹配条目: 1" in out and "mystery" in out


def test_cli_tiers_text(tmp_path: Path, capsys) -> None:
    assert main(["--data-dir", str(tmp_path), "tiers"]) == 0
    out = capsys.readouterr().out
    assert "【省心 · Easy】" in out or "策略:" in out
    assert "覆盖:" in out
    assert main(["--data-dir", str(tmp_path), "tiers", "--tier", "extreme"]) == 0
    single = capsys.readouterr().out
    assert "策略:" in single and "覆盖:" in single


def test_cli_models_text_flags(tmp_path: Path, capsys, monkeypatch) -> None:
    data = {
        "catalog_version": 2,
        "catalog_updated_at": "2026-12-17",
        "count": 1,
        "models": [
            {
                "id": "demo-model",
                "category": "text",
                "size_gb": 4.2,
                "release": "2026-12",
                "quant": "Q4_K_M",
                "installed": True,
                "is_new": True,
                "fit": {"fit_label": "理想"},
            }
        ],
    }
    _fake_service_cls(monkeypatch, list_models=lambda **kwargs: data)
    assert main(["--data-dir", str(tmp_path), "models"]) == 0
    out = capsys.readouterr().out
    assert "目录 v2（2026-12-17）· 1 个模型" in out
    assert "demo-model" in out and "本机" in out and "NEW" in out


def test_cli_sync_text_and_export(tmp_path: Path, capsys, monkeypatch) -> None:
    assert main(["--data-dir", str(tmp_path), "sync"]) == 0
    out = capsys.readouterr().out
    assert "[not_configured]" in out and "本地目录 v" in out

    calls = {"scan": 0}

    class Fake:
        def __init__(self, paths=None, auto_scan=False):
            pass

        def scan_local(self):
            calls["scan"] += 1

        def write_plan(self, output, redact=True):
            calls["redact"] = redact
            return str(tmp_path / output)

    import local_ai_hub.cli as cli

    monkeypatch.setattr(cli, "HubService", Fake)
    target = tmp_path / "plan-out.json"
    assert main(["--data-dir", str(tmp_path), "export", "--scan", "--output", str(target)]) == 0
    assert calls["scan"] == 1
    assert calls["redact"] is True
    assert "已导出脱敏配置方案" in capsys.readouterr().out
    assert main(["--data-dir", str(tmp_path), "export", "--raw", "--output", str(target)]) == 0
    assert calls["redact"] is False
    assert "未脱敏" in capsys.readouterr().out


def test_cli_serve_host_guard_and_uvicorn(tmp_path: Path, capsys, monkeypatch) -> None:
    import sys
    import types

    import local_ai_hub.cli as cli

    runs = []

    class FakeUvicorn(types.ModuleType):
        def run(self, app, host, port, log_level):
            runs.append((host, port, log_level))

    monkeypatch.setitem(sys.modules, "uvicorn", FakeUvicorn("uvicorn"))
    created = []
    tokens = []
    svc_scan_flags: list[bool] = []

    class FakeHubService:
        def __init__(self, paths=None, auto_scan=False):
            svc_scan_flags.append(auto_scan)

        def wait_for_auto_scan(self, timeout=1.0):
            pass

        def wait_for_auto_sync(self, timeout=1.0):
            pass

    monkeypatch.setattr(cli, "HubService", FakeHubService)

    def fake_create_app(service=None, allowed_hosts=None, auth_token=None):
        created.append(allowed_hosts)
        tokens.append(auth_token)
        return object()

    monkeypatch.setattr(cli, "create_app", fake_create_app)

    # Non-loopback host without --allow-host is rejected by main's error handler.
    assert main(["--data-dir", str(tmp_path), "serve", "--host", "0.0.0.0"]) == 2
    assert "--allow-host" in capsys.readouterr().err

    assert main(["--data-dir", str(tmp_path), "serve", "--host", "127.0.0.1", "--port", "9999"]) == 0
    assert runs == [("127.0.0.1", 9999, "info")]
    assert svc_scan_flags[-1] is True  # headless serve scans in the background by default
    assert main(["--data-dir", str(tmp_path), "serve", "--no-scan"]) == 0
    assert svc_scan_flags[-1] is False
    assert created[-1] is None
    # Default security: loopback serve now auto-generates a local token.
    assert isinstance(tokens[-1], str) and len(tokens[-1]) >= 32
    capsys.readouterr()

    # Non-loopback without a token is now refused at startup (exit 2) instead
    # of being allowed through with a warning; create_app is never called.
    assert main(["--data-dir", str(tmp_path), "serve", "--host", "0.0.0.0", "--allow-host", "my-pc.local"]) == 2
    rejected = capsys.readouterr()
    assert "令牌" in rejected.err
    # create_app was not called for the rejected non-loopback startup.
    assert len(tokens) >= 2 and all(tokens)
    capsys.readouterr()

    assert (
        main(
            [
                "--data-dir",
                str(tmp_path),
                "serve",
                "--host",
                "0.0.0.0",
                "--allow-host",
                "my-pc.local",
                "--token",
                "cli-token-123",
            ]
        )
        == 0
    )
    assert tokens[-1] == "cli-token-123"
    out = capsys.readouterr()
    assert "API 令牌已启用" in out.out
    assert "cli-token-123" not in out.out


def test_catalog_bump_checker() -> None:
    import importlib.util

    script = Path(__file__).resolve().parent.parent / "scripts" / "check_catalog_bump.py"
    spec = importlib.util.spec_from_file_location("check_catalog_bump", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    base = {"version": 1, "updated_at": "2026-12-17", "models": []}
    assert module.needs_bump(base, copy.deepcopy(base)) is False
    changed = copy.deepcopy(base)
    changed["updated_at"] = "2026-12-18"
    assert module.needs_bump(base, changed) is True
    bumped = copy.deepcopy(changed)
    bumped["version"] = 2
    assert module.needs_bump(base, bumped) is False
    assert module.needs_bump({"version": "bad"}, changed) is True
    assert module.needs_bump(base, {"version": None}) is True
    assert module.main(["--base", "no-such-ref", "--file", "missing.json"]) == 1


def test_publish_catalog_digest_is_key_order_stable() -> None:
    import importlib.util

    script = Path(__file__).resolve().parent.parent / "scripts" / "publish_catalog.py"
    spec = importlib.util.spec_from_file_location("publish_catalog", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.catalog_digest({"a": 1, "b": [2]}) == module.catalog_digest({"b": [2], "a": 1})
    assert module.catalog_digest({"a": 1}) != module.catalog_digest({"a": 2})


def test_publish_catalog_load_rejects_untrusted_remote_sources(tmp_path: Path) -> None:
    import importlib.util

    script = Path(__file__).resolve().parent.parent / "scripts" / "publish_catalog.py"
    spec = importlib.util.spec_from_file_location("publish_catalog_load", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    catalog = json.loads(Path(module.DEFAULT_CATALOG).read_text(encoding="utf-8"))
    catalog["models"][0]["source_url"] = "http://huggingface.co/org/repo"
    bad = tmp_path / "bad-catalog.json"
    bad.write_text(json.dumps(catalog), encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        module.load_catalog(bad)
    assert "https" in str(exc.value) or "trusted" in str(exc.value)
    # The bundled catalog itself passes the same trusted-source gate.
    assert module.load_catalog(Path(module.DEFAULT_CATALOG))["version"] >= 7


def test_publish_catalog_refuses_same_version_payload_change(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.util
    import sys
    import types

    script = Path(__file__).resolve().parent.parent / "scripts" / "publish_catalog.py"
    spec = importlib.util.spec_from_file_location("publish_catalog_flow", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    catalog = json.loads(Path(module.DEFAULT_CATALOG).read_text(encoding="utf-8"))
    local = copy.deepcopy(catalog)
    remote = copy.deepcopy(catalog)
    remote["models"][0]["name"] = "Remote Different Name"

    posts = []

    class FakeResp:
        status_code = 201

        def raise_for_status(self):
            return None

        def json(self):
            return [{"version": remote["version"], "payload": remote}]

    class FakeHttpx(types.ModuleType):
        class HTTPError(Exception):
            pass

        @staticmethod
        def get(*args, **kwargs):
            return FakeResp()

        @staticmethod
        def post(*args, **kwargs):
            posts.append(kwargs)
            return FakeResp()

    fake = FakeHttpx("httpx")
    monkeypatch.setitem(sys.modules, "httpx", fake)
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-role-key-123456")

    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(local, ensure_ascii=False), encoding="utf-8")
    rc = module.main(["--file", str(path)])
    assert rc == 1
    assert "摘要不同" in capsys.readouterr().err
    assert posts == []

    # Explicit --force is the documented escape hatch.
    rc = module.main(["--file", str(path), "--force"])
    assert rc == 0
    assert len(posts) == 1

    # Dry-run does not require credentials or network.
    monkeypatch.delenv("SUPABASE_URL")
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY")
    assert module.main(["--file", str(path), "--dry-run"]) == 0
    assert module.main(["--file", str(path)]) == 2
