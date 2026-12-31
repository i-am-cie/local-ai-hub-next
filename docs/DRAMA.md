# AI 漫剧创作系统（AI Comic Drama）

Local AI Hub 内置的端到端漫剧创作子系统：从一句话梗概 / 题材模板出发，产出剧集、场次、分镜、角色与资产设定，按固定流水线推进白模预演、关键帧、图生视频、配音、超分与合成，并支持项目与模板包的导入导出。

> 架构与内部契约见 [drama-architecture.md](drama-architecture.md)；MCP 工具清单与门控见 [MCP.md](MCP.md)。

## 1. 功能概览

- **项目管理**：创建、查看、编辑、删除漫剧项目；**先建后选**（v0.11.3）：新建只需 `{}` 即创建空白项目「未命名漫剧」（1 个空白剧集、尚未选题材、`genre` 为空串、`needs_genre: true`、`setup_hint` 提示选题材），随后在项目详情的「项目设定 / 题材与分镜」里选题材并生成分镜；也可按题材 / 项目模板 / 风格包一次性生成初始分镜骨架。标题、题材、梗概、备注与剧集创建后随时可改（v0.11.2）。
- **题材与分镜（v0.11.3）**：`apply_genre` 可随时为项目选题材 / 切换题材并生成分镜——`replace`（默认）重建场景与镜头，`fill` 仅补全空剧集；已有分镜覆盖前桌面会确认；标题、备注、已有梗概、已有角色与资产（含 id、定稿、引用）保留，缺失角色 / 资产按名补齐；首次选题或切换题材且未指定风格包时采用题材默认风格包。
- **题材库与自定义题材（v0.11.3）**：内置 26 个主流短剧题材（原 8 个 + 新增 18 个，每个都有 3 角色 / 3 资产 / 2 场 6 镜完整骨架）；支持自定义题材 CRUD（名称、简介、标签、风格包、梗概，可选基于任一内置 / 自定义题材复制骨架，或从零生成通用骨架），持久化到 `<data_dir>/drama/templates/user_pack.json`；内置题材不可删除 / 覆盖，可另存为自定义；列表项带 `source`（`builtin` / `custom` / `imported`）与 `source_label`（内置 / 自定义 / 导入）徽标。
- **剧集管理**：随时新增 / 编辑 / 删除剧集（单集时也会显示入口）；新增剧集默认复用题材模板生成场景与镜头，也可选复用上一集分镜副本或刻意留空；删除需确认且项目至少保留 1 集。
- **结构化分镜**：剧集 → 场次 → 镜头三级结构；每个镜头记录景别、运镜、角度、构图、光影、动作、对白、内心独白、音效、配乐、关键帧 / 视频提示词、负面词、白模预演与超分覆盖。
- **角色与资产**：角色三视图、音色设定、状态变更记录；场景 / 道具 / 服装 / 参考素材资产。主角与有名配角需拍板定稿后再进入出图。
- **流水线任务**：断点续跑、单镜头执行、失败重跑、幂等键去重；任务带进度、阶段结果、日志与错误信息。
- **模板体系**：题材预设、分镜模板、风格包、ComfyUI 工作流模板包、白模动作模板、音色预设、项目模板，可整包导出 / 校验 / 导入。
- **能力探测**：按文本 / 图像 / 白模 / 视频 / 配音 / 超分 / 合成七类能力，报告真实服务是否可用、当前提供者与是否为占位预览。

## 2. 八阶段流水线

```
script → assets → whitebox → keyframe → video → voice → upscale → compose
剧本/分镜 → 角色与场景资产 → 白模预演 → 镜头出图 → 图生视频 → 配音/音效 → 超分 → 合成导出
```

| 阶段 | 级别 | 作用 |
| --- | --- | --- |
| `script` 剧本 / 分镜 | 项目级 | 按题材模板或本地文本模型生成剧集、场次与分镜（含对白、心理活动与镜头语言） |
| `assets` 角色与场景资产 | 项目级 | 整理角色一致性设定（外观、三视图、音色、参考图）与场景 / 道具资产 |
| `whitebox` 白模预演 | 镜头级 | 按动作模板生成白模预演（构图、走位、运镜），先定节奏再出图 |
| `keyframe` 镜头出图 | 镜头级 | 按中文画面语义提示词生成每个镜头的关键帧画面 |
| `video` 图生视频 | 镜头级 | 把关键帧转为图生视频镜头 |
| `voice` 配音 / 音效 | 镜头级 | 按对白与心理活动生成配音与音效 |
| `upscale` 超分 | 镜头级 | 默认 SeedVR2 7B(int8)，960×540 → 1920×1080，可按镜头覆盖 |
| `compose` 合成导出 | 项目级 | 汇总成片清单并按可用工具合成导出 |

