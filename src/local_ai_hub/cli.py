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


def cmd_onboard(args: argparse.Namespace) -> int:
    """Terminal interface to the first-run environment onboarding wizard."""

    from .lifecycle_bridge import build_lifecycle_container

    svc = HubService(paths=AppPaths.resolve(data_dir=args.data_dir) if args.data_dir else None)
    container = build_lifecycle_container(svc.paths)
    try:
        ob = container.onboarding
        action = args.onboard_command or "report"
        if action == "state":
            state = ob.state()
            if args.json:
                _print_json(state)
                return 0
            print(
                f"引导状态: {state['status']} · 路线: {state['route_id'] or '-'} · "
                f"步骤: {state['step']}/{state['total_steps']}"
            )
            for title in state.get("steps") or []:
                print(f"  - {title}")
            return 0
        if action == "reset":
            state = ob.reset()
            if args.json:
                _print_json(state)
            else:
                print("已重置环境引导记录（不会卸载任何模型）。")
            return 0
        if action == "routes":
            routes = ob.routes()
            if args.json:
                _print_json(routes)
                return 0
            for route in routes:
                cov = route.get("coverage") or {}
                star = "★" if route.get("recommended") else " "
                print(
                    f"{star} {route.get('id'):<12} {route.get('name'):<16} "
                    f"本机覆盖 {cov.get('ready')}/{cov.get('total')}"
                    f"（必需 {cov.get('required_ready')}/{cov.get('required_total')}）  {route.get('tagline') or ''}"
                )
            return 0
        if action == "plan":
            if not args.route:
                raise ValueError("plan 需要 --route <路线 id>；可选：drama / text-coding / media / light / custom")
            plan = ob.plan(args.route)
            if args.json:
                _print_json(plan)
                return 0
            print(f"路线：{(plan.get('route') or {}).get('name')}（{args.route}）")
            for comp in plan.get("components") or []:
                req = "必需" if comp.get("required") else "可选"
                selected = (comp.get("selected") or {}).get("label") or "—"
                print(f"  [{comp.get('status'):<11}] {comp.get('title'):<10} {req}  → {selected}")
                if comp.get("note"):
                    print(f"                {comp.get('note')}")
            totals = plan.get("totals") or {}
            print(
                f"合计：已就绪 {totals.get('ready')} · 需部署 {totals.get('deploy')} · "
                f"需下载约 {totals.get('download_gb')} GB"
                f" · 预计 {totals.get('eta_minutes')} 分钟 · 目标盘剩余 {totals.get('disk_free_gb')} GB"
            )
            for warning in plan.get("warnings") or []:
                print(f"  ! {warning}")
            return 0
        if action == "deploy":
            if not args.route:
                raise ValueError("deploy 需要 --route <路线 id>；可选：drama / text-coding / media / light / custom")
            ob.set_route(args.route)
            result = ob.deploy(args.route)
            if args.json:
                _print_json(result)
                return 0
            created = result.get("created") or []
            print(f"已创建 {len(created)} 个部署任务：")
            for item in created:
                print(
                    f"  + {item.get('component_title')}：{item.get('model_name')}"
                    f"（任务 {item.get('deployment_id')}）"
                )
            for item in result.get("skipped") or []:
                print(f"  = 跳过 {item.get('name')}：{item.get('reason')}")
            for item in result.get("errors") or []:
                print(f"  ! 失败 {item.get('name')}：{item.get('error')}")
            return 0

        # default: report — hardware + tools + annotated local assets
        detected = ob.detect(refresh=args.refresh)
        if args.json:
            _print_json(detected)
            return 0
        hw = detected.get("hardware") or {}
        print("=== 硬件 ===")
        print(
            f"显卡: {hw.get('gpu_name') or '未检测到'} · 显存 {hw.get('vram_total_gb')} GB"
            f"（空闲 {hw.get('vram_free_gb')} GB）"
            f" · 内存 {hw.get('ram_total_gb')} GB · 档位 {hw.get('tier_label')}"
        )
        print("\n=== 工具链 ===")
        for tool in detected.get("tools") or []:
            mark = "✓" if tool.get("status") == "ready" else "✗"
            tool_name = tool.get("name") or tool.get("id")
            tool_place = tool.get("path") or tool.get("detail") or ""
            print(f"  {mark} {str(tool_name):<20} {tool.get('role') or ''}  {tool_place}")
        print("\n=== 已发现的本机模型与组件 ===")
        for model in detected.get("models") or []:
            print(
                f"  [{model.get('category'):<9}] {model.get('name'):<44} "
                f"{model.get('size_gb')} GB  {model.get('role')}"
            )
            if model.get("description"):
                print(f"              {model.get('description')}")
        totals = detected.get("totals") or {}
        print(
            f"\n共 {totals.get('models')} 项（可独立运行 {totals.get('standalone_models')} 项）· "
            f"合计 {totals.get('size_gb')} GB · 工具就绪 {totals.get('tools_ready')}/{totals.get('tools_total')}"
        )
        return 0
    finally:
        container.close()


