#!/usr/bin/env bash
set -euo pipefail

# Idempotent Cloud SQL PostgreSQL 16 setup (Option A Pilot: db-f1-micro, Enterprise edition, PITR)
# Usage:
#   PROJECT_ID=studio-6084005125-75144 REGION=europe-west1 ./infra/gcp/02_database.sh

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID}"
REGION="${REGION:-europe-west1}"
SQL_INSTANCE="${SQL_INSTANCE:-kbiz-pg}"
SQL_TIER="${SQL_TIER:-db-f1-micro}"
SQL_STORAGE_GB="${SQL_STORAGE_GB:-10}"
DB_NAME="${DB_NAME:-kbiz}"
DB_USER="${DB_USER:-kbiz_app}"

echo "==> Ensuring Cloud SQL PostgreSQL 16 instance ($SQL_INSTANCE, $SQL_TIER, ENTERPRISE)..."
if ! gcloud sql instances describe "$SQL_INSTANCE" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud sql instances create "$SQL_INSTANCE" \
    --database-version=POSTGRES_16 \
    --edition=ENTERPRISE \
    --tier="$SQL_TIER" \
    --region="$REGION" \
    --storage-type=SSD \
    --storage-size="$SQL_STORAGE_GB" \
    --storage-auto-increase \
    --backup-start-time=01:00 \
    --enable-point-in-time-recovery \
    --retained-backups-count=7 \
    --retained-transaction-log-days=7 \
    --deletion-protection \
    --project="$PROJECT_ID"
fi

echo "==> Ensuring database ($DB_NAME)..."
if ! gcloud sql databases describe "$DB_NAME" --instance="$SQL_INSTANCE" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud sql databases create "$DB_NAME" --instance="$SQL_INSTANCE" --project="$PROJECT_ID"
fi

echo "==> Syncing application DB user ($DB_USER) from Secret Manager (kbiz-db-password)..."
DB_PASSWORD="$(gcloud secrets versions access latest --secret=kbiz-db-password --project="$PROJECT_ID")"
if gcloud sql users list --instance="$SQL_INSTANCE" --project="$PROJECT_ID" --format='value(name)' | grep -qx "$DB_USER"; then
  gcloud sql users set-password "$DB_USER" \
    --instance="$SQL_INSTANCE" \
    --password="$DB_PASSWORD" \
    --project="$PROJECT_ID" --quiet
else
  gcloud sql users create "$DB_USER" \
    --instance="$SQL_INSTANCE" \
    --password="$DB_PASSWORD" \
    --project="$PROJECT_ID" --quiet
fi
unset DB_PASSWORD

CONN_NAME="$(gcloud sql instances describe "$SQL_INSTANCE" --project="$PROJECT_ID" --format='value(connectionName)')"
echo "==> Cloud SQL ready: $CONN_NAME"
