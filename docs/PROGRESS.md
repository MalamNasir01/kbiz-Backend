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

## Phase 3 — Inventory, Purchases, Pricing & Stock Ledger (Completed)
- Built `apps/catalog`: `Category`, `Brand`, `Product`, `ProductVariant` (sealed sizes, integer-kobo prices & WAC, wholesale min qty, low-stock threshold/latch), role-safe serializers omitting costs for Cashiers/Farm Staff, audit logging on price updates, and CSV export + dry-run preview + atomic import commit.
- Built `apps/inventory`: row-locked `StockBalance` (on hand, reserved, available), immutable `StockMovement` (ORM + PostgreSQL trigger), `StockReservation` (deadlock-free deterministic locking, exact-once release, pack deduction), `LowStockAlert` (exact-once per drop latch + email to Owner & unit Managers), `OfflineStockConflict`, UOM conversions (`eggs <-> crates`), and stock reconciliation check.
- Built `apps/purchasing`: `Supplier`, `Purchase`, `PurchaseLine`, and atomic `POST /api/v1/purchases/{id}/receive/` updating stock and weighted average cost (WAC) in integer kobo.
- Updated `kbiz-admin`: synced OpenAPI client (`c8aefe548523`), added `AdminShell` with Business Unit Switcher, Catalog & CSV preview/import page, Inventory/Ledger/Alerts/Reconciliation page, and Purchasing page.
- Verified: 15/15 PostgreSQL tests (including concurrent last-item locking, wholesale boundaries, exact-once reservation release, low-stock latch, cashier cost hiding, CSV preview/import/export, WAC, and reconciliation), `ruff`, `mypy` (64 files), and `kbiz-admin` lint/typecheck/vitest/build.

## Phase 4 — Storefront, WhatsApp Checkout & Kanban Order Board (Completed)
- Built `apps/sales`: `DeliveryZone`, unified `Sale` / `SaleLine`, `Payment` (behind pluggable `BasePaymentProvider` / `ManualPaymentProvider`), `Refund` / `RefundLine`, multi-unit auto-split WhatsApp checkout (omitting delivery address from `wa.me` links), order state machine (`new -> confirmed -> packed -> out_for_delivery -> delivered | cancelled`), partial/full refunds with explicit per-line `return_to_stock`, and `expire_unconfirmed_orders` management command.
- Built complete SSR storefront in `kbiz-web`: Home, Shop (business unit, colour, size, search, sort), Product Detail (variant selector, wholesale threshold, stock badge, JSON-LD), Cart, Guest Checkout, Order Confirmation (WhatsApp click-to-chat), Order Tracking, About, Contact, Delivery, Returns, Privacy, and dynamic `/sitemap.xml`.
- Built accessible Kanban Order Board in `kbiz-admin`: 6 columns with drag-and-drop + keyboard "Move to..." select, delivery fee update, payment recording, and partial/full refund form with explicit return-to-stock checkbox.
- Verified: 18/18 PostgreSQL tests, `ruff`, `mypy` (75 files), zero-warning OpenAPI schema (`07a259b330a1`), plus full `api:check`, `eslint`, `tsc`, `vitest`, and production builds in both `kbiz-web` and `kbiz-admin`.

## Phase 5 — POS, Shifts, Receipts, A4 Invoices & Offline Sync (Completed)
- Built `apps/pos`: `PosDevice` (unique device prefix), `PosShift` (opening/expected/counted cash & difference), `PosHeldSale`, `GET /api/v1/pos/bootstrap/` (strictly zero cost/profit fields), cashier discount-cap enforcement, `POST /api/v1/pos/sales/` & `POST /api/v1/pos/sync/` with `client_uuid` idempotency (syncing 3x creates 1 sale and 1 deduction), and offline oversell preservation + `OfflineStockConflict` manager flagging while maintaining `on_hand == SUM(movements)`.
- Built thermal receipt reprint tracking (`POST /api/v1/orders/{id}/receipt/`, marking reprints `is_copy=True`) and WeasyPrint A4 PDF invoice generation (`GET /api/v1/orders/{id}/invoice.pdf`).
- Built installable offline-first POS PWA in `kbiz-admin` (`/pos`, code-split chunk + `public/sw.js` Service Worker + `idb` IndexedDB catalog/held/pending queues, barcode scanner support, 58mm/80mm thermal print view with COPY stamp, auto-sync on reconnect, zero cost/profit data on device).
- Verified: 21/21 PostgreSQL tests, `ruff`, `mypy` (83 files), zero-warning OpenAPI schema (`d64c7001e552`), and `kbiz-admin` `api:check`, `eslint`, `tsc`, `vitest`, and Vite build.

## Phase 6 — Poultry & Crop Farm Modules (Completed)
- Built `apps/poultry`: `FlockBatch`, `FlockDailyRecord`, `FlockBirdEvent`; daily feed usage deducts feed stock (`internal_use`), good eggs collected add to egg stock (`production`) valued at rolling 7-day feed + medication WAC, live bird count = `starting - deaths - sold - removed`, mortality % and batch cost/profit (hidden from Farm Staff).
- Built `apps/crops`: `Field`, `PlantingCycle`, `CropInputUsage` (deducts input stock via `internal_use`), `CropCycleCost` (labour/direct costs capitalized into cycle WIP, never double-counted as general expense), `CropHarvestRecord` (adds net saleable harvest via `production` movement absorbing unallocated WIP into harvest WAC), yield & cycle profit.
- Added Poultry & Crop Farm screens to `kbiz-admin` with Farm Staff/Manager/Owner navigation access.
- Verified: 23/23 PostgreSQL tests, `ruff`, `mypy` (97 files), zero-warning OpenAPI schema, and `kbiz-admin` `api:check`, `eslint`, `tsc`, `vitest`, and production build.

