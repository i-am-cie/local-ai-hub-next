# 使用指南

## 1. 安装与启动

```powershell
# Windows
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
local-ai-hub serve --port 8765
```

```bash
# macOS / Linux
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
local-ai-hub serve --port 8765
```

打开 <http://127.0.0.1:8765>。API 文档在 <http://127.0.0.1:8765/docs>（ReDoc 在 `/redoc`；Swagger UI/ReDoc 资源随包自托管，离线可用）。

> 运行时依赖：`fastapi`、`uvicorn[standard]`、`httpx`、`psutil`、`pyyaml`；不需要 Node.js，也不需要外部数据库服务（生命周期状态用用户数据目录下的单个 SQLite 文件持久化，模型目录、配置与缓存均为 JSON 文件）。

### 1.1 桌面端外观主题与顶栏（v0.12.1）

- 桌面应用默认 **深色模式**（黑底白字，与 v0.12.0 外观一致），可在 **顶栏右上角主题按钮** 一键切换深色 / 浅色（深色时显示「浅色模式」+ 太阳图标，浅色时显示「深色模式」+ 月亮图标），也可在 **「设置」页 →「外观主题」** 下拉选择；切换后当前窗口的侧栏、顶栏、全部页面、弹窗、徽标、表格、滚动条与自绘控件立即生效，无需重启。
- 选择保存在 `<data_dir>/lifecycle/settings.json` 的 `ui.theme`（`"dark"` 或 `"light"`，默认 `"dark"`），重启自动恢复；REST `GET/PUT /api/settings` 同样可读写并校验 `ui.theme`，非法值返回校验错误、文件中的损坏值回退为 `dark`。
- 左下角侧栏已精简为仅显示轻量版本号（如 `v0.12.1`）：简单 / 专业模式快捷开关移到顶栏（模式徽标 + 「简单 / 专业」分段按钮，行为与持久化不变）；模型目录版本、来源与最近更新时间合并为顶栏的目录胶囊，悬停即可查看完整信息并跳转「在线更新」页。
- 浅色主题下档位徽标（`tiers.json` 的 `#34d399/#38bdf8/#f59e0b/#f43f5e`）自动映射为深色可读等价（`#0c7a54/#0b7bb0/#a35a00/#c62a4d`），正文、次要文字与各语义色均满足 WCAG AA 对比度。

## 2. 控制台五个页面

### 2.1 总览

- **Hero**：本机 GPU、显存、内存、CPU、目录版本。
- **仪表盘**：显存总量、内存总量、可用磁盘（按模型实际所在盘 `model_disk` 展示，取不到才回退数据盘；上限随本机容量自适应）。
- **统计卡**：本机已匹配模型数、目录模型数、最高档位覆盖、目录版本。
- **四档位速览**：轻松 / 中等 / 吃力 / 榨干，点击任一卡片进入方案；卡片上的压力条标注为「档位固有压力」（按档位预算推导，不是本机实测负载；API 字段 `pressure_label` / `pressure_basis=tier_budget`）；写盘徽标按当前机器与模型实际适配动态显示——只有启用 SSD 流式/页面文件时才标 **「可能写入磁盘」**（`may_write_disk`），显存不足但内存可承载时标 **「内存卸载 · 不写盘」**（`memory_offload`），全量驻留不显示徽标。
- **目录过期提示**：目录 `updated_at` 距当前超过 180 天时，总览与推荐区显示「目录已过期」，目录未过期时 `badge: new` 也不能让超过 6 个月窗口的旧 release 变 NEW（仅 release 缺失/非法时兜底）；目录时间由 `/api/v1/catalog` 与 `/api/v1/recommendations/new` 的 `age_days / stale / stale_after_days` 提供。
- **本机模型资产 / 新模型推荐 / 本机工具链**。

首次打开若从未扫描过，会自动触发一次只读扫描（约 0.2–0.6 秒）。

### 2.2 四档位方案

顶部四个 tab 切换档位，每个档位展示：

