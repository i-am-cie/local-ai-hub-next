"""Stage-level local/cloud routing helpers for the AI comic-drama engine.

This module owns the small schema that decides, per project stage, whether the
provider runs locally or against a registered third-party endpoint.  Security
rules enforced here:

* Only ``mode`` / ``endpoint_id`` / ``model`` / ``voice`` are stored on the
  project.  No ``api_key`` / ``secret`` / ``token`` / ``authorization`` header or
  any other credential is ever persisted to the project JSON, export pack or
  logs.  Cloud API keys stay inside the sealed :class:`EndpointService` record and
  are read at runtime through ``reveal_secret=True``.
* Only a handful of stages may run in the cloud (``script`` / ``assets`` /
  ``keyframe`` / ``voice``); whitebox / video / upscale / compose stay local.
* Loopback / private LAN / link-local / ``.local`` / ``.lan`` hosts are never
  treated as public cloud endpoints.

The module deliberately avoids importing drama ``models`` so the sanitizers can
be reused during project normalisation without a circular import.
"""

from __future__ import annotations

import ipaddress
import socket
import urllib.parse
from typing import Any

#: All drama stages in pipeline order.
STAGES: tuple[str, ...] = (
    "script",
    "assets",
    "whitebox",
    "keyframe",
    "video",
    "voice",
    "upscale",
    "compose",
)

#: Stage -> generic provider kind (matches ``PROVIDER_KINDS``).
STAGE_KINDS: dict[str, str] = {
    "script": "llm",
    "assets": "image",
    "whitebox": "whitebox",
    "keyframe": "image",
    "video": "video",
    "voice": "voice",
    "upscale": "upscale",
    "compose": "compose",
}

#: Stages that may be routed to a cloud endpoint.
CLOUD_SUPPORTED_STAGES: tuple[str, ...] = ("script", "assets", "keyframe", "voice")

STAGE_LABELS: dict[str, str] = {
    "script": "剧本 / 分镜",
    "assets": "角色与场景资产",
    "whitebox": "白模预演",
    "keyframe": "镜头出图",
    "video": "图生视频",
    "voice": "配音 / 音效",
    "upscale": "超分",
    "compose": "合成导出",
}

STAGE_NOTES: dict[str, str] = {
    "script": "云端文本模型生成剧本、场次与分镜（含对白、心理活动与镜头语言）。",
    "assets": "云端图像模型生成角色三视图与场景 / 道具参考图。",
    "whitebox": "仅支持本机白模预演，不可切换云端。",
    "keyframe": "云端图像模型生成每个镜头的关键帧画面。",
    "video": "仅支持本机图生视频，不可切换云端。",
    "voice": "云端配音服务按对白与心理活动合成语音。",
    "upscale": "仅支持本机超分，不可切换云端。",
    "compose": "仅支持本机 ffmpeg 合成，不可切换云端。",
}

#: Fields allowed on a per-stage route record.
ROUTING_FIELDS: tuple[str, ...] = ("mode", "endpoint_id", "model", "voice")

VALID_MODES: frozenset[str] = frozenset({"local", "cloud"})

#: Sensitive record keys (normalised: lowercased, dashes -> underscores).
#: Exact names only, so unrelated keys such as ``max_tokens`` are never stripped.
_SENSITIVE_EXACT: set[str] = {
    "api_key",
    "apikey",
    "secret",
    "secret_key",
    "api_secret",
    "password",
    "passwd",
    "token",
    "access_token",
    "refresh_token",
    "authorization",
    "x_api_key",
    "x_api_secret",
    "cookie",
    "proxy_authorization",
}


def _normalize_key(key: Any) -> str:
    return str(key).lower().replace("-", "_").strip()


def is_sensitive_key(key: Any) -> bool:
    """True for credential-like record keys; never matches ``max_tokens``."""

    return _normalize_key(key) in _SENSITIVE_EXACT


def sanitize_sensitive(value: Any) -> Any:
    """Deep-copy ``value``, dropping every credential-like key from nested dicts.

    Lists are recursed; non-dict / non-list scalars are returned as plain copies.
    """

    if isinstance(value, dict):
        return {str(k): sanitize_sensitive(v) for k, v in value.items() if not is_sensitive_key(k)}
    if isinstance(value, list):
        return [sanitize_sensitive(item) for item in value]
    return value


def default_route() -> dict[str, str]:
    """Fresh per-stage route: local, no endpoint / model / voice bound."""

    return {"mode": "local", "endpoint_id": "", "model": "", "voice": ""}


