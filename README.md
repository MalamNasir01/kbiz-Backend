# Kwargana Biz Enterprise — Backend API (`kbiz-Backend`)

Single source of truth API, business rules, stock ledger, PDF engine, and GCP deployment scripts for Kwargana Biz Enterprise.

## Stack
- Python 3.13, Django 5.2 LTS, Django REST Framework
- PostgreSQL 16 (Docker Compose locally, Cloud SQL in GCP)
- OpenAPI 3 contract via `drf-spectacular` (`openapi/schema.yaml`)
- WeasyPrint for A4 invoices and daily PDF reports
- Mailpit in Docker Compose for local email testing (`http://localhost:8025`)
- Django's built-in admin is intentionally disabled in all environments.

## Quick Start (Local)

```bash
cp .env.example .env
docker compose up -d postgres mailpit

python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

python manage.py migrate
python manage.py seed_business_units
python manage.py create_owner --email owner@example.com --full-name "Business Owner"
python manage.py runserver
```

## Quality Checks & OpenAPI Contract

```bash
ruff check .
mypy apps config
pytest
python scripts/export_openapi.py --check
```

To regenerate the OpenAPI schema after API changes:

```bash
python scripts/export_openapi.py
```
