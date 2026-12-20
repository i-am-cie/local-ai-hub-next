# 打磨点审查报告（polish-audit）

- 项目：`D:\桌面\新建文件夹\github\my-project`（v0.6.0，PySide6 原生 Windows 桌面 + FastAPI/CLI 核心 + lifecycle 子系统）
- 审查日期：2026-12-20
- 审查方式：只读通读源码与配置；**未修改任何源码、配置或数据**，未运行会写入 `~/.local-ai-hub` 的命令。
- 背景目标：① 首启分步引导挑选/安装整套本地 AI 环境，并检测旧模型与工具；② 本地文本模型既能作为下游被 MCP 接入，也能作为上游接入 Blender / ComfyUI 等；③ 整体打磨。
- 分级：**P0** 阻断目标（主力模型在应用内用不起来 / 标称接入链路实际不通）；**P1** 目标覆盖缺口或口径割裂；**P2** 可打磨的体验与代码问题。
- 证据格式：`文件相对路径:行号`。所有结论均在源码中核对到行号；未在代码中确认的泛化问题不列。

## 结论速览

| 级别 | 数量 | 摘要 |
| --- | --- | --- |
| P0 | 3 | 工作台/管家对话只认 Ollama；Codex/Claude 协议硬伤；发现器不登记运行中的 llama-server |
| P1 | 4 | 无外部 MCP 接入；两套扫描器/两份目录口径割裂；模型用途解释仅在向导内；向导与 OpenAI 链路无测试 |
| P2 | 6 | 第三方死胡同启动按钮；空音频过滤；硬编码数量文案；重复 scandir 死代码；无拉起 llama-server 动作；向导缺 Blender 组件 |

---

## P0-1 工作台 / 管家对话只认 Ollama，OpenAI 兼容 llama-server（GGUF）无法在应用内对话

**问题**
应用内文本对话链路（工作台、智能管家）在服务层只接受 `runtime == "ollama"`；本机以 llama.cpp `llama-server` 跑起来的 OpenAI 兼容端点（用户实测 `127.0.0.1:8081`，模型 Qwen4-35B-A3B GGUF）被直接拒绝，且请求体只发 Ollama `/api/chat`，没有 `/v1/chat/completions` 分支。

**证据位置**
- `src/local_ai_hub/lifecycle/services/workbench.py:261-272`：`support()` 中 `wtype == "chat"` 仅 `runtime == "ollama"` 返回 `True, None`；`lmstudio / gguf / local-file / huggingface` 一律拒绝（270-271），其余运行时返回"当前运行时未提供文本对话接口"（272）。
- `src/local_ai_hub/lifecycle/services/workbench.py:349-397`：`_run_chat()` 端点默认 `http://127.0.0.1:11434`（350）；请求体为 Ollama 格式 `model/messages/stream/options`（393），`options.num_predict`（386）；`POST {endpoint}/api/chat`（395）；异常文案只提示 Ollama（397）。全文无 `/v1/chat/completions` 调用。
- `src/local_ai_hub/lifecycle/services/assistant.py:32-33`：`_chat_models()` 仅取工作台 `supported` 且类型为 chat 的模型；`139` 端点默认 `11434`；`182-189` 同样发 Ollama `/api/chat`；`43`、`49` 报错文案写死"不是 Ollama 文本模型 / 尚未检测到可用的本地文本模型"。
- `src/local_ai_hub/lifecycle/services/tools.py:544`：`chat_with_model` 工具描述标注"（Ollama 运行时）"。
- 工作台页面不可用卡片的启用建议也只写 Ollama：`src/local_ai_hub/desktop/pages/workbench.py:490-493`。

**影响**
用户本机主力文本模型（GGUF / llama-server）既不能在工作台对话，也不能担任智能管家大脑；目标②中"上游接入"所依赖的本地模型能力在应用内断链。即便用户已在外部把 llama-server 跑起来，应用内也无法发现或调用。

