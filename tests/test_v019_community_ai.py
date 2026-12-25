"""v0.19.0 tests: AI news summaries (local/external/cache/errors/masking) and compact feed layout."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")

from local_ai_hub.lifecycle.services.community_ai import (  # noqa: E402
    CommunityAIService,
    SummaryError,
    content_hash,
    mask_secret,
)
from local_ai_hub.lifecycle.services.settings_service import SettingsService  # noqa: E402

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

from local_ai_hub.desktop.pages.community import (  # noqa: E402
    CommunityAISummaryDialog,
    CommunityPage,
    _truncate,
)


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    from local_ai_hub.desktop.theme import apply_theme

    app = QApplication.instance() or QApplication(["local-ai-hub-v019-tests"])
    apply_theme(app, "light")
    return app


class FakeResp:
    def __init__(self, lines: list[bytes] | None = None, body: bytes = b"", ctype: str = "text/event-stream"):
        self._lines = lines or []
        self._body = body
        self.headers = {"Content-Type": ctype}
        self.closed = False

    def __iter__(self):
        return iter(self._lines)

    def read(self, size: int = -1) -> bytes:
        # Simulate a real HTTPResponse: body once, then EOF (b"").
        out, self._body = self._body, b""
        return out

    def close(self) -> None:
        self.closed = True


class FakeContainer:
    def __init__(self, tmp_path: Path):
        self.paths = SimpleNamespace(data_dir=tmp_path)
        self.settings = SettingsService(tmp_path / "lifecycle" / "settings.json")
        self.workbench = None


def _sse(*chunks: str) -> FakeResp:
    lines = []
    for chunk in chunks:
        lines.append(("data: " + json.dumps({"choices": [{"delta": {"content": chunk}}]}, ensure_ascii=False)).encode())
        lines.append(b"")
    lines.append(b"data: [DONE]")
    lines.append(b"")
    return FakeResp(lines=lines)


def _service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opener=None) -> CommunityAIService:
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    return CommunityAIService(FakeContainer(tmp_path), opener=opener)


def test_mask_secret_and_config_never_exposes_key(tmp_path: Path, monkeypatch, caplog) -> None:
    caplog.set_level(logging.INFO)
    svc = _service(tmp_path, monkeypatch)
    secret = "sk-test-super-secret-12345678"
    public = svc.save_config(
        {
            "external_enabled": True,
            "external_base_url": "https://api.example.com/v1/",
            "external_model": "demo-model",
            "external_api_key": secret,
            "timeout_seconds": 45,
        }
    )
    assert public["has_api_key"] is True
    assert public["external_api_key_masked"] == mask_secret(secret)
    assert secret not in json.dumps(public)
    assert secret not in caplog.text
    assert svc.config()["external_api_key"] == secret
    assert mask_secret("short") == "*****"
    assert svc.config()["external_base_url"] == "https://api.example.com/v1"
    # Clearing the key removes it while keeping other settings.
    svc.save_config({"clear_api_key": True})
    assert svc.config()["external_api_key"] == ""
    assert svc.public_config()["has_api_key"] is False
    with pytest.raises(SummaryError):
        svc.save_config({"mode": "bogus"})
    with pytest.raises(SummaryError):
        svc.save_config({"external_base_url": "ftp://bad"})
    with pytest.raises(SummaryError):
        svc.save_config({"unknown": 1})


def test_streaming_summary_cache_and_force_regenerate(tmp_path: Path, monkeypatch) -> None:
    calls: list[Any] = []

    def opener(req, timeout=30):
        calls.append(req)
        return _sse("**讲了什么**", "：新模型发布。", "\n1. 为什么值得看\n2. 你能用它做什么")

    svc = _service(tmp_path, monkeypatch, opener=opener)
    svc.save_config(
        {
            "mode": "local",
            "local_base_url": "http://127.0.0.1:11434/v1",
            "local_model": "qwen-test",
        }
    )
    item = {"title": "新模型发布", "summary": "一个更小的开源模型", "url": "https://example.com/news/1"}
    chunks: list[str] = []
    result = svc.summarize(item, on_chunk=chunks.append)
    assert result["ok"] is True and result["cached"] is False
    assert result["provider"] == "local" and result["model"] == "qwen-test"
    assert "".join(chunks) == result["text"]
    assert "讲了什么" in result["text"]
    assert len(calls) == 1
    body = json.loads(calls[0].data.decode())
    assert body["stream"] is True
    assert "新模型发布" in body["messages"][1]["content"]

    # Second click uses the cache: no second HTTP call.
    again_chunks: list[str] = []
    cached = svc.summarize(item, on_chunk=again_chunks.append)
    assert cached["cached"] is True
    assert cached["text"] == result["text"]
    assert "".join(again_chunks) == result["text"]
    assert len(calls) == 1
    assert svc.cache_size() == 1

    # Force regenerate hits the network again; clearing cache empties it.
    svc.summarize(item, force=True)
    assert len(calls) == 2
    svc.clear_cache()
    assert svc.cache_size() == 0
    assert content_hash(item) == content_hash(dict(item))


def test_non_stream_json_response_and_parse_errors(tmp_path: Path, monkeypatch) -> None:
    def opener(_req, timeout=30):
        body = json.dumps(
            {"choices": [{"message": {"content": "1. 讲了什么\n2. 值得看\n3. 能做啥"}}]}, ensure_ascii=False
        )
        return FakeResp(body=body.encode(), ctype="application/json")

    svc = _service(tmp_path, monkeypatch, opener=opener)
    svc.save_config({"mode": "local", "local_base_url": "http://127.0.0.1:11434/v1", "local_model": "m"})
    res = svc.summarize({"title": "t", "summary": "s", "url": "https://example.com"})
    assert res["cached"] is False
    assert "讲了什么" in res["text"]
    with pytest.raises(SummaryError, match="看不懂"):
        CommunityAIService._parse_response("not json")
    with pytest.raises(SummaryError, match="没有返回"):
        CommunityAIService._parse_response(json.dumps({"choices": [{"message": {}}]}))


def test_no_config_degrades_with_guidance_and_never_blocks(tmp_path: Path, monkeypatch) -> None:
    svc = _service(tmp_path, monkeypatch)
    assert svc.resolve_backend() is None
    with pytest.raises(SummaryError, match="还没配置能讲新闻的 AI 模型"):
        svc.summarize({"title": "t", "summary": "s", "url": "https://example.com"})
    svc.save_config({"mode": "off"})
    with pytest.raises(SummaryError, match="已关闭"):
        svc.summarize({"title": "t", "summary": "s", "url": "https://example.com"})
    # External disabled by default: even with base/model filled it is not used.
    svc.save_config({"mode": "auto", "external_base_url": "https://api.example.com/v1", "external_model": "demo"})
    assert svc.resolve_backend() is None
    svc.save_config({"mode": "external"})
    assert svc.resolve_backend() is None
    svc.save_config({"external_enabled": True})
    backend = svc.resolve_backend()
    assert backend is not None and backend["provider"] == "external"
    assert backend["api_key"] == ""


def test_external_error_is_human_and_keeps_original_link_available(tmp_path: Path, monkeypatch) -> None:
    def opener(_req, timeout=30):
        raise OSError("connection refused")

    svc = _service(tmp_path, monkeypatch, opener=opener)
    svc.save_config(
        {
            "mode": "external",
            "external_enabled": True,
            "external_base_url": "https://api.example.com/v1",
            "external_model": "demo",
            "external_api_key": "sk-secret-123456",
        }
    )
    with pytest.raises(SummaryError, match="连不上 AI 模型服务"):
        svc.summarize({"title": "t", "summary": "s", "url": "https://example.com/original"})
    assert svc.cache_size() == 0


def test_cancel_stops_stream_and_does_not_cache(tmp_path: Path, monkeypatch) -> None:
    cancel = threading.Event()

    class SlowResp(FakeResp):
        def __iter__(self):
            for idx, line in enumerate(self._lines):
                if idx >= 1:
                    cancel.set()
                yield line

    res = SlowResp(
        lines=[
            b'data: {"choices":[{"delta":{"content":"first"}}]}\n',
            b'data: {"choices":[{"delta":{"content":"second"}}]}\n',
            b"data: [DONE]\n",
        ]
    )
    svc = _service(tmp_path, monkeypatch, opener=lambda req, timeout=30: res)
    svc.save_config({"mode": "local", "local_base_url": "http://127.0.0.1:11434/v1", "local_model": "m"})
    with pytest.raises(SummaryError, match="已停止"):
        svc.summarize(
            {"title": "t", "summary": "s", "url": "https://example.com"}, on_chunk=lambda _c: None, cancel_event=cancel
        )
    assert svc.cache_size() == 0


class FakeCtx:
    _mode = "complex"

    def __init__(self, mode: str = "complex"):
        self._mode = mode
        self.toasts: list[Any] = []

    def navigate(self, *_a, **_k):
        return None

    def toast(self, *args, **kwargs):
        self.toasts.append((args, kwargs))


class FakeCommunity:
    def __init__(self, tmp_path: Path, items: list[dict[str, Any]]):
        self.items = items
        self.ai = CommunityAIService(FakeContainer(tmp_path))
        self.cleared = False

    def get_feed(self, **_kwargs):
        return {
            "items": self.items,
            "total": len(self.items),
            "sources": [{"id": "hn", "name": "Hacker News", "enabled": True, "ok": True}],
            "last_updated": "2026-12-23T00:00:00+00:00",
            "offline": False,
            "cache": {"ttl_minutes": 30},
        }

    def clear_cache(self):
        self.cleared = True
        return {"cleared": True}


def _wait(qapp: QApplication, pred, timeout: float = 8.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        qapp.processEvents()
        if pred():
            qapp.processEvents()
            return
        time.sleep(0.02)
    qapp.processEvents()
    assert pred()


def test_news_list_is_compact_with_fixed_truncation_and_ai_button(qapp: QApplication, tmp_path: Path) -> None:
    long_summary = "这是一段非常长的正文。" * 80
    items = [
        {
            "title": "首条新闻标题很长" * 12,
            "summary": long_summary,
            "url": "https://example.com/1",
            "source_name": "Hacker News",
            "source_kind": "hn",
            "heat_label": "热度 128",
            "published_at": "2026-12-23T00:00:00+00:00",
        },
        {
            "title": "第二条新闻",
            "summary": "短摘要",
            "url": "https://example.com/2",
            "source_name": "GitHub",
            "source_kind": "github",
        },
        {
            "title": "第三条新闻",
            "summary": "",
            "url": "https://example.com/3",
            "source_name": "量子位",
            "source_kind": "rss",
        },
    ]
    container = SimpleNamespace(community=FakeCommunity(tmp_path, items))
    page = CommunityPage(container, FakeCtx("complex"))
    page.resize(1180, 820)
    page.show()
    page.on_show()
    _wait(qapp, lambda: page._loaded)
    cards = page._content.findChildren(QLabel)
    texts = [lb.text() for lb in cards]
    # Long title and summary are truncated instead of expanding the first card.
    assert not any(long_summary in t for t in texts)
    assert any(t.endswith("…") for t in texts if "这是一段" in t)
    # Title labels have bounded height (≤ 2 lines) so subsequent news stays visible.
    title_labels = [lb for lb in cards if lb.property("role") == "h3"]
    assert len(title_labels) == 3
    assert all(lb.maximumHeight() <= 48 for lb in title_labels)
    # Titles are plain theme-aware labels (not default blue rich-text anchors), click opens the original URL.
    assert all("<a" not in lb.text() for lb in title_labels)
    buttons = [b.text() for b in page._content.findChildren(QPushButton)]
    assert "AI 总结" in buttons and "打开原文" in buttons and "复制链接" in buttons
    # AI button opens a dialog class; no long AI content is inserted into list cards.
    assert _truncate("a" * 200, 20).endswith("…")
    assert len(_truncate("a" * 200, 20)) == 20
    # P2-5: CJK typography is really painted (not tofu/blank) at the compact size.
    first_title = title_labels[0]
    fm = first_title.fontMetrics()
    assert first_title.font().pixelSize() >= 11
    assert fm.horizontalAdvance("本地模型量化实测") >= 60
    shot = first_title.grab().toImage()
    assert not shot.isNull() and shot.width() > 80 and shot.height() > 10
    bg = shot.pixel(0, 0)
    lit = 0
    for yy in range(0, shot.height(), 2):
        for xx in range(0, shot.width(), 2):
            if shot.pixel(xx, yy) != bg:
                lit += 1
    assert lit >= 40, "CJK title pixels should be visibly painted"
    page.close()
    page.deleteLater()
    qapp.processEvents()


def test_summary_dialog_stream_stop_regenerate_copy(qapp: QApplication, tmp_path: Path, monkeypatch) -> None:
    svc = _service(tmp_path, monkeypatch, opener=lambda req, timeout=30: _sse("讲了什么：", "值得看。"))
    svc.save_config({"mode": "local", "local_base_url": "http://127.0.0.1:11434/v1", "local_model": "local-m"})
    container = SimpleNamespace(community=SimpleNamespace(ai=svc))
    dialog = CommunityAISummaryDialog(
        None, container, {"title": "新闻", "summary": "摘要", "url": "https://example.com"}, simple=True
    )
    dialog.show()
    _wait(qapp, lambda: dialog._state == "done", timeout=5.0)
    assert "讲了什么" in dialog._text_view.toPlainText()
    assert dialog._stop_btn.isEnabled() is False
    assert dialog._regen_btn.isEnabled() is True
    assert "本机" not in dialog._status.text() or "local-m" in dialog._status.text()
    dialog._copy()
    dialog._stop()  # no-op when finished
    dialog.reject()
    qapp.processEvents()

    # No model configured: shows short guidance + settings button, never crashes.
    svc2 = _service(tmp_path / "empty", monkeypatch)
    container2 = SimpleNamespace(community=SimpleNamespace(ai=svc2))
    dialog2 = CommunityAISummaryDialog(
        None, container2, {"title": "新闻", "url": "https://example.com"}, simple=False, on_open_settings=lambda: None
    )
    dialog2.show()
    _wait(qapp, lambda: dialog2._state == "error", timeout=6.0)
    assert "还没配置" in dialog2._status.text()
    assert dialog2._settings_btn.isVisible() is True
    dialog2.reject()


def test_ai_settings_dialog_masks_key_and_clears_cache(qapp: QApplication, tmp_path: Path, monkeypatch) -> None:
    from local_ai_hub.desktop.pages.community import CommunityAISettingsDialog

    svc = _service(tmp_path, monkeypatch)
    secret = "sk-secret-key-abcdef"
    svc.save_config(
        {
            "external_enabled": True,
            "external_base_url": "https://api.example.com/v1",
            "external_model": "m",
            "external_api_key": secret,
        }
    )
    container = SimpleNamespace(community=SimpleNamespace(ai=svc))
    dialog = CommunityAISettingsDialog(None, container)
    assert secret not in dialog._ext_key.placeholderText()
    assert "已保存：" in dialog._ext_key.placeholderText()
    dialog._ext_key.setText("sk-new-key-xyz")
    dialog._save()
    assert svc.config()["external_api_key"] == "sk-new-key-xyz"
    assert dialog._ext_key.text() == ""
    dialog._clear_cache()
    assert "0 条" in dialog._cache_label.text()
    dialog.accept()
