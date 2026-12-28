"""Offline tests for maintenance scripts (publish_catalog URL / redirect guards)."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest


def _load_publish_module():
    script = Path(__file__).resolve().parent.parent / "scripts" / "publish_catalog.py"
    spec = importlib.util.spec_from_file_location("publish_catalog_guard", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_catalog(tmp_path: Path, module) -> Path:
    catalog = json.loads(Path(module.DEFAULT_CATALOG).read_text(encoding="utf-8"))
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    return path


def test_publish_rejects_non_https_and_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_publish_module()
    path = _write_catalog(tmp_path, module)
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-role-key-123456")
    for bad in (
        "http://demo.supabase.co",
        "https://user:pass@demo.supabase.co",
        "https:///missing-host",
        "https://demo.supabase.co/rest/v1",
        "https://demo.supabase.co?apikey=x",
        "https://demo.supabase.co\\evil",
        "https://evil.example",
    ):
        monkeypatch.setenv("SUPABASE_URL", bad)
        with pytest.raises(SystemExit):
            module.main(["--file", str(path)])
        with pytest.raises(SystemExit):
            module.main(["--file", str(path), "--dry-run"])


def test_publish_refuses_redirects_and_disables_follow(tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_publish_module()
    path = _write_catalog(tmp_path, module)
    calls: list[tuple[str, dict]] = []

    class FakeResp:
        status_code = 302

        def raise_for_status(self):
            raise AssertionError("redirect must be handled before raise_for_status")

        def json(self):
            return []

    class FakeHttpx(types.ModuleType):
        class HTTPError(Exception):
            pass

        @staticmethod
        def get(*args, **kwargs):
            calls.append(("get", kwargs))
            return FakeResp()

        @staticmethod
        def post(*args, **kwargs):
            calls.append(("post", kwargs))
            return FakeResp()

    monkeypatch.setitem(sys.modules, "httpx", FakeHttpx("httpx"))
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-role-key-123456")

    assert module.main(["--file", str(path)]) == 1
    assert [name for name, _ in calls] == ["get"]
    assert calls[0][1]["follow_redirects"] is False
    assert "重定向" in capsys.readouterr().err

    # A redirect on POST is rejected too, with headers never echoed.
    class GetOk(FakeHttpx):
        @staticmethod
        def get(*args, **kwargs):
            calls.append(("get", kwargs))

            class Ok:
                status_code = 200

                def raise_for_status(self):
                    return None

                def json(self):
                    return []

            return Ok()

    calls.clear()
    monkeypatch.setitem(sys.modules, "httpx", GetOk("httpx"))
    assert module.main(["--file", str(path)]) == 1
    assert [name for name, _ in calls] == ["get", "post"]
    assert calls[1][1]["follow_redirects"] is False
    assert "重定向" in capsys.readouterr().err


def test_publish_quotes_table_name_in_url(tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_publish_module()
    path = _write_catalog(tmp_path, module)
    urls: list[str] = []
    bodies: list[dict] = []

    class Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return []

    class FakeHttpx(types.ModuleType):
        class HTTPError(Exception):
            pass

        @staticmethod
        def get(url, **kwargs):
            urls.append(url)
            return Resp()

        @staticmethod
        def post(url, **kwargs):
            urls.append(url)
            bodies.append(kwargs["json"])
            return Resp()

    monkeypatch.setitem(sys.modules, "httpx", FakeHttpx("httpx"))
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-role-key-123456")
    assert module.main(["--file", str(path), "--table", "weird/table name"]) == 0
    assert all("/rest/v1/weird%2Ftable%20name" in url for url in urls)
    assert any("/rest/v1/weird%2Ftable%20name?on_conflict=id" in url for url in urls)
    assert len(urls) == 2
    # Upsert must explicitly re-enable a previously disabled row.
    assert bodies and bodies[0]["enabled"] is True


def test_publish_rejects_record_over_client_size_limit(tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_publish_module()
    catalog = json.loads(Path(module.DEFAULT_CATALOG).read_text(encoding="utf-8"))
    catalog["disclaimer"] = "x" * (2 * 1024 * 1024)
    path = tmp_path / "huge.json"
    path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    with pytest.raises(SystemExit) as exc:
        module.main(["--file", str(path), "--dry-run"])
    assert "2 MB" in str(exc.value)


def test_vendor_manifest_and_license_files_are_valid(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parent.parent
    script = root / "scripts" / "check_vendor.py"
    spec = importlib.util.spec_from_file_location("check_vendor_guard", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.main() == 0
    manifest = json.loads(module.MANIFEST.read_text(encoding="utf-8"))
    files = manifest["files"]
    assert "swagger-ui-bundle.js" in files and "redoc.standalone.js" in files
    for name, meta in files.items():
        assert meta["license"], name
        assert meta["version"], name
        assert meta["source"].startswith("https://"), name
    # Both third-party bundles must ship their license text next to the JS.
    assert (module.VENDOR_DIR / "swagger-ui-bundle.js.LICENSE.txt").stat().st_size > 0
    assert (module.VENDOR_DIR / "redoc.standalone.js.LICENSE.txt").stat().st_size > 0
    assert (module.VENDOR_DIR / "VENDORED.md").stat().st_size > 0
    # A CRLF working copy (e.g. Windows without .gitattributes applied) is
    # tolerated via LF-normalized hashing, but a real content edit must fail.
    original = module.VENDOR_DIR
    tampered = tmp_path / "vendor"
    tampered.mkdir()
    for path in original.iterdir():
        (tampered / path.name).write_bytes(path.read_bytes())
    bundle = tampered / "swagger-ui-bundle.js"
    bundle.write_bytes(bundle.read_bytes().replace(b"\n", b"\r\n"))
    try:
        module.VENDOR_DIR = tampered
        assert module.main() == 0
        bundle.write_text("tampered", encoding="utf-8")
        assert module.main() == 1
    finally:
        module.VENDOR_DIR = original


def test_docs_and_version_metadata_stay_in_sync() -> None:
    root = Path(__file__).resolve().parent.parent
    catalog = json.loads((root / "src/local_ai_hub/data/model_catalog.json").read_text(encoding="utf-8"))
    version = catalog["version"]
    usage = (root / "docs/USAGE.md").read_text(encoding="utf-8")
    assert "\\u300c" not in usage and "\\u300d" not in usage
    architecture = (root / "docs/ARCHITECTURE.md").read_text(encoding="utf-8")
    supabase = (root / "docs/SUPABASE.md").read_text(encoding="utf-8")
    assert f'"version": {version}' in architecture
    assert f'"version": {version}' in supabase
    form = (root / "src/local_ai_hub/static/app.js").read_text(encoding="utf-8")
    assert "dialog-download" in form and "dialogReturnFocus" in form
    assert "btn-catalog-reset" in form and "/api/v1/catalog/remote" in form
    assert "invalidateAfterCatalogChange" in form and "scanTruncationText" in form
    assert "const bom = isWindows ? '\\ufeff' : '';" in form
    assert "刷新数据失败，请手动刷新" in form
    assert "dialog-remote-warning" in form
    assert "MAX_STARTUP_SCAN_RETRIES" in form
    assert "dialog-remote-warning" in (root / "src/local_ai_hub/static/index.html").read_text(encoding="utf-8")
    schema = (root / "scripts/supabase_schema.sql").read_text(encoding="utf-8").lower()
    assert "revoke all privileges on table public.model_catalog from anon, authenticated" in schema
    assert "grant select on table public.model_catalog to anon, authenticated" in schema
    assert (root / "requirements-dev.lock").is_file()


def test_lock_files_stay_in_sync_and_use_official_pypi(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parent.parent
    script = root / "scripts" / "check_locks.py"
    spec = importlib.util.spec_from_file_location("check_locks_guard", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.main() == 0

    uv_lock = (root / "uv.lock").read_text(encoding="utf-8")
    assert 'registry = "https://pypi.org/simple"' in uv_lock
    assert "mirrors.aliyun.com" not in uv_lock

    copy_root = tmp_path / "repo"
    copy_root.mkdir()
    (copy_root / "uv.lock").write_text(uv_lock, encoding="utf-8")
    req = (root / "requirements-dev.lock").read_text(encoding="utf-8")
    (copy_root / "requirements-dev.lock").write_text(req, encoding="utf-8")
    assert module.check(copy_root) == []
    (copy_root / "requirements-dev.lock").write_text(
        req.replace("fastapi==", "fastapi==", 1).replace("pydantic==", "pydantic==0.0.1", 1),
        encoding="utf-8",
    )
    issues = module.check(copy_root)
    assert any("pydantic" in issue and "differs" in issue for issue in issues)
    (copy_root / "uv.lock").write_text(
        uv_lock.replace("https://pypi.org/simple", "https://evil.example/simple", 1), encoding="utf-8"
    )
    issues = module.check(copy_root)
    assert any("non-official registry" in issue for issue in issues)


def _load_check_version_module():
    script = Path(__file__).resolve().parent.parent / "scripts" / "check_version.py"
    spec = importlib.util.spec_from_file_location("check_version_guard", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_version_tree(tmp_path: Path, *, filevers: str = "(0, 22, 1, 0)", prodvers: str = "(0, 22, 1, 0)") -> Path:
    root = tmp_path / "repo"
    (root / "src" / "local_ai_hub").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "local-ai-hub"\nversion = "0.22.1"\n', encoding="utf-8")
    (root / "src" / "local_ai_hub" / "config.py").write_text('APP_VERSION = "0.22.1"\n', encoding="utf-8")
    (root / "LocalAIHub.version.txt").write_text(
        "VSVersionInfo(\n"
        "  ffi=FixedFileInfo(\n"
        f"    filevers={filevers},\n"
        f"    prodvers={prodvers},\n"
        "  ),\n"
        "  kids=[StringFileInfo([StringTable('080404b0', [\n"
        "    StringStruct('FileVersion', '0.22.1'),\n"
        "    StringStruct('ProductVersion', '0.22.1')\n"
        "  ])])]\n"
        ")\n",
        encoding="utf-8",
    )
    (root / "uv.lock").write_text(
        'version = 1\n\n[[package]]\nname = "local-ai-hub"\nversion = "0.22.1"\n', encoding="utf-8"
    )
    return root


def test_check_version_accepts_matching_numeric_file_info(tmp_path: Path) -> None:
    module = _load_check_version_module()
    root = _write_version_tree(tmp_path)
    ok, message = module.check_version(root, "v0.22.1")
    assert ok is True
    assert "版本一致: 0.22.1" in message


def test_check_version_rejects_stale_filevers_and_prodvers(tmp_path: Path) -> None:
    module = _load_check_version_module()
    ok, message = module.check_version(_write_version_tree(tmp_path / "a", filevers="(0, 21, 1, 0)"))
    assert ok is False and "filevers" in message
    ok, message = module.check_version(_write_version_tree(tmp_path / "b", prodvers="(0, 21, 1, 0)"))
    assert ok is False and "prodvers" in message
    ok, message = module.check_version(_write_version_tree(tmp_path / "c"), "v0.22.0")
    assert ok is False and "tag" in message


def test_check_version_requires_lock_version(tmp_path: Path) -> None:
    module = _load_check_version_module()
    root = _write_version_tree(tmp_path)
    (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    ok, message = module.check_version(root)
    assert ok is False and "uv.lock" in message
