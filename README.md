# Kwargana Biz Enterprise — Backend (`kbiz-Backend`)

Single source of truth API, business rules, immutable stock ledger, PDF generator, OpenAPI contract, and GCP deployment scripts for Kwargana Biz Enterprise (Nigeria, NGN integer kobo, `Africa/Lagos`).

- **Website repository:** https://github.com/MalamNasir01/kbiz-web
- **Admin + POS repository:** https://github.com/MalamNasir01/kbiz-admin

## Stack

- Python 3.13, Django 5.2 LTS (`django.contrib.admin` disabled), Django REST Framework
- PostgreSQL 16 (with immutable triggers on `inventory_stockmovement` and `audit_auditlog`)
- OpenAPI 3 schema via `drf-spectacular` (committed at `openapi/schema.yaml`)
- WeasyPrint for A4 PDF invoices and 21:00 WAT Daily PDF Reports (with Noto/DejaVu `₦` glyph support)
- pytest, Ruff, mypy

## Quick Start (Local Development)

### Option A: Docker Compose (API + PostgreSQL + Mailpit email inbox)
```bash
cp .env.example .env
docker compose up --build
```
- API: http://localhost:8000/healthz
- Mailpit inbox (password resets, low-stock alerts, daily PDF emails): http://localhost:8025

### Option B: Local Python Virtualenv + Local PostgreSQL
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env

# Run migrations and seed default units (Paint Shop, Poultry, Crop Farm) & UOMs
DJANGO_SETTINGS_MODULE=config.settings.local python manage.py migrate
DJANGO_SETTINGS_MODULE=config.settings.local python manage.py seed_business_units

# Create the first Owner account (no default passwords are ever shipped)
DJANGO_SETTINGS_MODULE=config.settings.local python manage.py create_owner

# Start the API server
DJANGO_SETTINGS_MODULE=config.settings.local python manage.py runserver 127.0.0.1:8000
```

## Testing, Linting & Schema Contract

```bash
# Lint & static type checking
ruff check .
mypy apps config

# Full PostgreSQL test suite (requires running PostgreSQL)
pytest tests/ -v

# Regenerate / verify committed OpenAPI schema
python scripts/export_openapi.py
python scripts/export_openapi.py --check

# Django production security check
DJANGO_SETTINGS_MODULE=config.settings.production \
DJANGO_SECRET_KEY=verify-only-placeholder-key-at-least-50-characters-long \
DJANGO_ALLOWED_HOSTS=api.example.com \
CORS_ALLOWED_ORIGINS=https://www.example.com,https://admin.example.com \
CSRF_TRUSTED_ORIGINS=https://www.example.com,https://admin.example.com \
python manage.py check --deploy --fail-level WARNING
```

## Documentation & Operations

- [Architecture Notes](docs/ARCHITECTURE.md)
- [GCP Deployment, Rollback & Database Recovery Guide](docs/DEPLOYMENT.md)
- [Plain-Language Owner & Cashier User Guide](docs/USER_GUIDE.md)
- [Build Progress & Decisions Log](docs/PROGRESS.md)

## Uploaded files

- **Public storage** (`default`): product photos.
- **Private storage** (`private`): expense receipts. They have no public address and open only through `GET /api/v1/expenses/{id}/receipt/`, for the owner or a manager of that business unit.

After first deploying this, move any receipts saved before the change. The first command only lists them:

```bash
python manage.py move_receipts_to_private
python manage.py move_receipts_to_private --apply
```

Run it with the API service account (`kbiz-api-sa`), which can use both buckets; the jobs account cannot use the public one.
