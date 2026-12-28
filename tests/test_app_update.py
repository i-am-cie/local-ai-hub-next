"""App self-update: version compare, release sources, verified downloads, install."""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import local_ai_hub.app_update as app_update_module
import local_ai_hub.service as service_module
from local_ai_hub.api import create_app
from local_ai_hub.app_update import (
    MAX_APP_UPDATE_BYTES,
    AppUpdateError,
    SupabaseReleaseClient,
    app_update_status,
    build_apply_script,
    build_install_plan,
    candidate_from_github_release,
    candidate_from_supabase_row,
    check_app_update,
    compare_versions,
    download_app_update,
    fetch_github_release,
    install_app_update,
    is_newer_version,
    load_update_state,
    normalize_sha256,
    normalize_version,
    parse_version,
    safe_download_filename,
    save_update_state,
    sha256_file,
    updates_dir,
    validate_download_url,
)
from local_ai_hub.config import APP_VERSION, AppPaths
from local_ai_hub.online_update import OnlineUpdateError, update_online_config
from local_ai_hub.service import HubService
from local_ai_hub.supabase_sync import SupabaseConfig, SupabaseError
from local_ai_hub.winproc import (
    CREATE_NEW_PROCESS_GROUP,
    CREATE_NO_WINDOW,
    STARTF_USESHOWWINDOW,
    SW_HIDE,
)

EXE_URL = "https://github.com/i-am-cie/local-ai-hub-next/releases/download/v9.9.9/LocalAIHub.exe"
GH_API = "https://api.github.com/repos/owner/repo/releases/latest"
SUM_A = "a" * 64
SUM_B = "b" * 64


def _supa_cfg() -> SupabaseConfig:
    return SupabaseConfig(url="https://demo.supabase.co", anon_key="sb_public_demo_key")


def _row(**extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": "latest",
        "version": "9.9.9",
        "title": "Local AI Hub 9.9.9",
        "notes": "release notes",
        "download_url": EXE_URL,
        "sha256": SUM_A,
        "size_bytes": 123456,
        "asset_name": "LocalAIHub.exe",
        "release_url": "https://github.com/i-am-cie/local-ai-hub-next/releases/tag/v9.9.9",
        "prerelease": False,
        "published_at": "2026-12-20T00:00:00+00:00",
        "enabled": True,
    }
    row.update(extra)
    return row


def _release(**extra: Any) -> dict[str, Any]:
    release: dict[str, Any] = {
        "tag_name": "v9.9.9",
        "name": "Local AI Hub v9.9.9",
        "body": "## 更新说明\n- 目录双源在线更新\n",
        "published_at": "2026-12-20T01:00:00Z",
        "html_url": "https://github.com/owner/repo/releases/tag/v9.9.9",
        "prerelease": False,
        "draft": False,
        "assets": [
            {
                "name": "LocalAIHub.exe",
                "size": 2048,
                "browser_download_url": EXE_URL,
                "digest": f"sha256:{SUM_A}",
            }
        ],
    }
    release.update(extra)
    return release


def _routes(supabase: Any = None, github: Any = None) -> httpx.MockTransport:
    """Route requests by host: Supabase REST vs GitHub API/asset."""

    def handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.github.com" in url or "github.com" in url and "/releases/download/" not in url:
            if isinstance(github, Exception):
                raise github
            if callable(github):
                return github(request)
            return httpx.Response(200, json=github if github is not None else _release())
        if "/rest/v1/" in url:
            if isinstance(supabase, Exception):
                raise supabase
            if callable(supabase):
                return supabase(request)
            return httpx.Response(200, json=[supabase] if supabase is not None else [_row()])
        return httpx.Response(404)

    return httpx.MockTransport(handle)


# ------------------------------------------------------------------- versions
def test_version_normalize_and_parse() -> None:
    assert normalize_version(" v0.12.0 ") == "0.12.0"
    assert normalize_version("V1.2") == "1.2"
    assert normalize_version(None) == ""
    assert parse_version("0.12.0") == (0, 12, 0, 0, 9, 0)
    assert parse_version("v1.2") == (1, 2, 0, 0, 9, 0)
    assert parse_version("1.2.3.4") == (1, 2, 3, 4, 9, 0)
    assert parse_version("0.12.0-beta.2")[4:] == (2, 2)
    assert parse_version("0.12.0rc1")[4:] == (3, 1)
    assert parse_version("0.12.0-alpha")[4:] == (1, 0)
    assert parse_version("0.12.0-preview3")[4:] == (3, 3)
    for bad in ("", "abc", "1", "1.2.3.4.5", None, "0.12.0-post1", "x0.12.0"):
        assert parse_version(bad) is None


def test_compare_versions_and_is_newer() -> None:
    assert compare_versions("0.12.0", "0.11.3") == 1
    assert compare_versions("0.11.3", "0.12.0") == -1
    assert compare_versions("v0.12.0", "0.12.0") == 0
    assert compare_versions("0.12.0", "0.12.0-rc1") == 1
    assert compare_versions("0.12.0-rc1", "0.12.0") == -1
    assert compare_versions("0.12.0-beta.2", "0.12.0-beta.1") == 1
    assert compare_versions("0.12", "0.12.0") == 0
    assert compare_versions("bogus", "0.12.0") is None
    assert compare_versions("0.12.0", None) is None
    assert is_newer_version("0.12.0", "0.11.3") is True
    assert is_newer_version("0.11.3", "0.12.0") is False
    assert is_newer_version("0.11.3", "0.11.3") is False
    assert is_newer_version("garbage", "0.11.3") is False


def test_normalize_sha256_and_sha256_file(tmp_path: Path) -> None:
    assert normalize_sha256(f"sha256:{'A' * 64}") == "a" * 64
    assert normalize_sha256("") == ""
    assert normalize_sha256(None) == ""
    with pytest.raises(AppUpdateError, match="64 位十六进制"):
        normalize_sha256("xyz")
    target = tmp_path / "blob.bin"
    target.write_bytes(b"hello-update")
    assert sha256_file(target) == hashlib.sha256(b"hello-update").hexdigest()


# --------------------------------------------------------------------- URLs
def test_validate_download_url_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    assert validate_download_url(EXE_URL) == EXE_URL
    assert validate_download_url("https://objects.githubusercontent.com/abc/file.exe")
    assert validate_download_url("https://xyz.supabase.co/storage/v1/object/public/updates/LocalAIHub.exe")
    for bad, match in (
        ("", "为空"),
        ("http://github.com/a.exe", "https://"),
        ("ftp://github.com/a.exe", "https://"),
        ("https://user:pass@github.com/a.exe", "凭据"),
        ("https://github.com:8443/a.exe", "443"),
        ("https://evil.example/a.exe", "不在允许列表"),
        ("https://github.com/a b.exe", "非法字符"),
        ("https://github.com/a\\b.exe", "非法字符"),
        ("https:///missing-host", "主机"),
    ):
        with pytest.raises(AppUpdateError, match=match):
            validate_download_url(bad)
    monkeypatch.setenv("LAH_ALLOW_CUSTOM_UPDATE_HOST", "1")
    assert validate_download_url("https://mirror.example/a.exe").endswith("a.exe")


