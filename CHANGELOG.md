# Changelog

All notable changes to this project are documented here. The project follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/).

## [0.8.0] - 2026-12-20

### Added

- **外部（上游）MCP 服务器接入：把 Blender 等外部应用的工具接到智能管家、MCP 客户端与 CLI**：新增 `lifecycle/services/external_mcp.py`（仅标准库实现 `ExternalMcpService`），支持三种传输——**Streamable HTTP**（POST JSON-RPC，解析 `Mcp-Session-Id` / `MCP-Protocol-Version` 头、`notifications/initialized` 的 202 应答、SSE 格式回复体与分页 `tools/list`）、**旧版 HTTP+SSE**（`GET` event-stream + `endpoint` 事件 + `POST /messages`，原始 socket 读取，可随时关闭）、**stdio**（子进程 JSON-RPC）；`transport` 可选 `http` / `sse` / `stdio` / `auto`，`auto` 依次尝试 HTTP 桥地址及其 `url` / `/mcp` 变体，再回退 stdio。自动发现本机预设 **blender-mcp**（`D:\AItools\mcp\blender-mcp` 或环境变量 `LAH_BLENDER_MCP_DIR`：HTTP 桥 `http://127.0.0.1:8765/mcp` 优先，回退 `python -m blender_mcp` 并带 `BLENDER_HOST` / `BLENDER_PORT=9876`），并探测 8765 / 9876 端口是否在监听（`ports()`）。外部工具以 `ext__<服务器>__<工具>` 的限定名暴露给 `ToolRegistry`、MCP 服务端与智能管家（每台服务器可单独启用 / 停用、可按工具屏蔽），调用属性与参数 JSON 校验失败均给出可读原因。新增 7 个内置管理工具（内置工具总数 30 → **37**：21 只读 + 16 写）：只读 `list_external_mcp_servers`、`probe_external_mcp_server`；写（受 `mcp_write_access` 门控）`discover_external_mcp_servers`、`add_external_mcp_server`、`remove_external_mcp_server`、`set_external_mcp_enabled`、`call_external_mcp_tool`。外部工具在执行层一律按写操作对待，未开启 `mcp_write_access` 时返回明确拒绝原因。完整链路「本地文本模型 → 智能管家 → blender-mcp → Blender」已在本机真机验证（探测 12 个工具，`ext__blender__get_scene_info` 返回真实场景）。
- **外部 MCP 的 REST API、桌面页与 CLI**：新增 `lifecycle/api/routes_external_mcp.py`（`GET /api/external-mcp`、`/status`、`/ports`、`/tools`；`POST /discover`、`/servers`、`/servers/{id}/probe`、`/servers/{id}/enabled`、`/servers/{id}/blocked`、`/call`；`DELETE /servers/{id}`）`lifecycle/api/__init__.py` 的 `ALL_ROUTERS` 现共 9 个路由模块。桌面端新增第十八个页面「**外部工具**」（左栏「智能管控」组，`desktop/pages/external_mcp.py`）：服务器计数徽章、8765 / 9876 端口实时状态、本机预设候选一键「登记并探测」、手动登记表单（pill 切 `http/sse/stdio/auto`）、服务器卡片（探测 / 停用启用 / 移除，逐工具「填入测试」与「屏蔽 / 放行」）与测试调用区（参数 JSON 校验 + 输出面板）。CLI 新增 `local-ai-hub external-mcp [list|discover|ports|probe|tools|add|remove|enable|disable|block|call]`（`--server --tool --arguments --id --name --transport --url --command --arg --env --cwd --tools --no-probe --json`）。智能管家系统提示词新增外部工具说明与「外部应用操作属写操作，调用 `ext__blender__*` 前先探测」规则。
- **环境引导 REST API（`/api/onboarding/*`，16 个端点）**：新增 `lifecycle/api/routes_onboarding.py`——`GET state / status / summary / guide / report / routes / plan / deployments`，`POST start / step / route / choice / skip / complete / reset / deploy`；`plan` 支持 `route_id` 与 `refresh`，业务错误统一返回 HTTP 400 及中文 `detail`。桌面端、MCP 与 REST 三条入口共用同一 `OnboardingService` 状态文件。
- **环境引导路线纳入 Blender 与 blender-mcp 组件**：`onboarding_guide.json` 新增 `tool` 品类（「工具软件（Blender 等）」），`drama` 与 `custom` 路线末尾各加入两项可选组件 `blender`（检测 `D:\AItools\Blender\blender.exe` 与 PATH 中的 `blender`）与 `blender_mcp`（检测 `D:\AItools\mcp\blender-mcp` / `LAH_BLENDER_MCP_DIR`，开启网络探测时附带「HTTP 桥 127.0.0.1:8765 监听中 / Blender addon 9876 监听中」提示）。`OnboardingService` 支持 `tool_id` 组件：路线覆盖度、组件挑选计划（本机就绪时给出「复用本机 · <工具名>」选项，未安装时给出手动安装提示与说明，选择「跳过」会如实标注）与部署提交均正确处理工具组件；工具组件为可选项，不改变各路线的必选组件总数，也不参与部署任务提交。桌面组件卡片新增 `tool` 品类标签与色调。
- **扫描目录与品类口径统一（单一事实来源）**：新增 `model_dir_catalog.py`，集中维护 ComfyUI 子目录表（主目录 `checkpoints / diffusion_models / unet`，配套组件 `loras / vae / text_encoders / clip / clip_vision / controlnet / embeddings / style_models / model_patches / audio_encoders`，超分 `upscale_models / frame_interpolation`）、自动发现布局、品类关键词、`classify_path` / `classify_name` / `classify_comfy_folder` / `normalize_category` 与共享统计 `build_category_stats` / `asset_stats`。核心 `scanner.py`、`service.py` 与生命周期 `lifecycle/services/discovery.py` 全部改为从该模块派生并保留全部历史公开名（`COMFY_SUBDIRS`、`COMPONENT_DIRS`、`WEIGHT_EXT`、`AUTO_MODEL_SUBDIRS`、`classify_path`、`_folder_category`、`AUX_COMFY_SUBFOLDERS`、`DEFAULT_MODEL_ROOTS`、`classify_name`、`find_comfyui_roots`）；`default_model_roots` 不再硬编码作者机器盘符。两边扫描结果新增附加字段 `asset_stats`（`total` 与分品类计数），`by_category` 一律由同一函数重算，`service._inventory_from_scan` 不再信任缓存中的旧分类统计。同一合成文件树实测两边 `total = 16`、`by_category` 完全一致（`text 2 / image 3 / video 2 / audio 2 / upscale 2 / 3d 1 / component 4`）。

