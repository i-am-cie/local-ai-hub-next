"""CLI sub-commands for the AI comic-drama (AI 漫剧) creation system.

Registered into the main parser by :func:`register` (wired up by the CLI owner
in ``cli.py``). All state lives under the resolved data directory through
:class:`local_ai_hub.drama.DramaService`; no real network / model / process is
started in offline mode.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .config import AppPaths
from .drama import DramaError, DramaService

DRAMA_ACTIONS = (
    "list",
    "templates",
    "create",
    "show",
    "continue",
    "shot",
    "rerun-failed",
    "checklist",
    "export",
    "import",
    "tasks",
    "logs",
    "templates-export",
    "templates-import",
    "capabilities",
    "genres",
    "genre-create",
    "genre-update",
    "genre-delete",
    "genre-save-as",
    "apply-genre",
)


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _resolve_service(data_dir: Any) -> DramaService:
    paths = AppPaths.resolve(data_dir=data_dir) if data_dir else AppPaths.resolve()
    return DramaService(data_dir=paths.data_dir)


def _parse_stages(raw: Any) -> list[str] | None:
    if not raw:
        return None
    items = [part.strip() for part in str(raw).replace("，", ",").split(",") if part.strip()]
    return items or None


def _read_json_file(path: str) -> Any:
    source = Path(path).expanduser()
    if not source.is_file():
        raise DramaError(f"文件不存在：{source}")
    try:
        return json.loads(source.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DramaError(f"文件不是合法 JSON：{exc}") from exc


def _write_json_file(path: str, data: Any) -> Path:
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


# ------------------------------------------------------------------- actions
def _cmd_list(service: DramaService, args: argparse.Namespace) -> int:
    projects = service.list_projects()
    if args.json:
        _print_json({"projects": projects})
        return 0
    if not projects:
        print("暂无漫剧项目。用 `local-ai-hub drama create --title <标题>` 创建。")
        return 0
    print(f"共 {len(projects)} 个项目：")
    for item in projects:
        print(
            f"  {item['id']} · {item['title']} · 题材 {item.get('genre_name') or item.get('genre') or '未选题材'}"
            f" · 镜头 {item.get('shots', 0)} · 完成度 {item.get('percent', 0)}%"
            f" · 当前阶段 {item.get('current_stage') or '-'}"
        )
    return 0


def _cmd_templates(service: DramaService, args: argparse.Namespace) -> int:
    data = service.list_templates(kind=args.kind)
    if args.json:
        _print_json(data)
        return 0
    if args.kind:
        items = data.get("items") or []
        print(f"模板类型：{data.get('label') or args.kind}（{len(items)} 项）")
        for item in items:
            print(f"  {item.get('id')} · {item.get('name') or item.get('title') or '-'}")
        return 0
    for kind in data.get("kinds") or []:
        items = data.get("templates", {}).get(kind["kind"]) or []
        print(f"[{kind['label']}] {kind['kind']}（{len(items)} 项）")
        for item in items:
            print(f"  {item.get('id')} · {item.get('name') or item.get('title') or '-'}")
    return 0


def _cmd_create(service: DramaService, args: argparse.Namespace) -> int:
    title = (args.title or "").strip()
    payload: dict[str, Any] = {}
    if title:
        payload["title"] = title
    if args.genre:
        payload["genre"] = args.genre
    if args.template_id:
        payload["template_id"] = args.template_id
    if args.premise:
        payload["premise"] = args.premise
    if args.episodes is not None:
        # 旧参数保持兼容：<=0 / 非数字 统一由服务层落到 1 集。
        payload["episodes"] = args.episodes
    if args.style_pack:
        payload["style_pack"] = args.style_pack
    project = service.create_project(payload)
    if args.json:
        _print_json({"project": project})
        return 0
    print(f"已创建项目：{project['id']} · {project['title']}（{len(project.get('episodes') or [])} 集）")
    if project.get("needs_genre"):
        print("当前尚未选择题材（空白项目）：可运行 `local-ai-hub drama genres` 查看题材，")
        print(f"再用 `local-ai-hub drama apply-genre {project['id']} --genre <题材 id>` 选题材并生成分镜。")
    print("提示：标题、题材、梗概、备注与剧集可随时修改；继续制作即可生成/推进分镜。")
    return 0


def _cmd_show(service: DramaService, args: argparse.Namespace) -> int:
    if not args.target:
        raise DramaError("show 需要 <项目 id>")
    project = service.get_project(args.target)
    progress = service.progress(args.target)
    if args.json:
        _print_json({"project": project, "progress": progress})
        return 0
    print(f"项目：{project['title']}（{project['id']}）")
    print(
        f"题材：{project.get('genre') or '-'} · 镜头 {progress['shots_total']}"
        f" · 完成度 {progress['percent']}% · 当前阶段：{progress.get('current_stage') or '-'}"
    )
    print(f"镜头完成 {progress['shots_done']} · 失败 {progress['shots_failed']}")
    for _stage, view in progress.get("stages", {}).items():
        print(f"  · {view['label']}：{view['status']}（{view['done']}/{view['total']}，{view['percent']}%）")
    if progress.get("preview_only"):
        print("  注意：当前包含占位预览（simulated），不代表真实生成结果。")
    return 0


def _print_task(task: dict[str, Any], as_json: bool) -> int:
    if as_json:
        _print_json({"task": task})
        return 0
    progress = task.get("progress") or {}
    print(
        f"任务已提交：{task['id']} · 类型 {task['kind']} · 状态 {task['status']} · 完成度 {progress.get('percent', 0)}%"
    )
    if progress.get("message"):
        print(f"  {progress['message']}")
    if task.get("error"):
        print(f"  错误：{task['error']}")
    return 0


def _cmd_continue(service: DramaService, args: argparse.Namespace) -> int:
    if not args.target:
        raise DramaError("continue 需要 <项目 id>")
    task = service.continue_project(
        args.target,
        stages=_parse_stages(args.stages),
        force=args.force,
        idempotency_key=args.idempotency_key,
    )
    return _print_task(task, args.json)


def _cmd_shot(service: DramaService, args: argparse.Namespace) -> int:
    if not args.target or not args.shot_id:
        raise DramaError("shot 需要 <项目 id> <镜头 id>")
    task = service.run_shot(args.target, args.shot_id, stages=_parse_stages(args.stages), force=args.force)
    return _print_task(task, args.json)


def _cmd_rerun_failed(service: DramaService, args: argparse.Namespace) -> int:
    if not args.target:
        raise DramaError("rerun-failed 需要 <项目 id>")
    task = service.rerun_failed(args.target, stages=_parse_stages(args.stages), idempotency_key=args.idempotency_key)
    return _print_task(task, args.json)


def _cmd_checklist(service: DramaService, args: argparse.Namespace) -> int:
    if not args.target:
        raise DramaError("checklist 需要 <项目 id>")
    checklist = service.export_checklist(args.target)
    if args.json:
        _print_json(checklist)
        return 0
    print(
        f"成片清单：{checklist['title']} · 镜头 {checklist['shots_total']}"
        f" · 完成 {checklist['shots_done']} · 失败 {checklist['shots_failed']}"
        f" · 完成度 {checklist['percent']}%"
    )
    for episode in checklist.get("episodes") or []:
        print(
            f"  第 {episode['index']} 集 {episode['title']}：{episode['shots_done']}/{episode['shots_total']} 镜头"
            f" · {episode['duration_sec']}s"
        )
    if checklist.get("preview_only"):
        print("  注意：当前包含占位预览（simulated），不代表真实生成结果。")
    return 0


def _cmd_export(service: DramaService, args: argparse.Namespace) -> int:
    if not args.target:
        raise DramaError("export 需要 <项目 id>")
    pack = service.export_project(args.target, include_artifacts=True)
    if args.output:
        target = _write_json_file(args.output, pack)
        print(f"已导出项目包：{target}")
        return 0
    print(json.dumps(pack, ensure_ascii=False, indent=2))
    return 0


def _cmd_import(service: DramaService, args: argparse.Namespace) -> int:
    if not args.target:
        raise DramaError("import 需要 <项目包 JSON 文件>")
    data = _read_json_file(args.target)
    project = service.import_project(data, overwrite=args.overwrite)
    if args.json:
        _print_json({"project": project})
        return 0
    print(f"已导入项目：{project['id']} · {project['title']}")
    return 0


def _cmd_tasks(service: DramaService, args: argparse.Namespace) -> int:
    tasks = service.list_tasks(project_id=args.project_id_filter, limit=args.limit)
    if args.json:
        _print_json({"tasks": tasks})
        return 0
    if not tasks:
        print("暂无任务记录。")
        return 0
    for task in tasks:
        progress = task.get("progress") or {}
        print(
            f"  {task['id']} · {task['kind']} · 项目 {task.get('project_id')}"
            f" · 状态 {task['status']} · 完成度 {progress.get('percent', 0)}%"
        )
        if progress.get("message"):
            print(f"    {progress['message']}")
    return 0


def _cmd_logs(service: DramaService, args: argparse.Namespace) -> int:
    if not args.target:
        raise DramaError("logs 需要 <项目 id>")
    logs = service.project_logs(args.target, limit=args.limit)
    if args.json:
        _print_json({"logs": logs})
        return 0
    if not logs:
        print("暂无日志。")
        return 0
    for entry in logs:
        print(f"  [{entry.get('level') or 'info'}] {entry.get('message')}")
    return 0


def _cmd_templates_export(service: DramaService, args: argparse.Namespace) -> int:
    pack = service.export_template_pack(kinds=_parse_stages(args.kinds))
    if args.output:
        target = _write_json_file(args.output, pack)
        print(f"已导出模板包：{target}")
        return 0
    print(json.dumps(pack, ensure_ascii=False, indent=2))
    return 0


def _cmd_templates_import(service: DramaService, args: argparse.Namespace) -> int:
    if not args.target:
        raise DramaError("templates-import 需要 <模板包 JSON 文件>")
    data = _read_json_file(args.target)
    result = service.import_template_pack(data, overwrite=args.overwrite)
    if args.json:
        _print_json(result)
        return 0
    imported = sum(len(items) for items in result.get("imported", {}).values())
    skipped = len(result.get("skipped") or [])
    print(f"已导入模板：{imported} 项，跳过 {skipped} 项。")
    for item in result.get("skipped") or []:
        print(f"  · {item}")
    return 0


def _cmd_capabilities(service: DramaService, args: argparse.Namespace) -> int:
    capabilities = service.capabilities()
    if args.json:
        _print_json(capabilities)
        return 0
    print("漫剧能力探测（占位预览 simulated 不代表真实生成结果）：")
    for kind, info in capabilities.items():
        # capabilities() also carries scalar flags such as offline_mode and
        # preview_mode; only the per-provider capability entries are rendered.
        if not isinstance(info, dict):
            continue
        available = "可用" if info.get("available") else "未配置"
        provider = info.get("provider_label") or info.get("provider")
        print(f"  · {info.get('label') or kind}：{available} · 提供者 {provider}")
        if info.get("detail"):
            print(f"    {info['detail']}")
    return 0


def _print_genre_line(genre: dict[str, Any]) -> None:
    story = genre.get("story") or {}
    scenes = story.get("scenes") or []
    shots = sum(len(scene.get("shots") or []) for scene in scenes)
    chars = len(story.get("characters") or [])
    badge = "内置" if genre.get("builtin") else "自定义"
    tags = "、".join(genre.get("tags") or []) or "-"
    print(
        f"  {genre.get('id')} · {genre.get('name')} [{badge}]"
        f" · 角色 {chars} / 场景 {len(scenes)} / 镜头 {shots}"
        f" · 风格包 {genre.get('style_pack') or '-'} · 标签 {tags}"
    )


def _cmd_genres(service: DramaService, args: argparse.Namespace) -> int:
    data = service.list_genres()
    source = (args.kind or "").strip().lower()
    if source in {"builtin", "内置"}:
        data = {**data, "genres": data["builtin"], "count": data["builtin_count"]}
    elif source in {"custom", "user", "自定义"}:
        data = {**data, "genres": data["custom"], "count": data["custom_count"]}
    if args.json:
        _print_json(data)
        return 0
    if source in {"builtin", "内置", "custom", "user", "自定义"}:
        title = "内置题材" if source in {"builtin", "内置"} else "自定义题材"
        print(f"共 {len(data['genres'])} 个{title}：")
    else:
        print(f"共 {len(data['genres'])} 个题材（内置 {data['builtin_count']}，自定义 {data['custom_count']}）：")
    for genre in data["genres"]:
        _print_genre_line(genre)
    if not data.get("custom_count"):
        print(
            "提示：用 `local-ai-hub drama genre-create --name <题材名> [--base-genre <内置题材 id>]` 新增自定义题材。"
        )
    return 0


def _genre_payload_from_args(args: argparse.Namespace) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for attr, key in (
        ("name", "name"),
        ("description", "description"),
        ("tags", "tags"),
        ("style_pack", "style_pack"),
        ("base_genre", "base_genre"),
        ("premise", "premise"),
        ("synopsis", "synopsis"),
        ("opening_hook", "opening_hook"),
    ):
        value = getattr(args, attr, None)
        if value is not None and str(value).strip() != "":
            payload[key] = value
    return payload


def _cmd_genre_create(service: DramaService, args: argparse.Namespace) -> int:
    payload = _genre_payload_from_args(args)
    if not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise DramaError("genre-create 需要 --name <题材名>（1-40 字）")
    genre = service.create_genre(payload)
    if args.json:
        _print_json({"genre": genre})
        return 0
    print(f"已新增自定义题材：{genre['id']} · {genre['name']}")
    _print_genre_line(genre)
    print("已保存到用户数据目录；可在项目详情「项目设定」中选用，或 `drama apply-genre <项目 id> --genre <题材 id>`。")
    return 0


def _cmd_genre_update(service: DramaService, args: argparse.Namespace) -> int:
    if not args.target:
        raise DramaError("genre-update 需要 <题材 id>")
    payload = _genre_payload_from_args(args)
    payload.pop("base_genre", None)
    if not payload:
        raise DramaError(
            "genre-update 至少提供一个要修改的字段（--name / --description / --tags / --style-pack / --premise）"
        )
    genre = service.update_genre(args.target, payload)
    if args.json:
        _print_json({"genre": genre})
        return 0
    print(f"已更新自定义题材：{genre['id']} · {genre['name']}")
    _print_genre_line(genre)
    return 0


def _cmd_genre_delete(service: DramaService, args: argparse.Namespace) -> int:
    if not args.target:
        raise DramaError("genre-delete 需要 <题材 id>")
    removed = service.delete_genre(args.target)
    if args.json:
        _print_json({"removed": removed, "genre_id": args.target})
        return 0
    print(f"已删除自定义题材：{args.target}")
    return 0


def _cmd_genre_save_as(service: DramaService, args: argparse.Namespace) -> int:
    if not args.target:
        raise DramaError("genre-save-as 需要 <题材 id>")
    genre = service.save_genre_as_custom(args.target, (args.name or "").strip() or None)
    if args.json:
        _print_json({"genre": genre})
        return 0
    print(f"已另存为自定义题材：{genre['id']} · {genre['name']}（基于 {args.target}）")
    _print_genre_line(genre)
    return 0


def _cmd_apply_genre(service: DramaService, args: argparse.Namespace) -> int:
    if not args.target:
        raise DramaError("apply-genre 需要 <项目 id>")
    payload: dict[str, Any] = {}
    if args.genre:
        payload["genre"] = args.genre
    if args.premise:
        payload["premise"] = args.premise
    if args.style_pack:
        payload["style_pack"] = args.style_pack
    if args.mode:
        payload["mode"] = args.mode
    result = service.apply_genre(args.target, payload)
    if args.json:
        _print_json(result)
        return 0
    report = result["applied"]
    project = result["project"]
    print(f"已应用题材「{report['genre_name']}」（{report['mode']}）：{report['note']}")
    print(
        f"  项目：{project['id']} · {project['title']} · {report['episodes']} 集"
        f" / {report['scenes']} 场 / {report['shots']} 镜 · 风格包 {report['style_pack'] or '-'}"
    )
    if report.get("characters_added") or report.get("assets_added"):
        print(
            f"  补齐角色：{'、'.join(report['characters_added']) or '-'}；"
            f"补齐资产：{'、'.join(report['assets_added']) or '-'}（已有角色/资产已保留）"
        )
    print("提示：题材可随时切换；已有分镜时可选择 replace（重新生成）或 fill（仅补全空项）。")
    return 0


def cmd_drama(args: argparse.Namespace) -> int:
    """Entry point wired to the ``drama`` sub-command."""

    service = _resolve_service(getattr(args, "data_dir", None))
    action = args.action or "list"
    handlers = {
        "list": _cmd_list,
        "templates": _cmd_templates,
        "create": _cmd_create,
        "show": _cmd_show,
        "continue": _cmd_continue,
        "shot": _cmd_shot,
        "rerun-failed": _cmd_rerun_failed,
        "checklist": _cmd_checklist,
        "export": _cmd_export,
        "import": _cmd_import,
        "tasks": _cmd_tasks,
        "logs": _cmd_logs,
        "templates-export": _cmd_templates_export,
        "templates-import": _cmd_templates_import,
        "capabilities": _cmd_capabilities,
        "genres": _cmd_genres,
        "genre-create": _cmd_genre_create,
        "genre-update": _cmd_genre_update,
        "genre-delete": _cmd_genre_delete,
        "genre-save-as": _cmd_genre_save_as,
        "apply-genre": _cmd_apply_genre,
    }
    handler = handlers.get(action)
    if handler is None:
        raise DramaError(f"未知的漫剧子命令：{action}")
    return handler(service, args)


def register(sub: Any) -> None:
    """Add the ``drama`` top-level sub-parser to ``sub``."""

    p = sub.add_parser("drama", help="AI 漫剧创作：项目、模板、流水线任务、成片清单与导出导入")
    p.add_argument(
        "action",
        nargs="?",
        choices=list(DRAMA_ACTIONS),
        default="list",
        help="list（默认）=项目列表；create/show/continue/shot/rerun-failed/checklist/export/import/tasks/logs；"
        "templates/templates-export/templates-import；genres/genre-create/genre-update/genre-delete/genre-save-as/apply-genre；"
        "capabilities",
    )
    p.add_argument(
        "target",
        nargs="?",
        help="项目 id（多数动作）、题材 id（genre-update/delete/save-as）或 JSON 路径（import/templates-import）",
    )
    p.add_argument("shot_id", nargs="?", help="shot 动作使用的镜头 id")
    p.add_argument("--title", default=None, help="create：项目标题（可留空，默认「未命名漫剧」，建后可随时修改）")
    p.add_argument("--genre", default=None, help="create/apply-genre：题材 id（内置或自定义）")
    p.add_argument("--name", default=None, help="genre-create / genre-save-as：自定义题材名称（1-40 字）")
    p.add_argument("--description", default=None, help="genre-create / genre-update：题材简介")
    p.add_argument("--tags", default=None, help="genre-create / genre-update：标签（逗号分隔）")
    p.add_argument(
        "--base-genre",
        dest="base_genre",
        default=None,
        help="genre-create：基于某内置/自定义题材复制骨架（省略则从零生成通用分镜骨架）",
    )
    p.add_argument("--synopsis", default=None, help="genre-create / genre-update：题材详细梗概")
    p.add_argument("--opening-hook", dest="opening_hook", default=None, help="genre-create / genre-update：开篇钩子")
    p.add_argument(
        "--mode",
        default=None,
        help="apply-genre：replace（默认，重新生成分镜）/ fill（仅补全空剧集，不覆盖已有分镜）",
    )
    p.add_argument("--template", dest="template_id", default=None, help="create：项目模板 id")
    p.add_argument("--premise", default=None, help="create：一句话梗概 / 设定")
    p.add_argument(
        "--episodes",
        type=int,
        default=None,
        help="create：集数（可选，默认 1；缺省 / 0 / 负数均按 1 集，建后可增删剧集）",
    )
    p.add_argument("--style-pack", dest="style_pack", default=None, help="create：风格包 id")
    p.add_argument("--stages", default=None, help="指定阶段（逗号分隔，如 script,whitebox）；省略表示全部")
    p.add_argument("--force", action="store_true", help="continue / shot：忽略已完成状态强制重跑")
    p.add_argument("--idempotency-key", dest="idempotency_key", default=None, help="幂等键，相同键重复提交不重复执行")
    p.add_argument("--kind", default=None, help="templates：模板类型过滤")
    p.add_argument("--kinds", default=None, help="templates-export：导出的模板类型（逗号分隔）")
    p.add_argument("--project", dest="project_id_filter", default=None, help="tasks：按项目过滤")
    p.add_argument("--limit", type=int, default=50, help="tasks / logs：返回条数上限")
    p.add_argument("--output", default=None, help="export / templates-export：写入文件路径（省略则输出到 stdout）")
    p.add_argument("--overwrite", action="store_true", help="import / templates-import：覆盖已存在同名项目或模板")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.set_defaults(func=cmd_drama)
