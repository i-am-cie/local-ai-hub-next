# Local AI Hub 竞品与模型情报调研：AMM × Open WebUI

> 调研日期：2026-12-17（Asia/Shanghai）
> 目标项目：Local AI Hub —— 面向 **8GB 显存 / 16GB 内存笔记本** 的本地 AI 模型管理、四档位配置推荐与在线目录同步的开源项目。
> 调研对象：AMM（AI Model Manager，PyPI 包 `amm`，github.com/blaesus/amm）与 Open WebUI（github.com/open-webui/open-webui）。
> 本文所有结论均标注证据强度：**【官方】**= 项目官方文档 / 官方模型卡 / 官方源码；**【第三方】**= 社区评测、技术博客、第三方聚合站；**【推断】**= 基于源码或资料的工程推断，未经实测。未核实的数据不写入结论。

---

## 1. 摘要

1. **AMM 是一个 2023 年发布的极轻量 CLI 原型**：以 `amm.json` 清单为核心，配合 `init / probe / install` 三个子命令完成"初始化项目目录 → 反扫已有模型并回填来源 → 按清单复现下载"。其概念（清单驱动、来源可追溯、可复现安装）对本项目有直接参考价值；但**已发布源码与 README 宣传存在明显落差**，工程成熟度低，不能作为功能对标对象，只能作为"清单化"思路的参照。
2. **Open WebUI 是成熟的自托管 LLM 平台**：前端 SvelteKit 5 + TypeScript + Tailwind 4，后端 FastAPI + SQLAlchemy 2；按领域拆分为多个 routers；插件体系由 Pipe / Filter / Action / Tool 与 Valves 组成；提供商层统一走 OpenAI-compatible Chat Completions 协议，原生接入 Ollama，并内置 RAG。其架构分层、provider 抽象、插件插槽、离线部署方式是本项目最主要的对标来源。
3. **2026-12 本地模型格局**：Qwen4-35B-A3B（2026-12-03，Apache-2.0，35B/3B active，1M 上下文）为新旗舰 MoE；8GB 显存 + 16GB 内存的现实主力仍是 9B 级稠密模型（Qwen3.5-9B、Gemma 4 E4B）；27B 级与 35B-A3B 级需要 12GB 以上显存或大量 CPU 卸载；视频/图像生成模型在 8GB 上只能跑小尺寸或激进量化版本，且需逐项核对许可证（含地区限制）。
4. **本项目建议**：采用"manifest 清单 + provider registry + OpenAI-compatible adapter + 插件插槽 + 前后端分离 + 默认深色 UI"的组合；模型目录必须支持在线刷新、带版本/日期/许可证/硬件标签，并保留离线缓存。

---

## 2. AMM（AI Model Manager）

### 2.1 定位与基本信息

| 项目 | 内容 | 证据 |
|---|---|---|
| PyPI 包名 | `amm`，最新版本 `0.0.1` | 【官方】PyPI 页面 |
| 作者 / 维护者 | Andy Shu（PyPI 用户 `blaesus`），单一维护者 | 【官方】PyPI 元数据 |
| 发布日期 | 2023-04-18（sdist 经 twine 4.0.2 / CPython 3.9.16 上传） | 【官方】PyPI 文件记录 |
| 许可证 | MIT | 【官方】PyPI / README |
| Python 要求 | ≥ 3.6；OS Independent | 【官方】PyPI 分类器 |
| 源码主页 | https://github.com/blaesus/amm （本次调研环境因合规限制无法打开仓库页面，结论以 PyPI 元数据与 sdist 源码为准） | 【第三方】环境限制说明 |
| 包体积 | sdist 3.0 kB，wheel 3.2 kB，合计约 6.2 kB；无 provenance 签名 | 【官方】PyPI 文件记录 |

**定位判断**：AMM 是一个命令行工具（CLI），不是聊天界面，也不是模型运行时；它解决的问题是"把散落的模型文件登记成清单，并能按清单重新下载"。README 自我描述为 *"The AI model manager."*，未给出更大范围的产品目标。

> **易混淆项提醒**：本文 AMM 不是 DeFi 领域的 AMM（自动做市商 Automated Market Maker），也不是名为 Adaptive Memory Manager 的内存组件。PyPI 上另有一个 2026-11-26 发布的包 `ai-model-manager`（命令名 `aim`，跨 Ollama/HF/ModelScope/MLX/ComfyUI 等引擎的注册表式管理器），**属于另一个独立项目**，不要与本包混淆。

### 2.2 CLI 工作流

README / PyPI 公布的三个子命令如下【官方】：

| 子命令 | README 宣传用法 | 作用（按宣传） |
|---|---|---|
| `amm init` | `amm init` | 在当前目录初始化一个新项目，生成清单文件 |
| `amm probe [目录]` | `amm probe` / `amm probe ./models` | 扫描已有目录，识别模型文件并生成"地图文件"（清单） |
| `amm install <URL 或名称>` | `amm install https://civitai.com/models/7240/meinamix`；`amm install <HF 文件链接>`；`amm install bloom`；`amm install`（读默认 `amm.json`）；`amm install -r non-default-named.amm.json` | 从 Civitai / Hugging Face 按 URL 或名称安装模型；支持指定目标目录；支持从已有清单批量安装 |

**源码核对结果（2026-12-17 直接解包 PyPI sdist 阅读 `src/amm/main.py`）**【官方源码 + 【推断】解读】：

- `init(args)`：写入固定结构的 `amm.json`（见 2.3），已存在则跳过。
- `probe(args)`：按后缀名识别模型文件（`safetensors / ckpt / bin / pth`），遍历目录树；对每个文件名去查询一个本地 SQLite 数据库（`src/data/amm.db`），把命中的仓库 URL 回填到清单；未命中则 URL 留空。
- `install(args)`：读取 `amm.json`，按 `items` 逐条创建目录，并通过 `os.system("wget -O <目录>/<文件名> <URL>")` 下载。
- **README 中"直接传 Civitai/HF URL 或裸模型名下载"的能力，在 0.0.1 源码中并未实现**：`install` 只消费清单里的 URL；命令行参数解析在源码中被作者标注为 TODO，`-r` 的位置参数处理也存在已知缺陷（源码注释："TODO: Currently you can't say amm install -r, you have to say amm install . -r"）。

> 工程含义：AMM 0.0.1 更接近一个"清单下载器原型"，README 描述的 URL/名称直连下载属于尚未落地的规划。本项目在引用其理念时，不应把 README 宣传当作既有功能。

### 2.3 amm.json 清单驱动

源码中定义的清单结构【官方源码】：

```json
{
  "amm_version": "0.1.0",
  "name": "Something",
  "root": ".",
  "items": [
    {
      "name": "model.safetensors",
      "url": "https://...",
      "version": "",
      "root": "models/loras"
    }
  ]
}
```

| 字段 | 含义 | 备注 |
|---|---|---|
| `amm_version` | 清单格式版本 | 源码固定写 `0.1.0` |
| `name` | 项目/清单名称 | `init` 时占位为 `"Something"` |
| `root` | 清单根目录 | 相对路径，默认 `"."` |
| `items[]` | 模型条目列表 | 空清单由 `init` 创建；`probe` 回填 |
| `items[].name` | 本地文件名 | 来自目录扫描 |
| `items[].url` | 来源下载地址 | 来自本地 SQLite 反查；未命中为空串 |
| `items[].version` | 版本标识 | 源码中留空，未填充 |
| `items[].root` | 条目相对安装根目录的子路径 | 下载时与 `root` 拼接 |

**清单设计要点（对本项目的启发）**：

- 清单是"声明式、可提交、可复现"的：同一份 `amm.json` 可以在另一台机器上重建相同的模型布局。
- 条目应携带来源与版本元数据，便于追溯和增量更新（AMM 只做到了 URL 占位）。
- 清单需要可被工具读取/导出/导入（Open WebUI 的模型导出/导入/同步 API 是更成熟的参照，见 3.4）。

