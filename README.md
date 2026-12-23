![LeadNado product concept banner](cover.png)

*Product concept illustration; some depicted features are planned.*

# LeadNado

[![Automated checks](https://github.com/cuzzaintit321/leadnado/actions/workflows/ci.yml/badge.svg)](https://github.com/cuzzaintit321/leadnado/actions/workflows/ci.yml)

**Visitor intelligence and consent-based lead generation.**

LeadNado is a self-hosted platform designed to help businesses understand website engagement and turn qualified, permission-based leads into customer relationships.

> Private evaluation only. Customer workspaces, anonymous analytics, consent records, campaign drafts and Stripe test checkout are available. Live delivery and production billing remain disabled.

## Engineering overview

A consent-oriented web analytics and lead workflow prototype: browser events flow through FastAPI into PostgreSQL before being presented in an administrative dashboard. Anonymous analytics and campaign drafts are intentionally distinct from verified contact identity, live delivery and production billing.

**Source map**

- [`app.py`](app.py) — API and workspace logic.
- [`static`](static) — Browser tracking and interface.
- [`compose.yaml`](compose.yaml) — Application and PostgreSQL services.
- [`test_origin.py`](test_origin.py) — Origin validation tests.
- [`docs`](docs) — Project documentation.

## Current capabilities

- Multi-website administration
- Consent-triggered JavaScript tracking
- Anonymous returning-browser detection
- Page-view analytics and engagement scoring
- PostgreSQL persistence
- Website and associated event deletion
- Docker Compose deployment

## Architecture

Browser tracking script → FastAPI collection endpoint → PostgreSQL → administrative dashboard.

## Local setup

```bash
git clone https://github.com/cuzzaintit321/leadnado.git
cd leadnado
printf 'DB_PASSWORD=%s\nADMIN_PASSWORD=%s\n' "$(openssl rand -hex 24)" "$(openssl rand -hex 24)" > .env
chmod 600 .env
docker compose up -d --build
```

Open http://localhost:8185 and sign in as admin using ADMIN_PASSWORD. For remote deployments use an SSH tunnel or a properly configured HTTPS reverse proxy.

## Private beta accounts

Administrators can provision customer accounts through POST /api/admin/customers with a JSON username and password (minimum 16 characters). Customers sign in using HTTP Basic over HTTPS or a trusted SSH tunnel. Website listing, creation, statistics and deletion are scoped to the authenticated owner. Existing sites remain assigned to the administrator.

This is an initial account-isolation implementation, not a complete authentication system. Public registration, password recovery, authentication throttling and independent isolation tests are required before public launch.

## Roadmap

- [ ] Runtime integration tests and CI
- [ ] Collection rate limits and scheduled retention
- [ ] Customer authentication and tenant isolation
- [ ] Marketing site and responsive dashboard
- [ ] Licensed B2B company enrichment
- [ ] Consent-based contact management and CRM
- [ ] Email campaigns, suppression lists and unsubscribe handling
- [ ] AI-assisted campaign drafting
- [ ] Stripe billing and entitlement enforcement
- [ ] Production deployment and security review

## Privacy

Call the tracking function only after appropriate consent. The prototype honors browser GPC and DNT signals, excludes URL query strings, and does not collect names or email addresses. Browser identifiers are pseudonymous, not proof of identity. Do not deploy publicly until security, retention and applicable privacy obligations have been reviewed.

## Beta handoff

- Public product preview: /welcome
- Authenticated analytics dashboard: /
- Database readiness: /healthz
- [Production checklist](docs/production.md)
- [Commercial integration requirements](docs/integrations.md)
- [CI results](https://github.com/cuzzaintit321/leadnado/actions)

The current scope is consent-based anonymous analytics with administrator-provisioned customer accounts. Do not accept paying customers or expose administrative endpoints publicly before security and runtime verification.

## Status

The integration suite exercises account provisioning, cross-customer access checks, quotas and PostgreSQL recovery. Verify the production environment separately.

## Commercial Licensing

Original proprietary material is reserved to Jason Paul Edwards. Commercial use, redistribution, resale and white-label licensing require prior written authorization and agreed licensing fees, except where existing licenses, applicable law or GitHub terms permit otherwise. Third-party materials retain their respective licenses.

For pricing and licensing inquiries, visit [jasonpauledwards.com](https://jasonpauledwards.com/). See [LICENSE](LICENSE) for applicable terms.
