# Supabase 在线目录同步

模型有时效性，Local AI Hub 把模型目录做成**可在线更新的数据快照**：应用不升级也能看到 2026 新模型。

## 1. 架构一览

```text
本地 model_catalog.json ──publish_catalog.py（service_role）──► Supabase PostgREST
                                                                  public.model_catalog
                                                                  id='latest' / version / updated_at / payload
客户端 local-ai-hub ──GET /rest/v1/model_catalog?id=eq.latest&enabled=eq.true──► 只读（anon key + RLS）
        │
        ├─ 校验 payload
        ├─ 版本更高才替换
        └─ 缓存到 ~/.local-ai-hub/remote_catalog.json
```

## 2. 建表（一次）

1. 登录 <https://supabase.com>，进入项目 → **SQL Editor** → New query。
2. 粘贴并运行 [`../scripts/supabase_schema.sql`](../scripts/supabase_schema.sql) 的内容。脚本会：
   - 创建 `public.model_catalog` 表：`id text primary key default 'latest'`、`version integer not null check (version >= 1)`、`updated_at timestamptz not null default now()`、`payload jsonb not null`、`enabled boolean not null default true`、`created_at timestamptz default now()`；
   - 开启 RLS；
   - 显式 `REVOKE ALL PRIVILEGES ON TABLE public.model_catalog FROM anon, authenticated` 后仅 `GRANT SELECT`，从表级权限回收写权限；
   - 创建 `anon`、`authenticated` 的只读 `SELECT` 策略（仅 `enabled = true`）；
   - **不创建**任何 anon/authenticated 的 INSERT/UPDATE/DELETE 策略；`service_role` 天然绕过 RLS，仅发布脚本使用。
3. 在 Project Settings → API 复制：
   - Project URL → 客户端与发布脚本共用；
   - `anon` public key → 客户端与发布脚本的读取测试；
   - `service_role` secret key → **只放发布机环境变量，绝不放进客户端或 Git**。

## 3. 发布目录

更新 `src/local_ai_hub/data/model_catalog.json`（提高 `version`、更新 `updated_at`、追加模型与 `changelog`）后：

```powershell
# 预览（不联网）
python scripts/publish_catalog.py --dry-run

# 配置发布环境变量（仅当前终端）
$env:SUPABASE_URL = "https://xxxxx.supabase.co"
$env:SUPABASE_SERVICE_ROLE_KEY = "eyJhbGciOi..."

# 正式 upsert 到 id='latest'
python scripts/publish_catalog.py
```

脚本行为：

- 读取 `model_catalog.json`，用内置 `validate_catalog` 校验；不合法直接退出，不请求网络；
- 发布脚本强制 `SUPABASE_URL` 为 `https://` 且不含用户名/密码，表名做 URL quote，所有请求 `follow_redirects=False` 并拒绝 3xx 重定向；先 `GET /rest/v1/<table>?id=eq.<id>&select=version,payload&limit=1` 读取远程版本；远程版本高于本地时默认拒绝并退出（防手滑回滚），确需覆盖必须显式加 `--force`；同版本摘要不同也会拒绝；
- `POST {SUPABASE_URL}/rest/v1/<table>?on_conflict=id`；
- Headers：`apikey: <service_role>`、`Authorization: Bearer <service_role>`、`Content-Type: application/json`、`Prefer: resolution=merge-duplicates,return=representation`；
- Body：`{"id": "latest", "version": <catalog.version>, "updated_at": "<updated_at>", "enabled": true, "payload": <完整 catalog>}`（显式带 `enabled: true`，重新发布已下架行时会恢复可见；客户端 2 MB 上限在本地先按序列化后的 UTF-8 字节数校验，超限直接中止发布）；
- 可选参数：`--file` 指定其他目录文件、`--id` 指定其他快照 id、`--table` 指定表名、`--force` 强制覆盖更高远程版本（保持默认即可）；
- 输出不打印完整 key（错误路径仅保留首尾各 2 位脱敏）。

