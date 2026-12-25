"""Template library for AI comic-drama: genres, shot language, style packs, workflow packs.

Built-in templates ship as JSON files under ``local_ai_hub/drama/data/``; users can
import shareable template packs (style packs / workflow template packs / genres /
project templates) which are persisted under ``<data_dir>/drama/templates/``.
"""

from __future__ import annotations

import copy
import json
import uuid
from pathlib import Path
from typing import Any

from .models import (
    DEFAULT_STYLE,
    PACK_SCHEMA_VERSION,
    TEMPLATE_PACK_SCHEMA,
    DramaError,
    DramaNotFound,
    DramaStateError,
    DramaValidationError,
    normalize_project,
    now_iso,
)

DATA_DIR = Path(__file__).resolve().parent / "data"

# kind -> (json file name, id prefix)
TEMPLATE_KINDS: dict[str, tuple[str, str]] = {
    "genres": ("genres.json", "gen"),
    "shot_templates": ("shot_templates.json", "shot"),
    "style_packs": ("style_packs.json", "sty"),
    "workflow_packs": ("workflow_packs.json", "wf"),
    "action_templates": ("action_templates.json", "act"),
    "voice_presets": ("voice_presets.json", "voi"),
    "project_templates": ("project_templates.json", "tpl"),
}
KIND_LABELS: dict[str, str] = {
    "genres": "题材预设",
    "shot_templates": "分镜 / 镜头语言模板",
    "style_packs": "风格包",
    "workflow_packs": "ComfyUI 工作流模板包",
    "action_templates": "白模动作模板",
    "voice_presets": "音色预设",
    "project_templates": "示例项目模板",
}


GENRE_SOURCE_LABELS: dict[str, str] = {"builtin": "内置", "custom": "自定义", "imported": "导入"}
CUSTOM_GENRE_STYLE = "cinematic-real"
GENRE_NAME_MAX = 40
GENRE_TEXT_MAX = 2000
USABLE_ACTION_IDS: tuple[str, ...] = ("stand-off", "slow-push", "handover")


