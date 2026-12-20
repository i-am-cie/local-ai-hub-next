# Local AI Hub

> **一句话：** 扫描你电脑上已经装好的本地模型，按「轻松 / 中等 / 吃力 / 榨干」四档给出能直接跑的方案，并用 Supabase 在线刷新 2026 最新模型目录。

[![CI](https://github.com/i-am-cie/local-ai-hub-next/actions/workflows/ci.yml/badge.svg)](https://github.com/i-am-cie/local-ai-hub-next/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-d9ff5b.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-5eeaff.svg)](pyproject.toml)
[![FastAPI](https://img.shields.io/badge/API-FastAPI-009688.svg)](https://fastapi.tiangolo.com/)

面向 **8GB 显存 + 16GB 内存** 笔记本的本地 AI 配置与全生命周期管家。CLI/Web 核心负责三件事：**看清本机资产、给出四档位可执行配置、把模型目录做成可联网更新的活数据**；原生 Windows 桌面端进一步提供一键确认部署、应用内工作台（简单/复杂双模式）、第三方模型统一接入、智能管家、MCP 与技能管理（含 UI/UX Pro Max）。

![Local AI Hub 总览（深色主题）](docs/screenshots/dashboard.png)

![榨干档位：本机全资产上阵](docs/screenshots/tiers-extreme.png)

---

## 目录

- [为什么是它](#为什么是它)
- [四档位：从轻松到把机器榨干](#四档位从轻松到把机器榨干)
- [参考机实测：207 GB 资产怎么被用起来](#参考机实测207-gb-资产怎么被用起来)
- [快速安装](#快速安装)
- [基础使用](#基础使用)
- [Supabase 在线更新模型目录](#supabase-在线更新模型目录)
- [模型目录的时效性原则](#模型目录的时效性原则)
- [项目结构](#项目结构)
- [开发与测试](#开发与测试)
- [调研与设计依据](#调研与设计依据)
- [用户反馈入口](#用户反馈入口)
- [License](#license)

---

## 为什么是它

| 痛点 | Local AI Hub 的做法 |
| --- | --- |
| 电脑里模型越装越多，不知道哪个能跑、要卸载多少层 | 只读扫描 ComfyUI / HuggingFace / Ollama / llama.cpp / AI 工具目录；内置 29 个目录模型（目录 v11，含 15 个可下载 + 14 个本机专属条目，配对的本地/可下载条目共享 `family`），14 个本机专属条目与 5 个 Ollama 条目（`downloadable: true`，按 `model:tag` 命中本机 manifest）共 19 个带 `local_match` 特征，可自动匹配本机权重（也可在 `local_overrides.json` 用自己的文件名覆盖），算出工作集与显存/内存/SSD 预算；干净的 16GB/32GB 机器四档位均可覆盖 6 个品类（8GB 参考机的轻松档在 0.75GB 显存预留下可能把 6.94GB 的 SDXL 判为不足） |
| 网上「8GB 显存推荐」互相矛盾，还停留在 2024 年 | 目录更新到 **2026-12-18**：Qwen4-35B-A3B、Qwen3.8-27B、Qwen3.5-9B、Gemma 4、Qwen-Image 2.1、MiniMax H3、SeedVR2、TRELLIS 2、Hunyuan3D 2.1、IndexTTS 2.5、CosyVoice3 |
| 推荐清单只是「模型名」，落地还要自己查量化、端口、启动参数 | 每个模型带量化体积、许可证、运行时、`source_url` 和可直接复制的启动命令；本机已有模型优先复用 |
| 新模型两个月一代，客户端发版跟不上 | 目录快照存 Supabase `model_catalog` 表，客户端只读拉取；版本更高才覆盖，旧版本拒绝回滚；自动给「未安装且硬件可跑」的新模型打推荐 |
| 桌面工具依赖多、安装重 | 单进程 FastAPI + 零构建深色前端，clone 后 `pip install -r requirements.txt` 即可一条命令启动，SQLite 都不需要 |

核心原则：**默认面向 8GB 显存 / 16GB 内存标定，显存规划上限为检测到的实际显存扣除 0.75 GB 桌面/驱动预留，内存规划预留按系统取值（Windows 4 GB / macOS 3.5 GB / Linux 3 GB，且不低于档位配置）；16/24GB 卡会自动全量驻留更大的模型，纯 CPU 机器走独立分支（不做虚假的 SSD 流式、限制模型体积上限）。整档方案还会输出 `disk_budget`，汇总下载体积 + 页面文件与目标盘剩余空间，超出时给出警告。不伪造「能跑」——每档都写清楚卸载、SSD 流式、耗时与 OOM 风险。**

> 已知限制：多 GPU 机器只取显存最大的一张作为 CUDA 加速卡，不合并多卡显存；非 NVIDIA GPU 会保留在硬件列表中，但当前仍以 CPU 方式规划（macOS 上会通过 `sysctl` / `system_profiler` 识别 CPU 与 Apple Silicon 统一内存 GPU，并明确标注仍按 CPU 规划）。

---

## 四档位：从轻松到把机器榨干

四档位不是简单换模型，而是四套不同的资源策略：

| 档位 | 定位 | 资源策略 | 文本 | 图像 | 视频 | 超分 | 语音 | 3D |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **轻松** Easy | 轻量日常，即开即用 | 全量驻留，不卸载，秒级 | Qwen3.5 4B / Gemma 4 E4B | SDXL 1.0 * | LTX-Video 2B | RealESRGAN x4plus | CosyVoice3* + faster-whisper | TripoSR |
| **中等** Balanced | 8GB 甜品区 | 少量内存卸载，质量/速度平衡 | Qwen3.5 9B | SDXL 1.0 * | LTX-Video 2B | RealESRGAN x4plus | CosyVoice3* + faster-whisper | TripoSR |
| **吃力** Hard | 压满 8GB 显存 + 16GB 内存，再借 SSD 页面文件 | 12GB 内存卸载 + 12GB SSD 流式 | Qwen3.8 27B* / Qwen3.6 35B-A3B* / Gemma 4 12B | Qwen-Image 2.1* / Edit 2511* | Wan 2.2 TI2V 5B | SeedVR2* / RelayVSR* / RealESRGAN x4plus | IndexTTS 2.5* / CosyVoice3* / faster-whisper | TRELLIS 2 / Hunyuan3D 2.1* |
| **榨干** Extreme | 本机全资产上阵，按实测调优参数推到物理极限 | 12.5GB 内存卸载 + 48GB SSD 流式 + 阶段串行 | Qwen4-35B-A3B（128K ctx、ncmoe=38） | Qwen-Image 2.1 + Edit 2511 + 全 LoRA | MiniMax H3 Ref2VA 33B + FL2V/Ref2V/Pika LoRA | SeedVR2 + RelayVSR + RealESRGAN + RIFE 补帧 | IndexTTS 2.5 + CosyVoice3 + faster-whisper | TRELLIS 2 + Hunyuan3D 2.1 |

> \* 带 `*` 的条目是参考机上已安装的本机专属权重；普通干净机器上未命中的本机专属条目会自动回退到可下载目录模型（如 `Qwen3.5 4B/9B` Ollama、Gemma 4、`faster-whisper-medium`、RealESRGAN x4plus、TripoSR / TRELLIS 2）。8GB 参考机（0.75GB 显存预留）在干净环境下轻松档的 SDXL 1.0（约 6.94GB）会判为显存不足，实际覆盖 5/6；16GB/32GB 对照机四档位均可覆盖 6/6。

**榨干档位的真实配置（不是保守演示）**

- 文本：本机 `{MODEL_ROOT}` 下已有 Qwen4-35B-A3B-Uncensored-AD-IQ3_S（两分片 29.8GB + F16 mmproj），通过 `{TOOLS_ROOT}/start-llama-server.ps1` 启动：`-ngl 99 -ncmoe 38 -c 131072 -b 4096 -ub 1024 -t 16 -tb 16 --reasoning-budget 0 --port 8081`。脚本注释记录 **ncmoe=38 解码 15.7 tok/s**（ncmoe=34 为 9.6），模型放 NVMe SSD 做磁盘流式。本机路径不写死在代码/目录里，按 [`examples/local_overrides.example.json`](examples/local_overrides.example.json) 把模型/工具目录填到 `~/.local-ai-hub/local_overrides.json`（`model_roots / comfyui_dir / llama_cpp_dir / tools_root`），也可直接在控制台「本机扫描 → 模型与工具目录配置」保存并热重扫；对应环境变量 `LAH_TOOLS_ROOT` / `LLAMA_CPP_DIR` / `COMFYUI_DIR` 优先于配置文件。
- 图像：Qwen-Image 2.1 INT8（6.76GB）+ Qwen3.5-9B 编码器（8.82GB）；Qwen-Image-Edit 2511 Q4_K_M（11.96GB）+ Lightning 4-step、多角度、一致性 LoRA + Qwen2.5-VL-7B 编码器。
- 视频：MiniMax H3 Ref2VA 33B INT8（19.53GB）+ Qwen3-VL-32B NVFP4（14.61GB）+ 视频/音频 VAE + FL2V turbo 8-step / Ref2V turbo 4-step / Pika Flex Ref2VA / H3 turbo v4 LoRA；配套 `ComfyUI-H3-Motion-Context`、`ComfyUI-Drama3Panel` 自定义节点。**官方社区最低 12GB 显存 + 32GB 内存，8GB+16GB 属于超极限尝试**，需要 640×360、低帧数、64GB 页面文件，且许可证有地区限制。
- 超分/补帧：SeedVR2 7B INT8 + EMA VAE（960×540 ×2 → 1920×1080）、RelayVSR ×2 LightX2V、RealESRGAN x4plus / 4x-UltraSharp、RIFE 4.7。
- 语音：IndexTTS 2.5、CosyVoice3-0.5B-2512、faster-whisper medium + small。
- 3D：TRELLIS 2 INT8 + shape/texture VAE + DINOv3 ViT-L（`{TOOLS_ROOT}/TRELLIS2` 512/1024/1536 工作流）、Hunyuan3D 2.1 便携版双栈（约 25GB）。

「榨干」档位会把这些**全部**列进「本机全资产上阵」清单，不只展示每类一个首选；执行时按「LLM → 图像/编辑 → 视频 → 超分 → 3D → 语音」阶段串行，避免同时抢内存。

> 上表是**参考机（已安装 14 个本机专属条目）**的方案。普通干净机器上，未安装的 `local_match` 本机专属条目不会进入首选或下载量统计，而是回退到可下载的目录模型：语音有 faster-whisper-medium，超分有 RealESRGAN x4plus，3D 有 TRELLIS 2 / TripoSR（四档位都能覆盖文本/图像/视频/超分/语音/3D 六类）；空品类卡片会说明真实原因（例如目录无候选或硬件不满足），不会在最高档仍建议「切换到更高档位」。

---

## 参考机实测：207 GB 资产怎么被用起来

在参考实机（i7-13700HX · RTX 5060 Laptop 8GB · 15.72GB 内存 · Windows 11 · D/E 两块 NVMe）上只读扫描结果：

| 指标 | 结果 |
| --- | --- |
| 扫描模型单元 | **44 个**（ComfyUI 权重、组件、LoRA、VAE、GGUF 分片、TTS/ASR/3D 目录） |
| 模型总体积 | **207.16 GB** |
| 命中目录条目 | **14 个**：Qwen4-35B-A3B、Qwen-Image 2.1、Qwen-Image-Edit 2511、MiniMax H3 Ref2VA、SeedVR2、RelayVSR、CosyVoice3、IndexTTS 2.5、faster-whisper medium/small、TRELLIS 2、Hunyuan3D 2.1、RealESRGAN/UltraSharp、RIFE 4.7 |
| 扫描耗时 | 约 0.2–0.6 秒（仅读元数据，不读权重内容） |
| 未匹配组件 | Qwen3-VL-32B / 8B、Qwen2.5-VL-7B、Qwen3.5-9B 文本编码器、MiniMax H3 视频/音频 VAE 与 LoRA、Hunyuan3D DiT/PaintPBR、DINOv2 giant 等 —— 作为「本机资产」展示，不强行算作独立模型 |

> 以上为**参考机早期全量资产快照**（207.16 GB / 44 单元 / 14 命中）；同一台参考机在精简重复模型后的复测结果为 **35 个模型单元 / 125.9 GB / 10 个目录命中**，不同机器与不同时间的扫描结果都会不同。默认根目录由用户目录、`LAH_MODEL_ROOTS`（按 `os.pathsep` 分隔：Windows 用 `;`，Linux/macOS 用 `:`）和 `~/.local-ai-hub/local_overrides.json`（`model_roots / comfyui_dir / llama_cpp_dir / local_match`）驱动，代码不内置任何作者机器的盘符路径。

---

## 快速安装

需要 **Python 3.11+**（推荐 3.12）与 Git。

### Windows PowerShell

```powershell
git clone https://github.com/i-am-cie/local-ai-hub-next.git
cd local-ai-hub-next

python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
# requirements.txt 直接指向 `-e .`，依赖以 pyproject.toml 为单一来源
pip install -r requirements.txt
```

### macOS / Linux

```bash
git clone https://github.com/i-am-cie/local-ai-hub-next.git
cd local-ai-hub-next
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
# requirements.txt 直接指向 `-e .`，依赖以 pyproject.toml 为单一来源
pip install -r requirements.txt
```

### 一键开发脚本

```powershell
# Windows：创建 .venv、安装依赖，并直接启动服务
powershell -ExecutionPolicy Bypass -File scripts/dev.ps1 -Serve
```

```bash
# macOS / Linux
bash scripts/dev.sh --serve
```

启动后打开 **http://127.0.0.1:8765**。`serve` 默认在后台扫描一次本机模型目录（`--no-scan` 可关闭，不阻塞启动）；前端在从未扫描过时也会触发一次扫描。也可以手动 `local-ai-hub scan`。

> 默认把缓存、设置写到 `~/.local-ai-hub/`，不会污染仓库；用 `--data-dir` 或 `LAH_DATA_DIR` 可以改。

### 原生桌面应用（PySide6，无 WebUI、不监听 HTTP WebUI 端口）

v0.5.0 的原生 Windows 桌面客户端同时保留 v0.3.x 的规划/目录/扫描/在线更新能力，并补齐完整的模型全生命周期管理与 AI 漫剧创作入口：

- **规划与目录**：总览、四档位方案、性能中心、模型目录、本机扫描、在线更新、设置（数据目录 / 诊断导出 / 工具链探测）
- **部署与管理**：模型广场、部署中心（预检 → 运行时 → 下载 → 配置与扩展 → 依赖安装 → 启动 → 服务验证）、模型库（平台托管 + 本机第三方模型统一入口）
- **应用内使用**：模型工作台（文本 / 图像 / 视频 / 3D），简单模式与复杂模式双模式切换及独立功能开关；内置「AI 漫剧创作」卡片，自动发现并按需启动本机 ComfyUI（默认 `127.0.0.1:8188`），一键在浏览器进入已保存的漫剧工作流，支持目录/端口/自动启动配置
- **本机模型自动同步**：启动桌面端时后台自动扫描各固定磁盘的常见模型目录（`llm/models`、`models`、`hf_models`、`AItools`、`asr_models`、ComfyUI 便携目录等），自动匹配本机已装模型并刷新四档位方案（8G 显存 / 16G 内存等档位直接基于真实模型排布）
- **编程工具一键接入（v0.4.2）**：「编程接入」页把本机文本模型（GGUF / Ollama）一键写入 DSH、Claude Code、Codex、OpenClaw、OpenCode 配置并生成启动脚本，支持单个或一键接入全部已装工具；写入前自动备份原配置，不改动已有 provider / MCP 配置
- **模型来源选择（v0.4.3）**：模型广场支持「模型来源」筛选（全部来源 / 官方模型 / 社区无审查）与社区 abliterated 模型通过 Ollama 一键拉取；默认推荐仍优先官方模型，详情弹窗与部署确认框展示来源和风险提示
- **社区口碑选型刷新（v0.4.4）**：模型广场支持「只看社区口碑精选」筛选、调研摘要条与详情弹窗社区口碑卡片；8GB 显存 + 16GB 内存默认推荐 Qwen3.5 9B
- **国内外社区调研与下载加速（v0.4.8）**：实地调研 Hugging Face、GitHub、魔搭、魔乐、AtomGit、国家超算互联网、OpenCSG、OpenI、OpenBMB、模力方舟与 HF-Mirror，目录扩至 47 个模型（官方 35 + 社区无审查 12，文本 32），新增 Qwen3.5 2B / 0.8B 超轻量档；35 个官方模型补全 73 条已校验的魔搭 / AtomGit / OpenCSG 直达链接，模型广场新增「社区资源」弹窗，详情新增「社区与镜像」；「模式与开关 → 部署与存储配置」可切换 HF 官方 / hf-mirror.com 下载源，失败自动回退另一个源
- **退出临时目录清理修复（v0.4.9）**：技能搜索在冻结版改为进程内执行，不再二次启动单文件 EXE 辅助进程，消除偶发的 `Failed to remove temporary directory` 弹窗
- **左侧导航整合（v0.6.0）**：将原来 16 个平铺入口收敛为 7 个一级分组，同类/从属页面收进分组内的顶部子导航（子页面地址与深链保持兼容）：
  - **方案与性能**：四档位方案、性能中心
  - **模型中心**：模型目录、模型广场、在线更新
  - **部署与资产**：部署中心、模型库、本机扫描
  - **工作台**：工作台、编程接入
  - **智能管控**：智能管家、MCP 集成、技能管理
  - **系统设置**：设置、模式与开关
  - 总览保持单独入口；点击左侧分组进入该组默认页面，组内用顶部胶囊标签切换；只有单个页面的分组自动隐藏子导航
- **环境引导向导与本地模型打磨（v0.7.0）**：
  - **首启「环境引导」向导**：全新数据目录首次启动自动进入 6 步向导（硬件体检 → 本机检测 → 选择路线 → 挑选组件 → 安装部署 → 完成接入），检测电脑里以前装过的模型、LoRA / VAE / 编码器等配套组件与工具链，并逐项解释「这个模型是干什么用的」；按本机已有资产推荐路线（AI 漫剧创作全套 / 文本与编程 / 多媒体 / 轻量入门 / 自定义），本机已有的直接复用，缺的从目录推荐并一键部署；完成后可随时从左侧「环境引导」重新打开（`LAH_SKIP_ONBOARDING=1` 可跳过自动进入）
  - **模型库显示用途**：模型卡片新增「用途 · 角色：说明（何时使用）」一行；第三方扫描接入的模型只读登记，不再显示不可用的「启动」按钮
  - **llama-server（GGUF）接入打通**：工作台对话、智能管家与 `chat_with_model` 支持 OpenAI 兼容的 `/v1/chat/completions` 端点；本机扫描会探测运行中的 llama-server（默认 `http://127.0.0.1:8081`，用「编程接入」里的服务地址）并登记为可对话模型；Codex 接入改用 `wire_api = "chat"`，Claude Code 明确标注需要 Anthropic→OpenAI 翻译代理
  - **终端与 MCP 可用的引导能力**：`local-ai-hub onboard [report|routes|plan|deploy|state|reset] [--route drama] [--json]`；MCP 新增 `get_onboarding_state` / `get_environment_report` / `list_onboarding_routes` / `deploy_onboarding_route`
  - **审计文档**：`docs/local-assets-audit.md`（本机约 199.9 GB 模型资产分类盘点与作用说明）、`docs/polish-audit.md`（打磨点审查报告）
- **外部 MCP 工具桥接、统一扫描口径与向导 REST API（v0.8.0）**：
  - **外部（上游）MCP 服务器接入**：左栏「智能管控」新增「**外部工具**」页（桌面端共 18 个页面），可自动发现本机 `D:\AItools\mcp\blender-mcp`（HTTP 桥 `127.0.0.1:8765/mcp` 优先、自动回退 stdio `python -m blender_mcp`，Blender addon `9876`），也可手动登记 `http`（Streamable HTTP）/ `sse`（旧版 HTTP+SSE）/ `stdio` / `auto` 四种传输的任意 MCP 服务器；探测后每台服务器的工具以 `ext__<服务器>__<工具>` 的形式进入 MCP 服务端与智能管家（系统提示词自动列出），因此可以用本地文本模型说一句话让 Blender 干活（「本地文本模型 → 智能管家 → blender-mcp → Blender」）。支持按服务器启用 / 停用、按工具屏蔽 / 放行、在线测试调用（带参数 JSON 校验与输出面板）；外部工具一律按写操作处理，受 `mcp_write_access` 门控。REST：`/api/external-mcp/*`（含 `/ports`、`/discover`、`/servers`、`/call`）；CLI：`local-ai-hub external-mcp [list|discover|ports|probe|tools|add|remove|enable|disable|block|call]`；MCP 管理工具新增 7 个（内置工具共 **37** 个：21 只读 + 16 写）
  - **扫描与品类口径统一**：新增 `model_dir_catalog.py` 作为单一事实来源，核心 `scanner.py` / `service.py` 与生命周期 `discovery.py` 的 ComfyUI 目录表、自动发现布局、品类关键词与统计函数全部从它派生；两边扫描结果新增 `asset_stats` 附加块，`by_category` 一律重算，旧字段与旧公开名全部保留
  - **环境引导 REST API 与 Blender 组件**：新增 `/api/onboarding/*` 16 个端点（state / status / summary / guide / report / routes / plan / deployments 与 start / step / route / choice / skip / complete / reset / deploy）；`drama` 与 `custom` 路线新增可选组件「Blender」与「blender-mcp」（已安装时显示「复用本机」，未安装给出手动安装提示与端口检测详情）；路线推荐改为只按模型类组件覆盖度判定，不再被已装工具带偏
- **启动终端弹窗修复（v0.5.3）**：修复打开软件时弹出多个黑色终端窗口的问题——冻结版探测系统 Python 解释器（`py -3` / `python` / `python3` / 常见安装目录）时补上 `CREATE_NO_WINDOW` 并缓存探测结果，同一候选列表只探测一次；同时为虚拟环境探测、Ollama 删除模型与进程结束命令补全隐藏窗口标志
- **MCP HTTP 服务冻结版修复（v0.5.2）**：修复打包 EXE 中开启 MCP HTTP 服务时出现 `Unable to configure formatter 'default'` 的问题——启动 uvicorn 时传入 `log_config=None`，不再执行其默认 logging 字典配置（冻结环境无法动态导入 `uvicorn.logging` 格式化器），交由桌面应用自身的日志配置处理
- **部署可信度与体验修复（v0.5.1）**：
  - **一键部署与页面策略一致**：修复推荐策略切换后一键部署仍按「均衡」取清单的问题；确认弹窗明确展示推荐策略、部署档位、待部署模型数、已存在/将跳过数量，并按页面当前清单提交
  - **性能中心逐档位解释**：显存计算器新增四档位评估表，区分「超出档位限制」「硬件不足」「需要内存卸载」「可以运行（有 OOM 风险）」与当前实时资源状态；「当前需释放资源」给出显存/内存缺口与释放建议，不再把均衡档位限制误报为电脑不能运行
  - **缺失遥测不再乐观估计**：nvidia-smi 实时显存缺失或可用内存不可读时当前状态显示「当前无法确认（原因…）」，不把理论可运行当成当前可运行；纯 CPU 机器不再读取显存字段
  - **流式跑分**：Ollama 跑分改为 `stream=true` 实测首 token 延迟、冷启动、热启动首 token 延迟、提示词处理速度与生成速度；旧版非流式记录标注为「历史估算值」
  - **EXE 环境 Python 解释器修复**：冻结版不再把 LocalAIHub.exe 当作 Python；按「环境变量/配置覆盖 → 系统 Python（py -3 / PATH / 常见安装目录）」查找，找不到时显式提示「需要 Python 3.11+，未找到可用解释器」，启动命令不再出现 LocalAIHub.exe
  - **默认页面与部署确认**：默认进入「均衡策略 + 中等档位」，榨干档位标注为高级选项并提示流式加载/OOM；部署前展示预计空间、当前可用空间、预计时间、下载源与备用源，磁盘空间不足时预检直接拦截
  - **下载与任务可靠性**：`.part` 临时文件下载、失败自动重试、下载完成 SHA-256 校验（提供哈希时）并在校验失败时删除损坏临时文件；部署任务支持暂停/继续、失败重试、保留失败原因与清理未完成文件
  - **模型详情可信度**：新增「适配可信度与数据来源」卡片，统一显示适配结论、数据时间、测试硬件、测试模式与可信度（高-本机实测 / 低-理论估算未在本机验证）
  - **已安装模型详情**：模型库与模型广场的详情弹窗均可查看可信度信息
- **性能中心与评审问题专项修复（v0.5.0）**：
  - **理论 / 当前双状态评估**：档位方案每个首选模型同时给出「理论可运行」与按当前空闲显存/可用内存计算的「当前可运行 / 当前需释放资源 / 当前不可运行」，并显示预计工作集、当前可用显存与缺口（GB）；总览与四档位方案显示当前可运行品类数
  - **可选推荐策略 + 可解释评分**：新增「均衡 / 极速 / 质量优先 / 低资源 / 已安装优先 / 极限榨干」6 种策略，按带权评分（硬件适配、质量、速度、稳定性、本地可用性、体积效率、编辑精选）选型，四档位方案页可实时切换并查看策略评分
  - **性能中心（新页面）**：本机 AI 跑分（调用本机 Ollama `/api/generate` 实测 tokens/s、首字延迟、总耗时，写入 `benchmarks.json` 并按硬件指纹匹配）、显存计算器（权重 + KV/激活开销明细与当前缺口）、运行时间预测（文本/图像/视频/音频/3D 分品类，可信度区分「本机实测」与「理论估算」）、硬件升级模拟器（对比当前/模拟显存+内存下的可运行模型数、最大模型与逐品类首选变化）
  - **模型库字段扩展**：模型详情补充格式、上下文长度、支持后端、参数规模与评测状态
  - **多显卡与后端探测**：硬件快照新增 `backends`（CUDA/ROCm/XPU/Metal/CPU 候选）、`multi_gpu`（显卡数、合计/单卡显存、是否支持分层卸载，明确多卡显存不直接相加），主卡优先选择空闲显存更高的 CUDA 显卡，非 NVIDIA 给出保守 CPU 规划说明
- **显存 / 内存实时刷新（v0.4.5）**：总览页「显存」「内存」环形仪表每 2 秒后台采样最新空闲显存、显存占用率与空闲内存并原地更新，仪表下方显示「实时监测 · HH:MM:SS 更新」；离开页面自动停止轮询，手动点击「刷新」会立即强制重探硬件，模型广场进入页面时也会刷新当前硬件压力
- **智能管控**：智能管家（用本地文本模型以自然语言管控平台）、MCP 集成（stdio + 可选本机 HTTP JSON-RPC，默认关闭）、技能管理（含 UI/UX Pro Max 设计规范、文档阅读与 BM25 检索）

桌面端与 CLI/Web 共用 `~/.local-ai-hub/` 数据目录；生命周期子系统（部署数据库、设置、日志、环境、生成输出）隔离在 `~/.local-ai-hub/lifecycle/`。`PySide6` 是可选桌面依赖，CI 未安装时 `tests/test_desktop.py` 自动跳过。

```powershell
# 安装桌面依赖（PySide6-Essentials + PyInstaller + editable 核心包）
.\.venv\Scripts\python.exe -m pip install -r requirements-desktop.txt

# 直接从源码启动原生桌面端
.\.venv\Scripts\python.exe -m local_ai_hub.desktop_app

# 打包单文件 Windows EXE → dist\LocalAIHub.exe（内嵌 0.8.0 版本信息、品牌图标、技能与设计文档）
powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1

# 打包后离屏冒烟测试（依次打开全部页面并退出）
$env:QT_QPA_PLATFORM = 'offscreen'
.\dist\LocalAIHub.exe --smoke-test --data-dir "$env:TEMP\lah-smoke"

# MCP stdio（供 Claude Desktop / Cursor / Cherry Studio 等外部代理直接调用）
.\dist\LocalAIHub.exe --mcp-stdio --data-dir "$env:USERPROFILE\.local-ai-hub"
```

源码运行与打包后的 EXE 使用同一套服务层；`--data-dir` 可临时覆盖数据目录。UI/UX Pro Max 设计规范与项目技能清单见 [`docs/SKILLS.md`](docs/SKILLS.md)、[`docs/DESIGN_SYSTEM.md`](docs/DESIGN_SYSTEM.md) 与 [`skills/registry.json`](skills/registry.json)。

---

## 基础使用

### 1）启动深色控制台

```bash
local-ai-hub serve --port 8765
# 或
python -m local_ai_hub serve --host 127.0.0.1 --port 8765
```

- `/`：深色控制台（总览 / 四档位 / 模型目录 / 本机扫描 / 在线更新）
- `/docs`、`/redoc`：FastAPI 自动 API 文档（Swagger UI / ReDoc 静态资源随包自托管在 `/static/vendor/`，附带各自 LICENSE 与 `VENDORED.md` 清单，不访问外部 CDN，兼容严格 CSP；CI 通过 `scripts/check_vendor.py` 校验哈希）
- `/api/v1/dashboard`：一次拿到硬件、目录、档位、本机扫描、推荐与新模型数量

### 2）命令行快速查看

```bash
# 检测硬件与本机工具链（CUDA、llama.cpp、ComfyUI、Ollama、Docker…）
local-ai-hub doctor

# 扫描本机模型（只读），命中目录条目并写入本地缓存
local-ai-hub scan

# 指定目录扫描（结果同样写入 scan_cache.json，后续 models --installed-only 可复用）
local-ai-hub scan --roots D:\models E:\llm\models

# 查看四档位（含规划基准与每条 fit 警告）；只看榨干档
local-ai-hub tiers
local-ai-hub tiers --tier extreme

# 搜索模型目录（--tier 只接受 easy/balanced/hard/extreme）
local-ai-hub models --category video
local-ai-hub models --tier extreme --query qwen4

# 导航到局域网（--allow-host 只是 Host 头白名单 / 防 DNS rebinding，不是访问控制；
# 建议同时加 --token 或设置 LAH_API_TOKEN，开启后 /api/* 需携带 Authorization: Bearer <token>）
local-ai-hub serve --host 0.0.0.0 --port 8765 --allow-host 192.168.1.50 --token my-secret-token
# --data-dir 放在子命令前或后都可以
local-ai-hub scan --data-dir ~/.local-ai-hub

# 导出 JSON 方案（默认脱敏：主机名置空、任意盘符/POSIX/UNC 绝对路径只留 basename、用户主目录记为 <用户目录>，中文斜杠描述保持原样；--raw 才导出完整内容）
local-ai-hub export --scan --output local-ai-hub-plan.json
```

### 3）直接调用 Python API

```python
from local_ai_hub.service import HubService

svc = HubService()
plan = svc.tier("extreme")
for cat in plan["categories"]:
    p = cat["primary"]
    if p:
        print(cat["name"], "→", p["model"]["name"], p["fit"]["fit_label"])
print("本机全资产：", [(r["model"]["name"], r["local_size_gb"]) for r in plan["all_local_roster"]])
```

更多可运行代码见 [`examples/`](examples/)：`quickstart.py`、`custom_hardware_plan.py`、`supabase_sync_demo.py`。`custom_hardware_plan.py` 会把两份硬件的完整方案写到 `examples/output/plan.generated.json`（目录已加入 `.gitignore`，CI 在 Python 3.12 上生成并上传为 artifact）。

### 4）HTTP API 速查

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查 |
| GET | `/api/v1/dashboard` | 首页聚合数据 |
| GET | `/api/v1/hardware?refresh=true` | 硬件快照（nvidia-smi / psutil / 兜底） |
| GET | `/api/v1/environment` | 本机工具链检测 |
| GET | `/api/v1/tiers`、`/api/v1/tiers/{easy\|balanced\|hard\|extreme}` | 四档位方案 |
| GET | `/api/v1/models?category=&q=&tier=&installed_only=` | 模型目录（带 fit / installed / launch） |
| GET / POST | `/api/v1/local-models`、`/api/v1/local-models/scan` | 本机资产（GET 默认省略 `items`，需要时传 `include_items=true`；HTTP 扫描为预览不覆盖缓存，`roots: []` 返回 422） |
| GET | `/api/v1/recommendations/new` | 未安装且硬件可跑的新模型推荐 |
| POST / DELETE | `/api/v1/catalog/sync`、`/api/v1/catalog/remote` | 从 Supabase 拉取新版目录；`DELETE /catalog/remote` 删除远程快照并恢复内置目录 |
| GET / PUT | `/api/v1/catalog/status`、`/api/v1/settings/supabase`、`/api/v1/settings/roots` | 同步状态、Supabase 配置与模型/工具目录配置（保存 roots 后热重载 `local_overrides.json` 并默认重扫；可传 `rescan:false` 仅保存；扫描占用中返回 409 不写盘，损坏的 `local_overrides.json` 返回 422 并保留原文件） |

**本地服务安全边界**：不启用通配 CORS；自写 ASGI Host 白名单中间件默认仅允许 `127.0.0.1 / localhost / ::1`（用 `urlsplit` 解析 `Host`，正确处理 `[::1]:8765` 等 IPv6 带端口写法；防 DNS rebinding）；绑定非回环 `--host` 时必须配套 `--allow-host`（只接受明确主机名/IP，不支持通配）。**`--allow-host` 不是访问控制**：它只校验请求自带的 `Host` 头，局域网内任意客户端仍可伪造 `Host/Origin`；非回环绑定时建议同时设置 `--token` / `LAH_API_TOKEN`，`LAH_API_TOKEN` / `--token` / 前端 `#token=` 仅接受可见 ASCII 字符（33–126），启动时校验非 ASCII 直接报错而不是放行后 500；启用后 `/api/*`（`/api/health` 除外）需携带 `Authorization: Bearer <token>` 或 `X-API-Token` 请求头（不再接受 cookie，避免扩大 CSRF 攻击面），比较使用 UTF-8 字节级定时安全比较，否则返回 401；`/openapi.json` 会声明这两种 `securitySchemes` 并标注受保护操作，Swagger/ReDoc 可点 Authorize 后 Try it out；控制台可用 `#token=<token>`（URL fragment，不会进入访问日志；访问日志中的 `token=` 查询参数也会被脱敏为 `***`）首次写入 sessionStorage。所有写请求必须携带同源 `Origin/Referer`（netloc 必须与 `Host` 一致且主机名在允许列表），缺失或跨源返回 403；带 `Sec-Fetch-Site: cross-site` 的 `/api/*` 请求（含昂贵 GET，如 `/api/v1/hardware?refresh=true`）直接 403。响应带 `Content-Security-Policy: default-src 'self'` 等安全头，非 `/static/` 响应带 `Cache-Control: no-store`；`POST /local-models/scan` 的自定义 `roots` 必须位于已配置模型根目录之内且不覆盖缓存；`/api/v1/settings/roots` 要求目录真实存在（最多 16 个根），扫描默认最长 20 秒并返回 `timed_out` / `truncated_reason`（`deadline` / `root_limit` / `item_limit`，根目录或条目超限不再误报超时）；`/api/v1/hardware` 与 `/api/v1/dashboard` 不返回主机名。**注意：非回环访问时 GET 仍返回本机模型/工具链绝对路径（可能含用户名），请只在可信局域网内使用并启用 `--token`，不要暴露到公网。** 远程目录对 `deploy` 命令字段（Ollama pull tag、llama.cpp repo/file/args、ComfyUI 下载、Python entry/下载模板）执行白名单校验，远程生效时控制台复制命令弹窗显示来源警告并禁用脚本下载；Supabase URL 强制 `https://` 且默认只允许 `*.supabase.co`（自建需 `LAH_ALLOW_CUSTOM_SUPABASE=1`）；客户端拉取带 `enabled=eq.true`，SQL 脚本显式 `REVOKE` 写权限并 `GRANT SELECT`；配置原子写入，`settings.json` 在 POSIX 权限 `0600`（Windows 不改变 ACL）；损坏配置（含非 UTF-8 字节、顶层非对象或 `supabase` 节点不是对象）按默认值降级并记录 warning，不会阻塞启动。日志级别可用 `LAH_LOG_LEVEL` 调整（默认 INFO），同步状态包含 `last_error`。启动命令中的 `{PYTHON}` 默认使用应用自身的 `sys.executable`，可用 `LAH_PYTHON` 或 `local_overrides.python_exe` 覆盖，环境面板展示同一解释器。`LAH_DISABLE_NETWORK=1` 拒绝所有外呼（CI 默认开启）。

---

## Supabase 在线更新模型目录

模型有时效性，**目录与代码解耦**：不用发新版应用，只要往 Supabase 推一份更高 `version` 的 JSON 快照。

1. 在 Supabase SQL Editor 执行 [`scripts/supabase_schema.sql`](scripts/supabase_schema.sql)：建 `public.model_catalog` 表，开启 RLS，`anon` 只读 `SELECT`，写入只允许 `service_role`。
2. 更新 `src/local_ai_hub/data/model_catalog.json`：提高 `version`、更新 `updated_at`，在 `models` 里加新模型（带 `release`、`size_gb`、`source_url`、`tier_tags`、`deploy`）。
3. 发布（需要环境变量 `SUPABASE_URL` 与 `SUPABASE_SERVICE_ROLE_KEY`，**service_role key 只放发布机，不进客户端**）：

   ```bash
   python scripts/publish_catalog.py --dry-run   # 先看将要上传的版本与摘要
   python scripts/publish_catalog.py            # 真正 upsert 到 model_catalog(id='latest')
   ```

   发布脚本复用同一套严格校验 `validate_catalog(..., trusted_sources=True)`（与客户端同步口径一致，`http://` 或未受信域名来源会在发布前直接退出）；要求 `SUPABASE_URL` 为带主机名的 `https://` 且不含用户名/密码；读取与发布请求均 `follow_redirects=False`，遇到 3xx 重定向直接拒绝；表名做 URL quote；发布前读取远程当前版本，远程版本高于本地时默认拒绝（防手滑回滚），确需覆盖加 `--force`；请求头带 `Prefer: resolution=merge-duplicates,return=representation`。

4. 客户端拉取（四选一）：
   - 控制台「在线更新」填 Project URL + **anon key**，点「立即拉取最新目录」；只改自动检查开关时 URL 可留空（沿用已保存配置），勾选「清除已保存的 Anon Key」可删除本地 key，勾选「清除已保存的 URL」可显式清空已保存 URL（同时提交新 URL 或新 Anon Key 与对应清除标志会返回 422）；
   - `local-ai-hub sync`（环境变量 `SUPABASE_URL` / `SUPABASE_ANON_KEY`）；
   - `SUPABASE_AUTO_SYNC=true local-ai-hub serve`；
   - 在控制台勾选「应用启动时自动检查更新」（写入 `settings.json` 的 `auto_sync: true`，每次 `HubService` 启动时自动尝试一次同步，失败不阻塞启动）。

规则：

- 远程 `version` **必须大于**本地版本才会覆盖；同版本 `up_to_date`（`sync --force` 可同版本覆盖）；旧版本返回 `stale` 并拒绝回滚。
- 远程 payload 先通过严格版 `validate_catalog`（`schema_version`、`release: YYYY-MM`、`tier_tags` 白名单、`runtime/deploy` 枚举、`workflow` id、`source_url` 协议、字符串数组元素类型，以及 `tags` / `description` / `badge` / `requires_pagefile_gb` / `changelog` / `deploy` 等可选字段类型；畸形远程快照会被拒绝，不会让搜索接口 500），且表行 `version` 必须等于 payload 内 `version`；响应体以流式读取并在超过 2MB 上限前中止，拒绝跟随重定向（避免自定义 `apikey` 头被带到其他域），不合法都会被拒，且不会破坏当前内存目录。
- 拉取成功后原子写入 `~/.local-ai-hub/remote_catalog.json`（临时文件 + `os.replace`），下次启动自动加载更高版本；同步/重载后 `_installed_cache` 与本机扫描缓存立即失效。`sync_status` 暴露当前生效来源 `catalog_source`（`builtin` / `remote`），按 mtime/size 缓存远程文件读取；想退回内置目录可执行 `local-ai-hub catalog reset`、调用 `DELETE /api/v1/catalog/remote` 或点击控制台「恢复内置目录」。
- `new_model_recommendations` 只推荐「`release` 在目录 `updated_at` 往前 6 个月内（按日期解析）、未安装、当前硬件能跑」的模型；`badge: new` 只在 release 缺失/非法时兜底，不能把超过窗口的旧 release 标成 NEW；目录 `updated_at` 距当前日期超过 180 天视为过期（`catalog_stats` / 推荐 / 总览带 `age_days / stale / stale_after_days`），并改以当前日期往前 6 个月作为新鲜度截止线；带 `local_match` 的本机专属条目在未命中时不会进入下载推荐；有同品类旧模型已安装时附带 `upgrade_from` 对比，推荐理由中的截止月份为动态生成。
- `local-ai-hub sync` 只有 `updated / up_to_date / stale / not_configured` 返回退出码 0，`error / invalid` 返回 1；`local-ai-hub catalog reset [--json]` 删除远程缓存并恢复内置目录。

详细建表、RLS、排错与目录发布流程见 [`docs/SUPABASE.md`](docs/SUPABASE.md)。

---

## 模型目录的时效性原则

- **目录版本化而非写死在代码里**：`model_catalog.json` 是数据，Supabase 是分发通道，代码只负责校验、匹配与推荐。
- **新旧同屏对比**：每个模型都有 `release`、`quality_score`、`speed_score` 与 `source_url`；新模型不会因为「旧推荐没删」被埋没。
- **本机优先**：`local_match.patterns` 让已装模型自动命中（可在 `local_overrides.json` 的 `local_match` 用自己的文件名覆盖），`榨干` 档位把已命中的本机模型全部列入清单；未安装的本机专属条目不会进入首选或下载量统计，未装的更新模型进入「可升级推荐」，不强迫重复下载。
- **诚实标注**：社区估算、厂商自报、本机实测分开写；来源 URL 留在条目和调研报告里。本机脚本注释的 Qwen4 15.7 tok/s 属于本机实测口径，不外推到其他显卡。
- **2026-12 新模型重点**：Qwen4-35B-A3B（2026-12-03，Apache-2.0，35B/3.8B 激活 + 20B n-gram embedding table + 2B MTP，1M 上下文）、Qwen3.8-27B、Qwen3.5-9B、Gemma 4、Qwen-Image 2.1 / Edit 2511、MiniMax H3、SeedVR2、TRELLIS 2、IndexTTS 2.5。第三方评测与官方口径的差异、AMM / Open WebUI 对标细节见 [`docs/research-amm-openwebui.md`](docs/research-amm-openwebui.md)。

---

## 项目结构

```text
local-ai-hub-next/
├── src/local_ai_hub/           # 核心业务源码
│   ├── data/                   # model_catalog.json（29 模型 / v11，含 family 去重，ComfyUI 工作流需自备）、tiers.json（四档位）
│   ├── static/                 # 零构建深色控制台（index.html / styles.css / app.js）与 vendor/（自托管 Swagger UI、ReDoc）
│   ├── py.typed                # 类型标记（随包分发）
│   ├── api.py                  # FastAPI 路由与静态托管
│   ├── catalog.py              # 目录校验/查询/远程快照替换
│   ├── config.py               # 路径与环境配置
│   ├── hardware.py             # GPU/CPU/内存/磁盘与工具链检测
│   ├── scanner.py              # 只读本机扫描 + local_match 匹配
│   ├── service.py              # 聚合服务与推荐逻辑
│   ├── supabase_sync.py        # PostgREST 只读同步、版本防回滚
│   ├── tiers.py                # 四档位预算、fit 评估与启动命令
│   ├── cli.py / __main__.py    # 命令行入口
├── tests/                      # 单元测试、集成测试（pytest）
├── docs/                       # 架构 / 开发 / 使用 / Supabase / 调研报告 / 截图
├── examples/                   # 可直接运行的示例
├── scripts/                    # 建表 SQL、目录发布、开发与打包脚本
├── .github/                    # Issue / PR 模板、CI 与 Release 工作流
├── README.md / CHANGELOG.md / CONTRIBUTING.md / SECURITY.md
├── LICENSE                     # MIT
├── .gitignore
├── requirements.txt / requirements-dev.txt
├── uv.lock                     # 可复现解析（官方 PyPI，uv sync --extra dev）
└── pyproject.toml
```

---

## 开发与测试

```bash
pip install -r requirements-dev.txt

ruff check .
ruff format --check .
mypy
pytest -q --cov-branch
node --check src/local_ai_hub/static/app.js
# 与 CI 一致的覆盖率门禁（≥85%，分支覆盖率）
pytest -q --cov=local_ai_hub --cov-branch --cov-report=term-missing --cov-fail-under=85
```

```powershell
# Windows 快速自检
powershell -ExecutionPolicy Bypass -File scripts/doctor.ps1
```

架构分层、数据流、扩展新模型/新档位的步骤见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) 与 [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md)，完整使用说明见 [`docs/USAGE.md`](docs/USAGE.md)。

---

## 调研与设计依据

本项目在动手前完成了竞品与模型情报调研（独立调研子智能体产出，含 78 个来源 URL）：

- **AMM（AI Model Manager，`blaesus/amm`）**：早期极轻量 CLI 原型，`amm.json` 清单 + `init/probe/install` 的「声明式清单」思路被吸收；其缺少哈希校验、硬件适配、插件生态的短板被补上。
- **Open WebUI**：SvelteKit 5 + FastAPI + SQLAlchemy 2、按域拆 routers、Pipe/Filter/Action/Tool + Valves 插件机制；本项目取「前后端分离 + FastAPI + 深色 UI + 插件插槽预留」，但不承担完整聊天/RAG 平台的重范围。
- **设计落点**：manifest 化目录、provider/runtime 字段、OpenAI-compatible 端点（本机 llama-server `:8081/v1`）、只读同步与防回滚、版本化推荐。

完整报告：[`docs/research-amm-openwebui.md`](docs/research-amm-openwebui.md)。

---

## 用户反馈入口

- **Bug / 功能建议**：使用 [GitHub Issues](https://github.com/i-am-cie/local-ai-hub-next/issues/new/choose)（已配置 Bug Report / Feature Request 模板）。
- **发 PR 前**：请阅读 [`CONTRIBUTING.md`](CONTRIBUTING.md) 与 [`.github/PULL_REQUEST_TEMPLATE.md`](.github/PULL_REQUEST_TEMPLATE.md)，并确保本地验证命令与 CI 完全一致：`ruff check .`、`ruff format --check .`、`mypy`、`node --check src/local_ai_hub/static/app.js` 与 `pytest -q`（CI 还会跑覆盖率门禁与 Windows 冒烟 job，后者同样运行 `mypy`）。
- **不想用 GitHub**：把 `local-ai-hub export --scan --output plan.json` 的默认脱敏输出（主机名置空、绝对路径仅保留 basename，不含 key）连同问题描述提交，见 [`docs/FEEDBACK.md`](docs/FEEDBACK.md)。

---

## License

[MIT](LICENSE) © 2026 Local AI Hub Contributors

模型权重不随本项目分发；每个模型的许可证（Apache-2.0、MIT、Gemma Terms、CreativeML OpenRAIL++-M、MiniMax H3 Community License 等）以各自模型卡为准，使用前请自行核对，尤其是地区限制与商业使用条款。