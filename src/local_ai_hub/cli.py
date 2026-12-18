"""Command line interface for Local AI Hub."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .api import LOCAL_HOSTNAMES, create_app
from .catalog import CATEGORY_IDS, TIER_IDS
from .config import APP_NAME, APP_VERSION, AppPaths, configure_logging
from .service import HubService


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _fmt_hardware(hw: dict[str, Any]) -> str:
    acc = hw.get("accelerator") or {}
    mem = hw.get("memory") or {}
    cpu = hw.get("cpu") or {}
    lines = [
        f"设备: {hw.get('hostname')} · {hw.get('os')} {hw.get('os_version')}",
        f"CPU : {cpu.get('model')} ({cpu.get('physical_cores')}C/{cpu.get('logical_cores')}T)",
        f"内存: {mem.get('total_gb')} GB（可用 {mem.get('available_gb')} GB）",
        f"显卡: {acc.get('primary_gpu') or '未检测到'} · 显存 {acc.get('vram_total_gb')} GB"
        f"（空闲 {acc.get('vram_free_gb')} GB）· CUDA {acc.get('cuda_version') or '未知'}",
    ]
    for disk in hw.get("disks") or []:
        lines.append(f"磁盘: {disk.get('mount')} 可用 {disk.get('free_gb')} GB / {disk.get('total_gb')} GB")
    return "\n".join(lines)


def _fmt_env(env: dict[str, Any]) -> str:
    lines = []
    for tool in env.get("tools") or []:
        mark = "✓" if tool.get("status") == "ready" else "✗"
        lines.append(
            f" {mark} {tool.get('name'):<18} {tool.get('version') or '-':<12} "
            f"{tool.get('path') or tool.get('hint') or ''}"
        )
    return "\n".join(lines)


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    extra_hosts = list(args.allow_host or [])
    if any((not str(h).strip()) or "*" in str(h) or "?" in str(h) for h in extra_hosts):
        raise ValueError("--allow-host 不再支持通配符（包括 '*'）；请逐个列出明确的局域网主机名或 IP")
    if args.host not in LOCAL_HOSTNAMES and not extra_hosts:
        raise ValueError(
            f"--host {args.host} 绑定到非回环地址时必须同时用 --allow-host 指定允许的 Host 头"
            "（例如 --allow-host my-pc.local 或 --allow-host 192.168.1.50）"
        )
    paths = AppPaths.resolve(data_dir=args.data_dir) if args.data_dir else None
    svc = HubService(paths=paths, auto_scan=args.scan)
    allowed_hosts = None
    if extra_hosts:
        allowed_hosts = list(dict.fromkeys([*LOCAL_HOSTNAMES, args.host, *extra_hosts]))
    token = (getattr(args, "token", None) or os.environ.get("LAH_API_TOKEN") or "").strip()
    if args.host not in LOCAL_HOSTNAMES and not token:
        print(
            "警告: 当前绑定非回环地址且未设置 --token / LAH_API_TOKEN；"
            "--allow-host 只限制 Host 头，不能阻止局域网内其他客户端伪造 Host/Origin 调用 API。",
            file=sys.stderr,
        )
    app = create_app(service=svc, allowed_hosts=allowed_hosts, auth_token=token)
    host_display = f"[{args.host}]" if ":" in args.host and not args.host.startswith("[") else args.host
    print(f"{APP_NAME} v{APP_VERSION} → http://{host_display}:{args.port}")
    if token:
        print("API 令牌已启用：请求需携带 Authorization: Bearer <token> 或 X-API-Token 头")
    try:
        uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    finally:
        svc.wait_for_auto_scan(timeout=1.0)
        svc.wait_for_auto_sync(timeout=1.0)
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    svc = HubService(paths=AppPaths.resolve(data_dir=args.data_dir) if args.data_dir else None)
    hw = svc.hardware(refresh=True)
    env = svc.environment(refresh=True)
    if args.json:
        _print_json({"hardware": hw, "environment": env})
        return 0
    print("=== 硬件 ===")
    print(_fmt_hardware(hw))
    print("\n=== 工具链 ===")
    print(_fmt_env(env))
    print(f"\n已就绪: {env['ready_count']}/{len(env.get('tools') or [])} 项")
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    roots: list[str] | None = None
    if args.roots is not None:
        if not args.roots:
            raise ValueError("--roots 需要至少一个目录；不传 --roots 才会扫描全部已配置根目录")
        roots = []
        for raw in args.roots:
            path = Path(raw).expanduser()
            if not path.exists():
                raise ValueError(f"--roots 目录不存在: {raw}")
            if not path.is_dir():
                raise ValueError(f"--roots 不是目录: {raw}")
            roots.append(str(path.resolve()))
    svc = HubService(paths=AppPaths.resolve(data_dir=args.data_dir) if args.data_dir else None)
    inv = svc.scan_local(roots=roots)
    if args.json:
        _print_json(inv)
        return 0
    print(f"扫描完成：{inv['count']} 个模型单元 / {inv['total_size_gb']} GB / 用时 {inv.get('duration_ms')} ms")
    roots_info = inv.get("roots") or []
    if roots:
        print("注意：--roots 局部扫描会覆盖全量扫描缓存")
    if roots_info:
        print("扫描根目录:")
        for root in roots_info:
            if isinstance(root, dict):
                label = f"{root.get('path')} [{root.get('origin') or 'default'}]"
                if root.get("disk"):
                    disk = root["disk"]
                    label += f"（可用 {disk.get('free_gb')} GB）"
            else:
                label = str(root)
            print(f"  · {label}")
    else:
        print("扫描根目录: 未配置（可设置 LAH_MODEL_ROOTS 或在 local_overrides.json 写 model_roots）")
    for err in inv.get("errors") or []:
        print(f"警告: {err}")
    if inv.get("truncated"):
        print(f"注意：扫描结果超过上限，已按体积保留最大的 {inv['count']} 项（可缩小根目录范围或清理无关文件）")
    print("分类:", ", ".join(f"{k}={v}" for k, v in sorted(inv.get("by_category", {}).items())))
    print(f"命中目录模型: {len(inv.get('installed_models') or [])} 个")
    for m in inv.get("installed_models") or []:
        print(f"  ✓ {m['model_name']}  ({m['local_size_gb']} GB, {len(m['matched_files'])} 个文件)")
    if inv.get("unmatched_count"):
        print(f"未匹配条目: {inv['unmatched_count']} 个（前 10 项）")
        for item in (inv.get("unmatched") or [])[:10]:
            print(f"  · {item['name']}  {item['size_gb']} GB  [{item['category']}]")
    if inv.get("count", 0) == 0:
        print(
            "提示：没有扫描到任何模型条目。请用环境变量 LAH_MODEL_ROOTS 或 "
            "~/.local-ai-hub/local_overrides.json 的 model_roots 配置模型目录，"
            "也可运行 `local-ai-hub scan --roots <目录>` 指定目录（结果会写入本地缓存）。"
        )
    return 0


def cmd_tiers(args: argparse.Namespace) -> int:
    svc = HubService(paths=AppPaths.resolve(data_dir=args.data_dir) if args.data_dir else None)
    data = svc.tier(args.tier) if args.tier else svc.tiers()
    if args.json:
        _print_json(data)
        return 0
    plans = [data] if args.tier else data["tiers"]
    for plan in plans:
        tier = plan["tier"]
        summary = plan["summary"]
        print(f"\n【{tier['name']} · {tier['english']}】{tier.get('tagline') or ''}")
        print(f"  策略: {tier.get('strategy')}  风险: {tier.get('risk')}  耗时: {tier.get('latency')}")
        print(
            f"  覆盖: {summary['covered_categories']}/{summary['category_count']} 类 · "
            f"合计 {summary['total_model_size_gb']} GB · 本机就绪 {summary['local_ready_count']} 项"
        )
        basis = summary.get("planning_basis") or {}
        if basis:
            print(f"  规划基准: {basis.get('ram_note')}；{basis.get('disk_note')}")
        for cat in plan["categories"]:
            primary = cat.get("primary")
            if primary:
                m = primary["model"]
                fit = primary["fit"]
                local = " [本机已有]" if primary["installed"] else ""
                print(f"  - {cat['name']}: {m['name']} ({m['quant']}, {m['size_gb']} GB) · {fit['fit_label']}{local}")
                for warning in fit.get("warnings") or []:
                    print(f"      ! {warning}")
            else:
                print(f"  - {cat['name']}: {cat.get('note') or '暂无满足条件的模型'}")
        for warning in summary.get("warnings") or []:
            print(f"  ! {warning}")
    return 0


def cmd_models(args: argparse.Namespace) -> int:
    svc = HubService(paths=AppPaths.resolve(data_dir=args.data_dir) if args.data_dir else None)
    data = svc.list_models(category=args.category, query=args.query, tier=args.tier, installed_only=args.installed_only)
    if args.json:
        _print_json(data)
        return 0
    print(f"目录 v{data['catalog_version']}（{data['catalog_updated_at']}）· {data['count']} 个模型")
    for m in data["models"]:
        flags = []
        if m["installed"]:
            flags.append("本机")
        if m.get("is_new"):
            flags.append("NEW")
        fit = m["fit"]
        print(
            f"  {m['id']:<28} {m['category']:<7} {m['size_gb']:>5} GB "
            f"{m['release']:<8} {m['quant']:<28} {fit['fit_label']:<12} {' '.join(flags)}"
        )
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    svc = HubService(paths=AppPaths.resolve(data_dir=args.data_dir) if args.data_dir else None)
    result = svc.sync_catalog(force=args.force)
    if args.json:
        _print_json(result)
    else:
        print(f"[{result['status']}] {result['message']}")
        print(f"本地目录 v{result.get('local_version')} · 远程 v{result.get('remote_version', '-')}")
    return 0 if result["status"] in {"updated", "up_to_date", "stale", "not_configured"} else 1


def cmd_catalog_reset(args: argparse.Namespace) -> int:
    svc = HubService(paths=AppPaths.resolve(data_dir=args.data_dir) if args.data_dir else None)
    result = svc.reset_remote_catalog()
    if args.json:
        _print_json(result)
    else:
        print(f"[{result['status']}] {result['message']}")
        print(f"当前目录 v{result.get('local_version')}（来源：{result.get('catalog_source')}）")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    svc = HubService(paths=AppPaths.resolve(data_dir=args.data_dir) if args.data_dir else None)
    if args.scan:
        svc.scan_local()
    out = svc.write_plan(args.output, redact=not args.raw)
    if args.raw:
        print(f"已导出完整配置方案（未脱敏，含主机名与绝对路径）：{out}")
    else:
        print(f"已导出脱敏配置方案（主机名/绝对路径已替换为 basename；--raw 可导出完整内容）：{out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="local-ai-hub", description=f"{APP_NAME} — 本地 AI 模型四档位配置管家")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {APP_VERSION}")
    parser.add_argument("--data-dir", default=None, help="运行时数据目录（默认 ~/.local-ai-hub）")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("serve", help="启动 Web 服务与深色控制台")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--log-level", default="info")
    p.add_argument(
        "--allow-host",
        action="append",
        default=[],
        help="允许的 Host 头（绑定非回环地址时必填，可重复；不支持通配符；仅防 DNS rebinding，不是访问控制）",
    )
    p.add_argument(
        "--token",
        default=None,
        help=(
            "可选 API 访问令牌；推荐用环境变量 LAH_API_TOKEN（命令行参数会出现在进程列表）。"
            "启用后 /api/*（除 /api/health）需携带 Bearer 令牌"
        ),
    )
    p.add_argument(
        "--scan",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="启动后在后台扫描一次本机模型（默认开启；--no-scan 关闭）",
    )
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("doctor", help="检测硬件与本机工具链")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("scan", help="扫描本机模型目录并匹配目录")
    p.add_argument("--json", action="store_true")
    p.add_argument("--roots", nargs="*", default=None, help="手动指定模型根目录")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("tiers", help="输出四档位配置方案")
    p.add_argument("--tier", choices=list(TIER_IDS), default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_tiers)

    p = sub.add_parser("models", help="列出模型目录")
    p.add_argument("--category", choices=list(CATEGORY_IDS), default=None)
    p.add_argument("--query", default=None)
    p.add_argument("--tier", choices=list(TIER_IDS), default=None)
    p.add_argument("--installed-only", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_models)

    p = sub.add_parser("sync", help="从 Supabase 拉取最新模型目录")
    p.add_argument("--force", action="store_true", help="版本相同时仍用远程覆盖（禁止回滚到旧版本）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_sync)

    catalog_parser = sub.add_parser("catalog", help="管理目录缓存")
    catalog_sub = catalog_parser.add_subparsers(dest="catalog_command", required=True)
    reset_parser = catalog_sub.add_parser("reset", help="删除远程目录缓存并恢复内置目录")
    reset_parser.add_argument("--json", action="store_true")
    reset_parser.add_argument("--data-dir", dest="data_dir", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    reset_parser.set_defaults(func=cmd_catalog_reset)

    p = sub.add_parser("export", help="导出 JSON 配置方案（默认脱敏）")
    p.add_argument("--output", default="local-ai-hub-plan.json")
    p.add_argument("--scan", action="store_true")
    p.add_argument("--raw", action="store_true", help="导出未脱敏的完整内容（含主机名与绝对路径）")
    p.set_defaults(func=cmd_export)
    # Accept --data-dir either before or after the subcommand without letting
    # a subparser default overwrite an explicit top-level value.
    for p in sub.choices.values():
        p.add_argument("--data-dir", dest="data_dir", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging()
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
