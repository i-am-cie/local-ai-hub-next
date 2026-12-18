from __future__ import annotations

import copy
import json

import pytest

from local_ai_hub.lifecycle.core.catalog import CatalogError, ModelCatalog
from local_ai_hub.lifecycle.core.recommender import Recommender
from .conftest import make_hardware


def test_real_catalog_is_valid_and_covers_all_categories(catalog):
    stats = catalog.stats()
    assert stats["total"] == 31
    assert stats["categories"] == 4
    assert stats["by_category"] == {"text": 16, "image": 6, "video": 5, "3d": 4}
    assert stats["by_source"] == {"official": 25, "community": 6}
    assert set(stats["by_runtime"]) == {"ollama", "comfyui", "python"}
    for category in ("text", "image", "video", "3d"):
        assert len(catalog.models(category=category)) >= 4


def test_catalog_query_and_get(catalog):
    assert catalog.get("qwen3-8b")["runtime"] == "ollama"
    assert catalog.get("nope") is None
    with pytest.raises(KeyError):
        catalog.require("nope")
    assert [m["id"] for m in catalog.models(category="text", query="中文") if m["id"] == "qwen3-8b"]
    assert all("3d" == m["category"] for m in catalog.models(category="3d"))
    assert len(catalog.models(source_type="official")) == 25
    community = catalog.models(source_type="community")
    assert len(community) == 6
    assert all(m["source_type"] == "community" and m["uncensored"] is True for m in community)
    assert all(m["category"] == "text" and m["runtime"] == "ollama" for m in community)
    assert len(catalog.models(category="text", source_type="community")) == 6
    assert catalog.models(source_type="unknown") == []
    assert len(catalog.models(query="社区无审查")) == 6
    assert all("社区无审查" in m["name"] for m in catalog.models(query="社区无审查"))
    assert [s["id"] for s in catalog.source_types()] == ["official", "community"]


def test_community_catalog_entries_are_pullable(catalog):
    community = catalog.models(source_type="community")
    pulls = {m["deploy"]["ollama"]["pull"] for m in community}
    assert "huihui_ai/qwen3-abliterated:8b" in pulls
    assert "huihui_ai/deepseek-r1-abliterated:7b" in pulls
    assert "huihui_ai/Qwen4-abliterated:35b-a3b-UD-IQ3_S" in pulls
    for model in community:
        assert model["deploy"]["ollama"]["pull"].startswith("huihui_ai/")
        assert model["workbench"]["type"] == "chat"
        assert "社区无审查" in model["tags"]


def test_catalog_validation_reports_issues(tmp_path):
    bad = {
        "categories": [{"id": "text"}],
        "models": [
            {"id": "a", "category": "unknown", "runtime": "ollama", "deploy": {}},
            {"id": "a", "category": "text", "runtime": "comfyui", "deploy": {"comfyui": {"files": []}}},
            {
                "id": "c",
                "category": "text",
                "runtime": "ollama",
                "source_type": "unknown",
                "deploy": {"ollama": {"pull": "qwen3:8b"}},
            },
        ],
    }
    issues = ModelCatalog.validate(bad)
    assert any("unknown category" in i for i in issues)
    assert any("duplicate id" in i for i in issues)
    assert any("deploy spec missing runtime" in i for i in issues)
    assert any("comfyui deploy requires files" in i for i in issues)
    assert any("unknown source_type" in i for i in issues)

    bad_file = tmp_path / "bad.json"
    bad_file.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(CatalogError):
        ModelCatalog(bad_file)
    with pytest.raises(CatalogError):
        ModelCatalog(tmp_path / "missing.json")


