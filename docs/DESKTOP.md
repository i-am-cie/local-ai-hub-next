# 原生桌面版（Windows EXE）

Local AI Hub 的主界面是 **PySide6 原生桌面应用**，不是 WebUI：界面由 Qt 控件直接绘制，进程内直连 `AppContainer` 服务层（不经浏览器、不依赖 FastAPI / Uvicorn / `web/`），并由 PyInstaller 打包为 onedir（`LocalAIHub.exe` + `_internal` 共享运行时），由 Inno Setup 安装到本机（v0.13.0 起）。

**v0.20.2 单实例误唤醒修复**：修复 Local AI Hub 隐藏到托盘后再次点击快捷方式时把标题以「Local AI Hub ...」开头的豆包对话窗口当成主窗口唤醒的问题。根因是失败的竞争实例误删 `instance.json` 导致 owner PID 丢失，唤醒函数退化为仅按标题前缀匹配且跳过不可见窗口；现改为失败实例不删元数据、唤醒只接受 owner PID 或 `LocalAIHub.exe` 进程、隐藏托盘窗口可恢复，并记录启动审计日志。快捷方式/App Paths/Run/计划任务与安装器核对无拉起豆包的配置，新增 3 项回归测试；版本 0.20.2。

**v0.20.1 界面走查整改**：修复社区新闻卡片因淡入上滑动效持久覆盖布局位置产生的约 800px 空白（布局管理控件只淡入不位移，20 张卡片紧凑连续，1280×720/1440×900/1920×1080 浅深色验证）；顶栏只显示「模型目录 v11」并隐藏重复来源 badge / 模式徽标；社区/设置/漫剧/扫描/向导/模型库/在线更新全面去「只读聚合、本地缓存、端点、适配器、模板包、订阅源」等术语；修复简单工作台准备卡标题零宽与异常高度、重复介绍卡、专业工作台默认选中超分模型、我的作品重复头部与空态批量删除、简单社区导航误高亮、简单来源 badge 截断等；新增 4 项回归测试与真实窗口走查脚本 `scripts/ui_walk_v0201.py`；版本 0.20.1。

**v0.20.0 审计整改与真实漫剧链路**：`drama/workflow_graph.py` 新增 UI/API 转换、蓝图内联子图展开、模板变量与占位符区分、模型回退与实时 `trial_run`；漫剧准备卡可绑定本机全部已发现工作流（含 `user/default/workflows`、`subgraphs`、`blueprints`、`custom_nodes/*/example_workflows`）并做「校验 / 试运行」dry-run；内置 6 包不再空模板（视频/超分绑定蓝图 + 本机模型回退，配音走 local_tts）；「配音设置」页可启动本机 IndexTTS/CosyVoice 并登记端点；工作流扫描补 `blueprints` 与 `subgraphs`，启动参数可配（默认 `--reserve-vram 0 --use-sage-attention`）；总览「榨干」卡时延独占整行；我的作品删除定稿漫剧需二次确认+后端一次性 `confirm_token`；诊断包脱敏主机名/绝对路径并诚实提示无 Authenticode；社区 AI 配置落规范路径并迁移旧双层目录、新增清 Key 与 URL 安全校验；空会话/重复社区卡/空态/隐私提示/Toast 动效清理；旧静态 Web 页与设计母版去 Neon/旧绿；README/USER_GUIDE 截图同步 v0.20.0；版本 0.20.0。

**v0.19.0 漫剧环境发现与社区 AI 总结**：`workbench.comfyui_status()` 支持非默认端口并行发现、本机监听端口、已有运行实例、`models/` 模型清单与 `custom_nodes/*/example_workflows` 工作流；`drama/providers.py` 能力报告新增已安装 / 运行 / 目录 / 自动启动 / 找到的工作流与模型 / 本机 TTS 项目，并只读探测本机 Ollama / LM Studio / llama.cpp / vLLM，整机检测约 1.7s；简单漫剧页改为「一句总览 + 每项一行状态 + 唯一主按钮（启动并检测 / 去准备）」，技术术语收进「查看详情」；简单模式社区 / 来源 / 空态 / 离线 / 错误文案全面人话化；社区改为紧凑新闻流（标题 / 摘要各最多 2 行、默认 20 条、加载更多、主题感知标题链接、状态卡不再空白）；新增独立「AI 讲讲 / AI 总结」弹窗（本地优先 / 可选外部 OpenAI 兼容 API、流式 / 停止 / 重新生成 / 复制 / 收起、内容哈希缓存、首次外部隐私确认、Key 掩码、专业模式设置与清缓存）；版本 0.19.0。

**v0.18.0 暖色界面重做与默认浅色**：`desktop/theme.py` 全量重写为原创暖色 Qt 设计系统（4/8/12/16/24/32 间距、8–16px 圆角、统一字体层级与 1px 柔和边框），浅色默认暖米白 / 奶油白 / 沙色边框 / 暖炭字 / 陶土强调，深色为暖炭分层 / 暖灰字 / 低饱和暖铜琥珀强调；旧霓虹绿与高饱和语义色全部降饱和并映射（成功改为橄榄绿 / 青灰）；`DEFAULT_THEME` 与 `DEFAULT_UI_THEME` 改为 `light`，`read_persisted_theme` 在首次 `apply_theme` 前解析持久化 `ui.theme`（首次启动直接浅色，已保存 dark 保留）；简单模式 6 项与专业模式 10 组页面 / 弹窗 / 工作台 / 漫剧 / 社区 / 我的作品 / 设置 / 引导 / 托盘统一走公共 token 与 QSS，保留主题切换与 `ui.animations`。

**v0.17.0 专业模式与动效**：用户可见旧模式称谓统一改名「专业模式」（内部键 `complex` 不变）；新增 `desktop/motion.py` 克制动效层（页面导航淡入上滑、社区卡片淡入、弹窗淡入缩放、菜单淡入、按钮按下微反馈、Toast 滑入淡出、部署日志平滑展开收起），工作台流式原地更新 + 光标 `▍` / 呼吸点 / 扫光，`ProgressBar` 流动高光与 `BreathingDot` / `ShimmerLabel`；设置页与简单设置页新增「界面动画」开关（`ui.animations` 默认开启，实时生效并持久化），关闭 / 系统减少动画（`SPI_GETCLIENTAREAANIMATION`，可用 `LAH_REDUCE_MOTION` 覆盖）立即降级为静态，简单模式时长 ×0.65；不保留常驻大面积 `QGraphicsEffect`。

