# 原生桌面版（Windows EXE）

Local AI Hub 的主界面是 **PySide6 原生桌面应用**：界面由 Qt 控件直接绘制，进程内直连 `AppContainer` 服务层，不依赖浏览器、FastAPI / Uvicorn 或旧版静态 Web 控制台。桌面端由 PyInstaller 打包为 **onedir**（`LocalAIHub.exe` + `_internal` 共享运行时），再由 Inno Setup 生成安装包。

## 1. 运行方式

### 安装版（推荐）

```powershell
.\LocalAIHub-Setup-0.30.3.exe /VERYSILENT /DIR="D:\Apps\Local AI Hub" /DATADIR="%LOCALAPPDATA%\LocalAIHub\data"
& "$env:LOCALAPPDATA\Programs\Local AI Hub\LocalAIHub.exe"
```

- 静默参数：`/DIR=` 安装目录、`/DATADIR=` 数据目录、`/ALLUSERS` 所有用户安装（默认用户级免管理员）、`/LOG=` 安装日志。
- 卸载：`unins000.exe /VERYSILENT` 默认保留数据；加 `/DELETEDATA=1` 同时删除数据目录。
- 安装器登记开始菜单 / 桌面快捷方式、卸载项、App Paths 与数据目录注册表，并在安装后执行完整性 / 安全自检。

### 开发产物（onedir）

```powershell
.\dist\LocalAIHub\LocalAIHub.exe                 # 启动 GUI
.\dist\LocalAIHub\LocalAIHub.exe --version       # 打印版本后退出
.\dist\LocalAIHub\LocalAIHub.exe --mcp-stdio     # 无窗口 MCP stdio 服务
.\dist\LocalAIHub\LocalAIHub.exe --smoke-test    # 离屏打开全部页面后退出
```

