# Local AI Hub

<img src="docs/assets/app-icon.png" width="76" align="right" alt="Local AI Hub 应用图标" />

> **一句话：** 扫描你电脑上已经装好的本地模型，按你的真实显卡/显存/内存/CPU/磁盘给出可执行的个性化配置建议（兼容旧「轻松 / 中等 / 吃力 / 榨干」四档入口），并用 Supabase 在线刷新 2026 最新模型目录。

[![CI](https://github.com/i-am-cie/local-ai-hub-next/actions/workflows/ci.yml/badge.svg)](https://github.com/i-am-cie/local-ai-hub-next/actions/workflows/ci.yml)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-6b8f88.svg)](pyproject.toml)
[![FastAPI](https://img.shields.io/badge/API-FastAPI-009688.svg)](https://fastapi.tiangolo.com/)

## 下载与安装

- **最新版本**：[v0.29.4](https://github.com/i-am-cie/local-ai-hub-next/releases/tag/v0.29.4) · [Releases 发布页](https://github.com/i-am-cie/local-ai-hub-next/releases/latest)
- **Windows 10 / 11 x64**：下载安装包即可使用，无需另装 Python / Node，本地功能可离线运行。
- **安装包下载**：
  - [GitHub Releases（主渠道）](https://github.com/i-am-cie/local-ai-hub-next/releases/latest/download/LocalAIHub-Setup-0.29.4.exe)
  - [图床镜像下载](https://aka.doubaocdn.com/s/dkJluFBCTf)
- **文件大小**：43,089,331 字节（约 41.1 MB）
- **SHA-256**：`d756a03786c361621d225df9aec0565f9f31431fff3dc30a7febce43b168e745`（可对照 [SHA-256 校验文件](https://github.com/i-am-cie/local-ai-hub-next/releases/latest/download/LocalAIHub-Setup-0.29.4.exe.sha256) 或 [图床校验文件](https://aka.doubaocdn.com/s/8UQtfHKUhh)）

```powershell
Get-FileHash .\LocalAIHub-Setup-0.29.4.exe -Algorithm SHA256
```

### 快速开始

1. 下载并运行安装包，完成后打开 **Local AI Hub**。
2. 首次启动按向导检查硬件、选择用途与模型档位，一键复用或部署推荐模型（简单模式可跳过，之后在「模型下载」继续）。
3. 在首页使用「交给 AI」「和 AI 聊天」「画一张图」「做 AI 漫剧」；需要细调时在右上角切到「专业模式」。
4. 可选：在「云服务」页登录账号并同步设置/查看任务；不登录也完整可用。

### 主要功能

- 本地模型扫描、四档位硬件适配、一键部署与在线更新（Supabase + GitHub 双源，哈希/签名校验、失败回滚）。
- 原生 Windows 桌面端（PySide6）：简单/专业双模式、AI 漫剧端到端创作、交给 AI（Agent 时间线/受控执行/审批）、第三方编程工具接入、MCP 与技能管理。
- 安全与隐私：本地优先、API key 本地保存、云同步白名单、配对码与桌面端命令白名单（暂停/继续/取消/审批）。
- 许可证：[GNU AGPL v3.0（AGPL-3.0-only）](LICENSE)；更早历史版本保持其原许可证。

### 文档入口

- [用户指南](docs/USER_GUIDE.md) · [桌面端说明](docs/DESKTOP.md) · [云服务](docs/CLOUD.md) · [Supabase 部署](docs/SUPABASE.md) · [更新日志](CHANGELOG.md) · [问题与反馈](https://github.com/i-am-cie/local-ai-hub-next/issues)

面向所有主流 NVIDIA / AMD / Intel / Apple Silicon / 核显 / 无独显电脑的本地 AI 配置与全生命周期管家（不再只针对 8GB 显存 + 16GB 内存参考机）。CLI/Web 核心负责三件事：**看清本机资产、给出四档位可执行配置、把模型目录做成可联网更新的活数据**；原生 Windows 桌面端进一步提供一键确认部署、应用内工作台（简单/专业双模式）、第三方模型统一接入、智能管家、MCP 与技能管理（含 UI/UX Pro Max），以及 v0.10.0 的 **AI 漫剧端到端创作系统**（剧本/分镜 → 资产设定 → 白模预演 → 关键帧 → 图生视频 → 配音 → 超分 → 合成导出，含随包内置模板/示例与四端入口；模板与示例已包含在安装包内，实际生成需按向导准备 ComfyUI 等运行环境）。v0.11.0 的 **首启向导（Onboarding 2.0）** 按「用途（多选）+ 模型档位」给出分组推荐清单（模型 / 工具 / 依赖 / 复用项 / 跳过项，兼容徽标与替代方案），并以「前置工具检查 → 模型/组件部署 → 后置验证」编排一键安装。v0.12.0 的 **在线更新 2.0** 让模型目录与软件本体都能在线刷新：模型目录支持 Supabase + GitHub（仓库 / raw 直链 / Release 资产）双源、优先/回退与后台定时轮询；软件本体支持从 Supabase `app_release` 或 GitHub Releases 检查、下载（https + SHA-256 校验）并确认后安装重启。v0.12.1 的 **双主题与界面精简** 提供深色 / 浅色两套完整主题（v0.18.0 起默认浅色，已保存深色偏好保留）（顶栏一键切换、设置页可选、`ui.theme` 持久化重启恢复），并精简左下角侧栏——简单/专业模式开关与模型目录版本胶囊移到顶栏，侧栏只留轻量 GitHub Star 入口与版本号。

**v0.29.4 单一主仓收敛**：全项目收敛至唯一主仓 `https://github.com/i-am-cie/local-ai-hub-next`（源码、README 下载入口、Releases、Issues、文档与星标统一入口）；设置页文档回退、安装器元数据、`pyproject.toml`、模型目录链接与社区 USER_AGENT 全部改指主仓 Releases / main 分支；独立展示仓 `local-ai-hub-showcase` 仅保留历史旧资产并归档不再维护。主仓 README 顶部新增下载与安装区（最新版本、GitHub Releases 与图床安装包、SHA-256、系统要求、快速开始、许可证与文档入口）。

**v0.29.3 Star 链接修复**：App 内所有 Star 入口（侧栏「去 GitHub 点个 Star」、引导完成页「去项目点个 Star」、tooltip 与失败提示）及设置页「复制仓库链接」统一指向开源源码仓 `https://github.com/i-am-cie/local-ai-hub-next`；关于页许可证徽标更正为 AGPL-3.0-only；文档远程回退随后在 v0.29.4 统一迁回主仓。

**v0.29.2 简单模式入口收敛**：简单模式侧栏移除一级「工作台」（收敛为 8 项：首页 / 交给 AI / 我的作品 / 模型下载 / AI 漫剧 / 问题与建议 / 云服务 / 设置），默认落点改为首页；工作台仍在 `PAGE_MODULES`，继续从首页「和 AI 聊天」「画一张图」、模型下载「打开使用」等按钮进入，进入时不高亮任何侧栏项、点击首页可返回，不再错位高亮。简单模式工作台隐藏与首页/侧栏重复的「AI 漫剧」胶囊与「AI 漫剧创作」卡片（专业模式保留）；AI 漫剧首页卡片仍直达 `drama`。清理首页小提示、模型下载已安装卡「去工作台查看和切换」（改为「去使用已安装模型」）、我的作品空态与引导等待中的「去工作台」文案。

**v0.29.1 名称精简**：简单模式首页卡片、Agent 页面主标题、侧栏一级入口及页面描述中的原长名称统一精简为 **「交给 AI」**，说明文案与功能不变。

**v0.29.0 新增（可选账号与云服务 MVP，本地优先）**：简单/专业侧栏新增「云服务」页。可选 Supabase Auth 邮箱+密码登录（令牌仅经 Windows DPAPI 保护存储，不写明文日志）；客户端只接受公开 anon/publishable key，拒绝 `service_role`；白名单配置同步（主题/动画/功能开关/模型选择，排除 API key、token、路径、代理、密码）按 `updated_at` 最后写入并支持手动恢复指定设备；Agent 任务摘要云端历史（自动去除本机绝对路径与日志，可删除）；6 位一次性配对码 + `static/mobile` 响应式手机页查看任务并发送暂停/继续/取消/审批（禁止任意 shell，桌面轮询执行回执）；团队工作区（成员/任务共享/邀请哈希与过期/角色/审计/限流）。公开迁移 `supabase/migrations/20261228_cloud_v0290.sql`（本机无管理凭据，未远程应用；应用说明见 `docs/CLOUD.md`）。全部本地功能始终无需登录即可离线使用。

**v0.28.0 新增（签名在线数据护城河）**：`trust_snapshot.json` + `.sig` 使用现有 Ed25519 密钥做域分离签名（`lah-trust-snapshot-v1:`），客户端严格验签/schema/大小/过期/防版本回滚，原子写缓存，离线回退最近已验签缓存或包内初始快照，验签失败绝不应用；硬件实测库白名单新增 `gpu_key/gpu_label/quant`（仅规范显卡型号，绝无序列号/UUID/主机名/用户名/路径），Supabase 迁移 `20261228_trust_snapshot_v0280.sql` 增加 RLS 仅 INSERT、列级 grant 与按 (gpu_key, RAM 档, quant, model_id) 聚合、最小样本 ≥3（可提高 5）的排行 RPC；新增 `payload.recipes` 兼容配方（仅已验签未过期快照覆盖本地安全默认值），引导/实测页展示同显卡+内存+量化社区实测排行与样本数（无样本明确标「暂无」）；快照新增 `skill_index / mcp_index / blacklist`，Agent 搜索优先审核通过项并标注「未审核」，安装技能/登记 MCP 前黑名单直接拒绝、未审核来源默认拦截或二次显式确认，通过后仍做本地 SHA-256 与静态审计。发布器/私有索引/聚合脚本与服务 role key 只留服务端私有目录或环境变量，不进公开源码仓与安装包。详见 `CHANGELOG.md` 与 `docs/TRUST_SNAPSHOT.md`。

**v0.27.1 新增（真实 Agent 执行与 AGPLv3）**：简单模式「交给 AI」不再只是复制命令交接——新增统一引擎适配器，按本机实际 CLI 帮助核实参数后**真实调用** Claude Code / Codex / OpenCode / DSH / OpenClaw 非交互流式模式，或回退到内置本地 Agent 工具循环（工作区读写文件、写并运行 Python/Node 脚本、调用本机画图模型）；实时把引擎输出解析成「读取文件 / 修改文件 / 运行命令 / 等待确认 / 完成」时间线，支持暂停/继续/取消、超时、输出上限、失败重试、结果与产物清单、工作区回滚；危险命令与越界写入直接拦截，需要确认的操作暂停等你点「允许并继续 / 拒绝并停止」；GitHub 搜索支持代理/可选 token/限流与缓存回退，MCP 探测失败会给出修复步骤而不是静默成功。自本版起项目改用 **GNU AGPL v3.0（AGPL-3.0-only）**，历史版本保持原许可证。详见 `CHANGELOG.md`。

**v0.27.0 新增（简单模式「Agent 模式 / 交给 AI」MVP）**：简单模式首页新增「交给 AI」卡片，左侧栏新增一级入口，用户只需输入需求（可选工作目录），提交后进入任务时间线而非聊天：自动盘点本机模型/工具/编程助手/技能/MCP，生成「目标 → 缺少项 → 计划步骤」；所有下载、安装、配置、第三方技能/MCP 与外部引擎启动汇总到一张同意卡（逐项显示用途、来源、体积、预计耗时、风险，支持同意并继续 / 只装必要项 / 取消；管理员权限与第三方代码项需二次确认）；受控执行器按白名单执行，复用现有部署引擎与技能/MCP 服务，配置/技能/MCP 变更自动备份并可回滚，支持暂停、继续、取消、失败重试；自动发现内置精选与可选 GitHub 搜索的 Skills/MCP（固定 commit + SHA-256 + 危险命令/提示注入审计，离线/限流回退缓存）；检测到 Claude Code / Codex / OpenCode / OpenClaw / DSH 时生成任务简报、工作区与继续入口，否则使用内置受控执行器完成并交付结果文件。详见 `CHANGELOG.md`。

**v0.26.4 修复（工作台 Qwen-Image 2.1 自动组图与 3D 模型分类）**：修复简单/专业模式「画图」页把本机已装好的 Qwen-Image 2.1 误判为「需先准备」的问题。根因是工作台原先只接受 `checkpoints` 通用模型（依赖 `checkpoint_name` 与 `checkpoint_txt2img.json`），不识别 `diffusion_models` 栈；同时 Direct3D / Pixal3D / SDForcer 三个 3D 生成模型被误归为 `image` 并按名称排在 Qwen 前被默认选中。现新增共享模块 `comfy_stacks.py`，自动检测 `diffusion_models` + `text_encoders` + `vae` 的 Qwen-Image 2.1 组合并组装 `UNETLoader / CLIPLoader(qwen_image) / VAELoader / ModelSamplingAuraFlow / KSampler / VAEDecode / SaveImage` API 工作流，工作台与 AI 漫剧共用同一选件与节点图；支持宽高 / 步数 / CFG / seed / sampler / scheduler、取消、可达检查、保存 `outputs/workbench` 与 history。三个 3D 模型改归 `3d`（旧数据库记录即时重算，无需重扫）；缺件文案逐项说明真实缺少的组件或工作流模板，不再笼统提示「画图环境未准备」。

**v0.26.3 摘要（C++17 原生扩展加速完整性校验）**：新增无第三方依赖的自研 C++17 扩展 `_native_core`（纯 Python C API + `std::thread`，自定义 FIPS 180-4 标量 SHA-256，宽字符读取与 root 归属校验 fail-closed，校验工作期释放 GIL），用于安装包清单 / 批量文件完整性校验；纯 Python 回退 `native_core.py` + 分发器 `native.py` 自动兜底，`LAH_NATIVE_CORE` 环境变量可强制回退或强制原生。68 文件 / 76.1MB 清单热态中位：verify 核心 **3.376×**（215.84ms→63.93ms）、批量哈希 **2.058×**（120.42ms→58.51ms）；单文件哈希仍保留 `hashlib`（自研标量实现单文件吞吐更低）。scanner / 模型目录查询未改 Python。

**v0.26.2 修复（首次进入页面弹出独立窗口）**：修复首次点进工作台、模型目录、问题与建议、系统设置等多个页面时闪出一个独立窗口、且窗口短暂残留的问题。根因是 `clear_layout()` / 模式切换重建侧栏时，把仍可见的控件直接 `setParent(None)` 使其变成顶层窗口，以及若干页面在控件尚未加入父级布局时调用 `setVisible(True)`。现控件先隐藏再移除，构造阶段只做必要隐藏、挂入父级布局后再显示；并保留 v0.26.1 的启动同步不弹提示条、不重置首次加载页面与 AI 漫剧 TTS 端口并发探测优化。

**v0.26.0 摘要（开源 + 引导实测向导）**：项目自 v0.27.1 起以 [GNU AGPL v3.0](LICENSE) 开源（历史版本保持原许可证），源码公开可审计，安装包仍可从 Releases 下载。首次引导末尾新增**模型实测向导**：按轻松 / 中等 / 吃力 / 榨干四个档位给出多个文本配置及每个配置的预测结果（生成速度、首 token 延迟、512 tokens 耗时、是否有本机实测或社区样本、是否可能写入磁盘 / 走内存卸载）；用户勾选想验证的配置后，软件按需下载缺少的模型并调用本机 Ollama 流式实测，实时可视化总进度、逐项下载/生成进度与实测结果对比条；测试完成后**单独询问**是否同意匿名上传（只含模型 ID、档位、速度/延迟、显存/内存约数、系统类型与版本，不上传路径、主机名、提示词或生成内容），由 Supabase 仅 INSERT 的 `model_benchmarks` 表与 `samples >= 3` 聚合 RPC 支撑，让其他用户的预测看到社区实测均值。同时优化简单模式全程进度可视化：三步进度条、总进度与每项进度条、当前阶段文字；安装包仍保持“只给安装包与校验信息”的 GitHub 展示页。

**v0.25.1 摘要（终端窗口闪屏热修）**：修复 v0.25.0 中 `feedback/store.py::_restrict_file_acl()` 在应用启动/打开反馈界面时调用 `icacls` 未隐藏控制台窗口导致闪终端的问题（补 `hidden_subprocess_kwargs()`：`CREATE_NO_WINDOW` + `STARTF_USESHOWWINDOW` / `SW_HIDE`）；新增 7 项窗口隐藏回归测试并将 `tests/test_windowless_v0131.py` 纳入发布门禁（共 17 项全过）；同步审计更新脚本、安装器快捷方式与桌面本地路径打开，无其他未隐藏进程。不改数据契约与其他安全边界。

**v0.25.0 摘要（对外分发前安全加固）**：基于只读安全审计（0 P0 / 5 P1 / 一批 P2）修复反馈中心、更新与完整性信任边界、MCP HTTP 桥、外部 MCP、社区源 SSRF 与桌面外链等安全问题。Supabase 反馈后端新增幂等加固迁移 `supabase/migrations/20261227_feedback_hardening.sql`（列级 INSERT 授权、严格 INSERT 策略、附件归属与 Storage 路径正则、私有 schema 内校验函数 / 按 `client_id` 限流触发器 / 清理函数），客户端改为先写工单行再上传附件、新工单号 8 位 hex；自建反馈服务端强制 `lookup_token`、流式限额读请求体、查询限流、统一 404、`/health` 去 OAuth；桌面 MCP HTTP 桥允许无 Origin 的非浏览器客户端（浏览器跨源仍拦截）；外部 MCP 写/执行路由受 `mcp_write_access` 门控 + SSRF 目标筛查 + stdio 参数校验；打包版忽略信任/自定义宿主环境变量、完整性非 `ok` 拒绝运行、onedir 清单覆盖扩大、更新包暂存复核防 TOCTOU；外链统一 scheme 校验、工作台切页停止流式任务、`label()` 纯文本、诊断脱敏扩充、明文导出改 POST、移除宽松 CORS。真实 Supabase 加固迁移与冒烟已验证（anon 不能 SELECT/写管理列/越权插附件；正常提交带 PNG + 日志附件工单 `FB-YYYYMMDD-XXXXXXXX` 成功并回查 `pending`）。详见 [`CHANGELOG.md`](CHANGELOG.md) 与 [`SECURITY.md`](SECURITY.md) §8.2。

**v0.24.1 摘要（UI 导航改进）**：「问题与建议」从设置分组中提出来，改为简单模式与专业模式左侧栏的独立一级入口，放在「设置 / 系统设置」上方；单子项分组不显示二级 subnav，点击一次直达反馈页，设置页内原有快捷按钮保留。仅桌面端导航调整，不改反馈数据结构、Supabase 后端或安全边界。

**v0.24.0 摘要**：反馈中心由「仅元信息」升级为**真实附件上传**，并新增 **Supabase 云端后端**。① **真实附件**：最多 3 个、单个 ≤10MB、后缀白名单；文本日志自动脱敏，图片尝试剥离 EXIF/GPS（`stripped/none/unverified` 三态并给出中文告警）；`content_b64`/本地暂存路径/查询令牌入库与上云前剥离，界面不展示 Base64、完整 sha256 或本机路径；旧 `{name,size}` 元信息条目保持兼容。② **Supabase 后端**：`backend=supabase` 复用应用现有 Supabase 配置（反馈配置 → 环境变量 → settings 文件优先级），只接受公开 anon/publishable key，拒绝 `sb_secret_…`/`service_role`；链路为上传私有桶 → 写工单 → 写附件元信息 → 本机镜像，重试复用同一 ticket 幂等；离线 / 未配置时附件落盘 outbox（JSON 不含 Base64），恢复后回放校验 sha256 重发。③ **服务端与 API**：自建服务新增附件落盘目录与 48MB 含附件请求体上限；本机 `/api/v1/feedback` 与 `/feedback/preview` 精确路径放宽到 48MB，其余写端点仍 16MB。④ **迁移与验收**：真实 Supabase 迁移（`supabase/migrations/20261227_feedback.sql`：两张表 + RLS 仅 INSERT + `feedback_status` RPC + 私有桶）已由 owner 执行并校验通过；健康检查走 `POST /rest/v1/rpc/feedback_status` 哑参数探测；真实冒烟工单 `FB-YYYYMMDD-XXXXXXXX`（2 个附件）写入与状态回查已通过。

**v0.23.0 摘要**：外部协作者基于 v0.22.2 提出的四项改进逐项落地（不改 OAuth、不做无关重构）。① **反馈附件补全**：桌面反馈页新增附件多选（最多 3 个、单个 ≤10MB、后缀白名单，逐个校验并中文提示）、列表展示与移除、预览/详情/复制同步展示；契约为诚实的**元信息（文件名 + 大小）**，界面与文档明确「不会上传文件内容」，文件名经脱敏（如 `sk-…` → `sk-***`）后进入 payload/preview/submit。② **桌面只读反馈洞察面板**：仅专业模式可见，基于本机 `feedback.db` 在内存运行分拣/报告（不写缓存、不改工单），展示总数/有效/重复/噪声、优先级与模块分布、Top 优先项与建议动作、重复对，可刷新/复制完整报告；远程后端不取数、不保存管理员令牌，简单模式隐藏。③ **工作台视频/3D/语音占位改真实入口**：复用 `_enter_comfyui`/`_open_comfy_workflows`，按 ComfyUI 状态显示「启动并进入 / 进入 ComfyUI」「打开工作流目录」「配置目录 / 模型广场」引导；明确说明三类通过本机 ComfyUI 工作流运行、暂不提供内置表单，不虚承诺；image 既有行为不变。④ **反馈限流 SQLite 持久化**：`_SlidingWindowLimiter` 改为 SQLite 滑动窗口（`LAH_FEEDBACK_RATE_LIMIT_DB`，默认与反馈库同目录 `<反馈库名>-rate-limit.db`），重启/多进程共享限额不清零，`BEGIN IMMEDIATE` 原子计数防超发，过期清扫；DB 异常自动降级内存窗口且不抛异常。新增 3 个 v0.23.0 测试文件，文档同步；从提交后的 `main` 重建发布并清理 v0.22.2。

**v0.22.2 摘要**：反馈中心**隐私脱敏修复**（安全补丁；仅修该问题，不改其他功能）。① 修复 `feedback/sanitize.py` 绝对路径折叠漏洞：旧实现只把 `C:\Users\<名>` 替换为 `C:\Users\<用户>` 后停止，后续路径正则又跳过已处理的 `Users\<用户>`，导致 `C:\Users\<名>\Desktop\私密项目\合同.docx` 原样泄露子目录名并把用户名脱敏不彻底；现改为单次统一折叠所有绝对路径——Windows 盘符路径（含 `C:/` 正斜杠）、UNC `\\server\share\…`、POSIX `/home/<名>/…` 与 `/Users/<名>/…`——一律只保留 basename（`<本地路径>\<basename>` 或 `<网络路径>\<basename>`），中间目录与用户名不再残留；仅到用户名一层的路径输出 `<本地路径>\<用户>`，引号内含空格的路径同样整体折叠，URL 与普通文本不受影响。② 反馈核心测试加严：对两条报告输入做精确断言并断言 `Desktop` / `proj` / `私密项目` 等子目录名不得残留，补充 POSIX、正斜杠、UNC、引号空格、中文目录与预览/提交同链路回归（旧实现失败、新实现通过）。③ 版本升至 `0.22.2` 并从提交后的 `main` 重建发布，旧 v0.22.1 Release、tag 与安装包已清理。

**v0.22.1 摘要**：v0.22.0 反馈中心的**发布治理与版本一致性修复**（功能与 v0.22.0 一致）。① **修复 Windows 版本资源数字字段陈旧**：`LocalAIHub.version.txt` 的 `filevers` / `prodvers` 之前仍停在 `(0, 21, 1, 0)`，导致资源管理器/安装器看到的数字版本为 0.21.1（字符串字段已显示 0.22.0）；现统一为 `(0, 22, 1, 0)`，安装后的 `LocalAIHub.exe` 数字字段与字符串全部为 0.22.1。② **版本门禁加固**：`scripts/check_version.py` 新增对 `filevers` / `prodvers` 数字四元组、`ProductVersion` 字符串与 `uv.lock` 版本缺失的校验，并补充离线回归测试，防止旧版本号再被构建出来。③ **可复现发布**：v0.22.0 的 tag 曾指向旧提交（构建自未提交工作区），本次改为先提交全部源码到 `main`、再在提交后的 HEAD 上重建安装包并打 tag `v0.22.1`；旧 v0.22.0 Release 与 tag 已删除。④ `docs/ARCHITECTURE.md` 同步现状（反馈中心本机 SQLite、默认离线、可选自建服务）。

**v0.22.0 摘要**：新增应用内**「问题与建议」反馈中心 + 可选 QQ/微信登录绑定 + 自动分拣与价值报告**。① **匿名可用，登录不是前提**：专业/简单模式偏好组均新增「问题与建议」页，提交前预览将发送的全部内容（环境摘要 + 已脱敏日志；API Key / Token / 密码 / 邮箱 / 手机号 / 用户名 / 绝对路径自动打码），默认写入本机 SQLite，离线即可提交、查看、分拣、出报告；也可在「反馈服务设置」切到自建服务，网络失败自动暂存 outbox 并支持重试。② **可选账号绑定**：仅在自建服务端配置了 QQ 互联 / 微信开放平台凭据（AppID/AppSecret/回调域名，只存服务端环境变量，密钥不进客户端）后才可用；未配置时诚实提示缺少哪些环境变量，绝不伪造登录成功。③ **自动分拣**：规则过滤噪声/测试/广告 → 内容哈希 + 2-gram 相似度去重聚类 → 启发式打分（类型、严重程度、可复现性、日志/附件）+ 可选 OpenAI 兼容 LLM 精排（反馈文本视为不可信数据，LLM 失败自动降级启发式）→ 生成含优先级、价值分、模块、摘要、验收标准的 Markdown/JSON 报告。④ **CLI 与 API**：`local-ai-hub feedback list|show|submit|triage|report|set-status|config|account|unbind|serve|llm`，本机 HTTP API `/api/v1/feedback/*` 同步暴露；自建服务为独立 FastAPI 应用（`feedback serve` 或 `FeedbackServerConfig.from_env` + `create_feedback_app`）。⑤ 新增 78 项反馈回归测试（核心/分拣报告/服务端 OAuth/API+CLI/桌面页）。真实 QQ/微信开放平台联调需自备凭据与已备案回调域名，本版**未内置任何凭据**；详见 [`docs/FEEDBACK.md`](docs/FEEDBACK.md)。

**v0.21.1 摘要**：修复 AI 漫剧「能力检测不全」与本地关键帧工作流不匹配问题。① **ComfyUI 自动发现**：支持便携版布局 `<盘符>:\ComfyUI\ComfyUI_windows_portable` 与共享模型根反推，不再漏掉已安装的 ComfyUI；本机实测自动定位到正确根目录，工作流 140 个、模型 30 个。② **杜绝端口误判**：对任意本机监听端口必须校验 `/system_stats` 为真实 ComfyUI JSON（`system.comfyui_version`），QQ 等程序返回 HTTP 200 不会再被误报为运行中的 ComfyUI。③ **配音环境**：从已发现模型根的同级目录自动识别 `IndexTTS` / `CosyVoice` 项目，启动命令改用项目自带虚拟环境并显式指向真实权重目录。④ **文本模型**：自动探测 `settings.coding_tools.server_url`（含 API Key），本机 llama.cpp 服务启动后无需手填端点即可识别；未启动时也会说明已找到本机 GGUF 模型及启动方法。⑤ **扫描一致性**：修复 lifecycle discovery 漏扫 ComfyUI 模型并把文件夹当单个模型的问题，实测工作台扫描从 12 条恢复为 40 条（text 1 / image 2 / video 1 / audio 9 / upscale 5 / 3d 1 / component 21）。⑥ **真实出图**：无单独绑定时按本机 Qwen-Image 2.1 的 UNET / CLIP / VAE 自动组装原生 ComfyUI API 工作流（Qwen-Image 2.1 本机文生图），模板填充保留宽度/种子等整数类型，避免 `CheckpointLoaderSimple` 加载 diffusion 权重失败。⑦ **杜绝文本模型误认**：工作台不再把超分/组件等未列出类别默认当 `chat`（旧版扫描后会把 `4x-UltraSharp.pth` 误报成在线文本模型），且对话模型必须 `supported=True`。⑧ 新增 9 项检测回归测试并修复单镜头异步测试竞态。

**v0.21.0 摘要**：硬件识别与推荐升级为**数据库驱动的个性化配置建议**，不再只做 8GB 显存 + 16GB 内存参考机四档。① 新增 `src/local_ai_hub/data/gpu_catalog.json`（249 条，schema_version 1，可由 `scripts/build_gpu_catalog.py` 独立更新），覆盖 NVIDIA GeForce RTX 50/40/30/20/16/10（桌面/笔记本/多显存）、NVIDIA 工作站/数据中心（RTX 6000 Ada 48G、RTX PRO 6000 Blackwell 96G、A6000/A5000/A4000、L40S/L4/A100/A800/H100/H200 等）、AMD Radeon RX 9000/7000/6000/5000 与 Radeon PRO/W、Intel Arc A/B 与核显、常见 Intel/AMD 核显、Apple M1–M4（Pro/Max/Ultra 统一内存）；匹配器处理大小写/空格、`GeForce`/`Laptop GPU`/`SUPER`/`TI`/`D`/不同显存版本，未知型号按 vendor + 实际显存安全回退，核显不误判为独显、不伪造独立显存。② 新增 `personalized.py` 推荐引擎：综合 GPU 型号/架构/后端、实际与空闲显存、总/可用内存、CPU 核心线程、磁盘/NVMe、OS、多 GPU、独显/核显，输出适配分、能力档位与文本/图像/视频/语音/超分/3D 六场景可执行建议（模型、量化、上下文、offload、SSD 流式、并发、限制原因、替代方案，明确「可直接跑/需降级/不建议/CPU 兜底」）；覆盖 ≤4GB、6–8GB、12/16/24/32/48/64/80–96GB+、Apple 统一内存、AMD ROCm（Windows 降级）、Intel Arc、核显、纯 CPU、未知 GPU、多卡不合并显存；低配不推荐 OOM 模型，48/96GB 首选 35B 级全显存模型与 65536/131072 上下文、不做过度 offload。③ 总览/性能方案/首次引导/简单首页/模型下载均显示「检测到：显卡 · 实际 VRAM/RAM/CPU/后端」与「为你的硬件推荐」卡片；简单模式人话摘要 + 一个主推荐，专业模式完整参数与替代方案；四档模板保留兼容旧入口，个性化推荐优先。④ `/api/v1/hardware`、`/api/v1/tiers`、`/api/v1/dashboard`、`/api/v1/performance` 与生命周期/向导统一携带 `personalized` 与 `recommended_tier`。新增 3 个测试文件（GPU 资料库/推荐引擎/服务-API-向导-UI 集成），本机 RTX 5060 Laptop 8GB 实测识别为 Blackwell/CUDA/8GB、适配分 40、首选 Qwen3.5 9B Q4_K_M 8192，并完成 8G/24G/48G/96G/核显模拟截图走查。

**v0.20.2 摘要**：修复打开 Local AI Hub（已在托盘运行）时把豆包弹出/切到前台的问题。根因不是本软件或安装器启动豆包，而是单实例唤醒逻辑的两个缺陷叠加：第二实例加锁失败后误删运行中实例的 `instance.json`（owner PID），随后 `wake_existing_instance()` 只能按标题前缀 `Local AI Hub` 匹配窗口，把标题以 `Local AI Hub ...` 开头的豆包对话窗口当成主窗口唤醒；同时它跳过隐藏到托盘的自身窗口。现改为失败竞争实例不删元数据、唤醒仅接受 owner PID（元数据缺失时也只接受 `LocalAIHub.exe` 进程）、支持恢复托盘隐藏窗口，并记录启动审计日志；新增 3 项单实例回归测试。实机核对快捷方式/App Paths/Run/计划任务均无异常，覆盖安装后桌面/开始菜单/托盘唤醒验证豆包进程不变。

**v0.20.1 摘要**：按 v0.20.0 实际界面截图整改——① **社区新闻列表大空白**：淡入上滑动效误对布局管理的卡片执行 `pos` 位移动画，布局未激活时把目标位置捕获为 `(0,0)` 并永久覆盖布局，导致前 6 张卡片叠在顶部、第 7 张落到 800px 之后；`desktop/motion.py` 改为布局控件只淡入不位移，20 张卡片紧凑连续，1280×720 / 1440×900 / 1920×1080 与浅/深色均验证。② **界面文案继续去术语**：社区副标题改「看看 AI 圈最近的新鲜事，点标题就能看原文…」，按钮/状态/弹窗去「只读聚合、本地缓存、清空缓存、端点」；社区设置、外部模型服务、AI 漫剧准备卡、扫描/向导/设置等改人话；顶栏只显示「模型目录 v11」，完整信息放悬停提示，隐藏重复来源 badge 与重复模式徽标。③ **逐页走查修复**：简单工作台「需先准备」卡标题零宽/异常高、重复介绍卡、专业工作台默认选中超分模型、我的作品重复头部与空态批量删除按钮、导航错误高亮、简单来源 badge 截断、隐私说明与云同步 footer 等。新增 4 项回归测试与真实窗口走查脚本 `scripts/ui_walk_v0201.py`；仍无 Authenticode 证书，继续 Ed25519 签名清单 + SHA-256 信任根。

**v0.20.0 摘要**：按独立审计报告（`docs/audit-v0.19.0/`）完成 P0×1 + P1×10 + P2×24 逐项整改，修复清单见内部留档 `docs/audit-v0.19.0/修复清单-v0.20.0.md`（不随公开仓库分发）。① **AI 漫剧端到端链路打通（P0）**：6 个内置包不再为空——关键帧/白模/角色资产使用内置标准 API 图，视频/超分绑定本机 `blueprints` 并在默认权重缺失时回退到本机已检出的 H3 / SeedVR2 7B int8 权重；蓝图内联子图可展开为 API 图，子图/自定义节点边界诚实报告；准备卡可把本机全部已发现工作流（`user/default/workflows`、`user/default/subgraphs`、`blueprints`、`custom_nodes/*/example_workflows`）绑定到关键帧/白模/视频/超分阶段，支持「校验 / 试运行」dry-run 与解除绑定；本机 IndexTTS / CosyVoice 做真实端口/服务探测，提供「配音设置」配置页（启动命令、一键启动并检测、登记端点，端点不可达绝不显示可用）。真实复测脚本 `scripts/verify_v020_drama_chain.py` 在本机 ComfyUI 0.46 完成发现 140 工作流/31 模型 → 启动 → 绑定 → 校验 → 最小核心图实时提交并完成 → 停止释放端口，日志见 `docs/audit-v0.19.0/_logs/v020-real-chain.log`。② **高危/权限与数据安全**：AI 讲讲配置改回 `<data_dir>/community_ai.json` 并安全迁移旧双层目录为 `.bak`；我的作品删除含定稿角色的漫剧默认阻断，需勾选+输入标题二次确认；后端删除必须携带预览接口签发的一次性 `confirm_token`（绑定 ID 集合、10 分钟过期）；诊断包递归脱敏主机名与绝对路径，并如实提示无 Authenticode 证书；外部 MCP 无确认回调时 fail-closed。③ **体验与界面**：总览「榨干」档时延文案改独占整行（1280/1440/1920 浅深复截）；工作流扫描补 `blueprints` / `subgraphs`；修复空会话残留、重复社区卡、空态引导、隐私提示、Toast 动效 effect 清理；旧 Web 控制台与设计母版去 Neon/旧绿。④ **测试与发布**：修复 3 条稳定失败测试与全仓 mypy（含 `scripts/generate_app_icon.py`，152 源文件 0 错）；新增 `test_v020_audit_fixes.py`、`test_v020_drama_*.py`、`test_v020_community_ai.py` 共 52 项回归与真实目录树/真实容器路径/本地回环测试；README/USER_GUIDE 版本与截图同步 v0.20.1；安装器清理遗留 `is-*.tmp`、卸载先结束进程、释放锁文件删除；`publish_release.py` 支持 `--prune-github-releases` 自动删旧 Release；**仍无 Windows Authenticode 证书（外部条件限制），继续以 Ed25519 签名清单 + SHA-256 为信任根并在诊断/关于/指南中诚实说明**。

**v0.19.0 摘要**：修复简单模式反馈的四个问题——① **AI 漫剧环境误检修复**：ComfyUI 发现支持非默认端口 / 已有运行实例 / 已安装目录 / 用户工作流与 `custom_nodes` 示例工作流 / 模型清单；配音识别本机已装 IndexTTS、CosyVoice；文本模型只读探测本机 Ollama / LM Studio / llama.cpp / vLLM；已安装未启动显示「已找到本机环境，点启动并检测即可，无需重新下载」，全部检测由约 67 秒优化到约 1.7 秒；简单漫剧页收敛为「一句总览 + 每项一行人话状态 + 唯一主按钮（启动并检测 / 去准备）」，技术术语全部收进「查看详情」与专业模式。② **简单模式全局去专业术语**：社区卡片改「AI 圈新鲜事 / 点标题看原文」，去掉「只读 · 本地缓存 / 不登录 · 不发帖」等 badge 与技术说明，来源管理和空态 / 离线 / 错误提示改人话。③ **社区紧凑新闻流**：默认 20 条 +「加载更多」+20，标题 / 摘要各最多 2 行截断，卡片固定来源 / 时间 / 热度，标题主题感知可点击在浏览器打开原文；AI 讲解独立弹窗不撑开列表；浅 / 深色适配。④ **社区新闻「AI 讲讲 / AI 总结」**：本地优先自动发现（Ollama / LM Studio / llama.cpp / vLLM / 已保存端点或工作台模型），可选外部 OpenAI 兼容 API（默认关闭、点击才调用、首次隐私确认、Key 掩码、不写日志/导出）；中文三点简短讲解、流式 / 停止 / 重新生成 / 复制 / 收起、内容哈希缓存、无配置人话引导、错误保留打开原文；专业模式「AI 总结设置」可配来源 / 模型 / 超时 / 清缓存。新增 `tests/test_v019_drama_discovery.py` 6 项 + `tests/test_v019_community_ai.py` 9 项。

**v0.18.0 摘要**：界面整体视觉重做——① **启动默认浅色**（首次启动 / 未保存偏好时默认 light，启动前先读取持久化 `ui.theme` 避免闪烁；已保存 dark 偏好保留）；② **全面去荧光绿**，旧霓虹 tier 色映射为低饱和橄榄绿 / 青灰 / 暖铜；③ **双主题暖色重做**：浅色为暖米白 / 奶油白 / 沙色 1px 边框 / 暖炭字 / 克制陶土主强调，深色为暖炭分层 / 暖灰字 / 低饱和暖铜琥珀强调；语义色两套统一降饱和并保证 WCAG 对比度；④ 原创 Qt 设计系统（4/8/12/16/24/32 间距、8–16px 圆角、字体层级、导航选中条、按钮 / 输入 / 下拉 / 搜索 / 表格 / 菜单 / Toast / 进度条 / 滚动条 / 空态 / 错误态统一 QSS），覆盖简单模式 6 项与专业模式 10 组全部页面及弹窗 / 工作台 / 漫剧 / 社区 / 我的作品 / 设置 / 引导 / 托盘，保留主题切换与 `ui.animations` 动效；新增 `tests/test_v018_design_system.py` 9 项与主题回归测试，浅 / 深色关键页面实际截屏检查。

**v0.17.0 摘要**：全软件用户可见的旧模式称谓统一更名为**「专业模式」**（内部键 `complex` 保留，旧设置 / 旧数据 / 旧测试无需迁移）；新增一套克制、轻薄、可关闭的交互动效——页面 / 导航切换淡入上滑、卡片与弹窗淡入缩放、按钮按下微反馈、工作台流式输出光标 `▍` 与「思考中 / 生成中」呼吸点 + 柔和扫光、进度条流动高光、部署日志平滑展开收起、Toast 滑入淡出、下拉菜单淡入与空闲呼吸点。动效 90–220ms ease-out、简单模式更短更克制；尊重系统「减少动画」（Windows `SPI_GETCLIENTAREAANIMATION`，可用 `LAH_REDUCE_MOTION` 覆盖），设置页与简单设置均提供「界面动画」开关（默认开启，关闭立即静态呈现）；不保留常驻大面积 `QGraphicsEffect`、工作台流式改为原地更新避免高频重绘；新增 `tests/test_v017_motion_mode.py` 12 项回归测试。

**v0.16.0 摘要**：新增纯本地、只读的**社区动态 / 发现最新**模块——不登录、不发帖 / 评论 / 私信、不引入云依赖、不采集隐私。内置 5 个实测可用的默认源（Hugging Face 热门模型、GitHub 热门 / 最新 AI 仓库、Hacker News AI、量子位中文 AI 资讯），以及默认关闭的可选源 Reddit r/LocalLLaMA 与 Civitai（仅安全内容，严格 NSFW 过滤）；支持自定义 RSS/Atom（启停 / 删除 / 恢复默认 / JSON 与 OPML 导入导出）；每源独立超时、失败隔离与重试并并发拉取，本地缓存带 TTL、刷新失败保留上次缓存、离线可看、可清空缓存；可按来源筛选、关键词搜索、「最新 / 今日 / 本周」排序、手动刷新并显示上次更新时间，条目可打开原文或复制链接，缩略图仅允许 `http(s)` 并带安全占位。专业模式新增顶层「社区动态」页，简单模式首页 / 工作台新增「社区新鲜事」卡片；设置页可配超时、缓存 TTL、每源条数与代理，并为未来云端预留只读 `export_index()` 边界。

**v0.15.2 摘要**：应用图标重做为**浅色、极简、干净**的「中心节点」设计——白色→淡蓝圆角底、柔和蓝 / 青 / 淡紫三个圆点，去掉深蓝底、叠层窗口 + 节点与柠檬绿荧光元素；`app.png`（512px）与 `app.ico`（16/20/24/32/40/48/64/128/256 共 9 帧）全链路替换窗口 / 任务栏 / 托盘 / 安装器 / 开始菜单与桌面快捷方式 / 侧栏品牌标 / README 与 `docs/design` 预览（A/B/C 三候选内评选优 A，详见 `docs/design/app-icon-preview.png`、`app-icon-sizes.png`）。

**v0.15.1 摘要**：修复 v0.15.0 升级后简单模式看不到任何模型的问题——简单工作台不再把本机已安装但「未就绪」的模型过滤掉，打开工作台就会显示当前聊天 / 画图模型并说明「需先准备」；「更换」弹窗列出全部已安装模型（聊天 / 画图在前、其他模型在后），均可切换并持久化；简单首页区分「已安装待准备」与「未安装」，模型下载页新增已安装模型汇总卡与「去工作台查看和切换」；专业模式、模型下载、完整性校验与既有数据不变。

**v0.15.0 摘要**：体验增强版本（纯本地，不引入登录 / 云；应用名称、包名、数据目录与安装目录完全兼容）——按三视角审查拍板的 18 项体验增强全部落地：① **简单模式**：零决策首启向导（只问想做什么）、下载页真实暂停 / 取消 / 续传 / 重试 + 大小速度剩余时间、设置页退出程序 / 关闭即退出（默认仍最小化托盘）/ 反馈问题 / 导出诊断 zip / 隐私说明、首页加「我的作品」入口、错误提示去术语；② **工作台**：聊天会话落库（切换 / 删除 / 复制 / 重生成）、流式输出与「停止生成」（保留已生成部分）、画图可取消、当前模型可见可换并持久化、图片放大 / 另存 / 打开文件夹、「再画一张」沿用上次提示词；③ **我的作品**：统一聚合对话 / 图片 / 文件 / 漫剧，删除连产物文件并二次确认显示将清理文件数、释放空间与影响范围，漫剧定稿资产默认保护；④ **存储占用与安全清理**：只读展示 + 白名单仅 `logs / updates / temp`，`models / outputs / drama` 拒绝；⑤ **AI 漫剧**：排队状态、已用时 / 预计剩余时间、错误友好化、缺能力徽标 + 去准备、续跑横幅、打开文件夹、删除项目二次确认、简单向导环境未就绪时「去准备环境」为主 +「先用预览体验一下」为次并标注不会出成片；⑥ **接入总览**（编程工具 / AI 管家 / 外部应用桥接 + 本地与远程隐私提示）、**本地服务安全卡**（API 令牌，优先级 CLI > 环境变量 > 设置）、自定义 HF 镜像 / 网络代理 / 开机自启（`--minimized`，卸载清理）、外部 MCP 提交确认、模型体积与完整性校验；⑦ **在线更新**：自动检查开关 / 更新通道 / 跳过此版本 / Markdown 更新说明；⑧ **备份与迁移**：备份含漫剧与作品索引、诊断包 zip、数据目录迁移（复制 + 校验，安装版写注册表重启生效、旧目录保留）；⑨ 导航更新（专业 9 组新增「我的作品」与「接入总览」，简单 6 项），新增 `docs/CLOUD_READINESS.md` 写明云端扩展边界（稳定 ID、ISO-8601 时间戳、服务与 UI 解耦、不硬编码本地路径、导出 / 备份可复用）。

**v0.14.0 摘要**：界面与体验大版本（应用名称保持 `Local AI Hub`，内部包名/数据目录/AppId/安装目录/快捷方式完全兼容）——① **简单 / 专业两套完整界面**：简单模式为不懂电脑的用户提供独立信息架构（首页 3 大卡片：和 AI 聊天 / 画一张图 / 做 AI 漫剧；工作台自动选最佳本地模型 + 大输入框 + 一个大按钮；模型下载按用途大卡片「下载并使用 / 打开使用」；AI 漫剧一句话向导；设置只留模式切换、新手引导、在线更新、数据目录、关于帮助），不展示硬件指标/端口/日志/运行时/ComfyUI/高级参数；专业模式保留全部 19 页与专业功能（四档位、模型库、部署任务、MCP、技能、诊断、运行时开关等），两套界面共用后端与模型数据，顶栏模式切换即时重建整套导航与页面。② **导航重排与默认落点**：专业模式侧栏固定顺序为 总览 → 工作台（含编程接入）→ AI 漫剧 → 模型中心（模型目录/模型广场/在线更新）→ 部署与资产（模型库/部署任务/本机扫描）→ 方案与性能 → 智能管控 → 系统设置；首次安装引导完成与已有用户启动均默认进入「工作台」。③ **焦点方框彻底去除**：全局 `QPushButton/QToolButton/QCheckBox/QRadioButton` `outline: 0` + 按钮点击 `clearFocus()`，顶栏模式切换、胶囊按钮、侧栏导航点击后都不再出现方框，输入框/下拉框焦点边框保留。④ **新应用图标**：A/B 两版选优后的「叠层窗口 + 部署节点」深蓝圆角图标，打包 9 帧多尺寸 `app.ico`（16/20/24/32/40/48/64/128/256）与 `app.png`，替换窗口/任务栏/托盘/安装器/快捷方式/README。⑤ 版本 0.14.0，新增 `tests/test_v0140_dual_mode_ui.py` 回归测试与 `scripts/generate_app_icon.py` 图标生成脚本。

**v0.13.2 摘要**：更新体系三项增强——① **签名静态 Manifest 多源更新**：发布流程生成 Ed25519 签名的 `latest.json` + `latest.json.sig`（版本/Setup 文件名/大小/SHA-256/下载 URL 列表/发布时间/notes/最低版本），客户端按 `LAH_APP_UPDATE_MANIFEST_URLS` / `LAH_APP_UPDATE_MANIFEST_URL` / `settings.online.app_update.manifest_urls` 多候选依次拉取并先验签再比版本，可接国内 CDN/对象存储，失败自动回退 GitHub API / Supabase / 缓存；② **安装后健康检查 + 自动回滚**：升级前隐藏备份当前安装目录（排除数据/缓存），静默安装后以隐藏窗口运行 `--health-check`（捕获退出码/超时），成功清理备份并重启新版，失败/超时自动恢复上一版并重启，升级日志写入 `<data_dir>/updates/apply_update.log`，断电/取消中断在下一次启动给出中文恢复提示；③ **更新包断点续传**：curl 与 httpx 路径统一支持 `.part` 续传（`Range`/`-C -`），服务器忽略 Range 或 416、大小/SHA-256 不一致时清理重下并重试一次，保留实时速度/慢速超时，签名与哈希校验通过后才允许安装。没有 Authenticode 证书，继续以 Ed25519 + SHA-256 为信任根并在 SECURITY.md 说明边界。**v0.13.1 摘要**：修复 Windows 后台周期性终端黑框——本机 Blender MCP 5 分钟自愈计划任务 / HKCU Run 的 `powershell.exe -WindowStyle Hidden` 改为 `wscript.exe` 隐藏包装；全仓后台子进程统一 `CREATE_NO_WINDOW` + `STARTUPINFO(SW_HIDE)`，补齐 AI 漫剧 ffmpeg 与在线更新脚本发起路径；新增 `tests/test_windowless_v0131.py` 回归测试与 AST 审计。

**v0.13.0 摘要**：主发行切换为 **Windows 安装版（Inno Setup + PyInstaller onedir）**：安装后为共享运行时目录 `LocalAIHub.exe + _internal`，不再是每次启动解压到临时目录的单文件 EXE；安装器支持静默安装/覆盖升级/卸载、自定义安装目录与数据目录、用户级（默认免管理员）或所有用户安装、开始菜单/桌面快捷方式、添加删除程序与 App Paths 登记，并在安装后执行关键依赖与 `--security-status` 自检。多文件完整性清单、Ed25519 签名与反调试体系保留；在线更新改为下载并校验 `LocalAIHub-Setup-<ver>.exe`，退出后静默覆盖安装并保留数据后重启。发行资产为 `LocalAIHub-Setup-0.13.2.exe` 及 `.exe.sha256/.exe.sig/.integrity.json/.integrity.json.sig/.pubkey/latest.json/latest.json.sig`。

**v0.12.8 摘要**：桌面体验修复——左侧导航按钮点击后不再显示焦点方框（键盘可访问性保留，输入框与普通按钮焦点环不受影响）；环境引导从左侧栏移除独立入口，改为首次进入软件时自动展示一次的新手引导（可跳过并持久化，不阻塞主界面），之后仅从「系统设置 → 设置」页的「重新打开新手引导」进入，旧用户升级不重复弹出。基线沿用 v0.12.7：防逆向 / 防篡改组合防护——离线 Ed25519 完整性清单与启动校验、更新包 `.sig` 签名验签、轻量反调试检测、可选离线授权码；默认不启用授权，源码/dev 模式自动跳过严格校验，篡改进入安全降级而非静默崩溃。详见 [`docs/SECURITY.md`](docs/SECURITY.md)。

![Local AI Hub 总览（v0.21.0 界面截图）](docs/screenshots/dashboard.png)

![个性化推荐与硬件识别（v0.21.0 界面截图）](docs/screenshots/tiers-extreme.png)

---

## 目录

- [为什么是它](#为什么是它)
- [四档位：从轻松到把机器榨干](#四档位从轻松到把机器榨干)
- [参考机实测：207 GB 资产怎么被用起来](#参考机实测207-gb-资产怎么被用起来)
- [快速安装](#快速安装)
- [基础使用](#基础使用)
- [Supabase / GitHub 在线更新模型目录与软件本体](#supabase--github-在线更新模型目录与软件本体)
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
| 新模型两个月一代，客户端发版跟不上 | **模型目录双源在线更新（v0.12.0）**：目录快照可存 Supabase `model_catalog` 表（PostgREST）或 GitHub 仓库 / raw `catalog.json` / Release 资产，优先源 + 回退源自动切换，离线回退内置目录；支持启动同步、每 N 分钟后台轮询（默认 30 分钟）与立即刷新，版本更高或同版本内容变化即原子替换 `remote_catalog.json` 并清空匹配 / 扫描 / 推荐缓存。**软件本体也可在线更新**：同时检查 Supabase `app_release` 与 GitHub Releases 的 latest tag，展示更新说明 / 发布时间 / 下载大小 / SHA-256 校验状态，仅允许 https 下载并校验 SHA-256，桌面顶栏新版本横幅 + 设置页入口，安装前需确认（不静默覆盖运行中的 EXE） |
| 桌面工具依赖多、安装重 | 单进程 FastAPI + 零构建深色前端，clone 后 `pip install -r requirements.txt` 即可一条命令启动；无需外部数据库服务——生命周期状态（模型登记、部署记录、生成历史）持久化在用户数据目录下的单个 SQLite 文件，模型目录、配置与各类缓存均为 JSON 文件 |

核心原则：**v0.21.0 起按实际检测到的显卡 / 显存 / 内存 / CPU / 磁盘 / 系统生成个性化方案（249 条 GPU 资料库 + `personalized.py` 推荐引擎），旧四档模板继续保留兼容；显存规划上限为检测到的实际显存扣除 0.75 GB 桌面/驱动预留，内存规划预留按系统取值（Windows 4 GB / macOS 3.5 GB / Linux 3 GB，且不低于档位配置）；大显存卡自动全量驻留更大的模型，纯 CPU 机器走独立分支（不做虚假的 SSD 流式、限制模型体积上限）。整档方案还会输出 `disk_budget`，汇总下载体积 + 页面文件与目标盘剩余空间，超出时给出警告。不伪造「能跑」——每档都写清楚卸载、SSD 流式、耗时与 OOM 风险；写盘提示按当前机器与模型的实际适配动态生成：只有模型确实溢出显存+内存、启用 SSD 流式/大页面文件时才标注 **「可能写入磁盘」**，显存不足但内存可承载时标注 **「内存卸载 · 不写盘」**，全量驻留不显示写盘提示。**

> 已知限制：多 GPU 机器不会合并多卡显存（个性化建议取显存最大的加速卡，并如实说明）；AMD ROCm / Intel Arc / Apple Silicon / 核显 / 纯 CPU 在个性化引擎中给出对应的可执行建议或降级说明，不把不支持的加速后端写成「可直接跑」。

---

## 四档位：从轻松到把机器榨干

四档位不是简单换模型，而是四套不同的资源策略：

| 档位 | 定位 | 资源策略 | 文本 | 图像 | 视频 | 超分 | 语音 | 3D |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **轻松** Easy | 轻量日常，即开即用 | 全量驻留，不卸载，秒级 | Qwen3.5 4B / Gemma 4 E4B | SDXL 1.0 * | LTX-Video 2B | RealESRGAN x4plus | CosyVoice3* + faster-whisper | TripoSR |
| **中等** Balanced | 8GB 甜品区 | 少量内存卸载，质量/速度平衡 | Qwen3.5 9B | SDXL 1.0 * | LTX-Video 2B | RealESRGAN x4plus | CosyVoice3* + faster-whisper | TripoSR |
| **吃力** Hard | 压满 8GB 显存 + 16GB 内存，按需内存卸载；超出显存+内存时才启用 SSD 流式 | 12GB 内存卸载 + 12GB SSD 流式预算 | Qwen3.8 27B* / Qwen3.6 35B-A3B* / Gemma 4 12B | Qwen-Image 2.1* / Edit 2511* | Wan 2.2 TI2V 5B | SeedVR2* / RelayVSR* / RealESRGAN x4plus | IndexTTS 2.5* / CosyVoice3* / faster-whisper | TRELLIS 2 / Hunyuan3D 2.1* |
| **榨干** Extreme | 本机全资产上阵，按实际显存/内存缺口决定内存卸载或 SSD 流式，按实测调优参数推到物理极限 | 12.5GB 内存卸载 + 48GB SSD 流式预算 + 阶段串行 | Qwen4-35B-A3B（128K ctx、ncmoe=38） | Qwen-Image 2.1 + Edit 2511 + 全 LoRA | MiniMax H3 Ref2VA 33B + FL2V/Ref2V/Pika LoRA | SeedVR2 + RelayVSR + RealESRGAN + RIFE 补帧 | IndexTTS 2.5 + CosyVoice3 + faster-whisper | TRELLIS 2 + Hunyuan3D 2.1 |

> \* 带 `*` 的条目是参考机上已安装的本机专属权重；普通干净机器上未命中的本机专属条目会自动回退到可下载目录模型（如 `Qwen3.5 4B/9B` Ollama、Gemma 4、`faster-whisper-medium`、RealESRGAN x4plus、TripoSR / TRELLIS 2）。8GB 参考机（0.75GB 显存预留）在干净环境下轻松档的 SDXL 1.0（约 6.94GB）会判为显存不足，实际覆盖 5/6；16GB/32GB 对照机四档位均可覆盖 6/6。

**榨干档位的真实配置（不是保守演示）**

> **v0.25.5：写盘提示按当前机器与模型的实际适配动态生成。** 只有模型溢出显存+内存、确实启用 SSD 流式或大页面文件时才在卡片、方案页和前端标注「可能写入磁盘」，并在方案顶部汇总具体哪些品类会流式（如 8GB/16GB 参考机的榨干档仅「文本生成」Qwen4 启用流式，图像/编辑、视频、3D 走内存卸载不写盘）；显存不足但内存可承载时显示「内存卸载 · 不写盘」；全部可全量驻留时（如 16GB/32GB 榨干档）不显示写盘徽标，也不会出现 48GB 页面文件预算/警告。页面文件预算只统计实际 `uses_disk_streaming` 的首选与本机清单模型。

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

### Windows 安装版（v0.27.0 推荐）

下载 [`LocalAIHub-Setup-0.27.0.exe`](https://github.com/i-am-cie/local-ai-hub-next/releases/download/v0.27.0/LocalAIHub-Setup-0.27.0.exe) 双击安装（默认用户级安装到 `%LOCALAPPDATA%\Programs\Local AI Hub`，可改目录；支持 `/VERYSILENT`、`/DIR=`、`/DATADIR=`、`/ALLUSERS`）。安装器会创建开始菜单/桌面快捷方式、卸载项与 App Paths，并在安装后自检运行文件完整性。卸载默认保留数据目录，可勾选或传 `/DELETEDATA=1` 删除。详细说明见 [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md)；安全性验证见 [`docs/SECURITY.md`](docs/SECURITY.md)。

> **首次运行与校验（尚无 Authenticode 证书）**：当前安装包未购买 Windows 代码签名证书，SmartScreen 可能显示「Windows 已保护你的电脑」；请点「更多信息 → 仍要运行」，或先核对 SHA-256 后再安装。发布页同时提供 `LocalAIHub-Setup-0.27.0.exe.sha256`、`LocalAIHub-Setup-0.27.0.exe.sig`（Ed25519）、`integrity.json` 与 `latest.json`：PowerShell 执行 `Get-FileHash .\LocalAIHub-Setup-0.27.0.exe -Algorithm SHA256`，与 `.sha256` 文件比对一致即说明下载未被篡改。应用内更新同样先校验 Ed25519 签名再校验 SHA-256；完整边界见 [`docs/SECURITY.md`](docs/SECURITY.md)。

源码开发/便携运行需要 **Python 3.11+**（推荐 3.12）与 Git。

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
- **应用内使用**：模型工作台（文本 / 图像 / 视频 / 3D），简单模式与专业模式双模式切换及独立功能开关；内置「AI 漫剧创作」卡片，自动发现并按需启动本机 ComfyUI（默认 `127.0.0.1:8188`），一键在浏览器进入已保存的漫剧工作流，支持目录/端口/自动启动配置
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
- **新手引导（模型安装向导，v0.7.0；Onboarding 2.0，v0.11.0；v0.12.8 收敛入口）**：
  - **首次进入自动展示一次**：全新数据目录第一次进入软件时自动展示 6 步向导——硬件体检 → 本机检测 → 用途与档位 → 推荐清单 → 一键安装 → 开始使用；先检测电脑里以前装过的模型、LoRA / VAE / 编码器等配套组件与工具链，并逐项解释「这个模型是干什么用的」。跳过或完成后状态持久化，后续启动不再自动弹出；中途关闭也视为已展示一次，可从设置页重新打开继续。左侧栏不再单独设「环境引导」入口，旧用户升级（已有设置）不重复弹出；之后可在「系统设置 → 设置」页的「新手引导」卡片点「重新打开新手引导」进入。
  - **用途多选（7 项）**：`drama` AI 漫剧全套、`text_code` 文本对话与编程、`image` 图像生成与编辑、`video` 视频生成、`audio` 配音与字幕、`3d` 3D 生成、`light` 轻量体验（低配友好）；可多选，组件按用途合并去重、必选项合并。
  - **模型档位单选（5 档）**：`reuse` 仅复用本机已有（不下载）、`light` 轻量省资源（≤ 8 GB）、`balanced` 均衡推荐（默认）、`high` 高性能、`max` 极致榨干；向导按本机显存 / 内存给出推荐档位与含具体数值的理由，也可选择「跟随推荐（自动）」。
  - **推荐清单分组**：模型（组件标题 / 选中模型 / 体积 / fit 徽标 / 兼容状态徽标 `supported` / `degraded` / `unsupported` / `local` / 理由与警告 / 替代方案，可调整或跳过）、工具（已安装路径或缺失项 + 安装命令 / 官网 / 需管理员提示）、依赖（运行时 / Python 约束 / 驱动等）、复用项（本机已有模型与工具）、跳过项；汇总下载体积、预计耗时、目标盘剩余空间、显存 / 内存与兼容总徽标。
  - **一键安装编排**：前置工具检查 → 模型 / 组件部署 → 后置验证；实时状态 / 阶段名 / 最近日志 / 失败原因与修复建议，支持单项重试、暂停与取消；手动工具按「检测 + 安装指引 + 重新检测」闭环处理（`LAH_SKIP_ONBOARDING=1` 可跳过自动进入）。
  - **计划保存 / 导出 / 导入 / 恢复与断点续跑**：可保存当前计划、导出 JSON、从文件导入或恢复最近保存的计划；中途关闭后重新进入向导会恢复上次步骤、用途 / 档位 / 计划与部署状态；完成页可按用途直达 AI 漫剧 / 工作台 / 模型库 / 编程接入 / MCP / 外部工具 / 智能管家，并刷新模型登记；未全部就绪时可「跳过未完成项，仍然完成」（强制完成）。
  - **模型库显示用途**：模型卡片新增「用途 · 角色：说明（何时使用）」一行；第三方扫描接入的模型只读登记，不再显示不可用的「启动」按钮
  - **llama-server（GGUF）接入打通**：工作台对话、智能管家与 `chat_with_model` 支持 OpenAI 兼容的 `/v1/chat/completions` 端点；本机扫描会探测运行中的 llama-server（默认 `http://127.0.0.1:8081`，用「编程接入」里的服务地址）并登记为可对话模型；Codex 接入改用 `wire_api = "chat"`，Claude Code 明确标注需要 Anthropic→OpenAI 翻译代理
  - **终端与 MCP 可用的引导能力**：`local-ai-hub onboard` 保留旧 `report / state / reset / routes / plan / deploy`，并新增 `purposes`、`tier`、`save / export / import / restore`、`recheck`、`verify`、`cancel / pause`、`complete --force`（`--route / --purposes / --tier / --out / --in / --tool / --component` 等参数，`--json` 全支持）；MCP 引导工具在 `get_onboarding_state / get_environment_report / list_onboarding_routes / deploy_onboarding_route` 基础上新增 `set_onboarding_preferences`、`get_onboarding_plan`、`verify_onboarding`、`recheck_onboarding_tools`、`complete_onboarding`（`deploy_onboarding_route` 支持 `component_id` 单行重试）。
  - **审计文档**：`docs/local-assets-audit.md`（本机约 199.9 GB 模型资产分类盘点与作用说明）、`docs/polish-audit.md`（打磨点审查报告）
- **AI 漫剧创作系统（v0.10.0）**：桌面端新增第二十个页面「**AI 漫剧**」（左栏顶级分组），把「剧本/分镜 → 角色与场景资产 → 白模预演（带动作）→ 镜头出图 → 图生视频 → 配音/音效 → 超分 → 合成导出」八阶段做成**项目级端到端流水线**：
  - **项目库与看板**：新建/导入项目（题材预设、项目模板、风格包、集数）、项目卡片（进度/阶段/占位/失败/待拍板徽标）、剧集→场次→镜头分镜看板（景别/角度/运镜/时长/角色/对白/心理活动/5 个镜头级阶段徽章）、「一键继续制作」「重跑失败镜头」「重跑本镜头」、角色与资产面板（主角与有名/重复出场配角、含状态变化的角色需「拍板定稿」，一次性背景角色自动定稿）、任务与日志、成片清单预览、项目包与模板包导入导出。
  - **内置模板与示例（需自行准备 ComfyUI 等运行环境）**：内置 26 个题材预设（都市逆袭、悬疑推理、古风权谋……到 v0.11.3 新增的重生复仇、战神归来、霸总甜宠、神医鉴宝、玄幻修仙、历史穿越、规则怪谈、赛博朋克、民国谍战、宫斗宅斗、萌宝日常、乡村致富、电竞热血、武侠江湖、刑侦悬疑、末日囤货、年代烟火、灵异直播；另支持自定义题材 CRUD，可基于任一题材复制骨架或从零生成通用骨架，持久化到用户数据目录，内置不可改删、可另存为自定义）、14 个分镜模板、8 个风格包、19 个白模动作模板、6 个工作流模板包、10 个音色预设、3 个项目模板；提示词按中文画面语义自动合成（角色三视图设定稿、资产设定稿、关键帧、图生视频、白模、配音行、负面词），默认超分 `SeedVR2 7B(int8)` 960×540→1920×1080（每镜头可覆盖）；支持导入导出可分享的模板包（风格包 / 带 ComfyUI 工作流的模板包 / 动作模板 / 音色 / 题材与项目模板）。示例见 `examples/drama/`。
  - **真实可用 + 明确占位**：接入 ComfyUI（按模板包中的 API 工作流 + 占位符驱动关键帧/白模/图生视频/超分）、OpenAI 兼容端点或 Ollama（剧本生成，失败回退内置题材模板并提示）、TTS 适配器（`/audio/speech` 配音）、ffmpeg（全部镜头有真实视频时合成成片）；未接入真实服务时生成明确标注 `simulated: true` 的占位预览（深色 SVG 卡片、计划 JSON、SRT 字幕与成片清单），绝不假成功。流水线支持断点续跑、幂等键回放、失败隔离与失败镜头重跑。
  - **四端一致**：REST `/api/drama/*`（50 个端点，中文 `detail` + 结构化 `error{code,message}`）、CLI `local-ai-hub drama …`（21 个 action，`--json`）、MCP 26 个漫剧工具（11 只读 + 15 写受 `mcp_write_access` 门控；内置工具共 93 个：42 只读 + 51 写（v0.12.0））、桌面「AI 漫剧」页面共用同一 `container.drama` 服务。详见 [`docs/DRAMA.md`](docs/DRAMA.md) 与 [`docs/drama-architecture.md`](docs/drama-architecture.md)。
  - **先建后选、题材与分镜随时定（v0.11.3）**：桌面「新建项目」主按钮直接一键创建空白项目「未命名漫剧」（1 个空白剧集、尚未选题材、无角色/资产/分镜）并进入详情，「从模板新建」保留为次要入口；详情页新增「**项目设定 / 题材与分镜**」区——可随时选内置或自定义题材（内置 / 自定义徽标）、选风格包、填写 / 修改梗概，点「应用题材并生成分镜」（`DramaService.apply_genre` / `POST /api/drama/projects/{id}/apply-genre` / CLI `apply-genre` / MCP `apply_drama_genre`）；已有分镜时先确认覆盖，或选择「仅补全空项」（`fill`）保留现有分镜；`replace` 只重建场景 / 镜头，项目标题、备注、已有梗概、已有角色与资产（含 id、定稿状态、引用）全部保留，按名补齐缺失角色 / 资产；首次选题或切换题材自动采用题材默认风格包。自定义题材可新建（`＋ 自定义题材`）、编辑、另存为自定义、删除（`GenreDialog`、REST `/api/drama/genres*`、CLI `genres / genre-create / genre-update / genre-delete / genre-save-as`、MCP `list_drama_genres / get_drama_genre / create_drama_genre / update_drama_genre / delete_drama_genre / save_drama_genre_as_custom`），模板包导出导入自动涵盖自定义题材且不覆盖内置。
  - **新建不阻塞、项目与剧集随时改（v0.11.2）**：「新建 AI 漫剧项目」弹窗去掉必填的集数字段，标题可留空（自动命名「未命名漫剧」），打开即可一键创建；服务层 `create_project({})` 兼容缺失 / 空 / 0 / 负数 `episodes`（统一按 1 集）与空白标题并在返回值与摘要中标注 `editable / edit_hint`；REST `POST /api/drama/projects` 可省略请求体，CLI `drama create` 无需 `--title`，旧 `episodes` 参数保持兼容。项目概览新增「**编辑信息**」（标题 / 题材 / 梗概 / 备注，走 `update_project`），看板新增「**＋ 新增一集 / 编辑本集 / 删除本集**」（单集时也显示）：新增剧集可选复用题材模板（默认，自动生成场景与镜头，可直接继续制作）、复用上一集分镜副本或留空；删除需确认，单集时明确提示「至少保留 1 集」并拒绝（REST 409）；切换 / 刷新 / 继续制作后保留当前集选择；旧项目包缺少 `title` 或 `episodes` 也能兼容导入。
- **在线更新 2.0：模型目录双源实时更新 + 软件本体更新（v0.12.0）**：
    - **模型目录双源**：保留 Supabase PostgREST 源，新增 GitHub 目录源（仓库 / 分支 / 路径、raw `catalog.json` 直链、Release 资产 `catalog.json`），同一套 catalog schema 与 `validate_catalog(..., trusted_sources=True)` 校验；支持「优先源 + 回退源」，两者都不可用或离线时仍回退内置目录。
    - **实时刷新**：`settings.json` 的 `online` 节点配置优先源 / 回退开关 / 轮询分钟（默认 30，0 关闭）/ 自动同步 / GitHub 源字段 / 软件更新字段；启动时自动同步 + 后台轮询线程 `CatalogPoller`（去抖、忙跳过、失败不抛，不阻塞 UI，保存配置后热重配）；远端版本更高或**同版本内容**变化（`content_digest` 仅覆盖 `categories + models`）即刷新 `remote_catalog.json`、清空匹配 / 扫描 / 推荐缓存并展示 `changes` 摘要；手动「立即同步 / 刷新」始终立即拉取。
    - **软件本体更新（v0.13.2 增强）**：优先读取已配置的**签名静态更新清单** `latest.json` + `latest.json.sig`（可配 CDN/对象存储多个候选 URL，先 Ed25519 验签再解析版本/Setup 文件名/SHA-256/下载地址列表/最低版本，失败给中文提示并回退到缓存）；未配置或全部清单失败时回退 Supabase `app_release`（`enabled = true`，只读，256 KB 上限）与 GitHub Releases（`/repos/{repo}/releases/latest`），取版本最高者为最新，本地版本高于或等于远端不算可更新。下载仅允许 `https://`（GitHub 下载域 / `*.supabase.co`；签名清单里的镜像使用清单声明的 https 地址），流式写入 `<data_dir>/updates`，支持 `.part` 断点续传（`Range`/`-C -`；服务器忽略 Range/416/大小或 SHA-256 不一致会清理重下并重试一次，上限 300 MB）；SHA-256 与 Ed25519 签名通过后才允许安装。安装必须显式确认（无 SHA 时还需 `allow_unverified`）；Windows 安装版生成隐藏 `apply_update.bat`：等待退出 → 隐藏备份当前安装目录（排除数据/缓存）→ 静默 Setup → 隐藏运行新版 `--health-check`（默认 45s 超时）→ 成功清理备份并重启新版，失败/超时自动从备份恢复上一版并重启，日志在 `<data_dir>\updates\apply_update.log`；断电或取消中断会在下次启动提示恢复（`recovery_notice`）。非打包版返回明确的手动替换指引。
    - **四端入口**：REST `POST /api/v1/catalog/test`、`PUT /api/v1/settings/online`、`GET /api/v1/app-update/status`、`POST /api/v1/app-update/{check,download,install}`，`POST /api/v1/catalog/sync` 支持 `source`；CLI `catalog status|test|sync`、`update status|check|download|install`、`sync --source auto|supabase|github`；MCP 新增 3 只读 + 4 写工具（共 93 个）；桌面「在线更新」页新增来源与定时同步卡片、软件本体更新卡片，主窗口顶栏新版本横幅（启动非阻塞检查，失败静默），设置页「关于」卡片新增检查更新入口。
- **深色 / 浅色双主题与侧栏精简（v0.12.1）**：
    - **双主题**：`desktop/theme.py` 定义 `DARK`（默认，保持原黑底白字 / 柠檬绿视觉）与 `LIGHT`（浅色底白卡片深色字 / 深橄榄绿强调）两套完整语义令牌与 QSS 模板，覆盖卡片、文字层级、边框、hover / 选中态、危险 / 成功 / 警告色、8 种徽标色调、Toast、输入框与禁用态、下拉弹层、复选框、进度条、滚动条、表格 / 表头 / 列表、菜单 / 工具提示、更新横幅、引导步骤条与自绘控件（品牌标 / 环形仪表 / 开关 / 图标）；`desktop/` 除 `theme.py` 外已无硬编码颜色。顶栏右上角按钮一键切换（深色时显示「浅色模式」+ 太阳图标，浅色时显示「深色模式」+ 月亮图标），设置页新增「外观主题」卡片可下拉选择，切换后当前窗口全部页面 / 控件立即生效无需重启；选择持久化到应用设置 `ui.theme`（`dark|light`，带校验，非法值拒绝、损坏值回退 `dark`），重启自动恢复。
    - **侧栏精简**：移除左下角「当前模式」卡片、「模型目录」卡片与长版本说明，只保留一行轻量版本号；简单 / 专业模式分段开关移到顶栏（保留原切换逻辑、持久化与状态同步）；模型目录版本 / 来源 / 更新时间合并为顶栏紧凑胶囊（悬停显示完整详情与「在线更新」入口提示），原「在线更新」页面信息与入口全部保留可达。
- **Windows 系统托盘常驻（v0.12.6）**：关闭主窗口默认隐藏到托盘（复用 `assets/app.ico`），后台服务、部署与漫剧任务及托管进程继续运行；托盘 tooltip 显示应用名 / 版本 / 当前模式 / 运行状态 / 后台任务数，双击或右键菜单「显示主窗口」恢复并激活；右键菜单含模式与任务数只读状态、简单 / 专业模式切换、直达工作台 / 模型广场 / AI 漫剧 / 部署任务 / 设置、「关闭窗口时最小化到托盘」勾选（默认开启，`tray.close_to_tray` 持久化，兼容旧配置）与「退出 Local AI Hub」；首次隐藏仅弹一次托盘提示（`tray.hide_notice_shown`）；托盘不可用（`QT_QPA_PLATFORM=offscreen`、无托盘环境）或 `--smoke-test` 自动降级为正常关闭退出。详见 [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) 系统托盘章节。
- **防逆向 / 防篡改组合防护（v0.12.7）**：离线 Ed25519 完整性清单 + frozen 启动校验（`ok / skipped / unavailable / tampered`）；GitHub Release `.exe.sig` 侧车签名，下载后与安装前验签，被篡改状态拒绝在线更新；轻量反调试仅 frozen release 生效、温和处理且可环境变量关闭；可选离线授权码默认关闭（不绑定硬件、无在线激活）。构建侧为 PyInstaller + Nuitka 核心模块混合方案，私钥仅存本地 `secrets/`、客户端只嵌公钥。安全目标、密钥管理、降级行为、反调试排障与 A/B 评估结论见 [`docs/SECURITY.md`](docs/SECURITY.md)。
- **系统体检、备份恢复、模型端点生态与可靠性（v0.9.0）**：
  - **系统体检**：桌面端新增第十九个页面「**系统体检**」（左栏「系统设置」组），一键汇总 8 类检查——硬件/加速器兼容、Python 解释器、Git/ffmpeg/Ollama/ComfyUI、本地端口、数据目录与磁盘、配置与 SQLite 完整性、最近错误日志、近期失败部署，逐项给出中文摘要与可操作修复建议；支持 JSON 报告复制/导出与快速模式。REST：`GET /api/diagnostics`、`GET /api/diagnostics/summary`；CLI：`local-ai-hub diagnose [--quick] [--json] [--fail-on-warn]`。
  - **配置与模型登记备份恢复**：默认脱敏导出设置与模型登记（密钥置 `***`、路径只留文件名），导入先校验/预览、写入前自动快照到 `<data_dir>/backups/`，合并恢复不删除既有记录、不复活陈旧 `running` 状态、非法备份零改动；设置段复用 SettingsService 校验规则，脱敏占位不覆盖现有真实密钥。REST：`/api/backup/*`；CLI：`local-ai-hub backup [export|validate|import]`；桌面「系统体检」页内置备份导出/预览导入卡片。
  - **自定义 OpenAI 兼容模型服务端点**：桌面「设置」页新增「外部模型服务（OpenAI 兼容端点）」卡片，登记本机/局域网（公网需显式允许）的 `openai` / `ollama` 端点、探测 `/models` 健康状态、启停/删除与预设导出导入；任何入口只返回 `api_key_set` 与后 4 位提示，不回显明文密钥；REST 9 条 `/api/endpoints*`、CLI `local-ai-hub endpoints [list|add|update|remove|enable|disable|probe|export|import]`、MCP 6 个工具（内置工具共 **47** 个：23 只读 + 20 写，写工具受 `mcp_write_access` 门控）。
  - **兼容性收尾与可靠性**：桌面「模式与开关」可切换 Python 解释器（`runtime.python_exe`，切换后自动清理双探测缓存，兼容旧顶层 `python_exe`）；总览与环境引导展示硬件兼容徽标与降级原因（CPU-only、NVIDIA 驱动不可用、AMD/Intel、无管理员权限、中文/空格路径、Python 缺失/版本过低）；ComfyUI 端口被占用顺延后持久化回 `workbench.comfyui_port`。桌面端新增跨平台单实例锁（`--smoke-test`/`--version`/`--mcp-stdio`/不同 `--data-dir`/`--no-single-instance` 不受限）与滚动脱敏文件日志 `<data_dir>/logs/app.log`（2 MiB × 3），启动横幅与崩溃链路完整留痕；Web CLI 新增 `--log-level`、`--no-file-log`（或 `LAH_NO_FILE_LOG=1`）。
- **外部 MCP 工具桥接、统一扫描口径与向导 REST API（v0.8.0）**：
  - **外部（上游）MCP 服务器接入**：左栏「智能管控」新增「**外部工具**」页（v0.10.0 增至 20 个），可自动发现本机 `<工具目录>\mcp\blender-mcp`（HTTP 桥 `127.0.0.1:8765/mcp` 优先、自动回退 stdio `python -m blender_mcp`，Blender addon `9876`），也可手动登记 `http`（Streamable HTTP）/ `sse`（旧版 HTTP+SSE）/ `stdio` / `auto` 四种传输的任意 MCP 服务器；探测后每台服务器的工具以 `ext__<服务器>__<工具>` 的形式进入 MCP 服务端与智能管家（系统提示词自动列出），因此可以用本地文本模型说一句话让 Blender 干活（「本地文本模型 → 智能管家 → blender-mcp → Blender」）。支持按服务器启用 / 停用、按工具屏蔽 / 放行、在线测试调用（带参数 JSON 校验与输出面板）；外部工具一律按写操作处理，受 `mcp_write_access` 门控。REST：`/api/external-mcp/*`（含 `/ports`、`/discover`、`/servers`、`/call`）；CLI：`local-ai-hub external-mcp [list|discover|ports|probe|tools|add|remove|enable|disable|block|call]`；MCP 管理工具新增 7 个（内置工具共 **37** 个：21 只读 + 16 写）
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
  - **默认页面与部署确认**：默认进入「均衡策略 + 中等档位」，写盘提示按实际适配动态显示（仅实际触发 SSD 流式时标注「可能写入磁盘」，显存不足但内存可承载时标注「内存卸载 · 不写盘」）；部署前展示预计空间、当前可用空间、预计时间、下载源与备用源，磁盘空间不足时预检直接拦截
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

# 打包单文件 Windows EXE → dist\LocalAIHub.exe（内嵌当前版本号、品牌图标、技能与设计文档）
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
local-ai-hub scan --roots E:\models E:\llm\models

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

# 系统体检（v0.9.0）：硬件/运行时/依赖/端口/配置/日志/失败部署逐项检查 + 修复建议
local-ai-hub diagnose                 # 人类可读 ✓/⚠/✗ + 建议
local-ai-hub diagnose --quick --json --fail-on-warn
local-ai-hub diagnose --data-dir %LOCALAPPDATA%\LocalAIHub\data

# 配置与模型登记备份（v0.9.0）：默认脱敏导出；validate 只校验；import 写入前自动快照
local-ai-hub backup export --output backup.json
local-ai-hub backup validate --input backup.json
local-ai-hub backup import --input backup.json --dry-run
local-ai-hub backup import --input backup.json

# 自定义 OpenAI 兼容模型服务端点（v0.9.0）：登记 / 探测 / 启停 / 预设导入导出
local-ai-hub endpoints list
local-ai-hub endpoints add --name local-llama --url http://127.0.0.1:8081/v1 --protocol openai --model qwen
local-ai-hub endpoints probe --id local-llama
local-ai-hub endpoints export --output endpoints.preset.json
local-ai-hub endpoints import --input endpoints.preset.json --mode merge --dry-run

# AI 漫剧创作（v0.10.0 起）：项目库 / 继续制作 / 失败重跑 / 导出入库，未接入真实服务时输出占位预览
local-ai-hub drama templates --kind genres                 # 查看内置题材/分镜/风格/动作/工作流/音色/项目模板
local-ai-hub drama create --title "霓虹逆袭" --genre urban-reversal --episodes 1
local-ai-hub drama genres                                  # 查看 26 个内置题材 + 自定义题材（--kind builtin|custom）
local-ai-hub drama create                                  # 先建后选：直接建空白项目（未命名漫剧 · 1 集 · 未选题材）
local-ai-hub drama apply-genre <项目id> --genre rebirth-revenge --premise "重回被陷害的那一天"   # 选题材并生成分镜
local-ai-hub drama genre-create --name "赛博修仙" --base-genre xuanhuan-cultivation --tags 修仙,赛博
local-ai-hub drama genre-update <题材id> --name "赛博修仙传"   # 自定义题材可改；内置不可改，可 genre-save-as 另存
local-ai-hub drama genre-delete <题材id>                        # 仅自定义题材可删
local-ai-hub drama list
local-ai-hub drama continue <项目id>                       # 一键推进八阶段（断点续跑，幂等）
local-ai-hub drama rerun-failed <项目id>                   # 只重跑失败镜头
local-ai-hub drama checklist <项目id>                      # 成片清单预览
local-ai-hub drama export <项目id> --output project.json   # 导出项目包
local-ai-hub drama import examples\drama\urban-reversal-quick.project.json
local-ai-hub drama templates-import examples\drama\showcase.template-pack.json
local-ai-hub drama capabilities --json                     # 查看哪些真实服务已接入、哪些仍是占位预览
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
| POST / DELETE | `/api/v1/catalog/sync`、`/api/v1/catalog/remote`、`/api/v1/catalog/test` | 同步新版目录（v0.12.0：可选 body `{force, source: auto\|supabase\|github}` 或 query `force`，按「优先源 + 回退源」拉取 Supabase / GitHub）；`POST /catalog/test` 测试 Supabase 或 GitHub 源连通性（`{"source": "supabase"\|"github"}`，不写入）；`DELETE /catalog/remote` 删除远程快照并恢复内置目录 |
| GET / PUT | `/api/v1/catalog/status`、`/api/v1/settings/supabase`、`/api/v1/settings/online`、`/api/v1/settings/roots` | 同步状态（含 `catalog_source_type / priority / fallback / poll_minutes / github / polling / online_error / last_sync`）、Supabase 配置、在线更新双源与轮询配置（v0.12.0，保存后热重配轮询线程）与模型/工具目录配置（保存 roots 后热重载 `local_overrides.json` 并默认重扫；可传 `rescan:false` 仅保存；扫描占用中返回 409 不写盘，损坏的 `local_overrides.json` 返回 422 并保留原文件） |
| GET / POST | `/api/v1/app-update/status`、`/api/v1/app-update/check`、`/api/v1/app-update/download`、`/api/v1/app-update/install` | 软件本体更新（v0.12.0）：检查 Supabase `app_release` + GitHub Releases、https + SHA-256 校验下载到 `<data_dir>/updates`、确认后安装（`install` 必须 `confirm: true`；远端未提供 SHA-256 时还需 `allow_unverified: true`；错误 422 / 尚无下载 404 风格中文提示） |
| GET | `/api/diagnostics`、`/api/diagnostics/summary` | 系统体检报告（v0.9.0；`?quick=true` 跳过耗时探测、`?refresh=true` 重探硬件） |
| GET / POST | `/api/backup/export`、`/api/backup/validate`、`/api/backup/import?dry_run=`、`/api/backup/info` | 配置/模型登记备份导出（默认脱敏）、校验、安全导入（写入前自动快照，非法返回 400 且不改数据）与备份目录信息 |
| GET / POST / PUT / DELETE | `/api/endpoints`、`/api/endpoints/{id}`、`/api/endpoints/{id}/probe`、`/api/endpoints/{id}/enabled`、`/api/endpoints/preset/{export,validate,import}` | 自定义 OpenAI 兼容模型服务端点 CRUD、健康探测、启停与预设导出/校验/导入（公网需显式 `allow_remote`；任何响应不回显明文 API Key） |
| GET / POST / PATCH / DELETE | `/api/drama/*`（50 个端点：`meta`、`capabilities`、`templates*`、`genres*`、`projects*`（含 `apply-genre`）、`progress`、`checklist`、`logs`、`tasks*`、`continue`、`rerun-failed`、`shots/{shot_id}/run`、`storyboard`、`prompts/regenerate`、`style`、`characters*`、`assets*`、`adapters`） | AI 漫剧创作系统（v0.10.0；v0.11.3 新增题材库 CRUD 与 `apply-genre`）：项目/剧集/场次/镜头/角色/资产 CRUD、模板包与项目包导入导出、八阶段流水线继续/单镜头/失败重跑、进度/清单/日志/任务；业务错误返回中文 `detail` 与 `error{code,message}`（404/400/409） |

> 生命周期 API 还包含部署、发现、工作台、编程接入、MCP、智能助手、环境引导、外部 MCP 与 AI 漫剧等路由（`/api/deploy*`、`/api/discovery*`、`/api/workbench*`、`/api/coding-tools*`、`/api/mcp*`、`/api/assistant*`、`/api/onboarding*`、`/api/external-mcp*`、`/api/drama*`），完整清单见 `/docs` 与 `docs/` 下各专题文档。

**本地服务安全边界**：不启用通配 CORS；自写 ASGI Host 白名单中间件默认仅允许 `127.0.0.1 / localhost / ::1`（用 `urlsplit` 解析 `Host`，正确处理 `[::1]:8765` 等 IPv6 带端口写法；防 DNS rebinding）；绑定非回环 `--host` 时必须配套 `--allow-host`（只接受明确主机名/IP，不支持通配）。**`--allow-host` 不是访问控制**：它只校验请求自带的 `Host` 头，局域网内任意客户端仍可伪造 `Host/Origin`；非回环绑定时建议同时设置 `--token` / `LAH_API_TOKEN`，`LAH_API_TOKEN` / `--token` / 前端 `#token=` 仅接受可见 ASCII 字符（33–126），启动时校验非 ASCII 直接报错而不是放行后 500；启用后 `/api/*`（`/api/health` 除外）需携带 `Authorization: Bearer <token>` 或 `X-API-Token` 请求头（不再接受 cookie，避免扩大 CSRF 攻击面），比较使用 UTF-8 字节级定时安全比较，否则返回 401；`/openapi.json` 会声明这两种 `securitySchemes` 并标注受保护操作，Swagger/ReDoc 可点 Authorize 后 Try it out；控制台可用 `#token=<token>`（URL fragment，不会进入访问日志；访问日志中的 `token=` 查询参数也会被脱敏为 `***`）首次写入 sessionStorage。所有写请求必须携带同源 `Origin/Referer`（netloc 必须与 `Host` 一致且主机名在允许列表），缺失或跨源返回 403；带 `Sec-Fetch-Site: cross-site` 的 `/api/*` 请求（含昂贵 GET，如 `/api/v1/hardware?refresh=true`）直接 403。响应带 `Content-Security-Policy: default-src 'self'` 等安全头，非 `/static/` 响应带 `Cache-Control: no-store`；`POST /local-models/scan` 的自定义 `roots` 必须位于已配置模型根目录之内且不覆盖缓存；`/api/v1/settings/roots` 要求目录真实存在（最多 16 个根），扫描默认最长 20 秒并返回 `timed_out` / `truncated_reason`（`deadline` / `root_limit` / `item_limit`，根目录或条目超限不再误报超时）；`/api/v1/hardware` 与 `/api/v1/dashboard` 不返回主机名。**注意：非回环访问时 GET 仍返回本机模型/工具链绝对路径（可能含用户名），请只在可信局域网内使用并启用 `--token`，不要暴露到公网。** 远程目录对 `deploy` 命令字段（Ollama pull tag、llama.cpp repo/file/args、ComfyUI 下载、Python entry/下载模板）执行白名单校验，远程生效时控制台复制命令弹窗显示来源警告并禁用脚本下载；Supabase URL 强制 `https://` 且默认只允许 `*.supabase.co`（自建需 `LAH_ALLOW_CUSTOM_SUPABASE=1`）；客户端拉取带 `enabled=eq.true`，SQL 脚本显式 `REVOKE` 写权限并 `GRANT SELECT`；配置原子写入，`settings.json` 在 POSIX 权限 `0600`（Windows 不改变 ACL）；损坏配置（含非 UTF-8 字节、顶层非对象或 `supabase` 节点不是对象）按默认值降级并记录 warning，不会阻塞启动。日志级别可用 `LAH_LOG_LEVEL` 调整（默认 INFO），同步状态包含 `last_error`。启动命令中的 `{PYTHON}` 默认使用应用自身的 `sys.executable`，可用 `LAH_PYTHON` 或 `local_overrides.python_exe` 覆盖，环境面板展示同一解释器。`LAH_DISABLE_NETWORK=1` 拒绝所有外呼（CI 默认开启）。

---

## Supabase / GitHub 在线更新模型目录与软件本体

模型有时效性，**目录与代码解耦**：不用发新版应用，只要往 Supabase 推一份更高 `version` 的 JSON 快照，或把新版 `model_catalog.json` 推到 GitHub 仓库 / 发布为 Release 资产 / 放到可访问的 raw 直链即可（v0.12.0 起双源可选、可回退）。

1. 在 Supabase SQL Editor 执行 [`scripts/supabase_schema.sql`](scripts/supabase_schema.sql)：建 `public.model_catalog` 与 `public.app_release` 表，开启 RLS，`anon` 只读 `SELECT`（仅 `enabled = true`），显式 `REVOKE` 写权限后 `GRANT ALL PRIVILEGES … TO service_role`（较新 Supabase 项目发布脚本 UPSERT 必需）。
   - **新版 Supabase API Key**：`sb_public_…`（公开，可放客户端）与 `sb_secret_…`（仅发布机环境变量 `SUPABASE_SECRET_KEY` / `SUPABASE_SERVICE_ROLE_KEY`，不进客户端与 Git）是当前推荐密钥；旧版 JWT `anon` / `service_role` key 仍兼容。`supabase_auth_headers()` 对旧 JWT 同时发送 `apikey` + `Authorization: Bearer`，对新版不透明 key 仅发送 `apikey`（网关只认该头）。
2. 更新 `src/local_ai_hub/data/model_catalog.json`：提高 `version`、更新 `updated_at`，在 `models` 里加新模型（带 `release`、`size_gb`、`source_url`、`tier_tags`、`deploy`）。
3. 发布（需要环境变量 `SUPABASE_URL` 与 `SUPABASE_SECRET_KEY` 或 `SUPABASE_SERVICE_ROLE_KEY`，**secret key 只放发布机，不进客户端**）：

   ```bash
   python scripts/publish_catalog.py --dry-run   # 先看将要上传的版本与摘要
   python scripts/publish_catalog.py            # 真正 upsert 到 model_catalog(id='latest')
   ```

   发布脚本复用同一套严格校验 `validate_catalog(..., trusted_sources=True)`（与客户端同步口径一致，`http://` 或未受信域名来源会在发布前直接退出）；要求 `SUPABASE_URL` 为带主机名的 `https://` 且不含用户名/密码；读取与发布请求均 `follow_redirects=False`，遇到 3xx 重定向直接拒绝；表名做 URL quote；发布前读取远程当前版本，远程版本高于本地时默认拒绝（防手滑回滚），确需覆盖加 `--force`；请求头带 `Prefer: resolution=merge-duplicates,return=representation`。

   **软件本体发布到 Supabase `app_release`**（v0.12.0，可替代 / 补充 GitHub Releases）：

   ```bash
   python scripts/publish_release.py --exe dist\LocalAIHub.exe --version 0.12.8 \
       --notes-file release-notes.md \
       --download-url https://github.com/i-am-cie/local-ai-hub-next/releases/latest
   # --dry-run 预览记录；--exe 自动计算 size_bytes 与 sha256；默认拒绝比远端更低的版本（--force 可覆盖）
   ```

4. 客户端拉取（任选）：
   - 桌面 / 控制台「在线更新」页：Supabase Project URL + **publishable / anon key**；或勾选「启用 GitHub 目录源」填仓库（默认 `i-am-cie/local-ai-hub-next`、分支 `main`、路径 `src/local_ai_hub/data/model_catalog.json`），也可直接填 raw `catalog.json` 直链或 Release 资产名（如 `model_catalog.json`）；设置「优先源（Supabase / GitHub）」「主源失败时回退另一个源」「后台轮询分钟（默认 30，0 关闭）」「启动时自动同步」，点「保存在线更新配置」「测试连接」「立即同步」；「恢复内置目录」可随时退出远程目录；
   - `local-ai-hub sync [--source auto|supabase|github]`、`local-ai-hub catalog status|test|sync`（环境变量 `SUPABASE_URL` / `SUPABASE_ANON_KEY` 或 `LAH_CATALOG_*` / `LAH_GITHUB_*`）；
   - `SUPABASE_AUTO_SYNC=true local-ai-hub serve` 或勾选「应用启动时自动检查更新」（兼容旧 `supabase.auto_sync: true`）。

规则：

- 远程 `version` **高于**本地版本才覆盖；同版本若 `categories + models` 的内容摘要（`content_digest`，忽略 `updated_at / disclaimer`）不同照样刷新（`status: "updated"`、`content_changed: true`），同版本同内容为 `up_to_date`（`sync --force` 可强制覆盖）；旧版本返回 `stale` 并拒绝回滚，继续尝试回退源；逐模型按 id 用新快照的 facts 整体覆盖，新增 / 下架按现有校验规则处理，不保留旧字段。
- 优先源失败（`error / invalid / not_configured / stale`）且开启回退时自动尝试另一源，结果附 `source_type / fallback_used / tried_sources / attempts`；两源都不可用时保留本地 / 内置目录，状态中记录 `online_error`。
- 远程 payload 先通过严格版 `validate_catalog`（`schema_version`、`release: YYYY-MM`、`tier_tags` 白名单、`runtime/deploy` 枚举、`workflow` id、`source_url` 协议、字符串数组元素类型，以及 `tags` / `description` / `badge` / `requires_pagefile_gb` / `changelog` / `deploy` 等可选字段类型；畸形远程快照会被拒绝，不会让搜索接口 500），且表行 `version` 必须等于 payload 内 `version`；响应体以流式读取并在超过 2MB 上限前中止，Supabase 请求拒绝跟随重定向；GitHub 源仅允许 `https://` 与 GitHub 主机白名单（手动跟随 ≤4 次重定向且逐跳复验，自定义镜像需 `LAH_ALLOW_CUSTOM_GITHUB=1`），不合法都会被拒，且不会破坏当前内存目录。
- 拉取成功后原子写入 `~/.local-ai-hub/remote_catalog.json`（临时文件 + `os.replace`，信封含 `source_type / digest / changes / applied_at`），下次启动自动加载更高版本或不同摘要的快照；同步 / 重载后 `_installed_cache`、本机扫描缓存、档位缓存与推荐缓存立即失效。`sync_status` 暴露当前生效来源 `catalog_source`（`builtin` / `remote`）与 `catalog_source_type`（`builtin` / `supabase` / `github`），按 mtime/size 缓存远程文件读取；想退回内置目录可执行 `local-ai-hub catalog reset`、调用 `DELETE /api/v1/catalog/remote` 或点击桌面「恢复内置目录」。
- **软件本体更新**：桌面顶栏在启动后非阻塞检查（受 `online.app_update.auto_check` 控制，失败静默不阻塞启动），发现新版本显示可关闭横幅；「在线更新」页与设置页「关于」可手动「检查软件更新」，同时查询 Supabase `app_release` 与 GitHub Releases（`online.app_update.use_supabase / use_github / repo / table / channel`），展示最新可用版本、来源、更新说明、发布时间、下载大小与 SHA-256 状态；「下载更新」仅允许 `https://`（GitHub 下载域 / `*.supabase.co`，自定义镜像需 `LAH_ALLOW_CUSTOM_UPDATE_HOST=1`），下载到 `<data_dir>/updates`，提供 SHA-256 时强制校验；「安装并重启」必须确认（未提供 SHA-256 需二次确认），Windows 打包版调用 `apply_update.bat` 等待退出后替换（先备份 `.bak`，失败回滚），不会覆盖正在运行的 EXE；非打包版给出手动替换指引。CLI：`local-ai-hub update status|check|download|install --confirm`；REST：`/api/v1/app-update/{status,check,download,install}`；MCP：`check_app_update / download_app_update / install_app_update` 等 7 个新工具（内置工具共 93 个 = 42 只读 + 51 写）。

### 签名静态 `latest.json` 多源更新（可接国内 CDN / 对象存储）

软件更新优先走**静态签名清单**：发布脚本生成 `latest.json` 与 `latest.json.sig`，把两者和 Setup 安装包一起上传到 GitHub Release；也可把同一份 `latest.json` / `latest.json.sig` / Setup 同步到任意 **HTTPS CDN 或对象存储**（阿里云 OSS、腾讯云 COS、七牛、又拍、Cloudflare R2、自有 Nginx 等），无需服务端 API。

`latest.json` 结构（`schema: 1`，以下为**示例**，实际版本/大小/哈希/签名由发布脚本生成）：

```json
{
  "schema": 1,
  "version": "0.25.1",
  "published_at": "2026-12-25T12:00:00Z",
  "min_version": "",
  "notes": "中文更新说明…",
  "release_url": "https://github.com/i-am-cie/local-ai-hub-next/releases/tag/v0.25.1",
  "package": {
    "name": "LocalAIHub-Setup-0.25.1.exe",
    "kind": "setup",
    "size": 43000000,
    "sha256": "<64位十六进制>",
    "signature": "<Ed25519 hex>"
  },
  "download_urls": [
    "https://github.com/i-am-cie/local-ai-hub-next/releases/download/v0.25.1/LocalAIHub-Setup-0.25.1.exe",
    "https://cdn.example.com/lah/LocalAIHub-Setup-0.25.1.exe"
  ]
}
```

- **签名文件**：`latest.json.sig` 是清单原始字节的 Ed25519 签名（`lah-release-sha256-v1:` 域 + SHA-256，与 `.exe.sig` 同一信任根）。客户端**先下载 `.sig` 并验签，再解析 JSON**；签名不匹配、下载失败或格式非法时给出中文提示并拒绝该清单。清单与签名必须**同目录并存**，分别命名为 `latest.json` 与 `latest.json.sig`（客户端会在清单 URL 路径后自动追加 `.sig`，保留查询串）；因此不要用不能拼接路径的图床随机短链作为客户端清单 URL，应使用对象存储/CDN 的固定路径或 GitHub Release 资源 URL（如 `https://github.com/i-am-cie/local-ai-hub-next/releases/download/v0.25.1/latest.json`）。
- **多候选与优先级**：`LAH_APP_UPDATE_MANIFEST_URLS`（逗号/分号/空白分隔，最多 8 个）> `LAH_APP_UPDATE_MANIFEST_URL`（单个）> `settings.json` 的 `online.app_update.manifest_urls`；可用 `LAH_APP_UPDATE_USE_MANIFEST=0` 或 `online.app_update.use_manifest=false` 关闭。客户端按配置顺序尝试候选（例如先华东 CDN、再备用 CDN、再 GitHub Pages/Release 镜像），首个验签成功的候选优先采用并跳过回退；全部失败才回退 Supabase `app_release` / GitHub Releases API；签名或网络失败均保留缓存 TTL 状态。
- **最低版本**：`min_version` 高于当前版本时仍展示更新说明，但标记为仅手动下载（拒绝自动下载，中文提示前往 Release 页面）。
- **接入国内 CDN/对象存储**：发布时把 `dist/release/latest.json`、`latest.json.sig`、`LocalAIHub-Setup-<ver>.exe` 上传到对象存储（建议开启 HTTPS、禁止目录列表、内容类型 `application/json` / `application/octet-stream`）；将 `latest.json` 与 `latest.json.sig` 的公开 HTTPS URL 配到 `LAH_APP_UPDATE_MANIFEST_URLS`（或设置页/`settings.json`）。发布脚本可把镜像下载地址写进清单：`--mirror-url https://cdn.example.com/lah/LocalAIHub-Setup-0.25.1.exe`（可重复；客户端优先使用清单中的 GitHub 官方下载地址，镜像作为后续回退）；发布完成后可加 `--prune-github-releases --repo i-am-cie/local-ai-hub-next` 自动删除除最新外的旧 GitHub Release 及 tag（默认关闭，需显式给出参数；如遇 `gh` 未登录/无权限会 warning 但不影响已完成的本地构建）。镜像只是分发通道，**不能绕过 Ed25519 清单签名与安装包 SHA-256/签名校验**；若怀疑 CDN 被劫持或密钥泄露，轮换发布密钥后旧签名清单将不再受信任。由于当前没有购买/配置 Authenticode 证书，信任根仍是内嵌 Ed25519 公钥 + SHA-256，边界见 [`docs/SECURITY.md`](docs/SECURITY.md)。
- `new_model_recommendations` 只推荐「`release` 在目录 `updated_at` 往前 6 个月内（按日期解析）、未安装、当前硬件能跑」的模型；`badge: new` 只在 release 缺失/非法时兜底，不能把超过窗口的旧 release 标成 NEW；目录 `updated_at` 距当前日期超过 180 天视为过期（`catalog_stats` / 推荐 / 总览带 `age_days / stale / stale_after_days`），并改以当前日期往前 6 个月作为新鲜度截止线；带 `local_match` 的本机专属条目在未命中时不会进入下载推荐；有同品类旧模型已安装时附带 `upgrade_from` 对比，推荐理由中的截止月份为动态生成。
- `local-ai-hub sync` 只有 `updated / up_to_date / stale / not_configured` 返回退出码 0，`error / invalid` 返回 1；`local-ai-hub catalog reset [--json]` 删除远程缓存并恢复内置目录。

详细建表、RLS、排错、双源配置与目录 / 软件发布流程见 [`docs/SUPABASE.md`](docs/SUPABASE.md)。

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
│   ├── native.py / native_core.py  # 原生扩展分发器与纯 Python 回退（_native_core*.pyd 由 scripts/build_native_core.ps1 编译）
│   ├── hardware.py             # GPU/CPU/内存/磁盘与工具链检测
│   ├── scanner.py              # 只读本机扫描 + local_match 匹配
│   ├── service.py              # 聚合服务与推荐逻辑
│   ├── supabase_sync.py        # PostgREST 只读同步、版本防回滚、content_digest、新旧 Supabase key 认证头
│   ├── online_update.py        # 双源目录在线更新（Supabase + GitHub 仓库/raw/Release 资产）、优先/回退、轮询去抖（v0.12.0）
│   ├── app_update.py           # 软件本体更新：签名 latest.json + Supabase + GitHub 检查、.part 断点续传、Ed25519/SHA-256 校验、健康检查与自动回滚（v0.13.2）
│   ├── tiers.py                # 四档位预算、fit 评估与启动命令
│   ├── cli.py / __main__.py    # 命令行入口
│   ├── ecosystem_cli.py        # `endpoints` 子命令（自定义模型服务端点，v0.9.0）
│   ├── compat_notes.py         # 跨平台/硬件/Python 兼容结论纯逻辑（v0.9.0）
│   ├── instance.py             # 桌面单实例锁（v0.9.0）
│   ├── observability.py        # 滚动脱敏文件日志与启动横幅（v0.9.0）
│   ├── drama_cli.py            # `drama` 子命令（AI 漫剧项目/模板包/流水线，v0.10.0）
│   ├── drama/                  # AI 漫剧创作系统：models/store/templates/prompts/providers/adapters/pipeline/service + data/*.json 内置模板（v0.10.0）
│   ├── desktop_app.py / desktop/  # PySide6 原生桌面端（20 个页面）
│   └── lifecycle/              # 生命周期子系统（诊断/备份/端点/漫剧路由与 MCP 工具/部署/工作台/引导/MCP/工具层…）
├── tests/                      # 单元测试、集成测试（pytest）
├── docs/                       # 架构 / 开发 / 使用 / 安全说明 / 调研报告 / 截图
├── examples/                   # 可直接运行的示例
├── native/                    # 自研 C++17 原生扩展源码（lah_native.cpp，无第三方依赖）
├── scripts/                    # 建表 SQL、目录 / 软件发布（publish_catalog.py / publish_release.py）、开发与打包脚本
├── .github/                    # Issue / PR 模板、CI 与 Release 工作流
├── README.md / CHANGELOG.md / CONTRIBUTING.md / SECURITY.md
├── LICENSE                     # GNU AGPL v3.0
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

架构分层、数据流、扩展新模型/新档位的步骤见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) 与 [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md)，完整使用说明见 [`docs/USAGE.md`](docs/USAGE.md)；安全模型、完整性校验、发布签名与授权边界见 [`docs/SECURITY.md`](docs/SECURITY.md)。v0.9.0 专题文档：[`docs/compatibility.md`](docs/compatibility.md)（兼容矩阵与降级）、[`docs/diagnostics-and-backup.md`](docs/diagnostics-and-backup.md)（系统体检与备份恢复）、[`docs/endpoints.md`](docs/endpoints.md)（自定义端点与四入口）、[`docs/reliability.md`](docs/reliability.md)（单实例、日志与启动排障）。

---

## 调研与设计依据

本项目在动手前完成了竞品与模型情报调研（独立调研子智能体产出，含 78 个来源 URL）：

- **AMM（AI Model Manager，`blaesus/amm`）**：早期极轻量 CLI 原型，`amm.json` 清单 + `init/probe/install` 的「声明式清单」思路被吸收；其缺少哈希校验、硬件适配、插件生态的短板被补上。
- **Open WebUI**：SvelteKit 5 + FastAPI + SQLAlchemy 2、按域拆 routers、Pipe/Filter/Action/Tool + Valves 插件机制；本项目取「前后端分离 + FastAPI + 深色 UI + 插件插槽预留」，但不承担完整聊天/RAG 平台的重范围。
- **设计落点**：manifest 化目录、provider/runtime 字段、OpenAI-compatible 端点（本机 llama-server `:8081/v1`）、只读同步与防回滚、版本化推荐。

完整报告：[`docs/research-amm-openwebui.md`](docs/research-amm-openwebui.md)。

---

## 用户反馈入口

- **应用内「问题与建议」（v0.24.1 起为左侧栏一级入口）**：专业模式与简单模式左侧栏都在「设置 / 系统设置」上方直接提供「问题与建议」独立入口，点击一次直达（不出现二级 subnav；设置页内原有快捷按钮保留），匿名即可提交，提交前可预览全部将发送的内容；真实附件选择 / 移除（最多 3 个、单个 ≤10MB、后缀白名单、同名去重），文本日志自动脱敏、图片尝试剥离 EXIF/GPS 并逐项提示隐私处理状态；后端可选本机数据库（默认，离线可用）、自建反馈服务或 Supabase 云端；专业模式页尾另有只读「反馈洞察」面板（本机数据、不修改工单、不暴露管理员令牌）。分拣、价值报告与维护者命令见 [`docs/FEEDBACK.md`](docs/FEEDBACK.md)。
- **GitHub Issues**：仍可使用 [GitHub Issues](https://github.com/i-am-cie/local-ai-hub-next/issues/new/choose)（已配置 Bug Report / Feature Request 模板）。
- **发 PR 前**：请阅读 [`CONTRIBUTING.md`](CONTRIBUTING.md) 与 [`.github/PULL_REQUEST_TEMPLATE.md`](.github/PULL_REQUEST_TEMPLATE.md)，并确保本地验证命令与 CI 完全一致：`ruff check .`、`ruff format --check .`、`mypy`、`node --check src/local_ai_hub/static/app.js` 与 `pytest -q`（CI 还会跑覆盖率门禁与 Windows 冒烟 job，后者同样运行 `mypy`）。
- **不想用 GitHub**：可把 `local-ai-hub feedback submit --title … --description …` 提交到本机反馈库，或把 `local-ai-hub export --scan --output plan.json` 的默认脱敏输出（主机名置空、绝对路径仅保留 basename，不含 key）连同问题描述提交，见 [`docs/FEEDBACK.md`](docs/FEEDBACK.md)。

---

## License

[GNU AGPL v3.0](LICENSE) © 2026 Local AI Hub Contributors

自 v0.27.1 起本项目改用 **AGPL-3.0-only**；更早版本仍按其发布时的 MIT 许可证授权，旧授权不会失效。若你修改本项目并通过网络向用户提供服务，按 AGPLv3 要求需要向这些用户提供对应修改版源码（含修改说明）。完整源码与发布签名/校验流程保持不变。

第三方 Python / 桌面端 / 前端资产的版权与许可证清单见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)；各上游项目的许可证全文以其上游仓库为准。

模型权重不随本项目分发；每个模型的许可证（Apache-2.0、MIT、Gemma Terms、CreativeML OpenRAIL++-M、MiniMax H3 Community License 等）以各自模型卡为准，使用前请自行核对，尤其是地区限制与商业使用条款。
