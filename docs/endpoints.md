# 自定义模型服务端点（OpenAI 兼容 / Ollama）

本模块管理用户登记的**第三方推理端点**：OpenAI 兼容服务、Ollama 实例、llama-server / LM Studio / vLLM 等。它负责持久化、输入校验、密钥脱敏、健康探测与预设导出/导入，并在 REST、CLI、MCP、桌面四个入口保持一致行为。

## 数据存储

- 文件：`<data_dir>/endpoints.json`，schema 版本 `schema_version = 1`。
- 写入采用临时文件 + 原子替换（`*.json.tmp` → `replace`），不会写出半截文件。
- 文件损坏 / 非 JSON / 结构不合法时，先把原文件备份为 `endpoints.json.corrupt-<时间>`，再回退空表；现有数据不会被一次失败写盘销毁。
- 导入前自动把现有表备份为 `endpoints.json.bak-<时间>`。
- 全程线程锁（`RLock`）。

## 端点记录字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | string | 由名称 + URL 生成的稳定 slug，唯一；冲突自动追加 `-2`、`-3` 后缀。 |
| `name` | string | 显示名，非空，≤ 80 字符，不可重名。 |
| `base_url` | string | 服务地址，自动去除尾斜杠；必须 `http://` / `https://`、有主机名，禁止内嵌用户名密码。 |
| `protocol` | string | `openai`（默认）或 `ollama`，枚举校验。 |
| `api_key` | string | 可空。**任何读接口、列表、导出默认都不回显明文**，只给 `api_key_set` 与 `api_key_hint`。 |
| `model` | string | 默认模型名，可空字符串。 |
| `models` | string[] | 探测刷新得到的模型清单（最多 50 个）。 |
| `headers` | dict | 可选自定义请求头；`authorization` / `x-api-key` / `cookie` 等敏感键在视图中掩码为 `••••`。 |
| `enabled` | bool | 是否启用；停用后不参与探测，状态记为 `disabled`。 |
| `allow_remote` | bool | 是否允许公网主机，默认 `false`。 |
| `timeout_seconds` | int | 探测超时，范围 1–60，默认 5。 |
| `created_at` / `updated_at` | string | ISO8601 时间戳。 |
| `last_probe` | object/null | `{ok, checked_at, latency_ms, models, error, status_code}`，探测结果摘要。 |

## 协议与健康探测

- 探测请求：`GET {base_url}/models`；若 `base_url` 已以 `/v1` 结尾则不重复拼 `/v1`，否则失败后再尝试 `{base_url}/v1/models` 变体一次。
- 有 `api_key` 时携带 `Authorization: Bearer <api_key>`，并附加自定义 `headers`。
- 响应解析两种格式：
  - OpenAI：`{"data": [{"id": "..."}]}`
  - Ollama：`{"models": [{"name": "..."}]}`
- 模型清单去重保序，上限 50 个；成功时按 `refresh=True` 把清单回写到 `models`。
- 网络错误、超时、HTTP 非 2xx 都转成中文可读错误（超时 / 无法连接 / HTTP 状态码 / 异常类名），**探测本身不抛异常**，结果记为 `ok=False` 并持久化到 `last_probe`；只有端点不存在时才抛 `EndpointError`。
- 停用端点不会被实际探测，`last_probe.error` 记为「端点已停用，未执行探测；启用后再探测。」。

## 安全门控

### 私网 / 公网

默认只允许回环与私网地址，探测与保存都会校验：

- 回环：`127.0.0.1`、`localhost`、`::1`、`0.0.0.0`；
- 私网/链路本地/保留 IP：`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16` 等；
- 本地后缀域名：`*.localhost`、`*.local`、`*.internal`、`*.lan`。

其余公网主机 / 公网域名必须显式 `allow_remote=true` 才允许保存或探测；否则抛出 `EndpointError`，中文说明风险。

### 输入校验

空名称、超长名称 / URL / 字段、非法 scheme、缺主机、URL 内嵌用户名密码、非法 `protocol`、超时越界、`headers` 非对象、`models` 非字符串列表、重名等，均抛 `EndpointError(ValueError)` 中文消息。

### 密钥脱敏规则

