"""v0.30.5 回归：仅真实 spill-risk（fit.uses_disk_streaming）测试配置需要磁盘写入知情确认。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from local_ai_hub import model_trials as trials
from local_ai_hub.catalog import ModelCatalog as CoreCatalog
from local_ai_hub.config import AppPaths
from local_ai_hub.config import get_paths as core_get_paths
from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths
from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.core.catalog import ModelCatalog as LifecycleCatalog
from local_ai_hub.lifecycle.services.onboarding import OnboardingError
from local_ai_hub.tiers import load_tiers


def _catalogs() -> tuple[CoreCatalog, LifecycleCatalog, dict[str, Any]]:
    cp = core_get_paths()
    root = Path(__file__).resolve().parents[1]
    return (
        CoreCatalog(cp.catalog_file),
        LifecycleCatalog(root / "src" / "local_ai_hub" / "lifecycle" / "data" / "model_catalog.json"),
        load_tiers(cp.tiers_file),
    )


def _synthetic_trial_options() -> dict[str, Any]:
    def cfg(
        cid: str,
        *,
        tier_id: str,
        tier_name: str,
        model_id: str,
        name: str,
        disk: bool,
    ) -> dict[str, Any]:
        return {
            "id": cid,
            "tier_id": tier_id,
            "tier_name": tier_name,
            "model_id": model_id,
            "name": name,
            "ollama_model": f"{model_id}:latest",
            "size_gb": 3.0,
            "installed": True,
            "testable": True,
            "predicted": {"tokens_per_sec": 20.0},
            "prediction": {},
            "fit": {
                "uses_disk_streaming": disk,
                "resource_label": "可能写入磁盘（SSD 流式）" if disk else "全量驻留显存",
                "resource_tone": "amber" if disk else "green",
            },
        }

    return {
        "tiers": [
            {
                "id": "easy",
                "name": "轻松",
                "configs": [
                    cfg(
                        "easy:safe",
                        tier_id="easy",
                        tier_name="轻松",
                        model_id="safe-model",
                        name="Safe Model",
                        disk=False,
                    )
                ],
            },
            {
                "id": "extreme",
                "name": "榨干",
                "configs": [
                    cfg(
                        "extreme:spill",
                        tier_id="extreme",
                        tier_name="榨干",
                        model_id="spill-model",
                        name="Spill Model",
                        disk=True,
                    )
                ],
            },
        ],
    }


def test_disk_consent_wording_is_short_plain_risk() -> None:
    """Risk copy is one short note + one short checkbox, plain wording, no jargon stack."""

    assert "可能写入磁盘" in trials.DISK_SPILL_RISK_DETAIL
    assert "变慢" in trials.DISK_SPILL_RISK_DETAIL
    assert trials.DISK_SPILL_CONSENT_TEXT.startswith("我了解")
    assert "可能写入磁盘" in trials.DISK_SPILL_CONSENT_TEXT
    for text in (trials.DISK_SPILL_RISK_DETAIL, trials.DISK_SPILL_CONSENT_TEXT):
        for banned in ("SSD", "页面文件", "写入量", "持续写入", "会持续", "必然", "一定会"):
            assert banned not in text, text


def test_disk_streaming_helper_only_matches_real_spill_flag() -> None:
    assert trials.config_uses_disk_streaming({"fit": {"uses_disk_streaming": True}})
    assert not trials.config_uses_disk_streaming({"fit": {"uses_disk_streaming": False}})
    assert not trials.config_uses_disk_streaming({"fit": {"resource_label": "可能写入磁盘（SSD 流式）"}})
    assert not trials.config_uses_disk_streaming({"fit": None})
    assert not trials.config_uses_disk_streaming({})
    assert not trials.config_uses_disk_streaming(None)  # type: ignore[arg-type]
    assert trials.selection_uses_disk_streaming(
        [{"fit": {"uses_disk_streaming": False}}, {"fit": {"uses_disk_streaming": True}}]
    )
    assert not trials.selection_uses_disk_streaming([{"fit": {"uses_disk_streaming": False}}])


def test_real_trial_options_expose_disk_spill_flag_for_extreme_only(reference_hardware: dict[str, Any]) -> None:
    core, life, tiers = _catalogs()
    opts = trials.build_trial_options(
        core_catalog=core,
        lifecycle_catalog=life,
        hardware=reference_hardware,
        installed_map={},
        tiers_data=tiers,
        benchmark_records=[],
        recommended_tier="balanced",
    )
    configs = [c for t in opts["tiers"] for c in t["configs"]]
    assert any(trials.config_uses_disk_streaming(c) for c in configs)
    for cfg in configs:
        assert trials.config_uses_disk_streaming(cfg) is bool((cfg.get("fit") or {}).get("uses_disk_streaming"))
    extreme = next(t for t in opts["tiers"] if t["id"] == "extreme")
    assert all(trials.config_uses_disk_streaming(c) for c in extreme["configs"])
    hard = next(t for t in opts["tiers"] if t["id"] == "hard")
    assert all(not trials.config_uses_disk_streaming(c) for c in hard["configs"])


def test_start_model_trials_requires_disk_ack_only_for_spill_configs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = LifecyclePaths.resolve(data_dir=tmp_path / "data")
    paths.ensure_runtime_dirs()
    container = AppContainer(paths)
    try:
        ob = container.onboarding
        monkeypatch.setattr(ob, "model_trial_options", lambda include_community=False: _synthetic_trial_options())
        monkeypatch.setattr(ob, "_run_trial_thread", lambda state: None)

        with pytest.raises(OnboardingError, match="写入磁盘"):
            ob.start_model_trials(["extreme:spill"])
        assert ob.trial_status()["run"]["status"] == "idle"

        # Non-spill config keeps the old behavior: no acknowledgment required.
        safe_state = ob.start_model_trials(["easy:safe"])
        assert safe_state["run"]["status"] == "running"
        if ob._trial_thread is not None:
            ob._trial_thread.join(timeout=3)

        # Spill config starts only with the explicit disk-write acknowledgment.
        spill_state = ob.start_model_trials(["extreme:spill"], disk_write_ack=True)
        assert spill_state["run"]["status"] == "running"
        item = spill_state["run"]["items"][0]
        assert item["config_id"] == "extreme:spill"
        assert item["fit"]["uses_disk_streaming"] is True
        if ob._trial_thread is not None:
            ob._trial_thread.join(timeout=3)
    finally:
        container.close()


def test_start_model_trials_mixed_selection_requires_ack_only_for_spill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mix of safe and spill configs still needs the ack; safe-only does not."""

    paths = LifecyclePaths.resolve(data_dir=tmp_path / "data")
    paths.ensure_runtime_dirs()
    container = AppContainer(paths)
    try:
        ob = container.onboarding
        monkeypatch.setattr(ob, "model_trial_options", lambda include_community=False: _synthetic_trial_options())
        monkeypatch.setattr(ob, "_run_trial_thread", lambda state: None)

        # Mixed selection without acknowledgment is rejected.
        with pytest.raises(OnboardingError, match="写入磁盘"):
            ob.start_model_trials(["easy:safe", "extreme:spill"])
        assert ob.trial_status()["run"]["status"] == "idle"

        # Mixed selection with acknowledgment forwards to the run.
        mixed = ob.start_model_trials(["easy:safe", "extreme:spill"], disk_write_ack=True)
        assert mixed["run"]["status"] == "running"
        ids = [item["config_id"] for item in mixed["run"]["items"]]
        assert ids == ["easy:safe", "extreme:spill"]
        if ob._trial_thread is not None:
            ob._trial_thread.join(timeout=3)
    finally:
        container.close()


