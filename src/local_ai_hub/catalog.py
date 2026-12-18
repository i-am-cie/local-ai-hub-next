"""Model catalog loading, validation, querying and remote snapshot merging."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

CATEGORY_IDS = ("text", "image", "video", "audio", "upscale", "3d")
TIER_IDS = ("easy", "balanced", "hard", "extreme")
RUNTIME_IDS = ("ollama", "llama.cpp", "comfyui", "python")
SUPPORTED_SCHEMA_VERSION = 1
RELEASE_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
WORKFLOW_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]*$")
TRUSTED_SOURCE_HOSTS = ("huggingface.co", "github.com", "ollama.com")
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


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_string_list(value: Any, *, allow_empty: bool = True) -> bool:
    return (
        isinstance(value, list)
        and (allow_empty or bool(value))
        and all(isinstance(item, str) and item.strip() for item in value)
    )


def model_family(model: dict[str, Any]) -> str:
    """Logical model family used to dedupe local/downloadable catalog pairs."""

    family = model.get("family")
    if isinstance(family, str) and family.strip():
        return family.strip()
    return str(model.get("id") or "")


def _valid_iso_datetime(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _validate_deploy(label: str, runtime: Any, deploy: Any, issues: list[str]) -> None:
    if not isinstance(deploy, dict) or not deploy:
        issues.append(f"{label}: deploy must be a non-empty object")
        return
    if runtime not in RUNTIME_IDS:
        return
    key = {"llama.cpp": "llama_cpp"}.get(runtime, runtime)
    spec = deploy.get(key)
    if not isinstance(spec, dict) or not spec:
        issues.append(f"{label}: deploy.{key} must be a non-empty object for runtime '{runtime}'")
        return
    if runtime == "ollama":
        if not isinstance(spec.get("pull"), str) or not spec["pull"].strip():
            issues.append(f"{label}: deploy.ollama.pull must be a non-empty string")
        if "context_length" in spec and (
            isinstance(spec["context_length"], bool)
            or not isinstance(spec["context_length"], int)
            or spec["context_length"] <= 0
        ):
            issues.append(f"{label}: deploy.ollama.context_length must be a positive integer")
    elif runtime == "llama.cpp":
        args = spec.get("args")
        if args is not None and (
            not isinstance(args, list)
            or not all(isinstance(a, (str, int, float)) and not isinstance(a, bool) for a in args)
        ):
            issues.append(f"{label}: deploy.llama_cpp.args must be a list of strings/numbers")
        if not any(isinstance(spec.get(k), str) and spec[k].strip() for k in ("repo", "model")):
            issues.append(f"{label}: deploy.llama_cpp requires 'repo' or 'model'")
        for field in ("repo", "model", "file", "filename", "exe", "script", "mmproj"):
            if field in spec and spec[field] is not None and not _is_non_empty_str(spec[field]):
                issues.append(f"{label}: deploy.llama_cpp.{field} must be a non-empty string when provided")
    elif runtime == "comfyui":
        workflow = spec.get("workflow")
        if not isinstance(workflow, str) or not WORKFLOW_ID_RE.match(workflow):
            issues.append(f"{label}: deploy.comfyui.workflow must be a snake_case workflow id")
        if "note" in spec and spec["note"] is not None and not isinstance(spec["note"], str):
            issues.append(f"{label}: deploy.comfyui.note must be a string when provided")
        download = spec.get("download")
        if download is not None:
            if not isinstance(download, dict) or not _is_non_empty_str(download.get("repo")):
                issues.append(f"{label}: deploy.comfyui.download must be an object with a non-empty repo")
            else:
                for field in ("file", "dest"):
                    if field in download and download[field] is not None and not _is_non_empty_str(download[field]):
                        issues.append(
                            f"{label}: deploy.comfyui.download.{field} must be a non-empty string when provided"
                        )
    elif runtime == "python":
        if not _is_non_empty_str(spec.get("entry")):
            issues.append(f"{label}: deploy.python.entry must be a non-empty string")
        for field in ("repo",):
            if field in spec and spec[field] is not None and not _is_non_empty_str(spec[field]):
                issues.append(f"{label}: deploy.python.{field} must be a non-empty string when provided")
        download = spec.get("download")
        if download is not None:
            if isinstance(download, str):
                if not download.strip():
                    issues.append(f"{label}: deploy.python.download must not be empty")
            elif isinstance(download, dict):
                if not _is_non_empty_str(download.get("repo")):
                    issues.append(f"{label}: deploy.python.download.repo must be a non-empty string")
                if "file" in download and not isinstance(download["file"], str):
                    issues.append(f"{label}: deploy.python.download.file must be a string")
                if (
                    "include" in download
                    and download["include"] is not None
                    and not _is_string_list(download["include"])
                ):
                    issues.append(f"{label}: deploy.python.download.include must be a list of non-empty strings")
            else:
                issues.append(f"{label}: deploy.python.download must be a repo string or object")
    port = spec.get("port")
    if port is not None and (isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536):
        issues.append(f"{label}: deploy.{key}.port must be a valid port number")


def _trusted_source_host(host: str) -> bool:
    lowered = host.lower().rstrip(".")
    return any(lowered == domain or lowered.endswith(f".{domain}") for domain in TRUSTED_SOURCE_HOSTS)


def validate_catalog(data: Any, *, trusted_sources: bool = False) -> list[str]:
    """Return a list of human-readable validation issues (empty means valid).

    ``trusted_sources`` is enabled for remote Supabase snapshots: links shown
    to users must be HTTPS and live on a small allowlist of official model
    hosts, so a compromised catalog cannot steer users to arbitrary sites.
    """

    issues: list[str] = []
    if not isinstance(data, dict):
        return ["catalog root must be an object"]
    schema = data.get("schema_version")
    if schema != SUPPORTED_SCHEMA_VERSION:
        issues.append(f"unsupported schema_version: {schema!r}")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        issues.append("version must be a positive integer")
    if not _valid_iso_datetime(data.get("updated_at")):
        issues.append("updated_at must be a valid ISO datetime string")
    for field in ("name", "disclaimer"):
        if field in data and data[field] is not None and not isinstance(data[field], str):
            issues.append(f"{field} must be a string when provided")
    if "changelog" in data and data["changelog"] is not None and not _is_string_list(data["changelog"]):
        issues.append("changelog must be a list of non-empty strings")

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
        if not isinstance(cat, dict):
            issues.append(f"categories[{idx}] must be an object")
            continue
        cat_id = cat.get("id")
        cat_name = cat.get("name")
        if not isinstance(cat_id, str) or not cat_id.strip() or not isinstance(cat_name, str) or not cat_name.strip():
            issues.append(f"categories[{idx}] requires id and name")
            continue
        for field in ("name_en", "icon", "description"):
            if field in cat and cat[field] is not None and not isinstance(cat[field], str):
                issues.append(f"categories[{idx}].{field} must be a string when provided")
        if cat_id not in CATEGORY_IDS:
            issues.append(f"categories[{idx}]: unknown category id '{cat_id}'")
        if cat_id in category_ids:
            issues.append(f"duplicate category id: {cat_id}")
        category_ids.add(cat_id)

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
        for field in ("name", "vendor", "quant", "license", "description"):
            if field in model and model[field] is not None and not _is_non_empty_str(model[field]):
                issues.append(f"{label}: '{field}' must be a non-empty string")
        category = model.get("category")
        if not isinstance(category, str) or category not in category_ids:
            issues.append(f"{label}: unknown category '{category}'")
        if "tags" in model and model["tags"] is not None and not _is_string_list(model["tags"]):
            issues.append(f"{label}: tags must be a list of non-empty strings")
        if "badge" in model and model["badge"] is not None and not _is_non_empty_str(model["badge"]):
            issues.append(f"{label}: badge must be a non-empty string when provided")
        if "family" in model and model["family"] is not None and not _is_non_empty_str(model["family"]):
            issues.append(f"{label}: family must be a non-empty string when provided")
        for score_field in ("quality_score", "speed_score"):
            if score_field in model and _is_number(model.get(score_field)) and model[score_field] > 10:
                issues.append(f"{label}: '{score_field}' must be between 0 and 10")
        if (
            "requires_pagefile_gb" in model
            and model["requires_pagefile_gb"] is not None
            and (not _is_number(model["requires_pagefile_gb"]) or model["requires_pagefile_gb"] < 0)
        ):
            issues.append(f"{label}: 'requires_pagefile_gb' must be a non-negative number")
        release = model.get("release")
        if not isinstance(release, str) or not RELEASE_RE.match(release):
            issues.append(f"{label}: release must use YYYY-MM format")
        runtime = model.get("runtime")
        if runtime not in RUNTIME_IDS:
            issues.append(f"{label}: unknown runtime '{runtime}'")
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
        if "size_gb" in model and _is_number(model.get("size_gb")) and model["size_gb"] <= 0:
            issues.append(f"{label}: 'size_gb' must be greater than 0")
        if (
            not isinstance(model.get("capabilities"), list)
            or not model["capabilities"]
            or not all(isinstance(item, str) and item.strip() for item in model["capabilities"])
        ):
            issues.append(f"{label}: capabilities must be a list of non-empty strings")
        if not isinstance(model.get("highlights"), list) or not all(
            isinstance(item, str) and item.strip() for item in model["highlights"]
        ):
            issues.append(f"{label}: highlights must be a list of non-empty strings")
        source_url = model.get("source_url")
        if not isinstance(source_url, str) or not source_url.strip():
            issues.append(f"{label}: source_url must be a non-empty string")
        else:
            parsed = urlsplit(source_url.strip())
            valid_http = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
            valid_local = parsed.scheme == "local" and bool(source_url.strip()[len("local://") :])
            if not (valid_http or valid_local):
                issues.append(f"{label}: source_url must be an http(s):// URL or a local:// reference")
            elif trusted_sources and valid_http:
                host = parsed.hostname or ""
                if parsed.scheme != "https" or not _trusted_source_host(host):
                    issues.append(
                        f"{label}: remote source_url must use https:// on a trusted host "
                        f"({', '.join(TRUSTED_SOURCE_HOSTS)})"
                    )
        tier_tags = model.get("tier_tags")
        if not isinstance(tier_tags, list) or not tier_tags or not all(isinstance(tag, str) for tag in tier_tags):
            issues.append(f"{label}: tier_tags must be a non-empty list of strings")
        else:
            invalid_tags = [tag for tag in tier_tags if tag not in TIER_IDS]
            if invalid_tags:
                issues.append(f"{label}: unknown tier_tags {invalid_tags!r}")
            if len(set(tier_tags)) != len(tier_tags):
                issues.append(f"{label}: tier_tags must not contain duplicates")
        _validate_deploy(label, runtime, model.get("deploy"), issues)
        match = model.get("local_match")
        if match is not None:
            if not isinstance(match, dict):
                issues.append(f"{label}: local_match must be an object")
            else:
                patterns = match.get("patterns")
                if not isinstance(patterns, list) or not patterns:
                    issues.append(f"{label}: local_match.patterns must be a non-empty list")
                elif not all(isinstance(p, str) and p.strip() for p in patterns):
                    issues.append(f"{label}: local_match.patterns entries must be non-empty strings")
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
        # Always enforce remote-source trust here too, even if callers already
        # validated: this gives defence in depth for any future replacement path.
        issues = validate_catalog(data, trusted_sources=True)
        if issues:
            raise CatalogError("Remote catalog validation failed: " + "; ".join(issues[:10]))
        self._data = deepcopy(data)

    @property
    def data(self) -> dict[str, Any]:
        """Return a defensive copy so callers cannot mutate catalog internals."""

        return deepcopy(self._data)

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
                tags = model.get("tags")
                capabilities = model.get("capabilities")
                haystack = " ".join(
                    str(part)
                    for part in (
                        model.get("id"),
                        model.get("name"),
                        model.get("family"),
                        model.get("vendor"),
                        model.get("description"),
                        model.get("category"),
                        model.get("runtime"),
                        model.get("quant"),
                        " ".join(item for item in tags if isinstance(item, str)) if isinstance(tags, list) else "",
                        " ".join(item for item in capabilities if isinstance(item, str))
                        if isinstance(capabilities, list)
                        else "",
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
        local_only = sum(1 for model in models if model.get("local_match"))
        downloadable = len(models) - local_only
        families = {model_family(model) for model in models}
        return {
            "version": self.version,
            "updated_at": self.updated_at,
            "name": self._data.get("name"),
            "disclaimer": self._data.get("disclaimer"),
            "total": len(models),
            "downloadable": downloadable,
            "local_only": local_only,
            "families": len(families),
            "categories": len(self._data.get("categories", [])),
            "by_category": by_category,
            "by_runtime": by_runtime,
            "by_tier": by_tier,
            "changelog": deepcopy(self._data.get("changelog") or []),
        }