**建议修法**
1. `support()` 增加 OpenAI 兼容运行时（如 `llamacpp / gguf` 且带 `endpoint`）判为可对话；区分"裸权重文件"（仍需先加载）与"已提供兼容端点"（可直接对话）。
2. `_run_chat()` 按 runtime 分支：llama.cpp 走 `POST {endpoint}/v1/chat/completions`，请求体 `messages / temperature / max_tokens`，响应取 `choices[0].message.content`；保留 Ollama `/api/chat` 分支。`assistant.py` 复用同一套兼容调用。
3. 错误文案按协议区分 Ollama / OpenAI 兼容端点；设置层允许填写/探测本地文本服务地址。
4. 工作台不可用提示补一条"已用 llama-server / LM Studio 等提供兼容端点"的启用路径。

**工作量**
服务层 1–1.5 人日；配套测试 0.5 人日。

---

## P0-2 编程工具接入对 llama.cpp 存在两处协议硬伤：Codex 写死 Responses API，Claude Code 直连裸端点

**问题**
`coding_tools` 把本地文本模型写入 DSH / Claude Code / Codex / OpenClaw / OpenCode 配置。其中 DSH、OpenClaw 用 `openai-completions`、OpenCode 用 `@ai-sdk/openai-compatible`，可走 OpenAI 兼容；但 Codex 被硬编码为 Responses API，Claude Code 被直接指向裸 `server_url`，中间没有 Anthropic Messages ↔ OpenAI 翻译层。llama.cpp 通常只实现 `/v1/chat/completions`，不实现 Responses API，也不提供 Anthropic 端点。

**证据位置**
- `src/local_ai_hub/lifecycle/services/coding_tools.py:77-85`：`_normalize_server_url` 默认 `http://127.0.0.1:8081`；`291-295` `server_url()` 与 `openai_base_url()`（拼接 `/v1`）。
- `src/local_ai_hub/lifecycle/services/coding_tools.py:813-823`（Codex provider）：`'wire_api = "responses"'`（818），`"requires_openai_auth = false"`（819），`base_url = {openai_base_url}`（817）。
- `src/local_ai_hub/lifecycle/services/coding_tools.py:777-801`（Claude Code）：`ANTHROPIC_BASE_URL = self.server_url()`（783），并写 `ANTHROPIC_AUTH_TOKEN / ANTHROPIC_MODEL / ANTHROPIC_DEFAULT_*`（784-795）；配置中无任何代理/翻译地址，直连 llama.cpp 裸端口。
- 可走通的对照：DSH `openai-completions`（741）；OpenCode `@ai-sdk/openai-compatible`（839）；OpenClaw `openai-completions`（877）。
- `src/local_ai_hub/lifecycle/services/coding_tools.py:896-927`：`_write_launcher()` 只生成各编程 CLI 的启动 `.cmd`，不包含本地模型服务的拉起或协议代理。

**影响**
页面/接入流程标称"一键接入 Claude Code / Codex"，但按现有配置写入后，这两条链路在 llama.cpp 后端大概率握手失败；用户会误以为本地模型不可用。DSH/OpenClaw/OpenCode 三条路径可工作，问题集中在 Codex 与 Claude Code。

**建议修法**
1. Codex provider：`wire_api` 改为 `chat`（llama.cpp 兼容 chat completions），或在写入前探测服务是否支持 Responses API，不支持则回退 chat。
2. Claude Code：两条路线择一——(a) 内置/对接一个本地 Anthropic→OpenAI 翻译代理（类似 claude-code-router 思路），把 `ANTHROPIC_BASE_URL` 指向代理并在代理层转发到 llama.cpp；(b) 暂不自动写入 Claude Code，在 UI 明确标注"需搭配翻译层"并给出手动步骤，避免静默写出不可用配置。
3. 接入结果页区分"已接通（已探测端点）/ 仅写入配置 / 需要额外组件"，不要把所有工具标成同等可用。

**工作量**
Codex 协议回退 0.5 人日；Claude 翻译代理 2–3 人日（含选型、打包与连通性自检）。

