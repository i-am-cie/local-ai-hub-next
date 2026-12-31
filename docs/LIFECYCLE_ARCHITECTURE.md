# 架构设计（历史版本）

> **历史参考文档**：本文描述 v0.1.0 时期的早期架构，其中 `app/`、`web/`、`run.py` 等路径已不存在于当前源码。当前架构请以 [`ARCHITECTURE.md`](ARCHITECTURE.md) 为准。

本文档描述 Local AI Hub v0.1.0 的整体架构、模块职责、关键数据流与扩展边界。

## 1. 设计目标

1. **本地优先**：默认只监听回环地址，不依赖云端账户；硬件探测、模型目录、部署、推理编排全部在本机完成。
2. **一站式生命周期**：把「检测硬件 → 推荐方案 → 下载 / 配置 / 安装 / 启动 / 验证 → 使用 → 启停 → 卸载」收敛为一条可观测的自动化管线。
3. **简单与强大并存**：默认简单模式只暴露最常用操作；高级能力通过独立开关按需启用，避免首次使用被参数淹没。
4. **可扩展**：模型目录、运行时适配器、扫描来源、工具 / MCP 能力、技能与前端页面均有清晰接入点。
5. **可测试**：核心能力以纯 Python 服务实现并抽象外部依赖（HTTP、子进程、硬件探测），可用 stub / fake 在无 GPU、无网络环境下完成回归测试。

## 2. 总体结构

```text
┌──────────────────────────────────────────────────────────────────────┐
│  原生桌面客户端（desktop/，PySide6 控件，进程内直连 AppContainer）    │
│  总览 · 模型广场 · 推荐方案 · 部署中心 · 模型库 · 工作台 · 智能管家   │
│  技能管理 · MCP 集成 · 设置        入口 desktop_app.py → LocalAIHub.exe│
└───────────────────────────────┬──────────────────────────────────────┘
                    │ 直接调用服务层（QThread）  │ MCP HTTP loopback / --mcp-stdio
                    ▼                            ▼
┌──────────────────────────────────────────────────────────────────────┐
│  AppContainer（app/container.py）——单例装配与会话级缓存              │
│                                                                      │
│  core/                     services/              deploy/            │
│  ├ HardwareDetector        ├ SettingsService      ├ DeploymentEngine │
│  ├ ModelCatalog            ├ SkillRegistrySvc     ├ CommandRunner    │
│  ├ Recommender             ├ DiscoveryService     ├ ProcessManager   │
│  ├ detect_toolchain        ├ WorkbenchService     └ adapters/        │
│  └ ModelStore (SQLite)     ├ ToolRegistry            ├ OllamaAdapter │
│                            ├ McpServer               ├ ComfyUIAdapter│
│                            └ AssistantService        └ PythonAdapter │
└───────┬──────────────────────────┬────────────────────────┬──────────┘
        │                          │                        │
   data/（SQLite、设置 JSON、  本机硬件 / 第三方目录    外部运行时服务
   日志、生成输出、环境、缓存）   Ollama / ComfyUI / HF    nvidia-smi 等
```

- **原生桌面**：`desktop/` 用 PySide6 控件实现 10 个页面，通过 `QThread` 直接调用 `AppContainer` 中的服务，不经 HTTP / 浏览器；PyInstaller 打为单文件 `LocalAIHub.exe`（不打包 `web/`）。详见 [`DESKTOP.md`](DESKTOP.md)。
- **旧版 Web / REST 层**：`app/main.py` 的 `create_app(container)` 与 `app/api/*`（core / deploy / discovery / workbench / mcp / assistant）保留用于开发调试和外部集成；并非桌面版的运行依赖。
- **应用工厂**：`create_app(container)` 支持注入自定义 `AppContainer`（测试中替换硬件探测与运行时适配器）。启动时若 `web/index.html` 存在，则把 `web/` 挂载到根路径（在 API 路由之后）。
- **依赖注入**：`app/api/deps.py` 从 `request.app.state.container` 取容器；路由层保持轻薄，只做参数解析、调用服务、返回 JSON。
- **路径与配置**：`app/config.py` 的 `AppPaths.resolve()` 统一管理项目根目录、数据目录、模型目录、工作流目录与 Web 根目录；`LAH_DATA_DIR` 环境变量或 `--data-dir` 可覆盖数据目录。`IS_FROZEN`（`sys.frozen`）下 `PROJECT_ROOT` 指向 PyInstaller 的 `_MEIPASS`，默认数据目录改为 `%LOCALAPPDATA%\LocalAIHub\data`。