阶段状态：`pending | running | done | preview | failed | skipped`；`done / preview / skipped` 视为完成。

**简单模式与专业模式差异**：简单模式的「AI 漫剧」一键生成会省略 `whitebox`（白模预演）阶段，并以 `skipped` 标记，避免要求用户额外准备白模工作流；简单引导也不部署 3D / Blender / blender-mcp 可选组件。专业模式保留完整白模预演、白模工作流绑定与 Blender 相关组件；已有项目中的白模字段与产物不受影响。

**分环节本地 / 云端模型路由（未发布）**：项目可在 `settings.stage_routing` 中逐环节选择 `local`（默认，本机生成）或 `cloud`（外部模型服务）。云端仅支持 `script`（OpenAI 兼容 `/chat/completions`）、`assets` 与 `keyframe`（`/images/generations`，支持 `b64_json` 或公网 `url` 下载）、`voice`（`/audio/speech`）；`whitebox / video / upscale / compose` 固定本机。云端端点复用「设置 → 外部模型服务」中已启用的公网 OpenAI 兼容服务，且必须显式选择模型；私网/局域网端点不可作为云端服务，默认本机模式也不会自动选中公网端点。

- **凭据边界**：每条路由只保存 `mode / endpoint_id / model / voice`，不保存 `api_key / secret / token / authorization / headers`；凭据只留在本机数据目录的 `endpoints.json`，运行期通过 `EndpointService` 读取。项目文件、导出包、日志与 API 响应均不回传密钥。
- **不静默回退**：选择了云端后，若端点缺失/停用/非公网/缺模型或调用失败，该阶段直接报错，不会回退本地模型、内置题材模板或占位预览。
- **显式外发提示**：桌面专业模式提供「分环节模型路由」卡片与保存前确认；简单模式不展示完整配置，仅在已有云端路由时显示一行提示，说明哪些环节会把梗概、提示词、参考图或配音文本发送到外部服务。
- **REST API**：`GET /api/drama/projects/{project_id}/routing` 返回 8 个环节当前路由、脱敏端点列表与外发提示；`PUT /api/drama/projects/{project_id}/routing/{stage}` 保存单个环节路由（请求体 `{mode, endpoint_id, model, voice}`）。

## 3. 快速开始

### 3.1 桌面端

启动 Local AI Hub 后，在左侧导航进入「**AI 漫剧**」页面：新建项目（直接建空白项目）→ 在详情「项目设定 / 题材与分镜」选题材 / 风格包 / 梗概并应用生成分镜 → 继续制作 → 在清单与镜头卡片上逐阶段推进、拍板角色、导出成片。页面为深色主题，所有改动实时写入本地数据目录。

