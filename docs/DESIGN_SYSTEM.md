# Local AI Hub 设计系统与 UI/UX 规范落地

> **v0.18.0 更新说明**：原生桌面端（PySide6）已改用原创暖色设计系统，以 `src/local_ai_hub/desktop/theme.py` 为唯一令牌与 QSS 来源（默认浅色，浅色暖米白 / 深色暖炭分层，无霓虹绿）；本文档下方记录的是早期 Web 端 UI/UX Pro Max 母版与历史设计依据，原生桌面端不再使用其深色 OLED / 霓虹绿配色。若两者冲突，以 `theme.py` 与 `docs/DEVELOPMENT.md` 的 v0.18.0 章节为准。

> 本项目的界面设计完全由 `skills/ui-ux-pro-max`（UI/UX Pro Max v2.15.0）驱动。
> 设计系统母版位于 [`design-system/local-ai-hub/MASTER.md`](../design-system/local-ai-hub/MASTER.md)，
> 构建任何页面前先读母版；如存在 `design-system/local-ai-hub/pages/<page>.md`，其规则优先。

## 1. 生成方式（可复现）

```powershell
cd skills/ui-ux-pro-max
python scripts/search.py "local AI model deployment dashboard developer tool dark futuristic" `
  --design-system --persist --preview --tokens css `
  --variance 5 --motion 3 --density 8 -p "Local AI Hub" `
  --output-dir "<project-root>"
```

产物：

| 文件 | 作用 |
| --- | --- |
| `design-system/local-ai-hub/MASTER.md` | 设计系统母版（Source of Truth） |
| `design-system/local-ai-hub/tokens.css` | 语义化 CSS 变量（已同步至 `web/css/tokens.css`） |
| `design-system/local-ai-hub/tokens.json` | W3C DTCG 设计令牌 |
| `design-system/local-ai-hub/preview.html` | 设计系统静态预览页 |

## 2. 结论摘要（来自 UI/UX Pro Max）

- **产品类别**：Developer Tool / IDE
- **视觉风格**：Dark Mode (OLED) — 低光、高对比、深黑/午夜蓝、护眼、省电；关键效果为极轻发光与清晰可见的焦点
- **色彩**：背景 `#0F172A`，卡片 `#1B2336`，正文 `#F8FAFC`，弱化文字 `#94A3B8`，边框 `#475569`，强调/CTA 运行绿 `#22C55E`，危险 `#EF4444`
- **字体**：标题 `JetBrains Mono`（等宽、工程感），正文 `IBM Plex Sans`；离线回退 `Cascadia Code/Consolas` 与 `Segoe UI/微软雅黑`
- **密度刻度 8/10（Dense / Dashboard）**：`--space-xs 2px → --space-3xl 32px`
- **动效刻度 3/10（Subtle）**：只做 150–250ms 的颜色/透明度/轻微位移反馈，滚动进入淡入 300ms，尊重 `prefers-reduced-motion`
- **页面模式**：App Shell — 侧边导航 + 过滤/搜索工具栏 + 状态 KPI 条 + 主数据区 + 详情抽屉
- **反模式（禁止）**：浅色默认、emoji 当图标、可点击元素缺 `cursor:pointer`、会抖动的 hover 缩放、低对比文本、0ms 状态突变、不可见焦点环

## 3. 规则优先级到界面的映射

