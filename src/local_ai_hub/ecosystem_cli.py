"""CLI sub-commands for custom OpenAI-compatible model endpoints.

Registered into the main parser by :func:`register` (wired up by the CLI
owner in ``cli.py``). All state lives under the resolved data directory via
:class:`local_ai_hub.lifecycle.services.endpoints.EndpointService`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .config import AppPaths
from .lifecycle.services.endpoints import EndpointError, EndpointService
from .service import HubService

ENDPOINT_COMMANDS = ("list", "add", "update", "remove", "enable", "disable", "probe", "export", "import")

STATUS_LABELS = {"online": "在线", "offline": "离线", "unknown": "未探测", "disabled": "已停用"}


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _resolve_service(data_dir: Any) -> EndpointService:
    paths = AppPaths.resolve(data_dir=data_dir) if data_dir else None
    hub = HubService(paths=paths)
    return EndpointService(hub.paths)


def _probe_summary(probe: dict[str, Any] | None) -> str:
    if not probe:
        return "未探测"
    if probe.get("ok"):
        models = probe.get("models") or []
        return f"在线（{len(models)} 个模型，{probe.get('latency_ms')} ms）"
    return f"失败：{probe.get('error') or '未知错误'}"


def _print_list(service: EndpointService, as_json: bool) -> None:
    entries = service.list_endpoints()
    if as_json:
        _print_json({"endpoints": entries})
        return
    if not entries:
        print("暂无登记的模型端点。用 `local-ai-hub endpoints add` 添加。")
        return
    print(f"共 {len(entries)} 个端点：")
    for entry in entries:
        status_raw = str(entry.get("status") or "")
        status = STATUS_LABELS.get(status_raw, status_raw or "未知")
        print(
            f"  [{status}] {entry['id']} · {entry['name']}\n"
            f"      {entry['base_url']} · 协议 {entry['protocol']} · 默认模型 {entry.get('model') or '-'}\n"
            f"      上次探测：{_probe_summary(entry.get('last_probe'))}"
        )


def _cmd_list(service: EndpointService, args: argparse.Namespace) -> int:
    _print_list(service, args.json)
    return 0


def _cmd_add(service: EndpointService, args: argparse.Namespace) -> int:
    if not args.name or not args.url:
        raise EndpointError("add 需要 --name 与 --url")
    payload: dict[str, Any] = {
        "id": args.id or "",
        "name": args.name,
        "base_url": args.url,
        "protocol": args.protocol,
        "api_key": args.api_key or "",
        "model": args.model or "",
        "allow_remote": args.allow_remote,
        "timeout_seconds": args.timeout,
        "enabled": True,
    }
    entry = service.add_endpoint(payload)
    probe: dict[str, Any] | None = None
    if not args.no_probe:
        probe = service.probe(entry["id"])
    if args.json:
        _print_json({"endpoint": entry, "probe": probe})
        return 0
    print(f"已登记端点：{entry['id']} · {entry['name']}（{entry['base_url']}）")
    if probe is not None:
        print("  " + _probe_summary(probe))
    return 0


def _cmd_update(service: EndpointService, args: argparse.Namespace) -> int:
    if not args.id:
        raise EndpointError("update 需要 --id <端点 id>")
    patch: dict[str, Any] = {}
    if args.name is not None:
        patch["name"] = args.name
    if args.url is not None:
        patch["base_url"] = args.url
    if args.model is not None:
        patch["model"] = args.model
    if args.api_key is not None:
        patch["api_key"] = args.api_key
    if not patch:
        raise EndpointError("update 至少提供一个要修改的字段（--name/--url/--model/--api-key）")
    entry = service.update_endpoint(args.id, patch)
    if args.json:
        _print_json({"endpoint": entry})
        return 0
    print(f"已更新端点：{entry['id']} · {entry['name']}")
    return 0


def _cmd_remove(service: EndpointService, args: argparse.Namespace) -> int:
    if not args.id:
        raise EndpointError("remove 需要 --id <端点 id>")
    removed = service.remove_endpoint(args.id)
    if args.json:
        _print_json(removed)
        return 0
    print(f"已移除端点：{removed['removed']}（{removed['name']}）")
    return 0


def _cmd_set_enabled(service: EndpointService, args: argparse.Namespace, enabled: bool) -> int:
    if not args.id:
        raise EndpointError(f"{'enable' if enabled else 'disable'} 需要 --id <端点 id>")
    entry = service.set_enabled(args.id, enabled)
    if args.json:
        _print_json({"endpoint": entry})
        return 0
    print(f"端点 {entry['id']} 已{'启用' if enabled else '停用'}")
    return 0


def _cmd_probe(service: EndpointService, args: argparse.Namespace) -> int:
    if args.id:
        result = service.probe(args.id)
        results = [{"id": args.id, **result}]
    else:
        # EndpointService.probe() returns the probe payload without the id, so
        # attach it here for both the JSON and plain-text summaries.
        results = [{"id": entry["id"], **service.probe(entry["id"])} for entry in service.list_endpoints()]
    if args.json:
        _print_json({"probes": results})
    else:
        for item in results:
            print(f"  {item['id']}：{_probe_summary(item)}")
    return 0 if all(r.get("ok") for r in results) else 1


def _cmd_export(service: EndpointService, args: argparse.Namespace) -> int:
    preset = service.export_preset(include_secrets=args.include_secrets)
    if args.output:
        from local_ai_hub.fsutil import atomic_write_text

        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            target,
            json.dumps(preset, ensure_ascii=False, indent=2),
            private=bool(args.include_secrets),
        )
        print(f"已导出端点预设：{target}（{'含明文密钥' if args.include_secrets else '已脱敏'}）")
        return 0
    _print_json(preset)
    return 0


def _cmd_import(service: EndpointService, args: argparse.Namespace) -> int:
    if not args.input:
        raise EndpointError("import 需要 --input <预设 JSON 文件>")
    raw = Path(args.input).read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise EndpointError(f"预设文件不是合法 JSON：{exc}") from exc
    result = service.import_preset(data, mode=args.mode, dry_run=args.dry_run)
    if args.json:
        _print_json(result)
        return 0
    action = "校验通过（未写入）" if result["dry_run"] else "已导入"
    print(
        f"{action}：新增 {len(result['added'])} · 更新 {len(result['updated'])}"
        f"（mode={result['mode']}，备份：{result['backup'] or '无'}）"
    )
    return 0


def cmd_endpoints(args: argparse.Namespace) -> int:
    """Entry point wired to the ``endpoints`` sub-command."""

    service = _resolve_service(getattr(args, "data_dir", None))
    action = getattr(args, "endpoint_command", None) or "list"
    try:
        if action == "list":
            return _cmd_list(service, args)
        if action == "add":
            return _cmd_add(service, args)
        if action == "update":
            return _cmd_update(service, args)
        if action == "remove":
            return _cmd_remove(service, args)
        if action == "enable":
            return _cmd_set_enabled(service, args, True)
        if action == "disable":
            return _cmd_set_enabled(service, args, False)
        if action == "probe":
            return _cmd_probe(service, args)
        if action == "export":
            return _cmd_export(service, args)
        if action == "import":
            return _cmd_import(service, args)
        raise EndpointError(f"未知的端点子命令：{action}")
    except EndpointError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2


def register(sub: Any) -> None:
    """Add the ``endpoints`` top-level sub-parser to ``sub``."""

    p = sub.add_parser("endpoints", help="自定义模型服务端点（OpenAI 兼容 / Ollama）：登记、探测、启停与预设导入导出")
    p.add_argument(
        "endpoint_command",
        nargs="?",
        choices=list(ENDPOINT_COMMANDS),
        default="list",
        help="list（默认）=查看；add/update/remove/enable/disable=管理；probe=探测；export/import=预设导入导出",
    )
    p.add_argument("--id", default=None, help="端点 id（update/remove/enable/disable/probe 使用）")
    p.add_argument("--name", default=None, help="add/update：端点显示名")
    p.add_argument("--url", default=None, help="add/update：服务地址，如 http://127.0.0.1:8081/v1")
    p.add_argument("--protocol", choices=["openai", "ollama"], default="openai", help="协议（默认 openai）")
    p.add_argument("--api-key", dest="api_key", default=None, help="API Key（update 不传保留原值，传空串清除）")
    p.add_argument("--model", default=None, help="默认模型名")
    p.add_argument("--allow-remote", action="store_true", help="允许连接公网主机（默认仅本机/局域网）")
    p.add_argument("--timeout", type=int, default=5, help="探测超时秒数（1–60，默认 5）")
    p.add_argument("--no-probe", action="store_true", help="add 后不立即探测")
    p.add_argument("--mode", choices=["merge", "replace"], default="merge", help="import：合并或替换（默认 merge）")
    p.add_argument("--dry-run", action="store_true", help="import：只校验不落盘")
    p.add_argument("--output", default=None, help="export：写入文件路径（不传则输出到 stdout）")
    p.add_argument("--include-secrets", action="store_true", help="export：导出明文 API Key（默认脱敏）")
    p.add_argument("--input", default=None, help="import：预设 JSON 文件路径")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.set_defaults(func=cmd_endpoints)