- **新建项目 = 先建后选（v0.11.3）**：项目库主按钮「**新建项目**」不再弹出表单，直接一键创建空白项目「未命名漫剧」（1 个空白剧集、尚未选题材、无角色 / 资产 / 分镜）并选中进入详情；项目卡片显示「待选题材」徽标，概览提示「尚未选择题材，可在这里选题材并生成分镜」。原弹窗保留为次要入口「**从模板新建**」（标题可留空、题材 / 项目模板 / 梗概、无必填集数字段），适合想一次性直接出分镜的场景。
- **项目设定 / 题材与分镜（v0.11.3）**：项目详情内新增区块，可随时：
  - 在题材下拉框选择任一内置或自定义题材（显示「名 · 内置/自定义」、简介、角色 / 资产 / 场景 / 镜头数量、风格包与标签，未选题材时首项为占位「（尚未选择题材，请选择…）」）；
  - 选风格包（默认「沿用题材默认风格包」，首次选题 / 切换题材时自动采用该题材的风格包）并填写 / 修改梗概；
  - 选择生成方式：**replace（覆盖并重新生成分镜，默认）** 或 **fill（仅补全空剧集，保留已有分镜）**，点「**应用题材并生成分镜**」。空白项目直接补全；已有分镜且选择覆盖时先弹出确认框（说明将替换的场次 / 镜头数），取消不改任何数据；
  - 覆盖 / 切换题材只替换场景与镜头：项目标题、备注、已有梗概、已有角色与资产（含 id、拍板定稿状态、引用）全部保留，缺失的题材角色 / 资产按名补齐；可反复切换题材，不会清空项目；
  - 旁设「**＋ 自定义题材**」「**编辑 / 另存为自定义**」「**删除自定义题材**」：`GenreDialog` 可填名称 / 简介 / 标签 / 风格包 / 梗概，并可选「基于某内置或自定义题材复制骨架」或「不使用基础模板（从零生成通用分镜骨架，3 角色 / 3 资产 / 2 场 6 镜）」；内置题材点编辑会先确认「另存为自定义并编辑」，内置题材不能删除或覆盖，只能另存为自定义副本（默认名「原名（自定义）」，重名自动加序号）；删除自定义题材需确认，已引用它的项目保留原有分镜，可随时再切换别的题材。
- **随时编辑项目信息**：项目概览右上角「**编辑信息**」可随时修改标题、题材、梗概与备注（`PATCH /api/drama/projects/{id}`）；标题清空会回落「未命名漫剧」，空白项目的题材保持为空（不会被偷偷改成默认题材），已有题材的项目清空题材会回落默认题材 `urban-reversal`。题材变更不会自动覆盖现有分镜，可稍后点「重新生成分镜」或直接在上面「项目设定」区点「应用题材并生成分镜」。
- **随时管理剧集**：分镜看板的剧集下拉框（单集时也显示）旁提供「**＋ 新增一集**」「**编辑本集**」「**删除本集**」：
  - 新增一集：可选择场景 / 镜头来源——默认「复用题材模板（自动生成场景与镜头）」，或「复用上一集分镜（副本，镜头 id 全新）」，或「空剧集（稍后手动添加）」；新增后自动选中，可直接「继续制作」或单镜头重跑，不会成为空壳。
  - 编辑本集：修改集标题（留空回落「第 N 集」）与本集概要。
  - 删除本集：弹出确认框说明将移除的场次 / 镜头数；**单集时会明确提示至少保留 1 集且不执行删除**，多集删除后重新编号，当前集自动落到剩余第一集。
  - 切换剧集、刷新页面、继续制作之后都会保留当前选中的剧集。

### 3.2 命令行（CLI）

```powershell
# 项目列表（含进度）
local-ai-hub drama list

# 新建项目（--title 可留空，默认「未命名漫剧」；--episodes 可选，默认 1，缺省/0/负数均按 1 集；其余可选）
local-ai-hub drama create                                  # 先建后选：直接建空白项目（未命名漫剧 · 1 集 · 未选题材）
local-ai-hub drama create --title "逆袭人生" --genre urban-reversal --premise "落魄青年意外翻盘" --episodes 1 --style-pack cinematic-real

# 题材库与自定义题材（v0.11.3）
local-ai-hub drama genres                                  # 全部题材（26 个内置 + 自定义）；--kind builtin|custom 过滤
local-ai-hub drama genre-create --name "赛博修仙" --description "霓虹都市修仙" --tags 修仙,赛博 --premise "炼气期黑客被雷劈"
local-ai-hub drama genre-create --name "仙侠重生" --base-genre xuanhuan-cultivation   # 基于内置题材复制骨架
local-ai-hub drama genre-update <自定义题材id> --name "赛博修仙传" --style-pack scifi-ruin
local-ai-hub drama genre-save-as urban-reversal            # 内置不可改 → 另存为自定义副本（默认「都市逆袭（自定义）」）
local-ai-hub drama genre-delete <自定义题材id>             # 内置题材不可删除（报错退出码 2）

# 先建后选第二步：在项目里选题材 / 切换题材并生成分镜
local-ai-hub drama apply-genre <project_id> --genre rebirth-revenge --premise "重回被陷害的那一天" --mode fill
local-ai-hub drama apply-genre <project_id> --genre cyberpunk --style-pack scifi-ruin --mode replace

# 查看项目概览与各阶段进度
local-ai-hub drama show <project_id>

# 继续推进流水线（可限定阶段、强制重跑、幂等键）
local-ai-hub drama continue <project_id> --stages script,whitebox --force
local-ai-hub drama continue <project_id> --idempotency-key build-001

# 单个镜头执行
local-ai-hub drama shot <project_id> <shot_id> --stages keyframe,video

# 重跑失败镜头 / 成片清单预览 / 日志 / 任务
local-ai-hub drama rerun-failed <project_id>
local-ai-hub drama checklist <project_id>
local-ai-hub drama logs <project_id> --limit 50
local-ai-hub drama tasks --project <project_id>

# 模板查看与模板包导入导出
local-ai-hub drama templates --kind style_packs
local-ai-hub drama templates-export --output templates.json --kinds style_packs,workflow_packs
local-ai-hub drama templates-import templates.json --overwrite

# 项目包导出 / 导入
local-ai-hub drama export <project_id> --output project.json
local-ai-hub drama import project.json --overwrite

# 能力探测（哪些真实服务已接入、哪些仍是占位预览）
local-ai-hub drama capabilities
```

