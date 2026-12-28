"""社区动态 / 发现最新：纯本地、只读的 AI 社区资讯聚合服务（v0.16.0）。

定位：
* 只读取公开接口 / RSS / Atom，不登录、不发帖、不评论、不发送私信；
* 不引入任何云端依赖；所有结果缓存到本地 ``community_cache.json``，离线可看上次缓存；
* 为未来云端预留只读快照边界（:meth:`CommunityService.export_index`），当前实现完全本地；
* 每个来源独立超时、独立失败隔离、可重试、并发拉取；失败时保留该源上次成功缓存。

预设来源按本机实测可用性配置：Hugging Face 热门模型、GitHub 热门 / 最新 AI 仓库、
Hacker News AI 相关、量子位中文 AI 资讯默认启用；Reddit r/LocalLLaMA 与 Civitai 热门模型
（内置严格的安全内容过滤）作为可一键启用的可选预设（部分网络环境需要代理）。
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import copy
import email.utils
import hashlib
import html
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from local_ai_hub.lifecycle.services.community_ai import CommunityAIService
from local_ai_hub.lifecycle.services.settings_service import DEFAULT_COMMUNITY_SETTINGS

logger = logging.getLogger("local_ai_hub.community")

USER_AGENT = "LocalAIHub/0.16 community-reader (+https://github.com/i-am-cie/local-ai-hub-next)"
MAX_RESPONSE_BYTES = 2_000_000
MAX_SOURCE_REDIRECTS = 5
MAX_SUMMARY_CHARS = 240
MAX_CUSTOM_SOURCES = 50
MAX_EXPORT_ITEMS = 300
CACHE_VERSION = 1
_RETRY_ATTEMPTS = 2
_RETRY_BACKOFF_SECONDS = 0.25

# Civitai nsfwLevel bit flags: 0/None unknown-safe, 1 = PG, 2 = PG-13, 4+ = R/X/XXX.
_CIVITAI_SAFE_LEVELS = {0, 1, 2}
_CIVITAI_NSFW_TAGS = {
    "nsfw",
    "explicit",
    "nude",
    "nudity",
    "naked",
    "porn",
    "pornography",
    "hentai",
    "erotic",
    "mature",
    "xxx",
    "x rated",
    "r18",
    "nsfl",
    "gore",
}
_CIVITAI_NSFW_TAG_PARTS = ("nsfw", "porn", "hentai", "nude", "naked", "explicit", "erotic", "xxx", "r18")

#: Built-in sources. ``url`` may contain ``{since}`` (days ago, YYYY-MM-DD) for
#: time-windowed official APIs; it is resolved at fetch time so the preset never
#: goes stale. ``default_enabled`` reflects local availability tests: Reddit and
#: Civitai are kept as one-click optional presets because they are rate-limited
#: / unreachable on some networks (a configured proxy can be used to retry).
BUILTIN_SOURCES: tuple[dict[str, Any], ...] = (
    {
        "id": "hf_trending",
        "name": "Hugging Face 热门模型",
        "kind": "hf",
        "url": "https://huggingface.co/api/models?sort=trendingScore&direction=-1&limit=20&full=true",
        "homepage": "https://huggingface.co/models",
        "default_enabled": True,
        "description": "Hugging Face 官方 API 的 trendingScore 热门模型榜",
        "note": "部分网络直连 Hugging Face 可能被重置或超时；可在此页/设置中配置网络代理后重试",
    },
    {
        "id": "github_trending",
        "name": "GitHub 热门 AI 仓库",
        "kind": "github",
        "url": "https://api.github.com/search/repositories?q=topic:llm+stars:%3E50&sort=stars&order=desc&per_page=20",
        "homepage": "https://github.com/topics/llm",
        "default_enabled": True,
        "description": "GitHub 官方搜索 API：LLM 话题下 Star 最多的仓库",
    },
    {
        "id": "github_latest",
        "name": "GitHub 最新 AI 仓库",
        "kind": "github",
        "url": "https://api.github.com/search/repositories?q=topic:llm+created:%3E{since}&sort=stars&order=desc&per_page=20",
        "homepage": "https://github.com/topics/llm",
        "default_enabled": True,
        "since_days": 30,
        "description": "GitHub 官方搜索 API：最近 30 天新建的 LLM 话题仓库（按 Star 排序）",
    },
    {
        "id": "hn_ai",
        "name": "Hacker News · AI",
        "kind": "hn",
        "url": "https://hn.algolia.com/api/v1/search_by_date?query=AI&tags=story&restrictSearchableAttributes=title&hitsPerPage=30",
        "homepage": "https://news.ycombinator.com/",
        "default_enabled": True,
        "description": "Hacker News 官方检索服务 Algolia 的最新 AI 标题故事",
    },
    {
        "id": "qbitai",
        "name": "量子位（中文 AI 资讯）",
        "kind": "rss",
        "url": "https://www.qbitai.com/feed",
        "homepage": "https://www.qbitai.com/",
        "default_enabled": True,
        "description": "量子位官方 RSS：中文 AI 科技资讯",
    },
    {
        "id": "reddit_localllama",
        "name": "Reddit r/LocalLLaMA",
        "kind": "reddit",
        "url": "https://www.reddit.com/r/LocalLLaMA/hot.json?limit=25&raw_json=1",
        "homepage": "https://www.reddit.com/r/LocalLLaMA/",
        "default_enabled": False,
        "note": "实测本机被 Reddit 限流（HTTP 403）；默认关闭，启用后可在设置中配置代理重试",
        "description": "Reddit 公开 hot.json：本地大模型社区热门讨论（过滤 18+ 贴）",
    },
    {
        "id": "civitai_safe",
        "name": "Civitai 热门模型（仅安全内容）",
        "kind": "civitai",
        "url": "https://civitai.com/api/v1/models?limit=20&sort=Most%20Downloaded&period=Week&nsfw=false",
        "homepage": "https://civitai.com/models",
        "default_enabled": False,
        "note": "实测本机直连超时；默认关闭，启用并配置代理后重试；仅保留已标记安全的模型与缩略图",
        "description": "Civitai 公开 API 本周热门模型；严格过滤 NSFW 模型、版本与图片",
    },
)


class CommunityError(ValueError):
    """无效的社区动态配置或请求。"""


# --------------------------------------------------------------------------- helpers
def _now_utc() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_datetime(value: Any) -> datetime | None:
    """Parse ISO-8601 / RFC-822 / epoch values into an aware UTC datetime."""

    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d{9,13}", text):
        number = float(text)
        if number > 10**11:
            number /= 1000.0
        with contextlib.suppress(OverflowError, OSError, ValueError):
            return datetime.fromtimestamp(number, tz=UTC)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    except ValueError:
        pass
    with contextlib.suppress(TypeError, ValueError, OverflowError):
        parsed_rfc = email.utils.parsedate_to_datetime(text)
        if parsed_rfc is not None:
            return parsed_rfc.replace(tzinfo=UTC) if parsed_rfc.tzinfo is None else parsed_rfc.astimezone(UTC)
    return None


def _timestamp(value: datetime | None) -> float:
    return value.timestamp() if value is not None else 0.0


def strip_html(raw: Any) -> str:
    text = str(raw or "")
    text = re.sub(r"(?is)<(script|style)\b[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return " ".join(html.unescape(text).split())


def clean_summary(raw: Any, limit: int = MAX_SUMMARY_CHARS) -> str:
    text = strip_html(raw)
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def safe_http_url(raw: Any) -> str:
    """Return an absolute http(s) URL or an empty string (rejects javascript/data/file)."""

    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text:
        return ""
    if text.startswith("//"):
        text = "https:" + text
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return ""
    return text


def _host_is_internal(host: str) -> bool:
    """True for loopback / private LAN / link-local / reserved / multicast / unspecified hosts."""

    if not host:
        return True
    lowered = host.lower()
    if lowered in {"localhost", "localhost.localdomain"}:
        return True
    if lowered.endswith((".localhost", ".local", ".internal", ".lan")):
        return True

    def _is_internal_ip(ip: ipaddress._BaseAddress) -> bool:
        mapped = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else None
        target = mapped if mapped is not None else ip
        return bool(
            target.is_loopback
            or target.is_private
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
        return _is_internal_ip(ip)
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, OSError):
        return False
    for _family, _type, _proto, _canon, sockaddr in infos:
        try:
            resolved = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            continue
        if _is_internal_ip(resolved):
            return True
    return False


def _ensure_public_source_url(url: str) -> str:
    """Reject non-http(s) URLs, embedded credentials and loopback/内网 targets for news sources."""

    message = "新闻来源地址不能指向本机回环或内网地址（仅支持公网 http/https 地址）"
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        raise CommunityError(message) from None
    if parsed.scheme not in {"http", "https"}:
        raise CommunityError(message)
    host = parsed.hostname or ""
    if not host:
        raise CommunityError(message)
    if parsed.username or parsed.password:
        raise CommunityError(message)
    if _host_is_internal(host):
        raise CommunityError(message)
    return url


def _first_image_url(raw_html: Any) -> str:
    match = re.search(r"""<img[^>]+src=["']([^"']+)["']""", str(raw_html or ""), flags=re.IGNORECASE)
    return safe_http_url(html.unescape(match.group(1))) if match else ""


def _as_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _fmt_int(value: int) -> str:
    return f"{value:,}"


def _item_id(source_id: str, url: str, title: str) -> str:
    digest = hashlib.sha1(f"{source_id}|{url}|{title}".encode()).hexdigest()[:14]
    return f"{source_id}:{digest}"


def _make_item(
    source: dict[str, Any],
    *,
    title: Any,
    url: Any,
    summary: Any = "",
    published: Any = None,
    updated: Any = None,
    author: Any = "",
    heat: Any = None,
    heat_label: str = "",
    stats: dict[str, Any] | None = None,
    tags: list[str] | None = None,
    thumbnail: Any = "",
    content_type: str = "article",
) -> dict[str, Any] | None:
    clean_title = clean_summary(title, 180)
    clean_url = safe_http_url(url)
    if not clean_title or not clean_url:
        return None
    published_dt = parse_datetime(published)
    updated_dt = parse_datetime(updated)
    heat_value: int | None
    if isinstance(heat, bool):
        heat_value = None
    elif isinstance(heat, (int, float)):
        heat_value = int(heat)
    else:
        heat_value = None
    clean_tags = [clean_summary(t, 32) for t in (tags or []) if str(t).strip()][:8]
    return {
        "id": _item_id(str(source.get("id") or ""), clean_url, clean_title),
        "source_id": str(source.get("id") or ""),
        "source_name": str(source.get("name") or ""),
        "source_kind": str(source.get("kind") or "rss"),
        "title": clean_title,
        "url": clean_url,
        "summary": clean_summary(summary),
        "published_at": _iso(published_dt) if published_dt else "",
        "updated_at": _iso(updated_dt) if updated_dt else "",
        "timestamp": _timestamp(published_dt or updated_dt),
        "author": clean_summary(author, 80),
        "heat": heat_value,
        "heat_label": clean_summary(heat_label, 80),
        "stats": stats or {},
        "tags": clean_tags,
        "thumbnail": safe_http_url(thumbnail),
        "content_type": content_type,
        "nsfw": False,
    }


# --------------------------------------------------------------------------- parsers
def parse_hf_models(data: Any, source: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        raise CommunityError("Hugging Face 返回格式异常（预期列表）")
    items: list[dict[str, Any]] = []
    for raw in data:
        if not isinstance(raw, dict):
            continue
        model_id = str(raw.get("id") or "").strip()
        if not model_id:
            continue
        tags = [
            str(t)
            for t in (raw.get("tags") or [])
            if str(t).strip() and not str(t).startswith(("license:", "region:", "arxiv:", "base_model:"))
        ]
        pipeline = str(raw.get("pipeline_tag") or "").strip()
        parts: list[str] = []
        if pipeline:
            parts.append(f"任务：{pipeline}")
        if tags:
            parts.append("标签：" + " / ".join(tags[:4]))
        if not parts:
            parts.append(f"作者：{raw.get('author') or model_id.split('/')[0]}")
        likes = _as_int(raw.get("likes"))
        downloads = _as_int(raw.get("downloads"))
        trending = _as_int(raw.get("trendingScore"))
        label_parts: list[str] = []
        if likes:
            label_parts.append(f"{_fmt_int(likes)} 赞")
        if downloads:
            label_parts.append(f"{_fmt_int(downloads)} 下载")
        item = _make_item(
            source,
            title=model_id,
            url=f"https://huggingface.co/{model_id}",
            summary=" · ".join(parts),
            published=raw.get("createdAt") or raw.get("lastModified"),
            updated=raw.get("lastModified"),
            author=raw.get("author") or model_id.split("/")[0],
            heat=likes or trending,
            heat_label=" · ".join(label_parts) or (f"热度 {_fmt_int(trending)}" if trending else ""),
            stats={"likes": likes, "downloads": downloads, "trending": trending, "pipeline_tag": pipeline},
            tags=tags[:8],
            thumbnail="",
            content_type="model",
        )
        if item:
            items.append(item)
    return items


def parse_github_repos(data: Any, source: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise CommunityError("GitHub 返回格式异常（缺少 items）")
    items: list[dict[str, Any]] = []
    for raw in data["items"]:
        if not isinstance(raw, dict):
            continue
        full_name = str(raw.get("full_name") or raw.get("name") or "").strip()
        url = raw.get("html_url") or (f"https://github.com/{full_name}" if full_name else "")
        if not full_name:
            continue
        description = clean_summary(raw.get("description") or "暂无简介", 180)
        language = str(raw.get("language") or "").strip()
        topics = [str(t) for t in (raw.get("topics") or []) if str(t).strip()]
        meta = [p for p in (language, " / ".join(topics[:4])) if p]
        summary = description + (" · " + " · ".join(meta) if meta else "")
        stars = _as_int(raw.get("stargazers_count"))
        forks = _as_int(raw.get("forks_count"))
        label = f"{_fmt_int(stars)} Star" + (f" · {_fmt_int(forks)} Fork" if forks else "")
        owner = raw.get("owner") if isinstance(raw.get("owner"), dict) else {}
        item = _make_item(
            source,
            title=full_name,
            url=url,
            summary=summary,
            published=raw.get("created_at") or raw.get("pushed_at"),
            updated=raw.get("pushed_at") or raw.get("updated_at"),
            author=owner.get("login") or full_name.split("/")[0],
            heat=stars,
            heat_label=label,
            stats={"stars": stars, "forks": forks, "language": language},
            tags=topics[:8],
            thumbnail="",
            content_type="repo",
        )
        if item:
            items.append(item)
    return items


def parse_reddit(data: Any, source: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(data, dict) or not isinstance((data.get("data") or {}).get("children"), list):
        raise CommunityError("Reddit 返回格式异常")
    items: list[dict[str, Any]] = []
    for child in data["data"]["children"]:
        if not isinstance(child, dict):
            continue
        raw = child.get("data") if isinstance(child.get("data"), dict) else {}
        if not raw or raw.get("over_18") or raw.get("nsfw"):
            continue
        title = raw.get("title")
        permalink = str(raw.get("permalink") or "").strip()
        discussion_url = safe_http_url("https://www.reddit.com" + permalink) if permalink.startswith("/") else ""
        external_url = safe_http_url(raw.get("url"))
        url = discussion_url or external_url
        if not url:
            continue
        summary = clean_summary(raw.get("selftext") or raw.get("link_flair_text") or "")
        ups = _as_int(raw.get("ups"))
        comments = _as_int(raw.get("num_comments"))
        thumb = safe_http_url(raw.get("thumbnail"))
        if "reddit" in thumb.lower() and not thumb.lower().startswith("https://"):
            thumb = ""
        item = _make_item(
            source,
            title=title,
            url=url,
            summary=summary,
            published=raw.get("created_utc"),
            updated=raw.get("edited") if isinstance(raw.get("edited"), (int, float)) else None,
            author=raw.get("author"),
            heat=ups,
            heat_label=f"{_fmt_int(ups)} 顶 · {_fmt_int(comments)} 评论",
            stats={"ups": ups, "comments": comments},
            tags=[str(raw.get("link_flair_text"))] if raw.get("link_flair_text") else [],
            thumbnail=thumb,
            content_type="story",
        )
        if item:
            items.append(item)
    return items


def parse_hn(data: Any, source: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(data, dict) or not isinstance(data.get("hits"), list):
        raise CommunityError("Hacker News 返回格式异常（缺少 hits）")
    items: list[dict[str, Any]] = []
    for raw in data["hits"]:
        if not isinstance(raw, dict):
            continue
        object_id = str(raw.get("objectID") or raw.get("story_id") or "").strip()
        title = raw.get("title")
        discuss_url = f"https://news.ycombinator.com/item?id={object_id}" if object_id else ""
        url = safe_http_url(raw.get("url")) or discuss_url
        if not url:
            continue
        points = _as_int(raw.get("points"))
        comments = _as_int(raw.get("num_comments"))
        summary = clean_summary(raw.get("story_text") or "")
        if not summary:
            summary = f"Hacker News 社区讨论 · {raw.get('author') or 'unknown'}"
        item = _make_item(
            source,
            title=title,
            url=url,
            summary=summary,
            published=raw.get("created_at"),
            updated=raw.get("updated_at"),
            author=raw.get("author"),
            heat=points,
            heat_label=f"{_fmt_int(points)} 分 · {_fmt_int(comments)} 评论",
            stats={"points": points, "comments": comments},
            thumbnail="",
            content_type="story",
        )
        if item:
            items.append(item)
    return items


def _civitai_level_safe(value: Any) -> bool:
    if value is None or value == "":
        return True
    if isinstance(value, bool):
        return False
    try:
        level = int(value)
    except (TypeError, ValueError):
        return False
    return level in _CIVITAI_SAFE_LEVELS


def _civitai_tags_unsafe(tags: Any) -> bool:
    for raw in tags or []:
        tag = str(raw or "").strip().lower().replace("_", " ").replace("-", " ")
        if not tag:
            continue
        if tag in _CIVITAI_NSFW_TAGS or any(part in tag for part in _CIVITAI_NSFW_TAG_PARTS):
            return True
    return False


def is_civitai_model_safe(model: Any) -> bool:
    """Strict allow-list check: only explicitly safe Civitai models pass."""

    if not isinstance(model, dict):
        return False
    # Require an explicit ``nsfw: false`` at model level; missing/truthy is rejected.
    if model.get("nsfw") is not False:
        return False
    if not _civitai_level_safe(model.get("nsfwLevel")):
        return False
    if _civitai_tags_unsafe(model.get("tags")):
        return False
    versions = model.get("modelVersions")
    if not isinstance(versions, list) or not versions:
        return False
    for version in versions:
        if not isinstance(version, dict):
            return False
        if version.get("nsfw") is True:
            return False
        if not _civitai_level_safe(version.get("nsfwLevel")):
            return False
        images = version.get("images")
        if isinstance(images, list):
            for image in images:
                if not isinstance(image, dict):
                    continue
                if image.get("nsfw") is True or not _civitai_level_safe(image.get("nsfwLevel")):
                    return False
    return True


def _civitai_thumbnail(model: dict[str, Any]) -> str:
    versions = model.get("modelVersions")
    if not isinstance(versions, list):
        return ""
    for version in versions:
        if not isinstance(version, dict):
            continue
        for image in version.get("images") or []:
            if not isinstance(image, dict):
                continue
            if image.get("nsfw") is True or not _civitai_level_safe(image.get("nsfwLevel")):
                continue
            url = safe_http_url(image.get("url"))
            if url:
                return url
    return ""


def parse_civitai(data: Any, source: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise CommunityError("Civitai 返回格式异常（缺少 items）")
    items: list[dict[str, Any]] = []
    for raw in data["items"]:
        if not is_civitai_model_safe(raw):
            continue
        model_id = raw.get("id")
        if model_id is None:
            continue
        versions = raw.get("modelVersions") if isinstance(raw.get("modelVersions"), list) else []
        first = versions[0] if versions and isinstance(versions[0], dict) else {}
        creator = raw.get("creator") if isinstance(raw.get("creator"), dict) else {}
        stats = raw.get("stats") if isinstance(raw.get("stats"), dict) else {}
        downloads = _as_int(stats.get("downloadCount") or first.get("stats", {}).get("downloadCount"))
        thumbs = _as_int(stats.get("thumbsUpCount") or first.get("stats", {}).get("thumbsUpCount"))
        description = clean_summary(raw.get("description") or "", 160)
        meta = [
            part
            for part in (
                str(raw.get("type") or "").strip(),
                str(first.get("baseModel") or "").strip(),
                f"作者 {creator.get('username')}" if creator.get("username") else "",
            )
            if part
        ]
        summary = description or " · ".join(meta) or "Civitai 模型"
        if meta and description:
            summary = f"{description} · {' · '.join(meta)}"
        label_parts = []
        if downloads:
            label_parts.append(f"{_fmt_int(downloads)} 下载")
        if thumbs:
            label_parts.append(f"{_fmt_int(thumbs)} 赞")
        item = _make_item(
            source,
            title=raw.get("name") or f"Civitai 模型 #{model_id}",
            url=f"https://civitai.com/models/{model_id}",
            summary=summary,
            published=raw.get("createdAt") or first.get("createdAt") or first.get("publishedAt"),
            updated=raw.get("updatedAt") or first.get("updatedAt"),
            author=creator.get("username"),
            heat=downloads or thumbs,
            heat_label=" · ".join(label_parts),
            stats={"downloads": downloads, "thumbsUp": thumbs},
            tags=[str(t) for t in (raw.get("tags") or [])][:8],
            thumbnail=_civitai_thumbnail(raw),
            content_type="model",
        )
        if item:
            items.append(item)
    return items


def _local_name(tag: Any) -> str:
    return str(tag).rsplit("}", 1)[-1].lower()


def _first_child(elem: ET.Element, names: tuple[str, ...]) -> ET.Element | None:
    for child in list(elem):
        if _local_name(child.tag) in names:
            return child
    return None


def _child_text(elem: ET.Element, names: tuple[str, ...]) -> str:
    for name in names:
        for child in list(elem):
            if _local_name(child.tag) == name:
                return "".join(child.itertext()).strip()
    return ""


def _atom_link(entry: ET.Element) -> str:
    fallback = ""
    for child in list(entry):
        if _local_name(child.tag) != "link":
            continue
        href = safe_http_url(child.attrib.get("href"))
        if not href:
            continue
        rel = str(child.attrib.get("rel") or "alternate").lower()
        if rel == "alternate":
            return href
        if not fallback:
            fallback = href
    if fallback:
        return fallback
    return safe_http_url(_child_text(entry, ("link", "id")))


def _rss_link(item: ET.Element) -> str:
    link = _first_child(item, ("link",))
    if link is not None:
        text = link.text.strip() if link.text else ""
        url = safe_http_url(text) or safe_http_url(link.attrib.get("href"))
        if url:
            return url
    guid = _condition_text(item, ("guid", "id"))
    return safe_http_url(guid)


def _condition_text(elem: ET.Element, names: tuple[str, ...]) -> str:
    return _child_text(elem, names)


def _rss_thumbnail(item: ET.Element, raw_html: str) -> str:
    for child in item.iter():
        local = _local_name(child.tag)
        if local in {"enclosure", "content", "thumbnail"}:
            url = safe_http_url(child.attrib.get("url") or child.attrib.get("href"))
            if url:
                return url
    return _first_image_url(raw_html)


def parse_rss_atom(payload: str | bytes, source: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse RSS 2.0 / RSS 1.0 / Atom feeds with a small stdlib XML parser."""

    raw_bytes = payload.encode("utf-8") if isinstance(payload, str) else payload
    try:
        root = ET.fromstring(raw_bytes)
    except ET.ParseError as exc:
        raise CommunityError(f"新闻来源不是有效的 RSS/Atom：{exc}") from None
    entries = [elem for elem in root.iter() if _local_name(elem.tag) in {"item", "entry"}]
    items: list[dict[str, Any]] = []
    for entry in entries:
        title = _child_text(entry, ("title",))
        atom = _local_name(entry.tag) == "entry"
        url = _atom_link(entry) if atom else _rss_link(entry)
        if not url:
            continue
        content_raw = _child_text(entry, ("encoded", "content", "description", "summary"))
        summary = clean_summary(content_raw)
        published = _child_text(entry, ("pubdate", "published", "date", "created", "updated"))
        updated = _child_text(entry, ("updated", "modified", "pubdate"))
        author = _child_text(entry, ("creator", "author", "name"))
        tags = [
            "".join(child.itertext()).strip()
            for child in list(entry)
            if _local_name(child.tag) in {"category", "subject"} and "".join(child.itertext()).strip()
        ]
        thumb = _rss_thumbnail(entry, content_raw)
        item = _make_item(
            source,
            title=title,
            url=url,
            summary=summary,
            published=published or updated,
            updated=updated,
            author=author,
            heat=None,
            heat_label="",
            stats={},
            tags=tags[:8],
            thumbnail=thumb,
            content_type="article",
        )
        if item:
            items.append(item)
    return items


