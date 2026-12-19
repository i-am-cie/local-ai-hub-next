"""Model catalog: loads and validates ``app/data/model_catalog.json``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SOURCE_TYPES = ("official", "community")

REQUIRED_MODEL_FIELDS = (
    "id",
    "name",
    "category",
    "vendor",
    "params_b",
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
    "quality_score",
    "speed_score",
    "source_url",
    "deploy",
    "workbench",
)


class CatalogError(ValueError):
    """Raised when the catalog file is malformed."""


class ModelCatalog:
    def __init__(self, catalog_file: Path | str):
        self.catalog_file = Path(catalog_file)
        self._data: dict[str, Any] = {}
        self.reload()

    # ------------------------------------------------------------------ load
    def reload(self) -> None:
        if not self.catalog_file.exists():
            raise CatalogError(f"Catalog file not found: {self.catalog_file}")
        try:
            data = json.loads(self.catalog_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CatalogError(f"Catalog JSON is invalid: {exc}") from exc
        issues = self.validate(data)
        if issues:
            raise CatalogError("Catalog validation failed: " + "; ".join(issues[:10]))
        self._data = data

    @staticmethod
    def validate(data: dict[str, Any]) -> list[str]:
        issues: list[str] = []
        if not isinstance(data, dict):
            return ["catalog root must be an object"]
        categories = data.get("categories")
        models = data.get("models")
        if not isinstance(categories, list) or not categories:
            issues.append("categories must be a non-empty list")
            categories = []
        if not isinstance(models, list) or not models:
            issues.append("models must be a non-empty list")
            models = []
        category_ids = {c.get("id") for c in categories if isinstance(c, dict)}
        seen: set[str] = set()
        for idx, model in enumerate(models):
            if not isinstance(model, dict):
                issues.append(f"models[{idx}] must be an object")
                continue
            mid = model.get("id")
            label = mid or f"models[{idx}]"
            for field in REQUIRED_MODEL_FIELDS:
                if field not in model:
                    issues.append(f"{label}: missing field '{field}'")
            if mid in seen:
                issues.append(f"{label}: duplicate id")
            seen.add(mid)
            if model.get("category") not in category_ids:
                issues.append(f"{label}: unknown category '{model.get('category')}'")
            source_type = model.get("source_type")
            if source_type is not None and source_type not in SOURCE_TYPES:
                issues.append(f"{label}: unknown source_type '{source_type}'")
            links = model.get("community_links")
            if links is not None:
                if not isinstance(links, list):
                    issues.append(f"{label}: community_links must be a list")
                else:
                    for idx, link in enumerate(links):
                        if not isinstance(link, dict):
                            issues.append(f"{label}: community_links[{idx}] must be an object")
                            continue
                        for key in ("platform", "label", "url"):
                            if not str(link.get(key) or "").strip():
                                issues.append(f"{label}: community_links[{idx}] missing '{key}'")
                        if not str(link.get("url") or "").startswith(("https://", "http://")):
                            issues.append(f"{label}: community_links[{idx}] url must be http(s)")
            runtime = model.get("runtime")
            deploy = model.get("deploy") or {}
            if runtime and runtime not in deploy:
                issues.append(f"{label}: deploy spec missing runtime '{runtime}'")
            if runtime == "ollama":
                spec = deploy.get("ollama") or {}
                if not spec.get("pull"):
                    issues.append(f"{label}: ollama deploy requires 'pull'")
            elif runtime == "comfyui":
                spec = deploy.get("comfyui") or {}
                files = spec.get("files") or []
                if not files or not all(isinstance(f, dict) and f.get("url") and f.get("target") for f in files):
                    issues.append(f"{label}: comfyui deploy requires files with url/target")
                if not spec.get("workflow"):
                    issues.append(f"{label}: comfyui deploy requires workflow template name")
            elif runtime == "python":
                spec = deploy.get("python") or {}
                if not spec.get("repo") or not spec.get("entry"):
                    issues.append(f"{label}: python deploy requires repo and entry")
        platforms = data.get("community_platforms")
        if platforms is not None:
            if not isinstance(platforms, list):
                issues.append("community_platforms must be a list")
            else:
                seen_platforms: set[str] = set()
                for idx, item in enumerate(platforms):
                    if not isinstance(item, dict):
                        issues.append(f"community_platforms[{idx}] must be an object")
                        continue
                    pid = str(item.get("id") or "")
                    if not pid:
                        issues.append(f"community_platforms[{idx}]: missing 'id'")
                    elif pid in seen_platforms:
                        issues.append(f"community_platforms[{idx}]: duplicate id '{pid}'")
                    seen_platforms.add(pid)
                    for key in ("name", "region", "kind", "url", "tagline", "best_for"):
                        if not str(item.get(key) or "").strip():
                            issues.append(f"community_platforms[{idx}] missing '{key}'")
                    if not str(item.get("url") or "").startswith(("https://", "http://")):
                        issues.append(f"community_platforms[{idx}] url must be http(s)")
                    strengths = item.get("strengths")
                    if not isinstance(strengths, list) or not strengths:
                        issues.append(f"community_platforms[{idx}] strengths must be a non-empty list")
        return issues

    # --------------------------------------------------------------- queries
    @property
    def data(self) -> dict[str, Any]:
        return self._data

    def categories(self) -> list[dict[str, Any]]:
        return [dict(c) for c in self._data.get("categories", [])]

    def community_platforms(self) -> list[dict[str, Any]]:
        """Verified AI community / mirror directory entries shown in-app."""

        platforms = self._data.get("community_platforms") or []
        return [dict(item) for item in platforms if isinstance(item, dict)]

    def source_types(self) -> list[dict[str, Any]]:
        """Model source options (official models vs community uncensored variants)."""

        configured = self._data.get("source_types")
        if isinstance(configured, list) and configured:
            return [dict(item) for item in configured if isinstance(item, dict)]
        return [
            {"id": "official", "name": "官方模型"},
            {"id": "community", "name": "社区无审查模型"},
        ]

    @staticmethod
    def model_source(model: dict[str, Any]) -> str:
        """Return ``official`` or ``community``; legacy entries default to official."""

        raw = str(model.get("source_type") or "").strip().lower()
        if raw in SOURCE_TYPES:
            return raw
        return "community" if model.get("uncensored") else "official"

    def models(
        self,
        category: str | None = None,
        query: str | None = None,
        runtime: str | None = None,
        source_type: str | None = None,
    ) -> list[dict[str, Any]]:
        items = self._data.get("models", [])
        if category:
            items = [m for m in items if m.get("category") == category]
        if runtime:
            items = [m for m in items if m.get("runtime") == runtime]
        if source_type:
            source = str(source_type).strip().lower()
            items = [m for m in items if self.model_source(m) == source]
        if query:
            q = query.strip().lower()
            if q:
                def _match(m: dict[str, Any]) -> bool:
                    haystack = " ".join(
                        str(x)
                        for x in [
                            m.get("id"),
                            m.get("name"),
                            m.get("vendor"),
                            m.get("description"),
                            " ".join(m.get("tags") or []),
                            " ".join(m.get("capabilities") or []),
                            m.get("category"),
                            m.get("source_type"),
                            "社区无审查" if self.model_source(m) == "community" else "官方模型",
                            " ".join(
                                f"{link.get('label', '')} {link.get('platform', '')} {link.get('note', '')}"
                                for link in (m.get("community_links") or [])
                                if isinstance(link, dict)
                            ),
                        ]
                    ).lower()
                    return all(token in haystack for token in q.split())

                items = [m for m in items if _match(m)]
        return [dict(m) for m in items]

    def get(self, model_id: str) -> dict[str, Any] | None:
        for m in self._data.get("models", []):
            if m.get("id") == model_id:
                return dict(m)
        return None

    def require(self, model_id: str) -> dict[str, Any]:
        model = self.get(model_id)
        if not model:
            raise KeyError(f"Unknown model id: {model_id}")
        return model

    def stats(self) -> dict[str, Any]:
        models = self._data.get("models", [])
        by_category: dict[str, int] = {}
        by_runtime: dict[str, int] = {}
        by_source: dict[str, int] = {}
        for m in models:
            by_category[m.get("category", "?")] = by_category.get(m.get("category", "?"), 0) + 1
            by_runtime[m.get("runtime", "?")] = by_runtime.get(m.get("runtime", "?"), 0) + 1
            source = self.model_source(m)
            by_source[source] = by_source.get(source, 0) + 1
        return {
            "total": len(models),
            "categories": len(self._data.get("categories", [])),
            "by_category": by_category,
            "by_runtime": by_runtime,
            "by_source": by_source,
            "updated_at": self._data.get("updated_at"),
        }

    def public_model(self, model: dict[str, Any]) -> dict[str, Any]:
        """Return a model entry safe for API responses (drops internal-only noise)."""

        return dict(model)