### 2.4 模型来源

| 来源 | README 是否列出 | 源码实际支持方式 | 证据 |
|---|---|---|---|
| Civitai | 是（示例 `/models/7240/meinamix`、LoRA `/models/13213`） | 仅作为清单中 URL 的来源说明；下载动作由 `wget` 直连，未调用 Civitai API | 【官方】README + 【官方源码】 |
| Hugging Face | 是（示例 `THUDM/chatglm-6b` 分块文件链接） | 同上，按文件 URL 直连下载；未使用 `huggingface_hub` | 【官方】README + 【官方源码】 |
| 本地 SQLite 目录库 | 未在 README 说明 | `probe` 依赖 `src/data/amm.db`（表结构：`file_records` JOIN `checkpoints` JOIN `repos`，字段含 `registry / name / latestDownload / url`）；该数据库文件**未随 sdist 发布** | 【官方源码】 |
| 裸模型名下载 | README 示例 `amm install bloom` | 源码未实现名称解析 | 【官方源码】 |

**注意**：源码反查用的 SQL 是 f-string 拼接（`file_records.filename LIKE '%{}%'`），存在注入风险；且 `probe` 对多条匹配结果只取第一条（源码 TODO："handle multiple results"）。

### 2.5 目录 / 存储设计

基于源码可确认的存储行为【官方源码 + 【推断】】：

- **布局**：以安装根目录为基准，按条目 `root` 子路径放置文件；清单本身（`amm.json`）落在项目当前目录。
- **去重 / 校验**：源码中**没有**文件哈希、大小校验、重复检测或硬链接/软链接去重机制；下载失败或文件损坏时无补救路径。
- **预览图 / 元数据**：README 称 LoRA 可"自动配对预览图"，但源码未实现预览图下载或元数据落盘。
- **缓存**：无统一缓存目录；文件直接落到目标子目录。
- **目录库形态**：`probe` 设想的本地 SQLite 目录库（repos / checkpoints / file_records）是一种"离线快照"思路，但未随包交付，也未见刷新机制。

### 2.6 优点与缺点

**优点**

1. 概念清晰：清单驱动 + 来源反查 + 复现安装，轻量且易于理解。
2. 无重型依赖：仅用 Python 标准库（`sys / os / json / sqlite3 / typing`），安装门槛低。
3. MIT 许可，代码体量小，便于参考其清单结构设计。
4. `probe` 思路可复用：扫描本地模型文件、回填来源元数据，正是本地模型管理器需要的能力。

**缺点 / 风险**

1. **成熟度低**：版本号 0.0.1，源码多处 TODO，README 功能与实现存在落差；2023-04 后未见新版本发布（截至 2026-12-17 PyPI 仍为 0.0.1）。
2. **无硬件适配能力**：不采集显存/内存信息，不做量化推荐或上下文预算估算。
3. **无 UI、无模型运行时**：只做文件登记与下载，不提供对话、推理或接入端点。
4. **安全与健壮性不足**：SQL 拼接注入面、`os.system` 调 `wget`、无哈希校验、无断点续传说明。
5. **目录来源单一且不在线刷新**：未对接 HF/Civitai/ModelScope 的在线检索，缺少时效性保证。
6. **无社区与文档沉淀**：单一维护者，未检索到第三方评测或使用案例。

### 2.7 证据强度评级

| 结论项 | 证据强度 | 说明 |
|---|---|---|
| 包名、版本、作者、日期、许可、Python 要求 | 强 | 直接来自 PyPI 数据库元数据 |
| CLI 子命令与 README 示例 | 中 | README 文案可核；但实现程度以源码为准，存在落差 |
| 清单字段结构、SQLite 反查、wget 下载 | 强 | 直接阅读 sdist 源码确认 |
| GitHub 仓库内 README 之外的文档/Issue/Star | 弱 | 仓库页面本次环境无法访问，未纳入结论 |
| 对本项目的具体设计建议 | 推断 | 基于源码与行业惯例，非 AMM 官方主张 |

---

## 3. Open WebUI

### 3.1 定位与沿革

- **定位**：可离线运行、可扩展、功能丰富的自托管 AI 平台；支持 Ollama 与任意 OpenAI-compatible API，内置 RAG 推理引擎【官方】PyPI / 官方文档。
- **沿革**：前身 Ollama WebUI，2023-10 发布；2024-01 更名为 Open WebUI 以扩展到 Ollama 之外的后端【第三方】AI Wiki。截至 2026-11-17，GitHub 星标 128,000+，社区成员 355,000+【第三方】AI Wiki（数字为第三方聚合站统计，可能滞后）。
- **学术表述**：arXiv:2510.02546v1（2025-10-02，Simon Fraser University 团队）将其概括为开放（开源、本地）、可扩展（插件 + 多模型交互）、可用（安装与配置简化）的 LLM 界面工具包；可扩展性通过"双支柱插件架构 + 社区分享/导入/改编平台"实现【官方论文】。

### 3.2 前后端技术栈

| 层 | 技术栈 | 说明 | 证据 |
|---|---|---|---|
| 前端框架 | SvelteKit 5 + TypeScript + Tailwind CSS 4 | 基于 runes 的响应式，减少样板代码，适配 LLM 流式输出；PWA 可安装到移动端 | 【第三方】PyShine 架构分析；与官方开发文档一致 |
| 前后端通信 | REST API + WebSocket | 前端只通过 REST 与 WebSocket 与后端通信；流式响应走异步连接 | 【第三方】PyShine；【官方】开发文档 |
| 后端框架 | FastAPI | 自动 OpenAPI 文档、Pydantic 校验、原生异步，处理并发 LLM 流 | 【第三方】PyShine；【官方】开发文档（后端 `backend/`，Python 3.12，`pip install -r requirements.txt`） |
| ORM | SQLAlchemy 2 | 模型定义在后端 `models` 目录，Pydantic 做请求校验 | 【第三方】PyShine / 火山引擎 ADG 实践文 |
| 进程形态 | 后端 FastAPI（默认 `http://localhost:8080`）；前端开发态 `http://localhost:5173`；生产可单容器或 Docker/K8s | 后端启动要求 `WEBUI_SECRET_KEY`；`/docs` 仅在 `ENV=dev` 开放 | 【官方】开发文档 |

> 说明：部分早期资料提到旧版模型层使用 peewee；当前版本以 SQLAlchemy 2 为准（模型目录结构保持按领域文件划分）。

### 3.3 routers 分层

后端按领域拆分为多个 FastAPI router，注册时挂载到 `/api/v1/[router_name]` 前缀下【官方源码结构 / 【第三方】DeepWiki】：

| 模块（典型） | 职责 | 证据 |
|---|---|---|
| `routers/auths.py` | 会话、API Key、登录鉴权 | 【第三方】PyShine / DeepWiki |
| `routers/chats.py` | 聊天会话、消息历史 | 【第三方】DeepWiki |
| `routers/models` | 已保存模型条目、模型预设、导入导出 | 【官方】API 端点文档 |
| `routers/ollama.py` | Ollama 本地模型流量代理与多实例负载均衡 | 【第三方】PyShine / AI Wiki |
| `routers/openai.py` | OpenAI-compatible 端点流量代理（含 LM Studio、GroqCloud、Mistral、OpenRouter 等） | 【第三方】PyShine；【官方】GitHub 描述 |
| `utils/middleware.py` | 每次 completion 的聊天中间件（参数合并、工具调用、过滤器编排） | 【第三方】PyShine |
| `storage/provider.py` | 上传文件/制品的存储抽象（本地或外部存储） | 【第三方】PyShine |
| `retrieval/utils.py` | RAG 检索、嵌入、向量库交互 | 【第三方】PyShine |
| `socket/main.py` | WebSocket 事件总线（实时事件、连接状态） | 【第三方】PyShine |