> 手动在 SQL Editor 更新也可以：
> ```sql
> update public.model_catalog
> set version = 2,
>     updated_at = now(),
>     payload = '<完整 JSON>'::jsonb
> where id = 'latest';
> ```

## 4. 客户端配置

三种方式任选其一：

### A. 控制台（推荐）

打开 `http://127.0.0.1:8765` → 左侧「在线更新」：

- Project URL：`https://xxxxx.supabase.co`
- Anon Key：Supabase `anon` public key
- 勾选「应用启动时自动检查更新」（可选；写入 `auto_sync: true`，之后每次 `HubService` 启动自动同步一次，失败不阻塞启动）
- 保存配置 → 立即拉取最新目录

保存后以原子写方式写入 `~/.local-ai-hub/settings.json`（POSIX 权限 `0600`）；再次打开时输入框留空表示保持原 key/URL，也可勾选「清除已保存的 Anon Key」或「清除已保存的 URL」（API 字段 `clear_anon_key` / `clear_url`，同时提交新值与清除标志返回 422）；GET 接口只返回 `anon_key_masked`；`settings.json` 出现非 UTF-8 字节时按默认值降级并记录 warning。URL 白名单在所有入口统一生效（`PUT /api/v1/settings/supabase`、`resolve_config` 读取环境变量/设置文件、`SupabaseCatalogClient` 构造）：远程 URL 必须使用 `https://`（localhost 例外），主机只允许合法 DNS 标签组成的 `*.supabase.co`（拒绝反斜杠、`%` 转义、空白、首尾点、连续点、非法标签与尾随换行；自建兼容服务需显式设置 `LAH_ALLOW_CUSTOM_SUPABASE=1`）；端口同样校验：格式非法或尾随冒号被拒，远程主机只允许默认 HTTPS 端口 443（或缺省），localhost 允许任意合法端口；环境变量里的非法 URL 会让同步返回 `error`、状态返回 `config_error`，不会把 anon key 发出。同版本的远程 payload 若与本地摘要不同，`scripts/publish_catalog.py` 会拒绝发布（除非 `--force` 或先提升 `version`）。远程快照还会校验所有外部 `source_url` 为受信任域名的 `https://` 链接，并对 `deploy` 命令字段（Ollama pull tag、llama.cpp repo/file/args、ComfyUI 下载路径、Python entry/下载模板）执行严格白名单校验，其中 `comfyui.note` 仅允许无控制字符、≤160 字符的单行文本，`ollama.pull` 不允许首尾空白，`llama_cpp.args` 只允许显式参数白名单（有界整数标志、枚举值、回环 `--host` 与合法 `--port`，未知 flag/裸 token 被拒）；目录在更新时返回 `changes` 摘要（added/removed/changed 数量与 id 列表）。当远程目录生效时，控制台命令弹窗会显示「以下命令来自远程目录快照」警告并禁用脚本下载按钮。

### B. 环境变量

```powershell
$env:SUPABASE_URL = "https://xxxxx.supabase.co"
$env:SUPABASE_ANON_KEY = "eyJhbGciOi..."
local-ai-hub serve
# 另一个终端
local-ai-hub sync
```

