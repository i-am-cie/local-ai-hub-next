# Security Policy

## Supported versions

Security fixes are applied to the latest release on `main`.

## Reporting a vulnerability

Please do not open a public issue for security problems. Use GitHub's
**Security → Report a vulnerability** (private advisory) on
`https://github.com/i-am-cie/local-ai-hub-next`, or contact the maintainer
through a private channel listed on their GitHub profile. Include a concise
description, reproduction steps, and affected version.

## Threat model notes

Local AI Hub is a localhost tool by default:

- Host header validation restricts requests to loopback hosts unless the
  operator explicitly passes `--allow-host` when binding a non-loopback address.
  **`--allow-host` is not authentication or access control**: it only checks
  the request's own `Host` header (plus same-origin `Origin`/`Referer` for
  writes), so any LAN client can spoof those headers. Only exact hostnames/IPs
  are accepted; wildcard patterns such as `*` or `?` are rejected by the CLI
  and filtered out by the API. Prefer binding loopback, and when binding a LAN
  address enable `--token` / `LAH_API_TOKEN`: the token must consist of
  visible ASCII characters (33–126) and is rejected at startup otherwise
  (a non-ASCII token previously made every protected request fail with
  500). All `/api/*` routes except `/api/health` then require
  `Authorization: Bearer <token>` or `X-API-Token` (401 otherwise);
  comparisons use UTF-8 byte-level `secrets.compare_digest`, so malformed
  non-ASCII headers still return 401. Legacy `lah_api_token` cookie transport was
  removed; the console keeps the token in `sessionStorage` and accepts
  `#token=` once. The frontend never reads `?token=` from the query string, and a logging filter masks token-like query parameters (`token=***`) on uvicorn access/error logs. Only bind to a non-loopback address on a trusted LAN.
- Mutating HTTP methods require a same-origin `Origin` (or `Referer`) header
  whose netloc matches the request `Host` and whose hostname is in the allowed
  host list; missing or cross-origin headers are rejected with 403. There is no
  wildcard CORS. API requests carrying `Sec-Fetch-Site: cross-site` (including
  cheap-looking GETs such as `/api/v1/hardware?refresh=true`) are rejected with
  403 before any probe runs.
- In non-loopback (LAN) mode, GET responses still include absolute local model
  paths and tool paths (which may contain the OS username). Do not expose the
  service to the public internet; firewall it to trusted hosts or keep the
  default `127.0.0.1` binding.
- Non-static responses carry `Cache-Control: no-store`.
- Partial scans via HTTP are restricted to configured model roots, never
  overwrite the full scan cache, and `roots: []` is rejected with 422. CLI
  `scan --roots` persists its result as the new local scan cache.
  `PUT /api/v1/settings/roots` only accepts existing directories, caps model
  roots at 16, can save without rescanning (`rescan: false`), and scanner runs
  have a 20-second time budget plus item/root caps; truncated scans expose
  `truncated` and `truncated_reason` (`deadline` / `root_limit` / `item_limit`),
  and `timed_out` is reserved for a real deadline.
- The dashboard/API omit the machine hostname. `GET /api/v1/local-models`
  omits the full `items` array unless `include_items=true` is passed.
- `/docs` and `/redoc` serve Swagger UI / ReDoc assets from `/static/vendor/`
  (no external CDN). Only those two static HTML pages get a CSP that allows
  inline bootstrap scripts; all other responses keep `script-src 'self'`.
- Supabase sync streams responses with a 2 MB cap, refuses redirects
  (`follow_redirects=False`) so `apikey`/`Authorization` headers cannot follow a
  cross-origin redirect, and URL-quotes table names.
- `scripts/publish_catalog.py` (which handles `service_role` keys) reuses the
  same `validate_catalog(..., trusted_sources=True)` gate as the client, so it
  cannot publish a snapshot that clients will reject; it enforces `https://`
  with no URL credentials, quotes table names, disables redirects, and refuses
  3xx responses on both GET and POST.