| 优先级 | 规范要求 | Local AI Hub 的落实 |
| --- | --- | --- |
| 1 无障碍 | 对比度 4.5:1、键盘可达、ARIA 标签 | 正文/背景对比 ≥ 10:1；所有交互元素可 Tab 聚焦并有 `:focus-visible` 2px 高亮环；图标按钮带 `aria-label`；状态不只靠颜色（同时有文字/图标） |
| 2 触控与交互 | 最小点击区、即时反馈、加载态 | 按钮/导航项最小高度 44px；所有按钮有 hover/active/disabled 三态与 180ms 过渡；部署/生成均有进度反馈与骨架态 |
| 3 性能 | 避免布局偏移、按需加载 | 纯原生 ES Modules 无构建依赖；列表骨架占位；轮询仅在当前页面可见时运行；静态资源本地托管 |
| 4 风格一致 | 统一图标族、语义化令牌 | 全部图标使用内联 Lucide 风格 SVG（统一 24×24 viewBox、1.8 描边），颜色只引用 CSS 变量 |
| 5 响应式 | 移动优先、无横向滚动 | 侧栏在 < 960px 折叠为顶部抽屉；网格 `auto-fill minmax()`；375/768/1024/1440 验证 |
| 6 字体与色彩 | 语义令牌、16px 基准 | 令牌全部来自 `tokens.css`；正文 14–16px，标题等宽字体，行高 1.5–1.6 |
| 7 动效 | 有意义的过渡、可减弱 | 200ms ease 过渡；`@media (prefers-reduced-motion: reduce)` 关闭非必要动画 |
| 8 表单与反馈 | 可见标签、就近报错、渐进披露 | 所有输入有 `<label>` 与帮助文本；错误在字段下方展示并 `aria-live` 提示；简单模式只显示必要字段，专业模式逐级展开 |
| 9 导航 | 可预测、深链接 | Hash 路由（`#/dashboard` 等），刷新保持页面；简单/专业模式切换保留上下文 |
| 10 图表与数据 | 图例、可访问配色 | 显存/内存/磁盘条同时显示数值与文字标签；不使用仅靠颜色区分的状态 |

## 4. 交互逻辑（核心流程）

1. **首次打开 → 总览**：自动展示硬件体检结果（GPU/显存/内存/磁盘），一句话给出「你的设备适合什么」。
2. **模型库**：品类筛选 → 模型卡片（适配徽章：极佳 / 可用 / 吃紧 / 不足）→ 详情抽屉 → 「一键部署」。
3. **一键确认部署**：确认弹窗展示「下载 → 环境 → 依赖 → 启动 → 验证」阶段预览与预计占用 → 确认后跳转部署中心，实时展示阶段时间线与日志。
4. **工作台**：选择已部署/已接入模型 → 简单模式只有输入框与一个主按钮 → 专业模式展开参数面板与系统提示词等。
5. **本地发现**：一键扫描 Ollama / HuggingFace 缓存 / ComfyUI / LM Studio / GGUF 目录 / 本地服务端口 → 「接入」进入统一模型库。
6. **AI 助手 / MCP**：用自然语言或任意 MCP 代理管理部署、启停、扫描、推理；每次工具调用以时间线展示。

## 5. 双模式（简单 / 专业）

| 能力 | 简单模式（默认） | 专业模式 |
| --- | --- | --- |
| 导航 | 总览、模型库、部署、工作台、设置（基础） | 全部页面：+ 本地发现、技能中心、AI 助手、MCP、高级设置 |
| 工作台表单 | 仅提示词 + 主按钮 | 暴露温度、种子、尺寸、步数、CFG、负面提示词、系统提示词等 |
| 设置页 | 仅模式切换与关于 | 独立功能开关（高级参数、部署日志、MCP 写权限、自然语言管控、实验性模型、自定义扫描目录等） |
| 后端约束 | 高级参数会被服务端裁剪 | 按开关逐项开放 |

## 6. 交付前检查清单（按 pro-rules.md）

- [x] 无 emoji 作为结构图标，全部使用统一 SVG 图标族
- [x] 所有可点击元素 `cursor: pointer`，hover/active 反馈 180ms，不产生布局抖动
- [x] 深色主题正文对比度 ≥ 4.5:1（主文本 ≥ 10:1）；边框与交互状态可辨
- [x] `:focus-visible` 焦点环清晰可见，键盘可完成主要流程
- [x] `prefers-reduced-motion` 生效；无自动轮播
- [x] 表单有可见 label、帮助文本与就近错误提示
- [x] 触控目标 ≥ 44px；375px 宽度无横向滚动
- [x] 模态框使用遮罩 + `role="dialog"` + `aria-modal` + Esc 关闭 + 焦点回收
- [x] 状态同时用文字/图标表达，不只依赖颜色