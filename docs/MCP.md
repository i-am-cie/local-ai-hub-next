# MCP 集成与智能管家

Local AI Hub 内置 **MCP（Model Context Protocol）** 服务端，用同一套工具定义同时服务两种入口：

- **桌面 EXE stdio（推荐）**：`LocalAIHub.exe --mcp-stdio`（无窗口，按行读写 JSON-RPC 2.0；桌面 GUI 内置的 MCP 页也可复制此配置）
- **HTTP**：`POST http://127.0.0.1:8765/api/mcp`（旧版 Web 服务）；桌面 GUI 运行时也会在回环地址启动同类 HTTP 端点
- **源码 stdio**：`python mcp_server.py`（开发调试用）

以及第三种「自然语言入口」：应用内的 **智能管家**（`/api/assistant/chat`），由本地部署的 Ollama 文本模型根据用户话语选择并调用同一套工具。

## 1. 协议能力

- JSON-RPC 2.0：`initialize`、`ping`、`tools/list`、`tools/call`、`resources/list`、`resources/templates/list`、`prompts/list`。
- 支持的协议版本：`2025-06-18`、`2025-03-26`（默认回退）、`2024-11-05`；`initialize` 会回显请求中的受支持版本。
- 通知消息（没有 `id`，如 `notifications/initialized`、`notifications/cancelled`）不返回 JSON-RPC 响应；HTTP 返回 202。
- 批量请求返回响应数组（若全部为通知则 202）；空批量返回 `-32600 Invalid Request`。
- `tools/call` 成功与工具执行失败都返回 JSON-RPC `result`，用 `isError` 区分；结果体为 `content: [{"type": "text", "text": "<JSON 字符串>"}]`。
- `serverInfo`: `{"name": "local-ai-hub", "version": "0.1.0"}`。

### 客户端配置（自动从 `/api/mcp/info` 或 `/api/mcp/config` 获取）

stdio（Claude Desktop / Cursor 等 `mcpServers` 配置）。桌面 EXE 版本（推荐）：

```json
{
  "mcpServers": {
    "local-ai-hub": {
      "command": "<项目目录>\\dist\\LocalAIHub.exe",
      "args": ["--mcp-stdio", "--data-dir", "<项目目录>\\data"]
    }
  }
}
```

源码版本（开发调试）：

```json
{
  "mcpServers": {
    "local-ai-hub": {
      "command": "<项目目录>\\.venv\\Scripts\\python.exe",
      "args": ["<项目目录>\\mcp_server.py"],
      "env": {"LAH_DATA_DIR": "<项目目录>\\data"}
    }
  }
}
```

> EXE 的 `--mcp-stdio` 不弹窗口；`--data-dir`（或 `LAH_DATA_DIR`）需指向与桌面 GUI 相同的数据目录，才能看到同一批部署与设置。省略时 EXE 默认使用 `%LOCALAPPDATA%\LocalAIHub\data`。

HTTP 客户端可直接向 `http://127.0.0.1:8765/api/mcp` POST JSON-RPC 消息：

```powershell
curl -X POST "http://127.0.0.1:8765/api/mcp" -H "Content-Type: application/json" -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl","version":"0.1"}}}'
```

> v0.25.0 起 HTTP 桥 `install_security(..., require_origin=False)`：不带 `Origin` / `Referer` 的非浏览器 MCP 客户端（curl、JSON-RPC 代理等）可 POST；浏览器请求只要带 `Origin` / `Referer` 仍必须与 Host 匹配，`Sec-Fetch-Site: cross-site` 仍拒绝，Host 白名单仍仅限回环地址。

外部 MCP 服务器（`/api/external-mcp/*`）：v0.25.0 起 7 条写 / 执行路由（discover / add / remove / probe / enabled / blocked / call）受 `mcp_write_access` 开关门控（关闭时 403），URL 目标拦截 link-local / unspecified / multicast / reserved / broadcast（含 IPv4-mapped 与 DNS 解析结果，允许回环与 RFC1918 以连接本机/局域网 MCP），stdio 条目校验 `args` / `env` / `cwd` / `command` 长度、控制字符与路径存在性。

## 2. 写权限门控

