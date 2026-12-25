#!/usr/bin/env python3
"""把本地模型目录 UPSERT 到 Supabase ``model_catalog`` 表。

用法示例::

    # 干跑：只组装请求体并打印，不联网
    python scripts/publish_catalog.py --dry-run

    # 正式发布（需要环境变量 SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY；
    # 新版 Supabase 项目也可填 sb_secret_… secret key，旧版填 service_role JWT）
    python scripts/publish_catalog.py

说明：
    * 默认读取 ``src/local_ai_hub/data/model_catalog.json``，可用 ``--file`` 覆盖。
    * 密钥只从环境变量读取，不会写进脚本、日志或报错信息。
    * 使用 service_role / sb_secret_ 密钥发起 UPSERT（``on_conflict=id``，
      ``Prefer: resolution=merge-duplicates,return=representation``）；anon / publishable 端只有只读权限。
      JWT 形式的旧密钥同时放入 apikey 与 Authorization: Bearer；新式 sb_secret_ 密钥只放入 apikey 头。
    * 发布前用内置 ``validate_catalog`` 校验，并读取远程当前版本与 payload：低于本地时拒绝回滚；
      同版本但 payload 摘要不同也拒绝（必须先提升 ``version``），确需覆盖必须显式加 ``--force``。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from local_ai_hub.catalog import validate_catalog  # noqa: E402
from local_ai_hub.supabase_sync import (  # noqa: E402
    MAX_REMOTE_BYTES,
    SupabaseError,
    supabase_auth_headers,
    validate_supabase_url,
)

DEFAULT_CATALOG = SRC_DIR / "local_ai_hub" / "data" / "model_catalog.json"
DEFAULT_TABLE = "model_catalog"
DEFAULT_ID = "latest"


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="将本地模型目录 UPSERT 到 Supabase model_catalog 表")
    parser.add_argument(
        "--file",
        type=Path,
        default=DEFAULT_CATALOG,
        help=f"目录 JSON 文件路径（默认 {DEFAULT_CATALOG}）",
    )
    parser.add_argument(
        "--table",
        default=DEFAULT_TABLE,
        help=f"Supabase 表名（默认 {DEFAULT_TABLE}）",
    )
    parser.add_argument(
        "--id",
        default=DEFAULT_ID,
        help=f"记录主键 id（默认 {DEFAULT_ID}）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只组装并打印请求体，不发起网络请求",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="远程版本高于本地时仍强制发布（默认拒绝回滚）",
    )
    return parser.parse_args(argv)


def load_catalog(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise SystemExit(f"错误: 目录文件不存在: {path}")
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"错误: 目录 JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit("错误: 目录文件根节点必须是 JSON 对象")
    issues = validate_catalog(data, trusted_sources=True)
    if issues:
        raise SystemExit("错误: 目录校验失败，已中止发布：" + "; ".join(issues[:10]))
    return data


def build_record(catalog: dict[str, Any], record_id: str) -> dict[str, Any]:
    version = catalog.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise SystemExit("错误: 目录字段 version 必须是 >= 1 的整数")
    updated_at = catalog.get("updated_at") or datetime.now(UTC).isoformat()
    record = {
        "id": record_id,
        "version": version,
        "updated_at": updated_at,
        "enabled": True,
        "payload": catalog,
    }
    encoded_size = len(json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if encoded_size > MAX_REMOTE_BYTES:
        raise SystemExit(
            f"错误: 发布记录大小 {encoded_size} 字节超过客户端 {MAX_REMOTE_BYTES} 字节（2 MB）上限，已中止发布"
        )
    return record


def catalog_digest(payload: dict[str, Any]) -> str:
    """Canonical SHA-256 over a catalog payload (stable across key order)."""

    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _mask(value: str) -> str:
    """脱敏：只保留首尾各 2 个字符，避免日志里泄露完整密钥。"""
    if not value:
        return "<空>"
    if len(value) <= 4:
        return "***"
    return f"{value[:2]}…{value[-2:]}"


def _validate_publish_url(url: str) -> None:
    # Reuse the client guard so the service-role key cannot be sent to a URL
    # with a path/query, whitespace, backslash or a non-Supabase host.
    try:
        validate_supabase_url(url)
    except SupabaseError as exc:
        raise SystemExit(f"错误: SUPABASE_URL 无效: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    catalog = load_catalog(args.file)
    record = build_record(catalog, args.id)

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
        # Read the current remote row first: never silently roll it back, and
        # never overwrite a same-version payload that differs from local data.
        existing = httpx.get(
            f"{url}/rest/v1/{table_path}",
            params={"id": f"eq.{args.id}", "select": "version,payload", "limit": "1"},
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
        remote_version = row.get("version") if row else None
        if isinstance(remote_version, int) and remote_version > record["version"] and not args.force:
            print(
                f"错误: 远程目录已是 v{remote_version}，高于本地 v{record['version']}；如确认覆盖请加 --force",
                file=sys.stderr,
            )
            return 1
        if isinstance(remote_version, int) and remote_version == record["version"] and row and not args.force:
            remote_payload = row.get("payload")
            if isinstance(remote_payload, str):
                try:
                    remote_payload = json.loads(remote_payload)
                except json.JSONDecodeError:
                    remote_payload = None
            if isinstance(remote_payload, dict) and catalog_digest(remote_payload) != catalog_digest(record["payload"]):
                print(
                    f"错误: 远程 v{remote_version} 的 payload 与本地内容不一致（摘要不同）；"
                    "目录数据有变更时必须先提升 version，确需覆盖同版本请加 --force",
                    file=sys.stderr,
                )
                return 1
        resp = httpx.post(endpoint, headers=headers, json=record, timeout=30.0, follow_redirects=False)
        if 300 <= resp.status_code < 400:
            print("错误: 发布端点返回重定向，已拒绝跟随（请检查 SUPABASE_URL）", file=sys.stderr)
            return 1
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        # 只记录异常类型与脱敏后的密钥指纹，绝不打印完整 key 或 Authorization 头
        detail = getattr(exc, "response", None)
        status = detail.status_code if detail is not None else "无响应"
        print(
            f"错误: 发布请求失败: {type(exc).__name__}（HTTP {status}，key={_mask(key)}）",
            file=sys.stderr,
        )
        return 1

    print(f"已发布目录 v{record['version']} → {endpoint}（HTTP {resp.status_code}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
