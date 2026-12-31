"""Online catalog sync: GitHub source, dual-source fallback, polling, config.

Everything is offline: HTTP goes through ``httpx.MockTransport`` and
service-level tests monkeypatch the client classes.
"""

from __future__ import annotations

import copy
import json
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import local_ai_hub.service as service_module
from local_ai_hub.api import create_app
from local_ai_hub.catalog import ModelCatalog
from local_ai_hub.config import AppPaths
from local_ai_hub.online_update import (
    DEFAULT_GITHUB_BRANCH,
    DEFAULT_GITHUB_CATALOG_PATH,
    DEFAULT_GITHUB_REPO,
    DEFAULT_POLL_MINUTES,
    CatalogPoller,
    GitHubCatalogClient,
    GitHubCatalogConfig,
    OnlineConfig,
    OnlineUpdateError,
    effective_auto_sync,
    probe_github_catalog,
    probe_supabase_catalog,
    resolve_online_config,
    update_online_config,
    validate_github_branch,
    validate_github_path,
    validate_github_repo,
    validate_github_url,
    validate_release_asset_name,
)
from local_ai_hub.service import HubService
from local_ai_hub.supabase_sync import (
    SupabaseError,
    content_digest,
    read_settings,
    supabase_auth_headers,
)


def _builtin_payload(paths: AppPaths) -> dict[str, Any]:
    return copy.deepcopy(ModelCatalog(paths.catalog_file).data)


def _remote_payload(paths: AppPaths, version: int, *, desc: str | None = None) -> dict[str, Any]:
    payload = _builtin_payload(paths)
    payload["version"] = version
    payload["updated_at"] = "2026-12-20"
    if desc is not None:
        payload["models"][0]["description"] = desc
    return payload


def _snapshot(payload: dict[str, Any], *, source: str = "github") -> dict[str, Any]:
    return {
        "id": source,
        "version": payload["version"],
        "updated_at": payload.get("updated_at"),
        "payload": payload,
        "fetched_at": "2026-12-20T00:00:00+00:00",
        "source": f"https://raw.githubusercontent.com/o/r/main/catalog.json?from={source}",
        "source_type": source,
        "digest": content_digest(payload),
    }


def _github_cfg(**overrides: Any) -> GitHubCatalogConfig:
    base: dict[str, Any] = {
        "enabled": True,
        "repo": "owner/repo",
        "branch": "main",
        "path": "data/catalog.json",
    }
    base.update(overrides)
    return GitHubCatalogConfig(**base)


# ----------------------------------------------------------------- validation
def test_validate_github_repo_branch_path() -> None:
    assert validate_github_repo(" i-am-cie/local-ai-hub-next ") == "i-am-cie/local-ai-hub-next"
    for bad in ("", "noslash", "a/b/c", "owner/..", "../repo", "owner/re po", "owner/repo.git\\x"):
        with pytest.raises(OnlineUpdateError, match="owner/repo"):
            validate_github_repo(bad)
    assert validate_github_branch("main") == "main"
    assert validate_github_branch("release/1.2") == "release/1.2"
    for bad in ("", "a b", "/main", "main/", "../x", "a\\b", "a//b"):
        with pytest.raises(OnlineUpdateError, match="分支"):
            validate_github_branch(bad)
    assert validate_github_path("src/local_ai_hub/data/model_catalog.json").endswith(".json")
    for bad in ("", "/abs.json", "dir/", "a/../b.json", "a b.json", "a\\b.json", "a//b.json"):
        with pytest.raises(OnlineUpdateError, match="路径"):
            validate_github_path(bad)


def test_validate_github_url_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    ok = "https://raw.githubusercontent.com/owner/repo/main/catalog.json"
    assert validate_github_url(ok) == ok
    assert validate_github_url("https://github.com/owner/repo/releases/download/v1/catalog.json")
    for bad in (
        "",
        "http://raw.githubusercontent.com/owner/repo/main/catalog.json",
        "ftp://raw.githubusercontent.com/x",
        "https://user:pass@raw.githubusercontent.com/x",
        "https://raw.githubusercontent.com:8443/x",
        "https://evil.example/catalog.json",
        "https://raw.githubusercontent.com/x#frag",
        "https://raw.githubusercontent.com/a b",
    ):
        with pytest.raises(OnlineUpdateError):
            validate_github_url(bad)
    monkeypatch.setenv("LAH_ALLOW_CUSTOM_GITHUB", "1")
    assert validate_github_url("https://mirror.example/catalog.json").endswith("catalog.json")


def test_validate_release_asset_name() -> None:
    assert validate_release_asset_name("catalog.json") == "catalog.json"
    assert validate_release_asset_name("") == ""
    for bad in ("../evil.json", "dir/catalog.json", ".hidden", "a b.json"):
        with pytest.raises(OnlineUpdateError, match="资产名"):
            validate_release_asset_name(bad)


# --------------------------------------------------------------------- config
def test_online_config_defaults() -> None:
    cfg = OnlineConfig()
    assert cfg.priority == "supabase"
    assert cfg.fallback is True
    assert cfg.poll_minutes == DEFAULT_POLL_MINUTES == 30
    assert cfg.github.enabled is False
    assert cfg.github.repo == DEFAULT_GITHUB_REPO
    assert cfg.github.branch == DEFAULT_GITHUB_BRANCH
    assert cfg.github.path == DEFAULT_GITHUB_CATALOG_PATH
    assert cfg.github.configured is False
    assert cfg.github.mode == "repo"
    assert cfg.app_update.auto_check is True
    masked = cfg.masked()
    assert masked["github"]["enabled"] is False
    assert masked["github_configured"] is False


def test_resolve_online_config_defaults_without_settings(tmp_paths: AppPaths) -> None:
    cfg = resolve_online_config(tmp_paths)
    assert cfg.priority == "supabase"
    assert cfg.poll_minutes == DEFAULT_POLL_MINUTES
    assert cfg.auto_sync is None
    assert cfg.github.enabled is False