所有子命令支持 `--json` 输出机器可读结果；`--data-dir` 可放在子命令前或后。错误时打印 `错误: ...` 并以退出码 `2` 返回。

### 3.3 REST API（`/api/drama/*`）

服务启动后即可调用，鉴权与其他 `/api/*` 一致（如启用令牌需携带 `Authorization: Bearer <token>`）。

```powershell
# 元信息 / 能力
curl http://127.0.0.1:8765/api/drama/meta
curl http://127.0.0.1:8765/api/drama/capabilities

# 模板
curl http://127.0.0.1:8765/api/drama/templates?kind=style_packs
curl http://127.0.0.1:8765/api/drama/templates/style_packs/cinematic-real

# 新建项目（请求体可为 {} 或完全省略；不带题材/模板/梗概时创建空白项目：「未命名漫剧」、1 个空白剧集、genre=""、needs_genre=true）
curl -X POST http://127.0.0.1:8765/api/drama/projects -H "Content-Type: application/json" -d '{}'
curl -X POST http://127.0.0.1:8765/api/drama/projects `
  -H "Content-Type: application/json" `
  -d '{"title":"逆袭人生","genre":"urban-reversal","premise":"落魄青年意外翻盘","episodes":1,"style_pack":"cinematic-real"}'

# 题材库与自定义题材（v0.11.3）
curl http://127.0.0.1:8765/api/drama/genres
curl -X POST http://127.0.0.1:8765/api/drama/genres -H "Content-Type: application/json" -d '{"name":"赛博修仙","description":"霓虹都市修仙","tags":["修仙","赛博"],"premise":"炼气期黑客被雷劈"}'
curl -X POST http://127.0.0.1:8765/api/drama/genres -H "Content-Type: application/json" -d '{"name":"仙侠重生","base_genre":"xuanhuan-cultivation"}'
curl -X PATCH http://127.0.0.1:8765/api/drama/genres/<genre_id> -H "Content-Type: application/json" -d '{"name":"赛博修仙传","tags":["修仙","热血"]}'
curl http://127.0.0.1:8765/api/drama/genres/<genre_id>
curl -X POST http://127.0.0.1:8765/api/drama/genres/urban-reversal/save-as -H "Content-Type: application/json" -d '{"name":"我的都市逆袭"}'
curl -X DELETE http://127.0.0.1:8765/api/drama/genres/<自定义genre_id>   # 内置题材改/删返回 409；未知题材 404

# 先建后选第二步：项目详情内应用 / 切换题材并生成分镜（mode: replace 默认重新生成 | fill 仅补全空剧集）
curl -X POST http://127.0.0.1:8765/api/drama/projects/<project_id>/apply-genre -H "Content-Type: application/json" -d '{"genre":"rebirth-revenge","premise":"重回被陷害的那一天","mode":"fill"}'
curl -X POST http://127.0.0.1:8765/api/drama/projects/<project_id>/apply-genre -H "Content-Type: application/json" -d '{"genre":"cyberpunk","style_pack":"scifi-ruin","mode":"replace"}'

# 创建后随时改标题 / 题材 / 梗概 / 备注（premise 为 logline+synopsis 的别名；留空回落默认值）
curl -X PATCH http://127.0.0.1:8765/api/drama/projects/<project_id> -H "Content-Type: application/json" -d '{"title":"改名后的漫剧","genre":"suspense-reversal","premise":"新的核心梗概","notes":"制作备注"}'

# 剧集：新增（默认按题材模板生成场景/镜头；scenes_source=copy 复用上一集副本；empty 为空集）、重命名、删除
curl -X POST http://127.0.0.1:8765/api/drama/projects/<project_id>/episodes -H "Content-Type: application/json" -d '{"title":"复仇篇"}'
curl -X POST http://127.0.0.1:8765/api/drama/projects/<project_id>/episodes -H "Content-Type: application/json" -d '{"title":"副本集","scenes_source":"copy"}'
curl -X PATCH http://127.0.0.1:8765/api/drama/projects/<project_id>/episodes/<episode_id> -H "Content-Type: application/json" -d '{"title":"新集名","summary":"本集概要"}'
curl -X DELETE http://127.0.0.1:8765/api/drama/projects/<project_id>/episodes/<episode_id>   # 删最后一集会返回 409「至少保留 1 集」
curl -X POST http://127.0.0.1:8765/api/drama/projects/<project_id>/episodes/<episode_id>/scenes -H "Content-Type: application/json" -d '{"title":"新场"}'

# 查看 / 进度 / 清单 / 日志 / 任务
curl http://127.0.0.1:8765/api/drama/projects/<project_id>
curl http://127.0.0.1:8765/api/drama/projects/<project_id>/progress
curl http://127.0.0.1:8765/api/drama/projects/<project_id>/checklist
curl "http://127.0.0.1:8765/api/drama/projects/<project_id>/logs?limit=50"
curl http://127.0.0.1:8765/api/drama/projects/<project_id>/tasks

# 继续 / 单镜头 / 失败重跑
curl -X POST http://127.0.0.1:8765/api/drama/projects/<project_id>/continue -H "Content-Type: application/json" -d '{"stages":["script","whitebox"],"force":false}'
curl -X POST http://127.0.0.1:8765/api/drama/projects/<project_id>/shots/<shot_id>/run -H "Content-Type: application/json" -d '{"stages":["keyframe"]}'
curl -X POST http://127.0.0.1:8765/api/drama/projects/<project_id>/rerun-failed -H "Content-Type: application/json" -d '{}'

# 角色拍板 / 资产登记 / 提示词重生成 / 应用风格包
curl -X POST http://127.0.0.1:8765/api/drama/projects/<project_id>/characters/<character_id>/approve -H "Content-Type: application/json" -d '{"approved":true}'
curl -X POST http://127.0.0.1:8765/api/drama/projects/<project_id>/assets -H "Content-Type: application/json" -d '{"kind":"scene","name":"场景A"}'
curl -X POST http://127.0.0.1:8765/api/drama/projects/<project_id>/prompts/regenerate -H "Content-Type: application/json" -d '{"shot_id":"<shot_id>"}'
curl -X POST http://127.0.0.1:8765/api/drama/projects/<project_id>/style -H "Content-Type: application/json" -d '{"style_pack":"guofeng-ink"}'

# 项目 / 模板包导出导入
curl http://127.0.0.1:8765/api/drama/projects/<project_id>/export?include_artifacts=true
curl -X POST http://127.0.0.1:8765/api/drama/projects/import -H "Content-Type: application/json" -d '{"data":{...项目包...},"overwrite":false}'
curl -X POST http://127.0.0.1:8765/api/drama/templates/export -H "Content-Type: application/json" -d '{"kinds":["style_packs"]}'
curl -X POST http://127.0.0.1:8765/api/drama/templates/validate -H "Content-Type: application/json" -d '{"data":{...模板包...}}'
curl -X POST http://127.0.0.1:8765/api/drama/templates/import -H "Content-Type: application/json" -d '{"data":{...模板包...},"overwrite":false}'
```

