# Contributing to LeadNado

Thank you for contributing to LeadNado. Note that this repository is governed by proprietary copyright terms in [LICENSE](LICENSE); check licensing terms before submitting or reusing code.

## Local Development Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt -r requirements-dev.txt
```

## Verification Checklist

Run all quality, security, and test checks locally before opening a pull request:

```bash
python3 -m py_compile app.py
ruff check .
bandit app.py
bandit -r tests test_origin.py -s B101
pip-audit
pytest -v
```

To verify the full Docker Compose + PostgreSQL 16 stack and backup restoration:

```bash
cp .env.example .env
# Set random DB_PASSWORD and ADMIN_PASSWORD in .env
bash scripts/verify.sh
bash scripts/backup-verify.sh
docker compose down -v
```

## Coding & Security Standards

- Follow PEP 8 formatting (100-character line limit enforced by `ruff`).
- Never introduce raw SQL string formatting/interpolation, `innerHTML`, `#nosec` suppressions, or inline `<script>` / `<style>` tags that weaken the strict Content Security Policy.
- Add or update unit/security regression tests in `tests/` for every behavioral or security change.
- Never commit `.env` files, credentials, tokens, or real customer data.
