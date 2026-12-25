#!/usr/bin/env python3
"""离线授权码工具（可选模块；默认不启用授权，不影响安装即用）。

示例::

    python scripts/license_tool.py keygen --private-key secrets/license_ed25519.key \
        --public-key dist/release/local-ai-hub-license.pubkey
    python scripts/license_tool.py issue --private-key secrets/license_ed25519.key \
        --licensee "示例用户" --expires 2027-12-31 --out license.token
    python scripts/license_tool.py verify --token-file license.token
    python scripts/license_tool.py fingerprint

默认应用不检查授权；只有显式设置环境变量 ``LAH_LICENSE_REQUIRED=1`` 时才会读取
``LAH_LICENSE_TOKEN`` 或 ``%LOCALAPPDATA%\\LocalAIHub\\license.token``。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from local_ai_hub.security import ed25519  # noqa: E402
from local_ai_hub.security.license import (  # noqa: E402
    issue_license,
    machine_fingerprint,
    verify_license_token,
)


def _read_key(path: str, env_name: str) -> str:
    if path and Path(path).is_file():
        return Path(path).read_text(encoding="utf-8").strip()
    value = os.environ.get(env_name, "").strip()
    if value:
        return value
    raise SystemExit(f"错误: 找不到授权私钥（--private-key 或 {env_name}）")


def cmd_keygen(args: argparse.Namespace) -> int:
    private_path = Path(args.private_key)
    if private_path.exists() and not args.force:
        raise SystemExit(f"错误: 私钥已存在：{private_path}（轮换请加 --force）")
    seed_hex, public_hex = ed25519.generate_keypair()
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_text(seed_hex + "\n", encoding="utf-8")
    public_path = Path(args.public_key) if args.public_key else private_path.with_suffix(".pub")
    public_path.parent.mkdir(parents=True, exist_ok=True)
    public_path.write_text(
        f"# Local AI Hub offline license public key (Ed25519)\n# key_id: lah-license-2026-01\n{public_hex}\n",
        encoding="utf-8",
    )
    print(f"private: {private_path}\npublic : {public_path}\nhex    : {public_hex}")
    print("请把公钥填入 src/local_ai_hub/security/trusted_keys.py 的 LICENSE_PUBLIC_KEY_HEX。")
    return 0


def cmd_issue(args: argparse.Namespace) -> int:
    seed = _read_key(args.private_key, "LAH_LICENSE_PRIVATE_KEY")
    payload: dict[str, object] = {
        "schema": 1,
        "license_id": args.license_id or uuid.uuid4().hex[:12],
        "licensee": args.licensee,
        "issued_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "features": [item.strip() for item in args.features.split(",") if item.strip()],
    }
    if args.expires:
        payload["expires_at"] = args.expires
    if args.machine_id:
        payload["machine_id"] = machine_fingerprint() if args.machine_id == "auto" else args.machine_id.strip().lower()
    token = issue_license(payload, seed)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(token + "\n", encoding="utf-8")
        print(f"已写入授权码：{out}")
    else:
        print(token)
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    token = args.token or os.environ.get("LAH_LICENSE_TOKEN", "")
    if args.token_file:
        token = Path(args.token_file).read_text(encoding="utf-8", errors="replace").strip()
    public_keys = tuple(k.strip().lower() for k in args.public_key.split(",") if k.strip()) if args.public_key else None
    report = verify_license_token(
        token,
        public_keys=public_keys,
        machine_id=args.machine_id or None,
    )
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0 if report.valid else 1


def cmd_fingerprint(_args: argparse.Namespace) -> int:
    print(machine_fingerprint())
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local AI Hub 离线授权码工具（可选）")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("keygen", help="生成授权签名密钥对")
    p.add_argument("--private-key", default="secrets/license_ed25519.key")
    p.add_argument("--public-key", default="")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_keygen)

    p = sub.add_parser("issue", help="签发离线授权码")
    p.add_argument("--private-key", default="secrets/license_ed25519.key")
    p.add_argument("--licensee", required=True)
    p.add_argument("--license-id", default="")
    p.add_argument("--expires", default="", help="过期时间（ISO 日期，例如 2027-12-31）")
    p.add_argument("--machine-id", default="", help="绑定机器指纹；填 auto 表示当前电脑")
    p.add_argument("--features", default="", help="逗号分隔功能列表")
    p.add_argument("--out", default="")
    p.set_defaults(func=cmd_issue)

    p = sub.add_parser("verify", help="校验离线授权码")
    p.add_argument("--token", default="")
    p.add_argument("--token-file", default="")
    p.add_argument("--public-key", default="")
    p.add_argument("--machine-id", default="")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("fingerprint", help="打印当前电脑指纹")
    p.set_defaults(func=cmd_fingerprint)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