### Fixed

- **环境引导路线推荐不再被已装工具带偏**：路线覆盖度新增 `model_ready / model_total / model_percent`（只统计模型类组件），「空机器推荐 `text-coding`」与「按本机资产选最匹配路线」改为基于模型类覆盖度判定；仅装了 Blender 等工具但没有任何模型的机器不再被推荐为 `drama`。
- **部署引擎收尾竞态的确定性修复**：阶段间收到取消请求时把即将开始的阶段标记为 `cancelled`（此前会停留在 `pending`）；终态日志（部署成功 / 部署失败）改为先写日志再写入终态；结束前先从活动任务表移除任务，避免「看到终态后再取消」竞态。修复 `tests/lifecycle/test_deploy_engine.py` 中两个既有偶发抖动用例（`test_cancel_running_deployment`、`test_successful_deployment_registers_model_and_writes_logs`），并按 uid 取记录消除 `list_models()` 顺序依赖。

### Tests

- 新增 `tests/lifecycle/test_external_mcp.py`（14 个用例 + 1 个需 `LAH_TEST_REAL_BLENDER_MCP=1` 的真机用例：假 HTTP/SSE/stdio MCP 服务器、`auto` 回退、发现预设、管理工具、下游 MCP 暴露与只读拦截、智能管家调用链路、REST 与 CLI）、`tests/test_external_mcp_desktop.py`（2 个用例：登记 → 探测 → 填入测试 → 调用 → 非法 JSON → 屏蔽 / 放行 → 移除；本机候选登记）、`tests/test_scan_unification.py`（8 个用例：两套目录表一致、同一文件树两边 total 与分品类一致、默认根一致、旧字段向后兼容、品类归一化）、`tests/lifecycle/test_onboarding_api.py`（3 个用例覆盖 `/api/onboarding/*` 全部 16 个端点与错误路径）；`tests/lifecycle/test_onboarding.py` 增至 22 个用例（路线与计划包含 Blender / blender-mcp 组件、缺失时回退手动提示、仅装工具的空机器仍推荐 `text-coding`）；`tests/test_desktop.py` 导航断言更新为 18 个页面（含「外部工具」）。全量测试 512 passed, 1 skipped（真机 opt-in）；ruff `check src tests` 与 mypy 干净。
- 版本号升至 0.8.0（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt` 三处一致，`scripts/check_version.py` 校验通过），桌面 EXE 与快捷方式同步更新。

## [0.7.0] - 2026-12-20

### Added

- **首次启动「环境引导」向导（Onboarding）**：新增 `lifecycle/services/onboarding.py`（`OnboardingService`）与知识库 `lifecycle/data/onboarding_guide.json`（14 类资产角色的关键词表 + 中文用途说明、工具说明、5 条路线 `drama` AI 漫剧创作全套 / `text-coding` 文本与编程 / `media` 多媒体 / `light` 轻量入门 / `custom` 自定义）。向导共 6 步：硬件体检 → 本机检测（旧模型、LoRA/VAE/编码器等配套组件、工具链，并逐项解释「是干什么用的」）→ 选择路线（按本机覆盖度自动推荐）→ 挑选组件（本机已有的优先复用，缺的从目录推荐可一键部署的模型）→ 安装部署（提交 7 阶段后台任务并对冲突/异常逐项汇报）→ 完成接入（直达工作台 / 编程接入 / MCP / 模型库）。状态保存在 `<lifecycle 数据目录>/onboarding.json`，可随时从左侧「环境引导」恢复；全新数据目录首启自动进入（环境变量 `LAH_SKIP_ONBOARDING=1` 可跳过）。
- **桌面「环境引导」页**：新增 `desktop/pages/onboarding.py`（6 步视图 + 顶部步骤条 + 上一步/跳过/主按钮 + 设备部署轮询），并在 `main_window.py` 接入导航与首启自动进入。
- **深度扫描增强**：`discovery.py` 现在逐文件扫描 ComfyUI 的 LoRA / VAE / text_encoders / clip / clip_vision / controlnet / embeddings / style_models / model_patches（归类 `component` 配套组件）以及 upscale_models / frame_interpolation（归类 `upscale` 超分），支持 `.gguf` 权重；用 `name + path` 匹配用途，避免 `mmproj-*.gguf` 之类附属文件被误判为主模型。本机实测可发现约 40 项 / 165 GB 本地资产且无「待归类」条目。
- **模型用途说明进入常规页面**：新增共享函数 `describe_asset()`，模型库卡片展示「用途 · 角色：说明（何时使用）」；第三方扫描接入（discovered）的模型标注「由外部工具加载与管理，本平台只读登记」，不再显示点了也没用的「启动」按钮。
- **MCP 暴露环境引导（4 个新工具，共 30 个：19 只读 + 11 写）**：`get_onboarding_state`、`get_environment_report`、`list_onboarding_routes`、`deploy_onboarding_route`（写操作，受 `mcp_write_access` 门控）。
- **CLI 新增 `onboard` 子命令**：`local-ai-hub onboard [report|routes|plan|deploy|state|reset] [--route ROUTE] [--refresh] [--json]`，可在终端查看硬件 / 工具链 / 模型用途报告、可选路线、组件计划并部署缺失组件。
- **审计报告**：新增 `docs/local-assets-audit.md`（本机约 199.9 GB 模型权重的分类清单、作用说明与扫描漏收 / 重复副本清单）与 `docs/polish-audit.md`（P0/P1/P2 打磨点及证据行号）。

### Fixed

- **本地 GGUF 文本模型（llama-server）在应用内可用**：工作台对话、智能管家与 MCP `chat_with_model` 不再只认 Ollama——`llamacpp` / `llama.cpp` / `lmstudio` 等带 `endpoint` 的 OpenAI 兼容运行时改走 `POST {endpoint}/v1/chat/completions`（请求体 `messages / temperature / max_tokens`，解析 `choices[0].message.content` 与 `usage`），Ollama 分支保持不变；纯 GGUF 权重文件的提示文案补充 llama-server / LM Studio 路径。
- **本机扫描登记运行中的 llama-server**：`discovery.scan()` 新增 `_scan_llamacpp()`，探测 `coding_tools.server_url`（默认 `http://127.0.0.1:8081`）的 `/v1/models`，把在线模型登记为 `runtime="llamacpp"`、`endpoint`、`port`、`runtime_model`，状态 `running`，可直接在工作台对话或被编程工具接入。
- **编程接入协议修正**：Codex 的 provider 配置由 `wire_api = "responses"` 改为 `wire_api = "chat"`（llama.cpp 不实现 Responses API）；工具清单新增 `protocol` 与 `needs_proxy` 字段，Claude Code 明确标注「Anthropic Messages 协议，需搭配 Anthropic→OpenAI 翻译代理」，不再把它与 OpenAI 兼容链路混为一谈。
- **自定义扫描根包含整个 ComfyUI 目录时**，不再把 `models/diffusion_models` 等子目录误当成一条名为 `diffusion_models` 的模型记录；同时清理了 HuggingFace 缓存分支里重复的 `os.scandir` 死代码，并把 `list_catalog_models` 工具说明中的目录数量改为从目录实时计算（不再写死 47/35/12）。