def test_update_online_config_roundtrip_and_persistence(tmp_paths: AppPaths) -> None:
    cfg = update_online_config(
        tmp_paths,
        {
            "priority": "github",
            "fallback": False,
            "poll_minutes": 15,
            "auto_sync": True,
            "github": {
                "enabled": True,
                "repo": "owner/repo",
                "branch": "release",
                "path": "catalog/catalog.json",
                "raw_url": "",
                "release_asset": "",
            },
            "app_update": {"auto_check": False, "use_supabase": False, "channel": "beta"},
        },
    )
    assert cfg.priority == "github"
    assert cfg.fallback is False
    assert cfg.poll_minutes == 15
    assert cfg.auto_sync is True
    assert cfg.github.enabled is True
    assert cfg.github.mode == "repo"
    assert cfg.github.configured is True
    assert cfg.app_update.auto_check is False
    assert cfg.app_update.use_supabase is False
    assert cfg.app_update.channel == "beta"

    persisted = read_settings(tmp_paths)["online"]
    assert persisted["priority"] == "github"
    assert persisted["github"]["repo"] == "owner/repo"
    resolved = resolve_online_config(tmp_paths)
    assert resolved.github.branch == "release"
    assert resolved.app_update.channel == "beta"

    # Partial patch keeps previously saved values.
    update_online_config(tmp_paths, {"poll_minutes": 0})
    again = resolve_online_config(tmp_paths)
    assert again.poll_minutes == 0
    assert again.priority == "github"
    assert again.github.enabled is True
    assert again.github.branch == "release"


def test_update_online_config_modes_and_validation(tmp_paths: AppPaths) -> None:
    raw = update_online_config(
        tmp_paths,
        {"github": {"enabled": True, "raw_url": "https://raw.githubusercontent.com/o/r/main/catalog.json"}},
    )
    assert raw.github.mode == "raw_url"
    asset = update_online_config(tmp_paths, {"github": {"raw_url": "", "release_asset": "catalog.json"}})
    assert asset.github.mode == "release_asset"

    for bad in (
        {"bogus": 1},
        {"priority": "ftp"},
        {"fallback": "yes"},
        {"poll_minutes": -1},
        {"poll_minutes": 1441},
        {"poll_minutes": True},
        {"poll_minutes": "30"},
        {"auto_sync": "true"},
        {"github": "not-a-dict"},
        {"github": {"unknown": 1}},
        {"github": {"raw_url": "http://raw.githubusercontent.com/o/r/main/catalog.json"}},
        {"github": {"repo": "bad repo"}},
        {"github": {"release_asset": "../evil"}},
        {"github": {"timeout_seconds": 0}},
        {"github": {"timeout_seconds": 61}},
        {"app_update": {"table": "Bad-Table"}},
        {"app_update": {"channel": "bad channel!"}},
        {"app_update": {"use_github": 1}},
    ):
        with pytest.raises(OnlineUpdateError):
            update_online_config(tmp_paths, bad)
    assert read_settings(tmp_paths)["online"]["priority"] == "supabase"


def test_raw_online_config_env_overrides(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAH_CATALOG_PRIORITY", "github")
    monkeypatch.setenv("LAH_CATALOG_FALLBACK", "0")
    monkeypatch.setenv("LAH_CATALOG_POLL_MINUTES", "5")
    monkeypatch.setenv("LAH_CATALOG_AUTO_SYNC", "1")
    monkeypatch.setenv("LAH_GITHUB_CATALOG_ENABLED", "1")
    monkeypatch.setenv("LAH_GITHUB_REPO", "env/repo")
    monkeypatch.setenv("LAH_GITHUB_BRANCH", "dev")
    monkeypatch.setenv("LAH_GITHUB_CATALOG_PATH", "data/env.json")
    monkeypatch.setenv("LAH_APP_UPDATE_REPO", "env/app")
    monkeypatch.setenv("LAH_APP_UPDATE_AUTO_CHECK", "0")
    cfg = resolve_online_config(tmp_paths)
    assert cfg.priority == "github"
    assert cfg.fallback is False
    assert cfg.poll_minutes == 5
    assert cfg.auto_sync is True
    assert cfg.github.enabled is True
    assert cfg.github.repo == "env/repo"
    assert cfg.github.branch == "dev"
    assert cfg.github.path == "data/env.json"
    assert cfg.app_update.repo == "env/app"
    assert cfg.app_update.auto_check is False

    # Invalid env value surfaces as a validation error (online config unusable).
    monkeypatch.setenv("LAH_CATALOG_POLL_MINUTES", "not-a-number")
    with pytest.raises(OnlineUpdateError, match="poll_minutes"):
        resolve_online_config(tmp_paths)


def test_effective_auto_sync_precedence(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    assert effective_auto_sync(tmp_paths) is False
    update_online_config(tmp_paths, {"auto_sync": True})
    assert effective_auto_sync(tmp_paths) is True
    update_online_config(tmp_paths, {"auto_sync": False})
    assert effective_auto_sync(tmp_paths) is False
    # Env override wins over the supabase section when online.auto_sync is unset.
    settings = read_settings(tmp_paths)
    settings["online"].pop("auto_sync", None)
    from local_ai_hub.supabase_sync import write_settings

    write_settings(tmp_paths, settings)
    monkeypatch.setenv("SUPABASE_AUTO_SYNC", "1")
    assert effective_auto_sync(tmp_paths) is True
    monkeypatch.setenv("LAH_CATALOG_AUTO_SYNC", "0")
    assert effective_auto_sync(tmp_paths) is False
    cfg = OnlineConfig(auto_sync=True)
    assert effective_auto_sync(tmp_paths, cfg) is True


# ------------------------------------------------------------------ auth/digest
def test_supabase_auth_headers_new_and_legacy_keys() -> None:
    legacy = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig"
    headers = supabase_auth_headers(legacy)
    assert headers["apikey"] == legacy
    assert headers["Authorization"] == f"Bearer {legacy}"
    new_key = "sb_public_abc123"
    headers = supabase_auth_headers(new_key)
    assert headers["apikey"] == new_key
    assert "Authorization" not in headers
    assert supabase_auth_headers("plain-key")["Authorization"] == "Bearer plain-key"


def test_content_digest_ignores_volatile_fields_but_tracks_facts(tmp_paths: AppPaths) -> None:
    payload = _remote_payload(tmp_paths, 12)
    other = copy.deepcopy(payload)
    other["updated_at"] = "2030-01-01"
    other["disclaimer"] = "changed disclaimer"
    assert content_digest(payload) == content_digest(other)
    changed = copy.deepcopy(payload)
    changed["models"][0]["description"] = "changed"
    assert content_digest(payload) != content_digest(changed)


# ------------------------------------------------------------ GitHub catalog
def test_github_catalog_client_repo_mode_success(tmp_paths: AppPaths) -> None:
    payload = _remote_payload(tmp_paths, 12)
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=payload)

    client = GitHubCatalogClient(_github_cfg(), transport=httpx.MockTransport(handle))
    assert client.resolve_catalog_url() == "https://raw.githubusercontent.com/owner/repo/main/data/catalog.json"
    snap = client.fetch_latest()
    assert seen == ["https://raw.githubusercontent.com/owner/repo/main/data/catalog.json"]
    assert snap["id"] == "github"
    assert snap["source_type"] == "github"
    assert snap["version"] == 12
    assert snap["payload"]["version"] == 12
    assert snap["source"] == "https://raw.githubusercontent.com/owner/repo/main/data/catalog.json"
    assert snap["digest"] == content_digest(payload)
    assert len(snap["digest"]) == 64
    assert snap["fetched_at"]


def test_github_catalog_client_raw_url_mode(tmp_paths: AppPaths) -> None:
    payload = _remote_payload(tmp_paths, 13)
    url = "https://raw.githubusercontent.com/other/cat/main/catalog.json"
    cfg = _github_cfg(raw_url=url, repo="", branch="", path="")
    cfg.enabled = True
    client = GitHubCatalogClient(cfg, transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)))
    assert cfg.mode == "raw_url"
    assert client.resolve_catalog_url() == url
    snap = client.fetch_latest()
    assert snap["version"] == 13
    assert snap["source"] == url