- 设置项 `features.mcp_write_access`（默认 `true`）控制所有写操作工具。
- 关闭后（例如在「MCP 集成」页点击「关闭写访问（只读模式）」或 PUT `/api/settings`），`deploy_model`、`cancel_deployment`、`start_model`、`stop_model`、`restart_model`、`enter_comfyui`、`uninstall_model`、`connect_coding_tool`、`set_mode`、`set_settings`、`deploy_onboarding_route`、`set_onboarding_preferences`、`verify_onboarding`、`recheck_onboarding_tools`、`complete_onboarding`、全部漫剧写工具（`create_drama_project`、`continue_drama_project`、`run_drama_shot`、`approve_drama_character` 等）、v0.12.0 在线更新写工具（`sync_catalog_now`、`update_online_settings`、`download_app_update`、`install_app_update`）以及全部外部 MCP 工具（`ext__*` 与 `call_external_mcp_tool` 等）的调用会在 `tools/call` 中返回 `isError: true` 及原因；只读工具与 `run_workbench` / `chat_with_model` 仍可用。
- 写访问开关是普通功能开关，在简单模式下也可独立切换。

## 3. 工具清单（93 个内置 + 动态外部工具）

> 内置 93 个（42 只读 + 51 写；其中 v0.10.0 AI 漫剧新增 9 只读 + 10 写，v0.11.3 漫剧题材库与 `apply_genre` 再新增 2 只读 + 5 写 → AI 漫剧工具共 26 个（11 只读 + 15 写）；v0.11.0 首启向导工具区扩至 16 个（7 只读 + 9 写）；v0.12.0 在线更新双源目录与软件本体更新新增 3 只读（`get_online_update_status`、`test_catalog_source`、`check_app_update`）+ 4 写（`sync_catalog_now`、`update_online_settings`、`download_app_update`、`install_app_update`））。此外，每台已启用并探测成功的外部 MCP 服务器会把自己的工具以 `ext__<服务器>__<工具>`（例如 `ext__blender__get_scene_info`、`ext__blender__execute_blender_code`）动态加入 `tools/list`；这些外部工具一律按写操作对待，受 `mcp_write_access` 门控。

### 只读 / 生成类（42 个）

