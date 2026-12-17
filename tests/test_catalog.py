"""Catalog loading, validation and remote snapshot replacement."""

from __future__ import annotations

import copy

import pytest

from local_ai_hub.catalog import CatalogError, ModelCatalog, validate_catalog


def _base_payload(catalog: ModelCatalog) -> dict:
    return copy.deepcopy(catalog.data)


def test_builtin_catalog_is_valid(catalog: ModelCatalog) -> None:
    assert catalog.version >= 1
    assert catalog.updated_at
    models = catalog.models()
    assert len(models) == 25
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


def test_stats_shape(catalog: ModelCatalog) -> None:
    stats = catalog.stats()
    assert stats["total"] == 25
    assert stats["by_category"]
    assert stats["by_runtime"]
    assert stats["by_tier"]
    assert stats["version"] == catalog.version