## 3. 核心模块

### 3.1 硬件检测与工具链（`app/core/hardware.py`, `toolchain.py`）

- **CPU / 内存 / 磁盘**：优先使用 `psutil`，不可用时回退到平台命令（Windows PowerShell / `wmic`、Linux `/proc`）。
- **GPU**：调用 `nvidia-smi --query-gpu=...` 获取型号、总显存、空闲显存、驱动版本、CUDA 版本、温度、利用率等；无 NVIDIA GPU 时通过 PowerShell 查询其他显卡名称，标记为 CPU 模式。
- **分级（tier）**：根据显存容量、内存与 CUDA 可用性划分设备等级（如 `cpu-only`、`entry`、`mainstream`、`high-end` 等），并给出适配场景摘要。
- **快照缓存**：`HardwareDetector.detect(refresh=False)` 在 TTL 内复用快照；`refresh=true` 触发重新探测。
- **工具链探测**：检测 CUDA、Ollama、ComfyUI（多路径搜索，如 `~/ComfyUI\...`）、Python、Git、Node 等并给出 `toolchain_advice`；数据盘选择 `pick_data_disk` 综合可用空间与数据目录位置。
- **模型适配**：`Recommender.fit_map(hw, disk_free)` 为目录中每个模型计算 `fit`（`usable`、`fit` 等级 / 标签、评分、原因列表），同时考虑显存容量、空闲显存、内存、磁盘与运行时支持级别。

### 3.2 模型目录与推荐（`app/core/catalog.py`, `recommender.py`, `app/data/model_catalog.json`）

- 目录共 **47 个模型 / 4 大品类**：文本生成 32（官方 20 + 社区无审查 12）、图像生成/编辑 6、视频生成/处理 5、3D 生成/渲染 4；官方模型 35 + 社区无审查模型 12。
- 每个模型声明：`id`、`name`、`category`、`source_type`（`official` 官方模型 / `community` 社区无审查）、`runtime`（`ollama` / `comfyui` / `python`）、`params`、`quantization`、`size_gb`、显存 / 内存 / 磁盘需求、许可证、支持级别（稳定可用 / 实验性）、亮点、`deploy` 运行时配置与 `workbench` 默认参数；官方模型还带 `community_links`（35 个模型共 73 条已校验的魔搭 / AtomGit / OpenCSG 直达链接）；`ModelCatalog.models(source_type=...)` 与 `/api/catalog/models?source_type=` 可按来源过滤，默认选型仍优先官方模型。
- 2026-12-19 国内外社区联合校准：目录顶层增加 `research_checked_at`、`selection_summary`、`research_sources`（29 条）、`community_platforms`（11 个已校验社区 / 镜像入口）；口碑精选条目带 `community_pick: true` 与 `community_note`。选型顺序：8GB 显存 + 16GB 内存 → Qwen3.5 9B（备选 Gemma 4 E4B / Qwen3.5 4B / Qwen3 8B；新增 Qwen3.5 2B / 0.8B 超轻量档）；12GB → Gemma 4 12B；16GB → gpt-oss 20B；24GB → Qwen3.6 35B-A3B；32GB+ → Qwen4 35B-A3B。
- Hugging Face 权重下载支持 `deploy.hf_endpoint` 在 `https://huggingface.co` 与 `https://hf-mirror.com` 之间切换；ComfyUI 下载器与 Python 运行时 `snapshot_download` 均按「首选源 → 备用源」自动回退并复用断点。
- `Recommender.build_plan(hw, toolchain)` 按品类给出：
  - `primary`：最高分可用模型（评分、适配标签、理由）；
  - `alternatives`：其余可用候选；
  - `infeasible`：接近但暂不满足的模型及硬件差距；
  - 整体 `summary`、预计总下载 GB、预计分钟数（按下载速度假设估算）与 `warnings`（显存占用过高、数据盘不足、CUDA 未知等）。