- 列表 / 详情 / 导出（默认）只返回：
  - `api_key_set: bool`
  - `api_key_hint`: 后 4 位（不足 4 位显示 `••••`），无密钥时为 `null`
- 敏感请求头在视图中掩码；错误消息、日志、`last_probe` 中**绝不**包含明文 `api_key`。
- 更新时密钥语义：`None`（缺省）保留原值；`""` 清除；非空字符串更新。

## 预设格式

`export_preset(include_secrets=False)` 输出：

```json
{
  "schema_version": 1,
  "kind": "local-ai-hub.endpoints",
  "exported_at": "2026-12-21T10:00:00+08:00",
  "endpoints": [
    {
      "id": "local-llama",
      "name": "本地 llama-server",
      "base_url": "http://127.0.0.1:8081/v1",
      "protocol": "openai",
      "model": "qwen3-0.6b",
      "api_key_set": true,
      "api_key_hint": "…ab12"
    }
  ]
}
```

- 默认脱敏，不含明文 `api_key`；`include_secrets=True` 才写入明文密钥。
- `validate_preset(data)` 返回 `{valid, errors[], warnings[], summary}`；含明文密钥的条目会产生 warning。
- `import_preset(data, mode="merge"|"replace", dry_run=False)`：
  - **merge**（默认）：按 `id` 或名称匹配；匹配到的更新非密钥字段，条目未带密钥时保留现有密钥；新条目新增。
  - **replace**：用预设整体替换端点表。
  - **dry_run**：只校验并返回计划，不落盘。
  - 校验整体失败时拒绝导入，**不改动原文件**；非 dry_run 写入前先备份现有表。
  - 返回 `{mode, dry_run, added[], updated[], skipped[], backup, total}`。

## 四个入口

### REST（`lifecycle/api/routes_endpoints.py`）

模块级 `router = APIRouter()`（不带 `/api` 前缀，由应用层挂载）。业务错误 → HTTP 400；端点不存在 → 404，detail 为中文消息。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/endpoints` | 列表（脱敏） |
| POST | `/endpoints` | 新增 |
| GET | `/endpoints/{id}` | 详情 |
| PUT | `/endpoints/{id}` | 更新（缺省字段保留；`api_key` 缺省保留，空串清除） |
| DELETE | `/endpoints/{id}` | 删除 |
| POST | `/endpoints/{id}/probe` | 探测 |
| POST | `/endpoints/{id}/enabled` | 启停（body `{"enabled": bool}`） |
| POST | `/endpoints/preset/export` | 导出预设；请求体 `{"include_secrets": false}`（v0.25.0 起由 GET 改为 POST，旧的 `GET ?include_secrets=` 已移除，返回 405） |
| POST | `/endpoints/preset/validate` | 校验预设 |
| POST | `/endpoints/preset/import?mode=merge&dry_run=false` | 导入预设（body `{"data": ...}`） |

示例：

```bash
curl http://127.0.0.1:8765/api/endpoints
curl -X POST http://127.0.0.1:8765/api/endpoints \
  -H "Content-Type: application/json" \
  -d '{"name":"本地 llama","base_url":"http://127.0.0.1:8081/v1","protocol":"openai"}'
```

### CLI（`src/local_ai_hub/ecosystem_cli.py`）

顶层命令 `endpoints`，位置参数 `endpoint_command`：

```text
local-ai-hub endpoints list [--json]
local-ai-hub endpoints add --name <名称> --url <地址> [--protocol openai|ollama]
    [--api-key ...] [--model ...] [--allow-remote] [--timeout 5] [--no-probe] [--id ...] [--json]
