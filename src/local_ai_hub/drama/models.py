"""Domain model for AI comic-drama (AI 漫剧) projects.

Plain-JSON data structures with builders, normalisers and progress helpers so
that the REST API, CLI, MCP tools, desktop page and export packs share exactly
one schema.  All user-facing error messages are Chinese and safe to show.
"""

from __future__ import annotations

import copy
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from .routing import normalize_stage_routing, sanitize_sensitive

SCHEMA = "local-ai-hub.drama.project"
SCHEMA_VERSION = 1
TEMPLATE_PACK_SCHEMA = "local-ai-hub.drama.template_pack"
PACK_SCHEMA_VERSION = 1

CST = timezone(timedelta(hours=8))
MAX_TITLE = 120
MAX_TEXT = 4000
MAX_SHOTS = 600
MAX_TASKS_KEPT = 200
ID_RE = re.compile(r"^[a-z]{2,4}_[0-9a-f]{8,16}$")


class DramaError(ValueError):
    """Base user-facing drama error."""


class DramaNotFound(DramaError):
    """Requested project / episode / scene / shot / character / asset does not exist."""


class DramaValidationError(DramaError):
    """Payload failed schema validation."""


class DramaStateError(DramaError):
    """Operation is not allowed in the current state."""


# --------------------------------------------------------------------- stages
STAGES: tuple[str, ...] = ("script", "assets", "whitebox", "keyframe", "video", "voice", "upscale", "compose")
PROJECT_STAGES: tuple[str, ...] = ("script", "assets", "compose")
SHOT_STAGES: tuple[str, ...] = ("whitebox", "keyframe", "video", "voice", "upscale")
STAGE_LABELS: dict[str, str] = {
    "script": "剧本 / 分镜",
    "assets": "角色与场景资产",
    "whitebox": "白模预演",
    "keyframe": "镜头出图",
    "video": "图生视频",
    "voice": "配音 / 音效",
    "upscale": "超分",
    "compose": "合成导出",
}
STAGE_HINTS: dict[str, str] = {
    "script": "按题材模板或本地文本模型生成剧集、场次与分镜（含对白、心理活动与镜头语言）",
    "assets": "整理角色一致性设定（外观、三视图、音色、参考图）与场景 / 道具资产",
    "whitebox": "按动作模板生成白模预演（构图、走位、运镜），先定节奏再出图",
    "keyframe": "按中文画面语义提示词生成每个镜头的关键帧画面",
    "video": "把关键帧转为图生视频镜头",
    "voice": "按对白与心理活动生成配音与音效",
    "upscale": "默认 SeedVR2 7B(int8) 960x540 → 1920x1080，可按镜头覆盖",
    "compose": "汇总成片清单并按可用工具合成导出",
}
DONE_STATUSES = ("done", "preview", "skipped")
STAGE_STATUSES = ("pending", "running", "done", "preview", "failed", "skipped")
SHOT_STATUSES = ("pending", "in_progress", "preview", "ready", "failed")
TASK_STATUSES = ("queued", "running", "succeeded", "partial", "failed", "cancelled")
TASK_KINDS = ("continue", "shot", "rerun_failed", "stage")
#: 已到终态、不会再被调度或取消的任务状态。
TASK_TERMINAL_STATUSES = ("succeeded", "partial", "failed")
#: 服务/进程重启后遗留的未完成任务对账原因。
RECONCILE_INTERRUPTED_MESSAGE = "服务重启，任务已中断"
ARTIFACT_KINDS = ("image", "video", "audio", "svg", "json", "text", "dir")

# ------------------------------------------------------------------ vocab
CHARACTER_ROLES = ("lead", "support", "extra")
CHARACTER_ROLE_LABELS = {"lead": "主角", "support": "配角（有名字 / 重复出场）", "extra": "一次性背景角色"}
ASSET_KINDS = ("scene", "prop", "costume", "reference")
ASSET_KIND_LABELS = {"scene": "场景", "prop": "道具", "costume": "服装", "reference": "参考素材"}
APPROVAL_STATUSES = ("draft", "needs_approval", "approved", "rejected")
APPROVAL_LABELS = {"draft": "草稿", "needs_approval": "待拍板", "approved": "已定稿", "rejected": "已退回"}
SHOT_SIZES = ("大远景", "远景", "全景", "中景", "近景", "特写", "大特写")
CAMERA_MOVES = ("固定", "推", "拉", "摇", "移", "跟", "升降", "环绕", "手持")
CAMERA_ANGLES = ("平视", "俯拍", "仰拍", "过肩", "主观", "鸟瞰", "低角度")
PROVIDER_KINDS = ("llm", "image", "whitebox", "video", "voice", "upscale", "compose")
PROVIDER_MODES = ("auto", "placeholder")

