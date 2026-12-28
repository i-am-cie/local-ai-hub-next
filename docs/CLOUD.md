# 账号与云服务 MVP（v0.29.0，可选且本地优先）

> 所有云功能都是**可选项**。不配置、不登录、断网时，本地模型、Agent、漫剧、工作台等功能照常可用。  
> 本应用不内置任何 Supabase 项目或密钥。云服务为**可选自托管 MVP**：默认未配置，需要你在自己的 Supabase 项目中应用公开迁移并填写项目 URL 与公开 anon key；未配置、未应用迁移或未登录时，本地模型、Agent、漫剧、工作台等功能完整可用，页面会明确显示未配置提示。仓库与安装包不包含任何 `service_role` key。

## 1. 能力总览

| 能力 | 客户端入口 | 说明 |
| --- | --- | --- |
| 可选账号 | 「云服务」页 / `/api/v1/cloud/auth/*` | Supabase Auth 邮箱+密码注册、登录、刷新、退出；access/refresh token 仅用 Windows DPAPI 加密存 `data/cloud/session.bin`，不写日志、不由 API 返回 |
| 白名单配置同步 | 「云服务」页 / `/api/v1/cloud/sync/settings` | 仅同步 `mode`、`ui.theme`、`ui.animations`、`features`（已知布尔开关）、`assistant.model_uid`；明确排除 API key、token、代理、绝对路径、日志、密码 |
| 任务历史 | 「云服务」页 / `/api/v1/cloud/tasks` | 同步 Agent 任务标题、状态、引擎、产物文件名、时间；标题与产物路径自动脱敏，不含本机绝对路径/日志内容；可删除 |
| 手机远程查看 / 有限控制 | 「云服务」页 / `GET /api/v1/cloud/mobile` | 6 位一次性配对码（10 分钟、最多 5 次尝试、服务端仅存哈希）+ 链接；`src/local_ai_hub/static/mobile/index.html` 手机网页可查看任务并发送 `pause / resume / cancel / approve`；桌面轮询执行并回执；无任意 shell |
| 团队共享工作区 | 「云服务」页 / `/api/v1/cloud/workspaces` | 创建、邀请码（哈希+过期）加入、角色调整、移除成员、共享任务摘要、审计查询；写操作走限流 RPC |

## 2. 安全约束

- **密钥**：客户端只接受公开 anon / publishable key；`configure` 会拒绝 `role=service_role` 的 JWT 或包含 `service_role` 的字符串。`service_role` 只能存于服务端环境变量。
- **令牌存储**：`protect_secret` 在 Windows 使用 DPAPI（`CryptProtectData`，附加固定 entropy，`CRYPTPROTECT_UI_FORBIDDEN`），文件头 `DPAPI1:`；非 Windows 回退为 `B64:1:` 并在界面 `token_storage` 字段如实标注。令牌不写日志，错误信息会正则脱敏 `eyJ...` / `sb_...`。
- **配置白名单**：上传前 `extract_sync_payload` 提取白名单；下载后 `sanitize_sync_payload` 再次过滤并丢弃敏感/未知字段（即使服务端被写入脏数据也不会应用 `api_token`、`security`、路径等）。
- **任务摘要**：`sanitize_task_summary` 将标题中的盘符路径/用户目录替换为 `[本机路径]`，产物仅保留文件名。
- **手机配对**：桌面生成随机 6 位数字，仅发送 `sha256(device_id + ":" + code)` 到云端；手机输入配对码后经 `pair_remote_session` RPC 换取 24 小时短时令牌（服务端仅存 `sha256(token)`），配对成功后原配对码哈希立即轮换作废。配对会话过期或撤销后令牌失效。
- **命令白名单**：仅 `pause / resume / cancel / approve`，且只针对当前 `task_history` 中属于该配对用户/设备的任务；桌面 `execute_remote_command` 再做一次白名单校验，只调用 `AgentModeService` 的控制方法；错误回执经 `_sanitize_message` 截断脱敏。
- **限流**：`cloud_rate_hit` 固定窗口计数；配对 10 次/10 分钟/设备、手机列表 120 次/分钟、手机指令默认 20 次/分钟（`max_commands_per_minute` 上限 60）、待处理指令最多 5 条、桌面轮询 120 次/分钟、工作区创建 10 次/小时、加入 10 次/10 分钟、分享 60 次/分钟等。
- **工作区 RLS**：`is_workspace_member` / `is_workspace_owner` 为 `SECURITY DEFINER` 稳定函数，避免成员表策略递归；私有表对 `anon, authenticated` 仅 `SELECT` 成员可见行，所有写入走 SECURITY DEFINER RPC 并校验调用者与限流；邀请码/角色变更/移除成员/共享任务写 `workspace_audit`。
- **认证 JWT**：仅由 Supabase 校验（PostgREST/GoTrue）；客户端不自行签发或信任 JWT。

## 3. 公开迁移：`supabase/migrations/20261228_cloud_v0290.sql`

仓库只提供迁移 SQL，不会代替你远程执行。请在你自己的 Supabase 项目中手动应用：