- 策略、风险、耗时、覆盖品类数、方案体积、待下载体积、本机就绪数；顶部显示规划基准（「按总内存规划」与「判定基于 X 盘」）；
- 逐品类卡片：首选模型、量化、运行时、许可证、fit 说明（工作集 / 可用内存 / 显存 / 内存卸载 / SSD 流式）、本机命中路径、备选与未入选原因；fit 的全部警告换行展示；
- 空品类卡片优先显示后端根据真实原因生成的说明（目录里没有该品类、只有未安装的本机专属条目、当前档位无候选或候选 fit 不满足），最高档不会再提示「切换到更高档位」；
- 「启动命令」按钮：弹窗展示可复制命令（不自动执行）；顶部还提供「复制本档全部命令」按钮（仅汇总当前档位各品类首选命令）；
- 「来源」按钮：打开模型的上游页面；
- **榨干档专属**：页面底部「本机全资产上阵」列出所有已命中的本机模型及各自命令；
- 页面顶部明确提示已知限制：本版仅支持 NVIDIA CUDA、AMD/Intel 按 CPU 模式规划、多 GPU 只取显存最大的一张；
- ComfyUI 品类不再随包附带空节点工作流 JSON，命令中会显示「工作流 `<id>`：需自备工作流（在 ComfyUI 中按模型说明导入或搭建后运行）」，需要用户在 ComfyUI 里准备节点图。

### 2.3 模型目录

- 分类 chip：全部 / 文本 / 图像 / 视频 / 语音 / 超分 / 3D；
- 搜索框：对名称、厂商、量化、描述、标签做多关键词 AND 过滤；
- 「只看本机已有」开关；
- 模型卡片：本机/NEW/仅本机权重/fit 徽标（遍历全部档位标签取最佳 fit，并标注「按 X 档最佳评估」与逐档 `fit_by_tier`，同时展示全部 fit 警告）、四档适配矩阵（轻松/中等/吃力/榨干各自 fit）、关键参数、3 条亮点、质量/速度分（界面明确标注为「编辑打分」，非厂商实测）、启动命令与来源；
- 带 `local_match` 的本机专属条目在未命中时显示「仅本机权重」，不会进入档位首选或下载量；5 个 Ollama 条目声明了 `downloadable: true` 并可按 `model:tag` 命中本机 manifest，未安装时仍可下载。

### 2.4 本机扫描

- 顶部「模型与工具目录配置」表单：填写模型根目录（每行一个，最多 16 个，目录必须已存在，支持 `~` 路径）、ComfyUI / llama.cpp / 工具根目录（也必须已存在），点击「保存并重扫」写入 `local_overrides.json`、热重载配置并立即重新扫描；已由环境变量指定的字段会提示覆盖关系；API 可传 `rescan:false` 拆分为仅保存；
- 显示扫描单元数、总体积、命中目录的模型数、未匹配组件数；结果超过单次 800 项上限时按体积保留最大的 800 项并标注「结果已截断」；扫描默认最长 20 秒，超时会返回已发现结果并标注 `timed_out` 与 `truncated_reason=deadline`，根目录超过 16 个或条目超过 800 个分别标注 `root_limit` / `item_limit`（不再误报超时）；
- 首次使用（从未扫描）时总览会提示先在本页配置模型根目录或设置 `LAH_MODEL_ROOTS`；
- 「已命中目录的模型」：模型名、匹配文件路径、体积；
- 「未匹配的模型文件 / 组件」：列出 LoRA、VAE、文本编码器、旧模型等未归入目录条目的资产；
- 点击「开始扫描」重新扫描（只读，不修改/移动/删除任何文件）。

### 2.5 在线更新

