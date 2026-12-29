# 项目技能管理体系（Skill Registry）

`skills/` 是 Local AI Hub 的项目级技能库，所有设计规范、领域知识与可执行技能都在此登记、被后端 `SkillRegistryService` 加载，并通过 `/api/skills*` 暴露到应用内「技能中心」。

## 目录结构

```
skills/
├── registry.json              # 唯一真实来源：技能清单、入口、能力、完整性信息
├── registry.schema.json       # 清单 JSON Schema（供校验与 IDE 提示）
├── README.md                  # 本文件
└── ui-ux-pro-max/             # 已登记技能 #1：UI/UX Pro Max v2.15.0（完整离线副本）
    ├── SKILL.md               # 技能主文档（工作流、规则优先级、查询契约）
    ├── references/            # quick-reference.md（141 条 UX 准则）、pro-rules.md
    ├── data/                  # 13 个 CSV 知识库 + 23 个技术栈 CSV
    ├── scripts/               # search.py / core.py / design_system.py 等检索与生成引擎
    ├── templates/             # 上游平台模板
    ├── docs/                  # 上游安装与说明文档
    ├── skill.json             # 上游技能元数据
    ├── LICENSE.upstream       # 上游 MIT 许可证
    ├── UPSTREAM_README.zh.md  # 上游中文 README（功能架构说明）
    └── PROVENANCE.json        # 来源、提交号与同步记录
```

## 技能如何被项目使用

1. **注册**：在 `skills/registry.json` 的 `skills[]` 中增加条目（`id`、`version`、`path`、`docs`、`capabilities`、`search` 等）。
2. **加载**：`src/local_ai_hub/lifecycle/services/skill_registry.py` 读取清单与运行期启用状态文件（默认位于用户数据目录），校验路径与文档存在性。
3. **调用**：后端 `SkillRegistryService.search()` 以子进程方式运行技能声明的 `search_script`（如 `ui-ux-pro-max/scripts/search.py`），带超时、参数白名单与结果上限。
4. **呈现**：桌面应用专业模式「技能管理」页展示技能卡片、数据集统计、文档阅读器与在线检索；「设置」中的功能开关可以整体停用某个技能。

## 已登记技能

| ID | 名称 | 版本 | 用途 | 入口 |
| --- | --- | --- | --- | --- |
| `ui-ux-pro-max` | UI/UX Pro Max | 2.15.0 | 设计智能：设计系统生成、风格/配色/字体/UX 准则/图标/图表/动效/技术栈检索 | `skills/ui-ux-pro-max/SKILL.md` |

### UI/UX Pro Max 在本项目中的落地位置

- 设计系统母版：`design-system/local-ai-hub/MASTER.md`（本项目的 Source of Truth）
- 设计令牌：`design-system/local-ai-hub/tokens.css` / `tokens.json`；桌面端主题令牌实现见 `src/local_ai_hub/desktop/theme.py`
- 设计说明：`docs/DESIGN_SYSTEM.md`
- 界面实现：`src/local_ai_hub/desktop/`（PySide6 原生桌面，浅色暖色默认 + 深色主题，符合 pro-rules 交付检查清单）

## 新增技能（扩展）

```jsonc
{
  "id": "my-skill",
  "name": "My Skill",
  "version": "1.0.0",
  "path": "my-skill",
  "enabled": true,
  "entrypoints": { "skill_doc": "my-skill/SKILL.md" },
  "docs": [{ "id": "skill", "title": "SKILL.md", "path": "my-skill/SKILL.md" }],
  "capabilities": ["..."],
  "source": { "type": "local", "license": "MIT" }
}
```

放入 `skills/my-skill/` 目录并在 `registry.json` 登记即可，无需改动后端代码。