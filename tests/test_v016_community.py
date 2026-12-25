"""v0.16.0 回归测试：社区动态（解析 / 缓存 / 失败降级 / NSFW 过滤 / 自定义 RSS / 离线 / UI）。"""

from __future__ import annotations

import json
import os
import time
import types
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")

pytest.importorskip("PySide6")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from local_ai_hub.config import AppPaths as CorePaths  # noqa: E402
from local_ai_hub.lifecycle.api.routes_community import router as community_router  # noqa: E402
from local_ai_hub.lifecycle.services.community import (  # noqa: E402
    BUILTIN_SOURCES,
    CommunityError,
    CommunityService,
    parse_civitai,
    parse_github_repos,
    parse_hf_models,
    parse_hn,
    parse_reddit,
    parse_rss_atom,
    safe_http_url,
    strip_html,
)
from local_ai_hub.lifecycle.services.settings_service import SettingsError, SettingsService  # noqa: E402

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    from local_ai_hub.desktop.theme import apply_theme

    app = QApplication.instance() or QApplication(["local-ai-hub-v016-tests"])
    apply_theme(app)
    return app


def wait_until(qapp: QApplication, predicate, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert predicate()


class FakeCtx:
    _mode = "complex"

    def __init__(self) -> None:
        self.navigated: list[tuple[str, dict[str, Any] | None]] = []
        self.toasts: list[tuple[Any, ...]] = []

    def navigate(self, key: str, params: dict[str, Any] | None = None) -> None:
        self.navigated.append((key, params))

    def toast(self, *args: Any, **kwargs: Any) -> None:
        self.toasts.append((args, kwargs))


def _make_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, now: datetime = NOW):
    monkeypatch.delenv("LAH_DISABLE_NETWORK", raising=False)
    paths = types.SimpleNamespace(data_dir=tmp_path / "data", settings_file=tmp_path / "settings.json")
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    settings = SettingsService(paths.settings_file)
    container = types.SimpleNamespace(paths=paths, settings=settings, community=None)
    service = CommunityService(container, sleep_fn=lambda _seconds: None, now_fn=lambda: now)
    container.community = service
    return service, container


HF_PAYLOAD = [
    {
        "id": "acme/today-model",
        "likes": 321,
        "downloads": 4200,
        "trendingScore": 99,
        "pipeline_tag": "text-generation",
        "tags": ["llm", "en", "license:mit"],
        "createdAt": "2026-12-23T12:00:00.000Z",
        "lastModified": "2026-12-23T12:00:00.000Z",
    },
    {
        "id": "acme/old-model",
        "likes": 10,
        "downloads": 20,
        "trendingScore": 1,
        "pipeline_tag": "image-text-to-text",
        "tags": ["vision"],
        "createdAt": "2026-12-01T00:00:00.000Z",
    },
]

GITHUB_PAYLOAD = {
    "items": [
        {
            "full_name": "acme/llm-tool",
            "html_url": "https://github.com/acme/llm-tool",
            "description": "Local LLM toolkit",
            "stargazers_count": 1234,
            "forks_count": 56,
            "language": "Python",
            "topics": ["llm", "local"],
            "created_at": "2026-12-20T00:00:00Z",
            "pushed_at": "2026-12-22T00:00:00Z",
            "owner": {"login": "acme"},
        }
    ]
}

REDDIT_PAYLOAD = {
    "data": {
        "children": [
            {
                "data": {
                    "title": "Local model discussion",
                    "permalink": "/r/LocalLLaMA/comments/abc/test/",
                    "url": "https://example.com/story",
                    "selftext": "A useful thread",
                    "ups": 44,
                    "num_comments": 12,
                    "created_utc": 1797945600,
                    "author": "someone",
                    "over_18": False,
                }
            },
            {
                "data": {
                    "title": "NSFW post",
                    "permalink": "/r/LocalLLaMA/comments/nsfw/test/",
                    "ups": 1,
                    "over_18": True,
                }
            },
        ]
    }
}

HN_PAYLOAD = {
    "hits": [
        {
            "objectID": "123",
            "title": "New local LLM release",
            "url": "https://example.com/llm",
            "points": 88,
            "num_comments": 17,
            "created_at": "2026-12-22T17:10:00Z",
            "author": "hnuser",
        }
    ]
}