### 从源码运行

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-desktop.txt
.\.venv\Scripts\python.exe -m local_ai_hub.desktop_app
# 或
.\.venv\Scripts\python.exe desktop_app.py --data-dir .\.local-ai-hub-dev
```

### 命令行参数

| 参数 | 说明 |
| --- | --- |
| `--version` | 打印版本后退出 |
| `--minimized` | 启动后最小化到系统托盘（开机自启使用） |
| `--data-dir <dir>` | 覆盖数据目录（优先级高于 `LAH_DATA_DIR` 与安装器注册表） |
| `--mcp-stdio` | 不创建窗口，按行读写 JSON-RPC 2.0 的 MCP stdio 服务 |
| `--smoke-test` | 离屏依次打开全部页面后退出（打包冒烟测试） |
| `--health-check` | 无界面安装后健康检查，结果写入 `<data_dir>\updates\health_check.json`，失败退出码 4 |
| `--security-status` | 输出完整性 / 安全自检结果，异常退出码 2 |
| `--no-single-instance` | 跳过多开保护（调试用） |

## 2. 数据目录

| 运行形态 | 默认数据目录 |
| --- | --- |
| 安装版（frozen） | 注册表 `HKCU\Software\LocalAIHub\DataDir`（所有用户安装为 `HKLM`）→ 回退 `%LOCALAPPDATA%\LocalAIHub\data` |
| 直接运行 onedir（未安装） | `%LOCALAPPDATA%\LocalAIHub\data` |
| 源码运行 | `~/.local-ai-hub`（忽略安装器注册表） |

优先级：`--data-dir` > `LAH_DATA_DIR` > 安装器注册表 DataDir（仅 frozen）> 默认目录。GUI 与 `--mcp-stdio` 必须指向同一数据目录，才能共享模型登记、部署记录与设置。

- 若更改数据目录，首次启动会复制缺失的设置、生命周期数据与漫剧项目，不覆盖已有文件。
- 诊断页「迁移数据目录…」可复制并校验关键文件；安装版会把注册表 DataDir 指向新目录，重启生效。
- 运行日志：`<data_dir>\logs\app.log`（滚动、凭据脱敏）；崩溃日志：`<data_dir>\logs\desktop-crash.log`。

## 3. 桌面架构

```text
desktop_app.py                     # 入口：参数解析、QApplication、崩溃日志、--mcp-stdio
src/local_ai_hub/desktop/
├─ main_window.py                  # 主窗口：侧栏导航、顶栏（模式 / 主题 / 目录胶囊）、页面懒加载
├─ pages/                          # 总览、交给 AI、AI 漫剧、模型管理、画图工作台、编程接入、
│                                  # Open WebUI 兼容前端、AI 3D 建模、社区动态、反馈中心、云服务、设置、诊断等页面
├─ theme.py / motion.py            # 浅色暖色与深色主题、动效开关
├─ widgets.py / dialogs.py         # 通用控件与弹窗
├─ tray.py / autostart.py          # 系统托盘与开机自启
├─ mcp_http.py                     # 桌面内置 MCP HTTP 桥（默认 127.0.0.1）
└─ workers.py                      # Qt 后台任务（QThread）
```

- **服务直连**：每个页面持有同一个 `AppContainer`（`lifecycle/container.py`），在后台线程中调用硬件探测、目录、推荐、部署、工作台、Agent、AI 漫剧、设置与 MCP 等服务，不经过 HTTP 层。
- **单实例**：普通 GUI 启动持有实例锁；`--smoke-test` / `--version` / `--mcp-stdio` / 不同 `--data-dir` 不加锁。重复启动会唤醒已有主窗口或给出提示。
- **主题与动效**：默认浅色暖色主题，可切换深色；设置页可开关界面动效，并遵循系统「减少动画」偏好。
- **启动扫描**：启动后后台只读扫描模型目录并刷新模型库、总览与推荐；首次进入页面按需加载。
- **界面预览**：仓库当前不内置界面截图，安装后可直接体验简单 / 专业两种模式。
- **模式分层**：简单模式隐藏 Open WebUI 兼容前端、AI 3D 建模（Blender）、ComfyUI、MCP 等专业页面；专业模式提供入口。独立通用聊天页面已移除，画图工作台不再显示聊天输入框，底层文本模型仍服务于 AI 漫剧、交给 AI、AI 3D 建模与 Open WebUI 兼容桥接。详见 [`OPEN_WEBUI.md`](OPEN_WEBUI.md)、[`AI_3D.md`](AI_3D.md)。

## 4. 打包与发布构建

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1     # onedir + 两遍完整性清单
powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1   # Inno Setup 安装包
```

- 产物：`dist\LocalAIHub\LocalAIHub.exe` + `_internal`（onedir）；安装包输出 `dist\LocalAIHub-Setup-<ver>.exe`。
- `LocalAIHub.spec` 打入 `src/local_ai_hub` 的包数据、`skills/`、图标与必需隐藏导入；旧版 `web/` 不参与打包。
- `scripts/build_desktop.ps1` 会按可用性构建 C++17 原生核心（`build_native_core.ps1`）与完整性模块（`build_native_security.ps1`）；缺失时可用 `-AllowNativeFallback` 回退纯 Python。
- 安全构建细节与签名/更新链路见 [`DEVELOPMENT.md`](DEVELOPMENT.md) 与 [`SECURITY.md`](../SECURITY.md)。

## 5. 安装后健康检查与自动回滚

「安装并重启」生成的更新脚本会在隐藏窗口执行：等待旧进程退出 → 备份安装目录到 `<data_dir>\updates\rollback\previous` → 静默覆盖安装（保留 `/DATADIR`）→ 运行 `LocalAIHub.exe --health-check --data-dir <data_dir>`（45 秒超时）→ 成功则重启新版，失败或超时则恢复旧文件并重启旧版。日志写入 `<data_dir>\updates\apply_update.log`。用户数据目录不参与回滚。

## 6. 测试

- `QT_QPA_PLATFORM=offscreen` 下覆盖全页面导航、简单 / 专业模式、主题、工作台、MCP、AI 漫剧、反馈、云服务等界面流程。
- 桌面 GUI 测试在 CI 中拆分为 4 个分片运行，计入合并覆盖率门禁；详见 [`DEVELOPMENT.md`](DEVELOPMENT.md)。