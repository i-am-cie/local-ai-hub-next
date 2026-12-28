"""Execution context shared by deployment stages and runtime adapters."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from local_ai_hub.lifecycle.config import AppPaths


class DeployError(Exception):
    """A deployment stage failed with a user-readable message."""


class DeployCancelled(DeployError):
    """The user cancelled the deployment."""


@dataclass
class DeployContext:
    deployment_id: str
    model: dict[str, Any]
    paths: AppPaths
    settings: dict[str, Any]
    options: dict[str, Any]
    runner: Any
    pm: Any
    log: Callable[[str], None]
    progress: Callable[[int, str | None], None]
    cancel_event: threading.Event
    stages_data: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    _buffer: str = ""

    def check_cancel(self) -> None:
        if self.cancel_event.is_set():
            raise DeployCancelled("部署已被用户取消")

    def log_stream(self, chunk: str) -> None:
        """Turn raw subprocess chunks (with \\r progress bars) into tidy log lines."""

        self._buffer += chunk.replace("\r\n", "\n")
        parts = self._buffer.replace("\r", "\n").split("\n")
        self._buffer = parts.pop()
        for line in parts:
            line = line.strip()
            if line:
                self.log(line[:500])
        if len(self._buffer) > 2000:
            self.log(self._buffer[:500])
            self._buffer = ""

    def flush_stream(self) -> None:
        if self._buffer.strip():
            self.log(self._buffer.strip()[:500])
        self._buffer = ""


def safe_model_dirname(model_id: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in model_id)