**分层要点**：请求 → router 鉴权/参数 → middleware 编排（RAG / 工具 / 过滤器）→ 提供商抽象（Ollama / OpenAI 兼容）→ 模型后端；持久化走 ORM，文件走 storage provider。这一"router 按域拆分、中间件横切、提供商可替换"的结构值得本项目直接借鉴。

### 3.4 Model Builder（模型构建器）

- **概念**：在 Workspace 中基于连接配置、系统提示、采样参数（temperature、top_p、seed、上下文等）创建可保存的"模型"条目；模型条目可在模型选择器中直接选用，并可在社区平台分享【官方论文】3.3.1 / 【官方】API 文档。
- **声明式管理 API**（位于 `/api/v1/models`）【官方】API 端点文档：

| 端点 | 作用 |
|---|---|
| `GET /api/v1/models/all` | 管理员视角：未分页列出所有已保存模型记录（含当前无提供商连接的条目） |
| `GET /api/v1/models/export` | 导出全部或指定 `ids` 的模型为 JSON 数组；无写入权限返回 403 |
| `POST /api/v1/models/import` | 批量 upsert：按 `id` 匹配创建/更新，累加不删除 |
| `POST /api/v1/models/sync` | 管理员声明式对账：使实例与传入列表完全匹配（创建/更新/删除不在列表中的模型） |
| `POST /api/v1/models/create` | 创建单个模型 |

- **对本项目的启发**：模型清单应支持导出/导入/对账；条目元数据（连接、提示、参数、硬件标签）应结构化存储，便于备份与跨设备迁移。

### 3.5 插件机制：Pipes / Filters / Actions / Tools / Valves

Open WebUI 的可扩展性分两层：**函数（Functions，服务端 Python 插件）** 与 **工具（Tools，LLM 推理中调用外部 API）**【官方】函数文档 / 【官方论文】4.2.2。

| 类型 | 类名 | 作用 | 用户可见形式 | 证据 |
|---|---|---|---|---|
| Pipe | `class Pipe` | 接入自定义模型或代理（自定义后端） | 聊天侧边栏作为可选择模型 | 【官方】函数文档 |
| Filter | `class Filter` | 拦截流向/来自模型的数据（请求前、响应后），可做 RAG 注入、安全过滤、提示注入拦截、翻译等 | 作为现有模型的中间件透明运行 | 【官方】函数文档；【第三方】Zohaib 教程 |
| Action | `class Action` | 向聊天消息附加交互式按钮，触发外部工作流/逻辑 | 消息上可点击的按钮 | 【官方】函数文档 |
| Tool | （工具定义） | 让 LLM 在推理过程中调用外部 API / 函数调用 | 模型工具调用结果回注对话 | 【官方】AI Wiki；【官方论文】4.2.1 |
| Valves | （插件配置项） | 插件对外暴露的可配置参数（如 API Key、行为开关），管理员在后台查看与修改 | 管理员后台插件设置页 | 【第三方】Zohaib 教程；【官方】函数文档 |

**Filter 数据流**【第三方】Zohaib：`Chat request → Inlet → LLM model → Outlet → Chat response`。

**安全边界**【官方】函数文档明确警告：函数可在服务器上执行任意 Python 代码；仅管理员可创建函数；只能从受信来源安装，导入前审查代码；恶意函数可访问文件系统、窃取数据或破坏系统。函数以 Python 源码形式存库、运行时动态加载、服务端执行。

**MCP 支持**：0.6.31 起原生支持 Model Context Protocol（Streamable HTTP 传输）；stdio / SSE 传输的 MCP server 通过开源代理 `mcpo`（open-webui/mcpo）转换为 OpenAPI 兼容端点【第三方】AI Wiki。

### 3.6 RAG 与多模型提供商抽象

**提供商抽象**【官方】GitHub / 【第三方】AI Wiki：

- 统一协议：OpenAI-compatible Chat Completions；Open WebUI 不为每个提供商写专用模块，而是围绕该通用协议设计。
- 原生集成：Ollama（本地模型推理，支持多实例负载均衡）。
- 兼容层接入：OpenAI、Anthropic、Google Gemini、Mistral AI、DeepSeek、Groq、LiteLLM（代理 100+ 提供商，含 AWS Bedrock、Azure、Cohere 等）；LM Studio、OpenRouter、GroqCloud、Mistral 等均可填 OpenAI API URL 对接。

**RAG**【官方】PyPI 0.9.4 / 官方 Essentials 文档：

- 向量库：支持 9 种向量数据库；**PGVector 是唯一由 Open WebUI 团队官方支持和维护的向量库**；Milvus、Qdrant、MariaDB Vector 为非核心集成，升级时可能失效。
- 内容提取：Tika、Docling、Document Intelligence、Mistral OCR、PaddleOCR-vl、外部 loader 等。
- 嵌入模型：默认 `all-MiniLM-L6-v2`（本地 CPU，单用户可用，每个 worker 约 500MB 内存）；多用户建议外接嵌入 API（OpenAI 或 Ollama 嵌入模型，如 `nomic-embed-text`）。
- Web 搜索注入：15+ 提供商（SearXNG、Google PSE、Brave、Kagi、Mojeek、Tavily、Perplexity、serpstack、serper、Serply、DuckDuckGo、SearchApi、SerpApi、Bing、Jina、Exa、Sougou、Azure AI Search、Ollama Cloud 等）。
- 知识库：Workspace > Knowledge 建库，上传文档后自动抽取、分块、嵌入、入库；对话中可用 `#` 引用。

### 3.7 存储：SQLite / PostgreSQL / 向量库

| 存储项 | 默认 | 生产 / 多用户 | 证据 |
|---|---|---|---|
| 应用数据库 | SQLite（`data/webui.db`） | PostgreSQL（`DATABASE_URL=postgresql+asyncpg://...`）；MySQL 亦可配置 | 【官方】性能文档 / 【第三方】Instagit |
| 向量库 | 本地默认起步；PGVector 为官方核心维护 | 多用户/规模化切换 PGVector；非核心集成可选 Milvus/Qdrant/MariaDB Vector | 【官方】Essentials 文档 |
| 文件/制品 | 容器内 `/app/backend/data` 数据卷 | 挂载持久卷；未挂载卷则数据留在容器内 | 【官方】FAQ / 【第三方】Railway |
| 缓存/多副本 | 可选 Redis（`REDIS_URL`）做缓存与配置共享 | 多 Pod 部署时启用 | 【第三方】Instagit |

**性能注意**【官方】性能文档：SQLite 在网络文件系统（NFS/SMB/Azure Files 等）上性能很差；单用户本地 SSD/NVMe 可接受；远程/网络/低 IOPS 存储或多用户必须迁 PostgreSQL。

### 3.8 部署与更新

- **安装方式**：Docker / Kubernetes（kubectl、kustomize、Helm）；镜像带 `:ollama` 与 `:cuda` 标签；亦可 `pip` / `uv` 安装【官方】GitHub / PyPI 0.10.0。
- **离线模式**：`OFFLINE_MODE=True` 关闭发布检查与 Hugging Face 模型下载/更新；离线前需先下载 RAG 嵌入模型；聊天与用户数据不外发【官方】FAQ。
- **更新策略**：容器部署通过更换镜像 tag 升级；设置大多在首次启动后落库，后续改动走 Admin Settings 而非环境变量【第三方】Railway。
- **资源占用参考**：空闲状态约 0.73 GB RAM + Postgres 0.10 GB（Railway 单实例实测，2026 年）【第三方】。

---

## 4. 三方交叉对比矩阵

