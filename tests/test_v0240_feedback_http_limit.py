"""v0.24.0 — 本机 API 仅对反馈预览/提交路由放宽请求体上限（真实附件 Base64）。"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from local_ai_hub.http_security import RequestBodyLimitMiddleware


def _build_app() -> FastAPI:
    app = FastAPI()

    @app.post("/api/v1/feedback")
    async def submit(request: Request) -> dict[str, int]:
        return {"size": len(await request.body())}

    @app.post("/api/v1/feedback/preview")
    async def preview(request: Request) -> dict[str, int]:
        return {"size": len(await request.body())}

    @app.post("/api/v1/feedback/triage")
    async def triage(request: Request) -> dict[str, int]:
        return {"size": len(await request.body())}

    app.add_middleware(
        RequestBodyLimitMiddleware,
        max_bytes=100,
        exempt_prefixes=(),
        overrides=(
            ("/api/v1/feedback", 1000),
            ("/api/v1/feedback/preview", 1000),
        ),
    )
    return app


def test_feedback_routes_allow_larger_attachment_body() -> None:
    client = TestClient(_build_app())
    payload = b"x" * 500
    assert client.post("/api/v1/feedback", content=payload).status_code == 200
    assert client.post("/api/v1/feedback/preview", content=payload).status_code == 200
    assert client.post("/api/v1/feedback", content=payload).json() == {"size": 500}
    # Other mutating routes keep the global cap.
    assert client.post("/api/v1/feedback/triage", content=payload).status_code == 413
    # Even the widened routes stay capped.
    assert client.post("/api/v1/feedback", content=b"x" * 1001).status_code == 413
    assert client.post("/api/v1/feedback/preview", content=b"x" * 1001).status_code == 413
    # Streaming (no Content-Length) bodies are counted and capped too.
    chunks = (chunk for chunk in [b"x" * 600, b"x" * 600])
    assert client.post("/api/v1/feedback", content=chunks).status_code == 413
