#!/usr/bin/env bash
set -euo pipefail

# Build images, run migrations BEFORE shifting traffic, deploy all 3 Cloud Run services,
# configure 3 scheduled Cloud Run Jobs (Africa/Lagos), and set up uptime checks.
#
# Usage:
#   PROJECT_ID=studio-6084005125-75144 REGION=europe-west1 ./infra/gcp/03_deploy_all.sh

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID}"
REGION="${REGION:-europe-west1}"
SQL_INSTANCE="${SQL_INSTANCE:-kbiz-pg}"
AR_REPO="${AR_REPO:-kbiz-docker}"
TAG="${TAG:-$(date +%Y%m%d%H%M%S)}"
ROOT_DIR="${ROOT_DIR:-$(cd "$(dirname "$0")/../../.." && pwd)}"

PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
SQL_CONN="$(gcloud sql instances describe "$SQL_INSTANCE" --project="$PROJECT_ID" --format='value(connectionName)')"
PUBLIC_BUCKET="kbiz-public-media-${PROJECT_NUMBER}"
PRIVATE_BUCKET="kbiz-private-docs-${PROJECT_NUMBER}"

API_SA="kbiz-api-sa@${PROJECT_ID}.iam.gserviceaccount.com"
JOBS_SA="kbiz-jobs-sa@${PROJECT_ID}.iam.gserviceaccount.com"
WEB_SA="kbiz-web-sa@${PROJECT_ID}.iam.gserviceaccount.com"
ADMIN_SA="kbiz-admin-sa@${PROJECT_ID}.iam.gserviceaccount.com"
SCHED_SA="kbiz-scheduler-sa@${PROJECT_ID}.iam.gserviceaccount.com"

API_IMG="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/kbiz-api:${TAG}"
WEB_IMG="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/kbiz-web:${TAG}"
ADMIN_IMG="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/kbiz-admin:${TAG}"

if [[ "${SKIP_BUILD:-false}" != "true" ]]; then
  echo "==> Building container images via Cloud Build..."
  gcloud builds submit "${ROOT_DIR}/kbiz-Backend" \
    --config="${ROOT_DIR}/kbiz-Backend/infra/gcp/cloudbuild-api.yaml" \
    --substitutions="_IMAGE=${API_IMG}" \
    --project="$PROJECT_ID"

  gcloud builds submit "${ROOT_DIR}/kbiz-web" \
    --tag="$WEB_IMG" \
    --project="$PROJECT_ID"

  gcloud builds submit "${ROOT_DIR}/kbiz-admin" \
    --tag="$ADMIN_IMG" \
    --project="$PROJECT_ID"
else
  echo "==> Reusing pre-built container images for tag ${TAG}..."
fi

# Deterministic Cloud Run URLs (pre-domain)
API_HOST="kbiz-api-${PROJECT_NUMBER}.${REGION}.run.app"
WEB_HOST="kbiz-web-${PROJECT_NUMBER}.${REGION}.run.app"
ADMIN_HOST="kbiz-admin-${PROJECT_NUMBER}.${REGION}.run.app"

ALLOWED_HOSTS="${API_HOST}"
CORS_ORIGINS="https://${WEB_HOST},https://${ADMIN_HOST}"
CSRF_ORIGINS="https://${WEB_HOST},https://${ADMIN_HOST}"
if [[ -n "${CUSTOM_DOMAIN:-}" ]]; then
  ALLOWED_HOSTS="${ALLOWED_HOSTS},api.${CUSTOM_DOMAIN}"
  CORS_ORIGINS="${CORS_ORIGINS},https://www.${CUSTOM_DOMAIN},https://admin.${CUSTOM_DOMAIN}"
  CSRF_ORIGINS="${CSRF_ORIGINS},https://www.${CUSTOM_DOMAIN},https://admin.${CUSTOM_DOMAIN}"
fi

EMAIL_BACKEND="${EMAIL_BACKEND:-django.core.mail.backends.console.EmailBackend}"
EMAIL_HOST="${EMAIL_HOST:-localhost}"
EMAIL_PORT="${EMAIL_PORT:-587}"
EMAIL_HOST_USER="${EMAIL_HOST_USER:-}"
EMAIL_USE_TLS="${EMAIL_USE_TLS:-true}"
DEFAULT_FROM_EMAIL="${DEFAULT_FROM_EMAIL:-Kwargana Biz Enterprise <no-reply@kwarganabiz.com>}"

