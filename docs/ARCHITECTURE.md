# 架构设计

Local AI Hub 是一个**单进程、以本机文件与 SQLite 为主（不依赖外部数据库，可选自建反馈服务）、前后端分离（同源托管）** 的本地 AI 配置管家。它不负责下载大模型，也不代替 ComfyUI / llama.cpp 推理；它负责把「机器能力、本机资产、模型目录、四档位方案、在线更新」五件事统一到一个可验证的数据模型里；v0.22.0 起另含**问题反馈与建议中心**（默认本机 SQLite 离线可用，可选自建反馈服务与 QQ/微信绑定，详见第 12 节）。

## 1. 设计目标与非目标

**目标**

1. 5 秒内回答：「我这台 8GB 显存 / 16GB 内存的机器，轻松 / 中等 / 吃力 / 榨干四档分别跑什么？」
2. 只读识别本机已装权重（ComfyUI、GGUF、HF、TTS/ASR、3D），已装的优先复用，不重复下载。
3. 模型目录是可在线热更新的数据（Supabase/PostgREST），版本只进不退、坏数据不落地。
4. 用一条命令启动深色控制台与 HTTP API；测试全离线可跑。

**非目标（首期不承担）**

- 不做多用户聊天/RAG 平台（Open WebUI 的定位）。
- 不自动下载、移动或删除权重（AMM 的 `install` 能力不放进客户端）。
- 不做模型推理调度器；只生成配置与启动命令，实际执行交给 llama.cpp / ComfyUI / Ollama / 项目脚本。
- 不收集遥测、不上传本机路径或模型列表。

## 2. 竞品对照与取舍

完整调研见 [`research-amm-openwebui.md`](research-amm-openwebui.md)，这里只列架构层的取舍：

| 维度 | AMM (AI Model Manager) | Open WebUI | Local AI Hub |
| --- | --- | --- | --- |
| 核心定位 | CLI 模型清单/downloader | 自托管 AI 对话与 RAG 平台 | 本地 AI 配置与模型目录管家 |
| 技术栈 | Python CLI + `amm.json` + wget | SvelteKit 5 + FastAPI + SQLAlchemy 2 + SQLite/PG | FastAPI + 原生 JS 深色控制台 + JSON 目录 |
| 清单驱动 | ✅ `amm.json` | ❌（数据库存配置） | ✅ `model_catalog.json`（数据与代码分离） |
| 硬件适配 | ❌ | ❌（偏 serving） | ✅ GPU/内存/磁盘画像 + 四档位 fit |
| 在线更新 | ❌ | 应用/容器镜像升级 | ✅ Supabase / GitHub 双源目录快照（优先 + 回退 + 定时轮询，版本防回滚、同版本内容变化刷新）+ 软件本体更新（Supabase `app_release` / GitHub Releases，https + SHA-256 校验，确认后安装） |
| 插件机制 | ❌ | ✅ Pipe/Filter/Action/Tool + Valves | 预留 `deploy` / `workbench` 扩展位，首期不引入动态插件 |
| 存储 | 本地文件 | SQLite / PostgreSQL / PGVector | 本地 JSON（settings / 缓存）+ 本机 SQLite（生命周期状态 `local_ai_hub.db` + 反馈中心 `feedback.db`）+ Supabase 只读（可选自建反馈服务不在本机进程内运行） |

## 3. 总体架构

```mermaid
flowchart LR
    subgraph Client[浏览器 / CLI / 外部脚本]
        UI[深色控制台<br/>static/index.html + app.js]
        CLI[local-ai-hub CLI]
        API_C[HTTP 客户端]
    end

    subgraph App[FastAPI 单进程 local_ai_hub]
        API[api.py<br/>REST /api/v1/*]
        SVC[service.py<br/>HubService 聚合]
        HW[hardware.py<br/>硬件 & 工具链探针]
        CAT[catalog.py<br/>ModelCatalog 校验/查询]
        TIER[tiers.py<br/>四档位预算 & fit]
        SCAN[scanner.py<br/>只读扫描 & local_match]
        SYNC[supabase_sync.py<br/>PostgREST 拉取/缓存/防回滚]
        ONLINE[online_update.py<br/>双源目录/回退/轮询]
        APPUP[app_update.py<br/>软件更新检查/下载校验/安装计划]
    end

    subgraph Data[数据与外部]
        CATJSON[(data/model_catalog.json)]
        TIERJSON[(data/tiers.json)]
        RUNTIME[(~/.local-ai-hub/<br/>settings / scan_cache / remote_catalog / app_update_state / updates)]
        SUPA[(Supabase<br/>public.model_catalog / public.app_release)]
        GH[(GitHub<br/>raw catalog.json / Releases)]
        LOCAL[(本机模型目录<br/>ComfyUI / GGUF / TTS / ASR / 3D)]
        TOOLS[llama.cpp / ComfyUI / CUDA / Ollama]
    end

    UI --> API
    CLI --> SVC
    API_C --> API
    API --> SVC
    SVC --> HW --> TOOLS
    SVC --> CAT --> CATJSON
    SVC --> TIER --> TIERJSON
    SVC --> SCAN --> LOCAL
    SVC --> SYNC --> SUPA
    SVC --> ONLINE
    ONLINE --> SYNC
    ONLINE --> GH
    ONLINE --> RUNTIME
    SVC --> APPUP
    APPUP --> SUPA
    APPUP --> GH
    APPUP --> RUNTIME
    SVC --> RUNTIME
    SYNC --> RUNTIME
    SCAN --> RUNTIME
```

### 目录职责

```text
src/local_ai_hub/
├── config.py          # AppPaths、路径解析、环境变量（LAH_DATA_DIR 等）
├── catalog.py         # Catalog 数据校验、模型查询、远端快照替换
├── hardware.py        # nvidia-smi 解析、CPU/内存/磁盘、工具链探测
├── tiers.py           # 四档位配置加载、fit 算法、启动命令生成
├── scanner.py         # 默认根目录、只读扫描、local_match 匹配
├── supabase_sync.py   # SupabaseConfig、PostgREST Client、缓存、apply_snapshot、content_digest、supabase_auth_headers（新旧 key）
├── online_update.py   # v0.12.0：online 配置校验/环境变量、GitHubCatalogClient、双源探测、CatalogPoller 去抖轮询
├── app_update.py      # v0.12.0：版本比较、SupabaseReleaseClient、GitHub Release 解析、https 下载与 SHA-256 校验、安装计划 / apply_update.bat
├── service.py         # HubService：聚合上述所有模块并做缓存、双源同步 / 轮询 / 软件更新门面
├── api.py             # FastAPI 路由与静态文件
├── cli.py             # serve / doctor / scan / tiers / models / sync / catalog / update / export
├── py.typed           # PEP 561 类型标记（随包分发）
├── data/
│   ├── model_catalog.json   # 29 个模型 / 25 个 family（2026-12-18 v11；5 个 Ollama 条目可下载且带 local_match；ComfyUI 工作流需自备）
│   └── tiers.json           # 四档位预算、偏好与警告
└── static/
    ├── index.html
    ├── styles.css
    └── app.js
```

## 4. 核心数据流

### 4.1 启动

1. `AppPaths.resolve()` 确定包目录、`~/.local-ai-hub/`（或 `LAH_DATA_DIR`）与静态资源目录。
2. `HubService.__init__` 加载并校验 `model_catalog.json` 与 `tiers.json`。
3. 若 `remote_catalog.json` 存在且版本高于内置目录，自动应用（启动即吃到上次同步的新目录；`apply_snapshot(..., force=True, persist_cache=False)` 不会在每次启动时重写缓存文件）；若配置开启 `auto_sync`（`settings.json` 或 `SUPABASE_AUTO_SYNC=true`），启动时在后台守护线程中尝试一次远程同步，失败不阻塞启动；`HubService(auto_scan=True)`（`serve` 默认开启，`--no-scan` 关闭）在 `scan_cache.json` 缺失或损坏时于后台线程扫描一次，不阻塞启动，`wait_for_auto_scan()` 供退出时短暂等待收尾；`scan_cache.json` 损坏、缺 `schema_version` 或结构不合法时 `load_scan_cache` 返回 `None`，构造阶段仅将该文件原子改名为 `scan_cache.json.corrupt` 并置空内存缓存（不会同步重扫，`auto_scan=False`/`--no-scan` 时即使缓存损坏也不阻塞启动），只有 `auto_scan=True` 才启动后台重建，避免请求时 500。
4. `serve` 启动 FastAPI；控制台加载后并发请求 `/api/v1/dashboard`、`/api/v1/tiers`、`/api/v1/catalog/status`。硬件与环境探测各自有 single-flight 锁（`_hardware_probe_lock` / `_env_probe_lock`），并发首屏只触发一次探测；`hardware()` / `environment()` 返回深拷贝，外部修改不会污染缓存。
5. 若本机从未扫描过，前端自动调用一次 `POST /api/v1/local-models/scan`。

### 4.2 硬件画像

`hardware.detect_hardware()` 返回纯 JSON：

