# 用户反馈入口

感谢你使用 Local AI Hub。反馈前请先确认你已经读过 [`USAGE.md`](USAGE.md) 的故障排查章节。

## 1. GitHub Issues（推荐）

以下入口可直接使用：

- Bug 报告：<https://github.com/i-am-cie/local-ai-hub-next/issues/new?template=bug_report.yml>
- 功能建议：<https://github.com/i-am-cie/local-ai-hub-next/issues/new?template=feature_request.yml>
- 全部模板：<https://github.com/i-am-cie/local-ai-hub-next/issues/new/choose>

**Bug 报告请尽量附带：**

1. 操作系统、Python 版本、GPU 型号与显存/内存（`local-ai-hub doctor --json` 的输出，注意把主机名、用户名、绝对路径脱敏）；
2. 模型目录版本（`local-ai-hub models --json` 第一行 `catalog_version` / `catalog_updated_at`）或 `catalog/status` 返回；
3. 复现步骤与期望结果；
4. 相关日志或截图（深色主题）。
5. 若是模型推荐/拟合问题，附 `local-ai-hub tiers --tier <档位> --json` 的脱敏片段。

## 2. 提交 Pull Request

- 先开 Issue 对齐范围，再提交 PR；
- 遵循 [`.github/PULL_REQUEST_TEMPLATE.md`](../.github/PULL_REQUEST_TEMPLATE.md)；
- 本地通过 `ruff check .`、`ruff format --check .`、`mypy`、`node --check src/local_ai_hub/static/app.js` 与 `pytest -q`（与 CI 命令一致）；
- 新增/修改模型条目时附上可核验的 `source_url`，不要编造发布日期、体积或许可证。

## 3. 不使用 GitHub 的反馈方式

把 `local-ai-hub export --scan --output plan.json` 的默认脱敏输出、问题描述与截图发给项目维护者。导出已自动把 `hardware.hostname` 置空，并把任意盘符、任意挂载点 POSIX 路径、UNC 路径以及 `llama_cpp_dir / comfyui_roots / tools_root / disk_mount / mount` 等字段替换为 basename；分享前仍请确认并删除：

- `.local-ai-hub/settings.json` 中的任何 key（不会出现在导出中）；
- 截图或其他附件里可能出现的用户名、绝对路径；
- 任何 `SUPABASE_SERVICE_ROLE_KEY` 或 `anon_key`。

## 4. 反馈模板（可直接复制）

```text
【环境】Windows 11 / Python 3.12 / RTX 5060 Laptop 8GB / 16GB RAM
【版本】Local AI Hub <版本号，以 `local-ai-hub --version` 为准，如 v0.12.8>，模型目录 v11（2026-12-18）
【入口】控制台 / CLI / HTTP API / Supabase 同步
【现象】选择「吃力」档位时，图像品类首选是 ...
【期望】...
【复现步骤】1. ... 2. ... 3. ...
【附加信息】已脱敏的 doctor/tiers/status 输出
```

## 5. 模型时效性纠错

如果你发现某个模型已发布更新版本（新量化、新许可证、新权重、旧条目体积写错），欢迎直接提 Issue 或 PR 更新 `src/local_ai_hub/data/model_catalog.json`，提高 `version` 并运行 `python scripts/publish_catalog.py` 推送到 Supabase。目录是活数据——更新它不需要发新版应用。