- `LAH_DISABLE_NETWORK=1` blocks all outbound Supabase requests.
- Supabase URL settings accept `https://*.supabase.co` (or localhost) by
  default; self-hosted hosts require `LAH_ALLOW_CUSTOM_SUPABASE=1`. The same
  validation runs in the HTTP settings route, `resolve_config()` (environment
  and settings file) and `SupabaseCatalogClient.__init__`, so environment
  variables cannot bypass the host allowlist. Hostnames reject malformed ports
  and trailing colons; remote hosts allow only the default HTTPS port 443 (or
  no explicit port), while localhost accepts any valid port. Invalid
  configuration is reported as `config_error` without sending the anon key.
  Saved anon keys are never returned by the API; use the explicit
  `clear_anon_key` or `clear_url` options to remove saved values (submitting a
  new value together with the corresponding clear flag is rejected with 422).
- Remote catalog snapshots validate external `source_url` values as HTTPS links
  on trusted hosts (`huggingface.co`, `github.com`, `ollama.com`), reject
  `NaN`/`Infinity` numbers, and enforce strict command templates for
  `deploy.*` fields (Ollama pull tags, llama.cpp repo/file/args/exe/script,
  ComfyUI download paths, Python entry/download placeholders). Remote
  `comfyui.note` is limited to a single line (no control characters, max 160
  chars) and `ollama.pull` is matched against the raw unstripped value;
  launch-command comments collapse note text to one line so a crafted note
  cannot inject shell commands. Remote `llama.cpp.args` must pass an explicit
  whitelist (bounded integer flags, enum values, loopback-only `--host`,
  `--port` 1–65535, list-of-strings shape); unknown flags or bare tokens are
  rejected while local catalogs remain permissive. Release/workflow and remote
  field regexes use `\Z` so trailing newlines cannot slip through. When a
  remote snapshot is active, the console command dialog shows a remote-source
  warning and disables script downloads. Malformed payloads are rejected before
  replacement and report a `changes` summary before/after updating.
- `scripts/supabase_schema.sql` explicitly revokes all table privileges from
  `anon` and `authenticated` before granting `SELECT`, and the client query
  also sends `enabled=eq.true` in addition to the RLS policy; catalog, scan
  cache, remote cache, and `tiers.json` parsing rejects `NaN`/`Infinity` so a
  malformed JSON file cannot trigger a serialization 500.
- Downloaded PowerShell launch scripts are saved with a UTF-8 BOM (`.sh`
  scripts are not), so Windows PowerShell 5.1 does not misdecode Chinese
  comments or CJK model paths. `{PYTHON}` resolves `LAH_PYTHON` >
  `local_overrides.python_exe` > `sys.executable`, matching the environment
  panel. `serve` performs its initial scan in a background thread by default
  (`--no-scan` disables it). A corrupt `scan_cache.json` is quarantined as
  `scan_cache.json.corrupt` and left empty instead of triggering a synchronous
  startup rescan; only `auto_scan=True` starts the background rebuild.
  `scripts/publish_catalog.py` rejects records above the client 2 MB limit and
  upserts `enabled: true` so disabled snapshots are re-enabled. `local-ai-hub export`
  redacts the hostname and arbitrary Windows/POSIX/UNC absolute paths to
  basenames by default, maps user-home roots (`C:\Users\<name>`, `/Users/<name>`,
  `/home/<name>`) to `<用户目录>` so Windows usernames do not leak through
  `model_disk_root` or diagnostic notes, and uses a token-classifying path
  scanner that handles spaced, quoted, parenthesized, comma-containing and CJK
  paths while preserving Chinese slash prose such as `图像 / 视频 / 3D` and URLs;
  bare drive mounts are never used as replacement prefixes. `--raw` is opt-in. Malformed
  `settings.json` (invalid UTF-8 bytes, top-level non-object or non-dict
  `supabase` node), `local_overrides.json`, and `remote_catalog.json` (invalid
  UTF-8 / bad JSON / invalid payload) degrade with `config_error` or a warning
  instead of crashing startup. On Windows,
  `settings.json` keeps the per-user profile ACL (POSIX files are `0600`); OS
  keyring/DPAPI storage is not implemented, so protect the user profile and
  never use service_role keys on clients.
