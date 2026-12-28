"""C++17 原生扩展（v0.26.3）回归测试。

固定合同（与并行实现子代理约定）：

* ``local_ai_hub.native`` 为分发器，导出
  ``backend()`` / ``available()`` / ``sha256_file(path)`` /
  ``sha256_files(paths, threads=0)`` /
  ``verify_manifest_files(root, raw_rels, expected_hashes, threads=0)``。
* ``local_ai_hub.native_core`` 为纯 Python 参考实现；
  ``local_ai_hub._native_core`` 为原生扩展（.pyd）。
* 环境变量 ``LAH_NATIVE_CORE``：``python``/``0``/``off`` 强制纯 Python 回退；
  ``native`` 强制原生（不可用抛 ``ImportError``）；未设置时自动选择。

测试全部基于 ``tmp_path`` 合成数据，不依赖本机 dist、用户目录或联网；
``native`` 后端在 ``_native_core`` 不可导入时自动 skip。

说明：在分发器/参考实现落地前，本文件通过一个薄适配器把合同映射到现有
``local_ai_hub.security.integrity`` 纯 Python 参考实现，以先行锁定语义；
``local_ai_hub.native`` 落地后，测试将直接走真实分发器。
"""

from __future__ import annotations

import hashlib
import importlib
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.security import ed25519
from local_ai_hub.security import integrity as _integrity

# 2 MiB + 512 字节：跨越默认 1 MiB 分块边界，覆盖多块读取。
_BIG_BLOB = bytes((i % 251) for i in range(2 * 1024 * 1024 + 512))


# ---------------------------------------------------------------------------
# 临时适配器：落地前把原生合同映射到现有 integrity 纯 Python 参考实现
# ---------------------------------------------------------------------------


class _PyReferenceAdapter:
    """把原生扩展合同暴露到现有 ``security.integrity`` 之上的薄适配器。"""

    def backend(self) -> str:
        return "python"

    def available(self) -> bool:
        return True

    def sha256_file(self, path: str | Path) -> str:
        return _integrity.sha256_file(Path(path))

    def sha256_files(self, paths: Sequence[str | Path | None], threads: int = 0) -> list[str | None]:
        del threads  # 参考实现单线程；线程数仅用于合同兼容
        out: list[str | None] = []
        for raw in paths:
            if raw is None:
                out.append(None)
                continue
            target = Path(raw)
            if not target.is_file():
                out.append(None)
                continue
            try:
                out.append(_integrity.sha256_file(target))
            except OSError:
                out.append(None)
        return out

    def verify_manifest_files(
        self,
        root: str | Path,
        raw_rels: Sequence[str],
        expected_hashes: Sequence[str],
        threads: int = 0,
    ) -> list[str]:
        del threads
        manifest = {"files": dict(zip(raw_rels, expected_hashes, strict=False))}
        return _integrity.verify_manifest_files(manifest, Path(root))


def _load_dispatcher(backend: str) -> Any | None:
    """按环境变量强制加载分发器；未落地时返回 ``None``。"""

    os.environ["LAH_NATIVE_CORE"] = backend
    try:
        native = importlib.import_module("local_ai_hub.native")
    except ImportError:
        return None
    importlib.reload(native)
    return native


def _native_extension_importable() -> bool:
    try:
        importlib.import_module("local_ai_hub._native_core")
        return True
    except ImportError:
        return False


