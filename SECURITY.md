# Security Policy

## Supported versions

Security fixes are applied to the latest release on `main` (currently the `0.29.x` line). Older releases and archived repositories may not receive fixes.

## Reporting a vulnerability

Please **do not** open a public issue for security problems. Use GitHub's private vulnerability reporting:

**https://github.com/i-am-cie/local-ai-hub-next/security/advisories/new**

Include the affected version, reproduction steps, expected impact, and any relevant logs (redact secrets, tokens, and personal paths). If you cannot use GitHub Advisories, you may open a minimal issue asking the maintainer for a private channel without disclosing details.

- Please give the maintainer a reasonable opportunity to investigate and release a fix before public disclosure.
- Reports are handled on a best-effort basis; valid reports are credited in the advisory or release notes unless you prefer otherwise.
- Please test only against your own installation and do not access other users' devices or data.

## Scope

In scope:

- Local AI Hub desktop application, CLI, local HTTP API, and bundled MCP server
- Update, signature, integrity, and release verification code in this repository
- Feedback center client and optional cloud migrations under `supabase/`
- Build, packaging, and installer scripts in this repository

Out of scope:

- Vulnerabilities in third-party models, runtimes (Ollama, llama.cpp, ComfyUI, Python packages), or upstream binaries
- Issues that require a compromised device, debugger, modified local data directory, or administrator-level access
- Missing commercial Authenticode signing certificate (the project documents this and compensates with SHA-256 + Ed25519 verification)
- Self-hosted Supabase deployments that were modified from the published migrations

## Security design summary

- **Local-first & loopback by default**: local HTTP/MCP services bind to loopback; Host and Origin checks protect write routes. Binding to a LAN address requires explicit opt-in and an access token.
- **Write gating & approvals**: Agent actions, MCP write tools, external MCP tools, and skill execution are gated; risky operations require user approval and rollback is available.
- **Secrets & privacy**: secrets are not committed to the repository, not written to logs, and not synced by cloud features. Cloud sessions use Windows DPAPI; diagnostic exports and feedback attachments are redacted before upload.
- **Optional cloud**: cloud features are self-hosted and disabled by default. Clients use only the public anon / publishable key and reject `service_role` / secret keys; Supabase tables use row-level security (RLS) and rate limits.
- **Updates & supply chain**: model catalog snapshots and software update manifests are verified before use; releases use Ed25519 signatures, SHA-256 checks, and an embedded integrity manifest checked at startup. Actions and dependencies are pinned and updated via Dependabot.
- **Local file safety**: scanners are read-only; downloads, backups, and installers validate paths and hashes; update failures roll back after a health check.

## Verifying a release

Each release publishes the installer plus `.sha256`, `.sig`, `.pubkey`, `latest.json(.sig)`, `.integrity.json(.sig)` and `trust-snapshot.json(.sig)` assets. Verify the installer hash before running:

```powershell
Get-FileHash .\LocalAIHub-Setup-<version>.exe -Algorithm SHA256
```

Compare it with the Release page and `LocalAIHub-Setup-<version>.exe.sha256`. Build and signing details are documented in [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md).

## Disclosure policy

Please use coordinated disclosure: report privately, allow time for a fix and release, and avoid publishing details before a fixed release is available. This policy may be updated as the project evolves.