local-ai-hub endpoints update --id <id> [--name ...] [--url ...] [--model ...] [--api-key ...] [--json]
local-ai-hub endpoints remove --id <id> [--json]
local-ai-hub endpoints enable --id <id> [--json]
local-ai-hub endpoints disable --id <id> [--json]
local-ai-hub endpoints probe [--id <id>] [--json]
local-ai-hub endpoints export [--output FILE] [--include-secrets] [--json]
local-ai-hub endpoints import --input FILE [--mode merge|replace] [--dry-run] [--json]
```

- `list` 默认输出人类可读表格（名称 / 状态 / URL / 协议 / 默认模型 / 上次探测）。
- `probe` 不传 `--id` 时探测全部；任一失败退出码为 1，校验 / 非法输入退出码为 2，且不改动数据。
- `export` 不传 `--output` 时输出到 stdout；默认脱敏。
- `import` 校验失败返回非 0 并打印中文错误，不落盘。

### MCP 工具（`lifecycle/services/tools.py`）

| 工具 | 写操作 | 入参 | 说明 |
| --- | --- | --- | --- |
| `list_model_endpoints` | 否 | — | 列出端点（脱敏）。 |
| `probe_model_endpoint` | 否（只读网络检查） | `id` | 探测指定端点；停用端点返回明确提示。 |
| `add_model_endpoint` | 是 | `name`、`base_url`、`protocol?`、`api_key?`、`model?`、`allow_remote?`、`timeout_seconds?`、`enabled?` | 登记端点；公网主机需 `allow_remote=true`。 |
| `remove_model_endpoint` | 是 | `id` | 删除登记记录，不影响远端服务。 |
| `set_model_endpoint_enabled` | 是 | `id`、`enabled` | 启用 / 停用。 |
| `import_model_endpoint_preset` | 是 | `preset`（对象或 JSON 字符串）、`mode?`、`dry_run?` | 导入预设。 |

写工具自动受 `mcp_write_access`（`allow_write`）门控；返回值不含明文密钥，`EndpointError` / `KeyError` 转为中文可读 `ToolError`。

### 桌面（`desktop/pages/settings.py`）

「设置」页新增「外部模型服务（OpenAI 兼容端点）」卡片：

- 列表：名称、状态徽章、URL、协议、默认模型、上次探测摘要；按钮：探测、启用 / 停用、删除。
- 添加表单：名称、Base URL、协议下拉、API Key（密码模式，留空表示无 / 不变）、默认模型、允许公网勾选、超时。
- 「导出预设…」「导入预设…」通过 `QFileDialog` 选择文件；核心逻辑拆成可离屏调用的方法：
  - `export_endpoints_to(path, include_secrets=False)`
  - `preview_import_endpoints(path)`
  - `apply_import_endpoints(payload, mode, dry_run)`
- 数据目录优先取 `main_window.lifecycle.paths`，容器为 `None` 时回退 `self.service.paths`。

## 故障排查

- **探测失败「无法连接」**：确认服务已启动、`base_url` 端口与路径正确；本机服务优先用 `http://127.0.0.1:<端口>/v1`。
- **探测失败「HTTP 401 / 403」**：补充正确的 `api_key`；错误消息只含状态码，不含密钥。
- **保存被拒「属于公网主机」**：确认目标确实需要走公网，再显式开启「允许公网 / `allow_remote`」。
- **预设导入报「预设校验失败」**：先用 `validate` 或 `import --dry-run` 查看 `errors` 列表；常见原因是 `kind` 不匹配、条目 URL 非法或公网未授权。
- **存储文件损坏**：查看同目录 `endpoints.json.corrupt-<时间>` 备份；程序已回退空表，可从备份手工恢复后重新导入。

---

## 环境引导（Onboarding）REST API

挂载前缀 `/api/onboarding`，服务层为 `AppContainer.onboarding`（`OnboardingService`）。业务错误（`OnboardingError`）统一返回 HTTP 400，body 为 `{"detail": "<中文消息>"}`。

### 旧端点（保留，语义兼容）

