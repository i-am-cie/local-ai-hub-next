# Changelog

All notable changes to this project are documented here. The project follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/).

## [0.3.0] - 2026-12-17

### Fixed

- Accept IPv6 loopback hosts (`http://[::1]:8765`) by adding bracketed IPv6 literals to the Starlette `TrustedHostMiddleware` allowlist.
- Redact UNC paths (`\\server\share\...`) and `disk_mount`/`mount` values in default `export` output.
- Unify uninstalled model download and launch target directories (`<MODEL_ROOT>/<model-id>`) for llama.cpp and python entries; label bundled ComfyUI workflows as placeholder metadata that still needs node graphs in ComfyUI, and validate workflow files exist in `validate_catalog`.
- Add `GET/PUT /api/v1/settings/roots` plus the console form to configure model/tool directories, hot-reload `local_overrides.json`, and trigger a rescan.
- Apply a 3% GiB/GB tolerance to requirement thresholds so 15.72 GiB machines do not get false "below 16 GB" warnings; remove the dead `budgets.ram_gb` field from `tiers.json`.
- Refresh sidebar/dashboard Supabase state after saving settings; remove hardcoded 2026 labels from the frontend; remove dead `emptyHints`, `reload_catalog`, and `reset_paths_cache`.
- Use consistent 422 errors for unknown model category/runtime/tier; drop duplicated nested `fit_by_tier`; add optional `limit/offset` pagination to `/api/v1/models`; keep dashboard inventory compact; expand OpenAPI response models.
- Reject Supabase URLs with path/query/fragment; tighten CLI `scan --roots` (empty/nonexistent/non-directory paths exit 2) and validate `models --category`.
- Validate catalog v6 content: rewrite local-only entries to "enabled when scan matches" wording, replace `local://` source URL, and drop the unused `workbench` field; document multi-GPU largest-card limitation and v6 references.
- Enable `--import-mode=importlib` in pytest and add coverage for Win32 ctypes memory, Linux `/proc` CPU/memory fallbacks, plus IPv6/roots/UNC/redaction/pagination tests.
- Validate `scan_cache.json` with `schema_version` and structural checks; corrupt or outdated caches now return `None` and trigger an automatic rescan instead of causing 500 responses on inventory/tier/dashboard endpoints.
- Scan Ollama's manifest tree and map model/projector layers to blob sizes; fix the generic scanner depth boundary so directories exactly at depth 4 are included, and tolerate `custom_nodes.iterdir()` permission errors during environment probing.
- Enforce the Supabase URL allowlist in `resolve_config()` and `SupabaseCatalogClient.__init__` (not only the HTTP settings route), serialize `update_config` read-modify-write, and report invalid environment config as `config_error` without blocking startup.
- Make `export` redact hostname and absolute paths to basenames by default (`--raw` opt-in); only deep-copy inventory summaries for `GET /api/v1/local-models` unless `include_items=true`; move startup `auto_sync` to a background daemon thread.
- Validate remote catalog snapshots against trusted HTTPS `source_url` hosts, report added/removed/changed diff summaries, and bump the catalog to v5 with first-party source URLs plus `downloadable`/`local_only` stats in the dashboard tag.
- Use `local_size_gb` for installed models in tier planning, inject detected launch context (including `{COMFYUI_DIR}`) into placeholders, make ComfyUI launch commands cross-platform, and fix Linux `/` mount matching in `_disk_for_path`.
- Parse current `nvidia-smi -q` headers (driver annotation suffixes, `GPU`
  casing, `CUDA Version : Not Found`) with a CSV fallback for missing metrics.
- Use `{MODEL_DIR}` in faster-whisper launch commands instead of `{MODEL_ROOT}`.
- Report the post-sync local catalog version/date after a successful catalog update.
- Evaluate disk streaming against the disk that actually holds the model (or
  configured model roots) rather than the machine's largest free volume, and
  include the disk name in fit reasons.
- Hide local-only (`local_match`) catalog entries from download recommendations.
- Preserve the full scan cache on partial HTTP scans with explicit `roots`.
- Write the remote catalog cache before mutating in-memory state; report disk
  write failures instead of swallowing them.
- Bump `model_catalog.json` to v2 and reject publishing a changed same-version
  payload.
- Harden API write requests (Origin/Referer required), restrict Supabase hosts
  to `*.supabase.co` (or explicit `LAH_ALLOW_CUSTOM_SUPABASE=1`), add CSP and
  related response headers, and require `--allow-host` when serving non-loopback hosts.
- Frontend: degrade individual bootstrap failures, sync view/tier to URL,
  neutral empty-tier copy, and accessibility improvements.
- Docs: align README / ARCHITECTURE / SUPABASE / DEVELOPMENT with actual behavior.
- Self-host Swagger UI / ReDoc under `static/vendor/` (packaged in the wheel) so
  `/docs` and `/redoc` work under strict CSP without external CDNs.
- Allow writes from hosts explicitly listed via `--allow-host` (same-origin
  `Origin`/`Referer` whose netloc matches `Host`), keeping missing/cross-origin
  writes rejected; document LAN read/write and path exposure.
- Never pick uninstalled `local_match` entries as tier primaries or count them
  in `estimated_download_gb`; expose `downloadable` and add a clean-machine
  regression test.