- `scripts/check_vendor.py` verifies the hashes of self-hosted Swagger UI /
  ReDoc bundles against `scripts/vendor_manifest.json`; both bundles ship their
  upstream license texts and `VENDORED.md` next to the JS files.
- `service_role` keys must never be stored in `settings.json`, shipped in the
  client, or committed. Only the publish script reads them from the environment.

When filing bugs, redact usernames, local paths, project URLs, and API keys.

---

## 技术安全说明（中文完整版）

> 本文件是仓库唯一的安全文档；`docs/SECURITY.md` 仅保留兼容指引，避免两份内容漂移。

> 适用版本：v0.12.7 起；当前基线 v0.21.0（2026-12-25，硬件个性化推荐 + 外部分发终验整改）。v0.21.0 不改变信任根、签名密钥与完整性校验流程，随干净重打包刷新完整性清单并重新签名。本文件描述 Local AI Hub 内置的防逆向 / 防篡改组合防护的目标、分层、密钥管理、降级行为、可选授权边界与 A/B 评估结论。用户侧使用与排障见 [`USER_GUIDE.md`](USER_GUIDE.md)「安全与完整性」，开发者构建 / 签名 / 发布流程见 [`DEVELOPMENT.md`](DEVELOPMENT.md)「安全构建 / 签名 / 发布」。

## 1. 安全目标与边界声明

**目标**：提高安装包被拆包、篡改、替换下载源的成本，让被改动 / 被替换的副本在启动与更新环节能被识别并安全降级，而不是静默崩溃或继续联网更新。

**边界（务必先读）**：

- **没有绝对安全**。客户端代码运行在用户自己的机器上，任何纯客户端校验都可能被逆向、绕过或 patch；本方案不承诺防住专业攻击者，只抬高门槛、覆盖常见的篡改 / 替换场景。
- **私钥绝不进客户端**。签名私钥只保存在本地 `secrets/`（已 gitignore，绝不打包、绝不提交）；客户端只内嵌公钥，用于验签。
- **默认不启用授权**。普通安装包安装即用、不绑定硬件、不联网激活；授权码机制为可选能力，详见第 6 节。
- **降级优先于误伤**：清单 / 公钥缺失、源码开发模式等场景按 `unavailable` / `skipped` 放行，不把正常使用判成篡改；只有签名无效、关键文件哈希不符等明确证据才判 `tampered`。

## 2. 防护分层

| 层 | 模块 / 位置 | 作用 | 生效范围 |
| --- | --- | --- | --- |
| 签名原语 | `src/local_ai_hub/security/ed25519.py` | 纯 Python RFC 8032 Ed25519 签名 / 验签，无额外三方依赖，离线可用 | 全部模式 |
| 完整性清单 | `src/local_ai_hub/security/integrity.py` | 确定性清单（`schema=1`、`algorithm=ed25519`、`version`、`created_at`、`files`：相对 POSIX 路径 → SHA-256）；对清单签名；启动校验内嵌清单签名与关键打包文件哈希 | frozen 发布版严格校验；源码 / dev 自动 `skipped` |
| 启动完整性校验 | `verify_startup_integrity` | 校验内嵌清单签名 + 关键文件哈希，输出 `ok / skipped / unavailable / tampered` 报告；篡改时中文提示并进入安全降级（在线更新停用） | frozen 发布版 |
| 更新包验签 | `lifecycle/services/app_update.py`（经 `security/integrity.py`） | 解析 GitHub Release `.exe.sig` 侧车资产，下载后、安装前做 Ed25519 验签；frozen release 或缺签名强制拒绝；`runtime_state` 判定被篡改时拒绝下载 / 安装 | frozen 发布版；源码 / 测试兼容旧流程 |
| 轻量反调试 | `src/local_ai_hub/security/antidebug.py` | 仅 frozen release 启用 `IsDebuggerPresent` / `CheckRemoteDebuggerPresent` 探测；命中只记录日志 + 窗口 toast + 0.25s 延迟，不杀进程、不对抗安全软件 | frozen 发布版 |
| 可选离线授权 | `src/local_ai_hub/security/license.py` | `LAH1.<payload_b64>.<sig>` 离线授权码（独立授权公钥验签）；支持有效期、可选 machine_id 绑定；无在线激活 / 服务端 | 显式开启后才生效 |
| 进程内安全状态 | `src/local_ai_hub/security/runtime_state.py` | 进程内共享 `tampered / debugger_detected / license_required / license_valid` 等状态；在线更新模块读取并在被篡改状态下拒绝下载 / 安装 | 全部模式 |
| 启动自检与门禁 | `desktop_app.py` | 启动执行安全自检并记录日志；`--security-status` 输出并写入 `<data_dir>/security-status.json`；GUI 遇篡改弹中文警告并降级；MCP stdio 同样做完整性 / 授权门禁；原托盘、单实例、冒烟逻辑保持不变 | 全部模式 |
| 核心模块原生编译 | `security/integrity.cp314-win_amd64.pyd`（由 Nuitka 编译） | 把完整性核心模块编译为本地扩展，抬高拆包 / 直接改 Python 源码的门槛；Nuitka 缺失时可降级纯 Python | 构建期 |