def _parse_kv_list(items: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in items or []:
        if "=" not in raw:
            raise ValueError(f"环境变量需写成 KEY=VALUE：{raw}")
        key, value = raw.split("=", 1)
        if not key.strip():
            raise ValueError(f"环境变量名为空：{raw}")
        out[key.strip()] = value
    return out


def _fmt_probe(result: dict[str, Any]) -> str:
    if result.get("ok"):
        return (
            f"✓ {result.get('server_id')}：{result.get('server_name') or ''} {result.get('server_version') or ''}"
            f" · {result.get('transport')} {result.get('url') or result.get('command') or ''}"
            f" · {result.get('tools_count')} 个工具 · {result.get('elapsed_ms')} ms"
        )
    return f"✗ {result.get('server_id')}：{result.get('error') or '连接失败'}"


def cmd_external_mcp(args: argparse.Namespace) -> int:
    """Terminal interface for the external (upstream) MCP server bridge, e.g. blender-mcp."""

    from .lifecycle_bridge import build_lifecycle_container

    svc = HubService(paths=AppPaths.resolve(data_dir=args.data_dir) if args.data_dir else None)
    container = build_lifecycle_container(svc.paths)
    try:
        ext = container.external_mcp
        action = args.ext_command or "list"
        if action == "list":
            ov = ext.overview()
            if args.json:
                _print_json(ov)
                return 0
            counts = ov.get("counts") or {}
            ports = ov.get("ports") or {}
            print(
                f"外部 MCP 服务器 {counts.get('servers', 0)} 个"
                f"（启用 {counts.get('enabled', 0)} · 在线 {counts.get('online', 0)}）"
                f" · 已暴露工具 {counts.get('tools', 0)} 个 · 工具名前缀 {ov.get('tool_prefix')}"
            )
            print(
                f"本机端口：blender-mcp HTTP 桥 8765 {'✓ 监听中' if ports.get('http_bridge') else '✗ 未监听'}"
                f" · Blender addon 9876 {'✓ 监听中' if ports.get('blender_socket') else '✗ 未监听'}"
            )
            for server in ov.get("servers") or []:
                probe = server.get("last_probe") or {}
                print(
                    f"  [{server.get('status')}] {server.get('id')} · {server.get('name')} · "
                    f"transport={server.get('transport')} · 工具 {server.get('tools_count')}"
                )
                print(f"      {server.get('url') or server.get('command') or '-'}")
                if probe.get("error"):
                    print(f"      上次探测失败：{probe.get('error')}")
            if not ov.get("servers"):
                print("  暂无登记。运行 `local-ai-hub external-mcp discover` 自动发现本机 blender-mcp。")
            return 0
        if action == "discover":
            result = ext.discover()
            probed: list[dict[str, Any]] = []
            if not args.no_probe:
                targets = [str(a.get("id")) for a in result.get("added") or []] + list(result.get("updated") or [])
                for sid in targets:
                    probed.append(ext.probe(sid))
            if args.json:
                _print_json({"discover": result, "probed": probed})
                return 0
            added = result.get("added") or []
            updated = result.get("updated") or []
            print(f"发现 {len(added)} 个新服务器，刷新 {len(updated)} 个已有预设。")
            for item in added:
                print(f"  + 新增 {item.get('id')} · {item.get('name')}（transport={item.get('transport')}）")
            for sid in updated:
                print(f"  ~ 刷新 {sid}")
            for probe in probed:
                print("  " + _fmt_probe(probe))
            if not added and not updated:
                print("  未发现本机 blender-mcp（可用 external-mcp add 手动登记 HTTP / SSE / stdio 服务器）。")
            return 0
        if action == "ports":
            ports = ext.ports()
            candidates = ext.local_candidates()
            if args.json:
                _print_json({"ports": ports, "local_candidates": candidates})
                return 0
            print(f"blender-mcp HTTP 桥 8765：{'监听中' if ports.get('http_bridge') else '未监听'}")
            print(f"Blender addon socket 9876：{'监听中' if ports.get('blender_socket') else '未监听'}")
            for cand in candidates:
                print(f"本机预设：{cand.get('id')} · {cand.get('name')} · {cand.get('url') or cand.get('command')}")
            return 0
        if action == "probe":
            if args.server:
                single = ext.probe(args.server)
                if args.json:
                    _print_json(single)
                    return 0
                print(_fmt_probe(single))
                if single.get("ok"):
                    for tool in ext.list_tools(args.server):
                        print(f"  - {tool.get('qualified_name')}：{(tool.get('description') or '')[:90]}")
                return 0 if single.get("ok") else 1
            results = ext.probe_all()
            if args.json:
                _print_json(results)
                return 0
            for item in results:
                print(_fmt_probe(item))
            return 0 if all(r.get("ok") for r in results) else 1
        if action == "tools":
            tools = ext.list_tools(args.server or None)
            if args.json:
                _print_json(tools)
                return 0
            if not tools:
                print("没有缓存的工具。先运行 `local-ai-hub external-mcp probe --server <id>` 或 discover。")
            for tool in tools:
                flag = " [已屏蔽]" if tool.get("blocked") else ""
                print(f"  {tool.get('qualified_name')}{flag}")
                if tool.get("description"):
                    print(f"      {tool.get('description')[:110]}")
            return 0
        if action == "add":
            payload = {
                "id": args.id or "",
                "name": args.name,
                "transport": args.transport,
                "url": args.url or "",
                "command": args.command or "",
                "args": args.arg or [],
                "env": _parse_kv_list(args.env),
                "cwd": args.cwd or "",
            }
            entry = ext.add_server(payload)
            result = ext.probe(str(entry["id"])) if not args.no_probe else None
            if args.json:
                _print_json({"server": entry, "probe": result})
                return 0
            print(
                f"已登记外部 MCP 服务器：{entry.get('id')} · {entry.get('name')}"
                f"（transport={entry.get('transport')}）"
            )
            if result is not None:
                print("  " + _fmt_probe(result))
            return 0
        if action == "remove":
            if not args.server:
                raise ValueError("remove 需要 --server <id>")
            removed = ext.remove_server(args.server)
            if args.json:
                _print_json(removed)
            else:
                print(f"已移除外部 MCP 服务器登记：{removed.get('removed')}（不影响外部程序本身）")
            return 0
        if action in {"enable", "disable"}:
            if not args.server:
                raise ValueError(f"{action} 需要 --server <id>")
            entry = ext.set_enabled(args.server, action == "enable")
            if args.json:
                _print_json(entry)
            else:
                print(f"外部 MCP 服务器 {entry.get('id')} 已{'启用' if action == 'enable' else '停用'}")
            return 0
        if action == "block":
            if not args.server:
                raise ValueError("block 需要 --server <id>")
            entry = ext.set_blocked_tools(args.server, args.tools or [])
            if args.json:
                _print_json(entry)
            else:
                blocked = entry.get("blocked_tools") or []
                print(
                    f"外部 MCP 服务器 {entry.get('id')} 屏蔽工具："
                    f"{', '.join(blocked) if blocked else '（无，全部放行）'}"
                )
            return 0
        if action == "call":
            if not args.server or not args.tool:
                raise ValueError("call 需要 --server <id> 与 --tool <工具名>")
            arguments: dict[str, Any] = {}
            if args.arguments:
                parsed = json.loads(args.arguments)
                if not isinstance(parsed, dict):
                    raise ValueError("--arguments 必须是 JSON 对象，例如 '{\"code\":\"print(1)\"}'")
                arguments = parsed
            result = ext.call_tool(args.server, args.tool, arguments)
            if args.json:
                _print_json(result)
            else:
                print(result.get("text") or json.dumps(result, ensure_ascii=False, default=str)[:2000])
                if result.get("is_error"):
                    return 1
            return 0
        raise ValueError(f"未知的 external-mcp 子命令：{action}")
    finally:
        container.close()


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

    p = sub.add_parser("onboard", help="环境引导向导：本机 AI 资产体检、路线、组件计划与部署")
    p.add_argument(
        "onboard_command",
        nargs="?",
        choices=["report", "routes", "plan", "deploy", "state", "reset"],
        default="report",
        help="report（默认）=硬件+工具+模型用途说明；routes=可选路线；plan=路线组件计划；deploy=部署缺失组件；state=当前引导状态；reset=重置引导",
    )
    p.add_argument("--route", default=None, help="路线 id（drama / text-coding / media / light / custom）")
    p.add_argument("--refresh", action="store_true", help="忽略缓存，重新扫描本机")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_onboard)

    p = sub.add_parser("external-mcp", help="外部 MCP 服务器（上游工具桥接，如 blender-mcp）：发现、探测、登记与调用")
    p.add_argument(
        "ext_command",
        nargs="?",
        choices=["list", "discover", "ports", "probe", "tools", "add", "remove", "enable", "disable", "block", "call"],
        default="list",
        help=(
            "list（默认）=查看登记与端口；discover=自动发现本机 blender-mcp 并探测；probe=重新探测；"
            "tools=列出工具；add/remove/enable/disable/block=管理登记；call=调用外部工具"
        ),
    )
    p.add_argument("--server", default=None, help="服务器 id（如 blender）")
    p.add_argument("--tool", default=None, help="外部工具原始名称（如 get_scene_info）")
    p.add_argument(
        "--arguments",
        default=None,
        help="调用参数 JSON 对象，如 '{\"code\":\"import bpy; print(len(bpy.data.objects))\"}'",
    )
    p.add_argument("--id", default=None, help="add 时指定服务器 id（默认按名称生成）")
    p.add_argument("--name", default=None, help="add 时服务器显示名")
    p.add_argument(
        "--transport",
        choices=["http", "sse", "stdio", "auto"],
        default="http",
        help="add 时传输方式（默认 http）",
    )
    p.add_argument("--url", default=None, help="add 时 HTTP/SSE 服务地址（如 http://127.0.0.1:8765/mcp）")
    p.add_argument("--command", default=None, help="add 时 stdio 启动命令（如 python）")
    p.add_argument(
        "--arg",
        action="append",
        default=[],
        help="add 时 stdio 命令参数（可重复，如 --arg -m --arg blender_mcp）",
    )
    p.add_argument("--env", action="append", default=[], help="add 时 stdio 环境变量 KEY=VALUE（可重复）")
    p.add_argument("--cwd", default=None, help="add 时 stdio 工作目录")
    p.add_argument("--tools", nargs="*", default=None, help="block 时要屏蔽的外部工具名列表（留空表示解除全部屏蔽）")
    p.add_argument("--no-probe", action="store_true", help="discover / add 后不立即连接探测")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_external_mcp)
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
