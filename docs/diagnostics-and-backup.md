# 系统体检与配置备份恢复（Diagnostics & Backup）

本模块提供两项闭环能力：

1. **系统体检**：对硬件/加速器、Python 运行时、外部依赖、本地端口、数据目录、配置与数据库完整性、最近错误日志、最近失败部署做结构化检查，每个非正常项都附带可执行的中文修复建议。
2. **配置与模型登记备份**：导出设置段与模型登记记录（默认脱敏），校验备份文件，按「合并恢复」方式安全导入；写入前自动快照现有配置与数据库，非法/损坏备份不会改动现有数据。

## 1. 体检检查项

`DiagnosticsService(container).run(refresh=False, quick=False)` 返回结构化报告：

```json
{
  "generated_at": "2026-12-21T10:00:00+00:00",
  "version": "0.4.0",
  "overall": "ok | warn | error",
  "counts": {"ok": 0, "warn": 0, "error": 0, "info": 0},
  "checks": [
    {"id": "hardware", "title": "硬件与加速器兼容", "category": "硬件",
     "status": "ok | warn | error | info", "summary": "一句话结论",
     "detail": "补充细节", "hint": "修复建议", "data": {}}
  ],
  "logs": {"files": [], "error_lines": 0, "entries": []}
}
```

| 检查 id | 类别 | 覆盖内容 |
| --- | --- | --- |
| `hardware` | 硬件 | OS/CPU/内存/GPU 加速器兼容（复用硬件画像的 `compatibility/label/why`）、数据目录所在磁盘剩余空间（<20 GB 告警，<5 GB 阻塞） |
| `python` | 运行时 | Python 版本 ≥ 3.11、解释器路径、是否误把打包程序 `.exe` 当 Python、兼容解释器候选来源 |
| `toolchain` | 外部依赖 | Git / ffmpeg / Ollama / ComfyUI 就绪状态；ComfyUI 状态只读查询，不启动/停止进程；`quick` 模式跳过 |
| `ports` | 网络端口 | 配置的 ComfyUI 端口、8765（MCP 桥）、11434（Ollama）、8080、8081 本地 bind 探测；不 kill 任何进程 |
| `data_dir` | 数据 | 目录存在性、临时文件可写探测、磁盘余量、关键文件（settings.json / 数据库）是否缺失 |
| `config` | 配置 | settings.json 可解析、`.corrupt-*` 损坏备份提醒、模型目录校验、SQLite 只读连接 `PRAGMA integrity_check`、缓存 JSON 可解析性 |
| `logs` | 日志 | `logs/` 下 `*.log`、`desktop-crash.log`、`startup-error.txt`、`launcher-error.txt` 尾部摘要；日志缺失判 info |
| `deployments` | 部署 | 最近 20 次部署中状态为 `failed` 的任务，提示查看部署日志 |

容错原则：任一探测抛异常只把该检查降级为 `error` 并写明异常，不影响整体报告；子进程/套接字探测均使用短超时，`quick=True` 跳过耗时探测。

## 2. CLI 用法

```bash
# 完整体检（人类可读，逐项 ✓/⚠/✗/ℹ 与建议）
.\.venv\Scripts\python.exe -m local_ai_hub.cli diagnose

# 快速模式：跳过外部依赖等耗时探测
.\.venv\Scripts\python.exe -m local_ai_hub.cli diagnose --quick

# JSON 输出；存在 warn/error 时退出码非 0（便于脚本/CI）
.\.venv\Scripts\python.exe -m local_ai_hub.cli diagnose --json --fail-on-warn

# 导出备份（默认脱敏），输出到文件
.\.venv\Scripts\python.exe -m local_ai_hub.cli backup export --output backup.json

# 导出未脱敏备份（含密钥与绝对路径，仅在可信环境使用）
.\.venv\Scripts\python.exe -m local_ai_hub.cli backup export --raw --output backup-full.json

# 只校验备份文件，不写入；非法备份退出码 1
.\.venv\Scripts\python.exe -m local_ai_hub.cli backup validate --input backup.json

# 预览导入（校验 + 变更摘要，不写任何文件）
.\.venv\Scripts\python.exe -m local_ai_hub.cli backup import --input backup.json --dry-run

# 正式导入：写入前自动快照配置与数据库
.\.venv\Scripts\python.exe -m local_ai_hub.cli backup import --input backup.json
```