## 3. 密钥管理

### 3.1 密钥存放与信任锚

- **私钥**：发布签名私钥、授权私钥保存在本地 `secrets/`（`release_ed25519.key`、`license_ed25519.key`）。目录已 gitignore，**绝不打包进 EXE、绝不提交仓库、不进入发布产物**。
- **公钥**：内嵌在 `src/local_ai_hub/security/trusted_keys.py`：
  - 发布公钥 ID：`lah-release-2026-01`；
  - 授权公钥 ID：`lah-license-2026-01`。
- **环境变量覆盖**（仅供测试 / 密钥轮换）：`LAH_TRUSTED_RELEASE_KEYS`、`LAH_TRUSTED_LICENSE_KEYS`，逗号分隔的公钥 hex，覆盖后客户端信任列表以环境变量为准。

### 3.2 密钥生成 / 导出

```powershell
# 生成发布签名密钥对（私钥落盘 secrets/，公钥导出后人工内嵌到 trusted_keys.py）
python scripts/release_security.py keygen --kind release `
  --private-key secrets/release_ed25519.key --public-key secrets/release_pubkey.hex

# 从私钥导出公钥
python scripts/release_security.py show-public-key --kind release --private-key secrets/release_ed25519.key

# 生成授权签名密钥对（独立于发布密钥）
python scripts/release_security.py keygen --kind license `
  --private-key secrets/license_ed25519.key --public-key secrets/license_pubkey.hex
```

### 3.3 发布签名命令

`scripts/release_security.py` 子命令：

| 命令 | 作用 |
| --- | --- |
| `keygen` | 生成 Ed25519 密钥对（`--kind release/license`） |
| `show-public-key` | 从私钥导出公钥 |
| `build-manifest` | 从 PyInstaller `build/LocalAIHub/PKG-00.toc` 选取关键打包文件，生成并签名完整性清单 |
| `sign-file` | 为发布 EXE 生成 `.sig`（对 SHA-256 digest 做 Ed25519 签名，签名域 `lah-release-sha256-v1:`） |
| `verify-file` | 校验发布 EXE 的 `.sig` |
| `verify-manifest` | 校验完整性清单签名与文件哈希 |
| `make-release-assets` | 一次性产出 `LocalAIHub-<ver>.exe`、`.exe.sha256`、`.exe.sig`、`.integrity.json`、`.integrity.json.sig`、`.pubkey` |

典型发布链路（细节见 [`DEVELOPMENT.md`](DEVELOPMENT.md) §8.1）：

1. 可选 Nuitka 编译核心模块（`scripts/build_native_security.ps1`）；
2. PyInstaller 第一遍生成 `PKG-00.toc`；
3. `build-manifest` 从 toc 选取关键文件生成并签名清单；
4. PyInstaller 第二遍把签名清单嵌入 EXE；
5. `make-release-assets` 生成哈希 / 签名 / 清单 / 公钥等发布产物；
6. 发布前用 `verify-file`、`verify-manifest` 独立复核。

