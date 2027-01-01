#!/usr/bin/env bash
set -euo pipefail

# Idempotent GCP bootstrap for Kwargana Biz Enterprise (pilot / production)
# Usage:
#   PROJECT_ID=studio-6084005125-75144 REGION=europe-west1 ./infra/gcp/01_bootstrap.sh

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID}"
REGION="${REGION:-europe-west1}"
GITHUB_OWNER="${GITHUB_OWNER:-MalamNasir01}"

PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
PUBLIC_BUCKET="kbiz-public-media-${PROJECT_NUMBER}"
PRIVATE_BUCKET="kbiz-private-docs-${PROJECT_NUMBER}"
AR_REPO="kbiz-docker"

echo "==> Enabling required GCP APIs on $PROJECT_ID ($PROJECT_NUMBER)..."
gcloud services enable \
  run.googleapis.com \
  sqladmin.googleapis.com \
  artifactregistry.googleapis.com \
  storage.googleapis.com \
  secretmanager.googleapis.com \
  cloudscheduler.googleapis.com \
  cloudbuild.googleapis.com \
  iam.googleapis.com \
  iamcredentials.googleapis.com \
  monitoring.googleapis.com \
  logging.googleapis.com \
  --project="$PROJECT_ID"

echo "==> Ensuring Artifact Registry repository ($AR_REPO in $REGION)..."
if ! gcloud artifacts repositories describe "$AR_REPO" --location="$REGION" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud artifacts repositories create "$AR_REPO" \
    --repository-format=docker \
    --location="$REGION" \
    --description="Kwargana Biz Enterprise container images" \
    --project="$PROJECT_ID"
fi

# Cleanup policy to keep Artifact Registry storage minimal (keep latest 5 images per package)
cat >/tmp/kbiz-ar-cleanup.json <<'EOF'
[
  {
    "name": "keep-recent-versions",
    "action": { "type": "Keep" },
    "mostRecentVersions": { "keepCount": 5 }
  },
  {
    "name": "delete-old-untagged",
    "action": { "type": "Delete" },
    "condition": { "tagState": "UNTAGGED", "olderThan": "604800s" }
  }
]
EOF
gcloud artifacts repositories set-cleanup-policies "$AR_REPO" \
  --location="$REGION" \
  --policy=/tmp/kbiz-ar-cleanup.json \
  --project="$PROJECT_ID" >/dev/null
rm -f /tmp/kbiz-ar-cleanup.json

echo "==> Ensuring Cloud Storage buckets ($PUBLIC_BUCKET, $PRIVATE_BUCKET)..."
if ! gcloud storage buckets describe "gs://${PUBLIC_BUCKET}" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://${PUBLIC_BUCKET}" \
    --location="$REGION" \
    --uniform-bucket-level-access \
    --project="$PROJECT_ID"
fi
gcloud storage buckets add-iam-policy-binding "gs://${PUBLIC_BUCKET}" \
  --member="allUsers" \
  --role="roles/storage.objectViewer" \
  --project="$PROJECT_ID" >/dev/null

# Lets the POS keep product photos on the device for when there is no internet
cat > /tmp/kbiz-media-cors.json <<'EOF'
[{"origin": ["*"], "method": ["GET"], "responseHeader": ["Content-Type"], "maxAgeSeconds": 86400}]
EOF
gcloud storage buckets update "gs://${PUBLIC_BUCKET}" \
  --cors-file=/tmp/kbiz-media-cors.json \
  --project="$PROJECT_ID" --quiet
rm -f /tmp/kbiz-media-cors.json

if ! gcloud storage buckets describe "gs://${PRIVATE_BUCKET}" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://${PRIVATE_BUCKET}" \
    --location="$REGION" \
    --uniform-bucket-level-access \
    --public-access-prevention \
    --project="$PROJECT_ID"
fi

echo "==> Ensuring least-privilege Service Accounts (zero downloaded keys)..."
for sa in kbiz-api-sa kbiz-jobs-sa kbiz-web-sa kbiz-admin-sa kbiz-scheduler-sa kbiz-ci-deploy-sa; do
  if ! gcloud iam service-accounts describe "${sa}@${PROJECT_ID}.iam.gserviceaccount.com" --project="$PROJECT_ID" >/dev/null 2>&1; then
    gcloud iam service-accounts create "$sa" \
      --display-name="Kwargana ${sa}" \
      --project="$PROJECT_ID"
  fi
done