def test_safe_download_filename() -> None:
    assert safe_download_filename("LocalAIHub.exe", EXE_URL, "9.9.9") == "LocalAIHub.exe"
    assert safe_download_filename("../evil.exe", EXE_URL, "9.9.9") == "LocalAIHub.exe"
    assert safe_download_filename("setup.msi", "https://github.com/x", "1.0.0") == "setup.msi"
    assert safe_download_filename("run.bat", "https://github.com/download", "1.2.3") == "LocalAIHub-1.2.3.exe"
    assert safe_download_filename("", "https://github.com/a/Update%20App.exe", "1.0.0") == "LocalAIHub-1.0.0.exe"
    assert safe_download_filename("a" * 200 + ".exe", "https://github.com/x", "1.0.0") == "LocalAIHub-1.0.0.exe"
    assert safe_download_filename(".hidden.exe", "https://github.com/x/Good.exe", "1.0.0") == "Good.exe"


# -------------------------------------------------------------- Supabase rows
def test_candidate_from_supabase_row() -> None:
    cand = candidate_from_supabase_row(_row())
    assert cand["version"] == "9.9.9"
    assert cand["source"] == "supabase"
    assert cand["source_label"] == "Supabase app_release"
    assert cand["sha256"] == SUM_A
    assert cand["sha256_provided"] is True
    assert cand["downloadable"] is True
    assert cand["size_bytes"] == 123456
    assert cand["comparison"] == "newer"
    assert cand["update_available"] is True
    assert cand["release_url"].endswith("/v9.9.9")
    assert cand["notes"] == "release notes"

    old = candidate_from_supabase_row(_row(version="v0.0.1"))
    assert old["version"] == "0.0.1"
    assert old["comparison"] == "older"
    assert old["update_available"] is False

    with pytest.raises(SupabaseError, match="不是合法版本号"):
        candidate_from_supabase_row(_row(version="not-a-version"))
    with pytest.raises(SupabaseError, match="sha256 非法"):
        candidate_from_supabase_row(_row(sha256="bad"))
    insecure = candidate_from_supabase_row(_row(download_url="http://evil.example/a.exe"))
    assert insecure["downloadable"] is False
    assert insecure["download_url"] == ""
    assert "https://" in (insecure["download_error"] or "")
    no_url = candidate_from_supabase_row(_row(download_url="", release_url="https://evil.example/x"))
    assert no_url["downloadable"] is False
    assert no_url["release_url"] == ""
    long_notes = candidate_from_supabase_row(_row(notes="x" * 50000))
    assert len(long_notes["notes"]) == app_update_module.MAX_RELEASE_NOTES


def test_supabase_release_client_fetch_success_and_headers() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[_row()])

    client = SupabaseReleaseClient(_supa_cfg(), transport=httpx.MockTransport(handle))
    cand = client.fetch_latest()
    assert cand["version"] == "9.9.9"
    req = seen[0]
    assert str(req.url).startswith("https://demo.supabase.co/rest/v1/app_release?")
    assert req.url.params["id"] == "eq.latest"
    assert req.url.params["enabled"] == "eq.true"
    assert req.url.params["select"] == "*"
    assert req.url.params["limit"] == "1"
    assert req.headers["apikey"] == "sb_public_demo_key"
    assert "authorization" not in req.headers


def test_supabase_release_client_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SupabaseError, match="未配置"):
        SupabaseReleaseClient(SupabaseConfig())
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    with pytest.raises(SupabaseError, match="禁用"):
        SupabaseReleaseClient(_supa_cfg())
    monkeypatch.delenv("LAH_DISABLE_NETWORK")

    def client_for(handler: Any) -> SupabaseReleaseClient:
        return SupabaseReleaseClient(_supa_cfg(), transport=httpx.MockTransport(handler))

    with pytest.raises(SupabaseError, match="404") as exc:
        client_for(lambda r: httpx.Response(404)).fetch_latest()
    assert "app_release" in str(exc.value) and "supabase_schema.sql" in str(exc.value)
    for status in (401, 403):
        with pytest.raises(SupabaseError, match="publishable/anon key"):
            client_for(lambda r, s=status: httpx.Response(s)).fetch_latest()
    with pytest.raises(SupabaseError, match="重定向"):
        client_for(lambda r: httpx.Response(302, headers={"Location": "https://demo.supabase.co/other"})).fetch_latest()
    with pytest.raises(SupabaseError, match="HTTP 500"):
        client_for(lambda r: httpx.Response(500, text="boom")).fetch_latest()
    with pytest.raises(SupabaseError, match="合法 JSON"):
        client_for(lambda r: httpx.Response(200, text="not-json")).fetch_latest()
    with pytest.raises(SupabaseError, match="没有 id='latest'"):
        client_for(lambda r: httpx.Response(200, json=[])).fetch_latest()
    with pytest.raises(SupabaseError, match="大小上限"):
        client_for(lambda r: httpx.Response(200, content=b"x" * (300 * 1024))).fetch_latest()

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    with pytest.raises(SupabaseError, match="无法连接 Supabase"):
        client_for(boom).fetch_latest()


# ---------------------------------------------------------------- GitHub release
def test_candidate_from_github_release_with_asset_digest() -> None:
    cand = candidate_from_github_release(_release(), repo="owner/repo")
    assert cand["version"] == "9.9.9"
    assert cand["source"] == "github"
    assert cand["source_label"] == "GitHub Releases"
    assert cand["asset_name"] == "LocalAIHub.exe"
    assert cand["sha256"] == SUM_A
    assert cand["sha256_source"] == "asset_digest"
    assert cand["sha256_provided"] is True
    assert cand["size_bytes"] == 2048
    assert cand["downloadable"] is True
    assert cand["download_url"] == EXE_URL
    assert cand["release_url"].endswith("/v9.9.9")
    assert cand["comparison"] == "newer" and cand["update_available"] is True
    assert cand["prerelease"] is False
    assert cand["tag"] == "v9.9.9"
    assert "目录双源" in cand["notes"]


def test_candidate_from_github_release_picks_localaihub_exe() -> None:
    release = _release(
        assets=[
            {"name": "other.exe", "browser_download_url": EXE_URL, "size": 1},
            {"name": "LocalAIHub.exe", "browser_download_url": EXE_URL, "size": 2, "digest": f"sha256:{SUM_A}"},
        ]
    )
    assert candidate_from_github_release(release, repo="owner/repo")["asset_name"] == "LocalAIHub.exe"


