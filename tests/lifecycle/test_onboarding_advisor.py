"""Pure-logic tests for the onboarding advisor (no IO, no engine / store)."""

from __future__ import annotations

import pytest

from local_ai_hub.lifecycle.services.onboarding import load_guide
from local_ai_hub.lifecycle.services.onboarding_advisor import OnboardingAdvisor


@pytest.fixture(scope="module")
def advisor() -> OnboardingAdvisor:
    return OnboardingAdvisor(load_guide())


def _option(model_id: str, *, usable: bool = True, fit: str = "good", size_gb: float = 4.0,
            quality: float = 80.0, speed: float = 60.0) -> dict:
    return {
        "key": f"catalog:{model_id}",
        "kind": "catalog",
        "model_id": model_id,
        "name": model_id,
        "usable": usable,
        "fit": fit,
        "size_gb": size_gb,
        "quality_score": quality,
        "speed_score": speed,
        "reasons": [],
        "warnings": [],
    }


# ------------------------------------------------------------------ purposes
def test_purpose_defs_match_contract(advisor: OnboardingAdvisor) -> None:
    assert advisor.purpose_ids() == ["drama", "text_code", "image", "video", "audio", "3d", "light"]
    assert advisor.purpose_def("drama")["id"] == "drama"
    assert advisor.purpose_def("nope") is None


def test_components_for_merge_and_dedup(advisor: OnboardingAdvisor) -> None:
    comps = advisor.components_for(["image", "video"])
    ids = [c["id"] for c in comps]
    assert "image" in ids and "video" in ids and "upscale" in ids
    assert ids.count("upscale") == 1
    image = next(c for c in comps if c["id"] == "image")
    assert "image" in image["purpose_ids"]
    assert image["required"] is True


def test_components_for_required_is_or(advisor: OnboardingAdvisor) -> None:
    comps = advisor.components_for(["drama", "light"])
    text = next(c for c in comps if c["id"] == "text")
    assert text["required"] is True  # required in both
    video = next(c for c in comps if c["id"] == "video")
    assert "drama" in video["purpose_ids"] and "light" in video["purpose_ids"]


def test_components_for_custom_legacy(advisor: OnboardingAdvisor) -> None:
    comps = advisor.components_for([], legacy_route_id="custom")
    assert comps, "custom route keeps its legacy components"
    assert all(c["purpose_ids"] == [] for c in comps)


def test_entries_for_dedupe_by_key(advisor: OnboardingAdvisor) -> None:
    entries = advisor.entries_for(["image", "video"])
    keys = [e["key"] for e in entries]
    assert keys == ["workbench"]
    assert entries[0]["page"] == "workbench"


def test_tool_ids_for_dedupe_and_runtime_append(advisor: OnboardingAdvisor) -> None:
    ids = advisor.tool_ids_for(["drama"], runtime_tools=["ollama", "comfyui"])
    assert ids[0] == "ollama"
    assert ids.count("ollama") == 1
    # runtime-derived tools that are not already listed are appended.
    assert "python" in ids and ids.index("comfyui") < len(ids)


# --------------------------------------------------------------------- tiers
def test_recommended_tier_rules(advisor: OnboardingAdvisor) -> None:
    assert advisor.recommended_tier({"has_cuda": False, "vram_total_gb": 0, "ram_total_gb": 16})["id"] == "light"
    high = advisor.recommended_tier({"has_cuda": True, "vram_total_gb": 20, "ram_total_gb": 32})
    assert high["id"] == "high" and "20.0" in high["reason"]
    balanced = advisor.recommended_tier({"has_cuda": True, "vram_total_gb": 8.0, "ram_total_gb": 16})
    assert balanced["id"] == "balanced"
    light = advisor.recommended_tier({"has_cuda": True, "vram_total_gb": 4.0, "ram_total_gb": 8})
    assert light["id"] == "light" and "4.0" in light["reason"]


def test_effective_tier(advisor: OnboardingAdvisor) -> None:
    hw = {"has_cuda": True, "vram_total_gb": 20, "ram_total_gb": 32}
    assert advisor.effective_tier("", True, hw) == "high"
    assert advisor.effective_tier("light", False, hw) == "light"
    # Unknown explicit tier falls back to the recommendation.
    assert advisor.effective_tier("bogus", False, hw) == "high"


