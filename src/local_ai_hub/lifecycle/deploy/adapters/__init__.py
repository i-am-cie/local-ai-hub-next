"""Runtime adapters: one per execution backend (Ollama, ComfyUI, Python)."""

from __future__ import annotations

from local_ai_hub.lifecycle.deploy.adapters.base import RuntimeAdapter
from local_ai_hub.lifecycle.deploy.adapters.comfyui import ComfyUIAdapter
from local_ai_hub.lifecycle.deploy.adapters.ollama import OllamaAdapter
from local_ai_hub.lifecycle.deploy.adapters.python_runtime import PythonRuntimeAdapter

__all__ = ["RuntimeAdapter", "OllamaAdapter", "ComfyUIAdapter", "PythonRuntimeAdapter"]


def default_adapters() -> dict[str, RuntimeAdapter]:
    return {
        "ollama": OllamaAdapter(),
        "comfyui": ComfyUIAdapter(),
        "python": PythonRuntimeAdapter(),
    }