### Tests

- 新增 `tests/lifecycle/test_onboarding.py`（17 个用例：向导数据一致性、状态持久化与生命周期、路线切换清理、检测注解、深度扫描、路线推荐、本地优先与目录回退计划、部署冲突/异常、MCP 工具暴露）、`tests/test_onboarding_desktop.py`（3 个离屏用例：6 步走查、跳过引导、首启自动进入与完成后回到总览）、`tests/test_cli_onboard.py`（2 个用例）；`test_workbench.py` / `test_mcp_assistant.py` / `test_discovery.py` / `test_coding_tools.py` 补充 OpenAI 兼容对话、llama-server 发现、Codex `wire_api=chat`、Claude `needs_proxy` 用例。全量测试 479 passed。
- 版本号升至 0.7.0，桌面 EXE 与快捷方式同步更新。

## [0.4.9] - 2026-12-19

### Fixed

- 修复退出时偶发 PyInstaller 单文件弹窗「Failed to remove temporary directory: `..._MEI...`」：技能搜索在冻结版中不再通过 `sys.executable` 二次启动 `LocalAIHub.exe --skill-search-run`（短生命周期子进程会额外解包一份 `_MEI` 目录，退出清理时其中的 `_psutil_windows.pyd` 若正被杀毒/索引短暂占用就会触发清理失败弹窗），改为在当前进程内用 `runpy` 执行内置搜索脚本，并保留超时保护与参数白名单校验。
- 版本号升至 0.4.9，桌面 EXE 与快捷方式同步更新。

## [0.4.8] - 2026-12-19

### Added

- 国内外 AI 社区实地调研并落地应用：模型目录扩至 **47 个模型**（官方 35 + 社区无审查 12；文本 32 / 图像 6 / 视频 5 / 3D 4），新增 Qwen3.5 2B 与 Qwen3.5 0.8B 超轻量档；`research_sources` 增至 29 条。
- 为全部 35 个官方模型补充 **73 条已校验的国内社区直达链接**（魔搭 ModelScope / AtomGit HF 镜像 / OpenCSG，字段 `community_links`）；模型广场支持按「魔搭」「AtomGit」「OpenCSG」等社区名搜索。
- 新增 `community_platforms` 社区资料目录（11 个入口：Hugging Face、GitHub、魔搭、魔乐社区、AtomGit、国家超算互联网 AI 社区、OpenCSG、OpenI、OpenBMB、模力方舟 MoArk、HF-Mirror），记录定位、优势、注意事项、选型建议与已校验精选链接；模型广场新增「社区资源」弹窗，模型详情新增「社区与镜像 · 国内直达」卡片。
- 部署设置新增 Hugging Face 下载源切换（官方 `huggingface.co` ↔ 国内镜像 `hf-mirror.com`，配置项 `deploy.hf_endpoint`）；ComfyUI 文件下载与 Python 运行时 `snapshot_download` 均支持主源失败后自动回退备用源，Ollama 模型继续走 Ollama 拉取。
- MCP `list_catalog_models`、`/api/catalog/models` 与推荐计划输出同步暴露 `community_links` / `community_platforms`；版本号升至 0.4.8，桌面 EXE 与快捷方式同步更新。

## [0.4.7] - 2026-12-19

### Added

- 四档位模式补齐一键部署：总览页每个档位卡片新增「一键部署」按钮；档位方案页新增「一键部署本档」批量按钮，并为可部署目录内的首选模型在卡片上新增「一键部署」按钮。
- `MainWindow.confirm_deploy_tier()` 汇总当前档位所有可部署首选模型，确认后一次性创建部署任务并跳转部署中心；本机专属或不在部署目录的品类自动跳过，已部署模型提示跳过避免覆盖。
- 版本号升至 0.4.7，桌面 EXE 与快捷方式同步更新。

## [0.4.6] - 2026-12-19

### Changed

- 桌面端移除各档位模式的「风险」展示：总览四档位卡片不再显示「风险 低/中/高」徽标，档位方案页顶部不再显示 `RISK` 字样，并移除「风险提示」卡片（磁盘预算与规划依据保留）。
- 版本号升至 0.4.6，桌面 EXE 与快捷方式同步更新。

## [0.4.5] - 2026-12-19

### Added

- 桌面「总览」页显存 / 内存仪表改为准实时刷新：新增轻量采样 `sample_live_metrics()`（单次 `nvidia-smi --query-gpu=index,name,memory.total,memory.free,memory.used,utilization.gpu,temperature.gpu` CSV 查询 + 系统内存读取），`HubService.live_hardware()` 以约 1 秒缓存提供实时空闲显存、显存占用率、空闲内存与 CPU 占用，并把结果回写到 45 秒全量硬件快照而不触发档位重算。
- `DashboardPage` 在页面可见时每 2 秒后台轮询并原地更新「显存」「内存」环形仪表，仪表下方显示「实时监测 · HH:MM:SS 更新」；离开页面自动停止轮询，后台任务带令牌防过期回调。进入页面和点击「刷新」会立即拉取一次最新遥测。
- 模型广场进入页面 / 手动刷新时强制重探一次生命周期硬件快照，适配评级中的显存与内存压力不再等 5 秒 TTL。

### Changed

- `HubService.dashboard(refresh=True)` 会把 `refresh` 透传给 `hardware()`，手动刷新立即绕过 45 秒硬件缓存重新探测；`dashboard()` 无参调用保持兼容。
- 版本号升至 0.4.5，README / USER_GUIDE / DESKTOP / ARCHITECTURE 文档与桌面 EXE 同步更新。

## [0.4.4] - 2026-12-19

### Added

