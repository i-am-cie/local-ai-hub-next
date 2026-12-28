# Git 分支管理与提交规范

本项目自初始化起即遵循轻量 Git Flow，保证频繁迭代时历史清晰、可回滚、可审计。

## 1. 长期分支

| 分支 | 用途 | 保护规则 |
| --- | --- | --- |
| `main` | 稳定发布分支，仅包含已验证可发布的里程碑 | 禁止直接提交；只接受 `release/*`、`hotfix/*` 的 `--no-ff` 合并；每次合并打语义化版本 tag（如 `v0.1.0`） |
| `develop` | 日常集成分支，所有功能在此汇合 | 禁止直接提交；只接受 `feature/*`、`fix/*`、`release/*`、`hotfix/*` 的 `--no-ff` 合并 |

## 2. 短期工作分支

命名格式：`<type>/<scope>-<short-desc>`，示例：

- `feature/hardware-detection`：硬件检测模块
- `feature/deploy-engine`：一键部署管线
- `feature/mcp-server`：MCP 能力
- `fix/ollama-port-conflict`：缺陷修复
- `release/v0.2.0`：发布准备（仅允许文档、版本号、构建配置改动）
- `hotfix/v0.2.1`：线上紧急修复（从 `main` 切出，修复后同时合并回 `main` 与 `develop`）

## 3. 标准工作流

```bash
# 1) 从 develop 切出功能分支
git switch develop
git switch -c feature/xxx

# 2) 小步提交（Conventional Commits）
git add <files>
git commit -m "feat(deploy): add staged deployment pipeline"

# 3) 合并回 develop（保留分支拓扑，便于回溯）
git switch develop
git merge --no-ff feature/xxx -m "merge: feature/xxx"
git branch -d feature/xxx

# 4) 发布：release 分支验证 → 合并 main 并打 tag → 回流 develop
git switch -c release/v0.1.0 develop
git switch main
git merge --no-ff release/v0.1.0 -m "release: v0.1.0"
git tag -a v0.1.0 -m "Local AI Hub v0.1.0"
git switch develop
git merge --no-ff main -m "chore: sync main back to develop"
git branch -d release/v0.1.0
```

## 4. 提交信息规范（Conventional Commits）

`<type>(<scope>): <subject>`

| type | 含义 |
| --- | --- |
| `feat` | 新功能 / 新模块 |
| `fix` | 缺陷修复 |
| `docs` | 文档 |
| `refactor` | 不改变行为的重构 |
| `test` | 测试 |
| `chore` | 构建、依赖、脚手架、版本发布 |
| `style` | 代码格式（不影响逻辑） |
| `perf` | 性能优化 |

常用 scope：`core`（硬件/目录/推荐）、`deploy`（部署引擎）、`discovery`（第三方扫描）、`workbench`（工作台）、`mcp`、`assistant`（自然语言管控）、`skills`（技能体系）、`desktop`（原生桌面）、`ui`（旧版前端）、`api`、`docs`、`release`。

## 5. 扩展接口约定

- 新增模型直接扩展 `app/data/model_catalog.json`；新增运行时、扫描器、MCP 工具、技能与前端页面分别通过 `RuntimeAdapter`（`app/deploy/adapters/`）、`DiscoveryService`（`app/services/discovery.py`）、`ToolRegistry`（`app/services/tools.py`）、`skills/registry.json` 与 `web/js/app.js` 路由表接入，不修改核心流程分支；详见 [`EXTENDING.md`](EXTENDING.md)。
- 任何破坏兼容性的接口变更需在 `docs/CHANGELOG.md` 记录，并在 PR/合并说明中标注 `BREAKING CHANGE`。
- 功能分支必须自带测试（`tests/`）与必要文档，方可合入 `develop`。