**v0.15.2 图标更新**：应用图标重做为浅色极简「中心节点」（白色→淡蓝圆角底 + 柔和蓝 / 青 / 淡紫圆点，无深色块与霓虹色）；`assets/app.png`（512px）与 9 帧 `assets/app.ico` 全链路替换 EXE / 安装器 / 快捷方式 / 窗口 / 任务栏 / 托盘 / 侧栏 `BrandMark`（`theme.py` 新增两主题一致的 `brand_*` 令牌）与 README / `docs/design` 预览。

**v0.15.1 桌面修复**：简单工作台不再按 `supported` 过滤 `workbench.list_models()`，本机已安装但未就绪的模型也会显示并把「需先准备」与下一步告诉用户；「更换」弹窗列出全部已安装模型（当前任务在前、其他模型在后）均可切换并持久化；简单首页区分「已安装待准备」与「未安装」，模型下载页新增已安装模型汇总卡；专业模式工作台 / 模型中心 / 模型库 / 下载 / 完整性校验不改。

**v0.15.0 桌面新增**：`WorksPage`（我的作品：对话 / 图片 / 文件 / 漫剧统一列表，删除二次确认）与 `AccessOverviewPage`（接入总览，专业模式「智能管控」首位）；简单模式 6 项导航、专业模式 9 组；简单模式首启零决策向导；工作台流式输出 + 停止生成 + 会话列表 + 当前模型可见可换；诊断页存储占用卡、诊断包 zip 导出与数据目录迁移；崩溃一次性提示与首次简→复切换确认；开机自启写入 HKCU Run 并以 `--minimized` 启动（卸载清理）。

## 1. 运行方式

### 安装版（v0.21.0 推荐）

```powershell
.\dist\LocalAIHub-Setup-0.21.0.exe /VERYSILENT /DIR="E:\Apps\Local AI Hub" /DATADIR="%LOCALAPPDATA%\LocalAIHub\data"
& "$env:LOCALAPPDATA\Programs\Local AI Hub\LocalAIHub.exe"
```

静默参数：`/DIR=` 安装目录、`/DATADIR=` 数据目录（支持 `/DATADIR=` 或 `--DATADIR=`）、`/ALLUSERS` 所有用户安装（`Program Files`，其余默认用户级免管理员）、`/LOG=` 安装日志；卸载 `unins000.exe /VERYSILENT` 默认保留数据，`/DELETEDATA=1` 同时删除数据目录。安装器登记开始菜单/桌面快捷方式（可勾选）、添加删除程序卸载项、App Paths 与 `Software\LocalAIHub\DataDir`，并在安装完成后校验关键文件并执行 `--security-status`。

### 开发产物（onedir）

```powershell
.\dist\LocalAIHub\LocalAIHub.exe                 # 启动 GUI
.\dist\LocalAIHub\LocalAIHub.exe --version       # 打印版本后退出
.\dist\LocalAIHub\LocalAIHub.exe --mcp-stdio     # 无窗口 MCP stdio 服务
.\dist\LocalAIHub\LocalAIHub.exe --data-dir %LOCALAPPDATA%\LocalAIHub\data
```

| 参数 | 说明 |
| --- | --- |
| `--version` | 打印版本后退出 |
| `--minimized` | 启动后直接最小化到系统托盘（开机自启使用，v0.15.0） |
| `--data-dir <dir>` | 覆盖数据目录；优先级高于 `LAH_DATA_DIR` 与安装器 DataDir |
| `--mcp-stdio` | 不创建任何窗口，按行读取 stdin / 写出 stdout 的 JSON-RPC 2.0 MCP 服务 |
| `--smoke-test` | 离屏依次打开全部页面后退出（打包冒烟测试） |
| `--health-check` | v0.13.2 新增：无界面安装后健康检查（数据目录可写 / PySide6 与关键模块导入 / 完整性 / 授权），成功退出码 0，失败 4；结果写 `<data_dir>\updates\health_check.json` |
| `--security-status` | 输出启动安全自检 JSON（完整性/反调试/离线授权），异常退出码 2 |

### 从源码运行

```powershell
.\.venv\Scripts\python -m pip install -r requirements-desktop.txt
.\.venv\Scripts\python desktop_app.py
.\.venv\Scripts\python desktop_app.py --data-dir %LOCALAPPDATA%\LocalAIHub\data
```

