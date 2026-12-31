"""Supabase (PostgREST) catalog synchronisation.

Only the public ``anon`` key is needed on the client because the catalog table
is intended to be read-only under Row Level Security. Publishing uses a
service-role key from a local script and never ships with the app.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from .catalog import CatalogError, ModelCatalog, validate_catalog
from .config import AppPaths
from .fsutil import atomic_write_json

DEFAULT_TABLE = "model_catalog"
DEFAULT_CATALOG_ID = "latest"
MAX_REMOTE_BYTES = 2 * 1024 * 1024
LOCAL_HOSTNAMES = ("127.0.0.1", "localhost", "::1")
_HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+\Z")
_CONFIG_LOCK = threading.RLock()
logger = logging.getLogger("local_ai_hub.supabase_sync")


class SupabaseError(RuntimeError):
    """Raised when Supabase is unreachable or returns an invalid response."""


def validate_supabase_url(url: str) -> None:
    """Reject non-HTTPS, credentialed or non-Supabase endpoints.

    Shared by the HTTP settings route, environment/settings resolution and the
    client constructor so no channel can send the anon key to an arbitrary host.
    """

    if "\\" in url or any(ch.isspace() for ch in url.strip()):
        raise SupabaseError("Supabase URL contains invalid characters")
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
    except ValueError as exc:
        raise SupabaseError("Supabase URL is not a valid URL") from exc
    if parsed.scheme not in {"http", "https"} or not host:
        raise SupabaseError("url must start with http:// or https:// and include a host")
    if parsed.username or parsed.password:
        raise SupabaseError("Supabase URL must not include credentials")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise SupabaseError(
            "Supabase URL must be the project base URL without path, query or fragment (e.g. https://xxxx.supabase.co)"
        )
    authority = parsed.netloc.rsplit("@", 1)[-1]
    try:
        port = parsed.port
    except ValueError as exc:
        raise SupabaseError("Supabase URL port is invalid") from exc
    if authority.endswith(":"):
        raise SupabaseError("Supabase URL port is invalid")
    if host in LOCAL_HOSTNAMES or host == "localhost":
        pass
    elif not _HOSTNAME_RE.fullmatch(host):
        raise SupabaseError("Supabase URL host contains invalid characters or labels")
    elif port not in (None, 443):
        raise SupabaseError("Supabase URL must use the default HTTPS port (443)")
    if parsed.scheme == "http" and host not in LOCAL_HOSTNAMES:
        raise SupabaseError("Supabase URL must use https:// (http:// is only allowed for localhost)")
    is_supabase_host = host == "supabase.co" or host.endswith(".supabase.co")
    # The custom-host escape hatch is for source/development only; frozen
    # bundles always reject non-Supabase (non-localhost) endpoints.
    allow_custom = not _frozen() and os.environ.get("LAH_ALLOW_CUSTOM_SUPABASE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if not is_supabase_host and host not in LOCAL_HOSTNAMES and not allow_custom:
        raise SupabaseError(
            "Supabase URL host must be *.supabase.co (or localhost); "
            "set LAH_ALLOW_CUSTOM_SUPABASE=1 to explicitly allow a self-hosted host"
        )


def _frozen() -> bool:
    """True when running inside a PyInstaller / frozen distributable bundle."""

    return bool(getattr(sys, "frozen", False))


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def network_disabled() -> bool:
    """``LAH_DISABLE_NETWORK=1`` hard-blocks every outbound catalog request."""

    return _env_flag("LAH_DISABLE_NETWORK")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


_JWT_RE = re.compile(r"^eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")


def supabase_auth_headers(key: str, *, secret: bool = False) -> dict[str, str]:
    """Build PostgREST auth headers for legacy JWT keys and new API keys.

    Legacy ``anon`` / ``service_role`` keys are JWTs and are sent both as
    ``apikey`` and as a Bearer token. The new ``sb_public_…`` /
    ``sb_secret_…`` keys are opaque strings: the Supabase gateway only accepts
    them in the ``apikey`` header, so no ``Authorization`` header is added.
    """

    headers = {"apikey": key, "Accept": "application/json"}
    if _JWT_RE.match(key) or not key.startswith("sb_"):
        headers["Authorization"] = f"Bearer {key}"
    return headers


def content_digest(payload: dict[str, Any]) -> str:
    """Stable digest of the catalog's model/category facts.

    Volatile envelope fields such as ``updated_at`` are ignored so a remote
    that only re-publishes the same facts under the same version still counts
    as up to date, while any model/category change is detected even when the
    publisher forgot to bump ``version``.
    """

    canonical = json.dumps(
        {"categories": payload.get("categories"), "models": payload.get("models")},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class SupabaseConfig:
    url: str = ""
    anon_key: str = ""
    table: str = DEFAULT_TABLE
    catalog_id: str = DEFAULT_CATALOG_ID
    timeout_seconds: float = 10.0
    auto_sync: bool = False

    @property
    def configured(self) -> bool:
        return bool(self.url.strip() and self.anon_key.strip())

    def masked(self) -> dict[str, Any]:
        key = self.anon_key.strip()
        masked = ""
        if key:
            masked = key[:6] + "…" + key[-4:] if len(key) > 12 else "••••••"
        return {
            "url": self.url,
            "anon_key_masked": masked,
            "table": self.table,
            "catalog_id": self.catalog_id,
            "auto_sync": self.auto_sync,
            "configured": self.configured,
        }


def _supabase_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def read_settings(paths: AppPaths) -> dict[str, Any]:
    if not paths.settings_file.is_file():
        return {}
    try:
        data = json.loads(paths.settings_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        logger.warning("settings.json unreadable (%s); using defaults", exc)
        return {}
    if not isinstance(data, dict):
        logger.warning("settings.json top-level must be an object; using defaults")
        return {}
    if "supabase" in data and not isinstance(data["supabase"], dict):
        logger.warning("settings.json 'supabase' must be an object; ignoring malformed value")
        data["supabase"] = {}
    return data


def write_settings(paths: AppPaths, data: dict[str, Any]) -> None:
    # Contains the anon key: write atomically and keep it owner-readable only.
    atomic_write_json(paths.settings_file, data, mode=0o600)


def raw_config(paths: AppPaths) -> SupabaseConfig:
    """Read Supabase settings/environment without validating the URL."""

    settings = _supabase_mapping(read_settings(paths).get("supabase"))
    url = str(os.environ.get("SUPABASE_URL") or settings.get("url") or "").strip()
    anon_key = str(
        os.environ.get("SUPABASE_ANON_KEY") or os.environ.get("SUPABASE_KEY") or settings.get("anon_key") or ""
    ).strip()
    table = str(os.environ.get("SUPABASE_TABLE") or settings.get("table") or DEFAULT_TABLE).strip()
    catalog_id = str(os.environ.get("SUPABASE_CATALOG_ID") or settings.get("catalog_id") or DEFAULT_CATALOG_ID).strip()
    auto_sync = str(os.environ.get("SUPABASE_AUTO_SYNC") or settings.get("auto_sync") or "").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    return SupabaseConfig(
        url=url.rstrip("/"),
        anon_key=anon_key,
        table=table,
        catalog_id=catalog_id,
        auto_sync=auto_sync,
    )


def resolve_config(paths: AppPaths) -> SupabaseConfig:
    cfg = raw_config(paths)
    if cfg.url:
        validate_supabase_url(cfg.url)
    return cfg


def update_config(
    paths: AppPaths,
    url: str | None = None,
    anon_key: str | None = None,
    auto_sync: bool | None = None,
    clear_anon_key: bool = False,
    clear_url: bool = False,
) -> SupabaseConfig:
    if url is not None:
        normalized_url = url.strip().rstrip("/")
        if normalized_url:
            validate_supabase_url(normalized_url)
    with _CONFIG_LOCK:
        settings = read_settings(paths)
        current = _supabase_mapping(settings.get("supabase"))
        if clear_url:
            current.pop("url", None)
        elif url is not None:
            current["url"] = normalized_url
        if clear_anon_key:
            current.pop("anon_key", None)
        elif anon_key is not None and anon_key.strip():
            current["anon_key"] = anon_key.strip()
        if auto_sync is not None:
            current["auto_sync"] = bool(auto_sync)
        settings["supabase"] = current
        write_settings(paths, settings)
    return resolve_config(paths)


class SupabaseCatalogClient:
    """Minimal PostgREST reader for the single-row catalog snapshot table."""

    def __init__(
        self,
        config: SupabaseConfig,
        transport: httpx.BaseTransport | None = None,
        client_factory: Callable[..., httpx.Client] | None = None,
    ):
        if not config.configured:
            raise SupabaseError(
                "Supabase 尚未配置：请设置 SUPABASE_URL 与 SUPABASE_ANON_KEY，或在界面「目录同步」中填写"
            )
        if config.url:
            validate_supabase_url(config.url)
        if network_disabled():
            raise SupabaseError("网络访问已通过 LAH_DISABLE_NETWORK 禁用，未发起 Supabase 请求")
        self.config = config
        self.transport = transport
        self.client_factory = client_factory

    def _headers(self) -> dict[str, str]:
        return supabase_auth_headers(self.config.anon_key)

    def fetch_latest(self) -> dict[str, Any]:
        table_path = quote(self.config.table, safe="")
        endpoint = f"{self.config.url}/rest/v1/{table_path}"
        params = {
            "id": f"eq.{self.config.catalog_id}",
            "enabled": "eq.true",
            "select": "id,version,updated_at,payload",
            "limit": "1",
        }
        body = bytearray()
        try:
            if self.client_factory is not None:
                client = self.client_factory(
                    timeout=self.config.timeout_seconds,
                    transport=self.transport,
                    follow_redirects=False,
                )
            else:
                client = httpx.Client(
                    timeout=self.config.timeout_seconds,
                    transport=self.transport,
                    follow_redirects=False,
                )
            with client, client.stream("GET", endpoint, params=params, headers=self._headers()) as response:
                status = response.status_code
                if 300 <= status < 400:
                    raise SupabaseError(f"Supabase 返回重定向（HTTP {status}），已拒绝跟随")
                if status == 404:
                    raise SupabaseError(
                        f"表 '{self.config.table}' 不存在（HTTP 404）。"
                        "请先在 Supabase SQL Editor 执行 scripts/supabase_schema.sql"
                    )
                if status == 401 or status == 403:
                    raise SupabaseError(f"Supabase 拒绝访问（HTTP {status}）：请检查 anon key 与 RLS 只读策略")
                if status >= 400:
                    snippet = bytearray()
                    for chunk in response.iter_bytes():
                        snippet.extend(chunk)
                        if len(snippet) >= 512:
                            break
                    text = bytes(snippet[:200]).decode("utf-8", errors="replace")
                    raise SupabaseError(f"Supabase 返回 HTTP {status}：{text}")
                content_length = response.headers.get("content-length")
                if content_length:
                    try:
                        declared = int(content_length)
                    except ValueError:
                        declared = 0
                    if declared > MAX_REMOTE_BYTES:
                        raise SupabaseError(f"远程目录响应超过 {MAX_REMOTE_BYTES // 1024 // 1024} MB 上限，已拒绝")
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_REMOTE_BYTES:
                        raise SupabaseError(f"远程目录响应超过 {MAX_REMOTE_BYTES // 1024 // 1024} MB 上限，已拒绝")
        except httpx.HTTPError as exc:
            raise SupabaseError(f"无法连接 Supabase：{exc}") from exc

        try:
            rows = json.loads(bytes(body).decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise SupabaseError("Supabase 返回的不是合法 JSON") from exc
        if not isinstance(rows, list) or not rows:
            raise SupabaseError(
                f"目录表 '{self.config.table}' 中没有 id='{self.config.catalog_id}' 的记录；"
                "请先运行 scripts/publish_catalog.py 发布目录"
            )
        row = rows[0] if isinstance(rows[0], dict) else {}
        payload = row.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError as exc:
                raise SupabaseError("payload 不是合法 JSON 字符串") from exc
        if not isinstance(payload, dict):
            raise SupabaseError("远程目录 payload 必须是 JSON 对象")
        issues = validate_catalog(payload, trusted_sources=True)
        if issues:
            raise SupabaseError("远程目录校验失败：" + "; ".join(issues[:5]))
        row_version = row.get("version")
        payload_version = payload.get("version")
        if (
            not isinstance(row_version, int)
            or isinstance(row_version, bool)
            or not isinstance(payload_version, int)
            or isinstance(payload_version, bool)
        ):
            raise SupabaseError("远程目录版本非法：行版本与 payload.version 必须为整数")
        if row_version != payload_version:
            raise SupabaseError(
                f"远程目录版本不一致：行 version={row_version}，payload.version={payload_version}，已拒绝"
            )
        return {
            "id": row.get("id") or self.config.catalog_id,
            "version": row_version,
            "updated_at": row.get("updated_at") or payload.get("updated_at"),
            "payload": payload,
            "fetched_at": _now(),
            "source": f"{self.config.url}/rest/v1/{table_path}",
            "source_type": "supabase",
            "digest": content_digest(payload),
        }


def load_remote_cache(paths: AppPaths) -> dict[str, Any] | None:
    path = paths.remote_catalog_file
    if not path.is_file():
        return None
    try:
        envelope = json.loads(
            path.read_text(encoding="utf-8"),
            parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"non-finite JSON number: {value}")),
        )
    except (OSError, ValueError) as exc:
        logger.warning("remote_catalog.json unreadable (%s); ignoring cached snapshot", exc)
        return None
    if not isinstance(envelope, dict):
        logger.warning("remote_catalog.json top-level must be an object; ignoring cached snapshot")
        return None
    payload = envelope.get("payload")
    if not isinstance(payload, dict) or validate_catalog(payload, trusted_sources=True):
        logger.warning("remote_catalog.json contains an invalid catalog payload; ignoring cached snapshot")
        return None
    if envelope.get("version") != payload.get("version"):
        logger.warning("remote_catalog.json version mismatch; ignoring cached snapshot")
        return None
    # Newer caches carry envelope.digest; verify it when present so a truncated
    # or hand-edited cache cannot masquerade as a synced snapshot.  Legacy
    # caches written before the digest field existed stay valid.
    recorded_digest = envelope.get("digest")
    if recorded_digest is not None and recorded_digest != content_digest(payload):
        logger.warning("remote_catalog.json digest mismatch; ignoring cached snapshot")
        return None
    return envelope


def save_remote_cache(paths: AppPaths, snapshot: dict[str, Any]) -> None:
    atomic_write_json(paths.remote_catalog_file, snapshot)


def catalog_diff(catalog: ModelCatalog, payload: dict[str, Any]) -> dict[str, Any]:
    """Summarise model additions/removals/changes before a remote update."""

    def index(items: list[Any]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for model in items:
            if isinstance(model, dict) and isinstance(model.get("id"), str):
                out[model["id"]] = model
        return out

    old = index(catalog.models())
    raw_new = payload.get("models")
    new = index(raw_new if isinstance(raw_new, list) else [])
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    changed = sorted(mid for mid in set(old) & set(new) if old[mid] != new[mid])

    def sample(items: list[str]) -> list[str]:
        return items[:20]

    return {
        "added_count": len(added),
        "removed_count": len(removed),
        "changed_count": len(changed),
        "added": sample(added),
        "removed": sample(removed),
        "changed": sample(changed),
    }


def apply_snapshot(
    catalog: ModelCatalog,
    paths: AppPaths,
    snapshot: dict[str, Any],
    force: bool = False,
    persist_cache: bool = True,
) -> dict[str, Any]:
    """Apply a validated snapshot if it is newer than the active catalog."""

    payload = snapshot.get("payload")
    remote_version = snapshot.get("version")
    payload_version = payload.get("version") if isinstance(payload, dict) else None
    current_version = catalog.version
    if (
        not isinstance(remote_version, int)
        or isinstance(remote_version, bool)
        or not isinstance(payload_version, int)
        or isinstance(payload_version, bool)
        or remote_version != payload_version
    ):
        return {
            "status": "invalid",
            "updated": False,
            "message": f"快照版本不一致或非法：version={remote_version!r}，payload.version={payload_version!r}",
            "local_version": current_version,
            "remote_version": remote_version if isinstance(remote_version, int) else 0,
        }
    if remote_version < current_version:
        return {
            "status": "stale",
            "updated": False,
            "message": f"远程目录 v{remote_version} 旧于本地 v{current_version}，已忽略（防止回滚）",
            "local_version": current_version,
            "remote_version": remote_version,
        }
    if remote_version == current_version and not force:
        local_digest = content_digest(catalog.data)
        remote_digest = content_digest(payload) if isinstance(payload, dict) else ""
        if remote_digest == local_digest:
            return {
                "status": "up_to_date",
                "updated": False,
                "message": f"目录已是最新（v{current_version}，{catalog.updated_at}）",
                "local_version": current_version,
                "remote_version": remote_version,
                "content_changed": False,
                "digest": remote_digest,
            }
        # Same version number but the model facts differ: refresh the local
        # snapshot so the UI never keeps stale facts for the same version.
    if not isinstance(payload, dict):
        return {
            "status": "invalid",
            "updated": False,
            "message": "远程目录 payload 必须是 JSON 对象",
            "local_version": current_version,
            "remote_version": remote_version,
        }
    issues = validate_catalog(payload, trusted_sources=True)
    if issues:
        return {
            "status": "invalid",
            "updated": False,
            "message": "远程目录校验失败：" + "; ".join(issues[:5]),
            "local_version": current_version,
            "remote_version": remote_version,
        }
    changes = catalog_diff(catalog, payload)
    same_version = remote_version == current_version
    remote_digest = content_digest(payload)
    envelope = dict(snapshot)
    envelope.setdefault("fetched_at", _now())
    envelope.setdefault("source_type", snapshot.get("source_type") or "remote")
    envelope["digest"] = remote_digest
    envelope["changes"] = changes
    envelope["applied_at"] = _now()
    # Persist the snapshot before mutating memory: if the disk write fails the
    # in-memory catalog stays at the old version and nothing diverges silently.
    # Startup cache restoration skips the rewrite because the file is already there.
    if persist_cache:
        try:
            save_remote_cache(paths, envelope)
        except OSError as exc:
            return {
                "status": "error",
                "updated": False,
                "message": f"无法写入远程目录缓存：{exc}",
                "local_version": current_version,
                "remote_version": remote_version,
            }
    try:
        catalog.replace(payload)
    except CatalogError as exc:
        return {
            "status": "invalid",
            "updated": False,
            "message": str(exc),
            "local_version": current_version,
            "remote_version": remote_version,
        }
    if same_version:
        message = f"目录内容已更新（仍为 v{remote_version}，{snapshot.get('updated_at') or catalog.updated_at}）"
    else:
        message = (
            f"目录已从 v{current_version} 更新到 v{remote_version}"
            f"（{snapshot.get('updated_at') or catalog.updated_at}）"
        )
    return {
        "status": "updated",
        "updated": True,
        "message": message,
        "local_version": remote_version,
        "remote_version": remote_version,
        "updated_at": snapshot.get("updated_at") or catalog.updated_at,
        "source": snapshot.get("source"),
        "source_type": snapshot.get("source_type") or "remote",
        "content_changed": same_version,
        "digest": remote_digest,
        "changes": changes,
    }
