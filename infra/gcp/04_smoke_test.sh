#!/usr/bin/env bash
set -euo pipefail

# Live production smoke tests for Kwargana Biz Enterprise
# Usage:
#   API_URL=https://... WEB_URL=https://... ADMIN_URL=https://... ./infra/gcp/04_smoke_test.sh

API_URL="${API_URL:?Set API_URL}"
WEB_URL="${WEB_URL:?Set WEB_URL}"
ADMIN_URL="${ADMIN_URL:?Set ADMIN_URL}"

echo "==> 1. Checking backend API DB connectivity & security headers..."
curl -fsS -D /tmp/kbiz-api-headers.txt "${API_URL}/api/v1/storefront/units/" | grep -iq "Paint Shop"
grep -iq "x-content-type-options: nosniff" /tmp/kbiz-api-headers.txt
grep -iq "x-frame-options: DENY" /tmp/kbiz-api-headers.txt
grep -iq "strict-transport-security:" /tmp/kbiz-api-headers.txt

echo "==> 2. Checking Django built-in /admin/ is disabled (404)..."
ADMIN_CODE="$(curl -s -o /dev/null -w '%{http_code}' "${API_URL}/admin/")"
test "$ADMIN_CODE" = "404"

echo "==> 3. Checking disallowed CORS origin is refused..."
if curl -fsS -I -H "Origin: https://evil-attacker.example" "${API_URL}/api/v1/storefront/units/" | grep -iq "access-control-allow-origin"; then
  echo "FAIL: Disallowed origin received Access-Control-Allow-Origin!" >&2
  exit 1
fi

echo "==> 4. Checking storefront SSR home & /api proxy..."
curl -fsS "${WEB_URL}/" | grep -iq "Kwargana"
curl -fsS "${WEB_URL}/api/v1/storefront/units/" | grep -iq "Paint Shop"

echo "==> 5. Checking admin SPA, POS service worker & /api proxy..."
curl -fsS "${ADMIN_URL}/" | grep -iq "Kwargana"
curl -fsS "${ADMIN_URL}/sw.js" | grep -iq "kbiz-pos"
curl -fsS "${ADMIN_URL}/api/v1/auth/csrf/" | grep -q '"status":"ok"'

rm -f /tmp/kbiz-api-headers.txt
echo "==> ALL LIVE SMOKE TESTS PASSED!"
