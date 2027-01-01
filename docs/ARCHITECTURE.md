# Kwargana Biz Enterprise — Architecture Notes

## 1. Three-Repository System Boundary

Kwargana Biz Enterprise is deliberately split into three independent repositories that build, test, and deploy on their own:

| Repository | Role | Runtime |
|---|---|---|
| `kbiz-Backend` | Single source of truth: PostgreSQL database, business rules, stock ledger, pricing, RBAC, PDFs, OpenAPI contract, GCP scripts & docs | Python 3.13, Django 5.2 LTS, DRF, Gunicorn, WeasyPrint |
| `kbiz-web` | Public mobile-first SSR storefront (SEO, JSON-LD, sitemap, guest WhatsApp checkout) | React 19, TypeScript, React Router v7 Framework Mode (SSR), CSS Modules |
| `kbiz-admin` | Owner/staff management portal + code-split installable offline-first POS PWA (`/pos`) | React 19, TypeScript, Vite, CSS Modules, Nginx |

Neither frontend connects to PostgreSQL or enforces final price, stock, or permission rules. Both frontends generate their typed API clients strictly from `kbiz-Backend/openapi/schema.yaml` via `openapi-typescript` + `openapi-fetch`. CI fails in the backend if the committed schema is stale and fails in either frontend if its generated client drifts from its locked schema hash.

## 2. Core Data Integrity Guarantees

1. **Integer Kobo Money**: Every monetary amount is stored as `BigIntegerField` in integer Nigerian kobo (`1 NGN = 100 kobo`). Floating-point arithmetic is never used for currency.
2. **Immutable Stock Ledger**: `inventory_stockmovement` rows are protected by both Django ORM guards and a PostgreSQL `BEFORE UPDATE OR DELETE` trigger. Every change (purchase, sale, return, adjustment, damage, internal use, production) locks the `StockBalance` row with `SELECT FOR UPDATE` in deterministic UUID order (preventing deadlocks and double-selling the last item). Current `on_hand_qty` always equals `SUM(qty_delta)` — verified by `POST /api/v1/inventory/reconcile/`.
3. **Immutable Audit Log**: `audit_auditlog` is similarly protected by a PostgreSQL trigger, recording price edits, stock adjustments, refunds, role/unit assignments, offline conflict resolutions, and settings changes.
4. **Disabled Built-in Django Admin**: `django.contrib.admin` is omitted from `INSTALLED_APPS` and URL routing (`/admin/` returns `404`) so nobody can bypass the stock ledger or audit rules.

## 3. Costing & Anti-Double-Counting Model

- **Revenue**: Paid sales minus refunds (excluding collected tax when tax is enabled), dated when the payment or refund was recorded (`Africa/Lagos`).
- **Weighted Average Cost (WAC)**: Supplier purchases update `ProductVariant.buying_cost_kobo` using weighted average cost at receive time. Each `SaleLine` snapshots product name, variant label, SKU, unit price, tax, and `unit_cost_kobo` at sale time.
- **Gross Profit**: `Revenue - COGS`. For refunded items NOT returned to stock, COGS is retained so Gross Profit reflects lost inventory value.
- **Net Profit**: `Gross Profit - Operating Expenses - Inventory Shrinkage Losses`.
- **Zero Double Counting**:
  - Purchasing resale stock or farm inputs increases inventory asset value (never recorded as an operating expense).
  - Poultry feed deducted via `FlockDailyRecord` feeds into a rolling 7-day feed + medication unit cost for collected good eggs.
  - Crop inputs (`internal_use`) and direct cycle costs (`CropCycleCost`: labour, land prep, irrigation) capitalize into cycle WIP and absorb into the harvested produce's unit cost (`production` movement) upon harvest.

## 4. Offline-First POS PWA Architecture

- Code-split into a dedicated `pos` bundle (`~27 kB` gzip) with Service Worker (`/sw.js`) and IndexedDB (`idb`) storage.
- `GET /api/v1/pos/bootstrap/` physically omits `buying_cost_kobo` and profit fields so zero cost or profit data is ever written to a cashier's device.
- Offline sales generate a client UUID (`client_uuid`) and device-prefixed receipt number (`<UNIT>-<DEVICE>-<SEQ>`).
- On reconnect, `POST /api/v1/pos/sync/` treats `client_uuid` as an idempotency key (retrying 3× creates exactly 1 sale and 1 stock deduction). If an offline sale exceeds server stock, the sale is kept, `on_hand_qty` may go temporarily negative strictly for that synced oversell (preserving `on_hand == SUM(movements)`), and an `OfflineStockConflict` record alerts managers.

## 5. Authentication, Cookies & Pre-Domain Proxying

- Session auth uses HTTP-only `kbiz_sessionid` cookies (`SameSite=Lax`, `Secure` in production) + `kbiz_csrftoken` (`X-CSRFToken`), Argon2id password hashing, DB-backed brute-force lockout (`429`) on both password and TOTP 2FA verification, and mandatory Owner TOTP 2FA in production.
- **Pre-domain Cloud Run pilot**: `kbiz-web` (Express) and `kbiz-admin` (Nginx) proxy `/api/*` directly to `kbiz-api`, keeping session and CSRF cookies first-party without needing a paid load balancer.
- **Custom domain production**: Map `www.<domain>`, `admin.<domain>`, and `api.<domain>` and set `SESSION_COOKIE_DOMAIN=.yourdomain.com` and `CSRF_COOKIE_DOMAIN=.yourdomain.com`.