- 方案持久化到 `data/last_plan.json`；模式切换或硬件刷新会使内存缓存失效并重新生成。

### 3.3 存储（`app/core/store.py`）

SQLite 数据库 `data/local_ai_hub.db`，核心表：

| 表 | 用途 |
| --- | --- |
| `models` | 统一模型库：`uid` 主键（平台部署 `managed:<model_id>`，扫描接入 `local:<kind>:<sha1前10位>`），包含 `source`（managed/discovered）、`name`、`category`、`runtime`、`runtime_model`、`status`、`endpoint`、`install_path`、`size_gb`、`meta_json` 等 |
| `deployments` | 部署任务：`id`（`dep-xxxxxxxx`）、`model_id`、`runtime`、`status`（queued / running / succeeded / failed / cancelled）、进度、当前阶段、`stages_json`、`options_json`、`error`、`log_path`、时间戳 |
| `generations` | 工作台生成记录：`id`、`model_uid`、`kind`（chat/image）、参数、结果、输出文件、耗时 |

`ModelStore` 提供模型 upsert / 查询 / 列表 / 过期清理与部署、生成记录 CRUD，连接按线程隔离（`check_same_thread=False` + 锁保护）。

### 3.4 设置与双模式（`app/services/settings_service.py`）

- 持久化于 `data/settings.json`，写入采用临时文件 + `replace` 原子替换。
- `mode`：`simple`（默认）或 `complex`。
- `features` 8 个独立开关；其中 4 个高级开关（`ADVANCED_FEATURES`）：`advanced_workbench`、`custom_generation_params`、`deployment_logs`、`custom_scan_roots`。简单模式下这些开关在 `effective_features` 中**强制为 False**，并在 `describe()["locked_features"]` 中列出；用户配置值仍保留，切到专业模式后恢复生效。
- 其他配置分组：`assistant`（model_uid、temperature、max_steps、timeout_seconds）、`scan`（extra_roots、probe_network、max_depth）、`deploy`（models_dir、port_start、allow_cpu_fallback）、`workbench`（save_outputs）。
- 校验失败抛 `SettingsError` → HTTP 400。

### 3.5 部署引擎（`app/deploy/`）

**七阶段流水线**（`STAGE_DEFS`）：

1. `preflight` 环境预检（磁盘余量、模型配置等）
2. `prepare_runtime` 准备运行时（检测 / 安装 Ollama、查找 ComfyUI 等）
3. `download` 下载模型（Ollama `pull`、HTTP 流式下载权重等）
4. `configure` 配置与扩展（目录、环境变量、自定义节点说明等）
5. `install_deps` 安装依赖（Python 虚拟环境 + pip 安装等）
6. `start_service` 启动服务（子进程 / 外部端点检查）
7. `verify` 服务验证（HTTP 探活 / 生成冒烟测试）

关键机制：

