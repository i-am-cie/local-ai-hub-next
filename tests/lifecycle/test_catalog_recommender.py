from __future__ import annotations

import copy
import json

import pytest

from local_ai_hub.lifecycle.core.catalog import CatalogError, ModelCatalog
from local_ai_hub.lifecycle.core.recommender import Recommender

from .conftest import make_hardware


def test_real_catalog_is_valid_and_covers_all_categories(catalog):
    stats = catalog.stats()
    assert stats["total"] == 48
    assert stats["categories"] == 4
    assert stats["by_category"] == {"text": 32, "image": 6, "video": 6, "3d": 4}
    assert stats["by_source"] == {"official": 36, "community": 12}
    assert set(stats["by_runtime"]) == {"ollama", "comfyui", "python"}
    for category in ("text", "image", "video", "3d"):
        assert len(catalog.models(category=category)) >= 4


def test_catalog_query_and_get(catalog):
    assert catalog.get("qwen3-8b")["runtime"] == "ollama"
    assert catalog.get("nope") is None
    with pytest.raises(KeyError):
        catalog.require("nope")
    assert [m["id"] for m in catalog.models(category="text", query="中文") if m["id"] == "qwen3-8b"]
    assert all(m["category"] == "3d" for m in catalog.models(category="3d"))
    assert len(catalog.models(source_type="official")) == 36
    h3 = catalog.require("minimax-h3-ref2va-nvfp4")
    assert h3["quant"].startswith("NVFP4") and "tela" in h3["quant"]
    assert h3["min_vram_gb"] == 8 and h3["min_ram_gb"] == 16 and h3["recommended_ram_gb"] == 32
    community = catalog.models(source_type="community")
    assert len(community) == 12
    assert all(m["source_type"] == "community" and m["uncensored"] is True for m in community)
    assert all(m["category"] == "text" and m["runtime"] == "ollama" for m in community)
    assert len(catalog.models(category="text", source_type="community")) == 12
    assert catalog.models(source_type="unknown") == []
    assert len(catalog.models(query="社区无审查")) == 12
    assert all("社区无审查" in m["name"] for m in catalog.models(query="社区无审查"))
    assert [s["id"] for s in catalog.source_types()] == ["official", "community"]


def test_community_catalog_entries_are_pullable(catalog):
    community = catalog.models(source_type="community")
    pulls = {m["deploy"]["ollama"]["pull"] for m in community}
    assert "huihui_ai/qwen3-abliterated:8b" in pulls
    assert "huihui_ai/deepseek-r1-abliterated:7b" in pulls
    assert "huihui_ai/Qwen4-abliterated:35b-a3b-UD-IQ3_S" in pulls
    assert "huihui_ai/qwen3.5-abliterated:9b" in pulls
    assert "huihui_ai/gemma-4-abliterated:E4b-qat" in pulls
    assert "huihui_ai/Qwen3.8-abliterated:27b" in pulls
    assert "huihui_ai/Qwen3.6-abliterated:35b-a3b" in pulls
    for model in community:
        assert model["deploy"]["ollama"]["pull"].startswith("huihui_ai/")
        assert model["workbench"]["type"] == "chat"
        assert "社区无审查" in model["tags"]


def test_community_refresh_metadata(catalog):
    assert catalog.data["research_checked_at"] == "2026-12-19"
    assert len(catalog.data["research_sources"]) >= 8
    assert "Qwen3.5 9B" in catalog.data["selection_summary"]
    picks = [m for m in catalog.models() if m.get("community_pick")]
    assert len(picks) == 15
    assert sum(1 for m in picks if m["source_type"] == "community") == 6
    assert all(m.get("community_note") for m in picks)
    assert catalog.require("qwen3-8b").get("community_pick") is None
    qwen9 = catalog.require("qwen3.5-9b")
    assert qwen9["source_type"] == "official" and qwen9["community_pick"] is True
    assert "Apidog" in qwen9["community_note"]
    assert qwen9["deploy"]["ollama"]["pull"] == "qwen3.5:9b"
    assert catalog.require("gemma4-12b")["deploy"]["ollama"]["pull"] == "gemma4:12b"
    assert catalog.require("gpt-oss-20b")["deploy"]["ollama"]["pull"] == "gpt-oss:20b"
    assert catalog.require("qwen4-35b-a3b")["deploy"]["ollama"]["pull"] == "qwen4:35b-a3b"
    abliterated = catalog.require("gemma4-e4b-abliterated")
    assert abliterated["source_type"] == "community" and abliterated["uncensored"] is True
    assert "InsiderLLM" in abliterated["community_note"]


