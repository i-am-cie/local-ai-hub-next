# 原生桌面版（Windows EXE）

Local AI Hub 的主界面是 **PySide6 原生桌面应用**：界面由 Qt 控件直接绘制，进程内直连 `AppContainer` 服务层，不依赖浏览器、FastAPI / Uvicorn 或旧版静态 Web 控制台。桌面端由 PyInstaller 打包为 **onedir**（`LocalAIHub.exe` + `_internal` 共享运行时），再由 Inno Setup 生成安装包。

## 1. 运行方式

### 安装版（推荐）

```powershell
.\LocalAIHub-Setup-0.31.0.exe /VERYSILENT /DIR="D:\Apps\Local AI Hub" /DATADIR="%LOCALAPPDATA%\LocalAIHub\data"
& "$env:LOCALAPPDATA\Programs\Local AI Hub\LocalAIHub.exe"
```

- 静默参数：`/DIR=` 安装目录、`/DATADIR=` 数据目录、`/ALLUSERS` 所有用户安装（默认用户级免管理员）、`/LOG=` 安装日志。安装器/卸载器按安装作用域读写：每用户安装使用 HKCU、所有用户安装使用 HKLM，二者各自读取/写入本作用域的安装器 DataDir、归属 token 与卸载状态，避免误动另一份安装（应用运行时的数据目录读取优先级仍见第 2 节，保留既有 HKCU→HKLM 回退行为）。
- 卸载：`unins000.exe` 交互确认后默认保留所有用户数据（模型、原始 GGUF、作品、设置、运行时和用户放入目录的其他文件）。取消卸载无副作用：初始化阶段只读检查本安装数据目录的实例锁，不退出程序、不改开机启动、不删文件/注册表。若本安装的 Local AI Hub 正在运行，或实例状态无法确认已退出，会提示先从系统托盘退出并核对 `instance.json`/锁文件，取消本次卸载；静默卸载此时返回非零退出码 `5` 并中止，不会按进程映像名 `taskkill`，也不会影响其他路径或其他作用域的同名实例。卸载只清理本安装作用域且 `Run\LocalAIHub` 值精确指向本次 `{app}\LocalAIHub.exe` 的开机启动项，以及可确认归属且已确认无活动/不确定实例时的单实例锁/元数据文件。
- 进程与锁状态判定：进程查询区分“明确已退出”和“无法确认”。实测 Windows `OpenProcess` 对不存在/已退出 PID 返回 `ERROR_INVALID_PARAMETER`（87）时视为已退出；访问被拒（如系统保护进程，错误 5）、其他查询错误或 `GetExitCodeProcess` 失败均视为未知，不会当成已退出。单实例状态还会对 `local_ai_hub.instance.lock` 做非阻塞字节锁探测：即使 `instance.json` 里的 PID 已退出，只要锁仍被实际持有、锁路径异常、元数据损坏/不可读、只有锁没有元数据，或锁探测失败，都归为不确定并阻止清理；只有进程明确已退出且锁已释放（或锁文件不存在）才允许清理陈旧锁。清理前（卸载确认后的收尾阶段、以及每个锁/白名单文件删除前）会重新核对路径安全、归属标记、令牌匹配、实例状态和锁占用；若确认后实例又启动或归属变化，跳过清理并保留全部数据。不会强杀进程。Windows 文件删除与启动之间仍有最终检查后的极短竞态窗口，无法在应用自身锁协议之外完全消除，因此不会递归删除目录或用通配符清理。
- 路径与归属令牌：新安装由系统 `UuidCreate` 生成唯一 GUID 作为本次安装归属令牌（不再按秒生成时间戳；GUID 生成失败则不声明目录归属，避免写不可验证令牌）。`IsSafeDataDir` 先规范化路径（展开相对路径、统一分隔符、去掉末尾反斜杠），再逐级检查所有已存在父目录及目标目录：任一级为 reparse point / 目录联接（junction）、不是普通目录，或查询失败（除明确的文件/路径不存在外，含权限不足）均不视为安全路径；只有全部为普通目录才允许认领、写标记、删锁或清理。父级为 junction、下一级是带相同归属标记和样本文件的普通目录也会被拒绝，链接及其目标数据原样保留。新建路径允许尚不存在的中间/目标目录（Windows 会创建普通目录），安装后写入标记前会再次校验。旧版已有时间戳 token 的升级继续按原 token 匹配保留，不迁移、不覆盖标记。
- 显式删除请求 `/DELETEDATA=1` 兼容保留但已收紧：卸载确认后，只有当前作用域注册表 token 与数据目录内 `.local-ai-hub-installer-owner` 标记匹配、路径各级安全且目标为普通目录、实例明确已退出且锁已释放时，才按**实际生成位置**的固定白名单逐文件清理本安装确认拥有的已知应用状态/缓存文件，并移除标记；**绝不递归删除目录**，不删除模型/GGUF、`lifecycle\drama` 作品、`outputs`、`work`、`environments`、`logs`、`feedback_attachments`、用户放入的其他文件或链接目标。白名单已收窄为项目实际写入位置：根目录只处理 `.legacy-migration.json`、`.health_check_probe`、`local_overrides.json`、`scan_cache.json`、`remote_catalog.json`、`feedback.db` 及 `-wal/-shm`、`feedback_*.json`、`app_update_state.json`、`security-status.json`；`lifecycle\` 下只处理 `.legacy-migration.json`、`settings.json`、`local_ai_hub.db` 及 `-wal/-shm`、`skill_state.json`、`discovery_cache.json`、`last_plan.json`、`last_scan.json`、`last-clean-exit.json`、`open_webui.json`、`community_cache.json`、`community_ai.json`、`community_ai_cache.json`、`onboarding.json`、`onboarding_plan.json`、`benchmarks.json`、`endpoints.json`、`ai_3d_config.json`、`comfyui_owned.json`、`workbench_choice.json`。根目录里通用或位置不符的文件（例如根 `settings.json`、根 `local_ai_hub.db*`、根 `onboarding.json`/`endpoints.json`/`workbench_choice.json` 等 lifecycle 状态名）以及 `lifecycle\local_overrides.json`/`scan_cache.json`/`remote_catalog.json` 不会被删除，按用户文件保留待手动检查；与白名单同名的目录也不会被当作普通文件删除。目录混用、旧版无标记、自定义非空目录等无法确认归属时宁可全部保留，交互式卸载会提示手动检查处理路径（静默可结合 `/LOG=` 查看）；仍有剩余文件时也会保留并准确提示：退出应用后确认路径，手动检查并删除不再需要的文件或整个目录。升级继续使用原有安装/数据目录、注册表 DataDir 和归属 token，不改变正常升级与安装后自检行为。
- 隔离回归入口：`tests/installer_safety/run_isolated_installer_tests.ps1`（无路径参数，每次在系统临时目录新建唯一带标记的运行目录，拒绝复用旧目录；用已安装的 Inno Setup 6 编译 TEST-ONLY 桩，桩设置 `CreateAppDir=no`/`Uninstallable=no`/`CreateUninstallRegKey=no` 且无安装节，不碰宿主真实安装/注册表/用户数据）可重复验证上述共享安全逻辑与真实字节锁夹具。详细限制见该目录 `README.md`。
- 安装器登记开始菜单 / 桌面快捷方式、卸载项、App Paths 与数据目录注册表，并在安装后执行完整性 / 安全自检。上述隔离回归只验证共享安全逻辑，不安装、不写注册表，也不是正式安装包本身；正式发布使用完整 Inno 安装器、正式签名清单与 `release_security.py` 生成并校验的发布资产。

### 开发产物（onedir）

```powershell
.\dist\LocalAIHub\LocalAIHub.exe                 # 启动 GUI
.\dist\LocalAIHub\LocalAIHub.exe --version       # 打印版本后退出
.\dist\LocalAIHub\LocalAIHub.exe --mcp-stdio     # 无窗口 MCP stdio 服务
.\dist\LocalAIHub\LocalAIHub.exe --smoke-test    # 离屏打开全部页面后退出
```

### 从源码运行

```powershell
git clone https://github.com/i-am-cie/local-ai-hub-next.git
cd local-ai-hub-next
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-desktop.txt
.\.venv\Scripts\python.exe -m local_ai_hub.desktop_app --data-dir .\.local-ai-hub-dev
```

- `requirements-desktop.txt` 经 `requirements.txt` 一并安装核心运行依赖（`-e .`）；只使用 CLI / 本地 API 时按 [USAGE.md](USAGE.md) 安装核心依赖即可，无需 PySide6。
- 源码入口为 `local_ai_hub.desktop_app` 模块；根目录 `desktop_launcher.py` 是 PyInstaller 打包启动器，供打包使用。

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
- 卸载数据保护：卸载默认保留上述数据目录及其中全部内容；`/DELETEDATA=1` 只清理路径逐级安全（无父级/子级 junction）、带匹配归属 GUID 标记且实例明确已退出/锁已释放目录中的白名单应用状态文件，不递归删除不明/混用目录，根目录通用文件（如 `settings.json`）与位置不符的状态名也保留，不会波及原始 GGUF、作品、用户放入的其他文件、链接指向的数据或外部服务。需要彻底清理时请先退出应用，再手动检查并删除不再需要的目录/文件。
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
- 安装器卸载安全隔离回归：`pwsh -File tests/installer_safety/run_isolated_installer_tests.ps1`（使用系统临时目录新建独立运行目录、TEST-ONLY 桩与真实单实例锁夹具，不安装、不写注册表；限制见 `tests/installer_safety/README.md`）。
- 桌面 GUI 测试在 CI 中拆分为 4 个分片运行，计入合并覆盖率门禁；详见 [`DEVELOPMENT.md`](DEVELOPMENT.md)。