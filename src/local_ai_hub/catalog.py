"""Model catalog loading, validation, querying and remote snapshot merging."""

from __future__ import annotations

import json
import math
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
RELEASE_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])\Z")
WORKFLOW_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]*\Z")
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
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON number is not allowed: {value}")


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


def is_local_only(model: dict[str, Any]) -> bool:
    """True for local-only bundles; downloadable entries may also match local files.

    Historically local_match meant local-only. ``downloadable: true`` opts a
    model back into the normal downloadable/recommendation flow while still
    letting scanned Ollama manifests or local weights mark it installed.
    """

    if isinstance(model.get("downloadable"), bool):
        return not model["downloadable"]
    return bool(model.get("local_match"))


def _valid_iso_datetime(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


_REMOTE_OLLAMA_RE = re.compile(r"^[A-Za-z0-9._/-]+(?::[A-Za-z0-9._-]+)?\Z")
_REMOTE_NOTE_MAX_LEN = 160
_REMOTE_NOTE_RE = re.compile(r"^[^\x00-\x1f\x7f-\x9f\u2028\u2029]{0,160}\Z")
_REMOTE_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_REMOTE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+\Z")
_REMOTE_INCLUDE_RE = re.compile(r"^[A-Za-z0-9._*?-]+\Z")
_REMOTE_ARG_RE = re.compile(r"^[A-Za-z0-9._/:+@=,%-]+\Z")
_REMOTE_PATH_RE = re.compile(r"^[A-Za-z0-9_{}./:_ -]+\Z")
_REMOTE_SCRIPT_RE = re.compile(
    r"^powershell -ExecutionPolicy Bypass -File \{(?:TOOLS_ROOT|LLAMA_CPP_DIR)\}/[A-Za-z0-9._/-]+\.ps1\Z"
)
_REMOTE_PYTHON_ENTRY_RE = re.compile(
    r'^(?:cd "\{(?:TOOLS_ROOT|COMFYUI_DIR|LLAMA_CPP_DIR)\}/[A-Za-z0-9._ /-]+"; )?'
    r"\{PYTHON\} (?:(?:[A-Za-z0-9_./-]+\.py)(?: [A-Za-z0-9_./:=+-]+)*"
    r"|-m [A-Za-z0-9_.]+(?: [A-Za-z0-9_./:=+-]+)*"
    r'|-c "from faster_whisper import WhisperModel; WhisperModel\(r\'\{(?:MODEL_DIR|MODEL_ROOT)\}\'\)")\Z'
)
_ALLOWED_COMMAND_PLACEHOLDERS = frozenset(
    {
        "{MODEL_ROOT}",
        "{MODEL_DIR}",
        "{TOOLS_ROOT}",
        "{COMFYUI_DIR}",
        "{LLAMA_CPP_DIR}",
        "{EXE}",
        "{PYTHON}",
    }
)


_REMOTE_LLAMA_INT_RANGES: dict[str, tuple[int, int]] = {
    "-ngl": (0, 999),
    "--n-gpu-layers": (0, 999),
    "-ncmoe": (0, 999),
    "--n-cpu-moe": (0, 999),
    "-c": (1, 1_048_576),
    "--ctx-size": (1, 1_048_576),
    "-b": (1, 1_048_576),
    "--batch-size": (1, 1_048_576),
    "-ub": (1, 1_048_576),
    "--ubatch-size": (1, 1_048_576),
    "-t": (1, 1024),
    "--threads": (1, 1024),
    "-tb": (1, 1024),
    "--threads-batch": (1, 1024),
    "--reasoning-budget": (0, 1_048_576),
}
_CACHE_TYPES = frozenset(
    {"f32", "f16", "bf16", "q8_0", "q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1", "q2_k", "q3_k", "q4_k", "q5_k", "q6_k"}
)
_REMOTE_LLAMA_ENUM_VALUES: dict[str, frozenset[str]] = {
    "--flash-attn": frozenset({"on", "off", "auto"}),
    "--cache-type-k": _CACHE_TYPES,
    "--cache-type-v": _CACHE_TYPES,
}
_REMOTE_LLAMA_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _validate_remote_llama_args(label: str, args: Any, issues: list[str]) -> None:
    if args is None:
        return
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        issues.append(f"{label}: deploy.llama_cpp.args must be a list of strings for a remote catalog")
        return
    known_flags = set(_REMOTE_LLAMA_INT_RANGES) | set(_REMOTE_LLAMA_ENUM_VALUES) | {"--host", "--port"}
    index = 0
    while index < len(args):
        flag = args[index]
        if flag not in known_flags:
            issues.append(f"{label}: deploy.llama_cpp.args contains an unsupported flag or token: {flag!r}")
            index += 1
            continue
        if index + 1 >= len(args):
            issues.append(f"{label}: deploy.llama_cpp.args flag {flag} requires a value")
            break
        value = args[index + 1]
        if not _REMOTE_ARG_RE.fullmatch(value):
            issues.append(f"{label}: deploy.llama_cpp.args contains an unsafe token: {value!r}")
        elif flag in _REMOTE_LLAMA_INT_RANGES:
            low, high = _REMOTE_LLAMA_INT_RANGES[flag]
            if not re.fullmatch(r"[0-9]{1,7}", value) or not low <= int(value) <= high:
                issues.append(f"{label}: deploy.llama_cpp.args {flag} value {value!r} is out of range")
        elif flag in _REMOTE_LLAMA_ENUM_VALUES:
            if value not in _REMOTE_LLAMA_ENUM_VALUES[flag]:
                issues.append(f"{label}: deploy.llama_cpp.args {flag} value {value!r} is not allowed")
        elif flag == "--host":
            if value not in _REMOTE_LLAMA_LOOPBACK_HOSTS:
                issues.append(f"{label}: deploy.llama_cpp.args --host must stay on loopback for a remote catalog")
        elif flag == "--port" and (not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535):
            issues.append(f"{label}: deploy.llama_cpp.args --port value {value!r} is invalid")
        index += 2


def _remote_placeholders_ok(value: str) -> bool:
    placeholders = re.findall(r"\{[A-Za-z0-9_]+\}", value)
    return all(item in _ALLOWED_COMMAND_PLACEHOLDERS for item in placeholders) and ".." not in value.replace(
        "\\", "/"
    ).split("/")


def _validate_remote_deploy(label: str, runtime: str, spec: dict[str, Any], issues: list[str]) -> None:
    """Constrain command-bearing deploy fields for untrusted remote catalogs.

    Local overrides may contain custom commands, but a remote snapshot can only
    publish the command shapes the bundled catalog actually uses. This keeps a
    compromised Supabase record from turning copy/download buttons into a
    generic shell-injection surface.
    """

    if runtime == "ollama":
        pull = spec.get("pull")
        if isinstance(pull, str) and not _REMOTE_OLLAMA_RE.fullmatch(pull):
            issues.append(f"{label}: deploy.ollama.pull contains unsupported characters for a remote catalog")
    elif runtime == "llama.cpp":
        for field in ("repo",):
            value = spec.get(field)
            if isinstance(value, str) and not _REMOTE_REPO_RE.fullmatch(value.strip()):
                issues.append(f"{label}: deploy.llama_cpp.{field} must use org/name for a remote catalog")
        for field in ("file", "filename"):
            value = spec.get(field)
            if isinstance(value, str) and not _REMOTE_FILENAME_RE.fullmatch(value.strip()):
                issues.append(f"{label}: deploy.llama_cpp.{field} contains unsupported characters for a remote catalog")
        for field in ("model", "mmproj", "exe", "script"):
            value = spec.get(field)
            if not isinstance(value, str):
                continue
            if field == "script":
                if not _REMOTE_SCRIPT_RE.fullmatch(value.strip()):
                    issues.append(
                        f"{label}: deploy.llama_cpp.script is not an allowed script template for a remote catalog"
                    )
                continue
            if not _REMOTE_PATH_RE.fullmatch(value.strip()) or not _remote_placeholders_ok(value):
                issues.append(f"{label}: deploy.llama_cpp.{field} contains unsupported characters for a remote catalog")
        _validate_remote_llama_args(label, spec.get("args"), issues)
    elif runtime == "comfyui":
        note = spec.get("note")
        if isinstance(note, str) and (len(note) > _REMOTE_NOTE_MAX_LEN or not _REMOTE_NOTE_RE.fullmatch(note)):
            issues.append(
                f"{label}: deploy.comfyui.note must be a single line without control characters "
                f"(max {_REMOTE_NOTE_MAX_LEN} chars) for a remote catalog"
            )
        download = spec.get("download")
        if isinstance(download, dict):
            repo = download.get("repo")
            if isinstance(repo, str) and not _REMOTE_REPO_RE.fullmatch(repo.strip()):
                issues.append(f"{label}: deploy.comfyui.download.repo must use org/name for a remote catalog")
            file_name = download.get("file")
            if isinstance(file_name, str) and not _REMOTE_FILENAME_RE.fullmatch(file_name.strip()):
                issues.append(f"{label}: deploy.comfyui.download.file is not a safe filename for a remote catalog")
            dest = download.get("dest")
            if isinstance(dest, str) and (
                not _REMOTE_PATH_RE.fullmatch(dest.strip()) or not _remote_placeholders_ok(dest)
            ):
                issues.append(
                    f"{label}: deploy.comfyui.download.dest contains unsupported characters for a remote catalog"
                )
    elif runtime == "python":
        entry = spec.get("entry")
        if isinstance(entry, str) and not _REMOTE_PYTHON_ENTRY_RE.fullmatch(entry.strip()):
            issues.append(f"{label}: deploy.python.entry is not an allowed command template for a remote catalog")
        repo = spec.get("repo")
        if isinstance(repo, str) and not _REMOTE_ARG_RE.fullmatch(repo.strip()):
            issues.append(f"{label}: deploy.python.repo contains unsupported characters for a remote catalog")
        download = spec.get("download")
        if isinstance(download, dict):
            dl_repo = download.get("repo")
            if isinstance(dl_repo, str) and not _REMOTE_REPO_RE.fullmatch(dl_repo.strip()):
                issues.append(f"{label}: deploy.python.download.repo must use org/name for a remote catalog")
            if (
                "file" in download
                and isinstance(download["file"], str)
                and not _REMOTE_FILENAME_RE.fullmatch(download["file"].strip())
            ):
                issues.append(f"{label}: deploy.python.download.file is not a safe filename for a remote catalog")
            include = download.get("include")
            if isinstance(include, list) and not all(
                isinstance(item, str) and _REMOTE_INCLUDE_RE.fullmatch(item.strip()) for item in include
            ):
                issues.append(f"{label}: deploy.python.download.include contains unsafe filenames for a remote catalog")


def _validate_deploy(
    label: str, runtime: Any, deploy: Any, issues: list[str], *, trusted_sources: bool = False
) -> None:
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
    if trusted_sources:
        _validate_remote_deploy(label, runtime, spec, issues)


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
        if (
            "downloadable" in model
            and model["downloadable"] is not None
            and not isinstance(model["downloadable"], bool)
        ):
            issues.append(f"{label}: downloadable must be a boolean when provided")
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
        _validate_deploy(label, runtime, model.get("deploy"), issues, trusted_sources=trusted_sources)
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
            data = json.loads(
                self.catalog_file.read_text(encoding="utf-8"),
                parse_constant=_reject_json_constant,
            )
        except (json.JSONDecodeError, ValueError) as exc:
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
        local_only = sum(1 for model in models if is_local_only(model))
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
