![LeadNado product concept banner](cover.png)

*Product concept illustration; some depicted features are planned.*

# LeadNado

**Visitor intelligence and consent-based lead generation.**

LeadNado is a self-hosted platform designed to help businesses understand website engagement and turn qualified, permission-based leads into customer relationships.

> Development preview: not production-ready. Anonymous browser analytics are implemented; named identity resolution, campaigns and billing are planned.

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

## Status

Initial implementation committed; runtime and deployment verification pending.
