#!/usr/bin/env python3
"""离线发布安全工具：密钥、完整性清单、EXE 签名与发布资产生成。

子命令示例::

    python scripts/release_security.py keygen --kind release \
        --private-key secrets/release_ed25519.key --public-key dist/release/local-ai-hub.pubkey
    python scripts/release_security.py build-manifest \
        --toc build/LocalAIHub/PKG-00.toc --version 0.12.7 \
        --output src/local_ai_hub/data/integrity_manifest.json \
        --private-key secrets/release_ed25519.key
    python scripts/release_security.py sign-file --file dist/LocalAIHub.exe \
        --private-key secrets/release_ed25519.key --output dist/LocalAIHub.exe.sig
    python scripts/release_security.py make-release-assets --exe dist/LocalAIHub.exe \
        --version 0.12.7 --out-dir dist/release --private-key secrets/release_ed25519.key

私钥只从本地文件或环境变量 ``LAH_RELEASE_PRIVATE_KEY`` / ``LAH_LICENSE_PRIVATE_KEY``
读取，绝不写入日志、仓库或安装包。
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from local_ai_hub.config import APP_VERSION  # noqa: E402
from local_ai_hub.security import ed25519  # noqa: E402
from local_ai_hub.security.integrity import (  # noqa: E402
    MANIFEST_FILENAME,
    SIGNATURE_SUFFIX,
    IntegrityError,
    create_signed_manifest,
    load_manifest,
    sha256_file,
    sign_release_bytes,
    sign_release_file,
    verify_manifest_files,
    verify_manifest_signature,
    verify_release_bytes_signature,
    verify_release_file_signature,
    write_manifest_files,
)

CRITICAL_NAMES = {
    "local_ai_hub/assets/app.ico",
    "local_ai_hub/data/model_catalog.json",
    "local_ai_hub/data/model_profiles.json",
    "local_ai_hub/data/hardware_profiles.json",
    "local_ai_hub/data/tiers.json",
    "local_ai_hub/drama/data/genres.json",
    "local_ai_hub/lifecycle/data/model_catalog.json",
    "local_ai_hub/static/app.js",
    "local_ai_hub/static/index.html",
    "pyside6/qt6core.dll",
    "pyside6/qt6gui.dll",
    "pyside6/qt6widgets.dll",
}


def _read_key(path: Path | None, env_name: str) -> str:
    if path is not None and path.is_file():
        return path.read_text(encoding="utf-8").strip()
    from_env = os.environ.get(env_name, "").strip()
    if from_env:
        return from_env
    raise SystemExit(f"错误: 找不到私钥（--private-key {path} 或环境变量 {env_name}）")


def _public_key_file_text(key_id: str, public_key_hex: str) -> str:
    return f"# Local AI Hub offline signing public key (Ed25519)\n# key_id: {key_id}\n{public_key_hex}\n"


def _extract_toc_entries(toc_path: Path) -> list[tuple[str, str, str]]:
    data = ast.literal_eval(toc_path.read_text(encoding="utf-8"))
    if not isinstance(data, tuple) or len(data) < 3 or not isinstance(data[2], list):
        raise SystemExit(f"错误: 无法解析 PyInstaller PKG toc：{toc_path}")
    entries: list[tuple[str, str, str]] = []
    for item in data[2]:
        if not isinstance(item, (tuple, list)) or len(item) < 3:
            continue
        dest, src, kind = str(item[0] or ""), str(item[1] or ""), str(item[2] or "")
        entries.append((dest.replace("\\", "/"), src, kind))
    return entries


def _select_critical_files(entries: list[tuple[str, str, str]], root: Path) -> dict[str, str]:
    selected: dict[str, str] = {}
    for dest, src, kind in entries:
        low = dest.lower()
        if dest.startswith("local_ai_hub/data/integrity_manifest.json"):
            continue
        if kind == "PYZ" or kind == "PYSOURCE" or kind == "PYMODULE":
            continue
        is_python_dll = low.startswith("python3") and low.endswith(".dll") and "/" not in low
        is_native_guard = low.startswith("local_ai_hub/security/integrity") and low.endswith(".pyd")
        if low not in CRITICAL_NAMES and not is_python_dll and not is_native_guard:
            continue
        source_path = Path(src)
        if not source_path.is_file():
            # PyInstaller 生成物（如 base_library.zip）可能在 toc 中记录绝对路径；缺失则跳过并告警
            continue
        selected[dest] = sha256_file(source_path)
    if not selected:
        raise SystemExit("错误: toc 中未找到任何关键打包文件")
    return selected


def _select_critical_onedir(root: Path) -> dict[str, str]:
    """Select critical files from a built PyInstaller onedir directory.

    Paths in the manifest are relative to the installation root, so both
    ``LocalAIHub.exe`` and the shared runtime files under ``_internal`` are
    covered and can be verified after installation / update.

    Coverage (v0.25.0):
      * ``LocalAIHub.exe``;
      * Python runtime DLLs (``python3*.dll``), VC runtime
        (``vcruntime140*`` / ``msvcp140*``) and ``base_library.zip``;
      * every ``*.pyd`` native extension anywhere under ``_internal``;
      * every bundled file under ``_internal/local_ai_hub/`` (data JSON,
        static assets, skills scripts, ...), except the integrity manifest
        itself and its detached signature.
    """

    selected: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        low = rel.lower()
        if low == "localaihub.exe":
            selected[rel] = sha256_file(path)
            continue
        if not low.startswith("_internal/"):
            continue
        inner = low[len("_internal/") :]
        if inner.startswith("local_ai_hub/data/integrity_manifest"):
            continue
        is_python_dll = inner.startswith("python3") and inner.endswith(".dll") and "/" not in inner
        is_vc_runtime = inner.startswith(("vcruntime140", "msvcp140")) and inner.endswith(".dll")
        is_base_library = inner == "base_library.zip"
        is_pyd = inner.endswith(".pyd")
        is_bundled_app = inner.startswith("local_ai_hub/")
        if (
            inner not in CRITICAL_NAMES
            and not is_python_dll
            and not is_vc_runtime
            and not is_base_library
            and not is_pyd
            and not is_bundled_app
        ):
            continue
        selected[rel] = sha256_file(path)
    if not selected:
        raise SystemExit("错误: onedir 目录中未找到任何关键文件")
    if not any(key.lower() == "localaihub.exe" for key in selected):
        raise SystemExit("错误: onedir 目录缺少 LocalAIHub.exe")
    return selected


def cmd_keygen(args: argparse.Namespace) -> int:
    private_path = Path(args.private_key)
    if private_path.exists() and not args.force:
        raise SystemExit(f"错误: 私钥已存在：{private_path}（如需轮换请加 --force）")
    seed_hex, public_hex = ed25519.generate_keypair()
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_text(seed_hex + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        private_path.chmod(0o600)
    key_id = "lah-release-2026-01" if args.kind == "release" else "lah-license-2026-01"
    public_path = Path(args.public_key) if args.public_key else private_path.with_suffix(".pub")
    public_path.parent.mkdir(parents=True, exist_ok=True)
    public_path.write_text(_public_key_file_text(key_id, public_hex), encoding="utf-8")
    print(f"已生成 {args.kind} 密钥：\n  private: {private_path}\n  public : {public_path}\n  pubkey : {public_hex}")
    print("请把公钥填入 src/local_ai_hub/security/trusted_keys.py 对应常量；私钥仅保存在本地并确认被 gitignore。")
    return 0


def cmd_show_public_key(args: argparse.Namespace) -> int:
    env_name = "LAH_LICENSE_PRIVATE_KEY" if args.kind == "license" else "LAH_RELEASE_PRIVATE_KEY"
    seed = _read_key(Path(args.private_key) if args.private_key else None, env_name)
    print(ed25519.public_key_from_seed(seed).hex())
    return 0


def cmd_build_manifest(args: argparse.Namespace) -> int:
    seed = _read_key(Path(args.private_key) if args.private_key else None, "LAH_RELEASE_PRIVATE_KEY")
    onedir_raw = str(getattr(args, "onedir_root", "") or "").strip()
    if onedir_raw:
        root = Path(onedir_raw)
        if not root.is_dir():
            raise SystemExit(f"错误: 找不到 onedir 目录：{root}")
        files = _select_critical_onedir(root)
        manifest, signature = create_signed_manifest(
            root,
            files,
            version=args.version,
            private_key_seed=seed,
        )
    else:
        toc_path = Path(args.toc)
        if not toc_path.is_file():
            raise SystemExit(f"错误: 找不到 toc 文件：{toc_path}")
        entries = _extract_toc_entries(toc_path)
        files = _select_critical_files(entries, toc_path.parent)
        manifest, signature = create_signed_manifest(
            toc_path.parent,
            files,
            version=args.version,
            private_key_seed=seed,
        )
    output = Path(args.output)
    sig_path = write_manifest_files(output, manifest, signature)
    print(
        json.dumps(
            {
                "manifest": str(output),
                "signature": str(sig_path),
                "version": args.version,
                "files": len(files),
                "file_list": sorted(files),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_sign_file(args: argparse.Namespace) -> int:
    target = Path(args.file)
    seed = _read_key(Path(args.private_key) if args.private_key else None, "LAH_RELEASE_PRIVATE_KEY")
    signature = sign_release_file(target, seed)
    out = Path(args.output) if args.output else target.with_name(target.name + SIGNATURE_SUFFIX)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(signature + "\n", encoding="utf-8")
    print(f"已签名：{target} -> {out}")
    return 0


def _load_pubkeys(raw: str | None) -> tuple[str, ...] | None:
    if not raw:
        return None
    text = Path(raw).read_text(encoding="utf-8") if Path(raw).is_file() else raw
    keys = []
    for token in text.replace(",", " ").split():
        token = token.strip().lower()
        if len(token) == 64 and all(ch in "0123456789abcdef" for ch in token):
            keys.append(token)
    return tuple(keys) or None


def cmd_verify_file(args: argparse.Namespace) -> int:
    target = Path(args.file)
    sig_path = Path(args.sig) if args.sig else target.with_name(target.name + SIGNATURE_SUFFIX)
    signature = sig_path.read_text(encoding="utf-8").strip() if sig_path.is_file() else ""
    ok = verify_release_file_signature(target, signature, public_keys=_load_pubkeys(args.public_key))
    print(json.dumps({"file": str(target), "sig": str(sig_path), "valid": ok}, ensure_ascii=False))
    return 0 if ok else 1


def cmd_verify_manifest(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest)
    sig_path = Path(args.sig) if args.sig else manifest_path.with_name(manifest_path.name + SIGNATURE_SUFFIX)
    try:
        manifest = load_manifest(manifest_path)
    except IntegrityError as exc:
        print(json.dumps({"valid": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    signature = sig_path.read_text(encoding="utf-8").strip() if sig_path.is_file() else ""
    sig_ok = verify_manifest_signature(manifest, signature, public_keys=_load_pubkeys(args.public_key))
    mismatches = verify_manifest_files(manifest, Path(args.bundle_root)) if args.bundle_root else []
    result = {
        "manifest": str(manifest_path),
        "signature_valid": sig_ok,
        "files": len(manifest.get("files", {})),
        "mismatches": mismatches,
        "valid": bool(sig_ok and not mismatches),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["valid"] else 1


def cmd_make_release_assets(args: argparse.Namespace) -> int:
    exe = Path(args.exe)
    if not exe.is_file():
        raise SystemExit(f"错误: 找不到 EXE：{exe}")
    version = str(args.version).strip()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    seed = _read_key(Path(args.private_key) if args.private_key else None, "LAH_RELEASE_PRIVATE_KEY")
    public_hex = ed25519.public_key_from_seed(seed).hex()

    asset_template = str(getattr(args, "asset_name", "") or f"LocalAIHub-{version}.exe")
    exe_name = asset_template.format(version=version)
    if not exe_name.lower().endswith(".exe"):
        raise SystemExit(f"错误: 发布资产名必须以 .exe 结尾：{exe_name}")
    stem = Path(exe_name).stem
    exe_out = out_dir / exe_name
    shutil.copy2(exe, exe_out)
    sha = sha256_file(exe_out)
    sha_out = out_dir / f"{exe_name}.sha256"
    sha_out.write_bytes(f"{sha}  {exe_name}".encode("ascii"))
    sig_out = out_dir / f"{exe_name}.sig"
    sig_out.write_text(sign_release_file(exe_out, seed) + "\n", encoding="utf-8")

    manifest_src = Path(args.manifest) if args.manifest else SRC_DIR / "local_ai_hub" / "data" / MANIFEST_FILENAME
    manifest_sig_src = manifest_src.with_name(manifest_src.name + SIGNATURE_SUFFIX)
    assets: dict[str, Any] = {
        "exe": str(exe_out),
        "sha256_file": str(sha_out),
        "signature_file": str(sig_out),
        "sha256": sha,
        "size_bytes": exe_out.stat().st_size,
        "public_key_hex": public_hex,
        "exe_signature_valid": verify_release_file_signature(exe_out, sig_out.read_text(encoding="utf-8")),
    }
    if manifest_src.is_file() and manifest_sig_src.is_file():
        manifest_out = out_dir / f"{stem}.integrity.json"
        manifest_sig_out = out_dir / f"{manifest_out.name}.sig"
        shutil.copy2(manifest_src, manifest_out)
        shutil.copy2(manifest_sig_src, manifest_sig_out)
        assets["integrity_manifest"] = str(manifest_out)
        assets["integrity_signature"] = str(manifest_sig_out)
        manifest = load_manifest(manifest_out)
        assets["manifest_files"] = len(manifest.get("files", {}))
        assets["manifest_signature_valid"] = verify_manifest_signature(
            manifest, manifest_sig_out.read_text(encoding="utf-8"), public_keys=(public_hex,)
        )
    pub_out = out_dir / f"{stem}.pubkey"
    pub_out.write_text(_public_key_file_text("lah-release-2026-01", public_hex), encoding="utf-8")
    assets["public_key_file"] = str(pub_out)

    # Signed static update manifest (v0.13.2): latest.json + latest.json.sig.
    repo = str(getattr(args, "repo", "") or "i-am-cie/local-ai-hub-next").strip().strip("/")
    tag = str(getattr(args, "tag", "") or f"v{version}").strip()
    notes = str(getattr(args, "notes", "") or "")
    notes_file = str(getattr(args, "notes_file", "") or "").strip()
    if notes_file:
        notes_path = Path(notes_file)
        if not notes_path.is_file():
            raise SystemExit(f"错误: 找不到 Release Notes 文件：{notes_path}")
        notes = notes_path.read_text(encoding="utf-8").strip()
    elif not notes:
        default_notes = Path("docs") / "audit-2026-12-22" / "_logs" / f"release_notes_v{version}.md"
        if default_notes.is_file():
            notes = default_notes.read_text(encoding="utf-8").strip()
    published_at = str(getattr(args, "published_at", "") or "").strip()
    if not published_at:
        from datetime import UTC, datetime

        published_at = datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    canonical_url = f"https://github.com/{repo}/releases/download/{tag}/{exe_name}"
    # GitHub Release asset is the primary download URL: CDN short links may
    # answer 404 to HEAD probes while serving GET correctly, so never rely on
    # them as the only/first source.  Mirrors stay as fallbacks.
    download_urls: list[str] = [canonical_url]
    for mirror in list(getattr(args, "mirror_url", None) or []):
        mirror_url = str(mirror or "").strip()
        if not mirror_url:
            continue
        if not mirror_url.startswith("https://"):
            raise SystemExit(f"错误: 镜像下载地址必须使用 https://：{mirror_url}")
        if mirror_url not in download_urls:
            download_urls.append(mirror_url)
    package_kind = "setup" if "setup" in stem.lower() else "exe"
    latest_payload: dict[str, Any] = {
        "schema": 1,
        "version": version,
        "title": f"Local AI Hub {version}",
        "published_at": published_at,
        "min_version": str(getattr(args, "min_version", "") or "").strip(),
        "notes": notes,
        "repo": repo,
        "tag": tag,
        "release_url": f"https://github.com/{repo}/releases/tag/{tag}",
        "package": {
            "name": exe_name,
            "kind": package_kind,
            "size": exe_out.stat().st_size,
            "sha256": sha,
            "signature": sig_out.read_text(encoding="utf-8").strip().lower(),
        },
        "download_urls": download_urls,
    }
    latest_bytes = (json.dumps(latest_payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    latest_out = out_dir / "latest.json"
    latest_sig_out = out_dir / "latest.json.sig"
    latest_out.write_bytes(latest_bytes)
    latest_sig = sign_release_bytes(latest_bytes, seed)
    latest_sig_out.write_text(latest_sig + "\n", encoding="utf-8")
    assets["latest_manifest"] = str(latest_out)
    assets["latest_signature"] = str(latest_sig_out)
    assets["latest_download_urls"] = download_urls
    assets["latest_signature_valid"] = verify_release_bytes_signature(
        latest_bytes, latest_sig, public_keys=(public_hex,)
    )
    print(json.dumps(assets, ensure_ascii=False, indent=2))
    return (
        0
        if assets.get("exe_signature_valid")
        and assets.get("manifest_signature_valid", False)
        and assets.get("latest_signature_valid", False)
        else 1
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local AI Hub 发布安全工具（Ed25519 / 完整性清单 / 签名）")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("keygen", help="生成 Ed25519 密钥对")
    p.add_argument("--kind", choices=("release", "license"), default="release")
    p.add_argument("--private-key", required=True)
    p.add_argument("--public-key", default="")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_keygen)

    p = sub.add_parser("show-public-key", help="从私钥导出公钥")
    p.add_argument("--kind", choices=("release", "license"), default="release")
    p.add_argument("--private-key", default="")
    p.set_defaults(func=cmd_show_public_key)

    p = sub.add_parser("build-manifest", help="从 PyInstaller 产物生成并签名关键文件清单（onefile toc 或 onedir 目录）")
    p.add_argument("--toc", default="")
    p.add_argument("--onedir-root", default="", help="PyInstaller onedir 根目录（含 LocalAIHub.exe 与 _internal）")
    p.add_argument("--version", default=APP_VERSION)
    p.add_argument("--output", default=str(SRC_DIR / "local_ai_hub" / "data" / MANIFEST_FILENAME))
    p.add_argument("--private-key", default="")
    p.set_defaults(func=cmd_build_manifest)

    p = sub.add_parser("sign-file", help="为发布 EXE 生成 .sig（Ed25519 over sha256 digest）")
    p.add_argument("--file", required=True)
    p.add_argument("--private-key", default="")
    p.add_argument("--output", default="")
    p.set_defaults(func=cmd_sign_file)

    p = sub.add_parser("verify-file", help="校验发布 EXE 的 .sig")
    p.add_argument("--file", required=True)
    p.add_argument("--sig", default="")
    p.add_argument("--public-key", default="")
    p.set_defaults(func=cmd_verify_file)

    p = sub.add_parser("verify-manifest", help="校验完整性清单签名与文件哈希")
    p.add_argument("--manifest", required=True)
    p.add_argument("--sig", default="")
    p.add_argument("--bundle-root", default="")
    p.add_argument("--public-key", default="")
    p.set_defaults(func=cmd_verify_manifest)

    p = sub.add_parser("make-release-assets", help="生成发布产物：Setup/EXE、.sha256、.sig、清单、公钥")
    p.add_argument("--exe", default="dist/LocalAIHub/LocalAIHub.exe")
    p.add_argument("--asset-name", default="", help="输出资产名模板，如 LocalAIHub-Setup-{version}.exe")
    p.add_argument("--version", default=APP_VERSION)
    p.add_argument("--out-dir", default="dist/release")
    p.add_argument("--manifest", default="")
    p.add_argument("--private-key", default="")
    p.add_argument("--repo", default="i-am-cie/local-ai-hub-next", help="GitHub 仓库 owner/name")
    p.add_argument("--tag", default="", help="Release tag（默认 v{version}）")
    p.add_argument("--notes", default="", help="latest.json notes 文本（优先 --notes-file）")
    p.add_argument("--notes-file", default="", help="Release notes Markdown 文件")
    p.add_argument("--min-version", default="", help="允许在线升级的最低当前版本（空=不限制）")
    p.add_argument("--published-at", default="", help="ISO8601 发布时间（默认当前 UTC 时间）")
    p.add_argument(
        "--mirror-url",
        action="append",
        default=[],
        help="可选镜像下载 URL（可重复；GitHub 官方地址优先，镜像作为回退），如国内 CDN/对象存储",
    )
    p.set_defaults(func=cmd_make_release_assets)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    func: Any = args.func
    return int(func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
