# 原生桌面版（Windows EXE）

Local AI Hub 的主界面是 **PySide6 原生桌面应用**，不是 WebUI：界面由 Qt 控件直接绘制，进程内直连 `AppContainer` 服务层（不经浏览器、不依赖 FastAPI / Uvicorn / `web/`），并由 PyInstaller 打包为单个 `LocalAIHub.exe`。

## 1. 运行方式

### 打包后的 EXE

```powershell
.\dist\LocalAIHub.exe                 # 启动 GUI
.\dist\LocalAIHub.exe --version       # 打印版本后退出
.\dist\LocalAIHub.exe --mcp-stdio     # 无窗口 MCP stdio 服务（给 Claude Desktop / Cursor 等）
.\dist\LocalAIHub.exe --data-dir D:\lah-data
```

| 参数 | 说明 |
| --- | --- |
| `--version` | 打印 `Local AI Hub 0.4.2` 并退出 |
| `--data-dir <dir>` | 覆盖数据目录；优先级高于 `LAH_DATA_DIR` |
| `--mcp-stdio` | 不创建任何窗口，按行读取 stdin / 写出 stdout 的 JSON-RPC 2.0 MCP 服务（26 个工具） |

### 从源码运行

```powershell
.\.venv\Scripts\python -m pip install -r requirements-desktop.txt
.\.venv\Scripts\python desktop_app.py
.\.venv\Scripts\python desktop_app.py --data-dir D:\lah-data
```

### 重新打包

```powershell
.\build_exe.ps1
```

脚本调用 `PyInstaller --noconfirm --clean LocalAIHub.spec`，产物为 `dist\LocalAIHub.exe`（单文件，约 47 MB）。spec 打包 `app/data`、`skills`、`assets`，**不打包 `web/`**。

## 2. 数据目录

| 运行形态 | 默认数据目录 |
| --- | --- |
| 打包后的 EXE | `%LOCALAPPDATA%\LocalAIHub\data` |
| 源码运行 `desktop_app.py` | `<仓库>/data` |

仍可用 `--data-dir` 或环境变量 `LAH_DATA_DIR` 覆盖；桌面版与 `--mcp-stdio` 需指向同一目录才能共享部署记录与设置。崩溃日志写入 `<data_dir>\logs\desktop-crash.log`（正常退出不会生成）。

## 3. 桌面架构

```text
desktop_app.py                   # 入口：参数解析、QApplication、崩溃日志、--mcp-stdio
desktop/
├─ main_window.py                # 主窗口：侧栏 15 页导航、顶栏、QStackedWidget 懒加载、toast、确认框
├─ theme.py                      # Dark OLED QSS（由 UI/UX Pro Max 设计系统派生）
├─ widgets.py                    # Card / Badge / ToggleSwitch / label() / 状态映射
├─ workers.py                    # QThread 后台任务封装（硬件检测、API/服务调用）
├─ mcp_http.py                   # 本地 MCP HTTP 服务（127.0.0.1 loopback，供外部客户端 POST /api/mcp）
├─ dialogs.py                    # ModelDetailDialog、DeploymentDetailDialog（7 阶段流水线 + 实时日志）
└─ pages/                        # dashboard / catalog / recommendations / deploy / models /
                                 # workbench / assistant / skills / mcp / onboarding / external_mcp / settings
assets/app.ico                   # 应用图标（QPainter 生成，多尺寸 ICO）
LocalAIHub.spec                  # PyInstaller 配置
build_exe.ps1                    # 一键打包脚本
requirements-desktop.txt         # -r requirements.txt + PySide6-Essentials + pyinstaller
```