class TemplateLibrary:
    """JSON-backed template registry with user-imported packs on top of built-ins."""

    def __init__(self, data_dir: Path | str | None = None, *, builtin_dir: Path | str | None = None):
        self.builtin_dir = Path(builtin_dir) if builtin_dir else DATA_DIR
        self.data_dir = Path(data_dir) if data_dir else None
        self.user_dir = self.data_dir / "drama" / "templates" if self.data_dir else None
        self._items: dict[str, dict[str, dict[str, Any]]] = {kind: {} for kind in TEMPLATE_KINDS}
        self._user_ids: dict[str, set[str]] = {kind: set() for kind in TEMPLATE_KINDS}
        self._builtin_ids: dict[str, set[str]] = {kind: set() for kind in TEMPLATE_KINDS}
        self.reload()

    # ---------------------------------------------------------------- loading
    def reload(self) -> None:
        items: dict[str, dict[str, dict[str, Any]]] = {kind: {} for kind in TEMPLATE_KINDS}
        user_ids: dict[str, set[str]] = {kind: set() for kind in TEMPLATE_KINDS}
        for kind, (filename, _prefix) in TEMPLATE_KINDS.items():
            path = self.builtin_dir / filename
            for item in self._read_items(path, kind):
                items[kind][str(item.get("id"))] = item
        builtin_ids = {kind: set(items[kind]) for kind in TEMPLATE_KINDS}
        if self.user_dir and self.user_dir.is_dir():
            for path in sorted(self.user_dir.glob("*.json")):
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                bundled = payload.get("kinds") if isinstance(payload.get("kinds"), dict) else payload
                if not isinstance(bundled, dict):
                    continue
                for kind in TEMPLATE_KINDS:
                    for item in self._items_from(bundled.get(kind), kind):
                        item_id = str(item["id"])
                        if kind == "genres" and item_id in builtin_ids["genres"]:
                            # 内置题材不可被用户包 / 自定义文件覆盖（只能另存为自定义题材）。
                            continue
                        items[kind][item_id] = item
                        user_ids[kind].add(item_id)
        self._items = items
        self._user_ids = user_ids
        self._builtin_ids = builtin_ids

    @staticmethod
    def _items_from(raw: Any, kind: str) -> list[dict[str, Any]]:
        if isinstance(raw, dict):
            raw = raw.get("items")
        if not isinstance(raw, list):
            return []
        out: list[dict[str, Any]] = []
        for item in raw:
            if isinstance(item, dict) and item.get("id"):
                entry = copy.deepcopy(item)
                entry.setdefault("kind", kind)
                out.append(entry)
        return out

    def _read_items(self, path: Path, kind: str) -> list[dict[str, Any]]:
        if not path.is_file():
            return []
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DramaError(f"内置模板文件损坏：{path.name}（{exc}）") from exc
        raw = payload.get("items") if isinstance(payload, dict) else payload
        return self._items_from(raw, kind)

    # ---------------------------------------------------------------- queries
    def genre_source(self, genre_id: str) -> str:
        """``builtin`` / ``custom`` / ``imported`` for a genre id."""

        gid = str(genre_id)
        if gid in self._builtin_ids.get("genres", set()):
            return "builtin"
        item = self._items["genres"].get(gid)
        if item is not None and item.get("source") == "custom":
            return "custom"
        return "imported"

    def _decorate_genre(self, item: dict[str, Any]) -> dict[str, Any]:
        entry = copy.deepcopy(item)
        source = self.genre_source(str(entry.get("id") or ""))
        entry["source"] = source
        entry["source_label"] = GENRE_SOURCE_LABELS.get(source, source)
        entry["builtin"] = source == "builtin"
        entry["editable"] = source != "builtin"
        return entry

    def list_kind(self, kind: str) -> list[dict[str, Any]]:
        self._check_kind(kind)
        if kind == "genres":
            return [self._decorate_genre(item) for item in self._items[kind].values()]
        return [copy.deepcopy(item) for item in self._items[kind].values()]

    def list_templates(self) -> dict[str, list[dict[str, Any]]]:
        return {kind: self.list_kind(kind) for kind in TEMPLATE_KINDS}

    def get(self, kind: str, template_id: str) -> dict[str, Any]:
        self._check_kind(kind)
        item = self._items[kind].get(str(template_id))
        if item is None:
            raise DramaNotFound(f"模板不存在：{kind}/{template_id}")
        if kind == "genres":
            return self._decorate_genre(item)
        return copy.deepcopy(item)

    def has(self, kind: str, template_id: str) -> bool:
        return kind in self._items and str(template_id) in self._items[kind]

    @staticmethod
    def _check_kind(kind: str) -> None:
        if kind not in TEMPLATE_KINDS:
            raise DramaValidationError(f"未知模板类型：{kind}；可选：{', '.join(TEMPLATE_KINDS)}")

    def overview(self) -> dict[str, Any]:
        counts = {kind: len(self._items[kind]) for kind in TEMPLATE_KINDS}
        return {
            "kinds": [{"kind": kind, "label": KIND_LABELS[kind], "count": counts[kind]} for kind in TEMPLATE_KINDS],
            "counts": counts,
            "builtin_dir": str(self.builtin_dir),
            "user_dir": str(self.user_dir) if self.user_dir else "",
            "user_template_ids": {kind: sorted(ids) for kind, ids in self._user_ids.items() if ids},
        }

    # ------------------------------------------------------------- pack I/O
    def export_pack(self, kinds: list[str] | None = None, ids: list[str] | None = None) -> dict[str, Any]:
        selected = list(TEMPLATE_KINDS) if not kinds else [k for k in kinds if k in TEMPLATE_KINDS]
        wanted = {str(i) for i in ids} if ids else None
        exported: dict[str, list[dict[str, Any]]] = {}
        for kind in selected:
            items = [
                copy.deepcopy(item)
                for item in self._items[kind].values()
                if wanted is None or str(item.get("id")) in wanted
            ]
            if items:
                exported[kind] = items
        return {
            "schema": TEMPLATE_PACK_SCHEMA,
            "schema_version": PACK_SCHEMA_VERSION,
            "exported_at": now_iso(),
            "kinds": exported,
        }

    def validate_pack(self, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise DramaValidationError("模板包必须是 JSON 对象")
        if data.get("schema") and data.get("schema") != TEMPLATE_PACK_SCHEMA:
            raise DramaValidationError(f"模板包 schema 不匹配：{data.get('schema')}")
        raw_kinds = data.get("kinds") if isinstance(data.get("kinds"), dict) else data
        if not isinstance(raw_kinds, dict):
            raw_kinds = {}
        found: dict[str, list[str]] = {}
        errors: list[str] = []
        for kind in TEMPLATE_KINDS:
            if kind not in raw_kinds:
                continue
            entries = self._items_from(raw_kinds.get(kind), kind)
            if not entries:
                errors.append(f"{kind} 中没有带 id 的有效条目")
            found[kind] = [str(item["id"]) for item in entries]
        if not found and not errors:
            raise DramaValidationError("模板包里没有任何可识别的模板类型")
        return {"valid": not errors, "kinds": found, "errors": errors}

    def import_pack(self, data: Any, *, overwrite: bool = False) -> dict[str, Any]:
        check = self.validate_pack(data)
        if not check["valid"]:
            raise DramaValidationError("；".join(check["errors"]))
        if self.user_dir is None:
            raise DramaValidationError("未配置用户模板目录，无法导入模板包")
        raw_kinds = data.get("kinds") if isinstance(data.get("kinds"), dict) else data
        if not isinstance(raw_kinds, dict):
            raw_kinds = {}
        imported: dict[str, list[str]] = {}
        skipped: list[str] = []
        merged: dict[str, list[dict[str, Any]]] = {}
        # Merge with existing user pack file(s) so repeated imports accumulate.
        existing_file = self.user_dir / "user_pack.json"
        if existing_file.is_file():
            try:
                previous = json.loads(existing_file.read_text(encoding="utf-8"))
                if isinstance(previous, dict) and isinstance(previous.get("kinds"), dict):
                    for kind, entries in previous["kinds"].items():
                        for item in self._items_from(entries, kind):
                            merged.setdefault(kind, []).append(item)
            except (OSError, json.JSONDecodeError):
                merged = {}
        index: dict[tuple[str, str], dict[str, Any]] = {
            (kind, str(item["id"])): item for kind, items in merged.items() for item in items
        }
        for kind in TEMPLATE_KINDS:
            entries = self._items_from(raw_kinds.get(kind), kind) if kind in raw_kinds else []
            for item in entries:
                item_id = str(item["id"])
                key = (kind, item_id)
                if kind == "genres" and item_id in self._builtin_ids["genres"]:
                    skipped.append(f"{kind}/{item_id}（内置题材不可覆盖，可另存为自定义题材）")
                    continue
                if kind == "genres":
                    item.setdefault("source", "imported")
                builtin = item_id in self._items[kind] and item_id not in self._user_ids[kind]
                if builtin and not overwrite:
                    skipped.append(f"{kind}/{item_id}（与内置模板同名，overwrite=true 可覆盖）")
                    continue
                if key in index and not overwrite:
                    skipped.append(f"{kind}/{item_id}（已存在）")
                    continue
                index[key] = item
                imported.setdefault(kind, []).append(item_id)
        merged = {}
        for (kind, _id), item in index.items():
            merged.setdefault(kind, []).append(item)
        pack = {
            "schema": TEMPLATE_PACK_SCHEMA,
            "schema_version": PACK_SCHEMA_VERSION,
            "updated_at": now_iso(),
            "kinds": merged,
        }
        self.user_dir.mkdir(parents=True, exist_ok=True)
        existing_file.write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
        self.reload()
        return {"imported": imported, "skipped": skipped, "user_dir": str(self.user_dir)}

    # ------------------------------------------------------- custom genres
    @staticmethod
    def _clean_text(value: Any, limit: int = GENRE_TEXT_MAX) -> str:
        return str(value if value is not None else "").strip()[:limit]

    @staticmethod
    def _clean_tags(value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            raw = [part.strip() for part in value.replace("，", ",").replace("、", ",").replace("；", ",").split(",")]
        elif isinstance(value, list | tuple):
            raw = [str(item).strip() for item in value]
        else:
            raw = []
        return [item for item in raw if item][:12]

    def find_genre_by_name(self, name: str, *, exclude_id: str | None = None) -> dict[str, Any] | None:
        target = str(name or "").strip()
        if not target:
            return None
        for gid, item in self._items["genres"].items():
            if gid == exclude_id:
                continue
            if str(item.get("name") or "").strip() == target:
                return item
        return None

    def _user_pack_kinds(self) -> dict[str, list[dict[str, Any]]]:
        kinds: dict[str, list[dict[str, Any]]] = {}
        for kind in TEMPLATE_KINDS:
            entries: list[dict[str, Any]] = []
            for gid in sorted(self._user_ids.get(kind, set())):
                item = self._items[kind].get(gid)
                if item is None:
                    continue
                entry = copy.deepcopy(item)
                if kind == "genres":
                    entry["source"] = "custom" if entry.get("source") == "custom" else "imported"
                entries.append(entry)
            if entries:
                kinds[kind] = entries
        return kinds

    def _write_user_pack(self, kinds: dict[str, list[dict[str, Any]]]) -> None:
        if self.user_dir is None:
            raise DramaValidationError("未配置用户模板目录，无法保存自定义题材")
        normalized: dict[str, list[dict[str, Any]]] = {}
        for kind, entries in kinds.items():
            if kind not in TEMPLATE_KINDS:
                continue
            cleaned = [copy.deepcopy(item) for item in entries if isinstance(item, dict) and item.get("id")]
            if cleaned:
                normalized[kind] = cleaned
        pack = {
            "schema": TEMPLATE_PACK_SCHEMA,
            "schema_version": PACK_SCHEMA_VERSION,
            "updated_at": now_iso(),
            "kinds": normalized,
        }
        self.user_dir.mkdir(parents=True, exist_ok=True)
        (self.user_dir / "user_pack.json").write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
        self.reload()

    def _generic_story(self, name: str, description: str, premise: str = "", synopsis: str = "") -> dict[str, Any]:
        """Genre-agnostic but complete storyboard skeleton (3 roles / 3 assets / 2 scenes × 3 shots)."""

        lead, support, extra = "沈青禾", "顾言之", "老周"
        scene_a, scene_b, prop = f"{name}·起点", f"{name}·转折", f"{name}·信物"
        logline = premise or f"围绕「{name}」的一段尚未写完的故事，从一次意外的相遇开始。"
        synopsis_text = synopsis or (
            f"{description or name}。主角{lead}在最平常的一天撞见一件不平常的事，{support}的出现让事情有了转机，"
            f"而{extra}不经意的一句话点破了关键。故事从这里开始，后续可随时在分镜里继续补充。"
        )

        def shot(
            title: str,
            duration: float,
            size: str,
            move: str,
            angle: str,
            composition: str,
            lighting: str,
            characters: list[str],
            action: str,
            dialogue: list[dict[str, str]],
            monologue: str,
            sfx: list[str],
            bgm: str,
            action_template: str,
            motion: str,
            frames: int,
        ) -> dict[str, Any]:
            return {
                "title": title,
                "duration_sec": duration,
                "shot_size": size,
                "camera_move": move,
                "camera_angle": angle,
                "composition": composition,
                "lighting": lighting,
                "characters": characters,
                "action": action,
                "dialogue": dialogue,
                "inner_monologue": monologue,
                "sfx": sfx,
                "bgm": bgm,
                "whitebox": {"action_template": action_template, "motion": motion, "frames": frames},
            }

        characters = [
            {
                "name": lead,
                "role": "lead",
                "gender": "女",
                "age": "25",
                "appearance": f"眉眼清亮，衣着利落，是「{name}」故事里第一个站出来的人。",
                "personality": "遇事不慌，嘴上不饶人，心里有底线；越被看轻越要把事情做成。",
                "outfit": "简洁素净的日常装束，便于行动。",
                "voice": {"timbre": "清亮平稳"},
                "state_changes": [],
            },
            {
                "name": support,
                "role": "support",
                "gender": "男",
                "age": "27",
                "appearance": "神色沉静，话不多，常站在主角侧后方半步的位置。",
                "personality": "沉稳克制，做事讲章法，关键时刻会替主角兜底。",
                "outfit": "深色外套，衣领整洁。",
                "voice": {"timbre": "低沉简短"},
                "state_changes": [],
            },
            {
                "name": extra,
                "role": "extra",
                "gender": "男",
                "age": "52",
                "appearance": "面善朴素，像是这条街上随处可见的长辈。",
                "personality": "热心、话多，常常在不经意间点破关键。",
                "outfit": "旧而干净的日常衣服。",
                "voice": {"timbre": "沙哑温和"},
                "state_changes": [],
            },
        ]
        assets = [
            {
                "kind": "scene",
                "name": scene_a,
                "description": f"「{name}」故事开始的地方，日常却藏着不寻常的细节。",
                "tags": [name, "主场景"],
            },
            {
                "kind": "scene",
                "name": scene_b,
                "description": f"「{name}」故事的转折之地，光线与气氛都比起点更紧。",
                "tags": [name, "转折场景"],
            },
            {
                "kind": "prop",
                "name": prop,
                "description": "贯穿故事的一件小物件，是主角与关键人物之间的信物。",
                "tags": [name, "关键道具"],
            },
        ]
        scenes = [
            {
                "title": f"{name}·开场",
                "location": scene_a,
                "time_of_day": "傍晚",
                "mood": "平静、暗藏波澜",
                "summary": f"{lead}在{scene_a}遇到一件不寻常的小事，{extra}随口的一句话让她上了心。",
                "characters": [lead, extra, support],
                "shots": [
                    shot(
                        "平常的一天",
                        4.0,
                        "中景",
                        "固定",
                        "平视",
                        f"{lead}居画面左侧，{extra}在右侧前景，{scene_a}的环境在身后展开。",
                        "傍晚暖光斜照，人物轮廓柔和。",
                        [lead, extra],
                        f"{lead}正忙着手里的事，{extra}凑过来递了个东西，又压低声音说了句什么。",
                        [
                            {"speaker": extra, "text": "今天可别走老路，留心点。", "emotion": "随口、带点神秘"},
                            {"speaker": lead, "text": "……您这话什么意思？", "emotion": "一愣、追问"},
                        ],
                        f"{lead}（旁白）：这句没头没尾的话，像一个没关紧的门缝。",
                        ["街巷人声", "物件轻碰"],
                        "轻缓弦乐铺底",
                        "stand-off",
                        "A 递出物件，B 侧身接过并抬眼，镜头固定",
                        8,
                    ),
                    shot(
                        "信物的一角",
                        3.5,
                        "特写",
                        "推",
                        "俯拍",
                        f"{prop}占满画面下方，{lead}的手指停在它的边角，背景虚化。",
                        "暖光落在物件表面，细节清晰。",
                        [lead],
                        f"{lead}低头细看{prop}，发现边角刻着一行极小的字，眉头慢慢皱起。",
                        [],
                        f"{lead}（旁白）：这东西，不该出现在这里。",
                        ["指尖轻擦", "细微嗡鸣"],
                        "悬疑单音渐入",
                        "detail-hold",
                        "手指轻触物件后停住，镜头微推定格",
                        4,
                    ),
                    shot(
                        "抬头的那一眼",
                        4.5,
                        "中景",
                        "固定",
                        "过肩",
                        f"越过{lead}肩头拍{support}，他站在门口逆光处，身影修长。",
                        "门口逆光勾出轮廓，室内偏暗。",
                        [lead, support],
                        f"{support}不知何时出现在门口，与{lead}的目光撞在一起，两人之间隔着半个屋子。",
                        [
                            {"speaker": support, "text": "你手里的东西，从哪来的？", "emotion": "沉声、审视"},
                            {"speaker": lead, "text": "你先告诉我，你为什么会来。", "emotion": "警惕、不让步"},
                        ],
                        f"{lead}（旁白）：他来得太巧了，巧得像是早就知道。",
                        ["门轴轻响", "远处钟声"],
                        "低沉鼓点",
                        "confront",
                        "A 快步入画，B 原地不动，镜头横摇收住两人同框",
                        12,
                    ),
                ],
            },
            {
                "title": f"{name}·转折",
                "location": scene_b,
                "time_of_day": "雨夜",
                "mood": "紧绷、交锋",
                "summary": f"{lead}与{support}在{scene_b}把话说开，发现彼此要找的竟是同一条线索。",
                "characters": [lead, support, extra],
                "shots": [
                    shot(
                        "雨夜的尽头",
                        4.5,
                        "全景",
                        "移",
                        "平视",
                        f"{scene_b}的纵深构图，{lead}从画面左侧走入，{support}已在画面深处等着。",
                        "雨夜冷光，地面泛着湿漉漉的反光。",
                        [lead, support],
                        f"{lead}冒着雨赶到{scene_b}，{support}撑着伞站在廊下，听见脚步抬起眼。",
                        [
                            {"speaker": support, "text": "我猜你会来。", "emotion": "平静、笃定"},
                            {"speaker": lead, "text": "你猜对了，但答案得一起找。", "emotion": "干脆、带喘"},
                        ],
                        f"{lead}（旁白）：与其各自设防，不如把话摊开。",
                        ["雨打屋檐", "脚步踩水"],
                        "弦乐低回",
                        "walk-follow",
                        "镜头低位跟随人物步行五步后停住",
                        10,
                    ),
                    shot(
                        "并肩看的东西",
                        4.0,
                        "近景",
                        "固定",
                        "平视",
                        f"{lead}与{support}并肩而立，两人视线落在画面外的同一处，神情专注。",
                        "冷调侧光，两人面部清晰。",
                        [lead, support],
                        f"{lead}把{prop}递到{support}面前，{support}只看了一眼，神色就变了。",
                        [
                            {"speaker": support, "text": "原来他们要找的，一直是这个。", "emotion": "低声、凝重"},
                            {"speaker": lead, "text": "那我们的方向，没错。", "emotion": "坚定"},
                        ],
                        f"{lead}（旁白）：这一刻，我才确定他不是对手。",
                        ["雨声渐小", "衣料轻擦"],
                        "弦乐渐暖",
                        "handover",
                        "A 双手递出物件，B 低头细看，两人视线一致",
                        8,
                    ),
                    shot(
                        "下一步",
                        4.0,
                        "中景",
                        "固定",
                        "平视",
                        f"{lead}居前、{support}稍后半步，{extra}在画面右后方笑着点头。",
                        "雨停后的路灯暖光洒下，雨雾未散。",
                        [lead, support, extra],
                        f"{lead}收起{prop}，转身面对前路。{extra}远远摆手，{support}自然地跟到她侧后方半步。",
                        [
                            {"speaker": lead, "text": "走吧，下一站。", "emotion": "清亮、笃定"},
                            {"speaker": extra, "text": "路上当心！", "emotion": "远远、含笑"},
                        ],
                        f"{lead}（旁白）：故事的下半段，才刚刚开始。",
                        ["雨滴落地", "脚步渐远"],
                        "弦乐收束上扬",
                        "freeze-frame",
                        "镜头推近人物侧脸后定格两拍",
                        6,
                    ),
                ],
            },
        ]
        return {
            "logline": logline[:300],
            "synopsis": synopsis_text[:2000],
            "episode_summary": "开端 → 转折 → 收束，三拍结构；分镜可在项目中继续细化。",
            "characters": characters,
            "assets": assets,
            "scenes": scenes,
        }

    def _ensure_story(
        self, raw_story: Any, name: str, description: str, premise: str = "", synopsis: str = ""
    ) -> dict[str, Any]:
        story = copy.deepcopy(raw_story) if isinstance(raw_story, dict) else {}
        fallback = self._generic_story(name, description, premise, synopsis)
        for key in ("characters", "assets", "scenes"):
            if not story.get(key):
                story[key] = copy.deepcopy(fallback[key])
        if not story.get("logline"):
            story["logline"] = fallback["logline"]
        if not story.get("synopsis"):
            story["synopsis"] = fallback["synopsis"]
        if not story.get("episode_summary"):
            story["episode_summary"] = fallback["episode_summary"]
        return story

    def create_genre(self, payload: Any) -> dict[str, Any]:
        """Create a custom genre persisted under ``<data_dir>/drama/templates``."""

        if not isinstance(payload, dict):
            raise DramaValidationError("题材数据必须是 JSON 对象")
        name = self._clean_text(payload.get("name"), GENRE_NAME_MAX)
        if not name:
            raise DramaValidationError("题材名称不能为空（请填写 1-40 个字的题材名）")
        if self.find_genre_by_name(name) is not None:
            raise DramaValidationError(f"已存在同名题材「{name}」，可直接编辑它，或换一个名称")
        base_id = self._clean_text(
            payload.get("base_genre")
            or payload.get("base_template")
            or payload.get("from_genre")
            or payload.get("template_id"),
            80,
        )
        base: dict[str, Any] | None = None
        if base_id:
            if not self.has("genres", base_id):
                raise DramaNotFound(f"基础题材模板不存在：{base_id}")
            base = self._items["genres"][base_id]
        style_pack = self._clean_text(payload.get("style_pack"), 60)
        if style_pack and not self.has("style_packs", style_pack):
            raise DramaNotFound(f"风格包不存在：{style_pack}")
        if not style_pack:
            style_pack = str((base or {}).get("style_pack") or CUSTOM_GENRE_STYLE)
        description = self._clean_text(payload.get("description"), 300) or f"自定义题材：{name}"
        tags = self._clean_tags(payload.get("tags")) or list((base or {}).get("tags") or [])[:6] or ["自定义"]
        premise = self._clean_text(payload.get("premise") or payload.get("logline"), 300)
        synopsis = self._clean_text(payload.get("synopsis"), GENRE_TEXT_MAX)
        story = self._ensure_story(
            copy.deepcopy(base.get("story")) if base else None, name, description, premise, synopsis
        )
        if premise:
            story["logline"] = premise
            if not synopsis:
                story["synopsis"] = premise
        if synopsis:
            story["synopsis"] = synopsis
        opening = self._clean_text(payload.get("opening_hook"), 400) or (
            f"「{name}」的第一个转折：{story.get('logline') or description}"
        )
        stamp = now_iso()
        genre: dict[str, Any] = {
            "id": f"usr-gen-{uuid.uuid4().hex[:10]}",
            "name": name,
            "description": description,
            "tags": tags[:12],
            "style_pack": style_pack,
            "default_episodes": 1,
            "opening_hook": opening,
            "story": story,
            "source": "custom",
            "base_genre": base_id or None,
            "created_at": stamp,
            "updated_at": stamp,
        }
        kinds = self._user_pack_kinds()
        kinds.setdefault("genres", []).append(genre)
        self._write_user_pack(kinds)
        return self.get("genres", genre["id"])

    def update_genre(self, genre_id: str, patch: Any) -> dict[str, Any]:
        gid = str(genre_id or "").strip()
        item = self._items["genres"].get(gid)
        if item is None:
            raise DramaNotFound(f"题材不存在：{genre_id}")
        if gid in self._builtin_ids["genres"]:
            raise DramaStateError("内置题材不可直接修改；可「另存为自定义题材」后再编辑。")
        if not isinstance(patch, dict):
            raise DramaValidationError("题材更新必须是 JSON 对象")
        allowed = {"name", "description", "tags", "style_pack", "opening_hook", "premise", "logline", "synopsis"}
        if not any(key in patch for key in allowed):
            raise DramaValidationError("没有可更新的题材字段（支持：" + "、".join(sorted(allowed)) + "）")
        updated = copy.deepcopy(item)
        updated["source"] = "custom" if item.get("source") == "custom" else str(item.get("source") or "imported")
        if "name" in patch:
            name = self._clean_text(patch.get("name"), GENRE_NAME_MAX)
            if not name:
                raise DramaValidationError("题材名称不能为空")
            if self.find_genre_by_name(name, exclude_id=gid) is not None:
                raise DramaValidationError(f"已存在同名题材「{name}」，请换一个名称")
            updated["name"] = name
        if "description" in patch:
            updated["description"] = self._clean_text(patch.get("description"), 300) or f"自定义题材：{updated['name']}"
        if "tags" in patch:
            updated["tags"] = self._clean_tags(patch.get("tags")) or ["自定义"]
        if "style_pack" in patch:
            style_pack = self._clean_text(patch.get("style_pack"), 60)
            if style_pack and not self.has("style_packs", style_pack):
                raise DramaNotFound(f"风格包不存在：{style_pack}")
            updated["style_pack"] = style_pack or str(updated.get("style_pack") or CUSTOM_GENRE_STYLE)
        raw_story = updated.get("story")
        story: dict[str, Any] = raw_story if isinstance(raw_story, dict) else {}
        if "premise" in patch or "logline" in patch:
            premise = self._clean_text(patch.get("premise", patch.get("logline")), 300)
            story["logline"] = premise
            if "synopsis" not in patch and "premise" in patch:
                story["synopsis"] = premise or str(story.get("synopsis") or "")
        if "synopsis" in patch:
            story["synopsis"] = self._clean_text(patch.get("synopsis"), GENRE_TEXT_MAX)
        updated["story"] = story
        if "opening_hook" in patch:
            updated["opening_hook"] = self._clean_text(patch.get("opening_hook"), 400)
        updated["updated_at"] = now_iso()
        kinds = self._user_pack_kinds()
        kinds["genres"] = [updated if str(entry.get("id")) == gid else entry for entry in kinds.get("genres", [])]
        self._write_user_pack(kinds)
        return self.get("genres", gid)

    def delete_genre(self, genre_id: str) -> bool:
        gid = str(genre_id or "").strip()
        if gid not in self._items["genres"]:
            raise DramaNotFound(f"题材不存在：{genre_id}")
        if gid in self._builtin_ids["genres"]:
            raise DramaStateError("内置题材不可删除；可另存为自定义题材。")
        kinds = self._user_pack_kinds()
        remaining = [entry for entry in kinds.get("genres", []) if str(entry.get("id")) != gid]
        if remaining:
            kinds["genres"] = remaining
        else:
            kinds.pop("genres", None)
        self._write_user_pack(kinds)
        return True

    def save_genre_as_custom(self, genre_id: str, name: str | None = None) -> dict[str, Any]:
        """Duplicate any genre (built-in or custom) into an editable custom copy."""

        gid = str(genre_id or "").strip()
        base = self._items["genres"].get(gid)
        if base is None:
            raise DramaNotFound(f"题材不存在：{genre_id}")
        base_name = str(base.get("name") or "题材")
        candidate = self._clean_text(name, GENRE_NAME_MAX) or f"{base_name}（自定义）"[:GENRE_NAME_MAX]
        if self.find_genre_by_name(candidate) is not None:
            if name:
                raise DramaValidationError(f"已存在同名题材「{candidate}」，请换一个名称")
            stem = base_name[: GENRE_NAME_MAX - 6]
            for idx in range(2, 100):
                candidate = f"{stem}（自定义{idx}）"[:GENRE_NAME_MAX]
                if self.find_genre_by_name(candidate) is None:
                    break
        return self.create_genre(
            {
                "name": candidate,
                "base_genre": gid,
                "description": base.get("description"),
                "tags": base.get("tags"),
                "style_pack": base.get("style_pack"),
                "opening_hook": base.get("opening_hook"),
            }
        )

    # ------------------------------------------------------------- building
    def style_of(self, style_pack_id: str | None) -> dict[str, Any]:
        if not style_pack_id or not self.has("style_packs", style_pack_id):
            return {}
        return self.get("style_packs", style_pack_id)

    def build_style(self, style_pack_id: str | None, *, base: dict[str, Any] | None = None) -> dict[str, Any]:
        style = copy.deepcopy(base or DEFAULT_STYLE)
        pack = self.style_of(style_pack_id or str(style.get("style_pack") or ""))
        if pack:
            style["style_pack"] = pack["id"]
            for key in ("aspect_ratio", "palette", "notes", "language", "positive", "negative"):
                if pack.get(key):
                    style[key] = pack[key]
            if isinstance(pack.get("resolution"), list) and len(pack["resolution"]) == 2:
                style["resolution"] = list(pack["resolution"])
        return style

    def build_storyboard(
        self,
        genre_id: str | None,
        *,
        title: str = "",
        premise: str = "",
        episodes: int = 1,
        style_pack: str | None = None,
        seed: int = 0,
    ) -> dict[str, Any]:
        """Build a complete storyboard skeleton (characters/assets/episodes) from a genre preset.

        An unknown ``genre_id`` falls back to the first built-in genre instead of
        raising a 404, so project creation never fails on a stale genre reference.
        """

        genres = self.list_kind("genres")
        if not genres:
            raise DramaNotFound("内置题材模板为空")
        genre: dict[str, Any] | None = None
        if genre_id:
            genre = next((item for item in genres if str(item.get("id")) == str(genre_id)), None)
        if genre is None:
            genre = genres[seed % len(genres)]

        story = copy.deepcopy(genre.get("story") or {})
        casts = story.get("characters") or []
        characters = []
        for raw in casts:
            entry = copy.deepcopy(raw)
            entry.pop("id", None)
            characters.append(entry)
        scenes = story.get("scenes") or []
        out_episodes: list[dict[str, Any]] = []
        for ep_index in range(1, max(1, min(int(episodes or 1), 12)) + 1):
            ep_scenes = []
            for sc_index, scene in enumerate(scenes, start=1):
                sc = copy.deepcopy(scene)
                sc.pop("id", None)
                for shot in sc.get("shots") or []:
                    shot.pop("id", None)
                sc["title"] = f"{scene.get('title') or f'场次 {sc_index}'}" + (
                    f"（第 {ep_index} 集）" if episodes > 1 else ""
                )
                ep_scenes.append(sc)
            out_episodes.append(
                {
                    "title": f"第 {ep_index} 集" + (f"：{title}" if title and ep_index == 1 else ""),
                    "summary": story.get("episode_summary") or story.get("synopsis") or premise,
                    "scenes": ep_scenes,
                }
            )
        return {
            "genre": genre.get("id"),
            "title": title or genre.get("name") or "未命名漫剧",
            "logline": premise or story.get("logline") or "",
            "synopsis": premise or story.get("synopsis") or "",
            "style": self.build_style(style_pack or genre.get("style_pack")),
            "characters": characters,
            "assets": copy.deepcopy(story.get("assets") or []),
            "episodes": out_episodes,
        }

    def build_project_payload(
        self,
        template_id: str | None = None,
        *,
        title: str | None = None,
        premise: str = "",
        genre: str | None = None,
        episodes: int = 1,
        style_pack: str | None = None,
    ) -> dict[str, Any]:
        """Build a normalised project document from a project template or genre preset."""

        if template_id and self.has("project_templates", template_id):
            template = self.get("project_templates", template_id)
            raw = copy.deepcopy(template.get("project") or {})
            raw["id"] = None
            raw["template_id"] = template_id
            genre_ref = raw.pop("episodes_from_genre", None)
            if not raw.get("episodes") and (genre_ref or raw.get("genre") or template.get("genre")):
                storyboard = self.build_storyboard(
                    genre_ref or raw.get("genre") or template.get("genre"),
                    title=str(raw.get("title") or ""),
                    premise=str(raw.get("logline") or ""),
                    episodes=1,
                    style_pack=style_pack or template.get("style_pack"),
                )
                raw.setdefault("style", storyboard["style"])
                raw.setdefault("characters", storyboard["characters"])
                raw.setdefault("assets", storyboard["assets"])
                raw["episodes"] = storyboard["episodes"]
            if title:
                raw["title"] = title
            if premise:
                raw["logline"] = premise
                raw["synopsis"] = premise
            if genre:
                raw["genre"] = genre
            chosen_style = style_pack or template.get("style_pack") or raw.get("style_pack")
            style_raw = raw.get("style")
            style = style_raw if isinstance(style_raw, dict) else {}
            settings_raw = raw.get("settings")
            settings = settings_raw if isinstance(settings_raw, dict) else {}
            base_style_raw = settings.get("style")
            base_style = base_style_raw if isinstance(base_style_raw, dict) else style
            merged_style = {
                **base_style,
                **self.build_style(str(chosen_style) if chosen_style else None, base=base_style),
            }
            settings["style"] = merged_style
            raw["settings"] = settings
            raw["style"] = merged_style
            project = normalize_project(raw)
            project["template_id"] = template_id
            return project

        genre_id = genre or (self.list_kind("genres") or [{}])[0].get("id") or "urban-reversal"
        storyboard = self.build_storyboard(
            genre_id, title=title or "", premise=premise, episodes=episodes, style_pack=style_pack
        )
        raw = {
            "title": title or storyboard["title"],
            "genre": storyboard["genre"],
            "template_id": template_id,
            "logline": storyboard["logline"],
            "synopsis": storyboard["synopsis"],
            "style": storyboard["style"],
            "settings": {"style": storyboard["style"]},
            "characters": storyboard["characters"],
            "assets": storyboard["assets"],
            "episodes": storyboard["episodes"],
        }
        project = normalize_project(raw)
        project["template_id"] = template_id or f"genre:{storyboard['genre']}"
        return project

    # ------------------------------------------------------- workflow / action
    @staticmethod
    def _pack_executable(pack: dict[str, Any]) -> bool:
        """A pack is executable when it carries an inline API graph or a local workflow ref."""

        if isinstance(pack.get("workflow"), dict) and pack.get("workflow"):
            return True
        ref = pack.get("workflow_ref")
        return isinstance(ref, dict) and bool(str(ref.get("path") or ""))

    def workflow_pack_for(self, stage: str, preferred: str | None = None) -> dict[str, Any] | None:
        """Return a bound workflow pack for ``stage``.

        If ``preferred`` matches the stage it is returned first; otherwise
        user/imported packs win over built-in defaults.  A pack counts as
        executable when it carries an inline API graph or a local workflow ref.
        """

        packs = self.list_kind("workflow_packs")
        if preferred:
            chosen = next(
                (
                    pack
                    for pack in packs
                    if str(pack.get("id")) == str(preferred)
                    and str(pack.get("stage")) == stage
                    and self._pack_executable(pack)
                ),
                None,
            )
            if chosen is not None:
                return copy.deepcopy(chosen)

        user_ids = self._user_ids.get("workflow_packs", set())

        def _stage_match(pack: dict[str, Any]) -> bool:
            return str(pack.get("stage")) == stage and self._pack_executable(pack)

        chosen = next((pack for pack in packs if _stage_match(pack) and str(pack.get("id")) in user_ids), None)
        if chosen is None:
            chosen = next((pack for pack in packs if _stage_match(pack)), None)
        return copy.deepcopy(chosen) if chosen is not None else None

    def action_template(self, action_id: str) -> dict[str, Any] | None:
        """Return an action template by id, or ``None`` when missing."""

        if not action_id:
            return None
        item = self._items["action_templates"].get(str(action_id))
        return copy.deepcopy(item) if item is not None else None

    def list_workflow_bindings(self) -> dict[str, str]:
        """Map every stage that has a built-in pack to its default pack id."""

        bindings: dict[str, str] = {}
        for pack in self.list_kind("workflow_packs"):
            stage = str(pack.get("stage") or "")
            if stage and stage not in bindings:
                bindings[stage] = str(pack.get("id") or "")
        return bindings


def default_library(data_dir: Path | str | None = None) -> TemplateLibrary:
    return TemplateLibrary(data_dir)
