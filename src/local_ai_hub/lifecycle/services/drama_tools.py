"""MCP tool registration for the AI comic-drama (AI 漫剧) system.

Registered at the end of :meth:`ToolRegistry._register_all`. Read tools are
plain queries; write tools are flagged ``write=True`` so the MCP write-access
gate (``mcp_write_access``) blocks them in read-only mode. All handlers call
the shared :class:`local_ai_hub.drama.DramaService` on ``registry.c.drama``;
drama / lookup errors are converted to :class:`ToolError`.

> 说明：未接入真实模型/服务时，流水线产物均为明确标注的占位预览
> （``simulated: true``），不代表真实生成结果。
"""

from __future__ import annotations

from typing import Any

from local_ai_hub.drama import DramaError
from local_ai_hub.lifecycle.services.tools import ToolError


def _call(service: Any, method: str, *args: Any, **kwargs: Any) -> Any:
    try:
        return getattr(service, method)(*args, **kwargs)
    except DramaError as exc:
        raise ToolError(str(exc)) from exc
    except KeyError as exc:
        raise ToolError(str(exc).strip("'\"")) from exc


def _project_brief(service: Any, project_id: str) -> dict[str, Any]:
    project = _call(service, "get_project", project_id)
    return {
        "project": project,
        "progress": _call(service, "progress", project_id),
        "capabilities": service.capabilities(),
    }