---

## P0-3 发现器不登记运行中的 llama-server；松散 GGUF / local-file 记录 `endpoint=None`

**问题**
lifecycle 发现器只探测 Ollama（11434）与 ComfyUI（8188）；本机 8081 上已运行的 llama-server 不会被识别为带端点的文本模型。扫描出的 GGUF / 本地目录模型记录 `endpoint=None`，既不可对话，也无法被编程接入链路解析为可调用端点。

**证据位置**
- `src/local_ai_hub/lifecycle/services/discovery.py:280-363`：`_scan_ollama` 只探测 `http://127.0.0.1:11434/api/tags`（286）。
- `src/local_ai_hub/lifecycle/services/discovery.py:365-421`：`_scan_comfyui` 只探测 `http://127.0.0.1:8188/system_stats`（370）。
- `src/local_ai_hub/lifecycle/services/discovery.py:550-565`：松散 GGUF 记录 `runtime` 为 `lmstudio/gguf`，`endpoint: None`（559）；`577-592`：`local-file` 记录 `endpoint: None`（586）。
- `src/local_ai_hub/lifecycle/services/discovery.py:596-679`：`scan()` 汇总并 upsert 进统一 store，未对 8081 类 OpenAI 兼容服务做探测。
- 向导里另有一处 llama-server 探测，但只用于工具就绪状态、未回写模型端点：`src/local_ai_hub/lifecycle/services/onboarding.py:339-380`（探测 `{coding_tools.server_url 或 8081}/v1/models`，377）；blender-mcp 候选路径 `405-417`。

**影响**
即使工作台支持 OpenAI 端点（P0-1），发现层也给不出可调用的服务地址；用户已运行的 llama-server 在模型库/工作台里"不可见、不可用"。这是 P0-1 的下游断点。

**建议修法**
1. 发现器新增 llama-server 探测：读取 `coding_tools.server_url`（默认 8081），`GET /v1/models` 判定在线；把运行中模型登记为 `runtime="llamacpp"`、`endpoint=server_url`、`port=8081`、`runtime_model=<模型 id>`。
2. 复用 onboarding 339-380 的探测逻辑，避免两套端口/路径判断；与 Ollama 记录做去重归并。
3. 对本机已有 GGUF 目录，在记录上标注"裸权重，需经 llama-server 加载"，与已提供端点的记录区分展示。

**工作量**
1 人日（探测 + 入库 + 去重）。

---

## P1-1 没有外部 MCP server 接入能力：blender-mcp 只被检测，未被消费

**问题**
当前 MCP 侧只做"把本地能力暴露给外部 Agent"的 JSON-RPC server；没有"作为 MCP 客户端去连接外部 MCP server（如 blender-mcp）"的配置、注册或桥接代码。向导检测到 `D:/AItools/mcp/blender-mcp` 后，没有任何后续接入动作或使用入口。

**证据位置**
- `src/local_ai_hub/lifecycle/services/mcp.py:21-125`：`McpServer` 仅实现 `initialize / ping / tools/list / tools/call / resources / prompts`；`108-114` 调用本地注册表执行工具。
- `src/local_ai_hub/lifecycle/services/tools.py:147-575`：注册表全部为本地硬件/推荐/部署/启停/工作台/编程工具能力，无外部 server 代理项。
- `src/local_ai_hub/lifecycle/api/routes_mcp.py:40-53`：`/mcp/config` 只输出 `local-ai-hub` 一条 stdio 条目，无外部 server 列表。
- `src/local_ai_hub/desktop/pages/mcp.py:136-314`：MCP 页面工具清单全部来自本地注册表；`234` 文案区分只读/写操作，未提供外部 server 管理。
- 检测点：`src/local_ai_hub/lifecycle/services/onboarding.py:404-417`（blender-mcp 候选含 `D:/AItools/mcp/blender-mcp`）；`onboarding_guide.json:143-147` 仅作文字说明。

