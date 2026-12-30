# 架构设计

Local AI Hub 是一个**本地优先的 Windows 原生桌面应用与本地 AI 模型管家**：主界面由 PySide6 绘制，进程内直连服务层，不依赖浏览器或远程服务；同时保留 CLI、HTTP API 与 MCP 入口，便于自动化与外部工具接入。

## 1. 设计目标

1. **本地优先**：硬件探测、模型扫描、目录匹配、部署、启动与诊断都在本机完成；核心功能离线可用。
2. **硬件适配**：识别显卡 / 显存 / 内存 / CPU / 磁盘，给出模型档位、量化方案与运行建议。
3. **统一生命周期**：把「发现已有模型 → 推荐 → 下载 / 部署 → 启停 → 工作台使用 → 卸载」收敛为可观测的流程。
4. **简单与专业双模式**：简单模式面向日常使用；专业模式提供完整参数、诊断、工作台与扩展管理。
5. **可验证与可恢复**：更新、目录、安装包与完整性校验使用 SHA-256 / Ed25519 签名；失败可回滚，测试可离线运行。

## 2. 总体结构

```text
desktop_app.py / desktop/            PySide6 原生桌面界面
        │  (QThread 后台任务，进程内调用)
        ▼
lifecycle/container.py  AppContainer  ──►  HubService / 各领域服务
        │
        ├─ lifecycle/core/           硬件探测、模型目录、推荐与存储
        ├─ lifecycle/services/       部署、扫描、发现、工作台、Agent、社区、备份、诊断等
        ├─ lifecycle/deploy/         部署引擎、适配器、任务所有权与进程管理
        ├─ drama/                    AI 漫剧：项目、分镜、流水线、模板与适配器
        ├─ feedback/                 问题反馈与建议中心（本机 SQLite + 可选自托管 Supabase）
        ├─ security/                 完整性、Ed25519、授权与运行时安全
        └─ native_core.py + native/lah_native.cpp   C++17 原生加速（纯 Python 自动回退）

cli.py / api.py / mcp_server.py      可选 CLI、HTTP API 与 MCP 入口
```

### 2.1 桌面端

- 入口：`src/local_ai_hub/desktop_app.py`（安装后为 `LocalAIHub.exe`）。
- 窗口与导航：`desktop/main_window.py`、`desktop/pages/`（总览、交给 AI、AI 漫剧、模型管理、画图工作台、Open WebUI 兼容前端、AI 3D 建模、编程接入、社区动态、反馈中心、云服务、设置等）。简单模式不暴露 Open WebUI / AI 3D / ComfyUI / Blender / MCP 等专业页面。
- 主题与动效：`desktop/theme.py`、`desktop/motion.py`；默认浅色暖色主题，支持深色主题与动效开关。
- 所有页面持有同一个 `AppContainer`（`lifecycle/container.py`），通过服务层完成读写，不经过 HTTP 层。

### 2.2 服务层与生命周期

- `lifecycle/core/`：硬件探测（`hardware.py`）、GPU 资料库匹配（`gpu_catalog.py`）、模型目录加载与校验（`catalog.py`）、推荐（`recommender.py` / `personalized.py`）和持久化存储。
- `lifecycle/deploy/`：部署引擎、运行时适配器、任务所有权与后台进程管理；模型下载、部署、启停与卸载由任务队列驱动，支持状态查询、取消与失败回滚。
- `lifecycle/services/`：`settings_service`、`discovery`、`workbench`、`assistant`、`agent_mode`、`agent_engines`、`coding_tools`、`skill_registry`、`community`、`backup`、`diagnostics`、`endpoints`、`onboarding`、`works`、`open_webui`、`ai_3d` 等业务服务。
- 生命周期数据以本机文件与单个 SQLite 文件保存；模型目录、配置与缓存为 JSON 文件，默认位于用户数据目录。

### 2.3 数据目录

数据目录解析优先级：`--data-dir` > 环境变量 `LAH_DATA_DIR` > 安装器写入的注册表 DataDir（仅安装版）> 默认目录。

- 安装版默认：`%LOCALAPPDATA%\LocalAIHub\data`
- 源码运行默认：`~/.local-ai-hub`

数据目录中保存设置、模型登记、部署记录、漫剧项目、日志、反馈本机数据库与更新缓存。模型权重可以位于数据目录之外，由扫描配置和部署目录管理。

## 3. 模型目录与推荐

内置目录 `src/local_ai_hub/data/model_catalog.json` 是可在线更新的数据快照，当前版本与字段结构示例：

```json
{
  "schema_version": 1,
  "name": "Local AI Hub 2026-12 精选目录",
  "version": 12,
  "updated_at": "2026-12-29"
}
```

- 推荐引擎读取硬件快照、目录、已安装模型与配置，计算每个模型在各场景下的适配结果（可直接跑 / 需降级 / 不建议 / CPU 兜底）和资源预算。
- 目录支持通过 Supabase / GitHub 在线同步，远端数据需通过结构校验与签名可信快照校验；客户端始终保留内置目录作为回退。
- `quality_score` / `speed_score` 为编辑主观打分，并非厂商实测。

## 4. AI 漫剧与工作台