CIVITAI_PAYLOAD = {
    "items": [
        {
            "id": 101,
            "name": "Safe Portrait Style",
            "description": "<p>A safe model</p>",
            "type": "LORA",
            "nsfw": False,
            "tags": ["portrait"],
            "creator": {"username": "safe_creator"},
            "stats": {"downloadCount": 900, "thumbsUpCount": 80},
            "modelVersions": [
                {
                    "name": "v1",
                    "baseModel": "SDXL 1.0",
                    "nsfwLevel": 1,
                    "images": [{"url": "https://image.civitai.com/safe.jpg", "nsfwLevel": 1}],
                }
            ],
        },
        {
            "id": 102,
            "name": "NSFW flagged model",
            "nsfw": True,
            "tags": ["portrait"],
            "modelVersions": [{"nsfwLevel": 1, "images": []}],
        },
        {
            "id": 103,
            "name": "NSFW tag model",
            "nsfw": False,
            "tags": ["nsfw"],
            "modelVersions": [{"nsfwLevel": 1, "images": []}],
        },
        {
            "id": 104,
            "name": "Mature version model",
            "nsfw": False,
            "tags": ["portrait"],
            "modelVersions": [{"nsfwLevel": 8, "images": []}],
        },
        {
            "id": 105,
            "name": "Unsafe image model",
            "nsfw": False,
            "tags": ["portrait"],
            "modelVersions": [{"nsfwLevel": 1, "images": [{"url": "https://x.test/r.jpg", "nsfwLevel": 16}]}],
        },
        {
            "id": 106,
            "name": "Missing flag model",
            "tags": ["portrait"],
            "modelVersions": [{"nsfwLevel": 1, "images": []}],
        },
    ]
}

RSS_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel>
  <title>示例订阅</title>
  <item>
    <title>今日 AI 新闻</title>
    <link>https://example.com/news/1</link>
    <description><![CDATA[<p>正文 <b>摘要</b></p><img src="https://example.com/cover.png" />]]></description>
    <pubDate>Tue, 22 Dec 2026 17:30:00 +0000</pubDate>
    <category>AI</category>
  </item>
  <item>
    <title>Old news</title>
    <link>https://example.com/news/2</link>
    <description>Old summary</description>
    <pubDate>Mon, 01 Dec 2026 00:00:00 +0000</pubDate>
  </item>
</channel>
</rss>
"""

ATOM_SAMPLE = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>示例 Atom</title>
  <entry>
    <title>Atom 条目</title>
    <link rel="alternate" href="https://example.org/post/1" />
    <id>tag:example.org,2026:1</id>
    <updated>2026-12-22T08:00:00Z</updated>
    <published>2026-12-22T17:00:00Z</published>
    <summary>Atom summary</summary>
    <author><name>atom-author</name></author>
    <category term="ai" />
  </entry>
</feed>
"""


# ------------------------------------------------------------------ parsers
def test_parse_hf_github_hn_reddit_payloads() -> None:
    hf_source = {"id": "hf", "name": "HF", "kind": "hf"}
    hf_items = parse_hf_models(HF_PAYLOAD, hf_source)
    assert len(hf_items) == 2
    first = hf_items[0]
    assert first["title"] == "acme/today-model"
    assert first["url"] == "https://huggingface.co/acme/today-model"
    assert first["heat"] == 321
    assert "321 赞" in first["heat_label"] and "4,200 下载" in first["heat_label"]
    assert first["content_type"] == "model"
    assert first["published_at"] == "2026-12-23T12:00:00Z"

    gh_source = {"id": "gh", "name": "GH", "kind": "github"}
    gh_items = parse_github_repos(GITHUB_PAYLOAD, gh_source)
    assert len(gh_items) == 1
    assert gh_items[0]["title"] == "acme/llm-tool"
    assert gh_items[0]["heat"] == 1234
    assert "1,234 Star" in gh_items[0]["heat_label"]
    assert gh_items[0]["content_type"] == "repo"

    hn_source = {"id": "hn", "name": "HN", "kind": "hn"}
    hn_items = parse_hn(HN_PAYLOAD, hn_source)
    assert hn_items[0]["url"] == "https://example.com/llm"
    assert hn_items[0]["heat"] == 88
    assert "88 分" in hn_items[0]["heat_label"]

    reddit_source = {"id": "reddit", "name": "Reddit", "kind": "reddit"}
    reddit_items = parse_reddit(REDDIT_PAYLOAD, reddit_source)
    assert len(reddit_items) == 1  # the over_18 post is filtered
    assert reddit_items[0]["url"].startswith("https://www.reddit.com/r/LocalLLaMA/")
    assert reddit_items[0]["summary"] == "A useful thread"
    assert reddit_items[0]["heat"] == 44


