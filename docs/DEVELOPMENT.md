# 开发指南

本文档说明本地开发环境、测试门禁、代码约定与发布流程。贡献前请同时阅读 [`CONTRIBUTING.md`](../CONTRIBUTING.md) 与 [`BRANCHING.md`](BRANCHING.md)。

## 1. 环境准备

- Python 3.11–3.14（开发机推荐 3.12）
- Windows 10/11 为完整桌面开发环境；macOS / Linux 支持核心 CLI 与测试
- 可选：Git、Node.js（仅用于 `node --check` 校验静态前端脚本）、Inno Setup（构建安装包）

```powershell
git clone https://github.com/i-am-cie/local-ai-hub-next.git
cd local-ai-hub-next
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.lock
.\.venv\Scripts\python.exe -m pip install -e .
```

- 运行时依赖以 `pyproject.toml` 为单一来源；`requirements-dev.txt` 通过 `-e .[dev]` 引用，`uv.lock` 与 `requirements-dev.lock` 由 `uv` 从官方 PyPI 生成，`scripts/check_locks.py` 校验一致性。
- 更新锁文件：

```powershell
uv lock --default-index https://pypi.org/simple
uv export --frozen --extra dev --no-hashes --output-file requirements-dev.lock
python scripts\check_locks.py
```

## 2. 运行与调试

```powershell
# 桌面端（需先安装 requirements-desktop.txt）
.\.venv\Scripts\python.exe -m pip install -r requirements-desktop.txt
.\.venv\Scripts\python.exe -m local_ai_hub.desktop_app --data-dir .\.local-ai-hub-dev

# CLI / 本地 HTTP API（开发调试）
.\.venv\Scripts\python.exe -m local_ai_hub serve --port 8765 --data-dir .\.local-ai-hub-dev
```

- `.local-ai-hub-dev` 已在 `.gitignore` 中屏蔽；不要提交真实用户数据、模型权重、`.env`、私钥或本机路径。
- 本机路径只放在 `~/.local-ai-hub/local_overrides.json`（或测试临时目录）；可参考 `examples/local_overrides.example.json`。
- 桌面端离屏测试需要 `QT_QPA_PLATFORM=offscreen`。
- 桌面版不依赖 FastAPI / Uvicorn；`serve` 与 `src/local_ai_hub/static/` 仅用于本地 API 调试与兼容入口。

## 3. 测试与代码质量

```powershell
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m mypy
node --check src\local_ai_hub\static\app.js
.\.venv\Scripts\python.exe -m pytest -q
```

与 CI 一致的分支覆盖率门禁：

```powershell
.\.venv\Scripts\python.exe -m pytest -q --cov=local_ai_hub --cov-branch --cov-report=term-missing --cov-fail-under=85
```

测试约定：

- 测试必须离线、确定、不触碰真实用户目录；使用 `tmp_path` 与临时 `AppPaths` / `AppContainer`。
- 硬件探测、网络、Supabase、GitHub、软件更新与外部进程在测试中使用 monkeypatch / `httpx.MockTransport` / fake 服务。
- `LAH_DISABLE_NETWORK=1` 时网络相关路径必须直接拒绝（CI 设置该变量）。
- `tests/conftest.py` 会清理外部环境变量，避免宿主机配置渗入测试；桌面测试按分片运行并计入合并覆盖率。
- 新增子进程调用必须使用 `local_ai_hub.winproc.hidden_subprocess_kwargs()`，避免弹出控制台窗口；AST 审计测试会检查。

### CI 任务

`.github/workflows/ci.yml` 在 `push main`、Pull Request 与手动触发时运行：

| 任务 | 内容 |
| --- | --- |
| Quality | 版本一致性、vendor 校验、锁文件校验、ruff、mypy、`node --check`、PR 目录版本 bump 检查 |
| Test (Python 3.11 / 3.12 / 3.13 / 3.14) | 核心测试矩阵（3.12 收集覆盖率） |
| Desktop GUI shard 1–4 | PySide6 离屏 GUI 测试（按文件分片、单文件超时） |
| Coverage gate | 合并核心与 GUI 覆盖率，要求 ≥ 85% |
| Minimum dependency matrix | 验证声明依赖下界 |

