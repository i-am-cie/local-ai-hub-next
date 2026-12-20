"""Regression tests for the unified scan-directory / category taxonomy.

The core scanner (:mod:`local_ai_hub.scanner`) and the lifecycle discovery
service (:mod:`local_ai_hub.lifecycle.services.discovery`) must derive their
directory tables and category classifiers from the shared
:mod:`local_ai_hub.model_dir_catalog` module. These tests pin:

* the two sides expose the same ComfyUI / auto-discovery directory entries;
* a single synthetic file tree yields the same total and per-category counts
  from both scanners (no real disk is touched);
* the default root lists agree on home-derived directories;
* historical scan-summary fields are still present (backwards compatibility).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from local_ai_hub import model_dir_catalog as catalog
from local_ai_hub import scanner
from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.services import discovery as disc_mod

REPO_ROOT = Path(__file__).resolve().parents[1]


class _StubHardware:
    """Minimal hardware detector stand-in for offline discovery scans."""

    def detect(self, refresh: bool = False):  # pragma: no cover - trivial stub
        return None


def _write_placeholder(path: Path, content: bytes = b"x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _build_tree(tmp_path: Path) -> dict[str, Any]:
    """Build a synthetic ComfyUI + generic model + Ollama tree.

    Returns the ComfyUI root, the extra generic roots, and the Ollama root.
    Every weight file is a tiny placeholder; the scanners' size thresholds are
    relaxed in the fixtures so no large file is written to disk.
    """

    comfy = tmp_path / "ComfyUI"
    models = comfy / "models"
    _write_placeholder(models / "checkpoints" / "sdxl-base-1.0.safetensors")
    _write_placeholder(models / "diffusion_models" / "flux1-dev.safetensors")
    _write_placeholder(models / "unet" / "wan2.1-unet.safetensors")
    _write_placeholder(models / "loras" / "style-lora.safetensors")
    _write_placeholder(models / "vae" / "flux-vae.safetensors")
    _write_placeholder(models / "text_encoders" / "clip-enc.safetensors")
    _write_placeholder(models / "clip_vision" / "clip-v.safetensors")
    _write_placeholder(models / "upscale_models" / "RealESRGAN_x4plus.pth")
    _write_placeholder(models / "frame_interpolation" / "rife47.pth")

    generic_roots = [
        tmp_path / "llm" / "models",
        tmp_path / "asr_models",
        tmp_path / "AItools" / "models",
        tmp_path / "hf_models",
    ]
    _write_placeholder(generic_roots[0] / "Qwen4-35B-GGUF" / "model.gguf")
    _write_placeholder(generic_roots[1] / "faster-whisper-medium" / "config.json", b"{}")
    _write_placeholder(generic_roots[1] / "faster-whisper-medium" / "model.bin")
    _write_placeholder(generic_roots[2] / "IndexTTS-2.5" / "gpt.pth")
    _write_placeholder(generic_roots[2] / "IndexTTS-2.5" / "s2mel.pth")
    _write_placeholder(generic_roots[2] / "trellis-2" / "model.safetensors")
    _write_placeholder(generic_roots[2] / "wan2.1-t2v" / "model.safetensors")
    _write_placeholder(generic_roots[3] / "Qwen-Image-2.1-Int8" / "model_index.json", b"{}")
    _write_placeholder(generic_roots[3] / "Qwen-Image-2.1-Int8" / "qwen_image.safetensors")

    ollama = tmp_path / "ollama" / "models"
    manifest = ollama / "manifests" / "registry.ollama.ai" / "library" / "qwen3.5" / "4b"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    blob = ollama / "blobs" / "sha256-abc123"
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"x" * 32)
    manifest.write_text(
        '{"layers": [{"mediaType": "application/vnd.ollama.image.model", '
        '"digest": "sha256:abc123", "size": 32}]}',
        encoding="utf-8",
    )

    return {"comfy": comfy, "generic_roots": generic_roots, "ollama": ollama}


@pytest.fixture
def relaxed_thresholds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Relax every weight-size threshold so placeholders are accepted offline.

    Also neutralises the hard-coded default drive roots so the lifecycle
    discovery never scans the developer workstation's real disk in tests.
    """

    monkeypatch.setattr(scanner, "MIN_WEIGHT_BYTES", 1)
    monkeypatch.setattr(scanner, "MIN_GENERIC_GB", 0.0)
    monkeypatch.setattr(disc_mod, "COMFY_MIN_BYTES", 1)
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])