- Plan RAM offload from stable total memory (available memory only drives
  low-memory warnings), cap SSD streaming to the space remaining after model
  files + headroom, expose `planning_basis`, and use `model_disk` in dashboard
  gauges with dynamic capacity scales; already-installed models only need 8GB
  pagefile headroom on the target disk.
- Catalog cards evaluate the best fit across all tier tags (exposing
  `fit_by_tier` and `evaluated_in_tier`), and `models --tier` validates choices;
  `--data-dir` works before or after subcommands.
- Add llama.cpp download hints from `deploy.llama_cpp.repo`, default Qwen4
  `--host` to `127.0.0.1`, parse `CUDA UMD Version`, and fall back to driver
  family for CUDA version (`>=580` → `13.x`).
- Supabase sync streams with a 2 MB cap, quotes table names, rejects redirects,
  and supports explicit `clear_anon_key`; frontend can toggle auto-sync without
  re-entering the URL and no longer loses a successful sync result when refresh
  fails.
- Scanner: recognize `sd_xl`/`sd-xl`, set `truncated` when the 800-item limit is
  hit, and support user `local_match` pattern overrides in `local_overrides.json`.
- Validate `source_url` / `highlights` / `capabilities` and tier budget types;
  cache `/api/v1/tiers` results with deep copies; extract planner constants;
  clean unused `AppPaths.root` / `project_root()` and tighten API errors.
- Frontend: keyboard navigation for tier tabs, dynamic gauge maxima, self-hosted
  docs, and clearer local-only/truncated states.
- CI: mypy checks `scripts` too, Windows smoke runs `mypy` + the full test suite
  with coverage, Python 3.12 runs `node --check` on the frontend, release pytest
  enforces the 85% coverage gate, and new regression tests cover docs/CSP, LAN
  writes, clean-machine plans, budgets, CUDA parsing, Supabase redirects/clearing,
  scanner truncation, maintenance scripts and CLI flags.
- Bump `model_catalog.json` to v4 (29 models) with downloadable audio/upscale/3D
  entries (`faster-whisper-medium`, `realesrgan-x4plus`, `trellis-2`, `triposr`)
  and tier preferences so clean machines cover all six categories in every tier;
  empty category cards explain the real reason (no entries, local-only entries,
  no current-tier candidates, or failing fits) and the top tier never suggests a
  higher tier.
- Planning basis now reports total/available/planning RAM and the evaluated disk
  (`planning_basis`) in tier summaries, dashboard, CLI `tiers` and UI; CLI/UI
  show every fit warning, and requirements (min/recommended VRAM/RAM/disk) are
  surfaced as diagnostics instead of dead metadata.
- Model-disk resolution prefers configured model roots even before they exist,
  then the home drive, then the largest free disk, and records
  `model_disk_source/model_disk_root/model_disk_note` for UI and API consumers.
- CLI `scan --roots` persists `scan_cache.json` and prints roots/errors/setup
  hints; HTTP scan with `roots: []` returns 422 and non-empty roots stay as a
  preview; scanner sorts candidates globally by size before the 800-item cap,
  keeps small generic weights (`MIN_GENERIC_GB=0.005`), and classifies `sd_xl`
  and `triposr`.
- Add 13 bundled ComfyUI workflow skeletons under `data/workflows/`, validate
  `deploy` port/context_length/file/download fields, fix faster-whisper launch
  commands, include `file` in download hints, and show Ollama port/context and
  ComfyUI template/port hints.
- Security/API: reject wildcard `--allow-host` values and filter them in the
  API, add `Cache-Control: no-store` to non-static responses, omit
  `/api/v1/local-models` `items` by default (`include_items=true` opt-in), add
  `clear_url` with 422 conflict checks, make publish script require HTTPS with
  no credentials and no redirects, and restore remote cache on startup without
  rewriting it.
- Service robustness: single-flight hardware/environment probes returning
  defensive copies, locked tier cache lookups, Linux GPU detection via lspci or
  DRM sysfs, packaged `py.typed`, removed unused `logs_dir`, and added tests for
  `__main__`, scripts, concurrency, model disk fallback, planning basis, best
  fit, installed-model disk headroom, Linux GPU detection and workflow templates.
- Version bumped to 0.3.0; README/docs updated for v4/29 models, clean-machine
  coverage, planning basis, wildcards, `clear_url`, no-store caching, workflow
  templates and release/CI checks.

### Changed

- Removed dead code (`_host_only`, `config_as_dict`, `TIER_ORDER_CHOICES`,
  unreachable CUDA `tight` fit branch, CPU `vram_ideal`, unused CSV parser).
- Tests are fully offline (API fixture injects hardware/environment), cover
  CLI text output, Windows probe paths, scanner layouts, and API validation.
- CI: `ruff format --check`, `mypy`, 85% coverage gate, `workflow_dispatch`, pinned
  Action SHAs, Dependabot, and generated example-plan artifact instead of a
  committed 9k-line output file.
- Added CONTRIBUTING.md, SECURITY.md, CHANGELOG.md.

## [0.2.0] - 2026-12-17

### Added

- FastAPI service, dark zero-build web console, CLI, local model scanner and
  four-tier planner, Supabase catalog sync with rollback protection.