> 对比对象：**AMM**（PyPI `amm` 0.0.1）、**Open WebUI**、**Local AI Hub（本项目，目标形态）**。"本项目目标"为设计意图，非既有实现。

### 4.1 总览矩阵

| 维度 | AMM 0.0.1 | Open WebUI | Local AI Hub（目标） |
|---|---|---|---|
| 产品形态 | CLI 清单下载器原型 | 自托管 Web LLM 平台（前后端分离 + 推理接入） | 本地模型管理器 + 硬件档位推荐 + 在线目录同步（定位介于二者之间，偏管理与推荐，不做完整聊天平台） |
| 模型发现 | 扫描本地目录反查本地 SQLite；README 宣称支持 Civitai/HF URL，源码未实现 | 接入 Ollama 模型列表与 OpenAI 兼容端点模型；社区可分享模型预设 | 对接 HF / Civitai / ModelScope 等在线目录 + 本地已装模型注册表；可刷新、可检索 |
| 模型存储 | 按条目子路径直放；无哈希/去重/校验 | 制品存 `/app/backend/data`；数据库 + 向量库分离 | 内容寻址或哈希校验 + 可选硬链接去重；清单记录来源/版本/量化/路径/硬件标签 |
| 模型接入协议 | 无推理接入；仅 `wget` 下载 | OpenAI-compatible Chat Completions；原生 Ollama；MCP；兼容 Anthropic/Gemini 等 | OpenAI-compatible adapter 优先；provider registry 可插拔（Ollama / llama.cpp server / LM Studio / 兼容 API） |
| 硬件适配 / 推荐 | 无 | 无显式硬件档位推荐；按后端能力接入 | 核心能力：采集 VRAM/RAM/OS/内存带宽，输出四档位推荐 + 量化建议 + 上下文预算 |
| 插件 / 扩展 | 无 | Pipe / Filter / Action / Tool + Valves；社区分享；MCP | 预留 Filter/Action/Tool 类插槽与 Valves 配置；安全边界参照 Open WebUI（仅管理员、代码审查） |
| UI | 无（CLI 文本输出） | SvelteKit 5 SPA，PWA，响应式，深色界面 | 本地 SPA；默认深色主题；模型目录、硬件画像、推荐结果可视化 |
| 部署形态 | 单 Python 包，标准库 | 单容器 / Docker Compose / K8s；pip/uv；离线模式 | 本地桌面应用或本地 Web 服务；默认 SQLite；可离线，目录元数据支持在线刷新 |
| 更新机制 | 无 | 镜像 tag 升级；配置落库 | 目录元数据热更（不强制升级客户端）；客户端本体走常规版本更新 |
| 许可证 | MIT | 开源（见仓库 LICENSE；论文 CC BY-NC-SA 仅约束论文本身） | 开源（待项目选定） |
| 成熟度 | 原型，0.0.1，单一维护者 | 成熟，128k+ stars（第三方统计），文档与社区完善 | 待建设 |

### 4.2 关键维度细评

**模型发现与存储**

- AMM：本地扫描 + 本地目录库反查；来源 URL 回填但无校验；不做在线检索。
- Open WebUI：模型条目是"连接 + 预设"的保存结果，不直接托管权重文件；权重由 Ollama / 后端运行时管理；RAG 文档与制品单独入库。
- 本项目：需要同时管"已装权重文件"与"在线可装目录"；清单应记录来源 URL、版本、量化格式、文件哈希、安装路径、适用硬件档位、许可证状态。

**模型接入协议**

- AMM：不涉及。
- Open WebUI：OpenAI-compatible 协议作为统一抽象，Ollama 原生；新增提供商只需兼容该协议。
- 本项目：adapter 层把本地运行时（Ollama、llama.cpp server、LM Studio 等）统一成 OpenAI-compatible 接口；provider registry 管理连接配置、默认模型与能力标签。

**硬件适配 / 推荐**

- AMM / Open WebUI 均无显式硬件画像与档位推荐。
- 本项目把硬件适配作为核心：采集 GPU 显存、系统内存、OS、（可选）内存带宽；按档位匹配模型与量化；给出上下文长度预算；标注"可全显存 / 需部分卸载 / 不可运行"。

**插件 / 扩展**

- AMM：无。
- Open WebUI：双支柱（函数 + 工具），Valves 承载配置；社区平台可分享/导入；有明确安全警告。
- 本项目：早期可先留插槽（过滤器、动作、工具接口），不急于实现完整插件市场；配置项 Valves 化；安全边界对齐 Open WebUI 经验。

**UI**

- AMM：无。
- Open WebUI：SvelteKit 5 + Tailwind 4，响应式 PWA，模型选择器为交互中心；深色主题。
- 本项目：本地 SPA，深色默认；视图建议含模型目录、本地已装、硬件画像、档位推荐、下载/更新状态。

**部署与更新**

- AMM：标准库单包；无更新机制。
- Open WebUI：容器化为主，离线模式；配置落库；镜像 tag 升级。
- 本项目：优先本地轻量部署；默认 SQLite；目录快照可离线缓存；元数据在线刷新与客户端版本解耦。

---

## 5. 可落地到本项目的设计决策清单

> 以下条目按"是否建议首期落地"分级：**P0**=首期必须；**P1**=紧随其后；**P2**=预留演进。每条给出对标来源与落地要点。

### 5.1 清单与元数据（Manifest 化）

- **P0**：采用声明式清单（JSON / SQLite 注册表）描述模型条目，字段至少包含：`id`、`name`、`provider`（来源）、`source_url`、`version`、`family`、`modality`（文/图/音/视频/嵌入/超分）、`params`、`quant`、`format`（GGUF/safetensors/...）、`size_bytes`、`hash`、`local_path`、`context_window`、`license`、`license_notes`（地区限制等）、`hardware_tier`、`recommended`、`last_updated`、`source_strength`（官方/第三方/推断）。
- **对标**：AMM `amm.json` 结构思路（items/root/url/version）+ Open WebUI 模型导出/导入/对账 API。
- **要点**：清单可导出/导入/对账；条目来源与版本可追溯；离线时使用本地快照。

### 5.2 OpenAI-compatible adapter 与 provider registry

- **P0**：接入层统一封装为 OpenAI-compatible Chat Completions 接口；provider registry 管理各运行时连接（Ollama、llama.cpp server、LM Studio、OpenRouter 等兼容端点）。
- **对标**：Open WebUI 的提供商抽象层（`routers/ollama.py`、`routers/openai.py` + middleware）。
- **要点**：新增后端只实现 adapter；连接配置、默认模型、能力标签结构化存储；鉴权信息本地保存。

### 5.3 硬件画像与四档位推荐

- **P0**：启动时采集 GPU 显存、系统内存、OS、（可选）显存/内存带宽；结合模型权重大小、量化、上下文 KV 缓存估算占用，输出档位结论：
  - 档位 A（8GB 显存 / 16GB 内存）：9B 级 Q4/Q3，短上下文；
  - 档位 B（12GB 显存）：9B–12B Q4，MoE 部分卸载；
  - 档位 C（16GB 显存）：27B 级 Q3/Q4 或 35B-A3B 卸载；
  - 档位 D（24GB+）：27B Q4、35B-A3B Q4、图像/视频生成模型。
- **要点**：估算公式与假设公开透明；标注"估算/实测"；上下文越长 KV 缓存越大，需预留预算；卸载到 CPU/RAM 时提示速度损失。

### 5.4 插件插槽与 Valves

- **P1**：预留三类插槽——Filter（请求/响应中间件）、Action（消息/界面动作按钮）、Tool（模型可调用的外部工具）；插件可声明 Valves 配置项，由设置界面编辑。
- **对标**：Open WebUI Pipe/Filter/Action/Tool + Valves。
- **安全边界**：仅管理员可安装插件；插件代码需审查；服务端执行的插件隔离运行；默认禁用未签名第三方插件（参照 Open WebUI 安全警告）。
- **P2**：MCP 接入（Streamable HTTP；stdio/SSE 经代理转换），与工具插槽复用同一抽象。