### 3.4 MCP 工具

同一套服务通过 MCP 暴露给外部客户端（Claude Desktop / Cursor 等，配置见 [MCP.md](MCP.md)）。漫剧工具按只读 / 写操作分类，**写工具受 `features.mcp_write_access` 门控**：关闭写访问时，写工具调用返回 `isError: true` 并提示「写操作已被禁用」。

**只读工具（11 个）**：`get_drama_capabilities`、`list_drama_templates`、`list_drama_genres`、`get_drama_genre`、`list_drama_projects`、`get_drama_project`、`get_drama_checklist`、`list_drama_tasks`、`get_drama_task`、`export_drama_project`、`export_drama_template_pack`。

**写工具（15 个，受门控）**：`create_drama_project`（`{}` 直接建空白项目「先建后选」）、`import_drama_project`、`delete_drama_project`、`continue_drama_project`、`rerun_failed_drama_shots`、`run_drama_shot`、`update_drama_shot`、`approve_drama_character`、`import_drama_template_pack`、`regenerate_drama_prompts`、`apply_drama_genre`（`project_id*`、`genre*`、`premise`、`style_pack`、`mode: replace|fill`）、`create_drama_genre`（`name*`、`description`、`tags`、`style_pack`、`base_genre`、`premise`、`synopsis`、`opening_hook`）、`update_drama_genre`（`genre_id*` + 待改字段）、`delete_drama_genre`（`genre_id*`）、`save_drama_genre_as_custom`（`genre_id*`、`name`）。

