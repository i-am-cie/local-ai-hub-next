"""v0.15.0 update / security / model library / autostart regression tests.

Covers:
* ``online.app_update.{auto_check, channel, skipped_version}`` persistence + UI linkage
* API token resolution precedence (CLI > env > settings) and settings round-trip
* Proxy env mirroring + proxy / HF mirror / token validation
* External MCP registration confirmation gate
* Model record size / integrity verification helpers
* Autostart registry read/write with a mocked ``winreg``
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

from local_ai_hub.desktop import autostart  # noqa: E402
from local_ai_hub.http_security import resolve_token, settings_api_token  # noqa: E402
from local_ai_hub.lifecycle.services.settings_service import (  # noqa: E402
    SettingsError,
    SettingsService,
    validate_hf_endpoint,
    validate_proxy_url,
)
from local_ai_hub.online_update import (  # noqa: E402
    OnlineUpdateError,
    resolve_online_config,
    update_online_config,
)

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from local_ai_hub.desktop.pages.external_mcp import ExternalMcpPage  # noqa: E402
from local_ai_hub.desktop.pages.models import record_size_bytes, verify_model_record  # noqa: E402
from local_ai_hub.desktop.pages.sync import SyncPage  # noqa: E402
from local_ai_hub.desktop.theme import apply_theme  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["local-ai-hub-v015-tests"])
    apply_theme(app)
    return app


# ----------------------------------------------------------------- online config
def test_app_update_preferences_persist_and_preserve_other_online(tmp_paths: Any) -> None:
    update_online_config(tmp_paths, {"priority": "github"})
    cfg = update_online_config(
        tmp_paths,
        {"app_update": {"auto_check": False, "channel": "beta", "skipped_version": "0.15.0"}},
    )
    assert cfg.app_update.auto_check is False
    assert cfg.app_update.channel == "beta"
    assert cfg.app_update.skipped_version == "0.15.0"

    reloaded = resolve_online_config(tmp_paths)
    assert reloaded.app_update.auto_check is False
    assert reloaded.app_update.channel == "beta"
    assert reloaded.app_update.skipped_version == "0.15.0"

    # A later app_update-only patch must not wipe the earlier priority setting.
    cfg2 = update_online_config(tmp_paths, {"app_update": {"channel": "latest"}})
    assert cfg2.priority == "github"
    assert cfg2.app_update.auto_check is False
    assert cfg2.app_update.skipped_version == "0.15.0"


def test_app_update_rejects_invalid_skipped_version(tmp_paths: Any) -> None:
    with pytest.raises(OnlineUpdateError):
        update_online_config(tmp_paths, {"app_update": {"skipped_version": "bad version!"}})
    # Empty string is the "no skip" marker and stays valid.
    cfg = update_online_config(tmp_paths, {"app_update": {"skipped_version": ""}})
    assert cfg.app_update.skipped_version == ""


# ----------------------------------------------------------------- API token
def test_resolve_token_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LAH_API_TOKEN", raising=False)
    settings = {"security": {"api_token": "tok-settings-123"}}

    # Settings token is the lowest-priority source.
    assert resolve_token(settings=settings) == "tok-settings-123"

    # Environment variable overrides the stored settings token.
    monkeypatch.setenv("LAH_API_TOKEN", "tok-env-456")
    assert resolve_token(settings=settings) == "tok-env-456"

    # Explicit CLI argument wins over everything.
    assert resolve_token(cli_token="tok-cli-789", settings=settings) == "tok-cli-789"

    assert settings_api_token({"security": {}}) == ""
    assert settings_api_token(None) == ""  # type: ignore[arg-type]
    monkeypatch.delenv("LAH_API_TOKEN", raising=False)
    assert resolve_token(settings=None) == ""


def test_settings_service_token_round_trip(tmp_path: Path) -> None:
    svc = SettingsService(tmp_path / "settings.json")
    svc.update({"security": {"api_token": "abc123-XYZ"}})
    assert svc.get()["security"]["api_token"] == "abc123-XYZ"
    assert svc.describe()["security"]["api_token_set"] is True

    # Clearing persists an empty token; describe reports unset.
    svc.update({"security": {"api_token": ""}})
    assert svc.get()["security"]["api_token"] == ""
    assert svc.describe()["security"]["api_token_set"] is False

    # Tokens containing whitespace / control characters are rejected.
    with pytest.raises(SettingsError):
        svc.update({"security": {"api_token": "abc def"}})


# ----------------------------------------------------------------- proxy / mirror
def test_proxy_validation_accepts_known_schemes() -> None:
    assert validate_proxy_url("http://127.0.0.1:7890") == "http://127.0.0.1:7890"
    assert validate_proxy_url("socks5://127.0.0.1:1080") == "socks5://127.0.0.1:1080"
    assert validate_proxy_url("") == ""
    with pytest.raises(SettingsError):
        validate_proxy_url("ftp://127.0.0.1:21")
    with pytest.raises(SettingsError):
        validate_proxy_url("not-a-url")


def test_proxy_env_applied_and_cleared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(var, raising=False)

    svc = SettingsService(tmp_path / "settings.json")
    svc.update({"network": {"proxy": "http://127.0.0.1:7890"}})
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        assert os.environ[var] == "http://127.0.0.1:7890"
    assert svc.proxy_env()["HTTP_PROXY"] == "http://127.0.0.1:7890"

    # Clearing the proxy removes the mirrored variables.
    svc.update({"network": {"proxy": ""}})
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        assert var not in os.environ


def test_hf_endpoint_validation() -> None:
    # Known endpoints and legal https custom mirrors are accepted.
    assert validate_hf_endpoint("https://huggingface.co") == "https://huggingface.co"
    assert validate_hf_endpoint("https://hf-mirror.com") == "https://hf-mirror.com"
    custom = validate_hf_endpoint("https://mirror.example.com/hf/")
    assert custom == "https://mirror.example.com/hf"
    # Non-https / invalid schemes are rejected.
    with pytest.raises(SettingsError):
        validate_hf_endpoint("ftp://mirror.example.com")
    with pytest.raises(SettingsError):
        validate_hf_endpoint("http://mirror.example.com")


def test_autostart_setting_is_bool(tmp_path: Path) -> None:
    svc = SettingsService(tmp_path / "settings.json")
    svc.update({"system": {"autostart": True}})
    assert svc.get()["system"]["autostart"] is True
    with pytest.raises(SettingsError):
        svc.update({"system": {"autostart": "yes"}})  # type: ignore[arg-type]


# ----------------------------------------------------------------- external MCP gate
class _FakeExt:
    def __init__(self) -> None:
        self.added: list[dict[str, Any]] = []

    def add_server(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.added.append(dict(payload))
        return {"id": "fake_mcp"}

    def probe(self, server_id: str) -> None:
        return None


class _FakeContainer:
    def __init__(self) -> None:
        self.external_mcp = _FakeExt()


class _ConfirmCtx:
    def __init__(self, decision: bool | None) -> None:
        self.decision = decision
        self.toasts: list[tuple[str, str]] = []

    def toast(self, message: str, tone: str = "info", ms: int = 2400) -> None:
        self.toasts.append((message, tone))

    def confirm(self, title: str, body: str, ok_label: str) -> bool:
        assert "外部" in title or "MCP" in title
        assert "写" in body
        return bool(self.decision)


def test_mcp_register_gate_blocks_on_reject(qapp: QApplication) -> None:  # noqa: ARG001
    container = _FakeContainer()
    ctx = _ConfirmCtx(decision=False)
    page = ExternalMcpPage(container, ctx)
    try:
        page._register_candidate({"id": "blender", "name": "Blender"})
        assert container.external_mcp.added == []
    finally:
        page.close()
        page.deleteLater()


def test_mcp_register_gate_passes_on_accept(qapp: QApplication) -> None:  # noqa: ARG001
    container = _FakeContainer()
    ctx = _ConfirmCtx(decision=True)
    page = ExternalMcpPage(container, ctx)
    # Avoid the background thread: run the registration work inline.
    page._run = lambda work, ok_msg=None: work()  # type: ignore[assignment]
    try:
        page._register_candidate({"id": "blender", "name": "Blender"})
        assert len(container.external_mcp.added) == 1
        assert container.external_mcp.added[0]["id"] == "blender"
    finally:
        page.close()
        page.deleteLater()


def test_mcp_gate_absent_confirm_falls_back_to_fail_closed(qapp: QApplication) -> None:  # noqa: ARG001
    # Without an interactive confirmation gate the page must fail closed instead of
    # silently registering an upstream server that can reach external applications.
    container = _FakeContainer()
    page = ExternalMcpPage(container, object())
    try:
        assert page._confirm_register({"name": "x"}) is False
    finally:
        page.close()
        page.deleteLater()


# ----------------------------------------------------------------- model verify
def test_model_record_size_and_readability(tmp_path: Path) -> None:
    model = tmp_path / "model.bin"
    model.write_bytes(b"hello world")

    # Recorded size wins over on-disk stat.
    assert record_size_bytes({"size_bytes": 1234}) == 1234
    # Otherwise fall back to the local file stat.
    assert record_size_bytes({"path": str(model)}) == model.stat().st_size
    # No record and no path → None (degrade, do not raise).
    assert record_size_bytes({}) is None

    # No registered digest: existence / readability only.
    result = verify_model_record({"path": str(model)})
    assert result["ok"] is True
    assert result["hash_checked"] is False
    assert "未登记哈希" in result["message"]


def test_model_record_hash_match_and_mismatch(tmp_path: Path) -> None:
    model = tmp_path / "model.bin"
    payload = b"hello world"
    model.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()

    ok = verify_model_record({"path": str(model), "sha256": digest})
    assert ok["ok"] is True
    assert ok["hash_checked"] is True

    bad = verify_model_record({"path": str(model), "sha256": "0" * 64})
    assert bad["ok"] is False
    assert bad["hash_checked"] is True

    # A prefixed ``sha256:<hex>`` digest is normalized before comparison.
    prefixed = verify_model_record({"path": str(model), "digest": f"sha256:{digest}"})
    assert prefixed["ok"] is True
    assert prefixed["hash_checked"] is True

    missing = verify_model_record({"path": str(tmp_path / "missing.bin")})
    assert missing["ok"] is False
    assert "缺少" in missing["message"]


# ----------------------------------------------------------------- autostart
class _FakeKey:
    def __init__(self, store: dict[str, str]) -> None:
        self.store = store

    def __enter__(self) -> _FakeKey:
        return self

    def __exit__(self, *exc: Any) -> bool:
        return False


class _FakeWinreg:
    HKCU = HKEY_CURRENT_USER = 1
    REG_SZ = 1

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def OpenKey(self, root: int, path: str) -> _FakeKey:
        return _FakeKey(self.store)

    def CreateKey(self, root: int, path: str) -> _FakeKey:
        return _FakeKey(self.store)

    def QueryValueEx(self, key: _FakeKey, name: str) -> tuple[str, int]:
        if name not in key.store:
            raise OSError("value not found")
        return key.store[name], self.REG_SZ

    def SetValueEx(self, key: _FakeKey, name: str, _reserved: int, _type: int, value: str) -> None:
        key.store[name] = value

    def DeleteValue(self, key: _FakeKey, name: str) -> None:
        key.store.pop(name)


def test_autostart_write_enable_disable(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeWinreg()
    monkeypatch.setattr(autostart, "_winreg_module", lambda: fake)

    assert autostart.is_enabled() is False
    ok, _msg = autostart.set_enabled(True)
    assert ok is True
    assert autostart.is_enabled() is True
    assert "--minimized" in fake.store[autostart.RUN_VALUE_NAME]

    ok, _msg = autostart.set_enabled(False)
    assert ok is True
    assert autostart.is_enabled() is False


def test_autostart_non_windows_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(autostart, "_winreg_module", lambda: None)
    assert autostart.is_enabled() is False
    ok, message = autostart.set_enabled(True)
    assert ok is False
    assert "Windows" in message or "不支持" in message


# ----------------------------------------------------------------- sync page UI
class _FakeSyncService:
    def __init__(self) -> None:
        self.patches: list[dict[str, Any]] = []

    def sync_status(self) -> dict[str, Any]:
        return {}

    def catalog_stats(self) -> dict[str, Any]:
        return {}

    def app_update_status(self) -> dict[str, Any]:
        return {}

    def update_online_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        self.patches.append(patch)
        return {"online": patch}


class _FakeMain:
    def toast(self, message: str, tone: str = "info", ms: int = 2400) -> None:
        pass

    def confirm(self, *args: Any, **kwargs: Any) -> bool:
        return True

    def data_changed(self, *args: Any) -> None:
        pass

    def refresh_chrome(self) -> None:
        pass

    def set_update_banner(self, report: dict[str, Any]) -> None:
        pass


def test_sync_page_app_update_reflects_status(qapp: QApplication) -> None:  # noqa: ARG001
    service = _FakeSyncService()
    page = SyncPage(service, _FakeMain())
    try:
        status = {
            "online": {
                "app_update": {
                    "auto_check": False,
                    "channel": "beta",
                    "skipped_version": "0.15.0",
                }
            }
        }
        page.apply_status(status, {})

        assert page.app_auto_check.isChecked() is False
        assert page.app_channel_combo.currentData() == "beta"
        assert page.app_channel_note.isHidden() is False

        # Skipped current version: button restores the prompt.
        page.update_status = {"update_available": True, "latest": {"version": "0.15.0"}}
        page._refresh_skip_button()
        assert "恢复" in page.app_skip_btn.text()

        # Newer version not skipped: skip button enabled.
        page._app_cfg = {"skipped_version": ""}
        page._refresh_skip_button()
        assert "跳过" in page.app_skip_btn.text()
        assert page.app_skip_btn.isEnabled() is True
    finally:
        page.close()
        page.deleteLater()