@pytest.fixture(params=["python", "native"])
def core(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Any:
    """返回暴露原生合同的后端；``native`` 不可用时 skip。"""

    backend = request.param
    monkeypatch.setenv("LAH_NATIVE_CORE", backend)
    dispatcher = _load_dispatcher(backend)
    if dispatcher is None:
        if backend == "native":
            pytest.skip("_native_core 原生扩展不可导入")
        return _PyReferenceAdapter()
    try:
        active = dispatcher.backend()
    except ImportError:
        pytest.skip("native 后端被强制启用但 _native_core 不可导入")
    if backend == "native" and active != "native":
        pytest.skip("native 后端不可用，自动回退到纯 Python")
    return dispatcher


# ---------------------------------------------------------------------------
# 合成数据辅助
# ---------------------------------------------------------------------------


def _write_bundle(root: Path, files: dict[str, bytes]) -> dict[str, str]:
    """写入合成文件，返回 ``{相对路径: 小写十六进制 SHA-256}``。"""

    hashes: dict[str, str] = {}
    for rel, data in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        hashes[rel] = hashlib.sha256(data).hexdigest()
    return hashes


def _split(hashes: dict[str, str]) -> tuple[list[str], list[str]]:
    return list(hashes.keys()), [hashes[key] for key in hashes]


# ---------------------------------------------------------------------------
# sha256_file / sha256_files 与 hashlib 一致性
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rel,data",
    [
        ("empty.bin", b""),
        ("one.bin", b"alpha-content"),
        ("big.bin", _BIG_BLOB),
        ("目录 内/数据 文件.bin", "中文与空格路径内容".encode()),
        ("файл.txt", b"cyrillic-name"),
    ],
    ids=["empty", "one", "big-blob", "unicode-path", "cyrillic-name"],
)
def test_sha256_file_matches_hashlib(core: Any, tmp_path: Path, rel: str, data: bytes) -> None:
    target = tmp_path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)

    assert core.sha256_file(target) == hashlib.sha256(data).hexdigest()
    # 字符串路径也应被接受。
    assert core.sha256_file(str(target)) == hashlib.sha256(data).hexdigest()


def test_sha256_file_unreadable_raises_oserror(core: Any, tmp_path: Path) -> None:
    with pytest.raises(OSError):
        core.sha256_file(tmp_path / "does-not-exist.bin")


def test_sha256_files_order_preserved_and_missing_is_none(core: Any, tmp_path: Path) -> None:
    hashes = _write_bundle(tmp_path, {"a.bin": b"aaa", "b.bin": b"bbb", "c.bin": b"ccc"})
    rels = ["a.bin", "b.bin", "missing.bin", "c.bin"]
    paths = [tmp_path / rel for rel in rels]

    for threads in (0, 1, 4):
        got = core.sha256_files(paths, threads=threads)
        assert got == [hashes["a.bin"], hashes["b.bin"], None, hashes["c.bin"]]


def test_sha256_files_empty_input(core: Any) -> None:
    assert core.sha256_files([]) == []
    assert core.sha256_files([], threads=4) == []


def test_sha256_files_directory_is_none(core: Any, tmp_path: Path) -> None:
    (tmp_path / "subdir").mkdir()
    got = core.sha256_files([tmp_path / "subdir", tmp_path / "absent.bin"])
    assert got == [None, None]


# ---------------------------------------------------------------------------
# verify_manifest_files 标签规则
# ---------------------------------------------------------------------------


def test_verify_good_files_pass(core: Any, tmp_path: Path) -> None:
    hashes = _write_bundle(tmp_path, {"x.bin": b"x-content", "y/sub.bin": b"sub"})
    raws, expected = _split(hashes)
    assert core.verify_manifest_files(tmp_path, raws, expected) == []


def test_verify_modified_flagged(core: Any, tmp_path: Path) -> None:
    hashes = _write_bundle(tmp_path, {"x.bin": b"x-content"})
    (tmp_path / "x.bin").write_bytes(b"tampered-content")
    raws, expected = _split(hashes)
    assert core.verify_manifest_files(tmp_path, raws, expected) == ["x.bin:modified"]


def test_verify_missing_file_flagged(core: Any, tmp_path: Path) -> None:
    hashes = _write_bundle(tmp_path, {"x.bin": b"x", "gone.bin": b"gone"})
    (tmp_path / "gone.bin").unlink()
    raws, expected = _split(hashes)
    assert "gone.bin:missing" in core.verify_manifest_files(tmp_path, raws, expected)


