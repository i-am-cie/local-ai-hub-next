"""Online catalog sources (Supabase + GitHub) and periodic sync helpers.

The model catalog can be pulled from two interchangeable remote sources:

* Supabase PostgREST (``public.model_catalog``) — see :mod:`supabase_sync`.
* GitHub: a raw ``catalog.json`` (repository + branch + path or direct raw
  URL) or a ``catalog.json`` asset attached to the latest GitHub Release.

Both sources return the same snapshot envelope and are validated with
``validate_catalog(..., trusted_sources=True)`` before they can replace the
local catalog. A preferred source plus an optional fallback source can be
configured in the ``online`` section of ``settings.json``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import httpx

from .catalog import validate_catalog
from .config import APP_VERSION, AppPaths
from .supabase_sync import (
    _CONFIG_LOCK,
    MAX_REMOTE_BYTES,
    SupabaseError,
    _env_flag,
    content_digest,
    network_disabled,
    raw_config,
    read_settings,
    resolve_config,
    validate_supabase_url,
    write_settings,
)

DEFAULT_GITHUB_REPO = "i-am-cie/local-ai-hub-next"
DEFAULT_GITHUB_BRANCH = "main"
DEFAULT_GITHUB_CATALOG_PATH = "src/local_ai_hub/data/model_catalog.json"
DEFAULT_PRIORITY = "supabase"
DEFAULT_POLL_MINUTES = 30
MIN_POLL_MINUTES = 1
MAX_POLL_MINUTES = 1440
DEFAULT_TIMEOUT_SECONDS = 10.0
MIN_TIMEOUT_SECONDS = 1.0
MAX_TIMEOUT_SECONDS = 60.0
PRIORITIES = ("supabase", "github")

GITHUB_ALLOWED_HOSTS = (
    "raw.githubusercontent.com",
    "github.com",
    "www.github.com",
    "api.github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
)
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]+\Z")
_ASSET_RE = re.compile(r"^[A-Za-z0-9_.+-]+\Z")
logger = logging.getLogger("local_ai_hub.online_update")


class OnlineUpdateError(RuntimeError):
    """Raised for invalid online-update configuration or failed requests."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _flag_value(value: Any, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


# ------------------------------------------------------------------ validation
def validate_github_repo(repo: str) -> str:
    value = str(repo or "").strip()
    if not _REPO_RE.fullmatch(value) or ".." in value.split("/"):
        raise OnlineUpdateError("GitHub 仓库格式应为 owner/repo（例如 i-am-cie/local-ai-hub-next）")
    return value


def validate_github_branch(branch: str) -> str:
    value = str(branch or "").strip()
    if (
        not value
        or len(value) > 100
        or "\\" in value
        or any(ch.isspace() for ch in value)
        or value.startswith("/")
        or value.endswith("/")
        or ".." in value
        or any(not _SEGMENT_RE.fullmatch(seg) for seg in value.split("/"))
    ):
        raise OnlineUpdateError("GitHub 分支名非法（不允许空白、反斜杠、.. 或空段）")
    return value


def validate_github_path(path: str) -> str:
    value = str(path or "").strip()
    if (
        not value
        or len(value) > 240
        or "\\" in value
        or any(ch.isspace() for ch in value)
        or value.startswith("/")
        or value.endswith("/")
        or ".." in value.split("/")
        or any(not _SEGMENT_RE.fullmatch(seg) for seg in value.split("/"))
    ):
        raise OnlineUpdateError(
            "GitHub 目录文件路径非法（应为仓库内相对路径，如 src/local_ai_hub/data/model_catalog.json）"
        )
    return value


def validate_release_asset_name(name: str) -> str:
    value = str(name or "").strip()
    if not value:
        return ""
    if not _ASSET_RE.fullmatch(value) or value.startswith("."):
        raise OnlineUpdateError("GitHub Release 资产名非法（仅允许字母、数字、. _ + -）")
    return value


def _frozen() -> bool:
    """True when running inside a PyInstaller / frozen distributable bundle."""

    return bool(getattr(sys, "frozen", False))


def _github_host_allowed(host: str) -> bool:
    # The custom-host escape hatch only exists for source/development testing;
    # frozen distributables must stick to the GitHub allowlist.
    allow_custom = not _frozen() and _env_flag("LAH_ALLOW_CUSTOM_GITHUB")
    return host in GITHUB_ALLOWED_HOSTS or allow_custom


