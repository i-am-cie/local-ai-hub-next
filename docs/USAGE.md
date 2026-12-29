# 使用指南（CLI / 本地 API）

日常使用推荐直接安装 Windows 桌面版；本页说明命令行与本地 HTTP API 的调试用法。完整桌面使用说明见 [`USER_GUIDE.md`](USER_GUIDE.md)。

## 1. 安装

```powershell
git clone https://github.com/i-am-cie/local-ai-hub-next.git
cd local-ai-hub-next
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.lock
.\.venv\Scripts\python.exe -m pip install -e .
```

需要开发依赖时安装 `-e .[dev]`；运行时依赖以 `pyproject.toml` 为单一来源，`requirements-dev.lock` 为可复现锁文件。

## 2. 常用命令

```powershell
# 硬件与工具链体检
.\.venv\Scripts\local-ai-hub.exe doctor

# 只读扫描本机模型目录
.\.venv\Scripts\local-ai-hub.exe scan

# 查看四档位方案
.\.venv\Scripts\local-ai-hub.exe tiers

# 查看模型目录
.\.venv\Scripts\local-ai-hub.exe models

# 同步在线模型目录
.\.venv\Scripts\local-ai-hub.exe sync

# 环境引导、系统诊断、备份与漫剧
.\.venv\Scripts\local-ai-hub.exe onboard --help
.\.venv\Scripts\local-ai-hub.exe diagnose
.\.venv\Scripts\local-ai-hub.exe backup --help
.\.venv\Scripts\local-ai-hub.exe drama --help
```

使用独立数据目录调试：

```powershell
.\.venv\Scripts\local-ai-hub.exe --data-dir .\.local-ai-hub-dev scan
```

## 3. 本地 HTTP 服务（开发调试）

```powershell
.\.venv\Scripts\local-ai-hub.exe serve --port 8765
```

打开 `http://127.0.0.1:8765/`，API 文档位于 `http://127.0.0.1:8765/docs`（ReDoc 位于 `/redoc`；Swagger UI / ReDoc 静态资源随包自托管，离线可用）。

> 该服务只用于开发调试、命令行集成与旧版兼容入口；桌面版进程内直连服务层，不需要启动 HTTP 服务。

## 4. 数据目录与安全

- 源码运行默认使用 `~/.local-ai-hub`；类 Unix 系统同样支持核心 CLI。
- 本机路径、模型目录与扫描根目录可写入 `~/.local-ai-hub/local_overrides.json`，不要提交到仓库。
- 默认只绑定回环地址；如显式绑定局域网地址，必须同时设置访问令牌，并仅在可信网络使用。详情见 [`../SECURITY.md`](../SECURITY.md)。
- 云服务为可选项，未配置时本地功能不受影响；参见 [`CLOUD.md`](CLOUD.md)。