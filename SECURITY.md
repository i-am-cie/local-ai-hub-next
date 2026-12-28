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

> 适用版本：v0.12.7 起；当前基线 v0.25.1（2026-12-27，v0.25.1 为终端窗口闪屏热修：`feedback/store.py::_restrict_file_acl` 的 `icacls` 调用补 `hidden_subprocess_kwargs()`（`CREATE_NO_WINDOW` + `STARTF_USESHOWWINDOW` / `SW_HIDE`），不改安全边界；v0.25.0 为对外分发前安全加固，详见 §9.1；v0.24.2 为 GitHub Star 引导（纯桌面 UI）：简单/专业模式左侧栏底部新增「去 GitHub 点个 Star」入口，专业与简单模式首次引导完成页新增可跳过的「去项目点个 Star」按钮，唯一外部链接为 `https://github.com/i-am-cie/local-ai-hub-next`，仅在用户点击时经 `QDesktopServices.openUrl` 交给系统默认浏览器打开，不嵌入网页/登录、不自动跳转、不阻塞、不写任何引导完成状态，不改数据契约与安全边界；版本资源数字字段与字符串版本均为 0.24.2/0.24.2.0；v0.24.1 为专业/简单模式左侧栏新增独立「问题与建议」一级入口、点击直达、无二级 subnav；v0.24.0 为真实附件上传 + Supabase 云端反馈后端 + outbox 文件化，以下反馈中心安全边界同 v0.24.0）。v0.22.0/v0.22.1 不改变信任根、签名密钥与完整性校验流程，随干净重打包刷新完整性清单并重新签名。反馈中心安全边界：匿名可用、默认本机 SQLite；AppSecret、管理员令牌等凭据只存服务端环境变量，客户端仅保存 `client_id`、工单 `lookup_token`（服务端只存 SHA-256 哈希）与绑定后的 `account_token`；提交与环境/日志摘要在入库前统一脱敏。**真实附件（v0.24.0）**：最多 3 个、单个 ≤10MB，后缀白名单 + 魔数校验；文本类（`.txt/.log/.json`）走文本脱敏；图片类尝试无损剥离 EXIF/GPS，解析失败标 `unverified` 并在预览告警；`content_b64` / 本地暂存路径 / 查询令牌入库与上云前一律剥离，界面、日志、详情与复制内容不展示 Base64、令牌明文、完整 SHA-256 串或本机绝对路径；旧 `{name,size}` 元信息条目仅作兼容。**Supabase 后端**：客户端只持公开 anon / publishable key，`sb_secret_…` / `service_role` 字样或 JWT `role=service_role` 一律拒绝；RLS 仅 INSERT（anon/authenticated 无 SELECT / UPDATE / DELETE）；私有桶 `feedback-attachments` 仅允许 INSERT 且对象路径首段 `like 'FB-%'`；状态查询仅经 SECURITY DEFINER `feedback_status` 双因子 RPC；`service_role` secret key 只存服务端，不进客户端、Git 与 `settings.json`。**自建服务端**：含真实附件的提交按 48MB 请求体上限判定（无真实附件仍按旧 64KB 上限判 413），脱敏额外识别 `LAH_FEEDBACK_ADMIN_TOKEN` / `LAH_FEEDBACK_STATE_SECRET` / `LAH_FEEDBACK_LLM_API_KEY`、`QQ_APP_KEY` / `WX_APP_SECRET`、`QQ_CLIENT_SECRET` / `WECHAT_CLIENT_SECRET` 等取值。桌面端只读洞察面板仅基于本机反馈库在内存计算，不修改工单、不保存也不暴露管理员令牌；反馈文本视为不可信数据（分拣 LLM 不执行其中指令）；自建服务管理接口需 `X-Admin-Token`、OAuth state 用服务端密钥 HMAC 签名、提交按客户端地址限流（限流事件持久化在本机 SQLite、与反馈库同目录，重启/共享文件的多进程限额仍生效；限流库异常时降级为进程内内存窗口，不放宽上限语义）。详见 `docs/FEEDBACK.md`。本文件描述 Local AI Hub 内置的防逆向 / 防篡改组合防护的目标、分层、密钥管理、降级行为、可选授权边界与 A/B 评估结论。用户侧使用与排障见 [`USER_GUIDE.md`](USER_GUIDE.md)「安全与完整性」，开发者构建 / 签名 / 发布流程见 [`DEVELOPMENT.md`](DEVELOPMENT.md)「安全构建 / 签名 / 发布」。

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
| 完整性清单 | `src/local_ai_hub/security/integrity.py` | 确定性清单（`schema=1`、`algorithm=ed25519`、`version`、`created_at`、`files`：相对安装根目录的 POSIX 路径 → SHA-256）；对清单签名；启动校验内嵌清单签名与关键打包文件哈希。v0.25.0 起 onedir 清单覆盖 `LocalAIHub.exe`、Python/VC 运行时 DLL、`base_library.zip`、`_internal` 下**全部 `*.pyd`** 以及 `_internal/local_ai_hub/` 下全部随包文件（数据 JSON、静态资源、技能脚本等，排除清单自身） | frozen 发布版严格校验；源码 / dev 自动 `skipped` |
| 启动完整性校验 | `verify_startup_integrity` | 校验内嵌清单签名 + 关键文件哈希，输出 `ok / skipped / unavailable / tampered` 报告；v0.25.0 起 frozen 发布版仅 `ok` 才允许运行（`unavailable / error / skipped / tampered` 一律拒绝并给中文提示）；源码模式仅拒绝 `tampered` | frozen 发布版 |
| 更新包验签 | `src/local_ai_hub/app_update.py`（经 `security/integrity.py`） | 解析 GitHub Release `.exe.sig` 侧车资产，下载后、安装前做 Ed25519 验签；frozen release 或缺签名强制拒绝；`runtime_state` 判定被篡改时拒绝下载 / 安装。v0.25.0 起校验通过后把更新包复制到私有暂存目录（`<data_dir>/updates/staging/<随机>/`，收紧权限）并重算 SHA-256 复核，安装脚本只消费暂存副本；启动 helper 前再次复核暂存文件哈希，防止「校验后替换原下载文件」的 TOCTOU 攻击 | frozen 发布版；源码 / 测试兼容旧流程 |
| 轻量反调试 | `src/local_ai_hub/security/antidebug.py` | 仅 frozen release 启用 `IsDebuggerPresent` / `CheckRemoteDebuggerPresent` 探测；命中只记录日志 + 窗口 toast + 0.25s 延迟，不杀进程、不对抗安全软件 | frozen 发布版 |
| 可选离线授权 | `src/local_ai_hub/security/license.py` | `LAH1.<payload_b64>.<sig>` 离线授权码（独立授权公钥验签）；支持有效期、可选 machine_id 绑定；无在线激活 / 服务端 | 显式开启后才生效 |
| 进程内安全状态 | `src/local_ai_hub/security/runtime_state.py` | 进程内共享 `tampered / debugger_detected / license_required / license_valid` 等状态；在线更新模块读取并在被篡改状态下拒绝下载 / 安装 | 全部模式 |
| 启动自检与门禁 | `desktop_app.py` | 启动执行安全自检并记录日志；`--security-status` 输出并写入 `<data_dir>/security-status.json`；GUI 遇篡改弹中文警告并降级（v0.25.0 起 frozen 下完整性非 `ok` 即拒绝运行）；MCP stdio 同样做完整性 / 授权门禁；原托盘、单实例、冒烟逻辑保持不变 | 全部模式 |
| 核心模块原生编译 | `security/integrity.cp314-win_amd64.pyd`（由 Nuitka 编译） | 把完整性核心模块编译为本地扩展，抬高拆包 / 直接改 Python 源码的门槛；Nuitka 缺失时可降级纯 Python | 构建期 |