def validate_github_url(url: str, *, label: str = "GitHub URL") -> str:
    value = str(url or "").strip()
    if not value:
        raise OnlineUpdateError(f"{label} 不能为空")
    if "\\" in value or any(ch.isspace() for ch in value) or any(ord(ch) < 32 for ch in value):
        raise OnlineUpdateError(f"{label} 包含非法字符")
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError as exc:
        raise OnlineUpdateError(f"{label} 不是合法 URL") from exc
    if parsed.scheme != "https":
        raise OnlineUpdateError(f"{label} 必须使用 https://")
    if not host or parsed.username or parsed.password:
        raise OnlineUpdateError(f"{label} 必须包含主机且不能带凭据")
    if port not in (None, 443):
        raise OnlineUpdateError(f"{label} 只允许默认 HTTPS 端口（443）")
    if not _github_host_allowed(host):
        raise OnlineUpdateError(
            f"{label} 主机不在 GitHub 白名单（raw.githubusercontent.com / github.com / api.github.com）；"
            "如需自定义主机请设置 LAH_ALLOW_CUSTOM_GITHUB=1"
        )
    if parsed.fragment:
        raise OnlineUpdateError(f"{label} 不能包含 fragment")
    return value


def validate_manifest_url(url: str, *, label: str = "更新清单 URL") -> str:
    """Validate a signed ``latest.json`` URL (GitHub/CDN/object storage allowed)."""

    value = str(url or "").strip()
    if not value or len(value) > 2048:
        raise OnlineUpdateError(f"{label} 不能为空且不能超过 2048 字符")
    if "\\" in value or any(ch.isspace() for ch in value) or any(ord(ch) < 32 for ch in value):
        raise OnlineUpdateError(f"{label} 包含非法字符")
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError as exc:
        raise OnlineUpdateError(f"{label} 不是合法 URL") from exc
    if parsed.scheme != "https":
        raise OnlineUpdateError(f"{label} 必须使用 https://")
    if not host or parsed.username or parsed.password:
        raise OnlineUpdateError(f"{label} 必须包含主机且不能带凭据")
    if port not in (None, 443):
        raise OnlineUpdateError(f"{label} 只允许默认 HTTPS 端口（443）")
    if parsed.fragment:
        raise OnlineUpdateError(f"{label} 不能包含 fragment")
    if not parsed.path or not parsed.path.lower().endswith(".json"):
        raise OnlineUpdateError(f"{label} 路径必须以 .json 结尾（例如 latest.json）")
    return value


def parse_manifest_urls(raw: Any, *, label: str = "online.app_update.manifest_urls") -> list[str]:
    """Normalize a list or comma/whitespace separated string of manifest URLs."""

    values: list[str]
    if raw is None or raw == "":
        values = []
    elif isinstance(raw, str):
        values = [item for item in re.split(r"[,;\s]+", raw.strip()) if item]
    elif isinstance(raw, (list, tuple)):
        values = []
        for item in raw:
            if not isinstance(item, str):
                raise OnlineUpdateError(f"{label} 只能包含 URL 字符串")
            values.extend(part for part in re.split(r"[,;\s]+", item.strip()) if part)
    else:
        raise OnlineUpdateError(f"{label} 必须是 URL 列表或逗号分隔字符串")
    deduped: list[str] = []
    for value in values:
        url = validate_manifest_url(value, label=label)
        if url not in deduped:
            deduped.append(url)
    if len(deduped) > 8:
        raise OnlineUpdateError(f"{label} 最多配置 8 个候选地址")
    return deduped


# ---------------------------------------------------------------------- config
@dataclass
class GitHubCatalogConfig:
    enabled: bool = False
    repo: str = DEFAULT_GITHUB_REPO
    branch: str = DEFAULT_GITHUB_BRANCH
    path: str = DEFAULT_GITHUB_CATALOG_PATH
    raw_url: str = ""
    release_asset: str = ""
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS

    @property
    def configured(self) -> bool:
        if not self.enabled:
            return False
        if self.raw_url:
            return True
        return bool(self.repo.strip())

    @property
    def mode(self) -> str:
        if self.raw_url:
            return "raw_url"
        if self.release_asset:
            return "release_asset"
        return "repo"

    def masked(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "repo": self.repo,
            "branch": self.branch,
            "path": self.path,
            "raw_url": self.raw_url,
            "release_asset": self.release_asset,
            "timeout_seconds": self.timeout_seconds,
            "mode": self.mode,
            "configured": self.configured,
        }