### 重新打包

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1    # onedir + 两遍完整性清单
powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1  # Inno Setup 安装包
```

产物为 `dist\LocalAIHub\LocalAIHub.exe` + `_internal`（onedir，约 123 MB，冷启动更快且不解压到 `%TEMP%`）；不再生成单文件 onefile 作为主发行。spec 打包 `app/data`、`skills`、`assets`，**不打包 `web/`**。安装包输出 `dist\LocalAIHub-Setup-<ver>.exe`（约 41 MB）。

### 安装后健康检查与自动回滚（v0.13.2）

「安装并重启」生成的 `apply_update.bat` 在隐藏窗口中按以下流程执行：等待 `LocalAIHub.exe` 退出 → `robocopy` 备份当前安装目录到 `<data_dir>\updates\rollback\previous`（隐藏，`/XD` 排除数据、cache、logs、updates）并写 `pending.txt` → `/VERYSILENT` 覆盖安装（保留 `/DATADIR`，安装日志 `updates\installer.log`）→ 隐藏运行 `LocalAIHub.exe --health-check --data-dir <data_dir>`（PowerShell `Start-Process -WindowStyle Hidden` + `WaitForExit(45000)` + 超时 `Kill` 返回 124）→ 退出码 0：删除 `pending.txt`/备份、隐藏属性、`start "" /B` 正常启动新版；Setup 失败、健康检查非 0 或超时：`robocopy` 从备份恢复安装目录旧文件、清理标记并重启旧版。全过程日志写 `<data_dir>\updates\apply_update.log`，用户数据目录不参与备份/回滚，保持原样；单实例锁只在 GUI 正常启动时获取，健康检查不占用单实例。若更新被取消或断电，下次查询更新状态/打开「在线更新」页会出现中文恢复提示（`recovery_notice`，含备份路径与重新运行安装包/手动恢复建议）。

## 2. 数据目录

| 运行形态 | 默认数据目录 |
| --- | --- |
| 安装版（frozen） | 注册表 `HKCU\Software\LocalAIHub\DataDir`（所有用户安装为 `HKLM`）→ 回退 `%LOCALAPPDATA%\LocalAIHub\data` |
| 从 onedir 直接运行（未安装） | `%LOCALAPPDATA%\LocalAIHub\data` |
| 源码运行 `desktop_app.py` | `~/.local-ai-hub`（忽略安装器注册表） |

优先级：`--data-dir` > `LAH_DATA_DIR` > 安装器注册表 DataDir（仅 frozen）> 默认目录；桌面版与 `--mcp-stdio` 需指向同一目录才能共享部署记录与设置。若用户在安装器里改到新数据目录，首次启动会把旧 `%LOCALAPPDATA%\LocalAIHub\data` 中的设置、生命周期数据与漫剧项目复制到新目录（不删旧数据、不覆盖已有文件，`.legacy-migration.json` 幂等）。诊断页「迁移数据目录…」在安装版（打包运行）中还会把 `HKCU\Software\LocalAIHub\DataDir` 指向新目录，重启后自动生效（旧目录保留不删；`LAH_DATA_DIR` 环境变量优先于注册表）。崩溃日志写入 `<data_dir>\logs\desktop-crash.log`（正常退出不会生成）。

## 3. 桌面架构

```text
desktop_app.py                   # 入口：参数解析、QApplication、崩溃日志、--mcp-stdio
desktop/
├─ main_window.py                # 主窗口：侧栏导航（底部 Star 入口 + 轻量版本号）、顶栏（模式分段 / 目录胶囊 / 主题切换）、QStackedWidget 懒加载、toast、确认框
├─ links.py                      # 外部项目链接：GITHUB_REPO_URL 唯一 HTTPS 仓库常量 + open_github_repo()（QDesktopServices.openUrl）
├─ theme.py                      # 主题系统：DARK（默认，原 Dark OLED 视觉保持）/ LIGHT 双令牌表 + Template QSS + 运行时 apply_theme() 切换
├─ widgets.py                    # Card / Badge / ToggleSwitch / label() / 状态映射
├─ workers.py                    # QThread 后台任务封装（硬件检测、API/服务调用）
├─ mcp_http.py                   # 本地 MCP HTTP 服务（127.0.0.1 loopback，供外部客户端 POST /api/mcp）
├─ dialogs.py                    # ModelDetailDialog、DeploymentDetailDialog（7 阶段流水线 + 实时日志）
└─ pages/                        # dashboard / catalog / recommendations / deploy / models /
                                 # workbench / assistant / skills / mcp / onboarding / external_mcp / drama / settings
