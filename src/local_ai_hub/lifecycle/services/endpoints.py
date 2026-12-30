"""Custom OpenAI-compatible model endpoint registry.

This service manages user-registered third-party inference endpoints (OpenAI
compatible servers, Ollama instances, llama-server / LM Studio etc.). It owns
persistence, input validation, secret redaction, health probing and preset
export/import.

Security rules enforced here:

- Secrets (``api_key`` and sensitive request headers) are never echoed back by
  read/list/export calls; only ``api_key_set`` and a short ``api_key_hint`` are
  exposed. Probe errors / logs / results never embed the key.
- By default only loopback / private LAN addresses may be saved or probed. A
  public hostname / public IP must be opted in explicitly via ``allow_remote``.
- Corrupt storage is backed up alongside the original and falls back to an
  empty table; existing data is never destroyed by a failed write/import.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import re
import shutil
import socket
import threading
import time
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from local_ai_hub.fsutil import apply_private_permissions, atomic_write_json

SCHEMA_VERSION = 1
PRESET_KIND = "local-ai-hub.endpoints"

PROTOCOLS = ("openai", "ollama")
DEFAULT_PROTOCOL = "openai"
DEFAULT_TIMEOUT = 5
MIN_TIMEOUT = 1
MAX_TIMEOUT = 60
MAX_PROBE_MODELS = 50
MAX_NAME_LEN = 80
MAX_URL_LEN = 512
MAX_FIELD_LEN = 200

SENSITIVE_HEADER_KEYS = {
    "authorization",
    "proxy-authorization",
    "x-api-key",
    "api-key",
    "api_key",
    "cookie",
    "set-cookie",
    "proxy-authenticate",
}

UNSAFE_SLUG_CHARS = re.compile(r"[^a-z0-9]+")


class EndpointError(ValueError):
    """Invalid endpoint configuration or an endpoint operation that failed."""


class ProbeFn(Protocol):
    """Optional test seam: replace the real HTTP probe with an offline stub."""

    def __call__(self, record: dict[str, Any], timeout: int) -> dict[str, Any]: ...


def _now() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


def _slug(name: str, base_url: str) -> str:
    raw = f"{name} {base_url}".lower()
    cleaned = UNSAFE_SLUG_CHARS.sub("-", raw).strip("-")
    return cleaned[:40] or "endpoint"


def _is_private_host(host: str) -> bool:
    """True for loopback / private LAN / link-local hosts and local DNS names."""

    host = host.strip().lower()
    if host in {"localhost", "::1", "0.0.0.0", "127.0.0.1"}:
        return True
    if host.endswith((".localhost", ".local", ".internal", ".lan")):
        return True

    def _is_private_ip(ip: ipaddress._BaseAddress) -> bool:
        mapped = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else None
        target = mapped if mapped is not None else ip
        return bool(
            target.is_private
            or target.is_loopback
            or target.is_link_local
            or target.is_reserved
            or target.is_multicast
            or target.is_unspecified
        )

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        return _is_private_ip(ip)
    # Bare DNS hostname: best-effort resolution; a private/loopback resolved
    # address counts as private, a DNS failure does not block registration.
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, OSError):
        return False
    for _family, _type, _proto, _canon, sockaddr in infos:
        try:
            resolved = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            continue
        if _is_private_ip(resolved):
            return True
    return False


def _parse_url(raw: str) -> tuple[str, str, str | None]:
    """Validate a base URL and return ``(normalized_url, host, userinfo_error)``."""

    text = str(raw or "").strip().rstrip("/")
    if not text:
        raise EndpointError("Base URL 不能为空")
    if len(text) > MAX_URL_LEN:
        raise EndpointError(f"Base URL 过长（上限 {MAX_URL_LEN} 字符）")
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError as exc:
        raise EndpointError(f"无效的 URL：{exc}") from exc
    if parsed.scheme not in {"http", "https"}:
        raise EndpointError("Base URL 必须以 http:// 或 https:// 开头")
    if not parsed.hostname:
        raise EndpointError("Base URL 缺少主机名")
    if parsed.username or parsed.password:
        raise EndpointError("URL 中不允许内嵌用户名或密码（请改用 API Key / 请求头）")
    return text, parsed.hostname, None


def _mask_key(api_key: str | None) -> dict[str, Any]:
    if not api_key:
        return {"api_key_set": False, "api_key_hint": None}
    hint = f"…{api_key[-4:]}" if len(api_key) >= 4 else "••••"
    return {"api_key_set": True, "api_key_hint": hint}


def _mask_headers(headers: dict[str, str] | None) -> dict[str, str]:
    masked: dict[str, str] = {}
    for key, value in (headers or {}).items():
        if str(key).lower() in SENSITIVE_HEADER_KEYS:
            masked[str(key)] = "••••"
        else:
            masked[str(key)] = str(value)
    return masked


class EndpointService:
    """Registry of custom OpenAI-compatible model endpoints."""

    def __init__(self, paths: Any, *, probe_fn: ProbeFn | None = None) -> None:
        data_dir = getattr(paths, "data_dir", None)
        self._data_dir = Path(data_dir) if data_dir is not None else Path(str(paths))
        self._file = self._data_dir / "endpoints.json"
        self._lock = threading.RLock()
        self._probe_fn = probe_fn
        self._data: dict[str, Any] | None = None

    # ------------------------------------------------------------------ io
    def _backup_corrupt(self) -> None:
        backup = self._file.with_name(f"{self._file.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")
        with contextlib.suppress(OSError):
            shutil.copy2(self._file, backup)
            apply_private_permissions(backup)

    def _empty(self) -> dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, "endpoints": []}

    def _load(self) -> dict[str, Any]:
        if not self._file.exists():
            return self._empty()
        try:
            raw = self._file.read_text(encoding="utf-8")
            stored = json.loads(raw)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            self._backup_corrupt()
            return self._empty()
        if not isinstance(stored, dict) or not isinstance(stored.get("endpoints"), list):
            self._backup_corrupt()
            return self._empty()
        stored.setdefault("schema_version", SCHEMA_VERSION)
        return stored

    def _ensure(self) -> dict[str, Any]:
        if self._data is None:
            self._data = self._load()
        return self._data

    def _save(self) -> None:
        self._data_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._file, self._data, private=True)

    def _backup_existing(self) -> str | None:
        if not self._file.exists():
            return None
        backup = self._file.with_name(f"{self._file.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        try:
            shutil.copy2(self._file, backup)
            apply_private_permissions(backup)
            return str(backup)
        except OSError:
            return None

    # ----------------------------------------------------------- validation
    def _validate_base(self, payload: dict[str, Any], *, existing: dict[str, Any] | None = None) -> dict[str, Any]:
        existing = existing or {}
        name = str(payload.get("name") or "").strip()
        if not name:
            raise EndpointError("端点名称不能为空")
        if len(name) > MAX_NAME_LEN:
            raise EndpointError(f"端点名称过长（上限 {MAX_NAME_LEN} 字符）")

        url_raw = str(payload.get("base_url") or "").strip()
        if existing is not None and not url_raw:
            url_raw = existing["base_url"]
        normalized, host, _ = _parse_url(url_raw)

        protocol = str(payload.get("protocol") or existing.get("protocol") or DEFAULT_PROTOCOL)
        if protocol not in PROTOCOLS:
            raise EndpointError(f"protocol 必须是 {', '.join(PROTOCOLS)} 之一")

        allow_remote = bool(payload.get("allow_remote", existing.get("allow_remote", False)))
        if not allow_remote and not _is_private_host(host):
            raise EndpointError(
                f"地址 {host} 属于公网主机；只有本机/局域网端点默认允许。"
                "若确认要连接公网模型服务，请显式开启「允许公网（allow_remote）」。"
            )

        timeout_value = payload.get("timeout_seconds", existing.get("timeout_seconds", DEFAULT_TIMEOUT))
        if isinstance(timeout_value, bool) or not isinstance(timeout_value, int):
            try:
                timeout_value = int(timeout_value)
            except (TypeError, ValueError):
                raise EndpointError("timeout_seconds 必须是 1–60 的整数") from None
        if not MIN_TIMEOUT <= timeout_value <= MAX_TIMEOUT:
            raise EndpointError(f"timeout_seconds 必须在 {MIN_TIMEOUT}–{MAX_TIMEOUT} 之间")

        model = str(payload.get("model", existing.get("model", "")) or "").strip()
        if len(model) > MAX_FIELD_LEN:
            raise EndpointError("默认模型名过长")

        headers = payload.get("headers", existing.get("headers", None))
        if headers is not None and not isinstance(headers, dict):
            raise EndpointError("headers 必须是对象（键值对）")
        clean_headers: dict[str, str] = {}
        for key, value in (headers or {}).items():
            clean_headers[str(key)] = str(value)

        models = payload.get("models", existing.get("models", None))
        if models is not None:
            if not isinstance(models, list) or not all(isinstance(m, str) for m in models):
                raise EndpointError("models 必须是字符串列表")
            models = [str(m).strip() for m in models if str(m).strip()][:MAX_PROBE_MODELS]
        else:
            models = existing.get("models") if existing else []

        enabled = bool(payload.get("enabled", existing.get("enabled", True)))
        return {
            "name": name,
            "base_url": normalized,
            "protocol": protocol,
            "model": model,
            "models": models,
            "headers": clean_headers,
            "enabled": enabled,
            "allow_remote": allow_remote,
            "timeout_seconds": timeout_value,
        }

    def _resolve_id(self, base: str, exclude: str | None = None) -> str:
        existing = {e["id"] for e in self._ensure()["endpoints"]}
        if exclude is not None:
            existing.discard(exclude)
        if base not in existing:
            return base
        suffix = 2
        while f"{base}-{suffix}" in existing:
            suffix += 1
        return f"{base}-{suffix}"

    # ------------------------------------------------------------- views
    def _view(self, record: dict[str, Any], *, reveal_secret: bool = False) -> dict[str, Any]:
        view = {k: v for k, v in record.items() if k not in {"api_key"}}
        view["headers"] = dict(_mask_headers(record.get("headers")))
        view.update(_mask_key(record.get("api_key")))
        probe = record.get("last_probe")
        if probe:
            view["last_probe"] = dict(probe)
        if reveal_secret:
            view["api_key"] = record.get("api_key") or ""
        view["status"] = self._status_of(record)
        return view

    @staticmethod
    def _status_of(record: dict[str, Any]) -> str:
        if not record.get("enabled", True):
            return "disabled"
        probe = record.get("last_probe") or {}
        if not probe:
            return "unknown"
        return "online" if probe.get("ok") else "offline"

    # ------------------------------------------------------------- reads
    def list_endpoints(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._view(dict(e)) for e in self._ensure()["endpoints"]]

    def get_endpoint(self, endpoint_id: str, *, reveal_secret: bool = False) -> dict[str, Any]:
        with self._lock:
            record = self._find(endpoint_id)
            return self._view(dict(record), reveal_secret=reveal_secret)

    def _find(self, endpoint_id: str) -> dict[str, Any]:
        for record in self._ensure()["endpoints"]:
            if record["id"] == endpoint_id:
                return record
        raise EndpointError(f"端点不存在：{endpoint_id}")

    # ------------------------------------------------------------ writes
    def add_endpoint(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise EndpointError("端点配置必须是对象")
        with self._lock:
            clean = self._validate_base(payload)
            # Reject duplicate display name.
            for record in self._ensure()["endpoints"]:
                if record["name"] == clean["name"]:
                    raise EndpointError(f"端点名称已存在：{clean['name']}")
            endpoint_id = str(payload.get("id") or "").strip() or _slug(clean["name"], clean["base_url"])
            endpoint_id = self._resolve_id(endpoint_id)
            now = _now()
            record: dict[str, Any] = {
                "id": endpoint_id,
                "name": clean["name"],
                "base_url": clean["base_url"],
                "protocol": clean["protocol"],
                "api_key": str(payload.get("api_key") or ""),
                "model": clean["model"],
                "models": clean["models"],
                "headers": clean["headers"],
                "enabled": clean["enabled"],
                "allow_remote": clean["allow_remote"],
                "timeout_seconds": clean["timeout_seconds"],
                "created_at": now,
                "updated_at": now,
                "last_probe": None,
            }
            self._ensure()["endpoints"].append(record)
            self._save()
            return self._view(dict(record))

    def update_endpoint(self, endpoint_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise EndpointError("更新内容必须是对象")
        with self._lock:
            record = self._find(endpoint_id)
            existing_clean = {
                "name": record["name"],
                "base_url": record["base_url"],
                "protocol": record["protocol"],
                "model": record["model"],
                "models": record.get("models"),
                "headers": record.get("headers"),
                "enabled": record.get("enabled", True),
                "allow_remote": record.get("allow_remote", False),
                "timeout_seconds": record.get("timeout_seconds", DEFAULT_TIMEOUT),
            }
            merged = {**existing_clean, **{k: v for k, v in patch.items() if k != "api_key"}}
            clean = self._validate_base(merged, existing=record)
            for other in self._ensure()["endpoints"]:
                if other["id"] != endpoint_id and other["name"] == clean["name"]:
                    raise EndpointError(f"端点名称已存在：{clean['name']}")

            # api_key semantics: None = keep current; "" = clear; non-empty = update.
            if "api_key" in patch:
                api_key = patch["api_key"]
                if api_key is None:
                    pass
                elif api_key == "":
                    record["api_key"] = ""
                else:
                    record["api_key"] = str(api_key)
            copy_keys = (
                "name", "base_url", "protocol", "model", "models",
                "headers", "enabled", "allow_remote", "timeout_seconds",
            )
            for key in copy_keys:
                record[key] = clean[key]
            record["updated_at"] = _now()
            self._save()
            return self._view(dict(record))

    def remove_endpoint(self, endpoint_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._find(endpoint_id)
            self._ensure()["endpoints"] = [e for e in self._ensure()["endpoints"] if e["id"] != endpoint_id]
            self._save()
            return {"removed": record["id"], "name": record["name"]}

    def set_enabled(self, endpoint_id: str, enabled: bool) -> dict[str, Any]:
        with self._lock:
            record = self._find(endpoint_id)
            record["enabled"] = bool(enabled)
            record["updated_at"] = _now()
            self._save()
            return self._view(dict(record))

    # --------------------------------------------------------------- probe
    def _probe_urls(self, base_url: str) -> list[str]:
        if base_url.rstrip("/").endswith("/v1"):
            return [f"{base_url}/models"]
        return [f"{base_url}/models", f"{base_url}/v1/models"]

    def _default_probe(self, record: dict[str, Any], timeout: int) -> dict[str, Any]:
        import httpx

        headers: dict[str, str] = dict(record.get("headers") or {})
        api_key = record.get("api_key") or ""
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        headers.setdefault("Accept", "application/json")

        last_error: str | None = None
        status_code: int | None = None
        started = time.perf_counter()
        for url in self._probe_urls(record["base_url"]):
            try:
                response = httpx.get(url, headers=headers, timeout=timeout, follow_redirects=False)
                status_code = response.status_code
                if response.status_code >= 400:
                    last_error = f"HTTP {response.status_code}：服务端返回错误"
                    continue
                try:
                    payload = response.json()
                except ValueError:
                    last_error = "响应不是合法的 JSON"
                    continue
                models = self._extract_models(payload)
                latency_ms = int((time.perf_counter() - started) * 1000)
                return {
                    "ok": True,
                    "checked_at": _now(),
                    "latency_ms": latency_ms,
                    "models": models,
                    "error": None,
                    "status_code": status_code,
                }
            except httpx.TimeoutException:
                last_error = f"请求超时（超过 {timeout} 秒）"
            except httpx.ConnectError as exc:
                last_error = f"无法连接：{exc.__class__.__name__}"
            except httpx.HTTPError as exc:
                last_error = f"网络错误：{exc.__class__.__name__}"
        latency_ms = int((time.perf_counter() - started) * 1000)
        return {
            "ok": False,
            "checked_at": _now(),
            "latency_ms": latency_ms,
            "models": [],
            "error": last_error or "探测失败",
            "status_code": status_code,
        }

    @staticmethod
    def _extract_models(payload: Any) -> list[str]:
        if not isinstance(payload, dict):
            return []
        items: list[Any] = []
        if isinstance(payload.get("data"), list):
            items = payload["data"]
        elif isinstance(payload.get("models"), list):
            items = payload["models"]
        names: list[str] = []
        for item in items[:MAX_PROBE_MODELS]:
            name = item.get("id") or item.get("name") if isinstance(item, dict) else item
            if name:
                names.append(str(name))
        # De-duplicate while preserving order.
        seen: set[str] = set()
        unique: list[str] = []
        for name in names:
            if name not in seen:
                seen.add(name)
                unique.append(name)
        return unique

    def probe(self, endpoint_id: str, *, refresh: bool = True) -> dict[str, Any]:
        with self._lock:
            record = self._find(endpoint_id)
            if not record.get("enabled", True):
                result: dict[str, Any] = {
                    "ok": False,
                    "checked_at": _now(),
                    "latency_ms": None,
                    "models": [],
                    "error": "端点已停用，未执行探测；启用后再探测。",
                    "status_code": None,
                }
                record["last_probe"] = result
                self._save()
                return dict(result)

            if self._probe_fn is not None:
                result = self._probe_fn(dict(record), int(record.get("timeout_seconds", DEFAULT_TIMEOUT)))
            else:
                result = self._default_probe(dict(record), int(record.get("timeout_seconds", DEFAULT_TIMEOUT)))
            result = {
                "ok": bool(result.get("ok")),
                "checked_at": result.get("checked_at") or _now(),
                "latency_ms": result.get("latency_ms"),
                "models": list(result.get("models") or [])[:MAX_PROBE_MODELS],
                "error": result.get("error"),
                "status_code": result.get("status_code"),
            }
            if refresh and result["ok"] and result["models"]:
                record["models"] = result["models"]
            record["last_probe"] = result
            record["updated_at"] = _now()
            self._save()
            return dict(result)

    def probe_all(self) -> list[dict[str, Any]]:
        with self._lock:
            ids = [e["id"] for e in self._ensure()["endpoints"]]
        results: list[dict[str, Any]] = []
        for endpoint_id in ids:
            results.append(self.probe(endpoint_id))
        return results

    # --------------------------------------------------- preset export/import
    def export_preset(self, *, include_secrets: bool = False) -> dict[str, Any]:
        with self._lock:
            endpoints: list[dict[str, Any]] = []
            for record in self._ensure()["endpoints"]:
                view = self._view(dict(record), reveal_secret=include_secrets)
                if include_secrets:
                    view["api_key"] = record.get("api_key") or ""
                endpoints.append(view)
            return {
                "schema_version": SCHEMA_VERSION,
                "kind": PRESET_KIND,
                "exported_at": _now(),
                "endpoints": endpoints,
            }

    def validate_preset(self, data: Any) -> dict[str, Any]:
        errors: list[str] = []
        warnings: list[str] = []
        if not isinstance(data, dict):
            return {"valid": False, "errors": ["预设必须是 JSON 对象"], "warnings": warnings, "summary": {}}
        if data.get("kind") != PRESET_KIND:
            errors.append(f"预设 kind 必须是 {PRESET_KIND}")
        raw_endpoints = data.get("endpoints")
        if not isinstance(raw_endpoints, list):
            errors.append("预设缺少 endpoints 列表")
            raw_endpoints = []
        valid_entries: list[dict[str, Any]] = []
        for index, entry in enumerate(raw_endpoints):
            prefix = f"第 {index + 1} 条"
            if not isinstance(entry, dict):
                errors.append(f"{prefix} 不是对象")
                continue
            try:
                clean = self._validate_base(entry)
            except EndpointError as exc:
                errors.append(f"{prefix}：{exc}")
                continue
            if "api_key" in entry and entry["api_key"] not in (None, ""):
                warnings.append(f"{prefix} 包含明文 API Key，导入后会写入本机存储。")
            valid_entries.append({"clean": clean, "entry": entry})
        return {
            "valid": not errors,
            "errors": errors,
            "warnings": warnings,
            "summary": {"total": len(raw_endpoints), "valid": len(valid_entries)},
        }

    def import_preset(self, data: Any, *, mode: str = "merge", dry_run: bool = False) -> dict[str, Any]:
        if mode not in {"merge", "replace"}:
            raise EndpointError("mode 必须是 merge 或 replace")
        report = self.validate_preset(data)
        if not report["valid"]:
            raise EndpointError("预设校验失败，未改动现有配置：" + "；".join(report["errors"]))

        raw_endpoints = list(data.get("endpoints") or [])
        with self._lock:
            existing = {e["id"]: dict(e) for e in self._ensure()["endpoints"]}
            added: list[str] = []
            updated: list[str] = []
            skipped: list[str] = []

            target: dict[str, dict[str, Any]] = {} if mode == "replace" else dict(existing)

            for entry in raw_endpoints:
                clean = self._validate_base(entry, existing=None)
                entry_id = str(entry.get("id") or "").strip() or _slug(clean["name"], clean["base_url"])
                existing_by_name = next((e for e in existing.values() if e["name"] == clean["name"]), None)
                match = existing.get(entry_id) or existing_by_name

                api_key = entry.get("api_key", None)
                if match is not None:
                    record = dict(match)
                    copy_keys = (
                        "name", "base_url", "protocol", "model", "models",
                        "headers", "enabled", "allow_remote", "timeout_seconds",
                    )
                    for key in copy_keys:
                        record[key] = clean[key]
                    if api_key is None:
                        record["api_key"] = match.get("api_key") or ""
                    elif api_key == "":
                        record["api_key"] = ""
                    else:
                        record["api_key"] = str(api_key)
                    record["updated_at"] = _now()
                    target[record["id"]] = record
                    updated.append(record["id"])
                else:
                    record = {
                        "id": self._resolve_id(entry_id, exclude=None),
                        "name": clean["name"],
                        "base_url": clean["base_url"],
                        "protocol": clean["protocol"],
                        "api_key": "" if api_key is None else str(api_key),
                        "model": clean["model"],
                        "models": clean["models"],
                        "headers": clean["headers"],
                        "enabled": clean["enabled"],
                        "allow_remote": clean["allow_remote"],
                        "timeout_seconds": clean["timeout_seconds"],
                        "created_at": _now(),
                        "updated_at": _now(),
                        "last_probe": None,
                    }
                    target[record["id"]] = record
                    added.append(record["id"])

            backup: str | None = None
            if not dry_run:
                backup = self._backup_existing()
                self._ensure()["endpoints"] = list(target.values())
                self._save()

            return {
                "mode": mode,
                "dry_run": dry_run,
                "added": added,
                "updated": updated,
                "skipped": skipped,
                "backup": backup,
                "total": len(raw_endpoints),
            }