@dataclass
class AppUpdateConfig:
    auto_check: bool = True
    use_supabase: bool = True
    use_github: bool = True
    use_manifest: bool = True
    manifest_urls: list[str] = field(default_factory=list)
    repo: str = DEFAULT_GITHUB_REPO
    table: str = "app_release"
    channel: str = "latest"
    skipped_version: str = ""
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS

    @property
    def manifest_enabled(self) -> bool:
        return bool(self.use_manifest and self.manifest_urls)

    def masked(self) -> dict[str, Any]:
        return {
            "auto_check": self.auto_check,
            "use_supabase": self.use_supabase,
            "use_github": self.use_github,
            "use_manifest": self.use_manifest,
            "manifest_urls": list(self.manifest_urls),
            "manifest_enabled": self.manifest_enabled,
            "repo": self.repo,
            "table": self.table,
            "channel": self.channel,
            "skipped_version": self.skipped_version,
            "timeout_seconds": self.timeout_seconds,
        }


@dataclass
class OnlineConfig:
    priority: str = DEFAULT_PRIORITY
    fallback: bool = True
    poll_minutes: int = DEFAULT_POLL_MINUTES
    auto_sync: bool | None = None
    github: GitHubCatalogConfig = field(default_factory=GitHubCatalogConfig)
    app_update: AppUpdateConfig = field(default_factory=AppUpdateConfig)

    def masked(self) -> dict[str, Any]:
        return {
            "priority": self.priority,
            "fallback": self.fallback,
            "poll_minutes": self.poll_minutes,
            "auto_sync": self.auto_sync,
            "github": self.github.masked(),
            "github_configured": self.github.configured,
            "app_update": self.app_update.masked(),
        }


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _validate_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise OnlineUpdateError(f"{label} 必须是布尔值")
    return value


def _validate_timeout(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise OnlineUpdateError(f"{label} 必须是数字（{MIN_TIMEOUT_SECONDS:g}-{MAX_TIMEOUT_SECONDS:g} 秒）")
    seconds = float(value)
    if not MIN_TIMEOUT_SECONDS <= seconds <= MAX_TIMEOUT_SECONDS:
        raise OnlineUpdateError(f"{label} 必须在 {MIN_TIMEOUT_SECONDS:g}-{MAX_TIMEOUT_SECONDS:g} 秒之间")
    return seconds


def _validate_online_mapping(data: dict[str, Any]) -> OnlineConfig:
    priority = str(data.get("priority", DEFAULT_PRIORITY)).strip().lower()
    if priority not in PRIORITIES:
        raise OnlineUpdateError("online.priority 必须是 supabase 或 github")
    fallback = _validate_bool(data.get("fallback", True), "online.fallback")
    poll_raw = data.get("poll_minutes", DEFAULT_POLL_MINUTES)
    if isinstance(poll_raw, bool) or not isinstance(poll_raw, int):
        raise OnlineUpdateError(
            f"online.poll_minutes 必须是整数（0 关闭轮询，{MIN_POLL_MINUTES}-{MAX_POLL_MINUTES} 为轮询间隔分钟）"
        )
    if poll_raw != 0 and not MIN_POLL_MINUTES <= poll_raw <= MAX_POLL_MINUTES:
        raise OnlineUpdateError(f"online.poll_minutes 必须为 0 或 {MIN_POLL_MINUTES}-{MAX_POLL_MINUTES} 之间的整数")
    auto_raw = data.get("auto_sync")
    auto_sync = None if auto_raw is None else _validate_bool(auto_raw, "online.auto_sync")

    gh_raw = _mapping(data.get("github"))
    gh_enabled = _validate_bool(gh_raw.get("enabled", False), "online.github.enabled")
    gh_repo = str(gh_raw.get("repo", DEFAULT_GITHUB_REPO) or "").strip()
    gh_branch = str(gh_raw.get("branch", DEFAULT_GITHUB_BRANCH) or "").strip()
    gh_path = str(gh_raw.get("path", DEFAULT_GITHUB_CATALOG_PATH) or "").strip()
    gh_raw_url = str(gh_raw.get("raw_url", "") or "").strip()
    gh_asset = validate_release_asset_name(str(gh_raw.get("release_asset", "") or "").strip())
    gh_timeout = _validate_timeout(
        gh_raw.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS), "online.github.timeout_seconds"
    )
    if gh_raw_url:
        validate_github_url(gh_raw_url, label="online.github.raw_url")
    else:
        if gh_repo:
            validate_github_repo(gh_repo)
        if gh_asset:
            pass
        else:
            validate_github_branch(gh_branch)
            validate_github_path(gh_path)
    github_cfg = GitHubCatalogConfig(
        enabled=gh_enabled,
        repo=gh_repo or DEFAULT_GITHUB_REPO,
        branch=gh_branch or DEFAULT_GITHUB_BRANCH,
        path=gh_path or DEFAULT_GITHUB_CATALOG_PATH,
        raw_url=gh_raw_url,
        release_asset=gh_asset,
        timeout_seconds=gh_timeout,
    )

    app_raw = _mapping(data.get("app_update"))
    manifest_urls = parse_manifest_urls(app_raw.get("manifest_urls", []))
    app_cfg = AppUpdateConfig(
        auto_check=_validate_bool(app_raw.get("auto_check", True), "online.app_update.auto_check"),
        use_supabase=_validate_bool(app_raw.get("use_supabase", True), "online.app_update.use_supabase"),
        use_github=_validate_bool(app_raw.get("use_github", True), "online.app_update.use_github"),
        use_manifest=_validate_bool(app_raw.get("use_manifest", True), "online.app_update.use_manifest"),
        manifest_urls=manifest_urls,
        repo=validate_github_repo(str(app_raw.get("repo", DEFAULT_GITHUB_REPO) or DEFAULT_GITHUB_REPO)),
        table=_validate_identifier(
            str(app_raw.get("table", "app_release") or "app_release"), "online.app_update.table"
        ),
        channel=_validate_channel(str(app_raw.get("channel", "latest") or "latest")),
        skipped_version=_validate_skipped_version(app_raw.get("skipped_version", "")),
        timeout_seconds=_validate_timeout(
            app_raw.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS), "online.app_update.timeout_seconds"
        ),
    )
    return OnlineConfig(
        priority=priority,
        fallback=fallback,
        poll_minutes=poll_raw,
        auto_sync=auto_sync,
        github=github_cfg,
        app_update=app_cfg,
    )