def test_github_release_sidecar_sha256() -> None:
    sidecar_url = "https://github.com/owner/repo/releases/download/v9.9.9/LocalAIHub.exe.sha256"
    release = _release(
        assets=[
            {"name": "LocalAIHub.exe", "size": 2048, "browser_download_url": EXE_URL},
            {"name": "LocalAIHub.exe.sha256", "browser_download_url": sidecar_url},
        ]
    )
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if str(request.url) == GH_API:
            return httpx.Response(200, json=release)
        if str(request.url) == sidecar_url:
            return httpx.Response(200, text=f"{SUM_B}  LocalAIHub.exe\n{SUM_A}  other.exe\n")
        return httpx.Response(404)

    cand = fetch_github_release("owner/repo", transport=httpx.MockTransport(handle))
    assert seen == [GH_API, sidecar_url]
    assert cand["sha256"] == SUM_B
    assert cand["sha256_source"] == "sidecar"
    assert cand["sha256_provided"] is True


def test_github_release_sha256_from_release_notes() -> None:
    release = _release(
        body=f"更新说明\nSHA256: {SUM_B}\n",
        assets=[{"name": "LocalAIHub.exe", "size": 10, "browser_download_url": EXE_URL}],
    )
    cand = candidate_from_github_release(release, repo="owner/repo")
    assert cand["sha256"] == SUM_B
    assert cand["sha256_source"] == "release_notes"


def test_github_release_without_exe_or_sha() -> None:
    cand = candidate_from_github_release(_release(assets=[]), repo="owner/repo")
    assert cand["downloadable"] is False
    assert cand["download_url"] == ""
    assert ".exe" in (cand["download_error"] or "")
    assert cand["sha256"] == "" and cand["sha256_provided"] is False
    assert cand["comparison"] == "newer"
    assert cand["release_url"].endswith("/v9.9.9")

    bad_asset = _release(assets=[{"name": "LocalAIHub.exe", "browser_download_url": "http://evil.example/a.exe"}])
    cand = candidate_from_github_release(bad_asset, repo="owner/repo")
    assert cand["downloadable"] is False
    assert "https://" in (cand["download_error"] or "")

    with pytest.raises(AppUpdateError, match="无法解析为版本号"):
        candidate_from_github_release(_release(tag_name="nightly"), repo="owner/repo")


def test_fetch_github_release_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def client_for(handler: Any) -> dict[str, Any]:
        return fetch_github_release("owner/repo", transport=httpx.MockTransport(handler))

    with pytest.raises(OnlineUpdateError):
        fetch_github_release("bad repo")
    with pytest.raises(AppUpdateError, match="404"):
        client_for(lambda r: httpx.Response(404))
    for status in (403, 429):
        with pytest.raises(AppUpdateError, match="限流"):
            client_for(lambda r, s=status: httpx.Response(s))
    with pytest.raises(AppUpdateError, match="重定向"):
        client_for(lambda r: httpx.Response(302, headers={"Location": GH_API}))
    with pytest.raises(AppUpdateError, match="HTTP 500"):
        client_for(lambda r: httpx.Response(500, text="oops"))
    with pytest.raises(AppUpdateError, match="合法 JSON"):
        client_for(lambda r: httpx.Response(200, text="nope"))
    with pytest.raises(AppUpdateError, match="格式非法"):
        client_for(lambda r: httpx.Response(200, json=[1]))
    with pytest.raises(AppUpdateError, match="草稿"):
        client_for(lambda r: httpx.Response(200, json=_release(draft=True)))

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    with pytest.raises(AppUpdateError, match="无法连接 GitHub"):
        client_for(boom)
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    with pytest.raises(AppUpdateError, match="禁用"):
        fetch_github_release("owner/repo")


# ------------------------------------------------------------------- checking
def test_check_app_update_both_sources_picks_highest(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "sb_public_demo_key")
    transport = _routes(supabase=_row(version="9.9.9"), github=_release(tag_name="v9.10.0"))
    report = check_app_update(tmp_paths, transport=transport)
    assert report["current_version"] == APP_VERSION
    assert report["update_available"] is True
    assert report["latest"]["version"] == "9.10.0"
    assert report["latest"]["source"] == "github"
    assert report["best_version"] == "9.10.0"
    assert [s["source"] for s in report["sources"]] == ["supabase", "github"]
    assert all(s["status"] == "ok" for s in report["sources"])
    assert all("candidate" not in s for s in report["sources"])
    assert report["sources"][0]["comparison"] == "newer"
    assert report["errors"] == []
    assert report["config_error"] is None
    assert "9.10.0" in report["message"]

    # Persisted to app_update_state.json and visible through app_update_status().
    state = load_update_state(tmp_paths)
    assert state["last_check"]["latest"]["version"] == "9.10.0"
    status = app_update_status(tmp_paths)
    assert status["checked"] is True
    assert status["update_available"] is True
    assert status["latest"]["version"] == "9.10.0"
    assert status["checked_at"] == report["checked_at"]
    assert status["sources"][0]["source"] == "supabase"
    assert status["install_plan"]["mode"] == "manual"
    assert status["state_file"].endswith("app_update_state.json")

    # Supabase newer than GitHub → Supabase wins.
    transport = _routes(supabase=_row(version="10.0.0"), github=_release(tag_name="v9.10.0"))
    report = check_app_update(tmp_paths, transport=transport)
    assert report["latest"]["version"] == "10.0.0"
    assert report["latest"]["source"] == "supabase"


def test_check_app_update_local_higher_is_not_update(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "sb_public_demo_key")
    transport = _routes(supabase=_row(version="0.0.1"), github=_release(tag_name="v0.0.2"))
    report = check_app_update(tmp_paths, transport=transport)
    assert report["update_available"] is False
    assert report["latest"]["version"] == "0.0.2"
    assert report["latest"]["comparison"] == "older"
    assert all(s["update_available"] is False for s in report["sources"])
    assert "已高于远端" in report["message"]

    # Saved state checked against a newer local build is re-evaluated on read.
    transport = _routes(supabase=_row(version="9.9.9"), github=_release(tag_name="v9.10.0"))
    report = check_app_update(tmp_paths, transport=transport)
    assert report["update_available"] is True
    monkeypatch.setattr(app_update_module, "APP_VERSION", "99.0.0")
    status = app_update_status(tmp_paths)
    assert status["current_version"] == "99.0.0"
    assert status["update_available"] is False
    assert status["latest"]["comparison"] == "older"