| 工具名 | 说明 | 参数（`*` 必填） |
| --- | --- | --- |
| `get_hardware` | 检测 CPU / GPU / 显存 / 内存 / 磁盘与工具链状态 | `refresh: boolean`（`true` 重新实时检测） |
| `get_recommendations` | 按文本 / 图像 / 视频 / 3D 生成或读取适配方案 | `refresh: boolean` |
| `list_catalog_models` | 列出目录模型（数量由目录实时计算，当前为 47 个：官方 35 + 社区无审查 12）及适配评级，返回 `community_pick` / `community_note` 社区口碑字段与 `community_links` 国内社区直达链接 | `category: string`、`query: string`、`runtime: string`、`source_type: official/community`、`only_usable: boolean` |
| `list_installed_models` | 列出统一模型库（managed + discovered） | `category: string`、`source: string`、`status: string`、`refresh: boolean` |
| `get_model_status` | 查询某个已接入模型的详细状态与元数据 | `uid*: string` |
| `list_deployments` | 列出最近部署任务 | `limit: integer` |
| `get_deployment` | 查看单个部署任务与 7 阶段进度 | `deployment_id*: string` |
| `get_deployment_logs` | 读取部署日志尾部 | `deployment_id*: string`、`tail: integer` |
| `list_workbench_models` | 列出工作台模型与类型 / 默认参数 | 无 |
| `scan_local_models` | 扫描 Ollama / llama-server（OpenAI 兼容 `127.0.0.1:8081`）/ ComfyUI / HuggingFace / GGUF / LM Studio 并接入模型库 | 无 |
| `get_settings` | 读取当前设置（模式、开关、助手配置等） | 无 |
| `list_skills` | 列出项目技能及状态 | 无 |
| `get_comfyui_status` | 检测本机 ComfyUI 状态、访问地址与已保存漫剧工作流 | 无 |
| `run_workbench` | 在工作台调用模型（文本对话或图像生成） | `model_uid*: string`、`prompt*: string`、`negative_prompt: string`、`width/height/steps/seed: integer`、`cfg: number`、`temperature/max_tokens: number`、`system_prompt: string`（详见 `tools/list` schema） |
| `chat_with_model` | 用指定本地文本模型完成一次对话（Ollama 或 llama-server / LM Studio 等 OpenAI 兼容端点） | `model_uid*: string`、`prompt*: string`、`system_prompt: string`、`temperature: number`、`max_tokens: integer` |
| `get_coding_tools` | 检测本地文本模型服务与 DSH / Claude Code / Codex / OpenClaw / OpenCode 的安装、接入状态 | 无 |
| `get_onboarding_state` | 查看首次启动环境引导向导的进度（状态 / 路线 / 当前步骤 / 各组件选择） | 无 |
| `get_environment_report` | 本机 AI 环境体检报告：硬件摘要、工具链就绪状态、已安装模型与配套组件清单，以及每个模型「是干什么用的」中文说明（`role` / `description` / `usage`） | `refresh: boolean`（`true` 忽略 20 秒缓存重新扫描） |
| `list_onboarding_routes` | 列出环境引导可选路线（`drama` AI 漫剧全套 / `text-coding` / `media` / `light` / `custom`）及本机覆盖度；带 `route_id` 时同时返回该路线的组件挑选计划 | `route_id: string`、`refresh: boolean` |
| `get_onboarding_plan` | 读取当前推荐清单：用途（多选 7 项）、档位（5 档）、模型 / 工具 / 依赖 / 复用项 / 跳过项、兼容徽标（`supported` / `degraded` / `unsupported` / `local`）与替代方案、阻塞项与 `next_steps` | `refresh: boolean` |
| `list_external_mcp_servers` | 列出已登记的外部（上游）MCP 服务器（如 blender-mcp）的状态、端口（`http_bridge` 8765 / `blender_socket` 9876）、已探测到的工具清单与可发现的本机预设 | `include_tools: boolean`（默认 `true`） |
| `probe_external_mcp_server` | 探测外部 MCP 服务器：建立连接（`http` / `sse` / `stdio`；`auto` 按 HTTP 桥 → stdio 顺序尝试）、`initialize`、`tools/list` 并缓存工具列表；省略 `server_id` 时探测全部已启用服务器 | `server_id: string`（可选） |
| `list_model_endpoints` | 列出已登记的自定义模型服务端点（OpenAI 兼容 / Ollama）：名称、地址、协议、默认模型、启用状态与上次探测结果；不返回明文 API Key（仅 `api_key_set` + 后 4 位提示） | 无 |
| `probe_model_endpoint` | 探测指定模型端点：请求 `/models` 检查在线状态并刷新模型清单；停用端点不探测；只读网络检查，不修改配置 | `id*: string` |
| `get_drama_capabilities` | 查询 AI 漫剧七类能力（文本/图像/白模/视频/配音/超分/合成）的可用状态与提供者；未接入真实服务时为占位预览（simulated），不代表真实生成结果 | 无 |
| `list_drama_templates` | 列出漫剧模板（题材预设 / 分镜模板 / 风格包 / 工作流模板包 / 白模动作模板 / 音色预设 / 项目模板），可按类型过滤 | `kind: string` |
| `list_drama_genres` | 列出全部内置与自定义题材（含 `source=builtin/custom/imported` 徽标、角色/场景/镜头骨架规模、风格包与标签） | 无 |
| `get_drama_genre` | 查看单个题材（内置或自定义）的完整定义：简介、标签、风格包、角色/资产/场景/镜头骨架 | `genre_id*: string` |
| `list_drama_projects` | 列出全部漫剧项目摘要（标题、题材、镜头数、完成度、当前阶段、待拍板角色数） | 无 |
| `get_drama_project` | 查看单个漫剧项目详情：项目数据、分阶段进度与能力状态；完整项目包用 `export_drama_project` | `project_id*: string` |
| `get_drama_checklist` | 查看项目成片清单预览：逐集 / 逐镜头完成度、缺失阶段、占位预览标记与台词 / 心声行数 | `project_id*: string` |
| `list_drama_tasks` | 列出漫剧流水线任务（可按项目过滤），含状态、进度、阶段结果与错误信息 | `project_id: string`、`limit: integer` |
| `get_drama_task` | 查看单个任务详情，附带该任务日志记录 | `task_id*: string` |
| `export_drama_project` | 导出完整项目包 JSON（剧集/场次/镜头、角色、资产、流水线状态与产物记录）；仅导出不修改项目 | `project_id*: string`、`include_artifacts: boolean` |
| `export_drama_template_pack` | 导出模板包 JSON（可按类型与模板 id 过滤），用于备份或迁移 | `kinds: string[]`、`ids: string[]` |
| `get_online_update_status` | 查询模型目录在线更新状态（当前目录来源与类型 `builtin/supabase/github`、优先源 / 回退开关、GitHub 源配置、最近同步 `changes` 变更摘要、轮询运行状态、`online_error`）以及软件本体更新状态（当前版本、最近检查 / 下载结果） | 无 |
| `test_catalog_source` | 测试模型目录源连通性（`supabase` / `github` / `auto`），只拉取并校验、不写入本地目录；返回远端版本、模型数与耗时 | `source: "supabase" \| "github" \| "auto"` |
| `check_app_update` | 检查软件本体更新：同时查询 Supabase `app_release` 与 GitHub Releases（可指定 `source`），返回最新可用版本、来源、更新说明、发布时间、下载大小与 SHA-256 状态（本地版本高于远端不算可更新），结果写入 `app_update_state.json` | `source: "auto" \| "supabase" \| "github"` |