- GPU：多 GPU 时只取显存最大的一张作为加速卡（不合并显存，属于当前版本的已知限制）；优先**单次** `nvidia-smi -q`（`parse_nvidia_smi_q` 解析型号、显存 Total/Free/Used、驱动、CUDA Version、温度、利用率；8151 MiB 归一到市场口径 8.0 GB）；从 `-q` 文件头解析驱动/CUDA 并兼容 `[Deprecated; …]` 后缀、大小写不敏感的 `GPU` 利用率键；`CUDA Version : Not Found` 时依次尝试 `CUDA UMD Version` 与驱动版本族回退（`>=580` → `13.x`、`525–579` → `12.x`、`450–524` → `11.x`）；驱动或利用率缺失时回退 `nvidia-smi --query-gpu=driver_version,utilization.gpu --format=csv,noheader,nounits`。非 NVIDIA GPU（AMD/Intel/Apple）仍保留在 `gpus` 列表中并标注 `vendor`，但 `has_cuda=false`、`backend="cpu"` 并附说明「本版仅支持 NVIDIA CUDA」；Windows 兜底读取 64 位注册表 `HardwareInformation.qwMemorySize`，避免 `AdapterRAM` 32 位把 8GB 卡读成 4GB；Linux 上通过 `lspci`（VGA/3D/Display controller）或 `/sys/class/drm/card*/device/vendor` 探测 AMD/Intel/NVIDIA，并读取 `device/mem_info_vram_total` 回填 VRAM（`memory_source="drm_sysfs"`）。macOS 通过 `system_profiler SPDisplaysDataType -json` 探测显示适配器：Apple Silicon 标为 `vendor="apple"`、`unified_memory=true`、`memory_source="unified_memory"`、`vram_total_gb=null`，并在 `accelerator.note` 明确说明「检测到 Apple 统一内存 GPU，但本版仅支持 NVIDIA CUDA，规划按 CPU 模式处理」。
- CPU / 内存：`psutil` 优先，缺失时回退 `/proc`、Win32 API 或 macOS `sysctl`（CPU 用 `machdep.cpu.brand_string` / `hw.model`，内存用 `hw.memsize`）。
- 磁盘：所有分区，`data_disk` 记录剩余空间最大的分区。`model_disk` 判定顺序：① 已配置模型根目录（`LAH_MODEL_ROOTS` / `local_overrides.json` 的 `model_roots` / `COMFYUI_MODELS_DIR`，即使目录尚未创建也按盘符解析）；② 用户目录所在盘；③ 退回 `data_disk`。对应写入 `model_disk_source`（`configured_root` / `home` / `largest_free_fallback`）、`model_disk_root` 与面向用户的 `model_disk_note`；前端总览「可用磁盘」仪表使用 `model_disk || data_disk`，与档位规划口径一致。
- 画像：`vram_gb`、`ram_gb`、`label`（按 `round(vram)` 分桶：`≤6GB 入门级 / 7–9GB 主流级 / 10–13GB 中高端级 / 14–23GB 高端级 / ≥24GB 旗舰级`；非 CUDA 显卡为「非 CUDA 显卡 · CPU 模式」，无独显为「CPU 级」）。
- 缓存：`HubService.hardware()` TTL 45 秒、`environment()` TTL 60 秒；`environment()` 复用已探测的 `accelerator`（`detect_environment(gpu=...)`），不再重复调用 `nvidia-smi`；`refresh=true` 主动刷新；两处探测均有 single-flight 锁并返回深拷贝。实时遥测走独立的 `sample_live_metrics()` + `HubService.live_hardware()`（TTL 约 1 秒）：只执行一次 `nvidia-smi --query-gpu=index,name,memory.total,memory.free,memory.used,utilization.gpu,temperature.gpu --format=csv,noheader,nounits` 并读取系统内存，把空闲显存 / 显存占用率 / 空闲内存 / CPU 占用回写到 45 秒快照的 `memory`、`accelerator`、`gpus` 与 `live_captured_at`，不递增 `hardware_revision` 以免每次轮询都重算档位；`HubService.dashboard(refresh=True)` 透传刷新参数；桌面总览页可见时每 2 秒轮询 `live_hardware()` 并原地更新环形仪表。

`detect_environment()` 探测 `python / git / node / uv / docker / ollama / llama.cpp / comfyui / cuda`，超时 3–4 秒，缺失或权限错误都不会抛错（`custom_nodes` 目录 `iterdir()` 的 `OSError` 同样降级为空列表）；5 个外部工具版本探测用 `ThreadPoolExecutor` 并行执行，最坏耗时不再逐个累加。Python 解释器统一由 `resolve_python_exe(overrides)` 解析：`LAH_PYTHON` > `local_overrides.python_exe` > `sys.executable`；探测、环境面板与启动命令 `{PYTHON}` 使用同一个路径，指定路径不存在时面板标为 `missing`。硬件侧 CPU/内存/磁盘/GPU 探针也并行执行并按探针独立降级。路径由环境变量（`COMFYUI_DIR`、`LLAMA_CPP_DIR`、`LAH_TOOLS_ROOT`）与 `~/.local-ai-hub/local_overrides.json`（`comfyui_dir`、`llama_cpp_dir`、`tools_root`）驱动（环境变量优先），控制台 `PUT /api/v1/settings/roots` 可写入并热重载该文件；不在源码里硬编码某台机器的盘符。

### 4.3 本机模型扫描与匹配

`scanner.scan_local()` 只读模型权重，但默认会原子写入 `scan_cache.json`（CLI `scan` 与 `scan --roots` 均持久化；HTTP `POST /local-models/scan` 带 `roots` 时为预览，`persist=False` 不覆盖全量缓存）：

- 默认根目录：用户目录常见位置（`~/.cache/huggingface/hub`、`~/.ollama/models`、LM Studio 等）+ 显式配置的 `LAH_MODEL_ROOTS`（按 `os.pathsep` 切分：Windows `;` / POSIX `:`）+ `~/.local-ai-hub/local_overrides.json` 的 `model_roots`；若提供 `comfyui_dir` 则追加其 `models` 目录。显式根目录、`COMFYUI_MODELS_DIR` 与 `comfyui_dir` 中的 `~` 均通过 `expanduser()` 展开；代码不内置任何作者机器的盘符路径。
- 根目录分类与扫描保底：`classify_root()` 按目录形态返回 `ollama`（存在 `manifests/` 与 `blobs/`）、`comfyui`（存在 `checkpoints/`、`diffusion_models/` 或 `unet/` 之一）或 `generic`。ComfyUI 形态的根目录在扫描 Comfy 子目录后**始终追加通用扫描保底**（只排除已扫描的顶层 Comfy 子目录），因此根目录下偶然存在 `checkpoints/` 等目录时，同根的 `Qwen3.5-9B/` 等通用模型不会漏扫；Ollama 形态的根目录同样追加通用扫描保底（排除 `manifests/`、`blobs/`）。`origin` 只作展示/记录，去重时保留或升级为语义 `ollama` / `comfyui`。
- ComfyUI 目录按子目录扫描：`checkpoints / diffusion_models / unet / text_encoders / vae / loras / clip_vision / upscale_models / audio_encoders / frame_interpolation`；文件阈值 10MB；记录 `folder`、`category`、`size_gb`。
- Ollama 目录：`_iter_ollama` 读取 `manifests/<registry>/<namespace>/<model>/<tag>` JSON，把 `application/vnd.ollama.image.model` / projector / adapter / vae 层映射到 `blobs/sha256-*` 的实际大小，输出 `kind=runtime=ollama`、显示名 `model:tag`、`relative=manifests/.../<tag>`，无需调用 `ollama` CLI。多个 tag 共用同一权重 blob 时每个 manifest 都会生成独立 item，不再按 blob 路径去重丢弃后出现的 tag。`match_catalog` 对 Ollama item 额外登记 `name` 与 `relative` 两条虚拟候选（命中时仍把 blob 的 `path` 作为启动命令 raw），因此 5 个 Ollama 目录条目可用 `internal` 的 `model:tag` pattern 命中本机 manifest，未安装时仍可按可下载条目给出 `ollama pull`。扫描器按**目录形态**分发（存在 `manifests/` 与 `blobs/` 即走 `_iter_ollama`，`origin` 只作展示/记录），因此把 Ollama 目录同时写进 `model_roots` 或 `LAH_MODEL_ROOTS`（origin 为 `env`/`override`/`custom`）时仍能扫描到。
- 通用目录：HF/diffusers 模型目录（`config.json` / `model_index.json`）、HF 缓存（`models--*`，额外记录 `model_dir=snapshots/<rev>` 供启动命令定位真实快照）与 TTS 标注文件（`cosyvoice3.yaml`、`gpt.pth` 等）整树聚合；普通目录有散落权重时只聚合**直接文件**，不剪枝子目录，子目录继续各自成为独立模型单元（避免根目录一个散落 gguf 吞掉全部子模型）。记录内部文件路径（上限 300）；体积门槛 `MIN_GENERIC_GB = 0.005`（小权重如 RealESRGAN/RIFE 在通用根目录也可被扫描）。目录深度边界为 4：正好第 4 层的目录仍会被检查/聚合，只有第 5 层及更深才剪枝。
- 分类：`classify_path` 识别 `sd_xl` / `sd-xl` 为图像，并识别常见 TTS/ASR/超分/3D 关键词（含 `triposr`）。
- 去重：普通项按解析后绝对路径（大小写不敏感）去重，Ollama 项按 manifest `relative`（或 `name`）去重以保留共享同一 blob 的全部 tag；`SKIP_DIRS` 跳过 `.git/node_modules/site-packages/blobs` 等；所有根目录候选合并后按体积降序取前 800 项，超过时结果带 `truncated: true` / `truncated_reason: "item_limit"`（靠后根目录的大模型不会被前一个根目录的小文件挤掉）；单次扫描默认限时 20 秒（`max_seconds`，真实超时返回 `timed_out: true` / `truncated_reason: "deadline"` 并保留已发现结果）；根目录超过 16 个时截断并标记 `truncated_reason: "root_limit"`，不再误报 `timed_out`。
- 单位统一为 GiB（`/1024**3`），与 catalog 的 `size_gb` 一致。

`match_catalog()` 对每个带 `local_match.patterns` 的模型，要求**每个 pattern 至少命中一个文件（或目录路径）** 才算 `installed`：pattern 用 `fnmatch.translate` 预编译为 regex，并按 basename 建立索引，避免 `models × patterns × items × files` 的纯 Python 全量扫描。用户可在 `local_overrides.json` 写 `{"local_match": {"<model-id>": ["my-file.gguf"]}}`（支持字符串数组或 `{"patterns": [...]}`）为某个模型**整体覆盖**目录里的 patterns，以匹配自己机器上的文件名或量化版本；该覆盖规则同样适用于原本没有 `local_match` 的目录模型。命中结果聚合 `local_size_gb`、`paths`、`matched_files`、`matched_items`，并注入 tier planner 用于「本机已有」标记与启动命令路径填充。`HubService.local_inventory(include_items=True)` 按 `(scan.scanned_at, catalog.version)` 缓存结果；扫描、重载目录或成功同步后缓存立即失效；HTTP API 默认 `include_items=False` 只深拷贝摘要字段（省略大体积 `items` 数组），需要完整明细时再显式请求。`scan_cache.json` 写入 `schema_version`，加载时严格校验 `items/roots/errors` 结构，损坏或旧格式缓存返回 `None`，启动时改名为 `scan_cache.json.corrupt` 并置空（异步重扫仅在 `auto_scan=True` 时启动）。

