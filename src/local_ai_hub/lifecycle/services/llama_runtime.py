"""Simple-mode llama.cpp runtime selection and isolated preparation helpers.

This module owns only the local, user-consented runtime preparation used by the
simple-mode GGUF flow:

* validate and persist an existing llama.cpp folder (no environment variables
  and no PATH changes are required);
* prepare the pinned upstream Windows x64 CPU portable runtime after an explicit
  user confirmation, reusing the trusted streaming downloader/hash verifier;
* import an offline zip only when its SHA-256 and size match the same pinned
  upstream asset, extracting inside the isolated application data directory.

The official runtime zip is never executed during preparation.  The source
archive is treated as read-only and the target directory is never overwritten
when it already exists.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import sys
import threading
import time
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from local_ai_hub.fsutil import atomic_write_json
from local_ai_hub.lifecycle.deploy.adapters.llamacpp import LlamaCppAdapter
from local_ai_hub.lifecycle.deploy.context import DeployCancelled, DeployError
from local_ai_hub.lifecycle.deploy.runner import streaming_download


#: Pinned upstream release independently verified from the GitHub Releases API
#: (ggml-org/llama.cpp tag b13833, published 2026-12-30).  The digest and size
#: are the authority for both downloading and offline import; a different file
#: must never be accepted.
@dataclass(frozen=True)
class RuntimeSpec:
    repo: str
    tag: str
    asset: str
    url: str
    release_url: str
    sha256: str
    size_bytes: int

    @property
    def display_size(self) -> str:
        return f"{self.size_bytes / 1024**2:.1f} MB"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self) | {"display_size": self.display_size}


OFFICIAL_LLAMA_CPU_X64 = RuntimeSpec(
    repo="ggml-org/llama.cpp",
    tag="b13833",
    asset="llama-b13833-bin-win-cpu-x64.zip",
    url=(
        "https://github.com/ggml-org/llama.cpp/releases/download/"
        "b13833/llama-b13833-bin-win-cpu-x64.zip"
    ),
    release_url="https://github.com/ggml-org/llama.cpp/releases/tag/b13833",
    sha256="b86e7b5691e792a8ea4686eb2039edab8cb44b50ae84700313e3fd9f7242becf",
    size_bytes=27_825_834,
)

_SERVER_BASENAMES = ("llama-server.exe", "llama-server")
_MARKER_NAME = ".local-ai-hub-runtime.json"
_MAX_ZIP_ENTRIES = 2000
_MAX_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
_PROGRESS_STEP_CHUNK = 1024 * 1024


def supported_windows_cpu_x64() -> bool:
    machine = platform.machine().lower().replace("-", "_")
    return sys.platform == "win32" and machine in {"amd64", "x86_64"}


def sha256_file_with_cancel(
    path: Path,
    *,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int], None] | None = None,
) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    total = path.stat().st_size
    last_pct = -1
    with open(path, "rb") as fh:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise DeployCancelled("已取消校验运行时包")
            block = fh.read(_PROGRESS_STEP_CHUNK)
            if not block:
                break
            digest.update(block)
            size += len(block)
            if on_progress is not None and total > 0:
                pct = min(30, int(size * 30 / total))
                if pct != last_pct:
                    last_pct = pct
                    on_progress(pct)
    return digest.hexdigest(), size


def validate_runtime_dir(directory: str | Path | None) -> dict[str, Any]:
    """Inspect a user-selected folder without running anything.

    Returns a structured result so the UI can show the exact check outcome and
    the caller can decline persistence when ``ok`` is false.
    """

    raw = str(directory or "").strip()
    result: dict[str, Any] = {
        "ok": False,
        "dir": raw,
        "server": None,
        "message": "",
        "code": "empty",
    }
    if not raw:
        result["message"] = "请先选择包含 llama.cpp 的文件夹。"
        return result
    try:
        base = Path(raw).expanduser().resolve()
    except OSError as exc:
        result["message"] = f"文件夹路径无法解析：{raw}（{exc}）"
        result["code"] = "invalid_path"
        return result
    result["dir"] = str(base)
    try:
        is_dir = base.is_dir()
    except OSError as exc:
        result["message"] = f"无法读取文件夹：{base}（{exc}）"
        result["code"] = "unreadable"
        return result
    if not is_dir:
        result["message"] = f"所选路径不是文件夹：{base}"
        result["code"] = "not_directory"
        return result
    for name in _SERVER_BASENAMES:
        candidate = base / name
        try:
            if not candidate.is_file():
                continue
            # Readability check only; never execute the binary here.
            with open(candidate, "rb") as fh:
                fh.read(2)
            result.update(
                {
                    "ok": True,
                    "server": str(candidate.resolve()),
                    "code": "ok",
                    "message": f"检查通过：找到 {name}（{candidate.resolve()}）",
                }
            )
            return result
        except PermissionError as exc:
            result["message"] = f"能找到 {name}，但当前用户没有读取权限：{candidate}（{exc}）"
            result["code"] = "permission"
            return result
        except OSError as exc:
            result["message"] = f"检查 {candidate} 时失败：{exc}"
            result["code"] = "unreadable"
            return result
    result["message"] = f"该文件夹里没有找到 llama-server.exe（或 llama-server）：{base}"
    result["code"] = "missing_server"
    return result


def _overrides_file(container: Any) -> Path | None:
    paths = getattr(container, "paths", None)
    if paths is None:
        core = getattr(container, "core_data_dir", None)
        return Path(core) / "local_overrides.json" if core else None
    raw = getattr(paths, "local_overrides_file", None)
    if raw is not None:
        return Path(raw)
    core = getattr(container, "core_data_dir", None)
    if core:
        return Path(core) / "local_overrides.json"
    data_dir = getattr(paths, "data_dir", None)
    if data_dir is None:
        return None
    data = Path(data_dir)
    if data.name == "lifecycle":
        return data.parent / "local_overrides.json"
    return data / "local_overrides.json"


def persist_runtime_dir(container: Any, directory: str | Path) -> str:
    """Persist the validated llama.cpp directory for this and future launches.

    Prefers the core service API when the lifecycle container is bridged to
    ``HubService``; otherwise writes the core ``local_overrides.json``
    atomically while preserving unrelated keys.  Invalid configuration is never
    overwritten silently.
    """

    validation = validate_runtime_dir(directory)
    if not validation.get("ok"):
        raise DeployError(str(validation.get("message") or "llama.cpp 文件夹不可用"))
    normalized = str(validation["dir"])
    hub = getattr(container, "hub", None)
    update = getattr(hub, "update_roots_config", None)
    if callable(update):
        update(llama_cpp_dir=normalized, rescan=False)
        return normalized
    target = _overrides_file(container)
    if target is None:
        raise DeployError("当前数据目录不可用，无法保存 llama.cpp 文件夹。")
    data: dict[str, Any] = {}
    if target.exists():
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise DeployError(f"配置文件无法读取，已拒绝覆盖：{target}（{exc}）") from exc
        if not isinstance(raw, dict):
            raise DeployError(f"配置文件格式不正确，已拒绝覆盖：{target}")
        data = raw
    data["llama_cpp_dir"] = normalized
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(target, data)
    return normalized


def installed_runtime_dir(container: Any, spec: RuntimeSpec = OFFICIAL_LLAMA_CPU_X64) -> Path:
    paths = getattr(container, "paths", None)
    if paths is None or getattr(paths, "envs_dir", None) is None:
        raise DeployError("当前数据目录不可用，无法准备隔离运行时目录。")
    envs_dir = Path(paths.envs_dir).resolve()
    return envs_dir / f"llama-cpp-{spec.tag}-win-cpu-x64"


def _marker_path(directory: Path) -> Path:
    return directory / _MARKER_NAME


def _is_installed_runtime(directory: Path, spec: RuntimeSpec) -> bool:
    try:
        if not directory.is_dir():
            return False
        marker = json.loads(_marker_path(directory).read_text(encoding="utf-8"))
        if not isinstance(marker, dict):
            return False
        if (
            marker.get("asset") != spec.asset
            or marker.get("sha256") != spec.sha256
            or int(marker.get("size_bytes") or 0) != spec.size_bytes
        ):
            return False
        server = directory / "llama-server.exe"
        return server.is_file() and server.stat().st_size > 0
    except (OSError, ValueError, json.JSONDecodeError, UnicodeDecodeError):
        return False


def resolve_runtime_status(container: Any, spec: RuntimeSpec = OFFICIAL_LLAMA_CPU_X64) -> dict[str, Any]:
    """Return the current usable llama.cpp runtime without mutating state."""

    paths = getattr(container, "paths", None)
    settings: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        settings = dict(container.settings.get())
    server: Path | None = None
    if paths is not None:
        try:
            server = LlamaCppAdapter._resolve_server_exe(settings, {}, {}, paths)
        except Exception:  # noqa: BLE001 - detection must never break page rendering
            server = None
    configured_dir = ""
    try:
        configured_dir = str(LlamaCppAdapter._overrides_llama_dir(paths) or "")
    except Exception:  # noqa: BLE001
        configured_dir = ""
    if not configured_dir:
        try:
            configured_dir = str(
                settings.get("llama_cpp_dir") or (settings.get("deploy") or {}).get("llama_cpp_dir") or ""
            )
        except Exception:  # noqa: BLE001
            configured_dir = ""
    official = None
    with contextlib.suppress(Exception):
        official = installed_runtime_dir(container, spec)
    return {
        "available": server is not None,
        "server": str(server) if server is not None else None,
        "dir": str(server.parent) if server is not None else "",
        "configured_dir": configured_dir,
        "official_dir": str(official) if official is not None else "",
        "official_installed": bool(official is not None and _is_installed_runtime(official, spec)),
        "spec": spec.as_dict(),
    }


def _extract_runtime_zip(
    archive: Path,
    staging: Path,
    *,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, str], None] | None = None,
) -> None:
    staging_root = staging.resolve()
    staging_root.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(archive) as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_ZIP_ENTRIES:
                raise DeployError(f"离线包条目过多（{len(infos)}），已拒绝导入。")
            total_bytes = sum(max(0, int(info.file_size)) for info in infos)
            if total_bytes > _MAX_UNCOMPRESSED_BYTES:
                raise DeployError(f"离线包解压后过大（{total_bytes / 1024**2:.1f} MB），已拒绝导入。")
            for index, info in enumerate(infos):
                if cancel_event is not None and cancel_event.is_set():
                    raise DeployCancelled("已取消导入运行时包")
                raw_name = str(info.filename or "").replace("\\", "/")
                if not raw_name or raw_name.startswith("/") or re.match(r"^[A-Za-z]:", raw_name):
                    raise DeployError(f"离线包包含不安全路径：{info.filename}")
                posix = PurePosixPath(raw_name)
                if any(part in {"", ".."} for part in posix.parts):
                    if raw_name.rstrip("/") == ".":
                        continue
                    raise DeployError(f"离线包包含不安全路径：{info.filename}")
                mode = (int(info.external_attr) >> 16) & 0o170000
                if stat.S_ISLNK(mode):
                    raise DeployError(f"离线包包含符号链接，已拒绝导入：{info.filename}")
                destination = (staging_root / Path(*posix.parts)).resolve()
                if destination != staging_root and staging_root not in destination.parents:
                    raise DeployError(f"离线包路径越出目标目录：{info.filename}")
                if info.is_dir():
                    destination.mkdir(parents=True, exist_ok=True)
                else:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as source, open(destination, "wb") as target:
                        while True:
                            if cancel_event is not None and cancel_event.is_set():
                                raise DeployCancelled("已取消导入运行时包")
                            chunk = source.read(1024 * 256)
                            if not chunk:
                                break
                            target.write(chunk)
                if on_progress is not None:
                    pct = 40 + int((index + 1) * 55 / max(1, len(infos)))
                    on_progress(min(95, pct), f"解压运行时文件 {index + 1}/{len(infos)}")
    except zipfile.BadZipFile as exc:
        raise DeployError(f"离线包不是有效的 ZIP 文件：{archive}（{exc}）") from exc


def _install_from_verified_zip(
    container: Any,
    archive: Path,
    spec: RuntimeSpec,
    *,
    on_progress: Callable[[int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    target = installed_runtime_dir(container, spec)
    if target.exists():
        if _is_installed_runtime(target, spec):
            return {
                "reused": True,
                "dir": str(target),
                "server": str(target / "llama-server.exe"),
                "spec": spec.as_dict(),
                "message": "已找到本程序准备好且校验一致的官方 CPU 便携运行时，直接复用。",
            }
        raise DeployError(
            f"目标目录已存在但不是本程序准备的完整官方运行时，已拒绝覆盖：{target}。"
            "请手动选择已有 llama.cpp 文件夹，避免覆盖未知目录。"
        )
    envs_dir = target.parent
    envs_dir.mkdir(parents=True, exist_ok=True)
    staging = envs_dir / f".llama-cpp-{spec.tag}-{uuid.uuid4().hex[:8]}.tmp"
    try:
        if on_progress is not None:
            on_progress(35, "正在校验离线包摘要…")
        _extract_runtime_zip(archive, staging, cancel_event=cancel_event, on_progress=on_progress)
        if cancel_event is not None and cancel_event.is_set():
            raise DeployCancelled("已取消准备运行时")
        server = staging / "llama-server.exe"
        if not server.is_file() or server.stat().st_size <= 0:
            raise DeployError("离线包校验通过，但解压后未找到 llama-server.exe，已拒绝安装。")
        marker = {
            "managed_by": "Local AI Hub simple runtime preparation",
            "repo": spec.repo,
            "tag": spec.tag,
            "asset": spec.asset,
            "url": spec.url,
            "sha256": spec.sha256,
            "size_bytes": spec.size_bytes,
            "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        _marker_path(staging).write_text(json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8")
        if target.exists():
            raise DeployError(f"目标目录在准备期间被占用，已拒绝覆盖：{target}")
        os.replace(staging, target)
        if on_progress is not None:
            on_progress(100, "官方 CPU 便携运行时已准备好")
        return {
            "reused": False,
            "dir": str(target),
            "server": str(target / "llama-server.exe"),
            "spec": spec.as_dict(),
            "message": "官方 CPU 便携运行时已校验并解压到隔离目录。",
        }
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def _verify_archive(
    archive: Path,
    spec: RuntimeSpec,
    *,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int], None] | None = None,
) -> None:
    try:
        size = archive.stat().st_size
    except OSError as exc:
        raise DeployError(f"无法读取运行时包：{archive}（{exc}）") from exc
    if size != spec.size_bytes:
        raise DeployError(
            f"离线包大小不匹配：期望 {spec.size_bytes} 字节（{spec.display_size}），实际 {size} 字节；已拒绝导入。"
        )
    actual, _ = sha256_file_with_cancel(archive, cancel_event=cancel_event, on_progress=on_progress)
    expected = spec.sha256.lower()
    if actual.lower() != expected:
        raise DeployError(
            f"SHA-256 校验失败：期望 {expected[:12]}…，实际 {actual[:12]}…；已拒绝导入且不会执行该文件。"
        )


def import_offline_runtime_zip(
    container: Any,
    zip_path: str | Path,
    *,
    spec: RuntimeSpec = OFFICIAL_LLAMA_CPU_X64,
    on_progress: Callable[[int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Verify an offline runtime zip against the pinned digest and install it."""

    archive = Path(str(zip_path or "").strip()).expanduser()
    try:
        archive = archive.resolve()
    except OSError as exc:
        raise DeployError(f"离线包路径无法解析：{zip_path}（{exc}）") from exc
    if not archive.is_file():
        raise DeployError(f"所选离线包不存在：{archive}")
    if on_progress is not None:
        on_progress(0, "正在读取离线包…")

    def hash_progress(pct: int) -> None:
        if on_progress is not None:
            on_progress(min(30, pct), f"正在校验离线包 SHA-256（{min(100, int(pct * 100 / 30))}%）")

    _verify_archive(archive, spec, cancel_event=cancel_event, on_progress=hash_progress)
    if cancel_event is not None and cancel_event.is_set():
        raise DeployCancelled("已取消导入运行时包")
    return _install_from_verified_zip(
        container,
        archive,
        spec,
        on_progress=on_progress,
        cancel_event=cancel_event,
    )