def test_check_app_update_single_source_failure_and_both_disabled(
    tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "sb_public_demo_key")
    transport = _routes(supabase=lambda r: httpx.Response(401, json={"message": "denied"}), github=_release())
    report = check_app_update(tmp_paths, transport=transport)
    assert report["update_available"] is True
    assert report["latest"]["source"] == "github"
    statuses = {s["source"]: s["status"] for s in report["sources"]}
    assert statuses == {"supabase": "error", "github": "ok"}
    assert len(report["errors"]) == 1
    assert "Supabase app_release" in report["errors"][0]

    # Only one source requested.
    report = check_app_update(tmp_paths, sources="github", transport=transport)
    assert [s["source"] for s in report["sources"]] == ["github"]
    assert report["latest"]["source"] == "github"
    report = check_app_update(tmp_paths, sources=["supabase"], transport=transport)
    assert [s["source"] for s in report["sources"]] == ["supabase"]
    assert report["update_available"] is False
    assert report["latest"] is None
    with pytest.raises(AppUpdateError, match="不支持的更新来源"):
        check_app_update(tmp_paths, sources="ftp", transport=transport)

    # Both sources failing → actionable message, nothing reported as available.
    transport = _routes(supabase=lambda r: httpx.Response(500), github=lambda r: httpx.Response(403))
    report = check_app_update(tmp_paths, transport=transport)
    assert report["update_available"] is False
    assert report["latest"] is None
    assert "检查软件更新失败" in report["message"]
    assert len(report["errors"]) == 2

    # Both sources disabled in settings.
    update_online_config(tmp_paths, {"app_update": {"use_supabase": False, "use_github": False}})
    report = check_app_update(tmp_paths, transport=transport)
    assert report["update_available"] is False
    assert report["sources"][0]["source"] == "none"
    assert report["sources"][0]["status"] == "not_configured"
    assert "未配置可用的软件更新来源" in report["message"]

    # Malformed online settings surface as config_error without crashing the check.
    settings_path = tmp_paths.data_dir / "settings.json"
    data = json.loads(settings_path.read_text(encoding="utf-8"))
    data["online"] = {"priority": "bogus"}
    settings_path.write_text(json.dumps(data), encoding="utf-8")
    report = check_app_update(tmp_paths, save=False)
    assert report["config_error"] and "priority" in report["config_error"]
    assert report["update_available"] is False


def test_app_update_status_without_state(tmp_paths: AppPaths) -> None:
    status = app_update_status(tmp_paths)
    assert status["current_version"] == APP_VERSION
    assert status["checked"] is False
    assert status["update_available"] is False
    assert status["latest"] is None
    assert status["last_download"] is None
    assert status["message"] == "尚未检查软件更新"
    assert status["errors"] == []
    assert status["sources"] == []
    assert status["stale"] is True
    assert status["refreshed"] is False


def _status_report(minutes_old: float, **overrides: Any) -> dict[str, Any]:
    checked = (datetime.now(UTC) - timedelta(minutes=minutes_old)).isoformat(timespec="seconds")
    report: dict[str, Any] = {
        "checked_at": checked,
        "current_version": APP_VERSION,
        "outcome": "up_to_date",
        "update_available": False,
        "latest": {
            "version": APP_VERSION,
            "source": "github",
            "source_label": "GitHub Releases",
            "comparison": "same",
        },
        "best_version": APP_VERSION,
        "message": "已是最新版本",
        "sources": [],
        "errors": [],
    }
    report.update(overrides)
    return report


def test_app_update_status_fresh_cache_is_not_stale(tmp_paths: AppPaths) -> None:
    save_update_state(tmp_paths, {"last_check": _status_report(0)})
    status = app_update_status(tmp_paths)
    assert status["checked"] is True
    assert status["stale"] is False
    assert status["refreshed"] is False
    assert status["cache_ttl_seconds"] == app_update_module.STATUS_CACHE_TTL_SECONDS
    assert status["cache_age_seconds"] is not None
    assert status["cache_age_seconds"] <= status["cache_ttl_seconds"]