@pytest.fixture
def container(app_paths: AppPaths) -> AppContainer:
    container = AppContainer(app_paths, hardware=_StubHardware())
    yield container
    container.close()


@pytest.fixture
def app_paths(tmp_path: Path) -> AppPaths:
    paths = AppPaths.resolve(root=REPO_ROOT, data_dir=tmp_path / "data")
    paths.ensure_runtime_dirs()
    return paths


# ------------------------------------------------------------- directory tables
def test_core_and_lifecycle_share_comfyui_directory_table() -> None:
    assert catalog.comfy_subfolders() == scanner.COMFY_SUBDIRS
    assert set(scanner.COMPONENT_DIRS) == set(catalog.component_dirs())
    assert disc_mod.AUX_COMFY_SUBFOLDERS == catalog.COMFY_AUX_SUBFOLDERS
    # Primary folders are scanned per-file by both scanners.
    assert catalog.COMFY_PRIMARY_SUBFOLDERS == ("checkpoints", "diffusion_models", "unet")


def test_core_and_lifecycle_share_auto_discover_layout() -> None:
    assert scanner.AUTO_MODEL_SUBDIRS == catalog.AUTO_MODEL_SUBDIRS
    assert disc_mod.AUTO_MODEL_SUBDIRS == catalog.AUTO_MODEL_SUBDIRS


def test_category_classifiers_agree_on_known_names() -> None:
    known = {
        "sdxl-base-1.0.safetensors": "image",
        "flux1-dev.safetensors": "image",
        "wan2.1-t2v-1.3b.safetensors": "video",
        "seedvr2_7b_int8.safetensors": "upscale",
        "trellis-2-model.safetensors": "3d",
        "faster-whisper-medium": "audio",
        "IndexTTS-2.5": "audio",
        "Qwen4-35B-GGUF": "text",
        "qwen3.5:4b": "text",
    }
    for name, expected in known.items():
        assert scanner.classify_path(name) == expected, name
        assert disc_mod.classify_name(name) == expected, name
    # Unknown names resolve to ``other`` on the core side and ``None`` on the
    # lifecycle side (its historical "skip unknown directories" behaviour).
    assert scanner.classify_path("random-blob.bin") == "other"
    assert disc_mod.classify_name("random-blob.bin") is None


def test_normalize_category_mapping() -> None:
    # Shared categories are identity-mapped between the two scanners.
    for category in ("text", "image", "video", "audio", "upscale", "3d", "component"):
        assert catalog.normalize_category(category, target="core") == category
        assert catalog.normalize_category(category, target="lifecycle") == category
    # Unknown / empty values fall back per side: ``other`` on core, ``text``
    # (legacy lifecycle default) on lifecycle.
    assert catalog.normalize_category(None) == "other"
    assert catalog.normalize_category("", target="lifecycle") == "text"
    assert catalog.normalize_category("weird", target="core") == "other"


# ----------------------------------------------------------------- counts match
EXPECTED_BREAKDOWN = {
    "text": 2,
    "image": 3,
    "video": 2,
    "audio": 2,
    "upscale": 2,
    "3d": 1,
    "component": 4,
}
EXPECTED_TOTAL = sum(EXPECTED_BREAKDOWN.values())