- **并发**：`ThreadPoolExecutor(max_workers=2)`，同一模型不允许重复提交（`DeploymentConflict` → 409）；已部署模型需 `options.force=true` 才允许重装。
- **磁盘预检**：`_disk_preflight_error` 按运行时实际存储盘校验——Python / ComfyUI 等运行时校验 `work_dir` 所在盘；Ollama 模型落入 Ollama 自有存储（`OLLAMA_MODELS` 环境变量优先，缺省回退 `~/.ollama/models`），预检同时校验该盘。存储路径为远程/UNC/URL 或无法可靠解析时，跳过该盘校验并在部署日志记录依据与局限，不据此误拦。
- **取消**：每个任务持有 `threading.Event`；`CommandRunner.run(..., on_chunk=..., cancel_event=...)` 使用独立读取线程 + 队列，即使子进程静默也能在 50ms 轮询粒度内响应取消，并通过 Windows `taskkill /PID <pid> /T /F`（POSIX 回退 `kill`）终止整棵进程树；取消后阶段保留已完成步骤，状态记为 `cancelled`。
- **日志**：按任务写 `data/logs/deploy-<id>.log`，`ctx.log` / `ctx.log_stream` 追加并截断流式输出；API 支持 `tail` 读取尾部。
- **进度**：每阶段更新 `progress` 与 `stages`（pending / running / succeeded / skipped / failed / cancelled）。
- **适配器接口**（`app/deploy/adapters/base.py::RuntimeAdapter`）：实现 7 个 `stage_*` 方法与 `start_model` / `stop_model` / `uninstall_model` / `refresh_status` / `logs`。内置：
  - `OllamaAdapter`：自动安装（Windows 优先 `winget install Ollama.Ollama`，失败回退下载 `OllamaSetup.exe` 静默安装；Linux 使用官方脚本）、启动 `ollama serve`、`ollama pull`、通过 `http://127.0.0.1:11434` 验证；
  - `ComfyUIAdapter`：定位本机 ComfyUI 根目录、校验 / 启动服务、按模型清单下载 checkpoint / 自定义节点、调用 ComfyUI HTTP API 验证；
  - `PythonRuntimeAdapter`：为 3D / Python 模型创建独立 venv（`data/environments/<model_id>`）、安装依赖、启动推理服务脚本并健康检查。
- **生命周期**：对 `managed:` 记录调用对应适配器的启动 / 停止 / 重启 / 卸载；对 `discovered:` 第三方模型，启动 = 检查其端点是否在线并更新状态，停止 = 仅更新记录状态（不结束用户自己的服务），卸载 = 仅移除接入记录，不删除原文件。
- **进程管理**（`ProcessManager`）：启动独立子进程、记录 PID、按 PID 终止进程树、回收日志。

### 3.6 本地第三方模型发现（`app/services/discovery.py`）

扫描来源：

| 来源 | 发现方式 | 生成 uid |
| --- | --- | --- |
| Ollama | 运行中服务 `GET /api/tags` + 本地 manifest 目录（`~/.ollama/models/manifests` 等） | `local:ollama:<sha1>` |
| ComfyUI | 在探测到的 ComfyUI 根目录下扫描 `models/checkpoints`、`models/diffusion_models`、`models/unet` 等目录的 `.safetensors/.ckpt/...` | `local:comfyui:<sha1>` |
| HuggingFace | 默认根目录（如 `~/hf_models`、`~/hf-cache`、`~/AItools/models`、`~/AItools/HY3D2`、`~/llm/models`、`~/models` 等，均不存在时跳过）+ 缓存目录 `models--*`、diffusers 目录、GGUF / 权重文件 | `local:hf:<sha1>` |
| GGUF / LM Studio | 用户目录与常见目录中的 GGUF 与 LM Studio 模型目录 | `local:<kind>:<sha1>` |

- 分类依据名称关键词：`classify_name` 按 3D / 视频 / 图像 / 文本提示词归类（未知归文本）。
- `extra_roots` 自定义目录仅在专业模式且 `custom_scan_roots` 开启时参与扫描；`scan.max_depth` 控制深度；`scan.probe_network` 控制是否探测本地服务端口（如 11434、8188）。
- 扫描结果写入统一模型库（`source="discovered"`）；重复扫描做 upsert，并清理已不存在的旧记录（stale removal）；摘要写入 `data/last_scan.json`。
- 扫描**不修改、不移动、不删除**任何原始模型文件。

### 3.7 统一工作台（`app/services/workbench.py`）

