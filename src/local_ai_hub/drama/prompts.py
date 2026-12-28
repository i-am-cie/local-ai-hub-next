"""Prompt composition for AI comic-drama shots.

All on-screen semantics are written in Chinese (中文画面语义为主); workflow
structure tokens (``{{prompt}}`` etc.) belong to the workflow packs.  Every
function is pure: it takes plain project/shot dicts and returns strings.
"""

from __future__ import annotations

from typing import Any

from .models import CHARACTER_ROLE_LABELS, SHOT_STAGES

DEFAULT_NEGATIVE = "低清晰度，肢体畸形，多余手指，五官错位，文字乱码，水印，签名，边框，过度锐化"

IMAGE_PROMPT_LIMIT = 1200
VIDEO_PROMPT_LIMIT = 1200


def _as_dict(value: Any) -> dict[str, Any]:
    """Return ``value`` when it is a dict, otherwise an empty dict (mypy-safe)."""

    return value if isinstance(value, dict) else {}


def _by_id(items: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    return {str(item.get("id")): item for item in (items or []) if isinstance(item, dict) and item.get("id")}


def _join_segments(segments: list[str], *, limit: int) -> str:
    """Join non-empty segments with a single ``。`` and cap the total length."""

    cleaned = [part.strip().rstrip("。") for part in segments if str(part).strip()]
    text = "。".join(cleaned)
    return text[:limit].rstrip("。")


def _character_brief(character: dict[str, Any]) -> str:
    parts = [str(character.get("name") or "").strip()]
    bits = []
    if character.get("gender"):
        bits.append(str(character["gender"]))
    if character.get("age"):
        bits.append(f"{character['age']}岁")
    head = "（" + "，".join(b for b in bits if b) + "）" if bits else ""
    appearance = str(character.get("appearance") or "").strip()
    outfit = str(character.get("outfit") or "").strip()
    desc = "；".join(part for part in (appearance, outfit) if part)
    return f"{parts[0]}{head}：{desc}" if desc else f"{parts[0]}{head}"


def compose_image_prompt(
    shot: dict[str, Any],
    *,
    characters: list[dict[str, Any]] | None = None,
    assets: list[dict[str, Any]] | None = None,
    style: dict[str, Any] | None = None,
) -> str:
    """Chinese visual prompt for a keyframe: subject, action, camera, light, style."""

    chars = _by_id(characters)
    asset_map = _by_id(assets)
    style = style or {}
    segments: list[str] = []

    scene_bits = [str(shot.get("location") or "").strip()]
    if shot.get("time_of_day"):
        scene_bits.append(str(shot["time_of_day"]))
    scene_text = "，".join(bit for bit in scene_bits if bit)
    if scene_text:
        segments.append(f"场景：{scene_text}")

    cast = [_character_brief(chars[cid]) for cid in shot.get("characters") or [] if cid in chars]
    if cast:
        segments.append("角色：" + " / ".join(cast))

    refs = [
        str((asset_map[aid] or {}).get("description") or (asset_map[aid] or {}).get("name") or "").strip()
        for aid in shot.get("asset_refs") or []
        if aid in asset_map
    ]
    refs = [ref for ref in refs if ref]
    if refs:
        segments.append("道具 / 场景元素：" + "；".join(refs[:4]))

    action = str(shot.get("action") or "").strip()
    if action:
        segments.append(f"动作：{action}")

    camera_bits = [
        str(shot.get("shot_size") or ""),
        str(shot.get("camera_angle") or ""),
        f"镜头{shot.get('camera_move')}" if shot.get("camera_move") else "",
    ]
    camera_text = "，".join(bit for bit in camera_bits if bit)
    if camera_text:
        segments.append(f"镜头：{camera_text}")

    if shot.get("composition"):
        segments.append(f"构图：{shot['composition']}")
    if shot.get("lighting"):
        segments.append(f"光影：{shot['lighting']}")
    if style.get("palette"):
        segments.append(f"色调：{style['palette']}")
    if style.get("positive"):
        segments.append(str(style["positive"]))

    return _join_segments(segments, limit=IMAGE_PROMPT_LIMIT)


def compose_video_prompt(
    shot: dict[str, Any],
    *,
    characters: list[dict[str, Any]] | None = None,
    assets: list[dict[str, Any]] | None = None,
    style: dict[str, Any] | None = None,
) -> str:
    """Chinese motion prompt for image-to-video: motion, camera move, duration, mood."""

    style = style or {}
    whitebox = _as_dict(shot.get("whitebox"))
    action = str(shot.get("action") or "").strip()
    move = str(shot.get("camera_move") or "固定").strip()
    duration = shot.get("duration_sec") or 4
    parts: list[str] = []

    if action:
        parts.append(f"画面动作：{action}")
    if whitebox.get("motion"):
        parts.append(f"运动设计：{whitebox['motion']}")
    parts.append(f"运镜：{move}；时长约 {duration} 秒")
    if shot.get("lighting"):
        parts.append(f"光影保持：{shot['lighting']}")
    if style.get("palette"):
        parts.append(f"色调保持：{style['palette']}")
    parts.append("人物外观与服装跨帧保持一致，动作自然连贯，不跳切")

    return _join_segments(parts, limit=VIDEO_PROMPT_LIMIT)


def compose_negative_prompt(style: dict[str, Any] | None = None) -> str:
    style = style or {}
    extra = str(style.get("negative") or "").strip()
    return f"{DEFAULT_NEGATIVE}，{extra}" if extra else DEFAULT_NEGATIVE


def compose_whitebox_prompt(shot: dict[str, Any], action_template: dict[str, Any] | None = None) -> dict[str, Any]:
    """White-box previs descriptor: block-figure motion, camera move, frames."""

    whitebox = _as_dict(shot.get("whitebox"))
    template = action_template or {}
    motion = str(
        whitebox.get("motion") or template.get("motion") or shot.get("action") or "人物站立，镜头缓慢推进"
    ).strip()
    frames = int(
        whitebox.get("frames") or template.get("frames") or max(4, round(float(shot.get("duration_sec") or 4) * 2))
    )
    shot_size = str(shot.get("shot_size") or "中景")
    camera_angle = str(shot.get("camera_angle") or "平视")
    camera_move = str(shot.get("camera_move") or "固定")
    prompt_parts = [
        f"白模预演：{shot_size}，{camera_angle}，运镜{camera_move}",
        f"走位动作：{motion}",
        f"帧数：{frames}",
    ]
    if template.get("prompt_hint"):
        prompt_parts.append(str(template["prompt_hint"]))
    if shot.get("composition"):
        prompt_parts.append(f"构图：{shot['composition']}")
    return {
        "action_template": str(whitebox.get("action_template") or template.get("id") or ""),
        "motion": motion,
        "frames": frames,
        "prompt": "。".join(prompt_parts),
    }


def compose_tts_lines(shot: dict[str, Any], *, characters: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Flatten a shot's dialogue + inner monologue into ordered voice lines."""

    chars = _by_id(characters)
    lines: list[dict[str, Any]] = []
    for item in shot.get("dialogue") or []:
        text = str((item or {}).get("text") or "").strip()
        if not text:
            continue
        speaker = str((item or {}).get("speaker") or "").strip()
        speaker_id = next(
            (cid for cid, ch in chars.items() if speaker and str(ch.get("name") or "") == speaker),
            speaker if speaker in chars else "",
        )
        voice = _as_dict((chars.get(speaker_id) or {}).get("voice"))
        lines.append(
            {
                "kind": "dialogue",
                "speaker": speaker,
                "speaker_id": speaker_id,
                "voice_id": str(voice.get("voice_id") or ""),
                "provider": str(voice.get("provider") or ""),
                "text": text,
                "emotion": str((item or {}).get("emotion") or "平实"),
                "duration_sec": max(1.0, round(len(text) / 4.5, 1)),
            }
        )
    monologue = str(shot.get("inner_monologue") or "").strip()
    if monologue:
        lines.append(
            {
                "kind": "inner_monologue",
                "speaker": "旁白",
                "speaker_id": "",
                "voice_id": "",
                "provider": "",
                "text": monologue,
                "emotion": "克制、贴近独白",
                "duration_sec": max(1.0, round(len(monologue) / 4.5, 1)),
            }
        )
    return lines


def compose_character_sheet_prompt(character: dict[str, Any], style: dict[str, Any] | None = None) -> str:
    """Three-view character sheet prompt: front / side / back full-body, plain background."""

    style = style or {}
    name = str(character.get("name") or "未命名角色").strip()
    segments = [f"角色设定稿：{name}"]
    appearance = str(character.get("appearance") or "").strip()
    outfit = str(character.get("outfit") or "").strip()
    if appearance:
        segments.append(f"外观：{appearance}")
    if outfit:
        segments.append(f"服装：{outfit}")
    segments.append("正面、侧面、背面三视图，全身立绘，浅灰纯色背景，五官发型服装跨视图保持一致")
    if style.get("positive"):
        segments.append(str(style["positive"]))
    return _join_segments(segments, limit=IMAGE_PROMPT_LIMIT)


def compose_asset_sheet_prompt(asset: dict[str, Any], style: dict[str, Any] | None = None) -> str:
    """Asset sheet prompt for a scene / prop / costume / reference entry."""

    style = style or {}
    kind_label = str(asset.get("kind") or "scene")
    name = str(asset.get("name") or "未命名资产").strip()
    segments = [f"资产设定稿（{kind_label}）：{name}"]
    description = str(asset.get("description") or "").strip()
    if description:
        segments.append(f"描述：{description}")
    tags = asset.get("tags") or []
    if isinstance(tags, list) and tags:
        segments.append("标签：" + "、".join(str(tag) for tag in tags[:6]))
    segments.append("纯色背景，主体完整可辨，细节清晰")
    if style.get("positive"):
        segments.append(str(style["positive"]))
    return _join_segments(segments, limit=IMAGE_PROMPT_LIMIT)


def compose_storyboard_instructions(project: dict[str, Any]) -> str:
    """System / user instructions asking a text model to produce a compliant storyboard JSON."""

    title = str(project.get("title") or "未命名漫剧").strip()
    genre = str(project.get("genre") or "").strip()
    logline = str(project.get("logline") or project.get("synopsis") or "").strip()
    lines = [
        f"请为短剧《{title}》撰写分镜 JSON，题材：{genre or '未指定'}。",
        f"故事梗概：{logline or '按题材与开场钩子展开。'}",
        "要求：",
        "1. 全部用中文撰写，画面语义以中文为主；每个镜头给出景别、运镜、角度、构图、光影、动作、对白与内心独白。",
        "2. 多写心理活动（inner_monologue），台词克制自然、贴近人物，不悬浮、不烂俗、不喊口号。",
        "3. 白模动作要引用动作模板，写清走位方向、人物相对位置与帧数，先定节奏再出图。",
        "4. 合规边界：情色含蓄不露骨；血迹不做猎奇特写，不展示开放性伤口与尸体细节；不涉及政治敏感内容。",
        "5. 角色外观、服装与参考图跨镜头保持一致；场景与道具在镜头间可复用。",
        "6. 输出结构需符合项目 schema：episodes → scenes → shots，字段名与现有项目保持一致。",
    ]
    return "\n".join(lines)


def apply_prompt_defaults(project: dict[str, Any]) -> int:
    """Fill missing per-shot prompts in place; returns number of shots updated."""

    characters = project.get("characters") or []
    assets = project.get("assets") or []
    style = project.get("style") or {}
    updated = 0
    for episode in project.get("episodes") or []:
        for scene in episode.get("scenes") or []:
            for shot in scene.get("shots") or []:
                changed = False
                if not str(shot.get("location") or "").strip() and scene.get("location"):
                    shot["location"] = scene["location"]
                    changed = True
                if not shot.get("time_of_day") and scene.get("time_of_day"):
                    shot["time_of_day"] = scene["time_of_day"]
                    changed = True
                if not str(shot.get("image_prompt") or "").strip():
                    shot["image_prompt"] = compose_image_prompt(shot, characters=characters, assets=assets, style=style)
                    changed = True
                if not str(shot.get("video_prompt") or "").strip():
                    shot["video_prompt"] = compose_video_prompt(shot, characters=characters, assets=assets, style=style)
                    changed = True
                if not str(shot.get("negative_prompt") or "").strip():
                    shot["negative_prompt"] = compose_negative_prompt(style)
                    changed = True
                whitebox = _as_dict(shot.get("whitebox"))
                if not str(whitebox.get("prompt") or "").strip():
                    whitebox.update(compose_whitebox_prompt(shot))
                    shot["whitebox"] = whitebox
                    changed = True
                if changed:
                    updated += 1
    return updated


__all__ = [
    "CHARACTER_ROLE_LABELS",
    "DEFAULT_NEGATIVE",
    "SHOT_STAGES",
    "apply_prompt_defaults",
    "compose_asset_sheet_prompt",
    "compose_character_sheet_prompt",
    "compose_image_prompt",
    "compose_negative_prompt",
    "compose_storyboard_instructions",
    "compose_tts_lines",
    "compose_video_prompt",
    "compose_whitebox_prompt",
]
