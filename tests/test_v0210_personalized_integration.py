"""v0.21.0: integration coverage for personalized hardware advice across service/API/UI."""

from __future__ import annotations

import copy
import os
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")

import local_ai_hub.service as service_module  # noqa: E402
from local_ai_hub.api import create_app  # noqa: E402
from local_ai_hub.config import AppPaths  # noqa: E402
from local_ai_hub.lifecycle.services.onboarding_advisor import OnboardingAdvisor  # noqa: E402
from local_ai_hub.personalized import build_personal_recommendation  # noqa: E402
from local_ai_hub.service import HubService  # noqa: E402


def _hardware_for(
    name: str, vendor: str, vram: float | None, ram: float, *, integrated: bool = False
) -> dict[str, Any]:
    hw = {
        "captured_at": "2026-12-25T00:00:00+00:00",
        "hostname": "test-machine",
        "os": "Windows",
        "os_version": "11",
        "architecture": "AMD64",
        "python_version": "3.13.16",
        "cpu": {"model": "Test CPU", "physical_cores": 8, "logical_cores": 16},
        "memory": {"total_gb": ram, "available_gb": ram * 0.7, "used_percent": 30.0},
        "gpus": [
            {
                "index": 0,
                "name": name,
                "vendor": vendor,
                "vram_total_gb": vram,
                "vram_free_gb": (vram * 0.9 if vram else None),
                "vram_used_gb": (vram * 0.1 if vram else None),
                "integrated": integrated,
            }
        ]
        if vram is not None or integrated
        else [],
        "disks": [{"mount": "E:\\", "total_gb": 1000.0, "free_gb": 500.0, "used_percent": 50.0}],
        "data_disk": {"mount": "E:\\", "total_gb": 1000.0, "free_gb": 500.0, "used_percent": 50.0},
        "accelerator": {
            "has_cuda": vendor == "nvidia" and not integrated,
            "backend": "cuda" if vendor == "nvidia" and not integrated else "cpu",
            "vram_total_gb": vram,
            "vram_free_gb": (vram * 0.9 if vram else None),
            "primary_gpu": name,
            "vendor": vendor,
        },
        "profile": {"vram_gb": vram or 0.0, "ram_gb": ram, "label": "test", "summary": "test"},
    }
    return hw