### 写操作类（51 个，受 `mcp_write_access` 门控）

| 工具名 | 说明 | 参数（`*` 必填） |
| --- | --- | --- |
| `deploy_model` | 一键部署指定模型（异步，7 阶段） | `model_id*: string`、`runtime: string`、`force: boolean` |
| `cancel_deployment` | 取消正在进行的部署 | `deployment_id*: string` |
| `start_model` | 启动已接入模型服务（第三方模型检查端点在线） | `uid*: string` |
| `stop_model` | 停止平台部署的服务 / 更新第三方记录状态 | `uid*: string` |
| `restart_model` | 重启模型服务 | `uid*: string` |
| `enter_comfyui` | 启动（如需要）并进入本机 ComfyUI 进行 AI 漫剧创作，返回访问地址 | 无 |
| `uninstall_model` | 卸载平台模型；第三方模型仅移除接入记录 | `uid*: string` |
| `set_mode` | 切换界面 / 功能模式 | `mode*: string`（`simple` / `complex`） |
| `set_settings` | 修改设置（features / assistant / scan / deploy 等） | `patch*: object` |
| `connect_coding_tool` | 把本机文本模型一键接入指定编程工具（`tool_id="all"` 接入全部已装工具），自动备份并生成启动脚本；Codex 使用 `wire_api="chat"` 兼容 llama-server，Claude Code 返回 `needs_proxy=true`（Anthropic Messages 协议，需翻译代理） | `tool_id*: string`（`dsh` / `claude_code` / `codex` / `openclaw` / `opencode` / `all`）、`model_alias: string` |
| `deploy_onboarding_route` | 按环境引导路线提交缺失组件的部署任务（本机已有的自动跳过，可用 `choices` 指定组件选项）；传 `component_id` 时仅处理该组件（单行重试，不重跑已成功项） | `route_id*: string`、`component_id?: string`、`choices: [{component, option_key}]` |
| `set_onboarding_preferences` | 保存首启向导的用途（多选，按知识库顺序去重）与可选模型档位；用途 / 档位变化会清空旧组件选择并取消过期部署（已成功项保留） | `purposes*: string[]`、`tier?: string`（`auto` / 空串 = 跟随推荐，或档位 id） |
| `verify_onboarding` | 后置验证当前计划中各组件是否已就绪（本机已有 / 模型已安装 / 部署成功）；返回 `verified`、逐项 `items` 与阻塞项 `blocking` | 无 |
| `recheck_onboarding_tools` | 重新检测工具链（刷新检测缓存并重算推荐计划）；返回新变为就绪的 `resolved`、仍缺失的 `still_missing`、全部 `tools` 与最新 `plan` | `tool_id?: string` |
| `complete_onboarding` | 完成引导；先做就绪校验，存在未就绪必选项时返回工具错误（可列出标题与原因）；`force=true` 跳过校验强制完成；返回 `state()` 与 `next_steps` | `route_id?: string`、`force?: boolean` |
| `discover_external_mcp_servers` | 自动发现本机已安装的外部 MCP 服务器（目前识别 `<工具目录>\mcp\blender-mcp`：HTTP 桥 `127.0.0.1:8765/mcp`，失败自动回退 stdio `python -m blender_mcp`），登记并探测可用工具 | `probe: boolean`（默认 `true`） |
| `add_external_mcp_server` | 登记一个外部 MCP 服务器：`transport` 可选 `http`（Streamable HTTP，如 `http://127.0.0.1:8765/mcp`）、`sse`（旧版 HTTP+SSE，如 `http://127.0.0.1:8765/sse`）、`stdio`（`command` + `args`，如 `python -m blender_mcp`）、`auto` | `name*: string`、`transport: string`、`url: string`、`command: string`、`args: string[]`、`env: object`、`cwd: string`、`probe: boolean` |
| `remove_external_mcp_server` | 移除登记的外部 MCP 服务器（只删除登记记录，不会卸载或停止该外部程序） | `server_id*: string` |
| `set_external_mcp_enabled` | 启用或停用已登记的外部 MCP 服务器（停用后其 `ext__` 工具不再出现在工具列表与智能管家提示词中） | `server_id*: string`、`enabled*: boolean` |
| `call_external_mcp_tool` | 调用某个外部 MCP 服务器上的工具（例如 blender 的 `get_scene_info` / `execute_blender_code` / `look`）；也可以直接调用已暴露的 `ext__<服务器>__<工具>` 名称 | `server_id*: string`、`tool*: string`、`arguments: object` |
| `add_model_endpoint` | 登记自定义模型服务端点（`openai` / `ollama`）。默认仅允许本机/局域网/私网地址，公网主机必须显式 `allow_remote=true`；API Key 只落盘不回显 | `name*: string`、`base_url*: string`、`protocol: string`、`api_key: string`、`model: string`、`allow_remote: boolean`、`timeout_seconds: integer`、`enabled: boolean` |
| `remove_model_endpoint` | 删除登记的端点（只删本地记录，不影响远端服务） | `id*: string` |
| `set_model_endpoint_enabled` | 启用或停用端点（停用后不参与探测与模型清单刷新） | `id*: string`、`enabled*: boolean` |
| `import_model_endpoint_preset` | 导入端点预设（对象或 JSON 字符串）；默认 `merge`，导入前自动备份，非法预设整体拒绝且不改原文件 | `preset*: object \| string`、`mode: "merge" \| "replace"`、`dry_run: boolean` |
| `create_drama_project` | 新建漫剧项目；payload 支持 `title`（可选，留空默认「未命名漫剧」）、`genre`、`template_id`、`premise`、`episodes`（可选，缺省/0/负数按 1 集）、`style_pack`、`settings` 等；什么都不传（`{}`）会按「先建后选」直接建空白项目（未选题材、1 个空白剧集），之后用 `apply_drama_genre` 选题材并生成分镜 | `project*: object` |
| `import_drama_project` | 从项目包 JSON 对象导入项目；id 已存在且 `overwrite=false` 时另存为新副本 | `data*: object`、`overwrite: boolean` |
| `delete_drama_project` | 删除指定漫剧项目（含镜头、角色、资产与任务记录），不可恢复 | `project_id*: string` |
| `continue_drama_project` | 从断点继续推进项目流水线（剧本/资产/白模/出图/视频/配音/超分/合成）；占位预览 simulated 不代表真实生成 | `project_id*: string`、`stages: string[]`、`force: boolean`、`idempotency_key: string` |
| `rerun_failed_drama_shots` | 重跑项目中失败状态的镜头阶段（可限定阶段）；占位预览 simulated 不代表真实生成 | `project_id*: string`、`stages: string[]`、`idempotency_key: string` |
| `run_drama_shot` | 对单个镜头执行流水线阶段（白模/关键帧/视频/配音/超分）；占位预览 simulated 不代表真实生成 | `project_id*: string`、`shot_id*: string`、`stages: string[]`、`force: boolean` |
| `update_drama_shot` | 更新镜头字段（标题、景别、运镜、动作、对白、内心独白、提示词、负面词、白模、超分覆盖、备注等） | `project_id*: string`、`shot_id*: string`、`shot*: object` |
| `approve_drama_character` | 拍板（定稿）或退回角色：`approved=true` 定稿，`false` 退回；主角与有名配角需拍板后再进入出图 | `project_id*: string`、`character_id*: string`、`approved: boolean` |
| `import_drama_template_pack` | 从模板包 JSON 对象导入题材/分镜/风格包/工作流/动作/音色等模板；同名内置模板需 `overwrite=true` 覆盖 | `data*: object`、`overwrite: boolean` |
| `regenerate_drama_prompts` | 按当前角色/资产/风格重新生成镜头关键帧、图生视频与负面词提示词（可限定单个镜头）；不调用真实模型 | `project_id*: string`、`shot_id: string` |
| `apply_drama_genre` | 为项目选题材/切换题材并生成分镜（适用于先建后选的空白项目）。`mode=replace`（默认，重新生成分镜；已有分镜被替换，标题/备注/已有角色与资产及其 id、定稿、引用均保留，缺失角色资产自动补齐）或 `fill`（仅补全空剧集，不动已有分镜）；可同时传 `premise` 与 `style_pack` | `project_id*: string`、`genre*: string`、`premise: string`、`style_pack: string`、`mode: replace/fill` |
| `create_drama_genre` | 新增自定义题材并持久化到用户数据目录；`base_genre` 可基于某个内置/自定义题材复制角色与分镜骨架，省略时自动生成通用可用的角色/资产/场景/镜头骨架（3 角色/3 资产/2 场 6 镜） | `name*: string`、`description: string`、`tags: string[]`、`style_pack: string`、`base_genre: string`、`premise: string`、`synopsis: string`、`opening_hook: string` |
| `update_drama_genre` | 编辑自定义题材（名称、简介、标签、风格包、梗概、开篇钩子）；内置题材不可修改（可 `save_drama_genre_as_custom` 另存后编辑） | `genre_id*: string`、`name/description/tags/style_pack/premise/logline/synopsis/opening_hook` |
| `delete_drama_genre` | 删除自定义题材（内置题材不可删除；已引用该题材的项目保留原数据，可随时在项目里切换题材） | `genre_id*: string` |
| `save_drama_genre_as_custom` | 把任意题材（内置或自定义）另存为一份可编辑的自定义题材（复制角色/资产/场景/镜头骨架）；`name` 省略时自动命名「原名（自定义）」 | `genre_id*: string`、`name: string` |
| `sync_catalog_now` | 立即同步模型目录：按优先源（`supabase` / `github`）拉取，失败时按配置回退另一源，离线回退内置目录；`force=true` 同版本也强制覆盖（仍禁止回滚到旧版本）；返回 `status / catalog_version / source_type / fallback_used / content_changed / changes / message` | `force: boolean`、`source: "auto" \| "supabase" \| "github"` |
| `update_online_settings` | 保存在线更新配置并立即热重配后台轮询线程：`priority`（`supabase` / `github`）、`fallback`、`poll_minutes`（0 关闭轮询，1–1440）、`auto_sync`、`github{enabled,repo,branch,path,raw_url,release_asset,timeout_seconds}`、`app_update{auto_check,use_supabase,use_github,repo,table,channel,timeout_seconds}` | 至少一个：`priority`、`fallback`、`poll_minutes`、`auto_sync`、`github`、`app_update` |
| `download_app_update` | 下载已检查到的软件更新包到 `<data-dir>/updates`（或 `output_dir`）：仅允许 `https://` 白名单主机；远端提供 SHA-256 时强制校验通过后才保存，失败删除 `.part` 临时文件且不影响当前版本；已存在且校验通过的包会直接复用 | `output_dir: string`（可选） |
| `install_app_update` | 安排安装已下载的更新包（仅 Windows 打包版 EXE）：**必须显式 `confirm=true`**；远端未提供 SHA-256 时还需 `allow_unverified=true`；只生成并调度退出后执行的 `apply_update.bat`（先备份当前 EXE，再替换并重启），不会静默覆盖正在运行的 EXE；非打包环境返回 `manual` 与替换指引 | `confirm*: boolean`、`allow_unverified: boolean`、`launch: boolean`（默认 `true`） |