def test_evaluate_model_fit_levels(catalog):
    rec = Recommender(catalog)
    qwen8 = catalog.require("qwen3-8b")
    sdxl = catalog.require("sdxl-base-1.0")

    ideal = rec.evaluate_model(qwen8, make_hardware(vram_gb=8.0, ram_gb=16.0), disk_free_gb=200.0)
    assert ideal["fit"] == "ideal" and ideal["usable"]

    # 4 GB VRAM / 8 GB RAM cannot comfortably host the 8B model.
    low = rec.evaluate_model(qwen8, make_hardware(vram_gb=4.0, ram_gb=8.0), disk_free_gb=200.0)
    assert low["fit"] == "insufficient" and not low["usable"]

    # 6 GB VRAM / 16 GB RAM meets minimum but not recommended spec.
    good = rec.evaluate_model(qwen8, make_hardware(vram_gb=6.0, ram_gb=16.0), disk_free_gb=200.0)
    assert good["fit"] == "good"

    # CPU-only: text model still usable via RAM, image model is not.
    cpu_hw = make_hardware(has_cuda=False, ram_gb=32.0)
    assert rec.evaluate_model(qwen8, cpu_hw, disk_free_gb=200.0)["fit"] == "good"
    assert rec.evaluate_model(sdxl, cpu_hw, disk_free_gb=200.0)["fit"] == "insufficient"

    # Disk guard overrides everything.
    no_disk = rec.evaluate_model(qwen8, make_hardware(), disk_free_gb=3.0)
    assert no_disk["fit"] == "insufficient"
    assert "磁盘剩余" in no_disk["reasons"][0]

    # Occupied VRAM produces a warning but does not change fit.
    busy = rec.evaluate_model(qwen8, make_hardware(vram_gb=8.0, vram_free_gb=0.5), disk_free_gb=200.0)
    assert busy["fit"] == "ideal"
    assert any("空闲显存" in w for w in busy["warnings"])


def test_build_plan_for_mainstream_machine(catalog, app_paths):
    hw = make_hardware(vram_gb=8.0, vram_free_gb=6.0, ram_gb=16.0, disk_free_gb=200.0)
    rec = Recommender(catalog, app_paths)
    plan = rec.build_plan(hw, toolchain=[], persist=True)

    primaries = {c["category"]: (c["primary"]["model"]["id"] if c["primary"] else None) for c in plan["categories"]}
    assert primaries["text"] == "qwen3-8b"
    assert primaries["image"] == "sdxl-base-1.0"
    assert primaries["3d"] == "triposg"
    assert primaries["video"] is not None
    assert plan["tier"] == "mainstream"
    assert plan["estimated_total_download_gb"] > 0
    assert plan["estimated_minutes"] > 0
    assert all(c["alternatives"] for c in plan["categories"])
    assert app_paths.last_plan_file.exists()
    saved = json.loads(app_paths.last_plan_file.read_text(encoding="utf-8"))
    assert saved["plan_id"] == plan["plan_id"]


def test_build_plan_scales_with_high_end_hardware(catalog, app_paths):
    hw = make_hardware(vram_gb=32.0, vram_free_gb=30.0, ram_gb=64.0, disk_free_gb=500.0)
    rec = Recommender(catalog, app_paths)
    plan = rec.build_plan(hw, toolchain=[], persist=False)
    primaries = {c["category"]: c["primary"]["model"]["id"] for c in plan["categories"] if c["primary"]}
    assert primaries["text"] == "qwen3-14b"
    assert primaries["image"] in {"flux1-schnell", "flux1-dev", "qwen-image"}
    assert primaries["video"] in {"wan2.2-ti2v-5b", "hunyuanvideo"}
    assert primaries["3d"] in {"triposg", "hunyuan3d-2"}


def test_build_plan_on_cpu_only_machine(catalog, app_paths):
    hw = make_hardware(has_cuda=False, ram_gb=32.0, disk_free_gb=200.0)
    rec = Recommender(catalog, app_paths)
    plan = rec.build_plan(hw, toolchain=[], persist=False)
    by_cat = {c["category"]: c for c in plan["categories"]}
    assert by_cat["text"]["primary"] is not None
    assert by_cat["image"]["primary"] is None
    assert by_cat["image"]["note"]
    assert "当前硬件下该品类没有可运行的模型" in by_cat["image"]["note"]


def test_fit_map_covers_every_model(catalog, app_paths):
    hw = make_hardware()
    fit_map = Recommender(catalog, app_paths).fit_map(hw, disk_free_gb=200.0)
    assert len(fit_map) == 31
    assert fit_map["qwen3-8b"]["fit"] == "ideal"
    assert fit_map["qwen-image"]["fit"] == "insufficient"


def test_plan_is_json_serializable_and_catalog_immutable(catalog, app_paths):
    snapshot = copy.deepcopy(catalog.data)
    plan = Recommender(catalog, app_paths).build_plan(make_hardware(), toolchain=[], persist=False)
    json.dumps(plan, ensure_ascii=False)
    assert catalog.data == snapshot