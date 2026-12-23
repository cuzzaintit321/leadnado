# LeadNado Architecture

## Overview

LeadNado is a self-hosted visitor intelligence and consent-based CRM preview platform built with FastAPI, PostgreSQL 16, and vanilla browser JavaScript.

```mermaid
flowchart LR
    Visitor["Visitor Browser (pixel.js)"] -->|"POST /collect/{site} (Origin + GPC/DNT)"| API["FastAPI App (app.py)"]
    Operator["Admin / Customer Browser"] -->|"HTTP Basic Auth over HTTPS/SSH"| API
    API -->|"psycopg_pool (statement_timeout=5s)"| DB[("PostgreSQL 16")]
    API -->|"HTTPS POST (Optional, Admin-only)"| OpenAI["OpenAI Responses API"]
    API -->|"HTTPS POST (Optional, Test mode)"| Stripe["Stripe Checkout API"]
    Stripe -->|"POST /api/billing/webhook (HMAC-SHA256)"| API
```

## Components

| Component | Path | Responsibility |
| --- | --- | --- |
| Web & API server | [`app.py`](../app.py) | Auth, CSRF/header middleware, analytics API, collection, CRM contacts, campaign drafts, AI/Stripe test integrations, retention purge |
| Browser collector | [`static/pixel.js`](../static/pixel.js) | Consent-triggered `window.leadnadoTrack()`, GPC/DNT check, pseudonymous `localStorage` UUID, `sendBeacon` submission |
| Dashboard client | [`static/app.js`](../static/app.js) | Fetches `/api/*` endpoints and updates DOM safely via `textContent` |
| HTML templates | [`pages/landing.html`](../pages/landing.html), [`pages/index.html`](../pages/index.html) | Public preview (`/welcome`) and authenticated dashboard (`/`) |
| Styles & icon | [`static/styles.css`](../static/styles.css), [`static/favicon.svg`](../static/favicon.svg) | CSP-compliant external stylesheet and SVG icon |
| Database | PostgreSQL 16 ([`compose.yaml`](../compose.yaml)) | Persistent storage, connection pooling, advisory locks, cascade deletion |

## Data Model

Schema initialization runs idempotently inside `lifespan` (`init_schema`):

- `customers(username, salt, password_hash)` — scrypt-hashed customer credentials
- `sites(id, domain, owner)` — unique `(owner, domain)` websites with quota enforcement
- `events(id, site, visitor, path, created)` — hashed visitor ID + stripped path, cascading on site delete
- `contacts(id, owner, email, name, permission_note, created)` — unique `(owner, email)` permission-based contacts
- `campaign_drafts(id, owner, subject, body, created)` — draft messages for review
- `auth_limits(bucket, hits, expires)` — SHA-256 IP failure counters (5-minute window)
- `collection_limits(site, minute, hits)` — per-site per-minute ingestion counters (600/min cap)
- `billing_events(id, event_type, received)` — deduplicated Stripe test webhook receipts
- `billing_checkouts(session_id, owner, payment_status, received)` — completed checkout receipts
- `subscriptions(id, owner, status, plan, event_time)` — test-mode subscription states

## Trust Boundaries & Lifecycle

1. **Public Routes**: `/welcome`, `/healthz`, `/robots.txt`, `/api/plans`, `/static/pixel.js`, `/static/styles.css`, `/static/favicon.svg`, `/collect/{site}`, and `/api/billing/webhook` (authenticated via Stripe HMAC signature).
2. **Authenticated Routes**: `/` and all other `/api/*` endpoints require HTTP Basic Auth (`auth` dependency) and scope all queries/mutations by `owner`.
3. **Retention & Graceful Shutdown**: On startup, `lifespan` opens `ConnectionPool`, applies DDL, and starts an hourly `cleanup_loop()` calling `purge()` to delete `events` older than 30 days, expired `auth_limits`, and `collection_limits` older than 1 hour. On `SIGTERM`, the background task is cancelled and the pool closes cleanly.
