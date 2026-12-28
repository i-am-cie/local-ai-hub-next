"""Security guard tests: anti-debug probes, optional offline license, runtime
security state and the desktop startup security collection.

All environment variables are injected explicitly through ``env`` mappings or
isolated with ``monkeypatch`` so the tests do not depend on the developer's
real environment.  Runtime state is reset around each case.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from local_ai_hub.security import antidebug, ed25519, license, runtime_state
from local_ai_hub.security.antidebug import AntiDebugReport
from local_ai_hub.security.license import LicenseReport


@pytest.fixture(autouse=True)
def _reset_runtime_state() -> None:
    runtime_state.reset_security_state()
    yield
    runtime_state.reset_security_state()


def _keypair() -> tuple[str, str]:
    return ed25519.generate_keypair()


def _issue_token(seed: str, payload: dict) -> str:
    return license.issue_license(payload, seed)


# ---------------------------------------------------------------------------
# Anti-debug probes
# ---------------------------------------------------------------------------


def test_anti_debug_skipped_in_source_mode() -> None:
    report = antidebug.check_anti_debug(frozen=False, env={})

    assert report.enabled is False
    assert report.debugger_detected is False
    assert report.signals == []
    assert report.skipped_reason == "not_frozen"


def test_anti_debug_probe_hit_reports_signal() -> None:
    report = antidebug.check_anti_debug(
        frozen=True,
        env={},
        probes=[("IsDebuggerPresent", lambda: True)],
    )

    assert report.enabled is True
    assert report.debugger_detected is True
    assert report.signals == ["IsDebuggerPresent"]


def test_anti_debug_clean_probe_stays_detector_silent() -> None:
    report = antidebug.check_anti_debug(
        frozen=True,
        env={},
        probes=[("CheckRemoteDebuggerPresent", lambda: False)],
    )

    assert report.enabled is True
    assert report.debugger_detected is False
    assert report.signals == []


def test_anti_debug_disabled_by_env() -> None:
    report = antidebug.check_anti_debug(
        frozen=True,
        env={"LAH_DISABLE_ANTIDEBUG": "1"},
        probes=[("probe", lambda: True)],
    )

    assert report.enabled is False
    assert report.debugger_detected is False
    assert report.skipped_reason == "disabled_by_env"
    assert antidebug.anti_debug_disabled({"LAH_DISABLE_ANTIDEBUG": "yes"}) is True


def test_anti_debug_force_flag_runs_in_source_mode() -> None:
    report = antidebug.check_anti_debug(
        frozen=False,
        env={"LAH_ANTIDEBUG_FORCE": "1"},
        probes=[("probe", lambda: True)],
    )

    assert report.enabled is True
    assert report.debugger_detected is True
    assert report.signals == ["probe"]


def test_anti_debug_probe_exception_does_not_crash() -> None:
    def _boom() -> bool:
        raise RuntimeError("probe failed")

    report = antidebug.check_anti_debug(
        frozen=True,
        env={},
        probes=[("boom", _boom)],
    )

    assert report.enabled is True
    assert report.debugger_detected is False
    assert report.signals == []


def test_anti_debug_delay_only_when_detected() -> None:
    hit = AntiDebugReport(enabled=True, debugger_detected=True, signals=["x"], message="")
    clean = AntiDebugReport(enabled=True, debugger_detected=False, signals=[], message="")

    assert antidebug.anti_debug_delay_seconds(hit) == pytest.approx(0.25)
    assert antidebug.anti_debug_delay_seconds(clean) == 0.0


# ---------------------------------------------------------------------------
# Offline license tokens
# ---------------------------------------------------------------------------


def test_license_token_valid_round_trip() -> None:
    seed, pub = _keypair()
    payload = {"product": "lah", "expires_at": "2999-01-01T00:00:00+00:00"}
    token = _issue_token(seed, payload)

    report = license.verify_license_token(token, public_keys=(pub,))

    assert isinstance(report, LicenseReport)
    assert report.valid is True
    assert report.reason == "ok"
    assert report.payload["product"] == "lah"


def test_license_token_rejects_tampered_signature() -> None:
    seed, pub = _keypair()
    token = _issue_token(seed, {"product": "lah"})
    prefix, payload_b64, signature = token.split(".")
    tampered = signature[:-2] + ("00" if signature[-2:] != "00" else "11")

    report = license.verify_license_token(f"{prefix}.{payload_b64}.{tampered}", public_keys=(pub,))

    assert report.valid is False
    assert report.reason == "invalid_signature"


def test_license_token_rejects_tampered_payload() -> None:
    seed, pub = _keypair()
    token = _issue_token(seed, {"product": "lah"})
    prefix, _payload_b64, signature = token.split(".")
    hacked = base64.urlsafe_b64encode(b'{"hacked": true}').rstrip(b"=").decode("ascii")

    report = license.verify_license_token(f"{prefix}.{hacked}.{signature}", public_keys=(pub,))

    assert report.valid is False
    assert report.reason == "invalid_signature"


def test_license_token_rejects_wrong_public_key() -> None:
    seed, pub = _keypair()
    _other_seed, other_pub = _keypair()
    token = _issue_token(seed, {"product": "lah"})

    report = license.verify_license_token(token, public_keys=(other_pub,))

    assert report.valid is False
    assert report.reason == "invalid_signature"


def test_license_token_rejects_expired() -> None:
    seed, pub = _keypair()
    payload = {"product": "lah", "expires_at": "2020-01-01T00:00:00+00:00"}
    token = _issue_token(seed, payload)
    now = datetime(2026, 12, 22, tzinfo=UTC)

    report = license.verify_license_token(token, public_keys=(pub,), now=now)

    assert report.valid is False
    assert report.reason == "expired"


def test_license_token_rejects_machine_mismatch() -> None:
    seed, pub = _keypair()
    payload = {"product": "lah", "machine_id": "machine-a"}
    token = _issue_token(seed, payload)

    mismatch = license.verify_license_token(token, public_keys=(pub,), machine_id="machine-b")
    assert mismatch.valid is False
    assert mismatch.reason == "machine_mismatch"

    matched = license.verify_license_token(token, public_keys=(pub,), machine_id="machine-a")
    assert matched.valid is True


def test_license_token_rejects_bad_format() -> None:
    seed, pub = _keypair()
    assert license.verify_license_token("garbage", public_keys=(pub,)).reason == "invalid_format"
    assert license.verify_license_token("LAH1.!!.sig", public_keys=(pub,)).reason == "invalid_payload"


def test_license_unbound_token_ignores_machine_id() -> None:
    seed, pub = _keypair()
    token = _issue_token(seed, {"product": "lah"})

    report = license.verify_license_token(token, public_keys=(pub,), machine_id="any-host")

    assert report.valid is True
    assert report.reason == "ok"


def test_license_required_flag() -> None:
    assert license.license_required({"LAH_LICENSE_REQUIRED": "1"}) is True
    assert license.license_required({"LAH_LICENSE_REQUIRED": "true"}) is True
    assert license.license_required({}) is False


def test_enforce_license_not_required_by_default() -> None:
    report = license.enforce_optional_license(env={})

    assert report.valid is True
    assert report.required is False
    assert report.reason == "not_required"


def test_enforce_license_missing_token_when_required() -> None:
    report = license.enforce_optional_license(env={"LAH_LICENSE_REQUIRED": "1"})

    assert report.valid is False
    assert report.required is True
    assert report.reason == "missing_token"


def test_enforce_license_accepts_explicit_token() -> None:
    seed, pub = _keypair()
    token = _issue_token(seed, {"product": "lah"})

    report = license.enforce_optional_license(token=token, env={"LAH_LICENSE_REQUIRED": "1"}, public_keys=(pub,))

    assert report.valid is True
    assert report.required is True
    assert report.reason == "ok"


def test_enforce_license_accepts_env_token() -> None:
    seed, pub = _keypair()
    token = _issue_token(seed, {"product": "lah"})

    report = license.enforce_optional_license(
        env={"LAH_LICENSE_REQUIRED": "1", "LAH_LICENSE_TOKEN": token}, public_keys=(pub,)
    )

    assert report.valid is True
    assert report.required is True


def test_enforce_license_reads_token_file(tmp_path: Path) -> None:
    seed, pub = _keypair()
    token = _issue_token(seed, {"product": "lah"})
    token_path = tmp_path / "license.token"
    token_path.write_text(token, encoding="utf-8")

    report = license.enforce_optional_license(
        env={"LAH_LICENSE_REQUIRED": "1"}, token_path=token_path, public_keys=(pub,)
    )

    assert report.valid is True
    assert report.required is True


def test_machine_fingerprint_is_stable_hex() -> None:
    first = license.machine_fingerprint()
    second = license.machine_fingerprint()

    assert first == second
    assert len(first) == 32
    int(first, 16)


# ---------------------------------------------------------------------------
# Process-local runtime security state
# ---------------------------------------------------------------------------


def test_runtime_state_set_and_reset() -> None:
    state = runtime_state.set_security_state(license_required=True, license_valid=False)

    assert state["license_required"] is True
    assert state["license_valid"] is False
    assert runtime_state.security_state()["license_required"] is True

    runtime_state.reset_security_state()
    defaults = runtime_state.security_state()
    assert defaults["tampered"] is False
    assert defaults["debugger_detected"] is False
    assert defaults["license_required"] is False
    assert defaults["license_valid"] is True


def test_runtime_state_merge_tampered_flag() -> None:
    runtime_state.merge_security_state({"integrity_status": "tampered", "integrity_reason": "files_modified"})

    assert runtime_state.integrity_compromised() is True
    assert runtime_state.security_state()["integrity_status"] == "tampered"
    assert runtime_state.security_state()["integrity_reason"] == "files_modified"

    runtime_state.merge_security_state({"debugger_detected": True})
    assert runtime_state.debugger_detected() is True


def test_runtime_state_merge_clean_status_not_compromised() -> None:
    runtime_state.merge_security_state({"integrity_status": "skipped", "integrity_reason": "not_frozen"})

    assert runtime_state.integrity_compromised() is False


# ---------------------------------------------------------------------------
# Desktop startup security collection
# ---------------------------------------------------------------------------


def test_collect_startup_security_source_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LAH_LICENSE_REQUIRED", raising=False)
    monkeypatch.delenv("LAH_DISABLE_ANTIDEBUG", raising=False)
    monkeypatch.delenv("LAH_ANTIDEBUG_FORCE", raising=False)

    from local_ai_hub import desktop_app

    report = desktop_app._collect_startup_security(frozen=False)

    assert report["integrity_status"] == "skipped"
    assert report["integrity"]["status"] == "skipped"
    assert report["anti_debug"]["enabled"] is False
    assert report["license"]["required"] is False
    assert report["license"]["valid"] is True


def test_security_allows_run_matrix() -> None:
    from local_ai_hub import desktop_app

    tampered = {"integrity_status": "tampered", "license": {"required": False, "valid": True}}
    license_bad = {"integrity_status": "skipped", "license": {"required": True, "valid": False}}
    clean = {"integrity_status": "ok", "license": {"required": False, "valid": True}}

    assert desktop_app._security_allows_run(tampered) is False
    assert desktop_app._security_allows_run(license_bad) is False
    assert desktop_app._security_allows_run(clean) is True


def test_run_security_status_writes_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("LAH_LICENSE_REQUIRED", raising=False)
    monkeypatch.delenv("LAH_DISABLE_ANTIDEBUG", raising=False)
    monkeypatch.delenv("LAH_ANTIDEBUG_FORCE", raising=False)

    from local_ai_hub import desktop_app

    rc = desktop_app._run_security_status(data_dir=str(tmp_path))

    assert rc == 0
    status_file = tmp_path / "security-status.json"
    assert status_file.is_file()

    payload = json.loads(status_file.read_text(encoding="utf-8"))
    assert {"ok", "version", "integrity", "anti_debug", "license"} <= payload.keys()
    assert payload["ok"] is True
    assert payload["integrity"]["status"] == "skipped"
    assert payload["license"]["required"] is False
    capsys.readouterr()
