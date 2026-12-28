"""Regression tests for the lifecycle CLI entry point."""

from __future__ import annotations

import pytest


def test_main_runs_lifecycle_app_factory(monkeypatch) -> None:
    import uvicorn

    from local_ai_hub.lifecycle import cli

    captured: dict[str, object] = {}

    def fake_run(target: str, **kwargs):
        captured["target"] = target
        captured.update(kwargs)

    monkeypatch.setattr(uvicorn, "run", fake_run)

    rc = cli.main(["--no-browser", "--host", "127.0.0.1", "--port", "8877"])

    assert rc == 0
    assert captured["target"] == "local_ai_hub.lifecycle.main:create_app"
    assert captured["factory"] is True
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 8877


def test_main_factory_target_is_importable() -> None:
    import importlib

    module_path, _, attr = "local_ai_hub.lifecycle.main:create_app".partition(":")
    module = importlib.import_module(module_path)
    assert callable(getattr(module, attr))