assets/app.ico                   # 应用图标（浅色极简中心节点，QPainter 生成，9 帧多尺寸 ICO）
assets/app.png                   # 应用图标 512px PNG（同源）
LocalAIHub.spec                  # PyInstaller 配置
build_exe.ps1                    # 一键打包脚本
requirements-desktop.txt         # -r requirements.txt + PySide6-Essentials + pyinstaller
```

- **服务直连**：每个页面持有 `AppContainer`，在 `QThread` 中调用 `HardwareDetector`、`ModelCatalog`、`Recommender`、`DeploymentEngine`、`DiscoveryService`、`WorkbenchService`、`AssistantService`、`SkillRegistryService`、`SettingsService` 与 `McpServer`，不经过 HTTP 层。
- **二十个页面**：总览、环境引导、AI 漫剧、四档位方案、性能中心、模型目录、模型广场、在线更新、部署中心、模型库、本机扫描、工作台、编程接入、智能管家、外部工具、MCP 集成、技能管理、设置、模式与开关、系统体检（系统体检为 v0.9.0，AI 漫剧为 v0.10.0）；首次进入时按需创建并缓存。左侧栏为 8 个顶级分组、19 个入口（v0.12.8 起不再单独展示「环境引导」分组，页面保留内部路由并由设置页入口进入）。
- **AI 漫剧页（v0.10.0，v0.11.2 / v0.11.3 增强）**：`desktop/pages/drama.py`（`DramaPage(container, ctx)`，左栏顶级分组「AI 漫剧」，场记板图标 `film`）对接 `AppContainer.drama`（`DramaService`）：能力徽标与占位预览提示条、项目库卡片（进度/当前阶段/占位/失败/待拍板/待选题材徽标；题材显示中文 `genre_name` 或「尚未选题材」，内置/自定义来源徽标）、新建（v0.11.3：主按钮「**新建项目**」一键创建空白项目「未命名漫剧」+ 1 个空白剧集并进入详情，不要求先选题材 / 模板 / 梗概；次要入口「**从模板新建**」沿用 `NewProjectDialog`，无必填集数字段）与导入项目、项目概览（集数徽标、备注、可编辑提示；无题材时显著提示「尚未选择题材，可在这里选题材并生成分镜」）与「编辑信息（`EditProjectDialog`：标题/题材/梗概/备注；无题材项目的题材可为空）/ 继续制作 / 重跑失败镜头 / 成片清单预览 / 导出项目 / 重新生成提示词 / 重新生成分镜」、「**项目设定 / 题材与分镜**」区（v0.11.3：题材下拉框含内置 / 自定义徽标与占位项、风格包、梗概、生成方式 replace 覆盖重生成 / fill 仅补全空剧集、「应用题材并生成分镜」——已有分镜且覆盖先 `confirm` 确认，切换题材不丢标题 / 备注 / 已有梗概 / 已有角色资产 id 与定稿；「＋ 自定义题材」「编辑 / 另存为自定义」「删除自定义题材」走 `GenreDialog`（新建 / 编辑 / 另存为；可选基础题材模板或从零通用骨架），内置不可改删、另存为自定义，删除需确认）、8 阶段进度、剧集→场次→镜头分镜看板（剧集下拉框始终显示并保留当前集选择，旁设「＋ 新增一集 / 编辑本集 / 删除本集」，`EpisodeDialog` 可选复用题材模板 / 复用上一集分镜副本 / 空剧集；删除需确认、单集时提示至少保留 1 集；景别/角度/运镜/时长/角色/对白/心声/5 个镜头级阶段徽章、单镜头「重跑本镜头」、>40 镜头折叠并按集切换）、角色与资产面板（待拍板角色「拍板定稿」）、任务与日志、模板库（内置 26 题材 / 自定义题材计数与列表、`＋ 自定义题材` 新建/编辑/删除，模板包导入/导出涵盖自定义题材）；所有服务调用走 `run_task` 后台线程并以 token 防过期回调；可编程入口 `quick_create_blank_project / create_project_from_values / select_project / edit_project_info / apply_selected_genre / apply_genre / open_create_genre / open_edit_genre / open_edit_genre_by_id / save_custom_genre / save_genre_as_custom / delete_selected_genre / delete_custom_genre / add_episode / edit_current_episode / rename_episode / delete_current_episode / continue_project / rerun_failed / run_shot / approve_character / export_project / import_project / show_checklist / export_templates / import_templates`。详见 `docs/DRAMA.md`。
- **系统体检与备份恢复页（v0.9.0）**：`desktop/pages/diagnostics.py`（左栏「系统设置」组）对接 `DiagnosticsService` 与 `BackupService`：总体状态横幅（正常/需注意/阻塞 + 计数）、按类别分组的 8 类检查卡片（状态徽标、摘要、详情、可执行中文修复建议）、后台 worker「重新体检」、复制/导出 JSON 报告、打开日志目录；备份卡片支持导出脱敏备份、预览（dry-run）后确认导入恢复，非法备份中文报错且不改动现有数据。可直调方法：`refresh_report(quick=False)`、`export_bundle_to(path, redact=True)`、`preview_import_json(data)`、`apply_import_json(data, dry_run=False)`。
- **设置页外部模型服务卡片（v0.9.0）**：`desktop/pages/settings.py` 新增「外部模型服务（OpenAI 兼容端点）」，对接 `EndpointService`：端点列表（状态徽标/URL/协议/默认模型/上次探测摘要）、行内探测/启停/删除、添加表单（名称、Base URL、协议 `openai`/`ollama`、API Key 密码框、默认模型、允许公网勾选、超时）、预设导出/导入（核心方法 `export_endpoints_to` / `preview_import_endpoints` / `apply_import_endpoints` 可离屏测试）。
- **兼容性与运行时（v0.9.0）**：「模式与开关」页新增「运行时与硬件兼容」卡片（探测到的 Python 候选及来源、自动探测/手选/浏览/保存、缺失・低版本・中文空格路径提示、受限 Python 模型汇总），保存写入 `runtime.python_exe` 并自动清理双探测缓存；总览页展示硬件兼容徽标与 `why` 说明；环境引导欢迎/体检/检测视图复用 `compat_notes.summarize_compatibility` 同一套结论。
- **单实例与日志（v0.9.0）**：普通 GUI 启动持有 `<data_dir>/local_ai_hub.instance.lock`（`--smoke-test`/`--version`/`--mcp-stdio`/`--skill-search-run`/不同 `--data-dir`/`--no-single-instance` 不加锁），重复启动记日志、友好提示并返回 0；滚动文件日志写入 `<data_dir>/logs/app.log`（2 MiB × 3、UTF-8、凭据打码），启动横幅记录版本/平台/是否冻结/数据目录，原有 `desktop-crash.log` / `startup-error.txt` / `launcher-error.txt` 与失败弹窗链路保持不变。详见 `docs/reliability.md`。
- **首启新手引导（v0.7.0；Onboarding 2.0，v0.11.0；v0.12.8 入口收敛）**：全新数据目录首次进入软件自动展示一次「环境引导」页（`desktop/pages/onboarding.py`，6 步：硬件体检 → 本机检测 → 用途与档位 → 推荐清单 → 一键安装 → 开始使用），检测本机旧模型 / 配套组件 / 工具链并解释用途。首次展示/跳过/完成状态持久化在 `lifecycle/settings.json` 的 `onboarding.first_run_done` 与 `onboarding.json`；旧版已有 settings 的用户迁移为已完成首次引导，不重复弹出。之后通过「设置」页「新手引导」卡片的「重新打开新手引导」按钮进入原内部路由 `onboarding`（侧栏无独立入口）。
  - **用途多选（7 项）**：`drama` AI 漫剧全套、`text_code` 文本对话与编程、`image` 图像生成与编辑、`video` 视频生成、`audio` 配音与字幕、`3d` 3D 生成、`light` 轻量体验（低配友好）；组件按用途合并去重、必选项合并。
  - **档位单选（5 档）**：`reuse` 仅复用本机已有（不下载）、`light` 轻量省资源（≤ 8 GB）、`balanced` 均衡推荐（默认）、`high` 高性能、`max` 极致榨干；按本机显存 / 内存给出推荐档位与含数值的理由，可「跟随推荐（自动）」。
  - **用途卡真实检测态（v0.11.1）**：步骤顶部「本机检测」图例卡显示「模型类 X 类已就绪（N 项 · 体积）· 工具 a/b 就绪」、未安装工具及「不会影响已有模型的复用」说明、`✓ 将复用本机已有 N 项，无需下载` / `↓ 待一键部署 M 项` 聚合提示、图例行与「重新检测本机」按钮（`_recheck_machine` 刷新后 toast 汇总）。用途卡内组件徽标由 `_component_badge` 按服务端 `purposes()` 返回的真实检测态渲染：`✓ 标题 · 本机已就绪（复用本机）` / `✓ 标题 · 本机已安装（复用本机）` / `↓ 标题 · 待一键部署` / `! 标题 · 未安装（可选）` / `! 标题 · 需手动安装` / `! 标题 · 暂无可用方案` / `? 标题 · 待检测`；工具徽标由 `_tool_badge` 渲染：`✓ comfyui 已检测`（tooltip 含名称 / 版本 / 路径）、`! ollama 未安装`（tooltip 含安装命令 / 官网）、`! xxx 有告警`、`? xxx 未检测`。不再用 `○` 表示「未检测 / 可选」。旧 payload 缺检测态时 `_component_state` 会按 `_detected` 实时推断兜底。
  - **推荐清单**：模型（标题 / 选中模型 / 体积 / fit / 兼容徽标 `supported`·`degraded`·`unsupported`·`local` / 理由警告 / 替代方案，可调整或跳过）、工具（路径版本或缺失项 + 安装命令 / 官网 / 需管理员）、依赖（运行时 / Python 约束 / 驱动）、复用项、跳过项；支持保存计划、导出 / 导入 / 恢复。
  - **一键安装**：前置工具检查 → 模型 / 组件部署 → 后置验证；实时状态 / 阶段名 / 日志 / 失败原因与修复建议，单项重试、暂停、取消；手动工具走「检测 + 安装指引 + 重新检测」闭环。
  - **开始使用**：按用途直达 AI 漫剧 / 工作台 / 模型库 / 编程接入 / MCP / 外部工具 / 智能管家，刷新模型登记；未全部就绪可强制完成（跳过未完成项）。
  - **可选 GitHub Star 引导（v0.24.2）**：专业模式第 6 步完成页与简单模式完成页（「都准备好啦」，所有部署成功且无失败项后进入并已记录 `complete`，再点「开始使用」进工作台）均显示 `_star_card()`：说明文字 + 「去项目点个 Star」按钮（`onboardingStarBtn`，`star` 图标）。明确标注可跳过；点击只调用 `open_github_repo()` 打开开源源码仓库 `https://github.com/i-am-cie/local-ai-hub-next`，不触发 `complete()` / `skip()`、不写任何引导状态，不点也不影响完成或跳过引导。
  - **断点恢复**：状态存于 `<lifecycle>\onboarding.json`；`status=="in_progress"` 时从设置页重新打开引导会恢复上次步骤与已保存的用途 / 档位 / 计划 / 部署状态。`LAH_SKIP_ONBOARDING=1` 可跳过首次自动展示；服务层为 `AppContainer.onboarding`，并已通过 MCP（`get_onboarding_state` / `get_environment_report` / `list_onboarding_routes` / `deploy_onboarding_route` / `set_onboarding_preferences` / `get_onboarding_plan` / `verify_onboarding` / `recheck_onboarding_tools` / `complete_onboarding`）与 CLI（`local-ai-hub onboard`）暴露。
