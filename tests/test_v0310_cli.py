"""V0.310 CLI behavior tests.

Focus: real ``local-ai-hub`` user-visible success / cancel / refusal / error
paths of ``src/local_ai_hub/cli.py`` that the existing ``test_cli*.py`` suite
does not exercise. All collaborators are fakes: no network, no real service,
no real installation/update, and no writes outside ``tmp_path``.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub import cli
from local_ai_hub.app_update import AppUpdateError
from local_ai_hub.online_update import OnlineUpdateError

# --------------------------------------------------------------------------- #
# Fakes and helpers
# --------------------------------------------------------------------------- #


class _FakeService:
    """HubService stand-in; methods are injected via a plain dict."""

    def __init__(self, paths: Any = None, auto_scan: bool = False, background_sync: bool = True) -> None:
        self.paths = paths
        self._methods: dict[str, Any] = {}

    def bind(self, methods: dict[str, Any]) -> None:
        self._methods = methods

    def wait_for_auto_scan(self, timeout: float = 1.0) -> None:
        return None

    def wait_for_auto_sync(self, timeout: float = 1.0) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        if name in self._methods:
            return self._methods[name]
        raise AttributeError(name)


def _install_service(
    monkeypatch: pytest.MonkeyPatch,
    methods: dict[str, Any] | None = None,
    *,
    raise_on_init: BaseException | None = None,
) -> type[_FakeService]:
    """Patch ``cli.HubService`` with a configurable fake."""

    methods = dict(methods or {})

    class Service(_FakeService):
        def __init__(self, paths: Any = None, auto_scan: bool = False, background_sync: bool = True) -> None:
            self.paths = paths
            self.bind(methods)
            if raise_on_init is not None:
                raise raise_on_init

    monkeypatch.setattr(cli, "HubService", Service)
    return Service


class _LegacyService:
    """Service constructor without ``background_sync`` support (triggers the TypeError fallback)."""

    def __init__(self, paths: Any = None) -> None:
        self.paths = paths
        self._methods: dict[str, Any] = {}

    def bind(self, methods: dict[str, Any]) -> None:
        self._methods = methods

    def __getattr__(self, name: str) -> Any:
        if name in self._methods:
            return self._methods[name]
        raise AttributeError(name)


def _install_legacy_service(monkeypatch: pytest.MonkeyPatch, methods: dict[str, Any]) -> None:
    class Service(_LegacyService):
        def __init__(self, paths: Any = None) -> None:
            self.paths = paths
            self.bind(methods)

    monkeypatch.setattr(cli, "HubService", Service)


class _FakeOnboarding:
    """Onboarding wizard stand-in."""

    def __init__(self, methods: dict[str, Any]) -> None:
        self._methods = methods
        self.advisor = types.SimpleNamespace(tier_defs=lambda: self._methods.get("tier_defs", []))

    def __getattr__(self, name: str) -> Any:
        if name in self._methods:
            return self._methods[name]
        raise AttributeError(name)


class _FakeContainer:
    """Lifecycle container stand-in returned by ``build_lifecycle_container``."""

    def __init__(self, *, onboarding: Any = None, external_mcp: Any = None, paths: Any = None) -> None:
        self.onboarding = onboarding
        self.external_mcp = external_mcp
        self.paths = paths
        self.settings: dict[str, Any] = {}
        self.store: Any = None
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _install_container(monkeypatch: pytest.MonkeyPatch, container: _FakeContainer) -> None:
    def _build(_paths: Any) -> _FakeContainer:
        return container

    monkeypatch.setattr("local_ai_hub.lifecycle_bridge.build_lifecycle_container", _build)


def _run(argv: list[str], tmp_path: Path) -> int:
    return cli.main(["--data-dir", str(tmp_path), *argv])


# --------------------------------------------------------------------------- #
# main() top-level error handling
# --------------------------------------------------------------------------- #


def test_main_returns_2_when_command_raises_generic_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(**_kwargs: Any) -> None:
        raise RuntimeError("service exploded")

    _install_service(monkeypatch, {"hardware": boom})
    assert _run(["doctor"], tmp_path) == 2
    captured = capsys.readouterr()
    assert "错误: service exploded" in captured.err


def test_main_returns_130_on_keyboard_interrupt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(**_kwargs: Any) -> None:
        raise KeyboardInterrupt

    _install_service(monkeypatch, {"hardware": interrupt})
    assert _run(["doctor"], tmp_path) == 130
    # KeyboardInterrupt must not be turned into the generic "错误:" stderr line.
    assert "错误:" not in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# serve
# --------------------------------------------------------------------------- #


def _patch_uvicorn_and_app(monkeypatch: pytest.MonkeyPatch, runs: list[Any], apps: list[Any]) -> None:
    class FakeUvicorn(types.ModuleType):
        def run(self, app: Any, host: str, port: int, log_level: str) -> None:
            runs.append((host, port, log_level))

    monkeypatch.setitem(sys.modules, "uvicorn", FakeUvicorn("uvicorn"))

    def fake_create_app(service: Any = None, allowed_hosts: Any = None, auth_token: Any = None) -> Any:
        apps.append(auth_token)
        return object()

    monkeypatch.setattr(cli, "create_app", fake_create_app)


def test_serve_reuses_stored_local_api_token(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[Any] = []
    apps: list[Any] = []
    _patch_uvicorn_and_app(monkeypatch, runs, apps)

    class FakeSettingsService:
        def __init__(self, settings_file: Any) -> None:
            self.settings_file = settings_file

        def get(self) -> dict[str, Any]:
            return {}

        def ensure_local_api_token(self) -> dict[str, str]:
            return {"token": "stored-local-token-42"}

    from local_ai_hub.lifecycle.services import settings_service as settings_mod

    monkeypatch.setattr(settings_mod, "SettingsService", FakeSettingsService)

    _install_service(monkeypatch)
    assert _run(["serve", "--host", "127.0.0.1", "--port", "9811"], tmp_path) == 0
    assert runs == [("127.0.0.1", 9811, "info")]
    assert apps[-1] == "stored-local-token-42"
    out = capsys.readouterr().out
    assert "已启用本机访问令牌" in out and "stored-local-token-42" not in out


def test_serve_generates_random_token_when_settings_token_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[Any] = []
    apps: list[Any] = []
    _patch_uvicorn_and_app(monkeypatch, runs, apps)

    class BrokenSettingsService:
        def __init__(self, settings_file: Any) -> None:
            pass

        def get(self) -> dict[str, Any]:
            return {}

        def ensure_local_api_token(self) -> dict[str, str]:
            raise RuntimeError("settings storage unavailable")

    from local_ai_hub.lifecycle.services import settings_service as settings_mod

    monkeypatch.setattr(settings_mod, "SettingsService", BrokenSettingsService)

    _install_service(monkeypatch)
    assert _run(["serve"], tmp_path) == 0
    assert isinstance(apps[-1], str) and len(apps[-1]) >= 32


# --------------------------------------------------------------------------- #
# scan / tiers / models text branches
# --------------------------------------------------------------------------- #


def test_cli_scan_text_mixed_root_entries(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    inventory = {
        "count": 1,
        "total_size_gb": 4.0,
        "duration_ms": 3.2,
        "roots": [
            {"path": "D:/models", "origin": "env", "disk": {"free_gb": 120.0, "total_gb": 512.0}},
            {"path": "E:/plain-models"},
            "F:/legacy-root",
        ],
        "errors": [],
        "by_category": {"text": 1},
        "installed_models": [],
        "unmatched_count": 0,
        "unmatched": [],
        "truncated": False,
    }
    _install_service(monkeypatch, {"scan_local": lambda roots=None: inventory})
    assert _run(["scan"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "D:/models" in out and "E:/plain-models" in out and "F:/legacy-root" in out
    assert "可用 120.0 GB" in out


def test_cli_tiers_text_without_planning_basis(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = {
        "tier": {"id": "balanced", "name": "均衡", "english": "Balanced", "tagline": "通用"},
        "summary": {
            "category_count": 6,
            "covered_categories": 4,
            "total_model_size_gb": 8.0,
            "local_ready_count": 1,
            "warnings": ["磁盘偏紧"],
        },
        "categories": [
            {
                "name": "语音",
                "primary": None,
                "note": "暂无满足条件的模型",
            }
        ],
    }
    _install_service(monkeypatch, {"tier": lambda tier_id: plan})
    assert _run(["tiers", "--tier", "balanced"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "规划基准" not in out
    assert "暂无满足条件的模型" in out and "磁盘偏紧" in out


def test_cli_models_text_plain_model_without_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    data = {
        "catalog_version": 3,
        "catalog_updated_at": "2026-12-30",
        "count": 1,
        "models": [
            {
                "id": "plain-model",
                "category": "audio",
                "size_gb": 2.1,
                "release": "2026-12",
                "quant": "Q5_K_M",
                "installed": False,
                "is_new": False,
                "fit": {"fit_label": "可用"},
            }
        ],
    }
    _install_service(monkeypatch, {"list_models": lambda **kwargs: data})
    assert _run(["models"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "plain-model" in out
    assert "本机" not in out and "NEW" not in out


def test_cli_service_falls_back_when_constructor_rejects_background_sync(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = {"status": "not_configured", "message": "未配置目录源", "local_version": 5}
    _install_legacy_service(monkeypatch, {"sync_catalog": lambda **kwargs: result})
    assert _run(["sync"], tmp_path) == 0
    assert "[not_configured]" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# catalog: reset / status / test
# --------------------------------------------------------------------------- #


def test_cli_catalog_reset_text_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = {"status": "reset", "message": "已恢复内置目录", "local_version": 7, "catalog_source": "builtin"}
    _install_service(monkeypatch, {"reset_remote_catalog": lambda: result})
    assert _run(["catalog", "reset"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "[reset] 已恢复内置目录" in out and "当前目录 v7" in out and "builtin" in out


def test_cli_catalog_status_rich_state(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    status = {
        "local_catalog_version": 7,
        "local_catalog_updated_at": "2026-12-30",
        "catalog_source_type": "github",
        "catalog_source": "github",
        "priority": ["github", "supabase"],
        "fallback": True,
        "poll_minutes": 15,
        "auto_sync": True,
        "configured": True,
        "url": "https://example.supabase.co",
        "github": {"enabled": True, "raw_url": "https://raw.example/catalog.json"},
        "last_sync": {
            "version": 8,
            "fetched_at": "2026-12-30T10:00:00",
            "source_type": "github",
            "source": "github-main",
            "changes": {"added_count": 3, "removed_count": 1, "changed_count": 2},
        },
        "last_error": "上次同步失败：超时",
        "online_error": "在线更新配置缺失仓库",
        "polling": {"running": True, "attempts": 4, "successes": 3, "throttled": 1},
    }
    _install_service(monkeypatch, {"sync_status": lambda: status})
    assert _run(["catalog", "status"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "最近同步：v8" in out and "新增 3" in out and "下架 1" in out and "变更 2" in out
    assert "最近错误：上次同步失败：超时" in out
    assert "在线更新配置错误：在线更新配置缺失仓库" in out
    assert "轮询线程：运行中" in out and "去抖跳过 1" in out


def test_cli_catalog_status_no_last_sync(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    status = {
        "local_catalog_version": 7,
        "local_catalog_updated_at": "2026-12-30",
        "catalog_source_type": "builtin",
        "github": {},
    }
    _install_service(monkeypatch, {"sync_status": lambda: status})
    assert _run(["catalog", "status", "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["local_catalog_version"] == 7


def test_cli_catalog_test_catches_online_update_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _test(_source: str) -> dict[str, Any]:
        raise OnlineUpdateError("目录源不可用")

    _install_service(monkeypatch, {"test_catalog_source": _test})
    assert _run(["catalog", "test"], tmp_path) == 1
    out = capsys.readouterr().out
    assert "[error]" in out and "目录源不可用" in out


def test_cli_catalog_test_text_results(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = {
        "status": "ok",
        "ok": True,
        "message": "连接正常",
        "results": [
            {"label": "supabase", "status": "ok", "message": "200 OK"},
            {"label": "github", "status": "fallback", "message": "使用缓存"},
        ],
    }
    _install_service(monkeypatch, {"test_catalog_source": lambda source: result})
    assert _run(["catalog", "test"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "连接正常" in out and "supabase" in out and "github" in out


# --------------------------------------------------------------------------- #
# update
# --------------------------------------------------------------------------- #


def test_cli_update_status_rich_payload(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    status = {
        "current_version": "0.30.9",
        "checked": True,
        "checked_at": "2026-12-30T09:00:00",
        "message": "已有新版本",
        "latest": {"version": "0.31.0", "source_label": "GitHub Releases"},
        "last_download": {"path": "D:/updates/app.exe", "sha256_status": "已校验"},
        "install_plan": {"updates_dir": "D:/updates"},
    }
    _install_service(monkeypatch, {"app_update_status": lambda: status})
    assert _run(["update", "status"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "当前版本：v0.30.9" in out and "最新可用版本：v0.31.0" in out
    assert "已下载：D:/updates/app.exe" in out and "更新目录：D:/updates" in out


def test_cli_update_status_checked_off(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_service(monkeypatch, {"app_update_status": lambda: {"current_version": "0.30.9", "message": "空闲"}})
    assert _run(["update", "status"], tmp_path) == 0
    assert "尚未检查" in capsys.readouterr().out


def test_cli_update_check_app_update_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _check(**kwargs: Any) -> dict[str, Any]:
        raise AppUpdateError("更新源不可用")

    _install_service(monkeypatch, {"check_app_update": _check})
    assert _run(["update", "check"], tmp_path) == 1
    assert "错误: 更新源不可用" in capsys.readouterr().err


def test_cli_update_check_report_with_latest_notes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    report = {
        "current_version": "0.30.9",
        "message": "发现新版本",
        "sources": [{"label": "supabase", "status": "ok", "message": "200"}],
        "latest": {
            "version": "0.31.0",
            "source_label": "Supabase",
            "sha256_provided": True,
            "published_at": "2026-12-29",
            "size_bytes": 24 * 1024 * 1024,
            "download_url": "https://example.com/app.exe",
            "release_url": "https://example.com/release",
            "notes": "修复若干问题。",
        },
        "errors": ["github 源超时"],
    }
    _install_service(monkeypatch, {"check_app_update": lambda **kwargs: report})
    assert _run(["update", "check"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "最新可用版本：v0.31.0" in out and "24.00 MB" in out
    assert "更新说明：" in out and "修复若干问题。" in out
    assert "错误：github 源超时" in out


def test_cli_update_download_text_and_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = {
        "status": "downloaded",
        "message": "下载完成",
        "path": "D:/updates/app.exe",
        "sha256": "abc",
        "sha256_status": "已校验",
    }
    _install_service(monkeypatch, {"download_app_update": lambda output_dir=None: result})
    assert _run(["update", "download"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "下载完成" in out and "保存位置：D:/updates/app.exe" in out

    def _download(**kwargs: Any) -> dict[str, Any]:
        raise AppUpdateError("下载链接无效")

    _install_service(monkeypatch, {"download_app_update": _download})
    assert _run(["update", "download"], tmp_path) == 1
    assert "错误: 下载链接无效" in capsys.readouterr().err

    _install_service(
        monkeypatch,
        {
            "download_app_update": lambda output_dir=None: {
                "status": "downloaded",
                "path": "D:/up/app.exe",
                "sha256": "x",
                "sha256_status": "已校验",
            }
        },
    )
    assert _run(["update", "download", "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["path"] == "D:/up/app.exe"


def test_cli_update_install_success_with_instructions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = {
        "status": "ready",
        "ok": True,
        "message": "替换脚本已生成",
        "instructions": ["1. 关闭当前窗口", "2. 运行替换脚本"],
        "script_path": "D:/updates/replace.ps1",
    }
    _install_service(monkeypatch, {"install_app_update": lambda **kwargs: result})
    assert _run(["update", "install", "--confirm"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "替换脚本已生成" in out and "1. 关闭当前窗口" in out and "替换脚本：D:/updates/replace.ps1" in out


def test_cli_update_install_error_exit_code_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _install(**kwargs: Any) -> dict[str, Any]:
        raise AppUpdateError("缺少签名校验")

    _install_service(monkeypatch, {"install_app_update": _install})
    assert _run(["update", "install", "--confirm", "--allow-unverified"], tmp_path) == 2
    assert "错误: 缺少签名校验" in capsys.readouterr().err


def test_cli_update_install_rejected_when_not_ok(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_service(monkeypatch, {"install_app_update": lambda **kwargs: {"ok": False, "message": "校验失败"}})
    assert _run(["update", "install", "--confirm"], tmp_path) == 1
    assert "校验失败" in capsys.readouterr().out


def test_cli_update_unknown_subcommand_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install_service(monkeypatch, {})
    # The parser only accepts status/check/download/install, so simulate an
    # unknown action through the service layer to reach the ValueError branch.
    from local_ai_hub import cli as cli_module

    args = types.SimpleNamespace(update_command="melt", json=False, source="auto")
    with pytest.raises(ValueError, match="未知的 update 子命令"):
        cli_module.cmd_update(args)


@pytest.mark.parametrize(
    "value,expected",
    [
        (True, "未知"),
        (False, "未知"),
        (-5, "未知"),
        (0, "未知"),
        ("128", "未知"),
        (512, "512 B"),
        (2 * 1024 * 1024, "2.00 MB"),
    ],
)
def test_fmt_size_edge_cases(value: Any, expected: str) -> None:
    assert cli._fmt_size(value) == expected


# --------------------------------------------------------------------------- #
# onboard: state / reset / routes / purposes / tier / choice
# --------------------------------------------------------------------------- #


def _onboard_container(methods: dict[str, Any]) -> tuple[_FakeContainer, _FakeOnboarding]:
    onboarding = _FakeOnboarding(methods)
    return _FakeContainer(onboarding=onboarding), onboarding


def test_cli_onboard_state_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = {
        "status": "in_progress",
        "route_id": "drama",
        "step": 2,
        "total_steps": 6,
        "steps": ["硬件体检", "本机检测", "选择路线"],
    }
    container, _ = _onboard_container({"state": lambda: state})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "state"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "引导状态: in_progress" in out and "步骤: 2/6" in out and "选择路线" in out
    assert container.closed is True


def test_cli_onboard_reset_text_and_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    container, _ = _onboard_container({"reset": lambda: {"status": "not_started"}})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "reset"], tmp_path) == 0
    assert "已重置环境引导记录" in capsys.readouterr().out

    assert _run(["onboard", "reset", "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "not_started"


def test_cli_onboard_routes_json_and_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = [
        {
            "id": "light",
            "name": "轻量路线",
            "tagline": "低资源",
            "coverage": {"ready": 1, "total": 4, "required_ready": 1, "required_total": 2},
            "recommended": False,
        }
    ]
    container, _ = _onboard_container({"routes": lambda: routes})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "routes", "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)[0]["id"] == "light"

    assert _run(["onboard", "routes"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "  light" in out and "轻量路线" in out


def test_cli_onboard_purposes_list_text_and_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = {"purposes": ["image"], "recommended_tier": "balanced"}
    purposes = [
        {"id": "image", "name": "图像", "tagline": "文生图", "selected": True},
        {"id": "audio", "name": "音频", "tagline": "语音合成", "selected": False},
    ]
    container, _ = _onboard_container(
        {"state": lambda: state, "purposes": lambda: purposes, "tier_defs": [{"id": "light"}, {"id": "high"}]}
    )
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)

    assert _run(["onboard", "purposes"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "● image" in out and "○ audio" in out and "档位：light / high" in out

    assert _run(["onboard", "purposes", "--json"], tmp_path) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["purposes"] == ["image"] and payload["tiers"] == [{"id": "light"}, {"id": "high"}]


def test_cli_onboard_purposes_set_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    container, _ = _onboard_container({"set_purposes": lambda ids, tier=None: {"purposes": ["drama", "video"]}})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "purposes", "--purposes", "drama,video"], tmp_path) == 0
    assert "已选择用途：drama, video" in capsys.readouterr().out


def test_cli_onboard_tier_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    container, _ = _onboard_container({"set_tier": lambda tier: {"tier": "high"}})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "tier", "--tier", "high"], tmp_path) == 0
    assert "当前档位：high" in capsys.readouterr().out


def test_cli_onboard_choice_requires_component_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    container, _ = _onboard_container({})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "choice"], tmp_path) == 2
    assert "choice 需要 --component-id" in capsys.readouterr().err


def test_cli_onboard_choice_success_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    container, _ = _onboard_container({"set_choice": lambda component_id, option: {"choices": {component_id: option}}})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "choice", "--component", "text", "--option", "local:x", "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["choices"]["text"] == "local:x"


# --------------------------------------------------------------------------- #
# onboard: plan / deploy / complete / verify / cancel / pause
# --------------------------------------------------------------------------- #


_PLAN = {
    "route": {"id": "drama", "name": "漫剧路线"},
    "selected_purpose_ids": ["drama", "image"],
    "tier": {"id": "balanced"},
    "recommended_tier_id": "high",
    "components": [
        {
            "status": "ready",
            "title": "文本大模型",
            "required": True,
            "selected": {"label": "复用本机 · Qwen"},
            "note": "已就绪",
        },
        {
            "status": "manual",
            "title": "3D 生成",
            "required": False,
            "selected": None,
            "note": "暂无自动源",
        },
    ],
    "recommendations": {
        "models": [
            {
                "title": "主模型",
                "component_id": "text",
                "name": "Qwen3",
                "status": "reuse",
                "compat": {"label": "兼容"},
                "compat_label": "兼容",
            },
            {"name": "ImageX", "status": "remote"},
        ],
        "tools": [
            {"name": "ffmpeg", "status": "missing", "required": True, "install": {"command": "apt install ffmpeg"}},
            {"name": "blender", "status": "ready", "required": False, "install": {"url": "https://blender.example"}},
        ],
        "dependencies": [{"name": "cuda", "status": "ok"}, {"id": "tts", "status": "missing"}],
        "reuse": [{"name": "复用模型 A", "component_id": "a"}],
        "skipped": [{"title": "跳过项 B", "component_id": "b"}],
    },
    "totals": {"ready": 1, "deploy": 1, "download_gb": 4.0, "eta_minutes": 12, "disk_free_gb": 120.0},
    "warnings": ["显存偏紧"],
}


def test_cli_onboard_plan_full_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    methods = {"set_tier": lambda tier: {}, "plan": lambda route_id=None, purpose_ids=None: _PLAN}
    container, _ = _onboard_container(methods)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "plan", "--route", "drama", "--tier", "balanced"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "路线：漫剧路线" in out and "用途：drama、image" in out and "档位：balanced" in out
    assert "推荐模型：" in out and "主模型" in out and "兼容" in out
    assert "所需工具：" in out and "ffmpeg" in out and "→ apt install ffmpeg" in out
    assert "依赖：" in out and "复用项：" in out and "跳过项：" in out
    assert "合计：已就绪 1" in out and "显存偏紧" in out


def test_cli_onboard_plan_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    container, _ = _onboard_container({"plan": lambda route_id=None, purpose_ids=None: _PLAN})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "plan", "--purposes", "drama", "--json"], tmp_path) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["route"]["id"] == "drama"


def test_cli_onboard_deploy_requires_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    container, _ = _onboard_container({"state": lambda: {"purposes": [], "route_id": ""}})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "deploy"], tmp_path) == 2
    assert "deploy 需要" in capsys.readouterr().err


def test_cli_onboard_deploy_text_created_skipped_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = {
        "created": [
            {"component_title": "图像模型", "model_name": "ImageX", "deployment_id": "dep-1"},
        ],
        "skipped": [{"name": "复用模型", "reason": "本机已安装"}],
        "errors": [{"name": "音频模型", "error": "磁盘不足"}],
    }
    container, _ = _onboard_container({"deploy": lambda route_id=None, component_id=None, purpose_ids=None: result})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "deploy", "--route", "drama"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "已创建 1 个部署任务" in out and "图像模型" in out and "dep-1" in out
    assert "跳过 复用模型" in out and "失败 音频模型" in out


def test_cli_onboard_complete_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    container, _ = _onboard_container({"complete": lambda route_id=None, force=False: {"completed_forced": True}})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "complete", "--force"], tmp_path) == 0
    assert "已跳过未完成项并强制完成引导" in capsys.readouterr().out


def test_cli_onboard_verify_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    container, _ = _onboard_container({"verify": lambda: {"verified": False}})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "verify"], tmp_path) == 0
    assert "校验未通过" in capsys.readouterr().out


def test_cli_onboard_cancel_and_pause_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    cancel = {"cancelled": [{"deployment_id": "dep-1"}], "errors": []}
    pause = {"paused": [{"deployment_id": "dep-2"}], "errors": []}
    container, _ = _onboard_container(
        {"cancel_deployments": lambda component_id=None: cancel, "pause_deployments": lambda component_id=None: pause}
    )
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "cancel", "--component", "text"], tmp_path) == 0
    assert "已取消 1 个部署任务" in capsys.readouterr().out
    assert _run(["onboard", "pause", "--component", "text"], tmp_path) == 0
    assert "已暂停 1 个部署任务" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# onboard: save / export / import / restore / recheck / report
# --------------------------------------------------------------------------- #


def test_cli_onboard_save_and_export_write_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {"plan": {"plan_id": "plan-123"}, "selected_purpose_ids": ["image"]}
    container, _ = _onboard_container({"save_plan": lambda: payload, "export_plan": lambda: payload})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)

    save_file = tmp_path / "saved.json"
    assert _run(["onboard", "save", "--out", str(save_file)], tmp_path) == 0
    assert "计划已保存：plan-123" in capsys.readouterr().out
    assert json.loads(save_file.read_text(encoding="utf-8"))["plan"]["plan_id"] == "plan-123"

    export_file = tmp_path / "exported.json"
    assert _run(["onboard", "export", "--out", str(export_file)], tmp_path) == 0
    assert "计划已导出：plan-123" in capsys.readouterr().out
    assert export_file.exists()


def test_cli_onboard_import_requires_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    container, _ = _onboard_container({})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "import"], tmp_path) == 2
    assert "import 需要 --in" in capsys.readouterr().err


def test_cli_onboard_import_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "plan.json"
    source.write_text(json.dumps({"plan": {"plan_id": "plan-123"}}), encoding="utf-8")
    container, _ = _onboard_container({"import_plan": lambda payload: {"purposes": ["image"]}})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "import", "--in", str(source)], tmp_path) == 0
    assert "计划已导入。" in capsys.readouterr().out


def test_cli_onboard_restore_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    container, _ = _onboard_container({"restore_plan": lambda: {"purposes": []}})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "restore"], tmp_path) == 0
    assert "已恢复上次保存的计划。" in capsys.readouterr().out


def test_cli_onboard_recheck_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = {"resolved": ["ffmpeg"], "still_missing": ["blender"]}
    container, _ = _onboard_container({"recheck_tools": lambda tool_id=None: result})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "recheck", "--tool", "ffmpeg"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "新就绪：ffmpeg" in out and "仍缺失：blender" in out


def test_cli_onboard_report_model_without_description(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    detected = {
        "hardware": {
            "gpu_name": "RTX 5060",
            "vram_total_gb": 8.0,
            "vram_free_gb": 6.0,
            "ram_total_gb": 15.0,
            "tier_label": "主流级",
        },
        "tools": [],
        "models": [{"category": "text", "name": "Qwen3", "size_gb": 4.0, "role": "文本", "description": None}],
        "totals": {"models": 1, "standalone_models": 1, "size_gb": 4.0, "tools_ready": 0, "tools_total": 0},
    }
    container, _ = _onboard_container({"detect": lambda refresh=False: detected})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["onboard", "report"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "Qwen3" in out
    # No description line should be printed when description is falsy.
    assert "描述" not in out


# --------------------------------------------------------------------------- #
# diagnose
# --------------------------------------------------------------------------- #


def _install_diagnostics(monkeypatch: pytest.MonkeyPatch, report: dict[str, Any]) -> None:
    from local_ai_hub.lifecycle.services import diagnostics as diag_mod

    class FakeDiagnostics:
        def __init__(self, _container: Any) -> None:
            pass

        def run(self, quick: bool = False) -> dict[str, Any]:
            return report

    monkeypatch.setattr(diag_mod, "DiagnosticsService", FakeDiagnostics)


def test_cli_diagnose_detail_hint_and_warn_exit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    report = {
        "overall": "warn",
        "counts": {"ok": 1, "warn": 1, "error": 0, "info": 0},
        "checks": [
            {"title": "Python 运行时", "summary": "版本可用", "status": "ok", "detail": "3.14", "hint": None},
            {
                "title": "磁盘空间",
                "summary": "剩余偏少",
                "status": "warn",
                "detail": "剩余 12 GB",
                "hint": "清理模型缓存",
            },
        ],
    }
    _install_diagnostics(monkeypatch, report)
    container = _FakeContainer(paths=tmp_path)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)

    assert _run(["diagnose", "--quick"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "Python 运行时" in out and "3.14" in out and "建议：清理模型缓存" in out

    assert _run(["diagnose", "--quick", "--fail-on-warn"], tmp_path) == 1
    assert container.closed is True


def test_cli_diagnose_json(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    report = {"overall": "ok", "counts": {"ok": 2, "warn": 0, "error": 0, "info": 1}, "checks": []}
    _install_diagnostics(monkeypatch, report)
    _install_container(monkeypatch, _FakeContainer(paths=tmp_path))
    _install_service(monkeypatch)
    assert _run(["diagnose", "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["overall"] == "ok"


# --------------------------------------------------------------------------- #
# backup: bundle reading and service actions
# --------------------------------------------------------------------------- #


def test_read_bundle_file_validation_errors(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="需要 --input"):
        cli._read_bundle_file(None)

    missing = tmp_path / "nope.json"
    with pytest.raises(ValueError, match="备份文件不存在"):
        cli._read_bundle_file(str(missing))

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="合法 JSON"):
        cli._read_bundle_file(str(bad_json))

    not_object = tmp_path / "list.json"
    not_object.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON 对象"):
        cli._read_bundle_file(str(not_object))


def _install_backup(monkeypatch: pytest.MonkeyPatch, methods: dict[str, Any]) -> None:
    from local_ai_hub.lifecycle.services import backup as backup_mod

    class FakeBackup:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def __getattr__(self, name: str) -> Any:
            return methods[name]

    monkeypatch.setattr(backup_mod, "BackupService", FakeBackup)


def test_cli_backup_export_stdout_json_and_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = {"kind": "local-ai-hub-backup", "redacted": True, "settings": {}}
    _install_backup(monkeypatch, {"export_bundle": lambda redact=True: bundle})
    _install_container(monkeypatch, _FakeContainer(paths=tmp_path))
    _install_service(monkeypatch)
    assert _run(["backup", "export", "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "local-ai-hub-backup"

    assert _run(["backup", "export"], tmp_path) == 0
    assert "local-ai-hub-backup" in capsys.readouterr().out


def test_cli_backup_validate_text_with_errors_and_warnings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = {"valid": False, "errors": ["缺少 kind 字段"], "warnings": ["版本较旧"]}
    _install_backup(monkeypatch, {"validate_bundle": lambda bundle: result})
    _install_container(monkeypatch, _FakeContainer(paths=tmp_path))
    _install_service(monkeypatch)

    source = tmp_path / "bundle.json"
    source.write_text(json.dumps({"kind": "x"}), encoding="utf-8")
    assert _run(["backup", "validate", "--input", str(source)], tmp_path) == 1
    out = capsys.readouterr().out
    assert "校验未通过" in out and "缺少 kind 字段" in out and "版本较旧" in out

    ok_result = {"valid": True, "errors": [], "warnings": []}
    _install_backup(monkeypatch, {"validate_bundle": lambda bundle: ok_result})
    assert _run(["backup", "validate", "--input", str(source), "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["valid"] is True


def test_cli_backup_import_dry_run_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = {
        "changes": {
            "settings_sections": ["coding_tools"],
            "records_added": ["rec-a", "rec-b"],
            "records_updated": ["rec-c"],
        },
        "warnings": ["部分记录冲突"],
    }
    _install_backup(monkeypatch, {"import_bundle": lambda bundle, dry_run=False: result})
    _install_container(monkeypatch, _FakeContainer(paths=tmp_path))
    _install_service(monkeypatch)

    source = tmp_path / "bundle.json"
    source.write_text(json.dumps({"kind": "local-ai-hub-backup"}), encoding="utf-8")
    assert _run(["backup", "import", "--input", str(source), "--dry-run"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "预览（未写入任何数据）" in out and "配置段：coding_tools" in out and "部分记录冲突" in out

    assert _run(["backup", "import", "--input", str(source), "--dry-run", "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["warnings"] == ["部分记录冲突"]


def test_cli_backup_import_success_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = {
        "imported": {
            "settings_sections": ["sec-a", "sec-b"],
            "records_added": ["r1", "r2", "r3"],
            "records_updated": ["r9"],
        },
        "backup_dir": "D:/backups/snapshot",
        "warnings": ["旧记录保留"],
    }
    _install_backup(monkeypatch, {"import_bundle": lambda bundle, dry_run=False: result})
    _install_container(monkeypatch, _FakeContainer(paths=tmp_path))
    _install_service(monkeypatch)

    source = tmp_path / "bundle.json"
    source.write_text(json.dumps({"kind": "local-ai-hub-backup"}), encoding="utf-8")
    assert _run(["backup", "import", "--input", str(source)], tmp_path) == 0
    out = capsys.readouterr().out
    assert "导入完成：配置段 2 个" in out and "恢复前快照：D:/backups/snapshot" in out and "旧记录保留" in out

    assert _run(["backup", "import", "--input", str(source), "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["backup_dir"] == "D:/backups/snapshot"


def test_cli_backup_import_failure_keeps_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from local_ai_hub.lifecycle.services.backup import BackupError

    def _import(_bundle: Any, dry_run: bool = False) -> dict[str, Any]:
        raise BackupError("快照写入失败")

    _install_backup(monkeypatch, {"import_bundle": _import})
    _install_container(monkeypatch, _FakeContainer(paths=tmp_path))
    _install_service(monkeypatch)

    source = tmp_path / "bundle.json"
    source.write_text(json.dumps({"kind": "local-ai-hub-backup"}), encoding="utf-8")
    assert _run(["backup", "import", "--input", str(source)], tmp_path) == 1
    assert "导入失败" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# external-mcp helpers
# --------------------------------------------------------------------------- #


def test_parse_kv_list_errors() -> None:
    with pytest.raises(ValueError, match="KEY=VALUE"):
        cli._parse_kv_list(["no-equals"])
    with pytest.raises(ValueError, match="环境变量名为空"):
        cli._parse_kv_list(["=value"])
    assert cli._parse_kv_list(["FOO=bar", "EMPTY="]) == {"FOO": "bar", "EMPTY": ""}


def test_fmt_probe_ok_and_failure() -> None:
    ok = {
        "ok": True,
        "server_id": "blender",
        "server_name": "Blender MCP",
        "server_version": "1.0",
        "transport": "http",
        "url": "http://127.0.0.1:8765",
        "tools_count": 4,
        "elapsed_ms": 12,
    }
    assert "✓ blender" in cli._fmt_probe(ok) and "4 个工具" in cli._fmt_probe(ok)
    fail = {"ok": False, "server_id": "blender", "error": "连接拒绝"}
    assert "✗ blender" in cli._fmt_probe(fail) and "连接拒绝" in cli._fmt_probe(fail)


# --------------------------------------------------------------------------- #
# external-mcp command
# --------------------------------------------------------------------------- #


class _FakeExternalMcp:
    """External MCP bridge stand-in; the backing dict may be mutated after build."""

    def __init__(self, methods: dict[str, Any]) -> None:
        self._methods = methods

    def __getattr__(self, name: str) -> Any:
        if name in self._methods:
            return self._methods[name]
        raise AttributeError(name)


def _mcp_container(methods: dict[str, Any]) -> tuple[_FakeContainer, _FakeExternalMcp]:
    ext = _FakeExternalMcp(methods)
    return _FakeContainer(external_mcp=ext), ext


def test_cli_external_list_json_and_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    overview = {
        "counts": {"servers": 1, "enabled": 1, "online": 0, "tools": 4},
        "ports": {"http_bridge": False, "blender_socket": False},
        "tool_prefix": "ext",
        "servers": [
            {
                "id": "blender",
                "name": "Blender MCP",
                "status": "offline",
                "transport": "http",
                "tools_count": 4,
                "url": "http://127.0.0.1:8765",
                "last_probe": {"error": "连接拒绝"},
            }
        ],
    }
    container, _ = _mcp_container({"overview": lambda: overview})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)

    assert _run(["external-mcp", "list", "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["servers"] == 1

    assert _run(["external-mcp", "list"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "外部 MCP 服务器 1 个" in out and "上次探测失败：连接拒绝" in out
    assert container.closed is True


def test_cli_external_discover_probe_and_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    discover = {
        "added": [{"id": "blender", "name": "Blender MCP", "transport": "http"}],
        "updated": ["existing-1"],
    }
    ext_methods = {
        "discover": lambda: discover,
        "probe": lambda sid: {"ok": True, "server_id": sid, "tools_count": 3, "elapsed_ms": 9},
    }
    container, _ = _mcp_container(ext_methods)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)

    assert _run(["external-mcp", "discover"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "发现 1 个新服务器，刷新 1 个已有预设" in out
    assert "新增 blender" in out and "刷新 existing-1" in out and "3 个工具" in out


def test_cli_external_discover_json_and_no_probe(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    discover = {"added": [], "updated": []}
    ext_methods = {"discover": lambda: discover}
    container, _ = _mcp_container(ext_methods)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)

    assert _run(["external-mcp", "discover", "--json", "--no-probe"], tmp_path) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["probed"] == [] and payload["discover"]["added"] == []

    assert _run(["external-mcp", "discover", "--no-probe"], tmp_path) == 0
    assert "未发现本机 blender-mcp" in capsys.readouterr().out


def test_cli_external_ports(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ext_methods = {
        "ports": lambda: {"http_bridge": True, "blender_socket": False},
        "local_candidates": lambda: [
            {"id": "blender", "name": "Blender", "url": "http://127.0.0.1:8765", "command": None}
        ],
    }
    container, _ = _mcp_container(ext_methods)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["external-mcp", "ports"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "8765：监听中" in out and "9876：未监听" in out and "本机预设：blender" in out


def test_cli_external_probe_single_ok_and_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = [{"qualified_name": "blender.get_scene", "description": "获取场景"}]
    ext_methods = {
        "probe": lambda sid: {
            "ok": True,
            "server_id": sid,
            "server_name": "Blender",
            "tools_count": 1,
            "elapsed_ms": 5,
        },
        "list_tools": lambda sid: tools,
    }
    container, _ = _mcp_container(ext_methods)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["external-mcp", "probe", "--server", "blender"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "✓ blender" in out and "blender.get_scene" in out

    ext_methods["probe"] = lambda sid: {"ok": False, "server_id": sid, "error": "超时"}
    assert _run(["external-mcp", "probe", "--server", "blender"], tmp_path) == 1
    assert "✗ blender" in capsys.readouterr().out


def test_cli_external_probe_all(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    results = [
        {"ok": True, "server_id": "a", "tools_count": 2, "elapsed_ms": 4},
        {"ok": False, "server_id": "b", "error": "拒绝"},
    ]
    ext_methods = {"probe_all": lambda: results}
    container, _ = _mcp_container(ext_methods)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["external-mcp", "probe"], tmp_path) == 1
    out = capsys.readouterr().out
    assert "✓ a" in out and "✗ b" in out

    assert _run(["external-mcp", "probe", "--json"], tmp_path) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [r["server_id"] for r in payload] == ["a", "b"]


def test_cli_external_tools(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = [
        {"qualified_name": "ext.tool_a", "description": "工具 A 描述", "blocked": False},
        {"qualified_name": "ext.tool_b", "description": None, "blocked": True},
    ]
    ext_methods = {"list_tools": lambda server=None: tools}
    container, _ = _mcp_container(ext_methods)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)

    assert _run(["external-mcp", "tools", "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)[0]["qualified_name"] == "ext.tool_a"

    assert _run(["external-mcp", "tools"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "ext.tool_a" in out and "工具 A 描述" in out and "[已屏蔽]" in out

    ext_methods["list_tools"] = lambda server=None: []
    assert _run(["external-mcp", "tools"], tmp_path) == 0
    assert "没有缓存的工具" in capsys.readouterr().out


def test_cli_external_add_text_with_probe(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = {"id": "blender", "name": "Blender MCP", "transport": "http"}
    probe = {"ok": True, "server_id": "blender", "tools_count": 3, "elapsed_ms": 7}
    ext_methods = {"add_server": lambda payload: entry, "probe": lambda sid: probe}
    container, _ = _mcp_container(ext_methods)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)

    assert (
        _run(
            ["external-mcp", "add", "--name", "Blender MCP", "--transport", "http", "--url", "http://127.0.0.1:8765"],
            tmp_path,
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "已登记外部 MCP 服务器：blender" in out and "3 个工具" in out


def test_cli_external_add_no_probe_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = {"id": "stdio-svc", "name": "Stdio", "transport": "stdio"}
    ext_methods = {"add_server": lambda payload: entry}
    container, _ = _mcp_container(ext_methods)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert (
        _run(
            [
                "external-mcp",
                "add",
                "--id",
                "stdio-svc",
                "--name",
                "Stdio",
                "--transport",
                "stdio",
                "--command",
                "python",
                "--arg=-m",
                "--env",
                "FOO=bar",
                "--no-probe",
                "--json",
            ],
            tmp_path,
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["server"]["id"] == "stdio-svc" and payload["probe"] is None


def test_cli_external_remove_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ext_methods = {"remove_server": lambda sid: {"removed": sid, "name": "Blender"}}
    container, _ = _mcp_container(ext_methods)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["external-mcp", "remove", "--server", "blender", "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["removed"] == "blender"


def test_cli_external_enable_disable_validation_and_success(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ext_methods = {"set_enabled": lambda sid, enabled: {"id": sid, "enabled": enabled}}
    container, _ = _mcp_container(ext_methods)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)

    assert _run(["external-mcp", "enable"], tmp_path) == 2
    assert "enable 需要 --server" in capsys.readouterr().err

    assert _run(["external-mcp", "disable", "--server", "blender"], tmp_path) == 0
    assert "已停用" in capsys.readouterr().out

    assert _run(["external-mcp", "enable", "--server", "blender", "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "blender"


def test_cli_external_block(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ext_methods = {"set_blocked_tools": lambda sid, tools: {"id": sid, "blocked_tools": list(tools or [])}}
    container, _ = _mcp_container(ext_methods)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)

    assert _run(["external-mcp", "block"], tmp_path) == 2
    assert "block 需要 --server" in capsys.readouterr().err

    assert _run(["external-mcp", "block", "--server", "blender", "--tools", "tool_a", "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["blocked_tools"] == ["tool_a"]

    assert _run(["external-mcp", "block", "--server", "blender"], tmp_path) == 0
    assert "（无，全部放行）" in capsys.readouterr().out


def test_cli_external_call_validation_and_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ext_methods = {"call_tool": lambda sid, tool, arguments: {"text": "ok", "is_error": False}}
    container, _ = _mcp_container(ext_methods)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)

    assert _run(["external-mcp", "call"], tmp_path) == 2
    assert "call 需要 --server" in capsys.readouterr().err

    assert (
        _run(["external-mcp", "call", "--server", "blender", "--tool", "x", "--arguments", "{bad json"], tmp_path) == 2
    )
    assert "错误:" in capsys.readouterr().err

    assert _run(["external-mcp", "call", "--server", "blender", "--tool", "x", "--arguments", "[1]"], tmp_path) == 2
    assert "JSON 对象" in capsys.readouterr().err

    assert (
        _run(["external-mcp", "call", "--server", "blender", "--tool", "x", "--arguments", '{"a": 1}'], tmp_path) == 0
    )
    assert "ok" in capsys.readouterr().out

    ext_methods["call_tool"] = lambda sid, tool, arguments: {"text": "失败", "is_error": True}
    assert _run(["external-mcp", "call", "--server", "blender", "--tool", "x"], tmp_path) == 1


def test_cli_external_call_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ext_methods = {"call_tool": lambda sid, tool, arguments: {"text": "result", "is_error": False}}
    container, _ = _mcp_container(ext_methods)
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    assert _run(["external-mcp", "call", "--server", "blender", "--tool", "x", "--json"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["text"] == "result"


def test_cli_external_unknown_action_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    container, _ = _mcp_container({})
    _install_container(monkeypatch, container)
    _install_service(monkeypatch)
    args = types.SimpleNamespace(
        ext_command="frobnicate",
        json=False,
        server=None,
        tool=None,
        arguments=None,
        data_dir=None,
    )
    with pytest.raises(ValueError, match="未知的 external-mcp 子命令"):
        cli.cmd_external_mcp(args)


# --------------------------------------------------------------------------- #
# ecosystem (endpoints) command: probe-on-add and update field patches
# --------------------------------------------------------------------------- #


def test_cli_endpoints_add_probe_and_summary_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from local_ai_hub import ecosystem_cli as eco

    class FakeHub:
        def __init__(self, paths: Any = None) -> None:
            self.paths = paths

    class FakeEndpoints:
        def __init__(self, _paths: Any) -> None:
            pass

        def add_endpoint(self, payload: dict[str, Any]) -> dict[str, Any]:
            return {"id": "ep-1", "name": payload["name"], "base_url": payload["base_url"]}

        def probe(self, endpoint_id: str) -> dict[str, Any]:
            return {"ok": True, "models": [{"name": "m1"}, {"name": "m2"}], "latency_ms": 6}

    monkeypatch.setattr(eco, "HubService", FakeHub)
    monkeypatch.setattr(eco, "EndpointService", FakeEndpoints)

    assert _run(["endpoints", "add", "--name", "本地模型", "--url", "http://127.0.0.1:8081/v1"], tmp_path) == 0
    out = capsys.readouterr().out
    assert "已登记端点：ep-1" in out and "在线（2 个模型" in out


def test_cli_endpoints_update_url_and_api_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from local_ai_hub import ecosystem_cli as eco

    patches: list[dict[str, Any]] = []

    class FakeHub:
        def __init__(self, paths: Any = None) -> None:
            self.paths = paths

    class FakeEndpoints:
        def __init__(self, _paths: Any) -> None:
            pass

        def update_endpoint(self, endpoint_id: str, patch: dict[str, Any]) -> dict[str, Any]:
            patches.append(patch)
            return {"id": endpoint_id, "name": "已更新"}

    monkeypatch.setattr(eco, "HubService", FakeHub)
    monkeypatch.setattr(eco, "EndpointService", FakeEndpoints)

    assert (
        _run(
            ["endpoints", "update", "--id", "ep-1", "--url", "http://127.0.0.1:9000/v1", "--api-key", "sk-rot"],
            tmp_path,
        )
        == 0
    )
    assert patches[0]["base_url"] == "http://127.0.0.1:9000/v1"
    assert patches[0]["api_key"] == "sk-rot"
    assert "已更新端点" in capsys.readouterr().out