def _validate_identifier(value: str, label: str) -> str:
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", value):
        raise OnlineUpdateError(f"{label} 必须是合法的小写 SQL 标识符")
    return value


def _validate_channel(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", value):
        raise OnlineUpdateError("online.app_update.channel 只能包含字母、数字、下划线和连字符（最长 32）")
    return value


def _validate_skipped_version(value: Any) -> str:
    """Validate the per-version skip marker; empty string means no skip."""

    if value is None:
        return ""
    if not isinstance(value, str):
        raise OnlineUpdateError("online.app_update.skipped_version 必须是版本号字符串")
    text = value.strip()
    if not text:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", text):
        raise OnlineUpdateError("online.app_update.skipped_version 只能包含字母、数字、点、下划线和连字符（最长 32）")
    return text


def raw_online_config(paths: AppPaths) -> dict[str, Any]:
    """Read the ``online`` settings section with environment overrides."""

    settings = read_settings(paths)
    raw = _mapping(settings.get("online"))
    github = _mapping(raw.get("github"))
    app_update = _mapping(raw.get("app_update"))
    env = os.environ

    def pick(env_name: str, current: Any) -> Any:
        value = env.get(env_name)
        return value if value not in (None, "") else current

    merged: dict[str, Any] = {
        "priority": pick("LAH_CATALOG_PRIORITY", raw.get("priority", DEFAULT_PRIORITY)),
        "fallback": raw.get("fallback", True),
        "poll_minutes": raw.get("poll_minutes", DEFAULT_POLL_MINUTES),
        "auto_sync": raw.get("auto_sync"),
        "github": {
            "enabled": github.get("enabled", False),
            "repo": pick("LAH_GITHUB_REPO", github.get("repo", DEFAULT_GITHUB_REPO)),
            "branch": pick("LAH_GITHUB_BRANCH", github.get("branch", DEFAULT_GITHUB_BRANCH)),
            "path": pick("LAH_GITHUB_CATALOG_PATH", github.get("path", DEFAULT_GITHUB_CATALOG_PATH)),
            "raw_url": pick("LAH_GITHUB_CATALOG_URL", github.get("raw_url", "")),
            "release_asset": pick("LAH_GITHUB_RELEASE_ASSET", github.get("release_asset", "")),
            "timeout_seconds": github.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS),
        },
        "app_update": {
            "auto_check": app_update.get("auto_check", True),
            "use_supabase": app_update.get("use_supabase", True),
            "use_github": app_update.get("use_github", True),
            "use_manifest": app_update.get("use_manifest", True),
            "manifest_urls": pick(
                "LAH_APP_UPDATE_MANIFEST_URLS",
                pick("LAH_APP_UPDATE_MANIFEST_URL", app_update.get("manifest_urls", [])),
            ),
            "repo": pick("LAH_APP_UPDATE_REPO", app_update.get("repo", DEFAULT_GITHUB_REPO)),
            "table": pick("LAH_APP_UPDATE_TABLE", app_update.get("table", "app_release")),
            "channel": pick("LAH_APP_UPDATE_CHANNEL", app_update.get("channel", "latest")),
            "skipped_version": app_update.get("skipped_version", ""),
            "timeout_seconds": app_update.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS),
        },
    }
    if "LAH_GITHUB_CATALOG_ENABLED" in env:
        merged["github"]["enabled"] = _env_flag("LAH_GITHUB_CATALOG_ENABLED")
    for env_name, section, key in (
        ("LAH_CATALOG_FALLBACK", merged, "fallback"),
        ("LAH_APP_UPDATE_USE_SUPABASE", merged["app_update"], "use_supabase"),
        ("LAH_APP_UPDATE_USE_GITHUB", merged["app_update"], "use_github"),
        ("LAH_APP_UPDATE_USE_MANIFEST", merged["app_update"], "use_manifest"),
        ("LAH_APP_UPDATE_AUTO_CHECK", merged["app_update"], "auto_check"),
    ):
        if env_name in env:
            section[key] = _env_flag(env_name)
    if env.get("LAH_CATALOG_POLL_MINUTES") not in (None, ""):
        raw_poll = str(env["LAH_CATALOG_POLL_MINUTES"]).strip()
        try:
            merged["poll_minutes"] = int(raw_poll)
        except ValueError:
            merged["poll_minutes"] = raw_poll
    if env.get("LAH_CATALOG_AUTO_SYNC") not in (None, ""):
        merged["auto_sync"] = _env_flag("LAH_CATALOG_AUTO_SYNC")
    return merged