### 4.4 四档位 fit 算法

对每个 `(model, tier)`：

```text
size          = installed.local_size_gb（已安装且有效时）否则 model.size_gb
required      = size * 1.05 + 0.6                     # 权重 + KV/激活/VAE 暂存
vram_cap      = max(0, vram_total - 0.75)             # 预留桌面/驱动/浏览器占用（VRAM_PLANNING_RESERVE_GB）
reserve       = max(budgets.reserve_ram_gb, floor)    # 系统下限：Windows 4 / macOS 3.5 / Linux 3 GB
ram_planning  = memory.total_gb（缺失时回退 available_gb）
ram_offload   = min(budgets.ram_offload_gb, max(0, ram_planning - reserve))
download_size = installed ? 0 : size * 1.05             # 未安装模型需要先下载；已安装权重已在盘上
disk_known    = disk probe succeeded (metrics["disk_known"])
disk_ok       = size == 0 or not disk_known or (disk_free - download_size >= DISK_HEADROOM_GB (8))
disk_stream   = min(budgets.disk_stream_gb, size) if disk_cap > 0 and disk_ok else 0
usable        = vram_cap + ram_offload + disk_stream
```

以上阈值在 `tiers.py` 中提取为命名常量（`SIZE_OVERHEAD_FACTOR`、`SIZE_OVERHEAD_GB`、`RESIDENT_RATIO`、`VRAM_IDEAL_RATIO`、`DISK_MODEL_FACTOR`、`DISK_HEADROOM_GB`、`VRAM_PLANNING_RESERVE_GB`、`RAM_RESERVE_FLOOR_GB`、`VRAM_LOW_WATERMARK`、`RAM_LOW_WATERMARK`、`PRESSURE_*`）。`summary.disk_budget` 汇总整档 `disk_free_gb / disk_known / estimated_download_gb / pagefile_gb / required_total_gb / headroom_gb / sufficient`；`estimated_download_gb` 对未安装模型计入 `DISK_MODEL_FACTOR (1.05)` 下载冗余，`total_model_size_gb` 对已安装首选使用实际的 `local_size_gb`；下载体积 + 最大页面文件超过目标盘剩余时写入 `warnings`；页面文件预算和建议只统计实际启用磁盘流式（`uses_disk_streaming`）的首选与本机清单模型，全量驻留或只走内存卸载的模型不会带页面文件预算/警告。`tier.may_write_disk` 不再等于 `disk_stream_gb > 0`，而是按当前硬件与模型实际适配推导的 `has_disk_streaming`（primary 或 roster 中实际 `uses_disk_streaming`）；`tier.memory_offload = has_memory_offload`（实际 `fit == "good"` 且需内存卸载）。`summary` 同步暴露 `has_disk_streaming`、`has_memory_offload`、`disk_streaming_categories`、`memory_offload_categories`、`resource_mode`（`disk_streaming` / `memory_offload` / `resident` / `empty`）与中文 `resource_note`；`/api/v1/tiers` 与 `/api/v1/dashboard` 暴露 `may_write_disk` / `memory_offload`。桌面卡片、方案页和静态前端据此显示：实际流式才标 **「可能写入磁盘」**；仅内存卸载标 **「内存卸载 · 不写盘」**；全量驻留不显示徽标，并在方案顶部展示 `resource_note` 说明哪些品类会流式、哪些只走内存卸载。**规划基准是稳定的总内存**（`ram_planning`），不再随当前打开的程序抖动；`memory.available_gb` 只用于「可用内存偏低」警告。`summary.planning_basis`（以及 `/api/v1/dashboard` 的 `planning_basis`）输出 `ram_total_gb / ram_available_gb / ram_planning_gb / ram_basis`、`disk_mount / disk_free_gb / disk_known / disk_source` 以及中文 `ram_note / disk_note`，CLI `tiers` 与前端档位页都会展示。磁盘预算采用「下载后状态」模型：`download_size` 仅对未安装模型按 `size * 1.05` 计算，`disk_ok` 要求下载后（已安装模型则直接）仍保留 8GB 页面文件/临时余量；`disk_stream = min(disk_cap, size)` 表示已落盘权重本身作为 mmap 后备文件的上限（不再把剩余空间当流式容量，也不会超过模型体积）。已安装模型在 `disk_free >= 8GB` 时 fit 不随空闲空间下降而恶化；未安装模型 `disk_ok=False` 时在 `ideal/good/extreme` 分支前统一判 `insufficient` 并写明目标盘、下载体积与余量原因，不再先判 `good` 再在 warnings 里补一句。磁盘探测失败（无有效 `free_gb`，`disk_known=false`）不再按 0 GB 处理：`evaluate_model()`、`_requirement_diagnostics()`（不再报最低磁盘不足）与 `planning_basis()` 跳过磁盘容量限制并记录“磁盘容量未知”，`disk_budget.sufficient=true`、`headroom_gb=null`。`tiers.json` 里的 `budgets.reference_vram_gb / reference_ram_gb` 只用于「低于参考配置」警告，不限制实际可用显存（`budgets.ram_gb` 死字段已移除）。`budgets.max_model_size_gb` 是**档位定位/意图护栏**，不再被检测到的显存放大：`easy=9 / balanced=12 / hard=28 / extreme=80 GB` 在 24GB 卡上仍保持同样的档位语义（12GB 的 Qwen3.8-27B 可进入 hard/extreme，但不会进入 easy/balanced）；超限文案为「超出档位定位上限 …（档位意图护栏，不随显存放大）」，fit 返回 `tier_size_cap_gb`。需求门槛比较带 3% 容差（`REQUIREMENT_TOLERANCE = 0.03`），避免硬件探测报告 GiB（16 GB 笔记本显示 15.72 GiB）对 16 GB 门槛产生自相矛盾的误报。因此 16GB 卡上的 27B（工作集约 13.2GB）会判为 `ideal` 全量驻留，而不是像 8GB 笔记本那样需要卸载。

**纯 CPU 分支（无 CUDA）**：`vram_cap = 0`、`ram_offload = 0`、`disk_stream = 0`、`usable = max(0, ram_planning - reserve)`；文本/音频模型满足 `required <= 0.9 * usable` 判为 `ideal`（文案为「可驻留内存」），体积 > 9GB 直接 `insufficient`；图像/视频/超分/3D 一律 `insufficient`。这样 16GB 无 GPU 机器上轻松档不会全灭、吃力/榨干档也不会靠虚假的 SSD 流式推荐 27B/35B。

判定顺序（CUDA 路径）：

1. `size > budgets.max_model_size_gb`（档位定位上限，不随显存放大；无 CUDA 时纯 CPU 另有 9GB 上限）→ `insufficient`
2. `size > 0 and not disk_ok` → `insufficient`（已安装模型写明页面文件/临时余量不足；未安装模型写明下载后不足 8GB 余量及判定磁盘）
3. `required <= 0.9 * vram_cap` → `ideal`（全量驻留 / 纯 CPU 为可驻留内存；CPU 路径另有 `tight`，即 `required <= usable` 但接近内存上限）
4. `required <= vram_cap + ram_offload` → `good`（需内存卸载；`needs_offload=false` 时文案不带「需卸载」）
5. `required <= usable and disk_stream > 0` → `extreme`（SSD mmap / 页面文件流式；流式容量不超过 `min(disk_cap, size)`）
6. 否则 → `insufficient`（磁盘容量不足时写明目标盘与所需空间）

磁盘判定使用模型实际所在盘：已安装模型取扫描命中路径所在盘（`installed.disk`）；未安装模型优先取 `hardware.model_disk`（顺序见 §4.2：已配置根目录 → 用户目录盘 → 最大空闲盘），取不到才回退 `data_disk`。`fit` 输出 `disk_mount/disk_free_gb`，`summary.planning_basis.disk_source/disk_note` 明确写出判定依据。

例外与警告：

- 图像/视频/超分/3D 在无 CUDA 时为 `insufficient`。
- 目录标注的 `min_vram_gb / recommended_vram_gb / min_ram_gb / recommended_ram_gb / min_disk_gb` 会接入诊断（带 3% GiB/GB 容差）：`fit.requirements` 给出各项门槛，低于最低门槛写入 `warnings` 开头并设 `below_min_requirements`，低于推荐配置追加参考警告并设 `below_recommended_requirements`（仍可运行，不直接判死）。
- `needs_offload` 为真（`extreme`，或 `good` 且 `required > vram_cap`）且空闲显存 < 55% 时提示关闭后台程序；可用内存 < 总内存 55% 时追加「可用内存偏低」警告（纯 CPU 模式同样生效）。
- `extreme` 追加页面文件与 OOM 风险提示；`requires_pagefile_gb` 仅在模型实际启用磁盘流式时写入具体建议值；`fit == "good"` 且显存不足但内存可承载时只提示内存卸载不写盘，不再引导设置页面文件。写盘徽标按方案实际资源模式动态显示：`may_write_disk=true` →「可能写入磁盘」；仅 `memory_offload=true` →「内存卸载 · 不写盘」；全量驻留不显示徽标。
- 档位 `allowed_fits` 决定该 fit 是否「可用」：`easy` / `balanced` 接受 `ideal/good`，`hard` / `extreme` 接受 `ideal/good/extreme`；`tight`（纯 CPU 接近内存上限）会记录为诊断 fit，但当前不包含在任何档位的 `allowed_fits` 中，因此不会被选入方案。