### 5.5 前后端分离与存储

- **P0**：后端 API（FastAPI 类）+ 前端 SPA；默认 SQLite 本地存储；文件/制品与元数据分离。
- **对标**：Open WebUI 分层（router / middleware / storage / retrieval / socket）。
- **要点**：单用户本地默认 SQLite；预留 PostgreSQL 切换路径；上传文件走存储抽象层；WebSocket 用于下载进度/状态推送。

### 5.6 深色 UI 主题

- **P0**：默认深色主题（黑底白字），贴合本地工具使用习惯；模型目录、硬件画像、推荐结果、下载状态分区清晰；响应式，兼容笔记本与桌面。
- **对标**：Open WebUI 深色界面与响应式 PWA 经验。

### 5.7 目录在线刷新与时效性

- **P0**：模型目录支持在线刷新：从 HF / ModelScope / 官方源等拉取元数据；本地保留快照与时间戳；离线时回退缓存；条目带 `last_updated` 与来源可信度。
- **要点**：目录元数据刷新与客户端本体升级解耦；许可证与地区限制为强制字段；模型信息过期时明确提示，不把静态清单当作长期依据。

### 5.8 校验、去重与下载健壮性

- **P1**：下载做哈希校验；相同文件用硬链接/内容寻址去重；支持断点续传；失败可重试；记录下载日志。
- **对标**：PyPI `ai-model-manager` 的 canonical store + 硬链接去重思路（注意：与 AMM 不同项目，仅借鉴存储策略）。

### 5.9 数据安全与隐私

- **P1**：本地模型与对话数据不外发；在线目录请求只取公开元数据；API Key 本地加密或受限存储；离线模式可关闭所有外呼（参照 Open WebUI `OFFLINE_MODE`）。

### 5.10 不建议首期承担的范围

- 不做完整 RAG 知识库平台、不做多租户 RBAC、不做插件市场与社区分享；这些待核心管理与推荐能力稳定后再评估。

---

## 6. 2026-12 本地模型情报

> 信息截至 2026-12-17。表中"显存/内存"为权重 + 运行时的参考量级，KV 缓存与上下文长度会进一步占用；标注【第三方】的数字来自社区评测或聚合站，未经本项目实测；标注【官方】的来自模型卡/官方文档/官方博客。
> **重要核对**：任务材料将 Qwen4-35B-A3B 的附加结构描述为"20B PLE"；经核对官方 vLLM 博客、arXiv 分析与社区模型卡，该 20B 部分为 **n-gram embedding table（n-gram 嵌入表）**，另有 2B MTP 多头预测模块。PLE（Per-Layer Embeddings）表述出现在 Gemma 4 E2B/E4B 的架构说明中。本文以官方模型卡/论文口径为准，特此标注差异。

### 6.1 文本 / 多模态 LLM

| 模型 | 发布日期 | 规格要点 | 许可证 | 本地适配参考 | 证据 |
|---|---|---|---|---|---|
| Qwen4-35B-A3B | 2026-12-03（vLLM 博客 12-04） | 35B 总参 / ~3B active；20B n-gram 嵌入表 + 2B MTP；原生 1M 上下文；文/图/视频输入；混合线性注意力（Gated DeltaNet）+ 稀疏注意力（QSA） | Apache-2.0 | GGUF 分层：IQ2_S 文件 13.39GB、IQ3_XXS 15.54GB（ISTA-DASLab 社区构建）；12GB 卡 GPU 占用 11.88–14.03GB；16GB 卡建议 UD-Q3_K_XL + 嵌入表放系统 RAM（估算，非实测）；RTX 3060 12GB + 32GB RAM 实测 33.7 tok/s（专家层卸载到 RAM） | 【官方】vLLM 博客；【官方论文】arXiv:2612.17856；【第三方】dev.to、Agentpedia、The Open Weights、AI Expert Magazine、InsiderLLM、FreakyJolly |
| Qwen3.6-35B-A3B | 2026-04-16（社区/云厂商资料） | 35B 总参 / 3B active；256 专家（8 路由 + 1 共享）；40 层；262K 原生上下文（YaRN 可扩 1.01M）；文/图/视频输入；SWE-bench Verified 73.4%（厂商报告） | Apache-2.0 | 与 Qwen4 同尺寸前代；本地需 12GB+ 显存或大量 CPU 卸载；8GB 不建议作为主力 | 【官方】NVIDIA NGC 目录、阿里云 Model Studio；【第三方】Together AI、Unsloth HF、Build Fast with AI、Awesome Agents |
| Qwen3.5-9B | 2026-09 至 10（HF GGUF 09-02；Ollama 收录 10-14） | 8.95B；原生 262,144（可扩约 1.01M）；多模态（图文）；Gated DeltaNet + 稀疏 MoE 混合架构 | Apache-2.0 | Q4_K_M 约 5.63–5.68GB，8K 上下文约 7GB VRAM；Q3_K_M 约 4.62–4.67GB；IQ2 级约 3.2–3.7GB（边缘档） | 【第三方】Ollama 库、InsiderLLM 设置指南、HF//RADAR、llmrun |
| Qwen3.8-27B | 2026-08 前后（实测文 10-24；指南 12-11） | 27B；262,144 上下文；混合线性注意力；多模态（带视觉投影器约 0.93GB） | 见模型卡（开源权重） | Unsloth 量化参考：2-bit 11–13GB、3-bit 13–16GB、4-bit 17–19GB；16GB 卡 3-bit 至多约 64K 上下文；24GB 卡 Q4_K_M 约 128K；8GB 不可行 | 【第三方】AceCloud、DevToolLab、Tokios 文档、HF GGUF 仓库 |
| Gemma 4 12B（Unified） | 2026-06-03 加入家族（技术报告 2026-07） | 11.95B；48 层；256K 上下文；文/图/音/视频输入；无独立视觉编码器（投影器约 35M）；thinking mode | Apache-2.0 | Q4 权重约 6.7–8GB；社区量化 Q2 ~4.2GB、IQ3 ~4.6GB、Q3 ~5.7GB、Q4 ~6.9GB；8GB 卡可短上下文跑 Q2–Q3，16GB 跑 Q4 更从容 | 【官方论文】arXiv:2607.02770；【官方】HF 模型卡；【第三方】Gemma 4 社区站、QuelLLM、Ollama 社区库、HF//RADAR |
| Gemma 4 E4B | 与家族同期 | 4.5B effective（含嵌入约 8B）；42 层；128K 上下文；文/图/音；PLE 层嵌入提效 | Apache-2.0 | Q4 约 4.5–6GB；定位端侧/笔记本；8GB 显存可留上下文余量 | 【官方论文】arXiv:2607.02770；【官方】HF 模型卡；【第三方】Gemma 4 社区站、AIčko.cz |
| Gemma 4 E2B | 与家族同期 | 2.3B effective（含嵌入约 5.1B）；35 层；128K；文/图/音 | Apache-2.0 | Q4 约 2.9–4GB；最低门槛端侧档 | 【官方论文】arXiv:2607.02770；【第三方】Gemma 4 社区站、AIčko.cz |

### 6.2 图像 / 视频 / 超分模型