def test_app_update_status_stale_snapshot_is_served_without_refresh(
    tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_update_state(tmp_paths, {"last_check": _status_report(60)})
    refresh_calls: list[dict[str, Any]] = []

    def fake_check(*args: Any, **kwargs: Any) -> dict[str, Any]:
        refresh_calls.append(kwargs)
        return _status_report(0)

    monkeypatch.setattr(app_update_module, "check_app_update", fake_check)
    status = app_update_status(tmp_paths, ttl_seconds=300)
    assert status["stale"] is True
    assert status["refreshed"] is False
    assert status["cache_age_seconds"] is not None
    assert status["cache_age_seconds"] > status["cache_ttl_seconds"]
    assert refresh_calls == []


def test_app_update_status_stale_triggers_throttled_refresh(
    tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_update_state(tmp_paths, {"last_check": _status_report(60)})
    refreshed = _status_report(0, message="已刷新", outcome="update_available", update_available=True)
    calls: list[int] = []

    def fake_check(paths: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(len(calls) + 1)
        return refreshed

    monkeypatch.setattr(app_update_module, "check_app_update", fake_check)
    monkeypatch.setattr(app_update_module, "_last_status_refresh_epoch", 0.0)

    status = app_update_status(tmp_paths, allow_refresh=True)
    assert status["stale"] is False
    assert status["refreshed"] is True
    assert status["message"] == "已刷新"
    assert calls == [1]

    # A second call inside the throttle window must not refresh again.
    status_again = app_update_status(tmp_paths, allow_refresh=True)
    assert status_again["refreshed"] is False
    assert calls == [1]


def test_app_update_status_refresh_failure_falls_back_to_stale(
    tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_update_state(tmp_paths, {"last_check": _status_report(60)})

    def boom(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AppUpdateError("boom")

    monkeypatch.setattr(app_update_module, "check_app_update", boom)
    monkeypatch.setattr(app_update_module, "_last_status_refresh_epoch", 0.0)

    status = app_update_status(tmp_paths, allow_refresh=True)
    assert status["stale"] is True
    assert status["refreshed"] is False
    assert status["latest"] is not None


# -------------------------------------------------------------- install plan
def test_build_install_plan_modes(tmp_paths: AppPaths) -> None:
    plan = build_install_plan(tmp_paths, frozen=False, platform="win32")
    assert plan["mode"] == "manual"
    assert plan["can_self_install"] is False
    assert "源码运行" in plan["reason"]
    assert plan["updates_dir"] == str(updates_dir(tmp_paths))
    assert plan["downloaded_exists"] is False
    assert any("退出" in line for line in plan["instructions"])

    plan = build_install_plan(tmp_paths, frozen=True, platform="win32")
    assert plan["mode"] == "windows-frozen"
    assert plan["can_self_install"] is False
    assert "尚未下载更新包" in plan["reason"]

    download = tmp_paths.data_dir / "updates" / "LocalAIHub.exe"
    download.parent.mkdir(parents=True, exist_ok=True)
    download.write_bytes(b"exe")
    record = {"path": str(download), "verified": True, "expected_sha256": SUM_A, "version": "9.9.9"}
    plan = build_install_plan(
        tmp_paths, download=record, frozen=True, platform="win32", current_exe=tmp_paths.data_dir / "App.exe"
    )
    assert plan["can_self_install"] is True
    assert plan["downloaded_exists"] is True
    assert plan["verified"] is True
    assert plan["expected_sha256"] == SUM_A
    assert plan["version"] == "9.9.9"
    assert "apply_update.bat" in plan["instructions"][0]
    assert plan["current_exe"].endswith("App.exe")

    plan = build_install_plan(tmp_paths, download=record, frozen=True, platform="linux")
    assert plan["can_self_install"] is False
    assert "仅支持 Windows" in plan["reason"]


# -------------------------------------------------------------------- download
def _candidate(**extra: Any) -> dict[str, Any]:
    cand: dict[str, Any] = {
        "version": "9.9.9",
        "download_url": EXE_URL,
        "sha256": SUM_A,
        "asset_name": "LocalAIHub.exe",
        "source": "github",
        "source_label": "GitHub Releases",
    }
    cand.update(extra)
    return cand


def test_download_app_update_success_verified(tmp_paths: AppPaths) -> None:
    content = b"NEW-EXE-BYTES" * 100
    good = hashlib.sha256(content).hexdigest()
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=content, headers={"content-length": str(len(content))})

    record = download_app_update(tmp_paths, candidate=_candidate(sha256=good), transport=httpx.MockTransport(handle))
    assert record["status"] == "downloaded"
    assert record["ok"] is True
    assert record["reused"] is False
    assert record["verified"] is True
    assert record["sha256_status"] == "verified"
    assert record["sha256"] == good == record["expected_sha256"]
    assert record["size_bytes"] == len(content)
    assert record["redirects"] == 0
    assert record["version"] == "9.9.9"
    assert record["source"] == "github"
    assert "SHA-256 校验" in record["message"]
    saved = Path(record["path"])
    assert saved == (updates_dir(tmp_paths) / "LocalAIHub.exe").resolve()
    assert saved.read_bytes() == content
    assert not saved.with_name(saved.name + ".part").exists()
    assert seen[0].headers["user-agent"].startswith("LocalAIHub/")
    state = load_update_state(tmp_paths)
    assert state["last_download"]["path"] == record["path"]
    status = app_update_status(tmp_paths)
    assert status["last_download"]["verified"] is True
    assert status["install_plan"]["downloaded_exists"] is True

    # Second download of the same verified file reuses it without any network call.
    seen.clear()
    again = download_app_update(tmp_paths, candidate=_candidate(sha256=good), transport=httpx.MockTransport(handle))
    assert again["reused"] is True
    assert again["verified"] is True
    assert again["sha256"] == good
    assert "无需重复下载" in again["message"]
    assert seen == []


def test_download_app_update_prefers_curl_and_cleans_part(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    content = b"CURL-DOWNLOADED-EXE" * 200
    good = hashlib.sha256(content).hexdigest()
    seen_args: list[str] = []
    seen_kwargs: dict[str, Any] = {}

    class FakePopen:
        returncode = 0

        def __init__(self, args: list[str], **kwargs: Any) -> None:
            seen_args.extend(args)
            seen_kwargs.update(kwargs)
            self._target = Path(args[args.index("-o") + 1])
            self._target.write_bytes(content)

        def communicate(self) -> tuple[bytes, bytes]:
            return b"", b""

    monkeypatch.setattr(app_update_module, "curl_executable", lambda: "C:/fake/curl.exe")
    monkeypatch.setattr(
        app_update_module,
        "_resolve_download_target",
        lambda url, **kwargs: (url, len(content), False),
    )
    monkeypatch.setattr(app_update_module.subprocess, "Popen", FakePopen)

    record = download_app_update(tmp_paths, candidate=_candidate(sha256=good), use_curl=True)

    assert record["verified"] is True and record["sha256"] == good
    assert record["size_bytes"] == len(content)
    assert "--speed-time" in seen_args and "--speed-limit" in seen_args
    assert "--max-time" in seen_args
    assert seen_kwargs["creationflags"] & CREATE_NO_WINDOW
    assert seen_kwargs["startupinfo"].dwFlags & STARTF_USESHOWWINDOW
    assert seen_kwargs["startupinfo"].wShowWindow == SW_HIDE
    final = Path(record["path"])
    assert final.read_bytes() == content
    assert not final.with_name(final.name + ".part").exists()


def test_download_app_update_sha_mismatch_cleans_up(tmp_paths: AppPaths) -> None:
    content = b"TAMPERED"
    final = updates_dir(tmp_paths) / "LocalAIHub.exe"
    final.parent.mkdir(parents=True, exist_ok=True)
    final.write_bytes(b"PREVIOUS-VERSION-MUST-SURVIVE")
    with pytest.raises(AppUpdateError, match="SHA-256 校验失败"):
        download_app_update(
            tmp_paths,
            candidate=_candidate(sha256=SUM_A),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=content)),
        )
    assert final.read_bytes() == b"PREVIOUS-VERSION-MUST-SURVIVE"
    assert not final.with_name(final.name + ".part").exists()
    assert "last_download" not in load_update_state(tmp_paths)


def test_download_app_update_without_sha_marks_unverified(tmp_paths: AppPaths) -> None:
    record = download_app_update(
        tmp_paths,
        candidate=_candidate(sha256=""),
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"plain")),
    )
    assert record["verified"] is False
    assert record["sha256_status"] == "missing"
    assert record["expected_sha256"] == ""
    assert record["sha256"] == hashlib.sha256(b"plain").hexdigest()
    assert "未经校验" in record["message"]


def test_download_app_update_rejects_bad_urls_and_states(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_network(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no HTTP request should be made")

    transport = httpx.MockTransport(no_network)
    with pytest.raises(AppUpdateError, match="尚未获取可下载的更新"):
        download_app_update(tmp_paths, transport=transport)
    for bad_url, match in (
        ("http://github.com/a.exe", "https://"),
        ("https://evil.example/a.exe", "不在允许列表"),
        ("https://user:pass@github.com/a.exe", "凭据"),
        ("https://github.com:8443/a.exe", "443"),
    ):
        with pytest.raises(AppUpdateError, match=match):
            download_app_update(tmp_paths, candidate=_candidate(download_url=bad_url), transport=transport)
    with pytest.raises(AppUpdateError, match="无法下载更新"):
        download_app_update(
            tmp_paths,
            candidate=_candidate(download_url="", download_error="没有可用安装包"),
            transport=transport,
        )
    with pytest.raises(AppUpdateError, match="版本号非法"):
        download_app_update(tmp_paths, candidate=_candidate(version="nightly"), transport=transport)

    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    with pytest.raises(AppUpdateError, match="禁用"):
        download_app_update(tmp_paths, candidate=_candidate(), transport=transport)
    monkeypatch.delenv("LAH_DISABLE_NETWORK")

    # Uses the persisted last_check candidate when none is passed.
    save_update_state(tmp_paths, {"last_check": {"latest": _candidate(sha256="")}})
    record = download_app_update(
        tmp_paths,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"abc")),
        output_dir=tmp_paths.data_dir / "custom_updates",
    )
    assert Path(record["path"]).parent == (tmp_paths.data_dir / "custom_updates").resolve()
    assert record["path"].endswith("LocalAIHub.exe")


def test_download_app_update_redirects_and_failures(tmp_paths: AppPaths) -> None:
    content = b"payload"
    target = "https://objects.githubusercontent.com/github-production-release-asset/123"

    def redirect_ok(request: httpx.Request) -> httpx.Response:
        if str(request.url) == EXE_URL:
            return httpx.Response(302, headers={"Location": target})
        if str(request.url) == target:
            return httpx.Response(200, content=content)
        return httpx.Response(404)

    record = download_app_update(
        tmp_paths,
        candidate=_candidate(sha256=hashlib.sha256(content).hexdigest()),
        transport=httpx.MockTransport(redirect_ok),
    )
    assert record["redirects"] == 1
    assert record["download_url"] == EXE_URL
    assert record["size_bytes"] == len(content)

    def redirect_http(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://evil.example/file.exe"})

    with pytest.raises(AppUpdateError, match="https://"):
        download_app_update(tmp_paths, candidate=_candidate(), transport=httpx.MockTransport(redirect_http))

    def redirect_loop(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": str(request.url)})

    with pytest.raises(AppUpdateError, match="重定向次数过多"):
        download_app_update(tmp_paths, candidate=_candidate(), transport=httpx.MockTransport(redirect_loop))

    with pytest.raises(AppUpdateError, match="缺少 Location"):
        download_app_update(
            tmp_paths, candidate=_candidate(), transport=httpx.MockTransport(lambda r: httpx.Response(302))
        )
    with pytest.raises(AppUpdateError, match="404"):
        download_app_update(
            tmp_paths, candidate=_candidate(), transport=httpx.MockTransport(lambda r: httpx.Response(404))
        )
    with pytest.raises(AppUpdateError, match="HTTP 500"):
        download_app_update(
            tmp_paths, candidate=_candidate(), transport=httpx.MockTransport(lambda r: httpx.Response(500, text="err"))
        )

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    with pytest.raises(AppUpdateError, match="更新包下载失败"):
        download_app_update(tmp_paths, candidate=_candidate(), transport=httpx.MockTransport(boom))

    # Oversized responses (streamed or declared) are rejected and leave no file.
    final = updates_dir(tmp_paths) / "LocalAIHub.exe"
    with pytest.raises(AppUpdateError, match="超过上限|大小"):
        download_app_update(
            tmp_paths,
            candidate=_candidate(),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 5000)),
            max_bytes=1000,
        )
    with pytest.raises(AppUpdateError, match="超过上限"):
        download_app_update(
            tmp_paths,
            candidate=_candidate(),
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, content=b"x", headers={"content-length": "999999"})
            ),
            max_bytes=1000,
        )
    # The successful redirect download above is still intact; the failed
    # oversized attempts left neither a .part file nor a corrupted package.
    assert final.read_bytes() == content
    assert not final.with_name(final.name + ".part").exists()
    assert load_update_state(tmp_paths)["last_download"]["sha256"] == hashlib.sha256(content).hexdigest()
    assert MAX_APP_UPDATE_BYTES == 300 * 1024 * 1024


