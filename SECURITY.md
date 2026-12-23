# Security Policy

## Supported Scope

LeadNado is a self-hosted private-evaluation platform. Security updates apply to the `main` branch. Live email delivery, B2B company enrichment, and production billing remain disabled.

## Reporting a Vulnerability

Please report suspected security vulnerabilities privately rather than opening a public GitHub issue.

- **Contact**: [https://jasonpauledwards.com/](https://jasonpauledwards.com/) (or GitHub Private Vulnerability Reporting if enabled on the repository).
- **Include**: Affected endpoint or file, reproduction steps, impact assessment, and any suggested remediation.
- **Response Expectations**: We aim to acknowledge reports promptly and coordinate remediation before public disclosure.

## Implemented Security Controls

- **Authentication & Brute-Force Protection**: HTTP Basic Auth with `scrypt` (`N=16384, r=8, p=1`) password hashing for customer accounts, constant-time comparison (`hmac.compare_digest`), dummy hashing on unknown usernames, fail-closed empty-password checks, and PostgreSQL-backed per-IP throttling (`auth_limits`, 20 failures per 5-minute window returning HTTP `429` with `Retry-After: 300`).
- **Tenant Isolation & Authorization**: Every website, analytics query, contact, campaign draft, and billing record is scoped to the authenticated `owner` (`admin` or `customer:<username>`).
- **CSRF & Origin Validation**: State-changing `/api/*` requests (excluding `/api/billing/webhook`) reject `Sec-Fetch-Site: cross-site` / `same-site` and mismatched `Origin` headers.
- **Collection Endpoint Hardening**: `/collect/{site}` requires `http`/`https` `Origin` matching the registered `sites.domain`, honors `Sec-GPC: 1` and `DNT: 1`, caps payloads at `2048` bytes (`413`), strips query/fragment strings, hashes visitor IDs, and rate-limits to `600` hits/minute per site.
- **Webhook & Outbound TLS Security**: Stripe test-mode webhooks verify HMAC-SHA256 signatures, enforce a 300-second timestamp window, reject `livemode: true`, and persist `billing_events` idempotently. Outbound OpenAI and Stripe requests use `http.client.HTTPSConnection` with verified TLS and no redirects.
- **Security Headers & Strict CSP**: Enforces `Content-Security-Policy` without `'unsafe-inline'`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Resource-Policy` (`cross-origin` only on `/static/pixel.js` and `/collect/*`), and `Cache-Control: no-store` on dynamic routes.
- **CSV Formula Neutralization**: `/api/contacts/export` prefixes spreadsheet formula triggers (`=`, `+`, `-`, `@`, `\t`, `\r`, `\n`) with `'`.
- **Container Hardening**: Non-root `appuser`, `read_only: true` root filesystem on `app`, `no-new-privileges:true`, `cap_drop: ALL`, `pids_limit`, memory/CPU limits, and loopback-only port binding (`127.0.0.1:8185`).
