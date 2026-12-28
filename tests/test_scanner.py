"""Offline scanner tests: synthetic ComfyUI / GGUF / TTS / ASR layouts."""

from __future__ import annotations

import json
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


def test_classify_path_recognizes_sd_xl_variants() -> None:
    assert scanner.classify_path("checkpoints/sd_xl_base_1.0.safetensors") == "image"
    assert scanner.classify_path("checkpoints/SD-XL-refiner.safetensors") == "image"


def test_scan_local_marks_truncated_when_limit_hit(tiny_files: Path) -> None:
    truncated = scanner.scan_local(roots=[str(tiny_files)], max_items=2)
    assert truncated["count"] == 2
    assert truncated["truncated"] is True
    assert truncated["truncated_reason"] == "item_limit"
    assert truncated["timed_out"] is False
    full = scanner.scan_local(roots=[str(tiny_files)], max_items=100)
    assert full["truncated"] is False
    assert full["truncated_reason"] is None


def test_scan_local_keeps_largest_items_across_roots(tmp_path: Path, monkeypatch) -> None:
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    root_a.mkdir()
    root_b.mkdir()
    by_root = {
        str(root_a): [
            {
                "kind": "file",
                "name": "a-big.gguf",
                "path": str(root_a / "a-big.gguf"),
                "size_gb": 20.0,
                "category": "text",
                "files": [],
            },
            {
                "kind": "file",
                "name": "a-small.gguf",
                "path": str(root_a / "a-small.gguf"),
                "size_gb": 1.0,
                "category": "text",
                "files": [],
            },
        ],
        str(root_b): [
            {
                "kind": "file",
                "name": "b-huge.safetensors",
                "path": str(root_b / "b-huge.safetensors"),
                "size_gb": 40.0,
                "category": "image",
                "files": [],
            },
        ],
    }
    monkeypatch.setattr(
        scanner,
        "_iter_generic",
        lambda root, origin, deadline=None: by_root[str(root)] if origin != "skip" else [],
    )
    monkeypatch.setattr(scanner, "_comfy_models_dir", lambda root: False)
    monkeypatch.setattr(scanner, "default_model_roots", lambda: [])
    result = scanner.scan_local(
        roots=[{"path": str(root_a), "origin": "custom"}, {"path": str(root_b), "origin": "custom"}],
        max_items=2,
    )
    assert result["truncated"] is True
    assert [item["name"] for item in result["items"]] == ["b-huge.safetensors", "a-big.gguf"]


