# Production readiness

Current release is a single-administrator analytics preview, not a multi-tenant SaaS.

## Release gates
- CI must pass on the release commit.
- Verify consent behavior, collection, deletion and rate limits in staging.
- Configure HTTPS, restrict admin access and review reverse proxy request limits.
- Establish backup retention and test restoring a database backup.
- Review privacy notices, data retention, access control and incident response.
- Do not enable individual identification, email delivery or paid plans until integrations and compliance checks are complete.

## Deployment
Generate random database and administrator credentials locally; never commit .env.
Run docker compose up -d --build and inspect docker compose ps.
Check /healthz locally. Keep port 8185 bound to loopback.
Use a reverse proxy with HTTPS for public collection and restrict administrative routes to trusted access.

## Backup and recovery
Run a PostgreSQL logical backup using pg_dump from the database container.
Store encrypted backups off-host and test restores in a separate environment.
Record the release commit before upgrading. Roll back code only after checking schema compatibility.

## External dependencies
Company enrichment requires a licensed provider. Email delivery requires verified sender identity and consent/suppression handling. Stripe requires configured products, secrets and verified webhooks. None of these integrations is currently active.
