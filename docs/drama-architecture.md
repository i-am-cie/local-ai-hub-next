# AI 漫剧创作系统架构（v0.10.0）

> 本文档描述 `local_ai_hub.drama` 包的内部契约：数据模型、阶段语义、提供者协议与各入口共享的 `DramaService` 接口。
> 使用者文档见 [DRAMA.md](DRAMA.md)。

## 1. 模块位置与职责

| 文件 | 职责 |
| --- | --- |
| `src/local_ai_hub/drama/models.py` | 纯 JSON 数据模型：常量、校验/归一化、id 生成、镜头遍历、进度计算、任务结构 |
| `src/local_ai_hub/drama/store.py` | 文件持久化：`<data_dir>/drama/projects/<prj_id>/project.json`、`tasks/`、`logs/`、`templates/` |
| `src/local_ai_hub/drama/templates.py` | 模板库 `TemplateLibrary`：题材预设 / 分镜模板 / 风格包 / 工作流模板包 / 白模动作模板 / 音色预设 / 项目模板，导入导出模板包 |
| `src/local_ai_hub/drama/prompts.py` | 中文画面语义提示词生成：关键帧、图生视频、负面词、白模预演、配音行 |
| `src/local_ai_hub/drama/providers.py` | 能力探测与提供者解析 `ProviderRegistry`（真实服务 / 占位预览 / 适配器扩展） |
| `src/local_ai_hub/drama/pipeline.py` | 端到端流水线 `DramaPipeline`：任务、断点续跑、失败重跑、幂等、日志、成片清单 |
| `src/local_ai_hub/drama/service.py` | 统一门面 `DramaService`（`container.drama`），被 REST / CLI / MCP / 桌面共用 |
| `src/local_ai_hub/drama/data/*.json` | 内置模板数据（随包与 EXE 一起分发） |
| `src/local_ai_hub/lifecycle/api/routes_drama.py` | REST API（挂载在 `/api/drama/*`） |
| `src/local_ai_hub/drama_cli.py` | CLI 子命令 `local-ai-hub drama ...` |
| `src/local_ai_hub/lifecycle/services/drama_tools.py` | MCP 工具注册（由 `ToolRegistry._register_all` 调用，写工具受 `mcp_write_access` 门控） |
| `src/local_ai_hub/desktop/pages/drama.py` | 桌面「AI 漫剧」页面（深色主题，`(container, ctx)` 构造） |

## 2. 固定流水线

```
script → assets → whitebox → keyframe → video → voice → upscale → compose
剧本/分镜 → 角色与场景资产 → 白模预演 → 镜头出图 → 图生视频 → 配音/音效 → 超分 → 合成导出
```

- `script` / `assets` / `compose` 是**项目级**阶段（状态存于 `project["pipeline"][stage]`）。
- `whitebox` / `keyframe` / `video` / `voice` / `upscale` 是**镜头级**阶段（状态存于 `shot["stages"][stage]`）。

阶段状态取值：`pending | running | done | preview | failed | skipped`。
`done / preview / skipped` 视为完成（`models.DONE_STATUSES`）。

镜头级状态记录：

```json
{
  "status": "preview",
  "artifact": {
    "kind": "svg|image|video|audio|json|text",
    "path": "assets/shots/<shot_id>/keyframe.svg",
    "mime": "image/svg+xml",
    "simulated": true,
    "provider": "placeholder",
    "created_at": "2026-12-21T15:00:00+08:00"
  },
  "attempts": 1,
  "error": null,
  "simulated": true,
  "provider": "placeholder",
  "updated_at": "2026-12-21T15:00:00+08:00"
}
```

`simulated: true` 表示占位预览（未调用真实模型/服务），任何入口都不得把它当作真实生成结果。
镜头 `status` 由 `models.refresh_shot_status(shot)` 推导：`pending | in_progress | preview | ready | failed`。

## 3. 提供者协议（`providers.py`）

```python
class StageProvider(Protocol):
    def execute(self, request: dict[str, Any]) -> dict[str, Any]: ...
```

调用 `ProviderRegistry.resolve(kind, project)` 得到提供者或 `None`（占位预览）。`kind` ∈
`llm | image | whitebox | video | voice | upscale | compose`。

`request` 常见字段：`kind`, `stage`, `task`（`storyboard` / `character_sheet` / `asset_sheet` / `whitebox` /
`keyframe` / `video` / `voice` / `upscale`）, `project`, `project_id`, `shot`, `prompt`（以及 `negative_prompt` /
`width` / `height` / `seed` / `image` / `lines` / `from` / `to` / `model` / `engine` / `duration_sec` / `fps`）,
`artifact_rel`（建议的相对输出路径）。

`execute()` 返回：

```python
{"status": "done|preview|skipped", "artifact": {...} | None, "simulated": bool,
 "provider": "名称", "note": "中文说明", "data": {...可选}}
```

