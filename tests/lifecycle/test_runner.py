"""Unit tests for the subprocess runner used by deployment adapters."""

from __future__ import annotations

import sys
import threading
import time

import pytest

from local_ai_hub.lifecycle.deploy.context import DeployCancelled
from local_ai_hub.lifecycle.deploy.runner import (
    CommandRunner,
    hf_endpoint_candidates,
    hf_endpoint_from_settings,
    hf_url_candidates,
    rewrite_hf_url,
)


def test_streaming_captures_output_and_calls_callback() -> None:
    runner = CommandRunner()
    chunks: list[str] = []
    rc, out, err = runner.run(
        [sys.executable, "-c", "print('hello'); print('world')"],
        timeout=15,
        on_chunk=chunks.append,
    )
    assert rc == 0
    assert err == ""
    assert "hello" in "".join(chunks)
    assert out == "".join(chunks)


def test_streaming_cancel_is_responsive_when_child_is_silent() -> None:
    runner = CommandRunner()
    cancel = threading.Event()
    started = time.monotonic()

    def trigger() -> None:
        time.sleep(0.3)
        cancel.set()

    threading.Thread(target=trigger, daemon=True).start()
    with pytest.raises(DeployCancelled):
        runner.run(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            timeout=20,
            on_chunk=lambda _: None,
            cancel_event=cancel,
        )
    elapsed = time.monotonic() - started
    # The buggy blocking read only noticed cancellation when the process exited.
    assert elapsed < 5.0


def test_streaming_timeout_kills_silent_child() -> None:
    runner = CommandRunner()
    started = time.monotonic()
    rc, _, err = runner.run(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        timeout=0.5,
        on_chunk=lambda _: None,
    )
    assert rc == 124
    assert "timed out" in err
    assert time.monotonic() - started < 5.0


def test_hf_download_source_helpers() -> None:
    assert hf_endpoint_from_settings({}) == "https://huggingface.co"
    assert hf_endpoint_from_settings({"deploy": {"hf_endpoint": "https://hf-mirror.com/"}}) == "https://hf-mirror.com"
    assert hf_endpoint_from_settings({"deploy": {"hf_endpoint": "https://evil.example"}}) == "https://huggingface.co"
    assert hf_endpoint_candidates("https://hf-mirror.com") == [
        "https://hf-mirror.com",
        "https://huggingface.co",
    ]
    assert hf_endpoint_candidates("https://huggingface.co") == [
        "https://huggingface.co",
        "https://hf-mirror.com",
    ]
    original = "https://huggingface.co/Qwen/Qwen3.5-9B/resolve/main/model.safetensors?download=1"
    assert rewrite_hf_url(original, "https://hf-mirror.com") == (
        "https://hf-mirror.com/Qwen/Qwen3.5-9B/resolve/main/model.safetensors?download=1"
    )
    assert hf_url_candidates(original, "https://hf-mirror.com") == [
        "https://hf-mirror.com/Qwen/Qwen3.5-9B/resolve/main/model.safetensors?download=1",
        original,
    ]
    assert hf_url_candidates("https://cdn.example.com/model.bin", "https://hf-mirror.com") == [
        "https://cdn.example.com/model.bin"
    ]