**候选选择**：先在 `model.tier_tags` 包含当前档位的模型中过滤；`is_local_only(model)` 为真（显式 `downloadable=false`，否则回退到 `local_match` 存在且未声明 `downloadable=true`）且当前**未安装**的本机专属条目不参与该档位候选（避免普通机器把作者本机包当首选并计入下载量，只有真实扫描命中后才重新进入），只保留 `fit.usable=True`；排序键为 `(is_extreme, preferred 排名, -fit 等级, -quality_score, -speed_score, id)`，其中 `is_extreme` 在 `extreme` 档固定为 0（保留策划的 SSD 流式首选），在 easy/balanced/hard 档对 `fit == "extreme"` 取 1：即低配机上只要存在 `ideal/good` 的常驻候选，就不会优先推荐只能走 SSD 流式的 `extreme` 候选（6GB 显存 / 8GB 内存的 hard 档会先选可卸载/常驻模型）。`tiers.json` 的 `preferred[category]` 在同一 residency 类别内保证「本机已装/指定模型」优先，未列出的模型按 fit 与质量分竞争——新目录条目无需改代码即可进入方案。每个候选/首选带 `downloadable` 字段（`downloadable` 可用显式布尔值覆盖；5 个 Ollama 条目为 `downloadable=true` 且带 `local_match`，其余本机专属条目由 `is_local_only` 判定为不可下载），`estimated_download_gb` 只统计实际会下载的条目。空品类卡片由 `empty_note()` 按真实原因生成 `cat.note`（目录无条目 / 只有未安装的 local-only 条目 / 当前档位无候选且该品类确实存在带更高档 `tier_tags` 的条目 / 有候选但 fit 不满足并附首个原因）；只有低档标签或最高档时不会误报“有更高档位条目”。目录页的 `ModelView.fit` 遍历模型的全部 `tier_tags`，按 `(FIT_RANK, usable, -档位序号)` 选出最佳档位 fit（`evaluated_in_tier` 标明该档），逐档结果只放在顶层 `ModelView.fit_by_tier`（不再在 `fit` 内重复一份；`api.ModelView` 显式声明 `deploy`、`local_match`、description/评分/门槛字段以及 `fit_by_tier: dict[str, ModelFit]`，OpenAPI 与响应一致），`/api/v1/models` 支持可选 `limit/offset` 分页并返回 `total`；`new_model_recommendations` 复用同一套最佳 fit 判定。

**工作流自备说明与部署诊断**：`deploy` 里的 `port`、`context_length`、`file`、`filename`、`download` 都参与校验与启动提示——ollama 输出服务端口与建议上下文长度，llama.cpp 未安装提示拼上 `filename`（优先精确文件名）或 `file` 量化文件名并避免重复 `.gguf`，python 支持 `deploy.python.download = {repo, file, include?}`，`include` 列表存在时逐项生成 `--include`（faster-whisper 补齐 `config.json / tokenizer.json / vocabulary.txt / preprocessor_config.json`）；ComfyUI 条目只校验 `workflow` 为 snake_case id 与可选 `download={repo,file,dest}`，**不再随包分发空节点 JSON 占位文件**，启动输出明确写「需自备工作流（在 ComfyUI 中按模型说明导入或搭建后运行）」与默认端口 8188；未安装时，有结构化 `download` 才输出 `huggingface-cli download ... --local-dir <dest>`，没有时只提示「从来源页获取权重并放入 ComfyUI/models 对应子目录」，自由文本 `note` 只作为工作流说明展示，绝不当成路径。下载提示的 `--local-dir` 与启动命令的 `{MODEL_DIR}` 统一解析为同一目标目录（优先使用已配置的第一个模型根目录 `<MODEL_ROOT>/<model-id>`，否则保留 `<MODEL_ROOT>/<model-id>` 占位根），llama.cpp 的 `--model` 指向该目录下的量化文件（如 `<model-id>/UD-IQ3_S.gguf`），避免复制后路径错位。

**all_local_roster**：`extreme` 配置了 `include_all_local: true`，planner 会把所有 `installed` 的目录模型逐项评估并输出 `all_local_roster`，这就是「本机全资产上阵」清单；每项带 `fit.usable`，`summary.all_local_count` 与 `summary.roster_count` 都等于 roster 长度，而 `summary.local_ready_count` 只统计六个品类里当前档位真正可用的本机首选数量（与其他三档含义一致）。

**压力值**：前端进度条使用后端返回的 `summary.pressure_percent`（按档位预算推导的**档位固有压力**，不是本机实测负载；`summary.pressure_label="档位固有压力"`、`summary.pressure_basis="tier_budget"`，前端卡片用 title 注明），不再写死假百分比。

### 4.5 启动命令生成

`tiers.launch_for_model()` 不执行任何命令，只生成可复制/可下载文本（前端命令弹窗提供「复制命令」与「下载启动脚本」，按客户端平台生成 `.ps1` / `.sh`）：

- `ollama`：未安装时输出 `ollama pull <model>` + `# 服务端口 <port> · 建议上下文长度 <context_length>` + `ollama run <model>`；本机 manifest 已命中（`installed=True`）时跳过 pull，输出 `# 本机已存在该 tag，可直接运行` 与 `ollama run <model>`。
- `llama.cpp`：优先用 `local_match` 命中的主分片与 `mmproj` 路径替换占位符；未安装时下载提示的 `--local-dir` 与 `--model` 共用同一目标目录（`<MODEL_ROOT>/<model-id>`，已配置模型根目录时展开为真实路径）及 `filename` / `file` 量化文件名，`--include` 仍用于 HuggingFace 过滤；`deploy.llama_cpp.script` 仅在 Windows 上下文输出一键 PowerShell 脚本提示，POSIX 上下文不输出；exe 默认 `{EXE}` 且 POSIX 自动去掉 `.exe`。本机 Qwen4 的 `--host` 默认 `127.0.0.1`，不把无鉴权的 llama-server 暴露到局域网；远程快照的 `deploy.llama_cpp.args` 还必须通过参数白名单（有界整数标志、枚举值、仅回环 `--host` / `--port` 1–65535），不能借参数改变监听面或传递未知 flag。
- `comfyui`：优先使用 `launch_context` / 环境变量 / 检测到的 `COMFYUI_DIR` 生成可跨平台启动命令（Windows 下仅当 `run_nvidia_gpu.bat` 实际存在时才用它，否则统一 `python main.py --port <port>`），并输出「工作流 `<id>`：需自备工作流（在 ComfyUI 中按模型说明导入或搭建后运行）」+ 默认端口 8188 + 本机命中权重路径（不附带空节点模板文件）。启动占位符支持 `{MODEL_ROOT}/{MODEL_DIR}/{TOOLS_ROOT}/{LLAMA_CPP_DIR}/{COMFYUI_DIR}/{PYTHON}/{EXE}/{BAT}`，按 `context.platform`（windows/posix）生成、只使用分号 `;` 分隔，兼容 PowerShell 5.1 与 POSIX shell；`_launch_context()` 注入 `python=resolve_python_exe(overrides)`，`{PYTHON}` 不再固定取 PATH 上的 python；`{MODEL_DIR}/{MODEL_ROOT}` 通过权重扩展名白名单判断路径是文件还是目录，目录名带点（如 `~/models\Qwen3.5-9B`）且路径尚不存在时不会被误判为文件。`launch_for_model` 不回读 `os.environ`，上下文由 service 的 `_launch_context()` 一次性注入。
- `python`：项目入口命令（faster-whisper 使用可执行的 `python -c "from faster_whisper import WhisperModel; WhisperModel(r'{MODEL_DIR}')"`；`{MODEL_DIR}` 遇到 HF hub 缓存 `models--*` 会解析到实际 `snapshots/<rev>` 目录，避免把只有 blobs/refs/snapshots 的外层缓存目录交给加载器；可下载条目按 `deploy.python.download.file / include` 输出 HuggingFace 下载提示；未安装时 `{MODEL_DIR}` 与 `--local-dir` 使用同一 `<MODEL_ROOT>/<model-id>` 目标目录）。

### 4.6 新模型推荐

`HubService.new_model_recommendations()`：

1. 过滤 `installed` 的模型，并按 `family`（目录新增可选字段；缺省为 `id`）去重：本机已安装某 family（如 `qwen4-35b-a3b-local` / `trellis-2-int8-local`）时，不再推荐同 family 的可下载条目；`local_inventory`、`model_view.family_installed` 同步按 family 去重；
2. `release` 按 `date.fromisoformat` 解析后不早于新鲜度截止线；截止线通常为目录 `updated_at` 含当月往前的 6 个月窗口（如 2026-12 → 2026-07），目录 `updated_at` 距当前日期超过 180 天（`CATALOG_STALE_AFTER_DAYS`）视为过期时改用当前日期往前 6 个月并忽略 `badge == "new"`；目录未过期时 `badge == "new"` 也不能让超过窗口的旧 release 变 NEW（仅 release 缺失/非法时兜底）；
3. 用与模型卡相同的全档位最佳 fit（遍历 `tier_tags`，不再固定取最高档预算），只留 `usable`；
4. 同品类已有本机模型且 `quality_score` 更低时附 `upgrade_from`；
5. 排序：`is_new desc, quality_score desc, release desc`；推荐理由 `why` 中的截止月份由 `cutoff` 动态生成，不写死年份。
6. 响应与 `/api/v1/catalog`、dashboard 目录摘要都带 `catalog_age_days / catalog_stale / catalog_stale_after_days`（catalog stats 用 `age_days / stale / stale_after_days`）；前端在目录过期时显示提示。