**影响**
目标②中"文本模型作为上游接入 Blender"以及"通过 MCP 接外部工具"在产品形态上不可达。向导把 blender-mcp 标为就绪，但用户在应用内找不到把它接进来的入口；外部 Agent 侧也无法经本平台中转调用 Blender。

**建议修法**
1. 新增外部 MCP server 管理：支持添加命令/路径/环境变量、启停、连通性自检；先覆盖 blender-mcp 一类 stdio server。
2. 明确双向定位：要么做本地管家→外部 MCP server 的调用桥接，要么把本地工具按需挂到外部代理；至少在 Blender 路线下给出 blender-mcp 配置示例与一键自检。
3. 向导检测到 blender-mcp 后，在对应路线组件里给出"已就绪 / 待接入"状态与入口，而不只是展示路径。

**工作量**
3–5 人日（取决于是否做双向 MCP 网关；单向上接 blender-mcp 约 2 人日）。

---

## P1-2 两套扫描器 + 两份模型目录，口径割裂，不同页面看到不同库存

**问题**
核心侧与 lifecycle 侧各有一套扫描逻辑，且各挂一份模型目录；两边目录条目、品类、来源口径不一致，扫描结果进入不同页面，仅在性能工具处做了有限合并。

**证据位置**
- 核心扫描：`src/local_ai_hub/scanner.py:583-589`（`scan_local`）、`775`（`match_catalog`）；`src/local_ai_hub/service.py:920-960`（`scan_local`）、`962-987`（`local_inventory`，对核心目录 `match_catalog`）、`898-918`（`_inventory_from_scan`）。
- lifecycle 扫描：`src/local_ai_hub/lifecycle/services/discovery.py:596-679`（`scan`，upsert 统一 store，`source="discovered"`，633-650）。
- 目录实测（只读解析 JSON）：
  - 核心 `src/local_ai_hub/data/model_catalog.json`：**29** 个，品类 `text 9 / image 3 / video 3 / 3d 4 / audio 5 / upscale 5`。
  - lifecycle `src/local_ai_hub/lifecycle/data/model_catalog.json`：**47** 个，品类 `text 32 / image 6 / video 5 / 3d 4`；`official 35 + community 12`。
  - 两份 ID 交集仅 **10**；核心有 audio/upscale 而 lifecycle 目录没有，lifecycle 文本目录远大于核心。
- 有限汇合点：`src/local_ai_hub/service.py:1087-1101`（`_lifecycle_extra_models`，注释称 "47-model lifecycle catalog"）、`1103-1107`（`_merged_catalog`），仅供性能/升级工具，不参与扫描命中与模型库展示。
- 页面分流：本机扫描页 `src/local_ai_hub/desktop/pages/scan.py:171-195` 走核心 `local_inventory`；模型库页 `src/local_ai_hub/desktop/pages/models.py:115-126` 走 lifecycle `engine.list_models` + `discovery.last_scan`。

**影响**
同一台机器在"本机扫描"和"模型库"命中的模型、推荐、计数可能不一致；用户容易困惑"为什么这边有、那边没有"，两套目录各自演进还会持续放大口径差。

**建议修法**
1. 收敛目录口径：一份主目录 + 渠道/来源字段（official/community/核心补充），废弃重复目录；扫描结果按模型指纹去重归并。
2. 过渡阶段在 UI 明确两套库存的来源与分工（如"核心目录用于方案推荐，模型库展示已接入资产"），避免重复计数与矛盾展示。
3. 统一品类枚举：补齐 audio/upscale 在 lifecycle 目录与过滤选项中的口径（见 P2-2）。

**工作量**
目录归并 2–3 人日；UI 来源标注 1 人日。

---

## P1-3 模型用途解释只存在于向导内，常规页面缺失

**问题**
"这个模型是干什么的"的注解（role / description / usage）只在向导检测流程中产出并展示；回到模型库、本机扫描等常规页面，卡片只显示名称、品类、状态、运行时、路径，不说明用途。

