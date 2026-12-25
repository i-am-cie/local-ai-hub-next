"""Shared pytest fixtures for Local AI Hub.

All fixtures are offline and synthetic: the reference hardware is a fixed
dict matching the README reference machine (Intel i7-13700HX / RTX 5060
Laptop 8GB / 15.72GB RAM / 83GB free data disk), and runtime
state lives under ``tmp_path`` so no real user directory is touched.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from local_ai_hub.catalog import ModelCatalog
from local_ai_hub.config import AppPaths
from local_ai_hub.service import HubService
from local_ai_hub.tiers import load_tiers


def _reference_hardware() -> dict:
    """Fixed reference machine used across tiers / API / CLI tests."""

    return {
        "captured_at": "2026-12-17T00:00:00+00:00",
        "hostname": "test-laptop",
        "os": "Windows",
        "os_version": "11",
        "architecture": "AMD64",
        "python_version": "3.13.16",
        "cpu": {"model": "Intel Core i7-13700HX", "physical_cores": 16, "logical_cores": 24},
        "memory": {"total_gb": 15.72, "available_gb": 9.0, "used_percent": 42.7},
        "gpus": [
            {
                "index": 0,
                "name": "NVIDIA GeForce RTX 5060 Laptop GPU",
                "vendor": "nvidia",
                "vram_total_gb": 8.0,
                "vram_free_gb": 6.5,
                "vram_used_gb": 1.5,
                "driver_version": "572.83",
                "temperature_c": 55.0,
                "utilization_percent": 12.0,
                "source": "nvidia-smi",
            }
        ],
        "disks": [
            {"mount": "E:\\", "total_gb": 500.0, "free_gb": 83.0, "used_percent": 83.4},
            {"mount": "C:\\", "total_gb": 256.0, "free_gb": 41.0, "used_percent": 84.0},
        ],
        "data_disk": {"mount": "E:\\", "total_gb": 500.0, "free_gb": 83.0, "used_percent": 83.4},
        "accelerator": {
            "has_cuda": True,
            "backend": "cuda",
            "vram_total_gb": 8.0,
            "vram_free_gb": 6.5,
            "cuda_version": "12.9",
            "driver_version": "572.83",
            "primary_gpu": "NVIDIA GeForce RTX 5060 Laptop GPU",
        },
        "profile": {
            "vram_gb": 8.0,
            "ram_gb": 15.7,
            "label": "8GB 主流级",
            "summary": "NVIDIA GeForce RTX 5060 Laptop GPU · 8.0 GB 显存 · 15.7 GB 内存",
        },
    }


@pytest.fixture
def reference_hardware() -> dict:
    return _reference_hardware()


@pytest.fixture
def high_end_hardware() -> dict:
    """16GB 显存 / 32GB 内存 / 200GB 空闲的对照机。"""

    hw = _reference_hardware()
    hw["gpus"][0]["vram_total_gb"] = 16.0
    hw["gpus"][0]["vram_free_gb"] = 14.0
    hw["memory"]["total_gb"] = 32.0
    hw["memory"]["available_gb"] = 22.0
    hw["disks"][0]["free_gb"] = 200.0
    hw["data_disk"]["free_gb"] = 200.0
    hw["accelerator"]["vram_total_gb"] = 16.0
    hw["accelerator"]["vram_free_gb"] = 14.0
    hw["profile"]["vram_gb"] = 16.0
    hw["profile"]["ram_gb"] = 32.0
    return hw


@pytest.fixture
def tmp_paths(tmp_path: Path) -> AppPaths:
    """AppPaths resolved against a temporary data dir (no real home dir)."""

    return AppPaths.resolve(data_dir=tmp_path)


@pytest.fixture
def catalog(tmp_paths: AppPaths) -> ModelCatalog:
    return ModelCatalog(tmp_paths.catalog_file)


@pytest.fixture
def tiers_data(tmp_paths: AppPaths) -> dict:
    return load_tiers(tmp_paths.tiers_file)


@pytest.fixture
def service(tmp_paths: AppPaths) -> HubService:
    return HubService(paths=tmp_paths)


@pytest.fixture
def fake_installed_map() -> dict[str, dict]:
    """A synthetic installed-model map mirroring the local workstation stack."""

    def entry(model_id: str, name: str, size_gb: float, paths: list[str]) -> dict:
        return {
            "installed": True,
            "model_id": model_id,
            "model_name": name,
            "local_size_gb": size_gb,
            "paths": paths,
            "matched_files": paths,
            "matched_items": [],
            "missing_patterns": [],
        }

    return {
        "qwen4-35b-a3b-local": entry(
            "qwen4-35b-a3b-local",
            "Qwen4-35B-A3B Uncensored AD-IQ3_S",
            29.8,
            [
                "E:/models/Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf",
                "E:/models/Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00002-of-00002.gguf",
                "E:/models/mmproj-Qwen4-35B-A3B-F16.gguf",
            ],
        ),
        "qwen-image-2.1-int8-local": entry(
            "qwen-image-2.1-int8-local",
            "Qwen-Image 2.1 INT8",
            16.2,
            [
                "C:/AI/ComfyUI/models/diffusion_models/qwen_image_2.1_int8_convrot.safetensors",
                "C:/AI/ComfyUI/models/text_encoders/qwen3.5_9b_qwen_image_2.1_pe_i2i.int8_convrot.safetensors",
                "C:/AI/ComfyUI/models/vae/qwen_image_2.1_vae_bf16.safetensors",
            ],
        ),
        "minimax-h3-ref2va-local": entry(
            "minimax-h3-ref2va-local",
            "MiniMax H3 Ref2VA 33B INT8",
            39.5,
            [
                "C:/AI/ComfyUI/models/diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors",
                "C:/AI/ComfyUI/models/text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
                "C:/AI/ComfyUI/models/vae/minimax_h3_video_vae_int8_convrot.safetensors",
            ],
        ),
        "seedvr2-7b-int8-local": entry(
            "seedvr2-7b-int8-local",
            "SeedVR2 7B INT8",
            8.4,
            [
                "C:/AI/ComfyUI/models/upscale_models/seedvr2_7b_int8_convrot.safetensors",
                "C:/AI/ComfyUI/models/upscale_models/seedvr2_ema_vae_fp16.safetensors",
            ],
        ),
        "trellis-2-int8-local": entry(
            "trellis-2-int8-local",
            "TRELLIS 2 INT8",
            8.4,
            [
                "C:/AI/ComfyUI/models/upscale_models/trellis_2_int8_convrot.safetensors",
                "C:/AI/ComfyUI/models/upscale_models/trellis_2_shape_vae_bf16.safetensors",
                "C:/AI/ComfyUI/models/upscale_models/trellis_2_texture_vae_bf16.safetensors",
                "C:/AI/ComfyUI/models/upscale_models/dino_v3_vit_l.safetensors",
            ],
        ),
        "indextts-2.5-local": entry(
            "indextts-2.5-local",
            "IndexTTS 2.5",
            10.22,
            ["E:/asr_models/IndexTTS-2.5/gpt.pth", "E:/asr_models/IndexTTS-2.5/s2mel.pth"],
        ),
    }


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure Supabase env vars cannot leak into offline tests."""

    env_vars = (
        "SUPABASE_URL",
        "SUPABASE_ANON_KEY",
        "SUPABASE_KEY",
        "SUPABASE_TABLE",
        "SUPABASE_CATALOG_ID",
        "SUPABASE_AUTO_SYNC",
        "LAH_MODEL_ROOTS",
        "LAH_TOOLS_ROOT",
        "LAH_DISABLE_AUTO_DISCOVERY",
        "COMFYUI_DIR",
        "LLAMA_CPP_DIR",
        "LAH_DISABLE_NETWORK",
        "LAH_ALLOW_CUSTOM_SUPABASE",
        "LAH_ALLOW_CUSTOM_GITHUB",
        "LAH_ALLOW_CUSTOM_UPDATE_HOST",
        "LAH_API_TOKEN",
        "LAH_CATALOG_PRIORITY",
        "LAH_CATALOG_FALLBACK",
        "LAH_CATALOG_POLL_MINUTES",
        "LAH_CATALOG_AUTO_SYNC",
        "LAH_GITHUB_CATALOG_ENABLED",
        "LAH_GITHUB_REPO",
        "LAH_GITHUB_BRANCH",
        "LAH_GITHUB_CATALOG_PATH",
        "LAH_GITHUB_CATALOG_URL",
        "LAH_GITHUB_RELEASE_ASSET",
        "LAH_APP_UPDATE_USE_SUPABASE",
        "LAH_APP_UPDATE_USE_GITHUB",
        "LAH_APP_UPDATE_REPO",
        "LAH_APP_UPDATE_TABLE",
        "LAH_APP_UPDATE_CHANNEL",
        "LAH_APP_UPDATE_AUTO_CHECK",
        "SUPABASE_SECRET_KEY",
        "SUPABASE_SERVICE_ROLE_KEY",
        "SERVICE_ROLE_KEY",
    )
    for var in env_vars:
        monkeypatch.delenv(var, raising=False)
    # Tests must not pick up models from the developer workstation's drives.
    monkeypatch.setenv("LAH_DISABLE_AUTO_DISCOVERY", "1")