| 模型 | 发布日期 | 规格要点 | 许可证 | 本地适配参考 | 证据 |
|---|---|---|---|---|---|
| Qwen-Image 2.1（含 2.1-Turbo） | 2.1：2026-09 前后；2.1-Turbo：2026-10-09 | 7B 视觉生成组件，32 层 Single-Stream DiT；2K 原生输出；RGBA 透明通道；最多 10 张参考图；局部编辑（圈选/涂抹/掩码）；Turbo 为 8 步 CFG 1 蒸馏 | **Qwen Research License**（非 Apache，商用需看协议） | ComfyUI 打包：int8 扩散模型 7.26GB（BF16 14.23GB）+ Qwen3-VL 8B 编码器 INT8 9.35GB + VAE 0.68GB；编码器本身吃内存，8GB 仅低分辨率/激进量化 | 【官方】HF `Qwen/Qwen-Image-2.1`；【第三方】Comfy.org、Quantacloud |
| Qwen-Image-Edit-2511 | 2025-12-22/23 | 20B MMDiT + Qwen2.5-VL-7B 编码器（总参约 28.85B）；多图编辑；角色/多人一致性；内置 LoRA 能力；工业设计与几何推理增强 | Apache-2.0 | 社区 GGUF：Q4_K_M ~13.1GB、Q3_K_M ~9.8GB、Q2_K ~7.5GB；16GB 档较现实；8GB 仅 Q2 低质 | 【官方】HF `Qwen/Qwen-Image-Edit-2511`、ModelScope；【第三方】ThunderCompute、Ostris、HF//RADAR、Made By Agents |
| SeedVR2 3B / 7B | 上游仓库 2026 年维护（Apache-2.0） | 单步扩散修复/超分；3B 与 7B 两档；4K/2K 视频与图像放大 | Apache-2.0 | 3B INT8 ~3.4GB，适合 8–12GB 卡；7B FP8 ~7.5–8.3GB、NVFP4 4.8GB、FP16 ~14–16.5GB，需 16–24GB；8GB 选 3B INT8 | 【官方】ComfyUI 文档模型清单；【第三方】SeedVR2 指南站（3B vs 7B、GitHub 映射） |
| Wan 2.2（TI2V-5B / I2V-A14B / Animate-14B） | 2025-07（最后开放权重 Wan） | 5B 文/图生视频混合模型；14B 图生视频；720p；无原生音频；帧计数 4n+1 | Apache-2.0 | TI2V-5B 可 8GB 配合 ComfyUI 卸载运行；A14B FP8 需 24GB（640×640）；720p FP8 5 秒片段约 65–80GB 显存（云端档） | 【官方】ComfyUI 教程；【第三方】Runpod、LTX、Spheron、DEV Community |
| Wan 2.5 / 2.6 / 2.7 / 3.0 | 2025-09 预览 → 2026-04 | 仅云端 API，未公开权重；2.7 起原生音频；最高 1080p | 闭源 API 条款 | 无法本地自托管；目录中应标注"仅 API、无本地权重" | 【第三方】DEV Community、Spheron、LTX |
| MiniMax H3（H3-Base） | 开放权重 2026-08-02（ModelScope 页面 11-21） | 33B 音视频 DiT；768p 视频 + 32kHz 立体声；FL2VA 首尾帧 / Ref2VA 全参考；H3-Context-IR 与 H3-Regenerate-2K 未开放 | **MiniMax H3 Community License；排除美国、欧盟、英国、韩国**（物理位于上述地区未获许可不得自托管/修改/分发） | 社区量化 NVFP4→INT8；单张 RTX 5090 可跑 33B（29.1GiB，6.6 秒片段 126.7 秒，ArXiv:2612.04263）；8GB 需 Q2/ClipProj 等激进量化且非官方路径；**地区许可必须在目录中醒目标注** | 【官方】MiniMax 开放平台文档、ModelScope；【第三方】HokAI、Spheron、minimax-h3.com、ArXiv:2612.04263 |

### 6.3 逐档位模型建议（8GB 显存 + 16GB 内存基准）

> 基准：8GB VRAM、16GB 系统内存；下列建议按"现实可用 → 极限/实验"排序。KV 缓存随上下文增长，16GB 内存同时承担系统与模型卸载，余量有限。

**档位 A：8GB 显存 / 16GB 内存（本项目主打档）**

| 用途 | 首选 | 次选 / 余量 | 量化与上下文建议 |
|---|---|---|---|
| 文本对话 / 编码 | Qwen3.5-9B | Gemma 4 E4B | Q4_K_M 短上下文（≤8K）；余量紧张用 Q3_K_M / IQ3；IQ2 仅作最后手段 |
| 图文理解 | Qwen3.5-9B（多模态） | Gemma 4 E4B | 视觉投影器额外占内存，建议上下文再收窄 |
| 图像生成 | Qwen-Image 2.1 int8 低分辨率 | — | 预留编码器内存；8GB 只做小图；质量预期下调 |
| 图像编辑 | 不推荐 8GB | Qwen-Image-Edit-2511 Q2_K（低质） | 仅在 16GB 内存可挤出余量时尝试 |
| 视频生成 | Wan 2.2 TI2V-5B（卸载） | — | 5B 级别，短片段；14B 档不在 8GB 范围 |
| 视频/图像超分 | SeedVR2 3B INT8 | — | 8GB 用 3B；7B 超出基准 |

**档位 B：12GB 显存（如 RTX 3060 12GB，需配合 ≥32GB 内存更稳）**

- 文本：Qwen3.5-9B Q5/Q6 或 Gemma 4 12B Q3/Q4 中等上下文。
- MoE 实验：Qwen4-35B-A3B / Qwen3.6-35B-A3B 需专家层与嵌入表卸载到内存（社区实测见 6.1）；速度与内存余量需本地验证。

**档位 C：16GB 显存**

- 文本：Qwen3.8-27B 3-bit 短上下文；Gemma 4 12B Q4；Qwen4-35B-A3B Q3 + 嵌入表放 RAM（估算）。
- 图像编辑：Qwen-Image-Edit-2511 Q3/Q4。
- 超分：SeedVR2 7B FP8。

**档位 D：24GB+ 显存**

- 文本：Qwen3.8-27B Q4_K_M 较长上下文；Qwen4-35B-A3B Q4。
- 图像：Qwen-Image 2.1 BF16/FP8；视频：Wan 2.2 A14B FP8；超分：SeedVR2 7B FP16。
- MiniMax H3 仅在许可地区、且硬件达 24GB+ 并参考官方部署文档时考虑；8GB 不纳入推荐。

**不纳入 8GB 默认推荐的模型及原因**

| 模型 | 原因 |
|---|---|
| Qwen4-35B-A3B / Qwen3.6-35B-A3B | 35B 总参 + 20B 嵌入表，8GB 显存 + 16GB 内存难以同时容纳；列为观察/实验档 |
| Qwen3.8-27B | 27B 稠密，3-bit 已需 13–16GB；8GB 不可行 |
| Qwen-Image-Edit-2511 | 20B MMDiT + 7B 编码器，8GB 仅 Q2 低质 |
| MiniMax H3 | 33B 音视频模型；显存门槛高，且有地区许可限制 |
| Wan 2.5/2.6/2.7/3.0 | 无公开权重，只能走 API |

### 6.4 时效性与目录刷新要求

1. **模型格局变化快**：2026 年 4 月 Qwen3.6-35B-A3B、9–10 月 Qwen3.5-9B 与 Qwen-Image 2.1-Turbo、12 月 Qwen4-35B-A3B 接连发布；静态清单很快过时。
2. **目录必须可在线刷新**：从 HF / ModelScope / 官方源等拉取最新模型元数据；本地快照带版本号、抓取时间、来源；离线时回退缓存并提示数据新鲜度。
3. **强制字段**：许可证、地区限制、模态、参数量、量化/格式、文件大小、上下文窗口、硬件档位、来源可信度（官方/第三方/推断）。
4. **标注口径**：厂商报告的基准成绩与第三方实测分开标注；显存/内存估算与实测分开标注；未核实的信息不写入推荐结论。
5. **更新解耦**：目录元数据热更不应强制客户端升级；客户端本体走独立版本节奏。

---

