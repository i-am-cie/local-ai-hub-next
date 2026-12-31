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
   - 显式 `GRANT ALL PRIVILEGES ON TABLE public.model_catalog TO service_role`，确保发布脚本在较新 Supabase 项目中也能 UPSERT（service_role 仍绕过 RLS，仅用于发布机）；
   - 创建 `anon`、`authenticated` 的只读 `SELECT` 策略（仅 `enabled = true`）；
   - **不创建**任何 anon/authenticated 的 INSERT/UPDATE/DELETE 策略；`service_role` 天然绕过 RLS，仅发布脚本使用。
3. 在 Project Settings → API 复制：
   - Project URL → 客户端与发布脚本共用；
   - `anon` public key（旧版 JWT）或 **publishable key（新版 `sb_public_…`）** → 客户端与发布脚本的读取测试；
   - `service_role` secret key（旧版 JWT）或 **secret key（新版 `sb_secret_…`）** → **只放发布机环境变量（`SUPABASE_SERVICE_ROLE_KEY` / `SUPABASE_SECRET_KEY` / `SERVICE_ROLE_KEY`），绝不放进客户端或 Git**。新版 Supabase 项目中旧 `anon` / `service_role` 可能已不可用，请直接使用 `sb_public_…` / `sb_secret_…`：
     - `supabase_sync.supabase_auth_headers(key, secret=…)` 统一构造 PostgREST 头：旧版 JWT 同时发送 `apikey` 与 `Authorization: Bearer <key>`；新版 `sb_public_…` / `sb_secret_…` 不透明 key **只发送 `apikey` 头**（Supabase 网关只接受该头；发 `Bearer` 反而可能被拒或产生告警）；
     - 发布脚本（`publish_catalog.py` / `publish_release.py`）读 `SUPABASE_SERVICE_ROLE_KEY`，未设置时回退读取 `SUPABASE_SECRET_KEY` / `SERVICE_ROLE_KEY`；
     - 新版 API Keys 不再是 JWT，`scripts/supabase_schema.sql` 因此额外显式 `GRANT ALL PRIVILEGES ON TABLE public.model_catalog TO service_role`（及 `public.app_release`），保证发布脚本在较新项目中也能 UPSERT / SELECT。
     - 客户端 `settings.json` / 控制台 / 环境变量里只放 publishable key，服务端 RLS 仍限制 `anon / authenticated` 只能 `SELECT enabled = true`。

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

保存后以原子写方式写入 `~/.local-ai-hub/settings.json`（POSIX 权限 `0600`）；再次打开时输入框留空表示保持原 key/URL，也可勾选「清除已保存的 Anon Key」或「清除已保存的 URL」（API 字段 `clear_anon_key` / `clear_url`，同时提交新值与清除标志返回 422）；GET 接口只返回 `anon_key_masked`；`settings.json` 出现非 UTF-8 字节时按默认值降级并记录 warning。URL 白名单在所有入口统一生效（`PUT /api/v1/settings/supabase`、`resolve_config` 读取环境变量/设置文件、`SupabaseCatalogClient` 构造）：远程 URL 必须使用 `https://`（localhost 例外），主机只允许合法 DNS 标签组成的 `*.supabase.co`（拒绝反斜杠、`%` 转义、空白、首尾点、连续点、非法标签与尾随换行；自建兼容服务需显式设置 `LAH_ALLOW_CUSTOM_SUPABASE=1`）；端口同样校验：格式非法或尾随冒号被拒，远程主机只允许默认 HTTPS 端口 443（或缺省），localhost 允许任意合法端口；环境变量里的非法 URL 会让同步返回 `error`、状态返回 `config_error`，不会把 anon key 发出。同版本的远程 payload 若与本地摘要不同，`scripts/publish_catalog.py` 会拒绝发布（除非 `--force` 或先提升 `version`）。本地已应用的远程快照在启动时按以下优先级恢复：远程版本高于内置目录则远程优先；版本相同但模型/分类事实摘要（`content_digest`）不同，视为同版本内容刷新，经校验后的远程缓存优先于内置目录（同摘要则保持内置不覆盖）；较旧版本永不覆盖内置/当前目录；未通过 `load_remote_cache` 校验（非法 payload、版本不一致、`envelope.digest` 与 payload 摘要不一致）的缓存整体忽略；启动恢复只读缓存，不重写 `remote_catalog.json`。远程快照还会校验所有外部 `source_url` 为受信任域名的 `https://` 链接，并对 `deploy` 命令字段（Ollama pull tag、llama.cpp repo/file/args、ComfyUI 下载路径、Python entry/下载模板）执行严格白名单校验，其中 `comfyui.note` 仅允许无控制字符、≤160 字符的单行文本，`ollama.pull` 不允许首尾空白，`llama_cpp.args` 只允许显式参数白名单（有界整数标志、枚举值、回环 `--host` 与合法 `--port`，未知 flag/裸 token 被拒）；目录在更新时返回 `changes` 摘要（added/removed/changed 数量与 id 列表）。当远程目录生效时，控制台命令弹窗会显示「以下命令来自远程目录快照」警告并禁用脚本下载按钮。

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
    "payload": { "schema_version": 1, "version": 13, "updated_at": "2026-12-30", "models": [] }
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