**证据位置**
- 向导注解：`src/local_ai_hub/lifecycle/services/onboarding.py:276-302`（`_annotate`：按 guide roles 匹配 `role/description/usage`，未匹配回退"待归类的本地权重"+ 通用说明，293-296）。
- 向导页面展示：`src/local_ai_hub/desktop/pages/onboarding.py:533-604`（检测列表）、`633-669`（`_asset_row`：role 徽章、description、usage、路径）。
- 模型库卡片无用途说明：`src/local_ai_hub/desktop/pages/models.py:333-400`（仅名称/品类/状态/运行时/路径/端点/note，357-372）。
- 本机扫描未归类表：`src/local_ai_hub/desktop/pages/scan.py:288-333`（列仅名称/类型/体积/路径）。

**影响**
目标①中"检测结果解释模型用途"在向导之外不成立；用户回到模型库看到一堆 GGUF / 目录名，无法判断哪个是对话模型、哪个是图像/视频/语音组件。

**建议修法**
1. 把 onboarding 的 role 注解逻辑复用为公共服务（匹配 `onboarding_guide.json` 的 roles 关键词表），models / scan 页面渲染时带上用途一行。
2. 未匹配项沿用向导的回退文案（"未在内置说明表中匹配到用途"），不要留空；组件类权重（编码器/VAE/LoRA）标注"配套组件，不单独运行"。
3. 注解结果随发现记录落库，避免每次进入页面重复匹配。

**工作量**
1–1.5 人日。

---

## P1-4 向导流程与 OpenAI/编程接入链路缺乏测试覆盖

**问题**
向导（状态机、自动启动、检测注解、路线规划、部署提交）在测试集中完全没有覆盖；工作台对话测试只断言 Ollama `/api/chat`；编程工具测试只校验写入了配置值，没有协议层或连通性校验。

**证据位置**
- 测试清单（`tests/`、`tests/lifecycle/`）：无 `test_onboarding.py`；对 `onboarding / Onboarding` 全文检索 0 命中。
- `tests/lifecycle/test_workbench.py:39-59`：`test_workbench_chat_calls_ollama_and_records_history` 断言 `http://127.0.0.1:11434/api/chat`；`76` 失败记录用例；`93/158/232/254/286/325` 覆盖图像、ComfyUI 状态与列表，无 OpenAI 兼容端点用例。
- `tests/lifecycle/test_coding_tools.py:128-187`：断言 DSH/Claude/Codex/OpenCode/OpenClaw 配置被写入（153-164、171、178），但未校验 wire_api 正确性、Claude 映射可用性或服务端协议兼容性。
- CI：`.github/workflows/ci.yml:69` `pytest --cov-fail-under=85`；`110`、`143` 最小依赖/Windows 任务同样跑 pytest；未见向导或桌面 smoke 的专项用例。

**影响**
向导回归没有保护；OpenAI 兼容对话、Codex/Claude 接入改动容易再次断裂而不被 CI 发现。覆盖率门槛虽高，但未覆盖的新功能不会被缺口暴露。

**建议补测**
1. `test_onboarding.py`：状态 `not_started/in_progress/completed/dismissed` 跳转；`should_auto_start` 仅在 not_started 为真；detect 注解命中与回退；route 选择与 plan 组件汇总；deploy 提交与跳过/复用分支；`LAH_SKIP_ONBOARDING` 抑制。
2. OpenAI 兼容对话：mock `/v1/chat/completions`，断言请求体/响应解析/历史落库；并保留 Ollama `/api/chat` 用例。
3. 编程接入：Codex `wire_api` 断言为 chat；Claude 配置包含翻译层地址（或标注需手动）；探测端点在线/离线两条分支。
4. 两套扫描器去重与口径：同一模型在核心/lifecycle 两侧不重复计数；目录交集/品类口径有基线断言。

**工作量**
约 2 人日（含夹具与 CI 接线）。

---

## P2-1 模型库对第三方模型展示"启动"按钮，但发现记录无端点时点击必然报错