## 3. 密钥管理

### 3.1 密钥存放与信任锚

- **私钥**：发布签名私钥、授权私钥保存在本地 `secrets/`（`release_ed25519.key`、`license_ed25519.key`）。目录已 gitignore，**绝不打包进 EXE、绝不提交仓库、不进入发布产物**。
- **公钥**：内嵌在 `src/local_ai_hub/security/trusted_keys.py`：
  - 发布公钥 ID：`lah-release-2026-01`；
  - 授权公钥 ID：`lah-license-2026-01`。
- **环境变量覆盖**（仅供测试 / 密钥轮换）：`LAH_TRUSTED_RELEASE_KEYS`、`LAH_TRUSTED_LICENSE_KEYS`，逗号分隔的公钥 hex，覆盖后客户端信任列表以环境变量为准。**v0.25.0 起 frozen 发布版忽略这两个环境变量，只信任内嵌常量公钥**；仅源码 / 开发模式生效。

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
| `build-manifest` | 从 PyInstaller onedir 构建产物（`dist/LocalAIHub`，或 toc）选取关键打包文件，生成并签名完整性清单；v0.25.0 起 onedir 覆盖 `_internal` 下全部 `*.pyd` 与 `_internal/local_ai_hub/**` 随包文件 |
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
- **已知边界**：如果攻击者已完全控制发布机私钥或客户端本地管理员权限，客户端侧任何校验都无法保证不可绕过（Ed25519 只能提高篡改成本，不能防本地提权/内存补丁）；`latest.json` 的 notes 等文本仅作为信息展示，不参与执行。轮换密钥时需把新公钥加入 `trusted_keys.py` 并重新发布；`LAH_TRUSTED_RELEASE_KEYS` 仅源码/开发模式可临时追加测试公钥，frozen 发布版忽略该变量（v0.25.0 起）。