> 工具的精确 JSON Schema 以 `tools/list` 或 `GET /api/mcp/info` 返回的 `inputSchema` / 参数列表为准。`scan_local_models` 是只读标记（不改写用户文件），但会更新平台内部模型库记录。

## 4. JSON-RPC 调用示例

### 列出工具

```json
{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}
```

### 查询硬件

```json
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"get_hardware","arguments":{"refresh":false}}}
```

响应（节选）：

```json
{"jsonrpc":"2.0","id":3,"result":{"content":[{"type":"text","text":"{\"hardware\": {...}, \"toolchain\": [...]}"}],"isError":false}}
```

### 部署模型并轮询

```json
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"deploy_model","arguments":{"model_id":"qwen3-0.6b"}}}
{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"get_deployment","arguments":{"deployment_id":"dep-457a861f"}}}
```

### 错误码

| code | 场景 |
| --- | --- |
| `-32600` | 非法 JSON-RPC 请求 / 空批量 |
| `-32601` | 未知方法 |
| `-32602` | 参数错误（缺少工具名、arguments 不是对象等） |
| `-32603` | 服务内部异常 |

工具级错误（未知工具、参数校验失败、写权限关闭、业务失败）不会变成 JSON-RPC error，而是 `result.isError = true`，`content[0].text` 为可读原因。