- **Supabase 配置**：填写 Supabase Project URL 与 **publishable / anon key**（只读；新版 `sb_public_…` 与旧版 JWT anon key 都可用，绝不填 secret key）；key 保存后不回显；
- 只修改「应用启动时自动检查更新」开关时可以留空 URL/Key（沿用已保存配置）；勾选「清除已保存的 Anon Key」可显式删除本地保存的 key；勾选「清除已保存的 URL」可显式清空 URL（若同时填写新 URL 会被拒绝并返回 422）；
- 「保存配置」写入 `~/.local-ai-hub/settings.json`；Supabase URL 会校验端口：格式非法或尾随冒号直接拒绝，远程主机只接受默认 HTTPS 端口 443（或缺省），localhost 可带任意合法端口；
- **在线更新来源与定时同步（v0.12.0）**：选择优先源（Supabase / GitHub）、是否「主源失败时回退另一个源」、后台轮询分钟数（0 关闭，默认 30）、GitHub 目录源（启用、仓库 / 分支 / 路径、raw `catalog.json` 直链、Release 资产名）；「保存在线更新配置」→ `PUT /api/v1/settings/online` 并热重配轮询线程；「测试 Supabase 连接」「测试 GitHub 连接」→ `POST /api/v1/catalog/test`（只拉取校验不写入）；「恢复内置目录」→ `DELETE /api/v1/catalog/remote`；
- **立即同步**：同步来源可选「自动（按优先源 + 回退）」「仅 Supabase」「仅 GitHub」，调用 `POST /api/v1/catalog/sync`（可带 `force`、`source`），结果显示 `updated / up_to_date / stale / invalid / error / not_configured`、来源类型、是否内容变化刷新、是否使用回退源、尝试来源、变更摘要 `changes` 与各源 attempts；同步成功后即使界面刷新失败，同步结果也不会被覆盖为失败；状态卡显示当前生效目录来源（内置 / Supabase / GitHub）、优先源 / 回退、轮询运行状态、GitHub 目录源配置、最后同步时间 / 版本 / 错误；
- **软件本体更新（v0.12.0）**：同一页下方「软件本体更新」卡片显示当前版本、最新可用版本、来源（GitHub Releases / Supabase `app_release`）、发布时间、下载大小、SHA-256 校验状态与更新说明；「检查软件更新」→ `POST /api/v1/app-update/check`（双源都查，本地版本更高不算可更新）；「下载更新」→ `POST /api/v1/app-update/download`（仅 https + 白名单主机 + SHA-256 校验，保存到 `<data_dir>/updates`）；「安装并重启」→ `POST /api/v1/app-update/install`（必须确认；远端无 SHA-256 时需二次确认 `allow_unverified`；打包版仅通过 `apply_update.bat` 在退出后替换，不覆盖运行中的 EXE）；「打开 Release 页面」「打开保存位置」；主窗口顶栏在发现新版本时显示可关闭横幅（启动非阻塞检查，失败静默），设置页「关于」卡片也有「检查软件更新」与「前往「在线更新」页」；
- 下方「值得升级的新模型」列出未安装、硬件可跑的新模型以及可替换的旧模型；更新目录后匹配 / 扫描 / 推荐缓存立即刷新。

## 3. 命令行

```text
local-ai-hub [-h] [--version] [--data-dir DATA_DIR] <command> ...
```

> `--data-dir` 是全局参数，放在子命令前或后都可以，例如 `local-ai-hub --data-dir .local-ai-hub-dev tiers` 或 `local-ai-hub scan --data-dir .local-ai-hub-dev`。

