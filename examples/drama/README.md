# AI 漫剧示例项目与模板包

本目录提供可直接导入的示例项目包与示例模板包，用于走通「剧本/分镜 → 白模预演 → 关键帧 → 图生视频 → 配音 → 超分 → 合成」流水线。

## 文件清单

| 文件 | 类型 | 说明 |
| --- | --- | --- |
| `urban-reversal-quick.project.json` | 项目包（schema `local-ai-hub.drama.project`） | 都市逆袭题材，3 个角色、3 个资产、2 个场景、7 个镜头，含对白、心理活动与白模动作模板。 |
| `showcase.template-pack.json` | 模板包（schema `local-ai-hub.drama.template_pack`） | 1 个自定义风格包、1 个带示例 workflow 骨架的关键帧工作流包、1 个白模动作模板。 |

## 导入示例项目

### CLI

```powershell
# 导入项目（已存在同 id 时默认保留旧项目并另存副本；加 --overwrite 覆盖）
local-ai-hub drama import examples/drama/urban-reversal-quick.project.json

# 查看项目列表 / 进入项目详情
local-ai-hub drama list
local-ai-hub drama show prj_a1b2c3d4
```

### REST

服务启动后（路由前缀以实际挂载为准，通常为 `/api`）：

```http
POST /api/drama/projects/import
Content-Type: application/json

< urban-reversal-quick.project.json 的完整内容 >
```

可选查询参数 `?overwrite=true` 覆盖已存在 id 的项目。

### 桌面入口

在「AI 漫剧」页面选择「导入项目」，上传 `urban-reversal-quick.project.json`；导入后可从项目卡片进入分镜、白模预演与流水线。

## 导入示例模板包

### CLI

```powershell
# 校验并导入模板包（重复导入默认跳过已存在项；加 --overwrite 覆盖）
local-ai-hub drama templates-import examples/drama/showcase.template-pack.json

# 导出当前模板包（可按类型过滤）
local-ai-hub drama templates-export --kinds style_packs,workflow_packs --output my-pack.json
```

### REST

```http
POST /api/drama/templates/import?overwrite=false
Content-Type: application/json

< showcase.template-pack.json 的完整内容 >
```

导入结果返回 `imported`（按类型列出新模板 id）、`skipped`（被跳过的同名/已存在项）与 `user_dir`。模板包持久化在 `<data_dir>/drama/templates/user_pack.json`，与内置模板叠加；内置同名模板需要 `overwrite=true` 才会被覆盖。

## 模板类型与字段

内置模板类型（`TEMPLATE_KINDS`）：

| 类型 | 用途 | 关键字段 |
| --- | --- | --- |
| `genres` | 题材预设：人物、资产、场次与分镜骨架 | `name` / `description` / `tags` / `style_pack` / `default_episodes` / `opening_hook` / `story{logline, synopsis, episode_summary, characters, assets, scenes}` |
| `shot_templates` | 镜头语言模板（景别、运镜、角度、桥段） | `id` / `name` / `category` / `shot_size` / `camera_move` / `camera_angle` / `duration_sec` / `composition` / `prompt_hint` |
| `style_packs` | 视觉风格包 | `id` / `name` / `description` / `aspect_ratio` / `resolution` / `palette` / `positive` / `negative` / `notes` |
| `workflow_packs` | 与阶段绑定的 ComfyUI 工作流模板包 | `id` / `name` / `stage` / `engine` / `description` / `models` / `prompt_tokens` / `workflow` / `note` |
| `action_templates` | 白模动作模板（走位、方向、帧数） | `id` / `name` / `category` / `motion` / `frames` / `prompt_hint` |
| `voice_presets` | 音色预设 | `id` / `name` / `gender` / `timbre` / `speed` / `provider` / `voice_id` |
| `project_templates` | 开箱即用项目模板 | `id` / `name` / `description` / `genre` / `style_pack` / `project`（内嵌完整项目或回退题材） |

### 角色（`story.characters`）

`name` / `role`（`lead` 主角、`support` 有名配角、`extra` 一次性背景角色）/ `gender` / `age` / `appearance` / `personality` / `outfit` / `voice{timbre, speed, provider, voice_id}` / `state_changes`。

### 资产（`story.assets`）

`kind`（`scene` 场景、`prop` 道具、`costume` 服装、`reference` 参考素材）/ `name` / `description` / `tags`。

### 镜头（`scenes.shots`）

`title` / `duration_sec` / `shot_size` / `camera_move` / `camera_angle` / `composition` / `lighting` / `location` / `time_of_day` / `characters`（角色名）/ `asset_refs`（资产 id）/ `action` / `dialogue[{speaker, text, emotion}]` / `inner_monologue` / `sfx` / `bgm` / `whitebox{action_template, motion, frames}`。

## 制作自己的 workflow 模板包

模板包根结构：

```json
{
  "schema": "local-ai-hub.drama.template_pack",
  "schema_version": 1,
  "exported_at": "2026-12-21T10:00:00+08:00",
  "kinds": {
    "workflow_packs": [ { "id": "...", "stage": "keyframe", "workflow": { } } ],
    "style_packs": [ ],
    "action_templates": [ ]
  }
}
```

### 阶段（`stage`）取值

`script` / `assets` / `whitebox` / `keyframe` / `video` / `voice` / `upscale` / `compose`。一个工作流包只绑定一个阶段。

### 工作流占位符（`workflow` 内由流水线自动填充）

| 占位符 | 含义 | 典型阶段 |
| --- | --- | --- |
| `{{prompt}}` | 该镜头的中文画面/动作提示词 | keyframe / assets / whitebox |
| `{{negative_prompt}}` | 负面提示词 | keyframe / assets |
| `{{width}}` / `{{height}}` | 出图/出片尺寸（默认 960×540，风格包可改） | keyframe / assets / whitebox |
| `{{seed}}` | 随机种子 | keyframe / video |
| `{{image}}` | 首帧/参考图（输入图像节点） | video / assets / upscale |
| `{{frames}}` | 视频帧数 | video / whitebox |
| `{{fps}}` | 帧率 | video |
| `{{target_width}}` / `{{target_height}}` | 超分目标尺寸（默认 1920×1080） | upscale |
| `{{voice_id}}` / `{{provider}}` / `{{speed}}` / `{{emotion}}` | 配音音色、提供者、语速、情感 | voice |

### 注意事项

- 内置 `workflow_packs` 出厂 `workflow: null`：未绑定真实工作流时，流水线只生成明确标注的占位预览；导入带 `workflow` 的模板包后才可真实出图/出片。
- `workflow` 写 ComfyUI API 格式 JSON（节点 id → `class_type` / `inputs`）。节点名、模型名需按本机 ComfyUI 版本替换；`showcase.template-pack.json` 中的骨架仅为占位示例。
- 提示词画面语义以中文为主；结构标签与占位符按工作流规范写。
- 合规边界：情色含蓄不露骨；血迹不做猎奇特写，不展示开放性伤口与尸体细节；不涉及政治敏感内容。
- 超分默认 `SeedVR2 7B(int8)`：`960×540 → 1920×1080`，可在项目设置或单个镜头覆盖。
