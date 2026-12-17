# Changelog

All notable changes to this project are documented here. The project follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed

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
- Plan RAM offload from currently available memory and cap SSD streaming to the
  space remaining after model files + headroom; add low-RAM warnings; use
  `model_disk` in the dashboard gauges with dynamic capacity scales.
- Catalog cards evaluate fit in the lowest listed tier (`evaluated_in_tier`),
  and `models --tier` validates choices; `--data-dir` works before or after
  subcommands.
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
- CI: mypy checks `scripts` too, Windows smoke runs the full test suite, and new
  regression tests cover docs/CSP, LAN writes, clean-machine plans, budgets,
  CUDA parsing, Supabase redirects/clearing, scanner truncation and CLI flags.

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