# --------------------------------------------------------------------- install
def _prepared_download(tmp_paths: AppPaths, content: bytes = b"NEW-EXE", *, verified: bool = True) -> dict[str, Any]:
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    pkg = updates_dir(tmp_paths) / "LocalAIHub.exe"
    pkg.write_bytes(content)
    record = {
        "status": "downloaded",
        "ok": True,
        "path": str(pkg),
        "filename": "LocalAIHub.exe",
        "version": "9.9.9",
        "sha256": hashlib.sha256(content).hexdigest(),
        "expected_sha256": hashlib.sha256(content).hexdigest() if verified else "",
        "verified": verified,
        "sha256_status": "verified" if verified else "missing",
    }
    save_update_state(tmp_paths, {"last_download": record})
    return record


def test_install_requires_confirmation_and_download(tmp_paths: AppPaths) -> None:
    with pytest.raises(AppUpdateError, match="确认"):
        install_app_update(tmp_paths)
    with pytest.raises(AppUpdateError, match="确认"):
        install_app_update(tmp_paths, confirm=False)
    with pytest.raises(AppUpdateError, match="尚未下载更新包"):
        install_app_update(tmp_paths, confirm=True)

    record = _prepared_download(tmp_paths)
    Path(record["path"]).unlink()
    with pytest.raises(AppUpdateError, match="更新包不存在"):
        install_app_update(tmp_paths, confirm=True)

    # Tampered after download → expected sha mismatch.
    record = _prepared_download(tmp_paths, b"GOOD")
    Path(record["path"]).write_bytes(b"TAMPERED")
    with pytest.raises(AppUpdateError, match="SHA-256 与预期不一致"):
        install_app_update(tmp_paths, confirm=True)
    assert Path(record["path"]).read_bytes() == b"TAMPERED"  # install never rewrites the package

    # Without expected sha, a recorded download hash still guards integrity.
    record = _prepared_download(tmp_paths, b"GOOD", verified=False)
    state = load_update_state(tmp_paths)
    state["last_download"]["sha256"] = SUM_A
    save_update_state(tmp_paths, state)
    with pytest.raises(AppUpdateError, match="下载后被修改"):
        install_app_update(tmp_paths, confirm=True, allow_unverified=True)

    # Unverified package requires the explicit allow_unverified=True flag.
    _prepared_download(tmp_paths, b"GOOD", verified=False)
    with pytest.raises(AppUpdateError, match="缺少远端 SHA-256"):
        install_app_update(tmp_paths, confirm=True)
    result = install_app_update(tmp_paths, confirm=True, allow_unverified=True, frozen=False, platform="win32")
    assert result["status"] == "manual"
    assert result["ok"] is False
    assert result["launched"] is False
    assert result["verified"] is False
    assert "instructions" in result


