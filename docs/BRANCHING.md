# Git 分支管理与提交规范

本项目采用**单主干 + 短生命周期分支**的轻量工作流：`main` 是唯一长期分支，始终可构建、可测试、可发布。

## 1. 分支模型

| 分支 | 用途 |
| --- | --- |
| `main` | 稳定主干；所有功能、修复、文档与发布都合入这里 |
| `feat/<scope>` | 新功能开发 |
| `fix/<scope>` | 缺陷修复 |
| `docs/<scope>` | 文档与仓库公开面维护 |
| `chore/<scope>` | 构建、依赖、CI、发布脚本 |
| `release/vX.Y.Z` | 仅用于发布前版本号与发布说明准备（可选，短生命周期） |

- 不设长期 `develop` 分支；旧历史分支完成后及时删除。
- 分支保持小而聚焦，合并后删除分支（GitHub 已开启合并后自动删除分支）。
- `main` 已启用保护规则：禁止删除、禁止非快进强推。

## 2. 提交信息

采用 Conventional Commits：`<type>(<scope>): <subject>`。

常用 `type`：`feat`、`fix`、`docs`、`test`、`refactor`、`perf`、`chore`、`ci`、`build`。

示例：

```text
feat(desktop): add model trial wizard results page
fix(lifecycle): release deployment lock after cancellation
docs(readme): refresh download and verification section
```

- 一个提交只做一件事；不要把生成产物、日志、缓存或个人信息路径提交进仓库。
- 目录数据变更（`src/local_ai_hub/data/model_catalog.json`）必须递增 `version` 并写入 `changelog`，CI 会运行 `scripts/check_catalog_bump.py` 检查。

## 3. 合并与发布

- 改动通过 Pull Request 或维护者本地验证后合入 `main`，合入前确保 CI 全绿（Quality、Python 测试矩阵、Desktop GUI 分片、Coverage gate、Min-deps）。
- 版本发布使用 `release/vX.Y.Z` 准备版本号与 `CHANGELOG.md`，在 `main` 上打 `vX.Y.Z` 标签并推送。
- 正式 Release 由本地签名构建流程上传完整安装包与校验资产，详见 [`DEVELOPMENT.md`](DEVELOPMENT.md)。
- 推送标签前必须通过 `scripts/check_version.py vX.Y.Z` 的版本一致性校验。