@pytest.fixture
def api_client(tmp_path: Any, reference_hardware: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Any:
    from fastapi.testclient import TestClient

    hardware = copy.deepcopy(reference_hardware)
    hardware["gpus"][0]["name"] = "NVIDIA RTX 6000 Ada Generation"
    hardware["gpus"][0]["vram_total_gb"] = 48.0
    hardware["gpus"][0]["vram_free_gb"] = 44.0
    hardware["memory"]["total_gb"] = 128.0
    hardware["memory"]["available_gb"] = 100.0
    hardware["accelerator"]["vram_total_gb"] = 48.0
    hardware["accelerator"]["vram_free_gb"] = 44.0
    hardware["accelerator"]["primary_gpu"] = "NVIDIA RTX 6000 Ada Generation"
    hardware["data_disk"]["free_gb"] = 500.0
    hardware["disks"][0]["free_gb"] = 500.0

    monkeypatch.setattr(service_module, "detect_hardware", lambda: hardware)
    monkeypatch.setattr(service_module, "disk_usage_for_path", lambda path, disks=None: hardware["data_disk"])
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    svc = HubService(paths=AppPaths.resolve(data_dir=tmp_path))
    client = TestClient(
        create_app(service=svc),
        base_url="http://127.0.0.1",
        headers={"Origin": "http://127.0.0.1"},
    )
    client.hub_service = svc  # type: ignore[attr-defined]
    return client


def test_service_payloads_include_personalized_for_48gb(api_client: Any) -> None:
    svc: HubService = api_client.hub_service
    hardware = svc.hardware()
    advice = hardware["personalized"]
    assert advice["tier"]["id"] == "48gb"
    assert advice["primary"]["context"] == 65536
    assert advice["primary"]["offload"] == "不需要（全显存驻留）"
    assert advice["detected"]["gpu_id"] == "nvidia-rtx-6000-ada"
    assert hardware["profile"]["detected_line"].startswith("检测到：")
    assert "48 GB 显存" in hardware["profile"]["detected_line"]
    assert hardware["accelerator"]["gpu_id"] == "nvidia-rtx-6000-ada"
    assert hardware["accelerator"]["gpu_model"] == "NVIDIA RTX 6000 Ada Generation"
    assert hardware["accelerator"]["architecture"] == "Ada Lovelace"

    tiers = svc.tiers()
    assert tiers["personalized"]["tier"]["id"] == "48gb"
    assert tiers["recommended_tier"] == "extreme"
    one_tier = svc.tier("extreme")
    assert one_tier["personalized"]["tier"]["id"] == "48gb"

    performance = svc.performance_overview()
    assert performance["personalized"]["tier"]["id"] == "48gb"
    assert performance["hardware"]["personalized"]["tier"]["id"] == "48gb"

    dashboard = svc.dashboard()
    assert dashboard["personalized"]["tier"]["id"] == "48gb"
    assert dashboard["recommended_tier"] == "extreme"
    assert dashboard["hardware"]["personalized"]["tier"]["id"] == "48gb"


def test_api_endpoints_expose_personalized(api_client: Any) -> None:
    for path in ("/api/v1/hardware", "/api/v1/tiers"):
        resp = api_client.get(path)
        assert resp.status_code == 200, (path, resp.text)
        body = resp.json()
        assert body["personalized"]["tier"]["id"] == "48gb", path
        assert "primary" in body["personalized"], path
        assert len(body["personalized"]["scenarios"]) == 6, path
    tiers_body = api_client.get("/api/v1/tiers").json()
    assert tiers_body["recommended_tier"] == "extreme"
    tier_body = api_client.get("/api/v1/tiers/extreme").json()
    assert tier_body["personalized"]["tier"]["id"] == "48gb"
    dashboard = api_client.get("/api/v1/dashboard").json()
    assert dashboard["personalized"]["tier"]["id"] == "48gb"
    assert dashboard["recommended_tier"] == "extreme"
    hardware = api_client.get("/api/v1/hardware").json()
    assert hardware["profile"]["detected_line"].startswith("检测到：")
    assert "48 GB 显存" in hardware["profile"]["detected_line"]


@pytest.mark.parametrize(
    ("name", "vendor", "vram", "ram", "integrated", "expected_tier", "expected_band"),
    [
        ("NVIDIA GeForce RTX 4060", "nvidia", 8.0, 16.0, False, "balanced", "8gb"),
        ("NVIDIA GeForce RTX 4080", "nvidia", 16.0, 32.0, False, "high", "16gb"),
        ("NVIDIA GeForce RTX 4090", "nvidia", 24.0, 64.0, False, "high", "24gb"),
        ("NVIDIA GeForce RTX 5090", "nvidia", 32.0, 64.0, False, "max", "32gb"),
        ("NVIDIA RTX 6000 Ada Generation", "nvidia", 48.0, 128.0, False, "max", "48gb"),
        ("NVIDIA RTX PRO 6000 Blackwell", "nvidia", 96.0, 256.0, False, "max", "96gb"),
        ("Intel(R) Iris(R) Xe Graphics", "intel", None, 16.0, True, "light", "igpu"),
    ],
)
def test_onboarding_advisor_maps_personalized_to_tiers(
    name: str,
    vendor: str,
    vram: float | None,
    ram: float,
    integrated: bool,
    expected_tier: str,
    expected_band: str,
) -> None:
    hw = _hardware_for(name, vendor, vram, ram, integrated=integrated)
    personalized = build_personal_recommendation(hw)
    assert personalized["tier"]["band"] == expected_band
    advisor = OnboardingAdvisor({})
    rec = advisor.recommended_tier({"personalized": personalized})
    assert rec["id"] == expected_tier
    assert "检测到" in rec["reason"]
    assert "首选" in rec["reason"]


def test_onboarding_advisor_keeps_legacy_fallback() -> None:
    advisor = OnboardingAdvisor({})
    assert advisor.recommended_tier({"has_cuda": False, "vram_total_gb": 0})["id"] == "light"
    assert advisor.recommended_tier({"has_cuda": True, "vram_total_gb": 8})["id"] == "balanced"
    assert advisor.recommended_tier({"has_cuda": True, "vram_total_gb": 16})["id"] == "high"


def test_personalized_advice_card_renders_simple_and_complex() -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QLabel

    from local_ai_hub.desktop.hardware_advice import PersonalizedAdviceCard

    app = QApplication.instance() or QApplication(["lah-v0210-ui-tests"])
    for vram, expected_tier in ((8.0, "8gb"), (48.0, "48gb")):
        hw = _hardware_for(
            "NVIDIA GeForce RTX 4060" if vram == 8 else "NVIDIA RTX 6000 Ada Generation",
            "nvidia",
            vram,
            16.0 if vram == 8 else 128.0,
        )
        advice = build_personal_recommendation(hw)
        assert advice["tier"]["id"] == expected_tier

        simple_card = PersonalizedAdviceCard(advice, simple=True)
        complex_card = PersonalizedAdviceCard(advice, simple=False)
        compact_card = PersonalizedAdviceCard(advice, simple=False, compact=True)
        for card in (simple_card, complex_card, compact_card):
            app.processEvents()
            texts = "\n".join(label.text() for label in card.findChildren(QLabel))
            assert "为你的硬件推荐" in texts
            assert advice["detected_line"] in texts
            assert advice["tier"]["label"] in texts
            assert advice["primary"]["model"] in texts
            assert advice["simple_summary"] in texts
        simple_texts = "\n".join(label.text() for label in simple_card.findChildren(QLabel))
        complex_texts = "\n".join(label.text() for label in complex_card.findChildren(QLabel))
        assert advice["primary"]["model"] in simple_texts
        for name in ("文本", "图像", "视频", "语音", "超分", "3D"):
            assert name in complex_texts
        assert "限制" in complex_texts or "注意事项" in complex_texts
        assert "替代方案" in complex_texts
        compact_texts = "\n".join(label.text() for label in compact_card.findChildren(QLabel))
        assert "替代方案" not in compact_texts
