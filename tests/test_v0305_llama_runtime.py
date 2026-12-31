from __future__ import annotations

import hashlib
import json
import stat
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_hub.lifecycle.deploy.context import DeployCancelled, DeployError
from local_ai_hub.lifecycle.services import llama_runtime
from local_ai_hub.lifecycle.services.llama_runtime import RuntimeSpec


def _zip_bytes(path: Path, files: dict[str, bytes]) -> bytes:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return Path(path).read_bytes()


def _container(tmp_path: Path):
    core = tmp_path / "core"
    paths = SimpleNamespace(
        data_dir=core / "lifecycle",
        core_data_dir=core,
        local_overrides_file=core / "local_overrides.json",
        envs_dir=core / "lifecycle" / "environments",
        work_dir=core / "lifecycle" / "work",
        models_dir=core / "lifecycle" / "models",
    )
    paths.envs_dir.mkdir(parents=True, exist_ok=True)
    paths.work_dir.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(paths=paths, core_data_dir=core)


def _custom_spec(tmp_path: Path) -> tuple[Path, RuntimeSpec]:
    archive = tmp_path / "candidate-runtime.zip"
    data = _zip_bytes(
        archive,
        {
            "llama-server.exe": b"fake-server-wrapper-for-extraction",
            "ggml-base.dll": b"dll",
            "LICENSE-LLVM-OpenMP": b"license",
        },
    )
    spec = RuntimeSpec(
        repo="ggml-org/llama.cpp",
        tag="test-custom",
        asset="candidate-runtime.zip",
        url="https://example.invalid/candidate-runtime.zip",
        release_url="https://example.invalid/release",
        sha256=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
    )
    return archive, spec


def test_official_runtime_spec_is_the_independently_verified_pinned_asset() -> None:
    spec = llama_runtime.OFFICIAL_LLAMA_CPU_X64
    assert spec.repo == "ggml-org/llama.cpp"
    assert spec.tag == "b13833"
    assert spec.asset == "llama-b13833-bin-win-cpu-x64.zip"
    assert spec.url == (
        "https://github.com/ggml-org/llama.cpp/releases/download/b13833/llama-b13833-bin-win-cpu-x64.zip"
    )
    assert spec.release_url == "https://github.com/ggml-org/llama.cpp/releases/tag/b13833"
    assert spec.size_bytes == 27_825_834
    assert spec.sha256 == "b86e7b5691e792a8ea4686eb2039edab8cb44b50ae84700313e3fd9f7242becf"


def test_validate_runtime_dir_checks_readable_server_without_executing(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    missing = llama_runtime.validate_runtime_dir(empty)
    assert missing["ok"] is False
    assert missing["code"] == "missing_server"
    assert "llama-server.exe" in missing["message"]

    runtime = tmp_path / "runtime"
    runtime.mkdir()
    server = runtime / "llama-server.exe"
    server.write_bytes(b"MZ")
    valid = llama_runtime.validate_runtime_dir(runtime)
    assert valid["ok"] is True
    assert valid["server"] == str(server.resolve())
    assert "检查通过" in valid["message"]

    not_dir = tmp_path / "file.txt"
    not_dir.write_text("x", encoding="utf-8")
    assert llama_runtime.validate_runtime_dir(not_dir)["ok"] is False


def test_persist_runtime_dir_preserves_other_overrides_and_rejects_bad_json(tmp_path: Path) -> None:
    container = _container(tmp_path)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "llama-server.exe").write_bytes(b"MZ")
    overrides = container.paths.local_overrides_file
    overrides.parent.mkdir(parents=True, exist_ok=True)
    overrides.write_text(json.dumps({"model_roots": ["D:/models"], "comfyui_dir": "D:/comfy"}), encoding="utf-8")

    saved = llama_runtime.persist_runtime_dir(container, runtime)
    assert saved == str(runtime.resolve())
    data = json.loads(overrides.read_text(encoding="utf-8"))
    assert data["llama_cpp_dir"] == str(runtime.resolve())
    assert data["model_roots"] == ["D:/models"]
    assert data["comfyui_dir"] == "D:/comfy"

    status = llama_runtime.resolve_runtime_status(container)
    assert status["available"] is True
    assert Path(status["server"]).name == "llama-server.exe"
    assert status["configured_dir"] == str(runtime.resolve())

    # Invalid folders must never be persisted.
    with pytest.raises(DeployError):
        llama_runtime.persist_runtime_dir(container, tmp_path / "empty")

    # An unreadable/corrupt overrides file must not be silently overwritten.
    overrides.write_text("{bad json", encoding="utf-8")
    with pytest.raises(DeployError, match="拒绝覆盖"):
        llama_runtime.persist_runtime_dir(container, runtime)
    assert overrides.read_text(encoding="utf-8") == "{bad json"


def test_offline_import_verifies_extracts_isolated_and_reuses_existing_target(tmp_path: Path) -> None:
    archive, spec = _custom_spec(tmp_path)
    before = archive.read_bytes()
    container = _container(tmp_path)
    progress: list[tuple[int, str]] = []

    result = llama_runtime.import_offline_runtime_zip(
        container, archive, spec=spec, on_progress=lambda pct, msg: progress.append((pct, msg))
    )
    target = Path(result["dir"])
    assert result["reused"] is False
    assert Path(result["server"]).is_file()
    assert target.parent == container.paths.envs_dir.resolve()
    assert (target / "llama-server.exe").read_bytes().startswith(b"fake-server")
    assert (target / "ggml-base.dll").is_file()
    marker = json.loads((target / ".local-ai-hub-runtime.json").read_text(encoding="utf-8"))
    assert marker["sha256"] == spec.sha256
    assert marker["asset"] == spec.asset
    # The original archive is read-only effectively: identical bytes and untouched.
    assert archive.read_bytes() == before
    assert progress and progress[-1][0] == 100

    again = llama_runtime.import_offline_runtime_zip(container, archive, spec=spec)
    assert again["reused"] is True
    assert Path(again["dir"]) == target
    assert (target / "llama-server.exe").is_file()