- **启动自动发现**：启动后后台扫描本机真实模型目录并刷新模型库、总览与档位方案；`编程接入`页可把本机文本模型一键接入 DSH / Claude Code / Codex / OpenClaw / OpenCode（单个或“一键接入全部已装工具”），写入前自动备份原配置并生成启动脚本。
- **总览实时遥测**：页面可见时每 2 秒在后台调用 `HubService.live_hardware()`，原地更新「显存」「内存」环形仪表并显示「实时监测 · HH:MM:SS 更新」；离开页面停止 QTimer，轮询带令牌防过期回调；手动刷新 / 进入模型广场时强制重探硬件快照。
- **双模式（v0.12.1 移至顶栏）**：顶栏 `mode_label` 徽标 + `mode_btn_simple` / `mode_btn_complex` 分段胶囊按钮（tooltip 说明当前模式，原侧栏快捷切换与设置页模式卡片保留、逻辑同一套 `_quick_mode` 持久化）；简单模式强制锁定 4 个高级开关并即时通知各页面（`mode_badge` 为 `mode_label` 别名）。
- **侧栏精简与顶栏目录徽标（v0.12.1；v0.24.2 GitHub Star 入口）**：左下角移除「当前模式」「模型目录」两块卡片与长版本说明，底部保留居中轻量版本号 `sidebar_version_label`（`QLabel#sidebarVersion`）与其正上方的「去 GitHub 点个 Star」按钮 `sidebar_star_btn`（`QPushButton#sidebarStar`，`star` 线条图标，简单/专业模式共用一个底部区域）。点击仅通过 `desktop/links.py::open_github_repo()` 调用 `QDesktopServices.openUrl(QUrl("https://github.com/i-am-cie/local-ai-hub-next"))` 交给系统默认浏览器——不内嵌网页/登录、不自动跳转、不阻塞，打开失败仅 toast 提示手动访问；模式切换重建侧栏时同步重建该入口并保持同一行为。模型目录版本 / 来源 / 更新时间并入顶栏胶囊 `catalog_chip`（`catalog_version_label` + `catalog_source_badge` 显示「内置目录 / Supabase 快照 / GitHub 快照 / 远程快照」，悬停 tooltip 给出「模型目录 vX · 来源」「更新于 …」与「完整…见「在线更新」页」；`catalog_updated_label` 为隐藏辅助标签仅供 tooltip 文本）。原在线更新页面的全部信息与入口不变。
- **深色 / 浅色双主题（v0.12.1，`desktop/theme.py`）**：
  - **令牌**：`DARK`（默认，黑底白字 / 柠檬绿强调，所有原有色值逐字保持）与 `LIGHT`（底 `#f3f6fa`、侧栏 `#eef2f7`、卡片 `#ffffff`、正文 `#15202e`、次要 `#55647a`、边框 `#d5dde8`、强调 `#4d7c0f`、青 `#0b6f82`、蓝 `#1d6fd6`、琥珀 `#a35a00`、玫红 `#c62a4f`、紫 `#6b46c1`、绿 `#157f4b`、红 `#c62a3d`——徽标 / Toast / 危险 / 成功 / 警告 / 禁用态 / 表单 / 下拉 / 复选框 / 进度条 / 滚动条 / 表格 / 列表 / 菜单 / 工具提示 / 分隔条均通过浅底深字 WCAG AA 对比度测试）两套约 140 个语义令牌；`QSS = build_qss(DARK)` 兼容旧引用，`COLORS` 为可被 `apply_theme(app, theme)` 原地更新的 live dict，公共 API 另有 `DARK / LIGHT / THEMES / VALID_THEMES / DEFAULT_THEME / QSS_TEMPLATE / build_qss / palette_for / normalize_theme / current_theme / tier_color / accent_for / repolish / refresh_widget_tree`。
  - **即时切换**：顶栏右上角 `theme_btn`（深色时显示「浅色模式」+ `sun` 图标，浅色时显示「深色模式」+ `moon` 图标，`objectName="themeToggle"`）；`MainWindow.toggle_theme()` / `set_theme(theme, persist=True)` → `apply_theme(app, ...)`（Fusion 风格 + `QPalette` + `QApplication.setStyleSheet` 全窗口重刷）→ 同步按钮文字/图标 → `_refresh_theme_dependents()`（各已加载页面 `on_theme_changed()` 重建内联着色项：引导页步骤条/资产行/日志、档位页、总览档位卡；`refresh_button_icons` 重绘按钮图标；每个控件 `refresh_theme()` 刷新自绘 `RingMeter / ToggleSwitch / StatCard`）→ `_persist_theme()` 写入 `lifecycle.settings.set_theme()`（`<data_dir>/lifecycle/settings.json` 的 `ui.theme`），失败仅 toast 不阻断切换。`MainWindow.__init__` 建 UI 前调用 `_apply_saved_theme()` 恢复上次主题，重启生效；`current_theme()` 返回 `dark|light`。
  - **持久化与校验（`lifecycle/services/settings_service.py`）**：`UI_THEMES = ("dark", "light")`、`DEFAULT_UI_THEME = "dark"`、`DEFAULT_SETTINGS["ui"] = {"theme": "dark"}`；`describe()` 返回 `ui.theme` 与 `themes`；`_validate_patch` 仅接受 `ui.theme ∈ {dark, light}`（拒绝 `"blue"`、`"LIGHT "`、空串、`None`、数字、布尔、列表、对象并抛 `SettingsError("ui.theme must be one of dark, light")`；未知键 `ui.xxx` 抛 `unknown setting: ui.xxx`，`ui` 非对象拒绝）；`set_theme(theme)` 持久化；存储文件里的脏值读回时规范化回 `dark`；REST `GET/PUT /api/settings` 自动携带并校验 `ui`。
  - **设置页「外观主题」卡片**：页面顶部新增（`desktop/pages/settings.py`），`theme_combo` 选项「深色模式（默认）」→`dark`、「浅色模式」→`light`，`theme_state_label` 显示当前生效项；切换调用 `main.set_theme(theme, persist=True)`（或 `lifecycle.settings.set_theme`）并 toast；`apply_theme_choice(theme)`（非法值回退 `dark`）、`_sync_theme_combo()`（`_theme_syncing` 防环）、`on_settings_changed()` / `on_theme_changed()` 与顶栏按钮双向同步。
  - **无硬编码颜色**：`desktop/` 下除 `theme.py` 外不再有 `#hex` / `rgba(...)`（由 `tests/test_theme.py::test_desktop_code_has_no_hardcoded_colors` 扫描保证）；内联控件改为动态属性 + QSS：引导页 `stepChip[state=pending|active|done]` + `stepNum/stepTitle[state]`、`assetRow`、`optRow[selected]`、`logBox`；在线更新页 `keyState[state=saved|none]`；更新横幅 `updateBanner` / `updateBannerLabel`；子导航 `subnavBar`；侧栏 `sidebarBrandTitle` / `sidebarVersion`；顶栏 `topChip`；`widgets.py` 的 `BrandMark`（`brand_tile`）、`RingMeter`（`ring_track` + `accent_for` + `refresh_theme()`）、`ToggleSwitch`（`toggle_*`）、`StatCard`（`accent_for` + `refresh_theme()`）、`make_icon`（`sun` / `moon` 及图标缓存，默认色取运行时 `COLORS["muted_fg"]`）、`refresh_button_icons(root)`、`button_icon_color(btn)`；`tiers.py` / `dashboard.py` 档位霓虹色经 `tier_color()` 在浅色下映射为深色可读等价（`#34d399→#0c7a54`、`#38bdf8→#0b7bb0`、`#f59e0b→#a35a00`、`#f43f5e→#c62a4d`），页码 active tab 文字用 `COLORS["on_tier"]`。