## 7. 来源 URL 清单

### 7.1 AMM 相关

1. PyPI 包 `amm` 0.0.1（元数据、README、文件与哈希、发布历史）：https://pypi.org/project/amm/
2. GitHub 仓库主页（本次环境因合规限制未能打开，作为 PyPI 标注的 Homepage 列出）：https://github.com/blaesus/amm
3. PyPI 包 `ai-model-manager`（`aim`，2026-11-26，用于区分同名不同项目）：https://pypi.org/project/ai-model-manager/

### 7.2 Open WebUI 官方文档与论文

4. 官方开发文档（前后端搭建、端口、`WEBUI_SECRET_KEY`、`/docs` 开关）：https://docs.openwebui.com/getting-started/advanced-topics/development/
5. 官方 FAQ（离线模式 `OFFLINE_MODE`、数据持久化卷）：https://docs.openwebui.com/faq/
6. 官方 Essentials（RAG 向量库、嵌入模型、PGVector 官方维护范围）：https://docs.openwebui.com/getting-started/essentials/
7. 官方函数/插件文档（Pipe / Filter / Action 类、安全警告、Valves）：https://docs.openwebui.cn/features/extensibility/plugin/functions/
8. 官方 API 端点文档（模型导出/导入/对账/创建）：https://docs.openwebui.cn/reference/api-endpoints/
9. 官方性能与内存文档（SQLite/PostgreSQL 选择、网络存储限制）：https://docs.openwebui.cn/troubleshooting/performance/
10. 论文 arXiv:2510.02546 摘要页：https://arxiv.org/abs/2510.02546
11. 论文 HTML 全文 v1（双支柱插件架构、社区平台、评估）：https://arxiv.org/html/2510.02546v1
12. PyPI `open-webui` 0.10.0（特性、安装方式）：https://pypi.org/project/open-webui/0.10.0/

### 7.3 Open WebUI 第三方架构与评测资料

13. AI Wiki：Open WebUI（沿革、提供商表、MCP、Star/社区统计）：https://aiwiki.ai/wiki/open_webui
14. PyShine：Open WebUI 架构分析（SvelteKit 5 / Tailwind 4 / FastAPI / SQLAlchemy 2 / 路由与中间件）：https://pyshine.com/open-webui-self-hosted-ai-platform/
15. DeepWiki：Backend Structure（routers 目录与 `/api/v1/` 前缀、配置系统）：https://deepwiki.org/open-webui/open-webui/2.2-backend-structure
16. Zohaib：Extending OpenWebUI using Pipelines（Filter 数据流、Valves 配置）：https://zohaib.me/extending-openwebui-using-pipelines/
17. PyShine：仓库内结构映射（routers/middleware/storage/retrieval/socket）：https://pyshine.com/open-webui/
18. Instagit：环境变量配置（`DATABASE_URL`、`REDIS_URL`、`OPENAI_API_BASE_URL`）：https://instagit.com/open-webui/open-webui/how-to-configure-open-webui-using-environment-variables/
19. Railway：部署参考（镜像 tag、PGVector、数据卷、空闲内存）：https://railway.com/deploy/open-webui-8
20. Pondhouse AI：自托管指南（SQLite/Chroma 默认起步、知识库、MCP、Web 搜索）：https://www.pondhouse-data.com/blog/introduction-to-open-web-ui

### 7.4 模型情报：Qwen4 / Qwen3.6 / Qwen3.5 / Qwen3.8

21. vLLM 博客：Qwen4-35B-A3B Day-0 支持（1M 上下文、20B n-gram 表驻留主机内存、NVFP4 KV 缓存）：https://vllm.ai/blog/2026-12-04-qwen4-35b-a3b
22. arXiv:2612.17856（Qwen4-35B-A3B 部署分析，发布日期 2026-12-03，线性/稀疏注意力、n-gram 表、MTP）：https://arxiv.org/pdf/2612.17856
23. DEV Community：Qwen4-35B-A3B 权重参数重建（56.82B 存储参数、3.3B active、KV 缓存 20GiB/1M）：https://dev.to/ai_maya_063fc568e157562fd/qwen4-35b-a3b-568b-parameters-stored-33b-active-and-a-1m-token-kv-cache-of-only-20-gib-what-5e7k
24. Agentpedia：Qwen4-35B-A3B 指南（Apache 2.0、基准、VRAM 与 GGUF 尺寸、硬件建议）：https://agentpedia.codes/blog/qwen4-35b-a3b-guide
25. The Open Weights：Qwen4-35B-A3B 发布（2026-12-03，Apache 2.0，MoE 35B/3B）：https://theopenweights.com/news/qwen4-35b-a3b-6vau
26. AI Expert Magazine：ISTA-DASLab Qwen4-35B-A3B GGUF 分层（IQ2_S / Q2_K_XL / IQ3_XXS / IQ3_S 尺寸与质量恢复）：https://www.aiexpertmagazine.com/ista-daslab-qwen4-35b-a3b-ggufs-12gb-gpus/
27. InsiderLLM：Qwen4-35B-A3B 在 RTX 3090 / 3060 实测（速度、专家层卸载、表懒加载）：https://insiderllm.com/pdfs/qwen-4-35b-a3b-rtx-3090-3060.pdf
28. DEV Community：Qwen4-35B-A3B 16GB 显存量化与 RAM 卸载估算（UD-Q3_K_XL、嵌入表放内存、上下文限制）：https://dev.to/_bd591a1907f9af94491a9/running-qwen4-35b-a3b-on-16gb-vram-quantization-ram-offload-and-context-limits-2ma1
29. FreakyJolly：Qwen4-35B-A3B 16GB GPU llama.cpp 设置与速度（`--n-cpu-moe`、专家缓存、懒加载、MTP）：https://freakyjolly.com/qwen4-35b-a3b-16gb-gpu/
30. NVIDIA NGC：Qwen3.6-35B-A3B 模型目录（35B/3B active、256 专家、262K/1.01M、模态）：https://catalog.ngc.nvidia.com/orgs/nim/qwen/models/qwen3.6-35b-a3b/nim-spark-fp8-dflash
31. Together AI：Qwen3.6-35B-A3B FP8（架构、上下文、SWE-bench 等厂商报告基准）：https://www.together.ai/models/qwen3-6-35b-a3b-fp8
32. Unsloth HF：Qwen3.6-35B-A3B 模型卡（层数、Gated DeltaNet/Attention、专家、上下文）：http://www.shturl.cc/8cfb84fb8b2a1db7c6219afc23d2d7a5
33. Build Fast with AI：Qwen3.6-35B-A3B 评测（2026-04-16 发布，Apache 2.0，A3B 含义）：https://blog.buildfastwithai.com/qwen3-6-35b-a3b-review
34. 阿里云 Model Studio：qwen3.6-35b-a3b 模型信息（上下文上限、模态、能力）：https://help.aliyun.com/en/model-studio/qwen3-6-35b-a3b
35. Ollama 库：qwen3.5:9b（家族尺寸、多模态、上下文）：https://ollama.com/library/qwen3.5:9b
36. InsiderLLM：Qwen3.5-9B 8GB GPU 设置指南（各量化文件大小与 VRAM、适用场景）：https://insiderllm.com/pdfs/qwen-3-5-9b-setup-guide.pdf
37. HF//RADAR：Qwen3.5-9B GGUF（8.95B、262K/1.01M、Apache 2.0）：https://radar-huggingface.686f6c61.dev/models/interlinkarts-qwen3-5-9b-gguf
38. AceCloud：Qwen3.8-27B 指南（GGUF、VRAM、量化档位、llama.cpp）：https://acecloud.ai/blog/qwen3-8-27b-guide/
39. DevToolLab：Qwen3.8-27B VRAM 实测（Q4_K_M 128K 23.74GB、16GB 3-bit 64K、24GB Q4 128K）：https://devtoollab.com/blog/qwen3-8-27b-vram-requirements
40. Tokios 文档：Qwen3.8-27B（UD-Q4_K_M 16.564GB、视觉投影器 0.931GB、NVFP4/QAD/FP8/BF16 尺寸）：https://docs.tokios.com/zh/models/qwen3.8
41. HF GGUF：nari-labs/Qwen3.8-27B-NariQ-GGUF（3.0/2.5/2.0 bpw 文件大小、视觉投影器、上下文与显存）：http://www.shturl.cc/582441cd3327d45ad826263d205763d8