BACKEND_ENV="DJANGO_SETTINGS_MODULE=config.settings.production"
BACKEND_ENV="${BACKEND_ENV}|POSTGRES_DB=kbiz"
BACKEND_ENV="${BACKEND_ENV}|POSTGRES_USER=kbiz_app"
BACKEND_ENV="${BACKEND_ENV}|POSTGRES_HOST=/cloudsql/${SQL_CONN}"
BACKEND_ENV="${BACKEND_ENV}|DJANGO_ALLOWED_HOSTS=${ALLOWED_HOSTS}"
BACKEND_ENV="${BACKEND_ENV}|CORS_ALLOWED_ORIGINS=${CORS_ORIGINS}"
BACKEND_ENV="${BACKEND_ENV}|CSRF_TRUSTED_ORIGINS=${CSRF_ORIGINS}"
BACKEND_ENV="${BACKEND_ENV}|REQUIRE_OWNER_2FA=true"
BACKEND_ENV="${BACKEND_ENV}|USE_GCS_STORAGE=true"
BACKEND_ENV="${BACKEND_ENV}|GCS_PUBLIC_BUCKET=${PUBLIC_BUCKET}"
BACKEND_ENV="${BACKEND_ENV}|GCS_PRIVATE_BUCKET=${PRIVATE_BUCKET}"
BACKEND_ENV="${BACKEND_ENV}|EMAIL_BACKEND=${EMAIL_BACKEND}"
BACKEND_ENV="${BACKEND_ENV}|EMAIL_HOST=${EMAIL_HOST}"
BACKEND_ENV="${BACKEND_ENV}|EMAIL_PORT=${EMAIL_PORT}"
BACKEND_ENV="${BACKEND_ENV}|EMAIL_HOST_USER=${EMAIL_HOST_USER}"
BACKEND_ENV="${BACKEND_ENV}|EMAIL_USE_TLS=${EMAIL_USE_TLS}"
BACKEND_ENV="${BACKEND_ENV}|DEFAULT_FROM_EMAIL=${DEFAULT_FROM_EMAIL}"

BACKEND_SECRETS="DJANGO_SECRET_KEY=kbiz-django-secret-key:latest,POSTGRES_PASSWORD=kbiz-db-password:latest,EMAIL_HOST_PASSWORD=kbiz-email-host-password:latest"

echo "==> Step 1: Updating and running migration Cloud Run Job (BEFORE traffic moves)..."
gcloud run jobs deploy kbiz-migrate \
  --image="$API_IMG" \
  --region="$REGION" \
  --service-account="$JOBS_SA" \
  --set-cloudsql-instances="$SQL_CONN" \
  --set-env-vars="^|^${BACKEND_ENV}" \
  --set-secrets="$BACKEND_SECRETS" \
  --command="python" \
  --args="manage.py,migrate,--noinput" \
  --max-retries=1 \
  --task-timeout=600s \
  --project="$PROJECT_ID"

gcloud run jobs execute kbiz-migrate --region="$REGION" --wait --project="$PROJECT_ID"

echo "==> Step 2: Seeding initial business units (idempotent)..."
gcloud run jobs deploy kbiz-seed-units \
  --image="$API_IMG" \
  --region="$REGION" \
  --service-account="$JOBS_SA" \
  --set-cloudsql-instances="$SQL_CONN" \
  --set-env-vars="^|^${BACKEND_ENV}" \
  --set-secrets="$BACKEND_SECRETS" \
  --command="python" \
  --args="manage.py,seed_business_units" \
  --max-retries=1 \
  --task-timeout=300s \
  --project="$PROJECT_ID"

gcloud run jobs execute kbiz-seed-units --region="$REGION" --wait --project="$PROJECT_ID"

echo "==> Step 3: Deploying kbiz-api Cloud Run service (scale-to-zero pilot)..."
gcloud run deploy kbiz-api \
  --image="$API_IMG" \
  --region="$REGION" \
  --platform=managed \
  --allow-unauthenticated \
  --service-account="$API_SA" \
  --add-cloudsql-instances="$SQL_CONN" \
  --set-env-vars="^|^${BACKEND_ENV}" \
  --set-secrets="$BACKEND_SECRETS" \
  --memory=512Mi \
  --cpu=1 \
  --min-instances=0 \
  --max-instances=2 \
  --concurrency=40 \
  --project="$PROJECT_ID"

API_URL="$(gcloud run services describe kbiz-api --region="$REGION" --project="$PROJECT_ID" --format='value(status.url)')"
echo "    kbiz-api live at: $API_URL"