- **一键部署**：模型卡片/详情弹窗/推荐方案均调用 `confirm_deploy(model_id)` → 确认框 → `DeploymentEngine.submit(...)` → 跳转部署中心；部署详情弹窗每 1.2s 轮询阶段与日志。模型广场支持「模型来源」筛选（官方模型 / 社区无审查）与「只看社区口碑精选」筛选，卡片、详情与部署确认框均展示来源及社区无审查风险提示；顶部展示 2026-12 社区调研摘要，详情弹窗展示社区口碑依据。
- **外部工具页（v0.8.0）**：`desktop/pages/external_mcp.py`（位于左栏「智能管控」组）对接 `AppContainer.external_mcp`：顶部徽章显示已登记 / 已启用服务器数、外部工具数与 8765（HTTP 桥）/ 9876（Blender addon）端口监听状态；「自动发现本机」登记 blender-mcp 预设（`http` 桥优先、`auto` 回退 stdio）并立即探测；手动登记表单支持 `http / sse / stdio / auto` 四种传输；每张服务器卡片可探测、停用 / 启用、移除，并逐工具提供「填入测试」与「屏蔽 / 放行」；底部测试调用区校验参数 JSON 为对象后经 `run_task` 调用 `call_tool`，输出 `[成功] 服务器 · 工具 · 传输 · 耗时` + 文本结果（过长自动截断）。
- **在线更新 2.0 页（v0.12.0，`desktop/pages/sync.py`）**：保留原有 Supabase Project URL / Anon Key 配置卡（保存 / 清除 / 立即同步 / 恢复内置目录 / 强制覆盖 / 日志）与全部可编程方法，新增三块区域：
  - **在线更新来源与定时同步**：优先源下拉（`supabase` / `github`）、「主源失败时回退另一个源」勾选、后台轮询分钟（`poll_spin`，0 = 关闭，默认 30，1–1440）、GitHub 目录源（启用、仓库、分支、路径、raw `catalog.json` 直链、Release 资产名）、「保存在线更新配置」（`service.update_online_config(patch)`，保存后服务端热重配轮询线程）、「测试 Supabase 连接」「测试 GitHub 连接」（`service.test_catalog_source(source)`，只拉取校验不写入）与结果摘要；
  - **同步动作**：同步来源下拉（自动按优先源 + 回退 / 仅 Supabase / 仅 GitHub）；`format_result` 额外显示来源类型、内容变化刷新、是否使用回退源、尝试来源、变更摘要与 attempts；状态卡展示当前目录来源与类型（内置 / Supabase / GitHub）、优先源 / 回退、定时轮询运行状态、GitHub 目录源、最近同步时间 / 版本 / 错误、`changes` 变更摘要与 `online_error`；
  - **软件本体更新**：当前版本、最新可用版本、来源徽标（GitHub Releases / Supabase app_release）、发布时间、下载大小、SHA-256 校验状态与更新说明文本区；按钮「检查软件更新」（`check_app_update`）、「下载更新」（`download_app_update`，仅 https + SHA-256 校验，写入 `<data_dir>/updates`）、「安装并重启」（`install_app_update`，必须 `main.confirm` 确认；远端未提供 SHA-256 时二次确认并传 `allow_unverified=True`；不静默覆盖运行中的 EXE）、「打开 Release 页面」「打开保存位置」；可编程入口 `focus_app_update / apply_update_status / check_app_update / download_app_update / refresh_update_status / install_update / open_release_page / open_update_dir / format_update_action / format_install_result`。`load()` 同时读取 `service.app_update_status()`（异常兜底，不影响目录状态）。