**并发与安全补充**：`HubService.scan_local` / `sync_catalog` / `reset_remote_catalog` 通过非阻塞操作锁互斥，重复请求由 API 返回 409（`OperationBusyError`）；`update_roots_config(rescan=True)` 先占扫描槽再写 `local_overrides.json`，扫描占用中返回 409 且不落盘；`ModelCatalog.replace()` 内部始终强制 `trusted_sources=True`；损坏的 `local_overrides.json`（含非 UTF-8 字节）启动时仅降级并记录 `config_error`，任何保存尝试返回 422 且不覆盖原文件。`remote_catalog.json` 读取按 mtime/size 缓存（非 UTF-8/坏 JSON 记 warning 并按无缓存处理），`sync_status()` 暴露 `catalog_source`（builtin/remote）；`DELETE /api/v1/catalog/remote` / `catalog reset` 删除远程缓存并恢复内置目录。Host 校验使用自写 ASGI 中间件（`urlsplit` 解析 Host，支持 `[::1]:8765` 且不依赖 Starlette TrustedHostMiddleware 的冒号分割）；启用 API token 时 OpenAPI 注入 `BearerAuth` / `ApiKeyHeader` securitySchemes 并标注受保护操作。`save_scan_cache` 写失败记录 warning 而不静默吞错；启动扫描缓存损坏时改名 `scan_cache.json.corrupt` 并置空，仅 `auto_scan=True` 起后台重扫；前端启动扫描遇到 409 最多静默重试 5 次并退避，不会无限轮询。API token 只从前端 URL fragment `#token=` 读取并立即写入 `sessionStorage` 后清理地址栏；`configure_logging()` 为 `uvicorn.access` / `uvicorn.error` 挂载 `SensitiveQueryFilter`，将日志里的 `token=` / `access_token=` / `api_key=` 查询参数替换为 `***`。目录 v11 校验 `family`（可选非空字符串）、`downloadable`（可选布尔）、`quality_score` / `speed_score` 必须在 0–10，并拒绝 `NaN/Infinity`（`math.isfinite` + `json.loads(parse_constant=...)` 覆盖目录、扫描缓存、远程缓存与 `tiers.json`）；`ModelCatalog.stats()` 输出 `families`，`downloadable/local_only` 经 `is_local_only()` 统计；搜索 haystack 包含 `family`。远程快照（`trusted_sources=True`）除 `source_url` 域名白名单外，还对 `deploy.*` 命令字段做严格模板校验：Ollama pull/tag、llama.cpp repo/file/filename/args/exe/script/mmproj、ComfyUI download repo/file/dest、python entry/repo/download 只允许安全字符与已知占位符，`comfyui.note` 仅允许无控制字符、≤160 字符的单行文本，`ollama.pull` 对未 strip 的原值做 `fullmatch`，阻断被篡改目录把任意 shell 命令包装成“官方推荐命令”或借换行注入命令；`launch_for_model()` 写入 `#` 注释前统一用 `" ".join(str(note).split())` 折叠换行与连续空白；前端对远程目录生效的命令弹窗显示来源警告并禁用脚本下载。API token 启动时拒绝非可见 ASCII（否则 `LAH_API_TOKEN` 非法会让每个受保护请求 500），鉴权用 UTF-8 字节 `secrets.compare_digest`；`auto_scan` 在后台线程执行不阻塞启动。当前画像标签按 `round(vram)` 分桶，`6GB 入门级 / 8GB 主流级 / 12GB 中高端级 / 16GB 高端级 / 24GB+ 旗舰级`。

### 4.7 Supabase 同步状态机

```text
POST /api/v1/catalog/sync
        │
        ├─ 未配置 URL/anon key ─────────────► not_configured
        ├─ HTTP 404/401/403/超时/坏 JSON ───► error（保留本地目录）
        ├─ remote.version < local.version ──► stale（拒绝回滚）
        ├─ remote.version == local.version ─► up_to_date（force=True 可覆盖）
        └─ remote.version > local.version ──► validate_catalog(trusted_sources=True)
                                                 ├─ 失败 ─► invalid
                                                 └─ 成功 ─► catalog_diff（added/removed/changed 摘要）
                                                             ├─ 写 remote_catalog.json（缓存）
                                                             └─ catalog.replace()（内存目录）
```

`payload` 既可为 JSON object，也兼容 PostgREST 返回的 JSON 字符串；响应体通过 `client.stream` 分块读取，有 `Content-Length` 时先判再读，累计超过 2MB 立即中止；表名等路径片段做 URL quote；`follow_redirects=False` 且拒绝 3xx 重定向，避免 `apikey` 自定义头被带到其他域；表行 `version` 必须与 payload 内 `version` 一致，否则 `invalid`。远程快照启用 `trusted_sources=True`：所有外部 `source_url` 必须是 `https://` 且域名属于 `huggingface.co / github.com / ollama.com`（本机 `local://` 引用除外）；`apply_snapshot` 在替换前生成 `changes`（`added_count / changed_count / removed_count` 及最多 20 个 id），CLI 与前端 toast 展示变更摘要。客户端只带 `apikey` + `Authorization: Bearer <anon key>`；`anon` 在数据库层只有 `SELECT` 权限（`supabase_schema.sql` 显式 `REVOKE ALL` 后 `GRANT SELECT`，不依赖默认权限）；客户端查询带 `enabled=eq.true`，不把下架过滤完全托付给 RLS；远程命令字段经白名单校验，远程生效时前端禁用脚本下载；`LAH_DISABLE_NETWORK=1` 时 `SupabaseCatalogClient` 在构造阶段直接拒绝。Supabase URL 白名单（`https://*.supabase.co` 或 localhost，自建需 `LAH_ALLOW_CUSTOM_SUPABASE=1`；严格 DNS 标签正则拒绝反斜杠、`%`、空白、首尾/连续点、非法标签与尾随换行）在 `resolve_config`、`SupabaseCatalogClient.__init__`、`PUT /api/v1/settings/supabase` 三处都会校验，环境变量通道无法绕过；端口同样校验：格式非法或尾随冒号被拒，远程主机仅允许默认 HTTPS 端口 443（或缺省），localhost 允许任意合法端口；非法 URL 会让 `sync_status` 返回 `configured=false` 与 `config_error`，不会让 dashboard 500。`remote_catalog.json`、`settings.json`、`scan_cache.json` 与导出的 plan 均通过 `fsutil.atomic_write_text/json`（同目录临时文件 + `os.replace`）原子写入，`settings.json` 在 POSIX 下设为 `0600`。`read_settings()` 对损坏配置降级：JSON 不可解析（含非 UTF-8 字节）或顶层非对象返回 `{}`，`supabase` 节点非对象归一为 `{}` 并记录 warning；`load_remote_cache()` 遇到不可读/非 UTF-8/含 `NaN/Infinity`/非法 payload 记 warning 并返回 `None`；`scripts/publish_catalog.py` 与客户端复用同一套 `validate_supabase_url()` 校验发布 URL，发布前按客户端 `MAX_REMOTE_BYTES`（2 MB）校验记录大小，并在 upsert 记录中显式写入 `enabled: true`（避免 `enabled=false` 的旧行发布后仍被 RLS 过滤）；`HubService.__init__` 对 `resolve_config` / 启动扫描异常兜底记录日志，不会因 `{"supabase": ["oops"]}` 之类配置崩溃。日志经 `config.configure_logging()`（`LAH_LOG_LEVEL`，默认 INFO）输出硬件/环境探针耗时与降级、启动扫描、同步结果/失败原因；`sync_status()` 额外返回 `last_error`。`update_config` 的读改写由模块级锁串行化；`update_config(..., clear_anon_key=True)` / `clear_url=True` 可分别清除已保存的 anon key / URL；留空的 `anon_key` 默认保持原 key。同步或重载目录后 `_installed_cache`、`local_inventory()` 以及 `/api/v1/tiers` 结果缓存立即失效；档位结果按显式依赖 `(catalog.version, catalog.updated_at, hardware.captured_at, hardware_revision, scan.scanned_at, config_revision, env_revision, installed_signature)` 缓存并返回深拷贝，读写受 `RLock` 保护（不再依赖浮点时间戳或本机命中数）；`tiers()` / `tier()` 先解析 `_launch_context()`（预热 environment 探针）再计算 cache token，回填结果前在锁内复检 token 未变化，避免首屏多一次整档重算与并发刷新时回填旧结果。发布脚本复用 `validate_catalog(..., trusted_sources=True)` 并与客户端保持同一校验口径，同样强制 `https://`、禁止 URL 内凭据、`follow_redirects=False` 并拒绝 3xx。`export` 默认脱敏（主机名置空，任意盘符/POSIX/UNC 绝对路径和 `llama_cpp_dir / comfyui_roots / tools_root / model_roots` 等路径字段都替换为 basename，用户主目录根 `C:\Users\<name>` / `/Users/<name>` / `/home/<name>` 归类为 `<用户目录>` 不泄露系统用户名；按 token 分类的路径扫描器保留 URL 与比例、中文斜杠列举如「轻松 / 中等 / 吃力 / 榨干」和「图像/视频/3D」，同时处理紧贴中文的 `位于D:/...`、包含逗号/空格/ASCII 括号以及引号的路径；按字段名白名单 + 已配置根路径边界前缀替换 + 引号感知路径 tokenizer 双保险，裸盘符 `C:\` 不作为替换前缀；体积/配置字段保留）；需要原始完整内容时显式 `--raw` / `redact=False`。

## 5. 数据模型

### 5.1 `model_catalog.json`

```jsonc
{
  "schema_version": 1,
  "name": "Local AI Hub 2026-12 精选目录",
  "version": 11,
  "updated_at": "2026-12-18",
  "disclaimer": "...",
  "changelog": ["..."],
  "categories": [
    { "id": "text", "name": "文本生成", "name_en": "...", "icon": "chat", "description": "..." }
  ],
  "models": [
    {
      "id": "qwen4-35b-a3b-local",
      "name": "Qwen4 35B-A3B Uncensored（本机 AD-IQ3_S）",
      "category": "text",
      "vendor": "Alibaba Qwen / AtomicChat 社区",
      "release": "2026-12",
      "quant": "AD-IQ3_S（Q3 动态量化，2 分片）",
      "size_gb": 29.8,
      "min_vram_gb": 8, "recommended_vram_gb": 32,
      "min_ram_gb": 15.5, "recommended_ram_gb": 24,
      "min_disk_gb": 40,
      "license": "Apache-2.0（上游 Qwen4）/ 社区微调变体",
      "runtime": "llama.cpp",
      "capabilities": ["chat", "reasoning", "vision"],
      "tags": ["本机已有", "榨干档主力"],
      "description": "...",
      "highlights": ["..."],
      "quality_score": 9.6, "speed_score": 5.2,
      "source_url": "https://huggingface.co/Qwen/Qwen4-35B-A3B",
      "tier_tags": ["extreme"],
      "badge": "new",
      "requires_pagefile_gb": 48,
      "local_match": { "patterns": ["...00001-of-00002.gguf", "...00002-of-00002.gguf", "mmproj-...gguf"] },
      "deploy": { "llama_cpp": { "...": "..." } }
    }
  ]
}
```

校验规则（`catalog.validate_catalog`）：根为对象；`schema_version == 1`；`version` 正整数；`updated_at` 为合法 `YYYY-MM-DD`；`categories`/`models` 非空；分类 id 唯一；模型 id 唯一；22 个必填字段齐全；`release` 必须为 `YYYY-MM`；`tier_tags` 为非空字符串列表且值 ∈ `easy/balanced/hard/extreme`、不重复；`runtime` ∈ `ollama/llama.cpp/comfyui/python`；`deploy` 非空且与 runtime 形状匹配（ComfyUI `workflow` 必须是 snake_case id，不再要求占位文件；`port` 必须在 1–65535；`ollama.context_length` 必须为正整数；`llama_cpp.file` 非空字符串，`llama_cpp.filename` 可选非空字符串；`python.download` 为非空字符串或 `{repo, file, include?}` 对象（`include` 为非空字符串数组）；`comfyui.download.dest/file` 必须为非空字符串）；**可选字段类型也强制校验**：`tags` 为字符串数组、`description/badge/name/vendor/quant/license` 为非空字符串、`requires_pagefile_gb` 为非负数字（不接受 bool/字符串）、`changelog` 为字符串数组、`local_match` 为对象、`downloadable` 可选布尔；`deploy.*` 的 note/args/file/exe/script/mmproj 类型受限，且远程快照（`trusted_sources=True`）额外限制命令字段的白名单模板与允许占位符（`comfyui.note` 单行 ≤160 字符无控制字符，`ollama.pull` 不允许首尾空白，`llama_cpp.args` 强制显式参数白名单：有界整数标志、枚举值、仅回环 `--host` 与合法 `--port`，未知 flag/裸 token 被拒而本地目录仍保持宽松；`RELEASE_RE`、`WORKFLOW_ID_RE` 及远程字段正则使用 `\Z` 拒绝尾随换行）；`source_url` 必须是非空 `http(s)://` 或 `local://` 引用（内置 29 条现全部为 HTTPS 一手/托管页面，`local://` 仅作为本地扩展兼容保留），远程快照额外要求外部链接为 `https://` 且域名属于 `huggingface.co / github.com / ollama.com`（`scripts/publish_catalog.py` 复用同一 `trusted_sources=True` 校验）；目录 `stats()` 额外输出 `downloadable` 与 `local_only` 两个统计口径；`capabilities`/`highlights` 必须是非空字符串数组；`size_gb > 0`；`patterns` 不允许空串；数值字段必须为有限非负数（拒绝 `NaN/Infinity`）。任何不满足都会让远程快照 `invalid`，不影响本地目录。`load_tiers()` 同时校验预算字段必须为有限非负数字（拒绝布尔、字符串与 `NaN/Infinity`；合法的 `budgets` 键不含已移除的 `ram_gb`），避免损坏预算在请求时触发 500；启动恢复远程缓存用 `persist_cache=False` 不重写磁盘。

