"""v0.13.2: signed latest.json update manifest, resumable downloads, health-check/rollback."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from local_ai_hub import app_update as app_update_module
from local_ai_hub.app_update import (
    AppUpdateError,
    app_update_status,
    build_apply_setup_script,
    check_app_update,
    cleanup_pending_update,
    download_app_update,
    fetch_manifest_candidate,
    pending_update_recovery,
    updates_dir,
)
from local_ai_hub.config import APP_VERSION, AppPaths
from local_ai_hub.online_update import (
    OnlineUpdateError,
    parse_manifest_urls,
    resolve_online_config,
    update_online_config,
    validate_manifest_url,
)
from local_ai_hub.security import ed25519
from local_ai_hub.security.integrity import SIGNATURE_DOMAIN, sign_release_bytes

EXE_NAME = "LocalAIHub-Setup-99.0.0.exe"
CDN1 = "https://cdn1.example.org/lah/latest.json"
CDN2 = "https://cdn2.example.org/lah/latest.json"
EXE_CDN = f"https://dl.example.org/lah/{EXE_NAME}"
EXE_GH = f"https://github.com/i-am-cie/local-ai-hub-next/releases/download/v99.0.0/{EXE_NAME}"
EXE_GH_FALLBACK = "https://github.com/i-am-cie/local-ai-hub-next/releases/download/v9.9.9/LocalAIHub.exe"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> Any:
    for name in (
        "LAH_APP_UPDATE_MANIFEST_URLS",
        "LAH_APP_UPDATE_MANIFEST_URL",
        "LAH_APP_UPDATE_USE_MANIFEST",
        "LAH_APP_UPDATE_USE_GITHUB",
        "LAH_APP_UPDATE_USE_SUPABASE",
        "LAH_ALLOW_CUSTOM_UPDATE_HOST",
        "LAH_DISABLE_NETWORK",
        "LAH_REQUIRE_UPDATE_SIGNATURE",
        "LAH_TRUSTED_RELEASE_KEYS",
        "SUPABASE_URL",
        "SUPABASE_ANON_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    yield


@pytest.fixture
def signing_key(monkeypatch: pytest.MonkeyPatch) -> str:
    seed, public = ed25519.generate_keypair()
    monkeypatch.setenv("LAH_TRUSTED_RELEASE_KEYS", public)
    return seed


def _package_signature(seed: str, content: bytes) -> str:
    digest = hashlib.sha256(content).hexdigest().encode("ascii")
    return ed25519.sign(SIGNATURE_DOMAIN + digest, seed).hex()


def _manifest_payload(
    seed: str,
    content: bytes,
    *,
    version: str = "99.0.0",
    asset_name: str = EXE_NAME,
    download_urls: list[str] | None = None,
    min_version: str = "",
    notes: str = "中文更新说明",
) -> tuple[bytes, str]:
    payload: dict[str, Any] = {
        "schema": 1,
        "version": version,
        "title": f"Local AI Hub {version}",
        "published_at": "2026-12-22T00:00:00Z",
        "min_version": min_version,
        "notes": notes,
        "release_url": f"https://github.com/i-am-cie/local-ai-hub-next/releases/tag/v{version}",
        "package": {
            "name": asset_name,
            "kind": "setup",
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "signature": _package_signature(seed, content),
        },
        "download_urls": download_urls or [EXE_CDN, EXE_GH],
    }
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return raw, sign_release_bytes(raw, seed)


def _manifest_transport(entries: dict[str, tuple[bytes, str] | tuple[int, str]]) -> httpx.MockTransport:
    """Route manifest URLs and ``.sig`` sidecars; int means HTTP error status."""

    def handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url not in entries:
            return httpx.Response(404, text="not found")
        first, second = entries[url]
        if isinstance(first, int):
            return httpx.Response(first, text=second)
        return httpx.Response(200, content=first)

    return httpx.MockTransport(handle)


def _manifest_env(monkeypatch: pytest.MonkeyPatch, urls: list[str], *, fallback: bool = False) -> None:
    monkeypatch.setenv("LAH_APP_UPDATE_MANIFEST_URLS", ",".join(urls))
    if fallback:
        monkeypatch.delenv("LAH_APP_UPDATE_USE_GITHUB", raising=False)
        monkeypatch.delenv("LAH_APP_UPDATE_USE_SUPABASE", raising=False)
    else:
        monkeypatch.setenv("LAH_APP_UPDATE_USE_GITHUB", "0")
        monkeypatch.setenv("LAH_APP_UPDATE_USE_SUPABASE", "0")


def _github_release(version: str = "9.9.9") -> dict[str, Any]:
    sum_a = "a" * 64
    return {
        "tag_name": f"v{version}",
        "name": f"Local AI Hub v{version}",
        "body": "fallback notes",
        "published_at": "2026-12-20T01:00:00Z",
        "html_url": f"https://github.com/i-am-cie/local-ai-hub-next/releases/tag/v{version}",
        "prerelease": False,
        "draft": False,
        "assets": [
            {
                "name": "LocalAIHub.exe",
                "size": 2048,
                "browser_download_url": EXE_GH_FALLBACK,
                "digest": f"sha256:{sum_a}",
            }
        ],
    }


# ------------------------------------------------------- manifest URL/config
def test_manifest_url_validation_and_env_priority(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    assert validate_manifest_url("https://cdn.example.com/releases/latest.json") == (
        "https://cdn.example.com/releases/latest.json"
    )
    assert validate_manifest_url("https://oss-cn.example.com/bucket/latest.json") == (
        "https://oss-cn.example.com/bucket/latest.json"
    )
    for bad, match in (
        ("", "为空"),
        ("http://cdn.example.com/latest.json", "https://"),
        ("https://user:pw@cdn.example.com/latest.json", "凭据"),
        ("https://cdn.example.com:8443/latest.json", "443"),
        ("https://cdn.example.com/latest.txt", ".json"),
        ("https://cdn.example.com/latest.json#frag", "fragment"),
    ):
        with pytest.raises(OnlineUpdateError, match=match):
            validate_manifest_url(bad)
    assert parse_manifest_urls("https://a.example/latest.json; https://b.example/x.json") == [
        "https://a.example/latest.json",
        "https://b.example/x.json",
    ]
    assert parse_manifest_urls(["https://a.example/latest.json", "https://a.example/latest.json"]) == [
        "https://a.example/latest.json"
    ]
    with pytest.raises(OnlineUpdateError):
        parse_manifest_urls([f"https://m{i}.example/latest.json" for i in range(9)])

    # Persisted settings work when no env override exists.
    cfg = update_online_config(tmp_paths, {"app_update": {"manifest_urls": [CDN1, CDN2], "use_manifest": True}})
    assert cfg.app_update.manifest_urls == [CDN1, CDN2]
    assert cfg.app_update.manifest_enabled is True
    resolved = resolve_online_config(tmp_paths)
    assert resolved.app_update.manifest_urls == [CDN1, CDN2]
    assert resolved.app_update.masked()["manifest_urls"] == [CDN1, CDN2]

    # LAH_APP_UPDATE_MANIFEST_URLS > LAH_APP_UPDATE_MANIFEST_URL > settings.
    monkeypatch.setenv("LAH_APP_UPDATE_MANIFEST_URL", CDN2)
    assert resolve_online_config(tmp_paths).app_update.manifest_urls == [CDN2]
    monkeypatch.setenv("LAH_APP_UPDATE_MANIFEST_URLS", f"{CDN1},{CDN2}")
    assert resolve_online_config(tmp_paths).app_update.manifest_urls == [CDN1, CDN2]
    monkeypatch.setenv("LAH_APP_UPDATE_USE_MANIFEST", "0")
    cfg_off = resolve_online_config(tmp_paths)
    assert cfg_off.app_update.use_manifest is False
    assert cfg_off.app_update.manifest_enabled is False


# --------------------------------------------------------- signed manifest check
def test_signed_manifest_priority_and_multisource_fallback(
    tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch, signing_key: str
) -> None:
    content = b"FAKE-SETUP-BYTES" * 30
    raw, sig = _manifest_payload(signing_key, content, version="99.0.0")
    bad_raw = raw.replace(b"99.0.0", b"99.0.1", 1)
    # First candidate has a tampered payload (signature mismatch); second is valid.
    transport = _manifest_transport(
        {
            CDN1: (bad_raw, sig),
            f"{CDN1}.sig": (sig.encode(), ""),
            CDN2: (raw, sig),
            f"{CDN2}.sig": (sig.encode(), ""),
        }
    )
    _manifest_env(monkeypatch, [CDN1, CDN2])
    report = check_app_update(tmp_paths, transport=transport)
    assert report["outcome"] == "update_available"
    assert report["update_available"] is True
    assert report["latest"]["version"] == "99.0.0"
    assert report["latest"]["source"] == "manifest"
    assert report["latest"]["source_label"] == "签名更新清单"
    assert report["latest"]["manifest_url"] == CDN2
    assert report["latest"]["manifest_signature_valid"] is True
    assert report["latest"]["download_urls"] == [EXE_CDN, EXE_GH]
    assert report["latest"]["download_url"] == EXE_CDN
    assert report["latest"]["sha256_provided"] is True and report["latest"]["signature_provided"] is True
    assert [s["source"] for s in report["sources"]] == ["manifest"]
    assert report["sources"][0]["status"] == "ok"
    assert "签名更新清单" in report["sources"][0]["label"]

    # Manifest signature is rejected and fallback GitHub still works with Chinese error note.
    bad_transport = _manifest_transport(
        {
            CDN1: (bad_raw, sig),
            f"{CDN1}.sig": (sig.encode(), ""),
        }
    )
    _manifest_env(monkeypatch, [CDN1])
    monkeypatch.setenv("LAH_APP_UPDATE_USE_GITHUB", "1")
    monkeypatch.setenv("LAH_APP_UPDATE_USE_SUPABASE", "0")

    def fallback_handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == CDN1:
            return httpx.Response(200, content=bad_raw)
        if url == f"{CDN1}.sig":
            return httpx.Response(200, content=sig.encode())
        if "api.github.com" in url:
            return httpx.Response(200, json=_github_release("9.9.9"))
        return httpx.Response(404)

    report_fb = check_app_update(tmp_paths, transport=httpx.MockTransport(fallback_handle))
    assert report_fb["latest"]["source"] == "github"
    assert report_fb["latest"]["version"] == "9.9.9"
    assert [s["source"] for s in report_fb["sources"]] == ["manifest", "github"]
    assert report_fb["sources"][0]["status"] == "error"
    assert any("Ed25519 签名校验失败" in err for err in report_fb["errors"])
    assert "拒绝" in report_fb["errors"][0]

    # All candidates invalid and fallback disabled => refuse update with Chinese message.
    _manifest_env(monkeypatch, [CDN1])
    report_bad = check_app_update(tmp_paths, transport=bad_transport)
    assert report_bad["outcome"] == "error"
    assert report_bad["latest"] is None
    assert report_bad["update_available"] is False
    assert "签名校验失败" in report_bad["message"] and "拒绝" in report_bad["message"]
    assert any("签名校验失败" in err for err in report_bad["errors"])


def test_manifest_below_min_version_is_manual_only(
    tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch, signing_key: str
) -> None:
    content = b"FAKE"
    raw, sig = _manifest_payload(signing_key, content, version="99.0.0", min_version="99.5.0")
    transport = _manifest_transport({CDN1: (raw, sig), f"{CDN1}.sig": (sig.encode(), "")})
    _manifest_env(monkeypatch, [CDN1])
    report = check_app_update(tmp_paths, transport=transport)
    latest = report["latest"]
    assert latest["below_min_version"] is True
    assert latest["downloadable"] is False
    assert "最低版本" in latest["download_error"] and "手动下载" in latest["download_error"]
    with pytest.raises(AppUpdateError, match="无法下载更新"):
        download_app_update(tmp_paths, candidate=latest, transport=transport)


def test_fetch_manifest_rejects_bad_signature_and_network(monkeypatch: pytest.MonkeyPatch, signing_key: str) -> None:
    content = b"X" * 50
    raw, sig = _manifest_payload(signing_key, content)
    # Missing sidecar
    t_missing = _manifest_transport({CDN1: (raw, sig)})
    with pytest.raises(AppUpdateError, match="签名文件下载失败"):
        fetch_manifest_candidate(CDN1, transport=t_missing)
    # Invalid signature
    t_bad = _manifest_transport({CDN1: (raw, sig), f"{CDN1}.sig": (b"0" * 128, "")})
    with pytest.raises(AppUpdateError, match="签名校验失败"):
        fetch_manifest_candidate(CDN1, transport=t_bad)
    # Invalid JSON after valid signature
    bad_json = b"{not-json"
    t_json = _manifest_transport(
        {CDN1: (bad_json, sig), f"{CDN1}.sig": (sign_release_bytes(bad_json, signing_key).encode(), "")}
    )
    with pytest.raises(AppUpdateError, match="不是合法 JSON"):
        fetch_manifest_candidate(CDN1, transport=t_json)

    # Network failure
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    with pytest.raises(AppUpdateError, match="更新清单下载失败"):
        fetch_manifest_candidate(CDN1, transport=httpx.MockTransport(boom))


def test_manifest_download_custom_host_and_mirror_fallback(
    tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch, signing_key: str
) -> None:
    content = b"SETUP-FROM-CDN" * 80
    raw, sig = _manifest_payload(signing_key, content)
    transport = _manifest_transport({CDN1: (raw, sig), f"{CDN1}.sig": (sig.encode(), "")})
    _manifest_env(monkeypatch, [CDN1])
    report = check_app_update(tmp_paths, transport=transport)
    latest = report["latest"]
    bad_url = "https://broken.example.org/lah/missing.exe"

    def download_handle(request: httpx.Request) -> httpx.Response:
        if str(request.url) == bad_url:
            return httpx.Response(404)
        if str(request.url) == EXE_CDN:
            return httpx.Response(200, content=content, headers={"content-length": str(len(content))})
        return httpx.Response(404)

    candidate = dict(latest, download_url=bad_url, download_urls=[bad_url, EXE_CDN])
    record = download_app_update(tmp_paths, candidate=candidate, transport=httpx.MockTransport(download_handle))
    assert record["verified"] is True
    assert record["download_url"] == EXE_CDN
    assert record["signature_valid"] is True
    assert record["source"] == "manifest"
    assert Path(record["path"]).read_bytes() == content
    assert "SHA-256" in record["message"]


# ------------------------------------------------------------ resumable download
def _download_candidate(**extra: Any) -> dict[str, Any]:
    cand: dict[str, Any] = {
        "version": "9.9.9",
        "download_url": EXE_GH_FALLBACK,
        "asset_name": "LocalAIHub.exe",
        "source": "github",
        "source_label": "GitHub Releases",
    }
    cand.update(extra)
    return cand


def test_download_part_resume_with_range_206(tmp_paths: AppPaths) -> None:
    content = b"0123456789abcdef" * 200
    half = len(content) // 2
    final = updates_dir(tmp_paths) / "LocalAIHub.exe"
    final.parent.mkdir(parents=True, exist_ok=True)
    part = final.with_name(final.name + ".part")
    part.write_bytes(content[:half])
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.headers.get("range") == f"bytes={half}-"
        rest = content[half:]
        return httpx.Response(
            206,
            content=rest,
            headers={
                "content-range": f"bytes {half}-{len(content) - 1}/{len(content)}",
                "content-length": str(len(rest)),
            },
        )

    good = hashlib.sha256(content).hexdigest()
    record = download_app_update(
        tmp_paths,
        candidate=_download_candidate(sha256=good),
        transport=httpx.MockTransport(handle),
    )
    assert record["verified"] is True
    assert record["size_bytes"] == len(content)
    assert final.read_bytes() == content
    assert not part.exists()
    assert len(seen) == 1


def test_download_server_ignores_range_restarts_fresh(tmp_paths: AppPaths) -> None:
    content = b"FULL-CONTENT" * 300
    final = updates_dir(tmp_paths) / "LocalAIHub.exe"
    final.parent.mkdir(parents=True, exist_ok=True)
    part = final.with_name(final.name + ".part")
    part.write_bytes(b"STALE-PARTIAL")
    seen: list[str | None] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("range"))
        return httpx.Response(200, content=content, headers={"content-length": str(len(content))})

    good = hashlib.sha256(content).hexdigest()
    record = download_app_update(
        tmp_paths,
        candidate=_download_candidate(sha256=good),
        transport=httpx.MockTransport(handle),
    )
    assert record["verified"] is True
    assert final.read_bytes() == content
    assert not part.exists()
    assert len(seen) == 2
    assert seen[0] == f"bytes={len(b'STALE-PARTIAL')}-"
    assert seen[1] is None


def test_download_range_416_clears_part_and_restarts(tmp_paths: AppPaths) -> None:
    content = b"AFTER-416" * 100
    final = updates_dir(tmp_paths) / "LocalAIHub.exe"
    final.parent.mkdir(parents=True, exist_ok=True)
    part = final.with_name(final.name + ".part")
    part.write_bytes(b"OLD-PART")
    seen: list[str | None] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("range"))
        if request.headers.get("range"):
            return httpx.Response(416)
        return httpx.Response(200, content=content, headers={"content-length": str(len(content))})

    good = hashlib.sha256(content).hexdigest()
    record = download_app_update(
        tmp_paths,
        candidate=_download_candidate(sha256=good),
        transport=httpx.MockTransport(handle),
    )
    assert record["verified"] is True
    assert final.read_bytes() == content
    assert not part.exists()
    assert len(seen) == 2 and seen[0] is not None and seen[1] is None


def test_download_hash_mismatch_retries_once_then_succeeds(tmp_paths: AppPaths) -> None:
    good_content = b"GOOD-BYTES" * 100
    bad_content = b"EVIL-BYTES" * 100
    calls = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=bad_content if calls == 1 else good_content)

    good = hashlib.sha256(good_content).hexdigest()
    record = download_app_update(
        tmp_paths,
        candidate=_download_candidate(sha256=good),
        transport=httpx.MockTransport(handle),
    )
    assert calls == 2
    assert record["verified"] is True
    assert Path(record["path"]).read_bytes() == good_content
    assert not Path(record["path"] + ".part").exists()


def test_curl_resume_and_range_ignored_args(
    tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch, signing_key: str
) -> None:
    content = b"CURL-FULL" * 100
    good = hashlib.sha256(content).hexdigest()
    final = updates_dir(tmp_paths) / "LocalAIHub.exe"
    final.parent.mkdir(parents=True, exist_ok=True)
    part = final.with_name(final.name + ".part")
    part.write_bytes(b"CURL-")

    calls: list[tuple[str, list[str]]] = []

    class FakePopen:
        def __init__(self, args: list[str], **kwargs: Any) -> None:
            self.returncode = 0
            self.args = args
            self.target = Path(args[args.index("-o") + 1])
            # If resuming, append the remainder; otherwise overwrite full file.
            if "-C" in args:
                existing = self.target.read_bytes() if self.target.is_file() else b""
                self.target.write_bytes(existing + content[len(existing) :])
            else:
                self.target.write_bytes(content)

        def communicate(self) -> tuple[bytes, bytes]:
            return b"", b""

    resolved: list[int] = []

    def fake_resolve(url: str, **kwargs: Any) -> tuple[str, int | None, bool]:
        resume_from = kwargs.get("resume_from", 0)
        resolved.append(resume_from)
        if resume_from > 0:
            return url, len(content), True
        return url, len(content), False

    monkeypatch.setattr(app_update_module, "curl_executable", lambda: "C:/fake/curl.exe")
    monkeypatch.setattr(app_update_module, "_resolve_download_target", fake_resolve)

    def fake_popen(args, **kwargs):
        calls.append((str(args), args))
        return FakePopen(args, **kwargs)

    monkeypatch.setattr(app_update_module.subprocess, "Popen", fake_popen)
    record = download_app_update(tmp_paths, candidate=_download_candidate(sha256=good), use_curl=True)
    assert record["verified"] is True
    assert resolved[0] == len(b"CURL-")
    assert any("-C" in args and "-" in args for _s, args in calls)
    assert final.read_bytes() == content
    assert not part.exists()

    # Second run: server ignores Range => resume_from reset, part cleared, fresh curl without -C.
    final.unlink(missing_ok=True)
    part.write_bytes(b"STALE")
    calls.clear()
    resolved.clear()

    def fake_resolve_ignored(url: str, **kwargs: Any) -> tuple[str, int | None, bool]:
        resume_from = kwargs.get("resume_from", 0)
        resolved.append(resume_from)
        return url, len(content), False

    monkeypatch.setattr(app_update_module, "_resolve_download_target", fake_resolve_ignored)
    record2 = download_app_update(tmp_paths, candidate=_download_candidate(sha256=good), use_curl=True)
    assert record2["verified"] is True
    assert resolved[0] == len(b"STALE")
    assert "-C" not in calls[-1][1]
    assert final.read_bytes() == content


def test_curl_download_args_keep_speed_limits_and_resume_flag() -> None:
    part = Path("C:/tmp/update.exe.part")
    args = app_update_module._curl_download_args("curl.exe", EXE_GH_FALLBACK, part, timeout=30, resume=True)
    assert "--speed-time" in args and "--speed-limit" in args and "--max-time" in args
    assert args[args.index("-C") + 1] == "-"
    args_fresh = app_update_module._curl_download_args("curl.exe", EXE_GH_FALLBACK, part, timeout=30, resume=False)
    assert "-C" not in args_fresh


# ---------------------------------------------------- health check / rollback
def test_health_check_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from local_ai_hub import desktop_app

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    data_dir = tmp_path / "health-data"
    code = desktop_app.main(["--health-check", "--data-dir", str(data_dir)])
    assert code == 0
    payload = json.loads((data_dir / "updates" / "health_check.json").read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert payload["version"] == APP_VERSION
    assert payload["checks"]["data_dir_writable"] is True
    assert payload["checks"]["modules_import"] is True
    assert payload["checks"]["integrity_status"] in {"ok", "skipped", "unavailable"}


def test_apply_setup_script_contract_v0132(tmp_path: Path) -> None:
    script = build_apply_setup_script(
        setup_path=tmp_path / "upd" / "LocalAIHub-Setup-0.13.2.exe",
        target_exe=tmp_path / "app" / "LocalAIHub.exe",
        install_dir=tmp_path / "app",
        data_dir=tmp_path / "data",
        log_path=tmp_path / "upd" / "apply_update.log",
        old_version="0.13.1",
        new_version="0.13.2",
        health_timeout=30,
    )
    for snippet in (
        "robocopy",
        "/XD",
        "previous",
        "pending.txt",
        "attrib +h",
        "--health-check",
        "--data-dir",
        "-WindowStyle Hidden",
        "WaitForExit",
        "Kill()",
        "exit 124",
        "健康检查失败",
        "自动回滚",
        "已从备份恢复上一版",
        'del /F /Q "!PENDING!"',
        'rmdir /S /Q "!BACKUP!"',
        'start "" /B',
        'del "%~f0"',
    ):
        assert snippet in script, snippet
    assert "copy /Y" not in script


@pytest.mark.skipif(sys.platform != "win32", reason="Windows batch helper test")
def test_apply_setup_batch_success_and_failure_rollback(tmp_path: Path) -> None:
    whoami = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "whoami.exe"
    assert whoami.is_file()

    def run_case(case: str, setup_ok: bool, health_cmd: str) -> tuple[int, Path, Path, str]:
        base = tmp_path / case
        install = base / "app"
        data = base / "data"
        upd = data / "updates"
        install.mkdir(parents=True)
        upd.mkdir(parents=True)
        target = install / f"FakeHubUpdate{os.getpid()}.exe"
        shutil.copy2(whoami, target)
        marker = install / "version.txt"
        marker.write_text("OLD", encoding="utf-8")
        (install / "data").mkdir()
        (install / "data" / "user.db").write_text("USER-DATA", encoding="utf-8")

        setup = base / "fake_setup.cmd"
        if setup_ok:
            setup.write_text(
                f'@echo off\r\necho NEW> "{marker}"\r\nexit /b 0\r\n',
                encoding="utf-8",
            )
        else:
            setup.write_text("@echo off\r\nexit /b 3\r\n", encoding="utf-8")
        log = upd / "apply_update.log"
        script_path = upd / "apply_update.bat"
        script = build_apply_setup_script(
            setup_path=setup,
            target_exe=target,
            install_dir=install,
            data_dir=data,
            log_path=log,
            old_version="0.13.1",
            new_version="0.13.2",
            health_timeout=10,
            health_command=health_cmd,
        )
        script_path.write_text(script, encoding="utf-8")
        import subprocess

        completed = subprocess.run(
            ["cmd.exe", "/c", str(script_path)],
            cwd=str(base),
            capture_output=True,
            timeout=90,
            check=False,
        )
        log_text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
        return completed.returncode, marker, data, log_text

    # Success: new version stays, pending marker + backup removed, user data untouched.
    rc, marker, data, log_text = run_case("success", True, "cmd /c exit /b 0")
    assert rc == 0, log_text
    assert marker.read_text(encoding="utf-8").strip() == "NEW"
    assert "健康检查通过" in log_text
    assert "已备份当前安装目录" in log_text
    rollback_root = data / "updates" / "rollback"
    assert not (rollback_root / "pending.txt").exists()
    assert not (rollback_root / "previous").exists()
    assert (data / "updates" / "apply_update.log").is_file()

    # Health check failure: rollback restores old files, clears pending/backup, logs Chinese reason.
    rc, marker, data, log_text = run_case("health_fail", True, "cmd /c exit /b 7")
    assert rc == 1, log_text
    assert marker.read_text(encoding="utf-8").strip() == "OLD"
    assert "健康检查失败" in log_text and "已从备份恢复上一版" in log_text
    rollback_root = data / "updates" / "rollback"
    assert not (rollback_root / "pending.txt").exists()
    assert not (rollback_root / "previous").exists()
    assert (data / "updates" / "apply_update.log").is_file()

    # Timeout (124) and Setup failure also roll back.
    rc, marker, data, log_text = run_case("timeout", True, "cmd /c exit /b 124")
    assert rc == 1 and marker.read_text(encoding="utf-8").strip() == "OLD"
    assert "124" in log_text and "已从备份恢复上一版" in log_text
    rc, marker, data, log_text = run_case("setup_fail", False, "cmd /c exit /b 0")
    assert rc == 1 and marker.read_text(encoding="utf-8").strip() == "OLD"
    assert "Setup/健康检查失败" in log_text and "已从备份恢复上一版" in log_text


def test_pending_update_recovery_prompts_and_cleans(tmp_paths: AppPaths) -> None:
    rollback_root = tmp_paths.data_dir / "updates" / "rollback"
    backup = rollback_root / "previous"
    (backup / "_internal").mkdir(parents=True)
    (backup / "_internal" / "old.dll").write_bytes(b"OLD")
    pending = rollback_root / "pending.txt"
    pending.write_text(
        "\n".join(
            [
                f"backup={backup}",
                f"target={tmp_paths.data_dir / 'app' / 'LocalAIHub.exe'}",
                f"install={tmp_paths.data_dir / 'app'}",
                f"data={tmp_paths.data_dir}",
                "old_version=0.13.1",
                "new_version=99.0.0",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    notice = pending_update_recovery(tmp_paths)
    assert notice["pending"] is True
    assert notice["status"] == "interrupted"
    assert str(backup) in notice["message"]
    assert "断电" in notice["message"] or "取消" in notice["message"]
    status = app_update_status(tmp_paths)
    assert status["recovery_notice"]["pending"] is True

    # If the running version already reached/exceeded the target, clean up stale marker+backup.
    pending.write_text("old_version=0.13.1\nnew_version=0.0.1\n", encoding="utf-8")
    cleaned_notice = pending_update_recovery(tmp_paths)
    assert cleaned_notice["pending"] is False
    assert cleaned_notice["status"] == "cleaned"
    assert not pending.exists()
    assert not backup.exists()
    assert cleanup_pending_update(tmp_paths) is True


def test_apply_setup_rejects_unsafe_rollback_paths(tmp_path: Path) -> None:
    with pytest.raises(AppUpdateError, match="回滚"):
        build_apply_setup_script(
            setup_path=tmp_path / "s.exe",
            target_exe=tmp_path / "app" / "LocalAIHub.exe",
            install_dir=tmp_path / "app",
            data_dir=tmp_path / "data",
            log_path=tmp_path / "apply.log",
            backup_dir=tmp_path / "other" / "previous",
        )
    with pytest.raises(AppUpdateError, match="安装目录"):
        build_apply_setup_script(
            setup_path=tmp_path / "s.exe",
            target_exe=Path("C:/LocalAIHub.exe"),
            install_dir=Path("C:/"),
            data_dir=tmp_path / "data",
            log_path=tmp_path / "apply.log",
        )