## 9. 双源目录在线更新：GitHub 目录源 + 优先 / 回退 + 定时轮询（v0.12.0）

模型目录不再只有 Supabase 一个来源。除了 `public.model_catalog`（PostgREST），还可以直接从 GitHub 读取同一套 catalog schema 的 `model_catalog.json`。

### 9.1 GitHub 目录源三种模式（按优先级）

| 模式 | 配置字段 | 实际请求 | 说明 |
| --- | --- | --- | --- |
| raw 直链（最优先） | `github.raw_url` | 直接 GET 该 `https://` 地址 | 任意 GitHub raw / Pages / CDN 地址，如 `https://raw.githubusercontent.com/i-am-cie/local-ai-hub-next/main/src/local_ai_hub/data/model_catalog.json`；主机须在 GitHub 白名单内（自定义镜像需 `LAH_ALLOW_CUSTOM_GITHUB=1`） |
| 仓库 / 分支 / 路径 | `github.repo` + `branch` + `path` | `https://raw.githubusercontent.com/{repo}/{branch}/{path}` | 默认 `i-am-cie/local-ai-hub-next` / `main` / `src/local_ai_hub/data/model_catalog.json` |
| Release 资产 | `github.release_asset`（如 `model_catalog.json`） | `GET https://api.github.com/repos/{repo}/releases/latest` → 找到同名 `assets[]` → 下载 `browser_download_url` | 适合随版本发布目录快照；最新 Release 无该资产时报错并可回退另一源 |

- 三种模式都解析同一套 schema：既支持直接 `{schema_version, version, updated_at, models, categories…}`，也支持 Supabase 行信封 `{version, updated_at, payload}`（payload 内 `version` 必须与外层一致）；统一走 `validate_catalog(..., trusted_sources=True)` 严格校验，校验失败返回 `invalid`，不替换本地目录。
- 安全限制：只允许 `https://`，主机白名单 `raw.githubusercontent.com / github.com / api.github.com / objects.githubusercontent.com / release-assets.githubusercontent.com`（`LAH_ALLOW_CUSTOM_GITHUB=1` 可放开自定义镜像）；拒绝 URL 内凭据、非 443 端口与 fragment；手动跟随最多 4 次重定向且每一跳重新校验目标主机与协议；响应体流式读取上限 2 MB；404 / 403（限流）/ 429 给出中文可操作报错。

### 9.2 配置（`settings.json` 的 `online` 节点）

```json
{
  "online": {
    "priority": "supabase",
    "fallback": true,
    "poll_minutes": 30,
    "auto_sync": true,
    "github": {
      "enabled": false,
      "repo": "i-am-cie/local-ai-hub-next",
      "branch": "main",
      "path": "src/local_ai_hub/data/model_catalog.json",
      "raw_url": "",
      "release_asset": "",
      "timeout_seconds": 15
    },
    "app_update": {
      "auto_check": true,
      "use_supabase": true,
      "use_github": true,
      "repo": "i-am-cie/local-ai-hub-next",
      "table": "app_release",
      "channel": "latest",
      "timeout_seconds": 15
    }
  }
}
```

- `priority`：`supabase` 或 `github`（先试哪个源）；`fallback`：主源失败（`error / invalid / not_configured / stale`）时是否自动回退另一个源，默认 `true`；`poll_minutes`：后台定时轮询分钟数，`0` 关闭，`1–1440`，默认 `30`；`online.auto_sync` 优先于旧的 `supabase.auto_sync` 与 `SUPABASE_AUTO_SYNC`。
- 环境变量覆盖：`LAH_CATALOG_PRIORITY`、`LAH_CATALOG_FALLBACK`、`LAH_CATALOG_POLL_MINUTES`、`LAH_CATALOG_AUTO_SYNC`、`LAH_GITHUB_CATALOG_ENABLED`、`LAH_GITHUB_REPO`、`LAH_GITHUB_BRANCH`、`LAH_GITHUB_CATALOG_PATH`、`LAH_GITHUB_CATALOG_URL`、`LAH_GITHUB_RELEASE_ASSET`、`LAH_APP_UPDATE_AUTO_CHECK`、`LAH_APP_UPDATE_USE_SUPABASE`、`LAH_APP_UPDATE_USE_GITHUB`、`LAH_APP_UPDATE_REPO`、`LAH_APP_UPDATE_TABLE`、`LAH_APP_UPDATE_CHANNEL`、`LAH_ALLOW_CUSTOM_GITHUB`、`LAH_ALLOW_CUSTOM_UPDATE_HOST` 等（测试与 CI 用）。
- 入口：桌面 / 控制台「在线更新」页「在线更新来源与定时同步」卡（优先源、回退、轮询分钟、GitHub 字段、保存在线更新配置、测试 Supabase 连接、测试 GitHub 连接）；`PUT /api/v1/settings/online`；`POST /api/v1/catalog/test`；CLI `local-ai-hub catalog status|test|sync [--source auto|supabase|github]`；MCP `get_online_update_status / test_catalog_source / sync_catalog_now / update_online_settings`。