def resolve_online_config(paths: AppPaths) -> OnlineConfig:
    return _validate_online_mapping(raw_online_config(paths))


def effective_auto_sync(paths: AppPaths, config: OnlineConfig | None = None) -> bool:
    """Whether the startup sync + periodic polling should run."""

    cfg = config
    if cfg is None:
        try:
            cfg = resolve_online_config(paths)
        except OnlineUpdateError:
            cfg = None
    if cfg is not None and cfg.auto_sync is not None:
        return cfg.auto_sync
    if os.environ.get("LAH_CATALOG_AUTO_SYNC") not in (None, ""):
        return _env_flag("LAH_CATALOG_AUTO_SYNC")
    if os.environ.get("SUPABASE_AUTO_SYNC") not in (None, ""):
        return _env_flag("SUPABASE_AUTO_SYNC")
    try:
        return resolve_config(paths).auto_sync
    except SupabaseError:
        return raw_config(paths).auto_sync


_ONLINE_PATCH_KEYS = {"priority", "fallback", "poll_minutes", "auto_sync", "github", "app_update"}
_GITHUB_PATCH_KEYS = {"enabled", "repo", "branch", "path", "raw_url", "release_asset", "timeout_seconds"}
_APP_PATCH_KEYS = {
    "auto_check",
    "use_supabase",
    "use_github",
    "use_manifest",
    "manifest_urls",
    "repo",
    "table",
    "channel",
    "skipped_version",
    "timeout_seconds",
}


def update_online_config(paths: AppPaths, patch: dict[str, Any]) -> OnlineConfig:
    """Validate and persist a partial ``online`` settings patch atomically."""

    if not isinstance(patch, dict):
        raise OnlineUpdateError("在线更新配置必须是对象")
    unknown = set(patch) - _ONLINE_PATCH_KEYS
    if unknown:
        raise OnlineUpdateError(f"不支持的在线更新配置字段：{', '.join(sorted(unknown))}")
    for section_key, allowed in (("github", _GITHUB_PATCH_KEYS), ("app_update", _APP_PATCH_KEYS)):
        if section_key in patch:
            section = patch[section_key]
            if not isinstance(section, dict):
                raise OnlineUpdateError(f"online.{section_key} 必须是对象")
            extra = set(section) - allowed
            if extra:
                raise OnlineUpdateError(f"online.{section_key} 不支持的字段：{', '.join(sorted(extra))}")
    with _CONFIG_LOCK:
        settings = read_settings(paths)
        current = _mapping(settings.get("online"))
        merged = {
            "priority": current.get("priority", DEFAULT_PRIORITY),
            "fallback": current.get("fallback", True),
            "poll_minutes": current.get("poll_minutes", DEFAULT_POLL_MINUTES),
            "auto_sync": current.get("auto_sync"),
            "github": {**_mapping(current.get("github"))},
            "app_update": {**_mapping(current.get("app_update"))},
        }
        for key in ("priority", "fallback", "poll_minutes", "auto_sync"):
            if key in patch:
                merged[key] = patch[key]
        for section_key in ("github", "app_update"):
            if section_key in patch:
                merged[section_key].update(patch[section_key])
        validated = _validate_online_mapping(merged)
        # Persist only explicitly configured values (defaults stay implicit so
        # future default changes still reach users who never touched them).
        stored = {"online": merged}
        settings.update(stored)
        write_settings(paths, settings)
    return validated