def test_parse_rss_and_atom_feeds() -> None:
    rss_source = {"id": "custom_1", "name": "自定义", "kind": "rss"}
    items = parse_rss_atom(RSS_SAMPLE, rss_source)
    assert len(items) == 2
    first = items[0]
    assert first["title"] == "今日 AI 新闻"
    assert first["url"] == "https://example.com/news/1"
    assert first["summary"] == "正文 摘要"
    assert first["thumbnail"] == "https://example.com/cover.png"
    assert first["published_at"] == "2026-12-22T17:30:00Z"
    assert first["tags"] == ["AI"]
    assert items[1]["published_at"] == "2026-12-01T00:00:00Z"

    atom_items = parse_rss_atom(ATOM_SAMPLE, rss_source)
    assert len(atom_items) == 1
    assert atom_items[0]["title"] == "Atom 条目"
    assert atom_items[0]["url"] == "https://example.org/post/1"
    assert atom_items[0]["summary"] == "Atom summary"
    assert atom_items[0]["author"] == "atom-author"
    assert atom_items[0]["published_at"] == "2026-12-22T17:00:00Z"

    with pytest.raises(CommunityError):
        parse_rss_atom("<not-xml", rss_source)


def test_safe_url_and_html_helpers() -> None:
    assert safe_http_url("https://example.com/a") == "https://example.com/a"
    assert safe_http_url("//example.com/a") == "https://example.com/a"
    assert safe_http_url("javascript:alert(1)") == ""
    assert safe_http_url("data:text/html,<b>x</b>") == ""
    assert safe_http_url("file:///c:/secret") == ""
    assert strip_html("<p>Hello&nbsp;<b>world</b></p><script>evil()</script>") == "Hello world"


# ------------------------------------------------------------------ NSFW filter
def test_civitai_strict_nsfw_filter() -> None:
    source = {"id": "civitai_safe", "name": "Civitai", "kind": "civitai"}
    items = parse_civitai(CIVITAI_PAYLOAD, source)
    assert [item["title"] for item in items] == ["Safe Portrait Style"]
    safe = items[0]
    assert safe["url"] == "https://civitai.com/models/101"
    assert safe["thumbnail"] == "https://image.civitai.com/safe.jpg"
    assert safe["nsfw"] is False
    assert "900 下载" in safe["heat_label"]
    # Unsafe models never survive even when nsfw flag is absent or tags are subtle.
    bad = parse_civitai(
        {
            "items": [
                {"id": 1, "name": "Only bad", "nsfw": False, "tags": ["N_S_F_W"], "modelVersions": [{"nsfwLevel": 4}]}
            ]
        },
        source,
    )
    assert bad == []
    with pytest.raises(CommunityError):
        parse_civitai({"items": "not-a-list"}, source)


# ------------------------------------------------------------------ cache / TTL
def _router_payload(url: str) -> tuple[int, str, str]:
    if "huggingface.co" in url:
        return 200, json.dumps(HF_PAYLOAD), "application/json"
    if "api.github.com" in url:
        return 200, json.dumps(GITHUB_PAYLOAD), "application/json"
    if "hn.algolia.com" in url:
        return 200, json.dumps(HN_PAYLOAD), "application/json"
    if "qbitai.com" in url:
        return 200, RSS_SAMPLE, "application/rss+xml"
    if "reddit.com" in url:
        return 200, json.dumps(REDDIT_PAYLOAD), "application/json"
    if "civitai.com" in url:
        return 200, json.dumps(CIVITAI_PAYLOAD), "application/json"
    return 200, RSS_SAMPLE, "application/rss+xml"