| 命令 | 作用 | 常用参数 |
| --- | --- | --- |
| `serve` | 启动 Web 服务与控制台（默认后台扫描一次本机模型，`--no-scan` 关闭） | `--host` `--port` `--log-level` `--scan/--no-scan` `--allow-host` `--token` |
| `doctor` | 检测硬件与工具链 | `--json` |
| `scan` | 扫描本机模型目录并匹配目录（写入 `scan_cache.json`，`--roots` 也持久化并会覆盖全量扫描缓存）；文本输出打印实际生效根目录、来源与所在盘可用空间 | `--json` `--roots ~/models E:\llm\models` |
| `tiers` | 输出四档位方案（含规划基准与每条 fit 警告） | `--tier easy\|balanced\|hard\|extreme` `--json` |
| `models` | 列出/搜索目录 | `--category` `--query` `--tier easy\|balanced\|hard\|extreme` `--installed-only` `--json` |
| `sync` | 拉取目录（v0.12.0 起按「优先源 + 回退源」尝试 Supabase / GitHub，离线回退内置目录） | `--force` `--source auto\|supabase\|github` `--json` |
| `catalog` | 目录在线更新管理：`status`（当前来源 / 版本 / 轮询状态）、`test [--source auto\|supabase\|github]`（测试源连接，不写入）、`sync [--source …] [--force]`、`reset`（恢复内置目录） | `--json` |
| `update` | 软件本体更新（v0.12.0）：`status`、`check [--source auto\|supabase\|github]`、`download [--output DIR]`（仅 https + SHA-256 校验）、`install --confirm [--allow-unverified] [--no-launch]`（未提供 SHA-256 时需 `--allow-unverified`；打包版退出后替换，不覆盖运行中的 EXE） | `--json` |
| `export` | 导出 JSON 方案（默认脱敏） | `--output` `--scan` `--raw` |

示例：

```bash
# 查看本机硬件
local-ai-hub doctor

# 扫描并只看汇总
local-ai-hub scan

# 导出方案给同事/排错（默认脱敏；需要完整本机路径时加 --raw）
local-ai-hub export --scan --output plan.json

# 只看榨干档 JSON
local-ai-hub tiers --tier extreme --json
```

## 4. 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `LAH_DATA_DIR` | `~/.local-ai-hub` | 运行时数据目录 |
| `LAH_MODEL_ROOTS` | 空 | 追加扫描根目录，仅按 `os.pathsep` 分隔（Windows `;`，POSIX `:`）；支持 `~` 路径，扫描前会展开 |
| `COMFYUI_DIR` / `COMFYUI_MODELS_DIR` | 自动探测/用户目录 | ComfyUI 根目录 / models 目录（支持 `~` 展开） |
| `LLAMA_CPP_DIR` | 自动探测 | llama.cpp 可执行文件目录，同时用于解析目录里的 `{LLAMA_CPP_DIR}` 占位符 |
| `LAH_TOOLS_ROOT` | 空 | 解析目录里的 `{TOOLS_ROOT}` 占位符（如启动脚本、TTS/3D 工具目录）；未设置时使用 `local_overrides.json` 的 `tools_root` |
| `LAH_API_TOKEN` | 空 | 等价于 `serve --token`；设置后除 `/api/health` 外的 `/api/*` 需携带 `Authorization: Bearer <token>` 或 `X-API-Token` 请求头（不接受 cookie） |
| `LAH_LOG_LEVEL` | `INFO` | 包级日志级别（`DEBUG/INFO/WARNING/ERROR` 等）；探测降级、启动扫描、同步结果与错误都会写入日志，`sync_status` 同时暴露 `last_error` |
| `SUPABASE_URL` | 空 | Supabase 项目 URL（优先于设置文件） |
| `SUPABASE_ANON_KEY` | 空 | 只读 anon key（也兼容 `SUPABASE_KEY`） |
| `SUPABASE_TABLE` | `model_catalog` | 目录表名 |
| `SUPABASE_CATALOG_ID` | `latest` | 目录行 id |
| `SUPABASE_AUTO_SYNC` | 空 | `true/1/yes` 时应用启动自动同步一次远程目录（失败不阻塞启动）；`online.auto_sync` 优先于该变量 |
| `SUPABASE_SECRET_KEY` / `SUPABASE_SERVICE_ROLE_KEY` | 空 | 仅发布脚本读取（`publish_catalog.py` / `publish_release.py`）；新版 Supabase 用 `sb_secret_…`，绝不放进客户端或 Git |
| `LAH_CATALOG_PRIORITY` / `LAH_CATALOG_FALLBACK` / `LAH_CATALOG_POLL_MINUTES` / `LAH_CATALOG_AUTO_SYNC` | 空 | v0.12.0：覆盖 `online` 优先源（`supabase` / `github`）、回退开关、轮询分钟（0 关闭）、启动自动同步 |
| `LAH_GITHUB_CATALOG_ENABLED` / `LAH_GITHUB_REPO` / `LAH_GITHUB_BRANCH` / `LAH_GITHUB_CATALOG_PATH` / `LAH_GITHUB_CATALOG_URL` / `LAH_GITHUB_RELEASE_ASSET` | 空 | v0.12.0：GitHub 目录源覆盖（启用 / 仓库 / 分支 / 路径 / raw 直链 / Release 资产名） |
| `LAH_APP_UPDATE_AUTO_CHECK` / `LAH_APP_UPDATE_USE_SUPABASE` / `LAH_APP_UPDATE_USE_GITHUB` / `LAH_APP_UPDATE_REPO` / `LAH_APP_UPDATE_TABLE` / `LAH_APP_UPDATE_CHANNEL` | 空 | v0.12.0：软件本体更新检查覆盖（启动自动检查 / 启用 Supabase / 启用 GitHub / GitHub 仓库 / 表名 / 渠道） |
| `LAH_ALLOW_CUSTOM_GITHUB` / `LAH_ALLOW_CUSTOM_UPDATE_HOST` | 空 | 设为 `1` 才允许自建 GitHub 目录镜像 / 自定义更新下载主机（默认仅 GitHub 域与 `*.supabase.co`） |
| `LAH_DISABLE_NETWORK` | 空 | `1/true` 时禁止所有外呼（Supabase / GitHub 目录源与软件更新检查、下载均拒绝；CI 默认开启） |