### 7.5 模型情报：Gemma 4

42. arXiv:2607.02770 Gemma 4 Technical Report（稠密 2.3B/4.5B/12B/31B + MoE 26B A3.8B、thinking mode、KV 缓存优化）：https://arxiv.org/pdf/2607.02770v1 ；HTML：https://arxiv.org/html/2607.02770v1
43. HF 模型卡：google/gemma-4-12B-it（E2B/E4B/12B/31B 参数、层数、上下文、模态、PLE 说明）：http://www.shturl.cc/e1665887b122d6ddc21c5fe2dbfebc0d
44. Gemma 4 社区站：规格表（31B/26B A4B/12B/E4B/E2B 参数、上下文、视觉/音频编码器）：https://gemmai4.com/features/
45. Gemma 4 社区站：下载与 Ollama tag（各尺寸文件区间、QAT 版本）：https://gemmai4.com/download/
46. HowAIWorks：Gemma 4 模型汇总（Apache 2.0、12B 加入日期、许可条款）：https://howaiworks.ai/models/gemma
47. ModelScope：google/gemma-4-31B（家族尺寸、模态、上下文、语言支持）：https://modelscope.cn/models/google/gemma-4-31B
48. QuelLLM：Gemma 4 本地 Ollama 显存参考（4-bit 各尺寸上限、音频/视频支持）：https://quelllm.fr/guide/gemma-4-en-local-ollama-installation-perfs
49. HF//RADAR：gemma-4-12B-it-qat-q4_0-gguf（Q4 7.2GB、KV 缓存随上下文增长、消费级 GPU 适配）：https://radar-huggingface.686f6c61.dev/models/asincole-gemma-4-12b-it-qat-q4_0-gguf

### 7.6 模型情报：图像 / 视频 / 超分 / MiniMax

50. HF：Qwen/Qwen-Image-2.1（7B DiT、RGBA、10 参考图、Qwen Research License）：http://www.shturl.cc/09b54cca0a85665ee3a4825758ec6117
51. Comfy.org：Qwen-Image 2.1 概览（7B MMDiT、2K 原生、开放权重）：https://comfy.org/qwen-image-2.1
52. Quantacloud：Qwen-Image 2.1 / 2.1-Turbo ComfyUI 文件（int8 7.26GB、BF16 14.23GB、Qwen3-VL 8B INT8 9.35GB、VAE 0.68GB、Turbo 发布日期）：https://quantacloud.net/guides/qwen-image-comfyui
53. ThunderCompute：Qwen Image Edit ComfyUI 各精度显存参考（BF16/FP8/Q8/Q4/Q3/Q2 文件与最低显存）：https://www.thundercompute.com/blog/qwen-image-edit-comfyui
54. HF：Qwen/Qwen-Image-Edit-2511（QwenImageEditPlusPipeline、Apache-2.0、文件分片大小）：http://www.shturl.cc/c27ace653478684dbb7e6ff1a161b6b4
55. ModelScope：Qwen/Qwen-Image-Edit-2511（一致性改进、LoRA 内置、工业设计、Apache 2.0）：https://modelscope.ai/models/Qwen/Qwen-Image-Edit-2511
56. Ostris：Qwen-Image-Edit-2511 规格（20B MMDiT + Qwen2.5-VL-7B、总参 28.85B、编码器 16.58GB BF16）：https://ostris.com/docs/ai-toolkit/models/qwen-image-edit-plus-2511
57. Made By Agents：Qwen-Image-Edit-2511 硬件与参数（20B 稠密、Apache-2.0、迭代改进）：https://www.madebyagents.com/models/qwen-image-edit-2511
58. ComfyUI 文档：SeedVR2 模型文件清单（7B FP16/FP8/INT8/MXFP8/NVFP4/Sharp 各版本大小）：https://docs.comfy.org/zh/tutorials/utility/seedvr2
59. SeedVR2 指南站：3B vs 7B（3B INT8 ~3.4GB 适用 8–12GB；7B 需 16–24GB；GGUF Q4/Q8 参考）：https://seedvr2.net/blog/seedvr2-3b-vs-7b-which-model
60. SeedVR2 指南站：GitHub 仓库映射（ByteDance-Seed/SeedVR Apache-2.0；Comfy-Org/SeedVR2 重打包；NumZ 社区节点）：https://seedvr2.net/seedvr2-github
61. SeedVR2 指南站：7B 模型指南（FP8 ~7.5GB、FP16 ~14GB、16–24GB 显存区间、3B 对比）：https://seedvr2.net/blog/seedvr2-7b-model-guide-2026
62. ComfyUI 教程：Wan2.2（TI2V-5B / I2V-A14B / Animate-14B 仓库与参数、社区 GGUF）：https://docs.comfy.org/tutorials/video/wan/wan2_2
63. Runpod：Wan 2.2 ComfyUI GPU 要求（14B FP8 24GB、5B 8GB 卸载、帧率/帧长/步数）：https://www.runpod.io/articles/guides/comfyui-wan-2-2
64. DEV Community：Wan 2.2 为最后本地开放权重版本（2.5/2.6/2.7/3.0 仅 API）：https://dev.to/kama0630cmyk/wan-22-is-still-the-last-open-weight-wan-you-can-run-locally-in-comfyui-3meg
65. Spheron：Wan 2.7 部署说明（API-only、无权重；2.2 720p FP8 显存需求）：https://www.spheron.network/blog/deploy-wan-2-7-gpu-cloud-ai-video-generation/
66. LTX Blog：2026 开源视频模型对比（Wan 2.2 27B MoE/5B、HunyuanVideo 1.5、许可与显存下限）：https://ltx.io/blog/best-open-source-video-generation-models
67. MiniMax 开放平台：本地运行与自托管 H3（H3-Base 768p 视频 + 立体声；许可证排除地区；开放/未开放组件）：https://platform.minimaxi.com/docs/guides/local-deploy-h3
68. ModelScope：MiniMax/MiniMax-H3（FL2VA / Ref2VA 输入规格；Context-IR / Base / Regenerate-2K 三阶段）：https://www.modelscope.ai/models/MiniMax/MiniMax-H3
69. HokAI：MiniMax H3 概览（社区量化 NVFP4→INT8；社区许可 2026-08-02 生效；排除美/欧/英/韩；云端 API 全球可用）：https://hokai.io/hub/models/minimax-h3
70. Spheron：MiniMax H3 GPU 云部署（开放权重、地区限制、768p、32kHz 立体声、最长 15s；与 Wan 2.2 对比）：https://www.spheron.network/blog/deploy-minimax-h3-gpu-cloud/
71. arXiv:2612.04263 SparkStreamer（H3 33B 流媒体生成加速；单张 RTX 5090 29.1GiB、6.6s 片段 126.7s）：https://arxiv.org/pdf/2612.04263
72. minimax-h3.com：H3 开源状态辨析（Context-IR 托管、Base 开放权重、Regenerate-2K 未开放；本地结果可能不及云端）：https://minimax-h3.com/blog/minimax-h3-local-vs-cloud

---

> 备注：本报告仅用于 Local AI Hub 项目内部设计参考；模型许可证与地区限制以各官方最新协议为准，部署前应逐条复核。