### 9.3 同步语义（优先源 + 回退源）

- `sync_catalog(force=False, source=None)`：`source` 为 `auto`（默认）时按 `priority` 先试主源；主源返回 `updated` 或 `up_to_date` 即停；返回 `stale / invalid / error / not_configured` 且 `fallback=true` 时继续尝试另一个**已配置**的源。最终返回结果附 `source_type`（`builtin / supabase / github`）、`tried_sources`、`fallback_used`、`attempts[]`（每个源的状态与消息）。
- **内容变化即刷新**：`content_digest` 对 `categories + models` 做规范化 SHA-256（忽略 `updated_at / disclaimer`）。远程版本更高 → 覆盖；同版本但摘要不同 → 也刷新（`status: "updated"`、`content_changed: true`、消息「目录内容已更新（仍为 vX）」）；同版本同摘要 → `up_to_date`；远端版本更低 → `stale` 拒绝回滚。刷新后逐模型按 `id` 用新快照 facts 整体覆盖（新增 / 下架按校验规则），旧模型字段不会残留。
- **实时轮询**：`HubService` 启动时按 `auto_sync` 与 `poll_minutes` 启动后台守护线程 `CatalogPoller`（`min_gap_seconds` 去抖；同步进行中则跳过本轮；单次失败只计数不抛出；`stop_polling()` 退出）；保存 `online` 配置后立即热重配（间隔 / 开关变化即时生效）；`sync_status().polling` 暴露运行状态、次数、最近错误。手动「立即同步 / 刷新」始终立即拉取，不等轮询。
- 更新生效后清空 `_installed_cache`、本机扫描缓存、档位缓存与推荐列表缓存；`remote_catalog.json` 信封含 `source_type / digest / changes / applied_at`，`reset_remote_catalog` 后 `catalog_source_type = "builtin"` 回退内置目录。
- 离线 / 两源都失败：保留当前本地（或内置）目录，不阻塞启动，`last_sync` 记录 `error` 与中文原因（`online_error` 汇总）。

## 10. 软件本体更新：Supabase `app_release` + GitHub Releases（v0.12.0）

### 10.1 建表与授权

重新执行最新 [`../scripts/supabase_schema.sql`](../scripts/supabase_schema.sql)（幂等，`create table if not exists` + `add column if not exists`）会创建 `public.app_release`：

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | `text primary key default 'latest'` | 渠道 / 记录主键（默认 `latest`，对应 `online.app_update.channel`） |
| `version` | `text not null` | 最新版本号，如 `0.12.0` / `v0.12.0` |
| `title` | `text not null default ''` | 标题 |
| `notes` | `text not null default ''` | 更新说明（客户端展示上限 12000 字） |
| `download_url` | `text not null default ''` | 安装包 `https://` 下载地址（可留空，仅跳 Release 页面） |
| `sha256` | `text not null default ''` | 安装包 SHA-256（64 位十六进制，可留空表示未提供） |
| `size_bytes` | `bigint not null default 0` | 安装包大小（字节，`0` 表示未知） |
| `asset_name` | `text not null default ''` | 安装包文件名 |
| `release_url` | `text not null default ''` | Release 页面地址（`https://`） |
| `prerelease` | `boolean not null default false` | 是否预发布 |
| `published_at` | `timestamptz not null default now()` | 发布时间 |
| `enabled` | `boolean not null default true` | 是否对客户端可见 |
| `created_at` / `updated_at` | `timestamptz` | 记录时间（带 `updated_at` 自动更新 trigger） |

- RLS 与 `model_catalog` 相同：`REVOKE ALL` → `anon, authenticated` 仅 `GRANT SELECT` 且只读 `enabled = true` 的行；显式 `GRANT ALL PRIVILEGES ON TABLE public.app_release TO service_role` 保证新版项目的 `sb_secret_…` / `service_role` 可以发布；无任何客户端写策略。
- 客户端只发 `GET /rest/v1/app_release?id=eq.<channel>&enabled=eq.true&select=...&limit=1`，请求头走 `supabase_auth_headers`（publishable key 仅 `apikey`），响应体上限 256 KB，拒绝重定向；缺表 404 提示执行最新 `supabase_schema.sql`，401/403 提示检查 publishable / anon key 与 RLS。

