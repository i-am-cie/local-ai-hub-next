# 文档索引

本目录收纳 Local AI Hub 的用户、开发与子系统文档。建议先阅读仓库主页 [`README.md`](../README.md)，再按需进入以下主题。

## 入门与使用

| 文档 | 内容 |
| --- | --- |
| [`USER_GUIDE.md`](USER_GUIDE.md) | 安装、首次引导、双模式、模型管理、工作台、Agent、AI 漫剧、反馈与云服务边界 |
| [`DESKTOP.md`](DESKTOP.md) | Windows 桌面端架构、命令行参数、数据目录、打包与构建 |
| [`USAGE.md`](USAGE.md) | CLI 与本地 HTTP 调试入口 |
| [`compatibility.md`](compatibility.md) | 系统、显卡、Python 与路径兼容性说明 |
| [`reliability.md`](reliability.md)、[`diagnostics-and-backup.md`](diagnostics-and-backup.md) | 单实例、日志、系统体检与备份恢复 |
| [`DEVELOPMENT.md`](DEVELOPMENT.md)、[`../CONTRIBUTING.md`](../CONTRIBUTING.md) | 开发环境、测试、门禁与发布流程 |
| [`../SECURITY.md`](../SECURITY.md)、[`../CODE_OF_CONDUCT.md`](../CODE_OF_CONDUCT.md) | 安全策略与社区行为准则 |

## 核心架构与扩展

| 文档 | 内容 |
| --- | --- |
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | 当前源码架构、服务层、数据目录、安全边界与扩展入口 |
| [`TRUST_SNAPSHOT.md`](TRUST_SNAPSHOT.md) | 签名可信快照格式与校验 |
| [`BRANCHING.md`](BRANCHING.md) | 分支模型与提交规范 |
| [`MCP.md`](MCP.md)、[`endpoints.md`](endpoints.md) | MCP 工具与自定义模型服务端点 |
| [`DRAMA.md`](DRAMA.md)、[`drama-architecture.md`](drama-architecture.md) | AI 漫剧系统与八阶段流水线 |
| [`AI_3D.md`](AI_3D.md) | AI 3D 建模：Blender bpy 真实执行、脚本白名单、审批与备份恢复 |
| [`OPEN_WEBUI.md`](OPEN_WEBUI.md) | Open WebUI 可选兼容前端接入与受保护本地桥接 |
| [`FEEDBACK.md`](FEEDBACK.md)、[`design/v0.22.0-feedback-center.md`](design/v0.22.0-feedback-center.md) | 反馈中心与数据边界 |
| [`CLOUD.md`](CLOUD.md)、[`CLOUD_READINESS.md`](CLOUD_READINESS.md) | 可选自托管云服务与扩展边界 |
| [`SUPABASE.md`](SUPABASE.md) | 在线模型目录与 Supabase 配置 |
| [`deployment-ownership.md`](deployment-ownership.md)、[`workbench-comfyui-stop.md`](workbench-comfyui-stop.md) | 部署任务所有权与 ComfyUI 启停说明 |

## 历史参考文档

以下文档产生于早期 Web 控制台阶段，目录结构、路径与部分命令已不适用于当前源码；保留用于了解设计演进，**当前架构以 [`ARCHITECTURE.md`](ARCHITECTURE.md) 为准**：

- [`LIFECYCLE_ARCHITECTURE.md`](LIFECYCLE_ARCHITECTURE.md)
- [`EXTENDING.md`](EXTENDING.md)
- [`SKILLS.md`](SKILLS.md)
- [`DESIGN_SYSTEM.md`](DESIGN_SYSTEM.md)
- [`research-amm-openwebui.md`](research-amm-openwebui.md)

## 维护约定

- 公开文档不写入真实用户名、本机绝对路径、Supabase 项目 ref、密钥或令牌。
- 功能、入口、数据路径或发布方式变化时，同步更新对应文档与 [`USER_GUIDE.md`](USER_GUIDE.md) / [`DEVELOPMENT.md`](DEVELOPMENT.md)。
- 不在用户指南中堆叠逐版本流水账；版本变更记录在 [`../CHANGELOG.md`](../CHANGELOG.md)。