echo "==> Step 4: Deploying kbiz-web SSR storefront (proxying /api to kbiz-api)..."
gcloud run deploy kbiz-web \
  --image="$WEB_IMG" \
  --region="$REGION" \
  --platform=managed \
  --allow-unauthenticated \
  --service-account="$WEB_SA" \
  --set-env-vars="API_INTERNAL_URL=${API_URL}" \
  --memory=512Mi \
  --cpu=1 \
  --min-instances=0 \
  --max-instances=2 \
  --concurrency=80 \
  --project="$PROJECT_ID"

WEB_URL="$(gcloud run services describe kbiz-web --region="$REGION" --project="$PROJECT_ID" --format='value(status.url)')"
echo "    kbiz-web live at: $WEB_URL"

echo "==> Step 5: Deploying kbiz-admin + POS PWA (proxying /api to kbiz-api)..."
gcloud run deploy kbiz-admin \
  --image="$ADMIN_IMG" \
  --region="$REGION" \
  --platform=managed \
  --allow-unauthenticated \
  --service-account="$ADMIN_SA" \
  --set-env-vars="API_INTERNAL_URL=${API_URL}" \
  --memory=256Mi \
  --cpu=1 \
  --min-instances=0 \
  --max-instances=2 \
  --concurrency=80 \
  --project="$PROJECT_ID"

ADMIN_URL="$(gcloud run services describe kbiz-admin --region="$REGION" --project="$PROJECT_ID" --format='value(status.url)')"
echo "    kbiz-admin live at: $ADMIN_URL"

# Ensure both deterministic and Cloud Run hash URLs are explicitly allowlisted for CORS/CSRF
API_URL_HOST="${API_URL#https://}"
ALL_ALLOWED_HOSTS="${ALLOWED_HOSTS},${API_URL_HOST}"
ALL_ORIGINS="${CORS_ORIGINS},${WEB_URL},${ADMIN_URL}"
gcloud run services update kbiz-api \
  --region="$REGION" \
  --update-env-vars="^|^DJANGO_ALLOWED_HOSTS=${ALL_ALLOWED_HOSTS}|CORS_ALLOWED_ORIGINS=${ALL_ORIGINS}|CSRF_TRUSTED_ORIGINS=${ALL_ORIGINS}" \
  --project="$PROJECT_ID" >/dev/null

echo "==> Step 6: Configuring scheduled Cloud Run Jobs + Cloud Scheduler (Africa/Lagos)..."
upsert_job_and_schedule() {
  local job_name="$1"
  local mgmt_cmd="$2"
  local sched_name="$3"
  local cron_expr="$4"

  gcloud run jobs deploy "$job_name" \
    --image="$API_IMG" \
    --region="$REGION" \
    --service-account="$JOBS_SA" \
    --set-cloudsql-instances="$SQL_CONN" \
    --set-env-vars="^|^${BACKEND_ENV}" \
    --set-secrets="$BACKEND_SECRETS" \
    --command="python" \
    --args="manage.py,${mgmt_cmd}" \
    --max-retries=2 \
    --task-timeout=600s \
    --project="$PROJECT_ID"

  local job_uri="https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT_ID}/jobs/${job_name}:run"
  if gcloud scheduler jobs describe "$sched_name" --location="$REGION" --project="$PROJECT_ID" >/dev/null 2>&1; then
    gcloud scheduler jobs update http "$sched_name" \
      --location="$REGION" \
      --schedule="$cron_expr" \
      --time-zone="Africa/Lagos" \
      --uri="$job_uri" \
      --http-method=POST \
      --oauth-service-account-email="$SCHED_SA" \
      --project="$PROJECT_ID"
  else
    gcloud scheduler jobs create http "$sched_name" \
      --location="$REGION" \
      --schedule="$cron_expr" \
      --time-zone="Africa/Lagos" \
      --uri="$job_uri" \
      --http-method=POST \
      --oauth-service-account-email="$SCHED_SA" \
      --project="$PROJECT_ID"
  fi
}

upsert_job_and_schedule "kbiz-daily-report" "send_daily_report" "kbiz-sched-daily-report" "0 21 * * *"
upsert_job_and_schedule "kbiz-expire-reservations" "expire_unconfirmed_orders" "kbiz-sched-expire-reservations" "*/30 * * * *"
upsert_job_and_schedule "kbiz-email-queue" "process_email_queue" "kbiz-sched-email-queue" "*/5 * * * *"

echo ""
echo "============================================================"
echo " Kwargana Biz Enterprise Deployment Complete!"
echo "   Backend API : $API_URL"
echo "   Storefront  : $WEB_URL"
echo "   Admin + POS : $ADMIN_URL  (POS: ${ADMIN_URL}/pos)"
echo "============================================================"