def test_same_tree_yields_identical_counts(
    tmp_path: Path,
    relaxed_thresholds: None,
    container: AppContainer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree = _build_tree(tmp_path)
    # The core scanner treats the ComfyUI ``models`` directory as the root;
    # lifecycle detection returns the ComfyUI wrapper and appends ``/models``.
    comfy_models = tree["comfy"] / "models"
    roots = [str(comfy_models), *map(str, tree["generic_roots"]), str(tree["ollama"])]

    # Lifecycle discovery: point ComfyUI detection at the synthetic root and
    # hand the generic roots in as enabled custom scan roots; no network probe.
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [tree["comfy"]])
    monkeypatch.setenv("OLLAMA_MODELS", str(tree["ollama"]))
    container.settings.update(
        {
            "mode": "complex",
            "features": {"custom_scan_roots": True},
            "scan": {"extra_roots": list(map(str, tree["generic_roots"])), "probe_network": False, "max_depth": 3},
        }
    )

    core_scan = scanner.scan_local(roots=roots)
    lifecycle_summary = container.discovery.scan()

    # Totals agree.
    assert core_scan["count"] == EXPECTED_TOTAL
    assert lifecycle_summary["found"] == EXPECTED_TOTAL
    assert core_scan["count"] == lifecycle_summary["found"]

    # Per-category breakdowns agree (categories absent on one side are 0).
    core_by_category = dict(core_scan["by_category"])
    lifecycle_by_category = dict(lifecycle_summary["by_category"])
    assert core_by_category == lifecycle_by_category
    for category, expected in EXPECTED_BREAKDOWN.items():
        assert core_by_category.get(category, 0) == expected, category
        assert lifecycle_by_category.get(category, 0) == expected, category

    # Shared additive stats block matches the raw breakdown on both sides.
    assert core_scan["asset_stats"]["total"] == EXPECTED_TOTAL
    assert lifecycle_summary["asset_stats"]["total"] == EXPECTED_TOTAL
    assert core_scan["asset_stats"]["by_category"] == core_by_category
    assert lifecycle_summary["asset_stats"]["by_category"] == lifecycle_by_category


# --------------------------------------------------------------------- roots align
def test_default_roots_agree_on_home_directories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    container: AppContainer,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(scanner.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    # Auto-discovery is disabled in the shared offline conftest; keep it so the
    # comparison is limited to the shared home-derived roots.
    monkeypatch.setenv("LAH_DISABLE_AUTO_DISCOVERY", "1")
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])

    # Materialise every shared home root so both listings keep them.
    for rel, _origin, _note in catalog.HOME_MODEL_ROOTS:
        (home / rel).mkdir(parents=True, exist_ok=True)

    core_roots = {Path(r["path"]).resolve() for r in scanner.default_model_roots(auto_discover=False)}
    lifecycle_roots = {Path(r["path"]).resolve() for r in container.discovery.roots() if r["active"]}

    for rel, _origin, _note in catalog.HOME_MODEL_ROOTS:
        expected = (home / rel).resolve()
        assert expected in core_roots, f"core missing home root {rel}"
        assert expected in lifecycle_roots, f"lifecycle missing home root {rel}"


# ------------------------------------------------------------ backwards compat
def test_core_scan_keeps_legacy_fields(relaxed_thresholds: None, tmp_path: Path) -> None:
    tree = _build_tree(tmp_path)
    scan = scanner.scan_local(roots=[str(tree["comfy"] / "models")])
    legacy_keys = {
        "scanned_at",
        "duration_ms",
        "roots",
        "count",
        "truncated",
        "truncated_reason",
        "timed_out",
        "total_size_gb",
        "by_category",
        "items",
        "errors",
    }
    assert legacy_keys <= set(scan)
    for item in scan["items"]:
        for key in ("kind", "name", "path", "category", "runtime", "files"):
            assert key in item


def test_lifecycle_summary_keeps_legacy_fields(
    relaxed_thresholds: None,
    container: AppContainer,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tree = _build_tree(tmp_path)
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [tree["comfy"]])
    container.settings.update(
        {
            "mode": "complex",
            "features": {"custom_scan_roots": True},
            "scan": {"extra_roots": [], "probe_network": False},
        }
    )
    summary = container.discovery.scan()
    legacy_keys = {
        "scanned_at",
        "duration_ms",
        "found",
        "added",
        "updated",
        "removed",
        "by_category",
        "by_runtime",
        "errors",
        "roots",
        "items",
    }
    assert legacy_keys <= set(summary)