def test_verify_directory_masquerading_as_file_is_missing(core: Any, tmp_path: Path) -> None:
    (tmp_path / "dirfile").mkdir()
    raws = ["dirfile"]
    expected = [hashlib.sha256(b"").hexdigest()]
    assert core.verify_manifest_files(tmp_path, raws, expected) == ["dirfile:missing"]


@pytest.mark.parametrize(
    "bad",
    [
        "../a",
        "a/../../b",
        "/abs",
        "C:/x",
        "a/../b",
        "",
        "..\\a",
        "a/..\\b",
    ],
)
def test_verify_invalid_path_keeps_raw_label(core: Any, tmp_path: Path, bad: str) -> None:
    raws = [bad]
    expected = [hashlib.sha256(b"").hexdigest()]
    got = core.verify_manifest_files(tmp_path, raws, expected)
    assert got == [f"{bad}:invalid_path"]


def test_verify_backslash_and_duplicate_slash_normalize(core: Any, tmp_path: Path) -> None:
    hashes = _write_bundle(tmp_path, {"dir/file.bin": b"ok"})
    # 反斜杠与重复斜杠归一化后为合法相对路径，应通过校验。
    for raw in (r"dir\file.bin", "dir//file.bin"):
        got = core.verify_manifest_files(tmp_path, [raw], [hashes["dir/file.bin"]])
        assert got == []


def test_verify_hash_case_and_whitespace_insensitive(core: Any, tmp_path: Path) -> None:
    hashes = _write_bundle(tmp_path, {"x.bin": b"x"})
    upper = hashes["x.bin"].upper()
    expected = [f"  {upper}  "]
    assert core.verify_manifest_files(tmp_path, ["x.bin"], expected) == []


def test_verify_mixed_errors_order_matches_reference(core: Any, tmp_path: Path) -> None:
    hashes = _write_bundle(tmp_path, {"ok.bin": b"ok", "mod.bin": b"orig"})
    (tmp_path / "mod.bin").write_bytes(b"changed")
    (tmp_path / "dirfile").mkdir()

    raws = ["ok.bin", "mod.bin", "gone.bin", "dirfile", "../escape.bin"]
    expected = [
        hashes["ok.bin"],
        hashes["mod.bin"],
        hashlib.sha256(b"x").hexdigest(),
        hashlib.sha256(b"y").hexdigest(),
        hashlib.sha256(b"z").hexdigest(),
    ]

    got = core.verify_manifest_files(tmp_path, raws, expected)
    reference = _integrity.verify_manifest_files({"files": dict(zip(raws, expected, strict=False))}, tmp_path)
    assert got == reference
    # 越界条目必须是 invalid_path，而不是被解析到 root 之外。
    assert "../escape.bin:invalid_path" in got


def test_verify_short_expected_list_pairs_like_zip(core: Any, tmp_path: Path) -> None:
    hashes = _write_bundle(tmp_path, {"a.bin": b"alpha"})
    # expected 比 raw_rels 短：与 Python zip(strict=False) 一致，多余条目忽略。
    assert core.verify_manifest_files(tmp_path, ["a.bin", "gone.bin"], [hashes["a.bin"]]) == []


def test_sha256_files_extreme_threads_are_bounded(core: Any, tmp_path: Path) -> None:
    target = tmp_path / "small.bin"
    target.write_bytes(b"threads")
    expected = hashlib.sha256(b"threads").hexdigest()
    result = core.sha256_files([str(target)] * 16, threads=100000)
    assert result == [expected] * 16


def test_junction_escape_flagged_invalid_path(core: Any, tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("仅 Windows 目录联接点用例")
    inside = tmp_path / "bundle"
    inside.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.bin").write_bytes(b"outside-secret")
    link = inside / "linkdir"
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not link.exists():
        pytest.skip(f"当前环境无法创建目录联接点：{proc.stderr or proc.stdout}")
    try:
        got = core.verify_manifest_files(
            inside,
            ["linkdir/secret.bin"],
            [hashlib.sha256(b"outside-secret").hexdigest()],
        )
        assert got == ["linkdir/secret.bin:invalid_path"]
    finally:
        subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True, check=False)


