#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m py_compile app.py
docker compose config --quiet
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:8185/healthz
curl -fsS http://127.0.0.1:8185/welcome >/dev/null
curl -fsS http://127.0.0.1:8185/robots.txt >/dev/null
curl -fsS http://127.0.0.1:8185/api/plans >/dev/null
test "$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8185/api/sites)" = 401
echo
echo "Basic release checks passed; run pytest and scripts/backup-verify.sh for full validation."
