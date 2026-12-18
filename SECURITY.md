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