def test_integrity_empty_files_manifest_unchanged(tmp_path: Path) -> None:
    # 现有 security.integrity 语义：files 为空 / 非 Mapping 时返回占位标签。
    bad_manifests: tuple[dict[str, Any], ...] = ({}, {"files": None}, {"files": {}})
    for bad_manifest in bad_manifests:
        assert _integrity.verify_manifest_files(bad_manifest, tmp_path) == ["<manifest:empty>"]


# ---------------------------------------------------------------------------
# 符号链接 / 越界防护
# ---------------------------------------------------------------------------


def test_symlink_outside_root_not_trusted(core: Any, tmp_path: Path) -> None:
    inside = tmp_path / "bundle"
    inside.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.bin"
    secret.write_bytes(b"outside-secret")

    link = inside / "link.bin"
    try:
        link.symlink_to(secret)
    except OSError as exc:
        pytest.skip(f"当前环境无法创建符号链接：{exc}")

    raws = ["link.bin"]
    expected = [hashlib.sha256(b"outside-secret").hexdigest()]
    got = core.verify_manifest_files(inside, raws, expected)

    # 指向 root 之外的链接必须按越界判为 invalid_path，不得作为合法文件通过。
    assert got == ["link.bin:invalid_path"]
    assert secret.read_bytes() == b"outside-secret"


# ---------------------------------------------------------------------------
# 分发器环境变量调度
# ---------------------------------------------------------------------------


def test_dispatcher_force_python(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAH_NATIVE_CORE", "python")
    dispatcher = _load_dispatcher("python")
    if dispatcher is None:
        pytest.skip("local_ai_hub.native 分发器尚未落地")
    assert dispatcher.backend() == "python"
    # available() 表示“当前是否为编译后的原生扩展”，纯 Python 回退时为 False。
    assert dispatcher.available() is False


@pytest.mark.parametrize("off_value", ["0", "off", "python"])
def test_dispatcher_off_values_force_python(monkeypatch: pytest.MonkeyPatch, off_value: str) -> None:
    monkeypatch.setenv("LAH_NATIVE_CORE", off_value)
    dispatcher = _load_dispatcher(off_value)
    if dispatcher is None:
        pytest.skip("local_ai_hub.native 分发器尚未落地")
    assert dispatcher.backend() == "python"


def test_dispatcher_auto_falls_back_without_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LAH_NATIVE_CORE", raising=False)
    try:
        dispatcher = importlib.import_module("local_ai_hub.native")
    except ImportError:
        pytest.skip("local_ai_hub.native 分发器尚未落地")
    importlib.reload(dispatcher)
    assert dispatcher.backend() in ("python", "native")


def test_dispatcher_native_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    if not _native_extension_importable():
        pytest.skip("_native_core 原生扩展未编译")
    monkeypatch.setenv("LAH_NATIVE_CORE", "native")
    dispatcher = _load_dispatcher("native")
    if dispatcher is None:
        pytest.skip("local_ai_hub.native 分发器尚未落地")
    assert dispatcher.available() is True
    assert dispatcher.backend() == "native"


# ---------------------------------------------------------------------------
# 与现有完整性 / 签名流程的兼容冒烟
# ---------------------------------------------------------------------------


def test_existing_integrity_signature_smoke(tmp_path: Path) -> None:
    hashes = _write_bundle(tmp_path, {"a.bin": b"alpha", "b.json": b'{"k": 1}'})
    seed_hex, pub_hex = ed25519.generate_keypair()
    manifest = _integrity.build_manifest(hashes, version="0.26.3", root=tmp_path)
    signature = ed25519.sign(_integrity.canonical_manifest_bytes(manifest), seed_hex).hex()

    assert _integrity.verify_manifest_signature(manifest, signature, public_keys=(pub_hex,)) is True
    assert _integrity.verify_manifest_files(manifest, tmp_path) == []