`--data-dir` 在子命令前后均可使用，与既有子命令一致。

## 3. REST API

路由模块：`local_ai_hub.lifecycle.api.routes_diagnostics`，模块级 `router = APIRouter()`，路径不带 `/api` 前缀（由应用挂载时统一加前缀）。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/diagnostics?refresh=false&quick=false` | 完整体检报告 |
| GET | `/diagnostics/summary?quick=false` | 轻量概览：总体状态、计数、逐项一句话摘要 |
| POST | `/backup/export` | 导出备份；请求体 `{"redact": true, "download": false}`（v0.25.0 起由 GET 改为 POST，旧的 `GET /backup/export?...` 已移除）；`download=true` 时带 `Content-Disposition` 附件头 |
| POST | `/backup/validate` | body 为备份对象，返回 `{valid, errors, warnings, summary}` |
| POST | `/backup/import?dry_run=false` | 校验并导入；非法备份返回 HTTP 400 + 中文 `detail` |
| GET | `/backup/info` | 现有恢复快照目录与最近备份列表 |

## 4. 备份格式

```json
{
  "schema_version": 1,
  "kind": "local-ai-hub-backup",
  "app_version": "0.4.0",
  "exported_at": "2026-12-21T10:00:00+00:00",
  "redacted": true,
  "settings": { "...": "已知配置段" },
  "model_records": [
    {"uid": "...", "name": "...", "model_id": "...", "category": "text",
     "source": "managed", "runtime": "ollama", "runtime_model": "...",
     "status": "installed", "endpoint": "", "port": 0, "install_path": "model.gguf",
     "size_gb": 4.0, "metadata": {}}
  ],
  "skills": [{"id": "...", "name": "...", "enabled": true}],
  "meta": {"records": 1, "skills": 0, "redacted": true}
}
```

校验规则：根为对象；`kind` 匹配；`schema_version` 不高于当前支持版本；settings 只能包含已知段并通过 `SettingsService` 校验规则；记录为数组且 `uid` 为非空字符串；JSON 体积 ≤ 5 MB、记录数 ≤ 5000。

## 5. 脱敏与安全导入语义

**导出脱敏（默认）**：

- 密钥类键（`api_key` / `token` / `secret` / `password` / `access_key` / `auth_token` 等）的值置为 `***`（原值为空则留空）。
- 本地路径类键（`models_dir` / `comfyui_dir` / `install_path` / `python_exe`）只保留文件名。
- `--raw` / `redact=false` 导出未脱敏内容，仅限可信环境与迁移场景。

**导入恢复（合并、不删除）**：

- 先做完整校验；非法备份抛 `BackupError`（中文消息），**完全不改动现有数据**。
- 写入前在 `<data_dir>/backups/<时间戳>/` 快照当前 `settings.json`、SQLite 数据库及 WAL/SHM 侧车；快照目录不可写时中止导入。
- settings 按段/键深度合并并再经校验；脱敏占位值（空 / `***`）**不会**覆盖现有真实密钥，现有密钥保留。
- 模型登记按 `uid` upsert：存在则更新允许恢复的字段，不存在则新增；bundle 未包含的现有记录不删除。
- 恢复出的 `running` 记录不会直接复活进程：新记录或原记录非 `running` 时降级为 `installed`（来源为 discovered 时降级 `discovered`）。
- `dry_run=True` 只做校验与变更预览，不写任何文件。

## 6. 风险提示

- 备份不包含已下载的模型权重文件本身（只登记路径与元数据）；迁移到新机器后需重新下载或拷贝权重。
- 未脱敏备份可能包含 API 密钥与本机路径，请勿随意外传或提交到版本库。
- 数据库快照为导入前一刻的拷贝；如导入后出现异常，可从对应快照目录手动还原 settings 与数据库。

## 7. 测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests\test_cli.py tests\test_desktop.py `
  tests\lifecycle\test_onboarding_api.py tests\test_diagnostics_api.py `
  tests\test_diagnostics_desktop.py tests\lifecycle\test_diagnostics.py `
  tests\lifecycle\test_backup.py tests\test_cli_diagnostics.py
```

测试全部离线、数据落 `tmp_path`，不扫描真实用户盘；非法/损坏备份不改写现有数据有专门用例覆盖。