def normalize_stage_routing(raw: Any) -> dict[str, dict[str, str]]:
    """Coerce an arbitrary ``settings.stage_routing`` payload into a clean route map.

    Unknown stages are dropped, sensitive fields are discarded, and a ``local``
    route never keeps stale ``endpoint_id`` / ``model`` / ``voice`` values.
    """

    raw_map = raw if isinstance(raw, dict) else {}
    out: dict[str, dict[str, str]] = {}
    for stage in STAGES:
        record = raw_map.get(stage)
        record = record if isinstance(record, dict) else {}
        route = default_route()
        mode = str(record.get("mode") or "local").strip().lower()
        route["mode"] = "cloud" if mode == "cloud" else "local"
        endpoint_id = str(record.get("endpoint_id") or "").strip()
        model = str(record.get("model") or "").strip()
        voice = str(record.get("voice") or "").strip()
        if route["mode"] == "cloud":
            route["endpoint_id"] = endpoint_id
            route["model"] = model
            route["voice"] = voice
        # local keeps the three auxiliary fields blank; any credential-like key
        # present in the payload is silently dropped (never persisted).
        out[stage] = route
    return out


def route_for(project: dict[str, Any] | None, stage: str) -> dict[str, str]:
    """Read the normalised route for ``stage`` from a project document."""

    settings = (project or {}).get("settings") or {}
    routing = settings.get("stage_routing")
    routing = routing if isinstance(routing, dict) else {}
    record = routing.get(stage)
    record = record if isinstance(record, dict) else {}
    route = default_route()
    mode = str(record.get("mode") or "local").strip().lower()
    route["mode"] = "cloud" if mode == "cloud" else "local"
    route["endpoint_id"] = str(record.get("endpoint_id") or "").strip()
    route["model"] = str(record.get("model") or "").strip()
    route["voice"] = str(record.get("voice") or "").strip()
    if route["mode"] != "cloud":
        route["endpoint_id"] = ""
        route["model"] = ""
        route["voice"] = ""
    return route


def derive_stage(kind: str, stage: str | None) -> str | None:
    """Map a legacy provider kind (``llm`` / ``image`` ...) to a stage name."""

    if stage in STAGES:
        return stage
    kind_to_stage: dict[str, str] = {
        "llm": "script",
        "image": "assets",
        "whitebox": "whitebox",
        "video": "video",
        "voice": "voice",
        "upscale": "upscale",
        "compose": "compose",
    }
    return kind_to_stage.get(kind)


# ------------------------------------------------------------- private hosts
def _is_private_ip(ip: Any) -> bool:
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


def host_is_private(host: str) -> bool:
    """True for loopback / private LAN / link-local hosts and local DNS names."""

    lowered = host.strip().lower()
    if lowered in {"localhost", "::1", "0.0.0.0", "127.0.0.1"}:
        return True
    if lowered.endswith((".localhost", ".local", ".internal", ".lan")):
        return True
    try:
        ip = ipaddress.ip_address(lowered)
    except ValueError:
        ip = None
    if ip is not None:
        return _is_private_ip(ip)
    # Bare DNS hostname: best-effort resolution; a private/loopback resolved
    # address counts as private, a DNS failure does not block registration.
    try:
        infos = socket.getaddrinfo(lowered, None)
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


def parse_host(url: str) -> str | None:
    try:
        parsed = urllib.parse.urlsplit(str(url or ""))
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    return parsed.hostname


def is_public_url(url: str) -> bool:
    """True only for an http(s) URL whose host is a public address."""

    host = parse_host(url)
    if host is None:
        return False
    return not host_is_private(host)


# ----------------------------------------------------------- eligibility
def cloud_eligible(record: dict[str, Any]) -> tuple[bool, str]:
    """Check an endpoint view against the cloud routing rules.

    Returns ``(ok, reason)``; ``reason`` is a Chinese explanation, empty when ok.
    """

    if not record:
        return False, "端点记录不存在"
    if not record.get("enabled", True):
        return False, "端点已停用，请先在外部模型服务中启用"
    if str(record.get("protocol") or "") != "openai":
        return False, "云端路由仅支持 OpenAI 兼容协议（openai）"
    base_url = str(record.get("base_url") or "")
    if not base_url:
        return False, "端点缺少服务地址"
    if not is_public_url(base_url):
        return False, "端点地址属于本机 / 局域网 / 内网地址，不能作为云端模型服务"
    return True, ""
