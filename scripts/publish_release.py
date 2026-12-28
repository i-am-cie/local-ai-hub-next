#!/usr/bin/env python3
"""把 Local AI Hub 软件本体发布信息 UPSERT 到 Supabase ``app_release`` 表。

用法示例::

    # 干跑：用本地 EXE 计算 SHA-256 与大小，只打印记录不联网
    python scripts/publish_release.py --dry-run \
        --notes "模型目录双源在线更新；软件本体支持 Supabase / GitHub Releases 检查更新" \
        --exe dist/LocalAIHub.exe \
        --release-url https://github.com/i-am-cie/local-ai-hub-next/releases/latest

    # 正式发布（需要 SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY；新版项目可用 sb_secret_…）
    python scripts/publish_release.py --exe dist/LocalAIHub.exe --download-url https://github.com/i-am-cie/local-ai-hub-next/releases/download/v0.12.0/LocalAIHub.exe

说明：
    * 密钥只从环境变量读取，不会写进脚本、日志或报错信息。
    * 默认版本号取 ``local_ai_hub.config.APP_VERSION``，可用 ``--version`` 覆盖。
    * ``download_url`` / ``release_url`` 必须是 https（GitHub / *.supabase.co / 显式白名单）；
      ``sha256`` 可由 ``--exe`` 自动计算，或由 ``--sha256`` 指定（64 位十六进制）。
    * 默认拒绝把远端版本降级（新版本号低于远端已发布版本时中止，确需覆盖加 ``--force``）。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from local_ai_hub.app_update import (  # noqa: E402
    DEFAULT_RELEASE_CHANNEL,
    DEFAULT_RELEASE_TABLE,
    AppUpdateError,
    compare_versions,
    normalize_sha256,
    normalize_version,
    parse_version,
    sha256_file,
    validate_download_url,
)
from local_ai_hub.config import APP_VERSION  # noqa: E402
from local_ai_hub.supabase_sync import SupabaseError, supabase_auth_headers, validate_supabase_url  # noqa: E402


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="将软件发布信息 UPSERT 到 Supabase app_release 表")
    parser.add_argument("--version", default=APP_VERSION, help=f"版本号（默认 {APP_VERSION}）")
    parser.add_argument("--title", default="", help="可选标题（默认 Local AI Hub v<version>）")
    parser.add_argument("--notes", default=None, help="更新说明文本（与 --notes-file 二选一）")
    parser.add_argument("--notes-file", type=Path, default=None, help="从文件读取更新说明")
    parser.add_argument("--download-url", default="", help="安装包 https 下载地址（留空表示仅 Release 页面）")
    parser.add_argument("--sha256", default="", help="安装包 SHA-256（64 位十六进制）")
    parser.add_argument(
        "--exe", type=Path, default=None, help="本地 EXE 路径：自动计算 size_bytes 与 sha256（未给 --sha256 时）"
    )
    parser.add_argument("--asset-name", default="", help="安装包文件名（默认取 --exe 文件名或 URL 最后一段）")
    parser.add_argument("--release-url", default="", help="Release 页面地址（https）")
    parser.add_argument("--prerelease", action="store_true", help="标记为预发布版本")
    parser.add_argument("--disabled", action="store_true", help="写入 enabled=false（客户端读不到）")
    parser.add_argument("--table", default=DEFAULT_RELEASE_TABLE, help=f"Supabase 表名（默认 {DEFAULT_RELEASE_TABLE}）")
    parser.add_argument(
        "--id", default=DEFAULT_RELEASE_CHANNEL, help=f"记录主键 / 渠道（默认 {DEFAULT_RELEASE_CHANNEL}）"
    )
    parser.add_argument("--dry-run", action="store_true", help="只组装并打印请求体，不发起网络请求")
    parser.add_argument("--force", action="store_true", help="允许发布比远端更低的版本号")
    parser.add_argument(
        "--prune-github-releases",
        action="store_true",
        help="发布成功后用 gh CLI 清理旧 GitHub Release（保留当前版本与最近 keep 个）",
    )
    parser.add_argument(
        "--repo", default="i-am-cie/local-ai-hub-next", help="GitHub 仓库 owner/name（用于清理旧 Release）"
    )
    parser.add_argument("--keep-releases", type=int, default=1, help="清理旧 Release 时保留的近期版本数（默认 1）")
    return parser.parse_args(argv)


def _mask(value: str) -> str:
    if not value:
        return "<空>"
    if len(value) <= 4:
        return "***"
    return f"{value[:2]}…{value[-2:]}"


def _validate_publish_url(url: str) -> None:
    try:
        validate_supabase_url(url)
    except SupabaseError as exc:
        raise SystemExit(f"错误: SUPABASE_URL 无效: {exc}") from exc


def load_notes(args: argparse.Namespace) -> str:
    if args.notes_file is not None:
        if not args.notes_file.is_file():
            raise SystemExit(f"错误: 说明文件不存在: {args.notes_file}")
        return args.notes_file.read_text(encoding="utf-8")[:12000]
    return str(args.notes or "")[:12000]


def _guess_asset_name(exe: Path | None, download_url: str) -> str:
    if exe is not None:
        return exe.name
    if download_url:
        tail = download_url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
        if tail:
            return tail
    return ""


def build_record(
    *,
    version: str,
    notes: str = "",
    title: str = "",
    download_url: str = "",
    sha256: str = "",
    size_bytes: int | None = None,
    asset_name: str = "",
    release_url: str = "",
    prerelease: bool = False,
    record_id: str = DEFAULT_RELEASE_CHANNEL,
    enabled: bool = True,
    published_at: str | None = None,
) -> dict[str, Any]:
    raw_version = str(version or "").strip()
    if parse_version(raw_version) is None:
        raise SystemExit(f"错误: 版本号非法（示例 0.12.0 或 v0.12.0）：{raw_version!r}")
    normalized = normalize_version(raw_version)
    clean_dl = str(download_url or "").strip()
    if clean_dl:
        try:
            clean_dl = validate_download_url(clean_dl, label="download_url")
        except AppUpdateError as exc:
            raise SystemExit(f"错误: download_url 无效: {exc}") from exc
    clean_release = str(release_url or "").strip()
    if clean_release:
        try:
            clean_release = validate_download_url(clean_release, label="release_url")
        except AppUpdateError as exc:
            raise SystemExit(f"错误: release_url 无效: {exc}") from exc
    clean_sha = ""
    if str(sha256 or "").strip():
        try:
            clean_sha = normalize_sha256(sha256)
        except AppUpdateError as exc:
            raise SystemExit(f"错误: sha256 无效: {exc}") from exc
    if size_bytes is not None and (isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes < 0):
        raise SystemExit("错误: size_bytes 必须是非负整数")
    return {
        "id": record_id,
        "version": normalized,
        "title": str(title or f"Local AI Hub v{normalized}"),
        "notes": str(notes or ""),
        "download_url": clean_dl,
        "sha256": clean_sha or None,
        "size_bytes": size_bytes,
        "asset_name": asset_name if asset_name else _guess_asset_name(None, clean_dl),
        "release_url": clean_release or None,
        "prerelease": bool(prerelease),
        "published_at": published_at or datetime.now(UTC).isoformat(timespec="seconds"),
        "enabled": bool(enabled),
    }


def prune_github_releases(repo: str, version: str, *, keep: int = 1) -> list[str]:
    """Delete older GitHub Releases/tags after a new version is published.

    Best-effort: missing ``gh`` or API failures are reported but never make the
    already-successful publish fail. Returns the tags that were deleted.
    """

    current = f"v{normalize_version(version)}"
    try:
        listed = subprocess.run(
            ["gh", "release", "list", "--repo", repo, "--limit", "100", "--json", "tagName,createdAt,isLatest"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if listed.returncode != 0:
            print(f"警告: 清理旧 Release 时 gh release list 失败：{listed.stderr.strip()}", file=sys.stderr)
            return []
        releases = json.loads(listed.stdout or "[]")
        if not isinstance(releases, list):
            return []
        tags = [str(r.get("tagName") or "") for r in releases if isinstance(r, dict) and r.get("tagName")]
        tags = [t for t in tags if t]
        keep_n = max(1, int(keep))
        delete_tags = [t for t in tags if t != current][keep_n - 1 :]
        deleted: list[str] = []
        for tag in delete_tags:
            proc = subprocess.run(
                ["gh", "release", "delete", tag, "--repo", repo, "--yes", "--cleanup-tag"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if proc.returncode == 0:
                deleted.append(tag)
                print(f"已清理旧 GitHub Release：{tag}")
            else:
                print(f"警告: 清理旧 Release {tag} 失败：{proc.stderr.strip()}", file=sys.stderr)
        return deleted
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"警告: 清理旧 GitHub Release 失败：{exc}", file=sys.stderr)
        return []


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    notes = load_notes(args)

    exe_sha = ""
    exe_size: int | None = None
    if args.exe is not None:
        if not args.exe.is_file():
            raise SystemExit(f"错误: EXE 不存在: {args.exe}")
        exe_size = args.exe.stat().st_size
        exe_sha = sha256_file(args.exe)

    asset_name = args.asset_name or (args.exe.name if args.exe is not None else "")
    record = build_record(
        version=args.version,
        notes=notes,
        title=args.title,
        download_url=args.download_url,
        sha256=args.sha256 or exe_sha,
        size_bytes=exe_size,
        asset_name=asset_name,
        release_url=args.release_url,
        prerelease=args.prerelease,
        record_id=args.id,
        enabled=not args.disabled,
    )

    url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    key = (
        os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        or os.environ.get("SUPABASE_SECRET_KEY")
        or os.environ.get("SERVICE_ROLE_KEY")
        or ""
    ).strip()

    if args.dry_run:
        print("[dry-run] 即将发布的记录（不含密钥）:")
        print(json.dumps(record, ensure_ascii=False, indent=2))
        if not url:
            print("[dry-run] 未设置 SUPABASE_URL，跳过联网请求。")
        else:
            _validate_publish_url(url)
            print(f"[dry-run] 目标: {url}/rest/v1/{quote(args.table, safe='')}?on_conflict=id")
        return 0

    if not url:
        print("错误: 未设置环境变量 SUPABASE_URL", file=sys.stderr)
        return 2
    _validate_publish_url(url)
    if not key:
        print(
            "错误: 未设置环境变量 SUPABASE_SERVICE_ROLE_KEY（或 SUPABASE_SECRET_KEY / SERVICE_ROLE_KEY）",
            file=sys.stderr,
        )
        return 2

    table_path = quote(args.table, safe="")
    endpoint = f"{url}/rest/v1/{table_path}?on_conflict=id"
    headers = {
        **supabase_auth_headers(key, secret=True),
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates,return=representation",
    }

    try:
        import httpx
    except ImportError:
        print("错误: 缺少 httpx，请先安装运行依赖（requirements.txt）", file=sys.stderr)
        return 2

    try:
        existing = httpx.get(
            f"{url}/rest/v1/{table_path}",
            params={"id": f"eq.{args.id}", "select": "version", "limit": "1"},
            headers=headers,
            timeout=30.0,
            follow_redirects=False,
        )
        if 300 <= existing.status_code < 400:
            print("错误: 发布端点返回重定向，已拒绝跟随（请检查 SUPABASE_URL）", file=sys.stderr)
            return 1
        existing.raise_for_status()
        rows = existing.json()
        row = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else None
        remote_version = str(row.get("version") or "") if row else ""
        if remote_version:
            cmp = compare_versions(remote_version, record["version"])
            if cmp == 1 and not args.force:
                print(
                    f"错误: 远端 app_release 已是 v{normalize_version(remote_version)}，高于要发布的 v{record['version']}；"
                    "如确认降级请加 --force",
                    file=sys.stderr,
                )
                return 1
        resp = httpx.post(endpoint, headers=headers, json=record, timeout=30.0, follow_redirects=False)
        if 300 <= resp.status_code < 400:
            print("错误: 发布端点返回重定向，已拒绝跟随（请检查 SUPABASE_URL）", file=sys.stderr)
            return 1
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        detail = getattr(exc, "response", None)
        status = detail.status_code if detail is not None else "无响应"
        print(
            f"错误: 发布请求失败: {type(exc).__name__}（HTTP {status}，key={_mask(key)}）",
            file=sys.stderr,
        )
        return 1

    print(f"已发布软件版本 v{record['version']} → {endpoint}（HTTP {resp.status_code}）")
    if args.prune_github_releases:
        prune_github_releases(args.repo, record["version"], keep=args.keep_releases)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