def test_offline_import_refuses_unknown_existing_target_without_overwriting(tmp_path: Path) -> None:
    archive, spec = _custom_spec(tmp_path)
    container = _container(tmp_path)
    target = llama_runtime.installed_runtime_dir(container, spec)
    target.mkdir(parents=True)
    sentinel = target / "user-file.txt"
    sentinel.write_text("keep me", encoding="utf-8")
    with pytest.raises(DeployError, match="拒绝覆盖"):
        llama_runtime.import_offline_runtime_zip(container, archive, spec=spec)
    assert sentinel.read_text(encoding="utf-8") == "keep me"
    assert not (target / "llama-server.exe").exists()


def test_offline_import_rejects_wrong_official_digest_and_size(tmp_path: Path) -> None:
    spec = llama_runtime.OFFICIAL_LLAMA_CPU_X64
    container = _container(tmp_path)

    wrong_size = tmp_path / "wrong-size.zip"
    _zip_bytes(wrong_size, {"llama-server.exe": b"MZ"})
    with pytest.raises(DeployError, match="大小不匹配"):
        llama_runtime.import_offline_runtime_zip(container, wrong_size, spec=spec)

    # Same byte size as the official asset, but all zeros -> digest must fail.
    wrong_hash = tmp_path / "wrong-hash.zip"
    with open(wrong_hash, "wb") as fh:
        fh.truncate(spec.size_bytes)
    with pytest.raises(DeployError, match="SHA-256 校验失败"):
        llama_runtime.import_offline_runtime_zip(container, wrong_hash, spec=spec)
    assert not llama_runtime.installed_runtime_dir(container, spec).exists()


def test_offline_extract_rejects_path_traversal_and_symlinks(tmp_path: Path) -> None:
    traversal = tmp_path / "traversal.zip"
    _zip_bytes(traversal, {"../escaped.txt": b"nope", "llama-server.exe": b"MZ"})
    with pytest.raises(DeployError, match="不安全路径"):
        llama_runtime._extract_runtime_zip(traversal, tmp_path / "staging-traversal")
    assert not (tmp_path / "escaped.txt").exists()

    symlink = tmp_path / "symlink.zip"
    with zipfile.ZipFile(symlink, "w") as zf:
        info = zipfile.ZipInfo("link")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "target")
        zf.writestr("llama-server.exe", b"MZ")
    with pytest.raises(DeployError, match="符号链接"):
        llama_runtime._extract_runtime_zip(symlink, tmp_path / "staging-symlink")


def test_offline_import_cancel_cleans_staging_and_never_publishes_target(tmp_path: Path) -> None:
    archive, spec = _custom_spec(tmp_path)
    before = archive.read_bytes()
    container = _container(tmp_path)
    cancel = threading.Event()

    def progress(pct: int, _message: str) -> None:
        if pct >= 40:
            cancel.set()

    with pytest.raises(DeployCancelled):
        llama_runtime.import_offline_runtime_zip(
            container, archive, spec=spec, on_progress=progress, cancel_event=cancel
        )
    assert not llama_runtime.installed_runtime_dir(container, spec).exists()
    assert not list(container.paths.envs_dir.glob(".llama-cpp-*.tmp"))
    # Original zip stays untouched after cancellation.
    assert archive.read_bytes() == before


def test_download_uses_pinned_url_digest_and_supports_retry_and_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive, spec = _custom_spec(tmp_path)
    container = _container(tmp_path)
    calls: list[dict[str, Any]] = []
    attempts = {"count": 0}

    def fake_download(url, destination, **kwargs):
        calls.append({"url": url, "destination": Path(destination), **kwargs})
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise DeployError("网络暂时不可用")
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        Path(destination).write_bytes(archive.read_bytes())
        if kwargs.get("on_progress"):
            kwargs["on_progress"](50, "下载中")
            kwargs["on_progress"](100, "下载完成")

    monkeypatch.setattr(llama_runtime, "streaming_download", fake_download)
    progress: list[tuple[int, str]] = []
    with pytest.raises(DeployError, match="网络暂时不可用"):
        llama_runtime.download_official_runtime(
            container,
            spec=spec,
            on_progress=lambda pct, msg: progress.append((pct, msg)),
        )
    assert calls[0]["url"] == spec.url
    assert calls[0]["expected_sha256"] == spec.sha256
    assert calls[0]["destination"] == container.paths.work_dir / "llama-runtime-downloads" / spec.asset
    assert Path(calls[0]["destination"]).parent.is_dir()
    assert not llama_runtime.installed_runtime_dir(container, spec).exists()

    # Retry with the same fixed spec succeeds and re-verifies/extracts.
    result = llama_runtime.download_official_runtime(
        container,
        spec=spec,
        on_progress=lambda pct, msg: progress.append((pct, msg)),
    )
    assert result["reused"] is False
    assert Path(result["server"]).is_file()
    assert len(calls) == 2
    # Idempotent reuse does not download again.
    reused = llama_runtime.download_official_runtime(container, spec=spec)
    assert reused["reused"] is True
    assert len(calls) == 2
    assert progress[-1][0] == 100
