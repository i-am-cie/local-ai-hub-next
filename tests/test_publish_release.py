"""Offline tests for scripts/publish_release.py (Supabase app_release publisher)."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest


def _load_module():
    script = Path(__file__).resolve().parent.parent / "scripts" / "publish_release.py"
    spec = importlib.util.spec_from_file_location("publish_release_guard", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_exe(tmp_path: Path, content: bytes = b"FAKE-EXE-BYTES") -> Path:
    exe = tmp_path / "LocalAIHub.exe"
    exe.write_bytes(content)
    return exe


def test_build_record_validates_and_normalizes(tmp_path: Path) -> None:
    module = _load_module()
    exe = _fake_exe(tmp_path)
    record = module.build_record(
        version="v0.12.0",
        notes="说明",
        download_url="https://github.com/i-am-cie/local-ai-hub-next/releases/download/v0.12.0/LocalAIHub.exe",
        sha256="A" * 64,
        size_bytes=exe.stat().st_size,
        asset_name="LocalAIHub.exe",
        release_url="https://github.com/i-am-cie/local-ai-hub-next/releases/latest",
        prerelease=True,
        enabled=False,
    )
    assert record["id"] == "latest"
    assert record["version"] == "0.12.0"
    assert record["title"] == "Local AI Hub v0.12.0"
    assert record["sha256"] == "a" * 64
    assert record["asset_name"] == "LocalAIHub.exe"
    assert record["prerelease"] is True and record["enabled"] is False
    assert record["published_at"]

    for kwargs in (
        {"version": "nightly"},
        {"version": "0.12.0", "download_url": "http://github.com/a.exe"},
        {"version": "0.12.0", "download_url": "https://evil.example/a.exe"},
        {"version": "0.12.0", "sha256": "not-hex"},
        {"version": "0.12.0", "size_bytes": -1},
        {"version": "0.12.0", "release_url": "http://github.com/x"},
    ):
        with pytest.raises(SystemExit):
            module.build_record(**kwargs)


def test_dry_run_prints_record_without_secrets(tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_module()
    exe = _fake_exe(tmp_path)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    rc = module.main(
        [
            "--dry-run",
            "--version",
            "0.12.0",
            "--notes",
            "目录双源 + 软件自更新",
            "--exe",
            str(exe),
            "--release-url",
            "https://github.com/i-am-cie/local-ai-hub-next/releases/latest",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "跳过联网" in out
    payload = json.loads(out[out.index("{") : out.rindex("}") + 1])
    assert payload["version"] == "0.12.0"
    assert payload["asset_name"] == "LocalAIHub.exe"
    assert payload["size_bytes"] == len(b"FAKE-EXE-BYTES")
    assert payload["sha256"] == module.sha256_file(exe)
    assert payload["notes"] == "目录双源 + 软件自更新"
    assert payload["enabled"] is True

    # With SUPABASE_URL the dry-run prints the target endpoint and validates the URL.
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    rc = module.main(["--dry-run", "--version", "0.12.0"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "https://demo.supabase.co/rest/v1/app_release?on_conflict=id" in out
    monkeypatch.setenv("SUPABASE_URL", "http://demo.supabase.co")
    with pytest.raises(SystemExit):
        module.main(["--dry-run", "--version", "0.12.0"])


def test_notes_file_missing_and_exe_missing(tmp_path: Path) -> None:
    module = _load_module()
    with pytest.raises(SystemExit) as exc:
        module.main(["--dry-run", "--notes-file", str(tmp_path / "missing.md")])
    assert "说明文件不存在" in str(exc.value)
    with pytest.raises(SystemExit) as exc:
        module.main(["--dry-run", "--exe", str(tmp_path / "missing.exe")])
    assert "EXE 不存在" in str(exc.value)
    with pytest.raises(SystemExit):
        module.main(["--dry-run", "--version", "bogus"])


def test_main_requires_url_and_key(tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_module()
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    monkeypatch.delenv("SERVICE_ROLE_KEY", raising=False)
    assert module.main(["--version", "0.12.0"]) == 2
    assert "SUPABASE_URL" in capsys.readouterr().err
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    assert module.main(["--version", "0.12.0"]) == 2
    assert "SUPABASE_SERVICE_ROLE_KEY" in capsys.readouterr().err


class _FakeHttpx(types.ModuleType):
    class HTTPError(Exception):
        pass

    def __init__(self, name: str, *, existing: object = None, get_status: int = 200, post_status: int = 201):
        super().__init__(name)
        self.existing = existing
        self.get_status = get_status
        self.post_status = post_status
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, **kwargs):
        self.calls.append(("get", {"url": url, **kwargs}))
        status = self.get_status
        existing = self.existing

        class Resp:
            status_code = status

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise _FakeHttpx.HTTPError(f"HTTP {self.status_code}")

            def json(self):
                return existing if existing is not None else []

        return Resp()

    def post(self, url, **kwargs):
        self.calls.append(("post", {"url": url, **kwargs}))
        status = self.post_status

        class Resp:
            status_code = status

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise _FakeHttpx.HTTPError(f"HTTP {self.status_code}")

        return Resp()


def test_publish_upserts_with_secret_key_headers(tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_module()
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "sb_" + "secret_dummy_value")
    fake = _FakeHttpx("httpx", existing=[{"version": "0.11.3"}])
    monkeypatch.setitem(sys.modules, "httpx", fake)
    rc = module.main(["--version", "0.12.0", "--notes", "hello", "--sha256", "B" * 64])
    assert rc == 0
    assert [name for name, _ in fake.calls] == ["get", "post"]
    get_call, post_call = fake.calls[0][1], fake.calls[1][1]
    assert get_call["url"] == "https://demo.supabase.co/rest/v1/app_release"
    assert get_call["params"]["id"] == "eq.latest"
    assert get_call["follow_redirects"] is False
    assert post_call["url"] == "https://demo.supabase.co/rest/v1/app_release?on_conflict=id"
    assert post_call["follow_redirects"] is False
    headers = post_call["headers"]
    assert headers["apikey"] == "sb_" + "secret_dummy_value"
    assert headers["Prefer"] == "resolution=merge-duplicates,return=representation"
    # New sb_secret_ keys are opaque: only the apikey header is sent.
    assert "Authorization" not in headers
    assert post_call["json"]["version"] == "0.12.0"
    assert post_call["json"]["sha256"] == "b" * 64
    assert "已发布软件版本 v0.12.0" in capsys.readouterr().out

    # Legacy JWT service_role keys additionally send Authorization: Bearer.
    fake2 = _FakeHttpx("httpx", existing=[])
    monkeypatch.setitem(sys.modules, "httpx", fake2)
    monkeypatch.delenv("SUPABASE_SECRET_KEY")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "eyJhbGciOiJIUzI1NiJ9.payload.sig")
    assert module.main(["--version", "0.12.0"]) == 0
    headers = fake2.calls[1][1]["headers"]
    assert headers["Authorization"] == "Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig"


def test_publish_refuses_downgrade_unless_forced(tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_module()
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-role-key-123456")
    fake = _FakeHttpx("httpx", existing=[{"version": "0.13.0"}])
    monkeypatch.setitem(sys.modules, "httpx", fake)
    assert module.main(["--version", "0.12.0"]) == 1
    assert "高于要发布的 v0.12.0" in capsys.readouterr().err
    assert [name for name, _ in fake.calls] == ["get"]

    forced = _FakeHttpx("httpx", existing=[{"version": "0.13.0"}])
    monkeypatch.setitem(sys.modules, "httpx", forced)
    assert module.main(["--version", "0.12.0", "--force"]) == 0
    assert [name for name, _ in forced.calls] == ["get", "post"]


def test_publish_handles_redirects_and_http_errors(tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_module()
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "super-secret-service-role-key")
    redirect = _FakeHttpx("httpx", get_status=302)
    monkeypatch.setitem(sys.modules, "httpx", redirect)
    assert module.main(["--version", "0.12.0"]) == 1
    assert "重定向" in capsys.readouterr().err
    assert [name for name, _ in redirect.calls] == ["get"]

    post_redirect = _FakeHttpx("httpx", existing=[], post_status=307)
    monkeypatch.setitem(sys.modules, "httpx", post_redirect)
    assert module.main(["--version", "0.12.0"]) == 1
    assert "重定向" in capsys.readouterr().err

    broken = _FakeHttpx("httpx", get_status=500)
    monkeypatch.setitem(sys.modules, "httpx", broken)
    assert module.main(["--version", "0.12.0"]) == 1
    err = capsys.readouterr().err
    assert "发布请求失败" in err
    assert "super-secret-service-role-key" not in err
    assert "su…ey" in err


def test_mask_helper() -> None:
    module = _load_module()
    assert module._mask("") == "<空>"
    assert module._mask("abcd") == "***"
    assert module._mask("abcdef") == "ab…ef"