def test_trial_start_api_forwards_disk_write_ack(
    tmp_path: Path,
    reference_hardware: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient

    import local_ai_hub.service as service_module
    from local_ai_hub.api import create_app
    from local_ai_hub.service import HubService

    monkeypatch.setattr(service_module, "detect_hardware", lambda: reference_hardware)
    monkeypatch.setattr(service_module, "disk_usage_for_path", lambda path, disks=None: reference_hardware["data_disk"])
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    service = HubService(paths=AppPaths.resolve(data_dir=tmp_path / "data"))
    app = create_app(service=service)
    ob = app.state.container.onboarding
    monkeypatch.setattr(ob, "model_trial_options", lambda include_community=False: _synthetic_trial_options())
    monkeypatch.setattr(ob, "_run_trial_thread", lambda state: None)

    with TestClient(
        app,
        base_url="http://127.0.0.1:8765",
        headers={"Origin": "http://127.0.0.1:8765"},
    ) as client:
        denied = client.post("/api/onboarding/trials/start", json={"candidate_ids": ["extreme:spill"]})
        assert denied.status_code == 400
        assert "写入磁盘" in denied.json()["detail"]
        assert ob._trial_thread is None

        safe = client.post("/api/onboarding/trials/start", json={"candidate_ids": ["easy:safe"]})
        assert safe.status_code == 200
        assert safe.json()["run"]["status"] == "running"
        if ob._trial_thread is not None:
            ob._trial_thread.join(timeout=3)

        allowed = client.post(
            "/api/onboarding/trials/start",
            json={"candidate_ids": ["extreme:spill"], "disk_write_ack": True},
        )
        assert allowed.status_code == 200
        assert allowed.json()["run"]["status"] == "running"
        assert allowed.json()["run"]["items"][0]["fit"]["uses_disk_streaming"] is True
        if ob._trial_thread is not None:
            ob._trial_thread.join(timeout=3)


def test_trial_start_api_rejects_mixed_selection_without_ack(
    tmp_path: Path,
    reference_hardware: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient

    import local_ai_hub.service as service_module
    from local_ai_hub.api import create_app
    from local_ai_hub.service import HubService

    monkeypatch.setattr(service_module, "detect_hardware", lambda: reference_hardware)
    monkeypatch.setattr(service_module, "disk_usage_for_path", lambda path, disks=None: reference_hardware["data_disk"])
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    service = HubService(paths=AppPaths.resolve(data_dir=tmp_path / "data"))
    app = create_app(service=service)
    ob = app.state.container.onboarding
    monkeypatch.setattr(ob, "model_trial_options", lambda include_community=False: _synthetic_trial_options())
    monkeypatch.setattr(ob, "_run_trial_thread", lambda state: None)

    with TestClient(
        app,
        base_url="http://127.0.0.1:8765",
        headers={"Origin": "http://127.0.0.1:8765"},
    ) as client:
        denied = client.post(
            "/api/onboarding/trials/start",
            json={"candidate_ids": ["easy:safe", "extreme:spill"]},
        )
        assert denied.status_code == 400
        assert "写入磁盘" in denied.json()["detail"]
        assert ob._trial_thread is None

        allowed = client.post(
            "/api/onboarding/trials/start",
            json={"candidate_ids": ["easy:safe", "extreme:spill"], "disk_write_ack": True},
        )
        assert allowed.status_code == 200
        assert [item["config_id"] for item in allowed.json()["run"]["items"]] == [
            "easy:safe",
            "extreme:spill",
        ]
        if ob._trial_thread is not None:
            ob._trial_thread.join(timeout=3)