### C. 直接调 API

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8765/api/v1/catalog/sync
Invoke-RestMethod -Uri http://127.0.0.1:8765/api/v1/catalog/status
```

## 5. 读取请求与返回

客户端实际请求：

```http
GET /rest/v1/model_catalog?id=eq.latest&enabled=eq.true&select=id,version,updated_at,payload&limit=1
apikey: <anon key>
Authorization: Bearer <anon key>
Accept: application/json
```

返回示例（数组一行）：

```json
[
  {
    "id": "latest",
    "version": 2,
    "updated_at": "2026-12-20T08:00:00+00:00",
    "payload": { "schema_version": 1, "version": 11, "updated_at": "2026-12-18", "models": [] }
  }
]
```

`sync` 返回的状态：

| status | HTTP 结果 | 含义 | 本地目录 |
| --- | --- | --- | --- |
| `updated` | 200 | 远程版本更高且 payload 合法（或同版本 `force=true`） | 替换并原子写 `remote_catalog.json`，清空本机匹配/扫描缓存 |
| `up_to_date` | 200 | 版本相同（`force=true` 可覆盖） | 不变 |
| `stale` | 200 | 远程版本更低 | 拒绝回滚，不变 |
| `invalid` | 200 | payload 校验失败，或行版本与 payload 版本不一致 | 不变 |
| `not_configured` | — | 缺少 URL 或 anon key | 不变 |
| `error` | 4xx/5xx/网络/JSON/超限/禁用网络 | 见 `message`（含响应超过 2MB 上限或 `LAH_DISABLE_NETWORK=1`） | 不变 |

CLI `local-ai-hub sync` 仅 `updated / up_to_date / stale / not_configured` 退出码为 0；`error / invalid` 退出码为 1，方便脚本与 CI 感知失败。

## 6. 新模型如何变成推荐

`model_catalog.json` 里新模型只要满足：

- 不在本机扫描命中列表（`installed = false`），且不是 `is_local_only()` 判定的本机专属条目（显式 `downloadable=false`，或带 `local_match` 且未声明 `downloadable=true`；5 个 Ollama 条目为 `downloadable=true`，不受此限）；
- `release` 落在目录 `updated_at` 往前 6 个月内；`badge == "new"` 仅在 release 缺失/非法时兜底，不能把超过窗口的旧 release 标成 NEW；
- 遍历全部 `tier_tags` 计算 fit 并取最佳档位为可用（`usable = true`，与模型卡/档位规划同一套最佳 fit）；

就会出现在 `/api/v1/recommendations/new` 与「在线更新」页；如果同品类已有本机旧模型且新模型 `quality_score` 更高，会附 `upgrade_from` 字段，例如「相比已安装的 Qwen3.5 9B 质量评分更高」。

示例：把 Qwen4-35B-A3B 的更新量化版本加进目录，`version` 再提高一位（例如从 v11 到 v12），重新发布；客户端点一次同步，无需重启即可在推荐里看到。

## 7. RLS 与安全注意事项

- **千万不要把 `service_role` key 写进 `settings.json`、前端、Dockerfile 或 GitHub Secrets 以外的任何地方。** 发布脚本只从环境变量读取。
- `anon` key 是公开客户端 key，安全性依赖表级权限与 RLS 双重限制：`scripts/supabase_schema.sql` 显式 `REVOKE ALL` 后只 `GRANT SELECT`，RLS 也仅开放只读策略。不要为方便给 `anon` 加 `INSERT/UPDATE` 策略。
- 可用 Supabase 的 `enabled = false` 快速下架某个快照：`scripts/supabase_schema.sql` 的 anon/authenticated SELECT 策略带 `using (enabled = true)`，同时客户端查询显式带 `enabled=eq.true`（纵深防御，不把过滤完全托付给 RLS）；客户端（anon key）会立即读不到该行并保留本地目录；`service_role` 绕过 RLS，仍可查看并重新启用（重新运行 `publish_catalog.py` 会写入 `enabled: true`）。发布前建议先确认所有客户端已升级到会区分「无记录/下架」的版本。
- **目录尚未做 Ed25519 签名**；当前先实施多层缓解：远程快照的外部 `source_url` 仅允许 `huggingface.co / github.com / ollama.com` 的 HTTPS 链接，`deploy` 命令字段（Ollama pull tag、llama.cpp repo/file/args/exe/script、ComfyUI 下载、Python entry/下载模板）仅允许白名单模板与受控占位符，`comfyui.note` 限制为单行 ≤160 字符且无控制字符，`ollama.pull` 对原值严格匹配，前端在远程目录生效时显示来源警告并禁用脚本下载，且更新时输出 `changes` diff 摘要供前端提示；如果目录将托管在公共 Supabase 项目，建议后续在 payload 上增加 Ed25519 签名并由客户端离线验签（见 `docs/ARCHITECTURE.md` 扩展点）。
- 不要将本机绝对路径写进远程 payload 的公开字段之外；`local_match.patterns` 只包含文件名，不含用户名；目录命令中使用 `{MODEL_ROOT}` / `{TOOLS_ROOT}` / `{LLAMA_CPP_DIR}` 占位符，不写死作者机器路径。
- 客户端以流式读取响应体并限制 2MB（有 `Content-Length` 时先判再读，累计超限立即中止）；拒绝跟随重定向（3xx 直接报错，避免 `apikey`/`Authorization` 头被带到其他域）；表名路径片段做 URL quote；行 `version` 与 payload `version` 必须一致，否则判 `invalid`。发布脚本复用 `validate_catalog(..., trusted_sources=True)`（与客户端同一套校验，受信任 HTTPS 来源、命令白名单/可选字段类型或不合法数值会在本地直接中止发布）、复用客户端 `validate_supabase_url()` 校验 `SUPABASE_URL`、强制 `https://`、禁止 URL 内凭据、表名 quote、`follow_redirects=False` 并拒绝 3xx。
- 应用远程快照后如需回退内置目录：控制台点击「恢复内置目录」、执行 `local-ai-hub catalog reset` 或调用 `DELETE /api/v1/catalog/remote`（要求同源 Origin）；`GET /api/v1/catalog/status` 的 `catalog_source` 标明当前生效来源，`remote_catalog.json` 未变化时按 mtime/size 缓存跳过重复校验；远程缓存文件若含非 UTF-8 字节、`NaN/Infinity` 或非法 payload 会记录 warning 并按无缓存处理，不会阻塞启动。控制台保存配置时 `anon_key` / URL 留空会保留已保存值；如需删除已保存的 key 勾选「清除已保存的 Anon Key」（`"clear_anon_key": true`），如需清空 URL 勾选「清除已保存的 URL」（`"clear_url": true`）；启动恢复 `remote_catalog.json` 使用 `persist_cache=False`，不会每次启动重写缓存文件。
- CI 与离线环境可设置 `LAH_DISABLE_NETWORK=1`：客户端构造时直接抛错，不发任何外呼。

