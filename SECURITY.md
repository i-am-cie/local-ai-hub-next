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
  Hosts listed in `--allow-host` are trusted for **both reads and writes**
  (scan, catalog sync, settings); wildcard `*` is supported but strongly
  discouraged. Only bind to a non-loopback address on a trusted LAN.
- Mutating HTTP methods require a same-origin `Origin` (or `Referer`) header
  whose netloc matches the request `Host` and whose hostname is in the allowed
  host list; missing or cross-origin headers are rejected with 403. There is no
  wildcard CORS.
- In non-loopback (LAN) mode, GET responses still include absolute local model
  paths and tool paths (which may contain the OS username). Do not expose the
  service to the public internet; firewall it to trusted hosts or keep the
  default `127.0.0.1` binding.
- Partial scans via HTTP are restricted to configured model roots and never
  overwrite the full scan cache.
- The dashboard/API omit the machine hostname.
- `/docs` and `/redoc` serve Swagger UI / ReDoc assets from `/static/vendor/`
  (no external CDN). Only those two static HTML pages get a CSP that allows
  inline bootstrap scripts; all other responses keep `script-src 'self'`.
- Supabase sync streams responses with a 2 MB cap, refuses redirects
  (`follow_redirects=False`) so `apikey`/`Authorization` headers cannot follow a
  cross-origin redirect, and URL-quotes table names.
- `LAH_DISABLE_NETWORK=1` blocks all outbound Supabase requests.
- Supabase URL settings accept `https://*.supabase.co` (or localhost) by
  default; self-hosted hosts require `LAH_ALLOW_CUSTOM_SUPABASE=1`. Saved anon
  keys are never returned by the API; use the explicit `clear_anon_key` option
  to remove one.
- `service_role` keys must never be stored in `settings.json`, shipped in the
  client, or committed. Only the publish script reads them from the environment.

When filing bugs, redact usernames, local paths, project URLs, and API keys.