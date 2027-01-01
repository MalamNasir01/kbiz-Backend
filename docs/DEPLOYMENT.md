# Kwargana Biz Enterprise — Deployment, Rollback & Recovery Guide

## 1. GCP Architecture (`propabridge-prod` / `studio-6084005125-75144`, `europe-west1`)

All Kwargana resources use the `kbiz-` prefix so they remain completely isolated from other workloads in the project:

- **Cloud Run Services** (scale-to-zero `min-instances=0`, `max-instances=2`): `kbiz-api`, `kbiz-web`, `kbiz-admin`
- **Cloud SQL PostgreSQL 16**: `kbiz-pg` (`--edition=ENTERPRISE`, `db-f1-micro` pilot tier, 10 GB SSD, daily automated backups at `02:00 WAT`, 7-day Point-in-Time Recovery, deletion protection enabled)
- **Artifact Registry**: `europe-west1-docker.pkg.dev/studio-6084005125-75144/kbiz-docker` (cleanup policy keeps latest 5 images)
- **Cloud Storage**: `kbiz-public-media-480235407496` (public product images), `kbiz-private-docs-480235407496` (private receipts & PDFs)
- **Secret Manager**: `kbiz-django-secret-key`, `kbiz-db-password`, `kbiz-email-host-password`
- **Cloud Run Jobs & Cloud Scheduler (`Africa/Lagos`)**:
  - `kbiz-migrate` — executed automatically BEFORE traffic moves to a new `kbiz-api` revision
  - `kbiz-daily-report` (`0 21 * * *`) — generates & emails the 21:00 WAT Daily PDF Report
  - `kbiz-expire-reservations` (`*/30 * * * *`) — releases expired unconfirmed order reservations
  - `kbiz-email-queue` (`*/5 * * * *`) — delivers queued low-stock & transactional emails
- **Keyless GitHub Actions CI/CD**: Workload Identity Federation (`kbiz-github-pool` / `kbiz-github-oidc`) restricted strictly to `MalamNasir01/kbiz-Backend`, `MalamNasir01/kbiz-web`, and `MalamNasir01/kbiz-admin`.

## 2. First-Time Owner Creation (One-Time CLI Command — No Default Passwords)

Never ship default passwords. Create the first Owner account in production using a one-time Cloud Run Job override:

```bash
gcloud run jobs deploy kbiz-create-owner \
  --image="europe-west1-docker.pkg.dev/studio-6084005125-75144/kbiz-docker/kbiz-api:pilot-1" \
  --region=europe-west1 \
  --service-account=kbiz-jobs-sa@studio-6084005125-75144.iam.gserviceaccount.com \
  --set-cloudsql-instances=studio-6084005125-75144:europe-west1:kbiz-pg \
  --set-env-vars="^|^DJANGO_SETTINGS_MODULE=config.settings.production|POSTGRES_DB=kbiz|POSTGRES_USER=kbiz_app|POSTGRES_HOST=/cloudsql/studio-6084005125-75144:europe-west1:kbiz-pg|DJANGO_ALLOWED_HOSTS=kbiz-api-480235407496.europe-west1.run.app|CORS_ALLOWED_ORIGINS=https://kbiz-admin-480235407496.europe-west1.run.app" \
  --set-secrets="DJANGO_SECRET_KEY=kbiz-django-secret-key:latest,POSTGRES_PASSWORD=kbiz-db-password:latest,EMAIL_HOST_PASSWORD=kbiz-email-host-password:latest" \
  --command="python" \
  --args="manage.py,create_owner,--email,owner@kwarganabiz.com,--full-name,Kwargana Owner" \
  --project=studio-6084005125-75144
```

Pass the initial password via `OWNER_INITIAL_PASSWORD` only for that single run (or via Cloud SQL Proxy locally: `python manage.py create_owner`), then immediately delete the temporary job:
```bash
gcloud run jobs delete kbiz-create-owner --region=europe-west1 --project=studio-6084005125-75144
```

## 3. Repeatable Manual Deployment

```bash
PROJECT_ID=studio-6084005125-75144 REGION=europe-west1 ./infra/gcp/01_bootstrap.sh
PROJECT_ID=studio-6084005125-75144 REGION=europe-west1 ./infra/gcp/02_database.sh
PROJECT_ID=studio-6084005125-75144 REGION=europe-west1 ./infra/gcp/03_deploy_all.sh
API_URL=<url> WEB_URL=<url> ADMIN_URL=<url> ./infra/gcp/04_smoke_test.sh
```

## 4. Configuring Real Production SMTP Email (When Ready Beyond Pilot)