def download_official_runtime(
    container: Any,
    *,
    spec: RuntimeSpec = OFFICIAL_LLAMA_CPU_X64,
    on_progress: Callable[[int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Download, verify and install the pinned official CPU runtime.

    Callers must obtain explicit user consent before invoking this function.
    """

    if not supported_windows_cpu_x64():
        raise DeployError(
            "当前系统不是 Windows x64，无法自动准备官方 CPU 便携运行时；"
            "请选择已安装的 llama.cpp 文件夹，或导入与官方摘要一致的离线包。"
        )
    target = installed_runtime_dir(container, spec)
    if target.exists():
        if _is_installed_runtime(target, spec):
            return {
                "reused": True,
                "dir": str(target),
                "server": str(target / "llama-server.exe"),
                "spec": spec.as_dict(),
                "message": "官方 CPU 便携运行时已存在且校验一致，直接复用。",
            }
        raise DeployError(
            f"目标目录已存在但不是本程序准备的完整官方运行时，已拒绝覆盖：{target}。"
            "请手动选择已有 llama.cpp 文件夹，避免覆盖未知目录。"
        )
    paths = getattr(container, "paths", None)
    if paths is None or getattr(paths, "work_dir", None) is None:
        raise DeployError("当前数据目录不可用，无法准备隔离运行时目录。")
    download_dir = Path(paths.work_dir) / "llama-runtime-downloads"
    download_dir.mkdir(parents=True, exist_ok=True)
    archive = download_dir / spec.asset
    streaming_download(
        spec.url,
        archive,
        on_progress=on_progress,
        cancel_event=cancel_event,
        timeout=timeout,
        expected_sha256=spec.sha256,
        max_retries=3,
        log=None,
    )
    if cancel_event is not None and cancel_event.is_set():
        raise DeployCancelled("已取消准备运行时")
    try:
        size = archive.stat().st_size
    except OSError as exc:
        raise DeployError(f"下载完成后无法读取运行时包：{archive}（{exc}）") from exc
    if size != spec.size_bytes:
        raise DeployError(
            f"下载文件大小不匹配：期望 {spec.size_bytes} 字节，实际 {size} 字节；已拒绝安装。"
        )
    if on_progress is not None:
        on_progress(0, "下载完成，正在校验并解压官方运行时…")
    _verify_archive(archive, spec, cancel_event=cancel_event)

    def reinstall_progress(pct: int, message: str) -> None:
        if on_progress is not None:
            mapped = 100 if int(pct) >= 100 else min(99, 35 + int(int(pct) * 64 / 100))
            on_progress(mapped, message)

    return _install_from_verified_zip(
        container,
        archive,
        spec,
        on_progress=reinstall_progress,
        cancel_event=cancel_event,
    )


__all__ = [
    "OFFICIAL_LLAMA_CPU_X64",
    "RuntimeSpec",
    "download_official_runtime",
    "import_offline_runtime_zip",
    "installed_runtime_dir",
    "persist_runtime_dir",
    "resolve_runtime_status",
    "supported_windows_cpu_x64",
    "validate_runtime_dir",
]