### 10.2 发布到 `app_release`

```powershell
$env:SUPABASE_URL = "https://<project-ref>.supabase.co"
$env:SUPABASE_SECRET_KEY = "sb_secret_…"   # 或旧版 SUPABASE_SERVICE_ROLE_KEY；仅发布机，绝不进客户端/Git

python scripts/publish_release.py --dry-run --exe dist\LocalAIHub.exe `
    --notes "模型目录双源在线更新；软件本体支持 Supabase / GitHub Releases 检查更新" `
    --release-url https://github.com/i-am-cie/local-ai-hub-next/releases/latest

python scripts/publish_release.py --exe dist\LocalAIHub.exe `
    --download-url https://github.com/i-am-cie/local-ai-hub-next/releases/download/v0.12.0/LocalAIHub.exe
```

- 默认版本号取 `config.APP_VERSION`（可用 `--version` 覆盖）；`--exe` 自动计算 `size_bytes` 与 `sha256`，也可用 `--sha256` 显式指定；`--notes` / `--notes-file` 二选一；`--prerelease`、`--disabled`、`--table`、`--id`（渠道）、`--force` 可选。
- 默认拒绝降级（远端已发布版本更高时中止，`--force` 才覆盖）；请求 `follow_redirects=False` 拒绝 3xx；错误信息对 key 脱敏（仅保留首尾各 2 位）；输出不打印完整 key。

### 10.3 GitHub Releases 来源

- `GET https://api.github.com/repos/{repo}/releases/latest`（`online.app_update.repo`，默认 `i-am-cie/local-ai-hub-next`；`use_github` 控制开关）：`tag_name` 解析版本（`v0.12.0` → `0.12.0`，非法 tag 报错）；`body` 作为更新说明；`html_url` 作为 Release 页面；`assets[]` 中优先取 `LocalAIHub.exe`（否则首个 `.exe`），跳过 draft。
- SHA-256 依次尝试：asset 的 `digest: "sha256:<hex>"`（GitHub 原生）→ 同名伴随资产 `<exe>.sha256` / `sha256sums.txt` / `SHA256SUMS.txt`（按文件名匹配行，兼容 `hash  filename` 与单独一行）→ Release 说明中的 64 位十六进制摘要。都没有时 `sha256_status = "missing"`（客户端仍可下载，但安装需二次确认 `allow_unverified`）。
- 两源都查：`check_app_update(paths, sources=None)` 同时查询启用源，取版本最高者为 `latest{source, source_label, title, notes, published_at, release_url, download_url, asset_name, size_bytes, sha256, sha256_status, prerelease}`，`sources[]` 逐源结果、`errors[]` 逐源错误；**本地版本高于或等于远端均不算可更新**（`update_available: false`，`comparison: "older" | "same"`）；`app_update_status()` 按当前运行版本重算比较并附 `last_download / install_plan`。
- 下载与安装：`validate_download_url` 仅允许 `https://`、默认 443、无凭据、主机为 GitHub 下载域或 `*.supabase.co`（自定义镜像需 `LAH_ALLOW_CUSTOM_UPDATE_HOST=1`）；`download_app_update` 流式写入 `<data_dir>/updates`（`.part` 临时文件，上限 300 MB，手动跟随 ≤5 次重定向且逐跳复验），远端提供 SHA-256 时强制校验，不匹配删除 `.part` 且不碰已有文件，通过后原子重命名（`sha256_status: "verified" | "missing"`）；`install_app_update(confirm=True)` 重算文件 SHA-256，未提供 SHA-256 时必须 `allow_unverified=True`；非 Windows 打包版返回 `status="manual"` 与手动替换指引；Windows 打包版仅生成并调度 `<data_dir>/updates/apply_update.bat`（等进程退出 → 备份 `.bak` → 最多 30 次重试 `copy /Y` → 成功 `start` 并自删 → 失败回滚 `.bak`），**绝不静默覆盖正在运行的 EXE**。
- 入口：桌面顶栏更新横幅（启动非阻塞检查；失败静默）；「在线更新」页「软件本体更新」卡（检查 / 下载 / 安装并重启 / 打开 Release 页面 / 打开保存位置）；设置页「关于」卡片「检查软件更新」与「前往「在线更新」页」；REST `GET /api/v1/app-update/status`、`POST /api/v1/app-update/{check,download,install}`；CLI `local-ai-hub update status|check|download|install [--confirm] [--allow-unverified] [--no-launch] [--output DIR]`；MCP `check_app_update / download_app_update / install_app_update`（写工具受 `mcp_write_access` 门控，`install_app_update` 必填 `confirm`）。

### 10.4 排错速查（在线更新 / 软件更新）