### 3.3.1 更新信任链：签名静态 Manifest、断点续传与回滚（v0.13.2）

- **为什么没有 Authenticode**：当前未购买/配置 Windows Authenticode 代码签名证书，因此发布包没有商业证书链签名（SmartScreen 可能显示未知发布者）。项目不伪造证书信任，仍以内嵌 Ed25519 公钥（`security/trusted_keys.py`，`lah-release-2026-01`）+ SHA-256 为唯一信任根；`latest.json`、`.exe.sig`、`integrity_manifest.json.sig` 均由同一发布私钥离线签名，私钥只存发布机 `secrets/`。
- **Manifest 签名范围与验证顺序**：发布脚本 `scripts/release_security.py make-release-assets` 写出 `latest.json` 原始字节后用 `sign_release_bytes()` 签名（`SIGNATURE_DOMAIN = "lah-release-sha256-v1:"` + SHA-256(payload)，与 `sign_release_file` 同域），生成 detached `latest.json.sig`。客户端 `fetch_manifest_candidate()` 先下载 `latest.json` 与 `<url>.sig`，调用 `verify_release_bytes_signature()` 验证通过后才 `json.loads` 并校验版本/文件名/大小（上限 300MB）/SHA-256/签名/下载 URL（只允许 https、无凭据、443 端口、任意受信清单声明的 CDN 主机）；验签失败、缺 `.sig`、JSON 非法或网络失败均抛出中文错误并拒绝，不会采用被篡改的清单。
- **多源与 CDN 信任模型**：清单 URL 可通过 `LAH_APP_UPDATE_MANIFEST_URLS`（最多 8 个候选，按顺序）或 `LAH_APP_UPDATE_MANIFEST_URL` / `settings.online.app_update.manifest_urls` 配置，可指向国内 CDN / 对象存储；客户端按候选顺序拉取，首候选验签成功后跳过回退；全部失败才回退 GitHub API / Supabase / TTL 缓存。CDN 只承担分发，无法伪造 `latest.json.sig` 或通过 `latest.json` 注入未签名下载地址；下载 URL 仍须通过清单签名保护。`min_version` 高于当前版本时拒绝自动下载并提示手动前往 Release。发布脚本 `--mirror-url` 写入的镜像地址必须为 `https://`，且排在 GitHub 官方地址之前作为下载首选、GitHub 作为兜底。
- **下载完整性**：所有下载先写 `.part`，支持断点续传（curl `-C -` / HTTP `Range`），服务器忽略 Range、416、大小或 SHA-256 不一致时清理残包并重试一次；仍失败则删除残包并拒绝。服务器提供的 SHA-256 与 `.sig` 都校验通过后才 `os.replace` 为最终包，安装前 `install_app_update()` 再次强制复核 SHA-256 与 Ed25519 签名。
- **安装后健康检查与回滚的安全边界**：升级前备份仅在 `<data_dir>/updates/rollback/previous`（默认隐藏，排除数据/缓存目录，`_validated_rollback_paths()` 严格限制派生路径必须位于该回滚目录），不复制用户数据；健康检查以隐藏窗口运行新版本的 `--health-check`（无界面，不访问网络，仅探测数据目录可写/关键模块导入/完整性/授权，输出 JSON 到 stdout 与 `<data_dir>/updates/health_check.json`，失败退出码 4），默认 45 秒超时；Setup/健康失败/超时自动从备份恢复并重启旧版，日志写 `<data_dir>/updates/apply_update.log`（批处理与 PowerShell 均无窗口，批处理 `start "" /B` 重启）。取消/断电中断留下的 `pending.txt` 在下次启动/状态查询时转成中文 `recovery_notice`，不会自动执行备份中的程序。回滚只恢复安装目录文件，不触碰用户数据目录（数据目录若位于安装目录内则在 robocopy 中用 `/XD` 排除）。
- **已知边界**：如果攻击者已完全控制发布机私钥或客户端本地管理员权限，客户端侧任何校验都无法保证不可绕过（Ed25519 只能提高篡改成本，不能防本地提权/内存补丁）；`latest.json` 的 notes 等文本仅作为信息展示，不参与执行。轮换密钥时需把新公钥加入 `trusted_keys.py` 并重新发布，或通过 `LAH_TRUSTED_RELEASE_KEYS` 临时追加测试公钥。

