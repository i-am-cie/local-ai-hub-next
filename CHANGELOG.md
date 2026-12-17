# Changelog

All notable changes to this project are documented here. The project follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/).

## [0.3.0] - 2026-12-17

### Added

- Four-tier planner (easy / balanced / hard / extreme), hardware and toolchain probes, read-only local model scanner (ComfyUI, HuggingFace, llama.cpp, Ollama manifests, TTS/ASR/upscale/3D layouts) and matching against a 29-model catalog.
- FastAPI service plus zero-build dark web console (dashboard, tiers, model matrix, local scan, Supabase sync), CLI (`serve / doctor / scan / tiers / models / sync / export`) and self-hosted Swagger UI / ReDoc under `static/vendor/`.
- Supabase catalog sync with streaming 2 MB cap, rollback protection, diff summaries, trusted source-host validation, background auto-sync, `publish_catalog.py` publishing flow, RLS schema and catalog publisher checks.
- `GET/PUT /api/v1/settings/roots` and console form to configure model/tool directories, hot-reload `local_overrides.json`, optionally rescan (`rescan: false` saves only), and show env lock hints.
- Optional API token authentication (`serve --token` / `LAH_API_TOKEN`): all `/api/*` routes except `/api/health` accept `Authorization: Bearer`, `X-API-Token` or `lah_api_token` cookie; console accepts `?token=` once and stores it for the session.
- `export` with default redaction (`--raw` opt-in), redacting hostname, Windows/POSIX/UNC absolute paths and path/list fields (`llama_cpp_dir`, `comfyui_roots`, `tools_root`, `model_roots`, `disk_mount`, `mount`) to basenames without touching URLs.
- Model-page four-tier fit matrix, "copy all tier commands" action, editorial-score labeling, visible platform limitations, first-run root setup guidance, and API token support in the frontend.
- Parallel hardware and tool-version probes; per-request hardware/environment single-flight caches; explicit tier cache key; scan time budget (20 s), root cap (16) and 800-item cap with `timed_out` / `truncated` reporting.
- Strict catalog validation (including optional field types such as `tags`, `description`, `badge`, `requires_pagefile_gb`, `changelog`, `local_match`, `deploy`) plus mutation/fuzz regression tests and full-endpoint smoke coverage.
- Engineering/CI: single dependency source via `pyproject.toml` (`requirements*.txt` use `-e .`), PR version consistency check, branch coverage gate, macOS smoke job, pytest multi-project import mode and docs alignment.
- Catalog versions v2–v7: 29 models, downloadable audio/upscale/3D entries, first-party HTTPS `source_url` values, `downloadable`/`local_only` stats, clean-machine six-category coverage, and honest self-supplied ComfyUI workflow guidance.

### Changed

- Planning uses stable total RAM as baseline (available memory only drives low-memory warnings), caps SSD streaming to space remaining after model files + headroom, uses the model's actual disk, and reflects installed `local_size_gb` in tier planning.
- CUDA tier size caps scale with detected VRAM (`max(max_model_size_gb, vram_total * 0.9)`); reference-machine limits no longer block a 24 GB card from running a resident 12 GB model.
- Requirement thresholds use a 3% GiB/GB tolerance; removed the dead `budgets.ram_gb` field.
- Local-only catalog entries are enabled only when scanning matches them; they never become tier primaries or download counts on clean machines. ComfyUI entries no longer ship empty-node workflow JSON files and clearly state that users must supply their own workflow.
- `--allow-host` is documented as a Host-header guard, not access control; non-loopback binding prints a token warning; cross-site `Sec-Fetch-Site: cross-site` API requests (including expensive GET probes) are rejected with 403.
- Catalog cards evaluate the best fit across all tier tags; `/api/v1/models` exposes `fit_by_tier` once, supports optional `limit/offset`, and `/api/v1/local-models` omits full `items` unless `include_items=true`.
- Frontend: Supabase status refreshes after save; URL state syncs view/tier; inline-JS-free dynamic escaping; dynamic gauge maxima; no hardcoded years.
- Docs, SECURITY and CHANGELOG aligned with actual behavior; tests are fully offline and CI pins Action SHAs with Dependabot updates.

### Fixed

- Accept IPv6 loopback hosts (`http://[::1]:8765`) by adding bracketed IPv6 literals to the Starlette `TrustedHostMiddleware` allowlist.
- Reject malformed remote catalog optional fields (e.g. `tags: [1]`) before replacement instead of letting search endpoints crash with 500; publish script reuses `validate_catalog(..., trusted_sources=True)` so clients cannot reject a snapshot that publishing accepted.
- Redact arbitrary POSIX mount paths (`/ssd2/...`, `/usr/local/...`, custom mounts), UNC shares and engine/disk directory fields in default `export` output while leaving URLs and ratios untouched.
- Validate `scan_cache.json` with `schema_version` and structure checks so corrupt/outdated caches trigger rescan instead of 500s; scan Ollama manifests to blob sizes; include depth-4 directories; tolerate `custom_nodes.iterdir()` errors.
- Enforce Supabase URL allowlist in `resolve_config()` and `SupabaseCatalogClient.__init__` (not only HTTP settings), reject non-base paths/query/fragment, serialize `update_config`, and surface invalid environment config as `config_error`.
- Require existing directories and cap roots in `PUT /settings/roots`; reject empty/nonexistent/non-directory CLI `scan --roots`; validate `models --category`; validate unknown category/runtime/tier consistently as 422.
- Unify uninstalled download/launch target directories (`<MODEL_ROOT>/<model-id>`), inject launch context (`{COMFYUI_DIR}`, `{TOOLS_ROOT}`), fix faster-whisper placeholder, cross-platform ComfyUI launch and Linux `/` mount matching.
- Parse current `nvidia-smi -q` headers with CSV fallback; parse `CUDA UMD Version` and driver-family CUDA fallbacks; report post-sync catalog version; preserve scan cache on partial HTTP scans; write remote cache before mutating memory.
- Mirror ComfyUI workflow wording into launch output and validation cleanup; remove dead `emptyHints`, `reload_catalog`, `reset_paths_cache`, `workbench` field and unused helpers.
- CI/documentation fixes: `--import-mode=importlib`, Windows/macOS smoke, coverage branch gate, version consistency in PR CI, generated example artifact, and all v4–v7 catalog reference updates.

## [0.2.0] - 2026-12-17

### Added

- FastAPI service, dark zero-build web console, CLI, local model scanner and
  four-tier planner, Supabase catalog sync with rollback protection.