def test_generic_scanner_keeps_small_upscale_weights(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "generic"
    root.mkdir()
    small = root / "RealESRGAN_x4plus.pth"
    small.write_bytes(b"tiny")
    monkeypatch.setattr(
        scanner,
        "_direct_total",
        lambda directory, filenames, deadline=None: (0.01, [str(directory / name) for name in filenames]),
    )
    items = scanner._iter_generic(root, "custom")
    assert any(str(small) in item["files"] for item in items)
    assert scanner.MIN_GENERIC_GB == 0.005


def test_generic_container_with_loose_weights_keeps_child_models(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(scanner, "MIN_WEIGHT_BYTES", 1)
    monkeypatch.setattr(scanner, "MIN_GENERIC_GB", 0.0)
    root = tmp_path / "models"
    sub = root / "submodel"
    sub.mkdir(parents=True)
    loose = root / "loose.gguf"
    child = sub / "big.gguf"
    loose.write_bytes(b"x" * 10)
    child.write_bytes(b"x" * 20)
    items = scanner._iter_generic(root, "custom")
    by_name = {item["name"]: item for item in items}
    assert set(by_name) == {"models", "submodel"}
    assert by_name["models"]["files"] == [str(loose)]
    assert by_name["submodel"]["files"] == [str(child)]
    assert by_name["submodel"]["path"] == str(sub)


def test_generic_hf_cache_records_snapshot_dir(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(scanner, "MIN_WEIGHT_BYTES", 1)
    monkeypatch.setattr(scanner, "MIN_GENERIC_GB", 0.0)
    cache = tmp_path / "models--Systran--faster-whisper-medium"
    snapshot = cache / "snapshots" / "abc123"
    snapshot.mkdir(parents=True)
    weight = snapshot / "model.bin"
    weight.write_bytes(b"x" * 20)
    (snapshot / "config.json").write_text("{}", encoding="utf-8")
    items = scanner._iter_generic(tmp_path, "huggingface")
    by_name = {item["name"]: item for item in items}
    assert by_name[cache.name]["path"] == str(cache)
    assert by_name[cache.name]["model_dir"] == str(snapshot)


def test_match_catalog_local_match_override_patterns(catalog: ModelCatalog) -> None:
    scan = {
        "items": [
            {
                "kind": "directory",
                "name": "custom-qwen",
                "path": "/models/custom-qwen",
                "size_gb": 2.5,
                "category": "text",
                "runtime": "gguf",
                "files": ["/models/custom-qwen/my-qwen35-q4.gguf"],
            }
        ]
    }
    assert scanner.match_catalog(catalog.models(), scan)["installed"] == {}
    overrides = {"local_match": {"qwen3.5-4b": ["my-qwen35-q4.gguf"]}}
    installed = scanner.match_catalog(catalog.models(), scan, overrides=overrides)["installed"]
    assert installed["qwen3.5-4b"]["installed"] is True
    # Dict form with a patterns list works too; blank entries are ignored.
    dict_overrides = {"local_match": {"qwen3.5-4b": {"patterns": ["", "my-qwen35-*.gguf"]}}}
    installed = scanner.match_catalog(catalog.models(), scan, overrides=dict_overrides)["installed"]
    assert installed["qwen3.5-4b"]["installed"] is True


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
    item = {
        "kind": "directory",
        "name": "x",
        "path": str(tmp_path / "x"),
        "category": "text",
        "runtime": "gguf",
        "size_gb": 1.0,
        "folder": None,
        "files": [str(tmp_path / "x" / "model.gguf")],
    }
    scan = {
        "scanned_at": "2026-12-17T00:00:00+00:00",
        "roots": [{"path": str(tmp_path), "origin": "models"}],
        "count": 1,
        "items": [item],
        "errors": [],
    }
    scanner.save_scan_cache(scan, cache_file)
    loaded = scanner.load_scan_cache(cache_file)
    assert loaded is not None
    assert loaded["schema_version"] == scanner.SCAN_CACHE_SCHEMA_VERSION
    assert loaded["items"] == [item]
    assert scanner.load_scan_cache(tmp_path / "missing.json") is None

    # Corrupt structure or missing/old schema_version must be rejected, never
    # propagated to callers that assume item.get(...) is safe.
    for bad in (
        {"schema_version": 1, "items": "oops", "roots": [], "errors": []},
        {"schema_version": 1, "items": [{"name": "x"}], "roots": [], "errors": []},
        {"schema_version": 999, "items": [], "roots": [], "errors": []},
        {"items": [], "roots": [], "errors": []},
    ):
        cache_file.write_text(json.dumps(bad), encoding="utf-8")
        assert scanner.load_scan_cache(cache_file) is None
    cache_file.write_text("{broken json", encoding="utf-8")
    assert scanner.load_scan_cache(cache_file) is None
    # NaN/Infinity are not valid catalog numbers even though Python's json
    # module accepts them by default; reject at parse time and via _is_number.
    non_finite = (
        '{"schema_version": 1, "roots": [], "errors": [], "scanned_at": "2026-12-18T00:00:00+00:00", '
        '"count": 1, "items": [{"kind": "directory", "name": "x", "path": "x", "category": "text", '
        '"runtime": "gguf", "size_gb": NaN, "folder": null, "files": []}]}'
    )
    cache_file.write_text(non_finite, encoding="utf-8")
    assert scanner.load_scan_cache(cache_file) is None
    assert scanner._is_number(float("nan")) is False
    assert scanner._is_number(float("inf")) is False


def test_classify_path_categories() -> None:
    assert scanner.classify_path("Qwen4-35B-A3B-Uncensored-gguf") == "text"
    assert scanner.classify_path("qwen_image_2.1_int8") == "image"
    assert scanner.classify_path("minimax_h3_ref2va") == "video"
    assert scanner.classify_path("seedvr2_7b_int8") == "upscale"
    assert scanner.classify_path("trellis_2_shape_vae") == "3d"
    assert scanner.classify_path("cosyvoice3.yaml") == "audio"
    assert scanner.classify_path("random.bin") == "other"


def test_folder_category_component_upscale_and_fallback() -> None:
    component = next(iter(scanner.COMPONENT_DIRS))
    assert scanner._folder_category(component, "whatever.safetensors") == "component"
    assert scanner._folder_category("upscale_models", "random.safetensors") == "upscale"
    assert scanner._folder_category("frame_interpolation", "random.safetensors") == "upscale"
    assert scanner._folder_category("diffusion_models", "random.safetensors") == "image"
    assert scanner._folder_category("checkpoints", "flux-dev.safetensors") == "image"


def test_iter_generic_hf_lmstudio_and_gguf_roots(tmp_path: Path, monkeypatch) -> None:
    # HF cache snapshot layout (models--org--name) aggregated without descending into blobs/snapshots.
    hf = tmp_path / "hub" / "models--Qwen--Qwen3.5-4B"
    (hf / "snapshots" / "abc").mkdir(parents=True)
    (hf / "snapshots" / "abc" / "model-00001-of-00001.safetensors").write_bytes(b"x")
    (hf / "config.json").write_text("{}", encoding="utf-8")

    # Diffusers-style HF directory with model_index.json and direct weights.
    diffusers = tmp_path / "diffusers" / "Qwen-Image-2.1-Int8"
    diffusers.mkdir(parents=True)
    (diffusers / "model_index.json").write_text("{}", encoding="utf-8")
    (diffusers / "qwen_image_2.1_int8.safetensors").write_bytes(b"x")

    # LM Studio / plain GGUF folder layout.
    lmstudio = tmp_path / "lmstudio" / "Qwen3.5-9B-GGUF"
    lmstudio.mkdir(parents=True)
    (lmstudio / "model.gguf").write_bytes(b"x")

    # Unknown name with GGUF still classified as text via fallback.
    unnamed = tmp_path / "lmstudio" / "mystery-bundle"
    unnamed.mkdir(parents=True)
    (unnamed / "weights.gguf").write_bytes(b"x")

    # Ollama manifest trees are handled by _iter_ollama, not by the generic walker.
    (tmp_path / "ollama" / "manifests" / "registry.ollama.ai" / "library" / "qwen3").mkdir(parents=True)

    # Depth 4 is inside the boundary (the directory holding weights is scanned).
    depth_four = tmp_path / "four" / "b" / "c" / "d"
    depth_four.mkdir(parents=True)
    (depth_four / "model.gguf").write_bytes(b"x")

    # Too-deep nested weight directory beyond depth 4 is skipped.
    deep = tmp_path / "a" / "b" / "c" / "d" / "e"
    deep.mkdir(parents=True)
    (deep / "model.gguf").write_bytes(b"x")

    def fake_dir_total(directory, max_depth=4, deadline=None):
        files = [str(p) for p in directory.rglob("*") if p.is_file()]
        return 5.0, files

    def fake_direct_total(directory, filenames, deadline=None):
        return 5.0, [str(directory / name) for name in filenames]

    monkeypatch.setattr(scanner, "_dir_total", fake_dir_total)
    monkeypatch.setattr(scanner, "_direct_total", fake_direct_total)
    items = scanner._iter_generic(tmp_path, "huggingface")
    names = {item["name"] for item in items}
    assert "models--Qwen--Qwen3.5-4B" in names
    assert "Qwen-Image-2.1-Int8" in names
    assert "Qwen3.5-9B-GGUF" in names
    assert "mystery-bundle" in names
    assert "d" in names
    assert all(item["name"] != "e" for item in items)

    by_name = {item["name"]: item for item in items}
    assert by_name["Qwen-Image-2.1-Int8"]["category"] == "image"
    assert by_name["Qwen3.5-9B-GGUF"]["runtime"] == "gguf"
    assert by_name["Qwen3.5-9B-GGUF"]["category"] == "text"
    assert by_name["mystery-bundle"]["category"] == "text"
    assert by_name["models--Qwen--Qwen3.5-4B"]["folder"] is None
    hf_model_dir = Path(by_name["models--Qwen--Qwen3.5-4B"]["model_dir"])
    assert hf_model_dir.name == "abc"
    assert hf_model_dir.parent.name == "snapshots"


def test_iter_ollama_maps_manifest_layers_to_blobs(tmp_path: Path, monkeypatch, catalog: ModelCatalog) -> None:
    monkeypatch.setattr(scanner, "MIN_WEIGHT_BYTES", 1)
    monkeypatch.setattr(scanner, "MIN_GENERIC_GB", 0.0)
    root = tmp_path / "ollama"
    manifest = root / "manifests" / "registry.ollama.ai" / "library" / "qwen3.5" / "4b"
    manifest.parent.mkdir(parents=True)
    blob = root / "blobs" / "sha256-abc123"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"x" * 32)
    manifest.write_text(
        json.dumps(
            {
                "layers": [
                    {"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:abc123", "size": 32},
                    {"mediaType": "application/vnd.ollama.image.template", "digest": "sha256:missing", "size": 1},
                ]
            }
        ),
        encoding="utf-8",
    )
    items = scanner._iter_ollama(root)
    assert len(items) == 1
    item = items[0]
    assert item["kind"] == "ollama"
    assert item["runtime"] == "ollama"
    assert item["name"] == "qwen3.5:4b"
    assert item["category"] == "text"
    assert item["path"] == str(blob)
    assert item["files"] == [str(blob)]

    scan = scanner.scan_local(roots=[{"path": str(root), "origin": "ollama"}])
    assert scan["count"] == 1
    assert scan["items"][0]["runtime"] == "ollama"

    # Explicit roots (custom/env/override origin) must still use shape-based
    # Ollama dispatch and keep the semantic "ollama" origin.
    explicit_scan = scanner.scan_local(roots=[str(root)])
    assert explicit_scan["count"] == 1
    assert explicit_scan["items"][0]["runtime"] == "ollama"
    assert explicit_scan["roots"][0]["origin"] == "ollama"

    matched = scanner.match_catalog(catalog.models(), scan)
    assert "qwen3.5-4b" in matched["installed"]
    installed = matched["installed"]["qwen3.5-4b"]
    assert installed["local_size_gb"] == item["size_gb"]
    assert installed["paths"] == [str(blob)]
    assert matched["unmatched"] == []

    # A manifest without a matching blob is ignored.
    blob.unlink()
    assert scanner._iter_ollama(root) == []


def test_dir_total_collects_config_and_ignores_small_weights(tmp_path: Path, monkeypatch) -> None:
    model = tmp_path / "model"
    (model / "run-temp").mkdir(parents=True)
    (model / "nested").mkdir()
    (model / "config.json").write_text("{}", encoding="utf-8")
    (model / "cosyvoice3.yaml").write_text("x", encoding="utf-8")
    (model / "tiny.safetensors").write_bytes(b"x" * 10)
    (model / "nested" / "big.bin").write_bytes(b"x" * 64)
    (model / "nested" / "deeper").mkdir()
    (model / "nested" / "deeper" / "deep.bin").write_bytes(b"x" * 64)
    (model / "nested" / "ignore.txt").write_bytes(b"x" * 64)
    (model / "run-temp" / "ignored.safetensors").write_bytes(b"x" * 64)
    monkeypatch.setattr(scanner, "MIN_WEIGHT_BYTES", 32)
    gb, files = scanner._dir_total(model)
    assert gb > 0
    names = {Path(f).name for f in files}
    assert {"config.json", "cosyvoice3.yaml", "big.bin", "deep.bin"} <= names
    assert "tiny.safetensors" not in names
    assert "ignore.txt" not in names
    assert "ignored.safetensors" not in names

    # Depth limit stops descending into grandchildren.
    _, files_shallow = scanner._dir_total(model, max_depth=1)
    shallow_names = {Path(f).name for f in files_shallow}
    assert "config.json" in shallow_names
    assert "big.bin" in shallow_names
    assert "deep.bin" not in shallow_names


def test_scan_local_roots_dict_error_and_dedupe(tmp_path: Path, monkeypatch) -> None:
    root_a = tmp_path / "models_a"
    root_b = tmp_path / "models_b"
    root_a.mkdir()
    root_b.mkdir()

    calls = []

    def fake_iter(root, origin, deadline=None):
        calls.append((root.name, origin))
        if root == root_b:
            raise RuntimeError("permission denied")
        return [
            {
                "kind": "directory",
                "name": "qwen3.5-4b",
                "path": str(root / "same.safetensors"),
                "size_gb": 3.0,
                "category": "text",
                "runtime": "local",
                "files": [],
            },
            {
                "kind": "directory",
                "name": "dup",
                "path": str(root / "same.safetensors"),
                "size_gb": 1.0,
                "category": "text",
                "runtime": "local",
                "files": [],
            },
        ]

    monkeypatch.setattr(scanner, "_iter_generic", fake_iter)
    monkeypatch.setattr(scanner, "_comfy_models_dir", lambda root: False)
    result = scanner.scan_local(
        roots=[
            {"path": str(root_a), "origin": "huggingface"},
            {"path": "", "origin": "custom"},
            {"path": str(root_b), "origin": "custom"},
        ],
        max_items=10,
    )
    assert result["count"] == 1  # duplicate paths deduped case-insensitively
    assert result["truncated"] is False
    assert result["roots"][0]["origin"] == "huggingface"
    assert result["roots"][0]["disk"]
    assert result["items"][0]["root"] == str(root_a)
    assert result["items"][0]["disk"]
    assert result["errors"] and "permission denied" in result["errors"][0]
    assert calls == [("models_a", "huggingface"), ("models_b", "custom")]


def test_scan_deadline_and_root_limit_are_reported(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "models"
    root.mkdir()
    monkeypatch.setattr(scanner, "default_model_roots", lambda: [])
    ticks = iter([100.0, 101.0])
    monkeypatch.setattr(scanner.time, "monotonic", lambda: next(ticks))
    result = scanner.scan_local(roots=[{"path": str(root), "origin": "custom"}], max_seconds=0.5)
    assert result["timed_out"] is True
    assert result["truncated"] is True
    assert result["truncated_reason"] == "deadline"
    assert result["count"] == 0
    assert any("时间上限" in error for error in result["errors"])

    roots = []
    for idx in range(scanner.MAX_SCAN_ROOTS + 1):
        extra = tmp_path / f"extra_{idx}"
        extra.mkdir()
        roots.append({"path": str(extra), "origin": "custom"})
    monkeypatch.setattr(scanner.time, "monotonic", lambda: 0.0)
    capped = scanner.scan_local(roots=roots, max_seconds=0)
    assert capped["timed_out"] is False
    assert capped["truncated"] is True
    assert capped["truncated_reason"] == "root_limit"
    assert len(capped["roots"]) == scanner.MAX_SCAN_ROOTS
    assert any("根目录数量超过上限" in error for error in capped["errors"])

    # Helpers also stop immediately when handed an expired deadline.
    past = scanner.time.monotonic() - 1.0
    assert scanner._iter_generic(root, "custom", deadline=past) == []
    assert scanner._iter_comfy(root, deadline=past) == []
    assert scanner._dir_total(root, deadline=past) == (0, [])


def test_default_model_roots_respects_overrides_and_missing_dirs(tmp_path: Path, monkeypatch) -> None:
    model_root = tmp_path / "models"
    model_root.mkdir()
    comfy = tmp_path / "ComfyUI"
    (comfy / "models").mkdir(parents=True)
    monkeypatch.setenv("LAH_MODEL_ROOTS", str(model_root))
    monkeypatch.setenv("COMFYUI_MODELS_DIR", str(comfy / "models"))
    roots = scanner.default_model_roots({"model_roots": ["ignored-by-env"], "comfyui_dir": str(comfy)})
    paths = [r["path"] for r in roots]
    assert str(model_root.resolve()) in paths
    assert str((comfy / "models").resolve()) in paths
    origins = {r["path"]: r["origin"] for r in roots}
    assert origins[str(model_root.resolve())] == "env"
    assert str(tmp_path / "does-not-exist") not in paths


def test_auto_discovery_common_layouts_and_env_disable(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("LAH_DISABLE_AUTO_DISCOVERY", raising=False)
    drive = tmp_path / "drive"
    (drive / "llm" / "models").mkdir(parents=True)
    (drive / "AItools" / "models").mkdir(parents=True)
    (drive / "ComfyUI" / "ComfyUI_windows_portable" / "ComfyUI" / "models").mkdir(parents=True)
    monkeypatch.setattr(scanner, "_filesystem_drives", lambda: [drive])
    monkeypatch.setattr(scanner.Path, "home", classmethod(lambda cls: tmp_path / "empty-home"))

    found = {str(p).lower() for p in scanner.discover_model_roots()}
    assert str(drive / "llm" / "models").lower() in found
    assert str(drive / "AItools" / "models").lower() in found
    assert str(drive / "ComfyUI" / "ComfyUI_windows_portable" / "ComfyUI" / "models").lower() in found

    monkeypatch.setattr(scanner, "discover_model_roots", lambda: [drive / "llm" / "models"])
    roots = scanner.default_model_roots({})
    origins = {r["path"]: r["origin"] for r in roots}
    assert origins[str((drive / "llm" / "models").resolve())] == "auto"

    monkeypatch.setenv("LAH_DISABLE_AUTO_DISCOVERY", "1")
    roots = scanner.default_model_roots({})
    assert all(str(drive / "llm" / "models") not in r["path"] for r in roots)


def test_atomic_write_retries_permission_errors_and_scan_cache_logs(tmp_path: Path, monkeypatch, caplog) -> None:
    import logging
    import os

    from local_ai_hub import fsutil

    target = tmp_path / "data.json"
    real_replace = os.replace
    calls = {"count": 0}

    def flaky_replace(src, dst):
        calls["count"] += 1
        if calls["count"] < 3:
            raise PermissionError("antivirus holding file")
        return real_replace(src, dst)

    monkeypatch.setattr(fsutil.os, "replace", flaky_replace)
    monkeypatch.setattr(fsutil.time, "sleep", lambda _: None)
    fsutil.atomic_write_json(target, {"ok": True})
    assert calls["count"] == 3
    assert target.read_text(encoding="utf-8").strip().startswith("{")

    # A persistent write failure is logged as a warning instead of swallowed.
    def fail_write(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(scanner, "atomic_write_text", fail_write)
    with caplog.at_level(logging.WARNING, logger="local_ai_hub.scanner"):
        scanner.save_scan_cache({"items": []}, tmp_path / "scan_cache.json")
    assert any("failed to persist scan cache" in record.getMessage() for record in caplog.records)


def test_ollama_dir_listed_in_model_roots_is_not_deduped_away(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(scanner, "MIN_WEIGHT_BYTES", 1)
    monkeypatch.setattr(scanner, "MIN_GENERIC_GB", 0.0)
    home = tmp_path / "home"
    root = home / ".ollama" / "models"
    manifest = root / "manifests" / "registry.ollama.ai" / "library" / "qwen3.5" / "4b"
    manifest.parent.mkdir(parents=True)
    blob = root / "blobs" / "sha256-abc123"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"x" * 32)
    manifest.write_text(
        json.dumps(
            {"layers": [{"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:abc123", "size": 32}]}
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("LAH_MODEL_ROOTS", raising=False)

    # Same path appears first as an explicit override and later as the default
    # Ollama root; dedupe must keep one entry with the semantic ollama origin.
    roots = scanner.default_model_roots({"model_roots": [str(root)]})
    assert len(roots) == 1
    assert roots[0]["origin"] == "ollama"
    scan = scanner.scan_local(overrides={"model_roots": [str(root)]})
    assert scan["count"] == 1
    assert scan["items"][0]["name"] == "qwen3.5:4b"
    assert scan["roots"][0]["origin"] == "ollama"

    # LAH_MODEL_ROOTS behaves the same.
    monkeypatch.setenv("LAH_MODEL_ROOTS", str(root))
    scan_env = scanner.scan_local()
    assert scan_env["count"] == 1
    assert scan_env["items"][0]["runtime"] == "ollama"
    assert scan_env["roots"][0]["origin"] == "ollama"


def test_round14_comfy_marker_does_not_hide_generic_models(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(scanner, "MIN_WEIGHT_BYTES", 1)
    monkeypatch.setattr(scanner, "MIN_GENERIC_GB", 0.0)
    for marker in ("checkpoints", "diffusion_models", "unet"):
        root = tmp_path / f"root_{marker}"
        comfy_dir = root / marker
        comfy_dir.mkdir(parents=True)
        (comfy_dir / "sd_xl_base_1.0.safetensors").write_bytes(b"placeholder")
        qwen_dir = root / "Qwen3.5-9B"
        qwen_dir.mkdir()
        (qwen_dir / "Qwen3.5-9B-Q4_K_M.gguf").write_bytes(b"placeholder")

        assert scanner.classify_root(root) == "comfyui"
        result = scanner.scan_local(roots=[str(root)])
        assert result["count"] == 2, (marker, result)
        names = {item["name"] for item in result["items"]}
        assert "Qwen3.5-9B" in names
        assert any("sd_xl_base_1.0" in name for name in names)
        assert any(item["kind"] == "comfyui" for item in result["items"])


def test_round14_tilde_model_roots_are_expanded(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    models = home / "my_models"
    models.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("LAH_MODEL_ROOTS", raising=False)
    expected = str(models.resolve())

    override_roots = scanner.default_model_roots({"model_roots": ["~/my_models"]})
    by_path = {root["path"]: root["origin"] for root in override_roots}
    assert by_path.get(expected) == "override"

    monkeypatch.setenv("LAH_MODEL_ROOTS", "~/my_models")
    env_roots = scanner.default_model_roots()
    by_path = {root["path"]: root["origin"] for root in env_roots}
    assert by_path.get(expected) == "env"


def test_round14_ollama_shared_blob_keeps_every_tag(tmp_path: Path, monkeypatch, catalog: ModelCatalog) -> None:
    monkeypatch.setattr(scanner, "MIN_WEIGHT_BYTES", 1)
    monkeypatch.setattr(scanner, "MIN_GENERIC_GB", 0.0)
    root = tmp_path / "ollama"
    blob = root / "blobs" / "sha256-shared"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"x" * 32)
    manifest_dir = root / "manifests" / "registry.ollama.ai" / "library" / "qwen3.5"
    for tag in ("4b", "9b"):
        manifest = manifest_dir / tag
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(
            json.dumps(
                {
                    "layers": [
                        {
                            "mediaType": "application/vnd.ollama.image.model",
                            "digest": "sha256:shared",
                            "size": 32,
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

    result = scanner.scan_local(roots=[str(root)])
    assert result["count"] == 2
    assert {item["name"] for item in result["items"]} == {"qwen3.5:4b", "qwen3.5:9b"}
    matched = scanner.match_catalog(catalog.models(), result)
    assert "qwen3.5-4b" in matched["installed"]
    assert "qwen3.5-9b" in matched["installed"]
