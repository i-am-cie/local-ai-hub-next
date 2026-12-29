"""Facade for AI comic-drama creation: projects, templates, pipeline, exports.

One instance is attached to the app container (``container.drama``) and shared
by the REST API, CLI, MCP tools and the desktop "AI 漫剧" page.
"""

from __future__ import annotations

import copy
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from . import models, prompts, routing
from .models import (
    DEFAULT_APPROVAL_POLICY,
    DEFAULT_STYLE,
    DEFAULT_UPSCALE,
    MAX_SHOTS,
    RECONCILE_INTERRUPTED_MESSAGE,
    SCHEMA,
    STAGE_HINTS,
    STAGE_LABELS,
    STAGES,
    DramaError,
    DramaNotFound,
    DramaStateError,
    DramaValidationError,
    find_character,
    find_episode,
    find_scene,
    find_shot,
    normalize_asset,
    normalize_character,
    normalize_episode,
    normalize_project,
    normalize_scene,
    normalize_shot,
    now_iso,
    project_progress,
    project_summary,
    refresh_project,
    reindex_project,
    shot_total,
    task_brief,
)
from .pipeline import DramaPipeline, build_checklist
from .providers import ProviderRegistry
from .store import DramaStore
from .templates import TEMPLATE_KINDS, TemplateLibrary

PROJECT_PATCH_KEYS = {"title", "genre", "logline", "synopsis", "notes", "style", "settings", "template_id"}
EPISODE_PATCH_KEYS = {"title", "summary"}
SCENE_PATCH_KEYS = {"title", "location", "time_of_day", "characters", "summary", "mood"}
SHOT_PATCH_KEYS = {
    "title",
    "duration_sec",
    "shot_size",
    "camera_move",
    "camera_angle",
    "composition",
    "lighting",
    "location",
    "time_of_day",
    "characters",
    "asset_refs",
    "action",
    "dialogue",
    "inner_monologue",
    "sfx",
    "bgm",
    "image_prompt",
    "video_prompt",
    "negative_prompt",
    "whitebox",
    "upscale",
    "notes",
    "approval",
}


def _deep_merge(base: Any, patch: Any) -> Any:
    if isinstance(base, dict) and isinstance(patch, dict):
        merged = copy.deepcopy(base)
        for key, value in patch.items():
            merged[key] = _deep_merge(merged.get(key), value) if key in merged else copy.deepcopy(value)
        return merged
    return copy.deepcopy(patch)


def _require_dict(payload: Any, what: str = "请求体") -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise DramaValidationError(f"{what}必须是 JSON 对象")
    return payload


def _pick(patch: dict[str, Any], allowed: set[str]) -> dict[str, Any]:
    return {key: value for key, value in patch.items() if key in allowed}


def _with_edit_hint(project: dict[str, Any]) -> dict[str, Any]:
    """Attach non-persisted "editable afterwards" hints to a returned project copy."""

    hinted = copy.deepcopy(project)
    hinted["editable"] = True
    hinted["edit_hint"] = models.EDIT_HINT_PROJECT
    needs_genre = not str(project.get("genre") or "").strip()
    hinted["needs_genre"] = needs_genre
    hinted["setup_hint"] = models.NEEDS_GENRE_HINT if needs_genre else ""
    return hinted


GENRE_PATCH_KEYS = {"name", "description", "tags", "style_pack", "opening_hook", "premise", "logline", "synopsis"}
APPLY_GENRE_MODES: dict[str, str] = {
    "": "replace",
    "replace": "replace",
    "regenerate": "replace",
    "overwrite": "replace",
    "rebuild": "replace",
    "full": "replace",
    "fill": "fill",
    "empty": "fill",
    "append": "fill",
    "keep": "fill",
}