| 现象 | 排查 |
| --- | --- |
| 目录同步 `not_configured`（双源） | Supabase URL/key 与 GitHub 源都没配：至少配置一个源（GitHub 需 `github.enabled=true` 且填了仓库或 raw 直链） |
| GitHub 源 403/429 | 未登录 API 限流（60 次/小时）；改用 `raw_url` 直链或稍后重试；检查仓库/分支/路径是否正确、仓库是否公开 |
| GitHub 源 `invalid` | `catalog.json` 未通过 `validate_catalog`（版本、字段、source_url 白名单），或外层 version 与 payload 不一致 |
| 同版本不刷新 | 内容摘要相同视为 `up_to_date`；确需强制覆盖用 `sync --force` 或把 `version + 1` |
| 轮询不生效 | 检查 `online.poll_minutes`（0 = 关闭）与 `online.auto_sync`；`GET /api/v1/catalog/status` 的 `polling.running` / `interval_seconds` |
| 软件更新 `not_configured` | Supabase 未配置且 GitHub 仓库为空，或两源都被 `use_supabase / use_github` 关闭 |
| 软件更新 404（Supabase） | 未在新项目执行最新 `scripts/supabase_schema.sql`（缺 `app_release` 表），或该渠道没有 `id=<channel>` 记录 |
| 软件更新 401/403（Supabase） | 客户端用了 secret key 之外的问题：确认是 publishable / anon key、URL 匹配、RLS 已建、记录 `enabled = true` |
| 下载报「仅允许 https」/「主机不在白名单」 | 下载地址须为 `https://` 且属于 GitHub 下载域或 `*.supabase.co`；自建镜像设 `LAH_ALLOW_CUSTOM_UPDATE_HOST=1` |
| 下载报 SHA-256 不匹配 | 服务器文件与远端记录的 `sha256` 不一致，已删除临时 `.part` 文件，当前版本不受影响；核对发布记录后重试 |
| 安装被拒「未校验」/「缺少确认」 | 远端未提供 SHA-256 时需显式确认未校验安装（桌面二次确认 / CLI `--allow-unverified` / MCP `allow_unverified=true`）；安装始终要求用户确认 |
| 安装后还是旧版本 | 桌面打包版才会自动生成替换脚本（`<data_dir>/updates/apply_update.bat`）；非打包源码运行返回 `manual` 指引，请按提示手动替换；检查当前 EXE 是否被其他进程占用 |

## 11. 反馈中心（v0.24.0，v0.25.0 安全加固）

除模型目录与软件本体更新外，反馈中心可选把工单与附件元信息写入同一个 Supabase 项目（`backend=supabase`）。该能力随 v0.24.0 已发布；v0.25.0 追加了幂等加固迁移 [`../supabase/migrations/20261227_feedback_hardening.sql`](../supabase/migrations/20261227_feedback_hardening.sql)（列级 INSERT 授权、严格 INSERT 策略、附件归属校验、Storage 路径正则、数据库端按 `client_id` 限流），旧迁移文件保留不变。

### 11.1 远端对象与权限概要

迁移文件（按顺序执行，均幂等可重复执行）：
1. [`../supabase/migrations/20261227_feedback.sql`](../supabase/migrations/20261227_feedback.sql)（v0.24.0 初始建表 / RLS / RPC / 桶）。
2. [`../supabase/migrations/20261227_feedback_hardening.sql`](../supabase/migrations/20261227_feedback_hardening.sql)（v0.25.0 安全加固；必须在旧迁移已应用的项目上追加执行）。

| 对象 | 说明 |
| --- | --- |
| `public.feedback` | 工单主表：`ticket`（`FB-YYYYMMDD-<6..12 位大写 hex>`；v0.24.x 客户端 6 位，v0.25.0 起 8 位）、`lookup_token_hash`（64 位 hex，只存令牌哈希）、类型 / 标题 / 描述 / 复现步骤 / 期望 / 实际 / 联系方式 / 环境 / 日志节选 / 附件元信息 JSONB / 管理列 `status` `priority` `admin_note` `fix_version` / 时间戳；全表 CHECK 约束 |
| `public.feedback_attachments` | 附件元信息：`ticket` 外键（`on delete cascade`）、`idx`（0–2）、文件名、`size_bytes`（≤10MB）、MIME 白名单、`sha256`、`storage_path`、`kind`；`unique(ticket, idx)` |
| `feedback-attachments` 桶 | 私有桶（`public=false`，10MB 上限，MIME 白名单）；对象路径 `{ticket}/{sha256}-{idx:02d}-{safe_name}` |
| `public.feedback_status(p_ticket, p_token_hash)` | SECURITY DEFINER STABLE RPC；仅当工单号与令牌哈希同时匹配才返回 `ticket / status / fix_version / admin_note / created_at / updated_at`，不暴露描述、日志、联系信息或附件路径 |
| `feedback_private` schema | v0.25.0 新增的私有 schema（不暴露给 PostgREST，不会被当作 RPC 探测）：`ticket_accepts_attachments(ticket)`、`enforce_feedback_rate_limit()` 触发器函数、`prune_old_feedback(keep_days)` 维护函数（仅 `service_role` 可执行） |