| 方法 | 路径 | 请求体 / 查询参数 | 作用 |
| --- | --- | --- | --- |
| GET | `/onboarding/state` | — | 读取引导状态（用途 / 档位 / 步骤 / 组件选择 / 部署记录 / `next_steps`） |
| GET | `/onboarding/status` | — | 轻量状态摘要（含 `purposes`、`tier`、`next_steps`） |
| GET | `/onboarding/summary` | — | 汇总视图（追加 `purposes`、`selected_purpose_ids`、`tier`、`recommended_tier`、`next_steps`、`verified`） |
| GET | `/onboarding/guide` | — | 引导话术与知识库（用途 / 档位 / 路线 / 工具） |
| GET | `/onboarding/report` | — | 本机硬件 / 工具链 / 本机模型与配套组件报告 |
| GET | `/onboarding/routes` | — | 旧路线列表与本机覆盖度 |
| GET | `/onboarding/plan` | 查询参数 `route_id?`、`refresh?`、`purpose_ids?`（逗号分隔，预览用） | 推荐清单（用途 / 档位 / 模型 / 工具 / 依赖 / 复用项 / 跳过项 / 兼容徽标 / 替代方案 / 阻塞项 / `next_steps`）；v0.11.1 起顶层新增 `detection`（同 `detect_summary()`），`purposes` 为富化后的用途列表 |
| GET | `/onboarding/deployments` | — | 部署记录列表（追加 `hint`、`logs`、`resumed_from`、`paused` 等扩展字段） |
| POST | `/onboarding/start` | 无 / `{}` | 开始引导（`not_started` → `in_progress`） |
| POST | `/onboarding/step` | `{"step": <索引>}` | 跳转到指定步骤 |
| POST | `/onboarding/route` | `{"route_id": <旧路线 id>}` | 按旧路线映射用途并清理过期部署（兼容旧调用） |
| POST | `/onboarding/choice` | `{"component_id": <id>, "key": <选项键> \| "skip"}` | 记录某组件的选项或跳过 |
| POST | `/onboarding/skip` | 无 / `{}` | 跳过本次引导 |
| POST | `/onboarding/complete` | `{"route_id"?: str, "force"?: bool}` | 完成引导；默认校验就绪项，未就绪 → 400；`force=true` 跳过校验强制完成 |
| POST | `/onboarding/reset` | 无 / `{}` | 重置引导状态（同时清理已保存的计划文件） |
| POST | `/onboarding/deploy` | `{"route_id"?: str, "component_id"?: str}` | 提交部署；`component_id` 给定时仅处理该组件（单行重试） |

### v0.11.0 新增端点（Onboarding 2.0）

| 方法 | 路径 | 请求体 | 作用 / 返回 |
| --- | --- | --- | --- |
| GET | `/onboarding/purposes` | — | 返回全部 7 个用途定义（带 `selected` 标记）、档位列表与 `recommended_tier`（`{id, name, reason}`）；v0.11.1 起每用途含 `tool_status`、富化 `components`（`status/ready/reuse/reuse_name/state_label/detail/install/...`）、`reuse_count/deploy_count/manual_count`、`summary`，响应顶层新增 `detection{detected_at, models_categories, models_categories_ready, models_count, models_size_gb, tools_ready, tools_total, missing_tools, tool_status}`（旧字段保留） |
| POST | `/onboarding/purposes` | `{"purposes": ["drama"], "tier": "balanced" \| null}`（`tier` 可省） | 保存用途（多选、按知识库顺序去重）；未知用途 → 400；返回 `state()` |
| POST | `/onboarding/tier` | `{"tier": "auto" \| "" \| "light" \| "balanced" \| "high" \| "max"}` | 设置模型档位；`auto` / 空串 = 跟随硬件推荐；未知档位 → 400；返回 `state()` |
| POST | `/onboarding/plan/save` | 无 / `{}` | 保存当前计划到 `<data_dir>/onboarding_plan.json`，返回导出对象（含 `saved_at`、`plan_id`） |
| GET | `/onboarding/plan/export` | — | 返回计划导出对象（不落盘；含 `schema_version`、`exported_at`、`app_version`、`purposes`、`tier`、`tier_auto`、`choices`、`route_id`、`plan`） |
| POST | `/onboarding/plan/import` | 计划导出对象 | 校验并写回用途 / 档位 / 选择（走同一套过期部署取消逻辑）；非法 → 400；返回 `state()` |
| POST | `/onboarding/plan/restore` | 无 / `{}` | 恢复最近保存的计划；无保存 → 400；返回 `state()` |
| POST | `/onboarding/deploy/cancel` | `{"component_id"?: str}` | 取消进行中 / 已暂停的部署（指定组件或全部）；返回 `{cancelled, errors}` |
| POST | `/onboarding/deploy/pause` | `{"component_id"?: str}` | 暂停部署（指定组件或全部）；返回 `{paused, errors}` |
| POST | `/onboarding/tools/recheck` | `{"tool_id"?: str}` | 重新检测工具链（刷新检测缓存并重算计划）；返回 `{resolved, still_missing, tools, plan}` |
| POST | `/onboarding/verify` | 无 / `{}` | 后置验证：逐项检查模型是否已安装 / 部署成功；返回 `{verified, items, blocking, plan_id}` |