> MCP / REST / CLI / 桌面端共用同一个 `DramaService` 与同一套 JSON 数据模型，入口之间数据一致。

## 4. 模板与模板包

### 4.1 模板类型

| 类型 kind | 内容 |
| --- | --- |
| `genres` | 题材预设，含角色 / 资产 / 分镜骨架。内置 **26 个**（v0.11.3 起；原 8 个：都市逆袭 `urban-reversal`、悬疑推理 `suspense-reversal`、古风权谋 `guofeng-intrigue`、校园青春 `campus-youth`、末世科幻 `scifi-awakening`、情感甜宠 `sweet-romance`、职场博弈 `workplace`、民俗怪谈 `folklore`；新增 18 个：重生复仇 `rebirth-revenge`、战神归来 `war-god-returns`、霸总甜宠 `ceo-sweet`、神医鉴宝 `miracle-doctor`、玄幻修仙 `xuanhuan-cultivation`、历史穿越 `history-transmigration`、规则怪谈 `rule-horror`、赛博朋克 `cyberpunk`、民国谍战 `republican-spy`、宫斗宅斗 `palace-intrigue`、萌宝日常 `cute-kids`、乡村致富 `rural-wealth`、电竞热血 `esports-passion`、武侠江湖 `wuxia-jianghu`、刑侦悬疑 `criminal-investigation`、末日囤货 `apocalypse-hoard`、年代烟火 `era-slice-of-life`、灵异直播 `paranormal-livestream`）；另有用户自定义题材（`usr-gen-*`，存于 `user_pack.json`） |
| `shot_templates` | 常用镜头模板（景别、运镜、构图、动作套路） |
| `style_packs` | 风格包：画幅、分辨率、语言、色调、正面 / 负面提示词 |
| `workflow_packs` | ComfyUI API 工作流模板包（图像 / 白模 / 视频 / 配音 / 超分），带占位符 |
| `action_templates` | 白模动作模板（动作名、运动描述、帧数、白模提示词） |
| `voice_presets` | 音色预设（提供者、音色 id、音色、语速） |
| `project_templates` | 可直接新建项目的完整模板 |

### 4.2 模板包导入导出

- **导出**：`POST /api/drama/templates/export`（body 可含 `kinds` / `ids`，均可选），或 CLI `drama templates-export`。
- **校验**：`POST /api/drama/templates/validate`，body 为模板包对象或 `{"data": 模板包}`；返回 `valid / kinds / errors`。
- **导入**：`POST /api/drama/templates/import`，body 为 `{"data": 模板包, "overwrite": bool}` 或直接模板包 + query `overwrite`；同名内置模板需 `overwrite=true` 才覆盖，已存在的用户模板默认跳过。**题材（`genres`）例外**：与内置题材同 id 的条目永远跳过（即使 `overwrite=true`，内置题材不可覆盖，只能另存为自定义）；自定义题材（`source=custom`）可随模板包导出到新机器导入，外部无 `source` 的题材条目导入后徽标为「导入」（`source=imported`）。
- 用户模板落在数据目录 `drama/templates/user_pack.json`，重复导入会累积合并；自定义题材 CRUD 也写入此文件的 `kinds.genres`。
- **自定义题材字段**（`POST /api/drama/genres` / `create_drama_genre`）：`name`（必填，1-40 字，不可与内置或自定义题材重名）、`description`、`tags`、`style_pack`（省略则沿用 `base_genre` 的风格包或默认 `cinematic-real`）、`premise` / `logline` / `synopsis`、`opening_hook`、可选 `base_genre`（复制该题材的角色 / 资产 / 场景 / 镜头骨架）；不传 `base_genre` 时由 `_generic_story` 生成 3 角色 / 3 资产 / 2 场 6 镜通用骨架（动作模板均为合法 id）。`PATCH` 可改 `name / description / tags / style_pack / premise / logline / synopsis / opening_hook`；`DELETE` 只删自定义题材，已引用它的项目保留原数据。