def test_install_manual_mode_when_not_frozen(tmp_paths: AppPaths) -> None:
    record = _prepared_download(tmp_paths)
    result = install_app_update(
        tmp_paths,
        confirm=True,
        frozen=False,
        platform="win32",
        current_exe=tmp_paths.data_dir / "LocalAIHub.exe",
    )
    assert result["status"] == "manual"
    assert result["ok"] is False
    assert result["launched"] is False
    assert result["verified"] is True
    assert result["target_exe"].endswith("LocalAIHub.exe")
    assert result["downloaded_path"] == record["path"]
    assert result["instructions"]
    assert "last_install" not in load_update_state(tmp_paths)
    assert not (updates_dir(tmp_paths) / "apply_update.bat").exists()

    linux = install_app_update(
        tmp_paths, confirm=True, frozen=True, platform="linux", current_exe=tmp_paths.data_dir / "App"
    )
    assert linux["status"] == "manual"
    assert linux["ok"] is False


def test_install_frozen_windows_schedules_script_without_overwriting(tmp_paths: AppPaths) -> None:
    record = _prepared_download(tmp_paths)
    target = tmp_paths.data_dir / "LocalAIHub.exe"
    target.write_bytes(b"CURRENT-RUNNING-EXE")
    launched: list[Path] = []
    result = install_app_update(
        tmp_paths,
        confirm=True,
        frozen=True,
        platform="win32",
        current_exe=target,
        runner=launched.append,
    )
    assert result["status"] == "scheduled"
    assert result["ok"] is True
    assert result["launched"] is True
    assert result["verified"] is True
    assert result["version"] == "9.9.9"
    script = Path(result["script_path"])
    assert launched == [script]
    assert script == updates_dir(tmp_paths) / "apply_update.bat"
    assert script.is_file()
    assert result["backup_path"] == str(target.with_name(target.name + ".bak"))
    assert result["target_exe"] == str(target.resolve())
    # The running EXE is never overwritten in place by install_app_update().
    assert target.read_bytes() == b"CURRENT-RUNNING-EXE"
    assert Path(record["path"]).read_bytes() == b"NEW-EXE"

    text = script.read_text(encoding="utf-8")
    for snippet in (
        "@echo off",
        "chcp 65001",
        "setlocal EnableDelayedExpansion",
        "ping -n 4 127.0.0.1",
        "copy /Y",
        ".bak",
        ":retry",
        "GEQ 30",
        ":replaced",
        'start ""',
        'del "%~f0"',
        ":failed",
    ):
        assert snippet in text, snippet
    assert f'"{target.resolve()}"' in text
    staged = Path(result["staging_path"])
    assert staged.is_file()
    assert staged.read_bytes() == b"NEW-EXE"
    # The helper consumes the private staging copy, not the original download.
    assert f'"{staged}"' in text
    assert f'"{Path(record["path"])}"' not in text
    state = load_update_state(tmp_paths)
    assert state["last_install"]["status"] == "scheduled"
    assert state["last_install"]["version"] == "9.9.9"
    assert state["last_install"]["script_path"] == str(script)

    # launch=False only writes the helper script; nothing is started.
    result = install_app_update(
        tmp_paths, confirm=True, frozen=True, platform="win32", current_exe=target, launch=False
    )
    assert result["status"] == "scheduled"
    assert result["launched"] is False
    assert "未启动" in result["message"]