- `llm` 的 `task="storyboard"` 返回 `{"storyboard": {"episodes": [...], "characters": [...可选], "assets": [...可选], "synopsis": "...可选"}, ...}`。
- 抛出异常即视为该阶段/镜头失败（流水线记录 `failed`，可 `rerun_failed` 重跑）。
- `ProviderRegistry` 公开方法：`capabilities()`（每种能力 `{kind,label,available,provider,provider_label,simulated,detail,hint}` + `preview_mode`/`offline_mode`/`adapters`）、`resolve(kind, project=None)`、`override(kind, provider)`、`clear_override(kind=None)`、`invalidate()`、`register_adapter(kind, name, config)`、`list_adapters()`。
- 真实探测必须尊重离线/测试环境：`LAH_DISABLE_NETWORK` 置位时不发起任何网络请求；不启动/杀死进程；不下载模型。

## 4. 模板库（`templates.py`）

模板类型：`genres / shot_templates / style_packs / workflow_packs / action_templates / voice_presets / project_templates`。

内置文件格式（`drama/data/<file>.json`）：`{"kind": "...", "version": 1, "items": [{...}]}`，每条带唯一 `id`。
用户模板包落在 `<data_dir>/drama/templates/user_pack.json`，格式：

```json
{"schema": "local-ai-hub.drama.template_pack", "schema_version": 1,
 "kinds": {"style_packs": [{"id": "sty_x", "name": "...", ...}], "workflow_packs": [{"id": "wf_x", "stage": "keyframe", "workflow": {...}}]}}
```

`workflow_packs` 条目若带 `workflow`（ComfyUI API 格式 JSON），可用 `{{prompt}} {{negative_prompt}} {{width}} {{height}} {{seed}} {{image}} {{frames}} {{fps}} {{target_width}} {{target_height}}` 占位符；
未绑定 `workflow` 时真实提供者不可用，只能占位预览。

`TemplateLibrary` 方法：`reload()`（跳过与内置题材同 id 的用户条目，内置不可覆盖）、`list_kind(kind)`（`genres` 注入 `source / source_label / builtin / editable`）、`list_templates()`、`get(kind, id)`、`has(kind, id)`、`overview()`、
`export_pack(kinds=None, ids=None)`（自定义题材随 `genres` 导出）、`validate_pack(data)`、`import_pack(data, overwrite=False)`（内置题材 id 永远跳过；导入的题材无 `source` 时记为 `imported`）、
`style_of(id)`、`build_style(style_pack_id, base=None)`、`build_storyboard(genre_id, title=, premise=, episodes=, style_pack=)`、
`build_project_payload(template_id, title=, premise=, genre=, episodes=, style_pack=)`、
`workflow_pack_for(stage, preferred=None)`、`action_template(action_id)`、`list_workflow_bindings()`；
自定义题材（v0.11.3，持久化到 `data_dir/drama/templates/user_pack.json`）：`genre_source(id)`、`find_genre_by_name(name, exclude_id=None)`、`create_genre(payload)`（id `usr-gen-<10hex>`；`base_genre` 可选复制骨架，省略走 `_generic_story` 通用骨架）、`update_genre(genre_id, patch)`（内置抛 `DramaStateError`）、`delete_genre(genre_id)`（内置抛 `DramaStateError`）、`save_genre_as_custom(genre_id, name=None)`（默认「原名（自定义）」，重名自动加序号）。

内置数据规模（v0.11.3）：**26 个题材预设**（原 8 个 + 18 个新增主流短剧题材，每个 3 角色 / 3 资产 / 2 场 6 镜）、14 个分镜模板、8 个风格包、19 个白模动作模板、6 个工作流模板包、10 个音色预设、3 个项目模板；此外为用户自定义题材（不计入内置规模）。

## 5. 提示词（`prompts.py`）

- `compose_image_prompt(shot, characters=, assets=, style=) -> str`（场景/角色/道具/动作/镜头语言/构图/光影/色调/风格）
- `compose_video_prompt(shot, characters=, assets=, style=) -> str`
- `compose_negative_prompt(style=None) -> str`
- `compose_whitebox_prompt(shot, action_template=None) -> {"action_template","motion","frames","prompt"}`
- `compose_tts_lines(shot, characters=) -> [{"kind","speaker","speaker_id","voice_id","provider","text","emotion","duration_sec"}]`
- `apply_prompt_defaults(project) -> int`（只补全不覆盖；`create_project` / `import_project` 自动调用）
- `compose_character_sheet_prompt(character, style=None) -> str`（角色三视图设定稿）
- `compose_asset_sheet_prompt(asset, style=None) -> str`（场景 / 道具资产设定稿）
- `compose_storyboard_instructions(project, episode_index=0, count=6) -> str`（文本模型分镜指令）

## 6. `DramaService` 统一门面（`container.drama`）