DEFAULT_GENRE = "urban-reversal"
DEFAULT_PROJECT_TITLE = "未命名漫剧"
MIN_EPISODES = 1
MAX_EPISODES = 60
MAX_CREATE_EPISODES = 12
EDIT_HINT_PROJECT = (
    "标题、题材、梗概、备注与剧集可随时在项目详情中修改；新增剧集可按题材模板或上一集分镜自动生成场景与镜头"
)
NEEDS_GENRE_HINT = "尚未选择题材，可在这里选题材并生成分镜"
DEFAULT_STYLE: dict[str, Any] = {
    "style_pack": "cinematic-real",
    "aspect_ratio": "16:9",
    "resolution": [960, 540],
    "language": "zh-CN",
    "palette": "",
    "notes": "",
    "positive": "",
    "negative": "",
}
# 超分默认策略：本地 SeedVR2 7B(int8)，960x540 出片 x2 升 1920x1080；每个镜头可用 shot["upscale"] 覆盖。
DEFAULT_UPSCALE: dict[str, Any] = {
    "enabled": True,
    "model": "SeedVR2 7B(int8)",
    "engine": "seedvr2",
    "from": [960, 540],
    "to": [1920, 1080],
    "scale": 2,
}
DEFAULT_APPROVAL_POLICY: dict[str, Any] = {
    "leads_need_approval": True,
    "state_changes_need_approval": True,
    "extras_auto_approve": True,
}
DEFAULT_PROVIDERS: dict[str, str] = {kind: "auto" for kind in PROVIDER_KINDS}


# -------------------------------------------------------------------- basics
def now_iso() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def is_valid_id(value: Any) -> bool:
    return isinstance(value, str) and bool(ID_RE.match(value))


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    if value is None:
        return ""
    return str(value).strip()[:limit]


