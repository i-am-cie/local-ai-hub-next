"""Runtime loader for the bundled model knowledge and hardware profile databases.

The JSON files under ``local_ai_hub/data`` are the single source of truth for
model characteristics, evidence, runtime status and hardware profile rules.
This module keeps research-only entries clearly separated from models that
have a real deploy/test adapter, and provides local-overlay import hooks so
benchmarks, community statistics, model updates and new hardware profiles can
evolve the database without replacing the bundled snapshot.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent / "data"
PROFILE_FILENAME = "model_profiles.json"
HARDWARE_FILENAME = "hardware_profiles.json"
OVERLAY_FILENAME = "model_profile_overlay.json"
SCHEMA_VERSION = 1
CATEGORIES = ("text", "image", "video", "audio", "upscale", "3d")
RUNTIME_STATUSES = ("supported", "research", "unsupported")

REQUIRED_PROFILE_FIELDS = (
    "id",
    "name",
    "category",
    "vendor",
    "release",
    "license",
    "source_url",
    "description",
    "lifecycle_status",
    "runtime_status",
    "generation_characteristics",
    "resources",
    "recipes",
    "evidence",
    "alternatives",
    "not_recommended_when",
)
REQUIRED_GENERATION_FIELDS = (
    "strengths",
    "suitable_scenarios",
    "weaknesses",
    "recommended_tasks",
    "prompt_tips",
    "highlight",
)
REQUIRED_RESOURCE_FIELDS = (
    "min_vram_gb",
    "recommended_vram_gb",
    "min_ram_gb",
    "recommended_ram_gb",
    "min_disk_gb",
    "runtime",
    "weights",
)


class ProfileValidationError(ValueError):
    """Raised when a profile/overlay/import payload fails validation."""


def _canonical_profiles_bytes(doc: Mapping[str, Any]) -> bytes:
    profiles = doc.get("profiles")
    if not isinstance(profiles, list):
        return b""
    return json.dumps(
        {
            "schema_version": doc.get("schema_version"),
            "version": doc.get("version"),
            "profiles": profiles,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def compute_content_sha256(doc: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical_profiles_bytes(doc)).hexdigest()


def _non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _non_empty_list(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(_non_empty_str(x) for x in value)


def _num(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and float(value) >= 0


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict)):
        return not value
    return False


def validate_profile(profile: Any) -> list[str]:
    issues: list[str] = []
    if not isinstance(profile, dict):
        return ["profile must be an object"]
    mid = str(profile.get("id") or "<unknown>")
    for key in REQUIRED_PROFILE_FIELDS:
        if key not in profile or _is_blank(profile.get(key)):
            issues.append(f"{mid}: missing/empty required field {key}")
    if profile.get("category") not in CATEGORIES:
        issues.append(f"{mid}: invalid category {profile.get('category')!r}")
    if profile.get("runtime_status") not in RUNTIME_STATUSES:
        issues.append(f"{mid}: invalid runtime_status {profile.get('runtime_status')!r}")
    if profile.get("runtime_status") == "supported":
        if profile.get("lifecycle_status") != "active":
            issues.append(f"{mid}: retired profile cannot be runtime_status=supported")
        if not (profile.get("in_core_catalog") or profile.get("in_lifecycle_catalog")):
            issues.append(f"{mid}: supported profile must be present in a catalog")
        if not _non_empty_str(profile.get("runtime_adapter")):
            issues.append(f"{mid}: supported profile missing runtime_adapter")
    elif profile.get("runtime_status") == "research" and (
        profile.get("in_core_catalog") or profile.get("in_lifecycle_catalog")
    ):
        issues.append(f"{mid}: catalog model marked research")
    gc = profile.get("generation_characteristics")
    if not isinstance(gc, dict):
        issues.append(f"{mid}: generation_characteristics must be an object")
    else:
        for key in REQUIRED_GENERATION_FIELDS:
            val = gc.get(key)
            if key in {"strengths", "suitable_scenarios", "weaknesses", "recommended_tasks", "prompt_tips"}:
                if not _non_empty_list(val):
                    issues.append(f"{mid}: generation_characteristics.{key} must be a non-empty string list")
            elif not _non_empty_str(val):
                issues.append(f"{mid}: generation_characteristics.{key} must be a non-empty string")
    res = profile.get("resources")
    if not isinstance(res, dict):
        issues.append(f"{mid}: resources must be an object")
    else:
        for key in REQUIRED_RESOURCE_FIELDS:
            if key not in res or _is_blank(res.get(key)):
                issues.append(f"{mid}: resources.{key} is required")
        for key in ("min_vram_gb", "recommended_vram_gb", "min_ram_gb", "recommended_ram_gb", "min_disk_gb"):
            if key in res and not _num(res.get(key)):
                issues.append(f"{mid}: resources.{key} must be a non-negative number")
        weights = res.get("weights")
        if (
            not isinstance(weights, dict)
            or _is_blank(weights.get("total_gb"))
            or _is_blank(weights.get("quantization"))
        ):
            issues.append(f"{mid}: resources.weights requires total_gb/quantization")
        elif not isinstance(weights.get("components"), list) or not weights.get("components"):
            issues.append(f"{mid}: resources.weights.components must be a non-empty list")
    if not isinstance(profile.get("recipes"), list) or not profile.get("recipes"):
        issues.append(f"{mid}: recipes must be a non-empty list")
    evidence = profile.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        issues.append(f"{mid}: evidence must be a non-empty list")
    else:
        for idx, item in enumerate(evidence):
            if not isinstance(item, dict):
                issues.append(f"{mid}: evidence[{idx}] must be an object")
                continue
            for key in ("source_type", "source", "confidence"):
                if not _non_empty_str(item.get(key)):
                    issues.append(f"{mid}: evidence[{idx}].{key} is required")
    if not isinstance(profile.get("alternatives"), list):
        issues.append(f"{mid}: alternatives must be a list")
    if not isinstance(profile.get("not_recommended_when"), list) or not profile.get("not_recommended_when"):
        issues.append(f"{mid}: not_recommended_when must be a non-empty list")
    return issues


def validate_profile_document(doc: Any, catalog_models: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    issues: list[str] = []
    if not isinstance(doc, dict):
        return {
            "ok": False,
            "issues": ["document is not an object"],
            "missing_catalog_profiles": [],
            "empty_fields": [],
        }
    if doc.get("schema_version") != SCHEMA_VERSION:
        issues.append(f"unsupported schema_version: {doc.get('schema_version')!r}")
    if not isinstance(doc.get("version"), int) or int(doc.get("version") or 0) <= 0:
        issues.append("version must be a positive integer")
    profiles = doc.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        return {
            "ok": False,
            "issues": issues + ["profiles must be a non-empty list"],
            "missing_catalog_profiles": [],
            "empty_fields": [],
        }
    if doc.get("profile_count") != len(profiles):
        issues.append(f"profile_count {doc.get('profile_count')!r} != {len(profiles)}")
    expected_sha = compute_content_sha256(doc)
    if str(doc.get("content_sha256") or "") != expected_sha:
        issues.append("content_sha256 mismatch")
    seen: set[str] = set()
    names: set[str] = set()
    empty_fields: list[str] = []
    by_alias: dict[str, str] = {}
    for profile in profiles:
        if isinstance(profile, dict) and profile.get("id"):
            seen.add(str(profile.get("id")))
    for profile in profiles:
        if not isinstance(profile, dict):
            issues.append("profile entry must be an object")
            continue
        mid = str(profile.get("id") or "")
        if mid in names:
            issues.append(f"duplicate profile id: {mid}")
        name = str(profile.get("name") or "").strip()
        if name in names:
            issues.append(f"duplicate profile name: {name}")
        names.add(name)
        for alias in [mid, *(profile.get("aliases") or [])]:
            if isinstance(alias, str) and alias:
                if alias in seen and alias != mid:
                    # An alias that collides with a first-class profile id never
                    # overrides that profile; exact ids always resolve first.
                    continue
                if alias in by_alias and by_alias[alias] != mid:
                    issues.append(f"duplicate alias {alias}: {by_alias[alias]} vs {mid}")
                by_alias[alias] = mid
        p_issues = validate_profile(profile)
        issues.extend(p_issues)
        if p_issues:
            empty_fields.append(mid)
    missing_catalog: list[str] = []
    if catalog_models is not None:
        for model in catalog_models:
            mid = str(model.get("id") or "")
            if mid and mid not in by_alias and mid not in seen:
                missing_catalog.append(mid)
        for mid in missing_catalog:
            issues.append(f"catalog model missing profile: {mid}")
    return {
        "ok": not issues,
        "issues": issues,
        "missing_catalog_profiles": missing_catalog,
        "empty_fields": empty_fields,
        "profile_count": len(profiles),
        "content_sha256": expected_sha,
        "categories": {
            c: sum(1 for p in profiles if isinstance(p, dict) and p.get("category") == c) for c in CATEGORIES
        },
        "runtime_status": {
            s: sum(1 for p in profiles if isinstance(p, dict) and p.get("runtime_status") == s)
            for s in RUNTIME_STATUSES
        },
    }


def _parse_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ProfileValidationError(f"{path.name} must contain a JSON object")
    return data


@dataclass(frozen=True)
class ProfileStore:
    document: dict[str, Any]
    profiles: dict[str, dict[str, Any]]
    aliases: dict[str, str]
    path: Path
    mtime_ns: int

    @property
    def version(self) -> int:
        return int(self.document.get("version") or 0)

    @property
    def content_sha256(self) -> str:
        return str(self.document.get("content_sha256") or "")

    @property
    def schema_version(self) -> int:
        return int(self.document.get("schema_version") or 0)

    def resolve_id(self, model_id: Any) -> str:
        key = str(model_id or "")
        return self.aliases.get(key, key)

    def profile_for(self, model_id: Any) -> dict[str, Any] | None:
        return self.profiles.get(self.resolve_id(model_id))


_CACHE: dict[tuple[str, int, str, int, str], ProfileStore] = {}
_HW_CACHE: dict[tuple[str, int, str, int], dict[str, Any]] = {}


def profile_path() -> Path:
    env = os.environ.get("LAH_MODEL_PROFILES_FILE", "").strip()
    return Path(env) if env else DATA_DIR / PROFILE_FILENAME


def hardware_profile_path() -> Path:
    env = os.environ.get("LAH_HARDWARE_PROFILES_FILE", "").strip()
    return Path(env) if env else DATA_DIR / HARDWARE_FILENAME


def data_dir_from_paths(paths: Any | None = None) -> Path | None:
    if paths is not None and getattr(paths, "data_dir", None):
        return Path(paths.data_dir)
    env = os.environ.get("LAH_DATA_DIR", "").strip()
    if env:
        return Path(env)
    return None


def _overlay_file(data_dir: Path | None) -> Path | None:
    return (data_dir / OVERLAY_FILENAME) if data_dir is not None else None


def load_local_overlay(data_dir: Path | str | None = None) -> dict[str, Any]:
    directory = Path(data_dir) if data_dir is not None else data_dir_from_paths()
    path = _overlay_file(directory)
    if path is None or not path.is_file():
        return {"schema_version": 1, "profiles": {}, "hardware_profiles": [], "user_measurements": []}
    try:
        raw = _parse_json(path)
    except (OSError, json.JSONDecodeError, ProfileValidationError):
        return {"schema_version": 1, "profiles": {}, "hardware_profiles": [], "user_measurements": []}
    cleaned = validate_overlay(raw)
    return {**cleaned, "_path": str(path)}


def load_profile_store(
    *,
    path: Path | str | None = None,
    data_dir: Path | str | None = None,
    refresh: bool = False,
    merge_overlay: bool = True,
) -> ProfileStore:
    target = Path(path) if path is not None else profile_path()
    try:
        stat = target.stat()
    except OSError as exc:
        raise ProfileValidationError(f"model profile file not found: {target}") from exc
    overlay = _overlay_file(Path(data_dir) if data_dir is not None else data_dir_from_paths())
    overlay_mtime = 0
    overlay_key = ""
    if overlay is not None and overlay.is_file():
        with contextlib.suppress(OSError):
            overlay_stat = overlay.stat()
        if overlay.is_file():
            overlay_mtime = overlay_stat.st_mtime_ns
            overlay_key = str(overlay)
    key = (str(target), stat.st_mtime_ns, overlay_key, overlay_mtime, str(merge_overlay))
    cached = _CACHE.get(key)
    if cached is not None and not refresh:
        return cached
    doc = _parse_json(target)
    catalog_models: list[dict[str, Any]] = []
    for rel in ("data/model_catalog.json", "lifecycle/data/model_catalog.json"):
        cat = target.parents[2] / rel
        if not cat.is_file():
            cat = DATA_DIR.parent / rel
        if cat.is_file():
            with contextlib.suppress(OSError, json.JSONDecodeError):
                catalog_models.extend(_parse_json(cat).get("models") or [])
    validation = validate_profile_document(doc, catalog_models if catalog_models else None)
    if not validation["ok"]:
        raise ProfileValidationError("model profile validation failed: " + "; ".join(validation["issues"][:8]))
    profiles_raw = [dict(p) for p in doc.get("profiles") or []]
    if merge_overlay:
        overlay_doc = load_local_overlay(Path(data_dir) if data_dir is not None else data_dir_from_paths())
        overlay_profiles = overlay_doc.get("profiles") or {}
        measurements = overlay_doc.get("user_measurements") or []
        measured_ids = {str(row.get("model_id") or "") for row in measurements if isinstance(row, dict)}
        for idx, profile in enumerate(profiles_raw):
            mid = str(profile.get("id") or "")
            entry = overlay_profiles.get(mid)
            if entry is None and mid not in measured_ids:
                continue
            profiles_raw[idx] = _merge_overlay_into_profile(profile, entry or {}, measurements)
    store_doc = dict(doc)
    store_doc["profiles"] = profiles_raw
    profiles = {str(p.get("id")): p for p in profiles_raw if isinstance(p, dict) and p.get("id")}
    aliases: dict[str, str] = {pid: pid for pid in profiles}
    for pid, profile in profiles.items():
        for alias in profile.get("aliases") or []:
            if isinstance(alias, str) and alias and alias not in profiles:
                aliases.setdefault(alias, pid)
    store = ProfileStore(
        document=store_doc,
        profiles=profiles,
        aliases=aliases,
        path=target,
        mtime_ns=stat.st_mtime_ns + overlay_mtime,
    )
    _CACHE[key] = store
    return store


def load_hardware_profiles(*, path: Path | str | None = None, refresh: bool = False) -> dict[str, Any]:
    target = Path(path) if path is not None else hardware_profile_path()
    try:
        stat = target.stat()
    except OSError as exc:
        raise ProfileValidationError(f"hardware profile file not found: {target}") from exc
    key = (str(target), stat.st_mtime_ns, "hw", 0)
    cached = _HW_CACHE.get(key)
    if cached is not None and not refresh:
        return cached
    doc = _parse_json(target)
    if doc.get("schema_version") != SCHEMA_VERSION:
        raise ProfileValidationError("hardware profiles schema_version mismatch")
    rules = doc.get("rules")
    if not isinstance(rules, dict):
        raise ProfileValidationError("hardware profiles rules missing")
    overlay_hw = load_local_overlay().get("hardware_profiles") or []
    if overlay_hw:
        doc = dict(doc)
        doc["overlay_hardware_profiles"] = list(overlay_hw)
    _HW_CACHE[key] = doc
    return doc


def hardware_profile_rule(key: str, default: Any = None) -> Any:
    try:
        return (load_hardware_profiles().get("rules") or {}).get(key, default)
    except ProfileValidationError:
        return default


def validate_overlay(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ProfileValidationError("overlay must be a JSON object")
    if raw.get("schema_version", 1) != 1:
        raise ProfileValidationError("overlay schema_version must be 1")
    profiles_raw = raw.get("profiles") or {}
    if not isinstance(profiles_raw, dict):
        raise ProfileValidationError("overlay.profiles must be an object keyed by model id")
    profiles: dict[str, dict[str, Any]] = {}
    store = load_profile_store(merge_overlay=False)
    for mid, entry in profiles_raw.items():
        key = str(mid)
        if key not in store.profiles:
            raise ProfileValidationError(f"overlay profile id not found: {key}")
        if not isinstance(entry, dict):
            raise ProfileValidationError(f"overlay profile {key} must be an object")
        allowed = {"evidence", "recipes", "generation_characteristics", "notes", "updated_at", "source"}
        extra = set(entry) - allowed
        if extra:
            raise ProfileValidationError(f"overlay profile {key} has disallowed fields: {sorted(extra)}")
        cleaned: dict[str, Any] = {}
        if "evidence" in entry:
            ev = entry["evidence"]
            if not isinstance(ev, list) or not all(isinstance(x, dict) for x in ev):
                raise ProfileValidationError(f"overlay profile {key}.evidence must be a list of objects")
            for item in ev:
                for field in ("source_type", "source", "confidence"):
                    if not _non_empty_str(item.get(field)):
                        raise ProfileValidationError(f"overlay profile {key}.evidence missing {field}")
            cleaned["evidence"] = [dict(x) for x in ev]
        if "recipes" in entry:
            if not isinstance(entry["recipes"], list) or not all(isinstance(x, dict) for x in entry["recipes"]):
                raise ProfileValidationError(f"overlay profile {key}.recipes must be a list of objects")
            cleaned["recipes"] = [dict(x) for x in entry["recipes"]]
        if "generation_characteristics" in entry:
            gc = entry["generation_characteristics"]
            if not isinstance(gc, dict):
                raise ProfileValidationError(f"overlay profile {key}.generation_characteristics must be an object")
            for field, value in gc.items():
                if field in {"strengths", "suitable_scenarios", "weaknesses", "recommended_tasks", "prompt_tips"}:
                    if not _non_empty_list(value):
                        raise ProfileValidationError(
                            f"overlay profile {key}.generation_characteristics.{field} invalid"
                        )
                elif not _non_empty_str(value):
                    raise ProfileValidationError(f"overlay profile {key}.generation_characteristics.{field} invalid")
            cleaned["generation_characteristics"] = dict(gc)
        for field in ("notes", "updated_at", "source"):
            if field in entry:
                if not isinstance(entry[field], str):
                    raise ProfileValidationError(f"overlay profile {key}.{field} must be a string")
                cleaned[field] = entry[field]
        profiles[key] = cleaned
    rows = raw.get("user_measurements") or []
    if not isinstance(rows, list):
        raise ProfileValidationError("overlay.user_measurements must be a list")
    cleaned_rows = [validate_user_measurement(row) for row in rows]
    hw_rows = raw.get("hardware_profiles") or []
    if not isinstance(hw_rows, list):
        raise ProfileValidationError("overlay.hardware_profiles must be a list")
    cleaned_hw = [validate_hardware_profile_update(row) for row in hw_rows]
    return {
        "schema_version": 1,
        "profiles": profiles,
        "hardware_profiles": cleaned_hw,
        "user_measurements": cleaned_rows,
    }


def _merge_overlay_into_profile(
    profile: dict[str, Any], entry: Mapping[str, Any], user_measurements: list[dict[str, Any]]
) -> dict[str, Any]:
    merged = dict(profile)
    if isinstance(entry.get("recipes"), list):
        existing = [r for r in (merged.get("recipes") or []) if isinstance(r, dict)]
        ids = {str(r.get("id") or "") for r in existing}
        for recipe in entry["recipes"]:
            if str(recipe.get("id") or "") not in ids:
                existing.append(dict(recipe))
        merged["recipes"] = existing
    if isinstance(entry.get("evidence"), list):
        existing_ev = [e for e in (merged.get("evidence") or []) if isinstance(e, dict)]
        merged["evidence"] = existing_ev + [dict(e) for e in entry["evidence"]]
    if isinstance(entry.get("generation_characteristics"), dict):
        gc = dict(merged.get("generation_characteristics") or {})
        gc.update(entry["generation_characteristics"])
        merged["generation_characteristics"] = gc
    mid = str(profile.get("id") or "")
    for row in user_measurements:
        if str(row.get("model_id") or "") != mid:
            continue
        ev = {
            "source_type": "user_upload",
            "source": str(row.get("source") or "local_user_import"),
            "measured_at": str(row.get("measured_at") or ""),
            "confidence": str(row.get("confidence") or "low"),
            "hardware": dict(row.get("hardware") or {}),
            "metrics": dict(row.get("metrics") or {}),
            "quality_verdict": str(row.get("note") or "用户导入实测（低权重证据）"),
        }
        merged.setdefault("evidence", []).append(ev)
    return merged


def validate_user_measurement(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ProfileValidationError("user measurement must be an object")
    allowed = {
        "model_id",
        "hardware",
        "metrics",
        "measured_at",
        "confidence",
        "source",
        "note",
        "recipe",
    }
    extra = set(raw) - allowed
    if extra:
        raise ProfileValidationError(f"user measurement has disallowed fields: {sorted(extra)}")
    mid = str(raw.get("model_id") or "").strip()
    if not mid:
        raise ProfileValidationError("user measurement requires model_id")
    hw = raw.get("hardware")
    if not isinstance(hw, dict):
        raise ProfileValidationError("user measurement requires hardware object")
    hw_allowed = {"gpu", "vram_gb", "ram_gb", "backend", "os"}
    if set(hw) - hw_allowed:
        raise ProfileValidationError(f"user measurement hardware has disallowed fields: {sorted(set(hw) - hw_allowed)}")
    metrics = raw.get("metrics")
    if not isinstance(metrics, dict) or not metrics:
        raise ProfileValidationError("user measurement requires non-empty metrics")
    metrics_allowed = {
        "tokens_per_sec",
        "ttft_s",
        "seconds",
        "vram_peak_gb",
        "ram_peak_gb",
        "disk_write_gb",
        "spill_gb",
        "passed",
    }
    if set(metrics) - metrics_allowed:
        raise ProfileValidationError(
            f"user measurement metrics has disallowed fields: {sorted(set(metrics) - metrics_allowed)}"
        )
    for key, value in metrics.items():
        if key == "passed":
            if not isinstance(value, bool):
                raise ProfileValidationError("metrics.passed must be boolean")
        elif not _num(value):
            raise ProfileValidationError(f"metrics.{key} must be a non-negative number")
    confidence = str(raw.get("confidence") or "low")
    if confidence not in {"low", "medium"}:
        raise ProfileValidationError("user-upload confidence must be low or medium")
    cleaned = {
        "model_id": mid,
        "hardware": {k: hw[k] for k in hw_allowed if k in hw},
        "metrics": {k: metrics[k] for k in metrics_allowed if k in metrics},
        "measured_at": str(raw.get("measured_at") or "")[:40],
        "confidence": confidence,
        "source": str(raw.get("source") or "user_upload")[:120],
        "note": str(raw.get("note") or "")[:400],
    }
    if isinstance(raw.get("recipe"), str):
        cleaned["recipe"] = raw["recipe"][:160]
    return cleaned


def validate_hardware_profile_update(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ProfileValidationError("hardware profile must be an object")
    allowed = {"id", "vendor", "name", "min_vram_gb", "max_vram_gb", "backends", "capability_class", "notes"}
    extra = set(raw) - allowed
    if extra:
        raise ProfileValidationError(f"hardware profile has disallowed fields: {sorted(extra)}")
    for field in ("id", "vendor", "name", "capability_class"):
        if not _non_empty_str(raw.get(field)):
            raise ProfileValidationError(f"hardware profile requires {field}")
    for field in ("min_vram_gb", "max_vram_gb"):
        if field in raw and not _num(raw[field]):
            raise ProfileValidationError(f"hardware profile {field} must be non-negative number")
    backends = raw.get("backends")
    if not isinstance(backends, list) or not backends or not all(_non_empty_str(x) for x in backends):
        raise ProfileValidationError("hardware profile requires non-empty backends")
    allowed_backends = {"cuda", "rocm", "vulkan", "metal", "cpu", "mlx", "mps"}
    if set(backends) - allowed_backends:
        raise ProfileValidationError(
            f"hardware profile backend unsupported: {sorted(set(backends) - allowed_backends)}"
        )
    return {k: raw[k] for k in allowed if k in raw}


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _load_or_init_overlay(data_dir: Path | str) -> tuple[Path, dict[str, Any]]:
    directory = Path(data_dir)
    path = directory / OVERLAY_FILENAME
    if path.is_file():
        raw = load_local_overlay(directory)
        raw.pop("_path", None)
        return path, validate_overlay(raw)
    return path, {"schema_version": 1, "profiles": {}, "hardware_profiles": [], "user_measurements": []}


def import_model_profile_update(
    data_dir: Path | str,
    model_id: str,
    *,
    evidence: list[dict[str, Any]] | None = None,
    recipes: list[dict[str, Any]] | None = None,
    generation_characteristics: dict[str, Any] | None = None,
    source: str = "local_update",
) -> dict[str, Any]:
    """Validate and persist a local profile update; never promotes research models."""

    path, overlay = _load_or_init_overlay(data_dir)
    entry: dict[str, Any] = dict(overlay["profiles"].get(str(model_id)) or {})
    if evidence is not None:
        entry["evidence"] = list(evidence)
    if recipes is not None:
        entry["recipes"] = list(recipes)
    if generation_characteristics is not None:
        entry["generation_characteristics"] = dict(generation_characteristics)
    entry["source"] = source
    entry["updated_at"] = str(entry.get("updated_at") or "")
    overlay["profiles"][str(model_id)] = entry
    cleaned = validate_overlay(overlay)
    _atomic_write_json(path, cleaned)
    _CACHE.clear()
    return cleaned


def import_user_measurement(data_dir: Path | str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and append a user measurement to the local overlay."""

    row = validate_user_measurement(payload)
    store = load_profile_store(merge_overlay=False)
    if store.profile_for(row["model_id"]) is None:
        raise ProfileValidationError(f"unknown model_id: {row['model_id']}")
    path, overlay = _load_or_init_overlay(data_dir)
    overlay["user_measurements"].append(row)
    cleaned = validate_overlay(overlay)
    _atomic_write_json(path, cleaned)
    _CACHE.clear()
    return cleaned


