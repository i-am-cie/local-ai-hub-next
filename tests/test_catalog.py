"""Catalog loading, validation and remote snapshot replacement."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from local_ai_hub.catalog import CatalogError, ModelCatalog, validate_catalog


def _base_payload(catalog: ModelCatalog) -> dict:
    return copy.deepcopy(catalog.data)


def test_builtin_catalog_is_valid(catalog: ModelCatalog) -> None:
    assert catalog.version >= 1
    assert catalog.updated_at
    models = catalog.models()
    assert len(models) == 29
    categories = catalog.categories()
    assert {c["id"] for c in categories} == {"text", "image", "video", "upscale", "audio", "3d"}


def test_get_and_require(catalog: ModelCatalog) -> None:
    model = catalog.get("qwen3.5-4b")
    assert model is not None
    assert catalog.require("qwen3.5-4b")["id"] == "qwen3.5-4b"
    assert catalog.get("does-not-exist") is None
    with pytest.raises(KeyError):
        catalog.require("does-not-exist")


def test_query_filters(catalog: ModelCatalog) -> None:
    text = catalog.models(category="text")
    assert all(m["category"] == "text" for m in text)
    ollama = catalog.models(runtime="ollama")
    assert all(m["runtime"] == "ollama" for m in ollama)
    easy = catalog.models(tier="easy")
    assert all("easy" in m["tier_tags"] for m in easy)
    qwen = catalog.models(query="qwen4")
    assert any(m["id"] == "qwen4-35b-a3b-local" for m in qwen)


def test_missing_field_rejected(catalog: ModelCatalog) -> None:
    payload = _base_payload(catalog)
    del payload["models"][0]["license"]
    issues = validate_catalog(payload)
    assert any("missing field 'license'" in issue for issue in issues)
    with pytest.raises(CatalogError):
        catalog.replace(payload)


def test_duplicate_id_rejected(catalog: ModelCatalog) -> None:
    payload = _base_payload(catalog)
    payload["models"].append(copy.deepcopy(payload["models"][0]))
    issues = validate_catalog(payload)
    assert any("duplicate id" in issue for issue in issues)


def test_unknown_category_rejected(catalog: ModelCatalog) -> None:
    payload = _base_payload(catalog)
    payload["models"][0]["category"] = "stereo"
    issues = validate_catalog(payload)
    assert any("unknown category 'stereo'" in issue for issue in issues)


def test_root_must_be_object(catalog: ModelCatalog) -> None:
    issues = validate_catalog(["not", "a", "dict"])
    assert issues == ["catalog root must be an object"]


def test_remote_version_replace(catalog: ModelCatalog) -> None:
    payload = _base_payload(catalog)
    payload["version"] = catalog.version + 7
    payload["updated_at"] = "2026-12-17"
    catalog.replace(payload)
    assert catalog.version == payload["version"]
    assert catalog.updated_at == "2026-12-17"

    # Same-version replacement is still accepted (force is handled at sync layer).
    catalog.replace(_base_payload(catalog))
    assert catalog.version == catalog.version


def test_invalid_payload_raises(catalog: ModelCatalog) -> None:
    payload = _base_payload(catalog)
    payload["version"] = 0
    with pytest.raises(CatalogError):
        catalog.replace(payload)


def test_strict_schema_checks(catalog: ModelCatalog) -> None:
    payload = _base_payload(catalog)
    payload["schema_version"] = 99
    payload["updated_at"] = "not-a-date"
    payload["models"][0]["tier_tags"] = ["banana"]
    payload["models"][1]["release"] = "2026"
    payload["models"][2]["runtime"] = "unknown"
    payload["models"][3]["runtime"] = "comfyui"
    payload["models"][3]["deploy"] = {"comfyui": {"workflow": "Not A Workflow"}}
    payload["models"][4]["size_gb"] = 0
    issues = validate_catalog(payload)
    joined = "\n".join(issues)
    assert "schema_version" in joined
    assert "updated_at" in joined
    assert "unknown tier_tags" in joined
    assert "YYYY-MM" in joined
    assert "unknown runtime" in joined
    assert "snake_case workflow" in joined
    assert "size_gb" in joined


def test_missing_tier_tags_or_bad_deploy_rejected(catalog: ModelCatalog) -> None:
    payload = _base_payload(catalog)
    payload["models"][0]["tier_tags"] = []
    payload["models"][0]["deploy"] = {}
    issues = validate_catalog(payload)
    assert any("tier_tags must be a non-empty list" in issue for issue in issues)
    assert any("deploy" in issue for issue in issues)


def test_catalog_has_no_author_machine_paths_or_bad_workflows(catalog: ModelCatalog) -> None:
    raw = json.dumps(catalog.data, ensure_ascii=False)
    assert "D:/" not in raw and "D:\\\\" not in raw
    assert "E:/" not in raw and "E:\\\\" not in raw
    assert "PM9A1" not in raw
    for model in catalog.models():
        if model.get("runtime") == "comfyui":
            workflow = model["deploy"]["comfyui"]["workflow"]
            assert workflow.replace("_", "").isalnum() and workflow.islower()


def test_stats_shape(catalog: ModelCatalog) -> None:
    stats = catalog.stats()
    assert stats["total"] == 29
    assert stats["downloadable"] + stats["local_only"] == stats["total"]
    assert stats["local_only"] > 0 and stats["downloadable"] > 0
    assert stats["by_category"]
    assert stats["by_runtime"]
    assert stats["by_tier"]
    assert stats["version"] == catalog.version


def test_deploy_field_types_validated(catalog: ModelCatalog) -> None:
    payload = _base_payload(catalog)
    for model in payload["models"]:
        if model["runtime"] == "ollama":
            model["deploy"]["ollama"]["context_length"] = "4096"
            break
    for model in payload["models"]:
        if model["runtime"] == "python":
            model["deploy"]["python"]["download"] = {"repo": "", "file": 3}
            break
    for model in payload["models"]:
        if model["runtime"] == "comfyui":
            model["deploy"]["comfyui"]["port"] = 70000
            break
    issues = validate_catalog(payload)
    assert any("context_length" in issue for issue in issues)
    assert any("download.repo" in issue for issue in issues)
    assert any("port" in issue for issue in issues)


def test_bundled_workflows_match_comfyui_models(catalog: ModelCatalog) -> None:
    import json
    from pathlib import Path

    workflows_dir = Path(__file__).resolve().parent.parent / "src/local_ai_hub/data/workflows"
    workflow_models: dict[str, set[str]] = {}
    for model in catalog.models():
        deploy = model.get("deploy") or {}
        comfy = deploy.get("comfyui")
        if isinstance(comfy, dict):
            workflow_models.setdefault(comfy["workflow"], set()).add(model["id"])
    assert workflow_models
    for workflow_id, model_ids in workflow_models.items():
        path = workflows_dir / f"{workflow_id}.json"
        assert path.exists(), path
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["extra"]["workflow_id"] == workflow_id
        assert data["extra"]["model_id"] in model_ids
        assert isinstance(data["nodes"], list)


def test_load_tiers_rejects_non_numeric_budget(tmp_path) -> None:
    from local_ai_hub.tiers import TierConfigError, load_tiers

    src = Path(__file__).resolve().parent.parent / "src/local_ai_hub/data/tiers.json"
    data = json.loads(src.read_text(encoding="utf-8"))
    assert all("ram_gb" not in tier["budgets"] for tier in data["tiers"])
    data["tiers"][0]["budgets"]["reserve_ram_gb"] = "12"
    bad = tmp_path / "tiers.json"
    bad.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(TierConfigError, match="reserve_ram_gb"):
        load_tiers(bad)


def test_workflow_id_must_have_bundled_placeholder_file(catalog: ModelCatalog) -> None:
    payload = _base_payload(catalog)
    comfy_model = next(m for m in payload["models"] if m["runtime"] == "comfyui")
    comfy_model["deploy"]["comfyui"]["workflow"] = "missing_workflow"
    issues = validate_catalog(payload)
    assert any("has no placeholder file" in issue for issue in issues)


def test_catalog_has_no_dead_fields_or_local_urls(catalog: ModelCatalog) -> None:
    for model in catalog.models():
        assert "workbench" not in model
        assert str(model["source_url"]).startswith("https://")
    for model in catalog.models():
        if model.get("local_match"):
            joined = model["description"] + " " + " ".join(model["highlights"])
            assert "本机已就绪" not in joined and "本机已有" not in joined


def test_remote_snapshot_uses_trusted_https_sources(catalog: ModelCatalog) -> None:
    # Built-in catalog must already comply with the remote trust policy.
    assert validate_catalog(catalog.data, trusted_sources=True) == []
    payload = _base_payload(catalog)
    payload["models"][0]["source_url"] = "https://evil.example/model"
    assert any("trusted host" in issue for issue in validate_catalog(payload, trusted_sources=True))
    assert validate_catalog(payload) == []
    payload["models"][0]["source_url"] = "https://huggingface.co/org/repo"
    assert validate_catalog(payload, trusted_sources=True) == []


def test_source_url_and_list_element_types_validated(catalog: ModelCatalog) -> None:
    payload = _base_payload(catalog)
    payload["models"][0]["source_url"] = "javascript:alert(1)"
    payload["models"][1]["source_url"] = ""
    payload["models"][2]["highlights"] = ["ok", 42]
    payload["models"][3]["capabilities"] = [{"text": "object"}]
    issues = "\n".join(validate_catalog(payload))
    assert "source_url must be an http(s)" in issues
    assert "source_url must be a non-empty string" in issues
    assert "highlights must be a list of non-empty strings" in issues
    assert "capabilities must be a list of non-empty strings" in issues

    # local:// references are accepted for local-only bundles.
    local_payload = _base_payload(catalog)
    local_payload["models"][0]["source_url"] = "local://relayvsr-x2"
    assert validate_catalog(local_payload) == []