**权限模型（与目录同步相反：反馈匿名端只写不读）**：

- RLS 启用；`anon` / `authenticated` **列级** `GRANT INSERT`：只能写业务列（`ticket, lookup_token_hash, type, title, description, repro_steps, expected, actual, contact, allow_contact, source, app_version, os, arch, environment, log_excerpt, attachments, client_id`），不能写 `status / priority / admin_note / fix_version / created_at / updated_at` 等管理列，也不能写 `feedback_attachments` 的 `id / created_at`；策略仅 `for insert`——**不创建**任何 anon/authenticated 的 SELECT / UPDATE / DELETE 策略；附件内容与元信息只能由 `service_role` / 后台读取。
- `public.feedback` INSERT 策略（v0.25.0 收紧）：`status='pending'`、`priority/admin_note/fix_version` 为空、`ticket/lookup_token_hash` 正则、`type`/`source` 枚举（`source ∈ desktop/cli/web/api/other`）、标题 1..80、描述 1..4000、其它文本列长度上限、`client_id` 为 `^[A-Za-z0-9._-]{8,64}$`（桌面端为 `uuid4().hex`）、`attachments` 为 JSON 数组且 ≤3 项 / ≤16KB、`environment` 为白名单键对象且 ≤4KB。
- `public.feedback_attachments` INSERT 策略（v0.25.0）：父工单必须存在且为 24 小时内新建；`storage_path` 必须等于 `{ticket}/{sha256}-{idx:02d}-{安全文件名}`（正则校验）；`name` 1..120 且不含路径分隔符；`kind` 枚举。
- Storage：`storage.objects` 仅给 anon/authenticated 创建 INSERT 策略，条件为桶名 `feedback-attachments`、对象路径匹配 `^FB-[0-9]{8}-[A-F0-9]{6,12}/[0-9a-f]{64}-0[0-2]-[A-Za-z0-9._-]{1,80}$` 且对应工单为 24 小时内新建；同样不开放列举 / 读取 / 覆盖 / 删除。
- 数据库端限流（v0.25.0）：`public.feedback` 的 `BEFORE INSERT` 触发器按 `client_id` 限流——10 分钟内 ≤3 条、24 小时内 ≤20 条（`pg_advisory_xact_lock` 串行化同一 `client_id` 并发写入），超限报 `P0001`；客户端/服务端仍另有限流（自建反馈服务器为每 IP 滑动窗口）。
- 清理策略（v0.25.0）：`select * from feedback_private.prune_old_feedback(180);` 仅 `service_role` / SQL Editor 可调用，删除超期工单（附件元数据级联删除）并返回对应 `storage_paths`，由维护者据此清理 Storage 对象；
- `service_role` 全权访问，仅用于服务端 / 发布机清理与运维；客户端绝不携带。

### 11.2 执行迁移（需要项目 owner 权限）

1. 登录 Supabase 控制台进入项目 → **SQL Editor** → New query，粘贴 `supabase/migrations/20261227_feedback.sql` 全文并运行（v0.24.0 项目已执行，可跳过）；或在已登录 CLI 的机器上执行 `supabase db push`。
2. v0.25.0 起在**旧迁移之后**再执行 `supabase/migrations/20261227_feedback_hardening.sql` 全文（幂等，可重复运行）。文件末尾注释带有迁移后自检 SQL：预期 `bucket=1`、`anon_insert_columns=18`（`feedback` 表 18 个可写列）、`private_functions=3`，且 anon 写管理列会被列级权限拒绝（`permission denied` / 42501）。
3. 脚本幂等：建表、索引、RLS 策略、触发器、RPC 与桶均使用 `if not exists` / `drop policy if exists` / `on conflict do update` / `create or replace`，可重复运行。
4. 非 Supabase 的自建 Postgres 环境若没有 `storage` schema，Storage 桶与对象策略段会报错，可跳过该段（两张 `public.feedback*` 表与 RPC 不依赖 storage）。
5. 客户端在反馈设置或 CLI 填写 **Project URL + 公开 anon / publishable key**（`sb_publishable…` 或旧版 anon JWT，JWT 的 `role` 必须为 `anon` 或 `authenticated`，缺失或其他 role 一律拒绝）；客户端在构造请求前拒绝 `sb_secret_…` / `service_role` / JWT `role=service_role` 的密钥。`service_role` secret key 只放服务端环境变量，不进客户端、不进 Git、不进 `settings.json`。
6. v0.25.0 客户端不再向 Supabase 显式写入 `status` 等管理列（由表默认值填充），与列级 INSERT 授权一致。

### 11.3 健康检查与排错

