![LeadNado product concept banner](cover.png)

*Product concept illustration; some depicted features are planned.*

# LeadNado

[![CI](https://github.com/cuzzaintit321/leadnado/actions/workflows/ci.yml/badge.svg)](https://github.com/cuzzaintit321/leadnado/actions/workflows/ci.yml)

**Visitor intelligence and consent-based lead generation.**

LeadNado is a self-hosted platform designed to help businesses understand website engagement and turn qualified, permission-based leads into customer relationships.

> Private evaluation only. Customer workspaces, anonymous analytics, consent records, campaign drafts, optional admin-only AI draft assistance, and Stripe test-mode checkout/webhooks are available. Live email delivery, B2B company enrichment, and production billing remain disabled.

## Current capabilities

- Multi-website administration with per-owner tenant isolation and quotas
- Consent-triggered JavaScript tracking (`static/pixel.js`) honoring GPC and DNT
- Anonymous returning-browser detection (hashed visitor IDs, query-stripped paths)
- Page-view analytics and engagement scoring
- Permission-based CRM contact management and formula-safe CSV export
- Campaign draft management and optional admin-only AI draft generation
- Optional Stripe test-mode checkout and idempotent HMAC-verified webhooks
- Automated retention cleanup (`30` days for events, `1` hour for collection rate windows)
- PostgreSQL 16 persistence with connection pooling (`psycopg_pool`) and backup verification
- Hardened Docker Compose deployment

## Architecture

Browser tracking script (`static/pixel.js`) → FastAPI collection & API server (`app.py`) → PostgreSQL 16 → authenticated dashboard (`/`) & public preview (`/welcome`).

See [Architecture documentation](docs/ARCHITECTURE.md) for component, schema, and trust-boundary details.

## Local setup

```bash
git clone https://github.com/cuzzaintit321/leadnado.git
cd leadnado
cp .env.example .env
printf 'DB_PASSWORD=%s\nADMIN_PASSWORD=%s\n' "$(openssl rand -hex 24)" "$(openssl rand -hex 24)" > .env
chmod 600 .env
docker compose up -d --build
```

Open `http://127.0.0.1:8185` and sign in as `admin` (or `ADMIN_USER`) using `ADMIN_PASSWORD`. For remote deployments, use an SSH tunnel or a properly configured HTTPS reverse proxy.

## Configuration

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `DB_PASSWORD` | Yes (Compose) | — | PostgreSQL password for `leadnado` role |
| `DATABASE_URL` | Yes (App) | Compose sets automatically | PostgreSQL connection string |
| `ADMIN_USER` | No | `admin` | Administrator HTTP Basic username |
| `ADMIN_PASSWORD` | Yes | — | Non-empty administrator password |
| `LOG_LEVEL` | No | `INFO` | Python logging level |
| `OPENAI_API_KEY` | No | `""` | Optional OpenAI API key for admin-only AI drafts |
| `OPENAI_MODEL` | No | `""` | Optional OpenAI model name for `/api/ai/draft` |
| `STRIPE_SECRET_KEY` | No | `""` | Optional Stripe test key (`sk_test_*`) |
| `STRIPE_PRICE_PRO`, `STRIPE_PRICE_BUSINESS`, `STRIPE_PRICE_AGENCY` | No | `""` | Stripe test price IDs |
| `PUBLIC_BASE_URL` | No | `""` | `https://` base URL for Stripe checkout redirects |
| `STRIPE_WEBHOOK_SECRET` | No | `""` | Stripe webhook signing secret |
| `ENABLE_TEST_ENTITLEMENTS` | No | `0` | Set to `1` to apply test-mode subscription site quotas |

## API endpoints

| Method & Path | Auth | Description |
| --- | --- | --- |
| `GET /welcome` | Public | Public product preview page |
| `GET /healthz` | Public | Database connectivity readiness check (`200` / `503`) |
| `GET /robots.txt` | Public | Search crawler directives |
| `GET /api/plans` | Public | Plan pricing preview (`billing_enabled: false`) |
| `POST /collect/{site}` | Origin match | Consent-triggered anonymous page-view ingestion |
| `POST /api/billing/webhook` | Stripe HMAC | Idempotent Stripe test-mode webhook receiver |
| `GET /` | Basic Auth | Authenticated dashboard |
| `POST /api/admin/customers` | Admin Basic Auth | Provision isolated customer account (min 16-char password) |
| `GET/POST /api/sites`, `DELETE /api/sites/{site}`, `GET /api/stats/{site}` | Basic Auth | Owner-scoped website management and 7-day stats |
| `GET/POST /api/contacts`, `DELETE /api/contacts/{contact}`, `GET /api/contacts/export` | Basic Auth | Owner-scoped permission contacts and CSV export |
| `GET/POST /api/campaigns`, `DELETE /api/campaigns/{draft}` | Basic Auth | Owner-scoped campaign drafts |
| `GET /api/integrations`, `POST /api/ai/draft` | Basic Auth | Integration status and admin-only AI draft generation |
| `POST /api/billing/checkout`, `GET /api/billing/status` | Basic Auth | Customer test checkout and subscription status |

## Verification & testing

Run static analysis, security scans, dependency audits, and automated tests locally:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
ruff check .
bandit app.py
bandit -r tests test_origin.py -s B101
pip-audit
pytest -v
```

Run end-to-end Docker Compose verification and PostgreSQL backup restoration:

```bash
bash scripts/verify.sh
bash scripts/backup-verify.sh
```

## Roadmap

- [x] Runtime integration tests, unit/security regression tests, and CI
- [x] Collection rate limits and scheduled retention
- [x] Customer authentication and tenant isolation
- [x] Marketing preview and accessible, CSP-hardened dashboard
- [x] Consent-based contact management and formula-safe CSV export
- [x] AI-assisted campaign drafting (admin-only preview)
- [x] Stripe test-mode billing checkout, webhooks, and opt-in entitlements
- [ ] Licensed B2B company enrichment
- [ ] Verified email campaign delivery, suppression lists, and unsubscribe handling
- [ ] Production billing activation and external legal/compliance sign-off

## Privacy

Call `window.leadnadoTrack()` only after appropriate user consent. The tracking script honors browser Global Privacy Control (`Sec-GPC`) and Do Not Track (`DNT`) signals, excludes URL query strings and fragments, and does not collect names or email addresses. Browser identifiers are pseudonymous, not proof of identity. Do not deploy publicly until security, retention, and applicable privacy obligations have been reviewed.

## Documentation & Policies

- [Architecture overview](docs/ARCHITECTURE.md)
- [Production checklist](docs/production.md)
- [Commercial integration requirements](docs/integrations.md)
- [Security policy](SECURITY.md)
- [Contributing guide](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)
- [CI workflow runs](https://github.com/cuzzaintit321/leadnado/actions)

## Commercial Licensing

Original proprietary material is reserved to Jason Paul Edwards. Commercial use, redistribution, resale, and white-label licensing require prior written authorization and agreed licensing fees, except where existing licenses, applicable law, or GitHub terms permit otherwise. Third-party materials retain their respective licenses.

For pricing and licensing inquiries, visit [jasonpauledwards.com](https://jasonpauledwards.com/). See [LICENSE](LICENSE) for applicable terms.