def test_community_directory_and_verified_links(catalog):
    platforms = catalog.community_platforms()
    ids = {p["id"] for p in platforms}
    assert ids == {
        "modelscope",
        "modelers",
        "atomgit",
        "scnet",
        "opencsg",
        "openi",
        "openbmb",
        "moark",
        "huggingface",
        "github",
        "hf-mirror",
    }
    assert len(platforms) == 11
    assert all(str(p["url"]).startswith("https://") for p in platforms)

    ms = catalog.require("qwen3.5-9b")
    links = {item["platform"]: item["url"] for item in ms["community_links"]}
    assert links["modelscope"] == "https://modelscope.cn/models/Qwen/Qwen3.5-9B"
    assert links["atomgit"] == "https://ai.atomgit.com/hf_mirrors/Qwen/Qwen3.5-9B"
    assert links["opencsg"] == "https://opencsg.com/models/Qwen/Qwen3.5-9B"

    # 35 official models carry verified direct links; community abliterated variants keep Ollama source only.
    linked = [m for m in catalog.models() if m.get("community_links")]
    assert len(linked) == 35
    assert all(str(link["url"]).startswith(("https://", "http://")) for m in linked for link in m["community_links"])

    # Searching a domestic community name finds models with a verified mirror page.
    assert any(m["id"] == "qwen3.5-9b" for m in catalog.models(query="魔搭"))
    assert any(m["id"] == "wan2.2-ti2v-5b" for m in catalog.models(query="AtomGit"))

    # Newly added ultra-light Qwen3.5 tiers from community research.
    assert catalog.require("qwen3.5-2b")["deploy"]["ollama"]["pull"] == "qwen3.5:2b"
    assert catalog.require("qwen3.5-2b")["community_pick"] is True
    assert catalog.require("qwen3.5-0.8b")["deploy"]["ollama"]["pull"] == "qwen3.5:0.8b"
    assert catalog.require("qwen3.5-0.8b")["size_gb"] <= 2

    payload = copy.deepcopy(catalog.data)
    payload["models"][0]["community_links"] = [{"platform": "modelscope", "label": "x", "url": "javascript:alert(1)"}]
    issues = ModelCatalog.validate(payload)
    assert any("url must be http" in issue for issue in issues)

    payload = copy.deepcopy(catalog.data)
    payload["community_platforms"] = [{"id": "x"}]
    issues = ModelCatalog.validate(payload)
    assert any("missing 'name'" in issue for issue in issues)
    assert any("strengths must be a non-empty list" in issue for issue in issues)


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

    # CPU-only: text model is usable via RAM (canonical fit “可驻留内存”),
    # and CPU must never be sold as “极佳适配”; image model is not usable.
    cpu_hw = make_hardware(has_cuda=False, ram_gb=32.0)
    cpu_text = rec.evaluate_model(qwen8, cpu_hw, disk_free_gb=200.0)
    assert cpu_text["fit"] in {"ideal", "good"} and cpu_text["usable"]
    assert cpu_text["fit_label"] != "极佳适配"
    assert rec.evaluate_model(sdxl, cpu_hw, disk_free_gb=200.0)["fit"] == "insufficient"

    # Disk guard overrides everything.
    no_disk = rec.evaluate_model(qwen8, make_hardware(), disk_free_gb=3.0)
    assert no_disk["fit"] == "insufficient"
    assert "剩余 3.0 GB" in no_disk["reasons"][0] and "不足" in no_disk["reasons"][0]

    # Occupied VRAM produces a warning but does not change fit.
    busy = rec.evaluate_model(qwen8, make_hardware(vram_gb=8.0, vram_free_gb=0.5), disk_free_gb=200.0)
    assert busy["fit"] == "ideal"
    assert any("空闲显存" in w for w in busy["warnings"])


