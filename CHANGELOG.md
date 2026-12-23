# Changelog

All notable changes to LeadNado are documented in this file.

## Unreleased

### Security
- Upgraded `fastapi` to `0.168.4`, `uvicorn` to `0.58.0`, and `psycopg[binary,pool]` to `3.3.11`, resolving 7 known vulnerabilities in transitive dependency `starlette` (`0.46.2` -> `1.11.2`).
- Fixed authentication brute-force rate-limit bypass where `admin` credentials were validated before checking `auth_limits`.
- Added fail-closed guard on empty `ADMIN_PASSWORD`, constant-time dummy `scrypt` execution for unknown customer usernames, and `Retry-After: 300` header on `429` responses.
- Enforced strict `Content-Security-Policy` (no `'unsafe-inline'`), `Permissions-Policy`, `Cross-Origin-Opener-Policy`, and `Cross-Origin-Resource-Policy` headers.
- Moved HTML pages out of `/static/` into `pages/` so `/static/index.html` is not served unauthenticated.
- Enforced `http`/`https`-only schemes, empty userinfo/path/query checks, non-empty `visitor`, and control-character rejection on `/collect/{site}`.
- Replaced `urllib.request.urlopen` with direct `http.client.HTTPSConnection` (verified TLS, no redirects, bounded 1 MiB response reads) for OpenAI and Stripe API calls.
- Fixed `/api/ai/draft` joining multi-part responses with literal `\\n` instead of `\n`, validated `CheckoutRequest.plan` strictly, and fixed same-second `subscriptions` updates in Stripe webhook handling.
- Hardened `Dockerfile` (`.dockerignore`, explicit non-root UID/GID, `HEALTHCHECK`, graceful shutdown timeout) and `compose.yaml` (`read_only: true`, `tmpfs`, `cap_drop: ALL`, `pids_limit`, `mem_limit`, `cpus`).

### Reliability & Quality
- Added `psycopg_pool.ConnectionPool` lifecycle management with graceful shutdown and `503` handling when PostgreSQL is unavailable.
- Added structured logging, global exception handlers preventing stack trace leakage, and PEP 8 formatting across `app.py`.
- Added `/robots.txt`, WCAG accessibility labels/tables/skip-links, and SEO/OpenGraph metadata on `/welcome`.

### Testing, CI & Documentation
- Expanded automated test suite in `tests/` alongside `test_origin.py` covering auth throttling, tenant isolation, collection checks, CSV formula neutralization, AI drafting, Stripe webhooks, and retention cleanup.
- Expanded `.github/workflows/ci.yml` with `permissions: contents: read`, `ruff`, `bandit`, `pip-audit`, `pytest`, `docker compose config`, and enhanced live PostgreSQL smoke checks.
- Added `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, and `docs/ARCHITECTURE.md`, and updated `README.md` and `docs/production.md`.