## 5. 扩展：自定义风格包 / 工作流 / TTS 与模型适配器

### 5.1 自定义风格包

在模板包 `kinds.style_packs` 中新增条目：`id`、`name`、`aspect_ratio`、`resolution`、`language`、`palette`、`positive`、`negative`。导入后在项目上 `POST /projects/{id}/style`（`style_pack`）或新建项目时指定，提示词会按风格包重新合成。

### 5.2 工作流模板包（ComfyUI）

`workflow_packs` 条目绑定一个 ComfyUI API 格式 JSON 工作流，可用占位符：`{{prompt}}` `{{negative_prompt}}` `{{width}}` `{{height}}` `{{seed}}` `{{image}}` `{{frames}}` `{{fps}}` `{{target_width}}` `{{target_height}}`。未绑定工作流的条目，真实提供者不可用，只能占位预览。

### 5.3 TTS 与模型适配器

- 通过 `POST /api/drama/adapters` 登记适配器：`kind`（`llm / image / whitebox / video / voice / upscale / compose`）、`name`、`config`；列表用 `GET /api/drama/adapters`。
- 项目 `settings.providers[kind]` 可指定 `mode`（`auto / placeholder`）与适配器名。
- 适配器协议：任意带 `execute(request: dict) -> dict` 的对象，返回 `{status, artifact, simulated, provider, note, data}`；失败抛异常即记为该阶段 / 镜头失败，可失败重跑。

## 6. 真实服务接入说明

子系统本身不内置模型权重；下列服务接入后，对应阶段才会产出真实结果，否则统一生成明确标注的占位预览。

- **ComfyUI（图像 / 白模 / 视频 / 超分）**：启动本机 ComfyUI，导入带工作流的模板包；图像走关键帧工作流，视频走图生视频工作流（如 MiniMax H3），超分默认 SeedVR2 7B(int8)。工作台「进入 ComfyUI」可直接打开本机实例。
- **MiniMax H3 实测推荐（2026-12-29）**：RTX 5060 Laptop 8GB 显存 + 32GB 内存下，优先 `minimax-h3-ref2va-nvfp4.safetensors`（11.95GB）+ turbo LoRA（1.82GB，`minimax_h3_ref2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors`，节点 `:1:branch`）+ `tela 0.6.1` `--vram-budget 8gb --spark on`；960×544 / 107 帧 / 4 步 / CFG 1.0 / `euler`，默认 seed 20261216，单镜约 67.4–83.8 秒，32GB 内存下 E/F 盘写盘 0.00GB、spill 0MB（页面文件保持开启）。8GB 显存 + 16GB 内存时每镜约 6GB spill，改为推荐更轻的 LTX-Video 2B 并明确提示；4GB / 6GB 显存不推荐 H3。旧 INT8 方案（19.53GB + LoRA）约 108.8–144.6 秒且每镜写盘 10–17GB，仅作为兼容备选，排序低于 NVFP4。
- **H3 出片与旧片保护**：`run_tela_render()` 保持默认 960×544 / 107 帧 / NVFP4 配方不降级，先在目标目录的独占临时目录渲染；只有 MP4 容器完整且 ffprobe（不可用时回退 ffmpeg 全解码）确认编码、分辨率、帧数与时长符合配方后才原子替换目标。失败、超时或内容校验不通过会保留旧成片并只清理本次临时目录；spill 目录优先尊重 `TELA_SPILL_DIR`，未设置时回退到可写的隔离目录，不依赖固定盘符。
- **LoRA 加速**：工作流解析支持 `LoraLoader` / `LoraLoaderModelOnly` 节点，模型目录也会记录本机已识别的加速 LoRA（如 Qwen-Image-Edit 2511 的 Lightning 4-step、MiniMax H3 的 turbo LoRA）。内置漫剧工作流包目前不会自动注入 LoRA 加速节点；要启用需使用已包含对应 LoRA 节点并设置好步数 / CFG 的 ComfyUI 工作流。
- **OpenAI 兼容端点**：在「设置 → 外部模型服务」登记 `/v1/chat/completions` 文本端点，或 `/audio/speech` TTS 端点；登记后能力探测标记为可用。
- **Ollama / llama.cpp 本地模型**：本机运行 Ollama 或 llama-server（OpenAI 兼容）后，文本剧本阶段可调用真实本地模型；未运行时回退内置题材模板。
- **ffmpeg（合成导出）**：安装 ffmpeg 且全部镜头已有真实视频后，合成阶段可自动拼接成片；否则仅生成成片清单预览。
- **离线 / 测试环境**：`LAH_DISABLE_NETWORK=1` 时不发起任何网络请求、不启动 / 杀死进程、不下载模型；能力探测全部报告为未配置。

