# 可靠性：单实例、滚动日志与启动诊断

本文档说明域 4（质量与分发）落地的单实例保护、文件日志可观测性、启动自检与错误诊断日志行为，以及出问题时如何收集日志反馈。

相关代码：

- `src/local_ai_hub/instance.py` — 单实例锁（纯标准库，跨平台可测）
- `src/local_ai_hub/observability.py` — 滚动文件日志、启动横幅、日志尾部读取
- `src/local_ai_hub/desktop_app.py` — 桌面入口接入
- `src/local_ai_hub/lifecycle/cli.py` — Web 入口接入

## 1. 单实例保护

### 1.1 适用范围

默认情况下，**普通桌面 GUI 启动只允许一个实例**。再次启动 GUI 时，第二实例记录一条警告日志、给出友好提示并以退出码 0 结束，不会重复创建窗口。

以下场景**不参与**单实例互斥，彼此之间、以及与已有 GUI 实例之间都不会互相阻塞：

| 场景 | 是否加锁 | 说明 |
|---|---|---|
| 普通 GUI 启动 | 是 | 唯一受保护的入口 |
| `--smoke-test` | 否 | 安装包冒烟测试，必须可在已有实例旁运行且不留锁 |
| `--version` | 否 | 仅打印版本 |
| `--mcp-stdio` | 否 | 无界面 MCP 子进程，由桌面/页面按需拉起 |
| `--skill-search-run` | 否 | 打包体内脚本执行分支 |
| 不同 `--data-dir` | 否 | 锁按数据目录隔离，多套数据目录可并存 |
| `--no-single-instance` | 否 | 显式跳过保护（调试 / 多开场景） |

### 1.2 锁机制

锁基于数据目录下的 OS 级非阻塞独占锁：

- 锁文件：`<data_dir>/local_ai_hub.instance.lock`
- 元数据旁车文件：`<data_dir>/instance.json`（记录 `pid`、`started_at`、`platform`、`python`，仅用于排障，不作为占用判定依据）
- Windows：`msvcrt.locking`（`LK_NBLCK`，锁定首字节）
- POSIX：`fcntl.flock`（`LOCK_EX | LOCK_NB`）

**陈旧锁不会永久阻塞**：锁由操作系统在持有者进程退出、崩溃或句柄关闭后自动释放。下一次启动重新打开同一个锁文件并再次加锁即可成功；磁盘上残留的锁文件 / 旁车文件只是历史信息，不代表仍有存活实例。旁车 JSON 损坏、为空或不可读时按「无所有者」容错处理。

### 1.3 降级原则（绝不因锁挡住启动）

单实例机制本身不能成为启动障碍：

- 数据目录无法创建、锁文件无法打开等 IO 故障时，锁标记为 **degraded**，调用方按「未加锁但继续启动」处理，而不是报错退出。
- 只有确认被另一个**存活实例**持有时，第二实例才退出（`acquire_single_instance` 返回 `None`）。
- 被占用时不做「唤起 / 聚焦已有窗口」的主动 IPC：不常驻监听线程、不预留回环端口。当前为最简可靠方案（防重复启动 + 日志 + 友好提示）；未来若需要聚焦已有窗口，可在此基础上追加本地 socket 激活通道。

### 1.4 命令行开关

| 参数 | 入口 | 作用 |
|---|---|---|
| `--no-single-instance` | 桌面 | 跳过单实例保护，允许同时开多个 GUI（调试 / 多开） |

## 2. 滚动文件日志

### 2.1 日志位置

| 入口 | 日志目录 | 主日志文件 |
|---|---|---|
| 桌面 GUI | `<data_dir>/logs/` | `app.log` |
| Web CLI（`local-ai-hub`） | `<data_dir>/logs/` | `app.log` |

`<data_dir>` 解析规则与应用其他状态一致：显式 `--data-dir` > `LAH_DATA_DIR` 环境变量 > 按冻结 / 源码模式的默认目录。

### 2.2 滚动参数

`setup_file_logging(log_dir, *, filename="app.log", level=None, max_bytes=2 MiB, backup_count=3)`：

- 标准库 `RotatingFileHandler`，UTF-8 编码，格式沿用 `config.LOG_FORMAT`。
- 单文件达到 `max_bytes` 后滚动，保留 `app.log.1` … `app.log.<backup_count>` 份备份。
- 幂等：同一目录 / 文件名重复调用不会重复挂载 handler；测试中可用 `detach_file_logging()` 摘除并关闭 handler，避免会话间泄漏。
- **失败不阻断启动**：目录不可创建、权限不足、磁盘写入失败时返回 `None`，日志保留在 stderr（或退化为 no-op），绝不抛异常打断启动。