- 客户端健康检查：`POST /rest/v1/rpc/feedback_status` 携带哑参数探测（迁移已撤销 anon 的 SELECT 权限，不能再查表）。
  - **200** 且响应为合法 JSON：反馈后端就绪；
  - **404** 或 **`PGRST202` / `PGRST205`**：表 / RPC 尚未就绪——按 11.2 执行迁移 SQL；
  - **401 / 403**：公开 key 不匹配项目、RLS / RPC 执行授权未创建或 key 被拒；
  - **200 但响应不是合法 JSON**：判为不可用；其他状态：响应 `message/error/hint/code` 截断后给出中文说明，不回显 key。
- 写入链路（成功时）：**先写 `feedback` 工单行** → 上传附件到私有桶（`x-upsert: false`，409 视为幂等重试成功）→ 写 `feedback_attachments` 元信息行。v0.25.0 起 Storage 对象与附件元信息策略都要求父工单已存在且为 24 小时内新建，因此工单行必须先落库；重试复用同一 ticket，重复写库（409）与重复上传（409）均按幂等处理，上传失败时 outbox 重试会再次以同一 ticket 写工单（幂等 409）并复用相同 Storage 路径。
- 状态回查：本机镜像凭 `client_lookup_token` 调 RPC `feedback_status`；令牌不符不返回任何行。

### 11.4 当前项目状态

- 项目 owner 已在 SQL Editor 执行并校验反馈中心迁移：旧迁移 `20261227_feedback.sql`（`public.feedback` / `public.feedback_attachments` 两表、anon/authenticated 仅 INSERT 无 SELECT、`feedback_status` RPC、私有桶 `feedback-attachments`）+ v0.25.0 加固迁移 `20261227_feedback_hardening.sql`（事务内幂等执行 `Success. No rows returned`；文件末尾自检结果 `bucket=1, policies=6, anon_insert_columns=18, private_functions=3`，0 errors）。
- v0.25.0 加固后的真实 Supabase 冒烟已通过（2026-12-27，anon key）：
  - 负面：anon `SELECT` `feedback` / `feedback_attachments` 均 401 `42501`；带 `status` / `priority` / `admin_note` / `fix_version` 的 INSERT 均 401 `42501`（列级授权拒绝）；`source=evil`、非法 ticket 格式、标题超 80、environment 含未知键、`client_id` 过短、`lookup_token_hash` 非 64 hex、`attachments` 超过 3 项均被 RLS 策略拒绝；插入无父工单的 `feedback_attachments` 元信息被拒；Storage 任意路径与「路径合法但工单不存在」的上传均 400 `AccessDenied`；anon `UPDATE` / `DELETE` `feedback` 均 401 `42501`。
  - 正面：用 v0.25.0 `FeedbackService`（`backend=supabase`，独立 `client_id=smoke0250-20261227-main`）提交含真实 PNG 截图 + 日志附件（日志内 `api_key=sk-…` 已脱敏）的工单 **`FB-YYYYMMDD-XXXXXXXX`** 成功（8 位 hex 工单号、`queued=False`、`status=pending`）；本地镜像记录 2 个 Storage 路径：`FB-YYYYMMDD-XXXXXXXX/c414cd0e204de974f73753c7e28d7638e7b3691bb8b1a2bab6b25bb7fed7ce77-00-smoke-screenshot.png`、`FB-YYYYMMDD-XXXXXXXX/5d15dafc2417b2f522fc6c1afea1560bbbe0fde14e184e92d64ff25cd704121d-01-smoke-client.log`；`sync()` 回查 `refreshed=1`；RPC `feedback_status` 用正确令牌返回 `status=pending`（`fix_version/admin_note` 为空，`created_at/updated_at` 由数据库默认值填充），错误令牌返回空。
  - 说明：该冒烟工单为测试数据，可由维护者用 `select * from feedback_private.prune_old_feedback(...)` 以外的手工 SQL（`service_role` / SQL Editor）按需清理；触发限流（同 `client_id` 10 分钟 3 条 / 24 小时 20 条）在冒烟中未触发。
- 旧版测试工单已由 owner 在 SQL Editor 清理（`remaining_old_smoke=0`）；其 Storage 对象因 RLS 无 SELECT 且 Supabase 禁止直接 SQL 删除，不在本轮处理。
- 服务端运维所需的 `service_role` 权限仅用于后台管理与桶内孤儿对象清理，不进入客户端；部署新项目时请按 11.2 的步骤在你自己的 Supabase 项目中执行。

### 11.5 引导模型实测匿名数据集（v0.26.0）