## 5. 智能管家（自然语言管控）

智能管家把同一套 `ToolRegistry` 交给本地文本模型使用，不依赖外部 API。

### 工作流程

1. 解析模型：优先使用设置中的 `assistant.model_uid`；未指定时优先选择运行中的文本模型（Ollama 或 llama-server / LM Studio 等 OpenAI 兼容端点），其次任意可用文本模型。无可用模型时 `/api/assistant/status` 的 `error` 给出部署建议。
2. 构造系统提示：列出全部工具及参数签名，并要求模型在需要行动时**只输出一行 JSON**：`{"tool":"工具名","arguments":{...}}`；信息足够后直接用中文回答。
3. ReAct 循环（最多 `assistant.max_steps` 步，默认 4）：
   - Ollama 运行时调用 `/api/chat`；llama.cpp / LM Studio 等 OpenAI 兼容运行时调用 `/v1/chat/completions`（温度 `assistant.temperature` 默认 0.1，超时 `assistant.timeout_seconds` 默认 120s）；
   - 若模型输出合法工具调用 JSON：执行 `ToolRegistry.execute(name, args, allow_write=True)`，把 `工具结果：<JSON>` 追加到消息中继续下一轮；
   - 若输出非 JSON 文本：作为最终答复返回。
4. 返回 `reply`、`model_uid`、`model_name`、`steps`（每步 `{type, tool, arguments, ok, result_preview}`）与 `elapsed_ms`。