CI 以 Windows 为主要支持平台（桌面应用与安装包均为 Windows 目标）；macOS / Linux 上的核心 CLI 与 API 属于尽力兼容范围，未纳入阻断式 CI。所有 Actions 均固定到 commit SHA；Dependabot 每周更新 GitHub Actions 与 Python 依赖。

## 4. 代码约定

- 使用类型标注与 `from __future__ import annotations`；避免隐式全局状态，缓存集中在服务/容器。
- 扫描器必须**只读**：不得修改、移动或删除用户模型文件。
- 用户可见文案保持中文；颜色走主题令牌（`desktop/theme.py`），不要在页面中硬编码颜色。
- 桌面 UI 样式默认浅色暖色，同时保证深色主题可读；新增动画遵循 `desktop/motion.py` 的动效开关与系统减少动画偏好。
- 错误信息面向用户给出可操作的中文说明；不得在日志、界面、导出中暴露密钥、令牌或完整本机路径。
- 提交使用 Conventional Commits（见 [`BRANCHING.md`](BRANCHING.md)）；一个提交只做一件事。

## 5. 模型目录维护

1. 编辑 `src/local_ai_hub/data/model_catalog.json`：递增 `version`、更新 `updated_at` 并在 `changelog` 追加一条记录。
2. 按现有条目新增模型对象，填写合法 `category`、`runtime`、`tier_tags`、`release`（`YYYY-MM`）、`source_url`（可核验的 HTTPS 来源）等字段。
3. 需要 `local_match` 时确保匹配模式具体且可命中；不要编造上游链接或把本机路径写进目录。
4. 更新 `tiers.json` 首选（如需要）；运行 `pytest -q` 与 `scripts/check_catalog_bump.py`。
5. 在线目录发布使用 `scripts/publish_catalog.py`（先 `--dry-run`），需要配置的管理凭据只存在本机环境变量。

## 6. 发布流程

正式发布由本地签名构建流程完成，GitHub Actions 的 `release.yml`（Build Artifacts）只负责手动构建并上传 sdist / wheel 工件，不会创建 Release。

1. **版本一致性**：同步更新 `pyproject.toml`、`src/local_ai_hub/config.py` 的 `APP_VERSION`、`LocalAIHub.version.txt` 与 `uv.lock` 中的本地包版本；运行：
   ```powershell
   python scripts\check_version.py vX.Y.Z
   ```
2. **更新日志**：在 `CHANGELOG.md` 写入该版本变更；用户可见文案保持中文。
3. **构建桌面端**：
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1
   powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1
   ```
   得到 `dist\LocalAIHub-Setup-X.Y.Z.exe`。
4. **生成签名资产**：使用本地 `secrets/release_ed25519.key`（已 gitignore，绝不提交）调用 `scripts/release_security.py make-release-assets`，输出安装包、`.sha256`、`.sig`、`.integrity.json`、`.integrity.json.sig`、`.pubkey`、`latest.json`、`latest.json.sig` 与信任快照等资产。
5. **验证**：`release_security.py verify-file` / `verify-manifest`；在隔离目录安装并运行 `LocalAIHub.exe --security-status` 与 `--smoke-test`。
6. **发布**：在 `main` 上打标签并推送 `git tag vX.Y.Z && git push origin vX.Y.Z`；使用 `gh release create` 上传全部资产并核对 SHA-256；如启用 Supabase 更新源，运行 `scripts/publish_release.py` 更新 `app_release`，并清理旧版本 Release / tag / 失效资产。
7. **发布后**：确认 `latest.json`、Release 资产、README 下载与校验值、CI 与安装包校验和全部一致；记录到 `CHANGELOG.md` 与内部协作记录。

签名密钥与安全构建细节见 [`SECURITY.md`](../SECURITY.md)；用户下载与安装说明见 [`USER_GUIDE.md`](USER_GUIDE.md)。

## 7. 文档维护

- 修改功能、入口、数据路径或发布流程时同步更新 README 与对应主题文档，避免旧版本日志直接堆进用户指南。
- 公开文档禁止出现真实用户名、本机绝对路径、Supabase 项目 ref、密钥或令牌。
- 文档索引见 [`README.md`](README.md)（docs 目录索引）。