元信息 / 能力：`meta()`、`capabilities()`、`list_adapters()`、`register_adapter(kind, name, config)`。
模板：`list_templates(kind=None)`、`get_template(kind, id)`、`export_template_pack(kinds=None, ids=None)`、
`validate_template_pack(data)`、`import_template_pack(data, overwrite=False)`。
题材库（v0.11.3）：`list_genres()`（`{genres, count, builtin_count, custom_count, builtin, custom}`）、`get_genre(id)`、`create_genre(payload)`、`update_genre(id, patch)`、`delete_genre(id)`、`save_genre_as_custom(id, name=None)`；
项目：`list_projects()`（摘要含 `genre_name / genre_source / has_genre / needs_genre / shots / editable / edit_hint`）、`create_project(payload=None)`（`{}` 即可：**先建后选**——不含 `genre / template_id / premise`（或显式 `blank: true` / `mode: "blank" | "empty"`）时创建空白项目：标题「未命名漫剧」、1 个空白剧集、`genre=""`、`needs_genre: true`、`setup_hint`；否则按题材 / 项目模板生成分镜骨架。`episodes` 缺失/空/0/负数→1 集；返回值带非持久化的 `editable / edit_hint / needs_genre / setup_hint`）、`import_project(data, overwrite=False)`（旧包缺 `title` / `episodes` 自动补齐，至少 1 集）、
`get_project(id)`、`update_project(id, patch)`（支持 `title / genre / logline / synopsis / notes / template_id / style / settings` 与 `premise` 别名；空白标题回落默认名；空白项目的空 `genre` 保持为空）。
题材应用（v0.11.3）：`apply_genre(project_id, payload=None, *, genre=None, premise=None, style_pack=None, mode=None)` → `{"project": 带提示字段的副本, "applied": report{...}}`。`mode`：`replace`（默认，别名 `regenerate / overwrite / rebuild / full`）重建每集场景与镜头（多集场次标题加「（第 N 集）」）；`fill`（别名 `empty / append / keep`）只补空剧集。始终保留标题、备注、已有梗概（除非传 `premise`）、已有角色与资产（含 id、定稿、引用）与剧集 id/标题，按名补齐缺失角色 / 资产；首次选题或切换题材且未指定 `style_pack` 时采用题材默认风格包。题材为空 → `DramaValidationError`，未知题材 / 风格包 → `DramaNotFound`，未知 `mode` → `DramaValidationError`。
结构编辑：`add_episode(project_id, payload=None)`（`scenes_source`: `"genre"` 默认按题材模板生成场景镜头 / `"copy"` 或 `copy_from` 复用某集分镜副本 / `"empty"` 留空 / 显式 `scenes`；返回副本附 `generation{source,scenes,shots}`）、`update_episode`（空白标题回落「第 N 集」）、`remove_episode`（最后一集抛 `DramaStateError` → REST 409）、`add_scene` / `update_scene` / `remove_scene`、
`add_shot` / `update_shot` / `remove_shot`、`upsert_character` / `approve_character(id, char_id, approved=True)` / `remove_character`、
`upsert_asset` / `approve_asset` / `remove_asset`、`apply_style(id, style_pack_id)`、`regenerate_prompts(id, shot_id=None)`、
`generate_storyboard(id, genre=, premise=, episodes=, template_id=, style_pack=)`。
流水线：`continue_project(id, stages=None, force=False, idempotency_key=None)`、`run_shot(id, shot_id, stages=None, force=True, idempotency_key=None)`、
`rerun_failed(id, stages=None, idempotency_key=None)`、`list_tasks(project_id=None, limit=50)`、`get_task(task_id)`、
`task_logs(task_id, limit=200)`、`project_logs(project_id, limit=200)`。
进度 / 导出：`progress(id)`、`export_checklist(id)`。

所有业务异常继承 `DramaError(ValueError)`：`DramaNotFound`（→ HTTP 404）、`DramaValidationError`（→ 400）、`DramaStateError`（→ 409）。
任务返回结构见 `models.task_brief`：`id/kind/project_id/shot_id/requested_stages/force/status/idempotency_key/created_at/started_at/finished_at/progress{percent,done,total,message,current_stage}/stage_results{stage:{done,preview,failed,skipped,status}}/result{message,preview,failed,done,skipped,simulated,percent,next_stage,shots_total,shots_done}/error`。

## 7. 创作规范（所有入口一致）

- AI 漫剧不逐项让用户拍板文字稿：模板/流水线直接产出可审的分镜、占位预览与成片清单。
- 流程固定包含白模预演（`whitebox`），动作模板尽量带动作。
- 主角与有名字/重复出场的配角（`role` = `lead` / `support`）与任何 `state_changes` 非空的角色：`status` 置为 `needs_approval`，需 `approve_character` 拍板；一次性背景角色（`extra`）自动定稿为 `approved`。
- 短剧多写心理活动（`inner_monologue`），台词克制自然。
- 血腥不猎奇特写、情色含蓄不露骨；负面词默认排除低俗猎奇。
- 提示词画面语义以中文为主；结构标签/工作流占位符按工作流规范写。
- 超分默认 `SeedVR2 7B(int8)`：`960x540 → 1920x1080`（`project.settings.upscale`），每镜头可用 `shot.upscale` 覆盖。