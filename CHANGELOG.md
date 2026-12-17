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