> 用途 id 固定：`drama`、`text_code`、`image`、`video`、`audio`、`3d`、`light`；档位 id 固定：`reuse`、`light`、`balanced`、`high`、`max`。兼容徽标取值：`supported` / `degraded` / `unsupported` / `local`（另有 `manual` / `none` 表示手动项或无选中）。
>
> v0.11.1 组件状态 `status` 取值：`ready`（本机模型已就绪，复用本机）、`ready_tool`（本机工具已安装，复用本机）、`deploy`（待一键部署，带 `model_name` / `size_gb` / `fit` / `compat_status`）、`manual`（需手动处理或手动安装）、`missing_tool`（依赖工具未安装）、`unavailable`（暂无可用方案）；工具状态 `status` 取值：`ready` / `warn` / `missing` / `unknown`（另有布尔 `ready` / `detected`）。`detection.missing_tools` 每项含 `id / name / status / detail / install`。

---

### v0.22.0 新增端点（反馈中心，`/api/v1/feedback`）

应用内反馈中心的本机 API（默认只监听 `127.0.0.1`，沿用既有 Host / 同源 / 令牌中间件；`FeedbackValidationError` → 422，`FeedbackError` → 400，工单不存在 → 404；响应不泄露 `lookup_token_hash`）。`/feedback` 与 `/feedback/preview` 两条精确路径请求体放宽到 48,000,000 字节（3×10MB Base64 余量），其余写端点仍 16MB 默认上限。自建反馈服务端（`feedback/server.py`）另有独立端点，见 [`FEEDBACK.md`](FEEDBACK.md)。

| 方法 | 路径 | 请求体 / 查询 | 作用 / 返回 |
| --- | --- | --- | --- |
| GET | `/feedback/config` | — | 反馈配置（后端 `local` / `remote` / `supabase`、远程地址、`supabase_url`、`supabase_anon_key` 仅掩码回显、超时、日志行数、附带日志、允许联系、自动同步、client_id） |
| PUT | `/feedback/config` | 任意 dict（部分字段） | 更新配置并校验（后端枚举、远程地址非本机必须 https 且不得内嵌凭据、Supabase 仅接受公开 anon/publishable key、超时 2–30、日志行数 10–200） |
| POST | `/feedback/preview` | 与提交相同的草稿字段 | 返回 `payload/backend/will_send_to/offline_preview/warnings`（环境摘要 + 脱敏日志 + 发送目标），不发网络请求 |
| POST | `/feedback` | `type/title/description/repro_steps/expected/actual/allow_contact/contact/include_logs/attachments` | 提交反馈；local 落库返回 `ticket/status_label/mode=local`；remote / supabase 失败或 `LAH_DISABLE_NETWORK` 时写 outbox 返回 `queued=true`；`attachments` 为真实内容附件（最多 3 个、单个 ≤10MB、后缀白名单），`content_b64` / 本地路径 / 令牌入库前剥离 |
| GET | `/feedback` | `status?`、`query?`、`limit?` | 工单列表（含 `backend/stats/outbox`） |
| GET | `/feedback/{ticket}` | — | 工单详情（含事件时间线；不回显查询令牌） |
| POST | `/feedback/{ticket}/status` | `{"status": str, "note"?: str, "fix_version"?: str}` | 更新工单状态并写事件（状态别名归一） |
| POST | `/feedback/sync` | — | 刷新 outbox（远程提交暂存）并从远程镜像刷新本机工单状态 |
| GET | `/feedback/account` | — | 当前绑定账号状态（未绑定返回未绑定） |
| POST | `/feedback/account/oauth/{provider}` | `provider` = `qq` \| `wechat` | 发起账号绑定（启动本机回环，返回 `url/state` 供轮询）；未配置远程或凭据缺失抛中文错误（不伪造成功） |
| POST | `/feedback/account/unbind` | — | 解绑当前账号（撤销令牌） |
| POST | `/feedback/triage` | `{"use_llm"?: bool}` | 运行自动分拣并持久化（优先级/价值分/模块/摘要/验收标准/重复合并） |
| GET | `/feedback/report` | `format=markdown\|json` | 分拣价值报告，返回 `{"format", "content"}` |