**问题**
模型库页面对所有非运行中的模型都显示"启动"按钮；但第三方（discovered）记录在没有端点时，后端直接抛错"第三方模型由原工具管理"。GGUF 记录 `endpoint=None`，点击只会弹错误 toast，是死胡同按钮。

**证据位置**
- `src/local_ai_hub/desktop/pages/models.py:386-390`：非 running 一律渲染"启动"按钮并绑定 `_start`。
- `src/local_ai_hub/lifecycle/deploy/engine.py:481-485`：`source != managed` 时，无 `endpoint` 或探测不在线即抛 `DeployError("第三方模型由原工具管理，请在原工具中启动后重新扫描/接入")`。
- 无端点记录来源：`src/local_ai_hub/lifecycle/services/discovery.py:559`、`586`。

**影响**
用户在模型库看到可点的启动按钮，操作后失败，体验为"按钮坏了"；与实际托管边界不符。

**建议修法**
第三方且无端点时隐藏/禁用启动按钮，改显示"需在原工具启动后重新接入"；若后续支持拉起本机 GGUF（P2-4），再把该动作接到按钮上。

**工作量**
0.5 人日。

## P2-2 模型库类别过滤含"音频"，但 lifecycle 目录与发现结果基本无 audio 品类

**问题**
模型库类别下拉提供"音频"选项，但 lifecycle 模型目录实测只有 text/image/video/3d，没有 audio/upscale；选音频通常恒为空结果，容易被误认为扫描失败。

**证据位置**
- `src/local_ai_hub/desktop/pages/models.py:288`：类别选项含 `("audio", "音频")`。
- lifecycle 目录实测品类：`text 32 / image 6 / video 5 / 3d 4`，无 audio、无 upscale（见 P1-2）。
- 工作台对 audio 的处理：`src/local_ai_hub/lifecycle/services/workbench.py:285-286`，引导去原工具（CosyVoice / IndexTTS / faster-whisper）使用。

**影响**
空筛选结果缺乏解释；音频模型即便被发现，在模型库也缺少对应品类归类与说明。

**建议修法**
过滤选项按当前实际品类动态生成；音频/超分模型要么在目录与发现器中补齐品类口径，要么在 UI 标注"音频/超分模型请在原工具使用"。

**工作量**
0.25 人日。

## P2-3 工具数量 / 目录规模文案硬编码，运行时枚举与真实发现口径脱节

**问题**
模型目录规模、工具数量在描述文案中写死；工具 `runtime` 枚举只列 Ollama/ComfyUI/Python，排除 GGUF/LM Studio/本地文件/HF 等发现器实际产出的运行时；MCP 页面"只读与生成"工具数量与注册表实际数量不符。

**证据位置**
- `src/local_ai_hub/lifecycle/services/tools.py:251`：`list_catalog_models` 描述硬编码"47 个可选模型：官方模型 35 + 社区无审查 12"。
- `src/local_ai_hub/lifecycle/services/tools.py:255`：`runtime` 枚举仅 `ollama / comfyui / python`，排除 `gguf / lmstudio / local-file / huggingface`。
- `src/local_ai_hub/desktop/pages/mcp.py:234`：文案"关闭后仅保留 14 个只读与生成类工具"。按注册表清点：只读 14 个 + 生成 2 个（`run_workbench`、`chat_with_model`，tools.py:514-554）= 16 个；写工具 10 个（tools.py:405-497、562-574）。"14"与实际分组数量不一致。

**影响**
文案随目录/工具演进过期；MCP 客户端按 enum 过滤会漏掉 gguf 等运行时；工具数量展示与注册表脱节。

**建议修法**
目录规模从目录文件动态统计；工具数量从注册表 `list_tools()` 按只读/生成/写分组实时计算；`runtime` 枚举补齐发现器实际产出的运行时（含 `llamacpp / gguf / lmstudio / local-file / huggingface`）。

**工作量**
0.5 人日。

## P2-4 发现器与模型库没有"从本机 GGUF 拉起 llama-server"的动作；用户现有启动脚本未被引用