- `list_models()`：列出所有已接入模型并判定工作台类型（`chat` / `image` / `video` / `3d`）与是否 `supported`；不支持的模型给出明确原因（例如本地权重文件需要先由 Ollama / LM Studio 加载、`diffusion_models/unet` 模型需要专属工作流、3D 工作台规划中）。
- `run(model_uid, payload)` 按类型分发：
  - **文本对话**：调用 Ollama `POST /api/chat`（默认 `http://127.0.0.1:11434`，模型引用来自部署记录），返回文本、指标与生成记录；默认参数来自目录 `workbench` 字段。
  - **图像生成**：基于 `app/data/workflows/checkpoint_txt2img.json`（ComfyUI API 格式）填充占位符（`__CHECKPOINT__`、`__PROMPT__`、`__NEGATIVE__`、`__SEED__`、`__STEPS__`、`__CFG__`、`__WIDTH__`、`__HEIGHT__`），POST 到 ComfyUI `/prompt`，轮询 `/history`，下载输出图到 `data/outputs/workbench/`，返回图片列表、参数与记录。
  - **视频 / 3D**：当前返回不支持及原因说明（`WorkbenchError` → 400）。
- `history(limit, model_uid)` 读取生成记录；输出文件通过 `/api/workbench/outputs/{filename}` 安全读取（防目录穿越）。

### 3.8 工具注册表、MCP 与智能管家（`app/services/tools.py`, `mcp.py`, `assistant.py`）

- **ToolRegistry**：22 个工具的统一注册表，每个工具声明名称、描述、JSON Schema 参数、（可选）写操作标记与处理函数；执行时先校验未知参数、必填项与类型签名，错误统一包装为 `ToolError`。写操作（`deploy_model`、`cancel_deployment`、`start_model`、`stop_model`、`restart_model`、`uninstall_model`、`set_mode`、`set_settings`）在执行前检查 `allow_write`（来自 `mcp_write_access`）。
- **McpServer**：实现 JSON-RPC 2.0，方法包括 `initialize`、`ping`、`tools/list`、`tools/call`、`resources/list`、`resources/templates/list`、`prompts/list`，并忽略 `notifications/*`（HTTP 返回 202）。支持单条或批量请求；`tools/call` 返回 MCP 标准 `content: [{type: "text", text: ...}]` 与 `isError`。
- **stdio 入口**（`mcp_server.py`）：按行读取 stdin 的 JSON-RPC 消息写入 stdout，用于 Claude Desktop、Cursor 等客户端；环境变量 `LAH_DATA_DIR` 指定数据目录。
- **AssistantService（智能管家）**：选择指定或自动可用的 Ollama 文本模型，构造包含全部工具说明与规则的系统提示，要求模型在需要调用工具时只输出一行 `{"tool":"...","arguments":{...}}`。循环最多 `max_steps`（默认 4）步：解析 → `ToolRegistry.execute(..., allow_write=True)` → 将结果以「工具结果：」追加给模型 → 最终输出中文答复。返回 `reply`、`model_uid/name`、`steps`（每步工具名、参数、是否成功、结果预览）与耗时。
  - `nl_control` 关闭时抛 `AssistantDisabled` → 409。

### 3.9 技能注册体系（`app/services/skill_registry.py`, `skills/registry.json`）

- `skills/registry.json` 登记项目技能：标识、名称、版本、描述、入口、文档清单、能力清单、检索域 / 技术栈、数据集统计、完整性信息、来源、应用位置与标签。
- `SkillRegistryService` 提供：概览、详情（补全文件存在性 / 可用性）、完整性校验（校验 `integrity.file_count`、关键文件 sha256 前缀、文档存在性）、启用 / 停用（状态持久化到 `data/skill_state.json`，不修改仓库内 registry）、文档读取（限制在技能目录内，防穿越）、规范检索（子进程调用 `skills/ui-ux-pro-max/scripts/search.py`，cwd 设为脚本目录）。
- 当前 vendored 技能：**UI/UX Pro Max v2.15.0**（上游 commit `a998fdd65285`，MIT，129 文件）。该项目设计系统由它生成并已写入 `design-system/local-ai-hub/`、`web/css/tokens.css` 与 `docs/DESIGN_SYSTEM.md`。

