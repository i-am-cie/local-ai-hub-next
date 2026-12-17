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
- Mutating HTTP methods require a same-origin `Origin` (or `Referer`) header;
  there is no wildcard CORS.
- Partial scans via HTTP are restricted to configured model roots and never
  overwrite the full scan cache.
- The dashboard/API omit the machine hostname.
- `LAH_DISABLE_NETWORK=1` blocks all outbound Supabase requests.
- Supabase URL settings accept `https://*.supabase.co` (or localhost) by
  default; self-hosted hosts require `LAH_ALLOW_CUSTOM_SUPABASE=1`.
- `service_role` keys must never be stored in `settings.json`, shipped in the
  client, or committed. Only the publish script reads them from the environment.

When filing bugs, redact usernames, local paths, project URLs, and API keys.