"""Offline tests for the AI comic-drama template ecosystem (templates.py / prompts.py / data).

All state lives under ``tmp_path``; no network, model or process is touched.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from local_ai_hub.drama import DramaService, DramaValidationError, prompts
from local_ai_hub.drama.templates import DATA_DIR, TEMPLATE_KINDS, TemplateLibrary

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples" / "drama"

REQUIRED_FIELDS: dict[str, list[str]] = {
    "shot_templates": [
        "id",
        "name",
        "category",
        "shot_size",
        "camera_move",
        "camera_angle",
        "duration_sec",
        "composition",
        "prompt_hint",
    ],
    "style_packs": ["id", "name", "description", "aspect_ratio", "resolution", "palette", "positive", "negative"],
    "workflow_packs": [
        "id",
        "name",
        "stage",
        "engine",
        "description",
        "models",
        "prompt_tokens",
        "workflow",
        "note",
    ],
    "action_templates": ["id", "name", "category", "motion", "frames", "prompt_hint"],
    "voice_presets": ["id", "name", "gender", "timbre", "speed", "provider", "voice_id"],
    "project_templates": ["id", "name", "description", "genre", "style_pack", "project"],
    "genres": [
        "id",
        "name",
        "description",
        "tags",
        "style_pack",
        "default_episodes",
        "opening_hook",
        "story",
    ],
}

SHOT_FIELDS = [
    "title",
    "duration_sec",
    "shot_size",
    "camera_move",
    "camera_angle",
    "composition",
    "lighting",
    "characters",
    "action",
    "dialogue",
    "inner_monologue",
    "sfx",
    "bgm",
    "whitebox",
]


def _load_builtin(kind: str) -> dict[str, object]:
    return json.loads((DATA_DIR / TEMPLATE_KINDS[kind][0]).read_text(encoding="utf-8"))


def _items(kind: str) -> list[dict[str, object]]:
    return list(_load_builtin(kind)["items"])  # type: ignore[arg-type]


# ------------------------------------------------------------------ structure
def test_builtin_files_parse_and_have_unique_ids() -> None:
    for kind in TEMPLATE_KINDS:
        payload = _load_builtin(kind)
        assert payload.get("kind") == kind
        assert payload.get("version") == 1
        items = payload["items"]
        ids = [str(item["id"]) for item in items]
        assert len(ids) == len(set(ids)), f"{kind} id 重复"
        for field in REQUIRED_FIELDS[kind]:
            for item in items:
                assert field in item, f"{kind}/{item.get('id')} 缺少字段 {field}"


def test_genre_action_references_exist() -> None:
    action_ids = {str(item["id"]) for item in _items("action_templates")}
    for genre in _items("genres"):
        story = genre["story"]
        for scene in story["scenes"]:
            for shot in scene["shots"]:
                ref = str(shot["whitebox"]["action_template"])
                assert ref in action_ids, f"{genre['id']} 引用了不存在的动作模板 {ref}"


def test_genre_characters_assets_scenes_are_complete() -> None:
    for genre in _items("genres"):
        story = genre["story"]
        roles = {str(char["role"]) for char in story["characters"]}
        assert {"lead", "support", "extra"} <= roles, f"{genre['id']} 角色类型不齐"
        kinds = [str(asset["kind"]) for asset in story["assets"]]
        assert kinds.count("scene") >= 2 and kinds.count("prop") >= 1, f"{genre['id']} 资产不齐"
        assert len(story["scenes"]) >= 2, f"{genre['id']} 场景不足"
        for scene in story["scenes"]:
            assert len(scene["shots"]) >= 3, f"{genre['id']}/{scene['title']} 镜头不足"
            for shot in scene["shots"]:
                for field in SHOT_FIELDS:
                    assert field in shot, f"{genre['id']} 镜头缺少 {field}"
                wb = shot["whitebox"]
                assert wb.get("action_template") and wb.get("motion") and wb.get("frames")


def test_project_templates_reference_known_genre_and_style() -> None:
    genre_ids = {str(g["id"]) for g in _items("genres")}
    style_ids = {str(s["id"]) for s in _items("style_packs")}
    for tpl in _items("project_templates"):
        assert tpl["genre"] in genre_ids
        assert tpl["style_pack"] in style_ids
        assert isinstance(tpl["project"], dict)


# ------------------------------------------------------------------- building
def _all_shots(project: dict[str, object]) -> list[dict[str, object]]:
    shots: list[dict[str, object]] = []
    for episode in project.get("episodes") or []:
        for scene in episode.get("scenes") or []:
            shots.extend(scene.get("shots") or [])
    return shots


def test_build_project_payload_covers_every_genre() -> None:
    library = TemplateLibrary()
    for genre in _items("genres"):
        project = library.build_project_payload(None, genre=str(genre["id"]))
        shots = _all_shots(project)
        assert shots, f"题材 {genre['id']} 构建后没有镜头"
        assert any(char["role"] == "lead" for char in project["characters"])
        prompts.apply_prompt_defaults(project)
        for shot in shots:
            assert shot["image_prompt"]
            assert shot["video_prompt"]
            assert shot["whitebox"]["prompt"]


def test_build_project_payload_covers_every_project_template() -> None:
    library = TemplateLibrary()
    for tpl in _items("project_templates"):
        project = library.build_project_payload(str(tpl["id"]))
        shots = _all_shots(project)
        assert shots, f"项目模板 {tpl['id']} 构建后没有镜头"
        assert any(char["role"] == "lead" for char in project["characters"])
        prompts.apply_prompt_defaults(project)
        for shot in shots:
            assert shot["image_prompt"]
            assert shot["video_prompt"]
            assert shot["whitebox"]["prompt"]


def test_unknown_genre_falls_back_to_builtin() -> None:
    library = TemplateLibrary()
    builtin_ids = [str(g["id"]) for g in _items("genres")]
    project = library.build_project_payload(None, genre="no-such-genre")
    assert project["genre"] in builtin_ids
    assert _all_shots(project)
    storyboard = library.build_storyboard("no-such-genre")
    assert storyboard["genre"] == builtin_ids[0]


def test_unknown_project_template_falls_back_to_genre() -> None:
    library = TemplateLibrary()
    project = library.build_project_payload("no-such-template")
    assert _all_shots(project)
    assert project["genre"]


def test_style_pack_propagates_to_project_and_prompt() -> None:
    library = TemplateLibrary()
    project = library.build_project_payload(None, genre="urban-reversal", style_pack="guofeng-ink")
    style = project["style"]
    assert style["aspect_ratio"] == "9:16"
    assert style["resolution"] == [540, 960]
    assert "宣纸" in style["positive"]
    prompts.apply_prompt_defaults(project)
    image_prompt = str(_all_shots(project)[0]["image_prompt"])
    assert "宣纸" in image_prompt
    negative = str(_all_shots(project)[0]["negative_prompt"])
    assert "现代服饰" in negative


def test_default_upscale_is_seedvr2_960_to_1080() -> None:
    library = TemplateLibrary()
    project = library.build_project_payload(None, genre="urban-reversal")
    upscale = project["settings"]["upscale"]
    assert upscale["model"] == "SeedVR2 7B(int8)"
    assert upscale["from"] == [960, 540]
    assert upscale["to"] == [1920, 1080]


# ---------------------------------------------------------------- pack io
def test_export_pack_schema() -> None:
    library = TemplateLibrary()
    pack = library.export_pack()
    assert pack["schema"] == "local-ai-hub.drama.template_pack"
    assert pack["schema_version"] == 1
    assert pack["exported_at"]
    assert isinstance(pack["kinds"], dict)


def test_import_pack_skips_duplicates_and_overwrites(tmp_path: Path) -> None:
    library = TemplateLibrary(tmp_path)
    showcase = json.loads((EXAMPLES_DIR / "showcase.template-pack.json").read_text(encoding="utf-8"))

    first = library.import_pack(showcase)
    assert first["imported"]["style_packs"] == ["sty-neon-night"]
    assert first["skipped"] == []

    second = library.import_pack(showcase)
    assert second["skipped"], "重复导入应被跳过"
    assert not second["imported"]

    third = library.import_pack(showcase, overwrite=True)
    assert third["imported"]["style_packs"] == ["sty-neon-night"]
    assert library.has("style_packs", "sty-neon-night")


def test_invalid_pack_raises_validation_error(tmp_path: Path) -> None:
    library = TemplateLibrary(tmp_path)

    with pytest.raises(DramaValidationError):
        library.validate_pack({"schema": "wrong.schema"})

    report = library.validate_pack({"kinds": {"style_packs": "not-a-list"}})
    assert report["valid"] is False
    assert report["errors"]

    with pytest.raises(DramaValidationError):
        library.import_pack({"kinds": {"style_packs": "not-a-list"}})


# ------------------------------------------------------- workflow / action
def test_workflow_bindings_and_action_lookup() -> None:
    library = TemplateLibrary()
    bindings = library.list_workflow_bindings()
    assert bindings["keyframe"] == "comfyui-qwen-image"
    assert bindings["video"] == "comfyui-minimax-i2v"
    assert bindings["upscale"] == "comfyui-seedvr2-upscale"
    assert bindings["whitebox"] == "comfyui-whitebox-previs"

    # 内置包携带内联 API 图或本地工作流引用，可被解析到对应阶段。
    assert library.workflow_pack_for("keyframe")["id"] == "comfyui-qwen-image"
    assert library.workflow_pack_for("video")["id"] == "comfyui-minimax-i2v"

    action = library.action_template("stand-off")
    assert action is not None and action["id"] == "stand-off"
    assert library.action_template("missing-action") is None


def test_imported_bound_workflow_pack_is_resolved(tmp_path: Path) -> None:
    library = TemplateLibrary(tmp_path)
    showcase = json.loads((EXAMPLES_DIR / "showcase.template-pack.json").read_text(encoding="utf-8"))
    library.import_pack(showcase)

    bound = library.workflow_pack_for("keyframe")
    assert bound is not None
    assert bound["id"] == "wf-example-keyframe-skeleton"
    assert bound["workflow"]

    preferred = library.workflow_pack_for("keyframe", preferred="wf-example-keyframe-skeleton")
    assert preferred is not None and preferred["id"] == "wf-example-keyframe-skeleton"
    assert library.workflow_pack_for("video")["id"] == "comfyui-minimax-i2v"


# ------------------------------------------------------------------ prompts
def _sample_shot() -> dict[str, object]:
    return {
        "location": "街角书店",
        "time_of_day": "傍晚",
        "characters": ["chr1"],
        "asset_refs": ["ast1"],
        "action": "她抬手接过奶茶，低头看了一眼杯身",
        "shot_size": "近景",
        "camera_angle": "过肩",
        "camera_move": "推",
        "composition": "双人侧影，靠窗柔光",
        "lighting": "暖黄柔光，面部轮廓柔和",
        "whitebox": {"action_template": "handover", "motion": "A 递出奶茶，B 双手接过", "frames": 8},
    }


def _sample_characters() -> list[dict[str, object]]:
    return [
        {
            "id": "chr1",
            "name": "温以",
            "gender": "女",
            "age": "23",
            "appearance": "柔软中长发，眼睛温润",
            "outfit": "米白针织衫，浅棕围裙",
        }
    ]


def _sample_assets() -> list[dict[str, object]]:
    return [{"id": "ast1", "name": "干花书签", "description": "米白纸书签，一角压着干花"}]


def test_image_prompt_has_segments_and_limit() -> None:
    style = {"palette": "奶油黄", "positive": "暖调治愈插画", "negative": "冷硬光影"}
    prompt = prompts.compose_image_prompt(
        _sample_shot(), characters=_sample_characters(), assets=_sample_assets(), style=style
    )
    for segment in ("场景", "角色", "动作", "镜头", "构图", "光影", "色调"):
        assert segment in prompt
    assert "温以" in prompt and "米白纸书签" in prompt
    assert "暖调治愈插画" in prompt
    assert len(prompt) <= 1200
    assert "。。" not in prompt


def test_video_prompt_has_motion_camera_duration() -> None:
    style = {"palette": "奶油黄", "positive": "暖调治愈插画"}
    prompt = prompts.compose_video_prompt(
        _sample_shot(), characters=_sample_characters(), assets=_sample_assets(), style=style
    )
    assert "画面动作" in prompt
    assert "运镜" in prompt and "时长" in prompt
    assert "保持" in prompt and "一致" in prompt and "不跳切" in prompt
    assert len(prompt) <= 1200


def test_negative_prompt_merges_style_negative() -> None:
    default = prompts.compose_negative_prompt()
    assert "低清晰度" in default
    merged = prompts.compose_negative_prompt({"negative": "冷硬光影，夸张丑化"})
    assert "低清晰度" in merged and "冷硬光影" in merged


def test_whitebox_prompt_resolves_frames_and_template() -> None:
    shot = _sample_shot()
    template = {"id": "handover", "motion": "递物交接", "frames": 8, "prompt_hint": "双手交接物件"}
    descriptor = prompts.compose_whitebox_prompt(shot, template)
    assert descriptor["action_template"] == "handover"
    assert descriptor["motion"]
    assert descriptor["frames"] == 8
    assert "白模预演" in descriptor["prompt"] and "双手交接物件" in descriptor["prompt"]

    shot_no_template = _sample_shot()
    shot_no_template["whitebox"] = {"action_template": "", "motion": "", "frames": 0}
    descriptor = prompts.compose_whitebox_prompt(shot_no_template)
    assert descriptor["frames"] >= 4


def test_tts_lines_include_dialogue_and_inner_monologue() -> None:
    shot = {
        "dialogue": [{"speaker": "温以", "text": "谢谢，那我记你一笔。", "emotion": "害羞"}],
        "inner_monologue": "温以（旁白）：温度顺着杯壁传到手心。",
    }
    lines = prompts.compose_tts_lines(shot, characters=_sample_characters())
    assert len(lines) == 2
    dialogue = lines[0]
    assert dialogue["kind"] == "dialogue"
    assert dialogue["speaker"] == "温以" and dialogue["speaker_id"] == "chr1"
    assert dialogue["text"]
    monologue = lines[1]
    assert monologue["kind"] == "inner_monologue"
    assert monologue["speaker"] == "旁白"
    assert monologue["text"]


def test_apply_prompt_defaults_keeps_existing_values() -> None:
    shot = _sample_shot()
    shot["image_prompt"] = "已有出图提示词，不要覆盖。"
    shot["video_prompt"] = ""
    shot["negative_prompt"] = ""
    shot["whitebox"] = {"action_template": "handover", "motion": "", "frames": 8, "prompt": ""}
    project = {
        "characters": _sample_characters(),
        "assets": _sample_assets(),
        "style": {},
        "episodes": [{"scenes": [{"shots": [shot]}]}],
    }

    updated = prompts.apply_prompt_defaults(project)
    assert updated == 1
    assert shot["image_prompt"] == "已有出图提示词，不要覆盖。"
    assert shot["video_prompt"]
    assert shot["negative_prompt"]
    assert shot["whitebox"]["prompt"]


def test_character_sheet_prompt() -> None:
    prompt = prompts.compose_character_sheet_prompt(_sample_characters()[0], {"positive": "国风工笔插画"})
    for piece in ("三视图", "正面", "侧面", "背面", "纯色", "温以"):
        assert piece in prompt
    assert "国风工笔插画" in prompt


def test_asset_sheet_prompt() -> None:
    prompt = prompts.compose_asset_sheet_prompt(_sample_assets()[0], {"positive": "暖调治愈插画"})
    for piece in ("资产设定稿", "描述", "干花书签"):
        assert piece in prompt


def test_storyboard_instructions_cover_rules() -> None:
    instructions = prompts.compose_storyboard_instructions(
        {"title": "灯下谋", "genre": "guofeng-intrigue", "logline": "一场尚未落子的构陷。"}
    )
    for rule in ("中文", "心理活动", "白模", "含蓄", "合规"):
        assert rule in instructions
    assert "灯下谋" in instructions


# ------------------------------------------------------------------ examples
def test_example_project_imports_through_service(tmp_path: Path) -> None:
    service = DramaService(data_dir=tmp_path)
    payload = json.loads((EXAMPLES_DIR / "urban-reversal-quick.project.json").read_text(encoding="utf-8"))
    project = service.import_project(payload)
    shots = _all_shots(project)
    assert len(shots) == 7
    assert len(project["characters"]) == 3
    assert any(char["role"] == "lead" for char in project["characters"])


def test_example_template_pack_imports_through_service(tmp_path: Path) -> None:
    service = DramaService(data_dir=tmp_path)
    payload = json.loads((EXAMPLES_DIR / "showcase.template-pack.json").read_text(encoding="utf-8"))
    result = service.import_template_pack(payload)
    assert result["imported"]["style_packs"] == ["sty-neon-night"]
    assert result["imported"]["workflow_packs"] == ["wf-example-keyframe-skeleton"]
    assert result["imported"]["action_templates"] == ["act-example-rain-step"]
    assert service.get_template("style_packs", "sty-neon-night")["aspect_ratio"] == "16:9"


# ------------------------------------------- v0.11.3：内置题材扩充 / 自定义题材 CRUD
NEW_BUILTIN_GENRES = {
    "rebirth-revenge": "重生复仇",
    "war-god-returns": "战神归来",
    "ceo-sweet": "霸总甜宠",
    "miracle-doctor": "神医鉴宝",
    "xuanhuan-cultivation": "玄幻修仙",
    "history-transmigration": "历史穿越",
    "rule-horror": "规则怪谈",
    "cyberpunk": "赛博朋克",
    "republican-spy": "民国谍战",
    "palace-intrigue": "宫斗宅斗",
    "cute-kids": "萌宝日常",
    "rural-wealth": "乡村致富",
    "esports-passion": "电竞热血",
    "wuxia-jianghu": "武侠江湖",
    "criminal-investigation": "刑侦悬疑",
    "apocalypse-hoard": "末日囤货",
    "era-slice-of-life": "年代烟火",
    "paranormal-livestream": "灵异直播",
}


def test_builtin_genres_expanded_with_complete_skeletons() -> None:
    library = TemplateLibrary()
    genres = {str(g["id"]): g for g in library.list_kind("genres")}
    assert len(genres) >= 26
    for gid, name in NEW_BUILTIN_GENRES.items():
        assert gid in genres, f"缺少内置题材 {gid}"
        genre = genres[gid]
        assert genre["name"] == name
        assert genre["builtin"] is True and genre["editable"] is False and genre["source_label"] == "内置"
        story = genre["story"]
        characters = story["characters"]
        assets = story["assets"]
        scenes = story["scenes"]
        assert len(characters) >= 3, f"{gid} 角色不足"
        assert any(c["role"] == "lead" for c in characters), f"{gid} 缺少主角"
        assert len(assets) >= 3, f"{gid} 资产不足"
        assert len(scenes) >= 2, f"{gid} 场景不足"
        shots = [shot for scene in scenes for shot in scene["shots"]]
        assert len(shots) >= 6, f"{gid} 镜头不足"
        for scene in scenes:
            assert scene.get("title") and scene["shots"], f"{gid} 有空场景"
            for shot in scene["shots"]:
                assert shot.get("title") and shot.get("action") and shot.get("whitebox"), f"{gid} 镜头骨架不完整"
        # 每个新题材都能真正构建出带分镜、角色、资产的完整项目骨架
        project = library.build_project_payload(None, genre=gid)
        assert project["genre"] == gid
        built_shots = _all_shots(project)
        assert len(built_shots) == len(shots) and built_shots
        assert any(char["role"] == "lead" for char in project["characters"])
        assert project["assets"]
        prompts.apply_prompt_defaults(project)
        for shot in built_shots:
            assert shot["image_prompt"] and shot["video_prompt"] and shot["whitebox"]["prompt"]
        storyboard = library.build_storyboard(gid)
        assert storyboard["genre"] == gid and _all_shots(storyboard)
    # 原 8 个内置题材仍在且排在最前（默认题材仍为 urban-reversal）
    assert list(genres)[:8] == [
        "urban-reversal",
        "suspense-reversal",
        "guofeng-intrigue",
        "campus-youth",
        "scifi-awakening",
        "sweet-romance",
        "workplace",
        "folklore",
    ]


def _custom_story_ok(genre: dict[str, object]) -> bool:
    story = genre["story"]
    assert isinstance(story, dict)
    assert len(story["characters"]) >= 3 and any(c["role"] == "lead" for c in story["characters"])
    assert len(story["assets"]) >= 3
    assert len(story["scenes"]) >= 2
    shots = [shot for scene in story["scenes"] for shot in scene["shots"]]
    assert len(shots) >= 6
    for shot in shots:
        assert shot["title"] and shot["action"] and shot["whitebox"]
    return True


def test_custom_genre_from_zero_persists_and_builds(tmp_path: Path) -> None:
    library = TemplateLibrary(tmp_path)
    created = library.create_genre(
        {
            "name": "赛博修仙",
            "description": "霓虹都市里的修仙",
            "tags": "修仙，赛博, 都市",
            "premise": "炼气期黑客被雷劈进赛博天庭",
        }
    )
    gid = str(created["id"])
    assert gid.startswith("usr-gen-")
    assert created["name"] == "赛博修仙" and created["description"] == "霓虹都市里的修仙"
    assert created["tags"] == ["修仙", "赛博", "都市"]
    assert created["style_pack"] == "cinematic-real"
    assert created["source"] == "custom" and created["source_label"] == "自定义"
    assert created["builtin"] is False and created["editable"] is True
    assert created["story"]["logline"] == "炼气期黑客被雷劈进赛博天庭"
    assert created["base_genre"] is None
    _custom_story_ok(created)
    # 通用骨架的白色分镜动作都必须是合法的 action_template id
    action_ids = {str(item["id"]) for item in _items("action_templates")}
    for scene in created["story"]["scenes"]:
        for shot in scene["shots"]:
            assert shot["whitebox"]["action_template"] in action_ids
    pack_file = tmp_path / "drama" / "templates" / "user_pack.json"
    assert pack_file.is_file()
    saved = json.loads(pack_file.read_text(encoding="utf-8"))
    assert saved["schema"] == "local-ai-hub.drama.template_pack"
    assert [g["id"] for g in saved["kinds"]["genres"]] == [gid]

    # 新实例（模拟重启）重载后仍在；可构建为完整项目并生成提示词
    reopened = TemplateLibrary(tmp_path)
    again = reopened.get("genres", gid)
    assert again["name"] == "赛博修仙" and again["source"] == "custom"
    project = reopened.build_project_payload(None, genre=gid)
    assert project["genre"] == gid and _all_shots(project)
    prompts.apply_prompt_defaults(project)
    for shot in _all_shots(project):
        assert shot["image_prompt"] and shot["video_prompt"] and shot["whitebox"]["prompt"]
    storyboard = reopened.build_storyboard(gid)
    assert storyboard["genre"] == gid and _all_shots(storyboard)
    # 默认名 / 无描述也能创建
    bare = reopened.create_genre({"name": "无描述题材"})
    assert bare["description"] == "自定义题材：无描述题材" and bare["tags"] == ["自定义"]
    _custom_story_ok(bare)


def test_custom_genre_based_on_builtin_template_and_validation(tmp_path: Path) -> None:
    library = TemplateLibrary(tmp_path)
    base = library.get("genres", "xuanhuan-cultivation")
    created = library.create_genre({"name": "仙侠重生", "base_genre": "xuanhuan-cultivation", "tags": ["仙侠", "重生"]})
    assert created["base_genre"] == "xuanhuan-cultivation"
    assert created["style_pack"] == base["style_pack"]
    assert [c["name"] for c in created["story"]["characters"]] == [c["name"] for c in base["story"]["characters"]]
    assert [a["name"] for a in created["story"]["assets"]] == [a["name"] for a in base["story"]["assets"]]
    assert [s["title"] for s in created["story"]["scenes"]] == [s["title"] for s in base["story"]["scenes"]]
    assert created["story"]["characters"][0]["name"] != base["name"]  # 不污染内置对象
    created["story"]["characters"][0]["name"] = "被改掉的名字"
    assert (
        library.get("genres", "xuanhuan-cultivation")["story"]["characters"][0]["name"]
        == base["story"]["characters"][0]["name"]
    )
    # 可显式指定其它风格包
    styled = library.create_genre(
        {"name": "玄幻水墨", "base_genre": "xuanhuan-cultivation", "style_pack": "guofeng-ink"}
    )
    assert styled["style_pack"] == "guofeng-ink"
    # 基于自定义题材复制骨架也可以
    grandchild = library.create_genre({"name": "仙侠重生·续", "base_genre": created["id"]})
    assert grandchild["base_genre"] == created["id"] and _custom_story_ok(grandchild)

    from local_ai_hub.drama import DramaNotFound, DramaValidationError

    with pytest.raises(DramaValidationError):
        library.create_genre({"name": "   "})
    with pytest.raises(DramaValidationError):
        library.create_genre({"name": "仙侠重生"})  # 重名
    with pytest.raises(DramaNotFound):
        library.create_genre({"name": "空基础", "base_genre": "no-such-genre"})
    with pytest.raises(DramaNotFound):
        library.create_genre({"name": "空风格包", "style_pack": "no-such-style"})


def test_custom_genre_update_delete_and_builtin_protection(tmp_path: Path) -> None:
    from local_ai_hub.drama import DramaNotFound, DramaStateError, DramaValidationError

    library = TemplateLibrary(tmp_path)
    genre = library.create_genre({"name": "赛博修仙", "description": "旧简介", "tags": "修仙", "premise": "旧梗概"})
    gid = str(genre["id"])
    created_at = genre["created_at"]

    updated = library.update_genre(
        gid,
        {
            "name": "赛博修仙传",
            "description": "新简介",
            "tags": "修仙,赛博",
            "style_pack": "scifi-ruin",
            "premise": "新梗概",
        },
    )
    assert updated["name"] == "赛博修仙传" and updated["description"] == "新简介"
    assert updated["tags"] == ["修仙", "赛博"] and updated["style_pack"] == "scifi-ruin"
    assert updated["story"]["logline"] == "新梗概" and updated["story"]["synopsis"] == "新梗概"
    assert updated["created_at"] == created_at and updated["updated_at"]
    assert TemplateLibrary(tmp_path).get("genres", gid)["name"] == "赛博修仙传"
    with pytest.raises(DramaValidationError):
        library.update_genre(gid, {})
    with pytest.raises(DramaValidationError):
        library.update_genre(gid, {"name": "都市逆袭"})  # 与内置重名
    with pytest.raises(DramaValidationError):
        library.update_genre(gid, {"name": "  "})
    with pytest.raises(DramaNotFound):
        library.update_genre(gid, {"style_pack": "no-such-style"})
    with pytest.raises(DramaNotFound):
        library.update_genre("no-such-genre", {"name": "x"})

    # 内置题材不可修改 / 删除（可通过另存为自定义再编辑）
    with pytest.raises(DramaStateError):
        library.update_genre("urban-reversal", {"name": "篡改内置"})
    with pytest.raises(DramaStateError):
        library.delete_genre("rebirth-revenge")
    assert library.get("genres", "urban-reversal")["name"] == "都市逆袭"
    with pytest.raises(DramaNotFound):
        library.delete_genre("no-such-genre")

    # 删除自定义题材
    assert library.delete_genre(gid) is True
    with pytest.raises(DramaNotFound):
        library.get("genres", gid)
    reopened = TemplateLibrary(tmp_path)
    assert all(g["id"] != gid for g in reopened.list_kind("genres"))
    with pytest.raises(DramaNotFound):
        reopened.delete_genre(gid)


def test_genre_save_as_custom_duplicates_with_unique_names(tmp_path: Path) -> None:
    library = TemplateLibrary(tmp_path)
    first = library.save_genre_as_custom("urban-reversal")
    assert (
        first["name"] == "都市逆袭（自定义）"
        and first["source"] == "custom"
        and first["base_genre"] == "urban-reversal"
    )
    assert first["style_pack"] == "cinematic-real" and _custom_story_ok(first)
    second = library.save_genre_as_custom("urban-reversal")
    assert second["name"] == "都市逆袭（自定义2）" and second["id"] != first["id"]
    explicit = library.save_genre_as_custom("urban-reversal", "我的逆袭")
    assert explicit["name"] == "我的逆袭"
    from local_ai_hub.drama import DramaValidationError

    with pytest.raises(DramaValidationError):
        library.save_genre_as_custom("urban-reversal", "我的逆袭")

    # 已被"另存为"后仍可编辑副本，原内置不受影响
    changed = library.update_genre(explicit["id"], {"name": "我的逆袭·改", "premise": "改后的梗概"})
    assert changed["name"] == "我的逆袭·改"
    assert library.get("genres", "urban-reversal")["name"] == "都市逆袭"


def test_user_pack_cannot_shadow_builtin_genres(tmp_path: Path) -> None:
    user_dir = tmp_path / "drama" / "templates"
    user_dir.mkdir(parents=True)
    (user_dir / "user_pack.json").write_text(
        json.dumps(
            {
                "schema": "local-ai-hub.drama.template_pack",
                "schema_version": 1,
                "kinds": {
                    "genres": [
                        {
                            "id": "urban-reversal",
                            "name": "被篡改的内置",
                            "description": "x",
                            "tags": [],
                            "style_pack": "cinematic-real",
                            "default_episodes": 1,
                            "opening_hook": "x",
                            "story": {"characters": [], "assets": [], "scenes": []},
                        },
                        {
                            "id": "usr-gen-aaaaaaaaaa",
                            "name": "手工写入题材",
                            "description": "x",
                            "tags": ["手工"],
                            "style_pack": "cinematic-real",
                            "default_episodes": 1,
                            "opening_hook": "x",
                            "story": {"characters": [], "assets": [], "scenes": []},
                            "source": "custom",
                        },
                    ]
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    library = TemplateLibrary(tmp_path)
    builtin = library.get("genres", "urban-reversal")
    assert builtin["name"] == "都市逆袭" and builtin["builtin"] is True
    manual = library.get("genres", "usr-gen-aaaaaaaaaa")
    assert manual["name"] == "手工写入题材" and manual["source"] == "custom" and manual["editable"] is True


def test_template_pack_round_trip_covers_custom_genres(tmp_path: Path) -> None:
    source = TemplateLibrary(tmp_path / "a")
    a = source.create_genre({"name": "赛博修仙", "tags": "修仙,赛博"})
    b = source.create_genre({"name": "仙侠重生", "base_genre": "xuanhuan-cultivation"})

    pack = source.export_pack(kinds=["genres"], ids=[a["id"], b["id"], "urban-reversal"])
    assert {g["id"] for g in pack["kinds"]["genres"]} == {a["id"], b["id"], "urban-reversal"}
    full = source.export_pack(kinds=["genres"])
    assert len(full["kinds"]["genres"]) == 28  # 26 内置 + 2 自定义

    target = TemplateLibrary(tmp_path / "b")
    result = target.import_pack(pack)
    assert set(result["imported"]["genres"]) == {a["id"], b["id"]}
    assert any("urban-reversal" in item and "内置" in item for item in result["skipped"])
    imported_a = target.get("genres", a["id"])
    imported_b = target.get("genres", b["id"])
    assert imported_a["name"] == "赛博修仙" and imported_a["source"] == "custom" and imported_a["base_genre"] is None
    assert imported_b["base_genre"] == "xuanhuan-cultivation"
    assert target.get("genres", "urban-reversal")["name"] == "都市逆袭"
    _custom_story_ok(imported_a)
    # 重载持久化
    assert TemplateLibrary(tmp_path / "b").get("genres", b["id"])["name"] == "仙侠重生"

    # 即使 overwrite=True，内置题材也不会被导入包覆盖；未知 source 记为 imported
    rogue = {
        "schema": "local-ai-hub.drama.template_pack",
        "schema_version": 1,
        "kinds": {
            "genres": [
                {**target.get("genres", "urban-reversal"), "name": "恶意覆盖"},
                {
                    "id": "usr-gen-imported01",
                    "name": "导入题材",
                    "description": "来自外部包",
                    "tags": ["导入"],
                    "style_pack": "cinematic-real",
                    "default_episodes": 1,
                    "opening_hook": "x",
                    "story": imported_a["story"],
                },
            ]
        },
    }
    forced = target.import_pack(rogue, overwrite=True)
    assert any("urban-reversal" in item and "内置" in item for item in forced["skipped"])
    assert target.get("genres", "urban-reversal")["name"] == "都市逆袭"
    assert forced["imported"]["genres"] == ["usr-gen-imported01"]
    assert target.get("genres", "usr-gen-imported01")["source"] == "imported"
    assert target.get("genres", "usr-gen-imported01")["source_label"] == "导入"
