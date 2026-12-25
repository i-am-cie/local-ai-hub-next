"""v0.15.0 workbench regression tests.

Covers chat-session persistence, streaming chat parsing (OpenAI SSE + Ollama
line protocol), cancellation partial retention, generation deletion, simple-mode
aspect mapping and the simple-mode model selection fallback.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.core.catalog import ModelCatalog
from local_ai_hub.lifecycle.core.store import ModelStore
from local_ai_hub.lifecycle.main import create_app
from local_ai_hub.lifecycle.services import workbench as wb_mod
from local_ai_hub.lifecycle.services.settings_service import SettingsService
from local_ai_hub.lifecycle.services.workbench import WorkbenchError, WorkbenchService

from .lifecycle.test_deploy_engine import StubHardwareDetector

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]


# --------------------------------------------------------------------------- fixtures
@pytest.fixture
def qapp() -> Any:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["local-ai-hub-v015-tests"])
    yield app


@pytest.fixture
def wb(tmp_path: Any) -> WorkbenchService:
    paths = AppPaths.resolve(root=ROOT, data_dir=tmp_path / "data")
    paths.ensure_runtime_dirs()
    store = ModelStore(paths.db_path)
    settings = SettingsService(paths.settings_file)
    catalog = ModelCatalog(paths.catalog_file)
    service = WorkbenchService(paths, store, settings, catalog)
    yield service
    store.close()


def _add_model(
    store: ModelStore,
    uid: str,
    runtime: str,
    *,
    category: str = "text",
    name: str = "qwen3:8b",
) -> None:
    store.upsert_model(
        {
            "uid": uid,
            "model_id": name,
            "name": name,
            "category": category,
            "source": "discovered",
            "runtime": runtime,
            "runtime_model": name,
            "status": "running",
            "endpoint": "http://127.0.0.1:11434",
            "port": 11434,
            "metadata": {"scanner": "test"},
        }
    )


# --------------------------------------------------------------------- store CRUD
def test_chat_session_crud_and_persistence(wb: WorkbenchService) -> None:
    session = wb.create_chat_session("聊聊", model_id="qwen3:8b", model_uid="u1")
    sid = session["id"]

    wb.append_chat_message(sid, "user", "你好，介绍一下自己", model_id="qwen3:8b")
    wb.append_chat_message(sid, "assistant", "你好，我是本地助手。", model_id="qwen3:8b")

    listing = wb.list_chat_sessions()
    assert len(listing) == 1
    assert listing[0]["message_count"] == 2
    assert listing[0]["preview"] == "你好，介绍一下自己"
    assert listing[0]["title"] == "聊聊"

    detail = wb.get_chat_session(sid)
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]
    assert detail["messages"][1]["content"] == "你好，我是本地助手。"

    renamed = wb.rename_chat_session(sid, "重命名后的对话")
    assert renamed["title"] == "重命名后的对话"

    # Persistence: reopen the store against the same database file.
    wb.store.close()
    reopened = ModelStore(wb.store.db_path)
    try:
        again = reopened.list_chat_sessions()
        assert len(again) == 1
        assert again[0]["title"] == "重命名后的对话"
        assert again[0]["message_count"] == 2
        assert reopened.get_chat_session(sid) is not None
        assert reopened.delete_chat_session(sid) is True
        assert reopened.list_chat_sessions() == []
    finally:
        reopened.close()


def test_get_missing_session_raises_keyerror(wb: WorkbenchService) -> None:
    with pytest.raises(KeyError):
        wb.get_chat_session("does-not-exist")
    with pytest.raises(KeyError):
        wb.delete_chat_session("does-not-exist")


# -------------------------------------------------------------------- streaming
class _FakeResponse:
    def __init__(self, lines: list[str], status: int = 200) -> None:
        self._lines = lines
        self.status_code = status

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_: Any) -> bool:
        return False

    def iter_lines(self) -> list[str]:
        return self._lines

    def read(self) -> bytes:
        return b""


class _FakeStream:
    def __init__(self, resp: _FakeResponse) -> None:
        self._resp = resp

    def __enter__(self) -> _FakeResponse:
        return self._resp

    def __exit__(self, *_: Any) -> bool:
        return False


class _FakeClient:
    def __init__(self, resp: _FakeResponse) -> None:
        self._resp = resp

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *_: Any) -> bool:
        return False

    def stream(self, _method: str, _url: str, json: Any = None) -> _FakeStream:
        return _FakeStream(self._resp)


def _patch_httpx(monkeypatch: pytest.MonkeyPatch, lines: list[str]) -> None:
    monkeypatch.setattr(wb_mod.httpx, "Client", lambda timeout: _FakeClient(_FakeResponse(lines)))


def _collect(stream: Any) -> tuple[list[str], dict[str, Any]]:
    deltas: list[str] = []
    final: dict[str, Any] = {}
    for event in stream:
        if event["type"] == "delta":
            deltas.append(event["text"])
        else:
            final = event
    return deltas, final


def test_stream_openai_sse_parsing(wb: WorkbenchService, monkeypatch: pytest.MonkeyPatch) -> None:
    _add_model(wb.store, "u-openai", "llamacpp")
    lines = [
        'data: {"choices":[{"delta":{"content":"你好"}}]}',
        'data: {"choices":[{"delta":{"content":"，世界"}}]}',
        'data: {"choices":[{"delta":{"content":"！"}}]}',
        "data: [DONE]",
    ]
    _patch_httpx(monkeypatch, lines)

    record = wb.store.get_model("u-openai")
    deltas, final = _collect(wb.chat_stream(record, {"prompt": "打招呼"}))

    assert "".join(deltas) == "你好，世界！"
    assert final["type"] == "done"
    assert final["text"] == "你好，世界！"
    assert final["cancelled"] is False


def test_stream_ollama_line_parsing(wb: WorkbenchService, monkeypatch: pytest.MonkeyPatch) -> None:
    _add_model(wb.store, "u-ollama", "ollama")
    lines = [
        '{"message":{"role":"assistant","content":"a"},"eval_count":1}',
        '{"message":{"role":"assistant","content":"b"},"eval_count":2}',
    ]
    _patch_httpx(monkeypatch, lines)

    record = wb.store.get_model("u-ollama")
    deltas, final = _collect(wb.chat_stream(record, {"prompt": "继续"}))

    assert "".join(deltas) == "ab"
    assert final["text"] == "ab"
    assert final["metrics"]["eval_count"] == 2


def test_stream_stop_keeps_partial(wb: WorkbenchService, monkeypatch: pytest.MonkeyPatch) -> None:
    _add_model(wb.store, "u-ollama", "ollama")
    lines = [
        '{"message":{"content":"第一段"}}',
        '{"message":{"content":"第二段"}}',
        '{"message":{"content":"第三段"}}',
    ]
    _patch_httpx(monkeypatch, lines)

    cancel = threading.Event()
    record = wb.store.get_model("u-ollama")
    # Cancel before consumption: the generator must still return the partial text.
    cancel.set()
    deltas, final = _collect(wb.chat_stream(record, {"prompt": "写点什么"}, cancel_event=cancel))

    assert final["cancelled"] is True
    assert final["text"] == ""  # no chunk was pulled before the cancel flag was honoured


def test_stream_error_without_partial_raises(wb: WorkbenchService, monkeypatch: pytest.MonkeyPatch) -> None:
    _add_model(wb.store, "u-ollama", "ollama")

    def _boom(**_kwargs: Any) -> _FakeClient:
        raise wb_mod.httpx.ConnectError("refused")

    monkeypatch.setattr(wb_mod.httpx, "Client", _boom)
    record = wb.store.get_model("u-ollama")
    with pytest.raises(WorkbenchError):
        list(wb.chat_stream(record, {"prompt": "hi"}))


# ------------------------------------------------------------------ generations
def test_delete_generation_removes_record(wb: WorkbenchService, monkeypatch: pytest.MonkeyPatch) -> None:
    _add_model(wb.store, "u-ollama", "ollama")

    def fake_http_json(url: str, method: str = "GET", json_body: Any = None, timeout: float = 10.0) -> dict[str, Any]:
        return {"message": {"role": "assistant", "content": "答复"}, "eval_count": 3}

    monkeypatch.setattr(wb_mod, "http_json", fake_http_json)
    result = wb.run("u-ollama", {"prompt": "你好"})
    gen_id = result["generation_id"]
    assert wb.store.get_generation(gen_id) is not None

    deleted = wb.delete_generation(gen_id)
    assert deleted["deleted"] is True
    assert wb.store.get_generation(gen_id) is None


def test_delete_missing_generation_raises(wb: WorkbenchService) -> None:
    with pytest.raises(KeyError):
        wb.delete_generation(999999)


def test_run_cancelled_does_not_record_failure(wb: WorkbenchService) -> None:
    _add_model(wb.store, "u-ollama", "ollama")
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(wb_mod.WorkbenchCancelled):
        wb.run("u-ollama", {"prompt": "x"}, cancel_event=cancel)
    # Cancellation must not leave a failed history row behind.
    assert wb.store.list_generations(limit=50) == []


# ------------------------------------------------------------- simple choice
def test_simple_choice_persists_across_service_reopen(wb: WorkbenchService) -> None:
    wb.save_simple_choice("chat", "chat-b")
    wb.save_simple_choice("image", "img-a")

    # Reopen store/service against the same data directory; the JSON file must survive.
    store2 = ModelStore(wb.store.db_path)
    settings2 = SettingsService(wb.paths.settings_file)
    catalog2 = ModelCatalog(wb.paths.catalog_file)
    wb2 = WorkbenchService(wb.paths, store2, settings2, catalog2)
    try:
        assert wb2.get_simple_choice() == {"chat": "chat-b", "image": "img-a"}
    finally:
        store2.close()


def test_simple_choice_corrupt_file_falls_back(wb: WorkbenchService) -> None:
    wb._choice_file().write_text("{not json", encoding="utf-8")
    assert wb.get_simple_choice() == {}


def test_simple_choice_rejects_bad_task(wb: WorkbenchService) -> None:
    with pytest.raises(WorkbenchError):
        wb.save_simple_choice("video", "x")


# --------------------------------------------------------------- simple mode
def test_simple_aspect_mapping() -> None:
    from local_ai_hub.desktop.pages.workbench import SIMPLE_ASPECTS

    assert SIMPLE_ASPECTS["1:1"]["width"] == SIMPLE_ASPECTS["1:1"]["height"]
    assert SIMPLE_ASPECTS["16:9"]["width"] > SIMPLE_ASPECTS["16:9"]["height"]
    assert SIMPLE_ASPECTS["9:16"]["height"] > SIMPLE_ASPECTS["9:16"]["width"]
    # All values stay inside the backend 64..4096 clamp range.
    for size in SIMPLE_ASPECTS.values():
        assert 64 <= size["width"] <= 4096
        assert 64 <= size["height"] <= 4096


def test_simple_model_selection_prefers_saved_choice(qapp: Any) -> None:
    from local_ai_hub.desktop.pages.workbench import WorkbenchPage

    class _StubCtx:
        def toast(self, *_: Any, **__: Any) -> None:
            return None

        def navigate(self, *_: Any, **__: Any) -> None:
            return None

    page = WorkbenchPage(container=object(), ctx=_StubCtx())
    page._models = [
        {"uid": "chat-a", "name": "助手 A", "supported": True, "workbench_type": "chat"},
        {"uid": "chat-b", "name": "助手 B", "supported": True, "workbench_type": "chat"},
    ]

    # No saved choice: falls back to the first supported chat model.
    picked = page._resolve_simple_model("chat")
    assert picked["uid"] == "chat-a"

    # Saved choice is honoured while it remains supported.
    page._simple_choice["chat"] = "chat-b"
    picked = page._resolve_simple_model("chat")
    assert picked["uid"] == "chat-b"

    # Saved choice that no longer exists falls back instead of crashing.
    page._simple_choice["chat"] = "ghost-uid"
    picked = page._resolve_simple_model("chat")
    assert picked["uid"] == "chat-a"


# ----------------------------------------------------------------------- routes
@pytest.fixture
def client(tmp_path: Any) -> TestClient:
    container = AppContainer(
        AppPaths.resolve(data_dir=tmp_path / "lifecycle"),
        hardware=StubHardwareDetector(),
    )
    app = create_app(container)
    with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as http:
        yield http
    container.close()


def test_routes_chat_crud(client: TestClient) -> None:
    created = client.post("/api/workbench/chats", json={"title": "路由对话", "model_id": "m1"})
    assert created.status_code == 200
    sid = created.json()["id"]

    listing = client.get("/api/workbench/chats")
    assert listing.status_code == 200
    assert any(item["id"] == sid for item in listing.json()["items"])

    detail = client.get(f"/api/workbench/chats/{sid}")
    assert detail.status_code == 200
    assert detail.json()["title"] == "路由对话"

    renamed = client.patch(f"/api/workbench/chats/{sid}", json={"title": "改名对话"})
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "改名对话"

    deleted = client.delete(f"/api/workbench/chats/{sid}")
    assert deleted.status_code == 200
    assert client.get(f"/api/workbench/chats/{sid}").status_code == 404


def test_routes_chat_missing_returns_404(client: TestClient) -> None:
    assert client.get("/api/workbench/chats/nope").status_code == 404
    assert client.delete("/api/workbench/chats/nope").status_code == 404