本机专属路径推荐写到 `~/.local-ai-hub/local_overrides.json`（示例见 [`examples/local_overrides.example.json`](../examples/local_overrides.example.json)），支持 `model_roots`（数组）、`comfyui_dir`、`llama_cpp_dir`、`tools_root`、可选的 `python_exe`（覆盖启动命令 `{PYTHON}`，等价环境变量 `LAH_PYTHON` 优先），以及可选的 `local_match`（`{"<model-id>": ["my-file.gguf"]}`，整体覆盖该模型的目录匹配 patterns，适配不同文件名/量化版本）；也可在控制台「本机扫描 → 模型与工具目录配置」保存并热重载；源码与内置目录数据不包含任何作者机器盘符路径。

> 内存缓存与进程内锁只对单进程有效，多 worker 部署不支持缓存共享，请保持单 worker（`--workers 1`）；终端多开时如需共享最新状态请以 API/文件缓存为准。损坏的 `settings.json`（含非 UTF-8 字节、顶层非对象或 `supabase` 节点不是对象）会按默认值降级并记录 warning，不会导致服务无法启动；损坏的 `scan_cache.json` 会改名为 `scan_cache.json.corrupt` 并置空，不阻塞启动，只有开启自动扫描（`serve` 默认/`auto_scan=True`）时才会在后台重扫，`serve --no-scan` 保持不扫描；`local_overrides.json` 损坏（含非 UTF-8 字节）时读取按空覆盖降级但 `/api/v1/settings/roots` 返回 `config_error`，保存会被 422 拒绝且不会覆盖原文件，扫描进行中保存返回 409 且不落盘；`remote_catalog.json` 损坏或非 UTF-8 时记录 warning 并按无远程缓存启动。

示例（PowerShell）：

```powershell
$env:LAH_MODEL_ROOTS = "~/models;E:\llm\models"
$env:LAH_TOOLS_ROOT = "D:\llm"
$env:SUPABASE_URL = "https://xxxxx.supabase.co"
$env:SUPABASE_ANON_KEY = "eyJhbGciOi..."
local-ai-hub scan
local-ai-hub sync
local-ai-hub catalog reset
```

## 5. HTTP API 调用示例