### 5.2 `tiers.json`

```jsonc
{
  "schema_version": 1,
  "reference_machine": { "vram_gb": 8, "ram_gb": 16, "disk_free_gb": 60 },
  "tiers": [
    {
      "id": "extreme", "name": "榨干", "english": "Extreme",
      "tagline": "...", "description": "...", "strategy": "...",
      "risk": "极高", "latency": "分钟级", "color": "#f43f5e",
      "include_all_local": true,
      "budgets": { "reference_vram_gb": 8, "reference_ram_gb": 16, "ram_offload_gb": 12.5,
                   "disk_stream_gb": 48, "max_model_size_gb": 80, "reserve_ram_gb": 2.5 },
      "allowed_fits": ["ideal", "good", "extreme"],
      "preferred": { "text": ["qwen4-35b-a3b-local", "..."], "...": [] },
      "warnings": ["..."]
    }
  ]
}
```

`load_tiers()` 强制四档位顺序固定为 `easy → balanced → hard → extreme`，缺少关键字段会抛 `TierConfigError`。

### 5.3 运行时数据（`~/.local-ai-hub/`）

| 文件 | 内容 | 写入时机 |
| --- | --- | --- |
| `settings.json` | Supabase `url / anon_key / auto_sync`（原子写入，POSIX 权限 `0600`） | 控制台保存或 `update_config` |
| `local_overrides.json` | 用户本机路径：`model_roots / comfyui_dir / llama_cpp_dir / tools_root`，可选 `local_match`（按模型覆盖本地匹配 patterns）与 `python_exe`（覆盖启动命令 `{PYTHON}`，`LAH_PYTHON` 优先级更高）（示例见 `examples/local_overrides.example.json`） | 控制台「本机扫描 → 模型与工具目录配置」（`PUT /api/v1/settings/roots`，热重载并重扫）或用户手动编辑 |
| `scan_cache.json` | 最近一次扫描结果（`schema_version` + items/roots/errors；损坏/旧格式改名 `scan_cache.json.corrupt` 并置空，仅 `auto_scan=True` 后台重扫） | 扫描后原子式覆盖 |
| `remote_catalog.json` | `{version, updated_at, fetched_at, source, payload}` | 成功应用远程快照前原子写入 |

`anon_key` 永不出现在 GET 响应中（只返回 `anon_key_masked`），也不写日志。

## 6. API 与前端

- 统一前缀 `/api/v1`，错误使用 FastAPI `HTTPException`：未知模型或未知档位返回 404（文案如 `Unknown tier: <id>`）；未知分类 / runtime 返回 422（文案如 `Unknown category: <id>`，不带 Python 异常引号）；Supabase URL 非 http(s)、含 path/query/fragment 或远程 `http://` 返回 422。
- `create_app(service=None, paths=None, auto_scan=False, allowed_hosts=None, auth_token=None)` 支持测试注入 `HubService`、受信 Host 列表与可选 API 令牌；未显式传入 `auth_token` 时读取 `LAH_API_TOKEN`；令牌必须是可见 ASCII（33–126），否则 `create_app` 直接抛 `ValueError`，请求头比较使用 UTF-8 字节级 `compare_digest`（畸形非 ASCII 请求头返回 401 而非 500）。`/docs`、`/redoc` 使用 `static/vendor/` 里的 Swagger UI / ReDoc 自托管资源（包数据随 wheel 分发），HTML 不引用任何外部 CDN；仅这两个路径的 CSP 允许初始化内联脚本 `'unsafe-inline'`，其余响应维持 `script-src 'self'`。
- 安全中间件：启用 API 令牌后，除 `/api/health` 外的 `/api/*` 必须携带 `Authorization: Bearer <token>` 或 `X-API-Token`（常量时间比较；不再接受 `lah_api_token` cookie），否则 401；带 `Sec-Fetch-Site: cross-site` 的 `/api/*` 请求（含 `/api/v1/hardware?refresh=true` 这类昂贵 GET）直接 403，防止任意网页通过 `<img>`/`fetch` 触发本机探针。所有 `POST/PUT/PATCH/DELETE` 必须携带 `Origin` 或 `Referer`（缺失直接 403），且其 netloc 必须与请求 `Host` 一致、hostname 属于允许列表（默认 `127.0.0.1 / localhost / ::1`；Host 白名单由自写 ASGI 中间件用 `urlsplit` 解析，兼容 `http://[::1]:8765` 等带端口 IPv6 字面量；通过 `--host` + `--allow-host` 启动时仅包含显式列出的精确主机名/IP，`*`、`?` 等通配值在 CLI 直接拒绝，API 侧也会被过滤掉），否则 403；不注册 `CORSMiddleware`（无任何 `Access-Control-Allow-Origin: *`）。**`--allow-host` 仅校验请求自带的 Host 头，不是访问控制/身份认证**；非回环绑定应配合 `--token`，CLI 在无令牌绑定非回环地址时会打印警告。
- 非 `/static/` 响应统一带 `Cache-Control: no-store`；`GET /api/v1/local-models` 默认省略完整 `items` 数组（需要时传 `include_items=true`），避免每次返回大体积明细；`GET /api/v1/models` 支持可选 `limit`（1–200）与 `offset` 分页，响应返回 `total/offset/limit`，`fit_by_tier` 只在顶层出现一次；`dashboard()` 只取精简 inventory 摘要，不再深拷贝 `items`；`dashboard.local_scan.installed_count` 是计数，`/api/v1/local-models` 的 `installed_models` 是列表，二者不再同名异型。
- `POST /api/v1/local-models/scan` 的 `roots` 仅允许落在 `HubService.configured_roots()` 内（`LAH_MODEL_ROOTS` / `local_overrides.json` 配置的目录），越界返回 403；显式传 `roots: []` 返回 422；带非空 `roots` 时为只读预览（`persist=False`）不覆盖全量扫描缓存；CLI `--roots` 必须至少给一个现存目录（空参数或不存在/非目录返回退出码 2），且会持久化扫描结果。
- `GET/PUT /api/v1/settings/roots` 读取/保存 `model_roots / comfyui_dir / llama_cpp_dir / tools_root`（空字符串清除、省略保持），所有路径必须已存在且为目录、模型根目录最多 16 个；写入 `local_overrides.json` 后热重载 overrides、清除派生缓存，默认触发一次全量扫描（请求传 `rescan: false` 可只保存不扫描），响应附带 `scan` 摘要与 `env_locks`；控制台「本机扫描」页提供对应表单。扫描默认最长 20 秒、最多 16 个根/800 项；响应标明 `truncated` / `truncated_reason`（`deadline` / `root_limit` / `item_limit`），`timed_out` 只在真实 deadline 触发。
- `PUT /api/v1/settings/supabase` 支持 `clear_anon_key` / `clear_url`；同时提交新 URL 与 `clear_url=true`，或新 `anon_key` 与 `clear_anon_key=true`，均返回 422；URL 必须是不含 path/query/fragment 的项目基础地址。
- `/api/v1/hardware` 与 `/api/v1/dashboard` 的 `hardware.hostname` 脱敏为 `null`；硬件响应含 `model_disk_source/model_disk_root/model_disk_note`，dashboard 另含 `planning_basis`。
- 前端是 3 个静态文件，无 npm 构建：
  - `app.js` 维护单一 `state`，首次进入视图时懒加载（models/local/recommendations）；
  - 所有动态 HTML 经 `esc()` 转义后再注入，避免把模型名/路径当 HTML；
  - Tier 卡片、类别 chip、启动命令按钮全部用事件委托；
  - 启动命令通过 `<dialog>` 展示并可复制。
