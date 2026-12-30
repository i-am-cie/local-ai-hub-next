# Local AI Hub

<img src="docs/assets/app-icon.png" width="76" align="right" alt="Local AI Hub 应用图标" />

Local AI Hub 是一个面向 Windows 的**本地 AI 工作台与模型管家**：自动识别显卡、显存、内存、CPU 与磁盘，给出适合当前硬件的本地模型配置建议，并提供一键部署、模型管理、Agent 任务、AI 漫剧/画图、AI 3D 建模（Blender bpy）、Open WebUI 兼容接入、MCP 与技能管理等能力。原生 PySide6 桌面应用，本地优先，核心功能可离线使用。

[![CI](https://github.com/i-am-cie/local-ai-hub-next/actions/workflows/ci.yml/badge.svg)](https://github.com/i-am-cie/local-ai-hub-next/actions/workflows/ci.yml)
[![License: AGPL-3.0-only](https://img.shields.io/badge/License-AGPL--3.0--only-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-6b8f88.svg)](pyproject.toml)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D4.svg)](#系统要求)

## 下载与安装

- **最新版本**：[v0.30.0](https://github.com/i-am-cie/local-ai-hub-next/releases/tag/v0.30.0) · [Releases 发布页](https://github.com/i-am-cie/local-ai-hub-next/releases/latest)
- **Windows 安装包（主渠道 GitHub Releases）**：[LocalAIHub-Setup-0.30.0.exe](https://github.com/i-am-cie/local-ai-hub-next/releases/download/v0.30.0/LocalAIHub-Setup-0.30.0.exe)
- **图床镜像下载**：[LocalAIHub-Setup-0.30.0.exe](https://aka.doubaocdn.com/s/qpV4N3F8GR)
- **文件大小**：43,247,160 字节（约 41.2 MB）
- **SHA-256**：`12718c76879fb9dd5de97ad658797e2b1714895e672d425709d2a09f3cad4482`
  - GitHub 校验文件：[LocalAIHub-Setup-0.30.0.exe.sha256](https://github.com/i-am-cie/local-ai-hub-next/releases/download/v0.30.0/LocalAIHub-Setup-0.30.0.exe.sha256)
  - 图床校验文件：[SHA-256](https://aka.doubaocdn.com/s/5ENZo0YJRs)

下载后建议先核对校验值：

```powershell
Get-FileHash .\LocalAIHub-Setup-0.30.0.exe -Algorithm SHA256
```

安装包暂未购买商业代码签名证书，Windows 可能弹出 **SmartScreen** 提示；请先核对上面的 SHA-256，再选择「更多信息 → 仍要运行」。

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

## 核心功能

- **硬件识别与个性化建议**：读取实际显存、内存、CPU 与磁盘，给出可执行的模型档位、量化方案和运行建议；支持轻松 / 中等 / 吃力 / 榨干四档入口以及更细的专业配置。
- **本地模型管理**：扫描已有模型，统一管理 Ollama、llama.cpp、ComfyUI 等运行环境；支持模型下载、部署、复用、目录在线更新与失败回滚。
- **交给 AI（Agent）**：把需求拆成目标、缺少项与计划步骤；受控执行器可读写工作区、运行脚本与调用本机工具，危险操作会暂停并要求确认，支持审批、取消、回滚与产物清单，也可接入 Claude Code / Codex / OpenCode 等本机编程工具。
- **简单 / 专业双模式**：简单模式只保留引导、模型部署、简化画图、AI 漫剧、交给 AI 等核心流程，不暴露 ComfyUI / Blender / MCP 等复杂界面；专业模式承接 Open WebUI 兼容前端接入、AI 3D 建模、ComfyUI、MCP、端点与高级参数。支持浅色 / 深色主题。
- **AI 漫剧与画图**：覆盖剧本/分镜、资产设定、白模预演、关键帧、图生视频、配音、超分与合成导出；支持本机 ComfyUI 图像与视频模型。独立通用聊天页已移除，底层文本推理与模型测试保留。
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

```powershell
git clone https://github.com/i-am-cie/local-ai-hub-next.git
cd local-ai-hub-next
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.lock
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m local_ai_hub.desktop_app
```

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