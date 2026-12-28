"""CLI sub-commands for the v0.22.0 feedback center.

Registered into the main parser by :func:`register` (wired up by the CLI owner
in ``cli.py``). State lives under the resolved data directory through
:class:`local_ai_hub.service.HubService.feedback`; offline-first, no network is
required for submitting / listing / triaging / reporting local tickets.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from pathlib import Path
from typing import Any

from .config import AppPaths
from .feedback.models import LIMITS, TYPE_IDS, FeedbackError
from .service import HubService


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _resolve_service(data_dir: Any) -> HubService:
    paths = AppPaths.resolve(data_dir=data_dir) if data_dir else None
    # 短生命周期 CLI：不启动后台目录同步 / 轮询线程。
    return HubService(paths=paths, background_sync=False)


def _render_triage_text(result: dict[str, Any]) -> str:
    items = result.get("items") or []
    lines = [
        f"分拣结果：共 {result.get('total', 0)} 条，保留 {result.get('kept', 0)} 条，"
        f"剔除 {result.get('dropped', 0)} 条，重复 {result.get('duplicate_count', 0)} 条"
    ]
    for item in items[:20]:
        lines.append(
            f"  {item.get('ticket')} · {item.get('priority') or '-'} · 分值 {item.get('value_score', 0)} "
            f"· 模块 {item.get('module') or '-'} · {item.get('summary') or ''}"
        )
    top = items[:3]
    if top:
        lines.append("Top 待办：")
        for item in top:
            title = item.get("summary") or item.get("title") or ""
            lines.append(f"  - {item.get('ticket')}：{title}")
    return "\n".join(lines)


# ------------------------------------------------------------------- handlers
def _cmd_list(fb: Any, args: argparse.Namespace) -> int:
    data = fb.list_tickets(status=args.status, query=args.query, limit=args.limit)
    if args.json:
        _print_json(data)
        return 0
    items = data.get("items") or []
    print(f"共 {data.get('total', len(items))} 条反馈（后端 {data.get('backend')}）")
    for item in items:
        print(
            f"  {item.get('ticket')} · [{item.get('status_label') or item.get('status')}] "
            f"{item.get('title')} · {item.get('type_label') or item.get('type')}"
        )
    outbox = data.get("outbox") or []
    if outbox:
        print(f"待发送暂存 {len(outbox)} 条：")
        for item in outbox:
            print(f"  · {item.get('outbox_id')} · {item.get('title')} · {item.get('type_label') or item.get('type')}")
    if not items and not outbox:
        print("暂无反馈记录。")
    return 0


def _cmd_show(fb: Any, args: argparse.Namespace) -> int:
    record = fb.get_ticket(args.ticket)
    if args.json:
        _print_json(record)
        return 0
    print(f"工单 {record.get('ticket')} · {record.get('status_label')} · {record.get('type_label')}")
    print(f"标题：{record.get('title')}")
    print(f"描述：{record.get('description')}")
    if record.get("repro_steps"):
        print(f"复现步骤：{record['repro_steps']}")
    if record.get("expected"):
        print(f"期望结果：{record['expected']}")
    if record.get("actual"):
        print(f"实际结果：{record['actual']}")
    if record.get("fix_version"):
        print(f"修复版本：{record['fix_version']}")
    events = record.get("events") or []
    if events:
        print("处理记录：")
        for ev in events:
            note = ev.get("note") or ev.get("to_status") or ev.get("kind") or ""
            print(f"  [{ev.get('at')}] {ev.get('actor')}: {note}")
    return 0


def _cmd_submit(fb: Any, args: argparse.Namespace) -> int:
    payload: dict[str, Any] = {
        "type": args.type,
        "title": args.title,
        "description": args.description,
        "source": "cli",
        "include_logs": not args.no_logs,
    }
    if args.steps:
        payload["repro_steps"] = args.steps
    if args.expected:
        payload["expected"] = args.expected
    if args.actual:
        payload["actual"] = args.actual
    if args.contact:
        payload["allow_contact"] = True
        payload["contact"] = args.contact

    attach_paths = getattr(args, "attach", None)
    if attach_paths:
        items: list[dict[str, Any]] = []
        max_count = int(LIMITS["attachments_max"])
        max_size = int(LIMITS["attachment_size_max"])
        for raw_path in attach_paths:
            path = Path(raw_path)
            if not path.is_file():
                print(f"错误：附件「{raw_path}」不存在或不是文件", file=sys.stderr)
                return 1
            try:
                size = path.stat().st_size
            except OSError as exc:
                print(f"错误：无法读取附件「{path.name}」：{exc}", file=sys.stderr)
                return 1
            if size > max_size:
                print(f"附件「{path.name}」超过 10MB 上限，请精简后再试", file=sys.stderr)
                return 1
            if len(items) >= max_count:
                print(f"错误：最多只能添加 {max_count} 个附件", file=sys.stderr)
                return 1
            try:
                data = path.read_bytes()
            except OSError as exc:
                print(f"错误：无法读取附件「{path.name}」：{exc}", file=sys.stderr)
                return 1
            items.append(
                {
                    "name": path.name,
                    "size": len(data),
                    "content_b64": base64.b64encode(data).decode("ascii"),
                }
            )
        payload["attachments"] = items

    try:
        result = fb.submit(payload)
    except FeedbackError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    if args.json:
        _print_json(result)
        return 0
    if result.get("queued"):
        print(f"已暂存本机：{result.get('status_label')}（工单 {result.get('ticket') or '待分配'}）")
    else:
        print(f"已提交反馈：{result.get('ticket')} · {result.get('status_label')}")
    return 0


def _cmd_triage(fb: Any, args: argparse.Namespace) -> int:
    result = fb.triage(use_llm=args.use_llm)
    if args.output:
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        if args.json:
            target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            target.write_text(_render_triage_text(result), encoding="utf-8")
        print(f"分拣结果已写入：{target}")
        return 0
    if args.json:
        _print_json(result)
        return 0
    print(_render_triage_text(result))
    return 0


def _cmd_report(fb: Any, args: argparse.Namespace) -> int:
    content = fb.report(args.format)
    if args.output:
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        print(f"报告已写入：{target}")
        return 0
    print(content)
    return 0


def _cmd_set_status(fb: Any, args: argparse.Namespace) -> int:
    result = fb.set_status(args.ticket, args.status, note=args.note or "", fix_version=args.fix_version or "")
    if args.json:
        _print_json(result)
        return 0
    print(f"已更新 {result.get('ticket')} 状态为 {result.get('status_label')}")
    return 0


def _cmd_config(fb: Any, args: argparse.Namespace) -> int:
    if args.test:
        health = fb.remote_health()
        if args.json:
            _print_json(health)
            return 0 if health.get("ok") else 1
        prefix = "连接成功" if health.get("ok") else "连接失败"
        print(f"{prefix}：{health.get('message') or ''}")
        return 0 if health.get("ok") else 1
    patch: dict[str, Any] = {}
    if args.backend:
        patch["backend"] = args.backend
    if args.remote_url is not None:
        patch["remote_url"] = args.remote_url
    if args.supabase_url is not None:
        patch["supabase_url"] = args.supabase_url
    if args.supabase_anon_key is not None:
        patch["supabase_anon_key"] = args.supabase_anon_key
    if args.timeout is not None:
        patch["timeout_seconds"] = args.timeout
    if args.log_lines is not None:
        patch["log_lines"] = args.log_lines
    result = fb.update_config(patch) if patch else fb.public_config()
    if args.json:
        _print_json(result)
        return 0
    backend_label = "自建服务" if result.get("backend") == "remote" else "本机数据库"
    print(f"后端：{result.get('backend')}（{backend_label}）")
    if result.get("remote_url"):
        print(f"服务地址：{result.get('remote_url')}")
    print(f"超时：{result.get('timeout_seconds')} 秒 · 附带日志 {result.get('log_lines')} 行")
    return 0


def _cmd_account(fb: Any, args: argparse.Namespace) -> int:
    status = fb.account_status()
    if args.json:
        _print_json(status)
        return 0
    if status.get("bound"):
        print(f"已绑定 {status.get('provider_label')} · {status.get('display_name') or ''}")
    else:
        print("当前未绑定账号（可匿名提交反馈）")
    return 0


def _cmd_unbind(fb: Any, _args: argparse.Namespace) -> int:
    fb.unbind_account()
    print("已解除账号绑定")
    return 0


def _cmd_serve(fb: Any, args: argparse.Namespace) -> int:
    try:
        from .feedback.server import FeedbackServerConfig, create_feedback_app
        from .feedback.store import FeedbackStore
    except ImportError:
        print("错误：独立反馈服务模块尚未落地，暂不能启动服务端。", file=sys.stderr)
        return 1
    admin_token = os.environ.get("LAH_FEEDBACK_ADMIN_TOKEN", "").strip()
    if not admin_token:
        print("提醒：未配置管理员令牌 LAH_FEEDBACK_ADMIN_TOKEN，管理接口将不可用（仅对外提交端点开放）。")
    db_path = args.db or str(Path(fb.data_dir) / "feedback.db")
    store = FeedbackStore(db_path)
    # 从服务端环境变量读取全部配置（管理员令牌 / OAuth / 分拣模型 / 限流等）。
    config = FeedbackServerConfig.from_env(db_path=db_path)
    if args.host != "127.0.0.1" or args.port != 8790:
        config.public_url = f"http://{args.host}:{args.port}"
    if not config.state_secret and not config.admin_token:
        print("提醒：未配置 LAH_FEEDBACK_STATE_SECRET / LAH_FEEDBACK_ADMIN_TOKEN，账号绑定与管理接口将不可用。")
    app = create_feedback_app(store, config)
    import uvicorn

    print(f"反馈服务启动：http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def _cmd_llm(fb: Any, args: argparse.Namespace) -> int:
    patch: dict[str, Any] = {}
    if args.base_url is not None:
        patch["base_url"] = args.base_url
    if args.model is not None:
        patch["model"] = args.model
    if args.api_key is not None:
        patch["api_key"] = args.api_key
    if args.clear_key:
        patch["clear_api_key"] = True
    if args.enable:
        patch["enabled"] = True
    elif args.disable:
        patch["enabled"] = False
    result = fb.update_llm_config(patch) if patch else fb.llm_config()
    if args.json:
        _print_json(result)
        return 0
    print(f"分拣模型：{'启用' if result.get('enabled') else '未启用'}")
    print(f"地址：{result.get('base_url') or '-'} · 模型：{result.get('model') or '-'}")
    masked = result.get("api_key_masked")
    if masked:
        print(f"API Key：{masked}")
    return 0


def cmd_feedback(args: argparse.Namespace) -> int:
    """Entry point wired to the ``feedback`` sub-command."""

    fb = _resolve_service(getattr(args, "data_dir", None)).feedback
    action = getattr(args, "feedback_command", None) or "list"
    handlers = {
        "list": _cmd_list,
        "show": _cmd_show,
        "submit": _cmd_submit,
        "triage": _cmd_triage,
        "report": _cmd_report,
        "set-status": _cmd_set_status,
        "config": _cmd_config,
        "account": _cmd_account,
        "unbind": _cmd_unbind,
        "serve": _cmd_serve,
        "llm": _cmd_llm,
    }
    handler = handlers.get(action)
    if handler is None:
        raise FeedbackError(f"未知的反馈子命令：{action}")
    return handler(fb, args)


def register(sub: Any) -> None:
    """Add the ``feedback`` top-level sub-parser to ``sub``."""

    p = sub.add_parser("feedback", help="反馈中心：提交/查看反馈、分拣报告、账号绑定与分拣模型配置")
    fsub = p.add_subparsers(dest="feedback_command", required=True)

    sp = fsub.add_parser("list", help="列出反馈工单（可按状态/关键词过滤）")
    sp.add_argument("--status", default=None, help="按状态过滤")
    sp.add_argument("--query", default=None, help="按标题/描述关键词过滤")
    sp.add_argument("--limit", type=int, default=200, help="返回条数上限")
    sp.add_argument("--json", action="store_true", help="以 JSON 输出")
    sp.set_defaults(func=cmd_feedback)

    sp = fsub.add_parser("show", help="查看工单详情")
    sp.add_argument("ticket", help="工单编号，如 FB-20261226-A1B2C3")
    sp.add_argument("--json", action="store_true", help="以 JSON 输出")
    sp.set_defaults(func=cmd_feedback)

    sp = fsub.add_parser("submit", help="提交一条反馈")
    sp.add_argument("--title", required=True, help="标题（4–80 字）")
    sp.add_argument("--description", required=True, help="详细描述（6–4000 字）")
    sp.add_argument("--type", choices=list(TYPE_IDS), default="bug", help="反馈类型")
    sp.add_argument("--steps", default=None, help="复现步骤")
    sp.add_argument("--expected", default=None, help="期望结果")
    sp.add_argument("--actual", default=None, help="实际结果")
    sp.add_argument("--contact", default=None, help="联系方式（需允许联系才会保留）")
    sp.add_argument("--no-logs", action="store_true", help="不附带脱敏日志摘要")
    sp.add_argument(
        "--attach",
        action="append",
        default=None,
        help="附加真实文件（可重复，最多 3 个，单个 ≤10MB；文本日志自动脱敏）",
    )
    sp.add_argument("--json", action="store_true", help="以 JSON 输出")
    sp.set_defaults(func=cmd_feedback)

    sp = fsub.add_parser("triage", help="自动分拣：规则聚类 + 可选 LLM 打分")
    sp.add_argument("--use-llm", action="store_true", help="调用已配置的 LLM 分拣（未配置时降级启发式）")
    sp.add_argument("--output", default=None, help="结果写入文件路径（省略则输出到终端）")
    sp.add_argument("--json", action="store_true", help="以 JSON 输出完整分拣结果")
    sp.set_defaults(func=cmd_feedback)

    sp = fsub.add_parser("report", help="生成分拣价值报告")
    sp.add_argument("--format", choices=["markdown", "json"], default="markdown", help="报告格式")
    sp.add_argument("--output", default=None, help="报告写入文件路径（省略则输出到终端）")
    sp.set_defaults(func=cmd_feedback)

    sp = fsub.add_parser("set-status", help="更新工单状态（维护者）")
    sp.add_argument("ticket", help="工单编号")
    sp.add_argument("status", help="目标状态，如 fixed / in_progress / declined")
    sp.add_argument("--fix-version", dest="fix_version", default=None, help="修复版本号")
    sp.add_argument("--note", default=None, help="处理说明")
    sp.add_argument("--json", action="store_true", help="以 JSON 输出")
    sp.set_defaults(func=cmd_feedback)

    sp = fsub.add_parser("config", help="反馈服务设置：后端 / 自建地址 / Supabase / 超时 / 日志行数")
    sp.add_argument(
        "--backend",
        choices=["local", "remote", "supabase"],
        default=None,
        help="后端：本机数据库、自建服务或 Supabase 云端",
    )
    sp.add_argument("--remote-url", dest="remote_url", default=None, help="自建服务地址（http:// 或 https://）")
    sp.add_argument("--supabase-url", dest="supabase_url", default=None, help="Supabase 项目地址（https://）")
    sp.add_argument(
        "--supabase-anon-key",
        dest="supabase_anon_key",
        default=None,
        help="公开的 anon / publishable key，绝不填写 service_role / secret key",
    )
    sp.add_argument("--timeout", type=int, default=None, help="请求超时秒数（2–30）")
    sp.add_argument("--log-lines", dest="log_lines", type=int, default=None, help="附带日志行数（10–200）")
    sp.add_argument("--test", action="store_true", help="测试后端连通性")
    sp.add_argument("--json", action="store_true", help="以 JSON 输出")
    sp.set_defaults(func=cmd_feedback)

    sp = fsub.add_parser("account", help="查看当前绑定账号")
    sp.add_argument("--json", action="store_true", help="以 JSON 输出")
    sp.set_defaults(func=cmd_feedback)

    sp = fsub.add_parser("unbind", help="解除当前账号绑定")
    sp.set_defaults(func=cmd_feedback)

    sp = fsub.add_parser("serve", help="启动独立反馈服务端（自建后端）")
    sp.add_argument("--host", default="127.0.0.1", help="监听地址")
    sp.add_argument("--port", type=int, default=8790, help="监听端口")
    sp.add_argument("--db", default=None, help="SQLite 数据库路径（默认数据目录 feedback.db）")
    sp.set_defaults(func=cmd_feedback)

    sp = fsub.add_parser("llm", help="维护者配置分拣模型（API Key 仅掩码显示）")
    sp.add_argument("--base-url", dest="base_url", default=None, help="OpenAI 兼容接口地址")
    sp.add_argument("--model", default=None, help="模型名")
    sp.add_argument("--api-key", dest="api_key", default=None, help="API Key（保存后仅掩码展示）")
    sp.add_argument("--clear-key", action="store_true", help="清除已保存的 API Key")
    sp.add_argument("--enable", action="store_true", help="启用分拣模型")
    sp.add_argument("--disable", action="store_true", help="停用分拣模型")
    sp.add_argument("--json", action="store_true", help="以 JSON 输出")
    sp.set_defaults(func=cmd_feedback)