- `drama/` 提供项目、剧集、场次、镜头、角色与资产、模板、八阶段流水线（剧本 → 资产 → 白模预演 → 关键帧 → 视频 → 配音 → 超分 → 合成）和 ComfyUI / 文本 / TTS / 超分适配器。
- 未接入真实服务时，阶段结果会明确标记为占位预览（`simulated: true`），不会伪装成真实生成结果。
- 工作台、AI 漫剧、MCP 工具与 CLI 共享同一服务层；外部工具调用受 `mcp_write_access` 等写访问开关约束。详见 [`DRAMA.md`](DRAMA.md)。
- 独立通用聊天页面已移除；`WorkbenchService` 的底层文本会话/流式推理与 HTTP 路由继续保留，供 AI 漫剧、交给 AI、模型测试、AI 3D 建模与 Open WebUI 兼容桥接复用。工作台桌面端只保留画图流程与历史图像记录。

## 4.1 模式分层与新增专业能力

- **简单模式**：仅保留首次引导、模型部署、简化画图、AI 漫剧、交给 AI 等核心流程；不注册/不展示 Open WebUI、AI 3D 建模、ComfyUI、Blender、MCP 等复杂界面。
- **专业模式**：承接完整参数、ComfyUI、MCP/端点、Open WebUI 兼容前端与 AI 3D 建模。
- **Open WebUI 兼容桥接**：`lifecycle/services/open_webui.py` 提供可选的本地 OpenAI 兼容 HTTP 服务（默认关闭，仅绑定 `127.0.0.1`，Bearer token 鉴权，仅 `/v1/models` 与 `/v1/chat/completions`），通过 `WorkbenchService` 转发到真实本机模型；不捆绑/不复制 Open WebUI。详见 [`OPEN_WEBUI.md`](OPEN_WEBUI.md)。
- **AI 3D 建模**：`lifecycle/services/ai_3d.py` 调用真实本地或端点文本模型生成 bpy 脚本，经 AST 导入/算子/字符串白名单校验与人工确认后，用独立 headless Blender 进程执行；项目目录隔离、备份恢复、超时/取消与 `.blend/.glb/.obj/preview.png` 输出。详见 [`AI_3D.md`](AI_3D.md)。

## 5. 扩展能力

- **交给 AI（Agent）**：`lifecycle/services/agent_mode.py`、`agent_engines.py` 与 `coding_tools.py` 负责需求拆解、只读盘点、审批、执行、回滚与产物记录；优先复用 Claude Code / Codex / OpenCode / OpenClaw / DSH 等外部引擎，无可用引擎时回退到内置 Agent 与本地模型。
- **MCP 与工具**：`lifecycle/services/mcp.py`、`tools.py` 与 `external_mcp.py`；桌面内置 MCP 桥接与 `--mcp-stdio` 共用工具注册表。详见 [`MCP.md`](MCP.md)。
- **模型服务端点**：`lifecycle/services/endpoints.py` 管理 OpenAI 兼容与 Ollama 端点；文本 / 图像 / TTS 服务可接入外部端点。
- **技能**：`lifecycle/services/skill_registry.py` 管理内置与外部 Skill 清单、版本与检索脚本；新增第三方技能需经过校验与审批。

## 6. 安全与信任边界

- 默认仅监听本机回环地址；本地 HTTP 桥、MCP 与桌面内部调用限制 Host / Origin。
- 网络下载默认校验 HTTPS 与 SHA-256；软件更新清单和信任快照使用 Ed25519 签名；安装包附带完整性清单并在启动时校验关键运行文件。
- 密钥、API Key 与令牌只保存在本机用户目录（云端会话使用 Windows DPAPI 保护，不进日志、不进仓库）；云服务仅使用公开 anon / publishable key。
- 云服务为可选自托管 MVP：未配置时本地功能完整可用；数据库表启用行级安全（RLS），客户端拒绝 `service_role` 密钥。详见 [`CLOUD.md`](CLOUD.md) 与 [`SECURITY.md`](../SECURITY.md)。

## 7. 原生加速与性能

- `native/lah_native.cpp` 提供模型扫描、哈希校验、完整性校验等热点路径的 C++17 扩展；`native_core.py` 负责加载扩展并提供纯 Python 回退。
- 扩展构建脚本：`scripts/build_native_core.ps1`、`scripts/build_native_security.ps1`；基准脚本：`scripts/bench_native_core.py`。

## 8. 可选入口与历史兼容

- `cli.py`（命令名 `local-ai-hub`）提供 `serve`、`doctor`、`scan`、`tiers`、`models`、`sync`、`onboard`、`external-mcp`、`diagnose`、`backup`、`endpoints`、`drama`、`feedback` 等子命令，用于自动化、调试与跨平台核心功能。
- `api.py` 与 `src/local_ai_hub/static/` 保留本地 HTTP API 与调试控制台，供开发与外部集成使用；桌面版不依赖 FastAPI / Uvicorn。
- 旧版以 Web 控制台为中心的文档（如 `LIFECYCLE_ARCHITECTURE.md`、`EXTENDING.md`）保留作历史参考，其中 `app/`、`web/` 等旧路径已不适用于当前源码布局。

## 9. 相关文档

- [`DESKTOP.md`](DESKTOP.md)：桌面端运行、构建与命令行参数
- [`DEVELOPMENT.md`](DEVELOPMENT.md)：开发、测试与发布流程
- [`DRAMA.md`](DRAMA.md)、[`AI_3D.md`](AI_3D.md)、[`OPEN_WEBUI.md`](OPEN_WEBUI.md)、[`CLOUD.md`](CLOUD.md)、[`SUPABASE.md`](SUPABASE.md)
- [`TRUST_SNAPSHOT.md`](TRUST_SNAPSHOT.md)、[`SECURITY.md`](../SECURITY.md)