- **软件更新横幅与启动检查（v0.12.0，`desktop/main_window.py`）**：顶栏与子导航之间新增可关闭的 `updateBanner`（`update_banner_label` / 「查看更新」`update_banner_btn` → 跳转在线更新页并 `focus_app_update` / 「忽略」`update_banner_close`，默认隐藏）；`start_startup_refresh()` 末尾调用 `maybe_start_startup_update_check()`（受 `online.app_update.auto_check` 控制，`check_for_updates_async()` 在 `run_task` 后台线程执行，任何异常在 worker 内捕获成 report 绝不阻塞或崩溃启动）；`_update_banner_ignored` 记住用户忽略的版本；`closeEvent` 调用 `service.stop_polling()` 停止轮询线程。
- **设置页「关于」更新入口（v0.12.0，`desktop/pages/settings.py`）**：「检查软件更新」按钮（后台 `service.check_app_update()`，同步更新横幅、在线更新页状态与 `update_state_label`）、「前往「在线更新」页」链接按钮与状态标签，失败仅在状态标签 / toast 显示，不影响设置页其它功能。
- **MCP / 智能管家**：与 Web 版共用同一 `McpServer` 与 `ToolRegistry`（93 个内置工具：42 只读 + 51 写，其中 6 个为 v0.9.0 模型端点管理工具、v0.10.0 起新增 AI 漫剧工具、v0.11.3 起共 26 个、v0.12.0 新增 3 只读 + 4 写在线更新 / 软件更新工具；另有每个已启用外部 MCP 服务器动态暴露的 `ext__<服务器>__<工具>` 工具），写操作（含全部外部工具调用、端点写操作、漫剧写操作与在线更新写操作）仍受 `mcp_write_access` 门控；`--mcp-stdio` 复用同一工具层。`lifecycle_bridge.build_lifecycle_container(core_paths, hub=None)` 可注入与桌面共享的 `HubService`，让 MCP 的 `sync_catalog_now / update_online_settings` 等工具读写同一份状态。智能管家系统提示词包含外部工具段与「调用 `ext__blender__*` 前先探测」规则。工作台对话与智能管家同时支持 Ollama `/api/chat` 与 llama-server / LM Studio 等 OpenAI 兼容 `/v1/chat/completions` 端点；本机扫描会把运行中的 llama-server 登记为 `llamacpp` 运行时模型。
- **打包细节**：`desktop.pages.*` 由 `importlib` 动态加载，spec 使用 `collect_submodules("desktop")` 并显式收集 `uvicorn`、`app.api.routes_mcp`、`app.api.deps`、`app.services.mcp`、`app.services.tools` 与三个运行时适配器；窗口式 EXE 在 `--mcp-stdio` 模式下用 ctypes/msvcrt 重建 stdin/stdout 管道。

## 4. 测试

`tests/test_desktop.py` 在 `QT_QPA_PLATFORM=offscreen` 下覆盖：

1. 全页面导航与懒加载（20 页均成功构建）；
2. 设置页简单 / 专业模式切换、高级开关锁定与持久化；
3. 工作台文本对话 / 图像生成 / 高级参数的 fake 服务流程；
4. 智能管家对话的 fake 服务流程；
5. 桌面内置 MCP HTTP loopback（`initialize` / `tools/list` / `tools/call`）；
6. `desktop_app.py --mcp-stdio` 子进程协议往返与内置工具校验；
7. v0.12.0 在线更新 2.0（4 个新用例，全文件 22 项）：`test_sync_page_online_sources_and_app_update`（在线更新页来源 / 回退 / 轮询分钟 / GitHub 源字段保存 → `update_online_config`、Supabase / GitHub 连接测试、指定来源同步、`format_result` 包含 `来源类型 / 使用回退源 / 变更摘要 / attempts`、`apply_status` 回填当前来源类型 / 优先源 / 轮询状态 / GitHub 配置 / `changes` 摘要 / `online_error`，且兼容缺 `github` 字段的旧状态）、`test_sync_page_app_update_actions`（软件本体更新卡片：检查 → 显示最新版本 / 来源 / 发布时间 / 大小 / SHA-256 状态 / 更新说明；下载 → 校验成功标记；安装必须确认、未校验包二次确认并传 `allow_unverified=True`；打开 Release 页面 / 保存位置；失败路径显示可操作错误）、`test_main_window_update_banner_and_startup_check`（启动后非阻塞检查 → 更新横幅显示版本且不阻塞窗口；检查失败静默不弹窗；「查看更新」跳转在线更新页；「忽略」隐藏横幅；同版本不再弹出）、`test_settings_check_update_entry`（设置页关于卡片「检查软件更新」按钮跑后台检查并更新状态标签 / 横幅，可跳转在线更新页）。

