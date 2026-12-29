# 技能管理体系

> **历史参考文档**：本文部分路径沿用早期 `app/` 目录结构；当前技能加载实现位于 `src/local_ai_hub/lifecycle/services/skill_registry.py`，桌面入口在专业模式「技能管理」页。其他架构信息请以 [`ARCHITECTURE.md`](ARCHITECTURE.md) 为准。

Local AI Hub 采用「清单驱动 + 目录约定 + 运行期可开关」的轻量技能体系，UI/UX Pro Max 是首个完整纳入的技能。

## 1. 体系组成

| 层 | 位置 | 职责 |
| --- | --- | --- |
| 清单层 | `skills/registry.json` + `registry.schema.json` | 唯一真实来源，登记技能元数据、文档索引、能力、检索入口、完整性校验 |
| 资产层 | `skills/<skill-id>/` | 技能完整离线副本（文档、数据、脚本、许可证、来源证明） |
| 服务层 | `app/services/skill_registry.py` | 加载/校验清单、启停状态持久化、文档读取、检索脚本调用（带超时与参数白名单） |
| 接口层 | `/api/skills*` | 技能列表、详情、文档、在线检索、启停开关 |
| 界面层 | 「技能中心」页面 | 查看规范/架构文档、数据集统计、实时检索设计知识 |

## 2. 已纳入技能：UI/UX Pro Max v2.15.0

来源 `nextlevelbuilder/ui-ux-pro-max-skill`（MIT），固定提交 `a998fdd65285114bf17fd79e608201307db60550`，完整副本位于 `skills/ui-ux-pro-max/`，未修改任何上游文件。

### 它提供的规范与文档

- **技能主文档** `SKILL.md`：10 级优先级的规则体系（无障碍 → 触控交互 → 性能 → 风格 → 响应式 → 字体色彩 → 动效 → 表单反馈 → 导航 → 图表）、查询契约、设计系统生成工作流。
- **UX 准则速查** `references/quick-reference.md`：141 条 UX 准则（含反模式与理由）。
- **专业交付细则** `references/pro-rules.md`：图标纪律、交互反馈、深浅色对比度、安全区域与交付前检查清单。
- **功能架构说明** `UPSTREAM_README.zh.md` + `docs/`：设计系统生成流程、194 条行业推理规则、持久化模式（Master + Pages 覆盖）、设计刻度（variance/motion/density）、令牌导出。
- **可检索知识库** `data/`：89 种风格、194 套配色、74 组字体、141 条 UX、105 个图标、20 组动效、25 种图表、1934 个 Google Fonts、23 个技术栈指南。
- **可执行引擎** `scripts/search.py`：BM25 + 规则推理，支持 `--design-system`、`--domain`、`--stack`、`--persist`、`--tokens css|dtcg`、`--preview`。

### 本项目的落实

1. 运行 `--design-system --persist --preview --tokens css` 生成 `design-system/local-ai-hub/MASTER.md`、`tokens.css`、`tokens.json`、`preview.html`。
2. 以 `MASTER.md` 为视觉唯一真实来源，把设计令牌接入 `web/css/tokens.css`。
3. 前端严格遵守：SVG 图标（不用 emoji）、44×44px 最小点击目标、`cursor: pointer`、200ms 色彩过渡、`focus-visible` 焦点环、`prefers-reduced-motion`、语义化 ARIA、深色主题对比度 ≥ 7:1。
4. 交付前按 `pro-rules.md` 检查清单逐项核对。

## 3. 运行期机制

- **启停状态**：`data/skill_state.json`（不提交），与清单的 `enabled` 合并，停用后 `/api/skills/{id}/search` 返回 409。
- **在线检索**：`POST /api/skills/{id}/search`，参数 `query`、`domain`、`stack`、`max_results`、`design_system`，由服务层校验后调用 `scripts/search.py`，超时 30 秒。
- **文档读取**：`GET /api/skills/{id}/docs/{doc_id}`，仅允许读取清单登记过的路径，防目录穿越。
- **完整性**：清单记录上游 commit、文件数、关键文件 SHA-256 前缀，`SkillRegistryService.verify()` 可供 CI 检查。

## 4. 扩展新技能

1. 将技能目录复制到 `skills/<id>/`（保持自包含，附 `LICENSE` 与 `PROVENANCE.json`）。
2. 在 `skills/registry.json` 追加条目，声明 `docs`、`capabilities`、可选 `search_script`。
3. 如果技能提供检索脚本，在 `search` 字段声明允许的 `domains`/`stacks` 与超时。
4. 重启应用即可在「技能中心」看到并管理，无需修改后端代码。