def test_github_catalog_client_release_asset_mode(tmp_paths: AppPaths) -> None:
    payload = _remote_payload(tmp_paths, 14)
    asset_url = "https://github.com/owner/repo/releases/download/v1.4/catalog.json"

    def handle(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://api.github.com/repos/owner/repo/releases/latest":
            return httpx.Response(
                200,
                json={
                    "tag_name": "v1.4",
                    "draft": False,
                    "assets": [
                        {"name": "notes.txt", "browser_download_url": "https://github.com/owner/repo/x.txt"},
                        {"name": "catalog.json", "browser_download_url": asset_url},
                    ],
                },
            )
        if str(request.url) == asset_url:
            return httpx.Response(200, json=payload)
        return httpx.Response(404)

    cfg = _github_cfg(release_asset="catalog.json")
    client = GitHubCatalogClient(cfg, transport=httpx.MockTransport(handle))
    assert cfg.mode == "release_asset"
    assert client.resolve_catalog_url() == asset_url
    snap = client.fetch_latest()
    assert snap["version"] == 14
    assert snap["source"] == asset_url


def test_github_catalog_client_release_asset_errors() -> None:
    def missing_asset(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"tag_name": "v1", "draft": False, "assets": []})

    client = GitHubCatalogClient(
        _github_cfg(release_asset="catalog.json"), transport=httpx.MockTransport(missing_asset)
    )
    with pytest.raises(OnlineUpdateError, match="没有名为 catalog.json"):
        client.fetch_latest()

    def draft(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"tag_name": "v1", "draft": True, "assets": []})

    client = GitHubCatalogClient(_github_cfg(release_asset="catalog.json"), transport=httpx.MockTransport(draft))
    with pytest.raises(OnlineUpdateError, match="草稿"):
        client.fetch_latest()

    def release_404(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    client = GitHubCatalogClient(_github_cfg(release_asset="catalog.json"), transport=httpx.MockTransport(release_404))
    with pytest.raises(OnlineUpdateError, match="还没有已发布的 Release"):
        client.fetch_latest()

    def evil_asset(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "tag_name": "v1",
                "draft": False,
                "assets": [{"name": "catalog.json", "browser_download_url": "http://evil.example/catalog.json"}],
            },
        )

    client = GitHubCatalogClient(_github_cfg(release_asset="catalog.json"), transport=httpx.MockTransport(evil_asset))
    with pytest.raises(OnlineUpdateError, match="https://"):
        client.fetch_latest()


def test_github_catalog_client_follows_valid_redirects(tmp_paths: AppPaths) -> None:
    payload = _remote_payload(tmp_paths, 15)
    target = "https://objects.githubusercontent.com/github-production-release-asset/catalog.json"
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if str(request.url) == "https://raw.githubusercontent.com/owner/repo/main/data/catalog.json":
            return httpx.Response(302, headers={"Location": target})
        if str(request.url) == target:
            return httpx.Response(200, json=payload)
        return httpx.Response(404)

    snap = GitHubCatalogClient(_github_cfg(), transport=httpx.MockTransport(handle)).fetch_latest()
    assert seen == ["https://raw.githubusercontent.com/owner/repo/main/data/catalog.json", target]
    assert snap["source"] == target
    assert snap["version"] == 15


