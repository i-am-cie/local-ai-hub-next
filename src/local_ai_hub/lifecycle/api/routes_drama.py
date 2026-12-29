"""REST routes for the AI comic-drama (AI 漫剧) creation system.

All paths live under ``/drama`` and are mounted with the ``/api`` prefix, so the
external surface is ``/api/drama/*``. Handlers call the shared
:class:`local_ai_hub.drama.DramaService` exposed as ``container.drama``; business
exceptions are translated to structured responses by the wiring exception
handlers (``DramaNotFound`` → 404, ``DramaValidationError`` → 400,
``DramaStateError`` → 409, ``DramaError`` → 400).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request

from local_ai_hub.lifecycle.api.deps import container_of
from local_ai_hub.lifecycle.services.works import WorksDeleteError

router = APIRouter()


def _service(request: Request) -> Any:
    return container_of(request).drama


def _payload(body: Any) -> dict[str, Any]:
    """Normalize a request body into a dict (``None`` → empty object)."""

    if body is None:
        return {}
    if not isinstance(body, dict):
        from local_ai_hub.drama.models import DramaValidationError

        raise DramaValidationError("请求体必须是 JSON 对象")
    return body


def _import_payload(body: Any) -> tuple[dict[str, Any], bool]:
    """Unpack an import body: either a pack directly or ``{"data": pack, ...}``."""

    data = _payload(body)
    overwrite = bool(data.get("overwrite", False))
    nested = data.get("data")
    if isinstance(nested, dict):
        return nested, overwrite
    return data, overwrite


# --------------------------------------------------------------------- meta
@router.get("/drama/meta", tags=["drama"])
def drama_meta(request: Request) -> dict[str, Any]:
    return _service(request).meta()


@router.get("/drama/capabilities", tags=["drama"])
def drama_capabilities(request: Request) -> dict[str, Any]:
    return _service(request).capabilities()


# ----------------------------------------------------------------- templates
@router.get("/drama/templates", tags=["drama"])
def drama_list_templates(
    request: Request,
    kind: str | None = Query(default=None, description="模板类型，省略则返回全部"),
) -> dict[str, Any]:
    return _service(request).list_templates(kind=kind)


@router.get("/drama/templates/{kind}/{template_id}", tags=["drama"])
def drama_get_template(request: Request, kind: str, template_id: str) -> dict[str, Any]:
    return _service(request).get_template(kind, template_id)


@router.post("/drama/templates/export", tags=["drama"])
def drama_export_templates(
    request: Request,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    data = _payload(body)
    kinds = data.get("kinds")
    ids = data.get("ids")
    return _service(request).export_template_pack(
        kinds=list(kinds) if isinstance(kinds, list) else None,
        ids=list(ids) if isinstance(ids, list) else None,
    )


@router.post("/drama/templates/validate", tags=["drama"])
def drama_validate_templates(
    request: Request,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    data = _payload(body)
    nested = data.get("data")
    return _service(request).validate_template_pack(nested if isinstance(nested, dict) else data)


@router.post("/drama/templates/import", tags=["drama"])
def drama_import_templates(
    request: Request,
    body: dict[str, Any] | None = Body(default=None),
    overwrite: bool = Query(default=False, description="是否覆盖已存在的同名模板"),
) -> dict[str, Any]:
    data, body_overwrite = _import_payload(body)
    return _service(request).import_template_pack(data, overwrite=overwrite or body_overwrite)


# ------------------------------------------------------------------- genres
@router.get("/drama/genres", tags=["drama"])
def drama_list_genres(request: Request) -> dict[str, Any]:
    """内置 + 自定义题材列表（含 source: builtin / custom 徽标与可用角色/场景/镜头骨架）。"""
    return _service(request).list_genres()


@router.post("/drama/genres", tags=["drama"])
def drama_create_genre(
    request: Request,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    """新增自定义题材：name 必填；可选 description / tags / style_pack / base_genre（复制骨架）/ premise。"""
    return {"genre": _service(request).create_genre(_payload(body))}


@router.get("/drama/genres/{genre_id}", tags=["drama"])
def drama_get_genre(request: Request, genre_id: str) -> dict[str, Any]:
    return {"genre": _service(request).get_genre(genre_id)}


@router.patch("/drama/genres/{genre_id}", tags=["drama"])
def drama_update_genre(
    request: Request,
    genre_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    """编辑自定义题材（内置题材返回 409，可另存为自定义后编辑）。"""
    return {"genre": _service(request).update_genre(genre_id, _payload(body))}


@router.delete("/drama/genres/{genre_id}", tags=["drama"])
def drama_delete_genre(request: Request, genre_id: str) -> dict[str, Any]:
    """删除自定义题材（内置题材返回 409，不可删除）。"""
    removed = _service(request).delete_genre(genre_id)
    return {"removed": removed, "genre_id": genre_id}


@router.post("/drama/genres/{genre_id}/save-as", tags=["drama"])
def drama_save_genre_as_custom(
    request: Request,
    genre_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    """把任意题材（内置或自定义）复制为一份可编辑的自定义题材。"""
    data = _payload(body)
    name = str(data.get("name") or "").strip() or None
    return {"genre": _service(request).save_genre_as_custom(genre_id, name)}


# ----------------------------------------------------------------- adapters
@router.get("/drama/adapters", tags=["drama"])
def drama_list_adapters(request: Request) -> dict[str, Any]:
    return {"adapters": _service(request).list_adapters()}


@router.post("/drama/adapters", tags=["drama"])
def drama_register_adapter(
    request: Request,
    body: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    data = _payload(body)
    kind = str(data.get("kind") or "").strip()
    name = str(data.get("name") or "").strip()
    config = data.get("config") if isinstance(data.get("config"), dict) else None
    return {"adapter": _service(request).register_adapter(kind, name, config)}


# ----------------------------------------------------------------- projects
@router.get("/drama/projects", tags=["drama"])
def drama_list_projects(request: Request) -> dict[str, Any]:
    return {"projects": _service(request).list_projects()}


@router.post("/drama/projects", tags=["drama"])
def drama_create_project(
    request: Request,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    # Rendering an empty body ({}) is enough: title defaults to 「未命名漫剧」,
    # missing / blank / 0 / negative episodes all resolve to 1; everything stays editable.
    return {"project": _service(request).create_project(_payload(body))}


@router.post("/drama/projects/import", tags=["drama"])
def drama_import_project(
    request: Request,
    body: dict[str, Any] | None = Body(default=None),
    overwrite: bool = Query(default=False, description="是否覆盖已存在 id 的项目"),
) -> dict[str, Any]:
    data, body_overwrite = _import_payload(body)
    return {"project": _service(request).import_project(data, overwrite=overwrite or body_overwrite)}


@router.get("/drama/projects/{project_id}", tags=["drama"])
def drama_get_project(request: Request, project_id: str) -> dict[str, Any]:
    service = _service(request)
    project = service.get_project(project_id)
    return {
        "project": project,
        "progress": service.progress(project_id),
        "capabilities": service.capabilities(),
    }


@router.patch("/drama/projects/{project_id}", tags=["drama"])
def drama_update_project(
    request: Request,
    project_id: str,
    body: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    return {"project": _service(request).update_project(project_id, _payload(body))}


@router.delete("/drama/projects/{project_id}", tags=["drama"])
def drama_delete_project(
    request: Request,
    project_id: str,
    confirm_token: str | None = Query(default=None),
    force_approved: bool = Query(default=False),
) -> dict[str, Any]:
    """删除漫剧（必须携带 delete-preview 签发的 confirm_token；含定稿需 force_approved）。"""

    container = container_of(request)
    work_id = f"drama:{project_id}"
    try:
        result = container.works.delete_works([work_id], confirm_token=confirm_token, force_approved=force_approved)
    except WorksDeleteError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"removed": work_id in (result.get("deleted") or []), **result}


@router.get("/drama/projects/{project_id}/delete-preview", tags=["drama"])
def drama_delete_preview(
    request: Request,
    project_id: str,
    force_approved: bool = Query(default=False),
) -> dict[str, Any]:
    """删除前汇总（文件数、占用大小、角色/剧集/镜头/成片、是否含定稿）+ 一次性 confirm_token。"""

    container = container_of(request)
    preview = container.drama.project_delete_preview(project_id)
    preview["confirm_token"] = container.works.issue_confirm_token(
        [f"drama:{project_id}"], force_approved=force_approved
    )
    preview["requires_approved_confirm"] = bool(preview.get("has_approved") and not force_approved)
    preview["confirm_token_expires_in_seconds"] = int(container.works._CONFIRM_TTL_SECONDS)
    return preview


@router.get("/drama/interrupted", tags=["drama"])
def drama_interrupted(request: Request) -> dict[str, Any]:
    """被中断 / 失败后未完成的项目，供「继续上次」横幅使用。"""

    return {"projects": _service(request).interrupted_projects()}


@router.get("/drama/projects/{project_id}/export", tags=["drama"])
def drama_export_project(
    request: Request,
    project_id: str,
    include_artifacts: bool = Query(default=True, description="是否保留产物记录"),
) -> dict[str, Any]:
    return _service(request).export_project(project_id, include_artifacts=include_artifacts)


@router.get("/drama/projects/{project_id}/progress", tags=["drama"])
def drama_project_progress(request: Request, project_id: str) -> dict[str, Any]:
    return _service(request).progress(project_id)


@router.get("/drama/projects/{project_id}/checklist", tags=["drama"])
def drama_project_checklist(request: Request, project_id: str) -> dict[str, Any]:
    return _service(request).export_checklist(project_id)


# ------------------------------------------------------------- routing
@router.get("/drama/projects/{project_id}/routing", tags=["drama"])
def drama_project_routing(request: Request, project_id: str) -> dict[str, Any]:
    """返回各阶段本地/云端路由选项、可用端点与云端提示（响应不含 api_key 等敏感字段）。"""

    return _service(request).routing_options(project_id)


@router.put("/drama/projects/{project_id}/routing/{stage}", tags=["drama"])
def drama_update_stage_routing(
    request: Request,
    project_id: str,
    stage: str,
    body: Any = Body(default=None),
) -> dict[str, Any]:
    """更新某一阶段的路由配置（mode/endpoint_id/model/voice）。

    非法阶段、私网/未启用端点、缺模型或不支持云端的阶段由服务层抛出
    ``DramaValidationError``，由既有异常处理器转 400；请求体中夹带的
    ``api_key``/``secret``/``headers`` 等敏感字段在服务层被丢弃。
    """

    service = _service(request)
    project = service.update_stage_routing(project_id, stage, _payload(body))
    return {"project": project, "routing": service.routing_options(project_id)}


@router.get("/drama/projects/{project_id}/logs", tags=["drama"])
def drama_project_logs(
    request: Request,
    project_id: str,
    limit: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    return {"logs": _service(request).project_logs(project_id, limit=limit)}


@router.get("/drama/projects/{project_id}/tasks", tags=["drama"])
def drama_project_tasks(
    request: Request,
    project_id: str,
    limit: int = Query(default=50, ge=1, le=500),
) -> dict[str, Any]:
    return {"tasks": _service(request).list_tasks(project_id=project_id, limit=limit)}


# ------------------------------------------------------------- pipeline runs
@router.post("/drama/projects/{project_id}/continue", tags=["drama"])
def drama_continue_project(
    request: Request,
    project_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    data = _payload(body)
    stages = data.get("stages")
    return {
        "task": _service(request).continue_project(
            project_id,
            stages=list(stages) if isinstance(stages, list) else stages,
            force=bool(data.get("force", False)),
            idempotency_key=data.get("idempotency_key"),
        )
    }


@router.post("/drama/projects/{project_id}/rerun-failed", tags=["drama"])
def drama_rerun_failed(
    request: Request,
    project_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    data = _payload(body)
    stages = data.get("stages")
    return {
        "task": _service(request).rerun_failed(
            project_id,
            stages=list(stages) if isinstance(stages, list) else stages,
            idempotency_key=data.get("idempotency_key"),
        )
    }


@router.post("/drama/projects/{project_id}/shots/{shot_id}/run", tags=["drama"])
def drama_run_shot(
    request: Request,
    project_id: str,
    shot_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    data = _payload(body)
    stages = data.get("stages")
    return {
        "task": _service(request).run_shot(
            project_id,
            shot_id,
            stages=list(stages) if isinstance(stages, list) else stages,
            force=bool(data.get("force", True)),
        )
    }


@router.post("/drama/projects/{project_id}/storyboard", tags=["drama"])
def drama_storyboard(
    request: Request,
    project_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    data = _payload(body)
    return {
        "project": _service(request).generate_storyboard(
            project_id,
            genre=data.get("genre"),
            premise=data.get("premise"),
            episodes=data.get("episodes"),
            template_id=data.get("template_id"),
            style_pack=data.get("style_pack"),
        )
    }


@router.post("/drama/projects/{project_id}/apply-genre", tags=["drama"])
def drama_apply_genre(
    request: Request,
    project_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    """为项目选题材并生成分镜：mode=replace（重新生成，默认）/ fill（仅补全空项）。"""
    data = _payload(body)
    return _service(request).apply_genre(
        project_id,
        {
            "genre": data.get("genre") or data.get("genre_id"),
            "premise": data.get("premise"),
            "style_pack": data.get("style_pack"),
            "mode": data.get("mode") or data.get("scenes_mode"),
        },
    )


@router.post("/drama/projects/{project_id}/prompts/regenerate", tags=["drama"])
def drama_regenerate_prompts(
    request: Request,
    project_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    data = _payload(body)
    shot_id = data.get("shot_id")
    return _service(request).regenerate_prompts(project_id, shot_id=str(shot_id) if shot_id else None)


@router.post("/drama/projects/{project_id}/style", tags=["drama"])
def drama_apply_style(
    request: Request,
    project_id: str,
    body: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    data = _payload(body)
    style_pack = str(data.get("style_pack") or "").strip()
    return {"project": _service(request).apply_style(project_id, style_pack)}


# --------------------------------------------------------------- structure
@router.patch("/drama/projects/{project_id}/shots/{shot_id}", tags=["drama"])
def drama_update_shot(
    request: Request,
    project_id: str,
    shot_id: str,
    body: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    return {"shot": _service(request).update_shot(project_id, shot_id, _payload(body))}


@router.delete("/drama/projects/{project_id}/shots/{shot_id}", tags=["drama"])
def drama_remove_shot(request: Request, project_id: str, shot_id: str) -> dict[str, Any]:
    _service(request).remove_shot(project_id, shot_id)
    return {"removed": True}


@router.post("/drama/projects/{project_id}/scenes/{scene_id}/shots", tags=["drama"])
def drama_add_shot(
    request: Request,
    project_id: str,
    scene_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    return {"shot": _service(request).add_shot(project_id, scene_id, _payload(body))}


@router.patch("/drama/projects/{project_id}/scenes/{scene_id}", tags=["drama"])
def drama_update_scene(
    request: Request,
    project_id: str,
    scene_id: str,
    body: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    return {"scene": _service(request).update_scene(project_id, scene_id, _payload(body))}


@router.post("/drama/projects/{project_id}/episodes/{episode_id}/scenes", tags=["drama"])
def drama_add_scene(
    request: Request,
    project_id: str,
    episode_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    return {"scene": _service(request).add_scene(project_id, episode_id, _payload(body))}


@router.post("/drama/projects/{project_id}/episodes", tags=["drama"])
def drama_add_episode(
    request: Request,
    project_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    return {"episode": _service(request).add_episode(project_id, _payload(body))}


@router.patch("/drama/projects/{project_id}/episodes/{episode_id}", tags=["drama"])
def drama_update_episode(
    request: Request,
    project_id: str,
    episode_id: str,
    body: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    return {"episode": _service(request).update_episode(project_id, episode_id, _payload(body))}


@router.delete("/drama/projects/{project_id}/episodes/{episode_id}", tags=["drama"])
def drama_remove_episode(request: Request, project_id: str, episode_id: str) -> dict[str, Any]:
    _service(request).remove_episode(project_id, episode_id)
    return {"removed": True}


# ------------------------------------------------------------- characters
@router.post("/drama/projects/{project_id}/characters", tags=["drama"])
def drama_upsert_character(
    request: Request,
    project_id: str,
    body: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    return {"character": _service(request).upsert_character(project_id, _payload(body))}


@router.post("/drama/projects/{project_id}/characters/{character_id}/approve", tags=["drama"])
def drama_approve_character(
    request: Request,
    project_id: str,
    character_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    data = _payload(body)
    approved = bool(data.get("approved", True))
    return {"character": _service(request).approve_character(project_id, character_id, approved)}


@router.delete("/drama/projects/{project_id}/characters/{character_id}", tags=["drama"])
def drama_remove_character(request: Request, project_id: str, character_id: str) -> dict[str, Any]:
    _service(request).remove_character(project_id, character_id)
    return {"removed": True}


# ------------------------------------------------------------------ assets
@router.post("/drama/projects/{project_id}/assets", tags=["drama"])
def drama_upsert_asset(
    request: Request,
    project_id: str,
    body: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    return {"asset": _service(request).upsert_asset(project_id, _payload(body))}


@router.post("/drama/projects/{project_id}/assets/{asset_id}/approve", tags=["drama"])
def drama_approve_asset(
    request: Request,
    project_id: str,
    asset_id: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    data = _payload(body)
    approved = bool(data.get("approved", True))
    return {"asset": _service(request).approve_asset(project_id, asset_id, approved)}


@router.delete("/drama/projects/{project_id}/assets/{asset_id}", tags=["drama"])
def drama_remove_asset(request: Request, project_id: str, asset_id: str) -> dict[str, Any]:
    _service(request).remove_asset(project_id, asset_id)
    return {"removed": True}


# -------------------------------------------------------------------- tasks
@router.get("/drama/tasks", tags=["drama"])
def drama_list_tasks(
    request: Request,
    project_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
) -> dict[str, Any]:
    return {"tasks": _service(request).list_tasks(project_id=project_id, limit=limit)}


@router.get("/drama/tasks/{task_id}", tags=["drama"])
def drama_get_task(request: Request, task_id: str) -> dict[str, Any]:
    service = _service(request)
    task = service.get_task(task_id)
    task["logs"] = service.task_logs(task_id)
    return task


@router.post("/drama/tasks/{task_id}/cancel", tags=["drama"])
def drama_cancel_task(request: Request, task_id: str) -> dict[str, Any]:
    """取消排队 / 运行中的漫剧任务；重复取消幂等，终态任务返回 409。"""

    return {"task": _service(request).cancel_task(task_id)}


@router.get("/drama/tasks/{task_id}/logs", tags=["drama"])
def drama_task_logs(
    request: Request,
    task_id: str,
    limit: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    return {"logs": _service(request).task_logs(task_id, limit=limit)}
