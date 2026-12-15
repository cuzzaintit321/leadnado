#!/usr/bin/env bash
# Create a logical backup and replay it into an isolated, disposable PostgreSQL instance.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
dir=$(mktemp -d "${HOME:?}/leadnado-backup.XXXXXXXX")
docker compose exec -T db pg_dump -U leadnado -d leadnado -Fc --no-owner --no-acl > "$dir/pending.dump"
scratch=$(docker run -d --network none -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=recovery postgres:16)
cleanup() {
    docker rm -fv "$scratch" >/dev/null
}
trap cleanup EXIT
for attempt in {1..60}; do
    if docker exec "$scratch" pg_isready -h 127.0.0.1 -U postgres -d recovery -q; then
        break
    fi
    sleep 1
done
docker exec -i "$scratch" pg_restore -U postgres -d recovery --no-owner --no-acl --exit-on-error --single-transaction < "$dir/pending.dump"
docker exec -i "$scratch" psql -X -q -U postgres -d recovery -v ON_ERROR_STOP=1 >/dev/null <<'SQL'
SELECT count(*) FROM customers;
SELECT count(*) FROM sites;
SELECT count(*) FROM events;
SELECT count(*) FROM contacts;
SELECT count(*) FROM campaign_drafts;
SELECT count(*) FROM billing_events;
SELECT count(*) FROM billing_checkouts;
SELECT count(*) FROM subscriptions;
SQL
mv "$dir/pending.dump" "$dir/verified.dump"
printf 'Verified private backup at %s/verified.dump\n' "$dir"