```bash
# 健康检查
curl http://127.0.0.1:8765/api/health

# 四档位
curl http://127.0.0.1:8765/api/v1/tiers/extreme

# 只搜索本机已安装的视频/图像模型
curl "http://127.0.0.1:8765/api/v1/models?installed_only=true&category=image&q=qwen"

# 触发扫描（写接口必须带同源 Origin；HTTP 带 roots 时为预览不覆盖缓存，roots:[] 返回 422）
curl -X POST http://127.0.0.1:8765/api/v1/local-models/scan \
  -H "Origin: http://127.0.0.1:8765" -H "Content-Type: application/json" -d "{}"

# 本机资产摘要默认省略 items；需要完整明细时显式加 include_items=true
curl "http://127.0.0.1:8765/api/v1/local-models?include_items=true"

# 在线同步
curl -X POST http://127.0.0.1:8765/api/v1/catalog/sync -H "Origin: http://127.0.0.1:8765"

# 保存 Supabase 配置（只改 auto_sync 时 url/anon_key 可省略；清除 key 用 clear_anon_key:true，清除 URL 用 clear_url:true，二者不可与新值同时提交）
curl -X PUT http://127.0.0.1:8765/api/v1/settings/supabase \
  -H "Origin: http://127.0.0.1:8765" -H "Content-Type: application/json" \
  -d '{"url":"https://xxxxx.supabase.co","anon_key":"eyJ...","auto_sync":true}'

# 保存模型/工具目录配置并热重载重扫（目录必须已存在；空字符串清除可选项；省略字段保持原值；rescan:false 可只保存不重扫）
curl -X PUT http://127.0.0.1:8765/api/v1/settings/roots \
  -H "Origin: http://127.0.0.1:8765" -H "Content-Type: application/json" \
  -d '{"model_roots":["D:\\models"],"comfyui_dir":"D:\\ComfyUI","llama_cpp_dir":"D:\\llama.cpp"}'

# 若启动时设置了 --token / LAH_API_TOKEN，所有 /api/*（/api/health 除外）需附加令牌头
curl -H "Authorization: Bearer <token>" http://127.0.0.1:8765/api/v1/dashboard
```

PowerShell：

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8765/api/v1/local-models/scan `
  -Headers @{ Origin = 'http://127.0.0.1:8765' } -ContentType 'application/json' -Body '{}'
```

## 6. 四档位怎么选

| 场景 | 建议档位 |
| --- | --- |
| 边开会/写文档边用，要求秒回 | 轻松 |
| 日常问答、代码辅助、SDXL 出图 | 中等 |
| 做 AI 漫剧/短片：27B 文本、Qwen-Image、Wan 视频、SeedVR2 超分、3D | 吃力（先把后台关干净） |
| 离线长任务、愿意等十几分钟换最强效果 | 榨干（按实际硬件可能需 SSD 流式，按阶段串行，先看风险提示） |

**榨干档的正确打开方式**

1. 注意：榨干档不再一律标注写盘——界面会根据当前机器与模型实际适配说明资源模式。8GB/16GB 参考机上仅超出显存+内存的模型（如 Qwen4 文本生成）启用 SSD 流式并标注「可能写入磁盘」；图像/编辑、视频、3D 等显存不足但内存可承载的模型只走内存卸载、不写盘；16GB/32GB 等可全量驻留的机器不显示写盘徽标也不会出现页面文件预算。需要流式时再按原方案把页面文件设在装有模型的 NVMe 盘（初始 32GB / 最大 64GB），保证该盘剩余 ≥ 60GB；如担心 SSD 写入量，可改用中等档或显存+内存足够的机器全量驻留；
2. 关闭浏览器硬件加速、游戏、录屏、其他 ComfyUI / llama-server 实例；
3. 文本：`powershell -ExecutionPolicy Bypass -File {TOOLS_ROOT}/start-llama-server.ps1`（按你配置的 `LAH_TOOLS_ROOT` 展开），确认 `http://127.0.0.1:8081/health` 返回 200、`/props` 的 `model_alias` 为 `qwen4-35b`；客户端地址 `http://127.0.0.1:8081/v1`；
4. 图像 / 图像编辑 / 视频 / 3D：一次只开一个 ComfyUI 工作流，用完释放显存再切下一个；
5. 超分：960×540 ×2 → 1920×1080 优先 SeedVR2；追求速度用 RelayVSR；单图 4× 用 RealESRGAN/UltraSharp；最后用 RIFE 4.7 补帧；
6. 语音：IndexTTS 2.5 与 CosyVoice3 不要同时加载；转写优先 faster-whisper small（快），精修字幕用 medium。