### 3.10 原生桌面架构（`desktop/`, `desktop_app.py`）

- **入口 `desktop_app.py`**：解析 `--data-dir` / `--mcp-stdio` / `--version`；`--version` 直接打印；`--mcp-stdio` 不创建窗口，在窗口式 EXE 中通过 ctypes / msvcrt 重建 stdin/stdout 管道后复用 `McpServer` 行协议；GUI 模式创建 `QApplication`、设置 AppUserModelID、加载 `assets/app.ico` 与 `desktop/theme.py` 的暗色 QSS，未捕获异常写入 `<data_dir>/logs/desktop-crash.log`。
- **主窗口 `desktop/main_window.py`**：左侧 10 项导航 + 底部简单/专业模式快捷切换，顶栏标题/副标题/硬件级别 badge/模式 badge/刷新按钮，`QStackedWidget` 懒加载页面（首次访问创建并缓存），toast 浮层与 `confirm()` 模态确认框；`confirm_deploy(model_id)` 提交部署并跳转部署中心；关闭时停止内置 MCP HTTP 序列并 `container.close()`。
- **页面 `desktop/pages/*.py`**：dashboard（总览）、catalog（模型广场）、recommendations（推荐方案）、deploy（部署中心）、models（模型库）、workbench（工作台）、assistant（智能管家）、skills（技能管理）、mcp（MCP 集成）、settings（设置）。服务调用放在 `desktop/workers.py` 的 QThread 任务中，结果回到 UI 线程更新。
- **弹窗 `desktop/dialogs.py`**：`ModelDetailDialog`（模型详情 + 一键部署）、`DeploymentDetailDialog`（7 阶段流水线、阶段状态、实时日志受 `deployment_logs` 开关控制，每 1.2s 轮询）。
- **主题与控件 `desktop/theme.py`, `desktop/widgets.py`**：Dark OLED 调色板与 QSS（`#0F172A` 背景、`#1B2336` 卡片、`#22C55E` 强调、`#EF4444` 危险）；卡片、徽标、开关、进度条、阶段条与状态映射；`label(wrap=True)` 使用水平 `Ignored` 尺寸策略，防止长中文/路径撑宽滚动区。
- **内置 MCP HTTP `desktop/mcp_http.py`**：在后台线程启动仅回环的小型 HTTP 服务（`POST /api/mcp`、`/api/health`），复用 `route_mcp`，供外部客户端接入。
- **打包**：`LocalAIHub.spec` 收集 `app/data`、`skills`、`assets` 与 `desktop` / `uvicorn` 等隐藏导入，不打包 `web/`；`build_exe.ps1` 调用 PyInstaller 输出 `dist/LocalAIHub.exe`；`requirements-desktop.txt` 固定桌面运行与打包依赖。

### 3.11 旧版 Web 前端架构（`web/`）

- **零构建**：`index.html` 使用 `<script type="module" src="/js/app.js">`，无打包器、无框架；所有图标为内联 SVG。
- **Hash 路由**：`app.js` 维护 `ROUTES` 表与 `state`（meta、settings、overview、plan、activeCount），支持路由参数（如 `#/workbench?model=uid`）；每次路由切换清理定时器、关闭抽屉并重新渲染顶栏与视图。
- **状态与元数据**：`refreshMeta()` 并行拉取 `/api/meta` 与 `/api/settings`，同步刷新侧栏（含模式卡片与部署中徽标）与顶栏模式标签；`setMode()` 切换模式后使方案缓存失效。
- **视图模块**：`views_core.js`（总览、模型广场、推荐方案、部署中心、模型库）、`views_ext.js`（工作台、技能管理、智能管家、MCP 集成、设置）；公共交互在 `ui.js`（toast、模态、确认框、抽屉、复制、图标、格式化、徽标映射、防抖）与 `helpers.js`（特性开关、阶段格、模型卡片、详情抽屉、部署确认弹窗）。
- **轮询**：部署中心在存在进行中任务时每 1.2s 刷新列表；全局每 6s 查询活跃部署数以更新侧栏徽标；路由切换时统一清理定时器。
- **样式**：`web/css/tokens.css` 复制自设计系统；`app.css` 实现 App Shell、卡片、按钮、徽标、进度条、阶段格、抽屉、模态、toast、聊天、工作台、技能、MCP 与响应式布局（≤960px 侧栏转为顶部横向可滚动导航）、`prefers-reduced-motion`。

