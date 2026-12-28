"""Shared FastAPI helpers."""

from __future__ import annotations

from fastapi import Request

from local_ai_hub.lifecycle.container import AppContainer


def container_of(request: Request) -> AppContainer:
    return request.app.state.container