- Lifecycle model catalog refreshed against December 2026 community benchmarks (Apidog, Locul, InsiderLLM, Pinggy, PromptQuorum, TechieHub, TechVerdict, WebCraft) and Ollama tag pages: catalog grows from 31 to 45 deployable models (official 33 + community 12; text 30, image 6, video 5, 3D 4).
- Eight 2026 community-pick official text models added via Ollama: Qwen3.5 9B, Qwen3.5 4B, Gemma 4 12B, Gemma 4 E4B, gpt-oss 20B, Qwen3.8 27B, Qwen3.6 35B-A3B, Qwen4 35B-A3B. Six refreshed community uncensored models added: Qwen3.5 9B / 4B abliterated, Gemma 4 E4B / 12B abliterated, Qwen3.8 27B abliterated, Qwen3.6 35B-A3B abliterated.
- Each community pick carries `community_pick: true` and a `community_note` explaining the benchmark evidence; catalog top level adds `research_checked_at`, `selection_summary`, and `research_sources`.
- Desktop「模型广场」adds a「只看社区口碑精选」filter, a research summary banner, and a「社区口碑 · 2026-12 调研」card in model details. MCP `list_catalog_models` and `/api/catalog/models` expose `community_pick`, `community_note`, `selection_summary`, `research_checked_at`, and `research_sources`.

### Changed

- Default recommendation order now matches community consensus by VRAM tier: 8GB VRAM + 16GB RAM → Qwen3.5 9B (alternatives: Gemma 4 E4B, Qwen3.5 4B, Qwen3 8B); 12GB → Gemma 4 12B; 16GB → gpt-oss 20B; 24GB → Qwen3.6 35B-A3B; 32GB+ → Qwen4 35B-A3B. Legacy Qwen3 8B copy is kept as a stable alternative instead of claiming the 8GB default.
- Catalog counts, MCP tool description, tests, README and docs updated (45 models / official 33 / community 12 / text 30). Version bumped to 0.4.4 and desktop EXE rebuilt.

## [0.4.3] - 2026-12-19

### Added

- Lifecycle model catalog (`src/local_ai_hub/lifecycle/data/model_catalog.json`) now distinguishes `source_type: official` vs `community` (with `uncensored: true`) and includes six community abliterated text models pulled through Ollama: Qwen3 4B / 8B / 14B, DeepSeek-R1 7B / 14B, and Qwen4 35B-A3B UD-IQ3_S.
- `ModelCatalog.models(source_type=...)`, `ModelCatalog.stats()["by_source"]`, `AppContainer.catalog_payload(source_type=...)`, `GET /api/catalog/models?source_type=`, and the MCP `list_catalog_models` tool all support filtering official vs community models.
- Desktop「模型广场」adds a 模型来源 filter (全部来源 / 官方模型 / 社区无审查), shows source badges and risk notices on model cards, model details, and the one-click deployment confirmation dialog.
- Default recommendation plans prefer official models as primary picks; community uncensored models remain selectable in the catalog and act as fallback primaries only when no official model fits.

### Changed

- Model catalog count rises from 25 to 31 (text 10 → 16); MCP/docs/tests updated accordingly. Version bumped to 0.4.3 and desktop EXE rebuilt.

## [0.3.7] - 2026-12-18

### Fixed

- Scan roots are classified by directory shape through `classify_root()` (`ollama`, `comfyui`, `generic`). A ComfyUI-shaped root now runs the generic walker as a fallback over all non-ComfyUI top-level directories, so an incidental `checkpoints/`, `diffusion_models/` or `unet/` child no longer hides unrelated models (such as `Qwen3.5-9B`) in the same root. Ollama roots also run the generic fallback while excluding `manifests/` and `blobs/`.
- `~` paths in `LAH_MODEL_ROOTS`, `local_overrides.json` (`model_roots` / `comfyui_dir`) and `COMFYUI_MODELS_DIR` are expanded with `expanduser()` before scanning; explicit roots keep or upgrade their semantic `ollama` / `comfyui` origin during deduplication.
- Ollama manifests that share one weight blob are no longer collapsed to a single tag: all tags produce items and dedupe keys Ollama entries by manifest-relative path, so every installed tag can match `local_match` (for example `qwen3.5:4b` and `qwen3.5:9b` both resolve).
- Export redaction uses a token-classifying path scanner instead of chained regexes: CJK prose containing slashes (`轻松 / 中等 / 吃力 / 榨干`, `图像/视频/3D`) is preserved verbatim, CJK-adjacent drive paths, comma/space/parenthesis paths and URLs/ratios are still handled, and user-home roots (`C:\Users\<name>`, `/Users/<name>`, `/home/<name>`) redact to `<用户目录>` so the Windows username no longer leaks through `model_disk_root` or diagnostic notes.
- Catalog regexes (`RELEASE_RE`, `WORKFLOW_ID_RE`, remote deploy field validators and hostname labels) anchor with `\Z`, rejecting trailing newlines. Remote `deploy.llama_cpp.args` now validates against an explicit whitelist (bounded integer flags, enum flags, loopback-only `--host`, `--port` 1–65535, string-list shape) while local catalogs remain permissive.
- `validate_supabase_url()` validates explicit ports: malformed values and trailing colons are rejected, remote hosts accept only the default HTTPS port 443 (or none), and localhost hosts accept any valid port; the hostname regex also rejects trailing newlines.

### Changed

- Documentation synchronized for 0.3.7 (README, ARCHITECTURE, DEVELOPMENT, USAGE, SUPABASE, SECURITY, FEEDBACK); no catalog data changes (catalog remains v11).

## [0.3.6] - 2026-12-18

### Fixed

- Remote `deploy.comfyui.note` is constrained to a single line without control characters (max 160 chars) when `trusted_sources=True`; `launch_for_model()` collapses all note text with `" ".join(str(note).split())` before embedding it in `#` comments, and remote `deploy.ollama.pull` is validated with `fullmatch` on the raw unstripped value. This closes a newline command-injection path through catalog notes.
- Ollama scanning is dispatched by directory shape (`manifests/` + `blobs/`) rather than `origin == "ollama"`. Explicit `model_roots` / `LAH_MODEL_ROOTS` entries pointing at an Ollama store are no longer swallowed by default-root deduplication, and dedupe preserves the semantic `ollama`/`comfyui` origin.
- Corrupt `scan_cache.json` is atomically renamed to `scan_cache.json.corrupt` and left empty instead of triggering a synchronous rebuild during `HubService.__init__`; only `auto_scan=True` starts the asynchronous rebuild, so `serve --no-scan` keeps startup non-blocking.
- Export redaction now normalizes slashes before matching, uses ASCII path boundaries (paths directly after CJK prose like `位于D:/...` are redacted), handles unquoted paths containing commas, spaces and ASCII parentheses, and strips known prefixes surrounded directly by CJK text without breaking URLs or ratios.
- Disk capacity probe failures are no longer treated as 0 GB: `hardware_metrics()` reports `disk_known`; `evaluate_model()`, requirement diagnostics and `planning_basis()` skip disk capacity restrictions when capacity is unknown (`disk_budget` also exposes `disk_known`), so uninstalled models are not falsely rejected as `insufficient`.
- `empty_note()` only suggests switching to a higher tier when that category actually has models tagged for a higher tier.
- Tier summary totals now use `local_size_gb` for installed primaries and apply `DISK_MODEL_FACTOR` (1.05) to estimated downloads, matching the planner's disk budget.
- `scripts/publish_catalog.py` rejects records over the client's 2 MB limit and explicitly upserts `enabled: true` so disabled remote rows are re-enabled on publish.
- Frontend startup-scan retry on HTTP 409 is bounded (5 attempts with backoff) instead of retrying forever.
- `ModelView` now declares `deploy`, `local_match`, description/score/threshold fields and typed `fit_by_tier` items in the OpenAPI schema.
- `tiers()` / `tier()` warm the environment probe before computing the cache token and recheck the token under the lock before publishing results, avoiding an extra full tier rebuild on first screen and preventing stale cache backfill.