## 7. 故障排查

> 桌面端的「用户手册」「故障排查」入口与诊断导出、Issue 反馈模板位置见 [`USER_GUIDE.md`](USER_GUIDE.md) 的「获取帮助与故障排查」一节。

| 现象 | 原因与处理 |
| --- | --- |
| 首页显示「无法连接到 Local AI Hub 服务」 | 服务未启动或端口被占用；重新运行 `local-ai-hub serve`，检查 `--port` |
| 扫描结果为空 | 模型不在默认根目录；在控制台「本机扫描 → 模型与工具目录配置」保存模型根目录（或手写 `local_overrides.json` 的 `model_roots`），也可用 `LAH_MODEL_ROOTS` / `local-ai-hub scan --roots ...` 指定（CLI 会落盘缓存，并在空结果时打印配置提示） |
| 某些模型没被识别 | 文件名与 `local_match.patterns` 不一致，或缺少某个配套文件（如 `mmproj`）；运行 `local-ai-hub scan --json` 查看未匹配项 |
| 本机有 8GB 显存但识别成 8.0GB / 15.7GB 内存 | 正常：显存/MiB 与内存 GiB 换算后的真实值；低配警告阈值已按 7.5GB / 15GB 放宽 |
| `local-ai-hub sync` 返回 `not_configured` | 未设置 `SUPABASE_URL` 与 `SUPABASE_ANON_KEY`，或设置文件里没有保存 |
| 同步返回 `error`：表不存在 | 在 Supabase SQL Editor 执行 `scripts/supabase_schema.sql` |
| 同步返回 `error`：没有 id='latest' 的记录 | 先运行 `python scripts/publish_catalog.py` 发布目录 |
| 同步返回 `stale` | 远程版本号没有提高；更新 `model_catalog.json` 的 `version` 后重新发布 |
| 同步返回 `invalid` | 远程 payload 缺字段/重复 id/未知分类/可选字段类型错误或 `source_url` 不是受信任 HTTPS；先本地 `validate_catalog` 检查；具体失败原因可用 `local-ai-hub sync --json` 或 `sync_status().last_error` 查看 |
| 服务启动配置损坏 | `settings.json` 顶层非对象、非 UTF-8 或 `supabase` 节点非对象会自动归一为默认值并记录 warning；如仍异常，可用 `LAH_LOG_LEVEL=DEBUG` 查看探针/同步错误日志 |
| 榨干档跑 Qwen4 很慢 / 提示写入磁盘 | 仅在模型实际启用 SSD 流式时才会出现该提示（8GB/16GB 参考机通常是 Qwen4 文本生成；图像/视频/3D 走内存卸载不写盘）。确认模型在 NVMe SSD（低速 QLC/机械盘会明显降速）、`ncmoe=38`、`-c 131072` 与启动脚本一致；若不想写盘可降到中等档，或使用显存+内存足够全量驻留的机器（16GB/32GB 榨干档不显示写盘徽标） |
| ComfyUI 报 OOM | 关掉 llama-server/浏览器硬件加速；降低分辨率/帧数；把 `ram_offload` 类工作流分阶段执行 |
| Qwen4 传图报 `image input is not supported` | 启动时缺少 `--mmproj`；用 `start-llama-server.ps1` 默认参数即可 |
| 端口 8080 被占 | Qwen4 条目默认用 8081；ComfyUI 默认 8188 |
| HTTP 写请求返回 403 | 写请求必须带与请求 `Host` 同源（netloc 一致、主机名在允许列表）的 `Origin/Referer`；不要从其他网页跨域调用。CLI/curl 写接口也需带 `Origin: http://127.0.0.1:8765`；带 `Sec-Fetch-Site: cross-site` 的浏览器请求一律 403 |
| HTTP 返回 401 API token required | 服务启动时设置了 `--token` / `LAH_API_TOKEN`；API 请求加 `Authorization: Bearer <token>` 或 `X-API-Token: <token>`，浏览器控制台可打开一次 `http://host:8765/#token=<token>` 写入会话 |
| HTTP 扫描返回 403 | `roots` 必须是已配置模型根目录（`local_overrides.json` / `LAH_MODEL_ROOTS`）的子路径；CLI `--roots` 不受此限 |
| HTTP 返回 400 Invalid host | 通过非回环 Host 访问但该 Host 不在 `--allow-host` 列表，或 `--allow-host` 传了 `*`/通配模式被拒；启动时只填明确的局域网 IP/主机名（可重复 `--allow-host`），或改用 `http://127.0.0.1:8765` 或 `http://[::1]:8765`（IPv6 回环已支持） |
| 局域网访问时写接口可用但暴露了本机路径 / 担心局域网伪造 Host | `--allow-host` 只校验请求自带的 Host 头，不是访问控制，局域网客户端可伪造 Host/Origin；请只在可信局域网使用并启用 `--token`，不要映射到公网。GET 仍返回本机模型/工具链路径（可能含用户名） |
| 总览「可用磁盘」或档位规划盘符不对 | 总览仪表优先显示 `model_disk`（判定盘）；未配置模型目录时先按用户目录所在盘，再退回最大空闲盘，界面与 `planning_basis.disk_note` 会写明。如需固定判定盘，在 `local_overrides.json` 写 `model_roots` 或设 `LAH_MODEL_ROOTS` |