### API

```powershell
curl "http://127.0.0.1:8765/api/assistant/status"
curl -X POST "http://127.0.0.1:8765/api/assistant/chat" -H "Content-Type: application/json" -d '{"messages":[{"role":"user","content":"检查我的硬件并给出部署建议"}]}'
```

- 请求体支持 `messages: [{"role": "user"|"assistant", "content": "..."}]` 多轮历史，或单个 `message` 字符串。
- `nl_control=false` 时 `/api/assistant/chat` 返回 **409**（`AssistantDisabled`）。
- 没有可用本地文本模型时返回 **400**，`detail` 提示先部署文本模型（如 Qwen3 0.6B / Qwen3 8B）。
- 助手执行的写操作同样遵循模型「只有用户明确要求时才执行写操作」的提示词约束；它使用 `allow_write=True`，不受 `mcp_write_access` 影响（由 `nl_control` 独立控制）。

### 前端使用

「智能管家」页面显示当前模型状态、可用工具数、快捷指令 chips（检查硬件并给建议、扫描本地模型、查看模型库、部署 qwen3-0.6b、切换到专业模式）与对话区；每次回复会展开工具调用步骤卡片（成功 / 失败与结果预览）。可在「设置 → 智能管家配置」指定 `model_uid`、温度、最大步数与超时。
## 6. 外部（上游）MCP 服务器：把 Blender 等外部应用的工具接进来（v0.8.0）

Local AI Hub 既可以把自身的工具**暴露**给外部 MCP 客户端，也可以反过来作为 MCP **客户端**登记上游 MCP 服务器，把它们的工具桥接进 `ToolRegistry`（于是 MCP 服务端、`--mcp-stdio`、智能管家、REST 与 CLI 都能调用）。当前内置本机预设 **blender-mcp**，完整链路为「本地文本模型 → 智能管家 → blender-mcp → Blender」。

### 传输与自动发现

- `http`：Streamable HTTP（POST JSON-RPC；解析 `Mcp-Session-Id` 与 `MCP-Protocol-Version` 响应头，`notifications/initialized` 返回 202，兼容 JSON 与 SSE 格式回复体，`tools/list` 自动翻页）。
- `sse`：旧版 HTTP+SSE（`GET` event-stream 等待 `endpoint` 事件后 `POST` 到该地址，用原始 socket 读取以便随时关闭）。
- `stdio`：子进程 JSON-RPC（`command` + `args` + `env` + `cwd`）。
- `auto`：按 HTTP 桥地址（`url` 及其 `/`、`/mcp` 变体）→ `stdio` 的顺序尝试；探测成功后记住实际可用的传输。
- 本机预设：目录 `<工具目录>\mcp\blender-mcp`（可用环境变量 `LAH_BLENDER_MCP_DIR` 覆盖），HTTP 桥 `http://127.0.0.1:8765/mcp` 优先，回退 `python -m blender_mcp`（`BLENDER_HOST=127.0.0.1`、`BLENDER_PORT=9876`）。`GET /api/external-mcp/ports` 可查看 8765（HTTP 桥）与 9876（Blender addon）是否在监听。