### 2.3 脱敏

写入文件前经过两层过滤：

- `config.SensitiveQueryFilter`：脱敏 URL 查询串中的 `token / access_token / api_key / key / auth`。
- `observability._SensitiveLogFilter`：额外脱敏消息与格式化参数中裸写的 `token=…`、`api_key=…`、`key=…`、`auth=…`、`secret=…`、`password=…`，值替换为 `***`。

启动横幅（`log_startup`）中的命令行参数同样经过脱敏：凭据类选项的值不会写入日志；非敏感参数原样保留。

### 2.4 日志级别

- 默认级别来自 `LAH_LOG_LEVEL` 环境变量（`DEBUG / INFO / WARNING / ERROR`，缺省 `INFO`）。
- Web CLI 可选 `--log-level` 显式指定；文件日志可被 `--no-file-log` 参数或 `LAH_NO_FILE_LOG=1` 环境变量整体关闭（仅 stderr，测试友好）。

## 3. 启动自检与错误诊断链路

启动异常按「越早越底层」分层落盘，逐层兜底，保证窗口式 EXE 没有控制台时也能留下可读记录：

| 顺序 | 文件 | 写入时机 | 说明 |
|---|---|---|---|
| 1 | `%LOCALAPPDATA%\LocalAIHub\data\logs\launcher-error.txt` | PyInstaller 启动器阶段、应用包都无法导入时 | `desktop_launcher.py` 的最后兜底，含 Python 版本、可执行文件路径与 traceback |
| 2 | `<data_dir>/logs/startup-error.txt` | `main()` 捕获到启动异常时 | 纯文本错误摘要，即使崩溃日志本身打不开也能保留；指向崩溃日志路径 |
| 3 | `<data_dir>/logs/desktop-crash.log` | 未捕获异常（excepthook）或启动失败 | 附诊断头（应用版本、Python、平台、是否冻结、数据目录）+ traceback |
| 4 | `<data_dir>/logs/app.log` | 运行期滚动日志 | 启动横幅、扫描 / 硬件探测 / 业务记录，含脱敏 |

- `_install_crash_logger` 保留原 `desktop-crash.log` 直写路径与诊断头，同时把未捕获异常经 `local_ai_hub` logger 记入滚动日志。
- `_show_failure_dialog` 与 `startup-error.txt` 的既有行为保持不变；第二实例的友好提示不弹错误对话框阻塞自动化。
- Web 入口在 uvicorn 启动前挂文件日志；文件日志失败仅静默降级到 stderr，不影响服务启动。

### 3.1 日志尾部读取

`observability` 提供与诊断服务解耦的纯辅助函数：

- `tail_log_file(path, max_lines=200, max_bytes=256 KiB)`：安全读取尾部，缺失文件返回 `exists=False`，超长文件 / 超长行分别有字节与单行长度上限，解码 `errors="replace"`。
- `collect_log_tails(log_dir, ...)`：一次性收集 `app.log`、`desktop-crash.log`、`startup-error.txt`、`launcher-error.txt` 的尾部，供未来诊断页 / 反馈上报复用。

## 4. 出问题时如何收集日志反馈

1. 定位数据目录：默认源码为 `~/.local-ai-hub`，打包版为 `%LOCALAPPDATA%\LocalAIHub\data`；`--data-dir` / `LAH_DATA_DIR` 指定时以其为准。
2. 打包目录下 `logs/` 内依次查看：`startup-error.txt` → `desktop-crash.log` → `app.log`（含 `app.log.1` 等备份）；启动器阶段问题看 `launcher-error.txt`。
3. 反馈时附上：操作系统版本、应用版本（`--version`）、启动命令（脱敏后）、上述日志尾部，以及复现步骤。

## 5. 测试

- `tests/test_instance.py`：跨进程竞争只一个成功、释放后可重新获取、陈旧锁文件不阻塞、不同数据目录互不影响、旁车损坏容错、IO 故障降级、上下文管理器、守卫纯函数矩阵。
- `tests/test_observability.py`：滚动备份、重复挂载幂等、凭据脱敏、不可写目录返回 `None` 不抛错、横幅不含秘密、尾部读取截断 / 缺失容错、级别跟随环境变量。
- `tests/test_desktop_startup.py`：参数解析、守卫矩阵、被占用时退出 0 且不构造 Qt 窗口 / 主窗口（桩验证）。
