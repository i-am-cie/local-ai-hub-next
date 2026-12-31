"""v0.31.0 follow-up: high-value unit tests for app_update uncovered paths.

Focus on download/resume/timeout/cancel, hash and signature verification,
install-plan generation and platform/path validation, failure rollback and
cleanup.  All network access is replaced by fake transports / fakes; no real
installer, registry entry or user directory is touched.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

import local_ai_hub.app_update as au
from local_ai_hub.app_update import (
    AppUpdateError,
    SupabaseReleaseClient,
    app_update_status,
    build_install_plan,
    candidate_from_github_release,
    candidate_from_manifest,
    candidate_from_supabase_row,
    check_app_update,
    cleanup_pending_update,
    download_app_update,
    fetch_github_release,
    fetch_manifest_candidate,
    install_app_update,
    load_update_state,
    manifest_download_urls,
    pending_update_recovery,
    save_update_state,
    updates_dir,
    validate_download_url,
)
from local_ai_hub.config import APP_VERSION, AppPaths
from local_ai_hub.security import ed25519
from local_ai_hub.security.integrity import SIGNATURE_DOMAIN, sign_release_bytes
from local_ai_hub.supabase_sync import SupabaseConfig, SupabaseError

EXE_URL = "https://github.com/i-am-cie/local-ai-hub-next/releases/download/v9.9.9/LocalAIHub.exe"
EXE_CDN = "https://dl.example.org/lah/LocalAIHub-Setup-99.0.0.exe"
GH_API = "https://api.github.com/repos/owner/repo/releases/latest"
SUM_A = "a" * 64
SUM_B = "b" * 64
GOOD_SIG = "0" * 128


# --------------------------------------------------------------------------- helpers
def _paths(tmp_path: Path) -> AppPaths:
    return AppPaths.resolve(data_dir=tmp_path / "data")


def _candidate(**extra: Any) -> dict[str, Any]:
    cand: dict[str, Any] = {
        "version": "9.9.9",
        "download_url": EXE_URL,
        "sha256": "",
        "asset_name": "LocalAIHub.exe",
        "source": "github",
        "source_label": "GitHub Releases",
    }
    cand.update(extra)
    return cand


def _package_signature(seed: str, content: bytes) -> str:
    digest = hashlib.sha256(content).hexdigest().encode("ascii")
    return ed25519.sign(SIGNATURE_DOMAIN + digest, seed).hex()


def _manifest_dict(
    seed: str,
    content: bytes,
    *,
    version: str = "99.0.0",
    name: str = "LocalAIHub-Setup-99.0.0.exe",
    urls: list[str] | None = None,
    package_over: dict[str, Any] | None = None,
    **over: Any,
) -> dict[str, Any]:
    package: dict[str, Any] = {
        "name": name,
        "kind": "setup",
        "size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "signature": _package_signature(seed, content),
    }
    if package_over:
        package.update(package_over)
    manifest: dict[str, Any] = {
        "schema": 1,
        "version": version,
        "title": f"Local AI Hub {version}",
        "notes": "signed manifest",
        "release_url": "https://github.com/i-am-cie/local-ai-hub-next/releases/tag/v99.0.0",
        "package": package,
        "download_urls": [EXE_CDN] if urls is None else urls,
    }
    manifest.update(over)
    return manifest


@pytest.fixture
def release_keys(monkeypatch: pytest.MonkeyPatch) -> str:
    seed, public = generate_keypair()
    monkeypatch.setenv("LAH_TRUSTED_RELEASE_KEYS", public)
    return seed


def generate_keypair() -> tuple[str, str]:
    return ed25519.generate_keypair()


# ------------------------------------------------------------------- state helpers
def test_checked_at_epoch_accepts_none_or_bad_values() -> None:
    assert au._checked_at_epoch(None) is None
    assert au._checked_at_epoch("") is None
    assert au._checked_at_epoch("not-a-date") is None
    assert au._checked_at_epoch(12345) is None
    assert au._checked_at_epoch(["2026-01-01"]) is None
    epoch = au._checked_at_epoch("2026-12-20T00:00:00+00:00")
    assert epoch is not None and epoch > 0


def test_load_update_state_corrupt_and_non_dict(tmp_paths: AppPaths) -> None:
    state_file = au.update_state_file(tmp_paths)
    assert load_update_state(tmp_paths) == {}

    state_file.write_text("{broken-json", encoding="utf-8")
    assert load_update_state(tmp_paths) == {}

    state_file.write_text("[1, 2, 3]", encoding="utf-8")
    assert load_update_state(tmp_paths) == {}

    state_file.write_text('{"version": "9.9.9"}', encoding="utf-8")
    assert load_update_state(tmp_paths) == {"version": "9.9.9"}


def test_save_update_state_swallows_oserror(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(au, "atomic_write_json", _boom)
    # Must not raise; the failure is only logged.
    save_update_state(tmp_paths, {"last_check": {"version": "1"}})
    assert not au.update_state_file(tmp_paths).is_file()


# ----------------------------------------------------------------------- URL rules
def test_validate_download_url_invalid_port() -> None:
    with pytest.raises(AppUpdateError, match="合法 URL|端口"):
        validate_download_url("https://github.com:abc/release.exe")


def test_manifest_download_urls_validates_and_dedups() -> None:
    good = EXE_CDN
    manifest: dict[str, Any] = {"download_urls": [good, good, 123, "http://evil.example/x.exe", None]}
    assert manifest_download_urls(manifest) == [good]

    assert manifest_download_urls({"download_url": good}) == [good]
    assert manifest_download_urls({}) == []
    assert manifest_download_urls({"download_urls": ["ftp://not-allowed/x.exe"]}) == []


# ------------------------------------------------------------ manifest candidates
def test_manifest_rejects_bad_signature(tmp_path: Path, release_keys: str) -> None:
    content = b"SETUP-BYTES"
    manifest = _manifest_dict(release_keys, content)
    raw = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    with pytest.raises(AppUpdateError, match="签名校验失败"):
        candidate_from_manifest(manifest, manifest_bytes=raw, manifest_url=EXE_CDN, signature_hex=GOOD_SIG)


def test_manifest_accepts_valid_signed_payload(tmp_path: Path, release_keys: str) -> None:
    content = b"SETUP-BYTES" * 20
    manifest = _manifest_dict(release_keys, content, version=APP_VERSION)
    raw = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    sig = sign_release_bytes(raw, release_keys)
    cand = candidate_from_manifest(manifest, manifest_bytes=raw, manifest_url=EXE_CDN, signature_hex=sig)
    assert cand["source"] == "manifest"
    assert cand["sha256_provided"] is True
    assert cand["signature_provided"] is True
    assert cand["package_kind"] == "setup"
    assert cand["downloadable"] is True
    assert cand["comparison"] == "same"


def test_manifest_rejects_non_dict_payload(tmp_path: Path, release_keys: str) -> None:
    raw = b'["not", "object"]'
    sig = sign_release_bytes(raw, release_keys)
    with pytest.raises(AppUpdateError, match="顶层必须是 JSON 对象"):
        candidate_from_manifest(json.loads(raw), manifest_bytes=raw, manifest_url=EXE_CDN, signature_hex=sig)


def test_manifest_rejects_unsupported_schema(tmp_path: Path, release_keys: str) -> None:
    content = b"x"
    manifest = _manifest_dict(release_keys, content, schema=2)
    raw = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    sig = sign_release_bytes(raw, release_keys)
    with pytest.raises(AppUpdateError, match="schema 不受支持"):
        candidate_from_manifest(manifest, manifest_bytes=raw, manifest_url=EXE_CDN, signature_hex=sig)


def test_manifest_rejects_invalid_version(tmp_path: Path, release_keys: str) -> None:
    content = b"x"
    manifest = _manifest_dict(release_keys, content, version="not-a-version")
    raw = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    sig = sign_release_bytes(raw, release_keys)
    with pytest.raises(AppUpdateError, match="版本号非法"):
        candidate_from_manifest(manifest, manifest_bytes=raw, manifest_url=EXE_CDN, signature_hex=sig)


def test_manifest_rejects_bad_package(tmp_path: Path, release_keys: str) -> None:
    raw = json.dumps({"version": "9.9.9", "package": "not-an-object"}, ensure_ascii=False).encode("utf-8")
    sig = sign_release_bytes(raw, release_keys)
    with pytest.raises(AppUpdateError, match="package 对象"):
        candidate_from_manifest(json.loads(raw), manifest_bytes=raw, manifest_url=EXE_CDN, signature_hex=sig)


@pytest.mark.parametrize("name", ["../evil.exe", "LocalAIHub.msi", "LocalAIHub"])
def test_manifest_rejects_bad_asset_name(tmp_path: Path, release_keys: str, name: str) -> None:
    content = b"x"
    manifest = _manifest_dict(release_keys, content, name=name)
    raw = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    sig = sign_release_bytes(raw, release_keys)
    with pytest.raises(AppUpdateError, match="package.name 非法"):
        candidate_from_manifest(manifest, manifest_bytes=raw, manifest_url=EXE_CDN, signature_hex=sig)


@pytest.mark.parametrize("size", [True, "12", 0, -5])
def test_manifest_rejects_bad_size(tmp_path: Path, release_keys: str, size: Any) -> None:
    content = b"x"
    manifest = _manifest_dict(release_keys, content)
    manifest["package"]["size"] = size
    raw = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    sig = sign_release_bytes(raw, release_keys)
    with pytest.raises(AppUpdateError, match="size 必须是正整数"):
        candidate_from_manifest(manifest, manifest_bytes=raw, manifest_url=EXE_CDN, signature_hex=sig)


def test_manifest_rejects_oversize_package(tmp_path: Path, release_keys: str) -> None:
    content = b"x"
    manifest = _manifest_dict(release_keys, content)
    manifest["package"]["size"] = au.MAX_APP_UPDATE_BYTES + 1
    raw = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    sig = sign_release_bytes(raw, release_keys)
    with pytest.raises(AppUpdateError, match="超过上限"):
        candidate_from_manifest(manifest, manifest_bytes=raw, manifest_url=EXE_CDN, signature_hex=sig)


def test_manifest_rejects_missing_sha256(tmp_path: Path, release_keys: str) -> None:
    content = b"x"
    manifest = _manifest_dict(release_keys, content)
    manifest["package"]["sha256"] = ""
    raw = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    sig = sign_release_bytes(raw, release_keys)
    with pytest.raises(AppUpdateError, match="sha256 缺失"):
        candidate_from_manifest(manifest, manifest_bytes=raw, manifest_url=EXE_CDN, signature_hex=sig)


def test_manifest_rejects_missing_signature(tmp_path: Path, release_keys: str) -> None:
    content = b"x"
    manifest = _manifest_dict(release_keys, content)
    manifest["package"]["signature"] = ""
    raw = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    sig = sign_release_bytes(raw, release_keys)
    with pytest.raises(AppUpdateError, match="signature 缺失"):
        candidate_from_manifest(manifest, manifest_bytes=raw, manifest_url=EXE_CDN, signature_hex=sig)


def test_manifest_rejects_without_download_urls(tmp_path: Path, release_keys: str) -> None:
    content = b"x"
    manifest = _manifest_dict(release_keys, content, urls=[])
    raw = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    sig = sign_release_bytes(raw, release_keys)
    with pytest.raises(AppUpdateError, match="下载地址"):
        candidate_from_manifest(manifest, manifest_bytes=raw, manifest_url=EXE_CDN, signature_hex=sig)


def test_manifest_drops_invalid_release_url(tmp_path: Path, release_keys: str) -> None:
    content = b"x"
    manifest = _manifest_dict(release_keys, content, release_url="https://evil.example/x")
    raw = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    sig = sign_release_bytes(raw, release_keys)
    cand = candidate_from_manifest(manifest, manifest_bytes=raw, manifest_url=EXE_CDN, signature_hex=sig)
    assert cand["release_url"] == ""


def test_manifest_package_kind_falls_back_to_exe(tmp_path: Path, release_keys: str) -> None:
    content = b"x"
    manifest = _manifest_dict(release_keys, content, name="LocalAIHub.exe", package_over={"kind": "weird"})
    raw = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    sig = sign_release_bytes(raw, release_keys)
    cand = candidate_from_manifest(manifest, manifest_bytes=raw, manifest_url=EXE_CDN, signature_hex=sig)
    assert cand["package_kind"] == "exe"


# ------------------------------------------------------------- compare helper
def test_compare_candidate_unknown_and_default_local() -> None:
    cand = au._compare_candidate({"version": "garbage"})
    assert cand["comparison"] == "unknown"
    assert cand["update_available"] is False

    newer = au._compare_candidate({"version": "999.0.0"})
    assert newer["comparison"] == "newer"
    older = au._compare_candidate({"version": "0.0.1"})
    assert older["comparison"] == "older"


# ------------------------------------------------------------- Supabase source
def _supa_cfg(url: str = "https://demo.supabase.co", key: str = "sb_public_demo_key") -> SupabaseConfig:
    return SupabaseConfig(url=url, anon_key=key)


def test_supabase_client_rejects_invalid_host() -> None:
    with pytest.raises(SupabaseError):
        SupabaseReleaseClient(_supa_cfg(url="https://evil.example", key="k"))


def _row(**extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": "latest",
        "version": "9.9.9",
        "title": "Local AI Hub 9.9.9",
        "notes": "notes",
        "download_url": EXE_URL,
        "sha256": SUM_A,
        "size_bytes": 123,
        "asset_name": "LocalAIHub.exe",
        "release_url": "https://github.com/i-am-cie/local-ai-hub-next/releases/tag/v9.9.9",
        "prerelease": False,
    }
    row.update(extra)
    return row


class _FakeResponse:
    def __init__(self, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def iter_bytes(self) -> list[bytes]:
        return [self._body]

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args: Any) -> bool:
        return False


class _FakeClient:
    last: dict[str, Any] = {}

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *_args: Any) -> bool:
        return False

    def stream(self, method: str, url: str, **kwargs: Any) -> _FakeResponse:
        _FakeClient.last = {"method": method, "url": url, "kwargs": kwargs}
        return _FakeResponse(200, json.dumps([_row()]).encode("utf-8"))


def test_supabase_client_uses_client_factory() -> None:
    created: list[dict[str, Any]] = []

    def factory(**kwargs: Any) -> _FakeClient:
        created.append(kwargs)
        return _FakeClient(**kwargs)

    client = SupabaseReleaseClient(_supa_cfg(), client_factory=factory)
    cand = client.fetch_latest()
    assert cand["version"] == "9.9.9"
    assert created and created[0]["follow_redirects"] is False
    assert _FakeClient.last["url"].startswith("https://demo.supabase.co/rest/v1/")


def test_supabase_response_size_guards() -> None:
    def transport(handler: Any) -> SupabaseReleaseClient:
        return SupabaseReleaseClient(_supa_cfg(), transport=httpx.MockTransport(handler))

    # Declared content-length exceeds the remote record limit.
    with pytest.raises(SupabaseError, match="大小上限"):
        transport(lambda r: httpx.Response(200, headers={"content-length": "999999999"}, json=[_row()])).fetch_latest()

    # Non-numeric content-length is treated as unknown size; small body accepted.
    good = transport(lambda r: httpx.Response(200, headers={"content-length": "abc"}, json=[_row()]))
    assert good.fetch_latest()["version"] == "9.9.9"

    # Body exceeds the limit while streaming.
    with pytest.raises(SupabaseError, match="大小上限"):
        transport(lambda r: httpx.Response(200, content=b"x" * (au.MAX_REMOTE_BYTES + 1))).fetch_latest()

    # Error bodies beyond 512 bytes are truncated before surfacing.
    with pytest.raises(SupabaseError, match="HTTP 500") as exc:
        transport(lambda r: httpx.Response(500, text="e" * 800)).fetch_latest()
    assert len(str(exc.value)) < 400


def test_supabase_row_drops_invalid_release_url() -> None:
    cand = candidate_from_supabase_row(_row(release_url="https://evil.example/x"))
    assert cand["release_url"] == ""


def test_supabase_row_bad_sha_and_size() -> None:
    with pytest.raises(SupabaseError, match="sha256 非法"):
        candidate_from_supabase_row(_row(sha256="zzz"))
    cand = candidate_from_supabase_row(_row(size_bytes="big", asset_name="", download_url=""))
    assert cand["size_bytes"] is None
    assert cand["downloadable"] is False


# ----------------------------------------------------------- raw fetch helpers
def test_fetch_bytes_url_missing_location() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302)

    with pytest.raises(AppUpdateError, match="缺少 Location"):
        au._fetch_bytes_url(EXE_URL, transport=httpx.MockTransport(handler), client_factory=None, timeout=10.0)


def test_fetch_bytes_url_oversize_body() -> None:
    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 100)

    with pytest.raises(AppUpdateError, match="超过大小上限"):
        au._fetch_bytes_url(
            EXE_URL, transport=httpx.MockTransport(handler), client_factory=None, timeout=10.0, max_bytes=20
        )


def test_fetch_bytes_url_redirect_loop() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": str(request.url)})

    with pytest.raises(AppUpdateError, match="重定向次数过多"):
        au._fetch_bytes_url(EXE_URL, transport=httpx.MockTransport(handler), client_factory=None, timeout=10.0)


def test_extract_sha256_from_text_preferred_and_generic() -> None:
    text = f"{SUM_B}  LocalAIHub.exe\n{SUM_A}  other.exe\n"
    assert au._extract_sha256_from_text(text, preferred_name="LocalAIHub.exe") == SUM_B
    assert au._extract_sha256_from_text(text) == SUM_B
    assert au._extract_sha256_from_text("no hash here") == ""


def test_extract_sha256_from_notes() -> None:
    assert au._extract_sha256_from_notes("", "LocalAIHub.exe") == ""
    line = f"安装包 SHA256: {SUM_A}"
    assert au._extract_sha256_from_notes(line, "LocalAIHub.exe") == SUM_A
    by_name = f"LocalAIHub.exe 摘要 {SUM_B}"
    assert au._extract_sha256_from_notes(by_name, "LocalAIHub.exe") == SUM_B
    fallback = f"sha-256  {SUM_A}  任意说明"
    assert au._extract_sha256_from_notes(fallback, "other.exe") == SUM_A
    assert au._extract_sha256_from_notes("no digest", "LocalAIHub.exe") == ""


# --------------------------------------------------------------- staging/exe
def test_cleanup_staging_missing_dir(tmp_path: Path) -> None:
    au._cleanup_staging(tmp_path / "nope")  # must not raise


def test_stage_verified_package_collision_reuses_second_token(
    tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = b"STAGED-COLLISION"
    source = updates_dir(tmp_paths) / "LocalAIHub.exe"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(content)
    calls = 0
    original_mkdir = Path.mkdir

    def colliding_mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise FileExistsError("exists")
        original_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", colliding_mkdir)
    staged = au._stage_verified_package(tmp_paths, source, verified_sha=hashlib.sha256(content).hexdigest())
    assert staged.is_file()
    assert staged.read_bytes() == content
    assert calls >= 2  # first token collided, second token succeeded


def test_pick_exe_asset_falls_back_to_first() -> None:
    assets = [
        {"name": "Other.exe", "browser_download_url": EXE_URL},
        {"name": "LocalAIHubTool.exe", "browser_download_url": EXE_URL},
    ]
    picked = au._pick_exe_asset(assets)
    assert picked is not None and picked["name"] == "Other.exe"
    assert au._pick_exe_asset([{"name": "note.txt"}]) is None


# --------------------------------------------------------- GitHub release parse
def _release(**extra: Any) -> dict[str, Any]:
    release: dict[str, Any] = {
        "tag_name": "v9.9.9",
        "name": "Local AI Hub v9.9.9",
        "body": "fallback notes",
        "published_at": "2026-12-20T01:00:00Z",
        "html_url": "https://github.com/owner/repo/releases/tag/v9.9.9",
        "prerelease": False,
        "draft": False,
        "assets": [{"name": "LocalAIHub.exe", "size": 2048, "browser_download_url": EXE_URL}],
    }
    release.update(extra)
    return release


def test_github_release_invalid_html_url_falls_back_to_constructed() -> None:
    cand = candidate_from_github_release(_release(html_url="https://evil.example/x"), repo="owner/repo")
    assert cand["release_url"] == "https://github.com/owner/repo/releases/tag/v9.9.9"


def test_github_release_invalid_digest_falls_back() -> None:
    assets = [{"name": "LocalAIHub.exe", "browser_download_url": EXE_URL, "digest": "sha256:zzz"}]
    cand = candidate_from_github_release(_release(assets=assets), repo="owner/repo")
    assert cand["sha256"] == ""
    assert cand["sha256_provided"] is False


def test_github_release_sidecar_fetch_failure_then_notes() -> None:
    sidecar = "https://github.com/owner/repo/releases/download/v9.9.9/LocalAIHub.exe.sha256"
    release = _release(
        body=f"notes SHA256: {SUM_B}",
        assets=[
            {"name": "LocalAIHub.exe", "browser_download_url": EXE_URL},
            {"name": "LocalAIHub.exe.sha256", "browser_download_url": sidecar},
        ],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == sidecar:
            return httpx.Response(500, text="boom")
        return httpx.Response(404)

    cand = candidate_from_github_release(release, repo="owner/repo", transport=httpx.MockTransport(handler))
    assert cand["sha256"] == SUM_B
    assert cand["sha256_source"] == "release_notes"


def test_github_release_signature_sidecar_flow() -> None:
    sig_url = "https://objects.githubusercontent.com/github-release-asset/1/LocalAIHub.exe.sig"
    sig = "c" * 128
    release = _release(
        assets=[
            {"name": "LocalAIHub.exe", "browser_download_url": EXE_URL},
            {"name": "LocalAIHub.exe.sig", "browser_download_url": sig_url},
        ],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == sig_url:
            return httpx.Response(200, content=sig.encode("ascii"))
        return httpx.Response(404)

    cand = candidate_from_github_release(release, repo="owner/repo", transport=httpx.MockTransport(handler))
    assert cand["signature"] == sig
    assert cand["signature_provided"] is True
    assert cand["signature_url"] == sig_url

    # Invalid sig sidecar URL is dropped without failing the candidate.
    bad = _release(assets=[{"name": "LocalAIHub.exe.sig", "browser_download_url": "https://evil.example/x.sig"}])
    cand_bad = candidate_from_github_release(bad, repo="owner/repo")
    assert cand_bad["signature_url"] == ""
    assert cand_bad["signature_provided"] is False


def test_fetch_github_release_size_guards_and_snippet() -> None:
    def client_for(handler: Any) -> dict[str, Any]:
        return fetch_github_release("owner/repo", transport=httpx.MockTransport(handler))

    with pytest.raises(AppUpdateError, match="大小上限"):
        client_for(lambda r: httpx.Response(200, headers={"content-length": "999999999"}, json=_release()))

    with pytest.raises(AppUpdateError, match="大小上限"):
        client_for(lambda r: httpx.Response(200, content=b"x" * (au.MAX_REMOTE_BYTES + 1)))

    with pytest.raises(AppUpdateError, match="HTTP 500") as exc:
        client_for(lambda r: httpx.Response(500, text="e" * 800))
    assert len(str(exc.value)) < 400


# ------------------------------------------------------------- check sources
def test_check_supabase_source_config_error(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(_paths: Any) -> SupabaseConfig:
        raise SupabaseError("supabase not configured")

    monkeypatch.setattr(au, "resolve_config", _boom)
    result = au._check_supabase_source(tmp_paths, "app_release", "latest", 10.0, None, None)
    assert result["status"] == "error"
    assert "supabase not configured" in result["message"]


def test_fetch_manifest_blocked_when_network_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    with pytest.raises(AppUpdateError, match="禁用"):
        fetch_manifest_candidate("https://cdn.example.org/latest.json")


def test_fetch_manifest_sig_without_hex_rejected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith(".sig"):
            return httpx.Response(200, text="not-a-signature")
        return httpx.Response(200, content=b'{"schema": 1}')

    with pytest.raises(AppUpdateError, match="Ed25519 签名"):
        fetch_manifest_candidate("https://cdn.example.org/latest.json", transport=httpx.MockTransport(handler))


def test_check_manifest_sources_collects_invalid_urls() -> None:
    result = au._check_manifest_sources(["http://not-https/x.json", "ftp://y/z.json"], 10.0, None, None)
    assert result["status"] == "error"
    assert "http://not-https/x.json" in result["message"]
    assert "ftp://y/z.json" in result["message"]


def test_check_app_update_auto_sources_and_up_to_date(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    same = au._compare_candidate({"version": APP_VERSION})

    def fake_manifest(_urls: Any, _timeout: Any, _t: Any, _f: Any) -> dict[str, Any]:
        return {"source": "manifest", "label": "m", "status": "error", "candidate": None, "message": "no"}

    def fake_supa(_paths: Any, _t: Any, _c: Any, _to: Any, _tr: Any, _f: Any) -> dict[str, Any]:
        return {"source": "supabase", "label": "s", "status": "ok", "candidate": dict(same)}

    def fake_github(_repo: Any, _to: Any, _tr: Any, _f: Any) -> dict[str, Any]:
        return {"source": "github", "label": "g", "status": "ok", "candidate": dict(same)}

    monkeypatch.setattr(au, "_check_manifest_sources", fake_manifest)
    monkeypatch.setattr(au, "_check_supabase_source", fake_supa)
    monkeypatch.setattr(au, "_check_github_source", fake_github)

    report = check_app_update(tmp_paths, sources=["auto"], save=False)
    assert report["outcome"] == "up_to_date"
    assert report["update_available"] is False
    assert report["latest"]["comparison"] == "same"

    report = check_app_update(tmp_paths, sources="auto", save=False)
    assert report["outcome"] == "up_to_date"


# ------------------------------------------------------------- status snapshot
def test_status_version_changed_resets_best_version(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    report = {
        "checked_at": "2026-01-01T00:00:00+00:00",
        "current_version": "0.0.1",
        "outcome": "update_available",
        "update_available": True,
        "latest": {"version": "99.0.0", "comparison": "newer"},
        "best_version": "99.0.0",
        "message": "old snapshot",
        "sources": [],
        "errors": [],
    }
    save_update_state(tmp_paths, {"last_check": report})
    monkeypatch.setattr(au, "APP_VERSION", "99.0.0")
    status = app_update_status(tmp_paths)
    assert status["checked"] is True
    assert status["update_available"] is False
    assert status["best_version"] == "99.0.0"


# ----------------------------------------------------------------- curl helper
def test_curl_executable_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(os, "name", "posix")
    assert au.curl_executable() is None

    monkeypatch.setattr(os, "name", "nt")
    override = tmp_path / "curl.exe"
    override.write_bytes(b"x")
    monkeypatch.setenv("LAH_CURL_EXE", str(override))
    assert au.curl_executable() == str(override)

    monkeypatch.delenv("LAH_CURL_EXE", raising=False)
    monkeypatch.setattr(Path, "is_file", lambda self: False)
    monkeypatch.setattr(au.shutil, "which", lambda _name: None)
    assert au.curl_executable() is None

    # Bundled curl missing: fall back to PATH lookup.
    monkeypatch.setattr(au.shutil, "which", lambda _name: r"C:\Tools\curl.exe")
    assert au.curl_executable() == r"C:\Tools\curl.exe"


# --------------------------------------------------------- resolve download target
def _patch_client(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    class _Resp:
        def __init__(self, resp: httpx.Response) -> None:
            self._resp = resp
            self.status_code = resp.status_code
            self.headers = resp.headers

        def iter_bytes(self) -> list[bytes]:
            return self._resp.iter_bytes()

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

    class _Client:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def __enter__(self) -> _Client:
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

        def stream(self, method: str, url: str, headers: dict[str, str] | None = None) -> _Resp:
            return _Resp(handler(httpx.Request(method, url, headers=headers)))

    monkeypatch.setattr(au.httpx, "Client", _Client)


def test_resolve_download_target_range_and_statuses(monkeypatch: pytest.MonkeyPatch) -> None:
    # 416 on resume => fresh restart signal.
    _patch_client(monkeypatch, lambda r: httpx.Response(416))
    final, total, honored = au._resolve_download_target(EXE_URL, timeout=10.0, resume_from=10)
    assert honored is False and total is None and final == EXE_URL

    # 404 rejected.
    _patch_client(monkeypatch, lambda r: httpx.Response(404))
    with pytest.raises(AppUpdateError, match="404"):
        au._resolve_download_target(EXE_URL, timeout=10.0)

    # Generic HTTP error.
    _patch_client(monkeypatch, lambda r: httpx.Response(500))
    with pytest.raises(AppUpdateError, match="HTTP 500"):
        au._resolve_download_target(EXE_URL, timeout=10.0)

    # 206 with a valid content-range honoring the resume offset.
    def h206(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(206, headers={"content-range": "bytes 10-99/100", "content-length": "90"})

    _patch_client(monkeypatch, h206)
    final, total, honored = au._resolve_download_target(EXE_URL, timeout=10.0, resume_from=10)
    assert honored is True and total == 100 and final == EXE_URL

    # 206 whose range start mismatches => fresh restart.
    def h206_bad(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(206, headers={"content-range": "bytes 20-99/100"})

    _patch_client(monkeypatch, h206_bad)
    _, _, honored = au._resolve_download_target(EXE_URL, timeout=10.0, resume_from=10)
    assert honored is False

    # 200 ignores the Range header => fresh restart.
    _patch_client(monkeypatch, lambda r: httpx.Response(200, headers={"content-length": "100"}))
    _, total, honored = au._resolve_download_target(EXE_URL, timeout=10.0, resume_from=10)
    assert honored is False and total == 100


def test_resolve_download_target_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    def loop(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": str(request.url)})

    _patch_client(monkeypatch, loop)
    with pytest.raises(AppUpdateError, match="重定向次数过多"):
        au._resolve_download_target(EXE_URL, timeout=10.0)

    _patch_client(monkeypatch, lambda r: httpx.Response(302))
    with pytest.raises(AppUpdateError, match="缺少 Location"):
        au._resolve_download_target(EXE_URL, timeout=10.0)


# --------------------------------------------------------------- curl download
class _FakeProc:
    def __init__(self, returncode: int, stderr: bytes, target: Path) -> None:
        self.returncode = returncode
        self._stderr = stderr
        self._target = target

    def communicate(self) -> tuple[bytes, bytes]:
        return b"", self._stderr


def _run_curl(
    tmp_paths: AppPaths,
    *,
    returncode: int = 0,
    stderr: bytes = b"",
    declared: int | None = None,
    part_size: int | None = None,
    resume_from: int = 0,
) -> Path:
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    if part_size is not None:
        part.write_bytes(b"x" * part_size)
    return part


def test_download_with_curl_success(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    content = b"CURL-PAYLOAD" * 50
    part = _run_curl(tmp_paths, part_size=0)

    def fake_resolve(_url: str, **kwargs: Any) -> tuple[str, int | None, bool]:
        return EXE_URL, len(content), True

    monkeypatch.setattr(au, "_resolve_download_target", fake_resolve)
    captured: list[dict[str, Any]] = []

    class Proc(_FakeProc):
        def __init__(self, args: list[str], **kwargs: Any) -> None:
            target = Path(args[args.index("-o") + 1])
            target.write_bytes(content)
            captured.append({"args": args, "kwargs": kwargs})
            super().__init__(0, b"", target)

    monkeypatch.setattr(au.subprocess, "Popen", Proc)
    size = au._download_with_curl("curl.exe", EXE_URL, part, max_bytes=10_000_000, timeout=10.0)
    assert size == len(content)
    assert captured and "-C" not in captured[0]["args"]


def test_download_with_curl_declared_oversize(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    part = _run_curl(tmp_paths, part_size=0)
    monkeypatch.setattr(au, "_resolve_download_target", lambda _u, **k: (EXE_URL, 9_999_999, False))
    with pytest.raises(AppUpdateError, match="超过上限"):
        au._download_with_curl("curl.exe", EXE_URL, part, max_bytes=1000, timeout=10.0)


def test_download_with_curl_popen_oserror(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    part = _run_curl(tmp_paths, part_size=0)
    monkeypatch.setattr(au, "_resolve_download_target", lambda _u, **k: (EXE_URL, 10, False))

    def boom(_args: list[str], **_kwargs: Any) -> Any:
        raise OSError("cannot spawn")

    monkeypatch.setattr(au.subprocess, "Popen", boom)
    with pytest.raises(AppUpdateError, match="无法启动系统下载器"):
        au._download_with_curl("curl.exe", EXE_URL, part, max_bytes=10_000, timeout=10.0)


@pytest.mark.parametrize("code", [6, 7, 18, 22, 28, 33, 35, 36, 52, 56])
def test_download_with_curl_error_hints(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    part = _run_curl(tmp_paths, part_size=4)
    monkeypatch.setattr(au, "_resolve_download_target", lambda _u, **k: (EXE_URL, 100, True))

    class Proc(_FakeProc):
        def __init__(self, args: list[str], **kwargs: Any) -> None:
            super().__init__(code, f"curl failure {code}".encode("ascii"), Path(args[args.index("-o") + 1]))

    monkeypatch.setattr(au.subprocess, "Popen", Proc)
    with pytest.raises(AppUpdateError) as exc:
        au._download_with_curl("curl.exe", EXE_URL, part, max_bytes=10_000, timeout=10.0)
    assert "更新包下载失败" in str(exc.value) or "curl" in str(exc.value).lower()


def test_download_with_curl_generic_failure_hint(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    part = _run_curl(tmp_paths, part_size=4)
    monkeypatch.setattr(au, "_resolve_download_target", lambda _u, **k: (EXE_URL, None, False))

    class Proc(_FakeProc):
        def __init__(self, args: list[str], **kwargs: Any) -> None:
            super().__init__(99, "curl exploded".encode("ascii"), Path(args[args.index("-o") + 1]))

    monkeypatch.setattr(au.subprocess, "Popen", Proc)
    with pytest.raises(AppUpdateError, match="系统下载器执行失败|curl exploded"):
        au._download_with_curl("curl.exe", EXE_URL, part, max_bytes=10_000, timeout=10.0)


def test_download_with_curl_size_mismatch_retries_then_raises(
    tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    part = _run_curl(tmp_paths, part_size=0)
    monkeypatch.setattr(au, "_resolve_download_target", lambda _u, **k: (EXE_URL, 100, False))
    calls = 0

    class Proc(_FakeProc):
        def __init__(self, args: list[str], **kwargs: Any) -> None:
            nonlocal calls
            calls += 1
            target = Path(args[args.index("-o") + 1])
            target.write_bytes(b"short")
            super().__init__(0, b"", target)

    monkeypatch.setattr(au.subprocess, "Popen", Proc)
    with pytest.raises(AppUpdateError, match="大小不一致|下载不完整"):
        au._download_with_curl("curl.exe", EXE_URL, part, max_bytes=10_000, timeout=10.0)
    assert calls == 2


# -------------------------------------------------------------- httpx download
def test_download_with_httpx_resume_and_restart(tmp_paths: AppPaths) -> None:
    content = b"0123456789abcdef" * 10
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    part.write_bytes(content[:40])
    calls = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        rest = content[40:]
        return httpx.Response(
            206,
            content=rest,
            headers={"content-range": "bytes 40-159/160", "content-length": str(len(rest))},
        )

    total = au._download_with_httpx(
        EXE_URL,
        part,
        max_bytes=10_000_000,
        timeout=10.0,
        transport=httpx.MockTransport(handle),
        client_factory=None,
    )
    assert total == len(content)
    assert part.read_bytes() == content
    assert calls == 1


def test_download_with_httpx_server_ignores_range_restarts(tmp_paths: AppPaths) -> None:
    content = b"FULL" * 100
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"stale")
    seen: list[str | None] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("range"))
        return httpx.Response(200, content=content, headers={"content-length": str(len(content))})

    total = au._download_with_httpx(
        EXE_URL,
        part,
        max_bytes=10_000_000,
        timeout=10.0,
        transport=httpx.MockTransport(handle),
        client_factory=None,
    )
    assert total == len(content)
    assert seen[0] is not None  # first attempt carried a stale Range
    assert seen[-1] is None  # fresh restart went out without Range


def test_download_with_httpx_restart_exhausted(tmp_paths: AppPaths) -> None:
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x", headers={"content-length": "100"})

    with pytest.raises(AppUpdateError, match="断点续传|大小不一致"):
        au._download_with_httpx(
            EXE_URL,
            part,
            max_bytes=10_000_000,
            timeout=10.0,
            transport=httpx.MockTransport(handle),
            client_factory=None,
        )


def test_download_with_httpx_empty_body_and_oversize(tmp_paths: AppPaths) -> None:
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)

    with pytest.raises(AppUpdateError, match="没有收到任何数据"):
        au._download_with_httpx(
            EXE_URL,
            part,
            max_bytes=10_000_000,
            timeout=10.0,
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"", headers={"content-length": "0"})),
            client_factory=None,
        )

    with pytest.raises(AppUpdateError, match="超过上限"):
        au._download_with_httpx(
            EXE_URL,
            part,
            max_bytes=20,
            timeout=10.0,
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 50)),
            client_factory=None,
        )


# ------------------------------------------------------------- signature helper
def test_resolve_candidate_signature_fetches_sidecar(tmp_paths: AppPaths) -> None:
    sig_url = "https://objects.githubusercontent.com/github-release-asset/1/x.exe.sig"
    sig = "d" * 128
    candidate = {"signature": "", "signature_url": sig_url, "signature_source": ""}
    sig_hex, source, url = au._resolve_candidate_signature(
        candidate,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=sig.encode("ascii"))),
        client_factory=None,
        timeout=10.0,
    )
    assert sig_hex == sig and source == "sidecar" and url == sig_url

    # Fetch failure leaves the candidate without a resolved signature.
    candidate = {"signature": "", "signature_url": sig_url, "signature_source": ""}
    sig_hex, source, url = au._resolve_candidate_signature(
        candidate,
        transport=httpx.MockTransport(lambda r: httpx.Response(500)),
        client_factory=None,
        timeout=10.0,
    )
    assert sig_hex == "" and url == sig_url


# ------------------------------------------------------------- download errors
def test_download_rejects_stale_snapshot(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    stale = _candidate(version="0.0.1")
    save_update_state(tmp_paths, {"last_check": {"latest": stale, "current_version": "0.0.1"}})
    monkeypatch.setattr(au, "APP_VERSION", APP_VERSION)
    with pytest.raises(AppUpdateError, match="快照已失效"):
        download_app_update(tmp_paths, transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x")))


def test_download_mkdir_oserror(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("cannot create dir")

    monkeypatch.setattr(Path, "mkdir", boom)
    with pytest.raises(AppUpdateError, match="无法创建更新目录"):
        download_app_update(
            tmp_paths,
            candidate=_candidate(),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x")),
        )


def test_download_no_curl_available(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(au, "curl_executable", lambda: None)
    with pytest.raises(AppUpdateError, match="没有可用的 curl"):
        download_app_update(
            tmp_paths,
            candidate=_candidate(),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x")),
            use_curl=True,
        )


def test_download_mirror_urls_filtered(tmp_paths: AppPaths) -> None:
    candidate = _candidate(download_urls=[123, None, "", "https://evil.example/x.exe", EXE_URL])
    record = download_app_update(
        tmp_paths,
        candidate=candidate,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"good")),
    )
    assert record["download_url"] == EXE_URL


def test_download_mirror_list_rejects_invalid_entries(tmp_paths: AppPaths) -> None:
    candidate = _candidate(
        download_url=EXE_URL,
        download_urls=["http://evil.example/a.exe", "http://evil.example/b.exe"],
        downloadable=True,
    )
    # Invalid mirror entries are dropped; the valid primary URL then fails on 404.
    with pytest.raises(AppUpdateError, match="404|合法 URL"):
        download_app_update(
            tmp_paths, candidate=candidate, transport=httpx.MockTransport(lambda r: httpx.Response(404))
        )


def test_download_oserror_write_cleanup(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_url: str, _part: Path, **_kwargs: Any) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(au, "_download_with_httpx", boom)
    with pytest.raises(AppUpdateError, match="无法写入更新包"):
        download_app_update(
            tmp_paths,
            candidate=_candidate(),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x")),
        )
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    assert not part.exists()


def test_download_multi_mirror_failure_aggregated(tmp_paths: AppPaths) -> None:
    candidate = _candidate(download_urls=[EXE_URL, EXE_CDN])
    with pytest.raises(AppUpdateError, match="已尝试 2 个镜像"):
        download_app_update(
            tmp_paths, candidate=candidate, transport=httpx.MockTransport(lambda r: httpx.Response(500, text="err"))
        )


def test_download_os_replace_oserror(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    content = b"FINAL"
    good = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(au.os, "replace", lambda _a, _b: (_ for _ in ()).throw(OSError("cannot replace")))
    with pytest.raises(AppUpdateError, match="无法保存更新包"):
        download_app_update(
            tmp_paths,
            candidate=_candidate(sha256=good),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=content)),
        )


# ------------------------------------------------------------- reuse paths
def test_download_reuse_valid_signature(tmp_paths: AppPaths, release_keys: str) -> None:
    content = b"REUSE-EXE"
    ref = tmp_paths.data_dir / "ref.exe"
    ref.write_bytes(content)
    sig = __import__("local_ai_hub.security.integrity", fromlist=["sign_release_file"]).sign_release_file(
        ref, release_keys
    )
    final = updates_dir(tmp_paths) / "LocalAIHub.exe"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    final.write_bytes(content)
    record = download_app_update(
        tmp_paths,
        candidate=_candidate(sha256=hashlib.sha256(content).hexdigest(), signature=sig),
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"unused")),
        require_signature=True,
    )
    assert record["reused"] is True
    assert record["signature_valid"] is True


def test_download_reuse_invalid_signature_rejected(tmp_paths: AppPaths, release_keys: str) -> None:
    content = b"REUSE-BAD"
    other_seed, _ = generate_keypair()
    ref = tmp_paths.data_dir / "ref.exe"
    ref.write_bytes(content)
    from local_ai_hub.security.integrity import sign_release_file

    bad_sig = sign_release_file(ref, other_seed)
    final = updates_dir(tmp_paths) / "LocalAIHub.exe"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    final.write_bytes(content)
    with pytest.raises(AppUpdateError, match="签名校验失败"):
        download_app_update(
            tmp_paths,
            candidate=_candidate(sha256=hashlib.sha256(content).hexdigest(), signature=bad_sig),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"unused")),
            require_signature=True,
        )


def test_download_reuse_missing_signature_required(tmp_paths: AppPaths) -> None:
    content = b"REUSE-NO-SIG"
    final = updates_dir(tmp_paths) / "LocalAIHub.exe"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    final.write_bytes(content)
    with pytest.raises(AppUpdateError, match="缺少 Ed25519 签名"):
        download_app_update(
            tmp_paths,
            candidate=_candidate(sha256=hashlib.sha256(content).hexdigest()),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"unused")),
            require_signature=True,
        )


# ------------------------------------------------------- rollback path validation
def test_validated_rollback_paths_rejects_escape(tmp_paths: AppPaths) -> None:
    data_root = tmp_paths.data_dir
    outside = data_root.parent / "other"
    with pytest.raises(AppUpdateError, match="回滚备份目录"):
        au._validated_rollback_paths(data_root, backup_dir=outside / "previous", pending_path=None)
    with pytest.raises(AppUpdateError, match="升级中断标记"):
        au._validated_rollback_paths(data_root, backup_dir=None, pending_path=outside / "pending.txt")


# ------------------------------------------------------- pending update recovery
def test_pending_recovery_interrupted_notice(tmp_paths: AppPaths) -> None:
    rollback_root = tmp_paths.data_dir / "updates" / "rollback"
    backup = rollback_root / "previous"
    (backup / "_internal").mkdir(parents=True)
    pending = rollback_root / "pending.txt"
    pending.write_text(
        "\n".join(
            [
                f"backup={backup}",
                f"target={tmp_paths.data_dir / 'app' / 'LocalAIHub.exe'}",
                f"install={tmp_paths.data_dir / 'app'}",
                f"data={tmp_paths.data_dir}",
                "old_version=0.30.0",
                "new_version=99.0.0",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    notice = pending_update_recovery(tmp_paths)
    assert notice["pending"] is True
    assert notice["status"] == "interrupted"
    assert notice["target_exe"].endswith("LocalAIHub.exe")
    assert notice["install_dir"] == str(tmp_paths.data_dir / "app")


def test_pending_recovery_unreadable_marker(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    rollback_root = tmp_paths.data_dir / "updates" / "rollback"
    pending = rollback_root / "pending.txt"
    pending.parent.mkdir(parents=True)
    pending.write_text("new_version=99.0.0\n", encoding="utf-8")

    def boom(self: Path, **_kwargs: Any) -> str:
        raise OSError("unreadable")

    monkeypatch.setattr(Path, "read_text", boom)
    notice = pending_update_recovery(tmp_paths)
    assert notice["pending"] is True
    assert notice["status"] == "unreadable"


def test_cleanup_pending_update_robust_to_oserror(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    rollback_root = tmp_paths.data_dir / "updates" / "rollback"
    backup = rollback_root / "previous"
    backup.mkdir(parents=True)
    pending = rollback_root / "pending.txt"
    pending.write_text("x", encoding="utf-8")

    def boom_unlink(self: Path, **_kwargs: Any) -> None:
        raise OSError("cannot unlink")

    monkeypatch.setattr(Path, "unlink", boom_unlink)
    monkeypatch.setattr(au.shutil, "rmtree", lambda _p: (_ for _ in ()).throw(OSError("cannot rmtree")))
    assert cleanup_pending_update(tmp_paths) is False


# --------------------------------------------------------------------- install
def _prepared_install(tmp_paths: AppPaths, content: bytes = b"NEW-EXE", **record: Any) -> dict[str, Any]:
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    pkg = updates_dir(tmp_paths) / "LocalAIHub.exe"
    pkg.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    rec: dict[str, Any] = {
        "status": "downloaded",
        "ok": True,
        "path": str(pkg),
        "filename": "LocalAIHub.exe",
        "version": "9.9.9",
        "sha256": digest,
        "expected_sha256": digest,
        "verified": True,
        "sha256_status": "verified",
    }
    rec.update(record)
    save_update_state(tmp_paths, {"last_download": rec})
    return rec


def test_install_rejects_unreadable_package(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    _prepared_install(tmp_paths)

    def boom(_path: Path, **_kwargs: Any) -> str:
        raise OSError("unreadable")

    monkeypatch.setattr(au, "sha256_file", boom)
    with pytest.raises(AppUpdateError, match="无法读取更新包"):
        install_app_update(
            tmp_paths, confirm=True, frozen=True, platform="win32", current_exe=tmp_paths.data_dir / "App.exe"
        )


def test_install_script_write_oserror_cleans_staging(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    _prepared_install(tmp_paths)
    target = tmp_paths.data_dir / "App.exe"
    target.write_bytes(b"OLD")

    def boom(self: Path, *_args: Any, **_kwargs: Any) -> Any:
        raise OSError("cannot write script")

    monkeypatch.setattr(Path, "write_text", boom)
    with pytest.raises(AppUpdateError, match="无法写入替换脚本"):
        install_app_update(tmp_paths, confirm=True, frozen=True, platform="win32", current_exe=target, launch=False)
    staging_root = updates_dir(tmp_paths) / "staging"
    assert not staging_root.exists() or not any(staging_root.iterdir())


def test_install_staged_copy_tamper_rejected(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    _prepared_install(tmp_paths)
    target = tmp_paths.data_dir / "App.exe"
    target.write_bytes(b"OLD")
    real_sha = au.sha256_file
    calls = 0

    def sha_side(path: Path) -> str:
        nonlocal calls
        calls += 1
        if calls < 3:
            return real_sha(path)
        return "f" * 64  # staged copy fails the pre-launch re-check

    monkeypatch.setattr(au, "sha256_file", sha_side)
    with pytest.raises(AppUpdateError, match="启动前被替换"):
        install_app_update(
            tmp_paths,
            confirm=True,
            frozen=True,
            platform="win32",
            current_exe=target,
            runner=lambda _p: None,
        )


def test_install_staged_recheck_oserror(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    _prepared_install(tmp_paths)
    target = tmp_paths.data_dir / "App.exe"
    target.write_bytes(b"OLD")
    calls = 0
    real_sha = au.sha256_file

    def boom(path: Path) -> str:
        nonlocal calls
        calls += 1
        if calls >= 3:
            raise OSError("cannot read staged")
        return real_sha(path)

    monkeypatch.setattr(au, "sha256_file", boom)
    with pytest.raises(AppUpdateError, match="无法复核暂存"):
        install_app_update(
            tmp_paths,
            confirm=True,
            frozen=True,
            platform="win32",
            current_exe=target,
            runner=lambda _p: None,
        )


def test_install_verified_record_signature(tmp_paths: AppPaths, tmp_path: Path, release_keys: str) -> None:
    content = b"SIGNED-INSTALL"
    ref = tmp_path / "ref.exe"
    ref.write_bytes(content)
    from local_ai_hub.security.integrity import sign_release_file

    sig = sign_release_file(ref, release_keys)
    _prepared_install(tmp_paths, content, signature=sig)
    target = tmp_paths.data_dir / "App.exe"
    target.write_bytes(b"OLD")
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
    assert result["signature_verified"] is True
    assert launched == [Path(result["script_path"])]


def test_install_plan_for_setup_record(tmp_paths: AppPaths) -> None:
    record = _prepared_install(tmp_paths, b"SETUP", asset_name="LocalAIHub-Setup-9.9.9.exe")
    plan = build_install_plan(
        tmp_paths, download=record, frozen=True, platform="win32", current_exe=tmp_paths.data_dir / "App.exe"
    )
    assert plan["mode"] == "windows-setup"
    assert plan["package_kind"] == "setup"
    assert plan["can_self_install"] is True
    assert "静默运行安装器" in plan["reason"]


# --------------------------------------------------- extra source guards/branches
def test_supabase_body_oversize_without_declared_length() -> None:
    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * (au.MAX_REMOTE_BYTES + 1), headers={"content-length": "0"})

    with pytest.raises(SupabaseError, match="大小上限"):
        SupabaseReleaseClient(_supa_cfg(), transport=httpx.MockTransport(handler)).fetch_latest()


def test_github_release_non_numeric_and_oversize_body() -> None:
    # Non-numeric content-length is treated as unknown size.
    good = fetch_github_release(
        "owner/repo",
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, headers={"content-length": "abc"}, json=_release())
        ),
    )
    assert good["version"] == "9.9.9"

    with pytest.raises(AppUpdateError, match="大小上限"):
        fetch_github_release(
            "owner/repo",
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * (au.MAX_REMOTE_BYTES + 1))),
        )

    # Declared length 0/unknown: the streaming body guard still rejects oversized payloads.
    with pytest.raises(AppUpdateError, match="大小上限"):
        fetch_github_release(
            "owner/repo",
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, content=b"x" * (au.MAX_REMOTE_BYTES + 1), headers={"content-length": "0"})
            ),
        )


# ----------------------------------------------------------------- curl fakes
class _RecordingProc:
    def __init__(
        self, args: list[str], *, returncode: int = 0, stderr: bytes = b"", write: bytes | None = None
    ) -> None:
        self.returncode = returncode
        self._stderr = stderr
        self._write = write
        self.killed = False
        target = Path(args[args.index("-o") + 1])
        if write is not None:
            target.write_bytes(write)

    def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
        return b"", self._stderr

    def kill(self) -> None:
        self.killed = True


def test_curl_resume_part_exceeds_max(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"z" * 500)
    monkeypatch.setattr(au, "_resolve_download_target", lambda _u, **k: (EXE_URL, 10, False))
    payload = b"0123456789"

    def factory(args: list[str], **_kw: Any) -> _RecordingProc:
        return _RecordingProc(args, write=payload)

    monkeypatch.setattr(au.subprocess, "Popen", factory)
    size = au._download_with_curl("curl.exe", EXE_URL, part, max_bytes=100, timeout=10.0)
    assert size == len(payload)


def test_curl_baseexception_kills_process(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(au, "_resolve_download_target", lambda _u, **k: (EXE_URL, None, True))

    class Proc(_RecordingProc):
        def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
            raise KeyboardInterrupt

    proc_box: list[Proc] = []

    def factory(args: list[str], **_kw: Any) -> Proc:
        proc = Proc(args)
        proc_box.append(proc)
        return proc

    monkeypatch.setattr(au.subprocess, "Popen", factory)
    with pytest.raises(KeyboardInterrupt):
        au._download_with_curl("curl.exe", EXE_URL, part, max_bytes=10_000, timeout=10.0)
    assert proc_box and proc_box[0].killed is True


def test_curl_missing_part_after_zero_exit(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(au, "_resolve_download_target", lambda _u, **k: (EXE_URL, 10, True))

    def factory(args: list[str], **_kw: Any) -> _RecordingProc:
        return _RecordingProc(args)

    monkeypatch.setattr(au.subprocess, "Popen", factory)
    with pytest.raises(AppUpdateError, match="无法读取已下载的更新包"):
        au._download_with_curl("curl.exe", EXE_URL, part, max_bytes=10_000, timeout=10.0)


def test_curl_empty_part_after_zero_exit(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"")
    monkeypatch.setattr(au, "_resolve_download_target", lambda _u, **k: (EXE_URL, 10, True))
    monkeypatch.setattr(au.subprocess, "Popen", lambda args, **_kw: _RecordingProc(args))
    with pytest.raises(AppUpdateError, match="没有收到任何数据"):
        au._download_with_curl("curl.exe", EXE_URL, part, max_bytes=10_000, timeout=10.0)


def test_curl_part_exceeds_max_after_download(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"z" * 500)
    monkeypatch.setattr(au, "_resolve_download_target", lambda _u, **k: (EXE_URL, 500, True))
    monkeypatch.setattr(au.subprocess, "Popen", lambda args, **_kw: _RecordingProc(args))
    with pytest.raises(AppUpdateError, match="超过上限"):
        au._download_with_curl("curl.exe", EXE_URL, part, max_bytes=100, timeout=10.0)


# ----------------------------------------------------------------- httpx fakes
def test_httpx_206_range_mismatch_restarts(tmp_paths: AppPaths) -> None:
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"0" * 40)
    calls = 0
    full = b"FULL" * 20

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(206, headers={"content-range": "bytes 20-99/100"})
        return httpx.Response(200, content=full, headers={"content-length": str(len(full))})

    total = au._download_with_httpx(
        EXE_URL, part, max_bytes=10_000, timeout=10.0, transport=httpx.MockTransport(handler), client_factory=None
    )
    assert total == len(full)


def test_httpx_declared_total_from_raw_len(tmp_paths: AppPaths) -> None:
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"0" * 40)
    rest = b"x" * 120

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            206, content=rest, headers={"content-range": "bytes 40-159/*", "content-length": str(len(rest))}
        )

    total = au._download_with_httpx(
        EXE_URL, part, max_bytes=10_000, timeout=10.0, transport=httpx.MockTransport(handler), client_factory=None
    )
    assert total == 160


def test_httpx_206_at_zero_offset_restarts(tmp_paths: AppPaths) -> None:
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    calls = 0
    full = b"DATA" * 20

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(206, headers={"content-range": "bytes 0-99/100"})
        return httpx.Response(200, content=full, headers={"content-length": str(len(full))})

    total = au._download_with_httpx(
        EXE_URL, part, max_bytes=10_000, timeout=10.0, transport=httpx.MockTransport(handler), client_factory=None
    )
    assert total == len(full)


def test_httpx_open_cache_oserror(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(Path, "open", lambda self, *_a, **_k: (_ for _ in ()).throw(OSError("cannot open")))
    with pytest.raises(AppUpdateError, match="无法写入更新包缓存"):
        au._download_with_httpx(
            EXE_URL,
            part,
            max_bytes=10_000,
            timeout=10.0,
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x")),
            client_factory=None,
        )


def test_httpx_empty_chunks_skipped(tmp_paths: AppPaths) -> None:
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)

    def handler(_r: httpx.Request) -> httpx.Response:
        resp = httpx.Response(200, content=b"payload")
        resp.iter_bytes = lambda: iter([b"", b"", b"payload"])
        return resp

    total = au._download_with_httpx(
        EXE_URL, part, max_bytes=10_000, timeout=10.0, transport=httpx.MockTransport(handler), client_factory=None
    )
    assert total == len(b"payload")


def test_httpx_written_bytes_exceed_max(tmp_paths: AppPaths) -> None:
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)

    # Declared length is 0/unknown so the over-size guard fires while streaming.
    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 50, headers={"content-length": "0"})

    with pytest.raises(AppUpdateError, match="超过大小上限|超过上限"):
        au._download_with_httpx(
            EXE_URL,
            part,
            max_bytes=20,
            timeout=10.0,
            transport=httpx.MockTransport(handler),
            client_factory=None,
        )


def test_httpx_resume_part_exceeds_max_is_cleared(tmp_paths: AppPaths) -> None:
    part = updates_dir(tmp_paths) / "LocalAIHub.exe.part"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"z" * 500)
    total = au._download_with_httpx(
        EXE_URL,
        part,
        max_bytes=100,
        timeout=10.0,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"fresh")),
        client_factory=None,
    )
    assert total == len(b"fresh")
    assert part.read_bytes() == b"fresh"


def test_download_existing_file_sha_oserror_not_reused(tmp_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    final = updates_dir(tmp_paths) / "LocalAIHub.exe"
    updates_dir(tmp_paths).mkdir(parents=True, exist_ok=True)
    final.write_bytes(b"OLD-EXE")
    real_sha = au.sha256_file
    calls = 0

    def sha_or_boom(path: Path) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("unreadable")
        return real_sha(path)

    monkeypatch.setattr(au, "sha256_file", sha_or_boom)
    candidate = _candidate(sha256="")
    record = download_app_update(
        tmp_paths, candidate=candidate, transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"NEW-EXE"))
    )
    assert record["reused"] is False


def test_install_resolves_default_platform_and_frozen(tmp_paths: AppPaths) -> None:
    _prepared_install(tmp_paths)
    target = tmp_paths.data_dir / "App.exe"
    target.write_bytes(b"OLD")
    result = install_app_update(
        tmp_paths, confirm=True, frozen=None, platform=None, current_exe=target, runner=lambda _p: None
    )
    # Running from source: sys.frozen is False, so the plan falls back to manual.
    assert result["status"] == "manual"
    assert result["package_kind"] == "exe"


def test_pending_recovery_ignores_line_without_equals(tmp_paths: AppPaths) -> None:
    rollback_root = tmp_paths.data_dir / "updates" / "rollback"
    backup = rollback_root / "previous"
    (backup / "_internal").mkdir(parents=True)
    pending = rollback_root / "pending.txt"
    pending.write_text(f"garbage line without separator\nbackup={backup}\nnew_version=99.0.0\n", encoding="utf-8")
    notice = pending_update_recovery(tmp_paths)
    assert notice["pending"] is True
    assert notice["backup_path"] == str(backup)