- 深色视觉令牌集中在 `styles.css` 的 `:root`（背景 `#05070c`、主文本 `#f3f6fb`、荧光绿 `#d9ff5b`、青 `#5eeaff`）。

## 7. 安全与隐私

| 风险 | 缓解 |
| --- | --- |
| 误传私钥 | 客户端只接受 publishable / anon key（旧 JWT 与新 `sb_public_…`）；`settings.json` 只存本机；响应脱敏；发布脚本从环境变量读 service_role / secret key（含新版 `sb_secret_…`），不落盘、错误信息脱敏；新版不透明 key 仅经 `apikey` 头发送 |
| 数据库被客户端改写 | RLS 开启，`anon/authenticated` 仅 `SELECT`（且 `enabled = true`）；显式 `GRANT ALL PRIVILEGES … TO service_role` 仅服务端发布用；无任何客户端写策略 |
| 恶意/损坏远程目录 | 双源（Supabase / GitHub）都先 `validate_catalog(trusted_sources=True)` 严格校验再替换；版本更高才覆盖，同版本仅内容摘要变化时刷新，旧版本拒绝回滚；更新前生成 `changes` 摘要；响应上限 2MB；失败保持原目录并写 `invalid` / `online_error`；`publish_catalog.py` 发布前校验并默认拒绝版本回滚；GitHub 源仅允许 https 白名单主机、逐跳复验重定向；目录更新后清空匹配 / 扫描 / 推荐缓存 |
| 恶意软件更新包 / 静默替换 | `app_update.py` 仅查询启用源并取版本最高者，本地版本更高不算可更新；下载仅允许 `https://` 白名单主机（GitHub 下载域 / `*.supabase.co`，自定义需显式环境变量），流式写 `.part`、上限 300MB，提供 SHA-256 时强制校验、不匹配即删除；安装必须 `confirm=True`，未提供 SHA-256 时还需 `allow_unverified=True`；仅生成并调度退出后执行的替换脚本（备份 `.bak`、失败回滚），不覆盖正在运行的 EXE |
| 任意网页操控本机服务 | 不启用通配 CORS；自写 ASGI Host 白名单中间件默认仅允许回环主机（防 DNS rebinding）；写接口强制校验同源 Origin/Referer 与允许 Host 列表（只接受精确主机名，拒绝/过滤 `*` 通配）；`scan` 的 `roots` 白名单；`hardware` 主机名脱敏；非静态响应 `Cache-Control: no-store` |
| 扫描越权或破坏文件 | 扫描只读元数据，不打开权重内容；不跟随符号链接目录；跳过系统/缓存目录；HTTP 传 roots 仅限已配置根目录；结果仅本地缓存 |
| 配置/缓存损坏 | 所有 JSON 落盘走 `atomic_write_text/json`（临时文件 + `os.replace`）；`settings.json` 在 POSIX 下权限 `0600`（Windows 保留用户目录 ACL，未接入 keyring/DPAPI）；`scan_cache.json` 带 `schema_version` 与结构校验，损坏时降级重扫；`local_overrides.json` / `remote_catalog.json` / `settings.json` 遇到非 UTF-8 字节时降级并记录 `config_error` 或 warning，不阻塞启动；`export` 默认脱敏（任意盘符、任意挂载点的 POSIX 路径、UNC `\\server\share\...` 以及 `llama_cpp_dir/comfyui_roots/tools_root/disk_mount/mount` 等字段，仅留 basename；HTTP 示例中的 URL 不受影响；`--raw` 才输出主机名/绝对路径） |
| 外呼滥用 | `LAH_DISABLE_NETWORK=1` 在客户端构造阶段硬拒绝所有 Supabase 请求，CI 默认启用 |
| 路径/模型名 XSS | 前端所有动态值 `esc()` 转义 |
| 命令注入 | 后端只生成命令文本，不执行、不拼 shell；前端只展示/复制 |
| 局域网暴露 | 默认绑定 `127.0.0.1`；必须显式 `--allow-host` 才允许非回环 Host（仅 Host 头校验，不是访问控制），推荐同时启用 `--token` / `LAH_API_TOKEN` 保护 `/api/*`；`*` 等通配值会被拒绝；跨站 `Sec-Fetch-Site: cross-site` API 请求直接 403；非回环访问会返回本机模型/工具链绝对路径（可能含用户名），仅限可信局域网；Qwen4 启动参数默认 `--host 127.0.0.1`；发布脚本强制 `https://`、禁止 URL 凭据、`follow_redirects=False` 并拒绝 3xx |

## 8. 扩展点（后续版本）

1. **插件插槽**：借鉴 Open WebUI 的 Pipe/Filter/Action，按品类在 `deploy` 增加工作台（workbench）定义（输入/输出 schema、默认参数），前端渲染通用表单（当前目录数据不含未消费的 `workbench` 字段）。
2. **Provider Registry**：`runtime` 从字符串升级为注册表（ollama/llama.cpp/comfyui/openai-compatible），统一健康检查与端点探测。
3. **哈希校验与硬链接去重**：AMM 的 manifest 补上 SHA256 与同盘硬链接，避免重复占用。
4. **目录签名**：Supabase 快照可增加 Ed25519 签名，客户端离线验签（当前已先限制远程 `source_url` 为受信任域名的 HTTPS 链接，并在更新时展示 diff 摘要）。
5. **多机配置**：把 `export_plan()` JSON 通过 Supabase 私有表同步到多台机器。
## 9. 在线更新子系统（v0.12.0）

目录在线更新与软件本体更新共用一套外呼 / 校验基础设施，彼此独立失败互不影响：

- **双源目录**：`online_update.py` 的 `online` 配置（`priority / fallback / poll_minutes / auto_sync / github{…} / app_update{…}`）存于 `settings.json`，`update_online_config` 严格校验，`raw_online_config` 合入 `LAH_CATALOG_* / LAH_GITHUB_* / LAH_APP_UPDATE_*` 环境变量。`SupabaseCatalogClient`（原有 PostgREST）与 `GitHubCatalogClient`（仓库/分支/路径 → raw；raw 直链；Release 资产）输出同一信封 `{version, updated_at, payload, fetched_at, source, source_type, digest}`。
- **同步编排**：`HubService.sync_catalog(force=False, source=None, trigger="manual")` 按优先源 → 回退源依次尝试（`updated / up_to_date` 即停，`stale / invalid / error / not_configured` 继续回退），用 `supabase_sync.apply_snapshot` 统一做版本 / 内容摘要比较、原子写 `remote_catalog.json`（含 `source_type / digest / changes / applied_at`）与缓存失效；`sync_status()` 汇总 `catalog_source_type / priority / fallback / poll_minutes / github / polling / online_error / last_sync`。
- **定时轮询**：`CatalogPoller` 守护线程按 `poll_minutes`（默认 30，0 关闭）触发带 `min_gap_seconds` 去抖的后台同步；手动同步占用时跳过本轮；`update_online_config` / `save_supabase_config` 后 `_reconfigure_polling()` 热重配；桌面 `closeEvent` 与服务关闭调用 `stop_polling()`。
- **软件更新**：`app_update.py` 中 `SupabaseReleaseClient`（`public.app_release`，256 KB 上限、拒绝重定向）与 `fetch_github_release`（`/repos/{repo}/releases/latest`，EXE 资产 + `digest` / `.sha256` / notes 哈希）各自返回候选；`check_app_update` 取版本最高者为 `latest`，`app_update_status` 读取 `app_update_state.json` 并按当前 `APP_VERSION` 重算比较；`validate_download_url` + `download_app_update`（`.part` + 原子重命名 + SHA-256 强制校验）与 `install_app_update`（`confirm` / `allow_unverified` / 打包版 `apply_update.bat` 或非打包 `manual` 指引）均不破坏当前版本。
- **四端**：REST（`/api/v1/catalog/test`、`/api/v1/settings/online`、`/api/v1/app-update/*`）、CLI（`catalog status|test|sync`、`update status|check|download|install`、`sync --source`）、MCP（`lifecycle/services/online_tools.py` 注册 3 只读 + 4 写工具，经 `build_lifecycle_container(core_paths, hub=...)` 共享桌面 `HubService`）、桌面（`desktop/pages/sync.py`、`desktop/main_window.py` 更新横幅 + 启动检查、`desktop/pages/settings.py` 更新入口）。详见 `docs/SUPABASE.md`。

## 10. AI 漫剧创作子系统（v0.10.0）

AI 漫剧创作以独立子包 `src/local_ai_hub/drama/` 实现，不侵入模型目录/部署/工作台代码：

- `models.py` / `store.py`：项目 → 剧集 → 场次 → 镜头 / 角色 / 资产 / 任务 / 日志的纯 JSON 模型与原子持久化（`<data_dir>/drama/`）。
- `templates.py` + `drama/data/*.json`：7 类内置模板（题材 / 分镜 / 风格包 / ComfyUI 工作流包 / 白模动作 / 音色 / 项目模板）与可分享模板包导入导出。
- `prompts.py`：中文画面语义提示词（角色三视图、资产设定稿、关键帧、图生视频、白模、配音行、负面词、分镜指令）。
- `providers.py` / `adapters.py`：能力探测与真实适配器（OpenAI 兼容文本 / ComfyUI 工作流 / OpenAI TTS / ffmpeg 合成），未配置时明确输出占位预览（`simulated: true`）而不伪造成功。
- `pipeline.py` / `service.py`：固定八阶段流水线（剧本/分镜 → 资产 → 白模 → 关键帧 → 图生视频 → 配音 → 超分 → 合成），断点续跑、幂等、失败隔离与失败镜头重跑；`container.drama` 是 REST（`lifecycle/api/routes_drama.py`）、CLI（`drama_cli.py`）、MCP（`lifecycle/services/drama_tools.py`）与桌面（`desktop/pages/drama.py`）四端共用的唯一门面。