**问题**
平台只生成编程 CLI 启动脚本，不负责把本机 GGUF 用 llama-server 加载成服务；用户本机已有启动脚本 `D:\llm\start-llama-server.ps1`，源码中无任何引用。发现 GGUF 后不能一键起服务，也无法与发现器端点打通。

**证据位置**
- `src/local_ai_hub/lifecycle/services/coding_tools.py:896-927`：`_write_launcher()` 仅产出各 CLI 的 `.cmd`（DSH/Claude/Codex/OpenCode/OpenClaw）。
- `src/local_ai_hub/lifecycle/services/coding_tools.py:403-426`：`local_text_models()` 的 `runnable` 仅为信息徽章（421），`note` 提示"可由 llama.cpp / LM Studio 直接加载"（422），不绑定运行端点。
- 全仓检索 `start-llama / .ps1 / D:\llm / llama-server` 启动引用：仅 onboarding 硬编码候选目录（`onboarding.py:347-356`），无脚本拉起逻辑。

**影响**
用户已有的 GGUF 资产无法被平台复用为可对话服务；从发现到可用之间缺一个"加载/启动"环节。

**建议修法**
在部署或模型库增加"用 llama-server 加载本机 GGUF"动作：可配置可执行文件/脚本、模型路径、端口、上下文与日志；进程由平台进程管理器托管，停止/重启可追溯；与 P0-3 发现器端点打通。

**工作量**
2 人日（进程托管 + 配置 + 日志）。

## P2-5 向导路线缺少 Blender / blender-mcp 组件项

**问题**
向导各路线的 components 只有 text/image/video/upscale/audio/3d；Blender 与 blender-mcp 仅在 tools 检测中展示，不进入任何路线的准备/复用/缺失判断。

**证据位置**
- `src/local_ai_hub/lifecycle/data/onboarding_guide.json:164-229`：五条路线 `drama / text-coding / media / light / custom` 的 components 品类集合，无 `blender`、`blender_mcp`。
- `onboarding_guide.json:138-147`：blender / blender_mcp 仅作文字说明；检测结果见 `onboarding.py:390-417`。

**影响**
选择 3D / 创作路线时，Blender 环境准备不在向导流程内，用户需自行判断是否装好；检测到的 blender-mcp 也没有对应向导步骤承接。

**建议修法**
在相关路线加入 Blender / blender-mcp 组件项，复用检测结果给出就绪/缺失/需手动准备状态；缺失时给出安装或配置提示。

**工作量**
0.5 人日。

## P2-6 discovery.py 存在重复的 scandir 死代码

**问题**
HuggingFace 缓存子目录列举被连续写了两遍，两段代码完全相同，第二段覆盖第一段结果，属可清理的死代码。

**证据位置**
`src/local_ai_hub/lifecycle/services/discovery.py:504-512`：505 与 510 两处 `os.scandir(root)` 列举 `models--*` 目录；508 注释重复。

**建议修法**
删除重复块，保留一段；顺手复核该分支的 `models--*` 匹配与后续 `_iter_dirs` 是否有重复遍历。

**工作量**
0.1 人日。

---

## 附：审查覆盖与未改动声明

- 已通读：`desktop/main_window.py`、`desktop_app.py`、`desktop/pages/{dashboard,scan,models,deploy,workbench,mcp,assistant,onboarding}.py`、`desktop/mcp_http.py`、`lifecycle/services/{onboarding,workbench,coding_tools,mcp,tools,assistant,discovery}.py`、`lifecycle/api/routes_mcp.py`、`lifecycle/deploy/engine.py`、核心 `scanner.py`、`service.py`、两份模型目录 JSON、`.github/workflows/ci.yml` 及 `tests/` 清单。
- 未改动：源码、配置、数据、测试均未写入；未执行任何会落盘到 `~/.local-ai-hub` 的命令。
- 说明：本报告只列在代码中可确认的问题；桌面端个别页面（`settings.py`、`runtime_settings.py`）仅做了关键文案与端口核对，未逐条列体验问题。