## 8. 排错速查

| 客户端返回 | 排查 |
| --- | --- |
| `not_configured` | 检查 `SUPABASE_URL` / `SUPABASE_ANON_KEY` 是否为空、是否在正确的终端/设置文件 |
| `error` HTTP 404「表不存在」 | 没执行 `scripts/supabase_schema.sql`，或 table 名不是 `model_catalog` |
| `error` HTTP 401/403 | anon key 错、RLS 策略未创建、或表 `enabled` 为 false |
| `error` 没有 `id='latest'` 记录 | 还没发布；运行 `publish_catalog.py` |
| `error` 「远程目录校验失败」 | payload 缺字段/重复 id/未知分类；本地先 `python -c "from local_ai_hub.catalog import validate_catalog, ..."` 检查 |
| `stale` | 忘了提高 `version`；每次发布必须 `version + 1` |
| 发布脚本 401/403 | 用了 anon key 而不是 service_role，或 key 所在项目 URL 不匹配 |
| 发布脚本 409 | `on_conflict=id` 或主键冲突；确认 `id` 与 `--id` 一致，或改用 `Prefer: resolution=merge-duplicates`（脚本已带） |
| 发布脚本「远程版本高于本地」 | 远程已是更高版本；先拉取/合并目录并提高 `version`，确需覆盖才加 `--force` |
| `error` 「网络访问已禁用」 | 环境变量 `LAH_DISABLE_NETWORK=1` 生效中，取消后重试 |
| 同步后没看到新模型 | 新模型可能因硬件 fit 不满足或已安装被过滤；看 `/api/v1/models` 与 `tiers --tier extreme` |
| 客户端重启又变回旧目录 | 检查 `~/.local-ai-hub/remote_catalog.json` 是否写入成功（目录权限） |