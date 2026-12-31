"""Discovery tests for loose GGUF scanning: root-direct files, per-file records,
projector/shard filtering, and dedup by resolved real path.

Offline only: no network probes, no real llama-server.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.services import discovery as disc_mod

from .test_deploy_engine import StubHardwareDetector


@pytest.fixture
def container(app_paths: Path) -> AppContainer:
    c = AppContainer(app_paths, hardware=StubHardwareDetector())
    yield c
    c.close()


def _write(path: Path, size: int = 12_000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"GGUF" + b"\x00" * (size - 4))
    return path


def _enable_custom_root(container: AppContainer, root: Path) -> None:
    container.settings.update({"mode": "complex", "features": {"custom_scan_roots": True}})
    container.settings.update({"scan": {"extra_roots": [str(root)], "probe_network": False}})


def _gguf_records(container: AppContainer) -> dict[str, dict]:
    return {
        m["uid"]: m
        for m in container.store.list_models(source="discovered")
        if m["runtime"] == "gguf"
    }


def test_root_direct_single_gguf_is_collected(container: AppContainer, tmp_path: Path) -> None:
    root = tmp_path / "models"
    root.mkdir()
    _write(root / "qwen-0.5b.gguf")
    _enable_custom_root(container, root)

    summary = container.discovery.scan()
    assert summary["errors"] == []
    records = _gguf_records(container)
    assert len(records) == 1
    rec = next(iter(records.values()))
    assert rec["name"] == "qwen-0.5b"
    assert rec["runtime_model"] == "qwen-0.5b.gguf"
    assert rec["install_path"] == str(root / "qwen-0.5b.gguf")
    assert rec["metadata"]["gguf_path"] == str(root / "qwen-0.5b.gguf")
    assert rec["metadata"]["files"] == ["qwen-0.5b.gguf"]


def test_multiple_ggufs_in_root_are_separate_records(
    container: AppContainer, tmp_path: Path
) -> None:
    root = tmp_path / "models"
    root.mkdir()
    _write(root / "model-a.gguf")
    _write(root / "model-b.gguf")
    _enable_custom_root(container, root)

    container.discovery.scan()
    records = _gguf_records(container)
    names = {m["name"] for m in records.values()}
    assert names == {"model-a", "model-b"}
    by_path = {m["install_path"]: m for m in records.values()}
    assert by_path[str(root / "model-a.gguf")]["runtime_model"] == "model-a.gguf"
    assert by_path[str(root / "model-b.gguf")]["runtime_model"] == "model-b.gguf"
    # 独立记录、独立 uid。
    assert len({m["uid"] for m in records.values()}) == 2


def test_root_and_subdir_ggufs_coexist(container: AppContainer, tmp_path: Path) -> None:
    root = tmp_path / "models"
    sub = root / "other"
    sub.mkdir(parents=True)
    _write(root / "root-model.gguf")
    _write(sub / "sub-model.gguf")
    _enable_custom_root(container, root)

    container.discovery.scan()
    records = _gguf_records(container)
    names = {m["name"] for m in records.values()}
    assert names == {"root-model", "sub-model"}


def test_projector_and_shard_files_are_skipped(
    container: AppContainer, tmp_path: Path
) -> None:
    root = tmp_path / "models"
    root.mkdir()
    _write(root / "main-model.gguf")
    _write(root / "qwen-mmproj.gguf")
    _write(root / "clip-vision-projector.gguf")
    _write(root / "model-00001-of-00002.gguf")
    _write(root / "model-00002-of-00002.gguf")
    _write(root / "chunk.gguf.part")
    _enable_custom_root(container, root)

    container.discovery.scan()
    records = _gguf_records(container)
    names = {m["name"] for m in records.values()}
    assert names == {"main-model"}


def test_duplicate_real_path_is_deduplicated(
    container: AppContainer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Models"
    root.mkdir()
    _write(root / "once.gguf")
    # 同一目录以不同大小写 / 尾随形式重复登记为扫描根。
    other = str(root).replace("Models", "models")
    container.settings.update({"mode": "complex", "features": {"custom_scan_roots": True}})
    container.settings.update(
        {"scan": {"extra_roots": [str(root), other], "probe_network": False}}
    )
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])

    container.discovery.scan()
    records = _gguf_records(container)
    assert len(records) == 1
    assert next(iter(records.values()))["name"] == "once"


def test_scan_feature_flag_disables_custom_root(
    container: AppContainer, tmp_path: Path
) -> None:
    root = tmp_path / "hidden"
    root.mkdir()
    _write(root / "hidden.gguf")
    # 未开 custom_scan_roots 开关：自定义根不被扫描。
    container.settings.update({"scan": {"extra_roots": [str(root)], "probe_network": False}})
    container.discovery.scan()
    assert _gguf_records(container) == {}