class DramaService:
    """Thread-safe facade over :class:`DramaStore`, templates and the pipeline."""

    def __init__(self, container: Any = None, *, data_dir: Path | str | None = None):
        self.container = container
        if data_dir is not None:
            self.data_dir = Path(data_dir)
        elif container is not None and getattr(container, "paths", None) is not None:
            self.data_dir = Path(container.paths.data_dir)
        else:
            raise DramaValidationError("DramaService 需要 container 或 data_dir")
        self.store = DramaStore(self.data_dir)
        self.templates = TemplateLibrary(self.data_dir)
        self.providers = ProviderRegistry(self)
        self.pipeline = DramaPipeline(self)
        # 项目磁盘占用缓存：project_id -> (monotonic_ts, bytes, files)；30s TTL，避免轮询反复遍历大目录。
        self._storage_cache: dict[str, tuple[float, int, int]] = {}
        # 删除确认令牌：即使走桌面进程内直接调用 delete_project，也必须先
        # 经可见确认流程签发一次性 confirm_token（服务层统一守卫）。
        self._delete_tokens: dict[str, dict[str, Any]] = {}
        self._delete_lock = threading.Lock()
        self._delete_token_ttl = 600.0
        # 启动对账：上次进程崩溃/退出遗留的 queued/running 任务标记为失败，避免永久僵死。
        self.pipeline.reconcile_stale_tasks()

    # ------------------------------------------------------------------- meta
    def meta(self) -> dict[str, Any]:
        from ..config import APP_VERSION

        return {
            "app_version": APP_VERSION,
            "schema": SCHEMA,
            "stages": [
                {
                    "id": stage,
                    "label": STAGE_LABELS[stage],
                    "hint": STAGE_HINTS[stage],
                    "scope": "project" if stage in models.PROJECT_STAGES else "shot",
                }
                for stage in STAGES
            ],
            "defaults": {
                "upscale": copy.deepcopy(DEFAULT_UPSCALE),
                "style": copy.deepcopy(DEFAULT_STYLE),
                "approval_policy": copy.deepcopy(DEFAULT_APPROVAL_POLICY),
            },
            "templates": self.templates.overview(),
            "capabilities": self.capabilities(),
            "project_count": len(self.store.project_ids()),
            "template_kinds": list(TEMPLATE_KINDS),
        }

    def capabilities(self) -> dict[str, Any]:
        return self.providers.capabilities()

    def missing_capabilities(self) -> list[dict[str, Any]]:
        return self.providers.missing_capabilities()

    def environment_ready(self) -> bool:
        return self.providers.ready()

    # -------------------------------------------------------------- templates
    def list_templates(self, kind: str | None = None) -> dict[str, Any]:
        overview = self.templates.overview()
        if kind:
            self.templates._check_kind(kind)
            from .templates import KIND_LABELS

            return {
                "kind": kind,
                "label": KIND_LABELS.get(kind, kind),
                "items": self.templates.list_kind(kind),
                "count": len(self.templates.list_kind(kind)),
            }
        return {
            "kinds": overview["kinds"],
            "templates": self.templates.list_templates(),
            "user_template_ids": overview["user_template_ids"],
        }

    def get_template(self, kind: str, template_id: str) -> dict[str, Any]:
        return self.templates.get(kind, template_id)

    # ---------------------------------------------------------------- genres
    def list_genres(self) -> dict[str, Any]:
        """内置 + 自定义题材；每项带 ``source``（builtin / custom / imported）徽标字段。"""

        genres = self.templates.list_kind("genres")
        builtin = [g for g in genres if g.get("builtin")]
        custom = [g for g in genres if not g.get("builtin")]
        return {
            "genres": genres,
            "count": len(genres),
            "builtin_count": len(builtin),
            "custom_count": len(custom),
            "builtin": builtin,
            "custom": custom,
        }

    def get_genre(self, genre_id: str) -> dict[str, Any]:
        return self.templates.get("genres", genre_id)

    def create_genre(self, payload: Any) -> dict[str, Any]:
        genre = self.templates.create_genre(payload)
        self._log("_global", f"新增自定义题材：{genre['name']}（{genre['id']}）")
        return genre

    def update_genre(self, genre_id: str, patch: Any) -> dict[str, Any]:
        genre = self.templates.update_genre(genre_id, patch)
        self._log("_global", f"更新自定义题材：{genre['name']}（{genre['id']}）")
        return genre

    def delete_genre(self, genre_id: str) -> bool:
        name = str(self.templates.get("genres", genre_id).get("name") or genre_id)
        removed = self.templates.delete_genre(genre_id)
        self._log("_global", f"删除自定义题材：{name}（{genre_id}）")
        return removed

    def save_genre_as_custom(self, genre_id: str, name: str | None = None) -> dict[str, Any]:
        genre = self.templates.save_genre_as_custom(genre_id, name)
        self._log("_global", f"另存为自定义题材：{genre['name']}（{genre['id']}）")
        return genre

    def export_template_pack(self, kinds: list[str] | None = None, ids: list[str] | None = None) -> dict[str, Any]:
        if kinds:
            for kind in kinds:
                self.templates._check_kind(kind)
        return self.templates.export_pack(kinds, ids)

    def validate_template_pack(self, data: Any) -> dict[str, Any]:
        return self.templates.validate_pack(data)

    def import_template_pack(self, data: Any, *, overwrite: bool = False) -> dict[str, Any]:
        result = self.templates.import_pack(data, overwrite=overwrite)
        self._log(
            "_global",
            f"导入模板包：{sum(len(v) for v in result['imported'].values())} 项，跳过 {len(result['skipped'])} 项",
        )
        return result

    # --------------------------------------------------------------- adapters
    def list_adapters(self) -> list[dict[str, Any]]:
        return self.providers.list_adapters()

    def register_adapter(self, kind: str, name: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.providers.register_adapter(kind, name, config)

    # ------------------------------------------------------- workflow bindings
    def list_workflow_bindings(self) -> dict[str, dict[str, Any]]:
        return self.providers.list_workflow_bindings()

    def bind_workflow(self, stage: str, ref: dict[str, Any], *, name: str = "") -> dict[str, Any]:
        return self.providers.bind_workflow(stage, ref, name=name)

    def unbind_workflow(self, stage: str) -> None:
        self.providers.unbind_workflow(stage)

    def validate_workflow_ref(self, stage: str, ref: dict[str, Any]) -> dict[str, Any]:
        return self.providers.validate_workflow_ref(stage, ref)

    # --------------------------------------------------------------- projects
    def list_projects(self) -> list[dict[str, Any]]:
        summaries: list[dict[str, Any]] = []
        for project_id in self.store.project_ids():
            try:
                project = self.store.load_project(project_id)
            except DramaError:
                continue
            summary = project_summary(project)
            genre_id = str(project.get("genre") or "").strip()
            if genre_id and self.templates.has("genres", genre_id):
                genre = self.templates.get("genres", genre_id)
                summary["genre_name"] = str(genre.get("name") or genre_id)
                summary["genre_source"] = str(genre.get("source") or "builtin")
            else:
                summary["genre_name"] = genre_id
                summary["genre_source"] = "missing" if not genre_id else "unknown"
            summaries.append(summary)
        summaries.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
        return summaries

    def create_project(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Create a project.

        Only ``{}`` is needed: blank titles fall back to a stable default name, and
        missing / blank / 0 / negative ``episodes`` all resolve to 1 episode.  Every
        field (title, genre, premise, notes and episodes) stays editable afterwards.
        """

        data = _require_dict(payload if payload is not None else {}, "项目数据")
        template_id = str(data.get("template_id") or "").strip() or None
        raw_title = str(data.get("title") or "").strip()
        premise = str(data.get("premise") or data.get("logline") or "").strip()
        genre = str(data.get("genre") or "").strip() or None
        style_pack = str(data.get("style_pack") or (data.get("style") or {}).get("style_pack") or "").strip() or None
        notes = str(data.get("notes") or "").strip()
        episodes_raw = data.get("episodes")
        if isinstance(episodes_raw, list) and episodes_raw:
            raw = {key: value for key, value in data.items() if key not in {"template_id", "premise", "style_pack"}}
            raw["id"] = None
            if raw_title:
                raw["title"] = raw_title
            project = normalize_project(raw)
            project["template_id"] = template_id or project.get("template_id")
        else:
            count = models.coerce_episode_count(episodes_raw)
            force_blank = bool(data.get("blank")) or str(data.get("mode") or "").strip().lower() in {"blank", "empty"}
            # 「先建后选」：未给任何题材线索（genre / template_id / premise）或显式 blank 时，
            # 直接建一个「尚未选择题材」的空白项目：默认标题 + N 个空白剧集，之后在详情里选题材并生成分镜。
            blank_project = force_blank or not (genre or template_id or premise)
            if blank_project:
                project = normalize_project(
                    {
                        "title": raw_title or models.DEFAULT_PROJECT_TITLE,
                        "genre": "",
                        "template_id": None,
                        "logline": "",
                        "synopsis": "",
                        "episodes": [
                            {"title": f"第 {idx} 集", "summary": "", "scenes": []} for idx in range(1, count + 1)
                        ],
                    }
                )
                if style_pack:
                    built_style = self.templates.build_style(style_pack, base=project["style"])
                    built_style["style_pack"] = style_pack
                    project["style"] = normalize_project({"style": built_style})["style"]
                    project["style"]["style_pack"] = style_pack
                    project["settings"]["style"] = copy.deepcopy(project["style"])
                if isinstance(data.get("settings"), dict):
                    project = normalize_project(
                        {
                            **project,
                            "settings": _deep_merge(project["settings"], data["settings"]),
                            "genre": "",
                            "id": project["id"],
                        }
                    )
                if data.get("style") and isinstance(data.get("style"), dict):
                    merged_style = _deep_merge(project["style"], data["style"])
                    project["style"] = normalize_project({"style": merged_style})["style"]
                    project["settings"]["style"] = project["style"]
                if notes:
                    project["notes"] = notes[:1000]
            else:
                # 项目模板自带标题时保留；未选模板且标题留空时直接用稳定默认名「未命名漫剧」。
                fallback_title = None if template_id else models.DEFAULT_PROJECT_TITLE
                project = self.templates.build_project_payload(
                    template_id,
                    title=raw_title or fallback_title,
                    premise=premise,
                    genre=genre,
                    episodes=count,
                    style_pack=style_pack,
                )
                if isinstance(data.get("settings"), dict):
                    merged = _deep_merge(project["settings"], data["settings"])
                    project = normalize_project({**project, "settings": merged, "id": project["id"]})
                    project["template_id"] = template_id or project.get("template_id")
                if data.get("style") and isinstance(data.get("style"), dict):
                    merged_style = _deep_merge(project["style"], data["style"])
                    project["style"] = normalize_project({"style": merged_style})["style"]
                    project["settings"]["style"] = project["style"]
                if notes:
                    project["notes"] = notes[:1000]
        if not str(project.get("title") or "").strip():
            project["title"] = models.DEFAULT_PROJECT_TITLE
        # 有分镜则 script 阶段已完成；空项目等待第一次「继续制作」按题材模板生成分镜。
        if shot_total(project) > 0 and (project["pipeline"]["script"] or {}).get("status") == "pending":
            project["pipeline"]["script"].update(
                {"status": "done", "simulated": False, "note": "已由模板生成分镜骨架", "updated_at": now_iso()}
            )
        prompts.apply_prompt_defaults(project)
        refresh_project(project)
        with self.store.lock:
            self.store.save_project(project)
        self._log(
            project["id"],
            (
                f"创建空白项目：{project['title']}（{len(project.get('episodes') or [])} 集，待选题材）"
                if not str(project.get("genre") or "").strip()
                else f"创建项目：{project['title']}（{len(project.get('episodes') or [])} 集，"
                f"{shot_total(project)} 个镜头）"
            ),
        )
        return _with_edit_hint(project)

    def import_project(self, data: Any, *, overwrite: bool = False) -> dict[str, Any]:
        payload = _require_dict(data, "项目导入数据")
        nested = payload.get("project")
        raw: dict[str, Any] = copy.deepcopy(nested) if isinstance(nested, dict) else copy.deepcopy(payload)
        schema = raw.get("schema")
        if schema and schema != SCHEMA:
            raise DramaValidationError(f"项目包 schema 不匹配：{schema}")
        raw_id = raw.get("id") if models.is_valid_id(raw.get("id")) else None
        if raw_id and self.store.exists(raw_id) and not overwrite:
            # Importing a pack whose id already exists keeps the existing project and adds a copy.
            raw["id"] = None
            project = normalize_project(raw)
        else:
            project = normalize_project(raw, project_id=raw_id)
        prompts.apply_prompt_defaults(project)
        refresh_project(project)
        with self.store.lock:
            self.store.save_project(project)
        self._log(project["id"], f"导入项目：{project['title']}（{shot_total(project)} 个镜头）")
        return _with_edit_hint(project)

    def export_project(self, project_id: str, *, include_artifacts: bool = True) -> dict[str, Any]:
        with self.store.lock:
            project = self.store.load_project(project_id)
            models.refresh_project(project)
            exported = copy.deepcopy(project)
        exported["exported_at"] = now_iso()
        exported["exported_by"] = "local-ai-hub"
        if not include_artifacts:
            exported["exports"] = []
            exported["history_omitted"] = True
        return exported

    def get_project(self, project_id: str) -> dict[str, Any]:
        with self.store.lock:
            project = self.store.load_project(project_id)
            models.refresh_project(project)
            return project

    def update_project(self, project_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        raw_patch = _require_dict(patch, "项目更新")
        changes = _pick(raw_patch, PROJECT_PATCH_KEYS)
        # ``premise`` is accepted as an alias for the synopsis/logline pair.
        if "premise" in raw_patch and "logline" not in changes and "synopsis" not in changes:
            premise_text = str(raw_patch["premise"] or "").strip()
            changes["logline"] = premise_text[:300]
            changes["synopsis"] = premise_text[:2000]
        if not changes:
            raise DramaValidationError(
                "没有可更新的字段（支持：" + "、".join(sorted(PROJECT_PATCH_KEYS | {"premise"})) + "）"
            )
        with self.store.lock:
            project = self.store.load_project(project_id)
            for key in ("title", "genre", "logline", "synopsis", "notes", "template_id"):
                if key in changes:
                    text = str(changes[key] or "").strip()
                    if key == "title":
                        # 标题留空回落到稳定默认名，允许随时改名。
                        project[key] = text[: models.MAX_TITLE] or models.DEFAULT_PROJECT_TITLE
                    elif key == "genre":
                        # 清空已有题材回落默认题材（兼容旧行为）；尚未选题材的空白项目保持为空。
                        if text:
                            project[key] = text[:60]
                        else:
                            project[key] = "" if not str(project.get("genre") or "").strip() else models.DEFAULT_GENRE
                    elif key == "logline":
                        project[key] = text[:300]
                    elif key == "synopsis":
                        project[key] = text[:2000]
                    else:
                        project[key] = text[:1000] if key == "notes" else text[: models.MAX_TEXT]
            if "template_id" not in changes and "genre" in changes:
                current_template = str(project.get("template_id") or "")
                if not current_template or current_template.startswith("genre:"):
                    project["template_id"] = f"genre:{project['genre']}"
            if "style" in changes and isinstance(changes["style"], dict):
                project["style"] = normalize_project(
                    {"style": _deep_merge(project.get("style") or {}, changes["style"])}
                )["style"]
                project["settings"]["style"] = copy.deepcopy(project["style"])
            if "settings" in changes and isinstance(changes["settings"], dict):
                merged = _deep_merge(project.get("settings") or {}, changes["settings"])
                project["settings"] = models.normalize_settings(merged)
                project["style"] = copy.deepcopy(project["settings"]["style"])
            project["revision"] = int(project.get("revision") or 1) + 1
            project["updated_at"] = now_iso()
            refresh_project(project)
            self.store.save_project(project)
        return _with_edit_hint(project)

    # ------------------------------------------------------- stage routing
    def _endpoint_service(self) -> Any | None:
        paths = getattr(self.container, "paths", None) if self.container is not None else None
        paths = paths or self.data_dir
        try:
            from local_ai_hub.lifecycle.services.endpoints import EndpointService

            return EndpointService(paths)
        except Exception:  # noqa: BLE001 - corrupt / missing registry degrades to empty list
            return None

    def _list_endpoint_views(self) -> list[dict[str, Any]]:
        service = self._endpoint_service()
        if service is None:
            return []
        try:
            entries = service.list_endpoints()
        except Exception:  # noqa: BLE001
            return []
        views: list[dict[str, Any]] = []
        for record in entries:
            ok, reason = routing.cloud_eligible(record)
            views.append(
                {
                    "id": record.get("id"),
                    "name": record.get("name"),
                    "base_url": record.get("base_url"),
                    "protocol": record.get("protocol"),
                    "enabled": bool(record.get("enabled", True)),
                    "status": record.get("status"),
                    "api_key_set": bool(record.get("api_key_set")),
                    "api_key_hint": record.get("api_key_hint"),
                    "models": list(record.get("models") or []),
                    "cloud_eligible": ok,
                    "reason": reason,
                }
            )
        return views

    def routing_options(self, project_id: str | None = None) -> dict[str, Any]:
        """Stage-level local/cloud routing options for the settings UI.

        ``project_id`` is optional; when omitted every stage defaults to local.
        Endpoint views never expose the API key — only ``api_key_set`` / hint.
        """

        project = self.get_project(project_id) if project_id else None
        capabilities = self.providers.capabilities()
        endpoints = self._list_endpoint_views()
        cloud_ready = any(item["cloud_eligible"] for item in endpoints)

        stages_out: list[dict[str, Any]] = []
        for stage in routing.STAGES:
            route = routing.route_for(project, stage)
            kind = routing.STAGE_KINDS[stage]
            endpoint_id = route["endpoint_id"]
            endpoint_name = ""
            if endpoint_id:
                match = next((item for item in endpoints if item["id"] == endpoint_id), None)
                endpoint_name = str(match["name"]) if match else ""
            local_ready = bool((capabilities.get(kind) or {}).get("available"))
            stages_out.append(
                {
                    "stage": stage,
                    "kind": kind,
                    "label": routing.STAGE_LABELS[stage],
                    "mode": route["mode"],
                    "cloud_supported": stage in routing.CLOUD_SUPPORTED_STAGES,
                    "endpoint_id": endpoint_id,
                    "endpoint_name": endpoint_name,
                    "model": route["model"],
                    "voice": route["voice"],
                    "local_ready": local_ready,
                    "cloud_ready": cloud_ready,
                    "note": routing.STAGE_NOTES[stage],
                }
            )
        active_cloud = [item["stage"] for item in stages_out if item["mode"] == "cloud"]
        return {
            "stages": stages_out,
            "endpoints": endpoints,
            "external_notice": (
                "云端模型为第三方服务；API Key 仅保存在本机「外部模型服务」配置中，"
                "项目文档、导出包与日志都不会保存任何凭据。"
            ),
            "has_cloud_routes": bool(active_cloud),
            "active_cloud_stages": active_cloud,
        }

    def update_stage_routing(self, project_id: str, stage: str, config: dict[str, Any]) -> dict[str, Any]:
        """Validate and persist the per-stage local/cloud route; returns the full project."""

        if stage not in routing.STAGES:
            raise DramaValidationError(f"未知阶段：{stage}；可选：{', '.join(routing.STAGES)}")
        raw = _require_dict(config, "环节路由配置")
        # 仅保留四个允许字段；任何 api_key / secret / token / header 等凭据一律静默丢弃。
        clean = {
            "mode": str(raw.get("mode") or "local").strip().lower(),
            "endpoint_id": str(raw.get("endpoint_id") or "").strip(),
            "model": str(raw.get("model") or "").strip(),
            "voice": str(raw.get("voice") or "").strip(),
        }
        if clean["mode"] not in routing.VALID_MODES:
            raise DramaValidationError("模式必须是 local（本机）或 cloud（云端）")
        if clean["mode"] == "local":
            clean["endpoint_id"] = ""
            clean["model"] = ""
            clean["voice"] = ""
        else:
            if stage not in routing.CLOUD_SUPPORTED_STAGES:
                raise DramaValidationError(f"「{routing.STAGE_LABELS[stage]}」仅支持本机运行，不能切换云端")
            service = self._endpoint_service()
            if service is None:
                raise DramaValidationError("当前环境缺少本地数据目录，无法读取模型服务端点配置")
            if not clean["endpoint_id"]:
                raise DramaValidationError("云端路由需要选择一个模型服务端点")
            try:
                record = service.get_endpoint(clean["endpoint_id"])
            except Exception:  # noqa: BLE001 - missing / corrupt endpoint record
                raise DramaValidationError(f"云端模型服务端点不存在或已损坏：{clean['endpoint_id']}") from None
            ok, reason = routing.cloud_eligible(record)
            if not ok:
                raise DramaValidationError(reason or "云端模型服务端点不可用")
            if not clean["model"]:
                clean["model"] = str(record.get("model") or (record.get("models") or [None])[0] or "").strip()
            if not clean["model"]:
                raise DramaValidationError("云端模型未指定模型名，请先选择模型")
        with self.store.lock:
            project = self.store.load_project(project_id)
            settings = models.normalize_settings(project.get("settings"))
            routing_map = settings.setdefault("stage_routing", {})
            routing_map[stage] = clean
            settings["stage_routing"] = routing.normalize_stage_routing(settings["stage_routing"])
            project["settings"] = settings
            project["revision"] = int(project.get("revision") or 1) + 1
            project["updated_at"] = now_iso()
            refresh_project(project)
            self.store.save_project(project)
        self._log(
            project_id,
            f"环节「{routing.STAGE_LABELS[stage]}」路由已更新为：{clean['mode']}",
            stage=stage,
        )
        return _with_edit_hint(project)

    # ------------------------------------------------------------- storage / delete
    def project_storage(self, project_id: str, *, force: bool = False) -> dict[str, Any]:
        """Recursive project-dir size / file count, with a short TTL cache."""

        root = self.store.project_dir(project_id)
        now = time.monotonic()
        cached = self._storage_cache.get(project_id)
        if cached and not force and now - cached[0] < 30:
            return {"bytes": cached[1], "files": cached[2], "cached": True}
        files = 0
        total = 0
        if root.is_dir():
            for path in root.rglob("*"):
                if path.is_file():
                    files += 1
                    try:
                        total += path.stat().st_size
                    except OSError:
                        continue
        self._storage_cache[project_id] = (now, total, files)
        return {"bytes": total, "files": files, "cached": False}

    @staticmethod
    def _approved_characters(project: dict[str, Any]) -> list[dict[str, Any]]:
        return [c for c in project.get("characters") or [] if c.get("status") == "approved"]

    @staticmethod
    def _approved_assets(project: dict[str, Any]) -> list[dict[str, Any]]:
        return [a for a in project.get("assets") or [] if a.get("status") == "approved"]

    def project_delete_preview(self, project_id: str) -> dict[str, Any]:
        """Summarize what deletion will remove (files, size, roles, episodes, shots, exports)."""

        project = self.store.load_project(project_id)
        storage = self.project_storage(project_id, force=True)
        episodes = project.get("episodes") or []
        shots = sum(len(scene.get("shots") or []) for ep in episodes for scene in ep.get("scenes") or [])
        characters = project.get("characters") or []
        assets = project.get("assets") or []
        exports = project.get("exports") or []
        approved_chars = self._approved_characters(project)
        approved_assets = self._approved_assets(project)
        return {
            "project_id": project_id,
            "title": project.get("title"),
            "file_count": storage["files"],
            "storage_bytes": storage["bytes"],
            "characters": len(characters),
            "characters_approved": len(approved_chars),
            "assets": len(assets),
            "assets_approved": len(approved_assets),
            "episodes": len(episodes),
            "shots": shots,
            "exports": len(exports),
            "has_approved": bool(approved_chars or approved_assets),
        }

    def issue_delete_token(self, project_id: str, *, force_approved: bool = False) -> str:
        """Issue a one-time delete confirmation token bound to ``project_id``.

        Callers must only request it after an explicit user confirmation (or
        after the works layer has verified its own one-time token).
        """

        token = secrets.token_urlsafe(24)
        now = time.time()
        with self._delete_lock:
            for key in [k for k, v in self._delete_tokens.items() if float(v.get("expires_at") or 0) <= now]:
                self._delete_tokens.pop(key, None)
            self._delete_tokens[token] = {
                "project_id": str(project_id),
                "force_approved": bool(force_approved),
                "issued_at": now,
                "expires_at": now + self._delete_token_ttl,
            }
        return token

    def _consume_delete_token(self, project_id: str, confirm_token: str | None, *, force_approved: bool) -> None:
        token = str(confirm_token or "").strip()
        if not token:
            raise DramaError("删除项目需要确认令牌 confirm_token；请先确认删除并签发一次性令牌。")
        now = time.time()
        with self._delete_lock:
            for key in [k for k, v in self._delete_tokens.items() if float(v.get("expires_at") or 0) <= now]:
                self._delete_tokens.pop(key, None)
            record = self._delete_tokens.get(token)
            if record is None or str(record.get("project_id") or "") != str(project_id):
                raise DramaError("删除确认令牌无效、已过期或与项目不匹配；未删除任何文件。")
            if force_approved and not record.get("force_approved"):
                raise DramaError("该项目含定稿角色/资产，确认令牌未包含定稿确认；未删除任何文件。")
            # 一次性令牌：全部校验通过后才消费。
            self._delete_tokens.pop(token, None)

    def delete_project(
        self,
        project_id: str,
        *,
        confirm_approved: bool = False,
        confirm_token: str | None = None,
    ) -> bool:
        """Delete a project and its artifacts.

        Service-layer guard (applies equally to desktop in-process calls and
        HTTP/CLI callers):
        * an approved character/asset requires ``confirm_approved=True`` AND a
          token issued with ``force_approved=True``;
        * every deletion requires a valid one-time ``confirm_token`` bound to
          this project, even for drafts.
        """

        project = self.store.load_project(project_id)
        approved_chars = self._approved_characters(project)
        approved_assets = self._approved_assets(project)
        has_approved = bool(approved_chars or approved_assets)
        if has_approved and not confirm_approved:
            raise DramaError(
                "该项目含定稿资产（已定稿角色 "
                f"{len(approved_chars)} 个、定稿资产 {len(approved_assets)} 个），"
                "需要二次确认后才能删除；未确认前不会移除任何文件。"
            )
        self._consume_delete_token(project_id, confirm_token, force_approved=has_approved)
        with self.store.lock:
            removed = self.store.delete_project(project_id)
        if removed:
            self._storage_cache.pop(project_id, None)
            self._log(
                "_global",
                f"删除项目：{project_id}（含产物文件、任务记录与日志；confirm_token 已校验）",
            )
        return removed

    def interrupted_projects(self) -> list[dict[str, Any]]:
        """Projects left unfinished after a crash / failed run, for the "继续上次" banner."""

        interrupted: list[dict[str, Any]] = []
        for pid in self.store.project_ids():
            try:
                project = self.store.load_project(pid)
            except DramaError:
                continue
            progress = project_progress(project)
            if int(progress.get("percent") or 0) >= 100:
                continue
            tasks = self.store.list_tasks(project_id=pid, limit=20)
            failed = [t for t in tasks if str(t.get("status") or "") == "failed"]
            if not failed:
                continue
            last = failed[0]
            reason = str(last.get("error") or "")
            reconciled = RECONCILE_INTERRUPTED_MESSAGE in reason
            # 只要存在失败任务且项目未完成，就纳入续跑范围（崩溃对账 / 阶段失败均覆盖）。
            interrupted.append(
                {
                    "project_id": pid,
                    "title": project.get("title"),
                    "stage": progress.get("current_stage"),
                    "stage_label": STAGE_LABELS.get(progress.get("current_stage") or "", ""),
                    "shots_done": progress.get("shots_done", 0),
                    "shots_total": progress.get("shots_total", 0),
                    "shots_failed": progress.get("shots_failed", 0),
                    "task_id": last.get("id"),
                    "error": reason,
                    "reconciled": reconciled,
                }
            )
        return interrupted

    # ---------------------------------------------------------------- structure
    def _mutate(self, project_id: str, fn: Any) -> Any:
        """Load → mutate → bump revision → refresh → save (atomic under the store lock)."""

        with self.store.lock:
            project = self.store.load_project(project_id)
            result = fn(project)
            project["revision"] = int(project.get("revision") or 1) + 1
            project["updated_at"] = now_iso()
            refresh_project(project)
            self.store.save_project(project)
            return result

    def add_episode(self, project_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Append an episode; new episodes are never empty shells by default.

        Scene source priority (``payload``):
        1. ``scenes`` list — use it verbatim;
        2. ``scenes_source`` / ``source`` = ``"copy"`` (default target: previous episode) or
           ``copy_from`` = episode id / ``"previous"`` / ``"first"`` — deep-copy that episode's scenes;
        3. otherwise (``"genre"`` default, or ``"empty"`` to opt out) — build scenes/shots from the
           project's genre template so 「继续制作」/分镜流程 can carry on immediately.
        """

        data = _require_dict(payload or {}, "剧集数据")
        default_up = (self.store.load_project(project_id).get("settings") or {}).get("upscale")

        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            episodes = project.setdefault("episodes", [])
            if len(episodes) >= models.MAX_EPISODES:
                raise DramaValidationError(f"单个项目最多 {models.MAX_EPISODES} 集")
            index = len(episodes) + 1
            episode = normalize_episode(
                {"title": data.get("title") or "", "summary": data.get("summary") or ""},
                index=index,
                default_upscale=default_up,
            )
            raw_scenes = data.get("scenes") if isinstance(data.get("scenes"), list) else []
            source = str(data.get("scenes_source") or data.get("source") or "").strip().lower()
            copy_from = data.get("copy_from")
            if raw_scenes:
                generated_from = "explicit"
                scene_items = raw_scenes
            elif source == "empty":
                generated_from = "empty"
                scene_items = []
            elif copy_from not in (None, "") or source in {"copy", "previous", "prev", "reuse"}:
                generated_from = "copy"
                source_ep: dict[str, Any] | None = None
                if copy_from in (None, "", "previous", "prev", "last"):
                    source_ep = episodes[-1] if episodes else None
                elif copy_from in ("first", 1, "1"):
                    source_ep = episodes[0] if episodes else None
                else:
                    try:
                        source_ep = find_episode(project, str(copy_from))
                    except DramaNotFound as exc:
                        raise DramaNotFound(f"要复用的剧集不存在：{copy_from}") from exc
                if source_ep is None:
                    generated_from = "empty"
                    scene_items = []
                else:
                    copied = copy.deepcopy(source_ep.get("scenes") or [])
                    for scene in copied:
                        if not isinstance(scene, dict):
                            continue
                        scene.pop("id", None)
                        for shot in scene.get("shots") or []:
                            if isinstance(shot, dict):
                                shot.pop("id", None)
                                shot.pop("stages", None)
                                shot.pop("history", None)
                    scene_items = copied
                    if not episode.get("summary") and source_ep.get("summary"):
                        episode["summary"] = source_ep["summary"]
            else:
                generated_from = "genre"
                built = self.templates.build_storyboard(
                    str(project.get("genre") or ""),
                    title=str(project.get("title") or ""),
                    premise=str(project.get("logline") or project.get("synopsis") or ""),
                    episodes=1,
                    style_pack=str((project.get("style") or {}).get("style_pack") or ""),
                )
                built_ep = (built.get("episodes") or [{}])[0]
                scene_items = list(built_ep.get("scenes") or [])
            episode["scenes"] = [
                normalize_scene(item, index=pos, default_upscale=default_up)
                for pos, item in enumerate(scene_items, start=1)
                if isinstance(item, dict)
            ]
            episodes.append(episode)
            reindex_project(project)
            prompts.apply_prompt_defaults(project)
            shots = sum(len(scene.get("shots") or []) for scene in episode["scenes"])
            result = copy.deepcopy(episode)
            result["generation"] = {"source": generated_from, "scenes": len(episode["scenes"]), "shots": shots}
            return result

        return self._mutate(project_id, _apply)

    def update_episode(self, project_id: str, episode_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        changes = _pick(_require_dict(patch, "剧集更新"), EPISODE_PATCH_KEYS)

        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            episode = find_episode(project, episode_id)
            for key, value in changes.items():
                if key == "title":
                    episode[key] = str(value or "").strip()[:120] or f"第 {episode.get('index') or 1} 集"
                else:
                    episode[key] = str(value or "").strip()[:1200]
            return episode

        return self._mutate(project_id, _apply)

    def remove_episode(self, project_id: str, episode_id: str) -> dict[str, Any]:
        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            episode = find_episode(project, episode_id)
            if len(project.get("episodes") or []) <= models.MIN_EPISODES:
                raise DramaStateError("项目至少保留 1 集：不能删除最后一集，请先「新增一集」再删除旧集")
            project["episodes"].remove(episode)
            reindex_project(project)
            return {"removed": episode_id}

        return self._mutate(project_id, _apply)

    def add_scene(self, project_id: str, episode_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = _require_dict(payload or {}, "场次数据")
        default_up = (self.store.load_project(project_id).get("settings") or {}).get("upscale")

        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            episode = find_episode(project, episode_id)
            scene = normalize_scene(data, index=len(episode.get("scenes") or []) + 1, default_upscale=default_up)
            episode.setdefault("scenes", []).append(scene)
            reindex_project(project)
            return scene

        return self._mutate(project_id, _apply)

    def update_scene(self, project_id: str, scene_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        changes = _pick(_require_dict(patch, "场次更新"), SCENE_PATCH_KEYS)

        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            _episode, scene = find_scene(project, scene_id)
            for key, value in changes.items():
                if key == "characters":
                    scene["characters"] = models._str_list(value)
                else:
                    scene[key] = str(value or "").strip()[:800]
            return scene

        return self._mutate(project_id, _apply)

    def remove_scene(self, project_id: str, scene_id: str) -> dict[str, Any]:
        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            episode, scene = find_scene(project, scene_id)
            episode["scenes"].remove(scene)
            reindex_project(project)
            return {"removed": scene_id}

        return self._mutate(project_id, _apply)

    def add_shot(self, project_id: str, scene_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = _require_dict(payload or {}, "镜头数据")
        default_up = (self.store.load_project(project_id).get("settings") or {}).get("upscale")

        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            if shot_total(project) >= MAX_SHOTS:
                raise DramaValidationError(f"单个项目最多 {MAX_SHOTS} 个镜头")
            _episode, scene = find_scene(project, scene_id)
            shot = normalize_shot(data, index=len(scene.get("shots") or []) + 1, default_upscale=default_up)
            prompts.apply_prompt_defaults(
                {
                    **project,
                    "episodes": [
                        {
                            "scenes": [
                                {
                                    "location": scene.get("location"),
                                    "time_of_day": scene.get("time_of_day"),
                                    "shots": [shot],
                                }
                            ]
                        }
                    ],
                }
            )
            scene.setdefault("shots", []).append(shot)
            reindex_project(project)
            return shot

        return self._mutate(project_id, _apply)

    def update_shot(self, project_id: str, shot_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        changes = _pick(_require_dict(patch, "镜头更新"), SHOT_PATCH_KEYS)
        if not changes:
            raise DramaValidationError("没有可更新的镜头字段")
        default_up = (self.store.load_project(project_id).get("settings") or {}).get("upscale")

        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            _episode, _scene, shot = find_shot(project, shot_id)
            merged = {**shot, **{key: copy.deepcopy(value) for key, value in changes.items() if key != "upscale"}}
            if "upscale" in changes:
                merged["upscale"] = changes["upscale"] if isinstance(changes["upscale"], dict) else None
            normalized = normalize_shot(merged, index=int(shot.get("index") or 1), default_upscale=default_up)
            normalized["index"] = shot.get("index", normalized["index"])
            shot.clear()
            shot.update(normalized)
            return shot

        return self._mutate(project_id, _apply)

    def remove_shot(self, project_id: str, shot_id: str) -> dict[str, Any]:
        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            _episode, scene, shot = find_shot(project, shot_id)
            scene["shots"].remove(shot)
            reindex_project(project)
            return {"removed": shot_id}

        return self._mutate(project_id, _apply)

    # ------------------------------------------------------------- characters
    def upsert_character(self, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        data = _require_dict(payload, "角色数据")

        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            existing = None
            if data.get("id"):
                existing = find_character(project, str(data["id"]))
            if existing is not None:
                merged = {
                    **existing,
                    **copy.deepcopy(data),
                    "id": existing["id"],
                    "three_view": {**existing.get("three_view", {}), **(data.get("three_view") or {})},
                    "voice": {**existing.get("voice", {}), **(data.get("voice") or {})},
                }
                normalized = normalize_character(merged)
                normalized["updated_at"] = now_iso()
                existing.clear()
                existing.update(normalized)
                return existing
            character = normalize_character(data)
            character["status"] = "draft" if not data.get("status") else character["status"]
            project.setdefault("characters", []).append(character)
            return character

        return self._mutate(project_id, _apply)

    def approve_character(self, project_id: str, character_id: str, approved: bool = True) -> dict[str, Any]:
        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            character = find_character(project, character_id)
            character["status"] = "approved" if approved else "rejected"
            character["needs_approval"] = not approved
            character["updated_at"] = now_iso()
            return character

        return self._mutate(project_id, _apply)

    def remove_character(self, project_id: str, character_id: str) -> dict[str, Any]:
        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            character = find_character(project, character_id)
            project["characters"].remove(character)
            return {"removed": character_id}

        return self._mutate(project_id, _apply)

    # ------------------------------------------------------------------ assets
    def upsert_asset(self, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        data = _require_dict(payload, "资产数据")

        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            existing = None
            if data.get("id"):
                existing = models.find_asset(project, str(data["id"]))
            if existing is not None:
                merged = {**existing, **copy.deepcopy(data), "id": existing["id"]}
                normalized = normalize_asset(merged)
                normalized["updated_at"] = now_iso()
                existing.clear()
                existing.update(normalized)
                return existing
            asset = normalize_asset(data)
            project.setdefault("assets", []).append(asset)
            return asset

        return self._mutate(project_id, _apply)

    def approve_asset(self, project_id: str, asset_id: str, approved: bool = True) -> dict[str, Any]:
        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            asset = models.find_asset(project, asset_id)
            asset["status"] = "approved" if approved else "rejected"
            asset["updated_at"] = now_iso()
            return asset

        return self._mutate(project_id, _apply)

    def remove_asset(self, project_id: str, asset_id: str) -> dict[str, Any]:
        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            asset = models.find_asset(project, asset_id)
            project["assets"].remove(asset)
            return {"removed": asset_id}

        return self._mutate(project_id, _apply)

    # ----------------------------------------------------- style / storyboard
    def apply_style(self, project_id: str, style_pack_id: str) -> dict[str, Any]:
        pack = self.templates.style_of(style_pack_id)
        if not pack:
            raise DramaNotFound(f"风格包不存在：{style_pack_id}")

        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            updated_style = self.templates.build_style(style_pack_id, base=project.get("style") or {})
            if pack.get("positive"):
                updated_style["positive"] = pack["positive"]
            project["style"] = normalize_project({"style": updated_style})["style"]
            project["style"]["positive"] = str(pack.get("positive") or "")
            project["settings"]["style"] = copy.deepcopy(project["style"])
            for _ep, scene, shot in models.iter_shots(project):
                if not shot.get("location") and scene.get("location"):
                    shot["location"] = scene["location"]
                shot["image_prompt"] = prompts.compose_image_prompt(
                    shot, characters=project.get("characters"), assets=project.get("assets"), style=project["style"]
                )
                shot["video_prompt"] = prompts.compose_video_prompt(
                    shot, characters=project.get("characters"), assets=project.get("assets"), style=project["style"]
                )
                shot["negative_prompt"] = prompts.compose_negative_prompt(project["style"])
            return project

        return self._mutate(project_id, _apply)

    def regenerate_prompts(self, project_id: str, shot_id: str | None = None) -> dict[str, Any]:
        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            targets = [find_shot(project, shot_id)[2]] if shot_id else [s for _e, _sc, s in models.iter_shots(project)]
            style = project.get("style") or {}
            for _ep, scene, shot in models.iter_shots(project):
                if not shot.get("location") and scene.get("location"):
                    shot["location"] = scene["location"]
                if not shot.get("time_of_day") and scene.get("time_of_day"):
                    shot["time_of_day"] = scene["time_of_day"]
            for shot in targets:
                shot["image_prompt"] = prompts.compose_image_prompt(
                    shot, characters=project.get("characters"), assets=project.get("assets"), style=style
                )
                shot["video_prompt"] = prompts.compose_video_prompt(
                    shot, characters=project.get("characters"), assets=project.get("assets"), style=style
                )
                shot["negative_prompt"] = prompts.compose_negative_prompt(style)
                raw_whitebox = shot.get("whitebox")
                whitebox: dict[str, Any] = raw_whitebox if isinstance(raw_whitebox, dict) else {}
                action_id = str(whitebox.get("action_template") or "")
                template = None
                if action_id and self.templates.has("action_templates", action_id):
                    template = self.templates.get("action_templates", action_id)
                descriptor = prompts.compose_whitebox_prompt(shot, template)
                whitebox.update(
                    {
                        k: descriptor[k]
                        for k in ("action_template", "motion", "frames", "prompt")
                        if descriptor.get(k) not in (None, "")
                    }
                )
                shot["whitebox"] = whitebox
                shot["updated_at"] = now_iso()
            return {"updated": len(targets), "project_id": project_id}

        return self._mutate(project_id, _apply)

    def generate_storyboard(
        self,
        project_id: str,
        *,
        genre: str | None = None,
        premise: str | None = None,
        episodes: int | None = None,
        template_id: str | None = None,
        style_pack: str | None = None,
    ) -> dict[str, Any]:
        """(Re)build episodes / characters / assets from a template or genre preset."""

        def _apply(project: dict[str, Any]) -> dict[str, Any]:
            if template_id and self.templates.has("project_templates", template_id):
                built = self.templates.build_project_payload(
                    template_id,
                    title=str(project.get("title") or ""),
                    premise=str(premise if premise is not None else (project.get("logline") or "")),
                    genre=genre or str(project.get("genre") or ""),
                    style_pack=style_pack or str((project.get("style") or {}).get("style_pack") or ""),
                )
            else:
                built = self.templates.build_project_payload(
                    None,
                    title=str(project.get("title") or ""),
                    premise=str(
                        premise if premise is not None else (project.get("logline") or project.get("synopsis") or "")
                    ),
                    genre=genre or str(project.get("genre") or ""),
                    episodes=int(episodes or max(1, len(project.get("episodes") or []) or 1)),
                    style_pack=style_pack or str((project.get("style") or {}).get("style_pack") or ""),
                )
            keep_id = project["id"]
            pipeline = project.get("pipeline") or {}
            exports = project.get("exports") or []
            created = project.get("created_at")
            project.clear()
            project.update(built)
            project["id"] = keep_id
            project["pipeline"] = pipeline
            project["exports"] = exports
            project["created_at"] = created
            project["pipeline"]["script"] = {
                "status": "done",
                "task_id": None,
                "attempts": int((pipeline.get("script") or {}).get("attempts") or 0) + 1,
                "simulated": False,
                "note": "已按模板重新生成分镜骨架",
                "error": None,
                "updated_at": now_iso(),
            }
            if genre:
                project["genre"] = genre
            if premise is not None:
                project["logline"] = str(premise)[:300]
                project["synopsis"] = str(premise)[:2000]
            prompts.apply_prompt_defaults(project)
            return project

        return self._mutate(project_id, _apply)

    def apply_genre(
        self,
        project_id: str,
        payload: dict[str, Any] | None = None,
        *,
        genre: str | None = None,
        premise: str | None = None,
        style_pack: str | None = None,
        mode: str | None = None,
    ) -> dict[str, Any]:
        """Apply a built-in / custom genre to a project and (re)build its storyboard.

        Works on blank projects created with "先建后选" as well as on projects that
        already have storyboards.  ``mode``:
        - ``replace`` (default; aliases regenerate / overwrite / rebuild / full):
          rebuild scenes & shots of every episode from the genre skeleton;
        - ``fill`` (aliases empty / append / keep): only fill missing pieces —
          episodes without scenes get the genre skeleton, existing scenes/shots stay.

        Always preserved: project title, notes, created_at, exports/pipeline history,
        existing characters & assets (kept with their ids/approval/refs; only missing
        template entries are appended by name), episode ids/titles and logline when
        the project already has one and no new ``premise`` is passed.
        """

        data = _require_dict(payload if payload is not None else {}, "应用题材数据")
        genre_id = str(genre if genre is not None else (data.get("genre") or data.get("genre_id") or "")).strip()
        mode_raw = (
            str(mode if mode is not None else (data.get("mode") or data.get("scenes_mode") or "")).strip().lower()
        )
        apply_mode = APPLY_GENRE_MODES.get(mode_raw, "")
        if not apply_mode:
            raise DramaValidationError(f"未知的应用方式：{mode_raw}；可选 replace（重新生成分镜）或 fill（仅补全空项）")
        style_id = str(style_pack if style_pack is not None else (data.get("style_pack") or "")).strip()
        premise_raw = premise if premise is not None else data.get("premise")
        premise_text = None if premise_raw is None else str(premise_raw).strip()

        with self.store.lock:
            project = self.store.load_project(project_id)
            genre_id = genre_id or str(project.get("genre") or "").strip()
            if not genre_id:
                raise DramaValidationError("请先选择题材（genre），再应用题材并生成分镜")
            if not self.templates.has("genres", genre_id):
                raise DramaNotFound(f"题材不存在：{genre_id}")
            if style_id and not self.templates.has("style_packs", style_id):
                raise DramaNotFound(f"风格包不存在：{style_id}")
            genre_tpl = self.templates.get("genres", genre_id)
            genre_name = str(genre_tpl.get("name") or genre_id)
            story = genre_tpl.get("story") or {}
            previous_genre = str(project.get("genre") or "")
            existing_shots_before = shot_total(project)
            existing_characters = len(project.get("characters") or [])
            existing_assets = len(project.get("assets") or [])

            # 1) genre / template marker / premise (title & notes untouched, existing premise kept)
            project["genre"] = genre_id
            current_template = str(project.get("template_id") or "")
            if not current_template or current_template.startswith("genre:"):
                project["template_id"] = f"genre:{genre_id}"
            if premise_text:
                project["logline"] = premise_text[:300]
                project["synopsis"] = premise_text[:2000]
            elif not str(project.get("logline") or project.get("synopsis") or "").strip():
                project["logline"] = str(story.get("logline") or "")[:300]
                project["synopsis"] = str(story.get("synopsis") or "")[:2000]

            # 2) style pack: explicit wins; otherwise adopt genre default when first choosing or switching genre.
            current_style_pack = str((project.get("style") or {}).get("style_pack") or "")
            if style_id:
                chosen_style = style_id
            elif not previous_genre or previous_genre != genre_id:
                chosen_style = str(genre_tpl.get("style_pack") or current_style_pack or models.DEFAULT_STYLE)
            else:
                chosen_style = current_style_pack or str(genre_tpl.get("style_pack") or models.DEFAULT_STYLE)
            if chosen_style:
                built_style = self.templates.build_style(chosen_style, base=project.get("style") or {})
                built_style["style_pack"] = chosen_style
                project["style"] = normalize_project({"style": built_style})["style"]
                project["style"]["style_pack"] = chosen_style
                project["settings"]["style"] = copy.deepcopy(project["style"])

            # 3) merge characters & assets: keep existing entries (ids/approvals/refs survive), append missing by name.
            kept_character_ids = {str(c.get("id")) for c in project.get("characters") or []}
            existing_character_names = {str(c.get("name") or "").strip() for c in project.get("characters") or []}
            characters_added: list[str] = []
            for raw in story.get("characters") or []:
                name = str(raw.get("name") or "").strip()
                if not name or name in existing_character_names:
                    continue
                entry = copy.deepcopy(raw)
                entry.pop("id", None)
                normalized_char = models.normalize_character(entry)
                if normalized_char["id"] in kept_character_ids:
                    continue
                project["characters"].append(normalized_char)
                existing_character_names.add(name)
                characters_added.append(name)
            existing_asset_names = {str(a.get("name") or "").strip() for a in project.get("assets") or []}
            assets_added: list[str] = []
            for raw in story.get("assets") or []:
                name = str(raw.get("name") or "").strip()
                if not name or name in existing_asset_names:
                    continue
                entry = copy.deepcopy(raw)
                entry.pop("id", None)
                project["assets"].append(models.normalize_asset(entry))
                existing_asset_names.add(name)
                assets_added.append(name)

            # 4) episodes / scenes
            episodes = project.setdefault("episodes", [])
            if not episodes:
                project["episodes"] = [models.normalize_episode({"title": "第 1 集"}, index=1)]
                episodes = project["episodes"]
            default_up = (project.get("settings") or {}).get("upscale")
            built = self.templates.build_storyboard(
                genre_id,
                title=str(project.get("title") or ""),
                premise=str(project.get("logline") or ""),
                episodes=1,
                style_pack=chosen_style or None,
            )
            tpl_scenes = (built.get("episodes") or [{}])[0].get("scenes") or []
            generated_scenes = 0
            generated_shots = 0
            touched_episodes = 0
            filled_episodes = 0
            multi = len(episodes) > 1

            def _build_scenes(episode_index: int) -> list[dict[str, Any]]:
                scenes: list[dict[str, Any]] = []
                for s_idx, scene_raw in enumerate(tpl_scenes, start=1):
                    scene_copy = copy.deepcopy(scene_raw)
                    for shot in scene_copy.get("shots") or []:
                        shot.pop("id", None)
                        shot.pop("updated_at", None)
                    if multi:
                        scene_copy["title"] = f"{scene_copy.get('title')}（第 {episode_index} 集）"
                    scenes.append(models.normalize_scene(scene_copy, index=s_idx, default_upscale=default_up))
                return scenes

            if apply_mode == "replace":
                for pos, ep in enumerate(episodes, start=1):
                    ep["scenes"] = _build_scenes(pos)
                    for scene in ep["scenes"]:
                        generated_scenes += 1
                        for shot in scene.get("shots") or []:
                            shot["updated_at"] = now_iso()
                            generated_shots += 1
                    if not str(ep.get("summary") or "").strip():
                        ep["summary"] = str(story.get("episode_summary") or "")[:1200]
                    touched_episodes += 1
                note = (
                    f"已按题材「{genre_name}」重新生成 {touched_episodes} 集的分镜骨架"
                    f"（{generated_scenes} 场 / {generated_shots} 镜）"
                )
            else:
                for pos, ep in enumerate(episodes, start=1):
                    if ep.get("scenes"):
                        continue
                    ep["scenes"] = _build_scenes(pos)
                    for scene in ep["scenes"]:
                        generated_scenes += 1
                        for shot in scene.get("shots") or []:
                            shot["updated_at"] = now_iso()
                            generated_shots += 1
                    if not str(ep.get("summary") or "").strip():
                        ep["summary"] = str(story.get("episode_summary") or "")[:1200]
                    touched_episodes += 1
                    filled_episodes += 1
                if filled_episodes:
                    note = (
                        f"已按题材「{genre_name}」补全 {filled_episodes} 个空剧集的场景与镜头"
                        f"（{generated_scenes} 场 / {generated_shots} 镜），已有分镜保持不变"
                    )
                else:
                    note = f"题材「{genre_name}」已切换；现有分镜保持不变（没有空剧集需要补全）"

            models.reindex_project(project)
            prompts.apply_prompt_defaults(project)
            if shot_total(project) > 0:
                script_state = project["pipeline"].setdefault("script", {})
                script_state.update(
                    {
                        "status": "done",
                        "simulated": False,
                        "note": note,
                        "error": None,
                        "updated_at": now_iso(),
                    }
                )
            project["revision"] = int(project.get("revision") or 1) + 1
            project["updated_at"] = now_iso()
            refresh_project(project)
            self.store.save_project(project)
            report: dict[str, Any] = {
                "mode": apply_mode,
                "genre": genre_id,
                "genre_name": genre_name,
                "genre_source": str(genre_tpl.get("source") or "builtin"),
                "style_pack": chosen_style,
                "premise": str(project.get("logline") or ""),
                "title": str(project.get("title") or ""),
                "episodes": len(episodes),
                "scenes": sum(len(ep.get("scenes") or []) for ep in episodes),
                "shots": shot_total(project),
                "scenes_generated": generated_scenes,
                "shots_generated": generated_shots,
                "episodes_touched": touched_episodes,
                "filled_episodes": filled_episodes,
                "characters_added": characters_added,
                "characters_kept": existing_characters,
                "assets_added": assets_added,
                "assets_kept": existing_assets,
                "replaced_existing": apply_mode == "replace" and existing_shots_before > 0,
                "preserved": [
                    "标题",
                    "备注",
                    "已有角色/资产（含 id、定稿与引用）",
                    "已有剧集 id/标题",
                    "制作历史与导出记录",
                ],
                "note": note,
            }
            hinted = _with_edit_hint(project)
        self._log(project_id, f"应用题材：{genre_name}（{apply_mode}，{note}）")
        return {"project": hinted, "applied": report}

    # ---------------------------------------------------------------- pipeline
    def continue_project(
        self,
        project_id: str,
        *,
        stages: list[str] | None = None,
        skip_stages: list[str] | None = None,
        force: bool = False,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return self.pipeline.continue_project(
            project_id,
            stages=stages,
            skip_stages=skip_stages,
            force=force,
            idempotency_key=idempotency_key,
        )

    def run_shot(
        self,
        project_id: str,
        shot_id: str,
        *,
        stages: list[str] | None = None,
        force: bool = True,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return self.pipeline.run_shot(project_id, shot_id, stages=stages, force=force, idempotency_key=idempotency_key)

    def rerun_failed(
        self,
        project_id: str,
        *,
        stages: list[str] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return self.pipeline.rerun_failed(project_id, stages=stages, idempotency_key=idempotency_key)

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        return self.pipeline.cancel_task(task_id)

    def list_tasks(self, project_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return [task_brief(task) for task in self.store.list_tasks(project_id=project_id, limit=limit)]

    def get_task(self, task_id: str) -> dict[str, Any]:
        return self.store.load_task(task_id)

    def task_logs(self, task_id: str, limit: int = 200) -> list[dict[str, Any]]:
        task = self.store.load_task(task_id)
        return self.store.read_logs(str(task.get("project_id") or ""), limit=limit, task_id=task_id)

    def project_logs(self, project_id: str, limit: int = 200) -> list[dict[str, Any]]:
        return self.store.read_logs(project_id, limit=limit)

    # --------------------------------------------------------- progress/export
    def progress(self, project_id: str) -> dict[str, Any]:
        return project_progress(self.get_project(project_id))

    def export_checklist(self, project_id: str) -> dict[str, Any]:
        return build_checklist(self.get_project(project_id))

    # ------------------------------------------------------------------- log
    def _log(
        self,
        project_id: str,
        message: str,
        *,
        level: str = "info",
        stage: str | None = None,
        task_id: str | None = None,
        shot_id: str | None = None,
    ) -> None:
        self.store.append_log(
            project_id, {"task_id": task_id, "stage": stage, "shot_id": shot_id, "level": level, "message": message}
        )


__all__ = ["DramaService"]