## Phase 7 — Expenses, Dashboard, Reports & Daily PDF (Completed)
- Built `apps/finance`: `ExpenseCategory`, `Expense` (with strict receipt image type & size validation), and single-source-of-truth P&L engine (`compute_period_metrics`) enforcing zero double counting of stock purchases/farm WIP, refund COGS retention on unreturned items, inventory shrinkage losses, and exact `Africa/Lagos` `[start, end)` window boundaries.
- Built `apps/reports`: `/api/v1/dashboard/` (with previous-period comparison & unit switcher), `/api/v1/reports/{sales|profit|expenses|stock|movements|poultry|crops}/` (JSON, CSV, WeasyPrint PDF), `DailyReport` archive (21:00 WAT cut-off, idempotent email delivery, failure logging, manual resend, late offline POS invalidation -> `updated_needs_regen` + regenerate), `EmailJob` outbox, and Cloud Run Job management commands (`send_daily_report`, `process_email_queue`).
- Upgraded `kbiz-admin` with Dashboard KPIs & Best Sellers, Operating Expenses screen, and Reports / Daily PDF archive screen.
- Verified: 26/26 PostgreSQL tests (including Dashboard/CSV/PDF exact match, 20:59:59 vs 21:00:00 WAT cut-off split, retry idempotency, late offline POS invalidation, simulated week stock reconciliation), `ruff`, `mypy` (115 files), and `kbiz-admin` checks & build.

## Phase 8 — Security Review, Full Test Run & Live E2E Verification (Completed)
- Security audit & hardening:
  - Added `IsPosAccess` (`Owner`, `Manager`, `Cashier`) so `Farm Staff` are strictly denied POS & receipt endpoints.
  - Enforced DB-backed lockout (`429`) on `POST /api/v1/auth/2fa/verify/` to prevent TOTP brute force.
  - Added dedicated `Customer` self-service endpoints (`/api/v1/storefront/my-profile/` with read-only `is_wholesale`, `/api/v1/storefront/my-orders/`).
  - Enforced unit-access checks on `perform_update` across catalog and finance viewsets; added Pillow format verification on receipt uploads; guarded UUID/date query params against 500 errors.
  - Verified `python manage.py check --deploy --fail-level WARNING` passes with 0 issues under production settings; verified Django built-in `/admin/` returns 404.
  - Fixed Express 5 catch-all route in `kbiz-web/server/index.mjs` (`app.use(createRequestHandler({ build }))`) caught by live SSR E2E testing.
- Completed remaining Admin UI screens (`StaffPage`, `SettingsPage` with no-code Business Unit creation, tax/WhatsApp/delivery zones & Owner TOTP 2FA setup, `AuditLogPage`, and Offline Stock Conflict resolution in `InventoryPage`).
- Verified full Section 13 test suite:
  - `kbiz-Backend`: 31/31 PostgreSQL tests (including full simulated week stock reconciliation across all modules, disallowed CORS origin rejection, RBAC boundaries, 2FA lockout, and WeasyPrint PDF generation), `ruff`, `mypy` (116 files), schema `b496aad5e2ed`.
  - `kbiz-web`: Playwright E2E passing against live SSR server + Django + PostgreSQL (SSR home/shop, Product JSON-LD, wholesale display, guest checkout, `wa.me` link omitting delivery address, order tracking, CORS rejection).
  - `kbiz-admin`: Playwright E2E passing against live Django + PostgreSQL (owner login, dashboard, Kanban board, dynamic business unit creation, zero-cost POS IndexedDB assertion, offline POS sale + reconnect auto-sync).

## Phase 9 — GCP Pilot Deployment (`propabridge-prod` / `studio-6084005125-75144`) (Completed)
- Provisioned isolated `kbiz-*` resources in `europe-west1` (low-cost pilot Option A):
  - Artifact Registry `kbiz-docker` (with 5-image cleanup policy)
  - Cloud SQL PostgreSQL 16 `kbiz-pg` (`--edition=ENTERPRISE`, `db-f1-micro`, 10 GB SSD, daily backups at `02:00 WAT`, 7-day PITR, deletion protection)
  - Cloud Storage `kbiz-public-media-480235407496` & `kbiz-private-docs-480235407496`
  - Secret Manager (`kbiz-django-secret-key`, `kbiz-db-password`, `kbiz-email-host-password`)
  - 6 least-privilege Service Accounts (zero downloaded keys) + Workload Identity Federation (`kbiz-github-pool` / `kbiz-github-oidc`) restricted strictly to `MalamNasir01/kbiz-Backend`, `MalamNasir01/kbiz-web`, `MalamNasir01/kbiz-admin` + GitHub Actions `deploy.yml` workflows & repo variables
  - Executed `kbiz-migrate` and `kbiz-seed-units` Cloud Run Jobs before serving traffic
  - Deployed scale-to-zero Cloud Run services (`kbiz-api`, `kbiz-web`, `kbiz-admin` with built-in `/api` reverse proxying)
  - Configured 3 Cloud Run Jobs + Cloud Scheduler triggers (`Africa/Lagos`): `kbiz-daily-report` (21:00 WAT), `kbiz-expire-reservations` (every 30m), `kbiz-email-queue` (every 5m)
  - Configured Cloud Monitoring HTTPS uptime checks for all 3 services and verified live smoke tests (`04_smoke_test.sh`).

## Phase 10 — Handover Documentation (Completed)
- Authored `docs/ARCHITECTURE.md`, `docs/DEPLOYMENT.md` (with rollback, Cloud SQL PITR/backup restore, custom domain, SMTP switchover, and `[PLACEHOLDER]` content checklist), `docs/USER_GUIDE.md` (plain-language Owner & Cashier guide), and complete developer `README.md` files across all three repositories.