# ----------------------------------------------------------- GitHub directory
class GitHubCatalogClient:
    """Reader for a ``catalog.json`` hosted on GitHub (raw or Release asset)."""

    def __init__(
        self,
        config: GitHubCatalogConfig,
        transport: httpx.BaseTransport | None = None,
        client_factory: Callable[..., httpx.Client] | None = None,
        timeout: float | None = None,
    ):
        if not config.enabled:
            raise OnlineUpdateError("GitHub 目录源未启用：请在「在线更新」中勾选启用并填写仓库或 raw 直链")
        self.config = config
        self.transport = transport
        self.client_factory = client_factory
        self.timeout = timeout if timeout is not None else config.timeout_seconds
        self._validate_config()
        if network_disabled():
            raise OnlineUpdateError("网络访问已通过 LAH_DISABLE_NETWORK 禁用，未发起 GitHub 请求")

    def _validate_config(self) -> None:
        cfg = self.config
        if cfg.raw_url:
            validate_github_url(cfg.raw_url, label="GitHub raw catalog 直链")
            return
        validate_github_repo(cfg.repo)
        if cfg.release_asset:
            validate_release_asset_name(cfg.release_asset)
            return
        validate_github_branch(cfg.branch)
        validate_github_path(cfg.path)

    def resolve_catalog_url(self) -> str:
        cfg = self.config
        if cfg.raw_url:
            return validate_github_url(cfg.raw_url, label="GitHub raw catalog 直链")
        if cfg.release_asset:
            return self._resolve_release_asset_url()
        branch = "/".join(quote(segment, safe="") for segment in cfg.branch.split("/"))
        path = "/".join(quote(segment, safe="") for segment in cfg.path.split("/"))
        return f"https://raw.githubusercontent.com/{cfg.repo}/{branch}/{path}"

    def _api_headers(self) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"LocalAIHub/{APP_VERSION}",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _resolve_release_asset_url(self) -> str:
        api_url = f"https://api.github.com/repos/{self.config.repo}/releases/latest"
        _final, body = self._get(api_url, headers=self._api_headers(), what="GitHub Release")
        try:
            release = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise OnlineUpdateError("GitHub Release 接口返回的不是合法 JSON") from exc
        if not isinstance(release, dict):
            raise OnlineUpdateError("GitHub Release 响应格式非法")
        if release.get("draft"):
            raise OnlineUpdateError("GitHub 最新 Release 仍是草稿（draft），已拒绝")
        assets = release.get("assets")
        wanted = self.config.release_asset
        found: dict[str, Any] | None = None
        if isinstance(assets, list):
            for asset in assets:
                if isinstance(asset, dict) and str(asset.get("name") or "") == wanted:
                    found = asset
                    break
        if found is None:
            raise OnlineUpdateError(
                f"GitHub Release（tag {release.get('tag_name') or '未知'}）中没有名为 {wanted} 的资产"
            )
        url = validate_github_url(str(found.get("browser_download_url") or ""), label="GitHub Release 资产下载链")
        return url

    def _client(self) -> httpx.Client:
        if self.client_factory is not None:
            return self.client_factory(timeout=self.timeout, transport=self.transport, follow_redirects=False)
        return httpx.Client(timeout=self.timeout, transport=self.transport, follow_redirects=False)

    def _get(self, url: str, *, headers: dict[str, str], what: str) -> tuple[str, bytes]:
        current = validate_github_url(url, label=what)
        for _hop in range(4):
            body = bytearray()
            location = ""
            try:
                client = self._client()
                with client, client.stream("GET", current, headers=headers) as response:
                    status = response.status_code
                    if status in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location") or ""
                        if not location:
                            raise OnlineUpdateError(f"{what} 返回重定向（HTTP {status}）但缺少 Location")
                    elif status == 404:
                        if "/releases/" in current:
                            raise OnlineUpdateError(
                                f"GitHub Release 不存在（HTTP 404）：仓库 {self.config.repo} 还没有已发布的 Release"
                            )
                        raise OnlineUpdateError(
                            f"GitHub 上找不到模型目录文件（HTTP 404）：{current}（检查仓库 / 分支 / 路径）"
                        )
                    elif status in (403, 429):
                        raise OnlineUpdateError(
                            f"GitHub 拒绝访问或触发限流（HTTP {status}）：请稍后重试，并确认仓库是公开的"
                        )
                    elif status >= 400:
                        snippet = bytearray()
                        for chunk in response.iter_bytes():
                            snippet.extend(chunk)
                            if len(snippet) >= 512:
                                break
                        text = bytes(snippet[:200]).decode("utf-8", errors="replace")
                        raise OnlineUpdateError(f"{what} 返回 HTTP {status}：{text}")
                    content_length = response.headers.get("content-length")
                    if content_length:
                        try:
                            declared = int(content_length)
                        except ValueError:
                            declared = 0
                        if declared > MAX_REMOTE_BYTES:
                            raise OnlineUpdateError(
                                f"GitHub 目录响应超过 {MAX_REMOTE_BYTES // 1024 // 1024} MB 上限，已拒绝"
                            )
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_REMOTE_BYTES:
                            raise OnlineUpdateError(
                                f"GitHub 目录响应超过 {MAX_REMOTE_BYTES // 1024 // 1024} MB 上限，已拒绝"
                            )
            except httpx.HTTPError as exc:
                raise OnlineUpdateError(f"无法连接 GitHub：{exc}") from exc
            if location:
                next_url = urljoin(current, location)
                validate_github_url(next_url, label=f"{what} 重定向目标")
                current = next_url
                continue
            return current, bytes(body)
        raise OnlineUpdateError(f"{what} 重定向次数过多，已拒绝")

    def fetch_latest(self) -> dict[str, Any]:
        url = self.resolve_catalog_url()
        headers = {
            "Accept": "application/json",
            "User-Agent": f"LocalAIHub/{APP_VERSION}",
        }
        final_url, body = self._get(url, headers=headers, what="GitHub 目录源")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise OnlineUpdateError("GitHub 返回的目录不是合法 JSON") from exc
        if not isinstance(payload, dict):
            raise OnlineUpdateError("GitHub 目录内容必须是 JSON 对象")
        issues = validate_catalog(payload, trusted_sources=True)
        if issues:
            raise OnlineUpdateError("GitHub 目录校验失败：" + "; ".join(issues[:5]))
        version = payload.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise OnlineUpdateError("GitHub 目录版本非法：version 必须为正整数")
        return {
            "id": "github",
            "version": version,
            "updated_at": payload.get("updated_at"),
            "payload": payload,
            "fetched_at": _now(),
            "source": final_url,
            "source_type": "github",
            "digest": content_digest(payload),
        }