1. Store your SMTP password locally (never paste in chat):
   ```bash
   printf '%s' 'YOUR_SMTP_PASSWORD' | gcloud secrets versions add kbiz-email-host-password --data-file=- --project=studio-6084005125-75144
   ```
2. Update `kbiz-api` and the 3 scheduled jobs with your SMTP settings:
   ```bash
   gcloud run services update kbiz-api --region=europe-west1 --project=studio-6084005125-75144 \
     --update-env-vars="EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend,EMAIL_HOST=smtp.yourprovider.com,EMAIL_PORT=587,EMAIL_HOST_USER=youruser,EMAIL_USE_TLS=true,DEFAULT_FROM_EMAIL=Kwargana Biz Enterprise <no-reply@yourdomain.com>"
   ```

## 5. Attaching a Custom Domain (`www`, `admin`, `api`)

1. Verify domain ownership in Google Cloud Search Console / Cloud Run Domain Mappings.
2. Map `api.<domain>` → `kbiz-api`, `www.<domain>` → `kbiz-web`, `admin.<domain>` → `kbiz-admin`:
   ```bash
   gcloud beta run domain-mappings create --service=kbiz-api --domain=api.YOURDOMAIN.com --region=europe-west1 --project=studio-6084005125-75144
   gcloud beta run domain-mappings create --service=kbiz-web --domain=www.YOURDOMAIN.com --region=europe-west1 --project=studio-6084005125-75144
   gcloud beta run domain-mappings create --service=kbiz-admin --domain=admin.YOURDOMAIN.com --region=europe-west1 --project=studio-6084005125-75144
   ```
3. Add the DNS records shown by `gcloud beta run domain-mappings describe`.
4. Update `kbiz-api` env vars with `DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, `CSRF_TRUSTED_ORIGINS`, `SESSION_COOKIE_DOMAIN=.YOURDOMAIN.com`, and `CSRF_COOKIE_DOMAIN=.YOURDOMAIN.com`.

## 6. Rollback Procedure (Zero-Downtime Revision Shift)

Always keep API changes backward-compatible and deploy backend first, frontends second.

```bash
# List recent revisions of any service (kbiz-api, kbiz-web, or kbiz-admin)
gcloud run revisions list --service=kbiz-api --region=europe-west1 --project=studio-6084005125-75144

# Immediately route 100% traffic back to the last known good revision
gcloud run services update-traffic kbiz-api \
  --to-revisions="<PREVIOUS_GOOD_REVISION>=100" \
  --region=europe-west1 \
  --project=studio-6084005125-75144
```

## 7. Database Backup & Point-in-Time Recovery (PITR)

Automated daily backups run at `01:00 UTC` (`02:00 WAT`) with 7-day PITR transaction logs.

### Option A: Point-in-Time Clone (Safe — Zero Impact on Live Instance)
```bash
gcloud sql instances clone kbiz-pg kbiz-pg-restore-$(date +%Y%m%d) \
  --point-in-time="2026-12-31T14:30:00.000Z" \
  --project=studio-6084005125-75144
```
Inspect the cloned database, verify stock reconciliation (`reconcile_stock`), and switch `kbiz-api` to the clone only after verification.

### Option B: Restore an Automated Backup In-Place (Destructive — Take a Manual Backup First!)
```bash
gcloud sql backups list --instance=kbiz-pg --project=studio-6084005125-75144
gcloud sql backups create --instance=kbiz-pg --description="Pre-restore safety snapshot" --project=studio-6084005125-75144
gcloud sql backups restore <BACKUP_ID> --restore-instance=kbiz-pg --project=studio-6084005125-75144
```

## 8. Upgrading from Pilot Tier to Dedicated Production Tier

```bash
gcloud sql instances patch kbiz-pg --tier=db-custom-1-3840 --project=studio-6084005125-75144
gcloud run services update kbiz-api --min-instances=1 --region=europe-west1 --project=studio-6084005125-75144
```

## 9. Missing Content Checklist (`[PLACEHOLDER]` Items to Fill in Admin Settings)

Per Section 6, no fake business details were invented. Configure these in **Admin → Settings & 2FA** and in `kbiz-web` static pages before public launch:
- `[PLACEHOLDER]` Official shop WhatsApp order phone number (`+234...`)
- `[PLACEHOLDER]` Public customer support phone number & email
- `[PLACEHOLDER]` Shop physical street address & opening hours
- `[PLACEHOLDER]` Delivery zones, fees, and estimated delivery windows
- `[PLACEHOLDER]` Daily PDF report recipient email addresses
- `[PLACEHOLDER]` Tax toggle & VAT rate (confirm with your accountant; off by default)
- `[PLACEHOLDER]` Real product photos, brand story ("About"), and returns/privacy policy wording