### 工具命名与权限

- 外部工具对外名称：`ext__<server_id>__<tool_name>`（如 `ext__blender__get_scene_info`、`ext__blender__execute_blender_code`）。也始终可以通过 `call_external_mcp_tool(server_id, tool, arguments)` 调用。
- 每台服务器可整体停用（其工具从 `tools/list` 与智能管家提示词中消失），也可按工具屏蔽（`/api/external-mcp/servers/{id}/blocked`）。
- **外部工具一律按写操作对待**：未开启 `mcp_write_access` 时，`ext__*` 与 `call_external_mcp_tool` 等调用会返回 `isError: true`（原因：「写操作已被禁用：外部 MCP 工具会操作 Blender 等外部应用，需要开启「MCP 写访问权限」（mcp_write_access）。」）。
- 智能管家系统提示词会列出外部工具数量与调用约定，并带规则「外部应用操作属写操作，调用 `ext__blender__*` 前若未探测先 `probe_external_mcp_server`」。

### REST API（`/api/external-mcp/*`）

| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/external-mcp`、`GET /api/external-mcp/status` | 总览：服务器列表 / 工具（含 `blocked` 标记）/ 计数 / 端口 |
| `GET /api/external-mcp/ports` | 8765 与 9876 监听状态 |
| `POST /api/external-mcp/discover` | 自动发现本机预设并登记（可带 `probe`） |
| `POST /api/external-mcp/servers` | 登记服务器（`name`、`transport`、`url`、`command`、`args`、`env`、`cwd`、`probe` 默认 `true`） |
| `DELETE /api/external-mcp/servers/{id}` | 移除登记 |
| `POST /api/external-mcp/servers/{id}/probe` | 连接探测并缓存工具列表 |
| `POST /api/external-mcp/servers/{id}/enabled` | 启用 / 停用（`{enabled}`） |
| `POST /api/external-mcp/servers/{id}/blocked` | 屏蔽 / 放行工具（`{tools: [...]}`） |
| `GET /api/external-mcp/tools` | 列出工具（可按 `server_id` 过滤） |
| `POST /api/external-mcp/call` | 测试调用：`{server_id, tool, arguments}` 或 `{qualified_name}`，成功返回 `{transport, elapsed_ms, content, structured_content, is_error}` |

`ExternalMcpError` 统一返回 HTTP 400 及可读 `detail`。

### CLI

```powershell
local-ai-hub external-mcp discover            # 自动发现 blender-mcp 并登记、探测
local-ai-hub external-mcp list                # 服务器、端口、工具
local-ai-hub external-mcp ports               # 8765 / 9876 是否监听
local-ai-hub external-mcp probe --server blender
local-ai-hub external-mcp tools --server blender
local-ai-hub external-mcp call --server blender --tool get_scene_info --arguments "{}"
local-ai-hub external-mcp add --name my --transport http --url http://127.0.0.1:9000/mcp
local-ai-hub external-mcp enable --server blender / disable --server blender
local-ai-hub external-mcp block --server blender --tools get_scene_info,look
local-ai-hub external-mcp remove --server blender
```

所有子命令支持 `--json` 输出机器可读结果。

### 桌面端

左栏「智能管控 → 外部工具」页（`desktop/pages/external_mcp.py`）：顶部为服务器 / 工具计数徽章与 8765、9876 端口徽章；「自动发现本机」一键登记 blender-mcp 预设并探测；表单可手动登记任意 `http / sse / stdio / auto` 服务器；每张卡片展示最近探测结果（`last_probe`）、工具清单及每个工具的「填入测试」「屏蔽 / 放行」按钮；底部测试调用区在本地校验参数 JSON 为对象后调用 `call_tool` 并显示耗时与返回文本。状态保存在 `<lifecycle 数据目录>/external_mcp.json`。