def import_hardware_profile(data_dir: Path | str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and append/replace a local hardware profile update."""

    row = validate_hardware_profile_update(payload)
    path, overlay = _load_or_init_overlay(data_dir)
    rows = [r for r in overlay.get("hardware_profiles") or [] if r.get("id") != row.get("id")]
    rows.append(row)
    overlay["hardware_profiles"] = rows
    cleaned = validate_overlay(overlay)
    _atomic_write_json(path, cleaned)
    _HW_CACHE.clear()
    return cleaned


def _profile_sources(profile: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in profile.get("evidence") or []:
        if not isinstance(item, dict):
            continue
        key = (str(item.get("source_type") or ""), str(item.get("source") or ""))
        if key in seen:
            continue
        seen.add(key)
        rows.append(
            {
                "source_type": str(item.get("source_type") or ""),
                "source": str(item.get("source") or ""),
                "confidence": str(item.get("confidence") or ""),
                "measured_at": str(item.get("measured_at") or ""),
                "recipe": str(item.get("recipe") or ""),
                "quality_verdict": str(item.get("quality_verdict") or ""),
                "metrics": dict(item.get("metrics") or {}) if isinstance(item.get("metrics"), dict) else {},
                "hardware": dict(item.get("hardware") or {}) if isinstance(item.get("hardware"), dict) else {},
            }
        )
    return rows


NON_CUDA_EXCLUSIVE_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("Qwen-Image 2.1", "更高配置图像模型"),
    ("Qwen-Image", "更高配置图像模型"),
    ("Qwen3.8", "更高配置文本模型"),
    ("Qwen3.6", "更高配置文本模型"),
    ("SeedVR2", "更高配置超分方案"),
    ("RelayVSR", "更高配置超分方案"),
    ("TRELLIS.2", "更高配置 3D 方案"),
    ("TRELLIS 2", "更高配置 3D 方案"),
    ("TRELLIS", "更高配置 3D 方案"),
    ("Hunyuan3D 2.1", "更高配置 3D 方案"),
    ("Hunyuan3D", "更高配置 3D 方案"),
    ("MiniMax H3 Ref2VA", "更高配置视频模型"),
    ("MiniMax H3", "更高配置视频模型"),
    ("H3 NVFP4", "更高配置视频方案"),
    ("H3", "更高配置视频方案"),
    ("MiniMax", "更高配置视频方案"),
)


def sanitize_non_cuda_text(text: str) -> str:
    """Remove CUDA-exclusive model names from user-facing non-CUDA copy."""

    out = str(text or "")
    for token, replacement in NON_CUDA_EXCLUSIVE_REPLACEMENTS:
        if token and token in out:
            out = out.replace(token, replacement)
    return out


def sanitize_non_cuda_obj(value: Any) -> Any:
    """Recursively sanitize a JSON-like object for non-CUDA recommendation views."""

    if isinstance(value, str):
        return sanitize_non_cuda_text(value)
    if isinstance(value, list):
        return [sanitize_non_cuda_obj(item) for item in value]
    if isinstance(value, dict):
        return {key: sanitize_non_cuda_obj(item) for key, item in value.items()}
    return value


def generation_summary(profile_or_model: Mapping[str, Any]) -> str:
    raw_profile = profile_or_model.get("profile")
    profile: Mapping[str, Any] = raw_profile if isinstance(raw_profile, dict) else profile_or_model
    raw_gc = profile.get("generation_characteristics")
    gc: Mapping[str, Any] = raw_gc if isinstance(raw_gc, dict) else {}
    if not gc:
        return str(profile.get("description") or "")
    parts: list[str] = []
    highlight = str(gc.get("highlight") or "").strip()
    if highlight:
        parts.append(highlight)
    scen = [str(x) for x in (gc.get("suitable_scenarios") or []) if str(x).strip()]
    if scen:
        parts.append("擅长：" + "、".join(scen[:3]))
    strengths = [str(x) for x in (gc.get("strengths") or []) if str(x).strip()]
    if strengths:
        parts.append("特点：" + strengths[0])
    weaknesses = [str(x) for x in (gc.get("weaknesses") or []) if str(x).strip()]
    if weaknesses:
        parts.append("限制：" + weaknesses[0])
    return "；".join(parts)


def evidence_confidence(profile: Mapping[str, Any] | None) -> str:
    if not profile:
        return "unknown"
    sources = [str(e.get("source_type") or "") for e in (profile.get("evidence") or []) if isinstance(e, dict)]
    if "local_measurement" in sources:
        return "local_verified"
    if "official" in sources:
        return "official"
    if "community" in sources:
        return "community"
    if "catalog" in sources:
        return "catalog"
    return "research"


def enrich_model(model: dict[str, Any], *, store: ProfileStore | None = None) -> dict[str, Any]:
    """Return a copy of a catalog model with profile fields attached."""

    out = dict(model)
    try:
        profile = (store or load_profile_store()).profile_for(model.get("id"))
    except ProfileValidationError:
        profile = None
    if not isinstance(profile, dict):
        deploy = model.get("deploy") if isinstance(model.get("deploy"), dict) else {}
        status = "supported" if deploy and model.get("runtime") else "research"
        out.setdefault("runtime_status", status)
        out.setdefault("generation_characteristics", {})
        out.setdefault("generation_summary", str(model.get("description") or ""))
        out.setdefault("generation_highlight", "")
        return out
    gc = dict(profile.get("generation_characteristics") or {})
    resources = dict(profile.get("resources") or {})
    evidence = _profile_sources(profile)
    out.update(
        {
            "profile_id": profile.get("id"),
            "runtime_status": profile.get("runtime_status", "research"),
            "runtime_ready": bool(profile.get("runtime_ready")),
            "runtime_adapter": profile.get("runtime_adapter", ""),
            "runtime_note": profile.get("runtime_note", ""),
            "lifecycle_status": profile.get("lifecycle_status", "active"),
            "profile_catalog_status": profile.get("catalog_status", ""),
            "profile_local_status": profile.get("local_status", ""),
            "profile_updated_at": profile.get("updated_at", ""),
            "profile_source_url": profile.get("source_url", ""),
            "profile_license": profile.get("license", ""),
            "generation_characteristics": gc,
            "generation_summary": generation_summary(profile),
            "generation_highlight": str(gc.get("highlight") or ""),
            "profile_resources": resources,
            "profile_recipes": list(profile.get("recipes") or []),
            "profile_evidence": evidence,
            "profile_source_urls": list(
                dict.fromkeys(str(e["source"]) for e in evidence if str(e["source"]).startswith("http"))
            ),
            "profile_evidence_sources": sorted({str(e["source_type"]) for e in evidence if e.get("source_type")}),
            "profile_confidence": evidence_confidence(profile),
            "profile_roles": list(profile.get("roles") or []),
            "profile_alternatives": list(profile.get("alternatives") or []),
            "profile_not_recommended_when": list(profile.get("not_recommended_when") or []),
        }
    )
    return out


def is_runtime_supported(model: Mapping[str, Any]) -> bool:
    status = str(model.get("runtime_status") or "").strip()
    if status:
        return status == "supported"
    try:
        profile = load_profile_store().profile_for(model.get("id"))
    except ProfileValidationError:
        profile = None
    if isinstance(profile, dict):
        return profile.get("runtime_status") == "supported"
    deploy = model.get("deploy") if isinstance(model.get("deploy"), dict) else {}
    return bool(deploy and model.get("runtime"))


def deployable_models(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        enrich_model(m)
        for m in models
        if str(m.get("lifecycle_status") or "active") != "retired" and is_runtime_supported(m)
    ]


def evidence_overlay_for(
    model_id: str,
    hardware: Mapping[str, Any] | None = None,
    *,
    benchmark_records: list[dict[str, Any]] | None = None,
    community_stats: Mapping[str, Mapping[str, Any]] | None = None,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Collect local/community evidence and return a transparent ranking factor.

    Local benchmark_records carry the highest weight, community samples require
    at least 3 responses, and imported user measurements remain low-weight
    appended evidence.  Every factor exposes its source and confidence.
    """

    store = load_profile_store(data_dir=data_dir)
    profile = store.profile_for(model_id)
    sources: list[dict[str, Any]] = []
    bonus = 0.0
    fingerprint = ""
    if hardware:
        with contextlib.suppress(Exception):
            from .benchmark import hardware_fingerprint

            fingerprint = hardware_fingerprint(dict(hardware))
    local_records = [
        row
        for row in (benchmark_records or [])
        if str((row or {}).get("model_id") or "") == str(model_id)
        and (
            not fingerprint
            or not row.get("hardware_fingerprint")
            or str(row.get("hardware_fingerprint")) == fingerprint
        )
    ]
    if local_records:
        row = local_records[-1]
        bonus += 0.30
        sources.append(
            {
                "source_type": "local_benchmark",
                "confidence": "high",
                "detail": f"本机 benchmark：{row.get('tokens_per_sec') or '—'} tokens/s",
                "hardware_fingerprint": fingerprint,
            }
        )
    community = (community_stats or {}).get(str(model_id)) if isinstance(community_stats, Mapping) else None
    if isinstance(community, Mapping):
        try:
            samples = int(community.get("samples") or 0)
        except (TypeError, ValueError):
            samples = 0
        if samples >= 3:
            bonus += min(0.15, 0.05 * (1 + (samples >= 10)))
            sources.append(
                {
                    "source_type": "community_stats",
                    "confidence": "medium",
                    "samples": samples,
                    "detail": f"社区样本 {samples} 条，均值 {community.get('avg_tokens_per_sec') or '—'} tokens/s",
                }
            )
    user_rows = [
        e
        for e in (profile or {}).get("evidence") or []
        if isinstance(e, dict) and e.get("source_type") == "user_upload"
    ]
    if user_rows:
        bonus += 0.05
        sources.append(
            {
                "source_type": "user_upload",
                "confidence": str(user_rows[0].get("confidence") or "low"),
                "samples": len(user_rows),
                "detail": f"用户导入实测 {len(user_rows)} 条（低权重）",
            }
        )
    if isinstance(profile, dict):
        local_ev = [
            e
            for e in profile.get("evidence") or []
            if isinstance(e, dict) and e.get("source_type") == "local_measurement"
        ]
        if local_ev and not local_records:
            sources.append(
                {
                    "source_type": "profile_local_measurement",
                    "confidence": str(local_ev[0].get("confidence") or "high"),
                    "detail": "档案库记录的本机实测证据",
                }
            )
    return {
        "model_id": str(model_id),
        "bonus": round(min(0.45, bonus), 2),
        "local_verified": bool(local_records),
        "sources": sources,
        "confidence": "local_verified" if local_records else ("community" if sources else evidence_confidence(profile)),
    }


def profile_public_fields(model: Mapping[str, Any]) -> dict[str, Any]:
    """Compact profile payload for desktop/API consumers."""

    return {
        "profile_id": model.get("profile_id") or model.get("id"),
        "runtime_status": model.get("runtime_status", "research"),
        "runtime_ready": bool(model.get("runtime_ready")),
        "generation_characteristics": model.get("generation_characteristics") or {},
        "generation_summary": model.get("generation_summary") or "",
        "generation_highlight": model.get("generation_highlight") or "",
        "profile_evidence": model.get("profile_evidence") or [],
        "profile_confidence": model.get("profile_confidence") or "",
        "profile_source_urls": model.get("profile_source_urls") or [],
        "profile_resources": model.get("profile_resources") or {},
        "profile_recipes": model.get("profile_recipes") or [],
        "profile_not_recommended_when": model.get("profile_not_recommended_when") or [],
    }