- 迁移文件：`supabase/migrations/20261228_model_benchmarks.sql`（幂等）。表 `public.model_benchmarks` 只保存 `report_id / model_id / tier_id / tokens_per_sec / ttft_s / time_512_s / vram_gb / ram_gb / cpu_only / os_name / app_version / created_at`，不含用户名、主机名、路径、提示词、生成内容或 GPU/CPU 型号。
- 权限：`REVOKE ALL` 后仅对 `anon, authenticated` 授予上述 12 列的 `INSERT`；RLS 策略 `model_benchmarks_insert_anon` 允许插入；表与列均无 `SELECT / UPDATE / DELETE`。聚合 RPC `public.model_benchmark_stats(p_model_ids text[])` 仅返回 `samples >= 3` 的每模型样本数、平均生成速度与平均首 token 延迟。
- 已应用并验证：迁移在 Supabase SQL Editor 返回 `Success. No rows returned`；匿名 RPC 返回 200 `[]`；匿名直接 `SELECT` 返回 401 `42501`；匿名插入负数速度在权限通过后被 check 约束拒绝（400 `23514`，未写入脏行）。

### 11.6 信任快照与硬件实测排行（v0.28.0）

- 公开迁移：`supabase/migrations/20261228_trust_snapshot_v0280.sql`（幂等；默认不自动应用，需在你自己的 Supabase 项目 SQL Editor 中手动执行）。
- 新增列：`quant`（1–48 字符，`[A-Za-z0-9_. +-]`）、`gpu_key`（1–64 小写 slug `[a-z0-9-]`）、`gpu_label`（1–64，check 约束拒绝 serial/uuid/hostname/users 路径/盘符路径/home 路径）。
- 权限：表 `REVOKE ALL`（含 `public`）后仅对 `anon, authenticated` 授予 15 个白名单列的 `INSERT`；RLS 仅 `model_benchmarks_insert_anon` INSERT 策略（带长度校验）；无 `SELECT / UPDATE / DELETE` 表或列权限。写入只能走 PostgREST INSERT，读取只能走聚合 RPC。
- `model_benchmark_rankings(p_model_ids text[], p_gpu_key text, p_min_samples integer)`（`security definer set search_path=public`）：按 `(model_id, gpu_key, RAM 8GB 档位, quant)` 聚合，阈值 `greatest(3, least(5, p_min_samples))`，返回 `samples / avg_tokens_per_sec / median_tokens_per_sec / avg_ttft_s / median_ttft_s / avg_time_512_s`；小样本组不返回（抑制指纹化）。
- 旧 `model_benchmark_stats(p_model_ids)` 保持兼容（`samples >= 3`），已收回 `public` 执行权限并仅授权 `anon, authenticated`。
- 发布器使用服务端私有 `service_role` key（仅环境变量 `LAH_SUPABASE_SERVICE_ROLE_KEY`）读取聚合结果写入签名快照；客户端只使用 `anon` key，`service_role` 不随包、不进公开仓库。
- 可信快照格式、验签、缓存与黑名单详见 [`docs/TRUST_SNAPSHOT.md`](TRUST_SNAPSHOT.md)。

### 11.7 账号与云服务 MVP（v0.29.0，可选）

- 公开迁移：`supabase/migrations/20261228_cloud_v0290.sql`（幂等；默认不自动应用，需在你自己的 Supabase 项目 SQL Editor 中手动执行）。
- 表：`user_settings`（按 `user_id + device_id` 的白名单配置）、`task_history`（任务摘要，无本机绝对路径/日志）、`remote_sessions` / `remote_commands`（手机配对会话与有限控制指令）、`workspaces` / `workspace_members` / `workspace_tasks` / `workspace_audit`（团队共享工作区）、`cloud_rate_limits`（内部限流计数）。
- RLS 与权限：所有私有表启用 RLS；`user_settings`/`task_history`/`remote_sessions`/`remote_commands` 仅本人（`user_id = auth.uid()`）；工作区表仅成员 `SELECT`（`SECURITY DEFINER` 函数 `is_workspace_member` / `is_workspace_owner` 防递归）；`workspaces/workspace_members/workspace_tasks/workspace_audit` 对 `authenticated` 仅授予 `SELECT`，全部写入走带限流与角色校验的 SECURITY DEFINER RPC；`cloud_rate_hit` 已撤销 public/anon/authenticated 执行权限。
- 手机端：`pair_remote_session`（6 位一次性配对码 → 24 小时短时令牌，服务端仅存哈希、10 分钟过期、最多 5 次尝试）、`mobile_list_tasks`、`mobile_enqueue_command`（仅 `pause/resume/cancel/approve`，校验任务归属、待处理上限 5、每分钟限流）、`mobile_list_commands`；`desktop_poll_commands` 仅 `authenticated` 并用 `auth.uid()` 限定本人设备。
- 客户端只使用公开 anon / publishable key，拒绝 `service_role`；令牌用 Windows DPAPI 存于本机 `data/cloud/session.bin`，不写日志。
- 详细配置、API 与验证步骤见 [`docs/CLOUD.md`](CLOUD.md)。