### 3.4 安装包验证（用户 / 分发方）

官方发布产物附带：

- `LocalAIHub-Setup-<ver>.exe.sha256`：安装包 SHA-256 哈希；
- `LocalAIHub-Setup-<ver>.exe.sig`：安装包 Ed25519 detached 签名；
- `LocalAIHub-Setup-<ver>.integrity.json` / `.integrity.json.sig`：onedir 多文件（`LocalAIHub.exe` + `_internal` 关键运行时）清单及其签名；
- `LocalAIHub-Setup-<ver>.pubkey`：发布公钥。

独立验证步骤：

1. 对照 `.exe.sha256` 核对下载文件哈希；
2. 用 `.pubkey` 跑 `verify-file` 校验 `.exe.sig`；
3. 用 `verify-manifest` 复核清单签名与关键文件哈希；安装后应用启动/`--security-status` 会对清单内全部关键文件逐一校验并验签清单（安装器在 `ssPostInstall` 阶段同样自动执行一次 `--security-status` 自检）。v0.25.0 起清单除 `LocalAIHub.exe` 与运行时 DLL 外，还覆盖 `_internal` 下全部 `*.pyd` 原生扩展与 `_internal/local_ai_hub/**` 随包文件（数据、静态资源、技能脚本）。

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
| `unavailable` | 清单缺失（`manifest_missing`）或无受信任公钥（`no_trusted_key`） | v0.25.0 起 frozen 发布版拒绝运行（GUI 弹中文提示，`--mcp-stdio` 拒绝）；源码模式降级运行 | 「未找到完整性清单或受信任公钥，无法校验安装包完整性；请从官方 Release 重新下载」 |
| `tampered` | 清单损坏、签名缺失、签名无效、关键文件哈希不符 | 安全降级：在线更新停用；GUI 弹中文警告；不静默崩溃（frozen 下拒绝运行） | 「安装文件完整性签名校验失败，可能被篡改；请从官方 Release 重新下载，在线更新已停用」 |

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
- **覆盖文件有限**：完整性清单只选取关键打包文件（v0.25.0 起已覆盖 `LocalAIHub.exe`、运行时 DLL、`_internal` 下全部 `*.pyd` 与 `_internal/local_ai_hub/**` 随包文件）；运行时下载的模型 / 权重与用户数据不在清单范围内（它们本就按用户数据管理）。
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

## 8.2 v0.25.0 对外分发前安全加固

v0.25.0 不改变信任根（发布/授权公钥与 Ed25519 流程不变），针对只读安全审计发现的 P1/P2 项做加固：