1. 打开你自己的 Supabase Dashboard → 目标项目（项目 ref 形如 `<your-project-ref>`）→ SQL Editor → New query。
2. 粘贴 `supabase/migrations/20261228_cloud_v0290.sql` 全部内容并 Run（幂等，可重复执行；依赖 `pgcrypto`，迁移开头已 `create extension if not exists pgcrypto`）。
3. 执行后预期 `Success. No rows returned`。验证建议：
   - 表 `user_settings / task_history / remote_sessions / remote_commands / workspaces / workspace_members / workspace_tasks / workspace_audit` 全部已启用 RLS；
   - 匿名直接 `select * from user_settings` 返回权限错误；
   - `anon` 直接调用 `select * from rpc_workspace_table` 等写入 RPC 不可用/返回 `not authenticated`；
   - 登录后可用 `select * from list_my_workspaces();`。
4. 不要在任何 SQL、客户端或仓库中写入 `service_role` key。

迁移内容：

- `user_settings`（PK `user_id, device_id`，payload ≤64KB，RLS 仅本人）；
- `task_history`（PK `user_id, device_id, task_id`，RLS 仅本人）；
- `cloud_rate_limits` + `cloud_rate_hit`（内部函数，已撤销 public/anon/authenticated 执行权限）；
- `remote_sessions`（配对码/令牌哈希、状态、过期时间、次数，RLS 仅本人 CRUD）；
- `remote_commands`（动作仅 `pause/resume/cancel/approve`，RLS 本人可读/回执更新，手机通过 RPC 入队）；
- 手机 RPC：`pair_remote_session`、`mobile_list_tasks`、`mobile_enqueue_command`、`mobile_list_commands`（仅 `anon, authenticated` 可执行，短时令牌+限流）；
- 桌面 RPC：`desktop_poll_commands`（仅 `authenticated`，使用 `auth.uid()`，自动将过期指令标记 `expired`）；
- 工作区：`workspaces / workspace_members / workspace_tasks / workspace_audit`、`is_workspace_member`、`is_workspace_owner`、`create_workspace`、`set_workspace_invite`、`join_workspace`、`set_workspace_member`、`remove_workspace_member`、`share_workspace_task`、`list_my_workspaces`、`list_workspace_tasks`、`list_workspace_audit`。

## 4. 使用步骤

1. 在 Supabase Dashboard 应用上述迁移；在 Project Settings → API 复制项目 URL 与公开 anon key。
2. 在桌面「云服务」页：填写 URL、anon key、手机访问地址（`mobile_base_url`，需手机能访问到，例如局域网 IP/内网穿透/Tailscale 地址），保存。
3. 注册或登录（可选）。登录后可：
   - 「一键同步」：本地未推送变更时按 `updated_at` 推送；远端更新则拉取并应用（只应用白名单字段）；「拉取设备列表」后可选择任意设备「恢复所选设备的云端配置」。
   - 「同步任务历史」→ 手机端/其他设备查看或删除。
   - 「生成配对码」→ 把界面显示的链接与 6 位配对码交给手机；手机打开链接（`/api/v1/cloud/mobile?device=<device_id>`）输入配对码；之后任务列表可发送允许指令；桌面点击「轮询并执行远程指令」或由外部定时调用 `POST /api/v1/cloud/remote/poll` 执行并回执；「撤销最近配对」可立即作废会话。
   - 工作区：创建工作区后会自动把邀请码填入邀请码输入框；其他成员使用邀请码加入；成员可通过 API 共享任务摘要；所有操作可查审计。

## 5. API 摘要（前缀 `/api/v1`）

- `GET /cloud/status`、`POST /cloud/config`
- `POST /cloud/auth/signup|signin|signout`
- `GET /cloud/sync/settings`（设备列表）、`POST /cloud/sync/settings`（同步；`manual_device` 手动恢复）、`POST /cloud/sync/settings/apply`
- `POST /cloud/tasks/sync`、`GET /cloud/tasks`、`DELETE /cloud/tasks/{task_id}`
- `POST /cloud/pairing/start`、`GET /cloud/pairing`、`GET /cloud/pairing/{session_id}`、`POST /cloud/pairing/{session_id}/revoke`、`POST /cloud/remote/poll`
- `GET /cloud/workspaces`、`POST /cloud/workspaces`、`POST /cloud/workspaces/join`、`POST /cloud/workspaces/{id}/invite`、`POST /cloud/workspaces/{id}/members`、`DELETE /cloud/workspaces/{id}/members/{user_id}`、`POST|GET /cloud/workspaces/{id}/tasks`、`GET /cloud/workspaces/{id}/audit`
- 手机代理：`GET /cloud/mobile`、`POST /cloud/mobile/pair`、`GET /cloud/mobile/tasks?token=`、`GET /cloud/mobile/commands?token=`、`POST /cloud/mobile/commands`

## 6. 验证与边界

- 自动化测试：`tests/test_v0290_cloud_service.py` 9 项全部使用本地 `FakeSupabase`（模拟 RLS/限流/RPC），不访问真实 Supabase；覆盖服务密钥拒绝、DPAPI 加密、白名单、同步冲突/手动恢复、路径脱敏、配对过期/尝试次数/撤销/令牌过期、命令白名单与限流、工作区非成员/非所有者拒绝、邀请过期、审计、UI 冒烟。
- 已知边界：手机链接需要桌面端网络可达（桌面本机 HTTP 服务端口由用户自己的配置/代理决定，`mobile_base_url` 需自行配置为手机可访问的地址）；二维码未生成为图片（使用链接+6 位配对码）；远程控制为显式轮询；云服务默认未配置且处于自托管 MVP 阶段，应用迁移并配置项目 URL 与公开 anon key 后即可使用，不配置不影响任何本地功能。