另有 `tests/test_theme.py`（v0.12.1，14 项离屏主题用例：令牌键集合一致且 DARK 关键值保持原值、两套主题 QSS 渲染无 `$` 残留且关键规则齐全、WCAG AA 对比度（浅色正文 ≥12:1、次要文字/语义色/按钮/徽标/Toast/危险按钮 ≥4.5~7）、浅色档位映射与 `accent_for`、`desktop/` 无硬编码颜色扫描、`apply_theme` 原地更新 `COLORS`/QSS/QPalette、`RingMeter/StatCard/ToggleSwitch` 主题刷新、侧栏精简（无 `modeCard`/无「当前模式」「模型目录」标签/仅一个版本标签）、模式按钮 + 目录胶囊 + 主题按钮在顶栏且 tooltip 含版本/「更新于」/「在线更新」、顶栏简单/专业切换持久化、顶栏主题按钮即时生效 + 持久化到 `settings.json` + 设置页下拉同步 + 引导页 stepChip 动态属性状态、重启恢复浅色、Dashboard/档位页 `on_theme_changed` 重建、设置页下拉选项与 `apply_theme_choice` 非法值回退、Badge 两主题渲染）与 `tests/lifecycle/test_settings_theme.py`（17 项纯 Python：`ui.theme` 默认 `dark`、`describe()` 含 `ui`/`themes`、`set_theme` 持久化并重载、`update({"ui": ...})` 合并保持、9 种非法值拒绝且不写存储、`set_theme` 非法值、未知 `ui` 键 / 非对象 `ui` 拒绝、存储脏值容错）。`tests/lifecycle/test_settings.py` + `test_settings_validation.py`（25 项）与 `tests/test_desktop.py`（22 项）保持全过，合计新增 31 项。

另有 `tests/test_onboarding_desktop.py`（首启向导 6 步走查 / 跳过 / 自动进入）、`tests/test_external_mcp_desktop.py`（外部工具页登记 → 探测 → 测试调用 → 屏蔽放行 → 移除）、`tests/test_diagnostics_desktop.py`（系统体检页报告 / 导出 / 预览导入 / 导航登记）、`tests/test_endpoints_desktop.py`（设置页端点卡片）、`tests/test_compat_desktop.py`（Python 切换 / 兼容徽标 / 引导）、`tests/test_drama_desktop.py`（AI 漫剧页 19 个离屏用例：项目库/新建/导入、继续制作、失败与重跑、单镜头重跑、角色拍板、导出/清单、模板包、导航一致性、v0.11.2 新建简化 / 项目与剧集编辑、v0.11.3 一键建空白项目 → 详情内选题材应用 / 覆盖确认与仅补全 / 自定义题材对话框与 CRUD / 持久化重载）与 `tests/test_desktop.py`（导航 20 页、control 组子导航断言）。

## 5. 与 Web 版的关系

`web/` 与 `run.py`（FastAPI + 零构建 SPA）作为早期版本与调试接口保留，桌面 EXE 不加载也不依赖它们。日常使用只需 `LocalAIHub.exe`。

## v0.14.0 界面变化（简单 / 专业双模式）

- **模式与入口**：`SIMPLE_NAV_GROUPS`（v0.29.2 起 8 项）为 首页 / 交给 AI / 我的作品 / 模型下载 / AI 漫剧 / 问题与建议 / 云服务 / 设置；工作台不再是简单模式侧栏一级入口，但仍保留在 `PAGE_MODULES`，从首页任务卡片、已安装模型「打开使用」等按钮进入（进入时无侧栏高亮，点击首页返回）。`NAV_GROUPS` 专业模式保留工作台分组（共 12 组）并重排为 总览 → 工作台 → AI 漫剧 → 我的作品 → 社区动态 → 模型中心 → 部署与资产 → 方案与性能 → 智能管控 → 问题与建议 → 云服务 → 系统设置。
- **默认页面**：v0.29.2 起简单模式启动/模式切换/引导完成后默认进入 `dashboard`（首页），专业模式默认进入 `workbench`（工作台）；模式切换即时重建整套侧栏与页面并落到对应模式默认页。
- **简单模式页面**：`SimpleHomePage`（卡片：交给 AI / 聊天 / 画图 / 漫剧；首页卡片可直接进入 `drama`）、`SimpleDownloadsPage`（按用途大卡片，直接提交部署，显示进度，已安装可打开使用）、`SimpleSettingsPage`（模式切换/新手引导/在线更新/数据目录/关于帮助）；简单工作台作为内部任务页只保留聊天/画图任务胶囊 + 大输入框 + 一个大按钮，隐藏与首页/侧栏重复的「AI 漫剧」胶囊与「AI 漫剧创作」卡片（专业模式保留），参数全自动。
- **焦点方框**：`theme.py` 中所有按钮/胶囊/复选框/单选框 `:focus` 使用 `outline: 0`，`make_button` / `pill_button` 点击 `clearFocus()`；输入框、下拉框保留焦点边框。
- **新图标**：`assets/app.ico` 9 帧（16/20/24/32/40/48/64/128/256）与 512px `assets/app.png`，由 `scripts/generate_app_icon.py --variant a --install` 生成，安装器 / 窗口 / 任务栏 / 托盘统一使用；应用显示名保持 `Local AI Hub`。
- **v0.15.2 图标重做**：v0.14.0 的深蓝「叠层窗口 + 部署节点」图标已按反馈替换为浅色极简「中心节点」（A 候选，3 候选内评选优）：`docs/design/app-icon-a|b|c.png` 与 `app-icon-preview.png` 记录候选，`app-icon-sizes.png` 在浅色 / 深色背景检查 16–256 尺寸，`docs/assets/app-icon.png` 供 README；侧栏 `BrandMark` 同步绘制同一浅色标记，`theme.py` 的 `brand_*` 令牌在 DARK / LIGHT 下一致。
- **回归测试**：`tests/test_v0140_dual_mode_ui.py`。