### 3.4 安装包验证（用户 / 分发方）

官方发布产物附带：

- `LocalAIHub-Setup-<ver>.exe.sha256`：安装包 SHA-256 哈希；
- `LocalAIHub-Setup-<ver>.exe.sig`：安装包 Ed25519 detached 签名；
- `LocalAIHub-Setup-<ver>.integrity.json` / `.integrity.json.sig`：onedir 多文件（`LocalAIHub.exe` + `_internal` 关键运行时）清单及其签名；
- `LocalAIHub-Setup-<ver>.pubkey`：发布公钥。

独立验证步骤：

1. 对照 `.exe.sha256` 核对下载文件哈希；
2. 用 `.pubkey` 跑 `verify-file` 校验 `.exe.sig`；
3. 用 `verify-manifest` 复核清单签名与关键文件哈希；安装后应用启动/`--security-status` 会对安装目录中 16 个关键文件逐一校验并验签清单（安装器在 `ssPostInstall` 阶段同样自动执行一次 `--security-status` 自检）。

```powershell
python scripts/release_security.py verify-file --file dist/release/LocalAIHub-Setup-0.13.2.exe `
  --sig dist/release/LocalAIHub-Setup-0.13.2.exe.sig --public-key dist/release/LocalAIHub-Setup-0.13.2.pubkey

python scripts/release_security.py verify-manifest `
  --manifest dist/release/LocalAIHub-Setup-0.13.2.integrity.json `
  --sig dist/release/LocalAIHub-Setup-0.13.2.integrity.json.sig `
  --bundle-root dist/LocalAIHub --public-key dist/release/LocalAIHub-Setup-0.13.2.pubkey
```

> 未持有公钥的普通用户可直接对照哈希；签名 / 清单复核面向分发渠道、审计与二次分发场景。

## 4. 降级行为与中文提示

启动完整性校验（`verify_startup_integrity`）输出四种状态：

| 状态 | 触发条件 | 行为 | 中文提示要点 |
| --- | --- | --- | --- |
| `ok` | 清单签名有效、关键文件哈希全部一致 | 正常运行 | 「安装文件完整性校验通过（N 个关键文件）」 |
| `skipped` | 源码 / 开发模式（非 frozen），未强制开启 | 正常运行，不阻塞调试 | 「源码运行模式：跳过启动完整性校验（打包版默认启用）」 |
| `unavailable` | 清单缺失（`manifest_missing`）或无受信任公钥（`no_trusted_key`） | 降级运行，不误伤；建议使用官方 Release | 「未找到完整性清单：已按未签名构建降级运行」/「未配置受信任的公钥：无法校验安装包完整性，已降级运行」 |
| `tampered` | 清单损坏、签名缺失、签名无效、关键文件哈希不符 | 安全降级：在线更新停用；GUI 弹中文警告；不静默崩溃 | 「安装文件完整性签名校验失败，可能被篡改；请从官方 Release 重新下载，在线更新已停用」 |

补充规则：

- **篡改状态会传导到更新链路**：`runtime_state.integrity_compromised()` 为真时，在线更新模块拒绝下载 / 安装新版本，避免在被篡改的副本上继续更新。
- **MCP stdio 同样做门禁**：以 `--mcp-stdio` 运行时，完整性 / 授权校验不通过会被拒绝，而不是只拦 GUI。
- **自检命令**：`desktop_app.py --security-status` 执行完整性 / 反调试 / 授权自检，结果写入 `<data_dir>/security-status.json`；正常退出码 0，异常退出码 2。

## 5. 反调试误报排查