### Changed

- Documentation synchronized for 0.3.6 (README, ARCHITECTURE, DEVELOPMENT, USAGE, SUPABASE, SECURITY, FEEDBACK); no catalog data changes (catalog remains v11).

## [0.3.5] - 2026-12-18

### Fixed

- Disk budget is now a post-download model (`tiers.py`): `download_size = 0` for installed models and `size * 1.05` for uninstalled ones, `disk_ok = disk_free - download_size >= 8`, and `disk_stream = min(disk_cap, size)` only when `disk_ok`. Installed models no longer degrade as free space shrinks (e.g. Qwen4-35B stays `extreme` at 18 GB free), while uninstalled models that cannot download with 8 GB headroom are rejected as `insufficient` before the `ideal/good/extreme` branches instead of being labeled `good`; disk reasons are reported separately from memory limits.
- Ollama scans now close the loop: `match_catalog()` registers `name` (`model:tag`) and manifest `relative` as virtual candidates (returning the blob path as raw), and the 5 Ollama catalog entries declare `downloadable: true` with `local_match` patterns. Installed Ollama tags skip `ollama pull` and run directly with a hint.
- Non-ASCII API tokens no longer crash protected routes: `create_app` rejects `LAH_API_TOKEN` / `--token` values outside visible ASCII (33–126) with a clear `ValueError`, and header comparison uses UTF-8 byte-level `secrets.compare_digest` so malformed non-ASCII headers return 401 instead of 500.
- Dotted directory names (`Qwen3.5-9B`, `Hunyuan3D-2.1`) are no longer mistaken for files: `{MODEL_DIR}` / `{MODEL_ROOT}` use a weight-extension allowlist plus `is_file()` fallback, fixing paths that do not exist yet.
- Downloaded `.ps1` launch scripts now include a UTF-8 BOM so Windows PowerShell 5.1 does not garble Chinese comments or CJK model paths (`.sh` scripts stay BOM-free).
- Remote catalog trust boundary hardened: remote (`trusted_sources=True`) snapshots validate `deploy.*` command fields against strict templates and allowed placeholders (Ollama pull tags, llama.cpp repo/file/filename/args/exe/script/mmproj, ComfyUI download, Python entry/repo/download); the console shows a remote-source warning and disables script download when a remote catalog is active. `supabase_schema.sql` explicitly revokes table privileges and grants only `SELECT`; client queries add `enabled=eq.true`; `publish_catalog.py` reuses the client `validate_supabase_url()`.
- `NaN`/`Infinity` are rejected in catalog, scan cache, remote cache, and `tiers.json` parsing/validation (`math.isfinite` plus `json.loads(parse_constant=...)`), preventing malformed JSON from causing response-serialization 500s.
- Background auto-scan: `HubService(auto_scan=True)` scans in a background thread without blocking startup (corrupt caches rebuild synchronously), `serve --scan` defaults to on with `--no-scan` to disable, the UI retries silently on 409 conflicts, and `saveRoots` no longer reports a refresh failure as a save failure.
- `{PYTHON}` and the environment panel share `resolve_python_exe()` (`LAH_PYTHON` > `local_overrides.python_exe` > `sys.executable`); a missing configured interpreter is reported as `missing`.

### Changed

- Catalog v11 (2026-12-18): Ollama entries `qwen3.5-4b`, `gemma4-e2b`, `gemma4-e4b`, `qwen3.5-9b`, `gemma4-12b` are `downloadable: true` with `local_match` tags; `is_local_only()` centralizes the downloadable/local-only rule (15 downloadable / 14 local-only remain).
- README tier table now distinguishes reference-machine local-only entries (`*`) and lists downloadable fallbacks for clean machines (RealESRGAN x4plus, TripoSR, faster-whisper, Ollama Qwen/Gemma), and documentation is synchronized for 0.3.5 / catalog v11 (README, ARCHITECTURE, USAGE, DEVELOPMENT, SUPABASE, SECURITY, FEEDBACK, CONTRIBUTING).

## [0.3.4] - 2026-12-18

### Fixed

- Non-UTF-8 `local_overrides.json` / `remote_catalog.json` / `settings.json` no longer crash startup: `UnicodeDecodeError` is caught alongside JSON/OS errors; strict saves still raise `LocalOverridesError` and preserve the original bytes, while remote cache reads log a warning and degrade to no cache.
- Download/launch guidance for uninstalled models: ComfyUI free-text `note` is never used as a destination path; SDXL 1.0 has structured `download` metadata (`sd_xl_base_1.0.safetensors` → `models/checkpoints`) and no longer points at the deleted placeholder `.json`; faster-whisper downloads include `config.json`, `tokenizer.json`, `vocabulary.txt`, and `preprocessor_config.json`; installed HF hub caches (`models--*`) resolve `{MODEL_DIR}` to the real `snapshots/<rev>` directory.
- Scanner keeps child models when a container directory has loose weights: plain directories aggregate only direct files and continue into subdirectories, while HF/diffusers/TTS caches keep whole-tree aggregation; HF cache items record `model_dir` (snapshot path).
- `timed_out` is no longer abused for root-limit truncation: scans expose `truncated_reason` (`deadline` / `root_limit` / `item_limit`), and deadline logging only fires for real timeouts.
- API/documentation drift: unknown tier keeps 404 (ARCHITECTURE corrected); `anon_key` + `clear_anon_key=true` now returns 422 instead of silently clearing; README tier table footnotes the 8GB easy-tier SDXL 5/6 result.
- Catalog v10 (2026-12-18): removed stale `badge: new` from gemma4-e2b/e4b, qwen-image-edit-2511-local and indextts-2.5-local; `_is_new` refuses `badge: new` when a valid release is older than the 6-month cutoff; aligned qwen4-35b-a3b `source_url` with its GGUF repo; rewrote extreme-tier warning as 8GB/16GB reference-machine tuning with both local and download launch parameters; llama.cpp supports explicit `filename` and no longer doubles `.gguf`.
- Frontend cache invalidation: `invalidateAfterCatalogChange()` clears `modelsLoaded`, `fullRecs`, `localLoaded` and stale local data on sync/reset; `scanLocal()` clears `fullRecs`; truncation reason is shown in scan UI.
- Dashboard/API field consistency: `dashboard.local_scan.installed_count` (and roots scan summary) uses `installed_count`; `/api/v1/local-models` keeps the `installed_models` list.
- CLI `--token` help now prefers `LAH_API_TOKEN` because command-line flags appear in process listings.