# -------------------------------------------------------------------- ranking
def test_rank_reuse_returns_empty(advisor: OnboardingAdvisor) -> None:
    assert advisor.rank_catalog_options([_option("a")], "reuse") == []


def test_rank_usable_before_unusable(advisor: OnboardingAdvisor) -> None:
    options = [_option("bad", usable=False), _option("good")]
    ranked = advisor.rank_catalog_options(options, "balanced")
    assert ranked[0]["model_id"] == "good"
    assert len(ranked) <= 3  # at most two unusable appended


def test_rank_compact_prefers_small(advisor: OnboardingAdvisor) -> None:
    small = _option("small", size_gb=3.0)
    large = _option("large", size_gb=12.0)
    ranked = advisor.rank_catalog_options([large, small], "light")
    assert ranked[0]["model_id"] == "small"


def test_rank_high_excludes_tight(advisor: OnboardingAdvisor) -> None:
    strong = _option("strong", fit="ideal", quality=95)
    tight = _option("tight", fit="tight", quality=70)
    ranked = advisor.rank_catalog_options([tight, strong], "high")
    assert ranked[0]["model_id"] == "strong"


def test_pick_default(advisor: OnboardingAdvisor) -> None:
    local = {"key": "local:x", "kind": "local", "name": "x"}
    catalog = [_option("cat")]
    assert advisor.pick_default([local], catalog, "balanced")["key"] == "local:x"
    # reuse tier: no local -> no catalog default.
    assert advisor.pick_default([], catalog, "reuse") is None
    picked = advisor.pick_default([], catalog, "balanced")
    assert picked["model_id"] == "cat"


def test_options_view_trims_and_attaches_alternatives(advisor: OnboardingAdvisor) -> None:
    options = [_option(f"m{i}") for i in range(8)]
    view = advisor.options_view(options, "catalog:m0")
    assert len(view) == 6
    for item in view:
        alt_keys = [a["key"] for a in item["alternatives"]]
        assert len(alt_keys) <= 3
        assert "catalog:m0" not in alt_keys


# ------------------------------------------------------------- dependencies
def test_dependency_items_runtime_and_status(advisor: OnboardingAdvisor) -> None:
    models = [
        {
            "component_id": "text",
            "title": "文本大模型",
            "model": {"id": "qwen", "runtime": "ollama", "min_vram_gb": 6.0, "deploy": {}},
        }
    ]
    tools = [{"id": "ollama", "status": "ready"}, {"id": "cuda", "status": "missing"}]
    items = advisor.dependency_items(models, tools, ["text_code"])
    by_id = {i["id"]: i for i in items}
    assert by_id["ollama"]["kind"] == "runtime" and by_id["ollama"]["status"] == "ready"
    assert by_id["cuda"]["status"] == "missing"
    assert "text" in by_id["ollama"]["related"]


def test_dependency_items_dedup_shared_runtime(advisor: OnboardingAdvisor) -> None:
    models = [
        {"component_id": "image", "title": "图像", "model": {"id": "a", "runtime": "comfyui"}},
        {"component_id": "video", "title": "视频", "model": {"id": "b", "runtime": "comfyui"}},
    ]
    items = advisor.dependency_items(models, [], ["image", "video"])
    comfy = [i for i in items if i["id"] == "comfyui"]
    assert len(comfy) == 1
    assert set(comfy[0]["related"]) == {"image", "video"}


# ------------------------------------------------------------------ fix hints
def test_suggest_fix_mapping(advisor: OnboardingAdvisor) -> None:
    assert "Python 依赖" in advisor.suggest_fix("No module named llama_cpp")
    assert "网络" in advisor.suggest_fix("connection timeout")
    assert "磁盘" in advisor.suggest_fix("no space left on device")
    assert "显存" in advisor.suggest_fix("CUDA out of memory")
    assert advisor.suggest_fix("") == ""
    assert "重试" in advisor.suggest_fix("weird failure")