def _title(value: Any, fallback: str = "未命名") -> str:
    return _text(value, MAX_TITLE) or fallback


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _as_float(value: Any, default: float, lo: float, hi: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    return max(lo, min(hi, number))


def coerce_episode_count(value: Any, *, default: int = 1, minimum: int = 1, maximum: int = MAX_CREATE_EPISODES) -> int:
    """Coerce a user-supplied episode count.

    Missing / blank / 0 / negative / non-numeric values (and booleans) fall back to
    ``default`` (never below ``minimum``) so creating a project never blocks on it.
    """

    fallback = max(minimum, default)
    if value is None or isinstance(value, bool):
        return fallback
    count: int | None = None
    if isinstance(value, int):
        count = value
    elif isinstance(value, float):
        if value == value and value not in (float("inf"), float("-inf")):
            count = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if text:
            try:
                count = int(float(text))
            except ValueError:
                count = None
    if count is None or count < minimum:
        return fallback
    return max(minimum, min(maximum, count))


def _as_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(lo, min(hi, number))


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _str_list(value: Any, limit: int = 12) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = [part.strip() for part in re.split(r"[,，、\n]+", value)]
    elif isinstance(value, list | tuple):
        items = [_text(item, 80) for item in value]
    else:
        items = []
    return [item for item in items if item][:limit]


def _dimensions(value: Any, fallback: list[int]) -> list[int]:
    if isinstance(value, list | tuple) and len(value) == 2:
        return [_as_int(value[0], fallback[0], 64, 8192), _as_int(value[1], fallback[1], 64, 8192)]
    return list(fallback)


def normalize_upscale(raw: Any, *, base: dict[str, Any] | None = None) -> dict[str, Any]:
    """Merge an upscale override onto the project default (SeedVR2 7B int8)."""

    merged = copy.deepcopy(base or DEFAULT_UPSCALE)
    if not isinstance(raw, dict):
        return merged
    for key in ("model", "engine"):
        if raw.get(key) is not None:
            merged[key] = _text(raw[key], 80) or merged.get(key, "")
    if "enabled" in raw:
        merged["enabled"] = _as_bool(raw.get("enabled"), bool(merged.get("enabled", True)))
    if raw.get("from") is not None:
        merged["from"] = _dimensions(raw.get("from"), list(merged.get("from") or [960, 540]))
    if raw.get("to") is not None:
        merged["to"] = _dimensions(raw.get("to"), list(merged.get("to") or [1920, 1080]))
    if raw.get("scale") is not None:
        merged["scale"] = _as_int(raw.get("scale"), 2, 1, 4)
    elif merged.get("from") and merged.get("to"):
        frm, to = merged["from"], merged["to"]
        merged["scale"] = _as_int(round(to[0] / max(1, frm[0])), 2, 1, 4)
    return merged


# ------------------------------------------------------------------- states
def stage_state(status: str = "pending") -> dict[str, Any]:
    """Fresh per-shot stage record."""

    return {
        "status": status if status in STAGE_STATUSES else "pending",
        "artifact": None,
        "attempts": 0,
        "error": None,
        "simulated": False,
        "provider": "",
        "updated_at": None,
    }


def normalize_stage_state(raw: Any) -> dict[str, Any]:
    state = stage_state()
    if not isinstance(raw, dict):
        return state
    status = str(raw.get("status") or "pending")
    state["status"] = status if status in STAGE_STATUSES else "pending"
    artifact = raw.get("artifact")
    state["artifact"] = copy.deepcopy(artifact) if isinstance(artifact, dict) else None
    state["attempts"] = _as_int(raw.get("attempts"), 0, 0, 999)
    state["error"] = _text(raw.get("error"), 800) or None
    state["simulated"] = _as_bool(raw.get("simulated"), False)
    state["provider"] = _text(raw.get("provider"), 80)
    state["updated_at"] = _text(raw.get("updated_at"), 40) or None
    return state


def project_stage_state(raw: Any = None) -> dict[str, Any]:
    state: dict[str, Any] = {
        "status": "pending",
        "task_id": None,
        "attempts": 0,
        "simulated": False,
        "note": "",
        "error": None,
        "updated_at": None,
    }
    if isinstance(raw, dict):
        status = str(raw.get("status") or "pending")
        state["status"] = status if status in STAGE_STATUSES else "pending"
        state["task_id"] = _text(raw.get("task_id"), 40) or None
        state["attempts"] = _as_int(raw.get("attempts"), 0, 0, 999)
        state["simulated"] = _as_bool(raw.get("simulated"), False)
        state["note"] = _text(raw.get("note"), 400)
        state["error"] = _text(raw.get("error"), 800) or None
        state["updated_at"] = _text(raw.get("updated_at"), 40) or None
    return state


def stage_done(status: str) -> bool:
    return status in DONE_STATUSES


# ------------------------------------------------------------------ dialogue
def normalize_dialogue(raw: Any) -> list[dict[str, str]]:
    lines: list[dict[str, str]] = []
    if raw is None:
        return lines
    items = raw if isinstance(raw, list | tuple) else [raw]
    for item in items[:20]:
        if isinstance(item, str):
            text = _text(item, 300)
            if text:
                lines.append({"speaker": "", "text": text, "emotion": "平实"})
            continue
        if not isinstance(item, dict):
            continue
        text = _text(item.get("text"), 300)
        if not text:
            continue
        lines.append(
            {
                "speaker": _text(item.get("speaker"), 80),
                "text": text,
                "emotion": _text(item.get("emotion"), 40) or "平实",
            }
        )
    return lines


# --------------------------------------------------------------------- shots
def normalize_shot(raw: Any, *, index: int = 1, default_upscale: dict[str, Any] | None = None) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    stages_raw = _dict(data.get("stages"))
    stages = {stage: normalize_stage_state(stages_raw.get(stage)) for stage in SHOT_STAGES}
    whitebox = _dict(data.get("whitebox"))
    upscale_raw = data.get("upscale") if isinstance(data.get("upscale"), dict) else None
    shot: dict[str, Any] = {
        "id": data.get("id") if is_valid_id(data.get("id")) else new_id("sht"),
        "index": _as_int(data.get("index"), index, 1, 9999),
        "title": _title(data.get("title"), f"镜头 {index}"),
        "duration_sec": _as_float(data.get("duration_sec"), 4.0, 0.5, 60.0),
        "shot_size": _text(data.get("shot_size"), 20) or "中景",
        "camera_move": _text(data.get("camera_move"), 20) or "固定",
        "camera_angle": _text(data.get("camera_angle"), 20) or "平视",
        "composition": _text(data.get("composition"), 300),
        "lighting": _text(data.get("lighting"), 200),
        "location": _text(data.get("location"), 120),
        "time_of_day": _text(data.get("time_of_day"), 40),
        "characters": _str_list(data.get("characters")),
        "asset_refs": _str_list(data.get("asset_refs")),
        "action": _text(data.get("action"), 600),
        "dialogue": normalize_dialogue(data.get("dialogue")),
        "inner_monologue": _text(data.get("inner_monologue"), 400),
        "sfx": _str_list(data.get("sfx"), 8),
        "bgm": _text(data.get("bgm"), 120),
        "image_prompt": _text(data.get("image_prompt"), 1200),
        "video_prompt": _text(data.get("video_prompt"), 1200),
        "negative_prompt": _text(data.get("negative_prompt"), 600),
        "whitebox": {
            "action_template": _text(whitebox.get("action_template"), 60),
            "motion": _text(whitebox.get("motion"), 300),
            "frames": _as_int(whitebox.get("frames"), 0, 0, 240),
            "prompt": _text(whitebox.get("prompt"), 1000),
        },
        "upscale": normalize_upscale(upscale_raw, base=default_upscale) if upscale_raw is not None else None,
        "notes": _text(data.get("notes"), 600),
        "approval": "auto",
        "stages": stages,
        "status": "pending",
        "history": [],
        "updated_at": now_iso(),
    }
    if isinstance(data.get("history"), list):
        shot["history"] = [copy.deepcopy(item) for item in data["history"][-20:] if isinstance(item, dict)]
    approval = str(data.get("approval") or "auto")
    if approval in {"auto", "pending", "approved"}:
        shot["approval"] = approval
    refresh_shot_status(shot)
    return shot


def normalize_scene(raw: Any, *, index: int = 1, default_upscale: dict[str, Any] | None = None) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    shots_raw: list[Any] = _list(data.get("shots"))
    shots = [
        normalize_shot(item, index=pos, default_upscale=default_upscale)
        for pos, item in enumerate(shots_raw[:80], start=1)
        if isinstance(item, dict)
    ]
    for pos, shot in enumerate(shots, start=1):
        shot["index"] = pos
    return {
        "id": data.get("id") if is_valid_id(data.get("id")) else new_id("scn"),
        "index": _as_int(data.get("index"), index, 1, 999),
        "title": _title(data.get("title"), f"场次 {index}"),
        "location": _text(data.get("location"), 120),
        "time_of_day": _text(data.get("time_of_day"), 40),
        "characters": _str_list(data.get("characters")),
        "summary": _text(data.get("summary"), 800),
        "mood": _text(data.get("mood"), 120),
        "shots": shots,
    }


def normalize_episode(raw: Any, *, index: int = 1, default_upscale: dict[str, Any] | None = None) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    scenes_raw: list[Any] = _list(data.get("scenes"))
    scenes = [
        normalize_scene(item, index=pos, default_upscale=default_upscale)
        for pos, item in enumerate(scenes_raw[:40], start=1)
        if isinstance(item, dict)
    ]
    for pos, scene in enumerate(scenes, start=1):
        scene["index"] = pos
    return {
        "id": data.get("id") if is_valid_id(data.get("id")) else new_id("ep"),
        "index": _as_int(data.get("index"), index, 1, 999),
        "title": _title(data.get("title"), f"第 {index} 集"),
        "summary": _text(data.get("summary"), 1200),
        "scenes": scenes,
    }


# ---------------------------------------------------------------- characters
def normalize_character(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    role = str(data.get("role") or "support")
    if role not in CHARACTER_ROLES:
        role = "support"
    voice_raw = _dict(data.get("voice"))
    three_view_raw = _dict(data.get("three_view"))
    status = str(data.get("status") or ("draft" if role == "lead" else "needs_approval"))
    if status not in APPROVAL_STATUSES:
        status = "draft"
    return {
        "id": data.get("id") if is_valid_id(data.get("id")) else new_id("chr"),
        "name": _title(data.get("name"), "未命名角色"),
        "role": role,
        "gender": _text(data.get("gender"), 20),
        "age": _text(data.get("age"), 20),
        "appearance": _text(data.get("appearance"), 800),
        "personality": _text(data.get("personality"), 400),
        "outfit": _text(data.get("outfit"), 400),
        "three_view": {
            "front": _text(three_view_raw.get("front"), 300),
            "side": _text(three_view_raw.get("side"), 300),
            "back": _text(three_view_raw.get("back"), 300),
            "prompt": _text(three_view_raw.get("prompt"), 800),
            "image": copy.deepcopy(three_view_raw.get("image"))
            if isinstance(three_view_raw.get("image"), dict)
            else None,
        },
        "voice": {
            "provider": _text(voice_raw.get("provider"), 60),
            "voice_id": _text(voice_raw.get("voice_id"), 80),
            "timbre": _text(voice_raw.get("timbre"), 120),
            "speed": _as_float(voice_raw.get("speed"), 1.0, 0.5, 2.0),
            "sample": copy.deepcopy(voice_raw.get("sample")) if isinstance(voice_raw.get("sample"), dict) else None,
        },
        "reference_images": copy.deepcopy(data.get("reference_images"))
        if isinstance(data.get("reference_images"), list)
        else [],
        "state_changes": copy.deepcopy(data.get("state_changes"))
        if isinstance(data.get("state_changes"), list)
        else [],
        "status": status,
        "needs_approval": _as_bool(data.get("needs_approval"), status == "needs_approval"),
        "notes": _text(data.get("notes"), 600),
        "updated_at": _text(data.get("updated_at"), 40) or now_iso(),
    }


def normalize_asset(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    kind = str(data.get("kind") or "scene")
    if kind not in ASSET_KINDS:
        kind = "scene"
    status = str(data.get("status") or "draft")
    if status not in APPROVAL_STATUSES:
        status = "draft"
    return {
        "id": data.get("id") if is_valid_id(data.get("id")) else new_id("ast"),
        "kind": kind,
        "name": _title(data.get("name"), "未命名资产"),
        "description": _text(data.get("description"), 800),
        "tags": _str_list(data.get("tags"), 8),
        "reference_images": copy.deepcopy(data.get("reference_images"))
        if isinstance(data.get("reference_images"), list)
        else [],
        "prompt": _text(data.get("prompt"), 800),
        "status": status,
        "notes": _text(data.get("notes"), 600),
        "updated_at": _text(data.get("updated_at"), 40) or now_iso(),
    }


# ------------------------------------------------------------------- project
def normalize_style(raw: Any, *, upscale: dict[str, Any] | None = None) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    resolution = _dimensions(data.get("resolution"), list(DEFAULT_STYLE["resolution"]))
    aspect = _text(data.get("aspect_ratio"), 12) or ("9:16" if resolution[0] < resolution[1] else "16:9")
    return {
        "style_pack": _text(data.get("style_pack"), 60) or DEFAULT_STYLE["style_pack"],
        "aspect_ratio": aspect,
        "resolution": resolution,
        "language": _text(data.get("language"), 20) or "zh-CN",
        "palette": _text(data.get("palette"), 200),
        "notes": _text(data.get("notes"), 400),
        "positive": _text(data.get("positive"), 800),
        "negative": _text(data.get("negative"), 600),
    }


def normalize_settings(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    style = normalize_style(data.get("style"), upscale=normalize_upscale(data.get("upscale")))
    upscale = normalize_upscale(data.get("upscale"))
    policy_raw = _dict(data.get("approval_policy"))
    policy = {key: _as_bool(policy_raw.get(key), bool(value)) for key, value in DEFAULT_APPROVAL_POLICY.items()}
    providers_raw = _dict(data.get("providers"))
    providers: dict[str, dict[str, Any]] = {}
    for kind in PROVIDER_KINDS:
        item = providers_raw.get(kind)
        cfg: dict[str, Any] = {"mode": "auto"}
        if isinstance(item, dict):
            mode = str(item.get("mode") or "auto")
            cfg["mode"] = mode if mode in PROVIDER_MODES else "auto"
            for key, value in item.items():
                if key != "mode" and isinstance(value, str | int | float | bool):
                    cfg[key] = value
                elif key != "mode" and isinstance(value, dict):
                    cfg[key] = copy.deepcopy(value)
        # 旧项目 / 导入包可能把 api_key / secret 等凭据写在 provider 配置里；
        # 项目文档与导出包一律不得残留任何凭据，递归清洗后再保存。
        cfg = sanitize_sensitive(cfg)
        providers[kind] = cfg
    auxiliary: dict[str, Any] = {}
    for key in ("whitebox", "tts", "compose", "llm"):
        raw_aux = data.get(key)
        auxiliary[key] = sanitize_sensitive(copy.deepcopy(raw_aux)) if isinstance(raw_aux, dict) else {}
    settings: dict[str, Any] = {
        "style": style,
        "upscale": upscale,
        "approval_policy": policy,
        "providers": providers,
        "stage_routing": normalize_stage_routing(data.get("stage_routing")),
    }
    settings.update(auxiliary)
    # 兜底：整份 settings 再递归清洗一遍，任何残留的凭据类键（含旧项目 / 导入包
    # 写在未知附属配置里的 api_key / secret / token）都不会落盘或进入导出包。
    return sanitize_sensitive(settings)


def empty_project(
    *,
    title: str = "未命名漫剧",
    genre: str = DEFAULT_GENRE,
    premise: str = "",
    template_id: str | None = None,
    project_id: str | None = None,
) -> dict[str, Any]:
    stamp = now_iso()
    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "id": project_id if is_valid_id(project_id) else new_id("prj"),
        "title": _title(title),
        "genre": _text(genre, 60),
        "template_id": _text(template_id, 80) or None,
        "logline": _text(premise, 300),
        "synopsis": _text(premise, 2000),
        "style": copy.deepcopy(DEFAULT_STYLE),
        "settings": normalize_settings({}),
        "characters": [],
        "assets": [],
        "episodes": [],
        "pipeline": {stage: project_stage_state() for stage in PROJECT_STAGES},
        "exports": [],
        "summary": {},
        "notes": "",
        "revision": 1,
        "created_at": stamp,
        "updated_at": stamp,
    }


def normalize_project(raw: Any, *, project_id: str | None = None) -> dict[str, Any]:
    """Coerce an arbitrary dict (template, import, API payload) into a valid project."""

    if not isinstance(raw, dict):
        raise DramaValidationError("项目数据必须是 JSON 对象")
    data = copy.deepcopy(raw)
    # 显式 genre="" 表示「尚未选择题材」（先建后选）；旧项目包缺少 genre 键时仍回落默认题材。
    raw_genre = data.get("genre")
    genre_value = (str(raw_genre).strip()[:60] if raw_genre is not None else "") or (
        "" if "genre" in data else DEFAULT_GENRE
    )
    base = empty_project(
        title=str(data.get("title") or "未命名漫剧"),
        genre=genre_value,
        premise=str(data.get("logline") or data.get("synopsis") or data.get("premise") or ""),
        template_id=data.get("template_id") if isinstance(data.get("template_id"), str) else None,
        project_id=project_id or (data.get("id") if is_valid_id(data.get("id")) else None),
    )
    raw_settings = _dict(data.get("settings"))
    raw_style = data.get("style") if isinstance(data.get("style"), dict) else raw_settings.get("style")
    settings = normalize_settings({**raw_settings, "style": raw_style})
    base["settings"] = settings
    base["style"] = copy.deepcopy(settings["style"])
    base["logline"] = _text(data.get("logline") or data.get("premise"), 300)
    base["synopsis"] = _text(data.get("synopsis") or data.get("premise"), 2000)
    base["notes"] = _text(data.get("notes"), 1000)

    characters = _list(data.get("characters"))
    base["characters"] = [normalize_character(item) for item in characters[:80] if isinstance(item, dict)]
    assets = _list(data.get("assets"))
    base["assets"] = [normalize_asset(item) for item in assets[:120] if isinstance(item, dict)]
    episodes = _list(data.get("episodes"))
    default_up = settings["upscale"]
    base["episodes"] = [
        normalize_episode(item, index=pos, default_upscale=default_up)
        for pos, item in enumerate(episodes[:MAX_EPISODES], start=1)
        if isinstance(item, dict)
    ]
    if not base["episodes"]:
        # 保持「项目至少 1 集」：旧项目包 / 空分镜项目也总有一集可编辑、可继续制作。
        base["episodes"] = [normalize_episode({"title": "第 1 集"}, index=1, default_upscale=default_up)]
    for pos, episode in enumerate(base["episodes"], start=1):
        episode["index"] = pos

    ids = {shot["id"] for _ep, _scene, shot in iter_shots(base)}
    if len(ids) != shot_total(base):
        raise DramaValidationError("镜头 id 重复")
    pipeline_raw = _dict(data.get("pipeline"))
    base["pipeline"] = {stage: project_stage_state(pipeline_raw.get(stage)) for stage in PROJECT_STAGES}
    raw_exports = _list(data.get("exports"))
    base["exports"] = [copy.deepcopy(item) for item in raw_exports if isinstance(item, dict)][-30:]
    base["created_at"] = _text(data.get("created_at"), 40) or base["created_at"]
    base["updated_at"] = now_iso()
    base["revision"] = _as_int(data.get("revision"), 1, 1, 10**9)
    refresh_project(base)
    return base


# ------------------------------------------------------------------- lookups
def iter_shots(project: dict[str, Any]) -> Any:
    """Yield ``(episode, scene, shot)`` for every shot in story order."""

    for episode in project.get("episodes") or []:
        for scene in episode.get("scenes") or []:
            for shot in scene.get("shots") or []:
                yield episode, scene, shot


def shot_total(project: dict[str, Any]) -> int:
    return sum(
        len(scene.get("shots") or []) for ep in project.get("episodes") or [] for scene in ep.get("scenes") or []
    )


def find_episode(project: dict[str, Any], episode_id: str) -> dict[str, Any]:
    for episode in project.get("episodes") or []:
        if episode.get("id") == episode_id:
            return episode
    raise DramaNotFound(f"剧集不存在：{episode_id}")


def find_scene(project: dict[str, Any], scene_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    for episode in project.get("episodes") or []:
        for scene in episode.get("scenes") or []:
            if scene.get("id") == scene_id:
                return episode, scene
    raise DramaNotFound(f"场次不存在：{scene_id}")


def find_shot(project: dict[str, Any], shot_id: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    for episode, scene, shot in iter_shots(project):
        if shot.get("id") == shot_id:
            return episode, scene, shot
    raise DramaNotFound(f"镜头不存在：{shot_id}")


def find_character(project: dict[str, Any], character_id: str) -> dict[str, Any]:
    for character in project.get("characters") or []:
        if character.get("id") == character_id:
            return character
    raise DramaNotFound(f"角色不存在：{character_id}")


def find_asset(project: dict[str, Any], asset_id: str) -> dict[str, Any]:
    for asset in project.get("assets") or []:
        if asset.get("id") == asset_id:
            return asset
    raise DramaNotFound(f"资产不存在：{asset_id}")


def reindex_project(project: dict[str, Any]) -> None:
    for ep_pos, episode in enumerate(project.get("episodes") or [], start=1):
        episode["index"] = ep_pos
        for sc_pos, scene in enumerate(episode.get("scenes") or [], start=1):
            scene["index"] = sc_pos
            for sh_pos, shot in enumerate(scene.get("shots") or [], start=1):
                shot["index"] = sh_pos


# ------------------------------------------------------------------ progress
def refresh_shot_status(shot: dict[str, Any]) -> str:
    stages = shot.get("stages") or {}
    statuses = [str((stages.get(stage) or {}).get("status") or "pending") for stage in SHOT_STAGES]
    if any(status == "failed" for status in statuses):
        status = "failed"
    elif all(stage_done(item) for item in statuses):
        status = "preview" if any(item == "preview" for item in statuses) else "ready"
    elif any(item in {"done", "preview", "running"} for item in statuses):
        status = "in_progress"
    else:
        status = "pending"
    shot["status"] = status
    return status


def refresh_project(project: dict[str, Any]) -> dict[str, Any]:
    project["summary"] = project_progress(project)
    return project["summary"]


def project_progress(project: dict[str, Any]) -> dict[str, Any]:
    """Stage-by-stage completion summary (pure; safe to call on any project dict)."""

    shots = [shot for _ep, _scene, shot in iter_shots(project)]
    total_shots = len(shots)
    stage_views: dict[str, dict[str, Any]] = {}
    total_cells = 0
    done_cells = 0
    current_stage: str | None = None
    for stage in STAGES:
        if stage in PROJECT_STAGES:
            raw = (project.get("pipeline") or {}).get(stage) or {}
            status = str(raw.get("status") or "pending")
            done = 1 if stage_done(status) else 0
            view = {
                "label": STAGE_LABELS[stage],
                "status": status,
                "total": 1,
                "done": done,
                "preview": 1 if status == "preview" else 0,
                "failed": 1 if status == "failed" else 0,
                "percent": 100 if done else 0,
                "simulated": bool(raw.get("simulated")),
                "error": raw.get("error"),
            }
        else:
            done = preview = failed = running = 0
            for shot in shots:
                state = ((shot.get("stages") or {}).get(stage)) or {}
                status = str(state.get("status") or "pending")
                if stage_done(status):
                    done += 1
                    if status == "preview":
                        preview += 1
                elif status == "failed":
                    failed += 1
                elif status == "running":
                    running += 1
            percent = int(round(done * 100 / total_shots)) if total_shots else 0
            view = {
                "label": STAGE_LABELS[stage],
                "status": "done"
                if total_shots and done == total_shots
                else ("failed" if failed else ("running" if running else "pending")),
                "total": total_shots,
                "done": done,
                "preview": preview,
                "failed": failed,
                "percent": percent,
                "simulated": bool(done and preview == done),
                "error": None,
            }
            total_cells += total_shots
            done_cells += done
        if stage in PROJECT_STAGES:
            total_cells += 1
            done_cells += done
        stage_views[stage] = view
        if current_stage is None and int(view.get("done") or 0) < int(view.get("total") or 0):
            current_stage = stage
    shots_done = sum(1 for shot in shots if shot.get("status") in {"ready", "preview"})
    shots_failed = sum(1 for shot in shots if shot.get("status") == "failed")
    characters = project.get("characters") or []
    assets = project.get("assets") or []
    return {
        "project_id": project.get("id"),
        "title": project.get("title"),
        "shots_total": total_shots,
        "shots_done": shots_done,
        "shots_failed": shots_failed,
        "percent": int(round(done_cells * 100 / total_cells)) if total_cells else 0,
        "current_stage": current_stage,
        "stages": stage_views,
        "characters_total": len(characters),
        "characters_pending_approval": sum(1 for c in characters if c.get("status") == "needs_approval"),
        "assets_total": len(assets),
        "preview_only": any(view["simulated"] for view in stage_views.values()),
    }


def project_summary(project: dict[str, Any]) -> dict[str, Any]:
    """Compact row for project lists / desktop library cards."""

    progress = project.get("summary") or project_progress(project)
    episodes = project.get("episodes") or []
    genre_value = str(project.get("genre") or "").strip()
    shots = int(progress.get("shots_total", 0) or 0)
    return {
        "id": project.get("id"),
        "title": project.get("title"),
        "genre": genre_value,
        "genre_name": genre_value,
        "genre_source": "builtin" if genre_value else "missing",
        "has_genre": bool(genre_value),
        "needs_genre": not genre_value and shots == 0,
        "template_id": project.get("template_id"),
        "logline": project.get("logline"),
        "episodes": len(episodes),
        "shots": shots,
        "characters": len(project.get("characters") or []),
        "assets": len(project.get("assets") or []),
        "percent": progress.get("percent", 0),
        "current_stage": progress.get("current_stage"),
        "shots_done": progress.get("shots_done", 0),
        "shots_failed": progress.get("shots_failed", 0),
        "preview_only": progress.get("preview_only", False),
        "pending_approval": progress.get("characters_pending_approval", 0),
        "style_pack": (project.get("style") or {}).get("style_pack"),
        "notes": project.get("notes"),
        "editable": True,
        "edit_hint": EDIT_HINT_PROJECT,
        "can_add_episode": len(episodes) < MAX_EPISODES,
        "can_remove_episode": len(episodes) > MIN_EPISODES,
        "created_at": project.get("created_at"),
        "updated_at": project.get("updated_at"),
    }


# --------------------------------------------------------------------- tasks
def new_task(
    kind: str,
    *,
    project_id: str,
    shot_id: str | None = None,
    stages: list[str] | None = None,
    force: bool = False,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    stamp = now_iso()
    return {
        "schema": "local-ai-hub.drama.task",
        "id": new_id("tsk"),
        "kind": kind if kind in TASK_KINDS else "continue",
        "project_id": project_id,
        "shot_id": shot_id,
        "requested_stages": list(stages or []),
        "force": bool(force),
        "status": "queued",
        "idempotency_key": _text(idempotency_key, 120) or None,
        "created_at": stamp,
        "started_at": None,
        "finished_at": None,
        "progress": {"done": 0, "total": 0, "percent": 0, "message": "排队中", "current_stage": None},
        "stage_results": {},
        "result": {},
        "error": None,
    }


def task_brief(task: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": task.get("id"),
        "kind": task.get("kind"),
        "project_id": task.get("project_id"),
        "shot_id": task.get("shot_id"),
        "requested_stages": task.get("requested_stages") or [],
        "force": bool(task.get("force")),
        "status": task.get("status"),
        "idempotency_key": task.get("idempotency_key"),
        "created_at": task.get("created_at"),
        "started_at": task.get("started_at"),
        "finished_at": task.get("finished_at"),
        "progress": task.get("progress"),
        "stage_results": task.get("stage_results") or {},
        "result": task.get("result") or {},
        "error": task.get("error"),
    }


# ------------------------------------------------------------- error helpers
#: (关键词小写匹配, 人话原因, 下一步动作)；按顺序命中第一条即返回。
FRIENDLY_ERROR_RULES: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (
        (
            "out of memory",
            "oom",
            "cuda out of memory",
            "显存",
            "内存不足",
            "memoryerror",
            "cannot allocate",
            "分配内存",
        ),
        "显存 / 内存不足，当前档位跑不动这个镜头。",
        "关闭占用显存或内存的程序，或在项目设定里降低分辨率 / 档位后重试该镜头。",
    ),
    (
        ("no space left", "enospc", "磁盘不足", "空间不足", "disk full"),
        "磁盘空间不足，写不下产物文件。",
        "清理磁盘空间（或更换数据目录）后重试该镜头。",
    ),
    (
        (
            "connection refused",
            "connect refused",
            "econnrefused",
            "127.0.0.1:8188",
            "localhost:8188",
            "comfyui",
            "无法连接",
            "connection error",
            "连接被拒绝",
        ),
        "未检测到运行中的本地服务（ComfyUI / 外部端点），连接被拒绝。",
        "先在工作台启动 ComfyUI（或检查外部服务端点地址与端口），再重试该镜头。",
    ),
    (
        ("timeout", "timed out", "超时"),
        "本次生成超时。",
        "网络或模型负载较高时重试该镜头；持续超时可换用更轻量的模型 / 工作流。",
    ),
    (
        ("not configured", "未配置", "placeholder", "占位"),
        "尚未配置可用的真实服务，当前只能生成占位预览。",
        "按准备清单装好模型 / 端点后，再进入真实生成。",
    ),
)


def friendly_error(message: Any) -> dict[str, str]:
    """把原始异常映射为「人话原因 + 下一步动作」；原始错误保留在 ``detail``。"""

    text = str(message or "").lower()
    for needles, reason, action in FRIENDLY_ERROR_RULES:
        if any(needle in text for needle in needles):
            return {"reason": reason, "action": action, "detail": str(message or "")}
    return {
        "reason": "生成过程中出现错误。",
        "action": "可重试该镜头；多次失败请查看日志或检查本地模型 / 服务配置。",
        "detail": str(message or ""),
    }


# ------------------------------------------------------------- time helpers
def parse_iso(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp written by :func:`now_iso`; tolerant of offsets."""

    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _as_seconds(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def elapsed_seconds(task: dict[str, Any]) -> float | None:
    """Wall-clock elapsed seconds for a task; ``None`` when no start stamp.

    Finished tasks use ``finished_at - started_at``; running tasks use ``now - started_at``.
    """

    started = parse_iso(task.get("started_at"))
    if started is None:
        return None
    finished = parse_iso(task.get("finished_at"))
    if finished is not None:
        return max(0.0, (finished - started).total_seconds())
    now = datetime.now(CST)
    if started.tzinfo is None:
        started = started.replace(tzinfo=CST)
    return max(0.0, (now - started).total_seconds())


def format_duration(seconds: float | None) -> str:
    """Compact Chinese duration: ``12 秒`` / ``3 分 05 秒`` / ``1 时 12 分``."""

    if seconds is None:
        return ""
    total = int(round(max(0.0, seconds)))
    if total < 60:
        return f"{total} 秒"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} 分 {sec:02d} 秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 时 {minutes:02d} 分"


def task_progress_timings(task: dict[str, Any]) -> dict[str, Any]:
    """Attach elapsed / ETA text to a task's progress dict (no network, no fake ETA).

    ETA is estimated from the average time per completed item; when no item has
    finished yet the ETA field is left empty rather than guessed.
    """

    progress = task.get("progress") or {}
    elapsed = elapsed_seconds(task)
    done = int(progress.get("done") or 0)
    total = int(progress.get("total") or 0)
    result: dict[str, Any] = {
        "elapsed_sec": round(elapsed, 1) if elapsed is not None else None,
        "elapsed_text": format_duration(elapsed),
        "eta_sec": None,
        "eta_text": "",
    }
    if done > 0 and elapsed is not None and total > done:
        avg = elapsed / done
        remaining = total - done
        eta = avg * remaining
        result["eta_sec"] = round(eta, 1)
        result["eta_text"] = f"预计剩余 {format_duration(eta)}"
    return result


def validate_stage_list(stages: Any) -> list[str]:
    """Validate an optional stage filter; empty / ``None`` means "all"."""

    if stages is None:
        return []
    if isinstance(stages, str):
        stages = [part.strip() for part in stages.split(",") if part.strip()]
    if not isinstance(stages, list | tuple):
        raise DramaValidationError("stages 必须是阶段名数组")
    cleaned: list[str] = []
    for item in stages:
        name = str(item).strip()
        if not name:
            continue
        if name not in STAGES:
            raise DramaValidationError(f"未知阶段：{name}；可选：{', '.join(STAGES)}")
        if name not in cleaned:
            cleaned.append(name)
    return cleaned
