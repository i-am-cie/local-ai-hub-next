"""Offline scanner tests: synthetic ComfyUI / GGUF / TTS / ASR layouts."""

from __future__ import annotations

from pathlib import Path

import pytest

from local_ai_hub import scanner
from local_ai_hub.catalog import ModelCatalog


@pytest.fixture
def tiny_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """ComfyUI-style models root with tiny placeholder weights.

    The 10 MB weight threshold is monkeypatched away so no large file is
    written to disk; the scanner itself still only reads metadata.
    """

    monkeypatch.setattr(scanner, "MIN_WEIGHT_BYTES", 1)
    root = tmp_path / "ComfyUI_models"

    layout = {
        "checkpoints": ["ltx-video-2b.safetensors"],
        "upscale_models": [
            "seedvr2_7b_int8_convrot.safetensors",
            "seedvr2_ema_vae_fp16.safetensors",
            "relayvsr_x2_lightx2v_int8_convrot.safetensors",
            "relayvsr_flash_vae_x2_fp32.safetensors",
        ],
        "diffusion_models": ["qwen-image-edit-2511-Q4_K_M.gguf"],
    }
    for folder, names in layout.items():
        d = root / folder
        d.mkdir(parents=True)
        for name in names:
            (d / name).write_bytes(b"placeholder")
    return root


def test_scan_synthetic_comfy_root_read_only(tiny_files: Path) -> None:
    scan = scanner.scan_local(roots=[str(tiny_files)])
    assert scan["errors"] == []
    assert scan["count"] >= 5
    paths = [Path(item["path"]) for item in scan["items"]]
    assert all(p.exists() for p in paths)
    # Every scanned item keeps its ComfyUI runtime / folder metadata.
    for item in scan["items"]:
        assert item["runtime"] == "comfyui"
        assert item["folder"]


def test_match_catalog_matches_local_models(tiny_files: Path, catalog: ModelCatalog) -> None:
    scan = scanner.scan_local(roots=[str(tiny_files)])
    matched = scanner.match_catalog(catalog.models(), scan)
    installed = matched["installed"]

    assert "seedvr2-7b-int8-local" in installed
    seedvr = installed["seedvr2-7b-int8-local"]
    assert seedvr["installed"] is True
    assert len(seedvr["matched_files"]) == 2

    assert "relayvsr-x2-local" in installed
    assert len(installed["relayvsr-x2-local"]["matched_files"]) == 2


def test_match_catalog_gguf_and_tts_and_unmatched(catalog: ModelCatalog) -> None:
    scan = {
        "items": [
            {
                "kind": "directory",
                "name": "Qwen4-35B-A3B",
                "path": "E:/models/qwen4",
                "size_gb": 29.8,
                "category": "text",
                "runtime": "gguf",
                "files": [
                    "E:/models/Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf",
                    "E:/models/Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00002-of-00002.gguf",
                    "E:/models/mmproj-Qwen4-35B-A3B-F16.gguf",
                ],
            },
            {
                "kind": "directory",
                "name": "IndexTTS-2.5",
                "path": "E:/asr_models/IndexTTS-2.5",
                "size_gb": 10.22,
                "category": "audio",
                "runtime": "local",
                "files": [
                    "E:/asr_models/IndexTTS-2.5/gpt.pth",
                    "E:/asr_models/IndexTTS-2.5/s2mel.pth",
                ],
            },
            {
                "kind": "directory",
                "name": "CosyVoice3-0.5B-2512",
                "path": "E:/tts_models/CosyVoice3-0.5B-2512",
                "size_gb": 5.05,
                "category": "audio",
                "runtime": "local",
                "files": [
                    "E:/tts_models/CosyVoice3-0.5B-2512/cosyvoice3.yaml",
                    "E:/tts_models/CosyVoice3-0.5B-2512/llm.pt",
                ],
            },
            {
                "kind": "directory",
                "name": "faster-whisper-medium",
                "path": "E:/asr_models/faster-whisper-medium",
                "size_gb": 1.53,
                "category": "audio",
                "runtime": "local",
                "files": [
                    "E:/asr_models/faster-whisper-medium/config.json",
                    "E:/asr_models/faster-whisper-medium/model.bin",
                ],
            },
            {
                "kind": "directory",
                "name": "mystery-weights",
                "path": "E:/models/mystery",
                "size_gb": 3.1,
                "category": "other",
                "runtime": "local",
                "files": ["E:/models/mystery/unknown.bin"],
            },
        ]
    }
    matched = scanner.match_catalog(catalog.models(), scan)
    installed = matched["installed"]
    assert "qwen4-35b-a3b-local" in installed
    assert "indextts-2.5-local" in installed
    assert "cosyvoice3-0.5b-local" in installed
    assert "faster-whisper-medium-local" in installed
    assert len(installed["qwen4-35b-a3b-local"]["matched_files"]) == 3
    unmatched_paths = {item["path"] for item in matched["unmatched"]}
    assert "E:/models/mystery" in unmatched_paths


def test_partial_pattern_match_is_not_installed(catalog: ModelCatalog) -> None:
    # Only one of the two SeedVR2 weights present -> model must NOT count installed.
    scan = {
        "items": [
            {
                "kind": "directory",
                "name": "seedvr",
                "path": "D:/models/seedvr",
                "size_gb": 8.4,
                "category": "upscale",
                "runtime": "comfyui",
                "files": ["D:/models/seedvr/seedvr2_7b_int8_convrot.safetensors"],
            }
        ]
    }
    matched = scanner.match_catalog(catalog.models(), scan)
    assert "seedvr2-7b-int8-local" not in matched["installed"]
    assert len(matched["unmatched"]) == 1


def test_scan_cache_roundtrip(tmp_path: Path) -> None:
    cache_file = tmp_path / "scan_cache.json"
    scan = {"scanned_at": "2026-12-17T00:00:00+00:00", "count": 1, "items": [{"name": "x"}], "errors": []}
    scanner.save_scan_cache(scan, cache_file)
    loaded = scanner.load_scan_cache(cache_file)
    assert loaded == scan
    assert scanner.load_scan_cache(tmp_path / "missing.json") is None


def test_classify_path_categories() -> None:
    assert scanner.classify_path("Qwen4-35B-A3B-Uncensored-gguf") == "text"
    assert scanner.classify_path("qwen_image_2.1_int8") == "image"
    assert scanner.classify_path("minimax_h3_ref2va") == "video"
    assert scanner.classify_path("seedvr2_7b_int8") == "upscale"
    assert scanner.classify_path("trellis_2_shape_vae") == "3d"
    assert scanner.classify_path("cosyvoice3.yaml") == "audio"
    assert scanner.classify_path("random.bin") == "other"