- **Supabase 反馈表（新增幂等迁移 `supabase/migrations/20261227_feedback_hardening.sql`，旧迁移文件保留不变）**：`public.feedback` / `public.feedback_attachments` 回收表级 INSERT，改为列级 INSERT 授权（anon/authenticated 不能写 `status / priority / admin_note / fix_version / created_at / updated_at / id` 等管理列）；INSERT 策略校验管理列默认空值、文本长度上限、`type`/`source` 枚举、`attachments` ≤3 项、`environment` 仅白名单键且 ≤4KB、`client_id` 格式；`feedback_attachments` 策略校验父工单存在且 24h 内新建、`storage_path = {ticket}/{sha256}-{idx:02d}-{安全文件名}`；`storage.objects` 策略正则收窄为 `^FB-[0-9]{8}-[A-F0-9]{6,12}/[0-9a-f]{64}-0[0-2]-[A-Za-z0-9._-]{1,80}$` 且对应工单 24h 内存在；新增私有 schema `feedback_private`（不暴露给 PostgREST）承载校验函数、按 `client_id` 的数据库端限流触发器（10 分钟 ≤3 条、24 小时 ≤20 条，advisory lock 串行化）与 `prune_old_feedback()` 清理函数（仅 `service_role`）。客户端同步：`assert_public_key` 对 JWT 形态 key 仅接受 `role=anon/authenticated`（缺失或其他 role 一律拒绝）；远端写入按列白名单构造，不再显式传 `status` 等管理列；工单号后缀熵提升为 8 位大写 hex（`FB-YYYYMMDD-XXXXXXXX`，旧 6 位工单仍有效）。
- **自建反馈服务端（`feedback/server.py`）**：`submit` 强制要求合法 `lookup_token`（16–128 字符且无空白），空哈希记录永不放行；`GET /api/v1/feedback/{ticket}` 对未知工单与令牌不符统一返回 404，不泄露工单是否存在；请求体改为流式读取并在超过上限时立即 413（不再整包读入内存）；`/health` 不再暴露 OAuth 配置；submit 与查询/账户/OAuth 路由均按客户端地址滑动窗口限流（`LAH_FEEDBACK_TRUST_PROXY=1` 时才信任 `X-Forwarded-For` 首段）；`feedback/store.py` SQLite 连接加 `busy_timeout` 并 best-effort 收紧本地库 ACL。
- **桌面内置 MCP HTTP 桥（`desktop/mcp_http.py` / `http_security.py`）**：`install_security(..., require_origin=False)` 允许无 `Origin`/`Referer` 的非浏览器 MCP 客户端（curl / JSON-RPC 代理）POST；带 Origin/Referer 的请求仍必须与 Host 匹配，`Sec-Fetch-Site: cross-site` 仍拒绝，Host 白名单仍为回环。
- **外部 MCP（`lifecycle/services/external_mcp.py` / `routes_external_mcp.py`）**：`discover / add / remove / probe / enabled / blocked / call` 七条写/执行路由受 `mcp_write_access` 开关门控（关闭时 403）；URL 校验拒绝非 http(s)、含凭据、link-local（含 169.254.169.254）、unspecified、multicast、reserved、broadcast（含 IPv4-mapped IPv6 与 DNS 解析结果），保存与连接时双重复核（允许回环/RFC1918 以连接本机/局域网 MCP 服务）；stdio 条目校验 `args`/`env`/`cwd`/`command` 的长度、控制字符、路径存在性与键名格式。
- **编程工具集成（`coding_tools.py`）**：模型别名白名单 `^[A-Za-z0-9][A-Za-z0-9._:@+\-/]{0,95}$`；首个命令脚本改用 `set "LLAMA_API_KEY=..."` 安全赋值，所有 target/--model 参数一律双引号包裹，API key 含 `"`/`%`/换行时拒绝。
- **SSRF 与重定向**：社区自定义源禁止指向 loopback/私网/link-local/reserved/multicast/unspecified 主机（含 DNS 解析，校验在保存与抓取前均生效），`_http_get` 关闭自动重定向并手动逐跳（≤5 跳）复检协议与公网目标；`community_ai._host_is_internal` 与 `endpoints._is_private_host` 补 DNS 解析与 IPv4-mapped 判断；漫剧适配器 `base_url`/`probe_url` 校验 http/https（远程须 https）且禁止凭据，`_http_open` 拦截 `file://` 等非 http(s) 并对每跳重定向复检协议。
- **本地 TTS 启动**：`providers._tts_start_argv` 提供纯 `list[str]` 启动参数，桌面漫剧页直接 `Popen(list)`，不再拼接 `cmd /c` 字符串；缺少可用 argv 时提示手动启动。
- **桌面端**：外链打开统一经 `desktop/url_safety.py` 的 `open_external_url`（仅 http/https 且 host 非空，拒绝 `javascript:`/`file:`/`data:`/相对路径/控制字符）；工作台新增 `on_hide()` 在切页/模式切换时停止正在运行的流式任务，`main_window._rebuild_nav_for_mode` 销毁旧页面前先调用 `on_hide()`；`widgets.label()` 强制 `Qt.TextFormat.PlainText`，模型输出/日志不会被当富文本 HTML 渲染。
- **诊断与导出**：`_redact_diagnostic_text` 增补 Bearer/Authorization、`ghp_/gho_/ghu_/ghs_/ghr_/github_pat_`、`glpat-`、`xox[baprs]-`、`sk-`、`sb_secret_/sb_publishable_`、JWT 与通用 `key/token/secret/password/apikey=` 脱敏；`GET /api/endpoints/preset/export` 与 `GET /api/backup/export` 改为 `POST`（请求体显式声明 `include_secrets` / `redact`），不再能用 GET 查询参数直接导出明文；生命周期 API 移除宽松 `CORSMiddleware`；默认 API 把 `/docs`、`/redoc`、`/openapi.json` 纳入安全守卫前缀。
- **反馈脱敏与限流补强**：`feedback/sanitize.py` 增补 GitHub/GitLab/Slack token、JWT、IPv4、IPv6、通用 `KEY=VALUE` 脱敏；工单号熵提升至 8 位 hex。
- **信任边界**：frozen 发布版忽略 `LAH_TRUSTED_RELEASE_KEYS` / `LAH_TRUSTED_LICENSE_KEYS` / `LAH_ALLOW_CUSTOM_UPDATE_HOST` / `LAH_ALLOW_CUSTOM_GITHUB` / `LAH_ALLOW_CUSTOM_SUPABASE`（仅源码/开发模式可用）；frozen 下启动完整性校验非 `ok` 即拒绝运行；onedir 完整性清单扩大覆盖（见 §2）；更新包安装引入私有暂存目录 + 复核 SHA-256（见 §2）。