### Changed

- CI hardening: added per-ref `concurrency` with `cancel-in-progress`, `timeout-minutes: 30` on every job, and macOS smoke now runs on pull requests / `workflow_dispatch` only (hosted macOS runners were queuing past GitHub's 15-minute limit and cancelling push-to-main runs).
- Documentation synchronized for 0.3.4 / catalog v10 (README, ARCHITECTURE, USAGE, DEVELOPMENT, SUPABASE, SECURITY, FEEDBACK, CONTRIBUTING), including TestClient loopback `base_url` guidance.

## [0.3.3] - 2026-12-18

### Added

- IPv6-safe host allowlist middleware (`_HostAllowlistMiddleware`): parses `Host` with `urlsplit`, accepts `[::1]:8765` across Starlette versions (including 0.46), and rejects malformed/missing hosts with 400. Raised the tested FastAPI floor to `>=0.116` and added a CI minimum-dependency job (`fastapi 0.116.0 / starlette 0.46.2 / httpx 0.28.1 / pydantic 2.11.7`).
- Remote catalog rollback entry points: `DELETE /api/v1/catalog/remote`, `local-ai-hub catalog reset [--json]`, and the console「恢复内置目录」button; `sync_status()` now reports `catalog_source` (`builtin` / `remote`) and skips re-reading/validating an unchanged `remote_catalog.json` by mtime/size signature.
- OpenAPI token documentation: with `--token` / `LAH_API_TOKEN`, `/openapi.json` declares `BearerAuth` (`HTTPBearer`) and `ApiKeyHeader` (`X-API-Token`) security schemes and marks every protected `/api/*` operation (`/api/health` excluded), so Swagger/ReDoc Try-it-out and generated SDKs can authenticate.
- Official-index reproducible lock: `uv.lock` now resolves all 38 registry packages from `https://pypi.org/simple` (no third-party mirror binding); `scripts/check_locks.py` verifies official registry + `requirements-dev.lock` parity in CI and Release.

### Changed

- RAM low-memory warning now actually uses the documented 55% watermark (`RAM_LOW_WATERMARK = 0.55`; previously code still used 45% while docs said 55%); VRAM watermark extracted as `VRAM_LOW_WATERMARK`.
- Saving roots while a scan is running now reserves the scan slot before writing `local_overrides.json`: busy requests return HTTP 409 and leave the config untouched (`rescan:false` still saves without scanning).
- Corrupt or non-object `local_overrides.json` is reported via `config_error` on `/api/v1/settings/roots` and refuses writes with 422 instead of silently replacing user `local_match` rules; startup remains non-fatal.
- `ModelCatalog.replace()` always validates with `trusted_sources=True`; Supabase URL validation rejects backslashes, percent escapes, whitespace, invalid labels and leading/trailing/double dots.
- Docs/README/USAGE/SECURITY/FEEDBACK/CONTRIBUTING/DEVELOPMENT synchronized for version 0.3.3, remote catalog reset, IPv6 host parsing and official-index locks.

### Fixed

- IPv6 loopback Host headers no longer fail with 400 on Starlette 0.46 (regression test `test_ipv6_loopback_host_is_accepted` passes on both old and locked dependency versions).
- `PUT /api/v1/settings/roots` no longer returns 500 after persisting config when a scan is already active.
- `sync --status`/dashboard catalog source is explicit and remote snapshots can be rolled back without manually deleting files.
- Swagger UI / OpenAPI now expose authentication schemes when API tokens are enabled.

## [0.3.2] - 2026-12-17

### Added

- Catalog v9: optional `family` metadata on paired local/downloadable entries (`qwen4-35b-a3b`, `faster-whisper-medium`, `realesrgan-x4plus`, `trellis-2`); validation for `family` and 0–10 `quality_score` / `speed_score`; `ModelCatalog.stats()` exposes `families` and search includes `family`.
- Family-aware dedupe: `new_model_recommendations()` no longer recommends a downloadable model when a sibling of the same family is installed; `local_inventory()` dedupes installed entries by family and exposes `installed_families`; `ModelView` exposes `family` / `family_installed`. `_cutoff_month()` now uses a true inclusive 6-month window (Dec 2026 → Jul 2026).
- Cross-platform launch commands: `_launch_context()` injects `platform`; placeholders `{PYTHON}` / `{EXE}` / `{BAT}` replace hardcoded `python`, `llama-server.exe` and `.venv\Scripts\python`; POSIX contexts drop `.exe` and Windows-only PowerShell script hints; commands avoid `&&` (PowerShell 5.1 safe) and quote Python paths containing spaces. Command dialog can download a `.ps1` / `.sh` launch script. ComfyUI entries without installed weights now emit a download/source hint (`deploy.comfyui.download={repo,file,dest}` supported) in addition to the self-supplied workflow note.
- Budget hardening: `vram_cap = max(0, vram - 0.75)` (`VRAM_PLANNING_RESERVE_GB`); RAM reserve floor by OS (Windows 4 GB / macOS 3.5 GB / Linux 3 GB); `summary.disk_budget` sums planned downloads + largest pagefile requirement against target-disk free space and warns when the whole tier does not fit. `ModelFit` exposes `vram_reserved_gb` / `ram_reserved_gb`; `DashboardTierSummary` exposes `disk_budget`.
- API token safety: frontend reads the token only from the URL fragment `#token=` (never `?token=`) and strips it from the address bar; `SensitiveQueryFilter` masks token-like query parameters (`token=***`) on uvicorn access/error logs.
- Concurrency and durability: non-blocking scan/sync operation lock returns HTTP 409 on overlapping requests; `save_scan_cache` logs a warning on write failure; `atomic_write_text` fsyncs the POSIX directory after replace and retries Windows `PermissionError` briefly.
- Accessibility & guidance: dashboard gauges and tier pressure meters expose `role="progressbar"` / `aria-valuenow`; command dialog restores focus to its trigger on close; dashboard explicitly notes Apple Silicon unified-memory GPUs are planned in CPU mode and displays `accelerator.note`.
- CI/testing: `requirements-dev.lock` (exported from `uv.lock`) pins CI/release dependency versions; regression tests for family dedupe, 6-month cutoff, PowerShell 5.1/POSIX launch safety, disk budget, 55% low-memory warnings, 409 concurrency conflicts, log redaction, fsync/replace retry and log warning paths, clean-machine easy coverage, and profile buckets.

### Changed

- Profile labels now use `round(vram)`: `≤6GB 入门级 / 7–9GB 主流级 / 10–13GB 中高端级 / 14–23GB 高端级 / ≥24GB 旗舰级` (e.g. `6GB 入门级`, `8GB 主流级`, `12GB 中高端级`, `16GB 高端级`, `24GB 旗舰级`).
- Low free VRAM/RAM warnings trigger below 55% instead of 45%.
- Docs/README/USAGE/SECURITY/FEEDBACK/CONTRIBUTING synchronized (catalog v9, version 0.3.2, reserve budgets, `#token=`, no `\u300c` escapes, `requirements-dev.lock`); `uv.lock` local package version bumped to 0.3.2.

### Fixed

- Installed local bundles no longer trigger duplicate downloadable「新模型」recommendations for the same model family.
- Generated commands are pasteable in Windows PowerShell 5.1 and usable on macOS/Linux without hardcoded `.exe` / `.venv\Scripts\python`.
- API tokens no longer appear in query strings or access logs in plaintext.
- Whole-tier downloads + pagefile exceeding target disk space now surface a clear warning instead of only per-model checks.
- Hardware profile labels no longer mislabel 6GB cards as「6–8GB」or 12/16/20GB cards as「旗舰级」.
- Documentation drift (escaped `\u300c`/`\u300d`, stale catalog example versions, old profile labels, `pip install` wording) corrected.

## [0.3.1] - 2026-12-17

### Added

- Observability: package logging via `config.configure_logging()` / `LAH_LOG_LEVEL` (default INFO, called by CLI and API factory); startup auto-scan/auto-sync, hardware/environment probe degradation and timings, root updates, partial/full scans and catalog sync results/failures are logged; `sync_status()` / `/api/v1/catalog/status` expose `last_error`.
- Catalog freshness: snapshots older than `CATALOG_STALE_AFTER_DAYS = 180` are flagged (`age_days / stale / stale_after_days` on catalog stats, dashboard, and recommendations); stale catalogs ignore `badge: new` and use the current date for the 6-month `NEW` cutoff. Dashboard and recommendations UI show a stale-catalog notice.
- macOS / Apple Silicon probes: `sysctl machdep.cpu.brand_string` / `hw.model` / `hw.memsize` fallbacks and `system_profiler SPDisplaysDataType -json`; Apple Silicon GPUs are reported with `vendor="apple"`, `unified_memory=true`, `vram_total_gb=null` and a CPU-planning note. Linux DRM sysfs `mem_info_vram_total` now fills VRAM (`memory_source="drm_sysfs"`).
- Vendored asset provenance: Swagger UI 5.17.14 / ReDoc 2.1.5 license files, `static/vendor/VENDORED.md`, `scripts/vendor_manifest.json` and `scripts/check_vendor.py`; CI and Release validate hashes/licenses. Release now installs the built wheel into a fresh venv and verifies packaged data/static/vendor/py.typed files.
- `DashboardTierSummary` response model accurately describes the flat dashboard tier cards; `ModelFit` exposes `tier_size_cap_gb`; tier summaries/cards expose `pressure_label` / `pressure_basis`.
- Regression tests for malformed `settings.json`, spaced/quoted/CJK export redaction, low-memory hard-tier ordering, stale catalogs, macOS/Linux DRM probes, CLI configured-root output, vendor manifest integrity, defensive `ModelCatalog.data` copy, logging and `last_error`.

### Changed

- Tier size caps (`budgets.max_model_size_gb`) are tier-intent guardrails again and are no longer scaled by detected VRAM: easy/balanced stay lightweight on a 24 GB card while hard/extreme accept resident large models; over-cap reasons explicitly say「超出档位定位上限」.
- Candidate ordering outside the `extreme` tier ranks resident (`ideal`/`good`/`tight`) candidates above SSD-streaming `extreme` candidates; the curated `extreme` tier still promotes its streaming bundles. A 6 GB VRAM / 8 GB RAM machine's hard tier no longer picks a streaming-only model over available resident alternatives.
- Pressure percentages are labeled「档位固有压力」(`pressure_basis="tier_budget"`): derived from tier budgets, not a measured device load.
- API token transport is header-only (`Authorization: Bearer` / `X-API-Token`); the legacy `lah_api_token` cookie branch was removed to reduce CSRF surface (console keeps `sessionStorage` + one-time `?token=`).
- Malformed `settings.json` (top-level non-object, unreadable JSON, or non-dict `supabase` node such as `{"supabase": ["oops"]}`) now degrades to defaults with a warning; `raw_config` / `update_config` defensively coerce non-mapping nodes, and startup probes/sync/scan failures are logged instead of crashing.
- Export redaction is hardened with a path-key whitelist plus boundary-aware configured-root prefix replacement and a quote-aware path tokenizer: spaced, quoted and CJK paths no longer leak directory suffixes, while bare drive mounts (`C:\`) are never collected as prefixes and URLs/ratios stay intact.
- Profile label at 6–8 GB VRAM is now「6–8GB 独显级」instead of「8GB 级笔记本」.
- Catalog v8 metadata/changelog update (model entries unchanged); app version 0.3.1 (and `uv.lock` local version).

### Fixed

- `HubService()` no longer raises `AttributeError: 'list' object has no attribute 'get'` when `settings.json` contains `{"supabase": ["oops"]}`; `update_config` rewrites the malformed node as a mapping.
- Default `export` no longer leaks `My Models\qwen` suffixes for spaced paths or quoted launch paths with spaces/CJK.
- CLI `local-ai-hub scan` now lists actual configured roots (including `LAH_MODEL_ROOTS` / overrides) with origin and free space instead of falsely reporting「未配置」, and warns that `--roots` partial results overwrite the full scan cache.
- Dashboard API no longer pads flat tier summaries with empty `TierPlan` defaults (`tier: {}`, `summary: {}`, `categories: []`, `all_local_roster: []`); OpenAPI now references `DashboardTierSummary`.
- Frontend tiers page shows an error state when tier data fails to load; dashboard catalog card and recommendations show stale-catalog warnings.

## [0.3.0] - 2026-12-17

### Added

- Four-tier planner (easy / balanced / hard / extreme), hardware and toolchain probes, read-only local model scanner (ComfyUI, HuggingFace, llama.cpp, Ollama manifests, TTS/ASR/upscale/3D layouts) and matching against a 29-model catalog.
- FastAPI service plus zero-build dark web console (dashboard, tiers, model matrix, local scan, Supabase sync), CLI (`serve / doctor / scan / tiers / models / sync / export`) and self-hosted Swagger UI / ReDoc under `static/vendor/`.
- Supabase catalog sync with streaming 2 MB cap, rollback protection, diff summaries, trusted source-host validation, background auto-sync, `publish_catalog.py` publishing flow, RLS schema and catalog publisher checks.
- `GET/PUT /api/v1/settings/roots` and console form to configure model/tool directories, hot-reload `local_overrides.json`, optionally rescan (`rescan: false` saves only), and show env lock hints.
- Optional API token authentication (`serve --token` / `LAH_API_TOKEN`): all `/api/*` routes except `/api/health` accept `Authorization: Bearer`, `X-API-Token` or `lah_api_token` cookie; console accepts `?token=` once and stores it for the session.
- `export` with default redaction (`--raw` opt-in), redacting hostname, Windows/POSIX/UNC absolute paths and path/list fields (`llama_cpp_dir`, `comfyui_roots`, `tools_root`, `model_roots`, `disk_mount`, `mount`) to basenames without touching URLs.
- Model-page four-tier fit matrix, "copy all tier commands" action, editorial-score labeling, visible platform limitations, first-run root setup guidance, and API token support in the frontend.
- Parallel hardware and tool-version probes; per-request hardware/environment single-flight caches; explicit tier cache key; scan time budget (20 s), root cap (16) and 800-item cap with `timed_out` / `truncated` reporting.
- Strict catalog validation (including optional field types such as `tags`, `description`, `badge`, `requires_pagefile_gb`, `changelog`, `local_match`, `deploy`) plus mutation/fuzz regression tests and full-endpoint smoke coverage.
- Engineering/CI: single dependency source via `pyproject.toml` (`requirements*.txt` use `-e .`), PR version consistency check, branch coverage gate, macOS smoke job, pytest multi-project import mode and docs alignment.
- Catalog versions v2–v7: 29 models, downloadable audio/upscale/3D entries, first-party HTTPS `source_url` values, `downloadable`/`local_only` stats, clean-machine six-category coverage, and honest self-supplied ComfyUI workflow guidance.

### Changed

- Planning uses stable total RAM as baseline (available memory only drives low-memory warnings), caps SSD streaming to space remaining after model files + headroom, uses the model's actual disk, and reflects installed `local_size_gb` in tier planning.
- CUDA tier size caps scale with detected VRAM (`max(max_model_size_gb, vram_total * 0.9)`); reference-machine limits no longer block a 24 GB card from running a resident 12 GB model.
- Requirement thresholds use a 3% GiB/GB tolerance; removed the dead `budgets.ram_gb` field.
- Local-only catalog entries are enabled only when scanning matches them; they never become tier primaries or download counts on clean machines. ComfyUI entries no longer ship empty-node workflow JSON files and clearly state that users must supply their own workflow.
- `--allow-host` is documented as a Host-header guard, not access control; non-loopback binding prints a token warning; cross-site `Sec-Fetch-Site: cross-site` API requests (including expensive GET probes) are rejected with 403.
- Catalog cards evaluate the best fit across all tier tags; `/api/v1/models` exposes `fit_by_tier` once, supports optional `limit/offset`, and `/api/v1/local-models` omits full `items` unless `include_items=true`.
- Frontend: Supabase status refreshes after save; URL state syncs view/tier; inline-JS-free dynamic escaping; dynamic gauge maxima; no hardcoded years.
- Docs, SECURITY and CHANGELOG aligned with actual behavior; tests are fully offline and CI pins Action SHAs with Dependabot updates.

### Fixed

- Accept IPv6 loopback hosts (`http://[::1]:8765`) by adding bracketed IPv6 literals to the Starlette `TrustedHostMiddleware` allowlist.
- Reject malformed remote catalog optional fields (e.g. `tags: [1]`) before replacement instead of letting search endpoints crash with 500; publish script reuses `validate_catalog(..., trusted_sources=True)` so clients cannot reject a snapshot that publishing accepted.
- Redact arbitrary POSIX mount paths (`/ssd2/...`, `/usr/local/...`, custom mounts), UNC shares and engine/disk directory fields in default `export` output while leaving URLs and ratios untouched.
- Validate `scan_cache.json` with `schema_version` and structure checks so corrupt/outdated caches trigger rescan instead of 500s; scan Ollama manifests to blob sizes; include depth-4 directories; tolerate `custom_nodes.iterdir()` errors.
- Enforce Supabase URL allowlist in `resolve_config()` and `SupabaseCatalogClient.__init__` (not only HTTP settings), reject non-base paths/query/fragment, serialize `update_config`, and surface invalid environment config as `config_error`.
- Require existing directories and cap roots in `PUT /settings/roots`; reject empty/nonexistent/non-directory CLI `scan --roots`; validate `models --category`; validate unknown category/runtime/tier consistently as 422.
- Unify uninstalled download/launch target directories (`<MODEL_ROOT>/<model-id>`), inject launch context (`{COMFYUI_DIR}`, `{TOOLS_ROOT}`), fix faster-whisper placeholder, cross-platform ComfyUI launch and Linux `/` mount matching.
- Parse current `nvidia-smi -q` headers with CSV fallback; parse `CUDA UMD Version` and driver-family CUDA fallbacks; report post-sync catalog version; preserve scan cache on partial HTTP scans; write remote cache before mutating memory.
- Mirror ComfyUI workflow wording into launch output and validation cleanup; remove dead `emptyHints`, `reload_catalog`, `reset_paths_cache`, `workbench` field and unused helpers.
- CI/documentation fixes: `--import-mode=importlib`, Windows/macOS smoke, coverage branch gate, version consistency in PR CI, generated example artifact, and all v4–v7 catalog reference updates.

## [0.2.0] - 2026-12-17

### Added

- FastAPI service, dark zero-build web console, CLI, local model scanner and
  four-tier planner, Supabase catalog sync with rollback protection.