- **服务直连**：每个页面持有 `AppContainer`，在 `QThread` 中调用 `HardwareDetector`、`ModelCatalog`、`Recommender`、`DeploymentEngine`、`DiscoveryService`、`WorkbenchService`、`AssistantService`、`SkillRegistryService`、`SettingsService` 与 `McpServer`，不经过 HTTP 层。
- **十八个页面**：总览、环境引导、四档位方案、性能中心、模型目录、模型广场、在线更新、部署中心、模型库、本机扫描、工作台、编程接入、智能管家、外部工具、MCP 集成、技能管理、设置、模式与开关；首次进入时按需创建并缓存。
- **首启环境引导（v0.7.0）**：全新数据目录首次启动自动进入「环境引导」页（`desktop/pages/onboarding.py`，6 步：硬件体检 → 本机检测 → 选择路线 → 挑选组件 → 安装部署 → 完成接入），检测本机旧模型 / 配套组件 / 工具链并解释用途，按本机覆盖度推荐路线，仅为缺失组件提交部署任务；完成后回到总览。状态存于 `<lifecycle>\onboarding.json`，`LAH_SKIP_ONBOARDING=1` 可跳过自动进入；服务层为 `AppContainer.onboarding`，并已通过 MCP（`get_environment_report` / `list_onboarding_routes` / `deploy_onboarding_route` / `get_onboarding_state`）与 CLI（`local-ai-hub onboard`）暴露。
- **启动自动发现**：启动后后台扫描本机真实模型目录并刷新模型库、总览与档位方案；`编程接入`页可把本机文本模型一键接入 DSH / Claude Code / Codex / OpenClaw / OpenCode（单个或“一键接入全部已装工具”），写入前自动备份原配置并生成启动脚本。
- **总览实时遥测**：页面可见时每 2 秒在后台调用 `HubService.live_hardware()`，原地更新「显存」「内存」环形仪表并显示「实时监测 · HH:MM:SS 更新」；离开页面停止 QTimer，轮询带令牌防过期回调；手动刷新 / 进入模型广场时强制重探硬件快照。
- **双模式**：侧栏底部「简单 / 复杂」快捷切换 + 设置页模式卡片；简单模式强制锁定 4 个高级开关并即时通知各页面。
- **一键部署**：模型卡片/详情弹窗/推荐方案均调用 `confirm_deploy(model_id)` → 确认框 → `DeploymentEngine.submit(...)` → 跳转部署中心；部署详情弹窗每 1.2s 轮询阶段与日志。模型广场支持「模型来源」筛选（官方模型 / 社区无审查）与「只看社区口碑精选」筛选，卡片、详情与部署确认框均展示来源及社区无审查风险提示；顶部展示 2026-12 社区调研摘要，详情弹窗展示社区口碑依据。
- **外部工具页（v0.8.0）**：`desktop/pages/external_mcp.py`（位于左栏「智能管控」组）对接 `AppContainer.external_mcp`：顶部徽章显示已登记 / 已启用服务器数、外部工具数与 8765（HTTP 桥）/ 9876（Blender addon）端口监听状态；「自动发现本机」登记 blender-mcp 预设（`http` 桥优先、`auto` 回退 stdio）并立即探测；手动登记表单支持 `http / sse / stdio / auto` 四种传输；每张服务器卡片可探测、停用 / 启用、移除，并逐工具提供「填入测试」与「屏蔽 / 放行」；底部测试调用区校验参数 JSON 为对象后经 `run_task` 调用 `call_tool`，输出 `[成功] 服务器 · 工具 · 传输 · 耗时` + 文本结果（过长自动截断）。
- **MCP / 智能管家**：与 Web 版共用同一 `McpServer` 与 `ToolRegistry`（37 个内置工具：21 只读 + 16 写；另有每个已启用外部 MCP 服务器动态暴露的 `ext__<服务器>__<工具>` 工具），写操作（含全部外部工具调用）仍受 `mcp_write_access` 门控；`--mcp-stdio` 复用同一工具层。智能管家系统提示词包含外部工具段与「调用 `ext__blender__*` 前先探测」规则。工作台对话与智能管家同时支持 Ollama `/api/chat` 与 llama-server / LM Studio 等 OpenAI 兼容 `/v1/chat/completions` 端点；本机扫描会把运行中的 llama-server 登记为 `llamacpp` 运行时模型。
- **打包细节**：`desktop.pages.*` 由 `importlib` 动态加载，spec 使用 `collect_submodules("desktop")` 并显式收集 `uvicorn`、`app.api.routes_mcp`、`app.api.deps`、`app.services.mcp`、`app.services.tools` 与三个运行时适配器；窗口式 EXE 在 `--mcp-stdio` 模式下用 ctypes/msvcrt 重建 stdin/stdout 管道。

## 4. 测试

`tests/test_desktop.py` 在 `QT_QPA_PLATFORM=offscreen` 下覆盖：

1. 全页面导航与懒加载（18 页均成功构建）；
2. 设置页简单 / 复杂模式切换、高级开关锁定与持久化；
3. 工作台文本对话 / 图像生成 / 高级参数的 fake 服务流程；
4. 智能管家对话的 fake 服务流程；
5. 桌面内置 MCP HTTP loopback（`initialize` / `tools/list` / `tools/call`）；
6. `desktop_app.py --mcp-stdio` 子进程协议往返与内置工具校验。

另有 `tests/test_onboarding_desktop.py`（首启向导 6 步走查 / 跳过 / 自动进入）、`tests/test_external_mcp_desktop.py`（外部工具页登记 → 探测 → 测试调用 → 屏蔽放行 → 移除）与 `tests/test_desktop.py`（导航 18 页、control 组子导航断言）。

## 5. 与 Web 版的关系

`web/` 与 `run.py`（FastAPI + 零构建 SPA）作为早期版本与调试接口保留，桌面 EXE 不加载也不依赖它们。日常使用只需 `LocalAIHub.exe`。