def test_build_plan_for_mainstream_machine(catalog, app_paths):
    hw = make_hardware(vram_gb=8.0, vram_free_gb=6.0, ram_gb=16.0, disk_free_gb=200.0)
    rec = Recommender(catalog, app_paths)
    plan = rec.build_plan(hw, toolchain=[], persist=True)

    primaries = {c["category"]: (c["primary"]["model"]["id"] if c["primary"] else None) for c in plan["categories"]}
    # 统一评估加 profile/质量排序后：文本仍是质量更高的 Gemma 4 12B（fit=good），
    # 图像在 8GB 显存下走 FLUX schnell 一类适配档，不再写死旧目录快照。
    assert primaries["text"] in {"gemma4-12b", "qwen3.5-9b"}
    assert primaries["image"] in {"flux1-schnell", "sdxl-base-1.0"}
    assert primaries["3d"] is not None
    assert primaries["video"] is not None
    text_plan = next(c for c in plan["categories"] if c["category"] == "text")
    alt_ids = [a["model"]["id"] for a in text_plan["alternatives"]]
    assert {"qwen3.5-9b", "qwen3.5-4b"}.issubset(set(alt_ids)) or "qwen3.5-4b" in alt_ids
    assert "qwen3-8b" in alt_ids or "qwen3.5-9b" in alt_ids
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
    assert primaries["text"] == "qwen4-35b-a3b"
    assert primaries["image"] in {"flux1-schnell", "flux1-dev", "qwen-image"}
    assert primaries["video"] in {"minimax-h3-ref2va-nvfp4", "wan2.2-ti2v-5b", "hunyuanvideo"}
    assert primaries["3d"] in {"triposg", "hunyuan3d-2"}


def test_build_plan_prefers_community_picks_by_vram_tier(catalog, app_paths):
    rec = Recommender(catalog, app_paths)

    mid = rec.build_plan(
        make_hardware(vram_gb=12.0, vram_free_gb=10.0, ram_gb=16.0, disk_free_gb=300.0), toolchain=[], persist=False
    )
    mid_text = next(c for c in mid["categories"] if c["category"] == "text")["primary"]["model"]["id"]
    assert mid_text == "gemma4-12b"

    upper = rec.build_plan(
        make_hardware(vram_gb=16.0, vram_free_gb=14.0, ram_gb=32.0, disk_free_gb=300.0), toolchain=[], persist=False
    )
    upper_text = next(c for c in upper["categories"] if c["category"] == "text")["primary"]["model"]["id"]
    assert upper_text in {"qwen3.8-27b", "qwen3.6-35b-a3b"}

    high = rec.build_plan(
        make_hardware(vram_gb=24.0, vram_free_gb=22.0, ram_gb=32.0, disk_free_gb=400.0), toolchain=[], persist=False
    )
    high_text = next(c for c in high["categories"] if c["category"] == "text")["primary"]["model"]["id"]
    assert high_text in {"qwen4-35b-a3b", "qwen3.8-27b", "qwen3.6-35b-a3b"}

    # Community models stay selectable but never outrank official models as primaries.
    community_ids = {m["id"] for m in catalog.models(source_type="community")}
    for plan in (mid, upper, high):
        for c in plan["categories"]:
            if c["primary"]:
                assert c["primary"]["model"]["id"] not in community_ids
                assert all(a["model"]["id"] not in community_ids for a in c["alternatives"])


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
    assert len(fit_map) == 48
    assert fit_map["qwen3.5-9b"]["fit"] in {"ideal", "good"}
    assert fit_map["qwen3-8b"]["fit"] == "ideal"
    assert fit_map["gpt-oss-20b"]["fit"] == "insufficient"
    assert fit_map["qwen-image"]["fit"] == "insufficient"


def test_plan_is_json_serializable_and_catalog_immutable(catalog, app_paths):
    snapshot = copy.deepcopy(catalog.data)
    plan = Recommender(catalog, app_paths).build_plan(make_hardware(), toolchain=[], persist=False)
    json.dumps(plan, ensure_ascii=False)
    assert catalog.data == snapshot