## 8. 数据与隐私

- 运行时文件只在 `~/.local-ai-hub/`（或 `--data-dir`）；`settings.json` 原子写入并在 POSIX 下设为 `0600`；
- 不上传本机扫描结果；`/api/v1/hardware` 与 `/api/v1/dashboard` 不返回主机名；
- 不启用通配 CORS；写接口强制校验同源 Origin/Referer，带 `Sec-Fetch-Site: cross-site` 的 `/api/*` 请求直接 403，防任意网页操控本地服务或触发昂贵探针；`--allow-host` 只接受明确主机名/IP（仅 Host 头校验，不是访问控制），非回环绑定推荐配合 `--token` / `LAH_API_TOKEN`；非 `/static/` 响应带 `Cache-Control: no-store`；
- 非回环（`--host` + `--allow-host`）模式下 GET 仍会返回本机绝对路径（可能含系统用户名），请只在可信局域网使用；
- `export` 默认脱敏（主机名置空；任意盘符、任意挂载点 POSIX 路径、UNC 路径统一替换为 basename；用户主目录 `C:\Users\<name>`、`/Users/<name>`、`/home/<name>` 替换为 `<用户目录>`，不会残留 Windows 用户名；按 token 分类的路径扫描器保留中文斜杠描述如「轻松 / 中等 / 吃力 / 榨干」「图像 / 视频 / 3D」，同时处理包含空格/引号/括号/逗号/中文的路径及紧贴中文的 `位于D:/...`；`llama_cpp_dir / comfyui_roots / tools_root / disk_mount / mount` 等字段仅留 basename、`<用户目录>` 或盘符/共享名；URL 与比例不误伤；体积与档位信息保留）；不要随意加 `--raw` 分享含本机路径的完整 JSON；
- 模型许可证以各自模型卡为准，特别是 MiniMax H3（地区限制）与 Gemma 4（以模型卡为准）。