def register_drama_tools(registry: Any) -> None:
    """Register all drama MCP tools onto ``registry``."""

    service = getattr(registry.c, "drama", None)
    if service is None:
        # Lightweight containers (tests / partial stubs) may only expose ``paths``.
        paths = getattr(registry.c, "paths", None)
        data_dir = getattr(paths, "data_dir", None) if paths is not None else None
        if data_dir is None:
            return
        from local_ai_hub.drama import DramaService

        service = DramaService(data_dir=data_dir)

    # ------------------------------------------------------------- read tools
    def get_drama_capabilities(_args: dict[str, Any]) -> dict[str, Any]:
        return {"capabilities": service.capabilities()}

    registry._add(
        "get_drama_capabilities",
        "查询 AI 漫剧各能力（llm/图像/白模/视频/配音/超分/合成）的可用状态与提供者；未接入真实服务时为占位预览（simulated），不代表真实生成结果。",
        {},
        get_drama_capabilities,
    )

    def list_drama_templates(args: dict[str, Any]) -> dict[str, Any]:
        kind = args.get("kind")
        return service.list_templates(kind=str(kind) if kind else None)

    registry._add(
        "list_drama_templates",
        "列出漫剧模板（题材预设 / 分镜模板 / 风格包 / 工作流模板包 / 白模动作模板 / 音色预设 / 项目模板），可按类型过滤。",
        {"kind": {"type": "string", "description": "模板类型，省略返回全部"}},
        list_drama_templates,
    )

    def list_drama_projects(_args: dict[str, Any]) -> dict[str, Any]:
        return {"projects": service.list_projects()}

    registry._add(
        "list_drama_projects",
        "列出全部漫剧项目的摘要（标题、题材、镜头数、完成度、当前阶段、待拍板角色数）。",
        {},
        list_drama_projects,
    )

    def get_drama_project(args: dict[str, Any]) -> dict[str, Any]:
        return _project_brief(service, str(args["project_id"]))

    registry._add(
        "get_drama_project",
        "查看单个漫剧项目详情：项目数据、分阶段进度与能力状态。返回精简概览，完整项目包请用 export_drama_project。",
        {"project_id": {"type": "string", "description": "项目 id"}},
        get_drama_project,
        required=["project_id"],
    )

    def get_drama_checklist(args: dict[str, Any]) -> dict[str, Any]:
        return _call(service, "export_checklist", str(args["project_id"]))

    registry._add(
        "get_drama_checklist",
        "查看项目成片清单预览：逐集/逐镜头完成度、缺失阶段、占位预览标记与台词/心声行数。",
        {"project_id": {"type": "string", "description": "项目 id"}},
        get_drama_checklist,
        required=["project_id"],
    )

    def list_drama_tasks(args: dict[str, Any]) -> dict[str, Any]:
        limit = int(args.get("limit", 50))
        project_id = args.get("project_id")
        return {"tasks": service.list_tasks(project_id=str(project_id) if project_id else None, limit=limit)}

    registry._add(
        "list_drama_tasks",
        "列出漫剧流水线任务（可按项目过滤），含状态、进度、阶段结果与错误信息。",
        {
            "project_id": {"type": "string", "description": "项目 id（可选，省略返回全部）"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "返回条数上限（默认 50）"},
        },
        list_drama_tasks,
    )

    def get_drama_task(args: dict[str, Any]) -> dict[str, Any]:
        task = _call(service, "get_task", str(args["task_id"]))
        task["logs"] = _call(service, "task_logs", str(args["task_id"]))
        return task

    registry._add(
        "get_drama_task",
        "查看单个任务详情，附带该任务的日志记录。",
        {"task_id": {"type": "string", "description": "任务 id"}},
        get_drama_task,
        required=["task_id"],
    )

    def export_drama_project(args: dict[str, Any]) -> dict[str, Any]:
        include_artifacts = bool(args.get("include_artifacts", True))
        return _call(service, "export_project", str(args["project_id"]), include_artifacts=include_artifacts)

    registry._add(
        "export_drama_project",
        "导出完整项目包 JSON（含剧集/场次/镜头、角色、资产、流水线状态与产物记录）；仅导出，不修改项目。",
        {
            "project_id": {"type": "string", "description": "项目 id"},
            "include_artifacts": {"type": "boolean", "description": "是否保留产物记录（默认 true）"},
        },
        export_drama_project,
        required=["project_id"],
    )

    def export_drama_template_pack(args: dict[str, Any]) -> dict[str, Any]:
        kinds = args.get("kinds")
        ids = args.get("ids")
        return service.export_template_pack(
            kinds=list(kinds) if isinstance(kinds, list) else None,
            ids=list(ids) if isinstance(ids, list) else None,
        )

    registry._add(
        "export_drama_template_pack",
        "导出模板包 JSON（可按类型与模板 id 过滤），用于备份或在另一台机器导入。",
        {
            "kinds": {"type": "array", "items": {"type": "string"}, "description": "模板类型数组（可选）"},
            "ids": {"type": "array", "items": {"type": "string"}, "description": "模板 id 数组（可选）"},
        },
        export_drama_template_pack,
    )

    def list_drama_genres(_args: dict[str, Any]) -> dict[str, Any]:
        return service.list_genres()

    registry._add(
        "list_drama_genres",
        "列出全部内置与自定义题材（含 source=builtin/custom 徽标、角色/场景/镜头骨架规模、风格包与标签）。",
        {},
        list_drama_genres,
    )

    def get_drama_genre(args: dict[str, Any]) -> dict[str, Any]:
        return {"genre": _call(service, "get_genre", str(args["genre_id"]))}

    registry._add(
        "get_drama_genre",
        "查看单个题材（内置或自定义）的完整定义：简介、标签、风格包、角色/资产/场景/镜头骨架。",
        {"genre_id": {"type": "string", "description": "题材 id"}},
        get_drama_genre,
        required=["genre_id"],
    )

    # ------------------------------------------------------------ write tools
    def create_drama_project(args: dict[str, Any]) -> dict[str, Any]:
        payload = args.get("project")
        if not isinstance(payload, dict):
            raise ToolError("project 必须是对象（title/genre/template_id/premise/episodes/style_pack/settings 等）")
        project = _call(service, "create_project", payload)
        return {"project": project}

    registry._add(
        "create_drama_project",
        "新建漫剧项目。payload 支持 title（可选，留空默认「未命名漫剧」）、genre、template_id、premise、episodes（可选，缺省/0/负数按 1 集）、style_pack、settings 等字段；什么都不传（{}）会按「先建后选」直接建空白项目（未选题材、1 个空白剧集），之后用 apply_drama_genre 选题材并生成分镜；标题、题材、梗概、备注与剧集始终可随时修改。",
        {
            "project": {
                "type": "object",
                "description": "项目数据：{title, genre?, template_id?, premise?, episodes?, style_pack?, settings?, style?}",
            }
        },
        create_drama_project,
        required=["project"],
        write=True,
    )

    def import_drama_project(args: dict[str, Any]) -> dict[str, Any]:
        data = args.get("data")
        if not isinstance(data, dict):
            raise ToolError("data 必须是项目包对象")
        project = _call(service, "import_project", data, overwrite=bool(args.get("overwrite", False)))
        return {"project": project}

    registry._add(
        "import_drama_project",
        "从项目包 JSON 对象导入项目；id 已存在且 overwrite=false 时另存为新副本。",
        {
            "data": {"type": "object", "description": "项目包对象（export_drama_project 的输出）"},
            "overwrite": {"type": "boolean", "description": "是否覆盖已存在 id 的项目（默认 false）"},
        },
        import_drama_project,
        required=["data"],
        write=True,
    )

    def delete_drama_project(args: dict[str, Any]) -> dict[str, Any]:
        removed = _call(service, "delete_project", str(args["project_id"]))
        return {"removed": bool(removed)}

    registry._add(
        "delete_drama_project",
        "删除指定漫剧项目（含其镜头、角色、资产与任务记录），不可恢复。",
        {"project_id": {"type": "string", "description": "项目 id"}},
        delete_drama_project,
        required=["project_id"],
        write=True,
    )

    def continue_drama_project(args: dict[str, Any]) -> dict[str, Any]:
        stages = args.get("stages")
        task = _call(
            service,
            "continue_project",
            str(args["project_id"]),
            stages=list(stages) if isinstance(stages, list) else stages,
            force=bool(args.get("force", False)),
            idempotency_key=args.get("idempotency_key"),
        )
        return {"task": task}

    registry._add(
        "continue_drama_project",
        "从断点继续推进项目流水线（剧本/资产/白模/出图/视频/配音/超分/合成）；占位预览 simulated 不代表真实生成。",
        {
            "project_id": {"type": "string", "description": "项目 id"},
            "stages": {"type": "array", "items": {"type": "string"}, "description": "指定阶段（可选，省略表示全部）"},
            "force": {"type": "boolean", "description": "忽略已完成状态强制重跑（默认 false）"},
            "idempotency_key": {"type": "string", "description": "幂等键；相同键重复提交不重复执行"},
        },
        continue_drama_project,
        required=["project_id"],
        write=True,
    )

    def rerun_failed_drama_shots(args: dict[str, Any]) -> dict[str, Any]:
        stages = args.get("stages")
        task = _call(
            service,
            "rerun_failed",
            str(args["project_id"]),
            stages=list(stages) if isinstance(stages, list) else stages,
            idempotency_key=args.get("idempotency_key"),
        )
        return {"task": task}

    registry._add(
        "rerun_failed_drama_shots",
        "重跑项目中处于失败状态的镜头阶段（可限定阶段）；占位预览 simulated 不代表真实生成。",
        {
            "project_id": {"type": "string", "description": "项目 id"},
            "stages": {"type": "array", "items": {"type": "string"}, "description": "指定阶段（可选）"},
            "idempotency_key": {"type": "string", "description": "幂等键（可选）"},
        },
        rerun_failed_drama_shots,
        required=["project_id"],
        write=True,
    )

    def run_drama_shot(args: dict[str, Any]) -> dict[str, Any]:
        stages = args.get("stages")
        task = _call(
            service,
            "run_shot",
            str(args["project_id"]),
            str(args["shot_id"]),
            stages=list(stages) if isinstance(stages, list) else stages,
            force=bool(args.get("force", True)),
        )
        return {"task": task}

    registry._add(
        "run_drama_shot",
        "对单个镜头执行流水线阶段（白模/关键帧/视频/配音/超分）；占位预览 simulated 不代表真实生成。",
        {
            "project_id": {"type": "string", "description": "项目 id"},
            "shot_id": {"type": "string", "description": "镜头 id"},
            "stages": {
                "type": "array",
                "items": {"type": "string"},
                "description": "指定镜头阶段（可选，省略表示全部）",
            },
            "force": {"type": "boolean", "description": "强制重跑（默认 true）"},
        },
        run_drama_shot,
        required=["project_id", "shot_id"],
        write=True,
    )

    def update_drama_shot(args: dict[str, Any]) -> dict[str, Any]:
        patch = args.get("shot")
        if not isinstance(patch, dict):
            raise ToolError("shot 必须是镜头字段对象（标题/动作/对白/心声/提示词/白模/超分等）")
        shot = _call(service, "update_shot", str(args["project_id"]), str(args["shot_id"]), patch)
        return {"shot": shot}

    registry._add(
        "update_drama_shot",
        "更新镜头字段（标题、景别、运镜、动作、对白、内心独白、提示词、负面词、白模预演、超分覆盖、备注等）。",
        {
            "project_id": {"type": "string", "description": "项目 id"},
            "shot_id": {"type": "string", "description": "镜头 id"},
            "shot": {"type": "object", "description": "镜头字段补丁对象"},
        },
        update_drama_shot,
        required=["project_id", "shot_id", "shot"],
        write=True,
    )

    def approve_drama_character(args: dict[str, Any]) -> dict[str, Any]:
        approved = bool(args.get("approved", True))
        character = _call(service, "approve_character", str(args["project_id"]), str(args["character_id"]), approved)
        return {"character": character}

    registry._add(
        "approve_drama_character",
        "拍板（定稿）或退回角色：approved=true 置为已定稿，false 置为已退回。主角与有名配角需拍板后再进入出图。",
        {
            "project_id": {"type": "string", "description": "项目 id"},
            "character_id": {"type": "string", "description": "角色 id"},
            "approved": {"type": "boolean", "description": "true=定稿，false=退回（默认 true）"},
        },
        approve_drama_character,
        required=["project_id", "character_id"],
        write=True,
    )

    def import_drama_template_pack(args: dict[str, Any]) -> dict[str, Any]:
        data = args.get("data")
        if not isinstance(data, dict):
            raise ToolError("data 必须是模板包对象")
        return _call(service, "import_template_pack", data, overwrite=bool(args.get("overwrite", False)))

    registry._add(
        "import_drama_template_pack",
        "从模板包 JSON 对象导入题材/分镜/风格包/工作流/动作/音色等模板；同名内置模板需 overwrite=true 覆盖。",
        {
            "data": {"type": "object", "description": "模板包对象（export_drama_template_pack 的输出）"},
            "overwrite": {"type": "boolean", "description": "是否覆盖已存在同名模板（默认 false）"},
        },
        import_drama_template_pack,
        required=["data"],
        write=True,
    )

    def regenerate_drama_prompts(args: dict[str, Any]) -> dict[str, Any]:
        shot_id = args.get("shot_id")
        return _call(service, "regenerate_prompts", str(args["project_id"]), str(shot_id) if shot_id else None)

    registry._add(
        "regenerate_drama_prompts",
        "按当前角色/资产/风格重新生成镜头关键帧、图生视频与负面词提示词（可限定单个镜头）；不调用真实模型。",
        {
            "project_id": {"type": "string", "description": "项目 id"},
            "shot_id": {"type": "string", "description": "镜头 id（可选，省略则重生成全部镜头）"},
        },
        regenerate_drama_prompts,
        required=["project_id"],
        write=True,
    )

    def apply_drama_genre(args: dict[str, Any]) -> dict[str, Any]:
        project_id = str(args["project_id"])
        genre = str(args.get("genre") or "").strip()
        if not genre:
            raise ToolError("genre 必填（内置或自定义题材 id，可先调用 list_drama_genres）")
        payload: dict[str, Any] = {"genre": genre}
        if args.get("premise") is not None:
            payload["premise"] = args["premise"]
        if args.get("style_pack"):
            payload["style_pack"] = args["style_pack"]
        if args.get("mode"):
            payload["mode"] = args["mode"]
        return _call(service, "apply_genre", project_id, payload)

    registry._add(
        "apply_drama_genre",
        "为项目选题材/切换题材并生成分镜（适用于先建后选的空白项目）。mode=replace（默认，重新生成分镜；已有分镜会被替换，标题/备注/已有角色与资产及其 id、定稿、引用均保留，缺失角色资产自动补齐）或 fill（仅补全空剧集，不动已有分镜）。可同时传 premise（梗概）与 style_pack（风格包）。",
        {
            "project_id": {"type": "string", "description": "项目 id"},
            "genre": {"type": "string", "description": "题材 id（内置或自定义）"},
            "premise": {"type": "string", "description": "梗概（可选；省略则保留已有梗概或采用题材默认梗概）"},
            "style_pack": {"type": "string", "description": "风格包 id（可选；省略则首次选题/切换题材时采用题材默认风格包）"},
            "mode": {"type": "string", "enum": ["replace", "fill"], "description": "replace=重新生成分镜（默认），fill=仅补全空剧集"},
        },
        apply_drama_genre,
        required=["project_id", "genre"],
        write=True,
    )

    def create_drama_genre(args: dict[str, Any]) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        for key in ("name", "description", "tags", "style_pack", "base_genre", "premise", "synopsis", "opening_hook"):
            if args.get(key) is not None:
                payload[key] = args[key]
        if not str(payload.get("name") or "").strip():
            raise ToolError("name 必填（自定义题材名称，1-40 字）")
        return {"genre": _call(service, "create_genre", payload)}

    registry._add(
        "create_drama_genre",
        "新增自定义题材并持久化到用户数据目录。name 必填；可选 description、tags、style_pack、premise；base_genre 可基于某个内置/自定义题材复制角色与分镜骨架，省略时自动生成通用可用的角色/资产/场景/镜头骨架。",
        {
            "name": {"type": "string", "description": "题材名称（1-40 字，不可与已有题材重名）"},
            "description": {"type": "string", "description": "题材简介（可选）"},
            "tags": {"type": "array", "items": {"type": "string"}, "description": "标签（可选）"},
            "style_pack": {"type": "string", "description": "风格包 id（可选；省略则沿用基础题材或默认 cinematic-real）"},
            "base_genre": {"type": "string", "description": "基础题材模板 id（可选；省略则从零生成通用骨架）"},
            "premise": {"type": "string", "description": "一句话梗概（可选）"},
            "synopsis": {"type": "string", "description": "详细梗概（可选）"},
            "opening_hook": {"type": "string", "description": "开篇钩子（可选）"},
        },
        create_drama_genre,
        required=["name"],
        write=True,
    )

    def update_drama_genre(args: dict[str, Any]) -> dict[str, Any]:
        genre_id = str(args["genre_id"])
        patch: dict[str, Any] = {}
        for key in ("name", "description", "tags", "style_pack", "premise", "logline", "synopsis", "opening_hook"):
            if args.get(key) is not None:
                patch[key] = args[key]
        if not patch:
            raise ToolError("至少提供一个要修改的字段（name/description/tags/style_pack/premise/synopsis/opening_hook）")
        return {"genre": _call(service, "update_genre", genre_id, patch)}

    registry._add(
        "update_drama_genre",
        "编辑自定义题材（名称、简介、标签、风格包、梗概、开篇钩子）。内置题材不可修改，请用 save_drama_genre_as_custom 另存后编辑。",
        {
            "genre_id": {"type": "string", "description": "自定义题材 id"},
            "name": {"type": "string", "description": "新名称"},
            "description": {"type": "string", "description": "新简介"},
            "tags": {"type": "array", "items": {"type": "string"}, "description": "新标签"},
            "style_pack": {"type": "string", "description": "新风格包 id"},
            "premise": {"type": "string", "description": "新的一句话梗概"},
            "logline": {"type": "string", "description": "同 premise"},
            "synopsis": {"type": "string", "description": "新的详细梗概"},
            "opening_hook": {"type": "string", "description": "新的开篇钩子"},
        },
        update_drama_genre,
        required=["genre_id"],
        write=True,
    )

    def delete_drama_genre(args: dict[str, Any]) -> dict[str, Any]:
        removed = _call(service, "delete_genre", str(args["genre_id"]))
        return {"removed": bool(removed), "genre_id": str(args["genre_id"])}

    registry._add(
        "delete_drama_genre",
        "删除自定义题材（内置题材不可删除；已引用该题材的项目保留原数据，可随时在项目里切换题材）。",
        {"genre_id": {"type": "string", "description": "自定义题材 id"}},
        delete_drama_genre,
        required=["genre_id"],
        write=True,
    )

    def save_drama_genre_as_custom(args: dict[str, Any]) -> dict[str, Any]:
        name = str(args.get("name") or "").strip() or None
        return {"genre": _call(service, "save_genre_as_custom", str(args["genre_id"]), name)}

    registry._add(
        "save_drama_genre_as_custom",
        "把任意题材（内置或自定义）另存为一份可编辑的自定义题材（复制角色/资产/场景/镜头骨架）；name 省略时自动命名为「原名（自定义）」。",
        {
            "genre_id": {"type": "string", "description": "要复制的题材 id"},
            "name": {"type": "string", "description": "新自定义题材名称（可选）"},
        },
        save_drama_genre_as_custom,
        required=["genre_id"],
        write=True,
    )
