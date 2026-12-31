# Local AI Hub

<img src="docs/assets/app-icon.png" width="76" align="right" alt="Local AI Hub 应用图标" />

Local AI Hub 是一个面向 Windows 的**本地 AI 工作台与模型管家**：自动识别显卡、显存、内存、CPU 与磁盘，给出适合当前硬件的本地模型配置建议，并提供一键部署、模型管理、Agent 任务、AI 漫剧/画图、AI 3D 建模（Blender bpy）、Open WebUI 兼容接入、MCP 与技能管理等能力。原生 PySide6 桌面应用，本地优先，核心功能可离线使用。

[![CI](https://github.com/i-am-cie/local-ai-hub-next/actions/workflows/ci.yml/badge.svg)](https://github.com/i-am-cie/local-ai-hub-next/actions/workflows/ci.yml)
[![License: AGPL-3.0-only](https://img.shields.io/badge/License-AGPL--3.0--only-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-6b8f88.svg)](pyproject.toml)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D4.svg)](#系统要求)

## 下载与安装

- **最新版本**：[v0.31.0](https://github.com/i-am-cie/local-ai-hub-next/releases/tag/v0.31.0) · [Releases 发布页](https://github.com/i-am-cie/local-ai-hub-next/releases/latest)
- **Windows 安装包（GitHub Releases 官方下载）**：[LocalAIHub-Setup-0.31.0.exe](https://github.com/i-am-cie/local-ai-hub-next/releases/download/v0.31.0/LocalAIHub-Setup-0.31.0.exe)
- **文件大小**：71,526,809 字节（约 68.2 MB）
- **SHA-256**：`251cac9db1276c34df64925e3fae7c54f066ed36c0ea57ac49b5fb8998d71e18`
  - GitHub 校验文件：[LocalAIHub-Setup-0.31.0.exe.sha256](https://github.com/i-am-cie/local-ai-hub-next/releases/download/v0.31.0/LocalAIHub-Setup-0.31.0.exe.sha256)
  - 发布签名：[LocalAIHub-Setup-0.31.0.exe.sig](https://github.com/i-am-cie/local-ai-hub-next/releases/download/v0.31.0/LocalAIHub-Setup-0.31.0.exe.sig)

下载后建议先核对校验值：

```powershell
Get-FileHash .\LocalAIHub-Setup-0.31.0.exe -Algorithm SHA256
```

发布资产使用本项目自己的发布密钥签名（项目签名，Ed25519），安装包不含 Windows Authenticode 代码签名，Windows 可能弹出 **SmartScreen** 提示；请先核对上面的 SHA-256 与发布签名后自行决定是否运行，本说明不提供绕过或关闭 Windows 安全保护的建议。

从旧版本升级：安装器设计为保留原数据目录；本次未实际覆盖安装，升级前建议备份重要漫剧项目、模型和工作区。

### 系统要求

- **桌面端**：Windows 10 / 11 x64；无需另装 Python 或 Node.js。
- **建议配置**：8 GB 内存可运行基础功能；16 GB 及以上内存更适合本地模型与 AI 漫剧工作流；支持主流 NVIDIA / AMD / Intel 显卡，也支持核显或纯 CPU（按硬件自动降级推荐）。
- **磁盘**：安装包约 40 MB；模型与生成产物按实际选择占用空间，建议预留充足 SSD 空间。
- **源码 / CLI**：Python 3.11+，支持 Windows，并可跨平台运行核心 CLI / API。

### 快速开始

1. 下载并运行安装包，按提示完成安装并启动 **Local AI Hub**。
2. 首次启动按向导检查硬件、选择用途与模型档位；也可跳过，之后在「模型下载」中继续。
3. 在首页使用「交给 AI」「画一张图」「做 AI 漫剧」；需要 Open WebUI 兼容接入、ComfyUI/高级参数、MCP/端点或 AI 3D 建模时，可在右上角切换到「专业模式」。独立通用聊天页已移除，文本模型能力继续用于 AI 漫剧、交给 AI、模型测试与 AI 3D 建模。
4. 「云服务」是可选自托管功能，不配置、不登录、断网时本地功能仍完整可用。

## 本机已有 GGUF 托管与简单模式首次使用（v0.31.0）

> 版本口径：以下简单模式同页首次使用流程自 v0.31.0 起随正式安装包提供；正式版使用发布公钥校验内置清单与更新资产，安装包与校验值以 GitHub Releases 和上方下载区为准。

如果你已经有下载好的 `.gguf` 模型，可以直接在简单模式里完成「选择文件 → 准备或选择运行引擎 → 交给平台托管 → 测试一下 → 停止 / 重开找回 → 移除登记」，不需要重新下载模型、复制模型，也不需要填写环境变量。

**界面操作位置**

- **简单模式（推荐首次使用）**：打开「模型下载」→ 点「选择电脑里的 GGUF 文件」选择自己的 `.gguf`（也可对已扫描到的本地 GGUF 操作）。选中后同页会显示「运行引擎（llama.cpp）」卡片：
  - 已有 llama.cpp 时，点「选择文件夹…」选中包含 `llama-server.exe` 的目录，页面显示检查结果并自动保存，下次打开直接复用；无需填环境变量，不修改系统 PATH。
  - 没有现成运行时：Windows x64 下可先阅读卡片上显示的固定官方来源、文件名、大小、安装目录与 SHA-256，明确同意后点「准备官方 CPU 便携运行时」按需下载并校验；也可点「验证并导入离线包」选择已下载的官方 zip（只接受固定版本、大小与 SHA-256 完全一致的包），校验通过后解压到隔离目录；也可点「改用已准备的官方运行时」复用已安装的官方版本。
  - 引擎就绪后，在选中卡点「交给平台托管」；托管过程显示进度，成功后卡片进入「本机托管模型（N 个）」区。运行中卡片提供同页「测试一下」与问题输入框（默认短问题「1+1等于几？请只回答数字。」），只把原问题发送给刚启动的本机模型，结果直接显示在卡片里；失败时会给出下一步提示与详细原因。卡片可「停止」「启动」与「移除登记」；停止或移除不会删除、改写原 GGUF。关闭应用后可重新打开找回托管记录并再次启动。
- **专业模式**：打开「模型库」→ 顶部「选择已有 GGUF…」可直接选单个文件；也可点「立即扫描」，在本地 GGUF 卡片点「用平台托管」。已托管卡片提供停止/重启/移除入口；第三方在线服务或外部 llama.cpp/Ollama 只显示说明，不提供接管按钮。
- **本机扫描配置**：进入「设置 → 本机扫描」，填写包含 `llama-server.exe` 的「llama.cpp 目录」并保存。若要让整个目录（包括目录**本身直属**的 `.gguf`）被发现，请在「模式与开关」中启用「自定义扫描目录」，到扫描配置加入额外扫描目录并「保存扫描配置」，再回模型库点「立即扫描」。
- **移除托管**：已托管 GGUF 的「移除登记」会停止平台自有进程并只移除平台登记/运行配置，**不删除、不改写原 GGUF**；重新扫描后仍可再次托管。外部已有服务、外部端口占用不会接管、终止或删除。

**依赖与路径**

- 模型：任意本机已有 `.gguf` 文件（例如常见的小参数 GGUF；选择你自己的文件即可，平台不下载、不复制、不改写原文件）。
- 运行时：可复用本机受信的 `llama-server.exe`（llama.cpp）文件夹；兼容「设置 → 本机扫描」的 `llama.cpp 目录`、`LLAMA_CPP_DIR` 环境变量与受控本地配置。经用户明确同意可按需准备固定版本的官方 CPU 便携运行包：`ggml-org/llama.cpp` `b13833` 的 `llama-b13833-bin-win-cpu-x64.zip`（27,825,834 字节，SHA-256 `b86e7b5691e792a8ea4686eb2039edab8cb44b50ae84700313e3fd9f7242becf`，来源 `https://github.com/ggml-org/llama.cpp/releases/tag/b13833`），保存到当前数据目录的隔离环境目录 `lifecycle/environments/llama-cpp-b13833-win-cpu-x64`。不跳过大小/摘要校验；不执行未校验的可执行文件；导入的离线包原文件只读；不覆盖未知目录；不修改系统 PATH、用户现有安装或原 GGUF。非 Windows x64 不提供自动准备，只提供选择目录或校验后导入离线包。
- 托管记录：默认数据目录下保存平台登记、日志与进程归属信息；原 GGUF 与 `llama-server.exe` 留在原位置，只读引用，不创建副本或硬链接。HTTP/MCP 按 UID 托管分别使用 `POST /api/models/{uid}/manage` 与 `manage_existing_gguf`（受 `mcp_write_access` 写权限门控）。简单模式运行引擎检查与持久化、同页本机测试和托管生命周期操作均在本地完成，不调用外部服务。

**实际限制**

- 扫描根直属 GGUF 会按单个完整文件分别登记；自动跳过 `mmproj` / `projector` / 视觉投影器与分片（`-00001-of-00002`、`.part`、`.split` 等），按真实路径去重，并保留每根 150 条、缓存目录 200 条及默认 20 秒扫描时限。多个独立 `.gguf` 会各自成为可选记录，不会混成一个目录模型。
- 默认 CPU 运行（`n_gpu_layers=0`、`ctx_size=2048`），不自动探测/启用 GPU 层；模型需为有效 GGUF，损坏文件头会明确拒绝。
- 目前托管入口为桌面 GUI、REST API 与 MCP，**没有**新增 CLI `manage` 子命令；不自动下载模型；官方 CPU 运行时只在 Windows x64 且用户明确同意后准备，离线包必须匹配固定版本、大小与 SHA-256；不自动安装/接管外部运行时。
- 不接管外部已启动的 llama.cpp/Ollama 进程；端口冲突会明确失败且不终止外部进程。卸载默认保留所有数据并先提示退出运行中的应用，不会按进程名强杀或影响其他路径/作用域的同名实例；`/DELETEDATA=1` 仅清理路径各级无目录联接、归属标记匹配、实例已明确退出且锁已释放目录中的白名单应用状态文件（按项目实际生成位置收窄，根 `settings.json` 等通用/位置不符文件保留），不递归删除目录，不删除原 GGUF、作品、其他用户文件或链接目标，无法确认归属/状态时保留并提示手动检查。旧版本按目录登记的记录仍可解析，重新扫描后按 per-file 记录更新。
- 简单模式「测试一下」只做本机短问题真实推理并显示回复，不是通用聊天页；不改写用户输入，不添加上下文 system 提示，也不依赖 Open WebUI。失败时提示的下一步仅帮助定位（例如端口被占用先停止再启动），不自动关闭其他程序。
- Blender MCP 自动发现只探测真正固定本地盘上的固定候选布局，不枚举可移动盘/网络盘/光驱/RAM disk，也不自动启用、探测端口或启动服务；入门引导与外部 MCP 页复用同一发现结果。

## 核心功能

- **硬件识别与个性化建议**：读取实际显存、内存、CPU 与磁盘，给出可执行的模型档位、量化方案和运行建议；支持轻松 / 中等 / 吃力 / 榨干四档入口以及更细的专业配置。
- **本地模型管理**：扫描已有模型，统一管理 Ollama、llama.cpp、ComfyUI 等运行环境；支持模型下载、部署、复用、目录在线更新与失败回滚。
- **交给 AI（Agent）**：把需求拆成目标、缺少项与计划步骤；受控执行器可读写工作区、运行脚本与调用本机工具，危险操作会暂停并要求确认，支持审批、取消、回滚与产物清单，也可接入 Claude Code / Codex / OpenCode 等本机编程工具。
- **简单 / 专业双模式**：简单模式只保留引导、模型部署、简化画图、AI 漫剧、交给 AI 等核心流程，不暴露 ComfyUI / Blender / MCP 等复杂界面；专业模式承接 Open WebUI 兼容前端接入、AI 3D 建模、ComfyUI、MCP、端点与高级参数。支持浅色 / 深色主题。
- **AI 漫剧与画图**：覆盖剧本/分镜、资产设定、白模预演、关键帧、图生视频、配音、超分与合成导出；内置视频合成工具，减少环境配置；支持本机 ComfyUI 图像与视频模型。独立通用聊天页已移除，底层文本推理与模型测试保留。
- **AI 3D 建模（专业模式）**：自然语言 → 文本模型生成 Blender Python（bpy）建模脚本 → 脚本预览与确认 → 本机 Blender headless 执行 → 预览图与 `.blend / .glb / .obj` 导出；支持连续修改、超时/取消、失败备份恢复与严格脚本白名单。
- **Open WebUI 兼容前端（专业模式）**：不内置、不捆绑 Open WebUI；仅提供外部前端地址配置与默认关闭的本地 OpenAI 兼容桥接（只监听 127.0.0.1、Bearer token 鉴权），密钥不出本机。详见 [Open WebUI 文档](docs/OPEN_WEBUI.md)。
- **扩展能力**：MCP 与技能管理、社区动态只读浏览、反馈中心、问题诊断与数据备份。
- **更新与完整性**：软件更新和模型目录更新使用签名清单 / SHA-256 / Ed25519 校验；安装包内置完整性清单，启动时校验关键运行文件。

## 安全与云服务边界

- **本地优先**：本应用不内置任何云端账号、Supabase 项目或密钥；所有本地功能无需登录即可使用。
- **可选云服务**：账号同步、任务历史、手机配对与团队工作区属于可选自托管 MVP，需要在**你自己的** Supabase 项目中手动应用 `supabase/migrations/` 下的 SQL，并填写项目 URL 与公开 anon / publishable key；客户端拒绝 `service_role` 密钥。未配置时界面会给出明确提示，不影响本地功能。
- **密钥与隐私**：API key、令牌仅保存在本机并避免进入日志；同步仅传白名单字段；下载与更新默认校验哈希和签名。
- **漏洞报告**：请先阅读 [SECURITY.md](SECURITY.md)，不要在公开 Issue 中粘贴密钥、令牌或私人路径。

## 文档

- [用户指南](docs/USER_GUIDE.md) · [桌面端说明](docs/DESKTOP.md) · [使用说明](docs/USAGE.md)
- [架构说明](docs/ARCHITECTURE.md) · [开发指南](docs/DEVELOPMENT.md) · [兼容性说明](docs/compatibility.md)
- [AI 漫剧](docs/DRAMA.md) · [AI 3D 建模](docs/AI_3D.md) · [Open WebUI 兼容前端](docs/OPEN_WEBUI.md) · [模型目录与 Supabase](docs/SUPABASE.md) · [云服务（可选自托管）](docs/CLOUD.md)
- [安全说明](SECURITY.md) · [信任快照](docs/TRUST_SNAPSHOT.md) · [参与贡献](CONTRIBUTING.md) · [行为准则](CODE_OF_CONDUCT.md)
- [更新日志](CHANGELOG.md) · [完整文档索引](docs/README.md) · [问题反馈](https://github.com/i-am-cie/local-ai-hub-next/issues) · [讨论区](https://github.com/i-am-cie/local-ai-hub-next/discussions)

## 从源码运行

### 核心 CLI / 本地 API（不含桌面界面）

```powershell
git clone https://github.com/i-am-cie/local-ai-hub-next.git
cd local-ai-hub-next
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

需要开发 / 测试依赖（pytest、ruff、mypy 等）时再安装锁文件：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.lock
```

命令行入口为 `local-ai-hub`（体检、扫描、档位、模型目录、本地 API 等，详见 [使用指南](docs/USAGE.md)）；纯 CLI / 本地 API 用户无需安装 PySide6。

### 桌面 GUI（PySide6）

在上面的虚拟环境基础上，额外安装桌面运行与打包依赖：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-desktop.txt
.\.venv\Scripts\python.exe -m local_ai_hub.desktop_app
```

`requirements-desktop.txt` 经 `requirements.txt` 一并带入核心运行依赖；界面说明与参数见 [桌面端文档](docs/DESKTOP.md)。

常用检查命令：

```powershell
.\.venv\Scripts\python.exe scripts\check_version.py
.\.venv\Scripts\python.exe scripts\check_locks.py
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m pytest -q
```

发布与签名流程见 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)。

## 许可证

本项目采用 **GNU Affero General Public License v3.0 only（AGPL-3.0-only）**，全文见 [LICENSE](LICENSE)。安装包内随附 `LICENSE`、`THIRD_PARTY_NOTICES.md` 与 `SOURCE.txt`（对应版本源码地址）。更早的历史版本保持其各自发布时的许可证。

对应源码：<https://github.com/i-am-cie/local-ai-hub-next>