def test_install_launch_uses_detached_cmd_and_handles_spawn_failure(
    tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepared_download(tmp_paths)
    target = tmp_paths.data_dir / "LocalAIHub.exe"
    calls: list[tuple[list[str], dict[str, Any]]] = []

    class FakePopen:
        def __init__(self, args: list[str], **kwargs: Any) -> None:
            calls.append((args, kwargs))

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    result = install_app_update(tmp_paths, confirm=True, frozen=True, platform="win32", current_exe=target)
    assert result["launched"] is True
    args, kwargs = calls[0]
    assert args[:2] == ["cmd.exe", "/c"]
    assert args[2].endswith("apply_update.bat")
    assert kwargs["creationflags"] & CREATE_NO_WINDOW
    assert kwargs["creationflags"] & CREATE_NEW_PROCESS_GROUP
    assert not (kwargs["creationflags"] & 0x00000008)  # never DETACHED_PROCESS
    assert kwargs["startupinfo"].dwFlags & STARTF_USESHOWWINDOW
    assert kwargs["startupinfo"].wShowWindow == SW_HIDE
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL

    def broken(args: list[str], **kwargs: Any) -> None:
        raise OSError("cannot spawn")

    monkeypatch.setattr(subprocess, "Popen", broken)
    with pytest.raises(AppUpdateError, match="无法启动替换脚本"):
        install_app_update(tmp_paths, confirm=True, frozen=True, platform="win32", current_exe=target)


def test_build_apply_script_escapes_percent(tmp_path: Path) -> None:
    script = build_apply_script(
        package_path=Path(r"C:\upd\100%\LocalAIHub.exe"),
        target_exe=Path(r"C:\apps\LocalAIHub.exe"),
        backup_path=Path(r"C:\apps\LocalAIHub.exe.bak"),
    )
    assert "100%%" in script
    assert script.startswith("@echo off\r\n")
    assert script.endswith("\r\n")


# ---------------------------------------------------- service layer + REST + CLI
def test_service_app_update_methods(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    svc = HubService(paths=tmp_paths, background_sync=False)
    status = svc.app_update_status()
    assert status["checked"] is False
    with pytest.raises(AppUpdateError, match="确认"):
        svc.install_app_update(confirm=False)
    with pytest.raises(AppUpdateError, match="尚未获取可下载的更新"):
        svc.download_app_update()

    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "sb_public_demo_key")
    report = svc.check_app_update(
        sources="github", transport=_routes(supabase=_row(), github=_release(tag_name="v9.10.0"))
    )
    assert report["latest"]["source"] == "github"
    assert report["latest"]["version"] == "9.10.0"
    assert svc.app_update_status()["latest"]["version"] == "9.10.0"
    assert svc.dashboard()["app_update"]["checked"] is True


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


def test_api_app_update_endpoints(api_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    resp = api_client.get("/api/v1/app-update/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["current_version"] == APP_VERSION
    assert body["checked"] is False
    assert body["update_available"] is False
    assert body["install_plan"]["mode"] == "manual"

    bad = api_client.post("/api/v1/app-update/check", json={"sources": "bogus"})
    assert bad.status_code == 422

    captured: dict[str, Any] = {}

    def fake_check(
        paths: Any, *, sources: Any = None, transport: Any = None, client_factory: Any = None, save: bool = True
    ) -> dict[str, Any]:
        captured["sources"] = sources
        return {
            "checked_at": "2026-12-20T00:00:00+00:00",
            "current_version": APP_VERSION,
            "update_available": True,
            "latest": {"version": "9.9.9", "source": "github", "source_label": "GitHub Releases"},
            "best_version": "9.9.9",
            "message": "发现新版本 v9.9.9",
            "sources": [],
            "errors": [],
            "config_error": None,
        }

    monkeypatch.setattr(service_module, "_check_app_update", fake_check)
    resp = api_client.post("/api/v1/app-update/check", json={"sources": ["github"]})
    assert resp.status_code == 200
    assert captured["sources"] == ["github"]
    assert resp.json()["update_available"] is True

    def fake_download(paths: Any, **kwargs: Any) -> dict[str, Any]:
        captured["download"] = kwargs
        return {"status": "downloaded", "ok": True, "path": "x.exe", "verified": True}

    monkeypatch.setattr(service_module, "_download_app_update", fake_download)
    resp = api_client.post("/api/v1/app-update/download")
    assert resp.status_code == 200
    assert resp.json()["status"] == "downloaded"

    def failing_download(paths: Any, **kwargs: Any) -> dict[str, Any]:
        raise AppUpdateError("下载失败原因")

    monkeypatch.setattr(service_module, "_download_app_update", failing_download)
    resp = api_client.post("/api/v1/app-update/download")
    assert resp.status_code == 422
    assert "下载失败原因" in resp.json()["detail"]

    def fake_install(paths: Any, **kwargs: Any) -> dict[str, Any]:
        captured["install"] = kwargs
        return {"status": "manual", "ok": False, "launched": False}

    monkeypatch.setattr(service_module, "_install_app_update", fake_install)
    resp = api_client.post(
        "/api/v1/app-update/install", json={"confirm": True, "allow_unverified": True, "launch": False}
    )
    assert resp.status_code == 200
    assert captured["install"]["confirm"] is True
    assert captured["install"]["allow_unverified"] is True
    assert captured["install"]["launch"] is False

    monkeypatch.setattr(service_module, "_install_app_update", app_update_module.install_app_update)
    resp = api_client.post("/api/v1/app-update/install", json={"confirm": False})
    assert resp.status_code == 422
    assert "确认" in resp.json()["detail"]
    resp = api_client.post("/api/v1/app-update/install", json={"confirm": True})
    assert resp.status_code == 422
    assert "尚未下载更新包" in resp.json()["detail"]


def test_cli_update_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import local_ai_hub.cli as cli

    rc = cli.main(["--data-dir", str(tmp_path), "update", "status", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["checked"] is False
    assert data["current_version"] == APP_VERSION
    rc = cli.main(["--data-dir", str(tmp_path), "update", "status"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "当前版本" in out and "尚未检查" in out

    # Real service paths, offline: no sources reachable.
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    rc = cli.main(["--data-dir", str(tmp_path), "update", "check", "--source", "github", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert data["sources"][0]["status"] == "error"
    assert data["update_available"] is False
    rc = cli.main(["--data-dir", str(tmp_path), "update", "check"])
    assert rc == 1
    out = capsys.readouterr().out
    # Offline is reported calmly (v0.12.2); it is not worded as a program failure.
    assert "当前网络不可用" in out or "无法检查软件更新" in out
    assert "检查软件更新失败" not in out
    assert "LAH_DISABLE_NETWORK" in out

    # No candidate yet → download fails cleanly (exit 1, message on stderr).
    rc = cli.main(["--data-dir", str(tmp_path), "update", "download", "--json"])
    assert rc == 1
    assert "尚未获取可下载的更新" in capsys.readouterr().err

    # Install without --confirm → exit 2.
    rc = cli.main(["--data-dir", str(tmp_path), "update", "install", "--json"])
    assert rc == 2
    assert "确认" in capsys.readouterr().err
    rc = cli.main(["--data-dir", str(tmp_path), "update", "install", "--confirm", "--json"])
    assert rc == 2
    assert "尚未下载更新包" in capsys.readouterr().err

    # Fake service for the success paths.
    calls: dict[str, Any] = {}

    class FakeService:
        def __init__(self, paths: Any = None, auto_scan: bool = False, background_sync: bool = True) -> None:
            self.paths = paths

        def check_app_update(self, sources: Any = None) -> dict[str, Any]:
            calls["check_sources"] = sources
            return {
                "current_version": APP_VERSION,
                "update_available": True,
                "message": "发现新版本 v9.9.9（来源：GitHub Releases）",
                "latest": {
                    "version": "9.9.9",
                    "source_label": "GitHub Releases",
                    "published_at": "2026-12-20T00:00:00Z",
                    "size_bytes": 2048,
                    "sha256_provided": True,
                    "download_url": EXE_URL,
                    "release_url": "https://github.com/o/r/releases/tag/v9.9.9",
                    "notes": "更新说明正文",
                },
                "sources": [{"label": "GitHub Releases", "status": "ok", "message": "v9.9.9"}],
                "errors": [],
            }

        def download_app_update(self, output_dir: Any = None) -> dict[str, Any]:
            calls["download_output"] = output_dir
            return {
                "status": "downloaded",
                "message": "更新包已下载并通过 SHA-256 校验",
                "path": str(Path(output_dir or tmp_path) / "LocalAIHub.exe"),
                "sha256": SUM_A,
                "sha256_status": "verified",
            }

        def install_app_update(self, **kwargs: Any) -> dict[str, Any]:
            calls["install"] = kwargs
            return {
                "status": "scheduled",
                "ok": True,
                "message": "已安排安装并重启",
                "script_path": str(tmp_path / "apply_update.bat"),
            }

    monkeypatch.setattr(cli, "HubService", FakeService)
    rc = cli.main(["--data-dir", str(tmp_path), "update", "check", "--source", "github"])
    out = capsys.readouterr().out
    assert rc == 0
    assert calls["check_sources"] == ["github"]
    assert "最新可用版本：v9.9.9" in out
    assert "发布时间" in out and "下载大小" in out
    assert "更新说明正文" in out

    rc = cli.main(["--data-dir", str(tmp_path), "update", "check", "--json"])
    assert rc == 0
    assert calls["check_sources"] is None
    assert json.loads(capsys.readouterr().out)["update_available"] is True

    custom = str(tmp_path / "custom")
    rc = cli.main(["--data-dir", str(tmp_path), "update", "download", "--output", custom])
    out = capsys.readouterr().out
    assert rc == 0
    assert calls["download_output"] == custom
    assert "保存位置" in out and "校验状态：verified" in out

    rc = cli.main(
        ["--data-dir", str(tmp_path), "update", "install", "--confirm", "--allow-unverified", "--no-launch", "--json"]
    )
    assert rc == 0
    assert calls["install"] == {"confirm": True, "allow_unverified": True, "launch": False}
    assert json.loads(capsys.readouterr().out)["status"] == "scheduled"