API_SA="kbiz-api-sa@${PROJECT_ID}.iam.gserviceaccount.com"
JOBS_SA="kbiz-jobs-sa@${PROJECT_ID}.iam.gserviceaccount.com"
WEB_SA="kbiz-web-sa@${PROJECT_ID}.iam.gserviceaccount.com"
ADMIN_SA="kbiz-admin-sa@${PROJECT_ID}.iam.gserviceaccount.com"
SCHED_SA="kbiz-scheduler-sa@${PROJECT_ID}.iam.gserviceaccount.com"
CI_SA="kbiz-ci-deploy-sa@${PROJECT_ID}.iam.gserviceaccount.com"

echo "==> Granting least-privilege IAM roles..."
for role in roles/cloudsql.client roles/logging.logWriter; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${API_SA}" --role="$role" --condition=None --quiet >/dev/null
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${JOBS_SA}" --role="$role" --condition=None --quiet >/dev/null
done

gcloud storage buckets add-iam-policy-binding "gs://${PUBLIC_BUCKET}" --member="serviceAccount:${API_SA}" --role="roles/storage.objectAdmin" --quiet >/dev/null
gcloud storage buckets add-iam-policy-binding "gs://${PRIVATE_BUCKET}" --member="serviceAccount:${API_SA}" --role="roles/storage.objectAdmin" --quiet >/dev/null
gcloud storage buckets add-iam-policy-binding "gs://${PRIVATE_BUCKET}" --member="serviceAccount:${JOBS_SA}" --role="roles/storage.objectAdmin" --quiet >/dev/null

# Scheduler SA only invokes Cloud Run Jobs
gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${SCHED_SA}" --role="roles/run.invoker" --condition=None --quiet >/dev/null

# CI Deploy SA: push to Artifact Registry + deploy Cloud Run services/jobs + actAs runtime SAs
for role in roles/artifactregistry.writer roles/run.developer; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${CI_SA}" --role="$role" --condition=None --quiet >/dev/null
done
for runtime_sa in "$API_SA" "$JOBS_SA" "$WEB_SA" "$ADMIN_SA"; do
  gcloud iam service-accounts add-iam-policy-binding "$runtime_sa" \
    --member="serviceAccount:${CI_SA}" \
    --role="roles/iam.serviceAccountUser" \
    --project="$PROJECT_ID" --quiet >/dev/null
done

echo "==> Ensuring Secret Manager secret containers..."
for secret in kbiz-django-secret-key kbiz-db-password kbiz-email-host-password; do
  if ! gcloud secrets describe "$secret" --project="$PROJECT_ID" >/dev/null 2>&1; then
    gcloud secrets create "$secret" --replication-policy="automatic" --project="$PROJECT_ID"
  fi
  gcloud secrets add-iam-policy-binding "$secret" --member="serviceAccount:${API_SA}" --role="roles/secretmanager.secretAccessor" --project="$PROJECT_ID" --quiet >/dev/null
  gcloud secrets add-iam-policy-binding "$secret" --member="serviceAccount:${JOBS_SA}" --role="roles/secretmanager.secretAccessor" --project="$PROJECT_ID" --quiet >/dev/null
done

echo "==> Ensuring Workload Identity Federation pool & GitHub OIDC provider (restricted to 3 repos)..."
POOL_ID="kbiz-github-pool"
PROVIDER_ID="kbiz-github-oidc"

if ! gcloud iam workload-identity-pools describe "$POOL_ID" --location="global" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud iam workload-identity-pools create "$POOL_ID" \
    --location="global" \
    --display-name="Kwargana GitHub Actions Pool" \
    --project="$PROJECT_ID"
fi

if ! gcloud iam workload-identity-pools providers describe "$PROVIDER_ID" \
  --workload-identity-pool="$POOL_ID" --location="global" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud iam workload-identity-pools providers create-oidc "$PROVIDER_ID" \
    --workload-identity-pool="$POOL_ID" \
    --location="global" \
    --display-name="Kwargana GitHub OIDC" \
    --issuer-uri="https://token.actions.githubusercontent.com" \
    --attribute-mapping="google.subject=assertion.sub,attribute.actor=assertion.actor,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
    --attribute-condition="assertion.repository in ['${GITHUB_OWNER}/kbiz-Backend', '${GITHUB_OWNER}/kbiz-web', '${GITHUB_OWNER}/kbiz-admin']" \
    --project="$PROJECT_ID"
fi

for repo in kbiz-Backend kbiz-web kbiz-admin; do
  gcloud iam service-accounts add-iam-policy-binding "$CI_SA" \
    --role="roles/iam.workloadIdentityUser" \
    --member="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}/attribute.repository/${GITHUB_OWNER}/${repo}" \
    --project="$PROJECT_ID" --quiet >/dev/null
done

echo "==> Bootstrap complete!"
echo "    WIF Provider: projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}/providers/${PROVIDER_ID}"
echo "    CI Deploy SA: ${CI_SA}"