# ----------------------------------------------------------------- probe (test connection)
def probe_supabase_catalog(
    paths: AppPaths,
    *,
    transport: httpx.BaseTransport | None = None,
    client_factory: Callable[..., httpx.Client] | None = None,
) -> dict[str, Any]:
    """Fetch (but do not apply) the Supabase catalog and summarise the result."""

    from .supabase_sync import SupabaseCatalogClient

    started = time.perf_counter()
    base: dict[str, Any] = {"source": "supabase", "label": "Supabase", "ok": False}
    try:
        cfg = resolve_config(paths)
    except SupabaseError as exc:
        return {**base, "status": "error", "message": str(exc), "elapsed_ms": _elapsed_ms(started)}
    if not cfg.configured:
        return {
            **base,
            "status": "not_configured",
            "message": "Supabase 未配置：请填写项目 URL 与 publishable/anon key",
            "elapsed_ms": _elapsed_ms(started),
        }
    try:
        client = SupabaseCatalogClient(cfg, transport=transport, client_factory=client_factory)
        snapshot = client.fetch_latest()
    except SupabaseError as exc:
        return {**base, "status": "error", "message": str(exc), "elapsed_ms": _elapsed_ms(started)}
    payload = snapshot["payload"]
    return {
        **base,
        "ok": True,
        "status": "ok",
        "message": f"连接成功：Supabase 目录 v{snapshot['version']}（{len(payload.get('models') or [])} 个模型）",
        "remote_version": snapshot["version"],
        "remote_updated_at": snapshot.get("updated_at"),
        "models_count": len(payload.get("models") or []),
        "source_url": snapshot.get("source"),
        "elapsed_ms": _elapsed_ms(started),
    }