- **生效范围**：仅 frozen 发布版；源码运行与测试不启用。
- **检测手段**：`IsDebuggerPresent`、`CheckRemoteDebuggerPresent`（Windows API）。
- **命中处理**：记录日志、窗口 toast 提示、0.25s 延迟；**不杀进程、不对抗安全软件、不做内核级挂钩**。
- **环境变量**：
  - `LAH_DISABLE_ANTIDEBUG=1`：关闭反调试检测（误报排障用）；
  - `LAH_ANTIDEBUG_FORCE=1`：强制触发反调试命中（仅测试用，不要在日常环境设置）。
- **常见误报场景**：虚拟机 / 云电脑、远程调试器、部分安全软件的行为监控。若提示影响使用，先在虚拟机 / 安全软件白名单中确认，再按需设置 `LAH_DISABLE_ANTIDEBUG=1`。

## 6. 可选离线授权边界

- **默认关闭**：未设置 `LAH_LICENSE_REQUIRED` 时，安装即用、不绑定硬件，安装包可以复制到别的电脑；客户端不内置在线激活，也不连接任何授权服务端。
- **显式开启**：设置 `LAH_LICENSE_REQUIRED=1` 后启用授权码校验；授权码格式 `LAH1.<payload_b64>.<sig>`，由独立授权公钥验签。
- **载荷字段**：`expires_at`（有效期，ISO 时间）、`machine_id`（可选机器指纹绑定）、`licensee` / `license_id` / `features` 等业务字段；`machine_id` 为空即不绑机。
- **授权码来源**：`LAH_LICENSE_TOKEN` 环境变量，或默认授权文件（`default_license_file()`）；本机指纹由 `machine_fingerprint()` 生成。
- **CLI 工具**：`scripts/license_tool.py`——
  - `keygen`：生成授权密钥对；
  - `issue`：签发授权码（`--licensee` 必填，`--expires`、`--machine-id auto`、`--features`、`--out` 可选）；
  - `verify`：校验授权码（`--token` / `--token-file`，`--machine-id` 可选）；
  - `fingerprint`：打印当前电脑指纹。
- **边界**：授权是离线、本地校验，不能替代服务端账号体系；不收集硬件信息上传，机器指纹仅在本机参与比对。

## 7. A/B 评估结论

### 7.1 采用方案

**PyInstaller + Nuitka 核心模块混合方案**：Nuitka 4.4.4 `--module` 把 `security/integrity.py` 编译为本地 `integrity.cp314-win_amd64.pyd`（约 0.92MB；A/B 实测编译约 17.7–21.9s，首次自动下载 zig 后端约 129s）；PyInstaller 继续打包整个 PySide6 应用。风险低、构建可复现、离线可用；Nuitka 未安装时可 `-AllowNativeFallback` 降级纯 Python。

### 7.2 未采用方案与原因

| 方案 | 未采用原因 |
| --- | --- |
| 完整迁移 Nuitka standalone / onefile | PySide6 大型应用全量迁移风险高、耗时长，本轮不做整体替换 |
| Cython | 本机无 C 编译器；Nuitka 自带 zig 后端可直接编译模块，更合适 |
| UPX 压缩 | 本机无 upx；压缩收益有限，且容易抬高杀软误报率，不作主防护 |
| Themida / VMProtect / PyArmor | 付费 / 许可限制，未购买、未引入 |

### 7.3 构建期 DLL 隔离（Qt / ICU）

PySide6 6.12 的 `Qt6Core.dll` 在 Windows 11 上绑定系统自带 `System32\icuuc.dll`。如果构建机 PATH 含有 Anaconda 等自带旧 ICU（73）的目录，PyInstaller 会把旧 `icuuc.dll` / `icudt73.dll` 收进 onefile 根目录并遮蔽系统 DLL，冻结版启动时报 `ImportError: DLL load failed while importing QtCore: 找不到指定的程序`。因此 `scripts/build_desktop.ps1` 在 PyInstaller 阶段把 PATH 收敛为 Windows 系统目录，`LocalAIHub.spec` 同时过滤来自外部 PATH 的 ICU / OpenSSL / UCRT / API-MS 二进制；旧版 EXE 之所以能在开发机运行，是因为它没有打包 ICU、碰巧从开发机 PATH / 系统目录加载，换到干净电脑反而有隐患。最终 v0.12.7 EXE 为 53.1 MB（构建约 151.9s），`--security-status` 校验 12 个关键文件通过，真实 `--smoke-test` 退出码 0。

