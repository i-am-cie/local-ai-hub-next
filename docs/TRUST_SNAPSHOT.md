# 签名可信快照（Trust Snapshot，v0.28.0）

## 格式与签名

```json
{
  "schema": "lah.trust_snapshot",
  "version": 1,
  "generated_at": "2026-12-28T13:34:58Z",
  "expires_at": "2027-01-11T13:34:58Z",
  "payload": {
    "benchmarks": [],
    "recipes": [],
    "skill_index": [],
    "mcp_index": [],
    "blacklist": []
  }
}
```

- 签名：`Ed25519(sign_key, b"lah-trust-snapshot-v1:" + canonical_json(envelope))`，`canonical_json` 为 UTF-8、`sort_keys=True`、无多余空格；签名文件为 128 位十六进制文本（`trust_snapshot.json.sig` / `trust-snapshot.json.sig`）。
- 公钥：复用现有发布公钥 `6101ff5299c7ba20f4350eef6229cffd91d63678aede5fe3a45c20ac1541371c`（`security/trusted_keys.py` 的发布公钥/环境变量可覆盖）。
- 客户端模块：`src/local_ai_hub/trust_snapshot.py`（公开仓只包含此验签/缓存/合并客户端与公开迁移）。

## 校验与缓存规则

1. 大小不超过 2MB；`schema == "lah.trust_snapshot"`；`version` 为正整数；`expires_at > generated_at`；`payload` 存在且五个列表字段类型正确。
2. 在线获取后严格验签；验签失败、schema 不符、过期、`version < highest_version`（已应用/已记录最高版本）一律拒绝，不覆盖缓存与状态。
3. 通过后先原子写入 `trust_snapshot.json` / `.sig`（同目录临时文件 + `os.replace`），再原子写 `trust/state.json` 记录 `highest_version`。
4. 离线回退顺序：最近一次已验签缓存（`source=cache`，过期时 `fresh=false`）→ 包内已签名初始快照（`source=builtin`）→ 空安全默认值（`verified=false`）。
5. `payload.recipes` 仅在 `verified && fresh` 时与本地安全默认配方合并（`merge_recipes`），附带 `snapshot_version` 与 `snapshot_updated_at`；未验签或过期不覆盖本地默认。

## 配置

| 变量 | 说明 |
| --- | --- |
| `LAH_TRUST_SNAPSHOT_URLS` | 逗号分隔的可选源列表（每个源为 `trust-snapshot.json` 完整 URL，脚本签名地址为其加 `.sig`；或传基础目录 URL，自动追加 `/trust-snapshot.json` 与 `/trust-snapshot.json.sig`） |
| `LAH_TRUST_SNAPSHOT_URL` | 额外优先源（例如 Supabase Storage 公开对象或 CDN 地址），不设置时默认官方 GitHub Release latest 地址 |
| 默认源 | `https://github.com/i-am-cie/local-ai-hub-next/releases/latest/download/trust-snapshot.json` |

## 接口

- `GET /api/v1/trust-snapshot`：摘要（verification/fresh/source/version/expires/counts/note）。
- `POST /api/v1/trust-snapshot/refresh`：拉取并验签最新快照（失败回退缓存/内置）。
- `GET /api/v1/trust-snapshot/recipes?tier_id=&model_id=`：合并后的配方列表与来源版本。
- `GET /api/v1/trust-snapshot/index?kind=skill|mcp`：可信索引与黑名单。

## 实测库与隐私

- 上传白名单：`report_id, model_id, tier_id, quant, tokens_per_sec, ttft_s, time_512_s, vram_gb, ram_gb, gpu_key, gpu_label, cpu_only, os_name, app_version, created_at`。
- `gpu_key` / `gpu_label` 仅由硬件探测到的规范显卡型号生成；含 serial/uuid/hostname/用户名/路径样式文本时回落 `unknown`；绝不接受序列号、UUID、主机名、用户名、路径、提示词或生成内容。
- 公开迁移：`supabase/migrations/20261228_trust_snapshot_v0280.sql`（幂等；只 INSERT、列级 grant、RLS、聚合 RPC `model_benchmark_rankings`，最小样本阈值 3 可提高到 5；小样本组不返回）。
- 申请到用户 Supabase 项目执行时：在 SQL Editor 粘贴该迁移执行即可，无需暴露 `service_role`。本仓库不包含 `service_role` key。

## 服务端私有发布器（不进公开源码仓与安装包）

- 发布器位于被 `.gitignore` 忽略的 `secrets/trust_publisher.py`（本地仅发布机持有），读取 `secrets/release_ed25519.key`、可选的 `LAH_SUPABASE_URL` 与 `LAH_SUPABASE_SERVICE_ROLE_KEY` 聚合数据，以及私有的 `secrets/trust_data/{benchmarks,skill_index,mcp_index,blacklist}.json`。
- 运行：`python secrets/trust_publisher.py` → 生成/更新：
  - `src/local_ai_hub/data/trust_snapshot.json` + `.sig`（随安装包内置的初始快照，版本递增、有效期 14 天）；
  - `dist/release/trust_snapshot.json` / `trust-snapshot.json` + `.sig`（作为 GitHub Release 资产上传）。
- 版本号单调递增：发布器读取已有内置快照版本并 +1。
- 公开发布仅上传签名后的 `trust-snapshot.json` + `.sig`；`service_role` key、私有精选索引数据、聚合脚本与发布器源码不进入公开仓库或客户端安装包。

## 可信索引与黑名单

- `skill_index` / `mcp_index` 条目字段：`id, name, repo, url, version, commit, sha256, stars, score, audit{status, findings}, permissions, updated_at`。
- `blacklist` 条目可按 `repo / url / sha256 / commit / id / name` 匹配。
- Agent 模式：搜索时黑名单项被过滤，审核通过项优先并显示评分/权限/哈希版本，未收录项标注「未审核」；安装技能/登记 MCP 前黑名单直接拒绝（安装技能在解析 GitHub ref 与下载前即拒绝），未审核来源默认拦截，仅二次显式确认（`second_confirmed=true`）允许且记录「未审核」，通过后仍执行本地 SHA-256、解压防穿越与 `SKILL.md` 静态审计。

## 已签内置初始快照说明（v0.28.0）

- 初始快照由发布器使用真实发布私钥签名（版本 1，有效期 14 天），包含 36 条由内置目录派生的安全配方、5 条技能索引（内置精选/精选 GitHub 参考实现）、2 条 MCP 索引与 0 条黑名单；`benchmarks` 为空（本机无 Supabase 管理凭据，未拉取聚合数据，客户端无样本时显示「暂无」，不伪造）。