def probe_github_catalog(
    paths: AppPaths,
    *,
    config: GitHubCatalogConfig | None = None,
    transport: httpx.BaseTransport | None = None,
    client_factory: Callable[..., httpx.Client] | None = None,
) -> dict[str, Any]:
    """Fetch (but do not apply) the GitHub catalog and summarise the result."""

    started = time.perf_counter()
    base: dict[str, Any] = {"source": "github", "label": "GitHub", "ok": False}
    try:
        cfg = config or resolve_online_config(paths).github
    except OnlineUpdateError as exc:
        return {**base, "status": "error", "message": str(exc), "elapsed_ms": _elapsed_ms(started)}
    if not cfg.enabled:
        return {
            **base,
            "status": "not_configured",
            "message": "GitHub 目录源未启用：请勾选启用并填写仓库/分支/路径或 raw 直链",
            "elapsed_ms": _elapsed_ms(started),
        }
    try:
        client = GitHubCatalogClient(cfg, transport=transport, client_factory=client_factory)
        snapshot = client.fetch_latest()
    except OnlineUpdateError as exc:
        return {**base, "status": "error", "message": str(exc), "elapsed_ms": _elapsed_ms(started)}
    payload = snapshot["payload"]
    return {
        **base,
        "ok": True,
        "status": "ok",
        "message": f"连接成功：GitHub 目录 v{snapshot['version']}（{len(payload.get('models') or [])} 个模型）",
        "remote_version": snapshot["version"],
        "remote_updated_at": snapshot.get("updated_at"),
        "models_count": len(payload.get("models") or []),
        "source_url": snapshot.get("source"),
        "mode": cfg.mode,
        "elapsed_ms": _elapsed_ms(started),
    }


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


# --------------------------------------------------------------------- poller
class CatalogPoller:
    """Periodic catalog sync with debounce (throttle) and busy-skip semantics.

    ``run_once`` is called by the background thread every ``interval_seconds``
    and skips a tick when the previous attempt is younger than
    ``min_gap_seconds`` (debounce) or when a sync is already running
    (``OperationBusyError``). A failed tick never stops the loop.
    """

    def __init__(
        self,
        sync_fn: Callable[[], Any],
        *,
        interval_seconds: float,
        min_gap_seconds: float | None = None,
        clock: Callable[[], float] | None = None,
        log: logging.Logger | None = None,
    ):
        self.sync_fn = sync_fn
        self.interval_seconds = max(0.05, float(interval_seconds))
        default_gap = min(5.0, max(0.05, self.interval_seconds * 0.2))
        self.min_gap_seconds = default_gap if min_gap_seconds is None else max(0.0, float(min_gap_seconds))
        self.clock = clock or time.monotonic
        self.log = log or logger
        self.last_attempt_at: float | None = None
        self.attempts = 0
        self.successes = 0
        self.errors = 0
        self.busy_skips = 0
        self.throttled = 0
        self.last_status: str | None = None

    def run_once(self, now: float | None = None) -> str:
        current = self.clock() if now is None else float(now)
        if self.last_attempt_at is not None and (current - self.last_attempt_at) < self.min_gap_seconds:
            self.throttled += 1
            return "throttled"
        self.last_attempt_at = current
        self.attempts += 1
        try:
            result = self.sync_fn()
        except Exception as exc:  # noqa: BLE001 - polling must never crash its thread
            if exc.__class__.__name__ == "OperationBusyError":
                self.busy_skips += 1
                return "busy"
            self.errors += 1
            self.last_status = "error"
            self.log.warning("periodic catalog sync failed: %s", exc)
            return "error"
        status = result.get("status") if isinstance(result, dict) else None
        self.last_status = str(status) if status is not None else None
        if status in {"error", "invalid"}:
            self.errors += 1
            return "error"
        self.successes += 1
        return "synced"

    def run_forever(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            if stop_event.wait(self.interval_seconds):
                break
            self.run_once()

    def snapshot(self) -> dict[str, Any]:
        return {
            "interval_seconds": self.interval_seconds,
            "min_gap_seconds": self.min_gap_seconds,
            "attempts": self.attempts,
            "successes": self.successes,
            "errors": self.errors,
            "busy_skips": self.busy_skips,
            "throttled": self.throttled,
            "last_status": self.last_status,
        }


__all__ = [
    "AppUpdateConfig",
    "CatalogPoller",
    "DEFAULT_GITHUB_BRANCH",
    "DEFAULT_GITHUB_CATALOG_PATH",
    "DEFAULT_GITHUB_REPO",
    "DEFAULT_POLL_MINUTES",
    "GitHubCatalogClient",
    "GitHubCatalogConfig",
    "OnlineConfig",
    "OnlineUpdateError",
    "PRIORITIES",
    "effective_auto_sync",
    "probe_github_catalog",
    "probe_supabase_catalog",
    "raw_online_config",
    "resolve_online_config",
    "update_online_config",
    "validate_github_branch",
    "validate_github_path",
    "validate_github_repo",
    "validate_github_url",
    "validate_release_asset_name",
    "validate_supabase_url",
]