## 8. 已知局限与后续方向

- **纯客户端校验可被绕过**：攻击者若能 patch 掉校验调用或替换公钥，本方案无法在客户端内阻止；后续可结合服务端校验、在线心跳、发布渠道签名链等多层手段，但需在隐私与离线可用性之间权衡。
- **覆盖文件有限**：完整性清单只选取关键打包文件；非关键资源、运行时下载的模型 / 权重不在清单范围内（它们本就按用户数据管理）。
- **反调试为轻量探测**：只覆盖常见调试器存在性检查，不做反附加、反 dump、虚拟机对抗；误报优先通过环境变量关闭。
- **授权为离线模式**：吊销 / 轮换依赖新版本公钥更新；不支持在线远程吊销已签发授权码。
- **后续方向**：按需评估更多打包防护层、自动化发布签名流水线、跨平台（macOS / Linux）安全自检与文档同步。

## 8.1 v0.15.0 本地安全与隐私增强

- **本地服务 API 令牌**：设置页「本地服务安全」卡可写入 `security.api_token`（长度与字符校验 `validate_api_token`，仅可见 ASCII）；`http_security.resolve_token(cli_token, env_var, settings)` 优先级为 **命令行参数 > 环境变量 `LAH_API_TOKEN` > 设置**，`api.create_app`、`lifecycle.main.create_app`、`lifecycle.cli` 均已接入，回环地址仍可免令牌。
- **网络代理不绕过校验**：`network.proxy` 经 `validate_proxy_url` 校验后镜像到 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY`（及小写），仅影响下载与外部请求；更新包仍必须通过 Ed25519 清单验签与 SHA-256 校验，代理无法绕过。
- **开机自启可撤回**：`system.autostart` 由 `desktop/autostart.py` 写入 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\LocalAIHub`，值为 `"<当前 EXE>" --minimized`（最小化到托盘）；关闭开关或卸载（`installer\LocalAIHub.iss` `[UninstallRun]`/注册表清理）会删除该值，不会留下孤儿自启项。
- **诊断包脱敏**：`DiagnosticsService.export_bundle_zip` 复用脱敏诊断报告（API 令牌、密钥等敏感字段打码，日志仅尾部），只打包 `diagnostic-report.json`、`system-info.json` 与 `logs/` 文本，不打包模型权重、数据库或作品原文件；HTTP 路由 `GET /api/diagnostics/bundle` 同样受 Host 白名单 / 令牌门禁 / 同源写保护约束。
- **删除与清理白名单**：`StorageService.clean` 只允许清理 `logs / updates / temp`，明确拒绝 `models / outputs / drama`；`WorksService.delete_*` 删除前二次确认并展示清理文件数 / 释放空间 / 影响范围，路径必须 resolve 在数据目录范围内，否则跳过并记录 warning；漫剧定稿资产默认受保护。
- **数据目录迁移**：复制 + 校验 `settings.json` / `local_ai_hub.db`，失败自动清理半成品、不动旧目录；仅打包运行时写 `HKCU\Software\LocalAIHub\DataDir`，不删除旧目录；`LAH_DATA_DIR` 环境变量优先级高于注册表，不会被悄悄改写。

## 9. 相关文档

- [`USER_GUIDE.md`](USER_GUIDE.md)：用户侧「安全与完整性」章节、排障表
- [`DEVELOPMENT.md`](DEVELOPMENT.md) §8.1：安全构建 / 签名 / 发布流程
- [`../README.md`](../README.md)：功能特性与版本摘要
- [`../CHANGELOG.md`](../CHANGELOG.md)：0.15.2 / 0.15.1 / 0.15.0 变更记录
- [`CLOUD_READINESS.md`](CLOUD_READINESS.md)：云端扩展边界（稳定 ID / 时间戳 / 服务解耦 / 不硬编码路径）