def test_refresh_parses_sources_caches_and_filters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, _container = _make_service(tmp_path, monkeypatch)
    requested: list[str] = []

    def fake_get(url: str, timeout: float, proxy: str) -> tuple[int, str, str]:
        requested.append(url)
        return _router_payload(url)

    monkeypatch.setattr(service, "_http_get", fake_get)
    feed = service.get_feed(refresh=True, limit=50)
    assert feed["refreshed"] is True
    assert feed["offline"] is False
    assert service.cache_file.exists()
    enabled_ids = {s["id"] for s in feed["sources"] if s["enabled"]}
    assert enabled_ids == {"hf_trending", "github_trending", "github_latest", "hn_ai", "qbitai"}
    assert all(s["ok"] for s in feed["sources"] if s["enabled"])
    # GitHub latest URL resolves the {since} placeholder at fetch time (30 days before NOW).
    assert any("created:%3E2026-11-23" in url for url in requested)
    assert all("{since}" not in url for url in requested)
    assert feed["last_updated"] == "2026-12-23T12:00:00Z"
    assert feed["cache"]["has_cache"] is True
    assert feed["needs_refresh"] is False
    titles = {item["title"] for item in feed["items"]}
    assert {"acme/today-model", "acme/old-model", "acme/llm-tool", "New local LLM release", "今日 AI 新闻"} <= titles

    # Cached read must not hit the network at all.
    monkeypatch.setattr(service, "_http_get", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no network")))
    cached = service.get_feed(limit=50)
    assert cached["total"] == feed["total"]
    assert cached["last_updated"] == "2026-12-23T12:00:00Z"
    assert cached["offline"] is False

    # Source filter, keyword search, and today / week / latest sorting.
    hf_only = service.get_feed(source="hf_trending", limit=50)
    assert {item["source_id"] for item in hf_only["items"]} == {"hf_trending"}
    search = service.get_feed(query="LLM release", limit=50)
    assert [item["title"] for item in search["items"]] == ["New local LLM release"]
    today = service.get_feed(sort="today", limit=50)
    assert "acme/today-model" in {item["title"] for item in today["items"]}
    assert "acme/old-model" not in {item["title"] for item in today["items"]}
    week = service.get_feed(sort="week", limit=50)
    assert "acme/old-model" not in {item["title"] for item in week["items"]}
    latest = service.get_feed(sort="latest", limit=50)
    timestamps = [item["timestamp"] for item in latest["items"]]
    assert timestamps == sorted(timestamps, reverse=True)
    with pytest.raises(CommunityError):
        service.get_feed(sort="invalid")

    # Export boundary is privacy-free: no proxy credentials or local paths.
    exported = service.export_index()
    assert exported["version"] == 1
    assert "items" in exported and "sources" in exported
    text = json.dumps(exported, ensure_ascii=False)
    assert str(tmp_path) not in text
    assert "proxy" not in text.lower()


# ------------------------------------------------------------------ failure isolation / retry
def test_failure_isolation_retry_and_stale_cache_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, _container = _make_service(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "_http_get", lambda url, timeout, proxy: _router_payload(url))
    first = service.get_feed(refresh=True, limit=50)
    assert first["total"] > 0

    calls: dict[str, int] = {"hf": 0, "github": 0, "hn": 0}

    def flaky_get(url: str, timeout: float, proxy: str) -> tuple[int, str, str]:
        if "huggingface.co" in url:
            calls["hf"] += 1
            raise httpx.TimeoutException("timed out")
        if "api.github.com" in url:
            calls["github"] += 1
            return 500, "broken", "text/plain"
        if "hn.algolia.com" in url:
            calls["hn"] += 1
            if calls["hn"] == 1:
                return 503, "busy", "text/plain"
        return _router_payload(url)

    monkeypatch.setattr(service, "_http_get", flaky_get)
    refreshed = service.get_feed(refresh=True, limit=50)
    by_id = {s["id"]: s for s in refreshed["sources"]}
    # Failed sources are isolated, retried once (2 attempts), and keep their previous cached items.
    assert calls["hf"] == 2 and calls["github"] == 4  # 2 github sources × 2 attempts
    assert calls["hn"] == 2  # first 503 then success
    assert by_id["hf_trending"]["ok"] is False
    assert "请求超时" in by_id["hf_trending"]["error"]
    assert by_id["hf_trending"]["item_count"] == 2
    assert by_id["hf_trending"]["stale"] is True
    assert by_id["github_trending"]["ok"] is False
    assert "HTTP 500" in by_id["github_trending"]["error"]
    assert by_id["github_trending"]["item_count"] >= 1
    assert by_id["hn_ai"]["ok"] is True and by_id["hn_ai"]["attempts"] == 2
    assert by_id["qbitai"]["ok"] is True

    # Stale items are still visible offline / from cache and marked for the UI.
    feed = service.get_feed(limit=50)
    hf_items = [item for item in feed["items"] if item["source_id"] == "hf_trending"]
    assert hf_items and all(item["stale"] for item in hf_items)
    assert all("HTTP 500" in item["source_error"] for item in feed["items"] if item["source_id"] == "github_trending")


def test_offline_mode_uses_cache_and_clear_cache_empties_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, _container = _make_service(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "_http_get", lambda url, timeout, proxy: _router_payload(url))
    warm = service.get_feed(refresh=True, limit=50)
    assert warm["total"] > 0

    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    monkeypatch.setattr(
        service, "_http_get", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no network offline"))
    )
    offline = service.get_feed(refresh=True, limit=50)
    assert offline["offline"] is True
    assert offline["total"] == warm["total"]  # previous cache remains viewable
    assert any(item["source_id"] == "hf_trending" for item in offline["items"])
    assert all(s["ok"] is False and s["error"].startswith("离线模式") for s in offline["sources"] if s["enabled"])

    cleared = service.clear_cache()
    assert cleared["cleared"] is True
    assert not service.cache_file.exists()
    after = service.get_feed(limit=50)
    assert after["items"] == []
    assert after["cache"]["has_cache"] is False
    assert after["needs_refresh"] is True


# ------------------------------------------------------------------ custom sources
def test_custom_rss_source_crud_restore_export_import_and_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, container = _make_service(tmp_path, monkeypatch)
    added = service.add_custom_source("我的订阅", "https://example.com/feed.xml", enabled=True)
    assert added["id"].startswith("custom_")
    assert added["name"] == "我的订阅" and added["enabled"] is True
    # Duplicate URL updates the name instead of creating a second entry.
    duplicate = service.add_custom_source("改名后的订阅", "https://example.com/feed.xml", enabled=True)
    assert duplicate["id"] == added["id"]
    assert len([s for s in service.list_sources() if not s["builtin"]]) == 1
    with pytest.raises(CommunityError):
        service.add_custom_source("bad", "javascript:alert(1)")
    with pytest.raises(CommunityError):
        service.add_custom_source("bad", "ftp://example.com/feed")

    toggled = service.toggle_source(added["id"], False)
    assert toggled["enabled"] is False
    assert service.toggle_source(added["id"], True)["enabled"] is True

    exported = service.export_sources()
    assert exported["custom_sources"] == [
        {"name": "改名后的订阅", "url": "https://example.com/feed.xml", "enabled": True}
    ]
    # Remove a builtin and verify defaults restore it while custom sources survive.
    service.remove_source("qbitai")
    assert "qbitai" not in {s["id"] for s in service.list_sources()}
    restored = service.restore_defaults()
    ids = {s["id"] for s in restored["sources"]}
    assert "qbitai" in ids and added["id"] in ids
    # Default-enabled presets are restored; optional rate-limited ones remain off.
    by_id = {s["id"]: s for s in restored["sources"]}
    assert by_id["qbitai"]["enabled"] is True
    assert by_id["reddit_localllama"]["enabled"] is False
    assert by_id["civitai_safe"]["enabled"] is False

    # Import JSON + OPML, invalid entries skipped.
    imported = service.import_sources(
        {
            "custom_sources": [
                {"name": "导入源", "url": "https://import.example/atom.xml", "enabled": True},
                {"name": "坏源", "url": "not-a-url"},
            ]
        }
    )
    assert imported["added"] == 1 and imported["skipped"] == 1
    opml = (
        '<?xml version="1.0"?><opml version="2.0"><body>'
        '<outline text="OPML 源" xmlUrl="https://opml.example/rss.xml" /></body></opml>'
    )
    opml_result = service.import_sources(opml)
    assert opml_result["added"] == 1
    names = {s["name"] for s in service.list_sources() if not s["builtin"]}
    assert {"改名后的订阅", "导入源", "OPML 源"} <= names

    # Fetch only enabled custom source (turn all builtins off) and verify RSS parsing.
    overrides = {spec["id"]: False for spec in BUILTIN_SOURCES}
    container.settings.update({"community": {"source_overrides": overrides}})
    urls: list[str] = []

    def fake_get(url: str, timeout: float, proxy: str) -> tuple[int, str, str]:
        urls.append(url)
        return 200, RSS_SAMPLE, "application/rss+xml"

    monkeypatch.setattr(service, "_http_get", fake_get)
    feed = service.get_feed(refresh=True, limit=50)
    assert set(urls) == {
        "https://example.com/feed.xml",
        "https://import.example/atom.xml",
        "https://opml.example/rss.xml",
    }
    assert {item["source_kind"] for item in feed["items"]} == {"rss"}
    assert "今日 AI 新闻" in {item["title"] for item in feed["items"]}

    # Delete custom source.
    removed = service.remove_source(added["id"])
    assert added["id"] not in {s["id"] for s in removed["sources"]}


def test_enable_optional_civitai_source_filters_nsfw_in_feed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, container = _make_service(tmp_path, monkeypatch)
    overrides = {spec["id"]: spec["id"] == "civitai_safe" for spec in BUILTIN_SOURCES}
    container.settings.update({"community": {"source_overrides": overrides}})
    monkeypatch.setattr(
        service, "_http_get", lambda url, timeout, proxy: (200, json.dumps(CIVITAI_PAYLOAD), "application/json")
    )
    feed = service.get_feed(refresh=True, limit=50)
    assert [item["title"] for item in feed["items"]] == ["Safe Portrait Style"]
    assert all("NSFW" not in item["title"] and "nsfw" not in item["url"].lower() for item in feed["items"])
    assert all(item["thumbnail"] == "https://image.civitai.com/safe.jpg" for item in feed["items"])


def test_settings_validation_for_community(tmp_path: Path) -> None:
    settings = SettingsService(tmp_path / "settings.json")
    assert settings.get()["community"]["timeout_seconds"] == 10
    described = settings.describe()
    assert "community" in described
    updated = settings.update(
        {
            "community": {
                "timeout_seconds": 15,
                "cache_ttl_minutes": 45,
                "max_items_per_source": 40,
                "proxy": "http://127.0.0.1:7890",
                "custom_sources": [{"name": "RSS", "url": "https://example.com/rss", "enabled": True}],
                "source_overrides": {"hf_trending": False},
                "removed_sources": ["qbitai", "qbitai"],
            }
        }
    )
    assert updated["community"]["timeout_seconds"] == 15
    assert updated["community"]["removed_sources"] == ["qbitai"]
    for bad in (
        {"timeout_seconds": 1},
        {"cache_ttl_minutes": 0},
        {"max_items_per_source": 2},
        {"proxy": "not-a-proxy"},
        {"custom_sources": [{"name": "bad", "url": "file:///secret"}]},
        {"source_overrides": {"hf_trending": "yes"}},
    ):
        with pytest.raises(SettingsError):
            settings.update({"community": bad})


# ------------------------------------------------------------------ API routes
def test_community_api_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, container = _make_service(tmp_path, monkeypatch)
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    app = FastAPI()
    app.state.container = container
    app.include_router(community_router, prefix="/api")
    client = TestClient(app)
    resp = client.get("/api/community/feed")
    assert resp.status_code == 200
    assert resp.json()["items"] == []
    assert client.get("/api/community/feed", params={"sort": "bad"}).status_code == 400
    assert client.get("/api/community/sources").status_code == 200
    created = client.post("/api/community/sources", json={"name": "API RSS", "url": "https://api.example/feed"})
    assert created.status_code == 200
    sid = created.json()["source"]["id"]
    toggled = client.post(f"/api/community/sources/{sid}/toggle", json={"enabled": False})
    assert toggled.status_code == 200 and toggled.json()["source"]["enabled"] is False
    exported = client.get("/api/community/sources/export")
    assert exported.status_code == 200 and exported.json()["custom_sources"][0]["name"] == "API RSS"
    imported = client.post(
        "/api/community/sources/import",
        json={"custom_sources": [{"name": "Imported", "url": "https://imported.example/feed"}]},
    )
    assert imported.status_code == 200 and imported.json()["added"] == 1
    settings_resp = client.post("/api/community/settings", json={"timeout_seconds": 20, "cache_ttl_minutes": 5})
    assert settings_resp.status_code == 200 and settings_resp.json()["timeout_seconds"] == 20
    assert client.post("/api/community/settings", json={"timeout_seconds": 1}).status_code == 400
    assert client.post("/api/community/refresh", json={}).status_code == 200
    assert client.post("/api/community/cache/clear").status_code == 200
    assert client.delete(f"/api/community/sources/{sid}").status_code == 200
    assert client.delete("/api/community/sources/does-not-exist").status_code == 400
    assert service.list_sources()


# ------------------------------------------------------------------ UI smoke
def _seed_ui_cache(service: CommunityService, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    monkeypatch.setattr(service, "_http_get", lambda url, timeout, proxy: _router_payload(url))


def _make_cached_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    service, container = _make_service(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "_http_get", lambda url, timeout, proxy: _router_payload(url))
    service.get_feed(refresh=True, limit=50)
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    return service, container


def test_community_page_filters_searches_opens_and_copies(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from local_ai_hub.desktop.pages import community as community_ui

    service, container = _make_cached_service(tmp_path, monkeypatch)
    ctx = FakeCtx()
    page = community_ui.CommunityPage(container, ctx)
    page.on_show({})
    wait_until(qapp, lambda: page._feed is not None and page._loaded)
    assert page._feed["total"] > 0
    assert "上次更新：" in page._updated_label.text()
    assert "离线模式" in page._status_label.text()
    assert "显示上次保存的 5 个来源" in page._status_label.text()
    assert not page._offline_badge.isHidden()

    # Source filter.
    page._set_source("qbitai")
    wait_until(qapp, lambda: page._feed is not None and page._feed.get("source_filter") == "qbitai")
    assert {item["source_id"] for item in page._feed["items"]} == {"qbitai"}

    # Search (debounced via QTimer).
    page._set_source("all")
    wait_until(qapp, lambda: page._feed is not None and page._feed.get("source_filter") == "all")
    page._search_edit.setText("LLM release")
    wait_until(qapp, lambda: page._feed is not None and page._feed.get("query") == "LLM release")
    assert [item["title"] for item in page._feed["items"]] == ["New local LLM release"]

    # Sort tabs.
    page._search_edit.setText("")
    wait_until(qapp, lambda: page._feed is not None and page._feed.get("query") == "")
    page._set_sort("today")
    wait_until(qapp, lambda: page._feed is not None and page._feed.get("sort") == "today")
    assert "acme/old-model" not in {item["title"] for item in page._feed["items"]}
    page._set_sort("week")
    wait_until(qapp, lambda: page._feed is not None and page._feed.get("sort") == "week")
    page._set_sort("latest")
    wait_until(qapp, lambda: page._feed is not None and page._feed.get("sort") == "latest")

    # Open original link + copy link.
    opened: list[str] = []
    monkeypatch.setattr(community_ui.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    target = page._feed["items"][0]["url"]
    page._open_url(target)
    assert opened == [target]
    page._copy_link(target)
    assert QApplication.clipboard().text() == target
    assert any("已复制链接" in str(item[0][0]) for item in ctx.toasts if item[0])

    # Clear cache empties the view and does not auto-refetch in offline mode.
    page._clear_cache()
    wait_until(qapp, lambda: page._feed is not None and page._feed.get("items") == [])
    assert page._feed["items"] == []
    assert not service.cache_file.exists()


def test_simple_community_card_and_nav_entry(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from local_ai_hub.desktop.main_window import LEGACY_PAGE_KEYS, NAV_GROUPS, PAGE_META, PAGE_MODULES
    from local_ai_hub.desktop.pages.community import SimpleCommunityCard

    assert any(group[0] == "community" for group in NAV_GROUPS)
    assert PAGE_MODULES["community"][1] == "CommunityPage"
    assert "community" in LEGACY_PAGE_KEYS
    assert PAGE_META["community"][0] == "社区动态"

    _service, container = _make_cached_service(tmp_path, monkeypatch)
    ctx = FakeCtx()
    card = SimpleCommunityCard(container, ctx)
    wait_until(qapp, lambda: card._feed is not None and card._feed.get("items"))
    texts = [label_.text() for label_ in card.findChildren(object) if hasattr(label_, "text")]
    assert any("acme/today-model" in str(text) for text in texts)
    assert card._updated_label.text().startswith("更新于 ")
    card._copy_link("https://example.com/x")
    assert QApplication.clipboard().text() == "https://example.com/x"


def test_source_manager_dialog_ui_smoke(qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from local_ai_hub.desktop.pages.community import SourceManagerDialog

    service, container = _make_cached_service(tmp_path, monkeypatch)
    dialog = SourceManagerDialog(None, container)
    assert dialog.windowTitle() == "管理新闻来源"
    dialog._name_edit.setText("Dialog RSS")
    dialog._url_edit.setText("https://dialog.example/feed.xml")
    dialog._add_custom()
    assert any(s["name"] == "Dialog RSS" for s in service.list_sources())
    dialog._restore_defaults()
    dialog._remove("qbitai", "量子位")
    assert "qbitai" not in {s["id"] for s in service.list_sources()}
    dialog._restore_defaults()
    assert "qbitai" in {s["id"] for s in service.list_sources()}


def test_community_settings_page_builds_with_community_card(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from local_ai_hub.desktop.pages.settings import SettingsPage

    _service, container = _make_cached_service(tmp_path, monkeypatch)

    class Main:
        lifecycle = container
        _theme = "dark"

        def current_theme(self) -> str:
            return "dark"

        def toast(self, *args: Any, **kwargs: Any) -> None:
            return

    fake_service = types.SimpleNamespace(paths=CorePaths.resolve(data_dir=tmp_path / "lifecycle"))
    page = SettingsPage(fake_service, Main())  # type: ignore[arg-type]
    assert page._community_timeout.value() == 10
    page._community_timeout.setValue(18)
    page._community_proxy.setText("http://127.0.0.1:7890")
    page._save_community_settings()
    payload = container.community.get_settings_payload()
    assert payload["timeout_seconds"] == 18
    assert payload["effective_proxy"] == "http://127.0.0.1:7890"
    page._community_proxy.setText("")
    page._save_community_settings()
    assert container.community.get_settings_payload()["effective_proxy"] == ""


def test_community_cards_stack_tightly_after_fade_animation(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """v0.20.1: the first news card must not leave an ~800px hole below it.

    ``motion.fade_in_slide`` used to animate ``pos`` on layout-managed cards,
    pinning the first six cards to (0, 0) and pushing the next visible card
    down to the 7th layout slot.  Cards must stay in consecutive rows and fill
    the first screen with multiple stories.
    """

    import time

    from local_ai_hub.desktop.pages import community as community_ui
    from local_ai_hub.desktop.widgets import Card

    service, container = _make_cached_service(tmp_path, monkeypatch)
    ctx = FakeCtx()
    page = community_ui.CommunityPage(container, ctx)
    page.resize(1440, 900)
    page.show()
    page.on_show({})
    wait_until(qapp, lambda: page._feed is not None and page._loaded)
    deadline = time.time() + 1.0
    while time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.02)
    page.resize(1440, 900)
    qapp.processEvents()
    cards = []
    for idx in range(page._content_layout.count()):
        widget = page._content_layout.itemAt(idx).widget()
        if isinstance(widget, Card) and widget.isVisible():
            cards.append(widget)
    assert len(cards) >= 6
    ys = [card.y() for card in cards]
    assert ys == sorted(ys), "卡片必须按顺序向下排列"
    assert cards[0].y() == 0
    for prev, cur in zip(cards, cards[1:], strict=False):
        gap = cur.y() - (prev.y() + prev.height())
        assert -1 <= gap <= 24, f"卡片之间出现异常空白：gap={gap}px"
        assert 80 <= prev.height() <= 190, f"卡片高度异常：{prev.height()}px"
    # At least 4 cards are fully visible in the first 900px screen (header + chips included).
    visible = [c for c in cards if c.y() + c.height() <= page._scroll.scroll_area.viewport().height()]
    assert len(visible) >= 4
    page.close()
    qapp.processEvents()