## 7. 创作规范（所有入口一致）

- **白模预演（专业模式）**：`whitebox` 阶段先定构图、走位与运镜节奏，动作模板尽量带动作；确认节奏后再出关键帧。简单模式一键生成会省略该阶段（记为 `skipped`），不影响后续关键帧与成片流程。
- **心理活动优先**：短剧多写 `inner_monologue` 内心独白；台词克制自然，不悬浮、不说教。
- **角色拍板**：主角（`lead`）与有名 / 重复出场配角（`support`）、以及 `state_changes` 非空的角色，置为待拍板（`needs_approval`），需 `approve_character` 定稿后再进入出图；一次性背景角色（`extra`）自动定稿。
- **含蓄边界**：性与器官裸露含蓄处理；血迹可比照更直接地呈现，但避免特写猎奇、开放性伤口与尸体细节；负面词默认排除低俗猎奇。
- **提示词语义**：画面语义以中文为主；结构标签 / 工作流占位符按工作流规范书写。
- **超分默认策略**：`SeedVR2 7B(int8)`，960×540 → 1920×1080（项目 `settings.upscale`），每个镜头可用 `shot.upscale` 覆盖。
- **文字稿不逐项拍板**：模板 / 流水线直接产出可审的分镜、占位预览与成片清单；关键资产（主角、有名配角、状态变更）仍需人工确认。

## 8. 占位预览（simulated）与局限

- 未接入真实模型 / 服务时，流水线产物均为**占位预览**：阶段记录 `simulated: true`，提供者标注为 `placeholder`，并附中文说明。占位预览**不代表真实生成结果**，不可作为成片交付。
- 项目 `progress.preview_only` 为 `true` 表示当前仍包含占位预览；清单条目的 `preview_only` / `missing` 标明每个镜头还差哪些阶段。
- 局限：当前版本的剧本生成、角色三视图、关键帧、视频、配音、超分在无真实服务时只出结构与提示词；真实出图 / 出片依赖第 6 节所列服务接入。任务失败会记录在阶段 `error` 与任务 `error` 中，可用 `rerun-failed` 重跑。

## 9. 数据目录结构

运行时数据位于 `<data_dir>/drama/`（生命周期子系统数据目录下）：

```
drama/
├── projects/
│   └── <prj_id>/
│       ├── project.json        # 项目完整包（剧集/场次/镜头/角色/资产/流水线状态）
│       └── assets/             # 镜头产物（关键帧 / 视频 / 音频 / 白模 SVG 等）
├── tasks/                      # 流水线任务记录（状态、进度、阶段结果、错误）
├── logs/                       # 项目级运行日志（按项目分文件）
├── templates/
│   └── user_pack.json         # 用户导入的模板包 + 自定义题材（合并累积；内置题材不可被覆盖）
└── adapters.json              # 已登记的自定义适配器
```

项目包与模板包均为纯 JSON，可直接备份、迁移或在另一台机器导入；导入时 schema 不匹配会被拒绝，id 冲突按 `overwrite` 决定覆盖或另存新副本。
