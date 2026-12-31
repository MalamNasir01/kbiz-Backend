# Kwargana Biz Enterprise — Build Progress & Decisions

## Phase 1 — Architecture & Engineering Plan (Approved)
- Confirmed stack: Python 3.13, Django 5.2 LTS, DRF 3.16+, PostgreSQL 16, WeasyPrint (with Noto/DejaVu fonts for `₦`), `drf-spectacular`, `openapi-typescript` + `openapi-fetch`.
- Confirmed frontends: `kbiz-web` (React 19 + React Router v7 Framework Mode SSR + CSS Modules), `kbiz-admin` (React 19 + Vite + CSS Modules + code-split `/pos` offline PWA).
- Key approved rules:
  - Multi-unit website carts auto-split into one order per business unit under a shared `checkout_group_id`.
  - Tax is off by default; when enabled, catalog prices are tax-exclusive and Revenue excludes tax.
  - Partial refunds use `partially_refunded`; unreturned refunded items keep COGS so Gross Profit reflects lost goods.
  - Offline POS oversells keep the sale, allow temporary negative `on_hand_qty` strictly for synced offline oversells (preserving `on_hand == SUM(movements)`), and raise a manager-actionable conflict.
  - Inventory & farm losses deduct in Net Profit on an explicit line.
  - Laying-flock eggs valued using rolling 7-day feed + medication cost per good egg.
  - Owner TOTP 2FA mandatory in production (optional locally), with one-time hashed recovery codes.
  - GCP deployment via repeatable idempotent `gcloud` CLI scripts after explicit Phase 9 approval.

## Phase 2 — Foundation, Auth, RBAC, Business Units & CI (Completed)
- Bootstrapped `main` and branched `phase-2/foundation` across `kbiz-Backend`, `kbiz-web`, and `kbiz-admin`.
- Built Django 5.2 LTS backend without `django.contrib.admin`.
- Implemented custom `User` with Argon2id hashing, DB-backed login rate limiting, TOTP 2FA + single-use hashed recovery codes, email password reset, `create_owner` one-time CLI, and RBAC + business unit scoping.
- Implemented `BusinessUnit` (seeded with Paint Shop, Poultry, Crop Farm), `UnitOfMeasure` (including 1 crate = 30 eggs conversion), singleton `SystemSetting`, and immutable `AuditLog` (enforced at both ORM and PostgreSQL trigger level).
- Generated OpenAPI schema (`openapi/schema.yaml`, sha256 `7aa073d647ea`) and typed TypeScript API clients in `kbiz-web` and `kbiz-admin` with CI drift checks.
- Verified:
  - `kbiz-Backend`: `ruff check`, `mypy` (43 files), `export_openapi.py --check`, `pytest` (8/8 passing on PostgreSQL).
  - `kbiz-web`: `api:check`, `eslint`, `tsc --noEmit`, `vitest`, `react-router build` (SSR).
  - `kbiz-admin`: `api:check`, `eslint`, `tsc --noEmit`, `vitest`, `vite build` (`/pos` code-split into separate chunk).