## 8.3 v0.25.1 终端窗口闪屏热修

v0.25.0 新增的 `feedback/store.py::_restrict_file_acl()` 在 Windows 调用 `icacls` 时未传 `**hidden_subprocess_kwargs()`，导致应用启动/打开反馈界面初始化 `FeedbackStore`（对 `feedback.db`、`-wal`、`-shm` 逐一收紧 ACL）时闪现控制台窗口。v0.25.1 补齐隐藏参数（与 `lifecycle/services/community_ai.py::_restrict_file_acl` 一致），并新增 `tests/test_v0251_windowless_regression.py` 7 项回归测试，覆盖 `icacls`、`FeedbackStore` / `FeedbackService` 启动、更新 `.bat` 脚本（`start "" /B`、`powershell -WindowStyle Hidden`、`Start-Process -WindowStyle Hidden`、无 `cmd /k`）、安装器快捷方式（仅指向 `LocalAIHub.exe` / 卸载器）、安装后自检 `SW_HIDE` 以及桌面本地路径打开不指向脚本文件；同时把 `tests/test_windowless_v0131.py`（全源码 AST 子进程审计）纳入发布门禁。本版不改变信任根、更新签名、完整性清单范围、反馈中心数据契约或其他安全边界。

## 8.4 v0.26.3 C++17 原生完整性校验扩展

v0.26.3 引入自研 C++17 扩展 `_native_core`（源码 `native/lah_native.cpp`，纯 Python C API + `std::thread`，**无新增第三方依赖**），仅用于清单 / 批量文件完整性校验：

- **构建与纳入清单**：`scripts/build_native_core.ps1` 在打包前定位 `vcvars64` / `cl.exe` 编译 `_native_core.cp314-win_amd64.pyd`；`LocalAIHub.spec` 把该 `.pyd` 打入 onedir 并显式收集 `native` / `native_core` 模块。编译产物与纯 Python 回退模块一并进入完整性清单（`integrity_manifest.json`），随安装包签名校验；缺失 / 被篡改仍由既有 Ed25519 清单 + SHA-256 信任根拦截。
- **纯 Python 回退**：`local_ai_hub/native_core.py` 与扩展一一对应同一契约；`native.py` 为分发器。`LAH_NATIVE_CORE=python/0/off/disable/false/no` 强制回退纯 Python，`native/1/on/enable/true/yes` 强制原生（加载失败即报错），默认 `auto` 优先原生、不可用时自动回退并记 debug。
- **安全实现要点**：批量 / 清单校验按文件多线程并行（默认 `min(硬件并发, 8)`，显式线程数封顶 64），哈希工作期释放 GIL；`CreateFileW` 宽字符读取支持中文 / 空格 / 长路径；root 归属校验用 `GetFinalPathNameByHandleW` 比对解析后路径，越界（含 junction / symlink 逃逸）按 `invalid_path` fail-closed，不跟随出根目录。
- **未替换的部分**：单文件 `sha256_file` 仍走标准库 `hashlib`——自研为标量 FIPS 180-4 实现，未做 SHA-NI / AVX2 分派，单文件吞吐低于 `hashlib`；scanner / 模型目录查询未改 Python。本版不改变信任根、签名流程、更新校验与反馈中心边界。

## 9. 相关文档

- [`USER_GUIDE.md`](USER_GUIDE.md)：用户侧「安全与完整性」章节、排障表
- [`DEVELOPMENT.md`](DEVELOPMENT.md) §8.1：安全构建 / 签名 / 发布流程
- [`../README.md`](../README.md)：功能特性与版本摘要
- [`../CHANGELOG.md`](../CHANGELOG.md)：0.15.2 / 0.15.1 / 0.15.0 变更记录
- [`CLOUD_READINESS.md`](CLOUD_READINESS.md)：云端扩展边界（稳定 ID / 时间戳 / 服务解耦 / 不硬编码路径）


## License

本项目自 v0.27.1 起以 GNU AGPL v3.0（AGPL-3.0-only）授权；提交贡献即表示你同意按该许可证分发。更早版本保持其原许可证。