def test_github_catalog_client_rejects_unsafe_redirect_and_loops(tmp_paths: AppPaths) -> None:
    def to_http(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://evil.example/catalog.json"})

    with pytest.raises(OnlineUpdateError, match="https://"):
        GitHubCatalogClient(_github_cfg(), transport=httpx.MockTransport(to_http)).fetch_latest()

    def to_foreign_host(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example/catalog.json"})

    with pytest.raises(OnlineUpdateError, match="白名单"):
        GitHubCatalogClient(_github_cfg(), transport=httpx.MockTransport(to_foreign_host)).fetch_latest()

    def loop(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": str(request.url)})

    with pytest.raises(OnlineUpdateError, match="重定向次数过多"):
        GitHubCatalogClient(_github_cfg(), transport=httpx.MockTransport(loop)).fetch_latest()

    def no_location(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302)

    with pytest.raises(OnlineUpdateError, match="缺少 Location"):
        GitHubCatalogClient(_github_cfg(), transport=httpx.MockTransport(no_location)).fetch_latest()


def test_github_catalog_client_http_and_payload_errors(tmp_paths: AppPaths) -> None:
    client = lambda handler: GitHubCatalogClient(_github_cfg(), transport=httpx.MockTransport(handler))  # noqa: E731
    with pytest.raises(OnlineUpdateError, match="404"):
        client(lambda r: httpx.Response(404)).fetch_latest()
    with pytest.raises(OnlineUpdateError, match="限流"):
        client(lambda r: httpx.Response(403)).fetch_latest()
    with pytest.raises(OnlineUpdateError, match="限流"):
        client(lambda r: httpx.Response(429)).fetch_latest()
    with pytest.raises(OnlineUpdateError, match="HTTP 500"):
        client(lambda r: httpx.Response(500, text="boom")).fetch_latest()
    with pytest.raises(OnlineUpdateError, match="合法 JSON"):
        client(lambda r: httpx.Response(200, text="not-json")).fetch_latest()
    with pytest.raises(OnlineUpdateError, match="JSON 对象"):
        client(lambda r: httpx.Response(200, json=[1, 2, 3])).fetch_latest()
    bad = _remote_payload(tmp_paths, 12)
    del bad["models"][0]["license"]
    with pytest.raises(OnlineUpdateError, match="校验失败"):
        client(lambda r: httpx.Response(200, json=bad)).fetch_latest()
    zero = _remote_payload(tmp_paths, 0)
    with pytest.raises(OnlineUpdateError, match="校验失败.*version"):
        client(lambda r: httpx.Response(200, json=zero)).fetch_latest()


def test_github_catalog_client_size_limit(tmp_paths: AppPaths) -> None:
    def big(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * (3 * 1024 * 1024))

    with pytest.raises(OnlineUpdateError, match="上限"):
        GitHubCatalogClient(_github_cfg(), transport=httpx.MockTransport(big)).fetch_latest()

    def declared_big(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{}", headers={"content-length": str(10 * 1024 * 1024)})

    with pytest.raises(OnlineUpdateError, match="上限"):
        GitHubCatalogClient(_github_cfg(), transport=httpx.MockTransport(declared_big)).fetch_latest()


def test_github_catalog_client_requires_enabled_and_network(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(OnlineUpdateError, match="未启用"):
        GitHubCatalogClient(GitHubCatalogConfig())
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    with pytest.raises(OnlineUpdateError, match="禁用"):
        GitHubCatalogClient(_github_cfg())


def test_github_catalog_client_connection_error() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    with pytest.raises(OnlineUpdateError, match="无法连接 GitHub"):
        GitHubCatalogClient(_github_cfg(), transport=httpx.MockTransport(boom)).fetch_latest()


# --------------------------------------------------------------------- poller
def test_poller_throttle_and_success_with_fake_clock() -> None:
    now = [100.0]
    calls: list[float] = []

    def sync_fn() -> dict[str, Any]:
        calls.append(now[0])
        return {"status": "up_to_date"}

    poller = CatalogPoller(sync_fn, interval_seconds=60.0, min_gap_seconds=10.0, clock=lambda: now[0])
    assert poller.run_once() == "synced"
    now[0] = 105.0
    assert poller.run_once() == "throttled"
    assert poller.run_once(now=108.0) == "throttled"
    now[0] = 111.0
    assert poller.run_once() == "synced"
    assert calls == [100.0, 111.0]
    snap = poller.snapshot()
    assert snap["attempts"] == 2
    assert snap["successes"] == 2
    assert snap["throttled"] == 2
    assert snap["errors"] == 0
    assert snap["last_status"] == "up_to_date"
    assert snap["interval_seconds"] == 60.0
    assert snap["min_gap_seconds"] == 10.0


def test_poller_handles_errors_busy_and_invalid_results() -> None:
    class OperationBusyError(RuntimeError):
        pass

    outcomes: list[Any] = [
        RuntimeError("network down"),
        OperationBusyError("sync"),
        {"status": "invalid", "message": "bad"},
        {"status": "updated", "updated": True},
        {"status": "error", "message": "boom"},
    ]
    now = [0.0]

    def sync_fn() -> dict[str, Any]:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    poller = CatalogPoller(sync_fn, interval_seconds=60.0, min_gap_seconds=0.0, clock=lambda: now[0])
    assert poller.run_once() == "error"
    assert poller.run_once() == "busy"
    assert poller.run_once() == "error"
    assert poller.run_once() == "synced"
    assert poller.run_once() == "error"
    snap = poller.snapshot()
    assert snap["attempts"] == 5
    assert snap["successes"] == 1
    assert snap["errors"] == 3
    assert snap["busy_skips"] == 1
    assert snap["last_status"] == "error"


def test_poller_run_forever_stops_on_event() -> None:
    calls: list[int] = []
    poller = CatalogPoller(lambda: calls.append(1) or {"status": "up_to_date"}, interval_seconds=0.05)
    stop = threading.Event()
    thread = threading.Thread(target=poller.run_forever, args=(stop,), daemon=True)
    thread.start()
    deadline = time.monotonic() + 2.0
    while not calls and time.monotonic() < deadline:
        time.sleep(0.01)
    stop.set()
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert calls
    assert poller.attempts >= 1


def test_poller_default_min_gap_is_bounded() -> None:
    poller = CatalogPoller(lambda: {"status": "up_to_date"}, interval_seconds=600.0)
    assert poller.min_gap_seconds == 5.0
    tiny = CatalogPoller(lambda: {"status": "up_to_date"}, interval_seconds=0.5)
    assert tiny.min_gap_seconds == 0.1


# ---------------------------------------------------------------------- probes
def test_probe_github_catalog_states(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    res = probe_github_catalog(tmp_paths)
    assert res["source"] == "github" and res["ok"] is False and res["status"] == "not_configured"
    assert "未启用" in res["message"]

    bad_cfg = _github_cfg(raw_url="http://raw.githubusercontent.com/o/r/main/catalog.json")
    res = probe_github_catalog(tmp_paths, config=bad_cfg)
    assert res["status"] == "error" and "https" in res["message"]

    payload = _remote_payload(tmp_paths, 21)
    cfg = _github_cfg()
    res = probe_github_catalog(
        tmp_paths,
        config=cfg,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)),
    )
    assert res["ok"] is True and res["status"] == "ok"
    assert res["remote_version"] == 21
    assert res["models_count"] == len(payload["models"])
    assert res["mode"] == "repo"
    assert res["label"] == "GitHub"
    assert isinstance(res["elapsed_ms"], int)
    assert res["source_url"].startswith("https://raw.githubusercontent.com/")

    missing = probe_github_catalog(tmp_paths, config=cfg, transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    assert missing["ok"] is False and missing["status"] == "error" and "404" in missing["message"]


def test_probe_supabase_catalog_states(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    res = probe_supabase_catalog(tmp_paths)
    assert res["source"] == "supabase" and res["ok"] is False and res["status"] == "not_configured"
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "sb_public_demo_key")
    payload = _remote_payload(tmp_paths, 22)

    def handle(request: httpx.Request) -> httpx.Response:
        assert "apikey" in request.headers
        assert request.headers["apikey"] == "sb_public_demo_key"
        return httpx.Response(
            200, json=[{"id": "latest", "version": 22, "updated_at": "2026-12-20", "payload": payload}]
        )

    res = probe_supabase_catalog(tmp_paths, transport=httpx.MockTransport(handle))
    assert res["ok"] is True and res["status"] == "ok"
    assert res["remote_version"] == 22
    assert res["models_count"] == len(payload["models"])
    err = probe_supabase_catalog(
        tmp_paths, transport=httpx.MockTransport(lambda r: httpx.Response(401, json={"message": "no"}))
    )
    assert err["ok"] is False and err["status"] == "error" and "401" in err["message"]


# ------------------------------------------------------------ service: sources
class _FakeSupabase:
    def __init__(self, cfg: Any = None) -> None:
        self.cfg = cfg

    def fetch_latest(self) -> dict[str, Any]:
        result = FakeSupabaseState.next
        if isinstance(result, Exception):
            raise result
        return copy.deepcopy(result)


class FakeSupabaseState:
    next: Any = None


class _FakeGithub:
    def __init__(self, cfg: Any = None) -> None:
        self.cfg = cfg

    def fetch_latest(self) -> dict[str, Any]:
        result = FakeGithubState.next
        if isinstance(result, Exception):
            raise result
        return copy.deepcopy(result)


class FakeGithubState:
    next: Any = None


@pytest.fixture
def fake_clients(monkeypatch: pytest.MonkeyPatch):
    FakeSupabaseState.next = SupabaseError("supabase not configured in test")
    FakeGithubState.next = OnlineUpdateError("github not configured in test")
    monkeypatch.setattr(service_module, "SupabaseCatalogClient", _FakeSupabase)
    monkeypatch.setattr(service_module, "GitHubCatalogClient", _FakeGithub)
    # Configure Supabase so the fake client is actually invoked (never real network).
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "sb_public_test_key")
    return FakeSupabaseState, FakeGithubState


def _enable_github(paths: AppPaths, **extra: Any) -> None:
    patch: dict[str, Any] = {
        "enabled": True,
        "repo": "owner/repo",
        "branch": "main",
        "path": "data/catalog.json",
        "raw_url": "",
        "release_asset": "",
    }
    update_online_config(paths, {"github": patch, **extra})


def test_service_github_only_sync_updates_catalog_and_status(tmp_paths: AppPaths, fake_clients) -> None:
    sup_state, gh_state = fake_clients
    sup_state.next = SupabaseError("nope")
    payload = _remote_payload(tmp_paths, 13, desc="REMOTE-FACTS-DESC")
    gh_state.next = _snapshot(payload, source="github")
    _enable_github(tmp_paths, priority="github", fallback=False)
    svc = HubService(paths=tmp_paths, background_sync=False)
    result = svc.sync_catalog()
    assert result["status"] == "updated"
    assert result["updated"] is True
    assert result["source_type"] == "github"
    assert result["local_version"] == 13
    assert result["remote_version"] == 13
    assert result["tried_sources"] == ["github"]
    assert result["fallback_used"] is False
    assert result["changes"]["changed_count"] >= 1
    assert result["attempts"] == [
        {
            "source": "github",
            "status": "updated",
            "message": result["message"],
            "remote_version": 13,
            "updated": True,
            "content_changed": True,
        }
    ]
    # Remote facts fully replace the local snapshot (no stale fields kept).
    model_id = payload["models"][0]["id"]
    assert svc.catalog.get(model_id)["description"] == "REMOTE-FACTS-DESC"
    assert svc.catalog.version == 13
    assert svc.sync_status()["catalog_source"] == "remote"
    assert svc.sync_status()["catalog_source_type"] == "github"
    last_sync = svc.sync_status()["last_sync"]
    assert last_sync["version"] == 13
    assert last_sync["source_type"] == "github"
    assert last_sync["changes"]["changed_count"] >= 1
    assert last_sync["digest"]
    assert svc.sync_status()["last_error"] is None
    assert svc.sync_status()["github_configured"] is True
    # A fresh service restores the remote snapshot and remembers its source type.
    svc2 = HubService(paths=tmp_paths, background_sync=False)
    assert svc2.catalog.version == 13
    assert svc2.sync_status()["catalog_source_type"] == "github"
    assert svc2.catalog.get(model_id)["description"] == "REMOTE-FACTS-DESC"
    # Dashboard exposes the software-update status block as well.
    dash = svc.dashboard()
    assert "app_update" in dash
    assert dash["app_update"]["current_version"]


def test_service_fallback_supabase_error_to_github(tmp_paths: AppPaths, fake_clients) -> None:
    sup_state, gh_state = fake_clients
    sup_state.next = SupabaseError("supabase down")
    new_version = _builtin_payload(tmp_paths)["version"] + 1
    payload = _remote_payload(tmp_paths, new_version)
    gh_state.next = _snapshot(payload, source="github")
    _enable_github(tmp_paths, priority="supabase", fallback=True)
    svc = HubService(paths=tmp_paths, background_sync=False)
    result = svc.sync_catalog()
    assert result["status"] == "updated"
    assert result["source_type"] == "github"
    assert result["tried_sources"] == ["supabase", "github"]
    assert result["fallback_used"] is True
    assert result["attempts"][0]["source"] == "supabase"
    assert result["attempts"][0]["status"] == "error"
    assert "supabase down" in result["attempts"][0]["message"]
    assert result["attempts"][1]["status"] == "updated"
    assert svc.catalog.version == new_version
    assert svc.sync_status()["catalog_source_type"] == "github"
    assert svc.sync_status()["last_error"] is None


def test_service_fallback_disabled_keeps_builtin_and_records_error(tmp_paths: AppPaths, fake_clients) -> None:
    sup_state, gh_state = fake_clients
    sup_state.next = SupabaseError("supabase down")
    gh_state.next = _snapshot(_remote_payload(tmp_paths, 12))
    _enable_github(tmp_paths, priority="supabase", fallback=False)
    svc = HubService(paths=tmp_paths, background_sync=False)
    builtin_version = svc.catalog.version
    result = svc.sync_catalog()
    assert result["status"] == "error"
    assert result["updated"] is False
    assert result["source_type"] == "supabase"
    assert result["tried_sources"] == ["supabase"]
    assert "supabase down" in result["message"]
    assert svc.catalog.version == builtin_version
    status = svc.sync_status()
    assert status["catalog_source"] == "builtin"
    assert status["catalog_source_type"] == "builtin"
    assert "supabase down" in (status["last_error"] or "")


def test_service_fallback_github_error_to_supabase(tmp_paths: AppPaths, fake_clients) -> None:
    sup_state, gh_state = fake_clients
    gh_state.next = OnlineUpdateError("github down")
    new_version = _builtin_payload(tmp_paths)["version"] + 1
    sup_state.next = _snapshot(_remote_payload(tmp_paths, new_version), source="supabase")
    _enable_github(tmp_paths, priority="github", fallback=True)
    svc = HubService(paths=tmp_paths, background_sync=False)
    result = svc.sync_catalog()
    assert result["status"] == "updated"
    assert result["source_type"] == "supabase"
    assert result["tried_sources"] == ["github", "supabase"]
    assert result["fallback_used"] is True
    assert svc.catalog.version == new_version
    assert svc.sync_status()["catalog_source_type"] == "supabase"


def test_service_all_sources_not_configured_merges_messages(tmp_paths: AppPaths) -> None:
    svc = HubService(paths=tmp_paths, background_sync=False)
    result = svc.sync_catalog()
    assert result["status"] == "not_configured"
    assert result["updated"] is False
    assert result["tried_sources"] == ["supabase", "github"]
    assert [a["status"] for a in result["attempts"]] == ["not_configured", "not_configured"]
    assert "Supabase 未配置" in result["message"]
    assert "GitHub 目录源未启用" in result["message"]
    assert svc.catalog.version  # builtin catalog untouched
    assert svc.sync_status()["catalog_source"] == "builtin"


def test_service_explicit_github_not_enabled(tmp_paths: AppPaths) -> None:
    svc = HubService(paths=tmp_paths, background_sync=False)
    result = svc.sync_catalog(source="github")
    assert result["status"] == "not_configured"
    assert result["tried_sources"] == ["github"]
    assert "未启用" in result["message"]


def test_service_stale_falls_back_but_up_to_date_stops(tmp_paths: AppPaths, fake_clients) -> None:
    sup_state, gh_state = fake_clients
    svc = HubService(paths=tmp_paths, background_sync=False)
    builtin_version = svc.catalog.version
    _enable_github(tmp_paths, priority="supabase", fallback=True)
    # Older remote on the primary source is ignored; the fallback source is tried
    # and (also failing here) the stale result wins over the error.
    sup_state.next = _snapshot(_remote_payload(tmp_paths, builtin_version - 1), source="supabase")
    gh_state.next = OnlineUpdateError("github down")
    stale = svc.sync_catalog()
    assert stale["status"] == "stale"
    assert stale["updated"] is False
    assert stale["tried_sources"] == ["supabase", "github"]
    assert stale["fallback_used"] is True
    assert [a["status"] for a in stale["attempts"]] == ["stale", "error"]
    assert svc.catalog.version == builtin_version
    assert svc.sync_status()["catalog_source"] == "builtin"

    # Stale primary + newer fallback → fallback snapshot is applied.
    sup_state.next = _snapshot(_remote_payload(tmp_paths, builtin_version - 1), source="supabase")
    gh_state.next = _snapshot(_remote_payload(tmp_paths, builtin_version + 2), source="github")
    rescued = svc.sync_catalog()
    assert rescued["status"] == "updated"
    assert rescued["source_type"] == "github"
    assert svc.catalog.version == builtin_version + 2

    # Same version + identical facts on the primary → up_to_date and no fallback.
    current_version = svc.catalog.version
    sup_state.next = _snapshot(_remote_payload(tmp_paths, current_version), source="supabase")
    same = svc.sync_catalog()
    assert same["status"] == "up_to_date"
    assert same["updated"] is False
    assert same["tried_sources"] == ["supabase"]
    assert same["fallback_used"] is False


def test_service_same_version_content_change_refreshes_then_debounces(tmp_paths: AppPaths, fake_clients) -> None:
    sup_state, _gh_state = fake_clients
    _enable_github(tmp_paths, priority="supabase", fallback=False)
    svc = HubService(paths=tmp_paths, background_sync=False)
    new_version = svc.catalog.version + 1
    sup_state.next = _snapshot(_remote_payload(tmp_paths, new_version, desc="FIRST"), source="supabase")
    first = svc.sync_catalog()
    assert first["status"] == "updated" and first["updated"] is True
    assert first["content_changed"] is False
    model_id = svc.catalog.models()[0]["id"]
    assert svc.catalog.get(model_id)["description"] == "FIRST"

    # Same version number, different facts -> refreshed in place.
    sup_state.next = _snapshot(_remote_payload(tmp_paths, new_version, desc="SECOND"), source="supabase")
    second = svc.sync_catalog()
    assert second["status"] == "updated"
    assert second["updated"] is True
    assert second["content_changed"] is True
    assert "内容已更新" in second["message"]
    assert svc.catalog.get(model_id)["description"] == "SECOND"
    assert svc.sync_status()["last_sync"]["changes"]["changed_count"] >= 1

    # Identical content again -> up_to_date, no rewrite.
    sup_state.next = _snapshot(_remote_payload(tmp_paths, new_version, desc="SECOND"), source="supabase")
    third = svc.sync_catalog()
    assert third["status"] == "up_to_date"
    assert third["content_changed"] is False


def test_service_explicit_source_and_invalid_source(tmp_paths: AppPaths, fake_clients) -> None:
    sup_state, gh_state = fake_clients
    _enable_github(tmp_paths, priority="supabase", fallback=True)
    new_version = _builtin_payload(tmp_paths)["version"] + 1
    gh_state.next = _snapshot(_remote_payload(tmp_paths, new_version), source="github")
    svc = HubService(paths=tmp_paths, background_sync=False)
    result = svc.sync_catalog(source="github")
    assert result["status"] == "updated"
    assert result["tried_sources"] == ["github"]
    assert svc.catalog.version == new_version
    bad = svc.sync_catalog(source="ftp")
    assert bad["status"] == "error"
    assert "不支持的目录源" in bad["message"]


def test_service_failover_after_supabase_returns_invalid(tmp_paths: AppPaths, fake_clients) -> None:
    sup_state, gh_state = fake_clients
    new_version = _builtin_payload(tmp_paths)["version"] + 1
    bad = _remote_payload(tmp_paths, new_version)
    del bad["models"][0]["license"]
    sup_state.next = {"id": "latest", "version": new_version, "payload": bad, "updated_at": "2026-12-20"}
    gh_state.next = _snapshot(_remote_payload(tmp_paths, new_version), source="github")
    _enable_github(tmp_paths, priority="supabase", fallback=True)
    svc = HubService(paths=tmp_paths, background_sync=False)
    result = svc.sync_catalog()
    assert result["attempts"][0]["status"] == "invalid"
    assert result["attempts"][1]["status"] == "updated"
    assert result["status"] == "updated"
    assert result["source_type"] == "github"
    assert svc.catalog.version == new_version


def test_service_reset_remote_catalog_restores_builtin_source_type(tmp_paths: AppPaths, fake_clients) -> None:
    _sup_state, gh_state = fake_clients
    _enable_github(tmp_paths, priority="github", fallback=False)
    new_version = _builtin_payload(tmp_paths)["version"] + 1
    gh_state.next = _snapshot(_remote_payload(tmp_paths, new_version), source="github")
    svc = HubService(paths=tmp_paths, background_sync=False)
    builtin_version = svc.catalog.version
    svc.sync_catalog()
    assert svc.catalog.version == new_version
    reset = svc.reset_remote_catalog()
    assert reset["status"] == "reset"
    assert reset["cache_removed"] is True
    assert reset["catalog_source"] == "builtin"
    assert reset["catalog_source_type"] == "builtin"
    assert svc.catalog.version == builtin_version
    status = svc.sync_status()
    assert status["catalog_source"] == "builtin"
    assert status["catalog_source_type"] == "builtin"
    assert status["cache_present"] is False
    assert status["last_sync"] is None


def test_service_test_catalog_source_dispatch(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    svc = HubService(paths=tmp_paths, background_sync=False)
    res = svc.test_catalog_source("auto")
    assert res["status"] == "not_configured"
    assert res["ok"] is False
    assert {r["source"] for r in res["results"]} == {"supabase", "github"}
    assert res["local_version"] == svc.catalog.version
    with pytest.raises(OnlineUpdateError, match="auto / supabase / github"):
        svc.test_catalog_source("bogus")

    raw_url = "https://raw.githubusercontent.com/o/r/main/catalog.json"
    update_online_config(tmp_paths, {"github": {"enabled": True, "raw_url": raw_url}})
    payload = _remote_payload(tmp_paths, 31)
    res = svc.test_catalog_source("github", transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)))
    assert res["ok"] is True
    assert res["status"] == "ok"
    assert len(res["results"]) == 1
    assert res["results"][0]["remote_version"] == 31
    # Testing never applies the remote snapshot.
    assert svc.catalog.version != 31


def test_service_update_online_config_reconfigures_polling(tmp_paths: AppPaths) -> None:
    svc = HubService(paths=tmp_paths, background_sync=False)
    try:
        status = svc.update_online_config({"auto_sync": True, "poll_minutes": 5, "priority": "github"})
        assert status["priority"] == "github"
        assert status["poll_minutes"] == 5
        assert status["polling"]["running"] is True
        assert status["polling"]["interval_seconds"] == 300.0
        status = svc.update_online_config({"poll_minutes": 10})
        assert status["polling"]["interval_seconds"] == 600.0
        assert status["polling"]["running"] is True
        status = svc.update_online_config({"poll_minutes": 0})
        assert status["polling"]["running"] is False
        status = svc.update_online_config({"poll_minutes": 5, "auto_sync": False})
        assert status["polling"]["running"] is False
        with pytest.raises(OnlineUpdateError):
            svc.update_online_config({"priority": "bogus"})
    finally:
        svc.stop_polling()
    assert svc.polling_status()["running"] is False


def test_service_background_polling_and_startup_sync(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    update_online_config(tmp_paths, {"auto_sync": True, "poll_minutes": 1})
    svc = HubService(paths=tmp_paths)
    try:
        svc.wait_for_auto_sync(timeout=5.0)
        polling = svc.polling_status()
        assert polling["running"] is True
        assert polling["interval_seconds"] == 60.0
        status = svc.sync_status()
        assert status["polling"]["running"] is True
        assert status["poll_minutes"] == 1
    finally:
        svc.stop_polling()
    assert svc.polling_status()["running"] is False

    # poll_minutes=0 disables the polling thread while startup sync stays off too.
    update_online_config(tmp_paths, {"auto_sync": False, "poll_minutes": 30})
    svc2 = HubService(paths=tmp_paths)
    assert svc2._auto_sync_thread is None  # noqa: SLF001 - asserting no background thread
    assert svc2.polling_status()["running"] is False


def test_service_sync_status_on_corrupt_online_settings(tmp_paths: AppPaths) -> None:
    settings = read_settings(tmp_paths)
    settings["online"] = {"priority": "bogus"}
    from local_ai_hub.supabase_sync import write_settings

    write_settings(tmp_paths, settings)
    svc = HubService(paths=tmp_paths, background_sync=False)
    status = svc.sync_status()
    assert "priority" in (status["online_error"] or "")
    assert status["polling"]["running"] is False
    result = svc.sync_catalog()
    assert result["status"] in {"not_configured", "error"}


# ---------------------------------------------------------------- REST routes
@pytest.fixture
def api_client(tmp_path: Path, reference_hardware: dict, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(service_module, "detect_hardware", lambda: reference_hardware)
    monkeypatch.setattr(service_module, "disk_usage_for_path", lambda path, disks=None: reference_hardware["data_disk"])
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    paths = AppPaths.resolve(data_dir=tmp_path / "data")
    svc = HubService(paths=paths, background_sync=False)
    app = create_app(service=svc)
    return TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"})


def test_api_online_settings_and_status(api_client: TestClient, tmp_path: Path) -> None:
    resp = api_client.get("/api/v1/settings")
    assert resp.status_code == 200
    body = resp.json()
    assert body["catalog_source_type"] == "builtin"
    assert body["priority"] == "supabase"
    assert body["fallback"] is True
    assert body["poll_minutes"] == DEFAULT_POLL_MINUTES
    assert body["github_configured"] is False
    assert body["github"]["enabled"] is False
    assert body["polling"]["running"] is False
    assert "online" in body and "last_sync" in body

    resp = api_client.put(
        "/api/v1/settings/online",
        json={
            "priority": "github",
            "fallback": False,
            "poll_minutes": 0,
            "github": {"enabled": True, "raw_url": "https://raw.githubusercontent.com/o/r/main/catalog.json"},
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["priority"] == "github"
    assert body["fallback"] is False
    assert body["poll_minutes"] == 0
    assert body["github_configured"] is True
    assert body["github"]["raw_url"].endswith("catalog.json")
    assert body["polling"]["running"] is False

    bad = api_client.put("/api/v1/settings/online", json={"priority": "ftp"})
    assert bad.status_code == 422
    unknown = api_client.put("/api/v1/settings/online", json={"bogus": True})
    assert unknown.status_code == 422
    bad_github = api_client.put("/api/v1/settings/online", json={"github": {"raw_url": "http://x"}})
    assert bad_github.status_code == 422


def test_api_catalog_test_and_sync_source(
    api_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resp = api_client.post("/api/v1/catalog/test", json={"source": "bogus"})
    assert resp.status_code == 422
    resp = api_client.post("/api/v1/catalog/test", json={"source": "github"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["source"] == "github"
    assert body["ok"] is False
    assert body["status"] == "not_configured"

    monkeypatch.setattr(service_module, "SupabaseCatalogClient", _FakeSupabase)
    monkeypatch.setattr(service_module, "GitHubCatalogClient", _FakeGithub)
    FakeSupabaseState.next = SupabaseError("nope")
    data_paths = AppPaths.resolve(data_dir=tmp_path / "data")
    new_version = _builtin_payload(data_paths)["version"] + 1
    payload = _remote_payload(data_paths, new_version)
    FakeGithubState.next = _snapshot(payload, source="github")
    # Enable GitHub via REST first.
    resp = api_client.put(
        "/api/v1/settings/online",
        json={
            "priority": "github",
            "github": {"enabled": True, "repo": "owner/repo", "branch": "main", "path": "data/catalog.json"},
        },
    )
    assert resp.status_code == 200
    resp = api_client.post("/api/v1/catalog/sync", json={"source": "github"})
    assert resp.status_code == 200
    result = resp.json()
    assert result["status"] == "updated"
    assert result["source_type"] == "github"
    assert result["updated"] is True
    assert result["tried_sources"] == ["github"]
    status = api_client.get("/api/v1/settings").json()
    assert status["catalog_source_type"] == "github"
    assert status["last_sync"]["version"] == new_version
    bad = api_client.post("/api/v1/catalog/sync", json={"source": "bogus"})
    assert bad.status_code == 200  # service reports a structured error (not an exception)
    assert bad.json()["status"] == "error"


# ---------------------------------------------------------------- CLI actions
def test_cli_catalog_status_and_test(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from local_ai_hub.cli import main

    rc = main(["--data-dir", str(tmp_path), "catalog", "status", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["catalog_source_type"] == "builtin"
    assert data["priority"] == "supabase"
    assert data["poll_minutes"] == DEFAULT_POLL_MINUTES
    assert data["github"]["enabled"] is False

    rc = main(["--data-dir", str(tmp_path), "catalog", "test", "--source", "github", "--json"])
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is False
    assert data["status"] == "not_configured"

    rc = main(["--data-dir", str(tmp_path), "catalog", "status"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "优先源" in out and "内置目录" in out
    with pytest.raises(SystemExit) as exc:
        main(["--data-dir", str(tmp_path), "catalog", "test", "--source", "bogus"])
    assert exc.value.code == 2


def test_cli_sync_source_filter(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from local_ai_hub.cli import main

    rc = main(["--data-dir", str(tmp_path), "sync", "--source", "github", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "not_configured"
    assert data["tried_sources"] == ["github"]
    assert rc == 0

    rc = main(["--data-dir", str(tmp_path), "catalog", "sync", "--source", "supabase", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["tried_sources"] == ["supabase"]
    assert rc == 0


# ------------------------------------------------------------------- MCP tools
def test_mcp_online_tools_registered_and_write_gated(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    from local_ai_hub.lifecycle.services.tools import ToolError
    from local_ai_hub.lifecycle_bridge import build_lifecycle_container

    monkeypatch.setattr(service_module, "GitHubCatalogClient", _FakeGithub)
    new_version = _builtin_payload(tmp_paths)["version"] + 1
    FakeGithubState.next = _snapshot(_remote_payload(tmp_paths, new_version), source="github")
    hub = HubService(paths=tmp_paths, auto_scan=False, background_sync=False)
    container = build_lifecycle_container(tmp_paths, hub=hub)
    tools = {t["name"]: t for t in container.tools.list_tools()}
    read_tools = ("get_online_update_status", "test_catalog_source", "check_app_update")
    write_tools = (
        "sync_catalog_now",
        "update_online_settings",
        "download_app_update",
        "install_app_update",
    )
    for name in read_tools:
        assert name in tools, name
        assert tools[name]["write"] is False
    for name in write_tools:
        assert name in tools, name
        assert tools[name]["write"] is True
    assert tools["install_app_update"]["inputSchema"]["required"] == ["confirm"]
    # The existing-GGUF hosting tool is an internal write tool and must stay
    # registered alongside the online-update tools.
    assert "manage_existing_gguf" in tools
    assert tools["manage_existing_gguf"]["write"] is True
    assert {"model_uid", "model_path", "options"} <= set(tools["manage_existing_gguf"]["inputSchema"]["properties"])
    assert len(tools) == 94
    assert len([t for t in tools.values() if t["write"]]) == 52

    # Status tool goes through the injected hub and is read-only.
    result = container.tools.execute("get_online_update_status", {})
    assert result["catalog"]["catalog_source_type"] == "builtin"
    assert result["catalog"]["priority"] == "supabase"
    assert "app_update" in result
    assert result["app_update"]["current_version"]

    # Write tools are blocked when mcp_write_access is disabled, including the
    # newly registered existing-GGUF hosting tool.
    container.settings.update({"features": {"mcp_write_access": False}})
    assert container.settings.feature_enabled("mcp_write_access") is False
    for name in (*write_tools, "manage_existing_gguf"):
        args = {"confirm": True} if name == "install_app_update" else {}
        with pytest.raises(ToolError, match="写操作已被禁用"):
            container.tools.execute(name, args, allow_write=False)

    container.settings.update({"features": {"mcp_write_access": True}})
    # update_online_settings persists through the shared hub.
    updated = container.tools.execute(
        "update_online_settings",
        {
            "priority": "github",
            "fallback": False,
            "poll_minutes": 0,
            "github": {"enabled": True, "raw_url": "https://raw.githubusercontent.com/o/r/main/catalog.json"},
        },
        allow_write=True,
    )
    assert updated["priority"] == "github"
    assert updated["poll_minutes"] == 0
    assert updated["github"]["enabled"] is True
    assert updated["github"]["configured"] is True
    assert hub.sync_status()["priority"] == "github"
    with pytest.raises(ToolError, match="未提供任何"):
        container.tools.execute("update_online_settings", {}, allow_write=True)
    with pytest.raises(ToolError):
        container.tools.execute("update_online_settings", {"priority": "bogus"}, allow_write=True)

    # sync_catalog_now maps to the shared hub (fake GitHub client, no network).
    synced = container.tools.execute("sync_catalog_now", {"source": "github"}, allow_write=True)
    assert synced["status"] == "updated"
    assert synced["source_type"] == "github"
    assert synced["tried_sources"] == ["github"]
    assert hub.catalog.version == new_version
    assert hub.sync_status()["catalog_source_type"] == "github"

    # install_app_update always needs confirm=true and refuses without a download.
    with pytest.raises(ToolError, match="确认"):
        container.tools.execute("install_app_update", {"confirm": False}, allow_write=True)
    with pytest.raises(ToolError, match="尚未下载"):
        container.tools.execute("install_app_update", {"confirm": True}, allow_write=True)
    with pytest.raises(ToolError):
        container.tools.execute("download_app_update", {}, allow_write=True)
