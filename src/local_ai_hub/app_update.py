"""Application self-update checks and verified downloads.

Two release sources are supported and both are queried on every check:

* Supabase PostgREST table ``public.app_release`` (single enabled row per
  channel holding version / notes / download_url / sha256 / published_at).
* GitHub Releases (``/repos/{repo}/releases/latest``): tag → version, release
  notes, ``.exe`` asset, size and SHA-256 (asset digest, ``.sha256`` sidecar or
  a hash written in the release notes).

Downloaded installers are written to ``<data_dir>/updates`` over HTTPS only,
verified against the remote SHA-256 when one is provided, and never replace
the running executable silently: ``install_app_update`` requires explicit
``confirm=True`` (and ``allow_unverified=True`` when the release publishes no
SHA-256) and only schedules a helper script that runs after the app exits.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, unquote, urljoin, urlsplit

import httpx

from .config import APP_NAME, APP_VERSION, AppPaths
from .fsutil import atomic_write_json
from .online_update import (
    DEFAULT_GITHUB_REPO,
    OnlineConfig,
    OnlineUpdateError,
    _env_flag,
    _validate_identifier,
    resolve_online_config,
    validate_github_repo,
    validate_github_url,
    validate_manifest_url,
)
from .security.integrity import (
    SIGNATURE_SUFFIX,
    verify_release_bytes_signature,
    verify_release_file_signature,
)
from .security.runtime_state import integrity_compromised
from .supabase_sync import (
    MAX_REMOTE_BYTES,
    SupabaseConfig,
    SupabaseError,
    _now,
    network_disabled,
    resolve_config,
    supabase_auth_headers,
    validate_supabase_url,
)
from .winproc import hidden_subprocess_kwargs

UPDATE_STATE_FILE = "app_update_state.json"
UPDATES_DIR_NAME = "updates"
DEFAULT_RELEASE_TABLE = "app_release"
DEFAULT_RELEASE_CHANNEL = "latest"
MAX_RELEASE_NOTES = 12000
MAX_APP_UPDATE_BYTES = 300 * 1024 * 1024
MAX_SHA_SIDECAR_BYTES = 64 * 1024
MAX_MANIFEST_BYTES = 256 * 1024
MANIFEST_SCHEMA = 1
DOWNLOAD_TIMEOUT_SECONDS = 60.0
DOWNLOAD_MAX_SECONDS = 1800
CURL_STALL_SECONDS = 30
CURL_MIN_SPEED_BYTES = 8192
DOWNLOAD_MAX_RETRIES = 1
HEALTH_CHECK_TIMEOUT_SECONDS = 45
ROLLBACK_DIR_NAME = "rollback"
PENDING_UPDATE_FILE = "pending.txt"
ALLOWED_PACKAGE_SUFFIXES = (".exe", ".msi", ".zip", ".7z")
#: How long a cached status snapshot stays considered fresh by the status endpoint.
STATUS_CACHE_TTL_SECONDS = 300.0
#: Minimum gap between two throttled background refresh attempts from the status endpoint.
STATUS_REFRESH_THROTTLE_SECONDS = 120.0
GITHUB_DOWNLOAD_HOSTS = (
    "github.com",
    "www.github.com",
    "api.github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
)

_VERSION_RE = re.compile(
    r"^[vV]?(\d+)\.(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-_.]?((?:a|alpha|b|beta|rc|pre|preview))\.?(\d*))?\Z",
    re.IGNORECASE,
)
_STAGE_RANK = {"a": 1, "alpha": 1, "b": 2, "beta": 2, "rc": 3, "pre": 3, "preview": 3}
_HEX64_RE = re.compile(r"\b([0-9a-fA-F]{64})\b")
_HEX128_RE = re.compile(r"\b([0-9a-fA-F]{128})\b")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._+\-\u4e00-\u9fff]{1,120}\Z")
logger = logging.getLogger("local_ai_hub.app_update")

#: Epoch timestamp of the last throttled background refresh triggered by the
#: status endpoint; kept in-process so repeat calls do not hammer the release sources.
_last_status_refresh_epoch: float = 0.0


def _checked_at_epoch(value: Any) -> float | None:
    """Parse an ISO ``checked_at`` timestamp into a POSIX epoch, or ``None``."""

    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


class AppUpdateError(RuntimeError):
    """Raised when checking, downloading or installing an app update fails."""


def _frozen() -> bool:
    """True when running inside a PyInstaller / frozen distributable bundle."""

    return bool(getattr(sys, "frozen", False))


# ------------------------------------------------------------------- versions
def normalize_version(value: Any) -> str:
    text = str(value or "").strip()
    if text[:1] in {"v", "V"}:
        text = text[1:]
    return text


def parse_version(value: Any) -> tuple[int, int, int, int, int, int] | None:
    """Parse ``v0.12.0`` / ``0.12`` / ``0.12.0-beta.1`` into a sortable tuple.

    Final releases sort above pre-releases of the same numeric version
    (stage rank 9 vs 1-3), so ``0.12.0-rc1 < 0.12.0``.
    """

    match = _VERSION_RE.fullmatch(str(value or "").strip())
    if not match:
        return None
    major = int(match.group(1))
    minor = int(match.group(2))
    patch = int(match.group(3) or 0)
    build = int(match.group(4) or 0)
    stage_raw = match.group(5)
    if stage_raw is None:
        return (major, minor, patch, build, 9, 0)
    stage = _STAGE_RANK.get(stage_raw.lower(), 3)
    stage_num = int(match.group(6) or 0)
    return (major, minor, patch, build, stage, stage_num)


def compare_versions(remote: Any, local: Any) -> int | None:
    remote_t = parse_version(remote)
    local_t = parse_version(local)
    if remote_t is None or local_t is None:
        return None
    return (remote_t > local_t) - (remote_t < local_t)


def is_newer_version(remote: Any, local: Any) -> bool:
    """True only when ``remote`` is strictly newer than ``local``."""

    return compare_versions(remote, local) == 1


def normalize_sha256(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text.startswith("sha256:"):
        text = text[len("sha256:") :]
    if not text:
        return ""
    if not re.fullmatch(r"[0-9a-f]{64}", text):
        raise AppUpdateError("SHA-256 格式非法：必须是 64 位十六进制字符串")
    return text


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ----------------------------------------------------------------- state files
def update_state_file(paths: AppPaths) -> Path:
    return paths.data_dir / UPDATE_STATE_FILE


def updates_dir(paths: AppPaths) -> Path:
    return paths.data_dir / UPDATES_DIR_NAME


def load_update_state(paths: AppPaths) -> dict[str, Any]:
    path = update_state_file(paths)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        logger.warning("app_update_state.json unreadable (%s); ignoring", exc)
        return {}
    if not isinstance(data, dict):
        return {}
    return data


def save_update_state(paths: AppPaths, state: dict[str, Any]) -> None:
    try:
        atomic_write_json(update_state_file(paths), state)
    except OSError as exc:
        logger.warning("failed to persist app_update_state.json: %s", exc)


# ------------------------------------------------------------- download URLs
def validate_download_url(url: str, *, label: str = "更新包下载地址", allow_custom_hosts: bool = False) -> str:
    """Reject non-HTTPS, credentialed or unexpected-host download URLs."""

    value = str(url or "").strip()
    if not value:
        raise AppUpdateError(f"{label} 为空")
    if "\\" in value or any(ch.isspace() for ch in value) or any(ord(ch) < 32 for ch in value):
        raise AppUpdateError(f"{label} 包含非法字符")
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError as exc:
        raise AppUpdateError(f"{label} 不是合法 URL") from exc
    if parsed.scheme != "https":
        raise AppUpdateError(f"{label} 必须使用 https://（已拒绝 {parsed.scheme or '无协议'} 地址）")
    if not host or parsed.username or parsed.password:
        raise AppUpdateError(f"{label} 必须包含主机且不能带凭据")
    if port not in (None, 443):
        raise AppUpdateError(f"{label} 只允许默认 HTTPS 端口（443）")
    allowed = (
        allow_custom_hosts
        or host in GITHUB_DOWNLOAD_HOSTS
        or host.endswith(".supabase.co")
        or (not _frozen() and _env_flag("LAH_ALLOW_CUSTOM_UPDATE_HOST"))
    )
    if not allowed:
        raise AppUpdateError(
            f"{label} 主机 {host} 不在允许列表（GitHub 或 *.supabase.co；签名清单镜像可用配置显式启用）"
        )
    return value


def _manifest_signature_url(manifest_url: str) -> str:
    """Return the detached ``latest.json.sig`` URL beside a manifest URL."""

    parts = urlsplit(manifest_url)
    return parts._replace(path=f"{parts.path}.sig").geturl()


def manifest_download_urls(manifest: dict[str, Any]) -> list[str]:
    """Extract and validate the package download URL list from a manifest."""

    raw: list[Any]
    if isinstance(manifest.get("download_urls"), list):
        raw = list(manifest["download_urls"])
    elif manifest.get("download_url"):
        raw = [manifest["download_url"]]
    else:
        raw = []
    urls: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        try:
            url = validate_download_url(item, label="清单中的下载地址", allow_custom_hosts=True)
        except AppUpdateError:
            continue
        if url not in urls:
            urls.append(url)
    return urls


def candidate_from_manifest(
    manifest: Any,
    *,
    manifest_bytes: bytes,
    manifest_url: str,
    signature_hex: str,
) -> dict[str, Any]:
    """Validate a signed ``latest.json`` payload and build a release candidate."""

    if not verify_release_bytes_signature(manifest_bytes, signature_hex):
        raise AppUpdateError("更新清单 Ed25519 签名校验失败：已拒绝该清单；当前版本未受影响")
    if not isinstance(manifest, dict):
        raise AppUpdateError("更新清单格式非法：顶层必须是 JSON 对象")
    schema = manifest.get("schema", MANIFEST_SCHEMA)
    if schema != MANIFEST_SCHEMA:
        raise AppUpdateError(f"更新清单 schema 不受支持：{schema!r}")
    version = normalize_version(manifest.get("version") or "")
    if parse_version(version) is None:
        raise AppUpdateError(f"更新清单版本号非法：{manifest.get('version')!r}")
    package = manifest.get("package")
    if not isinstance(package, dict):
        raise AppUpdateError("更新清单缺少 package 对象（文件名/大小/SHA-256/签名）")
    asset_name = str(package.get("name") or package.get("asset_name") or package.get("filename") or "").strip()
    if not asset_name or not _SAFE_FILENAME_RE.fullmatch(asset_name) or not asset_name.lower().endswith(".exe"):
        raise AppUpdateError("更新清单 package.name 非法（必须是安全的 .exe 文件名）")
    size_raw = package.get("size", package.get("size_bytes"))
    if isinstance(size_raw, bool) or not isinstance(size_raw, int) or size_raw <= 0:
        raise AppUpdateError("更新清单 package.size 必须是正整数（字节）")
    if size_raw > MAX_APP_UPDATE_BYTES:
        raise AppUpdateError(f"更新清单 package.size 超过上限（{MAX_APP_UPDATE_BYTES // 1024 // 1024} MB）")
    sha256 = normalize_sha256(package.get("sha256") or "")
    if not sha256:
        raise AppUpdateError("更新清单 package.sha256 缺失或非法")
    package_sig = _parse_release_signature(str(package.get("signature") or ""))
    if not package_sig:
        raise AppUpdateError("更新清单 package.signature 缺失或非法（需要 Ed25519 签名）")
    urls = manifest_download_urls(manifest)
    if not urls:
        raise AppUpdateError("更新清单未提供合法的 https 下载地址（download_urls/download_url）")
    published_at = str(manifest.get("published_at") or "") or None
    notes = str(manifest.get("notes") or "")[:MAX_RELEASE_NOTES]
    release_url = str(manifest.get("release_url") or "").strip()
    if release_url:
        try:
            release_url = validate_github_url(release_url, label="Release 页面地址")
        except OnlineUpdateError:
            release_url = ""
    min_version = normalize_version(manifest.get("min_version") or "") if manifest.get("min_version") else ""
    min_version_valid = bool(min_version and parse_version(min_version) is not None)
    below_minimum = bool(
        min_version_valid
        and parse_version(APP_VERSION) is not None
        and compare_versions(APP_VERSION, min_version) == -1
    )
    package_kind = str(package.get("kind") or "").strip().lower()
    if package_kind not in {"setup", "exe"}:
        package_kind = "setup" if _is_setup_asset(asset_name) else "exe"
    candidate: dict[str, Any] = {
        "version": version,
        "raw_version": f"v{version}",
        "source": "manifest",
        "source_label": "签名更新清单",
        "title": str(manifest.get("title") or f"Local AI Hub {version}"),
        "notes": notes,
        "published_at": published_at,
        "release_url": release_url,
        "asset_name": asset_name,
        "package_kind": package_kind,
        "size_bytes": size_raw,
        "sha256": sha256,
        "sha256_provided": True,
        "sha256_source": "manifest",
        "signature": package_sig,
        "signature_provided": True,
        "signature_source": "manifest",
        "signature_url": "",
        "prerelease": bool(manifest.get("prerelease", False)),
        "tag": str(manifest.get("tag") or f"v{version}"),
        "repo": str(manifest.get("repo") or DEFAULT_GITHUB_REPO),
        "download_url": urls[0],
        "download_urls": urls,
        "downloadable": True,
        "download_error": None,
        "manifest_url": manifest_url,
        "manifest_schema": MANIFEST_SCHEMA,
        "manifest_signature_valid": True,
        "min_version": min_version if min_version_valid else "",
        "below_min_version": below_minimum,
    }
    if below_minimum:
        candidate["downloadable"] = False
        candidate["download_error"] = (
            f"当前版本 v{APP_VERSION} 低于该更新要求的最低版本 v{min_version}，请从 Release 页面手动下载完整安装包"
        )
    return _compare_candidate(candidate)


def _candidate_download_fields(download_url: str, *, source_label: str) -> dict[str, Any]:
    """Validate a candidate download URL at check time without failing the check."""

    url = str(download_url or "").strip()
    if not url:
        return {"download_url": "", "downloadable": False, "download_error": f"{source_label} 未提供安装包下载地址"}
    try:
        validate_download_url(url)
    except AppUpdateError as exc:
        return {"download_url": "", "downloadable": False, "download_error": str(exc)}
    return {"download_url": url, "downloadable": True, "download_error": None}


def _compare_candidate(candidate: dict[str, Any], local_version: str | None = None) -> dict[str, Any]:
    if local_version is None:
        # Resolve at call time so the comparison always reflects the running build.
        local_version = APP_VERSION
    comparison = compare_versions(candidate.get("version"), local_version)
    if comparison is None:
        candidate["comparison"] = "unknown"
        candidate["update_available"] = False
    elif comparison > 0:
        candidate["comparison"] = "newer"
        candidate["update_available"] = True
    elif comparison == 0:
        candidate["comparison"] = "same"
        candidate["update_available"] = False
    else:
        candidate["comparison"] = "older"
        candidate["update_available"] = False
    return candidate


# ----------------------------------------------------------- Supabase releases
class SupabaseReleaseClient:
    """Read the latest enabled row from ``public.app_release``."""

    def __init__(
        self,
        config: SupabaseConfig,
        *,
        table: str = DEFAULT_RELEASE_TABLE,
        channel: str = DEFAULT_RELEASE_CHANNEL,
        transport: httpx.BaseTransport | None = None,
        client_factory: Callable[..., httpx.Client] | None = None,
    ):
        if not config.configured:
            raise SupabaseError("Supabase 尚未配置：请设置项目 URL 与 publishable/anon key")
        if config.url:
            validate_supabase_url(config.url)
        if network_disabled():
            raise SupabaseError("网络访问已通过 LAH_DISABLE_NETWORK 禁用，未发起 Supabase 请求")
        self.config = config
        self.table = _validate_identifier(str(table or DEFAULT_RELEASE_TABLE), "app_update.table")
        self.channel = str(channel or DEFAULT_RELEASE_CHANNEL).strip() or DEFAULT_RELEASE_CHANNEL
        self.transport = transport
        self.client_factory = client_factory

    def fetch_latest(self) -> dict[str, Any]:
        table_path = quote(self.table, safe="")
        endpoint = f"{self.config.url}/rest/v1/{table_path}"
        params = {"id": f"eq.{self.channel}", "enabled": "eq.true", "select": "*", "limit": "1"}
        headers = supabase_auth_headers(self.config.anon_key)
        body = bytearray()
        limit = min(MAX_REMOTE_BYTES, 256 * 1024)
        try:
            if self.client_factory is not None:
                client = self.client_factory(
                    timeout=self.config.timeout_seconds,
                    transport=self.transport,
                    follow_redirects=False,
                )
            else:
                client = httpx.Client(
                    timeout=self.config.timeout_seconds, transport=self.transport, follow_redirects=False
                )
            with client, client.stream("GET", endpoint, params=params, headers=headers) as response:
                status = response.status_code
                if 300 <= status < 400:
                    raise SupabaseError(f"Supabase 返回重定向（HTTP {status}），已拒绝跟随")
                if status == 404:
                    raise SupabaseError(
                        f"表 '{self.table}' 不存在（HTTP 404）。"
                        "请在 Supabase SQL Editor 执行最新 scripts/supabase_schema.sql（包含 app_release 表）"
                    )
                if status in (401, 403):
                    raise SupabaseError(
                        f"Supabase 拒绝访问（HTTP {status}）："
                        "请检查 publishable/anon key 与 app_release 的 RLS 只读策略"
                    )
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
                    if declared > limit:
                        raise SupabaseError("app_release 记录响应超过大小上限，已拒绝")
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > limit:
                        raise SupabaseError("app_release 记录响应超过大小上限，已拒绝")
        except httpx.HTTPError as exc:
            raise SupabaseError(f"无法连接 Supabase：{exc}") from exc
        try:
            rows = json.loads(bytes(body).decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise SupabaseError("Supabase 返回的不是合法 JSON") from exc
        if not isinstance(rows, list) or not rows:
            raise SupabaseError(
                f"app_release 表中没有 id='{self.channel}' 的启用记录；请先运行 scripts/publish_release.py 发布版本"
            )
        row = rows[0] if isinstance(rows[0], dict) else {}
        return candidate_from_supabase_row(row)


def candidate_from_supabase_row(row: dict[str, Any]) -> dict[str, Any]:
    raw_version = str(row.get("version") or "").strip()
    if parse_version(raw_version) is None:
        raise SupabaseError(f"app_release.version 不是合法版本号：{raw_version!r}")
    version = normalize_version(raw_version)
    notes = str(row.get("notes") or "")[:MAX_RELEASE_NOTES]
    sha_raw = row.get("sha256")
    try:
        sha256 = normalize_sha256(sha_raw) if sha_raw else ""
    except AppUpdateError as exc:
        raise SupabaseError(f"app_release.sha256 非法：{exc}") from exc
    release_url = str(row.get("release_url") or "").strip()
    if release_url:
        try:
            validate_download_url(release_url, label="Release 页面地址")
        except AppUpdateError:
            release_url = ""
    size_raw = row.get("size_bytes")
    size_bytes = size_raw if isinstance(size_raw, int) and not isinstance(size_raw, bool) and size_raw > 0 else None
    asset_name = str(row.get("asset_name") or "").strip()
    dl_fields = _candidate_download_fields(str(row.get("download_url") or ""), source_label="Supabase app_release")
    candidate: dict[str, Any] = {
        "version": version,
        "raw_version": raw_version,
        "source": "supabase",
        "source_label": f"Supabase {DEFAULT_RELEASE_TABLE}",
        "title": str(row.get("title") or f"Local AI Hub v{version}"),
        "notes": notes,
        "published_at": str(row.get("published_at") or row.get("updated_at") or "") or None,
        "release_url": release_url,
        "asset_name": asset_name,
        "package_kind": "setup" if _is_setup_asset(asset_name) else "exe",
        "size_bytes": size_bytes,
        "sha256": sha256,
        "sha256_provided": bool(sha256),
        "prerelease": bool(row.get("prerelease")),
        "tag": str(row.get("version") or ""),
    }
    candidate.update(dl_fields)
    return _compare_candidate(candidate)


# ------------------------------------------------------------- GitHub releases
def _github_release_api_headers() -> dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"LocalAIHub/{APP_VERSION}",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _new_client(
    transport: httpx.BaseTransport | None,
    client_factory: Callable[..., httpx.Client] | None,
    timeout: float,
) -> httpx.Client:
    if client_factory is not None:
        return client_factory(timeout=timeout, transport=transport, follow_redirects=False)
    return httpx.Client(timeout=timeout, transport=transport, follow_redirects=False)


def _fetch_bytes_url(
    url: str,
    *,
    transport: httpx.BaseTransport | None,
    client_factory: Callable[..., httpx.Client] | None,
    timeout: float,
    max_bytes: int = MAX_SHA_SIDECAR_BYTES,
    allow_custom_hosts: bool = False,
    label: str = "校验文件",
) -> bytes:
    current = validate_download_url(url, label=f"{label}下载地址", allow_custom_hosts=allow_custom_hosts)
    for _hop in range(4):
        location = ""
        body = bytearray()
        try:
            client = _new_client(transport, client_factory, timeout)
            with (
                client,
                client.stream(
                    "GET", current, headers={"User-Agent": f"LocalAIHub/{APP_VERSION}", "Accept": "*/*"}
                ) as response,
            ):
                status = response.status_code
                if status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location") or ""
                    if not location:
                        raise AppUpdateError(f"{label}下载返回重定向但缺少 Location")
                elif status >= 400:
                    raise AppUpdateError(f"{label}下载失败（HTTP {status}）")
                else:
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            raise AppUpdateError(f"{label}超过大小上限，已拒绝")
        except httpx.HTTPError as exc:
            raise AppUpdateError(f"{label}下载失败：{exc}") from exc
        if location:
            current = validate_download_url(
                urljoin(current, location), label=f"{label}重定向目标", allow_custom_hosts=allow_custom_hosts
            )
            continue
        return bytes(body)
    raise AppUpdateError(f"{label}下载重定向次数过多，已拒绝")


def _fetch_text_url(
    url: str,
    *,
    transport: httpx.BaseTransport | None,
    client_factory: Callable[..., httpx.Client] | None,
    timeout: float,
    max_bytes: int = MAX_SHA_SIDECAR_BYTES,
    allow_custom_hosts: bool = False,
) -> str:
    raw = _fetch_bytes_url(
        url,
        transport=transport,
        client_factory=client_factory,
        timeout=timeout,
        max_bytes=max_bytes,
        allow_custom_hosts=allow_custom_hosts,
        label="校验文件",
    )
    return raw.decode("utf-8", errors="replace")


def _extract_sha256_from_text(text: str, *, preferred_name: str = "") -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if preferred_name:
        lowered = preferred_name.lower()
        for line in lines:
            if lowered in line.lower():
                match = _HEX64_RE.search(line)
                if match:
                    return match.group(1).lower()
    for line in lines:
        match = _HEX64_RE.search(line)
        if match:
            return match.group(1).lower()
    return ""


def _parse_release_signature(text: str) -> str:
    """Extract a 128-hex Ed25519 signature from a sidecar text, or ``""``."""

    match = _HEX128_RE.search(str(text or ""))
    return match.group(1).lower() if match else ""


def _extract_sha256_from_notes(notes: str, exe_name: str) -> str:
    if not notes:
        return ""
    for line in notes.splitlines():
        lowered = line.lower()
        if "sha256" in lowered or (exe_name and exe_name.lower() in lowered):
            match = _HEX64_RE.search(line)
            if match:
                return match.group(1).lower()
    match = re.search(r"sha-?256[^\n]{0,48}?\b([0-9a-fA-F]{64})\b", notes, re.IGNORECASE)
    if match:
        return match.group(1).lower()
    return ""


def _is_setup_asset(name: str) -> bool:
    low = str(name or "").strip().lower()
    return low.startswith("localaihub-setup-") or "-setup-" in low


def _is_setup_record(record: dict[str, Any] | None) -> bool:
    if not isinstance(record, dict):
        return False
    if record.get("package_kind") == "setup":
        return True
    for key in ("asset_name", "filename", "path"):
        if record.get(key) and _is_setup_asset(Path(str(record[key])).name):
            return True
    return False


def _best_effort_chmod(path: Path, mode: int) -> None:
    with contextlib.suppress(OSError):
        path.chmod(mode)


def _cleanup_staging(staging_dir: Path) -> None:
    with contextlib.suppress(OSError):
        if staging_dir.is_dir():
            shutil.rmtree(staging_dir)


def _stage_verified_package(paths: AppPaths, source: Path, *, verified_sha: str) -> Path:
    """Copy a signature/sha-verified package into a private staging directory.

    The copy is re-hashed after staging: a mismatch between the original
    download and the staged copy aborts the install.  The staging directory
    lives under ``<data_dir>/updates/staging`` and is removed on failure.
    """

    token = secrets.token_urlsafe(16)
    staging_dir = (paths.data_dir / UPDATES_DIR_NAME / "staging" / token).resolve()
    try:
        staging_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        staging_dir = (paths.data_dir / UPDATES_DIR_NAME / "staging" / f"{token}-{secrets.token_urlsafe(6)}").resolve()
        staging_dir.mkdir(parents=True, exist_ok=False)
    _best_effort_chmod(staging_dir, 0o700)
    staging_path = staging_dir / source.name
    try:
        shutil.copy2(source, staging_path)
        _best_effort_chmod(staging_path, 0o600)
        if sha256_file(staging_path) != verified_sha:
            raise AppUpdateError("暂存副本 SHA-256 与校验值不一致，已拒绝安装")
    except (OSError, AppUpdateError):
        _cleanup_staging(staging_dir)
        raise
    return staging_path


def _pick_exe_asset(assets: list[Any]) -> dict[str, Any] | None:
    exe_assets = [a for a in assets if isinstance(a, dict) and str(a.get("name") or "").lower().endswith(".exe")]
    if not exe_assets:
        return None
    # v0.13.0+: release ships the Inno Setup installer as the primary .exe.
    for asset in exe_assets:
        if _is_setup_asset(str(asset.get("name") or "")):
            return asset
    for asset in exe_assets:
        if str(asset.get("name") or "").lower() == "localaihub.exe":
            return asset
    return exe_assets[0]


def candidate_from_github_release(
    release: dict[str, Any],
    *,
    repo: str,
    transport: httpx.BaseTransport | None = None,
    client_factory: Callable[..., httpx.Client] | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    tag = str(release.get("tag_name") or "").strip()
    if parse_version(tag) is None:
        raise AppUpdateError(f"GitHub Release 的 tag 无法解析为版本号：{tag!r}")
    version = normalize_version(tag)
    title = str(release.get("name") or tag)
    notes = str(release.get("body") or "")[:MAX_RELEASE_NOTES]
    published_at = str(release.get("published_at") or release.get("created_at") or "") or None
    html_url = str(release.get("html_url") or "").strip()
    if html_url:
        try:
            release_url = validate_github_url(html_url, label="Release 页面地址")
        except OnlineUpdateError:
            release_url = ""
    else:
        release_url = ""
    if not release_url:
        release_url = f"https://github.com/{repo}/releases/tag/{quote(tag, safe='')}"

    raw_assets = release.get("assets")
    assets: list[Any] = raw_assets if isinstance(raw_assets, list) else []
    exe = _pick_exe_asset([a for a in assets if isinstance(a, dict)])
    sha256 = ""
    dl_fields: dict[str, Any]
    size_bytes: int | None = None
    asset_name = ""
    sha_source = ""
    signature = ""
    signature_provided = False
    signature_source = ""
    signature_url = ""
    if exe is None:
        dl_fields = {
            "download_url": "",
            "downloadable": False,
            "download_error": "该 GitHub Release 没有附带 .exe 资产，请打开 Release 页面或 Release 附件手动下载",
        }
    else:
        asset_name = str(exe.get("name") or "")
        raw_dl = str(exe.get("browser_download_url") or "").strip()
        try:
            validated_dl = validate_download_url(raw_dl)
            dl_fields = {"download_url": validated_dl, "downloadable": True, "download_error": None}
        except AppUpdateError as exc:
            dl_fields = {"download_url": "", "downloadable": False, "download_error": str(exc)}
        size_raw = exe.get("size")
        size_bytes = size_raw if isinstance(size_raw, int) and not isinstance(size_raw, bool) and size_raw > 0 else None
        digest = str(exe.get("digest") or "").strip().lower()
        if digest.startswith("sha256:"):
            try:
                sha256 = normalize_sha256(digest)
                sha_source = "asset_digest"
            except AppUpdateError:
                sha256 = ""
        if not sha256:
            sidecar_names = {
                f"{asset_name}.sha256".lower(),
                f"{Path(asset_name).stem}.sha256".lower(),
                "sha256sums",
                "sha256sums.txt",
                "sha256sum.txt",
            }
            sidecar = next(
                (a for a in assets if isinstance(a, dict) and str(a.get("name") or "").lower() in sidecar_names),
                None,
            )
            if sidecar is not None:
                sidecar_url = str(sidecar.get("browser_download_url") or "").strip()
                try:
                    text = _fetch_text_url(
                        sidecar_url,
                        transport=transport,
                        client_factory=client_factory,
                        timeout=timeout,
                    )
                except AppUpdateError as exc:
                    logger.warning("failed to fetch SHA-256 sidecar %s: %s", sidecar.get("name"), exc)
                else:
                    sha256 = _extract_sha256_from_text(text, preferred_name=asset_name)
                    if sha256:
                        sha_source = "sidecar"
        if not sha256:
            notes_hash = _extract_sha256_from_notes(notes, asset_name)
            if notes_hash:
                sha256 = notes_hash
                sha_source = "release_notes"
        # Detached Ed25519 signature sidecar: ``{asset}.sig`` / ``{stem}.sig``.
        # Releases without a matching .sig asset make no extra request.
        sig_sidecar_names = {
            f"{asset_name}{SIGNATURE_SUFFIX}".lower(),
            f"{Path(asset_name).stem}{SIGNATURE_SUFFIX}".lower(),
        }
        sig_sidecar = next(
            (a for a in assets if isinstance(a, dict) and str(a.get("name") or "").lower() in sig_sidecar_names),
            None,
        )
        if sig_sidecar is not None:
            raw_sig_url = str(sig_sidecar.get("browser_download_url") or "").strip()
            try:
                signature_url = validate_download_url(raw_sig_url, label="更新签名下载地址")
            except AppUpdateError as exc:
                logger.warning("failed to validate signature sidecar %s: %s", sig_sidecar.get("name"), exc)
                signature_url = ""
            if signature_url:
                try:
                    sig_text = _fetch_text_url(
                        signature_url,
                        transport=transport,
                        client_factory=client_factory,
                        timeout=timeout,
                    )
                except AppUpdateError as exc:
                    logger.warning("failed to fetch signature sidecar %s: %s", sig_sidecar.get("name"), exc)
                else:
                    signature = _parse_release_signature(sig_text)
                    if signature:
                        signature_provided = True
                        signature_source = "sidecar"

    candidate: dict[str, Any] = {
        "version": version,
        "raw_version": tag,
        "source": "github",
        "source_label": "GitHub Releases",
        "title": title,
        "notes": notes,
        "published_at": published_at,
        "release_url": release_url,
        "asset_name": asset_name,
        "package_kind": "setup" if _is_setup_asset(asset_name) else "exe",
        "size_bytes": size_bytes,
        "sha256": sha256,
        "sha256_provided": bool(sha256),
        "sha256_source": sha_source,
        "signature": signature,
        "signature_provided": signature_provided,
        "signature_source": signature_source,
        "signature_url": signature_url,
        "prerelease": bool(release.get("prerelease")),
        "tag": tag,
        "repo": repo,
    }
    candidate.update(dl_fields)
    return _compare_candidate(candidate)


def fetch_github_release(
    repo: str,
    *,
    transport: httpx.BaseTransport | None = None,
    client_factory: Callable[..., httpx.Client] | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Fetch ``/releases/latest`` for ``repo`` and return a validated candidate."""

    repo_value = validate_github_repo(repo)
    if network_disabled():
        raise AppUpdateError("网络访问已通过 LAH_DISABLE_NETWORK 禁用，未发起 GitHub 请求")
    url = f"https://api.github.com/repos/{repo_value}/releases/latest"
    body = bytearray()
    try:
        client = _new_client(transport, client_factory, timeout)
        with client, client.stream("GET", url, headers=_github_release_api_headers()) as response:
            status = response.status_code
            if 300 <= status < 400:
                raise AppUpdateError(f"GitHub 返回重定向（HTTP {status}），已拒绝跟随")
            if status == 404:
                raise AppUpdateError(f"GitHub 仓库 {repo_value} 还没有已发布的 Release（HTTP 404）")
            if status in (403, 429):
                raise AppUpdateError(
                    f"GitHub 拒绝访问或触发限流（HTTP {status}）；未登录 API 限额为每小时 60 次，请稍后重试"
                )
            if status >= 400:
                snippet = bytearray()
                for chunk in response.iter_bytes():
                    snippet.extend(chunk)
                    if len(snippet) >= 512:
                        break
                text = bytes(snippet[:200]).decode("utf-8", errors="replace")
                raise AppUpdateError(f"GitHub 返回 HTTP {status}：{text}")
            content_length = response.headers.get("content-length")
            if content_length:
                try:
                    declared = int(content_length)
                except ValueError:
                    declared = 0
                if declared > MAX_REMOTE_BYTES:
                    raise AppUpdateError("GitHub Release 响应超过大小上限，已拒绝")
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > MAX_REMOTE_BYTES:
                    raise AppUpdateError("GitHub Release 响应超过大小上限，已拒绝")
    except httpx.HTTPError as exc:
        raise AppUpdateError(f"无法连接 GitHub：{exc}") from exc
    try:
        release = json.loads(bytes(body).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise AppUpdateError("GitHub Release 接口返回的不是合法 JSON") from exc
    if not isinstance(release, dict):
        raise AppUpdateError("GitHub Release 响应格式非法")
    if release.get("draft"):
        raise AppUpdateError("GitHub 最新 Release 仍是草稿（draft），已忽略")
    return candidate_from_github_release(
        release, repo=repo_value, transport=transport, client_factory=client_factory, timeout=timeout
    )


# ------------------------------------------------------------------- checking
def _check_supabase_source(
    paths: AppPaths,
    table: str,
    channel: str,
    timeout: float,
    transport: httpx.BaseTransport | None,
    client_factory: Callable[..., httpx.Client] | None,
) -> dict[str, Any]:
    label = f"Supabase {table}"
    base: dict[str, Any] = {"source": "supabase", "label": label, "status": "error", "candidate": None}
    try:
        cfg = resolve_config(paths)
    except SupabaseError as exc:
        return {**base, "status": "error", "message": str(exc)}
    if not cfg.configured:
        return {
            **base,
            "status": "not_configured",
            "message": "Supabase 未配置：请填写项目 URL 与 publishable/anon key",
        }
    cfg = SupabaseConfig(
        url=cfg.url,
        anon_key=cfg.anon_key,
        table=cfg.table,
        catalog_id=cfg.catalog_id,
        timeout_seconds=timeout,
        auto_sync=cfg.auto_sync,
    )
    try:
        client = SupabaseReleaseClient(
            cfg, table=table, channel=channel, transport=transport, client_factory=client_factory
        )
        candidate = client.fetch_latest()
    except (SupabaseError, AppUpdateError) as exc:
        return {**base, "status": "error", "message": str(exc)}
    return {
        **base,
        "status": "ok",
        "message": f"Supabase {table} 最新版本 v{candidate['version']}",
        "candidate": candidate,
        "remote_version": candidate["version"],
    }


def fetch_manifest_candidate(
    manifest_url: str,
    *,
    transport: httpx.BaseTransport | None = None,
    client_factory: Callable[..., httpx.Client] | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Fetch ``latest.json`` + ``latest.json.sig``, verify Ed25519, then parse."""

    url = validate_manifest_url(manifest_url, label="更新清单 URL")
    if network_disabled():
        raise AppUpdateError("网络访问已通过 LAH_DISABLE_NETWORK 禁用，未发起更新清单请求")
    raw = _fetch_bytes_url(
        url,
        transport=transport,
        client_factory=client_factory,
        timeout=timeout,
        max_bytes=MAX_MANIFEST_BYTES,
        allow_custom_hosts=True,
        label="更新清单",
    )
    sig_url = _manifest_signature_url(url)
    try:
        sig_text = _fetch_bytes_url(
            sig_url,
            transport=transport,
            client_factory=client_factory,
            timeout=timeout,
            max_bytes=MAX_SHA_SIDECAR_BYTES,
            allow_custom_hosts=True,
            label="更新清单签名",
        ).decode("utf-8", errors="replace")
    except AppUpdateError as exc:
        raise AppUpdateError(f"更新清单签名文件下载失败：{exc}") from exc
    sig_hex = _parse_release_signature(sig_text)
    if not sig_hex:
        raise AppUpdateError("更新清单缺少合法的 Ed25519 签名（latest.json.sig），已拒绝该清单")
    if not verify_release_bytes_signature(raw, sig_hex):
        raise AppUpdateError("更新清单 Ed25519 签名校验失败：清单可能被篡改，已拒绝并回退到其他更新源")
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AppUpdateError("更新清单不是合法 JSON，已拒绝") from exc
    return candidate_from_manifest(
        manifest,
        manifest_bytes=raw,
        manifest_url=url,
        signature_hex=sig_hex,
    )


def _check_manifest_sources(
    manifest_urls: list[str],
    timeout: float,
    transport: httpx.BaseTransport | None,
    client_factory: Callable[..., httpx.Client] | None,
) -> dict[str, Any]:
    """Try configured manifest URLs in order; return one attempt summary."""

    errors: list[str] = []
    first_label = "更新清单"
    for raw_url in manifest_urls:
        try:
            url = validate_manifest_url(raw_url, label="更新清单 URL")
        except OnlineUpdateError as exc:
            errors.append(f"{raw_url}：{exc}")
            continue
        host = urlsplit(url).hostname or "manifest"
        label = f"签名更新清单 ({host})"
        first_label = label
        try:
            candidate = fetch_manifest_candidate(
                url, transport=transport, client_factory=client_factory, timeout=timeout
            )
        except (AppUpdateError, OnlineUpdateError) as exc:
            errors.append(f"{host}：{exc}")
            logger.warning("manifest update source failed (%s): %s", url, exc)
            continue
        return {
            "source": "manifest",
            "label": label,
            "status": "ok",
            "message": f"签名更新清单最新版本 v{candidate['version']}（{host}）",
            "candidate": candidate,
            "remote_version": candidate["version"],
            "manifest_url": url,
            "manifest_urls_tried": len(errors) + 1,
        }
    return {
        "source": "manifest",
        "label": first_label,
        "status": "error",
        "candidate": None,
        "message": "；".join(errors) if errors else "未配置有效的签名更新清单 URL",
    }


def _check_github_source(
    repo: str,
    timeout: float,
    transport: httpx.BaseTransport | None,
    client_factory: Callable[..., httpx.Client] | None,
) -> dict[str, Any]:
    base: dict[str, Any] = {"source": "github", "label": "GitHub Releases", "status": "error", "candidate": None}
    try:
        candidate = fetch_github_release(repo, transport=transport, client_factory=client_factory, timeout=timeout)
    except (AppUpdateError, OnlineUpdateError) as exc:
        return {**base, "status": "error", "message": str(exc)}
    return {
        **base,
        "status": "ok",
        "message": f"GitHub Releases 最新版本 v{candidate['version']}",
        "candidate": candidate,
        "remote_version": candidate["version"],
    }


def _source_public(attempt: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in attempt.items() if k != "candidate"}
    candidate = attempt.get("candidate")
    if isinstance(candidate, dict):
        out["version"] = candidate.get("version")
        out["comparison"] = candidate.get("comparison")
        out["update_available"] = candidate.get("update_available")
        out["downloadable"] = candidate.get("downloadable")
        out["sha256_provided"] = candidate.get("sha256_provided")
    return out


def is_offline_update_message(message: Any) -> bool:
    """True when an update-source failure is caused by being offline / unreachable.

    Used to tell "you are offline, try again later" apart from a real check
    error (bad key, broken server response, …) so the UI can word it neutrally.
    """

    text = str(message or "")
    return "LAH_DISABLE_NETWORK" in text or "无法连接" in text or "network access has been disabled" in text.lower()


#: Machine-readable outcome of :func:`check_app_update`, used by the UI wording.
APP_UPDATE_OUTCOMES = ("update_available", "up_to_date", "newer_local", "offline", "not_configured", "error")


def check_app_update(
    paths: AppPaths,
    *,
    sources: list[str] | tuple[str, ...] | str | None = None,
    transport: httpx.BaseTransport | None = None,
    client_factory: Callable[..., httpx.Client] | None = None,
    save: bool = True,
) -> dict[str, Any]:
    """Query every enabled release source and return the newest candidate."""

    config_errors: list[str] = []
    try:
        online_cfg = resolve_online_config(paths)
    except OnlineUpdateError as exc:
        config_errors.append(str(exc))
        online_cfg = OnlineConfig()
    app_cfg = online_cfg.app_update

    use_manifest = False
    if sources is None:
        use_manifest = app_cfg.manifest_enabled
        use_supabase = app_cfg.use_supabase
        use_github = app_cfg.use_github
    else:
        requested = [sources] if isinstance(sources, str) else list(sources)
        requested = [str(s).strip().lower() for s in requested if str(s).strip()]
        unknown = set(requested) - {"auto", "supabase", "github", "manifest"}
        if unknown:
            raise AppUpdateError(
                f"不支持的更新来源：{', '.join(sorted(unknown))}（可选 auto / manifest / supabase / github）"
            )
        if not requested or "auto" in requested:
            use_manifest = app_cfg.manifest_enabled
            use_supabase = app_cfg.use_supabase
            use_github = app_cfg.use_github
        else:
            use_manifest = "manifest" in requested
            use_supabase = "supabase" in requested
            use_github = "github" in requested

    attempts: list[dict[str, Any]] = []
    manifest_ok = False
    if use_manifest:
        manifest_attempt = _check_manifest_sources(
            app_cfg.manifest_urls,
            app_cfg.timeout_seconds,
            transport,
            client_factory,
        )
        attempts.append(manifest_attempt)
        manifest_ok = manifest_attempt.get("status") == "ok" and isinstance(manifest_attempt.get("candidate"), dict)
    # Priority: valid signed manifest first; only on failure fall back to the
    # existing GitHub API / Supabase sources (including cached TTL status).
    if not manifest_ok:
        if use_supabase:
            attempts.append(
                _check_supabase_source(
                    paths,
                    app_cfg.table,
                    app_cfg.channel,
                    app_cfg.timeout_seconds,
                    transport,
                    client_factory,
                )
            )
        if use_github:
            attempts.append(_check_github_source(app_cfg.repo, app_cfg.timeout_seconds, transport, client_factory))
    if not attempts:
        attempts.append(
            {
                "source": "none",
                "label": "软件更新",
                "status": "not_configured",
                "message": "未启用任何软件更新来源（签名更新清单 / Supabase app_release / GitHub Releases）",
                "candidate": None,
            }
        )

    ok_attempts = [a for a in attempts if a.get("status") == "ok" and isinstance(a.get("candidate"), dict)]
    latest: dict[str, Any] | None = None
    update_available = False
    if ok_attempts:

        def sort_key(attempt: dict[str, Any]) -> tuple[int, int, int, int, int, int]:
            parsed = parse_version(attempt["candidate"].get("version"))
            return parsed if parsed is not None else (0, 0, 0, 0, 0, 0)

        best = max(ok_attempts, key=sort_key)
        latest = dict(best["candidate"])
        update_available = bool(latest.get("update_available"))
        if update_available:
            outcome = "update_available"
            message = f"发现新版本 v{latest['version']}（来源：{latest['source_label']}，当前 v{APP_VERSION}）"
        elif latest.get("comparison") == "same":
            outcome = "up_to_date"
            message = f"已是最新版本（v{APP_VERSION}）"
        else:
            outcome = "newer_local"
            message = f"当前版本 v{APP_VERSION} 已高于远端可用版本 v{latest['version']}，无需更新"
    else:
        statuses = {a.get("status") for a in attempts}
        error_attempts = [a for a in attempts if a.get("status") == "error"]
        if statuses == {"not_configured"}:
            outcome = "not_configured"
            message = "未配置可用的软件更新来源：" + "；".join(str(a.get("message")) for a in attempts)
        elif error_attempts and all(is_offline_update_message(a.get("message")) for a in error_attempts):
            # Offline / network unreachable is not a program error: say so calmly.
            outcome = "offline"
            message = "当前网络不可用（或处于离线模式），暂时无法检查软件更新；联网后点击「检查软件更新」重试即可"
        else:
            outcome = "error"
            message = "检查软件更新失败：" + "；".join(f"{a.get('label')}：{a.get('message')}" for a in attempts)

    errors = [f"{a.get('label')}：{a.get('message')}" for a in attempts if a.get("status") == "error"] + config_errors
    report: dict[str, Any] = {
        "checked_at": _now(),
        "current_version": APP_VERSION,
        "outcome": outcome,
        "update_available": update_available,
        "latest": latest,
        "best_version": latest.get("version") if latest else None,
        "message": message,
        "sources": [_source_public(a) for a in attempts],
        "errors": errors,
        "config_error": config_errors[0] if config_errors else None,
    }
    if save:
        state = load_update_state(paths)
        state["last_check"] = report
        save_update_state(paths, state)
    return report


# --------------------------------------------------------------------- status
def build_install_plan(
    paths: AppPaths,
    *,
    download: dict[str, Any] | None = None,
    frozen: bool | None = None,
    platform: str | None = None,
    current_exe: str | Path | None = None,
) -> dict[str, Any]:
    if download is None:
        download = load_update_state(paths).get("last_download")
    record = download if isinstance(download, dict) else None
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if platform is None:
        platform = sys.platform
    target = Path(current_exe if current_exe is not None else sys.executable).expanduser().resolve()
    updates = updates_dir(paths)
    downloaded_path = Path(str(record["path"])).expanduser() if record and record.get("path") else None
    downloaded_exists = bool(downloaded_path and downloaded_path.is_file())
    can_self = bool(frozen and platform == "win32" and downloaded_exists)
    verified = bool(record.get("verified")) if record else False
    setup_package = _is_setup_record(record)
    if can_self and setup_package:
        reason = "可在退出后静默运行安装器覆盖安装到同一安装目录与数据目录（保留数据并自动重启）"
    elif can_self:
        reason = "可在退出后自动替换当前 EXE（需要用户确认；替换前会备份当前版本）"
    elif frozen and platform != "win32":
        reason = "自动安装仅支持 Windows 打包版；请手动运行安装包"
    elif not frozen:
        reason = "当前为源码运行/便携模式，无法自动运行安装器；请手动下载并运行 Setup 安装包"
    else:
        reason = "尚未下载更新包；请先下载更新"
    if setup_package:
        instructions = [
            "1. 在「在线更新」页点击「安装并重启」：确认后退出程序，安装器会静默覆盖安装到当前安装目录并保留数据目录。",
            "2. 若自动安装失败，可手动运行下载的 Setup 安装包（数据与设置会保留），或从 Release 页面重新下载。",
            "3. 启动后在「设置 → 关于」确认版本号已更新。",
        ]
    else:
        instructions = [
            "1. 退出正在运行的 Local AI Hub（运行中的 EXE 不会被静默覆盖）。",
            f"2. 将下载的更新包复制到：{target}（建议先把当前版本备份为 .bak 文件）。",
            "3. 重新启动 Local AI Hub，并在「设置 → 关于」确认版本号已更新。",
        ]
    if can_self:
        if setup_package:
            instructions.insert(
                0,
                f"1. 在「在线更新」页点击「安装并重启」：会生成 {updates / 'apply_update.bat'}，"
                "本程序退出后静默运行 Setup，将新版覆盖安装到当前安装目录并保留数据目录，完成后自动重启。",
            )
        else:
            instructions.insert(
                0,
                f"1. 在「在线更新」页点击「安装并重启」：会生成 {updates / 'apply_update.bat'}，"
                f"本程序退出后自动备份并替换 {target}，然后重新启动。",
            )
    mode = (
        "windows-setup"
        if (frozen and platform == "win32" and setup_package)
        else ("windows-frozen" if frozen and platform == "win32" else "manual")
    )
    return {
        "mode": mode,
        "package_kind": "setup" if setup_package else "exe",
        "data_dir": str(paths.data_dir),
        "install_dir": str(target.parent),
        "can_self_install": can_self,
        "reason": reason,
        "current_exe": str(target),
        "updates_dir": str(updates),
        "downloaded_path": str(downloaded_path) if downloaded_path else None,
        "downloaded_exists": downloaded_exists,
        "verified": verified,
        "expected_sha256": str(record.get("expected_sha256") or "") if record else "",
        "version": record.get("version") if record else None,
        "instructions": instructions,
    }


def app_update_status(
    paths: AppPaths,
    *,
    transport: httpx.BaseTransport | None = None,
    client_factory: Callable[..., httpx.Client] | None = None,
    allow_refresh: bool = False,
    ttl_seconds: float | None = None,
) -> dict[str, Any]:
    """Return the cached update status, with TTL/stale metadata.

    The endpoint never hits the network unless ``allow_refresh=True`` is passed
    and the cached snapshot is older than ``ttl_seconds``. Refreshes are
    throttled in-process by :data:`STATUS_REFRESH_THROTTLE_SECONDS`; when the
    snapshot is stale but no refresh runs (network disabled, throttle active,
    refresh failed) the previous result is still returned with ``stale=True``.
    """

    global _last_status_refresh_epoch

    state = load_update_state(paths)
    report = state.get("last_check") if isinstance(state.get("last_check"), dict) else None
    download = state.get("last_download") if isinstance(state.get("last_download"), dict) else None

    ttl = STATUS_CACHE_TTL_SECONDS if ttl_seconds is None else float(ttl_seconds)
    snapshot_version = str(report.get("current_version") or "") if report else ""
    version_changed = report is not None and snapshot_version != APP_VERSION
    checked_epoch = _checked_at_epoch(report.get("checked_at")) if report else None
    age_seconds: float | None = None if checked_epoch is None else max(0.0, time.time() - checked_epoch)
    # A snapshot written by a previous app version must never be trusted as a
    # fresh result for the version that is running now.
    stale = report is None or version_changed or age_seconds is None or age_seconds > ttl
    refreshed = False

    if (
        report is not None
        and stale
        and allow_refresh
        and not network_disabled()
        and time.time() - _last_status_refresh_epoch >= STATUS_REFRESH_THROTTLE_SECONDS
    ):
        _last_status_refresh_epoch = time.time()
        try:
            report = check_app_update(paths, transport=transport, client_factory=client_factory)
            refreshed = True
            stale = False
            checked_epoch = _checked_at_epoch(report.get("checked_at"))
            age_seconds = None if checked_epoch is None else max(0.0, time.time() - checked_epoch)
        except (AppUpdateError, OnlineUpdateError, SupabaseError):
            logger.warning("background refresh of app-update status failed; serving stale snapshot", exc_info=True)

    if report is not None:
        latest = report.get("latest") if isinstance(report.get("latest"), dict) else None
        if latest is not None:
            # Re-evaluate against the currently running version in case the
            # app was upgraded since the last check was written to disk.
            latest = _compare_candidate(dict(latest))
            report = {
                **report,
                "latest": latest,
                "update_available": bool(latest.get("update_available")),
                "current_version": APP_VERSION,
            }
            if version_changed:
                best = report.get("best_version")
                best_ver = parse_version(str(best or ""))
                current_ver = parse_version(APP_VERSION)
                if best_ver is not None and current_ver is not None and best_ver <= current_ver:
                    report["best_version"] = APP_VERSION
                state["last_check"] = report
                save_update_state(paths, state)
    return {
        "current_version": APP_VERSION,
        "checked": report is not None,
        "checked_at": report.get("checked_at") if report else None,
        "outcome": report.get("outcome") if report else None,
        "update_available": bool(report.get("update_available")) if report else False,
        "latest": report.get("latest") if report else None,
        "best_version": report.get("best_version") if report else None,
        "message": report.get("message") if report else "尚未检查软件更新",
        "sources": report.get("sources") if report and isinstance(report.get("sources"), list) else [],
        "errors": report.get("errors") if report and isinstance(report.get("errors"), list) else [],
        "last_download": download,
        "install_plan": build_install_plan(paths, download=download),
        "recovery_notice": pending_update_recovery(paths),
        "state_file": str(update_state_file(paths)),
        "stale": stale,
        "cache_age_seconds": age_seconds,
        "cache_ttl_seconds": ttl,
        "refreshed": refreshed,
    }


# ------------------------------------------------------------------- download
def safe_download_filename(asset_name: str, url: str, version: str) -> str:
    candidates = [str(asset_name or "").strip(), unquote(urlsplit(url).path.rsplit("/", 1)[-1])]
    for name in candidates:
        if not name or name.startswith(".") or not _SAFE_FILENAME_RE.fullmatch(name):
            continue
        if not name.lower().endswith(ALLOWED_PACKAGE_SUFFIXES):
            continue
        return name
    return f"LocalAIHub-{version}.exe"


def curl_executable() -> str | None:
    """Return the bundled Windows curl.exe path when available.

    Python/httpx TLS downloads of large release assets can collapse to a few
    KB/s on some Windows networks while Windows' own curl.exe keeps a healthy
    throughput.  Prefer it for real downloads (tests inject a mock transport).
    """

    if os.name != "nt":
        return None
    override = os.environ.get("LAH_CURL_EXE", "").strip()
    if override and Path(override).is_file():
        return override
    system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    bundled = Path(system_root) / "System32" / "curl.exe"
    if bundled.is_file():
        return str(bundled)
    found = shutil.which("curl")
    return found or None


def _parse_content_range(value: str) -> tuple[int, int | None] | None:
    """Parse ``bytes start-end/total`` returning ``(start, total_or_None)``."""

    match = re.fullmatch(r"\s*bytes\s+(\d+)-(\d+)/(\d+|\*)\s*", value or "")
    if not match:
        return None
    start = int(match.group(1))
    total_raw = match.group(3)
    total = int(total_raw) if total_raw.isdigit() else None
    return start, total


def _resolve_download_target(
    url: str,
    *,
    timeout: float,
    resume_from: int = 0,
    allow_custom_hosts: bool = False,
) -> tuple[str, int | None, bool]:
    """Follow redirects without downloading the body; validate every hop.

    Returns ``(final_url, declared_total_or_None, range_honored)``.  When
    ``resume_from > 0`` and the server replies 200 (ignoring Range) or 416, the
    caller clears the stale ``.part`` and restarts from zero.
    """

    current = validate_download_url(url, allow_custom_hosts=allow_custom_hosts)
    headers = {"User-Agent": f"LocalAIHub/{APP_VERSION}", "Accept": "application/octet-stream"}
    if resume_from > 0:
        headers["Range"] = f"bytes={resume_from}-"
    for _hop in range(6):
        try:
            with (
                httpx.Client(timeout=min(timeout, 30.0), follow_redirects=False) as client,
                client.stream("GET", current, headers=headers) as response,
            ):
                status = response.status_code
                if status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location") or ""
                    if not location:
                        raise AppUpdateError("更新包下载地址返回重定向但缺少 Location")
                    current = validate_download_url(
                        urljoin(current, location),
                        label="更新包下载重定向目标",
                        allow_custom_hosts=allow_custom_hosts,
                    )
                    continue
                if status == 416 and resume_from > 0:
                    return current, None, False
                if status == 404:
                    raise AppUpdateError("更新包下载失败：远端文件不存在（HTTP 404），可能已被移除，请重新检查更新")
                if status >= 400:
                    raise AppUpdateError(f"更新包下载失败：HTTP {status}")
                raw_length = response.headers.get("content-length")
                declared = int(raw_length) if raw_length and raw_length.isdigit() else None
                if resume_from > 0:
                    if status == 206:
                        parsed_range = _parse_content_range(response.headers.get("content-range") or "")
                        if parsed_range is None:
                            return current, None, False
                        start, total = parsed_range
                        if start != resume_from:
                            return current, None, False
                        if total is None:
                            total = resume_from + declared if declared is not None else None
                        return current, total, True
                    # Server ignored Range (HTTP 200): signal fresh restart.
                    return current, declared, False
                return current, declared, False
        except httpx.HTTPError as exc:
            raise AppUpdateError(f"更新包下载失败：{exc}") from exc
    raise AppUpdateError("更新包下载重定向次数过多，已拒绝")


def _curl_download_args(
    curl: str,
    final_url: str,
    part: Path,
    *,
    timeout: float,
    resume: bool = False,
) -> list[str]:
    args = [
        curl,
        "--fail",
        "--silent",
        "--show-error",
        "--proto",
        "=https",
        "--proto-redir",
        "=https",
        "--connect-timeout",
        str(max(5, int(min(timeout, 30.0)))),
        "--speed-time",
        str(int(CURL_STALL_SECONDS)),
        "--speed-limit",
        str(int(CURL_MIN_SPEED_BYTES)),
        "--max-time",
        str(int(DOWNLOAD_MAX_SECONDS)),
        "-A",
        f"LocalAIHub/{APP_VERSION}",
        "-H",
        "Accept: application/octet-stream",
    ]
    if resume:
        # curl reads the existing .part size and sends Range: bytes=N-
        args.extend(["-C", "-"])
    args.extend(["-o", str(part), final_url])
    return args


def _download_with_curl(
    curl: str,
    url: str,
    part: Path,
    *,
    max_bytes: int,
    timeout: float,
    allow_custom_hosts: bool = False,
) -> int:
    """Download via Windows curl.exe, resuming ``.part`` and retrying once."""

    last_error = ""
    final_rc = 0
    last_declared: int | None = None
    for attempt in range(2):
        resume_from = part.stat().st_size if part.is_file() else 0
        if resume_from > max_bytes:
            part.unlink(missing_ok=True)
            resume_from = 0
        final_url, declared, range_honored = _resolve_download_target(
            url,
            timeout=timeout,
            resume_from=resume_from,
            allow_custom_hosts=allow_custom_hosts,
        )
        if resume_from > 0 and not range_honored:
            # Server ignored Range or returned 416: discard stale partial file.
            part.unlink(missing_ok=True)
            resume_from = 0
            final_url, declared, _ = _resolve_download_target(
                url, timeout=timeout, allow_custom_hosts=allow_custom_hosts
            )
        if declared is not None and declared > max_bytes:
            part.unlink(missing_ok=True)
            raise AppUpdateError(f"更新包大小 {declared} 字节超过上限（{max_bytes // 1024 // 1024} MB），已拒绝")
        last_declared = declared
        args = _curl_download_args(curl, final_url, part, timeout=timeout, resume=resume_from > 0)
        try:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                **hidden_subprocess_kwargs(),
            )
        except OSError as exc:
            raise AppUpdateError(f"无法启动系统下载器：{exc}") from exc
        try:
            _stdout, stderr_bytes = proc.communicate()
        except BaseException:
            with contextlib.suppress(Exception):
                proc.kill()
            with contextlib.suppress(Exception):
                proc.communicate(timeout=5)
            # Keep the .part file so the next run can resume instead of starting over.
            raise
        returncode = proc.returncode
        final_rc = returncode or 0
        if returncode == 0:
            try:
                size = part.stat().st_size
            except OSError as exc:
                raise AppUpdateError(f"无法读取已下载的更新包：{exc}") from exc
            if size <= 0:
                part.unlink(missing_ok=True)
                raise AppUpdateError("更新包下载失败：下载器没有收到任何数据")
            if size > max_bytes:
                part.unlink(missing_ok=True)
                raise AppUpdateError(f"更新包超过大小上限（{max_bytes // 1024 // 1024} MB），已中止下载")
            if declared is not None and size != declared:
                # Server ignored Range or truncated: clear and re-download once.
                part.unlink(missing_ok=True)
                last_error = f"更新包大小不一致（应为 {declared} 字节，实际 {size} 字节）"
                if attempt == 0:
                    continue
                raise AppUpdateError(f"更新包下载不完整（应为 {declared} 字节，实际 {size} 字节）")
            return size
        detail = (stderr_bytes or b"").decode("utf-8", errors="replace").strip().splitlines()
        last_error = detail[-1] if detail else f"curl 退出码 {returncode}"
        if attempt == 0:
            # 33/36: server rejected Range => clear part and restart fresh.
            # 18/28/52/56: transient network failure => keep .part and resume.
            if returncode in {33, 36}:
                part.unlink(missing_ok=True)
                continue
            if returncode in {18, 28, 52, 56}:
                continue
        break
    hints = {
        6: "无法解析更新服务器域名",
        7: "无法连接更新服务器",
        18: "下载连接中断，传输不完整",
        22: "更新服务器返回 HTTP 错误",
        28: "下载连接超时或速度过慢，已自动中止",
        35: "TLS/SSL 握手失败",
        33: "更新服务器不支持断点续传（HTTP Range）",
        36: "断点续传范围请求被拒绝",
        56: "接收数据时网络中断",
    }
    hint = hints.get(final_rc, "系统下载器执行失败")
    if last_declared is not None and last_error:
        raise AppUpdateError(f"更新包下载失败：{hint}（{last_error}）")
    raise AppUpdateError(f"更新包下载失败：{hint}{('：' + last_error) if last_error else ''}")


def _download_with_httpx(
    url: str,
    part: Path,
    *,
    max_bytes: int,
    timeout: float,
    transport: httpx.BaseTransport | None,
    client_factory: Callable[..., httpx.Client] | None,
    allow_custom_hosts: bool = False,
    redirect_counter: list[int] | None = None,
) -> int:
    """httpx downloader with identical ``.part`` resume/retry semantics as curl."""

    def stream_once(resume_from: int) -> tuple[str, str]:
        """Return ("ok", size) / ("restart", "") / ("error", message)."""

        current = validate_download_url(url, allow_custom_hosts=allow_custom_hosts)
        for _hop in range(6):
            headers = {"User-Agent": f"LocalAIHub/{APP_VERSION}", "Accept": "application/octet-stream"}
            if resume_from > 0:
                headers["Range"] = f"bytes={resume_from}-"
            try:
                client = _new_client(transport, client_factory, timeout)
                with client, client.stream("GET", current, headers=headers) as response:
                    status = response.status_code
                    if status in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location") or ""
                        if not location:
                            raise AppUpdateError("更新包下载地址返回重定向但缺少 Location")
                        current = validate_download_url(
                            urljoin(current, location),
                            label="更新包下载重定向目标",
                            allow_custom_hosts=allow_custom_hosts,
                        )
                        if redirect_counter is not None:
                            redirect_counter[0] += 1
                        continue
                    if status == 416 and resume_from > 0:
                        # Stale/oversized .part: clear and restart from zero.
                        return "restart", ""
                    if status == 404:
                        part.unlink(missing_ok=True)
                        raise AppUpdateError("更新包下载失败：远端文件不存在（HTTP 404），可能已被移除，请重新检查更新")
                    if status >= 400:
                        part.unlink(missing_ok=True)
                        raise AppUpdateError(f"更新包下载失败：HTTP {status}")
                    parsed_range = _parse_content_range(response.headers.get("content-range") or "")
                    raw_len = response.headers.get("content-length")
                    if resume_from > 0:
                        if status != 206:
                            # Server ignored Range (HTTP 200): restart from zero.
                            return "restart", ""
                        if parsed_range is None or parsed_range[0] != resume_from:
                            return "restart", ""
                        declared = parsed_range[1]
                        if declared is None and raw_len and raw_len.isdigit():
                            declared = resume_from + int(raw_len)
                        mode = "ab"
                    else:
                        if status == 206:
                            if parsed_range is None or parsed_range[0] != 0:
                                return "restart", ""
                            declared = parsed_range[1]
                        else:
                            declared = int(raw_len) if raw_len and raw_len.isdigit() else None
                        mode = "wb"
                    if declared is not None and declared > max_bytes:
                        part.unlink(missing_ok=True)
                        raise AppUpdateError(
                            f"更新包大小 {declared} 字节超过上限（{max_bytes // 1024 // 1024} MB），已拒绝"
                        )
                    written = resume_from
                    try:
                        out = part.open(mode)
                    except OSError as exc:
                        raise AppUpdateError(f"无法写入更新包缓存：{exc}") from exc
                    with out:
                        for chunk in response.iter_bytes():
                            if not chunk:
                                continue
                            written += len(chunk)
                            if written > max_bytes:
                                out.close()
                                part.unlink(missing_ok=True)
                                raise AppUpdateError(
                                    f"更新包超过大小上限（{max_bytes // 1024 // 1024} MB），已中止下载"
                                )
                            out.write(chunk)
                    if written <= 0:
                        part.unlink(missing_ok=True)
                        return "error", "更新包下载失败：下载器没有收到任何数据"
                    if declared is not None and written != declared:
                        part.unlink(missing_ok=True)
                        return "restart", ""
                    return "ok", str(written)
            except AppUpdateError:
                raise
            except httpx.HTTPError as exc:
                # Keep any already-written .part bytes so the retry can resume.
                return "error", f"更新包下载失败：{exc}"
        raise AppUpdateError("更新包下载重定向次数过多，已拒绝")

    network_retries = 0
    restarts = 0
    last_error = ""
    while True:
        resume_from = part.stat().st_size if part.is_file() else 0
        if resume_from > max_bytes:
            part.unlink(missing_ok=True)
            resume_from = 0
        outcome, detail = stream_once(resume_from)
        if outcome == "ok":
            size = int(detail)
            if size <= 0:
                part.unlink(missing_ok=True)
                raise AppUpdateError("更新包下载失败：下载器没有收到任何数据")
            if size > max_bytes:
                part.unlink(missing_ok=True)
                raise AppUpdateError(f"更新包超过大小上限（{max_bytes // 1024 // 1024} MB），已中止下载")
            return size
        if outcome == "restart":
            # Incomplete file, stale Range or server ignored Range: clear and redownload once.
            part.unlink(missing_ok=True)
            if restarts >= DOWNLOAD_MAX_RETRIES:
                raise AppUpdateError("更新包下载失败：服务器未能完成断点续传或文件大小不一致，已清理缓存并重试失败")
            restarts += 1
            continue
        last_error = detail
        if network_retries >= DOWNLOAD_MAX_RETRIES:
            if last_error == "更新包下载失败：下载器没有收到任何数据":
                part.unlink(missing_ok=True)
            raise AppUpdateError(last_error)
        network_retries += 1


def _signature_required(explicit: bool | None) -> bool:
    """Resolve the mandatory-release-signature policy for a download/install."""

    if explicit is not None:
        return bool(explicit)
    return bool(getattr(sys, "frozen", False) or _env_flag("LAH_REQUIRE_UPDATE_SIGNATURE") or integrity_compromised())


def _resolve_candidate_signature(
    candidate: dict[str, Any],
    *,
    transport: httpx.BaseTransport | None,
    client_factory: Callable[..., httpx.Client] | None,
    timeout: float,
) -> tuple[str, str, str]:
    """Return ``(signature_hex, source, url)``; fetch the sidecar when only a URL exists."""

    sig_hex = str(candidate.get("signature") or "").strip().lower()
    sig_url = str(candidate.get("signature_url") or "").strip()
    sig_source = str(candidate.get("signature_source") or "")
    if not sig_hex and sig_url:
        try:
            sig_text = _fetch_text_url(
                sig_url,
                transport=transport,
                client_factory=client_factory,
                timeout=timeout,
            )
        except AppUpdateError as exc:
            logger.warning("failed to fetch update signature sidecar %s: %s", sig_url, exc)
        else:
            sig_hex = _parse_release_signature(sig_text)
            if sig_hex:
                sig_source = sig_source or "sidecar"
    return sig_hex, sig_source, sig_url


def download_app_update(
    paths: AppPaths,
    *,
    candidate: dict[str, Any] | None = None,
    output_dir: Path | str | None = None,
    transport: httpx.BaseTransport | None = None,
    client_factory: Callable[..., httpx.Client] | None = None,
    max_bytes: int = MAX_APP_UPDATE_BYTES,
    timeout: float = DOWNLOAD_TIMEOUT_SECONDS,
    use_curl: bool | None = None,
    require_signature: bool | None = None,
) -> dict[str, Any]:
    """Download the release installer over HTTPS into a safe updates directory."""

    state = load_update_state(paths)
    if candidate is None:
        report = state.get("last_check")
        candidate = (
            report.get("latest") if isinstance(report, dict) and isinstance(report.get("latest"), dict) else None
        )
        if (
            isinstance(candidate, dict)
            and isinstance(report, dict)
            and str(report.get("current_version") or "") != APP_VERSION
        ):
            candidate = _compare_candidate(dict(candidate))
            if not candidate.get("update_available"):
                raise AppUpdateError("旧版本留下的更新快照已失效，请重新检查软件更新")
    if not isinstance(candidate, dict):
        raise AppUpdateError("尚未获取可下载的更新：请先执行「检查软件更新」并确认存在新版本")
    version = normalize_version(candidate.get("version") or "")
    if parse_version(version) is None:
        raise AppUpdateError(f"更新候选版本号非法：{candidate.get('version')!r}")
    if candidate.get("downloadable") is False:
        reason = candidate.get("download_error") or "该更新没有可用的下载地址（请打开 Release 页面手动下载）"
        raise AppUpdateError(f"无法下载更新：{reason}")
    raw_url = str(candidate.get("download_url") or "").strip()
    if not raw_url:
        reason = candidate.get("download_error") or "该更新没有可用的下载地址（请打开 Release 页面手动下载）"
        raise AppUpdateError(f"无法下载更新：{reason}")
    url = validate_download_url(
        raw_url,
        allow_custom_hosts=bool(
            candidate.get("source") == "manifest"
            or candidate.get("manifest_signature_valid")
            or isinstance(candidate.get("download_urls"), list)
        ),
    )
    if integrity_compromised():
        raise AppUpdateError("当前安装完整性校验未通过，已禁用在线更新下载；请从官方 Release 重新下载")
    if network_disabled():
        raise AppUpdateError("网络访问已通过 LAH_DISABLE_NETWORK 禁用，未发起更新下载")
    expected = normalize_sha256(candidate.get("sha256") or "")
    signature_required = _signature_required(require_signature)

    target_dir = Path(output_dir).expanduser().resolve() if output_dir is not None else updates_dir(paths).resolve()
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise AppUpdateError(f"无法创建更新目录 {target_dir}：{exc}") from exc
    filename = safe_download_filename(str(candidate.get("asset_name") or ""), url, version)
    final_path = (target_dir / filename).resolve()
    if final_path.parent != target_dir:
        raise AppUpdateError("更新文件名非法，已拒绝写入更新目录之外")

    if final_path.is_file():
        try:
            existing_sha = sha256_file(final_path)
        except OSError:
            existing_sha = ""
        if expected and existing_sha == expected:
            sig_hex, sig_source, sig_url = _resolve_candidate_signature(
                candidate, transport=transport, client_factory=client_factory, timeout=timeout
            )
            if sig_hex:
                if not verify_release_file_signature(final_path, sig_hex):
                    raise AppUpdateError(
                        "Ed25519 签名校验失败：已存在的更新包签名与文件内容不匹配，已拒绝复用；当前版本未受影响"
                    )
                reused_sig_valid = True
            elif signature_required:
                raise AppUpdateError("更新包缺少 Ed25519 签名（.sig）；强制要求签名更新，已拒绝复用；当前版本未受影响")
            else:
                reused_sig_valid = False
            reused = {
                "status": "downloaded",
                "ok": True,
                "reused": True,
                "path": str(final_path),
                "filename": filename,
                "asset_name": str(candidate.get("asset_name") or filename),
                "package_kind": "setup"
                if _is_setup_record({"asset_name": candidate.get("asset_name"), "filename": filename})
                else "exe",
                "version": version,
                "source": candidate.get("source"),
                "source_label": candidate.get("source_label"),
                "download_url": url,
                "size_bytes": final_path.stat().st_size,
                "sha256": existing_sha,
                "expected_sha256": expected,
                "verified": True,
                "sha256_status": "verified",
                "signature": sig_hex,
                "signature_valid": reused_sig_valid,
                "signature_status": "verified" if reused_sig_valid else "missing",
                "signature_source": sig_source,
                "signature_url": sig_url,
                "message": f"更新包已存在且 SHA-256 校验通过，无需重复下载：{final_path}",
                "downloaded_at": _now(),
            }
            state["last_download"] = reused
            save_update_state(paths, state)
            return reused

    part = final_path.with_name(final_path.name + ".part")
    redirected = 0
    auto_curl = use_curl is True or (use_curl is None and transport is None and client_factory is None)
    curl = curl_executable() if auto_curl else None
    if use_curl is True and not curl:
        raise AppUpdateError("当前系统没有可用的 curl 下载器")
    allow_custom_hosts = bool(
        candidate.get("source") == "manifest"
        or candidate.get("manifest_signature_valid")
        or isinstance(candidate.get("download_urls"), list)
    )
    mirror_urls: list[str] = []
    first_url_error: AppUpdateError | None = None
    raw_candidates: list[Any] = []
    if isinstance(candidate.get("download_urls"), list):
        raw_candidates.extend(candidate["download_urls"])
    if raw_url:
        raw_candidates.insert(0, raw_url)
    for item in raw_candidates:
        if not isinstance(item, str) or not item.strip():
            continue
        try:
            checked = validate_download_url(item, allow_custom_hosts=allow_custom_hosts)
        except AppUpdateError as exc:
            first_url_error = first_url_error or exc
            continue
        if checked not in mirror_urls:
            mirror_urls.append(checked)
    if not mirror_urls:
        raise first_url_error or AppUpdateError("更新包下载地址为空")
    url = mirror_urls[0]

    chosen_error: AppUpdateError | None = None
    mirror_errors: list[str] = []
    actual = ""
    total = 0
    for attempt_url in mirror_urls:
        chosen_error = None
        for download_attempt in range(DOWNLOAD_MAX_RETRIES + 1):
            chosen_error = None
            redirect_counter = [0]
            try:
                if curl:
                    total = _download_with_curl(
                        curl,
                        attempt_url,
                        part,
                        max_bytes=max_bytes,
                        timeout=timeout,
                        allow_custom_hosts=allow_custom_hosts,
                    )
                else:
                    total = _download_with_httpx(
                        attempt_url,
                        part,
                        max_bytes=max_bytes,
                        timeout=timeout,
                        transport=transport,
                        client_factory=client_factory,
                        allow_custom_hosts=allow_custom_hosts,
                        redirect_counter=redirect_counter,
                    )
                actual = sha256_file(part)
            except AppUpdateError as exc:
                chosen_error = exc
                # Keep .part for resumable network failures; clear obviously unusable files.
                if any(token in str(exc) for token in ("404", "超过上限", "大小上限", "不是合法", "不在允许列表")):
                    part.unlink(missing_ok=True)
                break
            except OSError as exc:
                part.unlink(missing_ok=True)
                chosen_error = AppUpdateError(f"无法写入更新包：{exc}")
                break
            if expected and actual != expected:
                part.unlink(missing_ok=True)
                chosen_error = AppUpdateError(
                    f"更新包 SHA-256 校验失败（期望 {expected[:16]}…，实际 {actual[:16]}…）；"
                    "已删除未通过校验的文件，当前版本未受影响"
                )
                if download_attempt < DOWNLOAD_MAX_RETRIES:
                    # Size/hash mismatch after download: discard and retry once from scratch.
                    continue
                break
            url = attempt_url
            redirected = redirect_counter[0]
            break
        if chosen_error is None:
            break
        mirror_errors.append(str(chosen_error))
    else:
        part.unlink(missing_ok=True)
        if len(mirror_errors) == 1 and chosen_error is not None:
            raise chosen_error
        raise AppUpdateError(f"更新包下载失败（已尝试 {len(mirror_urls)} 个镜像）：" + "；".join(mirror_errors))
    if chosen_error is not None:
        raise chosen_error
    if expected and actual != expected:
        part.unlink(missing_ok=True)
        raise AppUpdateError(
            f"更新包 SHA-256 校验失败（期望 {expected[:16]}…，实际 {actual[:16]}…）；"
            "已删除未通过校验的文件，当前版本未受影响"
        )
    sig_hex, sig_source, sig_url = _resolve_candidate_signature(
        candidate, transport=transport, client_factory=client_factory, timeout=timeout
    )
    if sig_hex:
        if not verify_release_file_signature(part, sig_hex):
            part.unlink(missing_ok=True)
            raise AppUpdateError(
                "Ed25519 签名校验失败：更新包签名与文件内容不匹配；已删除未通过校验的文件，当前版本未受影响"
            )
        sig_valid = True
    elif signature_required:
        part.unlink(missing_ok=True)
        raise AppUpdateError("更新包缺少 Ed25519 签名（.sig）；强制要求签名更新，已拒绝下载；当前版本未受影响")
    else:
        sig_valid = False
    try:
        os.replace(part, final_path)
    except OSError as exc:
        part.unlink(missing_ok=True)
        raise AppUpdateError(f"无法保存更新包：{exc}") from exc
    verified = bool(expected)
    sha256_status = "verified" if expected else "missing"
    message = (
        f"更新包已下载并通过 SHA-256 校验：{final_path}"
        if expected
        else f"更新包已下载（远端未提供 SHA-256，未经校验）：{final_path}"
    )
    record: dict[str, Any] = {
        "status": "downloaded",
        "ok": True,
        "reused": False,
        "path": str(final_path),
        "filename": filename,
        "asset_name": str(candidate.get("asset_name") or filename),
        "package_kind": "setup"
        if _is_setup_record({"asset_name": candidate.get("asset_name"), "filename": filename})
        else "exe",
        "version": version,
        "source": candidate.get("source"),
        "source_label": candidate.get("source_label"),
        "download_url": url,
        "redirects": redirected,
        "size_bytes": total,
        "sha256": actual,
        "expected_sha256": expected,
        "verified": verified,
        "sha256_status": sha256_status,
        "signature": sig_hex,
        "signature_valid": sig_valid,
        "signature_status": "verified" if sig_valid else "missing",
        "signature_source": sig_source,
        "signature_url": sig_url,
        "message": message,
        "downloaded_at": _now(),
    }
    state["last_download"] = record
    save_update_state(paths, state)
    return record


# -------------------------------------------------------------------- install
def _bat_quote(path: Path) -> str:
    return '"' + str(path).replace("%", "%%") + '"'


def build_apply_script(
    *,
    package_path: Path,
    target_exe: Path,
    backup_path: Path,
) -> str:
    cur = _bat_quote(target_exe)
    pkg = _bat_quote(package_path)
    bak = _bat_quote(backup_path)
    return "\r\n".join(
        [
            "@echo off",
            "chcp 65001 >nul",
            "setlocal EnableDelayedExpansion",
            "ping -n 4 127.0.0.1 >nul",
            f"if exist {bak} del /f /q {bak} >nul 2>nul",
            f"if exist {cur} copy /Y {cur} {bak} >nul 2>nul",
            "set tries=0",
            ":retry",
            f"copy /Y {pkg} {cur} >nul 2>nul",
            "if not errorlevel 1 goto replaced",
            "set /a tries+=1",
            "if !tries! GEQ 30 goto failed",
            "ping -n 2 127.0.0.1 >nul",
            "goto retry",
            ":replaced",
            f'start "" /B {cur}',
            '(goto) 2>nul & del "%~f0" >nul 2>nul & exit /b 0',
            ":failed",
            f"if exist {bak} copy /Y {bak} {cur} >nul 2>nul",
            "exit /b 1",
            "",
        ]
    )


def _validated_rollback_paths(
    data_dir: Path,
    backup_dir: Path | None,
    pending_path: Path | None,
) -> tuple[Path, Path, Path]:
    """Resolve and strictly confine rollback paths under ``<data_dir>/updates/rollback``."""

    data_root = Path(data_dir).expanduser().resolve()
    if not data_root.is_absolute() or data_root.parent == data_root:
        raise AppUpdateError("数据目录非法，拒绝生成回滚脚本")
    rollback_root = (data_root / "updates" / ROLLBACK_DIR_NAME).resolve()
    if rollback_root.parent != (data_root / "updates").resolve() or rollback_root.name != ROLLBACK_DIR_NAME:
        raise AppUpdateError("回滚目录越界，拒绝生成回滚脚本")
    backup = Path(backup_dir).expanduser().resolve() if backup_dir is not None else rollback_root / "previous"
    if backup.parent != rollback_root or backup.name != "previous":
        raise AppUpdateError("回滚备份目录必须是 <数据目录>/updates/rollback/previous，已拒绝")
    pending = (
        Path(pending_path).expanduser().resolve() if pending_path is not None else rollback_root / PENDING_UPDATE_FILE
    )
    if pending.parent != rollback_root or pending.name != PENDING_UPDATE_FILE:
        raise AppUpdateError("升级中断标记必须位于回滚目录内，已拒绝")
    return rollback_root, backup, pending


def build_apply_setup_script(
    *,
    setup_path: Path,
    target_exe: Path,
    install_dir: Path,
    data_dir: Path,
    log_path: Path,
    backup_dir: Path | None = None,
    pending_path: Path | None = None,
    old_version: str = "",
    new_version: str = "",
    health_timeout: int = HEALTH_CHECK_TIMEOUT_SECONDS,
    health_command: str | None = None,
) -> str:
    """Hidden upgrade helper: backup -> silent Setup -> health check -> commit/rollback.

    v0.13.2 adds a hidden backup of the current install directory (excluding
    user data/cache), a ``pending.txt`` marker for interrupted-upgrade recovery,
    a hidden ``--health-check`` run of the newly installed EXE, and automatic
    restoration of the previous version if Setup or health check fails/times out.
    """

    install_root = Path(install_dir).expanduser().resolve()
    if install_root.parent == install_root or install_root.parent == install_root.parent.parent:
        raise AppUpdateError("安装目录非法，拒绝生成升级脚本")
    rollback_root, backup, pending = _validated_rollback_paths(data_dir, backup_dir, pending_path)
    health_out = rollback_root / "health_check.out"
    health_err = rollback_root / "health_check.err"
    setup = _bat_quote(setup_path)
    setup_invocation = f"call {setup}" if setup_path.suffix.lower() in {".cmd", ".bat"} else setup
    target = _bat_quote(target_exe)
    install = _bat_quote(install_root)
    data = _bat_quote(Path(data_dir).expanduser().resolve())
    log = _bat_quote(log_path)
    installer_log = _bat_quote(log_path.with_name("installer.log"))
    backup_q = _bat_quote(backup)
    pending_q = _bat_quote(pending)
    proc = target_exe.name
    timeout_ms = max(5, int(health_timeout)) * 1000
    old_v = str(old_version or APP_VERSION).replace("\r", "").replace("\n", "")
    new_v = str(new_version or "").replace("\r", "").replace("\n", "")
    ps_health = (
        "$p = Start-Process -FilePath $env:LAH_HC_EXE "
        "-ArgumentList @('--health-check','--data-dir',([char]34 + $env:LAH_HC_DATA + [char]34)) "
        "-WindowStyle Hidden -PassThru -RedirectStandardOutput $env:LAH_HC_OUT "
        "-RedirectStandardError $env:LAH_HC_ERR; "
        "if (-not $p.WaitForExit([int]$env:LAH_HC_TIMEOUT_MS)) { "
        "try { $p.Kill() } catch {}; exit 124 }; exit $p.ExitCode"
    )
    health_line = (
        health_command
        if health_command is not None
        else f'powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command "{ps_health}" >> {log} 2>&1'
    )
    return "\r\n".join(
        [
            "@echo off",
            "chcp 65001 >nul",
            "setlocal EnableDelayedExpansion",
            f'set "LOG={log_path}"',
            f'set "TARGET={target_exe}"',
            f'set "INSTALL={install_root}"',
            f'set "DATA={Path(data_dir).expanduser().resolve()}"',
            f'set "BACKUP={backup}"',
            f'set "ROLLBACK_ROOT={rollback_root}"',
            f'set "PENDING={pending}"',
            f'set "HC_OUT={health_out}"',
            f'set "HC_ERR={health_err}"',
            'set "QT_QPA_PLATFORM=offscreen"',
            'set "LAH_DISABLE_NETWORK=1"',
            'set "LAH_SKIP_ONBOARDING=1"',
            "set tries=0",
            ":wait_exit",
            f'tasklist /FI "IMAGENAME eq {proc}" 2>nul | find /I "{proc}" >nul',
            "if errorlevel 1 goto run_setup",
            "ping -n 2 127.0.0.1 >nul",
            "set /a tries+=1",
            "if !tries! LSS 60 goto wait_exit",
            ":run_setup",
            "if not defined BACKUP goto backup_failed",
            "if not defined ROLLBACK_ROOT goto backup_failed",
            "if not defined PENDING goto backup_failed",
            f">> {log} echo [%date% %time%] 开始升级 {old_v} -^> {new_v}（静默安装 + 备份 + 健康检查）",
            'if exist "!ROLLBACK_ROOT!" attrib -h "!ROLLBACK_ROOT!" >nul 2>nul',
            'if exist "!BACKUP!" rmdir /S /Q "!BACKUP!" >nul 2>nul',
            'if not exist "!ROLLBACK_ROOT!" mkdir "!ROLLBACK_ROOT!" >nul 2>nul',
            "robocopy "
            f"{install} {backup_q} /E /R:2 /W:1 /NFL /NDL /NJH /NJS /NP /XD {data} "
            f"{_bat_quote(install_root / 'data')} {_bat_quote(install_root / 'cache')} "
            f"{_bat_quote(install_root / 'logs')} {_bat_quote(install_root / 'updates')} "
            f">> {log} 2>&1",
            "if errorlevel 8 goto backup_failed",
            'attrib +h "!ROLLBACK_ROOT!" >nul 2>nul',
            f"> {pending_q} echo backup={backup}",
            f">> {pending_q} echo target={target_exe}",
            f">> {pending_q} echo install={install_root}",
            f">> {pending_q} echo data={Path(data_dir).expanduser().resolve()}",
            f">> {pending_q} echo old_version={old_v}",
            f">> {pending_q} echo new_version={new_v}",
            f">> {pending_q} echo started={log_path}",
            "if errorlevel 1 goto backup_failed",
            f">> {log} echo [%date% %time%] 已备份当前安装目录到隐藏目录 {backup}",
            f"{setup_invocation} /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS "
            f"/DIR={install} /DATADIR={data} /LOG={installer_log}",
            "if errorlevel 1 goto failed",
            'if not exist "!TARGET!" goto failed',
            f">> {log} echo [%date% %time%] 安装完成，开始隐藏健康检查（超时 {int(health_timeout)} 秒）",
            'if exist "!HC_OUT!" del /F /Q "!HC_OUT!" >nul 2>nul',
            'if exist "!HC_ERR!" del /F /Q "!HC_ERR!" >nul 2>nul',
            'set "LAH_HC_EXE=!TARGET!"',
            'set "LAH_HC_DATA=!DATA!"',
            'set "LAH_HC_OUT=!HC_OUT!"',
            'set "LAH_HC_ERR=!HC_ERR!"',
            f'set "LAH_HC_TIMEOUT_MS={timeout_ms}"',
            health_line,
            'set "HC_RC=%errorlevel%"',
            'if exist "!HC_OUT!" type "!HC_OUT!" >> "!LOG!" 2>nul',
            'if exist "!HC_ERR!" type "!HC_ERR!" >> "!LOG!" 2>nul',
            'if not "!HC_RC!"=="0" goto health_failed',
            f">> {log} echo [%date% %time%] 健康检查通过（exit=0），清理上一版备份并正常启动新版",
            'del /F /Q "!PENDING!" >nul 2>nul',
            'rmdir /S /Q "!BACKUP!" >nul 2>nul',
            'attrib -h "!ROLLBACK_ROOT!" >nul 2>nul',
            f'start "" /B {target}',
            '(goto) 2>nul & del "%~f0" >nul 2>nul & exit /b 0',
            ":health_failed",
            f">> {log} echo [%date% %time%] 健康检查失败（exit=!HC_RC!，124 表示超时），准备自动回滚到上一版",
            "goto failed",
            ":backup_failed",
            f">> {log} echo [%date% %time%] 备份当前安装目录失败，已取消升级，未运行安装器",
            'if exist "!TARGET!" start "" /B "!TARGET!"',
            '(goto) 2>nul & del "%~f0" >nul 2>nul & exit /b 1',
            ":failed",
            f"echo [%date% %time%] Setup/健康检查失败，正在从备份恢复上一版 >> {log}",
            'if not exist "!BACKUP!" goto failed_nobackup',
            'robocopy "!BACKUP!" "!INSTALL!" /E /R:2 /W:1 /NFL /NDL /NJH /NJS /NP >> "!LOG!" 2>&1',
            "if errorlevel 8 goto failed_restore_error",
            f">> {log} echo [%date% %time%] 已从备份恢复上一版文件；用户数据目录未改动",
            'del /F /Q "!PENDING!" >nul 2>nul',
            'rmdir /S /Q "!BACKUP!" >nul 2>nul',
            'attrib -h "!ROLLBACK_ROOT!" >nul 2>nul',
            f'if exist {target} start "" /B {target}',
            '(goto) 2>nul & del "%~f0" >nul 2>nul & exit /b 1',
            ":failed_restore_error",
            f">> {log} echo [%date% %time%] 自动恢复失败，请手动使用备份目录 {backup} 覆盖安装目录，或重新运行安装包",
            "goto failed_nobackup",
            ":failed_nobackup",
            '(goto) 2>nul & del "%~f0" >nul 2>nul & exit /b 1',
            "",
        ]
    )


def pending_update_recovery(paths: AppPaths) -> dict[str, Any]:
    """Inspect ``updates/rollback/pending.txt`` left by an interrupted upgrade."""

    rollback_root, pending, backup = _pending_paths(paths)
    if not pending.is_file():
        return {"pending": False, "status": "none", "action": "none", "message": ""}
    info: dict[str, str] = {}
    try:
        for line in pending.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                info[key.strip()] = value.strip()
    except OSError as exc:
        return {
            "pending": True,
            "status": "unreadable",
            "action": "prompt_recovery",
            "message": f"检测到未完成的升级标记但无法读取：{exc}；请重新运行安装程序。",
            "pending_file": str(pending),
            "backup_path": str(backup),
        }
    new_raw = normalize_version(info.get("new_version") or "")
    old_raw = normalize_version(info.get("old_version") or "")
    comparison = compare_versions(APP_VERSION, new_raw) if parse_version(new_raw) else None
    if comparison is not None and comparison >= 0:
        cleaned = cleanup_pending_update(paths)
        return {
            "pending": False,
            "status": "cleaned",
            "action": "cleanup_after_upgrade",
            "message": f"升级已完成（当前 v{APP_VERSION}），已清理中断恢复标记与旧版备份。",
            "cleaned": cleaned,
            "old_version": old_raw,
            "new_version": new_raw,
        }
    message = (
        f"检测到上次升级到 v{new_raw or '新版本'} 未完成（可能被用户取消或断电中断）。"
        f"当前仍为 v{APP_VERSION}，上一版备份位于 {backup}。"
        "请重新运行官方安装包完成升级；如需手动恢复，可用该备份目录覆盖安装目录（用户数据不会被改动）。"
    )
    return {
        "pending": True,
        "status": "interrupted",
        "action": "prompt_recovery",
        "message": message,
        "pending_file": str(pending),
        "backup_path": str(backup),
        "old_version": old_raw,
        "new_version": new_raw,
        "target_exe": info.get("target", ""),
        "install_dir": info.get("install", ""),
        "data_dir": info.get("data", ""),
    }


def _pending_paths(paths: AppPaths) -> tuple[Path, Path, Path]:
    rollback_root, backup, pending = _validated_rollback_paths(paths.data_dir, None, None)
    return rollback_root, pending, backup


def _clear_hidden_attribute(path: Path) -> None:
    if os.name != "nt" or not path.exists():
        return
    try:
        import ctypes

        windll = cast(Any, ctypes).windll
        attrs = windll.kernel32.GetFileAttributesW(str(path))
        if attrs != -1 and attrs & 0x2:
            windll.kernel32.SetFileAttributesW(str(path), attrs & ~0x2)
    except Exception:  # noqa: BLE001 - attribute cleanup is best effort
        pass


def cleanup_pending_update(paths: AppPaths) -> bool:
    """Remove a completed upgrade's pending marker and previous-version backup."""

    rollback_root, pending, backup = _pending_paths(paths)
    removed = False
    try:
        pending.unlink(missing_ok=True)
        removed = True
    except OSError:
        pass
    for name in ("health_check.out", "health_check.err"):
        with contextlib.suppress(OSError):
            (rollback_root / name).unlink(missing_ok=True)
    _clear_hidden_attribute(backup)
    _clear_hidden_attribute(rollback_root)
    if backup.is_dir():
        try:
            shutil.rmtree(backup)
            removed = True
        except OSError:
            pass
    with contextlib.suppress(OSError):
        if rollback_root.is_dir() and not any(rollback_root.iterdir()):
            rollback_root.rmdir()
    return removed


def install_app_update(
    paths: AppPaths,
    *,
    exe_path: Path | str | None = None,
    confirm: bool = False,
    allow_unverified: bool = False,
    launch: bool = True,
    frozen: bool | None = None,
    platform: str | None = None,
    current_exe: str | Path | None = None,
    runner: Callable[[Path], Any] | None = None,
    download: dict[str, Any] | None = None,
    require_signature: bool | None = None,
) -> dict[str, Any]:
    """Schedule replacement of the running EXE after explicit confirmation.

    Never overwrites anything in place: a ``.bat`` helper waits for this
    process to exit, backs up the current EXE, retries the copy and restarts
    the new version. Requires ``confirm=True``; when the release provides no
    SHA-256 it additionally requires ``allow_unverified=True``.
    """

    if confirm is not True:
        raise AppUpdateError("安装更新需要用户确认（confirm=true）；已取消，当前版本未受影响")
    if integrity_compromised():
        raise AppUpdateError("当前安装完整性校验未通过，已拒绝安装；请从官方 Release 重新下载")
    state = load_update_state(paths)
    record = download if isinstance(download, dict) else state.get("last_download")
    if not isinstance(record, dict) or not record.get("path"):
        raise AppUpdateError("尚未下载更新包：请先执行「下载更新」")
    package_path = Path(str(record["path"])).expanduser().resolve()
    if not package_path.is_file():
        raise AppUpdateError(f"更新包不存在：{package_path}；请重新下载")
    try:
        actual_sha = sha256_file(package_path)
    except OSError as exc:
        raise AppUpdateError(f"无法读取更新包：{exc}") from exc
    expected = normalize_sha256(record.get("expected_sha256") or "")
    if expected:
        if actual_sha != expected:
            raise AppUpdateError("更新包 SHA-256 与预期不一致，已拒绝安装；当前版本未受影响")
    else:
        recorded = str(record.get("sha256") or "").strip().lower()
        if recorded and actual_sha != recorded:
            raise AppUpdateError("更新包内容在下载后被修改（SHA-256 不一致），已拒绝安装；当前版本未受影响")
        if not allow_unverified:
            raise AppUpdateError(
                "更新包缺少远端 SHA-256 校验值；未经校验的安装必须显式确认（allow_unverified=true），已取消"
            )
    signature_required = _signature_required(require_signature)
    record_signature = str(record.get("signature") or "").strip().lower()
    signature_verified = False
    if record_signature:
        if not verify_release_file_signature(package_path, record_signature):
            raise AppUpdateError("Ed25519 签名校验失败：更新包签名与文件内容不匹配，已拒绝安装；当前版本未受影响")
        signature_verified = True
    elif signature_required:
        raise AppUpdateError("更新包缺少 Ed25519 签名（.sig）；强制要求签名更新，已拒绝安装；当前版本未受影响")
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if platform is None:
        platform = sys.platform
    target = Path(exe_path if exe_path is not None else (current_exe or sys.executable)).expanduser().resolve()
    plan = build_install_plan(paths, download=record, frozen=frozen, platform=platform, current_exe=target)
    setup_package = _is_setup_record(record)
    if not (frozen and platform == "win32"):
        return {
            "status": "manual",
            "ok": False,
            "launched": False,
            "verified": bool(expected),
            "signature_verified": signature_verified,
            "package_kind": "setup" if setup_package else "exe",
            "message": (
                "当前不是安装版 Windows 程序，无法自动运行安装器；请手动运行下载的 Setup 安装包"
                if setup_package
                else "当前不是打包版 Windows EXE，无法自动替换；请按替换指引手动更新"
            ),
            "target_exe": str(target),
            "downloaded_path": str(package_path),
            "instructions": plan["instructions"],
        }
    backup_path = target.with_name(target.name + ".bak")
    script_path = package_path.parent / "apply_update.bat"
    log_path = package_path.parent / "apply_update.log"
    # TOCTOU: after sha/signature verification, stage the verified package in a
    # private directory and re-hash it; the helper script consumes the staged
    # copy so swapping the original download between verification and launch
    # cannot replace the running EXE.
    verified_sha = actual_sha
    staged_path = _stage_verified_package(paths, package_path, verified_sha=verified_sha)
    rollback_supported = False
    rollback_backup: Path | None = None
    pending_marker: Path | None = None
    if setup_package:
        rollback_root, rollback_backup, pending_marker = _validated_rollback_paths(paths.data_dir, None, None)
        backup_path = rollback_backup
        rollback_supported = True
        script = build_apply_setup_script(
            setup_path=staged_path,
            target_exe=target,
            install_dir=target.parent,
            data_dir=paths.data_dir,
            log_path=log_path,
            backup_dir=rollback_backup,
            pending_path=pending_marker,
            old_version=APP_VERSION,
            new_version=str(record.get("version") or ""),
        )
    else:
        script = build_apply_script(package_path=staged_path, target_exe=target, backup_path=backup_path)
    try:
        script_path.write_text(script, encoding="utf-8")
    except OSError as exc:
        _cleanup_staging(staged_path.parent)
        raise AppUpdateError(f"无法写入替换脚本 {script_path}：{exc}") from exc
    launched = False
    if launch:
        # Re-check the staged copy right before spawning the helper: a tampered
        # staging copy aborts the launch instead of touching the running EXE.
        try:
            if sha256_file(staged_path) != verified_sha:
                _cleanup_staging(staged_path.parent)
                raise AppUpdateError("暂存更新包在启动前被替换（SHA-256 不一致），已拒绝安装")
        except OSError as exc:
            _cleanup_staging(staged_path.parent)
            raise AppUpdateError(f"无法复核暂存更新包：{exc}") from exc
        if runner is not None:
            runner(script_path)
            launched = True
        else:
            # Run the helper in a hidden, non-inherited console.  Do NOT add
            # DETACHED_PROCESS here: Windows ignores CREATE_NO_WINDOW when it is
            # combined with DETACHED_PROCESS, which can flash a cmd window.
            try:
                subprocess.Popen(
                    ["cmd.exe", "/c", str(script_path)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    **hidden_subprocess_kwargs(new_process_group=True),
                )
            except OSError as exc:
                raise AppUpdateError(f"无法启动替换脚本：{exc}（可退出后手动运行 {script_path}）") from exc
            launched = True
    if setup_package:
        message = (
            f"已安排安装并重启：{APP_NAME} 退出后将静默运行安装器覆盖安装到同一安装目录并保留数据目录；"
            "安装后会隐藏运行健康检查，失败或超时自动回滚到上一版并重启旧版"
            if launched
            else f"已生成安装脚本（未启动）：{script_path}"
        )
    else:
        message = (
            f"已安排安装并重启：{APP_NAME} 退出后会自动备份当前版本、替换为新版并重新启动"
            if launched
            else f"已生成替换脚本（未启动）：{script_path}"
        )
    result: dict[str, Any] = {
        "status": "scheduled",
        "ok": True,
        "launched": launched,
        "verified": bool(expected),
        "signature_verified": signature_verified,
        "mode": "windows-setup" if setup_package else "windows-frozen",
        "package_kind": "setup" if setup_package else "exe",
        "rollback_supported": rollback_supported,
        "script_path": str(script_path),
        "target_exe": str(target),
        "install_dir": str(target.parent),
        "data_dir": str(paths.data_dir),
        "log_path": str(log_path),
        "backup_path": str(backup_path),
        "backup_dir": str(rollback_backup) if rollback_backup is not None else None,
        "pending_marker": str(pending_marker) if pending_marker is not None else None,
        "health_check_timeout_seconds": HEALTH_CHECK_TIMEOUT_SECONDS if setup_package else None,
        "downloaded_path": str(package_path),
        "staging_path": str(staged_path),
        "version": record.get("version"),
        "message": message,
    }
    state["last_install"] = {
        "status": result["status"],
        "mode": result["mode"],
        "rollback_supported": rollback_supported,
        "script_path": result["script_path"],
        "target_exe": result["target_exe"],
        "install_dir": result["install_dir"],
        "data_dir": result["data_dir"],
        "backup_path": result["backup_path"],
        "backup_dir": result.get("backup_dir"),
        "pending_marker": result.get("pending_marker"),
        "source_version": APP_VERSION,
        "version": result["version"],
        "scheduled_at": _now(),
    }
    save_update_state(paths, state)
    return result


__all__ = [
    "AppUpdateError",
    "DEFAULT_RELEASE_CHANNEL",
    "DEFAULT_RELEASE_TABLE",
    "DEFAULT_GITHUB_REPO",
    "GITHUB_DOWNLOAD_HOSTS",
    "DOWNLOAD_MAX_SECONDS",
    "DOWNLOAD_MAX_RETRIES",
    "HEALTH_CHECK_TIMEOUT_SECONDS",
    "MAX_APP_UPDATE_BYTES",
    "MAX_MANIFEST_BYTES",
    "MAX_RELEASE_NOTES",
    "PENDING_UPDATE_FILE",
    "ROLLBACK_DIR_NAME",
    "STATUS_CACHE_TTL_SECONDS",
    "STATUS_REFRESH_THROTTLE_SECONDS",
    "SIGNATURE_SUFFIX",
    "UPDATE_STATE_FILE",
    "SupabaseReleaseClient",
    "app_update_status",
    "build_apply_setup_script",
    "build_apply_script",
    "build_install_plan",
    "candidate_from_github_release",
    "candidate_from_manifest",
    "candidate_from_supabase_row",
    "check_app_update",
    "cleanup_pending_update",
    "compare_versions",
    "download_app_update",
    "fetch_github_release",
    "fetch_manifest_candidate",
    "manifest_download_urls",
    "pending_update_recovery",
    "install_app_update",
    "is_newer_version",
    "load_update_state",
    "normalize_sha256",
    "normalize_version",
    "parse_version",
    "safe_download_filename",
    "save_update_state",
    "sha256_file",
    "update_state_file",
    "updates_dir",
    "validate_download_url",
]