def parse_source_payload(kind: str, text: str, source: dict[str, Any]) -> list[dict[str, Any]]:
    """Decode a fetched payload and dispatch to the matching parser."""

    normalized_kind = str(kind or "rss").lower()
    if normalized_kind in {"rss", "atom", "custom"}:
        return parse_rss_atom(text, source)
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise CommunityError(f"返回数据不是有效 JSON：{exc}") from None
    parsers = {
        "hf": parse_hf_models,
        "github": parse_github_repos,
        "reddit": parse_reddit,
        "hn": parse_hn,
        "civitai": parse_civitai,
    }
    parser = parsers.get(normalized_kind)
    if parser is None:
        raise CommunityError(f"未知的来源类型：{kind}")
    return parser(data, source)


# --------------------------------------------------------------------------- service
class CommunityService:
    """Local-only read-only community feed aggregation + cache."""

    def __init__(
        self,
        container: Any,
        *,
        client_factory: Any | None = None,
        sleep_fn: Any | None = None,
        now_fn: Any | None = None,
    ):
        self.c = container
        self.paths = container.paths
        self.cache_file: Path = Path(self.paths.data_dir) / "community_cache.json"
        self._client_factory = client_factory
        self._sleep = sleep_fn or time.sleep
        self._now = now_fn or _now_utc
        self._cache_lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self.ai = CommunityAIService(container)

    # ------------------------------------------------------------- settings
    def _settings_snapshot(self) -> dict[str, Any]:
        try:
            data = self.c.settings.get()
        except Exception as exc:  # noqa: BLE001 - settings should never crash the feed
            logger.debug("读取社区设置失败：%s", exc)
            data = {}
        return data if isinstance(data, dict) else {}

    def _cfg(self) -> dict[str, Any]:
        data = self._settings_snapshot().get("community")
        cfg = copy.deepcopy(DEFAULT_COMMUNITY_SETTINGS)
        if isinstance(data, dict):
            for key in cfg:
                if key in data and data[key] is not None:
                    cfg[key] = copy.deepcopy(data[key])
        return cfg

    def _effective_proxy(self, cfg: dict[str, Any] | None = None) -> str:
        cfg = cfg or self._cfg()
        proxy = str(cfg.get("proxy") or "").strip()
        if proxy:
            return proxy
        network = self._settings_snapshot().get("network") or {}
        return str(network.get("proxy") or "").strip() if isinstance(network, dict) else ""

    @staticmethod
    def _network_disabled() -> bool:
        return os.environ.get("LAH_DISABLE_NETWORK", "").strip().lower() in {"1", "true", "yes", "on"}

    def list_sources(self) -> list[dict[str, Any]]:
        cfg = self._cfg()
        removed = {str(item) for item in (cfg.get("removed_sources") or [])}
        overrides = cfg.get("source_overrides") if isinstance(cfg.get("source_overrides"), dict) else {}
        result: list[dict[str, Any]] = []
        for spec in BUILTIN_SOURCES:
            if spec["id"] in removed:
                continue
            enabled = bool(overrides.get(spec["id"], spec["default_enabled"]))
            result.append(
                {
                    "id": spec["id"],
                    "name": spec["name"],
                    "kind": spec["kind"],
                    "url": spec["url"],
                    "homepage": spec.get("homepage") or "",
                    "description": spec.get("description") or "",
                    "note": spec.get("note") or "",
                    "builtin": True,
                    "enabled": enabled,
                    "default_enabled": bool(spec["default_enabled"]),
                    "since_days": spec.get("since_days"),
                }
            )
        for raw in cfg.get("custom_sources") or []:
            if not isinstance(raw, dict):
                continue
            url = safe_http_url(raw.get("url"))
            if not url:
                continue
            source_id = str(raw.get("id") or self._custom_id(url))
            result.append(
                {
                    "id": source_id,
                    "name": str(raw.get("name") or self._default_custom_name(url))[:80],
                    "kind": "rss",
                    "url": url,
                    "homepage": "",
                    "description": "自定义 RSS / Atom 新闻来源",
                    "note": "",
                    "builtin": False,
                    "enabled": bool(raw.get("enabled", True)),
                    "default_enabled": True,
                    "since_days": None,
                }
            )
        return result

    def _visible_source(self, source_id: str) -> dict[str, Any] | None:
        return next((s for s in self.list_sources() if s["id"] == source_id), None)

    @staticmethod
    def _custom_id(url: str) -> str:
        return "custom_" + hashlib.sha1(url.strip().encode()).hexdigest()[:10]

    @staticmethod
    def _default_custom_name(url: str) -> str:
        try:
            host = urllib.parse.urlsplit(url).hostname or url
        except ValueError:
            host = url
        return host[:80] or "自定义新闻来源"

    def _validate_custom(self, name: Any, url: Any) -> tuple[str, str]:
        clean_url = safe_http_url(str(url or "").strip())
        if not clean_url:
            raise CommunityError("新闻来源地址必须以 http:// 或 https:// 开头")
        _ensure_public_source_url(clean_url)
        if len(clean_url) > 500:
            raise CommunityError("新闻来源地址过长（最多 500 个字符）")
        clean_name = str(name or "").strip()
        if not clean_name:
            clean_name = self._default_custom_name(clean_url)
        if len(clean_name) > 80:
            raise CommunityError("新闻来源名称过长（最多 80 个字符）")
        return clean_name, clean_url

    def _save_custom_sources(self, sources: list[dict[str, Any]]) -> None:
        if len(sources) > MAX_CUSTOM_SOURCES:
            raise CommunityError(f"自定义新闻来源最多 {MAX_CUSTOM_SOURCES} 个")
        self.c.settings.update({"community": {"custom_sources": sources}})

    def add_custom_source(self, name: Any, url: Any, enabled: bool = True) -> dict[str, Any]:
        if not isinstance(enabled, bool):
            raise CommunityError("enabled 必须是布尔值")
        clean_name, clean_url = self._validate_custom(name, url)
        cfg = self._cfg()
        custom = [dict(item) for item in (cfg.get("custom_sources") or []) if isinstance(item, dict)]
        source_id = self._custom_id(clean_url)
        for existing in custom:
            if self._custom_id(str(existing.get("url") or "")) == source_id or existing.get("id") == source_id:
                existing["name"] = clean_name
                existing["enabled"] = enabled
                self._save_custom_sources(custom)
                return self._visible_source(source_id) or {}
        if len(custom) >= MAX_CUSTOM_SOURCES:
            raise CommunityError(f"自定义新闻来源最多 {MAX_CUSTOM_SOURCES} 个")
        custom.append({"id": source_id, "name": clean_name, "url": clean_url, "enabled": enabled})
        self._save_custom_sources(custom)
        return self._visible_source(source_id) or {}

    def toggle_source(self, source_id: str, enabled: Any) -> dict[str, Any]:
        if not isinstance(enabled, bool):
            raise CommunityError("enabled 必须是布尔值")
        source = self._visible_source(source_id)
        if source is None:
            raise CommunityError("来源不存在")
        cfg = self._cfg()
        if source["builtin"]:
            overrides = dict(cfg.get("source_overrides") or {})
            overrides[source_id] = enabled
            self.c.settings.update({"community": {"source_overrides": overrides}})
        else:
            custom = [dict(item) for item in (cfg.get("custom_sources") or []) if isinstance(item, dict)]
            for item in custom:
                if str(item.get("id") or self._custom_id(str(item.get("url") or ""))) == source_id:
                    item["enabled"] = enabled
            self._save_custom_sources(custom)
        return self._visible_source(source_id) or {}

    def remove_source(self, source_id: str) -> dict[str, Any]:
        source = self._visible_source(source_id)
        if source is None:
            raise CommunityError("来源不存在")
        cfg = self._cfg()
        if source["builtin"]:
            removed = list(dict.fromkeys([*(cfg.get("removed_sources") or []), source_id]))
            overrides = dict(cfg.get("source_overrides") or {})
            overrides[source_id] = False
            self.c.settings.update({"community": {"removed_sources": removed, "source_overrides": overrides}})
        else:
            custom = [
                dict(item)
                for item in (cfg.get("custom_sources") or [])
                if isinstance(item, dict)
                and str(item.get("id") or self._custom_id(str(item.get("url") or ""))) != source_id
            ]
            self._save_custom_sources(custom)
        return {"removed": source_id, "sources": self.list_sources()}

    def restore_defaults(self) -> dict[str, Any]:
        overrides = {spec["id"]: bool(spec["default_enabled"]) for spec in BUILTIN_SOURCES}
        self.c.settings.update({"community": {"removed_sources": [], "source_overrides": overrides}})
        return {"sources": self.list_sources()}

    def export_sources(self) -> dict[str, Any]:
        custom = []
        for source in self.list_sources():
            if source["builtin"]:
                continue
            custom.append({"name": source["name"], "url": source["url"], "enabled": bool(source["enabled"])})
        return {"version": 1, "exported_at": _iso(self._now()), "custom_sources": custom}

    @staticmethod
    def _parse_opml(payload: str) -> list[dict[str, Any]]:
        try:
            root = ET.fromstring(payload.encode("utf-8"))
        except ET.ParseError as exc:
            raise CommunityError(f"OPML 解析失败：{exc}") from None
        result: list[dict[str, Any]] = []
        for elem in root.iter():
            if _local_name(elem.tag) != "outline":
                continue
            url = elem.attrib.get("xmlUrl") or elem.attrib.get("xmlurl") or elem.attrib.get("xml_url")
            if not url:
                continue
            title = elem.attrib.get("title") or elem.attrib.get("text") or ""
            result.append({"name": title, "url": url, "enabled": True})
        return result

    def import_sources(self, payload: Any) -> dict[str, Any]:
        raw_items: Any = payload
        if isinstance(payload, str):
            text = payload.strip()
            if text.startswith("<"):
                raw_items = self._parse_opml(text)
            else:
                try:
                    raw_items = json.loads(text)
                except json.JSONDecodeError as exc:
                    raise CommunityError(f"导入内容不是有效 JSON/OPML：{exc}") from None
        if isinstance(raw_items, dict):
            if isinstance(raw_items.get("custom_sources"), list):
                raw_items = raw_items["custom_sources"]
            elif isinstance(raw_items.get("sources"), list):
                raw_items = raw_items["sources"]
            else:
                raw_items = [raw_items]
        if not isinstance(raw_items, list):
            raise CommunityError("导入内容格式应为 {custom_sources: [...]} 或新闻来源列表")
        cfg = self._cfg()
        custom = [dict(item) for item in (cfg.get("custom_sources") or []) if isinstance(item, dict)]
        added = 0
        updated = 0
        skipped = 0
        for raw in raw_items:
            if not isinstance(raw, dict):
                skipped += 1
                continue
            try:
                clean_name, clean_url = self._validate_custom(raw.get("name") or raw.get("title"), raw.get("url"))
            except CommunityError:
                skipped += 1
                continue
            enabled = bool(raw.get("enabled", True))
            source_id = self._custom_id(clean_url)
            existing = next(
                (
                    item
                    for item in custom
                    if str(item.get("id") or self._custom_id(str(item.get("url") or ""))) == source_id
                ),
                None,
            )
            if existing is not None:
                existing["name"] = clean_name
                existing["enabled"] = enabled
                updated += 1
            else:
                if len(custom) >= MAX_CUSTOM_SOURCES:
                    skipped += 1
                    continue
                custom.append({"id": source_id, "name": clean_name, "url": clean_url, "enabled": enabled})
                added += 1
        self._save_custom_sources(custom)
        return {"added": added, "updated": updated, "skipped": skipped, "sources": self.list_sources()}

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise CommunityError("settings patch must be an object")
        allowed = set(DEFAULT_COMMUNITY_SETTINGS)
        unknown = set(patch) - allowed
        if unknown:
            raise CommunityError("unknown community setting: " + ", ".join(sorted(unknown)))
        # Source CRUD goes through dedicated methods; allow direct replacement of lists for advanced clients.
        self.c.settings.update({"community": patch})
        return self.get_settings_payload()

    def get_settings_payload(self) -> dict[str, Any]:
        cfg = self._cfg()
        return {
            "timeout_seconds": cfg.get("timeout_seconds", DEFAULT_COMMUNITY_SETTINGS["timeout_seconds"]),
            "cache_ttl_minutes": cfg.get("cache_ttl_minutes", DEFAULT_COMMUNITY_SETTINGS["cache_ttl_minutes"]),
            "max_items_per_source": cfg.get("max_items_per_source", DEFAULT_COMMUNITY_SETTINGS["max_items_per_source"]),
            "proxy": str(cfg.get("proxy") or ""),
            "effective_proxy": self._effective_proxy(cfg),
            "cache_file": str(self.cache_file),
            "sources": self.list_sources(),
            "offline": self._network_disabled(),
        }

    # ----------------------------------------------------------------- cache
    def _empty_cache(self) -> dict[str, Any]:
        return {"version": CACHE_VERSION, "updated_at": "", "sources": {}}

    def _read_cache(self) -> dict[str, Any]:
        with self._cache_lock:
            if not self.cache_file.exists():
                return self._empty_cache()
            try:
                raw = json.loads(self.cache_file.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                logger.debug("读取社区缓存失败：%s", exc)
                return self._empty_cache()
            if not isinstance(raw, dict) or not isinstance(raw.get("sources"), dict):
                return self._empty_cache()
            return raw

    def _write_cache(self, cache: dict[str, Any]) -> None:
        with self._cache_lock:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.cache_file)

    def clear_cache(self) -> dict[str, Any]:
        with self._cache_lock:
            removed = False
            with contextlib.suppress(OSError):
                if self.cache_file.exists():
                    self.cache_file.unlink()
                    removed = True
            tmp = self.cache_file.with_suffix(".json.tmp")
            with contextlib.suppress(OSError):
                if tmp.exists():
                    tmp.unlink()
            return {"cleared": True, "removed": removed, "updated_at": "", "sources": []}

    def _status_from_cache(self, cache: dict[str, Any]) -> list[dict[str, Any]]:
        cached = cache.get("sources") if isinstance(cache.get("sources"), dict) else {}
        statuses: list[dict[str, Any]] = []
        for source in self.list_sources():
            entry = cached.get(source["id"]) if isinstance(cached.get(source["id"]), dict) else {}
            items = entry.get("items") if isinstance(entry.get("items"), list) else []
            statuses.append(
                {
                    **source,
                    "ok": bool(entry.get("ok")) if entry else False,
                    "error": str(entry.get("error") or ""),
                    "item_count": len(items) if source["enabled"] else 0,
                    "fetched_at": str(entry.get("fetched_at") or ""),
                    "checked_at": str(entry.get("checked_at") or entry.get("fetched_at") or ""),
                    "stale": bool(entry.get("stale")) if entry else False,
                    "attempts": int(entry.get("attempts") or 0) if entry else 0,
                    "duration_ms": int(entry.get("duration_ms") or 0) if entry else 0,
                }
            )
        return statuses

    def _last_updated(self, cache: dict[str, Any]) -> str:
        stamps: list[str] = []
        for entry in (cache.get("sources") or {}).values():
            if isinstance(entry, dict) and entry.get("fetched_at"):
                stamps.append(str(entry["fetched_at"]))
        return max(stamps) if stamps else ""

    def _needs_refresh(self, cache: dict[str, Any], active: list[dict[str, Any]], ttl_minutes: int) -> bool:
        cached = cache.get("sources") if isinstance(cache.get("sources"), dict) else {}
        now = self._now()
        ttl_seconds = max(1, int(ttl_minutes)) * 60
        for source in active:
            entry = cached.get(source["id"])
            if not isinstance(entry, dict):
                return True
            stamp = entry.get("checked_at") or entry.get("fetched_at")
            parsed = parse_datetime(stamp)
            if parsed is None or (now - parsed).total_seconds() > ttl_seconds:
                return True
        return False

    # ---------------------------------------------------------------- fetching
    def _resolve_url(self, source: dict[str, Any], now: datetime) -> str:
        url = str(source.get("url") or "")
        if "{since}" in url:
            days = _as_int(source.get("since_days")) or 30
            url = url.replace("{since}", (now - timedelta(days=days)).strftime("%Y-%m-%d"))
        return url

    def _http_get(self, url: str, timeout: float, proxy: str) -> tuple[int, str, str]:
        """Fetch one URL; returns ``(status_code, text, content_type)``.

        Redirects are followed manually so every hop can be re-checked against the
        public-source allowlist (SSRF / open-redirect defence).
        """

        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, application/atom+xml, application/rss+xml, application/xml, text/xml, */*",
        }
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(timeout),
            "follow_redirects": False,
            "trust_env": False,
            "headers": headers,
        }
        if proxy:
            kwargs["proxy"] = proxy
        client_cm = self._client_factory(**kwargs) if self._client_factory is not None else httpx.Client(**kwargs)
        visited: set[str] = set()
        current = url
        with client_cm as client:
            for _hop in range(MAX_SOURCE_REDIRECTS):
                _ensure_public_source_url(current)
                response = client.get(current)
                content = response.content
                if len(content) > MAX_RESPONSE_BYTES:
                    raise CommunityError("响应内容过大，已跳过")
                status = response.status_code
                if status not in {301, 302, 303, 307, 308}:
                    return int(status), response.text, str(response.headers.get("content-type") or "")
                location = response.headers.get("location")
                if not location:
                    return int(status), response.text, str(response.headers.get("content-type") or "")
                next_url = urllib.parse.urljoin(current, location)
                _ensure_public_source_url(next_url)
                if next_url in visited:
                    raise CommunityError("重定向循环")
                visited.add(current)
                current = next_url
            raise CommunityError("重定向次数过多")

    def _fetch_one(self, source: dict[str, Any], cfg: dict[str, Any], now: datetime) -> dict[str, Any]:
        url = self._resolve_url(source, now)
        timeout = float(cfg.get("timeout_seconds") or DEFAULT_COMMUNITY_SETTINGS["timeout_seconds"])
        proxy = self._effective_proxy(cfg)
        max_items = max(1, int(cfg.get("max_items_per_source") or DEFAULT_COMMUNITY_SETTINGS["max_items_per_source"]))
        started = time.monotonic()
        last_error = "未知错误"
        attempts = 0
        for attempt in range(1, _RETRY_ATTEMPTS + 1):
            attempts = attempt
            try:
                _ensure_public_source_url(url)
                status, text, _content_type = self._http_get(url, timeout, proxy)
                if status != 200:
                    suffix = "（可能被限流）" if status in {403, 429} else ""
                    last_error = f"HTTP {status}{suffix}"
                    if (status in {408, 425, 429} or status >= 500) and attempt < _RETRY_ATTEMPTS:
                        self._sleep(_RETRY_BACKOFF_SECONDS * attempt)
                        continue
                    break
                parsed = parse_source_payload(str(source.get("kind") or "rss"), text, source)
                items = [item for item in parsed if isinstance(item, dict)][:max_items]
                return {
                    "source_id": source["id"],
                    "ok": True,
                    "error": "",
                    "items": items,
                    "fetched_at": _iso(now),
                    "checked_at": _iso(now),
                    "stale": False,
                    "attempts": attempts,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                }
            except httpx.TimeoutException:
                last_error = f"请求超时（{timeout:g}s）"
            except httpx.ConnectError as exc:
                last_error = f"连接失败：{exc}".strip("：")
            except httpx.HTTPError as exc:
                last_error = f"网络错误：{exc}"
            except CommunityError as exc:
                last_error = str(exc)
                break
            except Exception as exc:  # noqa: BLE001 - isolate each source
                logger.debug("社区源 %s 拉取异常：%s", source.get("id"), exc)
                last_error = f"拉取失败：{exc}"
                break
            if attempt < _RETRY_ATTEMPTS:
                self._sleep(_RETRY_BACKOFF_SECONDS * attempt)
        if source.get("id") == "hf_trending" and not proxy and last_error:
            last_error = f"{last_error}（Hugging Face 在部分网络需配置代理后重试）"
        return {
            "source_id": source["id"],
            "ok": False,
            "error": last_error,
            "items": [],
            "fetched_at": "",
            "checked_at": _iso(now),
            "stale": False,
            "attempts": attempts,
            "duration_ms": int((time.monotonic() - started) * 1000),
        }

    def refresh(self) -> dict[str, Any]:
        """Fetch all enabled sources concurrently with per-source isolation + retries."""

        with self._refresh_lock:
            cfg = self._cfg()
            now = self._now()
            old_cache = self._read_cache()
            old_sources = old_cache.get("sources") if isinstance(old_cache.get("sources"), dict) else {}
            sources = [s for s in self.list_sources() if s.get("enabled")]
            results: dict[str, dict[str, Any]] = {}
            offline = self._network_disabled()
            if offline:
                for source in sources:
                    results[source["id"]] = {
                        "source_id": source["id"],
                        "ok": False,
                        "error": "离线模式（LAH_DISABLE_NETWORK）已开启，显示上次缓存",
                        "items": [],
                        "fetched_at": "",
                        "checked_at": _iso(now),
                        "stale": False,
                        "attempts": 0,
                        "duration_ms": 0,
                    }
            elif sources:
                workers = min(8, len(sources))
                with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                    future_map = {pool.submit(self._fetch_one, source, cfg, now): source for source in sources}
                    for future in concurrent.futures.as_completed(future_map):
                        source = future_map[future]
                        try:
                            results[source["id"]] = future.result()
                        except Exception as exc:  # noqa: BLE001 - one source must not break the batch
                            logger.debug("社区源 %s 并发任务失败：%s", source["id"], exc)
                            results[source["id"]] = {
                                "source_id": source["id"],
                                "ok": False,
                                "error": f"拉取失败：{exc}",
                                "items": [],
                                "fetched_at": "",
                                "checked_at": _iso(now),
                                "stale": False,
                                "attempts": _RETRY_ATTEMPTS,
                                "duration_ms": 0,
                            }
            visible_ids = {source["id"] for source in self.list_sources()}
            merged_sources: dict[str, dict[str, Any]] = {}
            for source_id, entry in old_sources.items():
                if source_id in visible_ids and isinstance(entry, dict):
                    merged_sources[source_id] = copy.deepcopy(entry)
            ok_count = 0
            failed_count = 0
            for source in sources:
                source_id = source["id"]
                result = results.get(source_id) or {}
                previous = old_sources.get(source_id) if isinstance(old_sources.get(source_id), dict) else {}
                if result.get("ok"):
                    ok_count += 1
                    merged_sources[source_id] = {
                        "source_id": source_id,
                        "ok": True,
                        "error": "",
                        "items": result.get("items") or [],
                        "fetched_at": result.get("fetched_at") or _iso(now),
                        "checked_at": result.get("checked_at") or _iso(now),
                        "stale": False,
                        "attempts": result.get("attempts") or 0,
                        "duration_ms": result.get("duration_ms") or 0,
                    }
                else:
                    failed_count += 1
                    previous_items = previous.get("items") if isinstance(previous.get("items"), list) else []
                    merged_sources[source_id] = {
                        **previous,
                        "source_id": source_id,
                        "ok": False,
                        "error": str(result.get("error") or "拉取失败"),
                        "items": previous_items,
                        "fetched_at": str(previous.get("fetched_at") or ""),
                        "checked_at": _iso(now),
                        "stale": bool(previous_items),
                        "attempts": result.get("attempts") or 0,
                        "duration_ms": result.get("duration_ms") or 0,
                    }
            new_cache = {
                "version": CACHE_VERSION,
                "updated_at": _iso(now),
                "sources": merged_sources,
            }
            self._write_cache(new_cache)
            return {
                "updated_at": new_cache["updated_at"],
                "last_updated": self._last_updated(new_cache),
                "ok_count": ok_count,
                "failed_count": failed_count,
                "offline": offline,
                "sources": self._status_from_cache(new_cache),
            }

    # ------------------------------------------------------------------- feed
    def get_feed(
        self,
        *,
        source: str = "all",
        query: str = "",
        sort: str = "latest",
        refresh: bool = False,
        limit: int = 120,
    ) -> dict[str, Any]:
        if sort not in {"latest", "today", "week"}:
            raise CommunityError("sort 必须是 latest / today / week")
        if refresh:
            self.refresh()
        cfg = self._cfg()
        cache = self._read_cache()
        visible = self.list_sources()
        active = [s for s in visible if s.get("enabled")]
        active_ids = {s["id"] for s in active}
        cached = cache.get("sources") if isinstance(cache.get("sources"), dict) else {}
        now = self._now()
        local_now = now.astimezone()
        start_ts = 0.0
        if sort == "today":
            start_dt = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
            start_ts = start_dt.astimezone(UTC).timestamp()
        elif sort == "week":
            start_ts = (now - timedelta(days=7)).timestamp()
        terms = [term for term in str(query or "").lower().split() if term]
        collected: list[dict[str, Any]] = []
        for source_id, entry in cached.items():
            if source_id not in active_ids or not isinstance(entry, dict):
                continue
            if source != "all" and source_id != source:
                continue
            entry_stale = bool(entry.get("stale")) or not bool(entry.get("ok"))
            for raw in entry.get("items") or []:
                if not isinstance(raw, dict):
                    continue
                item = copy.deepcopy(raw)
                item["stale"] = entry_stale
                item["source_error"] = str(entry.get("error") or "")
                if sort in {"today", "week"} and float(item.get("timestamp") or 0) < start_ts:
                    continue
                if terms:
                    haystack = " ".join(
                        [
                            str(item.get("title") or ""),
                            str(item.get("summary") or ""),
                            str(item.get("source_name") or ""),
                            " ".join(str(t) for t in (item.get("tags") or [])),
                            str(item.get("author") or ""),
                        ]
                    ).lower()
                    if not all(term in haystack for term in terms):
                        continue
                collected.append(item)
        if sort == "latest":
            collected.sort(key=lambda i: (float(i.get("timestamp") or 0), int(i.get("heat") or 0)), reverse=True)
        else:
            collected.sort(key=lambda i: (int(i.get("heat") or 0), float(i.get("timestamp") or 0)), reverse=True)
        total = len(collected)
        try:
            cap = max(1, min(MAX_EXPORT_ITEMS, int(limit)))
        except (TypeError, ValueError):
            cap = 120
        items = collected[:cap]
        ttl = int(cfg.get("cache_ttl_minutes") or DEFAULT_COMMUNITY_SETTINGS["cache_ttl_minutes"])
        updated_at = str(cache.get("updated_at") or "")
        last_updated = self._last_updated(cache)
        age_seconds: int | None = None
        updated_dt = parse_datetime(updated_at)
        if updated_dt is not None:
            age_seconds = max(0, int((now - updated_dt).total_seconds()))
        expired = updated_dt is None or age_seconds is None or age_seconds > ttl * 60
        return {
            "items": items,
            "total": total,
            "returned": len(items),
            "sources": self._status_from_cache(cache),
            "active_source_ids": [s["id"] for s in active],
            "source_filter": source,
            "query": str(query or ""),
            "sort": sort,
            "last_updated": last_updated,
            "last_checked_at": updated_at,
            "needs_refresh": self._needs_refresh(cache, active, ttl),
            "cache": {
                "has_cache": bool(cached),
                "updated_at": updated_at,
                "last_updated": last_updated,
                "ttl_minutes": ttl,
                "age_seconds": age_seconds,
                "expired": expired,
            },
            "offline": self._network_disabled(),
            "refreshed": bool(refresh),
        }

    # ------------------------------------------------------------- cloud boundary
    def export_index(self) -> dict[str, Any]:
        """Read-only, privacy-free snapshot for a future cloud service boundary.

        The current implementation never uploads or syncs anything; this method
        only exposes public feed items already cached locally, with no user
        identity, settings, proxy credentials, or local paths.
        """

        feed = self.get_feed(limit=MAX_EXPORT_ITEMS)
        return {
            "version": CACHE_VERSION,
            "exported_at": _iso(self._now()),
            "updated_at": feed["last_updated"],
            "sources": [
                {
                    "id": s["id"],
                    "name": s["name"],
                    "kind": s["kind"],
                    "builtin": s["builtin"],
                }
                for s in feed["sources"]
                if s.get("enabled")
            ],
            "items": feed["items"],
        }