## 4. 数据目录布局

```text
data/                        # 可用 --data-dir / LAH_DATA_DIR 重定向；已 gitignore
                             # EXE 默认：%LOCALAPPDATA%\LocalAIHub\data；源码默认：<repo>/data
├─ local_ai_hub.db           # SQLite：models / deployments / generations
├─ settings.json             # 模式、功能开关、助手 / 扫描 / 部署 / 工作台配置
├─ skill_state.json          # 技能启停状态（覆盖 registry 中的 enabled）
├─ last_plan.json            # 最近一次生成的适配推荐方案
├─ last_scan.json            # 最近一次第三方模型扫描摘要
├─ discovery_cache.json      # 扫描缓存（如需要）
├─ logs/                     # deploy-<id>.log 部署日志、模型服务日志、desktop-crash.log（仅崩溃时）
├─ outputs/workbench/        # 工作台生成图片等输出
├─ work/                     # 下载临时目录与安装包缓存
└─ environments/             # Python 运行时模型的独立虚拟环境
```

## 5. 错误模型

| 异常 | HTTP | 触发场景 |
| --- | --- | --- |
| `KeyError` | 404 | 未知模型 id / uid / 部署 id / 技能 id 等资源不存在 |
| `DeploymentConflict` | 409 | 同模型部署中或已部署且未传 `force` |
| `DeployError` | 400 | 部署 / 启停 / 卸载操作参数或运行时错误 |
| `WorkbenchError` | 400 | 模型不支持当前工作台操作、参数错误、外部服务不可用 |
| `AssistantError` | 400 | 助手模型不可用或调用失败 |
| `AssistantDisabled` | 409 | `nl_control` 关闭时调用助手对话 |
| `SettingsError` | 400 | 非法设置补丁 / 模式值 |
| `SkillNotFound` / `SkillDisabled` / `SkillValidationError` / `SkillError` | 404 / 409 / 400 / 500 | 技能相关异常 |
| `CatalogError` | 500 | 模型目录 JSON 损坏 |

## 6. 扩展边界

- **模型**：直接向 `app/data/model_catalog.json` 追加条目（schema 自描述），无需改代码；推荐与适配自动生效。
- **运行时**：在 `app/deploy/adapters/` 新增 `RuntimeAdapter` 子类并在 `default_adapters()` 注册；目录条目的 `deploy.<runtime>` 提供配置。
- **扫描来源**：在 `DiscoveryService` 中新增扫描方法并在 `scan()` 注册为来源；或在 `DEFAULT_MODEL_ROOTS` / `extra_roots` 增加目录。
- **工具 / MCP**：在 `ToolRegistry._register_builtin()` 注册工具后自动出现在 `tools/list`、智能管家提示与 MCP 客户端中。
- **技能**：向 `skills/registry.json` 追加条目并把技能目录放入 `skills/<id>/`；必要时在 `SkillRegistryService` 增加检索域适配。
- **前端**：`views_core.js` / `views_ext.js` 导出新的视图函数，在 `app.js` 的 `ROUTES` 中登记即可获得侧栏导航、顶栏标题与路由。
- **工作流模板**：向 `app/data/workflows/` 添加 ComfyUI API 格式模板，在 `WorkbenchService` 中按模型 / 类型选择模板并填充占位符。

详见 [`EXTENDING.md`](EXTENDING.md)。