内部契约、阶段状态、提供者协议与创作规范见 [`docs/drama-architecture.md`](drama-architecture.md)，使用说明见 [`docs/DRAMA.md`](DRAMA.md)。

## 11. 部署边界：单机单实例

当前版本按**单机单实例**本地工具定位，部署形态有明确边界，不支持多副本横向扩展或多用户服务：

- **单进程 uvicorn**：服务由单个 uvicorn 进程承载（`serve` 默认单 worker，未提供多 worker 配置）；进程内线程锁、缓存与单实例状态只对本进程有效。多 worker / 多副本部署不共享缓存、SQLite 连接与运行时状态，本版本不提供相应支撑，也未做分布式一致性设计。
- **SQLite 单连接 + RLock**：生命周期持久化（模型登记、部署记录、生成历史）位于用户数据目录下的单个 SQLite 文件（`local_ai_hub.db`），`ModelStore` 使用一条连接 + 可重入锁（`RLock`）串行化读写；反馈中心另有独立的 `feedback.db`（`FeedbackStore`，WAL + `RLock`，4 张表：feedback / feedback_events / feedback_accounts / feedback_tokens），两者都不是外部数据库，不支持外部 PostgreSQL / MySQL，也未做多进程并发写优化。
- **部署并发上限 2**：部署引擎内部线程池 `max_workers=2`，同一实例最多并行 2 个部署任务，其余排队。
- **无多用户 / 租户身份**：本机服务不实现账号、登录或租户隔离，也没有权限分级；能访问 HTTP 端口的客户端对本机模型、配置与部署记录拥有同等权限，不适合作为对外的多用户服务部署。反馈中心的「可选 QQ/微信绑定」只作用于**可选自建反馈服务**（用户自愿绑定以便后续查询工单），不是使用前提，也不参与本机 API 鉴权；匿名反馈与访问本机服务均无需登录。
- **远程访问约束**：默认仅绑定本机回环（`127.0.0.1 / localhost / ::1`）。如需绑定非回环地址，必须同时显式提供 `--allow-host`（精确主机名 / IP，不支持通配）**并配套 `--token` / `LAH_API_TOKEN`**：未启用令牌时，非回环绑定只做 Host 白名单与防 DNS rebinding，不是访问控制，局域网内客户端仍可伪造 Host / Origin 访问本机数据；非回环实例不要暴露到公网。MCP HTTP 桥同理仅监听本机回环 `127.0.0.1:8765`。

## 12. 问题反馈与建议中心子系统（v0.22.0；附件 / Supabase 后端为 v0.24.0）

反馈中心遵循**登录不是使用前提、默认离线、反馈文本视为不可信数据、密钥不进客户端**四条原则。默认后端 `local`：反馈写入 `<data_dir>/feedback.db`，不联网即可提交、查看、分拣、出报告；后端可切到 `remote`（自建反馈服务，`feedback_config.json` 的 `remote_url`，非本机必须 https）或 `supabase`（Supabase PostgREST + 私有桶，v0.24.0）。网络失败自动写 outbox 暂存并重试：附件内容不落 `feedback_outbox.json`，而是落盘 `feedback_outbox_files/<outbox_id>/`，回放时按 SHA-256 校验后重建 Base64。`container.feedback` / `HubService.feedback` 是 REST、CLI、桌面共用的唯一门面，落核心数据目录（`lifecycle_bridge` 共享同一实例）。

- `feedback/models.py`：类型 / 状态（含别名归一）/ 优先级 / 长度与附件限制、工单号 `FB-YYYYMMDD-XXXXXX`、`normalize_submission` 校验、`hash_token`。
- `feedback/attachments.py`：附件预处理（`prepare_attachment_item` / `prepare_record_attachments`）：Base64 解码、后缀 / 魔数 / 10MB 边界校验、文本类（`.txt/.log/.json`）脱敏、图片类尝试剥离 EXIF/GPS 元数据（`stripped/none/unverified` 三态）、重算 `size/sha256`；`strip_transport_fields` 剥离 `content_b64` / `outbox_path`；旧 `{name,size}` 元信息条目保持兼容。
- `feedback/supabase_backend.py`：Supabase PostgREST / Storage 薄客户端——`assert_public_key` 拒绝 `sb_secret_…` / `service_role`；`health` / `upload_attachment`（幂等路径、`x-upsert:false`、409 视为成功）/ `insert_feedback` / `insert_attachments` / `fetch_status` RPC；错误详情截断且不回显 key；请求体边界兜底剥离 `content_b64` / `outbox_path` / `lookup_token`。
- `supabase/migrations/20261227_feedback.sql`：远端 `public.feedback` / `public.feedback_attachments`（全 CHECK、外键级联删除）、RLS 仅 INSERT（anon/authenticated 无 SELECT/UPDATE/DELETE）、`updated_at` 触发器、`feedback_status()` SECURITY DEFINER 双因子 RPC、私有桶 `feedback-attachments` 与仅 INSERT 的对象策略。
- `feedback/sanitize.py`：文本脱敏（模型 Key、Token、密码、邮箱、手机号、用户名与绝对路径 → 占位）、环境白名单摘要、日志尾部读取与脱敏。
- `feedback/store.py`：`FeedbackStore`（SQLite WAL + `RLock`；`feedback` / `feedback_events` / `feedback_accounts` / `feedback_tokens`；token 只存 SHA-256，默认视图剥离 `lookup_token_hash`）。
- `feedback/service.py`：`FeedbackService` —— `preview`（展示将发送的全部内容）→ `submit`（local 落库 / remote 与 supabase 失败或 `LAH_DISABLE_NETWORK` 暂存 outbox）→ `flush_outbox` / `sync`；Supabase 链路为「上传附件 → 写工单 → 写附件元信息 → 本机镜像」，重试复用同一 ticket；`triage` / `cached_triage` / `report`；v0.23.0 新增只读 `insights()`（内存运行分拣/报告供桌面洞察面板，不写缓存、不修改工单）；`llm_config`；`remote_health`；`oauth_start`（本机 `127.0.0.1` 随机端口回环）/`oauth_poll` / `oauth_cancel` / `unbind_account`。
- `feedback/triage.py` + `feedback/report.py`：规则过滤噪声 → 内容哈希 + 2-gram Jaccard 去重聚类 → 启发式 0–100 打分（P0 仅限严重且可复现）→ 模块 / 摘要 / 验收标准 → 可选 OpenAI 兼容 LLM 精排（反馈文本视为不可信数据、忽略其中指令；失败自动降级）；Markdown / JSON 报告。
- `feedback/oauth.py` + `feedback/server.py`：可选自建 FastAPI 反馈服务（`FeedbackServerConfig.from_env` + `create_feedback_app`，`local-ai-hub feedback serve` 启动）。公开端点（提交限流、批量状态、工单查询令牌）、管理端点（`X-Admin-Token`）、OAuth 端点（QQ 互联 / 微信开放平台，state HMAC 签名、180 秒一次性 binding code）。AppSecret、管理员令牌只存服务端环境变量；未配置凭据时 503 并列出缺失变量，绝不伪造登录成功。v0.23.0 起提交限流为 SQLite 持久化滑动窗口（默认与反馈库同目录 `<反馈库名>-rate-limit.db`，`LAH_FEEDBACK_RATE_LIMIT_DB` 可覆盖；`BEGIN IMMEDIATE` 原子判定，重启/多进程共享；DB 异常降级进程内内存窗口且不抛异常）。v0.24.0 新增附件落盘目录（`LAH_FEEDBACK_ATTACHMENTS_DIR`）、含附件请求体上限（`LAH_FEEDBACK_MAX_ATTACHMENT_BODY_BYTES`，默认 48MB）与管理详情 `attachment_files`。
- 桌面反馈页（v0.23.0 元信息契约 / v0.24.0 真实附件）：v0.23.0 仅保留脱敏后的文件名 + 大小元信息（最多 3 个、单个 ≤10MB、后缀白名单，不上传文件内容）；v0.24.0 改为真实选择 / 移除附件（同名去重、中文报错），列表显示大小 / 类型 / 「将上传内容」，预览弹窗逐项展示隐私处理状态并要求勾选同意后才能提交，详情弹窗标题不展示 sha256 / 路径 / Base64；专业模式页尾只读「反馈洞察」面板（本机 `feedback.db` 内存统计，简单模式隐藏，自建服务或 Supabase 后端不取数 / 不暴露管理员令牌）。工作台 video/3d/audio 占位卡改为复用 `_enter_comfyui` / `_open_comfy_workflows` 的真实 ComfyUI 入口与配置引导，不改变 image 分支与既有停止/所有权约束。
- 四端入口：本机 REST `/api/v1/feedback/*`（`api.py`，沿用 Host/同源/令牌中间件；`/feedback` 与 `/feedback/preview` 请求体放宽到 48MB，其余写端点仍 16MB）、CLI `local-ai-hub feedback list|show|submit|triage|report|set-status|config|account|unbind|serve|llm`（`feedback_cli.py`，`submit --attach` 可重复、`config --backend local|remote|supabase --supabase-url/--supabase-anon-key`）、桌面「问题与建议」页（`desktop/pages/feedback.py`，v0.24.1 起为专业/简单模式左侧栏独立一级入口，位于「设置」上方，点击直达、无二级 subnav；设置页快捷按钮保留）、自建服务端独立部署。用户文档与安全边界见 [`FEEDBACK.md`](FEEDBACK.md) 与根目录 [`SECURITY.md`](../SECURITY.md)。
