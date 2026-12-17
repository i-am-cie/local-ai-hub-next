"""Model catalog loading, validation, querying and remote snapshot merging."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

CATEGORY_IDS = ("text", "image", "video", "audio", "upscale", "3d")
REQUIRED_MODEL_FIELDS = (
    "id",
    "name",
    "category",
    "vendor",
    "release",
    "quant",
    "size_gb",
    "min_vram_gb",
    "recommended_vram_gb",
    "min_ram_gb",
    "recommended_ram_gb",
    "min_disk_gb",
    "license",
    "runtime",
    "capabilities",
    "description",
    "highlights",
    "quality_score",
    "speed_score",
    "source_url",
    "tier_tags",
    "deploy",
)


class CatalogError(ValueError):
    """Raised when a catalog document is malformed or incompatible."""


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_catalog(data: Any) -> list[str]:
    """Return a list of human-readable validation issues (empty means valid)."""

    issues: list[str] = []
    if not isinstance(data, dict):
        return ["catalog root must be an object"]
    schema = data.get("schema_version")
    if schema not in (1, None):
        issues.append(f"unsupported schema_version: {schema!r}")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        issues.append("version must be a positive integer")
    if not isinstance(data.get("updated_at"), str) or not data["updated_at"].strip():
        issues.append("updated_at must be a non-empty ISO date string")

    categories = data.get("categories")
    models = data.get("models")
    if not isinstance(categories, list) or not categories:
        issues.append("categories must be a non-empty list")
        categories = []
    if not isinstance(models, list) or not models:
        issues.append("models must be a non-empty list")
        models = []

    category_ids: set[str] = set()
    for idx, cat in enumerate(categories):
        if not isinstance(cat, dict) or not cat.get("id") or not cat.get("name"):
            issues.append(f"categories[{idx}] requires id and name")
            continue
        if cat["id"] in category_ids:
            issues.append(f"duplicate category id: {cat['id']}")
        category_ids.add(cat["id"])

    seen: set[str] = set()
    for idx, model in enumerate(models):
        if not isinstance(model, dict):
            issues.append(f"models[{idx}] must be an object")
            continue
        mid = model.get("id")
        label = mid if isinstance(mid, str) and mid else f"models[{idx}]"
        if not isinstance(mid, str) or not mid.strip():
            issues.append(f"{label}: missing id")
        elif mid in seen:
            issues.append(f"{label}: duplicate id")
        else:
            seen.add(mid)
        for field in REQUIRED_MODEL_FIELDS:
            if field not in model or model[field] is None:
                issues.append(f"{label}: missing field '{field}'")
        if model.get("category") not in category_ids:
            issues.append(f"{label}: unknown category '{model.get('category')}'")
        for field in (
            "size_gb",
            "min_vram_gb",
            "recommended_vram_gb",
            "min_ram_gb",
            "recommended_ram_gb",
            "min_disk_gb",
            "quality_score",
            "speed_score",
        ):
            if field in model and (not _is_number(model[field]) or model[field] < 0):
                issues.append(f"{label}: '{field}' must be a non-negative number")
        if not isinstance(model.get("capabilities"), list):
            issues.append(f"{label}: capabilities must be a list")
        if not isinstance(model.get("highlights"), list):
            issues.append(f"{label}: highlights must be a list")
        if not isinstance(model.get("tier_tags"), list) or not model.get("tier_tags"):
            issues.append(f"{label}: tier_tags must be a non-empty list")
        if not isinstance(model.get("deploy"), dict) or not model.get("deploy"):
            issues.append(f"{label}: deploy must be a non-empty object")
        match = model.get("local_match")
        if match is not None:
            if not isinstance(match, dict) or not isinstance(match.get("patterns"), list):
                issues.append(f"{label}: local_match.patterns must be a list")
    return issues


def _model_brief(model: dict[str, Any]) -> dict[str, Any]:
    return deepcopy(model)


class ModelCatalog:
    """In-memory, validated view of a catalog snapshot."""

    def __init__(self, catalog_file: Path | str):
        self.catalog_file = Path(catalog_file)
        self._data: dict[str, Any] = {}
        self.reload()

    def reload(self) -> None:
        if not self.catalog_file.exists():
            raise CatalogError(f"Catalog file not found: {self.catalog_file}")
        try:
            data = json.loads(self.catalog_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CatalogError(f"Catalog JSON is invalid: {exc}") from exc
        issues = validate_catalog(data)
        if issues:
            raise CatalogError("Catalog validation failed: " + "; ".join(issues[:10]))
        self._data = data

    def replace(self, data: dict[str, Any]) -> None:
        issues = validate_catalog(data)
        if issues:
            raise CatalogError("Remote catalog validation failed: " + "; ".join(issues[:10]))
        self._data = deepcopy(data)

    @property
    def data(self) -> dict[str, Any]:
        return self._data

    @property
    def version(self) -> int:
        return int(self._data.get("version") or 0)

    @property
    def updated_at(self) -> str:
        return str(self._data.get("updated_at") or "")

    def categories(self) -> list[dict[str, Any]]:
        return deepcopy(self._data.get("categories", []))

    def models(
        self,
        category: str | None = None,
        query: str | None = None,
        runtime: str | None = None,
        tier: str | None = None,
    ) -> list[dict[str, Any]]:
        items = self._data.get("models", [])
        if category:
            items = [m for m in items if m.get("category") == category]
        if runtime:
            items = [m for m in items if m.get("runtime") == runtime]
        if tier:
            items = [m for m in items if tier in (m.get("tier_tags") or [])]
        if query and query.strip():
            tokens = query.lower().split()

            def matches(model: dict[str, Any]) -> bool:
                haystack = " ".join(
                    str(part)
                    for part in (
                        model.get("id"),
                        model.get("name"),
                        model.get("vendor"),
                        model.get("description"),
                        model.get("category"),
                        model.get("runtime"),
                        model.get("quant"),
                        " ".join(model.get("tags") or []),
                        " ".join(model.get("capabilities") or []),
                    )
                ).lower()
                return all(token in haystack for token in tokens)

            items = [m for m in items if matches(m)]

        return [_model_brief(m) for m in items]

    def get(self, model_id: str) -> dict[str, Any] | None:
        for model in self._data.get("models", []):
            if model.get("id") == model_id:
                return _model_brief(model)
        return None

    def require(self, model_id: str) -> dict[str, Any]:
        model = self.get(model_id)
        if model is None:
            raise KeyError(f"Unknown model id: {model_id}")
        return model

    def stats(self) -> dict[str, Any]:
        models = self._data.get("models", [])
        by_category: dict[str, int] = {}
        by_runtime: dict[str, int] = {}
        by_tier: dict[str, int] = {}
        for model in models:
            by_category[model.get("category", "?")] = by_category.get(model.get("category", "?"), 0) + 1
            by_runtime[model.get("runtime", "?")] = by_runtime.get(model.get("runtime", "?"), 0) + 1
            for tier in model.get("tier_tags") or []:
                by_tier[tier] = by_tier.get(tier, 0) + 1
        return {
            "version": self.version,
            "updated_at": self.updated_at,
            "name": self._data.get("name"),
            "disclaimer": self._data.get("disclaimer"),
            "total": len(models),
            "categories": len(self._data.get("categories", [])),
            "by_category": by_category,
            "by_runtime": by_runtime,
            "by_tier": by_tier,
            "changelog": deepcopy(self._data.get("changelog") or []),
        }